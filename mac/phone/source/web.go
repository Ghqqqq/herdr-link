package main

import (
	"bufio"
	"bytes"
	"compress/gzip"
	"context"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/coder/websocket"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"tailscale.com/client/local"
	"tailscale.com/tsnet"
	"time"
)

//go:embed web/*
var ui embed.FS

var assets = map[string][2]string{
	"/":                     {"index.html", "text/html; charset=utf-8"},
	"/app.js":               {"app.js", "text/javascript; charset=utf-8"},
	"/style.css":            {"style.css", "text/css; charset=utf-8"},
	"/xterm.js":             {"xterm.js", "text/javascript; charset=utf-8"},
	"/xterm.css":            {"xterm.css", "text/css; charset=utf-8"},
	"/icon.png":             {"icon.png", "image/png"},
	"/afterglow.png":        {"afterglow.png", "image/png"},
	"/manifest.webmanifest": {"manifest.webmanifest", "application/manifest+json"},
	"/xterm-license.txt":    {"LICENSE", "text/plain; charset=utf-8"},
}

// Compress only immutable local app code. Session frames, editor text,
// device metadata and credentials are never put in this cache.
var encodings sync.Map

func encodedAsset(filename string, plain []byte) ([]byte, bool) {
	if v, ok := encodings.Load(filename); ok {
		return v.([]byte), true
	}
	var buf bytes.Buffer
	z, err := gzip.NewWriterLevel(&buf, gzip.BestSpeed)
	if err != nil {
		return plain, false
	}
	if _, err = z.Write(plain); err != nil {
		return plain, false
	}
	if err = z.Close(); err != nil || buf.Len() >= len(plain) {
		return plain, false
	}
	v, _ := encodings.LoadOrStore(filename, buf.Bytes())
	return v.([]byte), true
}
func supportsGzip(v string) bool {
	for _, s := range strings.Split(v, ",") {
		if strings.EqualFold(strings.TrimSpace(s), "gzip") {
			return true
		}
	}
	return false
}

type browserGateway struct {
	webWait        time.Duration // for the first line of a tunnel, 0 means a minute
	webPorts       webPortSource
	webOpen        webOpener
	previewAllowed func(string) bool
	previewHost    string
	openPreview    func() (net.Listener, error)
	host           string
	check          func(context.Context, string) bool
	owner          *hub
	command        func(context.Context) *exec.Cmd
	v2             live2Config
}

func apiCommand(ctx context.Context, home string) *exec.Cmd {
	c := clientCmd(ctx, home)
	c.Args = []string{c.Path, "-I", "-B", "-u", filepath.Join(filepath.Dir(phonePath()), "phone_api.py")}
	return c
}

func (h *hub) isPhoneIP(ip string) bool {
	h.Lock()
	defer h.Unlock()
	p, ok := h.peers[h.Device]
	return ok && h.online && h.Enabled && h.user != 0 && h.Owner == h.user && p.IP == ip && p.ID == h.Device
}

// Both protocols fence permission changes. A failed background lookup for
// an idle v2 worker must also fence v2 upgrades without displacing v1.
type accessGeneration struct {
	policy, lookup uint64
}

type nodeAccess uint8

const (
	accessUnknown nodeAccess = iota
	accessDenied
	accessAllowed
)

func (h *hub) verifyNode(ctx context.Context, lc *local.Client, remote string) nodeAccess {
	ap, err := netip.ParseAddrPort(remote)
	if err != nil || !h.isPhoneIP(ap.Addr().Unmap().String()) {
		return accessDenied
	}
	return h.whoIsPhone(ctx, lc, remote)
}

// MagicDNS may use either IP family. The peer's stable identity is authoritative.
func (h *hub) whoIsPhone(ctx context.Context, lc *local.Client, remote string) nodeAccess {
	call, cancel := context.WithTimeout(ctx, 1600*time.Millisecond)
	defer cancel()
	who, err := lc.WhoIs(call, remote)
	if errors.Is(err, local.ErrPeerNotFound) {
		return accessDenied
	}
	if err != nil || who == nil || who.Node == nil || who.UserProfile == nil {
		return accessUnknown
	}
	if !h.allowed(who.Node.View(), *who.UserProfile) {
		return accessDenied
	}
	return accessAllowed
}

type privateSite struct {
	host   string
	server *http.Server
}

func (p *privateSite) stop() {
	if p.server != nil {
		p.server.Close()
		p.server = nil
		p.host = ""
	}
}
func (p *privateSite) sync(ctx context.Context, srv *tsnet.Server, lc *local.Client, h *hub, home string, v *update) {
	if !v.Enabled || p.host != v.Address {
		p.stop()
	}
	if !v.Enabled {
		return
	}
	if p.server == nil {
		// Only a tsnet-owned virtual listener. Never bind net.Listen, LAN, or Funnel.
		ln, err := srv.Listen("tcp", net.JoinHostPort(v.Address, "80"))
		if err != nil {
			v.Info = "触屏入口暂不可用，Termius 仍可连接"
			return
		}
		address := v.Address
		lookup := func(c context.Context, remote string) nodeAccess { return h.verifyNode(c, lc, remote) }
		g := &browserGateway{host: v.Address, owner: h, previewHost: address,
			openPreview: func() (net.Listener, error) { return srv.Listen("tcp", net.JoinHostPort(address, "0")) },
			check:       func(c context.Context, remote string) bool { return lookup(c, remote) == accessAllowed },
			command:     func(c context.Context) *exec.Cmd { return apiCommand(c, home) },
			v2:          live2Config{lookup: lookup, command: func(c context.Context) *exec.Cmd { return bridgeCommand(c, home) }}}
		p.host = v.Address
		p.server = &http.Server{Handler: g, BaseContext: func(net.Listener) context.Context { return ctx },
			ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 30 * time.Second, WriteTimeout: 18 * time.Second,
			MaxHeaderBytes: 16 << 10, ErrorLog: log.New(io.Discard, "", 0)}
		go func(s *http.Server) { _ = s.Serve(ln) }(p.server)
	}
	v.WebReady = true
}

func (g *browserGateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("Cache-Control", "no-store")
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; manifest-src 'self'; connect-src 'self' ws://"+g.host+"; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'")
	h.Set("Referrer-Policy", "no-referrer")
	h.Set("X-Frame-Options", "DENY")
	h.Set("Permissions-Policy", "camera=(),microphone=(),geolocation=(),payment=()")
	h.Set("Cross-Origin-Resource-Policy", "same-origin")
	h.Set("Cross-Origin-Opener-Policy", "same-origin")
	forbidden := func() { http.Error(w, "仅限这台 Mac 已授权的 iPhone。", http.StatusForbidden) }
	if (r.Host != g.host && r.Host != g.host+":80") || r.Method != "GET" || r.URL.RawQuery != "" || r.URL.RawPath != "" || r.URL.IsAbs() || r.ContentLength != 0 {
		forbidden()
		return
	}
	if r.URL.Path == "/v2/live" {
		generation, ok := g.allowV2(r)
		if !ok {
			forbidden()
			return
		}
		g.upgradeV2(w, r, generation)
		return
	}
	if !g.check(r.Context(), r.RemoteAddr) {
		forbidden()
		return
	}
	if r.URL.Path == "/v1/live" {
		origin := r.Header.Get("Origin")
		native := r.Header.Get("X-Herdr-Client") == "ios-v1"
		if len(r.Header.Values("Origin")) > 1 || !(origin == "http://"+g.host || (origin == "" && native)) {
			forbidden()
			return
		}
		if x := r.Header.Get("Sec-Fetch-Site"); x != "" && x != "same-origin" && x != "none" {
			forbidden()
			return
		}
		g.upgrade(w, r, native)
		return
	}
	a, ok := assets[r.URL.Path]
	if !ok {
		http.NotFound(w, r)
		return
	}
	content, err := ui.ReadFile("web/" + a[0])
	if err != nil {
		http.NotFound(w, r)
		return
	}
	h.Set("Content-Type", a[1])
	if !strings.HasPrefix(a[1], "image/") {
		h.Set("Vary", "Accept-Encoding")
		if supportsGzip(r.Header.Get("Accept-Encoding")) && r.Header.Get("Range") == "" {
			if zipped, ok := encodedAsset(a[0], content); ok {
				h.Set("Content-Encoding", "gzip")
				content = zipped
			}
		}
	}
	// Identical app assets are safe to revalidate. No terminal data ever uses this path.
	if r.URL.Path != "/" {
		if strings.HasPrefix(a[1], "image/") || strings.HasPrefix(a[0], "xterm.") {
			h.Set("Cache-Control", "private, max-age=604800, must-revalidate")
		} else {
			h.Set("Cache-Control", "private, no-cache")
		}
		h.Set("ETag", fmt.Sprintf(`"hl-%s-%d"`, appVersion, len(content)))
		if r.Header.Get("If-None-Match") == h.Get("ETag") {
			w.WriteHeader(http.StatusNotModified)
			return
		}
	}
	http.ServeContent(w, r, a[0], time.Time{}, bytes.NewReader(content))
}

func (g *browserGateway) upgrade(w http.ResponseWriter, r *http.Request, native bool) {
	h := g.owner
	ws, err := websocket.Accept(w, r, &websocket.AcceptOptions{CompressionMode: websocket.CompressionDisabled})
	if err != nil {
		return
	}
	defer ws.CloseNow()
	ws.SetReadLimit(100 << 10)
	ctx, cancel := context.WithTimeout(r.Context(), 8*time.Hour)
	defer cancel()
	h.Lock()
	generation, identity := h.access.policy, h.permission
	h.Unlock()
	if !g.check(ctx, r.RemoteAddr) {
		return
	}
	h.Lock()
	if ctx.Err() != nil || h.access.policy != generation || h.permission != identity || h.Device == "" ||
		!h.Enabled || !h.online || h.user != h.Owner || h.user == 0 {
		h.Unlock()
		return
	}
	// One browser controller at a time. A stale page can never replay its queue.
	if h.webCancel != nil {
		h.webCancel()
	}
	h.webSerial++
	id := h.webSerial
	h.webCancel = cancel
	h.webKind = "safari"
	if native {
		h.webKind = "ios"
	}
	h.lastProbe = time.Time{}
	h.path, h.rtt = "", 0
	h.Unlock()
	h.notify()
	defer func() {
		h.Lock()
		if id == h.webSerial {
			h.webCancel = nil
			h.webKind = ""
			if h.shutdown == nil {
				h.path = ""
				h.rtt = 0
			}
		}
		h.Unlock()
		h.notify()
	}()
	current := func() bool {
		h.Lock()
		defer h.Unlock()
		return ctx.Err() == nil && h.webSerial == id && h.webCancel != nil && h.online && h.Enabled && h.user == h.Owner &&
			h.permission == identity && h.access.policy == generation
	}
	child := g.command(ctx)
	in, err := child.StdinPipe()
	if err != nil {
		return
	}
	out, err := child.StdoutPipe()
	if err != nil {
		return
	}
	child.Stderr = io.Discard
	if err = child.Start(); err != nil {
		return
	}
	defer func() { cancel(); in.Close(); ws.CloseNow(); _ = child.Wait() }()
	go func() {
		defer cancel()
		var lease *previewLease
		var requestID string
		defer func() { lease.close() }()
		for current() {
			typ, p, err := ws.Read(ctx)
			if err != nil || typ != websocket.MessageText || !current() {
				return
			}
			if req, handled := parsePreview(p); handled {
				if !native || req.Nonce == "" {
					return
				}
				if req.Type == "preview.close" {
					if req.Nonce == requestID {
						lease.close()
						lease = nil
						requestID = ""
					}
					continue
				}
				if req.Type != "preview.open" {
					return
				}
				lease.close()
				lease = nil
				var answer previewReply
				lease, answer = g.startPreview(ctx, current, req)
				requestID = req.Nonce
				data, _ := json.Marshal(answer)
				call, done := context.WithTimeout(ctx, 5*time.Second)
				err := ws.Write(call, websocket.MessageText, data)
				done()
				if err != nil {
					return
				}
				continue
			}
			// Exactly one JSON object per WebSocket message and per worker line.
			var line bytes.Buffer
			if json.Compact(&line, p) != nil || line.Len() < 2 || line.Bytes()[0] != '{' {
				return
			}
			line.WriteByte('\n')
			if _, err = in.Write(line.Bytes()); err != nil {
				return
			}
		}
	}()
	go func() {
		defer cancel()
		t := time.NewTicker(18 * time.Second)
		defer t.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-t.C:
				if !current() || !g.check(ctx, r.RemoteAddr) {
					return
				}
				sub, done := context.WithTimeout(ctx, 8*time.Second)
				err := ws.Ping(sub)
				done()
				if err != nil {
					return
				}
			}
		}
	}()
	scanner := bufio.NewScanner(out)
	scanner.Buffer(make([]byte, 65536), 2<<20)
	for scanner.Scan() && current() {
		row := scanner.Bytes()
		if !json.Valid(row) || len(row) == 0 || row[0] != '{' {
			return
		}
		call, done := context.WithTimeout(ctx, 10*time.Second)
		e := ws.Write(call, websocket.MessageText, row)
		done()
		if e != nil {
			return
		}
	}
}
