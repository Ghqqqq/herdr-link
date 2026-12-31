package main

import (
	"io"
	"net/http"
	"net/netip"
	"strings"
	"testing"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn/ipnstate"
)

func TestPhoneRoute(t *testing.T) {
	h := newV2Gateway(t).owner
	snapshot := v2Snapshot()
	snapshot.Self.Relay = "xyz"
	for _, peer := range snapshot.Peer {
		peer.Online = true
	}
	h.facts = linkFacts{route: "direct", rtt: 7}
	if v := h.state(snapshot, h.root); v.Path != "direct" || v.RTT != 7 || v.Region != "" || v.Home != "xyz" {
		t.Fatal("missing last check")
	}
	snapshot.Self.Relay = "invalid.example"
	h.webCancel = func() {}
	lc := &local.Client{OmitAuth: true, Transport: v2Transport(func(*http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"LatencySeconds":0.052,"DERPRegionID":1,"DERPRegionCode":"abc"}`))}, nil
	})}
	h.probe(t.Context(), lc)
	select {
	case <-h.wake:
	case <-time.After(2 * time.Second):
		t.Fatal("missing live measurement")
	}
	if v := h.state(snapshot, h.root); v.Path != "relay" || v.RTT != 52 || v.Region != "abc" || v.Home != "" {
		t.Fatal("live probe did not replace the check")
	}
	if relayCode(&ipnstate.PingResult{DERPRegionCode: "abc"}, "relay") != "" ||
		relayCode(&ipnstate.PingResult{DERPRegionID: 1, DERPRegionCode: "abc"}, "direct") != "" {
		t.Fatal("attributed a region to a non-DERP path")
	}
}

func TestDirectHintAppliesToBuiltInLink(t *testing.T) {
	hint := (linkFacts{}).guidance("direct", 7)
	if !strings.Contains(hint, "直连") || strings.Contains(hint, "Termius") {
		t.Fatalf("the built-in connection cannot be used for SSH: %s", hint)
	}
}

func TestLatencyMath(t *testing.T) {
	for _, tt := range []struct {
		input []int
		want  int
	}{{nil, 0}, {[]int{4, 1, 3}, 3}, {[]int{15, 1, 3, 4}, 4}, {[]int{990, 20, 1, 2, 866, 3}, 12}} {
		if got := middle(tt.input); got != tt.want {
			t.Errorf("median got=%d want=%d", got, tt.want)
		}
	}
	for _, tt := range []struct {
		input *ipnstate.PingResult
		route string
		ms    int
	}{{nil, "", 0}, {&ipnstate.PingResult{Err: "timeout"}, "", 0}, {&ipnstate.PingResult{LatencySeconds: .035}, "", 0}, {&ipnstate.PingResult{Endpoint: "192.0.2.1:41641", LatencySeconds: .0003}, "direct", 1}, {&ipnstate.PingResult{DERPRegionID: 2, LatencySeconds: .616}, "relay", 616}, {&ipnstate.PingResult{PeerRelay: "test", LatencySeconds: .2}, "relay", 200}} {
		r, m := sample(tt.input)
		if r != tt.route || m != tt.ms {
			t.Errorf("path %q/%d want %q/%d", r, m, tt.route, tt.ms)
		}
	}
}
func TestPrefixHints(t *testing.T) {
	links := []netip.Prefix{netip.MustParsePrefix("192.168.1.9/24")}
	for _, tt := range []struct {
		a    string
		want string
	}{{"192.168.1.1:50", "candidate"}, {"192.168.1.9:50", "different-prefix"}, {"192.168.0.1:50", "different-prefix"}, {"203.0.113.40:50", "no-private-v4"}, {"[2001:db8::1]:50", "no-private-v4"}} {
		if got := nearby(links, []netip.AddrPort{netip.MustParseAddrPort(tt.a)}); got != tt.want {
			t.Errorf("got=%s want=%s", got, tt.want)
		}
	}
	if nearby(links, nil) != "unknown" || nearby(nil, nil) != "unknown" {
		t.Error("missing data")
	}
}
