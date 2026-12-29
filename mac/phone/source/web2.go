package main

import (
	"bufio"
	"cmp"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

var (
	webSessionID = regexp.MustCompile(`^term_[A-Za-z0-9_-]{1,96}$`)
	webNonce     = regexp.MustCompile(`^[A-Za-z0-9_-]{1,96}$`)
)

func welcomeFeatures(m live2Message, web, primary bool) {
	var features []json.RawMessage
	if raw, ok := m["features"]; ok && json.Unmarshal(raw, &features) != nil {
		delete(m, "features")
	}
	out := features[:0]
	for _, raw := range features {
		var feature string
		_ = json.Unmarshal(raw, &feature)
		if feature == "node.allow" {
			continue
		}
		if feature == "web" {
			web = false
		}
		out = append(out, raw)
	}
	if web {
		out = append(out, json.RawMessage(`"web"`))
	}
	if primary {
		out = append(out, json.RawMessage(`"node.allow"`))
	}
	if out != nil {
		m["features"], _ = json.Marshal(out)
	}
}

func (c *live2Conn) sendWeb(kind string, reply map[string]any) {
	reply["type"] = kind
	raw, _ := json.Marshal(reply)
	c.send(kind, raw)
}

// decodeLive2 has already rejected duplicate keys, including escaped ones.
// Ignore extension fields but never accept a mis-cased or misplaced web field.
func (c *live2Conn) handleWeb(g *browserGateway, l *webLease, kind string, m live2Message, size int) (*webLease, bool) {
	switch kind {
	case "web.open", "web.close", "web.watch", "web.file":
	default:
		return l, true
	}
	if size > 16<<10 || (kind != "web.file" && size > 1024) {
		return l, false
	}
	var nonce, id, path string
	var on bool
	for key, raw := range m {
		switch key {
		case "type":
		case "nonce":
			if kind != "web.open" && kind != "web.file" || json.Unmarshal(raw, &nonce) != nil {
				return l, false
			}
		case "id":
			if kind != "web.file" || json.Unmarshal(raw, &id) != nil {
				return l, false
			}
		case "path":
			if kind != "web.file" || json.Unmarshal(raw, &path) != nil {
				return l, false
			}
		case "on":
			if kind != "web.watch" || string(raw) != "true" && string(raw) != "false" {
				return l, false
			}
			on = string(raw) == "true"
		default:
			for _, field := range []string{"type", "nonce", "id", "path", "on"} {
				if strings.EqualFold(field, key) {
					return l, false
				}
			}
		}
	}
	switch kind {
	case "web.open":
		if !webNonce.MatchString(nonce) {
			return l, false
		}
		l.close()
		return g.startWeb(c, nonce), true
	case "web.close":
		l.close()
		return nil, true
	case "web.watch":
		if m["on"] == nil {
			return l, false
		}
		if l != nil {
			l.watchPorts(on)
		}
	case "web.file":
		if !webNonce.MatchString(nonce) || !webSessionID.MatchString(id) ||
			path == "" || len(path) > 4096 || strings.ContainsAny(path, "\x00\r\n") {
			return l, false
		}
		if l != nil {
			select {
			case l.lookups <- struct{}{}:
				go l.prepareFile(nonce, id, path)
				return l, true
			default:
			}
		}
		c.sendWeb("web.file.error", map[string]any{"nonce": nonce, "reason": "failed"})
	}
	return l, true
}

type webLease struct {
	g              *browserGateway
	c              *live2Conn
	ctx            context.Context
	cancel         context.CancelFunc
	listener       net.Listener
	port           int
	ticket         string
	slots, lookups chan struct{}
	drained        chan struct{}
	once           sync.Once
	mu             sync.Mutex
	files          []*webFile
	stopWatch      context.CancelFunc
}

func webKey(n int) string {
	key := make([]byte, n)
	rand.Read(key)
	return hex.EncodeToString(key)
}

func (g *browserGateway) startWeb(c *live2Conn, nonce string) *webLease {
	fail := func() *webLease {
		c.sendWeb("web.error", map[string]any{"nonce": nonce, "message": "无法在私网建立连接，请检查 Mac 连接"})
		return nil
	}
	if g.openPreview == nil || !c.current() {
		return fail()
	}
	ln, err := g.openPreview()
	if err != nil {
		return fail()
	}
	_, p, err := net.SplitHostPort(ln.Addr().String())
	port, e := strconv.Atoi(p)
	if err != nil || e != nil || port < 1024 || port > 65535 {
		ln.Close()
		return fail()
	}
	ctx, cancel := context.WithCancel(c.ctx)
	l := &webLease{g: g, c: c, ctx: ctx, cancel: cancel, listener: ln, ticket: webKey(24), port: port,
		slots: make(chan struct{}, 128), lookups: make(chan struct{}, 16), drained: make(chan struct{})}
	context.AfterFunc(ctx, l.close)
	go l.accept()
	// A replacement lease need not wait for the first lookup to finish.
	c.startWebHosts(g.previewHost)
	go func() {
		select {
		case <-ctx.Done():
			return
		case <-c.hostsReady:
		}
		if ctx.Err() == nil {
			c.sendWeb("web.ready", map[string]any{"nonce": nonce, "ticket": l.ticket, "port": port, "hosts": c.hostNames})
		}
	}()
	return l
}

// Only the command reader starts discovery. A slow scutil must not hold up later commands.
func (c *live2Conn) startWebHosts(tailnet string) {
	if c.hostsReady != nil {
		return
	}
	c.hostsReady = make(chan struct{})
	go func() {
		c.hostNames = webHosts(c.ctx, tailnet)
		close(c.hostsReady)
	}()
}

func webHosts(ctx context.Context, tailnet string) []string {
	hosts := []string{}
	add := func(s string) {
		s = strings.TrimSuffix(strings.TrimSpace(s), ".")
		if s == "" || len(hosts) >= 16 || strings.EqualFold(s, tailnet) ||
			strings.ContainsAny(s, " \r\n\t/\\:@") || slices.ContainsFunc(hosts, func(h string) bool { return strings.EqualFold(h, s) }) {
			return
		}
		if ip, err := netip.ParseAddr(s); err == nil && (!ip.Is4() || !ip.IsPrivate()) {
			return
		}
		hosts = append(hosts, s)
	}
	call, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	if name, err := exec.CommandContext(call, "/usr/sbin/scutil", "--get", "LocalHostName").Output(); err == nil && len(name) != 0 {
		add(strings.TrimSpace(string(name)) + ".local")
	}
	name, _ := os.Hostname()
	add(name)
	ifaces, _ := net.Interfaces()
	for _, iface := range ifaces {
		if iface.Flags&net.FlagUp == 0 || iface.Flags&net.FlagLoopback != 0 {
			continue
		}
		addrs, _ := iface.Addrs()
		for _, addr := range addrs {
			if p, err := netip.ParsePrefix(addr.String()); err == nil && p.Addr().Is4() && p.Addr().IsPrivate() {
				add(p.Addr().String())
			}
		}
	}
	return hosts
}

func (l *webLease) close() {
	if l == nil {
		return
	}
	l.once.Do(func() {
		l.cancel() // also interrupts both ends of every copy and any pending lookups
		l.listener.Close()
		<-l.drained
		l.mu.Lock()
		defer l.mu.Unlock()
		for _, f := range l.files {
			f.root.Close()
		}
		l.files = nil
	})
}

func (l *webLease) accept() {
	var tunnels sync.WaitGroup
	defer close(l.drained)
	defer tunnels.Wait()
	defer l.cancel()
	for {
		conn, err := l.listener.Accept()
		if err != nil {
			return
		}
		if tcp, ok := conn.(*net.TCPConn); ok {
			tcp.SetNoDelay(true)
		}
		// The phone may keep a connection ready before it knows the port.
		conn.SetReadDeadline(time.Now().Add(cmp.Or(l.g.webWait, 60*time.Second)))
		select {
		case l.slots <- struct{}{}:
			tunnels.Go(func() { l.tunnel(conn) })
		default:
			webRefuse(conn)
			conn.Close()
		}
	}
}

func webRefuse(conn net.Conn) {
	conn.SetWriteDeadline(time.Now().Add(time.Second))
	conn.Write([]byte("-"))
}

func (l *webLease) current() bool {
	return l.ctx.Err() == nil && l.c.current()
}

func (l *webLease) tunnel(phone net.Conn) {
	defer func() { <-l.slots }()
	defer phone.Close()
	stop := context.AfterFunc(l.ctx, func() { phone.Close() })
	defer stop()

	// ReadSlice stops at the buffer limit, including LF. Both destinations
	// keep using this reader for browser bytes coalesced with the handshake.
	r := bufio.NewReaderSize(phone, 128)
	line, err := r.ReadSlice('\n')
	if err != nil {
		webRefuse(phone)
		return
	}
	phone.SetReadDeadline(time.Time{})
	header, valid := strings.CutPrefix(string(line[:len(line)-1]), "HL1 ")
	key, target, ok := strings.Cut(header, " ")
	peer := phone.RemoteAddr()
	if !valid || !ok || subtle.ConstantTimeCompare([]byte(key), []byte(l.ticket)) != 1 ||
		peer == nil || !l.current() || !l.g.checkPeer(l.ctx, peer.String(), l.c.peer) || !l.current() {
		webRefuse(phone)
		return
	}
	if token, ok := strings.CutPrefix(target, "put:"); ok {
		l.put(phone, r, token)
		return
	}
	if token, ok := strings.CutPrefix(target, "file:"); ok {
		f := l.file(token)
		if f == nil {
			webRefuse(phone)
			return
		}
		if _, err := phone.Write([]byte("+")); err == nil {
			f.serve(l.ctx, phone, r)
		}
		return
	}
	port, err := strconv.Atoi(target)
	if err != nil || strconv.Itoa(port) != target || port < 1024 || port > 65535 || !l.portAllowed(port) {
		webRefuse(phone)
		return
	}
	local := dialWeb(l.ctx, target)
	if local == nil {
		webRefuse(phone)
		return
	}
	defer local.Close()
	stopLocal := context.AfterFunc(l.ctx, func() { local.Close() })
	defer stopLocal()
	// A child could start listening during the dial. Recheck before sending
	// either the success byte or any buffered application data.
	if !l.portAllowed(port) || !l.current() {
		webRefuse(phone)
		return
	}
	if _, err := phone.Write([]byte("+")); err != nil {
		return
	}
	done := make(chan struct{})
	go func() {
		copyWeb(local, r, phone)
		close(done)
	}()
	copyWeb(phone, local, local)
	<-done
}

func dialWeb(ctx context.Context, port string) net.Conn {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	var d net.Dialer
	for _, ip := range []string{"127.0.0.1", "::1"} {
		if c, err := d.DialContext(ctx, "tcp", net.JoinHostPort(ip, port)); err == nil {
			c.(*net.TCPConn).SetNoDelay(true)
			return c
		}
	}
	return nil
}

func copyWeb(dst net.Conn, reader io.Reader, src net.Conn) {
	_, err := io.Copy(dst, reader)
	if w, ok := dst.(interface{ CloseWrite() error }); err == nil && ok && w.CloseWrite() == nil {
		return
	}
	// A failed direction must not strand a blocked read on the other side.
	dst.Close()
	src.Close()
}

// Serialize snapshots even across rapid watch toggles or socket replacements.
type webPortSource struct {
	mu   sync.Mutex
	list func(own bool) (map[int]bool, error)
}

func (s *webPortSource) listeners(own bool) (map[int]bool, error) {
	if s.list != nil {
		return s.list(own)
	}
	return webListeningPorts(own)
}

func (l *webLease) portAllowed(port int) bool {
	own, err := l.g.webPorts.listeners(true)
	return err == nil && port != l.port && !own[port]
}

func (l *webLease) ports(ctx context.Context) []int {
	s := &l.g.webPorts
	s.mu.Lock()
	defer s.mu.Unlock()
	if ctx.Err() != nil {
		return nil
	}
	all, err := s.listeners(false)
	if err != nil {
		return nil
	}
	own, err := s.listeners(true)
	if err != nil {
		return nil
	}
	ports := []int{}
	for port := range all {
		if port >= 1024 && port <= 65535 && port != l.port && !own[port] {
			ports = append(ports, port)
		}
	}
	slices.Sort(ports)
	return ports[:min(len(ports), 64)]
}

func (l *webLease) watchPorts(on bool) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if !on && l.stopWatch != nil {
		l.stopWatch()
		l.stopWatch = nil
	}
	if !on || l.stopWatch != nil {
		return
	}
	ctx, cancel := context.WithCancel(l.ctx)
	l.stopWatch = cancel
	go func() {
		t := time.NewTicker(3 * time.Second)
		defer t.Stop()
		var last []int
		for {
			ports := l.ports(ctx)
			l.mu.Lock()
			if ctx.Err() == nil && ports != nil && (last == nil || !slices.Equal(last, ports)) {
				l.c.sendWeb("web.ports", map[string]any{"ports": ports})
				last = ports
			}
			l.mu.Unlock()
			select {
			case <-ctx.Done():
				return
			case <-t.C:
			}
		}
	}()
}
