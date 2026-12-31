"""Exercise the menu app's launcher with an isolated home and a stand-in Herdr."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest


STUB = r'''#!/opt/homebrew/bin/python3 -I
import os, socket, sys, time
from pathlib import Path

home = Path(os.environ["HOME"])
sock = home/".config/herdr/herdr.sock"
(home/"exec").touch()
assert sys.argv[1:] == ["server"]
assert os.getsid(0) == os.getpid() and Path.cwd() == home
assert all(os.path.samestat(os.fstat(i), os.stat("/dev/null")) for i in range(3))
assert os.environ["PROFILE"] == os.environ["INTERACTIVE"] == "yes"
assert os.environ["SSH_AUTH_SOCK"] == "agent"
assert os.environ["HERDR_STARTUP_CWD"] == str(home)
assert os.environ["HERDR_MACOS_SERVER_CONTEXT"] == "user"
assert os.environ["LANG"] and os.environ["TERM"] and os.environ["COLORTERM"]
assert not {"HERDR_HANDHELD", "HERDR_SOCKET_PATH", "TS_AUTHKEY", "PORT", "TOKEN"} & os.environ.keys()
with socket.socket(socket.AF_UNIX) as server:
    if (home/"stale").exists():
        sock.rename(home/"found-stale")
    try:
        server.bind(str(sock))
    except OSError:
        sys.exit(1)
    server.listen()
    with (home/"starts").open("a") as f:
        print("server", file=f)
    server.settimeout(5)
    conn, _ = server.accept()
    conn.close()
    for _ in range(500):
        if (home/"done").exists() or not home.exists():
            break
        time.sleep(.01)
'''


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="", dir="/private/tmp")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.launcher = cls.root/"start"
        source = Path(__file__).with_name("main.swift").read_text().split("let app = NSApplication.shared")[0]
        binary = 'static let program = "/opt/homebrew/bin/herdr"'
        if source.count(binary) != 1:
            raise AssertionError("cannot substitute the stand-in server")
        source = source.replace(binary, "static let program = CommandLine.arguments[2]")
        main = cls.root/"main.swift"
        main.write_text(source + """
signal(SIGPIPE, SIG_IGN)
let args = CommandLine.arguments
if args.count == 3 {
    print(HerdrServer(home: args[1]).start())
} else if args[3] == "phone" {
    let phone = try JSONDecoder().decode(PeerStatus.self, from: Data(args[4].utf8))
    print(phone.title, phone.canResume)
} else if args[3] == "title" {
    print(HerdrServer.title(args[4]))
} else {
    let event = NSAppleEventDescriptor(eventClass: AEEventClass(kCoreEventClass),
        eventID: AEEventID(kAEOpenApplication), targetDescriptor: nil,
        returnID: AEReturnID(kAutoGenerateReturnID), transactionID: AETransactionID(kAnyTransactionID))
    if args[3] == "login" || args[3] == "service" {
        let code = args[3] == "login" ? keyAELaunchedAsLogInItem : keyAELaunchedAsServiceItem
        event.setParam(NSAppleEventDescriptor(enumCode: OSType(code)), forKeyword: AEKeyword(keyAEPropData))
    } else if args[3] == "login-key" {
        event.setParam(NSAppleEventDescriptor(boolean: true), forKeyword: AEKeyword(keyAELaunchedAsLogInItem))
    }
    try prepareLaunch(Array(args.dropFirst(4)), event: args[3] == "unknown" ? nil : event,
                      closed: args[1] + "/closed", quit: args[1] + "/quit")
}
""")
        subprocess.run(["swiftc", "-module-cache-path", cls.root/"cache", main, "-o", cls.launcher],
                       check=True, timeout=60)

    def setUp(self):
        self.home = self.root/str(len(list(self.root.iterdir())))
        self.sock = self.home/".config/herdr/herdr.sock"
        self.sock.parent.mkdir(parents=True)
        self.program = self.home/"herdr"
        self.program.write_text(STUB)
        self.program.chmod(0o700)
        (self.home/".zprofile").write_text('export PROFILE=yes\n: > "$HOME/login"\n')
        (self.home/".zshrc").write_text("export INTERACTIVE=yes\n")

    def tearDown(self):
        (self.home/"done").touch()

    def launch(self, *args):
        env = dict(HOME=str(self.home), SHELL="/bin/zsh", PATH="/bin:/usr/bin", SSH_AUTH_SOCK="agent",
                   HERDR_HANDHELD="1", HERDR_SOCKET_PATH="other", TS_AUTHKEY="test", TOKEN="test", PORT="1")
        return subprocess.Popen([self.launcher, self.home, self.program, *args], env=env, start_new_session=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def result(self, process):
        output, errors = process.communicate(timeout=18)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(errors, "")
        return output.strip()

    def test_login_and_automatic_launch_respect_both_markers(self):
        closed, quit = self.home/"closed", self.home/"quit"
        closed.touch()
        quit.touch()
        for args in [("login",), ("login-key",), ("service",), ("unknown",), ("normal", "--automatic")]:
            self.result(self.launch(*args))
            self.assertTrue(closed.exists() and quit.exists(), args)
        for args in [("normal", "--after-install"), ("unknown", "--after-install")]:
            quit.touch()
            self.result(self.launch(*args))
            self.assertTrue(closed.exists(), args)
            self.assertFalse(quit.exists(), args)

    def test_a_click_on_the_icon_opens_the_access_again(self):
        closed, quit = self.home/"closed", self.home/"quit"
        closed.touch()
        quit.touch()
        self.result(self.launch("normal"))
        self.assertFalse(closed.exists() or quit.exists())

    def test_requested_open_after_clock_change_and_newer_close(self):
        def token(path):
            saved = path.stat()
            return f"{saved.st_dev}:{saved.st_ino}:{saved.st_ctime_ns}"
        closed, quit = self.home/"closed", self.home/"quit"
        closed.touch()
        quit.touch()
        future = time.time() + 3600
        os.utime(closed, (future, future))
        old = token(closed) + "," + token(quit)
        closed.rename(self.home/"previous")
        closed.touch()
        self.result(self.launch("normal", "--requested", old))
        self.assertTrue(closed.exists() and quit.exists())
        os.utime(closed, (future, future))
        request = token(closed) + "," + token(quit)
        self.result(self.launch("normal", "--requested", request))
        self.assertFalse(closed.exists() or quit.exists())

    def test_menu_only_resumes_a_present_identity(self):
        def status(phones, second=None):
            state = dict(state="Running", address="100.64.0.1", url="", chosen="chosen", enabled=False,
                         attached=False, webKind="", phoneOnline=False, cols=0, rows=0, route="", rtt=0,
                         info="", phones=[dict(id=p) for p in phones], second=second)
            return self.result(self.launch("phone", json.dumps(state)))
        for peers in [[], ["unrelated"]]:
            missing = status(peers, dict(id="built-in"))
            self.assertIn("找不到原来的手机", missing)
            self.assertTrue(missing.endswith("false"))
        self.assertEqual(status(["chosen"]), "已暂停 true")
        self.assertEqual(status(["built-in"], dict(id="built-in")), "已暂停 true")

    def test_startup_words(self):
        for result, text in [("started", "Herdr 已由 Herdr Link 启动"), ("already there", "Herdr 原本就在运行"),
                             ("not possible (shell)", "未能启动 Herdr，请检查安装")]:
            self.assertEqual(self.result(self.launch("title", result)), text)

    def test_server_present(self):
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(self.sock))
            server.listen()
            self.assertEqual(self.result(self.launch()), "already there")
            server.settimeout(1)
            with server.accept()[0] as conn:
                self.assertEqual(conn.recv(1), b"")
        self.assertFalse((self.home/"login").exists())

    def test_second_look(self):
        first = self.launch()
        time.sleep(.3)
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(self.sock))
            server.listen()
            self.assertEqual(self.result(first), "already there")
        self.assertFalse((self.home/"login").exists())

    def test_server_appears_during_login(self):
        (self.home/".zshrc").write_text('while [[ ! -f "$HOME/go" ]]; do /bin/sleep .05; done\n')
        first = self.launch()
        deadline = time.monotonic() + 5
        while not (self.home/"login").exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue((self.home/"login").exists())
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(self.sock))
            server.listen()
            (self.home/"go").touch()
            self.assertEqual(self.result(first), "already there")
        self.assertFalse((self.home/"exec").exists())

    def test_unclear(self):
        self.sock.write_text("unrelated")
        self.assertEqual(self.result(self.launch()), "not possible (socket)")
        self.assertEqual(self.sock.read_text(), "unrelated")
        self.assertFalse((self.home/"login").exists())

    def test_missing_program(self):
        self.program.rename(self.home/"absent")
        self.assertEqual(self.result(self.launch()), "not possible (missing)")
        self.assertFalse((self.home/"login").exists())

    def test_stale_socket_left_to_herdr(self):
        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(self.sock))
        (self.home/"stale").touch()
        self.assertEqual(self.result(self.launch()), "started")
        self.assertTrue((self.home/"found-stale").is_socket())

    def test_two_starters(self):
        pair = [self.launch(), self.launch()]
        self.assertCountEqual([self.result(p) for p in pair], ["started", "already there"])
        self.assertEqual((self.home/"starts").read_text(), "server\n")

    def test_shell_waiting_for_input(self):
        os.mkfifo(self.home/"input")
        (self.home/".zshrc").write_text('read -r answer < "$HOME/input"\n')
        self.assertEqual(self.result(self.launch()), "not possible (shell-timeout)")
        self.assertFalse((self.home/"exec").exists())


if __name__ == "__main__":
    unittest.main()
