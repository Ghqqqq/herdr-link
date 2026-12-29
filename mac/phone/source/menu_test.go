package main

import (
	"bufio"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"
)

func TestQueuedMenuCommands(t *testing.T) {
	for _, action := range []string{"allow", "pause"} {
		for _, change := range []string{"revoke", "replace", "same"} {
			t.Run(action+"/"+change, func(t *testing.T) {
				h := hub{root: t.TempDir(), user: 42, online: true,
					peers: map[string]device{"one": {ID: "one"}, "two": {ID: "two"}}}
				h.change(control{Action: "allow", ID: "one"})
				if action == "allow" {
					h.change(control{Action: "pause"})
				}
				input := `{"action":"` + action + `","id":"one","expected":"one"}` + "\n"
				queue := make(chan control, 1)
				readParent(context.Background(), strings.NewReader(input), queue)
				if len(queue) != 1 {
					t.Fatal("menu command missing")
				}
				switch change {
				case "revoke":
					h.change(control{Action: "revoke"})
				case "replace":
					h.change(control{Action: "allow", ID: "two"})
				}
				want := h.permission
				if change == "same" {
					want.Enabled = action == "allow"
				}
				h.change(<-queue)
				var saved permission
				raw, err := os.ReadFile(filepath.Join(h.root, "access.json"))
				if err != nil || json.Unmarshal(raw, &saved) != nil || saved != want || h.permission != want {
					t.Fatal("queued menu command changed the wrong grant")
				}
			})
		}
	}
}

func TestQueuedHomeCommands(t *testing.T) {
	s, commands := testControl(t, time.Minute)
	conn := dialControl(t, s)
	for _, action := range []string{`{"action":"allow","id":"one","expected":"one"}`, `{"action":"pause","id":"","expected":"one"}`, `{"action":"revoke","id":"","expected":"one"}`} {
		for _, change := range []control{{Action: "revoke"}, {Action: "allow", ID: "two"}} {
			h := hub{root: t.TempDir(), user: 42, online: true, peers: map[string]device{"one": {ID: "one"}, "two": {ID: "two"}}}
			h.change(control{Action: "allow", ID: "one"})
			if _, err := conn.Write([]byte(action + "\n")); err != nil {
				t.Fatal(err)
			}
			h.change(change)
			want := h.permission
			select {
			case c := <-commands:
				h.dispatch(c, "Running", controlActions{})
			case <-time.After(time.Second):
				t.Fatal("missing home command")
			}
			if h.permission != want {
				t.Fatal("queued command changed the new grant")
			}
		}
	}
}

func TestQueuedGrantDuringStatusOutage(t *testing.T) {
	for _, action := range []string{"pause", "revoke", "allow"} {
		t.Run(action, func(t *testing.T) {
			s, commands := testControl(t, time.Minute)
			conn := dialControl(t, s)
			h := hub{root: t.TempDir()}
			h.state(v2Snapshot(), h.root)
			h.change(control{Action: "allow", ID: "iphone"})
			if !h.state(v2Snapshot(), h.root).Enabled {
				t.Fatal("expected a live grant")
			}
			c := control{Action: action, Expected: h.Device}
			if action == "allow" {
				h.change(control{Action: "pause"})
				c.ID = h.Device
			}
			if err := json.NewEncoder(conn).Encode(c); err != nil {
				t.Fatal(err)
			}
			select {
			case queued := <-commands:
				offline := h.state(nil, h.root)
				h.dispatch(queued, offline.State, controlActions{})
			case <-time.After(time.Second):
				t.Fatal("missing queued command")
			}
			want := permission{Owner: 42, Device: "iphone"}
			if action == "revoke" {
				want = permission{}
			}
			healthy := h.state(v2Snapshot(), h.root)
			var saved permission
			raw, err := os.ReadFile(filepath.Join(h.root, "access.json"))
			if err != nil || json.Unmarshal(raw, &saved) != nil || saved != want || h.permission != want || healthy.Enabled {
				t.Fatal("status recovery restored access or lost the saved grant change")
			}
		})
	}
}

func TestUnsavedMenuPause(t *testing.T) {
	h := hub{root: t.TempDir(), user: 42, online: true, peers: map[string]device{"one": {ID: "one"}}}
	h.change(control{Action: "allow", ID: "one"})
	h.root = filepath.Join(h.root, "access.json")
	h.change(control{Action: "pause", Expected: "one"})
	if h.Enabled || !strings.Contains(h.info, "重启") {
		t.Fatal("lost pause warning")
	}
}

func TestControlProgressRequiresHostUpdate(t *testing.T) {
	s, _ := testControl(t, time.Minute)
	reader := bufio.NewReader(dialControl(t, s))
	first := controlRead(t, reader)
	s.started = s.started.Add(-16 * time.Second)
	s.publish(first.update)
	if controlRead(t, reader).Progress <= first.Progress {
		t.Fatal("unchanged, healthy host lost its progress")
	}
}

func TestControlGenerationAcrossReconnects(t *testing.T) {
	generation := func(s *controlServer) string {
		line, err := bufio.NewReader(dialControl(t, s)).ReadBytes('\n')
		var v struct{ Generation string }
		if err != nil || json.Unmarshal(line, &v) != nil || v.Generation == "" {
			t.Fatal("missing host generation")
		}
		return v.Generation
	}
	a, _ := testControl(t, time.Minute)
	b, _ := testControl(t, time.Minute)
	first := generation(a)
	if generation(a) != first || generation(b) == first {
		t.Fatal("host generation must follow the host, not the socket")
	}
}

func TestHostWatchdogRequiresPublish(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s := controlServer{started: time.Now()}
		var cancelled, exited atomic.Bool
		s.watchHost(func() { cancelled.Store(true) }, func(int) { exited.Store(true) })
		for range 4 {
			time.Sleep(20 * time.Second)
			s.publish(update{State: "Running"})
		}
		time.Sleep(44 * time.Second)
		synctest.Wait()
		if cancelled.Load() || exited.Load() {
			t.Fatal("interrupted a healthy host")
		}
		time.Sleep(2 * time.Second)
		synctest.Wait()
		if !cancelled.Load() || exited.Load() {
			t.Fatal("stalled host did not begin shutdown")
		}
		time.Sleep(5 * time.Second)
		synctest.Wait()
		if !exited.Load() {
			t.Fatal("stalled host did not return control to menu")
		}
	})
}

func TestLocalCloseWithoutSocketCommand(t *testing.T) {
	dir := controlDir(t)
	if closeRequested(dir) {
		t.Fatal("no close requested")
	}
	if err := os.WriteFile(filepath.Join(dir, "closed"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if !closeRequested(dir) {
		t.Fatal("host missed the home marker")
	}
	if next, err := listenControl(dir, nil, controlUID, time.Minute); err == nil {
		next.close()
		t.Fatal("host restarted without an explicit open")
	}
}

func TestCloseWhileHostStalled(t *testing.T) {
	dir := controlDir(t)
	commands := make(chan control, 1)
	s, err := listenControl(dir, commands, controlUID, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	conn := dialControl(t, s)
	if _, err := conn.Write([]byte("{\"action\":\"close\"}\n")); err != nil {
		s.close()
		t.Fatal(err)
	}
	select {
	case <-commands:
	case <-time.After(time.Second):
		s.close()
		t.Fatal("missing close")
	}
	// No dispatch. The stalled child exits and a queued startup gets the lock next.
	s.close()
	if _, err := os.Stat(filepath.Join(dir, "closed")); err != nil {
		t.Fatal("lost close during host outage")
	}
	if next, err := listenControl(dir, commands, controlUID, time.Minute); err == nil {
		next.close()
		t.Fatal("a delayed host startup ran after close")
	}
}

func TestMenuQuitIsDistinctFromCrash(t *testing.T) {
	for _, quitting := range []bool{false, true} {
		dir := controlDir(t)
		commands := make(chan control, 1)
		s, err := listenControl(dir, commands, controlUID, time.Minute)
		if err != nil {
			t.Fatal(err)
		}
		reader := bufio.NewReader(dialControl(t, s))
		controlRead(t, reader)
		input := ""
		if quitting {
			input = "{\"action\":\"quit\"}\n"
		}
		s.quitting.Store(readParent(context.Background(), strings.NewReader(input), commands))
		s.close()
		line, _ := reader.ReadString('\n')
		if (line == "{\"type\":\"quit\"}\n") != quitting {
			t.Fatal("home cannot tell a menu quit from a crash")
		}
	}
}
