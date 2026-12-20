package storage

import (
	"context"
	"errors"
	"io"
	"os"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
)

// Replica is internal to the read-only reconciliation process. A full key or
// filesystem path must never become a browser response or a log label.
type Replica struct {
	Location, Key, Tenant, Version string
	Modified                       time.Time
	Latest                         bool
}

func classify(err error) string {
	switch {
	case err == nil:
		return ""
	case errors.Is(err, os.ErrNotExist):
		return "missing"
	case errors.Is(err, ErrIntegrity):
		return "corrupt"
	default:
		return "unavailable"
	}
}

// Check compares the application's current remote object with the pinned
// archive version and hashes the latter. Legacy data may lack a pinned ID.
func (a *Originals) Check(ctx context.Context, obj Object) (string, string, string) {
	f, err := a.local(obj)
	if f != nil {
		f.Close()
	}
	local := classify(err)
	if !obj.valid() {
		return local, "invalid", ""
	}
	stat, err := a.bucket.client.StatObject(ctx, originals, obj.path(), minio.StatObjectOptions{})
	if err != nil {
		if minio.ToErrorResponse(err).StatusCode == 404 {
			return local, "missing", ""
		}
		return local, "unavailable", ""
	}
	if !pinned(stat.VersionID) {
		return local, "unversioned", ""
	}
	if obj.Version == "" {
		obj.Version = stat.VersionID
	}
	result := classify(a.read(ctx, originals, obj.path(), obj.Version, obj, nil))
	if result == "" && stat.VersionID != obj.Version {
		result = "version_changed"
		if err = a.read(ctx, originals, obj.path(), stat.VersionID, obj, nil); err != nil {
			result = "current_" + classify(err)
		}
	}
	return local, result, obj.Version
}

func (a *Originals) Walk(ctx context.Context, visit func(Replica) error) error {
	dir, err := a.root.Open(".")
	if err != nil {
		return err
	}
	defer dir.Close()
	for {
		entries, err := dir.ReadDir(256)
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
		for _, e := range entries {
			key := strings.TrimSuffix(e.Name(), ".part")
			if !objectName.MatchString(key) || e.IsDir() || e.Type()&os.ModeSymlink != 0 {
				continue
			}
			info, err := e.Info()
			if errors.Is(err, os.ErrNotExist) {
				continue
			}
			if err != nil {
				return err
			}
			if !info.Mode().IsRegular() {
				continue
			}
			where := "local"
			if key != e.Name() {
				where = "scratch"
			}
			if err = visit(Replica{Location: where, Key: key, Modified: info.ModTime(), Latest: true}); err != nil {
				return err
			}
		}
	}
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	const prefix = "contracts/v1/"
	for o := range a.bucket.client.ListObjectsIter(ctx, originals, minio.ListObjectsOptions{Prefix: prefix, WithVersions: true, Recursive: true}) {
		if o.Err != nil {
			return o.Err
		}
		tenant, key, ok := strings.Cut(strings.TrimPrefix(o.Key, prefix), "/")
		tid, err := uuid.Parse(tenant)
		if !ok || len(tenant) != 32 || err != nil || !objectName.MatchString(key) {
			continue
		}
		where := "formal"
		if o.IsDeleteMarker {
			where = "delete_marker"
		}
		if err = visit(Replica{Location: where, Key: key, Tenant: tid.String(), Version: o.VersionID, Modified: o.LastModified, Latest: o.IsLatest}); err != nil {
			return err
		}
	}
	return ctx.Err()
}
