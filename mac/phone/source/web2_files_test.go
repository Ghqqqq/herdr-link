package main

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

func webWrite(t *testing.T, dir, name, data string) string {
	t.Helper()
	path := filepath.Join(dir, name)
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	return path
}

func (c *webClient) requestFile(t *testing.T, id, path, nonce string) {
	t.Helper()
	m, _ := json.Marshal(map[string]any{"type": "web.file", "id": id, "path": path, "nonce": nonce})
	sendV2(t, c.ws, string(m))
}

func (c *webClient) file(t *testing.T, path, reason string) (string, string) {
	t.Helper()
	c.requestFile(t, "term_a", path, "n2")
	if reason != "" {
		m := readV2(t, c.ws, "web.file.error")
		if m["nonce"] != "n2" || m["reason"] != reason || len(m) != 3 {
			t.Fatalf("expected %s, got %v", reason, m["reason"])
		}
		return "", ""
	}
	m := readV2(t, c.ws, "web.file.ready")
	token, _ := m["token"].(string)
	key, err := hex.DecodeString(token)
	p, _ := m["path"].(string)
	name, _ := url.PathUnescape(filepath.Base(p))
	if err != nil || len(key) != 16 || !strings.HasPrefix(p, "/") || m["name"] != name || m["nonce"] != "n2" || len(m) != 5 {
		t.Fatal("bad file reply")
	}
	return "file:" + token, p
}

func webFetch(t *testing.T, client *http.Client, method, path, rng string, status int, media, expected string) {
	t.Helper()
	req, err := http.NewRequest(method, "http://localhost:4100"+path, nil)
	if err != nil {
		t.Fatal(err)
	}
	if rng != "" {
		req.Header.Set("Range", rng)
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatalf("HTTP request failed (%T)", err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil || resp.StatusCode != status || status < 400 && string(data) != expected {
		t.Fatalf("unexpected file reply: %d (wanted %d), %d bytes, %v", resp.StatusCode, status, len(data), err)
	}
	if media != "" && !strings.HasPrefix(resp.Header.Get("Content-Type"), media) {
		t.Fatalf("want %s, got %s", media, resp.Header.Get("Content-Type"))
	}
	if resp.Header.Get("Cache-Control") != "no-store" || resp.Header.Get("X-Content-Type-Options") != "nosniff" {
		t.Fatal("missing file protections")
	}
	if status == 206 && resp.Header.Get("Content-Range") != "bytes 2-5/10" {
		t.Fatal("wrong range")
	}
}

func TestWeb2Files(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "session")
	const name = "页面/示例 #%.html"
	page := webWrite(t, dir, name, "0123456789")
	webWrite(t, dir, "assets/style.css", "body{}")
	webWrite(t, dir, "assets/font.woff2", "font")
	webWrite(t, dir, "页面/app.js", "log()")
	webWrite(t, dir, ".hidden", "private")
	webWrite(t, dir, ".dir/page.html", "private")
	webWrite(t, dir, ".hidden.html", "private")
	webWrite(t, dir, "text.txt", "plain")
	webWrite(t, root, "outside.html", "outside")
	if err := os.Mkdir(filepath.Join(dir, "folder.html"), 0700); err != nil {
		t.Fatal(err)
	}
	for alias, target := range map[string]string{"link.html": "../outside.html", "outside": "..", "indirect.html": ".hidden.html"} {
		if err := os.Symlink(target, filepath.Join(dir, alias)); err != nil {
			t.Fatal(err)
		}
	}
	c := startWebClient(t, webGateway(t, dir))
	token, encoded := c.file(t, "./"+name, "")
	want := "/" + url.PathEscape("页面") + "/" + url.PathEscape("示例 #%.html")
	if encoded != want {
		t.Fatal("file path not URL-ready")
	}
	// Coalesced HTTP request must survive buffering on the file route too.
	conn := c.connect(t, token, "GET "+encoded+" HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n", '+')
	resp, err := http.ReadResponse(bufio.NewReader(conn), nil)
	if err != nil {
		t.Fatal(err)
	}
	data, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	conn.Close()
	if resp.StatusCode != 200 || string(data) != "0123456789" {
		t.Fatal("initial page missing")
	}
	client := c.httpClient(token)
	defer client.CloseIdleConnections()
	webFetch(t, client, "GET", encoded, "", 200, "text/html", "0123456789")
	webFetch(t, client, "HEAD", encoded, "", 200, "text/html", "")
	webFetch(t, client, "GET", encoded, "bytes=2-5", 206, "text/html", "2345")
	webFetch(t, client, "GET", encoded, "bytes=20-25", 416, "", "")
	webFetch(t, client, "GET", "/assets/style.css?v=3", "", 200, "text/css", "body{}")
	webFetch(t, client, "GET", "/assets/font.woff2", "", 200, "font/woff2", "font")
	webFetch(t, client, "GET", "/"+url.PathEscape("页面")+"/app.js", "", 200, "text/javascript", "log()")
	webFetch(t, client, "POST", encoded, "", 405, "", "")
	for _, bad := range []string{"/", "/../outside.html", "/%2e%2e/outside.html", "/..%2Foutside.html", "/assets", "//assets/style.css", "/.hidden", "/%2Ehidden", "/.dir/page.html", "/link.html", "/outside/outside.html", "/indirect.html", "/folder.html"} {
		webFetch(t, client, "GET", bad, "", 404, "", "")
	}
	replacement := webWrite(t, dir, "replacement.html", "changed")
	if err := os.Rename(replacement, page); err != nil {
		t.Fatal(err)
	}
	webFetch(t, client, "GET", encoded, "", 200, "text/html", "changed")
	u := url.URL{Scheme: "file", Path: page}
	for _, path := range []string{page, u.String(), strings.Replace(u.String(), "file:///", "file://localhost/", 1)} {
		_, got := c.file(t, path, "")
		if got != want {
			t.Fatal("different encoded path for same file")
		}
	}
	for _, tc := range []struct{ path, reason string }{
		{"../outside.html", "outside"}, {"a/../../outside.html", "outside"}, {"link.html", "outside"},
		{"no.html", "missing"}, {"text.txt", "kind"}, {"folder.html", "kind"}, {".hidden.html", "kind"},
		{"file://remote/no.html", "kind"}, {"file:///bad%GG.html", "kind"},
	} {
		c.file(t, tc.path, tc.reason)
	}
	// Replacing an asset with a link must not redirect an existing token.
	alias := filepath.Join(dir, "newlink")
	if err := os.Symlink(filepath.Join(root, "outside.html"), alias); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(alias, page); err != nil {
		t.Fatal(err)
	}
	webFetch(t, client, "GET", encoded, "", 404, "", "")
	sendV2(t, c.ws, `{"type":"web.close"}`)
	c.ping(t)
}

func TestWeb2FileRoots(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	webWrite(t, home, "page.htm", "home")
	webWrite(t, home, "other.htm", "other")
	webWrite(t, home, ".hidden/page.html", "private")
	webWrite(t, home, "site/assets/site.css", "css")
	webWrite(t, home, "site/page.html", "site")
	webWrite(t, home, "site/sub/index.html", "index")
	for _, session := range []string{home, filepath.Join(home, "site"), "/"} {
		c := startWebClient(t, webGateway(t, session))
		hidden, p := c.file(t, "~/.hidden/page.html", "")
		if p != "/page.html" {
			t.Fatal("hidden folder leaked into URL")
		}
		site := c.httpClient(hidden)
		webFetch(t, site, "GET", p, "", 200, "text/html", "private")
		webFetch(t, site, "GET", "/other.htm", "", 404, "", "")
		site.CloseIdleConnections()
		token, path := c.file(t, "~/page.htm", "")
		if path != "/page.htm" {
			t.Fatal("wrong home path")
		}
		client := c.httpClient(token)
		webFetch(t, client, "GET", path, "", 200, "text/html", "home")
		webFetch(t, client, "GET", "/other.htm", "", 404, "", "")
		client.CloseIdleConnections()
		token, path = c.file(t, "~/site/sub/index.html", "")
		client = c.httpClient(token)
		if session == filepath.Join(home, "site") {
			if path != "/sub/index.html" {
				t.Fatal("session root not selected")
			}
			webFetch(t, client, "GET", "/assets/site.css", "", 200, "text/css", "css")
		} else {
			if path != "/index.html" {
				t.Fatal("expected file folder root")
			}
			webFetch(t, client, "GET", "/page.html", "", 404, "", "")
		}
		webFetch(t, client, "GET", path, "", 200, "text/html", "index")
		client.CloseIdleConnections()
		c.ws.CloseNow()
	}
}

func TestWeb2HiddenPageRoot(t *testing.T) {
	dir := t.TempDir()
	page := webWrite(t, dir, ".lab/ui/index.html", "index")
	webWrite(t, dir, ".lab/ui/style.css", "css")
	webWrite(t, dir, ".lab/ui/.hidden.html", "private")
	webWrite(t, dir, ".lab/ui/.env/secret", "private")
	webWrite(t, dir, ".lab/other.html", "private")
	webWrite(t, dir, "other.html", "private")
	if err := os.Symlink("..", filepath.Join(dir, ".lab/escape")); err != nil {
		t.Fatal(err)
	}
	c := startWebClient(t, webGateway(t, dir))
	c.file(t, ".lab/ui/.hidden.html", "kind")
	c.file(t, ".lab/escape/other.html", "outside")
	for _, path := range []string{".lab/ui/index.html", page, (&url.URL{Scheme: "file", Path: page}).String()} {
		token, p := c.file(t, path, "")
		if p != "/index.html" {
			t.Fatal("expected the page's own folder as root")
		}
		client := c.httpClient(token)
		webFetch(t, client, "GET", p, "", 200, "text/html", "index")
		webFetch(t, client, "GET", "/style.css", "", 200, "text/css", "css")
		for _, bad := range []string{"/.hidden.html", "/%2eenv/secret", "/other.html", "/../other.html"} {
			webFetch(t, client, "GET", bad, "", 404, "", "")
		}
		client.CloseIdleConnections()
	}
}

func TestWeb2FilePermission(t *testing.T) {
	dir := t.TempDir()
	webWrite(t, dir, "page.html", "index")
	g := webGateway(t, dir)
	g.webOpen = func(root *os.File, name string, flags int) (*os.File, error) {
		switch name {
		case "denied.html":
			return nil, &os.PathError{Op: "open", Err: syscall.EACCES}
		case "privacy.html":
			return nil, syscall.EPERM
		}
		return webOpenAt(root, name, flags)
	}
	c := startWebClient(t, g)
	token, _ := c.file(t, "page.html", "")
	client := c.httpClient(token)
	defer client.CloseIdleConnections()
	for _, name := range []string{"denied.html", "privacy.html"} {
		c.file(t, name, "access")
		webFetch(t, client, "GET", "/"+name, "", 403, "text/plain", "")
	}
}

func TestWeb2FileAccessTimeout(t *testing.T) {
	dir := t.TempDir()
	webWrite(t, dir, "page.html", "index")
	webWrite(t, dir, "blocked.html", "blocked")
	g := webGateway(t, dir)
	type handles struct{ root, file *os.File }
	entered := make(chan handles, 4)
	gate := make(chan struct{})
	release := sync.OnceFunc(func() { close(gate) })
	defer release()
	g.webOpen = func(root *os.File, name string, flags int) (*os.File, error) {
		file, err := webOpenAt(root, name, flags)
		if err == nil && name == "blocked.html" {
			entered <- handles{root, file}
			<-gate
		}
		return file, err
	}
	c := startWebClient(t, g)
	token, _ := c.file(t, "page.html", "")
	start := time.Now()
	conn := c.connect(t, token, "GET /blocked.html HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n", '+')
	pending := map[string]bool{"one": true, "two": true, "three": true}
	for nonce := range pending {
		c.requestFile(t, "term_a", "blocked.html", nonce)
	}
	var opened []handles
	for range 4 {
		select {
		case h := <-entered:
			opened = append(opened, h)
		case <-time.After(time.Second):
			t.Fatal("file operations did not start")
		}
	}
	c.file(t, "page.html", "failed")
	c.ping(t)
	if time.Since(start) > time.Second {
		t.Fatal("blocked reads held up the lease")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 6*time.Second)
	defer cancel()
	for range 3 {
		_, raw, err := c.ws.Read(ctx)
		var m map[string]string
		if err != nil || json.Unmarshal(raw, &m) != nil || m["type"] != "web.file.error" || m["reason"] != "access" || !pending[m["nonce"]] {
			t.Fatal("missing access timeout")
		}
		delete(pending, m["nonce"])
	}
	resp, err := http.ReadResponse(bufio.NewReader(conn), nil)
	if err != nil || resp.StatusCode != 403 || resp.Header.Get("Cache-Control") != "no-store" {
		t.Fatal("blocked asset did not return 403")
	}
	resp.Body.Close()
	if elapsed := time.Since(start); elapsed < 3900*time.Millisecond || elapsed > 5500*time.Millisecond {
		t.Fatalf("unexpected access timeout %v", elapsed)
	}
	// The syscall can remain stuck after the reply and a lease replacement.
	c.open(t)
	c.file(t, "page.html", "failed")
	release()
	waitV2(t, func() bool { return len(webOpenSlots) == 0 })
	for _, h := range opened {
		for _, file := range []*os.File{h.file, h.root} {
			if _, err := file.Stat(); !errors.Is(err, os.ErrClosed) {
				t.Fatal("late result retained a descriptor")
			}
		}
	}
	c.file(t, "page.html", "")
}

func TestWeb2FileTokenLimit(t *testing.T) {
	dir := t.TempDir()
	webWrite(t, dir, "page.html", "one")
	c := startWebClient(t, webGateway(t, dir))
	old, _ := c.file(t, "page.html", "")
	second, _ := c.file(t, "page.html", "")
	for range 15 {
		c.file(t, "page.html", "")
	}
	c.connect(t, old, "", '-')
	c.connect(t, second, "", '+').Close()
	c.open(t)
	c.connect(t, second, "", '-')
}

func TestWeb2FilePinnedRoot(t *testing.T) {
	dir := t.TempDir()
	base := filepath.Join(dir, "site")
	webWrite(t, base, "page.html", "original")
	webWrite(t, dir, "page.html", "outside")
	c := startWebClient(t, webGateway(t, base))
	token, page := c.file(t, "page.html", "")
	if err := os.Rename(base, filepath.Join(dir, "old")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(dir, base); err != nil {
		t.Fatal(err)
	}
	client := c.httpClient(token)
	defer client.CloseIdleConnections()
	webFetch(t, client, "GET", page, "", 200, "text/html", "original")
}

func TestWeb2FolderTimeout(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	page := webWrite(t, dir, "nested/page.html", "file")
	c := startWebClient(t, webGateway(t, dir))
	c.requestFile(t, "term_unknown", "index.html", "unknown")
	if readV2(t, c.ws, "web.file.error")["reason"] != "missing" {
		t.Fatal("unknown session")
	}
	start := time.Now()
	c.requestFile(t, "term_slow", "index.html", "relative")
	c.requestFile(t, "term_slow", page, "absolute")
	c.ping(t)
	if time.Since(start) > time.Second {
		t.Fatal("folder requests stalled the live socket")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 3500*time.Millisecond)
	defer cancel()
	got := map[string]bool{}
	for range 2 {
		_, data, err := c.ws.Read(ctx)
		var m map[string]any
		if err != nil || json.Unmarshal(data, &m) != nil {
			t.Fatal("missing timeout reply")
		}
		switch m["type"] {
		case "web.file.error":
			got["relative"] = m["nonce"] == "relative" && m["reason"] == "failed"
		case "web.file.ready":
			got["absolute"] = m["nonce"] == "absolute" && m["path"] == "/page.html"
		}
	}
	if !got["relative"] || !got["absolute"] || time.Since(start) < 1900*time.Millisecond {
		t.Fatal("wrong lookup timeout handling")
	}
	if c.ping(t) != 3 {
		t.Fatal("wrong request count")
	}
}
