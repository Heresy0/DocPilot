package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"regexp"
)

var (
	vectorUUIDPattern = regexp.MustCompile(`^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$`)
	generationPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)
)

type deleteJob struct {
	TenantID        string
	KnowledgeBaseID string
	DocumentID      string
	Payload         json.RawMessage
}

func (job deleteJob) filter() (string, error) {
	decoder := json.NewDecoder(bytes.NewReader(job.Payload))
	if !json.Valid(job.Payload) {
		return "", fmt.Errorf("invalid vector delete payload")
	}
	start, err := decoder.Token()
	if err != nil || start != json.Delim('{') {
		return "", fmt.Errorf("invalid vector delete payload")
	}
	key, err := decoder.Token()
	if err != nil || key != "generation" {
		return "", fmt.Errorf("expected generation field")
	}

	var generation *string
	if err := decoder.Decode(&generation); err != nil || decoder.More() {
		return "", fmt.Errorf("invalid generation payload")
	}
	return job.filterForGeneration(generation)
}

func (job deleteJob) filterForGeneration(generation *string) (string, error) {
	if !vectorUUIDPattern.MatchString(job.TenantID) ||
		!vectorUUIDPattern.MatchString(job.KnowledgeBaseID) ||
		!vectorUUIDPattern.MatchString(job.DocumentID) {
		return "", fmt.Errorf("invalid vector delete scope")
	}
	expr := fmt.Sprintf(
		`tenant_id == %q and knowledge_base_id in [%q] and document_id == %q`,
		job.TenantID, job.KnowledgeBaseID, job.DocumentID,
	)
	if generation == nil {
		return expr, nil
	}
	if !generationPattern.MatchString(*generation) {
		return "", fmt.Errorf("invalid vector generation")
	}
	return expr + fmt.Sprintf(` and generation == %q`, *generation), nil
}
