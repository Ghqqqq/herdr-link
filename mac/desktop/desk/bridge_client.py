"""Nonblocking stdio client for the home pane's own v2 worker."""
import atexit
from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import secrets
import select
import socket
import subprocess
import threading
import time


@dataclass
class Ticket:
    state: str = "sending"
    message: str = ""
    id: str | None = None

    def _unsent(self):
        self.message = "操作已过期或连接中断，未发送。"
        self.state = "rejected"

    def _unknown(self):
        if self.state == "sending":
            self.message = "操作结果未确认，请查看会话。"
            self.state = "unknown"


def _start():
    return time.monotonic(), time.time()


def _age(start):
    # mach_absolute_time pauses during sleep. A backward wall adjustment
    # must never extend a ticket.
    return max(time.monotonic() - start[0], time.time() - start[1])


def _line(conn, **data):
    return json.dumps(dict(data, conn=conn), ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def _without_prompts(sessions):
    return [{k: v for k, v in card.items() if k != "prompt"} for card in sessions]


def _wake(sock):
    try:
        sock.send(b".")
    except OSError:
        pass  # already readable, or the other end closed


class BridgeClient:
    """Only the background thread touches the child, its pipes or JSON.

    A stable socketpair wakes select in either direction. The UI picks up
    complete, replacement snapshots, even if the worker has restarted.
    """

    def __init__(self, bridge: Path | None = None, state: Path | None = None):
        self._env = os.environ.copy()
        self._bridge = bridge or self._env.get("HERDR_DESK_BRIDGE")
        root = state or self._env.get("HERDR_DESK_STATE") or Path.home() / ".config/herdr/desk-state"
        self._env["HERDR_LINK_STATE"] = str(Path(root).expanduser())
        self._env["HERDR_LINK_HOME_PANE"] = self._env.get("HERDR_PANE_ID", "")
        self.online = False
        self._live = False
        self.sessions: list[dict] = []
        self.usage: list[dict] = []
        self._view = (None, [], None)
        self._latest = (0, [], [], self._view)
        self._notified = False
        self._conn = 0
        self._wanted = None
        self._commands = queue.Queue(maxsize=128)
        self._pending = {}
        self._recover = {}
        self._closed = False
        self._proc = None
        self._ui, self._io = socket.socketpair()
        for sock in (self._ui, self._io):
            sock.setblocking(False)
        self._thread = threading.Thread(target=self._supervise, name="desk-bridge", daemon=True)
        atexit.register(self._end_home)
        self._thread.start()

    def fileno(self) -> int:
        return self._ui.fileno()

    def pump(self) -> bool:
        if not self._notified:
            return False
        try:
            if not self._ui.recv(1):
                return False
        except OSError:
            return False
        # The supervisor coalesces updates until this point. A concurrent
        # publication after the reset sends another wakeup.
        self._notified = False
        self._conn, self.sessions, self.usage, self._view = self._latest
        self.online = bool(self._conn)
        return True

    def watch(self, tid: str | None):
        if tid != self._wanted and not self._closed:
            self._wanted = tid
            _wake(self._ui)

    def crew(self, tid: str) -> dict | None:
        return self._view[2] if tid == self._wanted == self._view[0] else None

    def items(self, tid: str) -> list[dict]:
        return self._view[1] if tid == self._wanted == self._view[0] else []

    def _action(self, kind, /, **data):
        if not self.online or self._closed:
            return Ticket("rejected", "连接已断开。")
        ticket = Ticket()
        msg = dict(type=kind, nonce=secrets.token_urlsafe(16),
                   **{k: v for k, v in data.items() if v is not None})
        try:
            self._commands.put_nowait((self._conn, msg, ticket, _start()))
        except queue.Full:
            return Ticket("rejected", "会话正忙，请稍后再试。")
        _wake(self._ui)
        return ticket

    def answer(self, tid, prompt, option=None, text=None, options=None) -> Ticket:
        return self._action("answer", id=tid, prompt=prompt.get("id"), fp=prompt.get("fp"),
                            option=option, text=text, options=options)

    def stop(self, tid) -> Ticket:
        seen = next((card.get("stateAt") for card in self.sessions if card["id"] == tid), None)
        return self._action("stop", id=tid, turnAt=seen)

    def launch(self, kind, ref=None, text=None, access="full") -> Ticket:
        if kind != "shell" and access not in ("full", "ask"):
            return Ticket("rejected", "操作无效，请检查内容后重试。")
        return self._action("launch", kind=kind, ref=ref, text=text, access=access)

    def rename(self, tid, title) -> Ticket:
        return self._action("rename", id=tid, title=title)

    def close(self):
        if not self._closed:
            self._closed = True
            self.online = False
            self._ui.close()  # wakes the supervisor, including during backoff

    def _end_home(self):
        # Normal interpreter exit can otherwise strand a suspended child.
        # Only shutdown waits for the reaper, never the UI's close() call.
        self.close()
        self._thread.join(2)

    def _notify(self):
        if not self._notified:
            self._notified = True
            _wake(self._io)

    def _publish(self, conn):
        self._latest = (conn if self._live else 0, self._sessions, self._usage,
                        (self._watch, self._items, self._crew))
        self._notify()

    def _reset(self, tid=None):
        self._watch = tid
        self._items = []
        self._crew = self._gen = None
        self._missing = False

    def _receive(self, conn, msg):
        if msg.get("conn") != conn:
            return
        kind = msg["type"]
        if kind == "inbox":
            self._live = not msg.get("stale", False)
            if not self._live:
                self._sessions = _without_prompts(msg["sessions"] or self._sessions)
                self._usage = msg["usage"] or self._usage
                self._publish(conn)
                return
            old = next((c.get("key") for c in self._sessions if c["id"] == self._watch), None)
            self._sessions, self._usage = msg["sessions"], msg["usage"]
            new = next((c.get("key") for c in self._sessions if c["id"] == self._watch), None)
            if old and old != new:
                # A replacement may have sent its snapshot and crew before
                # this rate-limited inbox. Ask for a fresh pair in either order.
                self._reset()
            # A launch result can arrive before Herdr publishes a session
            # reference. Reopen only the read when its card becomes ready.
            if self._missing and any(c["id"] == self._watch and c["feed"] == "ready"
                                     for c in self._sessions):
                self._reset()
        elif kind in ("result", "error"):
            key = msg.get("nonce")
            entry = self._pending.get(key)
            if not entry:
                return
            ticket, _, draft = entry
            if kind == "error" and msg.get("code") == "busy" and key in self._recover:
                self._retry_at = _start()
                return
            status = msg.get("status", "rejected")
            if status == "pending":
                if draft and msg.get("created") and msg.get("id"):
                    ticket.id = msg["id"]
                    self._publish(conn)
                return
            if key in self._recover:
                del self._recover[key]
                if status == "rejected" and msg.get("code") == "gone":
                    status = "unknown"
            ticket.message = msg.get("message", "")
            ticket.id = msg.get("id", ticket.id)
            ticket.state = "done" if status == "delivered" else status
            del self._pending[key]
        elif kind == "welcome":
            pass
        elif not self._watch or msg.get("id") != self._watch:
            return
        elif kind == "crew":
            self._crew = msg
        elif kind == "feed.none":
            self._reset(self._watch)
            self._missing = True
        elif kind == "feed.snapshot":
            if self._gen != msg["gen"]:
                self._crew = None
            self._gen = msg["gen"]
            self._items = msg["items"][-60:]
        elif kind == "feed.delta" and msg["gen"] == self._gen:
            items = {i["id"]: i for i in self._items}
            items.update((i["id"], i) for i in msg["items"])
            self._items = list(items.values())[-60:]
        else:
            return
        self._publish(conn)

    def _flush_commands(self, conn, output):
        while True:
            try:
                source, msg, ticket, start = self._commands.get_nowait()
            except queue.Empty:
                break
            if output is None or not self._live or source != conn or _age(start) >= 15:
                ticket._unsent()
                self._notify()
                continue
            try:
                raw = _line(conn, **msg)
                if (len(raw) > 100 * 1024 or sum(len(row[0]) for row in output) > 512 * 1024
                        or len(output) + len(self._pending) >= 256):
                    raise ValueError
            except (ValueError, TypeError):
                ticket.message = "内容无效或队列已满。"
                ticket.state = "rejected"
                self._notify()
                continue
            draft = msg["type"] == "launch" and "text" in msg
            output.append((raw, msg["nonce"], (ticket, start, draft)))

    def _serve(self, proc, conn):
        os.set_blocking(proc.stdout.fileno(), False)
        os.set_blocking(proc.stdin.fileno(), False)
        self._output = output = deque()

        def enqueue(kind, **fields):
            output.append((_line(conn, type=kind, **fields), None, None))

        enqueue("conn.open", resumed=False, route="direct", rtt=0)
        enqueue("hello", client="mac-home")
        if self._recover:
            self._pending.update(self._recover)
            enqueue("outcome", nonces=list(self._recover))
        self._retry_at = None
        incoming = bytearray()
        last = _start()
        pinged = False
        offset = 0
        while not self._closed:
            if _age(last) >= 25:
                break
            if not pinged and _age(last) >= 10:
                enqueue("ping", t=time.monotonic_ns())
                pinged = True
            if self._retry_at and _age(self._retry_at) >= .5 and self._recover:
                self._retry_at = None
                enqueue("outcome", nonces=list(self._recover))
            wanted = self._wanted
            if wanted != self._watch:
                if wanted:
                    enqueue("feed.open", id=wanted, limit=60)
                elif self._watch and not self._missing:
                    enqueue("feed.close", id=self._watch)
                self._reset(wanted)
            self._flush_commands(conn, output)
            # select uses elapsed time, while a sleep or a wall-clock jump
            # can expire tickets and the heartbeat without a socket wake.
            delay = min(.3, (25 if pinged else 10) - _age(last))
            if self._retry_at and self._recover:
                delay = min(delay, .5 - _age(self._retry_at))
            # Commands behind a blocked control line expire independently.
            # Only the head can have a partially written prefix.
            for row in list(output)[1:]:
                entry = row[2]
                if entry and (not self._live or _age(entry[1]) >= 15):
                    output.remove(row)
                    entry[0]._unsent()
                    self._notify()
                elif entry:
                    delay = min(delay, 15 - _age(entry[1]))
            if output and output[0][2]:
                delay = min(delay, 15 - _age(output[0][2][1]))
            for key, (ticket, start, draft) in list(self._pending.items()):
                if start and _age(start) >= 15:
                    ticket._unknown()
                    if draft:
                        self._pending[key] = ticket, None, True
                    else:
                        del self._pending[key]
                    self._notify()
                elif start:
                    delay = min(delay, 15 - _age(start))
            ready, writable, _ = select.select([self._io, proc.stdout], [proc.stdin] if output else [], [], max(0, delay))
            if self._io in ready and not self._io.recv(65536):
                break
            if _age(last) >= 25:
                break
            if output:
                raw, key, entry = output[0]
                if entry and (not self._live or _age(entry[1]) >= 15):
                    entry[0]._unsent()
                    output.popleft()
                    self._notify()
                    # Only newline commits a command. Never append another
                    # line to an incomplete prefix after expiry.
                    if offset:
                        return
                    continue
                if writable:
                    offset += os.write(proc.stdin.fileno(), raw[offset:])
                    if offset == len(raw):
                        output.popleft()
                        if entry:
                            self._pending[key] = entry
                        offset = 0
            if proc.stdout in ready:
                chunk = os.read(proc.stdout.fileno(), 128 * 1024)
                if not chunk:
                    break
                incoming.extend(chunk)
                while (end := incoming.find(b"\n")) >= 0:
                    msg = json.loads(incoming[:end])
                    if msg.get("conn") == conn:
                        last, pinged = _start(), False
                        self._receive(conn, msg)
                    del incoming[:end+1]
                if len(incoming) > 2 * 1024 * 1024:
                    break
        if self._closed and not output:
            os.write(proc.stdin.fileno(), _line(conn, type="conn.close"))

    def _disconnect(self):
        self._live = False
        self._sessions = _without_prompts(self._sessions)
        self._reset()
        for key, entry in self._pending.items():
            ticket, _, draft = entry
            ticket._unknown()
            if draft and not self._closed:
                self._recover[key] = entry
        self._pending.clear()
        for _, _, entry in getattr(self, "_output", ()):
            if entry:
                entry[0]._unsent()
        self._output = ()
        self._flush_commands(0, None)
        self._publish(0)
        proc = self._proc
        if proc is not None:
            proc.stdin.close()
            proc.stdout.close()
            try:
                proc.wait(.8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            self._proc = None

    def _supervise(self):
        bridge = Path(self._bridge).expanduser() if self._bridge else Path(__file__).parent / "bridge"
        if not self._bridge and not (bridge / "worker.py").is_file():
            bridge = Path.home() / "Applications/Herdr Link.app/Contents/Resources/Bridge"
        starts = deque()
        conn = 0
        self._sessions, self._usage = [], []
        self._reset()
        while not self._closed:
            while starts and _age(starts[0]) >= 60:
                starts.popleft()
            # At most one initial start and three restarts per minute.
            # An absent bridge cannot serve. Starting Python with a missing
            # script briefly creates a foreign foreground process during
            # dashboard readiness checks. Wait without consuming a restart.
            if (len(starts) >= 4 or (starts and _age(starts[-1]) < .4)
                    or not (bridge / "worker.py").is_file()):
                if select.select([self._io], [], [], .2)[0]:
                    self._io.recv(65536)
                    self._flush_commands(0, None)
                continue
            starts.append(_start())
            conn += 1
            try:
                self._proc = subprocess.Popen(
                    ["/opt/homebrew/bin/python3", "-I", "-B", str(Path(__file__).with_name("desktop_bridge.py")),
                     str(bridge / "worker.py")],
                    env=self._env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=0)
                self._serve(self._proc, conn)
            except (OSError, ValueError, KeyError, TypeError):
                pass
            finally:
                self._disconnect()
        self._io.close()
        atexit.unregister(self._end_home)
