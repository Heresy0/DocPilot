package imports

import (
	"encoding/csv"
	"strings"
	"testing"

	"github.com/google/uuid"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/uploads"
)

func input(t *testing.T, rows ...[]string) Manifest {
	t.Helper()
	var text strings.Builder
	w := csv.NewWriter(&text)
	if err := w.WriteAll(append([][]string{columns}, rows...)); err != nil {
		t.Fatal(err)
	}
	return Manifest{Library: uuid.NewString(), CSV: "\ufeff" + text.String(), Files: []File{{Name: "原件.pdf", Size: 2048}}}
}

func createRow() []string {
	return []string{"r1", "create", "原件.pdf", "A1", "合同,第一行\n第二行", "service", "", "", "甲", "乙", "120.50", "CNY", "2026-01-01", "2027-01-01"}
}

func TestManifestStructure(t *testing.T) {
	good := createRow()
	for _, test := range []struct {
		name   string
		change func(*Manifest)
		code   int
	}{
		{"bom and quotes", func(*Manifest) {}, 0},
		{"invalid UTF-8", func(m *Manifest) { m.CSV += "\xff" }, 422},
		{"NUL", func(m *Manifest) { m.CSV += "\x00" }, 422},
		{"missing column", func(m *Manifest) { m.CSV = strings.Replace(m.CSV, "amount,", "", 1) }, 422},
		{"unclosed quote", func(m *Manifest) { m.CSV += "\"" }, 422},
		{"unexpected file", func(m *Manifest) { m.Files = append(m.Files, File{Name: "extra.pdf", Size: 32}) }, 422},
		{"duplicate file", func(m *Manifest) { m.Files = append(m.Files, m.Files[0]) }, 422},
		{"row key collision", func(m *Manifest) { *m = input(t, good, good) }, 422},
		{"invalid library", func(m *Manifest) { m.Library = "unknown" }, 422},
		{"oversized csv", func(m *Manifest) { m.CSV += strings.Repeat("x", 256<<10) }, 413},
	} {
		t.Run(test.name, func(t *testing.T) {
			m := input(t, good)
			test.change(&m)
			items, code := parse(m)
			if code != test.code {
				t.Fatalf("got %d want %d", code, test.code)
			}
			if code == 0 && (len(items) != 1 || items[0].Issue != "" || items[0].Spec.Target.Create.Title != good[4] || !items[0].Spec.Target.Normalize()) {
				t.Fatal(items)
			}
		})
	}
}

func TestAppendSelectionCannotOverrideCSV(t *testing.T) {
	zero := 0
	id := uuid.NewString()
	sel := Selection{Key: "r1", Contract: id, Expected: &zero}
	row := []string{"r1", "append", "原件.pdf", "", "", "", "", "", "", "", "", "", "", ""}
	m := input(t, row)
	m.Targets = []Selection{sel}
	items, code := parse(m)
	if code != 0 || items[0].Issue != "" || items[0].Spec.Target.Contract != id || *items[0].Spec.Target.Expected != 0 {
		t.Fatal(code, items)
	}
	for _, selections := range [][]Selection{{sel, sel}, {{Key: "other", Contract: id, Expected: &zero}}, {{Key: "r1", Contract: id}}} {
		m.Targets = selections
		if _, code := parse(m); code != 422 {
			t.Fatal("unbound or duplicated selection")
		}
	}
	row[6] = uuid.NewString()
	for _, m := range []Manifest{input(t, row), input(t, createRow())} {
		m.Targets = []Selection{sel}
		if _, code := parse(m); code != 422 {
			t.Fatal("replaced existing target")
		}
	}
}

func TestPartialPreflightAndIndependentStates(t *testing.T) {
	a, b, c := createRow(), createRow(), createRow()
	b[0], b[2] = "r2", "missing.pdf"
	c[0], c[2], c[3] = "r3", "good.pdf", "A3"
	m := input(t, a, b, c)
	m.Files = append(m.Files, File{Name: c[2], Size: 99})
	items, code := parse(m)
	if code != 0 || items[0].Issue != "duplicate_target" || items[1].Issue != "duplicate_target" || items[2].Issue != "" {
		t.Fatal(code, items)
	}
	b[3] = "A2"
	items, code = parse(input(t, a, b))
	if code != 0 || items[0].Issue != "" || items[1].Issue != "missing_file" {
		t.Fatal(code, items)
	}
	single := uploads.Spec{Size: 10}
	batch := Batch{Items: []Item{
		{ID: "1", Spec: single, State: "accepted"}, {ID: "2", Spec: single, State: "accepted"}, {ID: "3", Spec: single, State: "accepted"},
		{ID: "4", Spec: single, State: "accepted"}, {ID: "5", Spec: single, State: "waiting"},
		{ID: "6", Spec: single, State: "rejected", Issue: "invalid_content", transferFailed: true},
	}}
	batch.summarize(contracts.Status{Receipts: map[string]*contracts.Receipt{
		"1": {Task: "succeeded", State: "ready", Reused: true},
		"2": {Task: "failed", State: "failed"},
		"3": {Task: "awaiting_review", State: "awaiting_review"},
	}})
	if batch.Registered != 3 || batch.Total != 6 || batch.Bytes != 40 || batch.Items[1].Issue != "task_failed" || batch.Items[1].Registration != "accepted" || batch.Items[5].Transfer != "failed" {
		t.Fatal(batch)
	}
	for state, n := range map[string]int{"ready": 1, "awaiting_review": 1, "failed": 2, "unknown": 1, "waiting": 1} {
		if batch.Counts[state] != n {
			t.Fatal(state, batch.Counts)
		}
	}
}
