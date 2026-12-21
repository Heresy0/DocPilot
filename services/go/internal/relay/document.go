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

// 5A preserves the original task FK, the document worker body and Python's
// lock-through-confirm protocol. A gate handoff waits for all in-flight SQL.
func (s Service) document(parent context.Context, p Publisher) (bool, error) {
	ctx, cancel := context.WithTimeout(parent, 8*time.Second)
	defer cancel()
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer tx.Rollback(ctx)
	var owner string
	if err = tx.QueryRow(ctx, `SELECT document_owner FROM uploads.flow_gate()`).Scan(&owner); err != nil || owner != "go" {
		return false, err
	}
	var id, task, kind, stage string
	var due time.Time
	err = tx.QueryRow(ctx, `SELECT o.id::text,o.task_id::text,o.kind,t.stage,o.available_at
 FROM public.contract_outbox o JOIN public.contract_tasks t ON t.id=o.task_id
 WHERE o.published_at IS NULL AND o.available_at<=now()
 ORDER BY o.available_at,o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED`).Scan(&id, &task, &kind, &stage, &due)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	e, err := events.DocumentEvent(id, task, kind, stage, s.IndexQueue)
	if err != nil {
		return false, err
	}
	if err = publish(ctx, p, events.Document, e, due, 1); err != nil {
		return false, err
	}
	if _, err = tx.Exec(ctx, `UPDATE public.contract_outbox SET published_at=clock_timestamp() WHERE id=$1`, id); err != nil {
		return false, err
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
