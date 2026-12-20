// Package contracts implements the small write-side contract shared with the
// Python archive, relay and document worker.
package contracts

import (
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
)

type NewContract struct {
	Number string `json:"number"`
	Title  string `json:"title"`
	Kind   string `json:"kind"`
}

type Target struct {
	// Only the server's CSV mapper can derive a target from a previous receipt.
	FromRow  string             `json:"from_row,omitempty"`
	Create   *NewContract       `json:"create,omitempty"`
	Library  string             `json:"library_id"`
	Contract string             `json:"contract_id,omitempty"`
	Expected *int               `json:"expected_version_no,omitempty"`
	Fields   map[string]*string `json:"fields,omitempty"`
}

var (
	currency = regexp.MustCompile("^[A-Z]{3}$")
	decimal  = regexp.MustCompile("^[0-9]+([.][0-9]+)?$")
)

func label(v string, max int) bool {
	return v != "" && utf8.RuneCountInString(v) <= max && !strings.ContainsAny(v, "\x00\ufffd")
}

func canonicalID(raw string) bool {
	id, err := uuid.Parse(raw)
	return err == nil && id.String() == raw
}

// Decimal(18,2) without floats, rounding or scientific notation.
func amount(s string) (string, bool) {
	if !decimal.MatchString(s) {
		return "", false
	}
	whole, frac, _ := strings.Cut(s, ".")
	whole = strings.TrimLeft(whole, "0")
	frac = strings.TrimRight(frac, "0")
	if len(whole) > 16 || len(frac) > 2 {
		return "", false
	}
	if whole == "" {
		whole = "0"
	}
	return whole + "." + (frac + "00")[:2], true
}

func (t *Target) Normalize() bool {
	if !canonicalID(t.Library) {
		return false
	}
	if c := t.Create; c != nil {
		c.Number = strings.TrimSpace(c.Number)
		c.Title = strings.TrimSpace(c.Title)
		if t.FromRow != "" || t.Contract != "" || t.Expected != nil || !label(c.Number, 100) || !label(c.Title, 200) {
			return false
		}
		switch c.Kind {
		case "procurement", "service", "sales", "lease", "license", "confidentiality", "other":
		default:
			return false
		}
	} else if t.Expected == nil || *t.Expected < 0 || *t.Expected > 2147483647 {
		return false
	} else if t.FromRow != "" {
		if t.Contract != "" || *t.Expected == 0 || len(t.FromRow) > 64 {
			return false
		}
	} else if !canonicalID(t.Contract) {
		return false
	}
	fields := t.Fields
	for name, p := range fields {
		switch name {
		case "party_a", "party_b", "amount", "currency", "signed_on", "expires_on":
		default:
			return false
		}
		if p == nil {
			delete(fields, name)
			continue
		}
		value := *p
		switch name {
		case "party_a", "party_b":
			value = strings.TrimSpace(value)
			if !label(value, 200) {
				return false
			}
		case "currency":
			if !currency.MatchString(value) {
				return false
			}
		case "amount":
			var ok bool
			value, ok = amount(value)
			if !ok {
				return false
			}
		case "signed_on", "expires_on":
			parsed, err := time.Parse(time.DateOnly, value)
			if err != nil || parsed.Year() < 1 || parsed.Format(time.DateOnly) != value {
				return false
			}
		}
		fields[name] = &value
	}
	if fields["amount"] != nil && fields["currency"] == nil {
		return false
	}
	from, to := fields["signed_on"], fields["expires_on"]
	return from == nil || to == nil || *from <= *to
}
