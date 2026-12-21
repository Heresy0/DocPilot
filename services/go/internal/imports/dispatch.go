package imports

import (
	"net/http"

	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/uploads"
)

func (a *API) operate(action string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		var req uploads.Request
		if !platform.Read(w, r, &req, 64<<10) {
			platform.Fail(w, 422)
			return
		}
		b, scope, code := a.load(r)
		if code != 0 {
			platform.Fail(w, code)
			return
		}
		if !b.Confirmed || b.Digest != req.Digest {
			platform.Fail(w, 409)
			return
		}
		items, code := a.Repo.Apply(r.Context(), scope, b.ID, action, req)
		if code != 0 {
			platform.Fail(w, code)
			return
		}
		url := "/api/imports/" + b.ID
		status := 200
		if action == "dispatch" || action == "replay" {
			status = 202
			w.Header().Set("Location", url)
		}
		platform.JSON(w, status, map[string]any{"id": b.ID, "items": items, "status_url": url})
	}
}
