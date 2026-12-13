package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const (
	routeTestTenant = "aaaaaaaa-1111-4111-8111-111111111111"
	routeTestKB     = "bbbbbbbb-2222-4222-8222-222222222222"
	routeTestExtra  = "cccccccc-3333-4333-8333-333333333333"
)

func TestLoadVectorWorkerRoutesSharesPythonManifest(t *testing.T) {
	dir := t.TempDir()
	writeRouteTestFile(t, dir, "read.token", "fixture:read")
	writeRouteTestFile(t, dir, "write.token", "fixture:write\n")
	writeRouteTestFile(t, dir, "erp.dsn", "postgresql+psycopg://writer:fixture@pg/platform?options=-csearch_path%3Dworkspace_erp%2Cpublic+-cstatement_timeout%3D55000\n")
	writable := routeTestValues("erp", "erp.dsn", "erp_collection")
	writable["scopes"] = vectorScopes{{TenantID: strings.ToUpper(routeTestTenant), KnowledgeBaseID: routeTestKB}}
	writable["milvus_worker_token_file"] = "write.token"
	writable["source_document_storage_dir"] = "/app/data/documents"
	writable["manufacturing_sources_file"] = "erp-sources.json"
	writable["manufacturing_evaluation_registry"] = "erp-registry.json"
	readOnly := routeTestValues("mes", "missing.dsn", "erp_collection")
	readOnly["index_enabled"] = false
	readOnly["milvus_token_file"] = "not-mounted-in-go.token"
	readOnly["scopes"] = vectorScopes{{TenantID: routeTestTenant, KnowledgeBaseID: routeTestExtra}}
	readOnly["quality_scopes"] = vectorScopes{{TenantID: routeTestTenant, KnowledgeBaseID: routeTestKB}}

	routes, err := loadVectorWorkerRoutes(writeRouteTestManifest(t, dir, writable, readOnly))
	if err != nil || len(routes) != 1 {
		t.Fatalf("load routes: got %d, %v", len(routes), err)
	}
	got := routes[0]
	if got.name != "erp" || len(got.scopes) != 1 || got.scopes[0] != (vectorScope{TenantID: routeTestTenant, KnowledgeBaseID: routeTestKB}) ||
		got.collection != "erp_collection" || got.milvusToken != "fixture:write" {
		t.Fatal("configured write route was not resolved correctly")
	}
	if got.database.RuntimeParams["options"] != "-csearch_path=workspace_erp,public -cstatement_timeout=55000" || got.queueSchema != "workspace_erp" {
		t.Fatal("PostgreSQL startup options and queue schema were not preserved")
	}
}

func TestVectorRouteOwnership(t *testing.T) {
	for _, test := range []struct {
		name          string
		secondDSN     string
		secondMilvus  string
		secondCollect string
		wantError     string
	}{
		{
			name: "distinct schemas in one database", secondCollect: "other_collection",
			secondDSN: "postgresql://second@pg/platform?options=-c+search_path%3Dworkspace_mes%2Cpublic",
		},
		{
			name: "same queue with a different credential and collection", secondCollect: "other_collection",
			secondDSN: "postgresql://second:different@PG:5432/platform?options=--search_path%3Dworkspace_erp%2Cpublic", wantError: "PostgreSQL queue",
		},
		{
			name: "implicit schema may resolve to same physical queue", secondCollect: "other_collection",
			secondDSN: "postgresql://second@pg:5432/platform", wantError: "PostgreSQL queue",
		},
		{
			name: "same physical Milvus collection", secondCollect: "erp_collection",
			secondDSN: "postgresql://second@other-pg/other_db", secondMilvus: "http://MILVUS.:80///", wantError: "Milvus collection",
		},
	} {
		t.Run(test.name, func(t *testing.T) {
			dir := t.TempDir()
			writeRouteTestFile(t, dir, "read.token", "fixture:write")
			writeRouteTestFile(t, dir, "first.dsn", "postgresql://first@pg/platform?options=-csearch_path%3Dworkspace_erp%2Cpublic")
			writeRouteTestFile(t, dir, "second.dsn", test.secondDSN)
			first := routeTestValues("erp", "first.dsn", "erp_collection")
			second := routeTestValues("mes", "second.dsn", test.secondCollect)
			if test.secondMilvus != "" {
				second["milvus_uri"] = test.secondMilvus
			}
			routes, err := loadVectorWorkerRoutes(writeRouteTestManifest(t, dir, first, second))
			if test.wantError == "" {
				if err != nil || len(routes) != 2 {
					t.Fatalf("load routes: got %d, %v", len(routes), err)
				}
				return
			}
			if err == nil || !strings.Contains(err.Error(), test.wantError) || strings.Contains(err.Error(), "different") {
				t.Fatalf("expected a redacted %q rejection, got %v", test.wantError, err)
			}
		})
	}
}

func TestVectorRouteConfigurationRejectsAmbiguousOrInvalidFields(t *testing.T) {
	for _, test := range []struct {
		name   string
		change func(map[string]any)
	}{
		{"unknown route field", func(route map[string]any) { route["Milvus_URI"] = "http://milvus" }},
		{"invalid route name", func(route map[string]any) { route["name"] = "bad\nname" }},
		{"invalid UUID", func(route map[string]any) {
			route["scopes"] = vectorScopes{{TenantID: "tenant", KnowledgeBaseID: routeTestKB}}
		}},
		{"bad index flag", func(route map[string]any) { route["index_enabled"] = nil }},
		{"missing database credential file", func(route map[string]any) { delete(route, "database_url_file") }},
		{"quality lacks an owning writer", func(route map[string]any) {
			route["quality_scopes"] = vectorScopes{{TenantID: routeTestTenant, KnowledgeBaseID: routeTestExtra}}
		}},
	} {
		t.Run(test.name, func(t *testing.T) {
			dir := t.TempDir()
			writeRouteTestFile(t, dir, "read.token", "fixture:write")
			writeRouteTestFile(t, dir, "writer.dsn", "postgresql://first@pg/platform")
			route := routeTestValues("erp", "writer.dsn", "erp_collection")
			test.change(route)
			if _, err := loadVectorWorkerRoutes(writeRouteTestManifest(t, dir, route)); err == nil {
				t.Fatal("invalid manifest was accepted")
			}
		})
	}
}

func TestVectorRoutedCommandRequiresContinuousFullWorker(t *testing.T) {
	t.Setenv("WORKER_ROUTES_FILE", "not-opened.json")
	for _, args := range [][]string{{"--once"}, {"--once", "--delete-test"}, {"--run"}} {
		if err := run(context.Background(), args); err == nil || err.Error() != "WORKER_ROUTES_FILE requires --run --all-operations" {
			t.Errorf("run %v returned %v", args, err)
		}
	}
}

func TestVectorRouteDatabaseRequiresUnambiguousSharedURL(t *testing.T) {
	const address = "postgresql+psycopg://writer:fixture@configured-db/platform"
	for _, test := range []struct{ name, dsn string }{
		{"repeated SQLAlchemy host keys", address + "?host=postgres-a:5432&host=postgres-b:5433"},
		{"query host overrides authority", address + "?host=other-db"},
		{"mixed-case identity override", address + "?HostAddr=127.0.0.1"},
		{"multi-host authority", "postgresql://writer@configured-db,other-db/platform"},
		{"missing authority host", "postgresql://writer@/platform"},
		{"missing database path", "postgresql://writer@configured-db"},
		{"repeated case-insensitive parameter", address + "?options=-cstatement_timeout%3D1&OPTIONS=-cstatement_timeout%3D2"},
		{"direct search path is not a libpq option", address + "?search_path=workspace_erp"},
	} {
		t.Run(test.name, func(t *testing.T) {
			if _, err := parseVectorRouteDatabase(test.dsn); err == nil || strings.Contains(err.Error(), "fixture") {
				t.Fatalf("expected a redacted shared database URL rejection, got %v", err)
			}
		})
	}
}

func routeTestValues(name, databaseFile, collection string) map[string]any {
	return map[string]any{
		"name": name, "scopes": vectorScopes{{TenantID: routeTestTenant, KnowledgeBaseID: routeTestKB}},
		"database_url_file": databaseFile, "milvus_uri": "http://milvus", "milvus_collection": collection,
		"milvus_token_file": "read.token", "document_storage_dir": "documents",
	}
}

func writeRouteTestManifest(t *testing.T, dir string, routes ...map[string]any) string {
	t.Helper()
	data, err := json.Marshal(map[string]any{"routes": routes})
	if err != nil {
		t.Fatal(err)
	}
	return writeRouteTestFile(t, dir, "routes.json", string(data))
}

func writeRouteTestFile(t *testing.T, dir, name, contents string) string {
	t.Helper()
	path := filepath.Join(dir, name)
	if err := os.WriteFile(path, []byte(contents), 0600); err != nil {
		t.Fatal(err)
	}
	return path
}
