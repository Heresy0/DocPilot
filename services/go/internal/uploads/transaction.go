package uploads

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log/slog"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"docpilot/upload/internal/contracts"
)

const submitTimeout = 90 * time.Second

// Keep the request and stage binding immutable across retries. No transient
// status, mutable task data, storage credentials or timestamps in this digest.
func (s Session) binding() string {
	data, _ := json.Marshal([]any{"v1", s.ID, s.tenant, s.actor, s.requestKey, s.batchRevision, s.Spec, s.key, s.version, s.SHA})
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func (s Session) bound() bool {
	if !s.Spec.Target.Normalize() || !s.validKey() || s.version == "" || s.version == "null" || len(s.SHA) != 64 || s.Spec.Validate(50<<20) != 0 {
		return false
	}
	if s.Spec.Digest != "" && !strings.EqualFold(s.Spec.Digest, s.SHA) {
		return false
	}
	if s.batchRevision > 0 {
		return s.requestKey == "batch:"+s.ID
	}
	return s.Spec.History == nil && s.Spec.Target.FromRow == "" && s.Spec.Target.Create == nil && RequestKey.MatchString(s.requestKey)
}

// Both the short claim and the business transaction use this lock order.
// A delayed submitter must observe the original, committed operation or lose
// the generation check before it can touch a business row.
func locked(ctx context.Context, tx pgx.Tx, expected Session) (Session, int) {
	row := tx.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE id=$1 AND tenant=$2 AND actor=$3 FOR UPDATE", expected.ID, expected.tenant, expected.actor)
	s, code := read(row)
	if code != 0 {
		return Session{}, code
	}
	s.delivery = expected.delivery
	if s.delivery == nil {
		return Session{}, 401
	}
	if !s.bound() || s.binding() != expected.binding() || s.fingerprint != s.binding() || s.revision != expected.revision {
		return Session{}, 409
	}
	if code = s.checkExecution(ctx, tx); code != 0 {
		return Session{}, code
	}
	return s, 0
}

func canClaim(s Session) bool {
	return s.delivery != nil && (s.State == "queued" || s.State == "retry")
}

func (r Repo) claim(ctx context.Context, expected Session) (Session, int) {
	tx, err := r.DB.Begin(ctx)
	if err != nil {
		return Session{}, 503
	}
	defer tx.Rollback(ctx)
	s, code := locked(ctx, tx, expected)
	if code != 0 {
		return Session{}, code
	}
	if !canClaim(s) {
		return Session{}, 409
	}
	ticket := s.delivery
	err = tx.QueryRow(ctx, `UPDATE uploads.dispatches SET state='running',execution=execution+1,attempts=attempts+1,
 claimed_at=clock_timestamp(),changed_at=clock_timestamp(),lease_until=clock_timestamp()+interval '2 minutes'
 WHERE session_id=$1 AND event_id=$2 AND generation=$3 AND state IN ('queued','retry') AND next_at<=clock_timestamp()
 RETURNING execution,attempts`, s.ID, ticket.ID, ticket.Generation).Scan(&ticket.Execution, &ticket.Attempt)
	if err != nil {
		return Session{}, databaseFailure("lease", err)
	}
	s.fingerprint = s.binding()
	tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state='submitting',failure=0,fingerprint=$3,revision=revision+1,changed=now()
 WHERE id=$1 AND revision=$2 AND receipt IS NULL AND NOT cleaned`, s.ID, s.revision, s.fingerprint)
	if err != nil {
		return Session{}, 503
	}
	if tag.RowsAffected() != 1 {
		return Session{}, 409
	}
	if tx.Commit(ctx) != nil {
		return Session{}, 503
	}
	s.revision++
	s.State = "submitting"
	s.Failure = 0
	return s, 0
}

// Persist the random candidate before linking the local file. Subsequent
// generations reuse that same key and must fully validate any earlier PUT.
func (r Repo) candidate(ctx context.Context, s *Session, key string) int {
	tag, err := r.DB.Exec(ctx, `WITH owner AS (
 UPDATE uploads.sessions SET candidate=$3 WHERE id=$1 AND revision=$2 AND state='submitting'
 AND (candidate IS NULL OR candidate=$3) AND EXISTS (
   SELECT 1 FROM uploads.dispatches d WHERE d.session_id=$1 AND d.state='running'
   AND d.execution=$4 AND d.generation=$5 AND d.lease_until>clock_timestamp())
 RETURNING id,revision)
 INSERT INTO uploads.candidates(session_id,attempt,object_key) SELECT id,revision,$3 FROM owner
 ON CONFLICT(object_key) DO UPDATE SET attempt=EXCLUDED.attempt,verified=NULL
 WHERE uploads.candidates.session_id=EXCLUDED.session_id AND uploads.candidates.attempt<=EXCLUDED.attempt`, s.ID, s.revision, key, s.delivery.Execution, s.delivery.Generation)
	if err != nil {
		return 503
	}
	if tag.RowsAffected() != 1 {
		return 409
	}
	s.candidate = key
	return 0
}

func databaseFailure(stage string, err error) int {
	var pg *pgconn.PgError
	code := "connection"
	if errors.As(err, &pg) {
		code = pg.Code
	}
	slog.Warn("registration failed", "stage", stage, "sqlstate", code)
	return contracts.Failure(err)
}

// verified records the exact remote version outside the registration tx, so
// SQL rollback or a process exit is still visible to the inventory checker.
func (r Repo) verified(ctx context.Context, s *Session, version string) int {
	tag, err := r.DB.Exec(ctx, `UPDATE uploads.candidates c SET verified=now(),formal_version=$4
 FROM uploads.sessions u WHERE u.id=$1 AND u.revision=$2 AND u.state='submitting'
 AND u.candidate=$3 AND c.session_id=u.id AND c.object_key=u.candidate AND c.attempt=u.revision
 AND (c.formal_version IS NULL OR c.formal_version=$4) AND EXISTS (
 SELECT 1 FROM uploads.dispatches d WHERE d.session_id=$1 AND d.state='running'
 AND d.execution=$5 AND d.generation=$6 AND d.lease_until>clock_timestamp())`, s.ID, s.revision, s.candidate, version, s.delivery.Execution, s.delivery.Generation)
	if err != nil {
		return 503
	}
	if tag.RowsAffected() != 1 {
		return 409
	}
	s.formal = version
	return 0
}

// register is the sole COMMIT boundary for business data and acceptance.
func (r Repo) register(ctx context.Context, expected Session, in contracts.Submission) (int, bool) {
	tx, err := r.DB.Begin(ctx)
	if err != nil {
		return 503, false
	}
	defer tx.Rollback(ctx)
	s, code := locked(ctx, tx, expected)
	if code != 0 {
		return code, false
	}
	if s.State != "submitting" || s.revision != expected.revision || s.Receipt != nil || s.fingerprint != expected.fingerprint || s.candidate != expected.candidate {
		return 409, false
	}
	var version *string
	if s.resolved != expected.resolved || in.Target.Contract != s.effectiveTarget().Contract || in.Target.FromRow != "" || in.History != (s.Spec.History != nil) {
		return 409, false
	}
	if in.ObjectKey != "" {
		if in.ObjectKey != s.candidate || expected.formal == "" {
			return 409, false
		}
		err = tx.QueryRow(ctx, `SELECT formal_version FROM uploads.candidates WHERE session_id=$1 AND object_key=$2
   AND verified IS NOT NULL AND formal_version=$3 AND attempt=$4 FOR SHARE`, s.ID, s.candidate, expected.formal, s.revision).Scan(&version)
		if err != nil {
			return databaseFailure("candidate", err), false
		}
	}
	result, err := contracts.Register(ctx, tx, in)
	if err != nil {
		return databaseFailure("contract", err), false
	}
	if result.Reused {
		version = nil
	}
	tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state='accepted',accepted_at=now(),changed=now(),
 receipt=$3,formal_version=$4,revision=revision+1,failure=0
 WHERE id=$1 AND revision=$2 AND state='submitting' AND fingerprint=$5 AND receipt IS NULL`, s.ID, s.revision, result, version, s.fingerprint)
	if err != nil {
		return databaseFailure("receipt", err), false
	}
	if tag.RowsAffected() != 1 {
		return 409, false
	}
	// Complete the dispatch and the business receipt in precisely the same
	// commit. Check the wall clock after any slow statement or blocking lock.
	if code = s.finishDelivery(ctx, tx); code != 0 {
		return code, false
	}
	if err = tx.Commit(ctx); err != nil {
		return databaseFailure("commit", err), true
	}
	return 0, false
}
