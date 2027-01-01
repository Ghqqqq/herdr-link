"""End-to-end v2 tests. No real socket, controller, record tree or user cache.

Run with python3 -I -B mac/bridge/tests/run_worker.py. The same file provides
the simulated controller and section 10 stubs in the child processes.
"""
import base64
import fcntl
import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import random
import runpy
import resource
import secrets
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent
TID = "term_a"
SHELL = "term_sh"
OTHER = "term_b"
NEW = "term_new"
clock = time.monotonic


def stamp():
    return time.time_ns() // 1_000_000


def line(obj):
    return json.dumps(obj, separators=(",", ":")).encode() + b"\n"


def rpc(method, **params):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(5)
        sock.connect(os.environ["HERDR_SOCKET_PATH"])
        sock.sendall(line(dict(method=method, params=params)))
        with sock.makefile("rb") as fp:
            return json.loads(fp.readline())["result"]


class FeedUnavailable(Exception):
    def __init__(self, reason):
        self.reason = reason


class Feed:
    def __init__(self, agent, ref, cwd, roots):
        assert roots.home == Path(os.environ["HOME"])
        assert roots.codex == [roots.home / ".custom"]
        assert roots.claude == [roots.home / ".claude"]
        assert roots.agy[0].name == "antigravity-cli"
        if not ref:
            raise FeedUnavailable("no_record")
        self.thread = threading.get_ident()
        self.tid = ref["value"]
        self.gen = secrets.token_hex(12)
        config = rpc("test.open", tid=self.tid, gen=self.gen)
        self.previous = config["previous"]
        if config["reason"]:
            raise FeedUnavailable(config["reason"])
        if config["titles"]:
            self.title = self.read_title
        self.offset = 0
        self.turn = None

    def read_title(self):
        assert self.thread == threading.get_ident()
        return self.record_title

    def read(self, **params):
        data = rpc("test.feed", tid=self.tid, background="background" in threading.current_thread().name,
                   **params)
        self.record_title = data["title"]
        self.turn = data["turn"]
        items = data["items"]
        if data.get("large"):
            body = "x" * 65536
            items.extend(dict(id=f"long{i}", kind="assistant", text=body) for i in range(data["large"]))
        return items

    def batch(self, items, more=False):
        assert self.thread == threading.get_ident()
        return SimpleNamespace(gen=self.gen, cursor=str(self.offset), items=items,
                               has_more=more, turn=self.turn, reset=False)

    def snapshot(self, limit):
        items = self.read(snapshot=True, limit=limit)
        self.offset = len(items)
        return self.batch(items[-limit:], len(items) > limit)

    def poll(self):
        turn = self.turn
        items = self.read()
        if len(items) == self.offset and turn == self.turn:
            return None
        start, self.offset = self.offset, len(items)
        return self.batch(items[start:])

    def since(self, gen, cursor):
        # A fresh section 10 reader can validate a cursor from a previous handle.
        if self.turn is None and gen in self.previous:
            self.offset = len(self.read())
            self.gen = gen
        if gen != self.gen or not cursor.isdecimal() or int(cursor) > self.offset:
            return None
        return self.batch(rpc("test.feed", tid=self.tid)["items"][int(cursor):])

    def before(self, item_id, limit):
        assert item_id == "msg1"
        return self.batch([dict(kind="notice", id="old", text="past")])

    def detail(self, item_id):
        assert item_id == "msg1" and self.thread == threading.get_ident()
        rpc("test.detail")
        return SimpleNamespace(body="diff" * 90000, diff=True, truncated=False)

    def close(self):
        assert self.thread == threading.get_ident()


class Crew:
    def __init__(self, session_id, roots, fugato):
        self.thread = threading.get_ident()
        self.sid = session_id
        self.data = None
        assert roots.home == Path(os.environ["HOME"])
        assert roots.claude == [roots.home / ".claude"]
        self.call("init", dirs=[str(p) for p in fugato])

    def call(self, op, **fields):
        assert self.thread == threading.get_ident()
        result = rpc("test.crew", sid=self.sid, op=op, **fields)
        if result.get("fail"):
            raise OSError("fake crew unavailable")
        return result

    def poll(self):
        data = self.call("poll")
        if data != self.data:
            self.data = data
            return data

    def counts(self):
        assert self.thread == threading.get_ident()
        states = [w["state"] for w in self.data["workers"]]
        return {k: states.count(k) for k in ("running", "waiting", "done", "failed")}

    def detail(self, worker_id):
        return self.call("detail", worker=worker_id)

    def close(self):
        self.call("close")


def crew_data(*states):
    workers = [dict(id=f"a0bc{i:04}", name=f"Worker {i}", backend="claude", task="test",
                    startedAt=1234, roundAt=1234, round=1, state=state) for i, state in enumerate(states)]
    return dict(run=dict(goal="test", criteria=1, startedAt=1234) if states else None, workers=workers)


@dataclass(frozen=True)
class Focus:
    focus: str


@dataclass
class Step:
    keys: list | None = None
    text: str | None = None
    recheck: bool = False
    before: str | None = None
    commits: bool = True


def ready(first, current, step, text):
    if not current or first.base != current.base:
        return False
    if step.before is None:
        return not step.commits
    if first.base == "writein":
        return current.state.draft == text
    return current.state == (text if step.before == "$text" else step.before)


def parse(agent, screen):
    if not screen.text.startswith("approve:"):
        return None
    assert not screen.scrolled and screen.ansi.startswith("\x1b[0m")
    fp = screen.text.split(":", 1)[1]
    base, _, state = fp.partition(":")
    options = [dict(id=key, label=key, role="neutral") for key in ("yes", "multi")]
    prompt = dict(fp=fp, kind="choice", title="Review", options=options, freeText=True)
    actions = {"yes": [Step(["enter"])],
               "multi": [Step(["down"], commits=False), Step(["enter"], recheck=True, before="2")],
               "text": [Step(text="$text"), Step(["enter"], recheck=True, before="$text")]}
    if base == "select":
        checked = ("toggle",) if state == "x" else (("other",) if state == "wrong" else ())
        state = SimpleNamespace(checked=checked)
        prompt["options"].append(dict(id="toggle", label="toggle", role="neutral", checked=bool(checked)))
        actions["toggle"] = [Step(["space"])]
    if base == "arrows":
        state = Focus(state)
        actions["yes"] = [Step(["down", "down"], commits=False),
                          Step(["enter"], before=Focus("3"), recheck=True)]
    if base == "digit":
        actions["yes"] = [Step(text="1")]
    if base == "list":
        prompt["multi"] = True
        prompt["options"] = [dict(id=str(i), label=str(i), checked=state == str(i)) for i in (1, 2)]
        state = SimpleNamespace(checked=(state,) if state else ())
    if base == "writein":
        state = SimpleNamespace(checked=("editor",) if state else (), draft=state)
    return SimpleNamespace(prompt=prompt, actions=actions, base=base, state=state)


def selections(agent, parsed, options):
    if parsed.base == "list" and options == ["1"]:
        return [Step(["space"], commits=False), Step(["enter"], before=SimpleNamespace(checked=("1",)))]


def composer(agent, screen):
    if screen.text.startswith("draft:"):
        return json.loads(screen.text[6:])
    if screen.text.strip() and not screen.text.startswith(("unknown:", "cut:", "picker:", "approve:")):
        return ""


def clear(agent, screen):
    return composer(agent, screen) is not None and screen.text not in ("incomplete", "repainting")


def looks_open(agent, screen):
    assert not screen.scrolled
    return agent != "shell" and screen.text.startswith("picker:")


def controller():
    assert sys.argv[2:5] == ["terminal", "session", "control"]
    tid = sys.argv[5]
    cols, rows = int(sys.argv[7]), int(sys.argv[9])
    config = rpc("test.control", tid=tid, action="open", cols=cols, rows=rows)

    def frame(full, size=12):
        data = base64.b64encode(b"a" * size).decode()
        return line(dict(type="terminal.frame", encoding="ansi", width=cols, height=rows,
                         bytes=data, full=full))

    os.write(1, frame(True))
    if config["flood"]:
        def flood():
            raw = frame(False, 1536)
            try:
                while True:
                    os.write(1, raw)
            except OSError:
                pass
        threading.Thread(target=flood, daemon=True).start()
    for data in sys.stdin.buffer:
        command = json.loads(data)
        action = command.pop("type").split(".")[1]
        rpc("test.control", tid=tid, action=action, **command)
        if action == "release":
            return
        if action == "resize" and not config.get("silent"):
            cols, rows = command["cols"], command["rows"]
            os.write(1, frame(True))


def pane(tid, kind="codex", status="idle"):
    return dict(terminal_id=tid, pane_id="w1:p" + tid[5:], tab_id="w1:t1", workspace_id="w1",
                agent=kind, agent_status=status, cwd=str(HERE), revision=0,
                agent_session=dict(value=tid, agent=kind, kind="id") if kind else None,
                scroll=dict(viewport_rows=30, offset_from_bottom=0))


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        server = self.server
        try:
            raw = self.rfile.readline()
            if not raw:  # shutdown can cancel a subscription between connect and write
                return
            request = json.loads(raw)
            method, params = request["method"], request["params"]
            server.calls.append(method)
            if method == "events.subscribe":
                server.attempt_times.append(clock())
                if server.deny_watch:
                    return
                if server.vanish and server.vanish in {s.get("pane_id") for s in params["subscriptions"]}:
                    # Closed after the snapshot, and Herdr refuses all of it.
                    server.panes = {k: p for k, p in server.panes.items() if p["pane_id"] != server.vanish}
                    self.wfile.write(line(dict(error=dict(code="pane_not_found", message="pane not found"))))
                    return
                self.wfile.write(line(dict(result=dict(type="subscription_started"))))
                server.filters.append(params["subscriptions"])
                server.subscriptions.add(self.request)
                try:
                    self.rfile.readline()
                finally:
                    server.subscriptions.discard(self.request)
                return
            reply = server.reply(method, params)
            if reply is None:
                return
            if "error" in reply:
                self.wfile.write(line(reply))
            else:
                self.wfile.write(line(dict(result=reply, id="link")))
        except (BrokenPipeError, ConnectionResetError):
            pass


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 256

    def __init__(self, path):
        super().__init__(str(path), Handler)
        self.panes = {TID: pane(TID), SHELL: pane(SHELL, None), OTHER: pane(OTHER, "claude")}
        self.calls = []
        self.filters = []
        self.subscriptions = set()
        self.screens = {TID: "ready", SHELL: "$", OTHER: "ready"}
        self.effects = []
        self.control = []
        self.errors = []
        self.items = {tid: [dict(kind="assistant", id="msg1", text="**Hello**\nthere", at=stamp())]
                      for tid in self.panes}
        self.unavailable = {}
        self.opens = []
        self.generations = {}
        self.turns = {}
        self.tabs = []
        self.agents = []
        self.titles = {}
        self.title_method = True
        self.crew = crew_data()
        self.crew_calls = []
        self.crew_block = self.crew_fail = None
        self.crew_entered = threading.Event()
        self.crew_allow = threading.Event()
        self.crew_missing = self.custom_fugato = False
        self.behavior = "dismiss"
        self.scan_begin = threading.Event()
        self.feed_begin = threading.Event()
        self.entered = threading.Event()
        self.allow = threading.Event()
        self.slow = self.flood = self.block = False
        self.stall = False
        self.fail = None
        self.hold_key = False
        self.hold_snapshot = False
        self.hold_launch = None
        self.start_status = "idle"
        self.start_pending = False
        self.start_busy = 0
        self.start_error = None
        self.codex_host = None
        self.attempts = []
        self.start_screen = "ready"
        self.start_dialog = None
        self.trust_moved = None
        self.timeline = None
        self.late_ref = False
        self.truncated = False
        self.workspace = "w2"
        self.auto_record = True
        self.peek_begin = threading.Event()
        self.peek_reads = []
        self.peek_delay = 0
        self.history = "past\nlocalhost:5173\n"
        self.ansi_prefix = "\x1b[0m"
        self.next_dialog = None
        self.reads = []
        self.bad_detection = False
        self.sources = []
        self.foreground = {}
        self.pause_foreground = 0
        self.groups = {}
        self.argv = {}
        self.lost_digit = False
        self.test_hooks = False
        self.drafts = {}
        self.writes = []
        self.delay_reads = {}
        self.snapshot_at = []
        self.snapshot_delay = 0
        self.snapshot_delays = []
        self.input_delay = 0
        self.usage = []
        self.read_at = []
        self.attempt_times = []
        self.monitor = self.deny_watch = self.silent = False
        self.vanish = None
        self.vanish = None
        self.large = {}
        self.slow_tid = None
        self.hold_detail = False
        self.pause_read = None
        self.slow_entered = threading.Event()
        self.slow_allow = threading.Event()

    def handle_error(self, request, client_address):
        self.errors.append(sys.exc_info()[1])

    def event(self, kind="pane.agent_status_changed", tid=TID):
        for sock in self.subscriptions.copy():
            try:
                sock.sendall(line(dict(event=kind, data=dict(pane_id=self.panes.get(tid, {}).get("pane_id")))))
            except OSError:
                pass

    def change(self, tid=TID, status="blocked", text="approve:1", notify=True):
        for agent in self.agents:
            if agent.get("pane_id") == self.panes[tid]["pane_id"] and "agent_status" in agent:
                agent["agent_status"] = status
        self.panes[tid]["agent_status"] = status
        self.screens[tid] = text
        if notify:
            self.event(tid=tid)

    def reply(self, method, params):
        if self.timeline:
            self.timeline.advance()
        if method == "test.claim":
            self.entered.set()
            self.allow.wait(3)
            if getattr(self, "slow_claim", False):
                time.sleep(.26)
            return {}
        if method == "test.detail":
            if self.hold_detail:
                self.entered.set()
                self.allow.wait(2)
            return {}
        if method == "test.account":
            return dict(usage=self.usage)
        if method == "session.snapshot":
            self.snapshot_at.append(clock())
            delay = self.snapshot_delays.pop(0) if self.snapshot_delays else self.snapshot_delay
            if delay:
                time.sleep(delay)
            if self.hold_snapshot:
                self.entered.set()
                self.allow.wait(4)
            return dict(snapshot=dict(panes=list(self.panes.values()), agents=self.agents, tabs=self.tabs,
                                      workspaces=[], focused_workspace_id=self.workspace))
        if method == "test.open":
            self.opens.append((params["tid"], clock()))
            known = self.generations.setdefault(params["tid"], [])
            old = list(known)
            known.append(params["gen"])
            return dict(reason=self.unavailable.get(params["tid"]), titles=self.title_method, previous=old)
        if method == "test.crew":
            self.crew_calls.append((clock(), params))
            op = params["op"]
            data = self.crew
            if op == self.crew_block:
                self.crew_entered.set()
                self.crew_allow.wait(4)
            if op == self.crew_fail:
                return dict(fail=True)
            if op == "poll":
                return data
            if op == "detail":
                return dict(log=[dict(at=123, kind="message", text=params["worker"])], report=None)
            return {}
        if method == "test.feed":
            if params["tid"] == self.slow_tid and params.get("background"):
                self.slow_entered.set()
                self.slow_allow.wait(2)
            if self.slow and params.get("snapshot"):
                self.feed_begin.set()
                time.sleep(2)
            if self.peek_delay and params.get("limit") == 30:
                self.peek_reads.append(params["tid"])
                self.peek_begin.set()
                time.sleep(self.peek_delay)
            return dict(items=self.items[params["tid"]], title=self.titles.get(params["tid"]),
                        turn=self.turns.get(params["tid"], "working"), large=self.large.get(params["tid"]))
        if method == "test.control":
            self.control.append(params)
            return dict(flood=self.flood, silent=self.silent)
        pid = params.get("pane_id", params.get("target"))
        tid = next((key for key, p in self.panes.items() if p["pane_id"] == pid), None)
        if method == "pane.read":
            assert params["format"] == "ansi" and params["lines"] > 0
            if tid is None:
                return dict(error=dict(code="pane_not_found"))
            text = self.screens[tid]
            self.read_at.append((tid, clock()))
            if self.pause_read == tid:
                self.pause_read = None
                self.slow_entered.set()
                self.slow_allow.wait(2)
            if tid in self.delay_reads:
                time.sleep(self.delay_reads[tid])
            source = params["source"]
            self.sources.append(source)
            if source == "visible" and self.panes[tid]["scroll"]["offset_from_bottom"]:
                text = "old history"
            elif source not in ("visible", "detection"):
                text = self.history + text
            elif tid == TID:
                self.reads.append(text)
                if self.next_dialog:
                    self.screens[tid], self.next_dialog = self.next_dialog, None
            elif tid == NEW and self.start_dialog:
                self.screens[tid], self.start_dialog = self.start_dialog, None
            if tid == NEW and self.timeline:
                text = self.timeline.read(text)
            elif text in ("ready", "working", "running", "busy", "done") and self.panes[tid].get("agent"):
                if getattr(self, "real_worker", False) and self.panes[tid]["agent"] == "claude":
                    line = "─" * 64
                    text = f"{line}\n❯ {self.drafts.get(tid, '')}\x1b[7m \x1b[0m\n{line}\n  ? for shortcuts"
                elif tid in self.drafts:
                    text = "draft:" + json.dumps(self.drafts[tid])
            return dict(read=dict(text=self.ansi_prefix + text, pane_id=pid, truncated=(self.bad_detection if source == "detection"
                                                                         else self.truncated),
                                  source=params["source"], format="ansi", revision=0))
        if method == "pane.process_info":
            if tid is None:
                return dict(error=dict(code="pane_not_found"))
            if tid == TID and self.pause_foreground:
                self.pause_foreground -= 1
                if not self.pause_foreground:
                    self.entered.set()
                    self.allow.wait(2)
            if self.slow:
                self.scan_begin.set()
                time.sleep(2)
            name = self.foreground.get(tid, self.panes[tid]["agent"])
            return dict(process_info=dict(pane_id=pid, foreground_process_group_id=self.groups.get(tid, 333 if name else 222),
                                          shell_pid=222, foreground_processes=[*({"pid": 332, "name": "node", "argv": ["node", "/a/index.mjs"]},)
                                                                               * (tid in self.argv),
                                                                               dict(pid=333, name=name, argv=self.argv.get(tid, []))]))
        if self.fail:
            return dict(error=dict(code=self.fail))
        assert method in ("agent.prompt", "pane.send_text", "pane.send_keys", "tab.create", "workspace.create", "pane.focus",
                          "agent.start", "pane.rename", "pane.close")
        if method == "agent.start":
            self.attempts.append((clock(), params))
            if len(self.attempts) <= self.start_busy:
                return dict(error=dict(code="agent_pane_busy"))
        self.effects.append((method, params, clock()))
        if self.hold_launch == method:
            self.entered.set()
            self.allow.wait(5)
        if tid:
            self.writes.append((tid, self.screens[tid], self.panes[tid]["agent"], method, params))
        if self.input_delay and method == "pane.send_text":
            time.sleep(self.input_delay)
            return {}
        if self.lost_digit and params.get("text") == "1":
            return None
        if getattr(self, "repaints", None) and tid == TID:
            key, screen = self.repaints.pop(0)
            assert params.get("keys", params.get("text")) == key
            shared = Path(self.server_address).parent / ".config/herdr/link-shared"
            record, = shared.glob("*/*.prompt")
            # Only Enter is a claim. The other writes happen under the
            # same terminal lock and must leave the question unclaimed.
            assert bool(json.loads(record.read_bytes()).get("answeredAt")) == (key == ["enter"])
            if self.hold_key:
                self.entered.set()
                self.allow.wait(3)
            self.change(text=screen)
            return {}
        if method == "agent.prompt":
            if self.auto_record:
                self.items[tid].append(dict(kind="user", text=params["text"], at=stamp(),
                                            id="msg" + str(len(self.items[tid]) + 1)))
            if self.stall:
                self.entered.set()
                self.allow.wait(6)
            if self.block:
                return None
        if (method == "pane.send_text" and params["text"].startswith("\x1b[200~")
                and not self.screens[tid].startswith("approve:")):
            self.drafts[tid] = params["text"][6:-6]
            if self.stall:
                self.entered.set()
                self.allow.wait(6)
            if self.block:
                return None
        if method == "pane.send_keys":
            if tid == NEW and self.timeline and self.timeline.key(params["keys"]):
                return {}
            if tid == NEW and self.trust_moved and params["keys"] == ["down"]:
                self.change(NEW, "blocked", self.trust_moved)
                return {}
            if params["keys"] == ["enter"] and tid in self.drafts:
                draft = self.drafts.pop(tid)
                if self.auto_record:
                    self.items[tid].append(dict(kind="user", text=draft, at=stamp(),
                                                id="msg" + str(len(self.items[tid]) + 1)))
                return {}
            if params["keys"] == ["space"] and self.screens[tid].startswith("approve:select:"):
                self.change(tid, text=self.screens[tid] + ("wrong" if self.behavior == "wrong_tick" else "x"))
                return {}
            if self.hold_key:
                self.entered.set()
                self.allow.wait(6)
            if self.screens[tid] == "aside" and self.behavior in ("aside_moved", "aside_stuck"):
                self.change(tid, "working", "subagent" if self.behavior == "aside_moved" else "aside still")
                return {}
            if self.screens[tid] == "aside" and params["keys"] == ["esc"]:
                # The first Esc only leaves the list below the editor.
                self.change(tid, *(("idle", "done") if self.behavior == "aside_done" else ("working", "running")))
                return {}
            if self.behavior == "aside" and params["keys"] == ["esc"]:
                self.change(tid, "idle", "done")
                return {}
            if self.behavior == "interrupted" and params["keys"] == ["down"]:
                self.change(tid, "idle", "ready")
                threading.Timer(.12, lambda: self.change(tid, text="approve:1:2")).start()
            elif self.behavior == "changed":
                self.change(tid, text="approve:other")
            elif self.behavior == "repaint" and params["keys"] == ["down"]:
                threading.Timer(.12, lambda: self.change(tid, text="approve:1:2")).start()
            elif self.behavior == "repaint":
                assert self.screens[tid] == "approve:1:2"
                self.change(tid, "idle", "done")
            elif self.behavior == "dismiss":
                self.change(tid, "idle", "done")
        if method == "pane.send_text" and params["text"] in ("y", "1") and self.behavior == "dismiss":
            self.change(tid, "idle", "done")
        elif method == "pane.send_text" and self.screens[tid].startswith("approve:"):
            draft = params["text"].removeprefix("\x1b[200~").removesuffix("\x1b[201~")
            self.screens[tid] = self.screens[tid].removesuffix(":") + ":" + (
                draft if self.behavior != "partial" else "unfinished")
        if method in ("tab.create", "workspace.create"):
            self.panes[NEW] = pane(NEW, None)
            self.panes[NEW]["cwd"] = params["cwd"]
            self.screens[NEW] = "$"
            self.items[NEW] = []
            if self.hold_launch == "tab.reply":
                self.event("pane.created", NEW)
                self.entered.set()
                self.allow.wait(3)
            return dict(root_pane=self.panes[NEW])
        if method == "agent.start":
            assert tid == NEW and "text" not in params
            self.screens[NEW] = self.start_screen
            self.panes[NEW] = dict(pane(NEW, params["kind"], self.start_status), cwd=self.panes[NEW]["cwd"])
            self.panes[NEW]["launch_pending"] = self.start_pending
            self.agents.append(dict(pane_id=pid, name=getattr(self, "start_name", params["name"])))
            if self.late_ref:
                self.panes[NEW]["agent_session"] = None
            if self.timeline:
                self.timeline.start()
            self.event("pane.agent_detected")
            if self.start_error:
                return dict(error=dict(code=self.start_error))
            return dict(agent=self.panes[NEW])
        if method == "pane.rename":
            self.panes[tid]["label"] = params["label"]
        if method == "pane.close" and self.behavior != "stays":
            del self.panes[tid]
            self.event("pane.closed", tid)
            if self.behavior == "lost":
                return None
        return dict(type="ok")


def eventually(test, timeout=10):  # A busy Mac needs longer than two seconds now and then.
    until = clock() + timeout
    while clock() < until:
        if test():
            return
        time.sleep(.005)
    raise AssertionError("condition timed out")


class Phone:
    def __init__(self, base, server, state="state"):
        self.state = state
        self.recipients = {}
        self.base, self.server = base, server
        self.conn = 0
        self.process = None
        self.counter = 0
        self.start()

    def start(self):
        self.queue = queue.Queue()
        self.frames = 0
        self.received = []
        self.cards = {}
        self.start_time = clock()
        env = dict(HOME=str(self.base), PATH="/usr/bin:/bin", LANG="en_US.UTF-8",
                   HERDR_SOCKET_PATH=self.server.server_address, HERDR_BIN=str(self.base / "cli"),
                   HERDR_LINK_CODEX=str(self.base / "codex"),   # there only when a test writes it
                   HERDR_LINK_CLAUDE=str(self.base / "claude"),
                   HERDR_LINK_CODEX_DIR=str(self.base / "codex-link"),
                   HERDR_LINK_CODEX_SERVER=str(self.base / "shared.sock"),
                   HERDR_LINK_TEST_TMP=str(self.base.parent),
                   HERDR_LINK_STATE=str(self.base / self.state),
                   HERDR_LINK_CODEX_ROOTS=str(self.base / ".custom"))
        self.drain = threading.Event()
        self.drain.set()
        if self.server.monitor:
            env["TEST_MONITOR"] = "1"
        if self.server.test_hooks:
            env["TEST_HOOKS"] = "1"
        if getattr(self.server, "anywhere", False):
            env["TEST_ANYWHERE"] = "1"  # folders below the temporary one count as usual ones
        if self.server.crew_missing:
            env["FAKE_NO_CREW"] = "1"
        if self.server.custom_fugato:
            env["HERDR_LINK_FUGATO"] = os.pathsep.join(("~/custom", str(self.base / "second")))
        if self.server.codex_host:
            env["TEST_CODEX_HOST"] = self.server.codex_host
        mode = "--real-worker" if getattr(self.server, "real_worker", False) else "--worker"
        entry = [__file__, mode]
        self.process = subprocess.Popen([sys.executable, "-I", "-B", *entry],
                                        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        return self.open()

    def read(self):
        for raw in self.process.stdout:
            self.drain.wait()
            assert len(raw) <= 2 * 1024 * 1024 + 1
            msg = json.loads(raw)
            if msg["type"] == "term.frame":
                self.frames += 1
                if not msg["full"]:
                    continue
            self.queue.put((clock(), msg))
        self.queue.put((clock(), None))

    def finish(self, kill=False, terminate=False):
        self.drain.set()
        self.server.crew_allow.set()
        if kill:
            self.process.kill()
        elif terminate:
            self.process.terminate()
        else:
            self.process.stdin.close()
        if not terminate:
            self.server.allow.set()
        try:
            code = self.process.wait(6)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise
        finally:
            self.server.allow.set()
        self.reader.join(2)
        err = self.process.stderr.read()
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            stream.close()
        assert code == (-9 if kill else 0), (code, err[:500])
        assert not err, err[:500]

    def raw(self, data):
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def send(self, kind, /, **params):
        if kind.startswith("term."):
            params.setdefault("view", 1)
        self.raw(line(dict(type=kind, conn=self.conn, **params)))

    def get(self, kind, test=lambda m: True, timeout=3):
        until = clock() + timeout
        while clock() < until:
            try:
                when, msg = self.queue.get(timeout=max(0, until-clock()))
            except queue.Empty:
                break
            if msg is None:
                raise AssertionError(("worker exited", self.process.stderr.read()[:500]))
            if msg["conn"] != self.conn:
                continue
            self.received.append((when, msg))
            if msg["type"] == "inbox":
                self.cards = {c["id"]: c for c in msg["sessions"]}
            if msg["type"] == kind and test(msg):
                self.last_time = when
                return msg
        raise AssertionError(("timeout", kind, [m["type"] for _, m in self.received[-10:]]))

    def open(self):
        self.conn += 1
        self.send("conn.open", resumed=self.conn > 1, route="direct", rtt=38)
        welcome = self.get("welcome")
        self.epoch = welcome["epoch"]
        self.features = welcome["features"]
        if self.server.snapshot_delay or self.server.deny_watch:
            self.ping()
        box = self.get("inbox")
        assert box["route"] == "direct" and box["rtt"] == 38
        return box

    def wait_card(self, tid=TID, **fields):
        def matches(_):
            return tid in self.cards and all(self.cards[tid].get(k) == v for k, v in fields.items())
        if not matches(None):
            self.get("inbox", matches)
        return self.cards[tid]

    def prompt(self, fp="1"):
        def matches(_):
            return self.cards.get(TID, {}).get("prompt", {}).get("fp") == fp
        if not matches(None):
            self.get("inbox", matches)
        return self.cards[TID]["prompt"]

    def issue(self, kind, /, **params):
        self.counter += 1
        n = params.setdefault("nonce", f"nonce_{self.counter:04}")
        if kind not in ("launch", "look.set"):
            params.setdefault("id", TID)
        if kind == "send":
            tid = params["id"]
            card = self.cards.get(tid, {})
            agent, key = self.recipients.setdefault(n, (card.get("agent", {OTHER: "claude", SHELL: "shell"}
                                                                    .get(tid, "codex")),
                                                         card.get("key", "fresh")))
            params.setdefault("agent", agent)
            params.setdefault("key", key)
            params.setdefault("mode", "submit")
            params.setdefault("madeAt", stamp())
        if kind == "close":
            card = self.cards.get(params["id"], {})
            params = dict(dict(agent=card.get("agent"), key=card.get("key"), working=False), **params)
        self.send(kind, **params)
        return n

    def outcome(self, key, status="delivered", code="", timeout=3):
        msg = self.get("result", lambda m: m["nonce"] == key, timeout)
        if status != "pending" and (msg["status"], msg["code"]) == ("pending", "waiting"):
            assert msg["message"] and msg["id"]
            # At most 6.5 seconds of the pre-paste wait remain. The
            # next result must be final, with no second waiting notice.
            msg = self.get("result", lambda m: m["nonce"] == key, timeout=7)
        assert (msg["status"], msg["code"]) == (status, code), (msg["status"], msg["code"])
        if status not in ("delivered", "pending"):
            assert msg["message"]
        return msg

    def act(self, kind, /, status="delivered", code="", **params):
        return self.outcome(self.issue(kind, **params), status, code)

    def ping(self, limit=.05):
        start = clock()
        self.send("ping", t=1234)
        self.get("pong", lambda m: m["t"] == 1234)
        delay = self.last_time - start
        assert delay < limit, delay
        return delay


@contextmanager
def scratch():
    # Keep the path short enough for Darwin's Unix sockets.
    with tempfile.TemporaryDirectory(prefix="hl-worker-", dir="/tmp") as root:
        yield Path(root).resolve()


@contextmanager
def fixture(**flags):
    with scratch() as root:
        base = Path(root)
        cli = base / "cli"
        cli.write_text('#!/bin/sh\nexec "' + sys.executable + '" -I -B "' + str(Path(__file__).resolve()) +
                       '" --controller "$@"\n')
        cli.chmod(0o700)
        claude = base / "claude"
        claude.write_text("#!/bin/sh\n[ \"$*\" = --version ] && printf '%s\\n' '2.1.353'\n")
        claude.chmod(0o700)
        with Server(base / "h") as server:
            for key, value in flags.items():
                setattr(server, key, value)
            thread = threading.Thread(target=server.serve_forever, args=(.025,), daemon=True)
            thread.start()
            phone = None
            try:
                phone = Phone(base, server)
                yield phone, server
            finally:
                if phone and not phone.process.returncode:
                    phone.finish()
                server.shutdown()
                thread.join(2)
                assert not server.errors, server.errors


def reconnect():
    with fixture() as (phone, server):
        phone.wait_card(feed="ready", preview="Hello")
        phone.send("hello", client="ios-2", open=dict(id=TID))
        batch = phone.get("feed.snapshot")
        assert batch["items"][-1]["id"] == "msg1"
        ref = dict(id=TID, gen=batch["gen"], cursor=batch["cursor"])
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        assert phone.get("term.frame")["full"]
        epoch = phone.epoch
        phone.send("conn.close")
        start = clock()
        box = phone.open()
        latency = phone.last_time - start
        assert latency < .03 and box["sessions"] and phone.epoch == epoch, latency
        eventually(lambda: any(x["action"] == "release" for x in server.control), .5)
        phone.send("hello", client="ios-2", open=ref)
        assert phone.get("feed.delta")["items"] == []
        phone.send("feed.close", id=TID)
        server.items[TID].append(dict(kind="assistant", id="msg2", text="more"))
        phone.send("feed.open", **ref)
        assert [i["id"] for i in phone.get("feed.delta")["items"]] == ["msg2"]
        phone.send("feed.open", id=TID, gen=ref["gen"], cursor="invalid")
        assert phone.get("feed.snapshot")["gen"] != ref["gen"]
        return f"warm welcome + inbox {latency * 1000:.1f} ms"


def latency():
    with fixture(slow=True, flood=True) as (phone, server):
        phone.send("feed.open", id=TID)
        phone.send("term.open", id=SHELL, cols=48, rows=30)
        phone.get("term.ready")
        assert server.scan_begin.wait(1) and server.feed_begin.wait(1)
        eventually(lambda: phone.frames > 100)
        count = phone.frames
        times = [phone.ping() for _ in range(15)]
        assert phone.frames > count and clock() - phone.start_time < 2
        phone.send("term.close", id=SHELL)
        phone.get("term.closed")
        eventually(lambda: server.control[-1]["action"] == "release", .5)
        return f"max ping {max(times)*1000:.1f} ms, {phone.frames} frames"


def ledger():
    with fixture() as (phone, server):
        secret = "sample-private-body-" + secrets.token_hex(12)
        params = dict(id=TID, text=secret, madeAt=stamp(), nonce="reserved_1")
        server.stall = True
        phone.issue("send", **params)
        assert server.entered.wait(2)
        phone.issue("send", **params)
        phone.outcome(params["nonce"], "pending")
        phone.ping()
        server.allow.set()
        first = phone.outcome(params["nonce"])
        assert first == phone.act("send", extra=123, **params)
        phone.act("send", "rejected", "mismatch", **dict(params, text="different"))
        phone.send("outcome", nonces=[params["nonce"], "missing_1"])
        assert phone.outcome(params["nonce"]) == first
        phone.outcome("missing_1", "rejected", "gone")
        assert len(server.effects) == 2
        root = phone.base / "state"
        assert root.stat().st_mode & 0o777 == 0o700
        for file in (root / "ledger.key", root / "ledger.db"):
            assert file.stat().st_mode & 0o777 == 0o600
            assert secret.encode() not in file.read_bytes()
        assert not (root / "ledger.db-wal").exists()
        phone.finish()
        phone.start()
        assert dict(first, conn=phone.conn) == phone.act("send", **params)
        assert len(server.effects) == 2
        server.block = True
        request = dict(text=secret, madeAt=stamp(), nonce="uncertain1")
        phone.act("send", "unknown", "unavailable", **request)
        phone.act("send", "unknown", "unavailable", **request)
        assert len(server.effects) == 3


def crash():
    with fixture(stall=True) as (phone, server):
        request = dict(text="never persist this phrase", nonce="kill_test", madeAt=stamp())
        phone.issue("send", **request)
        assert server.entered.wait(2)
        db = phone.base / "state/ledger.db"
        with sqlite3.connect(db) as check:
            assert check.execute("select status from actions").fetchone() == ("reserved",)
            assert check.execute("pragma journal_mode").fetchone() == ("delete",)
        check.close()
        epoch = phone.epoch
        phone.finish(kill=True)
        server.stall = False
        phone.start()
        assert epoch != phone.epoch
        phone.send("outcome", nonces=["kill_test"])
        phone.outcome("kill_test", "unknown", "unavailable")
        phone.act("send", "unknown", "unavailable", **request)
        assert len(server.effects) == 1 and request["text"].encode() not in db.read_bytes()


def ordering():
    with fixture(stall=True) as (phone, server):
        first = phone.issue("send", text="first")
        assert server.entered.wait(1)
        queued = dict(text="second", nonce="queued_send", madeAt=stamp())
        second = phone.issue("send", **queued)
        rename = phone.issue("rename", title="after disconnect")
        stop = phone.issue("stop")
        launch = phone.issue("launch", ref=TID, kind="shell")
        reply = phone.issue("answer", prompt="old", fp="old", option="yes")
        phone.act("rename", id=OTHER, title="separate")
        phone.ping()
        assert [m for m, _, _ in server.effects] == ["pane.send_text", "pane.rename"]
        phone.send("conn.close")
        phone.open()
        server.allow.set()
        wait_recorded(phone, [first, second, rename, stop, launch, reply])
        phone.send("outcome", nonces=[first, second, rename, stop, launch, reply])
        phone.outcome(first)
        sent = phone.outcome(second)
        phone.outcome(rename)
        phone.outcome(stop, "rejected", "offline")
        phone.outcome(launch, "rejected", "offline")
        phone.outcome(reply, "rejected", "prompt_changed")
        assert sent == phone.act("send", **queued)
        assert [m for m, _, _ in server.effects] == ["pane.send_text", "pane.rename",
                                                     "pane.send_keys", "pane.send_text",
                                                     "pane.send_keys", "pane.rename"]
        assert server.effects[3][1]["text"] == "\x1b[200~second\x1b[201~"
        assert server.panes[TID]["label"] == "after disconnect"


def wait_recorded(phone, keys, status=None):
    with sqlite3.connect(phone.base / "state/ledger.db") as db:
        def recorded():
            rows = dict(db.execute("SELECT nonce,status FROM actions"))
            return all(rows.get(k) == status if status else k in rows and rows[k] != "reserved"
                       for k in keys)
        eventually(recorded)
    db.close()


def immediate_close():
    with fixture(stall=True) as (phone, server):
        request = dict(type="send", conn=phone.conn, id=TID, mode="submit", nonce="quick_lock",
                       agent="codex", key=phone.cards[TID]["key"], text="arrive after lock", madeAt=stamp())
        phone.raw(line(request) + line(dict(type="conn.close", conn=phone.conn)))
        phone.open()
        phone.raw(line(dict(request, conn=phone.conn)))
        phone.outcome(request["nonce"], "pending")
        server.allow.set()
        phone.outcome(request["nonce"])
        assert [m for m, _, _ in server.effects] == ["pane.send_text", "pane.send_keys"]


def close_in_resolve():
    with fixture() as (phone, server):
        phone.wait_card(feed="ready")
        server.hold_snapshot = True
        request = dict(text="during resolve", nonce="resolve_1", madeAt=stamp())
        phone.issue("send", **request)
        assert server.entered.wait(1)
        wait_recorded(phone, [request["nonce"]], "reserved")
        phone.send("conn.close")
        phone.open()
        assert not server.effects
        phone.act("send", "pending", **request)
        server.allow.set()
        phone.outcome(request["nonce"])
        assert [m for m, _, _ in server.effects] == ["pane.send_text", "pane.send_keys"]


def close_after_paste():
    with fixture() as (phone, server):
        request = dict(id=SHELL, text="echo once", nonce="shell_01", madeAt=stamp())
        phone.issue("send", **request)
        eventually(lambda: bool(server.effects))
        phone.send("conn.close")
        phone.open()
        assert [m for m, _, _ in server.effects] == ["pane.send_text"]
        phone.act("send", "pending", **request)
        phone.outcome(request["nonce"])
        assert [m for m, _, _ in server.effects] == ["pane.send_text", "pane.send_keys"]
        assert server.effects[0][1]["text"] == "\x1b[200~echo once\x1b[201~"
        assert server.effects[1][1]["keys"] == ["enter"]
        assert server.effects[1][2] - server.effects[0][2] >= .04


def terminate_reserved():
    with fixture() as (phone, server):
        phone.wait_card(feed="ready")
        server.hold_snapshot = True
        request = dict(text="interrupted", nonce="terminate_1", madeAt=stamp())
        phone.issue("send", **request)
        assert server.entered.wait(1)
        wait_recorded(phone, [request["nonce"]], "reserved")
        phone.finish(terminate=True)
        wait_recorded(phone, [request["nonce"]], "reserved")
        server.hold_snapshot = False
        phone.start()
        phone.send("outcome", nonces=[request["nonce"]])
        phone.outcome(request["nonce"], "unknown", "unavailable")
        phone.act("send", "unknown", "unavailable", **request)
        assert not server.effects


def shell_redraw():
    with fixture(stall=True) as (phone, server):
        server.screens[SHELL] = " \n "
        start = clock()
        key = phone.issue("send", id=SHELL, text="echo once")
        time.sleep(.7)
        assert not server.effects
        server.screens[SHELL] = "$"
        assert server.entered.wait(.4)
        server.screens[SHELL] = ""
        pasted = clock()
        server.allow.set()
        phone.ping()
        time.sleep(.7)
        assert len(server.effects) == 1
        server.screens[SHELL] = "$ echo once"
        phone.outcome(key)
        paste, enter = server.effects
        assert paste[0] == "pane.send_text" and paste[1]["text"] == "\x1b[200~echo once\x1b[201~"
        assert enter[0] == "pane.send_keys" and enter[1]["keys"] == ["enter"]
        assert .7 <= paste[2] - start < 1.1 and .7 <= enter[2] - pasted < 1.1
        return f"paste after {paste[2]-start:.2f}s, Enter after {enter[2]-pasted:.2f}s"


def blank_timeout():
    with fixture() as (phone, server):
        server.screens[SHELL] = ""
        start = clock()
        key = phone.issue("send", id=SHELL, text="never")
        assert phone.outcome(key, "pending", "waiting")["message"]
        assert 1.49 <= clock() - start < 1.9
        msg = phone.outcome(key, "rejected", "unavailable", timeout=7)
        elapsed = clock() - start
        assert 7.98 <= elapsed < 8.4 and "底部" in msg["message"]
        assert not server.effects
        return f"rejected after {elapsed:.2f}s"


def redraw_checks():
    with fixture() as (phone, server):
        server.change(status="working", text="running")
        phone.wait_card(state="working")
        server.truncated = server.bad_detection = True
        key = phone.issue("stop")
        time.sleep(.7)
        assert not server.effects
        server.truncated = server.bad_detection = False
        phone.outcome(key)
        assert len(server.effects) == 1 and server.effects[0][1]["keys"] == ["esc"]

    with fixture() as (phone, server):
        server.screens[SHELL] = ""
        key = phone.issue("send", id=SHELL, text="wrong target")
        eventually(lambda: sum(t == SHELL for t,_ in server.read_at) >= 2)
        server.panes[SHELL] = pane(SHELL, "claude")
        phone.outcome(key, "rejected", "changed", timeout=.5)
        assert not server.effects

    with fixture() as (phone, server):
        key = phone.issue("send", text="draft")
        eventually(lambda: TID in server.drafts)
        server.screens[TID] = ""
        time.sleep(.5)
        server.screens[TID] = "approve:unexpected"
        phone.outcome(key, "unknown", "prompt_pending", timeout=.5)
        assert len(server.effects) == 1 and server.effects[0][0] == "pane.send_text"


def picker_redraw():
    with fixture() as (phone, server):
        server.change(status="blocked", text="picker:partial")
        key = phone.issue("send", text="once")
        time.sleep(.35)
        assert not server.effects
        server.change(status="idle", text="ready")
        eventually(lambda: TID in server.drafts)
        server.screens[TID] = "picker:partial"
        time.sleep(.55)
        assert len(server.effects) == 1
        server.screens[TID] = "ready"
        # After the paste even a dialog without buttons owns the keys.
        phone.outcome(key, "unknown", "prompt_pending")
        assert not [item for item in server.items[TID] if item["kind"] == "user"]
        assert server.drafts.pop(TID) == "once"
        server.change(status="working", text="running")
        phone.wait_card(state="working")
        server.screens[TID] = "picker:partial"
        key = phone.issue("stop")
        time.sleep(.35)
        assert len(server.effects) == 1
        server.screens[TID] = "running"
        phone.outcome(key)
        assert [p["keys"] for m,p,_ in server.effects if m == "pane.send_keys"] == [["esc"]]


def vanished_pane():
    with fixture() as (phone, server):
        phone.wait_card(state="idle")
        extra = pane("term_short", "claude", "idle")
        server.panes["term_short"] = extra
        server.vanish = extra["pane_id"]
        server.event("pane.created")
        eventually(lambda: "term_short" not in server.panes)
        time.sleep(.5)
        server.change(status="working", text="busy")
        phone.wait_card(state="working")
        assert "term_short" not in phone.cards


def aside_stop():
    for behavior, count in (("aside", 2), ("aside_done", 1)):
        with fixture(behavior=behavior) as (phone, server):
            server.change(status="working", text="aside")
            phone.wait_card(state="working")
            phone.act("stop")
            assert [p["keys"] for m, p, _ in server.effects if m == "pane.send_keys"] == [["esc"]] * count, server.effects


def simultaneous_stop():
    with pair(behavior="stay") as (phone, desk, server):
        server.change(status="working", text="running")
        turn = max(client.wait_card(state="working")["stateAt"] for client in (phone, desk))
        first = phone.issue("stop", turnAt=turn, nonce="phone_stop")
        second = desk.issue("stop", turnAt=turn, nonce="desk_stop")
        eventually(lambda: server.effects)
        # Confirmation owns the turn, not the terminal.
        another = phone.issue("rename", title="not waiting for confirmation")
        eventually(lambda: any(m == "pane.rename" for m, _, _ in server.effects), .5)
        time.sleep(.18)
        server.change(status="idle", text="done")
        own = {r["nonce"]: r for r in (phone.get("result"), phone.get("result"))}
        assert own[another]["status"] == "delivered"
        replies = [own[first], desk.get("result", lambda m: m["nonce"] == second)]
        assert [p["keys"] for m, p, _ in server.effects if m == "pane.send_keys"] == [["esc"]], server.effects
        assert sorted(r["status"] for r in replies) == ["delivered", "rejected"]
        assert next(r["code"] for r in replies if r["status"] == "rejected") in ("busy", "not_running")
        # If the desk won, the phone can still have the first working
        # card cached, with the idle transition waiting behind its results.
        phone.wait_card(state="idle")
        server.behavior = "dismiss"
        server.change(status="working", text="running")
        following = phone.wait_card(state="working")["stateAt"]
        assert following > turn
        phone.act("stop", turnAt=following)
        assert len(server.effects) == 3


def close_session():
    def closed(server):
        return [p["pane_id"] for m, p, _ in server.effects if m == "pane.close"]

    from trust_screens import trust_screen
    with fixture(real_worker=True) as (phone, server):
        phone.wait_card(state="idle")
        server.change(status="idle", text=trust_screen("codex"))
        assert phone.wait_card(state="needs_you")["prompt"]
        phone.act("close", "rejected", "busy")
        assert not closed(server)
    with fixture() as (phone, server):
        phone.wait_card(state="idle")
        server.screens[TID] = "repainting"
        server.reads.clear()
        n = phone.issue("close")
        eventually(lambda: len(server.reads) >= 2)
        assert not closed(server)
        server.screens[TID] = "ready"
        phone.outcome(n)
        assert len(closed(server)) == 1
    with fixture() as (phone, server):
        phone.wait_card(state="idle")
        server.pause_read = TID
        n = phone.issue("close")
        assert server.slow_entered.wait(1)
        server.change(status="working", text="running", notify=False)
        server.slow_allow.set()
        phone.outcome(n, "rejected", "busy")
        assert not closed(server)

    with fixture() as (phone, server):
        phone.wait_card(OTHER, state="idle")
        phone.send("feed.open", id=OTHER)
        phone.get("feed.snapshot")
        place, key = server.panes[OTHER]["pane_id"], phone.cards[OTHER]["key"]
        done = phone.act("close", id=OTHER)
        assert done["id"] == OTHER and closed(server) == [place]
        phone.get("inbox", lambda m: OTHER not in {c["id"] for c in m["sessions"]})
        # A repeated request only returns the record. A new one finds nothing.
        phone.act("close", id=OTHER, nonce=done["nonce"], agent="claude", key=key)
        phone.act("close", "rejected", "gone", id=OTHER, agent="claude", key=key)
        assert len(closed(server)) == 1

        # Confirmed at rest, at work by now: the turn goes on.
        server.change(status="working", text="running")
        phone.wait_card(state="working")
        no = phone.act("close", "rejected", "busy")
        assert "没有关闭" in no["message"]
        server.change(status="blocked", text="approve:1")
        phone.wait_card(state="needs_you")
        phone.act("close", "rejected", "busy")
        # Another program, and another conversation, than the confirmed one.
        no = phone.act("close", "rejected", "changed", agent="claude", working=True)
        assert "没有关闭" in no["message"]
        phone.act("close", "rejected", "changed", key="another", working=True)
        for bad in (dict(working=1), dict(agent="vim"), dict(key="")):
            phone.act("close", "rejected", "invalid", **bad)
        assert len(closed(server)) == 1 and TID in server.panes
        phone.act("close", working=True)
        phone.act("close", id=SHELL, working=True)
        assert len(closed(server)) == 3 and not server.panes
    with fixture(behavior="lost") as (phone, server):
        phone.wait_card(state="idle")
        phone.act("close")
        assert TID not in server.panes and len(closed(server)) == 1
    with fixture(behavior="stays") as (phone, server):
        phone.wait_card(state="idle")
        phone.outcome(phone.issue("close"), "unknown", "unavailable", timeout=6)
        assert len(closed(server)) == 1
    with fixture(fail="denied") as (phone, server):
        phone.wait_card(state="idle")
        no = phone.outcome(phone.issue("close"), "rejected", "unavailable", timeout=6)
        assert "没有关闭" in no["message"] and TID in server.panes


def other_editor():
    """A sub-agent is open in the terminal, before or after the first Esc."""
    with fixture() as (phone, server):
        server.change(status="working", text="subagent")
        phone.wait_card(state="working")
        phone.act("stop", "rejected", "unavailable")
        assert not server.effects
    for behavior in ("aside_moved", "aside_stuck"):
        with fixture(behavior=behavior) as (phone, server):
            server.change(status="working", text="aside")
            phone.wait_card(state="working")
            # One Esc was written, so nobody may say that nothing happened.
            phone.act("stop", "unknown", "unavailable")
            assert [p["keys"] for m, p, _ in server.effects] == [["esc"]]


def addressed_paste():
    with fixture() as (phone, server):
        card = phone.wait_card(state="idle")
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        phone.send("term.text", id=TID, n=1, text="one", agent=card["agent"], to=card["key"])
        assert not phone.get("term.echo").get("dropped")
        phone.send("term.text", id=TID, n=2, text="two", agent="shell", to=card["key"])
        phone.send("term.key", id=TID, n=3, key="enter", agent=card["agent"], to="0" * 64)
        assert [phone.get("term.echo").get("dropped") for _ in range(2)] == [True, True]
        phone.send("term.text", id=TID, n=4, text="three")
        assert not phone.get("term.echo").get("dropped")
        assert [p["text"] for m, p, _ in server.effects if m == "pane.send_text"] == ["one", "three"]


def odd_editor():
    """An editor with an unknown status takes no text, but it asks nothing either."""
    with fixture() as (phone, server):
        for status in ("idle", "done", "working"):
            server.change(status="idle", text="ready")
            phone.wait_card(state="idle")
            server.change(status=status, text="picker:odd")
            if status != "idle":
                phone.wait_card(state=status)
            time.sleep(.2)
            assert phone.cards[TID]["state"] == status
            phone.act("send", "rejected", "unavailable", text="question")
        server.change(status="blocked", text="picker:odd")
        assert "prompt" not in phone.wait_card(state="needs_you")
        assert not server.effects


def scrolled_send():
    sample = json.loads((HERE / "prompt_screens/real/codex-cmd.json").read_bytes())
    old = sample["ansi"]
    with fixture(real_worker=True, panes={TID: dict(pane(TID, status="blocked"), scroll=sample["scroll"])},
                 screens={TID: old}) as (phone, server):
        prompt = phone.wait_card(state="needs_you")["prompt"]
        eventually(lambda: "pane.process_info" in server.calls)
        reply = server.reply

        def scroll(method, params):
            result = reply(method, params)
            if method == "pane.process_info":
                server.panes[TID]["scroll"]["offset_from_bottom"] = 48
                server.screens[TID] = old.replace("notes_a.txt", "notes_b.txt")
            if method == "pane.read" and params["source"] == "visible":
                result["read"]["text"] = old
            return result

        server.reply = scroll
        answer(phone, prompt, option=prompt["options"][0]["id"])
        assert "detection" in server.sources and not server.effects

    with fixture() as (phone, server):
        phone.wait_card(state="idle")
        eventually(lambda: "pane.process_info" in server.calls)
        server.pause_foreground = 3
        key = phone.issue("send", text="never")
        assert server.entered.wait(1)
        server.panes[TID]["scroll"]["offset_from_bottom"] = 48
        server.change(status="idle", text="approve:live", notify=False)
        server.allow.set()
        phone.outcome(key, "rejected", "prompt_pending")
        assert "detection" in server.sources and not server.effects
    with fixture() as (phone, server):
        server.change(status="working", text="working")
        server.panes[TID]["scroll"]["offset_from_bottom"] = 5
        server.change(status="working", text="picker:live")
        phone.act("send", "rejected", "prompt_pending", text="scrolled")
        assert "detection" in server.sources and not server.effects
        server.change(status="working", text="ready")
        phone.act("send", text="scrolled")
        server.bad_detection = True
        server.panes[SHELL]["scroll"]["offset_from_bottom"] = 5
        phone.act("send", "rejected", "unavailable", id=SHELL, text="echo hidden")
        phone.act("send", "rejected", "unavailable", mode="fill", text="draft")
        phone.act("stop", "rejected", "unavailable")
        server.change(status="blocked", text="approval")
        blocked = phone.act("send", "rejected", "prompt_pending", text="blocked")
        assert blocked["screen"] == [] and "canClose" not in blocked
        server.panes[TID]["scroll"]["offset_from_bottom"] = 0
        server.truncated = True
        server.change(status="working", text="ready")
        msg = phone.act("send", "rejected", "unavailable", text="truncated")
        assert "底部" in msg["message"]
        phone.send("outcome", nonces=[msg["nonce"]])
        assert phone.outcome(msg["nonce"], "rejected", "unavailable") == msg
        server.bad_detection = False
        server.change(status="working", text="approve:1")
        phone.act("send", "rejected", "prompt_pending", text="hidden")
        server.change(status="working", text="ready")
        phone.act("send", text="truncated")
        assert [m for m, _, _ in server.effects] == ["pane.send_text", "pane.send_keys"] * 2
        assert [p["text"][6:-6] for _, p, _ in server.effects[::2]] == ["scrolled", "truncated"]


def launch_without_ref():
    with fixture() as (phone, server):
        request = dict(kind="codex", nonce="no_ref_01")
        first = phone.act("launch", **request)
        assert first["id"] == "term_new"
        create, start = server.effects
        assert create[0] == "tab.create" and create[1]["focus"] is False
        assert create[1]["workspace_id"] == server.workspace and create[1]["cwd"] == str(phone.base)
        assert start[0] == "agent.start" and start[1]["pane_id"] == "w1:pnew"
        server.workspace = "w3"
        assert phone.act("launch", **request) == first
        phone.act("launch", "rejected", "mismatch", ref=TID, **request)
        phone.act("launch", "rejected", "gone", kind="shell", ref="term_missing")
        phone.act("launch", "rejected", "invalid", kind="shell", ref="")
        assert len(server.effects) == 2


def session_folder():
    with fixture() as (phone, server):
        folder = str(phone.base / ("长" * 210) / "api")
        server.panes[TID]["foreground_cwd"] = folder
        server.event()
        phone.wait_card(path="…" + folder[-199:])
        key = phone.issue("session.folder")
        msg = phone.get("session.folder")
        assert msg["id"] == TID and msg["nonce"] == key and msg["path"] == folder
        key = phone.issue("session.folder", id="term_missing")
        msg = phone.get("session.folder")
        assert msg["id"] == "term_missing" and msg["nonce"] == key and "path" not in msg


def launch_path():
    with fixture() as (phone, server):
        ref = server.panes[TID]
        ref["foreground_cwd"] = str(phone.base / "A/api")
        server.event()
        chosen = phone.wait_card(path="~/A/api")["path"]
        request = dict(ref=TID, kind="shell", path=chosen, nonce="folder_01")
        # Hold the creation gate after the reference lock can be acquired.
        # No status event informs the inbox of the directory change.
        shared = phone.base / ".config/herdr/link-shared"
        directory, = shared.iterdir()
        gate = hashlib.sha256(b'"@launch"').hexdigest() + ".creating"
        with (directory / gate).open("ab") as file:
            fcntl.flock(file, fcntl.LOCK_SH)
            key = phone.issue("launch", **request)
            eventually(lambda: any(directory.glob("*.active")))
            ref["foreground_cwd"] = str(phone.base / "B/api")
        phone.outcome(key, "rejected", "changed")
        phone.act("launch", "rejected", "mismatch", **dict(request, path="~/B/api"))
        phone.act("launch", "rejected", "invalid", ref=TID, kind="shell", path=1)
        phone.act("launch", "rejected", "too_long", ref=TID, kind="shell", path="a" * 201)
        assert not server.effects and NEW not in server.panes
        phone.act("launch", ref=TID, kind="shell")
        assert server.effects[-1][1]["cwd"] == ref["foreground_cwd"]
        ref["foreground_cwd"] = str(phone.base / ("长" * 210) / "api")
        server.event()
        path = phone.wait_card(path="…" + ref["foreground_cwd"][-199:])["path"]
        request = dict(ref=TID, path=path, kind="shell", nonce="folder_02")
        first = phone.act("launch", **request)
        assert phone.act("launch", **request) == first
        assert len(server.effects) == 2 and server.effects[-1][1]["cwd"] == ref["foreground_cwd"]


def reopen_ledger():
    with fixture() as (phone, server):
        phone.act("rename", title="one", nonce="before_1")
        phone.finish()
        path = phone.base / "state/ledger.db"
        saved = path.with_suffix(".saved")
        path.rename(saved)
        path.mkdir()  # force an open failure after the worker has acquired the key lock
        phone.start()
        request = dict(text="after recovery", nonce="retry_01", madeAt=stamp())
        phone.act("send", "unknown", "unavailable", **request)
        assert len(server.effects) == 1
        path.rename(path.with_suffix(".failed"))
        saved.rename(path)
        sent = phone.act("send", **request)
        assert sent == phone.act("send", **request)
        phone.act("rename", title="one", nonce="before_1")
        assert [m for m, _, _ in server.effects] == ["pane.rename", "pane.send_text", "pane.send_keys"]


def launch_text():
    with fixture(start_status="working") as (phone, server):
        request = dict(kind="claude", ref=TID, text="first line\nsecond line", nonce="start_01")
        for text, code in [("", "invalid"), ("\x1b", "invalid"), ("中"*5500, "too_long")]:
            phone.act("launch", "rejected", code, kind="claude", text=text)
        phone.act("launch", "rejected", "invalid", kind="shell", text="command")
        assert not server.effects
        initial = phone.act("launch", "pending", **request)
        assert initial["id"] == NEW and initial["created"]
        eventually(lambda: len(server.effects) >= 2)
        assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start"]
        assert not server.effects[0][1]["focus"]
        wait_recorded(phone, [request["nonce"]], "pending_text")
        assert phone.act("launch", "pending", **request)["id"] == NEW
        phone.act("launch", "rejected", "mismatch", **dict(request, text="different"))
        phone.act("rename", id=TID, title="still available")
        phone.send("feed.open", id=NEW)
        assert phone.get("feed.snapshot")["items"] == []
        server.change(NEW, "done", "ready")
        item, = phone.get("feed.delta")["items"]
        assert item["nonce"] == initial["nonce"] and item["text"] == request["text"]
        wait_recorded(phone, [initial["nonce"]], "delivered")
        phone.ping()
        replies = [m for _, m in phone.received if m.get("nonce") == initial["nonce"]]
        assert len(replies) == 4 and replies[-1]["status"] == "delivered"
        assert phone.act("launch", **request) == replies[-1]
        assert [p for m, p, _ in server.effects if m.startswith("pane.send")] == [
            dict(pane_id="w1:pnew", text="\x1b[200~" + request["text"] + "\x1b[201~"),
            dict(pane_id="w1:pnew", keys=["enter"])]
        assert request["text"].encode() not in (phone.base / "state/ledger.db").read_bytes()


def launch_dialog():
    for flags in [dict(start_screen="approve:trust"), dict(start_screen="picker:login"),
                  dict(start_status="blocked"), dict(start_dialog="picker:appeared"),
                  dict(start_pending=True, start_screen="approve:trust")]:
        with fixture(**flags) as (phone, server):
            request = dict(kind="claude", text="unsent", nonce="trust_01")
            first = phone.act("launch", "pending", **request)
            second = phone.outcome(first["nonce"], "delivered", "not_sent")
            assert first["id"] == second["id"] == NEW and second["message"]
            assert second == phone.act("launch", "delivered", "not_sent", **request)
            assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start"]
            delay = phone.last_time - server.effects[1][2]
            if flags.get("start_screen") == "approve:trust":
                assert delay < 1, delay
            else:
                assert delay >= 1.5, delay


def launch_redraw():
    with fixture(start_pending=True, start_screen="picker:← for agents") as (phone, server):
        key = phone.act("launch", "pending", kind="claude", text="once")["nonce"]
        eventually(lambda: any(t == NEW for t,_ in server.read_at))
        # Time spent on a picker before startup ends cannot count against it.
        time.sleep(1.7)
        server.panes[NEW]["launch_pending"] = False
        time.sleep(.9)
        server.change(NEW, "idle", "picker:next")
        time.sleep(.9)
        server.change(NEW, "idle", "unknown:partial")
        time.sleep(2.25)  # no evidence of a dialog or an empty composer yet
        assert len(server.effects) == 2
        ready = clock()
        server.change(NEW, "done", "ready")
        phone.outcome(key)
        assert [m for m,_,_ in server.effects] == ["tab.create", "agent.start", "pane.send_text", "pane.send_keys"]
        assert server.effects[2][2] - ready >= .15
        assert [i["text"] for i in server.items[NEW]] == ["once"]


def launch_settled():
    with fixture() as (phone, server):
        key = phone.act("launch", "pending", kind="claude", text="once")["nonce"]
        phone.outcome(key)
        first = next(at for tid,at in server.read_at if tid == NEW)
        assert server.effects[2][2] - first >= .15
        assert [i["text"] for i in server.items[NEW]] == ["once"]


def launch_uncertain():
    with fixture(block=True) as (phone, server):
        request = dict(kind="claude", text="possibly delivered", nonce="lost_reply")
        initial = phone.act("launch", "pending", **request)
        corrected = phone.outcome(initial["nonce"], "unknown", "unavailable")
        assert corrected["id"] == initial["id"] == NEW
        assert corrected == phone.act("launch", "unknown", "unavailable", **request)
        assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start", "pane.send_text"]


def launch_timeout():
    with fixture(start_status="working", hold_launch="agent.start") as (phone, server):
        first = phone.act("launch", "pending", kind="codex", text="waiting")
        start = clock()
        phone.ping()
        eventually(lambda: len(server.effects) == 2)
        phone.act("rename", id=OTHER, title="still available")
        time.sleep(1.25)  # A slow agent.start must not reset the draft's 20 seconds.
        server.allow.set()
        second = phone.outcome(first["nonce"], "delivered", "not_sent", timeout=21)
        elapsed = clock() - start
        assert 19.9 <= elapsed < 21 and first["id"] == second["id"] == NEW
        assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start", "pane.rename"]
        return f"draft after {elapsed:.2f}s"


def launch_disconnect():
    for stage in ("tab.create", "agent.start"):
        with fixture(hold_launch=stage) as (phone, server):
            request = dict(kind="claude", text="send once", nonce="closed_01")
            phone.issue("launch", **request)
            assert server.entered.wait(2)
            phone.send("conn.close")
            phone.open()
            server.allow.set()
            if stage == "tab.create":
                assert phone.outcome(request["nonce"], "pending")["created"]
            wait_recorded(phone, [request["nonce"]], "delivered")
            phone.send("outcome", nonces=[request["nonce"]])
            assert phone.outcome(request["nonce"])["id"] == NEW
            phone.act("launch", **request)
            assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start", "pane.send_text", "pane.send_keys"]


def launch_crash():
    cases = [("reserved", dict(hold_snapshot=True), "unknown", "unavailable", 0),
             ("reserved", dict(hold_launch="tab.create"), "unknown", "unavailable", 1),
             ("pending_text", dict(hold_launch="agent.start"), "delivered", "not_sent", 2),
             ("pending_text", dict(start_status="working"), "delivered", "not_sent", 2),
             ("submitting", dict(stall=True), "unknown", "unavailable", 3),
             ("delivered", {}, "delivered", "", 4)]
    for stage, flags, expected, code, effects in cases:
        with fixture() as (phone, server):
            phone.wait_card(feed="ready")
            for key, value in flags.items():
                setattr(server, key, value)
            request = dict(kind="claude", ref=TID, text="no second launch", nonce="crash_launch")
            key = phone.issue("launch", **request)
            if flags.get("hold_launch") or flags.get("hold_snapshot") or flags.get("stall"):
                assert server.entered.wait(2)
            else:
                assert phone.outcome(key, "pending")["id"] == NEW
            wait_recorded(phone, [key], stage)
            eventually(lambda: len(server.effects) == effects)
            phone.finish(kill=True)
            assert len(server.effects) == effects
            server.hold_snapshot = False
            phone.start()
            phone.send("outcome", nonces=[key])
            saved = phone.outcome(key, expected, code)
            if effects >= 2:
                assert saved["id"] == NEW
            assert phone.act("launch", expected, code, **request) == saved
            assert len(server.effects) == effects


def launch_retry():
    for draft in ({}, dict(text="one submission")):
        with fixture(start_busy=4) as (phone, server):
            request = dict(kind="claude", nonce="start_busy", **draft)
            key = phone.issue("launch", **request)
            if draft:
                assert phone.outcome(key, "pending")["created"]
            eventually(lambda: len(server.attempts) >= 2)
            phone.ping()
            assert not any(m.get("nonce") == key and m["status"] != "pending" for _, m in phone.received)
            initial = phone.outcome(key)
            assert initial["id"] == NEW and len(server.attempts) == 5
            assert all(p == server.attempts[0][1] for _, p in server.attempts)
            assert all(b[0] - a[0] >= .1 for a, b in zip(server.attempts, server.attempts[1:]))
            wait_recorded(phone, [key], "delivered")
            assert initial == phone.act("launch", **request)
            assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start"] + (
                ["pane.send_text", "pane.send_keys"] if draft else [])
        with fixture(start_error="agent_start_timeout") as (phone, server):
            status, code = ("delivered", "not_sent") if draft else ("unknown", "unavailable")
            key = phone.issue("launch", **request)
            if draft:
                assert phone.outcome(key, "pending")["created"]
            result = phone.outcome(key, status, code)
            assert result["id"] == NEW and result == phone.act("launch", status, code, **request)
            assert len(server.attempts) == 1
            assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start"]


def busy_timeout(**draft):
    with fixture(start_busy=1000) as (phone, server):
        request = dict(kind="claude", nonce="busy_timeout", **draft)
        code = "not_sent" if draft else "busy"
        key = phone.issue("launch", **request)
        if draft:
            assert phone.outcome(key, "pending")["created"]
        result = phone.outcome(key, "delivered", code, timeout=11)
        elapsed = phone.last_time - server.effects[0][2]
        assert 9.95 <= elapsed < 10.8 and len(server.attempts) >= 20
        last_attempt = server.attempts[-1][0] - server.effects[0][2]
        assert last_attempt < 10.02, last_attempt
        assert result["id"] == NEW and result["message"]
        assert result == phone.act("launch", "delivered", code, **request)
        assert [m for m, _, _ in server.effects] == ["tab.create"]
        return f"shell only after {elapsed:.2f}s"


def busy_with_draft():
    return busy_timeout(text="no submission")


def match_whitespace():
    with fixture(auto_record=False) as (phone, server):
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        text = " \n  hello  \n  second   \nthird \n "
        sent = phone.act("send", text=text, madeAt=stamp())
        assert server.effects[0][1]["text"] == "\x1b[200~" + text + "\x1b[201~"
        server.items[TID].extend([
            dict(kind="user", id="different", text="hello\nsecond\nthird", at=stamp()),
            dict(kind="user", id="match", text="hello\r\n  second\t\rthird\r\n", at=stamp())])
        items = phone.get("feed.delta")["items"]
        assert "nonce" not in items[0] and items[1].get("nonce") == sent["nonce"]


def outcome_scope():
    with fixture() as (phone, server):
        old = phone.act("rename", title="old request")["nonce"]
        phone.send("feed.open", id=TID)
        gen = phone.get("feed.snapshot")["gen"]
        current = phone.conn
        phone.conn += 1
        # A single stdin read can schedule the first query after conn.open.
        phone.raw(b"".join(map(line, [
            dict(type="feed.detail", conn=current, id=TID, gen=gen, item="msg1", nonce="old_detail"),
            dict(type="term.open", view=1, conn=current, id=TID, cols=48, rows=30),
            dict(type="outcome", conn=current, nonces=[old]),
            dict(type="conn.close", conn=current),
            dict(type="conn.open", conn=phone.conn, resumed=True, route="direct", rtt=38),
            dict(type="outcome", conn=phone.conn, nonces=["new_query"]),
        ])))
        phone.get("welcome")
        # Ledger replies need not wait for the first good Herdr snapshot.
        phone.outcome("new_query", "rejected", "gone")
        if not any(m["conn"] == phone.conn and m["type"] == "inbox" for _,m in phone.received):
            phone.get("inbox")
        assert set(phone.cards) == set(server.panes)
        phone.ping()
        assert not any(m["conn"] == phone.conn and m.get("nonce") in (old, "old_detail")
                       for _, m in phone.received)
        assert not server.control


def privacy():
    with fixture() as (phone, server):
        phone.finish()
        directory = phone.base / "Library/Application Support/Codex Account Switcher"
        directory.mkdir(parents=True)
        account = "00000000-0000-0000-0000-000000000001"
        (directory / "accounts.json").write_bytes(line(dict(
            activeAccountID=account, accounts=[dict(id=account, displayName="private-name")])))
        (directory / "usage-cache.json").write_bytes(line(dict(entries=[
            dict(profileID=account, fetchedAt=time.time(),
                 usage=dict(remainingPercent=37.9, fiveHourRemainingPercent=93))])))
        server.panes[TID]["label"] = "token=hidden-example /tmp/secrets/file.txt sk-" + "X"*20
        server.panes["term_home"] = dict(pane("term_home", None), tokens={"hd_home": "1"})
        box = phone.start()
        if not box["usage"]:
            box = phone.get("inbox", lambda m: bool(m["sessions"] and m["usage"]))
        assert box["usage"] == [dict(label="账号 1", active=True, stale=False, week=37.9, fiveHour=93)]
        assert "term_home" not in phone.cards
        assert phone.cards[TID]["title"] == "token=hidden-example /tmp/secrets/file.txt [已隐藏]"
        for value in ("private-name", account, "sk-" + "X"*20):
            assert value not in json.dumps(box)
        phone.act("rename", title="retained", nonce="keep_1234")
        phone.finish()
        with sqlite3.connect(phone.base / "state/ledger.db") as db:
            old = stamp() - 49 * 3600 * 1000
            db.execute("UPDATE actions SET created=?,updated=?", (old, old))
        db.close()
        phone.start()
        phone.send("outcome", nonces=["keep_1234"])
        phone.outcome("keep_1234")


def answer(phone, prompt, status="rejected", code="prompt_changed", **options):
    return phone.act("answer", status, code, prompt=prompt["id"], fp=prompt["fp"],
                     **(options or dict(option="yes")))


def safety():
    with fixture() as (phone, server):
        server.change()
        first = phone.prompt()
        answer(phone, dict(first, fp="bad"))
        server.change(text="approve:2", notify=False)
        answer(phone, first)
        second = phone.prompt("2")
        server.change(text="gone", notify=False)
        answer(phone, second)
        server.change(text="approve:3")
        third = phone.prompt("3")
        phone.send("conn.close")
        phone.open()
        answer(phone, third)
        fresh = phone.prompt("3")
        assert fresh["id"] != third["id"]
        answer(phone, fresh, "rejected", "invalid", option="absent")
        assert not server.effects
        server.hold_key = True
        key = phone.issue("answer", prompt=fresh["id"], fp="3", option="yes")
        assert server.entered.wait(1)
        phone.ping()
        assert not any(m.get("nonce") == key for _, m in phone.received)
        server.allow.set()
        phone.outcome(key)
        server.change(text="approve:3")
        answer(phone, fresh)
        assert len(server.effects) == 1 and server.effects[0][1]["keys"] == ["enter"]


def recheck():
    with fixture(behavior="changed") as (phone, server):
        server.change()
        first = phone.prompt()
        answer(phone, first, "rejected", "prompt_changed", option="multi")
        assert len(server.effects) == 1 and server.effects[0][1]["keys"] == ["down"]
        server.behavior = "dismiss"
        other = phone.prompt("other")
        answer(phone, other, "delivered", "", text="yes ok")
        assert server.effects[-2][1]["text"] == "\x1b[200~yes ok\x1b[201~"
        assert server.effects[-1][1]["keys"] == ["enter"]
        server.behavior = "partial"
        server.change(text="approve:partial")
        start = clock()
        answer(phone, phone.prompt("partial"), "unknown", "prompt_changed", text="draft")
        assert clock() - start >= .79 and len(server.effects) == 4
        assert server.effects[-1][0] == "pane.send_text"
    with fixture(behavior="repaint") as (phone, server):
        server.change()
        answer(phone, phone.prompt(), "delivered", "", option="multi")
        assert [p["keys"] for _, p, _ in server.effects] == [["down"], ["enter"]]
        assert server.effects[-1][2] - server.effects[0][2] >= .12


def timeout():
    with fixture(behavior="stay") as (phone, server):
        server.change()
        server.change(OTHER, "working", "running")
        prompt = phone.prompt()
        start = clock()
        first = phone.issue("answer", prompt=prompt["id"], fp="1", option="yes")
        second = phone.issue("stop", id=OTHER)
        eventually(lambda: len(server.effects) == 2, .5)
        phone.ping()
        found = {phone.get("result", timeout=6)["nonce"]: phone.received[-1][1] for _ in range(2)}
        assert 4.95 <= clock() - start < 6
        assert set(found) == {first, second} and all(m["status"] == "unknown" for m in found.values())
        assert len(server.effects) == 2


def sends():
    with fixture() as (phone, server):
        server.change(status="working", text="working")
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        start = len(phone.received)
        submitted = phone.act("send", text="question")
        # The reader may see the new item before the ledger commits the
        # result. Require both responses irrespective of arrival order.
        early = [m for _, m in phone.received[start:] if m["type"] == "feed.delta"]
        delta = early[0] if early else phone.get("feed.delta")
        assert delta["id"] == TID and delta["items"][-1]["text"] == "question"
        assert delta["items"][-1]["nonce"] == submitted["nonce"]
        assert server.effects[0][:2] == ("pane.send_text", dict(pane_id="w1:pa", text="\x1b[200~question\x1b[201~"))
        assert server.effects[1][:2] == ("pane.send_keys", dict(pane_id="w1:pa", keys=["enter"]))
        pasted, entered = server.effects[0][2], server.effects[1][2]
        samples = [t for tid, t in server.read_at if tid == TID and pasted <= t <= entered]
        assert len(samples) >= 2 and samples[-1] - samples[0] >= .04, samples
        phone.act("send", text="draft", mode="fill")
        assert server.effects[-1][1]["text"] == "\x1b[200~draft\x1b[201~"
        server.change()
        phone.act("send", "rejected", "prompt_pending", text="never")
        phone.act("stop", "rejected", "prompt_pending")
        server.change(status="working")
        phone.act("send", "rejected", "prompt_pending", text="never")
        phone.act("stop", "rejected", "prompt_pending")
        server.change(status="idle", text="ready")
        phone.act("stop", "rejected", "not_running")
        phone.act("send", "rejected", "expired", text="x", madeAt=stamp() - 43200001)
        phone.act("send", "rejected", "expired", text="x", madeAt=stamp() + 301000)
        server.change(status="blocked", text="ready")
        phone.act("send", "rejected", "prompt_pending", text="x")
        assert len(server.effects) == 3
        phone.wait_card(state="needs_you")
        server.change(status="working", text="running")
        phone.wait_card(state="working")
        phone.act("stop")
        assert server.effects[-1][1]["keys"] == ["esc"]
        key = phone.issue("send", id=SHELL, text="echo hi")
        eventually(lambda: server.effects[-1][0] == "pane.send_text")
        phone.ping()
        phone.outcome(key)
        assert server.effects[-2][1]["text"] == "\x1b[200~echo hi\x1b[201~"
        assert server.effects[-1][1]["keys"] == ["enter"]
        assert server.effects[-1][2] - server.effects[-2][2] >= .04
        phone.act("send", id=SHELL, text="foo", mode="fill")
        assert server.effects[-1][0] == "pane.send_text"
        assert not server.control


def events():
    with fixture() as (phone, server):
        phone.wait_card(state="idle", feed="ready")
        assert phone.cards[SHELL]["state"] == "shell"
        assert server.calls[0] == "events.subscribe"
        assert any(s.get("pane_id") == "w1:pa" for s in server.filters[-1])
        intervals = []
        for state, status in [("working", "working"), ("needs_you", "blocked"),
                              ("done", "done"), ("stopped", "stopped")]:
            start = clock()
            server.change(status=status, text="unparsed")
            card = phone.wait_card(state=state)
            assert "prompt" not in card
            intervals.append(phone.last_time - start)
            assert intervals[-1] < .3, intervals
        boxes = [(t, m) for t, m in phone.received if m["type"] == "inbox"]
        assert all(b[0] - a[0] >= .248 for a, b in zip(boxes, boxes[1:]))
        for _ in range(10):
            server.event()
        time.sleep(.4)
        phone.ping()
        assert len(boxes) == sum(m["type"] == "inbox" for _, m in phone.received)
        count = len(server.filters)
        server.change(status="working", text="busy", notify=False)
        server.event("events_lost")
        phone.wait_card(state="working")
        assert len(server.filters) > count
        server.panes["term_new"] = pane("term_new", None)
        server.event("pane.created")
        phone.wait_card("term_new", state="shell")
        eventually(lambda: any(s.get("pane_id") == "w1:pnew" for s in server.filters[-1]))
        count = len(server.filters)
        server.change(status="idle", text="ready", notify=False)
        for sock in server.subscriptions.copy():
            sock.shutdown(socket.SHUT_RDWR)
        phone.wait_card(state="idle")
        assert len(server.filters) > count
        phone.send("conn.route", route="relay", rtt=520)
        assert phone.get("inbox", lambda x: x["route"] == "relay")["rtt"] == 520
        return f"max event {max(intervals)*1000:.1f} ms"


def terminal():
    with fixture() as (phone, server):
        phone.send("term.open", id=SHELL, cols=48, rows=30)
        phone.get("term.ready")
        frame = phone.get("term.frame")
        assert frame["full"] and base64.b64decode(frame["bytes"]) == b"a" * 12
        phone.send("term.key", id=SHELL, n=1, key="up")
        assert not phone.get("term.echo")["echo"]
        phone.send("term.text", id=SHELL, n=2, text="a")
        assert not phone.get("term.echo")["echo"]
        phone.send("term.text", id=SHELL, n=2, text="a")
        phone.get("error")
        phone.send("term.size", id=SHELL, cols=50, rows=20)
        assert phone.get("term.frame")["cols"] == 50
        phone.send("term.scroll", id=SHELL, direction="up", lines=5)
        phone.send("term.history", id=SHELL, lines=384)
        urls = phone.get("links")
        assert urls["urls"] == ["http://localhost:5173"]
        assert phone.get("term.history")["lines"] == ["past", "localhost:5173"]
        phone.send("term.close", id=SHELL)
        phone.get("term.closed")
        eventually(lambda: server.control[-1]["action"] == "release")
        assert [c["action"] for c in server.control] == ["open", "resize", "scroll", "release"]
        assert [p["text"] for m,p,_ in server.effects if m == "pane.send_text"] == ["\x1b[A", "a"]


def concealed_history():
    with fixture() as (phone, server):
        phone.send("term.open", id=SHELL, cols=48, rows=30)
        phone.get("term.ready")

        def check(expected, urls):
            phone.send("term.history", id=SHELL, lines=100)
            assert phone.get("links")["urls"] == urls
            assert phone.get("term.history")["lines"] == expected

        server.history = ("a\x1b[1;8;31m中e\u0301\nlocalhost:4567\x1b[28;1mb\n"
                          "c\x1b[8mA\x1b[38;2;28;0;8mB\x1b[48;5;0mC\x1b[58:5:28mD\x1b[1;0;31md\n"
                          "\x1b[38;5;8mvisible\x1b[0;8mhide\x1b[m!\n"
                          "e\x9b08m👩‍💻\tx\x1b[;32mf\n"
                          "localhost:5173\n")
        check(["a   ", " " * 14 + "b", "c    d", "visible    !", "e  \t f", "localhost:5173"],
              ["http://localhost:5173"])
        # The link scan only uses the last 96 KiB. Its SGR state must come
        # from the full sample, even if the opener is outside that suffix.
        server.history = "\x1b[8m" + "x" * 100000 + "\nlocalhost:4321\x1b[0m\n"
        check([" " * 100000, " " * 14], [])
        # Herdr restates the attributes at the start of every row. A window
        # without any colour is ordinary output and must stay complete.
        server.ansi_prefix = ""
        server.truncated = True
        server.history = "".join(str(n) + "\n" for n in range(60)) + "localhost:6000\n"
        check([str(n) for n in range(60)] + ["localhost:6000"], ["http://localhost:6000"])
        server.history = ("\x1b[0m\x1b[8mlocalhost:6000\n\x1b[0m\x1b[8mstill\x1b[28m tail\n"
                          "\x1b[0mlocalhost:7000\n")
        check([" " * 14, "      tail", "localhost:7000"], ["http://localhost:7000"])


def concealed_live():
    with fixture() as (phone, server):
        server.screens[TID] = "left\x1b[0;8mhide\n雪\x1b[0;32mright"
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        assert phone.get("live")["lines"] == ["left    ", "  right"]
        server.ansi_prefix = ""
        server.screens[TID] = "plain\n\x1b[0m\x1b[8mhide\n\x1b[38;5;28;0mvisible"
        assert phone.get("live")["lines"] == ["plain", "    ", "visible"]


def turn_previews():
    for agent in ("codex", "claude", "agy"):
        with fixture(panes={TID: pane(TID, agent)}) as (phone, server):
            phone.wait_card(feed="ready", preview="Hello")
            for i, status in enumerate(("working", "done")):
                key = f"new{i}"
                server.items[TID].append(dict(id=key, kind="assistant", text=key))
                start = clock()
                server.change(status=status, text="ready")
                phone.wait_card(state=status, preview=key, lastItem=key)
                assert phone.last_time - start < .6, (agent, status, phone.last_time - start)


def picture_only():
    pictures = [dict(w=5, h=3), dict(w=3, h=2)]
    items = [dict(id="a", kind="user", text="", pictures=pictures),
             dict(id="b", kind="user", text="described", pictures=pictures)]
    with fixture(items={TID: items, OTHER: []}) as (phone, server):
        phone.send("feed.open", id=TID)
        first, second = phone.get("feed.snapshot")["items"]
        assert first["text"] == "[Image #1] [Image #2]" and first["pictures"] == pictures
        assert second == items[1]


def active_record():
    import run_feed as logs
    with fixture(real_worker=True) as (phone, server):
        path = phone.base / ".custom/sessions/2026/01/01/rollout-0001-garden.jsonl"
        path.parent.mkdir(parents=True)
        logs.append(path, logs.meta(), logs.msg(0))
        server.panes[TID]["agent_session"] = logs.ref("codex")
        server.change(status="working", text="ready")
        phone.wait_card(feed="ready", preview="0")
        phone.send("feed.open", id=TID)
        snap = phone.get("feed.snapshot")
        row = logs.line(logs.msg(1))
        logs.append(path, row[:-1])
        time.sleep(.065)
        start = clock()
        logs.append(path, b"\n")
        assert [x["text"] for x in phone.get("feed.delta")["items"]] == ["1"]
        assert 0 <= phone.last_time - start < .06, phone.last_time - start
        for i in range(2, 52):
            logs.append(path, logs.msg(i))
        rows = []
        batches = 0
        while len(rows) < 50:
            rows.extend(x["text"] for x in phone.get("feed.delta")["items"])
            batches += 1
        assert rows == list(map(str, range(2, 52))) and batches < 5, batches
        other = path.with_suffix(".new")
        logs.append(other, logs.meta(), logs.msg(52))
        other.replace(path)
        reset = phone.get("feed.snapshot")
        assert reset["gen"] != snap["gen"] and reset["items"][0]["text"] == "52"
        time.sleep(.04)
        start = clock()
        logs.append(path, logs.msg(53))
        assert phone.get("feed.delta")["items"][0]["text"] == "53"
        assert phone.last_time - start < .06
        # A non-atomic rotation can leave a short gap. Creating the
        # replacement sends no further event on the retired file.
        path.rename(other)
        time.sleep(.08)
        logs.append(path, logs.meta(), logs.msg(54))
        rotated = phone.get("feed.snapshot", timeout=.7)
        assert rotated["gen"] != reset["gen"] and rotated["items"][0]["text"] == "54"


def active_wal():
    import run_feed as logs
    with fixture(real_worker=True, panes={TID: pane(TID, "agy")}) as (phone, server):
        db = logs.AntigravityTests()
        try:
            db.writer = db.database(phone.base / ".gemini/antigravity-cli/conversations/garden.db")
            db.writer.execute("pragma journal_mode=wal")
            db.step(0, 15, logs.pb((1, "before")))
            server.panes[TID]["agent_session"] = logs.ref("agy")
            server.change(status="working", text="ready")
            phone.wait_card(feed="ready", preview="before")
            phone.send("feed.open", id=TID)
            phone.get("feed.snapshot")
            start = clock()
            db.step(1, 15, logs.pb((1, "after")))
            assert phone.get("feed.delta")["items"][0]["text"] == "after"
            assert phone.last_time - start < .06, phone.last_time - start
        finally:
            db.doCleanups()


def busy_open():
    import run_feed as logs
    with fixture(real_worker=True, panes={TID: pane(TID, "agy")}) as (phone, server):
        db = logs.AntigravityTests()
        try:
            db.writer = db.database(phone.base / ".gemini/antigravity-cli/conversations/garden.db")
            db.step(0, 15, logs.pb((1, "before")))
            server.panes[TID]["agent_session"] = logs.ref("agy")
            server.change(status="working", text="ready")
            phone.wait_card(feed="ready", preview="before")
            db.writer.execute("begin exclusive")
            phone.send("feed.open", id=TID)
            time.sleep(.35)
            db.step(1, 15, logs.pb((1, "after")))
            db.writer.execute("commit")
            assert phone.get("feed.snapshot", timeout=2)["items"][-1]["text"] == "after"
            assert not any(m["type"] == "feed.none" for _, m in phone.received)
        finally:
            db.doCleanups()


def lost_open():
    with fixture() as (phone, server):
        phone.wait_card(feed="ready", preview="Hello")
        phone.send("feed.open", id=TID)
        snap = phone.get("feed.snapshot")
        phone.send("feed.close", id=TID)
        phone.ping(.2)
        original = server.reply
        def drop(method, params):
            if method == "session.snapshot":
                server.reply = original
                server.items[TID].append(dict(id="next", kind="assistant", text="new"))
                return None
            return original(method, params)
        server.reply = drop
        phone.send("feed.open", id=TID, gen=snap["gen"], cursor=snap["cursor"])
        delta = phone.get("feed.delta", timeout=1)
        assert delta["gen"] == snap["gen"] and [i["id"] for i in delta["items"]] == ["next"]
        assert not any(m["type"] == "feed.none" for _, m in phone.received)
        phone.send("feed.open", id="term_missing")
        assert phone.get("feed.none")["reason"] == "no_record"


def retry_open():
    with fixture() as (phone, server):
        phone.wait_card(feed="ready", preview="Hello")
        phone.send("feed.open", id=TID)
        snap = phone.get("feed.snapshot")
        phone.send("feed.close", id=TID)
        phone.ping(.2)
        original = server.reply
        attempts = []
        def drop(method, params):
            if method == "session.snapshot":
                attempts.append(clock())
                if len(attempts) <= 5:
                    return None
                server.reply = original
                server.items[TID].append(dict(id="next", kind="assistant", text="new"))
            return original(method, params)
        server.reply = drop
        phone.send("feed.open", id=TID, gen=snap["gen"], cursor=snap["cursor"])
        delta = phone.get("feed.delta", timeout=4)
        assert delta["gen"] == snap["gen"] and [i["id"] for i in delta["items"]] == ["next"]
        assert attempts[-1] - attempts[0] >= .8
        assert not any(m["type"] == "feed.none" for _, m in phone.received)


def live_page():
    with fixture() as (phone, server):
        phone.send("feed.open", id=TID)
        gen = phone.get("feed.snapshot")["gen"]
        original = server.reply
        def hold(method, params):
            if method == "test.feed" and params["tid"] == TID and not params.get("background"):
                server.entered.set()
                server.allow.wait(2)
            return original(method, params)
        server.reply = hold
        assert server.entered.wait(1)
        phone.send("feed.before", id=TID, gen=gen, before="msg1", nonce="before_02")
        phone.ping(.2)
        server.items[TID].append(dict(kind="assistant", id="new", text="writing"))
        server.allow.set()
        assert phone.get("feed.delta")["gen"] == gen
        assert phone.get("feed.page", timeout=.5)["nonce"] == "before_02"
        for replace in (False, True):
            server.allow.clear()
            server.entered.clear()
            assert server.entered.wait(1)
            phone.send("feed.before", id=TID, gen=gen, before="msg1", nonce="obsolete1")
            if replace:
                server.large[TID] = 12  # a delta over budget replaces the view
                server.items[TID].append(dict(kind="assistant", id="newer", text="writing"))
            else:
                phone.send("feed.open", id=TID)
            phone.ping(.2)
            server.allow.set()
            gen = phone.get("feed.snapshot")["gen"]
        phone.ping(.2)
        assert [m["nonce"] for _, m in phone.received if m["type"] == "feed.page"] == ["before_02"]


def pages():
    with fixture() as (phone, server):
        phone.send("feed.open", id=TID)
        gen = phone.get("feed.snapshot")["gen"]
        assert phone.get("live")["lines"] == ["ready"]
        server.screens[TID] = "working"
        phone.send("feed.before", id=TID, gen=gen, before="msg1", nonce="before_01")
        assert phone.get("feed.page")["items"][0]["id"] == "old"
        phone.send("feed.detail", id=TID, gen=gen, item="msg1", nonce="detail_01")
        detail = phone.get("feed.detail")
        assert len(detail["body"].encode()) == 262144 and detail["truncated"]
        assert phone.get("live")["lines"] == ["working"]
        phone.send("feed.open", id=SHELL)
        assert phone.get("feed.none")["reason"] == "unsupported"
        phone.act("rename", title="new name")
        assert phone.wait_card(title="new name")
        result = phone.act("launch", ref=TID, kind="codex")
        assert result["id"] == "term_new"
        assert server.effects[-2][0] == "tab.create" and server.effects[-2][1]["focus"] is False
        assert server.effects[-1][0] == "agent.start" and server.effects[-1][1]["pane_id"] == "w1:pnew"
        assert not server.control


def peek():
    with fixture(peek_delay=.12) as (phone, server):
        ids = ["term_peek" + str(i) for i in range(8)]
        for tid in ids:
            server.screens[tid] = "ready"
            server.items[tid] = [dict(id=str(i), kind="assistant", text=str(i)) for i in range(41)]
            server.panes[tid] = pane(tid)
        server.event("pane.created")
        phone.wait_card(ids[-1], feed="ready")
        phone.wait_card(OTHER, feed="ready")
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        phone.send("feed.peek", ids=ids, limit=30, nonce="peek_all")
        assert server.peek_begin.wait(1)
        delay = phone.ping()
        start = clock()
        phone.send("feed.open", id=OTHER)
        phone.get("feed.snapshot", lambda m: m["id"] == OTHER)
        opened = phone.last_time - start
        assert opened < .05, opened
        assert server.peek_reads == ids[:1]
        phone.act("rename", id=TID, title="meanwhile")
        server.items[OTHER].append(dict(kind="assistant", id="msg2", text="still open"))
        phone.get("feed.delta", lambda m: m["id"] == OTHER and m["items"][-1]["id"] == "msg2")
        phone.get("feed.peek", lambda m: m["id"] == ids[-1])
        answers = [m for _, m in phone.received if m["type"] == "feed.peek"]
        assert [m["id"] for m in answers] == server.peek_reads == ids
        assert all(m["nonce"] == "peek_all" and m["hasMore"] and len(m["items"]) == 30
                   and m["items"][0]["id"] == "11" and m["turn"] == "working" for m in answers)
        assert not any(m.get("id") in ids and m["type"] != "feed.peek" for _, m in phone.received)
        server.items[ids[0]].append(dict(kind="assistant", id="41", text="new"))
        phone.send("feed.open", id=ids[0], gen=answers[0]["gen"], cursor=answers[0]["cursor"])
        delta = phone.get("feed.delta", lambda m: m["id"] == ids[0])
        assert delta["gen"] == answers[0]["gen"] and [i["id"] for i in delta["items"]] == ["41"]
        return f"under 8 slow peeks: ping {delay*1000:.1f} ms, open {opened*1000:.1f} ms"


def peek_scope():
    with fixture(peek_delay=.12) as (phone, server):
        phone.wait_card(feed="ready")
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        for ids, limit in [([], 30), ([TID]*9, 1), (["bad"], 1), ([OTHER], 41), ([TID], True)]:
            phone.send("feed.peek", ids=ids, limit=limit, nonce="bad_peek")
            assert phone.get("error")["code"] == "invalid"
        phone.send("feed.peek", ids=[SHELL, "term_gone", TID, OTHER, OTHER],
                   nonce="one_peek", limit=40)
        assert phone.get("feed.peek")["id"] == OTHER
        phone.send("feed.peek", ids=[OTHER], nonce="old_peek", limit=30)
        assert server.peek_begin.wait(1)
        phone.send("conn.close")
        phone.open()
        phone.send("feed.peek", ids=[OTHER], nonce="new_peek", limit=40)
        phone.get("feed.peek", lambda m: m["nonce"] == "new_peek")
        assert [m["nonce"] for _, m in phone.received if m["type"] == "feed.peek"] == [
            "one_peek", "new_peek"]


def new_session():
    with fixture(unavailable={OTHER: "no_record"}) as (phone, server):
        server.items[OTHER] = []
        card = phone.wait_card(OTHER, feed="ready", title="Claude Code")
        assert "lastItem" not in card
        phone.send("feed.peek", ids=[OTHER, TID], nonce="peek_new")
        assert phone.get("feed.peek")["id"] == TID
        phone.send("feed.open", id=OTHER, limit=40)
        empty = phone.get("feed.snapshot")
        assert empty["id"] == OTHER and empty["items"] == [] and not empty["hasMore"]
        assert empty["turn"] == "idle" and empty["gen"] and empty["cursor"]
        result = phone.act("send", id=OTHER, text="First request")
        count = len(server.opens)
        eventually(lambda: len(server.opens) > count, 1)
        start = clock()
        del server.unavailable[OTHER]
        real = phone.get("feed.snapshot", timeout=1)
        delay = phone.last_time - start
        assert real["gen"] != empty["gen"] and real["id"] == OTHER
        assert real["items"] == [dict(server.items[OTHER][0], nonce=result["nonce"])]
        phone.wait_card(OTHER, feed="ready", title="First request", lastItem="msg1")
        assert [m["type"] for _, m in phone.received if m["type"].startswith("feed.")] == [
            "feed.peek", "feed.snapshot", "feed.snapshot"]
        return f"first record after {delay*1000:.1f} ms"


def record_timeout():
    agents = [dict(pane_id="w1:pa", completion_seq=5)]
    with fixture(unavailable={OTHER: "no_record", TID: "no_record"}, agents=agents) as (phone, server):
        phone.wait_card(TID, feed="ready", state="done")
        phone.wait_card(OTHER, feed="ready")
        phone.send("feed.open", id=OTHER)
        assert phone.get("feed.snapshot")["items"] == []
        server.change(OTHER, "working", "running")
        phone.wait_card(OTHER, state="working", feed="ready")
        start = clock()
        server.change(OTHER, "idle", "ready")
        phone.wait_card(OTHER, state="idle", feed="ready")
        missing = phone.get("feed.none", timeout=11)
        elapsed = phone.last_time - start
        assert 10 <= elapsed < 11 and missing["id"] == OTHER and missing["reason"] == "no_record"
        phone.wait_card(OTHER, feed="none")
        # Existing completion at startup wasn't a newly observed turn.
        assert phone.cards[TID]["feed"] == "ready"
        phone.send("feed.open", id=OTHER)
        assert phone.get("feed.none")["reason"] == "no_record"
        server.panes[OTHER]["agent_session"]["value"] = "new_sid"
        server.unavailable["new_sid"] = "no_record"
        server.event()
        phone.wait_card(OTHER, feed="ready")
        return f"no record after {elapsed:.2f}s"


def unusable_records():
    with fixture(unavailable={OTHER: "ambiguous", TID: "unsupported"}) as (phone, server):
        for tid in (OTHER, TID):
            phone.send("feed.open", id=tid)
            assert phone.get("feed.none")["reason"] == server.unavailable[tid]
        server.unavailable[OTHER] = "no_record"
        for ref in (None, dict(agent="codex", kind="id", value=OTHER),
                    dict(agent="claude", kind="invalid", value=OTHER)):
            server.panes[OTHER]["agent_session"] = ref
            phone.send("feed.open", id=OTHER)
            assert phone.get("feed.none")["reason"] == "no_record"


def session_titles():
    users = [dict(kind="user", id="a", text="  Initial  message\nsecond line"),
             dict(kind="user", id="b", text="Later message")]
    tab = dict(tab_id="w1:t1", label="Claude Code")
    with fixture(tabs=[tab], titles={OTHER: "From record"}, items={TID: [], OTHER: users}) as (phone, server):
        phone.wait_card(TID, title="Codex", feed="ready")
        card = phone.wait_card(OTHER, title="From record", feed="ready")
        assert card["folder"] == HERE.name
        phone.send("feed.open", id=OTHER)
        phone.get("feed.snapshot")
        server.titles[OTHER] = "Changed " + "文"*100
        phone.wait_card(OTHER, title="Changed " + "文"*88)
        tab["label"] = "Named tab"
        server.event("tab.renamed")
        phone.wait_card(OTHER, title="Named tab")
        server.panes[OTHER]["label"] = "Named pane"
        server.event("pane.updated")
        phone.wait_card(OTHER, title="Named pane")
        del server.panes[OTHER]["label"]
        tab["label"] = "123"
        server.event("pane.updated")
        phone.wait_card(OTHER, title="Changed " + "文"*88)
        server.titles.clear()
        phone.wait_card(OTHER, title="Initial  message")
        assert not any(m["type"] == "feed.delta" for _, m in phone.received)
    with fixture(title_method=False, items={TID: users, OTHER: []}) as (phone, server):
        phone.wait_card(title="Initial  message", feed="ready")
        phone.send("feed.open", id=TID, limit=1)
        assert phone.get("feed.snapshot")["items"] == users[-1:]
        server.items[TID].append(dict(kind="user", id="c", text="Third"))
        phone.wait_card(lastItem="c", title="Initial  message")


def crew_messages():
    with fixture(crew=crew_data("running"), custom_fugato=True) as (phone, server):
        assert "crew" in phone.features
        phone.wait_card(OTHER, activity="1 个 worker 在跑")
        assert not any(m["type"] == "crew" for _, m in phone.received)
        phone.send("feed.open", id=OTHER)
        first = phone.get("crew")
        assert first == dict(server.crew, type="crew", id=OTHER, conn=phone.conn)
        assert [m["type"] for _, m in phone.received if m["type"] in ("feed.snapshot", "crew")] == [
            "feed.snapshot", "crew"]
        times = [phone.last_time]
        for states in [("waiting",), ("running", "waiting"), ("done",)]:
            server.crew = crew_data(*states)
            for _ in range(4):
                server.event()
            assert phone.get("crew")["workers"] == server.crew["workers"]
            times.append(phone.last_time)
        intervals = [b-a for a, b in zip(times, times[1:])]
        assert all(.499 <= elapsed < 1 for elapsed in intervals), intervals
        time.sleep(.6)
        phone.ping()
        assert sum(m["type"] == "crew" for _, m in phone.received) == 4
        snapshot = next(m for _, m in phone.received if m["type"] == "feed.snapshot")
        phone.send("feed.close", id=OTHER)
        phone.send("feed.open", id=OTHER, gen=snapshot["gen"], cursor=snapshot["cursor"])
        assert phone.get("crew")["workers"] == server.crew["workers"]
        assert any(m["type"] == "feed.delta" for _, m in phone.received)
        assert [x for _, x in server.crew_calls if x["op"] == "init"] == [
            dict(op="init", sid=OTHER, dirs=[str(phone.base / "custom"), str(phone.base / "second")])]
        return f"shortest update interval {min(intervals)*1000:.1f} ms"


def crew_cards():
    counts = dict(running=1, waiting=1, done=1, failed=1)
    with fixture(crew=crew_data(*counts)) as (phone, server):
        label = "1 个 worker 在跑，1 个在等主会话"
        phone.wait_card(OTHER, state="working", activity=label, crew=counts, turn="idle")
        assert "turn" not in phone.cards[SHELL]
        phone.act("stop", "rejected", "not_running", id=OTHER)
        assert not server.effects
        assert "crew" not in phone.cards[TID] and "crew" not in phone.cards[SHELL]
        phone.send("feed.open", id=OTHER)
        phone.get("crew")
        server.change(OTHER, "idle", "picker:choose")
        card = phone.wait_card(OTHER, state="needs_you", crew=counts, turn="idle")
        assert "activity" not in card and "prompt" not in card
        server.change(OTHER, "stopped", "ready")
        assert "activity" not in phone.wait_card(OTHER, state="stopped", crew=counts, turn="idle")
        server.change(OTHER, "working", "busy")
        assert "activity" not in phone.wait_card(OTHER, state="working", crew=counts, turn="working")
        server.change(OTHER, "done", "ready")
        phone.wait_card(OTHER, state="working", activity=label, crew=counts, turn="idle")
        server.crew = crew_data("waiting")
        phone.wait_card(OTHER, state="working", activity="1 个 worker 在等主会话",
                        crew=dict(running=0, waiting=1, done=0, failed=0))
        server.crew = crew_data("done", "failed")
        card = phone.wait_card(OTHER, state="done", crew=dict(running=0, waiting=0, done=1, failed=1))
        assert "activity" not in card
        server.crew = crew_data()
        assert "crew" not in phone.wait_card(OTHER, crew=None, state="done")


def crew_agy():
    from run_crew_agy import active, heartbeat, save, trajectory

    with fixture(real_worker=True) as (phone, server):
        root = phone.base / ".gemini/antigravity-cli"
        folder = root / "plugin_data/anti-fugato"
        for sid in ("orchard", "grove", "cleared"):
            trajectory(root, sid)
        running = active()
        waiting = active("plum", status="needs_answer")
        other = active("lime", "grove", "failed")
        save(folder, running, waiting, other)
        heartbeat(folder, running)
        for tid, sid in ((TID, "orchard"), (OTHER, "grove")):
            server.panes[tid] = pane(tid, "agy")
            server.panes[tid]["agent_session"].update(value=sid, source="herdr:antigravity_cli")
        server.event("pane.updated")
        phone.wait_card(TID, agent="agy", state="working", turn="idle", feed="ready",
                        crew=dict(running=1, waiting=1, done=0, failed=0),
                        activity="1 个 worker 在跑，1 个在等主会话")
        phone.wait_card(OTHER, state="idle", crew=dict(running=0, waiting=0, done=0, failed=1))
        assert not any(m["type"] == "crew" for _, m in phone.received)
        phone.send("feed.open", id=TID)
        message = phone.get("crew")
        assert message["id"] == TID and message["run"] is None
        assert [w["name"] for w in message["workers"]] == ["Pear", "Plum"]
        assert message["workers"][1]["question"] == "Which tree?"
        assert [m["type"] for _, m in phone.received if m["type"] in ("feed.snapshot", "crew")] == [
            "feed.snapshot", "crew"]
        phone.send("crew.detail", id=TID, worker="job-plum", nonce="agy_ask_1")
        detail = phone.get("crew.detail")
        assert detail["log"][-1]["kind"] == "question" and detail["report"] is None
        phone.send("crew.detail", id=TID, worker="job-lime", nonce="agy_other_2")
        assert phone.get("crew.detail")["log"] == []
        running.update(status="completed", summary="Finished", completedAt=stamp())
        save(folder, running, waiting, other)
        assert [w["state"] for w in phone.get("crew")["workers"]] == ["waiting", "done"]
        phone.wait_card(activity="1 个 worker 在等主会话", state="working", turn="idle")
        phone.send("crew.detail", id=TID, worker="job-pear", nonce="agy_job_3")
        assert phone.get("crew.detail")["report"]["summary"] == "Finished"
        server.panes[TID]["agent_session"]["value"] = "cleared"
        server.event("pane.updated")
        phone.get("feed.snapshot")
        assert phone.get("crew")["workers"] == []
        phone.wait_card(state="idle", crew=None, activity=None)
        phone.send("crew.detail", id=TID, worker="job-pear", nonce="agy_old_4")
        detail = phone.get("crew.detail")
        assert detail["log"] == [] and detail["report"] is None


def crew_background():
    with fixture(crew=crew_data("running")) as (phone, server):
        phone.wait_card(OTHER, state="working", activity="1 个 worker 在跑")
        assert server.crew_calls[0][1] == dict(op="init", sid=OTHER,
                                               dirs=[str(phone.base / ".claude/codex-isolated/duet")])
        server.crew = crew_data("done")
        for _ in range(3):
            server.event()
            time.sleep(.1)
        phone.wait_card(OTHER, state="idle", crew=dict(running=0, waiting=0, done=1, failed=0))
        times = [t for t, x in server.crew_calls if x["op"] == "poll"]
        # Two seconds from start to start. The first one arrives here later, after the reader was made (crews.poll).
        assert len(times) == 2 and times[1] - times[0] >= 1.7, times[1] - times[0]
        assert not any(m["type"] == "crew" for _, m in phone.received)
        phone.send("conn.close")
        time.sleep(2.2)
        assert len(server.crew_calls) == 3
        phone.open()
        server.panes[OTHER]["agent_session"]["kind"] = "invalid"
        server.event()
        eventually(lambda: any(x["op"] == "close" for _, x in server.crew_calls))
        phone.wait_card(OTHER, crew=None)
        assert sum(x["op"] == "init" for _, x in server.crew_calls) == 1


def crew_detail():
    with fixture(crew=crew_data("running")) as (phone, server):
        phone.send("feed.open", id=OTHER)
        worker_id = phone.get("crew")["workers"][0]["id"]
        for reconnecting in (False, True):
            server.crew_block = "detail"
            server.crew_entered.clear()
            server.crew_allow.clear()
            phone.send("crew.detail", id=OTHER, worker=worker_id, nonce="stale_job")
            assert server.crew_entered.wait(1)
            if reconnecting:
                phone.send("conn.close")
                phone.open()
            else:
                phone.send("feed.close", id=OTHER)
            phone.send("feed.open", id=OTHER)
            phone.get("feed.snapshot")
            phone.ping()
            server.crew_allow.set()
            phone.get("crew")
        phone.send("crew.detail", id=OTHER, worker=worker_id, nonce="fresh_job")
        detail = phone.get("crew.detail")
        assert detail["worker"] == worker_id == detail["log"][0]["text"] and detail["report"] is None
        assert [m["nonce"] for _, m in phone.received if m["type"] == "crew.detail"] == ["fresh_job"]
        for fields in (dict(worker=None, nonce="bad_detail"), dict(worker=worker_id, nonce="x")):
            phone.send("crew.detail", id=OTHER, **fields)
            assert phone.get("error")["code"] == "invalid"
        assert [x["worker"] for _, x in server.crew_calls if x["op"] == "detail"] == [worker_id]*3


def crew_replaced():
    with fixture(crew=crew_data("running")) as (phone, server):
        phone.send("feed.open", id=OTHER)
        assert phone.get("crew")["workers"] == server.crew["workers"]
        server.crew = crew_data("waiting")
        server.crew_block = "poll"
        assert server.crew_entered.wait(1)
        server.crew = crew_data("done")
        server.items["replacement"] = [dict(id="new", kind="user", text="New session")]
        server.panes[OTHER]["agent_session"]["value"] = "replacement"
        server.event("pane.updated")
        assert phone.get("feed.snapshot")["items"] == server.items["replacement"]
        server.crew_allow.set()
        assert phone.get("crew")["workers"] == server.crew["workers"]
        phone.wait_card(OTHER, state="idle", title="New session",
                        crew=dict(running=0, waiting=0, done=1, failed=0))
        assert [(x["op"], x["sid"]) for _, x in server.crew_calls if x["op"] != "poll"] == [
            ("init", OTHER), ("close", OTHER), ("init", "replacement")]


def crew_failure():
    with fixture(crew=crew_data("waiting"), crew_fail="poll") as (phone, server):
        phone.send("feed.open", id=OTHER)
        phone.get("feed.snapshot")
        eventually(lambda: any(x["op"] == "close" for _, x in server.crew_calls))
        phone.ping()
        phone.act("send", id=OTHER, text="still works")
        server.crew_fail = None
        worker_id = phone.get("crew")["workers"][0]["id"]
        server.crew_fail = "detail"
        phone.send("crew.detail", id=OTHER, worker=worker_id, nonce="fail_job")
        err = phone.get("error")
        assert err["nonce"] == "fail_job" and err["code"] == "unavailable"
        phone.ping()
    with fixture(crew_missing=True) as (phone, server):
        assert "crew" not in phone.features
        phone.send("feed.open", id=OTHER)
        phone.get("feed.snapshot")
        assert "crew" not in phone.wait_card(OTHER, feed="ready")
        phone.ping()
        assert not server.crew_calls


def crew_slow():
    with fixture(crew_block="poll", crew=crew_data("running")) as (phone, server):
        assert server.crew_entered.wait(2)
        ping = phone.ping()
        start = clock()
        phone.send("feed.open", id=OTHER)
        phone.get("feed.snapshot")
        opened = phone.last_time - start
        start = clock()
        key = phone.issue("send", id=OTHER, text="prompt")
        eventually(lambda: bool(server.effects))
        sent = server.effects[0][2] - start
        phone.outcome(key)
        assert opened < .05 and sent < .05, (opened, sent)
        assert not any(m["type"] == "crew" for _, m in phone.received)
        server.crew_allow.set()
        assert phone.get("crew")["id"] == OTHER
        return f"blocked poll: ping {ping*1000:.1f} ms, feed {opened*1000:.1f} ms, paste {sent*1000:.1f} ms"


def fidelity():
    with fixture() as (phone, server):
        code = 'fetch("/api/users")  token = getToken()  /tmp/output'
        secret = "sk-" + "x"*20
        key = "-----BEGIN PRIVATE KEY-----\nvalue\n-----END PRIVATE KEY-----"
        server.panes[TID]["label"] = code
        server.items[TID].append(dict(id="tool", kind="tool", label=code, state="running"))
        server.screens[TID] = code + "\n" + str(phone.base) + "/repo " + secret
        server.event()
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        assert phone.get("live")["lines"] == [code, str(phone.base) + "/repo [已隐藏]"]
        phone.wait_card(title=code, activity=code)
        server.screens[TID] = key
        assert phone.get("live")["lines"] == ["[已隐藏]"]
        server.screens[TID] = " ".join(["ghp_"+"A"*21, "github_pat_"+"p"*22,
                                        "AKIA"+"Z"*16, "xoxb-fake-value"])
        assert phone.get("live")["lines"] == [" ".join(["[已隐藏]"]*4)]
        server.history = "\x1b[31m" + code + "\x1b[0m  \n\t" + secret + " \n"
        phone.send("term.open", id=SHELL, cols=48, rows=30)
        phone.get("term.ready")
        phone.send("term.history", id=SHELL, lines=100)
        assert phone.get("term.history")["lines"] == [code + "  ", "\t" + secret + " "]


def open_dialog():
    with fixture() as (phone, server):
        phone.wait_card(state="idle")
        for status in ("idle", "done", "working"):
            server.change(status=status, text="picker:multi")
            card = phone.wait_card(state="needs_you")
            assert "prompt" not in card
            phone.act("send", "rejected", "prompt_pending", text="question")
            phone.act("send", "rejected", "prompt_pending", text="draft", mode="fill")
            phone.act("stop", "rejected", "prompt_pending")
            server.change(status=status, text="ready")
            phone.wait_card(state=status)
        assert not server.effects


def dialog_race():
    for kind, params in (("send", dict(text="question")), ("send", dict(text="draft", mode="fill")),
                         ("stop", {})):
        with fixture() as (phone, server):
            server.change(status="working", text="ready")
            phone.wait_card(state="working", feed="ready")
            server.reads.clear()
            server.next_dialog = "picker:editor"
            phone.act(kind, "rejected", "prompt_pending", **params)
            assert server.reads[:2] == ["ready", "picker:editor"] and not server.effects


def idle_prompt():
    with fixture() as (phone, server):
        for status in ("idle", "done"):
            server.change(status=status, text="ready")
            phone.wait_card(state=status, feed="ready")
            start = stamp()
            server.change(status=status, text="approve:" + status)
            prompt = phone.prompt(status)
            card = phone.cards[TID]
            assert card["state"] == "needs_you" and start <= card["stateAt"] < start + 180
            server.panes[TID]["label"] = "dialog " + status
            server.event("pane.updated")
            repeated = phone.wait_card(title="dialog " + status)
            assert repeated["prompt"] == prompt and repeated["stateAt"] == card["stateAt"]
            answer(phone, prompt, "delivered", "")
            assert phone.wait_card(state="idle").get("prompt") is None
            answer(phone, prompt)
        assert [p["keys"] for _, p, _ in server.effects] == [["enter"], ["enter"]]


def validation():
    with fixture() as (phone, server):
        for raw in (b"\xff", b"{", b"[]", b'{"type":"send","type":"launch"}',
                    b'{"type":"ping","t":NaN}', b'{"type":"send","conn":1,"text":"' + b"x"*132000 + b'"}'):
            phone.raw(raw + b"\n")
            phone.get("error")
        phone.send("ping", t=42, extra="x"*105000)
        assert phone.get("pong")["t"] == 42
        for params in [dict(text=""), dict(text="bad\r"), dict(text="abc\x1b"),
                       dict(text="\u0085"), dict(text="\udfff"), dict(text="q", mode="other"),
                       dict(text="q", madeAt=True), dict(text="q", id="../test")]:
            phone.act("send", "rejected", "invalid", **params)
        phone.act("send", "rejected", "too_long", text="中"*5500)
        phone.act("send", "rejected", "gone", id="term_absent", text="q")
        phone.act("answer", "rejected", "invalid", prompt="a", fp="f", text="b", option="y")
        phone.act("launch", "rejected", "invalid", ref=TID, kind="other")
        phone.act("rename", "rejected", "invalid", title="a\nb")
        for kind, args in [("term.open", dict(cols=201, rows=20)), ("term.open", dict(cols=True, rows=40)),
                           ("feed.open", dict(limit=999)),
                           ("feed.before", dict(gen="abc", before="x")), ("stop", dict(nonce="bad"))]:
            phone.send(kind, id=TID, **args)
            phone.get("error")
        phone.raw(line(dict(type="term.text", conn=phone.conn, id=TID, text="x", n=1)))
        phone.get("error")
        phone.send("future.unknown")
        phone.raw(line(dict(type="send", conn=99, id=TID, text="x", mode="submit",
                            nonce="wrongconn", madeAt=stamp())))
        phone.ping()
        assert not server.effects and not server.control


def recipient():
    with fixture() as (phone, server):
        card = phone.wait_card(OTHER, agent="claude")
        request = dict(text="intended for Claude", id=OTHER, mode="submit",
                       key=card["key"], nonce="recipient", madeAt=stamp())
        phone.send("send", **request)
        phone.outcome("recipient", "rejected", "invalid")
        server.panes[OTHER] = pane(OTHER, None)
        phone.act("send", "rejected", "changed", agent="claude", **dict(request, nonce="old_agent"))
        phone.act("send", "rejected", "changed", agent="shell", **dict(request, nonce="old_key_1"))
        server.panes[OTHER] = pane(OTHER, "claude")
        server.foreground[OTHER] = None
        phone.act("send", "rejected", "changed", agent="claude", text="stale status", id=OTHER)
        server.foreground.clear()
        server.panes[OTHER]["agent_session"]["value"] = "other_conversation"
        server.items["other_conversation"] = []
        server.event()
        phone.get("inbox", lambda _: phone.cards[OTHER]["key"] != card["key"])
        phone.act("send", "rejected", "changed", id=OTHER, key=card["key"], text="late",
                  madeAt=stamp()-60_001)
        assert not server.effects
        phone.act("send", "rejected", "changed", id=OTHER, key=card["key"], text="fresh")
        phone.act("send", id=OTHER, key=phone.cards[OTHER]["key"], text="delayed", madeAt=stamp()-90_000)
        assert [p["text"][6:-6] for m, p, _ in server.effects if m == "pane.send_text"] == ["delayed"]


def between_steps():
    for launch in (False, True):
        with fixture() as (phone, server):
            if launch:
                key = phone.act("launch", "pending", kind="claude", text="draft")["nonce"]
                tid = NEW
            else:
                key = phone.issue("send", text="draft")
                tid = TID
            eventually(lambda: tid in server.drafts)
            server.change(tid, "idle", "picker:unexpected")
            result = phone.outcome(key, "unknown", "prompt_pending")
            assert "输入框" in result["message"]
            assert not any(m in ("pane.send_keys", "agent.prompt") for m, _, _ in server.effects)
            phone.send("outcome", nonces=[key])
            assert result == phone.outcome(key, "unknown", "prompt_pending")
    with fixture() as (phone, server):
        key = phone.issue("send", text="draft")
        eventually(lambda: TID in server.drafts)
        server.foreground[TID] = None
        phone.outcome(key, "unknown", "changed")
        assert len(server.effects) == 1


def appearance():
    with fixture(behavior="interrupted") as (phone, server):
        server.change()
        first = phone.prompt()
        answer(phone, first, option="multi")
        assert [p["keys"] for _, p, _ in server.effects] == [["down"]]
        fresh = phone.prompt("1:2")
        assert fresh["id"] != first["id"]
        server.behavior = "dismiss"
        answer(phone, fresh, "delivered", "")
    with fixture() as (phone, server):
        server.change()
        first = phone.prompt()
        # An action observes an intervening screen even if the inbox was
        # never published and both fingerprints on the phone are equal.
        server.change(status="idle", text="ready", notify=False)
        phone.act("stop", "rejected", "not_running")
        server.change(notify=False)
        answer(phone, first)
        assert not server.effects


def goes_on():
    """Codex and Antigravity say which conversation they go on with only after the next message."""
    old = "01a2b8c1-9185-7ed1-b884-37027501515f"
    for kind, source, argv in (("codex", "herdr:codex", ["/opt/bin/codex", "resume", old, "--no-daemon"]),
                               ("codex", "herdr:codex", ["node", "/opt/bin/codex.js", "--no-daemon", "resume", old]),
                               ("agy", "herdr:antigravity_cli", ["agy", "--conversation=" + old])):
        with fixture() as (phone, server):
            server.items[old] = [dict(id="old1", kind="assistant", text="Said before", at=1)]
            server.items[NEW], server.screens[NEW], server.argv[NEW] = [], "ready", argv
            server.panes[NEW] = dict(pane(NEW, kind), agent_session=None)
            server.event("pane.created", NEW)
            card = phone.wait_card(NEW, agent=kind, feed="ready", lastItem="old1")
            phone.send("feed.open", id=NEW, limit=40)
            assert [i["text"] for i in phone.get("feed.snapshot")["items"]] == ["Said before"]
            # The same conversation once it says so itself: nothing changes for the phone.
            server.panes[NEW]["agent_session"] = dict(source=source, agent=kind, kind="id", value=old)
            server.panes[NEW]["label"] = "Named"
            server.event("pane.updated", NEW)
            assert phone.wait_card(NEW, title="Named")["key"] == card["key"]
    for argv in ([], ["codex", "resume"], ["codex", "resume", "--last"], ["codex", "exec", "resume " + old], ["other", "resume", old]):
        with fixture() as (phone, server):
            server.items[old] = [dict(id="old1", kind="assistant", text="Said before", at=1)]
            server.items[NEW], server.screens[NEW], server.argv[NEW] = [], "ready", argv
            server.panes[NEW] = dict(pane(NEW, "codex"), agent_session=None)
            server.event("pane.created", NEW)
            assert "lastItem" not in phone.wait_card(NEW, agent="codex")


def newborn():
    """Codex asks about a hook before it starts. Its answer is no turn, and nothing has been said yet."""
    with fixture() as (phone, server):
        server.panes[NEW] = dict(pane(NEW, "codex", "unknown"), agent_session=None, launch_pending=True)
        server.screens[NEW], server.items[NEW] = "$", []
        server.event("pane.created", NEW)
        phone.wait_card(NEW, agent="codex", state="working")
        server.panes[NEW]["launch_pending"] = False
        server.change(NEW, "blocked", "approve:hook")
        phone.wait_card(NEW, state="needs_you")
        server.change(NEW, "done", "ready")
        assert phone.wait_card(NEW, state="idle")["agent"] == "codex"
        # It starts its servers now, and that is no turn either.
        server.change(NEW, "working", "ready")
        phone.wait_card(NEW, state="working")
        server.change(NEW, "done", "ready")
        phone.wait_card(NEW, state="idle")
        server.panes[NEW]["agent_session"] = pane(NEW, "codex")["agent_session"]
        server.change(NEW, "working", "ready")
        phone.wait_card(NEW, state="working")
        server.change(NEW, "done", "ready")
        phone.wait_card(NEW, state="done")
        # Nobody saw this one start. What it says of itself counts.
        server.panes[TID] = dict(pane(TID, "codex", "done"), agent_session=None)
        server.event("pane.updated")
        phone.wait_card(TID, agent="codex", state="done")


def status_transition():
    with fixture() as (phone, server):
        server.panes[TID] = pane(TID, "agy", "working")
        agent = dict(pane_id="w1:pa", agent_status="working", state_change_seq=1)
        server.agents = [agent]
        server.change(status="working")
        first = phone.prompt()
        for seq, state in enumerate(("done", "blocked"), 2):
            agent.update(agent_status=state, state_change_seq=seq, launch_pending=state=="done")
            server.panes[TID]["label"] = "transition " + state
            server.event()
            card = phone.wait_card(title="transition " + state)
            assert card["prompt"] == first and card["state"] == "needs_you"
        agent.update(state_change_seq=7, launch_pending=True)
        answer(phone, first, "delivered", "")
        assert len(server.effects) == 1


@contextmanager
def pair(**flags):
    with fixture(**flags) as (phone, server):
        desk = Phone(phone.base, server, "desk")
        try:
            yield phone, desk, server
        finally:
            if desk.process.poll() is None:
                desk.finish()


def arbiter():
    with pair(behavior="stay", hold_key=True) as (phone, desk, server):
        server.change()
        a, b = phone.prompt(), desk.prompt()
        phone.issue("answer", prompt=a["id"], fp=a["fp"], option="yes")
        assert server.entered.wait(1)
        key = desk.issue("answer", prompt=b["id"], fp=b["fp"], option="yes")
        time.sleep(.1)
        assert len(server.effects) == 1
        phone.finish(kill=True)
        server.hold_key = False
        desk.outcome(key, "rejected", "prompt_changed")
        assert len(server.effects) == 1
        desk.act("rename", title="released")
        shared = desk.base / ".config/herdr/link-shared"
        assert shared.stat().st_mode & 0o777 == 0o700
        lock, = shared.glob("*/*.lock")
        with lock.open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            start = clock()
            key = desk.issue("rename", title="timeout")
            desk.outcome(key, "rejected", "busy", timeout=3.5)
            assert 2.9 < clock() - start < 3.4
        assert len(server.effects) == 2
        records = list(shared.glob("*/*.prompt"))
        assert records and all(p.stat().st_mode & 0o777 == 0o600 for p in records)
        assert any(json.loads(p.read_bytes()).get("answeredAt") for p in records)
        phone.start()


def quick_confirmation():
    with fixture() as (phone, server):
        for kind in ("answer", "stop"):
            times = []
            for i in range(3):
                if kind == "answer":
                    server.change(text=f"approve:quick{i}")
                    prompt = phone.prompt(f"quick{i}")
                    request = dict(prompt=prompt["id"], fp=prompt["fp"], option="yes")
                else:
                    phone.wait_card(state="idle")
                    server.change(status="working", text="busy")
                    request = dict(turnAt=phone.wait_card(state="working")["stateAt"])
                phone.act(kind, **request)
                times.append(phone.last_time - server.effects[-1][2])
            assert min(times) >= .15 and sorted(times)[1] < .21, (kind, times)


def confirmation():
    with fixture(behavior="stay") as (phone, server):
        server.change()
        p = phone.prompt()
        key = phone.issue("answer", prompt=p["id"], fp=p["fp"], option="yes")
        eventually(lambda: bool(server.effects))
        server.change(status="idle", text="ready")
        time.sleep(.1)  # a short-lived positive sample is not confirmation
        server.change(status="idle", text="   ")
        time.sleep(.3)
        server.change(status="idle", text="incomplete")
        time.sleep(.11)
        server.change(status="unknown", text="repainting")
        time.sleep(.28)
        phone.ping()
        assert not any(m.get("nonce") == key for _, m in phone.received)
        t = clock()
        server.change(status="working", text="busy")
        phone.outcome(key)
        assert phone.last_time - t >= .15
        phone.wait_card(state="working")
        key = phone.issue("stop")
        eventually(lambda: len(server.effects) == 2)
        server.change(status="idle", text="ready")
        time.sleep(.1)
        server.change(status="working", text="busy")
        time.sleep(.2)
        server.change(status="unknown", text="repainting")
        time.sleep(.32)
        server.change(status="done", text="")
        time.sleep(.28)
        server.change(status="done", text="❯\nesc to interrupt")
        time.sleep(.28)
        phone.ping()
        assert not any(m.get("nonce") == key for _, m in phone.received)
        t = clock()
        server.change(status="idle", text="ready")
        phone.outcome(key)
        assert phone.last_time - t >= .15


def toggles():
    with fixture() as (phone, server):
        server.change(text="approve:select:")
        first = phone.prompt("select:")
        answer(phone, first, "rejected", "invalid", option="invalid")
        answer(phone, first, "rejected", "invalid", options=["toggle"])
        ids = {first["id"]}
        for fp in ("select:x", "select:xx"):
            start = clock()
            answer(phone, first, "delivered", "", option="toggle")
            first = phone.prompt(fp)
            assert first["id"] not in ids and clock() - start < .6
            ids.add(first["id"])
        answer(phone, first, "delivered", "")
        assert [p["keys"] for _, p, _ in server.effects] == [["space"], ["space"], ["enter"]]


def multi_picker():
    captures = json.loads((HERE / "prompt_screens/lab/agy.json").read_text())
    def text(name):
        return "\n".join(captures[name]["ansi"])
    return dict(real_worker=True, panes={TID: pane(TID, "agy", "blocked")},
                screens={TID: text("tree-question")}), text("size-question")


def several_choices():
    config, second = multi_picker()
    initial = config["screens"][TID]
    one = initial.replace("[ ] (Recommended)", "[x] (Recommended)")
    two = one.replace("> 1.", "  1.").replace("  2.", "> 2.")
    both = two.replace("[ ] Pine", "[x] Pine")
    script = [(["space"], one), (["down"], two), (["space"], both), (["enter"], second)]
    with pair(**config, repaints=script.copy(), hold_key=True) as (phone, desk, server):
        def request(client):
            if not client.cards[TID].get("prompt"):
                client.get("inbox", lambda _: client.cards[TID].get("prompt"))
            p = client.cards[TID]["prompt"]
            assert p.get("multi") and [o["checked"] for o in p["options"]] == [False]*4
            return dict(prompt=p["id"], fp=p["fp"], options=["2", "1"])
        phone.send("conn.route", route="relay", rtt=600)
        a, b = request(phone), request(desk)
        for ids in (["continue"], ["text"], ["5"], ["2", "2"], "1", [1], [None],
                    [{}], list("1234567890")):
            phone.act("answer", "rejected", "invalid", **dict(a, options=ids))
        for extra in (dict(option="1"), dict(text="")):
            phone.act("answer", "rejected", "invalid", **a, **extra)
        assert not server.effects
        nonce = phone.issue("answer", **a)
        assert server.entered.wait(2)
        other = desk.issue("answer", **b)
        time.sleep(.08)
        assert len(server.effects) == 1
        server.hold_key = False
        server.allow.set()
        phone.outcome(nonce)
        desk.outcome(other, "rejected", "prompt_changed")
        assert not server.repaints and len(server.effects) == len(script)
        assert [w[1] for w in server.writes] == [initial, one, two, both]
        for left, right in zip(server.effects, server.effects[1:]):
            assert any(left[2] < t < right[2] for tid, t in server.read_at if tid == TID)
        phone.act("answer", **dict(a, options=["1", "2"]), nonce=nonce)
        phone.act("answer", "rejected", "mismatch", **dict(a, options=["1"]), nonce=nonce)
        assert len(server.effects) == len(script)
        if phone.cards[TID].get("prompt", {}).get("step") != "2/2":
            phone.get("inbox", lambda _: phone.cards[TID].get("prompt", {}).get("step") == "2/2")


def interrupted_choices():
    initial = multi_picker()[0]["screens"][TID]
    selected = initial.replace("[ ] (Recommended)", "[x] (Recommended)")
    for mode in ("question", "wrong_tick", "ignored_enter"):
        config, second = multi_picker()
        submitted = mode == "ignored_enter"
        # A different question or mark after Space must stop Enter. An
        # ignored Enter is uncertain even if every tick has changed.
        if submitted:
            script = [(["space"], selected), (["enter"], selected)]
        else:
            unexpected = second if mode == "question" else initial.replace("[ ] Pine", "[x] Pine")
            script = [(["space"], unexpected)]
        with fixture(**config, repaints=script.copy()) as (phone, server):
            if not phone.cards[TID].get("prompt"):
                phone.get("inbox", lambda _: phone.cards[TID].get("prompt"))
            p = phone.cards[TID]["prompt"]
            key = phone.issue("answer", prompt=p["id"], fp=p["fp"], options=["1"])
            status, code = ("unknown", "unavailable") if submitted else ("rejected", "prompt_changed")
            reply = phone.outcome(key, status, code, timeout=7)
            assert ("可能已提交" if submitted else "部分勾选可能已改变，未提交") in reply["message"]
            phone.send("outcome", nonces=[key])
            assert phone.outcome(key, status, code) == reply
            assert not server.repaints and len(server.effects) == len(script)


def echo_time():
    with fixture(auto_record=False) as (phone, server):
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        old = stamp() - 500
        key = phone.act("send", text="duplicate")["nonce"]
        server.items[TID].extend(dict(kind="user", text="duplicate", id=str(i), at=when)
                                 for i, when in enumerate((old, None, stamp())))
        items = phone.get("feed.delta")["items"]
        assert [m.get("nonce") for m in items] == [None, None, key]


def ledger_limit():
    with fixture() as (phone, server):
        known = dict(nonce="keep_0000", title="retained")
        phone.act("rename", **known)
        phone.finish()
        with sqlite3.connect(phone.base / "state/ledger.db") as db:
            db.execute("UPDATE actions SET created=1, updated=1")
            db.executemany("INSERT INTO actions SELECT ?,target,kind,digest,status,code,1,1,result_id "
                           "FROM actions WHERE nonce='keep_0000'", [(f"keep_{i:04}",) for i in range(1,5000)])
        db.close()
        phone.start()
        phone.act("rename", **known)
        assert len(server.effects) == 1
        server.allow.clear()
        server.hold_snapshot = True
        batch = [dict(type="rename", conn=phone.conn, id=TID, nonce=f"wait_{n:04}", title="waiting")
                 for n in range(256)]
        batch += [dict(type="rename", conn=phone.conn, id=TID, **known),
                  dict(type="rename", conn=phone.conn, id=TID, nonce="too_busy", title="retry")]
        phone.raw(b"".join(map(line, batch)))
        phone.outcome("keep_0000")
        assert phone.get("error", lambda m:m["nonce"] == "too_busy")["code"] == "busy"
        phone.send("outcome", nonces=["too_busy"])
        phone.outcome("too_busy", "rejected", "gone")
        assert len(server.effects) == 1
        phone.finish(kill=True)
        server.hold_snapshot = False
        phone.start()
        phone.act("rename", nonce="too_busy", title="retry")
        assert len(server.effects) == 2


def pending():
    for launch in (False, True):
        with fixture(stall=True) as (phone, server):
            kind = "launch" if launch else "send"
            data = dict(text="once", nonce="pending_nonce")
            data.update(dict(kind="claude") if launch else dict(madeAt=stamp()))
            key = phone.issue(kind, **data)
            if launch:
                assert phone.outcome(key, "pending")["id"] == NEW
            assert server.entered.wait(2)
            phone.send("conn.close")
            phone.open()
            phone.send("outcome", nonces=[key])
            phone.outcome(key, "pending")
            phone.act(kind, "pending", **data)
            server.allow.set()
            phone.outcome(key)
            phone.act(kind, **data)
            assert [m for m, _, _ in server.effects if m.startswith("pane.send")] == [
                "pane.send_text", "pane.send_keys"]


def terminal_views():
    with fixture(stall=True) as (phone, server):
        phone.send("term.open", id=TID, view=9, cols=48, rows=30)
        assert phone.get("term.ready")["view"] == 9
        assert phone.get("term.frame")["view"] == 9
        phone.send("term.key", id=TID, view=8, n=20, key="enter")
        phone.send("term.close", id=TID, view=8)
        key = phone.issue("send", text="message")
        assert server.entered.wait(1)
        phone.send("term.text", id=TID, view=9, n=1, text="x")
        phone.send("term.key", id=TID, view=9, n=2, key="enter")
        for n in (1,2):
            echo = phone.get("term.echo")
            assert echo["n"] == n and echo["view"] == 9 and echo["dropped"] and not echo["echo"]
        server.allow.set()
        phone.outcome(key)
        phone.send("term.history", id=TID, view=9, lines=10)
        assert phone.get("term.history")["view"] == 9
        phone.send("term.close", id=TID, view=9)
        assert phone.get("term.closed")["view"] == 9
        eventually(lambda: server.control[-1]["action"] == "release")
        assert [p["action"] for p in server.control] == ["open", "release"]


def remote_keys():
    with pair(behavior="stay") as (phone, desk, server):
        phone.send("term.open", id=TID, view=4, cols=48, rows=30)
        phone.get("term.ready")
        server.change()
        prompt = desk.prompt()
        n = desk.issue("answer", prompt=prompt["id"], fp=prompt["fp"], option="yes")
        eventually(lambda: bool(server.effects))
        time.sleep(.15)  # waiting for an effect, write lock already released
        phone.send("term.key", id=TID, n=1, key="enter", view=4)
        assert phone.get("term.echo")["dropped"]
        phone.act("rename", id=TID, title="independent")
        server.change(status="idle", text="done")
        desk.outcome(n)
        phone.send("term.key", id=TID, n=2, key="up", view=4)
        assert not phone.get("term.echo").get("dropped")
        assert [p["text"] for m,p,_ in server.effects if m == "pane.send_text"] == ["\x1b[A"]


def one_line():
    with fixture() as (phone, server):
        server.change()
        p = phone.prompt()
        for text in ("first\nsecond", "first\rsecond"):
            assert "一行" in answer(phone, p, "rejected", "invalid", text=text)["message"]
        assert not server.effects
        answer(phone, p, "delivered", "", text="single")
        assert len(server.effects) == 2


def randomized():
    """Use real worker processes, including their socket readers, clocks,
    file locks and SQLite. Mutate the Mac at observation boundaries, not
    inside Herdr's unavoidable last read -> write window (section 6).
    """
    seed = int(os.getenv("HERDR_TEST_SEED") or secrets.randbits(48))
    rng = random.Random(seed)
    count = 0
    try:
        with pair() as (phone, desk, server):
            stop_tid = "term_run"
            server.panes[stop_tid] = pane(stop_tid)
            server.items[stop_tid] = []
            server.screens[stop_tid] = "idle"
            workers = [phone, desk]
            past = []
            submitted = set()
            for turn in range(32):
                start = len(server.writes)
                rng.shuffle(workers)
                sender, other = workers
                # The Mac may have replaced an agent with a shell.
                origin = rng.choice(("ready", "ready", "ready", "ready", "picker:mac", "shell"))
                shell = origin == "shell"
                server.drafts.pop(OTHER, None)
                server.panes[OTHER] = pane(OTHER, None if shell else "claude")
                server.change(OTHER, "idle", origin, notify=False)
                server.change(stop_tid, "working", "running", notify=False)
                fp = "vote" + str(turn % 3)
                server.change(text="approve:" + fp)
                seen = [w.prompt(fp) for w in workers]
                # Sometimes the same dialog recurs after a Mac keystroke.
                stale = rng.randrange(4) == 0
                if stale:
                    server.change(status="idle", text="mac dismissed", notify=False)
                    other.act("stop", "rejected", "not_running")
                    server.change(text="approve:" + fp)
                text = f"body_{turn}"
                recipient = hashlib.sha256(line([OTHER, "w1:pb", "claude", False, "id", OTHER]).rstrip()).hexdigest()
                req = dict(id=OTHER, text=text, agent="claude", key=recipient, madeAt=stamp(),
                           mode="submit", nonce=f"send_{turn:04}")
                stop_key = f"stop_{turn:04}"
                calls = [(sender, "send", req), (other, "stop", dict(id=stop_tid, nonce=stop_key))]
                for i, w in enumerate(workers):
                    p = seen[i]
                    calls.append((w, "answer", dict(prompt=p["id"], fp=p["fp"], option="yes",
                                                     nonce=f"vote_{turn:04}_{i}")))
                rng.shuffle(calls)
                for w, kind, data in calls:
                    w.issue(kind, **data)
                count += len(calls)
                if origin == "ready":
                    eventually(lambda: server.drafts.get(OTHER) == text)
                    # Between paste and Enter the foreground can disappear,
                    # or a picker can take over the input field.
                    mutation = rng.randrange(5)
                    if mutation == 0:
                        server.change(OTHER, "done", "picker:local")
                    if mutation == 1:
                        server.panes[OTHER] = pane(OTHER, None)
                        server.change(OTHER, "idle", "$")
                if turn % 6 == 2:
                    victim = rng.choice(workers)
                    victim.finish(kill=True)
                    victim.start()
                    count += 1
                for _ in range(65):
                    w, kind, data = rng.choice(calls)
                    op = rng.randrange(10)
                    if op == 0:
                        w.send("conn.close")
                        w.open()
                    elif op == 1:
                        server.event("pane.updated")
                    elif op == 2:
                        w.send("ping", t=count)
                    elif op <= 4:
                        w.send("outcome", nonces=[data["nonce"]])
                    elif op == 5 and past:
                        # The client still shows an earlier identical card.
                        old = rng.choice(past)
                        w.issue("answer", prompt=old["id"], fp=old["fp"], option="yes",
                                nonce=f"stale_{count:05}")
                    else:
                        w.issue(kind, **data)
                    count += 1

                # Let the partial picker finish painting as a parsed
                # dialog instead of burning a two-second timeout per turn.
                if server.screens[OTHER].startswith("picker:"):
                    server.change(OTHER, "done", "approve:local")
                # Collect final outcomes, including those lost to disconnect.
                final = {}
                for w, kind, data in calls:
                    key = data["nonce"]
                    deadline = clock() + 4
                    while True:
                        w.send("outcome", nonces=[key])
                        msg = w.get("result", lambda m:m["nonce"] == key)
                        if msg["status"] != "pending":
                            final[key] = msg["status"]
                            break
                        assert clock() < deadline
                        time.sleep(.02)
                for w in workers:
                    w.ping(.5)
                writes = server.writes[start:]
                votes = stops = enters = 0
                for tid, screen, agent, method, params in writes:
                    if tid == TID:
                        assert not stale and screen == "approve:" + fp and params.get("keys") == ["enter"]
                        votes += 1
                    elif tid == stop_tid:
                        assert params.get("keys") == ["esc"] and screen == "running"
                        stops += 1
                    else:
                        assert tid == OTHER and agent == "claude" and screen == "ready"
                        if method == "pane.send_text":
                            assert params["text"] == "\x1b[200~" + text + "\x1b[201~" and text not in submitted
                            submitted.add(text)
                        else:
                            assert params.get("keys") == ["enter"] and text in submitted
                            enters += 1
                assert votes <= 1 and stops <= 1 and enters <= 1
                assert sum(s == "delivered" for k,s in final.items() if k.startswith("vote_")) <= votes
                assert final[stop_key] != "delivered" or stops == 1
                assert final[req["nonce"]] != "delivered" or enters == 1
                past.extend(seen)
                server.drafts.clear()  # Mac user clears any unsubmitted draft.
                server.change(status="idle", text="ready")
            assert submitted and len(server.writes) > 32
            return f"{count} operations, seed {seed}"
    except Exception:
        print(f"randomized failure seed {seed}, operation {count}", flush=True)
        raise


def main():
    sys.modules["run_worker"] = sys.modules[__name__]
    sys.path.insert(0, str(HERE))
    from launch_cases import cases as launches
    from look_cases import cases as settings
    from load_cases import cases as load
    from tap_cases import tap_latency, launch_scans, busy_window, feed_sweep, passive_progress
    from daily_cases import cases as daily
    cases = [launch_timeout, randomized, open_dialog, scrolled_send, record_timeout, busy_timeout, busy_with_draft,
             interrupted_choices, confirmation, quick_confirmation, timeout, launch_redraw, dialog_race, launch_dialog, between_steps,
             *load, tap_latency, launch_scans, busy_window, feed_sweep, passive_progress, arbiter, launch_crash,
             latency, shell_redraw, blank_timeout, redraw_checks, picker_redraw, launch_settled,
             crew_background, crew_cards, crew_messages, events,
             reconnect, safety, recheck, sends, ledger, crash,
             terminal, concealed_history, concealed_live, pages, live_page, lost_open, retry_open, turn_previews, active_record,
             picture_only, active_wal, busy_open,
             validation, ordering, privacy,
             immediate_close, close_in_resolve, close_after_paste, terminate_reserved, launch_without_ref, launch_path,
             session_folder,
             reopen_ledger, match_whitespace, outcome_scope, peek, peek_scope, fidelity,
             idle_prompt, new_session, unusable_records, session_titles,
             crew_detail, crew_replaced, crew_failure, crew_slow, crew_agy,
             launch_text, launch_disconnect, launch_retry, launch_uncertain,
             recipient, appearance, status_transition, newborn, goes_on,
             toggles, several_choices, echo_time, ledger_limit, pending,
             terminal_views, remote_keys, one_line, aside_stop, simultaneous_stop, odd_editor, vanished_pane, other_editor, addressed_paste,
             close_session, *daily, *launches, *settings]
    start = clock()
    # These hold the bridge to tenths of a second. Among sixteen others they
    # would measure the crowd, so they run afterwards, a few at a time.
    timed = {"send_drafts", "child_menus", "close_limits", "foreground", "coalescing", "dormant",
             "tap_latency", "launch_scans", "busy_window", "feed_sweep", "passive_progress",
             "cold_fast", "cold_slow", "cold_unreachable", "first_screens", "hung_screen", "reconnect_lost",
             "unavailable", "turn", "resize",
             "incomplete_question", "cut_editor", "aged_limit", "latency", "blank_timeout", "launch_dialog",
             "timeout", "turn_previews", "active_record", "active_wal", "crew_messages", "arbiter",
             "quick_confirmation", "toggles"}
    unknown = timed - {case.__name__ for case in cases}
    assert not unknown, unknown
    failures = []
    for workers, group in ((16, [c for c in cases if c.__name__ not in timed]),
                           (3, [c for c in cases if c.__name__ in timed])):
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for case, job in [(case, pool.submit(case)) for case in group]:
                try:
                    detail = job.result()
                    print("PASS", case.__name__, detail or "")
                except Exception as exc:
                    print("FAIL", case.__name__, exc)
                    failures.append(exc)
    if failures:
        raise ExceptionGroup("worker tests", failures)
    print(f"{len(cases)} groups passed in {clock()-start:.2f}s")


if __name__ == "__main__":
    if sys.argv[1:] in (["--worker"], ["--real-worker"]):
        assert Path(os.environ["HERDR_SOCKET_PATH"]).parent == Path(os.environ["HOME"])
        assert Path(os.environ["HOME"]).parent == Path(os.environ["HERDR_LINK_TEST_TMP"])
        sys.path.insert(0, str(BRIDGE))
        import codex_host

        async def start_codex(cwd, pane_id, herdr_socket, full_access):
            # The launch worker must never enter the user's login shell.
            mode = os.getenv("TEST_CODEX_HOST")
            if mode is not None:
                assert mode in ("remote", "fallback")
                home = Path(os.environ["HOME"])
                with (home / "host-starts").open("a") as record:
                    print(json.dumps([str(cwd), pane_id, str(herdr_socket), full_access]), file=record)
                if mode == "remote":
                    return "unix://" + os.environ["HERDR_LINK_CODEX_DIR"] + "/123456abcdef.sock"

        async def grant(address, sid, cwd):
            assert json.loads((Path(os.environ["HOME"]) / "host-starts").read_text().splitlines()[-1])[0] == cwd
            return address.endswith("/123456abcdef.sock")

        import codex_server
        codex_host.start, codex_server.grant = start_codex, grant
        if sys.argv[1:] == ["--real-worker"]:
            if "TEST_ANYWHERE" in os.environ:
                import history
                history.TEMPORARY = ()
            runpy.run_path(str(BRIDGE / "worker.py"), run_name="__main__")
            sys.exit()
        # Only Claude has simulated jobs. The other readers must confirm
        # an empty roster, since a failed import cannot authorize close.
        def empty_crew(sid, roots):
            return SimpleNamespace(poll=lambda: None, counts=dict, close=lambda: None)
        sys.modules["crew_agy"] = SimpleNamespace(AgyCrew=empty_crew, CodexCrew=empty_crew)
        sys.modules["crew"] = None if "FAKE_NO_CREW" in os.environ else SimpleNamespace(Crew=Crew)
        sys.modules["feed"] = SimpleNamespace(open_feed=Feed, Roots=SimpleNamespace,
                                              FeedUnavailable=FeedUnavailable)
        sys.modules["prompts"] = SimpleNamespace(Screen=SimpleNamespace, undock=lambda ansi, agent=None, **kw: (ansi, None), unfill=lambda ansi: ansi, parse=parse, ready=ready,
                                                 startup_echo=lambda agent, rows: False,
                                                 codex_splash=lambda view: False,
                                                 selections=selections, composer=composer, draft=composer, clear=clear,
                                                 placeholder=lambda text: text.startswith("[Pasted"),
                                                 widest=lambda text: 0, has_queue=lambda view: False,
                                                 agy_media=lambda view, **kw: 0,
                                                 navigation=lambda agent, parsed, view, **kw: None,
                                                 command_echo=lambda agent, view, text: composer(agent, view) == text,
                                                 holds=lambda agent, view, text: composer(agent, view) == text,
                                                 looks_open=looks_open,
                                                 browsing=lambda agent, view: False, own_page=lambda agent, view: False,
                                                 framed=lambda agent, view: view.text.startswith("picker:odd"),
                                                 away=lambda agent, view: view.text.startswith("aside"),
                                                 elsewhere=lambda agent, view: view.text == "subagent",
                                                 live_lines=lambda agent, view: view.text.splitlines())
        if "TEST_HOOKS" in os.environ:
            sys.path.insert(0, str(BRIDGE))
            import arbiter
            import ledger
            home = Path(os.environ["HOME"])
            if (home / "stopped").exists():
                import herdr
                def stopped(p):
                    if (home / "slow_scan").exists():
                        time.sleep(.6)
                    return 222, 333, p["kind"]
                herdr.stopped = stopped
                herdr.stopped_child = lambda *args: not (home / "stopped").read_text()
            if (home / "provisional").exists():
                import inbox
                apply_snapshot = inbox.Inbox.apply

                def behind(self, panes, hints):
                    if not (home / "caught_up").exists():
                        panes[TID]["agent_session"] = None
                    apply_snapshot(self, panes, hints)
                inbox.Inbox.apply = behind
            if (home / "pause_claim").exists():
                sync = os.fsync
                def observed_sync(fd):
                    sync(fd)
                    if os.pread(fd, 512, 0).startswith(b"{") and b'"answeredAt"' in os.pread(fd, 512, 0):
                        (home / "synced").touch()
                os.fsync = observed_sync
                claim = arbiter.Record.claim

                def paused_claim(*args):
                    claim(*args)
                    rpc("test.claim")
                arbiter.Record.claim = paused_claim
            if (home / "pause_manual").exists():
                original_open = arbiter.open_file

                def delayed_open(tid, suffix):
                    if tid == TID and suffix == ".lock":
                        rpc("test.claim")
                    return original_open(tid, suffix)
                arbiter.open_file = delayed_open
            finish = ledger.Ledger.finish
            outcomes = ledger.Ledger.outcomes
            def interrupted_finish(*args):
                if (home / "fail_finish").exists() and not (home / "write_ok").exists():
                    raise OSError()
                return finish(*args)
            def interrupted_query(*args):
                if (home / "fail_query").exists() and not (home / "read_ok").exists():
                    raise OSError()
                return outcomes(*args)
            ledger.Ledger.finish = interrupted_finish
            ledger.Ledger.outcomes = interrupted_query
        if "TEST_MONITOR" in os.environ:
            sys.path.insert(0, str(BRIDGE))
            import worker
            import usage

            class Measured(worker.Worker):
                peak = 0
                largest = 0

                def send(self, msg, *args, **kwargs):
                    if msg["type"] == "pong":
                        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                        msg = dict(msg, peak=self.peak, largest=self.largest,
                                   rss=rss if sys.platform == "darwin" else rss * 1024)
                    self.largest = max(self.largest, len(msg.get("items", [])))
                    sent = super().send(msg, *args, **kwargs)
                    self.peak = max(self.peak, self.queued)
                    return sent

            worker.Worker = Measured
            usage.rows = lambda: rpc("test.account").get("usage", [])
            worker.asyncio.run(worker.main())
        else:
            runpy.run_path(str(BRIDGE / "worker.py"), run_name="__main__")
    elif sys.argv[1:2] == ["--controller"]:
        controller()
    else:
        main()

