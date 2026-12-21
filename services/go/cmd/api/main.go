package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"golang.org/x/time/rate"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/imports"
	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/runtimecfg"
	"docpilot/upload/internal/storage"
	"docpilot/upload/internal/uploads"
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	// Independent manifests cannot hold all API connections during an
	// expensive preflight, delegation or 100-row dispatch.
	pool := runtimecfg.Pool(ctx, 5)
	defer pool.Close()
	repo := uploads.Repo{DB: pool, Budget: int64(runtimecfg.Number("UPLOAD_BUDGET_MIB", 2048)) << 20}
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
	b, err := storage.New("contract-originals:9000", role, runtimecfg.Secret(role), false)
	if err != nil {
		panic("invalid staging config")
	}
	if role == "auditor" {
		original, e := storage.OpenOriginals(runtimecfg.Required("CONTRACT_STORAGE_ROOT"), b)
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
		bounded, cancel := context.WithTimeout(ctx, 4*time.Minute)
		defer cancel()
		report, e := repo.Clean(bounded, b, apply, os.Getenv("CLEANUP_EXPECTED_SCOPE"))
		slog.Info("cleanup", "apply", apply, "sessions", report.Sessions, "objects", report.Objects)
		if json.NewEncoder(os.Stdout).Encode(report) != nil {
			os.Exit(1)
		}
		if e != nil {
			slog.Error("cleanup failed", "type", fmt.Sprintf("%T", e))
			os.Exit(1)
		}
		return
	}
	limit := runtimecfg.Number("CONTRACT_MAX_UPLOAD_BYTES", 20<<20)
	if limit < 1024 || limit > 50<<20 {
		panic("invalid size limit")
	}
	client := contracts.New(pool, int64(limit), "http://api:8000")
	auth := platform.NewAuthenticator(runtimecfg.Required("CONTRACT_OIDC_ISSUER"), runtimecfg.Required("CONTRACT_OIDC_AUDIENCE"), runtimecfg.Required("CONTRACT_OIDC_JWKS_URL"))
	executor := uploads.Executor{Repo: repo, Auth: client, Results: client}
	batchEnabled := os.Getenv("UPLOAD_BATCH") == "1"
	a := uploads.API{SingleEnabled: os.Getenv("UPLOAD_SINGLE") == "1", BatchEnabled: batchEnabled, Executor: executor, Limits: &uploads.Limits{}, BatchStreams: make(chan struct{}, runtimecfg.Number("UPLOAD_BATCH_STREAMS", 1)), Store: b, PartsStore: b, Streams: make(chan struct{}, runtimecfg.Number("UPLOAD_STREAMS", 1))}
	mux := http.NewServeMux()
	a.Routes(mux)
	manifestDB := runtimecfg.Pool(ctx, 3)
	defer manifestDB.Close()
	manifestRepo := uploads.Repo{DB: manifestDB, Budget: repo.Budget}
	manifests := contracts.New(manifestDB, int64(limit), "http://api:8000")
	(&imports.API{Repo: manifestRepo, Auth: manifests, Enabled: batchEnabled}).Routes(mux)
	rpm := rate.Limit(runtimecfg.Number("UPLOAD_RPS", 40))
	reads, writes := rate.NewLimiter(rpm, 60), rate.NewLimiter(rpm, 60)
	batchReads, batchWrites := rate.NewLimiter(min(15, rpm), 25), rate.NewLimiter(min(10, rpm), 20)
	transfers := rate.NewLimiter(rpm, 60)
	isBatch := func(r *http.Request) bool {
		return r.URL.Path == "/api/imports" || strings.HasPrefix(r.URL.Path, "/api/imports/")
	}
	secured := auth.Authenticate(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" {
			source := client
			if isBatch(r) {
				source = manifests
			}
			if code := source.Writable(r.Context()); code != 0 {
				platform.Fail(w, code)
				return
			}
		}
		uploads.ObserveQuota(mux).ServeHTTP(w, r)
	}))
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		limiter := writes
		read := r.Method == http.MethodGet || r.Method == http.MethodHead
		switch {
		case isBatch(r) && read:
			limiter = batchReads
		case isBatch(r):
			limiter = batchWrites
		case read:
			limiter = reads
		case r.Method == http.MethodPut:
			limiter = transfers
		}
		if !limiter.Allow() {
			platform.Fail(w, 429)
			return
		}
		secured.ServeHTTP(w, r)
	})
	if os.Getenv("UPLOAD_METRICS") == "1" {
		metrics := http.NewServeMux()
		metrics.HandleFunc("GET /metrics", uploads.QuotaMetrics)
		go func() {
			m := http.Server{Addr: ":9091", Handler: metrics, ReadHeaderTimeout: 3 * time.Second, WriteTimeout: 5 * time.Second, IdleTimeout: 30 * time.Second}
			if m.ListenAndServe() != http.ErrServerClosed {
				panic("metrics listen failed")
			}
		}()
	}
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
