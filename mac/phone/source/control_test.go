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
	"os/exec"
	"path/filepath"
	"reflect"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"tailscale.com/ipn/ipnstate"
)

func controlDir(t *testing.T) string {
	t.Helper()
	// Keep the pathname within Darwin's sockaddr_un even in a staged build.
	dir, err := os.MkdirTemp("/tmp", "herdr-control-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	return dir
}

func testControl(t *testing.T, beat time.Duration) (*controlServer, <-chan control) {
	t.Helper()
	commands := make(chan control, 20)
	s, err := listenControl(controlDir(t), commands, controlUID, beat)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(s.close)
	return s, commands
}

func dialControl(t *testing.T, s *controlServer) net.Conn {
	t.Helper()
	conn, err := net.DialTimeout("unix", s.path, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { conn.Close() })
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	return conn
}

func controlRead(t *testing.T, reader *bufio.Reader) controlState {
	t.Helper()
	line, err := reader.ReadBytes('\n')
	var state controlState
	if err != nil || json.Unmarshal(line, &state) != nil || state.Type != "state" || state.Version != appVersion || state.Build != appBuild {
		t.Fatal("missing control snapshot")
	}
	return state
}

func expectDisconnected(t *testing.T, conn net.Conn) {
	t.Helper()
	conn.SetReadDeadline(time.Now().Add(time.Second))
	n, err := conn.Read(make([]byte, 16))
	if n != 0 || err == nil || errors.Is(err, os.ErrDeadlineExceeded) {
		t.Fatal("expected socket disconnect")
	}
}

func TestControlLockAndFiles(t *testing.T) {
	dir := controlDir(t)
	path := filepath.Join(dir, "control.sock")
	serve := func() (*controlServer, error) { return listenControl(dir, nil, controlUID, time.Minute) }
	refuse := func() {
		t.Helper()
		if s, err := serve(); err == nil {
			s.close()
			t.Fatal("accepted unsafe path")
		}
	}
	if err := os.Chmod(dir, 0755); err != nil {
		t.Fatal(err)
	}
	refuse()
	os.Chmod(dir, 0700)
	target := filepath.Join(dir, "target")
	if err := os.WriteFile(target, []byte("keep"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
	refuse()
	if got, err := os.Readlink(path); err != nil || got != target {
		t.Fatal("changed symlink")
	}
	os.Remove(path)
	os.Rename(target, path)
	refuse()
	if data, err := os.ReadFile(path); err != nil || string(data) != "keep" {
		t.Fatal("changed regular file")
	}
	os.Remove(path)

	stale, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	stale.SetUnlinkOnClose(false)
	stale.Close()
	s, err := serve()
	if err != nil {
		t.Fatal(err)
	}
	for name, mode := range map[string]os.FileMode{dir: 0700, path: 0600, filepath.Join(dir, "running.lock"): 0600} {
		if st, err := os.Lstat(name); err != nil || st.Mode().Perm() != mode || !owned(st) {
			t.Fatal("wrong mode or owner")
		}
	}
	if _, err := serve(); !errors.Is(err, syscall.EWOULDBLOCK) {
		t.Fatal("second host acquired lock")
	}
	controlRead(t, bufio.NewReader(dialControl(t, s)))
	s.close()
	if _, err := os.Lstat(path); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("socket left behind")
	}
	s, err = serve()
	if err != nil {
		t.Fatal(err)
	}
	os.Remove(path)
	os.WriteFile(path, []byte("keep"), 0600)
	s.close()
	if got, err := os.ReadFile(path); err != nil || string(got) != "keep" {
		t.Fatal("removed replacement at shutdown")
	}
}

func TestControlPeerAndLimit(t *testing.T) {
	for _, ok := range []bool{false, true} {
		s, err := listenControl(controlDir(t), nil, func(net.Conn) (string, bool) {
			return strconv.Itoa(os.Getuid() + 1), ok
		}, time.Minute)
		if err != nil {
			t.Fatal(err)
		}
		expectDisconnected(t, dialControl(t, s))
		s.close()
	}
	s, _ := testControl(t, time.Minute)
	for range 8 {
		controlRead(t, bufio.NewReader(dialControl(t, s)))
	}
	expectDisconnected(t, dialControl(t, s))
}

func TestControlBroadcastAndPrivacy(t *testing.T) {
	s, _ := testControl(t, time.Minute)
	one := dialControl(t, s)
	a := bufio.NewReader(one)
	if first := controlRead(t, a); first.State != "Starting" || first.Policy != "system" || first.Via != initialVia() || first.UDP != "system" {
		t.Fatal("missing startup state")
	}
	v := update{State: "Running", Phones: []device{{ID: "private-id", Name: "private-phone", IP: "100.64.0.17", Online: true}},
		Second: &secondDevice{ID: "private-secondary", Name: "private-second-name", Online: true},
		Chosen: "private-id", Address: "100.64.0.10", URL: "https://login.tailscale.com/a/private", Keys: []string{"private-key"},
		Enabled: true, Hint: "private-hint", Info: "private-info", Policy: "mixed", Via: "proxy", UDP: "bound", Home: "xyz", Path: "relay", RTT: 70, Region: "abc"}
	s.publish(v)
	b := bufio.NewReader(dialControl(t, s))
	for _, r := range []*bufio.Reader{a, b} {
		if !reflect.DeepEqual(controlRead(t, r).update, v) {
			t.Fatal("wrong snapshot")
		}
	}
	s.publish(v)
	one.SetReadDeadline(time.Now().Add(80 * time.Millisecond))
	if _, err := a.ReadByte(); !errors.Is(err, os.ErrDeadlineExceeded) {
		t.Fatal("unchanged state repeated")
	}
	one.SetReadDeadline(time.Now().Add(time.Second))
	v.Phones[0].Name = "new-private-name"
	s.publish(v)
	for _, r := range []*bufio.Reader{a, b} {
		if !reflect.DeepEqual(controlRead(t, r).update, v) {
			t.Fatal("missing phone change")
		}
	}
	file := filepath.Join(filepath.Dir(s.path), "status.json")
	if err := writeSummary(file, v); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(file)
	var summary map[string]any
	if err != nil || json.Unmarshal(data, &summary) != nil || summary["state"] != "Running" || summary["policy"] != nil || summary["region"] != nil || summary["via"] != nil || summary["udp"] != nil || summary["home"] != nil ||
		bytes.Contains(data, []byte("private")) || bytes.Contains(data, []byte("100.64.")) || bytes.Contains(data, []byte("https:")) {
		t.Fatal("health check leaked private state or changed format")
	}
}

func TestControlHeartbeat(t *testing.T) {
	s, _ := testControl(t, 50*time.Millisecond)
	r := bufio.NewReader(dialControl(t, s))
	first := controlRead(t, r)
	if !reflect.DeepEqual(first, controlRead(t, r)) {
		t.Fatal("heartbeat missing")
	}
}

func TestControlSlowReader(t *testing.T) {
	s, commands := testControl(t, time.Minute)
	slow := dialControl(t, s)
	controlRead(t, bufio.NewReader(slow))
	fast := dialControl(t, s)
	reader := bufio.NewReader(fast)
	controlRead(t, reader)
	start := time.Now()
	s.publish(update{State: "Running", Info: strings.Repeat("a", 1024*1024)})
	if controlRead(t, reader).State != "Running" {
		t.Fatal("fast client blocked")
	}
	io.WriteString(fast, "{\"action\":\"check\"}\n")
	select {
	case <-commands:
	case <-time.After(time.Second):
		t.Fatal("command blocked")
	}
	if time.Since(start) > 1500*time.Millisecond {
		t.Fatal("writer blocked host")
	}
	for {
		s.mu.Lock()
		left := len(s.clients)
		s.mu.Unlock()
		if left == 1 {
			break
		}
		if time.Since(start) > 3500*time.Millisecond {
			t.Fatal("stuck writer not evicted")
		}
		time.Sleep(10 * time.Millisecond)
	}
	s.publish(update{State: "NeedsLogin"})
	if controlRead(t, reader).State != "NeedsLogin" {
		t.Fatal("lost healthy client")
	}
}

func TestControlInput(t *testing.T) {
	s, commands := testControl(t, time.Minute)
	conn := dialControl(t, s)
	controlRead(t, bufio.NewReader(conn))
	io.WriteString(conn, `{"action":"quit"}
{"action":"disconnect"}
{"action":"unsupported"}
{"action":"close"
{"action":false}
`+"{\"action\":\"close\",\"id\":\"\xff\"}\n")
	valid := `{"action":"check"}`
	io.WriteString(conn, valid+strings.Repeat(" ", maxControlLine-len(valid))+"\n")
	select {
	case command := <-commands:
		if command.Action != "check" {
			t.Fatal("accepted invalid command")
		}
	case <-time.After(time.Second):
		t.Fatal("lost valid command")
	}
	io.WriteString(conn, valid+strings.Repeat(" ", maxControlLine-len(valid)+1)+"\n")
	expectDisconnected(t, conn)
	conn = dialControl(t, s)
	controlRead(t, bufio.NewReader(conn))
	io.WriteString(conn, `{"action":"close"}`)
	conn.(*net.UnixConn).CloseWrite()
	expectDisconnected(t, conn)
	select {
	case <-commands:
		t.Fatal("accepted overlong or unfinished command")
	default:
	}
}

func TestOfflineNetworkCommands(t *testing.T) {
	s, commands := testControl(t, time.Minute)
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/bin/nc", "-w", "1", "-U", s.path)
	cmd.Stdin = strings.NewReader(`{"action":"network.mixed"}
{"action":"network.system"}
`)
	if err := cmd.Run(); err != nil {
		t.Fatal("local rollback command failed")
	}
	for _, want := range []string{"network.mixed", "network.system"} {
		select {
		case c := <-commands:
			if c.Action != want {
				t.Fatal("unexpected command order")
			}
		case <-ctx.Done():
			t.Fatal("network action not delivered")
		}
	}
}

func TestControlActions(t *testing.T) {
	s, commands := testControl(t, time.Minute)
	conn := dialControl(t, s)
	controlRead(t, bufio.NewReader(conn))
	h := hub{root: filepath.Dir(s.path), user: 42, online: true, peers: map[string]device{"one": {ID: "one"}}}
	var logins, checks, logouts int
	var policies []string
	actions := controlActions{login: func() { logins++ }, check: func() { checks++ }, logout: func() { logouts++ }, network: func(choice string) { policies = append(policies, choice) }}
	send := func(action, id string) int {
		t.Helper()
		want := control{Action: action, ID: id}
		raw, _ := json.Marshal(want)
		raw = append(raw, '\n')
		parent := make(chan control, 1)
		readParent(context.Background(), bytes.NewReader(raw), parent)
		if len(parent) != 1 || <-parent != want {
			t.Fatal("failed to read parent command")
		}
		if _, err := conn.Write(raw); err != nil {
			t.Fatal(err)
		}
		select {
		case got := <-commands:
			if got != want {
				t.Fatal("different socket command")
			}
			return h.dispatch(got, "NeedsLogin", actions)
		case <-time.After(time.Second):
			t.Fatal("command missing")
		}
		return -2
	}
	send("login", "")
	h.dispatch(control{Action: "login"}, "Running", actions)
	send("allow", "unknown")
	if h.Enabled {
		t.Fatal("bypassed permission check")
	}
	send("allow", "one")
	if !h.Enabled || h.Device != "one" {
		t.Fatal("allow")
	}
	h.Second = "two"
	send("second.remove", "")
	if !h.Enabled || h.Device != "one" || h.Second != "" {
		t.Fatal("remove secondary")
	}
	send("pause", "")
	if h.Enabled || h.Device != "one" {
		t.Fatal("pause")
	}
	send("allow", "one")
	if !h.Enabled {
		t.Fatal("resume")
	}
	send("check", "")
	send("network.mixed", "")
	send("network.system", "")
	send("revoke", "")
	if h.Device != "" || h.Enabled {
		t.Fatal("revoke")
	}
	send("allow", "one")
	send("logout", "")
	if h.Device != "" || h.Enabled || logins != 1 || checks != 1 || logouts != 1 || !reflect.DeepEqual(policies, []string{"mixed", "system"}) {
		t.Fatal("network actions")
	}
	marker := filepath.Join(h.root, "closed")
	if h.dispatch(control{Action: "quit"}, "", actions) != 0 {
		t.Fatal("parent quit")
	}
	if _, err := os.Lstat(marker); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("parent shutdown wrote marker")
	}
	if send("close", "") != 10 {
		t.Fatal("close exit status")
	}
	if st, err := os.Lstat(marker); err != nil || !st.Mode().IsRegular() || st.Mode().Perm() != 0600 || st.Size() != 0 {
		t.Fatal("closed marker")
	}
}

func TestControlURL(t *testing.T) {
	root := controlDir(t)
	h := hub{root: root}
	for _, url := range []string{"https://name@login.tailscale.com/a", "https://login.tailscale.com:443/a", "https://login.tailscale.com", "http://login.tailscale.com/a", "https://login.tailscale.com.evil.test/a", "https://login.tailscale.com/a"} {
		v := h.state(&ipnstate.Status{BackendState: "NeedsLogin", AuthURL: url}, root)
		if (v.URL != "") != (url == "https://login.tailscale.com/a") {
			t.Fatal("bad URL filter")
		}
	}
}
