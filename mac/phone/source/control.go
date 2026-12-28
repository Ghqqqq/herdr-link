package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/tailscale/peercred"
)

const appBuild = "12"
const closedByUser = 10
const maxControlLine = 4096

type controlState struct {
	update
	installState
	Type    string `json:"type"`
	Version string `json:"version"`
	Build   string `json:"build"`
}

type controlServer struct {
	initialPolicy string // read once, under running.lock

	install   *installWindow // owned by the host command loop
	lock      *os.File
	listener  *net.UnixListener
	file      os.FileInfo
	path      string
	commands  chan<- control
	heartbeat time.Duration
	accepted  chan struct{}
	workers   sync.WaitGroup
	mu        sync.Mutex
	latest    []byte
	clients   map[*controlClient]struct{}
}

type controlClient struct {
	conn   *net.UnixConn
	states chan []byte
	cancel context.CancelFunc
}

// On Darwin peercred reads SOL_LOCAL/LOCAL_PEERCRED, like getpeereid(3).
func controlUID(conn net.Conn) (string, bool) {
	cred, err := peercred.Get(conn)
	if err != nil {
		return "", false
	}
	return cred.UserID()
}

func owned(st os.FileInfo) bool {
	stat, ok := st.Sys().(*syscall.Stat_t)
	return ok && int(stat.Uid) == os.Getuid()
}

// Hold the lock from before inspecting the socket until after removing it.
// Never follow a symlink or unlink another kind of file, even during cleanup.
func listenControl(dir string, commands chan<- control, uid func(net.Conn) (string, bool), heartbeat time.Duration) (*controlServer, error) {
	st, err := os.Lstat(dir)
	if err != nil || !st.IsDir() || !owned(st) || st.Mode().Perm() != 0700 {
		return nil, os.ErrPermission
	}
	lock, err := os.OpenFile(filepath.Join(dir, "running.lock"), os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		return nil, err
	}
	ok := false
	defer func() {
		if !ok {
			lock.Close()
		}
	}()
	if err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return nil, err
	}
	path := filepath.Join(dir, "control.sock")
	if prev, err := os.Lstat(path); err == nil {
		if prev.Mode()&os.ModeSocket == 0 || !owned(prev) {
			return nil, os.ErrExist
		}
		if err = os.Remove(path); err != nil {
			return nil, err
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	ln, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		return nil, err
	}
	ln.SetUnlinkOnClose(false)
	file, err := os.Lstat(path)
	if err != nil || file.Mode()&os.ModeSocket == 0 || !owned(file) {
		ln.Close()
		return nil, os.ErrPermission
	}
	s := &controlServer{
		lock: lock, listener: ln, file: file, path: path, commands: commands,
		clients: make(map[*controlClient]struct{}), heartbeat: heartbeat, accepted: make(chan struct{}),
	}
	if err = os.Chmod(path, 0600); err != nil {
		ln.Close()
		s.remove()
		return nil, err
	}
	ok = true
	s.initialPolicy = readPolicy(dir)
	s.publish(update{State: "Starting", Policy: s.initialPolicy, Via: initialVia(), UDP: "system", Phones: []device{}, Keys: []string{}})
	go s.accept(uid)
	return s, nil
}

func (s *controlServer) remove() {
	if st, err := os.Lstat(s.path); err == nil && os.SameFile(st, s.file) {
		_ = os.Remove(s.path)
	}
}

func (s *controlServer) close() {
	s.listener.Close()
	<-s.accepted
	s.mu.Lock()
	for client := range s.clients {
		client.cancel()
	}
	s.mu.Unlock()
	s.workers.Wait()
	s.remove()
	s.lock.Close()
}

func (s *controlServer) accept(uid func(net.Conn) (string, bool)) {
	defer close(s.accepted)
	for {
		conn, err := s.listener.AcceptUnix()
		if err != nil {
			return
		}
		if user, ok := uid(conn); !ok || user != strconv.Itoa(os.Getuid()) {
			conn.Close()
			continue
		}
		s.mu.Lock()
		if len(s.clients) >= 8 {
			s.mu.Unlock()
			conn.Close()
			continue
		}
		ctx, cancel := context.WithCancel(context.Background())
		client := &controlClient{conn, make(chan []byte, 16), cancel}
		client.states <- s.latest
		s.clients[client] = struct{}{}
		s.mu.Unlock()
		s.workers.Add(2)
		go func() {
			defer s.workers.Done()
			defer cancel()
			readControls(ctx, conn, s.commands)
		}()
		go func() {
			defer s.workers.Done()
			defer func() {
				cancel()
				conn.Close()
				s.mu.Lock()
				delete(s.clients, client)
				s.mu.Unlock()
			}()
			client.write(ctx, s.heartbeat)
		}()
	}
}

func (s *controlServer) publish(v update) {
	raw, err := json.Marshal(controlState{v, s.install.snapshot(), "state", appVersion, appBuild})
	if err != nil {
		return
	}
	raw = append(raw, '\n')
	s.mu.Lock()
	defer s.mu.Unlock()
	if bytes.Equal(s.latest, raw) {
		return
	}
	s.latest = raw
	for client := range s.clients {
		select {
		case client.states <- raw:
		default:
			client.cancel() // Never block the host behind a full outbox.
		}
	}
}

func (c *controlClient) write(ctx context.Context, heartbeat time.Duration) {
	timer := time.NewTimer(heartbeat)
	defer timer.Stop()
	var last []byte
	for {
		select {
		case <-ctx.Done():
			return
		case last = <-c.states:
		case <-timer.C:
		}
		if err := c.conn.SetWriteDeadline(time.Now().Add(2 * time.Second)); err != nil {
			return
		}
		if _, err := c.conn.Write(last); err != nil {
			return
		}
		timer.Reset(heartbeat)
	}
}

// Both inputs feed the same command queue. Only the private parent pipe
// may use quit (session shutdown or an installer update, no marker).
func readControls(ctx context.Context, r io.Reader, commands chan<- control) {
	in := bufio.NewReaderSize(r, maxControlLine+1)
	for {
		line, err := in.ReadSlice('\n')
		if err != nil { // includes overlong lines and unterminated fragments
			return
		}
		var v control
		if !utf8.Valid(line) || json.Unmarshal(line, &v) != nil {
			continue
		}
		switch v.Action {
		case "login", "allow", "second.remove", "pause", "revoke", "check", "logout", "close", "network.system", "network.mixed", "install.open", "install.close":
			select {
			case commands <- v:
			case <-ctx.Done():
				return
			}
		}
	}
}

func readParent(ctx context.Context, r io.Reader, commands chan<- control) {
	in := bufio.NewScanner(r)
	for in.Scan() {
		var v control
		if json.Unmarshal(in.Bytes(), &v) == nil {
			select {
			case commands <- v:
			case <-ctx.Done():
				return
			}
		}
	}
}

type controlActions struct {
	login, check, logout func()
	network              func(string)
	install              func(control)
}

// Return -1 to keep serving, or the exit status to give the parent.
func (h *hub) dispatch(c control, state string, actions controlActions) int {
	switch c.Action {
	case "quit":
		return 0
	case "close":
		if err := markClosed(h.root); err != nil {
			h.change(control{Action: "pause"})
			h.Lock()
			h.info = "无法保存关闭状态，已暂停接入。请检查文件权限。"
			h.Unlock()
			return -1
		}
		return closedByUser
	case "login":
		if state != "Running" {
			actions.login()
		}
	case "check":
		actions.check()
	case "network.system":
		actions.network(systemPolicy)
	case "network.mixed":
		actions.network(mixedPolicy)
	case "install.open", "install.close":
		actions.install(c)
	case "logout":
		h.change(control{Action: "revoke"})
		actions.logout()
	default:
		h.change(c)
	}
	return -1
}

func markClosed(dir string) error {
	f, err := os.CreateTemp(dir, ".tmp-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if err = f.Close(); err != nil {
		return err
	}
	return os.Rename(f.Name(), filepath.Join(dir, "closed"))
}
