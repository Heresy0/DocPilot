package uploads

import (
	"net/http"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
)

// This API binary cannot register a version, even when the broker is down.
func (a *API) submit(w http.ResponseWriter, _ *http.Request) { platform.Fail(w, http.StatusConflict) }

func (a *API) operation(action string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		s, ok := a.load(w, r)
		if !ok {
			return
		}
		if s.batchRevision != 0 {
			platform.Fail(w, 409)
			return
		}
		if key := r.Header.Get("Idempotency-Key"); len(r.Header.Values("Idempotency-Key")) > 1 || key != "" && key != s.requestKey {
			platform.Fail(w, 409)
			return
		}
		var in struct {
			Confirm    bool   `json:"confirm"`
			SHA        string `json:"sha256"`
			Delegation string `json:"delegation_id"`
		}
		if !platform.Read(w, r, &in, 2048) {
			platform.Fail(w, 422)
			return
		}
		req := Request{Confirm: in.Confirm, Items: []Operation{{ID: s.ID, SHA: in.SHA, Delegation: in.Delegation}}}
		out, code := a.Repo.Apply(r.Context(), s.owner(), "", action, req)
		if code != 0 {
			platform.Fail(w, code)
			return
		}
		status := 200
		if action == "dispatch" || action == "replay" {
			status = 202
			w.Header().Set("Location", out[0].StatusURL)
		}
		platform.JSON(w, status, out[0])
	}
}

// Recover a single upload after a tab closed. The ID alone never grants
// access. Every lookup verifies the tenant, owner and current library grant.
func (a *API) recent(w http.ResponseWriter, r *http.Request) {
	lib, id := r.URL.Query().Get("library_id"), r.URL.Query().Get("contract_id")
	if !canonical(lib) || !canonical(id) {
		platform.Fail(w, 422)
		return
	}
	zero := 0
	scope, code := a.Auth.Check(r.Context(), contracts.Target{Library: lib, Contract: id, Expected: &zero, Fields: map[string]*string{}})
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	rows, err := a.Repo.DB.Query(r.Context(), `SELECT id::text FROM uploads.sessions
 WHERE tenant=$1 AND actor=$2 AND batch_revision IS NULL AND spec#>>'{target,library_id}'=$3
 AND spec#>>'{target,contract_id}'=$4 AND state NOT IN ('expired','cancelled','rejected')
 AND (expires>now() OR state NOT IN ('waiting','parts','merging','staged'))
 ORDER BY changed DESC,id DESC LIMIT 10`, scope.Tenant, scope.Actor, lib, id)
	if err != nil {
		platform.Fail(w, 503)
		return
	}
	defer rows.Close()
	out := []string{}
	for rows.Next() {
		var v string
		if rows.Scan(&v) != nil {
			platform.Fail(w, 503)
			return
		}
		out = append(out, v)
	}
	if rows.Err() != nil {
		platform.Fail(w, 503)
		return
	}
	platform.JSON(w, 200, map[string]any{"upload_ids": out})
}
