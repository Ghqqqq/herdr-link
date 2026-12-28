package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"github.com/coder/websocket"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func fakeCheck(allowed func(context.Context, string) bool) func(context.Context, string) (string, nodeAccess) {
	return func(ctx context.Context, remote string) (string, nodeAccess) {
		if allowed(ctx, remote) {
			return "iphone", accessAllowed
		}
		return "", accessDenied
	}
}

func fakeGateway() *browserGateway {
	return &browserGateway{host: "100.64.0.5", owner: &hub{peers: map[string]device{"iphone": {ID: "iphone"}}, wake: make(chan struct{}, 1), online: true, user: 42, permission: permission{Owner: 42, Device: "iphone", Enabled: true}},
		check:   fakeCheck(func(context.Context, string) bool { return true }),
		command: func(ctx context.Context) *exec.Cmd { return exec.CommandContext(ctx, "/bin/cat") }}
}
func TestSiteAccess(t *testing.T) {
	g := fakeGateway()
	for _, tt := range []struct {
		method, host, uri, origin string
		auth                      bool
		status                    int
	}{
		{"GET", g.host, "/icon.png", "", false, 403},
		{"GET", "unknown", "/icon.png", "", true, 403},
		{"POST", g.host, "/icon.png", "", true, 403},
		{"GET", g.host, "/icon.png?secret=ignored", "", true, 403},
		{"GET", g.host, "/v1/live", "", true, 403},
		{"GET", g.host, "/v1/live", "https://unexpected.invalid", true, 403},
		{"GET", g.host, "/state.json", "", true, 404},
		{"GET", g.host, "/icon.png", "", true, 200},
	} {
		g.check = fakeCheck(func(context.Context, string) bool { return tt.auth })
		r := httptest.NewRequest(tt.method, tt.uri, nil)
		r.Host = tt.host
		if tt.origin != "" {
			r.Header.Set("Origin", tt.origin)
		}
		w := httptest.NewRecorder()
		g.ServeHTTP(w, r)
		if w.Code != tt.status || w.Header().Get("X-Frame-Options") != "DENY" || !strings.Contains(w.Header().Get("Content-Security-Policy"), "frame-ancestors 'none'") {
			t.Fatalf("%s %s / %d want %d", tt.host, tt.uri, w.Code, tt.status)
		}
	}
}
func TestWebsocket(t *testing.T) {
	for _, native := range []bool{false, true} {
		g := fakeGateway()
		g.owner.root = t.TempDir()
		s := httptest.NewUnstartedServer(g)
		g.host = s.Listener.Addr().String()
		s.Start()
		ctx, cancel := context.WithTimeout(t.Context(), 4*time.Second)
		opts := &websocket.DialOptions{HTTPHeader: http.Header{}}
		if native {
			opts.HTTPHeader.Set("X-Herdr-Client", "ios-v1")
		} else {
			opts.HTTPHeader.Set("Origin", "http://"+g.host)
		}
		c, _, err := websocket.Dial(ctx, "ws://"+g.host+"/v1/live", opts)
		if err != nil {
			t.Fatal(err)
		}
		// cat here only echoes a JSON line through the fixed test process.
		if err = c.Write(ctx, websocket.MessageText, []byte("{\n \"type\": \"refresh\"}")); err != nil {
			t.Fatal(err)
		}
		_, b, err := c.Read(ctx)
		if err != nil || string(b) != `{"type":"refresh"}` {
			t.Fatalf("read %q err %v", b, err)
		}
		g.owner.change(control{Action: "pause"})
		if _, _, err = c.Read(ctx); err == nil || ctx.Err() != nil {
			t.Fatal("connection not closed on pause")
		}
		c.CloseNow()
		s.Close()
		cancel()
	}
}
func TestOnlyCurrentPhoneAddress(t *testing.T) {
	h := fakeGateway().owner
	h.peers = map[string]device{"iphone": {ID: "iphone", IP: "100.64.0.7"}}
	if !h.isPhoneIP("100.64.0.7") || h.isPhoneIP("100.64.0.8") {
		t.Fatal("peer filter")
	}
	h.Enabled = false
	if h.isPhoneIP("100.64.0.7") {
		t.Fatal("paused")
	}
}

// Compiled only into the local development test binary. The synthetic
// laboratory uses a non-executing echo program in place of all shells.
func TestInteractiveFixture(t *testing.T) {
	lab := os.Getenv("HD_TOUCH_LAB")
	if lab == "" {
		t.Skip("integration lab only")
	}
	if !strings.Contains(lab, "/work/lab.") || os.Getenv("HERDR_SOCKET_PATH") != filepath.Join(lab, "herdr/herdr.sock") {
		t.Fatal("invalid lab")
	}
	if _, e := os.Stat(filepath.Join(lab, "echo-only")); e != nil {
		t.Fatal("non-executing fixture required")
	}
	g := fakeGateway()
	g.host = "127.0.0.1:19436"
	g.previewHost = "127.0.0.1"
	g.previewAllowed = func(s string) bool { return s == "http://127.0.0.1:19437" || s == "http://localhost:19437" }
	g.openPreview = func() (net.Listener, error) { return net.Listen("tcp4", "127.0.0.1:0") }
	g.command = func(ctx context.Context) *exec.Cmd {
		c := exec.CommandContext(ctx, "/opt/homebrew/bin/python3", "-I", "-B", "-u", filepath.Join(lab, "desk/phone_api.py"))
		c.Env = []string{"HOME=" + lab, "PATH=/usr/bin:/bin:/opt/homebrew/bin", "LANG=en_US.UTF-8", "XDG_CONFIG_HOME=" + lab, "HERDR_SOCKET_PATH=" + filepath.Join(lab, "herdr/herdr.sock"), "HERDR_HANDHELD=1"}
		return c
	}
	l, e := net.Listen("tcp4", g.host)
	if e != nil {
		t.Fatal(e)
	}
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v1/live" {
			g.ServeHTTP(w, r)
			return
		}
		// Preview the same asset allowlist while composing, without recompiling.
		item, ok := assets[r.URL.Path]
		if !ok || r.Host != g.host {
			http.NotFound(w, r)
			return
		}
		data, er := os.ReadFile(filepath.Join("web", item[0]))
		if er != nil {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", item[1])
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; manifest-src 'self'; connect-src 'self' ws://"+g.host+"; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
		w.Write(data)
	})}
	go srv.Serve(l)
	t.Log("isolated local test ready")
	for i := 0; i < 3600; i++ {
		if _, er := os.Stat(filepath.Join(lab, "finish")); er == nil {
			break
		}
		time.Sleep(time.Second)
	}
	srv.Close()
}
func TestAppAssets(t *testing.T) {
	g := fakeGateway()
	before, after := 0, 0
	for uri, desc := range assets {
		plain, err := ui.ReadFile("web/" + desc[0])
		if err != nil {
			t.Fatal(err)
		}
		req := httptest.NewRequest("GET", uri, nil)
		req.Host = g.host
		req.Header.Set("Accept-Encoding", "deflate, gzip")
		w := httptest.NewRecorder()
		g.ServeHTTP(w, req)
		if w.Code != 200 {
			t.Fatalf("asset %s missing", uri)
		}
		payload := w.Body.Bytes()
		if !strings.HasPrefix(desc[1], "image/") {
			before += len(plain)
			after += len(payload)
		}
		if w.Header().Get("Content-Encoding") == "gzip" {
			z, e := gzip.NewReader(bytes.NewReader(payload))
			if e != nil {
				t.Fatal(e)
			}
			payload, e = io.ReadAll(z)
			z.Close()
			if e != nil {
				t.Fatal(e)
			}
		}
		if !bytes.Equal(plain, payload) {
			t.Fatalf("bad asset %v", uri)
		}
	}
	if after*2 > before {
		t.Fatalf("insufficient size reduction")
	}
	t.Logf("UI code bytes %d -> %d", before, after)
}
