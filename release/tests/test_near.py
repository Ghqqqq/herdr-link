"""A clock, the same offline signing doubles and a phone moving in and out of reach."""
from datetime import timedelta
import json
import os
import subprocess
import unittest
from unittest.mock import patch

import test_iphone
from test_iphone import phone, row

DEVICE_RESULT = phone.device_result


class Near(unittest.TestCase):
    def setUp(self):
        self.lab = lab = test_iphone.Renewal()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        self.old = lab.seed()
        self.seconds = 0
        self.wall = 0
        self.reads = 0
        self.work = lab.home / "scratch"
        self.reminder = lab.home / ".config/herdr/desk-state/iphone-signature.json"
        self.enterContext(patch.object(phone.time, "monotonic", lambda: self.seconds))
        self.enterContext(patch.object(phone.time, "time", lambda: self.wall + self.seconds))
        self.enterContext(patch.object(phone.time, "sleep", self.advance))
        self.enterContext(patch.object(phone, "scratch", self.scratch))

    def scratch(self):
        self.work.mkdir()
        return self.work

    def advance(self, seconds):
        self.seconds += seconds

    def visits(self, *states):
        def visit(*args, **kwargs):
            if args == ("list", "devices"):
                self.assertTrue(self.lab.builds, "prepare while the phone is away")
                self.reads += 1
                if self.state == "timeout":
                    raise subprocess.TimeoutExpired("list", 1)
                if self.state == "away":
                    return {"devices": []}
                device = row(transport="localNetwork")
                if self.state == "other":
                    return {"devices": [row("F" * 24)]}
                if self.state == "two":
                    return {"devices": [device, row("F" * 24)]}
                return {"devices": [device]}
            if args[1:3] == ("info", "lockState") and self.state == "locked":
                return dict(passcodeRequired=True, unlockedSinceBoot=True)
            if args[1:3] == ("info", "lockState") and self.state == "dropped":
                raise phone.Failure(phone.UNCLEAR)    # the radio link went in the middle of it
            if args[1:3] == ("info", "processes") and self.state == "open":
                return {"runningProcesses": [dict(executable="/test/HerdrLink.app/HerdrLink")]}
            if args[1:3] == ("info", "apps") and self.state == "newer":
                return {"apps": [dict(name="HerdrLink", bundleIdentifier=phone.BUNDLE,
                                      builtByDeveloper=True, version="99.0.0", bundleVersion="99")]}
            if args[1:3] == ("install", "app"):
                self.assertEqual(self.state, "ready")
            return self.lab.device_result(*args, **kwargs)
        self.states = states
        self.enterContext(patch.object(phone, "device_result", visit))

    @property
    def state(self):
        return self.states[min(self.reads, len(self.states)) - 1]

    def test_arrival_locked_open_and_loss_during_recheck(self):
        self.visits("away", "away", "locked", "locked", "open", "open", "dropped", "ready", "away", "timeout", "ready", "ready")
        phone.main(["--when-near"])
        self.lab.installed(self.lab.offer)
        self.assertEqual(len(self.lab.builds), 1)
        self.assertEqual(self.reads, 12)
        for word in ("Wi-Fi", "解锁", "完全退出"):
            self.assertEqual(sum(word in line for line in self.lab.messages), 1, self.lab.messages)
        self.assertGreaterEqual(self.seconds, 9 * 3)

    def test_wrong_phone_two_phones_and_newer_build_stop(self):
        for state in ("other", "two", "newer"):
            with self.subTest(state=state):
                self.visits("ready", state)
                self.reads = 0
                with self.assertRaisesRegex(phone.Failure, "其他设备|状态有变化"):
                    phone.main(["--when-near", "1"])
                self.assertEqual(self.reads, 2)
                self.assertFalse(self.lab.installs)

    def test_deadline_including_last_probe(self):
        self.visits("away")
        with self.assertRaisesRegex(phone.Failure, "等待时间"):
            phone.main(["--when-near", "0.01"])
        self.assertAlmostEqual(self.seconds, 36)
        self.assertGreater(self.reads, 1)
        self.assertLess(self.reads, 15)
        self.assertFalse(self.lab.installs)
        self.visits("ready")
        def late(_):
            self.seconds += 60
            return False
        with patch.object(phone, "running", late), self.assertRaisesRegex(phone.Failure, "等待时间"):
            phone.main(["--when-near", "0.01"])
        self.assertFalse(self.lab.installs)

    def test_only_wait_before_deploy(self):
        self.visits("ready")
        with patch.object(phone, "deploy", side_effect=phone.Failure(phone.CONNECT)) as deploy, \
                self.assertRaisesRegex(phone.Failure, "未能确认回退"):
            phone.main(["--when-near"])
        # An uncertain installation still makes the existing verified rollback attempt.
        self.assertEqual([call.args[1] for call in deploy.call_args_list],
                         [next(self.lab.out.glob("2*/HerdrLink.app")), self.old])

    def test_mac_wakes_after_wait_expired(self):
        self.visits("away", "ready")
        def sleep(_):
            self.wall += 7200
        with patch.object(phone.time, "sleep", sleep), self.assertRaisesRegex(phone.Failure, "等待时间"):
            phone.main(["--when-near"])
        self.assertFalse(self.lab.installs)

    def test_device_probe_cannot_outlive_wait(self):
        # Exercise the actual command timeout with the tool replaced.
        def tool(args, **kwargs):
            if "devicectl" in args:
                self.assertLessEqual(kwargs["timeout"], 3.6)
                self.advance(kwargs["timeout"])
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return self.lab.run_tool(args, **kwargs)
        with patch.object(phone, "device_result", DEVICE_RESULT), patch.object(phone.subprocess, "run", tool), \
                self.assertRaisesRegex(phone.Failure, "等待时间"):
            phone.main(["--when-near", "0.001"])
        self.assertFalse(self.lab.installs)

    def test_invalid_or_test_invocations_never_build(self):
        with patch.object(phone, "previous_target", side_effect=AssertionError):
            for value in ("-1", "0", "nan", "inf", "1e308", "later", "--install"):
                with self.subTest(value=value), self.assertRaises(phone.Failure):
                    phone.main(["--when-near", value])
            with patch.dict(os.environ, HERDR_TEST_ROOT="test"), self.assertRaisesRegex(phone.Failure, "测试环境"):
                phone.main(["--when-near"])

    def test_status_json_and_installed_reminder_have_only_expiry(self):
        def check(end):
            expected = {"expiry": int(end.timestamp()) if end else None}
            with patch.object(phone, "device_result", side_effect=AssertionError), \
                    patch.object(phone, "previous_target", side_effect=AssertionError):
                phone.main(["--status", "--json"])
            self.assertEqual(json.loads(self.lab.messages[-1]), expected)
            return expected
        check(self.lab.old)
        self.assertFalse(self.reminder.exists())
        phone.main(["--install"])
        self.assertEqual(json.loads(self.reminder.read_text()), check(self.lab.offer))
        expired = self.lab.now - timedelta(days=1)
        phone.record_install(self.old, phone.OLD, expired)
        self.assertEqual(json.loads(self.reminder.read_text()), check(expired))
        with patch.object(phone, "last_install", return_value=None):
            check(None)

    def test_signature_scratch_is_scoped_and_keep_only_on_failure(self):
        phone.main(["--install"])
        self.assertFalse(self.work.exists())
        receipt = self.lab.installed(self.lab.offer)
        saved = next(self.lab.out.glob("profiles-*")) / "0" / self.lab.profile.name
        self.assertTrue(saved.is_file())
        self.lab.profile = self.lab.profile.with_name("new.mobileprovision")
        phone.main(["--generic", "--keep-failed"])
        self.assertFalse(self.work.exists())
        self.lab.error = b"/test/Example.swift:1:1: error: compile"
        for flags in ([], ["--keep-failed"]):
            with self.assertRaisesRegex(phone.Failure, "Swift"):
                phone.main(["--generic", *flags])
            self.assertEqual(self.work.exists(), bool(flags))
            self.assertTrue(receipt.is_file() and saved.is_file() and self.old.is_dir())
