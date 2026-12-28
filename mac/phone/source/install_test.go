package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn/ipnstate"
)

type installFixture struct {
	host, target, dir string
	h                 *hub
	network           installNetwork
	client            *http.Client
	controlServer
	v    update
	deny atomic.Bool
}

func stagedIPA(t *testing.T, dir string, data []byte) {
	t.Helper()
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	meta := map[string]any{"bundleId": "local.herdr.handheld", "version": "3.0.0", "build": "5",
		"sha256": fmt.Sprintf("%x", sha256.Sum256(data)), "size": len(data), "stagedAt": time.Now().UTC()}
	if err := writePrivate(filepath.Join(dir, "install.json"), meta); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "HerdrLink.ipa"), data, 0600); err != nil {
		t.Fatal(err)
	}
}

// Reuse net/http's test certificate and trust store. All dials use the
// loopback listener; even the WhoIs responses stay in this process.
func newInstall(t *testing.T) *installFixture {
	t.Helper()
	template := httptest.NewTLSServer(nil)
	template.Close()
	pair := template.TLS.Certificates[0]
	key, err := x509.MarshalPKCS8PrivateKey(pair.PrivateKey)
	if err != nil {
		t.Fatal(err)
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	h := fakeGateway().owner
	h.root = t.TempDir()
	f := &installFixture{host: template.Certificate().DNSNames[0], target: "https://" + ln.Addr().String(),
		h: h, dir: filepath.Join(h.root, "install"), client: template.Client(), v: h.state(v2Snapshot(), h.root)}
	f.client.Timeout = 5 * time.Second
	t.Cleanup(f.client.CloseIdleConnections)
	t.Cleanup(f.closeInstall)
	lc := &local.Client{OmitAuth: true, Transport: v2Transport(func(r *http.Request) (*http.Response, error) {
		if strings.HasSuffix(r.URL.Path, "/status") {
			return fakeStatusResponse()
		}
		if !strings.HasSuffix(r.URL.Path, "/whois") || r.URL.Query().Get("addr") == "" {
			t.Error("missing WhoIs address")
		}
		node := "iphone"
		if f.deny.Load() {
			node = "other"
		}
		body := fmt.Sprintf(`{"Node":{"StableID":%q,"User":42,"Hostinfo":{"OS":"iOS"},"Addresses":["100.64.0.7/32"]},"UserProfile":{"ID":42}}`, node)
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
	})}
	f.network = installNetwork{
		cert: func(context.Context, string) ([]byte, []byte, error) {
			return pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: pair.Certificate[0]}),
				pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: key}), nil
		},
		listen: func(network, addr string) (net.Listener, error) {
			if network != "tcp" || addr != ":443" {
				t.Error("wrong listener")
			}
			return tls.NewListener(ln, template.TLS.Clone()), nil
		},
		check: func(ctx context.Context, _ string) bool {
			_, result := h.verifyNode(ctx, lc, "100.64.0.7:443")
			return result == accessAllowed
		},
	}
	return f
}

func (f *installFixture) open(t *testing.T, want string) {
	t.Helper()
	f.changeInstall(t.Context(), control{Action: "install.open", Minutes: 30}, f.v, f.host, f.network, f.h)
	waitV2(t, func() bool { return f.install.snapshot().Install == want })
	if (f.install.snapshot().InstallLink != "") != (want == "open") {
		t.Fatal("wrong link visibility")
	}
}

func (f *installFixture) request(method, path, part string) (*http.Response, error) {
	r, err := http.NewRequest(method, f.target+path, nil)
	if err != nil {
		return nil, err
	}
	r.Host = f.host
	if part != "" {
		r.Header.Set("Range", part)
	}
	return f.client.Do(r)
}

func TestInstallTLS(t *testing.T) {
	t.Parallel()
	f := newInstall(t)
	stagedIPA(t, f.dir, []byte("0123456789"))
	f.open(t, "open")
	f.deny.Store(true)
	if resp, err := f.request("GET", "/", ""); err == nil {
		resp.Body.Close()
		t.Fatal("unapproved node received a response")
	}
	f.deny.Store(false)
	get := func(method, path, part string, code int, kind string) string {
		t.Helper()
		resp, err := f.request(method, path, part)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		body, err := io.ReadAll(resp.Body)
		if err != nil || resp.StatusCode != code || !strings.HasPrefix(resp.Header.Get("Content-Type"), kind) ||
			resp.ContentLength != int64(len(body)) || resp.TLS == nil {
			t.Fatalf("bad response for %s %s: %d", method, path, resp.StatusCode)
		}
		if part != "" && (resp.Header.Get("Content-Range") != "bytes 3-6/10" || resp.Header.Get("Accept-Ranges") != "bytes") {
			t.Fatal("range headers")
		}
		return string(body)
	}
	page := get("GET", "/", "", 200, "text/html")
	link := f.install.snapshot().InstallLink
	if link != "https://"+f.host+"/" || !strings.Contains(page, "itms-services://?action=download-manifest&amp;url="+url.QueryEscape(link+"manifest.plist")) ||
		!strings.Contains(page, ">安装</a>") || !strings.Contains(page, "3.0.0") || !strings.Contains(page, "Safari") || !strings.Contains(page, "Tailscale") {
		t.Fatal("bad install page")
	}
	manifest := get("GET", "/manifest.plist", "", 200, "text/xml")
	for _, key := range []string{"software-package", link + "HerdrLink.ipa", "local.herdr.handheld", "<key>bundle-version</key><string>5</string>"} {
		if !strings.Contains(manifest, key) {
			t.Fatal("incomplete manifest")
		}
	}
	if get("GET", "/HerdrLink.ipa", "", 200, "application/octet-stream") != "0123456789" ||
		get("GET", "/HerdrLink.ipa", "bytes=3-6", 206, "application/octet-stream") != "3456" {
		t.Fatal("wrong payload")
	}
	for _, path := range []string{"/install.json", "/v2/live", "/HerdrLink.ipa?x", "//", "/%6danifest.plist", "/../HerdrLink.ipa"} {
		get("GET", path, "", 404, "text/plain")
	}
	get("POST", "/", "", 404, "text/plain")
	f.deny.Store(true)
	if resp, err := f.request("GET", "/HerdrLink.ipa", ""); err == nil {
		resp.Body.Close()
		t.Fatal("reused connection survived identity change")
	}
}

func TestInstallClosedOnChanges(t *testing.T) {
	t.Parallel()
	f := newInstall(t)
	f.open(t, "no_build")
	stagedIPA(t, f.dir, []byte("old"))
	path := filepath.Join(f.dir, "HerdrLink.ipa")
	if err := os.WriteFile(path, []byte("bad"), 0600); err != nil {
		t.Fatal(err)
	}
	f.open(t, "no_build")
	stagedIPA(t, f.dir, []byte("old"))
	f.open(t, "open")
	if err := os.WriteFile(path, []byte("new"), 0600); err != nil {
		t.Fatal(err)
	}
	if r, err := f.request("GET", "/HerdrLink.ipa", ""); err == nil {
		r.Body.Close()
		if r.StatusCode != 404 {
			t.Fatal("changed build served")
		}
	}
	waitV2(t, func() bool { return f.install.snapshot() == (installState{Install: "no_build"}) })
}

func TestInstallCertificate(t *testing.T) {
	t.Parallel()
	f := newInstall(t)
	stagedIPA(t, f.dir, []byte("valid"))
	st := &ipnstate.Status{CurrentTailnet: &ipnstate.TailnetStatus{MagicDNSEnabled: true}}
	host := f.host
	f.host = installDomain(st)
	f.open(t, "no_https")
	st.CertDomains = []string{host}
	f.host = installDomain(st)
	if f.host != host {
		t.Fatal("missing domain")
	}
	f.network.listen = func(string, string) (net.Listener, error) { return nil, os.ErrPermission }
	f.open(t, "failed")
	f.network.cert = func(context.Context, string) ([]byte, []byte, error) { return nil, nil, context.DeadlineExceeded }
	f.open(t, "no_https")
}

func TestInstallLimitsAndAccessLoss(t *testing.T) {
	t.Parallel()
	for _, tt := range []struct{ requested, want int }{{0, 30}, {1, 1}, {999, 120}} {
		f := newInstall(t)
		stagedIPA(t, f.dir, []byte("valid"))
		start := time.Now()
		f.changeInstall(t.Context(), control{Action: "install.open", Minutes: tt.requested}, f.v, f.host, f.network, f.h)
		deadline, ok := f.install.ctx.Deadline()
		limit := time.Duration(tt.want) * time.Minute
		if !ok || deadline.Before(start.Add(limit)) || time.Until(deadline) > limit {
			t.Fatal("wrong expiry")
		}
		waitV2(t, func() bool { return f.install.snapshot().Install == "open" })
		f.v.Enabled = false
		f.syncInstall(f.v, f.host)
		if f.install.snapshot().Install != "closed" {
			t.Fatal("authorization loss left the window open")
		}
		f.open(t, "failed")
		f.syncInstall(f.v, f.host)
		if f.install.snapshot().Install != "failed" {
			t.Fatal("disabled phone error lost before publish")
		}
	}
}

func TestInstallExpiryAndFallback(t *testing.T) {
	t.Parallel()
	f := newInstall(t)
	stagedIPA(t, f.dir, []byte("valid"))
	listen := f.network.listen
	f.network.listen = func(n, addr string) (net.Listener, error) {
		if addr == ":443" {
			return nil, syscall.EADDRINUSE
		}
		if addr != ":8443" {
			t.Error("wrong fallback port")
		}
		return listen(n, ":443")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 500*time.Millisecond)
	defer cancel()
	f.changeInstall(ctx, control{Action: "install.open"}, f.v, f.host, f.network, f.h)
	waitV2(t, func() bool { return f.install.snapshot().Install == "open" })
	f.host += ":8443"
	if f.install.snapshot().InstallLink != "https://"+f.host+"/" {
		t.Fatal("wrong port in link")
	}
	resp, err := f.request("GET", "/manifest.plist", "")
	if err != nil {
		t.Fatal(err)
	}
	manifest, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if !bytes.Contains(manifest, []byte(f.install.snapshot().InstallLink+"HerdrLink.ipa")) {
		t.Fatal("wrong port in manifest")
	}
	waitV2(t, func() bool { return f.install.snapshot() == (installState{Install: "closed"}) })
	if r, err := f.request("GET", "/", ""); err == nil {
		r.Body.Close()
		t.Fatal("still open after deadline")
	}
}

func TestInstallControlAndCloseDuringDownload(t *testing.T) {
	t.Parallel()
	f := newInstall(t)
	stagedIPA(t, f.dir, bytes.Repeat([]byte("x"), 16<<20))
	s, commands := testControl(t, time.Minute)
	t.Cleanup(s.closeInstall)
	conn := dialControl(t, s)
	reader := bufio.NewReader(conn)
	if state := controlRead(t, reader); state.Install != "closed" || state.InstallLink != "" {
		t.Fatal("open at startup")
	}
	f.h.shutdown = func() { t.Error("touched terminal") }
	f.h.webCancel = func() { t.Error("touched web connections") }
	actions := controlActions{install: func(c control) { s.changeInstall(t.Context(), c, f.v, f.host, f.network, f.h) }}
	send := func(raw string) {
		t.Helper()
		if _, err := io.WriteString(conn, raw+"\n"); err != nil {
			t.Fatal(err)
		}
		select {
		case c := <-commands:
			if c.Action == "install.open" && c.Minutes != 30 {
				t.Fatal("lost minutes")
			}
			if f.h.dispatch(c, "Running", actions) != -1 {
				t.Fatal("host stopped")
			}
		case <-time.After(time.Second):
			t.Fatal("missing install command")
		}
	}
	send(`{"action":"install.open","minutes":30}`)
	waitV2(t, func() bool { return s.install.snapshot().Install == "open" })
	s.publish(f.v)
	if state := controlRead(t, reader); state.InstallLink == "" || state.Install != "open" {
		t.Fatal("link missing on socket")
	}
	summary := filepath.Join(f.h.root, "status.json")
	if err := writeSummary(summary, f.v); err != nil {
		t.Fatal(err)
	}
	disk, err := os.ReadFile(summary)
	stdout, _ := json.Marshal(f.v)
	if err != nil || bytes.Contains(append(disk, stdout...), []byte("installLink")) {
		t.Fatal("link outside socket")
	}
	resp, err := f.request("GET", "/HerdrLink.ipa", "")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.ContentLength != 16<<20 {
		t.Fatal("download size")
	}
	send(`{"action":"install.close"}`)
	s.publish(f.v)
	if state := controlRead(t, reader); state.Install != "closed" || state.InstallLink != "" {
		t.Fatal("link survived close")
	}
	if _, err = io.Copy(io.Discard, resp.Body); err == nil || context.Cause(t.Context()) != nil {
		t.Fatal("download survived close")
	}
}

func TestInstallCloseDuringIssuance(t *testing.T) {
	t.Parallel()
	f := newInstall(t)
	stagedIPA(t, f.dir, []byte("valid"))
	started, finished := make(chan struct{}), make(chan struct{})
	f.network.cert = func(ctx context.Context, _ string) ([]byte, []byte, error) {
		close(started)
		<-ctx.Done()
		close(finished)
		return nil, nil, ctx.Err()
	}
	f.changeInstall(t.Context(), control{Action: "install.open"}, f.v, f.host, f.network, f.h)
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatal("no preflight")
	}
	f.closeInstall()
	select {
	case <-finished:
	case <-time.After(time.Second):
		t.Fatal("preflight not canceled")
	}
	if f.install.snapshot().Install != "closed" {
		t.Fatal("stale open")
	}
}
