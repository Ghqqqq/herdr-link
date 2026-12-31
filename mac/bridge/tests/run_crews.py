"""The phone's crew roster and detail window, with synthetic records only."""
import copy
from pathlib import Path
from statistics import median
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import crew
from crew_agy import AgyCrew, CodexCrew
from crews import Reader
from feed import Roots
from run_crew import worker, write
from run_crew_agy import T, active, heartbeat, save
from run_crew_codex import at, event, rollout, spawn
from run_feed import item, meta
from run_worker import OTHER, crew_data, fixture
from wire import encode


class PhoneCrew(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.roots = Roots([], [self.home], [self.home], self.home)

    def job(self, name, **fields):
        write(self.home / "state/east/jobs" / (name + ".json"),
              dict(id=name, sessionId="orchard", createdAt=T, status="running") | fields)

    def reader(self):
        reader = crew.Crew("orchard", self.roots, [self.home])
        self.addCleanup(reader.close)
        return reader

    def test_nine_workers_and_a_silent_command(self):
        rollout(self.home, "orchard", meta("orchard"))
        for n in range(9):
            sid = "leaf" + str(n)
            ms = 1000 if n == 2 else 3601000
            rollout(self.home, sid, spawn(sid), event(1, "task_started"),
                    at(ms, item("CommandExecution", "c", started=True, command=["pytest"])))
        reader = CodexCrew("orchard", self.roots)
        self.addCleanup(reader.close)
        rows = reader.poll()["workers"]
        self.assertEqual(len(rows), 9)
        self.assertEqual([w["id"] for w in rows if (T // 1000 + 3601) - w.get("movedAt", 0) >= 3600], ["leaf2"])
        self.assertTrue(all(w["activity"] == "运行 pytest" for w in rows))
        self.assertIsNone(reader.poll())

    def test_movement_ignores_lease_and_queue(self):
        self.job("old", updatedAt=T+3600000, currentItem=dict(type="commandExecution", command="pytest"),
                 activity=[dict(type="commandExecution", command="pytest", at=T+1000)])
        self.job("queued", status="queued", updatedAt=T+4000)
        self.job("unknown", updatedAt=T+4000)
        message = self.reader().poll()
        self.assertEqual(worker(message, "job-old").get("movedAt"), T//1000 + 1)
        self.assertNotIn("movedAt", worker(message, "job-unknown"))
        self.assertNotIn("movedAt", worker(message, "job-queued"))
        self.assertEqual(worker(message, "job-queued")["activity"], "排队中")

    def test_plugin_movement(self):
        folder = self.home / "plugin_data/anti-fugato"
        live, queued = active(), active("later", status="queued")
        live["activity"] = [dict(type="tool", ts=T+1000, summary="Read"), dict(type="steer", ts=T+5000)]
        undated = active("undated")
        undated["activity"] = [dict(type="tool", summary="Read")]
        save(folder, live, queued, undated)
        heartbeat(folder, live)
        reader = AgyCrew("orchard", self.roots)
        self.addCleanup(reader.close)
        message = reader.poll()
        self.assertEqual(worker(message, "job-pear").get("movedAt"), T//1000 + 1)
        self.assertNotIn("movedAt", worker(message, "job-later"))
        self.assertNotIn("movedAt", worker(message, "job-undated"))

    def test_index_is_authoritative_for_queue_and_question(self):
        self.job("queued", activity=[dict(type="tool", tool="Read", at=T+7)])
        self.job("asked", pendingQuestion=dict(id="q", text="Which tests?", askedAt=T+20, expiresAt=T+8000),
                 activity=[dict(type="question", questionId="q", text="Which", at=T+20)])
        index = self.home / "crew/orchard"
        write(index / "session.json", dict(v=1, sessionId="orchard", complete=True))
        for name, state, status, question in (("queued", "running", "queued", None),
                                               ("asked", "waiting", "running", dict(id="q", expiresAt=T+5000))):
            write(index / "jobs" / (name + ".json"), dict(v=1, sessionId="orchard", jobId=name, name=name,
                  backend="codex", createdAt=T, state=state, status=status, question=question,
                  jobFile=str(self.home / "state/east/jobs" / (name + ".json"))))
        reader = self.reader()
        message = reader.poll()
        self.assertEqual(worker(message, "job-asked")["asking"], dict(at=T+20, expiresAt=T+5000))
        self.assertEqual([e["text"] for e in reader.detail("job-asked")["log"]], ["Which tests?"])
        self.assertNotIn("movedAt", worker(message, "job-queued"))
        self.assertEqual(worker(message, "job-queued")["activity"], "排队中")

    def test_two_questions_answer_and_timeout(self):
        first = dict(id="q", callId="call", text="Which?", options=["One", "Two"], askedAt=T+1, expiresAt=T+6000)
        last = dict(id="r", text="Continue?", askedAt=T+2, expiresAt=T+3000)
        events = [dict(type="question", questionId="q", at=T+1, text="Which?")]
        self.job("first", pendingQuestion=first, activity=events)
        self.job("last", pendingQuestion=last)
        reader = self.reader()
        with patch("crew._elapsed", return_value=1000) as now, patch("crew.time.time_ns", return_value=(T+1000)*10**6):
            message = reader.poll()
            self.assertEqual(reader.counts()["waiting"], 2)
            self.assertEqual([e["text"] for e in reader.detail("job-first")["log"]], ["Which?"])
            self.assertEqual(worker(message, "job-first")["asking"], dict(at=T+1, expiresAt=T+6000, options=["One", "Two"]))
            self.job("first", pendingQuestion=first, questionHistory=[dict(first, answer="One", answeredAt=T+2000)],
                     activity=events + [dict(type="answer", callId="call", text="One", at=T+2000)])
            now.return_value = 2000
            self.assertEqual(worker(reader.poll(), "job-first")["state"], "running")
            log = reader.detail("job-first")["log"]
            self.assertEqual([e["text"] for e in log], ["Which?", "One"])
            self.assertEqual(log[0]["resolution"], "answered")
            now.return_value = 3000
            other = worker(reader.poll(), "job-last")
            self.assertEqual(other["state"], "running")
            self.assertNotIn("asking", other)
            self.assertEqual(reader.detail("job-last")["log"][0]["resolution"], "expired")
            self.assertEqual(reader.counts()["waiting"], 0)

    def test_detail_only_change_and_identical_questions(self):
        events = [dict(type="command", text="pytest", at=T+4000)]
        self.job("leaf", activity=events)
        reader = Reader(("claude", "orchard"))
        reader.handle = self.reader()
        reader.read()
        first = reader.detail("job-leaf")
        question = dict(id="q", text="Again?", askedAt=T+10, answer="Yes", answeredAt=T+20)
        again = dict(id="r", text="Again?", askedAt=T+30, resolution="expired")
        self.job("leaf", activity=events, questionHistory=[question, again])
        self.assertIsNone(reader.read()[0])
        updated = reader.detail("job-leaf", first["logRev"])
        self.assertNotEqual(updated["logRev"], first["logRev"])
        self.assertEqual([e["resolution"] for e in updated["log"] if e["kind"] == "question"], ["answered", "expired"])
        self.assertTrue(reader.detail("job-leaf", updated["logRev"])["unchanged"])

    def test_history_alone_resolves_pending_question(self):
        q = dict(id="q", text="Which?", askedAt=T+1000)
        self.job("answered", pendingQuestion=q, questionHistory=[dict(q, answer="First", answeredAt=T+6000)])
        self.job("expired", pendingQuestion=q, questionHistory=[dict(q, resolution="expired")])
        reader = self.reader()
        message = reader.poll()
        self.assertEqual(reader.counts()["running"], 2)
        self.assertEqual(worker(message, "job-answered")["movedAt"], T//1000 + 6)
        self.assertEqual(reader.detail("job-expired")["log"][0]["resolution"], "expired")

    def test_changed_report_on_a_reused_window(self):
        data = dict(log=[], report=dict(summary="First"))
        reader = Reader(("claude", "orchard"))
        reader.handle = SimpleNamespace(detail=lambda _: data)
        first = reader.detail("leaf")
        data["report"]["summary"] = "Correction"
        updated = reader.detail("leaf", first["logRev"])
        self.assertEqual(first["report"]["summary"], "First")
        self.assertEqual(updated["report"]["summary"], "Correction")
        self.assertNotEqual(first["logRev"], updated["logRev"])

    def test_idle_hour(self):
        data = dict(log=[dict(at=T+i, kind="command", text="python3 check.py") for i in range(120)], report=None)
        reader = Reader(("claude", "orchard"))
        reader.handle = SimpleNamespace(detail=lambda _: data)
        def size(reply):
            return len(encode(dict(type="crew.detail", id="term_a", worker="leaf", nonce="n"*36, **reply)))
        first = reader.detail("leaf")
        total = size(first)
        with patch("crews.deepcopy", wraps=copy.deepcopy) as copies:
            for _ in range(1199):
                reply = reader.detail("leaf", first["logRev"]) if "logRev" in first else reader.detail("leaf")
                total += size(reply)
        request = dict(type="crew.detail", id="term_a", worker="leaf", nonce="n"*36)
        requests = len(encode(request))
        if "logRev" in first:
            request["logRev"] = first["logRev"]
        requests += 1199 * len(encode(request))
        print(f"1200 crew.detail replies: {total} bytes, with requests {total + requests}, {copies.call_count} extra copies")
        self.assertLess(total, 240000)
        self.assertEqual(copies.call_count, 0)
        self.assertEqual(reply, dict(logRev=first["logRev"], unchanged=True))
        self.assertEqual(reader.detail("leaf")["log"], data["log"])
        self.assertIn("log", reader.detail("other", first["logRev"]))

    def test_3000_finished_keep_the_roster_and_window(self):
        for i in range(3000):
            self.job(str(i), status="completed", completedAt=T+i)
        reader = Reader(("claude", "orchard"))
        reader.handle = self.reader()
        self.assertEqual(reader.read(crew.Crew.Inventory({"orchard"}))[1]["done"], 3000)
        log_rev = reader.detail("job-2999")["logRev"]
        times = []
        with (patch("crew._chains", wraps=crew._chains) as rebuilds,
              patch("crew._details", wraps=crew._details) as expands,
              patch("crews.deepcopy", wraps=copy.deepcopy) as copies):
            for _ in range(30):
                start = time.process_time_ns()
                message, counts = reader.read(crew.Crew.Inventory({"orchard"}))
                times.append((time.process_time_ns() - start) / 1e6)
                self.assertIsNone(message)
                self.assertEqual(counts["done"], 3000)
                self.assertTrue(reader.detail("job-2999", log_rev)["unchanged"])
            self.assertEqual((rebuilds.call_count, expands.call_count, copies.call_count), (0, 0, 0))
        print(f"3000 finished, unchanged median CPU {median(times):.3f} ms")

    def test_reconnect_and_new_round(self):
        with fixture(crew=crew_data("running")) as (phone, server):
            self.assertIn("crew.detail.rev", phone.features)
            phone.send("feed.open", id=OTHER)
            ident = phone.get("crew")["workers"][0]["id"]
            def request(nonce, **fields):
                phone.send("crew.detail", id=OTHER, worker=ident, nonce=nonce, **fields)
                return phone.get("crew.detail")
            first = request("first_log")
            self.assertTrue(first["log"])
            same = request("same_log", logRev=first["logRev"])
            self.assertTrue(same["unchanged"])
            self.assertNotIn("log", same)
            phone.send("conn.close")
            server.crew = crew_data("running")
            server.crew["workers"][0].update(round=2, roundAt=2000)
            phone.open()
            phone.send("feed.open", id=OTHER)
            self.assertEqual(phone.get("crew")["workers"][0]["round"], 2)
            again = request("next_round", logRev=first["logRev"])
            self.assertNotEqual(again["logRev"], first["logRev"])
            self.assertEqual(again["log"], first["log"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
