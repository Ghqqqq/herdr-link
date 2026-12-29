"""Control panel against the private Herdr fixture and a staged Mac home."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

MAC = Path(__file__).resolve().parents[1]
PANEL = MAC/"desktop/panel"
sys.path.insert(0, str(MAC/"bridge/tests"))
from run_worker import NEW, SHELL, TID, Server, pane
from run_engine import sources
from launch_cases import SWITCHES


class Panel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.binary = root/"check"
        source = root/"main.swift"
        source.write_text("""
import Foundation
func NSHomeDirectory() -> String { CommandLine.arguments[2] }
let api = Herdr(path: CommandLine.arguments[1])
let snapshot = try api.snapshot()
guard let item = snapshot.context else { exit(2) }
print(item.kind, item.state, item.status, snapshot.items[0].id == item.id, snapshot.focused == nil)
if CommandLine.arguments.count > 3 {
    do { try api.newTab(item, CommandLine.arguments[3]) } catch { exit(3) }
}
""")
        subprocess.run(["swiftc", "-module-cache-path", root/"cache", PANEL/"API.swift", source,
                        "-o", cls.binary], check=True, timeout=60)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp")))
        desk = self.home/".config/herdr/desk"
        omit = shutil.ignore_patterns("bridge", "__pycache__", "tests", "*.lock", "lock")
        shutil.copytree(MAC/"desktop/desk", desk, ignore=omit)
        shutil.copytree(MAC/"bridge", desk/"bridge", ignore=omit)
        with (desk/"bridge/herdr.py").open("a") as f:
            f.write('\nCODEX = "/nonexistent/codex"\n')
        with (desk/"bridge/claude_link.py").open("a") as f:
            f.write("\ndef switches():\n    return []\n")
        sources(SimpleNamespace(base=self.home))
        (self.home/".custom").rename(self.home/".codex")
        self.state = desk.parent/"desk-state"
        self.state.mkdir()
        self.server = s = self.enterContext(Server(self.home/"h"))
        self.ref = ref = s.panes[SHELL]
        ref.update(cwd=str(self.home), agent_status="unknown")
        live = pane("term_live", None)
        live["tokens"] = dict(hd_live="1", hd_live_own="term_live", hd_live_for=ref["pane_id"], hd_live_tid=SHELL,
                              hd_live_at=str(int(time.time())))
        s.panes["term_live"] = live
        s.panes[TID]["cwd"] = ref["cwd"]
        reply = s.reply

        def respond(method, params):
            result = reply(method, params)
            if method == "session.snapshot":
                result["snapshot"].update(focused_pane_id=live["pane_id"])
            if method == "agent.start" and self.replace:
                s.panes[NEW]["terminal_id"] = "term_other"
            return result

        self.replace = False
        s.reply = respond
        thread = threading.Thread(target=s.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(s.shutdown)

    def run_panel(self, *args, status=0):
        r = subprocess.run([self.binary, self.server.server_address, self.home, *args],
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(self.server.errors, [])
        self.assertEqual(r.returncode, status, r.stderr)
        return r.stdout.strip()

    def test_agent_only_and_reuse(self):
        agent = dict(pane_id=self.ref["pane_id"], terminal_id=SHELL, agent="claude-code", agent_status="blocked")
        self.server.agents.append(agent)
        self.assertEqual(self.run_panel(), "claude blocked 待确认 true true")
        agent.update(agent="antigravity_cli", launch_pending=True)
        self.assertIn("agy booting 启动中", self.run_panel())
        agent["terminal_id"] = "term_old"
        self.assertIn("unknown 终端", self.run_panel())

    def test_settings_and_new_tab_from_live(self):
        for kind, model in (("codex", "gpt-6.3-astra"), ("claude", "opus"), ("agy", "gemini-4-neon")):
            with self.subTest(kind=kind):
                s = self.server
                s.panes.pop(NEW, None)
                s.agents.clear()
                s.effects.clear()
                access = "full" if kind == "claude" else "ask"
                (self.state/"settings.json").write_text(json.dumps({
                    kind+".model":model, kind+".effort":"high", kind+".access":access}))
                self.assertTrue(self.run_panel(kind).endswith("true"))
                create, start = s.effects[:2]
                self.assertEqual(create[0], "tab.create")
                self.assertTrue(create[1]["focus"])
                self.assertEqual(create[1]["workspace_id"], self.ref["workspace_id"])
                self.assertEqual(create[1]["cwd"], self.ref["cwd"])
                self.assertEqual(start[0], "agent.start")
                self.assertEqual(start[1]["kind"], kind)
                args = ["-m", model, "-c", 'model_reasoning_effort="high"'] if kind == "codex" else [
                    "--model", model, "--effort", "high"]
                self.assertEqual(start[1].get("args"), ([SWITCHES[kind]] if access == "full" else [])+args)

    def test_source_replaced_under_launch_lock(self):
        s = self.server
        reply = s.reply
        def replace(method, params):
            if method == "session.snapshot" and len(s.snapshot_at) == 2:
                self.ref.update(terminal_id="term_other", workspace_id="other", cwd="/tmp")
            return reply(method, params)
        s.reply = replace
        self.run_panel("claude", status=3)
        self.assertEqual(len(s.snapshot_at), 3)
        self.assertEqual(s.effects, [])
        self.assertEqual(s.attempts, [])

    def test_replaced_during_busy_retry(self):
        self.server.start_busy = 1
        self.replace = True
        self.run_panel("claude", status=3)
        self.assertEqual(len(self.server.attempts), 1)
        self.assertEqual([e[0] for e in self.server.effects], ["tab.create"])

    def test_reply_names_another_terminal(self):
        self.replace = True
        self.run_panel("claude", status=3)
        self.assertEqual(len(self.server.attempts), 1)


if __name__ == "__main__":
    unittest.main()
