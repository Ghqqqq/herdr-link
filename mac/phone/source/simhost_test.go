package main

// Simulator-only adapters. TestSimHost is run from the separately built
// test binary. No init, flag, listener or identity override in the app.
import (
	"bufio"
	"cmp"
	"context"
	"flag"
	"fmt"
	"go/build"
	"io"
	"math/rand/v2"
	"net"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/coder/websocket"
)

const simEnabled = "HERDR_QA_SIMHOST_LOOPBACK_V2"
const simAddress = "127.0.0.1"

func TestV2SimhostNotShipped(t *testing.T) {
	ctx := build.Default
	ctx.BuildTags = []string{"ts_omit_peerapiserver"}
	p, err := ctx.ImportDir(".", 0)
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range append(p.GoFiles, p.CgoFiles...) {
		data, err := os.ReadFile(name)
		if err != nil {
			t.Fatal(err)
		}
		for _, token := range []string{simEnabled, "simListen(", "--simhost", "net.Listen(", "net.ListenTCP("} {
			if strings.Contains(string(data), token) {
				t.Fatalf("test flag or kernel listener in shipped source %s: %s", name, token)
			}
		}
	}
}

func TestV2SimhostPaths(t *testing.T) {
	// Exercise alias checks against a simulated HOME. No live socket access.
	root, err := os.MkdirTemp("", "sim")
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", root)
	live := filepath.Join(root, ".config", "herdr")
	if err := os.MkdirAll(live, 0700); err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{filepath.Join(root, "lab"), filepath.Join(live, "herdr.sock")} {
		l, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
		if err != nil {
			t.Fatal(err)
		}
		l.SetUnlinkOnClose(false)
		defer l.Close()
	}
	alias := filepath.Join(root, "alias")
	if err := os.Symlink(live, alias); err != nil {
		t.Fatal(err)
	}
	o := simOptions{bridge: "../../bridge", state: filepath.Join(root, "state"), herdr: filepath.Join(root, "lab")}
	if err := simPaths(&o); err != nil {
		t.Fatal(err)
	}
	for _, dir := range []string{live, alias} {
		bad := o
		bad.herdr = filepath.Join(dir, "herdr.sock")
		if simPaths(&bad) == nil {
			t.Fatal("accepted live socket")
		}
		bad = o
		bad.state = filepath.Join(dir, "ledger")
		if simPaths(&bad) == nil {
			t.Fatal("accepted live state")
		}
	}
}

func TestV2SimhostTiming(t *testing.T) {
	now := time.Now()
	o := simOptions{rtt: 600, bandwidth: 80}
	// 1000 bytes at 80 kbit/s adds 100 ms to a 300 ms one-way delay.
	first := o.due(now, time.Time{}, 1000)
	second := o.due(now, first, 1000)
	if first.Sub(now) != 400*time.Millisecond || second.Sub(now) != 500*time.Millisecond {
		t.Fatal("propagation or link serialization delay incorrect")
	}
	o.jitter, o.bandwidth = 60, 0
	for range 100 {
		delay := o.due(now, time.Time{}, 42).Sub(now)
		if delay < 270*time.Millisecond || delay > 330*time.Millisecond || o.due(now, first, 42).Before(first) {
			t.Fatal("jitter out of bounds or reordering messages")
		}
	}
}

type simOptions struct {
	bridge, herdr, state         string
	port, rtt, jitter, bandwidth int
	peer                         bool
}

func simPaths(o *simOptions) error {
	home, err := os.UserHomeDir()
	if err != nil {
		return err
	}
	live := filepath.Join(home, ".config", "herdr")
	if resolved, e := filepath.EvalSymlinks(live); e == nil {
		live = resolved
	}
	forbidden := func(path string) bool {
		return path == live || strings.HasPrefix(path, live+string(filepath.Separator))
	}
	if o.herdr == "" || o.state == "" {
		return fmt.Errorf("--herdr and --state are required")
	}
	sock, err := filepath.Abs(o.herdr)
	if err != nil {
		return err
	}
	sock, err = filepath.EvalSymlinks(sock)
	if err != nil {
		return err
	}
	st, err := os.Stat(sock)
	if err != nil || st.Mode()&os.ModeSocket == 0 || forbidden(sock) {
		return fmt.Errorf("an isolated Herdr socket is required")
	}
	if prod, e := os.Stat(filepath.Join(live, "herdr.sock")); e == nil && os.SameFile(st, prod) {
		return fmt.Errorf("live Herdr is forbidden")
	}
	// Resolve existing ancestors before creating anything. The state directory
	// must not be shared with the running app or any other user.
	dir, err := filepath.Abs(o.state)
	if err != nil {
		return err
	}
	base := dir
	for {
		if _, err := os.Lstat(base); !os.IsNotExist(err) {
			break
		}
		base = filepath.Dir(base)
	}
	real, err := filepath.EvalSymlinks(base)
	if err != nil || forbidden(real) || forbidden(dir) {
		return fmt.Errorf("unsafe --state")
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	dir, err = filepath.EvalSymlinks(dir)
	if err != nil {
		return err
	}
	info, err := os.Stat(dir)
	if err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 || forbidden(dir) || dir == home || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return fmt.Errorf("--state must be a private test directory (0700)")
	}
	bridge, err := filepath.Abs(o.bridge)
	if err != nil {
		return err
	}
	if f, e := os.Stat(filepath.Join(bridge, "worker.py")); e != nil || !f.Mode().IsRegular() {
		return fmt.Errorf("--bridge requires worker.py")
	}
	o.bridge, o.herdr, o.state = bridge, sock, dir
	return nil
}

func (o simOptions) worker(ctx context.Context) *exec.Cmd {
	home, _ := os.UserHomeDir()
	cmd := bridgeCommand(ctx, o.state)
	cmd.Args[len(cmd.Args)-1] = filepath.Join(o.bridge, "worker.py")
	ledger := o.state
	if o.peer {
		// Separate device ledger, same arbiter and socket for Herdr.
		ledger = filepath.Join(o.state, "peer")
	}
	cmd.Env = append(cmd.Env, "HERDR_SOCKET_PATH="+o.herdr, "HERDR_LINK_STATE="+ledger,
		// The agents show their plan files below the real home. Everything
		// that is written stays in the test folder.
		"HOME="+home, "HERDR_LINK_SHARED="+filepath.Join(o.state, "shared"),
		"HERDR_LINK_CLAUDE_ROOTS="+filepath.Join(home, ".claude"),
		"HERDR_LINK_FUGATO="+cmp.Or(os.Getenv("HERDR_QA_FUGATO"), filepath.Join(o.state, "duet")))
	return cmd
}

func simListen(port int) (net.Listener, error) {
	return net.Listen("tcp4", net.JoinHostPort(simAddress, strconv.Itoa(port)))
}

type simLink struct {
	mu      sync.Mutex
	options simOptions
	gateway *browserGateway
	refused bool
	paused  chan struct{}
	serial  int
	cut     context.CancelFunc
}

func (s *simLink) permitted(context.Context, string) (string, nodeAccess) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.refused {
		return "", accessDenied
	}
	return "simulator", accessAllowed
}

func (s *simLink) route() {
	s.mu.Lock()
	rtt := s.options.rtt
	s.mu.Unlock()
	h := s.gateway.owner
	h.Lock()
	if h.webCancel != nil {
		h.path, h.rtt = "direct", rtt
		h.routeV2Locked()
	}
	h.Unlock()
}

func (s *simLink) control(line string) bool {
	s.mu.Lock()
	cut := s.cut
	restart, route, drop := false, false, false
	switch line {
	case "pause":
		if s.paused == nil {
			s.paused = make(chan struct{})
		}
	case "resume":
		if s.paused != nil {
			close(s.paused)
			s.paused = nil
		}
		s.refused = false
	case "refuse":
		s.refused = true
		drop = true
	case "drop":
		drop = true
	case "restart-worker":
		restart = true
		drop = true
	default:
		value, ok := strings.CutPrefix(line, "rtt ")
		n, err := strconv.Atoi(value)
		if !ok || err != nil || n < 0 || n > 60000 {
			s.mu.Unlock()
			return false
		}
		s.options.rtt = n
		route = true
	}
	s.mu.Unlock()
	if drop && cut != nil {
		cut()
	}
	if restart {
		h := s.gateway.owner
		h.Lock()
		h.invalidateAccessLocked()
		w := h.v2.worker
		h.Unlock()
		if w != nil {
			<-w.done
		}
	}
	if route {
		s.route()
	}
	return true
}

type simPacket struct {
	data []byte
	due  time.Time
}

func (o simOptions) due(now, tail time.Time, size int) time.Time {
	jitter := rand.IntN(2*o.jitter+1) - o.jitter
	due := now.Add(time.Duration(max(0, o.rtt+jitter)) * time.Millisecond / 2)
	if tail.After(due) {
		due = tail
	}
	if o.bandwidth > 0 {
		due = due.Add(time.Duration(size) * 8 * time.Millisecond / time.Duration(o.bandwidth))
	}
	return due
}

// Separate readers keep WebSocket control frames flowing during a pause.
// Application messages are pipelined: propagation delay is paid once per
// packet, not once per packet already waiting ahead of it.
func (s *simLink) pump(ctx context.Context, cancel context.CancelFunc, src, dst *websocket.Conn) {
	q := make(chan simPacket, 128)
	// A stalled phone can otherwise accumulate 128 full 2 MiB frames.
	var queued atomic.Int64
	space := make(chan struct{}, 1)
	go func() {
		defer cancel()
		var tail time.Time
		for {
			kind, data, err := src.Read(ctx)
			if err != nil || kind != websocket.MessageText {
				return
			}
			s.mu.Lock()
			o := s.options
			s.mu.Unlock()
			for queued.Load()+int64(len(data)) > v2QueueLimit {
				select {
				case <-space:
				case <-ctx.Done():
					return
				}
			}
			queued.Add(int64(len(data)))
			tail = o.due(time.Now(), tail, len(data))
			select {
			case q <- simPacket{data, tail}:
			case <-ctx.Done():
				return
			}
		}
	}()
	defer cancel()
	for {
		var packet simPacket
		select {
		case <-ctx.Done():
			return
		case packet = <-q:
		}
		if delay := time.Until(packet.due); delay > 0 {
			select {
			case <-ctx.Done():
				return
			case <-time.After(delay):
			}
		}
		for {
			s.mu.Lock()
			ready := s.paused
			s.mu.Unlock()
			if ready == nil {
				break
			}
			select {
			case <-ctx.Done():
				return
			case <-ready:
			}
		}
		if dst.Write(ctx, websocket.MessageText, packet.data) != nil {
			return
		}
		queued.Add(-int64(len(packet.data)))
		select {
		case space <- struct{}{}:
		default:
		}
	}
}

func (s *simLink) ServeHTTP(rw http.ResponseWriter, r *http.Request) {
	g := s.gateway
	// Expose only the native route. Do not let a browser claim a controller.
	if r.Host != g.host || r.Method != "GET" || r.URL.RequestURI() != "/v2/live" || r.URL.IsAbs() || r.ContentLength != 0 {
		http.Error(rw, "fixture only", 403)
		return
	}
	if _, status := g.allowV2(r); status != 0 {
		http.Error(rw, "refused", status)
		return
	}
	phone, err := websocket.Accept(rw, r, &websocket.AcceptOptions{CompressionMode: websocket.CompressionDisabled})
	if err != nil {
		return
	}
	defer phone.CloseNow()
	phone.SetReadLimit(v2PhoneLimit)
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	s.mu.Lock()
	if s.cut != nil {
		s.cut()
	}
	s.cut = cancel
	s.serial++
	seq := s.serial
	s.mu.Unlock()
	defer func() {
		s.mu.Lock()
		if s.serial == seq {
			s.cut = nil
		}
		s.mu.Unlock()
	}()
	// The shipped gateway receives a real upgrade on an in-memory connection.
	// There is no second TCP port that bypasses the traffic controls.
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	go (&http.Server{Handler: g}).Serve(&v2Listener{conn: a})
	client := &http.Client{Transport: &http.Transport{DialContext: func(context.Context, string, string) (net.Conn, error) { return b, nil }}}
	upstream, _, err := websocket.Dial(ctx, "ws://"+g.host+"/v2/live", &websocket.DialOptions{HTTPClient: client, HTTPHeader: http.Header{"X-Herdr-Client": {"ios-v2"}}})
	if err != nil {
		return
	}
	defer upstream.CloseNow()
	upstream.SetReadLimit(v2MacLimit)
	// Attach finishes just after the HTTP upgrade. Publish the fixture route
	// only after the new worker controller has registered.
	go func() {
		select {
		case <-ctx.Done():
			return
		case <-time.After(30 * time.Millisecond):
			s.route()
		}
	}()
	go s.pump(ctx, cancel, phone, upstream)
	s.pump(ctx, cancel, upstream, phone)
}

func TestSimHost(t *testing.T) {
	if os.Getenv(simEnabled) != "1" {
		t.Skip("simulator fixture only")
	}
	var o simOptions
	fs := flag.NewFlagSet("simhost", flag.ContinueOnError)
	fs.StringVar(&o.bridge, "bridge", "../../bridge", "bridge directory")
	fs.StringVar(&o.herdr, "herdr", "", "isolated Herdr socket")
	fs.StringVar(&o.state, "state", "", "private worker home and ledger")
	fs.BoolVar(&o.peer, "peer", false, "second device ledger in the same isolated home")
	fs.IntVar(&o.port, "port", 0, "loopback TCP port (0 chooses a free port)")
	fs.IntVar(&o.rtt, "rtt", 40, "round trip in ms")
	fs.IntVar(&o.jitter, "jitter", 0, "uniform +/- ms of RTT")
	fs.IntVar(&o.bandwidth, "bandwidth", 0, "per direction kbit/s (0 unlimited)")
	if err := fs.Parse(flag.Args()); err != nil {
		t.Fatal(err)
	}
	if fs.NArg() != 0 || o.rtt < 0 || o.rtt > 60000 || o.jitter < 0 || o.jitter > 60000 || o.bandwidth < 0 || o.port < 0 || o.port > 65535 || (o.port != 0 && o.port < 1024) {
		t.Fatal("invalid simulator options")
	}
	if err := simPaths(&o); err != nil {
		t.Fatal(err)
	}
	ln, err := simListen(o.port)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	site, err := simListen(0)
	if err != nil {
		t.Fatal(err)
	}
	origin := "http://" + site.Addr().String()
	page := &http.Server{ReadHeaderTimeout: 5 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		io.WriteString(w, "<!doctype html><title>Simhost</title><p>Herdr preview fixture</p>")
	})}
	go page.Serve(site)
	defer page.Close()
	h := &hub{online: true, permission: permission{Owner: 42, Device: "simulator", Enabled: true}, user: 42, peers: map[string]device{"simulator": {ID: "simulator", IP: simAddress}}}
	defer h.shutdownV2()
	s := &simLink{options: o}
	s.gateway = &browserGateway{owner: h, host: ln.Addr().String(), check: s.permitted, previewHost: simAddress,
		previewAllowed: func(raw string) bool { return raw == origin },
		openPreview:    func() (net.Listener, error) { return simListen(0) }, v2: live2Config{command: o.worker}}
	server := &http.Server{Handler: s, ReadHeaderTimeout: 5 * time.Second, MaxHeaderBytes: 16 << 10}
	defer s.control("drop")
	defer server.Close()
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	go func() { _ = server.Serve(ln); stop() }()
	fmt.Printf("port=%d preview=%s\n", ln.Addr().(*net.TCPAddr).Port, origin)
	go func() {
		defer stop()
		scanner := bufio.NewScanner(os.Stdin)
		for scanner.Scan() {
			line := strings.TrimSpace(scanner.Text())
			if line == "quit" {
				return
			}
			if s.control(line) {
				fmt.Println("OK", line)
			} else {
				fmt.Println("ERR expected drop, refuse, pause, resume, restart-worker, rtt <ms> or quit")
			}
		}
	}()
	<-ctx.Done()
}
