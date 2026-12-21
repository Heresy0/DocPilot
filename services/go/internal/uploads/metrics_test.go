package uploads

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestQuota429(t *testing.T) {
	before := rejected.Load()
	for _, code := range []int{429, 503, 0} {
		ObserveQuota(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if code == 0 {
				w.WriteHeader(429)
				return
			}
			quotaDenied(r.Context())
			w.WriteHeader(code)
		})).ServeHTTP(httptest.NewRecorder(), httptest.NewRequest("GET", "/", nil))
	}
	if rejected.Load() != before+1 {
		t.Fatal("quota miscount")
	}
}
