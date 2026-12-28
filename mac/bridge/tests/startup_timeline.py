"""Replay the sanitized Herdr starts, including the metadata before detection.

The recordings end at blocked. Only arrow movement and the transition from
Enter to a live composer are simulated. Never start a CLI in these tests.
"""
import json
from pathlib import Path
import threading

from run_worker import NEW, clock


class Timeline:
    def __init__(self, server, home, ref, kind, *, linger=False):
        self.server = server
        self.kind = kind
        self.linger = linger
        self.editor_delay = .18
        self.lock = threading.RLock()
        self.started = self.accepted = self.ready = None
        self.index = -1
        self.reads = []
        self.moved = self.manual = False
        root = home / "work" / ("agy3" if kind == "agy" else "repo")
        folder = root if kind == "agy" else root / "sub"
        folder.mkdir(parents=True)
        if kind != "agy":
            (root / ".git").mkdir()
        ref["cwd"] = str(folder)
        name = "agy-new" if kind == "agy" else kind + "-repo"
        path = Path(__file__).parent / "prompt_screens/startup" / (name + ".json")
        self.frames = json.loads(path.read_bytes())
        for frame in self.frames:
            frame["ansi"] = frame["ansi"].replace("/Users/me/", str(home) + "/")
        self.question = next(i for i, f in enumerate(self.frames) if str(root) in f["ansi"]
                             and any(s in f["ansi"] for s in ("Trust this repository?", "Folder access",
                                                               "Accessing workspace:")))
        server.timeline = self

    def start(self):
        with self.lock:
            self.server.panes[NEW]["scroll"]["viewport_rows"] = 40
            self.started = clock()
            self.advance()

    def advance(self):
        with self.lock:
            if self.started is None or NEW not in self.server.panes:
                return
            pane = self.server.panes[NEW]
            now = clock()
            if self.accepted is not None:
                if now - self.accepted >= self.editor_delay:
                    self.ready = self.ready or now
                    self.server.screens[NEW] = "ready"
                    if not self.linger or now - self.ready >= 2:
                        pane.update(launch_pending=False, agent_status="idle")
                return
            while self.index + 1 < len(self.frames) and self.frames[self.index+1]["at"] <= now - self.started:
                self.index += 1
                frame = self.frames[self.index]
                pane.update(agent=frame["agent"], agent_status=frame["status"],
                            launch_pending=frame["launch_pending"], state_change_seq=frame["seq"])
                self.server.screens[NEW] = frame["ansi"]
                self.server.event("pane.updated", NEW)

    def read(self, screen):
        with self.lock:
            self.reads.append((clock(), self.index, screen == "ready"))
            if self.moved and "❯ No, exit" in screen:
                return screen.replace("\x1b[0m\x1b[38;2;177;185;249m❯ No, exit\x1b[0m", "  No, exit").replace(
                    "   Yes, I trust this repository", " \x1b[38;2;177;185;249m❯ Yes, I trust this repository\x1b[0m")
            if screen != "ready":
                return screen
            line = "─" * 90
            marker = {"claude": "❯\xa0", "codex": "› ", "agy": "> "}[self.kind]
            draft = self.server.drafts.get(NEW, "")
            cursor = "\x1b[7m \x1b[0m" if self.kind == "claude" else ""
            foot = "  ? for shortcuts"
            if self.kind == "agy":
                foot = ("" if draft else foot).ljust(64) + "auto · Gemini Neon · high"
            return f"\x1b[38;5;8m{line}\x1b[0m\n{marker}{draft}{cursor}\n{line}\n{foot}"

    def key(self, keys):
        with self.lock:
            if self.accepted is not None:
                return False  # ordinary draft submission
            assert self.index >= self.question, "input on a splash screen"
            if keys == ["down"]:
                assert self.kind == "claude" and not self.moved
                self.moved = True
                if not self.manual:
                    return True
                # The user pressed Enter in the pane as Down took effect.
            else:
                assert keys == ["enter"] and (self.kind != "claude" or self.moved)
            self.accepted = clock()
            self.server.change(NEW, "blocked" if self.linger and self.kind == "agy" else "unknown", "Loading…")
            return True

    def check_answer(self):
        first = next(at for at, index, _ in self.reads if index >= self.question)
        key = next(at for method, _, at in self.server.effects if method.startswith("pane.send"))
        assert .295 <= key - first < 1.0, (self.kind, key - first)
        assert self.accepted - self.started < self.frames[-1]["at"], "waited for blocked"
        assert self.server.panes[NEW]["launch_pending"] or self.ready is not None
