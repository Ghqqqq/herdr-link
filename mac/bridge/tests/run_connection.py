"""Refresh and publication on a live phone connection, with a simulated Mac."""
import asyncio
from collections import deque
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import run_worker
from inbox import Inbox
from worker import Worker
from wire import DOWN


class Refresh(unittest.TestCase):
    def test_a_burst_of_pulls_keeps_only_one_later_snapshot(self):
        with run_worker.fixture(panes={}) as (phone, server):
            phone.send("inbox.refresh", nonce="pull_one")
            phone.get("inbox", lambda m: m.get("nonce") == "pull_one")
            before = len(server.snapshot_at)
            for i in range(100):
                phone.send("inbox.refresh", nonce=f"pull_next_{i}")
            phone.get("inbox", lambda m: m.get("nonce") == "pull_next_99")
            self.assertEqual(len(server.snapshot_at), before + 1)
            self.assertGreaterEqual(server.snapshot_at[-1] - server.snapshot_at[-2], .9)

    def test_pull_has_its_own_snapshot_without_reopening_the_feed(self):
        with run_worker.fixture() as (phone, server):
            self.assertIn("inbox.refresh", phone.features)
            phone.send("feed.open", id=run_worker.TID)
            phone.get("feed.snapshot")
            before = len(server.snapshot_at)
            phone.send("inbox.refresh", nonce="pull_one")
            first = phone.get("inbox", lambda m: m.get("nonce") == "pull_one")
            self.assertFalse(first.get("stale"))
            self.assertGreater(len(server.snapshot_at), before)
            before = len(server.snapshot_at)
            phone.send("inbox.refresh", nonce="pull_two")
            again = phone.get("inbox", lambda m: m.get("nonce") == "pull_two")
            self.assertGreater(len(server.snapshot_at), before)
            self.assertEqual([c["id"] for c in first["sessions"]], [c["id"] for c in again["sessions"]])
            self.assertEqual(len([m for _, m in phone.received if m["type"] == "feed.snapshot"]), 1)
            self.assertFalse(server.effects)

    def test_in_flight_snapshot_and_a_new_connection_cannot_answer_for_a_pull(self):
        with run_worker.fixture() as (phone, server):
            server.hold_snapshot = True
            server.event()
            self.assertTrue(server.entered.wait(3))
            before = len(server.snapshot_at)
            phone.send("inbox.refresh", nonce="pull_old")
            phone.send("ping", t=1)
            phone.get("pong")
            server.hold_snapshot = False
            server.allow.set()
            phone.get("inbox", lambda m: m.get("nonce") == "pull_old")
            self.assertGreater(len(server.snapshot_at), before)
            server.entered.clear()
            server.allow.clear()
            server.hold_snapshot = True
            phone.send("inbox.refresh", nonce="pull_late")
            self.assertTrue(server.entered.wait(3))
            phone.send("conn.close")
            server.hold_snapshot = False
            server.allow.set()
            self.assertNotIn("nonce", phone.open())


class Publication(unittest.TestCase):
    def setUp(self):
        w = self.worker = Worker.__new__(Worker)
        w.conn = w.serial = 1
        w.acting = set()
        w.route = dict(route="direct", rtt=42)
        w.high, w.bulk = deque(), deque()
        w.queued = 0
        w.output = asyncio.Event()
        w.flow = lambda: None
        w.engines = SimpleNamespace(waiting={})
        box = w.inbox = Inbox(w)
        box.live.set()
        box.published_card = lambda tid, p, stale: dict(id=tid, prompt=dict(diff="x" * 32768))

    def test_oversize_repeats_and_shrinks_back_to_the_same_view(self):
        w = self.worker
        box = w.inbox
        box.panes = {"term_1": {}}
        box.publish()
        first = json.loads(w.high[-1][-1])
        box.pulled = "pull_one"
        box.panes = {f"term_{i}": {} for i in range(65)}
        box.publish()
        self.assertEqual(len(w.high), 2)
        stale = json.loads(w.high[-1][-1])
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["sessions"], [])
        self.assertNotIn("nonce", stale)
        self.assertLessEqual(len(w.high[-1][-1]), DOWN)
        self.assertGreater(stale["rev"], first["rev"])
        box.publish()
        self.assertEqual(len(w.high), 2)
        box.panes = {"term_1": {}}
        box.publish()
        self.assertEqual(len(w.high), 3)
        last = json.loads(w.high[-1][-1])
        self.assertEqual(last["sessions"], first["sessions"])
        self.assertFalse(last.get("stale"))
        self.assertEqual(last["nonce"], "pull_one")
        self.assertGreater(last["rev"], stale["rev"])
        box.publish()
        self.assertEqual(len(w.high), 3)

    def test_no_publication_is_remembered_when_enqueue_fails(self):
        box = self.worker.inbox
        self.worker.send = lambda message: False
        box.publish()
        self.assertEqual((box.last, box.rev, box.sent), (None, 0, 0))

    def test_a_queued_refresh_survives_a_newer_ordinary_view(self):
        w = self.worker
        w.send(dict(type="inbox", sessions=[], usage=[], nonce="pull_one", extra="x" * 300000))
        w.send(dict(type="inbox", sessions=[], usage=[]))
        self.assertEqual([json.loads(entry[-1]).get("nonce") for entry in w.high], ["pull_one", None])


if __name__ == "__main__":
    unittest.main()
