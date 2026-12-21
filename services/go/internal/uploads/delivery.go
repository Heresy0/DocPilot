package uploads

import (
	"context"
	"errors"
	"math/rand/v2"
	"time"

	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/events"
)

type Disposition int

const (
	RetryDelivery Disposition = iota
	Acknowledge
	DeadLetter
)

const maxAttempts = 4

// SQL clocks are authoritative for execution leases and delegation expiry.
func (s *Session) checkExecution(ctx context.Context, tx pgx.Tx) int {
	t := s.delivery
	var eligible bool
	err := tx.QueryRow(ctx, `SELECT uploads.writer_mode(true)='async' AND
 CASE WHEN $1 THEN batch_consume ELSE single_consume END FROM uploads.flow_gate()`, s.batchRevision > 0).Scan(&eligible)
	if err != nil {
		return databaseFailure("flow gate", err)
	}
	if !eligible {
		return 423
	}
	if code := checkItem(ctx, tx, s, executeItem); code != 0 {
		return code
	}
	if s.batchID != t.Batch || s.batchRevision != t.Revision {
		return 409
	}
	err = tx.QueryRow(ctx, `SELECT (CASE WHEN $6=0 THEN state IN ('queued','retry') AND next_at<=clock_timestamp()
 ELSE state='running' AND execution=$6 AND lease_until>clock_timestamp() END)
 FROM uploads.dispatches WHERE session_id=$1 AND delegation_id=$2 AND event_id=$3 AND generation=$4 AND binding=$5
 AND kind=$7 AND tenant=$8 AND coalesce(batch::text,'')=$9 AND coalesce(item_revision,0)=$10 FOR UPDATE`,
		s.ID, t.Grant, t.ID, t.Generation, s.binding(), t.Execution, t.Kind(), s.tenant, t.Batch, t.Revision).Scan(&eligible)
	if errors.Is(err, pgx.ErrNoRows) || err == nil && !eligible {
		return 409
	}
	if err != nil {
		return databaseFailure("delivery", err)
	}
	code := s.verifyGrant(ctx, tx, t.Grant, "", true)
	if code == 409 {
		return 403
	}
	return code
}

func (s Session) finishDelivery(ctx context.Context, tx pgx.Tx) int {
	t := s.delivery
	tag, err := tx.Exec(ctx, `UPDATE uploads.dispatches d SET state='accepted',finished_at=clock_timestamp(),
 changed_at=clock_timestamp(),lease_until=NULL,reason='' FROM uploads.delegations g
 WHERE d.session_id=$1 AND d.generation=$2 AND d.execution=$3 AND d.state='running' AND d.lease_until>clock_timestamp()
 AND g.id=d.delegation_id AND g.revoked_at IS NULL AND g.expires_at>clock_timestamp() AND g.binding=$4`,
		s.ID, t.Generation, t.Execution, s.binding())
	if err != nil {
		return databaseFailure("finish delivery", err)
	}
	if tag.RowsAffected() != 1 {
		return 403
	}
	return 0
}

// Consume receives an already schema-checked envelope. A message can arrive
// twice, on the wrong subscription, or before the publisher records a confirm.
func (a *Executor) Consume(ctx context.Context, m events.Message) Disposition {
	ctx, cancel := context.WithTimeout(ctx, submitTimeout)
	defer cancel()
	tx, err := a.Repo.DB.Begin(ctx)
	if err != nil {
		return RetryDelivery
	}
	defer tx.Rollback(ctx)
	saved, dead, err := events.Lookup(ctx, tx, m.ID)
	pending := errors.Is(err, events.ErrPending)
	if errors.Is(err, events.ErrEnvelope) || (err == nil || pending) && (saved != m || dead) {
		return DeadLetter
	}
	if pending {
		return Acknowledge
	}
	if err != nil {
		return RetryDelivery
	}
	s, code := read(tx.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE id=$1", m.Session))
	if code != 0 {
		return RetryDelivery
	}
	ticket := &delivery{Message: m}
	var state string
	var due bool
	err = tx.QueryRow(ctx, `SELECT state,delegation_id::text,next_at<=clock_timestamp() FROM uploads.dispatches WHERE session_id=$1 AND generation=$2 AND event_id=$3`, m.Session, m.Generation, m.ID).Scan(&state, &ticket.Grant, &due)
	if errors.Is(err, pgx.ErrNoRows) {
		return Acknowledge
	}
	if err != nil {
		return RetryDelivery
	}
	if state == "accepted" && (s.Receipt == nil || s.State != "accepted") {
		return RetryDelivery
	}
	if state != "queued" && state != "retry" {
		// A running operation is protected by a durable lease and recovery scan.
		return Acknowledge
	}
	if !due || tx.Commit(ctx) != nil {
		return RetryDelivery
	}
	s.delivery = ticket
	result := a.Execute(ctx, s)
	if result.Code == 0 {
		return Acknowledge
	}
	if result.Code == 423 {
		return RetryDelivery
	}
	// A lost COMMIT reply is resolved by taking the very same primary lock.
	// Never settle another worker's newer execution, even under redelivery.
	settle, done := context.WithTimeout(context.WithoutCancel(ctx), 8*time.Second)
	defer done()
	return a.Repo.settleDelivery(settle, ticket, result)
}

func backoff(attempt int) time.Duration {
	return time.Second<<min(max(0, attempt-1), 6) + time.Duration(rand.Int64N(int64(500*time.Millisecond)))
}

func (r Repo) settleDelivery(ctx context.Context, t *delivery, result Result) Disposition {
	tx, err := r.DB.Begin(ctx)
	if err != nil {
		return RetryDelivery
	}
	defer tx.Rollback(ctx)
	s, code := read(tx.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE id=$1 FOR UPDATE", t.Session))
	if code != 0 {
		return RetryDelivery
	}
	var state string
	var execution int64
	var attempts int
	var live bool
	err = tx.QueryRow(ctx, `SELECT state,execution,attempts,coalesce(lease_until>clock_timestamp(),false) FROM uploads.dispatches WHERE session_id=$1 AND generation=$2 AND event_id=$3 FOR UPDATE`, t.Session, t.Generation, t.ID).Scan(&state, &execution, &attempts, &live)
	if errors.Is(err, pgx.ErrNoRows) {
		return Acknowledge
	}
	if err != nil {
		return RetryDelivery
	}
	if state == "accepted" {
		if s.State == "accepted" && s.Receipt != nil && s.binding() == s.fingerprint {
			return Acknowledge
		}
		return RetryDelivery
	}
	if state == "running" && (!live || execution != t.Execution) || state != "running" && state != "queued" && state != "retry" {
		return Acknowledge
	}
	if state != "running" && t.Execution != 0 {
		return RetryDelivery
	}
	// SQL failures before any claim may be outages. Let the broker redeliver
	// instead of consuming a retry budget for a job never claimed.
	if state != "running" && result.Code >= 500 {
		return RetryDelivery
	}
	s.batchID = t.Batch
	if s.batchRevision != t.Revision {
		return DeadLetter
	}
	switch {
	case result.Code == 401 || result.Code == 403 || result.Code == 404:
		code = s.stop(ctx, tx, "stopped", "authorization", 403)
	case result.fallback == "quarantined":
		code = s.stop(ctx, tx, "quarantined", "integrity", 503)
	case result.fallback == "waiting":
		code = s.stop(ctx, tx, "waiting", "stage_missing", 409)
	case result.Code == 409 || result.Code == 422:
		code = s.stop(ctx, tx, "rejected", "rejected", result.Code)
	case attempts >= maxAttempts:
		code = s.schedule(ctx, tx, "dead", "attempts_exhausted", 503, 0)
	default:
		code = s.schedule(ctx, tx, "retry", "temporary", 503, backoff(attempts))
	}
	if code != 0 || tx.Commit(ctx) != nil {
		return RetryDelivery
	}
	return Acknowledge
}
func (s *Session) stop(ctx context.Context, tx pgx.Tx, state, reason string, code int) int {
	if _, err := tx.Exec(ctx, `UPDATE uploads.dispatches SET state='stopped',reason=$2,changed_at=clock_timestamp(),lease_until=NULL WHERE session_id=$1 AND state<>'accepted'`, s.ID, reason); err != nil {
		return 503
	}
	if state == "waiting" {
		_, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state='waiting',failure=409,fingerprint=NULL,version_id=NULL,revision=revision+1,changed=now() WHERE id=$1 AND receipt IS NULL`, s.ID)
		if err != nil {
			return 503
		}
		return 0
	}
	return setState(ctx, tx, s, state, code)
}

// Recover scans only exceptional/blocked dispatches. Normal business execution
// is exclusively driven by RabbitMQ. Scheduling always retains the operation.
func (r Repo) Recover(ctx context.Context) (bool, error) {
	tx, err := r.DB.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer tx.Rollback(ctx)
	var id string
	err = tx.QueryRow(ctx, `SELECT s.id::text FROM uploads.sessions s JOIN uploads.dispatches d ON d.session_id=s.id
 LEFT JOIN uploads.batches b ON b.id=d.batch CROSS JOIN uploads.flow f
 WHERE (CASE WHEN d.kind='single' THEN f.single_consume ELSE f.batch_consume END) AND s.receipt IS NULL AND (b.id IS NULL OR b.status='active') AND
 ((d.state='running' AND d.lease_until<=now()) OR
 (d.state IN ('blocked','paused') AND d.next_at<=now()) OR
 (d.state IN ('queued','retry') AND d.next_at<now()-interval '5 minutes' AND EXISTS (
 SELECT 1 FROM uploads.import_events o WHERE o.event_id=d.event_id AND o.published_at<now()-interval '5 minutes')))
 ORDER BY d.next_at,s.id LIMIT 1 FOR UPDATE OF s SKIP LOCKED`).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	s, code := read(tx.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE id=$1", id))
	if code != 0 {
		return false, errors.New("recovery read")
	}
	var state, grant string
	var attempts int
	if err = tx.QueryRow(ctx, "SELECT state,delegation_id::text,attempts FROM uploads.dispatches WHERE session_id=$1 FOR UPDATE", id).Scan(&state, &grant, &attempts); err != nil {
		return false, err
	}
	var enabled bool
	if err = tx.QueryRow(ctx, `SELECT uploads.writer_mode(true)='async' AND CASE WHEN $1 THEN batch_consume ELSE single_consume END FROM uploads.flow_gate()`, s.batchRevision > 0).Scan(&enabled); err != nil || !enabled {
		return false, err
	}
	s.delivery = &delivery{}
	if code = checkItem(ctx, tx, &s, currentItem); code == 0 {
		code = s.verifyGrant(ctx, tx, grant, "", true)
	}
	switch {
	case code == 503:
		return false, errors.New("recovery authorization")
	case code != 0 || !s.bound() || s.binding() != s.fingerprint:
		code = s.stop(ctx, tx, "stopped", "authorization", 403)
	case attempts >= maxAttempts:
		code = s.schedule(ctx, tx, "dead", "attempts_exhausted", 503, 0)
	default:
		code = checkHistory(ctx, tx, &s, s.batchID)
		if code == predecessorPending {
			_, err = tx.Exec(ctx, "UPDATE uploads.dispatches SET next_at=now()+interval '2 seconds' WHERE session_id=$1", id)
			if err != nil {
				return false, err
			}
			return true, tx.Commit(ctx)
		}
		if code == 409 {
			code = s.stop(ctx, tx, "rejected", "target_conflict", 409)
		} else if code == 0 {
			code = s.schedule(ctx, tx, "queued", "recovery", 0, 0)
		}
	}
	if code != 0 {
		return false, errors.New("recovery not committed")
	}
	return true, tx.Commit(ctx)
}
