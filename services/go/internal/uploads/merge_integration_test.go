package uploads

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
	"github.com/go-jose/go-jose/v4/jwt"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/storage"
)

func mergeIdentity(t *testing.T) context.Context {
	t.Helper()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: jose.RS256, Key: key}, nil)
	if err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(jose.JSONWebKeySet{Keys: []jose.JSONWebKey{{Key: &key.PublicKey, Algorithm: "RS256", Use: "sig"}}})
	}))
	defer server.Close()
	now := time.Now()
	raw, err := jwt.Signed(signer).Claims(jwt.Claims{Issuer: server.URL, Audience: jwt.Audience{"test"}, Subject: "fixture", IssuedAt: jwt.NewNumericDate(now), Expiry: jwt.NewNumericDate(now.Add(3 * time.Minute))}).Serialize()
	if err != nil {
		t.Fatal(err)
	}
	ctx, ok := platform.NewAuthenticator(server.URL, "test", server.URL).Verify(t.Context(), raw)
	if !ok {
		t.Fatal("fixture identity")
	}
	return ctx
}

// Run only against the disposable loopback services in the Go CI job.
// The schema must not already exist. No other application data is needed.
func TestLostMergeRecovery(t *testing.T) {
	pg, endpoint := os.Getenv("DP_TEST_PG"), os.Getenv("DP_TEST_MINIO")
	if pg == "" && endpoint == "" {
		t.Skip("requires isolated PostgreSQL and MinIO")
	}
	for _, addr := range []string{pg, endpoint} {
		if host, _, err := net.SplitHostPort(addr); err != nil || host != "127.0.0.1" {
			t.Fatal("expected loopback fixture")
		}
	}
	ctx := mergeIdentity(t)
	cfg, err := pgxpool.ParseConfig("postgres://postgres@" + pg + "/resume_test?sslmode=disable")
	if err != nil {
		t.Fatal(err)
	}
	cfg.ConnConfig.Password = os.Getenv("DP_TEST_PG_PASSWORD")
	db, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	exec := func(stmt string, args ...any) {
		t.Helper()
		if _, err := db.Exec(ctx, stmt, args...); err != nil {
			t.Fatal(err)
		}
	}
	exec(`CREATE SCHEMA uploads;
 CREATE TABLE tenants(id uuid, status text);
 CREATE TABLE users(id uuid, tenant_id uuid, external_subject text, status text);
 CREATE TABLE knowledge_bases(id uuid,tenant_id uuid,status text);
 CREATE TABLE knowledge_base_user_grants(tenant_id uuid,user_id uuid,knowledge_base_id uuid,permission text);`)
	for n := 1; n <= 7; n++ {
		migration, err := os.ReadFile(fmt.Sprintf("../../migrations/%03d.sql", n))
		if err != nil {
			t.Fatal(err)
		}
		exec(string(migration))
	}
	owner := contracts.Scope{Tenant: uuid.NewString(), Actor: uuid.NewString()}
	lib := uuid.NewString()
	exec("INSERT INTO tenants VALUES($1,'active')", owner.Tenant)
	exec("INSERT INTO users VALUES($1,$2,'fixture','active')", owner.Actor, owner.Tenant)
	exec("INSERT INTO knowledge_bases VALUES($1,$2,'active')", lib, owner.Tenant)
	exec("INSERT INTO knowledge_base_user_grants VALUES($1,$2,$3,'editor')", owner.Tenant, owner.Actor, lib)
	exec("UPDATE uploads.writer SET mode='async'")
	bucket, err := storage.New(endpoint, "writer", os.Getenv("DP_TEST_WRITER"), false)
	if err != nil {
		t.Fatal(err)
	}
	admin, err := minio.NewCore(endpoint, &minio.Options{Region: "us-east-1", Creds: credentials.NewStaticV4("dp-test-root", os.Getenv("DP_TEST_MINIO_ROOT"), "")})
	if err != nil {
		t.Fatal(err)
	}
	api := API{PartsStore: bucket, Executor: Executor{Repo: Repo{DB: db, Budget: 20 << 20}}}
	data := append([]byte("%PDF-1.7\n"), bytes.Repeat([]byte("a"), int(storage.PartBytes))...)
	zero := 0
	spec := Spec{Filename: "test.pdf", Size: int64(len(data)), Digest: fmt.Sprintf("%x", sha256.Sum256(data)), Target: contracts.Target{Library: lib, Contract: uuid.NewString(), Expected: &zero}}
	s, code := api.Repo.Reserve(ctx, owner, uuid.NewString(), spec)
	if code != 0 {
		t.Fatal("reserve", code)
	}
	put := func(n int, wrong bool, want int) {
		t.Helper()
		p, _ := plan(spec.Size, n)
		piece := slices.Clone(data[p.Start : p.Start+p.Size])
		if wrong {
			piece[len(piece)-1]++
		}
		p.SHA = fmt.Sprintf("%x", sha256.Sum256(piece))
		if got := api.uploadPart(ctx, &s, p, piece); got != want {
			t.Fatalf("part %d got %d want %d", n, got, want)
		}
	}
	put(2, false, 0)
	put(1, false, 0)
	if code := api.Repo.claimMerge(ctx, &s); code != 0 {
		t.Fatal("claim", code)
	}
	old := s
	// Simulate provider expiration between claiming and completing.
	if err := admin.AbortMultipartUpload(ctx, "contract-staging", s.key, s.handle); err != nil {
		t.Fatal(err)
	}
	check := func(want int, state string) {
		t.Helper()
		if got := api.merge(ctx, &s); got != want {
			t.Fatalf("merge got %d want %d", got, want)
		}
		current, code := api.Repo.Get(ctx, s.ID)
		if code != 0 || current.State != state {
			t.Fatalf("readback %d state %s want %s", code, current.State, state)
		}
	}
	check(409, "merging") // An unexpired lease must win.
	exec("UPDATE uploads.sessions SET changed=now()-interval '2 minutes' WHERE id=$1", s.ID)
	exec("UPDATE users SET status='inactive'")
	check(403, "merging")
	exec("UPDATE users SET status='active'")
	// Pinning a version does not increment revision. A stale observation may
	// not reset it. Restore the synthetic row before the independent retry.
	exec("UPDATE uploads.sessions SET merged_version='pin' WHERE id=$1", s.ID)
	check(409, "merging")
	exec("UPDATE uploads.sessions SET merged_version=NULL WHERE id=$1", s.ID)
	check(409, "parts")
	if s.handle != "" || s.multipart == old.multipart || s.key != old.key || s.revision != old.revision+1 || s.transfers != old.transfers {
		t.Fatal("invalid attempt transition")
	}
	if api.Repo.reopenParts(ctx, &old) != 409 || api.Repo.finishMerge(ctx, &old, "late", true) != 409 {
		t.Fatal("late writer")
	}
	view, err := api.inspectParts(ctx, s)
	if err != nil || !slices.Equal(view.Missing, []int{1, 2}) {
		t.Fatal("missing", view.Missing, err)
	}
	put(2, true, 409)
	put(2, false, 0)
	check(409, "parts")
	put(1, false, 0)
	check(0, "staged")
	if s.SHA != spec.Digest || s.version == "" || s.Receipt != nil {
		t.Fatal("invalid stage")
	}
}
