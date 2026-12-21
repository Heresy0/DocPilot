// Package relay is the sole AMQP publisher for enabled event sources.
// Import claims are short SQL transactions. Always retry publication with
// the same event ID, including when the broker confirmed but SQL failed.
package relay

import (
	"context"
	"errors"
	"log/slog"
	"math/rand/v2"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"docpilot/upload/internal/broker"
	"docpilot/upload/internal/events"
)

type Publisher interface {
	Publish(context.Context, events.Envelope) error
}
type Service struct {
	DB         *pgxpool.Pool
	IndexQueue string
}

type claim struct {
	events.Message
	dead    bool
	number  int64
	attempt int
	tenant  string
	due     time.Time
}

const columns = `o.schema_version,o.event_id::text,o.session_id::text,o.generation,
 coalesce(o.batch::text,''),coalesce(o.item_revision,0),o.dead,o.claim+1,o.attempts+1,o.tenant::text,o.available_at`
const eligible = `o.kind=$1 AND o.published_at IS NULL AND o.isolated_at IS NULL
 AND o.available_at<=now() AND (o.lease_until IS NULL OR o.lease_until<=now())`
const singleClaim = `SELECT ` + columns + ` FROM uploads.outbox o WHERE ` + eligible + `
 ORDER BY o.available_at,o.event_id LIMIT 1 FOR UPDATE OF o SKIP LOCKED`

// Include in-flight publications as well as queued and executing deliveries.
// Count only the current generation. A retry of a publish must not wait for
// its own credit, or a lost confirm could permanently block that manifest.
const batchClaim = `WITH active AS MATERIALIZED(
 SELECT d.batch FROM uploads.dispatches d JOIN uploads.outbox p ON p.event_id=d.event_id
 WHERE d.kind='batch' AND d.state IN ('running','queued','retry')
 AND (p.published_at IS NOT NULL OR p.lease_until>now())
), full_batches AS (
 SELECT batch FROM active GROUP BY batch HAVING count(*) >= $2
)
SELECT ` + columns + ` FROM uploads.outbox o LEFT JOIN uploads.relay_turn t ON t.tenant=o.tenant
 WHERE ` + eligible + `
 AND (o.dead OR ((SELECT count(*) FROM active)<$3
 AND NOT EXISTS(SELECT 1 FROM full_batches a WHERE a.batch=o.batch)
 AND (SELECT count(*) FROM (SELECT 1 FROM public.contract_tasks
      WHERE status IN ('queued','running') LIMIT $4) waiting)<$4))
 ORDER BY t.touched NULLS FIRST,o.available_at,o.event_id LIMIT 1 FOR UPDATE OF o SKIP LOCKED`

func (s Service) take(ctx context.Context, kind string) (claim, bool, error) {
	var c claim
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return c, false, err
	}
	defer tx.Rollback(ctx)
	var single, batch bool
	var perBatch, inflight, backlog int
	err = tx.QueryRow(ctx, `SELECT single_publish,batch_publish,batch_per_manifest,batch_inflight,document_backlog_limit FROM uploads.flow_gate()`).Scan(&single, &batch, &perBatch, &inflight, &backlog)
	if err != nil || kind == events.Single && !single || kind == events.Batch && !batch {
		return c, false, err
	}
	var row pgx.Row
	switch kind {
	case events.Single:
		row = tx.QueryRow(ctx, singleClaim, kind)
	case events.Batch:
		// Serialize only short credit/turn assignment, never network I/O.
		var locked bool
		if err = tx.QueryRow(ctx, "SELECT pg_try_advisory_xact_lock(40217,5)").Scan(&locked); err != nil || !locked {
			return c, false, err
		}
		row = tx.QueryRow(ctx, batchClaim, kind, perBatch, inflight, backlog)
	default:
		return c, false, events.ErrEnvelope
	}
	err = row.Scan(&c.Schema, &c.ID, &c.Session, &c.Generation, &c.Batch, &c.Revision, &c.dead, &c.number, &c.attempt, &c.tenant, &c.due)
	if errors.Is(err, pgx.ErrNoRows) {
		return c, false, nil
	}
	if err != nil {
		return c, false, err
	}
	if !c.Valid(kind) {
		_, err = tx.Exec(ctx, `UPDATE uploads.outbox SET isolated_at=clock_timestamp(),lease_until=NULL,last_error='invalid_event' WHERE event_id=$1`, c.ID)
		if err != nil {
			return c, false, err
		}
		slog.Error("isolated event", "source", kind, "event", c.ID)
		return c, false, tx.Commit(ctx)
	}
	if _, err = tx.Exec(ctx, `UPDATE uploads.outbox SET claim=$2, attempts=$3,lease_until=clock_timestamp()+interval '15 seconds' WHERE event_id=$1`, c.ID, c.number, c.attempt); err != nil {
		return c, false, err
	}
	if kind == events.Batch {
		if _, err = tx.Exec(ctx, `INSERT INTO uploads.relay_turn(tenant,touched) VALUES($1,clock_timestamp()) ON CONFLICT(tenant) DO UPDATE SET touched=excluded.touched`, c.tenant); err != nil {
			return c, false, err
		}
	}
	err = tx.Commit(ctx)
	return c, err == nil, err
}

var ErrLate = errors.New("claim expired or superseded")

func reason(err error) string {
	switch {
	case err == nil:
		return ""
	case errors.Is(err, broker.ErrNack):
		return "nack"
	case errors.Is(err, broker.ErrReturn):
		return "returned"
	default:
		return "unconfirmed"
	}
}

func (s Service) mark(ctx context.Context, c claim, publishErr error) error {
	delay := time.Second<<min(6, max(c.attempt-1, 0)) + time.Duration(rand.Int64N(int64(500*time.Millisecond)))
	tag, err := s.DB.Exec(ctx, `UPDATE uploads.outbox SET lease_until=NULL,last_error=$3,
 published_at=CASE WHEN $3='' THEN clock_timestamp() END,
 available_at=CASE WHEN $3='' THEN available_at ELSE clock_timestamp()+$4*interval '1 millisecond' END
 WHERE event_id=$1 AND claim=$2 AND published_at IS NULL AND lease_until>clock_timestamp() AND isolated_at IS NULL`,
		c.ID, c.number, reason(publishErr), delay.Milliseconds())
	if err != nil {
		return err
	}
	if tag.RowsAffected() != 1 {
		return ErrLate
	}
	return publishErr
}

func (s Service) Send(ctx context.Context, kind string, p Publisher) (bool, error) {
	if kind == events.Document {
		return s.document(ctx, p)
	}
	c, ok, err := s.take(ctx, kind)
	if err != nil || !ok {
		return false, err
	}
	e, err := events.Import(c.Message, kind, c.dead)
	if err != nil {
		return false, err
	}
	err = publish(ctx, p, kind, e, c.due, c.attempt)
	return true, s.mark(ctx, c, err)
}

func publish(ctx context.Context, p Publisher, kind string, e events.Envelope, due time.Time, attempt int) error {
	start := time.Now()
	err := p.Publish(ctx, e)
	slog.Info("publication", "source", kind, "event", e.ID, "attempt", attempt, "lag_ms", max(0, start.Sub(due).Milliseconds()), "confirm_us", time.Since(start).Microseconds(), "error", reason(err))
	return err
}
