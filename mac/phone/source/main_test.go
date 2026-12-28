package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/ssh/tailssh"
	"tailscale.com/tailcfg"
	"testing"
	"time"
)

func TestOnlyExplicitPhone(t *testing.T) {
	phone := &tailcfg.Node{StableID: "i1", User: 42, Hostinfo: (&tailcfg.Hostinfo{OS: "iOS"}).View()}
	identity := tailcfg.UserProfile{ID: 42}
	h := hub{root: t.TempDir(), online: true, user: 42, peers: map[string]device{"i1": {ID: "i1"}}}
	if h.allowed(phone.View(), identity) {
		t.Fatal("unpaired")
	}
	h.change(control{Action: "allow", ID: "not-visible"})
	if h.Enabled {
		t.Fatal("unknown node")
	}
	h.change(control{Action: "allow", ID: "i1"})
	if !h.allowed(phone.View(), identity) {
		t.Fatal("owner device denied")
	}
	other := phone.Clone()
	other.StableID = "i2"
	if h.allowed(other.View(), identity) || h.allowed(phone.View(), tailcfg.UserProfile{ID: 7}) {
		t.Fatal("wrong device or account")
	}
	other = phone.Clone()
	other.Sharer = 4
	if h.allowed(other.View(), identity) {
		t.Fatal("shared device")
	}
	other = phone.Clone()
	other.Tags = []string{"tag:test"}
	if h.allowed(other.View(), identity) {
		t.Fatal("tagged node")
	}
	other = phone.Clone()
	other.KeyExpiry = time.Now().Add(-time.Hour)
	if h.allowed(other.View(), identity) {
		t.Fatal("expired node")
	}
	called := false
	h.shutdown = func() { called = true }
	h.change(control{Action: "pause"})
	if !called || h.allowed(phone.View(), identity) {
		t.Fatal("pause")
	}
	h.change(control{Action: "allow", ID: "i1"})
	h.change(control{Action: "revoke"})
	if h.Device != "" || h.allowed(phone.View(), identity) {
		t.Fatal("revoke")
	}
	if st, err := os.Stat(filepath.Join(h.root, "access.json")); err != nil || st.Mode().Perm() != 0600 {
		t.Fatal("permissions")
	}
}
func TestFilter(t *testing.T) {
	p := &ipnstate.PeerStatus{ID: "i1", OS: "iOS", UserID: 42}
	if !eligible(p, 42) || eligible(p, 7) {
		t.Fatal("user match")
	}
	p.OS = "macOS"
	if eligible(p, 42) {
		t.Fatal("not iphone")
	}
	p.OS = "iOS"
	p.AltSharerUserID = 1
	if eligible(p, 42) {
		t.Fatal("shared iOS")
	}
}
func TestHerdrOnly(t *testing.T) {
	if !interactive("herdr", "", "", true) {
		t.Fatal("missing PTY")
	}
	if interactive("herdr", "sh", "", true) || interactive("herdr", "", "sftp", true) || interactive("other", "", "", true) || interactive("herdr", "", "", false) {
		t.Fatal("wrong action accepted")
	}
	cmd := clientCmd(context.Background(), os.TempDir())
	if cmd.Path != "/opt/homebrew/bin/python3" || len(cmd.Args) != 4 || cmd.Args[1] != "-I" || cmd.Args[2] != "-B" || cmd.Args[3] != phonePath() || filepath.Base(cmd.Args[3]) != "handheld.py" {
		t.Fatal("launch")
	}
	for _, size := range []tailssh.Window{{Width: 40, Height: 48}, {Width: 98, Height: 19}, {Width: 300, Height: 61}} {
		got := win(size)
		if int(got.Cols) != size.Width || int(got.Rows) != size.Height {
			t.Fatal("resize")
		}
	}
}

func TestDiagnosticOnlyReportsFixedVerdicts(t *testing.T) {
	h := hub{session: 4, permission: permission{Enabled: true}, shutdown: func() {}}
	h.readInputTest(strings.NewReader("ignored"), 4)
	if h.inputCheck != "" {
		t.Fatal("unexpected text accepted")
	}
	h.readInputTest(strings.NewReader("\x01"), 3)
	if h.inputCheck != "" {
		t.Fatal("stale session")
	}
	h.readInputTest(strings.NewReader("\x01\x03"), 4)
	if h.inputCheck != "both" {
		t.Fatal("missing verdict")
	}
	h.shutdown = nil
	h.readInputTest(strings.NewReader("\x02"), 4)
	if h.inputCheck != "both" {
		t.Fatal("detached session")
	}
}
