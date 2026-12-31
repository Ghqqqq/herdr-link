"""A second client of the local Codex app-server. No daemon or thread is started here.

Build Targets on the snapshot worker with pane_target(pane, process_info).
On the loop, use 'async with CodexServer(changed) as server', update all targets
together and take a backend from server.backends once, before an action.
"""
import asyncio
import base64
from collections import Counter
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import struct
import subprocess
import tempfile
import threading
import time
from unicodedata import normalize

from backend import ABILITIES, Answer, Option, Question, Queued, Request, Target, Uncertain, before_write
import codex_host
import codex_sessions
from codex_sessions import caption
import trouble
from wire import NONCE, Reject, WaitTurn, encode, require

LIMIT = 8 << 20
TIMEOUT = 5
SEND_TIMEOUT = 6
BUSY_RETRY = (.1, .25, .5, 1, 2)
PING = 15
POLL = 3
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def socket_path():
    override = os.getenv("HERDR_LINK_CODEX_SERVER")
    home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    return override or str(home / "app-server-control/app-server-control.sock")


def _started(pid):
    # pane.process_info has the pid, but no birth time. Off the event loop.
    try:
        line = subprocess.check_output(
            ["/bin/ps", "-p", str(pid), "-o", "lstart="], env={"LC_ALL": "C"},
            text=True, stderr=subprocess.DEVNULL, timeout=1)
        return time.mktime(time.strptime(line.strip(), "%a %b %d %H:%M:%S %Y"))
    except (OSError, ValueError, OverflowError, subprocess.SubprocessError):
        return None


def _codex(argv):
    if not argv or not all(isinstance(a, str) for a in argv):
        return False
    at = 1 if Path(argv[0]).name in ("node", "bun") else 0
    return len(argv) > at and Path(argv[at]).name.removesuffix(".js") == "codex"


def _explicit(target, *, known=False):
    """None permits inference. An empty string rules out this target entirely."""
    argv = target.argv
    if argv and (not _codex(argv) or "--no-daemon" in argv):
        return ""
    if (not any(a == "--remote" or a.startswith("--remote=") for a in argv)
            and any(a.partition("=")[0] in ("--profile", "-p", "--cloud", "--config", "-c",
                                            "--strict-config", "--dangerously-bypass-hook-trust") for a in argv)):
        return ""  # these launches can use an embedded server
    sid = target.session_id
    for i, arg in enumerate(argv):
        after = argv[i+1] if i + 1 < len(argv) else ""
        if arg == "--remote" or arg.startswith("--remote="):
            addr = after if arg == "--remote" else arg.split("=", 1)[1]
            if addr not in ("unix://", "unix://" + socket_path()) and not codex_host.private(addr):
                return ""
        if arg == "resume":
            if UUID.fullmatch(after):
                if sid and sid != after and not known:
                    return ""
                sid = sid or after
    return sid


def _address(target):
    """The socket of the server this terminal is a client of."""
    # An old resume argument can disagree with a live id after /resume.
    # Contacting the socket alone gives no authority to bind that id.
    if not (target.argv or target.session_id) or _explicit(target, known=True) == "":
        return None
    for i, arg in enumerate(target.argv):
        after = target.argv[i+1] if i + 1 < len(target.argv) else ""
        addr = after if arg == "--remote" else arg.split("=", 1)[1] if arg.startswith("--remote=") else ""
        if path := codex_host.private(addr):
            return path
    return socket_path()


def pane_target(pane, process_info):
    """Call with fresh process info, before codex_sessions.repair if possible."""
    group = process_info.get("foreground_process_group_id")
    if (pane.get("kind") != "codex" or type(group) is not int or group <= 1
            or group == process_info.get("shell_pid") or pane.get("launch_pending")
            or pane.get("foreground_process_group_id") not in (None, group)
            or process_info.get("pane_id", pane["pane_id"]) != pane["pane_id"]):
        return None
    procs = [p for p in process_info.get("foreground_processes") or () if _codex(p.get("argv"))]
    if len(procs) != 1:
        return None
    proc, = procs
    pid = proc.get("pid")
    if type(pid) is not int or pid <= 1:
        return None
    # A repaired id, and even the project folder paired with it, can be
    # inferred from a screen. Neither is evidence for a server write.
    # Herdr's snapshot wrapper also caches argv for display. A new foreground
    # process must supply the id again in its own argv.
    ref = None if pane.get("codex_watch") or pane.get("argv_session") else pane.get("agent_session")
    sid = None
    if ref:
        if (not isinstance(ref, dict) or ref.get("kind") != "id" or ref.get("agent", "codex") != "codex"
                or ref.get("source", "herdr:codex") != "herdr:codex" or not isinstance(ref.get("value"), str)):
            return None
        sid = ref["value"]
    target = Target(pane["terminal_id"], pane["pane_id"], "codex", pane.get("agent_name"),
                    proc.get("cwd") or pane.get("foreground_cwd") or pane.get("cwd") or "",
                    pane.get("terminal_title_stripped") or pane.get("terminal_title") or "",
                    sid, pid, group, tuple(proc["argv"]), _started(pid), pane.get("agent_status") or "")
    sid = _explicit(target)
    return replace(target, session_id=sid) if sid != "" else None


def _binding(target):
    return _process(target) + (target.session_id,)


def _process(target):
    return target.terminal_id, target.pane_id, target.pid, target.group, target.argv, target.started_at


def _live(target):
    # Reconnect only for the same still-running client. The title and thread
    # must be proved separately against the new connection's inventory.
    try:
        return (target.pid and target.group and target.started_at and _codex(target.argv)
                and os.getpgid(target.pid) == target.group and _started(target.pid) == int(target.started_at)
                and tuple(codex_host._argv(target.pid) or ()) == target.argv)
    except (OSError, ValueError, OverflowError):
        return False


def _editor(target):
    import herdr
    import prompts
    try:
        pane = herdr.resolve(target.terminal_id)
        if (pane["kind"] != "codex" or pane["pane_id"] != target.pane_id
                or pane.get("foreground_process_group_id") != target.group
                or pane.get("agent_status") not in ("done", "idle")
                or caption(pane.get("terminal_title_stripped") or pane.get("terminal_title")) != _caption(target)):
            return False
        view = herdr.screen(pane)
        return (not view.codex_side and prompts.clear("codex", view)
                and prompts.composer("codex", view) is not None)
    except (Reject, OSError, KeyError, ValueError):
        return False


def _still_shown(target, sid, *, fresh=False):
    # A retry may precede the next snapshot, even after a change of focus.
    import herdr
    try:
        if fresh:
            info = herdr.process(dict(pane_id=target.pane_id))
            procs = [p for p in info.get("foreground_processes") or () if _codex(p.get("argv"))]
            if (len(procs) != 1 or procs[0].get("pid") != target.pid or tuple(procs[0]["argv"]) != target.argv
                    or procs[0].get("cwd") and not _local(target, procs[0])
                    or target.started_at is None or (procs[0].get("started_at") or _started(target.pid)) != target.started_at):
                return False
        pane = herdr.resolve(target.terminal_id)
        ref = herdr.session_ref(pane)
        if fresh:
            cwd = pane.get("foreground_cwd") or pane.get("cwd") or ""
            if (not ref or not _local(target, dict(cwd=cwd)) or pane.get("codex_competing")
                    or pane.get("foreground_process_group_id") not in (None, target.group)):
                return False
        return (pane["kind"] == "codex" and pane["pane_id"] == target.pane_id
                and not (pane.get("codex_moving") or pane.get("launch_pending") or pane.get("unsupported"))
                and (not ref or ref["kind"] == "id" and ref["value"] == sid)
                and caption(pane.get("terminal_title_stripped") or pane.get("terminal_title")) == _caption(target)
                and (herdr.foreground(pane, info) if fresh else herdr.foreground(pane)) == target.group)
    except (Reject, OSError, KeyError, ValueError, herdr.ApiError):
        return False


def _caption(target):
    return caption(target.title)


def _lookup(target):
    return _binding(target) + (_caption(target), target.cwd)


def _clipped(target):
    title = _caption(target)
    name, _, folder = title.rpartition(" | ")
    return "…" in title or name.endswith("...") or folder.endswith("...")


def _folder_match(target, thread):
    folder = _caption(target).rpartition(" | ")[2]
    cwd = thread.get("cwd") or ""
    return codex_sessions.folder_match(cwd, folder)


def _folder(target, thread):
    return _folder_match(target, thread) is True


def _named(target, thread):
    """The window says which conversation it shows. Only that makes it safe to
    write around the terminal: after /new or /resume it says something else."""
    name = " ".join(_caption(target).rpartition(" | ")[0].split())
    if not name:
        return False
    clipped = re.fullmatch(r"(.{16,}?)\s*(?:…|\.\.\.)", name)
    # The first message stands in only as long as there is no name.
    text = " ".join(normalize("NFC", thread.get("name") or thread.get("preview") or "").split())
    return (name == text or bool(clipped) and text.startswith(clipped[1])) and _folder(target, thread)


def _competes(target, thread):
    if _named(target, thread):
        return True
    if not thread.get("name") and (text := thread.get("preview")):
        return _named(target, dict(thread, preview=codex_sessions.plain_preview(text)))
    if not thread.get("name") and (_user_thread(thread) or _child(thread)):
        return _folder(target, thread)  # a future rollout path can precede the first preview
    return False


def _local(target, thread):
    cwd = normalize("NFC", os.path.normpath(target.cwd))
    return (os.path.isabs(cwd) and _folder(target, thread)
            and cwd == normalize("NFC", os.path.normpath(thread.get("cwd") or "")))


def _age(target, thread):
    """Seconds from the start of the process to that of the conversation."""
    start, created = target.started_at, thread.get("createdAt")
    if type(start) in (int, float) and type(created) in (int, float) and start > 0:
        return created - start


def _fits(target, thread):
    age = _age(target, thread)
    return _named(target, thread) and _local(target, thread) and age is not None and -1 <= age <= 10


def _child(thread):
    source = thread.get("source")
    return (thread.get("parentThreadId") or thread.get("attachedToThreadId") or thread.get("agentNickname")
            or thread.get("threadSource") == "subagent"
            or isinstance(source, dict) and ("subAgent" in source or "subagent" in source))


def _user_thread(thread):
    return (not thread.get("ephemeral") and not _child(thread)
            and thread.get("source") in (None, "cli", "appServer", "vscode")
            and thread.get("threadSource") in (None, "user")
            and thread.get("canAcceptDirectInput") is not False
            and thread.get("status", {}).get("type") in ("idle", "active"))


def _contested(tid, sid, thread, targets, known=()):
    """Only an independent id can outrank a guess. Resume arguments go stale."""
    own = targets[tid].session_id == sid
    for other, target in targets.items():
        if other != tid:
            claim = _explicit(target)
            if (claim == sid and _named(target, thread)
                    or not own and (claim is None and _fits(target, thread)
                                    or other in known and _named(target, thread) and _local(target, thread))):
                return True
    return False


def _match(targets, metadata, bound=None, known=(), only=None):
    """bound: still the conversation it was, by its unchanged title or a rename.
    known: a terminal of this very server, so what it shows is in the inventory.
    only: the one conversation of a server that has a single terminal."""
    bound = bound or {}
    result = {}
    for tid, target in targets.items():
        own = _explicit(target, known=tid in known)
        if own == "" or own in metadata and _child(metadata[own]):
            continue
        if only:
            choices = [only]
        else:
            # Everything the title could mean. Two of the same name are never
            # told apart here, not even by what was bound before: /resume can
            # go from one to the other without another title.
            # A new name is known here before the title has it.
            choices = [sid for sid, thread in metadata.items() if _competes(target, thread)
                       or sid == bound.get(tid) and _folder(target, thread)]
        if len(choices) != 1:
            continue
        sid, = choices
        if _explicit(target) == "" and sid != own:
            continue
        thread = metadata[sid]
        if "fork" in target.argv and tid not in known and not own:
            # The argument names the source. A fresh source can itself fit
            # the process birth interval before the fork has been loaded.
            if not thread.get("forkedFromId") or sid in target.argv:
                continue
        if (_user_thread(thread) and thread.get("path") and (sid in (bound.get(tid), only) or _named(target, thread))
                and (sid in (own, bound.get(tid), only)
                or (tid in known or "resume" in target.argv and not own) and _local(target, thread)
                or _fits(target, thread))
                and not _contested(tid, sid, thread, targets, known)):
            result[tid] = sid
    # In particular, two clients can both have old, now stale resume ids.
    counts = Counter(result.values())
    return {tid: sid for tid, sid in result.items() if counts[sid] == 1}


# RFC 6455. No extensions. A complete masked frame is enqueued by one
# writer.write on the loop, with no yield between the final guard and write.
async def _upgrade(reader, writer):
    key = base64.b64encode(os.urandom(16))
    writer.write(b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                 b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: "
                 + key + b"\r\n\r\n")
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    status, *lines = head[:-4].split(b"\r\n")
    if status.split()[:2] != [b"HTTP/1.1", b"101"]:
        raise ValueError()
    headers = {}
    for line in lines:
        name, value = line.split(b":", 1)
        name = name.lower()
        if name in headers:
            raise ValueError()
        headers[name] = value.strip()
    if (headers.get(b"upgrade", b"").lower() != b"websocket"
            or b"upgrade" not in [v.strip().lower() for v in headers.get(b"connection", b"").split(b",")]
            or headers.get(b"sec-websocket-accept") != base64.b64encode(hashlib.sha1(key + GUID).digest())
            or b"sec-websocket-extensions" in headers or b"sec-websocket-protocol" in headers):
        raise ValueError()


def _frame(data, opcode=1):
    n = len(data)
    require(n <= LIMIT, "too_long")
    size = (bytes([128 | n]) if n < 126 else b"\xfe" + struct.pack("!H", n) if n < 65536
            else b"\xff" + struct.pack("!Q", n))
    mask = os.urandom(4)
    payload = bytearray(data)
    for i, key in enumerate(mask):
        payload[i::4] = payload[i::4].translate(bytes(b ^ key for b in range(256)))
    return bytes([128 | opcode]) + size + mask + payload


def _id(value):
    if type(value) not in (str, int) or value == "":
        raise ValueError()
    return value


def _string(value):
    if not isinstance(value, str) or not value:
        raise ValueError()
    return value


class _Refusal(Reject):
    """Only a reply from the server can authorize another submission."""
    def __init__(self, error):
        self.code = error["code"]
        self.message = error.get("message")
        self.data = error.get("data") if isinstance(error.get("data"), dict) else {}
        busy = self.code == -32001 or self.code == -32600 and (
            self.data.get("reason") == "serverShuttingDown"
            or self.message == "Workspace change in progress; retry when it completes")
        super().__init__("busy" if busy else "unavailable")

    def steer(self, expected):
        if self.code != -32600 or not expected:
            return
        info = self.data.get("codexErrorInfo")
        kind = info.get("activeTurnNotSteerable") if isinstance(info, dict) else None
        if isinstance(kind, dict) and kind.get("turnKind") in ("compact", "review"):
            return "queue", expected
        if self.message == "no active turn to steer":
            return "retry", None
        if isinstance(self.message, str):
            match = re.fullmatch(r"expected active turn id `([^`]+)` but found `([^`]+)`", self.message)
            if match and match[1] == expected and match[2] != expected:
                return "retry", match[2]


class _Connection:
    """Everything with a wire id dies with this connection, including pending writes."""
    def __init__(self, reader, writer, notify):
        self.reader = reader
        self.writer = writer
        self.notify = notify
        self.pending = {}
        self.unsupported = set()
        self.serial = 0
        self.pong = asyncio.Event()
        self.ping = None

    def close(self):
        self.writer.close()
        for future in self.pending.values():
            if not future.done():
                future.set_result(None)

    async def heartbeat(self):
        while True:
            await asyncio.sleep(PING)
            self.pong.clear()
            self.ping = os.urandom(8)
            self.writer.write(_frame(self.ping, 9))
            async with asyncio.timeout(TIMEOUT):
                await self.writer.drain()
                await self.pong.wait()

    async def listen(self):
        try:
            data = None
            while True:
                flags, n = await self.reader.readexactly(2)
                opcode = flags & 15
                if flags & 112 or n & 128 or opcode not in (0, 1, 8, 9, 10):
                    raise ValueError()
                if opcode >= 8 and (n > 125 or not flags & 128):
                    raise ValueError()
                if n in (126, 127):
                    long = n == 127
                    n = int.from_bytes(await self.reader.readexactly(8 if long else 2))
                    if n < (65536 if long else 126):
                        raise ValueError()
                if n > LIMIT or (opcode < 8 and data is not None and len(data) + n > LIMIT):
                    raise ValueError()
                payload = await self.reader.readexactly(n)
                if opcode == 8:
                    raise EOFError()
                if opcode == 9:
                    self.writer.write(_frame(payload, 10))
                    async with asyncio.timeout(TIMEOUT):
                        await self.writer.drain()
                    continue
                if opcode == 10:
                    if payload == self.ping:
                        self.pong.set()
                    continue
                if (opcode == 1) != (data is None):
                    raise ValueError()
                if data is None:
                    data = bytearray()
                data.extend(payload)
                if flags & 128:
                    message = json.loads(data.decode())
                    data = None
                    if not isinstance(message, dict):
                        raise ValueError()
                    if "method" in message:
                        self.notify(_string(message["method"]), message)
                    else:
                        key = _id(message["id"])
                        if ("result" in message) == ("error" in message):
                            raise ValueError()
                        future = self.pending.get(key)
                        if future and not future.done():
                            future.set_result(message)
        finally:
            self.close()

    async def exchange(self, message, future, *, effect):
        frame = _frame(encode(message))
        require(not self.writer.is_closing(), "offline")
        if effect and (check := before_write.get()):
            check()
        try:
            self.writer.write(frame)
            async with asyncio.timeout(TIMEOUT):
                await self.writer.drain()
                response = await future
                if response is None:
                    raise EOFError()
        except (Exception, asyncio.CancelledError):
            self.close()
            if effect:
                raise Uncertain() from None
            raise
        if "error" in response:
            # A method/parameter rejection confirms that Codex refused
            # the operation. An internal failure may follow an effect.
            error = response["error"]
            if isinstance(error, dict) and error.get("code") == -32601 and "method" in message:
                self.unsupported.add(message["method"])
            if isinstance(error, dict) and error.get("code") in (-32600, -32601, -32602, -32001):
                raise _Refusal(error)
            if not effect:
                raise Reject("unavailable")
            self.close()
            raise Uncertain()
        result = response.get("result")
        if not isinstance(result, dict):
            self.close()
            if effect:
                raise Uncertain()
            raise ValueError()
        return result

    async def rpc(self, method, params, *, effect=False):
        self.serial += 1
        key = "link-" + str(self.serial)
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            return await self.exchange(dict(id=key, method=method, params=params), future, effect=effect)
        finally:
            del self.pending[key]

    async def initialize(self, compatible):
        result = await self.rpc("initialize", dict(clientInfo=dict(name="herdr-link", version="1"),
                                                  capabilities=dict(experimentalApi=True,
                                                                    requiredHumanApproval=True)))
        if not await compatible(result.get("userAgent")):
            raise ValueError()
        self.writer.write(_frame(encode(dict(method="initialized"))))


COMMAND = "item/commandExecution/requestApproval"
FILE = "item/fileChange/requestApproval"
PERMISSIONS = "item/permissions/requestApproval"
INPUT = "item/tool/requestUserInput"
MCP = "mcpServer/elicitation/request"
ASYNC = "request_user_input_async"
CUT = "Diff truncated at a line boundary (32 KiB limit).\n\n"
REQUESTS = {INPUT, COMMAND, FILE, PERMISSIONS, MCP, "applyPatchApproval", "execCommandApproval"}
# Only these notifications affect a subscription. In particular, don't
# accumulate text/output deltas while a resume is waiting on a history page.
EVENTS = {
    "thread/status/changed", "thread/name/updated", "thread/queue/changed", "thread/closed", "thread/reverted",
    "thread/deleted", "thread/archived", "turn/started", "turn/completed",
    "item/started", "item/completed", "item/fileChange/patchUpdated", "serverRequest/resolved",
}
WRITES = frozenset({"send", "files", "answer", "stop", "engine"})
CALLS = {
    "initialize", "thread/loaded/list", "thread/read", "thread/resume", "thread/unsubscribe",
    "thread/turns/list", "thread/queue/list", "thread/queue/add", "thread/queue/delete",
    "thread/settings/update", "turn/start", "turn/steer", "turn/interrupt",
}
# Generated with codex-cli 0.180.0 and --experimental. See CODEX_SERVER.md.
SCHEMA_DIGEST = "badc82a27923cc8f415408a25647265253187914615852bb1362d9f5248dbc04"
METHOD_DIGESTS = {
    "applyPatchApproval": "4b60feb8dabda43b146a9376e2d241893c558fe158706f96378a404d11c710c8",
    "execCommandApproval": "422b5175cba5ffe663de3dc239550eded4ce28a66ab90c32306f8d68c7751c50",
    "initialize": "e377cb844d52a355fcb42ed2d9319a994b03734d6737ba80262aa5a0a958565b",
    "initialized": "6096548b14c1c4e8ccc71813aa2ac1ec9fa97347cbc2a4c0edf95ec533259113",
    "item/commandExecution/requestApproval": "1aab71c88d30ea7890b491ac633e447a3bc6b091c1db9211e89ff74af39d6998",
    "item/completed": "629b9a5025909fb2ec2c1724bf2f1430d31486400fedae5a59d4fe07217a18a0",
    "item/fileChange/patchUpdated": "2373399ddce90741728ab284a26d49069c85df0039a74f2d34aa98227eda1fef",
    "item/fileChange/requestApproval": "07081b63c0f78dce9bbc95e53af58081025e8d74e11a115e13e7aa81fd83dd8f",
    "item/permissions/requestApproval": "523a413f7b4138f41b85693ce5c8fe63b0b0826bac9a93dbbf523333caaf54a9",
    "item/started": "76c4de766c8d1c6273fd39d158fc73726366dd89ecfffb37806cf28ccde31d85",
    "item/tool/requestUserInput": "18a5cefe64e2f3b2f0f80a6549dc8f6f5364dd8c0820237fa8cd02015f47cc2a",
    "mcpServer/elicitation/request": "4970b11854849dbef4f1028e769ce234a47ff9d6e16260d0795a782587a8dfdf",
    "serverRequest/resolved": "b2ee1f113f2c7c26ef4c02e6b44e77b8e647b9b4c1bdfd080ca2fa7766249b83",
    "thread/archived": "f5a5df525b482446ac814fe8cd384b5d0473204590d8fd3eae14027f35a0c72a",
    "thread/closed": "7f8980785969d6d91cb73b532885f28e1afad8a4c5f0ba90de7973f63da1dbfb",
    "thread/deleted": "878a8f8c5992ee99a2afde2fb82713c4b83e460899b63b9d1dba023d445603ac",
    "thread/loaded/list": "128cd5cff7fb7b5a20255e691524e0411a95ca07a02bb6f83dbbb2771489a26a",
    "thread/name/updated": "c5fca932d35334c58480fae89169cfa67aa7d3164630125608d31f9df969d433",
    "thread/queue/add": "b824e96558660f90d0a3be288e1a5d6714ae7ea884479816204fe99f4649315d",
    "thread/queue/changed": "2116306b32a4a4382ddcd7273d69ff7512c0f1cbb84ae639b9c18029e8b7063c",
    "thread/queue/delete": "64bafff17a83d46af98fda2b023c036785e58dc8baaa1011b6c4691ab947f404",
    "thread/queue/list": "a81a60410a68fcc424178d1a0e1884e95097092abbca75a74ba5d3fb10c15ce3",
    "thread/read": "22bbdc45f0acf37fe5e9e97bee470ebf365546a34099062fba62b68841a6e305",
    "thread/resume": "727d43c1bac544ffd3c984c266c4f7c2da3bb4054f2e1083f94b4903af7a72fd",
    "thread/reverted": "d874ad76cc38adef239f6d1df08e64111dec479ff0ccf92aeeb093711d625d62",
    "thread/settings/update": "0b8654322e65a75bbeaf458a187b38b973ff34193a3459c5468f851fbad04f8d",
    "thread/started": "0f02d301f976ae15ad46db4bda1abc7c96a6128c668ae243ae08b89c081197b0",
    "thread/status/changed": "9049f044e57993a085f0db656f66ad32bf3f76d3f4a835b410f2543d04c16324",
    "thread/turns/list": "3422fc76281d10e3fe60ad67d6659a5235763cfa5661c647541d619b9315d7b1",
    "thread/unsubscribe": "97dc5282f8fcfdde1180796081c60608b33170b9f98860a5524c4b4fbc712102",
    "turn/completed": "32dcabed81f5d4529c732d957451d9e38b8885a7f4c66c3caf1aaaa0c4b2695b",
    "turn/interrupt": "a419b0f48511de5a448b804abf6b3a705d88726880b0d53fca9363eb20b4927a",
    "turn/start": "28e95826cbe18c32a9e851bfee7216f2e63ab84d28936b10ff83b29b297b252b",
    "turn/started": "49bee890068eb53a5d7d22d2119050191651426b4e25d9768e25f919b5802288",
    "turn/steer": "e3252beeed6aee838a6aad99826aa134f62d23fb8edacc1ae41ecf1c208d2eda"
}
SCHEMA_TIMEOUT = 8
SCHEMA_RETRY = 60
_versions = {}
_issues = {}
_version_lock = threading.Lock()
OPEN = "<send_user_message_question_reply>"
CLOSE = "</send_user_message_question_reply>"


def _method_digests(schema):
    """Digest each selected method with its own params, response and reference graph."""
    roots = {"ClientRequest": CALLS, "ClientNotification": {"initialized"},
             "ServerRequest": REQUESTS, "ServerNotification": EVENTS | {"thread/started"}}
    digests = {}
    for kind, methods in roots.items():
        union = schema["definitions"].get(kind) or {}
        variants = {}
        for variant in union.get("oneOf") or ():
            prop = variant.get("properties") or {}
            for method in (prop.get("method") or {}).get("enum") or ():
                if method in methods and method not in variants:
                    variants[method] = variant
        for method, variant in variants.items():
            pending = {"#/definitions/JSONRPCMessage"}
            selected = {}

            def collect(node):
                if isinstance(node, list):
                    return [collect(item) for item in node]
                if not isinstance(node, dict):
                    return node
                if "$ref" in node:
                    pending.add(node["$ref"])
                return {k: collect(v) for k, v in node.items()
                        if not (k == "description" and isinstance(v, str))}

            if kind.endswith("Request"):
                ref = (variant.get("properties") or {}).get("params", {}).get("$ref", "")
                if ref.endswith("Params"):
                    pending.add(ref.removesuffix("Params") + "Response")
            selected[kind] = collect(variant)
            while pending:
                ref = pending.pop()
                if ref in selected:
                    continue
                if not ref.startswith("#/definitions/"):
                    selected[ref] = {"$invalid": ref}
                    continue
                node = schema
                try:
                    for key in ref[2:].split("/"):
                        node = node[key.replace("~1", "/").replace("~0", "~")]
                except (KeyError, TypeError):
                    selected[ref] = {"$missing": ref}
                    continue
                selected[ref] = collect(node)
            data = json.dumps(selected, sort_keys=True, separators=(",", ":"), allow_nan=False)
            digests[method] = hashlib.sha256(data.encode()).hexdigest()
    return digests


def _changed_methods(schema):
    try:
        current = _method_digests(schema)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return ()
    if METHOD_DIGESTS:
        changed = [m for m, digest in METHOD_DIGESTS.items() if current.get(m) != digest]
    else:
        expected = CALLS | REQUESTS | EVENTS | {"initialized", "thread/started"}
        changed = [m for m in expected if m not in current]
    return tuple(sorted(changed))


def _schema_digest(schema):
    """Select RPC variants by method and follow just their local reference graph."""
    roots = {"ClientRequest": CALLS, "ClientNotification": {"initialized"},
             "ServerRequest": REQUESTS, "ServerNotification": EVENTS | {"thread/started"}}
    pending = {"#/definitions/JSONRPCMessage"}
    selected = {}

    def collect(node):
        if isinstance(node, list):
            return [collect(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            pending.add(node["$ref"])
        # A property named "description" is part of the wire format.
        return {k: collect(v) for k, v in node.items()
                if not (k == "description" and isinstance(v, str))}

    for kind, methods in roots.items():
        union = schema["definitions"][kind]
        variants = {}
        for variant in union["oneOf"]:
            prop = variant["properties"]
            for method in prop["method"]["enum"]:
                if method not in methods:
                    continue
                if method in variants:
                    raise ValueError()
                variants[method] = variant
                if kind.endswith("Request"):
                    # Result types have their own definitions. The request
                    # envelope references only the corresponding params.
                    ref = prop["params"]["$ref"]
                    if not ref.endswith("Params"):
                        raise ValueError()
                    pending.add(ref.removesuffix("Params") + "Response")
        if variants.keys() != methods:
            raise ValueError()
        selected[kind] = collect(dict(union, oneOf=variants))
    while pending:
        ref = pending.pop()
        if ref in selected:
            continue
        if not ref.startswith("#/definitions/"):
            raise ValueError()
        node = schema
        for key in ref[2:].split("/"):
            node = node[key.replace("~1", "/").replace("~0", "~")]
        selected[ref] = collect(node)
    data = json.dumps(selected, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _cli_matches(version):
    """Run on a worker thread. Never use the user's Codex home for schema generation."""
    cli = os.getenv("HERDR_LINK_CODEX") or "/opt/homebrew/bin/codex"
    deadline = time.monotonic() + SCHEMA_TIMEOUT
    stage = "mismatch"
    with tempfile.TemporaryDirectory(prefix="herdr-schema-") as home:
        env = dict(HOME=home, CODEX_HOME=home, PATH=os.defpath + ":/opt/homebrew/bin")

        def run(*args):
            return subprocess.run([cli, *args], cwd=home, env=env, check=True, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=deadline - time.monotonic()).stdout.strip()

        expected = ("codex-cli " + version).encode()
        try:
            if run("--version") != expected:
                _issues[version] = "mismatch", ("--version",)
                return False
            stage = "generate"
            out = Path(home) / "schema"
            run("app-server", "generate-json-schema", "--experimental", "--out", str(out))
            stage = "mismatch"
            if run("--version") != expected:  # an update raced generation
                _issues[version] = "mismatch", ("--version",)
                return False
            stage = "generate"
            with (out / "codex_app_server_protocol.schemas.json").open("rb") as f:
                data = json.load(f)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
            _issues[version] = stage, ("--version",) if stage == "mismatch" else ()
            return False
        try:
            if _schema_digest(data) == SCHEMA_DIGEST:
                _issues.pop(version, None)
                return True
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            pass
        _issues[version] = "schema", _changed_methods(data)
        return False


def _compatible_version(version):
    # A socket can disappear during generation. A second connection waits
    # for the same result, even if its predecessor's await was cancelled.
    with _version_lock:
        supported, retry = _versions.get(version, (False, 0))
        if not supported and time.monotonic() >= retry:
            try:
                supported = _cli_matches(version)
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError,
                    AttributeError, RecursionError):
                _issues.setdefault(version, ("generate", ()))
                supported = False
            if supported:
                _issues.pop(version, None)
            else:
                _issues.setdefault(version, ("schema", ()))
            _versions[version] = supported, time.monotonic() + SCHEMA_RETRY
        return supported


def _json(value):
    return encode(value).decode()


class _TerminalOnly(ValueError):
    """Intentionally left to the terminal (secret or over our own size limits)."""


def _question(q, key, *, asynchronous=False):
    if q.get("isSecret"):
        raise _TerminalOnly()
    options = []
    for n, o in enumerate(q.get("options") or ()):
        label = o if asynchronous else o["label"]
        hint = "" if asynchronous else o.get("description") or ""
        options.append(Option(str(n + 1), _string(label), hint=hint))
    if len({o.label for o in options}) != len(options):
        raise ValueError()
    title = _string(q["title" if asynchronous else "question"])
    multi = q.get("multiSelect", q.get("multi", False))
    if type(multi) is not bool or (asynchronous and multi):
        raise ValueError()
    return Question(key, title, tuple(options), header=q.get("header") or "", multi=multi,
                    free_text=asynchronous or not options or q.get("isOther") is True)


def _choices(questions, item=None):
    # The TUI serializes this *inner JSON string* as questionItemId.
    result = tuple(_question(q, _json([ASYNC, item, n]) if item else _string(q["id"]),
                             asynchronous=bool(item)) for n, q in enumerate(questions))
    if not result or len({q.id for q in result}) != len(result):
        raise ValueError()
    return result


def _command(command):
    # The TUI unwraps Codex's login shell. Codex can mix single and double
    # quotes within one argument. Preserve any operators outside that word.
    if isinstance(command, str):
        if not command.startswith("/bin/") or len(command) > 16384:
            return command
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        try:
            args = list(lexer)
        except ValueError:
            return command
    else:
        args = command
    if len(args) == 3 and args[0] in ("/bin/sh", "/bin/bash", "/bin/zsh") and args[1] in ("-lc", "-c"):
        return args[2]
    return command if isinstance(command, str) else shlex.join(args)


def _decision(value, *, network=False, files=False, permissions=False):
    labels = {
        "accept": ("Yes, proceed", "accept", "y"),
        "acceptForSession": ("Yes, and don't ask again for this command in this session", "accept_more", "a"),
        "decline": ("No, continue without running it", "reject", "d"),
        "cancel": ("No, and tell Codex what to do differently", "reject", "esc"),
    }
    if files:
        labels["acceptForSession"] = ("Yes, and don't ask again for these files", "accept_more", "a")
    elif network:
        labels["accept"] = ("Yes, just this once", "accept", "y")
        labels["acceptForSession"] = ("Yes, and allow this host for this conversation", "accept_more", "a")
    elif permissions:
        labels["acceptForSession"] = ("Yes, and allow these permissions for this session", "accept_more", "a")
    if isinstance(value, str) and value in labels:
        return Option(value, *labels[value])
    if isinstance(value, dict) and set(value) == {"acceptWithExecpolicyAmendment"}:
        args = value["acceptWithExecpolicyAmendment"]["execpolicy_amendment"]
        if isinstance(args, list) and args and all(isinstance(a, str) and a for a in args):
            label = f"Yes, and don't ask again for commands that start with `{_command(args)}`"
            return Option("exec", label, "accept_more", "p")
    if isinstance(value, dict) and set(value) == {"applyNetworkPolicyAmendment"}:
        rule = value["applyNetworkPolicyAmendment"]["network_policy_amendment"]
        _string(rule["host"])
        return {"allow": Option("network", "Yes, and allow this host in the future", "accept_more", "p"),
                "deny": Option("network", "No, and block this host in the future", "neutral", "d")}[rule["action"]]
    raise ValueError()


def _permissions(profile):
    if not isinstance(profile, dict) or profile.keys() - {"network", "fileSystem"}:
        raise ValueError()
    network = profile.get("network") or {}
    fs = profile.get("fileSystem") or {}
    if network.keys() - {"enabled"} or fs.keys() - {"read", "write", "entries", "globScanMaxDepth"}:
        raise ValueError()
    if network.get("enabled") is not None:
        if type(network["enabled"]) is not bool:
            raise ValueError()
        yield "Network access: " + ("enabled" if network["enabled"] else "disabled")
    for access in ("read", "write"):
        if fs.get(access) is not None and not isinstance(fs[access], list):
            raise ValueError()
        for path in fs.get(access) or ():
            yield access.title() + ": " + _string(path)
    for entry in fs.get("entries") or ():
        path = entry["path"]
        if path["type"] == "special":
            special = path["value"]
            label = _string(special.get("path") or special["kind"])
            if special.get("subpath"):
                label += "/" + _string(special["subpath"])
        else:
            label = _string(path[{"path": "path", "glob_pattern": "pattern"}[path["type"]]])
        yield _string(entry["access"]).title() + ": " + label
    if fs.get("globScanMaxDepth") is not None:
        yield f"Glob scan depth: {fs['globScanMaxDepth']}"


def _edits(changes):
    """Both FileUpdateChange and legacy FileChange, in the order Codex supplied."""
    paths = []
    patch = bytearray()
    limit = 32 * 1024
    cut = False
    unknown = False
    for change in changes:
        path = _string(change["path"])
        kind = change.get("kind") or change
        op = kind.get("type", "update")
        target = kind.get("move_path") or path
        paths.append(path)
        if target != path:
            paths.append(_string(target))
        diff = change.get("diff") or change.get("unified_diff") or change.get("content") or ""
        if (not path.strip() or path.strip() == "unavailable" or op not in ("update", "add", "delete")
                or not diff.strip() and target == path and (op == "update" or not ({"diff", "content"} & change.keys()))):
            unknown = True
            continue
        if len(patch) >= limit:
            cut = True
            continue
        if op in ("add", "delete"):
            # Codex gives the complete file for adds and deletes. Count the
            # whole hunk but only format lines that could fit on the phone.
            n = diff.count("\n") + int(bool(diff) and not diff.endswith("\n"))
            lines = diff[:limit + 1].removesuffix("\n").split("\n") if diff else ()
            old, new = (f"1,{n}", "0,0") if op == "delete" else ("0,0", f"1,{n}")
            sign = "-" if op == "delete" else "+"
            diff = f"@@ -{old} +{new} @@\n" + "".join(sign + line + "\n" for line in lines)
        else:
            diff = diff[:limit + 1]
        if not diff.startswith(("--- ", "diff --git ")):
            before = "/dev/null" if op == "add" else path if path.startswith("/") else "a/" + path
            after = "/dev/null" if op == "delete" else target if target.startswith("/") else "b/" + target
            diff = f"--- {before}\n+++ {after}\n" + diff
        data = (diff if diff.endswith("\n") else diff + "\n").encode()
        if len(patch) + len(data) > limit:
            patch.extend(data[:limit - len(patch)])
            del patch[patch.rfind(b"\n") + 1:]
            # Keep collecting paths, but never skip over a truncated hunk.
            limit = len(patch)
            cut = True
        else:
            patch.extend(data)
    # A hunk header by itself says nothing about a line too long to transmit.
    if unknown or cut and not re.search(rb"(?m)^[+-](?![+-]{2} )", patch):
        patch.clear()
    return "\n".join(paths), patch.decode(), cut


def _mcp_fields(p):
    schema = p["requestedSchema"]
    fields = schema["properties"]
    required = schema.get("required", [])
    if (p["mode"] != "form" or p.get("_meta") or schema.get("type") != "object"
            or schema.keys() - {"type", "$schema", "required", "properties"}
            or not isinstance(required, list) or not isinstance(fields, dict)
            or not set(required) <= fields.keys() or not 1 <= len(fields) <= 40):
        raise ValueError()
    note = "\n".join(filter(None, (_string(p["serverName"]), p.get("environmentId"), _string(p["message"]))))
    questions, values = [], {}
    for key, field in fields.items():
        kind = field["type"]
        extra = field.keys() - {"title", "description", "type"}
        rows = []
        if kind == "boolean" and not extra:
            rows = [("是", True), ("否", False)]
        elif kind == "string" and extra == {"oneOf"}:
            rows = [(_string(o["title"]), _string(o["const"])) for o in field["oneOf"]]
        elif kind == "string" and extra in ({"enum"}, {"enum", "enumNames"}):
            names = field.get("enumNames", field["enum"])
            if not isinstance(names, list) or not isinstance(field["enum"], list):
                raise ValueError()
            rows = [(_string(label), _string(value)) for label, value in zip(names, field["enum"], strict=True)]
        elif kind != "string" or extra:
            raise ValueError()
        if extra and not rows or len({value for _, value in rows}) != len(rows):
            raise ValueError()
        options = []
        values[key] = {}
        for i, (label, value) in enumerate(rows, 1):
            hint = value if isinstance(value, str) and value != label else ""
            options.append(Option(str(i), label, hint=hint))
            values[key][str(i)] = value
        if key not in required:
            options.append(Option("skip", "跳过此项"))
        options.extend((Option("decline", "拒绝并继续"), Option("cancel", "取消请求", "reject")))
        title = _string(field.get("title") or key)
        detail = "\n".join(filter(None, (key if title != key else "", field.get("description"))))
        questions.append(Question(_string(key), title, tuple(options), detail, note=note, free_text=not rows))
    return tuple(questions), values


def _mcp_answer(request, values, answers):
    content = {}
    for q, a in zip(request.questions, answers):
        require(a.question_id == q.id and len(a.options) + bool(a.text) == 1)
        if a.text:
            require(q.free_text and a.text.strip())
            content[q.id] = a.text.strip()
        else:
            key, = a.options
            require(any(o.id == key for o in q.options))
            if key in ("cancel", "decline"):
                require(a is answers[-1])
                return dict(action=key)
            if key != "skip":
                content[q.id] = values[q.id][key]
    require(len(answers) == len(request.questions))
    return dict(action="accept", content=content)


def _approval(method, p, edits):
    """Keep each server-proposed value intact. Never manufacture a policy amendment."""
    choices = {}
    options = []
    warnings = []
    environment = p.get("environmentId")
    reason = p.get("reason") or ""
    diff = detail = ""
    command_title = "Would you like to run the following command?"
    edits_title = "Would you like to make the following edits?"
    root = p.get("grantRoot")
    if root:
        warnings.append("Allow writes for the rest of this session: " + _string(root))

    def add(option, result):
        if root and option.role == "accept":
            option = replace(option, role="accept_more")
        key = option.id
        if key in choices:
            key += str(len(options))
            option = replace(option, id=key)
        choices[key] = result
        options.append(option)

    if method in (COMMAND, FILE):
        network = p.get("networkApprovalContext")
        extra = p.get("additionalPermissions")
        if method == COMMAND:
            title = {"command": command_title, "writeStdin": "Would you like to send input to the existing terminal?",
                     "humanCommand": command_title}[p.get("kind", "command")]
            detail = _command(p.get("command") or "")
            if network:
                host = _string(network["host"])
                title = f'Do you want to approve network access to "{host}"?'
                protocol = network.get("protocol")
                warnings.append("Network access: " + (protocol + "://" if protocol else "") + host)
            if extra:
                warnings.extend(_permissions(extra))
            decisions = p.get("availableDecisions")
            if not detail.strip() and not network and isinstance(decisions, list):
                decisions = [d for d in decisions if d in ("decline", "cancel")]
        else:
            title = edits_title
            reason = reason or "Apply proposed file edits"
            detail, diff, *cut = edits
            if any(cut):
                reason = CUT + reason
            # 0.180 has no decision list for files. These are the three
            # FileChangeApprovalDecision variants offered by its terminal.
            decisions = p.get("availableDecisions", ["accept", "acceptForSession", "cancel"])
            if not detail.strip() or not diff.strip():
                decisions = ["cancel"]
        if not isinstance(decisions, list):
            raise ValueError()
        for d in decisions:
            if ((method == FILE and not isinstance(d, str)) or
                    (p.get("kind") == "humanCommand" and d not in ("accept", "decline", "cancel"))):
                raise ValueError()
            option = _decision(d, network=network, files=method == FILE, permissions=extra)
            if option.id == "network":
                host = d["applyNetworkPolicyAmendment"]["network_policy_amendment"]["host"]
                if not network or host != network["host"]:
                    warnings.append("Network policy: " + host)
                    option = replace(option, hint=host)
            add(option, dict(decision=d))
    elif method == PERMISSIONS:
        title = "Would you like to grant these permissions?"
        profile = p["permissions"]
        warnings.extend(_permissions(profile))
        if not warnings:
            raise ValueError()
        labels = {"accept": "Yes, grant these permissions for this turn",
                  "acceptForSession": "Yes, grant these permissions for this session",
                  "decline": "No, continue without permissions"}
        for d in p.get("availableDecisions", ["accept", "strict", "acceptForSession", "decline"]):
            if d == "strict":
                add(Option(d, "Yes, grant for this turn with strict auto review", "neutral", "r"),
                    dict(permissions=profile, scope="turn", strictAutoReview=True))
                continue
            add(replace(_decision(d), label=labels[d]), dict(permissions={} if d == "decline" else profile,
                                                            scope="session" if d == "acceptForSession" else "turn"))
    elif method in ("execCommandApproval", "applyPatchApproval"):
        if method == "execCommandApproval":
            title, detail = command_title, _command(p["command"])
        else:
            title = edits_title
            reason = reason or "Apply proposed file edits"
            detail, diff, cut = _edits(dict(record, path=path) for path, record in p["fileChanges"].items())
            if cut:
                reason = CUT + reason
        if detail.strip() and (method == "execCommandApproval" or diff.strip()):
            add(_decision("accept"), dict(decision="approved"))
        add(_decision("cancel"), dict(decision="abort"))
    elif method == MCP:
        schema = p["requestedSchema"]
        meta = p.get("_meta") or {}
        tool = meta.get("codex_approval_kind") == "mcp_tool_call"
        if (p["mode"] != "form" or schema.get("type") != "object" or schema["properties"] != {}
                or schema.get("required") or schema.keys() - {"type", "$schema", "properties", "required"}
                or not tool and meta.keys() - {"persist"} or meta.get("codex_requires_user_input")):
            raise ValueError()
        title = _string(p["message"])
        reason = "\n\n".join(filter(None, (_string(p["serverName"]), reason)))
        if tool:
            # Codex prefers the parameters prepared for display over internal arguments.
            detail = meta.get("tool_name") or ""
            display = meta.get("tool_params_display")
            if display:
                if not isinstance(display, list):
                    raise ValueError()
                for row in display:
                    name = _string(row.get("display_name") or row["name"])
                    detail += "\n" + name + ": " + _json(row["value"])
            elif meta.get("tool_params") is not None:
                detail += "\n" + _json(meta["tool_params"])
            detail = detail.strip()
        if tool or "persist" in meta:
            add(Option("accept", "Allow", "accept"), dict(action="accept"))
            modes = meta.get("persist", [])
            if isinstance(modes, str):
                modes = [modes]
            for key, label in (("session", "Allow for this session"), ("always", "Always allow")):
                if isinstance(modes, list) and key in modes:
                    add(Option(key, label, "accept_more"), dict(action="accept", _meta=dict(persist=key)))
        else:
            add(Option("accept", "Accept", "accept"), dict(action="accept", content={}))
        if tool:
            add(Option("cancel", "Cancel", "reject"),
                dict(action="cancel", _meta=dict(codex_approval_cancellation_reason="user")))
        else:
            add(Option("decline", "Decline and continue", "reject"), dict(action="decline"))
            add(Option("cancel", "Cancel this request", "reject"), dict(action="cancel"))
    else:
        raise ValueError()
    note = "\n\n".join(filter(None, ("Environment: " + environment if environment else "", reason)))
    warning = "\n".join(dict.fromkeys(warnings))
    if not options:
        raise ValueError()
    if (len(detail.encode()) > 4096 or len(title) > 160
            or max(len(note.encode()), len(warning.encode())) > 1024
            or any(len(o.label) > 512 or len(o.hint) > 1024 for o in options)):
        raise _TerminalOnly()
    return (Question("decision", title, tuple(options), detail, note=note, warning=warning, diff=diff),), choices


def _request(method, p, edits=("", "")):
    fields = method == MCP and p.get("mode") == "form" and bool(p["requestedSchema"]["properties"])
    if method == INPUT:
        questions, choices = _choices(p["questions"]), {}
    elif method == ASYNC:
        item = p["item"]
        questions, choices = _choices(item["questions"], _string(item["id"])), {}
    elif fields:
        questions, choices = _mcp_fields(p)
    else:
        questions, choices = _approval(method, p, edits)
    at = p.get("startedAtMs")
    ident = secrets.token_hex(16)
    if method == ASYNC:
        # Every bridge offers it, and an answer is an ordinary message. The
        # same id everywhere lets the shared record admit just one.
        ident = hashlib.sha256(json.dumps([p["turnId"], p["item"]["id"]]).encode()).hexdigest()[:32]
    req = Request("cx_" + ident, "approval" if choices and not fields else "choice", questions,
                  turn=p.get("turnId"), cwd=p.get("cwd") or "",
                  at=at / 1000 if type(at) is int else None,
                  optional=method == ASYNC or method == INPUT and p.get("isBlocking") is False, raw=p)
    return req, choices


def _answers(request, answers: tuple[Answer, ...]):
    require(len(answers) == len(request.questions))
    by_id = {a.question_id: a for a in answers}
    require(len(by_id) == len(answers))
    result = {}
    for question in request.questions:
        a = by_id.get(question.id)
        notes = request.kind == "choice" and "questions" in request.raw and not question.multi
        require(a and isinstance(a.text, str) and (not a.text or question.free_text or notes and a.options))
        require(notes or a.options or a.text.strip())
        require(question.multi or len(a.options) + bool(a.text and not notes) <= 1)
        labels = [o.label for o in question.options if o.id in a.options]
        require(len(labels) == len(a.options))
        if notes and a.text.strip():
            if not labels and question.options:
                labels.append("None of the above")
            labels.append("user_note: " + a.text.strip())
        elif a.text and not notes:
            labels.append(a.text)
        result[question.id] = dict(answers=labels)
    return result


def _async_text(questions, values):
    # AnsweredQuestion escapes model-authored sigils only, never the user's words.
    def field(text):
        return _json(text).replace("$", r"\u0024").replace("@", r"\u0040")
    q, = questions
    title = q.title.encode()[:512].decode("utf8", "ignore").replace("\n", " ").replace("\r", " ")
    answer = _json(values[q.id]["answers"][0].strip())
    return (OPEN + '\n[{"answer":' + answer + ',"question":' + field(title) +
            ',"questionItemId":' + field(q.id) + '}]\n' + CLOSE)


def _answered(text):
    text = text.strip()
    if text.startswith("# Context from my IDE setup:\n"):
        text = text.rpartition("\n## My request for Codex:\n")[2].strip()
    if text.startswith(OPEN) and text.endswith(CLOSE):
        try:
            values = json.loads(text[len(OPEN):-len(CLOSE)])
            if isinstance(values, dict):
                values = [values]
            if isinstance(values, list) and all(isinstance(v[k], str) for v in values
                                                 for k in ("questionItemId", "question", "answer")):
                return {v["questionItemId"] for v in values}
        except (ValueError, TypeError, KeyError, RecursionError):
            pass
    return set()


def _input(text, files):
    result = []
    prefix = []
    for path in files:
        require(isinstance(path, str) and os.path.isabs(path) and path.isprintable())
        if Path(path).suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
            result.append(dict(type="localImage", path=path))
        else:
            require('"' not in path and "\\" not in path)
            prefix.append('"' + path + '"')
    if text or prefix:
        result.append(dict(type="text", text=" ".join(prefix + ([text] if text else []))))
    require(result)
    return result


def _nonce(client):
    # The terminal also assigns ids. Only ordinary Link sends use this namespace.
    if isinstance(client, str) and client.startswith("herdr-link:"):
        value = client.removeprefix("herdr-link:")
        if NONCE.fullmatch(value):
            return value


@dataclass
class _Pending:
    method: str
    key: str | int
    choices: dict
    confirmation: asyncio.Future | None = None


class CodexBackend:
    """One subscription, never reused for another connection or occupant."""

    def __init__(self, server, connection, target, sid):
        self.server = server
        self.connection = connection
        self.target = target
        self.conversation = sid
        self.attached = False
        self.state = "idle"
        self.can = frozenset()
        self.soon = frozenset()
        self.turn = None
        self.finished = None
        self.queued = ()
        self.requests = {}
        self.echoes = {}
        self._pending = {}
        self._unknown = {}
        self._unknown_methods = {}
        self._native_optional = {}
        self._handled_async = set()
        self._files = {}
        self._flags = set()
        self._active = False
        self._plan = False
        self._proposal = self._completed_plan = None
        self._compacting = False
        self._queue_changed = True
        self._has_queue = False
        self._queue_list_issue = ()
        self._events = []
        self._ready = False
        self._published = None
        self._closed = False
        self._writing = False
        self._stops = {}
        self._revision = 0
        self.checking = False  # the window has a new title, writes wait for what it means
        self._title_until = 0
        self._sole = False
        self._verified_focus = None
        self._renaming = False
        self._evidence = {}
        self.title = _caption(target)  # as last seen to name this conversation

    @property
    def cwd(self):
        return self._evidence.get("cwd")

    @property
    def focus_valid(self):
        return self._verified_focus is None or self._verified_focus == self.server._focus_revision

    def _needs_focus(self):
        return not self.server.alone and (bool(self.target.argv) or not self.target.session_id)

    def _remember(self, thread):
        self._evidence = {k: thread.get(k) for k in ("name", "preview", "cwd", "createdAt")}

    @property
    def proposal(self):
        if self._plan and not self.turn and not self._active and not self.checking:
            return self._completed_plan

    @property
    def _waiting(self):
        # Codex sets waitingOnUserInput even for a timed, nonblocking question.
        return ("waitingOnApproval" in self._flags or
                "waitingOnUserInput" in self._flags and not self._native_optional and not any(
                    p.method == INPUT and self.requests[rid].optional for rid, p in self._pending.items()))

    @property
    def terminal_request(self):
        """Beside others. One alone is left to the screen, which may know its keys."""
        return bool(self._unknown and self.requests or self._native_optional)

    @property
    def terminal_optional(self):
        return bool(self._native_optional) and not self._unknown and not self._waiting

    def _publish(self):
        if self._closed or not self._ready:
            return
        self.state = ("needs_you" if self.requests or self._waiting or self._unknown or self._native_optional else
                      "working" if self.turn or self._active else "idle")
        if self.turn:
            self.finished = None
        can = ABILITIES
        unavailable = self.connection.unsupported
        if ("turn/steer" if self.turn else "turn/start") in unavailable:
            can = can - {"send", "files"}
            if self._pending and all(r.method == ASYNC for r in self._pending.values()):
                can = can - {"requests", "answer"}
        if "turn/interrupt" in unavailable:
            can = can - {"stop"}
        if "thread/settings/update" in unavailable:
            can = can - {"engine"}
        if not self._has_queue or "thread/queue/add" in unavailable:
            can = can - {"queue"}
        if self._plan and not self.turn and not self.requests:
            # Implement-this-plan is a TUI dialog, not a server request.
            can = can - {"requests", "answer", "send", "files"}
        if self._waiting and not self._unknown and all(r.optional for r in self.requests.values()):
            # Keep follow-ups, but let the screen show the unreplayed blocker.
            can = can - {"requests", "answer", "send", "files"}
        self.soon = frozenset()
        if self._active and not self.turn:
            self.soon = can & {"send", "files"}
            can = can - {"send", "files", "stop"}
        if self._compacting and self.turn:
            self.soon = can & {"send", "files"}
            can = can - self.soon
        if self.checking:
            self.soon |= can & (WRITES - {"answer"})
            can = can - WRITES
        if self._unknown:
            can = can - ({"send", "files"} if self.requests else {"requests", "answer", "send", "files"})
            self.soon = frozenset()
        self.can = can
        tid = self.target.terminal_id
        self.attached = bool(self.can)
        if self.attached:
            self.server.backends[tid] = self
        elif self.server.backends.get(tid) is self:
            del self.server.backends[tid]
        current = (self.target, self.can, self.soon, self.state, self.turn, self.finished, self.queued,
                   tuple(self.requests), tuple(self.echoes.items()), self.terminal_request, self.terminal_optional, self.proposal)
        if status := self.target.health:
            status.see("launch", "send", True, key="launch")
            status.see("connection", "send", True, key="connection")
            if self.attached:
                status.see("compatible", "send", True, key="compatible")
                status.see("rpc", "send", True, key="scan")
            bad_send = tuple(sorted(unavailable & {"turn/start", "turn/steer", "turn/interrupt"}))
            status.see("rpc", "send", not bad_send, bad_send, key="rpc:send")
            bad_model = "thread/settings/update" in unavailable
            status.see("rpc", "model", not bad_model, ("thread/settings/update",) if bad_model else (), key="rpc:model")
            if "thread/queue/add" in unavailable:
                status.see("rpc", "queue", False, ("thread/queue/add",), key="queue:add")
            else:
                status.clear("queue:add")
            if self._queue_list_issue:
                status.see("rpc", "queue", False, self._queue_list_issue, key="queue:list")
            elif self._has_queue:
                status.see("rpc", "queue", True, key="queue:list")
            # An MCP form can be one that only the terminal has ever shown.
            # The ordinary questions are readable in every known version.
            names = tuple(sorted({m for k, m in self._unknown_methods.items() if m in (COMMAND, FILE, INPUT, PERMISSIONS)
                                  and (k in self._unknown or k in self._native_optional)}))
            status.see("requests", "ask", not names, names, key="requests")
        if current != self._published:
            self._published = current
            self.server.changed(tid)

    def detach(self):
        self._closed = True
        self.checking = False
        self._end_stops()
        self.attached = False
        self.can = frozenset()
        self.soon = frozenset()
        self.turn = None
        self.state = "idle"
        self.queued = ()
        for rid in list(self.requests):
            self._remove(rid)
        tid = self.target.terminal_id
        if self.server.backends.get(tid) is self:
            del self.server.backends[tid]
            self.server.changed(tid)

    def _remove(self, rid, *, resolved=False):
        self.requests.pop(rid)
        pending = self._pending.pop(rid)
        ack = pending.confirmation
        if ack and not ack.done():
            ack.set_result({"result": {}} if resolved else None)

    def _clear_async(self, *, dismiss=False):
        if not dismiss:
            self._handled_async.clear()
        for rid, pending in list(self._pending.items()):
            if pending.method == ASYNC:
                if dismiss:
                    self._handled_async.add(pending.key)
                self._remove(rid)

    def _add(self, method, key, params):
        edits = self._files.get(params.get("itemId"), ("", ""))
        for rid, pending in self._pending.items():
            if pending.key == key and (method == ASYNC) == (pending.method == ASYNC):
                old = self.requests[rid].raw
                if pending.method == method and (old == params or
                        method == ASYNC and old["item"]["questions"] == params["item"]["questions"]):
                    return
                raise ValueError()
        try:
            req, choices = _request(method, params, edits)
        except _TerminalOnly:
            if method == INPUT and params.get("isBlocking") is False:
                self._native_optional[key] = params.get("turnId")
            elif method != ASYNC:
                self._unknown[key] = params.get("turnId")
            return
        except (ValueError, TypeError, AttributeError, KeyError):
            if method == INPUT and params.get("isBlocking") is False:
                self._native_optional[key] = params.get("turnId")
                self._unknown_methods[key] = method
            elif method != ASYNC:
                self._unknown[key] = params.get("turnId")
                self._unknown_methods[key] = method
            return
        self.requests[req.id] = req
        self._pending[req.id] = _Pending(method, key, choices)

    def _patch(self, item_id, changes):
        try:
            edits = _edits(changes)
        except (ValueError, TypeError, AttributeError, KeyError):
            # Replace even an earlier, readable patch with a refusal-only request.
            edits = ("", "", False)
        if edits[2]:
            edits += (hashlib.sha256(encode(changes)).digest(),)
        if edits == self._files.get(item_id):
            return
        self._files[item_id] = edits
        # A patch can follow the approval, including during resume. Never
        # let a choice made against an older diff approve its replacement.
        for rid, req in list(self.requests.items()):
            pending = self._pending[rid]
            if pending.method != FILE or req.raw["itemId"] != item_id:
                continue
            try:
                updated, choices = _request(FILE, req.raw, edits)
            except _TerminalOnly:
                self._unknown[pending.key] = req.turn
                self._remove(rid)
                continue
            except (ValueError, TypeError, AttributeError, KeyError):
                self._unknown[pending.key] = req.turn
                self._unknown_methods[pending.key] = FILE
                self._remove(rid)
                continue
            if edits[2] or updated.questions != req.questions:
                pending.choices = choices
                self.requests = {updated.id if k == rid else k: updated if k == rid else v
                                 for k, v in self.requests.items()}
                self._pending[updated.id] = self._pending.pop(rid)

    def _answered_async(self, answered, turn):
        if turn != self.turn:
            return
        # The terminal's answer can arrive before the item, or the item can replay.
        self._handled_async.update(answered)
        for rid, req in list(self.requests.items()):
            pending = self._pending[rid]
            if pending.method == ASYNC and (pending.key in answered or any(q.id in answered for q in req.questions)):
                # Older clients answer a whole message by its item id.
                rest = tuple(q for q in req.questions if pending.key not in answered and q.id not in answered)
                self._remove(rid)
                if rest:
                    identity = encode([turn, pending.key, [q.id for q in rest]])
                    new = replace(req, id="cx_" + hashlib.sha256(identity).hexdigest()[:32], questions=rest)
                    self.requests[new.id] = new
                    self._pending[new.id] = pending

    def _item(self, item, turn, *, history=False):
        kind = item["type"]
        if kind == "agentMessage" and item.get("delivery") == "async" and item.get("questions"):
            if not turn or turn != self.turn:
                return
            if history:
                # A restarted TUI shows the transcript but doesn't reopen its
                # predecessor's follow-ups. ps reports start in whole seconds.
                at = item.get("completedAtMs") or item.get("startedAtMs")
                start = self.target.started_at
                if start is None or type(at) is not int or at < (start + 1) * 1000:
                    return
            if isinstance(item.get("id"), str) and item["id"]:
                self._add(ASYNC, item["id"], dict(item=item, turnId=turn))
                if self._handled_async:
                    self._answered_async(self._handled_async, turn)
        elif kind == "userMessage":
            client = _nonce(item.get("clientId"))
            if client:
                self.echoes[client] = _string(item["id"])
                if len(self.echoes) > 128:
                    self.echoes.pop(next(iter(self.echoes)))
            if not self.turn or turn != self.turn:
                return
            parts = [i for i in item["content"] if i["type"] not in ("skill", "mention")]
            answered = _answered(parts[0]["text"]) if len(parts) == 1 and parts[0]["type"] == "text" else set()
            if not answered:
                # Only a terminal submission clears the TUI's queue.
                if not client:
                    self._clear_async(dismiss=True)
                return
            self._answered_async(answered, turn)
        elif kind == "fileChange":
            self._patch(_string(item["id"]), item["changes"])
        elif kind == "plan" and (turn == self.turn or history):
            self._plan = True
            text = item.get("text")
            self._proposal = (turn, text) if turn and isinstance(text, str) and text.strip() else None

    def _finished(self, turn):
        from readers import failure
        status = turn.get("status")
        if status in ("completed", "failed", "interrupted"):
            outcome = failure(turn.get("error")) if status == "failed" else "stopped" if status == "interrupted" else ""
            self.finished = _string(turn["id"]), outcome

    def _status(self, status):
        if status["type"] == "systemError" and self.turn:
            from readers import failure
            self.finished = self.turn, failure(status)
        if status["type"] not in ("idle", "active"):
            raise ValueError()
        self._active = status["type"] == "active"
        flags = status.get("activeFlags", [])
        if not isinstance(flags, list) or set(flags) - {"waitingOnApproval", "waitingOnUserInput"}:
            raise ValueError()
        self._flags = set(flags)
        if not self._active:
            self._end_stops()
            self.turn = None
            self._compacting = False
            self._clear_async()

    def event(self, method, message):
        if self._closed:
            return
        if self._events is not None:
            if len(self._events) >= 512:
                raise ValueError()
            self._events.append((method, message))
            return
        p = message["params"]
        if "id" in message:
            key = _id(message["id"])
            if method in REQUESTS:
                self._add(method, key, p)
            else:
                self._unknown[key] = p.get("turnId")
                self._unknown_methods[key] = method
        elif method == "serverRequest/resolved":
            key = _id(p["requestId"])
            self._unknown.pop(key, None)
            self._native_optional.pop(key, None)
            self._unknown_methods.pop(key, None)
            for rid, pending in list(self._pending.items()):
                if pending.method != ASYNC and pending.key == key:
                    self._remove(rid, resolved=True)
        elif method == "thread/status/changed":
            self._revision += 1
            self._status(p["status"])
            if self._active and not self.turn:
                self.server.wake.set()
        elif method == "thread/name/updated":
            self._renaming = self._renaming or _named(self.target, self._evidence)
            self._evidence["name"] = p.get("threadName")
        elif method == "turn/started":
            self._revision += 1
            self._active = True
            self._plan = False
            self._proposal = self._completed_plan = None
            turn = _string(p["turn"]["id"])
            if self.turn != turn:
                self._compacting = False
                self._clear_async()
            self.turn = turn
        elif method == "turn/completed":
            turn = _string(p["turn"]["id"])
            self._end_stops(turn)
            self._revision += 1
            if self.turn in (turn, None):
                self._finished(p["turn"])
                self.turn = None
                self._compacting = False
                self._clear_async()
                self._active = False
                self._flags.clear()
                self._files.clear()
                if p["turn"].get("status") != "completed":
                    self._plan = False
                elif self._proposal and self._proposal[0] == turn:
                    self._completed_plan = self._proposal
            self._unknown = {key: tid for key, tid in self._unknown.items() if tid != turn}
            self._native_optional = {key: tid for key, tid in self._native_optional.items() if tid != turn}
            self._unknown_methods = {key: m for key, m in self._unknown_methods.items()
                                     if key in self._unknown or key in self._native_optional}
            for rid, req in list(self.requests.items()):
                if req.turn == turn:
                    self._remove(rid)
        elif method in ("item/started", "item/completed"):
            item = p["item"]
            if self.turn and p.get("turnId") == self.turn and item["type"] == "contextCompaction":
                self._compacting = method == "item/started"
            if method == "item/completed" or item["type"] in ("userMessage", "fileChange"):
                self._item(item, p.get("turnId"))
        elif method == "item/fileChange/patchUpdated":
            self._patch(_string(p["itemId"]), p["changes"])
        elif method == "thread/queue/changed":
            self._queue_changed = True
            self.server.wake.set()
        elif method in ("thread/closed", "thread/archived", "thread/deleted", "thread/reverted"):
            self.detach()
            self.server.wake.set()
        if self._check_plan():
            self.server.wake.set()
        self._publish()

    def _check_plan(self):
        return (self._plan and not self._active and not self.turn and not self.checking
                and self.target.agent_status in ("idle", "done"))

    async def refresh_queue(self):
        self._queue_changed = False
        try:
            rows = await _pages(self.connection, "thread/queue/list", threadId=self.conversation)
        except Reject as exc:
            self._has_queue = False
            self.queued = ()
            if ("thread/queue/list" in self.connection.unsupported
                    or isinstance(exc, _Refusal) and exc.code in (-32601, -32602)):
                self._queue_list_issue = ("thread/queue/list",)
        else:
            self.queued = tuple(Queued(_string(row["id"]),
                                       "\n".join(_string(i["text"]) for i in row["input"] if i["type"] == "text"),
                                       _nonce(row.get("clientUserMessageId"))) for row in rows)
            self._has_queue = True
            self._queue_list_issue = ()
        self._publish()

    async def resume(self):
        sid = self.conversation
        target = self.target
        revision = self.server._inventory_revision
        result = await self.connection.rpc("thread/resume", dict(threadId=sid, excludeTurns=True))
        thread = result["thread"]
        if (thread["id"] != sid or not _user_thread(thread) or not thread.get("path")
                or not self._sole and not _named(target, thread)):
            raise Reject("unavailable")
        self._remember(thread)
        self.title = _caption(target)
        self._status(thread["status"])
        await self._read_turn()
        await self.refresh_queue()
        if self._closed or revision != self.server._inventory_revision or _lookup(target) != _lookup(self.target):
            self.detach()
            return
        # Requests can precede resume's reply. Publish only after processing
        # the entire stream up to the final read barrier, including resolutions.
        events, self._events = self._events, None
        for method, message in events:
            self.event(method, message)
        self._ready = True
        self._publish()

    async def _read_turn(self):
        # excludeTurns avoids loading the whole rollout. Recover the running
        # turn and its async items, which are not replayed server requests.
        revision = self._revision
        page = await self.connection.rpc("thread/turns/list", dict(threadId=self.conversation, limit=1,
                                                                  sortDirection="desc", itemsView="full",
                                                                  deferImages=True))
        if self._closed or revision != self._revision:
            return
        for turn in page["data"]:
            if self._active and turn["status"] == "inProgress":
                self.turn = _string(turn["id"])
            elif not self._active:
                self._finished(turn)
            for item in turn["items"]:
                if item["type"] == "plan" and turn["status"] != ("inProgress" if self._active else "completed"):
                    continue
                self._item(item, turn["id"], history=True)
                if item["type"] == "plan" and turn["status"] == "completed":
                    self._completed_plan = self._proposal
        self._publish()

    async def _verify_client(self, ability):
        # A name notification can precede the new title or arrive after the
        # driver checked it. Keep the same subscription through that check.
        if ability != "answer" and not self._waiting and all(r.optional for r in self.requests.values()):
            end = time.monotonic() + 2.5
            while self.attached and ability in self.soon and (self.checking or not self.turn):
                require(time.monotonic() < end, "changed" if self.checking else "busy")
                await asyncio.sleep(.03)
        if self._sole and not await self.server._one_client(self.target):
            self.detach()
            self.server.wake.set()
            raise Reject("changed")
        if (self._needs_focus() and self.attached and not self.checking
                and (ability in self.can or ability in self.soon)):
            # A warm /resume can be silent. Neither our cached claim nor the
            # original command line is a focus check.
            if before_write.get() is None:
                require(self.target.session_id or ability not in ("send", "files"), "terminal")
            elif not await self.server._focused(self):
                raise Reject("terminal" if ability in ("send", "files") else "changed")
            else:
                self._verified_focus = self.server._focus_revision

    def _check(self, ability):
        require(self.attached and not self.connection.writer.is_closing(), "offline")
        require(ability in self.can, "unavailable")
        require(not self._writing, "busy")

    async def _effect(self, method, params):
        try:
            return await self.connection.rpc(method, params, effect=True)
        except Reject:
            if method in self.connection.unsupported:
                for backend in list(self.server._subscriptions.values()):
                    backend._publish()
            raise

    async def _send(self, text, files, nonce, *, queue=False):
        params = dict(threadId=self.conversation, input=_input(text, files), clientUserMessageId=nonce)
        turn = self.turn
        revision = self._revision
        if queue:
            result = await self._effect("thread/queue/add", params)
            row = result.get("queuedSubmission")
            if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]
                    or row.get("clientUserMessageId") != nonce):
                self.connection.close()
                raise Uncertain()
            if self.target.health:
                self.target.health.see("rpc", "queue", True, key="queue:add")
            self._queue_changed = True
            self.server.wake.set()
            return "queue"
        elif turn:
            result = await self._effect("turn/steer", dict(params, expectedTurnId=turn))
            if result.get("turnId") != turn:
                self.connection.close()
                raise Uncertain()
            return "turn"
        else:
            result = await self._effect("turn/start", params)
            started = result.get("turn")
            if not isinstance(started, dict) or not isinstance(started.get("id"), str) or not started["id"]:
                self.connection.close()
                raise Uncertain()
            if not self._closed and self._revision == revision and started.get("status") == "inProgress":
                self.turn = started["id"]
                self._active = True
                self._publish()
            return "new"

    def _check_send(self, ability):
        if self._compacting and not self.checking and ability in self.soon:
            # Inline compaction can still accept input. Let steer decide.
            self._check("turn")
        else:
            self._check(ability)
        for rid, pending in self._pending.items():
            if pending.method == INPUT and self.requests[rid].raw.get("isBlocking") is False:
                continue
            require(pending.method == ASYNC, "prompt_pending")
        require(not self._waiting and not self._unknown, "prompt_pending")

    async def send_next(self, text, files, nonce):
        return await self.send(text, files, nonce, defer=True)

    async def _wait_checking(self):
        if self.checking:
            end = time.monotonic() + 2.5
            while self.attached and self.checking:
                require(time.monotonic() < end, "changed")
                await asyncio.sleep(.03)

    async def recall(self, nonce):
        require(isinstance(nonce, str) and NONCE.fullmatch(nonce), "invalid")
        require("thread/queue/delete" not in self.connection.unsupported, "busy")
        require(self.attached and not self.connection.writer.is_closing(), "offline")
        require("queue" in self.can, "unavailable")
        await self._wait_checking()
        require(self.attached and not self.connection.writer.is_closing(), "offline")
        require(not self.checking, "changed")
        require("queue" in self.can, "unavailable")
        client_id = "herdr-link:" + nonce
        try:
            rows = await _pages(self.connection, "thread/queue/list", threadId=self.conversation)
            ids = list(dict.fromkeys(_string(row["id"]) for row in rows
                                     if isinstance(row, dict) and row.get("clientUserMessageId") == client_id))
        except _Refusal:
            raise Reject("busy") from None
        except Reject:
            raise
        except (EOFError, OSError):
            raise Reject("offline") from None
        except (TimeoutError, ValueError, KeyError, TypeError):
            raise Reject("busy") from None
        require(len(ids) == 1, "busy")
        queued_id, = ids
        await self._wait_checking()
        await self._verify_client("queue")
        require(self.attached and not self.connection.writer.is_closing(), "offline")
        require(not self.checking, "changed")
        require("queue" in self.can, "unavailable")
        if before_write.get() is not None and not self._needs_focus() and self.server.alone:
            require(await asyncio.to_thread(_still_shown, self.target, self.conversation), "changed")
        try:
            result = await self._effect("thread/queue/delete",
                                        dict(threadId=self.conversation, queuedSubmissionId=queued_id))
        except _Refusal:
            raise Reject("busy") from None
        deleted = result.get("deleted")
        if type(deleted) is not bool:
            self.connection.close()
            raise Uncertain()
        if not deleted:
            raise Reject("busy")
        self._queue_changed = True
        self.server.wake.set()

    async def send(self, text, files, nonce, *, defer=False):
        queue = retried = recheck = False
        delays = iter(BUSY_RETRY)
        ability = "files" if files else "send"
        try:
            async with asyncio.timeout(SEND_TIMEOUT):
                while True:
                    if defer and self._active and not self.turn:
                        raise WaitTurn("busy")
                    await self._verify_client(ability)
                    if recheck and before_write.get() is not None and not self._needs_focus():
                        require(await asyncio.to_thread(_still_shown, self.target, self.conversation), "changed")
                    if defer and self._active and not self.turn:
                        raise WaitTurn("busy")
                    self._check_send(ability)
                    turn, revision = self.turn, self._revision
                    if defer:
                        require(not self.requests and self.state != "needs_you", "prompt_pending")
                        queue = bool(turn)
                        if queue and "queue" not in self.can:
                            raise WaitTurn("busy")
                    self._writing = True
                    try:
                        return await self._send(text, files, "herdr-link:" + nonce, queue=queue)
                    except _Refusal as error:
                        if defer and queue and error.code == -32601:
                            raise WaitTurn("busy") from None
                        recheck = True
                        if str(error) == "busy":
                            delay = next(delays, None)
                            if delay is None:
                                raise
                        else:
                            action = not queue and error.steer(turn)
                            if not action:
                                raise
                            if action[0] == "queue":
                                require("thread/queue/add" not in self.connection.unsupported, "busy")
                                queue = True
                                if self.turn == turn:
                                    self._compacting = True
                                    self._publish()
                            elif not retried:
                                retried = True
                                if self.turn == turn and revision == self._revision:
                                    self.turn = action[1]
                                    self._active = bool(self.turn)
                                    self._compacting = self._plan = False
                                    self._clear_async()
                                    self._publish()
                            else:
                                raise
                            continue
                    finally:
                        self._writing = False
                    await asyncio.sleep(delay)
        except TimeoutError:
            # Timeouts after writing are already Uncertain in exchange().
            raise Reject("busy") from None

    async def answer(self, request_id, answers):
        await self._verify_client("answer")
        self._check("answer")
        req = self.requests.get(request_id)
        require(req and (not self.turn or not req.turn or self.turn == req.turn), "prompt_changed")
        pending = self._pending[request_id]
        self._writing = True
        try:
            if pending.method == ASYNC:
                require(self.turn and req.turn == self.turn, "prompt_changed")
                require(not self._waiting, "busy")
                one = replace(req, questions=req.questions[:1])
                question, = one.questions
                if answers != (Answer(question.id, ("skip",)),):
                    values = _answers(one, answers)
                    await self._send(_async_text(one.questions, values), (), request_id)
                self._answered_async({question.id}, req.turn)
                self._publish()
                return
            if pending.method == INPUT:
                result = dict(answers=_answers(req, answers))
            elif pending.method == MCP and req.kind == "choice":
                result = _mcp_answer(req, pending.choices, answers)
            else:
                _answers(req, answers)
                result = pending.choices[answers[0].options[0]]
            # JSON-RPC responses have no response of their own. Wait for
            # Codex's serverRequest/resolved, including when another client won.
            pending.confirmation = asyncio.get_running_loop().create_future()
            await self.connection.exchange(dict(id=pending.key, result=result), pending.confirmation, effect=True)
        finally:
            self._writing = False

    def _end_stops(self, turn=None):
        for done, expected in self._stops.items():
            if not done.done() and turn in (None, expected):
                done.set_result(not self._closed)

    async def stop(self, turn):
        await self._verify_client("stop")
        self._check("stop")
        require(turn and self.turn == turn, "not_running")
        # Completion can precede the interrupt reply. The reply alone is too
        # early for the next send to choose between starting and steering.
        done = asyncio.get_running_loop().create_future()
        self._stops[done] = turn
        try:
            async with asyncio.timeout(TIMEOUT):
                self._writing = True
                try:
                    await self._effect("turn/interrupt", dict(threadId=self.conversation, turnId=turn))
                finally:
                    self._writing = False
                if not await done:
                    raise Uncertain()
        except (TimeoutError, asyncio.CancelledError):
            raise Uncertain() from None
        finally:
            del self._stops[done]

    async def set_engine(self, model, effort):
        await self._verify_client("engine")
        self._check("engine")
        require(model or effort, "engine")
        params = dict(threadId=self.conversation)
        if model:
            params["model"] = model
        if effort:
            params["effort"] = effort
        self._writing = True
        try:
            await self._effect("thread/settings/update", params)
        finally:
            self._writing = False


async def _pages(connection, method, **params):
    rows = []
    seen = set()
    while True:
        page = await connection.rpc(method, params)
        if not isinstance(page["data"], list) or len(rows) + len(page["data"]) > 4096:
            raise ValueError()
        rows.extend(page["data"])
        cursor = page.get("nextCursor")
        if cursor is None:
            return rows
        if not _string(cursor) or cursor in seen or not page["data"]:
            raise ValueError()
        seen.add(cursor)
        params["cursor"] = cursor


async def _server_compatibility(agent):
    match = (re.match(r"^[^ /]+/([0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.+-]+)?)(?: |$)", agent)
             if isinstance(agent, str) else None)
    version = match[1] if match and len(match[1]) <= 64 else "unknown"
    supported = (bool(re.fullmatch(r"0\.180\.[0-9]+", version)) or
                 version != "unknown" and await asyncio.to_thread(_compatible_version, version))
    return version, supported


class CodexServer:
    """One connection, with a fresh set of subscriptions after every interruption."""

    def __init__(self, changed, path=None):
        self.changed = changed
        self.path = path or socket_path()
        # A private address can still have more than one client.
        self.alone = bool(codex_host.private("unix://" + self.path))
        self.unavailable = {}
        self._version_issue = ""
        self._version = ""
        self._compat_issue = None
        self._conn_issue = None
        self._scan_issue = None
        self.backends = {}
        self.wake = asyncio.Event()
        self._targets = {}
        self._subscriptions = {}
        self._inventory_revision = 0
        self._focus_revision = 0
        self.displays = {}
        self.refresh = None
        self._looking = set()
        self._timer = None
        self._fresh = {}
        self._project_at = {}
        self._threads = {}
        self._known = set()
        self._recheck = {}
        self._moving = 0
        self._started = None
        self._task = None

    async def _compatible(self, agent):
        version, supported = await _server_compatibility(agent)
        self._version = version
        self._conn_issue = None
        if supported:
            self._version_issue = ""
            self._compat_issue = None
        else:
            self._version_issue = "version " + version
            self._compat_issue = (("initialize", ("userAgent",)) if version == "unknown"
                                  else _issues.get(version, ("schema", ())))
        self._explain()
        return supported

    def _explain(self):
        old = self.unavailable
        self.unavailable = {tid: self._version_issue for tid, t in self._targets.items()
                            if self._version_issue and _explicit(t) != ""}
        for tid, t in self._targets.items():
            if not t.health or _explicit(t, known=True) == "":
                continue
            if self._version:
                t.health.versioned(self._version)
            if self._compat_issue:
                stage, names = self._compat_issue
                t.health.see(stage, "send", False, names, key="compatible")
            elif self._version:
                t.health.see("compatible", "send", True, key="compatible")
            if self._conn_issue:
                stage, names = self._conn_issue
                t.health.see(stage, "send", False, names, key="connection")
            elif self._version:
                t.health.see("connection", "send", True, key="connection")
            if self._scan_issue:
                stage, names = self._scan_issue
                t.health.see(stage, "send", False, names, key="scan")
            elif self._version and not self._compat_issue and not self._conn_issue and tid in self.backends:
                t.health.see("rpc", "send", True, key="scan")
        for tid in old.keys() | self.unavailable.keys():
            if old.get(tid) != self.unavailable.get(tid):
                self.changed(tid)

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._clear()

    async def __aenter__(self):
        self.start()
        return self

    async def __aexit__(self, *exc):
        await self.stop()

    def _look(self, tids):
        if not self.refresh or not tids:
            return
        self._looking.update(tids)
        self.refresh(tids)
        if self._timer:
            self._timer.cancel()
        loop = asyncio.get_running_loop()
        start = loop.time()
        delays = iter((.1, .25, .5, .9))

        def again():
            self._looking.intersection_update(self._targets)
            if self._looking:
                self.refresh(self._looking)
                if any(tid not in self.backends or self.backends[tid].checking for tid in self._looking):
                    self.wake.set()
            delay = next(delays, None)
            if delay and self._looking:
                self._timer = loop.call_at(start + delay, again)
            else:
                self._timer = None
                self._looking.clear()

        self._timer = loop.call_at(start + next(delays), again)

    def update(self, targets):
        current = {tid: t for tid, t in targets.items() if t and t.kind == "codex" and t.terminal_id == tid}
        if current == self._targets and all(t.agent_status == self._targets[tid].agent_status
                                           for tid, t in current.items()):
            return
        rescan = (current.keys() != self._targets.keys()
                  or any(_lookup(t) != _lookup(self._targets[tid]) for tid, t in current.items()))
        if rescan:
            self._focus_revision += 1
            changed = {tid for tid, t in current.items() if _caption(t) and (
                tid in self._targets and _caption(t) != _caption(self._targets[tid])
                or tid not in self._targets and not t.session_id)}
            self._project_at = {_process(t): self._project_at.get(_process(t), time.monotonic())
                                for t in current.values() if _caption(t) and " | " not in _caption(t)}
            self._targets = current
            self._known.intersection_update(map(_process, current.values()))
            self._recheck = {_process(t): self._recheck[_process(t)] for t in current.values()
                             if _process(t) in self._recheck}
        else:
            # No evidence changed. Let a scan in flight finish with the new
            # Targets, even if the TUI animates its title on every snapshot.
            self._targets.update(current)
        for tid, (old, sid) in list(self.displays.items()):
            if tid in current and _lookup(old) == _lookup(current[tid]):
                self.displays[tid] = current[tid], sid
        if not current:
            self._version_issue = ""
            self._version = ""
            self._compat_issue = None
            self._conn_issue = None
            self._scan_issue = None
        self._explain()
        known = {tid for tid, t in current.items() if _process(t) in self._known}
        # Revoke immediately. A held object can never write into a new pane.
        for backend in list(self._subscriptions.values()):
            old = backend.target
            new = current.get(old.terminal_id)
            if (not new or _binding(old) != _binding(new)
                    or self.alone and len(current) > 1 and (_explicit(new) != backend.conversation
                                                            or not _named(new, backend._evidence))
                    or _contested(old.terminal_id, backend.conversation, backend._evidence, current, known)):
                if new and _binding(old) == _binding(new):
                    codex_sessions.leave(old.terminal_id, old.group, backend.conversation, ambiguous=_caption(new))
                backend.detach()
                continue
            backend.target = new
            if _caption(old) != _caption(new):
                backend.checking = True
                backend._title_until = time.monotonic() + .75
                self._threads.pop(backend.conversation, None)
            if backend._check_plan():
                self.wake.set()
            backend._publish()
        if rescan:
            self._look(changed)
            self.wake.set()

    def _clear(self):
        self._inventory_revision += 1
        self._focus_revision += 1
        self._fresh.clear()
        self._moving, self._started = 0, None
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._looking.clear()
        displays, self.displays = self.displays, {}
        if not self.alone:
            prior = {_process(b.target): (b.title, sid) for sid, b in self._subscriptions.items()
                     if b._ready and not b._closed}
            prior.update({_process(t): (_caption(t), sid) for t, sid in displays.values()})
            self._recheck.update({_process(t): prior.get(_process(t)) for t in self._targets.values()
                                  if t.argv and _process(t) in self._known})
        for tid in displays:
            self.changed(tid)
        for backend in list(self._subscriptions.values()):
            backend.detach()
        self._subscriptions.clear()
        self._threads.clear()
        self._known.clear()

    def _notify(self, method, message):
        params = message.get("params", {})
        if not isinstance(params, dict):
            raise ValueError()
        sid = params.get("threadId") or params.get("conversationId")
        if method == "thread/started":
            sid = sid or (params.get("thread") or {}).get("id")
        cached = self._threads.pop(sid, None) if method.startswith("thread/") else None
        if method in ("thread/started", "thread/name/updated", "thread/status/changed"):
            self._focus_revision += 1
            row = params.get("thread") or cached or {}
            if method == "thread/started" and sid and _user_thread(row):
                self._fresh[sid] = time.monotonic()
            if sid in self._subscriptions:
                self._look({self._subscriptions[sid].target.terminal_id})
            else:
                shown = {tid for tid, (_, current) in self.displays.items() if current == sid}
                self._look(shown or {tid for tid, t in self._targets.items() if not row.get("cwd")
                                     or t.cwd == row["cwd"] or _explicit(t) == sid})
        if method == "thread/started" and self.alone and _user_thread(params.get("thread") or {}):
            # Only its own terminal starts one here, with /new or /fork.
            # The new title follows a moment later. Until then nothing is sure.
            self._moving, self._started = time.monotonic() + 1.5, sid
            for tid, target in self._targets.items():
                old = _explicit(target)
                if old and sid and old != sid and old not in self._subscriptions:
                    codex_sessions.leave(tid, target.group, old)
        if (method in ("thread/started", "thread/name/updated")
                or method == "thread/status/changed" and sid not in self._subscriptions):
            # An inventory already in flight may predate the rename. The
            # terminal title can follow the notification by a snapshot.
            self._inventory_revision += 1
            for backend in list(self._subscriptions.values()):
                if not backend._closed:
                    backend.checking = True
                    backend._publish()
            self.wake.set()
        if "id" not in message and method not in EVENTS:
            if sid in self._subscriptions and method.startswith(("serverRequest/", "turn/", "thread/status/")):
                if method not in ("turn/diff/updated", "turn/plan/updated", "turn/moderationMetadata"):
                    raise ValueError()
            return
        if not isinstance(sid, str) or not sid:
            # No way to route or safely answer an unfamiliar global request.
            raise ValueError()
        backend = self._subscriptions.get(sid)
        if backend:
            backend.event(method, message)

    async def _one_client(self, target):
        return (target.pid and len(self._targets) == 1
                and await asyncio.to_thread(codex_host._clients, self.path) == {target.pid})

    def _display(self, metadata, matches, only, restored):
        # A new user root can be read before it has a rollout or a title.
        # It cannot receive writes or server requests on this evidence.
        now = time.monotonic()
        self._fresh = {sid: at for sid, at in self._fresh.items() if now - at <= 10}
        shown = {}
        for tid, t in self._targets.items():
            process = _process(t)
            if tid in matches and not self.alone and not t.session_id and _clipped(t):
                shown[tid] = t, matches.pop(tid)
                continue
            if (tid in matches or process in self._recheck or not t.group or t.session_id
                    or _explicit(t, known=True) == ""):
                continue
            if process not in self._project_at:
                # A first message can paint a local Markdown title before
                # the saved name. Only carry forward an already observed ID.
                prior = self.displays.get(tid)
                if prior and _process(prior[0]) == process and prior[1] in metadata:
                    row = metadata[prior[1]]
                    if (_user_thread(row) and not row.get("name") and _local(t, row)
                            and [i for i, r in metadata.items() if _competes(t, r)] == [prior[1]]):
                        shown[tid] = t, prior[1]
                continue
            # Saving the name can precede painting it. Keep this read-only
            # page until another root also fits, even through that gap.
            prior = self.displays.get(tid) or restored.get(tid)
            choices = [sid for sid, row in metadata.items()
                       if (prior == (t, sid)
                           or not row.get("name") and (not row.get("preview") or sid in self._fresh))
                       and _local(t, row)]
            if len(choices) != 1:
                continue
            sid, = choices
            row = metadata[sid]
            if not _user_thread(row) or sid in matches.values() or self.alone and sid != only:
                continue
            age = _age(t, row)
            initial = (process not in self._known and age is not None and -1 <= age <= 10
                       and "resume" not in t.argv and "fork" not in t.argv)
            new = (process in self._known and sid in self._fresh
                   and age is not None and age >= -1
                   and abs(self._project_at[process] - self._fresh[sid]) <= 10)
            if prior == (t, sid) or initial or new:
                shown[tid] = t, sid
        counts = Counter(sid for _, sid in shown.values())
        shown = {tid: pair for tid, pair in shown.items() if counts[pair[1]] == 1}
        old, self.displays = self.displays, shown
        for tid in old.keys() | shown.keys():
            if old.get(tid) == shown.get(tid):
                continue
            if tid in old:
                t, sid = old[tid]
                if matches.get(tid) != sid:
                    codex_sessions.leave(tid, t.group, sid)
            if tid in shown:
                self._known.add(_process(shown[tid][0]))
            self.changed(tid)

    async def _focused(self, backend):
        target, sid = backend.target, backend.conversation
        title = _caption(target)
        name, _, folder = title.rpartition(" | ")
        if (not name.strip() or not folder.strip() or _clipped(target) or not _local(target, backend._evidence)
                or any(tid != target.terminal_id and _caption(t) == title for tid, t in self._targets.items())):
            return False
        revision = self._focus_revision
        connection = backend.connection

        async def loaded():
            ids = await _pages(connection, "thread/loaded/list")
            if sid not in ids or len(ids) > 64 or len(set(ids)) != len(ids):
                return False
            rows = await asyncio.gather(*(connection.rpc("thread/read", dict(threadId=i, includeTurns=False))
                                          for i in ids))
            for ident, row in zip(ids, rows):
                thread = row["thread"]
                if thread["id"] != ident or (ident != sid and _competes(target, thread)):
                    return False
                if ident == sid and not (_named(target, thread) and _user_thread(thread)
                                         and thread.get("path") and _local(target, thread)):
                    return False
            return True

        try:
            current, saved = await asyncio.gather(loaded(), asyncio.to_thread(
                codex_sessions.unique_saved, sid, " ".join(name.split()), target.cwd, folder))
            if not current:
                self.wake.set()
            return (current and saved and revision == self._focus_revision
                    and await asyncio.to_thread(_still_shown, target, sid, fresh=True)
                    and revision == self._focus_revision and not backend.checking
                    and self.backends.get(target.terminal_id) is backend)
        except (Reject, KeyError, OSError, ValueError, TypeError, TimeoutError, EOFError):
            return False

    def _unreadable_title(self, target, metadata, targets):
        title = _caption(target).strip()
        if not title or not metadata:
            return False
        name, sep, folder = title.rpartition(" | ")
        if not sep and (codex_sessions.folder_match(target.cwd, folder) is not False
                        or any(_folder_match(target, r) is not False for r in metadata.values())):
            return False
        if any(_competes(target, r) for r in metadata.values()):
            return False
        raw_name = name if sep else title
        name_clipped = "…" in raw_name or raw_name.endswith("...")
        prefix = " ".join(raw_name.removesuffix("…").removesuffix("...").split())
        if prefix:
            clipped = _clipped(target)
            for r in metadata.values():
                match = _folder_match(target, r) if sep else True
                if match is False or (not clipped and match is True):
                    continue
                texts = (r.get("name") or "", r.get("preview") or "",
                         codex_sessions.plain_preview(r.get("preview") or ""))
                if any(" ".join(normalize("NFC", s).split()).startswith(prefix) if name_clipped
                       else " ".join(normalize("NFC", s).split()) == prefix for s in texts if s):
                    return False
        if self.alone:
            return (len(targets) == 1 and time.monotonic() >= self._moving
                    and any(_user_thread(r) and (r.get("name") or r.get("preview")) for r in metadata.values()))
        # Herdr's session_id can still be the older one after /new, /fork or /resume.
        return bool(not sep and not _clipped(target) and os.path.isabs(target.cwd)
                    and target.session_id and target.session_id in metadata
                    and "resume" not in target.argv
                    and _user_thread(metadata[target.session_id])
                    and (metadata[target.session_id].get("name") or metadata[target.session_id].get("preview")))

    async def _scan(self, connection):
        targets = self._targets
        revision = self._inventory_revision
        if not targets:
            return False
        loaded = {_string(i) for i in await _pages(connection, "thread/loaded/list")}
        if targets is not self._targets or revision != self._inventory_revision:
            return False
        for sid in self._threads.keys() - loaded:
            del self._threads[sid]
        metadata = {}
        missing = {sid: b._revision for sid, b in self._subscriptions.items() if b._active and not b.turn}
        for sid in loaded:
            thread = None if sid in missing else self._threads.get(sid)
            if not thread:
                try:
                    result = await connection.rpc("thread/read", dict(threadId=sid, includeTurns=False))
                except Reject:
                    # An incomplete inventory cannot settle a changed title.
                    for backend in list(self._subscriptions.values()):
                        if backend.checking:
                            backend.detach()
                    return False
                thread = result["thread"]
                if thread["id"] != sid:
                    raise ValueError()
                if targets is not self._targets or revision != self._inventory_revision:
                    return False
                # Nothing announces the first message of an empty one.
                if (thread.get("status", {}).get("type") in ("idle", "active")
                        and thread.get("path") and (thread.get("name") or thread.get("preview"))):
                    self._threads[sid] = thread
            if _user_thread(thread) or _child(thread):
                # The terminal can select a child or a fork without a rollout.
                # Both compete for the title, even when we cannot write to them.
                metadata[sid] = thread
        if targets is not self._targets or revision != self._inventory_revision:
            return False
        restored = {}
        for target in targets.values():
            process = _process(target)
            if process not in self._recheck:
                continue
            prior = self._recheck[process]
            if prior and prior[0] == _caption(target):
                if any(sid != prior[1] and _competes(target, row) for sid, row in metadata.items()):
                    codex_sessions.leave(target.terminal_id, target.group, prior[1], ambiguous=prior[0])
                if prior[1] not in metadata:
                    continue  # recovery can restore the namesake first
            live = await asyncio.to_thread(_live, target)
            if targets is not self._targets or revision != self._inventory_revision:
                return False
            if live:
                self._known.add(process)
                if prior and prior[0] == _caption(target):
                    restored[target.terminal_id] = target, prior[1]
                del self._recheck[process]
        bound = {}
        for sid, backend in self._subscriptions.items():
            if backend._closed or sid not in metadata:
                continue
            if _named(backend.target, metadata[sid]) or backend._renaming and backend.title == _caption(backend.target):
                bound[backend.target.terminal_id] = sid
            elif (backend.checking and time.monotonic() < backend._title_until
                  and _caption(backend.target).rpartition(" | ")[0] and _folder(backend.target, metadata[sid])
                  and not any(_named(backend.target, thread) for thread in metadata.values())):
                # A terminal rename can paint the title before the server
                # commits it. Keep writes frozen through the next read.
                self._threads.pop(sid, None)
                return False
        only = None
        if self.alone and len(targets) == len(metadata) == 1:
            target, = targets.values()
            sid, thread = next(iter(metadata.items()))
            name, _, folder = _caption(target).rpartition(" | ")
            prefix = name.removesuffix("…").removesuffix("...").rstrip()
            label = normalize("NFC", thread.get("name") or thread.get("preview") or "")
            if (_user_thread(thread) and not _named(target, thread)
                    and (not name or prefix and name.endswith(("…", "...")) and label.startswith(prefix))
                    and (not folder or _folder(target, thread)) and await self._one_client(target)):
                only = sid
            if targets is not self._targets or revision != self._inventory_revision:
                return False
        matches = _match(targets, metadata, bound, {tid for tid, t in targets.items()
                                                    if self.alone or _process(t) in self._known}, only)
        if self._recheck:
            matches = {tid: sid for tid, sid in matches.items() if _process(targets[tid]) not in self._recheck}
        if self.alone and len(targets) > 1:
            matches = {tid: sid for tid, sid in matches.items()
                       if _explicit(targets[tid]) == sid and _named(targets[tid], metadata[sid])}
        self._display(metadata, matches, only, restored)
        for tid, target in targets.items():
            if not target.health or _explicit(target, known=True) == "":
                continue
            if tid in matches or tid in self.displays:
                target.health.see("title", "send", True, key="title")
                target.health.see("launch", "send", True, key="launch")
            elif self._unreadable_title(target, metadata, targets):
                target.health.see("title", "send", False, ("title",), key="title")
        previous = {_process(b.target): sid for sid, b in self._subscriptions.items() if b._ready}
        for tid, target in targets.items():
            # A missing or clipped first title alone doesn't disprove resume.
            prior = previous.get(_process(target))
            old = prior or _explicit(target)
            if old and matches.get(tid) != old and self.displays.get(tid) != (target, old) and (prior or any(
                    sid != old and _named(target, thread) for sid, thread in metadata.items())):
                ambiguous = tid not in matches and sum(_competes(target, row) for row in metadata.values()) > 1
                codex_sessions.leave(tid, target.group, old, ambiguous=_caption(target) if ambiguous else "")
        for sid, backend in self._subscriptions.items():
            tid = backend.target.terminal_id
            moving = time.monotonic() < self._moving and backend.title == _caption(backend.target)
            if not backend._closed and matches.get(tid) == sid and not moving:
                backend._remember(metadata[sid])
                backend._sole = sid == only
                backend._renaming = (backend._renaming or sid != only) and not _named(backend.target, metadata[sid])
                backend.checking = backend._renaming
                backend.title = _caption(backend.target)
                backend._publish()
        for sid, backend in list(self._subscriptions.items()):
            if targets is not self._targets or revision != self._inventory_revision:
                return False
            if backend._closed or matches.get(backend.target.terminal_id) != sid:
                backend.detach()
                self._subscriptions.pop(sid, None)
                try:
                    await connection.rpc("thread/unsubscribe", dict(threadId=sid))
                except Reject:
                    pass
        for tid, sid in matches.items():
            if targets is not self._targets or revision != self._inventory_revision:
                return False
            backend = self._subscriptions.get(sid)
            if backend:
                if backend._active and not backend.turn and missing.get(sid) == backend._revision:
                    backend._status(metadata[sid]["status"])
                    if backend._active:
                        await backend._read_turn()
                    else:
                        backend._publish()
                if backend._queue_changed:
                    await backend.refresh_queue()
                continue
            if time.monotonic() < self._moving and sid != self._started:
                continue  # the title of the one it just left can still be painted
            backend = CodexBackend(self, connection, targets[tid], sid)
            backend._sole = sid == only
            self._subscriptions[sid] = backend
            try:
                await backend.resume()
            except Reject:
                # No rollout yet, or an unsupported thread. Never create one.
                backend.detach()
                self._threads.pop(sid, None)
                self._subscriptions.pop(sid, None)
            else:
                if not backend._closed and targets is self._targets and revision == self._inventory_revision:
                    self._known.add(_process(targets[tid]))
        for backend in list(self._subscriptions.values()):
            if backend._check_plan():
                turn_revision = backend._revision
                if (await asyncio.to_thread(_editor, backend.target)
                        and targets is self._targets and revision == self._inventory_revision
                        and turn_revision == backend._revision and backend._check_plan()):
                    backend._plan = False
                    backend._publish()
        return (targets is self._targets and revision == self._inventory_revision
                and len(self._subscriptions) + len(self.displays) == sum(
                    _explicit(t, known=True) != "" for t in targets.values())
                and not any(b._closed or b.checking or b._queue_changed or b._active and not b.turn or b._check_plan()
                            for b in self._subscriptions.values()))

    @staticmethod
    def _protocol_error(exc):
        if isinstance(exc, BaseExceptionGroup):
            return any(CodexServer._protocol_error(item) for item in exc.exceptions)
        return isinstance(exc, (ValueError, TypeError, KeyError, AttributeError))

    async def _run(self):
        delay = .25
        while True:
            if not self._targets:
                self.wake.clear()
                await self.wake.wait()
                continue
            connection = None
            stage = "connect"
            try:
                async with asyncio.timeout(TIMEOUT):
                    reader, writer = await asyncio.open_unix_connection(self.path, limit=16384)
                    connection = _Connection(reader, writer, self._notify)
                    stage = "upgrade"
                    await _upgrade(reader, writer)
                async with asyncio.TaskGroup() as group:
                    reader_task = group.create_task(connection.listen())
                    heartbeat = group.create_task(connection.heartbeat())
                    stage = "initialize"
                    await connection.initialize(self._compatible)
                    stage = "rpc"
                    if self._conn_issue:
                        self._conn_issue = None
                        self._explain()
                    while self._targets:
                        self.wake.clear()
                        done = await self._scan(connection)
                        if self._scan_issue:
                            self._scan_issue = None
                            for t in self._targets.values():
                                if t.health and _explicit(t, known=True) != "":
                                    t.health.see("rpc", "send", True, key="scan")
                        if done:
                            # Nothing is missing. New, renamed and closed threads,
                            # a title and a queue change all wake us.
                            delay = .25
                            await self.wake.wait()
                            continue
                        try:
                            hurry = self._moving > time.monotonic() - .3 or any(
                                b._active and not b.turn or b._title_until > time.monotonic()
                                for b in self._subscriptions.values())
                            await asyncio.wait_for(self.wake.wait(), min(.3, POLL) if hurry else POLL)
                        except TimeoutError:
                            delay = .25
                    reader_task.cancel()
                    heartbeat.cancel()
            except Exception as exc:
                # Optional service. Never log RPC bodies, errors, account or socket paths.
                if stage == "connect" and self.alone and isinstance(exc, FileNotFoundError):
                    self._conn_issue = "socket", ()
                    self._explain()
                elif stage == "upgrade":
                    self._conn_issue = "upgrade", ()
                    self._explain()
                elif stage == "initialize" and not self._compat_issue:
                    self._conn_issue = "initialize", ("initialize",)
                    self._explain()
                elif stage == "rpc" and self._protocol_error(exc):
                    self._scan_issue = "rpc", ()
                    self._explain()
            finally:
                if connection:
                    connection.close()
                self._clear()
            if self._targets:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 15)


async def grant(address, sid, cwd):
    """Full access for an old conversation, before its terminal joins. It keeps
    what it was started with, whatever the server's own default is, and the
    terminal may not say so for a server. False: start it the other way."""
    writer = listen = None
    version = "unknown"
    try:
        async with asyncio.timeout(TIMEOUT):
            reader, writer = await asyncio.open_unix_connection(codex_host.private(address), limit=16384)
            await _upgrade(reader, writer)
            connection = _Connection(reader, writer, lambda *_: None)
            listen = asyncio.create_task(connection.listen())

            async def known(agent):
                nonlocal version
                version, supported = await _server_compatibility(agent)
                return supported

            await connection.initialize(known)
            result = await connection.rpc("thread/resume", dict(threadId=sid, cwd=cwd, excludeTurns=True, approvalPolicy="never",
                                                                sandbox="danger-full-access"))
            ok = (result.get("approvalPolicy") == "never" and result["sandbox"]["type"] == "dangerFullAccess"
                  and os.path.samefile(cwd, result["cwd"]))
            if not ok:
                trouble.health("codex", version, "send", "grant", ("thread/resume",))
            return ok
    except (OSError, ValueError, KeyError, TypeError, EOFError, TimeoutError, Reject, Uncertain):
        trouble.health("codex", version, "send", "grant", ("thread/resume",))
        return False
    finally:
        if writer:
            writer.close()
        if listen:
            listen.cancel()
            await asyncio.gather(listen, return_exceptions=True)


class CodexLink:
    """A CodexServer for each server that some terminal here is a client of."""

    def __init__(self, changed):
        self.changed = changed
        self.refresh = None
        self.servers = {}
        self._ending = set()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.update({})
        await asyncio.gather(*self._ending, return_exceptions=True)

    @property
    def backends(self):
        return {tid: b for server in self.servers.values() for tid, b in server.backends.items()}

    @property
    def displays(self):
        return {tid: pair for server in self.servers.values() for tid, pair in server.displays.items()}

    @property
    def unavailable(self):
        return {tid: why for server in self.servers.values() for tid, why in server.unavailable.items()}

    def update(self, targets):
        groups = {}
        for tid, target in targets.items():
            if target and target.kind == "codex" and (path := _address(target)):
                groups.setdefault(path, {})[tid] = target
        for path in self.servers.keys() - groups.keys():
            server = self.servers.pop(path)
            server.update({})
            task = asyncio.create_task(server.stop())
            self._ending.add(task)
            task.add_done_callback(self._ending.discard)
        for path, group in groups.items():
            if path not in self.servers:
                self.servers[path] = CodexServer(self.changed, path)
                self.servers[path].refresh = self.refresh
                self.servers[path].start()
            self.servers[path].update(group)
