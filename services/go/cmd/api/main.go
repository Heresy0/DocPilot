package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"golang.org/x/time/rate"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/imports"
	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/storage"
	"docpilot/upload/internal/uploads"
)

func secret(key string) string {
	b, e := os.ReadFile("/run/secrets/" + key)
	if e != nil || len(strings.TrimSpace(string(b))) < 32 {
		panic("missing secret: " + key)
	}
	return strings.TrimSpace(string(b))
}

func number(name string, d int) int {
	if os.Getenv(name) == "" {
		return d
	}
	n, err := strconv.Atoi(os.Getenv(name))
	if err != nil || n < 1 {
		panic("invalid " + name)
	}
	return n
}

func required(key string) string {
	v := os.Getenv(key)
	if v == "" {
		panic("missing " + key)
	}
	return v
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	pool := database(ctx)
	defer pool.Close()
	repo := uploads.Repo{DB: pool, Budget: int64(number("UPLOAD_BUDGET_MIB", 2048)) << 20}
	role := "writer"
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "clean":
			if len(os.Args) > 3 || len(os.Args) == 3 && os.Args[2] != "--apply" {
				panic("clean [--apply]")
			}
			role = "cleaner"
		case "reconcile":
			if len(os.Args) != 2 {
				panic("reconcile is read-only")
			}
			role = "auditor"
		default:
			panic("unknown command")
		}
	}
	b, err := storage.New("contract-originals:9000", role, secret(role), false)
	if err != nil {
		panic("invalid staging config")
	}
	if role == "auditor" {
		original, e := storage.OpenOriginals(required("CONTRACT_STORAGE_ROOT"), b)
		if e != nil {
			panic("read-only volume unavailable")
		}
		defer original.Close()
		inv, e := repo.Reconcile(ctx, original)
		if e != nil {
			slog.Error("incomplete inventory", "type", fmt.Sprintf("%T", e))
			os.Exit(1)
		}
		if json.NewEncoder(os.Stdout).Encode(inv) != nil {
			os.Exit(1)
		}
		return
	}
	if role == "cleaner" {
		apply := len(os.Args) == 3 && os.Args[2] == "--apply"
		n, v, e := repo.Clean(ctx, b, apply)
		slog.Info("cleanup", "apply", apply, "sessions", n, "objects", v)
		if e != nil {
			slog.Error("cleanup failed", "type", fmt.Sprintf("%T", e))
			os.Exit(1)
		}
		return
	}
	limit := number("CONTRACT_MAX_UPLOAD_BYTES", 20<<20)
	if limit < 1024 || limit > 50<<20 {
		panic("invalid size limit")
	}
	native := os.Getenv("UPLOAD_NATIVE_SHA256") == "minio-20241218-go-v7.4.1"
	archive, err := storage.Archive("contract-originals:9000", secret("archive"), false, native)
	if err != nil {
		panic("invalid archive config")
	}
	originals, err := storage.OpenOriginals(required("CONTRACT_STORAGE_ROOT"), archive)
	if err != nil {
		panic("originals volume unavailable")
	}
	defer originals.Close()
	client := contracts.New(pool, int64(limit), "http://api:8000")
	auth := platform.NewAuthenticator(required("CONTRACT_OIDC_ISSUER"), required("CONTRACT_OIDC_AUDIENCE"), required("CONTRACT_OIDC_JWKS_URL"))
	executor := uploads.Executor{Repo: repo, Originals: originals, Auth: client, Results: client}
	batchEnabled := os.Getenv("UPLOAD_BATCH") == "1"
	a := uploads.API{SingleEnabled: os.Getenv("UPLOAD_SINGLE") == "1", BatchEnabled: batchEnabled, Executor: executor, Commits: make(chan struct{}, number("UPLOAD_COMMITS", 1)), Store: b, PartsStore: b, Streams: make(chan struct{}, number("UPLOAD_STREAMS", 2))}
	mux := http.NewServeMux()
	a.Routes(mux)
	(&imports.API{Repo: repo, Auth: client, Enabled: batchEnabled}).Routes(mux)
	rpm := rate.Limit(number("UPLOAD_RPS", 40))
	reads, writes := rate.NewLimiter(rpm, 60), rate.NewLimiter(rpm, 60)
	secured := auth.Authenticate(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" {
			if code := client.Writable(r.Context()); code != 0 {
				platform.Fail(w, code)
				return
			}
		}
		mux.ServeHTTP(w, r)
	}))
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		limiter := writes
		if r.Method == http.MethodGet || r.Method == http.MethodHead {
			limiter = reads
		}
		if !limiter.Allow() {
			platform.Fail(w, 429)
			return
		}
		secured.ServeHTTP(w, r)
	})
	srv := http.Server{Addr: ":8080", Handler: handler, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 4 * time.Minute, WriteTimeout: 5 * time.Minute, IdleTimeout: 45 * time.Second, MaxHeaderBytes: 16384}
	go func() {
		if err := srv.ListenAndServe(); err != http.ErrServerClosed {
			panic("listen failed")
		}
	}()
	<-ctx.Done()
	drain, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if srv.Shutdown(drain) != nil {
		slog.Warn("drain timeout")
	}
}

func database(ctx context.Context) *pgxpool.Pool {
	dsn := os.Getenv("UPLOAD_DSN")
	if dsn == "" {
		panic("UPLOAD_DSN must point to the contract database")
	}
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		panic("invalid DSN")
	}
	cfg.ConnConfig.Password = secret("pg")
	cfg.ConnConfig.RuntimeParams["lock_timeout"] = "3s"
	cfg.ConnConfig.RuntimeParams["statement_timeout"] = "10s"
	cfg.ConnConfig.RuntimeParams["idle_in_transaction_session_timeout"] = "12s"
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil || pool.Ping(ctx) != nil {
		panic("upload database unavailable")
	}
	var ready bool
	if pool.QueryRow(ctx, `SELECT to_regclass('public.contract_versions') IS NOT NULL AND to_regclass('uploads.sessions') IS NOT NULL AND to_regclass('public.contract_outbox') IS NOT NULL`).Scan(&ready) != nil || !ready {
		panic("apply both migrations in the same database")
	}
	return pool
}
