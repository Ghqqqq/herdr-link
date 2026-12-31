"""The real client with disposable homes and sockets. Never start an application."""
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "desk")]
from fake_phone_link import FakeLink
from phone_link import PhoneLink, _snapshot
from phone_page import PhonePage
from qr import qr


def line(state):
    return json.dumps(state, ensure_ascii=False).encode() + b"\n"


def wait(link, condition, limit=3):
    deadline = time.monotonic() + limit
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError("phone client timed out")
        select.select([link], [], [], .02)
        link.pump()


class Client(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.net = self.home / ".config/herdr/iphone-net"
        self.net.mkdir(mode=0o700, parents=True)
        self.app = self.home / "Applications/Herdr Link.app"
        self.app.mkdir(parents=True)
        self.marker = self.net / "closed"
        self.enterContext(patch.dict(os.environ, dict(HOME=str(self.home)), clear=True))
        self.launch = self.enterContext(patch("phone_link.subprocess.run"))
        self.listener = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        self.listener.settimeout(3)

    def listen(self):
        self.listener.bind(str(self.net / "control.sock"))
        self.listener.listen()

    def connect(self):
        conn, _ = self.listener.accept()
        conn.settimeout(2)
        return self.enterContext(conn)

    def client(self):
        link = PhoneLink()
        self.addCleanup(self.stop, link)
        return link

    def stop(self, link):
        link.close()
        link.close()
        if link._thread:
            link._thread.join(2)
            self.assertFalse(link._thread.is_alive())
        self.assertEqual(link.fileno(), -1)
        self.assertFalse(link.online)

    def test_whole_snapshots_multiple_clients_and_reconnect(self):
        self.listen()
        first = self.client()
        one = self.connect()
        second = self.client()
        two = self.connect()
        state = FakeLink("direct").state
        raw = line(state)
        one.sendall(b"not-json\n" + raw[:18])
        two.sendall(raw)
        wait(second, lambda: second.online)
        first.pump()
        self.assertFalse(first.online)
        one.sendall(raw[18:])
        wait(first, lambda: first.online)
        old = first.state
        self.assertEqual(first.state, second.state)
        one.sendall(line(dict(type="state", state="NeedsLogin")))
        wait(first, lambda: first.state.get("state") == "NeedsLogin")
        self.assertEqual(first.state["phones"], [])
        self.assertEqual(first.state["address"], "")
        self.assertIsNot(first.state, old)
        self.assertEqual(old, state)
        self.marker.touch()
        one.close()
        wait(first, lambda: first.closed and not first.online)
        self.assertFalse(first.state)
        first.revoke()  # cannot spill onto the next connection
        self.marker.unlink()
        back = self.connect()
        back.sendall(raw)
        wait(first, lambda: first.online and not first.closed)
        self.assertFalse(select.select([back], [], [], .05)[0])
        self.assertTrue(second.online)
        self.launch.assert_not_called()

    def test_commands(self):
        self.listen()
        link = self.client()
        conn = self.connect()
        stream = self.enterContext(conn.makefile("rb"))
        conn.sendall(line(FakeLink("paused").state))
        wait(link, lambda: link.online)
        link.login()
        link.allow("missing")
        link.allow("two")
        link.pause()
        link.go_on()
        link.revoke()
        link.drop_second("app")
        link.check()
        link.logout()
        link.close_service()
        link.start_app()
        for action, id in [("login", ""), ("allow", "two"), ("pause", ""), ("allow", "one"),
                           ("revoke", ""), ("second.remove", "app"), ("check", ""), ("logout", ""), ("close", "")]:
            command = dict(action=action, id=id)
            if action in ("pause", "revoke") or (action, id) == ("allow", "one"):
                command["expected"] = "one"
            self.assertEqual(json.loads(stream.readline()), command)
        link.close()
        self.assertEqual(stream.readline(), b"")
        self.launch.assert_not_called()
        self.assertEqual(self.marker.read_bytes(), b"")
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)

    def test_cannot_save_close(self):
        with patch.dict(os.environ, HERDR_DESK_STATE=str(self.home)):
            link = self.client()
        link.online = True
        link._conn = 1
        self.marker.mkdir()
        for case in ("away", "direct"):
            with self.subTest(case=case):
                link.state = FakeLink(case).state
                notices = []
                desk = SimpleNamespace(link=link, connection={}, decide=lambda: True,
                                       notify=lambda text, seconds: notices.append(text))
                page = PhonePage(desk)
                page.handle("x")
                if case == "direct":
                    self.assertEqual(notices, [])
                    page.handle("y")
                self.assertIn("未能保存关闭状态", notices[-1])
                self.assertTrue(link._commands.empty())

    def test_queued_grant_actions_keep_the_original_selection(self):
        with patch.dict(os.environ, HERDR_DESK_STATE=str(self.home)):
            link = self.client()
        link.online = True
        link._conn = 1
        client, host = socket.socketpair()
        self.enterContext(client)
        self.enterContext(host)
        host.settimeout(1)
        stream = self.enterContext(host.makefile("rb"))
        for changed in ("", "two"):
            link.state = FakeLink("paused").state
            link.go_on()
            link.pause()
            link.revoke()
            link.state = dict(link.state, chosen=changed)
            link.allow("two")
            link._drain(1, client)
            self.assertEqual(json.loads(stream.readline()), dict(action="allow", id="one", expected="one"))
            self.assertEqual(json.loads(stream.readline()), dict(action="pause", id="", expected="one"))
            self.assertEqual(json.loads(stream.readline()), dict(action="revoke", id="", expected="one"))
            self.assertEqual(json.loads(stream.readline()), dict(action="allow", id="two"))
        link.state = {}
        link.go_on()
        link.pause()
        link.revoke()
        self.assertTrue(link._commands.empty())

    def test_the_identity_of_the_app_is_no_other_phone(self):
        state = FakeLink("direct").state
        state["phones"] = state["phones"]+[dict(id="app", name="herdr-link", ip="100.64.1.22", online=True)]
        state["second"] = dict(id="app", name="herdr-link", online=True, more="ignored")
        seen = _snapshot(line(state))
        self.assertEqual([p["id"] for p in seen["phones"]], ["one", "two"])
        self.assertEqual(seen["second"], dict(id="app", name="herdr-link", online=True))
        del state["second"]
        self.assertIsNone(_snapshot(line(state))["second"], "an older host does not know it")

    def test_input_validation_and_fixtures(self):
        for case in FakeLink.cases:
            link = FakeLink(case)
            if link.online:
                self.assertEqual(_snapshot(line(link.state)), link.state)
        data = FakeLink("login_url").state
        for url in ("https://login.tailscale.com.evil.example/", "https://name@login.tailscale.com/path",
                    "https://login.tailscale.com@evil.example/", "http://login.tailscale.com/a",
                    "https://login.tailscale.com:443/a", "https://login.tailscale.com/\n", "file:///tmp/a",
                    "https://login.tailscale.com", "https://login.tailscale.com/\\host", 1, None):
            self.assertEqual(_snapshot(line(dict(data, url=url)))["url"], "")
        for extra in (dict(type="inbox"), dict(enabled=1), dict(address="not-an-address"), dict(state=[]),
                      dict(second={}), dict(second="app"), dict(second=dict(id="app", name="a", online=1)), dict(second=dict(id="app", name="a\x1bb", online=True)),
                      dict(phones=[{}]), dict(phones=[dict(id="1", name="a\x1bb", online=True, ip="")]),
                      dict(network=dict(minMs="1")), dict(network=[]), dict(rtt=-1), dict(cols=True),
                      dict(keys=[True]), dict(check="\x1b]52;"), dict(chosen="\r")):
            self.assertIsNone(_snapshot(line(data | extra)))
        for raw in (b"null", b"[]", b"not JSON", b"\xff", b"[" * 2000):
            self.assertIsNone(_snapshot(raw))
        full = FakeLink("direct").state
        extra = dict(full, future=2, network=dict(unknown=0, udp="ok", minMs=2),
                     phones=[dict(p, unknown=True) for p in full["phones"]])
        self.assertEqual(_snapshot(line(extra)), dict(full, network=dict(udp="ok", minMs=2)))

    def test_launch_once_across_homes_and_when_requested(self):
        # Simulate Launch Services being blocked while the UI remains usable.
        release = threading.Event()
        self.launch.side_effect = lambda *args, **kwargs: release.wait(3)
        link = self.client()
        self.addCleanup(release.set)
        wait(link, lambda: self.launch.called and link.installed)
        self.assertEqual(self.launch.call_args.args[0], ["/usr/bin/open", "-g", "-j", str(self.app), "--args", "--automatic"])
        self.assertTrue(link.installed)
        start = time.monotonic()
        link.start_app()
        link.pump()
        self.assertLess(time.monotonic() - start, .1)
        release.set()
        other = self.client()
        wait(other, lambda: other.installed)
        other.start_app()
        time.sleep(.25)
        self.assertEqual(self.launch.call_count, 1)
        stamp = self.home / ".config/herdr/desk-state/phone-start"
        os.utime(stamp, (time.time()-61, time.time()-61))
        time.sleep(.25)
        self.assertEqual(self.launch.call_count, 1)
        other.start_app()
        wait(other, lambda: self.launch.call_count == 2)

    def test_marker_suppresses_automatic_launch(self):
        self.marker.touch()
        link = self.client()
        wait(link, lambda: link.closed)
        self.launch.assert_not_called()
        link.start_app()
        wait(link, lambda: self.launch.called)
        self.assertTrue(self.marker.exists())

    def test_open_identifies_the_close_seen_before_the_clock_went_back(self):
        self.marker.touch()
        stamp = self.home / ".config/herdr/desk-state/phone-start"
        stamp.parent.mkdir()
        stamp.write_bytes(b"1")  # The automatic start was less than a minute ago.
        future = time.time() + 3600
        os.utime(self.marker, (future, future))
        link = self.client()
        wait(link, lambda: link.closed)
        old = self.marker.stat()
        self.marker.rename(self.net / "earlier")
        self.marker.touch()
        link.start_app()
        wait(link, lambda: self.launch.called)
        self.assertEqual(self.launch.call_args.args[0][-2:],
                         ["--requested", f"{old.st_dev}:{old.st_ino}:{old.st_ctime_ns},-"])
        self.assertTrue(self.marker.exists())

    def test_missing_and_test_environment(self):
        self.app.rmdir()
        link = self.client()
        link.start_app()
        time.sleep(.1)
        self.stop(link)
        self.app.mkdir()
        self.listen()
        for key in ("HERDR_DESK_STATE", "HERDR_DESK_BRIDGE"):
            with patch.dict(os.environ, {key: str(self.home / "test")}):
                link = self.client()
                link.start_app()
                self.assertFalse(select.select([self.listener], [], [], .1)[0])
                self.assertFalse(link.online)
                self.stop(link)
        self.launch.assert_not_called()

    def test_backoff_and_close_during_backoff(self):
        self.marker.touch()
        actual = select.select
        delays = []
        enough = threading.Event()

        def shorten(readers, writers, errors, timeout):
            delays.append(timeout)
            if len(delays) < 7:
                return [], [], []
            enough.set()
            return actual(readers, writers, errors, timeout)

        with patch("phone_link.select.select", shorten):
            link = self.client()
            self.assertTrue(enough.wait(2))
            self.stop(link)
        self.assertEqual(delays, [.2, .4, .8, 1.6, 3.2, 5, 5])
        self.launch.assert_not_called()


# SHA-256 over row-major bytes (0, 1), one maximum-length symbol per version.
VECTORS = (
    (14, "3bb172db737742c6cd3748d4b78422d59bde47fbbbb20ece9b2f6a586899f571"),
    (26, "c9e0864e785e869f95c0a17f4376a1920ec2b7a094ac7cdd5ddc93c362695527"),
    (42, "c5f2d36ad085d667ba1e0522b9c9e160e9dfb370c460baed7964decf2f5d7c4b"),
    (62, "ed6d05d860a31404cb9a789f4f2683965c451c251a1d3f1caf92e168095592d8"),
    (84, "db242d2a3d4ea9cd3abb9dbe602c8b01093a340b747312fa28e4c86cb9e199ce"),
    (106, "4e3fddb2f14f80348555c29dc85ac5f99269728702b0d2aad2e3f872f2d9a116"),
)


def payload(length):
    return "herdr-phone-qr-"[:length].ljust(length, "q")


class Encoder(unittest.TestCase):
    def test_vectors(self):
        for version, (length, digest) in enumerate(VECTORS, 1):
            rows = qr(payload(length))
            self.assertEqual(len(rows), version * 4 + 17)
            self.assertTrue(all(len(row) == len(rows) and all(type(cell) is bool for cell in row) for row in rows))
            self.assertEqual(hashlib.sha256(bytes(cell for row in rows for cell in row)).hexdigest(), digest)
            if version < 6:
                self.assertEqual(len(qr(payload(length + 1))), len(rows) + 4)
        self.assertEqual(len(qr("手机连接")), 21)
        self.assertEqual(len(qr("手机连接中")), 25)
        self.assertEqual(len(qr("")), 21)
        with self.assertRaises(ValueError):
            qr("x" * 107)

    @unittest.skipUnless(sys.platform == "darwin", "requires Apple Vision")
    def test_vision(self):
        texts = [payload(length) for length, _ in VECTORS] + ["http://100.64.1.18/"]
        samples = [dict(text=text, rows=qr(text)) for text in texts]
        with tempfile.TemporaryDirectory(dir="/tmp") as cache:
            result = subprocess.run(["/usr/bin/swift", "-module-cache-path", cache, HERE / "read_phone_qr.swift"],
                                    input=json.dumps(samples), capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, "Apple Vision could not decode the test symbols")


if __name__ == "__main__":
    unittest.main()
