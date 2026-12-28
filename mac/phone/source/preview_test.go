package main

import (
	"context"
	"encoding/json"
	"github.com/coder/websocket"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestPreviewTarget(t *testing.T) {
	for _, x := range []string{"http://localhost:3000", "http://127.0.0.1:8080", "https://[::1]:8443", "http://0.0.0.0:4567"} {
		if _, err := loopOrigin(x); err != nil {
			t.Fatal(x)
		}
	}
	for _, x := range []string{"http://localhost:80", "http://localhost:0", "http://localhost:65536", "https://localhost:8090/evil", "file:///etc", "http://localhost.attacker.invalid:7890", "http://user:pw@localhost:8080", "http://192.168.1.2:3000", "http://127.0.0.2:5173", "http://localhost:08080", "ws://localhost:5173", "http://[::ffff:127.0.0.1]:8000", "http://localhost:9000?x=3", "http://localhost:9000#test", "http://127.0.0.1:8080\\foo", "http://100.64.0.5:4896"} {
		if _, err := loopOrigin(x); err == nil {
			t.Errorf("unexpected origin: %s", x)
		}
	}
}
func TestPreviewLease(t *testing.T) {
	var hits atomic.Int32
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		if r.Header.Get("X-Herdr-Ticket") != "" || strings.Contains(r.Header.Get("Cookie"), previewCookie) {
			t.Error("credential sent to local site")
		}
		switch r.URL.Path {
		case "/away":
			http.Redirect(w, r, "https://outside.invalid/", 302)
		case "/go":
			http.Redirect(w, r, "http://"+r.Host+"/next", 302)
		case "/socket":
			ws, err := websocket.Accept(w, r, nil)
			if err != nil {
				return
			}
			defer ws.CloseNow()
			for {
				kind, b, e := ws.Read(r.Context())
				if e != nil {
					return
				}
				if ws.Write(r.Context(), kind, b) != nil {
					return
				}
			}
		default:
			w.Header().Set("Access-Control-Allow-Origin", "*")
			w.Header().Set("Set-Cookie", previewCookie+"=override; Path=/")
			io.WriteString(w, r.Method+" "+r.URL.RequestURI())
		}
	}))
	defer upstream.Close()
	g := fakeGateway()
	var paired atomic.Bool
	paired.Store(true)
	g.check = fakeCheck(func(context.Context, string) bool { return paired.Load() })
	g.previewHost = "127.0.0.1"
	g.openPreview = func() (net.Listener, error) { return net.Listen("tcp4", "127.0.0.1:0") }
	client := &http.Client{Timeout: 3 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	for _, writes := range []bool{false, true} {
		lease, s := g.startPreview(t.Context(), func() bool { return true }, "iphone", previewRequest{Nonce: "n", Origin: upstream.URL, AllowWrites: writes})
		if lease == nil || s.Type != "preview.ready" || s.PreviewPort == 0 {
			t.Fatal("no lease")
		}
		defer lease.close()
		addr := "http://127.0.0.1:" + strconv.Itoa(s.PreviewPort)
		call := func(method, path, key, origin string, code int) string {
			t.Helper()
			req, _ := http.NewRequest(method, addr+path, nil)
			if key != "" {
				req.AddCookie(&http.Cookie{Name: previewCookie, Value: key})
			}
			if origin != "" {
				req.Header.Set("Origin", origin)
			}
			resp, err := client.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			defer resp.Body.Close()
			raw, _ := io.ReadAll(resp.Body)
			if resp.StatusCode != code || resp.Header.Get("Access-Control-Allow-Origin") != "" || strings.Contains(resp.Header.Get("Set-Cookie"), previewCookie) {
				t.Fatalf("bad response %d: %s", resp.StatusCode, path)
			}
			if code == 302 {
				return resp.Header.Get("Location")
			}
			return string(raw)
		}
		call("GET", "/", "", "", 403)
		call("GET", "/", "wrong", "", 403)
		paired.Store(false)
		call("GET", "/", s.Ticket, "", 403)
		paired.Store(true)
		call("GET", "/", s.Ticket, "http://unexpected.invalid", 403)
		if body := call("GET", "/file?q=demo", s.Ticket, "", 200); body != "GET /file?q=demo" {
			t.Error("relative asset or query lost")
		}
		if call("GET", "/go", s.Ticket, "", 302) != addr+"/next" {
			t.Error("redirect not bound")
		}
		call("GET", "/away", s.Ticket, "", 502)
		call("POST", "/", s.Ticket, "", 405)
		if writes {
			call("POST", "/", s.Ticket, addr, 200)
			ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
			defer cancel()
			opts := &websocket.DialOptions{HTTPHeader: http.Header{"Origin": {addr}, "Cookie": {previewCookie + "=" + s.Ticket}}}
			ws, _, e := websocket.Dial(ctx, "ws"+strings.TrimPrefix(addr, "http")+"/socket", opts)
			if e != nil {
				t.Fatal(e)
			}
			if ws.Write(ctx, websocket.MessageText, []byte("hot-reload")) != nil {
				t.Fatal("socket write failed")
			}
			_, b, e := ws.Read(ctx)
			if e != nil || string(b) != "hot-reload" {
				t.Fatal("no preview websocket echo")
			}
			lease.close()
			if _, _, e = ws.Read(ctx); e == nil || ctx.Err() != nil {
				t.Fatal("websocket must close with lease")
			}
			ws.CloseNow()
		} else {
			call("POST", "/", s.Ticket, addr, 405)
			lease.close()
		}
		if resp, err := client.Get(addr); err == nil {
			resp.Body.Close()
			t.Error("listener remained open")
		}
	}
	if hits.Load() != 8 {
		t.Fatalf("unexpected upstream traffic %d", hits.Load())
	}
}
func TestPreviewEvents(t *testing.T) {
	req, ok := parsePreview([]byte(`{"type":"preview.open","nonce":"q","origin":"http://localhost:8080"}`))
	if !ok || req.Nonce != "q" {
		t.Fatal("preview unavailable")
	}
	raw, _ := json.Marshal(map[string]string{"type": "input", "text": "preview.open"})
	if _, ok := parsePreview(raw); ok {
		t.Fatal("intercepted a terminal command")
	}
}
