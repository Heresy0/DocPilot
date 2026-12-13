package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
)

type vectorScope struct {
	TenantID        string `json:"tenant_id"`
	KnowledgeBaseID string `json:"knowledge_base_id"`
}

// A nil list is the legacy single-queue worker. An explicit empty list owns no scopes.
type vectorScopes []vectorScope

func (scopes vectorScopes) contains(tenantID, knowledgeBaseID string) bool {
	return scopes == nil || slices.Contains(scopes, vectorScope{TenantID: tenantID, KnowledgeBaseID: knowledgeBaseID})
}

func (scopes vectorScopes) milvusFilter() (string, error) {
	byTenant := make(map[string][]string)
	for _, scope := range scopes {
		if !vectorUUIDPattern.MatchString(scope.TenantID) || !vectorUUIDPattern.MatchString(scope.KnowledgeBaseID) {
			return "", errors.New("invalid vector cleanup scope")
		}
		byTenant[scope.TenantID] = append(byTenant[scope.TenantID], scope.KnowledgeBaseID)
	}
	var filters []string
	for tenant, knowledgeBases := range byTenant {
		slices.Sort(knowledgeBases)
		encoded, err := json.Marshal(knowledgeBases)
		if err != nil {
			return "", errors.New("cannot encode vector cleanup scope")
		}
		filters = append(filters, fmt.Sprintf(`(tenant_id == %q and knowledge_base_id in %s)`, tenant, encoded))
	}
	slices.Sort(filters)
	return strings.Join(filters, " or "), nil
}
