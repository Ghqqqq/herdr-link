"""Use disposable app bundles and a local codesign double."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stage_ota as ota


class StageOTA(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "private/install"
        self.out = self.root / "out"
        self.enterContext(patch.object(ota, "OUT", self.out))
        self.sign = self.enterContext(patch.object(ota.subprocess, "run"))

    def app(self, stamp, bundle="local.herdr.handheld", signed=True):
        app = self.out / stamp / ota.APP
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(plistlib.dumps(dict(
            CFBundleIdentifier=bundle, DTPlatformName="iphoneos",
            CFBundleShortVersionString="3.0.0", CFBundleVersion=stamp)))
        (app / "HerdrLink").write_bytes(b"binary")
        (app / "HerdrLink").chmod(0o755)
        if signed:
            (app.parent / "signed.json").write_text("{}")
        return app

    def run_cli(self, *args, fail=False):
        capture = io.StringIO()
        with redirect_stdout(capture), redirect_stderr(capture):
            try:
                ota.main(["--dir", str(self.folder), *map(str, args)])
            except SystemExit as exc:
                self.assertTrue(fail)
                capture.write(str(exc))
            else:
                self.assertFalse(fail)
        self.assertNotIn(str(self.root), capture.getvalue())
        self.assertNotIn("sensitive", capture.getvalue())

    def test_newest_and_explicit_build(self):
        first = self.app("1")
        self.app("2")
        self.app("3", signed=False)
        for args, build in [((), "2"), (("--app", first), "1")]:
            self.run_cli(*args)
            cmd = self.sign.call_args
            self.assertEqual(cmd.args[0][:-1], ["/usr/bin/codesign", "--verify", "--strict", "--deep"])
            self.assertTrue(cmd.kwargs["capture_output"] and cmd.kwargs["check"])
            ipa, record = self.folder / ota.IPA, self.folder / ota.META
            for path, mode in [(self.folder, 0o700), (ipa, 0o600), (record, 0o600)]:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
            data = json.loads(record.read_bytes())
            self.assertIsNotNone(datetime.fromisoformat(data.pop("stagedAt")).tzinfo)
            self.assertEqual(data, dict(version="3.0.0", build=build, bundleId="local.herdr.handheld",
                                        size=ipa.stat().st_size, sha256=hashlib.sha256(ipa.read_bytes()).hexdigest()))
            with zipfile.ZipFile(ipa) as archive:
                prefix = "Payload/HerdrLink.app/"
                self.assertEqual(set(archive.namelist()), {prefix + "HerdrLink", prefix + "Info.plist"})
                self.assertTrue(archive.getinfo(prefix + "HerdrLink").external_attr >> 16 & 0o111)
                self.assertEqual(plistlib.loads(archive.read(prefix + "Info.plist"))["CFBundleVersion"], build)

    def test_failed_verify_preserves_build(self):
        self.app("1")
        self.run_cli()
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        self.app("2")
        self.sign.side_effect = subprocess.CalledProcessError(1, "sensitive", stderr=b"sensitive")
        self.run_cli(fail=True)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.folder.iterdir()})

    def test_missing_wrong_bundle_and_symlink(self):
        self.run_cli(fail=True)
        self.app("1", bundle="invalid")
        self.run_cli(fail=True)
        app = self.app("2")
        (app / "escape").symlink_to(app.parent / "signed.json")
        self.run_cli(fail=True)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_clear_moves_only_the_pair(self):
        self.run_cli("--clear")
        self.app("1")
        self.run_cli()
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        keep = self.folder / "keep"
        keep.write_text("keep")
        self.run_cli("--clear")
        self.run_cli("--clear")
        self.assertEqual(list(self.folder.iterdir()), [keep])
        self.assertEqual(keep.read_text(), "keep")
        saved, = self.folder.parent.glob(".install-saved-*")
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o700)
        self.assertEqual(before, {p.name: p.read_bytes() for p in saved.iterdir()})

    def test_refuses_directory_symlink(self):
        self.app("1")
        self.folder.parent.mkdir()
        self.folder.symlink_to(self.out)
        self.run_cli(fail=True)
        self.assertFalse((self.out / ota.IPA).exists())

    def test_invalid_cli_does_not_echo_paths(self):
        self.run_cli(self.root / "sensitive", fail=True)
