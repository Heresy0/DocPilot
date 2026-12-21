// Package storage handles private staging and version-pinned contract originals.
package storage

import (
	"context"
	"errors"
	"io"
	"strings"
	"time"

	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"
)

const bucket = "contract-staging"

type Bucket struct {
	client *minio.Client
	native bool
}

func New(endpoint, role, secret string, secure bool) (*Bucket, error) {
	return connect(endpoint, role, secret, secure, false)
}

// Archive alone may opt into a previously validated single-PUT checksum path.
func Archive(endpoint, secret string, secure, native bool) (*Bucket, error) {
	return connect(endpoint, "archive", secret, secure, native)
}

func connect(endpoint, role, secret string, secure, native bool) (*Bucket, error) {
	client, err := minio.New(endpoint, &minio.Options{TrailingHeaders: native,
		Creds:  credentials.NewStaticV4("upload-"+role, secret, ""),
		Region: "us-east-1", Secure: secure, BucketLookup: minio.BucketLookupPath, MaxRetries: 1,
	})
	return &Bucket{client, native}, err
}

func (b *Bucket) Put(ctx context.Context, key string, r io.Reader, size int64) (string, error) {
	start := time.Now()
	info, err := b.client.PutObject(ctx, bucket, key, r, size, minio.PutObjectOptions{
		DisableMultipart: true, DisableContentSha256: true,
	})
	meter("stage_write", start, size, err)
	if err != nil {
		return "", err
	}
	if info.VersionID == "" || info.VersionID == "null" || info.Size != size {
		return "", errors.New("unversioned or incomplete upload")
	}
	return info.VersionID, nil
}

// Only invoked for terminal sessions. Includes superseded attempts and delete markers.
func (b *Bucket) Sweep(ctx context.Context, prefix, key string, apply bool) (int, error) {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	n := 0
	if !strings.HasPrefix(prefix, "uploads/v1/") || !strings.HasSuffix(prefix, "/") || (key != "" && !strings.HasPrefix(key, prefix)) {
		return 0, errors.New("invalid cleanup scope")
	}
	for o := range b.client.ListObjectsIter(ctx, bucket, minio.ListObjectsOptions{WithVersions: true, Recursive: true, Prefix: prefix}) {
		if o.Err != nil {
			return n, o.Err
		}
		if !strings.HasPrefix(o.Key, prefix) || o.VersionID == "" || o.VersionID == "null" {
			return n, errors.New("missing version")
		}
		n++
		if apply {
			if err := b.client.RemoveObject(ctx, bucket, o.Key, minio.RemoveObjectOptions{VersionID: o.VersionID}); err != nil {
				return n, err
			}
		}
	}
	if key == "" {
		return n, ctx.Err()
	}
	core := minio.Core{Client: b.client}
	for o := range b.client.ListIncompleteUploads(ctx, bucket, key, true) {
		if o.Err != nil {
			return n, o.Err
		}
		if o.Key != key || o.UploadID == "" {
			return n, errors.New("invalid multipart listing")
		}
		n++
		if apply {
			if err := core.AbortMultipartUpload(ctx, bucket, o.Key, o.UploadID); err != nil {
				return n, err
			}
		}
	}
	return n, ctx.Err()
}
