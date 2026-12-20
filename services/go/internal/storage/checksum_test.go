package storage

import (
	"encoding/base64"
	"errors"
	"strings"
	"testing"
)

func TestChecksumProof(t *testing.T) {
	correct := base64.StdEncoding.EncodeToString(make([]byte, 32))
	wrong := base64.StdEncoding.EncodeToString([]byte(strings.Repeat("x", 32)))
	for _, tt := range []struct {
		reply, head, kind string
		skip, block       bool
	}{
		{correct, correct, "", true, false}, {correct, correct, "FULL_OBJECT", true, false},
		{correct, "", "", false, false}, {"", correct, "", false, false}, {correct, "??", "", false, false},
		{correct + "-2", correct + "-2", "COMPOSITE", false, false},
		{correct, wrong, "", false, true}, {wrong, "", "", false, true},
	} {
		ok, err := checksumProof(strings.Repeat("0", 64), tt.reply, tt.head, tt.kind)
		if ok != tt.skip || errors.Is(err, ErrIntegrity) != tt.block {
			t.Errorf("%+v", tt)
		}
	}
}
