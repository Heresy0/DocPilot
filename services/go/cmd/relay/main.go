package main

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgconn"

	"docpilot/upload/internal/broker"
	"docpilot/upload/internal/events"
	"docpilot/upload/internal/relay"
	"docpilot/upload/internal/runtimecfg"
)

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	db := runtimecfg.Database(ctx)
	defer db.Close()
	svc := relay.Service{DB: db, IndexQueue: os.Getenv("CONTRACT_INDEX_QUEUE")}
	if !events.IndexQueue(svc.IndexQueue) {
		panic("invalid index queue")
	}
	if len(os.Args) > 1 {
		if len(os.Args) != 2 || os.Args[1] != "compare" {
			panic("usage: relay [compare]")
		}
		if svc.Compare(ctx, os.Stdout) != nil {
			panic("document comparison failed")
		}
		return
	}
	url := runtimecfg.Secret("amqp")
	var lanes sync.WaitGroup
	for _, kind := range []string{events.Single, events.Batch, events.Document} {
		lanes.Go(func() {
			broker.Reconnect(ctx, kind, func() error {
				queue, delay := "contract.import."+kind, 10*time.Millisecond
				if kind == events.Document {
					queue, delay = "contract.documents", 50*time.Millisecond
				}
				if kind == events.Batch {
					delay = 100 * time.Millisecond
				}
				pub, err := broker.Open(ctx, url, queue, true)
				if err != nil {
					return err
				}
				defer pub.Close()
				if kind == events.Document && svc.IndexQueue != "" {
					if err = pub.Declare(svc.IndexQueue); err != nil {
						return err
					}
				}
				slog.Info("publisher online", "source", kind)
				for ctx.Err() == nil {
					sent, err := svc.Send(ctx, kind, pub)
					if err != nil {
						var dbErr *pgconn.PgError
						if errors.As(err, &dbErr) {
							slog.Error("relay database error", "source", kind, "sqlstate", dbErr.Code)
						}
						return err
					}
					if !sent {
						broker.Pause(ctx, delay)
					}
				}
				return nil
			})
		})
	}
	for ctx.Err() == nil {
		if err := svc.IsolateUnsupported(ctx); err != nil && ctx.Err() == nil {
			slog.Warn("unsupported event sweep deferred")
		}
		broker.Pause(ctx, time.Second)
	}
	lanes.Wait()
}
