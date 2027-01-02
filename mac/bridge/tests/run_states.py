"""Cards from invented records and backend events. No live assistants or sockets."""
import asyncio
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import agy_link
from backend import Option, Question, Request
import claude_link
import codex_server
import crews
import feed
from feeds import Feeds
from inbox import Inbox
from readers import Reader
import run_feed as records
from run_sessions import ASK, FakeBackend, TID, pane, scrolled
from sessions import target


class Cards(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("arbiter.claimed", return_value=False))
        self.enterContext(patch("sessions.Session.claim"))
        self.enterContext(patch("trouble.note"))
        self.sent = []
        self.window()

    def window(self, kind="codex", status="done", seq=1):
        w = self.w = SimpleNamespace(serial=1, phone=True, conn=1, route={}, acting=set(), stop=asyncio.Event(),
                                   engines=SimpleNamespace(waiting={}, wake=Mock()),
                                   send=lambda m, **kw: self.sent.append(m) or True)
        self.b = w.inbox = Inbox(w)
        w.feeds, w.crews = Feeds(w), crews.Crews(w)
        self.addCleanup(w.crews.pool.shutdown)
        self.b.live.set()
        self.p = dict(pane(kind, status), completion_seq=seq)
        self.b.apply({TID: self.p}, set())
        self.s = self.b.sessions.panes[TID]
        self.r = w.feeds.cache[TID] = Reader(self.p, None)
        self.addCleanup(self.r.close)

    def card(self):
        card = self.b.card(TID, self.p)
        self.assertFalse(any(k.startswith("_") for k in card))
        return card

    def sample(self, items, turn="idle", *, gen="one", snapshot=False):
        batch = feed.Batch(gen, "cursor", items, False, turn)
        summary = self.r.summary(batch, snapshot)
        self.w.feeds.project(TID, self.r, batch, snapshot, None, summary, {i["id"]: 1 for i in items})
        return self.card()

    def read(self, handle=None):
        if handle:
            self.r.handle = handle
        data = self.r.read(self.p, dict(limit=40) if handle else None)
        self.w.feeds.project(TID, self.r, *data)
        return self.card()

    def log(self, kind, *rows):
        path = self.home / ("projects/demo/garden.jsonl" if kind == "claude" else
                            "sessions/2026/01/01/rollout-1-garden.jsonl")
        path.parent.mkdir(parents=True)
        records.append(path, *rows)
        roots = feed.Roots([self.home], [self.home], [], self.home)
        return path, feed.open_feed(kind, records.ref(kind), "/garden", roots)

    def test_ends_survive_restart_and_two_fast_completions(self):
        panes = [dict(self.p, terminal_id=f"term_t{i}", pane_id=f"p{i}", completion_seq=i+1) for i in range(12)]
        def ends():
            return [self.b.card(p["terminal_id"], p).get("end") for p in panes]
        with patch("inbox.now", return_value=1000):
            before = ends()
        self.assertTrue(all(isinstance(e, str) and 0 < len(e) <= 64 for e in before))
        with patch("inbox.now", return_value=180000):
            self.window()
            self.assertEqual(ends(), before)
            panes[0]["completion_seq"] += 2
            after = ends()
            self.assertNotEqual(after[0], before[0])
            self.assertEqual(after[1:], before[1:])
        self.window(status="idle", seq=None)
        self.assertNotIn("end", self.card())

    def test_one_end_has_one_name(self):
        # The backend and the record see it before Herdr does, and only then it has a number.
        self.window("claude", "working", seq=None)
        backend = FakeBackend(target(self.p))
        backend.turn, backend.state = "t1", "working"
        self.s.bind(backend)
        self.sample([dict(kind="assistant", text="ok", id="a", turn="t1")], "working", snapshot=True)
        backend.turn, backend.state, backend.finished = None, "idle", ("t1", None)
        self.s.bind(backend)
        self.assertEqual(self.card()["state"], "done")
        self.assertNotIn("end", self.card())
        self.p.update(agent_status="done", completion_seq=7)
        named = self.card()["end"]
        self.p["agent_status"] = "idle"
        self.assertEqual(self.card()["end"], named)

    def test_end_does_not_depend_on_a_random_provisional_key(self):
        self.p = dict(self.p, agent_session=None, provisional="first-bridge")
        first = self.card()["end"]
        self.window()
        self.p = dict(self.p, agent_session=None, provisional="second-bridge")
        self.assertEqual(self.card()["end"], first)

    def test_turns_on_screen_and_with_a_backend(self):
        for kind in ("codex", "claude", "agy"):
            for backend in (False, True):
                with self.subTest(kind=kind, backend=backend):
                    self.window(kind)
                    if backend:
                        self.s.bind(FakeBackend(target(self.p)))
                    self.sample([dict(kind="assistant", text="old", id="a", turn="first")], snapshot=True)
                    for n, (notice, outcome) in enumerate((("error", "failed"), ("interrupted", "stopped")), 2):
                        self.p["completion_seq"] = n
                        card = self.sample([dict(kind="user", text="test", id=f"u{n}", turn=str(n)),
                                            dict(kind="notice", notice=notice, id=f"n{n}", turn=str(n))])
                        self.assertEqual((card["state"], card["turn"], card.get("outcome")), ("done", "idle", outcome))
                        self.assertNotIn("preview", card)
                    card = self.sample([dict(kind="user", text="ok", id="u4", turn="4")], "working")
                    self.assertNotIn("outcome", card)
                    card = self.sample([dict(kind="assistant", text="new", id="a4", turn="4")])
                    self.assertNotIn("outcome", card)
                    self.assertEqual(card["preview"], "new")

    def test_terminal_record_limit_and_cleanup(self):
        self.window("claude", seq=None)
        path, handle = self.log("claude", records.human(1),
                                dict(type="assistant", uuid="a", message=dict(content="old", stop_reason="end_turn")),
                                records.human(2), dict(type="assistant", uuid="e", isApiErrorMessage=True,
                                                       error="rate_limit", message=dict(content="private")),
                                dict(type="system", subtype="turn_duration"))
        card = self.read(handle)
        self.assertEqual(card.get("outcome"), "limit")
        self.assertNotIn("preview", card)
        self.assertNotIn("private", repr(card))
        records.append(path, records.human(3), dict(type="assistant", uuid="b",
                                                     message=dict(content="new", stop_reason="end_turn")))
        after = self.read()
        self.assertNotIn("outcome", after)
        self.assertNotEqual(after["end"], card["end"])
        self.window("codex", seq=None)
        path, handle = self.log("codex", records.meta(), records.msg(1), records.event("task_complete"),
                                records.event("task_started", turn_id="next"),
                                records.event("error", turn_id="next", codex_error_info="usage_limit_exceeded"))
        card = self.read(handle)
        self.assertEqual(card.get("outcome"), "limit")
        self.assertNotIn("preview", card)
        records.append(path, records.event("task_started", turn_id="last"),
                       records.event("turn_aborted", turn_id="last"))
        stopped = self.read()
        self.assertEqual(stopped.get("outcome"), "stopped")
        self.assertNotEqual(stopped["end"], card["end"])

    def test_record_details_a_generic_provider_failure(self):
        backend = FakeBackend(target(self.p))
        backend.finished = "spring", "failed"
        self.s.bind(backend)
        _, handle = self.log("codex", records.meta(), records.event("error", codex_error_info="usage_limit_exceeded"))
        self.assertEqual(self.read(handle).get("outcome"), "limit")

    def test_agy_record_limit_and_reused_step(self):
        fixture = records.AntigravityTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.window("agy", seq=None)
        fixture.step(0, 15, records.pb((1, "old")), turn="old")
        fixture.step(1, 17, records.pb((1, "RESOURCE_EXHAUSTED: quota exceeded")))
        card = self.read(fixture.reader())
        self.assertEqual(card.get("outcome"), "limit")
        self.assertNotIn("preview", card)
        fixture.step(1, 17, records.pb((1, "failed")), turn="other")
        other = self.read()
        self.assertEqual(other.get("outcome"), "failed")
        self.assertNotEqual(other["end"], card["end"])
        fixture.step(2, 17, records.pb((3, records.pb((3, "RESOURCE_EXHAUSTED")))), turn="third")
        self.assertEqual(self.read().get("outcome"), "limit")

    def test_limit_in_service_message_only(self):
        self.window("claude", seq=None)
        content = [dict(type="text", text="You've hit your limit")]
        path, handle = self.log("claude", records.human(1), dict(type="assistant", uuid="e",
                                isApiErrorMessage=True, message=dict(content=content)))
        self.assertEqual(self.read(handle).get("outcome"), "limit")
        records.append(path, records.human(2), dict(type="assistant", uuid="a",
                       message=dict(content=content, stop_reason="end_turn")))
        self.assertNotIn("outcome", self.read())

    def test_unfinished_record_is_not_an_end(self):
        self.window(status="idle", seq=None)
        card = self.sample([dict(kind="user", turn="next", id="u", text="hi")], "working")
        self.assertNotIn("end", card)
        card = self.sample([dict(kind="assistant", turn="next", id="a", text="working")], "working")
        self.assertNotIn("end", card)
        self.assertIn("end", self.sample([], "idle"))

    def test_recorded_end_without_any_message(self):
        self.window("codex", seq=None)
        path, handle = self.log("codex", records.meta(), records.event("task_started"),
                                records.event("task_complete"))
        first = self.read(handle)
        self.assertIn("end", first)
        records.append(path, records.event("task_started", turn_id="next"),
                       records.event("task_complete", turn_id="next"))
        self.assertNotEqual(first["end"], self.read()["end"])

    def test_record_can_beat_the_screen_completion(self):
        self.sample([dict(id="a", kind="assistant", text="old", turn="old")], snapshot=True)
        self.sample([dict(id="b", kind="notice", notice="error", turn="new")])
        self.p = dict(self.p, completion_seq=2)
        self.b.apply({TID: self.p}, set())
        self.assertEqual(self.card().get("outcome"), "failed")
        self.assertNotIn("preview", self.card())

    def test_overlapping_tools_retire_by_id(self):
        self.window("claude", "working")
        a, b = [dict(id=key, label=key, kind="tool", tool="run", state="running") for key in ("first", "second")]
        self.assertEqual(self.sample([a, b], "working", snapshot=True)["activity"], "second")
        card = self.sample([dict(b, state="ok")], "working")
        self.assertEqual(card.get("activity"), "first")
        self.assertEqual(card["lastItem"], "second")
        self.assertNotIn("activity", self.sample([dict(a, state="failed")], "working"))
        self.sample([a], "working")
        self.assertNotIn("activity", self.sample([], "working", gen="new", snapshot=True))
        self.sample([dict(a, turn="a")], "working")
        user = dict(id="u", kind="user", turn="b", text="next")
        self.assertNotIn("activity", self.sample([user], "working"))

    def test_codex_only_counts_acknowledged_running_commands(self):
        self.window("codex")
        def shell(key, status, started=False):
            return records.item("CommandExecution", key, started, command="date", status=status)
        path, handle = self.log("codex", records.meta(), shell("lost", "in_progress", True),
                                shell("pending", "pending"),
                                shell("job", "in_progress", True), shell("job", "in_progress"),
                                records.msg(1), records.event("task_complete"))
        card = self.read(handle)
        self.assertEqual(card.get("background"), 1)
        records.append(path, shell("job", "failed"))
        after = self.read()
        self.assertNotIn("background", after)
        self.assertNotIn("outcome", after)

    def test_agy_only_counts_executing_commands_after_a_reply(self):
        fixture = records.AntigravityTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.window("agy")
        run = records.agy_call("r", "run_command", CommandLine="date")
        planned = records.agy_call("p", "run_command", CommandLine="date")
        fixture.step(0, 15, records.pb((7, run), (7, planned)))
        fixture.step(1, 132, b"", status=2, call=run)
        fixture.step(2, 15, records.pb((1, "ok")))
        self.assertEqual(self.read(fixture.reader()).get("background"), 1)
        fixture.step(1, 132, b"", status=4, call=run)
        after = self.read()
        self.assertNotIn("background", after)
        self.assertNotIn("outcome", after)

    def test_locked_background_check_keeps_the_feed(self):
        self.window("agy")
        step = SimpleNamespace(active=True, calls={"run": "run_command"})
        database = Mock()
        database.execute.side_effect = sqlite3.OperationalError("busy")
        self.r.handle = SimpleNamespace(_db=database, _indices=[1], _steps={1: step},
                                        _items={"run": {"state": "running"}}, close=Mock())
        card = self.sample([dict(id="2:assistant", kind="assistant", text="ok")])
        self.assertEqual(card["preview"], "ok")
        self.assertNotIn("background", card)

    def test_only_background_receipts_survive_the_turn(self):
        self.window("claude")
        calls = [dict(type="tool_use", id=k, name=name, input=dict(command="date")) for k, name in
                 (("one", "Bash"), ("two", "Bash"), ("three", "Agent"))]
        def receipt(key):
            return records.human(key, [dict(type="tool_result", tool_use_id=key)],
                                 toolUseResult=dict(backgroundTaskId="job-"+key))
        path, handle = self.log("claude", records.human(1), dict(type="assistant", uuid="a", message=dict(content=calls)),
                                receipt("one"), receipt("three"),
                                dict(type="assistant", uuid="b", message=dict(content="ok", stop_reason="end_turn")))
        card = self.read(handle)
        self.assertEqual((card.get("background"), card["state"], card["turn"]), (1, "done", "idle"))
        self.assertNotIn("activity", card)
        text = ("<task-notification><task-id>job-one</task-id><tool-use-id>one</tool-use-id>"
                "<status>failed</status><summary>Background command ended</summary></task-notification>")
        records.append(path, dict(type="attachment", uuid="c", attachment=dict(
            type="queued_command", commandMode="task-notification", prompt=text)))
        after = self.read()
        self.assertNotIn("background", after)
        self.assertNotIn("outcome", after)
        self.assertEqual((after["end"], after["lastItem"]), (card["end"], card["lastItem"]))

    async def test_crew_follows_the_generation_without_a_change(self):
        for state in ("running", "done"):
            self.window("claude")
            feeds, crews_ = self.w.feeds, self.w.crews
            owner = feeds.active = dict(id=TID, limit=40)
            reader = crews_.cache[TID] = crews.Reader(crews.session_id(self.p))
            roster = dict(run=None, workers=[dict(id="leaf", state=state)])
            reader.read = Mock(side_effect=[(roster, None), (None, None), (None, None)])
            self.sent.clear()
            for gen in ("old", "new"):
                self.r.card, self.r.gen = dict(feed="ready"), gen
                crews_.refresh.clear()
                feeds.send_batch(owner, feed.Batch(gen, "c", [], False, "idle"), [], True)
                await crews_.poll(TID, reader, owner)
            await crews_.poll(TID, reader, owner)
            self.assertEqual([m["type"] for m in self.sent], ["feed.snapshot", "crew"]*2)
            self.assertTrue(crews_.refresh.is_set())

    async def test_home_can_open_a_roster_of_only_stopped_workers(self):
        self.w.phone = False
        reader = self.w.crews.cache[TID] = crews.Reader(crews.session_id(self.p))
        roster = dict(run=None, workers=[dict(id="one", state="stopped")])
        reader.read = Mock(side_effect=[(roster, None), (None, None), (dict(run=None, workers=[]), None)])
        for _ in range(2):
            await self.w.crews.poll(TID, reader, None)
            self.assertEqual(self.card().get("crew"), dict(running=0, waiting=0, done=0, failed=0))
        await self.w.crews.poll(TID, reader, None)
        self.assertNotIn("crew", self.card())

    def test_quota_cache_is_filtered_at_publish(self):
        self.b.usage = [dict(active=True, label="A", stale=False, week=0, weekAt=9000,
                             fiveHour=40, fiveHourAt=12000)]
        with patch("inbox.now", return_value=9000):
            self.b.publish()
        row, = self.sent[-1]["usage"]
        self.assertNotIn("week", row)
        self.assertNotIn("weekAt", row)
        self.assertEqual(row["fiveHour"], 40)
        with patch("inbox.now", return_value=12001):
            self.b.publish()
        self.assertNotIn("fiveHour", self.sent[-1]["usage"][0])

    def test_backend_request_time_survives_replay_and_checkbox(self):
        ask = Request("one", "choice", (Question("q", "Pick?", (Option("a", "A"),), multi=True),), at=3)
        for _ in range(2):
            self.window("claude")
            backend = FakeBackend(target(self.p))
            backend.requests = {ask.id: ask}
            with patch("inbox.now", return_value=12000):
                self.s.bind(backend)
                self.assertEqual(self.card()["stateAt"], 3000)
                self.s.view.accept(dict(option="1"))
                self.assertEqual(self.card()["stateAt"], 3000)
                backend.requests = {ASK.id: ASK}
                self.s.bind(backend)
                self.assertEqual(self.card()["stateAt"], 12000)

    def test_replaced_screen_request_and_checkbox(self):
        self.window("claude", "blocked")
        p = dict(id="one", fp="a", title="Pick?", kind="choice",
                 options=[dict(id="a", label="[ ] A", checked=False)], multi=True)
        def show(prompt, appearance, changes):
            parsed = SimpleNamespace(prompt=prompt, base=appearance)
            self.b.observe(self.p, parsed, True, (appearance, changes, False))
        with patch("inbox.now", side_effect=[1000, 2000, 3000]):
            show(p, "first", 0)
            self.assertEqual(self.card()["stateAt"], 1000)
            show(dict(p, fp="b", options=[dict(id="a", label="[x] A", checked=True)]), "first", 1)
            self.assertEqual(self.card()["stateAt"], 1000)
            show(dict(p, fp="c", title="Next?"), "second", 2)
            self.assertEqual(self.card()["stateAt"], 2000)

    def test_recipient_and_cutoff_on_delayed_tail(self):
        self.window("agy")
        self.assertEqual(self.card()["feed"], "none")
        empty = self.sample([], snapshot=True)
        self.assertEqual(empty["feed"], "ready")
        self.assertNotIn("lastItem", empty)
        old = self.sample([dict(id="3:assistant", kind="assistant", text="one", at=100)])
        self.p = pane("agy", "done", "other")
        self.b.apply({TID: self.p}, set())
        self.assertNotIn("lastItem", self.card())
        self.r = self.w.feeds.cache[TID] = Reader(self.p, None)
        new = self.sample([dict(id="3:assistant", kind="assistant", text="two", at=200)], snapshot=True)
        self.assertNotEqual((old["key"], old["lastItem"]), (new["key"], new["lastItem"]))
        untimed = self.sample([dict(id="4:assistant", kind="assistant", text="three")])
        self.assertNotIn("lastAt", untimed)

    def test_provider_failure_does_not_follow_the_window(self):
        self.window("agy")
        backend = FakeBackend(target(self.p))
        backend.finished = "old", "failed"
        self.s.bind(backend)
        self.assertEqual(self.card().get("outcome"), "failed")
        self.s.bind(None)
        self.p = dict(pane("agy", "done", "other"), shown=True)
        self.b.apply({TID: self.p}, set())
        self.assertNotIn("outcome", self.card())

    def test_reused_step_after_a_screen_switch_is_fresh(self):
        self.window("agy")
        item = dict(id="3:assistant", kind="assistant", text="old")
        old = self.sample([item], snapshot=True)
        self.p = dict(self.p, agent_status="working")
        self.b.apply({TID: self.p}, set())
        self.assertNotIn("preview", self.card())
        self.p = dict(pane("agy", "done", "other"), shown=True)
        self.b.apply({TID: self.p}, set())
        self.r = self.w.feeds.cache[TID] = Reader(self.p, None)
        new = self.sample([dict(item, text="new")], snapshot=True)
        self.assertNotEqual(new["key"], old["key"])
        self.assertEqual(new.get("preview"), "new")

    def test_refreshing_completion_cannot_reuse_old_preview(self):
        self.sample([dict(id="past", kind="assistant", turn="old", text="old")], snapshot=True)
        self.p = dict(self.p, completion_seq=2)
        self.b.apply({TID: self.p}, set())
        self.assertNotIn("preview", self.card())
        self.assertNotIn("preview", self.sample([], "working"))
        self.assertNotIn("preview", self.sample([dict(id="past", kind="assistant", turn="old", text="old")],
                                               snapshot=True))
        self.assertEqual(self.sample([dict(id="new", kind="assistant", text="fresh")])["preview"], "fresh")

    async def test_codex_completions_and_history(self):
        self.window("codex", seq=None)
        self.sample([dict(id="prev", kind="assistant", turn="past", text="old")], snapshot=True)
        server = SimpleNamespace(backends={}, changed=lambda tid: self.s.bind(server.backends.get(tid)),
                                 wake=asyncio.Event())
        conn = SimpleNamespace(unsupported=set(), rpc=AsyncMock())
        driver = codex_server.CodexBackend(server, conn, target(self.p), "garden")
        driver._events, driver._ready = None, True
        def event(method, **kwargs):
            driver.event(method, dict(params=kwargs))
        ends = []
        for i, (status, info, expected) in enumerate((("failed", "other", "failed"),
                                                       ("failed", "usageLimitExceeded", "limit"),
                                                       ("interrupted", None, "stopped"),
                                                       ("completed", None, None))):
            turn = dict(id="turn-"+str(i), status=status, items=[], error=dict(codexErrorInfo=info))
            event("turn/started", turn=dict(turn, status="inProgress"))
            self.assertNotIn("outcome", self.card())
            self.assertNotIn("preview", self.card())
            event("turn/completed", turn=turn)
            card = self.card()
            self.assertEqual((card["state"], card["turn"], card.get("outcome")), ("done", "idle", expected))
            self.assertNotIn("preview", card)
            self.assertNotIn(turn["id"], card["end"])
            ends.append(card["end"])
        self.assertEqual(len(set(ends)), 4)
        conn.rpc.return_value = dict(data=[dict(turn, status="failed", id="another")])
        await driver._read_turn()
        self.assertEqual(self.card().get("outcome"), "failed")
        driver.detach()
        self.assertEqual(self.card().get("outcome"), "failed")

    def test_claude_mac_interruption_and_new_turn(self):
        self.window("claude", seq=None)
        view = dict(cwd="/garden", turn="first", status="busy", engine=False)
        peer = SimpleNamespace(session="garden", view=view, requests={}, queued=(), echoes={}, dropped=())
        driver = claude_link.ClaudeBackend(target(self.p), peer)
        self.s.bind(driver)
        view.update(status="idle", turn=None, held=True)
        driver.refresh()
        self.s.bind(driver)
        self.assertEqual(self.card().get("outcome"), "stopped")
        view.update(status="busy", turn="next", held=False)
        driver.refresh()
        self.s.bind(driver)
        self.assertNotIn("outcome", self.card())

    async def test_claude_acknowledged_phone_stop(self):
        self.window("claude")
        view = dict(cwd="/garden", turn="first", status="busy", engine=False)
        peer = SimpleNamespace(session="garden", view=view, requests={}, queued=(), echoes={}, dropped=(),
                               call=AsyncMock())
        driver = claude_link.ClaudeBackend(target(self.p), peer, lambda tid: self.s.bind(driver))
        self.s.bind(driver)
        await driver.stop("first")
        self.assertNotIn("outcome", self.card())
        view.update(status="idle", turn=None)
        driver.refresh()
        self.s.bind(driver)
        self.assertEqual(self.card().get("outcome"), "stopped")
        peer.call.assert_awaited_once_with("stop", turn="first")
        view.update(status="busy", turn="second")
        driver.refresh()
        self.s.bind(driver)
        def finish(*args, **kwargs):
            view.update(status="idle", turn=None)
            driver.refresh()
            self.s.bind(driver)
        peer.call.side_effect = finish
        await driver.stop("second")
        self.assertEqual(self.card().get("outcome"), "stopped")

    async def test_agy_acknowledged_stop_without_cancelling_frame(self):
        self.window("agy")
        link = SimpleNamespace(_receipts={}, _attach=Mock(), changed=lambda tid: self.s.bind(driver))
        driver = agy_link._Conversation(link, target(self.p), "server", "trajectory")
        update = dict(conversationId="garden", trajectoryId="trajectory")
        running = dict(status="CASCADE_RUN_STATUS_RUNNING", executionId="a")
        driver.apply(dict(update, status=running["status"], executorMetadata=dict(executionId="a"),
                          mainTrajectoryUpdate=dict(stepsUpdate=dict(totalLength=0, steps=[], indices=[]))))
        driver._fresh = AsyncMock(return_value=running)
        async def response(method, params, key, check, confirm):
            check()
            driver.apply(dict(update, status="CASCADE_RUN_STATUS_IDLE"))
            await confirm()
        driver._write = response
        await driver.stop("a")
        self.assertEqual(self.card().get("outcome"), "stopped")

    def test_agy_cancellation_survives_idle_updates(self):
        self.window("agy")
        link = SimpleNamespace(_receipts={}, _attach=Mock(), changed=lambda tid: self.s.bind(driver))
        driver = agy_link._Conversation(link, target(self.p), "server", "trajectory")
        update = dict(conversationId="garden", trajectoryId="trajectory")
        planner = dict(type="CORTEX_STEP_TYPE_PLANNER_RESPONSE", status="CORTEX_STEP_STATUS_DONE",
                       metadata=dict(executionId="a"))
        driver.apply(dict(update, status="CASCADE_RUN_STATUS_RUNNING",
                          mainTrajectoryUpdate=dict(stepsUpdate=dict(totalLength=1, indices=[0], steps=[planner]))))
        driver.apply(dict(update, status="CASCADE_RUN_STATUS_CANCELING"))
        for _ in range(2):
            driver.apply(dict(update, status="CASCADE_RUN_STATUS_IDLE"))
            self.assertEqual(self.card().get("outcome"), "stopped")

    def test_agy_backend_error_interrupt_and_success(self):
        self.window("agy", seq=None)
        link = SimpleNamespace(_receipts={}, _attach=Mock(), changed=lambda tid: self.s.bind(driver))
        driver = agy_link._Conversation(link, target(self.p), "server", "trajectory")
        steps = []
        ends = set()
        for i, (kind, status, error, expected) in enumerate((
                ("ERROR", "ERROR", "service offline", "failed"),
                ("ERROR", "ERROR", "RESOURCE_EXHAUSTED", "limit"),
                ("PLANNER_RESPONSE", "CANCELLED", "", "stopped"),
                ("PLANNER_RESPONSE", "DONE", "", None))):
            steps.append(dict(type="CORTEX_STEP_TYPE_"+kind, status="CORTEX_STEP_STATUS_"+status,
                              metadata=dict(executionId=f"turn{i}"), error=dict(message=error)))
            delta = dict(steps=steps, totalLength=len(steps), indices=list(range(len(steps))))
            driver.apply(dict(status="CASCADE_RUN_STATUS_IDLE", conversationId="garden", trajectoryId="trajectory",
                              mainTrajectoryUpdate=dict(stepsUpdate=delta)))
            card = self.card()
            self.assertEqual(card.get("outcome"), expected)
            ends.add(card["end"])
        self.assertEqual(len(ends), 4)

    def agy(self):
        """A live Antigravity connection whose updates have the form of 1.6.7."""
        self.window("agy", seq=None)
        link = SimpleNamespace(_receipts={}, _attach=Mock(), changed=lambda tid: self.s.bind(driver))
        driver = agy_link._Conversation(link, target(self.p), "server", "trajectory")
        rows = []

        def update(status, *steps, **kw):
            first = len(rows)
            for step in steps:
                at = step.pop("at", len(rows))
                rows[at:at+1] = [step]
                first = min(first, at)
            delta = dict(totalLength=len(rows), indices=list(range(first, len(rows))), steps=rows[first:])
            driver.apply(dict(status="CASCADE_RUN_STATUS_"+status, conversationId="garden", trajectoryId="trajectory",
                              mainTrajectoryUpdate=dict(stepsUpdate=delta), **kw))
            card = self.card()
            return card["state"], card["turn"], card.get("activity"), card.get("background"), card.get("end") is not None

        def step(kind, status="DONE", turn="a", said=None, call=None, args=None, **kw):
            meta = dict(executionId=turn)
            if call:
                meta["toolCall"] = dict(id="1", name=call, argumentsJson=json.dumps(args))
            return dict(type="CORTEX_STEP_TYPE_"+kind, status="CORTEX_STEP_STATUS_"+status, metadata=meta,
                        **(dict(plannerResponse=dict(response=said)) if said else {}), **kw)
        return update, step

    @staticmethod
    def tasks(*rows):
        return dict(totalLength=len(rows), indices=list(range(len(rows))), backgroundTasks=[
            dict(taskSnapshot=dict(taskId=f"garden/task-{i}", toolName=name, toolSummary=words, stepIndex=i))
            for i, name, words in rows])

    NEWS = dict(totalLength=1, indices=[0], pendingAgentMessages=[
        dict(id="news", recipient="garden", sender="garden/task-1", content="Task finished with result: …")])

    def test_agy_waits_for_a_command_and_goes_on(self):
        update, step = self.agy()
        water = dict(CommandLine="water", WaitMsBeforeAsync=5000)
        self.assertEqual(update("RUNNING", step("PLANNER_RESPONSE", said="I water."),
                                step("GENERIC", "RUNNING", call="run_command", args=water))[:2], ("working", "working"))
        update("RUNNING", backgroundTasksUpdate=self.tasks((1, "run_command", "Water the beds")))
        since = self.b.states[TID] = ("working", self.card()["stateAt"] - 60_000, None)
        # It has ended its run. That is not the end of what it was asked for.
        waiting = ("working", "idle", "在等：Water the beds", 1, False)
        self.p["agent_status"] = "done"
        self.assertEqual(update("IDLE", step("PLANNER_RESPONSE", said="Waiting for the water.")), waiting)
        # The end of the command, its message and the next run come one after the other.
        self.assertEqual(update("IDLE", dict(step("RUN_COMMAND"), at=1)), waiting)
        self.assertEqual(update("IDLE", pendingAgentMessagesUpdate=self.NEWS), waiting)
        self.assertEqual(update("IDLE", backgroundTasksUpdate={}, pendingAgentMessagesUpdate=self.NEWS), waiting)
        self.assertEqual(self.s.queued, ())  # nobody has written that message
        self.assertEqual(update("RUNNING", pendingAgentMessagesUpdate=self.NEWS)[:2], ("working", "working"))
        self.assertEqual(update("RUNNING", step("PLANNER_RESPONSE", "GENERATING", turn="b"), pendingAgentMessagesUpdate={})[:2],
                         ("working", "working"))
        self.assertEqual(self.card()["stateAt"], since[1], "All of it is one piece of work")
        self.assertEqual(update("IDLE", step("PLANNER_RESPONSE", turn="b", said="Done."))[:4], ("done", "idle", None, None))

    def test_agy_counts_as_done_beside_a_server(self):
        serve = dict(CommandLine="serve", WaitMsBeforeAsync=500)
        for plan, said, expected in ((None, "It runs.", "done"), (["done", "done"], "It runs.", "done"),
                                     (["done", "in_progress"], "I look at it.", "working"),
                                     (["done", "pending"], "Shall I go on?", "done"), (["pending"], "**继续吗？**", "done")):
            with self.subTest(plan=plan, said=said):
                update, step = self.agy()
                if plan:
                    update("RUNNING", step("GENERIC", call="update_steps", args=dict(
                        steps=[dict(title="Bed", status=s) for s in plan])))
                update("RUNNING", step("GENERIC", "RUNNING", call="run_command", args=serve))
                self.p["agent_status"] = "done"
                card = update("IDLE", step("PLANNER_RESPONSE", said=said),
                              backgroundTasksUpdate=self.tasks((bool(plan), "run_command", "Serve")))
                self.assertEqual(card[:2], (expected, "idle"))

    def test_agy_record_alone_does_not_end_a_turn(self):
        # Without the connection: a finished step is the newest one while it thinks about the next.
        for kind, status, turn in (("agy", "working", "working"), ("agy", "done", "idle"), ("claude", "working", "idle")):
            with self.subTest(kind=kind, status=status):
                self.window(kind, status)
                self.assertEqual(self.w.feeds.turn(TID, self.r, "idle"), turn)
                self.assertEqual(self.w.feeds.turn(TID, self.r, "working"), "working")
                self.assertFalse(self.w.feeds.waits(TID, self.r))

    def test_agy_card_says_where_the_list_is(self):
        self.window("agy", "working")
        steps = [dict(title="Dig", state="done"), dict(title="Plant the beds", state="running"), dict(title="Rest", state="pending")]
        self.r.handle = SimpleNamespace(steps=steps, close=Mock())
        row = dict(id="r", kind="tool", tool="run", label="Count", state="running", turn="a")
        self.assertEqual(self.sample([row], "working")["activity"], "2/3 Plant the beds")
        # Between two steps the record is quiet. The list still says where it is.
        self.assertEqual(self.sample([dict(row, state="ok")], "idle")["activity"], "2/3 Plant the beds")
        self.p["agent_status"] = "done"
        self.assertNotIn("activity", self.sample([dict(id="e", kind="assistant", text="ok", turn="a")], "idle"))
        self.r.handle.steps = []
        self.p["agent_status"] = "working"
        self.assertEqual(self.sample([row], "working")["activity"], "Count")

    def test_agy_timer_and_unknown_task_lists(self):
        update, step = self.agy()
        update("RUNNING", step("GENERIC", "RUNNING", call="schedule", args=dict(DurationSeconds=10)))
        self.p["agent_status"] = "done"
        rows = self.tasks((0, "schedule", "10s timer"))
        self.assertEqual(update("IDLE", backgroundTasksUpdate=rows)[:3], ("working", "idle", "在等：10s timer"))
        # A list in another form must not hold the card, nor break the connection.
        for other in (dict(rows, backgroundTasks=[{}]), dict(rows, backgroundTasks=["?"]), dict(rows, totalLength=-1)):
            self.assertEqual(update("IDLE", backgroundTasksUpdate=rows)[0], "working")
            self.assertEqual(update("IDLE", backgroundTasksUpdate=other)[0], "done", other)

    async def test_terminal_only_question_stays_needs_you_while_browsing(self):
        # Finding 1: a provider-reported terminal-only question stays needs_you
        # even when the user is scrolled up reading history on the Mac.
        self.window("codex", "working", seq=None)
        server = SimpleNamespace(backends={}, changed=lambda tid: self.s.bind(server.backends.get(tid)),
                                 wake=asyncio.Event())
        conn = SimpleNamespace(unsupported=set(), rpc=AsyncMock())
        driver = codex_server.CodexBackend(server, conn, target(self.p), "garden")
        driver._events, driver._ready = None, True
        browse = scrolled("browse")

        def emit(method, **kwargs):
            driver.event(method, dict(params=kwargs))

        emit("turn/started", turn=dict(id="turn-1", status="inProgress", items=[]))
        # Scrolling up with no open question stays working (no false needs_you).
        self.s.observe(self.p, None, True, ("a", "", False), browse)
        self.assertEqual(self.card()["state"], "working")

        # Non-blocking secret question (isBlocking=False, isSecret=True): terminal-only.
        driver.event(codex_server.INPUT, dict(
            id=8, method=codex_server.INPUT,
            params=dict(turnId="turn-1", isBlocking=False,
                        questions=[dict(id="secret", question="Token?", isSecret=True)])))
        emit("thread/status/changed", status=dict(type="active", activeFlags=["waitingOnUserInput"]))
        self.assertTrue(driver.terminal_request)
        self.assertEqual(driver.state, "needs_you")
        self.assertTrue(self.s.unshown)
        self.assertFalse(self.s.pending)
        self.s.observe(self.p, None, True, ("b", "", False), browse)
        card = self.card()
        self.assertEqual(card["state"], "needs_you")
        self.assertNotIn("screen", card)
        self.assertNotIn("prompt", card)

        # Once resolved, scrolling up returns to working.
        emit("serverRequest/resolved", requestId=8)
        emit("thread/status/changed", status=dict(type="active", activeFlags=[]))
        self.s.observe(self.p, None, True, ("c", "", False), browse)
        self.assertEqual(self.card()["state"], "working")

        # Blocking secret question while scrolled up also stays needs_you.
        driver.event(codex_server.INPUT, dict(
            id=9, method=codex_server.INPUT,
            params=dict(turnId="turn-1",
                        questions=[dict(id="secret2", question="Secret?", isSecret=True)])))
        emit("thread/status/changed", status=dict(type="active", activeFlags=["waitingOnUserInput"]))
        self.s.observe(self.p, None, True, ("d", "", False), browse)
        self.assertEqual(self.card()["state"], "needs_you")
        emit("serverRequest/resolved", requestId=9)
        emit("thread/status/changed", status=dict(type="active", activeFlags=[]))
        self.s.observe(self.p, None, True, ("e", "", False), browse)
        self.assertEqual(self.card()["state"], "working")


if __name__ == "__main__":
    unittest.main()
