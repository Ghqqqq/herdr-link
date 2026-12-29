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
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
DESK = HERE.parent / "desk"
sys.path.insert(0, str(DESK))
import live
import desk
import live_window as window
import runtime
from conversations import Writer, read
from desktop_bridge import handoff


class World:
    def __init__(self):
        self.calls = []
        self.zoomed = False
        self.child_pid = None
        self.confirm = True
        self.processes = {}
        self.starting = set()
        self.agents = []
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
                        agents=self.agents, tabs=[], workspaces=[], layouts=[dict(zoomed=self.zoomed, panes=[dict(pane_id=k, rect=self.rect)
                                                                   for k in self.panes])])))
        if method == "pane.split":
            assert not params["focus"]
            owner = params["target_pane_id"]
            name = owner + "-live"
            while name in self.panes:
                name += "2"
            assert name not in self.panes
            pane = dict(pane_id=name, workspace_id="w", tab_id=self.panes[owner]["tab_id"],
                        terminal_id="term_" + name[2:], tokens={})
            self.panes[name] = pane
            env = params["env"]
            argv = ["python3", "-I", "-B", str(Path(env["ZDOTDIR"]).parent/"live.py"), "--pane", owner]
            if env.get("HD_LIVE_TICKET"):
                argv += ["--terminal", env["HD_LIVE_TID"], "--ticket", env["HD_LIVE_TICKET"]]
            pid = 100+len(self.panes)
            self.processes[name] = dict(pane_id=name, shell_pid=pid, foreground_process_group_id=pid,
                                        foreground_processes=[dict(pid=pid, name="Python", argv=argv)])
            if self.confirm:
                pane["tokens"] = dict(hd_live="1", hd_live_for=owner, hd_live_tid=env["HD_LIVE_TID"],
                                      hd_live_own=pane["terminal_id"], hd_live_at=str(int(time.time())))
            else:
                self.starting.add(name)
            return dict(pane=pane)
        if method == "pane.process_info":
            info = deepcopy(self.processes.get(params["pane_id"], {}))
            if self.child_pid is not None and "shell_pid" in info:       # our own page, not its owner
                info["shell_pid"] = info["foreground_process_group_id"] = self.child_pid
                info["foreground_processes"][0]["pid"] = self.child_pid
            elif params["pane_id"] in self.starting and info:
                info["foreground_processes"][0].update(name="zsh", argv=["-zsh"])
            return dict(process_info=info)
        if method == "pane.report_metadata":
            if params.get("ttl_ms"):
                self.expiring[params["pane_id"]] = params["ttl_ms"]
            self.panes[params["pane_id"]]["tokens"].update(params["tokens"])
        elif method == "pane.close":
            raise AssertionError("only the page itself can exit")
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
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.socket = folder/"fake"
        self.socket.touch()
        self.installed = folder/"desk/live.py"
        self.installed.parent.mkdir()
        self.installed.touch()
        self.enterContext(patch.dict(os.environ, HERDR_DESK_STATE=str(folder)))
        self.enterContext(patch.object(runtime, "SOCK", str(self.socket)))
        self.enterContext(patch.object(live.herdr, "SOCKET", str(self.socket)))
        self.enterContext(patch.object(runtime, "api", self.world.api))
        self.wait = window._wait
        self.enterContext(patch.object(window, "_wait", self.answer))

    def answer(self, ticket, until):
        # The fake child receives the file event, just like the real PTY test.
        r = window.records()[ticket]
        with patch.object(window.os, "getpid", return_value=r["leader"]):
            self.assertTrue(window.requested(ticket))
        self.world.panes.pop(r["child"])

    def restart(self):
        other = self.socket.with_name("new")
        other.touch()
        other.replace(self.socket)
        for p in self.world.panes.values():
            if "hd_live_at" in p.get("tokens", {}):
                p["tokens"]["hd_live_at"] = "1"

    def test_filters_only_use_a_fresh_mark(self):
        w = self.world
        pid = window.change("toggle")
        p = w.panes[pid]
        tokens = p["tokens"]
        w.calls.clear()
        for stamp, title, hidden in ((str(int(time.time())), "", True), ("1", "", False),
                                     ("bad", "Fugato Live", False), (str(int(time.time())+900), "", False),
                                     (None, "zsh", False), (None, "Fugato Live", True)):
            with self.subTest(stamp=stamp, title=title):
                tokens.pop("hd_live_at", None)
                if stamp is not None:
                    tokens["hd_live_at"] = stamp
                p["terminal_title_stripped"] = title
                self.assertEqual(runtime.current(runtime.snapshot(), pid) is None, hidden)
                raw = w.api("session.snapshot")["snapshot"]
                self.assertEqual(p["terminal_id"] not in live.herdr._panes(raw), hidden)
        tokens["hd_live_at"] = str(int(time.time()))
        for agent in (dict(agent="codex"), dict(launch_pending=True)):
            w.agents = [dict(agent, pane_id=pid)]
            self.assertIsNotNone(runtime.current(runtime.snapshot(), pid))
            self.assertIn(p["terminal_id"], live.herdr._panes(w.api("session.snapshot")["snapshot"]))
        self.assertFalse(any(m == "pane.process_info" for m, _ in w.calls))

    def test_unstamped_page_expires_on_restart_or_after_one_day(self):
        w = self.world
        pid = window.change("toggle")
        p = w.panes[pid]
        p["tokens"].pop("hd_live_at")
        p["terminal_title"] = "Fugato Live"
        w.processes[pid]["foreground_processes"][0].update(name="zsh", argv=["-zsh"])
        w.calls.clear()
        def check(hidden):
            self.assertEqual(runtime.current(runtime.snapshot(), pid) is None, hidden)
            self.assertEqual(p["terminal_id"] not in live.herdr._panes(w.api("session.snapshot")["snapshot"]), hidden)
        check(True)
        with patch.object(time, "time", return_value=self.installed.stat().st_ctime+86400):
            check(False)
        self.restart()
        check(False)
        stamp = int(time.time())
        p["tokens"]["hd_live_at"] = str(stamp)
        for age in (0, 50, 75):
            with patch.object(time, "time", return_value=stamp+age):
                check(age < 75)
        self.assertFalse(any(m == "pane.process_info" for m, _ in w.calls))

    def test_legacy_replacement_is_never_closed(self):
        w = self.world
        pid = window.change("toggle")
        proc, = w.processes[pid]["foreground_processes"]
        proc["argv"] = proc["argv"][:6]
        checks = 0
        def replace(method, **params):
            nonlocal checks
            answer = w.api(method, **params)
            if method == "pane.process_info":
                checks += 1
                if checks == 2:
                    proc.update(name="zsh", argv=["-zsh"])
            return answer
        with patch.object(runtime, "api", replace):
            window.change("toggle")
        self.assertIn(pid, w.panes)
        self.assertFalse(any(m == "pane.close" or m.startswith("pane.send") for m, _ in w.calls))
        self.assertTrue(any(m == "notification.show" for m, _ in w.calls))

    def test_discover_unmarked_installed_page_without_a_ticket(self):
        w = self.world
        pid = window.change("toggle")
        proc, = w.processes[pid]["foreground_processes"]
        proc["argv"] = proc["argv"][:6]
        w.panes[pid]["tokens"].clear()
        window._save({})
        self.assertEqual(window.beside(w.focus, "term_one", "codex", "orchard"), "there")
        window.change("toggle")
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 1)
        self.assertFalse(any(m == "pane.close" for m, _ in w.calls))

    def test_missing_process_answer_is_not_absence(self):
        w = self.world
        pid = window.change("toggle")
        for info in ({}, dict(shell_pid=103), dict(shell_pid=103, foreground_processes=[])):
            w.processes[pid] = info
            window.beside(w.focus, "term_one", "codex", "orchard")
            window.change("toggle")
            self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 1)
            self.assertIn(pid, w.panes)
        def missing(method, **params):
            if method != "pane.process_info":
                return w.api(method, **params)
        with patch.object(runtime, "api", missing):
            self.assertEqual(window.beside(w.focus, "term_one", "codex", "orchard"), "unknown")

    def test_reused_owner_id_is_a_different_terminal(self):
        w = self.world
        pid = window.change("toggle")
        w.panes[w.focus]["terminal_id"] = "term_new"
        self.assertEqual(window.beside(w.focus, "term_new", "codex", "orchard"), "opened")
        self.assertIn(pid, w.panes)
        self.assertEqual({r["terminal"] for r in window.records().values()}, {"term_one", "term_new"})
        self.assertEqual(window.beside(w.focus, "term_new", "codex", "orchard"), "there")

    def test_unresponsive_page_is_left_alone_and_cannot_act_late(self):
        w = self.world
        w.child_pid = os.getpid()
        pid = window.change("toggle")
        ticket, = window.records()
        def replaced(ticket, until):
            w.processes[pid]["foreground_processes"][0].update(name="zsh", argv=["-zsh"])
            self.wait(ticket, until)
        with patch.object(window, "_wait", replaced):
            start = time.monotonic()
            window.change("toggle")
        self.assertLess(time.monotonic()-start, 3)
        self.assertFalse(window.requested(ticket))
        self.assertIn(pid, w.panes)
        self.assertFalse(window.records()[ticket].get("closed"))
        self.assertTrue(any(m == "notification.show" for m, _ in w.calls))
        self.assertFalse(any(m == "pane.close" or m.startswith("pane.send") for m, _ in w.calls))

    def test_toggle_dismisses_the_current_conversation(self):
        w = self.world
        window.change("toggle")
        w.panes[w.focus]["agent_session"]["value"] = "next"
        window.change("toggle")
        self.assertEqual(runtime.snapshot()["live_closed"], [w.focus])
        w.panes[w.focus]["agent_session"]["value"] = "orchard"
        self.assertFalse(runtime.snapshot()["live_closed"])

    def test_dismissal_during_boot_uses_the_current_conversation(self):
        w = self.world
        w.confirm = False
        pid = window.change("toggle")
        w.panes[w.focus]["agent_session"]["value"] = "next"
        w.focus = pid
        window.change("toggle")
        self.assertEqual(runtime.snapshot()["live_closed"], ["w:one"])

    def test_unknown_process_in_another_tab_does_not_block_opening(self):
        w = self.world
        other = window.change("open", "w:two")
        def unavailable(method, **params):
            if method == "pane.process_info" and params["pane_id"] == other:
                raise OSError("other tab")
            return w.api(method, **params)
        with patch.object(runtime, "api", unavailable):
            self.assertIsNotNone(window.change("toggle"))

    def test_known_page_is_found_before_other_shells_in_a_busy_tab(self):
        w = self.world
        page = window.change("toggle")
        for i in range(10):
            pid = "shell"+str(i)
            w.panes[pid] = dict(pane_id=pid, terminal_id="term_"+pid, workspace_id="w", tab_id="w:one-tab")
        w.panes[page] = w.panes.pop(page)
        w.panes[page]["tokens"].clear()
        w.calls.clear()
        self.assertEqual(window.beside(w.focus, "term_one", "codex", "orchard"), "there")
        self.assertEqual([p["pane_id"] for m, p in w.calls if m == "pane.process_info"], [page])
        self.assertFalse(any(m == "pane.split" for m, _ in w.calls))

    def test_two_owners_of_one_conversation_and_current_dismissal(self):
        w = self.world
        w.panes["w:two"]["agent"] = "codex"
        first = window.change("open", w.focus)
        ticket, = window.records()
        second = window.change("open", "w:two")
        self.assertEqual({r["child"] for r in window.records().values()}, {first, second})
        with patch.object(window.os, "getpid", return_value=w.processes[first]["shell_pid"]):
            self.assertTrue(window.mark(first, w.focus, "term_one", ticket))
        w.panes[w.focus]["agent_session"]["value"] = "next"
        window.dismissed(ticket)
        self.assertEqual(runtime.snapshot()["live_closed"], [w.focus])
        self.assertIn(second, w.panes)

    def test_idle_herdr_budget(self):
        w = self.world
        w.child_pid = os.getpid()
        pid = window.change("open", w.focus)
        ticket, = window.records()
        w.panes["w:two"].update(agent="agy", agent_session=None)
        w.calls.clear()
        with (patch.object(live.herdr, "api", w.api), patch.object(live, "Live", side_effect=lambda *args: args),
              patch.object(live.time, "monotonic") as clock):
            source = live.Source(w.focus, "term_one", pid, ticket)
            for i in range(24):
                clock.return_value = 2.5*i
                self.assertEqual(source(), ("codex", "orchard"))
            self.assertLessEqual(len(w.calls), 6)
            self.assertFalse(any(p.get("pane_id") == "w:two" for _, p in w.calls))
            self.assertTrue(any(m == "pane.report_metadata" for m, _ in w.calls))

    def test_handoffs_share_one_deadline(self):
        book = {f"term_{i}": (f"p{i}", "claude", 35, "next") for i in range(15)}
        panes = [dict(terminal_id=t, pane_id=row[0], agent="claude") for t, row in book.items()]

        def probe(method, pane_id, timeout):
            time.sleep(.035)
            return dict(process_info=dict(pane_id=pane_id, foreground_process_group_id=42 if pane_id=="p1" else 35))

        with patch.object(runtime, "api", probe):
            runtime.verified(dict(panes=panes), book)
        self.assertEqual([p["pane_id"] for p in panes if p["desk_pending"]], ["p1"])
        self.assertNotIn("desk_session", panes[1])

    def test_slow_handoffs_rotate_without_late_results(self):
        book = {f"term_{i}": (f"p{i}", "claude", 35, "next") for i in range(10)}
        seen = set()

        def stalled(method, pane_id, timeout):
            seen.add(pane_id)
            time.sleep(timeout)
            raise TimeoutError

        with patch.object(runtime, "api", stalled):
            for _ in range(3):
                panes = [dict(terminal_id=t, pane_id=row[0], agent="claude") for t, row in book.items()]
                runtime.verified(dict(panes=panes), book)
                self.assertTrue(all(p["desk_pending"] for p in panes))
        self.assertEqual(seen, {row[0] for row in book.values()})

    def test_provider_conversation_is_shared_and_fenced_by_the_process(self):
        w = self.world
        owner = w.panes[w.focus]
        owner.update(agent="agy", foreground_process_group_id=333)
        w.processes[w.focus] = dict(pane_id=w.focus, terminal_id="term_one", foreground_process_group_id=333)
        file = self.socket.with_name("conversations.json")
        with file.open("w") as writer:
            file.chmod(0o600)
            fcntl.flock(writer, fcntl.LOCK_EX)
            json.dump(dict(server=window.generation(), panes={"term_one": [w.focus, "agy", 333, "next"]}), writer)
            writer.flush()
            snap = runtime.snapshot()
            row = runtime.current(snap, w.focus)
            card = dict(id="term_one", agent="agy", key=runtime.recipient(owner | {
                "agent_session": dict(kind="id", value="next")}), state="needs_you",
                prompt=dict(id="p1", fp="f1"), preview="进度", crew=dict(running=1))
            home = SimpleNamespace(live=True, cards={"term_one": card}, disputes={}, s_at=0, soon=lambda: None)
            with self.subTest("home"):
                self.assertEqual(desk.Desk.card_of(home, row | dict(kind="agy")), card)
            with patch.object(live, "Live", side_effect=lambda *args: args):
                source = live.Source(w.focus)
                with self.subTest("live"):
                    self.assertEqual(source(), ("agy", "next"))
                self.assertEqual(window._session(row), window._session(owner | {
                    "agent_session": dict(kind="id", value="next")}))
                w.processes[w.focus]["foreground_process_group_id"] = 444
                self.assertIsInstance(source(), live._Waiting)
                self.assertFalse(window._session(runtime.current(runtime.snapshot(), w.focus)))

    def test_worker_replacement_pauses_live_until_its_provider_confirms(self):
        w = self.world
        owner = w.panes[w.focus]
        owner.update(agent_session=None, foreground_process_group_id=333)
        w.processes[w.focus] = dict(pane_id=w.focus, foreground_process_group_id=333,
            foreground_processes=[dict(argv=["codex", "resume", "00000000-0000-0000-0000-000000000000"])])
        file = self.socket.with_name("conversations.json")
        pane = dict(owner, kind="codex", agent_session=dict(kind="id", value="current"))
        backend = SimpleNamespace(conversation="current")
        session = SimpleNamespace(target=SimpleNamespace(group=333), driver=SimpleNamespace(backend=backend), followed=None)
        inbox = SimpleNamespace(online=True, panes={"term_one": pane}, sessions=SimpleNamespace(panes={"term_one": session}))
        writer = Writer(runtime.SOCK, file)
        handoff(writer, inbox, live.herdr)
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        with patch.object(live, "Live", side_effect=lambda *args: args), patch.object(live.herdr, "_resumed") as argv:
            source = live.Source(w.focus)
            self.assertEqual(source(), ("codex", "current"))
            writer.stream.close()
            self.assertIsInstance(source(), live._Waiting)
            writer = Writer(runtime.SOCK, file)
            inbox.online = False
            inbox.panes = {}
            handoff(writer, inbox, live.herdr)
            self.assertEqual(read(runtime.SOCK)["term_one"], (w.focus, "codex", 333, None))
            self.assertIsInstance(source(), live._Waiting)
            inbox.online, inbox.panes = True, {"term_one": pane}
            backend.conversation = "next"
            handoff(writer, inbox, live.herdr)
            self.assertIsInstance(source(), live._Waiting, "the applied card is still for the old conversation")
            pane["agent_session"]["value"] = "next"
            handoff(writer, inbox, live.herdr)
            self.assertEqual(source(), ("codex", "next"))
            argv.assert_not_called()
            writer.stream.close()

    def test_the_file_outlives_a_second_home(self):
        file = self.socket.with_name("conversations.json")
        server, rows = window.generation(), {"term_one": ("w:one", "codex", 333, "pear")}
        first, second = Writer(runtime.SOCK, file), Writer(runtime.SOCK, file)
        self.addCleanup(lambda: first.stream.close())
        first.publish(server, rows)
        second.publish(server, rows)
        kept = file.stat().st_ino
        first.publish(server, rows)
        self.assertEqual(file.stat().st_ino, kept)  # one of them is enough
        second.stream.close()
        self.assertIsNone(read(runtime.SOCK, file)["term_one"][3])
        first.publish(server, rows)
        self.assertEqual(read(runtime.SOCK, file), rows)

    def test_a_new_process_does_not_inherit_the_last_conversation(self):
        file = self.socket.with_name("conversations.json")
        writer = Writer(runtime.SOCK, file)
        pane = dict(pane_id="w:one", kind="codex", agent_session=dict(kind="id", value="pear"))
        session = SimpleNamespace(target=SimpleNamespace(group=333), followed=None,
                                  driver=SimpleNamespace(backend=SimpleNamespace(conversation="pear")))
        inbox = SimpleNamespace(online=True, panes={"term_one": pane}, sessions=SimpleNamespace(panes={"term_one": session}))
        handoff(writer, inbox, live.herdr)
        self.addCleanup(lambda: writer.stream.close())
        self.assertEqual(read(runtime.SOCK, file)["term_one"], ("w:one", "codex", 333, "pear"))
        session.driver = SimpleNamespace()
        handoff(writer, inbox, live.herdr)
        self.assertEqual(read(runtime.SOCK, file)["term_one"], ("w:one", "codex", 333, None))
        session.target.group = 444  # started again, without a provider
        handoff(writer, inbox, live.herdr)
        self.assertFalse(read(runtime.SOCK, file))

    def test_unnamed_owner_only_probes_its_own_arguments(self):
        w = self.world
        w.child_pid = os.getpid()
        for i in range(60):
            name = w.focus if i == 0 else f"w:other{i}"
            w.panes[name] = dict(w.panes[w.focus], pane_id=name, agent="agy", agent_session=None,
                                 terminal_id="term_one" if not i else f"term_other{i}")
            sid = f"00000000-0000-0000-0000-{i:012d}"
            w.processes[name] = dict(pane_id=name, foreground_process_group_id=i+1,
                foreground_processes=[dict(argv=["agy", "--conversation", sid])])
        pid = window.change("open", w.focus)
        ticket, = window.records()
        w.calls.clear()
        with (patch.object(live.herdr, "api", w.api), patch.object(live.herdr, "_seen", {}),
              patch.object(live, "Live", side_effect=lambda *args: args),
              patch.object(live.time, "monotonic") as clock):
            source = live.Source(w.focus, "term_one", pid, ticket)
            for i in range(24):
                clock.return_value = 2.5*i
                self.assertEqual(source(), ("agy", "00000000-0000-0000-0000-000000000000"))
        self.assertEqual(len(w.calls), 10)
        self.assertEqual(sum(m == "session.snapshot" for m, _ in w.calls), 4)
        self.assertEqual([p["pane_id"] for m, p in w.calls if m == "pane.process_info"], [pid]+[w.focus]*4)

    def test_unnamed_codex_owner_keeps_named_reservations(self):
        w = self.world
        w.panes[w.focus].update(agent_session=None, terminal_title="Owner | work")
        w.panes["w:two"].update(agent="codex", agent_session=dict(kind="id", value="taken"))
        w.panes["w:three"] = dict(w.panes[w.focus], pane_id="w:three", terminal_id="term_three",
                                  terminal_title="Other | work")
        sessions = live.herdr.codex_sessions
        title = ("Owner", "work")
        with (patch.object(live.herdr, "api", w.api), patch.object(live.herdr, "_seen", {}),
              patch.object(live, "Live", side_effect=lambda *args: args),
              patch.object(sessions, "_windows", {}),
              patch.object(sessions, "_stores", return_value=SimpleNamespace(codex=[])),
              patch.object(sessions, "_lookup", return_value=({title: {"taken": "/work", "mine": "/work"}}, set())) as lookup):
            self.assertEqual(live.Source(w.focus)(), ("codex", "mine"))
            self.assertEqual(lookup.call_args.args[1], {title})
        self.assertEqual([p["pane_id"] for m, p in w.calls if m == "pane.process_info"], [w.focus])

    def test_shell_after_restart_is_never_hidden_or_closed(self):
        w = self.world
        pid = window.change("toggle")
        self.restart()
        w.processes[pid]["foreground_processes"][0].update(name="zsh", argv=["-zsh"])
        s = runtime.snapshot()
        self.assertIsNotNone(runtime.current(s, pid))
        self.assertFalse(s["companions"])
        self.assertTrue(s["live_restore"])
        window.change("restore", w.focus, s["live_restore"][w.focus])
        window.change("restore", w.focus, s["live_restore"][w.focus])
        self.assertEqual(len(runtime.snapshot()["companions"]), 1)
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 2)
        window.change("toggle")
        self.assertIn(pid, w.panes)
        self.assertFalse(any(m.startswith("pane.send") for m, _ in w.calls))

    def test_lost_tokens_and_restored_ids(self):
        w = self.world
        pid = window.change("toggle")
        self.restart()
        page = w.panes.pop(pid)
        page.update(pane_id="restored", tokens={})
        w.panes["restored"] = page
        w.processes["restored"] = dict(w.processes.pop(pid), pane_id="restored")
        self.assertIsNotNone(runtime.current(runtime.snapshot(), "restored"), "visible until the next fresh mark")
        self.assertEqual(window.beside(w.focus, "term_one", "codex", "orchard"), "there")
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 1)
        ticket, = window.records()
        with patch.object(window.os, "getpid", return_value=w.processes["restored"]["shell_pid"]):
            self.assertTrue(window.mark(pid, w.focus, "term_one", ticket))
        self.assertEqual(runtime.snapshot()["companions"], {"restored": w.focus})
        self.assertEqual(window.records()[ticket]["child"], "restored")
        w.processes["restored"] = {}
        w.panes["restored"]["terminal_id"] = "term_shell"
        self.assertIsNotNone(runtime.current(runtime.snapshot(), "restored"))
        window.change("close", w.focus)
        self.assertIn("restored", w.panes)

    def test_proof_is_required_again_at_close(self):
        w = self.world
        pid = window.change("toggle")
        info = w.processes[pid]
        w.panes[pid]["tokens"]["hd_live_at"] = "1"
        proc, = info["foreground_processes"]
        for change in (dict(foreground_processes=[proc, proc]), dict(shell_pid=12), dict(foreground_process_group_id=12),
                       dict(foreground_processes=[dict(proc, argv=["python3", "-I", "-B", "/elsewhere/live.py", "--pane", w.focus])]),
                       dict(terminal_id="term_reused"), dict(pane_id="w:two"), dict(foreground_processes=[])):
            with self.subTest(change=change), patch.dict(info, change):
                self.assertIsNotNone(runtime.current(runtime.snapshot(), pid))
                window.change("close", w.focus)
                self.assertIn(pid, w.panes)
        for agent in (dict(agent="codex"), dict(launch_pending=True)):
            w.agents = [dict(agent, pane_id=pid)]
            self.assertIsNotNone(runtime.current(runtime.snapshot(), pid))
            window.change("close", w.focus)
            self.assertIn(pid, w.panes)
        w.agents = []
        def race(method, **params):
            got = w.api(method, **params)
            if method == "pane.process_info":
                w.panes[pid]["terminal_id"] = "term_reused"
            return got
        with patch.object(runtime, "api", race):
            window.change("close", w.focus)
        self.assertIn(pid, w.panes)
        self.assertFalse(any(m == "pane.close" for m, _ in w.calls))

    def test_recycled_leader_and_last_moment_agent(self):
        w = self.world
        pid = window.change("toggle")
        w.child_pid = 777
        w.panes[pid]["tokens"]["hd_live_at"] = "1"
        self.assertIsNotNone(runtime.current(runtime.snapshot(), pid))
        window.change("close", w.focus)
        self.assertIn(pid, w.panes)
        w.child_pid = None
        checks = 0
        def race(method, **params):
            nonlocal checks
            result = w.api(method, **params)
            if method == "pane.process_info":
                checks += 1
                if checks == 2:
                    w.agents = [dict(pane_id=pid, launch_pending=True)]
            return result
        with patch.object(runtime, "api", race):
            window.change("close", w.focus)
        self.assertIn(pid, w.panes)

    def test_failed_process_check_is_visible_and_does_not_split(self):
        w = self.world
        pid = window.change("toggle")
        stamp = w.panes[pid]["tokens"].pop("hd_live_at")
        def unavailable(method, **params):
            if method == "pane.process_info":
                raise OSError("connection lost")
            return w.api(method, **params)
        with patch.object(runtime, "api", unavailable):
            self.assertIsNotNone(runtime.current(runtime.snapshot(), pid))
            with self.assertRaises(OSError):
                window.beside(w.focus, "term_one", "codex", "orchard")
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 1)
        w.panes[pid]["tokens"]["hd_live_at"] = stamp
        self.assertEqual(runtime.snapshot()["companions"], {pid: w.focus})

    def test_child_confirmation_and_mark_expiry(self):
        w = self.world
        w.confirm = False
        pid = window.change("open", w.focus)
        ticket = next(p["env"]["HD_LIVE_TICKET"] for m, p in w.calls if m == "pane.split")
        w.child_pid = os.getpid()
        self.assertEqual(window.beside(w.focus, "term_one", "codex", "orchard"), "starting")
        self.assertFalse(runtime.snapshot()["companions"])
        self.assertTrue(window.mark(pid, w.focus, "term_one", ticket))
        self.assertEqual(window.beside(w.focus, "term_one", "codex", "orchard"), "there")
        w.panes[pid]["tokens"].clear()
        self.assertIsNotNone(runtime.current(runtime.snapshot(), pid))
        self.assertTrue(window.mark(pid, w.focus, "term_one", ticket))
        self.assertEqual(runtime.snapshot()["companions"], {pid: w.focus})
        self.assertEqual(w.panes[pid]["tokens"]["hd_live"], "1")
        self.assertIn(pid, w.expiring)

    def test_close_during_startup_cancels_only_that_ticket(self):
        w = self.world
        w.confirm = False
        pid = window.change("toggle")
        ticket = next(p["env"]["HD_LIVE_TICKET"] for m, p in w.calls if m == "pane.split")
        window.change("toggle")
        w.child_pid = os.getpid()
        self.assertFalse(window.mark(pid, w.focus, "term_one", ticket))
        self.assertEqual(window.beside(w.focus, "term_one", "codex", "orchard"), "closed")
        self.assertIn(pid, w.panes)
        self.assertFalse(any(m == "pane.close" for m, _ in w.calls))

    def test_pre_ticket_mark_can_only_hide_the_installed_page(self):
        w = self.world
        pid = window.change("toggle")
        proc, = w.processes[pid]["foreground_processes"]
        proc["argv"] = proc["argv"][:6]
        w.panes[pid]["tokens"].pop("hd_live_at")
        w.panes[pid]["terminal_title"] = "Fugato Live"
        self.assertEqual(runtime.snapshot()["companions"], {pid: w.focus})
        proc["argv"][5] = "w:two"
        w.panes[pid]["terminal_title"] = "zsh"
        self.assertIsNotNone(runtime.current(runtime.snapshot(), pid))
        window.change("close", w.focus)
        self.assertIn(pid, w.panes)

    def test_cleanup_proves_even_an_orphan_again(self):
        w = self.world
        pid = window.change("toggle")
        del w.panes[w.focus]
        self.assertIn(pid, runtime.snapshot()["live_cleanup"])
        with patch.dict(w.panes[pid], launch_pending=True):
            window.change("clean", pid)
        self.assertIn(pid, w.panes)
        window.change("clean", pid)
        self.assertNotIn(pid, w.panes)

    def test_new_owner_and_explicit_close_do_not_restore(self):
        w = self.world
        pid = window.change("toggle")
        self.restart()
        w.processes[pid]["foreground_processes"][0].update(name="zsh", argv=["-zsh"])
        w.panes[w.focus]["agent_session"] = dict(kind="id", value="different")
        self.assertFalse(runtime.snapshot().get("live_restore"))
        w.panes[w.focus]["agent_session"]["value"] = "orchard"
        w.panes[w.focus]["terminal_id"] = "term_new"
        self.assertIn(w.focus, runtime.snapshot()["live_restore"])
        window.change("open", w.focus)
        window.change("toggle")
        self.restart()
        self.assertFalse(runtime.snapshot().get("live_restore"))

    def test_failed_boot_retries_once(self):
        w = self.world
        w.confirm = False
        def attempt():
            return window.beside(w.focus, "term_one", "codex", "orchard")
        with patch.object(window.time, "time", return_value=50):
            self.assertEqual(attempt(), "starting")
            self.assertEqual(attempt(), "starting")
            self.assertFalse(runtime.snapshot()["companions"])
        for now in (55, 60, 65):
            with patch.object(window.time, "time", return_value=now):
                attempt()
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 2)
        self.assertFalse(any(m == "pane.close" for m, _ in w.calls))

    def test_home_restore_after_disconnect_and_delayed_boot(self):
        w = self.world
        pid = window.beside(w.focus, "term_one", "codex", "orchard")
        self.assertEqual(pid, "opened")
        self.restart()
        w.processes["w:one-live"]["foreground_processes"][0].update(name="zsh", argv=["-zsh"])
        w.panes["w:one-live"]["tokens"].clear()
        w.confirm = False
        def ask(name, work, *args, **callbacks):
            result = work(*args)
            if "then" in callbacks:
                callbacks["then"](result)
        d = SimpleNamespace(live=True, stale=False, accompanied=None, beside_at=0, live_recheck={}, hands=SimpleNamespace(ask=ask),
                            has_room=lambda _: w.rect["width"] >= 124, settings=dict(fugato="on"))
        d.rows = [dict(who="a", pane_id=w.focus, terminal_id="term_one", kind="codex", crew=dict(running=1),
                       unsure=False, tab_id="w:one-tab", agent_session=dict(value="orchard"))]
        def refresh():
            d.s = runtime.snapshot()
            desk.Desk.accompany(d)
        w.rect["width"] = 100
        refresh()
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 1)
        w.rect["width"] = 180
        now = time.time()
        with patch.object(window.time, "time", return_value=now-5):
            refresh()
            refresh()
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 2)
        w.confirm = True
        with patch.object(window.time, "time", return_value=now):
            refresh()
            refresh()
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 3)
        self.assertEqual(len(runtime.snapshot()["companions"]), 1)
        self.assertFalse(any(m == "pane.close" for m, _ in w.calls))

    def test_home_does_not_probe_a_stalled_recovery_on_every_refresh(self):
        w = self.world
        pid = window.change("toggle")
        self.restart()
        w.processes[pid] = {}
        def ask(name, work, *args, **callbacks):
            work(*args)
            return True
        d = SimpleNamespace(live=False, stale=False, accompanied=None, live_recheck={}, hands=SimpleNamespace(ask=ask))
        for _ in range(24):
            d.s = runtime.snapshot()
            desk.Desk.accompany(d)
        self.assertEqual(sum(m == "pane.process_info" for m, _ in w.calls), 2)  # boot and one recovery
        self.assertEqual(sum(m == "pane.split" for m, _ in w.calls), 1)

    def test_owner_returns_during_cleanup(self):
        w = self.world
        pid = window.change("toggle")
        owner = w.panes.pop(w.focus)
        def returning(method, **params):
            result = w.api(method, **params)
            if method == "pane.process_info":
                w.panes[w.focus] = owner
            return result
        with patch.object(runtime, "api", returning):
            window.change("clean", pid)
        self.assertIn(pid, w.panes)

    def test_auto_open_remembers_the_conversation(self):
        calls = []
        def ask(name, work, *args, then, failed):
            calls.append(args)
            then("opened")
        d = SimpleNamespace(live=True, stale=False, accompanied=None, beside_at=0, live_recheck={}, hands=SimpleNamespace(ask=ask),
                            s=dict(panes=[dict(pane_id="one", tab_id="tab")], focused_pane_id="one"),
                            has_room=lambda _: True, settings=dict(fugato="on"))
        def look(who, crew, unsure=False):
            d.rows = [dict(who=who, pane_id="one", terminal_id="term_one", kind="codex", crew=crew, unsure=unsure,
                           tab_id="tab", agent_session=dict(value=who))]
            desk.Desk.accompany(d)
        look("a", dict(done=3))
        look("a", dict(running=1))
        self.assertEqual(len(calls), 1)
        look("unknown", None, True)
        look("a", dict(waiting=1))
        self.assertEqual(len(calls), 1)
        d.rows[0].update(who="another recipient", terminal_id="term_new")
        desk.Desk.accompany(d)
        self.assertEqual(len(calls), 1, "one conversation even if its terminal changes")
        look("b", dict(running=2))
        self.assertEqual(len(calls), 2)

    def test_toggle_split_mark_focus_and_skip(self):
        world = self.world
        pid = window.change("toggle")
        method, split = world.calls[1]
        self.assertEqual((method, split["direction"], split["target_pane_id"]), ("pane.split", "right", world.focus))
        self.assertEqual(round((1-split["ratio"])*180), 76)
        self.assertEqual(split["env"]["HD_LIVE_FOR"], world.focus)
        tokens = world.panes[pid]["tokens"]
        self.assertLess(abs(int(tokens["hd_live_at"])-time.time()), 5)
        self.assertEqual(tokens, dict(hd_live="1", hd_live_for="w:one", hd_live_tid="term_one",
                                      hd_live_own="term_one-live", hd_live_at=tokens["hd_live_at"]))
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
        self.world.confirm = False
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
from unittest.mock import Mock, patch
runtime.SOCK = sys.argv[2]
phone.emit = Mock()
data = json.load(sys.stdin)
runtime.api = lambda method: json.loads(json.dumps(data))
runtime.task_state = lambda pane: "shell"
collect = runtime.collect  # writes into the snapshot it gets
runtime.collect = lambda snapshot: collect(json.loads(json.dumps(snapshot)))
page = data["snapshot"]["panes"][-1]
import time
page["tokens"].pop("hd_live_at")
page["terminal_title"] = "Fugato Live"
assert runtime.current(runtime.snapshot()) is None
with patch.object(time, "time", return_value=time.time()+86401):
    assert runtime.current(runtime.snapshot())["pane_id"] == page["pane_id"]
page["tokens"]["hd_live_at"] = "1"
assert runtime.current(runtime.snapshot())["pane_id"] == page["pane_id"]
assert len(runtime.collect(data["snapshot"])) == 3
page["tokens"]["hd_live_at"] = str(int(time.time()))
data["snapshot"]["agents"] = [dict(pane_id=page["pane_id"], agent="codex")]
assert runtime.current(runtime.snapshot())["pane_id"] == page["pane_id"]
assert len(runtime.collect(data["snapshot"])) == 3
data["snapshot"]["agents"] = []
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
        subprocess.run([sys.executable, "-I", "-B", "-c", code, HERE.parents[1]/"desk", self.socket],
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
            installed = root/"desk/live.py"
            installed.parent.mkdir()
            installed.touch()
            server = self.enterContext(socketserver.UnixStreamServer(str(root/"socket"), Handler))
            server.world = w = self.world
            thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
            thread.start()
            def read():
                return subprocess.check_output([binary, server.server_address], text=True, timeout=5).strip()
            try:
                w.focus = window.change("toggle")
                tokens = w.panes[w.focus]["tokens"]
                tokens.pop("hd_live_at")
                w.panes[w.focus]["terminal_title"] = "Fugato Live"
                self.assertEqual(read(), "3 w:one-live w:one-live")
                installed.touch()
                self.assertEqual(read(), "2 w:one -")
                tokens["hd_live_at"] = "1"
                self.assertEqual(read(), "3 w:one-live w:one-live")
                tokens["hd_live_at"] = str(int(time.time()))
                w.agents = [dict(pane_id=w.focus, agent="codex")]
                self.assertEqual(read(), "3 w:one-live w:one-live")
                w.agents = []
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
        self.installed_page(False)

    def test_installed_toggle_wakes_an_idle_page(self):
        self.installed_page(True)

    def installed_page(self, toggle):
        self.world.confirm = False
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
                if toggle:
                    subprocess.run(["/bin/sh", "-c", binding["command"]], env=env, cwd=tmp, timeout=4, check=True)
                    self.assertFalse(any(m == "notification.show" for m, _ in self.world.calls))
                else:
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
                self.assertEqual(marks[0]["tokens"], dict(hd_live_boot=env["HD_LIVE_TICKET"]))
                stamp = marks[1]["tokens"]["hd_live_at"]
                self.assertLess(abs(int(stamp)-time.time()), 10)
                self.assertEqual(marks[1]["tokens"], dict(hd_live="1", hd_live_for="w:one", hd_live_tid="term_one",
                                                          hd_live_own="term_one-live", hd_live_at=stamp))
                self.assertGreater(marks[1]["ttl_ms"], window.RENEW*1000)
                book = json.loads((home/"desk-state/live.json").read_bytes())
                self.assertTrue(book[env["HD_LIVE_TICKET"]]["closed"])
            finally:
                server.shutdown()
                thread.join(1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
