package contracts

import (
	"testing"

	"github.com/google/uuid"
)

func TestFields(t *testing.T) {
	for _, tt := range []struct {
		k, v  string
		valid bool
	}{
		{"currency", "CNY", true}, {"currency", "cny", false},
		{"amount", "00001.220", true}, {"amount", "9999999999999999.99", true},
		{"amount", "10000000000000000", false}, {"amount", "-1", false}, {"amount", "0.001", false},
		{"party_a", " ", false}, {"party_b", "", false}, {"unknown", "x", false},
		{"signed_on", "2024-02-29", true}, {"expires_on", "2026-02-29", false},
	} {
		n := 0
		c := "CNY"
		target := Target{Library: uuid.NewString(), Contract: uuid.NewString(), Expected: &n, Fields: map[string]*string{"currency": &c}}
		target.Fields[tt.k] = &tt.v
		if target.Normalize() != tt.valid {
			t.Errorf("unexpected validation: %+v", tt)
		}
	}
}

func TestExclusiveTargetsAndRequiredFields(t *testing.T) {
	n := 0
	s := "2026-03-02"
	e := "2026-03-01"
	a := "4.56"
	tid, cid := uuid.NewString(), uuid.NewString()
	for _, tt := range []Target{
		{Library: tid, Contract: cid},
		{Library: tid, Contract: cid, Expected: &n, Create: &NewContract{"1", "example", "service"}},
		{Library: tid, Contract: cid, Expected: &n, Fields: map[string]*string{"amount": &a}},
		{Library: tid, Contract: cid, Expected: &n, Fields: map[string]*string{"signed_on": &s, "expires_on": &e}},
	} {
		if tt.Normalize() {
			t.Fatal("invalid combination")
		}
	}
}
