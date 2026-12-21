package events

import (
	"strings"
	"testing"

	"github.com/google/uuid"
)

func TestImportSchema(t *testing.T) {
	single := Message{Schema: 1, ID: uuid.NewString(), Session: uuid.NewString(), Generation: 1}
	batch := single
	batch.Batch = uuid.NewString()
	batch.Revision = 4
	for _, m := range []Message{single, batch} {
		for _, dead := range []bool{false, true} {
			e, err := Import(m, m.Kind(), dead)
			if err != nil || strings.HasSuffix(e.RoutingKey, ".dead") != dead {
				t.Fatal("route")
			}
			got, err := Decode(e.Body, e.ID, m.Kind())
			if err != nil || got != m {
				t.Fatal("message")
			}
			if _, err = Decode(e.Body, uuid.NewString(), m.Kind()); err == nil {
				t.Fatal("bad AMQP ID")
			}
			wrong := Single
			if m.Kind() == Single {
				wrong = Batch
			}
			if _, err = Decode(e.Body, e.ID, wrong); err == nil {
				t.Fatal("wrong consumer")
			}
			for _, extra := range []string{`"priority":2`, `"schema_version":1`, `"item_revision":0`, `"access_token":"x"`} {
				bad := "{" + extra + "," + string(e.Body[1:])
				if _, err = Decode([]byte(bad), e.ID, m.Kind()); err == nil {
					t.Fatal("invalid key accepted")
				}
			}
		}
	}
	single.Schema++
	if _, err := Import(single, Single, false); err == nil {
		t.Fatal("unknown contract version")
	}
}
func TestRouting(t *testing.T) {
	id, task := uuid.NewString(), uuid.NewString()
	for _, index := range []string{"", "contract.index"} {
		for _, stage := range []string{"parse", "index", "ready", "awaiting_review"} {
			for _, kind := range []string{"index", "failed"} {
				q := "contract.documents"
				if stage == "index" && index != "" {
					q = index
				}
				if kind == "failed" {
					q += ".dead"
				}
				e, err := DocumentEvent(id, task, kind, stage, index)
				if err != nil || e.ID != id || e.RoutingKey != q || string(e.Body) != `{"task_id": "`+task+`", "kind": "`+kind+`"}` {
					t.Fatal("python protocol", stage, kind, q)
				}
			}
		}
	}
	if _, err := DocumentEvent(id, task, "index", "index", "contract.import.single"); err == nil {
		t.Fatal("arbitrary target")
	}
	for _, values := range [][2]string{{"failed", "custom.queue"}, {"custom.queue", "index"}, {"index", ""}, {"", "parse"}} {
		if _, err := DocumentEvent(id, task, values[0], values[1], ""); err != ErrEnvelope {
			t.Fatal("unknown document stage or kind", values)
		}
	}
}
