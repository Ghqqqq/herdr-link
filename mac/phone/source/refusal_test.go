package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
)

func upgradeStatus(g *browserGateway, remote string) int {
	r := httptest.NewRequest("GET", "/v2/live", nil)
	r.Host = g.host
	r.Header.Set("X-Herdr-Client", "ios-v2")
	if remote != "" {
		r.RemoteAddr = remote
	}
	w := httptest.NewRecorder()
	g.ServeHTTP(w, r)
	return w.Code
}

// The phone gives up for good at 403, so a moment of doubt must not say it.
func TestRefusalOnlyWhenTheOwnerSaysNo(t *testing.T) {
	answer := func(result nodeAccess) func(context.Context, string) (string, nodeAccess) {
		return func(context.Context, string) (string, nodeAccess) { return "", result }
	}
	g := newV2Gateway(t)
	h := g.owner
	g.check = answer(accessUnknown)
	if got := upgradeStatus(g, ""); got != http.StatusServiceUnavailable {
		t.Errorf("lookup failed: %d", got)
	}
	g.check = answer(accessDenied)
	if got := upgradeStatus(g, "100.64.0.99:1"); got != http.StatusForbidden {
		t.Errorf("another device: %d", got)
	}
	h.Lock()
	own := h.peers[h.Device].IP
	h.Unlock()
	if own == "" {
		h.state(v2Snapshot(), h.root)
		h.Lock()
		own = h.peers[h.Device].IP
		h.Unlock()
	}
	if got := upgradeStatus(g, own+":1"); got != http.StatusServiceUnavailable {
		t.Errorf("the allowed phone at a bad moment: %d", got)
	}
	h.state(nil, h.root) // The network of the Mac has no answer yet.
	if got := upgradeStatus(g, own+":1"); got != http.StatusServiceUnavailable {
		t.Errorf("no snapshot yet: %d", got)
	}
	h.change(control{Action: "revoke"})
	if got := upgradeStatus(g, own+":1"); got != http.StatusForbidden {
		t.Errorf("revoked: %d", got)
	}
}

// WLAN to 5G: the new socket comes while the old one is still being checked.
func TestTwoSocketsAtOnceAreNoRefusal(t *testing.T) {
	g := newV2Gateway(t)
	var calls atomic.Int32
	first, resume := make(chan struct{}), make(chan struct{})
	g.check = func(ctx context.Context, _ string) (string, nodeAccess) {
		if calls.Add(1) == 1 {
			close(first)
			select {
			case <-resume:
			case <-ctx.Done():
			}
		}
		return "iphone", accessAllowed
	}
	status := make(chan int, 1)
	go func() { status <- upgradeStatus(g, "") }()
	<-first
	c := dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	close(resume)
	select {
	case got := <-status:
		if got != http.StatusServiceUnavailable {
			t.Errorf("late socket: %d", got)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("late socket hangs")
	}
	sendV2(t, c, `{"type":"ping","t":1}`)
	readV2(t, c, "pong")
}

// The process takes every line and answers none. The phone must not meet it again.
func TestAHangingBridgeIsReplaced(t *testing.T) {
	t.Parallel()
	g := newV2Gateway(t)
	h := g.owner
	c := dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	first := currentV2(t, h)
	old := first.worker
	sendV2(t, c, `{"type":"block"}`)
	readV2(t, c, "blocked")
	c.CloseNow()
	c = dialLive(t, g, "v2")
	live := nextV2(t, h, first)
	h.Lock()
	live.opened = live.opened.Add(-v2Silence) // as if it had waited
	old.heard = live.opened.Add(-time.Second)
	h.Unlock()
	c.CloseNow()
	select {
	case <-old.done:
	case <-time.After(5 * time.Second):
		t.Fatal("still the same process")
	}
	c = dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	if currentV2(t, h).worker == old {
		t.Fatal("same worker")
	}
}

// A short visit, before the process had a chance to answer, costs nobody anything.
func TestAShortVisitKeepsTheBridge(t *testing.T) {
	t.Parallel()
	g := newV2Gateway(t)
	h := g.owner
	c := dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	old := currentV2(t, h).worker
	for range 3 {
		c.CloseNow()
		c = dialLive(t, g, "v2")
	}
	readV2(t, c, "welcome")
	if currentV2(t, h).worker != old {
		t.Fatal("replaced for nothing")
	}
}
