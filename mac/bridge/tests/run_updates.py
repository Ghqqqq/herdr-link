"""Replay ordinary reads from invented versions of the four programs."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parents[1] / "desktop/desk")]
import claude_link
import agy_link
import codex_server
import health
import herdr
import run_claude_link as c
import run_agy_link as a
import run_codex_server as x
import run_feed as f
import run_sessions as s
import runtime
import sessions
import trouble
from backend import Question


class Updates(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp"))).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), HERDR_LINK_SHARED=str(self.root / "shared"),
                                     HERDR_LINK_CODEX_DIR=str(self.root)))
        self.now = 100
        self.enterContext(patch.object(health, "monotonic", lambda: self.now))
        self.report = self.enterContext(patch.object(trouble, "health"))

    async def test_claude_handshake_then_state(self):
        status = health.Status("claude")
        with patch.object(claude_link, "refresh"):
            link = await self.enterAsyncContext(claude_link.ClaudeLink(
                Mock(), directory=self.root / "link", herdr_socket=str(self.root / "herdr")))
        link.update({c.TID: replace(c.TARGET, health=status)})
        other = await c.Fake().join(link)
        other.send(c.snapshot(session="another", v=3))
        await other.close()
        await c.until(lambda: not link.peers)
        self.now += 12
        self.assertIsNone(status.card())
        for changes, stage in ((dict(v=3), "handshake"), (dict(v=2, engine=None), "state")):
            peer = await c.Fake().join(link)
            peer.send(c.snapshot(**changes))
            await peer.close()
            await c.until(lambda: not link.peers)
            self.now += 12
            self.assertEqual((status.card() or {}).get("lost"), ["send"])
            self.assertEqual(self.report.call_args.args[3], stage)
            self.assertEqual(self.report.call_args.args[4], ("v",) if stage == "handshake" else ("engine",))
            self.assertTrue(trouble._facts(*self.report.call_args.args)["names"])
        peer = await c.Fake().join(link)
        self.addAsyncCleanup(peer.close)
        peer.send(c.snapshot())
        await c.until(lambda: link.backends)
        self.assertIsNone(status.card())

    def test_help_layout(self):
        program = self.root / "cli"
        program.touch()
        layout = b"--no-daemon\r\n-r,\x1b[1m--remote\x1b[0m[=URL]\r\n--listen <URL>\r\n"
        with (patch.object(herdr, "CODEX", str(program)),
              patch.object(herdr.subprocess, "run", return_value=SimpleNamespace(stdout=layout)) as run):
            self.assertEqual(herdr.codex_flags(), {"--no-daemon", "--remote", "--listen"})
            self.assertEqual(herdr.codex_switches(), ["--no-daemon"])
            self.assertEqual(run.call_count, 1)
            program.write_bytes(b"changed")
            run.return_value.stdout = b"--no-daemons\nUse --listen here\n--remote-token <token>\n"
            self.assertEqual(herdr.codex_flags(), set())

    def test_shipped_method_report(self):
        methods = codex_server.CALLS | codex_server.EVENTS | codex_server.REQUESTS | {"initialized", "thread/started"}
        for name in sorted(methods):
            with self.subTest(name=name):
                facts = trouble._facts("codex", "0.181.0", "send", "schema", (name,))
                self.assertEqual(facts["names"], [name])
        self.assertEqual(set(codex_server.METHOD_DIGESTS), methods)
        changed = dict(codex_server.METHOD_DIGESTS, **{"turn/start": "another signature"})
        with patch.object(codex_server, "_method_digests", return_value=changed):
            self.assertEqual(codex_server._changed_methods({}), ("turn/start",))

    async def test_private_resume_checks_the_same_version_before_grant(self):
        import screen
        worker = s.Bridge(self.root)
        self.addCleanup(worker.ledger.close)
        for agent, matches, accepted in ((None, False, False), ("cli/0.181.0", False, False),
                                         ("cli/0.181.1", True, True), ("cli/0.180.2", False, True)):
            op = screen.ScreenAction(worker, dict(type="launch", kind="codex", access="full", resume="old",
                                                  ref=None, nonce="nonce_1234"))
            op.cwd, op.pid, op.full_access, op.switches, op.start_choice = str(self.root), "pane", True, [], None
            op.resume, op.start_in_shell = SimpleNamespace(sid="old"), AsyncMock()
            ready = dict(cwd=op.cwd, approvalPolicy="never", sandbox=dict(type="dangerFullAccess"))
            hello = {"userAgent": agent} if agent else {}
            with (self.subTest(agent=agent), patch.object(herdr, "codex_flags", return_value={"--remote", "--no-daemon"}),
                  patch.object(codex_server.codex_host, "start", return_value="unix://private"),
                  patch.object(asyncio, "open_unix_connection", return_value=(Mock(), Mock())),
                  patch.object(codex_server, "_upgrade", AsyncMock()),
                  patch.object(codex_server._Connection, "listen", AsyncMock()),
                  patch.object(codex_server._Connection, "rpc", side_effect=[hello, ready]) as rpc,
                  patch.object(codex_server, "_compatible_version", return_value=matches) as match):
                await op.start_agent()
                self.assertEqual([c.args[0] for c in rpc.await_args_list],
                                 ["initialize", "thread/resume"] if accepted else ["initialize"])
                self.assertEqual(match.call_count, int(bool(agent and "0.181" in agent)))
                args = op.start_in_shell.await_args.args[0]
                self.assertEqual(args, ["resume", "old", "--remote", "unix://private", "--cd", op.cwd]
                                 if accepted else ["resume", "old", "--no-daemon", screen.FULL_ACCESS["codex"]])

    async def test_unknown_write_flags_leave_no_approval_and_report_ask(self):
        worker = s.Bridge(self.root)
        self.addCleanup(worker.ledger.close)
        p = s.pane("agy", "blocked", a.T.session_id)
        session = worker.inbox.sessions.for_pane(p)
        self.addCleanup(session.close)
        link = agy_link.AgyLink(Mock(), directory=self.root)
        backend = agy_link._Conversation(link, replace(a.T, health=session.health), "server", a.TRAJ)
        link._watchers[a.T.terminal_id] = backend, asyncio.current_task()

        def update(**options):
            step = dict(a.FILE, generic=dict(args=dict(a.FILE["generic"]["args"], **options)))
            delta = dict(steps=[step], indices=[0], totalLength=1)
            backend.apply(dict(conversationId=a.T.session_id, trajectoryId=a.TRAJ, status=a.RUN,
                               mainTrajectoryUpdate=dict(stepsUpdate=delta)))
            session.bind(backend)

        update(Overwrite=True)
        old = session.view.request.id
        for option in (dict(overwrite=True), dict(Mode="replace"), dict(Append=True, Truncate=True),
                       dict(Path=None, Target="fruit.txt")):
            with self.subTest(option=option):
                update(**option)
                self.assertEqual((backend.state, backend.requests, session.view), ("needs_you", {}, None))
                with self.assertRaisesRegex(s.Reject, "prompt_changed"):
                    await backend.answer(old, (a.Answer("1", ("once",)),))
                with patch.object(sessions.SCREEN, "present") as fallback:
                    session.present({}, "needs_you")
                    fallback.assert_not_called()
                self.now += 12
                self.assertEqual(session.health.card()["lost"], ["ask"])
                self.assertEqual(self.report.call_args.args[3:], ("requests", ("requestedInteraction",)))
        update(Append=True, toolSummary="Add fruit")
        self.assertEqual(session.view.prompt["preview"], "append")
        self.assertIsNone(session.health.card())

    async def test_missing_private_socket_and_recovery(self):
        for private in (False, True):
            path = str(self.root / ("0123456789ab.sock" if private else "shared.sock"))
            status = health.Status("codex")
            server = codex_server.CodexServer(Mock(), path)
            argv = ("codex", "--remote", "unix://" + path) if private else ("codex",)
            server.update({x.TARGET.terminal_id: replace(x.TARGET, argv=argv, health=status)})
            with patch.object(asyncio, "sleep", side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await server._run()
            self.assertIsNone(status.card())
            self.now += 12
            if not private:
                self.assertIsNone(status.card())
                continue
            self.assertEqual((status.card() or {}).get("lost"), ["send"])
            self.assertEqual(self.report.call_args.args[3], "socket")
            self.assertTrue(await server._compatible("client/0.180.0"))
            self.assertIsNone(status.card())

    async def test_herdr_saved_snapshot(self):
        worker = s.Bridge(self.root)
        self.addCleanup(worker.ledger.close)
        inbox = worker.inbox

        def apply(snapshot):
            local = runtime.resolve(json.loads(json.dumps(snapshot)))
            with patch.object(herdr, "api", return_value=dict(snapshot=json.loads(json.dumps(snapshot)))):
                panes = herdr.snapshot()
            for row in local["panes"]:
                p = panes[row["terminal_id"]]
                name = runtime.norm(row["agent"])
                self.assertEqual(p["kind"], name if name in runtime.NAMES else "shell")
                self.assertEqual(p["agent_status"], row["agent_status"])
                self.assertEqual(herdr.recipient(p), row["key"])
            inbox.apply(panes, set())
            self.now += 12
            return inbox.health.card()

        saved = json.loads((HERE / "herdr_update.json").read_text())
        for row in saved["agents"]:
            row["launch_pending"] = True
        self.assertIsNone(apply(saved))
        for row in saved["agents"]:
            row["launch_pending"] = False
        self.assertEqual(apply(saved), {"herdr": "sessions"})
        self.assertEqual({call.args[4] for call in self.report.call_args_list}, {("agent_status",), ("agent",)})
        saved["agents"][0]["agent_status"] = "idle"
        self.assertEqual(apply(saved), {"herdr": "sessions"})
        self.assertIn("agent", self.report.call_args.args[4])
        self.assertNotIn("changed-name", str(self.report.call_args_list))
        saved["version"] = "0.10.1"
        saved["agents"][1]["agent"] = "antigravity_cli"
        self.assertIsNone(apply(saved))
        self.assertIsNone(apply(dict(panes=[])))

    async def test_missing_assistant_status(self):
        worker = s.Bridge(self.root)
        self.addCleanup(worker.ledger.close)
        inbox = worker.inbox
        # Herdr says "unknown" itself while it looks at a new pane. That is no loss.
        inbox.apply(herdr._panes(dict(panes=[dict(terminal_id="term_first", pane_id="p1", agent="codex", agent_status="unknown")])), set())
        self.now += 12
        self.assertIsNone(inbox.health.card())
        for status in (dict(agent_status=None), dict(agent_status="")):
            with self.subTest(status=status):
                assistant = dict(terminal_id="term_first", pane_id="p1", agent="codex")
                shell = dict(terminal_id="term_second", pane_id="p2")
                inbox.apply(herdr._panes(dict(panes=[dict(assistant, **status), shell])), set())
                self.now += 12
                self.assertEqual(inbox.health.card(), {"herdr": "sessions"})
                self.assertEqual(self.report.call_args.args[4], ("agent_status",))
                inbox.apply(herdr._panes(dict(panes=[dict(assistant, agent_status="idle"), shell])), set())
                self.assertIsNone(inbox.health.card())

    def test_known_actions_and_original_words(self):
        (self.root / "note").write_text("old")
        url = "https://example.invalid/page"
        for tool, body, kind, subject in (
                ("Write", dict(file_path="note", content="new"), "overwrite", "note"),
                ("NotebookEdit", dict(notebook_path="seed.ipynb", edit_mode="insert", new_source="1"),
                 "notebook", "seed.ipynb"),
                ("Read", dict(file_path="folder/read", offset=8), "read", "folder/read"),
                ("WebFetch", dict(url=url, prompt="Find the date"), "fetch", url)):
            req = claude_link._request(dict(c.APPROVAL, tool=tool, input=body, suggestions=[],
                                            reason="Warning: check"), str(self.root))
            q, = req.questions
            for title in (q.title, "Another wording"):
                with self.subTest(tool=tool, title=title):
                    q = replace(q, title=title)
                    old = Question(**{k: getattr(q, k) for k in Question.__dataclass_fields__})
                    before = sessions.QuestionView("garden", replace(req, questions=(old,))).prompt
                    prompt = sessions.QuestionView("garden", replace(req, questions=(q,))).prompt
                    self.assertNotIn("action", before)
                    self.assertEqual(prompt.pop("action", None), dict(kind=kind, subject=subject))
                    self.assertEqual(prompt["warning"], "Warning: check")
                    self.assertEqual(dict(prompt, id=before["id"]), before)

    def test_no_action_for_unknown_tool_create_or_hidden_target(self):
        for tool, body in (("Other", dict(file_path="note")), ("Write", dict(file_path="new", content="a")),
                           ("Read", dict(file_path="in\u202evisible")), ("Read", dict(file_path="")),
                           ("WebFetch", dict(url="https://example.invalid/" + "w"*4100))):
            req = claude_link._request(dict(c.APPROVAL, tool=tool, input=body), str(self.root))
            prompt = sessions.QuestionView("garden", req).prompt
            self.assertNotIn("action", prompt)
            self.assertEqual(prompt.get("detail", ""), req.questions[0].detail)

    def test_unknown_steps_mixed_then_late_records(self):
        for agent in ("claude", "codex", "agy"):
            with self.subTest(agent=agent):
                if agent == "agy":
                    case = f.AntigravityTests()
                    self.addCleanup(case.doCleanups)
                    with patch.object(f, "scratch", return_value=self.root / agent):
                        case.setUp()
                    case.step(0, 15, f.pb((1, "before")))
                    case.step(1, 900, f.pb((1, "ignored")))
                    handle = case.reader()
                    def metadata():
                        case.step(2, 101, f.pb((1, "meta")))
                    def reply():
                        case.step(3, 15, f.pb((1, "after")))
                else:
                    case = f.FeedTests()
                    self.addCleanup(case.doCleanups)
                    with patch.object(f, "scratch", return_value=self.root / agent):
                        case.setUp()
                    path = case.paths[agent]
                    if agent == "codex":
                        f.append(path, f.meta(), f.msg(0, "before"), f.item("NextStep", "b", content="ignored"))
                        def metadata():
                            f.append(path, f.event("token_count"), dict(type="turn_context", payload={}))
                        def reply():
                            f.append(path, f.msg(1, "after"))
                    else:
                        f.append(path, dict(type="assistant", uuid="a", sessionId="garden", message=dict(content="before")),
                                 dict(type="next-step", uuid="b", message=dict(content="ignored")))
                        def metadata():
                            f.append(path, dict(type="progress"), dict(type="summary", isMeta=True))
                        def reply():
                            f.append(path, dict(type="assistant", uuid="c", message=dict(content="after")))
                    handle = case.reader(agent)
                status = health.Status(agent)
                history = health.History(status)
                batch = handle.snapshot(20)
                self.assertEqual(f.texts(batch), ["before"])
                self.assertEqual(getattr(handle, "unknown_steps", 0), 1)
                handle.snapshot(20)
                metadata()
                self.assertFalse(handle.poll().items)
                self.assertEqual(handle.unknown_steps, 1)
                history.read({"_record": ("a", "1", "assistant", True)}, handle.unknown_steps)
                self.now += 20
                self.assertIsNone(status.card())
                for turn in ("b", "c"):
                    history.begin()
                    history.end(turn, None)
                    history.read({}, handle.unknown_steps)
                self.now += 5
                self.assertIsNone(status.card())
                reply()
                self.assertEqual(f.texts(handle.poll()), ["after"])
                history.read({"_record": ("c", "2", "assistant", True)}, handle.unknown_steps)
                self.now += 20
                self.assertIsNone(status.card())

    def test_only_new_unknown_steps_explain_gaps(self):
        for agent in ("claude", "codex", "agy"):
            with self.subTest(agent=agent):
                status = health.Status(agent)
                history = health.History(status)
                history.read({"_record": ("old", "a", "assistant", True)}, 1)
                for n, count in enumerate((1, 2)):
                    for i in (1, 2):
                        turn = f"{n}-{i}"
                        history.begin()
                        history.end(turn, None)
                        history.read({}, count)
                    self.now += 12
                    self.assertEqual(status.card()["lost"], ["history"])
                    field = "step_type" if agent == "agy" else "type"
                    self.assertEqual(self.report.call_args.args[4], (field,) if count == 2 else ())
                    history.read({"_record": (turn, "late", "assistant", True)}, count)
                    self.assertIsNone(status.card())

    def test_codex_lost_answer_phases_despite_progress_and_completion(self):
        case = f.FeedTests()
        self.addCleanup(case.doCleanups)
        with patch.object(f, "scratch", return_value=self.root):
            case.setUp()
        path = case.paths["codex"]
        f.append(path, f.meta(), f.msg(0, "before"))
        handle = case.reader("codex")
        handle.snapshot(20)
        for form in ("item", "response", "both"):
            with self.subTest(form=form):
                status = health.Status("codex")
                history = health.History(status)
                history.read({})
                for number in (1, 2):
                    turn = form + str(number)
                    history.begin()
                    history.end(turn, None)
                    response = f.response("assistant", "hidden")
                    response["payload"]["phase"] = "final"
                    item = f.item("AgentMessage", turn, phase="final", content="hidden")
                    item["payload"]["turn_id"] = turn
                    f.append(path, f.event("task_started", turn_id=turn),
                             *([response] if form != "item" else []), *([item] if form != "response" else []),
                             f.event("task_complete", turn_id=turn))
                    self.assertFalse(handle.poll().items)
                    row = dict(_record=(turn, None, "complete", True), _progress=(turn, "cmd", "tool"))
                    for _ in range(2):
                        self.assertEqual(handle.skipped_phases, number)
                        history.read(row, phases=handle.skipped_phases)
                        self.now += 12
                        self.assertEqual(status.card(), dict(version="unknown", lost=["history"]) if number == 2 else None)
                        handle.snapshot(20)
                f.append(path, f.item("AgentMessage", "ok", phase="final_answer" if form != "response" else None,
                                      content="visible"))
                self.assertEqual(f.texts(handle.poll()), ["visible"])
                history.read(dict(_record=("next", "ok", "assistant", True)), phases=handle.skipped_phases)
                self.assertIsNone(status.card())

    def test_new_message_envelopes_and_metadata(self):
        case = f.FeedTests()
        self.addCleanup(case.doCleanups)
        with patch.object(f, "scratch", return_value=self.root):
            case.setUp()
        for agent in ("claude", "codex"):
            with self.subTest(agent=agent):
                path = case.paths[agent]
                if agent == "claude":
                    f.append(path, f.human(0))
                    metadata = dict(type="timing", turnId="x", metrics={})
                    message = dict(type="new-message", text="new")
                else:
                    f.append(path, f.meta(), f.msg(0))
                    metadata = dict(type="response_item", payload=dict(type="reasoning", content=[]))
                    message = dict(type="response_item", payload=dict(type="new-message", role="assistant", content="new"))
                handle = case.reader(agent)
                handle.snapshot(1)
                f.append(path, metadata)
                self.assertFalse(handle.poll().items)
                self.assertEqual(handle.unknown_steps, 0)
                f.append(path, message)
                self.assertFalse(handle.poll().items)
                self.assertEqual(handle.unknown_steps, 1)


if __name__ == "__main__":
    unittest.main()
