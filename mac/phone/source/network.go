package main

import (
	"context"
	"fmt"
	"net"
	"net/netip"
	"slices"
	"sort"
	"strings"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
)

// Only classifications leave the network helper. Never retain endpoints, identities,
// proxy addresses or the peer map in the status file.
type linkFacts struct {
	route, region string // last explicit check while the phone isn't attached
	rtt           int
	Endpoint      string `json:"endpoint,omitempty"`
	Min           int    `json:"minMs,omitempty"`
	Max           int    `json:"maxMs,omitempty"`
	PublicPath    string `json:"egress,omitempty"`
	UDP           string `json:"udp,omitempty"`
	LAN           string `json:"lan,omitempty"`
	Nearest       int    `json:"nearestMs,omitempty"`
	Tunnel        int    `json:"tunnelMs,omitempty"`
	NAT           string `json:"mapping,omitempty"`
}

func nearby(links []netip.Prefix, phone []netip.AddrPort) string {
	private := false
	for _, ep := range phone {
		a := ep.Addr().Unmap()
		if !a.Is4() || !a.IsPrivate() {
			continue
		}
		private = true
		for _, p := range links {
			if p.IsValid() && p.Addr().IsPrivate() && p.Contains(a) && a != p.Addr() {
				return "candidate"
			}
		}
	}
	if len(links) == 0 || len(phone) == 0 {
		return "unknown"
	}
	if !private {
		return "no-private-v4"
	}
	return "different-prefix"
}

func localLinks() []netip.Prefix {
	var out []netip.Prefix
	interfaces, _ := net.Interfaces()
	for _, iface := range interfaces {
		if !strings.HasPrefix(iface.Name, "en") || iface.Flags&net.FlagUp == 0 || iface.Flags&net.FlagLoopback != 0 {
			continue
		}
		addrs, _ := iface.Addrs()
		for _, a := range addrs {
			p, err := netip.ParsePrefix(a.String())
			if err == nil && p.Addr().Is4() && p.Addr().IsPrivate() {
				out = append(out, p)
			}
		}
	}
	return out
}

func (h *hub) networkFacts(ctx context.Context, srv *tsnet.Server, lc *local.Client, peer device) (f linkFacts) {
	var outward netip.Addr
	if ms, ok := srv.Sys().MagicSock.GetOK(); ok {
		if r := ms.GetLastNetcheckReport(ctx); r != nil {
			outward = r.GlobalV4.Addr().Unmap()
			f.UDP = "unconfirmed"
			if r.UDP {
				f.UDP = "ok"
			}
			if val, known := r.MappingVariesByDestIP.Get(); known {
				if val {
					f.NAT = "varies"
				} else {
					f.NAT = "stable"
				}
			}
			for _, v := range r.RegionLatency {
				m := max(1, int(v.Round(time.Millisecond).Milliseconds()))
				if f.Nearest == 0 || m < f.Nearest {
					f.Nearest = m
				}
			}
		}
	}
	call, done := context.WithTimeout(ctx, time.Second)
	defer done()
	who, err := lc.WhoIs(call, peer.IP)
	h.Lock()
	owner, allowed := h.Owner, h.authorizedLocked(peer.ID)
	h.Unlock()
	ip, _ := netip.ParseAddr(peer.IP)
	if err == nil && allowed && who != nil && who.Node != nil && who.UserProfile != nil && string(who.Node.StableID) == peer.ID &&
		eligibleNode(who.Node.View(), who.UserProfile.ID, owner) && slices.Contains(who.Node.Addresses, netip.PrefixFrom(ip, ip.BitLen())) {
		f.LAN = nearby(localLinks(), who.Node.Endpoints)
		if outward.IsValid() && outward.IsGlobalUnicast() && !outward.IsPrivate() {
			for _, ap := range who.Node.Endpoints {
				a := ap.Addr().Unmap()
				if !a.Is4() || !a.IsGlobalUnicast() || a.IsPrivate() {
					continue
				}
				if a == outward {
					f.PublicPath = "shared"
					break
				}
				f.PublicPath = "separate"
			}
		}
	}
	return
}

// Never export a raw relay endpoint, even with a custom DERP map.
func regionCode(s string) string {
	if len(s) > 12 {
		return ""
	}
	for _, c := range s {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-') {
			return ""
		}
	}
	return s
}

func relayCode(p *ipnstate.PingResult, route string) string {
	if route == "relay" && p != nil && p.DERPRegionID != 0 {
		return regionCode(p.DERPRegionCode)
	}
	return ""
}

func sample(p *ipnstate.PingResult) (string, int) {
	if p == nil || p.Err != "" || p.LatencySeconds <= 0 {
		return "", 0
	}
	ms := max(1, int(p.LatencySeconds*1000+.5))
	if p.DERPRegionID != 0 || p.PeerRelay != "" {
		return "relay", ms
	}
	if p.Endpoint != "" {
		return "direct", ms
	}
	return "", 0 // TSMP cannot identify the path
}
func middle(v []int) int {
	if len(v) == 0 {
		return 0
	}
	sort.Ints(v)
	return (v[(len(v)-1)/2] + v[len(v)/2] + 1) / 2
}
func (f linkFacts) guidance(route string, latency int) string {
	if route == "direct" {
		if latency > 100 && f.Endpoint == "external" && f.LAN == "different-prefix" {
			return "已直连，仍经外网地址。两端显示不同网段，建议检查 Wi-Fi 隔离"
		}
		if latency > 100 {
			return "已建立直连，留意两端 Wi-Fi 或蜂窝信号"
		}
		return "已建立直连，Termius 可使用原主机"
	}
	if route == "" {
		return "检查手机上的 Tailscale 连接，再重新测试"
	}
	if f.LAN == "candidate" {
		return "发现同网段地址，检查本地网络权限及访客 Wi-Fi 隔离"
	}
	if f.LAN == "different-prefix" {
		return "两端显示不同网段，可检查 Wi-Fi 隔离或切换到个人热点再测"
	}
	if f.UDP == "unconfirmed" {
		return "Mac 暂未收到 UDP 探测响应，可测试同一 Wi-Fi"
	}
	return "仍在使用中继，可切到与 Mac 相同的 Wi-Fi 后再测"
}

// Probe the attached path. Without a session prefer an online primary.
func (h *hub) phoneLocked() device {
	if h.webCancel != nil && h.webPeer != "" {
		return h.peers[h.webPeer]
	}
	p := h.peers[h.Device]
	if h.shutdown == nil && !p.Online && h.peers[h.Second].Online {
		return h.peers[h.Second]
	}
	return p
}

// A single bounded user-triggered check. Re-run Tailscale's own endpoint
// discovery and warm the WireGuard path with one TSMP ping. No app data.
func (h *hub) checkPhone(ctx context.Context, lc *local.Client, srv *tsnet.Server) {
	h.Lock()
	if h.testing || h.Device == "" || !h.online || !h.Enabled || h.Owner == 0 || h.Owner != h.user {
		h.Unlock()
		return
	}
	peer := h.phoneLocked()
	if !h.authorizedLocked(peer.ID) || !peer.Online {
		h.testResult = "手机 Tailscale 未在线"
		h.facts = linkFacts{}
		h.hint = ""
		h.Unlock()
		h.notify()
		return
	}
	ip, err := netip.ParseAddr(peer.IP)
	if err != nil {
		h.Unlock()
		return
	}
	h.testing = true
	h.testSerial++
	token := h.testSerial
	h.testResult = "正在尝试直连已授权的 iPhone…"
	h.facts = linkFacts{}
	h.hint = ""
	h.Unlock()
	h.notify()
	go func() {
		valid := func() bool {
			h.Lock()
			defer h.Unlock()
			cur := h.phoneLocked()
			return token == h.testSerial && h.authorizedLocked(peer.ID) && cur.ID == peer.ID && cur.IP == peer.IP && cur.Online
		}
		if m, ok := srv.Sys().MagicSock.GetOK(); ok && valid() {
			m.ReSTUN("herdr-phone-check")
		}
		tunnel := 0
		if valid() {
			call, cancel := context.WithTimeout(ctx, 2200*time.Millisecond)
			p, e := lc.Ping(call, ip, tailcfg.PingTSMP)
			cancel()
			if e == nil && p != nil && p.Err == "" && p.LatencySeconds > 0 {
				tunnel = max(1, int(p.LatencySeconds*1000+.5))
			}
		}
		var results []int
		route, region := "", ""
		endpoint := ""
		for i := 0; i < 10 && valid(); i++ {
			call, cancel := context.WithTimeout(ctx, 1800*time.Millisecond)
			p, e := lc.Ping(call, ip, tailcfg.PingDisco)
			cancel()
			if r, v := sample(p); e == nil && r != "" {
				if code := relayCode(p, r); route != r || region != code {
					route, region = r, code
					results = nil
				}
				results = append(results, v)
				if ap, err := netip.ParseAddrPort(p.Endpoint); err == nil && r == "direct" {
					if ap.Addr().IsPrivate() {
						endpoint = "private"
					} else {
						endpoint = "external"
					}
				} else {
					endpoint = ""
				}
			}
			if route == "direct" && len(results) >= 5 {
				break
			}
			if i < 9 {
				select {
				case <-ctx.Done():
					return
				case <-time.After(375 * time.Millisecond):
				}
			}
		}
		var f linkFacts
		if valid() {
			f = h.networkFacts(ctx, srv, lc, peer)
			f.Tunnel = tunnel
		}
		h.Lock()
		if token == h.testSerial {
			h.testing = false
			h.testResult = "未收到手机响应"
			v := middle(results)
			if v > 0 {
				f.route, f.region, f.rtt = route, region, v
				f.Min = results[0]
				f.Max = results[len(results)-1]
				f.Endpoint = endpoint
			}
			h.facts = f
			h.hint = f.guidance(route, v)
			if v > 0 {
				label := "中继"
				if route == "direct" {
					label = "直连"
				}
				h.testResult = fmt.Sprintf("%s  %s  %d ms（%d 次）", time.Now().Format("15:04:05"), label, v, len(results))
			}
		}
		h.Unlock()
		h.notify()
	}()
}
