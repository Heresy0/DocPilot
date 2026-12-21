package main

import (
	"bytes"
	"context"
	"io"
	"net"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"docpilot/upload/internal/runtimecfg"
)

// Only for the dedicated, single-connection lab consumer. Lose a successful
// PostgreSQL COMMIT response after the registration statement, before pgx
// can observe it. The real broker delivery still requires a primary recheck.
type commitLoss struct {
	registered atomic.Bool
	armed      atomic.Bool
	dropped    atomic.Int32
}

func (l *commitLoss) TraceQueryStart(ctx context.Context, _ *pgx.Conn, q pgx.TraceQueryStartData) context.Context {
	if strings.HasPrefix(q.SQL, "UPDATE uploads.sessions SET state='accepted'") {
		l.registered.Store(true)
	} else if strings.EqualFold(q.SQL, "commit") && l.registered.Swap(false) {
		l.armed.Store(true)
	}
	return ctx
}
func (*commitLoss) TraceQueryEnd(context.Context, *pgx.Conn, pgx.TraceQueryEndData) {}

type lossConn struct {
	net.Conn
	loss *commitLoss
}

func (c lossConn) Read(buf []byte) (int, error) {
	n, err := c.Conn.Read(buf)
	if c.loss.armed.Load() && bytes.Contains(buf[:n], []byte("COMMIT\x00")) && c.loss.armed.Swap(false) {
		c.loss.dropped.Add(1)
		_ = c.Conn.Close()
		return 0, io.ErrUnexpectedEOF
	}
	return n, err
}

func lostCommitPool(t *testing.T, ctx context.Context) (*pgxpool.Pool, *commitLoss) {
	t.Helper()
	base := runtimecfg.Pool(ctx, 1)
	cfg := base.Config()
	base.Close()
	if cfg.ConnConfig.User != "upload_worker" || cfg.ConnConfig.Database != "contracts" || cfg.ConnConfig.Host != "postgres" || cfg.ConnConfig.TLSConfig != nil {
		t.Fatal("requires the isolated upload worker role and lab database")
	}
	fault := new(commitLoss)
	dial := cfg.ConnConfig.DialFunc
	cfg.ConnConfig.Tracer = fault
	cfg.ConnConfig.DialFunc = func(ctx context.Context, network, address string) (net.Conn, error) {
		conn, err := dial(ctx, network, address)
		if err != nil {
			return nil, err
		}
		return lossConn{conn, fault}, nil
	}
	p, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil || p.Ping(ctx) != nil {
		t.Fatal("lab database unavailable")
	}
	return p, fault
}
