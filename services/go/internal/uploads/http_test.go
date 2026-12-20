package uploads

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"testing"
)

type sink struct{ version string }

func (f sink) Put(_ context.Context, _ string, r io.Reader, _ int64) (string, error) {
	_, err := io.Copy(io.Discard, r)
	return f.version, err
}

func TestValidate(t *testing.T) {
	for _, test := range []struct {
		file string
		size int64
		want int
	}{
		{"a.docx", 6, 0}, {"a.PDF", 8, 0}, {"../a.pdf", 10, 422}, {"a.pdf", 5, 422}, {"a.pdf", 11, 413}, {"x.zip", 6, 422}, {"C:\\a.pdf", 9, 422},
	} {
		if got := (Spec{Filename: test.file, Size: test.size}).Validate(10); got != test.want {
			t.Fatalf("%+v got %d", test, got)
		}
	}
}

func TestStream(t *testing.T) {
	for _, tt := range []struct {
		data, version, digest string
		code                  int
	}{
		{"%PDF-1", "fixed", "", 0}, {"%PDF-1", "", "", 503}, {"%PDF-", "fixed", "", 503}, {"%PDF-1", "fixed", strings.Repeat("a", 64), 422}, {"badpdf", "fixed", "", 422},
	} {
		s := Session{key: "private-key", Spec: Spec{Filename: "a.pdf", Size: 6, Digest: tt.digest}}
		a := API{Store: sink{tt.version}}
		if got := a.receive(t.Context(), &s, strings.NewReader(tt.data)); got != tt.code {
			t.Fatalf("%+v got %d", tt, got)
		}
		data, _ := json.Marshal(s)
		if strings.Contains(string(data), "private-key") || strings.Contains(string(data), "fixed") {
			t.Fatal("leaked storage reference")
		}
	}
}

func BenchmarkReceive(b *testing.B) {
	for _, mb := range []int{1, 20} {
		b.Run(fmt.Sprint(mb), func(b *testing.B) {
			input := "%PDF-" + strings.Repeat("x", (mb<<20)-5)
			a := API{Store: sink{"fixed"}}
			b.ReportAllocs()
			b.SetBytes(int64(len(input)))
			b.ResetTimer()
			for b.Loop() {
				s := Session{Spec: Spec{Filename: "b.pdf", Size: int64(len(input))}}
				if a.receive(b.Context(), &s, strings.NewReader(input)) != 0 {
					b.Fatal("stream")
				}
			}
		})
	}
}
