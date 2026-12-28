package main

import (
	"io"
	"net"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// A private Unix socket per exercise. Both devices use this exact path, so
// the bridge derives the same Herdr identity and shares its input locks.
type labProxy struct {
	listeners []*net.UnixListener
	mu        sync.Mutex
	clients   map[net.Conn]bool
	offline   bool
}

func startProxy() *labProxy {
	p := &labProxy{clients: make(map[net.Conn]bool)}
	p.listen(socketPath)
	// Herdr's terminal CLI opens the companion socket in the same
	// directory, even when HERDR_SOCKET_PATH names a custom socket.
	p.listen(filepath.Join(filepath.Dir(socketPath), "herdr-client.sock"))
	return p
}

func (p *labProxy) listen(destination string) {
	real, err := filepath.EvalSymlinks(destination)
	must(err)
	check(real == destination, "unexpected lab socket symlink")
	path := filepath.Join(os.TempDir(), filepath.Base(destination))
	ln, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	must(err)
	ln.SetUnlinkOnClose(false)
	must(os.Chmod(path, 0600))
	p.listeners = append(p.listeners, ln)
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			p.mu.Lock()
			if p.offline {
				c.Close()
			} else {
				p.clients[c] = true
				go p.forward(c, destination)
			}
			p.mu.Unlock()
		}
	}()
}

func (p *labProxy) forward(c net.Conn, destination string) {
	defer func() {
		c.Close()
		p.mu.Lock()
		delete(p.clients, c)
		p.mu.Unlock()
	}()
	// Never derive the destination from the client or the environment.
	server, err := net.DialTimeout("unix", destination, time.Second)
	if err != nil {
		return
	}
	defer server.Close()
	go func() {
		io.Copy(server, c)
		server.Close()
	}()
	io.Copy(c, server)
}

// Closing both existing subscriptions and new requests exercises the
// worker's real loss detection and resubscription backoff.
func (p *labProxy) setOffline(offline bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.offline = offline
	if offline {
		for c := range p.clients {
			c.Close()
		}
	}
}

func (p *labProxy) close() {
	for _, ln := range p.listeners {
		ln.Close()
	}
	p.setOffline(true)
}
