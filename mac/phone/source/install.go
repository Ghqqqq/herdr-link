package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"time"

	"tailscale.com/ipn/ipnstate"
	"tailscale.com/util/dnsname"
)

// Only controlState embeds these fields. Neither stdout nor status.json gets the URL.
type installState struct {
	Install     string `json:"install"`
	InstallLink string `json:"installLink,omitempty"`
}

type installNetwork struct {
	cert   func(context.Context, string) ([]byte, []byte, error)
	listen func(string, string) (net.Listener, error)
	check  func(context.Context, string) bool
}

func installDomain(st *ipnstate.Status) string {
	if st == nil || st.CurrentTailnet == nil || !st.CurrentTailnet.MagicDNSEnabled || len(st.CertDomains) == 0 {
		return ""
	}
	host := strings.TrimSuffix(st.CertDomains[0], ".")
	if dnsname.ValidHostname(host) != nil {
		return ""
	}
	return host
}

// Each open owns a fresh context and snapshot. A late certificate or listener
// from an older window can never publish into its replacement.
type installWindow struct {
	phone, second, domain string
	ctx                   context.Context
	cancel                context.CancelFunc
	state                 atomic.Pointer[installState]
}

func (w *installWindow) snapshot() installState {
	if w != nil {
		if state := w.state.Load(); state != nil {
			return *state
		}
	}
	return installState{Install: "closed"}
}

func (s *controlServer) closeInstall() {
	if s.install != nil {
		s.install.cancel()
		s.install = nil
	}
}

func (v update) secondID() string {
	if v.Second != nil {
		return v.Second.ID
	}
	return ""
}

func (s *controlServer) syncInstall(v update, domain string) {
	w := s.install
	if w != nil && w.ctx.Err() == nil && (!v.Enabled || v.Chosen != w.phone || v.secondID() != w.second || w.domain != domain) {
		s.closeInstall()
	}
}

func (s *controlServer) changeInstall(parent context.Context, c control, v update, domain string, network installNetwork, h *hub) {
	s.closeInstall()
	if c.Action != "install.open" {
		return
	}
	minutes := min(c.Minutes, 120)
	if minutes == 0 {
		minutes = 30
	}
	ctx, cancel := context.WithTimeout(parent, time.Duration(max(0, minutes))*time.Minute)
	w := &installWindow{phone: v.Chosen, second: v.secondID(), domain: domain, ctx: ctx, cancel: cancel}
	s.install = w
	if !v.Enabled || v.Chosen == "" || minutes < 0 {
		cancel()
		w.state.Store(&installState{Install: "failed"})
		return
	}
	go w.run(filepath.Join(h.root, "install"), network, h.notify)
}

func (w *installWindow) run(dir string, network installNetwork, notify func()) {
	defer w.cancel()
	result := w.serve(w.ctx, dir, network, notify)
	if w.ctx.Err() != nil {
		result = "closed"
	}
	w.state.Store(&installState{Install: result})
	notify()
}

func (w *installWindow) serve(ctx context.Context, dir string, network installNetwork, notify func()) string {
	build := readInstall(dir)
	if build == nil {
		return "no_build"
	}
	if w.domain == "" || ctx.Err() != nil {
		return "no_https"
	}
	// ListenTLS fetches lazily on the first handshake. Confirm issuance first,
	// off the control loop, so we never advertise an unusable link.
	call, done := context.WithTimeout(ctx, time.Minute)
	cert, key, err := network.cert(call, w.domain)
	done()
	if err != nil || ctx.Err() != nil {
		return "no_https"
	}
	pair, err := tls.X509KeyPair(cert, key)
	if err != nil || pair.Leaf == nil || pair.Leaf.VerifyHostname(w.domain) != nil ||
		time.Now().Before(pair.Leaf.NotBefore) || time.Now().After(pair.Leaf.NotAfter) {
		return "no_https"
	}
	if !build.current() {
		return "no_build"
	}
	host := w.domain
	ln, err := network.listen("tcp", ":443")
	if err != nil && (errors.Is(err, syscall.EADDRINUSE) || strings.Contains(err.Error(), "listener already open")) {
		ln, err = network.listen("tcp", ":8443")
		host += ":8443"
	}
	if err != nil {
		return "failed"
	}
	defer ln.Close()
	if ctx.Err() != nil || !build.current() {
		return "no_build"
	}

	server := &http.Server{
		Handler:           build.handler(host, network.check),
		BaseContext:       func(net.Listener) context.Context { return ctx },
		ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 15 * time.Second, MaxHeaderBytes: 16 << 10,
		DisableGeneralOptionsHandler: true, ErrorLog: log.New(io.Discard, "", 0),
	}
	defer server.Close() // also interrupts in-flight downloads and keep-alive connections
	stopped := make(chan struct{})
	go func() {
		_ = server.Serve(installListener{ln, ctx, network.check})
		close(stopped)
	}()
	w.state.Store(&installState{"open", "https://" + host + "/"})
	notify()
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return "closed"
		case <-stopped:
			return "failed"
		case <-ticker.C:
			if !build.current() {
				return "no_build"
			}
		}
	}
}

// Refuse unrecognised nodes before even the TLS handshake. The handler checks
// again for each request, including requests on an existing connection.
type installListener struct {
	net.Listener
	ctx   context.Context
	check func(context.Context, string) bool
}

func (l installListener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		if l.ctx.Err() == nil && l.check(l.ctx, conn.RemoteAddr().String()) && l.ctx.Err() == nil {
			return conn, nil
		}
		conn.Close()
	}
}

type installBuild struct {
	Version, Build, BundleID, SHA256 string
	Size                             int64
	dir                              string
	meta, ipa                        os.FileInfo
	data                             []byte
}

func privateInstallFile(path string) os.FileInfo {
	st, err := os.Lstat(path)
	if err != nil || !st.Mode().IsRegular() || !owned(st) || st.Mode().Perm() != 0600 {
		return nil
	}
	return st
}

// Keep verified bytes immutable across ranges. A new stage or --clear
// invalidates the window instead of silently changing the installed build.
func readInstall(dir string) *installBuild {
	st, err := os.Lstat(dir)
	if err != nil || !st.IsDir() || !owned(st) || st.Mode().Perm() != 0700 {
		return nil
	}
	meta, ipa := filepath.Join(dir, "install.json"), filepath.Join(dir, "HerdrLink.ipa")
	b := &installBuild{dir: dir, meta: privateInstallFile(meta), ipa: privateInstallFile(ipa)}
	if b.meta == nil || b.meta.Size() > 4096 || b.ipa == nil {
		return nil
	}
	raw, err := os.ReadFile(meta)
	if err != nil || json.Unmarshal(raw, b) != nil || b.BundleID != "local.herdr.handheld" ||
		b.Version == "" || b.Build == "" || b.Size <= 0 || b.Size != b.ipa.Size() {
		return nil
	}
	b.data, err = os.ReadFile(ipa)
	sum := sha256.Sum256(b.data)
	if err != nil || int64(len(b.data)) != b.Size || hex.EncodeToString(sum[:]) != b.SHA256 || !b.current() {
		return nil
	}
	return b
}

func (b *installBuild) current() bool {
	for _, file := range []os.FileInfo{b.meta, b.ipa} {
		st := privateInstallFile(filepath.Join(b.dir, file.Name()))
		if st == nil || !os.SameFile(st, file) || st.Size() != file.Size() || !st.ModTime().Equal(file.ModTime()) {
			return false
		}
	}
	return true
}

func (b *installBuild) handler(host string, check func(context.Context, string) bool) http.Handler {
	base := "https://" + host
	build := html.EscapeString(b.Build)
	page := fmt.Sprintf(installPage, html.EscapeString(b.Version), build, url.QueryEscape(base+"/manifest.plist"))
	manifest := fmt.Sprintf(installManifest, base+"/HerdrLink.ipa", b.BundleID, build)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.TLS == nil || !check(r.Context(), r.RemoteAddr) || r.Context().Err() != nil {
			panic(http.ErrAbortHandler)
		}
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
		if r.Method != "GET" && r.Method != "HEAD" || strings.TrimSuffix(r.Host, ":443") != host || r.ContentLength != 0 || !b.current() {
			http.NotFound(w, r)
			return
		}
		switch r.RequestURI {
		case "/":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			io.WriteString(w, page)
		case "/manifest.plist":
			w.Header().Set("Content-Type", "text/xml; charset=utf-8")
			io.WriteString(w, manifest)
		case "/HerdrLink.ipa":
			w.Header().Set("Content-Type", "application/octet-stream")
			http.ServeContent(w, r, "HerdrLink.ipa", time.Time{}, bytes.NewReader(b.data))
		default:
			http.NotFound(w, r)
		}
	})
}

const installPage = `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>安装 Herdr Link</title><style>
:root{color-scheme:light dark;font:17px -apple-system,system-ui,sans-serif}
body{margin:0;display:grid;place-items:center;min-height:100svh;text-align:center}
main{padding:24px}h1{margin:0}p{line-height:1.6;opacity:.75}
a{display:block;padding:15px;background:#1464d2;color:white;border-radius:14px;text-decoration:none;font-weight:600;margin:30px 0}
</style><main><h1>Herdr Link</h1><p>版本 %s（构建 %s）</p>
<a href="itms-services://?action=download-manifest&amp;url=%s">安装</a>
<p>请保持 Tailscale 连接，<br>用 iPhone 的 Safari 打开此页。</p></main></html>`

const installManifest = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>items</key><array><dict>
<key>assets</key><array><dict><key>kind</key><string>software-package</string>
<key>url</key><string>%s</string></dict></array>
<key>metadata</key><dict><key>bundle-identifier</key><string>%s</string>
<key>bundle-version</key><string>%s</string><key>kind</key><string>software</string>
<key>title</key><string>Herdr Link</string></dict>
</dict></array></dict></plist>`
