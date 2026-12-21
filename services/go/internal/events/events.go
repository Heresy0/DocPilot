// Package events owns durable event contracts. No message grants access to a document.
package events

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

const (
	Single   = "single"
	Batch    = "batch"
	Document = "document"
)

var ErrEnvelope = errors.New("invalid event envelope")
var ErrPending = errors.New("publication not claimed")

type Message struct {
	Schema     int    `json:"schema_version"`
	ID         string `json:"event_id"`
	Session    string `json:"session_id"`
	Generation int64  `json:"dispatch_generation"`
	Batch      string `json:"batch_id,omitempty"`
	Revision   int    `json:"item_revision,omitempty"`
}

func validID(v string) bool {
	id, err := uuid.Parse(v)
	return err == nil && id != uuid.Nil && id.String() == v
}
func (m Message) Kind() string {
	if m.Batch != "" {
		return Batch
	}
	return Single
}
func (m Message) Valid(kind string) bool {
	return m.Schema == 1 && validID(m.ID) && validID(m.Session) && m.Generation > 0 &&
		(kind == Single && m.Batch == "" && m.Revision == 0 || kind == Batch && validID(m.Batch) && m.Revision > 0)
}
func Decode(body []byte, id, kind string) (Message, error) {
	var m Message
	if len(body) > 1024 {
		return m, ErrEnvelope
	}
	d := json.NewDecoder(bytes.NewReader(body))
	d.DisallowUnknownFields()
	if d.Decode(&m) != nil || d.Decode(new(any)) != io.EOF || !m.Valid(kind) || id != m.ID {
		return Message{}, ErrEnvelope
	}
	// Reject duplicate names and explicit empty batch fields on single messages.
	d = json.NewDecoder(bytes.NewReader(body))
	_, _ = d.Token()
	keys := map[string]bool{}
	for d.More() {
		k, e := d.Token()
		name, _ := k.(string)
		if e != nil || keys[name] || d.Decode(new(any)) != nil {
			return Message{}, ErrEnvelope
		}
		keys[name] = true
	}
	if !(keys["schema_version"] && keys["event_id"] && keys["session_id"] && keys["dispatch_generation"]) ||
		kind == Single && len(keys) != 4 || kind == Batch && (len(keys) != 6 || !keys["batch_id"] || !keys["item_revision"]) {
		return Message{}, ErrEnvelope
	}
	return m, nil
}

type Envelope struct {
	ID, RoutingKey string
	Body           []byte
}

func Import(m Message, kind string, dead bool) (Envelope, error) {
	if !m.Valid(kind) {
		return Envelope{}, ErrEnvelope
	}
	q := "contract.import." + kind
	if dead {
		q += ".dead"
	}
	data, err := json.Marshal(m)
	return Envelope{m.ID, q, data}, err
}

func DocumentEvent(id, task, kind, stage, indexQueue string) (Envelope, error) {
	if !validID(id) || !validID(task) || (kind != "index" && kind != "failed") || (stage != "parse" && stage != "index" && stage != "ready" && stage != "awaiting_review") || !IndexQueue(indexQueue) {
		return Envelope{}, ErrEnvelope
	}
	queue := "contract.documents"
	if indexQueue != "" && stage == "index" {
		queue = indexQueue
	}
	if kind == "failed" {
		queue += ".dead"
	}
	// Preserve the Python consumer's JSON object and the original message ID.
	data := []byte(`{"task_id": "` + task + `", "kind": "` + kind + `"}`)
	return Envelope{id, queue, data}, nil
}

func Enqueue(ctx context.Context, tx pgx.Tx, tenant string, m Message, due time.Time, dead bool) error {
	if !m.Valid(m.Kind()) || !validID(tenant) {
		return ErrEnvelope
	}
	_, err := tx.Exec(ctx, `INSERT INTO uploads.outbox(event_id,session_id,kind,tenant,generation,batch,item_revision,available_at,dead)
 VALUES($1,$2,$3,$4,$5,NULLIF($6,'')::uuid,NULLIF($7,0),$8,$9)`, m.ID, m.Session, m.Kind(), tenant, m.Generation, m.Batch, m.Revision, due, dead)
	return err
}

// Look up a delivered event independently of its claimed actor or queue. An
// event can arrive before Relay saves published_at.
func Lookup(ctx context.Context, tx pgx.Tx, id string) (Message, bool, error) {
	var m Message
	var dead, released bool
	var k string
	err := tx.QueryRow(ctx, `SELECT o.schema_version,o.event_id::text,o.session_id::text,o.generation,coalesce(o.batch::text,''),coalesce(o.item_revision,0),o.dead,o.kind,
 o.published_at IS NOT NULL OR coalesce(o.lease_until>clock_timestamp(),false)
 FROM uploads.outbox o JOIN uploads.dispatches d ON d.session_id=o.session_id AND d.tenant=o.tenant AND d.kind=o.kind
 WHERE o.event_id=$1 AND o.isolated_at IS NULL`, id).Scan(&m.Schema, &m.ID, &m.Session, &m.Generation, &m.Batch, &m.Revision, &dead, &k, &released)
	if errors.Is(err, pgx.ErrNoRows) || err == nil && !m.Valid(k) {
		return m, false, ErrEnvelope
	}
	if err == nil && !released {
		// Relay still owns this pending event. It will be published when
		// due, even if a copy arrived before a claim or after a lost confirm.
		return m, dead, ErrPending
	}
	return m, dead, err
}
func IndexQueue(name string) bool {
	return strings.TrimSpace(name) == name && (name == "" || name == "contract.index")
}
