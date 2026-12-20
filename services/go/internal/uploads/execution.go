package uploads

import (
	"context"
	"errors"
	"log/slog"
	"path"
	"strings"
	"time"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/storage"
)

type Results interface {
	Results(context.Context, contracts.Scope, string, []string) (map[string]*contracts.Receipt, int)
}

func (s Session) owner() contracts.Scope { return contracts.Scope{Tenant: s.tenant, Actor: s.actor} }

func (a *Executor) current(ctx context.Context, s *Session) int {
	if s.State != "accepted" {
		return 0
	}
	if s.Receipt == nil || s.fingerprint != s.binding() {
		return 409
	}
	out, code := a.Results.Results(ctx, s.owner(), s.Spec.Target.Library, []string{s.ID})
	if code != 0 {
		return code
	}
	if out[s.ID] == nil {
		return 503
	}
	s.Receipt = out[s.ID]
	return 0
}

type Authorizer interface {
	Check(context.Context, contracts.Target) (contracts.Scope, int)
}

// Executor handles one synchronous operation. Both single uploads and confirmed
// batch rows reach this entry point. The context carries a verified, expiring
// subject, not a bearer token. Transport limits belong to the caller.
type Executor struct {
	Repo      Repo
	Auth      Authorizer
	Results   Results
	Originals *storage.Originals
}

type Outcome string

const (
	Accepted     Outcome = "accepted"
	Reused       Outcome = "reused"
	Rejected     Outcome = "rejected"
	Conflict     Outcome = "conflict"
	Retryable    Outcome = "retryable"
	Uncertain    Outcome = "unknown"
	Unauthorized Outcome = "unauthorized"
	Quarantined  Outcome = "quarantined"
)

type Result struct {
	Outcome Outcome
	Code    int
	Session Session
}

func stopped(code int, state string) Result {
	kind := Retryable
	switch {
	case code == 401 || code == 403 || code == 404:
		kind = Unauthorized
	case state == "unknown" || state == "submitting":
		kind = Uncertain
	case state == "quarantined":
		kind = Quarantined
	case code == 409:
		kind = Conflict
	case code == 422 || state == "rejected" || state == "expired":
		kind = Rejected
	}
	return Result{Outcome: kind, Code: code}
}

func (a *Executor) check(ctx context.Context, s Session) int {
	scope, code := a.Auth.Check(ctx, s.Spec.Target)
	if code != 0 {
		return code
	}
	if s.actor != scope.Actor || s.tenant != scope.Tenant {
		return 404
	}
	return 0
}

// Execute requires a session loaded from the primary. The claim re-reads it
// with row locks and checks subject, immutable binding and item revision.
// A successful return always comes from a durable receipt on the primary.
func (a *Executor) Execute(ctx context.Context, expected Session) Result {
	if _, ok := platform.Subject(ctx); !ok {
		return stopped(401, "")
	}
	s, code := a.Repo.claim(ctx, expected)
	if code != 0 {
		return stopped(code, expected.State)
	}
	if s.State != "accepted" {
		code, fallback := a.archive(ctx, &s)
		if code != 0 {
			// A disconnected caller cannot make a committed receipt disappear.
			// A concurrent transaction must release its row lock before this CAS.
			settle, done := context.WithTimeout(context.WithoutCancel(ctx), 6*time.Second)
			defer done()
			updated, err := a.Repo.settle(settle, s, fallback, code)
			if err != nil {
				return stopped(503, "unknown")
			}
			if updated {
				return stopped(code, fallback)
			}
		}
	}
	return a.confirm(ctx, s)
}

func (a *Executor) confirm(ctx context.Context, s Session) Result {
	current, code := a.Repo.Get(ctx, s.ID)
	if code != 0 {
		return stopped(code, "unknown")
	}
	if code = a.check(ctx, current); code != 0 {
		return stopped(code, "")
	}
	if current.binding() != s.binding() {
		return stopped(409, "")
	}
	if current.State != "accepted" {
		return stopped(409, current.State)
	}
	if code = a.current(ctx, &current); code != 0 {
		return stopped(code, "unknown")
	}
	kind := Accepted
	if current.Receipt.Reused {
		kind = Reused
	}
	return Result{Outcome: kind, Session: current}
}

func (r Repo) settle(ctx context.Context, s Session, next string, code int) (bool, error) {
	tag, err := r.DB.Exec(ctx, `UPDATE uploads.sessions SET state=$3,failure=$4,changed=now(),revision=revision+1,
 version_id=CASE WHEN $3='waiting' THEN NULL ELSE version_id END,
 fingerprint=CASE WHEN $3='waiting' THEN NULL ELSE fingerprint END
 WHERE id=$1 AND revision=$2 AND state='submitting' AND receipt IS NULL`, s.ID, s.revision, next, code)
	return tag.RowsAffected() == 1, err
}

func storageFailure(err error) (int, string) {
	switch {
	case errors.Is(err, storage.ErrStageMissing):
		return 409, "waiting"
	case errors.Is(err, storage.ErrDocument):
		return 422, "rejected"
	case errors.Is(err, storage.ErrIntegrity):
		slog.Error("original integrity failure", "action", "quarantine")
		return 503, "quarantined"
	default:
		return 503, "staged"
	}
}

func failureState(code int) string {
	if code == 409 || code == 422 {
		return "rejected"
	}
	return "staged"
}

func (a *Executor) archive(ctx context.Context, s *Session) (int, string) {
	format := strings.ToLower(strings.TrimPrefix(path.Ext(s.Spec.Filename), "."))
	src := storage.Object{Tenant: s.tenant, Key: s.key, Version: s.version, SHA: s.SHA, Size: s.Spec.Size, Format: format}
	p, err := a.Originals.Prepare(ctx, src, s.candidate)
	if err != nil {
		return storageFailure(err)
	}
	defer p.Discard()
	in := contracts.Submission{Owner: s.owner(), History: s.Spec.History != nil, Target: s.effectiveTarget(), Filename: s.Spec.Filename, Format: format, SHA: s.SHA, Size: s.Spec.Size}
	reuse, err := contracts.CanReuse(ctx, a.Repo.DB, in)
	if err != nil {
		code := databaseFailure("preflight", err)
		return code, failureState(code)
	}
	if !reuse {
		in.ObjectKey = p.Object.Key
		if code := a.Repo.candidate(ctx, s, in.ObjectKey); code != 0 {
			return code, "staged"
		}
		version, err := p.Save(ctx)
		if err != nil {
			return storageFailure(err)
		}
		if code := a.Repo.verified(ctx, s, version); code != 0 {
			if code == 409 {
				return storageFailure(storage.ErrIntegrity)
			}
			return code, "staged"
		}
	}
	start := time.Now()
	code, uncertain := a.Repo.register(ctx, *s, in)
	slog.Info("registration", "elapsed_us", time.Since(start).Microseconds(), "code", code, "uncertain", uncertain)
	if uncertain {
		return 503, "unknown"
	}
	return code, failureState(code)
}
