package main

import (
	"encoding/json/jsontext"
	json "encoding/json/v2"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"

	"github.com/jackc/pgx/v5"
)

var (
	vectorRouteNamePattern   = regexp.MustCompile(`^[A-Za-z0-9_-]{1,40}$`)
	vectorRouteSchemaPattern = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_$]*$`)
)

type vectorRouteFile struct {
	Routes []vectorRouteValues `json:"routes"`
}

type vectorRouteValues struct {
	Name                  string         `json:"name"`
	Scopes                vectorScopes   `json:"scopes"`
	QualityScopes         jsontext.Value `json:"quality_scopes"`
	IndexEnabled          jsontext.Value `json:"index_enabled"`
	DatabaseURLFile       string         `json:"database_url_file"`
	MilvusURI             string         `json:"milvus_uri"`
	MilvusCollection      string         `json:"milvus_collection"`
	MilvusTokenFile       string         `json:"milvus_token_file"`
	MilvusWorkerTokenFile string         `json:"milvus_worker_token_file"`
	DocumentStorageDir    string         `json:"document_storage_dir"`
	SourceStorageDir      string         `json:"source_document_storage_dir"`
	ManufacturingSources  string         `json:"manufacturing_sources_file"`
	ManufacturingRegistry string         `json:"manufacturing_evaluation_registry"`
}

type vectorWorkerRoute struct {
	name        string
	scopes      vectorScopes
	database    *pgx.ConnConfig
	queueSchema string
	milvusURI   string
	collection  string
	milvusToken string
}

type vectorTargetScope struct {
	target string
	name   string
	scope  vectorScope
}

type vectorQualityScope struct {
	routeName string
	resource  vectorTargetScope
}

func loadVectorWorkerRoutes(path string) ([]vectorWorkerRoute, error) {
	configPath, err := vectorRoutePath("", path)
	if err != nil {
		return nil, errors.New("cannot resolve WORKER_ROUTES_FILE")
	}
	configPath, err = filepath.EvalSymlinks(configPath)
	if err != nil {
		return nil, errors.New("cannot resolve WORKER_ROUTES_FILE")
	}
	contents, err := os.ReadFile(configPath)
	if err != nil {
		return nil, errors.New("cannot read WORKER_ROUTES_FILE")
	}
	var manifest vectorRouteFile
	if err := json.Unmarshal(contents, &manifest, json.RejectUnknownMembers(true)); err != nil || len(manifest.Routes) == 0 {
		return nil, errors.New("WORKER_ROUTES_FILE must contain a nonempty routes array with known fields")
	}

	names := make(map[string]bool)
	resources := make(map[vectorTargetScope]bool)
	queues := make(map[vectorTargetScope]map[string]bool)
	var sharedScopes []vectorQualityScope
	var routes []vectorWorkerRoute
	for index, values := range manifest.Routes {
		name := strings.TrimSpace(values.Name)
		if !vectorRouteNamePattern.MatchString(name) || names[name] {
			return nil, fmt.Errorf("WORKER_ROUTES_FILE route %d must have a valid unique name", index+1)
		}
		names[name] = true
		fail := func(message string) ([]vectorWorkerRoute, error) {
			return nil, fmt.Errorf("WORKER_ROUTES_FILE route %s: %s", name, message)
		}

		owned, err := normalizeVectorRouteScopes(values.Scopes)
		if err != nil || len(owned) == 0 {
			return fail("scopes must be a nonempty array of unique tenant and knowledge-base UUID pairs")
		}
		extra, err := readVectorQualityScopes(values.QualityScopes)
		if err != nil {
			return fail("quality_scopes must contain unique tenant and knowledge-base UUID pairs")
		}
		milvusURI, endpoint, err := vectorMilvusEndpoint(values.MilvusURI)
		collection := strings.TrimSpace(values.MilvusCollection)
		if err != nil || !milvusCollectionPattern.MatchString(collection) {
			return fail("milvus_uri and milvus_collection must identify a valid HTTP(S) collection")
		}
		for scope := range extra {
			if owned[scope] {
				return fail("quality_scopes must contain only additional read-only scopes")
			}
			sharedScopes = append(sharedScopes, vectorQualityScope{name, vectorTargetScope{endpoint, collection, scope}})
		}
		switch string(values.IndexEnabled) {
		case "false":
			continue
		case "", "true":
		default:
			return fail("index_enabled must be a boolean")
		}

		if strings.TrimSpace(values.DocumentStorageDir) == "" {
			return fail("document_storage_dir is required by the shared worker route")
		}
		dsn, err := readVectorRouteSecret(configPath, values.DatabaseURLFile)
		if err != nil {
			return fail("database_url_file must contain one PostgreSQL URL")
		}
		db, err := parseVectorRouteDatabase(dsn)
		if err != nil {
			return fail("database_url_file must contain one PostgreSQL URL")
		}
		tokenFile := values.MilvusWorkerTokenFile
		if tokenFile == "" {
			tokenFile = values.MilvusTokenFile
		}
		token, err := readVectorRouteSecret(configPath, tokenFile)
		if err != nil || !validWorkerToken(token) {
			return fail("the Milvus write token file must contain username:password")
		}

		schema := vectorQueueSchema(db.RuntimeParams)
		queueHosts := vectorQueueHosts(db)
		for scope := range owned {
			resource := vectorTargetScope{endpoint, collection, scope}
			if resources[resource] {
				return fail("the same scope is writable through another route to this Milvus collection")
			}
			resources[resource] = true
			for target := range queueHosts {
				queue := vectorTargetScope{target, db.Database, scope}
				known := queues[queue]
				if known[schema] || known[""] || (schema == "" && len(known) != 0) {
					return fail("the same scope is writable through another route to this PostgreSQL queue")
				}
				if known == nil {
					known = make(map[string]bool)
					queues[queue] = known
				}
				known[schema] = true
			}
		}
		routes = append(routes, vectorWorkerRoute{
			name: name, scopes: values.Scopes, database: db, queueSchema: schema,
			milvusURI: milvusURI, collection: collection, milvusToken: token,
		})
	}
	for _, shared := range sharedScopes {
		if !resources[shared.resource] {
			return nil, fmt.Errorf("WORKER_ROUTES_FILE route %s: quality_scopes must be owned by a writer in the same Milvus collection", shared.routeName)
		}
	}
	if len(routes) == 0 {
		return nil, errors.New("WORKER_ROUTES_FILE has no enabled index routes")
	}
	return routes, nil
}

func normalizeVectorRouteScopes(scopes vectorScopes) (map[vectorScope]bool, error) {
	result := make(map[vectorScope]bool, len(scopes))
	for index, scope := range scopes {
		scope.TenantID = normalizedVectorUUID(scope.TenantID)
		scope.KnowledgeBaseID = normalizedVectorUUID(scope.KnowledgeBaseID)
		if scope.TenantID == "" || scope.KnowledgeBaseID == "" || result[scope] {
			return nil, errors.New("invalid or duplicate scope")
		}
		scopes[index] = scope
		result[scope] = true
	}
	return result, nil
}

func normalizedVectorUUID(value string) string {
	value = strings.ToLower(strings.TrimSpace(value))
	value = strings.TrimPrefix(value, "urn:uuid:")
	value = strings.ReplaceAll(strings.Trim(value, "{}"), "-", "")
	if len(value) != 32 {
		return ""
	}
	canonical := value[:8] + "-" + value[8:12] + "-" + value[12:16] + "-" + value[16:20] + "-" + value[20:]
	if !vectorUUIDPattern.MatchString(canonical) {
		return ""
	}
	return canonical
}

func readVectorQualityScopes(raw jsontext.Value) (map[vectorScope]bool, error) {
	var scopes vectorScopes
	if len(raw) != 0 {
		if raw.Kind() != '[' || json.Unmarshal(raw, &scopes, json.RejectUnknownMembers(true)) != nil {
			return nil, errors.New("invalid quality scopes")
		}
	}
	return normalizeVectorRouteScopes(scopes)
}

func vectorRoutePath(parent, path string) (string, error) {
	path = strings.TrimSpace(path)
	if path == "" {
		return "", errors.New("missing route path")
	}
	if path == "~" || strings.HasPrefix(path, "~/") || strings.HasPrefix(path, `~\`) {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", err
		}
		path = filepath.Join(home, strings.TrimLeft(path[1:], `/\`))
	}
	if !filepath.IsAbs(path) {
		path = filepath.Join(parent, path)
	}
	return filepath.Abs(path)
}

func readVectorRouteSecret(configPath, path string) (string, error) {
	path, err := vectorRoutePath(filepath.Dir(configPath), path)
	if err != nil {
		return "", err
	}
	contents, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	value := strings.TrimSpace(string(contents))
	if value == "" || strings.ContainsAny(value, "\r\n\x00") {
		return "", errors.New("invalid route secret file")
	}
	return value, nil
}

func vectorMilvusEndpoint(value string) (string, string, error) {
	uri := strings.TrimRight(strings.TrimSpace(value), "/")
	parsed, err := url.Parse(uri)
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Hostname() == "" ||
		parsed.User != nil || parsed.ForceQuery || parsed.RawQuery != "" || strings.ContainsAny(uri, "#\\") || strings.HasSuffix(parsed.Host, ":") {
		return "", "", errors.New("invalid Milvus URI")
	}
	port := parsed.Port()
	if port == "" {
		port = "80"
		if parsed.Scheme == "https" {
			port = "443"
		}
	} else {
		number, err := strconv.ParseUint(port, 10, 16)
		if err != nil || number == 0 {
			return "", "", errors.New("invalid Milvus URI port")
		}
		port = strconv.FormatUint(number, 10)
	}
	endpoint := parsed.Scheme + "://" + net.JoinHostPort(normalizedVectorHost(parsed.Hostname()), port) + parsed.EscapedPath()
	return uri, endpoint, nil
}

func normalizedVectorHost(host string) string {
	if address, err := netip.ParseAddr(host); err == nil {
		return address.Unmap().String()
	}
	return strings.TrimSuffix(strings.ToLower(host), ".")
}

func parseVectorRouteDatabase(dsn string) (*pgx.ConnConfig, error) {
	dsn = postgresDSN(dsn)
	parsed, err := url.Parse(dsn)
	if err != nil || !strings.HasPrefix(dsn, "postgresql://") || parsed.Hostname() == "" ||
		strings.Contains(parsed.Host, ",") || strings.TrimSpace(strings.TrimPrefix(parsed.Path, "/")) == "" ||
		parsed.Fragment != "" || strings.Contains(dsn, "#") {
		return nil, errors.New("expected a PostgreSQL URL with one authority host and explicit database")
	}
	queryValues, err := url.ParseQuery(parsed.RawQuery)
	if err != nil {
		return nil, errors.New("invalid PostgreSQL URL query parameters")
	}
	seen := make(map[string]bool, len(queryValues))
	for key, values := range queryValues {
		key = strings.ToLower(key)
		if seen[key] || len(values) != 1 {
			return nil, errors.New("shared PostgreSQL URL query parameters must be unique")
		}
		seen[key] = true
		switch key {
		case "host", "hostaddr", "port", "user", "password", "dbname", "database", "service", "servicefile", "search_path":
			return nil, errors.New("shared PostgreSQL URL must define connection identity in its authority and database path, and schema in options")
		}
	}
	if base, query, exists := strings.Cut(dsn, "?"); exists {
		// SQLAlchemy decodes + as a space in query values. The libpq-style
		// decoder in pgx treats a bare + as a literal.
		dsn = base + "?" + strings.ReplaceAll(query, "+", "%20")
	}
	config, err := pgx.ParseConfig(dsn)
	if err != nil || config.Database == "" || config.Host == "" {
		return nil, errors.New("invalid PostgreSQL connection configuration")
	}
	if config.ConnectTimeout == 0 {
		config.ConnectTimeout = databaseTimeout
	}
	return config, nil
}

func vectorQueueHosts(config *pgx.ConnConfig) map[string]bool {
	hosts := map[string]bool{net.JoinHostPort(normalizedVectorHost(config.Host), strconv.Itoa(int(config.Port))): true}
	for _, fallback := range config.Fallbacks {
		hosts[net.JoinHostPort(normalizedVectorHost(fallback.Host), strconv.Itoa(int(fallback.Port)))] = true
	}
	return hosts
}

// If the startup settings do not unambiguously name a primary schema, the
// route is considered a possible owner of every schema in the same database.
func vectorQueueSchema(params map[string]string) string {
	searchPath := params["search_path"]
	fields := strings.Fields(params["options"])
	for index := 0; index < len(fields); index++ {
		field := fields[index]
		if field == "-c" && index+1 < len(fields) {
			index++
			field += fields[index]
		}
		if value, ok := strings.CutPrefix(field, "-csearch_path="); ok {
			if searchPath != "" && searchPath != value {
				return ""
			}
			searchPath = value
		} else if value, ok := strings.CutPrefix(field, "--search_path="); ok {
			if searchPath != "" && searchPath != value {
				return ""
			}
			searchPath = value
		}
	}
	first, _, _ := strings.Cut(searchPath, ",")
	first = strings.TrimSpace(first)
	if !vectorRouteSchemaPattern.MatchString(first) || strings.EqualFold(first, "pg_catalog") || strings.EqualFold(first, "pg_temp") {
		return ""
	}
	return strings.ToLower(first)
}
