"""Exercise a real login/host/server process tree with an isolated fake Codex."""
import asyncio
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_host as host


PANE = "window-pear"
CONFIG = ["-c", 'approval_policy="never"', "-c", 'sandbox_mode="danger-full-access"']
PREFIX = f"hl-host-{os.getpid()}-"

# The same script handles the fake login, app-server, and terminal processes.
# The bootstrap changes the two budgets and observes kqueue enrollment.
SCRIPT = r'''
import json
import os
from pathlib import Path
import runpy
import signal
import socket
import subprocess
import sys
import time

root = Path(__file__).resolve().parent
settings = json.loads((root / "settings").read_text())

def report(name, **data):
    filename = root / name
    pending = filename.with_suffix(".pending")
    pending.write_text(json.dumps(dict(pid=os.getpid(), **data)))
    pending.rename(filename)

def child(*args):
    return subprocess.Popen([sys.executable, "-I", "-B", root / "tool", *args])

def await_file(name):
    while not (root / name).exists():
        time.sleep(.01)

def pause():
    while True:
        signal.pause()

name = Path(sys.argv[0]).name
if name in ("zsh", "bash"):
    assert sys.argv[1:3] == ["-ilc", 'exec "$0" "$@"']
    python, isolated, bytecode, script, *args = sys.argv[3:]
    assert (isolated, bytecode) == ("-I", "-B")
    if settings["mode"] == "blocked":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if not os.fork():
            report("descendant.json", group=os.getpgrp())
            pause()
        await_file("descendant.json")
        report("login.json")
        pause()
    report("login.json")
    if settings["mode"] == "shell-zero":
        sys.exit(0)
    if settings.get("login_cd"):
        os.chdir(root)
        os.environ["PWD"] = str(root)
    if settings.get("login_mask") is not None:
        os.umask(settings["login_mask"])
    os.environ["PATH"] = str(root / "bin")
    os.execv(python, [python, isolated, bytecode, root / "tool", "host", script, *args])

if name == "codex":
    assert sys.argv[1] == "app-server" and sys.argv[-2] == "--listen"
    orphan = os.getenv("FAKE_ORPHAN")
    mode = settings["mode"]
    if mode == "exit":
        report("server.json", host=os.getppid())
        sys.exit(1)
    path = sys.argv[-1].removeprefix("unix://")
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    if mode == "listen":
        server.listen()
    if orphan:
        report(orphan + ".json")
        while True:
            connection, _ = server.accept()
            connection.close()
    if settings["slow_stop"]:
        signal.signal(signal.SIGTERM, lambda *_: report("term.json"))
    if settings["descendant"]:
        if not os.fork():
            server.close()
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            report("descendant.json", group=os.getpgrp())
            pause()
        await_file("descendant.json")
    mask = os.umask(0o077)
    os.umask(mask)
    report("server.json", host=os.getppid(), argv=sys.argv[1:], cwd=os.getcwd(), mask=mask,
           pane=os.environ["HERDR_PANE_ID"], herdr=os.environ["HERDR_SOCKET_PATH"],
           inherited={key: os.getenv(key) for key in settings.get("inspect_env", [])},
           group=os.getpgrp())
    if mode == "unready":
        pause()
    while True:
        connection, _ = server.accept()
        connection.close()

role, *args = sys.argv[1:]
if role == "peer":
    peer = socket.socket(socket.AF_UNIX)
    peer.bind(args[0])
    peer.listen()
    report("peer.json")
    while True:
        connection, _ = peer.accept()
        connection.recv(1)  # like Herdr, wait for a request or EOF
        connection.close()
if role == "host":
    script, *args = args
    main = runpy.run_path(script)["main"]
    namespace = main.__globals__
    original_wait = namespace["_wait"]
    original_processes = namespace["_processes"]
    original_clients = namespace["_clients"]
    original_answers = namespace["_answers"]
    popen = subprocess.Popen
    killpg = os.killpg

    def wait(pids, server):
        with (root / "waits").open("a") as log:
            print(json.dumps(sorted(pids)), file=log)
        return original_wait(pids, server)

    def processes():
        if settings.get("count_ps"):
            with (root / "scans").open("a") as log:
                print(namespace["time"].monotonic(), file=log)
            return []
        if (root / "ps-unknown").exists():
            (root / "ps-observed").touch()
            return None
        return original_processes()

    def clients(path):
        if settings["hold_first_scan"]:
            await_file("scan")
        found = original_clients(path)
        if found == set() and (root / "report-empty").exists():
            (root / "empty-observed").touch()
        return found

    def answers(path):
        found = original_answers(path)
        if Path(path).name == "111111111111.sock":
            with (root / "probes").open("a") as log:
                print(json.dumps(found), file=log)
        return found

    def launch_server(*args, **kwargs):
        if settings["signal_spawn"] and args[0][1] == "app-server":
            report("spawning.json")
            os.kill(os.getpid(), signal.SIGTERM)
        return popen(*args, **kwargs)

    def signal_group(pid, sign):
        exited = os.waitid(os.P_PID, pid, os.WNOWAIT | os.WEXITED | os.WNOHANG) is not None
        with (root / "signals").open("a") as log:
            print(json.dumps([sign, exited]), file=log)
        killpg(pid, sign)

    subprocess.Popen = launch_server
    os.killpg = signal_group
    if settings["vanish"]:
        lstat = Path.lstat

        def disappear(path):
            if path.name == "111111111111.sock":
                path.unlink(missing_ok=True)
            return lstat(path)

        Path.lstat = disappear
    if settings.get("count_ps"):
        # Count the supervisor's steps independently of ps and scheduler latency.
        class Clock:
            at = 0
            def monotonic(self):
                return self.at
            def sleep(self, delay):
                if delay <= .03:  # real server startup and shutdown
                    time.sleep(delay)
                self.at += delay
        namespace["time"] = Clock()
    namespace.update(READY=5 if settings["mode"] == "listen" else settings["ready"], CLIENT=settings["client"], RESTART=settings["restart"], STOP=.65,
                     CLIENT_POLL=namespace["CLIENT_POLL"] if settings.get("count_ps") else .07,
                     SWEEP_RETRY=.35, _wait=wait, _processes=processes, _clients=clients, _answers=answers)
    sys.exit(main(*args))
if role == "wrapper":
    remote, address = args
    assert remote == "--remote"
    report("wrapper.json")
    await_file("spawn-client")
    child("client", "child", "--remote=" + address)
    await_file("child.json")
    sys.exit(0)
if role == "client":
    tag, *_ = args
    report(tag + ".json")
    await_file("close-" + tag)
    sys.exit(0)
if role == "hold":
    pause()
raise AssertionError(role)
'''


async def until(predicate, timeout=2):
    async with asyncio.timeout(timeout):
        while not (result := predicate()):
            await asyncio.sleep(.02)
    return result


def ps(*options):
    return subprocess.run(["/bin/ps", *options], text=True, capture_output=True, timeout=2).stdout


class Host(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def tearDownClass(cls):
        leftovers = {int(row.split(maxsplit=1)[0]) for row in ps("-axww", "-o", "pid=,command=").splitlines()
                     if "/tmp/" + PREFIX in row}
        for pid in leftovers:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if leftovers:
            raise AssertionError(f"fixture left process IDs {leftovers}")

    async def asyncSetUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=PREFIX, dir="/tmp")))
        self.sockets = self.base / "s"
        self.bin = self.base / "bin"
        self.project = self.base / "project"
        self.project.mkdir()
        self.bin.mkdir()
        self.tool = self.base / "tool"
        self.tool.write_text(f"#!{sys.executable}\n" + SCRIPT)
        self.tool.chmod(0o700)
        self.shell = self.base / "zsh"
        self.shell.symlink_to(self.tool)
        self.codex = self.bin / "codex"
        self.codex.symlink_to(self.tool)
        self.herdr = self.base / "herdr.sock"
        self.children = []
        self.settings = dict(mode="listen", ready=.85, client=3, restart=.15, descendant=False, hold_first_scan=False,
                             slow_stop=False, signal_spawn=False, vanish=False)
        self.enterContext(patch.dict(os.environ, HOME=str(self.base), TMPDIR=str(self.base),
                                     HERDR_LINK_CODEX_DIR=str(self.sockets), clear=True))
        self.enterContext(patch.object(host, "pwd", SimpleNamespace(
            getpwuid=lambda uid: SimpleNamespace(pw_shell=str(self.shell), pw_name="tester"))))
        self.enterContext(patch.object(host, "READY", 6))
        self.enterContext(patch.object(host, "STOP", .65))

    def pids(self):
        records = [json.loads(path.read_text()) for path in self.base.glob("*.json")]
        return {row["pid"] for row in records} | {row["host"] for row in records if "host" in row}

    def running(self, pids):
        for process in self.children:
            process.poll()  # Reap test children so ps also checks for zombies.
        living = set()
        for pid in pids:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            living.add(pid)
        return living

    async def asyncTearDown(self):
        # On a failing test clean up only processes proved to belong to this fixture.
        leftovers = self.running(self.pids() | {proc.pid for proc in self.children})
        for pid in leftovers:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await until(lambda: not self.running(leftovers))
        self.assertFalse(leftovers, f"fixture left process IDs {leftovers}")

    async def start(self, full=False):
        (self.base / "settings").write_text(json.dumps(self.settings))
        return await host.start(str(self.project), PANE, self.herdr, full)

    def info(self, role="server"):
        file = self.base / (role + ".json")
        return json.loads(file.read_text()) if file.exists() else None

    async def launch(self, full=False):
        address = await self.start(full)
        self.assertIsNotNone(address)
        path = Path(address.removeprefix("unix://"))
        self.assertEqual(path.parent, self.sockets)
        self.assertEqual(host.private(address), str(path))
        server = await until(self.info)
        self.assertEqual(self.running({server["pid"], server["host"]}), {server["pid"], server["host"]})
        self.assertTrue(host._answers(path))
        return address, path, server

    def child(self, *argv, env=None):
        process = subprocess.Popen(argv, env=env, start_new_session=True)
        self.children.append(process)
        return process

    async def terminal(self, address, tag="terminal", *, mention=False):
        parts = [address] if mention else ["--remote", address]
        argv = ["wrapper", *parts] if tag == "wrapper" else ["client", tag, *parts]
        process = self.child(sys.executable, "-I", "-B", self.tool, *argv)
        self.assertEqual((await until(lambda: self.info(tag)))["pid"], process.pid)
        return process

    async def watching(self, *pids):
        log = self.base / "waits"
        await until(lambda: log.exists() and any(set(pids) <= set(json.loads(row))
                                                for row in log.read_text().splitlines()))

    async def gone(self, path, *pids):
        await until(lambda: not path.exists() and not self.running(set(pids)))
        self.assertFalse(self.running(set(pids)))

    def end_signals(self):
        return [json.loads(row) for row in (self.base / "signals").read_text().splitlines()]

    async def test_start_sets_login_environment_and_config(self):
        for full in (False, True):
            with self.subTest(full_access=full):
                (self.base / "server.json").unlink(missing_ok=True)
                address, path, server = await self.launch(full)
                self.assertEqual(server["argv"], ["app-server", *(CONFIG if full else []), "--listen", address])
                self.assertEqual((server["cwd"], server["pane"], server["herdr"]),
                                 (str(self.project.resolve()), PANE, str(self.herdr)))
                self.assertEqual(self.sockets.stat().st_mode & 0o777, 0o700)
                os.kill(server["host"], signal.SIGTERM)
                await self.gone(path, *self.pids())

    async def test_login_keeps_codex_settings_and_drops_app_environment(self):
        keep = ("CODEX_HOME", "CODEX_SQLITE_HOME", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY",
                "OPENAI_BASE_URL", "OPENAI_IDENTITY_TOKEN_FILE", "OPENAI_FEDERATION_RULE_ID",
                "HTTPS_PROXY", "no_proxy", "SSL_CERT_FILE", "SSH_AUTH_SOCK", "LC_TIME", "PROJECT_TOOL")
        drop = ("HERDR_LINK_STATE", "HERDR_LINK_HOME_PANE", "HERDR_LINK_CODEX_SERVER",
                "HERDR_LINK_CODEX_DIR", "HERDR_TAB_ID", "HERDR_WORKSPACE_ID", "CODEX_THREAD_ID", "DYLD_TEST")
        self.settings["inspect_env"] = keep + drop
        (self.base / "settings").write_text(json.dumps(self.settings))
        test = {key: str(self.base / key) for key in keep + drop}
        peer = self.child(sys.executable, "-I", "-B", self.tool, "peer", self.herdr, "ARG=not_env", "",
                          env=dict(test, HOME=str(self.base), HERDR_PANE_ID="old", HERDR_SOCKET_PATH="old",
                                   HERDR_ENV="0", PROJECT_TOOL="one=two"))
        await until(lambda: self.info("peer"))
        try:
            with patch.dict(os.environ, CODEX_HOME="wrong", HERDR_LINK_STATE="private"):
                _, path, server = await self.launch()
        finally:
            peer.terminate()
            await until(lambda: peer.poll() is not None)
        os.kill(server["host"], signal.SIGTERM)
        await self.gone(path, *self.pids())
        test["PROJECT_TOOL"] = "one=two"
        self.assertEqual(server["inherited"], {key: test[key] if key in keep else None for key in keep + drop})
        self.assertEqual((server["pane"], server["herdr"]), (PANE, str(self.herdr)))

    async def test_other_user_environment_is_never_read(self):
        with patch.object(host.socket, "socket") as sock, patch.object(host, "_argv") as read:
            peer = sock.return_value.__enter__.return_value
            peer.getsockopt.return_value = struct.pack("II", 0, os.getuid() + 1)
            self.assertIsNone(host._environment(self.herdr))
            read.assert_not_called()

    async def test_unreadable_peer_uses_minimal_environment(self):
        self.settings["inspect_env"] = ["CODEX_HOME", "SSH_AUTH_SOCK", "XPC_SERVICE_NAME", "HERDR_LINK_STATE"]
        with patch.dict(os.environ, CODEX_HOME=str(self.base), SSH_AUTH_SOCK="agent", XPC_SERVICE_NAME="app",
                        HERDR_LINK_STATE="private"):
            _, path, server = await self.launch()
        os.kill(server["host"], signal.SIGTERM)
        await self.gone(path, *self.pids())
        self.assertEqual(server["inherited"], dict(CODEX_HOME=str(self.base), SSH_AUTH_SOCK="agent",
                                                   XPC_SERVICE_NAME=None, HERDR_LINK_STATE=None))

    async def test_login_cd_and_private_app_umask_do_not_reach_server(self):
        self.settings.update(login_cd=True, inspect_env=["PWD"])
        for mask, login, expected in ((0o077, None, 0o022), (0o027, None, 0o027),
                                      (0o027, 0o077, 0o077), (0o077, 0o027, 0o027)):
            with self.subTest(mask=mask, login=login):
                self.settings["login_mask"] = login
                (self.base / "server.json").unlink(missing_ok=True)
                saved = os.umask(mask)
                try:
                    _, path, server = await self.launch()
                finally:
                    observed = os.umask(saved)
                os.kill(server["host"], signal.SIGTERM)
                await self.gone(path, *self.pids())
                self.assertEqual(observed, mask)
                self.assertEqual(server["cwd"], str(self.project.resolve()))
                self.assertEqual(Path(server["inherited"]["PWD"]).resolve(), self.project.resolve())
                self.assertEqual(server["mask"], expected)

    async def test_client_search_limits_ps_and_checks_at_deadline(self):
        self.settings.update(client=1.1, count_ps=True, hold_first_scan=True)
        _, path, _ = await self.launch()
        (self.base / "scan").touch()
        await self.gone(path, *self.pids())
        scans = [float(v) for v in (self.base / "scans").read_text().splitlines()]
        self.assertEqual([round(v - scans[0], 2) for v in scans], [0, 1, 1.1])

    async def test_group_stays_until_the_last_client_exits(self):
        self.settings["descendant"] = True
        address, path, server = await self.launch()
        worker = self.info("descendant")
        self.assertEqual(worker["group"], server["pid"])
        first = await self.terminal(address, "first")
        await self.watching(first.pid)
        second = await self.terminal(address, "second")
        (self.base / "close-first").touch()
        await until(lambda: first.poll() is not None)
        await self.watching(second.pid)
        self.assertTrue(host._answers(path))
        (self.base / "close-second").touch()
        await self.gone(path, *self.pids())
        self.assertEqual(self.end_signals(), [[signal.SIGTERM, False], [signal.SIGKILL, True]])

    async def test_client_can_restart_after_all_previous_clients_leave(self):
        self.settings["restart"] = .55
        self.sockets = self.base / "socket folder"
        os.environ["HERDR_LINK_CODEX_DIR"] = str(self.sockets)
        address, path, _ = await self.launch()
        original = await self.terminal(address, "original")
        await self.watching(original.pid)
        (self.base / "report-empty").touch()
        (self.base / "close-original").touch()
        await until((self.base / "empty-observed").exists)
        replacement = await self.terminal(address, "replacement")
        await self.watching(replacement.pid)
        self.assertTrue(host._answers(path))
        (self.base / "close-replacement").touch()
        await self.gone(path, *self.pids())

    async def test_unknown_process_snapshot_does_not_end_an_active_host(self):
        self.settings["restart"] = .45
        address, path, _ = await self.launch()
        original = await self.terminal(address, "original")
        await self.watching(original.pid)
        unknown = self.base / "ps-unknown"
        unknown.touch()
        (self.base / "close-original").touch()
        await until((self.base / "ps-observed").exists)
        await asyncio.sleep(.55)  # past the fixture's .45 second restart grace
        self.assertTrue(host._answers(path))
        replacement = await self.terminal(address, "replacement")
        unknown.unlink()
        await self.watching(replacement.pid)
        (self.base / "close-replacement").touch()
        await self.gone(path, *self.pids())

    async def test_failed_or_empty_ps_is_unknown(self):
        address = "unix://" + str(self.sockets / "111111111111.sock")
        for result in (SimpleNamespace(returncode=1, stdout=f"12 codex --remote {address}".encode()),
                       SimpleNamespace(returncode=0, stdout=b""), subprocess.TimeoutExpired("ps", 5), OSError()):
            with self.subTest(result=result):
                if isinstance(result, Exception):
                    scan = patch.object(host.subprocess, "run", side_effect=result)
                else:
                    scan = patch.object(host.subprocess, "run", return_value=result)
                with scan:
                    self.assertIsNone(host._clients(address.removeprefix("unix://")))

    async def test_address_mention_without_exact_remote_does_not_keep_server(self):
        self.settings["client"] = .8
        address, path, server = await self.launch()
        mention = await self.terminal(address, "mention", mention=True)
        mismatched = await self.terminal(f"--remote {address}", "different", mention=True)
        await self.gone(path, server["pid"], server["host"])
        self.assertIsNone(mention.poll())
        self.assertIsNone(mismatched.poll())
        (self.base / "close-mention").touch()
        (self.base / "close-different").touch()
        await self.gone(path, *self.pids())

    async def test_wrapper_can_exit_before_its_client(self):
        address, path, _ = await self.launch()
        wrapper = await self.terminal(address, "wrapper")
        await self.watching(wrapper.pid)
        (self.base / "spawn-client").touch()
        child = (await until(lambda: self.info("child")))["pid"]
        await until(lambda: wrapper.poll() is not None)
        await self.watching(child)
        self.assertTrue(host._answers(path))
        (self.base / "close-child").touch()
        await self.gone(path, *self.pids())

    async def test_server_death_cleans_its_group_even_with_a_client(self):
        self.settings["descendant"] = True
        address, path, server = await self.launch()
        terminal = await self.terminal(address)
        await self.watching(terminal.pid)
        os.kill(server["pid"], signal.SIGKILL)
        await self.gone(path, server["pid"], server["host"], self.info("descendant")["pid"])
        self.assertEqual(self.end_signals(), [[signal.SIGTERM, True], [signal.SIGKILL, True]])
        self.assertIsNone(terminal.poll())
        (self.base / "close-terminal").touch()
        await self.gone(path, *self.pids())

    async def test_server_dies_before_first_client(self):
        _, path, server = await self.launch()
        os.kill(server["pid"], signal.SIGKILL)
        await self.gone(path, *self.pids())

    async def test_no_client_before_deadline(self):
        self.settings.update(client=.25, hold_first_scan=True)
        _, path, _ = await self.launch()
        (self.base / "scan").touch()
        await self.gone(path, *self.pids())

    async def test_sigterm_cleans_server_and_socket(self):
        self.settings["descendant"] = True
        address, path, server = await self.launch()
        terminal = await self.terminal(address)
        await self.watching(terminal.pid)
        os.kill(server["host"], signal.SIGTERM)
        await self.gone(path, server["pid"], server["host"], self.info("descendant")["pid"])
        self.assertIsNone(terminal.poll())
        (self.base / "close-terminal").touch()
        await self.gone(path, *self.pids())

    async def test_signal_during_spawn_still_cleans_up(self):
        self.settings["signal_spawn"] = True
        self.assertIsNone(await self.start())
        self.assertIsNotNone(self.info("spawning"))
        self.assertEqual([row[0] for row in self.end_signals()], [signal.SIGTERM, signal.SIGKILL])
        self.assertFalse(self.running(self.pids()) or list(self.sockets.iterdir()))

    async def test_second_signal_leaves_cleanup_running(self):
        self.settings.update(descendant=True, slow_stop=True)
        _, path, server = await self.launch()
        os.kill(server["host"], signal.SIGTERM)
        await until(lambda: self.info("term"))
        os.kill(server["host"], signal.SIGHUP)
        await self.gone(path, *self.pids())
        self.assertEqual(self.end_signals(), [[signal.SIGTERM, False], [signal.SIGKILL, False]])

    async def test_missing_codex(self):
        self.codex.unlink()
        self.assertIsNone(await self.start())
        self.assertIsNotNone(self.info("login"))
        self.assertIsNone(self.info())
        self.assertFalse(self.running(self.pids()) or list(self.sockets.iterdir()))

    async def test_server_exits_at_once(self):
        self.settings["mode"] = "exit"
        self.assertIsNone(await self.start())
        self.assertIsNotNone(self.info())
        self.assertFalse(self.running(self.pids()) or list(self.sockets.iterdir()))

    async def test_server_never_listens(self):
        self.settings["mode"] = "unready"
        self.assertIsNone(await self.start())
        self.assertIsNotNone(self.info())
        await until(lambda: not self.running(self.pids()))
        self.assertFalse(list(self.sockets.iterdir()))
        self.assertEqual(host.failed(PANE)[0], "socket")

    async def test_bridge_times_out_during_server_startup(self):
        self.settings.update(mode="unready", ready=5, descendant=True)
        with patch.object(host, "READY", 2):
            self.assertIsNone(await self.start())
        self.assertIsNotNone(self.info())
        self.assertFalse(self.running(self.pids()) or list(self.sockets.iterdir()))
        self.assertEqual(host.failed(PANE)[0], "socket")

    async def test_login_shell_blocks(self):
        self.settings["mode"] = "blocked"
        with patch.object(host, "READY", 1.5):
            self.assertIsNone(await self.start())
        self.assertIsNotNone(self.info("login"))
        self.assertIsNotNone(self.info("descendant"))
        self.assertIsNone(self.info())
        await until(lambda: not self.running(self.pids()))
        self.assertFalse(list(self.sockets.iterdir()))

    async def test_successful_shell_exit_without_server_is_failure(self):
        self.settings["mode"] = "shell-zero"
        self.assertIsNone(await self.start())
        self.assertIsNotNone(self.info("login"))
        self.assertIsNone(self.info())
        self.assertFalse(self.running(self.pids()) or list(self.sockets.iterdir()))

    async def test_ready_budget_includes_off_loop_prepare_and_account_lookup(self):
        for obj, name in ((host, "_prepare"), (host.pwd, "getpwuid")):
            with self.subTest(operation=name):
                entered, release = threading.Event(), threading.Event()

                def block(*_):
                    self.assertIsNot(threading.current_thread(), threading.main_thread())
                    entered.set()
                    release.wait(1)
                    raise OSError("test lookup never completed")

                with patch.object(obj, name, block), patch.object(host, "READY", .2):
                    try:
                        result = asyncio.create_task(self.start())
                        await until(entered.is_set)
                        self.assertIsNone(await asyncio.wait_for(result, .55))
                    finally:
                        release.set()
                self.assertIsNone(self.info("login"))

    async def test_insecure_folder(self):
        self.sockets.mkdir()
        self.sockets.chmod(0o755)  # whatever the umask
        self.assertIsNone(await self.start())
        self.assertIsNone(self.info("login"))
        self.assertFalse(list(self.sockets.iterdir()))

    async def test_symlink_folder(self):
        other = self.base / "other"
        other.mkdir(mode=0o700)
        self.sockets.symlink_to(other)
        self.assertIsNone(await self.start())
        self.assertIsNone(self.info("login"))
        self.assertFalse(list(other.iterdir()))

    async def test_unrecognized_shell(self):
        self.shell = self.base / "fish"
        self.shell.symlink_to(self.tool)
        self.assertIsNone(await self.start())
        self.assertIsNone(self.info("login"))
        self.assertFalse(list(self.sockets.iterdir()))

    async def test_private_only_recognizes_one_folder_and_name_form(self):
        self.assertEqual(host.folder(), self.sockets)
        path = self.sockets / "01234abcde56.sock"
        self.assertEqual(host.private(f"unix://{path}"), str(path))
        for addr in (str(path), f"ws://{path}", f"unix://{self.base / path.name}",
                     f"unix://{self.sockets}/../s/{path.name}", f"unix://{path}/",
                     f"unix://{path}.bak", f"unix://{self.sockets}/01234ABCDE56.sock",
                     f"unix://{self.sockets}/01234abcde5.sock", f"unix://{self.sockets}/01234abcde567.sock"):
            with self.subTest(address=addr):
                self.assertIsNone(host.private(addr))

    async def test_sweep_waits_for_a_client_and_probes_twice(self):
        self.sockets.mkdir(mode=0o700)
        stale = self.sockets / "111111111111.sock"
        living = self.sockets / "222222222222.sock"
        unrelated = self.sockets / "333333333333.sock"
        unrelated.write_text("fixture")
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(stale))
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(living))
            sock.listen()
            for path in (stale, living, unrelated):
                os.utime(path, (1, 1))
            address, path, _ = await self.launch()
            self.assertTrue(stale.exists())
            terminal = await self.terminal(address)
            await self.watching(terminal.pid)
            self.assertFalse(stale.exists())
            self.assertEqual((self.base / "probes").read_text().splitlines(), ["false", "false"])
            self.assertTrue(host._answers(living))
            self.assertEqual(unrelated.read_text(), "fixture")
            (self.base / "close-terminal").touch()
            await self.gone(path, *self.pids())

    async def test_socket_disappearing_during_scan_does_not_abort_start(self):
        self.settings["vanish"] = True
        self.sockets.mkdir(mode=0o700)
        stale = self.sockets / "111111111111.sock"
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(stale))
        address, path, _ = await self.launch()
        terminal = await self.terminal(address)
        await self.watching(terminal.pid)
        self.assertFalse(stale.exists())
        self.assertTrue(host._answers(path))
        (self.base / "close-terminal").touch()
        await self.gone(path, *self.pids())

    async def test_socket_that_answers_the_second_probe_is_kept(self):
        self.sockets.mkdir(mode=0o700)
        old = self.sockets / "111111111111.sock"
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(old))
            os.utime(old, (1, 1))
            address, path, _ = await self.launch()
            terminal = await self.terminal(address)
            probes = self.base / "probes"
            await until(probes.exists)
            sock.listen()
            await self.watching(terminal.pid)
            self.assertEqual(probes.read_text().splitlines(), ["false", "true"])
            self.assertTrue(host._answers(old))
            (self.base / "close-terminal").touch()
            await self.gone(path, *self.pids())

    async def test_sweep_signals_only_the_exact_listener_without_a_host_or_client(self):
        self.sockets.mkdir(mode=0o700)
        (self.base / "settings").write_text(json.dumps(self.settings))
        old = {role: self.sockets / (digit * 12 + ".sock")
               for role, digit in zip(("orphan", "hosted", "in-use"), "234")}
        servers = {role: self.child(self.codex, "app-server", "--listen", "unix://" + str(sock),
                                    env=dict(os.environ, FAKE_ORPHAN=role)) for role, sock in old.items()}
        await until(lambda: all(self.info(role) for role in old))
        for sock in old.values():
            os.utime(sock, (1, 1))
        custodian = self.child(sys.executable, "-I", "-B", self.tool, "hold",
                               str(self.base / "codex_host.py"), str(old["hosted"]))
        decoy = self.child(sys.executable, "-I", "-B", self.tool, "hold",
                           "codex app-server --listen unix://" + str(old["orphan"]))
        client = await self.terminal("unix://" + str(old["in-use"]), "attached")
        address, path, _ = await self.launch()
        terminal = await self.terminal(address)
        await self.watching(terminal.pid)
        await self.gone(old["orphan"], servers["orphan"].pid)
        self.assertTrue(all(host._answers(old[role]) for role in ("hosted", "in-use")))
        kept = [servers["hosted"], servers["in-use"], custodian, decoy, client]
        self.assertTrue(all(proc.poll() is None for proc in kept))
        for proc in kept:
            proc.terminate()
        await until(lambda: not self.running({proc.pid for proc in kept}))
        (self.base / "close-terminal").touch()
        await self.gone(path, *self.pids())


if __name__ == "__main__":
    unittest.main()
