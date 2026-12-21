package contracts

import (
	"context"
	"encoding/json"
)

type Query struct {
	Library string
	Targets []Target
	IDs     []string
}

type Status struct {
	Scope
	Libraries []string
	Errors    []string
	Receipts  map[string]*Receipt
}

// Query checks a single library and loads only the current user's local results.
// The SQL count is independent of the number of files.
func (c *Client) Query(ctx context.Context, q Query) (Status, int) {
	var st Status
	if len(q.Targets) > 100 || len(q.IDs) > 100 {
		return st, 413
	}
	s, code := scopeFor(ctx, c.DB, q.Library, false)
	if code != 0 {
		return st, code
	}
	s.Limit = c.Limit
	st.Scope = s
	if q.Library == "" {
		if len(q.Targets)+len(q.IDs) != 0 {
			return st, 422
		}
		err := c.DB.QueryRow(ctx, "SELECT ARRAY(SELECT uploads.editable_libraries($1,$2)::text)", s.Tenant, s.Actor).Scan(&st.Libraries)
		if err != nil {
			return st, 503
		}
		return st, 0
	}
	if len(q.Targets) > 0 {
		st.Errors, code = c.preflight(ctx, s, q.Library, q.Targets)
		if code != 0 {
			return st, code
		}
	}
	if len(q.IDs) > 0 {
		st.Receipts, code = c.Results(ctx, s, q.Library, q.IDs)
	}
	return st, code
}

func (c *Client) preflight(ctx context.Context, s Scope, library string, targets []Target) ([]string, int) {
	issues := make([]string, len(targets))
	type targetRow struct {
		ID     string
		Number string
	}
	values := make([]targetRow, len(targets))
	for i, t := range targets {
		if t.Library != library || !t.Normalize() {
			issues[i] = "invalid_fields"
			continue
		}
		if t.Create != nil {
			values[i].Number = t.Create.Number
		} else {
			values[i].ID = t.Contract
		}
	}
	input, err := json.Marshal(values)
	if err != nil {
		return nil, 422
	}
	// An append is scoped to the selected library. Contract numbers, however,
	// are unique across the tenant. Only report a conflict, never return a
	// foreign library's identifier, title, or version.
	rows, err := c.DB.Query(ctx, `SELECT ord-1,
 CASE WHEN entry->>'Number' <> '' THEN
   CASE WHEN EXISTS(SELECT 1 FROM public.contracts WHERE tenant_id=$2 AND number=entry->>'Number') THEN 0 END
 ELSE c.latest_version_no END
 FROM jsonb_array_elements($1::jsonb) WITH ORDINALITY AS x(entry,ord)
 LEFT JOIN public.contracts c ON c.tenant_id=$2 AND c.knowledge_base_id=$3
 AND c.id=NULLIF(entry->>'ID','')::uuid`, input, s.Tenant, library)
	if err != nil {
		return nil, 503
	}
	defer rows.Close()
	for rows.Next() {
		var i int
		var latest *int
		if rows.Scan(&i, &latest) != nil || i < 0 || i >= len(targets) {
			return nil, 503
		}
		if issues[i] != "" {
			continue
		}
		t := targets[i]
		switch {
		case t.FromRow != "":
			// A new contract ID does not exist until the group's first registration.
			continue
		case t.Create != nil:
			if latest != nil {
				issues[i] = "number_conflict"
			}
		case latest == nil:
			issues[i] = "invalid_target"
		case *latest != *t.Expected:
			issues[i] = "version_conflict"
		}
	}
	if rows.Err() != nil {
		return nil, 503
	}
	return issues, 0
}

type Receipt struct {
	Contract string `json:"contract_id"`
	Version  string `json:"version_id"`
	TaskID   string `json:"task_id"`
	Number   int    `json:"number"`
	Reused   bool   `json:"reused"`
	Current  bool   `json:"current"`
	State    string `json:"state"`
	Task     string `json:"task"`
}

// Never trust the historical status snapshot on a receipt. Follow immutable IDs
// to the version, document task and current pointer on the primary.
func (c *Client) Results(ctx context.Context, s Scope, library string, ids []string) (map[string]*Receipt, int) {
	rows, err := c.DB.Query(ctx, `SELECT u.id::text,c.id::text,v.id::text,t.id::text,v.number,
 (u.receipt->>'reused')::boolean,coalesce(c.current_version_id=v.id,false),v.state,t.status
 FROM uploads.sessions u
 JOIN public.contract_versions v ON v.id=(u.receipt->>'version_id')::uuid AND v.tenant_id=u.tenant AND v.knowledge_base_id=$3
 JOIN public.contracts c ON c.id=v.contract_id AND c.tenant_id=u.tenant AND c.knowledge_base_id=$3 AND c.id=(u.receipt->>'contract_id')::uuid
 JOIN public.contract_tasks t ON t.version_id=v.id AND t.id=(u.receipt->>'task_id')::uuid
 WHERE u.tenant=$1 AND u.actor=$2 AND u.state='accepted' AND u.id=ANY(ARRAY(SELECT unnest($4::text[])::uuid))`, s.Tenant, s.Actor, library, ids)
	if err != nil {
		return nil, 503
	}
	defer rows.Close()
	out := make(map[string]*Receipt, len(ids))
	for rows.Next() {
		var id string
		v := new(Receipt)
		if rows.Scan(&id, &v.Contract, &v.Version, &v.TaskID, &v.Number, &v.Reused, &v.Current, &v.State, &v.Task) != nil {
			return nil, 503
		}
		out[id] = v
	}
	if rows.Err() != nil {
		return nil, 503
	}
	return out, 0
}
