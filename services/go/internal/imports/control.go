package imports

import (
	"context"
	"encoding/csv"
	"errors"
	"net/http"
	"strings"
	"unicode"

	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
)

func (a *API) control(action string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if r.ContentLength != 0 {
			platform.Fail(w, 422)
			return
		}
		b, scope, code := a.load(r)
		if code == 0 {
			code = a.change(r.Context(), b, scope, action)
		}
		if code != 0 {
			platform.Fail(w, code)
			return
		}
		a.view(w, r)
	}
}

func (a *API) change(ctx context.Context, b Batch, scope contracts.Scope, action string) int {
	next := map[string]string{"pause": "paused", "resume": "active", "cancel": "cancelled"}[action]
	if !b.Confirmed || next == "" {
		return 409
	}
	tx, err := a.Repo.DB.Begin(ctx)
	if err != nil {
		return 503
	}
	defer tx.Rollback(ctx)
	// Like registration, acquire session locks before the batch. A commit
	// already holding its lock wins. No accepted version is ever rolled back.
	var eligible int
	err = tx.QueryRow(ctx, `SELECT count(*) FROM (SELECT s.id FROM uploads.items i JOIN uploads.sessions s ON s.id=i.session_id
 WHERE i.batch=$1 AND s.actor=$2 AND s.tenant=$3 AND s.receipt IS NULL AND s.accepted_at IS NULL
 AND s.state IN ('waiting','parts','merging','receiving','staged','submitting','unknown','queued','retry','blocked','paused','dead','stopped') ORDER BY s.id FOR UPDATE OF s) candidates`,
		b.ID, scope.Actor, scope.Tenant).Scan(&eligible)
	if err != nil {
		return 503
	}
	if code := contracts.Protect(ctx, tx, scope, b.Library); code != 0 {
		return code
	}
	var current string
	err = tx.QueryRow(ctx, `SELECT status FROM uploads.batches WHERE id=$1 AND actor=$2 AND tenant=$3 AND library=$4
 AND confirmed IS NOT NULL FOR UPDATE`, b.ID, scope.Actor, scope.Tenant, b.Library).Scan(&current)
	if errors.Is(err, pgx.ErrNoRows) {
		return 409
	}
	if err != nil {
		return 503
	}
	if current == next {
		return 0
	}
	if current == "cancelled" {
		return 409
	}
	if action == "pause" {
		// Fence an attempt between storage and registration even if the user
		// resumes before the old goroutine returns. The verified stage is reusable.
		if _, err = tx.Exec(ctx, `UPDATE uploads.sessions s SET state='paused',changed=now(),revision=s.revision+1
 FROM uploads.items i WHERE i.batch=$1 AND s.id=i.session_id AND s.actor=$2 AND s.tenant=$3
 AND s.receipt IS NULL AND s.accepted_at IS NULL AND s.state IN ('submitting','unknown','queued','retry','blocked')`, b.ID, scope.Actor, scope.Tenant); err != nil {
			return 503
		}
	}
	if action == "pause" {
		if _, err = tx.Exec(ctx, `UPDATE uploads.dispatches SET state='paused',lease_until=NULL,next_at=now(),changed_at=clock_timestamp()
  WHERE batch=$1 AND state IN ('running','queued','blocked','retry','unknown')`, b.ID); err != nil {
			return 503
		}
	}
	if action == "cancel" {
		if _, err = tx.Exec(ctx, `UPDATE uploads.dispatches SET state='stopped',reason='cancelled',changed_at=clock_timestamp(),lease_until=NULL
  WHERE batch=$1 AND state<>'accepted'`, b.ID); err != nil {
			return 503
		}
		if _, err = tx.Exec(ctx, `UPDATE uploads.delegations g SET revoked_at=clock_timestamp() FROM uploads.sessions s
  WHERE s.id=g.session_id AND g.batch=$1 AND s.receipt IS NULL AND revoked_at IS NULL`, b.ID); err != nil {
			return 503
		}

		tag, err := tx.Exec(ctx, `UPDATE uploads.sessions s SET state='cancelled',changed=now(),revision=s.revision+1 FROM uploads.items i
 WHERE i.batch=$1 AND s.id=i.session_id AND s.actor=$2 AND s.tenant=$3 AND s.receipt IS NULL AND s.accepted_at IS NULL
 AND s.state IN ('waiting','parts','merging','receiving','staged','submitting','unknown','queued','retry','blocked','paused','dead','stopped')`, b.ID, scope.Actor, scope.Tenant)
		if err != nil {
			return 503
		}
		eligible = int(tag.RowsAffected())
	}
	if _, err = tx.Exec(ctx, "UPDATE uploads.batches SET status=$2 WHERE id=$1", b.ID, next); err != nil {
		return 503
	}
	if _, err = tx.Exec(ctx, "INSERT INTO uploads.controls(batch,actor,action,affected) VALUES($1,$2,$3,$4)", b.ID, scope.Actor, action, eligible); err != nil {
		return 503
	}
	if _, ok := platform.Subject(ctx); !ok {
		return 401
	}
	if tx.Commit(ctx) != nil {
		return 503
	}
	return 0
}

// Strip hidden line breaks, controls and leading whitespace before testing
// spreadsheet formula prefixes. CSV quoting alone does not prevent formulas.
func safeCell(value string) string {
	value = strings.TrimSpace(strings.Map(func(r rune) rune {
		if unicode.IsControl(r) || unicode.Is(unicode.Cf, r) {
			return -1
		}
		return r
	}, value))
	if value != "" && strings.ContainsRune("=+-@＝＋－＠", []rune(value)[0]) {
		return "'" + value
	}
	return value
}

func (a *API) failures(w http.ResponseWriter, r *http.Request) {
	b, _, code := a.load(r)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	w.Header().Set("Cache-Control", "private, no-store")
	w.Header().Set("Content-Type", "text/csv; charset=utf-8")
	w.Header().Set("Content-Disposition", `attachment; filename="import-failures.csv"`)
	w.Header().Set("X-Content-Type-Options", "nosniff")
	_, _ = w.Write([]byte("\ufeff"))
	writer := csv.NewWriter(w)
	writer.UseCRLF = true
	_ = writer.Write([]string{"row_key", "filename", "code", "action"})
	for _, it := range b.Items {
		if it.State != "failed" {
			continue
		}
		action := "核对清单后重新预检"
		switch it.Issue {
		case "task_failed":
			action = "重试原任务"
		case "delivery_failed":
			action = "核对失败原因后按原操作重新授权并重放"
		case "delegation_stopped":
			action = "核对本行修订及编辑权限后重新授权"
		case "integrity_check":
			action = "联系管理员核对原件"
		case "invalid_content", "expired":
			action = "重新选择同名原件并确认修订"
		}
		if err := writer.Write([]string{safeCell(it.Key), safeCell(it.Spec.Filename), safeCell(it.Issue), action}); err != nil {
			return
		}
	}
	writer.Flush()
}
