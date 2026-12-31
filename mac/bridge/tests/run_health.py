"""Ordinary checks, using only invented processes, relay frames and records."""
import asyncio
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import agy_link as agy
import claude_link as claude
import codex_host
import codex_server as codex
import codex_sessions
import herdr
import run_agy_link as a
import run_claude_link as c
import run_codex_server as x
import run_sessions as s
import trouble
from wire import Reject


class Changes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp"))).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), HERDR_LINK_SHARED=str(self.root / "shared")))
        self.enterContext(patch.object(trouble, "root", self.root))
        self.addCleanup(self.flush)

    def flush(self):
        trouble._writer.submit(lambda: None).result(5)

    def report(self):
        self.flush()
        output = io.StringIO()
        with redirect_stdout(output):
            trouble.report(self.root / "trouble")
        return output.getvalue()

    def clock(self):
        import health
        self.now = 100
        self.enterContext(patch.object(health, "monotonic", lambda: self.now))
        return health

    def test_help_layout_and_independent_flags(self):
        program = self.root / "test-cli"
        program.touch()
        self.enterContext(patch.object(herdr, "CODEX", str(program)))
        with patch.object(herdr.subprocess, "run") as run:
            run.return_value = SimpleNamespace(stdout=b"  --no-daemon   alone\n  --remote <URL>\n  --listen=URL\n",
                                               returncode=0)
            self.assertEqual(herdr.codex_switches(), ["--no-daemon"])
            self.assertEqual(herdr.codex_flags(), {"--no-daemon", "--remote", "--listen"})
            self.assertEqual(run.call_count, 1)
            other = self.root / "other"
            other.touch()
            other.replace(program)
            run.return_value.stdout = b"  --no-daemons\n\t--remote=URL\n"
            self.assertEqual(herdr.codex_flags(), {"--remote"})

    def test_method_comparisons_include_results_and_nested_types(self):
        schema = x.schema()
        expected = codex._method_digests(schema)
        defs = schema["definitions"]
        defs["v2"]["thread_queue_listResponse"]["new"] = True
        defs["v2"]["turn_startParams"]["type"] = "string"
        defs["ServerRequest"]["oneOf"] = [v for v in defs["ServerRequest"]["oneOf"]
                                          if v["properties"]["method"]["enum"] != [codex.INPUT]]
        changed = codex._method_digests(schema)
        self.assertEqual({k for k in expected if expected[k] != changed.get(k)},
                         {"thread/queue/list", "turn/start", codex.INPUT})
        defs["v2"]["Leaf"]["type"] = "integer"
        self.assertNotEqual(expected["thread/read"], codex._method_digests(schema)["thread/read"])

    async def test_host_failures(self):
        with patch.object(codex_host, "_prepare", side_effect=OSError()):
            self.assertIsNone(await codex_host.start(str(self.root), "pane", "sock", False))
        process = SimpleNamespace(wait=AsyncMock(return_value=0), returncode=0)
        with (patch.object(codex_host, "_prepare", return_value=self.root / "socket"),
              patch.object(codex_host, "_environment", return_value={}),
              patch.object(codex_host.pwd, "getpwuid", return_value=SimpleNamespace(pw_shell="/bin/zsh", pw_name="fake")),
              patch.object(asyncio, "create_subprocess_exec", return_value=process)):
            self.assertIsNone(await codex_host.start(str(self.root), "pane", "sock", False))
        for value in ("prepare", "socket", "codex", "send"):
            self.assertIn(value, self.report())

    async def test_cards_recover_and_history_needs_two_new_ends(self):
        for agent in ("claude", "codex", "agy"):
            with self.subTest(agent=agent):
                worker = s.Bridge(self.root / agent)
                self.addCleanup(worker.ledger.close)
                inbox = worker.inbox
                p = s.pane(agent)
                inbox.panes[s.TID] = p
                session = inbox.sessions.for_pane(p)
                self.assertTrue(hasattr(session, "health"))
                self.clock()
                session.target = replace(s.target(p), health=session.health)
                b = s.FakeBackend(session.target)
                b.finished = ("old", None)
                session.bind(b)
                status = session.health
                status.versioned("2.9.0")
                row = {"feed": "ready", "_record": ("old", "r0", "assistant", True)}
                worker.feeds.summary = lambda _: row

                def card():
                    return inbox.published_card(s.TID, p, False).get("health")

                self.assertIsNone(card())
                status.see("requests", "ask", False)
                self.now += 4
                self.assertIsNone(card())
                status.see("requests", "ask", True)
                self.now += 20
                self.assertIsNone(card())
                status.see("requests", "ask", False)
                self.now += 12
                p["launch_pending"] = True
                self.assertIsNone(card())
                p["launch_pending"] = False
                self.assertEqual(card(), dict(version="2.9.0", lost=["ask"]))
                status.versioned("2.10.0")
                self.assertIsNone(card())
                session.record_read(row)

                def finish(n):
                    b.turn, b.state, b.finished = str(n), "working", None
                    session.bind(b)
                    b.turn, b.state, b.finished = None, "idle", (str(n), None)
                    session.bind(b)
                    row["_record"] = str(n), "input" + str(n), "user", True
                    session.record_read(row)

                finish(1)
                self.now += 30
                self.assertIsNone(card())
                row["_record"] = "1", "r1", "assistant", True
                session.record_read(row)
                for n in (2, 3):
                    finish(n)
                    self.assertIsNone(card())
                self.now += 12
                self.assertEqual(card(), dict(version="2.10.0", lost=["history"]))
                row["_record"] = "3", "r3", "assistant", True
                session.record_read(row)
                self.assertIsNone(card())
                session.close()

    async def test_claude_late_module_bad_metadata_and_recovery(self):
        health = self.clock()
        status = health.Status("claude")
        with patch.object(claude, "refresh"):
            link = await self.enterAsyncContext(claude.ClaudeLink(Mock(), directory=self.root / "link",
                                                                 herdr_socket=str(self.root / "herdr")))
        link.update({c.TID: replace(c.TARGET, health=status)})
        self.now += 50
        self.assertIsNone(status.card())
        peer = await c.Fake().join(link)
        self.addAsyncCleanup(peer.close)
        peer.send(c.snapshot(engine=False, commands=None, version="2.10.0"))
        await c.until(lambda: link.backends)
        backend = link.backends[c.TID]
        self.assertIn("send", backend.can)
        self.assertNotIn("engine", backend.can)
        await peer.confirm(backend.send("test", (), "test_001"))
        self.assertIsNone(status.card())
        self.now += 12
        self.assertEqual(status.card(), dict(version="2.10.0", lost=["model"]))
        peer.send(c.snapshot(commands=["model", "effort"]))
        await c.until(lambda: "engine" in backend.can)
        self.assertIsNone(status.card())
        peer.send(c.snapshot(status="later"))
        await c.until(lambda: backend.status == "waiting")
        self.now += 12
        self.assertEqual(status.card()["lost"], ["ask"])
        peer.send(c.snapshot())
        await c.until(lambda: backend.status == "idle")
        self.assertIsNone(status.card())
        self.assertIn("command.list", self.report())

    async def test_menu_is_filtered_only_for_a_confirmed_list(self):
        import commands
        worker = s.Bridge(self.root)
        self.addCleanup(worker.ledger.close)
        inbox = worker.inbox
        p = s.pane("claude")
        inbox.panes[s.TID] = p
        session = inbox.sessions.for_pane(p)
        session.backend = SimpleNamespace(builtins={"model"})
        catalog = commands.Commands(worker)
        sample = dict(rev="old", items=[dict(name="/model", source="builtin"),
                                       dict(name="/test", source="user"), dict(name="/effort", source="builtin")])
        catalog.read = lambda key: sample
        reply = await catalog.list(s.TID, "n", 1)
        self.assertEqual(reply["items"], sample["items"][:2])
        self.assertNotEqual(reply["rev"], "old")
        session.backend.builtins = None
        self.assertEqual((await catalog.list(s.TID, "n", 1))["items"], sample["items"])

    async def test_agy_stream_shape_poll_and_recovery(self):
        health = self.clock()
        status = health.Status("agy")
        target = replace(a.T, health=status)
        link = agy.AgyLink(Mock(), directory=self.root)
        b = agy._Conversation(link, target, "server", a.TRAJ)
        link._watchers[target.terminal_id] = b, None
        data = dict(conversationId=target.session_id, trajectoryId=a.TRAJ, status=a.IDLE,
                    mainTrajectoryUpdate=dict(stepsUpdate=dict(indices=[], steps=[], totalLength=0)))
        b.apply(data)
        self.assertIsNone(status.card())
        b.apply(data, False)
        self.now += 4
        self.assertIsNone(status.card())
        b.apply(data)
        self.now += 20
        self.assertIsNone(status.card())
        b.apply(data, False)
        self.now += 12
        self.assertEqual(status.card()["lost"], ["queue"])
        self.assertIn("send", b.can)
        b.apply(data)
        self.assertIsNone(status.card())
        for question, expected in ((dict(a.ASK, requestedInteraction={"askQuestion": {}}), ["ask"]),
                                   (a.ASK, None)):
            b.apply(dict(data, mainTrajectoryUpdate=dict(stepsUpdate=dict(indices=[0], steps=[question], totalLength=1))))
            self.now += 12
            self.assertEqual((status.card() or {}).get("lost"), expected)

    async def test_codex_stages_and_changed_method(self):
        health = self.clock()
        status = health.Status("codex")
        server = codex.CodexServer(Mock(), str(self.root / "fake"))
        target = replace(x.TARGET, health=status)
        server.update({target.terminal_id: target})
        self.assertTrue(await server._compatible("client/0.180.0"))
        self.assertIsNone(status.card())
        with (patch.object(codex, "_versions", {}), patch.object(codex, "_issues", {}),
              patch.object(codex.subprocess, "run", return_value=SimpleNamespace(stdout=b"codex-cli 0.182.0"))):
            self.assertFalse(await server._compatible("client/0.181.0"))
            self.now += 12
            self.assertEqual(status.card(), dict(version="0.181.0", lost=["send"]))
        self.assertTrue(await server._compatible("client/0.180.0"))
        self.assertIsNone(status.card())
        original = x.schema()
        baseline = codex._method_digests(original)
        original["definitions"]["v2"]["turn_startResponse"]["new"] = 1
        def generate(args, **kwargs):
            if args[1] != "--version":
                folder = Path(args[-1])
                folder.mkdir()
                (folder / "codex_app_server_protocol.schemas.json").write_text(json.dumps(original))
            return SimpleNamespace(stdout=b"codex-cli 0.181.0")
        with (patch.object(codex, "_versions", {}), patch.object(codex, "_issues", {}),
              patch.object(codex, "METHOD_DIGESTS", baseline), patch.object(codex.subprocess, "run", generate)):
            self.assertFalse(await server._compatible("client/0.181.0"))
            self.now += 12
            self.assertEqual(status.card()["lost"], ["send"])
        self.assertTrue(await server._compatible("client/0.180.1"))
        self.assertIsNone(status.card())
        for word in ("codex", "0.181.0", "send", "mismatch", "schema", "turn/start"):
            self.assertIn(word, self.report())

    def test_report_checks_both_directions(self):
        trouble.health("codex", "0.181.1", "model", "schema", ("thread/settings/update", "/private", "title42"))
        trouble.health("agy", "1.6.5-private", "queue", "stream", ("StreamAgentStateUpdates",))
        trouble.health("private", "private", "private", "private", ("private",))
        report = self.report()
        for word in ("codex", "0.181.1", "model", "schema", "thread/settings/update", "StreamAgentStateUpdates"):
            self.assertIn(word, report)
        path = self.root / "trouble" / "current.jsonl"
        row = json.loads(path.read_bytes().splitlines()[0])
        with path.open("ab") as f:
            f.write(json.dumps(dict(row, names=["private"], version="private")).encode() + b"\n")
        for word in ("private", "title42"):
            self.assertNotIn(word, report + self.report() + json.dumps(row))

    async def test_herdr_bad_ack_and_snapshot(self):
        reader, writer = AsyncMock(), Mock()
        writer.drain = AsyncMock()
        reader.readline.return_value = b'{"error":{"code":"refused"}}\n'
        with patch.object(asyncio, "open_unix_connection", return_value=(reader, writer)):
            with self.assertRaises(herdr.ProtocolError) as caught:
                await herdr.subscribe(set())
        self.assertEqual(caught.exception.stage, "events")
        for obj, field in ((dict(panes=[]), ""), (dict(panes=[{"pane_id":"p"}]), "terminal_id")):
            with patch.object(herdr, "api", return_value=dict(snapshot=obj)):
                if field:
                    with self.assertRaises(herdr.ProtocolError) as caught:
                        herdr.snapshot()
                    self.assertEqual(caught.exception.field, field)
                else:
                    self.assertEqual(herdr.snapshot(), {})

    async def test_herdr_card_and_recovery(self):
        self.clock()
        worker = s.Bridge(self.root)
        self.addCleanup(worker.ledger.close)
        worker.conn, worker.route = 1, {}
        inbox = worker.inbox
        p = s.pane("claude", "new_word")
        inbox.apply({s.TID: p}, set())
        inbox.first_inbox()
        self.now += 12
        inbox.publish(force=True)
        self.assertEqual(worker.messages[-1].get("health"), {"herdr": "sessions"})
        self.assertTrue(inbox.online)
        inbox.apply({s.TID: s.pane("claude")}, set())
        with patch.object(herdr, "api", return_value={"read": {"format":"other", "text":"private"}}):
            await inbox.check(inbox.panes[s.TID], inbox.versions[s.TID])
        self.now += 12
        inbox.publish(force=True)
        self.assertEqual(worker.messages[-1].get("health"), {"herdr": "screen"})
        inbox.apply({}, set())
        inbox.publish(force=True)
        self.assertNotIn("health", worker.messages[-1])
        self.assertNotIn("private", self.report())
        self.assertIn("agent_status", self.report())

    async def test_codex_all_start_and_runtime_stages(self):
        health = self.clock()
        # Start failures: shell, host, grant, help, columns.
        with (patch.object(codex_host, "_prepare", return_value=self.root / "sock"),
              patch.object(codex_host.pwd, "getpwuid", return_value=SimpleNamespace(pw_shell="/bin/fish", pw_name="fake"))):
            self.assertIsNone(await codex_host.start(str(self.root), "p1", "sock", False))
            self.assertEqual(codex_host.failed("p1"), ("shell", ()))
        bad_proc = SimpleNamespace(wait=AsyncMock(return_value=1), returncode=1)
        with (patch.object(codex_host, "_prepare", return_value=self.root / "sock"),
              patch.object(codex_host, "_environment", return_value={}),
              patch.object(codex_host.pwd, "getpwuid", return_value=SimpleNamespace(pw_shell="/bin/zsh", pw_name="fake")),
              patch.object(asyncio, "create_subprocess_exec", return_value=bad_proc)):
            self.assertIsNone(await codex_host.start(str(self.root), "p2", "sock", False))
            self.assertEqual(codex_host.failed("p2")[0], "host")
        with patch.object(asyncio, "open_unix_connection", side_effect=OSError()):
            self.assertFalse(await codex.grant("unix://" + str(self.root / "0123456789ab.sock"), "sid", str(self.root)))
        # Database columns failure in codex_sessions.
        db_dir = self.root / "codex_db"
        db_dir.mkdir()
        db_path = db_dir / "state_1.sqlite"
        with sqlite3.connect(db_path) as db:
            db.execute("create table threads (id text, name text, cwd text)")
        codex_sessions._reported_columns.clear()
        with self.assertRaises(sqlite3.DatabaseError):
            list(codex_sessions._threads(db_dir, {"n"}, 1e18))
        # Generate timeout and bad userAgent stages.
        status = health.Status("codex")
        server = codex.CodexServer(Mock(), str(self.root / "fake"))
        target = replace(x.TARGET, health=status)
        server.update({target.terminal_id: target})
        with (patch.object(codex, "_versions", {}), patch.object(codex, "_issues", {}),
              patch.object(codex.subprocess, "run", side_effect=[
                  SimpleNamespace(stdout=b"codex-cli 0.181.0"),
                  codex.subprocess.TimeoutExpired("codex", 1)])):
            self.assertFalse(await server._compatible("client/0.181.0"))
            self.now += 12
            self.assertEqual(status.card(), dict(version="0.181.0", lost=["send"]))
        self.assertFalse(await server._compatible("bad user agent"))
        self.now += 12
        self.assertEqual(status.card()["lost"], ["send"])
        self.assertTrue(await server._compatible("client/0.180.0"))
        self.assertIsNone(status.card())
        # Runtime RPC method gone, separate queue:list vs queue:add, unreadable request, and recovery.
        conn = SimpleNamespace(unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False),
                               rpc=AsyncMock(return_value={"data": [], "nextCursor": None}))
        backend = codex.CodexBackend(server, conn, target, "thread-1")
        backend._ready = True
        backend._events = None
        backend._publish()
        self.assertIsNone(status.card())
        conn.unsupported.add("thread/settings/update")
        conn.unsupported.add("thread/queue/add")
        backend._publish()
        await backend.refresh_queue()  # queue/list works, must NOT clear missing queue/add!
        self.now += 12
        self.assertEqual(status.card(), dict(version="0.180.0", lost=["model", "queue"]))
        # Request shape changed -> ask lost, then resolved -> ask recovered.
        backend._add(codex.INPUT, "req-1", {"turnId": "t1", "questions": "bad"})
        backend._publish()
        self.now += 12
        self.assertEqual(status.card()["lost"], ["ask", "model", "queue"])
        backend.event("serverRequest/resolved", {"params": {"requestId": "req-1"}})
        self.assertEqual(status.card()["lost"], ["model", "queue"])
        # Recover model and queue/add.
        conn.unsupported.clear()
        backend._publish()
        status.see("rpc", "queue", True, key="queue:add")
        self.assertIsNone(status.card())
        # Private server title mismatch reports stage title, then recovers when title matches.
        priv = codex.CodexServer(Mock(), str(codex_host.folder() / "0123456789ab.sock"))
        pstatus = health.Status("codex")
        pstatus.versioned("0.180.0")
        ptarget = replace(x.TARGET, title="Changed Layout Only", session_id=None, health=pstatus)
        priv.update({ptarget.terminal_id: ptarget})
        thread = dict(id="t1", name="Original", cwd=ptarget.cwd, path="/rollout", status=dict(type="idle"),
                      source="cli", threadSource="user")
        pconn = SimpleNamespace(
            unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False),
            rpc=AsyncMock(side_effect=[
                dict(data=["t1"], nextCursor=None),
                dict(thread=thread),
            ]))
        await priv._scan(pconn)
        self.now += 12
        self.assertEqual(pstatus.card(), dict(version="0.180.0", lost=["send"]))
        ptarget_ok = replace(ptarget, title=f"Original | {Path(ptarget.cwd).name}")
        priv.update({ptarget_ok.terminal_id: ptarget_ok})
        pconn2 = SimpleNamespace(
            unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False),
            rpc=AsyncMock(side_effect=[
                dict(data=["t1"], nextCursor=None),
                dict(thread=thread),
                dict(data=[]),
                dict(data=[], nextCursor=None),
            ]))
        await priv._scan(pconn2)
        self.assertIsNone(pstatus.card())
        report = self.report()
        for word in ("shell", "host", "grant", "columns", "archived", "generate", "userAgent",
                     "title", "thread/settings/update", "thread/queue/add", codex.INPUT):
            self.assertIn(word, report)

    async def test_agy_lock_trajectory_database_and_unknown_steps(self):
        health = self.clock()
        status = health.Status("agy")
        target = replace(a.T, health=status)
        link = agy.AgyLink(Mock(), directory=self.root)
        # Active session with zero presence locks -> lock stage warning; agents view (2 locks) -> none.
        with (patch.object(agy, "_held", return_value={"one": 1, "two": 2}),
              patch.object(agy, "_name", return_value="agy")):
            link.update({target.terminal_id: target})
        self.now += 12
        self.assertIsNone(status.card())
        with (patch.object(agy, "_held", return_value={}),
              patch.object(agy, "_name", return_value="agy")):
            link.follow()
        self.now += 12
        self.assertEqual(status.card()["lost"], ["send"])
        link._locks.clear()
        with (patch.object(agy, "_held", return_value={target.session_id: 3}),
              patch.object(agy, "_name", return_value="agy")):
            link.follow()
        self.assertIsNone(status.card())
        # Trajectory shape error in _find -> _ShapeError naming changed field.
        ep = agy._Endpoint(self.root / "cli_1.json", 1, target.pid, (1, 1, 1))
        with (patch.object(agy, "_listeners", return_value=[ep]),
              patch.object(agy, "_rpc", AsyncMock(return_value={"other": {}}))):
            with self.assertRaises(agy._ShapeError) as caught:
                await link._find(target)
        self.assertEqual(caught.exception.fields, ("trajectorySummaries",))
        # Unsupported Antigravity database user_version -> FeedUnavailable with fields=("user_version",).
        import feed
        agy_root = self.root / "agy_root"
        (agy_root / "conversations").mkdir(parents=True)
        db_file = agy_root / "conversations" / f"{target.session_id}.db"
        with sqlite3.connect(db_file) as db:
            db.execute("pragma user_version = 2")
        with self.assertRaises(feed.FeedUnavailable) as caught:
            feed.open_feed("agy", dict(kind="id", value=target.session_id), str(self.root),
                           feed.Roots([], [], [agy_root], self.root))
        self.assertEqual(caught.exception.reason, "unsupported")
        self.assertEqual(caught.exception.fields, ("user_version",))
        # Session record_read reflects database unsupported & unknown_steps -> history warning and recovery.
        worker = s.Bridge(self.root / "agy_db")
        self.addCleanup(worker.ledger.close)
        p = s.pane("agy")
        worker.inbox.panes[s.TID] = p
        session = worker.inbox.sessions.for_pane(p)
        session.record_read({}, error=caught.exception)
        self.now += 12
        self.assertEqual(session.warning()["lost"], ["history"])
        session.record_read({"feed": "ready", "_record": ("t0", "r0", "assistant", True)})
        self.assertIsNone(session.warning())
        # Two finished turns with unknown_steps > 0 report records + step_type.
        session.target = replace(s.target(p), health=session.health)
        b = s.FakeBackend(session.target)
        session.bind(b)
        for n in ("1", "2"):
            b.turn, b.state, b.finished = n, "working", None
            session.bind(b)
            b.turn, b.state, b.finished = None, "idle", (n, None)
            session.bind(b)
            session.record_read({"feed": "ready", "_record": (n, "u" + n, "user", True)}, unknown=3)
        self.now += 12
        self.assertEqual(session.warning()["lost"], ["history"])
        session.record_read({"feed": "ready", "_record": ("2", "r2", "assistant", True)})
        self.assertIsNone(session.warning())
        report = self.report()
        self.assertIn("user_version", report)
        self.assertIn("step_type", report)
        session.close()

    async def test_claude_probe_module_listener_and_no_module_window(self):
        health = self.clock()
        binary = self.root / "fake-claude"
        binary.touch()
        link_dir = self.root / "claude-link"
        claude._version.cache_clear()
        self.addCleanup(claude._version.cache_clear)
        with patch.dict(os.environ, HERDR_LINK_CLAUDE=str(binary), HERDR_LINK_CLAUDE_DIR=str(link_dir)):
            # Older valid version (< 2.1.354): silent empty switches, no probe error.
            with patch.object(claude.subprocess, "run", return_value=SimpleNamespace(stdout=b"2.1.300 (Claude)\n")):
                self.assertEqual(claude.switches(), [])
            self.assertFalse((self.root / "trouble").exists())
            # 2.10.0 > 2.9.0 numeric version check (never string compare).
            claude._version.cache_clear()
            with patch.object(claude.subprocess, "run", return_value=SimpleNamespace(stdout=b"2.10.0 (Claude)\n")):
                args = claude.switches()
                self.assertEqual(args[0], "--plugin-dir")
                self.assertEqual(claude.last_version(), "2.10.0")
            # Unparseable --version output logs probe stage.
            claude._version.cache_clear()
            with patch.object(claude.subprocess, "run", return_value=SimpleNamespace(stdout=b"unexpected\n")):
                self.assertEqual(claude.switches(), [])
        self.assertIn("probe", self.report())
        # Window without module gets no card warning; window with module gets listener/state warning.
        worker = s.Bridge(self.root / "cl_nomod")
        self.addCleanup(worker.ledger.close)
        p = s.pane("claude")
        worker.inbox.panes[s.TID] = p
        session = worker.inbox.sessions.for_pane(p)
        session.health.see("state", "send", False)
        self.now += 12
        self.assertIsNone(session.warning())  # no module, no had_backend -> suppressed!
        session.health.see("module", "send", True)
        self.assertEqual(session.warning()["lost"], ["send"])
        # Module-launched target whose listener failed reports stage listener.
        status = health.Status("claude")
        link = claude.ClaudeLink(Mock(), directory=link_dir, herdr_socket=str(self.root / "herdr"))
        mod_target = replace(c.TARGET, argv=("claude", "--plugin-dir", str(link_dir / "mod-0123456789ab")), health=status)
        link.update({c.TID: mod_target})
        self.now += 12
        self.assertEqual(status.card()["lost"], ["send"])
        self.assertIn("listener", self.report())
        session.close()

    async def test_herdr_refused_subscription_and_closed_pane_stay_online(self):
        self.clock()
        worker = s.Bridge(self.root)
        self.addCleanup(worker.ledger.close)
        worker.conn, worker.route = 1, {}
        inbox = worker.inbox
        # Shell pane with None/empty agent_status gives no health warning.
        shell = herdr._panes(dict(panes=[dict(terminal_id="term_shell", pane_id="p_sh", cwd=str(self.root),
                                              agent=None, agent_status=None)]))
        inbox.apply(shell, set())
        inbox.first_inbox()
        self.now += 12
        inbox.publish(force=True)
        self.assertNotIn("health", worker.messages[-1])
        # Refused subscription keeps inbox online (not stale) and shows {"herdr": "events"}, then recovers.
        good_reader, good_writer = AsyncMock(), Mock()
        good_reader.readline = AsyncMock(side_effect=[b""])
        good_reader.herdr_version = "0.9.5"
        calls, asked = 0, []
        async def fake_sub(ids):
            nonlocal calls
            calls += 1
            asked.append(set(ids))
            if calls == 1:
                raise herdr.ProtocolError("events", "events.subscribe")
            if calls == 2:
                raise herdr.ApiError("pane_not_found")
            return good_reader, good_writer
        snapshots = [herdr._panes(dict(panes=[dict(terminal_id=s.TID, pane_id="p1", agent="claude",
                                                   cwd=str(self.root), agent_status="idle")]))]
        inbox.connected.set()
        with (patch.object(herdr, "subscribe", fake_sub),
              patch.object(herdr, "snapshot", lambda **kw: snapshots[0])):
            task = asyncio.create_task(inbox.watch())
            await c.until(lambda: calls >= 1 and inbox.online)
            self.assertTrue(inbox.online)
            inbox.first_inbox()
            self.now += 12
            inbox.publish(force=True)
            self.assertEqual(worker.messages[-1].get("health"), {"herdr": "events"})
            self.assertNotIn("stale", worker.messages[-1])
            # Without events the list is read again soon, and the next
            # request names the windows that exist by then.
            loop = asyncio.get_running_loop()
            again = loop.time()
            await c.until(lambda: len(asked) >= 2)
            self.assertLess(loop.time() - again, 2.5)
            self.assertEqual(asked[1], {"p1"})
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        inbox.live.set()
        # Closed pane during pane.read gives ApiError("pane_not_found"), never inbox.health.
        inbox.health.see("events", "events", True)
        with patch.object(herdr, "api", side_effect=herdr.ApiError("pane_not_found")):
            await inbox.check(inbox.panes[s.TID], inbox.versions[s.TID])
        self.now += 12
        inbox.publish(force=True)
        self.assertNotIn("health", worker.messages[-1])

    def test_oversized_health_record_trims_names_cleanly(self):
        all_names = sorted(trouble._FIELDS)
        trouble.health("codex", "0.181.0", "send", "schema", all_names)
        report = self.report()
        self.assertIn("codex", report)
        path = self.root / "trouble" / "current.jsonl"
        line = path.read_bytes().splitlines()[0]
        self.assertLessEqual(len(line), 2048)

    async def test_codex_help_stage_and_agy_disconnect_vs_shape(self):
        import screen
        health = self.clock()
        # screen.start_agent records stage "help" when codex exists but flags are missing.
        worker = s.Bridge(self.root / "help_stage")
        self.addCleanup(worker.ledger.close)
        action = screen.ScreenAction(worker, dict(type="launch", kind="codex", access="ask", ref=None, nonce="nonce_1234"))
        action.cwd, action.pid, action.full_access, action.switches, action.start_choice = str(self.root), "p1", False, [], None
        started = {}
        async def fake_start(args, deadline, *, guard=None, launch_facts=None):
            started["args"], started["facts"] = args, launch_facts
        action.start_in_shell = fake_start
        with (patch.object(herdr, "codex_flags", return_value=set()),
              patch.object(herdr, "codex_present", return_value=True)):
            await action.start_agent()
        self.assertEqual(started["args"], [])
        self.assertEqual(started["facts"]["stage"], "help")
        self.assertIn("help", self.report())
        with (patch.object(herdr, "codex_flags", return_value={"--no-daemon", "--listen"}),
              patch.object(herdr, "codex_present", return_value=True),
              patch.object(codex_host, "start", return_value="unix://local") as start):
            await action.start_agent()
        start.assert_not_awaited()
        self.assertEqual(started["args"], ["--no-daemon"])
        self.assertEqual(started["facts"], dict(stage="help", names=("--remote",)))
        # Agy _watch: transient ConnectionError leaves no health warning; poll shape error does.
        status = health.Status("agy")
        target = replace(a.T, health=status)
        link = agy.AgyLink(Mock(), directory=self.root)
        b1 = agy._Conversation(link, target, "server", a.TRAJ)
        link._watchers[target.terminal_id] = b1, asyncio.current_task()
        async def drop(*args, **kw):
            raise ConnectionError()
            yield
        with patch.object(agy, "_updates", drop):
            await link._watch(b1)
        self.now += 12
        self.assertIsNone(status.card())
        b2 = agy._Conversation(link, target, "server", a.TRAJ)
        link._watchers[target.terminal_id] = b2, asyncio.current_task()
        async def no_stream(*args, **kw):
            raise agy._NoStream()
            yield
        with (patch.object(agy, "_updates", no_stream),
              patch.object(agy, "_rpc", AsyncMock(return_value={"other": 1}))):
            await link._watch(b2)
        self.now += 12
        self.assertEqual(status.card()["lost"], ["send"])
        self.assertIn("GetCascadeTrajectory", self.report())

    async def test_claude_malformed_state_attributed_and_recovers(self):
        import socket
        health = self.clock()
        status = health.Status("claude")
        link = claude.ClaudeLink(Mock(), directory=self.root / "link_bad",
                                 herdr_socket=str(self.root / "herdr"))
        link.herdr_socket = os.path.realpath(str(self.root / "herdr"))
        link.update({c.TID: replace(c.TARGET, health=status)})
        s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        s1.setblocking(False)
        s2.setblocking(False)
        sr, sw = await asyncio.open_connection(sock=s1)
        cr, cw = await asyncio.open_connection(sock=s2)
        self.addCleanup(cw.close)
        with patch.object(claude, "_same_user", return_value=True):
            task = asyncio.create_task(link._accept(sr, sw))
            first = json.loads(await asyncio.wait_for(cr.readline(), 2))
            bad = c.snapshot(engine="not-a-bool", version="2.10.0")
            cw.write(claude.encode({"token": first["token"], "server": first["server"], **bad}) + b"\n")
            await cw.drain()
            await asyncio.wait_for(task, 2)
        self.now += 12
        self.assertEqual(status.card(), dict(version="2.10.0", lost=["send"]))
        # Valid state recovers.
        s3, s4 = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        s3.setblocking(False)
        s4.setblocking(False)
        sr2, sw2 = await asyncio.open_connection(sock=s3)
        cr2, cw2 = await asyncio.open_connection(sock=s4)
        self.addCleanup(cw2.close)
        with patch.object(claude, "_same_user", return_value=True):
            task2 = asyncio.create_task(link._accept(sr2, sw2))
            first2 = json.loads(await asyncio.wait_for(cr2.readline(), 2))
            good = c.snapshot(commands=["model", "effort"], version="2.10.0")
            cw2.write(claude.encode({"token": first2["token"], "server": first2["server"], **good}) + b"\n")
            await cw2.drain()
            await c.until(lambda: c.TID in link.backends)
            self.assertIsNone(status.card())
            cw2.close()
            await asyncio.wait_for(task2, 2)

    async def test_history_progress_compaction_late_stop_and_recovery(self):
        import feed
        from readers import Reader

        for agent in ("claude", "codex", "agy"):
            with self.subTest(agent=agent):
                worker = s.Bridge(self.root / f"hist_{agent}")
                self.addCleanup(worker.ledger.close)
                inbox = worker.inbox
                p = s.pane(agent)
                inbox.panes[s.TID] = p
                session = inbox.sessions.for_pane(p)
                self.clock()
                session.target = replace(s.target(p), health=session.health)
                b = s.FakeBackend(session.target)
                b.finished = ("t0", None)
                session.bind(b)
                session.health.versioned("2.10.0")
                reader = Reader(p)

                def read_items(items, *, snapshot=False, complete_turn=None):
                    batch = feed.Batch("g1", "c1", items, False, "idle")
                    reader.handle = SimpleNamespace(
                        _timeline=SimpleNamespace(turn=complete_turn, state="idle") if complete_turn else None
                    )
                    card, _, _ = reader.summary(batch, snapshot)
                    reader.card = card
                    for item in items:
                        reader.seen[("g1", item["id"])] = True
                    worker.feeds.summary = lambda _: reader.card
                    session.record_read(reader.card)
                    published = inbox.published_card(s.TID, p, False)
                    self.assertFalse(any(k.startswith("_") for k in published))
                    return published.get("health")

                def run_turn(turn, outcome=None):
                    b.turn, b.state, b.finished = turn, "working", None
                    session.bind(b)
                    b.turn, b.state, b.finished = None, "idle", (turn, outcome)
                    session.bind(b)

                self.assertIsNone(read_items([dict(id="a0", kind="assistant", text="ok", turn="t0")], snapshot=True))

                # 1. Record-shown completion (kind == "complete", with and without a user item).
                for n, items in (("c1", []), ("c2", [dict(id="u_c2", kind="user", text="hi", turn="c2")])):
                    run_turn(n)
                    read_items(items, complete_turn=n)
                self.now += 12
                self.assertIsNone(inbox.published_card(s.TID, p, False).get("health"))

                # 2. Compaction-only turns (Claude compact_boundary can have no turnId).
                for n in ("k1", "k2"):
                    run_turn(n)
                    item = dict(id=f"cmp_{n}", kind="notice", notice="compacted", text="Compacted")
                    if agent != "claude":
                        item["turn"] = n
                    read_items([item])
                self.now += 12
                self.assertIsNone(inbox.published_card(s.TID, p, False).get("health"))

                # 3. Non-answer turns with tool/edit/plan/worker progress belonging to that turn.
                for n, kind in (("w1", "tool"), ("w2", "edit"), ("w3", "plan"), ("w4", "worker")):
                    run_turn(n)
                    read_items([
                        dict(id=f"u_{n}", kind="user", text="go", turn=n),
                        dict(id=f"{kind}_{n}", kind=kind, label="work", turn=n),
                    ])
                self.now += 12
                self.assertIsNone(inbox.published_card(s.TID, p, False).get("health"))

                # 4. Stop race: turn ends with outcome=None, then backend learns outcome="stopped" later.
                for n in ("s1", "s2"):
                    run_turn(n, None)
                    read_items([dict(id=f"u_{n}", kind="user", text="stop", turn=n)])
                    b.finished = (n, "stopped")
                    session.bind(b)
                self.now += 12
                self.assertIsNone(inbox.published_card(s.TID, p, False).get("health"))

                # One real gap + one late-stopped turn retracts the second gap back below 2.
                run_turn("g1", None)
                read_items([dict(id="u_g1", kind="user", text="miss", turn="g1")])
                run_turn("g2", None)
                read_items([dict(id="u_g2", kind="user", text="stop2", turn="g2")])
                b.finished = ("g2", "stopped")
                session.bind(b)
                self.now += 12
                self.assertIsNone(inbox.published_card(s.TID, p, False).get("health"))

                # 5. Real loss still warns (2 consecutive turns with nothing of the assistant reaching the record),
                #    and recovers when a later turn writes an answer or notice even if that later turn is stopped.
                run_turn("m1", None)
                read_items([dict(id="u_m1", kind="user", text="lost1", turn="m1")])
                self.now += 12
                self.assertEqual(inbox.published_card(s.TID, p, False).get("health"),
                                 dict(version="2.10.0", lost=["history"]))
                # Turn m2 writes an answer and then ends stopped -> gap must clear immediately.
                run_turn("m2", "stopped")
                self.assertIsNone(read_items([dict(id="a_m2", kind="assistant", text="partial", turn="m2")]))

                # Same recovery when a later turn emits an error notice and fails.
                for n in ("m3", "m4"):
                    run_turn(n, None)
                    read_items([dict(id=f"u_{n}", kind="user", text="lost", turn=n)])
                self.now += 12
                self.assertEqual(inbox.published_card(s.TID, p, False).get("health"),
                                 dict(version="2.10.0", lost=["history"]))
                run_turn("m5", "failed")
                self.assertIsNone(read_items([dict(id="n_m5", kind="notice", notice="error", text="err", turn="m5")]))
                session.close()

    async def test_codex_title_false_positives_and_real_format_change(self):
        health = self.clock()
        priv_path = str(codex_host.folder() / "0123456789ab.sock")
        shared_path = str(self.root / "shared.sock")

        async def scan(path, target, threads):
            server = codex.CodexServer(Mock(), path)
            status = health.Status("codex")
            status.versioned("0.180.0")
            t = replace(target, health=status)
            server.update({t.terminal_id: t})
            by_id = {row["id"]: row for row in threads}

            async def fake_rpc(method, params=None):
                if method == "thread/loaded/list":
                    return dict(data=list(by_id), nextCursor=None)
                if method == "thread/read":
                    return dict(thread=by_id[params["threadId"]])
                raise AssertionError(method)

            conn = SimpleNamespace(
                unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False),
                rpc=AsyncMock(side_effect=fake_rpc))
            await server._scan(conn)
            self.now += 12
            return status.card(), server

        orig = x.thread(x.SID, name="Orchard", preview="Pick pears", cwd="/garden")
        forked = x.thread(x.OTHER, name="Orchard", preview="Pick pears", cwd="/garden", forkedFromId=x.SID)
        other = x.thread(x.OTHER, name="Tool shed", preview="Tools", cwd="/garden", createdAt=50)
        child = dict(id="child-1", name=None, preview="", cwd="/garden", path="/rollout-child",
                     status=dict(type="active", activeFlags=[]), parentThreadId=x.SID,
                     source={"subAgent": "helper"}, threadSource="subagent")
        cjk = x.thread(x.SID, name="中文项目工作记录标题", preview="中文内容", cwd="/garden")

        # Private server: folder-only title after /new -> silent.
        card, _ = await scan(priv_path, replace(x.TARGET, title="garden", session_id=None), [orig])
        self.assertIsNone(card)

        # Private server: /fork (two competing same-name conversations) -> silent, and _match stays empty.
        card, srv = await scan(priv_path, replace(x.TARGET, title="Orchard | garden", session_id=None), [orig, forked])
        self.assertIsNone(card)
        self.assertEqual(codex._match({x.TARGET.terminal_id: replace(x.TARGET, title="Orchard | garden", session_id=None)},
                                      {orig["id"]: orig, forked["id"]: forked}), {})

        # Private server: nameless child subagent competing -> silent, and _match/_competes stay unchanged.
        card, _ = await scan(priv_path, replace(x.TARGET, title="Orchard | garden", session_id=None), [orig, child])
        self.assertIsNone(card)
        self.assertTrue(codex._competes(replace(x.TARGET, title="Orchard | garden", session_id=None), child))
        self.assertEqual(codex._match({x.TARGET.terminal_id: replace(x.TARGET, title="Orchard | garden", session_id=None)},
                                      {orig["id"]: orig, child["id"]: child}), {})

        # Private server: short clipped CJK title (<16 chars) with a nameless child in metadata -> silent.
        card, _ = await scan(priv_path, replace(x.TARGET, title="中文项目… | garden", session_id=None), [cjk, child])
        self.assertIsNone(card)

        # Shared server: Herdr still holds older session_id after /new (folder-only), /resume (loaded), or /new+/resume (unloaded).
        for title, threads in (
                ("garden", [orig]),
                ("Tool shed | garden", [orig, other]),
                ("Brand new task | garden", [orig]),
                ("Orchard | garden", [orig, forked]),
        ):
            with self.subTest(shared_title=title):
                card, _ = await scan(shared_path, replace(x.TARGET, title=title, session_id=x.SID, argv=("codex",)), threads)
                self.assertIsNone(card)

        # Real unreadable title format STILL warns on both private and shared servers.
        card, _ = await scan(priv_path, replace(x.TARGET, title="Changed Layout Only", session_id=None), [orig])
        self.assertEqual(card, dict(version="0.180.0", lost=["send"]))
        card, _ = await scan(priv_path, replace(x.TARGET, title="★ Orchard | garden", session_id=None), [orig])
        self.assertEqual(card, dict(version="0.180.0", lost=["send"]))
        card, _ = await scan(shared_path, replace(x.TARGET, title="Changed Layout Only", session_id=x.SID, argv=("codex",)), [orig])
        self.assertEqual(card, dict(version="0.180.0", lost=["send"]))

    async def test_ask_terminal_only_and_oversized_requests_no_loss(self):
        health = self.clock()

        # Antigravity: intentional terminal-only interactions and size limits are no loss.
        astatus = health.Status("agy")
        atarget = replace(a.T, health=astatus)
        link = agy.AgyLink(Mock(), directory=self.root)
        ab = agy._Conversation(link, atarget, "server", a.TRAJ)
        link._watchers[atarget.terminal_id] = ab, None
        base = dict(conversationId=atarget.session_id, trajectoryId=a.TRAJ, status=a.RUN)

        def push_agy(step, idx):
            ab.apply(dict(base, mainTrajectoryUpdate=dict(stepsUpdate=dict(
                indices=[idx], steps=[step], totalLength=idx + 1))))

        long_cmd = "echo " + "x" * 4200
        long_diff = "a\n" * 18000
        agy_terminal_cases = [
            ("filePermission", dict(a.COMMAND, requestedInteraction=dict(filePermission={}))),
            ("mcp", dict(a.COMMAND, requestedInteraction=dict(mcp={}))),
            ("runCommand", dict(a.COMMAND, requestedInteraction=dict(runCommand={}))),
            ("elicitation", dict(a.COMMAND, requestedInteraction=dict(elicitation={}))),
            ("artifactReview", dict(a.COMMAND, requestedInteraction=dict(artifactReview={}))),
            ("planReview", dict(a.COMMAND, requestedInteraction=dict(planReview={}))),
            ("browser", dict(a.COMMAND, requestedInteraction=dict(permission=dict(
                resource=dict(action="browser", target="local"))))),
            ("long_command", dict(a.COMMAND,
                                  requestedInteraction=dict(permission=dict(
                                      resource=dict(action="command", target=long_cmd))),
                                  generic=dict(args=dict(CommandLine=long_cmd)))),
            ("long_note", dict(a.COMMAND,
                               generic=dict(args=dict(CommandLine="printf fruit", toolSummary="n" * 1200)))),
            ("long_warning", dict(a.COMMAND,
                                  requestedInteraction=dict(permission=dict(
                                      resource=dict(action="command", target="printf fruit"),
                                      warning="w" * 1200)))),
            ("long_diff", dict(a.FILE, generic=dict(args=dict(Path="fruit.txt", Content=long_diff)))),
            ("many_options", dict(a.ASK, requestedInteraction=dict(askQuestion=dict(questions=[
                dict(question="Pick?", options=[dict(id=f"o{i}", text=f"Opt {i}") for i in range(65)])])))),
        ]
        for idx, (label, step) in enumerate(agy_terminal_cases):
            with self.subTest(agy=label):
                push_agy(step, idx)
                self.assertEqual(ab.state, "needs_you")
                self.assertEqual(ab.requests, {})
                self.now += 12
                self.assertIsNone(astatus.card())
                # Mark step done before next case.
                ab.apply(dict(base, mainTrajectoryUpdate=dict(stepsUpdate=dict(
                    indices=[idx], steps=[dict(step, status="CORTEX_STEP_STATUS_DONE")], totalLength=idx + 1))))

        # Unexpected shape on Antigravity still warns lost: ["ask"].
        push_agy(dict(a.ASK, requestedInteraction=dict(unexpectedNewOneof={})), len(agy_terminal_cases))
        self.now += 12
        self.assertEqual((astatus.card() or {}).get("lost"), ["ask"])

        # Codex: isSecret and size-limit refusals are no loss, while unexpected shapes still warn.
        cstatus = health.Status("codex")
        cstatus.versioned("0.180.0")
        ctarget = replace(x.TARGET, health=cstatus)
        server = codex.CodexServer(Mock(), str(self.root / "fake-codex"))
        conn = SimpleNamespace(unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False))
        cb = codex.CodexBackend(server, conn, ctarget, x.SID)
        cb._ready = True
        cb._events = None
        cb._publish()

        codex_terminal_cases = [
            ("secret_blocking", codex.INPUT,
             dict(turnId="t1", questions=[dict(id="q1", question="Token?", isSecret=True)])),
            ("secret_optional", codex.INPUT,
             dict(turnId="t1", isBlocking=False, questions=[dict(id="q1", question="Token?", isSecret=True)])),
            ("long_command", codex.COMMAND,
             dict(turnId="t1", command="echo " + "x" * 4200, availableDecisions=["accept", "cancel"])),
            ("long_note", codex.COMMAND,
             dict(turnId="t1", command="echo hi", reason="r" * 1200, availableDecisions=["accept", "cancel"])),
            ("long_warning", codex.COMMAND,
             dict(turnId="t1", command="echo hi", grantRoot="/" + "d" * 1200, availableDecisions=["accept", "cancel"])),
            ("long_execpolicy_option", codex.COMMAND,
             dict(turnId="t1", command="echo hi",
                  availableDecisions=[dict(acceptWithExecpolicyAmendment=dict(
                      execpolicy_amendment=["echo", "z" * 520])), "cancel"])),
        ]
        for idx, (label, method, params) in enumerate(codex_terminal_cases):
            with self.subTest(codex=label):
                rid = f"req-{idx}"
                cb._add(method, rid, params)
                cb._publish()
                self.assertEqual(cb.state, "needs_you")
                self.assertEqual(cb.requests, {})
                self.now += 12
                self.assertIsNone(cstatus.card())
                cb.event("serverRequest/resolved", {"params": {"requestId": rid}})

        # Oversized FILE patch (many paths > 4 KiB) arriving via _patch is also no loss.
        cb._add(codex.FILE, "req-file", dict(turnId="t1", itemId="item-big"))
        cb._patch("item-big", [dict(path=f"/garden/file_{i:04d}_{'p'*40}.py", kind=dict(type="update"),
                                    diff="@@ -1,1 +1,1 @@\n-a\n+b\n") for i in range(90)])
        cb._publish()
        self.assertEqual(cb.state, "needs_you")
        self.assertEqual(cb.requests, {})
        self.now += 12
        self.assertIsNone(cstatus.card())
        cb.event("serverRequest/resolved", {"params": {"requestId": "req-file"}})

        # Unexpected Codex request shape still warns lost: ["ask"].
        cb._add(codex.COMMAND, "req-bad", dict(turnId="t1", command="echo hi", availableDecisions=[{"bogus": 1}]))
        cb._publish()
        self.now += 12
        self.assertEqual((cstatus.card() or {}).get("lost"), ["ask"])

    async def test_agy_stream_disconnects_vs_unimplemented_and_schema(self):
        health = self.clock()

        def connect_frame(flag, body):
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            return bytes([flag]) + len(raw).to_bytes(4, "big") + raw

        async def run_watch_with(updates_fn):
            status = health.Status("agy")
            target = replace(a.T, health=status)
            link = agy.AgyLink(Mock(), directory=self.root)
            b = agy._Conversation(link, target, "server", a.TRAJ)
            link._watchers[target.terminal_id] = b, asyncio.current_task()
            with patch.object(agy, "_updates", updates_fn):
                await link._watch(b)
            self.now += 12
            return status.card()

        def fake_post_chunks(chunks):
            from contextlib import asynccontextmanager
            @asynccontextmanager
            async def post(*args, **kw):
                async def gen():
                    for c_bytes in chunks:
                        yield c_bytes
                yield gen()
            return post

        async def run_watch_post(chunks):
            status = health.Status("agy")
            target = replace(a.T, health=status)
            link = agy.AgyLink(Mock(), directory=self.root)
            b = agy._Conversation(link, target, "server", a.TRAJ)
            link._watchers[target.terminal_id] = b, asyncio.current_task()
            with patch.object(agy, "_post", fake_post_chunks(chunks)):
                await link._watch(b)
            self.now += 12
            return status.card()

        # 1. End-of-stream frame (flag 2): clean {} or canceled error -> disconnect, no health loss.
        for label, body in (("empty", {}), ("canceled", {"error": {"code": "canceled", "message": "done"}})):
            with self.subTest(end_frame=label):
                self.assertIsNone(await run_watch_post([connect_frame(2, body)]))

        # 2. End-of-stream frame (flag 2) naming an unimplemented method -> loss!
        card = await run_watch_post([
            connect_frame(2, {"error": {"code": "unimplemented", "message": "method not implemented"}})])
        self.assertEqual((card or {}).get("lost"), ["send"])

        # 3. Non-200 HTTP response (503) in _post -> disconnect (refuses, no health loss).
        reader = asyncio.StreamReader()
        reader.feed_data(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
        reader.feed_eof()
        writer = SimpleNamespace(
            get_extra_info=lambda k: ("127.0.0.1", 55555),
            write=lambda _: None, drain=AsyncMock(), close=lambda: None,
        )
        ep = agy._Endpoint(self.root / "cli_1.json", 1, a.T.pid, (1, 1, 1))
        with (patch.object(asyncio, "open_connection", AsyncMock(return_value=(reader, writer))),
              patch.object(agy, "_credential", return_value=b"tok")):
            with self.assertRaises(ConnectionError):
                async with agy._post(ep, "StreamAgentStateUpdates", {}, stream=True):
                    pass
            # Through _watch, 503 produces no health warning.
            reader2 = asyncio.StreamReader()
            reader2.feed_data(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
            reader2.feed_eof()
            with patch.object(asyncio, "open_connection", AsyncMock(return_value=(reader2, writer))):
                status = health.Status("agy")
                target = replace(a.T, health=status)
                link = agy.AgyLink(Mock(), directory=self.root)
                b = agy._Conversation(link, target, ep, a.TRAJ)
                link._watchers[target.terminal_id] = b, asyncio.current_task()
                await link._watch(b)
                self.now += 12
                self.assertIsNone(status.card())

        # 4. _credential: not-yet-accepted connection and rewritten cli_<port>.json keep refusing as ConnectionError (no health loss).
        cred_file = self.root / "cli_1234.json"
        cred_file.write_text(json.dumps(dict(pid=a.T.pid, httpPort=1234, csrfToken="abc")))
        os.chmod(cred_file, 0o600)
        ep_cred = agy._Endpoint(cred_file, 1234, a.T.pid, agy._stamp(cred_file.lstat()))
        with (patch.object(agy, "_connections", return_value={"127.0.0.1:1234"}),
              patch.object(agy, "_name", return_value="agy"),
              patch.object(agy.time, "sleep", lambda _: None),
              patch.object(agy.time, "monotonic", side_effect=[0.0, 1.0, 2.0])):
            with self.assertRaises(ConnectionError):
                agy._credential(ep_cred, 55555)
        stale_ep = agy._Endpoint(cred_file, 1234, a.T.pid, (0, 0, 0))
        with (patch.object(agy, "_connections", return_value={"127.0.0.1:1234", "127.0.0.1:1234->127.0.0.1:55555"}),
              patch.object(agy, "_name", return_value="agy")):
            with self.assertRaises(ConnectionError):
                agy._credential(stale_ep, 55555)

        # 5. Step-count rewind in apply() -> disconnect, no health loss.
        async def rewinding(*args, **kw):
            yield dict(conversationId=a.T.session_id, trajectoryId=a.TRAJ, status=a.IDLE,
                       mainTrajectoryUpdate=dict(stepsUpdate=dict(indices=[0, 1], steps=[a.START, a.START], totalLength=2)))
            yield dict(conversationId=a.T.session_id, trajectoryId=a.TRAJ, status=a.IDLE,
                       mainTrajectoryUpdate=dict(stepsUpdate=dict(indices=[], steps=[], totalLength=1)))
        self.assertIsNone(await run_watch_with(rewinding))

        # 6. Unknown frame flag still reports schema loss.
        self.assertEqual(((await run_watch_post([connect_frame(3, {})])) or {}).get("lost"), ["send"])

    async def test_codex_sticky_health_recovery_and_queue_add_reconnect(self):
        health = self.clock()
        status = health.Status("codex")
        server = codex.CodexServer(Mock(), str(self.root / "fake-sticky"))
        # codex resume <SID> -> /new -> Herdr now reports OTHER while argv still holds resume <SID>.
        provisional = replace(x.TARGET, argv=("codex", "resume", x.SID), session_id=None, health=status)
        server.update({provisional.terminal_id: provisional})
        with (patch.object(codex, "_versions", {}), patch.object(codex, "_issues", {}),
              patch.object(codex.subprocess, "run", return_value=SimpleNamespace(stdout=b"codex-cli 0.182.0"))):
            self.assertFalse(await server._compatible("client/0.181.0"))
        self.now += 12
        self.assertEqual(status.card(), dict(version="0.181.0", lost=["send"]))
        # Now /new gets session_id = OTHER (disagrees with resume <SID>), and server recovers.
        switched = replace(provisional, session_id=x.OTHER)
        server.update({switched.terminal_id: switched})
        # self.unavailable keeps its present rule (_explicit(t) != "" is False for switched).
        self.assertNotIn(switched.terminal_id, server.unavailable)
        self.assertTrue(await server._compatible("client/0.180.0"))
        self.assertIsNone(status.card())

        # Sticky scan and compatible both clear when a CodexBackend attaches on switched.
        status.see("mismatch", "send", False, ("--version",), key="compatible")
        status.see("rpc", "send", False, (), key="scan")
        self.now += 12
        self.assertEqual(status.card(), dict(version="0.180.0", lost=["send"]))
        conn1 = SimpleNamespace(unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False),
                                rpc=AsyncMock(return_value={"data": [], "nextCursor": None}))
        backend1 = codex.CodexBackend(server, conn1, switched, x.OTHER)
        backend1._ready = True
        backend1._events = None
        backend1._publish()
        self.assertIsNone(status.card())

        # queue:add fails on conn1 (remains failed across refresh_queue), then clears on new conn2.
        conn1.unsupported.add("thread/queue/add")
        backend1._publish()
        await backend1.refresh_queue()
        self.now += 12
        self.assertEqual(status.card(), dict(version="0.180.0", lost=["queue"]))
        conn2 = SimpleNamespace(unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False),
                                rpc=AsyncMock(return_value={"data": [], "nextCursor": None}))
        backend2 = codex.CodexBackend(server, conn2, switched, x.OTHER)
        backend2._ready = True
        backend2._events = None
        backend2._publish()
        self.assertIsNone(status.card())

    async def test_claude_older_module_reopen_and_suppressed_missing_timer(self):
        import socket
        health = self.clock()
        link_dir = self.root / "claude-link-f6"
        link_dir.mkdir(mode=0o700)
        old_mod = str(link_dir / "mod-000000000000")
        new_mod = str(link_dir / claude._module_name())

        # 1. Older mod-<digest> that does not come offers reopen and sets no health warning.
        status_old = health.Status("claude")
        changed = Mock()
        link = claude.ClaudeLink(changed, directory=link_dir, herdr_socket=str(self.root / "herdr"))
        link.herdr_socket = os.path.realpath(str(self.root / "herdr"))
        link.server = SimpleNamespace(close=lambda: None, wait_closed=AsyncMock())
        self.addAsyncCleanup(link.__aexit__, None, None, None)
        old_target = replace(c.TARGET, pid=500, group=500,
                             argv=("claude", "--plugin-dir", old_mod), health=status_old)
        with (patch.object(claude, "MISSING", .05),
              patch.object(claude, "switches", return_value=["--plugin-dir", new_mod])):
            link.update({c.TID: old_target})
            await asyncio.sleep(.12)
        self.assertEqual(link.unavailable, {c.TID: "reopen"})
        self.now += 50
        self.assertIsNone(status_old.card())

        # Older mod-<digest> whose relay sends an incompatible state also sets no health warning.
        s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        s1.setblocking(False)
        s2.setblocking(False)
        sr, sw = await asyncio.open_connection(sock=s1)
        cr, cw = await asyncio.open_connection(sock=s2)
        self.addCleanup(cw.close)
        with patch.object(claude, "_same_user", return_value=True):
            task = asyncio.create_task(link._accept(sr, sw))
            first = json.loads(await asyncio.wait_for(cr.readline(), 2))
            bad_old = c.snapshot(engine="not-a-bool", version="2.10.0", pid=500, group=500)
            cw.write(claude.encode({"token": first["token"], "server": first["server"], **bad_old}) + b"\n")
            await cw.drain()
            await asyncio.wait_for(task, 2)
        self.now += 12
        self.assertIsNone(status_old.card())
        link.update({})

        # 2. 30 s _missing timer does not run while paused (newborn / launch_pending / Ctrl-Z),
        #    and Session.warning begins the count anew when suppression ends.
        for mode in ("newborn", "launch_pending", "ctrl_z"):
            with self.subTest(pause_mode=mode):
                worker = s.Bridge(self.root / f"cl_pause_{mode}")
                self.addCleanup(worker.ledger.close)
                inbox = worker.inbox
                p = s.pane("claude")
                inbox.panes[s.TID] = p
                session = inbox.sessions.for_pane(p)
                cur_target = replace(s.target(p), pid=600, group=600,
                                     argv=("claude", "--plugin-dir", new_mod), health=session.health)
                session.target = cur_target
                plink = claude.ClaudeLink(Mock(), directory=link_dir, herdr_socket=str(self.root / "herdr"))
                plink.server = SimpleNamespace(close=lambda: None, wait_closed=AsyncMock())
                plink.paused = inbox.sessions.claude_paused
                inbox.sessions.providers["claude"] = plink
                self.addAsyncCleanup(plink.__aexit__, None, None, None)

                if mode == "newborn":
                    p["newborn"] = True
                elif mode == "launch_pending":
                    p["launch_pending"] = True
                else:
                    inbox.process_cache[s.TID] = (0, True)

                with (patch.object(claude, "MISSING", .05),
                      patch.object(claude, "switches", return_value=["--plugin-dir", new_mod])):
                    plink.update({s.TID: cur_target})
                    await asyncio.sleep(.12)
                    # Still paused past MISSING: must not have recorded state missing yet.
                    self.assertNotIn("state", session.health.missing)
                    self.assertIsNone(session.warning())

                    # End pause: count must begin anew, so immediately after unpause still None.
                    p["newborn"] = False
                    p["launch_pending"] = False
                    inbox.process_cache.pop(s.TID, None)
                    self.assertIsNone(session.warning())
                    self.assertNotIn("state", session.health.missing)

                    # After MISSING elapses unpaused, state missing fires and warns after GRACE.
                    await asyncio.sleep(.12)
                    self.assertIn("state", session.health.missing)
                    self.now += 12
                    self.assertEqual((session.warning() or {}).get("lost"), ["send"])
                plink.update({})
                session.close()

        # Also check Session.warning resets a pre-aged state warning when suppression ends directly.
        worker = s.Bridge(self.root / "cl_suppressed_direct")
        self.addCleanup(worker.ledger.close)
        p = s.pane("claude")
        p["newborn"] = True
        worker.inbox.panes[s.TID] = p
        session = worker.inbox.sessions.for_pane(p)
        session.health.see("module", "send", True)
        self.assertIsNone(session.warning())
        session.health.see("state", "send", False)
        self.now += 45
        self.assertIsNone(session.warning())
        p["newborn"] = False
        self.assertIsNone(session.warning())  # count began anew when suppression ended
        self.now += 12
        self.assertEqual((session.warning() or {}).get("lost"), ["send"])
        session.close()

        # 3. AskUserQuestion with >4 options stays a real loss (part 3 unchanged).
        status_q = health.Status("claude")
        qlink = claude.ClaudeLink(Mock(), directory=link_dir, herdr_socket=str(self.root / "herdr"))
        qlink.herdr_socket = os.path.realpath(str(self.root / "herdr"))
        qlink.update({c.TID: replace(c.TARGET, health=status_q)})
        self.addAsyncCleanup(qlink.__aexit__, None, None, None)
        s3, s4 = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        s3.setblocking(False)
        s4.setblocking(False)
        sr3, sw3 = await asyncio.open_connection(sock=s3)
        cr3, cw3 = await asyncio.open_connection(sock=s4)
        self.addCleanup(cw3.close)
        big_ask = dict(id="ask-big", kind="choice", via="hook", tool="AskUserQuestion",
                       input={"questions": [dict(question="Pick?", options=[
                           dict(label=f"O{i}") for i in range(5)])]})
        with patch.object(claude, "_same_user", return_value=True):
            task3 = asyncio.create_task(qlink._accept(sr3, sw3))
            first3 = json.loads(await asyncio.wait_for(cr3.readline(), 2))
            bad_q = c.snapshot([big_ask], version="2.10.0")
            cw3.write(claude.encode({"token": first3["token"], "server": first3["server"], **bad_q}) + b"\n")
            await cw3.drain()
            await asyncio.wait_for(task3, 2)
        self.now += 12
        self.assertEqual(status_q.card(), dict(version="2.10.0", lost=["send"]))

    async def test_codex_idle_before_turn_completed_counts_missing_history_once(self):
        # Finding 5: when Codex reports idle before turn/completed, each completed turn
        # still counts once toward missing history, and duplicate binds do not double-count.
        import feed
        from readers import Reader

        worker = s.Bridge(self.root / "hist_codex_order")
        self.addCleanup(worker.ledger.close)
        inbox = worker.inbox
        p = s.pane("codex")
        inbox.panes[s.TID] = p
        session = inbox.sessions.for_pane(p)
        self.clock()
        session.target = replace(s.target(p), health=session.health)
        session.health.versioned("0.180.0")
        server = SimpleNamespace(backends={}, changed=lambda tid: session.bind(server.backends.get(tid)),
                                 wake=asyncio.Event())
        conn = SimpleNamespace(unsupported=set(), rpc=AsyncMock())
        driver = codex.CodexBackend(server, conn, session.target, "garden")
        driver._events, driver._ready = None, True
        driver._publish()
        reader = Reader(p)

        def read_items(items, *, snapshot=False):
            batch = feed.Batch("g1", "c1", items, False, "idle")
            card, _, _ = reader.summary(batch, snapshot)
            reader.card = card
            for item in items:
                reader.seen[("g1", item["id"])] = True
            worker.feeds.summary = lambda _: reader.card
            session.record_read(reader.card)
            return inbox.published_card(s.TID, p, False).get("health")

        def emit(method, **params):
            driver.event(method, dict(params=params))

        self.assertIsNone(read_items([dict(id="a0", kind="assistant", text="ok", turn="t0")], snapshot=True))

        # Turn 1: idle arrives BEFORE turn/completed; duplicate idle/bind must count only once.
        emit("turn/started", turn=dict(id="t1", status="inProgress", items=[]))
        emit("thread/status/changed", status=dict(type="idle"))
        emit("turn/completed", turn=dict(id="t1", status="completed", items=[]))
        session.bind(driver)  # duplicate bind with same finished must not double-count
        self.assertEqual(session.history.gaps, ["t1"])
        self.assertIsNone(read_items([dict(id="u1", kind="user", text="hi", turn="t1")]))
        self.now += 12
        self.assertIsNone(inbox.published_card(s.TID, p, False).get("health"))

        # Turn 2: again idle before turn/completed, still nothing written by assistant -> warns!
        emit("turn/started", turn=dict(id="t2", status="inProgress", items=[]))
        emit("thread/status/changed", status=dict(type="idle"))
        emit("turn/completed", turn=dict(id="t2", status="completed", items=[]))
        self.assertEqual(session.history.gaps, ["t1", "t2"])
        read_items([dict(id="u2", kind="user", text="again", turn="t2")])
        self.now += 12
        self.assertEqual(inbox.published_card(s.TID, p, False).get("health"),
                         dict(version="0.180.0", lost=["history"]))
        session.close()

    async def test_codex_unmeasurable_long_cjk_folder_no_warning_and_no_match(self):
        # Finding 6: on Python 3.14 (without unicodedata.iter_graphemes), a clipped >24-char
        # non-ASCII folder name is "cannot say": writing stays cautious (no match), no warning.
        import unicodedata as real_ud

        health = self.clock()
        priv_path = str(codex_host.folder() / "fedcba987654.sock")
        py314_ud = SimpleNamespace(normalize=real_ud.normalize)
        long_cjk = "这是一个超过二十四个字符的中文项目目录名称测试目录名"
        clipped_cjk = long_cjk[:21] + "..."
        cwd = "/work/" + long_cjk
        orig = x.thread(x.SID, name="Orchard", preview="Pick pears", cwd=cwd)
        combining = "x\u0301\u0302" * 10
        cwd_comb = "/work/" + combining
        comb_thread = x.thread(x.SID, name="Orchard", preview="Pick pears", cwd=cwd_comb)

        async def scan(target, threads):
            server = codex.CodexServer(Mock(), priv_path)
            status = health.Status("codex")
            status.versioned("0.180.0")
            t = replace(target, health=status)
            server.update({t.terminal_id: t})
            by_id = {row["id"]: row for row in threads}

            async def fake_rpc(method, params=None):
                if method == "thread/loaded/list":
                    return dict(data=list(by_id), nextCursor=None)
                if method == "thread/read":
                    return dict(thread=by_id[params["threadId"]])
                raise AssertionError(method)

            conn = SimpleNamespace(
                unsupported=set(), writer=SimpleNamespace(is_closing=lambda: False),
                rpc=AsyncMock(side_effect=fake_rpc))
            await server._scan(conn)
            self.now += 12
            return status.card(), server

        with patch.object(codex.codex_sessions, "unicodedata", py314_ud):
            t_clipped = replace(x.TARGET, cwd=cwd, title=f"Orchard | {clipped_cjk}", session_id=None)
            card, _ = await scan(t_clipped, [orig])
            self.assertIsNone(card)
            self.assertEqual(codex._match({t_clipped.terminal_id: t_clipped}, {orig["id"]: orig}), {})
            self.assertFalse(codex.codex_sessions.folder_matches(cwd, clipped_cjk))

            # Folder-only title with unmeasurable long CJK folder also warns nothing.
            t_only = replace(x.TARGET, cwd=cwd, title=clipped_cjk, session_id=None)
            card, _ = await scan(t_only, [orig])
            self.assertIsNone(card)

            # Long non-ASCII name with combining marks (unclipped) also warns nothing and stays cautious.
            t_comb = replace(x.TARGET, cwd=cwd_comb, title=f"Orchard | {combining}", session_id=None)
            card, _ = await scan(t_comb, [comb_thread])
            self.assertIsNone(card)
            self.assertEqual(codex._match({t_comb.terminal_id: t_comb}, {comb_thread["id"]: comb_thread}), {})

            # Real title format breaks in that same folder still warn lost: ["send"].
            for bad_title in (f"★ Orchard | {clipped_cjk}", "Changed Layout Only"):
                with self.subTest(bad_title=bad_title):
                    card, _ = await scan(replace(x.TARGET, cwd=cwd, title=bad_title, session_id=None), [orig])
                    self.assertEqual(card, dict(version="0.180.0", lost=["send"]))

    async def test_agy_redacted_secret_command_terminal_only_no_warning(self):
        # Finding 7: a command altered by our own secret redaction is _TerminalOnly (no ask warning),
        # while schema mismatches still warn lost: ["ask"].
        health = self.clock()
        astatus = health.Status("agy")
        atarget = replace(a.T, health=astatus)
        link = agy.AgyLink(Mock(), directory=self.root)
        ab = agy._Conversation(link, atarget, "server", a.TRAJ)
        link._watchers[atarget.terminal_id] = ab, None
        base = dict(conversationId=atarget.session_id, trajectoryId=a.TRAJ, status=a.RUN)

        def push(step, idx):
            ab.apply(dict(base, mainTrajectoryUpdate=dict(stepsUpdate=dict(
                indices=[idx], steps=[step], totalLength=idx + 1))))

        secret_cmd = "curl -H 'Authorization: Bearer sk-1234567890abcdef123456' https://example.test"
        secret_step = dict(
            a.COMMAND,
            requestedInteraction=dict(permission=dict(
                resource=dict(action="command", target=secret_cmd))),
            generic=dict(args=dict(CommandLine=secret_cmd)),
        )
        push(secret_step, 0)
        self.assertEqual(ab.state, "needs_you")
        self.assertEqual(ab.requests, {})
        self.now += 12
        self.assertIsNone(astatus.card())

        # Resolve and check that a protocol mismatch (CommandLine != target) still warns even with a secret.
        push(dict(secret_step, status="CORTEX_STEP_STATUS_DONE"), 0)
        bad_step = dict(
            a.COMMAND,
            requestedInteraction=dict(permission=dict(
                resource=dict(action="command", target=secret_cmd))),
            generic=dict(args=dict(CommandLine="curl https://other.test")),
        )
        push(bad_step, 1)
        self.now += 12
        self.assertEqual((astatus.card() or {}).get("lost"), ["ask"])


if __name__ == "__main__":
    unittest.main()
