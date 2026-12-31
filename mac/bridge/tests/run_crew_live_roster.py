"""Fugato Live with invented workers, short and growing rollouts."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import crew_codex
import run_crew_live as fixtures
from run_crew import append, worker, write
from run_crew_agy import T, active, heartbeat, save
from run_crew_codex import at, event, rollout, spawn
from run_feed import item, meta


def note(n, text):
    return event(n, "agent_message", phase="commentary", message=text)


class Roster(unittest.TestCase):
    setUp = fixtures.TestLive.setUp
    live = fixtures.TestLive.live
    job = fixtures.TestLive.job

    def test_one_append_and_switching(self):
        rollout(self.codex, "orchard", meta("orchard"))
        ids = [f"w{i}" for i in range(6)]
        for key in ids:
            path = rollout(self.codex, key, spawn(key), event(1, "task_started"),
                           *(note(n+2, str(n)) for n in range(200)))
        live = self.live("codex")
        before = {key: live.log(key) for key in ids}
        append(path, note(5000, "one more"))
        original, expanded = crew_codex._Rollout.row, []

        def count(log, *args):
            if log.expanded:
                expanded.append(log.sid)
            return original(log, *args)

        with patch.object(crew_codex._Rollout, "row", count):
            live.poll()
            for key in ids:
                delta = live.log(key, before[key]["cursor"])
                self.assertFalse(delta["reset"])
                self.assertEqual([e["text"] for e in delta["entries"]], ["one more"] if key == ids[-1] else [])
            self.assertEqual(len(expanded), 1)

    def test_activity_survives_history_eviction(self):
        rollout(self.codex, "orchard", meta("orchard"))
        for i in range(16):
            key = f"w{i}"
            path = rollout(self.codex, key, spawn(key), event(1, "task_started"),
                           note(1000 if i == 15 else 72000, "checking "+key),
                           dict(note(80000, "hidden"), phase="analysis"))
        live = self.live("codex")
        workers = live.poll()["workers"]
        self.assertEqual(len(workers), 16)
        self.assertEqual({w["id"]: w.get("activity") for w in workers},
                         {f"w{i}": f"checking w{i}" for i in range(16)})
        self.assertEqual([w["id"] for w in workers if w.get("movedAt") == T//1000+1], ["w15"])
        for i in range(16):
            live.log(f"w{i}")
        self.assertLessEqual(len(live._history), 8)
        append(path, at(83000, item("CommandExecution", "check", started=True, command="make check")))
        updated = live.poll()
        self.assertEqual(worker(updated, "w15")["activity"], "make check")
        self.assertEqual(worker(updated, "w15")["movedAt"], T//1000+83)
        self.assertEqual(worker(updated, "w10")["movedAt"], T//1000+72)
        append(path, at(88000, item("CommandExecution", "check", command="make check", exit_code=0)))
        self.assertEqual(worker(live.poll(), "w15")["movedAt"], T//1000+88)
        append(path, event(92000, "task_complete"), event(99000, "task_started"))
        next_round = worker(live.poll(), "w15")
        self.assertNotIn("activity", next_round)
        self.assertNotEqual(next_round.get("movedAt"), T//1000+88)

    def test_sixteen_appending_together(self):
        rollout(self.codex, "orchard", meta("orchard"))
        paths = [rollout(self.codex, key, spawn(key), event(1, "task_started"),
                         *(note(n+2, str(n)) for n in range(200))) for key in (f"w{i}" for i in range(16))]
        live = self.live("codex")
        live.poll()
        original, expanded = crew_codex._Rollout.row, []

        def count(log, *args):
            if log.expanded:
                expanded.append(log.sid)
            return original(log, *args)

        with patch.object(crew_codex._Rollout, "row", count):
            for path in paths:
                append(path, note(5000, "new line"))
            workers = live.poll()["workers"]
            self.assertEqual([w.get("activity") for w in workers], ["new line"]*16)
            self.assertLessEqual(len(expanded), 16)
        self.assertLessEqual(len(live._history), 8)

    def test_large_mixed_claude_roster(self):
        folder = self.cc / "projects/x/orchard/subagents"
        for i in range(9):
            write(folder / f"agent-w{i}.meta.json", dict(agentType="Explore", name=f"w{i}"))
            append(folder / f"agent-w{i}.jsonl",
                   dict(type="assistant", timestamp=T+2000, message=dict(content="working")),
                   dict(type="assistant", timestamp=T+3000, message=dict(role="developer", content="hidden")))
        self.job("queued", status="queued")
        self.job("check", activity=[dict(type="commandExecution", command="make check", at=T+4000)])
        self.job("question", pendingQuestion=dict(text="Which?", askedAt=T+6000))
        self.job("unknown", currentItem=dict(type="commandExecution", command="ls"))
        live = self.live()
        snap = live.poll()
        self.assertTrue(worker(snap, "job-queued").get("queued"))
        self.assertEqual(worker(snap, "job-question")["movedAt"], T//1000+6)
        self.assertEqual(worker(snap, "job-check")["activity"], "make check")
        self.assertNotIn("movedAt", worker(snap, "job-unknown"))
        for i in range(9):
            w = worker(snap, f"w{i}")
            self.assertEqual((w.get("activity"), w.get("movedAt")), ("working", T//1000+2))
        self.job("check", currentItem=dict(type="agentMessage", text="ready", at=T+7000))
        self.assertEqual(worker(live.poll(), "job-check")["movedAt"], T//1000+7)

    def test_action_outlives_short_log(self):
        steps = [dict(type="commandExecution", command="make check", at=T+1000)]
        steps.extend(dict(type="notice", text=str(i)) for i in range(4))
        self.job("leaf", activity=steps)
        with patch("crew_live_events.MAX_ENTRIES", 3):
            live = self.live()
            w = worker(live.poll(), "job-leaf")
            self.assertEqual([r["text"] for r in live.log("job-leaf")["entries"]], ["1", "2", "3"])
            self.assertEqual((w.get("activity"), w.get("movedAt")), ("make check", T//1000+1))

    def test_plugin_current_item_uses_its_own_time(self):
        jobs = [dict(active(f"w{i}"), activity=[], currentItem=dict(
            type="command_start", command="make check", ts=T+7000)) for i in range(9)]
        save(self.folder, *jobs)
        heartbeat(self.folder, jobs[0])
        workers = self.live("agy").poll()["workers"]
        self.assertEqual([w.get("activity") for w in workers], ["make check"]*9)
        self.assertEqual([w.get("movedAt") for w in workers], [T//1000+7]*9)

    def test_large_running_rollout_and_output(self):
        rollout(self.codex, "orchard", meta("orchard"))
        path = rollout(self.codex, "leaf", spawn("leaf"), event(1, "task_started"),
                       at(1000, item("CommandExecution", "cmd", started=True, command="make")))
        live = self.live("codex")
        self.assertEqual(worker(live.poll(), "leaf")["state"], "running")
        with path.open("ab") as stream:
            stream.truncate(crew_codex._LIMIT+1)
        append(path, b"\n", at(2000, item("CommandExecution", "cmd", command="make",
                                       exit_code=0, stdout="built")))
        for _ in range(20):
            live.poll()
            self.assertEqual(worker(live._snapshot, "leaf")["state"], "running")
            if not live.reader.catching_up:
                break
            self.assertEqual(worker(live._snapshot, "leaf").get("movedAt"), T//1000+1)
        self.assertFalse(live.reader.catching_up)
        row, = live.log("leaf")["entries"]
        self.assertEqual(live.output("leaf", row["id"])["text"], "built")
        self.assertEqual(worker(live._snapshot, "leaf")["movedAt"], T//1000+2)
        rollout(self.codex, "leaf", spawn("leaf", "another"), event(5, "task_started"))
        self.assertFalse(live.log("leaf")["entries"])
        self.assertFalse(live.output("leaf", row["id"])["text"])

    def test_switching_during_catch_up_keeps_verified_activity(self):
        rollout(self.codex, "orchard", meta("orchard"))
        for i in range(9):
            path = rollout(self.codex, f"w{i}", spawn(f"w{i}"), event(1, "task_started"), note(1000, "first"))
        live = self.live("codex")
        live.poll()
        self.assertNotIn("w8", live._history)
        with patch.object(crew_codex, "_LIMIT", 1024), patch.object(crew_codex, "_CATCH_UP", 4096):
            append(path, b"{}\n"*3000, note(2000, "second"))
            live.poll()
            self.assertTrue(live.reader.catching_up)
            live.log("w8", current=live.current_round)
            self.assertEqual(worker(live._snapshot, "w8")["activity"], "first")
            live.poll()
            live.poll()
            self.assertEqual(worker(live._snapshot, "w8")["activity"], "second")


if __name__ == "__main__":
    unittest.main()
