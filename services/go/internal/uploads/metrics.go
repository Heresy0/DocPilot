package uploads

import (
	"context"
	"fmt"
	"net/http"
	"sync/atomic"
)

type quotaKey struct{}

var rejected atomic.Uint64

func quotaDenied(ctx context.Context) int {
	if flag, ok := ctx.Value(quotaKey{}).(*atomic.Bool); ok {
		flag.Store(true)
	}
	return http.StatusTooManyRequests
}

type quotaResponse struct {
	http.ResponseWriter
	denied atomic.Bool
	sent   bool
}

func (q *quotaResponse) Unwrap() http.ResponseWriter { return q.ResponseWriter }
func (q *quotaResponse) WriteHeader(status int) {
	if !q.sent && status >= 200 {
		q.sent = true
		if status == 429 && q.denied.Load() {
			rejected.Add(1)
		}
	}
	q.ResponseWriter.WriteHeader(status)
}
func (q *quotaResponse) Write(p []byte) (int, error) { q.sent = true; return q.ResponseWriter.Write(p) }
func ObserveQuota(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := &quotaResponse{ResponseWriter: w}
		next.ServeHTTP(q, r.WithContext(context.WithValue(r.Context(), quotaKey{}, &q.denied)))
	})
}
func QuotaMetrics(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	fmt.Fprintf(w, "# TYPE docpilot_upload_quota_rejections_total counter\ndocpilot_upload_quota_rejections_total %d\n", rejected.Load())
}
