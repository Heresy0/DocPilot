package imports

import (
	"encoding/csv"
	"strings"
	"testing"

	"github.com/google/uuid"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/uploads"
)

func groupCSV(t *testing.T, rows ...[]string) Manifest {
	t.Helper()
	var b strings.Builder
	w := csv.NewWriter(&b)
	if err := w.WriteAll(append([][]string{append(append([]string{}, columns...), "group_key", "version_order")}, rows...)); err != nil {
		t.Fatal(err)
	}
	m := Manifest{Library: uuid.NewString(), CSV: b.String()}
	for _, r := range rows {
		m.Files = append(m.Files, File{Name: r[2], Size: 100})
	}
	return m
}

func TestHistoryRules(t *testing.T) {
	a := append(createRow(), "new", "1")
	b := []string{"r2", "append", "later.pdf", "", "", "", "", "1", "", "", "", "", "", "", "new", "2"}
	c := []string{"r3", "append", "next.pdf", "", "", "", "", "2", "", "", "", "", "", "", "new", "3"}
	id := uuid.NewString()
	d := []string{"r4", "append", "now.pdf", "", "", "", id, "5", "", "", "", "", "", "", "old", "1"}
	e := []string{"r5", "append", "soon.pdf", "", "", "", id, "6", "", "", "", "", "", "", "old", "2"}
	items, code := parse(groupCSV(t, a, d, b, e, c))
	if code != 0 || len(items) != 5 {
		t.Fatal(code)
	}
	for _, it := range items {
		if it.Issue != "" || !it.Spec.Target.Normalize() {
			t.Fatal(it)
		}
	}
	if items[4].Spec.Target.FromRow != "r2" || items[3].Spec.History.Previous != "r4" {
		t.Fatal(items)
	}
	for _, change := range []struct {
		index int
		value string
	}{
		{1, "create"}, {6, id}, {7, "0"}, {14, "other"}, {15, "3"}, {15, "2.0"}, {15, ""}, {15, "1"}, {15, "02"},
	} {
		modified := append([]string{}, b...)
		modified[change.index] = change.value
		if _, code := parse(groupCSV(t, a, modified)); code != 422 {
			t.Errorf("%+v returned %d", change, code)
		}
	}
	e[6] = uuid.NewString()
	if _, code := parse(groupCSV(t, d, e)); code != 422 {
		t.Fatal("changed contract")
	}
}

func TestHistoryProgress(t *testing.T) {
	expected := 1
	for _, tc := range []struct {
		state, task string
		current     bool
		want        string
	}{
		{"pending", "running", false, "blocked"}, {"awaiting_review", "awaiting_review", false, "blocked"}, {"failed", "failed", false, "blocked"},
		{"ready", "succeeded", false, "blocked"}, {"ready", "succeeded", true, "staged"},
	} {
		b := Batch{Overview: Overview{Confirmed: true}, Items: []Item{
			{Key: "one", ID: "a", State: "accepted"},
			{Key: "other", ID: "b", State: "staged"},
			{Key: "two", ID: "c", State: "staged", Spec: uploads.Spec{History: &uploads.History{Group: "h", Order: 2, Previous: "one"}, Target: contracts.Target{Expected: &expected}}},
		}}
		b.summarize(contracts.Status{Receipts: map[string]*contracts.Receipt{"a": {Number: 1, State: tc.state, Task: tc.task, Current: tc.current}}})
		if b.Items[1].State != "staged" || b.Items[2].State != tc.want || b.Total != 3 {
			t.Fatal(b)
		}
	}
}

func TestSafeCSV(t *testing.T) {
	for _, value := range []string{"\t=1", " +1", "－5", "\ufeff@sum", "-r", "\n\r=1"} {
		if !strings.HasPrefix(safeCell(value), "'") {
			t.Fatal(value)
		}
	}
	if safeCell("普通,文件.pdf") != "普通,文件.pdf" {
		t.Fatal("escaped ordinary text")
	}
}
