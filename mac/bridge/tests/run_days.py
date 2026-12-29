"""Steady-state costs and a deterministic replay against full card rebuilds."""
import asyncio
from dataclasses import replace
from itertools import count
import json
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from daily_cases import editor
import crews
from run_sessions import ASK, FakeBackend, pane
import arbiter
from backend import Queued
import herdr
import prompts
from inbox import Inbox
import sessions
from worker import Worker


def windows(size):
    return {f"term_{i}": dict(pane("claude", sid=f"seed{i}"), terminal_id=f"term_{i}",
                              pane_id=f"p{i}", rect=dict(width=120, height=40)) for i in range(size)}


class Picture:
    def __init__(self, size):
        self.rows = windows(size)
        self.counts = {}
        self.summaries = {}
        self.messages = []
        self.worker = SimpleNamespace(loop=asyncio.get_running_loop(), conn=1, phone=False, serial=1,
                                      route={}, send=self.messages.append, acting=set(), stop=asyncio.Event(),
                                      feeds=SimpleNamespace(summary=lambda p: self.summaries.get(p["terminal_id"], {}),
                                                            cache={}, versions={}, active=None, replaced=lambda tid: None,
                                                            refresh=asyncio.Event(), background_wake=asyncio.Event()),
                                      engines=SimpleNamespace(waiting={}, wake=lambda *args: None),
                                      crews=SimpleNamespace(counts=lambda p: self.counts.get(p["terminal_id"]),
                                                            refresh=asyncio.Event()))
        self.box = self.worker.inbox = Inbox(self.worker)
        self.box.live.set()
        self.backends = {}
        self.provider = SimpleNamespace(backends=self.backends, update=self.update)
        self.box.sessions.providers["claude"] = self.provider

    def update(self, targets):
        for tid in self.backends.keys() - targets.keys():
            del self.backends[tid]
        for tid, target in targets.items():
            if tid not in self.backends or self.backends[tid].target != target:
                self.backends[tid] = FakeBackend(target)

    def apply(self, hints=()):
        self.box.apply({k: v.copy() for k, v in self.rows.items()}, hints)
        for tid, session in self.box.sessions.panes.items():
            if not session.target:
                session.target = sessions.target(session.pane)
                self.box.sessions.publish("claude")


class Frames(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(arbiter, "directory", lambda: root))
        herdr._quiet_frame.cache_clear()
        self.p = windows(1)["term_0"]
        self.raw = self.enterContext(patch.object(herdr, "read", return_value=dict(text=editor("claude"))))
        self.convert = self.enterContext(patch.object(herdr, "parser_text", wraps=herdr.parser_text))

    def test_read_raw_every_time_convert_once(self):
        def look():
            return herdr.inspect_dialog(self.p, background=True)
        self.assertEqual(look(), look())
        self.assertEqual((self.raw.call_count, self.convert.call_count), (2, 1))
        self.p["rect"]["height"] += 1
        self.assertEqual(look()[3].rows, 41)
        self.raw.return_value["text"] += "\x1b[0m"
        look()
        with arbiter.record(self.p["terminal_id"]) as record:
            record.rotate()
        look()
        with arbiter.record(self.p["terminal_id"]) as record:
            herdr.inspect_dialog(self.p, record=record)
        self.assertEqual((self.raw.call_count, self.convert.call_count), (6, 5))

    def test_one_clear_per_working_read(self):
        self.p["agent_status"] = "working"
        with patch.object(prompts, "clear", wraps=prompts.clear) as clear:
            for _ in range(3):
                herdr.inspect_dialog(self.p, background=True)
            self.assertEqual(clear.call_count, 3)


class Quiet(unittest.IsolatedAsyncioTestCase):
    async def test_retire_without_evicting_another_submission(self):
        sim = Picture(1)
        sim.apply()
        for i in range(64):
            herdr._quiet_frame(f"other_{i}")["sent"] = i
        sim.rows.clear()
        sim.apply()
        self.assertEqual(herdr._quiet_frame("other_0").get("sent"), 0)

    async def test_empty_loops_park(self):
        box = Picture(0).box
        loop = asyncio.get_running_loop()
        with patch.object(loop, "call_at", wraps=loop.call_at) as timer:
            tasks = [asyncio.create_task(fn()) for fn in (box.scans, box.screens)]
            try:
                for _ in range(3):
                    await asyncio.sleep(0)
                self.assertFalse(timer.call_args_list)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def test_process_scan_tracks_window_lifetime(self):
        sim = Picture(1)
        sim.apply()
        tid = "term_0"
        box = sim.box

        async def scan(_):
            box.invalidate(tid)
            return True

        sim.worker.slow = scan
        await box.scan(box.panes[tid])
        self.assertTrue(box.process_cache[tid][1])

        async def reopen(_):
            box.apply({}, set())
            sim.apply()
            return True

        sim.worker.slow = reopen
        await box.scan(box.panes[tid])
        self.assertNotIn(tid, box.process_cache)

    async def worker(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", HERDR_LINK_STATE=root))
        worker = Worker()
        await worker.ledger
        self.addCleanup(worker.storage.shutdown)
        self.addAsyncCleanup(worker.persist, "close")
        return worker

    async def test_no_second_tick_for_an_idle_ledger(self):
        worker = await self.worker()
        loop = asyncio.get_running_loop()
        with patch.object(loop, "call_at", wraps=loop.call_at) as timer:
            task = asyncio.create_task(worker.maintain())
            try:
                await asyncio.sleep(0)
                self.assertTrue(timer.call_args_list)
                self.assertGreater(timer.call_args.args[0] - loop.time(), 5)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_retire_closed_terminal_and_reject_old_peek(self):
        worker = await self.worker()
        box = worker.inbox
        box.live.set()
        tid = "term_0"
        for i in range(2):
            box.apply(windows(1), set())
            box.turned.add(tid)
            worker.feeds.bump(tid)
            token = worker.feeds.versions[tid]
            if i:
                self.assertFalse(worker.feeds.current(tid, previous))
            previous = token
            reader = worker.feeds.cache[tid] = Mock()
            box.apply({}, set())
            self.assertFalse(box.turned)
            self.assertFalse(worker.feeds.versions)
            self.assertFalse(worker.feeds.cache)
            reader.run.assert_called_once_with(reader.close)

    async def test_retire_reader_on_shell(self):
        worker = await self.worker()
        box = worker.inbox
        box.live.set()
        tid = "term_0"
        box.apply(windows(1), set())
        reader = worker.feeds.cache[tid] = Mock()
        box.apply({tid: dict(pane(None, sid=None), terminal_id=tid)}, set())
        self.assertFalse(worker.feeds.cache)
        reader.run.assert_called_once_with(reader.close)


class Pictures(unittest.IsolatedAsyncioTestCase):
    def replay(self, seed, full):
        sim = Picture(6)
        box = sim.box
        if full:
            # Exercise the complete provider update and every card, including
            # those that would be reused during an incremental publish.
            update = box.sessions.update
            box.sessions.update = lambda panes, *args, **kw: update(panes)
            box.published_card = lambda tid, p, stale: box.card(tid, p, stale=stale)
        rng = random.Random(seed)
        ids = count()
        result = []
        clock = SimpleNamespace(monotonic=lambda: 100 + step, time=lambda: 100 + step,
                                monotonic_ns=lambda: (100 + step) * 10**9)
        with (patch("inbox.time", clock), patch("sessions.time", clock),
              patch("inbox.now", lambda: step), patch("sessions.now", lambda: step),
              patch("secrets.token_urlsafe", lambda n: str(next(ids))),
              patch.object(arbiter, "claimed", lambda *args: False),
              patch.object(sessions.Session, "note_backend", lambda *args: None)):
            step = 0
            sim.apply()
            for step in range(1, 241):
                tid = f"term_{rng.randrange(6)}"
                row = sim.rows.get(tid)
                event = rng.randrange(12)
                if not row:
                    sim.rows[tid] = windows(6)[tid]
                elif event == 0:
                    del sim.rows[tid]
                elif event == 1:
                    row["user_title"] = f"tree {step}"
                elif event == 2:
                    row["agent_session"] = dict(kind="id", value=f"resume{step}")
                elif event == 3:
                    row["agent_status"] = rng.choice(["working", "done", "idle", "blocked"])
                    row["sequence"] = step
                elif event == 4:
                    sim.counts[tid] = dict(running=step % 2, waiting=0, done=step, failed=0)
                elif event == 5:
                    sim.summaries[tid] = dict(feed="ready", title=f"leaf {step}")
                elif event == 6:
                    row["revision"] = step
                elif event == 7:
                    box.process_cache[tid] = (0, step % 2 == 0)
                elif event == 8:
                    # No callback. A permission or binding disappears during
                    # another pane's snapshot, while this one stays quiet.
                    other = next((p for t, p in sim.rows.items() if t != tid), row)
                    other["revision"] = step
                    if step % 2:
                        sim.backends[tid].can = frozenset()
                    else:
                        sim.backends[tid].conversation = "withdrawn"
                else:
                    backend = sim.backends[tid]
                    if event == 9:
                        backend.requests = {"review": replace(ASK, turn=str(step))}
                    elif event == 10:
                        session = box.sessions.panes[tid]
                        if session.view:
                            session.settled(session.view)
                        backend.requests = {}
                    else:
                        backend.state = rng.choice(["idle", "working"])
                        backend.turn = str(step) if backend.state == "working" else None
                    box.sessions.changed("claude", tid)
                sim.apply({f"p{step % 6}"})
                box.publish()
                result.append((json.dumps(box.last, sort_keys=True), box.rev, len(sim.messages),
                               {t: s.has("send") for t, s in box.sessions.panes.items()}))
        return result

    async def test_single_revision(self):
        sim = Picture(15)
        sim.apply()
        sim.box.publish()
        sim.rows["term_7"]["revision"] = 2
        binds = []
        bind = sessions.Session.bind

        def watch(session, backend):
            binds.append(session.tid)
            bind(session, backend)

        with patch.object(sessions.Session, "bind", watch), patch.object(sim.box, "card", wraps=sim.box.card) as card:
            sim.apply()
            sim.box.publish()
            self.assertEqual([c.args[0] for c in card.call_args_list], ["term_7"])
            self.assertEqual(binds, ["term_7"])
            self.assertEqual(len(sim.messages), 1)
            self.assertEqual(sim.box.panes["term_7"]["revision"], 2)

    async def test_quiet_claim_revoked_with_other_revision(self):
        sim = Picture(3)
        sim.apply()
        sim.box.publish()
        sim.backends["term_1"].can = frozenset()
        sim.backends["term_2"].conversation = "different"
        sim.rows["term_0"]["revision"] = 2
        sim.apply()
        for tid in ("term_1", "term_2"):
            self.assertIs(sim.box.sessions.panes[tid].driver, sessions.SCREEN)

    async def test_quiet_queue_changed_with_other_revision(self):
        sim = Picture(2)
        sim.apply()
        backend = sim.backends["term_1"]
        backend.queued = (Queued("queued", "next"),)
        backend.echoes = {"quiet_echo": "message"}
        sim.rows["term_0"]["revision"] = 2
        sim.apply()
        session = sim.box.sessions.panes["term_1"]
        self.assertEqual(session.queued, backend.queued)
        self.assertEqual(session.echoes.get("message"), "quiet_echo")

    async def test_answer_hold_does_not_replace_cached_result(self):
        sim = Picture(2)
        sim.apply()
        tid = "term_0"
        sim.backends[tid].requests = {"review": ASK}
        with patch.object(arbiter, "claimed", return_value=False):
            sim.box.sessions.changed("claude", tid)
        sim.box.publish()
        first = sim.box.last["sessions"][0]
        sim.worker.acting = [SimpleNamespace(tid=tid, answering_question=True, serial=1,
                                            data=dict(prompt=first["prompt"]["id"]))]
        sim.backends[tid].requests = {}
        sim.box.sessions.changed("claude", tid)
        sim.rows["term_1"]["user_title"] = "updated"
        sim.apply()
        sim.box.publish()
        self.assertEqual(sim.box.last["sessions"][0], first)
        self.assertEqual(sim.box.last["sessions"][1]["title"], "updated")
        sim.worker.acting = []
        sim.box.publish()
        self.assertNotIn("prompt", sim.box.last["sessions"][0])

    async def test_every_picture(self):
        for seed in (349, 2017, 4099):
            expected = self.replay(seed, True)
            for step, (before, after) in enumerate(zip(expected, self.replay(seed, False)), 1):
                self.assertEqual(before, after, (seed, step))


class Pace(unittest.TestCase):
    def test_workers_are_looked_for_where_one_can_begin(self):
        now = [100.0]
        with patch("crews.time.monotonic", lambda: now[0]):
            pool = crews.Crews(SimpleNamespace(inbox=SimpleNamespace(states={})))
            self.addCleanup(pool.pool.shutdown)
            reader = crews.Reader(("claude", "one"))
            def pace(status="idle", owner=None):
                return pool.pace("term_a", dict(agent_status=status), reader, owner)
            self.assertEqual((pace(), pace(owner=1)), (2, .5))  # just seen, or the turn just ended
            now[0] += 7
            self.assertEqual((pace(), pace(owner=1)), (10, 2))
            self.assertEqual((pace("working"), pace("working", 1)), (2, .5))
            now[0] += 7
            reader.counts = dict(running=0, waiting=1, done=4, failed=0)
            self.assertEqual(pace(), 2)
            now[0] += 7
            reader.counts = dict(running=0, waiting=0, done=5, failed=0)
            self.assertEqual(pace(), 10)
            pool.worker.inbox.states["term_a"] = ("working", 1, None)
            self.assertEqual(pace(), 2)


if __name__ == "__main__":
    unittest.main()
