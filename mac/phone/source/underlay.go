package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/net/http/httpproxy"
	"tailscale.com/ipn"
	"tailscale.com/net/dnsfallback"
	"tailscale.com/net/netcheck"
	"tailscale.com/net/netmon"
	"tailscale.com/net/netns"
	"tailscale.com/net/netx"
	"tailscale.com/net/tshttpproxy"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
	"tailscale.com/types/logger"
)

const pathBudget = 3 * time.Second
const retryInterval = time.Minute

const (
	systemPolicy = "system"
	mixedPolicy  = "mixed"
)

// A private, complete opt-in is the only exception to the safe default.
// Read after acquiring running.lock, without following a link or waiting on a FIFO.
func readPolicy(dir string) string {
	f, err := os.OpenFile(filepath.Join(dir, "network.json"), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return systemPolicy
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Mode().Perm() != 0600 || !owned(st) {
		return systemPolicy
	}
	data, err := io.ReadAll(io.LimitReader(f, 4097))
	var compact bytes.Buffer
	// Exact schema also rejects duplicate keys and trailing JSON.
	if err == nil && len(data) <= 4096 && json.Compact(&compact, data) == nil && compact.String() == `{"policy":"mixed"}` {
		return mixedPolicy
	}
	return systemPolicy
}

// The host command loop owns the choice. At most one mixed watcher runs,
// and it is canceled and joined before restoring the system sockets.
type policySwitch struct {
	dir, choice   string
	saveFailed    bool
	start         func() func()
	stop, restore func()
	proxyChanged  func()
}

func (n *policySwitch) close() {
	if n.stop != nil {
		n.stop()
		n.stop = nil
	}
}

func (n *policySwitch) change(choice string) {
	if choice != systemPolicy && choice != mixedPolicy {
		return
	}
	// Always store an explicit system choice, even if it is already active.
	// A failed save must never prevent the user from getting back to system.
	n.saveFailed = writePrivate(filepath.Join(n.dir, "network.json"), map[string]string{"policy": choice}) != nil
	if choice == n.choice || n.saveFailed && choice == mixedPolicy {
		return
	}
	n.choice = choice
	if choice == mixedPolicy {
		n.stop = n.start()
	} else {
		n.close()
		n.restore()
	}
}

type attempt struct {
	start time.Time
	proxy bool
}

// One process-wide hook must be installed before even netmon.NewStatic.
// Keep TCP policy separate from the lifetime of the UDP sockets.
type underlay struct {
	mu          sync.Mutex
	lookup      func(*url.URL) (*url.URL, error)
	monProxy    *url.URL
	cancelRead  context.CancelFunc
	wakeProxy   func()
	mon         *netmon.Monitor
	direct      netns.Dialer
	last        map[string]attempt
	preferProxy bool // for new connections after health checks
	viaProxy    bool // last live dial, excluding our probes
	relayProxy  bool // keep the relay scan on the DERP path
	measuring   bool
	bound       bool
	fetchKey    bool
	system      bool
}

func controlProxy(lookup func(*url.URL) (*url.URL, error)) *url.URL {
	u, _ := url.Parse(ipn.DefaultControlURL)
	proxy, _ := lookup(u)
	return proxy
}

// The mixed watcher owns its trials and relay scans. In system mode
// only read settings, off the command loop and outside the dial lock.
func (p *underlay) proxyChanged(ctx context.Context, check checks) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.wakeProxy != nil {
		p.wakeProxy()
		return
	}
	if p.cancelRead != nil {
		p.cancelRead()
	}
	read, cancel := context.WithCancel(ctx)
	p.cancelRead = cancel
	go func() {
		defer cancel()
		var retry proxyReadRetry
		defer retry.reset()
		for !retry.read(read, p, check) {
			select {
			case <-read.Done():
				return
			case <-retry.next:
			}
		}
	}()
}

// A wake may be the last notification even if settings aren't ready yet.
type proxyReadRetry struct {
	timer    *time.Timer
	next     <-chan time.Time
	failures int
}

func (r *proxyReadRetry) reset() {
	if r.timer != nil {
		r.timer.Stop()
	}
	*r = proxyReadRetry{}
}

func (r *proxyReadRetry) read(ctx context.Context, p *underlay, check checks) bool {
	if ctx.Err() != nil {
		return false
	}
	if p.reload(ctx, check) {
		r.reset()
		return true
	}
	if ctx.Err() == nil {
		delays := [...]time.Duration{1, 3, 10, 30, 60}
		r.timer = time.NewTimer(delays[min(r.failures, len(delays)-1)] * time.Second)
		r.next = r.timer.C
		r.failures++
	}
	return false
}

func (p *underlay) reload(ctx context.Context, check checks) bool {
	https, httpProxy, err := check.proxies(ctx)
	p.mu.Lock()
	defer p.mu.Unlock()
	if err != nil || ctx.Err() != nil {
		return false
	}
	if p.configure(https, httpProxy) {
		clear(p.last)
	}
	return true
}

// Caller holds p.mu.
func (p *underlay) configure(https, httpProxy *url.URL) bool {
	cfg := httpproxy.Config{NoProxy: httpproxy.FromEnvironment().NoProxy}
	if https != nil {
		cfg.HTTPSProxy = https.String()
	}
	if httpProxy != nil {
		cfg.HTTPProxy = httpProxy.String()
	}
	old := controlProxy(p.lookup)
	p.lookup = cfg.ProxyFunc()
	next := controlProxy(p.lookup)
	if p.system {
		p.viaProxy = next != nil
	}
	return old == nil && next != nil || old != nil && (next == nil || old.Host != next.Host)
}

func (p *underlay) paths() (via, udp string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	via, udp = "direct", "system"
	if p.viaProxy {
		via = "proxy"
	}
	if p.bound {
		udp = "bound"
	}
	return
}

func (p *underlay) proxy(u *url.URL) (*url.URL, error) {
	// Bootstrap DNS already dials a literal server IP itself.
	if u.Path == "/bootstrap-dns" {
		return nil, nil
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	control := "https://"+u.Hostname() == ipn.DefaultControlURL
	// netmon treats a change to this synthetic lookup as a major link
	// change, closing working streams and rebinding UDP.
	if control && u.Path == "/" && u.String() == netmon.LoginEndpointForProxyDetermination {
		return p.monProxy, nil
	}
	proxy, err := p.lookup(u)
	isControl := control && (u.Path == "/key" || u.Path == "/ts2021")
	isRelay := !control && u.Path == "/" && u.Scheme == "https"
	if p.system || !isControl && !isRelay {
		return proxy, err
	}
	if isControl {
		p.fetchKey = u.Path == "/key"
	}
	// OnlyTCP443 uses the very same synthetic URL as DERP. Its full scan
	// must neither count as a retry nor consume a pending recovery.
	if isRelay && p.measuring {
		if p.relayProxy {
			return proxy, nil
		}
		return nil, nil
	}

	if err != nil || proxy == nil {
		if isRelay {
			p.relayProxy = false
		}
		if u.Scheme == "https" {
			p.viaProxy = false
		}
		return nil, nil
	}

	// Even a successful anonymous check can't prove Noise or a particular
	// region works. Group staggered candidates, then alternate on retries
	// so a false positive OR a false negative can never exclude the proxy.
	key := u.Hostname() + u.Path
	prev := p.last[key]
	elapsed := time.Since(prev.start)
	if prev.start.IsZero() || elapsed >= retryInterval && p.preferProxy {
		prev = attempt{time.Now(), p.preferProxy}
	} else if elapsed >= pathBudget || u.Path == "/key" {
		prev = attempt{time.Now(), !prev.proxy}
		p.preferProxy = prev.proxy
	}
	p.last[key] = prev
	p.viaProxy = prev.proxy
	if isRelay {
		p.relayProxy = prev.proxy
	}
	if prev.proxy {
		return proxy, nil
	}
	return nil, nil
}

// SystemDial only handles the control side. netns exempts loopback proxy
// sockets. Reject synthetic destinations before dnscache tries bootstrap DNS.
func (p *underlay) dial(ctx context.Context, network, addr string) (net.Conn, error) {
	p.mu.Lock()
	direct, key, system := p.direct, p.fetchKey, p.system
	p.mu.Unlock()
	if system {
		return new(net.Dialer).DialContext(ctx, network, addr)
	}
	ctx, cancel := context.WithTimeout(ctx, pathBudget)
	defer cancel()
	c, err := realDial(direct)(ctx, network, addr)
	if err == nil && key {
		// controlclient closes the separate /key transport immediately
		// after this response. Never set a deadline on a Noise stream.
		c.SetDeadline(time.Now().Add(pathBudget))
	}
	return c, err
}

// A positive STUN result alone doesn't imply DERP is reachable. Try the
// actual HTTP upgrade, without sending a client key or any other identity.
func probeDERP(ctx context.Context, mon *netmon.Monitor, n *tailcfg.DERPNode, proxy *url.URL) bool {
	port := n.DERPPort
	if port == 0 {
		port = 443
	}
	if port < 1 || port > 65535 {
		return false
	}
	var addrs []netip.AddrPort
	for _, s := range []string{n.IPv4, n.IPv6} {
		if ip, err := netip.ParseAddr(s); err == nil && !fakeRange.Contains(ip.Unmap()) {
			addrs = append(addrs, netip.AddrPortFrom(ip, uint16(port)))
		}
	}
	if len(addrs) == 0 && proxy == nil {
		return false
	}
	d := netns.NewDialer(logger.Discard, mon)
	tr := &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return netx.RaceDial(ctx, addrs, d.DialContext, 50*time.Millisecond)
	}}
	if proxy != nil {
		tr = &http.Transport{Proxy: http.ProxyURL(proxy)}
	}
	// HTTP/2 rejects the HTTP/1.1 Upgrade header, including after CONNECT.
	tr.Protocols = new(http.Protocols)
	tr.Protocols.SetHTTP1(true)
	defer tr.CloseIdleConnections()
	target := url.URL{Scheme: "https", Host: net.JoinHostPort(n.HostName, strconv.Itoa(port)), Path: "/derp"}
	req, err := http.NewRequestWithContext(ctx, "GET", target.String(), nil)
	if err != nil {
		return false
	}
	req.Header.Set("Connection", "Upgrade")
	req.Header.Set("Upgrade", "DERP")
	resp, err := tr.RoundTrip(req)
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode == http.StatusSwitchingProtocols && strings.EqualFold(resp.Header.Get("Upgrade"), "DERP")
}

func pathCheck(ctx context.Context, mon *netmon.Monitor, proxy *url.URL) (*tailcfg.DERPMap, bool) {
	dm := publicMap(ctx, mon, proxy)
	return dm, dm != nil && anyDERP(ctx, dm, func(ctx context.Context, n *tailcfg.DERPNode) bool {
		return probeDERP(ctx, mon, n, proxy)
	})
}

func anyDERP(ctx context.Context, dm *tailcfg.DERPMap, probe func(context.Context, *tailcfg.DERPNode) bool) bool {
	// Stagger the regions and stop at the first usable relay. Do not
	// override Tailscale's region selection with the winner of this race.
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	results := make(chan bool, len(dm.Regions))
	pending := 0
	for _, r := range dm.Regions {
		if r.Avoid || r.NoMeasureNoHome || !r.CanServeDERP() {
			continue
		}
		delay := time.Duration(pending) * 40 * time.Millisecond
		pending++
		go func() {
			select {
			case <-time.After(delay):
			case <-ctx.Done():
				return
			}
			for _, n := range r.Nodes {
				if !n.STUNOnly && probe(ctx, n) {
					results <- true
					return
				}
			}
			results <- false
		}()
	}
	for range pending {
		select {
		case ok := <-results:
			if ok {
				return true
			}
		case <-ctx.Done():
			return false
		}
	}
	return false
}

type checks struct {
	tcp     func(context.Context, *netmon.Monitor, *url.URL) (*tailcfg.DERPMap, bool)
	udp     func(context.Context, *netmon.Monitor) bool
	proxies func(context.Context) (*url.URL, *url.URL, error)
}

func physicalUDP(ctx context.Context, mon *netmon.Monitor) bool {
	if !boundUDP(mon) {
		return false
	}
	r := stunReport(ctx, mon, dnsfallback.GetDERPMap(), false)
	return r != nil && r.UDP
}

// Run the two independent checks concurrently under a single deadline.
// Only the watcher calls this after startup. Never wait in the proxy hook.
func (p *underlay) refresh(parent context.Context, check checks, networkChange bool) bool {
	ctx, cancel := context.WithTimeout(parent, pathBudget)
	defer cancel()
	p.mu.Lock()
	proxy := controlProxy(p.lookup)
	mon, bound, prefer := p.mon, p.bound, p.preferProxy
	p.mu.Unlock()
	var wg sync.WaitGroup
	if check.udp != nil && (networkChange || !bound) {
		wg.Go(func() { bound = check.udp(ctx, mon) })
	}
	checked := proxy != nil && (networkChange || !prefer)
	if checked {
		_, prefer = check.tcp(ctx, mon, proxy)
	}
	wg.Wait()
	p.mu.Lock()
	defer p.mu.Unlock()
	if parent.Err() != nil {
		return p.bound
	}
	if networkChange || checked && prefer {
		p.preferProxy = prefer && proxy != nil
		clear(p.last)
	}
	return bound
}

func setupUnderlay(ctx context.Context, s *tsnet.Server, check checks, choice string) *underlay {
	p := &underlay{lookup: httpproxy.FromEnvironment().ProxyFunc(), last: make(map[string]attempt), system: true}
	p.monProxy = controlProxy(p.lookup)
	p.viaProxy = p.monProxy != nil
	netns.SetEnabled(false)
	if tshttpproxy.SetProxyFunc(p.proxy) != nil {
		return p
	}
	// Both hooks must be installed before tsnet starts, even if we never
	// leave system mode. No mixed probes or home selection run by default.
	s.SystemDial = p.dial
	if choice != mixedPolicy {
		return p
	}
	p.mon = netmon.NewStatic()
	netns.SetEnabled(true)
	p.direct = netns.NewDialer(logger.Discard, p.mon)
	p.bound = p.refresh(ctx, check, true)
	p.activate()
	netns.SetEnabled(p.bound)
	return p
}

func (p *underlay) activate() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.system = false
	p.fetchKey = false
	p.viaProxy, p.relayProxy = p.preferProxy, p.preferProxy
}

type udpSockets interface {
	LocalPort() uint16
	SetPreferredPort(uint16)
	ReSTUN(string)
}

type policySockets interface {
	udpSockets
	DebugForcePreferDERP(tailcfg.DERPRegionID)
	GetLastNetcheckReport(context.Context) *netcheck.Report
}

// Rebind() would also evict the loopback DERP connection. Changing the
// preferred UDP port only reopens UDP. Restore tsnet's automatic port (0),
// even if the engine has already reset the preference during a reconfig.
func (p *underlay) switchUDP(ms udpSockets, bound bool) {
	netns.SetEnabled(bound)
	ms.SetPreferredPort(ms.LocalPort())
	ms.SetPreferredPort(0)
	netns.SetEnabled(!p.system) // future direct TCP dials still bypass the TUN
	p.mu.Lock()
	p.bound = bound
	p.mu.Unlock()
	ms.ReSTUN("herdr-udp")
}

func (p *underlay) manage(ctx context.Context, s *tsnet.Server, check checks, choice string) *policySwitch {
	n := &policySwitch{dir: s.Dir, choice: choice}
	if s.SystemDial == nil {
		// The one-shot proxy hook was unavailable. Keep the requested
		// policy for the next launch and remain on system routing.
		n.start = func() func() { return nil }
		n.restore = func() {}
		n.proxyChanged = func() {}
		return n
	}
	mon, ms := s.Sys().NetMon.Get(), s.Sys().MagicSock.Get()
	n.start = func() func() {
		return p.watch(ctx, mon, ms, check, func(ctx context.Context, home *homeChoice) {
			home.update(ctx, s, p)
		})
	}
	n.proxyChanged = func() { p.proxyChanged(ctx, check) }
	n.restore = func() {
		p.restoreSystem(ms)
		// The departing watcher may have been interrupted mid-read.
		n.proxyChanged()
	}
	if choice == mixedPolicy {
		n.stop = n.start()
	}
	return n
}

func (p *underlay) watch(ctx context.Context, mon *netmon.Monitor, ms policySockets, check checks, updateHome func(context.Context, *homeChoice)) func() {
	netns.SetEnabled(true)
	ctx, stop := context.WithCancel(ctx)
	trial, abort := context.WithCancel(ctx)
	changed := make(chan struct{}, 1)
	link := false
	// Under p.mu, a proxy hint must never downgrade a pending link change.
	signal := func(rebind bool) {
		abort()
		link = link || rebind
		select {
		case changed <- struct{}{}:
		default:
		}
	}
	p.mu.Lock()
	if p.cancelRead != nil {
		p.cancelRead()
		p.cancelRead = nil
	}
	p.wakeProxy = func() { signal(false) }
	p.mon = mon
	p.direct = netns.NewDialer(logger.Discard, mon)
	activating := p.system
	if activating {
		// A live opt-in needs the same checks as a saved opt-in at launch.
		// Keep serving system dials until the cancellable trial completes.
		signal(true)
	}
	p.mu.Unlock()
	unregister := mon.RegisterChangeCallback(func(d *netmon.ChangeDelta) {
		if d.RebindLikelyRequired {
			p.mu.Lock()
			signal(true)
			p.mu.Unlock()
		}
	})
	done := make(chan struct{})
	go func() {
		defer close(done)
		tick := time.NewTicker(time.Second)
		defer tick.Stop()
		retry := time.Now().Add(retryInterval)
		port := ms.LocalPort()
		since := time.Now()
		var home homeChoice
		var readRetry proxyReadRetry
		defer readRetry.reset()
		networkChange := false
		for {
			readProxy := false
			select {
			case <-ctx.Done():
				return
			case <-changed:
				p.mu.Lock()
				abort()
				trial, abort = context.WithCancel(ctx)
				networkChange, link = networkChange || link, false
				p.mu.Unlock()
				readRetry.reset()
				readProxy = true
			case <-readRetry.next:
				readProxy = true
			case <-tick.C:
			}
			if trial.Err() != nil {
				continue
			}
			if readProxy {
				ok := readRetry.read(trial, p, check)
				if !networkChange {
					if ok {
						p.refresh(trial, checks{tcp: check.tcp}, true)
					}
					// A settings retry must not block or restart UDP checks.
					continue
				}
			}
			now := time.Now()
			bound := p.bound
			if networkChange || !now.Before(retry) {
				bound = p.refresh(trial, check, networkChange || !boundUDP(mon))
				if trial.Err() != nil {
					continue // superseded by a newer network
				}
				if activating {
					p.activate()
				}
				retry = now.Add(retryInterval)
			} else if r := ms.GetLastNetcheckReport(ctx); bound && r != nil && r.Now.After(since) && !r.UDP {
				// The real peer socket also gets the final say after the
				// three-second STUN window, even if preflight succeeded.
				bound = false
				retry = now.Add(retryInterval)
			}
			if bound != p.bound || !bound && (networkChange && !activating || port != ms.LocalPort()) {
				p.switchUDP(ms, bound)
				port = ms.LocalPort()
				since = time.Now()
			}
			if networkChange {
				since = time.Now()
				home.next = time.Time{}
				networkChange = false
			}
			activating = false
			updateHome(trial, &home)
		}
	}()
	return sync.OnceFunc(func() {
		stop()
		unregister()
		<-done
		p.mu.Lock()
		p.wakeProxy = nil
		p.mu.Unlock()
		abort()
	})
}

func initialVia() string {
	if controlProxy(httpproxy.FromEnvironment().ProxyFunc()) != nil {
		return "proxy"
	}
	return "direct"
}

// The previous watcher has stopped. Only reopen UDP if it was bound.
func (p *underlay) restoreSystem(ms policySockets) {
	netns.SetEnabled(false)
	p.mu.Lock()
	pending := p.system
	p.system = true
	p.viaProxy = controlProxy(p.lookup) != nil
	p.preferProxy, p.relayProxy, p.fetchKey, p.measuring = false, false, false, false
	clear(p.last)
	p.mu.Unlock()
	if pending {
		return
	}
	ms.DebugForcePreferDERP(0)
	if p.bound {
		p.switchUDP(ms, false)
	} else {
		ms.ReSTUN("herdr-system")
	}
}
