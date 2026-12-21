package uploads

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
	"time"
)

// A client loses the complete response after the upstream committed. Inputs
// arrive only via an anonymous pipe in the dedicated synthetic environment.
func TestLostHTTPResponse(t *testing.T) {
	if os.Getenv("DOCPILOT_ISOLATED_DISPATCH") != "1" {
		t.Skip("requires a staged operation on the isolated lab")
	}
	var probe struct {
		ID, Batch, Authorization string
		Body                     json.RawMessage
	}
	if json.NewDecoder(io.LimitReader(os.Stdin, 8192)).Decode(&probe) != nil || !canonical(probe.ID) || probe.Authorization == "" {
		t.Fatal("invalid isolated operation")
	}
	const base = "http://127.0.0.1:31842/api/"
	path := "uploads/" + probe.ID
	if probe.Batch != "" {
		if !canonical(probe.Batch) {
			t.Fatal("invalid batch")
		}
		path = "imports/" + probe.Batch
	}
	c := &http.Client{Timeout: 15 * time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	defer c.CloseIdleConnections()
	send := func() error {
		req, err := http.NewRequestWithContext(t.Context(), "POST", base+path+"/dispatch", bytes.NewReader(probe.Body))
		if err != nil {
			return err
		}
		req.Header.Set("Authorization", probe.Authorization)
		req.Header.Set("Content-Type", "application/json")
		res, err := c.Do(req)
		if err != nil {
			return err
		}
		defer res.Body.Close()
		if res.StatusCode != 202 || res.Header.Get("Location") != "/api/"+path {
			return fmt.Errorf("dispatch status %d or invalid location", res.StatusCode)
		}
		var reply struct {
			Decision
			Items []Decision `json:"items"`
		}
		if json.NewDecoder(res.Body).Decode(&reply) != nil {
			return fmt.Errorf("invalid dispatch response")
		}
		d := reply.Decision
		if probe.Batch != "" {
			if len(reply.Items) != 1 {
				return fmt.Errorf("missing batch row")
			}
			d = reply.Items[0]
		}
		if d.ID != probe.ID || d.StatusURL != "/api/uploads/"+probe.ID || d.Registration != "queued" && d.Registration != "submitting" && d.Registration != "accepted" {
			return fmt.Errorf("mismatched operation")
		}
		return nil
	}
	committed := make(chan error, 1)
	proxy := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {
		committed <- send()
		panic(http.ErrAbortHandler)
	}))
	defer proxy.Close()
	if res, err := c.Post(proxy.URL, "application/json", nil); err == nil {
		res.Body.Close()
		t.Fatal("client received response")
	}
	select {
	case err := <-committed:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(16 * time.Second):
		t.Fatal("missing upstream result")
	}
	for range 2 {
		if err := send(); err != nil {
			t.Fatal(err)
		}
	}
}
