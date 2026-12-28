package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"tailscale.com/ipn"
	"tailscale.com/net/dnscache"
	"tailscale.com/net/dnsfallback"
	"tailscale.com/net/netcheck"
	"tailscale.com/net/netmon"
	"tailscale.com/net/netns"
	"tailscale.com/net/tshttpproxy"
	"tailscale.com/tailcfg"
	"tailscale.com/types/logger"
)

// A shell invocation doesn't inherit the app's proxy environment. Match the
// launcher's restriction to an explicitly enabled local HTTP CONNECT proxy.
func localProxy(settings, proto string) *url.URL {
	fields := map[string]string{}
	for line := range strings.Lines(settings) {
		if k, v, ok := strings.Cut(line, " : "); ok {
			fields[strings.TrimSpace(k)] = strings.TrimSpace(v)
		}
	}
	port, err := strconv.ParseUint(fields[proto+"Port"], 10, 16)
	host := strings.ToLower(fields[proto+"Proxy"])
	if fields[proto+"Enable"] != "1" || err != nil || port == 0 ||
		(host != "localhost" && host != "127.0.0.1" && host != "::1") {
		return nil
	}
	return &url.URL{Scheme: "http", Host: net.JoinHostPort(host, fields[proto+"Port"])}
}

var fakeRange = netip.MustParsePrefix("198.18.0.0/15")

// Returning a dial error for a synthetic answer lets dnscache retry using
// authenticated bootstrap DNS on literal DERP addresses. Keep the TLS name.
func realDial(d netns.Dialer) func(context.Context, string, string) (net.Conn, error) {
	return func(ctx context.Context, network, address string) (net.Conn, error) {
		if ap, err := netip.ParseAddrPort(address); err == nil && fakeRange.Contains(ap.Addr().Unmap()) {
			return nil, errors.New("synthetic DNS answer")
		}
		return d.DialContext(ctx, network, address)
	}
}

// Public, unauthenticated endpoint also used by tailscale netcheck. A real
// control HTTPS response is a stronger test than a successful TCP connect.
func publicMap(ctx context.Context, mon *netmon.Monitor, proxy *url.URL) *tailcfg.DERPMap {
	tr := &http.Transport{DisableKeepAlives: true, Proxy: http.ProxyURL(proxy)}
	defer tr.CloseIdleConnections()
	if proxy == nil {
		dns := &dnscache.Resolver{LookupIPFallback: dnsfallback.MakeLookupFunc(logger.Discard, mon), Logf: logger.Discard}
		dial := dnscache.Dialer(realDial(netns.NewDialer(logger.Discard, mon)), dns)
		tr.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
			c, err := dial(ctx, network, addr)
			if err == nil && !boundTCP(mon, c) {
				c.Close()
				return nil, errors.New("unbound control connection")
			}
			return c, err
		}
	}
	req, _ := http.NewRequestWithContext(ctx, "GET", ipn.DefaultControlURL+"/derpmap/default", nil)
	resp, err := tr.RoundTrip(req)
	if err != nil {
		return nil
	}
	defer resp.Body.Close()
	var dm tailcfg.DERPMap
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&dm) != nil || len(dm.Regions) == 0 {
		return nil
	}
	return &dm
}

type measurement struct {
	Via      string         `json:"via"`
	BoundUDP bool           `json:"boundUDP"`
	Upgrade  bool           `json:"upgrade"`
	Control  bool           `json:"control"`
	UDP      bool           `json:"udp"`
	Home     string         `json:"home"`
	STUN     map[string]int `json:"stunMs"`
	HTTPS    map[string]int `json:"httpsMs"`
}

func timings(dm *tailcfg.DERPMap, r *netcheck.Report) map[string]int {
	out := map[string]int{}
	for id, d := range r.RegionLatency {
		if region := dm.Regions[id]; region != nil {
			if code := regionCode(region.RegionCode); code != "" {
				out[code] = max(1, int(d.Round(time.Millisecond).Milliseconds()))
			}
		}
	}
	return out
}

func stunReport(ctx context.Context, mon *netmon.Monitor, dm *tailcfg.DERPMap, verbose bool) *netcheck.Report {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	c := &netcheck.Client{NetMon: mon, Logf: logger.Discard, Verbose: verbose}
	if c.Standalone(ctx, "") != nil {
		return nil
	}
	r, _ := c.GetReport(ctx, dm, &netcheck.GetReportOpts{OnlySTUN: true})
	return r
}

func relayReport(ctx context.Context, mon *netmon.Monitor, dm *tailcfg.DERPMap) *netcheck.Report {
	// A fresh client scans every eligible live region. OnlyTCP443 uses the
	// actual DERP CONNECT/TLS dialer and excludes STUN and ICMP timings.
	c := &netcheck.Client{NetMon: mon, Logf: logger.Discard}
	r, _ := c.GetReport(ctx, dm, &netcheck.GetReportOpts{OnlyTCP443: true})
	return r
}

func measure(mon *netmon.Monitor, dm *tailcfg.DERPMap, m *measurement) {
	m.BoundUDP = boundUDP(mon)
	var udp *netcheck.Report
	var wg sync.WaitGroup
	wg.Go(func() { udp = stunReport(context.Background(), mon, dm, true) })
	tcp := relayReport(context.Background(), mon, dm)
	wg.Wait()
	m.record(dm, udp, tcp)
}

func (m *measurement) record(dm *tailcfg.DERPMap, udp, tcp *netcheck.Report) {
	if udp == nil {
		udp = new(netcheck.Report)
	}
	if tcp == nil {
		tcp = new(netcheck.Report)
	}
	m.UDP, m.STUN, m.HTTPS = udp.UDP, timings(dm, udp), timings(dm, tcp)
	home := udp.PreferredDERP
	if m.Via == "mixed" || home == 0 {
		home = tcp.PreferredDERP
	}
	if r := dm.Regions[home]; r != nil {
		m.Home = regionCode(r.RegionCode)
	}
}

func systemProxies(ctx context.Context) (https, httpProxy *url.URL, err error) {
	ctx, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	raw, err := exec.CommandContext(ctx, "/usr/sbin/scutil", "--proxy").Output()
	return localProxy(string(raw), "HTTPS"), localProxy(string(raw), "HTTP"), err
}

func runNetcheck(w io.Writer) int {
	// No tsnet.Server, local client, state directory or identity.
	os.Unsetenv("ALL_PROXY")
	os.Unsetenv("all_proxy")
	proxy, _, _ := systemProxies(context.Background())
	var current atomic.Pointer[url.URL]
	if tshttpproxy.SetProxyFunc(func(u *url.URL) (*url.URL, error) {
		if u.Path == "/bootstrap-dns" {
			return nil, nil
		}
		return current.Load(), nil
	}) != nil {
		return 1
	}
	mon := netmon.NewStatic()
	// Use the same map for all rows even when one control path fails.
	rows := []measurement{{Via: "direct"}, {Via: "proxy"}, {Via: "mixed"}}
	var dm *tailcfg.DERPMap
	for i := range rows {
		m := &rows[i]
		if i != 0 && proxy == nil {
			break
		}
		netns.SetEnabled(m.Via != "proxy")
		var target *url.URL
		if i != 0 {
			target = proxy
		}
		ctx, cancel := context.WithTimeout(context.Background(), pathBudget)
		public, upgrade := pathCheck(ctx, mon, target)
		cancel()
		m.Control, m.Upgrade = public != nil, upgrade
		if public != nil {
			dm = public
		}
	}
	if dm == nil {
		dm = dnsfallback.GetDERPMap()
	}
	out := json.NewEncoder(w)
	for i := range rows {
		m := &rows[i]
		if i != 0 {
			if proxy == nil {
				out.Encode(map[string]string{"via": m.Via, "error": "no-local-proxy"})
				continue
			}
			current.Store(proxy)
		}
		netns.SetEnabled(m.Via != "proxy")
		measure(mon, dm, m)
		if out.Encode(m) != nil {
			return 1
		}
	}
	if proxy == nil {
		return 1
	}
	return 0
}
