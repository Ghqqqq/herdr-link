"""No Xcode or device calls. Exercise the pinned-device and in-place recovery paths."""
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("iphone", HERE / "sign-iphone.py")
phone = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = phone
spec.loader.exec_module(phone)

UDID = "00000000-0000000000000000"
TARGET = phone.Target("TEST", phone.sha(UDID.encode()))


def row(udid=UDID, transport="wired", mode="enabled", paired="paired"):
    return dict(identifier="pinned", connectionProperties=dict(transportType=transport, pairingState=paired),
                hardwareProperties=dict(udid=udid, productType="iPhoneTest"),
                deviceProperties=dict(developerModeStatus=mode))


class Phone(unittest.TestCase):
    def test_only_exact_paired_wired_device(self):
        self.assertEqual(phone.choose([row()], TARGET), "pinned")
        for devices in ([], [row(transport="wireless")], [row("F" * 24)], [row(), row()],
                        [row(mode="disabled")], [row(paired="unpaired")]):
            with self.assertRaises(phone.Failure):
                phone.choose(devices, TARGET)

    def test_locked(self):
        with patch.object(phone, "device_result", return_value={"devices": [row()]}), \
                patch.object(phone, "invoke", return_value=dict(passcodeRequired=True, unlockedSinceBoot=True)):
            with self.assertRaisesRegex(phone.Failure, "解锁"):
                phone.phone(TARGET)

    def test_login_required(self):
        with patch.object(phone.subprocess, "run", return_value=type("Result", (), {"returncode": 1})):
            with self.assertRaisesRegex(phone.Failure, "登录"):
                phone.command(["dummy"], phone.LOGIN)

    def test_profile_wrong_target_or_team(self):
        data = dict(TeamIdentifier=["TEST"], Entitlements={"application-identifier": "TEST." + phone.BUNDLE},
                    LocalProvision=True, ProvisionedDevices=[UDID], ExpirationDate=datetime(2030, 1, 1))
        with patch.object(phone, "command", return_value=phone.plistlib.dumps(data)):
            self.assertEqual(phone.profile("dummy", TARGET).year, 2030)
            for target in (phone.Target("other", TARGET.pin), phone.Target("TEST", "0" * 64)):
                with self.assertRaises(phone.Failure):
                    phone.profile("dummy", target)

    def leftover(self, attached, later=None):
        """What is left of a closed app. `later`: the processes seen the second time."""
        app = [dict(processIdentifier=7, executable="/x/HerdrLink.app/HerdrLink")]
        ended, looks = [], []

        def invoke(device, group, action, *rest, **more):
            if action == "terminate":
                ended.append(rest[-1])
                return {}
            looks.append(1)
            return dict(runningProcesses=[] if ended else app if later is None or len(looks) == 1 else later)

        with patch.object(phone, "invoke", side_effect=invoke), patch.object(phone.time, "sleep"), \
                patch.object(phone, "attached", side_effect=attached):
            phone.close_leftover("pinned")
        return ended

    def test_only_an_unconnected_leftover_process_is_ended(self):
        self.assertEqual(self.leftover([False, False]), [], "can be connected to another Mac")
        self.assertEqual(self.leftover([True]), [])
        self.assertEqual(self.leftover([False, True]), [], "opened while waiting")
        other = [dict(processIdentifier=8, executable="/x/HerdrLink.app/HerdrLink")]
        self.assertEqual(self.leftover([False, False], other), [], "another process, just started")

    def test_running_on_another_mac_with_no_backup(self):
        app = dict(processIdentifier=7, executable="/x/HerdrLink.app/HerdrLink")
        with patch.object(phone, "phone", return_value="pinned"), \
                patch.object(phone, "installed_version", return_value=("3.0.0", "10")), \
                patch.object(phone, "invoke", return_value=dict(runningProcesses=[app])) as invoke, \
                patch.object(phone, "attached", return_value=False), patch.object(phone.time, "sleep"), \
                patch.object(phone, "build", return_value=(Path("new"), None)), \
                patch.object(phone, "cached", return_value=None):
            with self.assertRaises(phone.Failure):
                phone.install(TARGET)
            self.assertTrue(all(call.args[1:3] == ("info", "processes") for call in invoke.call_args_list))

    def test_unknown_connection_counts_as_connected(self):
        with patch.object(phone.Path, "read_text", side_effect=OSError):
            self.assertTrue(phone.attached())
        for text in ("{}", "no", "[]"):
            with patch.object(phone.Path, "read_text", return_value=text):
                self.assertTrue(phone.attached())

    def test_generic_does_not_discover_phones_or_update_profile(self):
        with patch.object(phone, "source_hash", return_value="input"), \
                patch.object(phone, "node", side_effect=AssertionError), \
                patch.object(phone, "has_local_profile", return_value=False), \
                patch.object(phone, "device_result", side_effect=AssertionError), \
                patch.object(phone.subprocess, "run", side_effect=AssertionError):
            with self.assertRaisesRegex(phone.Failure, "有效本地描述文件"):
                phone.build(TARGET, generic=True)

    def test_empty_node_cache_explains_how_to_fill_it(self):
        work = phone.scratch()
        script = work / "ios/NodeBridge/build.sh"
        script.parent.mkdir(parents=True)
        shutil.copy2(HERE.parent / "ios/NodeBridge/build.sh", script)
        go = work / ".toolchain/go/bin/go"
        go.parent.mkdir(parents=True)
        go.write_text("#!/bin/sh\nexit 1\n")
        go.chmod(0o700)
        result = subprocess.run(["/bin/bash", script, "mac"], env=dict(HOME=str(work), PATH="/usr/bin:/bin"),
                                capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("go mod download", result.stderr)

    def test_install_or_recover_without_uninstall(self):
        for fail in ("", "install", "launch", "no process", "runtime", "verification", "disconnect", "stale"):
            with self.subTest(fail=fail):
                self.flow(fail)

    def test_review_recheck_before_fallback(self):
        for changed in ("running", "device"):
            with self.subTest(changed=changed):
                old = ("3.0.0", "10")
                current = old
                attempts = []
                def deploy(device, app, expected):
                    nonlocal current
                    attempts.append(expected)
                    current = expected
                    if expected == phone.VERSION:
                        raise phone.Failure("version query interrupted after launch")
                last = "other" if changed == "device" else "pinned"
                with patch.object(phone, "phone", side_effect=["pinned"] * 3 + [last]), \
                        patch.object(phone, "installed_version", side_effect=lambda device: current), \
                        patch.object(phone, "running", side_effect=lambda device: changed == "running" and current == phone.VERSION), \
                        patch.object(phone, "build", return_value=(Path("new"), None)), \
                        patch.object(phone, "cached", return_value=(Path("old"), None)), \
                        patch.object(phone, "deploy", side_effect=deploy), patch.object(phone, "verify"), \
                        patch.object(phone, "say"):
                    with self.assertRaisesRegex(phone.Failure, "未能确认回退"):
                        phone.install(TARGET)
                    self.assertEqual(attempts, [phone.VERSION])

    def flow(self, fail):
        work = phone.scratch()
        old = work / "old.app"
        new = work / "new.app"
        expiry = datetime.now(timezone.utc) + timedelta(days=3)
        current = phone.OLD
        launches = []
        installs = []
        snapshots = 0

        def fake(*args, **kwargs):
            nonlocal current, snapshots
            if args == ("list", "devices"):
                snapshots += 1
                if (fail == "disconnect" and installs) or (fail == "stale" and snapshots == 2):
                    return {"devices": []}
                return {"devices": [row()]}
            self.assertEqual(args[0], "device")
            self.assertEqual(args[3:5], ("--device", "pinned"))
            cmd = args[1:3]
            if cmd == ("info", "lockState"):
                return dict(passcodeRequired=False, unlockedSinceBoot=True)
            if cmd == ("info", "apps"):
                version, build = current
                if fail == "verification" and current == phone.VERSION and not launches and len(installs) == 1:
                    if getattr(fake, "once", False) is False:
                        fake.once = True
                        build = "wrong"
                return {"apps": [dict(name="HerdrLink", bundleIdentifier=phone.BUNDLE,
                                     version=version, bundleVersion=build, builtByDeveloper=True)]}
            if cmd == ("info", "processes"):
                running = launches and not (current == phone.VERSION and fail == "runtime")
                return {"runningProcesses": [dict(executable="/mock/HerdrLink.app/HerdrLink")] if running else []}
            if cmd == ("install", "app"):
                which = Path(args[-1])
                installs.append(which)
                if fail == "install":
                    raise phone.Failure("failed")
                current = phone.OLD if which == old else phone.VERSION
                return {}
            if cmd == ("process", "launch"):
                if current == phone.VERSION and fail == "no process":
                    raise phone.Failure("failed before launch")
                launches.append(current)
                if current == phone.VERSION and fail in ("launch", "disconnect"):
                    raise phone.Failure("failed")
                return {}
            raise AssertionError(cmd)

        with patch.object(phone, "device_result", side_effect=fake), patch.object(phone, "verify", return_value=expiry), \
                patch.object(phone, "original", return_value=(old, expiry)), \
                patch.object(phone, "build", return_value=(new, expiry)), patch.object(phone.time, "sleep"), \
                patch.object(phone, "say"):
            if fail:
                with self.assertRaises(phone.Failure) as error:
                    phone.install(TARGET)
                if fail in ("disconnect", "launch"):
                    self.assertIn("未能确认回退", str(error.exception))
                    self.assertEqual(current, phone.VERSION)
                    self.assertEqual(installs, [new])
                elif fail == "stale":
                    self.assertEqual(installs, [])
                else:
                    self.assertEqual(current, phone.OLD)
                    self.assertEqual(installs, [new] if fail == "install" else [new, old])
            else:
                phone.install(TARGET)
                self.assertEqual(installs, [new])
                self.assertEqual(launches, [phone.VERSION])
                self.assertTrue((work / "installed").is_file())
