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
	"sync/atomic"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/tailscale/peercred"
)

const appBuild = "12"
const closedByUser = 10
const maxControlLine = 4096
const hostTimeout = 45 * time.Second

type controlState struct {
	update
	installState
	Type       string `json:"type"`
	Version    string `json:"version"`
	Build      string `json:"build"`
	Progress   int64  `json:"progress"`
	Generation string `json:"generation"`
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
	started   time.Time
	watchdog  *time.Timer
	accepted  chan struct{}
	quitting  atomic.Bool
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
	// A delayed launch can get here just after the old host committed close.
	if _, err = os.Lstat(filepath.Join(dir, "closed")); err == nil {
		return nil, os.ErrClosed
	} else if !os.IsNotExist(err) {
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
		clients: make(map[*controlClient]struct{}), heartbeat: heartbeat, started: time.Now(), accepted: make(chan struct{}),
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
			s.readControls(ctx, conn)
		}()
		go func() {
			defer s.workers.Done()
			defer func() {
				cancel()
				if s.quitting.Load() {
					conn.SetWriteDeadline(time.Now().Add(250 * time.Millisecond))
					_, _ = conn.Write([]byte("{\"type\":\"quit\"}\n"))
				}
				conn.Close()
				s.mu.Lock()
				delete(s.clients, client)
				s.mu.Unlock()
			}()
			client.write(ctx, s.heartbeat)
		}()
	}
}

// Only the host loop can renew this timer. Give its normal shutdown a chance
// before handing a wedged child back to the menu's bounded retry schedule.
func (s *controlServer) watchHost(cancel func(), exit func(int)) {
	s.watchdog = time.AfterFunc(hostTimeout, func() {
		cancel()
		time.AfterFunc(5*time.Second, func() { exit(1) })
	})
}

func (s *controlServer) publish(v update) {
	// A writer can repeat its last heartbeat while the host loop is stuck.
	progress := int64(time.Since(s.started)/(15*time.Second)) + 1
	raw, err := json.Marshal(controlState{v, s.install.snapshot(), "state", appVersion, appBuild, progress, strconv.FormatInt(s.started.UnixNano(), 10)})
	if err != nil {
		return
	}
	raw = append(raw, '\n')
	if s.watchdog != nil {
		s.watchdog.Reset(hostTimeout)
	}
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

// Only the private parent pipe may use quit or signal a proxy change.
func (s *controlServer) readControls(ctx context.Context, r io.Reader) {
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
			done := ctx.Done()
			// A stalled host can outlive the client and then exit before dispatch.
			if v.Action == "close" {
				_ = markClosed(filepath.Dir(s.path))
				done = s.accepted
			}
			select {
			case s.commands <- v:
			case <-done:
				return
			}
		}
	}
}

// Parent EOF also stops the host. Only an explicit quit should keep the home from reopening it.
func readParent(ctx context.Context, r io.Reader, commands chan<- control) bool {
	var proxy *time.Timer
	defer func() {
		if proxy != nil {
			proxy.Stop()
		}
	}()
	in := bufio.NewScanner(r)
	for in.Scan() {
		var v control
		if json.Unmarshal(in.Bytes(), &v) == nil {
			switch v.Action {
			case "quit":
				return true
			case "network.proxyChanged":
				// A single settings change can publish several snapshots.
				if proxy == nil {
					proxy = time.AfterFunc(time.Second, func() {
						select {
						case commands <- control{Action: "network.proxyChanged"}:
						case <-ctx.Done():
						}
					})
				} else {
					proxy.Reset(time.Second)
				}
				continue
			}
			select {
			case commands <- v:
			case <-ctx.Done():
				return false
			}
		}
	}
	return false
}

type controlActions struct {
	login, check, logout func()
	network              func(string)
	proxyChanged         func()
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
	case "network.proxyChanged":
		actions.proxyChanged()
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

func closeRequested(dir string) bool {
	st, err := os.Lstat(filepath.Join(dir, "closed"))
	return err == nil && st.Mode().IsRegular() && st.Size() == 0 && st.Mode().Perm() == 0600 && owned(st)
}

func markClosed(dir string) error {
	if closeRequested(dir) {
		return nil
	}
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
