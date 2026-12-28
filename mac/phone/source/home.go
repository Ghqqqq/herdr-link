package main

import (
	"context"
	"net/url"
	"time"

	"tailscale.com/net/netcheck"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
)

// Keep the incumbent through small changes and require two decisive scans
// before moving a working home. Never retain an excluded or absent region.
type homeChoice struct {
	id, challenger tailcfg.DERPRegionID
	next           time.Time
	proxy          bool
}

func (h *homeChoice) choose(dm *tailcfg.DERPMap, r *netcheck.Report) tailcfg.DERPRegionID {
	eligible := func(id tailcfg.DERPRegionID) bool {
		reg := dm.Regions[id]
		return reg.CanServeDERP() && !reg.Avoid && !reg.NoMeasureNoHome && r.RegionLatency[id] > 0
	}
	best := r.PreferredDERP
	if !eligible(best) {
		h.challenger = 0
		return 0
	}
	if eligible(h.id) && best != h.id {
		old, d := r.RegionLatency[h.id], r.RegionLatency[best]
		if old-d < 20*time.Millisecond || d > old*4/5 {
			h.challenger = 0
			return h.id
		}
		if h.challenger != best {
			h.challenger = best
			return h.id
		}
	}
	h.challenger = 0
	return best
}

type homeSocket interface {
	DebugForcePreferDERP(tailcfg.DERPRegionID)
	ForceSetNearestDERP(tailcfg.DERPRegionID) tailcfg.DERPRegionID
	ReSTUN(string)
}

type relayHealth interface {
	GetInPollNetMap() bool
	GetDERPRegionReceivedTime(tailcfg.DERPRegionID) time.Time
}

func (h *homeChoice) prefer(ms homeSocket, id tailcfg.DERPRegionID) {
	h.id = id
	ms.DebugForcePreferDERP(id) // zero restores ordinary selection
	ms.ReSTUN("herdr-home")
}

// Incremental STUN covers the fastest three plus the previous home. A
// winner outside that set needs a recent DERP frame for netcheck to accept
// the preference. Never force a move while disconnected from control.
func (h *homeChoice) warm(ctx context.Context, ms homeSocket, health relayHealth, id tailcfg.DERPRegionID) {
	if ctx.Err() != nil || !health.GetInPollNetMap() {
		return
	}
	if ms.ForceSetNearestDERP(id) != id {
		return
	}
	for time.Since(health.GetDERPRegionReceivedTime(id)) >= netcheck.PreferredDERPFrameTime {
		select {
		case <-ctx.Done():
			ms.ReSTUN("herdr-home-timeout")
			return
		case <-time.After(100 * time.Millisecond):
		}
	}
	if health.GetInPollNetMap() && ctx.Err() == nil {
		h.prefer(ms, id)
	}
}

func (p *underlay) relayPath() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.relayProxy
}

func (h *homeChoice) update(parent context.Context, s *tsnet.Server, p *underlay) {
	ms, health := s.Sys().MagicSock.Get(), s.Sys().HealthTracker.Get()
	if parent.Err() != nil || !health.GetInPollNetMap() {
		return
	}
	// STUN can still succeed when the actual relay has stopped working.
	if h.id != 0 && time.Since(health.GetDERPRegionReceivedTime(h.id)) > netcheck.PreferredDERPKeepAliveTimeout {
		h.prefer(ms, 0)
		h.next = time.Time{}
	}
	proxy := p.relayPath()
	if proxy == h.proxy && time.Now().Before(h.next) {
		return
	}
	h.next, h.proxy = time.Now().Add(retryInterval), proxy

	// Never use the public/embedded map's IDs as live home IDs.
	ctx, cancel := context.WithTimeout(parent, pathBudget)
	defer cancel()
	lc, err := s.LocalClient()
	if err != nil {
		return
	}
	dm, err := lc.CurrentDERPMap(ctx)
	if err != nil || len(dm.Regions) == 0 {
		return
	}
	p.mu.Lock()
	p.measuring = true
	p.mu.Unlock()
	r := relayReport(ctx, p.mon, dm)
	p.mu.Lock()
	p.measuring = false
	p.mu.Unlock()
	if parent.Err() != nil || p.relayPath() != proxy || !health.GetInPollNetMap() {
		h.next = time.Time{}
		return
	}
	var id tailcfg.DERPRegionID
	if r != nil {
		id = h.choose(dm, r)
	}
	if id == 0 {
		if h.id != 0 {
			h.prefer(ms, 0)
		}
		return
	}
	if id == h.id && h.challenger == 0 {
		h.next = time.Now().Add(5 * time.Minute)
	}
	if last := ms.GetLastNetcheckReport(ctx); last != nil && last.PreferredDERP == id && time.Since(health.GetDERPRegionReceivedTime(id)) < netcheck.PreferredDERPKeepAliveTimeout {
		if h.id != id {
			h.prefer(ms, id)
		}
		return
	}

	// HTTPS latency alone doesn't prove the relay accepts an Upgrade.
	trial, stop := context.WithTimeout(parent, pathBudget)
	defer stop()
	for _, n := range dm.Regions[id].Nodes {
		if n.STUNOnly {
			continue
		}
		var endpoint *url.URL
		if proxy {
			endpoint, _ = p.lookup(&url.URL{Scheme: "https", Host: n.HostName, Path: "/"})
		}
		if probeDERP(trial, p.mon, n, endpoint) {
			if p.relayPath() == proxy {
				h.warm(trial, ms, health, id)
			}
			return
		}
	}
}
