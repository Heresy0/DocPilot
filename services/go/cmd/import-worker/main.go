// Command import-worker runs a limited number of independent consumers. It
// accepts no HTTP requests and has no ability to publish a document task.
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

	"github.com/jackc/pgx/v5/pgxpool"
	amqp "github.com/rabbitmq/amqp091-go"

	"docpilot/upload/internal/broker"
	"docpilot/upload/internal/events"
	"docpilot/upload/internal/runtimecfg"
	"docpilot/upload/internal/storage"
	"docpilot/upload/internal/uploads"
)

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	url := runtimecfg.Secret("amqp")
	bucket, err := storage.Archive("contract-originals:9000", runtimecfg.Secret("archive"), false, runtimecfg.NativeSHA256())
	if err != nil {
		panic("archive configuration unavailable")
	}
	original, err := storage.OpenOriginals(runtimecfg.Required("CONTRACT_STORAGE_ROOT"), bucket)
	if err != nil {
		panic("archive volume unavailable")
	}
	defer original.Close()
	var tasks sync.WaitGroup
	for _, kind := range []string{events.Single, events.Batch} {
		limit := int32(3)
		if kind == events.Batch {
			limit = 2
		}
		db := runtimecfg.Pool(ctx, limit)
		defer db.Close()
		worker := uploads.Executor{Repo: uploads.Repo{DB: db}, Originals: original}
		tasks.Go(func() {
			broker.Reconnect(ctx, kind, func() error { return subscribe(ctx, url, kind, &worker) })
		})
	}
	maintenance := runtimecfg.Pool(ctx, 1)
	defer maintenance.Close()
	repo := uploads.Repo{DB: maintenance}
	for ctx.Err() == nil {
		changed, err := repo.Recover(ctx)
		if err != nil && ctx.Err() == nil {
			slog.Warn("recovery deferred")
		}
		if !changed || err != nil {
			broker.Pause(ctx, 750*time.Millisecond)
		}
	}
	tasks.Wait()
}

func enabled(ctx context.Context, db *pgxpool.Pool, kind string) (bool, error) {
	var active bool
	err := db.QueryRow(ctx, `SELECT uploads.writer_mode(false)='async' AND
 CASE WHEN $1 THEN single_consume ELSE batch_consume END FROM uploads.flow`, kind == events.Single).Scan(&active)
	return active, err
}

func subscribe(ctx context.Context, url, kind string, worker *uploads.Executor) error {
	db := worker.Repo.DB
	if ok, err := enabled(ctx, db, kind); err != nil || !ok {
		return err
	}
	queue := "contract.import." + kind
	c, err := broker.Open(ctx, url, queue, false)
	if err != nil {
		return err
	}
	defer c.Close()
	messages, err := c.Subscribe(ctx, queue)
	if err != nil {
		return err
	}
	slog.Info("manual subscriber online", "source", kind, "prefetch", 1)
	controls := time.NewTicker(500 * time.Millisecond)
	defer controls.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-controls.C:
			if ok, err := enabled(ctx, db, kind); err != nil || !ok {
				return err
			}
		case d, open := <-messages:
			if !open {
				return broker.ErrLost
			}
			if err = consume(ctx, kind, worker, d); err != nil {
				return err
			}
		}
	}
}

var errDeferred = errors.New("delivery not settled")

func consume(ctx context.Context, kind string, worker *uploads.Executor, d amqp.Delivery) error {
	m, err := events.Decode(d.Body, d.MessageId, kind)
	action, reason := uploads.DeadLetter, "invalid_envelope"
	if err == nil {
		reason = "source_mismatch"
		action = worker.Consume(ctx, m)
	}
	switch action {
	case uploads.Acknowledge:
		return d.Ack(false)
	case uploads.DeadLetter:
		// No unvalidated message, token or file details in the operational log.
		_, err = worker.Repo.DB.Exec(ctx, `INSERT INTO uploads.delivery_log(event_id,source,reason) VALUES(NULLIF($1,'')::uuid,$2,$3)`, m.ID, kind, reason)
		if err != nil {
			return err
		}
		return d.Nack(false, false)
	default:
		// Closing an unacked subscription asks RabbitMQ for redelivery, after
		// this lane has re-established its connection and checked the gates.
		return errDeferred
	}
}
