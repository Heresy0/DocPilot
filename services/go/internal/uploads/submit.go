package uploads

import (
	"context"
	"net/http"

	"docpilot/upload/internal/platform"
)

func (a *API) submit(w http.ResponseWriter, r *http.Request) {
	s, ok := a.load(w, r)
	if !ok {
		return
	}
	if key := r.Header.Get("Idempotency-Key"); r.ContentLength != 0 || len(r.Header.Values("Idempotency-Key")) > 1 || key != "" && key != s.requestKey {
		platform.Fail(w, 409)
		return
	}
	if s.State != "accepted" {
		select {
		case a.Commits <- struct{}{}:
			defer func() { <-a.Commits }()
		default:
			platform.Fail(w, 429)
			return
		}
	}
	ctx, cancel := context.WithTimeout(r.Context(), submitTimeout)
	defer cancel()
	result := a.Execute(ctx, s)
	if result.Code != 0 {
		platform.Fail(w, result.Code)
		return
	}
	platform.JSON(w, http.StatusAccepted, result.Session)
}
