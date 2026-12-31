"""The build and setup paths in a private checkout. No compiler or account manager."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_mac
import package
from package import APP, HERE, PANEL, ROOT, manifest
from test_install import fake, put


class Setup(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp"))).resolve()
        self.home = self.temp / "home"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_read_only_setup_without_python_and_with_tools(self):
        script = self.temp / "release/check_mac.zsh"
        script.parent.mkdir()
        shutil.copy2(HERE / script.name, script)
        tools = self.temp / "tools"
        env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", SHELL="/bin/zsh", HERDR_TEST_ROOT=str(self.temp))
        put(self.temp / ".herdr-release-test")
        def check():
            before = {p: p.lstat().st_mtime_ns for p in self.temp.rglob("*")}
            result = subprocess.run([script], env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(before, {p: p.lstat().st_mtime_ns for p in self.temp.rglob("*")})
            return result
        empty = check()
        self.assertNotEqual(empty.returncode, 0)
        for phrase in ("brew install python", "brew install herdr", "go1.27.5.darwin-arm64.tar.gz",
                       "Xcode", "xcode-select", "工作区", "Codex", "Claude", "Antigravity"):
            self.assertIn(phrase, empty.stdout)
        put(tools / "bin/herdr", "#!/bin/sh\nexit 99\n", 0o700)
        put(tools / "bin/python3", "#!/bin/sh\necho Python 3.15.0\n", 0o700)
        put(tools / "Xcode/Toolchains/XcodeDefault.xctoolchain/usr/bin/swiftc", "", 0o700)
        put(tools / "Xcode/usr/bin/xcodebuild", "", 0o700)
        put(self.temp / ".toolchain/go/bin/go", "#!/bin/sh\necho go version go1.27.5 darwin/arm64\n", 0o700)
        sock = self.home / ".config/herdr/herdr.sock"
        sock.parent.mkdir(parents=True)
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(sock))
            ready = check()
            self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
            self.assertNotIn("brew install python", ready.stdout)
            env["HERDR_SOCKET_PATH"] = str(sock.parent / "elsewhere.sock")
            self.assertIn("HERDR_SOCKET_PATH", check().stdout)

    def test_menu_launcher_waits_and_status_stdout_is_json(self):
        for name in ("renew-iphone.command", "install-iphone.command"):
            shutil.copy2(HERE / name, self.temp / name)
        put(self.temp / "sign-iphone.py", "import json,sys\nprint(json.dumps(sys.argv[1:]))\n")
        def run(name, *args):
            return subprocess.check_output([self.temp / name, *args], text=True, timeout=5)
        self.assertIn('["--when-near"]', run("renew-iphone.command"))
        self.assertIn('["--when-near", "2"]', run("install-iphone.command", "--when-near", "2"))
        self.assertEqual(json.loads(run("install-iphone.command", "--status", "--json")), ["--status", "--json"])

    def test_signature_menu_gives_two_days_notice(self):
        menu = (ROOT / "mac/phone/swift/main.swift").read_text()
        signature = menu[menu.index("struct PhoneSignature:"):menu.index("final class Controller:")]
        script = self.temp / "main.swift"
        script.write_text("import Foundation\n" + signature + """
let now = Date(timeIntervalSince1970: 0)
for seconds in [172801, 172800, 86401, 86400, 3600, 3599, 0, -1] {
    print(PhoneSignature(expiry: Double(seconds)).reminder(at: now) ?? "-")
}
""")
        result = subprocess.check_output(["/usr/bin/swift", "-module-cache-path", self.temp / "cache", script],
                                         text=True, timeout=60)
        self.assertEqual(result.splitlines(), ["-", "iPhone 签名还剩 1 天", "iPhone 签名还剩 1 天",
                         "iPhone 签名还剩 24 小时", "iPhone 签名还剩 1 小时", "iPhone 签名将在一小时内到期",
                         "iPhone 签名已到期", "iPhone 签名已到期"])

    def build(self, *args, stop=False, quick=True):
        work = self.temp / "build"
        work.mkdir()
        release = self.temp / "release"
        release.mkdir(exist_ok=True)
        if not quick:
            shutil.copytree(HERE / "tests", release / "tests")
        (work / "probe").mkdir()
        self.ran = []
        def build_tool(*call, **kwargs):
            self.ran.append(call)
            if stop:
                raise KeyboardInterrupt()
            if str(call[-1]).endswith("build-helper.zsh"):
                helper = Path(call[-1]).parent / "build/AccountBridge"
                put(helper, "synthetic helper", 0o700)
            if str(call[-1]).endswith("panel/build.zsh"):
                put(Path(call[-1]).parent / "build" / PANEL / "file")
        with patch.multiple(build_mac, HERE=release, scratch=lambda **kw: work, run=build_tool,
                            signer=lambda: "-", validate=lambda out: None), \
                patch.object(build_mac.subprocess, "run"), patch("package.scratch", lambda: work / "probe"), \
                patch.object(sys, "argv", ["build", *(["--quick"] if quick else []), *args]), patch.dict(os.environ):
            build_mac.build()
        return next((release / "out").glob("*/desk"))

    def test_full_build_runs_the_isolated_server_suite(self):
        self.build(quick=False)
        test = self.temp / "build/mac/phone/swift/test_server.py"
        self.assertIn((build_mac.PYTHON, "-I", "-B", test), self.ran)

    def test_build_splits_install_without_losing_release_tests(self):
        from test_install import Install
        self.build(quick=False)
        tests = self.temp / "release/tests"
        script = tests / "test_install.py"
        groups = [cmd[4:] for cmd in self.ran if cmd[:4] == (build_mac.PYTHON, "-I", "-B", script)]
        self.assertGreater(len(groups), 1)
        self.assertCountEqual([name for group in groups for name in group],
                              ["Install." + name for name in unittest.TestLoader().getTestCaseNames(Install)])
        self.assertCountEqual([cmd[-1] for cmd in self.ran if tests in cmd and "-p" in cmd],
                              [f.name for f in tests.glob("test*.py") if f != script])

    def test_mac_and_phone_build_from_one_version(self):
        from test_iphone import phone
        folder = self.build().parent
        build = json.loads((folder / "ready.json").read_text())["build"]
        contents = folder / APP / "Contents"
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        self.assertEqual(build, json.loads((contents / "Resources/build.json").read_text()))
        self.assertEqual((build["version"], str(build["number"])), phone.VERSION)
        self.assertEqual((info["CFBundleShortVersionString"], info["CFBundleVersion"]), phone.VERSION)
        self.assertFalse(build["tested"])
        self.assertRegex(build["source"], "^[0-9a-f]{12}$")

    def test_snapshot_distinguishes_source_changes_and_quick_builds(self):
        for name in ("mac", "assets", "release"):
            put(self.temp / name / "input", name)
        put(self.temp / "ios/project.yml", '    MARKETING_VERSION: "4.1.0"\n    CURRENT_PROJECT_VERSION: "23"\n')
        before = package.build_stamp(self.temp, tested=True)
        self.assertEqual((before["version"], before["number"], before["tested"]), ("4.1.0", 23, True))
        self.assertEqual(package.build_stamp(self.temp, tested=False), dict(before, tested=False))
        put(self.temp / "mac/input", "changed")
        self.assertNotEqual(package.build_stamp(self.temp, tested=True)["source"], before["source"])

    def test_mac_stamp_required_and_checked_before_install(self):
        with fake() as f:
            resource = f.out / APP / "Contents/Resources/build.json"
            receipt = f.out / "ready.json"
            stamp = dict(version="3.6.0", number=21, source="0123456789ab", tested=True)
            for change in (None, dict(number=20), dict(source="short"), dict(tested="yes"), dict(version="4.0.0")):
                with self.subTest(change=change):
                    if change is None:
                        resource.unlink(missing_ok=True)
                    else:
                        put(resource, json.dumps(dict(stamp, **change)))
                    put(receipt, json.dumps(manifest(f.out)))
                    self.assertNotEqual(f.run("--check").returncode, 0)
                    self.assertNotEqual(f.run("--apply").returncode, 0)
                    self.assertEqual(f.tree(), f.before)
            put(resource, json.dumps(stamp))
            put(receipt, json.dumps(dict(manifest(f.out), build=dict(stamp, source="abcdef123456"))))
            self.assertNotEqual(f.run("--apply").returncode, 0)
            self.assertFalse(f.events)

    def test_build_connected_then_pause_only_this_mac(self):
        with fake() as update, fake() as other:
            for f in (update, other):
                put(f.net / "status.json", json.dumps(dict(json.loads((f.top / "2.3").read_text()), attached=True)))
            before, second = update.tree(), other.tree()
            with patch.dict(os.environ, HOME=str(update.home)):
                self.build()
            self.assertEqual(update.tree(), before)
            attached = update.run("--apply")
            self.assertNotEqual(attached.returncode, 0)
            self.assertIn("暂停接入", attached.stderr)
            # The menu's pause affects only this Mac. The installer must not reactivate it.
            access = update.net / "access.json"
            put(access, json.dumps(dict(json.loads(access.read_text()), enabled=False)))
            for path in (update.net / "status.json", update.top / "3.0"):
                put(path, json.dumps(dict(json.loads(path.read_text()), enabled=False, webReady=False, attached=False)))
            applied = update.run("--apply")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertFalse(json.loads(access.read_text())["enabled"])
            self.assertIn("继续接入", applied.stdout)
            self.assertEqual(other.tree(), second)
            self.assertFalse(other.events)

    def test_build_supplies_helper_to_fresh_and_upgraded_home(self):
        desk = self.build()
        for fresh in (True, False):
            with self.subTest(fresh=fresh), fake(fresh=fresh) as f:
                for name in ("AccountBridge", "LICENSE-SwitcherCore.txt"):
                    shutil.copy2(desk / name, f.out / "desk" / name)
                put(f.out / "ready.json", json.dumps(manifest(f.out)))
                install = f.run("--apply")
                self.assertEqual(install.returncode, 0, install.stderr)
                helper = f.root / "desk/AccountBridge"
                if fresh:
                    self.assertEqual(helper.read_text(), "synthetic helper")
                    self.assertTrue(os.access(helper, os.X_OK))
                    self.assertEqual((helper.parent / "LICENSE-SwitcherCore.txt").read_bytes(),
                                     (ROOT / "mac/desktop/switcher/src/LICENSE").read_bytes())
                else:
                    self.assertEqual(helper.read_text(), "preserve AccountBridge")
                self.assertEqual(f.run("--rollback", f.backup()).returncode, 0)
                self.assertEqual(helper.exists(), not fresh)

    def test_incomplete_account_helper_rejected_before_install(self):
        with fake(fresh=True) as f:
            helper = f.out / "desk/AccountBridge"
            for broken in (helper, f.out / "desk/LICENSE-SwitcherCore.txt"):
                saved = f.top / broken.name
                broken.rename(saved)
                put(f.out / "ready.json", json.dumps(manifest(f.out)))
                for flag in ("--check", "--apply"):
                    with self.subTest(broken=broken.name, flag=flag):
                        self.assertIn("账号切换", f.run(flag).stderr)
                saved.rename(broken)
            put(f.out / "ready.json", json.dumps(manifest(f.out)))
            helper.chmod(0o600)
            self.assertIn("账号切换", f.run("--apply").stderr)
            self.assertFalse((f.root / "desk").exists())

    def test_mac_scratch_cleanup_and_interruption(self):
        work = self.temp / "build"
        saved = self.temp / "backups/earlier"
        put(saved, "keep")
        built = self.build("--keep-failed")
        self.assertFalse(work.exists())
        for flags in ([], ["--keep-failed"]):
            with self.assertRaises(KeyboardInterrupt):
                self.build(*flags, stop=True)
            self.assertEqual(work.exists(), bool(flags))
            self.assertTrue(built.is_dir())
            self.assertEqual(saved.read_text(), "keep")

    def test_new_mac_update_has_reminder_for_the_previous_receipt(self):
        with fake() as f:
            end = "2030-01-01T00:00:00+00:00"
            put(f.out.parent / "iphone/01/installed", json.dumps(dict(version="3.5.0", build="20", expiry=end)))
            path = f.root / "desk-state/iphone-signature.json"
            self.assertEqual(f.run("--check").returncode, 0)
            self.assertFalse(path.exists())
            self.assertEqual(f.run("--apply").returncode, 0)
            self.assertEqual(json.loads(path.read_text()), {"expiry": 1893456000})
