package main

import (
	"bytes"
	"context"
	"net"
	"net/netip"
	"os"
	"testing"
	"time"
	"unsafe"
)

func TestVault(t *testing.T) {
	dir := t.TempDir()
	key := bytes.Repeat([]byte{5}, 32)
	v, err := openVault(dir, key)
	if err != nil {
		t.Fatal(err)
	}
	value := []byte("synthetic state")
	if err := v.WriteState("profile", value); err != nil {
		t.Fatal(err)
	}
	value[0] = 0
	raw, err := os.ReadFile(v.file)
	if err != nil || bytes.Contains(raw, []byte("profile")) || bytes.Contains(raw, []byte("synthetic")) {
		t.Fatal("plaintext or unreadable")
	}
	if _, err := openVault(dir, make([]byte, 32)); err == nil {
		t.Fatal("wrong key")
	}
	v, err = openVault(dir, key)
	if err != nil {
		t.Fatal(err)
	}
	got, err := v.ReadState("profile")
	if err != nil || string(got) != "synthetic state" {
		t.Fatal("restore")
	}
	raw[0] ^= 1
	if os.WriteFile(v.file, raw, 0600) != nil {
		t.Fatal("write")
	}
	if _, err := openVault(dir, key); err == nil {
		t.Fatal("corrupt state")
	}
	if HLNodeStart(nil, nil, 0) != 0 {
		t.Fatal("invalid key accepted")
	}
}

type halfPipe struct{ net.Conn }

func (p halfPipe) CloseWrite() error { return nil }

func TestCReservationAndCancellation(t *testing.T) {
	owner := handle(register(&node{}))
	defer func() { registry.Lock(); registry.owner = nil; registry.Unlock() }()
	id := HLReserve(owner, 0)
	if id == 0 || HLReserve(owner, id) != 0 || HLReserve(owner+1, 0) != 0 {
		t.Fatal("reservation")
	}
	c := get(uint64(id))
	if c.open(netip.MustParseAddr("10.0.0.1"), 80) >= 0 || c.open(netip.MustParseAddr("100.64.0.2"), 443) >= 0 {
		t.Fatal("destination")
	}
	if HLOpen(id, nil, 80) >= 0 || HLRead(id, nil, 1) >= 0 || HLWrite(id, nil, 1, 0) >= 0 {
		t.Fatal("nil")
	}
	a, b := net.Pipe()
	defer b.Close()
	c.stream = halfPipe{a}
	done := make(chan bool, 1)
	go func() {
		var buf [64]byte
		done <- HLRead(id, unsafe.Pointer(&buf[0]), 64) < 0
	}()
	HLClose(id)
	HLClose(id)
	select {
	case ok := <-done:
		if !ok {
			t.Fatal("read succeeded")
		}
	case <-time.After(time.Second):
		t.Fatal("blocked read")
	}
	if c.ctx.Err() != context.Canceled || HLWrite(id, nil, 0, 1) >= 0 {
		t.Fatal("stale channel")
	}
	next := HLReserve(owner, 0)
	if next <= id {
		t.Fatal("reused")
	}
	HLClose(next)
}

func TestMainReservations(t *testing.T) {
	owner := handle(register(&node{}))
	defer func() { registry.Lock(); registry.owner = nil; registry.Unlock() }()
	var mains [8]handle
	last := owner
	for i := range mains {
		id := HLReserve(owner, 0)
		if id <= last {
			t.Fatalf("main %d missing or reused", i)
		}
		defer HLClose(id)
		mains[i], last = id, id
	}
	if HLReserve(owner, 0) != 0 {
		t.Fatal("ninth main")
	}
	HLClose(mains[0])
	next := HLReserve(owner, 0)
	defer HLClose(next)
	if next <= last || get(uint64(mains[0])) != nil || get(uint64(mains[1])) == nil {
		t.Fatal("reconnect disturbed another main or reused a handle")
	}
}
