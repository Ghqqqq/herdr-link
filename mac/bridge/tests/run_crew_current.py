"""Close guards, current worker evidence and large synthetic crew trees."""
import asyncio
from contextlib import contextmanager, nullcontext
from datetime import date, timedelta
import errno
import os
from pathlib import Path
import resource
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import crew
import crew_codex
import crews
from crew_agy import AgyCrew, CodexCrew
from crew_live_rooms import Rooms
from feed import Roots
from run_crew import append, worker, write
from run_crew_agy import T, active, heartbeat, save
from run_crew_codex import event, rollout, spawn
import run_crew_live as fixtures
from run_feed import meta
from run_sessions import TID, pane
from run_worker import OTHER, crew_data, fixture
from screen import ScreenAction
from wire import Reject


class Closing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = pane(sid="orchard")
        inbox = SimpleNamespace(online=True, panes={TID: self.p}, commands={}, menus={}, process_cache={},
                                sessions=SimpleNamespace(panes={}), changed=asyncio.Event(),
                                check_recipient=lambda *args: None)
        self.w = SimpleNamespace(inbox=inbox, phone=True, serial=1, feeds=SimpleNamespace(active=None, page_version=1),
                                 io=AsyncMock(side_effect=Reject("gone")))
        self.w.crews = crews.Crews(self.w)
        self.addAsyncCleanup(self.w.crews.shutdown)
        self.reader = crews.Reader(crews.session_id(self.p))
        self.enterContext(patch("crews.roots", return_value=Roots([], [self.home], [], self.home)))
        self.enterContext(patch("arbiter.record", return_value=nullcontext()))
        self.enterContext(patch("herdr.resolve", return_value=self.p))
        self.enterContext(patch("herdr.inspect_dialog", return_value=(None, False, (), None)))
        self.enterContext(patch("herdr.confirm_recipient"))
        self.enterContext(patch("prompts.clear", return_value=True))

    async def close(self, working=False):
        op = ScreenAction(self.w, dict(type="close", id=TID, key="test", agent="codex",
                                       nonce="close_test", working=working))
        async def write(method, *, guard, **params):
            self.assertEqual(method, "pane.close")
            with guard():
                op.issued = True
        op.write = write
        try:
            await op.close(self.p)
        except Reject as exc:
            self.assertFalse(op.issued)
            return str(exc)
        self.assertTrue(op.issued)
        return "closed"

    async def poll(self):
        self.w.crews.cache[TID] = self.reader
        await self.w.crews.poll(TID, self.reader, None)

    async def test_never_read_failed_and_successfully_empty(self):
        with self.subTest("no reader"):
            self.assertEqual(await self.close(), "busy")
        self.w.crews.cache[TID] = self.reader
        with self.subTest("not read"):
            self.assertEqual(await self.close(), "busy")
        await self.poll()
        self.assertEqual(await self.close(), "closed")
        with patch.object(self.reader, "read", side_effect=OSError):
            await self.poll()
            self.assertEqual(await self.close(), "busy")
        await self.poll()
        self.assertEqual(await self.close(), "closed")

    async def test_partial_codex_rollout(self):
        rollout(self.home, "orchard", meta("orchard"))
        rollout(self.home, "leaf", spawn("leaf"), *([{}]*3000), event(1, "task_started"))
        with patch.object(crew_codex, "_LIMIT", 1024), patch.object(crew_codex, "_CATCH_UP", 4096):
            await self.poll()
            self.assertTrue(self.reader.catching_up)
            self.assertIsNone(self.reader.counts)
            self.assertEqual(await self.close(), "busy")
            self.assertEqual(await self.close(working=True), "closed")
            for _ in range(3):
                await self.poll()
            self.assertFalse(self.reader.catching_up)
            self.assertEqual(await self.close(), "at_work")

    async def test_known_rollout_cannot_be_read(self):
        path = rollout(self.home, "leaf", spawn("leaf"), event(1, "task_started"))
        await self.poll()
        append(path, event(2, "task_started"))
        with patch.object(crew._Files, "open", side_effect=OSError):
            await self.poll()
            self.assertEqual(await self.close(), "busy")
        await self.poll()
        self.assertEqual(await self.close(), "at_work")


class Current(unittest.TestCase):
    setUp = fixtures.TestLive.setUp
    job = fixtures.TestLive.job
    live = fixtures.TestLive.live

    def test_close_while_the_poll_is_pending(self):
        with fixture(crew_block="poll") as (phone, server):
            try:
                self.assertTrue(server.crew_entered.wait(2))
                phone.wait_card(OTHER, state="idle")
                phone.act("close", "rejected", "busy", id=OTHER, clean=True)
                self.assertIn(OTHER, server.panes)
            finally:
                server.crew_allow.set()

    def test_close_checks_for_work_since_last_idle_poll(self):
        with fixture() as (phone, server):
            phone.wait_card(OTHER, state="idle")
            phone.send("feed.open", id=OTHER)
            self.assertFalse(phone.get("crew")["workers"])
            server.crew = crew_data("running")
            phone.act("close", "rejected", "busy", id=OTHER, clean=True)
            self.assertIn(OTHER, server.panes)

    def test_only_confirmed_edits_in_live(self):
        self.job("editor", workspaceRoot="/garden", status="completed",
                 result=dict(changedFilesShared=True, touchedFiles=["foreign.py"]),
                 activity=[dict(type="fileChange", path="/garden/tree.py", added=3, removed=1),
                           dict(type="fileChange", path="failed.py", status="failed"),
                           dict(type="fileChange", path="started.py", lifecycle="started")],
                 completedItems=[dict(type="fileChange", paths=["tree.py", "leaf.py"]),
                                 dict(type="patch", status="applied", changes=[dict(path="bark.py", added=4),
                                                                               dict(path="hidden.py", role="system")]),
                                 dict(type="apply_patch", status="failed", path="miss.py"),
                                 dict(type="fileChange", role="developer", path="private.py")])
        self.job("viewer", request=dict(sandbox="read-only"), completedItems=[dict(type="patch", path="none.py")])
        snap = self.live().poll()
        self.assertEqual(worker(snap, "job-editor").get("files"),
                         [dict(path="tree.py", add=3, **{"del": 1}), dict(path="leaf.py"), dict(path="bark.py", add=4)])
        self.assertFalse(worker(snap, "job-viewer").get("files"))

    def test_continued_plugin_does_not_restore_failed_edits(self):
        job = dict(active(status="completed"), turnCount=2, completedAt=T+3000,
                   activity=[dict(type="continued", turnNumber=2, ts=T+1),
                             dict(type="file_change", path="ok.py", added=2, ts=T+2),
                             dict(type="file_change", path="failed.py", status="failed", ts=T+3)])
        save(self.folder, job)
        row, = self.live("agy").poll()["workers"]
        self.assertEqual(row["files"], [dict(path="ok.py", add=2)])

    def test_failed_followup_keeps_previous_success_only_in_log(self):
        self.job("first", status="completed", threadId="tree", completedAt=T+1, result=dict(summary="First."))
        self.job("second", status="failed", threadId="tree", createdAt=T+2, completedAt=T+3, followUpOf="first")
        live = self.live()
        snap = live.poll()
        for name, roster in (("phone", live.reader._last), ("live", snap)):
            with self.subTest(name):
                row = worker(roster, "job-first")
                self.assertEqual((row["state"], row["round"]), ("failed", 2))
                self.assertNotIn("summary", row)
        self.assertIsNone(live.reader.detail("job-first")["report"])
        self.assertEqual([(r["round"], r["text"]) for r in live.log("job-first")["entries"]
                          if r["kind"] == "report"], [(1, "First.")])

    def test_plugin_current_item_and_question(self):
        for reader_type, folder, host in ((AgyCrew, self.folder, "antigravity"),
                                          (CodexCrew, self.codex / "plugin_data/codex-fugato", "codex")):
            with self.subTest(host):
                reader = reader_type("orchard", self.roots)
                self.addCleanup(reader.close)
                run = dict(active(), host=host, backend="claude",
                           currentItem=dict(type="command_start", command="make check", ts=T+7000))
                queued = dict(run, id="later", status="queued")
                hidden = dict(run, id="hidden", activity=[], currentItem=dict(run["currentItem"], role="system"))
                ask = dict(active("ask", status="needs_answer"), host=host, backend="claude")
                save(folder, run, queued, hidden, ask)
                heartbeat(folder, run)
                snap = reader.poll()
                row = worker(snap, "job-pear")
                self.assertEqual((row.get("activity"), row.get("activityAt"), row.get("movedAt")),
                                 ("运行 make", T+7000, T//1000+7))
                self.assertEqual(worker(snap, "job-later")["activity"], "排队中")
                self.assertNotIn("movedAt", worker(snap, "job-later"))
                self.assertNotIn("activity", worker(snap, "job-hidden"))
                self.assertEqual(worker(snap, "job-ask").get("asking"),
                                 dict(at=T+3000, expiresAt=T+600000, options=["Pear", "Apple"]))
                with patch("crew_agy._gone", return_value=True):
                    stopped = worker(reader.poll(), "job-ask")
                    self.assertEqual(stopped["state"], "stopped")
                    self.assertNotIn("asking", stopped)
                with patch("crew_agy.time.time_ns", return_value=(T+600000)*10**6):
                    expired = worker(reader.poll(), "job-ask")
                    self.assertEqual(expired["state"], "running")
                    self.assertNotIn("question", expired)
                    self.assertNotIn("asking", expired)

    def test_sixteen_growing_claude_transcripts(self):
        folder = self.cc / "projects/x/orchard/subagents"
        paths = []
        def row(n):
            return dict(type="assistant", timestamp=T+n, message=dict(content=f"step {n}"))
        for i in range(16):
            write(folder / f"agent-w{i}.meta.json", dict(agentType="Explore", name=f"w{i}"))
            paths.append(folder / f"agent-w{i}.jsonl")
            append(paths[-1], *(row(n) for n in range(200)))
        live = self.live()
        self.assertEqual(len(live.poll()["workers"]), 16)
        decoded, decode = 0, crew._decode
        def count(data):
            nonlocal decoded
            decoded += 1
            return decode(data)
        for path in paths:
            append(path, row(5000))
        with patch.object(crew, "_decode", count):
            start = time.process_time_ns()
            snap = live.poll()
            cpu = (time.process_time_ns() - start) / 1e6
        print(f"16 growing Claude transcripts: {decoded} rows decoded, {cpu:.3f} ms CPU")
        self.assertEqual([w.get("activity") for w in snap["workers"]], ["step 5000"]*16)
        self.assertLessEqual(decoded, 32)  # one roster and at most one expanded read per append
        self.assertLessEqual(len(live._history), 8)
        paths[-1].write_bytes(b"")
        append(paths[-1], row(6000))
        self.assertEqual([e["text"] for e in live.log("w15")["entries"]], ["step 6000"])


@contextmanager
def directories():
    # Simulate a process with 256 descriptors left, without changing its limits.
    opened, peak = set(), [0]
    original_open, original_close = os.open, os.close
    def tracked(path, flags, **kwargs):
        if len(opened) >= 256:
            raise OSError(errno.EMFILE, "too many open directories")
        fd = original_open(path, flags, **kwargs)
        if flags & os.O_DIRECTORY:
            opened.add(fd)
            peak[0] = max(peak[0], len(opened))
        return fd
    def release(fd):
        opened.discard(fd)
        original_close(fd)
    with patch.object(os, "open", tracked), patch.object(os, "close", release):
        yield peak
    assert not opened


class Archives(unittest.TestCase):
    setUp = fixtures.TestLive.setUp
    live = fixtures.TestLive.live

    def test_archived_rooms(self):
        for i in range(300):
            ident = f"rt-{i:03}"
            write(self.duet / "roundtables" / ident / "room.json", dict(roomId=ident, members=[], status="open",
                  sessionId="orchard" if i == 299 else "other"))
        store = Rooms(self.duet, "claude", "orchard")
        for _ in range(2):
            with directories() as peak:
                seen = store.poll()
            print(f"300 rooms: peak {peak[0]} directory handles, visible {list(seen)}")
            self.assertEqual(list(seen), ["rt-299"])
            self.assertLessEqual(peak[0], 4)

    def test_archived_dates(self):
        for i in range(300):
            sid = f"leaf{i}"
            day = (date(2030, 1, 1) + timedelta(days=i)).strftime("%Y/%m/%d")
            rollout(self.codex, sid, spawn(sid), event(1, "task_started"),
                    event(2, "agent_message", phase="commentary", message="Checking."), day=day)
        live = self.live("codex")
        with directories() as peak:
            rows = live.poll()["workers"]
        soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        print(f"300 dates: soft limit {soft}, peak {peak[0]} directory handles, missing {300-len(rows)}")
        self.assertEqual(len(rows), 300)
        self.assertEqual({row.get("activity") for row in rows}, {"Checking."})
        self.assertLessEqual(peak[0], 8)

    def test_failed_date_listing_retries_without_parent_change(self):
        path = rollout(self.codex, "leaf", spawn("leaf"), event(1, "task_started"))
        reader = CodexCrew("orchard", self.roots)
        self.addCleanup(reader.close)
        original = crew._Files._dir
        def paused(files, directory):
            if directory == path.parent:
                raise OSError("temporarily unavailable")
            return original(files, directory)
        with patch.object(crew._Files, "_dir", paused):
            self.assertEqual(reader.poll()["workers"], [])
            self.assertTrue(reader.catching_up)
        reader.poll()
        self.assertFalse(reader.catching_up)
        self.assertEqual([w["id"] for w in reader.workers], ["leaf"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
