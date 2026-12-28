"""A private fake Herdr. The real socket and user records are never used."""
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import shutil
import socketserver
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tomllib
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
DESK = HERE.parent / "desk"
sys.path.insert(0, str(DESK))
import live
import live_window as window
import runtime


class World:
    def __init__(self):
        self.calls = []
        self.zoomed = False
        self.child_pid = None
        self.expiring = {}
        self.focus = "w:one"
        self.rect = dict(width=180, height=40)
        self.panes = {name: dict(pane_id=name, terminal_id="term_" + name[2:], tab_id=name + "-tab",
                      workspace_id="w", agent=agent, agent_session=dict(kind="id", value="orchard"))
                      for name, agent in (("w:one", "codex"), ("w:two", "claude"))}

    def api(self, method, **params):
        self.calls.append((method, params))
        if method == "session.snapshot":
            return dict(snapshot=deepcopy(dict(focused_pane_id=self.focus, panes=list(self.panes.values()),
                        tabs=[], workspaces=[], layouts=[dict(zoomed=self.zoomed, panes=[dict(pane_id=k, rect=self.rect)
                                                                   for k in self.panes])])))
        if method == "pane.split":
            assert not params["focus"]
            owner = params["target_pane_id"]
            name = owner + "-live"
            assert name not in self.panes
            pane = dict(pane_id=name, workspace_id="w", tab_id=owner + "-tab",
                        terminal_id="term_" + name[2:], tokens={})
            self.panes[name] = pane
            return dict(pane=pane)
        if method == "pane.process_info":
            return dict(process_info=dict(shell_pid=self.child_pid))
        if method == "pane.report_metadata":
            if params.get("ttl_ms"):
                self.expiring[params["pane_id"]] = params["ttl_ms"]
            self.panes[params["pane_id"]]["tokens"].update(params["tokens"])
        elif method == "pane.close":
            assert self.panes[params["pane_id"]]["tokens"]["hd_live"] == "1"
            del self.panes[params["pane_id"]]
        elif method != "notification.show":
            raise AssertionError(method)
        return {}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline())
        answer = self.server.world.api(request["method"], **request["params"])
        self.wfile.write(json.dumps(dict(result=answer, id=request["id"])).encode() + b"\n")


class Window(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.enterContext(patch.object(runtime, "api", self.world.api))

    def test_toggle_split_mark_focus_and_skip(self):
        world = self.world
        pid = window.change("toggle")
        method, split = world.calls[1]
        self.assertEqual((method, split["direction"], split["target_pane_id"]), ("pane.split", "right", world.focus))
        self.assertEqual(round((1-split["ratio"])*180), 76)
        self.assertEqual(split["env"]["HD_LIVE_FOR"], world.focus)
        self.assertEqual(world.panes[pid]["tokens"], dict(hd_live="1", hd_live_for="w:one", hd_live_tid="term_one",
                                                        hd_live_own="term_one-live"))
        self.assertEqual(len(runtime.snapshot()["panes"]), 2)
        raw = world.api("session.snapshot")["snapshot"]
        self.assertEqual(set(live.herdr._panes(raw)), {"term_one", "term_two"})
        self.assertEqual(len(runtime.collect(raw, runtime.quick_state)), 2)
        window.change("open", world.focus)
        self.assertEqual(window.beside(world.focus, "term_one", "codex", "orchard"), "there")
        self.assertIn(pid, world.panes)
        second = window.change("open", "w:two")
        self.assertEqual(world.focus, "w:one")
        window.change("toggle")
        self.assertNotIn(pid, world.panes)
        self.assertIn(second, world.panes)
        world.focus = second
        window.change("toggle")
        self.assertNotIn(second, world.panes)
        self.assertFalse(any(method.startswith("pane.send") for method, _ in world.calls))

    def test_close_only_the_exact_owner(self):
        pid = window.change("toggle")
        world = self.world
        world.panes["w:one"]["terminal_id"] = "term_new"
        window.change("close", "w:one")
        self.assertIn(pid, world.panes)
        world.panes["w:one"]["terminal_id"] = "term_one"
        world.panes[pid]["agent"] = "codex"
        window.change("close", "w:one")
        self.assertIn(pid, world.panes)
        world.panes[pid].pop("agent")
        window.change("close", "w:one")
        self.assertNotIn(pid, world.panes)

    def test_geometry_notification_and_automatic_open(self):
        self.assertIsNone(window.placement(400, 23))
        self.assertEqual(window.placement(123, 24), ("down", .55))
        self.assertEqual(window.placement(300, 30), ("right", .7))
        self.assertEqual(window.placement(150, 24), ("right", .58))
        world = self.world
        world.rect.update(width=80)
        self.assertEqual(window.beside(world.focus, "term_one", "codex", "orchard"), "room")
        window.change("open", world.focus)
        self.assertEqual(next(p["direction"] for method, p in world.calls if method == "pane.split"), "down")
        world.rect.update(height=20)
        self.assertIsNone(window.change("open", "w:two"))
        self.assertEqual(world.calls[-1][0], "notification.show")
        self.assertIn("24", world.calls[-1][1]["body"])
        world.rect.update(width=180, height=30)
        self.assertEqual(window.beside("w:two", "term_two", "agy", "orchard"), "gone")
        world.panes["w:two"]["agent"] = "agy"
        self.assertEqual(window.beside("w:two", "term_two", "agy", "orchard"), "gone")
        world.focus = "w:two"
        world.zoomed = True
        self.assertEqual(window.beside("w:two", "term_two", "agy", "orchard"), "room")
        world.zoomed = False
        self.assertEqual(window.beside("w:two", "term_two", "agy", "orchard"), "opened")

    def test_auto_rechecks_all_queued_fields(self):
        p = self.world.panes[self.world.focus]
        for field, value in (("agent", "agy"), ("terminal_id", "term_new"),
                             ("agent_session", dict(value="changed")), ("agent_session", None),
                             ("agent_status", "stopped")):
            with self.subTest(field=field), patch.dict(p, {field: value}):
                self.assertEqual(window.beside("w:one", "term_one", "codex", "orchard"), "gone")
        self.assertEqual(window.beside("w:one", "term_one", "codex", None), "gone")
        self.assertEqual(window.beside("w:gone", "term_one", "codex", "orchard"), "gone")
        self.assertFalse(any(m == "pane.split" for m, _ in self.world.calls))
        p["agent_session"] = None
        self.assertEqual(window.beside("w:one", "term_one", "codex", None), "opened")
        self.assertEqual(window.beside("w:one", "term_one", "codex", None), "there")

    def test_foreign_and_old_marks_leave_pane_visible_and_intact(self):
        w = self.world
        pid = window.change("toggle")
        w.focus = pid
        for own in (None, "term_other"):
            with self.subTest(own=own):
                tokens = w.panes[pid]["tokens"]
                tokens.pop("hd_live_own", None)
                if own:
                    tokens["hd_live_own"] = own
                self.assertFalse(runtime.live(w.panes[pid]))
                self.assertEqual(runtime.current(runtime.snapshot())["pane_id"], pid)
                self.assertIn("term_one-live", live.herdr._panes(w.api("session.snapshot")["snapshot"]))
                window.change("toggle")
                window.change("close", "w:one")
                self.assertIn(pid, w.panes)

    def test_reuse_between_split_and_mark(self):
        w = self.world
        def race(method, **params):
            result = deepcopy(w.api(method, **params))
            if method == "pane.split":
                w.panes[result["pane"]["pane_id"]]["terminal_id"] = "term_reused"
            return result
        with patch.object(runtime, "api", race):
            window.change("toggle")
        self.assertFalse(any(m in ("pane.report_metadata", "pane.close") for m, _ in w.calls))

    def test_unconfirmed_boot_mark_expires(self):
        pid = window.change("toggle")
        self.assertIn(pid, self.world.expiring)
        self.assertTrue(0 < self.world.expiring[pid] <= 5000)
        self.world.child_pid = os.getpid() + 1
        self.assertFalse(window.mark(pid, "w:one", "term_one"))
        self.assertEqual(sum(m == "pane.report_metadata" for m, _ in self.world.calls), 1)

    def test_launch_reference_is_not_input_focus(self):
        w = self.world
        w.focus = window.change("toggle")
        snapshot = runtime.snapshot()
        self.assertEqual(snapshot["companions"], {w.focus: "w:one"})
        self.assertIsNone(runtime.current(snapshot))
        self.assertEqual(snapshot["focused_pane_id"], w.focus)
        def creating(method, **params):
            if method == "tab.create":
                self.assertEqual(params["workspace_id"], "w")
                raise StopIteration
            return w.api(method, **params)
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, "ROOT", Path(tmp)), \
                patch.object(runtime, "api", creating), self.assertRaises(StopIteration):
            runtime.open_home()
        w.panes["w:one"]["terminal_id"] = "term_new"
        self.assertFalse(runtime.snapshot()["companions"])

    def test_legacy_launch_from_live(self):
        self.world.focus = window.change("toggle")
        raw = self.world.api("session.snapshot")["snapshot"]
        code = """
import sys, json
sys.path.insert(0, sys.argv[1])
import phone_api as phone, runtime
from unittest.mock import Mock
phone.emit = Mock()
data = json.load(sys.stdin)
runtime.api = lambda method: json.loads(json.dumps(data))
runtime.task_state = lambda pane: "shell"
assert len(runtime.collect(data["snapshot"])) == 2
assert runtime.current(runtime.snapshot()) is None
client = object.__new__(phone.Client)
client.seen, client.attach = [], Mock()
runtime.launch = Mock(return_value="w:two")
client.action(dict(type="launch", kind="shell", cols=80, rows=24, nonce="a"))
assert runtime.launch.call_args.args[0]["pane_id"] == "w:one"
data["snapshot"]["panes"][0]["terminal_id"] = "term_new"
assert runtime.reference(runtime.snapshot()) is None
data["snapshot"]["panes"][-1]["terminal_id"] = "term_other"
assert runtime.current(runtime.snapshot())["terminal_id"] == "term_other"
assert len(runtime.collect(data["snapshot"])) == 3
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", code, HERE.parents[1]/"desk"],
                       input=json.dumps(dict(snapshot=raw)), text=True, check=True)

    @unittest.skipUnless(shutil.which("swiftc"), "requires Swift")
    def test_panel_context_and_focus(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            root = Path(tmp)
            source = root / "main.swift"
            source.write_text("""
import Foundation
let snapshot = try Herdr(path: CommandLine.arguments[1]).snapshot()
print(snapshot.items.count, snapshot.context?.id ?? "-", snapshot.focused?.id ?? "-")
""")
            binary = root / "check"
            subprocess.run(["swiftc", "-module-cache-path", root/"cache", HERE.parent/"panel/API.swift",
                            source, "-o", binary], check=True, timeout=90)
            server = self.enterContext(socketserver.UnixStreamServer(str(root/"socket"), Handler))
            server.world = w = self.world
            thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
            thread.start()
            def read():
                return subprocess.check_output([binary, server.server_address], text=True, timeout=5).strip()
            try:
                w.focus = window.change("toggle")
                self.assertEqual(read(), "2 w:one -")
                w.panes["w:one"]["terminal_id"] = "term_new"
                self.assertEqual(read(), "2 - -")
                w.panes[w.focus]["terminal_id"] = "term_reused"
                self.assertEqual(read(), "3 w:one-live w:one-live")
            finally:
                server.shutdown()
                thread.join(1)

    def test_follow_lifetime_and_terminal_reuse(self):
        world = self.world
        def panes():
            return live.herdr._panes(world.api("session.snapshot")["snapshot"])
        with (patch.object(live.herdr, "snapshot", panes), patch.object(live, "Live", side_effect=lambda *args: args),
              patch.object(live.time, "monotonic", side_effect=[0, 5, 11])):
            source = live.Source(world.focus)
            self.assertEqual(source(), ("codex", "orchard"))
            self.assertIs(source(), source())
            p = world.panes[world.focus]
            p["agent"] = None
            self.assertIsInstance(source(), live._Waiting)
            p.update(agent="antigravity-cli", agent_session=dict(kind="id", value="next"))
            self.assertEqual(source(), ("agy", "next"))
            p["agent_status"] = "stopped"
            self.assertIsInstance(source(), live._Waiting)
            self.assertIsNone(source())
            p["terminal_id"] = "term_reused"
            self.assertIsNone(source())
            del world.panes[world.focus]
            self.assertIsNone(source())

    def test_installed_key_and_zsh_bootstrap_on_private_socket(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            home = Path(tmp)
            desk = home / ".config/herdr/desk"
            shutil.copytree(DESK, desk, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(HERE.parents[1] / "bridge", desk / "bridge",
                            ignore=shutil.ignore_patterns("tests", "__pycache__"))
            server = self.enterContext(socketserver.UnixStreamServer(str(home / "socket"), Handler))
            server.world = self.world
            thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
            thread.start()
            try:
                env = dict(HOME=str(home), PATH="/opt/homebrew/bin:/usr/bin:/bin", HERDR_SOCKET_PATH=server.server_address)
                keys = tomllib.loads((DESK.parent / "config.toml").read_text())["keys"]["command"]
                binding, = [k for k in keys if k["key"] == "prefix+f"]
                self.assertEqual(binding["description"], "Fugato Live")
                subprocess.run(["/bin/sh", "-c", binding["command"]], env=env, cwd=tmp, timeout=4, check=True)
                split = self.world.calls[1][1]
                self.assertEqual(split["env"]["ZDOTDIR"], str(desk / "live-boot"))
                env.update(split["env"], HERDR_PANE_ID="w:one-live")
                ours, theirs = pty.openpty()
                fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 70, 0, 0))
                page = subprocess.Popen(["/bin/zsh", "-l"], stdin=theirs, stdout=theirs, stderr=theirs,
                                        env=env | dict(TERM="xterm-256color"), cwd=tmp, start_new_session=True)
                self.world.child_pid = page.pid
                os.close(theirs)
                seen, until = b"", time.monotonic() + 8
                while "还没有派出".encode() not in seen and time.monotonic() < until:
                    if select.select([ours], [], [], .2)[0]:
                        seen += os.read(ours, 65536)
                self.assertIn("还没有派出".encode(), seen)
                self.assertNotIn(b"Traceback", seen)
                os.write(ours, b"q")
                while page.poll() is None and time.monotonic() < until + 5:     # a terminal always reads
                    if select.select([ours], [], [], .1)[0]:
                        try:
                            seen += os.read(ours, 65536)
                        except OSError:
                            break
                self.assertEqual(page.wait(2), 0)
                self.assertIn(b"\x1b[?1049l", seen)
                os.close(ours)
                marks = [p for m, p in self.world.calls if m == "pane.report_metadata"]
                self.assertEqual(len(marks), 2)
                self.assertNotEqual(marks[0]["source"], marks[1]["source"])
                self.assertEqual(marks[0]["tokens"], marks[1]["tokens"])
                self.assertNotIn("ttl_ms", marks[1])
            finally:
                server.shutdown()
                thread.join(1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
