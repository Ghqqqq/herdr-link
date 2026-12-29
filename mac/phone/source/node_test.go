package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"golang.org/x/sys/unix"
	"tailscale.com/client/tailscale/apitype"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
	"tailscale.com/types/views"
)

const (
	mainAddr   = "100.64.0.7:1234"
	secondAddr = "100.64.0.8:4567"
	otherAddr  = "100.64.0.9:5678"
)

type testNodes struct {
	status *ipnstate.Status
	who    map[string]*apitype.WhoIsResponse
	onWho  func(context.Context, string)
}

func newTestNodes() *testNodes {
	a := &testNodes{status: v2Snapshot(), who: make(map[string]*apitype.WhoIsResponse)}
	for addr, id := range map[string]string{secondAddr: "nSecond", otherAddr: "nOther"} {
		a.status.Peer[key.NewNode().Public()] = &ipnstate.PeerStatus{
			ID: tailcfg.StableNodeID(id), OS: "iPhoneOS", UserID: 42, HostName: id + "-name", Online: true,
			TailscaleIPs: []netip.Addr{remoteIP(addr)},
		}
	}
	for _, p := range a.status.Peer {
		ip := p.TailscaleIPs[0]
		a.who[ip.String()] = &apitype.WhoIsResponse{
			Node: &tailcfg.Node{StableID: p.ID, User: 42, Addresses: []netip.Prefix{netip.PrefixFrom(ip, ip.BitLen())},
				Hostinfo: (&tailcfg.Hostinfo{OS: "ioS"}).View()},
			UserProfile: &tailcfg.UserProfile{ID: 42},
		}
	}
	return a
}

func (a *testNodes) Status(context.Context) (*ipnstate.Status, error) {
	return a.status, nil
}

func (a *testNodes) WhoIs(ctx context.Context, remote string) (*apitype.WhoIsResponse, error) {
	if a.onWho != nil {
		a.onWho(ctx, remote)
	}
	if ip := remoteIP(remote); ip.IsValid() {
		remote = ip.String()
	}
	who := a.who[remote]
	if who == nil {
		return nil, errors.New("synthetic lookup detail")
	}
	return who, nil
}

// Keep a tiny ledger in the fake worker. Restarting it, forwarding a private
// request or opening two controllers would lose or duplicate an effect.
func TestNodeWorker(t *testing.T) {
	if os.Getenv("TEST_NODE_WORKER") == "" {
		return
	}
	if os.Getenv("HERDR_LINK_PHONE") != fileDevice(permission{Owner: 42, Device: "iphone"}) {
		os.Exit(4)
	}
	scan := bufio.NewScanner(os.Stdin)
	emit := json.NewEncoder(os.Stdout).Encode
	var current float64
	ledger := map[string]string{}
	for scan.Scan() {
		var m map[string]any
		if json.Unmarshal(scan.Bytes(), &m) != nil {
			os.Exit(1)
		}
		conn := m["conn"].(float64)
		kind := m["type"].(string)
		if kind == "conn.open" {
			if current != 0 {
				os.Exit(2)
			}
			current = conn
			for _, reply := range []string{"node.allowed", "node.error", "node.future"} {
				emit(map[string]any{"type": reply, "conn": conn})
			}
			m["type"], m["features"] = "welcome", []string{"node.allow", "feed", "node.allow"}
			m["epoch"] = os.Getpid()
			emit(m)
			continue
		}
		if current != conn || strings.HasPrefix(kind, "node.") {
			os.Exit(3)
		}
		switch kind {
		case "conn.close":
			current = 0
		case "ping":
			m["type"] = "pong"
			emit(m)
		case "file.put":
			dir := os.Getenv("TEST_PUT_DIR")
			var st unix.Stat_t
			if unix.Stat(dir, &st) != nil {
				os.Exit(5)
			}
			m["type"], m["dir"], m["dev"], m["ino"] = "file.ready", dir, st.Dev, st.Ino
			emit(m)
		case "send", "stop", "outcome":
			nonce, _ := m["nonce"].(string)
			if kind == "outcome" {
				nonce = m["nonces"].([]any)[0].(string)
			}
			status := ledger[nonce]
			if status == "" && kind != "outcome" {
				ledger[nonce] = "delivered"
				if kind == "stop" {
					ledger[nonce] = "unknown"
				}
				status = "pending"
			}
			emit(map[string]any{"conn": conn, "type": "result", "nonce": nonce, "status": status, "effects": len(ledger)})
		}
	}
	os.Exit(0)
}

func nodeGateway(t *testing.T, a *testNodes) *browserGateway {
	t.Helper()
	g := newV2Gateway(t)
	g.owner.state(a.status, g.owner.root)
	g.nodes = a
	g.check = func(ctx context.Context, remote string) (string, nodeAccess) {
		return g.owner.verifyNode(ctx, a, remote)
	}
	g.v2.command = func(ctx context.Context) *exec.Cmd {
		cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestNodeWorker$")
		cmd.Env = []string{"TEST_NODE_WORKER=1", "TEST_PUT_DIR=" + g.owner.root, "GORACE=atexit_sleep_ms=0"}
		return cmd
	}
	return g
}

func openNode(t *testing.T, g *browserGateway, remote string) (*websocket.Conn, map[string]any) {
	t.Helper()
	c := dialLiveFrom(t, g, "v2", remote)
	w := readV2(t, c, "welcome")
	want := []any{"feed", "web"}
	if remote == mainAddr {
		want = append(want, "node.allow")
	}
	if !slices.Equal(w["features"].([]any), want) {
		t.Fatal("wrong welcome features or bridge identity")
	}
	return c, w
}

func nodeMessage(nonce, id string) string {
	return fmt.Sprintf(`{"type":"node.allow","nonce":%q,"stableID":%q}`, nonce, id)
}

func nodeAnswer(t *testing.T, c *websocket.Conn, nonce, id, code string) {
	t.Helper()
	kind, size := "node.allowed", 3
	if code != "" {
		kind, size = "node.error", 4
	}
	m := readV2(t, c, kind)
	if len(m) != size || m["nonce"] != nonce || m["stableID"] != id || code != "" && m["code"] != code {
		t.Fatalf("wrong response to %s, wanted %s %s", nonce, kind, code)
	}
}

func tryNode(t *testing.T, c *websocket.Conn, nonce, id, code string) {
	t.Helper()
	sendV2(t, c, nodeMessage(nonce, id))
	nodeAnswer(t, c, nonce, id, code)
}

func resetNodeLimit(h *hub) {
	h.Lock()
	defer h.Unlock()
	h.nextNode = time.Time{}
}

func savedPermission(t *testing.T, h *hub) permission {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(h.root, "access.json"))
	var p permission
	if err != nil || json.Unmarshal(raw, &p) != nil {
		t.Fatal("missing grant")
	}
	return p
}

func TestNodeWire(t *testing.T) {
	g := nodeGateway(t, newTestNodes())
	h := g.owner
	c, _ := openNode(t, g, mainAddr)
	for _, bad := range []string{
		`{"type":"node.allow","nonce":"12345678","stableID":"nSecond","stable\u0049D":"nOther"}`,
		`{"type":"node.allow","nonce":"12345678","nonce":"12345679","stableID":"nSecond"}`,
		`{"type":"node.allow","nonce":"12345678","stableID":"nSecond","user":42}`,
		`{"type":"node.allow","nonce":"12345678","stableID":"nSecond","unknown":false}`,
		`{"type":"node.allow","nonce":"12345678","stableId":"nSecond"}`,
		`{"type":"node.allow","nonce":"12345678","stableID":1234}`,
		`{"type":"node.allow","nonce":null,"stableID":"nSecond"}`,
		`{"type":"node.allow","nonce":"12345678"}`,
		nodeMessage("short", "nSecond"), nodeMessage("1234567!", "nSecond"), nodeMessage(strings.Repeat("n", 65), "nSecond"),
		nodeMessage("abcdefgh", ""), nodeMessage("abcdefgh", "192.0.2.1"), nodeMessage("abcdefgh", "node:example"),
		nodeMessage("abcdefgh", "a b"), nodeMessage("abcdefgh", "é"), nodeMessage("abcdefgh", strings.Repeat("x", 129)),
	} {
		sendV2(t, c, bad)
		m := readV2(t, c, "error")
		if len(m) != 3 || m["code"] != "invalid" || m["message"] != "消息格式无效" {
			t.Fatal("echoed malformed request")
		}
	}
	for _, kind := range []string{"node.future", "node.allowed", "node.error"} {
		sendV2(t, c, `{"type":"`+kind+`"}`)
	}
	sendV2(t, c, `{"type":"ping"}`)
	readV2(t, c, "pong")
	tryNode(t, c, "deny_001", "iphone", "forbidden")
	tryNode(t, c, "deny_002", "host", "forbidden")
	tryNode(t, c, "case_001", "nsecond", "notVisible")
	resetNodeLimit(h)
	pending := provisionalNode(t, g, mainAddr)
	tryNode(t, c, "allow001", "nSecond", "")
	p := savedPermission(t, h)
	if p.Second != "nSecond" || p.Device != "iphone" || !p.Enabled || p.Owner != 42 {
		t.Fatal("grant missing after acknowledgement")
	}
	h.Lock()
	stale := h.canAttachLocked(pending.accessGeneration, pending.peer, true)
	h.Unlock()
	if stale {
		t.Fatal("pending upgrade survived grant")
	}
	tryNode(t, c, "allow001", "nSecond", "changed")
	tryNode(t, c, "allow001", "nOther", "changed")
	tryNode(t, c, "allow002", "nOther", "busy")
	resetNodeLimit(h)
	before := provisionalNode(t, g, mainAddr)
	tryNode(t, c, "allow003", "nSecond", "")
	if before != provisionalNode(t, g, mainAddr) {
		t.Fatal("idempotent approval invalidated the grant")
	}
	resetNodeLimit(h)
	tryNode(t, c, "allow004", "nOther", "")
	tryNode(t, c, "allow001", "nSecond", "changed")
	if savedPermission(t, h).Second != "nOther" || h.isPhoneIP(remoteIP(secondAddr).String()) {
		t.Fatal("old grant restored")
	}
	h.change(control{Action: "second.remove"})
	sendV2(t, c, `{"type":"ping"}`)
	readV2(t, c, "pong")
	v1 := dialLiveFrom(t, g, "v1", mainAddr)
	sendV2(t, v1, nodeMessage("allow005", "nSecond"))
	sendV2(t, v1, `{"type":"welcome","features":["node.allow","feed"],"extra":7}`)
	if w := readV2(t, v1, "welcome"); !slices.Equal(w["features"].([]any), []any{"feed"}) || w["extra"] != float64(7) {
		t.Fatal("v1 advertised host feature")
	}
}

func provisionalNode(t *testing.T, g *browserGateway, addr string) liveUpgrade {
	t.Helper()
	r := httptest.NewRequest("GET", "/v2/live", nil)
	r.Header.Set("X-Herdr-Client", "ios-v2")
	r.RemoteAddr = addr
	u, status := g.allowV2(r)
	if status != 0 {
		t.Fatal("authorized phone denied")
	}
	return u
}

func TestNodeSwitchAndLostAcknowledgement(t *testing.T) {
	a := newTestNodes()
	g := nodeGateway(t, a)
	h := g.owner
	// A new embedded peer can be visible to LocalAPI before the next UI poll.
	delete(h.peers, "nSecond")
	first, w := openNode(t, g, mainAddr)
	old := currentV2(t, h)
	send := `{"type":"send","id":"term_a","nonce":"send_001","text":"hello"}`
	for _, raw := range []string{send, `{"type":"stop","id":"term_a","nonce":"stop_001"}`} {
		sendV2(t, first, raw)
		if readV2(t, first, "result")["status"] != "pending" {
			t.Fatal("missing reservation")
		}
	}
	sendV2(t, first, nodeMessage("grant_01", "nSecond"))
	waitV2(t, func() bool { h.Lock(); defer h.Unlock(); return h.Second == "nSecond" })
	// The pipe has no reader for the acknowledgement. A new path must still work.
	second, resumed := openNode(t, g, secondAddr)
	if resumed["epoch"] != w["epoch"] || resumed["resumed"] != true || old.current() || old.ctx.Err() == nil || currentV2(t, h).id != old.id+1 {
		t.Fatal("wrong worker or controller after switch")
	}
	if savedPermission(t, h).Second != "nSecond" {
		t.Fatal("lost acknowledgement rolled back grant")
	}
	tryNode(t, second, "allow_22", "nOther", "forbidden")
	sendV2(t, second, send)
	if m := readV2(t, second, "result"); m["status"] != "delivered" || m["effects"] != float64(2) {
		t.Fatal("send repeated")
	}
	sendV2(t, second, `{"type":"outcome","nonces":["stop_001"]}`)
	if m := readV2(t, second, "result"); m["nonce"] != "stop_001" || m["status"] != "unknown" || m["effects"] != float64(2) {
		t.Fatal("uncertain action lost")
	}
	status := newTestNodes().status
	delete(status.Peer, key.NodePublic{})
	if v := h.state(status, h.root); !v.PhoneOnline || !v.Attached || !v.Enabled || v.Chosen != "iphone" || v.Second == nil || v.Second.Name != "nSecond-name" {
		t.Fatal("secondary required a visible primary")
	}
	sendV2(t, second, `{"type":"ping"}`)
	readV2(t, second, "pong")
	h.state(a.status, h.root)
	h.change(control{Action: "second.remove"})
	closedV2(t, second)
	if _, access := g.check(t.Context(), secondAddr); access != accessDenied {
		t.Fatal("removed peer accepted")
	}
	third, fallback := openNode(t, g, mainAddr)
	if fallback["epoch"] != w["epoch"] {
		t.Fatal("worker replaced on fallback")
	}
	sendV2(t, third, `{"type":"outcome","nonces":["send_001"]}`)
	if m := readV2(t, third, "result"); m["status"] != "delivered" || m["effects"] != float64(2) {
		t.Fatal("ledger not shared")
	}
}

func TestNodeProof(t *testing.T) {
	past := time.Now().Add(-time.Hour)
	tags := views.SliceOf([]string{"tag:example"})
	for _, tt := range []struct {
		name   string
		change func(*ipnstate.PeerStatus, *apitype.WhoIsResponse)
	}{
		{"different user", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.UserID++ }},
		{"missing user", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.UserID = 0 }},
		{"shared in", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.ShareeNode = true }},
		{"shared out", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.AltSharerUserID = 9 }},
		{"tags", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.Tags = &tags }},
		{"other OS", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.OS = "macOS" }},
		{"expired", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.Expired = true }},
		{"past key", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.KeyExpiry = &past }},
		{"no address", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) { p.TailscaleIPs = nil }},
		{"outside tailnet", func(p *ipnstate.PeerStatus, _ *apitype.WhoIsResponse) {
			p.TailscaleIPs = []netip.Addr{netip.MustParseAddr("192.0.2.1")}
		}},
		{"wrong StableID", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.StableID = "nOther" }},
		{"wrong node user", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.User++ }},
		{"wrong profile", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.UserProfile.ID++ }},
		{"missing profile", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.UserProfile = nil }},
		{"missing node", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node = nil }},
		{"node shared", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.Sharer = 8 }},
		{"node sharee", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) {
			w.Node.Hostinfo = (&tailcfg.Hostinfo{OS: "iOS", ShareeNode: true}).View()
		}},
		{"inconsistent node", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.ID = 99 }},
		{"node tagged", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.Tags = []string{"tag:test"} }},
		{"node OS", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) {
			w.Node.Hostinfo = (&tailcfg.Hostinfo{OS: "Android"}).View()
		}},
		{"node expired", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.Expired = true }},
		{"node past key", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.KeyExpiry = past }},
		{"router", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) {
			w.Node.AllowedIPs = w.Node.Addresses
			w.Node.Addresses = []netip.Prefix{netip.MustParsePrefix("100.64.0.0/24")}
		}},
		{"missing prefix", func(_ *ipnstate.PeerStatus, w *apitype.WhoIsResponse) { w.Node.Addresses = nil }},
	} {
		for addr, id := range map[string]string{mainAddr: "iphone", secondAddr: "nSecond"} {
			t.Run(id+"/"+tt.name, func(t *testing.T) {
				a := newTestNodes()
				h := fakeGateway().owner
				h.Second = "nSecond"
				h.state(a.status, t.TempDir())
				tt.change(uniquePeer(a.status, id), a.who[remoteIP(addr).String()])
				r := nodeRequest{grant: h.permission, remote: mainAddr, self: "host", candidate: "nSecond"}
				if code := r.lookup(t.Context(), a, &nodeEvidence{}); code == "" {
					t.Fatal("enrolled with insufficient evidence")
				}
				if _, access := h.verifyNode(t.Context(), a, addr); access == accessAllowed {
					t.Fatal("reconnect allowed with insufficient evidence")
				}
			})
		}
	}
	for _, test := range []string{"wrong owner", "no self", "duplicate", "no match", "lookup failed", "untrusted requester"} {
		t.Run(test, func(t *testing.T) {
			a := newTestNodes()
			r := nodeRequest{grant: permission{Device: "iphone", Owner: 42, Enabled: true}, remote: mainAddr, self: "host", candidate: "nSecond"}
			switch test {
			case "wrong owner":
				a.status.Self.UserID++
			case "no self":
				a.status.Self = nil
			case "duplicate":
				a.status.Peer[key.NewNode().Public()] = uniquePeer(a.status, r.candidate)
			case "no match":
				r.candidate = "nMissing"
			case "lookup failed":
				delete(a.who, remoteIP(secondAddr).String())
			case "untrusted requester":
				r.remote = otherAddr
			}
			if code := r.lookup(t.Context(), a, &nodeEvidence{}); code == "" {
				t.Fatal("untrusted evidence")
			}
		})
	}
}

func TestNodeDuringLookup(t *testing.T) {
	for _, action := range []string{"pause", "revoke", "replace", "owner", "peer", "generation", "socket", "storage", "ineligible", "missing"} {
		t.Run(action, func(t *testing.T) {
			a := newTestNodes()
			g := nodeGateway(t, a)
			h := g.owner
			h.Second = "nOther"
			if err := writePrivate(filepath.Join(h.root, "access.json"), h.permission); err != nil {
				t.Fatal(err)
			}
			started, release := make(chan struct{}), make(chan struct{})
			a.onWho = func(ctx context.Context, addr string) {
				if addr != remoteIP(secondAddr).String() {
					return
				}
				if deadline, ok := ctx.Deadline(); !ok || time.Until(deadline) > 5*time.Second {
					t.Error("unbounded lookup")
				}
				close(started)
				<-release
			}
			c, _ := openNode(t, g, mainAddr)
			sendV2(t, c, nodeMessage("approve1", "nSecond"))
			select {
			case <-started:
			case <-time.After(2 * time.Second):
				t.Fatal("candidate was not looked up")
			}
			resetNodeLimit(h)
			tryNode(t, c, "approve2", "nOther", "busy")
			var next *websocket.Conn
			want, code := "nOther", ""
			switch action {
			case "pause", "revoke":
				h.change(control{Action: action})
				if action == "revoke" {
					want = ""
				}
			case "replace":
				h.change(control{Action: "allow", ID: "nSecond"})
				want = ""
			case "owner":
				s := newTestNodes().status
				s.Self.UserID++
				h.state(s, h.root)
				want = ""
			case "peer":
				s := newTestNodes().status
				uniquePeer(s, "nSecond").ShareeNode = true
				h.state(s, h.root)
				h.state(a.status, h.root)
				code = "changed"
			case "generation":
				h.change(control{Action: "second.remove"})
				want, code = "", "changed"
			case "socket":
				next, _ = openNode(t, g, otherAddr)
			case "storage":
				if err := os.Chmod(h.root, 0500); err != nil {
					t.Fatal(err)
				}
				defer os.Chmod(h.root, 0700)
				code = "storage"
			case "ineligible":
				a.who[remoteIP(secondAddr).String()].Node.Sharer = 7
				code = "ineligible"
			case "missing":
				delete(a.who, remoteIP(secondAddr).String())
				code = "notVisible"
			}
			close(release)
			if code != "" {
				nodeAnswer(t, c, "approve1", "nSecond", code)
			} else {
				closedV2(t, c)
			}
			waitV2(t, func() bool { h.Lock(); defer h.Unlock(); return h.pendingNode == nil })
			p := savedPermission(t, h)
			h.Lock()
			actual := h.permission
			h.Unlock()
			if p != actual || p.Second != want || action == "pause" && p.Enabled || (action == "owner" || action == "revoke") && p != (permission{}) {
				t.Fatal("stale grant or partial commit")
			}
			if next != nil {
				sendV2(t, next, `{"type":"ping"}`)
				readV2(t, next, "pong")
			}
		})
	}
}

func TestNodeAccessRoundTrip(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "access.json")
	type legacy struct {
		Owner   tailcfg.UserID `json:"owner"`
		Device  string         `json:"device"`
		Enabled bool           `json:"enabled"`
	}
	old := legacy{42, "iphone", true}
	if err := writePrivate(path, old); err != nil {
		t.Fatal(err)
	}
	h := &hub{root: dir}
	h.permission = savedPermission(t, h)
	if h.Second != "" || h.Device != old.Device || h.Owner != old.Owner || !h.Enabled {
		t.Fatal("legacy settings changed")
	}
	a := newTestNodes()
	h.state(a.status, dir)
	if err := h.setSecondLocked("nSecond"); err != nil {
		t.Fatal(err)
	}
	if fileDevice(h.permission) != fileDevice(h.primary()) {
		t.Fatal("secondary changed file ownership")
	}
	raw, err := os.ReadFile(path)
	var compat legacy
	if err != nil || json.Unmarshal(raw, &compat) != nil || compat != old || savedPermission(t, h) != h.permission {
		t.Fatal("incompatible grant")
	}
	if st, err := os.Stat(path); err != nil || st.Mode().Perm() != 0600 {
		t.Fatal("public settings")
	}
	node := a.who[remoteIP(secondAddr).String()]
	if h.allowed(node.Node.View(), *node.UserProfile) {
		t.Fatal("secondary has SSH access")
	}
	v := h.state(a.status, dir)
	data, _ := json.Marshal(v.Second)
	if string(data) != `{"id":"nSecond","name":"nSecond-name","online":true}` || !v.PhoneOnline || h.phoneLocked().ID != "nSecond" {
		t.Fatal("secondary control or check target")
	}
	h.change(control{Action: "pause"})
	for _, addr := range []string{mainAddr, secondAddr} {
		if _, access := h.verifyNode(t.Context(), a, addr); access != accessDenied {
			t.Fatal("paused access")
		}
	}
	h.change(control{Action: "allow", ID: "iphone"})
	if savedPermission(t, h).Second != "nSecond" || !h.Enabled {
		t.Fatal("resume cleared secondary")
	}
	h.change(control{Action: "second.remove", ID: "nOther"})
	if h.Second != "nSecond" {
		t.Fatal("stale control action removed a replacement")
	}
	uniquePeer(a.status, "iphone").Online = true
	uniquePeer(a.status, "nSecond").Online = false
	v = h.state(a.status, dir)
	if !v.PhoneOnline || v.Second.Online || h.phoneLocked().ID != "iphone" {
		t.Fatal("primary presence lost")
	}
	h.change(control{Action: "second.remove"})
	data, _ = json.Marshal(h.state(a.status, dir))
	if !bytes.Contains(data, []byte(`"second":null`)) || savedPermission(t, h).Second != "" {
		t.Fatal("removal not published")
	}
}

func TestNodeInstallWindow(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	s := controlServer{install: &installWindow{ctx: ctx, cancel: cancel, phone: "iphone", second: "nSecond", domain: "example.invalid"}}
	v := update{Enabled: true, Chosen: "iphone", Second: &secondDevice{ID: "nSecond"}}
	s.syncInstall(v, "example.invalid")
	if ctx.Err() != nil {
		t.Fatal("unchanged grant closed window")
	}
	v.Second = nil
	s.syncInstall(v, "example.invalid")
	if ctx.Err() == nil {
		t.Fatal("window outlived removed secondary")
	}
}

func TestNodePeriodic(t *testing.T) {
	a := newTestNodes()
	g := nodeGateway(t, a)
	g.owner.Second = "nSecond"
	g.v2.checkEvery = 30 * time.Millisecond
	var deny atomic.Bool
	changed := newTestNodes()
	uniquePeer(changed.status, "nSecond").Expired = true
	g.check = func(ctx context.Context, remote string) (string, nodeAccess) {
		if deny.Load() {
			return g.owner.verifyNode(ctx, changed, remote)
		}
		return g.owner.verifyNode(ctx, a, remote)
	}
	c, _ := openNode(t, g, secondAddr)
	deny.Store(true)
	closedV2(t, c)
	if _, access := g.check(t.Context(), secondAddr); access != accessDenied {
		t.Fatal("expired secondary reconnected")
	}
}

// No ports are bound. The phone's tunnel and spare both use in-memory pipes.
type nodeListener struct {
	in     chan net.Conn
	closed chan struct{}
}

func (l *nodeListener) Addr() net.Addr { return &net.TCPAddr{IP: net.IPv4(192, 0, 2, 1), Port: 4321} }
func (l *nodeListener) Close() error   { close(l.closed); return nil }
func (l *nodeListener) Accept() (net.Conn, error) {
	select {
	case conn := <-l.in:
		return conn, nil
	case <-l.closed:
		return nil, net.ErrClosed
	}
}

func (l *nodeListener) dial(t *testing.T, remote string) net.Conn {
	t.Helper()
	a, b := net.Pipe()
	t.Cleanup(func() { a.Close(); b.Close() })
	b.SetDeadline(time.Now().Add(3 * time.Second))
	select {
	case l.in <- phonePipe{a, net.TCPAddrFromAddrPort(netip.MustParseAddrPort(remote))}:
	case <-time.After(2 * time.Second):
		t.Fatal("tunnel listener unavailable")
	}
	return b
}

func TestNodeInterleavedControllers(t *testing.T) {
	a := newTestNodes()
	g := nodeGateway(t, a)
	h := g.owner
	dir, err := filepath.EvalSymlinks(h.root)
	if err != nil {
		t.Fatal(err)
	}
	h.root = dir
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	h.Second = "nSecond"
	l := &nodeListener{in: make(chan net.Conn), closed: make(chan struct{})}
	g.openPreview = func() (net.Listener, error) { return l, nil }
	var checked atomic.Int32
	g.webPorts.list = func(bool) (map[int]bool, error) { checked.Add(1); return map[int]bool{2345: true}, nil }
	first, _ := openNode(t, g, mainAddr)
	old := currentV2(t, h)
	sendV2(t, first, `{"type":"web.open","nonce":"lease_01"}`)
	ticket := readV2(t, first, "web.ready")["ticket"].(string)
	for _, addr := range []string{secondAddr, mainAddr} {
		conn := l.dial(t, addr)
		fmt.Fprintf(conn, "HL1 %s 2345\n", ticket)
		checkWebStatus(t, conn, '-')
		if (addr == secondAddr) != (checked.Load() == 0) {
			t.Fatal("tunnel accepted the wrong peer")
		}
	}
	spare := l.dial(t, mainAddr)
	if _, err := io.WriteString(spare, "H"); err != nil {
		t.Fatal(err)
	}
	sendV2(t, first, `{"type":"file.put","nonce":"upload_1","name":"a","kind":"image/jpeg","size":2}`)
	token := readV2(t, first, "file.ready")["token"].(string)
	upload := l.dial(t, mainAddr)
	fmt.Fprintf(upload, "HL1 %s put:%s\na", ticket, token)
	checkWebStatus(t, upload, '+')
	sendV2(t, first, `{"type":"file.put","nonce":"upload_2","name":"b","kind":"image/jpeg","size":2}`)
	readV2(t, first, "file.ready")
	h.Lock()
	var lease *webLease
	for _, p := range old.puts {
		lease = p.lease
	}
	h.Unlock()
	if lease == nil {
		t.Fatal("no upload reservation")
	}

	// Stall a previously authorised upgrade while another peer takes over.
	u := provisionalNode(t, g, mainAddr)
	started, release := make(chan struct{}), make(chan struct{})
	a.onWho = func(_ context.Context, addr string) {
		if addr == mainAddr {
			close(started)
			<-release
		}
	}
	staleCtx, stop := context.WithCancel(t.Context())
	defer stop()
	stale := &live2Conn{ctx: staleCtx, cancel: stop}
	done := make(chan bool, 1)
	go func() { done <- g.attachV2(stale, mainAddr, u) }()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		t.Fatal("upgrade stalled")
	}
	second, _ := openNode(t, g, secondAddr)
	close(release)
	if <-done || old.current() || lease.current() || currentV2(t, h).peer != "nSecond" {
		t.Fatal("stale controller took over")
	}
	h.Lock()
	remaining := len(old.puts)
	h.Unlock()
	if remaining != 0 {
		t.Fatal("old upload still reserved")
	}
	select {
	case <-lease.drained:
	default:
		t.Fatal("old tunnels survived new lease")
	}
	expectWebClosed(t, spare)
	expectWebClosed(t, upload)
	if files, err := os.ReadDir(dir); err != nil || len(files) != 0 {
		t.Fatal("old upload survived takeover")
	}
	closedV2(t, first)
	sendV2(t, second, `{"type":"ping"}`)
	readV2(t, second, "pong")
}

func TestNodePreviewPeer(t *testing.T) {
	g := nodeGateway(t, newTestNodes())
	g.owner.Second = "nSecond"
	target, _ := url.Parse("http://127.0.0.1:1234")
	handler := previewHandler(t.Context(), g, func() bool { return true }, "nSecond", target, "192.0.2.1:4321", "ticket", false, previewTransport(target))
	for addr, want := range map[string]int{mainAddr: http.StatusForbidden, secondAddr: http.StatusMethodNotAllowed} {
		r := httptest.NewRequest("POST", "/", nil)
		r.Host, r.RemoteAddr = "192.0.2.1:4321", addr
		r.AddCookie(&http.Cookie{Name: previewCookie, Value: "ticket"})
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, r)
		if rec.Code != want {
			t.Fatal("preview cookie crossed peer boundary")
		}
	}
}
