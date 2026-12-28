package main

import (
	"bufio"
	"context"
	"errors"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/net/http/httpproxy"
	"tailscale.com/ipn"
	"tailscale.com/net/dnscache"
	"tailscale.com/net/netcheck"
	"tailscale.com/net/netmon"
	"tailscale.com/net/netns"
	"tailscale.com/net/tshttpproxy"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
	"tailscale.com/types/logger"
)

func fakeUnderlay(t *testing.T) *underlay {
	t.Cleanup(func() { netns.SetEnabled(true) })
	const proxy = "http://localhost:8080"
	cfg := httpproxy.Config{HTTPProxy: proxy, HTTPSProxy: proxy, NoProxy: ".excluded.invalid"}
	return &underlay{lookup: cfg.ProxyFunc(), last: make(map[string]attempt)}
}

func expectPath(t *testing.T, p *underlay, target, want string) {
	t.Helper()
	u, err := url.Parse(target)
	if err != nil {
		t.Fatal(err)
	}
	got, err := p.proxy(u)
	if err != nil || (got == nil) != (want == "direct") || got != nil && got.Host != "localhost:8080" {
		t.Fatalf("expected %s", want)
	}
}

func fakeChecks(t *testing.T, tcp, udp bool) checks {
	t.Helper()
	return checks{
		proxies: func(context.Context) (*url.URL, *url.URL, error) {
			proxy, _ := url.Parse("http://localhost:8080")
			return proxy, proxy, nil
		},
		tcp: func(ctx context.Context, _ *netmon.Monitor, proxy *url.URL) (*tailcfg.DERPMap, bool) {
			if deadline, ok := ctx.Deadline(); !ok || time.Until(deadline) > pathBudget || proxy == nil {
				t.Error("expected bounded proxy trial")
			}
			return nil, tcp
		},
		udp: func(ctx context.Context, _ *netmon.Monitor) bool {
			if deadline, ok := ctx.Deadline(); !ok || time.Until(deadline) > pathBudget {
				t.Error("unbounded STUN")
			}
			return udp
		},
	}
}

func TestProxyFallbackAndRecovery(t *testing.T) {
	const control = ipn.DefaultControlURL + "/ts2021"
	const relay = "https://relay.invalid/"
	for _, target := range []string{ipn.DefaultControlURL + "/key", control, relay} {
		p := fakeUnderlay(t)
		p.bound = p.refresh(t.Context(), fakeChecks(t, true, true), true)
		expectPath(t, p, target, "proxy")
		if target != ipn.DefaultControlURL+"/key" {
			expectPath(t, p, target, "proxy")
		}
		for key, v := range p.last {
			v.start = v.start.Add(-pathBudget)
			p.last[key] = v
		}
		expectPath(t, p, target, "direct")
		if via, udp := p.paths(); via != "direct" || udp != "bound" {
			t.Fatal("TCP fallback changed UDP")
		}
		p.refresh(t.Context(), fakeChecks(t, true, false), false)
		if via, _ := p.paths(); via != "direct" {
			t.Fatal("background probe changed an existing path")
		}
		expectPath(t, p, target, "proxy")
		p.refresh(t.Context(), fakeChecks(t, false, true), true)
		expectPath(t, p, ipn.DefaultControlURL+"/key", "direct")
		expectPath(t, p, ipn.DefaultControlURL+"/key", "proxy") // preflight false negative
		expectPath(t, p, "https://host.excluded.invalid/", "direct")
		expectPath(t, p, relay+"bootstrap-dns", "direct")
	}
}

func TestRelayScanDoesNotConsumeRetries(t *testing.T) {
	p := fakeUnderlay(t)
	p.preferProxy, p.relayProxy, p.measuring = true, true, true
	for range 2 {
		expectPath(t, p, "https://relay.invalid/", "proxy")
	}
	if len(p.last) != 0 {
		t.Fatal("relay timings counted as reconnects")
	}
	p.relayProxy = false
	expectPath(t, p, "https://relay.invalid/", "direct")
	p.measuring = false
	expectPath(t, p, "https://relay.invalid/", "proxy")
}

type fakeUDP struct {
	ports []uint16
	stun  int
}

func (*fakeUDP) LocalPort() uint16              { return 1234 }
func (f *fakeUDP) SetPreferredPort(port uint16) { f.ports = append(f.ports, port) }
func (f *fakeUDP) ReSTUN(string)                { f.stun++ }

func TestUDPIndependentOfTCP(t *testing.T) {
	p := fakeUnderlay(t)
	ms := new(fakeUDP)
	for _, tt := range []struct {
		tcp, udp  bool
		via, mode string
	}{
		{true, true, "proxy", "bound"},
		{true, false, "proxy", "system"},
		{false, false, "direct", "system"},
		{false, true, "direct", "bound"},
	} {
		bound := p.refresh(t.Context(), fakeChecks(t, tt.tcp, tt.udp), true)
		if bound != p.bound {
			p.switchUDP(ms, bound)
		}
		expectPath(t, p, ipn.DefaultControlURL+"/key", tt.via)
		if via, udp := p.paths(); via != tt.via || udp != tt.mode {
			t.Fatal("unexpected mixed path")
		}
	}
	if ms.stun != 3 || len(ms.ports) != 6 || ms.ports[0] != ms.LocalPort() || ms.ports[5] != 0 {
		t.Fatal("UDP sockets not rebound and rediscovered only on transitions")
	}
	p.lookup = (&httpproxy.Config{}).ProxyFunc()
	if !p.refresh(t.Context(), fakeChecks(t, true, true), true) || p.preferProxy {
		t.Fatal("missing proxy disabled physical UDP")
	}
	expectPath(t, p, ipn.DefaultControlURL+"/key", "direct")
}

func TestLinkChangeDiscardsStaleChecks(t *testing.T) {
	p := fakeUnderlay(t)
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	started := make(chan struct{})
	done := make(chan bool, 1)
	check := fakeChecks(t, true, true)
	check.udp = func(ctx context.Context, _ *netmon.Monitor) bool {
		close(started)
		<-ctx.Done()
		return true // late completion from the old interface
	}
	go func() { done <- p.refresh(ctx, check, true) }()
	<-started
	cancel()
	if <-done || p.preferProxy {
		t.Fatal("superseded check changed transport")
	}
}

func TestProxyConfigurationChange(t *testing.T) {
	t.Setenv("NO_PROXY", "localhost")
	p := fakeUnderlay(t)
	proxy, _ := url.Parse("http://localhost:8080")
	if !p.configure(nil, nil) || p.configure(nil, nil) {
		t.Fatal("proxy removal")
	}
	p.refresh(t.Context(), fakeChecks(t, true, true), true)
	expectPath(t, p, ipn.DefaultControlURL+"/key", "direct")
	if !p.configure(proxy, proxy) {
		t.Fatal("proxy startup")
	}
	p.refresh(t.Context(), fakeChecks(t, true, true), true)
	expectPath(t, p, ipn.DefaultControlURL+"/key", "proxy")
}

func TestUnderlayHookOrder(t *testing.T) {
	// tshttpproxy has a one-shot process-wide cache. Use a clean test
	// process and a fake probe, without starting a server or making dials.
	const child = "HERDR_TEST_UNDERLAY"
	choice := os.Getenv(child)
	if choice == "" {
		for _, mode := range []string{"system", "mixed"} {
			cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestUnderlayHookOrder$")
			cmd.Env = append(os.Environ(), child+"="+mode, "HTTPS_PROXY=http://localhost:8080", "NO_PROXY=", "no_proxy=")
			if err := cmd.Run(); err != nil {
				t.Fatalf("unexpected startup or proxy hook in %s mode", mode)
			}
		}
		return
	}
	s := new(tsnet.Server)
	check := fakeChecks(t, true, true)
	retry, sockets := "direct", "bound"
	if choice == "system" {
		check = checks{} // fail if default startup tries any probe
		retry, sockets = "proxy", "system"
	}
	p := setupUnderlay(t.Context(), s, check, choice)
	if s.SystemDial == nil {
		t.Fatal("hook installation failed")
	}
	for range 2 {
		req, _ := http.NewRequest("GET", netmon.LoginEndpointForProxyDetermination, nil)
		if u, _ := tshttpproxy.ProxyFromEnvironment(req); u == nil {
			t.Fatal("netmon lost the system proxy")
		}
	}
	req, _ := http.NewRequest("GET", ipn.DefaultControlURL+"/key", nil)
	for _, want := range []string{"proxy", retry} {
		u, _ := tshttpproxy.ProxyFromEnvironment(req)
		if via, udp := p.paths(); (u == nil) != (want == "direct") || via != want || udp != sockets {
			t.Fatal("unexpected route")
		}
	}
}

func TestHomeUsesMeasuredRelayAndHysteresis(t *testing.T) {
	dm := &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{
		1: {RegionCode: "abc", Nodes: []*tailcfg.DERPNode{{RegionID: 1}}},
		2: {RegionCode: "xyz", Nodes: []*tailcfg.DERPNode{{RegionID: 2}}},
		3: {NoMeasureNoHome: true, Nodes: []*tailcfg.DERPNode{{RegionID: 3}}},
		4: {Nodes: []*tailcfg.DERPNode{{STUNOnly: true}}},
	}}
	udp := &netcheck.Report{UDP: true, PreferredDERP: 1, RegionLatency: netcheck.RegionLatency{1: time.Millisecond}}
	tcp := &netcheck.Report{PreferredDERP: 2, RegionLatency: netcheck.RegionLatency{1: 150 * time.Millisecond, 2: 90 * time.Millisecond}}
	m := measurement{Via: "mixed"}
	m.record(dm, udp, tcp)
	if m.Home != "xyz" || !m.UDP || m.HTTPS["xyz"] != 90 || m.STUN["abc"] != 1 {
		t.Fatal("mixed home came from physical STUN")
	}
	var h homeChoice
	h.id = h.choose(dm, tcp)
	if h.id != 2 {
		t.Fatal("initial relay")
	}
	tcp.PreferredDERP = 1
	tcp.RegionLatency[1] = 75 * time.Millisecond
	if h.choose(dm, tcp) != 2 || h.challenger != 0 {
		t.Fatal("small fluctuation moved home")
	}
	tcp.RegionLatency[1] = 60 * time.Millisecond
	if h.choose(dm, tcp) != 2 || h.choose(dm, tcp) != 1 {
		t.Fatal("expected two decisive scans")
	}
	delete(tcp.RegionLatency, 2)
	if h.choose(dm, tcp) != 1 {
		t.Fatal("kept unreachable region")
	}
	for _, id := range []tailcfg.DERPRegionID{0, 2, 3, 4, 5} {
		tcp.PreferredDERP = id
		if id != 2 {
			tcp.RegionLatency[id] = time.Millisecond
		}
		if h.choose(dm, tcp) != 0 {
			t.Fatal("forced unavailable region")
		}
	}
}

type fakeHome struct {
	fakeUDP
	online             bool
	frame              time.Time
	forced, preference tailcfg.DERPRegionID
}

func (*fakeHome) GetLastNetcheckReport(context.Context) *netcheck.Report     { return nil }
func (f *fakeHome) GetInPollNetMap() bool                                    { return f.online }
func (f *fakeHome) GetDERPRegionReceivedTime(tailcfg.DERPRegionID) time.Time { return f.frame }
func (f *fakeHome) ForceSetNearestDERP(id tailcfg.DERPRegionID) tailcfg.DERPRegionID {
	f.forced = id
	return id
}
func (f *fakeHome) DebugForcePreferDERP(id tailcfg.DERPRegionID) { f.preference = id }

func TestHomeRequiresControlAndRelayFrame(t *testing.T) {
	var h homeChoice
	ms := new(fakeHome)
	h.warm(t.Context(), ms, ms, 2)
	if ms.forced != 0 {
		t.Fatal("forced a move offline")
	}
	ms.online = true
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Millisecond)
	defer cancel()
	h.warm(ctx, ms, ms, 2)
	if ms.forced != 2 || ms.preference != 0 || ms.stun != 1 {
		t.Fatal("pinned a silent relay")
	}
	ms.frame = time.Now()
	h.warm(t.Context(), ms, ms, 2)
	if ms.preference != 2 || h.id != 2 || ms.stun != 2 {
		t.Fatal("did not publish a reachable relay")
	}
}

func TestRestoreSystem(t *testing.T) {
	p := fakeUnderlay(t)
	p.bound = true
	ms := &fakeHome{preference: 2}
	p.restoreSystem(ms)
	for range 2 {
		expectPath(t, p, ipn.DefaultControlURL+"/key", "proxy")
	}
	if via, udp := p.paths(); via != "proxy" || udp != "system" || ms.preference != 0 || ms.stun != 1 {
		t.Fatal("failed to restore unbound UDP, proxy and standard home selection")
	}
}

func TestAnyDERP(t *testing.T) {
	dm := &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{
		1: {Nodes: []*tailcfg.DERPNode{{STUNOnly: true}, {RegionID: 1}}},
		2: {Nodes: []*tailcfg.DERPNode{{RegionID: 2}}},
		3: {NoMeasureNoHome: true, Nodes: []*tailcfg.DERPNode{{RegionID: 3}}},
	}}
	if !anyDERP(t.Context(), dm, func(ctx context.Context, n *tailcfg.DERPNode) bool {
		if n.RegionID == 1 {
			<-ctx.Done()
		}
		return n.RegionID == 2
	}) {
		t.Fatal("a stalled region hid a working region")
	}
	if anyDERP(t.Context(), dm, func(_ context.Context, n *tailcfg.DERPNode) bool {
		return n.STUNOnly || n.RegionID == 3
	}) {
		t.Fatal("no eligible relay")
	}
	ctx, stop := context.WithTimeout(t.Context(), 10*time.Millisecond)
	defer stop()
	if anyDERP(ctx, dm, func(ctx context.Context, _ *tailcfg.DERPNode) bool {
		<-ctx.Done()
		return false
	}) {
		t.Fatal("timeout counted as reachability")
	}
}

type fakeDialer struct{ net.Dialer }

func (fakeDialer) DialContext(_ context.Context, _, address string) (net.Conn, error) {
	if address != "192.0.2.1:443" {
		return nil, errors.New("unexpected dial")
	}
	a, b := net.Pipe()
	b.Close()
	return a, nil
}

func TestSyntheticAnswerUsesBootstrap(t *testing.T) {
	d := realDial(&fakeDialer{})
	for _, s := range []string{"198.18.0.1:443", "[::ffff:198.19.255.254]:443"} {
		if _, err := d(t.Context(), "tcp", s); err == nil || err.Error() != "synthetic DNS answer" {
			t.Fatal("dialed fake address")
		}
	}
	dns := &dnscache.Resolver{
		Logf: logger.Discard,
		LookupIPForTest: func(context.Context, string) ([]netip.Addr, error) {
			return []netip.Addr{fakeRange.Addr()}, nil
		},
		LookupIPFallback: func(context.Context, string) ([]netip.Addr, error) {
			return []netip.Addr{netip.MustParseAddr("192.0.2.1")}, nil
		},
	}
	c, err := dnscache.Dialer(d, dns)(t.Context(), "tcp", "test.invalid:443")
	if err != nil {
		t.Fatal("bootstrap dial failed")
	}
	c.Close()
}

func TestMeasurementPrivacy(t *testing.T) {
	for _, host := range []string{"localhost", "::1", "proxy.invalid", "192.0.2.1"} {
		raw := "  HTTPSEnable : 1\n  HTTPSPort : 8080\n  HTTPSProxy : " + host
		if (localProxy(raw, "HTTPS") != nil) != (host == "localhost" || host == "::1") {
			t.Fatal("unsafe proxy selection")
		}
	}
	if localProxy("HTTPSEnable : 0\nHTTPSPort : 8080\nHTTPSProxy : localhost", "HTTPS") != nil {
		t.Fatal("disabled proxy")
	}
	dm := &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{
		1: {RegionCode: "abc"}, 2: {RegionCode: "192.0.2.1"}, 3: {RegionCode: "host.invalid"},
	}}
	got := timings(dm, &netcheck.Report{RegionLatency: netcheck.RegionLatency{1: 1550 * time.Microsecond, 2: time.Second, 3: time.Second}})
	if len(got) != 1 || got["abc"] != 2 {
		t.Fatal("unexpected public measurements")
	}
}

func TestPolicyFile(t *testing.T) {
	dir := controlDir(t)
	path := filepath.Join(dir, "network.json")
	if readPolicy(dir) != "system" {
		t.Fatal("missing choice opted in")
	}
	for _, data := range []string{"", "null", `{"policy":"mixed"`, `{"policy":"unknown"}`, `{"policy":"system","policy":"mixed"}`, `{"policy":"mixed"}{}`, `{"policy":"mixed"}` + strings.Repeat(" ", 4096)} {
		if err := os.WriteFile(path, []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
		if readPolicy(dir) != "system" {
			t.Fatal("invalid choice opted in")
		}
	}
	if err := os.WriteFile(path, []byte("  { \"policy\" : \"mixed\" }\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	if readPolicy(dir) != "system" {
		t.Fatal("accepted a public choice")
	}
	if err := os.Chmod(path, 0600); err != nil {
		t.Fatal(err)
	}
	other := t.TempDir()
	if err := os.Symlink(path, filepath.Join(other, "network.json")); err != nil {
		t.Fatal(err)
	}
	if readPolicy(other) != "system" {
		t.Fatal("followed a symlink")
	}
	s, err := listenControl(dir, nil, controlUID, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	defer s.close()
	if first := controlRead(t, bufio.NewReader(dialControl(t, s))); first.Policy != "mixed" || s.initialPolicy != first.Policy {
		t.Fatal("startup snapshot lost saved choice")
	}
}

func TestPolicySaveFailure(t *testing.T) {
	// Even if storage becomes unavailable, restoring system must work.
	restored := false
	n := policySwitch{dir: filepath.Join(t.TempDir(), "missing"), choice: "system", restore: func() { restored = true }}
	n.change("mixed")
	if !n.saveFailed || n.choice != "system" {
		t.Fatal("enabled mixed without a saved choice")
	}
	n.choice = "mixed"
	n.change("system")
	if !n.saveFailed || n.choice != "system" || !restored {
		t.Fatal("save failure prevented rollback")
	}
}

func TestLivePolicySwitch(t *testing.T) {
	// Use the real watcher, a static monitor, fake probes and fake magicsock.
	// Nothing creates a tsnet server or opens a network connection.
	t.Setenv("NO_PROXY", "localhost")
	p := fakeUnderlay(t)
	p.system, p.viaProxy = true, true
	netns.SetEnabled(false)
	mon := netmon.NewStatic()
	ms := new(fakeHome)
	n := policySwitch{dir: t.TempDir(), choice: "system", restore: func() { p.restoreSystem(ms) }}
	defer n.close()
	starts := 0
	var ready chan struct{}
	check := fakeChecks(t, true, true)
	n.start = func() func() {
		starts++
		ready = make(chan struct{})
		var once sync.Once
		return p.watch(t.Context(), mon, ms, check, func(ctx context.Context, _ *homeChoice) {
			once.Do(func() {
				ms.DebugForcePreferDERP(2)
				close(ready)
			})
		})
	}
	wait := func() {
		t.Helper()
		select {
		case <-ready:
		case <-time.After(2 * time.Second):
			t.Fatal("mixed activation stalled")
		}
	}
	assertState := func(policy, via, udp string) {
		t.Helper()
		if v, u := p.paths(); v != via || u != udp || n.choice != policy || n.saveFailed || readPolicy(n.dir) != policy {
			t.Fatalf("wanted %s/%s/%s, got %s/%s/%s", policy, via, udp, n.choice, v, u)
		}
		file := filepath.Join(n.dir, "network.json")
		st, err := os.Stat(file)
		if err != nil || st.Mode().Perm() != 0600 {
			t.Fatal("choice is not private")
		}
		data, err := os.ReadFile(file)
		if err != nil || string(data) != `{"policy":"`+policy+`"}` {
			t.Fatal("wrong policy file")
		}
		if policy == "system" && (netns.Listener(logger.Discard, mon).Control != nil || ms.preference != 0) {
			t.Fatal("system retained binding or home preference")
		}
	}
	n.change("system")
	assertState("system", "proxy", "system")
	n.change("mixed")
	wait()
	n.change("mixed")
	assertState("mixed", "proxy", "bound")
	if starts != 1 || len(ms.ports) != 2 {
		t.Fatal("repeated mixed restarted the watcher or rebound UDP")
	}
	n.change("system")
	n.change("system")
	assertState("system", "proxy", "system")
	if len(ms.ports) != 4 || ms.stun != 2 {
		t.Fatal("unnecessary rebind on repeated rollback")
	}
	for range 2 {
		expectPath(t, p, ipn.DefaultControlURL+"/key", "proxy")
	}

	check = fakeChecks(t, false, false)
	n.change("mixed")
	wait()
	assertState("mixed", "direct", "system")
	n.change("system")
	assertState("system", "proxy", "system")
	if len(ms.ports) != 4 {
		t.Fatal("reopened UDP when it was already unbound")
	}

	// A late successful result from an abandoned trial must not win.
	started := make(chan struct{})
	check.udp = func(ctx context.Context, _ *netmon.Monitor) bool {
		close(started)
		<-ctx.Done()
		return true
	}
	n.change("mixed")
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatal("no pending trial")
	}
	for range 2 {
		expectPath(t, p, ipn.DefaultControlURL+"/key", "proxy")
	}
	n.change("system")
	assertState("system", "proxy", "system")
	if len(ms.ports) != 4 {
		t.Fatal("canceled probe changed UDP")
	}

	check = fakeChecks(t, true, true)
	n.change("mixed")
	wait()
	assertState("mixed", "proxy", "bound")
	if starts != 4 {
		t.Fatal("could not re-enter mixed mode")
	}

	// Proxy lookups and status reads run independently of the serial command
	// queue. A burst must leave neither a stale preference nor a stale worker.
	query, _ := url.Parse("https://relay.invalid/")
	var readers sync.WaitGroup
	readers.Go(func() {
		for range 1000 {
			p.proxy(query)
			p.paths()
		}
	})
	for range 5 {
		n.change("system")
		n.change("mixed")
	}
	n.change("system")
	readers.Wait()
	assertState("system", "proxy", "system")
	n.change("mixed")
	wait()
	assertState("mixed", "proxy", "bound")
}
