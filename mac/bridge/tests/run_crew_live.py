"""Only invented jobs, rooms, rollouts and trajectories in a temporary HOME."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
from statistics import median
import sys
import tempfile
import time
import tracemalloc
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import crew
from crew_live import Live
from crews import Reader
from feed import Roots
from run_crew import append, worker, write
from run_crew_agy import SAMPLE, T, active, heartbeat, save, summaries, trajectory
from run_crew_codex import activity, assignment, at, event, message, rollout, spawn
from run_feed import agy_call, agy_result, item, meta, pb, response


class TestLive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cc, self.codex, self.agy = (self.home / k for k in ("claude", "codex", "agy"))
        self.duet = self.home / "duet"
        self.folder = self.agy / "plugin_data/anti-fugato"
        self.roots = Roots([self.cc], [self.codex], [self.agy], self.home)
        env = patch.dict(os.environ, {"HERDR_LINK_FUGATO": str(self.duet)})
        env.start()
        self.addCleanup(env.stop)

    def live(self, kind="claude", sid="orchard"):
        live = Live(kind, sid, self.roots)
        self.addCleanup(live.close)
        return live

    def job(self, key, **changes):
        path = self.duet / "state/garden/jobs" / (key + ".json")
        data = dict(id=key, sessionId="orchard", agentName="Birch", createdAt=T, status="running")
        write(path, data | changes)
        return path

    def test_followups_criteria_output_and_private_fields(self):
        self.job("first", status="completed", completedAt=T+10, runId="run", threadId="one",
                 request=dict(prompt="Check fruit.", developerInstructions="NO_DEV", env=dict(PATH="NO_ENV")),
                 activity=[dict(type="agentMessage", text="Checking.", seq=1, at=T+1)],
                 result=dict(structured=dict(summary="Found a pear."), usage=dict(inputTokens=8, outputTokens=2, totalTokens=10)))
        self.job("next", createdAt=T+20, runId="run", threadId="one", followUpOf="first",
                 request=dict(prompt="Count trees.", cwd="/garden", persona="counter", sandbox="workspace-write"),
                 activity=[dict(type="todoList", steps=["Inspect", "Count"], statuses=["completed", "inProgress"]),
                           dict(type="commandExecution", command="env VALUE=NO_ENV ls", at=T+21,
                                lifecycle="started", seq=2, callId="x"),
                           dict(type="commandExecution", command="ls", at=T+24, seq=3, callId="x",
                                lifecycle="completed", exitCode=2, durationMs=3, aggregatedOutput="error\x1b[0m"),
                           dict(type="fileChange", path="/garden/a", added=2, removed=1),
                           dict(type="mcpToolCall", tool="ask_parent", callId="q"),
                           dict(type="agentMessage", text="developer: NO_DEV"),
                           dict(type="agentMessage", text="SECRET=NO_ENV")],
                 questionHistory=[dict(callId="q", text="Count pears?", answer="Yes", resolution="answered"),
                                  dict(text="Which?", answer="NO_LEGACY", resolution="answered"),
                                  dict(callId="other", text="Which?", answer="NO_OTHER", resolution="answered")],
                 pendingQuestion=dict(text="Apples too?", options=["Yes", "No"], expiresAt=T+60000))
        journal = self.duet / "state/garden/runs/run/journal.jsonl"
        append(journal, dict(type="run_started", recordedAt=T, sessionId="orchard", goal="Garden",
                             criteria=["fruit", "old"]), dict(type="criteria", criteria=["trees"]),
               dict(type="criteria_withdrawn", criteria=["old"]),
               dict(type="verdict", jobId="first", verdict="REWORK"))
        live = self.live()
        snap = live.poll()
        self.assertEqual(len(snap["workers"]), 1)
        self.assertEqual(snap["tokens"], 10)
        self.assertEqual([x["text"] for x in snap["run"]["criteria"]], ["fruit", "trees"])
        w = worker(snap, "job-first")
        self.assertEqual(w["rounds"][0]["verdict"], "rework")
        self.assertEqual(w["rounds"][1]["state"], "waiting")
        self.assertEqual(w["question"], dict(text="Apples too?", options=["Yes", "No"], expiresAt=T+60000))
        self.assertEqual(w["files"], [{"path": "a", "add": 2, "del": 1}])
        self.assertEqual((w["role"], w["tokensIn"], w["tokensOut"], w["failedCommands"]), ("counter", 8, 2, 1))
        rows = live.log(w["id"])["entries"]
        self.assertEqual([r["text"] for r in rows if r["kind"] == "brief"], ["Check fruit.", "Count trees."])
        self.assertEqual([r["text"] for r in rows if r["kind"] == "answer"], ["Yes"])
        cmd, = [r for r in rows if r["kind"] == "command"]
        self.assertEqual((cmd["round"], cmd["at"], cmd["endedAt"], cmd["exit"], cmd["ms"]), (2, T+21, T+24, 2, 3))
        self.assertNotIn("NO_", str((snap, rows)))
        self.assertNotIn("error", str(rows))
        self.assertEqual(live.output(w["id"], cmd["id"]), dict(text="error", truncated=False))
        self.assertIsNone(live.poll())
        with patch("crews.roots", return_value=self.roots):
            phone = Reader(("claude", "orchard"))
            self.addCleanup(phone.close)
            base = phone.read()[0]
            self.assertEqual(base["run"]["criteria"], 2)
            self.assertEqual(base["workers"][0]["question"], "Apples too?")
            self.assertNotIn("Count trees.", str(base))

    def test_questions_merge_stably_with_commands_and_undated_rows(self):
        events = [dict(type="commandExecution", command="first", at=T+1),
                  dict(type="mcpToolCall", tool="ask_parent", callId="abc", at=T+2),
                  dict(type="agentMessage", text="no time"),
                  dict(type="commandExecution", command="second", at=T+5),
                  dict(type="steer", text="Answer question-abc: One more", at=T+6)]
        self.job("oak", activity=events)
        live = self.live()
        first = live.log("job-oak")
        self.job("oak", activity=events, questionHistory=[dict(
            callId="abc", text="Which?", askedAt=T+2, answer="Answer question-abc: Pear",
            answeredAt=T+4, resolution="answered")])
        changed = live.log("job-oak", first["cursor"])
        self.assertTrue(changed["reset"])
        self.assertEqual([e["text"] for e in changed["entries"]],
                         ["first", "ask_parent", "no time", "Which?", "Pear", "second", "One more"])
        self.assertNotIn("at", changed["entries"][2])
        self.assertEqual(changed["entries"][5]["id"], first["entries"][3]["id"])
        self.assertFalse(live.log("job-oak", changed["cursor"])["reset"])

    def test_the_running_command_itself(self):
        events = [dict(type="agentMessage", text="Now the tests.", at=T+1),
                  dict(type="commandExecution", command="npm test -- tests/money.test.ts\n--watch=false", at=T+5)]
        self.job("oak", activity=events)
        worker, = self.live().poll()["workers"]
        self.assertEqual((worker["state"], worker["activity"]), ("running", "npm test -- tests/money.test.ts"))
        self.job("oak", activity=events+[dict(type="agentMessage", text="They pass.", at=T+9)])
        worker, = self.live().poll()["workers"]
        self.assertNotIn("npm", worker["activity"])

    def test_plugin_role_display(self):
        for i, role in enumerate(("fugato:codex-implementer", "fugato:codex-native",
                                  "fugato:gemini-native", "Explore", "fugato:gemini-reviewer")):
            self.job(str(i), agentType=role)
        snap = self.live().poll()
        self.assertEqual([worker(snap, "job-" + str(i)).get("role") for i in range(5)],
                         ["implementer", None, None, "Explore", "reviewer"])

    def test_index_lease_and_private_record_mismatch(self):
        p = self.job("pear", sessionId="another", request=dict(prompt="NO_WRONG"))
        root = self.duet / "crew/orchard"
        write(root / "session.json", dict(v=1, sessionId="orchard", complete=True))
        write(root / "jobs/pear.json", dict(v=1, sessionId="orchard", jobId="pear", name="A",
              jobFile=str(p), state="running", status="queued", backend="codex", createdAt=T,
              role="reviewer", expiresAt=T+4000))
        live = self.live()
        with patch("crew.time.time_ns", return_value=T*10**6), patch("crew._elapsed", return_value=1):
            w = live.poll()["workers"][0]
            self.assertTrue(w["queued"])
            self.assertEqual(w["role"], "reviewer")
            self.assertFalse(live.log(w["id"])["entries"])
        with patch("crew._elapsed", return_value=5000):
            self.assertEqual(live.poll()["workers"][0]["state"], "stopped")

    def test_native_claude_append_and_result(self):
        base = self.cc / "projects/x/orchard"
        append(base.with_suffix(".jsonl"), dict(type="custom-title", sessionId="orchard", customTitle="Plants"))
        root = base / "subagents"
        write(root / "agent-bird.meta.json", dict(agentType="Explore", name="Bird", parentAgentId="oak"))
        path = root / "agent-bird.jsonl"
        append(path, dict(type="user", message=dict(content="Look here"), timestamp=T),
               dict(type="assistant", timestamp=T+1, message=dict(id="a", usage=dict(input_tokens=8, output_tokens=2),
                    content=[dict(type="thinking", thinking="NO_THINK"),
                             dict(type="tool_use", name="Bash", id="call", input=dict(command="ls"))])))
        live = self.live()
        snap = live.poll()
        self.assertEqual(snap["title"], "Plants")
        self.assertEqual(snap["workers"][0]["parent"], "oak")
        first = live.log("bird")
        cmd = first["entries"][-1]
        self.assertEqual(cmd["state"], "running")
        self.assertNotIn("NO_", str(first))
        append(path, dict(type="user", timestamp=T+2, message=dict(content=[
            dict(type="tool_result", tool_use_id="call", content="one file")])),
            dict(type="assistant", timestamp=T+3, message=dict(content="OK", stop_reason="end_turn")))
        second = live.log("bird", first["cursor"])
        self.assertFalse(second["reset"])
        self.assertEqual([r["kind"] for r in second["entries"]], ["command", "report"])
        self.assertEqual(second["entries"][0]["id"], cmd["id"])
        self.assertEqual(live.output("bird", cmd["id"])["text"], "one file")
        self.assertEqual(live.poll()["workers"][0]["state"], "done")
        self.assertEqual(live.log("bird", second["cursor"])["entries"], [])

    def test_codex_owned_children_and_plugin(self):
        rollout(self.codex, "orchard", meta("orchard"), assignment(10, "Look.\nReport."), activity(10, "lark"))
        path = rollout(self.codex, "lark", spawn("lark"), meta("orchard"), response("user", "NO_PARENT"),
                       message(10, "NO_COPIED"), event(10, "turn_aborted"), event(11, "task_started"),
                       at(12, item("CommandExecution", "ls", started=True, command="ls")))
        rollout(self.codex, "leaf", spawn("leaf", "lark"), event(14, "task_started"))
        rollout(self.codex, "bad", spawn("bad", "somebody"), message(10, "NO_WRONG"))
        folder = self.codex / "plugin_data/codex-fugato"
        job = dict(active("oak", status="needs_answer"), host="codex", backend="claude", title="Check fruit")
        save(folder, job)
        heartbeat(folder, job)
        live = self.live("codex")
        snap = live.poll()
        self.assertEqual(worker(snap, "leaf")["parent"], "lark")
        self.assertEqual(worker(snap, "job-oak")["question"]["options"], ["Pear", "Apple"])
        a = live.log("lark")
        self.assertNotIn("NO_", str((snap, a)))
        self.assertEqual(a["entries"][0]["text"], "Look.\nReport.")
        append(path, at(13, item("CommandExecution", "ls", command="ls", exit_code=1, stdout="one\x00")),
               event(14, "token_count", info=dict(total_token_usage=dict(input_tokens=2, output_tokens=3, total_tokens=5))),
               message(15, "Done"), event(16, "task_complete"))
        b = live.log("lark", a["cursor"])
        self.assertEqual(len(b["entries"]), 2)
        self.assertEqual(b["entries"][0]["id"], a["entries"][-1]["id"])
        self.assertEqual(worker(live.poll(), "lark")["tokensOut"], 3)
        self.assertEqual(live.output("lark", a["entries"][-1]["id"])["text"], "one")
        path.unlink()
        self.assertFalse(live.output("lark", a["entries"][-1]["id"])["text"])
        self.assertTrue(live.log("lark", b["cursor"])["reset"])

    def test_anti_fugato_history_adoption_and_trajectory(self):
        job = deepcopy(SAMPLE["job"])
        save(self.folder, job)
        db = summaries(self.agy, ("agent", "orchard", "Elm", "IDLE"))
        self.addCleanup(db.close)
        trajectory(self.agy, "agent")
        live = self.live("agy")
        snap = live.poll()
        key = "job-" + job["id"]
        self.assertEqual(worker(snap, key)["failedCommands"], 1)
        self.assertEqual(len(worker(snap, key)["rounds"]), 2)
        self.assertEqual(worker(snap, "agy-agent")["commands"], 1)
        log = live.log(key)
        self.assertNotIn("hidden context", str(log))
        self.assertNotIn("hidden thoughts", str(live.log("agy-agent")))
        row = next(r for r in log["entries"] if r["kind"] == "command")
        self.assertTrue(live.output(key, row["id"])["truncated"])
        job.update(conversationRoots=["garden", "orchard"], conversation=dict(rootId="garden"))
        save(self.folder, job)
        self.assertFalse(live.output(key, row["id"])["text"])
        other = self.live("agy", "garden")
        self.assertNotIn("Inspect the orchard", str((other.poll(), other.log(key))))
        self.assertEqual([e["kind"] for e in other.log(key)["entries"]].count("brief"), 1)

    def test_rooms_torn_post_rotation_and_ownership(self):
        folder = self.duet / "roundtables/rt-test-room"
        data = dict(sessionId="orchard", roomId=folder.name, goal="Choose", status="open", createdAt=T,
                    members=[dict(name="Oak", backend="antigravity")], nextSeq=2)
        write(folder / "room.json", data)
        post = dict(seq=1, at=T+1, kind="idea", author=dict(kind="member", name="Oak"), body="Blue",
                    mentions=["Iris"], refs=["tree.py"])
        path = folder / "events.jsonl"
        append(path, post, b'{"seq":')
        live = self.live()
        self.assertEqual(live.poll()["rooms"][0]["seats"][0]["backend"], "gemini")
        first = live.room(folder.name)
        self.assertEqual(first["posts"][0]["number"], 1)
        with path.open("ab") as f:
            f.write(b'2,"at":101,"author":{"kind":"chair","name":"A"},"kind":"decision","body":"Yes"}\n')
        self.assertEqual(live.room(folder.name, first["cursor"])["posts"][0]["text"], "Yes")
        self.assertEqual(live.poll()["rooms"][0]["decision"], "Yes")
        write(folder / "room.json", data | dict(sessionId="other"))
        self.assertFalse(live.room(folder.name)["posts"])
        self.assertFalse(live.poll()["rooms"])

    def test_private_records_never_reach_workers_or_logs(self):
        for i, flags in enumerate((dict(role="developer"), dict(role="system"), dict(phase="analysis"),
                                   dict(encrypted=True), dict(encrypted_content="ciphertext"))):
            with self.subTest(flags=flags):
                self.job("secret", activity=[dict(type="agentMessage", text="NO_ACTIVITY", **flags)],
                         pendingQuestion=dict(text="NO_QUESTION", **flags),
                         steers=[dict(message="NO_STEER", **flags)])
                self.job("done", status="completed", completedAt=T+9,
                         result=dict(structured=dict(summary="NO_REPORT", **flags)))
                live = self.live()
                self.assertNotIn("NO_", str((live.poll(), live.log("job-secret"), live.log("job-done"))))

    def test_private_native_rows_and_plugin(self):
        root = self.cc / "projects/x/orchard/subagents"
        write(root / "agent-bird.meta.json", dict(agentType="Explore", name="Bird"))
        append(root / "agent-bird.jsonl",
               dict(type="assistant", timestamp=T, message=dict(role="developer", content="NO_ROLE")),
               dict(type="assistant", timestamp=T+1, message=dict(
                    content=[dict(type="text", phase="analysis", text="NO_BLOCK")])),
               dict(type="assistant", encrypted=True, timestamp=T+2,
                    message=dict(content="NO_ENCRYPTED", stop_reason="end_turn")))
        rollout(self.codex, "orchard", meta("orchard"), dict(assignment(10, "NO_TASK"), phase="analysis"),
                activity(10, "lark"))
        rollout(self.codex, "lark", spawn("lark"), event(11, "task_started"),
                dict(message(12, "NO_CODEX"), role="system"), event(13, "task_complete"))
        job = active(status="needs_answer")
        job["pendingQuestion"].update(phase="analysis", question="NO_QUESTION")
        job["activity"].append(dict(type="message", text="NO_ACTIVITY", role="system", ts=T+8))
        save(self.folder, job)
        heartbeat(self.folder, job)
        for host, key in (("claude", "bird"), ("codex", "lark"), ("agy", "job-pear")):
            with self.subTest(host=host):
                live = self.live(host)
                snap = live.poll()
                self.assertTrue(worker(snap, key))
                self.assertNotIn("NO_", str((snap, live.log(key))))

    def test_public_and_private_current_item_and_sidecar(self):
        path = self.job("cmd", currentItem=dict(type="agentMessage", text="NO_ACTIVITY", role="system"))
        write(path.with_suffix(".result.json"), dict(encrypted=True, structured=dict(summary="NO_SUMMARY")))
        live = self.live()
        self.assertNotIn("NO_", str(live.poll()))
        self.job("cmd", currentItem=dict(type="commandExecution", command="ls"))
        self.assertEqual(worker(live.poll(), "job-cmd")["activity"], "ls")
        self.job("cmd", status="needs_input", completedAt=T+1,
                 result=dict(structured=dict(summary="Ready", question="Which?")))
        w = worker(live.poll(), "job-cmd")
        self.assertEqual((w["summary"], w["question"]["text"]), ("Ready", "Which?"))
        self.assertNotIn("NO_", str(live.log("job-cmd")))

    def test_mask_raw_command_and_withhold_output(self):
        commands = ["client --api-key NO_KEY", "client --token NO_TOKEN", "mysql -p NO_PASS",
                    "sshpass -p NO_PASS ssh host", """curl -d '{"password": "NO_PASSWORD"}'""",
                    "/usr/bin/printenv", "/usr/bin/env", "/usr/bin/security find-generic-password",
                    "client " + "a"*5000 + " --api-key NO_LATE"]
        for i, cmd in enumerate(commands):
            with self.subTest(command=i):
                self.job("cmd", activity=[dict(type="commandExecution", command=cmd, output="NO_OUTPUT")])
                live = self.live()
                row, = live.log("job-cmd")["entries"]
                self.assertFalse(row["more"])
                self.assertEqual(row["text"], "Bash")
                self.assertNotIn("NO_", str((live.poll(), row)))
                self.assertFalse(live.output("job-cmd", row["id"])["text"])

    def test_mask_paired_and_native_raw_arguments(self):
        cmd = "client " + "x"*400 + " --token NO_TOKEN"
        self.job("cmd", activity=[dict(type="commandExecution", command=cmd, callId="c", lifecycle="started"),
                                   dict(type="commandExecution", command="client", callId="c", stdout="NO_OUTPUT")])
        root = self.cc / "projects/x/orchard/subagents"
        write(root / "agent-bird.meta.json", dict(agentType="Explore", name="Bird"))
        append(root / "agent-bird.jsonl", dict(type="assistant", timestamp=T, message=dict(content=[
               dict(type="tool_use", name="Bash", id="c", input=dict(command=cmd))])),
               dict(type="user", timestamp=T+1, message=dict(content=[
               dict(type="tool_result", tool_use_id="c", content="NO_OUTPUT")])))
        rollout(self.codex, "orchard", meta("orchard"), activity(10, "lark"))
        rollout(self.codex, "lark", spawn("lark"), event(11, "task_started"),
                at(12, item("CommandExecution", "c", command=cmd, stdout="NO_OUTPUT")))
        for host, key in (("claude", "job-cmd"), ("claude", "bird"), ("codex", "lark")):
            with self.subTest(key=key):
                live = self.live(host)
                row, = [r for r in live.log(key)["entries"] if r["kind"] == "command"]
                self.assertEqual((row["text"], row["more"]), ("Bash", False))
                self.assertFalse(live.output(key, row["id"])["text"])

    def test_rewritten_trajectory_and_output_race(self):
        self.agy.mkdir()
        self.addCleanup(summaries(self.agy, ("agent", "orchard", "Elm", "IDLE")).close)
        path = trajectory(self.agy, "agent")
        live = self.live("agy")
        key = "agy-agent"
        old, = [r for r in live.log(key)["entries"] if r["kind"] == "command"]
        self.assertEqual(live.output(key, old["id"])["text"], "hidden-result")
        db = sqlite3.connect(path, autocommit=True)
        self.addCleanup(db.close)
        data, = db.execute("select step_payload from steps where idx=2").fetchone()
        new = data.replace(b"test", b"next").replace(b"hidden-result", b"second-result")
        db.execute("update steps set step_payload=? where idx=2", (new,))
        with self.subTest("between poll and output"), patch.object(live, "_update"):
            self.assertFalse(live.output(key, old["id"])["text"])
        fresh = [r for r in live.log(key)["entries"] if r["kind"] == "command" and r["more"]]
        self.assertEqual([r["text"] for r in fresh], ["pynext"])
        self.assertNotEqual(old["id"], fresh[0]["id"])
        self.assertFalse(live.output(key, old["id"])["text"])
        self.assertEqual(live.output(key, fresh[0]["id"])["text"], "second-result")
        db.execute("update steps set step_payload=? where idx=2", (new.replace(b"pynext", b"newcmd"),))
        self.assertIn("newcmd", str(live.log(key)))

    def test_trajectory_checks_arguments_and_executed_command(self):
        path = trajectory(self.agy, "agent")
        self.addCleanup(summaries(self.agy, ("agent", "orchard", "Elm", "IDLE")).close)
        db = sqlite3.connect(path, autocommit=True)
        self.addCleanup(db.close)
        live = self.live("agy")
        secret = "test " + "x"*400 + " --token NO_TOKEN"
        for original, executed in ((secret, "test"), ("test", secret)):
            call = agy_call("test", "run_command", CommandLine=original)
            metadata = pb((1, pb((1, T // 1000 + 2))), (3, 2), (12, "spring"), (4, call))
            body = agy_result("RunCommand", pb((1, 0), (6, executed)), output="NO_OUTPUT")
            data = pb((1, 132), (4, 3), (5, metadata), (140, body))
            db.execute("update steps set step_payload=? where idx=2", (data,))
            row, = [r for r in live.log("agy-agent")["entries"] if r["kind"] == "command"]
            self.assertEqual((row["text"], row["more"]), ("Bash", False))
            self.assertFalse(live.output("agy-agent", row["id"])["text"])

    def test_entry_ids_survive_movement_but_not_command_replacement(self):
        for extra in ({}, dict(callId="a")):
            with self.subTest(extra=extra):
                cmd = dict(type="commandExecution", command="ls", at=T, output="one", **extra)
                self.job("cmd", activity=[cmd])
                live = self.live()
                old, = live.log("job-cmd")["entries"]
                self.job("cmd", activity=[dict(cmd, command="pwd", output="two",
                                               **(dict(callId="b") if extra else {}))])
                new, = live.log("job-cmd")["entries"]
                self.assertNotEqual(old["id"], new["id"])
                self.assertFalse(live.output("job-cmd", old["id"])["text"])
                self.job("cmd", activity=[dict(type="notice", text="hello"), cmd])
                self.assertEqual(live.log("job-cmd")["entries"][-1]["id"], old["id"])

    def test_undated_running_and_cwd_edit(self):
        self.job("cmd", request=dict(cwd="/garden"), activity=[
            dict(type="edit", path="/garden/"), dict(type="commandExecution", command="ls", lifecycle="started")])
        live = self.live()
        worker, = live.poll()["workers"]
        self.assertEqual(worker["activity"], "ls")
        cmd, = [r for r in live.log("job-cmd")["entries"] if r["kind"] == "command"]
        self.assertNotIn("at", cmd)
        self.assertEqual(cmd["state"], "running")
        self.assertTrue(all(f.get("path") for f in worker.get("files", [])))

    def test_same_count_criteria_refresh(self):
        self.job("pear", runId="run")
        path = self.duet / "state/garden/runs/run/journal.jsonl"
        append(path, dict(type="run_started", recordedAt=T, sessionId="orchard", goal="Garden", criteria=["fruit"]))
        live = self.live()
        for state in ("open", "passed", "failed"):
            if state != "open":
                append(path, dict(type="criterion", criterion="fruit", state=state))
            self.assertEqual(live.poll()["run"]["criteria"], [dict(text="fruit", state=state)])

    def test_skip_oversized_room_record_and_resume_partial(self):
        folder = self.duet / "roundtables/rt-test-room"
        write(folder / "room.json", dict(sessionId="orchard", roomId=folder.name, status="open", members=[]))
        path = folder / "events.jsonl"
        post = dict(seq=2, at=T, kind="idea", author=dict(kind="member", name="Oak"), body="Blue")
        append(path, dict(post, seq=1, body="x"*400000), post, b'{"seq":')
        live = self.live()
        first = live.room(folder.name)
        self.assertEqual([p["number"] for p in first["posts"]], [2])
        with path.open("ab") as stream:
            stream.write(json.dumps(dict(post, seq=3)).partition(":")[2].encode() + b"\n")
        self.assertEqual([p["number"] for p in live.room(folder.name, first["cursor"])["posts"]], [3])
        append(path, b"x"*(128*1024))
        self.assertEqual(len(live.room(folder.name)["posts"]), 2)
        append(path, dict(post, seq=4), dict(post, seq=5))
        self.assertEqual([p["number"] for p in live.room(folder.name)["posts"]], [2, 3, 5])

    def test_costs(self):
        for i in range(60):
            self.job(str(i))
        for host, folder in (("agy", self.folder), ("codex", self.codex / "plugin_data/codex-fugato")):
            jobs = [dict(active(f"w{i}"), host="codex" if host == "codex" else "antigravity",
                         backend="claude") for i in range(60)]
            save(folder, *jobs)
            heartbeat(folder, jobs[0])
        for host in ("claude", "agy", "codex"):
            live = self.live(host)
            self.assertEqual(len(live.poll()["workers"]), 60)
            samples = []
            for _ in range(50):
                start = time.perf_counter_ns()
                self.assertIsNone(live.poll())
                samples.append((time.perf_counter_ns() - start) / 10**6)
            print(f"{host} 60 workers idle median {median(samples):.3f} ms p95 {sorted(samples)[47]:.3f} ms")
            self.assertLess(median(samples), 5)

    def test_hundred_mib_and_one_append(self):
        root = self.cc / "projects/x/orchard/subagents"
        write(root / "agent-tall.meta.json", dict(agentType="Explore", name="Tall"))
        path = root / "agent-tall.jsonl"
        with path.open("wb") as stream:
            stream.truncate(100 * 1024 * 1024 - 1)
            stream.seek(0, 2)
            stream.write(b"\n")
        row = dict(type="assistant", timestamp=T, message=dict(content="first"))
        append(path, row)
        live = self.live()
        tracemalloc.start()
        try:
            log = live.log("tall")
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 16 * 1024 * 1024)
        append(path, dict(row, message=dict(content="next")))
        with patch.object(crew, "_decode", wraps=crew._decode) as decode:
            start = time.perf_counter_ns()
            delta = live.log("tall", log["cursor"])
            elapsed = (time.perf_counter_ns()-start) / 10**6
        print(f"100 MiB Claude peak {peak / 2**20:.2f} MiB, one append {elapsed:.3f} ms")
        self.assertEqual([r["text"] for r in delta["entries"]], ["next"])
        self.assertEqual(decode.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
