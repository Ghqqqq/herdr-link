"""Private, nonblocking connection to the Mac phone host."""
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import queue
import select
import socket
import stat
import subprocess
import threading
import time


def _wake(sock):
    try:
        sock.send(b".")
    except OSError:
        pass  # already readable, or the home is closing


def _text(value):
    return (isinstance(value, str) and len(value) <= 4096
            and all(c.isprintable() for c in value))


def _address(value):
    if not value:
        return True
    try:
        return "%" not in value and str(ipaddress.ip_address(value)) == value
    except ValueError:
        return False


def _number(value):
    return type(value) is int and 0 <= value <= 2**31 - 1


def _quit_this_session(path):
    try:
        saved = path.read_bytes()
    except FileNotFoundError:
        return False
    # Match the menu's login session. Session numbers can recur after reboot.
    import ctypes
    session = ctypes.c_uint32()
    boot = ctypes.create_string_buffer(64)
    size = ctypes.c_size_t(len(boot))
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    if (not saved or security.SessionGetInfo(-1, ctypes.byref(session), None)
            or ctypes.CDLL(None).sysctlbyname(b"kern.bootsessionuuid", boot, ctypes.byref(size), None, 0)):
        return True
    return saved == str(session.value).encode() + b" " + boot.value


def _marker(path):
    try:
        saved = path.lstat()
    except FileNotFoundError:
        return "-"
    except OSError:
        return "?"
    return f"{saved.st_dev}:{saved.st_ino}:{saved.st_ctime_ns}"


def _snapshot(raw):
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if obj == {"type": "quit"}:
        return obj
    if not isinstance(obj, dict) or obj.get("type") != "state" or not obj.get("state"):
        return None
    result = {}
    if _number(obj.get("progress")):
        result["progress"] = obj["progress"]
        if _text(obj.get("generation")):
            result["generation"] = obj["generation"]
    for key in ("type", "version", "build", "state", "address", "url", "chosen", "webKind",
                "inputCheck", "hint", "info", "check", "route"):
        value = obj.get(key, "")
        if key == "url" and (not _text(value) or not value.startswith("https://login.tailscale.com/")
                             or "\\" in value or " " in value):
            value = ""
        if not _text(value):
            return None
        result[key] = value
    if not _address(result["address"]):
        return None
    for key in ("webReady", "phoneOnline", "enabled", "attached", "available"):
        value = obj.get(key, False)
        if type(value) is not bool:
            return None
        result[key] = value
    for key in ("cols", "rows", "rtt"):
        value = obj.get(key, 0)
        if not _number(value):
            return None
        result[key] = value
    keys = obj.get("keys", [])
    if not isinstance(keys, list) or not all(map(_text, keys)):
        return None
    result["keys"] = keys
    phones = obj.get("phones", [])
    if not isinstance(phones, list):
        return None
    result["phones"] = []
    seen = set()
    for phone in phones:
        if (not isinstance(phone, dict) or not phone.get("id")
                or not all(_text(phone.get(k)) for k in ("id", "name", "ip"))
                or not _address(phone["ip"]) or type(phone.get("online")) is not bool
                or phone["id"] in seen):
            return None
        result["phones"].append({k: phone[k] for k in ("id", "name", "ip", "online")})
        seen.add(phone["id"])
    second = obj.get("second")              # the identity of the app itself, on the same phone
    if second is not None and (not isinstance(second, dict) or not second.get("id")
                               or not all(_text(second.get(k)) for k in ("id", "name")) or type(second.get("online")) is not bool):
        return None
    result["second"] = second and {k: second[k] for k in ("id", "name", "online")}
    if second:                              # it is no other phone that could be chosen
        result["phones"] = [p for p in result["phones"] if p["id"] != second["id"]]
    facts = obj.get("network", {})
    if not isinstance(facts, dict):
        return None
    result["network"] = {}
    for key in ("endpoint", "egress", "udp", "lan", "mapping", "minMs", "maxMs", "nearestMs", "tunnelMs"):
        if key in facts:
            val = facts[key]
            valid = _number if key.endswith("Ms") else _text
            if not valid(val):
                return None
            result["network"][key] = val
    return result


class PhoneLink:
    """Select fileno(), then pump() on the UI thread. close() only leaves this home.

    Only the supervisor connects, sends commands, parses states or launches
    the app. Each command belongs to the connection on which it was chosen.
    """

    def __init__(self, root=None, app=None):
        testing = any(k.startswith("HERDR_DESK_") for k in os.environ)
        home = Path.home()
        self._root = Path(root) if root else home / ".config/herdr/iphone-net"
        self._app = Path(app) if app else home / "Applications/Herdr Link.app"
        self._stamp = home / ".config/herdr/desk-state/phone-start"
        self._can_start = not testing and not root and not app
        self._requested = False
        self._conn = 0
        self._progress = None
        self._deadline = 0
        self.online = self.closed = self.installed = False
        self.state = {}
        self._observed = "-,-"
        self._latest = (0, {}, False, False, self._observed)
        self._stopped = False
        self._commands = queue.Queue(maxsize=32)
        self._ui, self._io = socket.socketpair()
        for sock in (self._ui, self._io):
            sock.setblocking(False)
        self._thread = None
        if not testing or root:
            self._thread = threading.Thread(target=self._supervise, name="desk-phone", daemon=True)
            self._thread.start()

    def fileno(self):
        return self._ui.fileno()

    def pump(self):
        try:
            if not self._ui.recv(65536):
                return False
        except OSError:
            return False
        self._conn, self.state, self.closed, self.installed, self._observed = self._latest
        self.online = bool(self._conn)
        return True

    def close(self):
        self._stopped = True
        self.online = False
        self.state = {}
        self._ui.close()
        if self._thread is None:
            self._io.close()

    def _action(self, action, id="", expected=""):
        if self._stopped or not self.online:
            return
        command = dict(action=action, id=id)
        if expected:
            command["expected"] = expected
        try:
            self._commands.put_nowait((self._conn, command))
        except queue.Full:
            return
        _wake(self._ui)

    def login(self):
        self._action("login")

    def allow(self, id):
        if id and any(p["id"] == id for p in self.state.get("phones", ())):
            self._action("allow", id)

    def pause(self):
        if chosen := self.state.get("chosen"):
            self._action("pause", expected=chosen)

    def go_on(self):
        chosen = self.state.get("chosen")
        if chosen and any(p["id"] == chosen for p in self.state.get("phones", ())):
            self._action("allow", chosen, expected=chosen)

    def revoke(self):
        if chosen := self.state.get("chosen"):
            self._action("revoke", expected=chosen)

    def drop_second(self, id):
        self._action("second.remove", id)

    def check(self):
        self._action("check")

    def logout(self):
        self._action("logout")

    def close_service(self):
        if self._stopped or not self.online:
            return
        # Commit before queueing. A lost socket must not turn Close into crash recovery.
        marker = self._root / "closed"
        try:
            try:
                marker.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                saved = marker.lstat()
                if (not stat.S_ISREG(saved.st_mode) or saved.st_uid != os.getuid()
                        or stat.S_IMODE(saved.st_mode) != 0o600 or saved.st_size):
                    raise
        except OSError:
            return "未能保存关闭状态，请检查文件权限。"
        self._requested = False
        self._action("close")

    def start_app(self):
        if self._can_start and not self._stopped and not self.online:
            self._requested = self._observed
            _wake(self._ui)

    def _publish(self, conn=0, state=None):
        closed = _marker(self._root / "closed")
        quit_id = "-" if conn else _marker(self._stamp.with_name("phone-quit"))
        latest = (conn, state or {}, closed != "-", self._app.is_dir(), closed + "," + quit_id)
        if latest != self._latest:
            self._latest = latest
            _wake(self._io)

    def _drain(self, conn=0, sock=None):
        while True:
            try:
                source, command = self._commands.get_nowait()
            except queue.Empty:
                return
            if source == conn and sock is not None:
                raw = json.dumps(command).encode()
                if len(raw) <= 4096:
                    sock.sendall(raw + b"\n")

    def _serve(self, sock, conn):
        incoming = bytearray()
        deadline = time.monotonic() + 5
        while not self._stopped:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                break
            ready = select.select([self._io, sock], [], [], timeout)[0]
            if self._io in ready:
                if not self._io.recv(65536):
                    break
                self._drain(conn, sock)
            if sock in ready:
                part = sock.recv(65536)
                if not part:
                    break
                incoming.extend(part)
                while (end := incoming.find(b"\n")) >= 0:
                    state = _snapshot(incoming[:end])
                    del incoming[:end+1]
                    if state is not None:
                        if state["type"] == "quit":
                            return True
                        tick = state.pop("progress", None)
                        progress = state.pop("generation", ""), tick
                        now = time.monotonic()
                        if tick is None or progress != self._progress:
                            self._progress = progress
                            self._deadline = now + 35
                        deadline = self._deadline
                        if now >= deadline:
                            continue  # Ignore a replay, but still read a trailing quit.
                        self._requested = False
                        self._publish(conn, state)
                if len(incoming) > 1024 * 1024:
                    break

    def _open(self, initial):
        requested, self._requested = self._requested, False
        if not self._can_start or not self._latest[3] or not (requested or initial and not self._latest[2]):
            return False
        # The installer holds this directory exclusively while stopping and replacing the app.
        try:
            parent = os.open(self._root.parent, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            return False
        try:
            fcntl.flock(parent, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return self._launch(requested)
        except OSError:
            return False
        finally:
            os.close(parent)

    def _launch(self, requested):
        # A replacement home can overlap its predecessor during an upgrade.
        # Keep the throttle with the desk, outside the host's private files.
        try:
            self._stamp.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self._stamp, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "r+b") as stamp:
                fcntl.flock(stamp, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if self._stopped or (not requested and ((self._root / "closed").exists()
                                      or _quit_this_session(self._stamp.with_name("phone-quit")))):
                    return False
                stat = os.fstat(fd)
                token = requested.encode() if requested else b"1"
                if (stat.st_size and 0 <= time.time() - stat.st_mtime < 60 and
                        (not requested or requested == "-,-" or stamp.read() == token)):
                    return True
                stamp.seek(0)
                stamp.write(token)
                stamp.truncate()
            args = ["--requested", requested] if requested else ["--automatic"]
            subprocess.run(["/usr/bin/open", "-g", "-j", str(self._app), "--args", *args], timeout=5,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return True  # Only a connection confirms that the host came back.

    def _supervise(self):
        delay = .2
        conn = 0
        initial = True
        recover = False
        try:
            while not self._stopped:
                conn += 1
                quitting = False
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                        sock.settimeout(1)
                        sock.connect(str(self._root / "control.sock"))
                        quitting = self._serve(sock, conn)
                except OSError:
                    pass
                if self._stopped:
                    break
                lost = bool(self._latest[0])
                if lost:
                    delay = .2
                    initial = False
                    recover = not quitting
                self._publish()
                self._drain()
                if self._latest[2] or not self._latest[3] or quitting:
                    recover = False
                # Try the socket again first. A dropped client need not mean the app exited.
                if quitting:
                    self._requested = False
                elif not lost:
                    pending = self._open(initial or recover)
                    recover = recover and pending
                initial = False
                if select.select([self._io], [], [], delay)[0]:
                    if not self._io.recv(65536):
                        break
                    delay = .2
                else:
                    delay = min(5, delay * 2)
        except OSError:
            pass  # the UI closed its end of the socketpair
        finally:
            self._io.close()
