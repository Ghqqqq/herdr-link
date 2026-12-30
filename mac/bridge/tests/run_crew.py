"""python3 -I -B run_crew.py [--real SESSION]. Generated files stay in a new .lab/tmp directory."""
import argparse
import gc
from contextlib import closing
import json
import os
from pathlib import Path
from statistics import median
import sys
import subprocess
import time
import tracemalloc
import weakref
from time import perf_counter_ns
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "crew_fixtures"
sys.path.insert(0, str(HERE.parent))
import crew
from crew import Crew
from feed import Roots


def write(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")


def append(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as stream:
        for row in rows:
            stream.write(row if isinstance(row, bytes) else (json.dumps(row) + "\n").encode())


def worker(message, ident):
    return next(w for w in message["workers"] if w["id"] == ident)


class CrewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = HERE.parents[2] / ".lab/tmp"
        base.mkdir(exist_ok=True, parents=True)
        cls.workdir = Path(subprocess.check_output(["mktemp", "-d", str(base / "XXXXXX")], text=True).strip())

    def setUp(self):
        self.home = self.workdir / self._testMethodName
        self.duet = self.home / "duet"
        self.state = self.duet / "state"
        self.index = self.duet / "crew/orchard"
        self.config = self.home / "config"
        self.main = self.config / "projects" / "unrelated" / "orchard.jsonl"
        self.sub = self.main.with_suffix("") / "subagents"
        self.journal = self.state / "east/runs/spring/journal.jsonl"
        self.mode = self.duet / "ultra-codex/orchard.json"
        self.sample = json.loads((FIXTURES / "sample.json").read_bytes())
        # The samples are from the first seconds of 1970.
        silence = patch.object(crew, "_QUIET", 10**15)
        silence.start()
        self.addCleanup(silence.stop)

    def reader(self, sid="orchard"):
        reader = Crew(sid, Roots([self.config], [], [], self.home), [self.duet, self.home / "missing"])
        self.addCleanup(reader.close)
        return reader

    def job(self, ident, workspace="east", **kwargs):
        path = self.state / workspace / "jobs" / (ident + ".json")
        write(path, dict(id=ident, sessionId="orchard", agentName=ident, status="running",
                         createdAt=1000) | kwargs)
        return path

    def manifest(self, **fields):
        path = self.index / "session.json"
        write(path, dict(v=1, sessionId="orchard", complete=True, updatedAt=1200) | fields)
        return path

    def entry(self, ident, workspace="east", **fields):
        path = self.index / "jobs" / (ident + ".json")
        write(path, dict(v=1, sessionId="orchard", jobId=ident, name=ident, title=None,
                         kind="task", purpose=None, backend="codex", role=None, model=None,
                         effort=None, speed="normal", threadId=None, followUpOf=None, round=1,
                         dispatch=dict(sessionId="orchard", toolUseId=None, native=True),
                         run=None, workspaceRoot=str(self.home / workspace),
                         jobFile=str(self.state / workspace / "jobs" / (ident + ".json")),
                         state="running", status="running", pid=None, expiresAt=None, question=None,
                         createdAt=1000, startedAt=None, endedAt=None, updatedAt=1200) | fields)
        return path

    def index_sample(self):
        self.manifest()
        states = dict(completed="done", failed="failed", cancelled="stopped", running="running")
        rounds = {}
        for workspace, jobs in self.sample["jobs"].items():
            for job in jobs:
                if job.get("sessionId", "orchard") != "orchard":
                    continue
                req, ident = job.get("request", {}), job["id"]
                previous = job.get("followUpOf")
                rounds[ident] = rounds.get(previous, 0) + 1
                tier = req.get("serviceTier", "normal")
                question = None
                if "pendingQuestion" in job:
                    question = dict(id="soil", kind="question", askedAt=1151, expiresAt=None)
                self.entry(ident, workspace, name=job["agentName"], title=job.get("title"),
                           backend=req.get("backend", "codex"), model=req.get("model"),
                           effort=req.get("effort"), speed="fast" if tier == "priority" else tier,
                           threadId=job.get("threadId"), followUpOf=previous, round=rounds[ident],
                           run=dict(id="spring", dir=str(self.journal.parent)),
                           state="waiting" if question else states[job["status"]], status=job["status"],
                           question=question, createdAt=job["createdAt"], startedAt=job.get("startedAt"),
                           endedAt=job.get("completedAt"), updatedAt=job.get("updatedAt", 1200),
                           expiresAt=181000 if job["status"] == "running" else None)

    def poll_at(self, reader, elapsed, wall=None):
        with (patch("crew.time.time_ns", return_value=(wall if wall is not None else elapsed) * 10**6),
              patch("crew._elapsed", return_value=elapsed)):
            return reader.poll()

    def populate(self):
        for workspace, jobs in self.sample["jobs"].items():
            for job in jobs:
                self.job(job["id"], workspace, runId="spring", **job)
        write(self.state / "west/jobs/blue3.result.json", self.sample["result"])
        append(self.journal, *self.sample["journal"])
        write(self.mode, dict(name="ultra", sessionId="orchard"))
        for agent, meta in self.sample["meta"].items():
            write(self.sub / f"agent-{agent}.meta.json", meta)
        for agent, rows in self.sample["records"].items():
            append(self.sub / f"agent-{agent}.jsonl", *rows)

    def test_index_matches_scan(self):
        self.populate()
        legacy = self.reader()
        expected = self.poll_at(legacy, 1200)
        details = {w["id"]: legacy.detail(w["id"]) for w in expected["workers"]}
        self.index_sample()
        reader = self.reader()
        with patch.object(reader._stores[0].discovery, "select", side_effect=AssertionError("state scan")):
            self.assertEqual(self.poll_at(reader, 1200), expected)
            self.assertEqual(reader.counts(), legacy.counts())
            for ident, detail in details.items():
                self.assertEqual(reader.detail(ident), detail)
            self.assertIsNone(self.poll_at(reader, 1250))
            self.assertIsNone(self.poll_at(legacy, 1250))  # switched to v1 without a duplicate
            append(self.journal, dict(type="run_closed", judgment="passed", recordedAt=1300))
            self.assertEqual(self.poll_at(reader, 1300)["run"]["closed"], "passed")
            write(self.state / "west/jobs/blue3.result.json",
                  dict(self.sample["result"], usage=dict(totalTokens=51)))
            self.assertEqual(worker(self.poll_at(reader, 1400), "frond")["tokens"], 121)

    def test_index_liveness_and_private_recovery(self):
        self.manifest()
        self.entry("cold", pid=11, expiresAt=1500)
        self.entry("queued", expiresAt=1500)
        self.entry("dead", pid=12, expiresAt=3000)
        self.entry("done", pid=12, expiresAt=3000)
        self.job("done", status="completed", completedAt=1410, result=dict(summary="已收工。"))
        self.entry("old", pid=11, expiresAt=1500)
        self.job("old", pid=11, leaseExpiresAt=1800, pendingQuestion=dict(text="种树吗？", expiresAt=1700))
        self.entry("paused", state="waiting", status="needs_input", endedAt=1100)
        self.entry("ask", state="waiting", expiresAt=2500,
                   question=dict(id="q", kind="approval", askedAt=1200, expiresAt=1600))
        self.job("ask", pendingQuestion=dict(text="浇水吗？", expiresAt=2400))
        reader = self.reader()
        dead = set()
        with (patch("crew._gone", side_effect=lambda pid: pid in dead),
              patch("crew._job", wraps=crew._job) as reads):
            first = self.poll_at(reader, 1400)
            self.assertEqual(worker(first, "job-done")["state"], "running")
            self.assertEqual(worker(first, "job-ask")["question"], "浇水吗？")
            self.assertEqual(worker(first, "job-old")["state"], "running")
            dead.add(12)
            message = self.poll_at(reader, 1450)
            self.assertEqual(worker(message, "job-dead")["state"], "stopped")
            done = worker(message, "job-done")
            self.assertEqual((done["state"], done["endedAt"], done["summary"]), ("done", 1410, "已收工。"))
            dead.clear()  # reusing a pid cannot revive the entry
            self.assertIsNone(self.poll_at(reader, 1499))
            message = self.poll_at(reader, 1500)
            for ident in ("cold", "queued"):
                self.assertEqual(worker(message, "job-" + ident)["state"], "stopped")
            self.assertEqual(worker(message, "job-old")["question"], "种树吗？")
            ask = worker(self.poll_at(reader, 1600), "job-ask")
            self.assertEqual(ask["state"], "running")
            self.assertNotIn("question", ask)
            self.assertEqual(worker(self.poll_at(reader, 1700), "job-old")["state"], "running")
            message = self.poll_at(reader, 1800)
            self.assertEqual(worker(message, "job-old")["state"], "stopped")
            self.assertEqual(worker(message, "job-paused")["state"], "waiting")
            self.assertIsNone(self.poll_at(reader, 1850))
            self.assertEqual(reads.call_count, 3)  # private records only once per change
            self.job("old", pid=11, leaseExpiresAt=3000)
            self.assertEqual(worker(self.poll_at(reader, 1900), "job-old")["state"], "running")
            self.job("old", status="failed", completedAt=1950)
            self.assertEqual(worker(self.poll_at(reader, 1950), "job-old")["state"], "failed")
            self.assertEqual(reads.call_count, 5)
            self.entry("dead", pid=13, expiresAt=3500)
            self.assertEqual(worker(self.poll_at(reader, 2000), "job-dead")["state"], "running")

    def test_unleased_index_follows_only_matching_finished_round(self):
        self.manifest()
        for backend in ("codex", "antigravity"):
            self.entry(backend, backend=backend, startedAt=1100)
            self.job(backend, backend=backend, startedAt=1100)
        self.entry("previous", startedAt=1800, round=2)
        self.job("previous", status="failed", startedAt=1000, completedAt=1750)
        self.entry("oldround", round=3)
        self.job("oldround", round=2, status="failed", completedAt=1100)
        self.entry("leased", startedAt=1100, expiresAt=9000)
        self.job("leased", status="failed", startedAt=1100, completedAt=1900)
        self.entry("other", backend="antigravity")
        self.job("other", backend="codex", status="completed", completedAt=1200)
        self.entry("paused")
        self.job("paused", status="needs_input", completedAt=1250, result=dict(question="Which?"))
        reader = self.reader()
        self.poll_at(reader, 1900)
        self.job("codex", status="completed", startedAt=1100, completedAt=2000)
        self.job("antigravity", backend="antigravity", status="cancelled", startedAt=1300, endedAt=1900)
        message = self.poll_at(reader, 3000) or reader._last
        self.assertEqual({w["id"]: (w["state"], w.get("endedAt")) for w in message["workers"]},
                         {"job-codex": ("done", 2000), "job-antigravity": ("stopped", 1900),
                          "job-previous": ("running", None), "job-leased": ("running", None),
                          "job-oldround": ("running", None),
                          "job-paused": ("waiting", 1250),
                          "job-other": ("running", None)})

    def test_index_clock_and_wake_grace(self):
        self.manifest()
        self.entry("near", expiresAt=5000)
        self.entry("renew", expiresAt=5000)
        reader = self.reader()
        self.assertEqual(worker(self.poll_at(reader, 100, 2000), "job-near")["state"], "running")
        self.entry("near", expiresAt=5000, updatedAt=2500)
        self.assertIsNone(self.poll_at(reader, 200, 86402000))  # same lease after a calendar jump
        self.assertIsNone(self.poll_at(reader, 120100, 122000))
        self.entry("renew", expiresAt=150000)
        self.assertIsNone(self.poll_at(reader, 125099, 126999))
        message = self.poll_at(reader, 125100, 127000)
        self.assertEqual(worker(message, "job-near")["state"], "stopped")
        self.assertEqual(worker(message, "job-renew")["state"], "running")
        self.assertIsNone(self.poll_at(reader, 125200, 300))

    def test_index_recovery_requires_a_live_owner_and_lease(self):
        self.manifest()
        for ident, fields in (("no_pid", dict(leaseExpiresAt=3000)), ("no_lease", dict(pid=11)),
                              ("dead", dict(pid=12, leaseExpiresAt=3000)),
                              ("stale", dict(pid=11, leaseExpiresAt=1300)),
                              ("foreign", dict(sessionId="winter", pid=11, leaseExpiresAt=3000))):
            self.entry(ident, expiresAt=1500)
            self.job(ident, result=dict(summary="PRIVATE_OTHER" if ident == "foreign" else ""), **fields)
        write(self.state / "east/jobs/dead.result.json", dict(summary="尚未完成。"))
        reader = self.reader()
        with patch("crew._gone", side_effect=lambda pid: pid == 12):
            message = self.poll_at(reader, 1600)
        self.assertEqual([w["state"] for w in message["workers"]], ["stopped"] * 5)
        self.assertNotIn("PRIVATE_", json.dumps(message))
        with patch("crew._gone", return_value=False):
            self.assertIsNone(self.poll_at(reader, 1650))
            self.job("dead", pid=13, leaseExpiresAt=3500)
            self.assertEqual(worker(self.poll_at(reader, 1700), "job-dead")["state"], "running")

    def test_complete_crew_rechecks_every_source_without_projection(self):
        self.manifest()
        for i in range(500):
            ident = str(i)
            path = self.job(ident, status="completed", completedAt=1200+i)
            self.entry(ident, state="done", endedAt=1200+i)
        reader = self.reader()
        self.assertEqual(len(self.poll_at(reader, 1800)["workers"]), 60)
        with patch.object(crew._Entry, "project", side_effect=AssertionError("projected again")):
            self.assertIsNone(self.poll_at(reader, 1850))
        write(path.with_suffix(".result.json"), dict(jobId=ident, sessionId="orchard", summary="Late report"))
        self.assertEqual(worker(self.poll_at(reader, 1900), "job-499")["summary"], "Late report")
        self.entry(ident, state="running", expiresAt=2100)
        self.assertEqual(worker(self.poll_at(reader, 2000), "job-499")["state"], "running")
        self.assertEqual(worker(self.poll_at(reader, 2100), "job-499")["state"], "done")
        self.job(ident, pid=os.getpid(), leaseExpiresAt=5000)
        self.assertEqual(worker(self.poll_at(reader, 2200), "job-499")["state"], "running")
        self.entry(ident, state="done")
        self.assertTrue(self.poll_at(reader, 2300))
        self.job(ident, status="completed", completedAt=1699)
        self.entry(ident, state="waiting", endedAt=1699, expiresAt=1)
        with patch("crew._QUIET", 2000):
            self.poll_at(reader, 4000)
            self.assertEqual(reader.counts()["done"], 500)
            self.entry(ident, state="running", endedAt=1699)
            running = worker(self.poll_at(reader, 4100), "job-499")
            self.assertEqual(running["state"], "running")
            self.assertNotIn("endedAt", running)
        self.entry("new", state="running")
        self.assertEqual(worker(self.poll_at(reader, 4200), "job-new")["state"], "running")

    def test_index_partial_overlay_and_downgrade(self):
        self.job("legacy", "west", status="completed")
        self.job("both", status="failed", agentName="Legacy", activityTotals=dict(toolUses=3))
        self.entry("both", name="Iris", state="done", title="检查苗床", endedAt=1234)
        self.entry("new")
        reader = self.reader()
        full = reader.poll()
        self.assertEqual({w["id"] for w in full["workers"]}, {"job-both", "job-legacy", "job-new"})
        both = worker(full, "job-both")
        self.assertEqual((both["name"], both["task"], both["state"], both["tools"]),
                         ("Iris", "检查苗床", "done", 3))
        for fields in (dict(complete=False), dict(v=2), dict(v=True), dict(sessionId="winter")):
            self.manifest(**fields)
            self.assertIsNone(reader.poll())
        self.manifest().write_bytes(b"{")
        self.assertIsNone(reader.poll())
        self.manifest()
        indexed = reader.poll()
        self.assertEqual({w["id"] for w in indexed["workers"]}, {"job-new", "job-both"})
        marker = self.duet / "sessions/orchard/extra.json"
        path = self.state / "west/jobs/extra.json"
        write(marker, dict(jobFile=str(path)))
        self.assertIsNone(reader.poll())  # stale marker
        self.job("extra", "west")
        self.assertEqual(len(reader.poll()["workers"]), 4)
        self.entry("extra", "west")
        self.assertEqual(len(reader.poll()["workers"]), 3)
        self.assertIsNone(reader.poll())

    def test_index_only_rows_and_adoption(self):
        self.manifest()
        first = self.entry("one", name="Iris", state="done", backend="antigravity", round=3)
        last = self.entry("two", name="Iris", state="done", title="验收", backend="antigravity",
                          model="gemini-field", effort="high", speed="ultrafast", round=4, followUpOf="one",
                          createdAt=2000, startedAt=2010, endedAt=2500,
                          run=dict(id="spring", dir=str(self.journal.parent)))
        append(self.journal, self.sample["journal"][0], dict(type="verdict", jobId="two", verdict="ACCEPT"))
        reader = self.reader()
        self.assertEqual(worker(reader.poll(), "job-one")["round"], 4)
        first.rename(self.home / "retired.json")
        expected = dict(id="job-two", name="Iris", task="验收", backend="gemini", state="done",
                        model="gemini-field", effort="high", speed="ultrafast", round=4, startedAt=2000,
                        roundAt=2010, endedAt=2500, verdict="accepted")
        self.assertEqual(reader.poll()["workers"], [expected])
        self.assertEqual(reader.detail("job-two"), dict(log=[], report=None))
        path = self.job("two", status="new_format", agentName="PRIVATE_NAME")
        self.assertIsNone(reader.poll())
        path.write_bytes(b"{")
        self.assertIsNone(reader.poll())
        self.job("two", status="completed", activityTotals=dict(toolUses=2))
        self.assertEqual(reader.poll()["workers"], [dict(expected, tools=2)])
        last.rename(self.home / "adopted.json")
        self.assertEqual(reader.poll(), dict(run=None, workers=[]))
        self.assertIsNone(reader.poll())
        self.assertNotIn(path, reader._stores[0].index_cache.entries)

    def test_index_untrusted_files(self):
        self.manifest()
        self.entry("new", v=2)
        self.entry("foreign", sessionId="winter")
        self.entry("wrong", jobId="another")
        self.entry("bad").write_bytes(b"{")
        self.entry("big", padding="x" * 65536)
        linked = self.entry("linked")
        linked.symlink_to(linked.rename(self.home / "link-target.json"))
        outside = self.home / "outside"
        elsewhere = outside / "runs/spring"
        append(elsewhere / "journal.jsonl", self.sample["journal"][0])
        self.state.mkdir(parents=True)
        (self.state / "mirror").symlink_to(outside, target_is_directory=True)
        for ident, workspace in (("outside", outside), ("redirect", self.state / "mirror"),
                                 ("traversal", self.state / "..")):
            path = workspace / "jobs" / (ident + ".json")
            write(path, dict(id=ident, sessionId="orchard", status="completed", createdAt=10,
                             result=dict(summary="PRIVATE_OTHER")))
            self.entry(ident, state="done", jobFile=str(path),
                       run=dict(id="spring", dir=str(workspace / "runs/spring")))
        self.entry("mismatch", jobFile=str(self.state / "east/jobs/misnamed.json"),
                   run=dict(id="other", dir=str(self.journal.parent)))
        write(self.state / "east/jobs/misnamed.json", dict(id="mismatch", sessionId="orchard",
              status="completed", createdAt=10, result=dict(summary="PRIVATE_WRONG")))
        append(self.journal, self.sample["journal"][0])
        self.entry("filelink")
        job = self.job("filelink", activityTotals=dict(toolUses=5))
        job.symlink_to(job.rename(self.home / "linked-job.json"))
        self.entry("ok", state="done", extra="PRIVATE_UNKNOWN")
        self.job("ok", status="completed", activityTotals=dict(toolUses=1))
        result = self.state / "east/jobs/ok.result.json"
        write(self.home / "result.json", dict(summary="PRIVATE_RESULT"))
        result.symlink_to(self.home / "result.json")
        reader = self.reader()
        message = reader.poll()
        self.assertIsNone(message["run"])
        self.assertEqual({w["id"] for w in message["workers"]},
                         {"job-" + x for x in ("outside", "redirect", "traversal", "mismatch", "filelink", "ok")})
        self.assertNotIn("PRIVATE_", json.dumps(message))
        self.assertNotIn("tools", worker(message, "job-filelink"))
        self.assertEqual(worker(message, "job-ok")["tools"], 1)
        for w in message["workers"]:
            self.assertEqual(reader.detail(w["id"]), dict(log=[], report=None))
        self.entry("bad", state="done")
        self.assertEqual(worker(reader.poll(), "job-bad")["state"], "done")
        # Swap an ancestor after polling. Detail must do a fresh no-follow walk.
        (self.state / "east").rename(self.home / "retired")
        write(outside / "jobs/ok.json", dict(id="ok", sessionId="orchard", result=dict(summary="PRIVATE_SWAP")))
        (self.state / "east").symlink_to(outside, target_is_directory=True)
        self.assertEqual(reader.detail("job-ok"), dict(log=[], report=None))
        self.assertNotIn("tools", worker(reader.poll(), "job-ok"))

    def test_index_scoped_poll(self):
        for i in range(900):
            self.job(f"other{i}", f"archive{i}", sessionId="winter")
        self.job("unlisted")  # even in a workspace with indexed jobs
        pointer = self.state / "run-sessions/orchard.json"
        write(pointer, dict(runId="early", stateDir=str(self.state / "west")))
        active = self.state / "west/runs/early/journal.jsonl"
        append(active, dict(self.sample["journal"][0], runId="early", recordedAt=10, goal="先检查土壤"))
        append(self.journal, *self.sample["journal"])
        write(self.mode, dict(name="pair"))
        expected = {self.manifest(), pointer, active, self.journal, self.mode}
        markers = self.duet / "sessions/orchard"
        for i in range(12):
            ident = f"active{i}"
            path = self.job(ident)
            expected.add(path)
            expected.add(self.entry(ident, run=dict(id="spring", dir=str(self.journal.parent))))
            write(markers / (ident + ".json"), dict(jobFile=str(path)))
        reader = Crew("orchard", Roots([], [], [], self.home), [self.duet])
        self.addCleanup(reader.close)
        descriptors, opened, listed, traversed = {}, [], [], set()
        original, path_open, listdir, scandir = os.open, Path.open, os.listdir, os.scandir

        def track(name, flags, *args, dir_fd=None, **kwargs):
            path = descriptors[dir_fd] / name if dir_fd is not None else Path(name)
            fd = original(name, flags, *args, dir_fd=dir_fd, **kwargs)
            if flags & os.O_DIRECTORY:
                descriptors[fd] = path
                traversed.add(path)
            else:
                opened.append(path)
            return fd

        def track_path(path, *args, **kwargs):
            opened.append(path)
            return path_open(path, *args, **kwargs)

        def listing(fn):
            def tracked(path):
                listed.append(descriptors[path] if isinstance(path, int) else Path(path))
                return fn(path)
            return tracked

        with (patch.object(os, "open", track), patch.object(Path, "open", track_path),
              patch.object(os, "listdir", listing(listdir)), patch.object(os, "scandir", listing(scandir))):
            start = perf_counter_ns()
            first = reader.poll()
            cold = (perf_counter_ns() - start) / 1e6
            self.assertEqual(len(first["workers"]), 12)
            self.assertEqual(first["run"]["goal"], "先检查土壤")
            self.assertCountEqual(opened, expected)
            self.assertCountEqual(listed, [self.index / "jobs", markers])
            opened.clear()
            listed.clear()
            idle = []
            for _ in range(30):
                start = perf_counter_ns()
                self.assertIsNone(reader.poll())
                idle.append((perf_counter_ns() - start) / 1e6)
            self.assertEqual((opened, listed), ([], []))
            self.assertLessEqual(traversed, {p for f in expected | {markers / "active0.json"} for p in f.parents})
        print(f"v1 / 900 unrelated workspaces / 12 active, {len(expected)} files, 2 listings"
              f"   cold {cold:.3f} ms   median unchanged {median(idle):.3f} ms")
        self.assertLess(cold, 20)
        self.assertLess(median(idle), 2)
        pointer.rename(self.home / "old-pointer.json")
        self.assertEqual(reader.poll()["run"]["goal"], self.sample["expected"]["run"]["goal"])

    def test_commands_are_not_passed_checks(self):
        self.job("mixed", status="completed", result=dict(
            structured=dict(summary="Reviewed.", verification=["pytest failed", "SECRET=hidden", {"raw": "hidden"}]),
            commandExecutions=[dict(command="rg tree", exitCode=1), dict(command="pytest", status="failed"),
                               dict(command="make", status="interrupted", exitCode=None),
                               dict(command="pwd", exitCode=0)]))
        reader = self.reader()
        reader.poll()
        report = reader.detail("job-mixed")["report"]
        self.assertEqual(report, dict(summary="Reviewed.", files=[], commands=4, failedCommands=2,
                                      unresolvedCommands=1, verification=["pytest failed"], checks=2, failedChecks=2))

    def test_claims_and_missing_evidence(self):
        for key, data in (("claim", dict(verification=["pytest failed"])), ("blank", {}),
                          ("legacy", dict(checks=dict(ran=["manual review"])))):
            self.job(key, status="completed", result=dict(summary="Done.", **data))
        reader = self.reader()
        reader.poll()
        for key, words in (("claim", ["pytest failed"]), ("blank", None), ("legacy", ["manual review"])):
            with self.subTest(key=key):
                report = reader.detail("job-" + key)["report"]
                self.assertEqual(report.get("verification"), words)
                self.assertNotIn("commands", report)
                self.assertEqual((report["checks"], report["failedChecks"]), (0, 0))

    def test_unfinished_call_beside_a_recorded_completion(self):
        self.job("pair", status="completed", activity=[
            dict(type="commandExecution", callId="old", lifecycle="started", command="rg tree"),
            dict(type="commandExecution", callId="old", lifecycle="completed", exitCode=1),
            dict(type="commandExecution", callId="open", lifecycle="started", command="pytest")],
            result=dict(summary="Interrupted.", commandExecutions=[dict(id="old", exitCode=1)]))
        reader = self.reader()
        reader.poll()
        report = reader.detail("job-pair")["report"]
        self.assertEqual((report["commands"], report["failedCommands"], report["unresolvedCommands"]), (2, 1, 1))

    def test_an_older_report_stays_in_the_log(self):
        self.job("first", status="completed", threadId="tree", completedAt=1010,
                 result=dict(summary="First.", commandExecutions=[dict(exitCode=1)]))
        self.job("second", agentName="first", threadId="tree", createdAt=1020, followUpOf="first")
        reader = self.reader()
        self.assertEqual(worker(reader.poll(), "job-first")["round"], 2)
        self.assertEqual(reader.detail("job-first"), dict(report=None, log=[
            dict(at=1010, text="First.", kind="report", round=1)]))

    def test_exact_message_and_details(self):
        self.populate()
        reader = self.reader()
        self.assertEqual(reader.poll(), self.sample["expected"])
        self.assertEqual(reader.counts(), dict(running=2, waiting=1, done=4, failed=1))
        self.assertIsNone(reader.poll())
        self.assertEqual(reader.detail("frond"), {
            "log": [dict(at=130, kind="report", text="初稿。", round=1),
                    dict(at=740, kind="edit", text="leaf.py"),
                    dict(at=800, kind="report", text="修复了叶片计数。\n覆盖了空树。", round=3)],
            "report": dict(summary="修复了叶片计数。\n覆盖了空树。", files=["leaf.py", "test_leaf.py"],
                           checks=1, failedChecks=1, commands=2, failedCommands=1, unresolvedCommands=0,
                           verification=["三条说明不应叠加到命令数上"])})
        self.assertEqual(reader.detail("water")["report"]["summary"], "水量充足。")
        self.assertEqual(reader.detail("tree")["log"], [dict(at=1151, kind="question", text="用哪种土壤？")])
        self.assertEqual(reader.detail("../foreign"), dict(log=[], report=None))
        for w in self.sample["expected"]["workers"]:
            self.assertNotIn("PRIVATE_", json.dumps(reader.detail(w["id"])))
        append(self.journal, dict(type="run_closed", judgment="passed", recordedAt=1200))
        self.assertEqual(reader.poll()["run"]["closed"], "passed")
        write(self.mode, dict(name="pair", sessionId="orchard"))
        self.assertEqual(reader.poll()["run"]["mode"], "pair")
        self.assertIsNone(reader.poll())

    def test_none_and_late_discovery(self):
        reader = self.reader()
        self.assertEqual(reader.poll(), {"run": None, "workers": []})
        self.assertIsNone(reader.poll())
        self.assertEqual(reader.counts(), dict(running=0, waiting=0, done=0, failed=0))
        self.populate()
        self.assertEqual(reader.poll(), self.sample["expected"])
        self.assertEqual(self.reader("winter").poll(), {"run": None, "workers": []})
        self.assertEqual(self.reader("../orchard").poll(), {"run": None, "workers": []})

    def test_rounds_and_journal_updates(self):
        self.job("one", status="completed", threadId="bark", runId="spring", completedAt=1100)
        append(self.journal, self.sample["journal"][0], dict(type="verdict", jobId="one", verdict="REWORK"))
        reader = self.reader()
        self.assertEqual(worker(reader.poll(), "job-one")["verdict"], "rework")
        self.job("two", "west", followUpOf="one", threadId="bark", agentName="one", createdAt=2000)
        running = worker(reader.poll(), "job-one")
        self.assertEqual((running["round"], running["verdict"], running["state"]), (2, "rework", "running"))
        self.job("two", "west", followUpOf="one", threadId="bark", agentName="one", createdAt=2000,
                 status="completed", runId="spring")
        self.assertNotIn("verdict", worker(reader.poll(), "job-one"))
        append(self.journal, dict(type="verdict", jobId="two", verdict="ACCEPT_WITH_GLUE"))
        self.assertEqual(worker(reader.poll(), "job-one")["verdict"], "accepted")
        self.job("three", threadId="bark", agentName="one", createdAt=3000)
        self.job("four", threadId="pine", agentName="one", createdAt=4000)
        message = reader.poll()
        self.assertEqual(len(message["workers"]), 2)
        self.assertEqual(worker(message, "job-one")["round"], 3)
        self.assertEqual(worker(message, "job-four")["round"], 1)

    def test_lease_and_question_expiry_without_writes(self):
        self.job("cold", pid=12345, updatedAt=1000, leaseSec=1)
        self.job("live", pid=os.getpid(), leaseExpiresAt=1800)
        self.job("ask", phase="needs_answer", pendingQuestion=dict(text="可以吗？", expiresAt=1900))
        reader = self.reader()
        with patch("crew.time.time_ns", return_value=1800_000_000), patch("crew._elapsed", return_value=1800):
            self.assertEqual(worker(reader.poll(), "job-ask")["state"], "waiting")
        with patch("crew.time.time_ns", return_value=1900_000_000), patch("crew._elapsed", return_value=1900):
            self.assertNotIn("question", worker(reader.poll(), "job-ask"))
        with (patch("crew.time.time_ns", return_value=2100_000_000), patch("crew._elapsed", return_value=2100),
              patch("crew._gone", side_effect=lambda p: p == 12345)):
            message = reader.poll()
            self.assertEqual(worker(message, "job-cold")["state"], "stopped")
            self.assertEqual(worker(message, "job-live")["state"], "running")
            self.assertIsNone(reader.poll())
        self.job("dead", pid=99999999, leaseExpiresAt=1000)
        with patch("crew.time.time_ns", return_value=2200_000_000), patch("crew._elapsed", return_value=2200):
            self.assertEqual(worker(reader.poll(), "job-dead")["state"], "stopped")

    def test_quiet_jobs_wake_on_new_proof(self):
        self.job("legacy", leaseExpiresAt=1400)
        self.job("alive", pid=os.getpid(), leaseExpiresAt=1400)
        self.job("ended", status="needs_input", completedAt=1300, result=dict(question="Which?"),
                 pendingQuestion=dict(text="Old?", expiresAt=1400))
        self.entry("indexed")
        self.entry("owner", pid=os.getpid())
        self.entry("waiting", state="waiting", status="needs_input", endedAt=1300, expiresAt=1400)
        self.job("indexed", updatedAt=1100)
        with patch("crew._QUIET", 2000):
            reader = self.reader()
            first = self.poll_at(reader, 1500)
            self.assertEqual(worker(first, "job-legacy")["state"], "running")
            self.assertEqual(worker(first, "job-indexed")["state"], "running")
            self.assertIsNone(self.poll_at(reader, 2999))
            later = self.poll_at(reader, 3201)
            for name in ("legacy", "indexed"):
                self.assertEqual(worker(later, "job-" + name)["state"], "stopped")
            for name in ("alive", "owner"):
                self.assertEqual(worker(later, "job-" + name)["state"], "running")
            for name in ("ended", "waiting"):
                self.assertEqual(worker(later, "job-" + name)["state"], "waiting")
            self.assertEqual(worker(later, "job-ended")["question"], "Which?")
            for name in ("legacy", "indexed"):
                self.job(name, activity=[dict(type="agentMessage", at=3300, text="Back.")])
            renewed = self.poll_at(reader, 3300)
            self.assertEqual(reader.counts()["running"], 4)
            self.assertEqual(worker(renewed, "job-indexed")["activity"], "Back.")
            self.assertIsNone(self.poll_at(reader, 20000))  # grace after waking
            self.assertIsNone(self.poll_at(reader, 24999))
            self.assertEqual(worker(self.poll_at(reader, 25000), "job-legacy")["state"], "stopped")

    def test_silent_agents_are_not_running(self):
        """Cut off without an end. It stops by the clock alone, and a new line starts it again."""
        now = time.time_ns() // 10**6
        call = lambda at: dict(type="assistant", timestamp=at, message=dict(stop_reason="tool_use", content=[
            dict(type="tool_use", name="Bash", input={"command": "make check"})]))
        for agent, at in (("old", now - 7200_000 - 5), ("busy", now - 60_000), ("soon", now - 7200_000 + 400)):
            write(self.sub / f"agent-{agent}.meta.json", dict(agentType="general-purpose", description=agent))
            append(self.sub / f"agent-{agent}.jsonl", call(at))
        append(self.main, dict(type="user", timestamp=now, message=dict(content="go")))
        with patch.object(crew, "_QUIET", 7200_000):
            reader = self.reader()
            message = reader.poll()
            self.assertEqual({w["id"]: w["state"] for w in message["workers"]}, dict(old="stopped", busy="running", soon="running"))
            self.assertEqual(worker(message, "old")["endedAt"], now - 7200_005)
            self.assertNotIn("activity", worker(message, "old"))
            self.assertEqual(reader.counts()["running"], 2)
            self.assertIsNone(reader.poll())
            time.sleep(.5)
            self.assertEqual(worker(reader.poll(), "soon")["state"], "stopped")
            self.assertEqual(reader.counts()["running"], 1)
            append(self.sub / "agent-old.jsonl", call(now + 600))
            self.assertEqual(worker(reader.poll(), "old")["state"], "running")

    def test_parent_ignores_stdout_and_finds_escaped_and_torn_notifications(self):
        row = dict(type="user", sessionId="orchard", timestamp=1200)
        ordinary = dict(row, toolUseResult=dict(stdout="x"*8192))
        notice = dict(row, toolUseResult=dict(agentId="sprout", status="failed"))
        text = "<task-notification><task-id>other</task-id><status>completed</status></task-notification>"
        escaped = json.dumps(dict(row, message=dict(content=text))).replace("<", r"\u003c").encode()+b"\n"
        encoded = json.dumps(notice).replace("agentId", r"agent\u0049d").encode()+b"\n"
        append(self.main, *([ordinary]*100), encoded, escaped[:-3])
        parent = crew._Transcript("orchard")
        with patch("crew._decode", wraps=crew._decode) as decode:
            parent.refresh(self.main)
            self.assertEqual(decode.call_count, 1)
        self.assertEqual(dict(parent.notices), {"sprout": [(1200, "failed")]})
        append(self.main, escaped[-3:], dict(row, toolUseResult=dict(agentId="new", status="failed")))
        parent.refresh(self.main)
        self.assertEqual(parent.notices["other"], [(1200, "done")])
        self.assertEqual(parent.notices["new"], [(1200, "failed")])
        self.main.rename(self.home / "rotated")
        append(self.main, dict(row, message=dict(content=text)))
        parent.refresh(self.main)
        self.assertEqual(dict(parent.notices), {"other": [(1200, "done")]})

    def test_queued_notifications_finish_agents_and_allow_resume(self):
        agents = dict(leaf="failed", twig="cancelled", root="completed")
        row = dict(type="assistant", timestamp=1100, message=dict(content="started"))
        for agent in agents:
            write(self.sub / f"agent-{agent}.meta.json", dict(agentType="Explore", name=agent, toolUseId=agent+"-call"))
            append(self.sub / f"agent-{agent}.jsonl", row)
        reader = self.reader()
        self.assertEqual(len(reader.poll()["workers"]), 3)
        def notice(key, status):
            return f"<task-notification><tool-use-id>{key}-call</tool-use-id><status>{status}</status></task-notification>"
        queued = dict(type="queued_command", commandMode="task-notification", prompt=notice("leaf", "completed"))
        for altered in (dict(isMeta=True), dict(origin=dict(kind="human")), dict(commandMode="prompt")):
            append(self.main, dict(type="attachment", timestamp=1150, attachment=queued | altered))
        self.assertIsNone(reader.poll())
        for agent, status in agents.items():
            text = notice(agent, status)
            append(self.main, dict(type="attachment", timestamp=1200, attachment=dict(
                queued, prompt=text if agent == "leaf" else [dict(type="text", text=text)])))
        message = reader.poll() or reader._last
        self.assertEqual({w["id"]: w["state"] for w in message["workers"]},
                         dict(leaf="failed", twig="stopped", root="done"))
        for agent in agents:
            append(self.sub / f"agent-{agent}.jsonl", dict(row, timestamp=1300))
        self.assertEqual([(w["state"], w["round"]) for w in reader.poll()["workers"]], [("running", 2)]*3)

    def test_parent_notifications_and_appends(self):
        self.populate()
        reader = self.reader()
        reader.poll()
        transcript = self.sub / "agent-mound.jsonl"
        row = dict(type="assistant", timestamp=1170, message=dict(stop_reason="tool_use", content=[
            dict(type="tool_use", name="Bash", input={"command": "make check"})]))
        append(transcript, json.dumps(row).encode())
        self.assertIsNone(reader.poll())
        append(transcript, b"\n")
        self.assertEqual(worker(reader.poll(), "mound")["activity"], "运行 make")
        text = ("<task-notification>\n<task-id>alias</task-id><tool-use-id>mound-call</tool-use-id>"
                "<status>failed</status><result>PRIVATE_NOTIFICATION</result></task-notification>")
        append(self.main, dict(type="user", timestamp=1190, sessionId="other", message=dict(content=text)))
        self.assertIsNone(reader.poll())
        append(self.main, dict(type="user", timestamp=1200, sessionId="orchard", message=dict(content=text)))
        native = worker(reader.poll(), "mound")
        self.assertEqual((native["state"], native["endedAt"]), ("failed", 1200))
        self.assertNotIn("PRIVATE_", json.dumps(reader.detail("mound")))
        self.assertIsNone(reader.poll())

    def test_terminal_outcomes_and_answered_question(self):
        self.job("old", completedAt=1500, report=dict(status="failed"))
        self.job("paused", status="needs_input", completedAt=1600,
                 result=dict(structured=dict(summary="等主会话选择。", question="先看哪块田？")))
        self.job("resumed", phase="needs_answer", pendingQuestion=dict(text="浇水吗？", answer="不用"))
        reader = self.reader()
        message = reader.poll()
        self.assertEqual(worker(message, "job-old")["state"], "failed")
        self.assertEqual(worker(message, "job-paused")["state"], "waiting")
        self.assertEqual(worker(message, "job-paused")["question"], "先看哪块田？")
        resumed = worker(message, "job-resumed")
        self.assertEqual(resumed["state"], "running")
        self.assertNotIn("question", resumed)

    def test_malformed_files_are_local_and_recover(self):
        path = self.job("torn")
        path.write_bytes(b'{"id":"to')
        self.job("other", activity=[None, 42, {"type": []}], request=5, usage="unknown",
                 report=[], unknownField="PRIVATE_EXTRA", threadId=[], currentItem=7, question={"text": []})
        self.job("weird", status={"future": "running"})
        self.job("foreign", sessionId="elsewhere")
        write(self.sub / "agent-bad.meta.json", [1, 2, 3])
        append(self.journal, b'{"type":"run_started"')
        reader = self.reader()
        self.assertEqual([w["id"] for w in reader.poll()["workers"]], ["job-other"])
        self.job("torn", status="completed")
        self.assertEqual(len(reader.poll()["workers"]), 2)
        # Half written: what was known stays, so nothing new is said.
        path.write_bytes(b"{")
        self.assertIsNone(reader.poll())
        self.assertIsNone(reader.poll())
        self.job("torn", status="failed", result={"structured": {"summary": []}})
        self.assertEqual(worker(reader.poll(), "job-torn")["state"], "failed")
        path.rename(self.home / "retired.json")
        self.assertEqual(len(reader.poll()["workers"]), 1)

    def test_unchanged_files_stay_closed_and_new_markers_discover_old_workspaces(self):
        self.populate()
        for n in range(20):
            self.job(f"past{n}", f"archive{n}", sessionId="other")
        reader = self.reader()
        reader.poll()
        reader.detail("frond")  # the first explicit detail may load sealed records
        with patch.object(Path, "open", side_effect=AssertionError("read unchanged file")):
            self.assertIsNone(reader.poll())
            reader.detail("frond")
        path = self.job("tip", "archive17", status="running", agentName="Willow", createdAt=2300)
        write(self.duet / "sessions/orchard/tip.json", dict(jobFile=str(path)))
        self.assertEqual(worker(reader.poll(), "job-tip")["name"], "Willow")
        original = Path.open
        reads = []

        def tracked(file, *args, **kwargs):
            reads.append(file)
            return original(file, *args, **kwargs)

        self.job("tip", "archive17", status="completed", agentName="Willow", createdAt=2300)
        with patch.object(Path, "open", tracked):
            self.assertEqual(worker(reader.poll(), "job-tip")["state"], "done")
        self.assertEqual(reads, [path])

    def test_link_order_and_late_agent_id(self):
        self.job("z", status="completed", agentName="Willow")
        self.job("a", agentName="Willow", followUpOf="z")
        reader = self.reader()
        self.assertEqual(worker(reader.poll(), "job-z")["round"], 2)
        write(self.sub / "agent-fresh.meta.json", dict(agentType="fugato:codex-native",
              name="Willow", description="检查枝叶"))
        message = reader.poll()
        self.assertEqual(len(message["workers"]), 1)
        self.assertEqual(worker(message, "fresh")["round"], 2)

    def test_limits_and_privacy(self):
        for index in range(66):
            self.job(f"old{index}", status="completed", createdAt=index + 100)
        self.job("open", createdAt=1, pendingQuestion=dict(text="问" * 900))
        self.job("now", createdAt=2, title="苗" * 200, activity=[
            dict(type="agentMessage", at=k + 1, body="树" * 700) for k in range(123)] + [
            dict(type="agentMessage", at=201, text="\u001b[33mghp_" + "Z" * 30),
            dict(type="commandExecution", at=202, command="env FLAG=PRIVATE_VALUE pytest"),
            dict(type="reasoning", at=203, text="PRIVATE_REASONING"),
            dict(type="mcpToolCall", at=204, tool="measure", body="PRIVATE_TOOL_OUTPUT"),
            dict(type="agentMessage", at=205, text="枝" * 180 + "\n下一行")],
            questionHistory=[dict(text="什么颜色？", askedAt=125, answer="红色", answeredAt=126)])
        self.job("long", createdAt=999, status="completed",
                 result=dict(structured=dict(summary="果" * 1000), touchedFiles=[str(self.home / "leaves")]))
        reader = self.reader()
        message = reader.poll()
        self.assertEqual(len(message["workers"]), 60)
        self.assertEqual(reader.counts()["done"], 67)
        self.assertEqual({w["id"] for w in message["workers"][:2]}, {"job-now", "job-open"})
        self.assertEqual(len(worker(message, "job-now")["task"]), 120)
        self.assertEqual(len(worker(message, "job-open")["question"]), 500)
        self.assertEqual(len(worker(message, "job-long")["summary"]), 300)
        self.assertEqual(len(worker(message, "job-now")["activity"]), 160)
        self.assertEqual(reader.detail("job-long")["report"]["files"], ["~/leaves"])
        detail = reader.detail("job-now")
        self.assertEqual(len(detail["log"]), 120)
        self.assertEqual(max(len(item["text"]) for item in detail["log"]), 600)
        self.assertIn(dict(kind="answer", text="红色", at=126), detail["log"])
        self.assertIn(dict(kind="message", text="[已隐藏]", at=201), detail["log"])
        self.assertNotIn("PRIVATE_", json.dumps([detail, message]))

    def test_shared_checkout_uses_only_this_rounds_edits(self):
        workspace = self.home / "grove"
        own = str(workspace / "lib/tree.py")
        outside = str(self.home / "other/notes.txt")
        foreign = str(workspace / "drawings/plot.png")
        result = dict(structured={"summary": "已完成。"}, touchedFiles=[foreign])
        path = self.job("editor", workspaceRoot=str(workspace), status="completed",
                        report=dict(changedFilesShared=True, changedFilesNote="PRIVATE_NOTE"),
                        activity=[dict(type="fileChange", path=own, lifecycle="completed"),
                                  dict(type="fileChange", path=foreign, status="failed"),
                                  dict(type="fileChange", path=foreign, lifecycle="started")],
                        completedItems=[dict(type="fileChange", paths=["lib/tree.py", outside]),
                                        dict(type="fileChange", changes=[{"path": "lib/bark.py"}])])
        write(path.with_suffix(".result.json"), result)
        self.job("reader", status="completed", result=dict(result, changedFilesShared=True))
        self.job("patch", status="completed", request={"cwd": str(workspace)},
                 result=dict(result, changedFilesShared=True),
                 completedItems=[dict(type="fileChange", paths=[own])])
        self.job("solo", status="completed", workspaceRoot=str(workspace), result=result)
        reader = self.reader()
        reader.poll()
        self.assertEqual(reader.detail("job-editor")["report"]["files"],
                         ["lib/tree.py", "~/other/notes.txt", "lib/bark.py"])
        self.assertEqual(reader.detail("job-reader")["report"]["files"], [])
        self.assertEqual(reader.detail("job-patch")["report"]["files"], ["lib/tree.py"])
        self.assertEqual(reader.detail("job-solo")["report"]["files"], ["drawings/plot.png"])
        # A shared flag can arrive only in the sidecar, after the job itself.
        write(self.state / "east/jobs/solo.result.json", dict(result, changedFilesShared=True))
        reader.poll()
        self.assertEqual(reader.detail("job-solo")["report"]["files"], [])

    def test_command_labels_and_log(self):
        cases = [
            ("/bin/zsh -lc \"rg -n 'green leaves' src\"", "运行 rg", "rg -n 'green leaves' src"),
            ("bash -c 'cd \"tree beds\" && /bin/ls -l'", "运行 ls", 'cd "tree beds" && /bin/ls -l'),
            ("env -i HUE=PRIVATE_VALUE /bin/bash -c 'make check'", "运行 make", "make check"),
            ("/bin/zsh -lc 'cd grove && env FLAG=\"PRIVATE VALUE\" pytest -q'",
             "运行 pytest", "cd grove && pytest -q"),
            ('MODE=PRIVATE_VALUE "/opt/tool box/check" --dry-run', "运行 check",
             '"/opt/tool box/check" --dry-run'),
            ("zsh -lc 'export FLAG=PRIVATE_VALUE; cd work && LAST=PRIVATE_VALUE; cargo test'",
             "运行 cargo", "cd work && cargo test"),
            (r'/bin/bash -c "rg -F \"two words\" . "', "运行 rg", 'rg -F "two words" .'),
            ('/bin/zsh -lc "rg -n branch…', "运行 rg", "rg -n branch…"),
        ]
        reader = self.reader()
        for at, (command, label, logged) in enumerate(cases, 1001):
            with self.subTest(label=label):
                self.job("search", currentItem=dict(type="commandExecution", summary="shell command"),
                         activity=[dict(type="commandExecution", command=command, at=at)])
                self.assertEqual(worker(reader.poll(), "job-search")["activity"], label)
                self.assertEqual(reader.detail("job-search")["log"],
                                 [dict(at=at, kind="command", text=logged)])

    def test_short_activity_labels(self):
        reader = self.reader()
        for event, label in [
            (dict(type="fileChange", path="orchard/beds.py"), "修改 beds.py"),
            (dict(type="mcpToolCall", tool="forecast"), "forecast"),
            (dict(type="agentMessage", body="叶片数已核对。现在检查花期。"), "叶片数已核对。"),
            (dict(type="agentMessage", body="Checked beds.py. Next up is soil."), "Checked beds.py."),
        ]:
            self.job("short", activity=[event])
            self.assertEqual(worker(reader.poll(), "job-short")["activity"], label)
        self.assertEqual(reader.detail("job-short")["log"][0]["text"], event["body"])

    def test_claude_activity_and_command_log(self):
        write(self.sub / "agent-north.meta.json", dict(agentType="Explore", description="查看北坡"))
        transcript = self.sub / "agent-north.jsonl"
        reader = self.reader()
        for name, args, label in [
            ("Read", dict(file_path="/grove/map.txt"), "读取 map.txt"),
            ("Edit", dict(file_path="src/tree.py", new_string="PRIVATE_PATCH"), "修改 tree.py"),
            ("Bash", dict(command="bash -c 'cd grove && T=PRIVATE_VALUE git diff'"), "运行 git"),
        ]:
            append(transcript, dict(type="assistant", timestamp=1200, message=dict(
                content=[dict(type="tool_use", name=name, input=args)])))
            self.assertEqual(worker(reader.poll(), "north")["activity"], label)
        detail = reader.detail("north")
        self.assertEqual(detail["log"][-1]["text"], "cd grove && git diff")
        self.assertNotIn("PRIVATE_", json.dumps(detail))
        append(transcript, dict(type="assistant", timestamp=1300, message=dict(
            content=[dict(type="text", text="已读完地图！接下来看坡度。")])))
        self.assertEqual(worker(reader.poll(), "north")["activity"], "已读完地图！")

    def test_shared_inventory(self):
        for i in range(40):
            self.job(f"archive{i}", f"field{i}", sessionId="archive")
        self.job("east")
        self.job("west", "west", sessionId="cherry")
        orchard = self.reader()
        self.assertEqual(len(orchard.poll()["workers"]), 1)
        cherry = self.reader("cherry")
        with patch("crew._job_files", wraps=crew._job_files) as inventory:
            self.assertEqual(worker(cherry.poll(), "job-west")["name"], "west")
            self.assertEqual(inventory.call_count, 0)
        self.job("west", "west", status="completed", sessionId="cherry")
        self.assertEqual(worker(cherry.poll(), "job-west")["state"], "done")
        self.assertIsNone(orchard.poll())

    def test_shared_round_still_sees_in_place_adoption(self):
        paths = [self.job(str(i), status="completed") for i in range(100)]
        readers = [self.reader(x) for x in ("orchard", "another", "cedar", "oak")]

        def poll():
            inventory = Crew.Inventory({"orchard", "another", "cedar", "oak"})
            for reader in readers:
                reader.poll(inventory)
            return [r.counts()["done"] for r in readers]

        self.assertEqual(poll(), [100, 0, 0, 0])
        with patch("crew._stamp", wraps=crew._stamp) as stamp:
            self.assertEqual(poll(), [100, 0, 0, 0])
            self.assertEqual(sum(c.args[0] in paths for c in stamp.call_args_list), 100)
        self.job("88", status="completed", sessionId="another")
        self.assertEqual(poll(), [99, 1, 0, 0])
        self.job("88", status="completed", sessionId="orchard")
        self.assertEqual(poll(), [100, 0, 0, 0])

    def test_foreign_history_over_4096(self):
        for i in range(4200):
            self.job(str(i), sessionId="another", status="completed")
        reader = self.reader()
        self.assertFalse(reader.poll()["workers"])
        with patch("crew._json", wraps=crew._json) as reads:
            self.assertIsNone(reader.poll())
            self.assertEqual(reads.call_count, 0)
        self.job("7", status="completed")
        self.assertEqual(reader.poll()["workers"][0]["id"], "job-7")

    def test_unindexed_ownership_before_decode(self):
        foreign = set()
        for i in range(850):
            path = self.job(f"old{i}", f"field{i % 250}", sessionId=f"past{i}",
                            request=dict(prompt="orchard"), activity=[dict(text="foreign activity")])
            foreign.add(path)
            write(path.with_suffix(".result.json"), dict(summary="foreign result"))
        for i in range(3):
            path = self.job(f"mine{i}", f"field{i}", status="completed")
            write(path.with_suffix(".result.json"), dict(summary="Owned report"))
        append(self.state / "field7/runs/winter/journal.jsonl",
               dict(type="run_started", sessionId="past7", goal="Winter", recordedAt=1000),
               dict(type="criteria", criteria=["foreign criterion"]))
        append(self.journal, *self.sample["journal"])
        opened, decoded = [], []
        original, decode = Path.open, crew._decode

        def track(path, *args, **kwargs):
            opened.append(path)
            return original(path, *args, **kwargs)

        def checked(data):
            decoded.append(data)
            return decode(data)

        with patch.object(Path, "open", track), patch.object(crew, "_decode", checked):
            reader = self.reader()
            start = perf_counter_ns()
            message = reader.poll()
            print(f"unindexed / 250 workspaces / 850 foreign / 3 owned   {(perf_counter_ns()-start)/1e6:.3f} ms")
            self.assertEqual([w["summary"] for w in message["workers"]], ["Owned report"]*3)
            self.assertEqual(message["run"]["goal"], self.sample["expected"]["run"]["goal"])
            self.assertFalse(any(b"foreign" in data or b"past7" in data for data in decoded))
            self.assertFalse({p.with_suffix(".result.json") for p in foreign}.intersection(opened))
            opened.clear()
            self.assertFalse(self.reader("none").poll()["workers"])
            self.assertFalse(opened)
            other = self.reader("past7")
            chosen = other.poll()
            self.assertEqual(worker(chosen, "job-old7")["summary"], "foreign result")
            self.assertEqual(chosen["run"]["goal"], "Winter")
            self.assertEqual(len(foreign.intersection(opened)), 1)
            self.assertIsNone(reader.poll())

    def test_unindexed_adoption_in_a_previously_unrelated_folder(self):
        for i in range(24):
            self.job(f"old{i}", f"field{i}", sessionId="another", status="completed")
        reader = self.reader()
        self.assertFalse(reader.poll()["workers"])
        for i in range(24):
            path = self.state / f"field{i}/jobs/old{i}.json"
            stamp = path.stat()
            path.write_bytes(path.read_bytes().replace(b'"another"', b'"orchard"'))
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(len(reader.poll()["workers"]), 24)
        self.job("old7", "field7", sessionId="another", status="completed")
        self.assertEqual(len(reader.poll()["workers"]), 23)
        self.assertEqual(len(self.reader("another").poll()["workers"]), 1)

    def test_unindexed_escaped_and_nested_session_ids(self):
        path = self.job("leaf", request=dict(sessionId="winter"))
        path.write_bytes(path.read_bytes().replace(b'"sessionId": "orchard"', br'"sess\u0069onId": "orch\u0061rd"'))
        self.job("snow", sessionId="winter", request=dict(sessionId="orchard"))
        self.job("many", activity=[dict(sessionId=f"other{n}") for n in range(20)])
        self.job("wrong", id="other")
        row = json.dumps(self.sample["journal"][0]).replace("orchard", r"orch\u0061rd")
        append(self.journal, row.encode()+b"\n")
        self.assertFalse(self.reader("absent").poll()["workers"])
        message = self.reader().poll()
        self.assertCountEqual([w["id"] for w in message["workers"]], ["job-leaf", "job-many"])
        self.assertEqual(message["run"]["goal"], self.sample["expected"]["run"]["goal"])
        self.assertEqual([w["id"] for w in self.reader("winter").poll()["workers"]], ["job-snow"])

    def test_only_detail_expands_logs_and_reports(self):
        self.populate()
        for i in range(75):
            self.job(f"closed{i}", status="completed", activity=[dict(type="agentMessage", text="收工")],
                     result=dict(structured=dict(summary="整理完成。")))
        reader = self.reader()
        with (patch("crew._activity", wraps=crew._activity) as activity,
              patch("crew._report", wraps=crew._report) as report):
            self.assertEqual(len(reader.poll()["workers"]), 60)
            self.assertEqual((activity.call_count, report.call_count), (0, 0))
            self.assertEqual(reader.detail("job-closed0")["report"]["summary"], "整理完成。")
            self.assertEqual(activity.call_count, 1)
            self.assertEqual(report.call_count, 1)

    def test_prune_retired_sources(self):
        self.populate()
        reader = self.reader()
        reader.poll()
        reader.detail("frond")
        native = weakref.ref(reader._claude.logs[self.sub / "agent-mound.jsonl"])
        self.sub.rename(self.home / "retired-agents")
        (self.state / "east").rename(self.home / "retired-east")
        (self.state / "west/jobs/blue3.json").rename(self.home / "retired-job.json")
        (self.state / "west/jobs/blue3.result.json").rename(self.home / "retired-result.json")
        reader.poll()
        gc.collect()
        self.assertIsNone(native())
        self.assertEqual(reader.detail("frond"), dict(log=[], report=None))
        self.assertEqual(reader.counts(), dict(running=0, waiting=1, done=1, failed=0))
        store = reader._stores[0]
        self.assertNotIn(self.state / "east", store.discovery.folders)
        self.assertFalse(any("blue3" in str(p)
                             for p in store.discovery.folders[self.state / "west"].cache.entries))

    def test_native_resume(self):
        self.populate()
        transcript = self.sub / "agent-water.jsonl"
        notice = "<task-notification><task-id>water</task-id><status>completed</status></task-notification>"
        append(self.main, dict(type="user", timestamp=999, message=dict(content=notice)))
        reader = self.reader()
        self.assertEqual(worker(reader.poll(), "water")["state"], "done")
        def work(at):
            append(transcript, dict(type="assistant", timestamp=at, message=dict(stop_reason="tool_use",
                   content=[dict(type="tool_use", name="Read", input=dict(file_path="pond.md"))])))
        work(1200)
        resumed = worker(reader.poll(), "water")
        self.assertEqual((resumed["state"], resumed["round"], resumed["roundAt"]), ("running", 2, 1200))
        self.assertNotIn("endedAt", resumed)
        work(1210)
        self.assertEqual(worker(reader.poll(), "water")["round"], 2)
        append(self.main, dict(type="user", timestamp=1250, message=dict(content=notice)))
        self.assertEqual(worker(reader.poll(), "water")["state"], "done")
        work(1300)
        self.assertEqual(worker(reader.poll(), "water")["round"], 3)
        cold = worker(self.reader().poll(), "water")
        self.assertEqual((cold["state"], cold["round"], cold["roundAt"]), ("running", 3, 1300))

    def test_native_resume_after_history_rotation(self):
        write(self.sub / "agent-brook.meta.json", dict(agentType="Explore", description="测水深", finished=True))
        append(self.main, dict(type="user", timestamp=500, toolUseResult=dict(agentId="brook", status="completed")))
        transcript = self.sub / "agent-brook.jsonl"
        append(transcript, dict(type="assistant", timestamp=800, message=dict(
            id="new", content=[dict(type="tool_use", name="Read", input=dict(file_path="height.txt"))])))
        reader = self.reader()
        resumed = worker(reader.poll(), "brook")
        self.assertEqual((resumed["state"], resumed["round"]), ("running", 2))
        for at, kind in ((900, "thinking"), (910, "text")):
            append(transcript, dict(type="assistant", timestamp=at, message=dict(
                id="final", stop_reason="end_turn", content=[dict(type=kind, text="测完了。")])))
        final = worker(reader.poll(), "brook")
        self.assertEqual((final["state"], final["round"], final["endedAt"]), ("done", 2, 910))

    def test_clock_jumps_and_wake_grace(self):
        self.job("near", pid=12345, leaseExpiresAt=5000)
        self.job("expired", pid=12345, leaseExpiresAt=1500)
        reader = self.reader()
        def poll(wall, elapsed):
            with (patch("crew.time.time_ns", return_value=wall * 1_000_000),
                  patch("crew._elapsed", return_value=elapsed, create=True),
                  patch("crew._gone", return_value=True)):
                return reader.poll()
        first = poll(2000, 100)
        self.assertEqual(worker(first, "job-expired")["state"], "stopped")
        self.assertEqual(worker(first, "job-near")["state"], "running")
        self.assertIsNone(poll(86402000, 200))
        self.job("near", pid=12345, leaseExpiresAt=5000, phase="verifying")
        self.assertIsNone(poll(86402100, 250))
        self.job("expired", pid=12345, leaseExpiresAt=1500, phase="editing")
        self.assertIsNone(poll(1000, 300))
        self.assertIsNone(poll(122000, 120100))  # first poll after sleep
        self.assertIsNone(poll(123000, 121100))
        self.assertEqual(worker(poll(128000, 126100), "job-near")["state"], "stopped")
        self.assertIsNone(poll(800, 126200))

    def test_read_only_never_claims_files(self):
        self.job("observer", status="completed", sandbox="read-only",
                 activity=[dict(type="fileChange", path="foreign.py")],
                 result=dict(structured=dict(summary="已查看"), touchedFiles=["foreign.py"]))
        reader = self.reader()
        reader.poll()
        self.assertEqual(reader.detail("job-observer")["report"]["files"], [])

    def test_busy_poll(self):
        reader = self.reader()
        event = dict(type="commandExecution", lifecycle="completed", status="completed",
                     command="rg -n soil plants", at=1200)
        actions = [dict(event, seq=n) for n in range(120)]
        changed, idle = [], []
        for i in range(16):
            actions[-1]["at"] = 1300 + i
            for n in range(30):
                self.job(f"busy{n}", activity=actions)
            start = perf_counter_ns()
            message = reader.poll()
            elapsed = (perf_counter_ns() - start) / 1e6
            self.assertEqual(len(message["workers"]), 30)
            if i:
                changed.append(elapsed)
            for _ in range(5):
                start = perf_counter_ns()
                self.assertIsNone(reader.poll())
                idle.append((perf_counter_ns() - start) / 1e6)
        print(f"30 workers x 120 events, median   all changed {median(changed):.3f} ms"
              f"   unchanged {median(idle):.3f} ms")
        self.assertLess(median(changed), 5)
        self.assertLess(median(idle), 0.3)

    def test_soak(self):
        for n in range(500):
            self.job(f"finished{n}", status="completed", result=dict(structured=dict(summary="完成。")))
        for n in range(5):
            self.job(f"active{n}")
        reader = self.reader()
        def retained():
            gc.collect()
            snapshot = tracemalloc.take_snapshot().filter_traces([tracemalloc.Filter(True, crew.__file__)])
            return sum(trace.size for trace in snapshot.traces)

        tracemalloc.start()
        try:
            reader.poll()
            self.job("active0", activityTotals=dict(toolUses=0))
            for _ in range(150):
                reader.poll()
            module = [retained()]
            before = tracemalloc.get_traced_memory()[0]
            samples = []
            for i in range(10000):
                if i % 100 == 0:
                    self.job("active0", activityTotals=dict(toolUses=i))
                reader.poll()
                if (i + 1) % 2500 == 0:
                    module.append(retained())
                    samples.append(tracemalloc.get_traced_memory()[0])
            print("500 done / 5 active / 10000 polls, retained bytes", before, *samples)
            print("crew.py retained bytes", *module)
            self.assertLess(max(module) - min(module), 8192)
            self.assertLess(max(samples) - before, 128 * 1024)
            self.assertEqual(reader.counts(), dict(running=5, waiting=0, done=500, failed=0))
        finally:
            tracemalloc.stop()

    def test_hot_poll(self):
        for n in range(300):
            self.job(f"closed{n}", f"ws{n % 40}", sessionId="past", status="completed")
        for n in range(12):
            self.job(f"active{n}", f"ws{n % 2}")
        reader = self.reader()
        self.assertEqual(len(reader.poll()["workers"]), 12)
        idle, changed = [], []
        for n in range(30):
            start = perf_counter_ns()
            self.assertIsNone(reader.poll())
            idle.append((perf_counter_ns() - start) / 1e6)
            self.job("active4", "ws0", activityTotals={"toolUses": n}, request={"prompt": "x" * 150000})
            start = perf_counter_ns()
            message = reader.poll()
            changed.append((perf_counter_ns() - start) / 1e6)
            self.assertEqual(worker(message, "job-active4")["tools"], n)
        print(f"300 old jobs / 40 workspaces / 12 active, median of 30 polls"
              f"   unchanged {median(idle):.3f} ms   one changed {median(changed):.3f} ms")
        self.assertLess(median(idle), 5)
        self.assertLess(median(changed), 20)


def real(sid):
    home = Path.home()
    roots = Roots([home / ".claude"], [], [], home)
    with closing(Crew(sid, roots, [home / ".claude/codex-isolated/duet"])) as reader:
        message = reader.poll()
        for w in message["workers"]:
            name = w["name"] if w["name"] != w["task"] else "Claude" if w["backend"] == "claude" else w["backend"]
            print(name, w["state"], w["round"], w.get("verdict", "-"))
        print(json.dumps(reader.counts()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--real")
    args, other = parser.parse_known_args()
    if args.real:
        real(args.real)
    else:
        unittest.main(argv=[sys.argv[0], *other])
