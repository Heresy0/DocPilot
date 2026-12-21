// Package imports maps a manifest to regular upload sessions. It never handles file bytes.
package imports

import (
	"encoding/csv"
	"io"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/google/uuid"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/uploads"
)

type File struct {
	Name string `json:"filename"`
	Size int64  `json:"size"`
	SHA  string `json:"sha256,omitempty"`
}

// A preflight selection fills only blank append columns in the source CSV.
type Selection struct {
	Key      string `json:"row_key"`
	Contract string `json:"contract_id"`
	Expected *int   `json:"expected_version_no"`
}

type Manifest struct {
	Targets []Selection `json:"targets,omitempty"`
	Library string      `json:"library_id"`
	CSV     string      `json:"csv"`
	Files   []File      `json:"files"`
}

type Item struct {
	transferFailed bool
	Delegation     string       `json:"delegation_id,omitempty"`
	Key            string       `json:"row_key"`
	Spec           uploads.Spec `json:"spec"`
	Issue          string       `json:"issue,omitempty"`
	ID             string       `json:"upload_id,omitempty"`
	Revision       int          `json:"revision"`
	State          string       `json:"state"`
	uploads.Progress
	Receipt *contracts.Receipt `json:"receipt,omitempty"`
}

const manifestLimit = 1 << 30

var rowKey = regexp.MustCompile("^[A-Za-z0-9_-]{1,64}$")
var date = regexp.MustCompile("^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
var money = regexp.MustCompile("^[0-9]{1,16}([.][0-9]{1,2})?$")
var columns = strings.Split("row_key,mode,filename,number,title,kind,contract_id,expected_version_no,party_a,party_b,amount,currency,signed_on,expires_on", ",")

func parse(m Manifest) ([]Item, int) {
	lib, err := uuid.Parse(m.Library)
	if err != nil || lib.String() != m.Library || !utf8.ValidString(m.CSV) || strings.ContainsAny(m.CSV, "\x00\ufffd") {
		return nil, 422
	}
	if len(m.CSV) > 256<<10 || len(m.Files) > 100 || len(m.Targets) > 100 {
		return nil, 413
	}
	selections := map[string]Selection{}
	for _, t := range m.Targets {
		if _, exists := selections[t.Key]; exists || !rowKey.MatchString(t.Key) || t.Expected == nil {
			return nil, 422
		}
		selections[t.Key] = t
	}
	files := map[string]File{}
	for _, f := range m.Files {
		if _, ok := files[f.Name]; ok {
			return nil, 422
		}
		files[f.Name] = f
	}
	r := csv.NewReader(strings.NewReader(strings.TrimPrefix(m.CSV, "\ufeff")))
	header, err := r.Read()
	history := slices.Equal(header, append(slices.Clone(columns), "group_key", "version_order"))
	if err != nil || (!history && !slices.Equal(header, columns)) {
		return nil, 422
	}
	seen := map[string]bool{}
	names := map[string]int{}
	targets := map[string]int{}
	groups := map[string]series{}
	var items []Item
	var total int64
	for {
		row, err := r.Read()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, 422
		}
		if len(items) >= 100 {
			return nil, 413
		}
		for i := range row {
			row[i] = strings.TrimSpace(row[i])
		}
		if !rowKey.MatchString(row[0]) || seen[row[0]] {
			return nil, 422
		}
		seen[row[0]] = true
		if x, ok := selections[row[0]]; ok {
			if row[1] != "append" || row[6] != "" || row[7] != "" {
				return nil, 422
			}
			row[6], row[7] = x.Contract, strconv.Itoa(*x.Expected)
			delete(selections, row[0])
		}
		f, ok := files[row[2]]
		names[row[2]]++
		it := Item{Key: row[0], Spec: uploads.Spec{Filename: row[2], Size: f.Size, Digest: f.SHA}}
		t := &it.Spec.Target
		t.Library = m.Library
		t.Fields = map[string]*string{}
		for i := 8; i < len(columns); i++ {
			value := row[i]
			if value == "" {
				continue
			}
			if (i >= 12 && !date.MatchString(value)) || (i == 10 && !money.MatchString(value)) {
				it.Issue = "invalid_fields"
			}
			t.Fields[columns[i]] = &value
		}
		if history && (row[14] != "" || row[15] != "") {
			order, err := strconv.Atoi(row[15])
			prev := groups[row[14]]
			if !rowKey.MatchString(row[14]) || err != nil || strconv.Itoa(order) != row[15] || order != prev.order+1 {
				return nil, 422
			}
			it.Spec.History = &uploads.History{Group: row[14], Order: order, Previous: prev.last}
			if order > 1 {
				if row[1] != "append" || row[6] != prev.contract || row[7] != strconv.Itoa(prev.next) || row[3]+row[4]+row[5] != "" {
					return nil, 422
				}
				if prev.contract == "" {
					t.FromRow = prev.last
				}
			}
		}
		switch row[1] {
		case "create":
			if row[3] == "" || row[4] == "" || row[5] == "" || row[6] != "" || row[7] != "" {
				it.Issue = "invalid_create"
			}
			t.Create = &contracts.NewContract{Number: row[3], Title: row[4], Kind: row[5]}
		case "append":
			id, e := uuid.Parse(row[6])
			n, err := strconv.Atoi(row[7])
			if (t.FromRow == "" && (e != nil || id.String() != row[6])) || err != nil || n < 0 || strconv.Itoa(n) != row[7] || row[3]+row[4]+row[5] != "" {
				it.Issue = "invalid_append"
			}
			t.Contract = row[6]
			t.Expected = &n
		default:
			it.Issue = "invalid_mode"
		}
		if !ok {
			it.Issue = "missing_file"
		} else if it.Spec.Validate(50<<20) != 0 {
			it.Issue = "invalid_file"
		} else {
			total += f.Size
		}
		if h := it.Spec.History; h != nil {
			if it.Issue == "invalid_mode" || it.Issue == "invalid_create" || it.Issue == "invalid_append" {
				return nil, 422
			}
			next := 1
			if t.Expected != nil {
				if *t.Expected >= 2147483647 {
					return nil, 422
				}
				next = *t.Expected + 1
			}
			groups[h.Group] = series{h.Order, it.Key, t.Contract, next}
		}
		if k := targetKey(*t); k != "" && (it.Spec.History == nil || it.Spec.History.Order == 1) {
			targets[k]++
		}
		items = append(items, it)
	}
	if total > manifestLimit {
		return nil, 413
	}
	if len(items) == 0 || len(selections) != 0 {
		return nil, 422
	}
	for k := range files {
		if names[k] == 0 {
			return nil, 422
		}
	}
	for i := range items {
		it := &items[i]
		if names[it.Spec.Filename] > 1 {
			it.Issue = "duplicate_filename"
		}
		if targets[targetKey(it.Spec.Target)] > 1 {
			it.Issue = "duplicate_target"
		}
	}
	return items, 0
}

type series struct {
	order          int
	last, contract string
	next           int
}

func targetKey(t contracts.Target) string {
	if t.Create != nil && t.Create.Number != "" {
		return "new:" + t.Create.Number
	}
	if t.Contract != "" {
		return "append:" + t.Contract
	}
	return ""
}
