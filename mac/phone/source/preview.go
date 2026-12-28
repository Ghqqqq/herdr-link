package main

// A one-origin preview lease tied to the authorized iPhone's existing socket.
// No URL from terminal output is opened automatically. The request names
// an HTTP(S) loopback origin only; paths and query strings stay in WebKit.
import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"
)

const previewCookie = "HerdrPreviewGate"
const previewTTL = 30 * time.Minute

func loopOrigin(raw string) (*url.URL, error) {
	bad := errors.New("invalid local origin")
	if len(raw) > 96 || strings.ContainsAny(raw, " \t\n\r\\?#%@") {
		return nil, bad
	}
	u, e := url.Parse(raw)
	if e != nil || u == nil || u.User != nil || u.Opaque != "" || u.Path != "" || u.Scheme != "http" && u.Scheme != "https" {
		return nil, bad
	}
	h := u.Hostname()
	switch h {
	case "localhost", "127.0.0.1", "0.0.0.0", "::1":
	default:
		return nil, bad
	}
	p, e := strconv.Atoi(u.Port())
	if e != nil || p < 1024 || p > 65535 || strconv.Itoa(p) != u.Port() || u.Host != net.JoinHostPort(h, u.Port()) || u.String() != raw {
		return nil, bad
	}
	if h == "0.0.0.0" {
		u.Host = net.JoinHostPort("127.0.0.1", u.Port())
	}
	return u, nil
}

type previewRequest struct {
	Type        string `json:"type"`
	Origin      string `json:"origin"`
	Nonce       string `json:"nonce"`
	AllowWrites bool   `json:"allowWrites"`
}
type previewReply struct {
	Type        string `json:"type"`
	Nonce       string `json:"nonce"`
	PreviewPort int    `json:"previewPort,omitempty"`
	Ticket      string `json:"ticket,omitempty"`
	Message     string `json:"message,omitempty"`
}

type previewLease struct {
	stop      context.CancelFunc
	server    *http.Server
	transport *http.Transport
	mu        sync.Mutex
	sockets   map[net.Conn]bool
	closed    bool
}

func (l *previewLease) close() {
	if l == nil {
		return
	}
	l.mu.Lock()
	if l.closed {
		l.mu.Unlock()
		return
	}
	l.closed = true
	clients := l.sockets
	l.sockets = nil
	l.mu.Unlock()
	l.stop()
	l.server.Close()
	// Upgraded HTTP connections are not closed by http.Server.Close.
	for c := range clients {
		c.Close()
	}
	l.transport.CloseIdleConnections()
}
func (l *previewLease) track(c net.Conn, st http.ConnState) {
	l.mu.Lock()
	if l.closed {
		l.mu.Unlock()
		_ = c.Close()
		return
	}
	if st == http.StateNew {
		l.sockets[c] = true
	}
	if st == http.StateClosed {
		delete(l.sockets, c)
	}
	l.mu.Unlock()
}
func previewTransport(target *url.URL) *http.Transport {
	port := target.Port()
	hosts := []string{"127.0.0.1"}
	if target.Hostname() == "localhost" {
		hosts = append(hosts, "::1")
	}
	if target.Hostname() == "::1" {
		hosts = []string{"::1"}
	}
	dialer := net.Dialer{Timeout: 3 * time.Second, KeepAlive: 24 * time.Second}
	return &http.Transport{
		Proxy: nil, MaxIdleConns: 10, MaxIdleConnsPerHost: 8, MaxConnsPerHost: 18, IdleConnTimeout: 40 * time.Second,
		ResponseHeaderTimeout: 24 * time.Second, TLSHandshakeTimeout: 6 * time.Second,
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			// Use literal loopback addresses only; neither a header nor DNS can select a different host.
			for _, ip := range hosts {
				if c, err := dialer.DialContext(ctx, "tcp", net.JoinHostPort(ip, port)); err == nil {
					return c, nil
				}
			}
			return nil, errors.New("local site unavailable")
		},
	}
}

func sameDevSite(u, target *url.URL) bool {
	if u.User != nil || u.Port() != target.Port() || u.Scheme != target.Scheme {
		return false
	}
	switch u.Hostname() {
	case "localhost", "127.0.0.1", "0.0.0.0", "::1":
		return true
	}
	return false
}

func previewHandler(ctx context.Context, g *browserGateway, current func() bool, peer string, target *url.URL, address, ticket string, writes bool, transport *http.Transport) http.Handler {
	displayed := "http://" + address
	proxy := &httputil.ReverseProxy{
		Transport: transport, ErrorLog: log.New(io.Discard, "", 0),
		Rewrite: func(p *httputil.ProxyRequest) {
			p.SetURL(target)
			p.Out.Host = target.Host
			hdr := p.Out.Header
			for _, k := range []string{"Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP", "Proxy-Authorization", "X-Herdr-Client", "X-Herdr-Ticket", "Referer", "X-Original-URL", "X-Rewrite-URL", "Cookie"} {
				hdr.Del(k)
			}
			if hdr.Get("Origin") != "" {
				hdr.Set("Origin", target.String())
			}
			for _, c := range p.In.Cookies() {
				if c.Name != previewCookie {
					p.Out.AddCookie(c)
				}
			}
		},
		ModifyResponse: func(r *http.Response) error {
			// Keep navigation bound to this single application, including redirects.
			if loc := r.Header.Get("Location"); loc != "" {
				u, err := url.Parse(loc)
				if err != nil {
					return errors.New("bad redirect")
				}
				if u.Host != "" || u.IsAbs() {
					if u.Scheme == "" {
						u.Scheme = target.Scheme
					}
					if !sameDevSite(u, target) {
						return errors.New("off-site redirect")
					}
					u.Host = address
					u.Scheme = "http"
					r.Header.Set("Location", u.String())
				}
			}
			for _, k := range []string{"Access-Control-Allow-Origin", "Access-Control-Allow-Credentials", "Clear-Site-Data", "Alt-Svc", "Report-To", "Reporting-Endpoints", "Refresh", "NEL", "Server", "Service-Worker-Allowed", "Link", "WWW-Authenticate"} {
				r.Header.Del(k)
			}
			cookies := r.Cookies()
			r.Header.Del("Set-Cookie")
			for _, c := range cookies {
				if c.Name == previewCookie {
					continue
				}
				c.Domain = ""
				r.Header.Add("Set-Cookie", c.String())
			}
			r.Header.Add("Content-Security-Policy", "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' blob:; worker-src 'self' blob:; connect-src 'self' ws://"+address)
			// Not "no-referrer": WebKit then sends "Origin: null" with a form and the
			// origin check above refuses it. Referer never reaches the local server.
			r.Header.Set("Referrer-Policy", "same-origin")
			r.Header.Set("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
			r.Header.Set("Cache-Control", "private, no-store")
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, e error) {
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			w.WriteHeader(http.StatusBadGateway)
			io.WriteString(w, "<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><style>body{background:#101425;color:#d7def1;font:17px -apple-system;padding:2em;line-height:1.6}</style><h3>预览暂不可用</h3>请确认 Mac 上的本地服务正在运行，地址和端口正确。只允许同站跳转，HTTPS 还需要可信证书。")
		},
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		deny := func() { http.Error(w, "Preview unavailable", http.StatusForbidden) }
		w.Header().Set("Cache-Control", "no-store")
		if ctx.Err() != nil || !current() || r.Host != address || r.URL.IsAbs() || r.URL.Host != "" || r.URL.User != nil || r.URL.Opaque != "" || !strings.HasPrefix(r.URL.Path, "/") || strings.HasPrefix(r.URL.Path, "//") || strings.Contains(r.URL.Path, "\\") {
			deny()
			return
		}
		cookie, e := r.Cookie(previewCookie)
		if e != nil || subtle.ConstantTimeCompare([]byte(cookie.Value), []byte(ticket)) != 1 || !g.checkPeer(r.Context(), r.RemoteAddr, peer) {
			deny()
			return
		}
		if len(r.Header.Values("Origin")) > 1 {
			deny()
			return
		}
		orig := r.Header.Get("Origin")
		if orig != "" && orig != displayed {
			deny()
			return
		}
		if site := r.Header.Get("Sec-Fetch-Site"); site != "" && site != "same-origin" && site != "none" {
			deny()
			return
		}
		switch r.Method {
		case "GET", "HEAD":
		case "POST", "PUT", "PATCH", "DELETE", "OPTIONS":
			if !writes || orig != displayed {
				http.Error(w, "Preview is read only", http.StatusMethodNotAllowed)
				return
			}
		default:
			deny()
			return
		}
		if r.Header.Get("Upgrade") != "" && (!writes || r.Method != "GET" || !strings.EqualFold(r.Header.Get("Upgrade"), "websocket") || orig != displayed) {
			deny()
			return
		}
		if r.ContentLength > 16<<20 {
			http.Error(w, "Upload too large", http.StatusRequestEntityTooLarge)
			return
		}
		if r.Body != nil {
			r.Body = http.MaxBytesReader(w, r.Body, 16<<20)
		}
		if !current() || ctx.Err() != nil {
			deny()
			return
		}
		proxy.ServeHTTP(w, r)
	})
}

func (g *browserGateway) startPreview(parent context.Context, current func() bool, peer string, req previewRequest) (*previewLease, previewReply) {
	fail := previewReply{Type: "preview.error", Nonce: req.Nonce, Message: "只支持 Mac 的本地开发地址和 1024–65535 端口"}
	target, e := loopOrigin(req.Origin)
	if e != nil || g.openPreview == nil || !current() || (g.previewAllowed != nil && !g.previewAllowed(req.Origin)) {
		return nil, fail
	}
	fail.Message = "无法在私网建立预览，请检查 Mac 连接"
	l, err := g.openPreview()
	if err != nil {
		return nil, fail
	}
	_, p, err := net.SplitHostPort(l.Addr().String())
	port, e := strconv.Atoi(p)
	if err != nil || e != nil || port < 1024 || port > 65535 {
		l.Close()
		return nil, fail
	}
	key := make([]byte, 24)
	if _, err = rand.Read(key); err != nil {
		l.Close()
		return nil, fail
	}
	ticket := hex.EncodeToString(key)
	address := net.JoinHostPort(g.previewHost, fmt.Sprint(port))
	ctx, cancel := context.WithTimeout(parent, previewTTL)
	b := &previewLease{stop: cancel, transport: previewTransport(target), sockets: make(map[net.Conn]bool)}
	b.server = &http.Server{Handler: previewHandler(ctx, g, current, peer, target, address, ticket, req.AllowWrites, b.transport), BaseContext: func(net.Listener) context.Context { return ctx }, ConnState: b.track,
		ReadHeaderTimeout: 7 * time.Second, IdleTimeout: 45 * time.Second, MaxHeaderBytes: 24 << 10, ErrorLog: log.New(io.Discard, "", 0)}
	go func() { _ = b.server.Serve(l); b.close() }()
	go func() { <-ctx.Done(); b.close() }()
	return b, previewReply{Type: "preview.ready", Nonce: req.Nonce, PreviewPort: port, Ticket: ticket}
}
func parsePreview(data []byte) (previewRequest, bool) {
	var m struct {
		Type string `json:"type"`
	}
	if !strings.Contains(string(data), "preview.") {
		return previewRequest{}, false
	}
	if json.Unmarshal(data, &m) != nil || !strings.HasPrefix(m.Type, "preview.") {
		return previewRequest{}, false
	}
	var req previewRequest
	if len(data) > 1024 || json.Unmarshal(data, &req) != nil || len(req.Nonce) > 96 {
		return previewRequest{}, true
	}
	return req, true
}

// v2 has already checked top-level uniqueness. Match fields exactly so a
// case-insensitive struct decoder cannot silently enable preview writes.
func parseV2Preview(m live2Message, kind string, size int) (previewRequest, bool) {
	req := previewRequest{Type: kind}
	if size > 1024 {
		return req, false
	}
	for key, raw := range m {
		switch key {
		case "type":
		case "nonce":
			if json.Unmarshal(raw, &req.Nonce) != nil {
				return req, false
			}
		case "origin":
			if json.Unmarshal(raw, &req.Origin) != nil {
				return req, false
			}
		case "allowWrites":
			if json.Unmarshal(raw, &req.AllowWrites) != nil {
				return req, false
			}
		default:
			for _, name := range []string{"type", "nonce", "origin", "allowWrites"} {
				if strings.EqualFold(key, name) {
					return req, false
				}
			}
		}
	}
	return req, req.Nonce != "" && len(req.Nonce) <= 96
}
