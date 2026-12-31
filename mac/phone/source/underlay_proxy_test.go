package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"strings"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"tailscale.com/ipn"
	"tailscale.com/net/netmon"
	"tailscale.com/tailcfg"
)

const proxyNotice = `{"action":"network.proxyChanged"}` + "\n"

func TestParentProxyBurst(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		commands := make(chan control, 16)
		r, w := io.Pipe()
		defer w.Close()
		go readParent(t.Context(), r, commands)
		for range 10 {
			io.WriteString(w, proxyNotice)
			time.Sleep(100 * time.Millisecond)
		}
		io.WriteString(w, `{"action":"pause"}`+"\n")
		synctest.Wait()
		if len(commands) != 1 || (<-commands).Action != "pause" {
			t.Fatal("proxy burst reached the host queue or delayed pause")
		}
		time.Sleep(2 * time.Second)
		synctest.Wait()
		if len(commands) != 1 || (<-commands).Action != "network.proxyChanged" {
			t.Fatal("expected one proxy evaluation")
		}
		time.Sleep(2 * time.Minute)
		synctest.Wait()
		if len(commands) != 0 {
			t.Fatal("idle proxy polling")
		}
	})
	commands := make(chan control, 1)
	s := controlServer{commands: commands}
	s.readControls(t.Context(), strings.NewReader(proxyNotice))
	if len(commands) != 0 {
		t.Fatal("socket accepted a parent notification")
	}
}

func proxyHost(t *testing.T, p *underlay, target string) string {
	t.Helper()
	u, err := url.Parse(target)
	if err != nil {
		t.Fatal(err)
	}
	proxy, err := p.proxy(u)
	if err != nil {
		t.Fatal(err)
	}
	if proxy == nil {
		return ""
	}
	return proxy.Host
}

func TestProxyReload(t *testing.T) {
	t.Setenv("no_proxy", "")
	t.Setenv("NO_PROXY", ".excluded.invalid")
	p := fakeUnderlay(t)
	p.system, p.viaProxy = true, true
	p.monProxy = controlProxy(p.lookup)
	initial := proxyHost(t, p, netmon.LoginEndpointForProxyDetermination)
	for _, tt := range []struct {
		port, want, via string
		fail            bool
	}{
		{"0", "", "direct", false},
		{"8101", "127.0.0.1:8101", "proxy", false},
		{"8102", "127.0.0.1:8102", "proxy", false},
		{"0", "127.0.0.1:8102", "proxy", true},
		{"0", "", "direct", false},
	} {
		p.reload(t.Context(), checks{proxies: func(context.Context) (*url.URL, *url.URL, error) {
			if tt.fail {
				return nil, nil, errors.New("settings unavailable")
			}
			raw := "HTTPSEnable : 1\nHTTPSProxy : 127.0.0.1\nHTTPSPort : " + tt.port
			u := localProxy(raw, "HTTPS")
			return u, u, nil
		}})
		for _, target := range []string{ipn.DefaultControlURL + "/ts2021", "http://example.invalid/", "https://relay.invalid/"} {
			if got := proxyHost(t, p, target); got != tt.want {
				t.Errorf("got %q, want %q", got, tt.want)
			}
		}
		for _, target := range []string{"https://host.excluded.invalid/", "https://test.invalid/bootstrap-dns", "http://localhost/", "http://127.0.0.1/", "http://[::1]/"} {
			if proxyHost(t, p, target) != "" {
				t.Errorf("lost exclusion for %s", target)
			}
		}
		if via, udp := p.paths(); via != tt.via || udp != "system" {
			t.Errorf("got %s/%s, want %s/system", via, udp, tt.via)
		}
		if proxyHost(t, p, netmon.LoginEndpointForProxyDetermination) != initial {
			t.Error("proxy reload looks like a link change to netmon")
		}
	}
}

func TestProxyHintRoutes(t *testing.T) {
	for _, policy := range []string{systemPolicy, mixedPolicy} {
		t.Run(policy, func(t *testing.T) {
			t.Setenv("no_proxy", ".excluded.invalid")
			first, err := net.Listen("tcp4", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			defer first.Close()
			second, err := net.Listen("tcp4", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			defer second.Close()
			mon := new(netmon.Monitor)
			p := fakeUnderlay(t)
			p.system = policy == systemPolicy
			ms := new(fakeHome)
			synctest.Test(t, func(t *testing.T) {
				var settings string
				var failed bool
				var reads, tcp, udp int
				check := checks{
					proxies: func(context.Context) (*url.URL, *url.URL, error) {
						reads++
						if failed {
							return nil, nil, errors.New("settings unavailable")
						}
						return localProxy(settings, "HTTPS"), localProxy(settings, "HTTP"), nil
					},
					udp: func(context.Context, *netmon.Monitor) bool {
						udp++
						return true
					},
					tcp: func(_ context.Context, _ *netmon.Monitor, u *url.URL) (*tailcfg.DERPMap, bool) {
						tcp++
						if u.Host != first.Addr().String() && u.Host != second.Addr().String() {
							t.Error("unexpected trial endpoint")
						}
						return nil, true
					},
				}
				if policy == mixedPolicy {
					stop := p.watch(t.Context(), mon, ms, check, func(context.Context, *homeChoice) {})
					defer stop()
				}
				commands := make(chan control, 16)
				r, w := io.Pipe()
				defer w.Close()
				go readParent(t.Context(), r, commands)
				h := new(hub)
				actions := controlActions{proxyChanged: func() { p.proxyChanged(t.Context(), check) }}
				go func() {
					for {
						select {
						case <-t.Context().Done():
							return
						case c := <-commands:
							h.dispatch(c, "Running", actions)
						}
					}
				}()
				const target = ipn.DefaultControlURL + "/ts2021"
				var client, server net.Conn
				wantReads := 0
				for i, next := range []net.Listener{first, second, nil, nil, first} {
					failed = i == 2
					settings = "HTTPSEnable : 0\nHTTPEnable : 0"
					if next != nil {
						port := next.Addr().(*net.TCPAddr).AddrPort().Port()
						settings = fmt.Sprintf("HTTPSEnable : 1\nHTTPSProxy : 127.0.0.1\nHTTPSPort : %d\nHTTPEnable : 1\nHTTPProxy : 127.0.0.1\nHTTPPort : %d", port, port)
					}
					repeat := 1
					if i == 1 {
						repeat = 10
					}
					for range repeat {
						io.WriteString(w, proxyNotice)
						time.Sleep(100 * time.Millisecond)
					}
					time.Sleep(2 * time.Second)
					synctest.Wait()
					wantReads++
					if failed {
						wantReads++ // the first retry falls inside this two-second window
					}
					if reads != wantReads {
						t.Fatalf("after change %d, got %d settings reads, want %d", i, reads, wantReads)
					}
					if failed {
						next = second
					}
					want := ""
					if next != nil {
						want = next.Addr().String()
					}
					for _, dest := range []string{target, "https://relay.invalid/", "http://test.invalid/"} {
						if got := proxyHost(t, p, dest); got != want {
							t.Fatalf("change %d got %q, want %q", i, got, want)
						}
					}
					if proxyHost(t, p, "https://test.excluded.invalid/data") != "" || proxyHost(t, p, "https://relay.invalid/bootstrap-dns") != "" {
						t.Fatal("lost exclusion")
					}
					if next != nil {
						c, err := net.Dial("tcp4", proxyHost(t, p, target))
						if err != nil {
							t.Fatal(err)
						}
						defer c.Close()
						s, err := next.Accept()
						if err != nil {
							t.Fatal(err)
						}
						defer s.Close()
						if i == 0 {
							client, server = c, s
						}
					}
					var b [1]byte
					if _, err := client.Write([]byte{byte(i)}); err != nil {
						t.Fatal(err)
					}
					if _, err := io.ReadFull(server, b[:]); err != nil || b[0] != byte(i) {
						t.Fatal("existing stream was interrupted")
					}
				}
				if udp != 0 || len(ms.ports) != 0 || ms.stun != 0 {
					t.Fatal("proxy notification touched UDP")
				}
				if policy == mixedPolicy && tcp != 3 || policy == systemPolicy && tcp != 0 {
					t.Fatalf("got %d TCP trials", tcp)
				}
			})
		})
	}
}

func TestSupersededProxyRead(t *testing.T) {
	t.Setenv("no_proxy", ".excluded.invalid")
	synctest.Test(t, func(t *testing.T) {
		p := fakeUnderlay(t)
		p.system = true
		stale := make(chan struct{})
		release := make(chan struct{})
		check := fakeChecks(t, true, true)
		check.proxies = func(ctx context.Context) (*url.URL, *url.URL, error) {
			<-ctx.Done()
			close(stale)
			<-release
			return nil, nil, nil // late result must not clear the next lookup
		}
		p.proxyChanged(t.Context(), check)
		synctest.Wait()
		expectPath(t, p, ipn.DefaultControlURL+"/key", "proxy")
		p.proxyChanged(t.Context(), fakeChecks(t, true, true))
		synctest.Wait()
		close(release)
		synctest.Wait()
		select {
		case <-stale:
		default:
			t.Fatal("old settings read was not canceled")
		}
		expectPath(t, p, ipn.DefaultControlURL+"/key", "proxy")
	})
}

func TestProxyReadRetry(t *testing.T) {
	t.Setenv("no_proxy", ".excluded.invalid")
	for _, policy := range []string{systemPolicy, mixedPolicy} {
		for _, event := range []string{"recover", "newHint", "shutdown"} {
			t.Run(policy+"/"+event, func(t *testing.T) {
				synctest.Test(t, func(t *testing.T) {
					ctx, cancel := context.WithCancel(t.Context())
					defer cancel()
					p := fakeUnderlay(t)
					p.system, p.bound, p.preferProxy = policy == systemPolicy, policy == mixedPolicy, true
					ms := new(fakeHome)
					var reads, probes atomic.Int32
					check := checks{
						proxies: func(context.Context) (*url.URL, *url.URL, error) {
							if reads.Add(1) == 1 {
								return nil, nil, context.DeadlineExceeded
							}
							u, _ := url.Parse("http://127.0.0.1:8102")
							return u, u, nil
						},
						tcp: func(context.Context, *netmon.Monitor, *url.URL) (*tailcfg.DERPMap, bool) {
							probes.Add(1)
							return nil, true
						},
						udp: func(context.Context, *netmon.Monitor) bool {
							t.Error("settings retry checked UDP")
							return false
						},
					}
					if !p.system {
						stop := p.watch(ctx, new(netmon.Monitor), ms, check, func(context.Context, *homeChoice) {})
						defer stop()
					}
					p.proxyChanged(ctx, check)
					synctest.Wait()
					time.Sleep(500 * time.Millisecond)
					synctest.Wait()
					const target = ipn.DefaultControlURL + "/ts2021"
					if reads.Load() != 1 || probes.Load() != 0 || proxyHost(t, p, target) != "localhost:8080" {
						t.Fatal("failed read disturbed the previous route or retried too early")
					}
					switch event {
					case "recover":
						time.Sleep(500 * time.Millisecond)
					case "newHint":
						p.proxyChanged(ctx, check)
					case "shutdown":
						cancel()
					}
					synctest.Wait()
					var wantReads, wantProbes int32 = 2, 0
					if event == "shutdown" {
						wantReads = 1
					} else {
						if policy == mixedPolicy {
							wantProbes = 1
						}
						if reads.Load() != 2 || proxyHost(t, p, target) != "127.0.0.1:8102" {
							t.Fatalf("new port not applied after %d reads", reads.Load())
						}
					}
					time.Sleep(40 * time.Second)
					synctest.Wait()
					if reads.Load() != wantReads || probes.Load() != wantProbes || len(ms.ports) != 0 || ms.stun != 0 {
						t.Fatalf("got %d reads, %d probes and %d UDP changes", reads.Load(), probes.Load(), ms.stun)
					}
				})
			})
		}
	}
}

func TestProxyReadBackoff(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		p := fakeUnderlay(t)
		p.system = true
		delays := []int{1, 3, 10, 30, 60, 60}
		var reads atomic.Int32
		check := checks{proxies: func(context.Context) (*url.URL, *url.URL, error) {
			if int(reads.Add(1)) <= len(delays) {
				return nil, nil, errors.New("settings unavailable")
			}
			return nil, nil, nil
		}}
		p.proxyChanged(t.Context(), check)
		synctest.Wait()
		for i, delay := range delays {
			time.Sleep(time.Duration(delay)*time.Second - time.Millisecond)
			synctest.Wait()
			if int(reads.Load()) != i+1 {
				t.Fatalf("unexpected read count before retry %d: %d", i+1, reads.Load())
			}
			time.Sleep(time.Millisecond)
			synctest.Wait()
			if int(reads.Load()) != i+2 {
				t.Fatalf("missing retry after %d seconds", delay)
			}
		}
		time.Sleep(2 * time.Minute)
		synctest.Wait()
		if int(reads.Load()) != len(delays)+1 || proxyHost(t, p, ipn.DefaultControlURL+"/key") != "" {
			t.Fatal("successful disable did not finish the retry sequence")
		}
	})
}

func TestMixedProxyTrialAndRestore(t *testing.T) {
	t.Setenv("no_proxy", ".excluded.invalid")
	synctest.Test(t, func(t *testing.T) {
		p := fakeUnderlay(t)
		p.bound = true
		ms := new(fakeHome)
		var reads, probes, canceled int
		check := checks{
			proxies: func(context.Context) (*url.URL, *url.URL, error) {
				reads++
				u, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", 8100+reads))
				return u, u, nil
			},
			tcp: func(ctx context.Context, _ *netmon.Monitor, proxy *url.URL) (*tailcfg.DERPMap, bool) {
				probes++
				if probes == 2 {
					return nil, true
				}
				<-ctx.Done()
				canceled++
				return nil, false
			},
			udp: func(context.Context, *netmon.Monitor) bool {
				t.Error("proxy trial checked UDP")
				return false
			},
		}
		stop := p.watch(t.Context(), new(netmon.Monitor), ms, check, func(context.Context, *homeChoice) {})
		defer stop()
		signal := func() {
			p.proxyChanged(t.Context(), check)
			synctest.Wait()
		}
		signal()
		signal()
		const target = ipn.DefaultControlURL + "/key"
		if probes != 2 || canceled != 1 || proxyHost(t, p, target) != "127.0.0.1:8102" {
			t.Fatal("new port did not supersede a stale mixed trial")
		}
		signal()
		stop()
		if probes != 3 || canceled != 2 || len(ms.ports) != 0 || ms.stun != 0 || !p.bound {
			t.Fatal("proxy change disturbed bound UDP or left a trial running")
		}
		p.restoreSystem(ms)
		for range 2 {
			if proxyHost(t, p, target) != "127.0.0.1:8103" {
				t.Fatal("restoring system used an old port or kept alternating")
			}
		}
		signal()
		if proxyHost(t, p, target) != "127.0.0.1:8104" || probes != 3 || len(ms.ports) != 2 {
			t.Fatal("system no longer follows settings after leaving mixed")
		}
	})
}
