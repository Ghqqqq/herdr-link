package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"golang.org/x/sys/unix"
)

// Real WebSocket, lease, TCP and bridge. HOME, state, and Herdr's (absent)
// socket are private to this test. Never start a terminal or an assistant.
type putClient struct {
	*webClient
	root string
	deny atomic.Bool
}

func newPutClient(t *testing.T) *putClient {
	t.Helper()
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	c := &putClient{webClient: &webClient{}, root: filepath.Join(home, ".config/herdr/link-files")}
	g := webGateway(t, "")
	g.check = fakeCheck(func(context.Context, string) bool { return !c.deny.Load() })
	g.v2.command = func(ctx context.Context) *exec.Cmd {
		cmd := exec.CommandContext(ctx, "/opt/homebrew/bin/python3", "-I", "-B", "../../bridge/worker.py")
		cmd.Env = []string{"HOME=" + home, "HERDR_SOCKET_PATH=" + filepath.Join(home, "unused.sock"),
			"HERDR_BIN=/usr/bin/false", "LANG=en_US.UTF-8", "PATH=/usr/bin:/bin"}
		return cmd
	}
	c.ws = dialLive(t, g, "v2")
	m := c.read(t, "welcome")
	if !slices.Contains(m["features"].([]any), any("files")) {
		t.Fatal("no files support")
	}
	c.openPut(t)
	return c
}

func (c *putClient) openPut(t *testing.T) {
	sendV2(t, c.ws, `{"type":"web.open","nonce":"open_web"}`)
	m := c.read(t, "web.ready")
	c.ticket = m["ticket"].(string)
	c.addr = net.JoinHostPort("127.0.0.1", strconv.Itoa(int(m["port"].(float64))))
}

func (c *putClient) read(t *testing.T, want string) map[string]any {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 6*time.Second)
	defer cancel()
	for {
		kind, b, err := c.ws.Read(ctx)
		var m map[string]any
		if err != nil || kind != websocket.MessageText || json.Unmarshal(b, &m) != nil {
			t.Fatalf("waiting for %s: %v", want, err)
		}
		if m["type"] == "inbox" {
			continue
		}
		if m["type"] != want || m["conn"] != nil || bytes.Contains(b, []byte(c.root)) {
			t.Fatalf("want %s, got %s", want, b)
		}
		return m
	}
}

func (c *putClient) request(t *testing.T, nonce string, size int) {
	t.Helper()
	sendV2(t, c.ws, fmt.Sprintf(`{"type":"file.put","name":"../截图.JPG","size":%d,"kind":"image/jpeg",
		"nonce":%q,"token":"f_00000000000000000000000000000000","dir":"/"}`, size, nonce))
}

func (c *putClient) ready(t *testing.T, nonce string, size int) string {
	t.Helper()
	c.request(t, nonce, size)
	m := c.read(t, "file.ready")
	token, _ := m["token"].(string)
	if len(m) != 3 || m["nonce"] != nonce || !putToken.MatchString(token) || token == "f_"+strings.Repeat("0", 32) {
		t.Fatal(m)
	}
	return token
}

func (c *putClient) fail(t *testing.T, nonce, code string) {
	t.Helper()
	m := c.read(t, "file.error")
	if len(m) != 3 || m["nonce"] != nonce || m["code"] != code {
		t.Fatal(m)
	}
}

func (c *putClient) done(t *testing.T, conn *net.TCPConn, token string) {
	t.Helper()
	if err := conn.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	m := c.read(t, "file.done")
	if len(m) != 2 || m["token"] != token {
		t.Fatal(m)
	}
	expectWebClosed(t, conn)
}

func (c *putClient) files(t *testing.T, count int) []string {
	t.Helper()
	files, err := filepath.Glob(filepath.Join(c.root, "*", "*"))
	if err != nil || len(files) != count {
		t.Fatalf("expected %d files, got %v, %v", count, files, err)
	}
	return files
}

func TestWeb2PutConcurrentSlow(t *testing.T) {
	c := newPutClient(t)
	a := c.ready(t, "slow_one", 6)
	b := c.ready(t, "fast_one", 3)
	first := c.connect(t, "put:"+a, "ab", '+')
	c.connect(t, "put:"+a, "", '-') // already owned
	time.Sleep(120 * time.Millisecond)
	last := c.connect(t, "put:"+b, "第", '+')
	c.done(t, last, b)
	if _, err := first.Write([]byte("cdef")); err != nil {
		t.Fatal(err)
	}
	c.done(t, first, a)
	c.connect(t, "put:"+a, "", '-')
	got := map[string]bool{}
	for _, path := range c.files(t, 2) {
		for name, mode := range map[string]os.FileMode{c.root: 0700, filepath.Dir(path): 0700, path: 0600} {
			st, err := os.Lstat(name)
			if err != nil || st.Mode().Perm() != mode {
				t.Fatal(name, st, err)
			}
		}
		body, e := os.ReadFile(path)
		if e != nil || !strings.HasSuffix(path, ".jpg") {
			t.Fatal(path, e)
		}
		got[string(body)] = true
	}
	if !got["abcdef"] || !got["第"] {
		t.Fatal("lost early bytes", got)
	}
	zero := c.ready(t, "empty_00", 0)
	c.done(t, c.connect(t, "put:"+zero, "", '+'), zero)
	c.files(t, 3)
}

func TestWeb2PutLengthAndLimits(t *testing.T) {
	c := newPutClient(t)
	c.request(t, "too_large", putLimit+1)
	c.fail(t, "too_large", "too_large")
	c.request(t, "negative", -1)
	c.fail(t, "negative", "failed")
	for i, body := range []string{"abc", "abcde"} {
		n := fmt.Sprintf("length_%d", i)
		key := c.ready(t, n, 4)
		conn := c.connect(t, "put:"+key, body, '+')
		conn.CloseWrite()
		c.fail(t, n, "failed")
		c.files(t, 0)
	}
	key := c.ready(t, "too_many", 4)
	long := c.connect(t, "put:"+key, "abcd", '+')
	// Seeing all four bytes is insufficient. Extra bytes can arrive later.
	time.Sleep(80 * time.Millisecond)
	if _, err := long.Write([]byte("x")); err != nil {
		t.Fatal(err)
	}
	c.fail(t, "too_many", "failed") // no half-close
	c.files(t, 0)
	key = c.ready(t, "broken_1", 9)
	broken := c.connect(t, "put:"+key, "xyz", '+')
	broken.SetLinger(0)
	broken.Close()
	c.fail(t, "broken_1", "failed")
	c.files(t, 0)

	key = c.ready(t, "over_max", putLimit)
	over := c.connect(t, "put:"+key, "", '+')
	data := make([]byte, putLimit+1)
	if _, err := over.Write(data); err != nil {
		t.Fatal(err)
	}
	c.fail(t, "over_max", "too_large")
	c.files(t, 0)
	key = c.ready(t, "at_limit", putLimit)
	at := c.connect(t, "put:"+key, "", '+')
	if _, err := at.Write(data[:putLimit]); err != nil {
		t.Fatal(err)
	}
	c.done(t, at, key)
	path := c.files(t, 1)[0]
	st, err := os.Stat(path)
	if err != nil || st.Size() != putLimit {
		t.Fatal("wrong size", st, err)
	}
	if err := os.Truncate(path, (2<<30)-7); err != nil {
		t.Fatal(err)
	}
	// Unclaimed transfers already reserve their declared bytes.
	key = c.ready(t, "reserved", 7)
	c.request(t, "overflow", 1)
	c.fail(t, "overflow", "full")
	c.done(t, c.connect(t, "put:"+key, "1234567", '+'), key)
	c.request(t, "overflow2", 1)
	c.fail(t, "overflow2", "full")
}

func TestWeb2PutAuthorization(t *testing.T) {
	c := newPutClient(t)
	key := c.ready(t, "security", 3)
	bad := c.dial(t)
	fmt.Fprintf(bad, "HL1 %s put:%s\nabc", strings.Repeat("x", 48), key)
	checkWebStatus(t, bad, '-')
	c.deny.Store(true)
	c.connect(t, "put:"+key, "", '-')
	c.deny.Store(false)
	c.connect(t, "put:"+key+"x", "", '-')
	sendV2(t, c.ws, fmt.Sprintf(`{"type":"file.finish","token":%q,"code":""}`, key))
	sendV2(t, c.ws, fmt.Sprintf(`{"type":"file.done","token":%q}`, key))
	c.done(t, c.connect(t, "put:"+key, "abc", '+'), key)
	key = c.ready(t, "oldlease", 5)
	old := c.connect(t, "put:"+key, "ab", '+')
	sendV2(t, c.ws, `{"type":"web.close"}`)
	expectWebClosed(t, old)
	c.fail(t, "oldlease", "failed")
	c.files(t, 1)
	c.request(t, "no_lease", 1)
	c.fail(t, "no_lease", "failed")
	c.openPut(t)
	c.connect(t, "put:"+key, "", '-')
	key = c.ready(t, "not_used", 1)
	sendV2(t, c.ws, `{"type":"web.close"}`)
	c.fail(t, "not_used", "failed")
	c.openPut(t)
	c.connect(t, "put:"+key, "", '-')
}

func TestWeb2PutNoLinks(t *testing.T) {
	c := newPutClient(t)
	key := c.ready(t, "symlinks", 1)
	ongoing := c.ready(t, "replaced", 2)
	conn := c.connect(t, "put:"+ongoing, "a", '+')
	dirs, _ := filepath.Glob(filepath.Join(c.root, "*"))
	day := dirs[0]
	other := t.TempDir()
	if os.Rename(day, day+"-orig") != nil || os.Symlink(other, day) != nil {
		t.Fatal("setup")
	}
	if _, err := conn.Write([]byte("b")); err != nil {
		t.Fatal(err)
	}
	conn.CloseWrite()
	c.fail(t, "replaced", "failed")
	if list, err := os.ReadDir(day + "-orig"); err != nil || len(list) != 0 {
		t.Fatal("left an upload in a replaced directory")
	}
	c.connect(t, "put:"+key, "x", '-')
	c.fail(t, "symlinks", "failed")
	c.request(t, "symlinks2", 1)
	c.fail(t, "symlinks2", "failed")
	if list, err := os.ReadDir(other); err != nil || len(list) != 0 {
		t.Fatal("wrote through a symlink")
	}
}

func TestWeb2PutRollbackMovesBeforeDelete(t *testing.T) {
	c := newPutClient(t)
	key := c.ready(t, "rollback", 8)
	conn := c.connect(t, "put:"+key, "", '+')
	file, err := os.Open(c.files(t, 1)[0])
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	queue, err := unix.Kqueue()
	if err != nil {
		t.Fatal(err)
	}
	defer unix.Close(queue)
	watch := []unix.Kevent_t{{Ident: uint64(file.Fd()), Filter: unix.EVFILT_VNODE,
		Flags: unix.EV_ADD, Fflags: unix.NOTE_RENAME | unix.NOTE_DELETE}}
	if _, err := unix.Kevent(queue, watch, nil, nil); err != nil {
		t.Fatal(err)
	}
	conn.CloseWrite()
	c.fail(t, "rollback", "failed")
	c.files(t, 0)
	events := make([]unix.Kevent_t, 1)
	if n, err := unix.Kevent(queue, nil, events, &unix.Timespec{Sec: 1}); err != nil || n != 1 ||
		events[0].Fflags&unix.NOTE_RENAME == 0 {
		t.Fatal("rollback deleted the original name in place", events, err)
	}
}

func TestWeb2PutRollbackRechecksMovedFile(t *testing.T) {
	for _, tc := range []string{"replaced", "edited"} {
		t.Run(tc, func(t *testing.T) {
			folder := t.TempDir()
			dir, err := os.Open(folder)
			if err != nil {
				t.Fatal(err)
			}
			defer dir.Close()
			path := filepath.Join(folder, ".put-test")
			data := []byte("abcdefgh")
			if err := os.WriteFile(path, data, 0600); err != nil {
				t.Fatal(err)
			}
			proof := sha256.Sum256(data)
			var info unix.Stat_t
			if err := unix.Stat(path, &info); err != nil {
				t.Fatal(err)
			}
			// Reuse the checked name or edit the checked inode before the move.
			if tc == "replaced" {
				if err := os.Rename(path, path+".saved"); err != nil {
					t.Fatal(err)
				}
			} else {
				data = []byte("useredit")
			}
			if err := os.WriteFile(path, data, 0600); err != nil {
				t.Fatal(err)
			}
			if err := unix.UtimesNano(path, []unix.Timespec{info.Atim, info.Mtim}); err != nil {
				t.Fatal(err)
			}
			discardPut(int(dir.Fd()), filepath.Base(path), "f_"+webKey(16), &info, proof[:])
			if got, err := os.ReadFile(path); err != nil || !bytes.Equal(got, data) {
				t.Fatal("lost file at rollback", err)
			}
		})
	}
}

func TestWeb2PutInterrupted(t *testing.T) {
	c := newPutClient(t)
	block := strings.Repeat("a", 1<<20)
	key := c.ready(t, "interrupted", len(block)+10)
	conn := c.connect(t, "put:"+key, "", '+')
	tmp := c.files(t, 1)[0]
	if filepath.Base(tmp) != fmt.Sprintf(".put-%x", sha256.Sum256([]byte(key))) {
		t.Fatal("unexpected staging name")
	}
	if _, err := conn.Write([]byte(block)); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(3 * time.Second)
	for {
		st, err := os.Stat(tmp)
		if err != nil || time.Now().After(deadline) {
			t.Fatal("no staged prefix", err)
		}
		if st.Size() == int64(len(block)) {
			break
		}
		time.Sleep(time.Millisecond)
	}
	// The real worker committed the proof before the bytes became visible.
	db := filepath.Join(filepath.Dir(c.root), "iphone-net", "ledger.db")
	check := exec.Command("/opt/homebrew/bin/python3", "-I", "-B", "-c", `
import hashlib, os, sqlite3, sys
st = os.stat(sys.argv[2])
with sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True) as db:
    row, = db.execute("select dev,ino,upto,proof from attachment_puts")
    assert row == (st.st_dev, st.st_ino, st.st_size, hashlib.sha256(b"a"*st.st_size).digest())
`, db, tmp)
	if out, err := check.CombinedOutput(); err != nil {
		t.Fatal(err, string(out))
	}
	// An edit on the very same inode must survive even immediate error cleanup.
	if err := os.WriteFile(tmp, bytes.Repeat([]byte("b"), len(block)), 0600); err != nil {
		t.Fatal(err)
	}
	conn.CloseWrite()
	c.fail(t, "interrupted", "failed")
	if got, err := os.ReadFile(tmp); err != nil || len(got) != len(block) || got[0] != 'b' {
		t.Fatal("lost the edited file", err)
	}
}
