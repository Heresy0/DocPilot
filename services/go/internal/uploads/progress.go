package uploads

import (
	"encoding/json"

	"docpilot/upload/internal/contracts"
)

// Progress keeps the blob transfer, database transaction and asynchronous
// document pipeline distinct. Only the last one can make a version searchable.
type Progress struct {
	Transfer     string `json:"transfer"`
	Registration string `json:"registration"`
	Document     string `json:"document"`
}

func Status(state string, receipt *contracts.Receipt) Progress {
	p := Progress{Transfer: "staged", Registration: "pending", Document: "none"}
	switch state {
	case "waiting", "receiving", "expired", "parts", "merging", "cancelled":
		p.Transfer = state
	case "submitting", "unknown", "quarantined", "rejected", "queued", "blocked", "retry", "paused", "stopped", "dead":
		p.Registration = state
	case "accepted":
		p.Registration = "unknown"
	}
	if receipt == nil {
		return p
	}
	p.Registration = "accepted"
	p.Document = "processing"
	switch {
	case receipt.State == "ready" && receipt.Task == "succeeded":
		p.Document = "ready"
	case receipt.State == "awaiting_review":
		p.Document = "awaiting_review"
	case receipt.Task == "failed":
		p.Document = "failed"
	}
	return p
}

// Failed header or digest verification never reached the staged state.
func (p Progress) WithTransferFailure(failed bool) Progress {
	if failed {
		p.Transfer = "failed"
		p.Registration = "pending"
	}
	return p
}

func (s Session) MarshalJSON() ([]byte, error) {
	type fields Session
	return json.Marshal(struct {
		fields
		StatusURL string `json:"status_url"`
		Progress
	}{fields(s), "/api/uploads/" + s.ID, Status(s.State, s.Receipt).WithTransferFailure(s.State == "rejected" && s.version == "")})
}
