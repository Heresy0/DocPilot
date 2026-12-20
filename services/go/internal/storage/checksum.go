package storage

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"strings"
)

// The only eligible operation is a fresh successful single PUT with a
// server-validated SHA-256 header, matching response and version-specific HEAD.
// Missing or composite evidence requires a full read. A contradiction blocks
// registration even if another source appears to match.
func checksumProof(expected, reply, head, kind string) (bool, error) {
	digest, err := hex.DecodeString(expected)
	if err != nil || len(digest) != sha256.Size {
		return false, ErrIntegrity
	}
	if kind != "" && kind != "FULL_OBJECT" {
		return false, nil
	}
	complete := true
	for _, v := range []string{reply, head} {
		if v == "" || strings.Contains(v, "-") {
			complete = false
			continue
		}
		raw, err := base64.StdEncoding.Strict().DecodeString(v)
		if err != nil || len(raw) != sha256.Size {
			complete = false
			continue
		}
		if !bytes.Equal(digest, raw) {
			return false, ErrIntegrity
		}
	}
	return complete, nil
}
