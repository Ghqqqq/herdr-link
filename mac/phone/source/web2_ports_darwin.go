package main

// libproc reads kernel snapshots without launching a command or connecting to
// any listener. Use the SDK's structs, including its IPv4-in-IPv6 union.

/*
#include <errno.h>
#include <libproc.h>
#include <arpa/inet.h>

// Return the number of listeners, -1 to grow the scratch space, or -2 on
// inspection failure. A descriptor can disappear at any point in the scan.
static int listeners(int pid, int own, struct proc_fdinfo *fds, int bytes, uint16_t *ports) {
	errno = 0;
	int n = proc_pidinfo(pid, PROC_PIDLISTFDS, 0, fds, bytes);
	if (n <= 0) return errno == 0 || errno == ESRCH ? 0 : -2;
	if (n >= bytes) return -1;
	int count = 0;
	for (int i = 0; i < n / sizeof(*fds); i++) {
		if (fds[i].proc_fdtype != PROX_FDTYPE_SOCKET) continue;
		struct socket_fdinfo info;
		if (proc_pidfdinfo(pid, fds[i].proc_fd, PROC_PIDFDSOCKETINFO, &info, sizeof(info)) != sizeof(info)) {
			if (own && errno != EBADF && errno != ESRCH && errno != ENOTSOCK && errno != ENOENT) return -2;
			continue;
		}
		struct tcp_sockinfo *tcp = &info.psi.soi_proto.pri_tcp;
		if (info.psi.soi_kind != SOCKINFO_TCP || tcp->tcpsi_state != TSI_S_LISTEN) continue;
		struct in_sockinfo *addr = &tcp->tcpsi_ini;
		uint32_t ip = ntohl(addr->insi_laddr.ina_46.i46a_addr4.s_addr);
		const struct in6_addr *ip6 = &addr->insi_laddr.ina_6;
		if (own || ((addr->insi_vflag & INI_IPV4) && (!ip || (ip >> 24) == 127)) ||
			((addr->insi_vflag & INI_IPV6) && (IN6_IS_ADDR_UNSPECIFIED(ip6) || IN6_IS_ADDR_LOOPBACK(ip6)))) {
			ports[count++] = ntohs(addr->insi_lport);
		}
	}
	return count;
}
*/
import "C"

import (
	"os"
	"syscall"
	"unsafe"
)

func webPIDs(kind, value int) ([]C.int, error) {
	for size := 32; size <= 1<<17; size *= 2 {
		ids := make([]C.int, size)
		bytes := size * C.sizeof_int
		n, err := C.proc_listpids(C.uint32_t(kind), C.uint32_t(value), unsafe.Pointer(&ids[0]), C.int(bytes))
		if n <= 0 {
			return nil, err
		}
		if int(n) < bytes {
			return ids[:n/C.sizeof_int], nil
		}
	}
	return nil, syscall.EOVERFLOW
}

// For admission, inspect only this process tree, independent of the watch
// snapshot, its UID filter and the 64-port publication limit. Fail closed if
// an owned process cannot be inspected.
func webListeningPorts(own bool) (map[int]bool, error) {
	pids := []C.int{C.int(os.Getpid())}
	if !own {
		var err error
		pids, err = webPIDs(C.PROC_UID_ONLY, os.Getuid())
		if err != nil {
			return nil, err
		}
	}
	fds := make([]C.struct_proc_fdinfo, 128)
	ports := make([]C.uint16_t, len(fds))
	out := make(map[int]bool)
	for i := 0; i < len(pids); i++ {
		pid := pids[i]
		if pid <= 0 {
			continue
		}
		var tree C.int
		if own {
			tree = 1
			children, err := webPIDs(C.PROC_PPID_ONLY, int(pid))
			if err != nil {
				return nil, err
			}
			pids = append(pids, children...)
		}
		for {
			n := C.listeners(pid, tree, &fds[0], C.int(len(fds)*C.sizeof_struct_proc_fdinfo), &ports[0])
			if n == -1 && len(fds) < 1<<20 {
				fds = make([]C.struct_proc_fdinfo, len(fds)*2)
				ports = make([]C.uint16_t, len(fds))
				continue
			}
			if n < 0 {
				if own {
					return nil, syscall.EIO
				}
				break
			}
			for _, port := range ports[:n] {
				out[int(port)] = true
			}
			break
		}
	}
	return out, nil
}
