"""Synthetic archives only. Run with python3 -I -B run_crew_watching.py."""
import asyncio
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
import time
import tracemalloc
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import crew
import crew_agy
import crews
from feed import Roots
from run_crew import write, worker
from run_crew_agy import EMPTY, active, save
from run_crew_codex import activity, event, message, rollout, spawn
from run_feed import append, meta


class Watching(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.roots = Roots([], [self.home], [self.home], self.home)
        self.jobs = self.home / "state/east/jobs"
        self.index = self.home / "crew/orchard"

    def reader(self, sid="orchard", kind=crew.Crew):
        reader = kind(sid, self.roots, [self.home]) if kind is crew.Crew else kind(sid, self.roots)
        self.addCleanup(reader.close)
        return reader

    def job(self, ident, sid="orchard", **fields):
        path = self.jobs / (ident + ".json")
        write(path, dict(sessionId=sid, id=ident, status="completed", createdAt=1000) | fields)
        return path

    def indexed(self, size):
        write(self.index / "session.json", dict(v=1, sessionId="orchard", complete=True))
        for i in range(size):
            key = str(i)
            path = self.job(key, status="completed" if i else "running")
            row = dict(v=1, sessionId="orchard", jobId=key, name=key, backend="codex",
                       createdAt=1000, jobFile=str(path), state="done" if i else "running")
            row.update(dict(endedAt=1200 + i) if i else dict(expiresAt=2000))
            write(self.index / "jobs" / path.name, row)
        return self.reader()

    def test_one_running_reuses_finished_and_rechecks_private_files(self):
        reader = self.indexed(100)
        with (patch("crew.time.time_ns", return_value=1500_000_000),
              patch("crew._elapsed", return_value=1500) as now, patch("crew._gone", return_value=False)):
            reader.poll()
            self.assertEqual(reader.counts()["running"], 1)
            with patch.object(crew._Fugato, "_project", autospec=True, side_effect=crew._Fugato._project) as project:
                self.assertIsNone(reader.poll())
                self.assertEqual([call.args[-1].job.id for call in project.call_args_list], ["0"])
                # Progress updates on the running private file also skip finished jobs.
                self.job("0", status="running", activity=[dict(type="agentMessage", at=1550, text="Checking.")])
                msg = reader.poll()
                self.assertEqual(worker(msg, "job-0")["activity"], "Checking.")
                self.assertEqual([call.args[-1].job.id for call in project.call_args_list], ["0", "0"])
            result = self.jobs / "99.result.json"
            for text in ("first", "fixed"):
                write(result, dict(sessionId="orchard", jobId="99", summary=text))
                self.assertEqual(worker(reader.poll(), "job-99")["summary"], text)
            # Lease expiry, private renewal by an old writer, then private completion.
            now.return_value = 2000
            reader.poll()
            self.assertEqual(reader.counts()["running"], 0)
            self.job("0", status="running", pid=11, leaseExpiresAt=2400)
            self.assertEqual(worker(reader.poll(), "job-0")["state"], "running")
            # Adoption of the private file strips foreign private fields immediately.
            self.job("0", sid="other", status="running", pid=11, leaseExpiresAt=2400,
                     activity=[dict(type="agentMessage", at=2010, text="PRIVATE_FOREIGN")])
            msg = reader.poll()
            self.assertEqual(reader.counts()["running"], 0)
            self.assertEqual(worker(dict(workers=reader.workers), "job-0")["state"], "stopped")
            self.assertNotIn("PRIVATE_FOREIGN", json.dumps((msg, reader.workers)))
            self.job("0", completedAt=2050)
            reader.poll()
            self.assertEqual(reader.counts()["done"], 100)

    def test_3000_indexed_jobs_cpu_and_archived_correction(self):
        # Create job 10's sidecar first so it is genuinely archived (not in recent[:60]).
        archived_result = self.jobs / "10.result.json"
        write(archived_result, dict(sessionId="orchard", jobId="10", summary="old"))
        reader = self.indexed(3000)
        write(self.index / "jobs/0.json", dict(
            v=1, sessionId="orchard", jobId="0", name="0", backend="codex",
            createdAt=1000, jobFile=str(self.jobs / "0.json"), state="running", expiresAt=500_000))
        with (patch("crew.time.time_ns", return_value=1500_000_000),
              patch("crew._elapsed", return_value=1500) as now, patch("crew._gone", return_value=False)):
            reader.poll()
            store = reader._stores[0]
            self.assertIsNotNone(store.validated)
            self.assertIn(archived_result, {check[0] for _, check in store.validated[0][1]})
            # Measure warm poll CPU without reuse (pre-fix baseline) vs with reuse.
            before_ms = []
            with patch.object(crew._IndexFiles, "checks", return_value=None):
                for _ in range(5):
                    store.validated = None
                    t0 = time.process_time_ns()
                    reader.poll()
                    before_ms.append((time.process_time_ns() - t0) / 1e6)
            store.validated = None
            reader.poll()
            after_ms = []
            with patch.object(crew._Fugato, "_project", autospec=True, side_effect=crew._Fugato._project) as project:
                for step in range(15):
                    # Polls between complete passes (< 10 s) check only 128 older files.
                    now.return_value = 1500 + step * 500
                    t0 = time.process_time_ns()
                    self.assertIsNone(reader.poll())
                    after_ms.append((time.process_time_ns() - t0) / 1e6)
                self.assertEqual(len(project.call_args_list), 15)
                self.assertTrue(all(c.args[-1].job.id == "0" for c in project.call_args_list))
            print(f"3000 indexed + 1 running median CPU: before {median(before_ms):.3f} ms, after {median(after_ms):.3f} ms")
            self.assertLess(median(after_ms), median(before_ms) / 10)
            # In-place correction on an archived finished sidecar with preserved mtime
            # is seen on the next complete pass (at _RECHECK = 10 s).
            st = archived_result.stat()
            write(archived_result, dict(sessionId="orchard", jobId="10", summary="corrected"))
            os.utime(archived_result, ns=(st.st_atime_ns, st.st_mtime_ns))
            now.return_value = 11500
            reader.poll()
            self.assertEqual(store.jobs["10"].outcome.summary, "corrected")

    def test_foreign_archive_rotation_bounds_and_live_job(self):
        # Criterion 2 bound: <= 128 archived files checked per warm poll between
        # complete passes, at most one complete pass per 10 s (_RECHECK), and an
        # old-job change seen within <= 20 s even at the slowest (10 s) poll.
        paths = {self.job(str(i), "outside") for i in range(6000)}
        self.job("live", status="running", pid=11, leaseExpiresAt=60000)
        readers = [self.reader(sid) for sid in ("orchard", "other", "cedar", "oak", "pine")]

        def batch():
            inventory = crew.Crew.Inventory({"orchard", "other", "cedar", "oak", "pine"})
            for reader in readers:
                reader.poll(inventory)

        with (patch("crew.time.time_ns", return_value=1000_000_000),
              patch("crew._elapsed", return_value=1000) as now, patch("crew._gone", return_value=False)):
            batch()
            self.assertEqual(readers[0].counts()["running"], 1)
            discovery = readers[0]._stores[0].discovery
            # Between complete passes (< 8 s), every warm poll checks at most 128 archived files.
            checked = set()
            for elapsed in (1500, 5000, 8999):
                now.return_value = elapsed
                with patch("crew._stamp", wraps=crew._stamp) as stamp:
                    batch()
                    hits = {c.args[0] for c in stamp.call_args_list if c.args[0] in paths}
                    self.assertLessEqual(len(hits), 128)
                    checked.update(hits)
            # At +8 s, one complete pass runs; polls in the next 8 s stay <= 128.
            now.return_value = 9000
            with patch("crew._stamp", wraps=crew._stamp) as stamp:
                batch()
                self.assertEqual(sum(c.args[0] in paths for c in stamp.call_args_list), 6000)
            now.return_value = 14000
            with patch("crew._stamp", wraps=crew._stamp) as stamp:
                batch()
                self.assertLessEqual(sum(c.args[0] in paths for c in stamp.call_args_list), 128)
            # In-place adoption with preserved mtime right after the pass at 9000;
            # worst-case 10 s slow polling (16999 then 26999 -> <= 20 s) still sees it.
            old = next(iter(paths - checked))
            st = old.stat()
            self.job(old.stem, "other")
            os.utime(old, ns=(st.st_atime_ns, st.st_mtime_ns))
            # Running job completion is seen immediately on the next poll.
            self.job("live", completedAt=14500)
            now.return_value = 14500
            batch()
            self.assertEqual(readers[0].counts()["done"], 1)
            # Even with worst-case 10 s polling missing the 8 s mark by 1 ms (16999),
            # the next 10 s poll at 26999 (< 20 s after the change at 14000) sees it.
            now.return_value = 16999
            with patch("crew._stamp", wraps=crew._stamp) as stamp:
                batch()
                self.assertLessEqual(sum(c.args[0] in paths for c in stamp.call_args_list), 128)
            now.return_value = 26999
            batch()
            self.assertEqual(readers[1].counts()["done"], 1)
            self.assertEqual(readers[1].workers[0]["id"], "job-" + old.stem)
            self.job(old.stem, "outside")
            self.assertEqual(readers[1].detail("job-" + old.stem), EMPTY)
            # Opening the previous owner's conversation must not wait for a sweep.
            outsider = self.reader("outside")
            outsider.poll(crew.Crew.Inventory({"outside"}))
            self.assertEqual(outsider.counts()["done"], 6000)
            # Even after the archive was opened before, warm batches between passes stay <= 128.
            now.return_value = 31000
            with patch("crew._stamp", wraps=crew._stamp) as stamp:
                batch()
                self.assertLessEqual(sum(c.args[0] in paths for c in stamp.call_args_list), 128)
            self.job(old.stem, "orchard")
            now.return_value = 35000
            batch()
            self.assertEqual(readers[0].counts()["done"], 2)
            self.jobs.rename(self.home / "retired")
            batch()
            self.assertFalse(discovery.archive)
            self.assertFalse(discovery.candidates)

    def test_changes_between_staggered_readers(self):
        for i in range(400):
            self.job(f"bg{i}", "outside")
        other_job = self.job("mine", "other", status="completed", completedAt=1200)
        fast = self.reader("orchard")
        slow = self.reader("other")
        with (patch("crew.time.time_ns", return_value=1000_000_000),
              patch("crew._elapsed", return_value=1000) as now, patch("crew._gone", return_value=False)):
            inv = crew.Crew.Inventory({"orchard", "other"})
            fast.poll(inv)
            slow.poll(inv)
            self.assertEqual(slow.counts()["done"], 1)
            # 1. A new sidecar arrives while fast polls first (consuming dir inventory).
            sidecar = other_job.with_suffix(".result.json")
            write(sidecar, dict(sessionId="other", jobId="mine", summary="arrived"))
            fast.poll(crew.Crew.Inventory({"orchard"}))
            slow.poll(crew.Crew.Inventory({"other"}))
            self.assertEqual(slow.workers[0]["summary"], "arrived")
            # 2. The sidecar is corrected in-place with preserved mtime while fast polls first.
            st = sidecar.stat()
            write(sidecar, dict(sessionId="other", jobId="mine", summary="corrected"))
            os.utime(sidecar, ns=(st.st_atime_ns, st.st_mtime_ns))
            now.return_value = 11000
            fast.poll(crew.Crew.Inventory({"orchard"}))
            slow.poll(crew.Crew.Inventory({"other"}))
            self.assertEqual(slow.workers[0]["summary"], "corrected")
            # 3. Atomic replacement of slow's job while fast polls first.
            tmp = other_job.with_suffix(".tmp")
            write(tmp, dict(sessionId="other", id="mine", status="running", createdAt=1000,
                            pid=11, leaseExpiresAt=60000))
            tmp.replace(other_job)
            now.return_value = 21000
            fast.poll(crew.Crew.Inventory({"orchard"}))
            slow.poll(crew.Crew.Inventory({"other"}))
            self.assertEqual(slow.counts()["running"], 1)

    def test_one_plugin_index_per_generation_and_current_owner(self):
        for kind, plugin in ((crew_agy.CodexCrew, "codex-fugato"), (crew_agy.AgyCrew, "anti-fugato")):
            folder = self.home / "plugin_data" / plugin
            readers = [self.reader(str(i), kind) for i in range(5)]
            job = active("leaf", "0", "completed")
            job["summary"] = "first"
            if kind == crew_agy.CodexCrew:
                job.update(host="codex", backend="claude")
            save(folder, job)
            original, reads = crew._Files.json, []

            def read(files, path, *args):
                if path.name == "index.json":
                    reads.append(path)
                return original(files, path, *args)

            with patch.object(crew._Files, "json", read):
                for reader in readers:
                    reader.poll()
                self.assertEqual(len(reads), 1)
                self.assertEqual(readers[0].detail("job-leaf")["report"]["summary"], "first")
                # Adoption in the private file before index.json updates still blocks detail.
                adopted = dict(job, conversation=dict(id="1", rootId="1"), conversationRoots=["1"], summary="fixed")
                write(folder / "jobs/leaf.json", adopted)
                self.assertEqual(readers[0].detail("job-leaf"), EMPTY)
                before = (folder / "index.json").stat()
                save(folder, adopted)
                os.utime(folder / "index.json", ns=(before.st_atime_ns, before.st_mtime_ns))
                self.assertEqual(readers[0].detail("job-leaf"), EMPTY)
                for reader in readers:
                    reader.poll()
                self.assertEqual(len(reads), 2)
                self.assertEqual([r.counts()["done"] for r in readers], [0, 1, 0, 0, 0])
                self.assertEqual(readers[1].detail("job-leaf")["report"]["summary"], "fixed")
                self.assertEqual(len(reads), 2)

    def test_large_rollout_growth_discovery_detail_truncation_and_rewrite(self):
        host = rollout(self.home, "orchard", meta("orchard"))
        path = rollout(self.home, "leaf", spawn("leaf"), event(1, "task_started"),
                       message(2, "started", "commentary"))
        path_bytes = 256 * 1024 * 1024
        with path.open("ab") as stream:
            stream.truncate(path_bytes - 1024)
        append(path, b"\n")
        reader = self.reader(kind=crew_agy.CodexCrew)
        self.assertEqual(worker(reader.poll(), "leaf")["activity"], "started")
        # Grow past 256 MiB: worker stays visible and parent activity stays working.
        append(path, b"x" * 2048 + b"\n", message(3, "growing", "commentary"))
        self.assertEqual(worker(reader.poll(), "leaf")["activity"], "growing")
        self.assertEqual(crews.activity(reader.counts()), "1 个 worker 在跑")
        # Cold discovery + detail once caught up, with bounded memory.
        cold = self.reader(kind=crew_agy.CodexCrew)
        tracemalloc.start()
        try:
            cold.poll()
            self.assertEqual(cold.counts()["running"], 0)
            self.assertTrue(cold.catching_up)
            for _ in range(40):
                if not cold.catching_up:
                    break
                cold.poll()
            self.assertEqual(cold.counts()["running"], 1)
            self.assertEqual(cold.workers[0]["activity"], "growing")
            self.assertFalse(cold.catching_up)
            detail = cold.detail("leaf")
            self.assertEqual([e["text"] for e in detail["log"]], ["started", "growing"])
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 16 * 1024 * 1024)
        # Completion past 256 MiB.
        append(path, message(4, "done report"), event(4, "task_complete"))
        self.assertEqual(worker(cold.poll(), "leaf")["state"], "done")
        self.assertEqual(cold.detail("leaf")["report"]["summary"], "done report")
        # Truncate while catching up on a fresh reader to a smaller valid rollout.
        trunc = self.reader(kind=crew_agy.CodexCrew)
        trunc.poll()
        self.assertTrue(trunc.catching_up)
        rollout(self.home, "leaf", spawn("leaf"), event(5, "turn_aborted"))
        self.assertEqual(worker(trunc.poll(), "leaf")["state"], "stopped")
        self.assertFalse(trunc.catching_up)
        self.assertEqual(worker(cold.poll(), "leaf")["state"], "stopped")
        # Truncate in-place to 0 bytes: disappears cleanly without crashing.
        with path.open("wb") as stream:
            stream.truncate(0)
        self.assertEqual(cold.detail("leaf"), EMPTY)
        cold.poll()
        self.assertFalse(cold.workers)
        # Replace with a rollout owned by a different parent.
        rollout(self.home, "leaf", spawn("leaf", "another"), event(6, "task_started"))
        self.assertEqual(cold.detail("leaf"), EMPTY)
        cold.poll()
        self.assertFalse(cold.workers)
        # A host rollout growing past 256 MiB keeps discovering children immediately,
        # and cold discovery catches up over bounded polls.
        with host.open("ab") as stream:
            stream.truncate(path_bytes - 1024)
        append(host, b"\n")
        reader.poll()
        append(host, b"x" * 2048 + b"\n", activity(7, "sprout"))
        self.assertEqual(worker(reader.poll(), "sprout")["state"], "running")
        cold_host = self.reader(kind=crew_agy.CodexCrew)
        cold_host.poll()
        self.assertTrue(cold_host.catching_up)
        for _ in range(40):
            if not cold_host.catching_up:
                break
            cold_host.poll()
        self.assertFalse(cold_host.catching_up)
        self.assertEqual(worker(dict(workers=cold_host.workers), "sprout")["state"], "running")

    def test_crews_pacing_and_shared_active_inventory(self):
        inbox = SimpleNamespace(online=True, panes={}, states={}, changed=asyncio.Event())
        feeds = SimpleNamespace(active=None, opened=asyncio.Event(), cache={}, page_version=1)
        worker_stub = SimpleNamespace(serial=1, conn=object(), phone=True, inbox=inbox, feeds=feeds,
                                      send=lambda *a, **kw: True)
        mgr = crews.Crews(worker_stub)
        self.addCleanup(mgr.pool.shutdown, False)

        # Quiet reader stays at 0.5 s while catching up, returns to 10 s / 2 s after.
        r = crews.Reader(("codex", "orchard"))
        r.busy = time.monotonic() - 20
        r.catching_up = False
        self.assertEqual(mgr.pace("t1", {}, r, None), 10)
        r.catching_up = True
        self.assertEqual(mgr.pace("t1", {}, r, None), .5)
        self.assertEqual(mgr.pace("t1", {}, r, object()), .5)

        # Verify watch() includes already-active background Claude readers in Inventory.
        seen_sids = []

        async def fake_poll(tid, reader, owner, inventory=None):
            if inventory is not None:
                seen_sids.append(set(inventory.sids))
            reader.checked = time.monotonic()
            inbox.online = False
            mgr.refresh.set()

        r_fast = crews.Reader(("claude", "orchard"))
        r_fast.checked = time.monotonic() - 5
        r_slow = crews.Reader(("claude", "other"))
        r_slow.checked = time.monotonic()
        r_slow.busy = time.monotonic() - 20
        mgr.cache = {"t1": r_fast, "t2": r_slow}
        inbox.panes = {
            "t1": dict(terminal_id="t1", kind="claude", agent_session=dict(kind="id", value="orchard")),
            "t2": dict(terminal_id="t2", kind="claude", agent_session=dict(kind="id", value="other")),
        }

        async def run_once():
            with patch.object(mgr, "poll", fake_poll):
                task = asyncio.create_task(mgr.watch())
                await asyncio.sleep(0.05)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        asyncio.run(run_once())
        self.assertEqual(seen_sids, [{"orchard", "other"}])

    def test_archived_change_within_20s_with_slow_polls(self):
        # Finding 7: archived change must be seen within <= 20 s even when polls take time.
        for label, indexed in (("indexed", True), ("discovery", False)):
            with self.subTest(mode=label):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                home = Path(tmp.name)
                roots = Roots([], [home], [home], home)
                jobs = home / "state/east/jobs"
                index = home / "crew/orchard"
                if indexed:
                    write(index / "session.json", dict(v=1, sessionId="orchard", complete=True))
                    for i in range(600):
                        key = str(i)
                        path = jobs / (key + ".json")
                        write(path, dict(sessionId="orchard", id=key, status="completed", createdAt=1000))
                        write(jobs / (key + ".result.json"), dict(sessionId="orchard", jobId=key, summary="old"))
                        write(index / "jobs" / path.name, dict(
                            v=1, sessionId="orchard", jobId=key, name=key, backend="codex",
                            createdAt=1000, jobFile=str(path), state="done", endedAt=1200 + i))
                else:
                    for i in range(300):
                        key = str(i)
                        write(jobs / (key + ".json"), dict(sessionId="orchard", id=key, status="completed", createdAt=1000))
                        write(jobs / (key + ".result.json"), dict(sessionId="orchard", jobId=key, summary="old"))

                clock = [100.0]
                inbox = SimpleNamespace(online=True, panes={}, states={}, changed=asyncio.Event())
                feeds = SimpleNamespace(active=None, opened=asyncio.Event(), cache={}, page_version=1)
                worker_stub = SimpleNamespace(serial=1, conn=object(), phone=True, inbox=inbox, feeds=feeds,
                                              send=lambda *a, **kw: True)
                mgr = crews.Crews(worker_stub)
                self.addCleanup(mgr.pool.shutdown, False)
                handle = crew.Crew("orchard", roots, [home])
                self.addCleanup(handle.close)
                reader = crews.Reader(("claude", "orchard"))
                reader.handle = handle
                orig_read = reader.read

                def slow_read(inventory=None):
                    res = orig_read(inventory)
                    clock[0] += 0.25
                    return res

                reader.read = slow_read
                pane = dict(terminal_id="t1", pane_id="p1", kind="claude", unsupported=False, project="/p",
                            agent_session=dict(kind="id", value="orchard"))
                inbox.panes = {"t1": pane}

                async def run_sim():
                    with (patch("crews.time.monotonic", side_effect=lambda: clock[0]),
                          patch("crew._elapsed", side_effect=lambda: int(clock[0] * 1000)),
                          patch("crew.time.time_ns", side_effect=lambda: int(clock[0] * 1_000_000_000)),
                          patch("crew._gone", return_value=False)):
                        # Initial full pass at t=100.000 (takes 0.25 s).
                        await mgr.poll("t1", reader, None, crew.Crew.Inventory({"orchard"}))
                        self.assertEqual(reader.checked, 100.0)
                        store = handle._stores[0]
                        if indexed:
                            target = next(c[0] for _, c in reversed(store.validated[0][1])
                                          if c[0].name.endswith(".result.json"))
                            key = target.name[:-12]
                        else:
                            job_path = list(store.discovery.archive)[-1][1]
                            key = job_path.stem
                            target = job_path.with_suffix(".result.json")
                        # Archived sidecar corrected in-place with preserved mtime at t=100.251.
                        st = target.stat()
                        write(target, dict(sessionId="orchard", jobId=key, summary="corrected"))
                        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
                        # Session turned quiet so a poll runs just before the old 10 s mark.
                        reader.busy = 103.5
                        clock[0] = 109.95
                        await mgr.poll("t1", reader, None, crew.Crew.Inventory({"orchard"}))
                        self.assertEqual(reader.checked, 109.95)
                        period = mgr.pace("t1", pane, reader, None)
                        self.assertEqual(period, 10)
                        # If not already seen at 109.95, the next due poll must still land <= 120.0 s.
                        if store.jobs[key].outcome.summary != "corrected":
                            clock[0] = reader.checked + period
                            self.assertLessEqual(clock[0] - 100.0, 20.0)
                            await mgr.poll("t1", reader, None, crew.Crew.Inventory({"orchard"}))
                        self.assertEqual(store.jobs[key].outcome.summary, "corrected")
                        self.assertLessEqual(clock[0] - 100.0, 20.0)
                        # Also check worst-case miss 1 ms before current _RECHECK.
                        base = clock[0] - 0.25
                        if indexed:
                            target = next(c[0] for _, c in reversed(store.validated[0][1])
                                          if c[0].name.endswith(".result.json"))
                            key = target.name[:-12]
                        else:
                            job_path = list(store.discovery.archive)[-1][1]
                            key = job_path.stem
                            target = job_path.with_suffix(".result.json")
                        st = target.stat()
                        write(target, dict(sessionId="orchard", jobId=key, summary="corrected2"))
                        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
                        clock[0] = base + crew._RECHECK / 1000.0 - 0.001
                        reader.busy = clock[0] - 20
                        await mgr.poll("t1", reader, None, crew.Crew.Inventory({"orchard"}))
                        self.assertEqual(reader.checked, base + crew._RECHECK / 1000.0 - 0.001)
                        clock[0] = reader.checked + mgr.pace("t1", pane, reader, None)
                        await mgr.poll("t1", reader, None, crew.Crew.Inventory({"orchard"}))
                        self.assertEqual(store.jobs[key].outcome.summary, "corrected2")
                        self.assertLessEqual(clock[0] - base, 20.0)

                asyncio.run(run_sim())

    def test_a_slow_read_does_not_follow_itself_without_a_pause(self):
        clock = [100.0]
        inbox = SimpleNamespace(online=True, panes={}, states={}, changed=asyncio.Event())
        feeds = SimpleNamespace(active=None, opened=asyncio.Event(), cache={}, page_version=1)
        mgr = crews.Crews(SimpleNamespace(serial=1, conn=object(), phone=True, inbox=inbox, feeds=feeds,
                                          send=lambda *a, **kw: True))
        self.addCleanup(mgr.pool.shutdown, False)
        reader = crews.Reader(("claude", "orchard"))

        def read(inventory=None):
            clock[0] += .9
            return None, None

        reader.read = read
        with patch("crews.time.monotonic", side_effect=lambda: clock[0]):
            asyncio.run(mgr.poll("t1", reader, None))
            self.assertGreater(reader.checked + .5, clock[0])

    def test_shared_discovery_wakes_background_claude_reader_without_extra_scan(self):
        # Finding 7 (two-session shared _Discovery): when an open session's scan
        # advances a shared folder for a quiet background session, wake the quiet
        # reader immediately with the same inventory (no second scan).
        paths = [self.job(f"bg{i}", "outside") for i in range(250)]
        self.job("a0", "orchard")
        self.job("b0", "other")
        clock = [100.0]
        inbox = SimpleNamespace(online=True, panes={}, states={}, changed=asyncio.Event())
        owner_token = {"id": "t1"}
        feeds = SimpleNamespace(active=owner_token, opened=asyncio.Event(), cache={}, page_version=1)
        feeds.opened.set()
        worker_stub = SimpleNamespace(serial=1, conn=object(), phone=True, inbox=inbox, feeds=feeds,
                                      send=lambda *a, **kw: True)
        mgr = crews.Crews(worker_stub)
        self.addCleanup(mgr.pool.shutdown, False)

        p1 = dict(terminal_id="t1", pane_id="p1", kind="claude", unsupported=False, project="/p",
                  agent_session=dict(kind="id", value="orchard"))
        p2 = dict(terminal_id="t2", pane_id="p2", kind="claude", unsupported=False, project="/p",
                  agent_session=dict(kind="id", value="other"))
        inbox.panes = {"t1": p1, "t2": p2}
        feeds.cache = {"t1": SimpleNamespace(source=crews.source(p1), card={"feed": "ready"})}

        r_fast = crews.Reader(("claude", "orchard"))
        r_fast.handle = self.reader("orchard")
        r_slow = crews.Reader(("claude", "other"))
        r_slow.handle = self.reader("other")
        mgr.cache = {"t1": r_fast, "t2": r_slow}

        async def run_scenario():
            with (patch("crews.time.monotonic", side_effect=lambda: clock[0]),
                  patch("crew._elapsed", side_effect=lambda: int(clock[0] * 1000)),
                  patch("crew.time.time_ns", side_effect=lambda: int(clock[0] * 1_000_000_000)),
                  patch("crew._gone", return_value=False)):
                # Initial scan at t=100.0 for both sessions.
                inv = crew.Crew.Inventory({"orchard", "other"})
                await mgr.poll("t1", r_fast, owner_token, inv)
                await mgr.poll("t2", r_slow, None, inv)
                self.assertEqual(r_slow.counts["done"], 1)
                r_slow.busy = 80.0  # quiet -> 10 s background period
                r_fast.busy = 100.0

                # Adopt an archived job from the tail of archive to "other" with preserved mtime.
                discovery = r_fast.handle._stores[0].discovery
                adopted = next(p for _, p in reversed(discovery.archive) if p.stem.startswith("bg"))
                st = adopted.stat()
                self.job(adopted.stem, "other")
                os.utime(adopted, ns=(st.st_atime_ns, st.st_mtime_ns))

                # At t=107.95, r_slow polls just before _RECHECK and misses; next due at 117.95.
                clock[0] = 107.95
                await mgr.poll("t2", r_slow, None, crew.Crew.Inventory({"orchard", "other"}))
                self.assertEqual(r_slow.counts["done"], 1)
                self.assertEqual(r_slow.checked, 107.95)
                inbox.changed.clear()

                # At t=110.05, only r_fast is due (r_slow is not due until 117.95).
                # One watch() pass scans once and immediately wakes r_slow.
                clock[0] = 110.05
                with patch.object(crew._Discovery, "scan", autospec=True,
                                  side_effect=crew._Discovery.scan) as scan:
                    orig_wait_for = asyncio.wait_for

                    async def stop_after_round(coro, timeout):
                        coro.close()
                        inbox.online = False
                        raise asyncio.CancelledError

                    with patch("crews.asyncio.wait_for", side_effect=stop_after_round):
                        try:
                            await mgr.watch()
                        except asyncio.CancelledError:
                            pass
                    self.assertEqual(scan.call_count, 1)
                self.assertEqual(r_slow.counts["done"], 2)
                self.assertTrue(inbox.changed.is_set())

                # When only r_fast's job updates, r_slow is not woken unnecessarily.
                inbox.online = True
                self.job("a0", "orchard", status="running", pid=11, leaseExpiresAt=200_000)
                clock[0] = 112.5
                polled = []
                orig_poll = mgr.poll

                async def track_poll(tid, reader, owner, inventory=None):
                    polled.append(tid)
                    return await orig_poll(tid, reader, owner, inventory)

                with patch.object(mgr, "poll", side_effect=track_poll):
                    with patch("crews.asyncio.wait_for", side_effect=stop_after_round):
                        try:
                            await mgr.watch()
                        except asyncio.CancelledError:
                            pass
                self.assertEqual(polled, ["t1"])

        asyncio.run(run_scenario())

    def test_background_codex_catch_up_pace_and_order(self):
        # Finding 8: background Codex rollout > 256 MiB catches up within 20 s
        # without making other readers wait for it.
        rollout(self.home, "orchard", meta("orchard"))
        path = rollout(self.home, "leaf", spawn("leaf"), event(1, "task_started"))
        with path.open("ab") as stream:
            stream.truncate(260 * 1024 * 1024 - 1024)
        append(path, b"\n", message(2, "finished"), event(2, "task_complete"))

        inbox = SimpleNamespace(online=True, panes={}, states={}, changed=asyncio.Event())
        feeds = SimpleNamespace(active=None, opened=asyncio.Event(), cache={}, page_version=1)
        worker_stub = SimpleNamespace(serial=1, conn=object(), phone=True, inbox=inbox, feeds=feeds,
                                      send=lambda *a, **kw: True)
        mgr = crews.Crews(worker_stub)
        self.addCleanup(mgr.pool.shutdown, False)

        reader = crews.Reader(("codex", "orchard"))
        reader.handle = self.reader(kind=crew_agy.CodexCrew)
        reader.busy = time.monotonic() - 20
        elapsed = 0.0
        for _ in range(40):
            reader.read()
            if not reader.catching_up:
                break
            elapsed += mgr.pace("t1", {}, reader, None)
        self.assertFalse(reader.catching_up)
        self.assertEqual(reader.handle.counts()["done"], 1)
        self.assertEqual(reader.handle.counts()["running"], 0)
        self.assertLess(elapsed, 20.0)

        # Other due readers must run ahead of a catching-up background reader.
        order = []

        async def fake_poll(tid, r, owner, inventory=None):
            order.append(tid)
            r.checked = time.monotonic()

        async def stop_after_round(coro, timeout):
            coro.close()
            raise asyncio.CancelledError

        owner_token = {"id": "m_open"}
        feeds.active = owner_token
        feeds.opened.set()
        p_codex = dict(terminal_id="a_codex", pane_id="p1", kind="codex", unsupported=False, project="/p",
                       agent_session=dict(kind="id", value="orchard"))
        p_open = dict(terminal_id="m_open", pane_id="p2", kind="claude", unsupported=False, project="/p",
                      agent_session=dict(kind="id", value="open"))
        p_bg = dict(terminal_id="z_claude", pane_id="p3", kind="claude", unsupported=False, project="/p",
                    agent_session=dict(kind="id", value="other"))
        inbox.panes = {"a_codex": p_codex, "m_open": p_open, "z_claude": p_bg}
        feeds.cache = {"m_open": SimpleNamespace(source=crews.source(p_open), card={"feed": "ready"})}
        r_codex = crews.Reader(("codex", "orchard"))
        r_codex.catching_up = True
        r_codex.checked = time.monotonic() - 5
        r_open = crews.Reader(("claude", "open"))
        r_open.checked = time.monotonic() - 5
        r_bg = crews.Reader(("claude", "other"))
        r_bg.checked = time.monotonic() - 20
        mgr.cache = {"a_codex": r_codex, "m_open": r_open, "z_claude": r_bg}

        async def run_order():
            with (patch.object(mgr, "poll", fake_poll),
                  patch("crews.asyncio.wait_for", side_effect=stop_after_round)):
                try:
                    await mgr.watch()
                except asyncio.CancelledError:
                    pass

        asyncio.run(run_order())
        self.assertEqual(order, ["m_open", "z_claude", "a_codex"])

    def test_torn_job_write_retries_next_poll_and_not_archived(self):
        # Finding 9: a job file read mid-write must not enter the archive and
        # must stay in active so the very next poll sees the finished write.
        for i in range(250):
            self.job(f"bg{i}", "outside")
        live = self.job("live", "orchard", status="running", pid=11, leaseExpiresAt=60000)
        reader = self.reader("orchard")

        def poll():
            return reader.poll(crew.Crew.Inventory({"orchard"}))

        with (patch("crew.time.time_ns", return_value=1000_000_000),
              patch("crew._elapsed", return_value=1000) as now, patch("crew._gone", return_value=False)):
            poll()
            self.assertEqual(reader.counts()["running"], 1)
            discovery = reader._stores[0].discovery
            folder = next(iter(discovery.folders.values()))

            # 1. Torn non-atomic write of a finished owned job.
            live.write_bytes(b'{"sessionId": "orchard", "id": "live", "status": "completed", "summary": "half')
            now.return_value = 1500
            poll()
            self.assertNotIn((folder, live), discovery.archive)
            self.assertIn(live, folder.active)
            # Write finishes before the very next poll (well below _RECHECK).
            self.job("live", "orchard", status="completed", completedAt=1600,
                     result=dict(summary="finished"))
            now.return_value = 2000
            poll()
            self.assertEqual(reader.counts()["done"], 1)
            self.assertEqual(worker(dict(workers=reader.workers), "job-live")["summary"], "finished")
            self.assertIn((folder, live), discovery.archive)

            # 2. Torn new job caught before sessionId is flushed.
            early = self.jobs / "early.json"
            early.write_bytes(b'{"id": "early", "status": "completed"')
            now.return_value = 2500
            poll()
            self.assertNotIn((folder, early), discovery.archive)
            self.assertIn(early, folder.active)
            self.job("early", "orchard", status="completed", completedAt=2600)
            now.return_value = 3000
            poll()
            self.assertEqual(reader.counts()["done"], 2)

            # Complete, finished and of no session at all: nothing to look at every time.
            write(self.jobs / "nobody.json", dict(id="nobody", status="completed", createdAt=1000))
            now.return_value = 3200
            poll()
            self.assertIn((folder, self.jobs / "nobody.json"), discovery.archive)
            self.assertNotIn(self.jobs / "nobody.json", folder.active)

            # 3. Torn foreign job is also kept out of archive until complete.
            half_foreign = self.jobs / "half_foreign.json"
            half_foreign.write_bytes(b'{"sessionId": "outside", "id": "half_foreign", "status": "completed", "x": "')
            now.return_value = 3500
            poll()
            self.assertNotIn((folder, half_foreign), discovery.archive)
            self.assertIn(half_foreign, folder.active)
            self.job("half_foreign", "outside", status="completed")
            now.return_value = 4000
            poll()
            self.assertIn((folder, half_foreign), discovery.archive)
            self.assertNotIn(half_foreign, folder.active)

    def test_reuse_invalidates_detail_without_resending_unchanged_card(self):
        # Finding 10 (part 1): _Fugato._reuse clears cached Crew._detail when a
        # running job's private file changes without altering card-level fields.
        reader = self.indexed(10)
        self.job("0", status="running", pid=11, leaseExpiresAt=5000,
                 activity=[dict(type="agentMessage", at=1500, text="Working.")],
                 result=dict(summary="In progress."),
                 commandExecutions=[dict(id="c1", command="pytest", exitCode=0)])
        with (patch("crew.time.time_ns", return_value=1500_000_000),
              patch("crew._elapsed", return_value=1500) as now, patch("crew._gone", return_value=False)):
            reader.poll()
            store = reader._stores[0]
            self.assertIsNotNone(store.validated)
            first = reader.detail("job-0")
            self.assertEqual([e["text"] for e in first["log"]], ["Working.", "In progress."])
            self.assertEqual(first["report"]["commands"], 1)

            # Private file adds detail-only history & command evidence while card stays identical.
            self.job("0", status="running", pid=11, leaseExpiresAt=5000,
                     activity=[dict(type="commandExecution", at=1450, command="ls", itemId="c2", exitCode=0),
                               dict(type="agentMessage", at=1500, text="Working.")],
                     questionHistory=[dict(id="q1", text="Continue?", askedAt=1460, answer="Yes", answeredAt=1470)],
                     result=dict(summary="In progress."),
                     commandExecutions=[dict(id="c1", command="pytest", exitCode=0),
                                        dict(id="c2", command="ls", exitCode=0)])
            now.return_value = 1600
            self.assertIsNone(reader.poll())
            self.assertIsNotNone(store.validated)
            fresh = reader.detail("job-0")
            self.assertEqual(fresh["report"]["commands"], 2)
            self.assertIn("Continue?", [e["text"] for e in fresh["log"]])

    def test_transient_sidecar_oserror_retries_on_next_poll(self):
        # Finding 10 (part 2): a sidecar that briefly fails with OSError is
        # retried on the very next poll without waiting for a directory change.
        for i in range(250):
            self.job(f"bg{i}", "outside")
        mine = self.job("mine", "orchard", status="completed", completedAt=1200)
        reader = self.reader("orchard")

        def poll():
            return reader.poll(crew.Crew.Inventory({"orchard"}))

        with (patch("crew.time.time_ns", return_value=1000_000_000),
              patch("crew._elapsed", return_value=1000) as now, patch("crew._gone", return_value=False)):
            poll()
            self.assertEqual(reader.counts()["done"], 1)
            self.assertNotIn("summary", reader.workers[0])

            # 1. Newly created sidecar hits transient OSError on first read.
            sidecar = mine.with_suffix(".result.json")
            write(sidecar, dict(sessionId="orchard", jobId="mine", summary="recovered"))
            orig_result = crew._result
            fail_once = [True]

            def flaky(path, read=crew._json):
                if path == sidecar and fail_once[0]:
                    fail_once[0] = False
                    raise OSError("transient")
                return orig_result(path, read)

            now.return_value = 1500
            with patch("crew._result", side_effect=flaky):
                poll()
            self.assertNotIn("summary", reader.workers[0])
            # Next poll (well below _RECHECK, no directory change) must read it.
            now.return_value = 2000
            poll()
            self.assertEqual(reader.workers[0].get("summary"), "recovered")

            # 2. Existing sidecar modified in-place hits transient OSError once on sweep.
            st = sidecar.stat()
            write(sidecar, dict(sessionId="orchard", jobId="mine", summary="updated"))
            os.utime(sidecar, ns=(st.st_atime_ns, st.st_mtime_ns))
            fail_once[0] = True
            now.return_value = 12000
            with patch("crew._result", side_effect=flaky):
                poll()
            self.assertEqual(reader.workers[0].get("summary"), "recovered")
            now.return_value = 12500
            poll()
            self.assertEqual(reader.workers[0].get("summary"), "updated")

    def test_partial_codex_rollout_not_published_until_complete(self):
        # Finding 2: nothing of an unread-to-end Codex record is published as a worker
        # state; first read does not count it as running, and a known worker keeps its
        # previous state while catching up on new growth.
        host = rollout(self.home, "orchard", meta("orchard"))
        path = rollout(self.home, "leaf", spawn("leaf"), event(1, "task_started"),
                       message(2, "working", "commentary"))
        with path.open("ab") as stream:
            stream.truncate(260 * 1024 * 1024 - 1024)
        append(path, b"\n", message(3, "first report"), event(3, "task_complete"))

        # Cold first read: never reports running on any intermediate poll.
        cold = self.reader(kind=crew_agy.CodexCrew)
        polls = 0
        for _ in range(40):
            cold.poll()
            polls += 1
            if not cold.catching_up:
                break
            self.assertEqual(cold.counts()["running"], 0)
            self.assertEqual(cold.workers, [])
        self.assertGreater(polls, 1)
        self.assertFalse(cold.catching_up)
        self.assertEqual(cold.counts()["done"], 1)
        self.assertEqual(cold.counts()["running"], 0)
        self.assertEqual(worker(dict(workers=cold.workers), "leaf")["summary"], "first report")

        # Known worker grows by > 16 MiB with a new round that also completes at the tail:
        # intermediate polls keep the previous known state ("done", "first report") instead
        # of transiently flipping to "running".
        append(path, event(4, "task_started"), message(5, "second round", "commentary"))
        with path.open("ab") as stream:
            stream.truncate(path.stat().st_size + 20 * 1024 * 1024)
        append(path, b"\n", message(6, "second report"), event(6, "task_complete"))
        cold.poll()
        self.assertTrue(cold.catching_up)
        self.assertEqual(cold.counts()["running"], 0)
        self.assertEqual(cold.counts()["done"], 1)
        self.assertEqual(worker(dict(workers=cold.workers), "leaf")["summary"], "first report")
        # Detail on a known catching-up worker still expands the full tail.
        self.assertEqual(cold.detail("leaf")["report"]["summary"], "second report")
        for _ in range(10):
            cold.poll()
            if not cold.catching_up:
                break
        self.assertFalse(cold.catching_up)
        self.assertEqual(cold.counts()["done"], 1)
        self.assertEqual(worker(dict(workers=cold.workers), "leaf")["summary"], "second report")

        # Large host rollout with started at beginning and completed at tail:
        # cold reader must not publish dispatch-only child as running mid-catchup.
        append(host, activity(10, "sprout", "started"))
        with host.open("ab") as stream:
            stream.truncate(260 * 1024 * 1024 - 1024)
        append(host, b"\n", activity(11, "sprout", "completed"))
        cold_host = self.reader(kind=crew_agy.CodexCrew)
        host_polls = 0
        for _ in range(40):
            cold_host.poll()
            host_log = cold_host._stores[0].native.logs.get("orchard")
            if host_log and host_log.more:
                host_polls += 1
                self.assertNotIn("sprout", {w["id"] for w in cold_host.workers})
            self.assertEqual(cold_host.counts()["running"], 0)
            if not cold_host.catching_up:
                break
        self.assertGreater(host_polls, 1)
        self.assertFalse(cold_host.catching_up)
        self.assertEqual(worker(dict(workers=cold_host.workers), "sprout")["state"], "done")
        self.assertEqual(cold_host.counts()["running"], 0)

    def test_unparseable_job_keeps_card_blocks_detail_and_deletes_immediately(self):
        # Finding 3: a temporarily unparseable job file keeps its last known card and
        # retries on the next poll without serving details; deleted or foreign files go at once.
        for i in range(250):
            self.job(f"bg{i}", "outside")
        live = self.job("live", "orchard", status="running", pid=11, leaseExpiresAt=60000,
                        activity=[dict(type="agentMessage", at=1050, text="Working hard.")])
        reader = self.reader("orchard")

        def poll():
            return reader.poll(crew.Crew.Inventory({"orchard"}))

        with (patch("crew.time.time_ns", return_value=1000_000_000),
              patch("crew._elapsed", return_value=1000) as now, patch("crew._gone", return_value=False)):
            poll()
            self.assertEqual(reader.counts()["running"], 1)
            self.assertEqual([e["text"] for e in reader.detail("job-live")["log"]], ["Working hard."])
            discovery = reader._stores[0].discovery
            folder = next(iter(discovery.folders.values()))

            # 1a. Torn JSON after sessionId: card stays running, detail is not served, retries next poll.
            live.write_bytes(b'{"sessionId": "orchard", "id": "live", "status": "completed", "summary": "half')
            now.return_value = 1500
            poll()
            self.assertEqual(reader.counts()["running"], 1)
            self.assertEqual(worker(dict(workers=reader.workers), "job-live")["state"], "running")
            self.assertEqual(reader.detail("job-live"), EMPTY)
            self.assertIn(live, folder.active)
            self.assertNotIn((folder, live), discovery.archive)

            # 1b. Torn JSON truncated before sessionId (or empty file): still keeps card and blocks detail.
            for torn in (b"", b'{"id": "live", "status": "running"'):
                live.write_bytes(torn)
                now.return_value += 100
                poll()
                self.assertEqual(reader.counts()["running"], 1)
                self.assertEqual(reader.detail("job-live"), EMPTY)
                self.assertIn(live, folder.active)

            # Write completes: next poll sees the finished job and serves fresh detail.
            self.job("live", "orchard", status="completed", completedAt=1800,
                     activity=[dict(type="agentMessage", at=1750, text="All set.")],
                     result=dict(summary="finished"))
            now.return_value = 2000
            poll()
            self.assertEqual(reader.counts()["done"], 1)
            self.assertEqual(reader.counts()["running"], 0)
            self.assertEqual(worker(dict(workers=reader.workers), "job-live")["summary"], "finished")
            self.assertEqual(reader.detail("job-live")["report"]["summary"], "finished")

            # 2. A file belonging to another session goes at once.
            adopted = self.job("adopted", "orchard", status="running", pid=11, leaseExpiresAt=60000)
            now.return_value = 2200
            poll()
            self.assertEqual(reader.counts()["running"], 1)
            self.job("adopted", "other", status="running", pid=11, leaseExpiresAt=60000)
            now.return_value = 2500
            poll()
            self.assertEqual(reader.counts()["running"], 0)
            self.assertNotIn("job-adopted", {w["id"] for w in reader.workers})

            # 3. A deleted file goes at once.
            other = self.job("temp", "orchard", status="running", pid=11, leaseExpiresAt=60000)
            now.return_value = 2600
            poll()
            self.assertEqual(reader.counts()["running"], 1)
            other.unlink()
            now.return_value = 2700
            poll()
            self.assertEqual(reader.counts()["running"], 0)
            self.assertNotIn("job-temp", {w["id"] for w in reader.workers})

        # Indexed mode: torn index entry keeps card across consecutive polls, blocks detail, retries;
        # deleted/foreign goes at once.
        idx_reader = self.indexed(5)
        self.job("0", status="running", pid=11, leaseExpiresAt=60000,
                 activity=[dict(type="agentMessage", at=1500, text="Indexed work.")])
        with (patch("crew.time.time_ns", return_value=1500_000_000),
              patch("crew._elapsed", return_value=1500) as now, patch("crew._gone", return_value=False)):
            idx_reader.poll()
            self.assertEqual(idx_reader.counts()["running"], 1)
            self.assertEqual([e["text"] for e in idx_reader.detail("job-0")["log"]], ["Indexed work."])
            idx_file = self.index / "jobs/0.json"
            for torn in (b'{"v": 1, "sessionId": "orchard", "jobId": "0", "state": "don', b""):
                idx_file.write_bytes(torn)
                now.return_value += 100
                idx_reader.poll()
                self.assertEqual(idx_reader.counts()["running"], 1)
                self.assertEqual(idx_reader.detail("job-0"), EMPTY)
            # Recover on next poll.
            write(idx_file, dict(v=1, sessionId="orchard", jobId="0", name="0", backend="codex",
                                 createdAt=1000, jobFile=str(self.jobs / "0.json"), state="done", endedAt=1800))
            now.return_value += 100
            idx_reader.poll()
            self.assertEqual(idx_reader.counts()["done"], 5)
            # Deleted index file goes at once.
            idx_file.unlink()
            now.return_value += 100
            idx_reader.poll()
            self.assertEqual(idx_reader.counts()["done"], 4)

    def test_slow_poll_no_wake_grace_and_quiet_stop_stays_stopped(self):
        # Finding 4: a poll > 10 s later without real Mac sleep triggers no wake grace,
        # and a worker already stopped by silence stays stopped across a real sleep
        # until new activity or a renewed lease arrives.
        self.job("old", "orchard", status="running", createdAt=1000, updatedAt=1000)
        self.job("bjob", "other", status="running", createdAt=1000, updatedAt=1000)
        reader_a = self.reader("orchard")
        reader_b = self.reader("other")
        elapsed = [10_000]
        awake = [10_000]

        def poll_both():
            inv = crew.Crew.Inventory({"orchard", "other"})
            with (patch("crew.time.time_ns", return_value=elapsed[0] * 1_000_000),
                  patch("crew._elapsed", return_value=elapsed[0]),
                  patch("crew._awake", return_value=awake[0], create=True),
                  patch("crew._gone", return_value=False)):
                return reader_a.poll(inv), reader_b.poll(inv)

        with patch("crew._QUIET", 5_000):
            # Initial poll: old has been silent for 9 s > _QUIET (5 s) -> stopped.
            poll_both()
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-old")["state"], "stopped")
            self.assertEqual(reader_a.counts()["running"], 0)

            # A running job near its quiet deadline (at t=15_000) should NOT get wake grace
            # when a normal background poll arrives 10.1 s later while the Mac stayed awake.
            self.job("near", "orchard", status="running", createdAt=10_000, updatedAt=10_000)
            poll_both()
            self.assertEqual(reader_a.counts()["running"], 1)

            # 10.1 s later, Mac stayed awake (both clocks advance by 10_100 ms); B updates shared folder.
            elapsed[0] += 10_100
            awake[0] += 10_100
            self.job("bjob", "other", status="running", createdAt=1000, updatedAt=elapsed[0])
            poll_both()
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-old")["state"], "stopped")
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-near")["state"], "stopped")
            self.assertEqual(reader_a.counts()["running"], 0)

            # Now add a fresh running job, then simulate a REAL 60 s Mac sleep
            # (elapsed advances 60_000 ms, awake advances 100 ms) while B updates shared folder.
            self.job("fresh", "orchard", status="running", createdAt=elapsed[0], updatedAt=elapsed[0])
            poll_both()
            self.assertEqual(reader_a.counts()["running"], 1)

            elapsed[0] += 60_000
            awake[0] += 100
            self.job("bjob", "other", status="running", createdAt=1000, updatedAt=elapsed[0])
            poll_both()
            # Already-stopped jobs MUST stay stopped even during wake grace;
            # only the job that was still running before sleep gets wake grace.
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-old")["state"], "stopped")
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-near")["state"], "stopped")
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-fresh")["state"], "running")
            self.assertEqual(reader_a.counts()["running"], 1)

            # New activity or a renewed lease revives a silence-stopped worker.
            self.job("old", "orchard", status="running", createdAt=1000,
                     activity=[dict(type="agentMessage", at=elapsed[0], text="Resumed.")])
            self.job("near", "orchard", status="running", createdAt=10_000, updatedAt=10_000,
                     leaseExpiresAt=elapsed[0] + 60_000)
            poll_both()
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-old")["state"], "running")
            self.assertEqual(worker(dict(workers=reader_a.workers), "job-near")["state"], "running")

    def test_expired_lease_with_live_pid_rechecks_pid_without_rebuild(self):
        # Finding 8: a legacy job with an expired lease and a live pid must not rebuild
        # the whole 3000-job roster on every poll; it only rechecks _gone(pid) until exit.
        for i in range(3000):
            self.job(f"done{i}", "orchard", status="completed", completedAt=1000 + i)
        self.job("live", "orchard", status="running", createdAt=5000, pid=4242, leaseExpiresAt=1500,
                 activity=[dict(type="agentMessage", at=5200, text="Still running.")])
        reader = self.reader("orchard")
        t = [2000]
        gone = [False]

        with (patch("crew.time.time_ns", side_effect=lambda: t[0] * 1_000_000),
              patch("crew._elapsed", side_effect=lambda: t[0]),
              patch("crew._awake", side_effect=lambda: t[0], create=True),
              patch("crew._gone", side_effect=lambda pid: gone[0]) as mock_gone):
            msg = reader.poll(crew.Crew.Inventory({"orchard"}))
            self.assertEqual(reader.counts()["running"], 1)
            self.assertEqual(reader.counts()["done"], 3000)
            self.assertEqual([e["text"] for e in reader.detail("job-live")["log"]], ["Still running."])

            # Warm polls while pid is alive: must NOT rebuild (_chains) or drop _detail, and stay < 1 ms.
            times_ms = []
            mock_gone.reset_mock()
            with patch("crew._chains", wraps=crew._chains) as chains:
                for step in range(1, 16):
                    t[0] = 2000 + step * 500
                    t0 = time.process_time_ns()
                    out = reader.poll(crew.Crew.Inventory({"orchard"}))
                    times_ms.append((time.process_time_ns() - t0) / 1e6)
                    self.assertIsNone(out)
                self.assertEqual(mock_gone.call_count, 15)
                self.assertEqual(chains.call_count, 0)
                self.assertIsNotNone(reader._detail)
            print(f"3000 legacy + 1 expired-lease live-pid median CPU: {median(times_ms):.3f} ms")
            self.assertLess(median(times_ms), 1.0)

            # Once the process exits, the next poll rebuilds and marks it stopped immediately.
            gone[0] = True
            t[0] = 10_000
            msg = reader.poll(crew.Crew.Inventory({"orchard"}))
            self.assertIsNotNone(msg)
            self.assertEqual(worker(msg, "job-live")["state"], "stopped")
            self.assertEqual(reader.counts()["running"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
