"""python3 -I -B bridge/tests/run_crew_codex.py. All rollouts are invented."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import crew_codex
from crew_agy import CodexCrew
from feed import Roots
from run_crew_agy import EMPTY, T, active, save
from run_feed import append, item, line, meta, response


def at(ms, row):
    return dict(row, timestamp=T+ms)


def event(ms, kind, **fields):
    return at(ms, dict(type="event_msg", payload=dict(type=kind, **fields)))


def spawn(sid, parent="orchard", **fields):
    source = dict(subagent=dict(thread_spawn=dict(parent_thread_id=parent, **fields)))
    return meta(sid, source=source, timestamp=T, session_id="orchard", thread_source="subagent")


def activity(ms, sid, kind="started", **fields):
    return event(ms, "item_completed", item=dict(type="SubAgentActivity", id="call-" + str(ms),
                 kind=kind, agent_thread_id=sid, agent_path="/root/" + sid, **fields))


def assignment(ms, text, name="spawn_agent"):
    return at(ms, dict(type="response_item", payload=dict(
        type="function_call", name=name, arguments=json.dumps(dict(message=text)), call_id="call-" + str(ms))))


def message(ms, text, phase="final_answer"):
    return at(ms, item("AgentMessage", "m" + str(ms), phase=phase, content=[dict(type="Text", text=text)]))


def rollout(root, sid, *rows, day="2030/01/01"):
    path = root / "sessions" / day / f"rollout-0001-{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(line(row) for row in rows))
    return path


class TestNative(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "codex"
        self.reader = self.open()

    def open(self, sid="orchard"):
        crew = CodexCrew(sid, Roots([], [self.root], [], self.home))
        self.addCleanup(crew.close)
        return crew

    def workers(self):
        return {w["id"]: w for w in self.reader.poll()["workers"]}

    def test_fork_followup_and_close(self):
        parent = rollout(self.root, "orchard", meta("orchard"), assignment(10, "gAAAAA-hidden"),
                         activity(10, "lark", model="gpt-test", reasoning_effort="high"))
        child = rollout(self.root, "lark", spawn("lark", agent_nickname="Birch", agent_path="/root/lark"),
                        meta("orchard"), event(10, "task_started", turn_id="parent"),
                        response("user", "hidden parent prompt"), message(10, "hidden parent answer"),
                        event(10, "turn_aborted", turn_id="parent"),
                        event(11, "thread_settings_applied", thread_id="lark"),
                        event(12, "task_started", turn_id="first"), at(13, dict(type="response_item", payload=dict(
                            type="agent_message", recipient="/root/lark", author="/root", content=[
                                dict(type="input_text", text="Message Type: NEW_TASK\nTask name: lark\nPayload:\n"),
                                dict(type="encrypted_content", encrypted_content="hidden")]))),
                        message(14, "Checking trees. Two left.", "commentary"))
        self.assertEqual(self.workers()["lark"], dict(
            id="lark", name="lark", task="Codex 子 agent", backend="codex", model="gpt-test", effort="high",
            state="running", startedAt=T+10, roundAt=T+12, round=1,
            activity="Checking trees.", activityAt=T+14, movedAt=T//1000))
        append(child, message(15, "Three trees."), event(16, "task_complete", turn_id="first"))
        append(parent, activity(17, "lark", "completed"), activity(18, "lark", "interacted"))
        self.assertEqual(self.workers()["lark"]["state"], "done")
        append(parent, assignment(19, "gAAAAA-hidden", "followup_task"), activity(19, "lark", "interacted"))
        append(child, event(20, "task_started", turn_id="second"), event(20, "task_started", turn_id="second"),
               at(21, dict(type="turn_context", payload=dict(model="gpt-new", effort="xhigh"))),
               at(22, item("CommandExecution", "cmd", started=True, command=["/bin/zsh", "-lc", "env SEED=hidden pytest"])))
        worker = self.workers()["lark"]
        self.assertEqual((worker["state"], worker["round"], worker["activity"]), ("running", 2, "运行 pytest"))
        mirror = response("assistant", "Found it.")
        mirror["payload"].update(phase="final_answer", id="m26")
        append(child, at(23, item("CommandExecution", "cmd", command="pytest", exit_code=1, stdout="hidden")),
               at(24, item("FileChange", "edit", changes={"fruit.py": dict(type="add", content="hidden")})),
               at(25, item("WebSearchCall", "web", arguments=dict(query="hidden"), result="hidden")),
               message(26, "Found it."), at(26, mirror),
               event(27, "token_count", info=dict(total_token_usage=dict(total_tokens=324))),
               event(28, "task_complete", last_agent_message="hidden"))
        append(parent, activity(29, "lark", "completed"), activity(30, "lark", "interrupted"))
        self.assertEqual(self.workers()["lark"], dict(
            id="lark", name="lark", task="Codex 子 agent", backend="codex", model="gpt-new", effort="xhigh",
            state="done", startedAt=T+10, roundAt=T+20, endedAt=T+28, round=2, tokens=324, summary="Found it."))
        detail = self.reader.detail("lark")
        self.assertEqual([x["kind"] for x in detail["log"]], ["message", "report", "command", "edit", "tool", "report"])
        self.assertEqual(detail["report"], dict(summary="Found it.", files=["fruit.py"], checks=1, failedChecks=1,
                                               commands=1, failedCommands=1, unresolvedCommands=0))
        self.assertNotIn("hidden", str(detail))
        self.assertIsNone(self.reader.poll())

    def test_ancestry_and_revalidate_detail(self):
        rollout(self.root, "orchard", meta("orchard"), activity(1, "unrelated"),
                event(1, "item_completed", thread_id="other", item=activity(1, "copied")["payload"]["item"]))
        branch = rollout(self.root, "branch", spawn("branch", agent_path="/root/branch"),
                         event(1, "task_started"), event(2, "task_complete"))
        rollout(self.root, "tip", spawn("tip", "branch", depth=2, agent_path="/root/branch/tip"),
                message(3, "New leaf."), event(4, "task_complete"), day="2030/01/02")
        rollout(self.root, "unrelated", spawn("unrelated", "other"), message(3, "hidden"), event(4, "task_complete"))
        rollout(self.root, "fork", meta("fork", session_id="orchard", forked_from_id="orchard"))
        rollout(self.root, "loop", spawn("loop", "loop"))
        self.assertEqual(list(self.workers()), ["tip", "branch"])
        self.assertEqual(self.reader.detail("unrelated"), EMPTY)
        self.assertEqual(self.open("branch").poll()["workers"][0]["id"], "tip")
        self.assertEqual(self.reader.detail("tip")["report"]["summary"], "New leaf.")
        before = branch.stat()
        tmp = branch.with_suffix(".tmp")
        tmp.write_bytes(branch.read_bytes().replace(b'"parent_thread_id":"orchard"', b'"parent_thread_id":"another"'))
        tmp.replace(branch)
        os.utime(branch, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.reader.detail("tip"), EMPTY)
        self.assertEqual(self.workers(), {})
        self.assertEqual(self.reader.detail("branch"), EMPTY)

    def test_states_and_quiet(self):
        parent = rollout(self.root, "orchard", meta("orchard"), activity(1, "closed"), activity(2, "closed", "interrupted"),
                         activity(3, "late"), activity(4, "late", "completed"), activity(5, "late", "interrupted"),
                         event(6, "task_complete"))
        for name, terminal in (("closed", None), ("aborted", "turn_aborted"), ("late", None), ("bad", "turn_error")):
            path = rollout(self.root, name, spawn(name), event(1, "task_started"))
            if terminal:
                append(path, event(2, terminal, message="hidden"))
        path = rollout(self.root, "quiet", spawn("quiet"), event(3, "task_started"))
        self.assertEqual({k: w["state"] for k, w in self.workers().items()}, dict(
            closed="stopped", aborted="stopped", late="done", bad="failed", quiet="running"))
        self.assertEqual(self.reader.counts(), dict(running=1, waiting=0, done=1, failed=1))
        with patch.object(crew_codex.time, "time_ns", return_value=path.stat().st_mtime_ns + 7201 * 10**9):
            self.assertEqual(self.workers()["quiet"]["state"], "stopped")
        append(parent, activity(8, "waiting"))
        self.assertEqual(self.workers()["waiting"]["state"], "running")
        rollout(self.root, "waiting", spawn("waiting", agent_nickname="Pear"), event(9, "task_started"),
                event(10, "error"), event(11, "task_complete"), day="2031/02/02")
        self.assertEqual(self.workers()["waiting"]["state"], "failed")

    def test_message_or_new_turn_and_interrupted_followup(self):
        host = rollout(self.root, "orchard", meta("orchard"), activity(1, "nest"),
                       activity(3, "nest", "interacted"), activity(5, "nest", "completed"),
                       activity(6, "nest", "interacted"))
        child = rollout(self.root, "nest", spawn("nest"), event(2, "task_started"), event(4, "task_complete"))
        self.assertEqual(self.workers()["nest"]["round"], 1)
        append(child, event(7, "task_started", turn_id="next"))
        current = self.workers()["nest"]
        self.assertEqual((current["round"], current["state"]), (2, "running"))
        append(host, activity(8, "nest", "interrupted"))
        stopped = self.workers()["nest"]
        self.assertEqual((stopped["state"], stopped["endedAt"]), ("stopped", T+8))

    def test_legacy_and_clear_dispatch(self):
        rollout(self.root, "orchard", meta("orchard"), assignment(1, "Check pears\nhidden second line"),
                activity(1, "check"), at(2, item("CollabAgentToolCall", "older", tool="spawn_agent",
                                                receiver_thread_ids=["old"], prompt="Trim trees", sender_thread_id="orchard",
                                                receiver_agents=[dict(thread_id="old", agent_nickname="Oriole")])),
                at(3, item("CollabAgentToolCall", "wait", tool="wait", receiver_thread_ids=["other", "old"],
                           agents_states=dict(old=dict(status="completed")))))
        rollout(self.root, "clear", spawn("clear", agent_path="/root/clear"), at(1, dict(
            type="response_item", payload=dict(type="agent_message", recipient="/root/clear", content=[
                dict(type="input_text", text="Message Type: NEW_TASK\nPayload:\n"),
                dict(type="input_text", text="Prune the tree.\nhidden details")]))),
                at(2, response("assistant", "Pruned.")), event(3, "task_complete", last_agent_message="hidden"))
        workers = self.workers()
        self.assertEqual(set(workers), {"old", "clear", "check"})
        self.assertEqual(workers["clear"]["task"], "Prune the tree.")
        self.assertEqual(workers["clear"]["summary"], "Pruned.")
        self.assertEqual(workers["check"]["task"], "Check pears")
        self.assertEqual(workers["old"]["name"], "Oriole")
        self.assertEqual(workers["old"]["task"], "Trim trees")
        self.assertEqual(workers["old"]["state"], "done")
        self.assertNotIn("hidden", str(workers))

    def test_private_and_bounded(self):
        rollout(self.root, "orchard", meta("orchard"), assignment(1, "# AGENTS.md instructions for hidden"),
                activity(1, "bird"))
        path = rollout(self.root, "bird", spawn("bird"), event(1, "task_started"),
                       response("developer", "hidden"), response("system", "hidden"),
                       response("user", "<environment_context>hidden</environment_context>"),
                       response("user", "# AGENTS.md instructions for hidden"),
                       dict(response("user", "hidden"), metadata=dict(inherited_user_message=True)),
                       item("AgentMessage", "dev", phase="analysis", content="hidden"),
                       item("Reasoning", "thought", summary="hidden"),
                       item("AgentMessage", "crypt", content=[dict(type="encrypted_content", text="hidden")]),
                       item("AgentMessage", "env", content="export SECRET=hidden"),
                       item("AgentMessage", "cipher", content="gAAAAA-hidden"),
                       dict(type="response_item", payload=dict(type="custom_tool_call_output", output="hidden")),
                       event(2, "token_count", info="hidden"), response("assistant", "Visible."))
        self.assertEqual(self.workers()["bird"]["task"], "Codex 子 agent")
        self.assertEqual([e["text"] for e in self.reader.detail("bird")["log"]], ["Visible."])
        append(path, *(message(10+i, str(i) + "看" * 700, "commentary") for i in range(140)),
               message(160, "果" * 1000), event(161, "task_complete"))
        worker = self.workers()["bird"]
        detail = self.reader.detail("bird")
        self.assertEqual(len(worker["summary"]), 300)
        self.assertEqual(len(detail["log"]), 120)
        self.assertTrue(all(len(row["text"]) == 600 for row in detail["log"]))
        self.assertEqual(len(detail["report"]["summary"]), 1000)
        self.assertNotIn("hidden", str(detail))

    def test_mixed_limit_and_ids(self):
        folder = self.root / "plugin_data/codex-fugato"
        job = dict(active("pear", status="completed"), host="codex", backend="claude", summary="Plugin report")
        save(folder, job, dict(active("foreign"), host="antigravity", backend="codex"),
             dict(active("other", sid="other"), host="codex", backend="codex"))
        path = rollout(self.root, "orchard", meta("orchard"), activity(1, "job-pear"))
        rollout(self.root, "job-pear", spawn("job-pear"), message(2, "Native report"), event(3, "task_complete"))
        workers = self.workers()
        self.assertEqual(len(workers), 2)
        self.assertEqual(self.reader.detail("job-pear")["report"]["summary"], "Native report")
        other, = workers.keys() - {"job-pear"}
        self.assertEqual(self.reader.detail(other)["report"]["summary"], "Plugin report")
        append(path, activity(1, "running"))
        for n in range(70):
            append(path, activity(n, str(n)), activity(100+n, str(n), "completed"))
        workers = self.workers()
        self.assertEqual(len(workers), 60)
        self.assertEqual(list(workers)[:3], ["running", "69", "68"])
        self.assertEqual(self.reader.counts(), dict(running=1, waiting=0, done=72, failed=0))

    def test_explicit_plugin_provider_and_conflicting_roots(self):
        folder = self.root / "plugin_data/codex-fugato"
        def job(key, **values):
            return dict(active(key, status="completed"), host="codex", **values)
        save(folder, job("missing"), job("self", backend="codex"), job("unknown", backend="other"),
             job("wrong", backend="antigravity", conversationRoots=["another"]),
             job("gem", backend="antigravity"))
        self.assertEqual([(w["name"], w["backend"]) for w in self.workers().values()], [("Gem", "gemini")])

    def test_large_roster_reads_only_the_selected_history(self):
        rollout(self.root, "orchard", meta("orchard"))
        for i in range(72):
            sid = "leaf" + str(i)
            rollout(self.root, sid, spawn(sid), event(1, "task_started"),
                    *(event(n+2, "agent_message", phase="commentary", message=str(n)) for n in range(60)),
                    event(80, "task_complete"))
        self.assertEqual(len(self.workers()), 60)
        logs = self.reader._stores[0].native.logs
        self.assertLessEqual(sum(len(log.log) for log in logs.values()), 72)
        for i in range(10):
            self.assertEqual(len(self.reader.detail("leaf"+str(i))["log"]), 60)

    def test_stat_torn_replaced_and_links(self):
        parent = rollout(self.root, "orchard", meta("orchard"))
        path = rollout(self.root, "bird", spawn("bird"))
        torn = line(message(2, "Visible.", "commentary"))
        append(path, b'null\n{\n', event(1, "task_started"), torn[:-4])
        self.assertNotIn("activity", self.workers()["bird"])
        with patch.object(crew_codex._Files, "open", side_effect=AssertionError), \
                patch.object(os, "listdir", side_effect=AssertionError):
            self.assertIsNone(self.reader.poll())
            self.assertEqual(self.reader.detail("bird"), EMPTY)
        append(path, torn[-4:])
        self.assertEqual(self.workers()["bird"]["activity"], "Visible.")
        append(path, b"x" * (3 * 1024 * 1024) + b"\n", event(5, "task_complete"))
        self.assertEqual(self.workers()["bird"]["state"], "done")
        path.write_bytes(line(spawn("bird")) + line(event(6, "turn_aborted")))
        self.assertEqual(self.workers()["bird"]["state"], "stopped")
        tmp = self.home / "outside"
        path.rename(tmp)
        path.symlink_to(tmp)
        self.assertFalse(self.workers())
        path.unlink()
        tmp.rename(path)
        self.assertTrue(self.workers())
        parent.parent.rename(self.home / "day")
        parent.parent.symlink_to(self.home / "day", target_is_directory=True)
        self.assertFalse(self.workers())

    def test_bounds_and_rotation(self):
        host = rollout(self.root, "orchard", meta("orchard"), activity(1, "early"))
        child = rollout(self.root, "bird")
        record = line(spawn("bird"))
        append(child, record[:15])
        self.assertEqual(list(self.workers()), ["early"])
        append(child, record[15:], event(5, "task_started"),
               item("FileChange", "bad", changes={"x": dict(type=[])}),
               item("AgentMessage", "large", phase="commentary", content="x" * (2 * 1024 * 1024)),
               message(6, "Visible.", "commentary"))
        self.assertEqual(self.workers()["bird"]["name"], "Agent")
        self.assertEqual(len(self.reader.detail("bird")["log"]), 1)
        # An in-place rewrite can be longer than the previous file.
        host.write_bytes(line(meta("orchard")) + line(activity(8, "another")) + b"{}\n" * 5000)
        self.assertEqual(set(self.workers()), {"bird", "another"})
        with child.open("wb") as stream:
            stream.truncate(crew_codex._LIMIT + 1)
        self.assertEqual(self.reader.detail("bird"), EMPTY)
        self.assertEqual(list(self.workers()), ["another"])

    def test_busy_host_does_not_extend_an_abandoned_dispatch(self):
        host = rollout(self.root, "orchard", meta("orchard"), activity(1, "missing"))
        before = host.stat().st_mtime_ns - 7201 * 10**9
        os.utime(host, ns=(before, before))
        self.assertEqual(self.workers()["missing"]["state"], "stopped")
        append(host, event(2, "task_started"))
        self.assertIsNone(self.reader.poll())
        append(host, b"x" * (3 * 1024 * 1024))
        self.assertIsNone(self.reader.poll())
        append(host, line(activity(3, "invalid")), activity(4, "new"))
        self.assertEqual(list(self.workers()), ["new", "missing"])

    def test_large_host(self):
        path = rollout(self.root, "orchard", meta("orchard"))
        filler = line(dict(type="response_item", payload=dict(type="function_call_output", output="x"*4096)))
        size = 60 * 1024 * 1024
        with path.open("ab") as stream:
            stream.write(filler * (size // 2 // len(filler)))
            stream.write(line(activity(10, "late")))
            stream.write(filler * ((size - stream.tell()) // len(filler)))
            stream.write(b" " * (size - stream.tell() - 1) + b"\n")
        self.assertEqual(path.stat().st_size, size)
        start = time.perf_counter()
        first = self.reader.poll()
        cold = (time.perf_counter() - start) * 1000
        append(path, activity(12, "late", "completed"))
        start = time.perf_counter()
        second = self.reader.poll()
        hot = (time.perf_counter() - start) * 1000
        print(f"60 MiB host, first poll {cold:.3f} ms, one append {hot:.3f} ms")
        self.assertEqual(first["workers"][0]["state"], "running")
        self.assertEqual(second["workers"][0]["state"], "done")
        self.assertLess(cold, 150)
        self.assertLess(hot, 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
