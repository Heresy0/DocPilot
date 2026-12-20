package uploads

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"
)

// Opt in only with a disposable staged session in the local fixture. Discard
// the entire upstream response after commit, before sending even the headers.
func TestLostHTTPResponse(t *testing.T) {
	id := os.Getenv("LAB_STAGED_ID")
	if id == "" {
		t.Skip("requires the isolated synthetic lab")
	}
	if uuid.Validate(id) != nil {
		t.Fatal("invalid session")
	}
	local := "http://127.0.0.1:30842/api/uploads/" + id
	c := &http.Client{Timeout: 45 * time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	fetch := func(method string) (Session, error) {
		target := local
		if method == "POST" {
			target += "/submit"
		}
		req, _ := http.NewRequestWithContext(t.Context(), method, target, nil)
		req.Header.Set("Authorization", os.Getenv("LAB_AUTHORIZATION"))
		res, err := c.Do(req)
		if err != nil {
			return Session{}, err
		}
		defer res.Body.Close()
		var s Session
		if res.StatusCode != 200 && res.StatusCode != 202 {
			return s, io.ErrUnexpectedEOF
		}
		err = json.NewDecoder(res.Body).Decode(&s)
		return s, err
	}
	committed := make(chan Session, 1)
	proxy := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {
		s, err := fetch("POST")
		if err != nil {
			t.Error("upstream did not commit")
		}
		committed <- s
		panic(http.ErrAbortHandler)
	}))
	defer proxy.Close()
	res, err := c.Post(proxy.URL, "application/json", nil)
	if err == nil {
		res.Body.Close()
		t.Fatal("client received response")
	}
	var first Session
	select {
	case first = <-committed:
	case <-time.After(5 * time.Second):
		t.Fatal("missing server observation")
	}
	if first.Receipt == nil || first.State != "accepted" {
		t.Fatal("missing original receipt")
	}
	for _, method := range []string{"GET", "POST", "POST"} {
		s, err := fetch(method)
		if err != nil || s.ID != first.ID || s.State != "accepted" || s.Receipt == nil || s.Receipt.Version != first.Receipt.Version || s.Receipt.TaskID != first.Receipt.TaskID || s.Receipt.Contract != first.Receipt.Contract {
			t.Fatal("replay changed durable result")
		}
	}
}
