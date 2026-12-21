package uploads

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/events"
	"docpilot/upload/internal/platform"
)

type Operation struct {
	ID         string `json:"upload_id"`
	Revision   int    `json:"revision,omitempty"`
	SHA        string `json:"sha256,omitempty"`
	Delegation string `json:"delegation_id,omitempty"`
}

type Request struct {
	Confirm bool        `json:"confirm,omitempty"`
	Digest  string      `json:"digest,omitempty"`
	Items   []Operation `json:"items"`
}

type Decision struct {
	ID           string     `json:"upload_id"`
	Delegation   string     `json:"delegation_id,omitempty"`
	Expires      *time.Time `json:"expires,omitempty"`
	Registration string     `json:"registration"`
	StatusURL    string     `json:"status_url"`
}

type delivery struct {
	events.Message
	Grant     string
	Execution int64
	Attempt   int
}

func canonical(id string) bool {
	v, err := uuid.Parse(id)
	return err == nil && v != uuid.Nil && v.String() == id
}
func validSHA(v string) bool {
	if len(v) != sha256.Size*2 {
		return false
	}
	_, err := hex.DecodeString(v)
	return err == nil
}

func (r Request) valid(action, batch string) bool {
	if len(r.Items) == 0 || len(r.Items) > 100 || (action != "delegate" && action != "dispatch" && action != "revoke" && action != "replay") ||
		(batch == "" && (len(r.Items) != 1 || r.Digest != "")) || (batch != "" && (!canonical(batch) || !validSHA(r.Digest))) ||
		r.Confirm != (action == "delegate" || action == "replay") {
		return false
	}
	seen := map[string]bool{}
	for _, op := range r.Items {
		if seen[op.ID] || !canonical(op.ID) || (batch == "" && op.Revision != 0) || (batch != "" && op.Revision < 1) {
			return false
		}
		if action == "delegate" {
			if !validSHA(op.SHA) || op.Delegation != "" {
				return false
			}
		} else if !canonical(op.Delegation) || op.SHA != "" {
			return false
		}
		seen[op.ID] = true
	}
	return true
}

// Apply never trusts a caller-selected queue or actor. All rows are locked in
// stable order and one invalid binding aborts the entire requested subset.
func (r Repo) Apply(ctx context.Context, owner contracts.Scope, batch, action string, req Request) ([]Decision, int) {
	if !req.valid(action, batch) {
		return nil, 422
	}
	sub, ok := platform.Subject(ctx)
	if !ok {
		return nil, 401
	}
	hash := fmt.Sprintf("%x", sha256.Sum256([]byte(sub)))
	tx, err := r.DB.Begin(ctx)
	if err != nil {
		return nil, 503
	}
	defer tx.Rollback(ctx)
	if action == "dispatch" || action == "replay" {
		var enabled bool
		if tx.QueryRow(ctx, `SELECT CASE WHEN $1 THEN batch_admit ELSE single_admit END FROM uploads.flow_gate()`, batch != "").Scan(&enabled) != nil {
			return nil, 503
		}
		if !enabled {
			return nil, 409
		}
	}
	ops := slices.Clone(req.Items)
	slices.SortFunc(ops, func(a, b Operation) int { return strings.Compare(a.ID, b.ID) })
	results := make([]Decision, 0, len(ops))
	for _, op := range ops {
		s, code := read(tx.QueryRow(ctx, "SELECT "+columns+" FROM uploads.sessions WHERE id=$1 AND tenant=$2 AND actor=$3 FOR UPDATE", op.ID, owner.Tenant, owner.Actor))
		if code != 0 {
			return nil, code
		}
		if s.batchRevision != op.Revision || !s.bound() || s.fingerprint != "" && s.binding() != s.fingerprint {
			return nil, 409
		}
		if code = contracts.Protect(ctx, tx, owner, s.Spec.Target.Library); code != 0 {
			return nil, code
		}
		use := currentItem
		if action == "revoke" {
			use = revokeItem
		}
		if code = checkItem(ctx, tx, &s, use); code != 0 {
			return nil, code
		}
		if s.batchID != batch || s.manifest != req.Digest {
			return nil, 409
		}
		out := Decision{ID: s.ID, Delegation: op.Delegation, StatusURL: "/api/uploads/" + s.ID}
		switch action {
		case "delegate":
			if !strings.EqualFold(op.SHA, s.SHA) {
				return nil, 409
			}
			code = grant(ctx, tx, s, hash, &out)
		case "revoke":
			code = revoke(ctx, tx, &s, op.Delegation, hash)
		default:
			code = s.dispatch(ctx, tx, op.Delegation, hash, action == "replay")
		}
		if code != 0 {
			return nil, code
		}
		out.Registration = Status(s.State, s.Receipt).Registration
		results = append(results, out)
	}
	if _, ok = platform.Subject(ctx); !ok {
		return nil, 401
	}
	if err = tx.Commit(ctx); err != nil {
		return nil, databaseFailure("dispatch", err)
	}
	return results, 0
}

func (s Session) action() string {
	if s.Spec.Target.Create != nil {
		return "create"
	}
	return "append"
}

func grant(ctx context.Context, tx pgx.Tx, s Session, hash string, out *Decision) int {
	if !slices.Contains([]string{"staged", "stopped", "dead", "blocked", "queued", "submitting", "retry", "unknown", "paused"}, s.State) {
		return 409
	}
	if _, err := tx.Exec(ctx, `UPDATE uploads.delegations SET revoked_at=clock_timestamp() WHERE session_id=$1 AND revoked_at IS NULL AND (expires_at<=clock_timestamp() OR binding<>$2 OR subject_hash<>$3 OR EXISTS(
 SELECT 1 FROM uploads.dispatches d WHERE d.session_id=$1 AND d.delegation_id=delegations.id AND d.state IN ('stopped','dead')))`, s.ID, s.binding(), hash); err != nil {
		return 503
	}
	var deadline time.Time
	err := tx.QueryRow(ctx, `SELECT id::text,expires_at FROM uploads.delegations WHERE session_id=$1 AND revoked_at IS NULL AND binding=$2 AND subject_hash=$3`, s.ID, s.binding(), hash).Scan(&out.Delegation, &deadline)
	if errors.Is(err, pgx.ErrNoRows) {
		// Do not substitute a grant under a live delivery. The primary
		// must first settle the old delegation or the caller can revoke it.
		if s.State != "staged" && s.State != "stopped" && s.State != "dead" {
			return 409
		}
		out.Delegation = uuid.NewString()
		err = tx.QueryRow(ctx, `INSERT INTO uploads.delegations(id,session_id,binding,subject_hash,tenant,actor,library,target,action,stage_version,sha,batch,manifest,item_revision,expires_at)
  VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,NULLIF($12,'')::uuid,NULLIF($13,''),NULLIF($14,0),now()+interval '2 hours') RETURNING expires_at`,
			out.Delegation, s.ID, s.binding(), hash, s.tenant, s.actor, s.Spec.Target.Library, s.Spec.Target, s.action(), s.version, s.SHA, s.batchID, s.manifest, s.batchRevision).Scan(&deadline)
	}
	if err != nil {
		return databaseFailure("grant", err)
	}
	out.Expires = &deadline
	return 0
}

// No message or service identity can substitute for this durable proof.
// The session lock also serializes revocation and control requests.
func (s Session) verifyGrant(ctx context.Context, tx pgx.Tx, id, subject string, worker bool) int {
	var valid bool
	expression := "subject_hash=$14"
	if worker {
		expression = "uploads.delegated_editor(tenant,actor,library,subject_hash) AND $14::text=''"
	}
	err := tx.QueryRow(ctx, "SELECT "+expression+` FROM uploads.delegations
 WHERE session_id=$1 AND id=$2 AND binding=$3 AND tenant=$4 AND actor=$5 AND library=$6
 AND target=$7::jsonb AND action=$8 AND stage_version=$9 AND sha=$10
 AND coalesce(batch::text,'')=$11 AND coalesce(item_revision,0)=$12 AND coalesce(manifest,'')=$13
 AND revoked_at IS NULL AND expires_at>clock_timestamp()`, s.ID, id, s.binding(), s.tenant, s.actor, s.Spec.Target.Library,
		s.Spec.Target, s.action(), s.version, s.SHA, s.batchID, s.batchRevision, s.manifest, subject).Scan(&valid)
	if errors.Is(err, pgx.ErrNoRows) {
		return 409
	}
	if err != nil {
		return databaseFailure("verify grant", err)
	}
	if !valid {
		return 403
	}
	return 0
}

func revoke(ctx context.Context, tx pgx.Tx, s *Session, id, hash string) int {
	tag, err := tx.Exec(ctx, `UPDATE uploads.delegations SET revoked_at=coalesce(revoked_at,clock_timestamp())
 WHERE id=$1 AND session_id=$2 AND binding=$3 AND subject_hash=$4`, id, s.ID, s.binding(), hash)
	if err != nil {
		return 503
	}
	if tag.RowsAffected() != 1 {
		return 409
	}
	// Revoking an exhausted grant must never turn replay into dispatch.
	if s.State == "accepted" || s.State == "cancelled" || s.State == "dead" {
		return 0
	}
	tag, err = tx.Exec(ctx, `UPDATE uploads.dispatches SET state='stopped',reason='revoked',lease_until=NULL,changed_at=clock_timestamp()
 WHERE session_id=$1 AND delegation_id=$2 AND state NOT IN ('accepted','stopped')`, s.ID, id)
	if err != nil {
		return 503
	}
	if tag.RowsAffected() == 1 {
		return setState(ctx, tx, s, "stopped", 403)
	}
	return 0
}

func setState(ctx context.Context, tx pgx.Tx, s *Session, state string, code int) int {
	tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state=$2,changed=clock_timestamp(),revision=revision+1,failure=$3,fingerprint=$4
 WHERE id=$1 AND revision=$5 AND receipt IS NULL AND NOT cleaned`, s.ID, state, code, s.binding(), s.revision)
	if err != nil {
		return databaseFailure("set state", err)
	}
	if tag.RowsAffected() != 1 {
		return 409
	}
	s.State = state
	s.revision++
	return 0
}

func (s *Session) dispatch(ctx context.Context, tx pgx.Tx, grantID, subject string, replay bool) int {
	if s.State == "accepted" {
		var exists bool
		if tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM uploads.dispatches WHERE session_id=$1 AND delegation_id=$2 AND state='accepted')`, s.ID, grantID).Scan(&exists) != nil {
			return 503
		}
		if !exists {
			return 409
		}
		return 0
	}
	if code := s.verifyGrant(ctx, tx, grantID, subject, false); code != 0 {
		return code
	}
	if !slices.Contains([]string{"staged", "stopped", "dead"}, s.State) {
		if !slices.Contains([]string{"queued", "submitting", "blocked", "retry", "paused", "unknown"}, s.State) {
			return 409
		}
		var same bool
		if tx.QueryRow(ctx, "SELECT delegation_id=$2 AND binding=$3 FROM uploads.dispatches WHERE session_id=$1", s.ID, grantID, s.binding()).Scan(&same) != nil {
			return 503
		}
		if !same {
			return 409
		}
		return 0
	}
	if (s.State == "dead") != replay {
		return 409
	}
	kind := events.Single
	if s.batchID != "" {
		kind = events.Batch
	}
	tag, err := tx.Exec(ctx, `INSERT INTO uploads.dispatches(session_id,delegation_id,tenant,batch,item_revision,kind,binding,state)
 VALUES($1,$2,$3,NULLIF($4,'')::uuid,NULLIF($5,0),$6,$7,'blocked')
 ON CONFLICT(session_id) DO UPDATE SET delegation_id=EXCLUDED.delegation_id,binding=EXCLUDED.binding,attempts=0,reason='',state='blocked',changed_at=now(),lease_until=NULL
 WHERE dispatches.state IN ('stopped','dead') AND dispatches.delegation_id<>EXCLUDED.delegation_id
 AND (dispatches.binding=EXCLUDED.binding OR dispatches.reason='stage_missing')`, s.ID, grantID, s.tenant, s.batchID, s.batchRevision, kind, s.binding())
	if err != nil {
		return databaseFailure("dispatch row", err)
	}
	if tag.RowsAffected() != 1 {
		return 409
	}
	if code := checkHistory(ctx, tx, s, s.batchID); code != 0 {
		if code == predecessorPending {
			return setState(ctx, tx, s, "blocked", 0)
		}
		if code == 409 && s.Spec.History != nil {
			return s.stop(ctx, tx, "rejected", "target_conflict", 409)
		}
		return code
	}
	return s.schedule(ctx, tx, "queued", "", 0, 0)
}

// Only business retries allocate a fresh event and generation. Publisher
// retries retain both. The session stays protected from staging cleanup.
func (s *Session) schedule(ctx context.Context, tx pgx.Tx, state, reason string, code int, delay time.Duration) int {
	msg := events.Message{Schema: 1, ID: uuid.NewString(), Session: s.ID, Batch: s.batchID, Revision: s.batchRevision}
	var due time.Time
	err := tx.QueryRow(ctx, `UPDATE uploads.dispatches SET state=$2,reason=$3,event_id=$4,generation=generation+1,
 next_at=clock_timestamp()+$5*interval '1 millisecond',lease_until=NULL,queued_at=clock_timestamp(),changed_at=clock_timestamp()
 WHERE session_id=$1 AND state<>'accepted' RETURNING generation,next_at`, s.ID, state, reason, msg.ID, delay.Milliseconds()).Scan(&msg.Generation, &due)
	if err != nil {
		return databaseFailure("schedule", err)
	}
	if err = events.Enqueue(ctx, tx, s.tenant, msg, due, state == "dead"); err != nil {
		return databaseFailure("import outbox", err)
	}
	return setState(ctx, tx, s, state, code)
}
