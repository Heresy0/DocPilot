package storage

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/minio/minio-go/v7"
)

// The final part may be smaller. The file limit bounds ListParts to ten entries.
const PartBytes int64 = 5 << 20

var ErrNoUpload = errors.New("multipart handle not found")
var ErrMergeMissing = errors.New("no merged object for the missing upload")

type Part struct {
	Number int    `json:"number"`
	Start  int64  `json:"start"`
	Size   int64  `json:"size"`
	SHA    string `json:"sha256"`
	ETag   string `json:"-"` // Only an opaque handle for CompleteMultipartUpload.
}

func (b *Bucket) BeginParts(ctx context.Context, key, attempt string) (string, error) {
	core := minio.Core{Client: b.client}
	return core.NewMultipartUpload(ctx, bucket, key, minio.PutObjectOptions{UserMetadata: map[string]string{
		"x-amz-checksum-algorithm": "SHA256", "Attempt": attempt,
	}})
}

func (b *Bucket) WritePart(ctx context.Context, key, handle string, n int, data []byte) (err error) {
	start := time.Now()
	defer func() { meter("part_write", start, int64(len(data)), err) }()
	core := minio.Core{Client: b.client}
	sum := sha256.Sum256(data)
	encoded := base64.StdEncoding.EncodeToString(sum[:])
	h := http.Header{}
	h.Set("x-amz-checksum-sha256", encoded)
	p, err := core.PutObjectPart(ctx, bucket, key, handle, n, bytes.NewReader(data), int64(len(data)), minio.PutObjectPartOptions{DisableContentSha256: true, CustomHeader: h})
	if err != nil {
		return err
	}
	if p.ETag == "" || p.ChecksumSHA256 != encoded {
		return ErrIntegrity
	}
	return nil
}

// A lost PUT response is recoverable: the provider must return the SHA-256
// of that exact part. Do not infer content from size or multipart ETag.
func (b *Bucket) Parts(ctx context.Context, key, handle string) ([]Part, error) {
	core := minio.Core{Client: b.client}
	reply, err := core.ListObjectParts(ctx, bucket, key, handle, 0, 11)
	if err != nil {
		if minio.ToErrorResponse(err).Code == "NoSuchUpload" {
			return nil, ErrNoUpload
		}
		return nil, err
	}
	if reply.IsTruncated || len(reply.ObjectParts) > 10 {
		return nil, ErrIntegrity
	}
	parts := make([]Part, 0, len(reply.ObjectParts))
	for _, p := range reply.ObjectParts {
		sum, err := base64.StdEncoding.DecodeString(p.ChecksumSHA256)
		if err != nil || len(sum) != sha256.Size || p.ETag == "" {
			return nil, ErrIntegrity
		}
		parts = append(parts, Part{p.PartNumber, int64(p.PartNumber-1) * PartBytes, p.Size, hex.EncodeToString(sum), strings.Trim(p.ETag, "\"")})
	}
	return parts, nil
}

func (b *Bucket) MergeParts(ctx context.Context, key, handle string, list []Part) (string, error) {
	core := minio.Core{Client: b.client}
	parts := make([]minio.CompletePart, 0, len(list))
	for i, p := range list {
		sum, err := hex.DecodeString(p.SHA)
		if err != nil || len(sum) != sha256.Size || p.Number != i+1 || p.ETag == "" {
			return "", ErrIntegrity
		}
		parts = append(parts, minio.CompletePart{PartNumber: p.Number, ETag: p.ETag, ChecksumSHA256: base64.StdEncoding.EncodeToString(sum)})
	}
	info, err := core.CompleteMultipartUpload(ctx, bucket, key, handle, parts, minio.PutObjectOptions{})
	if err != nil {
		return "", err
	}
	if !pinned(info.VersionID) {
		return "", ErrIntegrity
	}
	return info.VersionID, nil
}

// Recover only after NoSuchUpload while finishing a known merge. HEAD is a
// locator, never a proof. Bind the opaque, server-generated attempt and then
// read the entire immutable version even if HEAD includes a checksum.
func (b *Bucket) FindMerge(ctx context.Context, key, attempt string) (string, error) {
	o, err := b.client.StatObject(ctx, bucket, key, minio.StatObjectOptions{})
	if err != nil {
		// The SDK may synthesize NoSuchKey for a proxy's bare 404. Only a
		// storage response without a tombstone or version can allow a reset.
		reply := minio.ToErrorResponse(err)
		if reply.StatusCode == http.StatusNotFound && reply.Code == "NoSuchKey" &&
			reply.RequestID != "" && !o.IsDeleteMarker && o.VersionID == "" {
			return "", ErrMergeMissing
		}
		return "", err
	}
	if !pinned(o.VersionID) || attempt == "" || o.Metadata.Get("X-Amz-Meta-Attempt") != attempt {
		return "", ErrIntegrity
	}
	return o.VersionID, nil
}

func (b *Bucket) VerifyMerge(ctx context.Context, key, version, sha string, size int64) error {
	start := time.Now()
	vault := Originals{bucket: b}
	err := vault.read(ctx, bucket, key, version, Object{SHA: sha, Size: size}, nil)
	meter("merged_stage_read", start, size, err)
	return err
}
