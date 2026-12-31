"""Private answer files and invented terminals, without real assistants."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import arbiter
from daily_cases import captured, editor
import herdr
from run_days import Picture
import run_feed as logs
from run_sessions import ASK, FakeProvider
import run_taps as taps
from run_worker import TID, pane
from wire import Reject
from worker import WindowFeeds, Worker


class Private(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), HERDR_LINK_STATE=str(self.root / "state"),
                                     HERDR_LINK_SHARED=str(self.root / "shared"),
                                     HERDR_SOCKET_PATH=str(self.root / "test.sock"),
                                     HERDR_LINK_CODEX_ROOTS=str(self.root / ".codex")))
        self.enterContext(patch.object(herdr, "api", side_effect=AssertionError("unexpected Herdr call")))

    async def worker(self):
        w = Worker()
        await w.ledger
        self.addAsyncCleanup(taps.Wakes._stop_worker, w)
        w.conn = w.serial = 1
        w.inbox.live.set()
        return w

    def start(self, fn):
        self.addAsyncCleanup(taps.Wakes._cancel, asyncio.create_task(fn()))


class History(Private):
    async def test_snapshot_reads_only_growth_off_loop(self):
        w = await self.worker()
        box = w.inbox
        rows = {TID: pane(TID, "claude")}
        old = b"".join(i.to_bytes(32) for i in range(3000))
        with arbiter.open_file(TID, ".answers") as f:
            f.write(old)
        calls = []
        open_file = arbiter.open_file

        def counted(tid, suffix):
            f = open_file(tid, suffix)
            if suffix == ".answers":
                read = f.read

                def measure(*args):
                    data = read(*args)
                    calls.append((threading.current_thread(), len(data)))
                    return data

                f.read = measure
            return f

        self.enterContext(patch.object(arbiter, "open_file", counted))
        self.enterContext(patch.object(herdr, "process", return_value=dict(
            foreground_process_group_id=32, foreground_processes=[
                dict(name="claude", argv=["claude"], pid=32, started_at=1)])))
        self.enterContext(patch.dict(sys.modules, claude_link=SimpleNamespace(ClaudeLink=FakeProvider)))
        box.apply(taps.normalized(rows), set())
        self.start(lambda: box.sessions.serve("claude"))
        session = box.sessions.panes[TID]
        async with asyncio.timeout(2):
            while not session.backend:
                await asyncio.sleep(.005)
        session.backend.requests = {ASK.id: ASK}
        box.sessions.changed("claude", TID)
        self.assertIsNotNone(session.view)
        reader = asyncio.StreamReader()
        writer = Mock()
        writer.is_closing.return_value = False

        async def subscribe(ids):
            return reader, writer

        self.enterContext(patch.object(herdr, "subscribe", subscribe))
        self.enterContext(patch.object(herdr, "snapshot", lambda **kw: taps.normalized(rows)))
        box.connected.set()
        self.start(box.watch)

        async def snapshot(n):
            rows[TID]["revision"] = n
            box.resync.set()
            async with asyncio.timeout(2):
                while box.panes[TID]["revision"] != n:
                    await asyncio.sleep(.005)

        await snapshot(1)
        await snapshot(2)
        self.assertEqual(sum(size for _, size in calls), len(old))
        self.assertFalse(any(t is threading.current_thread() for t, _ in calls))
        calls.clear()
        key = session.view.identity
        claim = arbiter.claim_request(TID, key)
        calls.clear()  # the write still checks the entire file under lock
        await snapshot(3)
        self.assertIs(session.taken[0], session.view)
        self.assertLessEqual(sum(size for _, size in calls), 64)
        self.assertFalse(any(t is threading.current_thread() for t, _ in calls))
        arbiter.release_request(TID, claim)
        await snapshot(4)
        self.assertIsNone(session.taken)

    async def test_rollback_truncation_and_replacement(self):
        sim = Picture(1)
        sim.apply()
        tid = "term_0"
        sim.backends[tid].requests = {ASK.id: ASK}
        sim.box.sessions.changed("claude", tid)
        session = sim.box.sessions.panes[tid]
        key = session.view.identity
        path = arbiter.directory() / (arbiter.digest(tid) + ".answers")
        first = arbiter.claim_request(tid, key)
        sim.apply()
        self.assertIsNotNone(session.taken)
        arbiter.release_request(tid, first)
        # A refusal and a second claim can both fall between observations.
        arbiter.claim_request(tid, arbiter.digest("other"))
        arbiter.claim_request(tid, arbiter.digest("third"))
        sim.apply()
        self.assertIsNone(session.taken)
        path.write_bytes(bytes.fromhex(key) + b"cut")
        sim.apply()
        self.assertIsNotNone(session.taken)
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            arbiter.claim_request(tid, arbiter.digest("fourth"))
        path.write_bytes(bytes.fromhex(key)[:-1])
        sim.apply()
        self.assertIsNone(session.taken)
        path.write_bytes(bytes.fromhex(key))
        sim.apply()
        self.assertIsNotNone(session.taken)
        replacement = path.with_suffix(".new")
        replacement.write_bytes(b"x" * 32)
        replacement.replace(path)
        sim.apply()
        self.assertIsNone(session.taken)
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            arbiter.claim_request(tid, (b"x" * 32).hex())


class Screens(Private):
    async def asyncSetUp(self):
        herdr._quiet_frame.cache_clear()
        self.tid = "term_0"
        self.sim = self.working()
        self.box = self.sim.box
        self.b = self.sim.backends[self.tid]
        self.reads, self.revision = 0, 2
        self.text = editor("claude")
        self.enterContext(patch.object(herdr, "api", self.api))

    def working(self):
        sim = Picture(1)
        sim.rows[self.tid]["agent_status"] = "working"
        sim.apply()
        b = sim.backends[self.tid]
        b.state, b.turn = "working", "turn"
        sim.box.sessions.changed("claude", self.tid)
        sim.worker.writing = lambda tid: False
        sim.worker.io = self.io
        sim.worker.feeds.live_view = Mock()
        return sim

    async def io(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def api(self, method, *, pane_id, **params):
        if method == "pane.copy_motion":
            return dict(type="pane_copy_motion", pane_id=pane_id, content_revision=self.revision)
        self.assertEqual(method, "pane.read")
        self.reads += 1
        return dict(read=dict(format="ansi", text=self.text, revision=0))

    def changed(self):
        self.box.sessions.changed("claude", self.tid)

    async def sample(self, n=1):
        for _ in range(n):
            await self.box.check(self.box.panes[self.tid], self.box.versions[self.tid])

    async def test_no_event_then_menu(self):
        phone = self.working()
        phone.worker.phone = True
        memory = {}  # separate process, same observation file

        async def sample_phone():
            with patch.object(herdr, "_quiet_frame", lambda tid: memory):
                await phone.box.check(phone.box.panes[self.tid], phone.box.versions[self.tid])

        await self.sample(8)
        self.assertLess(self.reads, 8)
        count = self.reads
        for _ in range(8):
            await sample_phone()
        self.assertLess(self.reads - count, 8)
        self.revision += 2
        self.text = captured("claude", "permissions-open")
        count = self.reads
        await self.sample()
        self.assertEqual(self.reads, count + 1)
        await sample_phone()
        self.assertEqual(self.reads, count + 2)
        for box in (self.box, phone.box):
            self.assertEqual(box.prompts[self.tid]["kind"], "menu")
        await self.sample(3)
        self.assertEqual(self.reads, count + 5)

    async def test_unfinished_paint_and_final_guard_read_the_frame(self):
        await self.sample(8)
        count = self.reads
        self.assertLess(count, 8)
        # Even a matching sequence is no authority for a key.
        self.text = captured("claude", "permissions-open")
        with arbiter.record(self.tid) as locked:
            parsed, *_ = herdr.inspect_dialog(self.box.panes[self.tid], record=locked)
        self.assertEqual(parsed.prompt["kind"], "menu")
        self.assertEqual(self.reads, count + 1)
        self.text = editor("claude")
        await self.sample(8)
        count = self.reads
        self.revision += 1
        await self.sample(2)
        self.assertEqual(self.reads, count + 2)

    async def test_work_ends_or_only_the_terminal_can_answer(self):
        for change in ("turn", "requests", "blocked", "terminal", "end", "open"):
            with self.subTest(change=change):
                self.b.can = frozenset({"turn", "requests"})
                self.b.state, self.b.turn, self.b.terminal_request = "working", "turn", False
                self.sim.rows[self.tid]["agent_status"] = "working"
                self.sim.apply()
                self.changed()
                await self.sample(5)
                self.box.due[self.tid] = time.monotonic() + .85
                if change in ("turn", "requests"):
                    self.b.can -= {change}
                elif change == "blocked":
                    self.sim.rows[self.tid]["agent_status"] = "blocked"
                    self.sim.apply()
                elif change == "terminal":
                    self.b.terminal_request = True
                elif change == "end":
                    self.b.state, self.b.turn = "idle", None
                else:
                    self.sim.worker.feeds = WindowFeeds(self.sim.worker)
                    self.sim.worker.feeds.open(dict(id=self.tid, limit=60))
                self.changed()
                self.assertLessEqual(self.box.due[self.tid], time.monotonic())
                count = self.reads
                await self.sample()
                self.assertEqual(self.reads, count + 1)

    async def test_drafts_startup_and_missing_counter(self):
        self.text = editor("claude", "draft")
        await self.sample(6)
        self.assertEqual(self.reads, 6)
        self.text = editor("claude")
        self.box.panes[self.tid]["launch_pending"] = True
        await self.sample(6)
        self.assertEqual(self.reads, 12)
        self.box.panes[self.tid]["launch_pending"] = False
        self.revision = None
        await self.sample(6)
        self.assertEqual(self.reads, 18)


class Burst(Private):
    async def test_open_record_during_sustained_writes(self):
        path = self.root / ".codex/sessions/2026/01/01/rollout-0001-garden.jsonl"
        path.parent.mkdir(parents=True)
        logs.append(path, logs.meta(), logs.msg(0))
        w = await self.worker()
        rows = {TID: dict(pane(TID, "codex", status="working"), agent_session=logs.ref("codex"))}
        w.inbox.apply(taps.normalized(rows), set())
        self.enterContext(patch.object(herdr, "resolve", lambda tid: taps.normalized(rows)[tid]))
        seen = {}
        w.send = lambda m, **kw: seen.update((row["text"], time.monotonic()) for row in m.get("items", ())) or True
        w.feeds.open(dict(type="feed.open", id=TID, limit=60))
        self.start(w.feeds.poll)
        await asyncio.wait_for(w.feeds.opened.wait(), 2)
        written = {}
        for i in range(1, 101):
            written[str(i)] = time.monotonic()
            logs.append(path, logs.msg(i))
            await asyncio.sleep(.006)
        async with asyncio.timeout(1):
            while "100" not in seen:
                await asyncio.sleep(.005)
        self.assertLess(max(seen[key] - at for key, at in written.items()), .1)


if __name__ == "__main__":
    unittest.main()
