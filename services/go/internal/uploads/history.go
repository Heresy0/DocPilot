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

type itemUse uint8

const (
	currentItem itemUse = iota
	executeItem
	revokeItem
)

func checkItem(ctx context.Context, tx pgx.Tx, s *Session, use itemUse) int {
	if s.batchRevision == 0 {
		if s.Spec.History != nil || s.Spec.Target.FromRow != "" {
			return 409
		}
		return 0
	}
	var status string
	// Changes to a confirmed item or its batch always lock the session first.
	// The worker has no UPDATE grant on either of those user-owned tables.
	lock := " FOR SHARE OF i,b"
	if s.delivery != nil {
		lock = ""
	}
	err := tx.QueryRow(ctx, `SELECT b.id::text,b.digest,b.status FROM uploads.items i JOIN uploads.batches b ON b.id=i.batch
 WHERE i.session_id=$1 AND i.revision=$2 AND i.spec=$3::jsonb AND i.issue=''
 AND b.actor=$4 AND b.tenant=$5 AND b.library=$6 AND b.confirmed IS NOT NULL`+lock,
		s.ID, s.batchRevision, s.Spec, s.actor, s.tenant, s.Spec.Target.Library).Scan(&s.batchID, &s.manifest, &status)
	if errors.Is(err, pgx.ErrNoRows) {
		return 409
	}
	if err != nil {
		return 503
	}
	if s.State == "accepted" {
		return 0
	}
	if status != "active" && !(status == "paused" && use == revokeItem) {
		return 409
	}
	if use != executeItem {
		return 0
	}
	code := checkHistory(ctx, tx, s, s.batchID)
	// An already dispatched predecessor must remain published and current.
	if code == predecessorPending {
		return 409
	}
	return code
}

// A missing or unreviewed predecessor can still become eligible. An
// intervening version is final for this exact manifest and target number.
const predecessorPending = 425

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
	lock := ""
	if s.delivery != nil {
		lock = " FOR UPDATE OF c"
	}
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
 ))`+lock, s.tenant, t.Library, *t.Expected, t.Contract, h.Previous, batch, s.actor, h.Group, h.Order-1).Scan(&s.resolved)
	if errors.Is(err, pgx.ErrNoRows) {
		// For a create chain the predecessor receipt is the only permitted
		// source of the real contract ID. An absent receipt is still pending.
		var advanced bool
		err = tx.QueryRow(ctx, `SELECT EXISTS(
          SELECT 1 FROM public.contracts c WHERE c.tenant_id=$1 AND c.knowledge_base_id=$2
          AND c.latest_version_no>$3 AND c.id=coalesce(NULLIF($4,'')::uuid,(
            SELECT (p.receipt->>'contract_id')::uuid FROM uploads.items i
            JOIN uploads.sessions p ON p.id=i.session_id
            WHERE i.batch=$5 AND i.row_key=$6 AND i.revision=p.batch_revision
            AND p.actor=$7 AND p.tenant=$1 AND p.state='accepted')))`, s.tenant, t.Library, *t.Expected, t.Contract, batch, h.Previous, s.actor).Scan(&advanced)
		if err != nil {
			return 503
		}
		if advanced {
			return 409
		}
		return predecessorPending
	}
	if err != nil {
		return 503
	}
	return 0
}
