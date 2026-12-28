package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

func TestV2ClientViews(t *testing.T) {
	events := make(chan msg, 8)
	c := trial{ctx: t.Context(), events: events, view: 9}
	id := "term_1"
	card := msg{"id": id, "agent": "claude", "key": "original", "prompt": msg{"id": "old"}}
	events <- msg{"type": "inbox", "sessions": []any{card}}
	events <- msg{"type": "live", "id": id, "lines": []any{"running"}}
	events <- msg{"type": "live", "id": id, "lines": []any{}}
	events <- msg{"type": "inbox", "sessions": []any{}, "stale": true}
	events <- msg{"type": "inbox", "sessions": []any{msg{"id": id, "agent": "claude", "key": "new"}}}
	events <- msg{"type": "term.echo", "view": float64(8), "dropped": false}
	events <- msg{"type": "term.echo", "view": float64(9), "dropped": true}
	close(events)
	c.read(t.Context())
	c.read(t.Context())
	if len(c.live) != 1 || c.live[0] != "running" {
		t.Fatal("lost live line")
	}
	c.read(t.Context())
	if len(c.live) != 0 {
		t.Fatal("empty live strip did not clear text")
	}
	c.read(t.Context())
	kept := find(c.inbox["sessions"], "id", id)
	if !c.stale || kept == nil || kept["prompt"] != nil {
		t.Fatal("stale inbox lost the session or retained a prompt")
	}
	c.read(t.Context())
	if c.stale || find(c.inbox["sessions"], "id", id)["key"] != "new" {
		t.Fatal("did not replace stale inbox")
	}
	if c.read(t.Context())["dropped"] != true {
		t.Fatal("accepted old terminal view")
	}
}

func TestV2ClientPending(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
	defer cancel()
	const n = "busy_pending_nonce"
	// Inject backpressure before and after reservation. Once the worker
	// has accepted an answer, only outcome queries may follow.
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, err := websocket.Accept(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer ws.CloseNow()
		send := func(m msg) {
			b, _ := json.Marshal(m)
			if err := ws.Write(ctx, websocket.MessageText, b); err != nil {
				t.Error(err)
			}
		}
		send(msg{"type": "welcome", "epoch": "worker"})
		send(msg{"type": "inbox", "sessions": []any{}})
		for i, kind := range []string{"hello", "answer", "answer", "outcome", "outcome"} {
			_, b, err := ws.Read(ctx)
			var m msg
			if err != nil || json.Unmarshal(b, &m) != nil || m["type"] != kind {
				t.Errorf("request %d expected %s, got %v (%v)", i, kind, m, err)
				return
			}
			if kind == "answer" && m["nonce"] != n || kind == "outcome" && (len(list(m["nonces"])) != 1 || list(m["nonces"])[0] != n) {
				t.Error("nonce changed")
				return
			}
			switch i {
			case 1, 3:
				send(msg{"type": "error", "code": "busy", "nonce": n})
			case 2:
				send(msg{"type": "result", "status": "pending", "nonce": n})
			case 4:
				send(msg{"type": "result", "status": "delivered", "nonce": n})
			}
		}
	}))
	defer server.Close()
	c := trial{ctx: ctx, host: strings.TrimPrefix(server.URL, "http://")}
	c.dial(false)
	defer c.ws.CloseNow()
	delivered(c.action(msg{"type": "answer", "nonce": n}))
}
