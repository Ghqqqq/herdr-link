"""python3 -I -B mac/bridge/tests/run_crew_agy.py

sample.json pairs index.json with loadJob() after StateStore.saveJob() in an
empty temporary Anti-Fugato directory. All identifiers and events are invented.
"""
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import crew_agy
from crew_agy import AgyCrew
from crews import session_id
from feed import Roots
from run_feed import agy_call, agy_result, pb

T = 1893456000000
EMPTY = dict(log=[], report=None)
SAMPLE = json.loads((HERE / "crew_agy_fixtures/sample.json").read_bytes())


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def active(ident="pear", sid="orchard", status="running"):
    job = deepcopy(SAMPLE["job"])
    job.update(id=ident, workerName=ident.capitalize(), status=status, turnCount=1,
               conversation=dict(id=sid, rootId=sid), conversationRoots=[sid],
               activity=job["activity"][:2], commandsRan=[], touchedFiles=[],
               summary=None, completedAt=None, usage=None, startedAt=T, updatedAt=T+2000)
    job["owner"]["pid"] = os.getpid()
    if status == "needs_answer":
        job["pendingQuestion"] = {k: v for k, v in job["answeredQuestions"][0].items()
                                  if k not in ("answer", "answeredAt")}
        job["pendingQuestion"]["expiresAt"] = T+600_000
        job["activity"].append(SAMPLE["job"]["activity"][2])
    job["answeredQuestions"] = []
    return job


def save(folder, *jobs):
    index = deepcopy(SAMPLE["index"])
    index["jobs"] = []
    for job in jobs:
        write(folder / "jobs" / (job["id"] + ".json"), job)
        fields = SAMPLE["index"]["jobs"][0]
        row = {k: job[k] for k in fields if k in job}
        row["owner"] = {k: job["owner"][k] for k in ("instanceId", "pid")}
        index["jobs"].append(row)
    write(folder / "index.json", index)


def heartbeat(folder, job, **changes):
    owner = job["owner"]
    path = folder / "instances" / (owner["instanceId"] + ".json")
    write(path, dict(owner, heartbeatAt=time.time_ns() // 1_000_000) | changes)
    return path


def trajectory(root, sid, status=3):
    path = root / "conversations" / (sid + ".db")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.executescript("""
            pragma user_version=1;
            create table trajectory_meta(trajectory_id text primary key, cascade_id text);
            create table steps(idx integer primary key, step_type integer, status integer,
                               step_payload blob, step_format integer);
        """)
        db.execute("insert into trajectory_meta values('seed',?)", (sid,))
        call = agy_call("test", "run_command", CommandLine="env GARDEN=hidden-var pytest")
        for idx, (kind, state, content) in enumerate([
                (101, 3, pb((114, pb((1, "hidden instructions"))))),
                (15, 3, pb((20, pb((7, call), (3, "hidden thoughts"))))),
                (132, 3, pb((140, agy_result("RunCommand", pb((1, 1)))))),
                (15, status, pb((20, pb((8, "One branch needs pruning."), (3, "hidden thoughts")))))]):
            meta = pb((1, pb((1, T // 1000 + idx))), (3, 5 if idx == 0 else 2), (12, "spring"))
            if kind == 132:
                meta += pb((4, call))
            payload = pb((1, kind), (4, state), (5, meta)) + content
            db.execute("insert into steps values(?,?,?,?,0)", (idx, kind, state, payload))
    return path


def summaries(root, *rows):
    db = sqlite3.connect(root / "conversation_summaries.db", autocommit=True)
    db.executescript("""
        pragma user_version=3;
        pragma journal_mode=wal;
        create table conversation_summaries(conversation_id text primary key, parent_conversation_id,
                agent_name, title, status, last_modified_time);
    """)
    db.executemany("insert into conversation_summaries values(?,?,?,'',?,?)", [
        (child, parent, name, "CASCADE_RUN_STATUS_" + state, T+4000) for child, parent, name, state in rows])
    return db


class TestAgy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "cli"
        self.folder = self.root / "plugin_data/anti-fugato"
        self.index = self.folder / "index.json"
        self.job = deepcopy(SAMPLE["job"])
        self.path = self.folder / "jobs" / (self.job["id"] + ".json")
        self.reader = self.open()

    def open(self, sid="orchard"):
        reader = AgyCrew(sid, Roots([], [], [self.root, self.home / "app"], self.home))
        self.addCleanup(reader.close)
        return reader

    def test_same_identifier_different_agents(self):
        pane = dict(kind="agy", agent_session=dict(kind="id", value="orchard"))
        agy = session_id(pane)
        self.assertTrue(agy)
        self.assertNotEqual(agy, session_id(dict(pane, kind="claude")))
        self.assertEqual(session_id(dict(pane, kind="codex")), ("codex", "orchard"))
        for agent in ("shell", "other"):
            self.assertIsNone(session_id(dict(pane, kind=agent)))
        for ref in (None, dict(kind="path", value="/garden/orchard.db"),
                    dict(kind="id", value="orchard", agent="claude")):
            self.assertIsNone(session_id(dict(pane, agent_session=ref)))

    def test_commands_belong_to_the_latest_turn(self):
        job = self.job
        job["activity"].extend([dict(type="continued", turnNumber=3, ts=T+16000),
                                dict(type="turn_completed", ts=T+17000)])
        job.update(turnCount=3, startedAt=T+16000, completedAt=T+17000, summary="No changes.")
        save(self.folder, job)
        key = self.reader.poll()["workers"][0]["id"]
        self.assertEqual(self.reader.detail(key)["report"], dict(summary="No changes.", files=[],
                         commands=0, failedCommands=0, unresolvedCommands=0, checks=0, failedChecks=0))
        job["activity"] = []  # the writer evicted the turn boundary
        save(self.folder, job)
        self.reader.poll()
        report = self.reader.detail(key)["report"]
        self.assertEqual((report["commands"], report["failedCommands"], report["cumulative"]), (2, 1, True))
        for index, command in enumerate(job["commandsRan"]):
            command["turnNumber"] = index + 2
        save(self.folder, job)
        self.reader.poll()
        report = self.reader.detail(key)["report"]
        self.assertEqual((report["commands"], report["failedCommands"]), (1, 0))
        self.assertNotIn("cumulative", report)

    def test_turn_ids_after_the_boundary_has_been_evicted(self):
        job = self.job
        job["activity"] = [dict(type="command", turnId=job["turnId"], itemId="x", exitCode=0)]
        job["commandsRan"] = [dict(id="prior", turnId="old", exitCode=1),
                              dict(id="x", turnId=job["turnId"], exitCode=0)]
        job["touchedFiles"] = [dict(path="old.py", turnId="old"), dict(path="now.py", turnId=job["turnId"])]
        save(self.folder, job)
        key = self.reader.poll()["workers"][0]["id"]
        report = self.reader.detail(key)["report"]
        self.assertEqual(report["files"], ["now.py"])
        self.assertEqual((report["commands"], report["failedCommands"]), (1, 0))
        self.assertNotIn("cumulative", report)

    def test_writer_sample(self):
        write(self.index, SAMPLE["index"])
        write(self.path, self.job)
        self.assertEqual(self.reader.poll(), dict(run=None, workers=[dict(
            id="job-job_plum_123abc", name="Plum", backend="codex", task="Inspect the orchard",
            model="test-model", effort="high", state="done", startedAt=T+1000, roundAt=T+8000,
            endedAt=T+15000, round=2, summary=self.job["summary"], tokens=395)]))
        detail = self.reader.detail("job-job_plum_123abc")
        self.assertEqual([x["kind"] for x in detail["log"]],
                         ["message", "question", "answer", "tool", "command", "edit", "command", "report"])
        self.assertEqual(detail["log"][4], dict(kind="command", text="python3 check.py", at=T+11000))
        self.assertEqual(detail["report"], dict(summary=self.job["summary"], files=["tree.py"],
                                               commands=2, failedCommands=1, unresolvedCommands=0,
                                               checks=1, failedChecks=1))
        self.assertNotIn("hidden", json.dumps(detail))
        self.assertIsNone(self.reader.poll())
        self.assertFalse(self.open("sprout").poll()["workers"])
        self.assertFalse(self.open("other").poll()["workers"])

    def test_states_roundtable_and_limits(self):
        jobs = [active("worker" + str(i), status=s) for i, s in enumerate(
            ("running", "queued", "needs_answer", "failed", "cancelled", "completed"))]
        jobs[0].update(kind="roundtable", workerName="Oak", prompt=" \n\t", role="reviewer",
                       roundtable=dict(roomId="garden", memberName="Oak"),
                       activity=[dict(type="command_start", ts=T+2000, command="env TOKEN=hidden pytest")])
        jobs[1]["activity"] = [dict(type="tool", ts=T+100, summary="读" * 180)]
        jobs[2]["pendingQuestion"]["question"] = "问" * 600
        jobs[3].update(summary="坏" * 800, completedAt=T+5000, prompt="\n\n" + "查" * 180)
        jobs[5]["activity"] = [dict(type="message", ts=T+i, summary=str(i)+"."*700) for i in range(500)]
        save(self.folder, *jobs)
        heartbeat(self.folder, jobs[0])
        w = {x["id"]: x for x in self.reader.poll()["workers"]}
        self.assertEqual(self.reader.counts(), dict(running=2, waiting=1, done=1, failed=1))
        self.assertEqual(w["job-worker0"]["name"], "Oak")
        self.assertEqual(w["job-worker0"]["task"], "reviewer")
        self.assertEqual(w["job-worker0"]["activity"], "运行 pytest")
        self.assertEqual(w["job-worker0"]["activityAt"], T+2000)
        self.assertEqual(w["job-worker1"]["activity"], "排队中")
        self.assertNotIn("movedAt", w["job-worker1"])
        jobs[1]["status"] = "running"
        save(self.folder, *jobs)
        w = {x["id"]: x for x in self.reader.poll()["workers"]}
        self.assertEqual(len(w["job-worker1"]["activity"]), 160)
        self.assertEqual(len(w["job-worker2"]["question"]), 500)
        self.assertEqual(len(w["job-worker3"]["summary"]), 300)
        self.assertEqual(len(w["job-worker3"]["task"]), 120)
        self.assertEqual(w["job-worker4"]["state"], "stopped")
        log = self.reader.detail("job-worker5")["log"]
        self.assertEqual(len(log), 120)
        self.assertEqual(log[0]["at"], T+380)
        self.assertTrue(all(len(e["text"]) == 600 for e in log))
        save(self.folder, *jobs, *(active("z"+str(i), status="completed") for i in range(80)))
        workers = self.reader.poll()["workers"]
        self.assertEqual(len(workers), 60)
        self.assertEqual(self.reader.counts()["done"], 81)
        self.assertEqual([w["state"] for w in workers[:3]], ["running", "running", "waiting"])

    def test_adopted_job_and_replaced_detail(self):
        save(self.folder, self.job)
        worker = self.reader.poll()["workers"][0]["id"]
        self.assertTrue(self.reader.detail(worker)["log"])
        self.job.update(conversation=dict(id="branch", rootId="grove"), conversationRoots=["grove", "orchard"])
        self.job["commandsRan"].append(dict(command="hidden old command", exitCode=42))
        self.job["touchedFiles"].append(dict(path="/garden/hidden"))
        write(self.path, self.job)  # authoritative private file published before the index
        self.assertEqual(self.reader.detail(worker), EMPTY)
        self.assertFalse(self.reader.poll()["workers"])
        self.assertFalse(self.open("grove").poll()["workers"])
        save(self.folder, self.job)
        other = self.open("grove")
        self.assertEqual(other.poll()["workers"][0]["task"], "Follow up")
        self.assertFalse(self.open().poll()["workers"])
        detail = other.detail(worker)
        self.assertFalse(any(e["kind"] == "question" for e in detail["log"]))
        self.assertEqual(detail["report"]["commands"], 2)
        self.assertEqual(detail["report"]["checks"], 1)
        self.assertEqual(detail["report"]["failedChecks"], 1)
        self.assertEqual(detail["report"]["files"], ["tree.py"])
        self.assertNotIn("hidden", json.dumps(detail))
        write(self.index, dict(version=1, jobs=[]))
        self.assertEqual(other.detail(worker), EMPTY)
        self.assertFalse(other.poll()["workers"])

    def test_continue_resets_activity_and_one_heartbeat_per_owner(self):
        job = active()
        job.update(turnCount=2, startedAt=T+8000, conversation=None)
        second = active("plum")
        second["conversationRoots"] = []  # a rootId alone also identifies the driver
        save(self.folder, job, second)
        heartbeat(self.folder, job)
        with patch.object(crew_agy, "_gone", return_value=False) as gone:
            self.assertNotIn("activity", self.reader.poll()["workers"][0])
            self.assertEqual(gone.call_count, 1)
        job["activity"].append(SAMPLE["job"]["activity"][7])
        save(self.folder, job, second)
        self.assertIsNone(self.reader.poll())
        job["activity"].append(dict(type="message", ts=T+9000, summary="New activity"))
        save(self.folder, job, second)
        self.assertEqual(self.reader.poll()["workers"][0]["activity"], "New activity")
        log = self.reader.detail("job-pear")["log"]
        self.assertEqual([e["text"] for e in log], ["Looking at trees", "New activity"])

    def test_bad_records_and_links(self):
        self.assertFalse(self.reader.poll()["workers"])
        for version in (None, True, 2, "1"):
            write(self.index, dict(SAMPLE["index"], version=version))
            write(self.path, self.job)
            self.assertFalse(self.open().poll()["workers"])
        write(self.index, SAMPLE["index"])
        for replacement in ({"version": 2}, {"status": []}, {"id": "../x"}, {"workerName": {}},
                            {"conversation": None, "conversationRoots": []}, {"startedAt": "?"}):
            write(self.path, self.job | replacement)
            self.assertFalse(self.open().poll()["workers"])
        self.path.write_bytes(b"{")
        self.assertIsNone(self.reader.poll())
        with self.path.open("wb") as stream:
            stream.truncate(9 * 1024 * 1024)
        self.assertIsNone(self.reader.poll())
        good = self.home / "external"
        write(good, self.job)
        self.path.unlink()
        self.path.symlink_to(good)
        self.assertIsNone(self.reader.poll())
        write(self.path, self.job)
        self.assertTrue(self.reader.poll()["workers"])
        self.path.parent.rename(self.home / "elsewhere")
        self.path.parent.symlink_to(self.home / "elsewhere", target_is_directory=True)
        self.assertFalse(self.reader.poll()["workers"])
        self.index.write_bytes(b"")
        self.assertIsNone(self.reader.poll())

    def test_stat_first(self):
        job = active()
        save(self.folder, job, active("fig", "another"))
        heartbeat(self.folder, job)
        paths = []
        read = crew_agy._Files.json

        def watched(files, path, limit):
            paths.append(path.name)
            return read(files, path, limit)

        with patch.object(crew_agy._Files, "json", watched):
            self.reader.poll()
            self.assertEqual(paths, ["index.json", "pear.json", "abcd12345678.json"])
            paths.clear()
            self.assertIsNone(self.reader.poll())
            self.assertEqual(paths, [])
            path = self.folder / "jobs/pear.json"
            before = path.stat()
            write(path, dict(job, workerName="Leaf"))
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual(self.reader.poll()["workers"][0]["name"], "Leaf")
            self.assertEqual(paths, ["pear.json"])
            self.reader.detail("job-pear")
            self.reader.detail("job-pear")
            self.assertEqual(paths, ["pear.json", "pear.json"])
            self.assertEqual(self.reader.detail("job-fig"), EMPTY)

    def test_owner_exit_reuse_and_stale_confirmation(self):
        job = active(status="needs_answer")
        save(self.folder, job)
        beat = heartbeat(self.folder, job, heartbeatAt=T)
        with patch.object(crew_agy, "time") as clock:
            clock.time_ns.return_value = (T+90_000)*1_000_000
            clock.monotonic.return_value = 1
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "waiting")
            clock.time_ns.return_value = (T+500_000)*1_000_000
            clock.monotonic.return_value = 10
            self.assertIsNone(self.reader.poll())
            clock.monotonic.return_value = 49.9
            self.assertIsNone(self.reader.poll())
            heartbeat(self.folder, job, heartbeatAt=T+1000)  # a different stale observation
            self.assertIsNone(self.reader.poll())
            clock.monotonic.return_value = 90
            worker = self.reader.poll()["workers"][0]
            self.assertEqual(worker["state"], "stopped")
            self.assertNotIn("question", worker)
            heartbeat(self.folder, job, heartbeatAt=T+500_000)
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "waiting")
            with patch.object(crew_agy, "_gone", return_value=True):
                self.assertEqual(self.reader.poll()["workers"][0]["state"], "stopped")
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "waiting")
            heartbeat(self.folder, job, startedAt=T+1, heartbeatAt=T+500_000)
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "stopped")
            heartbeat(self.folder, job, pid=os.getpid()+1, heartbeatAt=T+500_000)
            self.assertIsNone(self.reader.poll())
            beat.write_bytes(b"{")
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "waiting")
            clock.monotonic.return_value = 130
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "stopped")
            heartbeat(self.folder, job, heartbeatAt=T+500_000)
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "waiting")
            beat.unlink()
            self.assertEqual(self.reader.poll()["workers"][0]["state"], "stopped")
            self.assertEqual(self.reader.counts(), dict(running=0, waiting=0, done=0, failed=0))

    def test_verified_native_children_and_wal(self):
        path = trajectory(self.root, "sprout")
        trajectory(self.root, "sibling")
        trajectory(self.root, "fork")
        trajectory(self.root, "failed", 4)
        for carrier in ("carrier", "carrier2"):     # only hands a job to Codex, which has a row of its own
            trajectory(self.root, carrier)
        with closing(summaries(self.root, ("sprout", "orchard", "Scout", "RUNNING"),
                               ("sibling", "other", "Scout", "RUNNING"),
                               ("fork", "orchard", "", "RUNNING"),
                               ("carrier", "orchard", "codex-worker", "RUNNING"),
                               ("carrier2", "orchard", "anti-fugato/codex-worker", "IDLE"),
                               ("failed", "orchard", "Helper", "IDLE"))) as db:
            before = set(self.root.rglob("*"))
            workers = self.reader.poll()["workers"]
            self.assertEqual([w["state"] for w in workers], ["running", "failed"])
            self.assertEqual(workers[0]["backend"], "gemini")
            self.assertEqual(workers[0]["name"], "Scout")
            self.assertEqual(workers[0]["startedAt"], T)
            self.assertEqual(workers[0]["activity"], "One branch needs pruning.")
            with patch.object(crew_agy, "database", side_effect=AssertionError):
                self.assertIsNone(self.reader.poll())
            db.execute("update conversation_summaries set status='CASCADE_RUN_STATUS_IDLE' "
                       "where conversation_id='sprout'")
            self.assertEqual(self.reader.poll()["workers"][1]["summary"], "One branch needs pruning.")
            detail = self.reader.detail("agy-sprout")
            self.assertEqual(detail["report"], dict(summary="One branch needs pruning.", files=[],
                                                   commands=1, failedCommands=1, unresolvedCommands=0,
                                                   checks=1, failedChecks=1))
            self.assertNotIn("hidden", json.dumps(detail))
            self.assertEqual([e["kind"] for e in detail["log"]], ["command", "report"])
            self.assertEqual(set(self.root.rglob("*")), before)
            db.execute("update conversation_summaries set parent_conversation_id='elsewhere'")
            self.assertEqual(self.reader.detail("agy-sprout"), EMPTY)
            self.assertFalse(self.reader.poll()["workers"])
            db.execute("update conversation_summaries set parent_conversation_id='orchard' "
                       "where conversation_id='sprout'")
            with closing(sqlite3.connect(path, autocommit=True)) as other:
                other.execute("update trajectory_meta set cascade_id='different'")
            self.assertIsNone(self.reader.poll())
            db.execute("pragma user_version=4")
            self.assertIsNone(self.reader.poll())


if __name__ == "__main__":
    unittest.main(verbosity=2)
