package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/coder/websocket"
)

const (
	v2PhoneLimit = 100 << 10
	v2StdinLimit = 128 << 10
	v2MacLimit   = 2 << 20
	v2QueueLimit = 4 << 20
	v2Heartbeat  = 18 * time.Second
	v2Silence    = 8 * time.Second // the phone gives up after 12
)

type live2Config struct {
	command          func(context.Context) *exec.Cmd
	idle, checkEvery time.Duration
}

// Read the signed app's stamp once. A running host keeps its own version across a swap.
var macBuild = readMacBuild(filepath.Join(filepath.Dir(phonePath()), "..", "build.json"))

func readMacBuild(path string) json.RawMessage {
	var build struct {
		Version string `json:"version"`
		Number  int    `json:"number"`
		Source  string `json:"source"`
		Tested  bool   `json:"tested"`
	}
	data, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(data, &build) != nil || build.Version == "" || build.Number < 1 || len(build.Source) != 12 {
		return nil
	}
	raw, _ := json.Marshal(build)
	return raw
}

func bridgeCommand(ctx context.Context, home string) *exec.Cmd {
	cmd := clientCmd(ctx, home)
	cmd.Args = []string{cmd.Path, "-I", "-B", filepath.Join(filepath.Dir(phonePath()), "..", "Bridge", "worker.py")}
	return cmd
}

// Both paths use one worker for the original grant. The hub lock protects
// worker and controller transitions, including the order of all stdin messages.
// Neither pipe I/O, network I/O nor waiting for a child happens under that lock.
type live2State struct {
	worker  *bridgeWorker
	stopped bool
	starts  []time.Time
}

type bridgeWorker struct {
	h                            *hub
	identity                     permission
	ctx                          context.Context
	cancel                       context.CancelFunc
	done                         chan struct{}
	input                        chan *bridgeInput
	inputBytes                   int
	pendingRoute                 *bridgeInput
	statusUnknown, lookupUnknown bool
	current                      *live2Conn
	heard                        time.Time // last reply for the current socket
	silent                       time.Duration
	remote                       string
	peer                         string
	route                        string
	rtt                          int
	idle                         time.Duration
	timer                        *time.Timer
}

type bridgeInput struct {
	line  []byte
	event string
	// Host events survive a socket replacement. Queued phone actions do not.
	socket context.Context
}

type live2Conn struct {
	worker       *bridgeWorker
	id           uint64
	opened       time.Time
	peer, remote string
	nodes        nodeAPI
	nodeNonces   map[string]bool
	hostsReady   chan struct{}
	hostNames    []string
	ctx          context.Context
	cancel       context.CancelFunc
	out          live2Queue
	folders      map[string]webFolderRequest // guarded by worker.h
	puts         map[string]*webPut          // guarded by worker.h
}

type liveUpgrade struct {
	accessGeneration
	peer string
}

// The phone takes 403 for the end: it stops, asks the user to allow it again on
// the Mac and forgets the permission of its own node. So 403 only says that the
// owner has not allowed this device. Whatever may be different in a moment is 503.
func (h *hub) refusal(remote string, result nodeAccess) int {
	h.Lock()
	defer h.Unlock()
	if !h.Enabled || h.Owner == 0 || h.Device == "" {
		return http.StatusForbidden
	}
	ip := remoteIP(remote).String()
	if result != accessDenied || !h.online ||
		h.authorizedLocked(h.Device) && h.peers[h.Device].IP == ip || h.authorizedLocked(h.Second) && h.peers[h.Second].IP == ip {
		return http.StatusServiceUnavailable
	}
	return http.StatusForbidden
}

func (g *browserGateway) allowV2(r *http.Request) (liveUpgrade, int) {
	if r.URL.ForceQuery || len(r.Header.Values("Origin")) != 0 ||
		len(r.Header.Values("X-Herdr-Client")) != 1 || r.Header.Get("X-Herdr-Client") != "ios-v2" {
		return liveUpgrade{}, http.StatusForbidden
	}
	for _, site := range r.Header.Values("Sec-Fetch-Site") {
		if site != "" && site != "same-origin" && site != "none" {
			return liveUpgrade{}, http.StatusForbidden
		}
	}
	return g.allowLive(r, true)
}

// 0 means that the socket may open.
func (g *browserGateway) allowLive(r *http.Request, v2 bool) (liveUpgrade, int) {
	h := g.owner
	h.Lock()
	generation := h.access
	h.Unlock()
	peer, result := g.check(r.Context(), r.RemoteAddr)
	h.Lock()
	ok := result == accessAllowed && h.canAttachLocked(generation, peer, v2)
	h.Unlock()
	if !ok {
		return liveUpgrade{}, h.refusal(r.RemoteAddr, result)
	}
	return liveUpgrade{generation, peer}, 0
}

func (h *hub) canAttachLocked(generation accessGeneration, peer string, v2 bool) bool {
	return generation.policy == h.access.policy && generation.controller == h.access.controller &&
		(!v2 || !h.v2.stopped && generation.lookup == h.access.lookup) && h.authorizedLocked(peer)
}

// Close and drain the old controller outside the hub lock. Competing
// upgrades must still match the generation after the old handler exits.
func (h *hub) drainLocked(ctx context.Context, generation accessGeneration, peer string, v2 bool) bool {
	if !h.canAttachLocked(generation, peer, v2) || ctx.Err() != nil {
		return false
	}
	if done := h.controllerDone; done != nil {
		if h.webCancel != nil {
			h.webCancel()
		}
		if h.shutdown != nil {
			h.shutdown()
		}
		h.Unlock()
		select {
		case <-done:
		case <-ctx.Done():
		}
		h.Lock()
	}
	return ctx.Err() == nil && h.canAttachLocked(generation, peer, v2)
}

func (h *hub) claimLocked() {
	h.access.controller++
	h.controllerDone = make(chan struct{})
}

func (h *hub) releaseLocked() {
	close(h.controllerDone)
	h.controllerDone = nil
}

// Fence upgrades still in progress, even when access is immediately restored.
func (h *hub) invalidateAccessLocked() {
	h.access.policy++
	if w := h.v2.worker; w != nil {
		w.stopLocked()
	}
}

func (w *bridgeWorker) stopLocked() {
	w.cancel()
	if w.timer != nil {
		w.timer.Stop()
	}
	if w.current != nil {
		w.current.cancel()
	}
}

func (h *hub) shutdownV2() {
	h.Lock()
	h.v2.stopped = true
	h.invalidateAccessLocked()
	w := h.v2.worker
	h.Unlock()
	if w != nil {
		<-w.done
	}
}

func (g *browserGateway) startWorkerLocked() *bridgeWorker {
	h := g.owner
	// A missing or crashing worker must not turn a reconnect loop into a fork loop.
	now := time.Now()
	for len(h.v2.starts) > 0 && now.Sub(h.v2.starts[0]) >= 10*time.Second {
		h.v2.starts = h.v2.starts[1:]
	}
	if len(h.v2.starts) >= 3 || g.v2.command == nil {
		return nil
	}
	h.v2.starts = append(h.v2.starts, now)
	ctx, cancel := context.WithCancel(context.Background())
	cmd := g.v2.command(ctx)
	cmd.Env = append(cmd.Environ(), "HERDR_LINK_PHONE="+fileDevice(h.primary()))
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGHUP) }
	cmd.WaitDelay = 650 * time.Millisecond
	in, err := cmd.StdinPipe()
	if err != nil {
		cancel()
		return nil
	}
	// Own the read end so Wait can reap an exited child independently of
	// stdout, even if a descendant inadvertently inherited the write end.
	out, childOut, err := os.Pipe()
	if err != nil {
		in.Close()
		cancel()
		return nil
	}
	cmd.Stdout = childOut
	err = cmd.Start()
	childOut.Close()
	if err != nil {
		out.Close()
		in.Close()
		cancel()
		return nil
	}
	w := &bridgeWorker{h: h, identity: h.primary(), ctx: ctx, cancel: cancel,
		input: make(chan *bridgeInput, 512), done: make(chan struct{}), idle: g.v2.idle}
	if w.idle <= 0 {
		w.idle = 15 * time.Minute
	}
	h.v2.worker = w
	go w.writeInput(in)
	go w.readOutput(out)
	go w.checkAccess(g)
	go func() {
		_ = cmd.Wait()
		// WaitDelay only kills the leader. Kill any remaining terminal
		// controller in its private process group, even on an unexpected exit.
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		out.Close()
		h.Lock()
		w.stopLocked()
		h.v2.worker = nil
		close(w.done)
		h.Unlock()
	}()
	return w
}

// No socket survives an inconclusive check. The process can survive one
// such result. A good status snapshot cannot clear a failed WhoIs lookup.
func (w *bridgeWorker) unknownLocked(status bool) {
	if w.statusUnknown || w.lookupUnknown {
		w.stopLocked()
		return
	}
	w.statusUnknown, w.lookupUnknown = status, !status
	if w.current != nil {
		w.current.cancel()
	}
}

// Check the last verified endpoint even during the reconnect window. Pings,
// slow WebSocket writes and a worker stuck reading stdin cannot delay this.
func (w *bridgeWorker) checkAccess(g *browserGateway) {
	interval := g.v2.checkEvery
	if interval <= 0 {
		interval = v2Heartbeat
	}
	t := time.NewTicker(interval)
	defer t.Stop()
	for {
		select {
		case <-w.ctx.Done():
			return
		case <-t.C:
			h := w.h
			h.Lock()
			// A missing status has already closed the socket. Wait for a
			// fresh snapshot instead of treating an empty peer map as denial.
			if w.statusUnknown || w.peer != h.Device && w.peer != h.Second {
				h.Unlock()
				continue
			}
			remote, peer, generation := w.remote, w.peer, h.access
			h.Unlock()
			id, result := g.check(w.ctx, remote)
			h.Lock()
			if w.ctx.Err() == nil && generation == h.access {
				if !h.authorizedLocked(peer) || h.primary() != w.identity || result == accessAllowed && id != peer {
					result = accessDenied
				}
				if result == accessAllowed {
					w.lookupUnknown = false
				} else {
					h.access.lookup++
					if result == accessUnknown {
						w.unknownLocked(false)
					} else {
						w.stopLocked()
					}
				}
			}
			h.Unlock()
		}
	}
}

func (w *bridgeWorker) enqueueLocked(msg bridgeInput) {
	// Reserve two entries and enough bytes for the latest route and a
	// mandatory close. Phone bursts may disconnect a socket, never strand it.
	switch msg.event {
	case "conn.route":
		if pending := w.pendingRoute; pending != nil {
			w.inputBytes += len(msg.line) - len(pending.line)
			pending.line = msg.line
			return
		}
		w.pendingRoute = &msg
	case "conn.close":
		w.pendingRoute = nil
	default:
		if len(w.input) >= cap(w.input)-2 || w.inputBytes+len(msg.line) > v2QueueLimit-512 {
			if msg.event == "conn.open" {
				// Even session transitions are backed up. No controller can
				// safely attach until this unresponsive worker is replaced.
				w.stopLocked()
			} else if w.current != nil {
				w.current.cancel()
			}
			return
		}
	}
	w.inputBytes += len(msg.line)
	w.input <- &msg
}

func (w *bridgeWorker) writeInput(in io.Writer) {
	for {
		select {
		case <-w.ctx.Done():
			return
		case msg := <-w.input:
			w.h.Lock()
			w.inputBytes -= len(msg.line)
			if msg == w.pendingRoute {
				w.pendingRoute = nil
			}
			w.h.Unlock()
			if w.ctx.Err() != nil || (msg.socket != nil && msg.socket.Err() != nil) {
				continue
			}
			if _, err := in.Write(msg.line); err != nil {
				w.cancel()
				return
			}
		}
	}
}

func (w *bridgeWorker) eventLocked(kind string, id uint64) {
	event := map[string]any{"type": kind, "conn": id}
	if kind != "conn.close" {
		w.route, w.rtt = w.h.path, w.h.rtt
		event["route"], event["rtt"] = w.route, w.rtt
	}
	if kind == "conn.open" {
		event["resumed"] = w.remote != ""
	}
	line, _ := json.Marshal(event)
	w.enqueueLocked(bridgeInput{line: append(line, '\n'), event: kind})
}

// state() runs after each route probe notification. An idle worker neither
// counts as attached nor initiates probes.
func (h *hub) routeV2Locked() {
	w := h.v2.worker
	if w == nil {
		return
	}
	if w.identity != h.primary() {
		h.invalidateAccessLocked()
		return
	}
	if c := w.current; c != nil && c.currentLocked() && (w.route != h.path || w.rtt != h.rtt) {
		w.eventLocked("conn.route", c.id)
	}
}

func (w *bridgeWorker) detachLocked(c *live2Conn) {
	if w.current != c {
		return
	}
	w.current = nil
	if w.ctx.Err() != nil {
		return
	}
	// A built-in dial can have less than eight seconds left when it gets here.
	// Count only time attached, never the gaps between visits.
	if w.heard.Before(c.opened) {
		w.silent += time.Since(c.opened)
		if w.silent >= v2Silence {
			w.stopLocked()
			return
		}
	} else {
		w.silent = 0
	}
	w.eventLocked("conn.close", c.id)
	// A stopped timer may already be waiting for the hub lock.
	var timer *time.Timer
	timer = time.AfterFunc(w.idle, func() {
		w.h.Lock()
		defer w.h.Unlock()
		if w.timer == timer && w.current == nil {
			w.stopLocked()
		}
	})
	w.timer = timer
}

func (c *live2Conn) currentLocked() bool {
	w := c.worker
	h := w.h
	return c.ctx.Err() == nil && w.ctx.Err() == nil && h.v2.worker == w && w.current == c &&
		h.webSerial == c.id && h.webCancel != nil && h.webPeer == c.peer &&
		!h.v2.stopped && h.authorizedLocked(c.peer) && h.primary() == w.identity
}

func (c *live2Conn) current() bool {
	h := c.worker.h
	h.Lock()
	defer h.Unlock()
	return c.currentLocked()
}

func (g *browserGateway) attachV2(c *live2Conn, remote string, upgrade liveUpgrade) bool {
	h := g.owner
	for {
		if !g.checkPeer(c.ctx, remote, upgrade.peer) {
			return false
		}
		h.Lock()
		if !h.drainLocked(c.ctx, upgrade.accessGeneration, upgrade.peer, true) {
			h.Unlock()
			return false
		}
		w := h.v2.worker
		if w != nil && (w.ctx.Err() != nil || w.identity != h.primary()) {
			w.stopLocked()
			h.Unlock()
			select {
			case <-w.done:
				continue // Recheck the device after waiting for the previous process.
			case <-c.ctx.Done():
				return false
			}
		}
		defer h.Unlock()
		if w == nil {
			w = g.startWorkerLocked()
			if w == nil {
				return false
			}
		}
		h.claimLocked()
		if w.timer != nil {
			w.timer.Stop()
			w.timer = nil
		}
		h.webSerial++
		c.id, c.worker, c.opened = h.webSerial, w, time.Now()
		c.peer, c.remote, c.nodes = upgrade.peer, remote, g.nodes
		h.webPeer = c.peer
		h.webCancel, h.webKind = c.cancel, "ios"
		h.lastProbe = time.Time{}
		h.path, h.rtt = "", 0
		w.current = c
		w.lookupUnknown = false
		w.eventLocked("conn.open", c.id)
		w.remote, w.peer = remote, c.peer
		return true
	}
}

func (c *live2Conn) detach() {
	c.cancel()
	h := c.worker.h
	h.Lock()
	for _, p := range c.puts {
		p.takeLocked()
	}
	c.worker.detachLocked(c)
	if c.id == h.webSerial {
		h.webCancel, h.webKind, h.webPeer = nil, "", ""
		h.releaseLocked()
		if h.shutdown == nil {
			h.path, h.rtt = "", 0
		}
	}
	h.Unlock()
	h.notify()
}

func (g *browserGateway) upgradeV2(rw http.ResponseWriter, r *http.Request, generation liveUpgrade) {
	ws, err := websocket.Accept(rw, r, &websocket.AcceptOptions{CompressionMode: websocket.CompressionDisabled})
	if err != nil {
		return
	}
	defer ws.CloseNow()
	ws.SetReadLimit(v2PhoneLimit)
	ctx, cancel := context.WithTimeout(r.Context(), 8*time.Hour)
	defer cancel()
	c := &live2Conn{ctx: ctx, cancel: cancel, out: live2Queue{ready: make(chan struct{}, 1)}}
	if !g.attachV2(c, r.RemoteAddr, generation) {
		return
	}
	var readers sync.WaitGroup
	defer func() {
		cancel()
		ws.CloseNow()
		readers.Wait()
		c.detach()
	}()
	g.owner.notify()
	readers.Go(func() { c.readPhone(g, ws) })
	readers.Go(func() { c.ping(ws) })
	for c.current() {
		data := c.out.next(ctx)
		if data == nil || !c.current() {
			return
		}
		call, done := context.WithTimeout(ctx, 10*time.Second)
		err := ws.Write(call, websocket.MessageText, data)
		done()
		if err != nil {
			return
		}
	}
}

func (c *live2Conn) ping(ws *websocket.Conn) {
	t := time.NewTicker(v2Heartbeat)
	defer t.Stop()
	defer c.cancel()
	for {
		select {
		case <-c.ctx.Done():
			return
		case <-t.C:
			call, done := context.WithTimeout(c.ctx, 8*time.Second)
			err := ws.Ping(call)
			done()
			if err != nil {
				return
			}
		}
	}
}

// Read names individually. Unmarshaling directly into a map would silently
// accept the last of two equivalent keys, including escaped spellings.
type live2Message map[string]json.RawMessage

func decodeLive2(data []byte) (live2Message, string) {
	data = bytes.Trim(data, " \t\r\n")
	if len(data) == 0 || data[0] != '{' || !utf8.Valid(data) || !json.Valid(data) {
		return nil, ""
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	_, _ = dec.Token()
	m := make(live2Message)
	for dec.More() {
		token, err := dec.Token()
		key, ok := token.(string)
		if err != nil || !ok {
			return nil, ""
		}
		if _, exists := m[key]; exists {
			return m, ""
		}
		var raw json.RawMessage
		if dec.Decode(&raw) != nil {
			return nil, ""
		}
		m[key] = raw
	}
	var kind string
	_ = json.Unmarshal(m["type"], &kind)
	return m, kind
}

func plainField(name string) bool {
	for i := 0; i < len(name); i++ {
		ch := name[i]
		if ch != '_' && !(ch >= 'a' && ch <= 'z') && !(ch >= 'A' && ch <= 'Z') && !(i > 0 && ch >= '0' && ch <= '9') {
			return false
		}
	}
	return name != ""
}

func (m live2Message) encode() []byte {
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(m); err != nil {
		return nil
	}
	return b.Bytes()
}

func (c *live2Conn) readPhone(g *browserGateway, ws *websocket.Conn) {
	defer c.cancel()
	if g.openPreview != nil {
		c.startWebHosts(g.previewHost)
	}
	var web *webLease
	defer func() { web.close() }()
	var lease *previewLease
	var requestID string
	invalid := func() { c.send("error", []byte(`{"type":"error","code":"invalid","message":"消息格式无效"}`)) }
	defer func() { lease.close() }()
	for {
		typ, data, err := ws.Read(c.ctx)
		if err != nil || typ != websocket.MessageText || !c.current() {
			return
		}
		m, kind := decodeLive2(data)
		if m == nil {
			return
		}
		if kind == "" {
			invalid()
			continue
		}
		if strings.HasPrefix(kind, "conn.") || kind == "session.folder" {
			continue
		}
		if strings.HasPrefix(kind, "node.") {
			if kind == "node.allow" && !c.allowNode(m) {
				invalid()
			}
			continue
		}
		if strings.HasPrefix(kind, "file.") {
			// Only file.put comes from the phone. In particular it can
			// never report success to the worker or choose a token.
			if kind == "file.put" && !c.preparePut(web, m) {
				invalid()
			}
			continue
		}
		if strings.HasPrefix(kind, "web.") {
			var ok bool
			web, ok = c.handleWeb(g, web, kind, m, len(data))
			if !ok {
				invalid()
			}
			continue
		}
		if strings.HasPrefix(kind, "preview.") {
			if kind != "preview.open" && kind != "preview.close" {
				continue
			}
			req, ok := parseV2Preview(m, kind, len(data))
			if !ok {
				invalid()
				continue
			}
			switch kind {
			case "preview.close":
				if req.Nonce == requestID {
					lease.close()
					lease, requestID = nil, ""
				}
			case "preview.open":
				lease.close()
				var answer previewReply
				lease, answer = g.startPreview(c.ctx, c.current, c.peer, req)
				requestID = req.Nonce
				raw, _ := json.Marshal(answer)
				c.send(answer.Type, raw)
			}
			continue
		}
		delete(m, "route")
		delete(m, "rtt")
		delete(m, "resumed")
		// RawMessage copies the original values (compacting whitespace).
		// Plain ASCII keys cannot grow when re-encoded, even for inputs
		// full of Unicode line separators or HTML-sensitive characters.
		for key := range m {
			if !plainField(key) {
				delete(m, key)
			}
		}
		m["conn"] = json.RawMessage(strconv.FormatUint(c.id, 10))
		line := m.encode()
		// The stdio allowance includes the injected envelope, excluding LF.
		if len(line) == 0 || len(line)-1 > v2StdinLimit {
			return
		}
		h := c.worker.h
		h.Lock()
		if c.currentLocked() {
			c.worker.enqueueLocked(bridgeInput{line: line, socket: c.ctx})
		}
		h.Unlock()
	}
}

func (w *bridgeWorker) readOutput(out io.Reader) {
	defer w.cancel()
	scanner := bufio.NewScanner(out)
	scanner.Buffer(make([]byte, 64<<10), v2MacLimit+1)
	for scanner.Scan() && w.ctx.Err() == nil {
		m, kind := decodeLive2(scanner.Bytes())
		var id uint64
		if kind == "" || strings.HasPrefix(kind, "conn.") || strings.HasPrefix(kind, "preview.") || strings.HasPrefix(kind, "web.") || strings.HasPrefix(kind, "node.") ||
			json.Unmarshal(m["conn"], &id) != nil || id == 0 {
			continue
		}
		w.h.Lock()
		c := w.current
		ok := c != nil && c.id == id && c.currentLocked()
		if ok {
			w.heard = time.Now()
		}
		primary := ok && c.nodes != nil && c.peer == w.h.Device
		w.h.Unlock()
		if !ok {
			continue
		}
		if strings.HasPrefix(kind, "file.") {
			c.receivePut(kind, m)
			continue
		}
		if kind == "session.folder" {
			c.receiveWebFolder(m)
			continue
		}
		if kind == "welcome" {
			welcomeFeatures(m, true, primary)
			if macBuild != nil {
				m["build"] = macBuild
			} else {
				delete(m, "build")
			}
		}
		delete(m, "conn")
		line := m.encode()
		if len(line) == 0 {
			return
		}
		c.send(kind, line[:len(line)-1])
	}
}

// A single WebSocket writer chooses the next frame only when the previous
// write finishes. Both queues are bounded separately so control traffic can
// still jump ahead when bulk sits exactly at the limit.
type live2Queue struct {
	sync.Mutex
	ready         chan struct{}
	control, bulk live2FIFO
}

type live2FIFO struct {
	messages []live2Queued
	bytes    int
}

type live2Queued struct {
	data []byte
	page string
}

// An upsert must follow the page that introduced its item. Leave pictures
// and pages from other conversations in their original queue.
func (q *live2Queue) promotePages(id string, space int) bool {
	for _, pending := range q.bulk.messages {
		if pending.page == id {
			space -= len(pending.data)
			if space < 0 {
				return false
			}
		}
	}
	keep := q.bulk.messages[:0]
	for _, pending := range q.bulk.messages {
		if pending.page == id {
			q.control.messages = append(q.control.messages, pending)
			q.control.bytes += len(pending.data)
			q.bulk.bytes -= len(pending.data)
		} else {
			keep = append(keep, pending)
		}
	}
	clear(q.bulk.messages[len(keep):])
	q.bulk.messages = keep
	return true
}

func (c *live2Conn) send(kind string, data []byte) {
	q := &c.out
	q.Lock()
	defer q.Unlock()
	if c.ctx.Err() != nil {
		return
	}
	fifo := &q.control
	switch kind {
	case "term.frame", "term.history", "feed.page", "feed.found", "feed.around", "feed.peek", "feed.detail", "feed.picture", "crew.detail", "look.picture":
		fifo = &q.bulk
	}
	space := v2QueueLimit - fifo.bytes - len(data)
	if len(data) > v2MacLimit || space < 0 {
		c.cancel()
		return
	}
	msg := live2Queued{data: data}
	if kind == "feed.page" || kind == "feed.delta" && len(q.bulk.messages) > 0 {
		var header struct{ ID string }
		if json.Unmarshal(data, &header) == nil && header.ID != "" {
			if kind == "feed.page" {
				msg.page = header.ID
			} else if !q.promotePages(header.ID, space) {
				c.cancel()
				return
			}
		}
	}
	fifo.messages = append(fifo.messages, msg)
	fifo.bytes += len(data)
	select {
	case q.ready <- struct{}{}:
	default:
	}
}

func (q *live2Queue) next(ctx context.Context) []byte {
	for {
		q.Lock()
		fifo := &q.control
		if len(fifo.messages) == 0 {
			fifo = &q.bulk
		}
		if len(fifo.messages) > 0 {
			data := fifo.messages[0].data
			fifo.messages[0] = live2Queued{}
			fifo.messages = fifo.messages[1:]
			fifo.bytes -= len(data)
			q.Unlock()
			return data
		}
		q.Unlock()
		select {
		case <-ctx.Done():
			return nil
		case <-q.ready:
		}
	}
}
