package contracts

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/google/uuid"
)

func TestRetryForwardsOnlyToExistingTask(t *testing.T) {
	id := uuid.NewString()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/contract-tasks/"+id+"/retry" || r.Method != "POST" || r.Header.Get("Authorization") != "Bearer test" || r.ContentLength != 0 {
			t.Error("unexpected retry")
		}
		w.WriteHeader(202)
	}))
	defer srv.Close()
	c := New(nil, 0, srv.URL)
	if c.Retry(t.Context(), "Bearer test", id) != 0 || c.Retry(t.Context(), "Bearer test", "../admin") != 404 {
		t.Error("invalid retry handling")
	}
}
