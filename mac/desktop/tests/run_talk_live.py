"""The home itself in a terminal of its own, with the real bridge worker before a private stand-in for Herdr.

A session is read, answered and read on, only with the keys and clicks of a person. No real Herdr, no assistant."""
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from run_bridge_client import BRIDGE, OTHER, Server, frame, record, said, scratch
from run_worker import pane
import fakes        # after it. Only for the model of the screen

HOME = "term_home"
MODES = re.compile(r"\x1b\[(?:\?(?:1049|7|1000|1006|1004|2004|2026)[hl]|\d q)")
time.monotonic = fakes.REAL     # here time goes by itself


class Herdr(Server):
    """In front stands the home."""

    def reply(self, method, params):
        got = super().reply(method, params)
        if method == "session.snapshot" and "snapshot" in (got or {}):
            got["snapshot"]["focused_pane_id"] = self.panes[HOME]["pane_id"]
        return got


class Terminal:
    """The desk as a program, and what stands on its screen."""

    def __init__(self, home, server, w, h):
        self.w, self.h = w, h
        self.screen, self.raw, self.sent = fakes.Screen(w, h), b"", 0
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", h, w, 0, 0))
        ghostty = home/"ghostty"
        ghostty.mkdir(exist_ok=True)
        env = dict(PATH="/usr/bin:/bin", HOME=str(home), LANG="en_US.UTF-8", TERM="xterm-256color",
                   HERDR_LINK_CLAUDE=str(home/"no-claude"), HERDR_LINK_CODEX=str(home/"no-codex"), HERDR_LINK_AGY=str(home/"no-agy"),
                   HERDR_LINK_CODEX_ROOTS=str(home/"no-roots"), HERDR_BIN=str(home/"no-cli"),
                   HERDR_SOCKET_PATH=server.server_address, HERDR_PANE_ID=server.panes[HOME]["pane_id"],
                   HERDR_DESK_BRIDGE=str(BRIDGE), HERDR_DESK_STATE=str(home/"state"), HERDR_GHOSTTY=str(ghostty))
        self.program = subprocess.Popen([sys.executable, "-I", "-B", str(HERE.parent/"desk/desk.py"), "page"],
                                        stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env, start_new_session=True, cwd="/")
        os.close(slave)
        self.fd = master

    def read(self, seconds=.05):
        until = time.monotonic()+seconds
        while (left := until-time.monotonic()) > 0:
            if select.select([self.fd], [], [], left)[0]:
                try:
                    got = os.read(self.fd, 65536)
                except OSError:
                    return self
                self.sent += len(got)
                self.raw += got
                whole = self.raw.rfind(b"\x1b[?2026l")+8
                if whole >= 8:
                    text, self.raw = self.raw[:whole], self.raw[whole:]
                    self.screen.feed(MODES.sub("", text.decode()))
        return self

    def text(self):
        return self.screen.text()

    def wait(self, words, gone=False, timeout=12):
        until = time.monotonic()+timeout
        while time.monotonic() < until:
            self.read()
            if (words in self.text()) != gone:
                return self
        raise AssertionError(f"{words!r} {'stays' if gone else 'does not come'}\n{self.text()}\n{self.errors()}")

    def errors(self):
        return "" if self.program.poll() is None else self.program.stderr.read().decode()

    def key(self, raw, rest=.75):
        self.read(rest)
        os.write(self.fd, raw if isinstance(raw, bytes) else raw.encode())
        return self.read(.1)

    def click(self, words):
        """The place where these words stand."""
        for y, row in enumerate(self.screen.cells):
            line = "".join(c[0] or "\0" for c in row).replace("\0", "")
            if words in line:
                x = fakes.paint.width(line[:line.index(words)])
                return self.key(f"\x1b[<0;{x+2};{y+1}M\x1b[<0;{x+2};{y+1}m")
        raise AssertionError(f"{words!r} is not there\n{self.text()}")

    def cpu(self):
        """Seconds that the home itself has worked. Its worker is another program."""
        said = subprocess.run(["/bin/ps", "-o", "time=", "-p", str(self.program.pid)], capture_output=True, text=True).stdout.strip()
        minutes, _, seconds = said.rpartition(":")
        return int(minutes or 0)*60+float(seconds)

    def close(self):
        if self.program.poll() is None:
            self.program.send_signal(signal.SIGTERM)
        self.program.wait(5)
        os.close(self.fd)
        self.program.stderr.close()


class Whole(unittest.TestCase):
    def setUp(self):
        folder = scratch()
        self.home = Path(folder.__enter__())
        self.addCleanup(folder.__exit__, None, None, None)
        self.server = server = Herdr(self.home/"h")
        self.addCleanup(server.server_close)
        server.real_worker = True
        server.panes[HOME] = dict(pane(HOME, None), tokens={"hd_home": "1"})
        thread = threading.Thread(target=server.serve_forever, args=(.025,), daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.file = record(self.home)
        self.file.write_bytes(said("u1", "What is slow?")+said(
            "a1", "## Found it\n\nThe **tokenizer** runs `three` times.\n\n"+"\n".join(f"- point {i}" for i in range(60))+"\n\nThe last line.",
            "u1", "assistant"))

    def desk(self, w=116, h=30):
        term = Terminal(self.home, self.server, w, h)
        self.addCleanup(term.close)
        return term.wait("What is slow?")       # its title

    def select(self, term):
        """Move to the session that has something to say."""
        for _ in range(4):
            row = next((r for r in term.text().split("\n") if "What is slow?" in r), "")
            if "❯" in row:
                return term
            term.key("\x1b[B")
        raise AssertionError(term.text())

    def test_read_reply_and_read_on(self):
        term = self.select(self.desk())
        term.key(" ").wait("Found it")
        text = term.text()
        self.assertIn("你  What is slow?", text)
        self.assertIn("The tokenizer runs three times.", text)
        self.assertNotIn("The last line.", text)
        term.key("\x1b[F").wait("The last line.")
        term.key("缓存它").wait("缓存它").key("\r").wait("送到了")
        self.assertEqual([(m, p.get("text") or p.get("keys")) for m, p, _ in self.server.effects],
                         [("pane.send_text", "\x1b[200~缓存它\x1b[201~"), ("pane.send_keys", ["enter"])])
        with self.file.open("ab") as out:
            out.write(said("u2", "缓存它", "a1"))
        term.wait("送到了", gone=True)
        self.server.change(OTHER, "working", "busy")
        term.wait("进行中")
        with self.file.open("ab") as out:
            out.write(said("a2", "Cached. It takes 142 ms now.", "u2", "assistant"))
        term.wait("It takes 142 ms now.")
        term.key("\x1b").wait("空格")
        self.assertIsNone(term.program.poll(), term.errors())

    def test_refused_and_kept(self):
        term = self.select(self.desk(80, 24))
        flag = self.home / "state" / f"replies-{term.program.pid}"
        self.assertEqual(flag.read_bytes(), b"0")
        term.key(" ").wait("Found it")
        self.server.change(OTHER, "blocked", frame("claude-bash"))
        term.wait("◆").key("later").wait("later").key("\r").wait("它在等你回答")
        self.assertFalse(self.server.effects)
        self.server.change(OTHER, "idle", "ready")
        term.wait("◆", gone=True)
        # Another conversation begins behind the back of the page.
        self.server.panes[OTHER]["agent_session"]["value"] = "another"
        record(self.home, "another").write_bytes(said("x1", "New topic", tid="another")+said("x2", "New answer", "x1", "assistant", tid="another"))
        self.server.event("pane.agent_detected", OTHER)
        term.wait("之前那个对话").wait("New answer")
        self.assertIn("later", term.text())
        self.assertFalse(self.server.effects)
        term.key("\x1b").wait("草稿：later")
        self.assertEqual(flag.read_bytes(), b"1")

    def test_rest(self):
        """A home that nobody touches does nothing, also with the page open."""
        term = self.select(self.desk())
        for keys in (b"", b" "):
            if keys:
                term.key(keys).wait("Found it")
            term.read(1.5)
            sent, work = term.sent, term.cpu()
            term.read(4)
            self.assertLess(term.cpu()-work, .12, "seconds of work in four seconds")
            self.assertLess(term.sent-sent, 200)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
