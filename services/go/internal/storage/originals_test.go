package storage

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
)

// Exercise the real SDK's pinned GET and the scratch file lifecycle even when
// the opt-in MinIO integration environment is not running.
func TestPrepareReadsOnlyPinnedVersion(t *testing.T) {
	const original = "%PDF-1.7\nexample"
	const current = "%PDF-1.7\nchanged"
	for _, tc := range []struct {
		name, version, reply, content string
		want                          error
	}{
		{"valid", "v1", "v1", original, nil},
		{"wrong reply version", "v1", "v2", original, ErrIntegrity},
		{"same size different bytes", "v1", "v1", current, ErrIntegrity},
		{"shorter", "v1", "v1", original[:10], ErrIntegrity},
		{"longer", "v1", "v1", original + "x", ErrIntegrity},
		{"unversioned", "null", "", original, ErrIntegrity},
		{"missing", "gone", "", "", ErrStageMissing},
	} {
		t.Run(tc.name, func(t *testing.T) {
			tenant := uuid.NewString()
			key := "uploads/v1/" + tenant + "/" + uuid.NewString() + "/" + uuid.NewString()
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != http.MethodGet || r.URL.Path != "/contract-staging/"+key || r.URL.Query().Get("versionId") != tc.version || tc.version == "null" {
					t.Error("unexpected object request")
					w.WriteHeader(400)
					return
				}
				if tc.version == "gone" {
					w.Header().Set("Content-Type", "application/xml")
					w.WriteHeader(404)
					io.WriteString(w, "<Error><Code>NoSuchVersion</Code></Error>")
					return
				}
				w.Header().Set("Last-Modified", time.Unix(1700000000, 0).UTC().Format(http.TimeFormat))
				w.Header().Set("X-Amz-Version-Id", tc.reply)
				io.WriteString(w, tc.content)
			}))
			defer server.Close()
			b, err := New(strings.TrimPrefix(server.URL, "http://"), "archive", "test-only", false)
			if err != nil {
				t.Fatal(err)
			}
			dir := t.TempDir()
			originals, err := OpenOriginals(dir, b)
			if err != nil {
				t.Fatal(err)
			}
			defer originals.Close()
			src := Object{Tenant: tenant, Key: key, Version: tc.version, Format: "pdf", Size: int64(len(original)), SHA: fmt.Sprintf("%x", sha256.Sum256([]byte(original)))}
			prior := strings.Repeat("a", 32) + ".pdf"
			p, err := originals.Prepare(t.Context(), src, prior)
			if !errors.Is(err, tc.want) {
				t.Fatalf("got %v want %v", err, tc.want)
			}
			if err == nil {
				if p.Object.Key != prior || p.Object.Version != "" {
					t.Fatal("changed candidate or copied staging version")
				}
				p.Discard()
			} else if p != nil {
				t.Fatal("unverified file returned")
			}
			if entries, err := os.ReadDir(dir); err != nil || len(entries) != 0 {
				t.Fatal("scratch file retained", err)
			}
		})
	}
}

func TestExistingOriginalMustMatch(t *testing.T) {
	a, err := OpenOriginals(t.TempDir(), nil)
	if err != nil {
		t.Fatal(err)
	}
	defer a.Close()
	data := []byte("%PDF-1.7")
	obj := Object{Tenant: uuid.NewString(), Key: strings.Repeat("a", 32) + ".pdf", Format: "pdf", Size: int64(len(data)), SHA: fmt.Sprintf("%x", sha256.Sum256(data))}
	if _, err = a.local(obj); !errors.Is(err, os.ErrNotExist) {
		t.Fatal(err)
	}
	if err = a.root.WriteFile(obj.Key, data, 0600); err != nil {
		t.Fatal(err)
	}
	f, err := a.local(obj)
	if err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(f)
	f.Close()
	if err != nil || string(got) != string(data) {
		t.Fatal("must return a verified file at offset zero")
	}
	damaged := []byte("%PDF-1.8")
	if err = a.root.WriteFile(obj.Key, damaged, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = a.local(obj); !errors.Is(err, ErrIntegrity) {
		t.Fatal("corruption was accepted")
	}
	if got, err = a.root.ReadFile(obj.Key); err != nil || string(got) != string(damaged) {
		t.Fatal("corrupt original modified")
	}
	obj.Key = "../" + obj.Key
	if _, err = a.local(obj); !errors.Is(err, ErrIntegrity) {
		t.Fatal("invalid key")
	}
}

// Both the pinned and currently visible versions matter to the Python reader.
// A current object with the same bytes still requires version-drift reporting.
func TestInventoryDetectsVersionDrift(t *testing.T) {
	const intact = "%PDF-1.original"
	const damaged = "%PDF-1.different"
	for _, tc := range []struct{ name, pinned, latest, data, result string }{
		{"legacy", "", "v1", intact, ""},
		{"current", "v1", "v1", intact, ""},
		{"superseded", "v1", "v2", intact, "version_changed"},
		{"bad current", "v1", "v2", damaged, "current_corrupt"},
		{"no version", "v1", "null", intact, "unversioned"},
		{"pinned missing", "gone", "v2", intact, "missing"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			obj := Object{Tenant: uuid.NewString(), Key: strings.Repeat("c", 32) + ".pdf", Version: tc.pinned, Format: "pdf", Size: int64(len(intact)), SHA: fmt.Sprintf("%x", sha256.Sum256([]byte(intact)))}
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/contract-originals/"+obj.path() {
					t.Error("wrong inventory scope")
					w.WriteHeader(400)
					return
				}
				w.Header().Set("Last-Modified", time.Unix(1700000000, 0).UTC().Format(http.TimeFormat))
				if r.Method == http.MethodHead {
					w.Header().Set("X-Amz-Version-Id", tc.latest)
					w.Header().Set("Content-Length", fmt.Sprint(len(tc.data)))
					return
				}
				v := r.URL.Query().Get("versionId")
				if r.Method != http.MethodGet || v == "" {
					t.Error("unversioned read or unexpected write")
					w.WriteHeader(400)
					return
				}
				if v == "gone" {
					w.Header().Set("Content-Type", "application/xml")
					w.WriteHeader(404)
					io.WriteString(w, "<Error><Code>NoSuchVersion</Code></Error>")
					return
				}
				w.Header().Set("X-Amz-Version-Id", v)
				if v == tc.latest {
					io.WriteString(w, tc.data)
				} else {
					io.WriteString(w, intact)
				}
			}))
			defer server.Close()
			b, err := New(strings.TrimPrefix(server.URL, "http://"), "auditor", "test-only", false)
			if err != nil {
				t.Fatal(err)
			}
			a, err := OpenOriginals(t.TempDir(), b)
			if err != nil {
				t.Fatal(err)
			}
			defer a.Close()
			if err := a.root.WriteFile(obj.Key, []byte(intact), 0600); err != nil {
				t.Fatal(err)
			}
			local, formal, version := a.Check(t.Context(), obj)
			if local != "" || formal != tc.result {
				t.Fatalf("local %q formal %q, wanted %q", local, formal, tc.result)
			}
			if tc.latest != "null" && version != tc.pinned && (tc.pinned != "" || version != tc.latest) {
				t.Fatal("lost pinned version")
			}
		})
	}
}
