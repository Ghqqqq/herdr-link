"""A second client of the local Codex app-server. No daemon or thread is started here.

Build Targets on the snapshot worker with pane_target(pane, process_info).
On the loop, use 'async with CodexServer(changed) as server', update all targets
together and take a backend from server.backends once, before an action.
"""
import asyncio
import base64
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
from wire import NONCE, Reject, encode, require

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
            elif not sid:
                return ""
    return sid


def _address(target):
    """The socket of the server this terminal is a client of."""
    # An old resume argument can disagree with a live id after /resume.
    # Contacting the socket alone gives no authority to bind that id.
    if _explicit(target, known=True) == "":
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


def _still_shown(target, sid):
    # A retry may precede the next snapshot, even after a change of focus.
    import herdr
    try:
        pane = herdr.resolve(target.terminal_id)
        ref = herdr.session_ref(pane)
        return (pane["kind"] == "codex" and pane["pane_id"] == target.pane_id
                and not (pane.get("codex_moving") or pane.get("launch_pending") or pane.get("unsupported"))
                and (not ref or ref["kind"] == "id" and ref["value"] == sid)
                and caption(pane.get("terminal_title_stripped") or pane.get("terminal_title")) == _caption(target)
                and herdr.foreground(pane) == target.group)
    except (Reject, OSError, KeyError, ValueError):
        return False


def _caption(target):
    return caption(target.title)


def _lookup(target):
    return _binding(target) + (_caption(target), target.cwd)


def _folder(target, thread):
    folder = _caption(target).rpartition(" | ")[2]
    cwd = thread.get("cwd") or ""
    return codex_sessions.folder_matches(cwd, folder)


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


def _contested(tid, sid, thread, targets):
    """Another window has as good a claim. One started with the id beats a guess."""
    own = _explicit(targets[tid]) == sid
    for other, target in targets.items():
        if other != tid:
            claim = _explicit(target)
            if (claim == sid and _named(target, thread)
                    or not own and claim is None and _fits(target, thread)):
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
            choices = [sid for sid, thread in metadata.items() if _named(target, thread)
                       or sid == bound.get(tid) and _folder(target, thread)]
        if len(choices) != 1:
            continue
        sid, = choices
        if _explicit(target) == "" and sid != own:
            continue
        thread = metadata[sid]
        if (_user_thread(thread) and thread.get("path") and (sid in (own, bound.get(tid), only)
                or tid in known and _local(target, thread) or _fits(target, thread))
                and not _contested(tid, sid, thread, targets)):
            result[tid] = sid
    return result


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
    "thread/turns/list", "thread/queue/list", "thread/queue/add", "thread/settings/update", "turn/start", "turn/steer",
    "turn/interrupt",
}
# Generated with codex-cli 0.180.0 and --experimental. See CODEX_SERVER.md.
SCHEMA_DIGEST = "c2b5682e594eba35febe5be150c8641743888b2c7bd7ec2b3c9014f17db8d61c"
SCHEMA_TIMEOUT = 8
SCHEMA_RETRY = 60
_versions = {}
_version_lock = threading.Lock()
OPEN = "<send_user_message_question_reply>"
CLOSE = "</send_user_message_question_reply>"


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
    with tempfile.TemporaryDirectory(prefix="herdr-schema-") as home:
        env = dict(HOME=home, CODEX_HOME=home, PATH=os.defpath + ":/opt/homebrew/bin")

        def run(*args):
            return subprocess.run([cli, *args], cwd=home, env=env, check=True, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=deadline - time.monotonic()).stdout.strip()

        expected = ("codex-cli " + version).encode()
        if run("--version") != expected:
            return False
        out = Path(home) / "schema"
        run("app-server", "generate-json-schema", "--experimental", "--out", str(out))
        if run("--version") != expected:  # an update raced generation
            return False
        with (out / "codex_app_server_protocol.schemas.json").open("rb") as f:
            return _schema_digest(json.load(f)) == SCHEMA_DIGEST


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
                supported = False
            _versions[version] = supported, time.monotonic() + SCHEMA_RETRY
        return supported


def _json(value):
    return encode(value).decode()


def _question(q, key, *, asynchronous=False):
    if q.get("isSecret"):
        raise ValueError()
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
    for change in changes:
        path = _string(change["path"])
        kind = change.get("kind") or change
        op = kind.get("type", "update")
        target = kind.get("move_path") or path
        paths.append(path)
        if target != path:
            paths.append(_string(target))
        if len(patch) >= limit:
            cut = True
            continue
        diff = change.get("diff") or change.get("unified_diff") or change.get("content") or ""
        if not diff and target == path and op == "update":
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
    return "\n".join(paths), patch.decode(), cut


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
            if not detail.strip() and not network:
                raise ValueError()
            decisions = p.get("availableDecisions")
        else:
            title = edits_title
            reason = reason or "Apply proposed file edits"
            detail, diff, *cut = edits
            if any(cut):
                reason = CUT + reason
            # 0.180 has no decision list for files. These are the three
            # FileChangeApprovalDecision variants offered by its terminal.
            decisions = p.get("availableDecisions", ["accept", "acceptForSession", "cancel"])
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
        for d in p.get("availableDecisions", ["accept", "decline"]):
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
        add(_decision("accept"), dict(decision="approved"))
        add(_decision("cancel"), dict(decision="abort"))
    elif method == MCP:
        # Only plain confirmation. Links, identity proofs and custom forms
        # belong to the terminal that owns the MCP interaction.
        schema = p["requestedSchema"]
        if (p["mode"] != "form" or schema.get("type") != "object" or schema["properties"] != {}
                or schema.get("required") or p.get("_meta")):
            raise ValueError()
        title = _string(p["message"])
        reason = "\n\n".join(filter(None, (_string(p["serverName"]), reason)))
        add(Option("accept", "Accept", "accept"), dict(action="accept", content={}))
        add(Option("decline", "Decline and continue", "reject"), dict(action="decline"))
        add(Option("cancel", "Cancel this request", "reject"), dict(action="cancel"))
    else:
        raise ValueError()
    note = "\n\n".join(filter(None, ("Environment: " + environment if environment else "", reason)))
    warning = "\n".join(dict.fromkeys(warnings))
    if (not options or len(detail.encode()) > 4096 or len(title) > 160
            or max(len(note.encode()), len(warning.encode())) > 1024
            or any(len(o.label) > 512 or len(o.hint) > 1024 for o in options)):
        raise ValueError()
    return (Question("decision", title, tuple(options), detail, note=note, warning=warning, diff=diff),), choices


def _request(method, p, edits=("", "")):
    if method == INPUT:
        questions, choices = _choices(p["questions"]), {}
    elif method == ASYNC:
        item = p["item"]
        questions, choices = _choices(item["questions"], _string(item["id"])), {}
    else:
        questions, choices = _approval(method, p, edits)
    at = p.get("startedAtMs")
    ident = secrets.token_hex(16)
    if method == ASYNC:
        # Every bridge offers it, and an answer is an ordinary message. The
        # same id everywhere lets the shared record admit just one.
        ident = hashlib.sha256(json.dumps([p["turnId"], p["item"]["id"]]).encode()).hexdigest()[:32]
    req = Request("cx_" + ident, "approval" if choices else "choice", questions,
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
        require(a and isinstance(a.text, str) and (not a.text or question.free_text))
        require(a.options or a.text.strip())
        require(question.multi or len(a.options) + bool(a.text) == 1)
        labels = [o.label for o in question.options if o.id in a.options]
        require(len(labels) == len(a.options))
        if a.text:
            labels.append(a.text)
        result[question.id] = dict(answers=labels)
    return result


def _async_text(questions, values):
    replies = [dict(answer=values[q.id]["answers"][0], question=q.title, questionItemId=q.id)
               for q in questions]
    return OPEN + "\n" + _json(replies) + "\n" + CLOSE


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
        self.queued = ()
        self.requests = {}
        self.echoes = {}
        self._pending = {}
        self._unknown = set()
        self._files = {}
        self._waiting = False
        self._active = False
        self._plan = False
        self._compacting = False
        self._queue_changed = True
        self._has_queue = False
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
        self._renaming = False
        self._evidence = {}
        self.title = _caption(target)  # as last seen to name this conversation

    @property
    def cwd(self):
        return self._evidence.get("cwd")

    def _remember(self, thread):
        self._evidence = {k: thread.get(k) for k in ("name", "preview", "cwd", "createdAt")}

    def _publish(self):
        if self._closed or not self._ready:
            return
        self.state = ("needs_you" if self.requests or self._waiting else
                      "working" if self.turn or self._active else "idle")
        can = ABILITIES
        unavailable = self.connection.unsupported
        if ("turn/steer" if self.turn else "turn/start") in unavailable:
            can = can - {"send", "files"}
            if any(r.method == ASYNC for r in self._pending.values()):
                can = can - {"requests", "answer"}
        if "turn/interrupt" in unavailable:
            can = can - {"stop"}
        if "thread/settings/update" in unavailable:
            can = can - {"engine"}
        if not self._has_queue:
            can = can - {"queue"}
        if self._plan and not self.turn:
            # Implement-this-plan is a TUI dialog, not a server request.
            can = can - {"requests", "answer", "send", "files"}
        if self._waiting and all(r.optional for r in self.requests.values()):
            # Keep follow-ups, but let the screen show the unreplayed blocker.
            can = can - {"requests", "answer", "send", "files"}
        if any(p.method == FILE and not self.requests[rid].questions[0].detail.strip()
               for rid, p in self._pending.items()):
            # A replay can arrive before the patch. Leave the dialog to the
            # screen until we can say which files the user would authorize.
            can = can - {"requests", "answer"}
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
            can = self.soon = frozenset()
        self.can = can
        tid = self.target.terminal_id
        self.attached = bool(self.can)
        if self.attached:
            self.server.backends[tid] = self
        elif self.server.backends.get(tid) is self:
            del self.server.backends[tid]
        current = (self.target, self.can, self.soon, self.state, self.turn, self.queued,
                   tuple(self.requests), tuple(self.echoes.items()))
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

    def _clear_async(self):
        for rid, pending in list(self._pending.items()):
            if pending.method == ASYNC:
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
        except (ValueError, TypeError, AttributeError, KeyError):
            if method != ASYNC and not (method == INPUT and params.get("isBlocking") is False):
                self._unknown.add(key)
            return
        self.requests[req.id] = req
        self._pending[req.id] = _Pending(method, key, choices)

    def _patch(self, item_id, changes):
        edits = _edits(changes)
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
                updated, _ = _request(FILE, req.raw, edits)
            except (ValueError, TypeError, AttributeError, KeyError):
                self._unknown.add(pending.key)
                self._remove(rid)
                continue
            if edits[2] or updated.questions != req.questions:
                self.requests = {updated.id if k == rid else k: updated if k == rid else v
                                 for k, v in self.requests.items()}
                self._pending[updated.id] = self._pending.pop(rid)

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
                    self._clear_async()
                return
            for rid, req in list(self.requests.items()):
                if self._pending[rid].method == ASYNC and any(q.id in answered for q in req.questions):
                    # Invalidate any answer prepared against the old group.
                    rest = tuple(q for q in req.questions if q.id not in answered)
                    pending = self._pending[rid]
                    self._remove(rid)
                    if rest:
                        identity = encode([turn, pending.key, [q.id for q in rest]])
                        new = replace(req, id="cx_" + hashlib.sha256(identity).hexdigest()[:32], questions=rest)
                        self.requests[new.id] = new
                        self._pending[new.id] = pending
        elif kind == "fileChange":
            self._patch(_string(item["id"]), item["changes"])
        elif kind == "plan":
            self._plan = True

    def _status(self, status):
        if status["type"] not in ("idle", "active"):
            raise ValueError()
        self._active = status["type"] == "active"
        flags = status.get("activeFlags", [])
        if not isinstance(flags, list) or set(flags) - {"waitingOnApproval", "waitingOnUserInput"}:
            raise ValueError()
        self._waiting = bool(flags)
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
                self._unknown.add(key)
        elif method == "serverRequest/resolved":
            key = _id(p["requestId"])
            self._unknown.discard(key)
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
                self.turn = None
                self._compacting = False
                self._clear_async()
                self._active = self._waiting = False
                self._files.clear()
                if p["turn"].get("status") != "completed":
                    self._plan = False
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
        except Reject:
            self._has_queue = False
            self.queued = ()
        else:
            self.queued = tuple(Queued(_string(row["id"]),
                                       "\n".join(_string(i["text"]) for i in row["input"] if i["type"] == "text"),
                                       _nonce(row.get("clientUserMessageId"))) for row in rows)
            self._has_queue = True
        self._publish()

    async def resume(self):
        sid = self.conversation
        target = self.target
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
            for item in turn["items"]:
                self._item(item, turn["id"], history=True)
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
            self._queue_changed = True
            self.server.wake.set()
        elif turn:
            result = await self._effect("turn/steer", dict(params, expectedTurnId=turn))
            if result.get("turnId") != turn:
                self.connection.close()
                raise Uncertain()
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
        require(not self._waiting, "prompt_pending")

    async def send(self, text, files, nonce):
        queue = retried = recheck = False
        delays = iter(BUSY_RETRY)
        ability = "files" if files else "send"
        try:
            async with asyncio.timeout(SEND_TIMEOUT):
                while True:
                    await self._verify_client(ability)
                    if recheck and before_write.get() is not None:
                        require(await asyncio.to_thread(_still_shown, self.target, self.conversation), "changed")
                    self._check_send(ability)
                    turn, revision = self.turn, self._revision
                    self._writing = True
                    try:
                        return await self._send(text, files, "herdr-link:" + nonce, queue=queue)
                    except _Refusal as error:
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
        values = _answers(req, answers)
        self._writing = True
        try:
            if pending.method == ASYNC:
                require(self.turn and req.turn == self.turn, "prompt_changed")
                require(not self._waiting, "busy")
                await self._send(_async_text(req.questions, values), (), request_id)
                if request_id in self.requests:
                    self._remove(request_id)
                    self._publish()
                return
            if pending.method == INPUT:
                result = dict(answers=values)
            else:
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


class CodexServer:
    """One connection, with a fresh set of subscriptions after every interruption."""

    def __init__(self, changed, path=None):
        self.changed = changed
        self.path = path or socket_path()
        # A private address can still have more than one client.
        self.alone = bool(codex_host.private("unix://" + self.path))
        self.unavailable = {}
        self._version_issue = ""
        self.backends = {}
        self.wake = asyncio.Event()
        self._targets = {}
        self._subscriptions = {}
        self._inventory_revision = 0
        self._threads = {}
        self._known = set()
        self._recheck = set()
        self._moving = 0
        self._started = None
        self._task = None

    async def _compatible(self, agent):
        match = (re.match(r"^[^ /]+/([0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.+-]+)?)(?: |$)", agent)
                 if isinstance(agent, str) else None)
        version = match[1] if match and len(match[1]) <= 64 else "unknown"
        supported = (bool(re.fullmatch(r"0\.180\.[0-9]+", version)) or
                     version != "unknown" and await asyncio.to_thread(_compatible_version, version))
        self._version_issue = "" if supported else "version " + version
        self._explain()
        return supported

    def _explain(self):
        old = self.unavailable
        self.unavailable = {tid: self._version_issue for tid, t in self._targets.items()
                            if self._version_issue and _explicit(t) != ""}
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

    def update(self, targets):
        current = {tid: t for tid, t in targets.items() if t and t.kind == "codex" and t.terminal_id == tid}
        if current == self._targets and all(t.agent_status == self._targets[tid].agent_status
                                           for tid, t in current.items()):
            return
        rescan = (current.keys() != self._targets.keys()
                  or any(_lookup(t) != _lookup(self._targets[tid]) for tid, t in current.items()))
        if rescan:
            self._targets = current
            self._known.intersection_update(map(_process, current.values()))
            self._recheck.intersection_update(map(_process, current.values()))
        else:
            # No evidence changed. Let a scan in flight finish with the new
            # Targets, even if the TUI animates its title on every snapshot.
            self._targets.update(current)
        if not current:
            self._version_issue = ""
        self._explain()
        # Revoke immediately. A held object can never write into a new pane.
        for backend in list(self._subscriptions.values()):
            old = backend.target
            new = current.get(old.terminal_id)
            if (not new or _binding(old) != _binding(new)
                    or self.alone and len(current) > 1 and (_explicit(new) != backend.conversation
                                                            or not _named(new, backend._evidence))
                    or _contested(old.terminal_id, backend.conversation, backend._evidence, current)):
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
            self.wake.set()

    def _clear(self):
        for backend in list(self._subscriptions.values()):
            backend.detach()
        self._subscriptions.clear()
        self._threads.clear()
        if not self.alone:
            self._recheck.update(_process(t) for t in self._targets.values()
                                 if t.argv and _process(t) in self._known)
        self._known.clear()

    def _notify(self, method, message):
        params = message.get("params", {})
        if not isinstance(params, dict):
            raise ValueError()
        sid = params.get("threadId") or params.get("conversationId")
        if method == "thread/started":
            sid = sid or (params.get("thread") or {}).get("id")
        if method.startswith("thread/"):
            self._threads.pop(sid, None)
        if method == "thread/started" and self.alone and _user_thread(params.get("thread") or {}):
            # Only its own terminal starts one here, with /new or /fork.
            # The new title follows a moment later. Until then nothing is sure.
            self._moving, self._started = time.monotonic() + 1.5, sid
            for tid, target in self._targets.items():
                old = _explicit(target)
                if old and sid and old != sid and old not in self._subscriptions:
                    codex_sessions.leave(tid, target.group, old)
        if method in ("thread/started", "thread/name/updated"):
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

    async def _scan(self, connection):
        targets = self._targets
        revision = self._inventory_revision
        if not targets:
            return False
        loaded = {_string(i) for i in await _pages(connection, "thread/loaded/list")}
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
        for target in targets.values():
            process = _process(target)
            if process not in self._recheck:
                continue
            live = await asyncio.to_thread(_live, target)
            if targets is not self._targets or revision != self._inventory_revision:
                return False
            if live:
                self._known.add(process)
                self._recheck.discard(process)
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
        previous = {_process(b.target): sid for sid, b in self._subscriptions.items() if b._ready}
        for tid, target in targets.items():
            # A missing or clipped first title alone doesn't disprove resume.
            prior = previous.get(_process(target))
            old = prior or _explicit(target)
            if old and matches.get(tid) != old and (prior or any(
                    sid != old and _named(target, thread) for sid, thread in metadata.items())):
                codex_sessions.leave(tid, target.group, old)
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
                del self._subscriptions[sid]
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
                del self._subscriptions[sid]
            else:
                if not backend._closed and targets is self._targets:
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
                and len(self._subscriptions) == sum(_explicit(t, known=True) != "" for t in targets.values())
                and not any(b._closed or b.checking or b._queue_changed or b._active and not b.turn or b._check_plan()
                            for b in self._subscriptions.values()))

    async def _run(self):
        delay = .25
        while True:
            if not self._targets:
                self.wake.clear()
                await self.wake.wait()
                continue
            connection = None
            try:
                async with asyncio.timeout(TIMEOUT):
                    reader, writer = await asyncio.open_unix_connection(self.path, limit=16384)
                    connection = _Connection(reader, writer, self._notify)
                    await _upgrade(reader, writer)
                async with asyncio.TaskGroup() as group:
                    reader_task = group.create_task(connection.listen())
                    heartbeat = group.create_task(connection.heartbeat())
                    await connection.initialize(self._compatible)
                    while self._targets:
                        self.wake.clear()
                        if await self._scan(connection):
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
            except Exception:
                # Optional service. Never log RPC bodies, errors, account or socket paths.
                pass
            finally:
                if connection:
                    connection.close()
                self._clear()
            if self._targets:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 15)


async def grant(address, sid):
    """Full access for an old conversation, before its terminal joins. It keeps
    what it was started with, whatever the server's own default is, and the
    terminal may not say so for a server. False: start it the other way."""
    writer = listen = None
    try:
        async with asyncio.timeout(TIMEOUT):
            reader, writer = await asyncio.open_unix_connection(codex_host.private(address), limit=16384)
            await _upgrade(reader, writer)
            connection = _Connection(reader, writer, lambda *_: None)
            listen = asyncio.create_task(connection.listen())

            async def known(agent):
                return True

            await connection.initialize(known)
            result = await connection.rpc("thread/resume", dict(threadId=sid, excludeTurns=True, approvalPolicy="never",
                                                                sandbox="danger-full-access"))
            return result.get("approvalPolicy") == "never" and result["sandbox"]["type"] == "dangerFullAccess"
    except (OSError, ValueError, KeyError, TypeError, EOFError, TimeoutError, Reject, Uncertain):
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
                self.servers[path].start()
            self.servers[path].update(group)
