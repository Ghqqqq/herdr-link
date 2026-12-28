//go:build nodefixture

package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"testing"
	"time"
	"unsafe"

	"github.com/coder/websocket"
	"tailscale.com/derp/derpserver"
	"tailscale.com/feature/buildfeatures"
	"tailscale.com/net/netns"
	"tailscale.com/net/stun/stuntest"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
)

type loopback struct{}

func (loopback) ListenPacket(ctx context.Context, network, _ string) (net.PacketConn, error) {
	return (&net.ListenConfig{}).ListenPacket(ctx, network, "127.0.0.1:0")
}

// No production bootstrap in this test. All three servers have loopback-only
// addresses. ts_omit_udptransport forces the synthetic peers through this DERP.
func TestIsolatedBridge(t *testing.T) {
	if buildfeatures.HasUDPTransport || buildfeatures.HasLogTail || buildfeatures.HasPortMapper {
		t.Fatal("unsafe fixture tags")
	}
	log.SetOutput(io.Discard)
	netns.SetEnabled(false)
	for _, k := range []string{"TS_AUTHKEY", "TS_AUTH_KEY", "TS_CLIENT_SECRET", "TS_ID_TOKEN", "TS_AUDIENCE", "TS_CLIENT_ID", "TSNET_FORCE_LOGIN"} {
		t.Setenv(k, "")
	}
	stun, done := stuntest.ServeWithPacketListener(t, loopback{})
	defer done()
	relay := derpserver.New(key.NewNode(), logger.Discard)
	defer relay.Close()
	derp := httptest.NewUnstartedServer(derpserver.Handler(relay))
	derp.Config.TLSNextProto = make(map[string]func(*http.Server, *tls.Conn, http.Handler))
	derp.StartTLS()
	defer derp.Close()
	const ip = "127.0.0.1"
	if !derp.Listener.Addr().(*net.TCPAddr).IP.Equal(net.ParseIP(ip)) {
		t.Fatal("relay")
	}
	region := &tailcfg.DERPRegion{RegionID: 1, RegionCode: "test", Nodes: []*tailcfg.DERPNode{{
		Name: "t1", RegionID: 1, HostName: ip, IPv4: ip, IPv6: "none", STUNPort: stun.Port, STUNTestIP: ip,
		DERPPort: derp.Listener.Addr().(*net.TCPAddr).Port, InsecureForTests: true,
	}}}
	ctrl := &testcontrol.Server{Logf: logger.Discard, CollectServices: "false", AllNodesSameUser: true,
		DERPMap:   &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{1: region}},
		DNSConfig: &tailcfg.DNSConfig{Proxied: true}, MagicDNSDomain: "test.invalid"}
	ctrl.HTTPTestServer = httptest.NewUnstartedServer(ctrl)
	ctrl.HTTPTestServer.Start()
	defer ctrl.HTTPTestServer.Close()
	addr := ctrl.HTTPTestServer.Listener.Addr().String()
	if !netip.MustParseAddrPort(addr).Addr().IsLoopback() {
		t.Fatal("control")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	create := func(name string) *node {
		dir := t.TempDir()
		store, err := openVault(dir, make([]byte, 32))
		if err != nil {
			t.Fatal(err)
		}
		s := &tsnet.Server{Dir: dir, Store: store, Hostname: name, ControlURL: "http://" + addr, AuthKey: "synthetic",
			UserLogf: logger.Discard, Logf: logger.Discard, SystemDial: func(ctx context.Context, network, target string) (net.Conn, error) {
				if target != addr {
					return nil, errors.New("nonfixture")
				}
				return (&net.Dialer{}).DialContext(ctx, network, target)
			}}
		if _, err = s.Up(ctx); err != nil {
			t.Fatal("fixture startup")
		}
		c, err := s.LocalClient()
		if err != nil {
			t.Fatal("client")
		}
		return &node{server: s, client: c, store: store}
	}
	host := create("stand-in")
	defer host.server.Close()
	phone := create("phone")
	owner := handle(register(phone))
	defer HLNodeStop(owner, 0)
	if phone.status().State != "running" {
		t.Fatal("missing identity")
	}
	target, _ := host.server.TailscaleIPs()
	payload := bytes.Repeat([]byte("x"), maxText)
	live, err := host.server.Listen("tcp", ":80")
	if err != nil {
		t.Fatal("listener")
	}
	server := http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v2/live" || r.Header.Get("X-Herdr-Client") != "ios-v2" {
			w.WriteHeader(403)
			return
		}
		ws, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer ws.CloseNow()
		ws.SetReadLimit(maxCommand)
		_, msg, err := ws.Read(ctx)
		if err != nil || len(msg) != maxCommand {
			return
		}
		if ws.Write(ctx, websocket.MessageText, payload) != nil {
			return
		}
		ws.Read(ctx)
	})}
	go server.Serve(live)
	defer server.Close()
	raw, err := host.server.Listen("tcp", ":49321")
	if err != nil {
		t.Fatal("raw")
	}
	defer raw.Close()
	go func() {
		conn, err := raw.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		conn.SetDeadline(time.Now().Add(10 * time.Second))
		got, err := io.ReadAll(conn)
		if err == nil && bytes.Equal(got, payload[:maxChunk]) {
			conn.Write([]byte("after FIN"))
		}
	}()
	id := HLReserve(owner, 0)
	defer HLClose(id)
	endpoint := append([]byte(target.String()), 0)
	open := func(h handle, p uint16) int {
		return int(HLOpen(h, (*char)(unsafe.Pointer(&endpoint[0])), portNumber(p)))
	}
	if result := open(id, 80); result != 0 {
		t.Fatalf("open WS %d", result)
	}
	if HLWrite(id, unsafe.Pointer(&payload[0]), maxCommand+1, 0) >= 0 || HLWrite(id, unsafe.Pointer(&payload[0]), maxCommand, 0) != 0 {
		t.Fatal("command limit")
	}
	buf := make([]byte, maxText)
	if HLRead(id, unsafe.Pointer(&buf[0]), maxText) != maxText || !bytes.Equal(buf, payload) {
		t.Fatal("2 MiB")
	}
	stream := HLReserve(owner, id)
	if stream == 0 || open(stream, 49321) != 0 {
		t.Fatal("raw open")
	}
	if HLWrite(stream, unsafe.Pointer(&payload[0]), maxChunk, 1) != 0 {
		t.Fatal("half-close")
	}
	n := HLRead(stream, unsafe.Pointer(&buf[0]), 100)
	if n != 9 || string(buf[:n]) != "after FIN" {
		t.Fatal("no answer after FIN")
	}
	for i := 2; i < maxHandles; i++ {
		if HLReserve(owner, id) == 0 {
			t.Fatal("early cap")
		}
	}
	if HLReserve(owner, id) != 0 {
		t.Fatal("unbounded")
	}
	HLClose(id)
	if get(uint64(stream)) != nil || HLReserve(owner, id) != 0 {
		t.Fatal("child survived parent")
	}
}
