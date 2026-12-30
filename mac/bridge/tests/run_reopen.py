"""One confirmed reopen, with disposable records and a simulated Herdr."""
import asyncio
import json
from contextlib import asynccontextmanager, nullcontext
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import claude_link
import herdr
import wire
from actions import Action
import arbiter
from backend import Target
import history
from ledger import Ledger
from run_history import stores, put, user
from sessions import SCREEN
import screen_reopen as flow
from daily_cases import editor
import ansi_text
import prompts

REAL_REST = flow.rest
REAL_DRAFT = prompts.draft
REAL_CLEAR = prompts.clear


def request(**fields):
    return dict(dict(type="launch", kind="claude", reopen="term_a", key="old", agent="claude",
                     turnAt=7, nonce="n-reopen"), **fields)


class Contract(unittest.TestCase):
    def test_reopen_is_bound_to_the_displayed_card(self):
        data = wire.action(request())
        self.assertEqual((data["reopen"], data["key"], data["agent"], data["turnAt"]),
                         ("term_a", "old", "claude", 7))

    def test_no_launch_overrides(self):
        for field in ("ref", "path", "folderKey", "resume", "text", "access", "model", "effort"):
            with self.subTest(field=field), self.assertRaises(wire.Reject):
                wire.action(request(**{field: "term_b"}))
        for args in (dict(agent="agy"), dict(kind="codex"), dict(turnAt=True), dict(key="")):
            with self.subTest(args=args), self.assertRaises(wire.Reject):
                wire.action(request(**args))

    def test_literal_switches_and_ambiguous_argv(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "a b").mkdir()
        (folder / "settings.json").write_text("{}")
        flags = ["--dangerously-skip-permissions", "--model", "sonnet", "--add-dir", "a b",
                 "--plugin-dir=a b", "--settings", "./settings.json"]
        self.assertEqual(claude_link.reopen_args(["/bin/claude", "--resume", "sid", *flags], "sid", folder), flags)
        self.assertEqual(claude_link.reopen_args(["claude"], "sid", folder), [])
        self.assertEqual(claude_link.reopen_args(["claude", "--add-dir", "a b", "."], "sid", folder),
                         ["--add-dir", "a b", "."])
        more = ["--setting-sources", "user", "--append-system-prompt", "literal $(text)",
                "--agent=native", "--fallback-model", "sonnet", "--mcp-config", "settings.json", '{"mcpServers":{}}',
                "--verbose", "--chrome", "--no-chrome", "--ide"]
        for initial in (["--continue"], ["-c"], ["--resume"], ["-r"], ["--resume=sid"]):
            self.assertEqual(claude_link.reopen_args(["claude", *initial, *more], "sid", folder), more)
        for args in (["--mcp-config", "missing"], ["--mcp-config", "{bad"], ["--continue", "prompt"],
                     ["--append-system-prompt"], ["--verbose=true"], ["--resume="], ["a prompt"], ["--print"], ["|"], ["--other"], ["--resume", "different"],
                     ["--model"], ["--model", "--print"], ["--settings", "a\nb"], ["--", "prompt"]):
            with self.subTest(args=args), self.assertRaises(wire.Reject):
                claude_link.reopen_args(["claude", *args], "sid", folder)


class FakeHerdr(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = root / "folder"
        self.cwd.mkdir()
        self.dirs = stores(root)
        self.sid = "12345678-0000-4000-8000-000000000001"
        self.registry = self.dirs.claude[0] / "sessions"
        self.registry.mkdir(parents=True)
        self.entry = dict(pid=51, sessionId=self.sid, cwd=str(self.cwd))
        (self.registry / "51.json").write_text(json.dumps(self.entry))
        self.log = self.dirs.claude[0] / "projects" / "sample" / (self.sid + ".jsonl")
        put(self.log, user(self.sid, self.cwd, "test"))
        self.enterContext(patch.dict(os.environ, HERDR_LINK_SHARED=str(root / "shared"),
                                     HERDR_LINK_STATE=str(root / "ledger"), HERDR_LINK_FUGATO=str(root / "jobs")))
        self.ledger = Ledger()
        self.addCleanup(self.ledger.close)
        p = self.p = dict(terminal_id="term_a", pane_id="pane_a", kind="claude", agent_name="old",
                          workspace_id="space", user_title="sample", agent_status="done", sequence=5,
                          completion_seq=3, rect={}, unsupported=False, launch_pending=False,
                          foreground_cwd=str(self.cwd), project=str(self.cwd),
                          agent_session=dict(kind="id", value=self.sid), foreground_process_group_id=51)
        self.panes = {"term_a": p}
        (self.cwd / "a file").write_text("{}")
        (self.cwd / "plugin").mkdir()
        self.flags = ["--setting-sources", "user", "--model", "sonnet", "--settings", "a file",
                      "--plugin-dir", "./plugin", "--mcp-config", "a file", '{"mcpServers":{}}']
        self.proc = dict(pid=51, argv=["claude", "--continue", *self.flags], name="claude")
        self.info = dict(shell_pid=41, foreground_process_group_id=51, tty="/dev/ttys001",
                         foreground_processes=[self.proc])
        self.target = Target("term_a", "pane_a", "claude", session_id=self.sid, cwd=str(self.cwd),
                             agent_name="old", pid=51, group=51, argv=tuple(self.proc["argv"]), started_at=1)
        self.session = SimpleNamespace(target=self.target, fallback=lambda: self.session.hint,
                                       hint="reopen", unavailable="reopen", had_backend=False, backend=None,
                                       locked=False, pending=False, screen_menu=lambda: False, pane=p)
        self.provider = SimpleNamespace(server=True, peers=[])
        self.box = SimpleNamespace(sessions=SimpleNamespace(providers={"claude": self.provider}, panes={"term_a": self.session}, reserve=lambda _: SCREEN),
                                   online=True, states={"term_a": ("done", 7, None)}, resync=asyncio.Event(),
                                   reopen_cards={"term_a": (7, (self.target, 5, 3))}, menus={}, pages={}, prompts={},
                                   dialogs={}, panes=self.panes, check_recipient=self.check_recipient)
        self.worker = SimpleNamespace(serial=1, stop=asyncio.Event(), inbox=self.box, io=self.io, slow=self.io,
                                      lock=self.lock, persist=self.persist, loop=asyncio.get_running_loop(),
                                      feeds=SimpleNamespace(summary=lambda p: self.summary),
                                      crews=SimpleNamespace(counts=lambda p: self.crew), acting=set(),
                                      engines=SimpleNamespace(changes=set(), before_send=self.before_send))
        self.locks, self.summary, self.crew = {}, {}, dict(running=0, waiting=0)
        self.events = []
        self.exit_received = asyncio.Event()
        self.delay, self.failure = 0, False
        self.draft, self.parsed, self.menu, self.clear = "", None, False, True
        self.stdio = "p51\nf0\nn/dev/ttys001\nf1\nn/dev/ttys001\nf2\nn/dev/ttys001\n"
        # Its helper against sleep and a server which started together with it.
        self.kids = ["97 caffeinate", "98 node"]
        self.starts = {96: 60, 97: 900, 98: 12}
        self.shell_children = set()
        self.prompt = {"term_a": "garden % ", "term_b": "garden % "}
        self.echo = True
        self.canonical = False
        self.start_busy = 0
        self.args = None
        self.plugin = ["--plugin-dir", "/relay"]
        self.enterContext(patch.object(history, "roots", lambda: self.dirs))
        self.screen = ansi_text.plain(editor("claude"))
        self.ansi = editor("claude")
        self.enterContext(patch.object(herdr, "screen", self.shell_screen))
        # Exercise echo_on itself, with a disposable descriptor and terminal flags.
        native_open = os.open
        def open_device(path, *args, **kwargs):
            return native_open("/dev/null" if str(path) == "/dev/ttys001" else path, *args, **kwargs)
        self.enterContext(patch.object(os, "open", open_device))
        self.enterContext(patch.object(herdr.termios, "tcgetattr",
                                      lambda _: [0, 0, 0, (herdr.termios.ECHO if self.echo else 0)
                                                 | (herdr.termios.ICANON if self.canonical else 0)]))
        self.enterContext(patch.object(herdr, "launch_location", lambda *a, **kw: (None, {"term_a", "pane_a"})))
        self.enterContext(patch.object(flow, "rest", lambda p, row: None))
        self.enterContext(patch.object(herdr, "snapshot", lambda: self.panes.copy()))
        self.enterContext(patch.object(herdr, "resolve", self.resolve))
        self.enterContext(patch.object(herdr, "process", self.process))
        self.enterContext(patch.object(herdr, "inspect_dialog", self.dialog))
        self.enterContext(patch.object(herdr, "api", self.api))
        self.enterContext(patch.object(flow, "process_start", lambda pid: self.starts.get(pid, 1)))
        self.enterContext(patch.object(flow, "process_gone", self.gone))
        self.enterContext(patch.object(claude_link, "switches", lambda: self.plugin))
        def process_check(argv, **kw):
            if argv[0] == "/usr/bin/pgrep":
                pid = int(argv[-1])
                kids = ["99 sleep"] if pid in self.shell_children else self.kids if pid == 51 else []
                return SimpleNamespace(returncode=0 if kids else 1, stdout="".join(k + "\n" for k in kids))
            self.assertEqual(argv[0], "/usr/sbin/lsof")
            return SimpleNamespace(stdout=self.stdio.encode(), returncode=0)
        self.enterContext(patch.object(flow.subprocess, "run", process_check))
        self.enterContext(patch.object(flow.prompts, "clear", lambda *a: self.clear))
        self.enterContext(patch.object(flow.prompts, "draft", lambda *a: self.draft))

    def lock(self, kind, key):
        return self.locks.setdefault((kind, key), asyncio.Lock())

    async def io(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)

    async def before_send(self, op):
        pass

    async def persist(self, method, *args):
        return getattr(self.ledger, method)(*args)

    def resolve(self, tid):
        if tid not in self.panes:
            raise wire.Reject("gone")
        return self.panes[tid]

    def check_recipient(self, p, key):
        wire.require(key == herdr.recipient(p), "changed")

    def process(self, p):
        if p["kind"] == "shell":
            shell = 41 if p["terminal_id"] == "term_a" else 73
            return dict(shell_pid=shell, foreground_process_group_id=shell, tty="/dev/ttys001",
                        foreground_processes=[dict(pid=shell, name="zsh", argv=["-zsh"])])
        if p["terminal_id"] == "term_a":
            return self.info
        return dict(shell_pid=73, foreground_process_group_id=75,
                    foreground_processes=[dict(pid=75, name="claude", argv=["claude", *self.args])])

    def shell_screen(self, p, **kw):
        text = self.prompt[p["terminal_id"]]
        return prompts.Screen(text, text, 80, 24, False)

    def dialog(self, p, **kwargs):
        return self.parsed, self.menu, (0, 0, False), prompts.Screen(self.screen, self.ansi, 80, 24, False)

    def gone(self, pid):
        if pid != 51:
            return False
        if not self.exit_received.is_set():
            return False
        if self.delay:
            self.delay -= 1
            return False
        (self.registry / "51.json").unlink(missing_ok=True)
        self.panes["term_a"] = dict(self.p, kind="shell", agent_name=None, agent_session=None)
        return True

    def api(self, method, *, guard=None, before_send=None, **params):
        if method == "session.snapshot":
            return {"snapshot": dict(panes=[dict(p, agent=p["kind"] if p["kind"] != "shell" else None)
                                            for p in self.panes.values()],
                                     agents=[dict(pane_id=p["pane_id"], name=p["agent_name"], state_change_seq=p["sequence"])
                                             for p in self.panes.values() if p["agent_name"]])}
        with guard() if guard else nullcontext():
            if before_send: before_send()
            self.events.append((method, params))
        if method == "pane.send_input":
            self.assertEqual((params["text"], params["keys"]), ("/exit", ["enter"]))
            self.exit_received.set()
        elif method == "tab.create":
            self.assertFalse(self.exit_received.is_set())
            self.assertFalse(params["focus"])
            self.assertNotIn("command", params)
            self.assertEqual((params["workspace_id"], params["cwd"]), ("space", str(self.cwd)))
            if flow.Path.home() != self.dirs.claude[0].parent:
                self.assertEqual(params["env"]["CLAUDE_CONFIG_DIR"], str(self.dirs.claude[0]))
            new = dict(self.p, kind="shell", agent_session=None, agent_name=None, terminal_id="term_b",
                       foreground_process_group_id=73, pane_id="pane_b")
            self.panes["term_b"] = new
            return dict(root_pane=new)
        elif method == "agent.start":
            self.assertTrue(self.exit_received.is_set())
            self.assertTrue("term_a" not in self.panes or self.panes["term_a"]["kind"] == "shell")
            self.assertEqual(params["pane_id"], "pane_b")
            if self.start_busy:
                self.start_busy -= 1
                raise herdr.ApiError("agent_pane_busy")
            if self.failure:
                raise herdr.ApiError("agent_pane_not_found")
            self.args = params["args"]
            dest = dict(self.p, terminal_id="term_b", pane_id="pane_b", agent_name=params["name"],
                        foreground_process_group_id=75)
            self.panes["term_b"] = dest
            self.provider.peers.append(SimpleNamespace(pid=75, group=75, session=self.sid, view=dict(cwd=str(self.cwd))))
            return dict(agent=dict(name=params["name"], pane_id="pane_b", terminal_id="term_b",
                                   foreground_process_group_id=75, agent_session=dest["agent_session"]))
        elif method == "pane.close":
            tid = next(k for k, v in self.panes.items() if v["pane_id"] == params["pane_id"])
            self.assertEqual(self.panes.pop(tid)["kind"], "shell")
        elif method not in ("pane.send_text", "pane.send_keys"):
            self.fail("unexpected Herdr write")
        return {}

    def op(self, **fields):
        return Action(self.worker, wire.action(request(**dict({"key": herdr.recipient(self.p)}, **fields))))

    async def refused(self, **fields):
        import secrets
        outcome = await self.op(nonce=secrets.token_hex(8), **fields).execute()
        self.assertEqual(outcome["status"], "rejected", outcome)
        self.assertEqual(self.events, [])

    async def test_each_precondition_precedes_every_write(self):
        for obj, key, value in [
            (self.p, "kind", "agy"), (self.p, "agent_status", "working"), (self.p, "agent_status", "blocked"),
            (self.p, "agent_status", "unknown"), (self.p, "launch_pending", True), (self.p, "sequence", 8),
            (self.p, "completion_seq", 9), (self.p, "agent_name", "other"), (self.p, "pane_id", "pane_other"),
            (self.info, "foreground_process_group_id", 99), (self.proc, "pid", 54),
            (self.info, "foreground_processes", [self.proc, self.proc]), (self.proc, "argv", ["claude", "prompt"]),
            (self.crew, "running", 1), (self.crew, "waiting", 1), (self.summary, "background", 1),
            (self.box.prompts, "term_a", {}), (self.box.menus, "term_a", {}), (self.box.pages, "term_a", {}),
            (self.panes, "term_other", dict(self.p, terminal_id="term_other")),
        ]:
            with self.subTest(key=key, value=value), patch.dict(obj, {key: value}):
                await self.refused()
        for obj, key, value in [(self.session, "hint", "terminal"), (self.session, "pending", True),
                                (self.session, "locked", True), (self, "parsed", object()), (self, "menu", True),
                                (self, "screen", self.screen + "\n1 shell"), (self, "clear", False),
                                (self, "draft", "draft"), (self, "draft", None),
                                (self, "stdio", "p51\nf0\nnpipe\n"), (self, "plugin", []), (self, "kids", ["96 zsh"]),
                                (self, "starts", {98: 22}), (self, "starts", {98: None})]:
            with self.subTest(key=key), patch.object(obj, key, value):
                await self.refused()
        with patch.object(flow, "process_start", lambda pid: 2):
            await self.refused()
        await self.refused(turnAt=2)
        await self.refused(key="stale")
        previous = self.cwd.with_name("moved")
        self.cwd.rename(previous)
        await self.refused()
        previous.rename(self.cwd)
        self.log.write_bytes(b"")
        await self.refused()
        self.log.unlink()
        await self.refused()

    async def test_cli_registry_rejects_another_mac_terminal_or_unreported_clear(self):
        key = self.registry / "51.json"
        key.write_text(json.dumps(dict(self.entry, sessionId="another")))
        await self.refused()
        key.write_text(json.dumps(self.entry))
        (self.registry / "63.json").write_text(json.dumps(dict(self.entry, pid=63)))
        await self.refused()

    async def test_old_provisional_key_cannot_authorize_exit(self):
        with patch.object(self.box, "check_recipient", lambda p, key: None):
            await self.refused(key="former")

    async def test_spaces_and_blank_lines_in_the_editor_are_drafts(self):
        with patch.object(prompts, "clear", REAL_CLEAR), patch.object(prompts, "draft", REAL_DRAFT):
            for value in ("   ", "\n", "\n\n"):
                self.ansi = editor("claude", value)
                self.screen = ansi_text.plain(self.ansi)
                with self.subTest(value=value):
                    await self.refused()
            self.ansi = editor("claude")
            self.screen = ansi_text.plain(self.ansi)
            self.assertEqual((await self.op().execute())["status"], "delivered")

    async def test_saved_turn_and_crew_are_read_from_the_local_record(self):
        message = user(self.sid, self.cwd, "test", uuid="u1")
        put(self.log, message)
        with patch.object(flow, "rest", REAL_REST), patch.object(flow, "roots", lambda: self.dirs):
            await self.refused()
            put(self.log, message, dict(type="assistant", uuid="a1", sessionId=self.sid,
                                        message=dict(content="done", stop_reason="end_turn")))
            self.assertEqual((await self.op().execute())["status"], "delivered")

    async def test_slow_editor_inspection_expires_before_any_write(self):
        at = 1000
        def slow(*args, **kwargs):
            nonlocal at
            at += 260
            return self.dialog(*args, **kwargs)
        with patch.object(flow, "elapsed", lambda: at), patch.object(herdr, "inspect_dialog", slow):
            await self.refused()

    async def test_process_checks_do_not_consume_the_editor_budget(self):
        at = 1000
        check = flow.subprocess.run
        def delayed(*args, **kwargs):
            nonlocal at
            at += 270
            return check(*args, **kwargs)
        with patch.object(flow, "elapsed", lambda: at), patch.object(flow.subprocess, "run", delayed):
            self.assertEqual((await self.op().execute())["status"], "delivered")

    async def test_last_process_identity_check_prevents_exit(self):
        def changed(p, **kwargs):
            if "term_b" in self.panes:
                self.proc["argv"] = ["another"]
            return self.dialog(p, **kwargs)
        with patch.object(herdr, "inspect_dialog", changed):
            self.assertEqual((await self.op().execute())["status"], "rejected")
        self.assertEqual([e[0] for e in self.events], ["tab.create", "pane.close"])

    async def test_lost_start_reply_is_confirmed_without_another_start(self):
        def lose(method, **kw):
            reply = self.api(method, **kw)
            if method == "agent.start":
                raise OSError("reply lost")
            return reply
        with patch.object(herdr, "api", lose):
            self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertEqual(sum(m == "agent.start" for m, _ in self.events), 1)

    async def test_waits_for_the_claude_foreground_after_agent_start(self):
        frames = []
        def process(p):
            info = self.process(p)
            if p["kind"] == "claude" and p["terminal_id"] == "term_b" and not frames:
                frames.append(True)
                return dict(info, foreground_processes=[dict(pid=75, name="launcher", argv=["launcher"])])
            return info
        with patch.object(herdr, "process", process):
            self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertEqual(sum(m == "agent.start" for m, _ in self.events), 1)

    async def test_start_returns_to_shell_before_it_can_bind(self):
        def failed(method, **kw):
            reply = self.api(method, **kw)
            if method == "agent.start":
                self.panes["term_b"].update(kind="shell", agent_name=None, agent_session=None)
                self.provider.peers.clear()
            return reply
        with patch.object(herdr, "api", failed), patch.object(flow, "START_WAIT", .12):
            result = await self.op().execute()
        self.assertEqual(result["message"], "对话已关闭，但没能重新打开，可以在历史里找到它")

    async def test_an_unmatched_relay_does_not_deliver_or_close_the_old_shell(self):
        def mismatch(method, **kw):
            reply = self.api(method, **kw)
            if method == "agent.start":
                self.provider.peers[0].session = "different"
            return reply
        with patch.object(herdr, "api", mismatch), patch.object(flow, "START_WAIT", .12):
            self.assertEqual((await self.op().execute())["status"], "unknown")
        self.assertIn("term_a", self.panes)

    async def test_cli_exits_before_its_relay_connects(self):
        api = self.api
        def vanish(method, **kw):
            answer = api(method, **kw)
            if method == "agent.start":
                self.panes.pop("term_b")
            return answer
        with patch.object(herdr, "api", vanish):
            done = await self.op().execute()
        self.assertEqual((done["status"], done["message"]),
                         ("rejected", "对话已关闭，但没能重新打开，可以在历史里找到它"))

    async def test_latest_feed_and_crew_override_a_resting_card(self):
        handle = SimpleNamespace(snapshot=lambda _: SimpleNamespace(turn=self.turn), close=lambda: None)
        counts = dict(running=0, waiting=0)
        crew_reader = SimpleNamespace(poll=lambda: None, counts=lambda: counts, close=lambda: None)
        with (patch.object(flow, "rest", REAL_REST),
              patch.object(flow.feed, "open_feed", lambda *a: handle),
              patch.object(flow.crews, "open_reader", lambda *a: crew_reader),
              patch.object(flow, "roots", lambda: self.dirs),
              patch.object(flow, "background_calls", lambda *a: self.tasks)):
            self.tasks, self.turn = set(), "working"
            await self.refused()
            self.turn, self.tasks = "idle", {"task"}
            await self.refused()
            self.tasks = set()
            for field in counts:
                with patch.dict(counts, {field: 1}):
                    await self.refused()

    async def test_only_the_fresh_shell_is_closed_when_its_reservation_fails(self):
        hold = arbiter.hold
        @asynccontextmanager
        async def reserved(worker, tid, **kw):
            if tid == "term_b":
                raise wire.Reject("busy")
            async with hold(worker, tid, **kw):
                yield
        with patch.object(arbiter, "hold", reserved):
            result = await self.op().execute()
        self.assertEqual((result["status"], result["code"]), ("rejected", "busy"))
        self.assertEqual([m for m, _ in self.events], ["tab.create", "pane.close"])
        self.assertEqual(set(self.panes), {"term_a"})

    async def test_disconnected_before_exit_closes_the_new_shell(self):
        def disconnect(p, **kw):
            self.worker.serial += 1
            return self.shell_screen(p)
        with patch.object(herdr, "screen", disconnect):
            result = await self.op().execute()
        self.assertEqual((result["status"], result["code"]), ("rejected", "offline"))
        self.assertFalse(self.exit_received.is_set())
        self.assertNotIn("term_b", self.panes)

    async def test_new_shell_without_a_prompt_is_closed_before_exit(self):
        self.prompt["term_b"] = ""
        with patch.object(flow, "SHELL_WAIT", .12):
            result = await self.op().execute()
        self.assertEqual(result["status"], "rejected")
        self.assertFalse(self.exit_received.is_set())
        self.assertEqual(list(self.panes), ["term_a"])

    async def test_fresh_shell_in_another_folder_is_discarded(self):
        def moved(method, **kw):
            reply = self.api(method, **kw)
            if method == "tab.create":
                self.panes["term_b"]["foreground_cwd"] = str(self.cwd.parent)
            return reply
        with patch.object(herdr, "api", moved), patch.object(flow, "SHELL_WAIT", .12):
            self.assertEqual((await self.op().execute())["status"], "rejected")
        self.assertEqual([m for m, _ in self.events], ["tab.create", "pane.close"])

    async def test_new_shell_stuck_on_its_login_banner_is_discarded(self):
        self.prompt["term_b"] = "Initializing login shell..."
        with patch.object(flow, "SHELL_WAIT", .12):
            self.assertEqual((await self.op().execute())["status"], "rejected")
        self.assertEqual([m for m, _ in self.events], ["tab.create", "pane.close"])

    async def test_new_shell_at_hidden_canonical_input_never_commits(self):
        self.echo, self.canonical = False, True
        with patch.object(flow, "SHELL_WAIT", .12):
            self.assertEqual((await self.op().execute())["status"], "rejected")
        self.assertFalse(self.exit_received.is_set())
        self.assertNotIn("term_b", self.panes)

    async def test_input_in_the_new_shell_preserves_both_terminals(self):
        def edited(p, **kw):
            view = self.shell_screen(p)
            self.prompt["term_b"] = "garden % echo %"
            return view
        with patch.object(herdr, "screen", edited):
            self.assertEqual((await self.op().execute())["status"], "rejected")
        self.assertEqual([m for m, _ in self.events], ["tab.create"])
        self.assertEqual(set(self.panes), {"term_a", "term_b"})

    async def test_draft_appearing_after_staging_preserves_the_original(self):
        def changed(p, **kw):
            self.draft = "draft"
            return self.shell_screen(p)
        with patch.object(herdr, "screen", changed):
            done = await self.op().execute()
        self.assertEqual((done["status"], done["code"]), ("rejected", "draft"))
        self.assertEqual([e[0] for e in self.events], ["tab.create", "pane.close"])
        self.assertEqual(list(self.panes), ["term_a"])

    async def test_pending_shell_send_is_refused(self):
        self.delay = 2
        job = asyncio.create_task(self.op().execute())
        await asyncio.wait_for(self.exit_received.wait(), 2)
        shell = dict(self.p, kind="shell", agent_session=None)
        message = wire.action(dict(type="send", id="term_a", agent="shell", key=herdr.recipient(shell),
                                   nonce="send-shell", mode="submit", text="sample", madeAt=wire.now()))
        done = await Action(self.worker, message).execute()
        self.assertEqual((done["status"], done["code"]), ("rejected", "busy"))
        self.assertEqual((await job)["status"], "delivered")
        self.assertEqual([e[0] for e in self.events], ["tab.create", "pane.send_input", "agent.start", "pane.close"])

    async def test_parent_shell_delayed_exit_disconnect_and_nonce(self):
        self.delay = 21
        op = self.op()
        working = asyncio.create_task(op.execute())
        await asyncio.wait_for(self.exit_received.wait(), 2)
        replay = await self.op().execute()
        self.assertEqual(replay["status"], "pending")
        self.worker.serial += 1
        self.box.online = False
        done = await working
        self.assertEqual((done["status"], done["id"]), ("delivered", "term_b"))
        self.assertEqual(self.args, ["--resume", self.sid, *self.flags, *self.plugin])
        self.assertEqual(await self.op().execute(), done)
        self.assertEqual(self.ledger.outcomes([op.nonce]), [done])
        self.assertEqual([e[0] for e in self.events], ["tab.create", "pane.send_input", "agent.start", "pane.close"])

    async def test_explicit_full_access_uses_the_startup_folder_guard(self):
        self.flags.append("--dangerously-skip-permissions")
        from dataclasses import replace
        self.proc["argv"].append(self.flags[-1])
        self.session.target = replace(self.target, argv=tuple(self.proc["argv"]))
        self.box.reopen_cards["term_a"] = (7, (self.session.target, 5, 3))
        from screen import ScreenAction
        with patch.object(herdr, "arm_startup", return_value=True) as arm, patch.object(ScreenAction, "wait_for_start") as wait:
            done = await self.op().execute()
        self.assertEqual(done["status"], "delivered", done)
        arm.assert_called_once()
        wait.assert_awaited_once()
        self.assertEqual(self.args, ["--resume", self.sid, *self.flags, *self.plugin])

    async def test_old_terminal_with_another_foreground_is_kept(self):
        def process(p):
            info = self.process(p)
            if p["kind"] == "shell" and p["terminal_id"] == "term_a":
                info.update(foreground_process_group_id=91)
            return info
        with patch.object(herdr, "process", process):
            self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertIn("term_a", self.panes)

    async def test_cleanup_refusal_preserves_the_delivered_result(self):
        def refuse(method, **kw):
            if method == "pane.close":
                raise herdr.ApiError("pane_gone")
            return self.api(method, **kw)
        with patch.object(herdr, "api", refuse):
            self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertEqual(self.ledger.outcomes(["n-reopen"])[0]["id"], "term_b")

    async def test_old_shell_with_a_draft_is_kept(self):
        self.prompt["term_a"] += "echo %"
        self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertEqual(self.panes["term_a"]["kind"], "shell")

    async def test_old_shell_with_a_child_is_kept(self):
        self.shell_children.add(41)
        self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertIn("term_a", self.panes)

    async def test_old_shell_that_reads_a_hidden_line_is_kept(self):
        def later(method, **kw):
            reply = self.api(method, **kw)
            if method == "agent.start":
                self.echo, self.canonical = False, True
            return reply
        with patch.object(herdr, "api", later):
            self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertIn("term_a", self.panes)

    async def test_zsh_at_its_prompt_is_empty_although_it_draws_its_own_input(self):
        self.echo = False
        self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertNotIn("term_a", self.panes)

    async def test_helpers_of_a_resting_claude_do_not_keep_it_open(self):
        # As seen in Herdr 0.9.5: caffeinate is in the foreground group for minutes after a turn.
        self.info["foreground_processes"].insert(0, dict(pid=97, name="caffeinate", argv=["caffeinate", "-i"]))
        self.screen += "\n  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← 2 agents"
        self.assertEqual((await self.op().execute())["status"], "delivered")

    async def test_the_usual_configuration_folder_is_not_named(self):
        # With it Claude 2.1.354 reads ~/.claude/.claude.json and greets the person as a new one.
        with patch.object(flow.Path, "home", return_value=self.dirs.claude[0].parent):
            self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertEqual([p.get("env") for m, p in self.events if m == "tab.create"], [None])

    async def test_delivered_only_when_herdr_no_longer_calls_it_a_launch(self):
        def starting(method, **kw):
            reply = self.api(method, **kw)
            if method == "agent.start":
                dest = self.panes["term_b"]
                dest["launch_pending"] = True
                asyncio.get_running_loop().call_later(.35, dest.update, dict(launch_pending=False))
            return reply
        with patch.object(herdr, "api", starting):
            self.assertEqual((await self.op().execute())["status"], "delivered")
        self.assertFalse(self.panes["term_b"]["launch_pending"])

    async def test_window_is_free_when_the_result_goes_out(self):
        op, free = self.op(), []
        finish = op.finish
        async def watched(status, code=""):
            free.extend(not lock.locked() for lock in self.locks.values())
            return await finish(status, code)
        with patch.object(op, "finish", watched):
            self.assertEqual((await op.execute())["status"], "delivered")
        self.assertTrue(free and all(free))

    async def test_reopened_child_accepts_screen_command_and_escape(self):
        self.start_busy = 1
        result = await self.op().execute()
        self.assertEqual(result["status"], "delivered")
        self.assertNotIn("term_a", self.panes)
        dest = self.panes[result["id"]]
        message = wire.action(dict(type="send", id=result["id"], agent="claude", key=result["key"],
                                   nonce="send-again", mode="submit", text="/compact", madeAt=wire.now()))
        send = Action(self.worker, message)
        self.box.command_active = lambda _: False
        self.box.process_cache = {}
        self.box.state = herdr.state
        self.box.submission_key = herdr.recipient
        self.box.command = lambda *a: None
        self.worker.feeds.expect = lambda *a, **kw: None
        def paint(method, **kw):
            reply = self.api(method, **kw)
            if method == "pane.send_text":
                self.ansi = editor("claude", "/compact")
                self.screen = ansi_text.plain(self.ansi)
            return reply
        with patch.object(herdr, "api", paint), patch.object(prompts, "draft", REAL_DRAFT):
            await send.send(dest)
        self.assertEqual(send.input_process[0], 75)
        dest.update(agent_status="working", run_group=75)
        stop = Action(self.worker, wire.action(dict(type="stop", id=result["id"], nonce="stop-again")))
        await stop.stop(dest)
        self.assertEqual(stop.group, 75)
        self.assertEqual(self.events[-1][1]["keys"], ["esc"])
        self.assertIn("/compact", self.events[-3][1]["text"])
        self.assertEqual(self.events[-2][1]["keys"], ["enter"])
        self.assertTrue(all(params["pane_id"] == dest["pane_id"] for _, params in self.events[-3:]))
        self.assertEqual(sum(name == "agent.start" for name, _ in self.events), 2)

    async def test_start_failure_is_recoverable_in_history_and_ledger(self):
        self.failure = True
        with patch.object(flow, "START_WAIT", 0):
            result = await self.op().execute()
        self.assertEqual((result["status"], result["message"]), ("rejected", "对话已关闭，但没能重新打开，可以在历史里找到它"))
        self.assertEqual(self.ledger.outcomes([result["nonce"]]), [result])
        view = history.History(self.worker, self.dirs)
        try:
            page = await view.page(dict(nonce="list-reopen", query="test"), self.worker.serial)
            self.assertEqual(len(page["items"]), 1)
            self.assertEqual(view.lookup(page["items"][0]["ref"], "claude").sid, self.sid)
        finally:
            view.close()

    async def test_live_old_process_after_timeout_never_starts(self):
        self.delay = 999
        with patch.object(flow, "EXIT_WAIT", 0):
            done = await self.op().execute()
        self.assertEqual(done["status"], "unknown")
        self.assertEqual([e[0] for e in self.events], ["tab.create", "pane.send_input", "pane.close"])

    async def test_concurrent_send_is_never_typed_in_parent_shell(self):
        self.delay = 2
        working = asyncio.create_task(self.op().execute())
        await asyncio.wait_for(self.exit_received.wait(), 2)
        message = wire.action(dict(type="send", id="term_a", agent="claude", key=herdr.recipient(self.p),
                                   nonce="send-once", mode="submit", text="hello", madeAt=wire.now()))
        send = Action(self.worker, message)
        self.box.check_screens = asyncio.Event()
        self.worker.send = lambda *a: True
        result = await send.execute()
        self.assertEqual((await working)["status"], "delivered")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual([e[0] for e in self.events], ["tab.create", "pane.send_input", "agent.start", "pane.close"])


if __name__ == "__main__":
    unittest.main()
