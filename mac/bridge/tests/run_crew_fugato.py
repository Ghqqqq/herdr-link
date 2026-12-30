"""Isolated v2 integration with the normal bridge worker and a simulated phone."""
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_crew_agy import active, heartbeat, save, write, T
from run_crew_codex import activity, event, message as agent_message, rollout, spawn
from run_feed import codex_mcp, meta, plugin_report, response
from feed import Roots, open_feed
from run_worker import fixture, pane, TID


class TestPluginCrew(unittest.TestCase):
    def test_round_and_body_survive_without_job(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            reports = [plugin_report(turnCount=n, status="completed", summary=str(n)*5000) for n in (1, 2)]
            rollout(root, "orchard", meta("orchard"),
                    *(codex_mcp(str(n), "wait", {}, report) for n, report in enumerate(reports)))
            feed = open_feed("codex", dict(kind="id", value="orchard"), "", Roots([], [root], [], root))
            self.addCleanup(feed.close)
            one, two = feed.snapshot(10).items
            self.assertEqual([one["worker"].get("round"), two["worker"].get("round")], [1, 2])
            self.assertEqual(one["worker"]["id"], two["worker"]["id"])
            self.assertNotEqual(one["id"], two["id"])
            for item, report in zip((one, two), reports):
                self.assertEqual(feed.detail(item["id"]).body, report["summary"])

    def test_codex_opens_mixed_crew_and_clears_on_switch(self):
        with fixture(real_worker=True) as (phone, server):
            root = phone.base / ".custom"
            folder = root / "plugin_data/codex-fugato"
            rollout(root, "orchard", meta("orchard"), response("user", "Compare"), activity(10, "finch"))
            rollout(root, "finch", spawn("finch"), event(11, "task_started"),
                    agent_message(12, "Checking fruit.", "commentary"))
            rollout(root, "next", meta("next"), response("user", "Compare"))
            a, b = active("apple", status="needs_answer"), active("pear", status="completed")
            a.update(backend="claude", host="codex", title="Check shape", prompt="PRIVATE BRIEF")
            b.update(backend="antigravity", host="codex", summary="Tested", completedAt=T+3000,
                     commandsRan=[dict(command="test", status="failed")])
            wrong = active("other", sid="other")
            wrong.update(backend="claude", host="codex")
            forged = active("forged")
            forged.update(backend="unknown", host="codex")
            foreign = dict(active("foreign"), backend="codex", host="antigravity")
            save(folder, a, b, wrong, forged, foreign)
            heartbeat(folder, a)
            conv = dict(id="orchard", rootId="orchard")
            write(folder / "journal.json", dict(version=1, entries=[
                dict(conversation=conv, type="verdict", verdict="rework", jobIds=["pear"], createdAt=T+4000),
                dict(conversation=conv, type="goal", mode="duel", criteria=2, title="Review", createdAt=T)]))
            server.panes[TID] = pane(TID, "codex")
            server.panes[TID]["agent_session"].update(value="orchard")
            server.event("pane.updated")
            phone.wait_card(TID, agent="codex", feed="ready", crew=dict(running=1, waiting=1, done=1, failed=0))
            phone.send("feed.open", id=TID)
            message = phone.get("crew")
            self.assertNotIn("PRIVATE BRIEF", str(message))
            self.assertEqual(message["run"]["mode"], "duel")
            self.assertEqual([w["backend"] for w in message["workers"]], ["codex", "claude", "gemini"])
            self.assertEqual(message["workers"][0]["activity"], "Checking fruit.")
            self.assertEqual(message["workers"][1]["question"], "Which tree?")
            self.assertEqual(message["workers"][2]["verdict"], "rework")
            phone.send("crew.detail", id=TID, worker="finch", nonce="mixed_native")
            self.assertEqual(phone.get("crew.detail")["log"][0]["text"], "Checking fruit.")
            phone.send("crew.detail", id=TID, worker="job-pear", nonce="mixed_job")
            self.assertEqual(phone.get("crew.detail")["report"]["failedChecks"], 1)
            server.panes[TID]["agent_session"]["value"] = "next"
            server.event("pane.updated")
            self.assertEqual(phone.get("crew")["workers"], [])
            phone.send("crew.detail", id=TID, worker="job-pear", nonce="mixed_old")
            self.assertIsNone(phone.get("crew.detail")["report"])
            phone.send("crew.detail", id=TID, worker="finch", nonce="mixed_old_native")
            self.assertEqual(phone.get("crew.detail")["log"], [])


if __name__ == "__main__":
    unittest.main()
