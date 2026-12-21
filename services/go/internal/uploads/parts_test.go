package uploads

import (
	"net/http/httptest"
	"slices"
	"strings"
	"testing"

	"docpilot/upload/internal/storage"
)

func TestPartPlan(t *testing.T) {
	const chunk = storage.PartBytes
	for _, tc := range []struct {
		size   int64
		n      int
		length int64
	}{
		{1, 1, 1}, {chunk, 1, chunk}, {chunk, 2, 0}, {chunk + 1, 2, 1}, {10 * chunk, 10, chunk}, {10*chunk + 1, 1, 0},
		{chunk, -1, 0}, {chunk, 0, 0}, {chunk, 999999, 0}, {0, 1, 0},
	} {
		p, ok := plan(tc.size, tc.n)
		if ok != (tc.length > 0) || p.Size != tc.length {
			t.Fatal(tc, p)
		}
	}
	s := Session{Spec: Spec{Size: chunk + 3}}
	for _, tc := range []struct {
		n, span string
		size    int64
		want    int
	}{
		{"2", "bytes 5242880-5242882/5242883", 3, 0},
		{"02", "bytes 5242880-5242882/5242883", 3, 422},
		{"2", "bytes 5242881-5242882/5242883", 3, 422},
		{"2", "bytes 5242880-5242882/5242883", 4, 413},
		{"2", "bytes 5242880-5242882/5242883", -1, 422},
	} {
		r := httptest.NewRequest("PUT", "/", nil)
		r.ContentLength = tc.size
		r.SetPathValue("n", tc.n)
		r.Header.Set("X-Part-SHA256", strings.Repeat("a", 64))
		r.Header.Set("Content-Range", tc.span)
		if _, code := parsePart(r, s); code != tc.want {
			t.Fatal(tc, code)
		}
	}
}

func TestRecoverOnlyRecordedBytes(t *testing.T) {
	size := 2*storage.PartBytes + 1
	recorded := map[int]storage.Part{}
	for i := 1; i <= 3; i++ {
		p, _ := plan(size, i)
		p.SHA = strings.Repeat("a", 64)
		recorded[i] = p
	}
	remote := []storage.Part{recorded[1], recorded[3]}
	remote[0].ETag = "opaque"
	if missing, err := reconcileParts(size, recorded, remote); err != nil || !slices.Equal(missing, []int{2}) {
		t.Fatal(missing, err)
	}
	for _, change := range []func(p *storage.Part){func(p *storage.Part) { p.Size++ }, func(p *storage.Part) { p.SHA = "other" }, func(p *storage.Part) { p.Number = 4 }, func(p *storage.Part) { p.Start++ }, func(p *storage.Part) { *p = recorded[1] }} {
		p := recorded[3]
		change(&p)
		if _, err := reconcileParts(size, recorded, []storage.Part{remote[0], p}); err == nil {
			t.Fatal(p)
		}
	}
}
