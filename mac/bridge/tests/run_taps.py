"""Action resolution, feed wake boundaries and pool contention on invented panes."""
import asyncio
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from actions import Action
import arbiter
import codex_sessions
from daily_cases import editor
from engines import Change
from feeds import Feeds
import herdr
import prompts
from readers import Reader, sent_nonces
from run_days import ASK, Picture
import run_feed as logs
from run_worker import TID, OTHER, pane
from wire import Reject, action, now
from worker import Worker, acting


class Resolution(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home, HERDR_LINK_CODEX_ROOTS=home))
        for obj, attr in ((herdr, "shown"), (herdr, "_seen"), (codex_sessions, "_windows"),
                          (codex_sessions, "_claims")):
            self.enterContext(patch.object(obj, attr, {}))
        self.rows = [pane(TID, "claude")] + [dict(pane(f"term_{i}"), agent_session=None) for i in range(14)]
        self.calls = []
        self.group = 43
        self.argv = ["codex"]
        self.enterContext(patch.object(herdr, "api", self.api))

    def api(self, method, **params):
        if method == "session.snapshot":
            return dict(snapshot=dict(panes=deepcopy(self.rows)))
        self.assertEqual(method, "pane.process_info")
        self.calls.append(params["pane_id"])
        return dict(process_info=dict(foreground_process_group_id=self.group, shell_pid=11,
                                     foreground_processes=[dict(name="codex", argv=self.argv)]))

    def test_direct(self):
        for kind in ("claude", "codex", "agy", None):
            with self.subTest(kind=kind):
                self.calls.clear()
                herdr._seen.clear()
                self.rows[0] = pane(TID, kind)
                p = herdr.resolve(TID)
                self.assertEqual(self.calls, [])
                self.assertEqual(p, herdr.snapshot()[TID])  # including a competing Codex title
        # A direct path reference is also definitive.
        self.calls.clear()
        herdr._seen.clear()
        self.rows[0] = dict(pane(TID, "codex"),
                            agent_session=dict(source="herdr:codex", agent="codex", kind="path",
                                               value="/tmp/rollout-direct.jsonl"))
        p = herdr.resolve(TID)
        self.assertEqual(self.calls, [])
        self.assertEqual(p, herdr.snapshot()[TID])
        # A missing pane must not query unrelated panes either.
        self.calls.clear()
        herdr._seen.clear()
        with self.assertRaises(Reject):
            herdr.resolve("term_gone")
        self.assertEqual(self.calls, [])
        self.rows.append(pane(TID))
        with self.assertRaises(OSError):
            herdr.resolve(TID)

    def test_resume_group_and_provisional(self):
        sid = "00000000-0000-0000-0000-000000000001"
        self.rows[0] = dict(pane(TID), agent_session=None, foreground_process_group_id=self.group)
        self.argv = ["codex", "resume", sid]
        p = herdr.resolve(TID)
        self.assertEqual(p["agent_session"]["value"], sid)
        self.assertEqual(len(self.calls), 15)
        self.group += 1
        self.rows[0]["foreground_process_group_id"] = self.group
        self.argv = ["codex"]
        with self.assertRaises(Reject):
            herdr.foreground(p)
        herdr._seen.clear()
        self.calls.clear()
        self.assertIsNone(herdr.resolve(TID)["agent_session"])
        self.assertEqual(len(self.calls), 15)
        # launch_pending stays on the full check too.
        herdr._seen.clear()
        self.calls.clear()
        self.rows[0] = dict(pane(TID, "claude"), launch_pending=True)
        herdr.resolve(TID)
        self.assertEqual(len(self.calls), 14)
        # Exiting an inferred Codex window to shell retires its cached window,
        # then subsequent shell lookups stay direct.
        codex_sessions._windows[(TID, "p", None, (), None, "/")] = codex_sessions.Window()
        herdr._seen.clear()
        self.calls.clear()
        self.rows[0] = pane(TID, None)
        herdr.resolve(TID)
        self.assertFalse(any(k[0] == TID for k in codex_sessions._windows))
        herdr._seen.clear()
        self.calls.clear()
        herdr.resolve(TID)
        self.assertEqual(self.calls, [])

    def test_shown_overrides_old_id(self):
        self.rows[0] = pane(TID, "agy")
        herdr.shown[TID] = "agy", lambda: "resumed"
        p = herdr.resolve(TID)
        self.assertTrue(p["shown"])
        self.assertEqual(p["agent_session"]["value"], "resumed")
        self.assertEqual(len(self.calls), 14)
        # Matching the reported id keeps the direct path.
        self.calls.clear()
        herdr._seen.clear()
        herdr.shown[TID] = "agy", lambda: self.rows[0]["agent_session"]["value"]
        p = herdr.resolve(TID)
        self.assertTrue(p["shown"])
        self.assertEqual(self.calls, [])

    def test_unrelated_process_look(self):
        self.rows.append(pane(OTHER, "agy"))
        herdr.shown[OTHER] = "agy", lambda: self.fail("unrelated process lookup")
        self.assertEqual(herdr.resolve(TID)["kind"], "claude")
        with self.assertRaises(Reject):
            herdr.resolve("term_gone")


def normalized(rows, *, group=None):
    panes = herdr._panes(dict(panes=deepcopy(list(rows.values()))))
    if group is not None:
        for p in panes.values():
            if p["kind"] != "shell" and p["agent_status"] == "working":
                p["run_group"] = group
    return panes


class Wakes(unittest.IsolatedAsyncioTestCase):
    async def test_turn_and_echo(self):
        sim = Picture(2)
        feeds = sim.worker.feeds = Feeds(sim.worker)
        sim.apply()
        tid = "term_0"
        reader = feeds.cache[tid] = Reader(sim.rows[tid])
        reader.record_turn = "idle"
        feeds.active = dict(id=tid)
        feeds.refresh.clear()
        sim.backends["term_1"].turn = "other"
        sim.box.sessions.changed("claude", "term_1")
        self.assertFalse(feeds.refresh.is_set())
        for turn, echoes in (("one", {}), ("one", {"nonce_01": "row"}), (None, {"nonce_01": "row"})):
            sim.backends[tid].turn, sim.backends[tid].echoes = turn, echoes
            sim.box.sessions.changed("claude", tid)
            self.assertTrue(feeds.refresh.is_set())
            feeds.refresh.clear()
            reader.turn = "working" if turn else "idle"
            reader.echoes = sim.box.sessions.panes[tid].echoes.copy()

        # A waiting question must be rechecked on every snapshot, even
        # when the only change was to the neighbouring window.
        with patch("arbiter.claimed", return_value=False):
            sim.backends[tid].requests = {"review": ASK}
            sim.box.sessions.changed("claude", tid)
            feeds.refresh.clear()
            sim.rows["term_1"]["revision"] = 5
            sim.apply()
            self.assertFalse(feeds.refresh.is_set())

    async def test_an_echo_that_could_not_be_looked_up_is_asked_for_again(self):
        """The ledger can be busy for a moment. Codex, whose echoes need it."""
        sim = Picture(1)
        sim.worker.send = lambda msg, **kw: sim.messages.append(msg) or True
        feeds = sim.worker.feeds = Feeds(sim.worker)
        sim.apply()
        tid = "term_0"
        session = SimpleNamespace(echoes={"u1": "nonce_from_before"}, pane=dict(kind="codex"), feed_turn=lambda turn: turn, waits=lambda: None,
                                  present=lambda *a: None, queued=(), record_read=lambda *a, **kw: None, dropped=(), echo=lambda item: "nonce_from_before")
        batch = SimpleNamespace(gen="g1", cursor="1", turn="idle", has_more=False, reset=False,
                                items=[dict(id="u1", kind="user", text="hi", _client="nonce_from_before")])
        reader = feeds.cache[tid] = Reader(sim.rows[tid])
        active = feeds.active = dict(type="feed.open", id=tid, limit=60)
        answers = [None, {"nonce_from_before"}]

        async def fake_run(fn, *args):
            if fn == reader.update:
                return batch, True, "t", (dict(feed="ready"), [], "hi"), {"u1": 100}
            return answers.pop(0) if fn is sent_nonces else None

        reader.run = fake_run
        with patch.object(feeds, "session", return_value=session):
            await feeds.update(sim.rows[tid], active, opening=True)
            self.assertNotEqual(reader.echoes, session.echoes)
            await feeds.verify(tid, reader, None)
            self.assertTrue(reader.verified["nonce_from_before"])
            self.assertFalse(answers)

    async def test_pending_question_after_snapshot_and_waiting(self):
        sim = Picture(2)
        sim.worker.send = lambda msg, **kw: sim.messages.append(msg) or True
        feeds = sim.worker.feeds = Feeds(sim.worker)
        sim.apply()
        tid = "term_0"
        sim.backends[tid].echoes = {"nonce_01": "u1"}
        sim.backends[tid].requests = {"review": ASK}
        with patch("arbiter.claimed", return_value=False):
            sim.box.sessions.changed("claude", tid)
        active = dict(type="feed.open", id=tid, limit=60)
        feeds.active = active
        reader = feeds.cache[tid] = Reader(sim.rows[tid])
        reader.verified["nonce_01"] = True
        batch = SimpleNamespace(gen="g1", cursor="1", turn="idle", has_more=False, reset=False,
                                items=[dict(id="u1", kind="user", text="hi", _client="nonce_01")])
        async def fake_run(fn, *args):
            if fn == reader.update:
                return batch, True, "t", (dict(feed="ready"), [], "hi"), {"u1": 100}
            return None
        reader.run = fake_run
        await feeds.update(sim.rows[tid], active, opening=True)
        feeds.refresh.clear()
        with patch("arbiter.claimed", return_value=False):
            sim.rows["term_1"]["revision"] = 5
            sim.apply()
        self.assertFalse(feeds.refresh.is_set())
        # A real new echo on this window still wakes its feed at once.
        sim.backends[tid].echoes = {"nonce_01": "u1", "nonce_02": "u2"}
        with patch("arbiter.claimed", return_value=False):
            sim.box.sessions.changed("claude", tid)
        self.assertTrue(feeds.refresh.is_set())
        # While waiting for the first transcript file, echoes cannot produce a
        # delta, so neighbour snapshots must not spin feed polls either.
        reader2 = feeds.cache[tid] = Reader(sim.rows[tid])
        feeds.waiting(sim.rows[tid], reader2, active, True)
        feeds.refresh.clear()
        with patch("arbiter.claimed", return_value=False):
            for rev in (6, 7, 8):
                sim.rows["term_1"]["revision"] = rev
                sim.apply()
                self.assertFalse(feeds.refresh.is_set())
        # A turn transition while waiting still wakes immediately.
        sim.backends[tid].turn = "turn_1"
        with patch("arbiter.claimed", return_value=False):
            sim.box.sessions.changed("claude", tid)
        self.assertTrue(feeds.refresh.is_set())

    async def test_engine_confirmation(self):
        sim = Picture(1)
        sim.apply()
        tid = "term_0"
        feeds = sim.worker.feeds
        sim.worker.engines.changes = set()
        change = Change(sim.worker, dict(type="engine.set", id=tid, agent="codex", effort="high",
                                         nonce="engine_1", key="sample"))
        feeds.cache[tid] = SimpleNamespace()
        for active in (tid, OTHER):
            feeds.active = dict(id=active)
            feeds.refresh.clear()
            feeds.background_wake.clear()
            with patch("engine.screen", return_value={}):
                job = asyncio.create_task(change.confirm_change(sim.rows[tid], None, "test"))
                await asyncio.sleep(0)
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
            self.assertTrue(feeds.background_wake.is_set())
            self.assertEqual(feeds.refresh.is_set(), active == tid)

    async def test_busy_window_and_replaced_record(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(root), HERDR_LINK_STATE=str(root / "state"),
                                     HERDR_LINK_SHARED=str(root / "shared"),
                                     HERDR_SOCKET_PATH=str(root / "herdr.sock"),
                                     HERDR_LINK_CODEX_ROOTS=str(root / ".codex")))
        path = root / ".codex/sessions/2026/01/01/rollout-0001-garden.jsonl"
        path.parent.mkdir(parents=True)
        logs.append(path, logs.meta(), logs.msg(0))
        worker = Worker()
        await worker.ledger
        self.addAsyncCleanup(self._stop_worker, worker)
        worker.conn = 1
        worker.serial = 1
        sent = []
        sent_event = asyncio.Event()
        def capture(message, owner=None, version=None):
            sent.append((time.monotonic(), message))
            sent_event.set()
            return True
        worker.send = capture
        rows = {
            TID: dict(pane(TID, "codex", status="working"), agent_session=logs.ref("codex")),
            OTHER: pane(OTHER, "claude", status="working"),
        }
        worker.inbox.live.set()
        worker.inbox.apply(normalized(rows), set())
        polls = []
        orig_update = Reader.update
        def count_update(reader, p, req, fg):
            if p["terminal_id"] == TID and fg:
                polls.append(time.monotonic())
            return orig_update(reader, p, req, fg)
        with (patch.object(Reader, "update", count_update),
              patch.object(herdr, "resolve", lambda tid: normalized(rows)[tid])):
            task = asyncio.create_task(worker.feeds.poll())
            self.addAsyncCleanup(self._cancel, task)

            async def sample(changing):
                sent.clear()
                worker.feeds.open(dict(type="feed.open", id=TID, limit=60))
                while not any(m["type"] == "feed.snapshot" for _, m in sent):
                    sent_event.clear()
                    await asyncio.wait_for(sent_event.wait(), 2)
                polls.clear()
                start = time.monotonic()
                for i in range(36):
                    if changing:
                        rows[OTHER]["revision"] += 1
                        worker.inbox.apply(normalized(rows), set())
                    await asyncio.sleep(max(0, start + (i + 1) * .035 - time.monotonic()))
                return len(polls)

            quiet = await sample(False)
            busy = await sample(True)
            self.assertGreater(quiet, 0)
            self.assertLessEqual(busy, quiet + 1, (quiet, busy))
            # Replaced record on disk still wakes immediately via RecordWatch.
            last = len(polls)
            while len(polls) == last:
                await asyncio.sleep(.01)
            await asyncio.sleep(.01)
            sent.clear()
            other = path.with_suffix(".new")
            logs.append(other, logs.meta(), logs.msg(99))
            start = time.monotonic()
            other.replace(path)
            while not any(m["type"] == "feed.snapshot" for _, m in sent):
                sent_event.clear()
                await asyncio.wait_for(sent_event.wait(), 1)
            replaced_at = next(t for t, m in sent if m["type"] == "feed.snapshot")
            self.assertLess(replaced_at - start, .1)
            # Final reply on the open window wakes between polls.
            sent.clear()
            logs.append(path, logs.msg(100))
            rows[TID]["agent_status"] = "done"
            start = time.monotonic()
            worker.inbox.apply(normalized(rows), set())
            while not any(m["type"] == "feed.delta" for _, m in sent):
                sent_event.clear()
                await asyncio.wait_for(sent_event.wait(), 1)
            reply_at = next(t for t, m in sent if m["type"] == "feed.delta")
            self.assertLess(reply_at - start, .1)

    async def test_feed_sweep_and_screens_while_busy(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(root), HERDR_LINK_STATE=str(root / "state"),
                                     HERDR_LINK_SHARED=str(root / "shared"),
                                     HERDR_SOCKET_PATH=str(root / "herdr.sock")))
        worker = Worker()
        await worker.ledger
        self.addAsyncCleanup(self._stop_worker, worker)
        worker.conn = 1
        worker.serial = 1
        worker.send = lambda *a, **kw: True
        tids = [f"term_{i}" for i in range(15)]
        rows = {tid: pane(tid, "claude", status="working") for tid in tids}
        worker.inbox.live.set()
        worker.inbox.apply(normalized(rows), set())
        feed_reads = {}
        screen_reads = {}
        def fake_feed_update(reader, p, req, fg):
            if not fg:
                feed_reads.setdefault(p["terminal_id"], time.monotonic())
                time.sleep(.04)
            return None, False, "t", (dict(feed="ready"), [], "t"), {}
        def fake_read(p, source, lines, *, timeout=2.5):
            screen_reads.setdefault(p["terminal_id"], time.monotonic())
            return dict(text=editor("claude"))
        with (patch.object(Reader, "update", fake_feed_update),
              patch.object(herdr, "read", fake_read)):
            bg = asyncio.create_task(worker.feeds.background())
            sc = asyncio.create_task(worker.inbox.screens())
            self.addAsyncCleanup(self._cancel, bg)
            self.addAsyncCleanup(self._cancel, sc)
            start = time.monotonic()
            while time.monotonic() - start < 1.5 and (len(feed_reads) < 15 or len(screen_reads) < 15):
                rows[tids[0]]["revision"] += 1
                worker.inbox.apply(normalized(rows), set())
                await asyncio.sleep(.02)
            self.assertEqual(set(feed_reads), set(tids))
            self.assertEqual(set(screen_reads), set(tids))

    @staticmethod
    async def _cancel(task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    async def _stop_worker(worker):
        worker.stop.set()
        await worker.feeds.shutdown()
        try:
            await worker.persist("close")
        except Exception:
            pass
        for pool in (worker.readers, worker.background_readers, worker.scanners, worker.pool,
                     worker.controls, worker.storage):
            pool.shutdown(wait=False, cancel_futures=True)


class Contention(unittest.IsolatedAsyncioTestCase):
    async def _worker(self, tids, *, status="working"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(root), HERDR_LINK_STATE=str(root / "state"),
                                     HERDR_LINK_SHARED=str(root / "shared"),
                                     HERDR_SOCKET_PATH=str(root / "herdr.sock")))
        self.enterContext(patch.object(herdr, "shown", {}))
        self.enterContext(patch.object(herdr, "_seen", {}))
        worker = Worker()
        await worker.ledger
        self.addAsyncCleanup(Wakes._stop_worker, worker)
        worker.conn = 1
        worker.serial = 1
        worker.messages = []
        worker.send = lambda msg, **kw: worker.messages.append(msg) or True
        rows = {tid: pane(tid, "claude", status=status) for tid in tids}
        worker.inbox.live.set()
        worker.inbox.apply(normalized(rows, group=333), set())
        return worker, rows

    async def test_tap_latency_15_panes(self):
        tids = [TID] + [f"term_{i}" for i in range(1, 15)]
        approval = ((HERE / "prompt_screens/claude.txt").read_text()
                    .split("# command46 46\n", 1)[0].split("# command 100\n", 1)[1])
        for delay in (.25, .9):
            for kind in ("send", "answer", "stop"):
                with self.subTest(kind=kind, delay=delay):
                    worker, rows = await self._worker(tids, status="working")
                    screens = dict.fromkeys(tids, "Working…\n\nesc to interrupt")
                    if kind == "answer":
                        rows[TID]["agent_status"] = "blocked"
                        screens[TID] = approval
                    elif kind == "send":
                        rows[TID]["agent_status"] = "idle"
                        screens[TID] = editor("claude")
                    worker.inbox.apply(normalized(rows, group=333), set())
                    pid_to_tid = {p["pane_id"]: tid for tid, p in rows.items()}
                    snapshots = []
                    slow_enabled = False
                    slow_done = set()
                    slow_lock = threading.Lock()
                    drafts = {}
                    def fake_api(method, *, before_send=None, guard=None, timeout=2.5, **params):
                        if method == "session.snapshot":
                            snapshots.append(time.monotonic())
                            return dict(snapshot=dict(panes=deepcopy(list(rows.values()))))
                        if method == "pane.read":
                            tid = pid_to_tid[params["pane_id"]]
                            first = False
                            if slow_enabled:
                                with slow_lock:
                                    if tid not in slow_done:
                                        slow_done.add(tid)
                                        first = True
                            if first:
                                time.sleep(delay)
                            text = drafts.get(tid) or screens[tid]
                            return dict(read=dict(text=text, pane_id=params["pane_id"],
                                                  source=params["source"], format="ansi", truncated=False))
                        if method == "pane.process_info":
                            return dict(process_info=dict(pane_id=params["pane_id"],
                                                          foreground_process_group_id=333, shell_pid=222,
                                                          foreground_processes=[dict(pid=333, name="claude", argv=["claude"])]))
                        if guard:
                            with guard():
                                if before_send:
                                    before_send()
                        elif before_send:
                            before_send()
                        tid = pid_to_tid[params["pane_id"]]
                        if method == "pane.send_text" and params["text"].startswith("\x1b[200~"):
                            body = params["text"][6:-6]
                            drafts[tid] = editor("claude", body)
                        elif method == "pane.send_text" and kind == "answer":
                            rows[tid]["agent_status"] = "idle"
                            screens[tid] = editor("claude")
                        elif method == "pane.send_keys":
                            if params["keys"] == ["enter"] and tid in drafts:
                                drafts.pop(tid)
                            elif kind in ("answer", "stop"):
                                rows[tid]["agent_status"] = "idle"
                                screens[tid] = editor("claude")
                        return dict(type="ok")
                    with patch.object(herdr, "api", fake_api):
                        if kind == "answer":
                            parsed, pending, stamp, view = herdr.inspect_dialog(worker.inbox.panes[TID], background=True)
                            worker.inbox.observe(worker.inbox.panes[TID], parsed, pending, stamp, view)
                        slow_enabled = True
                        # Start passive screen sweep on the 8-slot pool.
                        for tid in tids:
                            worker.inbox.due[tid] = 0
                        sc = asyncio.create_task(worker.inbox.screens())
                        self.addAsyncCleanup(Wakes._cancel, sc)
                        deadline = time.monotonic() + 2
                        while time.monotonic() < deadline:
                            with slow_lock:
                                ready = len(slow_done) >= 8 and TID in slow_done
                            if ready:
                                break
                            await asyncio.sleep(.005)
                        self.assertTrue(ready)
                        await asyncio.sleep(.05)
                        count = len(snapshots)
                        start = time.monotonic()
                        if kind == "send":
                            msg = dict(type="send", id=TID, agent="claude",
                                       key=herdr.recipient(worker.inbox.panes[TID]),
                                       text="sample", mode="submit", madeAt=now(), nonce="send_0001")
                        elif kind == "answer":
                            prompt = worker.inbox.prompts[TID]
                            msg = dict(type="answer", id=TID, prompt=prompt["id"], fp=prompt["fp"],
                                       option="1", nonce="ans_0001")
                        else:
                            msg = dict(type="stop", id=TID, nonce="stop_0001")
                        op = Action(worker, action(msg))
                        worker.acting.add(op)
                        await worker.perform(op, False)
                        first_ms = (snapshots[count] - start) * 1000
                        self.assertLess(first_ms, 20, (kind, delay, first_ms))
                        result_msg = next(m for m in worker.messages if m.get("nonce") == msg["nonce"])
                        self.assertEqual(result_msg["status"], "delivered", result_msg)
                        await Wakes._cancel(sc)

    async def test_passive_progress_under_actions(self):
        tids = [TID] + [f"term_{i}" for i in range(1, 15)]
        worker, rows = await self._worker(tids, status="working")
        pid_to_tid = {p["pane_id"]: tid for tid, p in rows.items()}
        screen_reads = set()
        renames = []
        def fake_api(method, *, before_send=None, guard=None, timeout=2.5, **params):
            if method == "session.snapshot":
                return dict(snapshot=dict(panes=deepcopy(list(rows.values()))))
            if method == "pane.read":
                screen_reads.add(pid_to_tid[params["pane_id"]])
                return dict(read=dict(text=editor("claude"), pane_id=params["pane_id"],
                                      source=params["source"], format="ansi", truncated=False))
            if method == "pane.rename":
                if before_send:
                    before_send()
                time.sleep(.04)
                renames.append(params["pane_id"])
                return dict(type="ok")
            raise AssertionError(method)
        with patch.object(herdr, "api", fake_api):
            for tid in tids:
                worker.inbox.due[tid] = 0
            sc = asyncio.create_task(worker.inbox.screens())
            self.addAsyncCleanup(Wakes._cancel, sc)
            async def run_stream(tid, prefix):
                for i in range(4):
                    op = Action(worker, action(dict(type="rename", id=tid, title="sample",
                                                    nonce=f"rename_{prefix}_{i:02}")))
                    worker.acting.add(op)
                    await worker.perform(op, False)
            await asyncio.gather(*(run_stream(tid, f"r{i}") for i, tid in enumerate(tids[:4])))
            deadline = time.monotonic() + 1.5
            while len(screen_reads) < 15 and time.monotonic() < deadline:
                await asyncio.sleep(.01)
            self.assertEqual(screen_reads, set(tids))
            self.assertEqual(len(renames), 16)
            await Wakes._cancel(sc)

    async def test_launch_during_scans(self):
        tids = [TID] + [f"term_{i}" for i in range(1, 15)]
        worker, rows = await self._worker(tids, status="idle")
        scans = []
        snapshots = []
        def fake_api(method, *, before_send=None, guard=None, timeout=2.5, **params):
            if method == "pane.process_info":
                scans.append(time.monotonic())
                time.sleep(.25)
                return dict(process_info=dict(pane_id=params["pane_id"],
                                              foreground_process_group_id=333, shell_pid=222,
                                              foreground_processes=[dict(pid=333, name="claude", argv=["claude"])]))
            if method == "session.snapshot":
                snapshots.append(time.monotonic())
                return dict(snapshot=dict(panes=deepcopy(list(rows.values())), focused_workspace_id="w1"))
            if method == "tab.create":
                if before_send:
                    before_send()
                new_pane = pane("term_new", None)
                rows["term_new"] = new_pane
                return dict(root_pane=new_pane)
            if method == "agent.start":
                if before_send:
                    before_send()
                started = pane("term_new", "claude", status="idle")
                rows["term_new"] = started
                return dict(agent=started)
            raise AssertionError(method)
        with patch.object(herdr, "api", fake_api):
            sc = asyncio.create_task(worker.inbox.scans())
            self.addAsyncCleanup(Wakes._cancel, sc)
            deadline = time.monotonic() + 2
            while len(scans) < 4 and time.monotonic() < deadline:
                await asyncio.sleep(.005)
            self.assertGreaterEqual(len(scans), 4)
            count = len(snapshots)
            start = time.monotonic()
            op = Action(worker, action(dict(type="launch", kind="claude", access="ask", nonce="launch_1")))
            worker.acting.add(op)
            await worker.perform(op, False)
            first_ms = (snapshots[count] - start) * 1000
            self.assertLess(first_ms, 20, first_ms)
            await Wakes._cancel(sc)

    async def test_what_an_action_starts_keeps_its_slots(self):
        """The dismissal of a picker runs in a task of its own."""
        worker, *_ = await self._worker(["term_0"])
        names = []

        def where():
            names.append(threading.current_thread().name.rpartition("_")[0])

        async def child():
            await worker.io(where)

        class Op:
            kind, serial, answering_question, data, dropped = "rename", worker.serial, False, {}, False

            async def execute(self, full):
                await worker.io(where)
                await asyncio.create_task(child())
                await worker.slow(where)
                return dict(type="result", status="delivered")

        await worker.perform(Op(), False)
        await worker.io(where)
        self.assertEqual(names, ["action", "action", "scan", "herdr"])

    async def test_slow_screens_leave_room_for_opening_and_keys(self):
        tids = [f"term_{i}" for i in range(15)]
        worker, *_ = await self._worker(tids)
        inbox = worker.inbox
        inbox.live.set()
        inbox.panes = {tid: dict(terminal_id=tid, kind="claude", agent_status="working") for tid in tids}
        inbox.versions = {tid: 1 for tid in tids}
        inbox.due = dict.fromkeys(tids, 0)
        reading = []

        async def slow(p, version):
            reading.append(p["terminal_id"])
            await worker.io(time.sleep, .3)

        inbox.check = slow
        job = asyncio.create_task(inbox.screens())
        try:
            async with asyncio.timeout(3):
                while len(reading) < 8:
                    await asyncio.sleep(.005)
            start = time.monotonic()
            await worker.io(lambda: None)
            self.assertLess(time.monotonic() - start, .1)
            async with asyncio.timeout(3):
                while len(set(reading)) < 15:
                    await asyncio.sleep(.005)
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)

    async def test_long_settings_do_not_hold_up_a_tap(self):
        worker, *_ = await self._worker(["term_0"])
        token = acting.set(True)
        try:
            jobs = [worker.slow(time.sleep, .4) for _ in range(6)]
            start = time.monotonic()
            await worker.io(lambda: None)
            self.assertLess(time.monotonic() - start, .1)
            await asyncio.gather(*jobs)
        finally:
            acting.reset(token)

    async def test_idle_no_new_threads_or_wakeups(self):
        tids = [TID] + [f"term_{i}" for i in range(1, 15)]
        worker, rows = await self._worker(tids, status="idle")
        def fake_api(method, *, before_send=None, guard=None, timeout=2.5, **params):
            if method == "pane.read":
                return dict(read=dict(text=editor("claude"), pane_id=params["pane_id"],
                                      source=params["source"], format="ansi", truncated=False))
            return dict(snapshot=dict(panes=deepcopy(list(rows.values()))))
        with patch.object(herdr, "api", fake_api):
            sc = asyncio.create_task(worker.inbox.screens())
            self.addAsyncCleanup(Wakes._cancel, sc)
            await asyncio.sleep(.05)
            self.assertEqual(len(worker.controls._threads), 0)
            self.assertLessEqual(len(worker.pool._threads), 10)
            self.assertLessEqual(len(worker.controls._threads), 8)
            await Wakes._cancel(sc)


if __name__ == "__main__":
    unittest.main()
