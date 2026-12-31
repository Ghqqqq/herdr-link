package main

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

// The inbox path is a display label. Only the worker knows the full current
// directory. Match a host-generated nonce, session and socket, never a phone
// nonce, and consume even stale or unsolicited replies on the host.
type webFolderRequest struct {
	id     string
	result chan string
}

func (c *live2Conn) receiveWebFolder(m live2Message) {
	var nonce, id, path string
	if json.Unmarshal(m["nonce"], &nonce) != nil || json.Unmarshal(m["id"], &id) != nil {
		return
	}
	if raw := m["path"]; raw != nil && (json.Unmarshal(raw, &path) != nil || !filepath.IsAbs(path)) {
		return
	}
	h := c.worker.h
	h.Lock()
	defer h.Unlock()
	if req, ok := c.folders[nonce]; ok && id == req.id && c.currentLocked() {
		delete(c.folders, nonce)
		req.result <- path
	}
}

func (l *webLease) sessionFolder(id string) (string, bool) {
	ctx, cancel := context.WithTimeout(l.ctx, 2*time.Second)
	defer cancel()
	c := l.c
	nonce := webKey(16)
	req := webFolderRequest{id, make(chan string, 1)}
	line, _ := json.Marshal(map[string]any{"type": "session.folder", "nonce": nonce, "id": id, "conn": c.id})
	h := c.worker.h
	h.Lock()
	if !c.currentLocked() || ctx.Err() != nil {
		h.Unlock()
		return "", false
	}
	if c.folders == nil {
		c.folders = make(map[string]webFolderRequest)
	}
	c.folders[nonce] = req
	c.worker.enqueueLocked(bridgeInput{line: append(line, '\n'), socket: ctx})
	h.Unlock()
	select {
	case path := <-req.result:
		return path, true
	case <-ctx.Done():
		h.Lock()
		delete(c.folders, nonce)
		h.Unlock()
		return "", false
	}
}

const webAccessTimeout = 4 * time.Second

// macOS can suspend an open while a privacy prompt is on screen. A deadline
// can't interrupt the syscall. Keep its slot until it returns, even across
// lease replacements, and transfer ownership only to a caller still waiting.
var webOpenSlots = make(chan struct{}, 4)

func waitWebOpen[T any](ctx context.Context, open func() (*T, string), discard func(*T)) (*T, string) {
	// Give concurrent browser asset requests a short chance to reuse a
	// slot. A full set of stalled calls must not queue more work behind it.
	select {
	case webOpenSlots <- struct{}{}:
	case <-ctx.Done():
		return nil, "access"
	case <-time.After(50 * time.Millisecond):
		return nil, "failed"
	}
	type result struct {
		file   *T
		reason string
	}
	done := make(chan result)
	go func() {
		defer func() { <-webOpenSlots }()
		file, reason := open()
		select {
		case done <- result{file, reason}:
		case <-ctx.Done():
			if file != nil {
				discard(file)
			}
		}
	}()
	select {
	case r := <-done:
		return r.file, r.reason
	case <-ctx.Done():
		return nil, "access"
	}
}

func (l *webLease) prepareFile(nonce, id, path string) {
	defer func() { <-l.lookups }()
	ctx, cancel := context.WithTimeout(l.ctx, webAccessTimeout)
	defer cancel()
	dir, answered := l.sessionFolder(id)
	if !l.current() {
		return
	}
	open := l.g.webOpen
	f, reason := waitWebOpen(ctx, func() (*webFile, string) {
		return resolveWebFile(dir, path, answered, open)
	}, func(f *webFile) { f.root.Close() })
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.ctx.Err() != nil {
		if f != nil {
			f.root.Close()
		}
		return
	}
	if f == nil {
		l.c.sendWeb("web.file.error", map[string]any{"nonce": nonce, "reason": reason})
		return
	}
	if len(l.files) == 16 {
		l.files[0].root.Close()
		l.files = l.files[1:]
	}
	l.files = append(l.files, f)
	l.c.sendWeb("web.file.ready", map[string]any{"nonce": nonce, "token": f.token,
		"path": (&url.URL{Path: "/" + f.page}).EscapedPath(), "name": filepath.Base(f.page)})
}

func (l *webLease) file(token string) *webFile {
	l.mu.Lock()
	defer l.mu.Unlock()
	for _, f := range l.files {
		if f.token == token {
			return f
		}
	}
	return nil
}

type webFile struct {
	root        *os.File
	token, page string
	only        bool
	plain       bool
	openAt      webOpener
}

type webOpener func(*os.File, string, int) (*os.File, error)

func webHidden(name string) bool {
	for part := range strings.SplitSeq(name, "/") {
		if strings.HasPrefix(part, ".") {
			return true
		}
	}
	return false
}

// Pin the root descriptor for the life of the token. macOS O_NOFOLLOW_ANY
// applies to every component in the same openat call, including aliases to
// dotfiles. Only hold the root during dup, so a blocked openat cannot delay
// token eviction or closing the lease.
func webOpenAt(dir *os.File, name string, flags int) (*os.File, error) {
	if !fs.ValidPath(name) || strings.ContainsAny(name, "\\\x00\r\n") {
		return nil, fs.ErrInvalid
	}
	raw, err := dir.SyscallConn()
	if err != nil {
		return nil, err
	}
	var base int
	var dupErr error
	err = raw.Control(func(d uintptr) {
		base, dupErr = unix.FcntlInt(d, unix.F_DUPFD_CLOEXEC, 0)
	})
	if err != nil {
		return nil, err
	}
	if dupErr != nil {
		return nil, dupErr
	}
	defer unix.Close(base)
	fd, err := unix.Openat(base, name, unix.O_NOFOLLOW_ANY|unix.O_CLOEXEC|unix.O_NONBLOCK|flags, 0)
	if err != nil {
		return nil, err
	}
	return os.NewFile(uintptr(fd), name), nil
}

func (f *webFile) open(name string, relative bool) (*os.File, string) {
	if f.only && name != f.page || webHidden(name) {
		return nil, "missing"
	}
	file, err := f.openAt(f.root, name, unix.O_RDONLY)
	if err != nil {
		return nil, webFileError(err, relative)
	}
	info, err := file.Stat()
	if err != nil {
		file.Close()
		return nil, webFileError(err, relative)
	}
	if !info.Mode().IsRegular() {
		file.Close()
		return nil, "kind"
	}
	if webHTML(name) && info.Size() == 0 {
		file.Close()
		return nil, "failed"
	}
	// Some volumes defer access until the first read. Check it before
	// sending the token or committing HTTP headers, preserving the offset.
	var first [1]byte
	if _, err := file.ReadAt(first[:], 0); err != nil && err != io.EOF {
		file.Close()
		return nil, webFileError(err, relative)
	}
	return file, ""
}

func webFileError(err error, relative bool) string {
	switch {
	case errors.Is(err, fs.ErrPermission):
		return "access"
	case errors.Is(err, fs.ErrNotExist), errors.Is(err, unix.ENOTDIR):
		return "missing"
	case relative && errors.Is(err, unix.ELOOP):
		return "outside"
	case errors.Is(err, fs.ErrInvalid), errors.Is(err, unix.ELOOP):
		return "kind"
	default:
		return "failed"
	}
}

func resolveWebFile(session, path string, answered bool, open webOpener) (*webFile, string) {
	if open == nil {
		open = webOpenAt
	}
	home, err := os.UserHomeDir()
	if err != nil || !filepath.IsAbs(home) {
		return nil, "failed"
	}
	switch {
	case strings.HasPrefix(strings.ToLower(path), "file:"):
		u, e := url.Parse(path)
		if e != nil || u.User != nil || u.Host != "" && !strings.EqualFold(u.Host, "localhost") ||
			!filepath.IsAbs(u.Path) || !utf8.ValidString(u.Path) {
			return nil, "kind"
		}
		path = u.Path
	case path == "~":
		path = home
	case strings.HasPrefix(path, "~/"):
		path = filepath.Join(home, path[2:])
	}
	relative := !filepath.IsAbs(path)
	explicit := !relative || strings.HasPrefix(path, "./")
	if relative {
		if !filepath.IsLocal(path) {
			return nil, "outside"
		}
		if !answered {
			return nil, "failed"
		}
		if session == "" {
			return nil, "missing"
		}
		path = filepath.Join(session, path)
	}
	path = filepath.Clean(path)
	plain := false
	switch strings.ToLower(filepath.Ext(path)) {
	case ".html", ".htm", ".xhtml", ".svg", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".heic":
	case ".txt", ".log", ".md", ".csv", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".xml", ".css", ".js", ".jsx", ".ts", ".tsx", ".py",
		".swift", ".m", ".mm", ".c", ".h", ".cc", ".cpp", ".hpp", ".go", ".rs", ".rb", ".java", ".kt", ".sh", ".bash", ".zsh", ".sql":
		if !explicit {
			return nil, "kind"
		}
		plain = true
	default:
		return nil, "kind"
	}
	dir, name := filepath.Dir(path), filepath.Base(path)
	// A session at / always uses the file's own folder. In particular,
	// macOS spells /private/var and /private/tmp via top-level symlinks.
	if session != "" && filepath.Clean(session) != "/" {
		if rel, err := filepath.Rel(session, path); err == nil && filepath.IsLocal(rel) {
			dir, name = session, rel
		}
	}
	if strings.HasPrefix(filepath.Base(name), ".") {
		return nil, "kind"
	}
	root, err := os.OpenFile(dir, unix.O_RDONLY|unix.O_DIRECTORY, 0)
	if err != nil {
		return nil, webFileError(err, relative)
	}
	info, err := root.Stat()
	if err != nil {
		root.Close()
		return nil, webFileError(err, relative)
	}
	// Compare identities so a different spelling or alias cannot expose
	// all of the home directory or filesystem.
	homeInfo, homeErr := os.Stat(home)
	fsInfo, fsErr := os.Stat("/")
	if homeErr != nil || fsErr != nil {
		root.Close()
		return nil, webFileError(errors.Join(homeErr, fsErr), relative)
	}
	only := os.SameFile(info, homeInfo) || os.SameFile(info, fsInfo)
	// A tapped page may be under a hidden directory. Pin its own parent
	// beneath the session, so the hidden prefix is never a served URL.
	if parent := filepath.Dir(name); parent != "." && (only || webHidden(parent)) {
		sub, e := open(root, parent, unix.O_DIRECTORY)
		root.Close()
		if e != nil {
			return nil, webFileError(e, relative)
		}
		info, e = sub.Stat()
		if e != nil {
			sub.Close()
			return nil, webFileError(e, relative)
		}
		root, name = sub, filepath.Base(name)
		only = os.SameFile(info, homeInfo) || os.SameFile(info, fsInfo)
	}
	f := &webFile{root: root, page: name, only: only || plain, plain: plain, token: webKey(16), openAt: open}
	file, reason := f.open(name, relative)
	if file == nil {
		root.Close()
		return nil, reason
	}
	file.Close()
	return f, ""
}

func webHTML(name string) bool {
	switch strings.ToLower(filepath.Ext(name)) {
	case ".html", ".htm", ".xhtml":
		return true
	}
	return false
}

// Withhold the last bytes if the file was rewritten or its name now
// leads elsewhere. The phone must never export a mixed or partial copy.
type webPageReader struct {
	file  *os.File
	info  fs.FileInfo
	mount *webFile
	name  string
	ctx   context.Context
}

func (p webPageReader) ReadAt(b []byte, off int64) (int, error) {
	n, err := p.file.ReadAt(b, off)
	if info, e := p.file.Stat(); e != nil || p.info.Size() != info.Size() || !p.info.ModTime().Equal(info.ModTime()) {
		return 0, io.ErrUnexpectedEOF
	}
	if off+int64(n) == p.info.Size() {
		ctx, cancel := context.WithTimeout(p.ctx, webAccessTimeout)
		defer cancel()
		current, _ := waitWebOpen(ctx, func() (*os.File, string) {
			return p.mount.open(p.name, false)
		}, func(file *os.File) { file.Close() })
		if current == nil {
			return 0, io.ErrUnexpectedEOF
		}
		defer current.Close()
		if info, e := current.Stat(); e != nil || !os.SameFile(p.info, info) || p.info.Size() != info.Size() || !p.info.ModTime().Equal(info.ModTime()) {
			return 0, io.ErrUnexpectedEOF
		}
	}
	return n, err
}

func (f *webFile) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	name, ok := strings.CutPrefix(r.URL.Path, "/")
	if !ok || r.URL.IsAbs() || r.URL.Host != "" {
		http.NotFound(w, r)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), webAccessTimeout)
	defer cancel()
	file, reason := waitWebOpen(ctx, func() (*os.File, string) {
		return f.open(name, false)
	}, func(file *os.File) { file.Close() })
	if reason == "failed" {
		http.Error(w, "文件暂时读不出来，请再试一次。", http.StatusServiceUnavailable)
		return
	}
	if reason == "access" {
		http.Error(w, "无法读取文件，请在 Mac 上检查访问权限。", http.StatusForbidden)
		return
	}
	if file == nil {
		http.NotFound(w, r)
		return
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || webHTML(name) && info.Size() == 0 {
		http.Error(w, "文件暂时读不出来，请再试一次。", http.StatusServiceUnavailable)
		return
	}
	// Bind a later export to this revision without reading a whole file for a preview.
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		version := sha256.Sum256(fmt.Appendf(nil, "%d:%d:%d:%v:%v", st.Dev, st.Ino, st.Size, st.Mtimespec, st.Ctimespec))
		w.Header().Set("X-Herdr-File-Version", fmt.Sprintf("%x", version))
	}
	content := io.NewSectionReader(webPageReader{file, info, f, name, r.Context()}, 0, info.Size())
	if f.plain {
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
		const limit = 1 << 20
		if info.Size() > limit {
			isLog := strings.EqualFold(filepath.Ext(name), ".log")
			if isLog && r.Header.Get("X-Herdr-Tail") == "1" {
				// The cut may fall inside a UTF-8 character.
				start := info.Size() - limit
				var first [utf8.UTFMax - 1]byte
				if _, err := file.ReadAt(first[:], start); err != nil {
					http.Error(w, "文件暂时读不出来，请再试一次。", http.StatusServiceUnavailable)
					return
				}
				for _, b := range first {
					if utf8.RuneStart(b) {
						break
					}
					start++
				}
				w.Header().Set("X-Herdr-Truncated", "1")
				w.Header().Set("X-Herdr-Tail", "1")
				content = io.NewSectionReader(file, start, info.Size()-start)
			} else {
				// The cut may fall inside a UTF-8 character.
				var last [utf8.UTFMax - 1]byte
				if _, err := file.ReadAt(last[:], limit-int64(len(last))); err != nil {
					http.Error(w, "文件暂时读不出来，请再试一次。", http.StatusServiceUnavailable)
					return
				}
				end := int64(limit) - int64(len(last)-webUTF8End(last[:]))
				w.Header().Set("X-Herdr-Truncated", "1")
				if isLog {
					w.Header().Set("X-Herdr-Tail", "available")
				}
				content = io.NewSectionReader(file, 0, end)
			}
		}
	}
	// ServeContent knows the page and script types. Web fonts aren't in
	// Go's built-in MIME table and macOS may have no system mime.types.
	switch ext := strings.ToLower(filepath.Ext(name)); ext {
	case ".heic":
		w.Header().Set("Content-Type", "image/heic")
	case ".woff", ".woff2", ".otf", ".ttf":
		w.Header().Set("Content-Type", "font/"+ext[1:])
	}
	http.ServeContent(webContentWriter{w}, r, name, time.Time{}, content)
}

func webUTF8End(buf []byte) int {
	for i := len(buf) - 1; i >= 0; i-- {
		if utf8.RuneStart(buf[i]) {
			if !utf8.FullRune(buf[i:]) {
				return i
			}
			break
		}
	}
	return len(buf)
}

// ServeContent removes Cache-Control from errors such as a bad range.
type webContentWriter struct{ http.ResponseWriter }

func (w webContentWriter) WriteHeader(status int) {
	w.Header().Set("Cache-Control", "no-store")
	w.ResponseWriter.WriteHeader(status)
}

// Serve exactly this already-authorized stream. Keep the connection slot
// until net/http closes it, including between keep-alive requests.
type webHTTPConn struct {
	net.Conn
	reader *bufio.Reader
	taken  bool
	done   chan struct{}
	once   sync.Once
}

func (c *webHTTPConn) Read(p []byte) (int, error) { return c.reader.Read(p) }
func (c *webHTTPConn) Addr() net.Addr             { return c.LocalAddr() }
func (c *webHTTPConn) Accept() (net.Conn, error) {
	if !c.taken {
		c.taken = true
		return c, nil
	}
	<-c.done
	return nil, net.ErrClosed
}
func (c *webHTTPConn) Close() error {
	c.once.Do(func() { c.Conn.Close(); close(c.done) })
	return nil
}

func (f *webFile) serve(ctx context.Context, phone net.Conn, r *bufio.Reader) {
	conn := &webHTTPConn{Conn: phone, reader: r, done: make(chan struct{})}
	server := &http.Server{Handler: f, BaseContext: func(net.Listener) context.Context { return ctx },
		ReadHeaderTimeout: 7 * time.Second, IdleTimeout: 45 * time.Second, MaxHeaderBytes: 32 << 10,
		DisableGeneralOptionsHandler: true, ErrorLog: log.New(io.Discard, "", 0)}
	_ = server.Serve(conn)
}
