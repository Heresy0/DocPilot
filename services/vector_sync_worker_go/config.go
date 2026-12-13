package main

import (
	"errors"
	"net/netip"
	"net/url"
	"os"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/joho/godotenv"
)

type workerSettings struct {
	databaseURL      string
	milvusURI        string
	milvusCollection string
	milvusToken      string
}

func loadWorkerSettings(continuous, deleteTest bool) (workerSettings, error) {
	if continuous {
		return loadServiceSettings()
	}

	var values map[string]string
	if os.Getenv("VECTOR_SYNC_TEST_DATABASE_URL") == "" || deleteTest {
		var err error
		values, err = godotenv.Read("../../.env")
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return workerSettings{}, errors.New("无法读取仓库根目录的 .env")
		}
	}
	setting := func(key string) string {
		if value := os.Getenv(key); value != "" {
			return value
		}
		return values[key]
	}

	settings := workerSettings{databaseURL: postgresDSN(setting("VECTOR_SYNC_TEST_DATABASE_URL"))}
	if settings.databaseURL == "" {
		return workerSettings{}, errors.New("set VECTOR_SYNC_TEST_DATABASE_URL")
	}
	if deleteTest {
		if !isLocalTestDatabase(settings.databaseURL) {
			return workerSettings{}, errors.New("test delete requires a local PostgreSQL database ending in _test")
		}
		settings.milvusURI = strings.TrimSpace(setting("VECTOR_SYNC_TEST_MILVUS_URI"))
		address, err := url.Parse(settings.milvusURI)
		if err != nil || address.Hostname() != "127.0.0.1" || address.Port() == "" {
			return workerSettings{}, errors.New("set VECTOR_SYNC_TEST_MILVUS_URI to http://127.0.0.1:<port>")
		}
		settings.milvusCollection = "vector_sync_worker_test"
		settings.milvusToken = setting("VECTOR_SYNC_TEST_MILVUS_TOKEN")
	}
	return settings, nil
}

func loadServiceSettings() (workerSettings, error) {
	dsn := serviceSetting("VECTOR_SYNC_DATABASE_URL", "DATABASE_URL")
	if dsn == "" {
		return workerSettings{}, errors.New("set VECTOR_SYNC_DATABASE_URL or DATABASE_URL")
	}
	uri := serviceSetting("VECTOR_SYNC_MILVUS_URI", "MILVUS_URI")
	if uri == "" {
		return workerSettings{}, errors.New("set VECTOR_SYNC_MILVUS_URI or MILVUS_URI")
	}
	collection := serviceSetting("VECTOR_SYNC_MILVUS_COLLECTION", "MILVUS_COLLECTION")
	if collection == "" {
		return workerSettings{}, errors.New("set VECTOR_SYNC_MILVUS_COLLECTION or MILVUS_COLLECTION")
	}

	token := strings.TrimSpace(os.Getenv("VECTOR_SYNC_MILVUS_TOKEN"))
	if path := serviceSetting("VECTOR_SYNC_MILVUS_TOKEN_FILE", "MILVUS_WORKER_TOKEN_FILE"); path != "" {
		contents, err := os.ReadFile(path)
		if err != nil {
			return workerSettings{}, errors.New("无法读取 Milvus Worker 密钥文件")
		}
		token = strings.TrimSpace(string(contents))
	}
	if !validWorkerToken(token) {
		return workerSettings{}, errors.New("Milvus Worker 凭据需要是 username:password")
	}
	return workerSettings{
		databaseURL:      postgresDSN(dsn),
		milvusURI:        uri,
		milvusCollection: collection,
		milvusToken:      token,
	}, nil
}

func validWorkerToken(token string) bool {
	username, password, found := strings.Cut(token, ":")
	return found && username != "" && password != "" && !strings.ContainsAny(token, "\r\n")
}

func serviceSetting(key, fallback string) string {
	if value := strings.TrimSpace(os.Getenv(key)); value != "" {
		return value
	}
	return strings.TrimSpace(os.Getenv(fallback))
}

func postgresDSN(dsn string) string {
	dsn = strings.TrimSpace(dsn)
	if suffix, found := strings.CutPrefix(dsn, "postgresql+psycopg://"); found {
		return "postgresql://" + suffix
	}
	return dsn
}

func isLocalTestDatabase(dsn string) bool {
	cfg, err := pgx.ParseConfig(dsn)
	if err != nil || !strings.HasSuffix(cfg.Database, "_test") || !isLoopback(cfg.Host) {
		return false
	}
	for _, fallback := range cfg.Fallbacks {
		if !isLoopback(fallback.Host) {
			return false
		}
	}
	return true
}

func isLoopback(host string) bool {
	if strings.EqualFold(host, "localhost") {
		return true
	}
	address, err := netip.ParseAddr(host)
	return err == nil && address.IsLoopback()
}
