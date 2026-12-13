package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"reflect"
	"strings"
	"testing"
	"time"
)

const testMilvusFilter = `tenant_id == "00000000-0000-0000-0000-000000000001" and knowledge_base_id in ["00000000-0000-0000-0000-000000000002"] and document_id == "00000000-0000-0000-0000-000000000003"`

type milvusRoundTripper func(*http.Request) (*http.Response, error)

func (f milvusRoundTripper) RoundTrip(request *http.Request) (*http.Response, error) {
	return f(request)
}

func TestMilvusDeleteRESTRequest(t *testing.T) {
	for _, test := range []struct {
		name, uri, path, token string
	}{
		{name: "docker endpoint", uri: "http://milvus:19530", path: "/v2/vectordb/entities/delete", token: "fixture:milvus-key"},
		{name: "gateway prefix", uri: "https://milvus.example.invalid/managed/", path: "/managed/v2/vectordb/entities/delete"},
	} {
		t.Run(test.name, func(t *testing.T) {
			client, err := newMilvusClient(test.uri, "vector_cleanup_test", test.token, time.Second)
			if err != nil {
				t.Fatal(err)
			}
			if client.httpClient.Timeout != time.Second {
				t.Fatalf("client timeout = %s", client.httpClient.Timeout)
			}

			calls := 0
			client.httpClient.Transport = milvusRoundTripper(func(request *http.Request) (*http.Response, error) {
				calls++
				if request.Method != http.MethodPost || request.URL.Path != test.path || request.URL.RawQuery != "" {
					t.Fatalf("unexpected delete request: %s %s", request.Method, request.URL.Path)
				}
				auth := ""
				if test.token != "" {
					auth = "Bearer " + test.token
				}
				if request.Header.Get("Content-Type") != "application/json" ||
					request.Header.Get("Authorization") != auth {
					t.Fatalf("unexpected delete request headers")
				}
				var body map[string]string
				defer request.Body.Close()
				if err := json.NewDecoder(request.Body).Decode(&body); err != nil {
					t.Fatal(err)
				}
				if len(body) != 2 || body["collectionName"] != "vector_cleanup_test" || body["filter"] != testMilvusFilter {
					t.Fatalf("unexpected delete body: %+v", body)
				}
				return milvusResponse(http.StatusOK, `{"code":0,"data":{}}`), nil
			})
			if err := client.delete(context.Background(), testMilvusFilter); err != nil {
				t.Fatal(err)
			}
			if calls != 1 {
				t.Fatalf("delete requests = %d, want 1", calls)
			}
		})
	}
}

func TestMilvusDeleteRejectsUnsafeConfiguration(t *testing.T) {
	for _, test := range []struct {
		name, uri, collection string
		timeout               time.Duration
	}{
		{"wrong scheme", "ftp://milvus:19530", "vectors", time.Second},
		{"missing host", "https:///milvus", "vectors", time.Second},
		{"URL credential", "http://user:private-password@milvus:19530", "vectors", time.Second},
		{"URL query", "http://milvus:19530?token=private-password", "vectors", time.Second},
		{"URL fragment", "http://milvus:19530#private-password", "vectors", time.Second},
		{"invalid port", "http://milvus:90000", "vectors", time.Second},
		{"invalid collection", "http://milvus:19530", "private-password", time.Second},
		{"missing timeout", "http://milvus:19530", "vectors", 0},
	} {
		t.Run(test.name, func(t *testing.T) {
			_, err := newMilvusClient(test.uri, test.collection, "", test.timeout)
			if err == nil || strings.Contains(err.Error(), "private-password") {
				t.Fatalf("expected a redacted configuration error, got %v", err)
			}
		})
	}
}

func TestMilvusDeleteRejectsEmptyFilterBeforeHTTP(t *testing.T) {
	client, err := newMilvusClient("http://milvus:19530", "vectors", "", time.Second)
	if err != nil {
		t.Fatal(err)
	}
	client.httpClient.Transport = milvusRoundTripper(func(*http.Request) (*http.Response, error) {
		t.Fatal("empty filter reached Milvus")
		return nil, nil
	})
	if err := client.delete(context.Background(), " \t\n"); err == nil {
		t.Fatal("empty filter was accepted")
	}
}

func TestMilvusDeleteRejectsInvalidResponsesAndRedirects(t *testing.T) {
	const hidden = "private-response-or-token"
	for _, test := range []struct {
		name, body string
		status     int
		transport  error
		want       string
	}{
		{name: "HTTP failure", body: hidden, status: http.StatusInternalServerError, want: "HTTP 500"},
		{name: "redirect", status: http.StatusTemporaryRedirect, want: "HTTP 307"},
		{name: "Milvus failure", body: `{"code":1800,"message":"` + hidden + `"}`, status: http.StatusOK, want: "code 1800"},
		{name: "missing code", body: `{"data":{}}`, status: http.StatusOK, want: "invalid Milvus delete response"},
		{name: "null code", body: `{"code":null}`, status: http.StatusOK, want: "invalid Milvus delete response"},
		{name: "malformed response", body: `{"code":0}{}`, status: http.StatusOK, want: "invalid Milvus delete response"},
		{name: "oversize response", body: strings.Repeat("x", maxMilvusResponseBytes+1), status: http.StatusOK, want: "cannot read Milvus delete response"},
		{name: "transport failure", transport: errors.New(hidden), want: "Milvus delete request failed"},
	} {
		t.Run(test.name, func(t *testing.T) {
			client, err := newMilvusClient("http://milvus:19530", "vectors", hidden, time.Second)
			if err != nil {
				t.Fatal(err)
			}
			calls := 0
			client.httpClient.Transport = milvusRoundTripper(func(request *http.Request) (*http.Response, error) {
				calls++
				if calls != 1 {
					t.Fatal("Milvus delete was retried or redirected")
				}
				request.Body.Close()
				if test.transport != nil {
					return nil, test.transport
				}
				response := milvusResponse(test.status, test.body)
				if test.status == http.StatusTemporaryRedirect {
					response.Header.Set("Location", "http://other.invalid/v2/vectordb/entities/delete")
				}
				return response, nil
			})
			err = client.delete(context.Background(), testMilvusFilter)
			if err == nil || !strings.Contains(err.Error(), test.want) || strings.Contains(err.Error(), hidden) {
				t.Fatalf("want redacted error containing %q, got %v", test.want, err)
			}
			if calls != 1 {
				t.Fatalf("delete requests = %d, want 1", calls)
			}
		})
	}
}

func TestMilvusUpsertBatchesAndChecksStrongVisibility(t *testing.T) {
	records := milvusVectorFixtures(65)
	calls := 0
	client := milvusWithMock(t, func(request *http.Request, body map[string]json.RawMessage) *http.Response {
		calls++
		switch calls {
		case 1, 2:
			if request.URL.Path != "/v2/vectordb/entities/upsert" || len(body) != 2 {
				t.Fatalf("unexpected upsert path or body: %s", request.URL.Path)
			}
			expected := records[:64]
			if calls == 2 {
				expected = records[64:]
			}
			var actual []vectorRecord
			if err := json.Unmarshal(body["data"], &actual); err != nil || !reflect.DeepEqual(actual, expected) {
				t.Fatalf("upsert batch %d did not match %d input records: %v", calls, len(expected), err)
			}
			return milvusResponse(http.StatusOK, fmt.Sprintf(`{"code":0,"data":{"upsertCount":%d}}`, len(expected)))
		case 3:
			const filter = `tenant_id == "00000000-0000-0000-0000-000000000001" and knowledge_base_id == "00000000-0000-0000-0000-000000000002" and document_id == "00000000-0000-0000-0000-000000000003" and generation == "00000000000000000000000000000001"`
			assertMilvusQuery(t, request, body, filter, []string{"count(*)"}, 0)
			return milvusResponse(http.StatusOK, `{"code":0,"data":[{"count(*)":"65"}]}`)
		default:
			t.Fatal("unexpected additional Milvus request")
			return nil
		}
	})
	if err := client.upsert(context.Background(), records); err != nil {
		t.Fatal(err)
	}
	if calls != 3 {
		t.Fatalf("Milvus calls = %d, want two upserts and one query", calls)
	}
}

func TestMilvusUpsertStopsOnIncompleteWritesAndVisibility(t *testing.T) {
	for _, test := range []struct {
		name          string
		responses     []string
		wantErrorPart string
	}{
		{"incomplete batch", []string{`{"code":0,"data":{"upsertCount":63}}`}, "full vector batch"},
		{"missing upsert count", []string{`{"code":0,"data":{}}`}, "full vector batch"},
		{
			"not fully visible",
			[]string{`{"code":0,"data":{"upsertCount":64}}`, `{"code":0,"data":{"upsertCount":1}}`, `{"code":0,"data":[{"count(*)":64}]}`},
			"full vector visibility",
		},
		{
			"missing visibility count",
			[]string{`{"code":0,"data":{"upsertCount":64}}`, `{"code":0,"data":{"upsertCount":1}}`, `{"code":0,"data":[]}`},
			"full vector visibility",
		},
	} {
		t.Run(test.name, func(t *testing.T) {
			calls := 0
			client := milvusWithMock(t, func(_ *http.Request, _ map[string]json.RawMessage) *http.Response {
				if calls >= len(test.responses) {
					t.Fatal("Milvus continued after an incomplete response")
				}
				body := test.responses[calls]
				calls++
				return milvusResponse(http.StatusOK, body)
			})
			err := client.upsert(context.Background(), milvusVectorFixtures(65))
			if err == nil || !strings.Contains(err.Error(), test.wantErrorPart) || calls != len(test.responses) {
				t.Fatalf("upsert calls = %d, error = %v", calls, err)
			}
		})
	}
}

func TestMilvusUpsertCancellationPreventsNextBatch(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	calls := 0
	client := milvusWithMock(t, func(_ *http.Request, _ map[string]json.RawMessage) *http.Response {
		calls++
		if calls != 1 {
			t.Fatal("Milvus request after service cancellation")
		}
		cancel()
		return milvusResponse(http.StatusOK, `{"code":0,"data":{"upsertCount":64}}`)
	})
	if err := client.upsert(ctx, milvusVectorFixtures(65)); !errors.Is(err, context.Canceled) {
		t.Fatalf("upsert error = %v, want context canceled", err)
	}
}

const milvusOrphanFixture = `{"tenant_id":"00000000-0000-0000-0000-000000000001","knowledge_base_id":"00000000-0000-0000-0000-000000000002","document_id":"00000000-0000-0000-0000-000000000003","generation":"00000000000000000000000000000001"}`

func TestMilvusOrphanQueryExcludesProtectedGenerations(t *testing.T) {
	const filter = `created_at < 1999 and generation not in ["00000000000000000000000000000002","00000000000000000000000000000003"]`
	protected := []string{"00000000000000000000000000000003", "00000000000000000000000000000002", "00000000000000000000000000000003"}
	wantProtected := append([]string{}, protected...)
	calls := 0
	client := milvusWithMock(t, func(request *http.Request, body map[string]json.RawMessage) *http.Response {
		calls++
		assertMilvusQuery(t, request, body, filter, []string{"tenant_id", "knowledge_base_id", "document_id", "generation"}, 12)
		if calls == 1 {
			return milvusResponse(http.StatusOK, `{"code":0,"data":[`+milvusOrphanFixture+`]}`)
		}
		return milvusResponse(http.StatusOK, `{"code":0,"data":[]}`)
	})
	rows, err := client.oldRecords(context.Background(), 1999, 12, protected, nil)
	if err != nil || len(rows) != 1 || rows[0].DocumentID != "00000000-0000-0000-0000-000000000003" {
		t.Fatalf("orphan candidates = %+v, error = %v", rows, err)
	}
	empty, err := client.oldRecords(context.Background(), 1999, 12, protected, nil)
	if err != nil || empty == nil || len(empty) != 0 || !reflect.DeepEqual(protected, wantProtected) {
		t.Fatalf("empty query = %v, error = %v, protected input = %v", empty, err, protected)
	}
}

func TestMilvusOrphanQueryKeepsTenantAndKnowledgeBasePaired(t *testing.T) {
	const tenantOne = "00000000-0000-0000-0000-000000000001"
	const baseTwo = "00000000-0000-0000-0000-000000000002"
	const tenantTwo = "00000000-0000-0000-0000-000000000088"
	const baseOne = "00000000-0000-0000-0000-000000000099"
	scopes := vectorScopes{
		{TenantID: tenantTwo, KnowledgeBaseID: baseTwo},
		{TenantID: tenantOne, KnowledgeBaseID: baseOne},
	}
	const filter = `created_at < 1999 and ((tenant_id == "` + tenantOne + `" and knowledge_base_id in ["` + baseOne + `"]) or (tenant_id == "` + tenantTwo + `" and knowledge_base_id in ["` + baseTwo + `"]))`
	client := milvusWithMock(t, func(request *http.Request, body map[string]json.RawMessage) *http.Response {
		assertMilvusQuery(t, request, body, filter, []string{"tenant_id", "knowledge_base_id", "document_id", "generation"}, 12)
		// The fixture pairs the first tenant with the second tenant's knowledge base.
		return milvusResponse(http.StatusOK, `{"code":0,"data":[`+milvusOrphanFixture+`]}`)
	})
	rows, err := client.oldRecords(context.Background(), 1999, 12, nil, scopes)
	if rows != nil || err == nil || err.Error() != "Milvus returned an unowned vector scope" {
		t.Fatalf("unowned orphan lookup = (%v, %v)", rows, err)
	}
}

func TestMilvusOrphanQueryFailsClosed(t *testing.T) {
	protectedGeneration := "00000000000000000000000000000002"
	for _, test := range []struct {
		name, response string
	}{
		{"missing data", `{"code":0}`},
		{"null data", `{"code":0,"data":null}`},
		{"invalid row", `{"code":0,"data":[{"generation":"bad"}]}`},
		{"too many rows", `{"code":0,"data":[` + milvusOrphanFixture + "," + milvusOrphanFixture + `]}`},
		{"protected row", `{"code":0,"data":[` + strings.Replace(milvusOrphanFixture, "00000000000000000000000000000001", protectedGeneration, 1) + `]}`},
		{"Milvus failure", `{"code":1800,"message":"hidden response"}`},
	} {
		t.Run(test.name, func(t *testing.T) {
			client := milvusWithMock(t, func(_ *http.Request, _ map[string]json.RawMessage) *http.Response {
				return milvusResponse(http.StatusOK, test.response)
			})
			rows, err := client.oldRecords(context.Background(), 1999, 1, []string{protectedGeneration}, nil)
			if err == nil || rows != nil || strings.Contains(err.Error(), "hidden response") {
				t.Fatalf("expected no orphan results and a sanitized error, got %v, %v", rows, err)
			}
		})
	}

	client := milvusWithMock(t, func(_ *http.Request, _ map[string]json.RawMessage) *http.Response {
		t.Fatal("invalid exclusion reached Milvus")
		return nil
	})
	if rows, err := client.oldRecords(context.Background(), 1999, 1, []string{"bad"}, nil); err == nil || rows != nil {
		t.Fatalf("invalid exclusion gave %v, %v", rows, err)
	}
}

func milvusWithMock(t *testing.T, handler func(*http.Request, map[string]json.RawMessage) *http.Response) *milvusClient {
	t.Helper()
	client, err := newMilvusClient("http://milvus:19530", "test_vectors", "", time.Second)
	if err != nil {
		t.Fatal(err)
	}
	client.httpClient.Transport = milvusRoundTripper(func(request *http.Request) (*http.Response, error) {
		defer request.Body.Close()
		var body map[string]json.RawMessage
		if request.Method != http.MethodPost || json.NewDecoder(request.Body).Decode(&body) != nil ||
			string(body["collectionName"]) != `"test_vectors"` {
			t.Fatal("invalid Milvus request")
		}
		return handler(request, body), nil
	})
	return client
}

func assertMilvusQuery(t *testing.T, request *http.Request, body map[string]json.RawMessage, filter string, fields []string, limit int) {
	t.Helper()
	var actualFilter string
	var actualFields []string
	if request.URL.Path != "/v2/vectordb/entities/query" ||
		string(body["consistencyLevel"]) != `"Strong"` ||
		json.Unmarshal(body["filter"], &actualFilter) != nil || actualFilter != filter ||
		json.Unmarshal(body["outputFields"], &actualFields) != nil || !reflect.DeepEqual(actualFields, fields) {
		t.Fatalf("unexpected Milvus query: %s %s", request.URL.Path, actualFilter)
	}
	if limit == 0 && len(body["limit"]) != 0 || limit > 0 && string(body["limit"]) != fmt.Sprint(limit) {
		t.Fatalf("unexpected Milvus query limit: %s", body["limit"])
	}
}

func milvusVectorFixtures(count int) []vectorRecord {
	records := make([]vectorRecord, count)
	embedding := make([]float64, 1024)
	embedding[0] = 1
	generation := "00000000000000000000000000000001"
	for i := range records {
		chunkID := fmt.Sprintf("%064x", i+1)
		records[i] = vectorRecord{
			ID:              vectorRecordID(chunkID, generation),
			ChunkID:         chunkID,
			TenantID:        "00000000-0000-0000-0000-000000000001",
			KnowledgeBaseID: "00000000-0000-0000-0000-000000000002",
			DocumentID:      "00000000-0000-0000-0000-000000000003",
			Generation:      generation,
			Embedding:       embedding,
			CreatedAt:       1700000000,
		}
	}
	return records
}

func milvusResponse(status int, body string) *http.Response {
	return &http.Response{
		StatusCode: status,
		Header:     make(http.Header),
		Body:       io.NopCloser(strings.NewReader(body)),
	}
}
