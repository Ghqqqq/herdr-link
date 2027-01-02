"""Which certificate signs the Mac app, and making one. The keychain is a file of the test's own."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_mac
from probe import Failure

A, B, C = "A" * 40, "B" * 40, "C" * 40


class Choice(unittest.TestCase):
    def choose(self, apple=(), local=()):
        def listed(args, **_):
            rows = [(name, "Apple Development: somebody (TEAM)") for name in apple]
            # A certificate nobody vouches for is not among the valid ones.
            if "-v" not in args:
                rows += [(name, build_mac.LOCAL) for name in local]
            text = "".join(f'  {n}) {name} "{label}"\n' for n, (name, label) in enumerate(rows, 1))
            # Without -v the valid ones are printed a second time.
            return subprocess.CompletedProcess(args, 0, text + ("" if "-v" in args else text))

        with patch.object(build_mac.subprocess, "run", listed):
            return build_mac.signer()

    def test_one_certificate_signs_and_none_or_several_do_not(self):
        self.assertEqual(self.choose(), "-")
        self.assertEqual(self.choose(apple=[A]), A)
        self.assertEqual(self.choose(apple=[A, B]), "-")
        self.assertEqual(self.choose(local=[C]), C)

    def test_the_certificate_made_here_stays_when_an_apple_one_arrives(self):
        self.assertEqual(self.choose(apple=[A], local=[C]), C)
        self.assertEqual(self.choose(apple=[A, B], local=[C]), C)

    def test_a_mac_with_a_certificate_gets_no_second_one(self):
        with patch.multiple(build_mac, signer=lambda: A, make_certificate=self.fail, try_certificate=lambda name: None), \
                patch.object(sys, "argv", ["build", "--certificate"]), patch("builtins.print"):
            build_mac.build()

    def test_a_refusal_of_the_keychain_says_what_to_do(self):
        for answer in ([subprocess.CompletedProcess([], 1)], subprocess.TimeoutExpired([], 300)):
            with self.subTest(answer=answer), patch.object(build_mac.subprocess, "run", side_effect=answer), \
                    self.assertRaisesRegex(Failure, "始终允许"):
                build_mac.try_certificate(A)


class Real(unittest.TestCase):
    """The tools of macOS with a home and a keychain that only this test has."""

    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp"))).resolve()
        (self.temp / "Library/Preferences").mkdir(parents=True)
        (self.temp / "Library/Keychains").mkdir()
        self.env = dict(os.environ, HOME=str(self.temp))
        self.enterContext(patch.object(build_mac, "own_home", lambda: dict(self.env)))
        self.enterContext(patch("builtins.print"))
        self.keychain = self.temp / "test.keychain-db"
        self.security("create-keychain", "-p", "test", self.keychain)
        self.security("unlock-keychain", "-p", "test", self.keychain)
        self.security("list-keychains", "-d", "user", "-s", self.keychain)
        self.security("default-keychain", "-d", "user", "-s", self.keychain)
        # Never the keychain of the person who runs the tests.
        self.assertEqual(self.security("default-keychain").strip().strip('"'), str(self.keychain))
        self.assertNotIn("login.keychain", self.security("list-keychains"))

    def security(self, *args):
        return subprocess.run(["/usr/bin/security", *args], env=self.env, check=True, capture_output=True,
                              text=True, timeout=30).stdout

    def app(self, name, text):
        folder = self.temp / name / "Test.app/Contents"
        (folder / "MacOS").mkdir(parents=True)
        (folder / "MacOS/test").write_text("#!/bin/sh\n# " + text + "\n")
        (folder / "MacOS/test").chmod(0o700)
        (folder / "Info.plist").write_text('<plist version="1.0"><dict><key>CFBundleIdentifier</key><string>test.signing'
                                           '</string><key>CFBundleExecutable</key><string>test</string></dict></plist>')
        return folder.parent

    def codesign(self, *args):
        done = subprocess.run(["/usr/bin/codesign", *args], env=self.env, capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout + done.stderr

    def test_the_next_build_is_the_same_app_to_macos(self):
        self.assertEqual(build_mac.signer(), "-")
        make = build_mac.make_certificate

        def made():
            make()
            # What 始终允许 does in the window that a person sees.
            self.security("set-key-partition-list", "-S", "apple-tool:,apple:", "-s", "-k", "test", self.keychain)

        with patch.object(build_mac, "make_certificate", made):
            build_mac.certificate()
        name = build_mac.signer()
        self.assertRegex(name, "^[0-9A-F]{40}$")
        old, new = self.app("old", "one"), self.app("new", "two")
        for app in (old, new):
            self.assertEqual(self.codesign("-s", name, "--timestamp=none", app)[0], 0)
            self.assertEqual(self.codesign("--verify", "--strict", "--deep", app)[0], 0)
        rule = self.temp / "rule"
        rule.write_text(self.codesign("-d", "-r-", old)[1].split("designated => ")[1].splitlines()[0])
        self.assertIn("certificate leaf", rule.read_text())
        self.assertEqual(self.codesign("--verify", "-R", rule, new), (0, ""))
        # A temporary signature is another app.
        self.assertEqual(self.codesign("-s", "-", "--force", new)[0], 0)
        self.assertNotEqual(self.codesign("--verify", "-R", rule, new)[0], 0)
        # The key stays where it is.
        out = self.temp / "out"
        done = subprocess.run(["/usr/bin/security", "export", "-k", self.keychain, "-t", "identities", "-f", "pkcs12",
                               "-P", "test", "-o", out], env=self.env, capture_output=True, timeout=30)
        self.assertNotEqual(done.returncode, 0)


if __name__ == "__main__":
    unittest.main()
