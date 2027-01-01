"""No Xcode or device calls. Exercise the pinned-device and in-place recovery paths."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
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
    def setUp(self):
        self.enterContext(patch.object(phone, "OUT", Path(self.enterContext(tempfile.TemporaryDirectory()))))
        self.enterContext(patch.dict(os.environ, HOME=str(phone.OUT)))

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
        work = self.enterContext(phone.temporary(phone.scratch()))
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
        work = self.enterContext(phone.temporary(phone.scratch()))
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
                    if fail != "install":
                        self.assertEqual(phone.last_install(), (phone.OLD, expiry))
            else:
                phone.install(TARGET)
                self.assertEqual(installs, [new])
                self.assertEqual(launches, [phone.VERSION])
                self.assertTrue((work / "installed").is_file())


class Renewal(unittest.TestCase):
    def expired_upgrade(self, transport="wired"):
        old = ("3.5.0", "20")
        self.old = self.now - timedelta(hours=1)
        with patch.object(phone, "VERSION", old):
            self.seed(changed=True)
        def visit(*args, **kwargs):
            if args == ("list", "devices"):
                return {"devices": [row(transport=transport)]}
            if args[1:3] == ("info", "apps") and not self.installs:
                with patch.object(phone, "VERSION", old):
                    return self.device_result(*args, **kwargs)
            return self.device_result(*args, **kwargs)
        self.enterContext(patch.object(phone, "device_result", visit))

    def test_expired_previous_build_needs_explicit_consent(self):
        self.expired_upgrade()
        with patch("builtins.input", return_value="n") as ask, self.assertRaises(phone.Failure):
            phone.main(["--install"])
        self.assertFalse(self.installs)
        ask.assert_called_once()
        self.assertIn("无法回退", self.messages[-1])
        with patch("builtins.input", return_value="y"):
            phone.main(["--install"])
        self.installed(self.offer)

    def test_expired_when_near_rechecks_after_consent(self):
        self.expired_upgrade("localNetwork")
        self.enterContext(patch("select.select", return_value=([phone.sys.stdin], [], [])))
        with patch("builtins.input", return_value="y"), \
                patch.object(phone, "installed_version", side_effect=[("3.5.0", "20"), ("3.5.0", "19")]), \
                self.assertRaisesRegex(phone.Failure, "状态有变化"):
            phone.main(["--when-near"])
        self.assertFalse(self.installs)
        with patch("builtins.input", return_value="y"):
            phone.main(["--when-near"])
        self.installed(self.offer)

    def test_expired_consent_cannot_outlive_wait(self):
        self.expired_upgrade()
        elapsed = 0
        def idle(readers, writers, errors, timeout):
            nonlocal elapsed
            elapsed += timeout
            return [], [], []
        with patch("select.select", idle), patch.object(phone.time, "monotonic", lambda: elapsed), \
                patch("builtins.input", side_effect=AssertionError("unbounded wait")), \
                self.assertRaisesRegex(phone.Failure, "等待时间"):
            phone.main(["--when-near", "0.001"])
        self.assertAlmostEqual(elapsed, 3.6)
        self.assertFalse(self.installs)

    def test_unverified_backup_does_not_offer_expiry_exception(self):
        self.expired_upgrade()
        (self.out / "01" / phone.APP / "Info.plist").write_bytes(b"changed")
        with patch("builtins.input", side_effect=AssertionError), self.assertRaisesRegex(phone.Failure, "原版本备份"):
            phone.main(["--install"])
        self.assertFalse(self.installs)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        for key in ("HERDR_TEST_ROOT", "CODEX_CI"):
            os.environ.pop(key, None)
        mask = os.umask(0o077)
        os.umask(mask)
        self.addCleanup(os.umask, mask)
        self.now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.old = self.now + timedelta(days=3)
        self.offer = self.now + timedelta(days=7)
        self.error = b""
        self.builds, self.installs, self.messages = [], [], []
        self.dirs = [self.home / "Library/Developer/Xcode/UserData/Provisioning Profiles",
                     self.home / "Library/MobileDevice/Provisioning Profiles"]
        for folder in self.dirs:
            folder.mkdir(parents=True)
        self.profile = self.dirs[0] / "original.mobileprovision"
        self.root = self.home / "source"
        for name in ("Source", "Vendor", "Resources", "Tests", "UITests", "NodeBridge", "_build/Node"):
            (self.root / "ios" / name).mkdir(parents=True)
        (self.root / "assets").mkdir()
        (self.root / "ios/project.yml").touch()
        self.out = self.home / "out/iphone"
        self.enterContext(patch.multiple(phone, ROOT=self.root, OUT=self.out,
                                         now=lambda: self.now, local_target=lambda: TARGET, previous_target=lambda: TARGET,
                                         scratch=lambda: Path(tempfile.mkdtemp(dir=self.home)),
                                         node=lambda base: None, say=self.messages.append,
                                         device_result=self.device_result))
        self.enterContext(patch.object(phone.time, "sleep"))
        self.enterContext(patch.object(phone.subprocess, "run", self.run_tool))

    def data(self, end, *, team="TEST", bundle=phone.BUNDLE, devices=(UDID,), local=True):
        return plistlib.dumps(dict(TeamIdentifier=[team], LocalProvision=local,
                                   Entitlements={"application-identifier": team + "." + bundle},
                                   ProvisionedDevices=list(devices), ExpirationDate=end.replace(tzinfo=None)))

    def app(self, path, profile):
        path.mkdir(parents=True)
        (path / "embedded.mobileprovision").write_bytes(profile)
        (path / "Info.plist").write_bytes(plistlib.dumps(dict(
            CFBundleIdentifier=phone.BUNDLE, DTPlatformName="iphoneos",
            CFBundleShortVersionString=phone.VERSION[0], CFBundleVersion=phone.VERSION[1])))

    def seed(self, *, changed=False, installed_end=None):
        self.profile.write_bytes(self.data(self.old))
        app = self.out / "01" / phone.APP
        self.app(app, self.data(installed_end or self.old))
        (app.parent / "signed.json").write_text(json.dumps(dict(
            source=phone.source_hash(self.root), app=phone.digest(app))))
        (app.parent / "installed").write_text("verified\n")
        if changed:
            (self.root / "ios/Source/new.swift").touch()
        return app

    def run_tool(self, args, **kwargs):
        tool = Path(args[0]).name
        out = b""
        if tool == "security":
            self.assertTrue(args[-1].is_relative_to(self.home))
            out = args[-1].read_bytes()
        elif tool == "codesign":
            out = plistlib.dumps({"application-identifier": TARGET.team + "." + phone.BUNDLE,
                                  "com.apple.developer.team-identifier": TARGET.team})
        elif tool == "xcodebuild":
            updates = "-allowProvisioningUpdates" in args
            self.builds.append((updates, self.profile.exists()))
            if self.error:
                return subprocess.CompletedProcess(args, 65, b"", self.error)
            if self.profile.exists():
                data = self.profile.read_bytes()
            elif updates and self.offer:
                data = self.data(self.offer)
                (self.profile.parent / "new.mobileprovision").write_bytes(data)
            else:
                return subprocess.CompletedProcess(args, 65, b"", b"No profiles for app were found")
            app = args[args.index("-derivedDataPath") + 1] / phone.PRODUCT
            self.app(app, data)
            with (app / "HerdrLink").open("wb") as f:
                f.truncate(15_000_001)
        else:
            self.assertEqual(tool, "xcodegen")
        return subprocess.CompletedProcess(args, 0, out, b"")

    def device_result(self, *args, **kwargs):
        if args == ("list", "devices"):
            return {"devices": [row()]}
        action = args[1:3]
        if action == ("info", "lockState"):
            return dict(passcodeRequired=False, unlockedSinceBoot=True)
        if action == ("info", "apps"):
            return {"apps": [dict(name="HerdrLink", bundleIdentifier=phone.BUNDLE, builtByDeveloper=True,
                                  version=phone.VERSION[0], bundleVersion=phone.VERSION[1])]}
        if action == ("info", "processes"):
            return {"runningProcesses": [dict(executable="/mock/HerdrLink.app/HerdrLink")] if self.installs else []}
        if action == ("install", "app"):
            self.installs.append(Path(args[-1]))
        else:
            self.assertEqual(action, ("process", "launch"))
        return {}

    def installed(self, end):
        self.assertEqual(len(self.installs), 1)
        app = self.installs[0]
        self.assertEqual(phone.profile(app / "embedded.mobileprovision", TARGET), end)
        self.assertIn(phone.local(end), self.messages[-1])
        self.assertIn("正在运行", self.messages[-1])
        return app.parent / "installed"

    def test_three_days_renews_unchanged_source_in_both_folders(self):
        self.seed()
        second = self.dirs[1] / self.profile.name
        second.write_bytes(self.profile.read_bytes())
        unrelated = {}
        for i, fields in enumerate([dict(bundle="another"), dict(team="OTHER"), dict(devices=["F" * 24]),
                                    dict(devices=[UDID, "F" * 24]), dict(local=False)]):
            path = self.dirs[i % 2] / f"other-{i}.mobileprovision"
            path.write_bytes(self.data(self.old, **fields))
            unrelated[path] = path.stat()
        link = self.dirs[1] / "link.mobileprovision"
        link.symlink_to(self.profile)
        phone.main(["--install"])
        self.assertEqual(self.builds, [(True, False)])
        self.assertFalse(second.exists())
        saved = list(self.out.rglob(self.profile.name))
        self.assertEqual(len(saved), 2)
        for path in saved:
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            self.assertEqual(path.read_bytes(), self.data(self.old))
        self.assertTrue(link.is_symlink())
        for path, original in unrelated.items():
            self.assertEqual((path.stat().st_ino, path.stat().st_ctime_ns), (original.st_ino, original.st_ctime_ns))
        receipt = self.installed(self.offer)
        self.assertIn("比之前多 4 天", self.messages[-1])
        self.assertIn(self.offer.isoformat(), receipt.read_text())

    def test_six_and_a_half_days_reuses_unchanged_build(self):
        self.old = self.now + timedelta(days=6, hours=12)
        cached = self.seed()
        phone.main(["--install"])
        self.assertEqual(self.builds, [])
        self.assertEqual(self.installs, [cached])
        self.assertTrue(self.profile.exists())
        self.installed(self.old)
        self.assertIn("不变", self.messages[-1])
        phone.main(["--status"])
        self.assertIn("6 天 12 小时", self.messages[-1])
        self.assertIn("无需续签", self.messages[-1])

    def test_one_day_gain_in_legacy_folder_on_changed_source(self):
        self.profile = self.dirs[1] / self.profile.name
        self.old = self.now + timedelta(days=6)
        self.seed(changed=True)
        phone.main(["--install"])
        self.assertEqual(self.builds, [(True, False)])
        self.installed(self.offer)
        self.assertIn("比之前多 1 天", self.messages[-1])

    def test_no_new_profile_restores_before_local_build(self):
        self.seed(changed=True)
        self.offer = None
        phone.main(["--install"])
        self.assertEqual(self.builds, [(True, False), (False, True)])
        self.assertEqual(self.profile.read_bytes(), self.data(self.old))
        self.installed(self.old)
        self.assertIn("签名仍到", self.messages[-1])
        self.assertIn("到期前一天再试", self.messages[-1])

    def test_offline_reuses_verified_build_after_restoring_profile(self):
        cached = self.seed()
        self.error = b"Xcode couldn't communicate with Apple: network is offline"
        phone.main(["--install"])
        self.assertEqual(self.builds, [(True, False)])
        self.assertEqual(self.profile.read_bytes(), self.data(self.old))
        self.assertEqual(self.installs, [cached])
        self.installed(self.old)
        self.assertIn("签名仍到", self.messages[-1])

    def test_equal_expiry_restores_old_profile(self):
        self.seed()
        self.offer = self.old
        phone.main(["--install"])
        self.assertEqual(self.builds, [(True, False)])
        self.assertEqual(self.profile.read_bytes(), self.data(self.old))
        self.installed(self.old)
        self.assertIn("Apple 这次没有给新的", self.messages[-1])

    def test_renewal_refusal_also_compares_with_last_install_of_an_older_signature(self):
        self.seed(changed=True, installed_end=self.old - timedelta(days=2))
        self.offer = self.old
        phone.main(["--install"])
        self.installed(self.old)
        self.assertIn("比之前多 2 天", self.messages[-1])
        self.assertIn("Apple 这次没有给新的", self.messages[-1])

    def test_shorter_profile_never_replaces_longer_cache(self):
        cached = self.seed()
        self.offer = self.old - timedelta(days=1)
        phone.main(["--install"])
        self.assertEqual(self.builds, [(True, False)])
        self.assertEqual(self.profile.read_bytes(), self.data(self.old))
        self.assertEqual(self.installs, [cached])
        self.installed(self.old)
        self.assertEqual(phone.cached(TARGET, phone.source_hash(self.root))[1], self.old)

    def test_compile_failure_restores_without_installing(self):
        self.seed()
        self.error = b"/mock/Example.swift:1:1: error: failed"
        with self.assertRaisesRegex(phone.Failure, "Swift"):
            phone.main(["--install"])
        self.assertEqual(self.builds, [(True, False)])
        self.assertEqual(self.profile.read_bytes(), self.data(self.old))
        self.assertFalse(self.installs)

    def test_failed_signature_check_restores_even_if_security_stops_working(self):
        self.seed()

        def fail(args, **kwargs):
            if self.builds and Path(args[0]).name == "security":
                raise subprocess.TimeoutExpired(args, 30)
            return self.run_tool(args, **kwargs)

        with patch.object(phone.subprocess, "run", fail), self.assertRaises(subprocess.TimeoutExpired):
            phone.main(["--install"])
        self.assertEqual(self.profile.read_bytes(), self.data(self.old))
        self.assertFalse(self.installs)

    def test_generic_never_moves_or_requests_a_profile(self):
        self.seed()
        with patch.object(phone, "device_result", side_effect=AssertionError):
            phone.main(["--generic"])
        self.assertEqual(self.builds, [(False, True)])
        self.assertEqual(self.profile.read_bytes(), self.data(self.old))

    def test_interruption_at_each_move_repaired_before_next_login_or_build(self):
        self.seed()
        second = self.dirs[1] / self.profile.name
        second.write_bytes(self.profile.read_bytes())
        self.offer = None
        for step in range(1, 5):
            with self.subTest(step=step):
                moves = 0
                move = phone.move_profile

                def interrupt(src, dst):
                    nonlocal moves
                    if moves == step:
                        # Also interrupt any finally block, as on abrupt process exit.
                        raise KeyboardInterrupt
                    move(src, dst)
                    moves += 1
                    if moves == step:
                        raise KeyboardInterrupt

                with patch.object(phone, "move_profile", interrupt), self.assertRaises(KeyboardInterrupt):
                    phone.main(["--install"])
                self.assertEqual(moves, step)
                self.assertFalse(self.installs)
                present = [p.exists() for p in (self.profile, second)]
                self.assertEqual(sum(present), abs(2 - step))
                phone.main(["--status"])
                self.assertEqual([p.exists() for p in (self.profile, second)], present)
                with patch.object(phone, "previous_target", side_effect=phone.Failure(phone.LOGIN)), \
                        self.assertRaisesRegex(phone.Failure, "登录"):
                    phone.main(["--generic"])
                for path in (self.profile, second):
                    self.assertEqual(path.read_bytes(), self.data(self.old))

    def test_interrupted_build_restores_profile_without_overwriting_a_new_file(self):
        self.seed()
        tool = self.run_tool
        other = self.data(self.offer, bundle="other")

        def interrupt(args, **kwargs):
            if Path(args[0]).name == "xcodebuild":
                self.assertFalse(self.profile.exists())
                self.profile.write_bytes(other)
                raise KeyboardInterrupt
            return tool(args, **kwargs)

        with patch.object(phone.subprocess, "run", interrupt), self.assertRaises(KeyboardInterrupt):
            phone.main(["--install"])
        self.assertFalse(self.installs)
        self.assertEqual(self.profile.read_bytes(), other)
        self.assertCountEqual([p.read_bytes() for p in self.profile.parent.glob("*.mobileprovision")],
                              [other, self.data(self.old)])

    def test_crash_before_and_after_build_verification_recovered_on_restart(self):
        self.seed()
        move = phone.move_profile
        for step in ("xcodegen", "xcodebuild", "verify", "copy", "archive"):
            with self.subTest(step=step):
                def stop(args, **kwargs):
                    tool = Path(args[0]).name
                    if tool == step or (tool == "codesign" and not self.profile.exists() and
                                        step == ("copy" if args[-1].is_relative_to(self.out) else "verify")):
                        raise KeyboardInterrupt
                    return self.run_tool(args, **kwargs)

                def no_cleanup(src, dst):
                    if src.is_relative_to(self.out):
                        raise KeyboardInterrupt
                    move(src, dst)

                with patch.object(phone.subprocess, "run", stop), patch.object(phone, "move_profile", no_cleanup), \
                        self.assertRaises(KeyboardInterrupt):
                    phone.main(["--install"])
                self.assertFalse(self.profile.exists())
                self.assertFalse(self.installs)
                with patch.object(phone, "previous_target", side_effect=phone.Failure(phone.LOGIN)), \
                        self.assertRaisesRegex(phone.Failure, "登录"):
                    phone.main(["--install"])
                self.assertEqual(self.profile.read_bytes(), self.data(self.old))

    def test_status_uses_last_install_time_even_after_expiry(self):
        older_build = self.seed()
        later = self.out / "02"
        later.mkdir()
        receipt = later / "installed"
        receipt.write_text(json.dumps(dict(version="3.0.0", build="10", expiry=self.offer.isoformat())))
        os.utime(receipt, (1, 1))
        self.now = self.old + timedelta(hours=1)
        phone.main(["--status"])
        self.assertIn(phone.VERSION[0], self.messages[-1])
        self.assertIn("已到期", self.messages[-1])
        self.assertEqual((older_build.parent / "installed").read_text(), "verified\n")

    def test_status_reads_legacy_and_new_receipt_without_device_or_build(self):
        with patch.object(phone, "device_result", side_effect=AssertionError), \
                patch.object(phone, "previous_target", side_effect=AssertionError):
            phone.main(["--status"])
            self.assertFalse(self.out.exists())
            self.seed()
            phone.main(["--status"])
            self.assertIn(phone.local(self.old), self.messages[-1])
            self.assertIn("3 天", self.messages[-1])
            self.assertIn("4 天", self.messages[-1])
            self.assertFalse((self.out / "install.lock").exists())
        phone.main(["--install"])
        self.installed(self.offer)
        with patch.object(phone, "device_result", side_effect=AssertionError), \
                patch.object(phone.subprocess, "run", side_effect=AssertionError), \
                patch.object(phone, "previous_target", side_effect=AssertionError):
            files = {p: p.stat().st_mtime_ns for p in self.out.rglob("*")}
            phone.main(["--status"])
            self.assertIn("{}（构建 {}）".format(*phone.VERSION), self.messages[-1])
            self.assertIn(phone.local(self.offer), self.messages[-1])
            self.assertIn("7 天", self.messages[-1])
            self.assertIn("无需续签", self.messages[-1])
            self.assertEqual(files, {p: p.stat().st_mtime_ns for p in self.out.rglob("*")})
