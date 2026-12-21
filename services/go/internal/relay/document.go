package relay

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"time"

	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/events"
)

// Old document events retain the FK and lock-through-confirm protocol for
// Python handoff. New events use the same short leases as both import lanes.
// Pick by due time across both stores, including delayed pre-switch events.
func (s Service) document(parent context.Context, p Publisher) (bool, error) {
	ctx, cancel := context.WithTimeout(parent, 8*time.Second)
	defer cancel()
	// Empty polls do not open a transaction. Both stores recheck the
	// selected row after locking the owner gate below.
	var c claim
	err := s.DB.QueryRow(ctx, `SELECT id::text,shared FROM uploads.document_events
   WHERE published_at IS NULL AND isolated_at IS NULL AND available_at<=now()
   AND (lease_until IS NULL OR lease_until<=now())
   AND (SELECT document_owner='go' FROM uploads.flow WHERE singleton)
   ORDER BY available_at,id LIMIT 1`).Scan(&c.ID, &c.shared)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer tx.Rollback(ctx)
	var owner string
	if err = tx.QueryRow(ctx, "SELECT document_owner FROM uploads.flow_gate()").Scan(&owner); err != nil || owner != "go" {
		return false, err
	}
	var task, kind, stage string
	if c.shared {
		err = tx.QueryRow(ctx, `SELECT o.subject_id::text,o.document_kind,coalesce(t.stage,''),o.available_at,
    o.schema_version,o.claim+1,o.attempts+1
    FROM public.outbox_events o
    LEFT JOIN public.contract_tasks t ON t.id=o.subject_id AND EXISTS(
      SELECT 1 FROM public.contract_versions v WHERE v.id=t.version_id AND v.tenant_id=o.tenant)
    WHERE o.event_id=$1 AND o.event_type='document' AND o.published_at IS NULL AND o.isolated_at IS NULL`, c.ID).
			Scan(&task, &kind, &stage, &c.due, &c.Schema, &c.number, &c.attempt)
	} else {
		c.Schema, c.attempt = 1, 1
		err = tx.QueryRow(ctx, `SELECT o.task_id::text,o.kind,t.stage,o.available_at
    FROM public.contract_outbox o JOIN public.contract_tasks t ON t.id=o.task_id
    WHERE o.id=$1 AND o.published_at IS NULL AND o.available_at<=clock_timestamp()
    FOR UPDATE OF o SKIP LOCKED`, c.ID).Scan(&task, &kind, &stage, &c.due)
	}
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	envelope, err := events.DocumentEvent(c.ID, task, kind, stage, s.IndexQueue)
	if c.shared {
		if err != nil || c.Schema != 1 {
			return false, c.isolate(ctx, tx)
		}
		if ok, err := c.acquire(ctx, tx); err != nil || !ok {
			return false, err
		}
		if err = tx.Commit(ctx); err != nil {
			return false, err
		}
		err = publish(ctx, p, events.Document, envelope, c.due, c.attempt)
		return true, c.mark(ctx, s.DB, err)
	}
	if err != nil {
		return false, err
	}
	if err = publish(ctx, p, events.Document, envelope, c.due, c.attempt); err != nil {
		return false, err
	}
	tag, err := tx.Exec(ctx, `UPDATE public.contract_outbox SET published_at=observed.ts
 FROM (SELECT clock_timestamp() AS ts) observed
 WHERE id=$1 AND published_at IS NULL AND available_at<=observed.ts`, c.ID)
	if err != nil {
		return false, err
	}
	if tag.RowsAffected() != 1 {
		return false, ErrLate
	}
	return true, tx.Commit(ctx)
}

// Compare emits the exact same snapshot used for both implementations.
// It takes no claims and needs neither an AMQP connection nor a new event.
func (s Service) Compare(ctx context.Context, w io.Writer) error {
	tx, err := s.DB.BeginTx(ctx, pgx.TxOptions{AccessMode: pgx.ReadOnly})
	if err != nil {
		return err
	}
	defer tx.Rollback(ctx)
	rows, err := tx.Query(ctx, `SELECT d.id::text,d.task_id::text,d.kind,t.stage,d.available_at,d.published_at,now(),false
 FROM public.contract_outbox d JOIN public.contract_tasks t ON d.task_id=t.id
 UNION ALL
 SELECT d.id::text,d.task_id::text,v.kind,v.stage,now() + v.delay, NULL,now(),true
 FROM (SELECT id,task_id FROM public.contract_outbox ORDER BY id LIMIT 1) d CROSS JOIN (VALUES
 ('index','parse',interval '0 seconds'),('index','index',interval '1 second'),
 ('failed','parse',interval '0 seconds'),('failed','index',interval '0 seconds'),
 ('index','index',interval '0 seconds')) v(kind,stage,delay)`)
	if err != nil {
		return err
	}
	defer rows.Close()
	encoder := json.NewEncoder(w)
	for rows.Next() {
		var r struct {
			ID, Task, Kind, Stage string
			Due, Now              time.Time
			Published             *time.Time
			Eligible, Fixture     bool
			Combined, Split       events.Envelope
		}
		if err = rows.Scan(&r.ID, &r.Task, &r.Kind, &r.Stage, &r.Due, &r.Published, &r.Now, &r.Fixture); err != nil {
			return err
		}
		r.Eligible = r.Published == nil && !r.Due.After(r.Now)
		if r.Combined, err = events.DocumentEvent(r.ID, r.Task, r.Kind, r.Stage, ""); err != nil {
			return err
		}
		if r.Split, err = events.DocumentEvent(r.ID, r.Task, r.Kind, r.Stage, "contract.index"); err != nil {
			return err
		}
		if err = encoder.Encode(r); err != nil {
			return err
		}
	}
	return rows.Err()
}
