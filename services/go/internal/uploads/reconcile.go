package uploads

import (
	"context"
	"crypto/sha256"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/storage"
)

type Difference struct {
	Kind       string `json:"kind"`
	Session    string `json:"session,omitempty"`
	Version    string `json:"version,omitempty"`
	Generation int64  `json:"generation,omitempty"`
	Reference  string `json:"reference,omitempty"`
}

type Inventory struct {
	Versions    int          `json:"versions"`
	Verified    int          `json:"verified"`
	Local       int          `json:"local"`
	Formal      int          `json:"formal"`
	Differences []Difference `json:"differences"`
}

type reference struct {
	ID      string
	Object  storage.Object
	HasTask bool
}

type candidate struct {
	ID, Tenant, Version, State, Key string
	Generation                      int64
	Changed                         time.Time
}

func (r Repo) Reconcile(ctx context.Context, a *storage.Originals) (Inventory, error) {
	var result Inventory
	result.Differences = []Difference{}
	rows, err := r.DB.Query(ctx, `SELECT v.id::text,v.tenant_id::text,v.object_key,v.file_format,v.size_bytes,v.sha256,
 COALESCE((SELECT u.formal_version FROM uploads.sessions u WHERE u.candidate=v.object_key
 AND u.tenant=v.tenant_id AND u.state='accepted' AND u.receipt->>'version_id'=v.id::text LIMIT 1),''),
 EXISTS(SELECT 1 FROM public.contract_tasks t WHERE t.version_id=v.id)
 FROM public.contract_versions v ORDER BY v.id`)
	if err != nil {
		return result, err
	}
	refs, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (reference, error) {
		var ref reference
		o := &ref.Object
		err := row.Scan(&ref.ID, &o.Tenant, &o.Key, &o.Format, &o.Size, &o.SHA, &o.Version, &ref.HasTask)
		return ref, err
	})
	if err != nil {
		return result, err
	}
	known := make(map[string]reference, len(refs))
	result.Versions = len(refs)
	for _, ref := range refs {
		if ctx.Err() != nil {
			return result, ctx.Err()
		}
		local, formal, version := a.Check(ctx, ref.Object)
		ref.Object.Version = version
		known[ref.Object.Key] = ref
		if local != "" {
			result.add(Difference{Kind: "local_" + local, Version: ref.ID})
		}
		if formal != "" {
			result.add(Difference{Kind: "formal_" + formal, Version: ref.ID})
		}
		if !ref.HasTask {
			result.add(Difference{Kind: "missing_task", Version: ref.ID})
		}
		if local == "" && formal == "" && ref.HasTask {
			result.Verified++
		}
	}
	// Session anomalies are reported even where a crash preceded candidate creation.
	rows, err = r.DB.Query(ctx, `SELECT u.id::text,u.state FROM uploads.sessions u
 WHERE (u.state IN ('unknown','submitting','receiving') AND u.changed<now()-interval '10 minutes')
 OR u.state='quarantined' OR (u.state='accepted' AND NOT EXISTS(
 SELECT 1 FROM public.contract_versions v JOIN public.contract_tasks t ON t.version_id=v.id
 WHERE v.tenant_id=u.tenant AND v.id::text=u.receipt->>'version_id' AND t.id::text=u.receipt->>'task_id'
 AND v.sha256=u.sha AND v.size_bytes=u.bytes))`)
	if err != nil {
		return result, err
	}
	for rows.Next() {
		var id, state string
		if err = rows.Scan(&id, &state); err != nil {
			rows.Close()
			return result, err
		}
		result.add(Difference{Kind: "check_" + state, Session: id})
	}
	if rows.Err() != nil {
		return result, rows.Err()
	}
	rows, err = r.DB.Query(ctx, `SELECT s.id::text,s.tenant::text,coalesce(c.formal_version,''),s.state,
 c.object_key,c.attempt,greatest(s.changed,c.created) FROM uploads.candidates c JOIN uploads.sessions s ON c.session_id=s.id`)
	if err != nil {
		return result, err
	}
	candidates := map[string]candidate{}
	for rows.Next() {
		var c candidate
		if err = rows.Scan(&c.ID, &c.Tenant, &c.Version, &c.State, &c.Key, &c.Generation, &c.Changed); err != nil {
			rows.Close()
			return result, err
		}
		candidates[c.Key] = c
	}
	if rows.Err() != nil {
		return result, rows.Err()
	}
	cutoff := time.Now().Add(-24 * time.Hour)
	err = a.Walk(ctx, func(obj storage.Replica) error {
		where := obj.Location
		if where == "local" {
			result.Local++
		}
		if where == "formal" {
			result.Formal++
		}
		ref, referenced := known[obj.Key]
		if referenced && where == "local" {
			return nil
		}
		if referenced && where == "formal" && obj.Tenant == ref.Object.Tenant && ref.Object.Version == obj.Version {
			return nil
		}
		// Only candidate-linked replicas can be classified as orphans. Historical
		// originals and unrelated maintenance writes remain unclassified.
		c, linked := candidates[obj.Key]
		d := Difference{Reference: fmt.Sprintf("%x", sha256.Sum256([]byte(obj.Tenant+"/"+obj.Key+"@"+obj.Version)))}
		switch {
		case where == "scratch":
			if !obj.Modified.Before(cutoff) {
				return nil
			}
			d.Kind = "old_scratch"
		case referenced:
			d.Kind = "other_" + where + "_version"
			d.Version = ref.ID
		case !linked || obj.Tenant != "" && obj.Tenant != c.Tenant:
			d.Kind = "unattributed_" + where
		default:
			d.Session = c.ID
			d.Generation = c.Generation
			d.Kind = "deferred_" + where
			terminal := c.State == "rejected" || c.State == "expired" || c.State == "accepted" || c.State == "cancelled"
			if terminal && obj.Modified.Before(cutoff) && c.Changed.Before(cutoff) &&
				(where == "local" || where == "formal" && obj.Version == c.Version) {
				var safe bool
				err := r.DB.QueryRow(ctx, `SELECT NOT EXISTS(SELECT 1 FROM public.contract_versions WHERE object_key=$1)
     AND NOT EXISTS(SELECT 1 FROM uploads.sessions WHERE candidate=$1 AND
     (state NOT IN ('rejected','expired','accepted','cancelled') OR state='accepted' AND formal_version IS NOT NULL))`, obj.Key).Scan(&safe)
				if err != nil {
					return err
				}
				if safe {
					d.Kind = "unreferenced_" + where
				}
			}
		}
		result.add(d)
		return nil
	})
	return result, err
}

func (i *Inventory) add(d Difference) { i.Differences = append(i.Differences, d) }
