package runtimecfg

import (
	"context"
	"os"
	"strconv"
	"strings"

	"github.com/jackc/pgx/v5/pgxpool"
)

func Secret(key string) string {
	b, e := os.ReadFile("/run/secrets/" + key)
	if e != nil || len(strings.TrimSpace(string(b))) < 32 {
		panic("missing secret: " + key)
	}
	return strings.TrimSpace(string(b))
}

func Number(name string, d int) int {
	if os.Getenv(name) == "" {
		return d
	}
	n, err := strconv.Atoi(os.Getenv(name))
	if err != nil || n < 1 {
		panic("invalid " + name)
	}
	return n
}

func Required(key string) string {
	v := os.Getenv(key)
	if v == "" {
		panic("missing " + key)
	}
	return v
}

// Only the explicitly verified server/SDK pair may skip an eligible
// formal PUT read-back. Unknown strings, including "on", use the safe path.
func NativeSHA256() bool {
	return os.Getenv("UPLOAD_NATIVE_SHA256") == "minio-20241218-go-v7.4.1"
}

func Database(ctx context.Context) *pgxpool.Pool {
	return Pool(ctx, 0)
}

// Pool can reserve an independent connection budget for a single worker role.
func Pool(ctx context.Context, limit int32) *pgxpool.Pool {
	dsn := os.Getenv("UPLOAD_DSN")
	if dsn == "" {
		panic("UPLOAD_DSN must point to the contract database")
	}
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		panic("invalid DSN")
	}
	if limit > 0 {
		cfg.MaxConns = min(cfg.MaxConns, limit)
	}
	cfg.ConnConfig.Password = Secret("pg")
	cfg.ConnConfig.RuntimeParams["lock_timeout"] = "3s"
	cfg.ConnConfig.RuntimeParams["statement_timeout"] = "10s"
	cfg.ConnConfig.RuntimeParams["idle_in_transaction_session_timeout"] = "12s"
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil || pool.Ping(ctx) != nil {
		panic("upload database unavailable")
	}
	var ready bool
	if pool.QueryRow(ctx, `SELECT to_regclass('public.contract_versions') IS NOT NULL AND to_regclass('uploads.sessions') IS NOT NULL AND to_regclass('public.contract_outbox') IS NOT NULL
 AND to_regclass('uploads.flow') IS NOT NULL AND to_regclass('uploads.dispatches') IS NOT NULL
 AND to_regclass('uploads.outbox') IS NOT NULL AND to_regclass('public.outbox_events') IS NOT NULL
 AND to_regclass('uploads.import_events') IS NOT NULL AND to_regclass('uploads.document_events') IS NOT NULL`).Scan(&ready) != nil || !ready {
		panic("apply both migrations in the same database")
	}
	return pool
}
