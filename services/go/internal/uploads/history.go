package uploads

import (
	"context"
	"errors"

	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/contracts"
)

// Keep the immutable CSV binding in Spec. Only use the predecessor's actual
// contract ID inside the claim and registration, never client-supplied hints.
func (s Session) effectiveTarget() contracts.Target {
	t := s.Spec.Target
	if t.FromRow != "" {
		t.Contract = s.resolved
		t.FromRow = ""
	}
	return t
}

func checkItem(ctx context.Context, tx pgx.Tx, s *Session, register bool) int {
	if s.batchRevision == 0 {
		if s.Spec.History != nil || s.Spec.Target.FromRow != "" {
			return 409
		}
		return 0
	}
	var batch, status string
	err := tx.QueryRow(ctx, `SELECT b.id::text,b.status FROM uploads.items i JOIN uploads.batches b ON b.id=i.batch
 WHERE i.session_id=$1 AND i.revision=$2 AND i.spec=$3::jsonb AND i.issue=''
 AND b.actor=$4 AND b.tenant=$5 AND b.library=$6 AND b.confirmed IS NOT NULL FOR SHARE OF i,b`,
		s.ID, s.batchRevision, s.Spec, s.actor, s.tenant, s.Spec.Target.Library).Scan(&batch, &status)
	if errors.Is(err, pgx.ErrNoRows) {
		return 409
	}
	if err != nil {
		return 503
	}
	if s.State == "accepted" {
		return 0
	}
	if status != "active" {
		return 409
	}
	if !register {
		return 0
	}
	return checkHistory(ctx, tx, s, batch)
}

func checkHistory(ctx context.Context, tx pgx.Tx, s *Session, batch string) int {
	h, t := s.Spec.History, s.Spec.Target
	if h == nil {
		if t.FromRow != "" {
			return 409
		}
		return 0
	}
	if h.Group == "" || h.Order < 1 || (h.Order == 1) != (h.Previous == "") {
		return 409
	}
	if t.Create != nil {
		if h.Order == 1 {
			return 0
		}
		return 409
	}
	if t.Expected == nil || *t.Expected < h.Order-1 {
		return 409
	}
	if h.Order == 1 && *t.Expected == 0 {
		return 0
	}
	if t.FromRow != "" && (h.Previous != t.FromRow || *t.Expected != h.Order-1) {
		return 409
	}
	// In particular, an accepted but unreviewed scan is not a predecessor.
	// Require the current published ID and latest upload number to agree.
	err := tx.QueryRow(ctx, `SELECT c.id::text FROM public.contracts c
 JOIN public.contract_versions v ON v.contract_id=c.id AND v.id=c.current_version_id
 JOIN public.contract_tasks t ON t.version_id=v.id
 WHERE c.tenant_id=$1 AND c.knowledge_base_id=$2 AND c.latest_version_no=$3
 AND v.tenant_id=$1 AND v.knowledge_base_id=$2 AND v.number=$3 AND v.state='ready' AND t.status='succeeded'
 AND ($4::text='' OR c.id=NULLIF($4,'')::uuid)
 AND (($5::text='' AND $4<>'') OR EXISTS(
  SELECT 1 FROM uploads.items i JOIN uploads.sessions u ON u.id=i.session_id
  WHERE i.batch=$6 AND i.row_key=$5 AND i.issue='' AND u.state='accepted' AND u.actor=$7 AND u.tenant=$1
  AND u.batch_revision=i.revision AND i.spec=u.spec AND u.sha=v.sha256
  AND i.spec#>>'{history,group_key}'=$8 AND (i.spec#>>'{history,version_order}')::int=$9
  AND u.receipt->>'contract_id'=c.id::text AND u.receipt->>'version_id'=v.id::text AND u.receipt->>'task_id'=t.id::text
  AND u.receipt->>'reused'='false'
 )) FOR UPDATE OF c`, s.tenant, t.Library, *t.Expected, t.Contract, h.Previous, batch, s.actor, h.Group, h.Order-1).Scan(&s.resolved)
	if errors.Is(err, pgx.ErrNoRows) {
		return 409
	}
	if err != nil {
		return 503
	}
	return 0
}
