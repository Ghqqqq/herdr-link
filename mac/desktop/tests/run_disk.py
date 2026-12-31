"""A folder waiting for macOS must leave the home usable."""
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes
from fakes import desk_module, runtime
from hands import Hands


class Disk(unittest.TestCase):
    def setUp(self):
        self.desk = fakes.World(fakes.quiet()).desk
        self.hand = self.desk.hands = Hands()
        self.addCleanup(self.desk.close)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.slow = self.root/"sleep"
        self.slow.mkdir()
        self.began, self.release = threading.Event(), threading.Event()
        self.visits = []
        self.addCleanup(self.release.set)

    def wait(self, ready):
        end = fakes.REAL()+1
        while not ready() and fakes.REAL() < end:
            self.hand.take()
            self.release.wait(.005)
        self.assertTrue(ready())

    def test_other_folder_launch_and_refresh(self):
        scan = runtime.os.scandir

        def delayed(path):
            if path == self.slow:
                self.visits.append(threading.current_thread())
                self.began.set()
                self.release.wait(5)
            return scan(path)

        with patch.object(runtime.os, "scandir", delayed):
            self.desk.folders(self.slow)
            self.assertTrue(self.began.wait(2))
            fakes.later(4)
            self.hand.take()
            self.assertIn("读不了", self.desk.msg)
            self.desk.folders(self.slow)
            self.wait(lambda: not self.desk.loading)
            self.desk.folders(self.root)
            self.wait(lambda: not self.desk.loading)
            self.assertEqual(self.desk.dirs, [self.slow])
            seen = []
            self.desk.begin("打开", seen.append, "start")
            self.hand.ask("look", seen.append, "look")
            self.wait(lambda: len(seen) == 2)
            self.assertEqual(seen, ["start", "look"])
            self.assertEqual(len(self.visits), 1)
            self.assertTrue(self.visits[0].daemon)
            self.release.set()
            self.wait(lambda: not self.hand.holds("folder"))
            self.assertEqual(self.desk.folder, self.root)

    def test_launch_probe_releases_the_worker(self):
        ref = dict(pane_id="w1:here", terminal_id="term_here", workspace_id="w1", cwd=str(self.root))
        stat = runtime.os.stat

        def delayed(path, *args, **kw):
            if path == str(self.slow):
                self.visits.append(threading.current_thread())
                self.began.set()
                self.release.wait(5)
                raise PermissionError()
            return stat(path, *args, **kw)

        with patch.object(runtime, "ROOT", self.root), patch.object(runtime, "snapshot", return_value=dict(panes=[ref])), \
                patch.object(runtime.os, "stat", delayed), patch.object(runtime, "api") as api:
            self.desk.begin("打开", runtime.launch, ref, "", False, str(self.slow))
            self.assertTrue(self.began.wait(2))
            self.wait(lambda: not self.hand.holds("start"))
            self.desk.begin("打开", runtime.launch, ref, "", False, str(self.slow))
            self.wait(lambda: not self.hand.holds("start"))
            self.assertEqual(len(self.visits), 1)
            self.assertTrue(self.visits[0].daemon)
            api.assert_not_called()

    def test_startup_and_browsing_have_a_shared_limit(self):
        def delayed(path):
            self.visits.append(path)
            self.release.wait(5)
            return True

        with patch.object(runtime, "BASE", self.root), patch.object(Path, "is_dir", delayed):
            self.hand.ask("folders", runtime.usual_folders, directory=runtime.usual_folders)
            self.wait(lambda: self.visits == [self.root])
            for i in range(3):
                self.desk.folders(self.root/str(i))
                self.wait(lambda: len(self.visits) == i+2)
            self.desk.folders(self.root/"another")
            self.wait(lambda: not self.desk.loading)
            self.assertEqual(len(self.visits), 4)
            self.assertNotEqual(self.desk.view, "dirs")  # Never offer to launch in an unread folder.
            self.release.set()
            self.wait(lambda: not self.hand.holds("folders", "folder"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
