package storage

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// The SDK sometimes maps an intermediary's bare 404 to NoSuchKey.
func TestFindMergeMissing(t *testing.T) {
	for _, tt := range []struct {
		name    string
		status  int
		code    string
		missing bool
	}{
		{"missing", 404, "NoSuchKey", true},
		{"proxy", 404, "", false},
		{"bucket", 404, "NoSuchBucket", false},
		{"tombstone", 404, "NoSuchKey", false},
		{"denied", 403, "AccessDenied", false},
		{"unavailable", 503, "ServiceUnavailable", false},
		{"different attempt", 200, "", false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if tt.code != "" {
					w.Header().Set("X-Minio-Error-Code", tt.code)
					w.Header().Set("X-Amz-Request-Id", "request")
				}
				if tt.name == "tombstone" {
					w.Header().Set("X-Amz-Delete-Marker", "true")
				}
				if tt.status == 200 {
					w.Header().Set("Last-Modified", "Mon, 02 Jan 2006 15:04:05 GMT")
					w.Header().Set("Content-Length", "10")
					w.Header().Set("X-Amz-Version-Id", "v1")
					w.Header().Set("X-Amz-Meta-Attempt", "older")
				}
				w.WriteHeader(tt.status)
			}))
			defer srv.Close()
			b, err := New(strings.TrimPrefix(srv.URL, "http://"), "writer", "test-only", false)
			if err != nil {
				t.Fatal(err)
			}
			v, err := b.FindMerge(t.Context(), "uploads/v1/test/object", "current")
			if v != "" || err == nil || errors.Is(err, ErrMergeMissing) != tt.missing || tt.status == 200 && !errors.Is(err, ErrIntegrity) {
				t.Fatalf("unexpected lookup %q %v", v, err)
			}
		})
	}
}
