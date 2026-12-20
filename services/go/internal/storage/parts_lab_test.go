package storage

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
)

func TestNativePartsLab(t *testing.T) {
	if os.Getenv("DOC_PILOT_MINIO_LAB") != "1" {
		t.Skip("isolated staging only")
	}
	secret, err := os.ReadFile("/run/secrets/writer")
	if err != nil {
		t.Fatal("writer not mounted")
	}
	b, err := New("contract-originals:9000", "writer", string(secret), false)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	key, attempt := "uploads/v1/test/"+uuid.NewString(), uuid.NewString()
	handle, err := b.BeginParts(ctx, key, attempt)
	if err != nil {
		t.Fatal("create", err)
	}
	data := append([]byte("%PDF-1.7\n"), make([]byte, 9<<20)...)
	sum := sha256.Sum256(data)
	expected := hex.EncodeToString(sum[:])
	if err = b.WritePart(ctx, key, handle, 2, data[PartBytes:]); err != nil {
		t.Fatal("second", err)
	}
	if err = b.WritePart(ctx, key, handle, 1, data[:PartBytes]); err != nil {
		t.Fatal("first", err)
	}
	parts, err := b.Parts(ctx, key, handle)
	if err != nil || len(parts) != 2 {
		t.Fatal("list", err)
	}
	v, err := b.MergeParts(ctx, key, handle, parts)
	if err != nil {
		t.Fatal("merge", err)
	}
	if _, err = b.Parts(ctx, key, handle); !errors.Is(err, ErrNoUpload) {
		t.Fatal("merged listing", err)
	}
	ref, err := b.FindMerge(ctx, key, attempt)
	if err != nil || v != ref {
		t.Fatal("recover", err)
	}
	if _, err = b.FindMerge(ctx, key, uuid.NewString()); !errors.Is(err, ErrIntegrity) {
		t.Fatal("attempt substitution")
	}
	if err = b.VerifyMerge(ctx, key, v, expected, int64(len(data))); err != nil {
		t.Fatal("verify", err)
	}
	info, err := b.client.StatObject(ctx, bucket, key, minio.StatObjectOptions{VersionID: v, Checksum: true})
	if err != nil {
		t.Fatal("head", err)
	}
	t.Logf("size=%d version=%s native=%q SHA256=%s", info.Size, v, info.ChecksumSHA256, expected)
	data[len(data)-1]++
	bad := sha256.Sum256(data)
	if !errors.Is(b.VerifyMerge(ctx, key, v, hex.EncodeToString(bad[:]), int64(len(data))), ErrIntegrity) {
		t.Fatal("changed bytes")
	}
}
