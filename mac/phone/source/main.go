// Herdr Link: a single local Herdr TUI over an identity-scoped, userspace Tailscale listener.
// Nothing is bound to the Mac's LAN ports. The home and parent app share one local control queue.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/netip"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/creack/pty"
	"tailscale.com/client/local"
	"tailscale.com/envknob"
	"tailscale.com/feature/buildfeatures"
	_ "tailscale.com/feature/ssh"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/ssh/tailssh"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
)

const appVersion = "3.0"
const herdr = "/opt/homebrew/bin/herdr"
const name = "herdr-mac"
const port = "22"

type device struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	IP     string `json:"ip"`
	Online bool   `json:"online"`
}
type permission struct {
	Owner   tailcfg.UserID `json:"owner"`
	Device  string         `json:"device"`
	Second  string         `json:"second,omitempty"`
	Enabled bool           `json:"enabled"`
}
type secondDevice struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	Online bool   `json:"online"`
}
type update struct {
	WebReady    bool      `json:"webReady"`
	WebKind     string    `json:"webKind"`
	InputCheck  string    `json:"inputCheck"`
	Hint        string    `json:"hint"`
	Facts       linkFacts `json:"network"`
	Check       string    `json:"check"`
	PhoneOnline bool      `json:"phoneOnline"`

	Width  int    `json:"cols"`
	Height int    `json:"rows"`
	Policy string `json:"policy"`
	Via    string `json:"via"`
	UDP    string `json:"udp"`
	Home   string `json:"home"`
	Path   string `json:"route"`
	RTT    int    `json:"rtt"`
	Region string `json:"region"`

	State     string        `json:"state"`
	Address   string        `json:"address"`
	URL       string        `json:"url"`
	Phones    []device      `json:"phones"`
	Chosen    string        `json:"chosen"`
	Second    *secondDevice `json:"second"`
	Enabled   bool          `json:"enabled"`
	Attached  bool          `json:"attached"`
	Keys      []string      `json:"keys"`
	Available bool          `json:"available"`
	Info      string        `json:"info"`
}
type control struct {
	Action   string `json:"action"`
	ID       string `json:"id"`
	Expected string `json:"expected,omitempty"`
	Minutes  int    `json:"minutes,omitempty"`
}
type hub struct {
	v2              live2State
	access          accessGeneration
	pendingNode     *nodeRequest
	nextNode        time.Time
	self            string
	controllerDone  chan struct{}
	webSerial       uint64
	webPeer         string
	webCancel       context.CancelFunc
	webKind         string
	inputCheck      string
	hint            string
	facts           linkFacts
	testResult      string
	testing         bool
	testSerial      uint64
	cols, rows, rtt int
	lastProbe       time.Time
	path            string
	region          string
	wake            chan struct{}

	sync.Mutex
	permission
	online   bool
	user     tailcfg.UserID
	peers    map[string]device
	shutdown context.CancelFunc
	session  uint64
	root     string
	info     string
}

func (h *hub) notify() {
	select {
	case h.wake <- struct{}{}:
	default:
	}
}
func (h *hub) size(id uint64, w *pty.Winsize) {
	h.Lock()
	if h.session == id {
		h.cols = int(w.Cols)
		h.rows = int(w.Rows)
	}
	h.Unlock()
	h.notify()
}
func (h *hub) probe(ctx context.Context, lc *local.Client) {
	// Nonblocking path discovery for the one device that actually has an attached PTY.
	h.Lock()
	defer h.Unlock()
	if (h.shutdown == nil && h.webCancel == nil) || !h.Enabled || h.user != h.Owner || !h.online {
		return
	}
	delay := 25 * time.Second
	if h.path != "direct" {
		delay = 9 * time.Second
	}
	if time.Since(h.lastProbe) < delay {
		return
	}
	peer := h.phoneLocked()
	ip, err := netip.ParseAddr(peer.IP)
	if err != nil || !h.authorizedLocked(peer.ID) {
		return
	}
	id, webID := h.session, h.webSerial
	h.lastProbe = time.Now()
	go func() {
		for attempt := 0; attempt < 3; attempt++ {
			h.Lock()
			ok := h.session == id && webID == h.webSerial && (h.shutdown != nil || h.webCancel != nil) && h.authorizedLocked(peer.ID)
			h.Unlock()
			if !ok {
				return
			}
			call, finish := context.WithTimeout(ctx, 1800*time.Millisecond)
			result, e := lc.Ping(call, ip, tailcfg.PingDisco)
			finish()
			route, value := sample(result)
			if e != nil {
				route, value = "", 0
			}
			if route != "" || attempt == 2 {
				h.Lock()
				if h.session == id && webID == h.webSerial && (h.shutdown != nil || h.webCancel != nil) && h.authorizedLocked(peer.ID) {
					h.path, h.rtt, h.region = route, value, relayCode(result, route)
				}
				h.Unlock()
				h.notify()
				if route == "direct" || attempt == 2 {
					return
				}
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(950 * time.Millisecond):
			}
		}
	}()
}

func eligible(p *ipnstate.PeerStatus, me tailcfg.UserID) bool {
	if p == nil || p.ID == "" || p.UserID != me || me == 0 || p.AltSharerUserID != 0 || p.ShareeNode || p.IsTagged() ||
		p.Expired || (p.KeyExpiry != nil && !p.KeyExpiry.IsZero() && time.Now().After(*p.KeyExpiry)) {
		return false
	}
	return phoneOS(p.OS)
}

func phoneOS(os string) bool {
	return strings.EqualFold(os, "iOS") || strings.EqualFold(os, "iPhoneOS")
}

// SSH is granted only to the device selected on the Mac.
func (h *hub) allowed(peer tailcfg.NodeView, user tailcfg.UserProfile) bool {
	h.Lock()
	defer h.Unlock()
	if !h.online || !h.Enabled || h.user == 0 || h.user != h.Owner || h.Device == "" || !peer.Valid() {
		return false
	}
	return h.presentLocked(h.Device) && string(peer.StableID()) == h.Device && eligibleNode(peer, user.ID, h.Owner)
}
func writePrivate(path string, v any) error {
	b, err := json.Marshal(v)
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".tmp-")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err = tmp.Write(b); err != nil {
		tmp.Close()
		return err
	}
	if err = tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}
func (h *hub) change(r control) {
	h.Lock()
	defer h.Unlock()
	h.changeLocked(r)
}

func (h *hub) changeLocked(r control) {
	// A failed status lookup clears user, but the saved grant can still be paused or revoked.
	if r.Expected != "" && (r.Expected != h.Device || (r.Action == "allow" && (r.ID != r.Expected || h.Owner != h.user))) {
		return
	}
	next := h.permission
	switch r.Action {
	case "allow":
		if !h.online || r.ID == "" || h.user == 0 {
			return
		}
		same := r.ID == h.Device && h.user == h.Owner
		if !h.presentLocked(r.ID) && !(same && h.presentLocked(h.Second)) {
			return
		}
		if !same {
			next = permission{Owner: h.user, Device: r.ID}
		}
		next.Enabled = true
	case "second.remove":
		if h.Second != "" && (r.ID == "" || r.ID == h.Second) {
			if err := h.setSecondLocked(""); err != nil {
				h.info = "未能移除内置设备授权。请检查文件权限。"
			}
		}
		return
	case "revoke":
		next = permission{}
	case "pause":
		next.Enabled = false
	case "disconnect":
		h.invalidateAccessLocked()
		if h.webCancel != nil {
			h.webCancel()
		}
		if h.shutdown != nil {
			h.shutdown()
		}
		return
	default:
		return
	}
	path := filepath.Join(h.root, "access.json")
	err := writePrivate(path, next)
	if err != nil && r.Action == "allow" {
		h.info = "未能保存设备授权。请检查文件权限。"
		return
	}
	if next != h.permission {
		h.invalidateAccessLocked()
	}
	if h.shutdown != nil {
		h.shutdown()
	}
	if h.webCancel != nil {
		h.webCancel()
	}
	if err != nil {
		// A failed pause or revocation must still stop access immediately.
		h.invalidateAccessLocked()
		h.permission = next
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			h.info = "本次访问已停止，但重启后授权可能恢复。请在重启前删除 ~/.config/herdr/iphone-net/access.json，或修复文件权限后重新撤销授权。"
		} else {
			h.info = "未能保存更改，已移除原有授权。请检查文件权限。"
		}
		return
	}
	h.permission = next
	h.resetCheckLocked()
	h.info = ""
}

func (h *hub) resetCheckLocked() {
	h.testSerial++
	h.testing = false
	h.testResult = ""
	h.hint = ""
	h.facts = linkFacts{}
}
func (h *hub) state(data *ipnstate.Status, root string) update {
	h.Lock()
	defer h.Unlock()
	v := update{State: "Starting", Phones: []device{}, Keys: []string{}}
	previous := h.peers
	h.peers = map[string]device{}
	h.user = 0
	h.self = ""
	if data != nil {
		v.State = data.BackendState
		h.checkOwnerLocked(data)
		if data.Self != nil && (data.Self.Tags == nil || data.Self.Tags.Len() == 0) {
			h.user = data.Self.UserID
			h.self = string(data.Self.ID)
			v.Home = regionCode(data.Self.Relay)
		}
		if data.AuthURL != "" && v.State != "Running" {
			if u, err := url.Parse(data.AuthURL); err == nil && u.Scheme == "https" && u.User == nil && u.Host == "login.tailscale.com" && strings.HasPrefix(data.AuthURL, "https://login.tailscale.com/") && !strings.ContainsAny(data.AuthURL, " \\") {
				v.URL = data.AuthURL
			}
		}
		for _, ip := range data.TailscaleIPs {
			if ip.Is4() {
				v.Address = ip.String()
				break
			}
		}
		for _, p := range data.Peer {
			if !eligible(p, h.user) {
				continue
			}
			dev := phoneDevice(p)
			v.Phones = append(v.Phones, dev)
			h.peers[dev.ID] = dev
		}
		sort.Slice(v.Phones, func(i, j int) bool { return v.Phones[i].ID < v.Phones[j].ID })
	}
	h.online = v.State == "Running" && v.Address != "" && h.user != 0
	if req := h.pendingNode; req != nil && (!req.matchesLocked(h) || !h.presentLocked(req.candidate) || uniquePeer(data, req.candidate) == nil) {
		req.changed = true
	}
	v.Enabled = h.authorizedLocked(h.Device) || h.authorizedLocked(h.Second)
	if !v.Enabled {
		if data == nil && h.Enabled {
			h.access.policy++
			if w := h.v2.worker; w != nil {
				w.unknownLocked(true)
			}
		} else {
			h.invalidateAccessLocked()
		}
		if h.webCancel != nil {
			h.webCancel()
		}
		if h.shutdown != nil {
			h.shutdown()
		}
	} else {
		// A peer can disappear and return while the other keeps the listener up.
		for _, id := range []string{h.Device, h.Second} {
			if old := previous[id]; old.ID != "" && (h.peers[id].IP != old.IP || !h.presentLocked(id)) {
				h.access.policy++
			}
		}
		if h.webCancel != nil && h.webPeer != "" && (!h.authorizedLocked(h.webPeer) || previous[h.webPeer].IP != h.peers[h.webPeer].IP) {
			h.webCancel()
		}
		if h.shutdown != nil && !h.authorizedLocked(h.Device) {
			h.shutdown()
		}
		if w := h.v2.worker; w != nil {
			w.statusUnknown = false
		}
		h.routeV2Locked()
	}
	if h.user == h.Owner {
		v.Chosen = h.Device
		if h.Second != "" {
			p := h.peers[h.Second]
			v.Second = &secondDevice{h.Second, p.Name, p.Online}
		}
		v.PhoneOnline = h.peers[h.Device].Online || h.peers[h.Second].Online
	}
	if v.Enabled {
		v.Check = h.testResult
		v.Hint = h.hint
		v.Facts = h.facts
		if v.PhoneOnline {
			v.Path, v.RTT, v.Region = h.facts.route, h.facts.rtt, h.facts.region
		}
	}
	v.Attached = h.shutdown != nil || h.webCancel != nil
	v.WebKind = h.webKind
	if v.Attached {
		v.InputCheck = h.inputCheck
		v.Width = h.cols
		v.Height = h.rows
		v.Path = h.path
		v.RTT = h.rtt
		v.Region = h.region
		if v.Path != "relay" {
			v.Region = ""
		}
	}
	if st, err := os.Stat(filepath.Join(root, "herdr.sock")); err == nil {
		v.Available = st.Mode()&os.ModeSocket != 0
	}
	v.Info = h.info
	return v
}
func win(w tailssh.Window) *pty.Winsize {
	n := func(a, def, maxval int) uint16 {
		if a < 1 {
			a = def
		}
		if a > maxval {
			a = maxval
		}
		if a < 7 {
			a = 7
		}
		return uint16(a)
	}
	return &pty.Winsize{Cols: n(w.Width, 50, 380), Rows: n(w.Height, 32, 140)}
}
func interactive(user, cmd, sub string, gotPty bool) bool {
	return user == "herdr" && (cmd == "" || cmd == "herdr" || cmd == herdr) && sub == "" && gotPty
}
func phonePath() string {
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	return filepath.Join(filepath.Dir(exe), "..", "Resources", "Phone", "handheld.py")
}
func clientCmd(ctx context.Context, home string) *exec.Cmd {
	// One authenticated UI per SSH connection. Never use a command supplied by the peer.
	c := exec.CommandContext(ctx, "/opt/homebrew/bin/python3", "-I", "-B", phonePath())
	c.Cancel = func() error { return c.Process.Signal(syscall.SIGHUP) }
	c.WaitDelay = 650 * time.Millisecond
	c.Dir = home
	c.Env = []string{"HOME=" + home, "SHELL=/bin/zsh", "PATH=/opt/homebrew/bin:" + home + "/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG=en_US.UTF-8", "LC_CTYPE=UTF-8", "TERM=xterm-256color", "COLORTERM=truecolor", "XDG_CONFIG_HOME=" + filepath.Join(home, ".config"), "HERDR_HANDHELD=1"}
	for _, k := range []string{"USER", "LOGNAME", "TMPDIR"} {
		if v := os.Getenv(k); v != "" {
			c.Env = append(c.Env, k+"="+v)
		}
	}
	return c
}
func (h *hub) serve(parent context.Context, conn net.Conn, home string) {
	defer conn.Close()
	sess, ok := conn.(*tailssh.Session)
	if !ok || !h.allowed(sess.Peer(), sess.UserProfile()) {
		return
	}
	pt, ch, has := sess.Pty()
	if !interactive(sess.User(), sess.RawCommand(), sess.Subsystem(), has) {
		io.WriteString(sess, "Use an interactive PTY with username herdr.\r\n")
		return
	}
	sock := filepath.Join(home, ".config", "herdr", "herdr.sock")
	if st, err := os.Stat(sock); err != nil || st.Mode()&os.ModeSocket == 0 {
		io.WriteString(sess, "Herdr is offline. Start Herdr on your Mac first.\r\n")
		return
	}
	ctx, cancel := context.WithCancel(parent)
	h.Lock()
	if h.Device != string(sess.Peer().StableID()) || !h.drainLocked(ctx, h.access, h.Device, false) {
		h.Unlock()
		cancel()
		return
	}
	h.claimLocked()
	h.shutdown = cancel
	h.session++
	h.inputCheck = ""
	h.lastProbe = time.Time{}
	h.path = ""
	h.rtt = 0
	id := h.session
	h.Unlock()
	h.size(id, win(pt.Window))
	defer func() {
		cancel()
		h.Lock()
		if h.session == id {
			h.shutdown = nil
			h.releaseLocked()
			h.cols = 0
			h.rows = 0
			h.inputCheck = ""
			h.path = ""
			h.rtt = 0
		}
		h.Unlock()
		h.notify()
	}()
	if st, err := os.Stat(phonePath()); err != nil || !st.Mode().IsRegular() {
		io.WriteString(sess, "Herdr Link resources missing.\r\n")
		return
	}
	child := clientCmd(ctx, home)
	// The phone test screen may send a two-bit verdict via a private, one-way
	// pipe. It is isolated from shell input and cleared on each disconnect.
	resultR, resultW, err := os.Pipe()
	if err != nil {
		return
	}
	defer resultR.Close()
	child.ExtraFiles = []*os.File{resultW}
	child.Env = append(child.Env, "HERDR_TEST_RESULT=3")
	terminal, err := pty.StartWithSize(child, win(pt.Window))
	resultW.Close()
	if err != nil {
		io.WriteString(sess, "Herdr could not start. Check Ghostty on your Mac.\r\n")
		return
	}
	go h.readInputTest(resultR, id)
	// Only the attached client is owned by this context. The user's Herdr server and tasks live independently.
	defer terminal.Close()
	go func() {
		select {
		case <-ctx.Done():
		case <-sess.Context().Done():
			cancel()
		}
	}()
	go func() {
		for {
			select {
			case w, ok := <-ch:
				if !ok {
					return
				}
				// Coalesce the keyboard/folding animation on a separate goroutine. Input never waits.
				timer := time.NewTimer(14 * time.Millisecond)
			drain:
				for {
					select {
					case next, open := <-ch:
						if !open {
							timer.Stop()
							return
						}
						w = next
					case <-timer.C:
						break drain
					case <-ctx.Done():
						timer.Stop()
						return
					}
				}
				sz := win(w)
				if pty.Setsize(terminal, sz) == nil {
					h.size(id, sz)
				}
			case <-ctx.Done():
				return
			}
		}
	}()
	var copies sync.WaitGroup
	copies.Go(func() { _, _ = io.Copy(terminal, sess); cancel() })
	copies.Go(func() { _, _ = io.Copy(sess, terminal); cancel() })
	_ = child.Wait()
	_ = sess.Exit(0)
	terminal.Close()
	copies.Wait()
}
func (h *hub) readInputTest(r io.Reader, id uint64) {
	var b [1]byte
	for {
		if _, err := io.ReadFull(r, b[:]); err != nil {
			return
		}
		verdict, ok := map[byte]string{1: "keyboard", 2: "touch", 3: "both"}[b[0]]
		if !ok {
			continue
		}
		h.Lock()
		if h.session != id || h.shutdown == nil || !h.Enabled {
			h.Unlock()
			return
		}
		h.inputCheck = verdict
		h.Unlock()
		h.notify()
	}
}
func fingerprints(dir string) []string {
	out := []string{}
	for _, algo := range []string{"ed25519", "ecdsa", "rsa"} {
		filename := filepath.Join(dir, "ssh", "ssh_host_"+algo+"_key")
		b, err := exec.Command("/usr/bin/ssh-keygen", "-l", "-f", filename).Output()
		values := strings.Fields(string(b))
		if err == nil && len(values) > 1 && strings.HasPrefix(values[1], "SHA256:") {
			out = append(out, strings.ToUpper(algo)+"  "+values[1])
		}
	}
	return out
}
func status(ctx context.Context, localClient *local.Client) *ipnstate.Status {
	next, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	v, err := localClient.Status(next)
	if err != nil {
		return nil
	}
	return v
}
func statusEncoder() *json.Encoder {
	// A closed parent pipe must report EPIPE to Encode so deferred worker
	// cleanup runs even if the UI exits before we see EOF on stdin.
	signal.Ignore(syscall.SIGPIPE)
	return json.NewEncoder(os.Stdout)
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "--netcheck" {
		if len(os.Args) != 2 {
			os.Exit(2)
		}
		log.SetOutput(io.Discard)
		os.Exit(runNetcheck(os.Stdout))
	}
	os.Exit(runHost())
}

func runHost() int {
	// Require ts_omit_peerapiserver: no auxiliary kernel TCP socket on macOS.
	if buildfeatures.HasPeerAPIServer {
		return 8
	}
	syscall.Umask(0077)
	log.SetOutput(io.Discard)
	// The app supplies no tokens. Login is completed interactively in the user's browser.
	for _, v := range os.Environ() {
		k, _, _ := strings.Cut(v, "=")
		if strings.HasPrefix(k, "TS_") || strings.HasPrefix(k, "TSNET_") {
			os.Unsetenv(k)
		}
	}
	envknob.SetNoLogsNoSupport()
	envknob.Setenv("TS_SSH_LOGIN_GRACE_TIME", "45s") // read at package init, os.Setenv comes too late
	envknob.Setenv("TS_SSH_IDLE_TIMEOUT", "8h")
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer cancel()
	home, err := os.UserHomeDir()
	if err != nil || os.Getuid() == 0 {
		return 2
	}
	root := filepath.Join(home, ".config", "herdr")
	dir := filepath.Join(root, "iphone-net")
	if err := os.MkdirAll(dir, 0700); err != nil {
		return 2
	}
	commands := make(chan control, 4)
	controls, err := listenControl(dir, commands, controlUID, 15*time.Second)
	if err != nil {
		if err == os.ErrClosed {
			return closedByUser
		}
		if err == syscall.EWOULDBLOCK {
			return 3
		}
		return 2
	}
	defer controls.close()
	controls.watchHost(cancel, os.Exit)
	defer controls.watchdog.Stop()
	h := &hub{root: dir, wake: make(chan struct{}, 1)}
	if b, e := os.ReadFile(filepath.Join(dir, "access.json")); e == nil {
		var p permission
		if json.Unmarshal(b, &p) == nil {
			h.permission = p
		}
	}
	encoder := statusEncoder()
	server := &tsnet.Server{Dir: dir, Hostname: name, UserLogf: func(string, ...any) {}, Logf: func(string, ...any) {}, SSHAuthCallback: h.allowed}
	probes := checks{tcp: pathCheck, udp: physicalUDP, proxies: systemProxies}
	outbound := setupUnderlay(ctx, server, probes, controls.initialPolicy)
	lc, err := server.LocalClient()
	if err != nil {
		return 4
	}
	defer server.Close()
	network := outbound.manage(ctx, server, probes, controls.initialPolicy)
	defer network.close()
	go func() {
		defer cancel()
		controls.quitting.Store(readParent(ctx, os.Stdin, commands))
	}()
	actions := controlActions{
		login:        func() { _ = lc.StartLoginInteractive(ctx) },
		check:        func() { h.checkPhone(ctx, lc, server) },
		logout:       func() { _ = lc.Logout(ctx) },
		network:      network.change,
		proxyChanged: network.proxyChanged,
	}
	ota := installNetwork{
		cert: lc.CertPair, listen: server.ListenTLS,
		check: func(ctx context.Context, remote string) bool {
			_, result := h.verifyNode(ctx, lc, remote)
			return result == accessAllowed
		},
	}
	defer controls.closeInstall()
	timer := time.NewTicker(2500 * time.Millisecond)
	defer timer.Stop()
	var web privateSite
	defer web.stop()
	defer h.shutdownV2()
	defer h.change(control{Action: "disconnect"})
	var ln net.Listener
	var keys = []string{}
	summary := filepath.Join(dir, "status.json")
	defer os.Remove(summary)
	previous := ""
	for {
		snapshot := status(ctx, lc)
		// Honor a lost Close without skipping a queued pause or revocation.
		if closeRequested(dir) && len(commands) == 0 {
			return closedByUser
		}
		if ctx.Err() != nil {
			return 0
		}
		if snapshot != nil && snapshot.BackendState == "Running" && ln == nil {
			var e error
			ln, e = server.ListenSSH(":" + port)
			if e != nil {
				return 6
			}
			keys = fingerprints(dir)
			go func(l net.Listener) {
				for {
					conn, err := l.Accept()
					if err != nil {
						cancel()
						return
					}
					go h.serve(ctx, conn, home)
				}
			}(ln)
		}
		v := h.state(snapshot, root)
		v.Policy = network.choice
		v.Via, v.UDP = outbound.paths()
		domain := installDomain(snapshot)
		controls.syncInstall(v, domain)
		web.sync(ctx, server, lc, h, home, &v)
		if network.saveFailed {
			v.Info = strings.TrimSpace(v.Info + " 网络策略未能保存，请检查文件权限。")
		}
		v.Keys = keys
		if v.Attached {
			h.probe(ctx, lc)
		}
		if err := encoder.Encode(v); err != nil {
			return 0
		}
		controls.publish(v)
		marker := fmt.Sprintf("%s/%t/%t/%t/%d/%t", v.State, v.Enabled, v.Attached, v.URL != "", len(v.Phones), v.Available) + fmt.Sprintf("/%d/%d/%s/%d", v.Width, v.Height, v.Path, v.RTT)
		marker += fmt.Sprintf("/%t/%s", v.PhoneOnline, v.Check) + "/" + v.InputCheck + fmt.Sprintf("/%t/%s", v.WebReady, v.WebKind)
		if marker != previous {
			_ = writeSummary(summary, v)
			previous = marker
		}
		select {
		case <-ctx.Done():
			return 0
		case c := <-commands:
			if (c.Expected == "" || c.Expected == v.Chosen) &&
				(c.Action == "pause" || c.Action == "revoke" || c.Action == "logout" || (c.Action == "allow" && c.ID != v.Chosen)) {
				controls.closeInstall()
			}
			actions.install = func(c control) { controls.changeInstall(ctx, c, v, domain, ota, h) }
			if code := h.dispatch(c, v.State, actions); code >= 0 {
				return code
			}
		case <-h.wake:
		case <-timer.C:
		}
	}
}

// Keep the on-disk health check independent of the full private snapshot.
func writeSummary(summary string, v update) error {
	return writePrivate(summary, map[string]any{"pid": os.Getpid(), "state": v.State, "enabled": v.Enabled, "attached": v.Attached, "port": port, "version": appVersion, "webReady": v.WebReady, "webKind": v.WebKind, "inputCheck": v.InputCheck, "network": v.Facts, "phoneOnline": v.PhoneOnline, "check": v.Check, "cols": v.Width, "rows": v.Height, "route": v.Path, "rtt": v.RTT, "loginReady": v.URL != "", "eligiblePhones": len(v.Phones), "herdrAvailable": v.Available, "hasFingerprints": len(v.Keys) > 0})
}
