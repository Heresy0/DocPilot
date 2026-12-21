package imports

import (
	"net/http"

	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/uploads"
)

func (a *API) confirm(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Digest string `json:"digest"`
	}
	if !platform.Read(w, r, &req, 1024) {
		platform.Fail(w, 422)
		return
	}
	b, scope, code := a.load(r)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	if req.Digest != b.Digest || b.Status != "active" {
		platform.Fail(w, 409)
		return
	}
	if !b.Confirmed {
		if code = a.bind(r, b, scope); code != 0 {
			platform.Fail(w, code)
			return
		}
	}
	a.view(w, r)
}

func (a *API) bind(r *http.Request, b Batch, scope contracts.Scope) int {
	ctx := r.Context()
	tx, err := a.Repo.DB.Begin(ctx)
	if err != nil {
		return 503
	}
	defer tx.Rollback(ctx)
	if code := contracts.Protect(ctx, tx, scope, b.Library); code != 0 {
		return code
	}
	tag, err := tx.Exec(ctx, `UPDATE uploads.batches SET confirmed=now()
 WHERE id=$1 AND tenant=$2 AND actor=$3 AND digest=$4 AND confirmed IS NULL AND status='active'`, b.ID, scope.Tenant, scope.Actor, b.Digest)
	if err != nil {
		return 503
	}
	if tag.RowsAffected() == 0 {
		return 0
	}
	var specs []uploads.Spec
	var keys []string
	for _, it := range b.Items {
		if it.Issue == "" {
			specs = append(specs, it.Spec)
			keys = append(keys, it.Key)
		}
	}
	if len(specs) == 0 {
		return 422
	}
	ids, code := a.Repo.ReserveGroup(ctx, tx, scope, specs, 1)
	if code != 0 {
		return code
	}
	tag, err = tx.Exec(ctx, `UPDATE uploads.items SET session_id=v.id::uuid
 FROM unnest($2::text[],$3::text[]) v(k,id) WHERE batch=$1 AND row_key=v.k AND session_id IS NULL`, b.ID, keys, ids)
	if err != nil || tag.RowsAffected() != int64(len(specs)) || tx.Commit(ctx) != nil {
		return 503
	}
	return 0
}

type repair struct {
	Revision int   `json:"revision"`
	File     *File `json:"file,omitempty"`
}

func (a *API) retry(w http.ResponseWriter, r *http.Request) {
	var input repair
	if !platform.Read(w, r, &input, 4096) {
		platform.Fail(w, 422)
		return
	}
	b, scope, code := a.load(r)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	if !b.Confirmed || b.Status != "active" {
		platform.Fail(w, 409)
		return
	}
	for _, it := range b.Items {
		if it.Key != r.PathValue("item") {
			continue
		}
		if it.Revision != input.Revision {
			platform.Fail(w, 409)
			return
		}
		switch {
		case input.File != nil:
			code = a.replace(r, b, it, scope, *input.File)
		case it.Issue == "task_failed":
			code = a.Auth.Retry(r.Context(), r.Header.Get("Authorization"), it.Receipt.TaskID)
		case it.Issue != "":
			code = 409
		}
		if code != 0 {
			platform.Fail(w, code)
			return
		}
		// For interrupted uploads and unknown submissions the browser resumes the same
		// upload through GET and dispatch. Never manufacture a second operation key.
		current, _, code := a.load(r)
		if code != 0 {
			platform.Fail(w, code)
			return
		}
		for _, row := range current.Items {
			if row.Key == it.Key {
				platform.JSON(w, 200, row)
				return
			}
		}
	}
	platform.Fail(w, 404)
}

func (a *API) replace(r *http.Request, b Batch, it Item, scope contracts.Scope, file File) int {
	if it.Receipt != nil || it.ID == "" || (it.Issue != "invalid_content" && it.Issue != "expired") {
		return 409
	}
	if file.Name != it.Spec.Filename {
		return 422
	}
	it.Spec.Size = file.Size
	it.Spec.Digest = file.SHA
	ctx := r.Context()
	tx, err := a.Repo.DB.Begin(ctx)
	if err != nil {
		return 503
	}
	defer tx.Rollback(ctx)
	if code := contracts.Protect(ctx, tx, scope, b.Library); code != 0 {
		return code
	}
	// Follow the same session -> batch item lock order as registration. The
	// preview can be stale, so require a terminal unregistered operation again.
	var eligible bool
	err = tx.QueryRow(ctx, `SELECT true FROM uploads.sessions
 WHERE id=$1 AND actor=$2 AND tenant=$3 AND batch_revision=$4 AND receipt IS NULL
 AND accepted_at IS NULL AND (state='expired' OR (state='rejected' AND failure=422)
 OR (state IN ('waiting','staged','parts','merging') AND expires<=now())) FOR UPDATE`, it.ID, scope.Actor, scope.Tenant, it.Revision).Scan(&eligible)
	if err == pgx.ErrNoRows {
		return 409
	}
	if err != nil {
		return 503
	}
	var old string
	err = tx.QueryRow(ctx, `SELECT session_id::text FROM uploads.items
 WHERE batch=$1 AND row_key=$2 AND revision=$3 AND session_id=$4 FOR UPDATE`, b.ID, it.Key, it.Revision, it.ID).Scan(&old)
	if err == pgx.ErrNoRows {
		return 409
	}
	if err != nil {
		return 503
	}
	if err = tx.QueryRow(ctx, "SELECT true FROM uploads.batches WHERE id=$1 AND status='active' FOR SHARE", b.ID).Scan(&eligible); err == pgx.ErrNoRows {
		return 409
	} else if err != nil {
		return 503
	}
	ids, code := a.Repo.ReserveGroup(ctx, tx, scope, []uploads.Spec{it.Spec}, it.Revision+1)
	if code != 0 {
		return code
	}
	// ReserveGroup holds the shared reservation lock through commit. Read the
	// other current rows now so concurrent corrections cannot exceed the cap.
	var others int64
	err = tx.QueryRow(ctx, `SELECT coalesce(sum(s.bytes),0) FROM uploads.items i
 JOIN uploads.sessions s ON s.id=i.session_id WHERE i.batch=$1 AND i.row_key<>$2`, b.ID, it.Key).Scan(&others)
	if err != nil {
		return 503
	}
	if others+file.Size > manifestLimit {
		return 413
	}
	if _, err = tx.Exec(ctx, "INSERT INTO uploads.revisions VALUES($1,$2,$3,$4)", b.ID, it.Key, it.Revision, old); err != nil {
		return 503
	}
	if _, err = tx.Exec(ctx, `UPDATE uploads.items SET spec=$3,revision=revision+1,session_id=$4
 WHERE batch=$1 AND row_key=$2`, b.ID, it.Key, it.Spec, ids[0]); err != nil || tx.Commit(ctx) != nil {
		return 503
	}
	return 0
}
