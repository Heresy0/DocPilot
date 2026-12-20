package storage

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"io"
	"log/slog"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
)

const originals = "contract-originals"

var (
	ErrIntegrity    = errors.New("original did not match")
	ErrStageMissing = errors.New("pinned stage version missing")
	objectName      = regexp.MustCompile("^[a-f0-9]{32}[.](pdf|docx)$")
)

type Object struct {
	Tenant, Key, Version, SHA, Format string
	Size                              int64
}

func (o Object) path() string {
	return "contracts/v1/" + strings.ReplaceAll(o.Tenant, "-", "") + "/" + o.Key
}

func (o Object) valid() bool {
	_, err := hex.DecodeString(o.SHA)
	return err == nil && len(o.SHA) == 64 && o.Size > 0 && o.Size <= 50<<20 && uuid.Validate(o.Tenant) == nil &&
		objectName.MatchString(o.Key) && strings.HasSuffix(o.Key, "."+o.Format)
}

func pinned(id string) bool { return id != "" && id != "null" }

// Originals receives a separate credential from the staging writer. Paths use
// opaque generated keys below a pre-mounted root, never user-supplied filenames.
type Originals struct {
	root   *os.Root
	bucket *Bucket
}

func OpenOriginals(path string, b *Bucket) (*Originals, error) {
	root, err := os.OpenRoot(path)
	if err != nil {
		return nil, err
	}
	return &Originals{root, b}, nil
}

func (a *Originals) Close() error { return a.root.Close() }

type Prepared struct {
	archive *Originals
	temp    string
	Object  Object
}

func (p *Prepared) Discard() {
	if err := p.archive.root.Remove(p.temp); err != nil && !errors.Is(err, os.ErrNotExist) {
		slog.Warn("temporary file retained")
	}
}

func verify(src io.Reader, dst io.Writer, obj Object) error {
	h := sha256.New()
	if dst != nil {
		dst = io.MultiWriter(h, dst)
	} else {
		dst = h
	}
	size, err := io.Copy(dst, io.LimitReader(src, obj.Size+1))
	if err != nil {
		return err
	}
	if size != obj.Size || hex.EncodeToString(h.Sum(nil)) != obj.SHA {
		return ErrIntegrity
	}
	return nil
}

func (a *Originals) read(ctx context.Context, name, key, version string, obj Object, dst io.Writer) error {
	if !pinned(version) {
		return ErrIntegrity
	}
	core := minio.Core{Client: a.bucket.client}
	body, info, _, err := core.GetObject(ctx, name, key, minio.GetObjectOptions{VersionID: version})
	if err != nil {
		switch minio.ToErrorResponse(err).Code {
		case "NoSuchVersion", "NoSuchKey", "NoSuchObject":
			if name == bucket {
				return ErrStageMissing
			}
			return os.ErrNotExist
		}
		return err
	}
	defer body.Close()
	if info.VersionID != version || info.Size != obj.Size {
		return ErrIntegrity
	}
	return verify(body, dst, obj)
}

func meter(stage string, start time.Time, n int64, err error) {
	slog.Info("archive_io", "stage", stage, "bytes", n, "elapsed_us", time.Since(start).Microseconds(), "success", err == nil)
}

// Prepare streams a pinned staging version to an exclusive scratch file and
// validates the package before deciding whether new formal copies are needed.
func (a *Originals) Prepare(ctx context.Context, src Object, prior string) (*Prepared, error) {
	start := time.Now()
	obj := src
	obj.Key = prior
	obj.Version = ""
	if obj.Key == "" {
		obj.Key = strings.ReplaceAll(uuid.NewString(), "-", "") + "." + src.Format
	}
	if !obj.valid() || !strings.HasPrefix(src.Key, "uploads/v1/"+src.Tenant+"/") || !pinned(src.Version) {
		return nil, ErrIntegrity
	}
	part := strings.ReplaceAll(uuid.NewString(), "-", "") + "." + src.Format + ".part"
	file, err := a.root.OpenFile(part, os.O_CREATE|os.O_EXCL|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	p := &Prepared{archive: a, temp: part, Object: obj}
	err = a.read(ctx, bucket, src.Key, src.Version, src, file)
	meter("stage_read_local_write", start, src.Size, err)
	if err == nil {
		err = file.Sync()
	}
	if err == nil {
		err = checkDocument(file, src.Size, src.Format)
	}
	closeErr := file.Close()
	if err == nil {
		err = closeErr
	}
	if err != nil {
		p.Discard()
		return nil, err
	}
	return p, nil
}

func (a *Originals) local(obj Object) (*os.File, error) {
	if !obj.valid() {
		return nil, ErrIntegrity
	}
	info, err := a.root.Lstat(obj.Key)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() != obj.Size {
		return nil, ErrIntegrity
	}
	f, err := a.root.Open(obj.Key)
	if err != nil {
		return nil, err
	}
	actual, err := f.Stat()
	if err != nil || !os.SameFile(info, actual) {
		f.Close()
		return nil, ErrIntegrity
	}
	if err = verify(f, nil, obj); err != nil {
		f.Close()
		return nil, err
	}
	if _, err = f.Seek(0, io.SeekStart); err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}

// Save is called only after committing the candidate key and generation.
// Neither local materialization nor a conditional PUT overwrites an existing
// object. A retry (including 412) always verifies the actual bytes again.
func (p *Prepared) Save(ctx context.Context) (string, error) {
	a, obj := p.archive, p.Object
	if err := a.root.Link(p.temp, obj.Key); err != nil && !errors.Is(err, os.ErrExist) {
		return "", err
	}
	dir, err := a.root.Open(".")
	if err != nil {
		return "", err
	}
	err = dir.Sync()
	dir.Close()
	if err != nil {
		return "", err
	}
	start := time.Now()
	local, err := a.local(obj)
	meter("local_read", start, obj.Size, err)
	if err != nil {
		return "", err
	}
	defer local.Close()
	opts := minio.PutObjectOptions{DisableMultipart: true, DisableContentSha256: true, UserMetadata: map[string]string{"sha256": obj.SHA}}
	opts.SetMatchETagExcept("*")
	if a.bucket.native {
		raw, _ := hex.DecodeString(obj.SHA)
		opts.UserMetadata["x-amz-checksum-sha256"] = base64.StdEncoding.EncodeToString(raw)
	}
	start = time.Now()
	put, err := a.bucket.client.PutObject(ctx, originals, obj.path(), local, obj.Size, opts)
	meter("conditional_put", start, obj.Size, err)
	if err != nil {
		switch minio.ToErrorResponse(err).Code {
		case "XAmzContentChecksumMismatch", "BadDigest", "InvalidDigest":
			return "", ErrIntegrity
		}
	}
	if err != nil && minio.ToErrorResponse(err).StatusCode != 412 {
		return "", err
	}
	stat, headErr := a.bucket.client.StatObject(ctx, originals, obj.path(), minio.StatObjectOptions{})
	if headErr != nil {
		return "", headErr
	}
	if stat.Size != obj.Size || !pinned(stat.VersionID) {
		return "", ErrIntegrity
	}
	if err == nil && (put.VersionID != stat.VersionID || put.Size != obj.Size) {
		return "", ErrIntegrity
	}
	reason := "disabled"
	if a.bucket.native {
		reason = "existing"
		if err == nil {
			start = time.Now()
			pinnedHead, headErr := a.bucket.client.StatObject(ctx, originals, obj.path(), minio.StatObjectOptions{VersionID: put.VersionID, Checksum: true})
			reason = "head_unavailable"
			if headErr == nil {
				if pinnedHead.VersionID != put.VersionID || pinnedHead.Size != obj.Size {
					return "", ErrIntegrity
				}
				ok, err := checksumProof(obj.SHA, put.ChecksumSHA256, pinnedHead.ChecksumSHA256, pinnedHead.ChecksumMode)
				if err != nil {
					return "", err
				}
				if ok {
					meter("formal_sha256", start, 0, nil)
					return put.VersionID, nil
				}
				reason = "no_full_sha256"
			}
		}
	}
	slog.Info("archive_verification", "method", "full_read", "reason", reason)
	start = time.Now()
	err = a.read(ctx, originals, obj.path(), stat.VersionID, obj, nil)
	meter("formal_full_read", start, obj.Size, err)
	if err != nil {
		return "", err
	}
	return stat.VersionID, nil
}
