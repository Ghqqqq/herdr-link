package main

/*
#include <stdint.h>
*/
import "C"
import (
	"context"
	"encoding/json"
	"net/netip"
	"time"
	"unsafe"
)

func main() {}

type handle = C.uint64_t
type char = C.char
type portNumber = C.uint16_t

//export HLNodeStart
func HLNodeStart(dir *C.char, key unsafe.Pointer, length C.int) C.uint64_t {
	if dir == nil || key == nil || length != 32 {
		return 0
	}
	return handle(start(C.GoString(dir), unsafe.Slice((*byte)(key), 32)))
}

//export HLNodeStatus
func HLNodeStatus(id C.uint64_t, data unsafe.Pointer, size C.int) C.int {
	n := current()
	if n == nil || n.id != uint64(id) || data == nil || size < 1 || size > 16384 {
		return -1
	}
	b, err := json.Marshal(n.status())
	if err != nil || len(b) > int(size) {
		return -1
	}
	return C.int(copy(unsafe.Slice((*byte)(data), int(size)), b))
}

//export HLNodeLogin
func HLNodeLogin(id C.uint64_t) C.int {
	n := current()
	if n == nil || n.id != uint64(id) {
		return -1
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	if n.client.StartLoginInteractive(ctx) != nil {
		return -2
	}
	return 0
}

//export HLNodePath
func HLNodePath(id C.uint64_t) {
	n := current()
	if n == nil || n.id != uint64(id) {
		return
	}
	n.server.Sys().NetMon.Get().InjectEvent()
	if ms, ok := n.server.Sys().MagicSock.GetOK(); ok {
		ms.ReSTUN("path changed")
	}
}

//export HLNodeStop
func HLNodeStop(id C.uint64_t, logout C.int) C.int {
	if !stop(uint64(id), logout != 0) {
		return -1
	}
	return 0
}

//export HLReserve
func HLReserve(id, parent C.uint64_t) C.uint64_t { return handle(reserve(uint64(id), uint64(parent))) }

//export HLOpen
func HLOpen(id C.uint64_t, address *C.char, port C.uint16_t) C.int {
	c := get(uint64(id))
	if c == nil || address == nil {
		return -1
	}
	ip, err := netip.ParseAddr(C.GoString(address))
	if err != nil {
		return -1
	}
	return C.int(c.open(ip, uint16(port)))
}

//export HLRead
func HLRead(id C.uint64_t, data unsafe.Pointer, length C.int) C.int {
	c := get(uint64(id))
	if c == nil || data == nil || length < 1 || length > maxText {
		return -1
	}
	return C.int(c.read(unsafe.Slice((*byte)(data), int(length))))
}

//export HLWrite
func HLWrite(id C.uint64_t, data unsafe.Pointer, length, fin C.int) C.int {
	c := get(uint64(id))
	if c == nil || length < 0 || length > maxChunk || (data == nil && length != 0) {
		return -1
	}
	return C.int(c.write(unsafe.Slice((*byte)(data), int(length)), fin != 0))
}

//export HLClose
func HLClose(id C.uint64_t) { release(uint64(id)) }
