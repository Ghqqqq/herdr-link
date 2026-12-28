package main

import (
	"context"
	"net"
	"net/netip"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"
	"tailscale.com/net/netmon"
	"tailscale.com/net/netns"
	"tailscale.com/types/logger"
)

// netns deliberately treats an unknown interface as a successful unbound
// socket. Check the actual kernel option on the same listener as magicsock.
func boundUDP(mon *netmon.Monitor) bool {
	st := mon.InterfaceState()
	iface := st.Interface[st.DefaultRouteInterface]
	if !iface.IsUp() || !strings.HasPrefix(iface.Name, "en") {
		return false
	}
	pc, err := netns.Listener(logger.Discard, mon).ListenPacket(context.Background(), "udp4", ":0")
	if err != nil {
		return false
	}
	defer pc.Close()
	return boundSocket(pc.(syscall.Conn), iface.Index, false)
}

func boundTCP(mon *netmon.Monitor, c net.Conn) bool {
	st := mon.InterfaceState()
	iface := st.Interface[st.DefaultRouteInterface]
	ap, err := netip.ParseAddrPort(c.LocalAddr().String())
	fd, ok := c.(syscall.Conn)
	if !ok || err != nil || !iface.IsUp() || !strings.HasPrefix(iface.Name, "en") {
		return false
	}
	for _, p := range st.InterfaceIPs[iface.Name] {
		if p.Addr().Unmap() == ap.Addr().Unmap() {
			return boundSocket(fd, iface.Index, ap.Addr().Is6())
		}
	}
	return false
}

func boundSocket(c syscall.Conn, index int, v6 bool) bool {
	raw, err := c.SyscallConn()
	if err != nil {
		return false
	}
	level, opt := unix.IPPROTO_IP, unix.IP_BOUND_IF
	if v6 {
		level, opt = unix.IPPROTO_IPV6, unix.IPV6_BOUND_IF
	}
	ok := false
	err = raw.Control(func(fd uintptr) {
		got, err := unix.GetsockoptInt(int(fd), level, opt)
		ok = err == nil && got == index
	})
	return err == nil && ok
}
