"""The home may be invoked again before Herdr has detected the assistant."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_launch import NEW, fixture, runtime
from run_worker import pane


class PendingLaunch(unittest.TestCase):
    def test_partial_lock_does_not_prevent_launch(self):
        with fixture() as (home, server, ref):
            (home / "launch.lock").write_text('{"unfinished":')
            with patch.object(runtime, "_start_assistant", return_value="new"):
                self.assertEqual(runtime.launch(ref, "claude"), "new")

    def test_new_shell_is_not_a_second_start(self):
        with fixture() as (home, server, ref):
            shell = pane(NEW, None)
            shell["cwd"] = str(home)
            def start(*args):
                server.panes[NEW] = shell
                server.screens[NEW] = "$"
                return shell["pane_id"]
            with patch.object(runtime, "_start_assistant", side_effect=start) as launch:
                pid = runtime.launch(ref, "claude")
                self.assertEqual(runtime.launch(ref, "claude"), pid)
                self.assertEqual(launch.call_count, 1)
                shell["agent"] = "claude"
                self.assertEqual(runtime.launch(ref, "claude"), pid)
                self.assertEqual(launch.call_count, 1)
                shell["agent"] = None
                runtime.launch(ref, "claude")
                self.assertEqual(launch.call_count, 2)
                runtime.launch(ref, "claude", force=True)
                self.assertEqual(launch.call_count, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
