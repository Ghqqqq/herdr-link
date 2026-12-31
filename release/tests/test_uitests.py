"""The screen test runner, without Xcode or simulators."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import uitests


class ScreenTests(unittest.TestCase):
    test_name = "AskUITests/testLongCommandInTheInbox"

    def check_run(self, outcomes, *names, kinds="duo", expected=1):
        def start(call, stdout, **kwargs):
            calls.append(Path(stdout.name).stem)
            how, code = next(runs)
            if isinstance(how, BaseException):
                raise how
            if how:
                name = self.test_name.replace("/", " ")
                for status in how.split():
                    stdout.write(f"Test Case '-[HerdrLinkUITests.{name}]' {status} (1.5 seconds).\n")
            return SimpleNamespace(poll=lambda: code, returncode=code)

        runs, calls = iter(outcomes), []
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            products = Path(folder) / "Build" / "Products"
            products.mkdir(parents=True)
            plan = products / "fake.xctestrun"
            plan.touch()
            (Path(folder) / "screen-build.json").write_text(json.dumps(
                dict(source="fixture", plan=plan.name, digest=uitests.digest(plan))))
            sim = dict(name="test", udid="fake", state="Booted")
            with patch.multiple(uitests, BUILT=folder, LAB=folder, TIMES=str(Path(folder) / "times.json"),
                                LIVE=[], taken=set, simulators=lambda kind: [sim], fingerprint=lambda root: "fixture"), \
                    patch.object(uitests.signal, "signal"), patch.object(uitests.subprocess, "run"), \
                    patch.object(uitests.subprocess, "Popen", start), redirect_stdout(out), \
                    patch.object(sys, "argv", ["uitests.py", "--on", kinds, self.test_name, *names]), \
                    self.assertRaises(SystemExit) as exit:
                uitests.main()
        self.assertEqual(exit.exception.code, expected, out.getvalue())
        self.assertEqual(len(calls), len(outcomes), calls)
        return out.getvalue()

    def test_lane_crash(self):
        output = self.check_run([(OSError("could not start"), 0)])
        self.assertIn("duo-1", output)
        self.assertIn("could not start", output)
        self.assertIn(self.test_name, output)

    def test_exit_in_a_lane_does_not_end_the_run_with_success(self):
        output = self.check_run([(SystemExit(0), 0)])
        self.assertIn("duo-1", output)
        self.assertIn(self.test_name, output)

    def test_work_never_assigned(self):
        with patch.object(uitests, "deal", return_value=[]):
            output = self.check_run([])
        self.assertIn(f"duo: {self.test_name} never reported", output)

    def test_missing_on_one_kind(self):
        output = self.check_run([("passed", 0), (None, 0)], kinds="17,duo")
        self.assertIn("never reported", output)
        self.assertIn(self.test_name, output)

    def test_other_success_cannot_cover_a_missing_test(self):
        missing = "HistoryUITests/testKeptWithoutTheMac"
        output = self.check_run([("passed", 0)], missing)
        self.assertIn(f"duo-1: {missing} never reported", output)

    def test_exit_after_pass(self):
        output = self.check_run([("passed", 65)])
        self.assertIn("duo-1", output)
        self.assertIn("xcodebuild", output)
        self.assertIn("65", output)

    def test_passed_alone_still_fails(self):
        output = self.check_run([("failed", 65), ("passed", 0)])
        self.assertIn("only passed alone", output)
        self.assertNotIn("xcodebuild", output)

    def test_a_later_result_in_the_same_log_cannot_erase_a_failure(self):
        output = self.check_run([("failed passed", 0), ("passed", 0)])
        self.assertIn("only passed alone", output)

    def test_exit_after_retry_is_also_checked(self):
        output = self.check_run([("failed", 65), ("passed", -9)])
        self.assertIn("duo-again: xcodebuild exited with -9", output)
        self.assertIn("only passed alone", output)

    def test_quiet_lane_crash(self):
        quiet = "InboxUITests/testShortOutageMovesNothing"
        with patch.object(uitests, "calm", return_value=True):
            output = self.check_run([("passed", 0), (OSError("no log"), 0)], quiet)
        self.assertIn("duo-alone", output)
        self.assertIn("no log", output)
        self.assertIn(quiet, output)

    def test_web_meter_runs_in_the_quiet_phase(self):
        self.test_name = "WebUITests/testHowLongItTakes"
        with patch.object(uitests, "calm", return_value=True) as calm:
            output = self.check_run([("passed", 65)])
        calm.assert_called_once()
        self.assertIn("duo-alone: xcodebuild exited with 65", output)

    def test_pass(self):
        self.assertIn("1 passed", self.check_run([("passed", 0)], expected=0))

    def test_default_covers_every_class(self):
        self.assertEqual(set(uitests.USUAL), {name.split("/")[0] for name in uitests.tests()})
