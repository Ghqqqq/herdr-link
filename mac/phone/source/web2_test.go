package main

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/coder/websocket"
)

// A private pipe worker and an actual child-process listener. Count requests
// so a forged internal lookup cannot pass simply by having its reply dropped.
func TestWeb2WorkerProcess(t *testing.T) {
	if os.Getenv("WEB2_TEST_WORKER") != "1" {
		return
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		os.Exit(1)
	}
	defer ln.Close()
	scan := bufio.NewScanner(os.Stdin)
	emit := json.NewEncoder(os.Stdout).Encode
	count := 0
	for scan.Scan() {
		var m map[string]any
		if json.Unmarshal(scan.Bytes(), &m) != nil {
			os.Exit(2)
		}
		switch m["type"] {
		case "conn.open":
			m["type"] = "welcome"
			m["features"] = []string{"feed", "preview"}
			m["child"] = ln.Addr().(*net.TCPAddr).Port
		case "session.folder":
			count++
			switch m["id"] {
			case "term_slow":
				continue
			case "term_unknown":
			default:
				m["path"] = os.Getenv("WEB2_TEST_DIR")
			}
		case "ping":
			m["type"], m["count"] = "pong", count
		case "conn.close":
			continue
		default:
			m["type"] = "unexpected"
		}
		emit(m)
	}
}

func webGateway(t *testing.T, dir string) *browserGateway {
	t.Helper()
	g := newV2Gateway(t)
	g.previewHost = "127.0.0.1"
	g.openPreview = func() (net.Listener, error) { return net.Listen("tcp4", "127.0.0.1:0") }
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	g.v2.command = func(ctx context.Context) *exec.Cmd {
		cmd := exec.CommandContext(ctx, exe, "-test.run=^TestWeb2WorkerProcess$")
		cmd.Env = []string{"WEB2_TEST_WORKER=1", "WEB2_TEST_DIR=" + dir, "GORACE=atexit_sleep_ms=0"}
		return cmd
	}
	return g
}

type webClient struct {
	ws           *websocket.Conn
	addr, ticket string
	child        int
}

func startWebClient(t *testing.T, g *browserGateway) *webClient {
	t.Helper()
	ws := dialLive(t, g, "v2")
	welcome := readV2(t, ws, "welcome")
	features := welcome["features"].([]any)
	if !slices.Equal(features, []any{"feed", "preview", "web"}) {
		t.Fatal("features changed")
	}
	c := &webClient{ws: ws, child: int(welcome["child"].(float64))}
	c.open(t)
	return c
}

func (c *webClient) open(t *testing.T) {
	t.Helper()
	sendV2(t, c.ws, `{"type":"web.open","nonce":"n1"}`)
	m := readV2(t, c.ws, "web.ready")
	c.ticket, _ = m["ticket"].(string)
	key, err := hex.DecodeString(c.ticket)
	port := int(m["port"].(float64))
	if m["nonce"] != "n1" || len(key) != 24 || err != nil || port < 1024 || port > 65535 {
		t.Fatal("bad web.ready")
	}
	hosts := m["hosts"].([]any)
	if len(hosts) > 16 {
		t.Fatal("too many hosts")
	}
	seen := map[string]bool{}
	for _, raw := range hosts {
		host := raw.(string)
		if host == "" || seen[strings.ToLower(host)] {
			t.Fatal("invalid or duplicate host")
		}
		seen[strings.ToLower(host)] = true
		if ip, e := netip.ParseAddr(host); e == nil && (!ip.Is4() || !ip.IsPrivate()) {
			t.Fatal("non-private host")
		}
	}
	c.addr = net.JoinHostPort("127.0.0.1", strconv.Itoa(port))
}

func (c *webClient) ping(t *testing.T) int {
	t.Helper()
	sendV2(t, c.ws, `{"type":"ping","t":7}`)
	return int(readV2(t, c.ws, "pong")["count"].(float64))
}

func (c *webClient) dial(t *testing.T) *net.TCPConn {
	t.Helper()
	conn, err := net.DialTimeout("tcp4", c.addr, 2*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { conn.Close() })
	conn.SetDeadline(time.Now().Add(9 * time.Second))
	return conn.(*net.TCPConn)
}

func (c *webClient) connect(t *testing.T, target, extra string, want byte) *net.TCPConn {
	t.Helper()
	conn := c.dial(t)
	if _, err := io.WriteString(conn, "HL1 "+c.ticket+" "+target+"\n"+extra); err != nil {
		t.Fatal(err)
	}
	checkWebStatus(t, conn, want)
	return conn
}

func checkWebStatus(t *testing.T, conn net.Conn, want byte) {
	t.Helper()
	var b [1]byte
	if _, err := io.ReadFull(conn, b[:]); err != nil || b[0] != want {
		t.Fatalf("want %c, got %q, err %v", want, b, err)
	}
	if want == '-' {
		expectWebClosed(t, conn)
	}
}

func expectWebClosed(t *testing.T, conn net.Conn) {
	t.Helper()
	conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	var b [1]byte
	n, err := conn.Read(b[:])
	if n != 0 || err == nil || errors.Is(err, os.ErrDeadlineExceeded) {
		t.Fatalf("still connected: %d, %v", n, err)
	}
}

func TestWeb2StrictMessages(t *testing.T) {
	g := webGateway(t, t.TempDir())
	c := startWebClient(t, g)
	for _, line := range []string{
		`{"type":"web.open","nonce":7}`, `{"type":"web.open","nonce":null}`,
		`{"type":"web.open","Nonce":"n1"}`, `{"type":"web.open","nonce":"x","NONCE":"y"}`,
		`{"type":"web.open","nonce":"a","no\u006ece":"b"}`, `{"type":"web.open","nonce":""}`,
		`{"type":"web.open","nonce":"` + strings.Repeat("x", 97) + `"}`,
		`{"type":"web.open","nonce":"n1"}` + strings.Repeat(" ", 1024),
		`{"type":"web.watch","on":null}`, `{"type":"web.watch","on":"true"}`,
		`{"type":"web.watch","on":true,"on":false}`, `{"type":"web.watch","ON":false}`,
		`{"type":"web.watch"}`, `{"type":"web.close","on":false}`,
		`{"type":"web.file","nonce":"x","id":"term_a","path":null}`,
		`{"type":"web.file","nonce":"x","id":"term_a","path":"x","Path":"y"}`,
		`{"type":"web.file","nonce":"x","id":"term_a","path":"x","path":"y"}`,
		`{"type":"web.file","nonce":"x","id":{},"path":"x"}`,
		`{"type":"web.file","nonce":"x","id":"other","path":"x"}`,
		`{"type":"web.file","nonce":"x","id":"term_` + strings.Repeat("x", 97) + `","path":"x"}`,
		`{"type":"web.file","nonce":"x","id":"term_a","path":"` + strings.Repeat("x", 4097) + `"}`,
		`{"type":"web.file","nonce":"x","id":"term_a","path":"x\u0000.html"}`,
		`{"type":"web.file","id":"term_a","path":"x"}`,
	} {
		sendV2(t, c.ws, line)
		if readV2(t, c.ws, "error")["code"] != "invalid" {
			t.Fatal("wrong validation code")
		}
	}
	sendV2(t, c.ws, `{"type":"web.future"}`)
	sendV2(t, c.ws, `{"type":"session.folder","id":"term_a","nonce":"forged_01"}`)
	if c.ping(t) != 0 {
		t.Fatal("phone issued a private request")
	}
	c.connect(t, "1", "", '-') // invalid frames didn't replace the lease
	sendV2(t, c.ws, `{"type":"web.close"}`)
	sendV2(t, c.ws, `{"type":"web.file","nonce":"x","id":"term_a","path":"page.html"}`)
	if readV2(t, c.ws, "web.file.error")["reason"] != "failed" {
		t.Fatal("file without lease")
	}

	bad := webGateway(t, "")
	bad.openPreview = func() (net.Listener, error) { return nil, net.ErrClosed }
	ws := dialLive(t, bad, "v2")
	readV2(t, ws, "welcome")
	sendV2(t, ws, `{"type":"web.open","nonce":"n2"}`)
	m := readV2(t, ws, "web.error")
	if m["nonce"] != "n2" || m["message"] == nil {
		t.Fatal("missing open error")
	}
}

func TestWeb2Watch(t *testing.T) {
	t.Parallel()
	g := webGateway(t, "")
	var scans atomic.Int32
	g.webPorts.list = func(own bool) (map[int]bool, error) {
		if own {
			return map[int]bool{1025: true}, nil
		}
		ports := map[int]bool{1023: true, 65536: true}
		n := scans.Add(1)
		if n <= 2 {
			for p := 1024; p < 1100; p++ {
				ports[p] = true
			}
		} else if n == 3 {
			ports[65535] = true
		}
		return ports, nil
	}
	c := startWebClient(t, g)
	if scans.Load() != 0 {
		t.Fatal("scan while off")
	}
	sendV2(t, c.ws, `{"type":"web.watch","on":true}`)
	first := readV2(t, c.ws, "web.ports")["ports"].([]any)
	if len(first) != 64 || first[0] != float64(1024) || first[1] != float64(1026) || first[63] != float64(1088) {
		t.Fatal("bad filtering or order")
	}
	sendV2(t, c.ws, `{"type":"web.watch","on":true}`)
	time.Sleep(3200 * time.Millisecond)
	c.ping(t) // no duplicate message on the unchanged second poll
	if scans.Load() != 2 {
		t.Fatal("wrong watch cadence")
	}
	if !slices.Equal(readV2(t, c.ws, "web.ports")["ports"].([]any), []any{float64(65535)}) {
		t.Fatal("change missing")
	}
	sendV2(t, c.ws, `{"type":"web.watch","on":false}`)
	c.ping(t)
	time.Sleep(3200 * time.Millisecond)
	if scans.Load() != 3 {
		t.Fatal("scan after stop")
	}
	sendV2(t, c.ws, `{"type":"web.watch","on":true}`)
	if got, ok := readV2(t, c.ws, "web.ports")["ports"].([]any); !ok || len(got) != 0 {
		t.Fatal("missing empty snapshot")
	}
}

func TestWeb2WatchDoesNotOverlap(t *testing.T) {
	g := webGateway(t, "")
	begun, release := make(chan struct{}, 2), make(chan struct{})
	var calls atomic.Int32
	g.webPorts.list = func(own bool) (map[int]bool, error) {
		if own {
			return nil, nil
		}
		n := calls.Add(1)
		begun <- struct{}{}
		<-release
		return map[int]bool{3000 + int(n): true}, nil
	}
	c := startWebClient(t, g)
	sendV2(t, c.ws, `{"type":"web.watch","on":true}`)
	select {
	case <-begun:
	case <-time.After(2 * time.Second):
		close(release)
		t.Fatal("scan never began")
	}
	sendV2(t, c.ws, `{"type":"web.watch","on":false}`)
	sendV2(t, c.ws, `{"type":"web.watch","on":true}`)
	c.ping(t)
	select {
	case <-begun:
		close(release)
		t.Fatal("overlap")
	case <-time.After(50 * time.Millisecond):
	}
	close(release)
	if !slices.Equal(readV2(t, c.ws, "web.ports")["ports"].([]any), []any{float64(3002)}) {
		t.Fatal("obsolete snapshot")
	}
}

func TestWeb2RealPorts(t *testing.T) {
	g := webGateway(t, "")
	c := startWebClient(t, g)
	ln, err := net.Listen("tcp6", "[::1]:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	self := ln.Addr().(*net.TCPAddr).Port
	own, err := webListeningPorts(true)
	if err != nil || !own[self] || !own[c.child] {
		t.Fatalf("missing owned TCP ports (self=%v child=%v err=%v)", own[self], own[c.child], err)
	}
	c.connect(t, strconv.Itoa(self), "", '-')
	c.connect(t, strconv.Itoa(c.child), "", '-')
	c.connect(t, strings.Split(c.addr, ":")[1], "", '-')
	cpu := func() time.Duration {
		var usage syscall.Rusage
		if syscall.Getrusage(syscall.RUSAGE_SELF, &usage) != nil {
			t.Fatal("rusage")
		}
		return time.Duration(usage.Utime.Nano() + usage.Stime.Nano())
	}
	start := cpu()
	for range 5 {
		all, e := webListeningPorts(false)
		if e != nil || !all[self] || !all[c.child] {
			t.Fatalf("missing user TCP ports (self=%v child=%v err=%v)", all[self], all[c.child], e)
		}
	}
	t.Logf("mean CPU per user listener snapshot %v", (cpu()-start)/5)
	sendV2(t, c.ws, `{"type":"web.watch","on":true}`)
	ports := readV2(t, c.ws, "web.ports")["ports"].([]any)
	if len(ports) > 64 {
		t.Fatal("too many ports")
	}
	prev := 1023
	for _, v := range ports {
		p := int(v.(float64))
		if own[p] || p <= prev || p > 65535 {
			t.Fatal("bad live port list")
		}
		prev = p
	}
}
