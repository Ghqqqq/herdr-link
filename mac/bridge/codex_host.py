"""One Codex server for one terminal, for as long as that terminal shows it.

Codex 0.180 can leave its work to a server that every terminal of the user
shares. An update of that server interrupts them all, and it doesn't know the
pane its hooks run for. Without it (--no-daemon) nobody else can take part. So
a session started here gets a server of its own. The terminal and the bridge
are two clients of it, and it ends with the terminal, like --no-daemon.

start() runs in the bridge. main() is the small process that stays: it owns the
server, not the bridge, which is replaced with every update of Herdr Link.
"""
import asyncio
from contextlib import suppress
import ctypes
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

PREFIX = "unix://"
FULL_ACCESS = ("-c", 'approval_policy="never"', "-c", 'sandbox_mode="danger-full-access"')
READY = 6  # for a login shell and the server, together about a second
CLIENT = 40
RESTART = 3
STOP = 4
SWEEP_RETRY = 1
CLIENT_POLL = 1
_NO_SOCKET = 72  # The helper started the server but it never answered.
_sysctl = getattr(ctypes.CDLL(None), "sysctl", None)


def folder():
    return Path(os.getenv("HERDR_LINK_CODEX_DIR") or Path.home() / ".config/herdr/codex-link")


def private(address):
    """The socket path, only for a server of this kind."""
    path = address.removeprefix(PREFIX)
    if address.startswith(PREFIX) and re.fullmatch(r"[0-9a-f]{12}\.sock", os.path.basename(path)):
        if os.path.dirname(path) == str(folder()):
            return path
    return None


def _prepare():
    root = folder()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = root.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise OSError("not a private folder")
    path = root / (secrets.token_hex(6) + ".sock")
    if len(os.fsencode(path)) > 100:
        raise OSError("path too long for a socket")
    return path


def _answers(path):
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(.5)
        try:
            probe.connect(str(path))
            return True
        except OSError:
            return False


_failures = {}


def failed(pane_id):
    return _failures.pop(pane_id, None)


def _note(pane_id, stage, names=()):
    _failures[pane_id] = stage, names
    if len(_failures) > 64:
        del _failures[next(iter(_failures))]
    import trouble
    trouble.health("codex", "unknown", "send", stage, names)


async def start(cwd, pane_id, herdr_socket, full_access):
    """The address for --remote, or None: then the terminal does without."""
    _failures.pop(pane_id, None)
    process = None
    stage, names = "prepare", ()
    try:
        async with asyncio.timeout(READY):
            path = await asyncio.to_thread(_prepare)
            stage = "shell"
            user = await asyncio.to_thread(pwd.getpwuid, os.getuid())
            shell = user.pw_shell
            if os.path.basename(shell) not in ("zsh", "bash"):
                _note(pane_id, "shell")
                return None
            env = await asyncio.to_thread(_environment, herdr_socket)
            if not env:
                env = {k: os.environ[k] for k in ("TMPDIR", "SSH_AUTH_SOCK", "LANG", "CODEX_HOME") if k in os.environ}
                env.update(HOME=str(Path.home()), USER=user.pw_name, LOGNAME=user.pw_name, SHELL=shell,
                           PATH="/usr/bin:/bin:/usr/sbin:/sbin")
            env.setdefault("TERM", "xterm-256color")
            env.setdefault("COLORTERM", "truecolor")
            env.update(HERDR_ENV="1", HERDR_PANE_ID=pane_id, HERDR_SOCKET_PATH=str(herdr_socket))
            stage, names = "host", ("--listen",)
            # Read the inherited mask before login scripts run, without changing
            # the process-wide mask of the multithreaded bridge.
            process = await asyncio.create_subprocess_exec(
                "/bin/sh", "-c", 'exec "$@" "$(umask)"', "sh",
                shell, "-ilc", 'exec "$0" "$@"', sys.executable, "-I", "-B", os.path.abspath(__file__), str(path), cwd,
                *(FULL_ACCESS if full_access else ()), cwd=cwd, env=env, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if await process.wait() == 0:
                stage, names = "socket", ()
                if await asyncio.to_thread(_answers, path):
                    return PREFIX + str(path)
    except (OSError, ValueError, KeyError, TimeoutError):
        pass
    finally:
        if process and process.returncode is None:
            # Once the shell has exec'd the launcher, it can stop and reap the
            # host, whose server is in a different process group.
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                async with asyncio.timeout(STOP + .5):
                    await process.wait()
            except TimeoutError:
                pass
            if process.returncode != 0:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)  # a login shell that waits for someone
                await process.wait()
    if process and process.returncode == _NO_SOCKET:
        stage, names = "socket", ("--listen",)
    _note(pane_id, stage, names)
    return None


def _processes():
    try:
        result = subprocess.run(["/bin/ps", "-axww", "-o", "pid=,command="],
                                capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    return [(int(pid), command) for pid, _, command in
            (line.strip().partition(" ") for line in os.fsdecode(result.stdout).splitlines())
            if pid.isdecimal() and command] or None


def _environment(path):
    """Start where a pane's login shell starts. Only trust our own socket peer."""
    try:
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(.5)
            peer.connect(str(path))
            version, uid = struct.unpack_from("II", peer.getsockopt(0, socket.LOCAL_PEERCRED, 128))
            if version != 0 or uid != os.getuid():
                return None
            pid = peer.getsockopt(0, 2)  # SOL_LOCAL, LOCAL_PEERPID
            if pid > 1:
                return _argv(pid, environment=True)
    except (OSError, ValueError, struct.error):
        return None


def _argv(pid, *, environment=False):
    # ps flattens arguments. Read the original argv before treating any
    # candidate as a remote terminal or signalling a listener.
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(os.sysconf("SC_ARG_MAX"))
    buf = ctypes.create_string_buffer(size.value)
    if _sysctl is None or _sysctl(mib, len(mib), buf, ctypes.byref(size), None, 0) != 0:
        return None
    argc, = struct.unpack_from("i", buf)
    data = buf[struct.calcsize("i"):size.value]
    _, sep, args = data.partition(b"\0")  # skip the executable path
    if not sep or argc <= 0:
        return None
    fields = args.lstrip(b"\0").split(b"\0", argc)
    if len(fields) != argc + 1:
        return None
    if environment:
        env = {}
        for entry in fields[-1].split(b"\0"):
            key, sep, value = os.fsdecode(entry).partition("=")
            if (key and sep and not key.startswith(("DYLD_", "HERDR_LINK_"))
                    and key not in ("HERDR_TAB_ID", "HERDR_WORKSPACE_ID", "CODEX_THREAD_ID", "PWD", "OLDPWD")):
                env[key] = value
        return env
    return [os.fsdecode(arg) for arg in fields[:argc]]


def _remote(argv, address):
    return (f"--remote={address}" in argv or
            any(a == "--remote" and b == address for a, b in zip(argv, argv[1:])))


def _clients(path):
    processes = _processes()
    if processes is None:
        return None
    address = PREFIX + path
    clients = set()
    for pid, command in processes:
        if pid != os.getpid() and address in command and "--remote" in command:
            args = _argv(pid)
            if args is None:
                return None
            if _remote(args, address):
                clients.add(pid)
    return clients


def _listener(argv, address):
    executable = Path(argv[0]).name
    start = int(bool(re.fullmatch(r"[Pp]ython[0-9.]*|node|bun|sh|bash|zsh", executable)))
    return (argv[-2:] == ["--listen", address] and len(argv) >= start + 4
            and Path(argv[start]).name.removesuffix(".js") == "codex" and argv[start + 1] == "app-server")


def _sweep(path):
    """Clean old sockets once this host has a terminal of its own."""
    offline = []
    online = []
    for old in Path(path).parent.glob("*.sock"):
        if str(old) == path or not private(PREFIX + str(old)):
            continue
        with suppress(FileNotFoundError):
            entry = old.lstat()
            if not stat.S_ISSOCK(entry.st_mode) or time.time() - entry.st_mtime <= 60:
                continue
            (online if _answers(old) else offline).append((old, entry))
    snapshot = _processes() if online else None
    if snapshot is not None:
        for old, entry in online:
            address = PREFIX + str(old)
            candidates = [(pid, _argv(pid)) for pid, command in snapshot if str(old) in command]
            if any(not argv or _remote(argv, address) or any(
                    Path(a).name == "codex_host.py" and b == str(old) for a, b in zip(argv, argv[1:]))
                    for _, argv in candidates):
                continue
            owners = [(pid, argv) for pid, argv in candidates if _listener(argv, address)]
            if len(owners) == 1:
                pid, argv = owners[0]
                with suppress(FileNotFoundError):
                    if not os.path.samestat(entry, old.lstat()) or _argv(pid) != argv:
                        continue
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        continue
                    old.unlink(missing_ok=True)
    if offline:
        time.sleep(SWEEP_RETRY)
        for old, entry in offline:
            with suppress(FileNotFoundError):
                if os.path.samestat(entry, old.lstat()) and not _answers(old):
                    old.unlink(missing_ok=True)


def _exited(pid):
    return os.waitid(os.P_PID, pid, os.WNOWAIT | os.WEXITED | os.WNOHANG) is not None


def _wait(pids, server):
    """Blocks without waking up until all of them, or the server, are gone."""
    queue = select.kqueue()
    left = set(pids)
    for pid in left | {server}:
        try:
            queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                         select.KQ_NOTE_EXIT)], 0)
        except ProcessLookupError:
            left.discard(pid)
            if pid == server:
                return False
    while left:
        for event in queue.control(None, 8):
            if event.ident == server:
                return False
            left.discard(event.ident)
    return True


def main(path, cwd, *config):
    *config, inherited = config
    os.chdir(cwd)  # A login startup file may have changed directories.
    os.environ["PWD"] = os.getcwd()
    codex = shutil.which("codex")
    if not codex:
        return 1
    supervisor = None
    stopping = interruptible = waiting = False

    def stop(*_):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        if supervisor:
            with suppress(ProcessLookupError):
                os.kill(supervisor, signal.SIGTERM)
        elif interruptible:
            raise SystemExit(_NO_SOCKET if waiting else 1)

    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    for sign in signals:
        signal.signal(sign, stop)
    done, ready = os.pipe()
    supervisor = os.fork()
    if supervisor:
        os.close(ready)
        if stopping:  # the signal arrived during fork
            with suppress(ProcessLookupError):
                os.kill(supervisor, signal.SIGTERM)
        answered = os.read(done, 1)
        os.close(done)
        # Commit to the ready result without forwarding a subsequent signal.
        signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        if answered and not stopping:
            return 0
        _, status = os.waitpid(supervisor, 0)
        return _NO_SOCKET if os.waitstatus_to_exitcode(status) == _NO_SOCKET else 1
    # The bridge has its answer with the exit of the parent. This one stays.
    os.close(done)
    os.setsid()
    null = os.open(os.devnull, os.O_RDWR)
    for fd in range(3):
        os.dup2(null, fd)
    server = None
    try:
        if stopping:
            return 1
        # Herdr's umask isn't available. Undo the app's 077 for the server
        # only, and only when the login shell kept it.
        mask = os.umask(0o077)
        os.umask(mask)
        server = subprocess.Popen([codex, "app-server", *config, "--listen", PREFIX + path],
                                  start_new_session=True, umask=0o022 if mask == int(inherited, 8) == 0o077 else -1)
        os.environ["HERDR_LINK_CODEX_DIR"] = str(Path(path).parent)  # for the supervisor's sweep
        interruptible = True
        if stopping:
            return 1
        waiting = True
        end = time.monotonic() + READY
        while not _exited(server.pid):
            if _answers(path):
                break
            if time.monotonic() > end:
                return _NO_SOCKET
            time.sleep(.03)
        else:
            return 1
        waiting = False
        os.write(ready, b"1")
        os.close(ready)
        end = time.monotonic() + CLIENT
        first = True
        while not _exited(server.pid):
            clients = _clients(path)
            if clients:
                if first:
                    first = False
                    _sweep(path)
                if not _wait(clients, server.pid):
                    break
                end = time.monotonic() + RESTART
            elif clients is not None and time.monotonic() >= end:
                break
            else:
                time.sleep(CLIENT_POLL if clients is None else min(CLIENT_POLL, max(0, end - time.monotonic())))
    finally:
        interruptible = False
        if server is not None:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(server.pid, signal.SIGTERM)
            end = time.monotonic() + STOP
            while not _exited(server.pid) and time.monotonic() < end:
                time.sleep(.03)
            # Keep the leader's PID reserved until all group signals are sent.
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(server.pid, signal.SIGKILL)
            server.wait()
        Path(path).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
