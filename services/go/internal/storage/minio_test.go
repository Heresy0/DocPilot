package storage

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"
)

type dropPut struct{ base http.RoundTripper }

func (d dropPut) RoundTrip(r *http.Request) (*http.Response, error) {
	res, err := d.base.RoundTrip(r)
	if err == nil && r.Method == "PUT" && res.StatusCode == 200 {
		io.Copy(io.Discard, res.Body)
		res.Body.Close()
		return nil, errors.New("synthetic lost response")
	}
	return res, err
}

func TestIsolatedMinIO(t *testing.T) {
	if os.Getenv("DOC_PILOT_MINIO_LAB") != "1" {
		t.Skip("requires isolated Compose fixture")
	}
	secret := func(name string) string {
		p, err := os.ReadFile("/run/secrets/" + name)
		if err != nil {
			t.Fatal("missing lab credential")
		}
		return strings.TrimSpace(string(p))
	}
	const endpoint = "contract-originals:9000"
	writer, err := New(endpoint, "writer", secret("writer"), false)
	if err != nil {
		t.Fatal(err)
	}
	archive, err := New(endpoint, "archive", secret("archive"), false)
	if err != nil {
		t.Fatal(err)
	}
	makeSDK := func(transport http.RoundTripper) *minio.Client {
		c, err := minio.New(endpoint, &minio.Options{Creds: credentials.NewStaticV4("upload-archive", secret("archive"), ""),
			Region: "us-east-1", BucketLookup: minio.BucketLookupPath, MaxRetries: 1, TrailingHeaders: true, Transport: transport})
		if err != nil {
			t.Fatal(err)
		}
		return c
	}
	ctx, cancel := context.WithTimeout(t.Context(), 2*time.Minute)
	defer cancel()
	sdk := makeSDK(nil)
	data := append([]byte("%PDF-1.7\n"), make([]byte, 9<<20)...)
	size := int64(len(data))
	hash := sha256.Sum256(data)
	b64 := base64.StdEncoding.EncodeToString(hash[:])
	summary := map[string]any{"bytes": size, "sha256": b64, "client": "minio-go/v7"}
	name := uuid.NewString()
	stage := "uploads/v1/test/" + name
	base := "contracts/v1/test/" + name + "/"
	version, err := writer.Put(ctx, stage, bytes.NewReader(data), size)
	if err != nil {
		t.Fatal(err)
	}
	changed := bytes.Repeat([]byte{'x'}, len(data))
	newer, err := writer.Put(ctx, stage, bytes.NewReader(changed), size)
	if err != nil || newer == version {
		t.Fatal("same-name stage version")
	}
	obj := Object{SHA: hex.EncodeToString(hash[:]), Size: size}
	vault := Originals{bucket: archive}
	for _, missing := range []string{"", "null"} {
		if !errors.Is(vault.read(ctx, bucket, stage, missing, obj, nil), ErrIntegrity) {
			t.Fatal("unversioned stage read permitted")
		}
	}
	summary["unversioned_rejected"] = true
	if err = vault.read(ctx, bucket, stage, version, obj, nil); err != nil {
		t.Fatal(err)
	}
	if !errors.Is(vault.read(ctx, bucket, stage, newer, obj, nil), ErrIntegrity) {
		t.Fatal("version substitution")
	}
	summary["source_fixed"] = true
	summary["source_version"] = version
	type evidence struct {
		Version, Reply, Head, Type      string
		Length, WriteUS, HeadUS, ReadUS int64
		Match                           bool
	}
	check := func(mode, key string, info minio.UploadInfo, start time.Time) {
		now := time.Now()
		if !pinned(info.VersionID) {
			t.Fatal(mode, "no stable version")
		}
		head, err := sdk.StatObject(ctx, originals, key, minio.StatObjectOptions{VersionID: info.VersionID, Checksum: true})
		if err != nil || head.VersionID != info.VersionID {
			t.Fatal(mode, "version head", err)
		}
		read := time.Now()
		if err = vault.read(ctx, originals, key, info.VersionID, obj, nil); err != nil {
			t.Fatal(mode, err)
		}
		summary[mode] = evidence{info.VersionID, info.ChecksumSHA256, head.ChecksumSHA256, head.ChecksumMode, head.Size,
			now.Sub(start).Microseconds(), read.Sub(now).Microseconds(), time.Since(read).Microseconds(), head.ChecksumSHA256 == b64 && info.ChecksumSHA256 == b64}
	}
	opts := minio.PutObjectOptions{DisableContentSha256: true, DisableMultipart: true}
	opts.SetMatchETagExcept("*")
	native := opts
	native.UserMetadata = map[string]string{"x-amz-checksum-sha256": b64}
	trailer := opts
	trailer.Checksum = minio.ChecksumSHA256
	for _, tt := range []struct {
		name string
		c    *minio.Client
		opts minio.PutObjectOptions
	}{
		{"plain", archive.client, opts}, {"header", sdk, native}, {"trailer", sdk, trailer},
		{"multipart", sdk, minio.PutObjectOptions{DisableContentSha256: true, Checksum: minio.ChecksumSHA256, PartSize: 5 << 20}},
	} {
		start := time.Now()
		info, err := tt.c.PutObject(ctx, originals, base+tt.name, bytes.NewReader(data), size, tt.opts)
		if err != nil {
			summary[tt.name] = minio.ToErrorResponse(err).Code
			t.Log(tt.name, err)
			continue
		}
		check(tt.name, base+tt.name, info, start)
	}
	for _, tt := range []struct {
		name     string
		content  []byte
		expected string
	}{
		{"truncated", data[:len(data)-1], b64}, {"changed", changed, b64}, {"wrong", data, base64.StdEncoding.EncodeToString(make([]byte, 32))},
	} {
		bad := opts
		bad.UserMetadata = map[string]string{"x-amz-checksum-sha256": tt.expected}
		_, err := sdk.PutObject(ctx, originals, base+tt.name, bytes.NewReader(tt.content), int64(len(tt.content)), bad)
		if err == nil {
			t.Fatal("server ignored checksum", tt.name)
		}
		summary[tt.name] = minio.ToErrorResponse(err).Code
	}
	_, err = archive.client.PutObject(ctx, originals, base+"plain", bytes.NewReader(changed), size, opts)
	if minio.ToErrorResponse(err).StatusCode != 412 {
		t.Fatal("no PUT protection")
	}
	summary["existing_put"] = 412
	src := minio.CopySrcOptions{Bucket: bucket, Object: stage, VersionID: version}
	start := time.Now()
	copyInfo, err := sdk.CopyObject(ctx, minio.CopyDestOptions{Bucket: originals, Object: base + "copy", ChecksumType: minio.ChecksumSHA256}, src)
	if err != nil {
		summary["copy"] = minio.ToErrorResponse(err).Code
	} else {
		check("copy", base+"copy", copyInfo, start)
		core := minio.Core{Client: sdk}
		_, err = core.CopyObject(ctx, bucket, stage, originals, base+"copy", map[string]string{"If-None-Match": "*", "x-amz-checksum-algorithm": "SHA256"}, src, opts)
		if err == nil {
			h, err := sdk.StatObject(ctx, originals, base+"copy", minio.StatObjectOptions{})
			if err != nil {
				t.Fatal(err)
			}
			summary["copy_replaced"] = h.VersionID != copyInfo.VersionID
		} else {
			summary["existing_copy"] = minio.ToErrorResponse(err).Code
		}
	}
	transport, err := minio.DefaultTransport(false)
	if err != nil {
		t.Fatal(err)
	}
	lossy := makeSDK(dropPut{transport})
	_, err = lossy.PutObject(ctx, originals, base+"lost", bytes.NewReader(data), size, native)
	if err == nil {
		t.Fatal("missing fault")
	}
	_, err = sdk.PutObject(ctx, originals, base+"lost", bytes.NewReader(data), size, native)
	if minio.ToErrorResponse(err).StatusCode != 412 {
		t.Fatal("repeat must conflict")
	}
	h, err := sdk.StatObject(ctx, originals, base+"lost", minio.StatObjectOptions{})
	if err != nil || vault.read(ctx, originals, base+"lost", h.VersionID, obj, nil) != nil {
		t.Fatal("lost response recovery")
	}
	summary["lost_then_412_full_read"] = true
	out, _ := json.Marshal(summary)
	fmt.Println(string(out))
}
