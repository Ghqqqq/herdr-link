package main

import (
	"context"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"slices"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/coder/websocket"
	"tailscale.com/client/local"
	"tailscale.com/net/netns"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
	"tailscale.com/types/logger"
)

const (
	maxText    = 2 << 20
	maxCommand = 100 << 10
	maxChunk   = (128 << 10) + 128 // initial HL1 line and first browser piece
	// Keep eight main slots free of page traffic. Even a Mac using all
	// 31 of its tunnels leaves one of the 32 shared tunnels for another.
	maxMains     = 8
	maxPerParent = 31
	maxChildren  = 32
	maxHandles   = maxMains + maxChildren
)

var tailnet = netip.MustParsePrefix("100.64.0.0/10")
var denied = errors.New("invalid overlay destination")

type node struct {
	id     uint64
	server *tsnet.Server
	client *local.Client
	store  *vault
}
type snapshot struct {
	State string `json:"state"`
	Login string `json:"login,omitempty"`
	ID    string `json:"id,omitempty"`
}

func start(dir string, key []byte) uint64 {
	// Called only on the Swift owner's serial lifecycle queue.
	if current() != nil {
		return 0
	}
	store, err := openVault(dir, key)
	if err != nil {
		return 0
	}
	netns.SetEnabled(false)
	log.SetOutput(io.Discard)
	for _, k := range []string{"TS_AUTHKEY", "TS_AUTH_KEY", "TS_CLIENT_SECRET", "TS_ID_TOKEN", "TS_AUDIENCE", "TS_CLIENT_ID", "TSNET_FORCE_LOGIN"} {
		_ = os.Unsetenv(k)
	}
	server := &tsnet.Server{Dir: dir, Store: store, Hostname: "herdr-link-phone", ControlURL: "https://controlplane.tailscale.com",
		Logf: logger.Discard, UserLogf: logger.Discard}
	c, err := server.LocalClient()
	if err != nil || !server.Sys().IsNetstack() {
		server.Close()
		return 0
	}
	return register(&node{server: server, client: c, store: store})
}

func (n *node) status() snapshot {
	failed := snapshot{State: "failed"}
	if n == nil || !n.store.healthy() {
		return failed
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	st, err := n.client.StatusWithoutPeers(ctx)
	if err != nil || st.TUN {
		return failed
	}
	if st.BackendState == "NeedsLogin" {
		if st.HaveNodeKey {
			return snapshot{State: "expired", Login: st.AuthURL}
		}
		return snapshot{State: "signedOut", Login: st.AuthURL}
	}
	if st.BackendState == "NeedsMachineAuth" {
		return snapshot{State: "approval"}
	}
	if st.BackendState == "Stopped" {
		return failed
	}
	if st.BackendState != "Running" || st.Self == nil {
		return snapshot{State: "starting"}
	}
	p := st.Self
	if p.Expired || (p.KeyExpiry != nil && !p.KeyExpiry.IsZero() && time.Now().After(*p.KeyExpiry)) {
		return snapshot{State: "expired"}
	}
	if p.UserID == 0 || p.ID == "" || p.IsTagged() || p.ShareeNode || p.AltSharerUserID != 0 {
		return failed
	}
	return snapshot{State: "running", ID: string(p.ID)}
}

// Server.Dial may use a kernel socket for an unknown peer. The inner
// transport must always go to one exact peer through the userspace stack.
func (n *node) dial(ctx context.Context, addr netip.AddrPort, expected tailcfg.StableNodeID) (net.Conn, tailcfg.StableNodeID, error) {
	ip := addr.Addr()
	if !tailnet.Contains(ip) || !n.store.healthy() {
		return nil, "", denied
	}
	st, err := n.client.StatusWithoutPeers(ctx)
	if err != nil || st.TUN || st.BackendState != "Running" || st.Self == nil || st.Self.UserID == 0 || st.Self.ID == "" ||
		st.Self.Expired || st.Self.IsTagged() || st.Self.ShareeNode || st.Self.AltSharerUserID != 0 ||
		(st.Self.KeyExpiry != nil && !st.Self.KeyExpiry.IsZero() && time.Now().After(*st.Self.KeyExpiry)) {
		return nil, "", denied
	}
	who, err := n.client.WhoIs(ctx, ip.String())
	if err != nil || who == nil || who.Node == nil || who.UserProfile == nil {
		return nil, "", denied
	}
	p := who.Node
	if p.User != st.Self.UserID || who.UserProfile.ID != p.User || p.Sharer != 0 || len(p.Tags) != 0 ||
		p.Expired || (!p.KeyExpiry.IsZero() && time.Now().After(p.KeyExpiry)) || p.StableID == "" ||
		(expected != "" && p.StableID != expected) || !slices.Contains(p.Addresses, netip.PrefixFrom(ip, 32)) {
		return nil, "", denied
	}
	d, ok := n.server.Sys().Dialer.GetOK()
	if !ok || d.NetstackDialTCP == nil || d.UseNetstackForIP == nil || !d.UseNetstackForIP(ip) {
		return nil, "", denied
	}
	c, err := d.NetstackDialTCP(ctx, addr)
	return c, p.StableID, err
}

type halfConn interface {
	net.Conn
	CloseWrite() error
}

// Abort an in-progress upgrade or a live TCP connection before returning
// from HLClose. The WebSocket library may also close its underlying transport.
type upgradeConn struct {
	net.Conn
	once sync.Once
}

func (u *upgradeConn) Close() (err error) {
	u.once.Do(func() { err = u.Conn.Close() })
	return err
}

type channel struct {
	n                  *node
	parent             uint64
	ctx                context.Context
	cancel             context.CancelFunc
	mu, reader, writer sync.Mutex
	opening            bool
	live               *websocket.Conn
	upgrade            *upgradeConn
	stream             halfConn
	ip                 netip.Addr
	peer               tailcfg.StableNodeID
}

// One registry, never a Go pointer in Swift. Handles are not reused. Closing
// a WebSocket also invalidates every dial and spare belonging to its lease.
var registry = struct {
	sync.Mutex
	serial  uint64
	owner   *node
	handles map[uint64]*channel
}{handles: make(map[uint64]*channel)}

func current() *node { registry.Lock(); defer registry.Unlock(); return registry.owner }
func register(n *node) uint64 {
	registry.Lock()
	defer registry.Unlock()
	registry.serial++
	n.id = registry.serial
	registry.owner = n
	return n.id
}
func reserve(owner, parent uint64) uint64 {
	registry.Lock()
	defer registry.Unlock()
	n := registry.owner
	if n == nil || n.id != owner || len(registry.handles) >= maxHandles {
		return 0
	}
	mains, siblings := 0, 0
	for _, c := range registry.handles {
		if c.parent == 0 {
			mains++
		} else if c.parent == parent {
			siblings++
		}
	}
	c := &channel{n: n, parent: parent}
	if parent == 0 {
		if mains >= maxMains {
			return 0
		}
	} else {
		ws := registry.handles[parent]
		if ws == nil || ws.parent != 0 || siblings >= maxPerParent || len(registry.handles)-mains >= maxChildren {
			return 0
		}
		ws.mu.Lock()
		open := ws.live != nil
		c.ip, c.peer = ws.ip, ws.peer
		ws.mu.Unlock()
		if !open || c.peer == "" || !tailnet.Contains(c.ip) {
			return 0
		}
	}
	c.ctx, c.cancel = context.WithCancel(context.Background())
	registry.serial++
	registry.handles[registry.serial] = c
	return registry.serial
}
func get(id uint64) *channel { registry.Lock(); defer registry.Unlock(); return registry.handles[id] }
func release(id uint64) {
	if id == 0 {
		return
	}
	registry.Lock()
	var retired []*channel
	for k, c := range registry.handles {
		if k == id || c.parent == id {
			delete(registry.handles, k)
			retired = append(retired, c)
		}
	}
	registry.Unlock()
	for _, c := range retired {
		c.close()
	}
}
func stop(owner uint64, logout bool) bool {
	registry.Lock()
	n := registry.owner
	if n == nil || n.id != owner {
		registry.Unlock()
		return false
	}
	registry.owner = nil
	handles := registry.handles
	registry.handles = make(map[uint64]*channel)
	registry.Unlock()
	for _, c := range handles {
		c.close()
	}
	ok := true
	if logout {
		ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
		ok = n.client.Logout(ctx) == nil
		cancel()
	}
	n.server.Close()
	return ok
}
func (c *channel) close() {
	c.cancel()
	c.mu.Lock()
	ws, raw, upgrade := c.live, c.stream, c.upgrade
	c.live, c.stream, c.upgrade = nil, nil, nil
	c.mu.Unlock()
	if upgrade != nil {
		upgrade.Close()
	}
	if ws != nil {
		go ws.CloseNow()
	}
	if raw != nil {
		raw.Close()
	}
}

func (c *channel) open(ip netip.Addr, port uint16) int {
	if !tailnet.Contains(ip) {
		return -1
	}
	c.mu.Lock()
	if c.opening || c.ctx.Err() != nil {
		c.mu.Unlock()
		return -1
	}
	c.opening = true
	c.mu.Unlock()
	ctx, cancel := context.WithTimeout(c.ctx, 10*time.Second)
	defer cancel()
	address := netip.AddrPortFrom(ip, port)
	if c.parent != 0 {
		if c.ip != ip || port < 1024 {
			return -1
		}
		conn, _, err := c.n.dial(ctx, address, c.peer)
		if err != nil {
			return -2
		}
		raw, ok := conn.(halfConn)
		c.mu.Lock()
		defer c.mu.Unlock()
		if !ok || c.ctx.Err() != nil {
			conn.Close()
			return -2
		}
		c.stream = raw
		return 0
	}
	if port != 80 {
		return -1
	}
	var peer tailcfg.StableNodeID
	tr := &http.Transport{DisableCompression: true, DialContext: func(ctx context.Context, network, target string) (net.Conn, error) {
		if network != "tcp" || target != address.String() {
			return nil, denied
		}
		// The transport can run the dial in a separate goroutine.
		call, stop := context.WithCancel(ctx)
		defer stop()
		off := context.AfterFunc(c.ctx, stop)
		defer off()
		call, timeout := context.WithTimeout(call, 9*time.Second)
		defer timeout()
		conn, id, err := c.n.dial(call, address, "")
		if err != nil {
			return nil, err
		}
		u := &upgradeConn{Conn: conn}
		c.mu.Lock()
		defer c.mu.Unlock()
		if c.ctx.Err() != nil || c.upgrade != nil {
			u.Close()
			return nil, denied
		}
		c.upgrade = u
		peer = id
		return u, nil
	}}
	client := &http.Client{Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	ws, r, err := websocket.Dial(ctx, "ws://"+ip.String()+"/v2/live", &websocket.DialOptions{HTTPClient: client,
		HTTPHeader: http.Header{"X-Herdr-Client": {"ios-v2"}, "Cache-Control": {"no-store"}}})
	if err != nil {
		tr.CloseIdleConnections()
		if r != nil {
			if r.Body != nil {
				r.Body.Close()
			}
			return r.StatusCode
		}
		return -2
	}
	ws.SetReadLimit(maxText)
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.ctx.Err() != nil || peer == "" {
		go ws.CloseNow()
		return -2
	}
	c.ip, c.peer, c.live = ip, peer, ws
	return 0
}
func (c *channel) pair() (*websocket.Conn, halfConn) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.live, c.stream
}
func (c *channel) read(b []byte) int {
	if !c.reader.TryLock() {
		return -1
	}
	defer c.reader.Unlock()
	ws, raw := c.pair()
	if ws != nil {
		typ, p, err := ws.Read(c.ctx)
		if err != nil || typ != websocket.MessageText || !utf8.Valid(p) || len(p) > len(b) {
			return -2
		}
		return copy(b, p)
	}
	if raw == nil || len(b) > maxChunk {
		return -1
	}
	n, err := raw.Read(b)
	if n > 0 {
		return n
	}
	if errors.Is(err, io.EOF) {
		return 0
	}
	return -2
}
func (c *channel) write(b []byte, fin bool) int {
	if !c.writer.TryLock() {
		return -1
	}
	defer c.writer.Unlock()
	ws, raw := c.pair()
	if ws != nil {
		if fin || len(b) == 0 || len(b) > maxCommand || !utf8.Valid(b) {
			return -1
		}
		ctx, cancel := context.WithTimeout(c.ctx, 15*time.Second)
		defer cancel()
		if ws.Write(ctx, websocket.MessageText, b) != nil {
			return -2
		}
		return 0
	}
	if raw == nil || len(b) > maxChunk {
		return -1
	}
	if raw.SetWriteDeadline(time.Now().Add(30*time.Second)) != nil {
		return -2
	}
	if len(b) > 0 {
		if n, err := raw.Write(b); err != nil || n != len(b) {
			return -2
		}
	}
	if fin && raw.CloseWrite() != nil {
		return -2
	}
	return 0
}
