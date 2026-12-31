"""Exercise the real Herdr API in a fresh empty home with a private server and no clients."""
from pathlib import Path
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from home import Home, marked
from package import ROOT, RUNTIME, copy
from probe import Failure, LAB, scratch, temporary


class HomeIntegration(unittest.TestCase):
    def test_private_server_dashboard_and_rollback(self):
        work = self.enterContext(temporary(scratch()))
        root = work / ".config/herdr"
        root.mkdir(parents=True)
        self.assertTrue(root.resolve().is_relative_to(LAB / "tmp"))
        copy(ROOT / "mac/desktop/desk", root / "desk", RUNTIME + ("bridge", "assets"))
        copy(ROOT / "mac/bridge", root / "desk/bridge", RUNTIME)
        copy(ROOT / "assets", root / "desk/assets", RUNTIME)
        config = root / "config.toml"
        config.write_text('onboarding = false\n[terminal]\ndefault_shell = "/bin/zsh"\n'
                          'shell_mode = "login"\n[update]\nversion_check = false\nmanifest_check = false\n')
        page = Home(root, False, lambda _: None)
        if len(bytes(page.sock)) >= 104:
            page.sock = self.enterContext(temporary(scratch(socket_suffix="herdr.sock"))) / "herdr.sock"
        env = dict(HOME=str(work), SHELL="/bin/zsh", TERM="xterm-256color", LANG="en_US.UTF-8",
                   PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin", XDG_CONFIG_HOME=str(root.parent),
                   HERDR_CONFIG_PATH=str(config), HERDR_SOCKET_PATH=str(page.sock))
        herdr = "/opt/homebrew/bin/herdr"
        child = subprocess.Popen([herdr, "server"], env=env, cwd=work,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if page.sock.is_socket() or child.poll() is not None:
                    break
                time.sleep(.075)
            self.assertTrue(page.sock.is_socket() and child.poll() is None)
            keep = page.call("workspace.create", cwd=str(work), label="Release test", focus=True)["root_pane"]["pane_id"]
            original = page.call("pane.process_info", pane_id=keep)["process_info"]["shell_pid"]
            self.assertIsNone(page.plan()["old"])
            first, second = work / "a", work / "b"
            first.mkdir()
            second.mkdir()
            page.replace(page.plan(), first)
            plan = page.plan()
            self.assertIsNotNone(plan["old"])
            subprocess.run([herdr, "server", "reload-config"], env=env, cwd=work, timeout=5,
                           capture_output=True, check=True)
            page.replace(plan, second)
            page.restore(plan, second)
            # Start a real dashboard with no available worker in its private
            # HOME. Its early frame looks normal during the initial grace period.
            (root / "desk/bridge/worker.py").rename(work / "withheld-worker.py")
            broken = work / "broken"
            broken.mkdir()
            plan = page.plan()
            with self.assertRaisesRegex(Failure, "桥接尚未就绪"):
                page.replace(plan, broken)
            page.restore(plan, broken)
            snapshot = page.snapshot()
            self.assertEqual(sum(map(marked, snapshot["panes"])), 1)
            self.assertIsNotNone(page.find(snapshot, plan["old"]))
            self.assertEqual(snapshot["focused_pane_id"], keep)
            self.assertEqual(page.call("pane.process_info", pane_id=keep)["process_info"]["shell_pid"], original)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(3)
