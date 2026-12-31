package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/coder/websocket"
	"tailscale.com/client/local"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
)

// Run the test binary as an isolated JSON-lines child. Enforce open/close
// ordering on the actual pipe, including when a socket is superseded.
func TestV2WorkerProcess(t *testing.T) {
	if os.Getenv("HERDR_V2_TEST_WORKER") != "1" {
		return
	}
	scan := bufio.NewScanner(os.Stdin)
	scan.Buffer(nil, (128<<10)+1)
	emit := json.NewEncoder(os.Stdout).Encode
	var current, previous any
	for scan.Scan() {
		var m map[string]any
		dec := json.NewDecoder(bytes.NewReader(scan.Bytes()))
		dec.UseNumber()
		if dec.Decode(&m) != nil || m["conn"] == nil {
			os.Exit(10)
		}
		id := m["conn"]
		if m["type"] == "conn.open" {
			if current != nil {
				os.Exit(11)
			}
			current = id
			if previous != nil {
				// Deliberately late output, after the next socket is attached.
				emit(map[string]any{"type": "old", "conn": previous})
				emit(map[string]any{"type": "untagged"})
				emit(map[string]any{"type": "wrong", "conn": "2"})
			}
			m["type"], m["pid"], m["seen"] = "welcome", os.Getpid(), id
			emit(m)
			continue
		}
		if id != current {
			os.Exit(12)
		}
		switch m["type"] {
		case "conn.close":
			previous, current = id, nil
		case "conn.route":
			m["type"] = "route"
			emit(m)
		case "exit":
			os.Exit(0)
		case "child":
			signal.Ignore(syscall.SIGHUP)
			child := exec.Command("/bin/sh", "-c", "trap '' HUP; echo ready; exec /bin/sleep 30")
			out, err := child.StdoutPipe()
			if err != nil || child.Start() != nil || !bufio.NewScanner(out).Scan() {
				os.Exit(13)
			}
			emit(map[string]any{"type": "child", "pid": child.Process.Pid, "conn": id})
			_ = child.Wait()
			os.Exit(0)
		case "block", "ignore-hup":
			if m["type"] == "ignore-hup" {
				signal.Ignore(syscall.SIGHUP)
			}
			m["type"] = "blocked"
			emit(m)
			time.Sleep(time.Minute)
		case "burst":
			for n, kind := range []string{"term.frame", "term.frame", "term.history", "pong", "feed.detail", "feed.page", "pong", "term.frame"} {
				emit(map[string]any{"type": kind, "conn": id, "n": n})
			}
		case "overflow":
			payload := strings.Repeat("x", 1<<20)
			for range 6 {
				emit(map[string]any{"type": "term.frame", "conn": id, "bytes": payload})
			}
		case "ping":
			m["type"], m["seen"], m["lineBytes"] = "pong", id, len(scan.Bytes())
			emit(m)
		default:
			emit(m)
		}
	}
	os.Exit(0)
}

func newV2Gateway(t *testing.T) *browserGateway {
	t.Helper()
	g := fakeGateway()
	g.owner.root = t.TempDir()
	g.owner.peers = map[string]device{"iphone": {ID: "iphone"}, "other": {ID: "other"}}
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	g.v2.command = func(ctx context.Context) *exec.Cmd {
		cmd := exec.CommandContext(ctx, exe, "-test.run=^TestV2WorkerProcess$")
		cmd.Env = []string{"HERDR_V2_TEST_WORKER=1", "GORACE=atexit_sleep_ms=0"}
		return cmd
	}
	t.Cleanup(g.owner.shutdownV2)
	return g
}

// An unbuffered pipe makes the slow-reader test independent of OS socket
// buffer sizes. Both ends still use the real HTTP upgrade and WebSocket codec.
type v2Listener struct {
	conn     net.Conn
	accepted bool
}

func (l *v2Listener) Addr() net.Addr { return l.conn.LocalAddr() }
func (l *v2Listener) Close() error   { return nil }
func (l *v2Listener) Accept() (net.Conn, error) {
	if l.accepted {
		return nil, net.ErrClosed
	}
	l.accepted = true
	return l.conn, nil
}

func dialLive(t *testing.T, g *browserGateway, version string) *websocket.Conn {
	t.Helper()
	return dialLiveFrom(t, g, version, "")
}

type phonePipe struct {
	net.Conn
	remote net.Addr
}

func (c phonePipe) RemoteAddr() net.Addr { return c.remote }

func dialLiveFrom(t *testing.T, g *browserGateway, version, remote string) *websocket.Conn {
	t.Helper()
	a, b := net.Pipe()
	if remote != "" {
		a = phonePipe{a, net.TCPAddrFromAddrPort(netip.MustParseAddrPort(remote))}
	}
	t.Cleanup(func() { a.Close(); b.Close() })
	go (&http.Server{Handler: g}).Serve(&v2Listener{conn: a})
	transport := &http.Transport{DialContext: func(context.Context, string, string) (net.Conn, error) { return b, nil }}
	opts := &websocket.DialOptions{HTTPClient: &http.Client{Transport: transport},
		HTTPHeader: http.Header{"X-Herdr-Client": {"ios-" + version}}, CompressionMode: websocket.CompressionContextTakeover}
	ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
	defer cancel()
	c, resp, err := websocket.Dial(ctx, "ws://"+g.host+"/"+version+"/live", opts)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { c.CloseNow() })
	if resp.Header.Get("Sec-WebSocket-Extensions") != "" {
		t.Fatal("negotiated compression")
	}
	c.SetReadLimit(v2MacLimit)
	return c
}

func sendV2(t *testing.T, c *websocket.Conn, msg string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	if err := c.Write(ctx, websocket.MessageText, []byte(msg)); err != nil {
		t.Fatal(err)
	}
}

func readV2(t *testing.T, c *websocket.Conn, want string) map[string]any {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
	defer cancel()
	kind, b, err := c.Read(ctx)
	var m map[string]any
	if err != nil || kind != websocket.MessageText || json.Unmarshal(b, &m) != nil || m["type"] != want {
		t.Fatalf("want %s, got %.150q, err %v", want, b, err)
	}
	if _, ok := m["conn"]; ok {
		t.Fatal("leaked conn")
	}
	return m
}

func closedV2(t *testing.T, c *websocket.Conn) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 2*time.Second)
	defer cancel()
	if _, b, err := c.Read(ctx); err == nil || ctx.Err() != nil {
		t.Fatalf("socket still open, read %.120q with error %v", b, err)
	}
}

func currentV2(t *testing.T, h *hub) *live2Conn {
	t.Helper()
	return nextV2(t, h, nil)
}

// The socket is open a moment before the connection is attached to the worker.
func nextV2(t *testing.T, h *hub, last *live2Conn) *live2Conn {
	t.Helper()
	for end := time.Now().Add(2 * time.Second); time.Now().Before(end); time.Sleep(time.Millisecond) {
		h.Lock()
		var live *live2Conn
		if h.v2.worker != nil {
			live = h.v2.worker.current
		}
		h.Unlock()
		if live != nil && live != last {
			return live
		}
	}
	t.Fatal("no attached worker")
	return nil
}

func reapedV2(t *testing.T, w *bridgeWorker, pid any) {
	t.Helper()
	select {
	case <-w.done:
	case <-time.After(2 * time.Second):
		t.Fatal("worker still running")
	}
	if err := syscall.Kill(int(pid.(float64)), 0); err != syscall.ESRCH {
		t.Fatalf("worker process still present: %v", err)
	}
}

func waitV2(t *testing.T, ready func() bool) {
	t.Helper()
	for deadline := time.Now().Add(3 * time.Second); !ready(); {
		if time.Now().After(deadline) {
			t.Fatal("timed out waiting for worker state")
		}
		time.Sleep(time.Millisecond)
	}
}

func TestV2Command(t *testing.T) {
	home := t.TempDir()
	cmd := bridgeCommand(t.Context(), home)
	path := filepath.Join(filepath.Dir(phonePath()), "..", "Bridge", "worker.py")
	if cmd.Path != "/opt/homebrew/bin/python3" || !slices.Equal(cmd.Args, []string{cmd.Path, "-I", "-B", path}) ||
		cmd.Dir != home || !slices.Equal(cmd.Env, apiCommand(t.Context(), home).Env) {
		t.Fatal("unexpected worker command or environment")
	}
}

func TestV2Forbidden(t *testing.T) {
	g := newV2Gateway(t)
	for _, tt := range []struct{ name, device, client, origin, query, site string }{
		{"wrong device", "other", "ios-v2", "", "", ""},
		{"wrong client", "iphone", "ios-v1", "", "", ""},
		{"missing client", "iphone", "", "", "", ""},
		{"same origin", "iphone", "ios-v2", "http://" + g.host, "", ""},
		{"empty origin", "iphone", "ios-v2", "", "", ""},
		{"query", "iphone", "ios-v2", "", "?x=1", ""},
		{"empty query", "iphone", "ios-v2", "", "?", ""},
		{"duplicate header", "iphone", "ios-v2", "", "", ""},
		{"cross site", "iphone", "ios-v2", "", "", "cross-site"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			g.check = fakeCheck(func(context.Context, string) bool {
				peer := &tailcfg.Node{StableID: tailcfg.StableNodeID(tt.device), User: 42, Hostinfo: (&tailcfg.Hostinfo{OS: "iOS"}).View()}
				return g.owner.allowed(peer.View(), tailcfg.UserProfile{ID: 42})
			})
			req := httptest.NewRequest("GET", "/v2/live"+tt.query, nil)
			req.Host = g.host
			if tt.client != "" {
				req.Header.Set("X-Herdr-Client", tt.client)
			}
			if tt.name == "duplicate header" {
				req.Header.Add("X-Herdr-Client", "ios-v1")
			}
			if tt.origin != "" || tt.name == "empty origin" {
				req.Header.Set("Origin", tt.origin)
			}
			if tt.site != "" {
				req.Header.Set("Sec-Fetch-Site", tt.site)
			}
			w := httptest.NewRecorder()
			g.ServeHTTP(w, req)
			if w.Code != http.StatusForbidden || w.Header().Get("Upgrade") != "" {
				t.Fatalf("got %d", w.Code)
			}
		})
	}
}

func TestV2BuildInWelcomeOnly(t *testing.T) {
	path := filepath.Join(t.TempDir(), "build.json")
	previous := macBuild
	t.Cleanup(func() { macBuild = previous })
	for _, data := range []string{"", `{"version":"3.6.0","number":21,"source":"0123456789ab","tested":true}`} {
		if data != "" {
			if err := os.WriteFile(path, []byte(data), 0600); err != nil {
				t.Fatal(err)
			}
		}
		macBuild = readMacBuild(path)
		g := newV2Gateway(t)
		c := dialLive(t, g, "v2")
		welcome := readV2(t, c, "welcome")
		if data == "" {
			if _, present := welcome["build"]; present {
				t.Fatal("unversioned host supplied a build")
			}
		} else {
			build, ok := welcome["build"].(map[string]any)
			if !ok || build["version"] != "3.6.0" || build["number"] != float64(21) || build["source"] != "0123456789ab" || build["tested"] != true {
				t.Fatal(welcome)
			}
		}
		sendV2(t, c, `{"type":"ping","t":123}`)
		if readV2(t, c, "pong")["build"] != nil {
			t.Fatal("build outside welcome")
		}
		c.CloseNow()
	}
}

func TestV2ReconnectAndIdle(t *testing.T) {
	g := newV2Gateway(t)
	g.v2.idle = 350 * time.Millisecond
	h := g.owner
	h.path, h.rtt = "direct", 38
	first := dialLive(t, g, "v2")
	welcome := readV2(t, first, "welcome")
	if welcome["resumed"] != false || welcome["route"] != "" || welcome["rtt"] != float64(0) || welcome["seen"] != float64(1) {
		t.Fatal(welcome)
	}
	w := currentV2(t, h).worker
	h.Lock()
	h.path, h.rtt = "relay", 520
	h.routeV2Locked()
	h.Unlock()
	if m := readV2(t, first, "route"); m["route"] != "relay" || m["rtt"] != float64(520) {
		t.Fatal(m)
	}
	first.CloseNow()
	waitV2(t, func() bool { h.Lock(); defer h.Unlock(); return w.current == nil && h.webCancel == nil })
	second := dialLive(t, g, "v2")
	m := readV2(t, second, "welcome")
	if m["pid"] != welcome["pid"] || m["seen"] != float64(2) || m["resumed"] != true {
		t.Fatal(m)
	}
	// The child sends delayed conn=1 and untagged output before this welcome.
	// A leaked line would also desynchronize the following ping.
	sendV2(t, second, `{"type":"conn.close","conn":2}`)
	sendV2(t, second, `{"type":"conn.open","conn":900}`)
	sendV2(t, second, `{"type":"conn.route","route":"bad"}`)
	sendV2(t, second, "{\n"+`"type":"ping","t":123,"conn":1,"co\u006en":99,"route":"bad","rtt":1,"resumed":false,"other":{"conn":3}}`)
	readV2(t, second, "error")
	sendV2(t, second, "{\n"+`"type":"ping","t":123,"co\u006en":99,"route":"bad","rtt":1,"resumed":false,"other":{"conn":3}}`)
	pong := readV2(t, second, "pong")
	if pong["t"] != float64(123) || pong["seen"] != float64(2) || pong["route"] != nil || pong["rtt"] != nil || pong["resumed"] != nil || pong["other"].(map[string]any)["conn"] != float64(3) {
		t.Fatal(pong)
	}
	// The original detach timer must not expire under the new socket.
	select {
	case <-w.done:
		t.Fatal("active worker expired")
	case <-time.After(g.v2.idle + 30*time.Millisecond):
	}
	second.CloseNow()
	start := time.Now()
	reapedV2(t, w, m["pid"])
	if time.Since(start) < g.v2.idle-30*time.Millisecond {
		t.Fatal("worker did not survive the idle interval")
	}
}

func TestV2DisconnectDuringUpgrade(t *testing.T) {
	for _, at := range []int32{1, 2} {
		g := newV2Gateway(t)
		var checks atomic.Int32
		g.check = fakeCheck(func(context.Context, string) bool {
			if checks.Add(1) == at {
				g.owner.change(control{Action: "disconnect"})
			}
			return true
		})
		if at == 1 {
			req := httptest.NewRequest("GET", "/v2/live", nil)
			req.Host = g.host
			req.Header.Set("X-Herdr-Client", "ios-v2")
			w := httptest.NewRecorder()
			g.ServeHTTP(w, req)
			// The device stays allowed, only this upgrade is over.
			if w.Code != http.StatusServiceUnavailable || w.Header().Get("Upgrade") != "" {
				t.Fatalf("upgraded after disconnect, status %d", w.Code)
			}
		} else {
			closedV2(t, dialLive(t, g, "v2"))
		}
	}
}

func TestV2ControllerReplacement(t *testing.T) {
	g := newV2Gateway(t)
	first := dialLive(t, g, "v2")
	pid := readV2(t, first, "welcome")["pid"]
	second := dialLive(t, g, "v2")
	if readV2(t, second, "welcome")["pid"] != pid {
		t.Fatal("replaced worker")
	}
	closedV2(t, first)
	v1 := dialLive(t, g, "v1")
	sendV2(t, v1, `{"type":"refresh"}`)
	readV2(t, v1, "refresh")
	closedV2(t, second)
	third := dialLive(t, g, "v2")
	if readV2(t, third, "welcome")["pid"] != pid {
		t.Fatal("lost idle worker")
	}
	closedV2(t, v1)
}

func TestV2Terminate(t *testing.T) {
	for _, reason := range []string{"revoke", "pause", "disconnect", "change device", "change owner", "peer lost", "exit host", "idle revoke"} {
		t.Run(reason, func(t *testing.T) {
			g := newV2Gateway(t)
			h := g.owner
			c := dialLive(t, g, "v2")
			pid := readV2(t, c, "welcome")["pid"]
			w := currentV2(t, h).worker
			switch reason {
			case "change device":
				h.change(control{Action: "allow", ID: "other"})
			case "change owner", "peer lost":
				status := &ipnstate.Status{BackendState: "Running", Self: &ipnstate.PeerStatus{ID: "host", UserID: 42}, TailscaleIPs: []netip.Addr{netip.MustParseAddr(g.host)}}
				if reason == "change owner" {
					status.Self.UserID = 43
				}
				h.state(status, h.root)
			case "exit host":
				sendV2(t, c, `{"type":"ignore-hup"}`)
				readV2(t, c, "blocked")
				h.shutdownV2()
			case "idle revoke":
				c.CloseNow()
				waitV2(t, func() bool { h.Lock(); defer h.Unlock(); return w.current == nil })
				h.change(control{Action: "revoke"})
			default:
				h.change(control{Action: reason})
			}
			if reason != "idle revoke" {
				closedV2(t, c)
			}
			reapedV2(t, w, pid)
		})
	}
}

func TestV2AuthorizationLoss(t *testing.T) {
	for _, state := range []string{"connected", "worker blocked", "idle"} {
		t.Run(state, func(t *testing.T) {
			g := newV2Gateway(t)
			h := g.owner
			g.v2.checkEvery = 250 * time.Millisecond
			var denied atomic.Bool
			var failures atomic.Int32
			g.check = fakeCheck(func(context.Context, string) bool {
				if denied.Load() {
					failures.Add(1)
					return false
				}
				return true
			})
			c := dialLive(t, g, "v2")
			pid := readV2(t, c, "welcome")["pid"]
			w := currentV2(t, h).worker
			if state == "worker blocked" {
				sendV2(t, c, `{"type":"block"}`)
				readV2(t, c, "blocked")
				for range 4 {
					sendV2(t, c, `{"type":"hello","padding":"`+strings.Repeat("a", 90<<10)+`"}`)
				}
				waitV2(t, func() bool { return len(w.input) > 0 })
			}
			if state == "idle" {
				c.CloseNow()
				waitV2(t, func() bool { h.Lock(); defer h.Unlock(); return w.current == nil })
			}
			start := time.Now()
			denied.Store(true)
			if state != "idle" {
				closedV2(t, c)
			}
			reapedV2(t, w, pid)
			if failures.Load() != 1 || time.Since(start) > g.v2.checkEvery+150*time.Millisecond {
				t.Fatalf("worker did not stop on first failed check (%d in %s)", failures.Load(), time.Since(start))
			}
		})
	}
}

func TestV2SlowReader(t *testing.T) {
	g := newV2Gateway(t)
	c := dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	live := currentV2(t, g.owner)
	q := &live.out
	sendV2(t, c, `{"type":"burst"}`)
	// Hold all reads until one write is blocked and seven frames are queued.
	waitV2(t, func() bool {
		q.Lock()
		defer q.Unlock()
		return len(q.bulk.messages)+len(q.control.messages) == 7
	})
	var bulk, control []int
	for i := range 8 {
		ctx, cancel := context.WithTimeout(t.Context(), 2*time.Second)
		_, b, err := c.Read(ctx)
		cancel()
		var msg struct {
			Type string `json:"type"`
			N    int    `json:"n"`
		}
		if err != nil || json.Unmarshal(b, &msg) != nil {
			t.Fatalf("frame %d, %v", i, err)
		}
		if msg.Type == "pong" {
			if i > 2 {
				t.Fatal("pong waited for queued bulk")
			}
			control = append(control, msg.N)
		} else {
			bulk = append(bulk, msg.N)
		}
	}
	if !slices.Equal(control, []int{3, 6}) || !slices.Equal(bulk, []int{0, 1, 2, 4, 5, 7}) {
		t.Fatalf("reordered messages: control %v, bulk %v", control, bulk)
	}
	sendV2(t, c, `{"type":"overflow"}`)
	// Reader remains stalled until the worker's output has forced a close.
	select {
	case <-live.ctx.Done():
	case <-time.After(5 * time.Second):
		t.Fatal("unbounded backlog")
	}
	q.Lock()
	queued := q.bulk.bytes
	q.Unlock()
	if queued < 3<<20 || queued > v2QueueLimit {
		t.Fatalf("unexpected queued bytes %d", queued)
	}
	closedV2(t, c)
	if live.worker.ctx.Err() != nil {
		t.Fatal("slow reader killed the worker")
	}
}

func TestV2PageBeforeDelta(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	c := &live2Conn{ctx: ctx, cancel: cancel, out: live2Queue{ready: make(chan struct{}, 1)}}
	other := `{"type":"feed.page","id":"term_b"}`
	page := `{"type":"feed.page","id":"term_a"}`
	delta := `{"type":"feed.delta","id":"term_a"}`
	c.send("feed.picture", []byte("picture"))
	c.send("feed.page", []byte(other))
	c.send("feed.page", []byte(page))
	c.send("pong", []byte("first"))
	c.send("feed.delta", []byte(delta))
	for _, want := range []string{"first", page, delta, "picture", other} {
		if got := string(c.out.next(ctx)); got != want {
			t.Fatalf("want %s, got %s", want, got)
		}
	}
	if c.out.bulk.bytes != 0 || c.out.control.bytes != 0 {
		t.Fatal("promoted page counted in the wrong queue")
	}
	c.send("feed.page", []byte(page))
	for range 3 {
		c.send("inbox", make([]byte, 1<<20))
	}
	c.send("inbox", make([]byte, 1<<20-len(delta)))
	c.send("feed.delta", []byte(delta))
	if ctx.Err() == nil || c.out.control.bytes > v2QueueLimit || c.out.bulk.bytes != len(page) {
		t.Fatal("page promotion exceeded the control queue limit")
	}
}

func TestV2QueueLimit(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	c := &live2Conn{ctx: ctx, cancel: cancel, out: live2Queue{ready: make(chan struct{}, 1)}}
	part := make([]byte, 1<<20)
	for _, kind := range []string{"term.frame", "term.history", "feed.page", "feed.detail"} {
		c.send(kind, part)
	}
	c.send("pong", []byte("first"))
	if ctx.Err() != nil || c.out.bulk.bytes != 4<<20 || string(c.out.next(ctx)) != "first" {
		t.Fatal("exactly 4 MiB must leave room for a pong")
	}
	c.send("feed.page", []byte("x"))
	if ctx.Err() == nil || c.out.bulk.bytes != 4<<20 {
		t.Fatal("bulk queue exceeded the limit")
	}
}

func TestV2RestartLimit(t *testing.T) {
	g := newV2Gateway(t)
	var previous any
	for range 3 {
		c := dialLive(t, g, "v2")
		m := readV2(t, c, "welcome")
		if m["pid"] == previous || m["resumed"] != false {
			t.Fatal("expected a new worker")
		}
		previous = m["pid"]
		w := currentV2(t, g.owner).worker
		sendV2(t, c, `{"type":"exit"}`)
		closedV2(t, c)
		reapedV2(t, w, previous)
	}
	closedV2(t, dialLive(t, g, "v2"))
}

func TestV2PhoneLimits(t *testing.T) {
	g := newV2Gateway(t)
	exact := `{"type":"ping","padding":""}`
	n := (100 << 10) - len(exact)
	padding := strings.Repeat("<>&", (n+2)/3)[:n]
	exact = strings.Replace(exact, `""`, `"`+padding+`"`, 1)
	for _, tt := range []struct {
		name string
		kind websocket.MessageType
		data string
	}{
		{"oversize", websocket.MessageText, exact + " "},
		{"binary", websocket.MessageBinary, `{"type":"ping"}`},
		{"two objects", websocket.MessageText, `{}{}`},
		{"invalid utf8", websocket.MessageText, "{\"type\":\"\xff\"}"},
		// Go escapes U+2028 in object keys even with HTML escaping disabled.
		{"expanded key", websocket.MessageText, `{"type":"ping","` + strings.Repeat("\u2028", 30000) + `":0}`},
	} {
		t.Run(tt.name, func(t *testing.T) {
			c := dialLive(t, g, "v2")
			readV2(t, c, "welcome")
			if tt.name == "oversize" {
				sendV2(t, c, exact)
				m := readV2(t, c, "pong")
				if m["padding"] != padding || m["lineBytes"] != float64(len(exact)+len(`,"conn":1`)) {
					t.Fatal("host grew or truncated the phone's message")
				}
			}
			ctx, cancel := context.WithTimeout(t.Context(), 2*time.Second)
			defer cancel()
			if err := c.Write(ctx, tt.kind, []byte(tt.data)); err != nil {
				t.Fatal(err)
			}
			if tt.name == "expanded key" {
				if m := readV2(t, c, "pong"); m["lineBytes"].(float64) > 100 {
					t.Fatal("non-identifier field reached the worker")
				}
				return
			}
			closedV2(t, c)
		})
	}
}

type v2PreviewListener struct {
	net.Listener
	closed chan struct{}
}

func (l *v2PreviewListener) Close() error {
	err := l.Listener.Close()
	if err == nil {
		l.closed <- struct{}{}
	}
	return err
}

func TestV2Preview(t *testing.T) {
	g := newV2Gateway(t)
	g.previewHost = "127.0.0.1"
	closed := make(chan struct{}, 2)
	g.openPreview = func() (net.Listener, error) {
		l, err := net.Listen("tcp4", "127.0.0.1:0")
		if err != nil {
			return nil, err
		}
		return &v2PreviewListener{l, closed}, nil
	}
	checkClosed := func() {
		t.Helper()
		select {
		case <-closed:
		case <-time.After(time.Second):
			t.Fatal("preview listener outlived its lease")
		}
	}
	c := dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	sendV2(t, c, `{"type":"preview.open","nonce":"request1","origin":"http://example.invalid:1234"}`)
	readV2(t, c, "preview.error")
	sendV2(t, c, `{"type":"preview.open","nonce":"request2","origin":"http://localhost:1234"}`)
	m := readV2(t, c, "preview.ready")
	if m["nonce"] != "request2" || m["ticket"] == nil || m["previewPort"] == nil {
		t.Fatal("missing preview lease")
	}
	sendV2(t, c, `{"type":"preview.close","nonce":"request2"}`)
	sendV2(t, c, `{"type":"ping"}`)
	readV2(t, c, "pong")
	checkClosed()
	sendV2(t, c, `{"type":"preview.open","nonce":"request3","origin":"http://localhost:1234"}`)
	readV2(t, c, "preview.ready")
	next := dialLive(t, g, "v2")
	readV2(t, next, "welcome")
	checkClosed()
}

func TestV1Fence(t *testing.T) {
	g := newV2Gateway(t)
	var checks, starts atomic.Int32
	g.check = fakeCheck(func(context.Context, string) bool {
		if checks.Add(1) == 2 {
			// WhoIs just approved A. The owner authorizes B before attach.
			g.owner.change(control{Action: "allow", ID: "other"})
		}
		return true
	})
	g.command = func(ctx context.Context) *exec.Cmd {
		starts.Add(1)
		return exec.CommandContext(ctx, "/usr/bin/true")
	}
	closedV2(t, dialLive(t, g, "v1"))
	if checks.Load() != 2 || starts.Load() != 0 {
		t.Fatal("previous device became v1 controller")
	}
}

func TestV2ParentPipe(t *testing.T) {
	if os.Getenv("HERDR_TEST_PARENT_PIPE") != "" {
		encoder := statusEncoder()
		if encoder.Encode(update{}) == nil {
			os.Exit(2)
		}
		os.Exit(0)
	}
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	r.Close()
	defer w.Close()
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestV2ParentPipe$")
	cmd.Env = []string{"HERDR_TEST_PARENT_PIPE=1", "GORACE=atexit_sleep_ms=0"}
	cmd.Stdout = w
	if err := cmd.Run(); err != nil {
		t.Fatalf("broken parent pipe bypassed normal shutdown: %v", err)
	}
}

func TestV2WorkerGroupOnHostExit(t *testing.T) {
	g := newV2Gateway(t)
	c := dialLive(t, g, "v2")
	pid := readV2(t, c, "welcome")["pid"]
	w := currentV2(t, g.owner).worker
	sendV2(t, c, `{"type":"child"}`)
	child := int(readV2(t, c, "child")["pid"].(float64))
	defer func() {
		if syscall.Kill(child, 0) == nil {
			_ = syscall.Kill(child, syscall.SIGKILL)
		}
	}()
	g.owner.shutdownV2()
	reapedV2(t, w, pid)
	for deadline := time.Now().Add(time.Second); syscall.Kill(child, 0) != syscall.ESRCH; {
		if time.Now().After(deadline) {
			t.Fatal("terminal controller survived host exit")
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func TestV2PersistenceFailure(t *testing.T) {
	if action := os.Getenv("HERDR_TEST_SAVE_ACTION"); action != "" {
		// Only this subprocess runs out of descriptors. Creating the temporary
		// file fails but removing an existing file still works.
		h := &hub{root: os.Getenv("HERDR_TEST_SAVE_DIR"), permission: permission{Owner: 42, Device: "iphone", Enabled: true}}
		var limit syscall.Rlimit
		if syscall.Getrlimit(syscall.RLIMIT_NOFILE, &limit) != nil {
			os.Exit(10)
		}
		limit.Cur = 3
		if syscall.Setrlimit(syscall.RLIMIT_NOFILE, &limit) != nil {
			os.Exit(11)
		}
		h.change(control{Action: action})
		if h.Enabled {
			os.Exit(12)
		}
		os.Exit(0)
	}
	for _, action := range []string{"revoke", "pause"} {
		t.Run(action, func(t *testing.T) {
			h := newV2Gateway(t).owner
			path := filepath.Join(h.root, "access.json")
			if err := writePrivate(path, h.permission); err != nil {
				t.Fatal(err)
			}
			cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestV2PersistenceFailure$")
			cmd.Env = []string{"HERDR_TEST_SAVE_DIR=" + h.root, "HERDR_TEST_SAVE_ACTION=" + action, "GORACE=atexit_sleep_ms=0"}
			if out, err := cmd.CombinedOutput(); err != nil {
				t.Fatalf("save failure fixture: %v, %s", err, out)
			}
			if _, err := os.Stat(path); !os.IsNotExist(err) {
				t.Error("enabled authorization survived failed save")
			}
			if err := writePrivate(path, h.permission); err != nil {
				t.Fatal(err)
			}
			if err := os.Chmod(h.root, 0500); err != nil {
				t.Fatal(err)
			}
			defer os.Chmod(h.root, 0700)
			h.change(control{Action: action})
			if h.Enabled || !strings.Contains(h.info, "重启") || !strings.Contains(h.info, "access.json") {
				t.Fatalf("missing restart warning or still enabled: %q", h.info)
			}
		})
	}
}

func v2Snapshot() *ipnstate.Status {
	return &ipnstate.Status{BackendState: "Running", Self: &ipnstate.PeerStatus{ID: "host", UserID: 42},
		TailscaleIPs: []netip.Addr{netip.MustParseAddr("100.64.0.5")},
		Peer:         map[key.NodePublic]*ipnstate.PeerStatus{{}: {ID: "iphone", UserID: 42, OS: "iOS", TailscaleIPs: []netip.Addr{netip.MustParseAddr("100.64.0.7")}}}}
}

func TestV2UnknownStatus(t *testing.T) {
	g := newV2Gateway(t)
	h := g.owner
	c := dialLive(t, g, "v2")
	pid := readV2(t, c, "welcome")["pid"]
	w := currentV2(t, h).worker
	for range 2 {
		if v := h.state(nil, h.root); v.Enabled {
			t.Fatal("access remained enabled during unknown status")
		}
		closedV2(t, c)
		if w.ctx.Err() != nil {
			t.Fatal("first unknown status ended worker")
		}
		h.state(v2Snapshot(), h.root)
		c = dialLive(t, g, "v2")
		if readV2(t, c, "welcome")["pid"] != pid {
			t.Fatal("lost worker after recovery")
		}
	}
	h.state(nil, h.root)
	h.state(nil, h.root)
	closedV2(t, c)
	reapedV2(t, w, pid)
}

func TestV2ExpiredStatus(t *testing.T) {
	g := newV2Gateway(t)
	c := dialLive(t, g, "v2")
	pid := readV2(t, c, "welcome")["pid"]
	w := currentV2(t, g.owner).worker
	s := v2Snapshot()
	s.Peer[key.NodePublic{}].Expired = true
	g.owner.state(s, g.owner.root)
	if w.ctx.Err() == nil {
		t.Fatal("expired device left authorized")
	}
	closedV2(t, c)
	reapedV2(t, w, pid)
}

func TestV2InputBurst(t *testing.T) {
	g := newV2Gateway(t)
	h := g.owner
	c := dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	live := currentV2(t, h)
	w := live.worker
	sendV2(t, c, `{"type":"block"}`)
	readV2(t, c, "blocked")
	h.Lock()
	defer h.Unlock()
	for range 128 {
		w.enqueueLocked(bridgeInput{line: []byte("{}\n"), socket: live.ctx})
	}
	for i := range 2000 {
		h.rtt = i + 1
		w.eventLocked("conn.route", live.id)
	}
	if w.ctx.Err() != nil || len(w.input) > 129 {
		t.Fatal("route updates or short burst exhausted worker input")
	}
	for range 100 {
		w.enqueueLocked(bridgeInput{line: make([]byte, 100<<10), socket: live.ctx})
	}
	if live.ctx.Err() == nil || w.ctx.Err() != nil {
		t.Fatal("input backlog must disconnect socket and preserve worker")
	}
	w.detachLocked(live)
	if w.ctx.Err() != nil {
		t.Fatal("conn.close did not fit")
	}
}

func TestV2StrictMessages(t *testing.T) {
	for _, tt := range []struct{ name, data string }{
		{"duplicate escaped", `{"type":"ping","ty\u0070e":"send","text":"do not forward"}`},
		{"duplicate preview", `{"type":"preview.open","nonce":"request1","allowWrites":false,"allowWrites":true}`},
		{"wrong-case origin", `{"type":"preview.open","nonce":"request2","Origin":"http://localhost:3000"}`},
		{"wrong-case writes", `{"type":"preview.open","nonce":"request3","origin":"http://localhost:3000","allowwrites":true}`},
		{"wrong-case type", `{"Type":"preview.close","nonce":"request4"}`},
		{"unknown preview", `{"type":"preview.future"}`},
	} {
		t.Run(tt.name, func(t *testing.T) {
			g := newV2Gateway(t)
			c := dialLive(t, g, "v2")
			readV2(t, c, "welcome")
			sendV2(t, c, tt.data)
			if tt.name != "unknown preview" {
				readV2(t, c, "error")
			}
			sendV2(t, c, `{"type":"ping","t":7}`)
			readV2(t, c, "pong")
		})
	}
}

type v2Transport func(*http.Request) (*http.Response, error)

func (fn v2Transport) RoundTrip(r *http.Request) (*http.Response, error) { return fn(r) }

func TestV2StaleProbe(t *testing.T) {
	h := newV2Gateway(t).owner
	h.state(v2Snapshot(), h.root)
	h.webCancel = func() {}
	var count atomic.Int32
	lc := &local.Client{OmitAuth: true, Transport: v2Transport(func(*http.Request) (*http.Response, error) {
		if count.Add(1) == 3 {
			h.Lock()
			h.webSerial++
			h.path, h.rtt = "direct", 24
			h.Unlock()
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"Err":"timeout"}`))}, nil
	})}
	h.probe(t.Context(), lc)
	select {
	case <-h.wake:
	case <-time.After(4 * time.Second):
		t.Fatal("probe did not finish")
	}
	h.Lock()
	defer h.Unlock()
	if count.Load() != 3 || h.path != "direct" || h.rtt != 24 {
		t.Fatal("late failure cleared the new connection's route")
	}
}

func fakeStatusResponse() (*http.Response, error) {
	body, err := json.Marshal(v2Snapshot())
	return &http.Response{StatusCode: 200, Body: io.NopCloser(bytes.NewReader(body))}, err
}

func TestV2UnknownWhoIs(t *testing.T) {
	g := newV2Gateway(t)
	h := g.owner
	h.state(v2Snapshot(), h.root)
	var status atomic.Int32
	status.Store(200)
	lc := &local.Client{OmitAuth: true, Transport: v2Transport(func(r *http.Request) (*http.Response, error) {
		if strings.HasSuffix(r.URL.Path, "/status") {
			return fakeStatusResponse()
		}
		code := status.Load()
		if code == 0 {
			return nil, context.DeadlineExceeded
		}
		return &http.Response{StatusCode: int(code), Body: io.NopCloser(strings.NewReader(`{"Node":{"StableID":"iphone","User":42,"Hostinfo":{"OS":"iOS"},"Addresses":["100.64.0.7/32"]},"UserProfile":{"ID":42}}`))}, nil
	})}
	g.check = func(ctx context.Context, _ string) (string, nodeAccess) {
		return h.verifyNode(ctx, lc, "100.64.0.7:1234")
	}
	g.v2.checkEvery = 150 * time.Millisecond
	c := dialLive(t, g, "v2")
	pid := readV2(t, c, "welcome")["pid"]
	w := currentV2(t, h).worker
	status.Store(0)
	closedV2(t, c)
	if w.ctx.Err() != nil {
		t.Fatal("first timeout killed the worker")
	}
	r := httptest.NewRequest("GET", "/v2/live", nil)
	r.Host = g.host
	r.Header.Set("X-Herdr-Client", "ios-v2")
	resp := httptest.NewRecorder()
	g.ServeHTTP(resp, r)
	if resp.Code != http.StatusServiceUnavailable {
		t.Fatalf("WhoIs unavailable: got %d, the phone takes 403 for good", resp.Code)
	}
	status.Store(200)
	waitV2(t, func() bool { h.Lock(); defer h.Unlock(); return !w.lookupUnknown })
	status.Store(503)
	waitV2(t, func() bool { h.Lock(); defer h.Unlock(); return w.lookupUnknown })
	if w.ctx.Err() != nil {
		t.Fatal("successful WhoIs did not reset failure streak")
	}
	status.Store(200)
	c = dialLive(t, g, "v2")
	if readV2(t, c, "welcome")["pid"] != pid {
		t.Fatal("worker lost after timeout")
	}
	status.Store(503)
	closedV2(t, c)
	if w.ctx.Err() != nil {
		t.Fatal("successful attach did not reset failure streak")
	}
	h.state(v2Snapshot(), h.root)
	reapedV2(t, w, pid)
	status.Store(404)
	if _, result := g.check(t.Context(), ""); result != accessDenied {
		t.Fatal("missing peer treated as transient failure")
	}
}

func TestV2ReservedClose(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	w := &bridgeWorker{h: &hub{}, ctx: ctx, cancel: cancel, input: make(chan *bridgeInput, 6)}
	w.eventLocked("conn.open", 1)
	for range 3 {
		w.enqueueLocked(bridgeInput{line: []byte("{}\n"), socket: ctx})
	}
	for i := 1; i <= 500; i++ {
		w.h.rtt = i
		w.eventLocked("conn.route", 1)
	}
	w.eventLocked("conn.close", 1)
	if len(w.input) != cap(w.input) || ctx.Err() != nil {
		t.Fatal("close slot unavailable")
	}
	for range 4 {
		<-w.input
	}
	route, closeEvent := <-w.input, <-w.input
	if route.event != "conn.route" || !bytes.Contains(route.line, []byte(`"rtt":500`)) || closeEvent.event != "conn.close" {
		t.Fatal("missing latest route or close event")
	}
}

// A previously successful check may return after the current socket has lost
// verification. Only a check started after that failure can restore access.
func TestV2UnknownDuringAttach(t *testing.T) {
	g := newV2Gateway(t)
	var checks atomic.Int32
	var failNext atomic.Bool
	old := make(chan context.Context, 1)
	g.v2.checkEvery = 30 * time.Millisecond
	g.check = func(ctx context.Context, _ string) (string, nodeAccess) {
		g.owner.Lock()
		w := g.owner.v2.worker
		g.owner.Unlock()
		if w != nil && ctx == w.ctx {
			if failNext.Swap(false) {
				return "", accessUnknown
			}
		} else if checks.Add(1) == 4 {
			previous := <-old
			failNext.Store(true)
			select {
			case <-previous.Done():
			case <-ctx.Done():
				return "", accessDenied
			}
		}
		return "iphone", accessAllowed
	}
	first := dialLive(t, g, "v2")
	pid := readV2(t, first, "welcome")["pid"]
	old <- currentV2(t, g.owner).ctx
	second := dialLive(t, g, "v2")
	closedV2(t, first)
	closedV2(t, second)
	next := dialLive(t, g, "v2")
	if readV2(t, next, "welcome")["pid"] != pid {
		t.Fatal("fresh check did not resume the worker")
	}
}

// The host owns the transport envelope only. Exercise the real stdin and
// stdout path, using the echo branch of TestV2WorkerProcess.
func TestV2ContractFields(t *testing.T) {
	g := newV2Gateway(t)
	c := dialLive(t, g, "v2")
	readV2(t, c, "welcome")
	for _, raw := range []string{
		`{"type":"send","id":"term_1","agent":"claude","key":"opaque","mode":"submit","nonce":"abcdefgh","madeAt":1800000000123,"text":"<&>"}`,
		`{"type":"look.picture","nonce":"picture1"}`,
		`{"type":"term.key","id":"term_1","view":19,"key":"left","n":7}`,
		`{"type":"term.echo","id":"term_1","view":19,"n":7,"echo":false,"dropped":true}`,
		`{"type":"inbox","stale":true,"sessions":[{"key":"opaque","agent":"shell"}]}`,
		`{"type":"result","nonce":"abcdefgh","status":"pending","code":""}`,
		`{"type":"result","nonce":"abcdefgh","status":"rejected","code":"changed"}`,
		`{"type":"live","id":"term_1","lines":[]}`,
	} {
		var want map[string]any
		if err := json.Unmarshal([]byte(raw), &want); err != nil {
			t.Fatal(err)
		}
		sendV2(t, c, raw)
		got := readV2(t, c, want["type"].(string))
		a, _ := json.Marshal(want)
		b, _ := json.Marshal(got)
		if !bytes.Equal(a, b) {
			t.Fatalf("contract fields changed: %s -> %s", a, b)
		}
	}
}

func TestV2ContractClasses(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	c := &live2Conn{ctx: ctx, cancel: cancel, out: live2Queue{ready: make(chan struct{}, 1)}}
	bulk := []string{"term.frame", "term.history", "feed.page", "feed.found", "feed.around", "feed.peek", "feed.detail", "feed.picture", "crew.detail", "look.picture"}
	control := []string{"welcome", "inbox", "live", "result", "error", "term.echo", "term.closed", "feed.snapshot", "feed.delta", "crew", "pong"}
	for _, kind := range slices.Concat(bulk, control) {
		c.send(kind, []byte(kind))
	}
	for _, want := range slices.Concat(control, bulk) {
		if got := string(c.out.next(ctx)); got != want {
			t.Fatalf("want %s, got %s", want, got)
		}
	}
}

func TestV2DelayedInbox(t *testing.T) {
	if os.Getenv("HERDR_QA_LATE_INBOX") == "1" {
		scan := bufio.NewScanner(os.Stdin)
		out := json.NewEncoder(os.Stdout)
		for scan.Scan() {
			var m map[string]any
			if json.Unmarshal(scan.Bytes(), &m) != nil {
				os.Exit(1)
			}
			if m["type"] != "conn.open" {
				continue
			}
			out.Encode(map[string]any{"type": "welcome", "conn": m["conn"], "pid": os.Getpid()})
			time.Sleep(time.Second)
			out.Encode(map[string]any{"type": "inbox", "conn": m["conn"], "rev": m["conn"], "stale": true, "sessions": []any{}})
		}
		os.Exit(0)
	}
	g := newV2Gateway(t)
	binary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	g.v2.command = func(ctx context.Context) *exec.Cmd {
		cmd := exec.CommandContext(ctx, binary, "-test.run=^TestV2DelayedInbox$")
		cmd.Env = []string{"HERDR_QA_LATE_INBOX=1", "GORACE=atexit_sleep_ms=0"}
		return cmd
	}
	first := dialLive(t, g, "v2")
	pid := readV2(t, first, "welcome")["pid"]
	// Replace the first controller while its worker is still taking the
	// snapshot. The delayed inbox for the old connection must be discarded.
	second := dialLive(t, g, "v2")
	if readV2(t, second, "welcome")["pid"] != pid {
		t.Fatal("replaced worker on reconnect")
	}
	if m := readV2(t, second, "inbox"); m["rev"] != float64(2) || m["stale"] != true {
		t.Fatal(m)
	}
	g.owner.Lock()
	w := g.owner.v2.worker
	w.stopLocked()
	g.owner.Unlock()
	reapedV2(t, w, pid)
	third := dialLive(t, g, "v2")
	if readV2(t, third, "welcome")["pid"] == pid {
		t.Fatal("old worker after restart")
	}
	if m := readV2(t, third, "inbox"); m["rev"] != float64(3) || m["stale"] != true {
		t.Fatal(m)
	}
}
