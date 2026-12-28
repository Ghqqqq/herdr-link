// Scripted v2 client for an isolated, real Herdr. The only direct writes to
// Herdr bootstrap a fresh, known test tab. All actions under test use /v2/live.
package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"maps"
	"math"
	"net"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/coder/websocket"
)

// The lab of this checkout. HERDR_LINK_LAB names another one.
var lab = func() string {
	if set := os.Getenv("HERDR_LINK_LAB"); set != "" {
		return set
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, "Documents", "herdr-link", ".lab")
}()
var socketPath = lab + "/x/herdr/herdr.sock"

type msg = map[string]any

func check(ok bool, why string) {
	if !ok {
		panic(why)
	}
}
func must(err error) {
	if err != nil {
		panic(err)
	}
}
func nonce() string {
	var buf [10]byte
	_, err := rand.Read(buf[:])
	must(err)
	return hex.EncodeToString(buf[:])
}
func str(m msg, k string) string { v, _ := m[k].(string); return v }
func obj(x any) msg              { m, _ := x.(msg); return m }
func list(x any) []any           { a, _ := x.([]any); return a }
func number(x any) int           { v, _ := x.(float64); return int(v) }
func find(a any, k, v string) msg {
	for _, x := range list(a) {
		if str(obj(x), k) == v {
			return obj(x)
		}
	}
	return nil
}
func rpc(method string, params msg) msg {
	s, err := net.DialTimeout("unix", socketPath, 2*time.Second)
	must(err)
	defer s.Close()
	s.SetDeadline(time.Now().Add(4 * time.Second))
	must(json.NewEncoder(s).Encode(msg{"method": method, "params": params, "id": "simhost"}))
	var out msg
	must(json.NewDecoder(io.LimitReader(s, 8<<20)).Decode(&out))
	check(out["error"] == nil, "isolated Herdr "+method+" "+str(obj(out["error"]), "code"))
	return obj(out["result"])
}
func snapshot() msg      { return obj(rpc("session.snapshot", msg{})["snapshot"]) }
func pane(id string) msg { return find(snapshot()["panes"], "terminal_id", id) }

var ansi = regexp.MustCompile(`\x1b\[[0-?]*[ -/]*[@-~]`)
var protectedPane = regexp.MustCompile(`^w1:p[1-6]$`)

func visible(id string) string {
	p := pane(id)
	check(p != nil, "test pane disappeared")
	result := rpc("pane.read", msg{"pane_id": p["pane_id"], "format": "ansi", "source": "visible", "lines": number(obj(p["scroll"])["viewport_rows"])})
	return ansi.ReplaceAllString(str(obj(result["read"]), "text"), "")
}

type trial struct {
	only                         string
	ctx                          context.Context
	failed                       bool
	binary, bridge, state, herdr string
	rtt, jitter, bandwidth       int
	cmd                          *exec.Cmd
	commands                     io.WriteCloser
	replies                      *bufio.Scanner
	host, site, agent, shell     string
	own                          map[string]string
	existing                     map[string]bool
	ws                           *websocket.Conn
	events                       <-chan msg
	epoch                        string
	inbox                        msg
	pending                      []msg
	pendingResults               int
	proxy                        *labProxy
	peer, stale                  bool
	view                         int
	live                         []string
	oldShellKey                  string
}

func (t *trial) run(name string, work func()) (ok bool) {
	started := time.Now()
	defer func() {
		elapsed := time.Since(started).Milliseconds()
		if err := recover(); err != nil {
			fmt.Printf("%-22s %6d ms  FAIL %v\n", name, elapsed, err)
			t.failed = true
			return
		}
		fmt.Printf("%-22s %6d ms  pass\n", name, elapsed)
	}()
	work()
	return true
}
func (t *trial) wait(d time.Duration, why string, f func() bool) {
	until := time.Now().Add(d)
	for !f() {
		check(time.Now().Before(until), why)
		select {
		case <-t.ctx.Done():
			panic("interrupted")
		case <-time.After(100 * time.Millisecond):
		}
	}
}
func (t *trial) start() {
	check(t.herdr == socketPath, "exercise requires the known lab socket")
	real, err := filepath.EvalSymlinks(t.herdr)
	must(err)
	check(real == socketPath, "unexpected lab socket symlink")
	t.existing = make(map[string]bool)
	for _, p := range list(snapshot()["panes"]) {
		t.existing[str(obj(p), "terminal_id")] = true
	}
	if !t.peer {
		t.proxy = startProxy()
	}
	t.cmd = exec.Command(t.binary, "-test.run=^TestSimHost$", "--", "--bridge", t.bridge, "--herdr", t.proxy.listeners[0].Addr().String(), "--state", t.state,
		"--peer="+strconv.FormatBool(t.peer),
		"--rtt", strconv.Itoa(t.rtt), "--jitter", strconv.Itoa(t.jitter), "--bandwidth", strconv.Itoa(t.bandwidth))
	t.cmd.Stderr = os.Stderr
	t.commands, err = t.cmd.StdinPipe()
	must(err)
	out, err := t.cmd.StdoutPipe()
	must(err)
	t.replies = bufio.NewScanner(out)
	must(t.cmd.Start())
	check(t.replies.Scan(), "host startup failed")
	var port int
	_, err = fmt.Sscanf(t.replies.Text(), "port=%d preview=%s", &port, &t.site)
	check(err == nil && port > 1023, "host startup failed: "+t.replies.Text())
	t.host = "127.0.0.1:" + strconv.Itoa(port)
	if !t.peer {
		fmt.Printf("simhost %s   RTT %d ms\n%-22s %9s  result\n", t.host, t.rtt, "case", "elapsed")
	}
}
func (t *trial) control(line string) {
	_, err := fmt.Fprintln(t.commands, line)
	must(err)
	check(t.replies.Scan() && t.replies.Text() == "OK "+line, "control "+line)
}
func (t *trial) track(id string) msg {
	check(strings.HasPrefix(id, "term_") && !t.existing[id], "not a new fixture terminal")
	p := pane(id)
	check(p != nil, "new tab missing from snapshot")
	pid := str(p, "pane_id")
	check(pid != "" && !protectedPane.MatchString(pid), "protected lab pane")
	t.own[id] = pid
	return p
}

// Only signal a process after resolving both identifiers of a tab created by
// this run. No process names, wildcard matching, group signals or server exit.
func (t *trial) finish() {
	if t.ws != nil {
		t.ws.CloseNow()
	}
	if t.commands != nil {
		t.commands.Close()
	}
	if t.cmd != nil && t.cmd.Process != nil {
		done := make(chan error, 1)
		go func() { done <- t.cmd.Wait() }()
		select {
		case err := <-done:
			if err != nil {
				fmt.Println("host exit:", err)
				t.failed = true
			}
		case <-time.After(5 * time.Second):
			_ = t.cmd.Process.Kill()
			<-done
			t.failed = true
		}
	}
	if !t.peer && t.proxy != nil {
		t.proxy.close()
	}
	for id, pid := range t.own {
		func() {
			defer func() {
				if err := recover(); err != nil {
					fmt.Println("cleanup:", err)
					t.failed = true
				}
			}()
			for _, field := range []string{"foreground_process_group_id", "shell_pid"} {
				if str(pane(id), "pane_id") != pid {
					return
				}
				info := obj(rpc("pane.process_info", msg{"pane_id": pid})["process_info"])
				n := number(info[field])
				if n <= 1 || (field != "shell_pid" && n == number(info["shell_pid"])) {
					continue
				}
				sig := syscall.SIGTERM
				if field == "shell_pid" {
					sig = syscall.SIGHUP
				}
				_ = syscall.Kill(n, sig)
				time.Sleep(200 * time.Millisecond)
			}
		}()
	}
}

func (t *trial) createAgent() {
	ws := str(snapshot(), "focused_workspace_id")
	check(ws != "", "no isolated workspace")
	created := rpc("tab.create", msg{"workspace_id": ws, "cwd": lab + "/proj", "focus": false, "label": "Simhost " + nonce()[:6]})
	p := obj(created["root_pane"])
	t.agent = str(p, "terminal_id")
	t.track(t.agent)
	pid := t.own[t.agent]
	check(pid == str(p, "pane_id"), "new pane identity changed")
	t.dial(false)
	t.oldShellKey = str(t.card(t.agent, 5*time.Second, func(m msg) bool { return m["agent"] == "shell" }), "key")
	time.Sleep(time.Second)
	rpc("pane.send_text", msg{"pane_id": pid, "text": "claude --model haiku --permission-mode default"})
	rpc("pane.send_keys", msg{"pane_id": pid, "keys": []string{"enter"}})
	var sid string
	t.wait(20*time.Second, "Haiku session did not appear", func() bool {
		p := pane(t.agent)
		sid = str(obj(p["agent_session"]), "value")
		return str(p, "agent") == "claude" && sid != "" && str(p, "agent_status") != "working"
	})
	// Keep this cheap and deterministic: a completed local job fixture for
	// this fresh session exercises the real Crew reader without dispatching jobs.
	jobs := filepath.Join(t.state, "duet", "state", "sim", "jobs")
	must(os.MkdirAll(jobs, 0700))
	at := time.Now().UnixMilli()
	job := msg{"id": "sample", "sessionId": sid, "agentName": "Simhost", "title": "Check fixture", "createdAt": at, "completedAt": at + 1,
		"status": "completed", "activity": []msg{{"type": "message", "body": "fixture activity", "at": at}},
		"result": msg{"summary": "fixture complete", "verification": []string{"one check"}}}
	raw, err := json.Marshal(job)
	must(err)
	must(os.WriteFile(filepath.Join(jobs, "sample.json"), raw, 0600))
	time.Sleep(time.Second)
}

func (t *trial) dial(refused bool) {
	if t.ws != nil {
		t.ws.CloseNow()
		t.ws = nil
	}
	ctx, cancel := context.WithTimeout(t.ctx, 5*time.Second)
	defer cancel()
	opts := &websocket.DialOptions{HTTPClient: &http.Client{Transport: &http.Transport{}}, HTTPHeader: http.Header{"X-Herdr-Client": {"ios-v2"}}}
	c, r, err := websocket.Dial(ctx, "ws://"+t.host+"/v2/live", opts)
	if refused {
		if c != nil {
			c.CloseNow()
		}
		check(err != nil && r != nil && r.StatusCode == 403, "wanted HTTP 403")
		return
	}
	must(err)
	t.ws = c
	t.pending = nil
	t.stale = true
	t.live = nil
	c.SetReadLimit(2 << 20)
	events := make(chan msg, 512)
	t.events = events
	go func() {
		defer close(events)
		for {
			kind, b, err := c.Read(t.ctx)
			if err != nil || kind != websocket.MessageText {
				return
			}
			var m msg
			if json.Unmarshal(b, &m) != nil {
				return
			}
			select {
			case events <- m:
			case <-t.ctx.Done():
				return
			}
		}
	}()
	t.write(msg{"type": "hello", "client": "ios-2"})
	ctx, stop := context.WithTimeout(t.ctx, 8*time.Second)
	defer stop()
	first := t.read(ctx)
	check(first["type"] == "welcome", "missing welcome before initial inbox")
	t.epoch = str(first, "epoch")
	check(t.epoch != "", "worker epoch missing")
	// A fresh worker can need a full second to report even a stale inbox.
	t.take("inbox", 4*time.Second, nil)
}
func (t *trial) write(m msg) {
	switch m["type"] {
	case "answer", "stop", "launch":
		check(!t.stale, "action unavailable with stale inbox")
	}
	ctx, cancel := context.WithTimeout(t.ctx, 5*time.Second)
	defer cancel()
	b, e := json.Marshal(m)
	must(e)
	must(t.ws.Write(ctx, websocket.MessageText, b))
}
func (t *trial) read(ctx context.Context) msg {
	var m msg
	for {
		select {
		case m = <-t.events:
			check(m != nil, "socket closed")
		case <-ctx.Done():
			panic(ctx.Err())
		}
		_, leaked := m["conn"]
		check(!leaked, "host leaked routing metadata")
		if !strings.HasPrefix(str(m, "type"), "term.") {
			break
		}
		view, ok := m["view"].(float64)
		check(ok, "terminal response missing view")
		if view == float64(t.view) {
			break
		}
	}
	switch m["type"] {
	case "inbox":
		t.stale = m["stale"] == true
		for _, v := range list(m["sessions"]) {
			c := obj(v)
			check(str(c, "agent") != "" && str(c, "key") != "", "inbox recipient missing")
			check(!t.stale || c["prompt"] == nil, "stale prompt exposed")
		}
		if !t.stale || t.inbox == nil {
			t.inbox = m
		} else {
			// Preserve the last full view even when the new worker knows
			// no sessions yet. Retire every answerable prompt.
			for _, v := range list(t.inbox["sessions"]) {
				delete(obj(v), "prompt")
			}
		}
	case "live":
		lines, ok := m["lines"].([]any)
		check(ok && len(lines) <= 3, "invalid live strip")
		t.live = nil // An empty array explicitly clears the strip.
		for _, line := range lines {
			s, ok := line.(string)
			check(ok, "invalid live line")
			t.live = append(t.live, s)
		}
	case "feed.snapshot", "feed.delta":
		if m["turn"] == "idle" {
			t.live = nil
		}
	}
	return m
}
func (t *trial) take(kind string, timeout time.Duration, filter func(msg) bool) msg {
	busy := func(m msg) bool { return m["type"] == "error" && m["code"] == "busy" && str(m, "nonce") != "" }
	matches := func(m msg) bool {
		return (m["type"] == kind || kind == "result" && busy(m)) && (filter == nil || filter(m))
	}
	for i, m := range t.pending {
		if matches(m) {
			t.pending = slices.Delete(t.pending, i, i+1)
			return m
		}
	}
	ctx, cancel := context.WithTimeout(t.ctx, timeout)
	defer cancel()
	for {
		m := t.read(ctx)
		if matches(m) {
			return m
		}
		if m["type"] == "error" && !busy(m) {
			panic("worker " + str(m, "code") + " waiting for " + kind)
		}
		if m["type"] == "term.closed" && number(m["view"]) == t.view && strings.HasPrefix(kind, "term.") {
			panic("terminal closed: " + str(m, "code"))
		}
		switch m["type"] {
		case "result", "error", "crew", "feed.snapshot", "feed.peek", "term.frame", "term.ready", "term.echo":
			check(len(t.pending) < 256, "too many unconsumed exercise messages")
			t.pending = append(t.pending, m)
		}
	}
}
func (t *trial) card(id string, timeout time.Duration, accept func(msg) bool) msg {
	ctx, cancel := context.WithTimeout(t.ctx, timeout)
	defer cancel()
	for {
		if c := find(t.inbox["sessions"], "id", id); !t.stale && c != nil && accept(c) {
			return c
		}
		m := t.read(ctx)
		if m["type"] == "error" {
			panic("worker " + str(m, "code"))
		}
	}
}
func (t *trial) action(m msg) msg {
	if m["nonce"] == nil {
		m["nonce"] = nonce()
	}
	t.write(m)
	return t.result(m)
}
func (t *trial) result(request msg) msg {
	n := str(request, "nonce")
	deadline := time.Now().Add(28 * time.Second)
	for {
		check(time.Now().Before(deadline), "action did not settle")
		m := t.take("result", time.Until(deadline), func(m msg) bool { return m["nonce"] == n })
		switch {
		case m["type"] == "error":
			// Explicit busy is the only instruction to retry the action.
			time.Sleep(150 * time.Millisecond)
			t.write(request)
		case m["status"] == "pending":
			t.pendingResults++
			// Once accepted, only query the ledger, even if a later
			// outcome request encounters backpressure.
			request = msg{"type": "outcome", "nonces": []string{n}}
			time.Sleep(150 * time.Millisecond)
			t.write(request)
		default:
			return m
		}
	}
}
func delivered(m msg) msg {
	check(m["status"] == "delivered" && str(m, "code") == "", fmt.Sprintf("%v/%v", m["status"], m["code"]))
	return m
}
func (t *trial) send(id, text string) msg {
	check(t.own[id] != "", "send requires a tab created by this exercise")
	card := t.card(id, 6*time.Second, func(c msg) bool { return c["key"] != nil })
	return msg{"type": "send", "id": id, "agent": card["agent"], "key": card["key"], "mode": "submit", "text": text, "nonce": nonce(), "madeAt": time.Now().UnixMilli()}
}
func (t *trial) ping() time.Duration {
	stamp := time.Now()
	t.write(msg{"type": "ping", "t": stamp.UnixMilli()})
	t.take("pong", 8*time.Second, func(m msg) bool { return int64(m["t"].(float64)) == stamp.UnixMilli() })
	return time.Since(stamp)
}
func (t *trial) measure() {
	vals := []float64{}
	for range 5 {
		vals = append(vals, float64(t.ping())/1e6)
	}
	slices.Sort(vals)
	fmt.Printf("  worker pong median %.1f ms (target %d)\n", vals[2], t.rtt)
	check(math.Abs(vals[2]-float64(t.rtt)) <= float64(t.rtt)*.15, "RTT exceeds 15% tolerance")
}
func (t *trial) preview() {
	n := nonce()
	t.write(msg{"type": "preview.open", "nonce": n, "origin": t.site})
	m := t.take("preview.ready", 6*time.Second, func(m msg) bool { return m["nonce"] == n })
	req, err := http.NewRequest("GET", "http://127.0.0.1:"+strconv.Itoa(number(m["previewPort"]))+"/", nil)
	must(err)
	req.AddCookie(&http.Cookie{Name: "HerdrPreviewGate", Value: str(m, "ticket")})
	client := &http.Client{Transport: &http.Transport{}, Timeout: 3 * time.Second}
	resp, err := client.Do(req)
	must(err)
	defer resp.Body.Close()
	page, err := io.ReadAll(io.LimitReader(resp.Body, 1024))
	must(err)
	check(resp.StatusCode == 200 && strings.Contains(string(page), "Herdr preview fixture"), "page unavailable")
	t.write(msg{"type": "preview.close", "nonce": n})
}

type terminalView struct {
	t    *trial
	id   string
	view int
}

func (v terminalView) write(kind string, fields msg) {
	fields["type"], fields["view"], fields["id"] = "term."+kind, v.view, v.id
	v.t.write(fields)
}

func (v terminalView) matches(m msg) bool {
	return m["id"] == v.id && number(m["view"]) == v.view
}

func (v terminalView) echo(n int, dropped bool) {
	m := v.t.take("term.echo", 6*time.Second, func(m msg) bool {
		return v.matches(m) && number(m["n"]) == n
	})
	_, ok := m["echo"].(bool)
	check(ok && (m["dropped"] == true) == dropped && (!dropped || m["echo"] == false), "unexpected terminal echo/drop status")
}

func (v terminalView) close() {
	v.write("close", msg{})
	v.t.take("term.closed", 5*time.Second, v.matches)
}

func (t *trial) openTerminal(id string, cols, rows int) terminalView {
	t.view++
	v := terminalView{t, id, t.view}
	v.write("open", msg{"cols": cols, "rows": rows})
	t.take("term.ready", 8*time.Second, v.matches)
	frame := t.take("term.frame", 8*time.Second, v.matches)
	check(frame["full"] == true && number(frame["cols"]) == cols && number(frame["rows"]) == rows, "bad first frame")
	return v
}

func (t *trial) terminal() {
	v := t.openTerminal(t.shell, 58, 26)
	defer v.close()
	token := "hello" + nonce()[:5]
	v.write("text", msg{"n": 1, "text": token})
	var lines string
	t.take("term.frame", 6*time.Second, func(m msg) bool {
		if !v.matches(m) {
			return false
		}
		b, err := base64.StdEncoding.DecodeString(str(m, "bytes"))
		must(err)
		lines += string(b)
		return strings.Contains(lines, token) || strings.Contains(visible(t.shell), token)
	})
	v.echo(1, false)
	v.write("key", msg{"n": 2, "key": "ctrl-u"})
	v.echo(2, false)
}

func (t *trial) rapid() {
	var requests []msg
	token := nonce()[:8]
	for i := range 3 {
		m := t.send(t.shell, fmt.Sprintf("printf '%%s%%s\\n' 'SIM%d-' '%s'", i, token))
		requests = append(requests, m)
		t.write(m)
	}
	for _, request := range requests {
		delivered(t.result(request))
	}
	t.wait(3*time.Second, "quick sends not all visible", func() bool {
		view := visible(t.shell)
		for i := range 3 {
			if strings.Count(view, fmt.Sprintf("SIM%d-%s", i, token)) != 1 {
				return false
			}
		}
		return true
	})
}
func (t *trial) resend() {
	token := nonce()[:8]
	m := t.send(t.shell, "printf '%s%s\\n' 'ONCE-' '"+token+"'")
	t.write(m)
	// Wait for the effect through the isolated socket, not the phone result.
	until := time.Now().Add(5 * time.Second)
	for !strings.Contains(visible(t.shell), "ONCE-"+token) {
		check(time.Now().Before(until), "initial send did not appear")
		time.Sleep(4 * time.Millisecond)
	}
	old := t.epoch
	t.control("drop")
	t.waitClosed()
	t.dial(false)
	check(t.epoch == old, "lost worker on drop")
	delivered(t.action(m))
	check(strings.Count(visible(t.shell), "ONCE-"+token) == 1, "duplicate action")
}

func (t *trial) changedRecipient() {
	token := nonce()[:8]
	m := t.send(t.shell, "printf '%s%s\\n' 'WRONG-' '"+token+"'")
	check(t.oldShellKey != "" && t.oldShellKey != m["key"] && m["agent"] == "shell", "expected two distinct shell keys")
	// Simulate a cached recipient by substituting the former shell's
	// real key. Keep agent, target and all other fields valid.
	m["key"] = t.oldShellKey
	m["madeAt"] = time.Now().Add(-61 * time.Second).UnixMilli()
	r := t.action(m)
	check(r["status"] == "rejected" && r["code"] == "changed", "old recipient accepted")
	t.ping()
	check(!strings.Contains(visible(t.shell), token), "old recipient received input")
}

func (t *trial) reconnects() {
	token := nonce()[:8]
	m := t.send(t.shell, "printf '%s%s\\n' 'BURST-' '"+token+"'")
	old := t.epoch
	t.control("pause")
	t.write(m)
	t.control("drop")
	t.waitClosed()
	t.control("resume")
	check(!strings.Contains(visible(t.shell), token), "paused message reached shell")
	for i := 1; i <= 30; i++ {
		t.dial(false)
		check(t.epoch == old && !t.stale, fmt.Sprintf("reconnect %d lost worker or current inbox", i))
		t.write(m)
		// On the first replay ensure an effect, then lose the unread
		// acknowledgement. Keep the same outbox record for all 30 dials.
		if i == 1 {
			t.wait(4*time.Second, "first replay was not executed", func() bool {
				return strings.Contains(visible(t.shell), "BURST-"+token)
			})
		}
	}
	delivered(t.result(m))
	t.ping()
	check(strings.Count(visible(t.shell), "BURST-"+token) == 1, "reconnects did not deliver exactly once")
}

func (t *trial) outage() {
	t.proxy.setOffline(true)
	defer t.proxy.setOffline(false)
	timer := time.AfterFunc(3*time.Second, func() { t.proxy.setOffline(false) })
	defer timer.Stop()
	ctx, cancel := context.WithTimeout(t.ctx, 11*time.Second)
	defer cancel()
	stale, current, resumed := false, false, false
	for !current || !resumed {
		m := t.read(ctx)
		switch m["type"] {
		case "inbox":
			if t.stale {
				check(!stale, "multiple stale notifications")
				check(find(m["sessions"], "id", t.agent) != nil && find(t.inbox["sessions"], "id", t.agent) != nil, "lost session while stale")
				stale = true
			} else if stale {
				check(find(m["sessions"], "id", t.agent) != nil, "lost session on recovery")
				current = true
			}
		case "feed.none", "error":
			panic("open feed lost during outage")
		case "feed.snapshot", "feed.delta":
			if stale && m["id"] == t.agent && str(m, "gen") != "" && str(m, "cursor") != "" {
				resumed = true
			}
		}
	}
}

func (t *trial) waitClosed() {
	deadline := time.After(3 * time.Second)
	for closed := false; !closed; {
		select {
		case m := <-t.events:
			closed = m == nil
		case <-deadline:
			panic("phone socket did not close")
		}
	}
}
func (t *trial) idle() {
	t.wait(20*time.Second, "agent did not finish", func() bool {
		p := pane(t.agent)
		return p["agent_status"] == "done" || p["agent_status"] == "idle"
	})
}

func (t *trial) launch() {
	t.run("launch", func() {
		r := t.action(msg{"type": "launch", "kind": "shell", "ref": t.agent})
		if id := str(r, "id"); id != "" {
			t.track(id)
			t.shell = id
		}
		delivered(r)
		t.card(t.shell, 6*time.Second, func(m msg) bool { return m["agent"] == "shell" })
	})
}
func (t *trial) launchFirst() {
	t.run("launch with text", func() {
		n := nonce()
		const text = "Reply only OK. Do not use tools."
		r := t.action(msg{"type": "launch", "ref": t.agent, "kind": "claude", "nonce": n, "text": text})
		id := str(r, "id")
		if id != "" {
			t.track(id)
		}
		delivered(r)
		check(id != "", "no launched terminal")
		// Creation can precede registration of the agent's session. Do not
		// ask for a feed while the inbox still identifies a shell.
		opened, final, echoed := false, false, false
		var last string
		ctx, cancel := context.WithTimeout(t.ctx, 25*time.Second)
		defer cancel()
		for !final || !echoed {
			c := find(t.inbox["sessions"], "id", id)
			if !opened && c["agent"] == "claude" && c["feed"] == "ready" {
				t.write(msg{"type": "feed.open", "id": id, "limit": 12})
				opened = true
			}
			if t.only == "launch" {
				state := str(c, "agent") + "/" + str(c, "state") + "/" + str(c, "feed")
				if state != last {
					fmt.Println("  launch card", state)
					last = state
				}
			}
			m := t.read(ctx)
			if m["type"] == "result" && m["nonce"] == n {
				if m["status"] == "pending" {
					t.write(msg{"type": "outcome", "nonces": []string{n}})
					continue
				}
				delivered(m)
				check(m["id"] == id, "launch result changed terminal")
				final = true
			}
			if m["type"] == "error" {
				panic("launch " + str(m, "code"))
			}
			if m["id"] == id {
				check(m["type"] != "feed.none", "launched feed unavailable: "+str(m, "reason"))
				for _, x := range list(m["items"]) {
					item := obj(x)
					if item["kind"] == "user" && item["text"] == text {
						check(item["nonce"] == n, "first user item missing launch nonce")
						echoed = true
					}
				}
			}
		}
	})
}
func (t *trial) question() msg {
	t.card(t.agent, 30*time.Second, func(c msg) bool { return c["prompt"] != nil })
	t.ping() // Drain any presentation changes already in flight.
	p := obj(find(t.inbox["sessions"], "id", t.agent)["prompt"])
	check(!t.stale && p["kind"] == "choice" && str(p, "fp") != "" && str(p, "id") != "", "missing current choice")
	for _, x := range list(p["options"]) {
		o := obj(x)
		if strings.Contains(strings.ToUpper(str(o, "label")), "JSON") {
			return msg{"type": "answer", "nonce": nonce(), "id": t.agent, "prompt": p["id"], "fp": p["fp"], "option": o["id"]}
		}
	}
	panic("no JSON option")
}

func (t *trial) answerRace() bool {
	peer := &trial{ctx: t.ctx, binary: t.binary, bridge: t.bridge, herdr: t.herdr, state: t.state,
		proxy: t.proxy, peer: true, agent: t.agent, rtt: t.rtt, jitter: t.jitter, bandwidth: t.bandwidth}
	defer func() {
		peer.finish()
		t.failed = t.failed || peer.failed
	}()
	var view terminalView
	if !t.run("second device + view", func() {
		peer.start()
		peer.dial(false)
		check(peer.epoch != t.epoch, "expected independent workers")
		// Set dimensions before the CLI draws the question.
		view = t.openTerminal(t.agent, 120, 36)
	}) {
		return false
	}
	defer t.run("close answer view", view.close)
	var a, b msg
	if !t.run("ask", func() {
		t.idle()
		delivered(t.action(t.send(t.agent, "Use AskUserQuestion once now. Ask which output format to use, one single-choice question with exactly two choices JSON or CSV, both with short descriptions. Use no other tools. After the answer reply only OK.")))
		a, b = t.question(), peer.question()
		check(a["fp"] == b["fp"], "devices saw different questions")
	}) {
		return false
	}
	// Two different connections to a single host would evict each other.
	// Release both writers together. Each uses its own prompt ID and nonce.
	if !t.run("two answers", func() {
		gate := make(chan struct{})
		done := make(chan any, 1)
		go func() {
			defer func() { done <- recover() }()
			<-gate
			peer.write(b)
		}()
		close(gate)
		t.write(a)
		view.write("key", msg{"n": 1, "key": "left"})
		view.write("key", msg{"n": 2, "key": "right"})
		if err := <-done; err != nil {
			panic(err)
		}
		first, second := t.result(a), peer.result(b)
		if second["status"] == "delivered" {
			first, second = second, first
		}
		delivered(first)
		check(second["status"] == "rejected" && second["code"] == "prompt_changed",
			fmt.Sprintf("competing answer %v/%v", second["status"], second["code"]))
	}) {
		return false
	}
	t.run("dropped keys", func() {
		view.echo(1, true)
		view.echo(2, true)
	})
	t.run("stale answer", func() {
		stale := maps.Clone(a)
		stale["nonce"] = nonce()
		r := t.action(stale)
		check(r["status"] == "rejected" && r["code"] == "prompt_changed", "stale answer was not rejected")
	})
	return true
}

func (t *trial) shellCases() {
	if t.shell == "" {
		return
	}
	time.Sleep(time.Second)
	t.run("changed recipient", t.changedRecipient)
	t.run("three quick sends", t.rapid)
	t.run("send/drop/resend", t.resend)
	t.run("30 reconnects", t.reconnects)
	t.run("terminal open/type", t.terminal)
}

func (t *trial) exercise() {
	if !t.run("start", t.start) {
		return
	}
	if t.only == "network" {
		if t.run("connect", func() { t.dial(false) }) {
			t.run("RTT (5 pings)", t.measure)
			t.run("preview", t.preview)
			t.network()
		}
		return
	}
	if t.only != "" {
		if !t.run("fixture shell", func() {
			ws := str(snapshot(), "focused_workspace_id")
			created := rpc("tab.create", msg{"workspace_id": ws, "cwd": lab + "/proj", "focus": false, "label": "Simhost " + nonce()[:6]})
			t.agent = str(obj(created["root_pane"]), "terminal_id")
			t.track(t.agent)
			t.dial(false)
			t.oldShellKey = str(t.card(t.agent, 5*time.Second, func(c msg) bool { return c["agent"] == "shell" }), "key")
		}) {
			return
		}
		t.launch()
		if t.only == "launch" {
			t.launchFirst()
			return
		}
		t.shellCases()
		return
	}
	if !t.run("new Haiku tab", t.createAgent) {
		return
	}
	if !t.run("inbox", func() {
		t.dial(false)
		t.card(t.agent, 8*time.Second, func(m msg) bool { return m["agent"] == "claude" })
	}) {
		return
	}
	t.run("RTT (5 pings)", t.measure)
	t.run("change RTT", func() {
		t.control("rtt 130")
		defer t.control("rtt " + strconv.Itoa(t.rtt))
		elapsed := t.ping()
		check(elapsed > 110*time.Millisecond && elapsed < 150*time.Millisecond, "runtime RTT did not change")
	})
	t.run("send + pending", func() {
		m := t.send(t.agent, "Reply only OK. Do not use tools.")
		before := t.pendingResults
		t.write(m)
		// Query during the bridge's 300 ms paste-to-Enter window.
		time.Sleep(60 * time.Millisecond)
		t.write(msg{"type": "outcome", "nonces": []string{str(m, "nonce")}})
		delivered(t.result(m))
		check(t.pendingResults > before, "no pending outcome during send")
	})
	time.Sleep(1200 * time.Millisecond)
	t.run("peek", func() {
		n := nonce()
		t.write(msg{"type": "feed.peek", "ids": []string{t.agent}, "nonce": n, "limit": 8})
		m := t.take("feed.peek", 6*time.Second, func(m msg) bool { return m["nonce"] == n && m["id"] == t.agent })
		check(len(list(m["items"])) > 0 && str(m, "cursor") != "", "no recorded items")
	})
	isAgent := func(m msg) bool { return m["id"] == t.agent }
	t.run("open", func() {
		t.write(msg{"type": "feed.open", "id": t.agent, "limit": 20})
		m := t.take("feed.snapshot", 6*time.Second, isAgent)
		check(len(list(m["items"])) > 0 && str(m, "gen") != "", "empty feed")
	})
	var worker string
	t.run("crew", func() {
		t.take("crew", 6*time.Second, func(m msg) bool {
			if !isAgent(m) {
				return false
			}
			w := find(m["workers"], "name", "Simhost")
			worker = str(w, "id")
			return worker != "" && w["state"] == "done"
		})
	})
	t.run("crew detail", func() {
		check(worker != "", "no worker")
		n := nonce()
		t.write(msg{"type": "crew.detail", "id": t.agent, "worker": worker, "nonce": n})
		m := t.take("crew.detail", 6*time.Second, func(m msg) bool { return m["nonce"] == n })
		check(str(obj(m["report"]), "summary") == "fixture complete" && len(list(m["log"])) > 0, "missing report or log")
	})
	t.run("Herdr outage 3s", t.outage)
	t.launch()
	t.shellCases()
	t.run("preview", t.preview)
	answered := t.answerRace()
	started := t.run("start long turn", func() {
		check(answered, "initial answer was not delivered")
		time.Sleep(600 * time.Millisecond)
		t.idle()
		delivered(t.action(t.send(t.agent, "Count from 1 to 240, each number on its own line. Do not use tools.")))
		t.wait(10*time.Second, "not working", func() bool { return pane(t.agent)["agent_status"] == "working" })
	})
	t.run("stop", func() {
		check(started, "long turn was not started")
		delivered(t.action(msg{"type": "stop", "id": t.agent}))
	})
	t.launchFirst()
	t.network()
}

func (t *trial) network() {
	t.run("restart worker", func() {
		old := t.epoch
		t.control("restart-worker")
		t.waitClosed()
		t.dial(false)
		check(old != t.epoch, "unchanged epoch")
		t.ping()
	})
	t.run("403", func() {
		t.control("refuse")
		defer t.control("resume")
		t.waitClosed()
		t.dial(true)
	})
	if !t.run("reconnect", func() { t.dial(false) }) {
		return
	}
	t.run("pause 40s", func() {
		t.control("pause")
		stamp := time.Now()
		t.write(msg{"type": "ping", "t": stamp.UnixMilli()})
		timer := time.NewTimer(40 * time.Second)
		defer timer.Stop()
		for {
			select {
			case <-t.ctx.Done():
				panic("interrupted")
			case event := <-t.events:
				check(event != nil, "socket closed while paused")
				check(event["type"] != "pong", "pong during pause")
			case <-timer.C:
				t.control("resume")
				t.take("pong", 6*time.Second, func(m msg) bool { return int64(m["t"].(float64)) == stamp.UnixMilli() })
				t.ping()
				return
			}
		}
	})
}

func main() {
	t := &trial{own: make(map[string]string)}
	flag.StringVar(&t.only, "only", "", "launch, shell or network subset")
	flag.StringVar(&t.binary, "binary", "", "test host executable")
	flag.StringVar(&t.bridge, "bridge", "", "bridge directory")
	flag.StringVar(&t.herdr, "herdr", "", "isolated Herdr socket")
	flag.StringVar(&t.state, "state", "", "test state directory")
	flag.IntVar(&t.rtt, "rtt", 40, "round trip ms")
	flag.IntVar(&t.jitter, "jitter", 0, "jitter ms")
	flag.IntVar(&t.bandwidth, "bandwidth", 0, "kbit/s")
	flag.Parse()
	if t.only != "" && t.only != "shell" && t.only != "launch" && t.only != "network" {
		fmt.Println("expected --only shell, --only network or --only launch")
		os.Exit(2)
	}
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	t.ctx = ctx
	t.exercise()
	cancel()
	t.finish()
	if t.failed {
		os.Exit(1)
	}
}
