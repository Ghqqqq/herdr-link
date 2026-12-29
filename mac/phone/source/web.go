package main

import (
	"bufio"
	"bytes"
	"compress/gzip"
	"context"
	"embed"
	"encoding/json"
	"fmt"
	"github.com/coder/websocket"
	"io"
	"log"
	"net"
	"net/http"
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
	nodes          nodeAPI
	check          func(context.Context, string) (string, nodeAccess)
	owner          *hub
	command        func(context.Context) *exec.Cmd
	v2             live2Config
}

func apiCommand(ctx context.Context, home string) *exec.Cmd {
	c := clientCmd(ctx, home)
	c.Args = []string{c.Path, "-I", "-B", "-u", filepath.Join(filepath.Dir(phonePath()), "phone_api.py")}
	return c
}

func (g *browserGateway) checkPeer(ctx context.Context, remote, peer string) bool {
	id, result := g.check(ctx, remote)
	return peer != "" && id == peer && result == accessAllowed
}

// Both protocols fence permission changes. A failed background lookup for
// an idle v2 worker must also fence v2 upgrades without displacing v1.
type accessGeneration struct {
	policy, lookup, controller uint64
}

type nodeAccess uint8

const (
	accessUnknown nodeAccess = iota
	accessDenied
	accessAllowed
)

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
		g := &browserGateway{host: v.Address, owner: h, previewHost: address,
			openPreview: func() (net.Listener, error) { return srv.Listen("tcp", net.JoinHostPort(address, "0")) },
			nodes:       lc,
			check:       func(c context.Context, remote string) (string, nodeAccess) { return h.verifyNode(c, lc, remote) },
			command:     func(c context.Context) *exec.Cmd { return apiCommand(c, home) },
			v2:          live2Config{command: func(c context.Context) *exec.Cmd { return bridgeCommand(c, home) }}}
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
	// The device is right, only the moment is not.
	refuse := func(status int) {
		if status == http.StatusForbidden {
			forbidden()
			return
		}
		h.Set("Retry-After", "1")
		http.Error(w, "Mac 正在确认这部手机，请稍候。", status)
	}
	if (r.Host != g.host && r.Host != g.host+":80") || r.Method != "GET" || r.URL.RawQuery != "" || r.URL.RawPath != "" || r.URL.IsAbs() || r.ContentLength != 0 {
		forbidden()
		return
	}
	if r.URL.Path == "/v2/live" {
		generation, status := g.allowV2(r)
		if status != 0 {
			refuse(status)
			return
		}
		g.upgradeV2(w, r, generation)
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
		upgrade, status := g.allowLive(r, false)
		if status != 0 {
			refuse(status)
			return
		}
		g.upgrade(w, r, native, upgrade)
		return
	}
	if _, result := g.check(r.Context(), r.RemoteAddr); result != accessAllowed {
		forbidden()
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

func (g *browserGateway) upgrade(w http.ResponseWriter, r *http.Request, native bool, upgrade liveUpgrade) {
	h := g.owner
	ws, err := websocket.Accept(w, r, &websocket.AcceptOptions{CompressionMode: websocket.CompressionDisabled})
	if err != nil {
		return
	}
	defer ws.CloseNow()
	ws.SetReadLimit(100 << 10)
	ctx, cancel := context.WithTimeout(r.Context(), 8*time.Hour)
	defer cancel()
	if !g.checkPeer(ctx, r.RemoteAddr, upgrade.peer) {
		return
	}
	h.Lock()
	if !h.drainLocked(ctx, upgrade.accessGeneration, upgrade.peer, false) {
		h.Unlock()
		return
	}
	h.claimLocked()
	h.webPeer = upgrade.peer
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
			h.webKind, h.webPeer = "", ""
			h.releaseLocked()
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
		return ctx.Err() == nil && h.webSerial == id && h.webCancel != nil && h.authorizedLocked(upgrade.peer)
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
	var readers sync.WaitGroup
	defer func() {
		cancel()
		in.Close()
		ws.CloseNow()
		_ = child.Wait()
		readers.Wait()
	}()
	readers.Go(func() {
		defer cancel()
		var lease *previewLease
		var requestID string
		defer func() { lease.close() }()
		for current() {
			typ, p, err := ws.Read(ctx)
			if err != nil || typ != websocket.MessageText || !current() {
				return
			}
			if _, kind := decodeLive2(p); kind == "" || strings.HasPrefix(kind, "node.") {
				continue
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
				lease, answer = g.startPreview(ctx, current, upgrade.peer, req)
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
	})
	readers.Go(func() {
		defer cancel()
		t := time.NewTicker(18 * time.Second)
		defer t.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-t.C:
				if !current() || !g.checkPeer(ctx, r.RemoteAddr, upgrade.peer) {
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
	})
	scanner := bufio.NewScanner(out)
	scanner.Buffer(make([]byte, 65536), 2<<20)
	for scanner.Scan() && current() {
		row := scanner.Bytes()
		m, kind := decodeLive2(row)
		if m == nil {
			return
		}
		if strings.HasPrefix(kind, "node.") || kind == "" {
			continue
		}
		if kind == "welcome" {
			welcomeFeatures(m, false, false)
			row = bytes.TrimSpace(m.encode())
		}
		call, done := context.WithTimeout(ctx, 10*time.Second)
		e := ws.Write(call, websocket.MessageText, row)
		done()
		if e != nil {
			return
		}
	}
}
