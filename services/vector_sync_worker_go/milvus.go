package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

const (
	milvusEntitiesPath     = "v2/vectordb/entities"
	maxMilvusResponseBytes = 1 << 20
	milvusUpsertBatchSize  = 64
)

var milvusCollectionPattern = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,254}$`)

type milvusClient struct {
	baseURL    *url.URL
	collection string
	token      string
	httpClient *http.Client
}

type milvusEntityRequest struct {
	CollectionName   string         `json:"collectionName"`
	Filter           string         `json:"filter,omitempty"`
	Data             []vectorRecord `json:"data,omitempty"`
	OutputFields     []string       `json:"outputFields,omitempty"`
	ConsistencyLevel string         `json:"consistencyLevel,omitempty"`
	Limit            int            `json:"limit,omitempty"`
}

type orphanRecord struct {
	TenantID        string `json:"tenant_id"`
	KnowledgeBaseID string `json:"knowledge_base_id"`
	DocumentID      string `json:"document_id"`
	Generation      string `json:"generation"`
}

func newMilvusClient(uri, collection, token string, timeout time.Duration) (*milvusClient, error) {
	uri = strings.TrimSpace(uri)
	base, err := url.Parse(uri)
	if err != nil || (base.Scheme != "http" && base.Scheme != "https") ||
		base.Hostname() == "" || base.User != nil || base.ForceQuery ||
		base.RawQuery != "" || strings.ContainsAny(uri, "#\\") {
		return nil, errors.New("invalid Milvus HTTP(S) base URI")
	}
	if port := base.Port(); port != "" {
		number, err := strconv.ParseUint(port, 10, 16)
		if err != nil || number == 0 {
			return nil, errors.New("invalid Milvus HTTP(S) base URI")
		}
	}
	collection = strings.TrimSpace(collection)
	if !milvusCollectionPattern.MatchString(collection) {
		return nil, errors.New("invalid Milvus collection name")
	}
	if timeout <= 0 {
		return nil, errors.New("Milvus timeout must be positive")
	}
	token = strings.TrimSpace(token)
	if strings.ContainsAny(token, "\r\n") {
		return nil, errors.New("invalid Milvus credential")
	}

	connectTimeout := min(3*time.Second, timeout)
	dialer := &net.Dialer{Timeout: connectTimeout, KeepAlive: 30 * time.Second}
	return &milvusClient{
		baseURL:    base,
		collection: collection,
		token:      token,
		httpClient: &http.Client{
			Timeout: timeout,
			Transport: &http.Transport{
				DialContext:         dialer.DialContext,
				TLSHandshakeTimeout: connectTimeout,
				IdleConnTimeout:     30 * time.Second,
			},
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}, nil
}

func (c *milvusClient) delete(ctx context.Context, filter string) error {
	if strings.TrimSpace(filter) == "" {
		return errors.New("Milvus delete filter is empty")
	}
	_, err := c.call(ctx, "delete", milvusEntityRequest{Filter: filter})
	return err
}

func (c *milvusClient) upsert(ctx context.Context, records []vectorRecord) error {
	if len(records) == 0 {
		return nil
	}
	if err := validateVectorRecords(records); err != nil {
		return err
	}
	for offset := 0; offset < len(records); offset += milvusUpsertBatchSize {
		batch := records[offset:min(offset+milvusUpsertBatchSize, len(records))]
		data, err := c.call(ctx, "upsert", milvusEntityRequest{Data: batch})
		if err != nil {
			return err
		}
		var result struct {
			UpsertCount json.RawMessage `json:"upsertCount"`
		}
		if err := json.Unmarshal(data, &result); err != nil || !isMilvusCount(result.UpsertCount, len(batch)) {
			return errors.New("Milvus did not confirm the full vector batch")
		}
	}

	first := records[0]
	filter := fmt.Sprintf(
		`tenant_id == %q and knowledge_base_id == %q and document_id == %q and generation == %q`,
		first.TenantID, first.KnowledgeBaseID, first.DocumentID, first.Generation,
	)
	data, err := c.call(ctx, "query", milvusEntityRequest{
		Filter:           filter,
		OutputFields:     []string{"count(*)"},
		ConsistencyLevel: "Strong",
	})
	if err != nil {
		return err
	}
	var rows []struct {
		Count json.RawMessage `json:"count(*)"`
	}
	if err := json.Unmarshal(data, &rows); err != nil || len(rows) != 1 ||
		!isMilvusCount(rows[0].Count, len(records)) {
		return errors.New("Milvus did not confirm full vector visibility")
	}
	return nil
}

func isMilvusCount(value json.RawMessage, expected int) bool {
	var number json.Number
	if err := json.Unmarshal(value, &number); err != nil {
		return false
	}
	count, err := number.Int64()
	return err == nil && count == int64(expected)
}

func (c *milvusClient) oldRecords(ctx context.Context, cutoff int64, limit int, excludeGenerations []string, scopes vectorScopes) ([]orphanRecord, error) {
	if cutoff <= 0 || limit <= 0 {
		return nil, errors.New("invalid Milvus orphan query cutoff or limit")
	}
	if scopes != nil && len(scopes) == 0 {
		return []orphanRecord{}, nil
	}
	protected := slices.Clone(excludeGenerations)
	for _, generation := range protected {
		if !generationPattern.MatchString(generation) {
			return nil, errors.New("invalid protected vector generation")
		}
	}
	slices.Sort(protected)
	protected = slices.Compact(protected)

	filter := "created_at < " + strconv.FormatInt(cutoff, 10)
	if scopes != nil {
		owned, err := scopes.milvusFilter()
		if err != nil {
			return nil, err
		}
		filter += " and (" + owned + ")"
	}
	if len(protected) > 0 {
		value, err := json.Marshal(protected)
		if err != nil {
			return nil, errors.New("cannot encode protected vector generations")
		}
		filter += " and generation not in " + string(value)
	}
	data, err := c.call(ctx, "query", milvusEntityRequest{
		Filter:           filter,
		Limit:            limit,
		OutputFields:     []string{"tenant_id", "knowledge_base_id", "document_id", "generation"},
		ConsistencyLevel: "Strong",
	})
	if err != nil {
		return nil, err
	}
	var rows []orphanRecord
	if err := json.Unmarshal(data, &rows); err != nil || rows == nil || len(rows) > limit {
		return nil, errors.New("invalid Milvus orphan query response")
	}
	for _, row := range rows {
		if !vectorUUIDPattern.MatchString(row.TenantID) ||
			!vectorUUIDPattern.MatchString(row.KnowledgeBaseID) ||
			!vectorUUIDPattern.MatchString(row.DocumentID) ||
			!generationPattern.MatchString(row.Generation) {
			return nil, errors.New("invalid Milvus orphan candidate")
		}
		if _, matched := slices.BinarySearch(protected, row.Generation); matched {
			return nil, errors.New("Milvus returned an excluded vector generation")
		}
		if !scopes.contains(row.TenantID, row.KnowledgeBaseID) {
			return nil, errors.New("Milvus returned an unowned vector scope")
		}
	}
	return rows, nil
}

func (c *milvusClient) call(ctx context.Context, operation string, values milvusEntityRequest) (json.RawMessage, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	values.CollectionName = c.collection
	body, err := json.Marshal(values)
	if err != nil {
		return nil, fmt.Errorf("cannot encode Milvus %s request", operation)
	}
	endpoint := c.baseURL.JoinPath(milvusEntitiesPath, operation).String()
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("cannot construct Milvus %s request", operation)
	}
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("Accept", "application/json")
	if c.token != "" {
		request.Header.Set("Authorization", "Bearer "+c.token)
	}

	response, err := c.httpClient.Do(request)
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return nil, fmt.Errorf("Milvus %s request failed", operation)
	}
	defer response.Body.Close()

	if response.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("Milvus %s returned HTTP %d", operation, response.StatusCode)
	}
	data, err := io.ReadAll(io.LimitReader(response.Body, maxMilvusResponseBytes+1))
	if err != nil || len(data) > maxMilvusResponseBytes {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return nil, fmt.Errorf("cannot read Milvus %s response", operation)
	}
	var result struct {
		Code *int            `json:"code"`
		Data json.RawMessage `json:"data"`
	}
	if err := json.Unmarshal(data, &result); err != nil || result.Code == nil {
		return nil, fmt.Errorf("invalid Milvus %s response", operation)
	}
	if *result.Code != 0 {
		return nil, fmt.Errorf("Milvus %s rejected with code %d", operation, *result.Code)
	}
	return result.Data, nil
}
