package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
)

func TestWeb2EmptyPageIsRetryable(t *testing.T) {
	dir := t.TempDir()
	webWrite(t, dir, "page.html", "")
	if file, reason := resolveWebFile(dir, "page.html", true, nil); file != nil || reason != "failed" {
		if file != nil {
			file.root.Close()
		}
		t.Fatalf("empty page opened, reason %q", reason)
	}
	webWrite(t, dir, "page.html", "ok")
	file, reason := resolveWebFile(dir, "page.html", true, nil)
	if file == nil {
		t.Fatal(reason)
	}
	defer file.root.Close()
	webWrite(t, dir, "page.html", "")
	rec := httptest.NewRecorder()
	file.ServeHTTP(rec, httptest.NewRequest("GET", "/page.html", nil))
	if rec.Code < 400 {
		t.Fatal("page truncated between naming and opening")
	}
}

type changingPageWriter struct {
	http.ResponseWriter
	change func()
}

func (w changingPageWriter) WriteHeader(code int) {
	w.ResponseWriter.WriteHeader(code)
	w.change()
}

func TestWeb2PageChangedDuringTransfer(t *testing.T) {
	for _, next := range []string{"", "another version, longer"} {
		dir := t.TempDir()
		path := webWrite(t, dir, "page.html", "original")
		file, reason := resolveWebFile(dir, "page.html", true, nil)
		if file == nil {
			t.Fatal(reason)
		}
		defer file.root.Close()
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			file.ServeHTTP(changingPageWriter{w, func() {
				if err := os.WriteFile(path, []byte(next), 0600); err != nil {
					t.Error(err)
				}
			}}, r)
		}))
		defer server.Close()
		resp, err := server.Client().Get(server.URL + "/page.html")
		if err != nil {
			continue
		}
		_, err = io.ReadAll(resp.Body)
		resp.Body.Close()
		if err == nil && resp.StatusCode < 400 {
			t.Fatal("a partial or mixed response looked complete")
		}
	}
}

func TestWeb2FileVersionAcrossReads(t *testing.T) {
	dir := t.TempDir()
	path := webWrite(t, dir, "report.md", "first")
	file, reason := resolveWebFile(dir, "./report.md", true, nil)
	if file == nil {
		t.Fatal(reason)
	}
	defer file.root.Close()
	version := func(part bool) string {
		t.Helper()
		req := httptest.NewRequest("GET", "/report.md", nil)
		if part {
			req.Header.Set("Range", "bytes=1-2")
		}
		rec := httptest.NewRecorder()
		file.ServeHTTP(rec, req)
		v := rec.Header().Get("X-Herdr-File-Version")
		if v == "" || part && rec.Code != 206 || !part && rec.Code != 200 {
			t.Fatalf("missing version or unexpected status (%d)", rec.Code)
		}
		return v
	}
	first := version(false)
	if version(true) != first || version(false) != first {
		t.Fatal("unchanged file got a new version")
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	next := webWrite(t, dir, "next.md", "later")
	if err := os.Chtimes(next, info.ModTime(), info.ModTime()); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(next, path); err != nil {
		t.Fatal(err)
	}
	second := version(false)
	if second == first {
		t.Fatal("same-size replacement kept the version")
	}
	webWrite(t, dir, "report.md", "third")
	if version(false) == second {
		t.Fatal("in-place edit kept the version")
	}
}

func TestWeb2PlainTextIsBoundedAndOnlyOneFile(t *testing.T) {
	dir := t.TempDir()
	webWrite(t, dir, "other.html", "other")
	for _, name := range []string{"note.txt", "build.log", "App.swift", "code.js", "example.py"} {
		body := "<script>text</script>" + strings.Repeat("a", 1<<20)
		webWrite(t, dir, name, body)
		file, reason := resolveWebFile(dir, "./"+name, true, nil)
		if file == nil {
			t.Fatalf("%s: %s", name, reason)
		}
		defer file.root.Close()
		rec := httptest.NewRecorder()
		file.ServeHTTP(rec, httptest.NewRequest("GET", "/"+name, nil))
		if rec.Code != 200 || rec.Header().Get("Content-Type") != "text/plain; charset=utf-8" ||
			rec.Header().Get("X-Content-Type-Options") != "nosniff" || rec.Body.String() != body[:1<<20] {
			t.Fatalf("%s: bad preview (%d, %d bytes)", name, rec.Code, rec.Body.Len())
		}
		rec = httptest.NewRecorder()
		file.ServeHTTP(rec, httptest.NewRequest("GET", "/other.html", nil))
		if rec.Code != 404 {
			t.Fatal("a text preview needs no siblings")
		}
	}
}

func TestWeb2HEIC(t *testing.T) {
	dir := t.TempDir()
	webWrite(t, dir, "photo.HEIC", "photo")
	file, reason := resolveWebFile(dir, "photo.HEIC", true, nil)
	if file == nil {
		t.Fatal(reason)
	}
	defer file.root.Close()
	rec := httptest.NewRecorder()
	file.ServeHTTP(rec, httptest.NewRequest("GET", "/photo.HEIC", nil))
	if rec.Code != 200 || rec.Header().Get("Content-Type") != "image/heic" {
		t.Fatal("wrong photo type")
	}
}
