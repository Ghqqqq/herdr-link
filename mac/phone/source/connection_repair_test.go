package main

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestLivePassesInboxRefreshToTheWorker(t *testing.T) {
	g := newV2Gateway(t)
	ws := dialLive(t, g, "v2")
	readV2(t, ws, "welcome")
	for _, nonce := range []string{"pull_one", "pull_two"} {
		// The fixture worker echoes commands it doesn't handle.
		sendV2(t, ws, `{"type":"inbox.refresh","nonce":"`+nonce+`"}`)
		answer := readV2(t, ws, "inbox.refresh")
		if answer["nonce"] != nonce || answer["conn"] != nil {
			t.Fatal("lost refresh correlation")
		}
	}
}

// Hold the deadline check at the start of the LocalHostName lookup.
type slowHostContext struct {
	context.Context
	started, release chan struct{}
	lookups          atomic.Int32
}

func (s *slowHostContext) Deadline() (time.Time, bool) {
	if s.lookups.Add(1) == 1 {
		close(s.started)
	}
	<-s.release
	return s.Context.Deadline()
}

func TestSlowHostnameLeavesTheCommandReaderFree(t *testing.T) {
	g := fakeGateway()
	g.openPreview = func() (net.Listener, error) { return net.Listen("tcp4", "127.0.0.1:0") }
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	slow := &slowHostContext{Context: ctx, started: make(chan struct{}), release: make(chan struct{})}
	release := sync.OnceFunc(func() { close(slow.release) })
	defer release()
	h := g.owner
	w := &bridgeWorker{h: h, ctx: slow, cancel: cancel, identity: h.primary()}
	c := &live2Conn{worker: w, peer: h.Device, id: 1, ctx: slow, cancel: cancel, out: live2Queue{ready: make(chan struct{}, 1)}}
	h.v2.worker, h.webSerial, h.webPeer, h.webCancel, w.current = w, c.id, c.peer, cancel, c
	returned := make(chan *webLease, 1)
	go func() { returned <- g.startWeb(c, "open_web") }()
	select {
	case <-slow.started:
	case <-time.After(3 * time.Second):
		t.Fatal("hostname lookup did not start")
	}
	select {
	case lease := <-returned:
		if lease == nil {
			t.Fatal("no lease")
		}
		lease.close()
	case <-time.After(2 * time.Second):
		t.Fatal("web.open blocked later commands behind the hostname lookup")
	}
	next := g.startWeb(c, "replacement")
	if next == nil {
		t.Fatal("no replacement lease")
	}
	defer next.close()
	release()
	wait, done := context.WithTimeout(t.Context(), 3*time.Second)
	defer done()
	var reply struct {
		Type, Nonce string
		Hosts       []string
	}
	if json.Unmarshal(c.out.next(wait), &reply) != nil || reply.Type != "web.ready" || reply.Nonce != "replacement" || reply.Hosts == nil {
		t.Fatal("missing hosts or lease reply")
	}
	if slow.lookups.Load() != 1 {
		t.Fatal("replacement repeated the lookup")
	}
}

// Tell the reader to stop after the line, without closing its pipe and cancelling the worker.
type heldOutput struct {
	*strings.Reader
	drained, finish chan struct{}
}

func (r heldOutput) Read(p []byte) (int, error) {
	if r.Len() == 0 {
		close(r.drained)
		<-r.finish
		return 0, io.EOF
	}
	return r.Reader.Read(p)
}

func TestSilentTimeAcrossShortAttachments(t *testing.T) {
	for _, test := range []struct {
		name, line string
		survives   bool
	}{
		{"silent", "", false},
		{"previous socket", `{"type":"pong","conn":1,"t":1}`, false},
		{"answered", `{"type":"pong","conn":2,"t":1}`, true},
	} {
		t.Run(test.name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			h := fakeGateway().owner
			w := &bridgeWorker{h: h, ctx: ctx, cancel: cancel, identity: h.primary(), idle: time.Hour, input: make(chan *bridgeInput, 32)}
			h.v2.worker, h.webPeer, h.webCancel = w, h.Device, cancel
			visit := func(id uint64, line string) {
				c := &live2Conn{worker: w, peer: h.Device, id: id, ctx: ctx, opened: time.Now().Add(-7 * time.Second)}
				w.current, h.webSerial = c, id
				if line != "" {
					out := heldOutput{strings.NewReader(line + "\n"), make(chan struct{}), make(chan struct{})}
					t.Cleanup(func() { close(out.finish) })
					go w.readOutput(out)
					<-out.drained
				}
				h.Lock()
				w.detachLocked(c)
				if w.timer != nil {
					w.timer.Stop()
					w.timer = nil
				}
				h.Unlock()
			}
			visit(1, "")
			if ctx.Err() != nil {
				t.Fatal("one short visit stopped the worker")
			}
			visit(2, test.line)
			if test.survives {
				w.heard = time.Now().Add(-time.Minute) // a later visit, after a long idle interval
				visit(3, "")
			}
			if (ctx.Err() == nil) != test.survives {
				t.Fatalf("worker alive = %v, want %v", ctx.Err() == nil, test.survives)
			}
		})
	}
}
