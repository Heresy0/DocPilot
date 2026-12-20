package contracts

import (
	"context"
	"errors"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

// Submission contains only normalized, server-verified data. Tenant and actor
// come from the locked upload, with ACLs rechecked on the same transaction.
type Submission struct {
	History                          bool
	Owner                            Scope
	Target                           Target
	Filename, Format, SHA, ObjectKey string
	Size                             int64
}

var (
	ErrConflict   = errors.New("target or fields changed")
	ErrHidden     = errors.New("inaccessible contract")
	ErrIncomplete = errors.New("missing verified original or task")
)

func Failure(err error) int {
	var db *pgconn.PgError
	switch {
	case errors.Is(err, ErrHidden):
		return 404
	case errors.Is(err, ErrConflict), errors.As(err, &db) && db.Code == "23505":
		return 409
	default:
		return 503
	}
}

// Find reusable content only within this exact contract. A missing task is a
// reconciliation problem, never a reason to create another version.
func prior(ctx context.Context, q queryer, in Submission) (*Receipt, error) {
	t := in.Target
	if t.Create != nil {
		return nil, nil
	}
	r := Receipt{Reused: true, Contract: t.Contract}
	var same bool
	f := t.Fields
	err := q.QueryRow(ctx, `SELECT v.id::text,v.number,v.state,coalesce(task.id::text,''),coalesce(task.status,''),
 coalesce(c.current_version_id=v.id,false),
 v.size_bytes=$5 AND v.file_format=$6 AND
 ($7::text IS NULL OR v.party_a IS NOT DISTINCT FROM $7) AND
 ($8::text IS NULL OR v.party_b IS NOT DISTINCT FROM $8) AND
 ($9::text IS NULL OR v.amount IS NOT DISTINCT FROM $9::text::numeric) AND
 ($10::text IS NULL OR v.currency IS NOT DISTINCT FROM $10) AND
 ($11::text IS NULL OR v.signed_on IS NOT DISTINCT FROM $11::text::date) AND
 ($12::text IS NULL OR v.expires_on IS NOT DISTINCT FROM $12::text::date)
 FROM public.contract_versions v JOIN public.contracts c
 ON c.id=v.contract_id AND c.tenant_id=v.tenant_id AND c.knowledge_base_id=v.knowledge_base_id
 LEFT JOIN public.contract_tasks task ON task.version_id=v.id
 WHERE v.tenant_id=$1 AND v.knowledge_base_id=$2 AND v.contract_id=$3 AND v.sha256=$4`,
		in.Owner.Tenant, t.Library, t.Contract, in.SHA, in.Size, in.Format,
		f["party_a"], f["party_b"], f["amount"], f["currency"], f["signed_on"], f["expires_on"]).
		Scan(&r.Version, &r.Number, &r.State, &r.TaskID, &r.Task, &r.Current, &same)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if !same {
		return nil, ErrConflict
	}
	if r.TaskID == "" {
		return nil, ErrIncomplete
	}
	return &r, nil
}

// CanReuse is a read-only hint before doing formal I/O. Register independently
// repeats both the version check and this lookup while holding the contract lock.
func CanReuse(ctx context.Context, q queryer, in Submission) (bool, error) {
	t := in.Target
	if t.Create != nil {
		var exists bool
		err := q.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM public.contracts WHERE tenant_id=$1 AND number=$2)", in.Owner.Tenant, t.Create.Number).Scan(&exists)
		if err != nil {
			return false, err
		}
		if exists {
			return false, ErrConflict
		}
		return false, nil
	}
	var latest int
	err := q.QueryRow(ctx, "SELECT latest_version_no FROM public.contracts WHERE tenant_id=$1 AND knowledge_base_id=$2 AND id=$3", in.Owner.Tenant, t.Library, t.Contract).Scan(&latest)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, ErrHidden
	}
	if err != nil {
		return false, err
	}
	if latest != *t.Expected {
		return false, ErrConflict
	}
	r, err := prior(ctx, q, in)
	if r != nil && in.History {
		return false, ErrConflict
	}
	return r != nil, err
}

func audit(ctx context.Context, tx pgx.Tx, s Scope, id string, version *string, action string) error {
	_, err := tx.Exec(ctx, `INSERT INTO public.contract_audit(id,tenant_id,actor_id,contract_id,version_id,action,created_at)
 VALUES($1,$2,$3,$4,$5,$6,now())`, uuid.New(), s.Tenant, s.Actor, id, version, action)
	return err
}

func lockContract(ctx context.Context, tx pgx.Tx, in Submission) (string, int, error) {
	s, t := in.Owner, in.Target
	if t.FromRow != "" {
		return "", 0, ErrConflict
	}
	if c := t.Create; c != nil {
		id := uuid.NewString()
		_, err := tx.Exec(ctx, `INSERT INTO public.contracts(id,tenant_id,knowledge_base_id,number,title,kind,
   current_version_no,latest_version_no,created_at) VALUES($1,$2,$3,$4,$5,$6,0,0,now())`,
			id, s.Tenant, t.Library, c.Number, c.Title, c.Kind)
		if err != nil {
			return "", 0, err
		}
		return id, 0, audit(ctx, tx, s, id, nil, "contract.created")
	}
	var latest int
	err := tx.QueryRow(ctx, `SELECT latest_version_no FROM public.contracts
 WHERE tenant_id=$1 AND knowledge_base_id=$2 AND id=$3 FOR UPDATE`, s.Tenant, t.Library, t.Contract).Scan(&latest)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", 0, ErrHidden
	}
	if err != nil {
		return "", 0, err
	}
	if latest != *t.Expected || latest == 2147483647 {
		return "", 0, ErrConflict
	}
	return t.Contract, latest, nil
}

// Register cannot commit, acquire a pool connection, perform file I/O, publish
// a version or contact the broker. The caller persists the receipt on this tx.
func Register(ctx context.Context, tx pgx.Tx, in Submission) (*Receipt, error) {
	id, latest, err := lockContract(ctx, tx, in)
	if err != nil {
		return nil, err
	}
	if old, err := prior(ctx, tx, in); old != nil || err != nil {
		if old != nil && in.History {
			return nil, ErrConflict
		}
		return old, err
	}
	if in.ObjectKey == "" {
		return nil, ErrIncomplete
	}
	r := &Receipt{Contract: id, Version: uuid.NewString(), TaskID: uuid.NewString(), Number: latest + 1, State: "pending", Task: "queued"}
	s, t := in.Owner, in.Target
	tag, err := tx.Exec(ctx, `UPDATE public.contracts SET latest_version_no=$4
 WHERE tenant_id=$1 AND knowledge_base_id=$2 AND id=$3 AND latest_version_no=$5`, s.Tenant, t.Library, id, r.Number, latest)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() != 1 {
		return nil, ErrConflict
	}
	f := t.Fields
	_, err = tx.Exec(ctx, `INSERT INTO public.contract_versions
 (id,contract_id,tenant_id,knowledge_base_id,number,filename,file_format,object_key,sha256,size_bytes,
 state,party_a,party_b,amount,currency,signed_on,expires_on,field_evidence,created_at)
 VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,'pending',$11,$12,$13::text::numeric,$14,$15::text::date,$16::text::date,'{}'::json,now())`,
		r.Version, id, s.Tenant, t.Library, r.Number, in.Filename, in.Format, in.ObjectKey, in.SHA, in.Size,
		f["party_a"], f["party_b"], f["amount"], f["currency"], f["signed_on"], f["expires_on"])
	if err != nil {
		return nil, err
	}
	_, err = tx.Exec(ctx, `INSERT INTO public.contract_tasks(id,version_id,status,stage,attempts,attempt_limit,available_at)
 VALUES($1,$2,'queued','parse',0,3,now())`, r.TaskID, r.Version)
	if err != nil {
		return nil, err
	}
	_, err = tx.Exec(ctx, `INSERT INTO public.contract_outbox(id,task_id,kind,available_at)
 VALUES($1,$2,'index',now())`, uuid.New(), r.TaskID)
	if err != nil {
		return nil, err
	}
	if err = audit(ctx, tx, s, id, &r.Version, "contract.version_uploaded"); err != nil {
		return nil, err
	}
	return r, nil
}
