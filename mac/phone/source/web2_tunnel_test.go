package main

import (
	"bufio"
	"bytes"
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
)

// The fixture's upstream servers live in this test process. Represent them
// as separate applications here; TestWeb2RealPorts uses the actual PID tree.
func webTunnelGateway(t *testing.T) *browserGateway {
	g := webGateway(t, "")
	g.webPorts.list = func(bool) (map[int]bool, error) { return nil, nil }
	return g
}

func (c *webClient) httpClient(target string) *http.Client {
	return &http.Client{Timeout: 8 * time.Second, Transport: &http.Transport{
		DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			var d net.Dialer
			conn, err := d.DialContext(ctx, "tcp4", c.addr)
			if err != nil {
				return nil, err
			}
			conn.SetDeadline(time.Now().Add(8 * time.Second))
			var b [1]byte
			if _, err = io.WriteString(conn, "HL1 "+c.ticket+" "+target+"\n"); err == nil {
				_, err = io.ReadFull(conn, b[:])
			}
			if err != nil || b[0] != '+' {
				conn.Close()
				return nil, fmt.Errorf("tunnel refused: %v", err)
			}
			conn.SetDeadline(time.Time{})
			return conn, nil
		},
	}}
}

func TestWeb2TunnelHTTP(t *testing.T) {
	c := startWebClient(t, webTunnelGateway(t))
	body := bytes.Repeat([]byte("form="), 1<<20)
	release := make(chan struct{})
	var unblock sync.Once
	streamDone := func() { unblock.Do(func() { close(release) }) }
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/post":
			data, err := io.ReadAll(r.Body)
			if r.Method != "POST" || err != nil || !bytes.Equal(data, body) || r.Header.Get("Cookie") != "session=test" {
				w.WriteHeader(400)
				return
			}
			io.WriteString(w, "sent")
		case "/stream":
			fmt.Fprintln(w, "one")
			w.(http.Flusher).Flush()
			select {
			case <-release:
			case <-r.Context().Done():
				return
			}
			fmt.Fprintln(w, "two")
		case "/socket":
			ws, err := websocket.Accept(w, r, nil)
			if err != nil {
				return
			}
			defer ws.CloseNow()
			kind, data, err := ws.Read(r.Context())
			if err == nil {
				ws.Write(r.Context(), kind, data)
			}
		default:
			io.WriteString(w, r.Host+" "+r.URL.RequestURI())
		}
	}))
	defer server.Close()
	defer streamDone()
	u, _ := url.Parse(server.URL)
	port := u.Port()
	host := "localhost:" + port
	// Send the HTTP request and early data without waiting for '+'.
	raw := c.connect(t, port, "GET /page?q=%2F HTTP/1.1\r\nHost: "+host+"\r\nConnection: close\r\n\r\n", '+')
	resp, err := http.ReadResponse(bufio.NewReader(raw), nil)
	if err != nil {
		t.Fatal(err)
	}
	data, err := io.ReadAll(resp.Body)
	resp.Body.Close()
	if err != nil || string(data) != host+" /page?q=%2F" {
		t.Fatal("lost or rewrote browser bytes")
	}
	raw.Close()

	client := c.httpClient(port)
	defer client.CloseIdleConnections()
	req, _ := http.NewRequest("POST", "http://"+host+"/post", bytes.NewReader(body))
	req.Header.Set("Cookie", "session=test")
	resp, err = client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	data, err = io.ReadAll(resp.Body)
	resp.Body.Close()
	if err != nil || resp.StatusCode != 200 || string(data) != "sent" {
		t.Fatal("5 MiB upload changed")
	}

	resp, err = client.Get("http://" + host + "/stream")
	if err != nil {
		t.Fatal(err)
	}
	reader := bufio.NewReader(resp.Body)
	if line, e := reader.ReadString('\n'); e != nil || line != "one\n" || len(resp.TransferEncoding) != 1 || resp.TransferEncoding[0] != "chunked" {
		t.Fatal("initial chunk buffered or re-encoded")
	}
	streamDone()
	data, err = io.ReadAll(reader)
	resp.Body.Close()
	if err != nil || string(data) != "two\n" {
		t.Fatal("stream incomplete")
	}

	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	ws, _, err := websocket.Dial(ctx, "ws://"+host+"/socket", &websocket.DialOptions{HTTPClient: client})
	if err != nil {
		t.Fatal(err)
	}
	defer ws.CloseNow()
	if err := ws.Write(ctx, websocket.MessageBinary, body[:4096]); err != nil {
		t.Fatal(err)
	}
	kind, echo, err := ws.Read(ctx)
	if err != nil || kind != websocket.MessageBinary || !bytes.Equal(echo, body[:4096]) {
		t.Fatal("websocket echo failed")
	}
}

var webPorts atomic.Uint32

// webFree gives a port below those the system hands out by itself. One of
// those is no sooner free than another test listens there, on the same address
// or with the same number on the other one, which the gateway tries as well.
func webFree(t *testing.T) int {
	t.Helper()
	for range 200 {
		port := 20000 + int(uint32(os.Getpid())*37+webPorts.Add(1))%20000
		free := true
		for _, ip := range []string{"127.0.0.1", "::1"} {
			ln, err := net.ListenTCP("tcp", &net.TCPAddr{IP: net.ParseIP(ip), Port: port})
			if err != nil {
				free = false
				continue
			}
			ln.Close()
		}
		if free {
			return port
		}
	}
	t.Fatal("no free port")
	return 0
}

func webListen(t *testing.T, network string) *net.TCPListener {
	t.Helper()
	host := "127.0.0.1"
	if network == "tcp6" {
		host = "::1"
	}
	ln, err := net.ListenTCP(network, &net.TCPAddr{IP: net.ParseIP(host), Port: webFree(t)})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	ln.SetDeadline(time.Now().Add(5 * time.Second))
	return ln
}

func webPort(ln net.Listener) string { return strconv.Itoa(ln.Addr().(*net.TCPAddr).Port) }

func webAccept(t *testing.T, ln *net.TCPListener) *net.TCPConn {
	t.Helper()
	conn, e := ln.AcceptTCP()
	if e != nil {
		t.Fatal(e)
	}
	conn.SetDeadline(time.Now().Add(4 * time.Second))
	t.Cleanup(func() { conn.Close() })
	return conn
}

func TestWeb2TunnelHalfClose(t *testing.T) {
	c := startWebClient(t, webTunnelGateway(t))
	for _, network := range []string{"tcp4", "tcp6"} {
		ln := webListen(t, network)
		a := c.connect(t, webPort(ln), "", '+')
		b := webAccept(t, ln)
		if network == "tcp6" {
			a, b = b, a
		}
		for range 2 {
			if _, e := io.WriteString(a, "final"); e != nil {
				t.Fatal(e)
			}
			if e := a.CloseWrite(); e != nil {
				t.Fatal(e)
			}
			data, e := io.ReadAll(b)
			if e != nil || string(data) != "final" {
				t.Fatal("half-close or return path lost")
			}
			a, b = b, a
		}
	}
}

func TestWeb2TunnelRefusals(t *testing.T) {
	t.Parallel()
	g := webTunnelGateway(t)
	g.webWait = time.Second
	var refused atomic.Bool
	g.check = fakeCheck(func(_ context.Context, remote string) bool { return remote == "pipe" || !refused.Load() })
	c := startWebClient(t, g)
	ln := webListen(t, "tcp4")
	port := webPort(ln)
	refused.Store(true)
	c.connect(t, port, "", '-')
	refused.Store(false)
	bad := *c
	bad.ticket = strings.Repeat("0", 48)
	bad.connect(t, port, "", '-')
	for _, target := range []string{"0", "80", "1023", "65536", "-1", "+1024", "0" + port, "127.0.0.1:" + port, port + " ", "file:bad", ""} {
		c.connect(t, target, "", '-')
	}
	conn := c.dial(t)
	io.WriteString(conn, "HL1 "+c.ticket+" "+strings.Repeat("0", 129))
	checkWebStatus(t, conn, '-')
	ln.Close()
	c.connect(t, port, "", '-')
	conn = c.dial(t)
	start := time.Now()
	io.WriteString(conn, "HL1 ")
	checkWebStatus(t, conn, '-')
	if d := time.Since(start); d < 700*time.Millisecond || d > 3*time.Second {
		t.Fatalf("line deadline %v", d)
	}
}

func TestWeb2TunnelLimit(t *testing.T) {
	c := startWebClient(t, webTunnelGateway(t))
	// All accepted but unfinished handshakes count toward the ceiling.
	var held []*net.TCPConn
	for range 128 {
		conn := c.dial(t)
		io.WriteString(conn, "H")
		held = append(held, conn)
	}
	checkWebStatus(t, c.dial(t), '-')
	sendV2(t, c.ws, `{"type":"web.close"}`)
	c.ping(t)
	for _, conn := range held {
		expectWebClosed(t, conn)
	}
}

func TestWeb2TunnelLifetime(t *testing.T) {
	for _, mode := range []string{"replace", "close", "disconnect", "supersede", "revoke"} {
		t.Run(mode, func(t *testing.T) {
			g := webTunnelGateway(t)
			c := startWebClient(t, g)
			ln := webListen(t, "tcp4")
			oldAddr, oldTicket := c.addr, c.ticket
			var sockets []net.Conn
			for range 3 {
				sockets = append(sockets, c.connect(t, webPort(ln), "", '+'), webAccept(t, ln))
			}
			switch mode {
			case "replace":
				c.open(t)
				if c.ticket == oldTicket {
					t.Fatal("ticket reused")
				}
				old := *c
				old.ticket = oldTicket
				old.connect(t, webPort(ln), "", '-')
			case "close":
				sendV2(t, c.ws, `{"type":"web.close"}`)
				c.ping(t)
			case "disconnect":
				c.ws.CloseNow()
			case "supersede":
				other := dialLive(t, g, "v2")
				readV2(t, other, "welcome")
			case "revoke":
				g.owner.change(control{Action: "pause"})
				closedV2(t, c.ws)
			}
			for _, s := range sockets {
				expectWebClosed(t, s)
			}
			if mode != "replace" || oldAddr != c.addr {
				waitV2(t, func() bool {
					conn, err := net.DialTimeout("tcp4", oldAddr, time.Second)
					if err != nil {
						return true
					}
					conn.Close()
					return false
				})
			}
		})
	}
}
