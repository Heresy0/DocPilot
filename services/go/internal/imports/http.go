package imports

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/uploads"
)

type Authority interface {
	Query(context.Context, contracts.Query) (contracts.Status, int)
	Retry(context.Context, string, string) int
}

type API struct {
	Enabled bool
	Repo    uploads.Repo
	Auth    Authority
}

type Overview struct {
	ID        string    `json:"id"`
	Library   string    `json:"library_id"`
	Digest    string    `json:"digest"`
	Created   time.Time `json:"created"`
	Confirmed bool      `json:"confirmed"`
	Status    string    `json:"status"`
}

type Batch struct {
	Overview
	Items         []Item         `json:"items,omitempty"`
	Counts        map[string]int `json:"counts,omitempty"`
	Registered    int            `json:"registered"`
	Bytes         int64          `json:"bytes"`
	Total         int            `json:"total"`
	Next          int            `json:"next,omitempty"`
	Checked       time.Time      `json:"checked"`
	tenant, actor string
}

func (a *API) write(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if !a.Enabled {
			platform.Fail(w, 409)
			return
		}
		next(w, r)
	}
}

func (a *API) Routes(m *http.ServeMux) {
	m.HandleFunc("POST /api/imports", a.write(a.create))
	m.HandleFunc("POST /api/imports/{batch}/delegations", a.write(a.operate("delegate")))
	for _, action := range []string{"dispatch", "revoke", "replay"} {
		m.HandleFunc("POST /api/imports/{batch}/"+action, a.write(a.operate(action)))
	}
	m.HandleFunc("GET /api/imports", a.list)
	m.HandleFunc("GET /api/imports/{batch}", a.view)
	m.HandleFunc("GET /api/imports/{batch}/items", a.view)
	m.HandleFunc("GET /api/imports/{batch}/failures.csv", a.failures)
	for _, action := range []string{"pause", "resume", "cancel"} {
		m.HandleFunc("POST /api/imports/{batch}/"+action, a.write(a.control(action)))
	}
	m.HandleFunc("POST /api/imports/{batch}/confirm", a.write(a.confirm))
	m.HandleFunc("POST /api/imports/{batch}/items/{item}/retry", a.write(a.retry))
}

func (a *API) create(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	var manifest Manifest
	key := r.Header.Get("Idempotency-Key")
	if len(r.Header.Values("Idempotency-Key")) != 1 || !uploads.RequestKey.MatchString(key) || !platform.Read(w, r, &manifest, 1<<20) {
		platform.Fail(w, 422)
		return
	}
	items, code := parse(manifest)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	q := contracts.Query{Library: manifest.Library}
	for i := range items {
		if !items[i].Spec.Target.Normalize() && items[i].Issue == "" {
			items[i].Issue = "invalid_fields"
		}
		t := items[i].Spec.Target
		// Only the first expected number of a series exists at preflight.
		if h := items[i].Spec.History; h != nil && h.Order > 1 && t.Contract != "" && t.Expected != nil {
			base := *t.Expected - h.Order + 1
			t.Expected = &base
		}
		q.Targets = append(q.Targets, t)
	}
	scope, code := a.Auth.Query(ctx, q)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	data, _ := json.Marshal(manifest)
	digest := fmt.Sprintf("%x", sha256.Sum256(data))
	tx, err := a.Repo.DB.Begin(ctx)
	if err != nil {
		platform.Fail(w, 503)
		return
	}
	defer tx.Rollback(ctx)
	if code = contracts.Protect(ctx, tx, scope.Scope, manifest.Library); code != 0 {
		platform.Fail(w, code)
		return
	}
	id := uuid.New()
	tag, err := tx.Exec(ctx, `INSERT INTO uploads.batches(id,tenant,actor,library,request_key,digest)
 VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(tenant,actor,request_key) DO NOTHING`, id, scope.Tenant, scope.Actor, manifest.Library, key, digest)
	if err != nil {
		platform.Fail(w, 503)
		return
	}
	if tag.RowsAffected() == 0 {
		var old string
		err = tx.QueryRow(ctx, "SELECT id,digest FROM uploads.batches WHERE tenant=$1 AND actor=$2 AND request_key=$3", scope.Tenant, scope.Actor, key).Scan(&id, &old)
		if err != nil {
			platform.Fail(w, 503)
			return
		}
		if old != digest {
			platform.Fail(w, 409)
			return
		}
	} else {
		var required int64
		rows := make([][]any, len(items))
		badGroups := map[string]bool{}
		for i := range items {
			it := &items[i]
			if it.Issue == "" {
				it.Issue = scope.Errors[i]
			}
			if it.Spec.Size > scope.Limit {
				it.Issue = "too_large"
			}
			if it.Issue != "" && it.Spec.History != nil {
				badGroups[it.Spec.History.Group] = true
			}
		}
		for i, it := range items {
			if h := it.Spec.History; h != nil && badGroups[h.Group] && it.Issue == "" {
				it.Issue = "invalid_group"
			}
			if it.Issue == "" {
				required += it.Spec.Size
			}
			rows[i] = []any{id, it.Key, i, it.Spec, it.Issue}
		}
		if code = a.Repo.CheckBatchBudget(ctx, tx, required); code != 0 {
			platform.Fail(w, code)
			return
		}
		_, err = tx.CopyFrom(ctx, pgx.Identifier{"uploads", "items"}, []string{"batch", "row_key", "ordinal", "spec", "issue"}, pgx.CopyFromRows(rows))
		if err != nil {
			platform.Fail(w, 503)
			return
		}
	}
	if tx.Commit(ctx) != nil {
		platform.Fail(w, 503)
		return
	}
	r.SetPathValue("batch", id.String())
	a.view(w, r)
}

func (a *API) list(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	scope, code := a.Auth.Query(ctx, contracts.Query{})
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	start := pageNumber(r.URL.Query().Get("offset"), 0)
	if start < 0 {
		platform.Fail(w, 422)
		return
	}
	rows, err := a.Repo.DB.Query(ctx, `SELECT id::text,library::text,digest,created,confirmed IS NOT NULL,status FROM uploads.batches
 WHERE tenant=$1 AND actor=$2 AND library::text=ANY($3) ORDER BY created DESC,id LIMIT 20 OFFSET $4`, scope.Tenant, scope.Actor, scope.Libraries, start)
	if err != nil {
		platform.Fail(w, 503)
		return
	}
	defer rows.Close()
	batches := []Overview{}
	for rows.Next() {
		var b Overview
		if rows.Scan(&b.ID, &b.Library, &b.Digest, &b.Created, &b.Confirmed, &b.Status) != nil {
			platform.Fail(w, 503)
			return
		}
		batches = append(batches, b)
	}
	if rows.Err() != nil {
		platform.Fail(w, 503)
		return
	}
	platform.JSON(w, 200, batches)
}

func (a *API) load(r *http.Request) (Batch, contracts.Scope, int) {
	var b Batch
	var empty contracts.Scope
	ctx := r.Context()
	id := r.PathValue("batch")
	if uuid.Validate(id) != nil {
		return b, empty, 404
	}
	err := a.Repo.DB.QueryRow(ctx, `SELECT id::text,library::text,tenant::text,actor::text,digest,created,confirmed IS NOT NULL,status
 FROM uploads.batches WHERE id=$1`, id).Scan(&b.ID, &b.Library, &b.tenant, &b.actor, &b.Digest, &b.Created, &b.Confirmed, &b.Status)
	if errors.Is(err, pgx.ErrNoRows) {
		return b, empty, 404
	}
	if err != nil {
		return b, empty, 503
	}
	rows, err := a.Repo.DB.Query(ctx, `SELECT i.row_key,i.spec,i.issue,i.revision,coalesce(i.session_id::text,''),CASE WHEN s.expires<=now() AND s.state IN ('waiting','staged','parts','merging') THEN 'expired' ELSE coalesce(s.state,'waiting') END,coalesce(s.failure,0),coalesce(s.state='rejected' AND s.version_id IS NULL,false),coalesce(g.id::text,'')
 FROM uploads.items i LEFT JOIN uploads.sessions s ON s.id=i.session_id AND s.actor=$2 AND s.tenant=$3
 LEFT JOIN uploads.delegations g ON g.session_id=s.id AND g.actor=$2 AND g.tenant=$3
   AND g.batch=i.batch AND g.item_revision=i.revision AND g.revoked_at IS NULL AND g.expires_at>now()
   AND s.state IN ('staged','queued','retry','blocked','submitting','unknown','paused')
 WHERE i.batch=$1 ORDER BY i.ordinal`, id, b.actor, b.tenant)
	if err != nil {
		return b, empty, 503
	}
	defer rows.Close()
	q := contracts.Query{Library: b.Library}
	for rows.Next() {
		var it Item
		var failure int
		if rows.Scan(&it.Key, &it.Spec, &it.Issue, &it.Revision, &it.ID, &it.State, &failure, &it.transferFailed, &it.Delegation) != nil {
			return b, empty, 503
		}
		if it.ID != "" {
			q.IDs = append(q.IDs, it.ID)
		}
		if it.State == "rejected" {
			it.Issue = "invalid_content"
			if failure == 409 {
				it.Issue = "target_conflict"
			}
		}
		if it.State == "expired" {
			it.Issue = "expired"
		}
		b.Items = append(b.Items, it)
	}
	if rows.Err() != nil {
		return b, empty, 503
	}
	st, code := a.Auth.Query(ctx, q)
	if code != 0 {
		return b, empty, code
	}
	if st.Actor != b.actor || st.Tenant != b.tenant {
		return b, empty, 404
	}
	b.summarize(st)
	return b, st.Scope, 0
}

func (b *Batch) summarize(st contracts.Status) {
	b.Total = len(b.Items)
	b.Counts = map[string]int{}
	b.Checked = time.Now().UTC()
	prior := map[string]*Item{}
	for i := range b.Items {
		it := &b.Items[i]
		it.Receipt = st.Receipts[it.ID]
		it.Progress = uploads.Status(it.State, it.Receipt).WithTransferFailure(it.transferFailed)
		if it.State == "accepted" && it.Receipt == nil {
			it.State = "unknown"
		}
		if it.State == "dead" {
			it.Issue = "delivery_failed"
		}
		if it.State == "stopped" {
			it.Issue = "delegation_stopped"
		}
		if it.State == "quarantined" {
			it.Issue = "integrity_check"
		}
		if it.Transfer == "staged" {
			b.Bytes += it.Spec.Size
		}
		if it.Issue != "" {
			it.State = "failed"
		}
		if it.Receipt != nil {
			it.Delegation = ""
			b.Registered++
			it.State = it.Document
			if it.Document == "failed" {
				it.Issue = "task_failed"
			}
		}
		if h := it.Spec.History; h != nil && h.Order > 1 && it.Receipt == nil && it.Issue == "" && it.State != "cancelled" && b.Confirmed {
			p := prior[h.Previous]
			if p == nil || p.State != "ready" || p.Receipt == nil || !p.Receipt.Current || p.Receipt.Reused || it.Spec.Target.Expected == nil || p.Receipt.Number != *it.Spec.Target.Expected {
				it.State = "blocked"
			}
		}
		prior[it.Key] = it
		b.Counts[it.State]++
	}
}

func (a *API) view(w http.ResponseWriter, r *http.Request) {
	b, _, code := a.load(r)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	q := r.URL.Query()
	if state := q.Get("state"); state != "" {
		items := []Item{}
		for _, it := range b.Items {
			if it.State == state {
				items = append(items, it)
			}
		}
		b.Items = items
	}
	start := pageNumber(q.Get("offset"), 0)
	limit := pageNumber(q.Get("limit"), 25)
	if start < 0 || start > len(b.Items) || limit < 1 || limit > 100 {
		platform.Fail(w, 422)
		return
	}
	end := min(start+limit, len(b.Items))
	if end < len(b.Items) {
		b.Next = end
	}
	b.Items = b.Items[start:end]
	platform.JSON(w, 200, b)
}

func pageNumber(value string, fallback int) int {
	if value == "" {
		return fallback
	}
	n, err := strconv.Atoi(value)
	if err != nil || n < 0 {
		return -1
	}
	return n
}
