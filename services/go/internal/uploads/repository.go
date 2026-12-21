package uploads

import (
	"context"
	"errors"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
)

type History struct {
	Group    string `json:"group_key"`
	Order    int    `json:"version_order"`
	Previous string `json:"previous,omitempty"`
}

type Spec struct {
	History  *History         `json:"history,omitempty"`
	Target   contracts.Target `json:"target"`
	Filename string           `json:"filename"`
	Size     int64            `json:"size"`
	Digest   string           `json:"sha256,omitempty"`
}

type Session struct {
	Delegation                                 string             `json:"delegation_id,omitempty"`
	MaxBytes                                   int64              `json:"max_upload_bytes,omitempty"`
	Changed                                    time.Time          `json:"-"`
	Receipt                                    *contracts.Receipt `json:"receipt,omitempty"`
	Failure                                    int                `json:"failure,omitempty"`
	ID                                         string             `json:"id"`
	Spec                                       Spec               `json:"spec"`
	State                                      string             `json:"state"`
	Expires                                    time.Time          `json:"expires"`
	SHA                                        string             `json:"sha256,omitempty"`
	tenant, actor, key, version                string
	revision                                   int64
	transfers                                  int
	requestKey, fingerprint, candidate, formal string
	batchRevision                              int
	multipart, handle, merged, resolved        string
	batchID, manifest                          string
	delivery                                   *delivery
	partBytes                                  int64
}

func (s Session) prefix() string { return "uploads/v1/" + s.tenant + "/" + s.ID + "/" }

type Repo struct {
	DB     *pgxpool.Pool
	Budget int64
}

const columns = "id::text,spec,CASE WHEN expires<=now() AND state IN ('waiting','staged','parts','merging') THEN 'expired' ELSE state END,expires,coalesce(sha,''),tenant::text,actor::text,coalesce(object_key,''),coalesce(version_id,''),revision,changed,receipt,failure,transfers,request_key,coalesce(fingerprint,''),coalesce(candidate,''),coalesce(formal_version,''),coalesce(batch_revision,0),coalesce(multipart::text,''),coalesce(provider_id,''),coalesce(merged_version,''),coalesce(part_bytes,0)"

func read(row pgx.Row) (Session, int) {
	var s Session
	err := row.Scan(&s.ID, &s.Spec, &s.State, &s.Expires, &s.SHA, &s.tenant, &s.actor, &s.key, &s.version, &s.revision, &s.Changed, &s.Receipt, &s.Failure, &s.transfers, &s.requestKey, &s.fingerprint, &s.candidate, &s.formal, &s.batchRevision, &s.multipart, &s.handle, &s.merged, &s.partBytes)
	if errors.Is(err, pgx.ErrNoRows) {
		return s, 404
	}
	if err != nil {
		return s, 503
	}
	return s, 0
}

func (r Repo) Get(ctx context.Context, id string) (Session, int) {
	return read(r.DB.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE id=$1", id))
}

// Serialize reservation and idempotency decisions only. Do not hold the lock during I/O.
func (r Repo) Reserve(ctx context.Context, scope contracts.Scope, key string, spec Spec) (Session, int) {
	tx, err := r.DB.Begin(ctx)
	if err != nil {
		return Session{}, 503
	}
	defer tx.Rollback(ctx)
	if code := contracts.Protect(ctx, tx, scope, spec.Target.Library); code != 0 {
		return Session{}, code
	}
	if _, err = tx.Exec(ctx, "SELECT pg_advisory_xact_lock(428190)"); err != nil {
		return Session{}, 503
	}
	s, code := read(tx.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE tenant=$1 AND actor=$2 AND request_key=$3", scope.Tenant, scope.Actor, key))
	if code == 0 {
		if !equal(s.Spec, spec) {
			return Session{}, 409
		}
		return s, 0
	}
	if code != 404 {
		return s, code
	}
	if code = r.CheckBudget(ctx, tx, spec.Size); code != 0 {
		return s, code
	}
	s, code = read(tx.QueryRow(ctx, "INSERT INTO uploads.sessions(id,tenant,actor,request_key,spec,bytes) VALUES($1,$2,$3,$4,$5,$6) RETURNING "+columns, uuid.New(), scope.Tenant, scope.Actor, key, spec, spec.Size))
	if code != 0 || tx.Commit(ctx) != nil {
		return Session{}, 503
	}
	return s, 0
}

// Reserve a full attempt before receiving any bytes. Even a lost response may
// leave a complete prior version in the bucket. One session keeps one random
// key so incomplete transfers can be enumerated by exact key on MinIO.
const usageSQL = "SELECT coalesce(sum(bytes*greatest(transfers,1)),0) FROM uploads.sessions WHERE NOT cleaned"

// CheckBudget is a point-in-time preflight check. Actual reservations always
// repeat it under the transaction advisory lock, after idempotency checks.
func (r Repo) CheckBudget(ctx context.Context, tx pgx.Tx, additional int64) int {
	var used int64
	if tx.QueryRow(ctx, usageSQL).Scan(&used) != nil {
		return 503
	}
	if additional > r.Budget-used {
		return 429
	}
	return 0
}

// All metadata changes lock the upload before checking ACL, item and batch.
// No transaction or pool connection is held during a provider operation.
func (r Repo) transferTx(ctx context.Context, s *Session, change func(pgx.Tx, *Session) int) int {
	tx, err := r.DB.Begin(ctx)
	if err != nil {
		return 503
	}
	defer tx.Rollback(ctx)
	v, code := read(tx.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE id=$1 AND tenant=$2 AND actor=$3 FOR UPDATE", s.ID, s.tenant, s.actor))
	if code != 0 {
		return code
	}
	if !equal(s.Spec, v.Spec) || v.requestKey != s.requestKey {
		return 409
	}
	if code = contracts.Protect(ctx, tx, v.owner(), v.Spec.Target.Library); code != 0 {
		return code
	}
	if code = checkItem(ctx, tx, &v, currentItem); code != 0 {
		return code
	}
	if code = change(tx, &v); code != 0 {
		return code
	}
	if _, ok := platform.Subject(ctx); !ok {
		return 401
	}
	if tx.Commit(ctx) != nil {
		return 503
	}
	*s = v
	return 0
}

func (r Repo) claimTransfer(ctx context.Context, s *Session) int {
	return r.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
		if v.State != "waiting" || v.revision != s.revision {
			return 409
		}
		if v.transfers > 0 {
			if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(428190)"); err != nil {
				return 503
			}
			if code := r.checkAttempt(ctx, tx, *v); code != 0 {
				return code
			}
		}
		if v.key == "" {
			v.key = v.prefix() + uuid.NewString()
		}
		if !v.validKey() {
			return 409
		}
		tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET object_key=$3,multipart=NULL,provider_id=NULL,merged_version=NULL,part_bytes=NULL,
  state='receiving',revision=revision+1,transfers=transfers+1,changed=now()
 WHERE id=$1 AND revision=$2 AND state='waiting' AND expires>clock_timestamp() AND NOT cleaned`, v.ID, v.revision, v.key)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() != 1 {
			return 409
		}
		v.State = "receiving"
		v.multipart, v.handle, v.merged, v.partBytes = "", "", "", 0
		v.revision++
		return 0
	})
}

func (s Session) validKey() bool {
	name, ok := strings.CutPrefix(s.key, s.prefix())
	id, err := uuid.Parse(name)
	return ok && err == nil && id.String() == name
}

func (r Repo) finishTransfer(ctx context.Context, s *Session, next string) int {
	if s.State != "receiving" || (next != "waiting" && next != "staged" && next != "rejected") {
		return 409
	}
	// Lock the session before the batch, just like pause, cancel and the
	// multipart path. A failure can be settled after revocation by CAS alone.
	const finish = `UPDATE uploads.sessions SET state=$3, version_id=NULLIF($4,''),sha=NULLIF($5,''),
 failure=$6,changed=now(),revision=revision+1
 WHERE id=$1 AND revision=$2 AND state='receiving' AND object_key=$7 AND receipt IS NULL AND NOT cleaned
 AND ($3<>'staged' OR expires>clock_timestamp())`
	if next == "staged" {
		return r.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
			tag, err := tx.Exec(ctx, finish, s.ID, s.revision, next, s.version, s.SHA, s.Failure, s.key)
			if err != nil {
				return 503
			}
			if tag.RowsAffected() != 1 {
				return 409
			}
			v.State, v.version, v.SHA, v.Failure = next, s.version, s.SHA, s.Failure
			v.revision++
			return 0
		})
	}
	tag, err := r.DB.Exec(ctx, finish, s.ID, s.revision, next, s.version, s.SHA, s.Failure, s.key)
	if err != nil {
		return 503
	}
	if tag.RowsAffected() != 1 {
		return 409
	}
	s.State = next
	s.revision++
	return 0
}

type Sweeper interface {
	Sweep(context.Context, string, string, bool) (int, error)
}

func (r Repo) Clean(ctx context.Context, b Sweeper, apply bool) (int, int, error) {
	rows, err := r.DB.Query(ctx, "SELECT id::text,tenant::text,state,revision,coalesce(object_key,'')"+` FROM uploads.sessions WHERE NOT cleaned AND
 (state IN ('accepted','rejected','expired') OR (state='cancelled' AND changed<now()-interval '5 minutes') OR (expires<=now() AND (state IN ('waiting','staged') OR (state IN ('parts','merging') AND changed<now()-interval '5 minutes')))
 OR (state='receiving' AND changed<now()-interval '10 minutes')) ORDER BY expires LIMIT 500`)
	if err != nil {
		return 0, 0, err
	}

	sessions, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (Session, error) {
		var s Session
		err := row.Scan(&s.ID, &s.tenant, &s.State, &s.revision, &s.key)
		return s, err
	})
	if err != nil {
		return 0, 0, err
	}
	count, objects := 0, 0
	for _, s := range sessions {
		if s.key != "" && !s.validKey() {
			return count, objects, errors.New("untrusted session storage key")
		}
		if apply && (s.State == "waiting" || s.State == "staged" || s.State == "receiving" || s.State == "parts" || s.State == "merging") {
			tag, err := r.DB.Exec(ctx, "UPDATE uploads.sessions SET state='expired',revision=revision+1 WHERE id=$1 AND revision=$2", s.ID, s.revision)
			if err != nil {
				return count, objects, err
			}
			if tag.RowsAffected() != 1 {
				continue
			}
		}
		n, err := b.Sweep(ctx, s.prefix(), s.key, apply)
		if err != nil {
			return count, objects, err
		}
		if apply {
			if _, err = r.DB.Exec(ctx, "UPDATE uploads.sessions SET cleaned=true WHERE id=$1 AND state IN ('expired','accepted','rejected','cancelled')", s.ID); err != nil {
				return count, objects, err
			}
		}
		count++
		objects += n
	}
	return count, objects, nil
}
