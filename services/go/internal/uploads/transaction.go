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
	"docpilot/upload/internal/platform"
)

const (
	submitTimeout = 90 * time.Second
	staleAttempt  = 2 * time.Minute
)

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
	return s.Spec.Target.Create == nil && RequestKey.MatchString(s.requestKey)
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
	if code = contracts.Protect(ctx, tx, s.owner(), s.Spec.Target.Library); code != 0 {
		return Session{}, code
	}
	if !s.bound() || s.binding() != expected.binding() || s.fingerprint != "" && s.fingerprint != s.binding() {
		return Session{}, 409
	}
	if s.batchRevision > 0 {
		var ok bool
		err := tx.QueryRow(ctx, `SELECT true FROM uploads.items i JOIN uploads.batches b ON b.id=i.batch
   WHERE i.session_id=$1 AND i.revision=$2 AND i.spec=$3::jsonb AND i.issue=''
   AND b.actor=$4 AND b.tenant=$5 AND b.library=$6 AND b.confirmed IS NOT NULL FOR SHARE OF i,b`,
			s.ID, s.batchRevision, s.Spec, s.actor, s.tenant, s.Spec.Target.Library).Scan(&ok)
		if errors.Is(err, pgx.ErrNoRows) {
			return Session{}, 409
		}
		if err != nil {
			return Session{}, 503
		}
	}
	return s, 0
}

func canClaim(s Session, now time.Time) bool {
	switch s.State {
	case "staged":
		return now.Before(s.Expires)
	case "submitting":
		return !now.Before(s.Changed.Add(staleAttempt))
	case "unknown":
		return true // only after a successful SELECT ... FOR UPDATE
	default:
		return false
	}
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
	if s.State == "accepted" {
		if s.Receipt == nil || s.fingerprint == "" {
			return Session{}, 503
		}
		return s, 0
	}
	if !canClaim(s, time.Now()) || s.revision != expected.revision {
		return Session{}, 409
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
 AND (candidate IS NULL OR candidate=$3) RETURNING id,revision)
 INSERT INTO uploads.candidates(session_id,attempt,object_key) SELECT id,revision,$3 FROM owner
 ON CONFLICT(object_key) DO UPDATE SET attempt=EXCLUDED.attempt,verified=NULL
 WHERE uploads.candidates.session_id=EXCLUDED.session_id AND uploads.candidates.attempt<=EXCLUDED.attempt`, s.ID, s.revision, key)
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
 AND (c.formal_version IS NULL OR c.formal_version=$4)`, s.ID, s.revision, s.candidate, version)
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
	if _, ok := platform.Subject(ctx); !ok {
		return 401, false
	}
	if err = tx.Commit(ctx); err != nil {
		return databaseFailure("commit", err), true
	}
	return 0, false
}
