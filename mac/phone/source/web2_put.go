package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"hash"
	"io"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

const putLimit = 25 << 20

var (
	putNonce = regexp.MustCompile(`^[A-Za-z0-9_-]{8,64}$`)
	putToken = regexp.MustCompile(`^f_[0-9a-f]{32}$`)
)

// The owner and original primary own files sent from either connection.
// Keep this identity out of the phone protocol.
func fileDevice(p permission) string {
	d := sha256.Sum256([]byte(strconv.FormatUint(uint64(p.Owner), 10) + "\x00" + p.Device))
	return hex.EncodeToString(d[:])
}

type webPut struct {
	lease        *webLease
	nonce, token string
	size         int64
	dir, name    string
	dev          int32
	ino          uint64
	stage        bool
	progress     chan int64
	timer        *time.Timer
	stop         func() bool
}

func (c *live2Conn) putError(nonce, code string) {
	c.sendWeb("file.error", map[string]any{"nonce": nonce, "code": code})
}

func (c *live2Conn) preparePut(l *webLease, m live2Message) bool {
	var nonce string
	var size int64
	if json.Unmarshal(m["nonce"], &nonce) != nil || !putNonce.MatchString(nonce) {
		return false
	}
	if string(m["size"]) == "null" || json.Unmarshal(m["size"], &size) != nil || size < 0 ||
		len(m["name"]) == 0 || m["name"][0] != '"' || len(m["kind"]) == 0 || m["kind"][0] != '"' {
		c.putError(nonce, "failed")
		return true
	}
	if size > putLimit {
		c.putError(nonce, "too_large")
		return true
	}
	p := &webPut{lease: l, nonce: nonce, token: "f_" + webKey(16), size: size}
	// Keep the original raw values. In particular never re-escape names
	// or take a directory, token or device identity from a phone field.
	token, _ := json.Marshal(p.token)
	line := live2Message{"type": m["type"], "nonce": m["nonce"], "size": m["size"],
		"name": m["name"], "kind": m["kind"], "token": token,
		"conn": json.RawMessage(strconv.FormatUint(c.id, 10))}.encode()
	h := c.worker.h
	h.Lock()
	defer h.Unlock()
	if l == nil || l.ctx.Err() != nil || !c.currentLocked() || len(c.puts) >= 32 || len(line) > v2StdinLimit {
		c.putError(nonce, "failed")
		return true
	}
	if c.puts == nil {
		c.puts = make(map[string]*webPut)
	}
	c.puts[p.token] = p
	p.timer = time.AfterFunc(2*time.Minute, p.expire)
	p.stop = context.AfterFunc(l.ctx, p.expire)
	c.worker.enqueueLocked(bridgeInput{line: line, socket: c.ctx})
	return true
}

// The first valid tunnel owns this reservation. A timeout or a lease close
// can cancel an unclaimed reservation, never a subsequent use of the token.
func (p *webPut) takeLocked() {
	delete(p.lease.c.puts, p.token)
	p.timer.Stop()
	p.stop()
}

func (p *webPut) expire() {
	c := p.lease.c
	h := c.worker.h
	h.Lock()
	defer h.Unlock()
	if c.puts[p.token] == p && p.progress == nil {
		p.takeLocked()
		p.finishLocked("failed", nil)
	}
}

func (p *webPut) finishLocked(code string, info *unix.Stat_t) {
	c := p.lease.c
	if !c.currentLocked() {
		return
	}
	m := map[string]any{"type": "file.finish", "conn": c.id, "token": p.token, "code": code}
	if info != nil {
		m["dev"], m["ino"] = info.Dev, info.Ino
		m["modified"], m["changed"] = info.Mtim.Nano(), info.Ctim.Nano()
	}
	line, _ := json.Marshal(m)
	// Order a completed rename before conn.close even when the phone locks
	// immediately. The ledger still needs the ownership proof for cleanup.
	c.worker.enqueueLocked(bridgeInput{line: append(line, '\n'), event: "file.finish"})
}

// file.ready on stdio also names the directory and its identity. Rebuild
// every public file reply from a whitelist, never forward the private line.
func (c *live2Conn) receivePut(kind string, m live2Message) {
	var token, nonce, code string
	if json.Unmarshal(m["token"], &token) != nil || !putToken.MatchString(token) {
		return
	}
	h := c.worker.h
	h.Lock()
	defer h.Unlock()
	if !c.currentLocked() {
		return
	}
	p := c.puts[token]
	if p != nil && p.progress != nil {
		// A staging receipt belongs only to the tunnel waiting on it.
		var upto int64
		if kind != "file.ready" || json.Unmarshal(m["upto"], &upto) != nil {
			upto = -1
		}
		select {
		case p.progress <- upto:
		default:
		}
		return
	}
	switch kind {
	case "file.ready":
		if p == nil || p.dir != "" || p.lease.ctx.Err() != nil {
			return
		}
		if json.Unmarshal(m["dir"], &p.dir) != nil || !filepath.IsAbs(p.dir) || filepath.Clean(p.dir) != p.dir ||
			json.Unmarshal(m["name"], &p.name) != nil || p.name == "" || p.name[0] == '.' ||
			strings.ContainsAny(p.name, "/\\:") || strings.IndexFunc(p.name, unicode.IsControl) >= 0 ||
			utf8.RuneCountInString(p.name) > 80 || json.Unmarshal(m["dev"], &p.dev) != nil ||
			json.Unmarshal(m["ino"], &p.ino) != nil || p.ino == 0 {
			p.takeLocked()
			p.finishLocked("failed", nil)
			return
		}
		p.stage = string(m["stage"]) == "true"
		c.sendWeb(kind, map[string]any{"nonce": p.nonce, "token": token})
	case "file.error":
		if p != nil {
			p.takeLocked()
			nonce = p.nonce
		} else if json.Unmarshal(m["nonce"], &nonce) != nil || !putNonce.MatchString(nonce) {
			return
		}
		if json.Unmarshal(m["code"], &code) != nil || code != "full" && code != "too_large" {
			code = "failed"
		}
		c.putError(nonce, code)
	case "file.done":
		c.sendWeb(kind, map[string]any{"token": token})
	}
}

func (l *webLease) put(phone net.Conn, r *bufio.Reader, token string) {
	c := l.c
	h := c.worker.h
	h.Lock()
	p := c.puts[token]
	if p == nil || p.lease != l || p.dir == "" || p.progress != nil || l.ctx.Err() != nil || !c.currentLocked() {
		h.Unlock()
		webRefuse(phone)
		return
	}
	p.timer.Stop()
	p.stop()
	p.progress = make(chan int64, 1)
	h.Unlock()

	code, info := p.receive(phone, r)
	h.Lock()
	defer h.Unlock()
	delete(c.puts, token)
	p.finishLocked(code, info)
}

func (p *webPut) checkpoint(info *unix.Stat_t, upto int64, proof []byte) bool {
	if !p.stage {
		return true
	}
	c := p.lease.c
	line, _ := json.Marshal(map[string]any{"type": "file.finish", "code": "stage", "conn": c.id,
		"token": p.token, "dev": info.Dev, "ino": info.Ino, "upto": upto, "sha256": hex.EncodeToString(proof),
		"modified": info.Mtim.Nano(), "changed": info.Ctim.Nano()})
	h := c.worker.h
	h.Lock()
	if !c.currentLocked() || p.lease.ctx.Err() != nil {
		h.Unlock()
		return false
	}
	c.worker.enqueueLocked(bridgeInput{line: append(line, '\n'), socket: p.lease.ctx})
	h.Unlock()
	select {
	case n := <-p.progress:
		return n == upto
	case <-p.lease.ctx.Done():
	case <-time.After(10 * time.Second):
	}
	return false
}

func putFailure(err error) string {
	if errors.Is(err, unix.ENOSPC) || errors.Is(err, unix.EDQUOT) {
		return "full"
	}
	return "failed"
}

func (p *webPut) openDay() (int, error) {
	// Pin the same private day directory the worker opened. Darwin checks
	// every component, including the parent of link-files, for symlinks.
	dir, err := unix.Open(p.dir, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW_ANY|unix.O_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	var d unix.Stat_t
	if unix.Fstat(dir, &d) != nil || d.Dev != p.dev || d.Ino != p.ino || d.Uid != uint32(os.Getuid()) || d.Mode&07777 != 0700 {
		unix.Close(dir)
		return -1, unix.EACCES
	}
	return dir, nil
}

func samePut(dir int, name string, info *unix.Stat_t) bool {
	var st unix.Stat_t
	return unix.Fstatat(dir, name, &st, unix.AT_SYMLINK_NOFOLLOW) == nil &&
		st.Dev == info.Dev && st.Ino == info.Ino && st.Nlink == 1 &&
		st.Size == info.Size && st.Mtim == info.Mtim && st.Ctim == info.Ctim &&
		st.Mode&unix.S_IFMT == unix.S_IFREG && st.Mode&07777 == 0600 && st.Uid == uint32(os.Getuid())
}

// The checked name can be replaced before rollback. Move it out of the
// way first, then verify the actual entry before deleting anything.
func discardPut(dir int, name, token string, info *unix.Stat_t, proof []byte) {
	// The worker can find a rollback interrupted by a host crash.
	key := sha256.Sum256([]byte(token))
	box, target := ".discard-"+hex.EncodeToString(key[:16]), hex.EncodeToString(key[16:])
	if unix.Mkdirat(dir, box, 0700) != nil {
		return
	}
	child, err := unix.Openat(dir, box, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return
	}
	defer unix.Close(child)
	var d unix.Stat_t
	if unix.Fstat(child, &d) != nil || d.Uid != uint32(os.Getuid()) || d.Mode&07777 != 0700 {
		return
	}
	defer func() {
		var current unix.Stat_t
		if unix.Fstatat(dir, box, &current, unix.AT_SYMLINK_NOFOLLOW) == nil && current.Dev == d.Dev && current.Ino == d.Ino {
			unix.Unlinkat(dir, box, unix.AT_REMOVEDIR)
		}
	}()
	if unix.RenameatxNp(dir, name, child, target, unix.RENAME_EXCL) != nil {
		return
	}
	// Rename changes ctime. Compare the bytes with the exact prefix written.
	fd, err := unix.Openat(child, target, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err == nil {
		f := os.NewFile(uintptr(fd), target)
		defer f.Close()
		var moved unix.Stat_t
		if unix.Fstat(fd, &moved) == nil && moved.Dev == info.Dev && moved.Ino == info.Ino &&
			moved.Size == info.Size && moved.Mtim == info.Mtim && samePut(child, target, &moved) {
			h := sha256.New()
			if n, err := io.Copy(h, io.LimitReader(f, info.Size+1)); err == nil && n == info.Size &&
				bytes.Equal(h.Sum(nil), proof) && samePut(child, target, &moved) &&
				unix.Unlinkat(child, target, 0) == nil {
				return
			}
		}
	}
	// Leave an unexpected file in the private directory if its name is busy.
	unix.RenameatxNp(child, target, dir, name, unix.RENAME_EXCL)
}

func (p *webPut) receive(phone net.Conn, r *bufio.Reader) (string, *unix.Stat_t) {
	dir, err := p.openDay()
	if err != nil {
		webRefuse(phone)
		return putFailure(err), nil
	}
	defer unix.Close(dir)
	tmp := ".put-" + p.token
	if p.stage {
		digest := sha256.Sum256([]byte(p.token))
		tmp = ".put-" + hex.EncodeToString(digest[:])
	}
	fd, err := unix.Openat(dir, tmp, unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_WRONLY|unix.O_CLOEXEC, 0600)
	if err != nil {
		webRefuse(phone)
		return putFailure(err), nil
	}
	f := os.NewFile(uintptr(fd), tmp)
	defer f.Close()
	var info unix.Stat_t
	if f.Chmod(0600) != nil || unix.Fstat(fd, &info) != nil {
		webRefuse(phone)
		return "failed", nil
	}
	ourFile := func() bool { return samePut(dir, tmp, &info) }
	prefix := sha256.New().(hash.Cloner)
	defer func() {
		if tmp != "" && ourFile() {
			discardPut(dir, tmp, p.token, &info, prefix.Sum(nil))
		}
	}()
	phone.SetWriteDeadline(time.Now().Add(5 * time.Second))
	if !p.lease.current() || !p.checkpoint(&info, 0, prefix.Sum(nil)) {
		webRefuse(phone)
		return "failed", nil
	}
	if _, err := phone.Write([]byte("+")); err != nil {
		return "failed", nil
	}
	// Require EOF (phone half-close) exactly at size, even if a long
	// transfer sends its excess byte separately. Never write that byte.
	// Bound the number of FULL ledger commits even for tiny TCP reads.
	// One prefix digest covers every byte once, including a short last block.
	buf := make([]byte, min(p.size, 1<<20)+1)
	used := 0
	left := p.size
	for {
		phone.SetReadDeadline(time.Now().Add(time.Minute))
		n, err := r.Read(buf[used : used+int(min(int64(len(buf)-used), left+1))])
		if int64(n) > left {
			if p.size == putLimit {
				return "too_large", nil
			}
			return "failed", nil
		}
		if !p.lease.current() {
			return "failed", nil
		}
		left -= int64(n)
		used += n
		if used > 0 && (left == 0 || used >= len(buf)-1) {
			next, err := prefix.Clone()
			if err != nil {
				return "failed", nil
			}
			next.Write(buf[:used])
			if !p.checkpoint(&info, p.size-left, next.Sum(nil)) || !ourFile() || !p.lease.current() {
				return "failed", nil
			}
			written, e := f.Write(buf[:used])
			var after unix.Stat_t
			if unix.Fstat(fd, &after) != nil || after.Size != info.Size+int64(written) {
				return "failed", nil
			}
			info = after
			if written == used {
				prefix = next
			} else {
				prefix.Write(buf[:written])
			}
			if e != nil {
				return putFailure(e), nil
			}
			used = 0
		}
		if err == io.EOF && left == 0 {
			break
		}
		if err != nil {
			return "failed", nil
		}
	}
	if err := f.Sync(); err != nil {
		return putFailure(err), nil
	}
	if info.Size != p.size || !ourFile() || !p.lease.current() {
		return "failed", nil
	}
	if err := unix.RenameatxNp(dir, tmp, dir, p.name, unix.RENAME_EXCL); err != nil {
		return putFailure(err), nil
	}
	// A directory replaced during the transfer is still pinned by dir.
	// Roll back there, never through its replacement at the original path.
	tmp = p.name
	var renamed unix.Stat_t
	if unix.Fstat(fd, &renamed) != nil || renamed.Size != info.Size || renamed.Mtim != info.Mtim {
		return "failed", nil
	}
	info = renamed
	if err := f.Close(); err != nil {
		return putFailure(err), nil
	}
	check, err := p.openDay()
	if err != nil {
		return putFailure(err), nil
	}
	unix.Close(check)
	if !ourFile() || !p.lease.current() {
		return "failed", nil
	}
	tmp = ""
	return "", &info
}
