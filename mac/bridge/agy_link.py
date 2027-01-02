"""Local Antigravity CLI. A stream observes a conversation, never a terminal image.

Only cli_<port>.json may supply a credential. Pin the accepted TCP connection
to its listener *before* reading that file. No proxy, redirect or HTTP retry.
"""
import asyncio
import base64
from contextlib import aclosing, asynccontextmanager
import ctypes
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import struct
import subprocess
import time

from backend import Option, Provider, Question, Queued, Request, Uncertain, before_write
from feed._files import FeedUnavailable
from feed._proto import Message
from feed._shared import Display
import files as attachments
from readers import failure
from wire import Reject, WaitTurn, encode, integer, nonce as check_nonce, require, token, typed


_SERVICE = "/exa.language_server_pb.LanguageServerService/"
_MAX = 64 << 20
_STATUS = "CASCADE_RUN_STATUS_"
_WAIT = "CORTEX_STEP_STATUS_WAITING"
_SOURCE = "CORTEX_STEP_SOURCE_USER_EXPLICIT"
# WaitMsBeforeAsync. A command that gets less was meant for the background from the start.
PATIENCE = 1000
_SCOPE = "PERMISSION_SCOPE_"
_DISPLAY = Display("")
_AGY = {"agy", "antigravity-cli"}
_ERRORS = (OSError, ValueError, TypeError, LookupError, AttributeError, RecursionError, OverflowError,
           asyncio.IncompleteReadError, subprocess.SubprocessError, FeedUnavailable, Reject)
_versions = {}


def _server_version(server):
    path = getattr(server, "path", None)
    stamp = getattr(server, "stamp", None)
    return _versions.get((path, stamp)) if path and stamp else None


class _ShapeError(ValueError):
    def __init__(self, *fields):
        self.fields = fields


class _TerminalOnly(ValueError):
    """Intentionally left to the terminal (unsupported interaction kind or over our limits)."""


class _UnknownWrite(ValueError):
    """Even a familiar screen button could approve a different operation."""


_TERMINAL_INTERACTIONS = frozenset((
    "filePermission", "runCommand", "sendCommandInput", "confirmCommand",
    "mcp", "mcpTool", "mcpElicitation", "mcpAuthentication", "elicitation",
    "artifactReview", "planReview", "reviewArtifact", "reviewChanges", "notifyUser",
    "confirmBrowserSetup", "openBrowserUrl", "browserAction",
))
_TERMINAL_ACTIONS = frozenset(("browser", "mcp", "read_file", "delete_file"))


def _check(ok):
    if not ok:
        raise ValueError()


def _lsof(*args):
    result = subprocess.run(["/usr/sbin/lsof", "-nP", *args, "-Fpcn"], timeout=2,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    _check(result.returncode in (0, 1))
    pid = name = None
    for line in result.stdout.decode("utf8", "replace").splitlines():
        if line.startswith("p"):
            pid, name = int(line[1:]), None
        elif line.startswith("c"):
            name = line[1:]
        elif line.startswith("n") and pid and name:
            yield pid, name, line[1:]


_libproc = ctypes.CDLL("/usr/lib/libproc.dylib")


def _descriptors(pid):
    size = _libproc.proc_pidinfo(pid, 1, ctypes.c_uint64(0), None, 0)  # PROC_PIDLISTFDS
    if size <= 0:
        return
    rows = ctypes.create_string_buffer(size + 256)
    size = _libproc.proc_pidinfo(pid, 1, ctypes.c_uint64(0), rows, len(rows))
    yield from struct.iter_unpack("iI", rows.raw[:max(0, size) // 8 * 8])


def _connections(pid):
    """Its TCP sockets on IPv4 as lsof writes them, in a tenth of a millisecond
    instead of forty. Falls back to lsof if macOS changes the structure."""
    found = set()
    for fd, kind in _descriptors(pid):
        if kind != 2:  # PROX_FDTYPE_SOCKET
            continue
        info = ctypes.create_string_buffer(1024)
        size = _libproc.proc_pidfdinfo(pid, fd, 3, info, len(info))  # socket_fdinfo
        if size <= 0:
            continue  # closed meanwhile
        if size != 792:
            return {address for owner, _, address in _lsof("-a", "-p", str(pid), "-iTCP") if owner == pid}
        family, sort = (struct.unpack_from("i", info, at)[0] for at in (184, 256))
        if (family, sort) != (socket.AF_INET, 2):  # SOCKINFO_TCP
            continue
        theirs, ours, state = (struct.unpack_from("i", info, at)[0] for at in (264, 268, 344))
        end = lambda at, port: f"{socket.inet_ntoa(info.raw[at:at+4])}:{socket.ntohs(port & 0xffff)}"
        address = end(324, ours)
        found.add(address if state == 1 else f"{address}->{end(308, theirs)}")  # TSI_S_LISTEN
    return found


def _name(pid):
    name = ctypes.create_string_buffer(256)
    return name.value.decode("utf8", "replace") if _libproc.proc_name(pid, name, len(name)) > 0 else ""


def _path(pid, fd):
    info = ctypes.create_string_buffer(1200)  # vnode_fdinfowithpath, the path is last
    if _libproc.proc_pidfdinfo(pid, fd, 2, info, 1200) == 1200:
        return info.raw[176:].split(b"\0")[0]
    return b""


def _held(pid, folder):
    """The conversations this very process has open. It holds one lock per
    conversation it shows, and changes it at once on /clear and /resume. What
    Herdr knows follows with the next message. No file is opened or read."""
    prefix = os.fsencode(folder) + b"/"
    held = {}
    for fd, kind in _descriptors(pid):
        if kind == 1:  # PROX_FDTYPE_VNODE
            path = _path(pid, fd)
            if path.startswith(prefix) and path.endswith(b".lock"):
                held[path[len(prefix):-5].decode("ascii", "replace")] = fd
    return held


def _stamp(st):
    _check(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
           and not st.st_mode & 0o077 and 0 < st.st_size < 65536)
    return st.st_dev, st.st_ino, st.st_mtime_ns


@dataclass(frozen=True)
class _Endpoint:
    path: Path
    port: int
    pid: int
    stamp: tuple


def _listeners(root, pid):
    if not root.is_dir() or root.is_symlink() or _name(pid) not in _AGY:
        return []
    found = []
    for address in _connections(pid):
        if m := re.fullmatch(r"127\.0\.0\.1:([1-9]\d{0,4})", address):
            path = root / f"cli_{m[1]}.json"
            if path.exists():
                found.append(_Endpoint(path, int(m[1]), pid, _stamp(path.lstat())))
    return found


def _credential(endpoint, local):
    address = f"127.0.0.1:{endpoint.port}"
    # A listening socket alone is vulnerable to a port changing owners between
    # lookup and connect. Require this exact accepted peer in the same PID.
    end = time.monotonic() + .5
    while True:
        owned = _connections(endpoint.pid)
        # Connected is not yet accepted. The process picks it up in a moment.
        if address not in owned or f"{address}->127.0.0.1:{local}" in owned or time.monotonic() > end:
            break
        time.sleep(.002)
    if not (_name(endpoint.pid) in _AGY and address in owned and f"{address}->127.0.0.1:{local}" in owned):
        raise ConnectionError()
    fd = os.open(endpoint.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        try:
            if _stamp(os.fstat(fd)) != endpoint.stamp:
                raise ConnectionError()
            record = json.loads(stream.read(65536))
            if _stamp(os.fstat(fd)) != endpoint.stamp:
                raise ConnectionError()
        except ValueError:
            raise ConnectionError() from None
    if record["pid"] != endpoint.pid or record["httpPort"] != endpoint.port:
        raise ConnectionError()
    value = record["csrfToken"]
    _check(isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}", value))
    if isinstance(version := record.get("lsVersion"), str):
        key = endpoint.path, endpoint.stamp
        _versions[key] = version
        if len(_versions) > 64:
            del _versions[next(iter(_versions))]
    return value.encode("ascii")


async def _body(reader, headers):
    # Both Go's chunked responses and ordinary Content-Length bodies. HTTP
    # chunks do not necessarily end on Connect envelope boundaries.
    if b"transfer-encoding" in headers:
        _check(headers[b"transfer-encoding"] == b"chunked" and b"content-length" not in headers)
        while True:
            size = int((await reader.readuntil(b"\r\n")).split(b";")[0], 16)
            _check(0 <= size <= _MAX)
            if not size:
                return
            yield await reader.readexactly(size)
            _check(await reader.readexactly(2) == b"\r\n")
    elif b"content-length" in headers:
        size = int(headers[b"content-length"])
        _check(0 <= size <= _MAX)
        yield await reader.readexactly(size)
    else:
        while chunk := await reader.read(65536):
            yield chunk


class _NoStream(Exception):
    pass


class _WaitForSend(Reject):
    pass


@asynccontextmanager
async def _post(endpoint, method, data, *, stream=False, before_write=None):
    raw = await asyncio.to_thread(encode, data) if data.get("media") else encode(data)
    require(len(raw) <= _MAX, "full")
    content = "application/connect+json" if stream else "application/json"
    if stream:
        raw = b"\x00" + len(raw).to_bytes(4, "big") + raw
    header = (f"POST {_SERVICE}{method} HTTP/1.1\r\nHost: 127.0.0.1:{endpoint.port}\r\n"
              f"Content-Type: {content}\r\nConnect-Protocol-Version: 1\r\n"
              f"Content-Length: {len(raw)}\r\nx-codeium-csrf-token: ").encode()
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", endpoint.port), 2)
    try:
        async with asyncio.timeout(5):
            key = await asyncio.to_thread(_credential, endpoint, writer.get_extra_info("sockname")[1])
            try:
                if before_write:
                    before_write()
                writer.write(header + key + b"\r\n\r\n")
            finally:
                del key
            writer.write(raw)
            await writer.drain()
            lines = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")
            code = int(lines[0].split()[1])
            if stream and code in (404, 405, 501):
                raise _NoStream
            if code in (404, 405, 501):
                raise _ShapeError(method)
            if code != 200:
                raise ConnectionError()
            headers = {k.lower(): v.strip().lower() for k, _, v in
                       (line.partition(b":") for line in lines[1:] if line)}
            if headers.get(b"content-type", b"").split(b";")[0] != content.encode():
                raise _ShapeError(method)
        yield _body(reader, headers)
    finally:
        writer.close()


async def _rpc(endpoint, method, data, before_write=None):
    async with _post(endpoint, method, data, before_write=before_write) as chunks:
        raw = bytearray()
        async with asyncio.timeout(5):
            async for part in chunks:
                _check(len(raw) + len(part) <= _MAX)
                raw.extend(part)
        result = await asyncio.to_thread(json.loads, raw)
        _check(isinstance(result, dict) and "error" not in result)
        return result


def _unimplemented(error):
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str) and code.lower() == "unimplemented":
            return True
        message = error.get("message")
        if isinstance(message, str) and "unimplemented" in message.lower():
            return True
    elif isinstance(error, str) and "unimplemented" in error.lower():
        return True
    return False


async def _updates(endpoint, sid):
    params = dict(conversationId=sid, subscriberId=secrets.token_hex(16))
    async with _post(endpoint, "StreamAgentStateUpdates", params, stream=True) as chunks:
        buf = bytearray()
        async for part in chunks:
            buf.extend(part)
            while len(buf) >= 5:
                flag = buf[0]
                size = int.from_bytes(buf[1:5], "big")
                if flag == 2:
                    _check(0 <= size <= _MAX)
                    if len(buf) < size + 5:
                        break
                    end = await asyncio.to_thread(json.loads, buf[5:5+size]) if size else {}
                    if isinstance(end, dict) and _unimplemented(end.get("error")):
                        raise _ShapeError("StreamAgentStateUpdates")
                    raise ConnectionError()
                _check(flag == 0 and 0 < size <= _MAX)
                if len(buf) < size + 5:
                    break
                message = await asyncio.to_thread(json.loads, buf[5:5+size])
                del buf[:5+size]
                yield message["update"]
    raise ConnectionError()


def _status(value):
    _check(isinstance(value, str) and value.startswith(_STATUS))
    status = value[len(_STATUS):]
    _check(status in ("IDLE", "RUNNING", "BUSY", "CANCELING"))
    return status


def _text(value):
    _check(isinstance(value, str) and value.strip())
    value.encode()
    return _DISPLAY.clean(value)


def _question(i, q):
    title = _text(q["question"])
    multi = q.get("isMultiSelect", False)
    options = q["options"]
    _check(type(multi) is bool and isinstance(options, list) and len(options) >= 2)
    if len(options) > 64:
        raise _TerminalOnly()
    rows = tuple(Option(token(o["id"]), _text(o["text"])) for o in options)
    _check(len({o.id for o in rows}) == len(rows))
    return Question(str(i), title, rows, multi=multi, free_text=True)


def _permission(value, step):
    resource = value["resource"]
    action, target = resource["action"], resource["target"]
    detail = _text(target)
    if action in _TERMINAL_ACTIONS:
        raise _TerminalOnly()
    args = step["generic"]["args"]
    note = _DISPLAY.clean(args.get("toolSummary") or value.get("actionDescription"))
    warning = _DISPLAY.clean(value.get("warning"))
    diff = ""
    options = []
    if action == "command":
        _check(args["CommandLine"] == target)
        title = "Run this command?"
        options.append(Option("once", "Yes, run command", "accept", _SCOPE + "ONCE"))
        pattern = value.get("suggestedPersistPattern")
        if (value.get("persistSuggestionType") == "PERSIST_SUGGESTION_TYPE_SUGGESTED"
                and value.get("triggerSource", {}).get("type") == "TYPE_DEFAULT_FALLBACK"
                and isinstance(pattern, str) and re.fullmatch(r"[a-zA-Z0-9_./+-]+", pattern)
                and (target == pattern or target.startswith(pattern + " "))):
            hint = f"commands that start with '{pattern}'"
            options += [
                Option("conversation", "Yes, and always allow in this conversation", "accept_more",
                       _SCOPE + "CONVERSATION · " + hint),
                Option("global", "Yes, and always allow (Persist to settings.json)", "accept_more",
                       _SCOPE + "GLOBAL · " + hint),
            ]
        no = "No, cancel"
    elif action in ("write_file", "edit_file"):
        if action == "write_file" and args.keys() - {"Path", "Content", "Overwrite", "Append", "toolSummary"}:
            raise _UnknownWrite()
        _check(args["Path"] == target)
        title = "Accept this file edit?"
        create = False
        if action == "write_file":
            overwrite, append = args.get("Overwrite", False), args.get("Append", False)
            _check(type(overwrite) is bool and type(append) is bool and not (overwrite and append))
            create = not (overwrite or append)
            title = ("Allow creation of this file?" if create else
                     "Overwrite this file?" if overwrite else "Append to this file?")
            fragments = [("", args["Content"])]
        elif "Edits" in args:
            edits = args["Edits"]
            _check(isinstance(edits, list) and edits and "Target" not in args and "Replacement" not in args)
            _check(all(edit.get("Path", target) == target for edit in edits))
            fragments = ((edit["Target"], edit["Replacement"]) for edit in edits)
        else:
            fragments = [(args["Target"], args["Replacement"])]
        yes, no = (("Yes, allow creation", "No, deny creation") if create else
                   ("Yes, accept this change", "No, reject this change"))
        options.append(Option("once", yes, "accept", _SCOPE + "ONCE"))
        # Number within each supplied fragment. Never read the target from disk.
        for before, after in fragments:
            _check(isinstance(before, str) and isinstance(after, str))
            removed, added = _DISPLAY.clean(before).splitlines(), _DISPLAY.clean(after).splitlines()
            diff += (f"@@ -{int(bool(removed))},{len(removed)} +{int(bool(added))},{len(added)} @@\n"
                     + "".join("-" + line + "\n" for line in removed)
                     + "".join("+" + line + "\n" for line in added))
            if len(diff.encode()) > 32 * 1024:
                raise _TerminalOnly()
    else:
        raise ValueError()
    if detail != target or len(detail.encode()) > 4096 or len(note.encode()) > 1024 or len(warning.encode()) > 1024:
        raise _TerminalOnly()
    options.append(Option("deny", no, "reject", _SCOPE + "ONCE"))
    return Question("1", title, tuple(options), detail=detail, free_text=True, note=note, warning=warning, diff=diff)


def _request(step, index, trajectory, cwd):
    interaction = step["requestedInteraction"]
    _check(step["status"] == _WAIT and isinstance(interaction, dict) and len(interaction) == 1)
    previous = step.get("completedInteractions", [])
    # A permission check can precede a question on the same step. Never
    # re-offer a completed interaction just because WAITING still shows.
    _check(isinstance(previous, list))
    if any(c["request"] == interaction for c in previous):
        return None
    if "askQuestion" in interaction:
        _check(step["type"] == "CORTEX_STEP_TYPE_ASK_QUESTION")
        rows = interaction["askQuestion"]["questions"]
        _check(isinstance(rows, list) and len(rows) >= 1)
        if len(rows) > 64:
            raise _TerminalOnly()
        kind = "choice"
        questions = tuple(_question(i, q) for i, q in enumerate(rows, 1))
    elif "permission" in interaction:
        _check(step["type"] == "CORTEX_STEP_TYPE_GENERIC")
        kind = "approval"
        questions = (_permission(interaction["permission"], step),)
    else:
        # FilePermission, MCP, elicitation, runCommand and artifact review
        # are different protocols. Never guess their response oneofs.
        key, body = next(iter(interaction.items()))
        if key in _TERMINAL_INTERACTIONS and isinstance(body, dict):
            raise _TerminalOnly()
        raise ValueError()
    execution = token(step["metadata"]["executionId"])
    completed = len(previous)
    fingerprint = json.dumps([trajectory, execution, index, completed, interaction, step.get("generic", {}).get("args")],
                             sort_keys=True, ensure_ascii=False).encode()
    rid = sha256(fingerprint).hexdigest()[:32]
    return Request(rid, kind, questions, turn=execution, cwd=cwd, raw=(index, completed))


def _interaction(request, answers):
    require(len(answers) == len(request.questions))
    by_id = {a.question_id: a for a in answers}
    require(set(by_id) == {q.id for q in request.questions})
    responses = []
    for q in request.questions:
        a = by_id[q.id]
        require(isinstance(a.text, str) and len(set(a.options)) == len(a.options))
        require(set(a.options) <= {o.id for o in q.options})
        if a.text:
            typed(a.text, newline=False)
        if request.kind == "approval":
            require(len(a.options) == 1 or not a.options and a.text)
            chosen = a.options[0] if a.options else "deny"
            allow = chosen != "deny"
            require(not allow or not a.text)
            data = dict(allow=allow, scope=_SCOPE + (chosen.upper() if allow else "ONCE"))
            if a.text:
                data["userDenyInstruction"] = a.text
            return {"permission": data}
        require(q.multi or len(a.options) + bool(a.text) == 1)
        response = dict(selectedOptionIds=[o.id for o in q.options if o.id in a.options])
        if a.text:
            response["writeInResponse"] = a.text
        responses.append(response)
    return {"askQuestion": dict(responses=responses)}


def _matches(expected, recorded):
    if "permission" in expected:
        want, got = expected["permission"], recorded.get("permission")
        # Proto3 omits false. In particular {} is a denial, even if an
        # unrecognized field was silently discarded by the RPC decoder.
        return (isinstance(got, dict) and got.get("allow", False) is want["allow"]
                and got.get("scope") == want["scope"]
                and got.get("userDenyInstruction", "") == want.get("userDenyInstruction", ""))
    want = expected["askQuestion"]["responses"]
    got = recorded.get("askQuestion", {}).get("responses", [])
    return len(want) == len(got) and all(
        not y.get("skipped") and sorted(x["selectedOptionIds"]) == sorted(y.get("selectedOptionIds", []))
        and x.get("writeInResponse", "") == y.get("writeInResponse", "") for x, y in zip(want, got))


def _pending(item):
    key = token(item["id"])
    raw = base64.b64decode(item["stepPayload"], validate=True)
    step = Message(raw)
    _check(step.number(1) == 14)
    user = step.child(19)
    text = user.text(2) or "".join(part.text(1) for part in user.many(3))
    queued = Queued(key, _DISPLAY.clean(text), user.text(19) or None)
    # Media.inline_data is binary. Older ImageData.base64_data is text.
    hashes = []
    try:
        legacy = 9 not in user
        for media in user.many(5 if legacy else 9):
            start, end = media._one(1 if legacy else 2, None)
            data = memoryview(raw)[start:end]
            hashes.append(sha256(base64.b64decode(data, validate=True) if legacy else data).hexdigest())
    except (FeedUnavailable, TypeError, ValueError):
        hashes = None  # A reference alone cannot confirm an upload.
    return queued, hashes


def _media(paths):
    # Only consume phone uploads already claimed by Files. Never follow an
    # arbitrary path, a symlink or a hard link provided in a message.
    shared = os.getenv("HERDR_LINK_SHARED")
    root = (Path(shared).parent if shared else Path.home() / ".config/herdr") / "link-files"
    media, hashes, total = [], [], 0
    require(len(paths) <= 10)
    for path in map(Path, paths):
        require(path.parent.parent == root and attachments.DAY_NAME.fullmatch(path.parent.name), "gone")
        with attachments.folder(root) as parent, attachments.directory(parent, path.parent.name) as (fd, _):
            require(attachments.private(os.fstat(fd)), "gone")
            file = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(file, "rb") as stream:
                st = os.fstat(file)
                require(attachments.regular(st), "gone")
                total += st.st_size
                require(0 < st.st_size <= attachments.FILE_LIMIT and total <= attachments.MESSAGE_LIMIT, "full")
                require(4 * ((total + 2) // 3) <= _MAX, "full")
                raw = stream.read(attachments.FILE_LIMIT + 1)
                require(len(raw) == st.st_size, "gone")
        hashes.append(sha256(raw).hexdigest())
        mime = mimetypes.guess_file_type(path)[0] or "application/octet-stream"
        media.append(dict(mimeType=mime, inlineData=base64.b64encode(raw).decode("ascii")))
    return media, hashes


def _delta(data, field):
    indices, values = data.get("indices", []), data.get(field, [])
    size = integer(data.get("totalLength", 0))
    _check(isinstance(indices, list) and isinstance(values, list) and len(indices) == len(values)
           and len(set(indices)) == len(indices))
    _check(all(type(n) is int and 0 <= n < size for n in indices))
    return size, sorted(zip(indices, values))


@dataclass
class _Receipt:
    offset: int
    expected: bytes | None  # cleared once the queue matches the text and ordered hashes
    turn: str | None = None


class _Conversation:
    inline_limit = _MAX

    def __init__(self, link, target, server, trajectory):
        self.link, self.target, self.server = link, target, server
        self.conversation = target.session_id
        self.trajectory = trajectory
        self.can = frozenset()
        self.state = "idle"
        self.turn = None
        self.requests = {}
        self.queued = ()
        self.dropped = ()
        # Keep only the queue receipts across a stream reconnect. A new
        # snapshot has to prove a disappearance again.
        scope = self.conversation, server, trajectory
        saved = link._receipts.get(target.terminal_id)
        self._sent = saved[1] if saved and saved[0] == scope else {}
        link._receipts[target.terminal_id] = scope, self._sent
        self._checked = {}
        self.echoes = {}
        self._waiting = {}
        self.unknown_write = False
        self._pending = {}
        self._over = {}
        self._seen = {}
        self._size = 0
        self._execution = None
        self._execution_index = 0
        self.finished = self._ending = None
        self._cancelling = False
        self._idle = True
        # What goes on beside the conversation, and which of it the assistant waits for.
        self.waits = None
        self._tasks = {}
        self._awaited = {}
        self._news = set()
        self._unfinished = self._asks = False
        self.doubt, self.stands = 0, None
        self.born = time.monotonic()
        self._lock = asyncio.Lock()
        self._signal = asyncio.Event()
        self._observe = None

    def _notify(self):
        self._signal.set()
        self._signal = asyncio.Event()
        self.link.changed(self.target.terminal_id)

    def _step(self, index, step):
        _check(isinstance(step, dict) and isinstance(step.get("type"), str)
               and step["type"].startswith("CORTEX_STEP_TYPE_")
               and isinstance(step.get("status"), str) and step["status"].startswith("CORTEX_STEP_STATUS_"))
        meta = step.get("metadata", {})
        if meta.get("executionId") and index >= self._execution_index:
            self._execution = token(meta["executionId"])
            self._execution_index = index
        kind = step["type"].removeprefix("CORTEX_STEP_TYPE_")
        if kind in ("USER_INPUT", "ERROR", "PLANNER_RESPONSE") and (
                not self._ending or index >= self._ending[0]):
            status = step["status"].removeprefix("CORTEX_STEP_STATUS_")
            outcome = None
            if status in ("CANCELLED", "CANCELED", "ABORTED", "INTERRUPTED"):
                outcome = "stopped"
            elif kind == "ERROR" or kind == "PLANNER_RESPONSE" and status in ("ERROR", "FAILED"):
                outcome = failure(step.get("error"))
            self._ending = index, self._execution, outcome
        self._follow(index, kind, step, meta)
        self._waiting.pop(index, None)
        self._seen.pop(index, None)
        if step["status"] == _WAIT:
            try:
                request = _request(step, index, self.trajectory, self.target.cwd)
            except _UnknownWrite:
                self._waiting[index] = _UnknownWrite
            except _TerminalOnly:
                self._waiting[index] = False  # Intentionally left to the terminal.
            except _ERRORS:
                self._waiting[index] = None  # Only this question needs the screen.
            else:
                # A late frame can still show the question from before its answer.
                if request and request.id not in self._over:
                    self._waiting[index] = request
        if self._sent and step["type"] == "CORTEX_STEP_TYPE_USER_INPUT":
            key = step.get("userInput", {}).get("clientMessageId")
            self._sent.pop(key, None)
            self._checked.pop(key, None)
        if step["type"] == "CORTEX_STEP_TYPE_USER_INPUT" and meta.get("source") == _SOURCE:
            user = step["userInput"]
            key = user.get("clientMessageId")
            if key:
                self._seen[index] = token(key)
                if len(self._seen) > 64:
                    del self._seen[min(self._seen)]

    def _follow(self, index, kind, step, meta):
        """What says later whether a quiet assistant is done or waits for a command."""
        if kind == "USER_INPUT" and meta.get("source") == _SOURCE:
            self._unfinished = False
        elif kind == "PLANNER_RESPONSE":
            said = step.get("plannerResponse", {})
            text = said.get("modifiedResponse") or said.get("response") if isinstance(said, dict) else None
            self._asks = isinstance(text, str) and text.rstrip(" \n*_").endswith(("?", "？"))
        call = meta.get("toolCall")
        if not isinstance(call, dict) or call.get("name") not in ("run_command", "update_steps"):
            return
        try:
            args = json.loads(call.get("argumentsJson") or "{}")
            if call["name"] == "run_command":
                # The step is over a moment before its task leaves the list. The list decides.
                if type(args.get("WaitMsBeforeAsync")) is int and args["WaitMsBeforeAsync"] > PATIENCE:
                    self._awaited[index] = True
                    if len(self._awaited) > 256:
                        del self._awaited[next(iter(self._awaited))]
            elif step["status"] in ("CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_RUNNING") and args.get("steps"):
                self._unfinished = any(s.get("status") in ("pending", "in_progress") for s in args["steps"])
        except (ValueError, TypeError, AttributeError, RecursionError):
            pass  # Another make of these tools. The turn itself is known without them.

    def _waits(self):
        """Antigravity ends its run while a command goes on, and goes on by itself when that is over.
        A timer it has set and a command it had expected to end are waited for. Of a command that was
        meant for the background only the open step list tells, unless the last words are a question."""
        if not self._idle:
            return None
        found = None
        for index, (name, label) in self._tasks.items():
            if name == "run_command" and (index in self._awaited or self._unfinished and not self._asks):
                return label  # says more than a timer beside it
            if name == "schedule":
                found = found or label
        # The end of a task arrives as a message, and the next run begins with it.
        return found or (self.waits if self._news else None)

    def apply(self, update, streaming=True):
        if (not isinstance(update, dict) or update.get("conversationId") != self.conversation
                or update.get("trajectoryId") != self.trajectory):
            raise _ShapeError("trajectoryId")
        try:
            status = _status(update["status"])
        except (KeyError, ValueError, TypeError):
            raise _ShapeError("status") from None
        main = update.get("mainTrajectoryUpdate")
        if main is not None and not isinstance(main, dict):
            raise _ShapeError("mainTrajectoryUpdate")
        chunk = (main or {}).get("stepsUpdate")
        if not self.can and not (isinstance(chunk, dict) and "totalLength" in chunk):
            raise _ShapeError("mainTrajectoryUpdate" if main is None else "stepsUpdate")
        if chunk is not None:
            if not isinstance(chunk, dict):
                raise _ShapeError("stepsUpdate")
            size, rows = _delta(chunk, "steps")
            # A gap or rewind invalidates pending indices and message echoes.
            if size < self._size:
                raise ConnectionError()
            _check(sum(i >= self._size for i, _ in rows) == size - self._size)
            self._size = size
            for i, step in rows:
                self._step(i, step)
        pending = self._pending
        if "pendingAgentMessagesUpdate" in update:
            size, rows = _delta(update["pendingAgentMessagesUpdate"], "pendingAgentMessages")
            self._pending = {i: item for i, item in self._pending.items() if i < size}
            self._news = {i for i in self._news if i < size}
            for i, item in rows:
                self._pending.pop(i, None)
                self._news.discard(i)
                try:
                    if "stepPayload" not in item and token(item["sender"]):
                        self._news.add(i)  # A command reports its end to the assistant. Nobody wrote this.
                        continue
                    self._pending[i] = _pending(item)
                except (ValueError, KeyError, TypeError, FeedUnavailable, Reject):
                    raise _ShapeError("step_payload") from None
            _check(len(self._pending) + len(self._news) == size)
        if "backgroundTasksUpdate" in update:
            try:
                size, rows = _delta(update["backgroundTasksUpdate"], "backgroundTasks")
                tasks = {i: item for i, item in enumerate(self._tasks.items()) if i < size}
                for i, item in rows:
                    item = item["taskSnapshot"]
                    words = item.get("toolSummary") or item.get("description") or ""
                    tasks[i] = item.get("stepIndex", 0), (item["toolName"], " ".join(_DISPLAY.clean(words).split())[:80])
                self._tasks = dict(tasks[i] for i in sorted(tasks))
            except (ValueError, KeyError, TypeError, AttributeError, FeedUnavailable, Reject):
                self._tasks = {}  # Then a quiet assistant counts as done, as without this list.
        queued = tuple(item for _, (item, _) in sorted(self._pending.items()))
        requests = {r.id: r for _, r in sorted(self._waiting.items()) if isinstance(r, Request)}
        unknown_write = _UnknownWrite in self._waiting.values()
        echoes = {key: f"{i}:user" for i, key in sorted(self._seen.items())}
        if update.get("executorMetadata", {}).get("executionId"):
            self._execution = token(update["executorMetadata"]["executionId"])
        finished = None
        if status == "IDLE":
            if self._cancelling and self._execution:
                self._ending = self._execution_index, self._execution, "stopped"
            if self._ending:
                _, ident, outcome = self._ending
                if not self._execution or ident == self._execution:
                    finished = ident, outcome
            self._execution = None
        self._cancelling = status == "CANCELING"
        self._idle = status == "IDLE"
        turn = self._execution
        state = "needs_you" if self._waiting else "idle" if self._idle else "working"
        can = {"turn", "requests", "answer"}
        if streaming or self._idle:
            can.update(("send", "files"))
        if streaming:
            can.add("queue")
        if turn and status in ("RUNNING", "BUSY"):
            can.add("stop")
        waits = self._waits()
        new = (frozenset(can), state, turn, requests, queued, echoes, finished, waits)
        changed = (pending != self._pending or unknown_write != self.unknown_write or
                   new != (self.can, self.state, self.turn, self.requests, self.queued, self.echoes, self.finished,
                           self.waits))
        if changed:
            self.unknown_write = unknown_write
            (self.can, self.state, self.turn, self.requests, self.queued, self.echoes, self.finished,
             self.waits) = new
            self.link._attach(self)
            if self._observe:
                self._observe()
        previous = self.dropped
        if changed and self._sent:
            self._check_queue(pending)
        if previous:
            self.dropped = tuple(n for n in previous if n in self._checked)
        if health := self.target.health:
            health.versioned(_server_version(self.server))
            health.see("stream" if streaming else "poll", "send", True, key="stream")
            health.see("stream", "queue", streaming, () if streaming else ("StreamAgentStateUpdates",), key="queue")
            if unknown_write or any(v is None for v in self._waiting.values()):
                health.see("requests", "ask", False, ("requestedInteraction",))
            else:
                health.see("requests", "ask", True)
        if changed or previous != self.dropped:
            self._notify()

    def _ended(self, turn):
        return self._idle or turn and "stop" in self.can and self.turn != turn

    def _check_queue(self, previous):
        before = {q.nonce for q, _ in previous.values()}
        pending = {q.nonce: (q.text, hashes) for q, hashes in self._pending.values()}
        ticket = object()
        batch = {}
        for nonce, receipt in self._sent.items():
            if nonce in pending:
                self._checked.pop(nonce, None)
                if receipt.expected is not None:
                    if sha256(encode(pending[nonce])).digest() != receipt.expected:
                        continue
                    receipt.expected = None
                    receipt.turn = self.turn
                elif nonce not in before:
                    receipt.turn = self.turn
            elif (receipt.expected is None and "queue" in self.can and None not in pending
                  and nonce not in self._checked and self._ended(receipt.turn)):
                self._checked[nonce] = ticket
                batch[nonce] = receipt.offset
        if batch:
            self.link._spawn(self._check_tail(ticket, batch))

    async def _check_tail(self, ticket, batch):
        # Queue removal can precede the user step. Check once per disappearance,
        # sharing one suffix read for entries that went away together.
        def missing(n):
            return self._checked.get(n) is ticket and self._ended(self._sent[n].turn)

        await asyncio.sleep(.25)
        try:
            self._guard()
            start = min((offset for n, offset in batch.items() if missing(n)), default=None)
            if start is None:
                return
            async with asyncio.timeout(1.5):
                rows = await self._steps(start)
                (server, summary), = await self.link._find(self.target)
            self._guard()
            _check(server == self.server and summary["trajectoryId"] == self.trajectory
                   and summary["stepCount"] == start + len(rows) >= max(self._size, *batch.values()))
            status = _status(summary["status"])
            _check(self._idle and status == "IDLE" or
                   "stop" in self.can and status in ("RUNNING", "BUSY")
                   and summary.get("executionId") in (None, self.turn))
            _check("queue" in self.can and all(q.nonce for q in self.queued))
            for step in rows:
                _check(step["type"].startswith("CORTEX_STEP_TYPE_")
                       and step["status"].startswith("CORTEX_STEP_STATUS_"))
                if step["type"] == "CORTEX_STEP_TYPE_USER_INPUT":
                    nonce = token(step["userInput"]["clientMessageId"])
                    self._sent.pop(nonce, None)
                    self._checked.pop(nonce, None)
        except _ERRORS:
            return
        for nonce in batch:
            if missing(nonce):
                self._checked[nonce] = True
        dropped = tuple(n for n in self._sent if self._checked.get(n) is True)[-64:]
        if self.dropped != dropped:
            self.dropped = dropped
            self._notify()

    def _guard(self):
        require(self.link.backends.get(self.target.terminal_id) is self, "changed")

    def _retire(self, request):
        self._over[request.id] = True
        if len(self._over) > 64:
            del self._over[next(iter(self._over))]
        if self.requests.pop(request.id, None):
            self._waiting.pop(request.raw[0], None)
            self.state = "needs_you" if self._waiting else "idle" if self._idle else "working"
            self._notify()

    def _shown(self):
        # Never write into a conversation the terminal has left.
        if self.link._look(self.target.terminal_id, self.target.pid, True) != self.conversation:
            self.link.follow()
            raise Reject("changed")

    async def _fresh(self):
        self._guard()
        self._shown()
        try:
            found = await self.link._find(self.target)
        except _ERRORS:
            self._guard()
            self.link._lose(self.target.terminal_id, "local server unavailable")
            raise Reject("unavailable") from None
        self._guard()
        if len(found) != 1 or found[0][0] != self.server or found[0][1]["trajectoryId"] != self.trajectory:
            self.link._lose(self.target.terminal_id, "server changed")
            raise Reject("changed")
        return found[0][1]

    async def _steps(self, index):
        result = await _rpc(self.server, "GetCascadeTrajectorySteps",
                            dict(cascadeId=self.conversation, stepOffset=index))
        _check(result.get("trajectoryId", self.trajectory) == self.trajectory
               and result.get("cascadeId", self.conversation) == self.conversation)
        steps = result.get("steps", [])
        _check(isinstance(steps, list))
        for n, step in enumerate(steps, index):
            info = step.get("metadata", {}).get("sourceTrajectoryStepInfo")
            if info:
                _check(info.get("stepIndex", 0) == n and info.get("trajectoryId") == self.trajectory
                       and info.get("cascadeId") == self.conversation)
        return steps

    async def _write(self, method, data, key, check, confirm, observe=None, receipt=None):
        issued = False

        def reserve():
            nonlocal issued
            self._guard()
            self._shown()
            check()
            if allowed := before_write.get():
                allowed()
            self.link._reserve((self.conversation, method, key))
            issued = True
            self._observe = observe
            if receipt:
                self._sent[key] = receipt
                if len(self._sent) > 1024:
                    first = next(iter(self._sent))
                    self._checked.pop(first, None)
                    del self._sent[first]

        try:
            await _rpc(self.server, method, dict(cascadeId=self.conversation, **data), reserve)
            async with asyncio.timeout(8):
                await confirm()
        except Reject as exc:
            if issued and str(exc) != "prompt_changed":
                raise Uncertain() from None
            raise
        except _ERRORS:
            if issued:
                raise Uncertain() from None
            raise Reject("unavailable") from None

    async def _until(self, predicate):
        while not predicate():
            self._guard()
            await self._signal.wait()

    async def _closed(self, waiting, count):
        # The catalogue can keep counting WAITING after an approval. A missing
        # step, a different request on that step or an unknown shape still blocks.
        if not isinstance(waiting, list) or not all(type(i) is int and 0 <= i < count for i in waiting):
            return False
        start = min(waiting)
        try:
            async with asyncio.timeout(1.5):
                rows = await self._steps(start)
            if start + len(rows) < count:
                return False
            for i, step in enumerate(rows, start):
                if step["status"] == _WAIT:
                    if _request(step, i, self.trajectory, self.target.cwd):
                        return False
                elif i in waiting and step["status"] != "CORTEX_STEP_STATUS_DONE":
                    return False
        except _ERRORS:
            return False
        return True

    async def _send_summary(self, deadline):
        async with asyncio.timeout_at(deadline):
            if deadline is not None:
                if "send" not in self.can:
                    await self._until(lambda: "send" in self.can or self.state == "needs_you")
                else:
                    # A short turn can start and finish between two polls.
                    await asyncio.sleep(.12)
            for attempt in range(2):
                if attempt:
                    await asyncio.sleep(.12)
                summary = await self._fresh()
                waiting = summary.get("waitingSteps")
                if self.state != "needs_you" and (not waiting or await self._closed(waiting, summary["stepCount"])):
                    return summary
            raise Reject("prompt_pending")

    async def send_next(self, text, files, nonce):
        return await self.send(text, files, nonce, defer=True)

    async def send(self, text, files, nonce, *, defer=False):
        require(isinstance(text, str) and (text or files))
        check_nonce(nonce)
        if text:
            typed(text)
        async with self._lock:
            try:
                media, hashes = await asyncio.to_thread(_media, files) if files else ([], [])
            except Reject:
                raise
            except _ERRORS:
                raise Reject("unavailable") from None
            data = dict(items=[dict(text=text)] if text else [], clientMessageId=nonce)
            if media:
                data["media"] = media
            cleaned = _DISPLAY.clean(text)
            taken, index = False, None

            def check():
                require(self.state != "needs_you", "prompt_pending")
                if defer and (active or self.state == "working" or self.queued):
                    raise WaitTurn("busy")
                require(nonce not in self.echoes and not any(q.nonce == nonce for q in self.queued), "mismatch")
                if "send" not in self.can or active and "queue" not in self.can:
                    raise _WaitForSend("unavailable")

            def observe():
                # A queue entry can come and go before the RPC returns.
                nonlocal taken, index
                if taken:
                    return
                if nonce in self.echoes:
                    i = int(self.echoes[nonce].split(":")[0])
                    if i >= offset:
                        index = i
                        taken = not media
                if any(q.nonce == nonce and q.text == cleaned and recorded == hashes
                       for q, recorded in self._pending.values()):
                    taken = True

            def recorded(step):
                user = step.get("userInput", {})
                if (step.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
                        or step.get("metadata", {}).get("source") != _SOURCE
                        or user.get("clientMessageId") != nonce):
                    return False
                if not media:
                    return True
                values = [m.get("intrinsicMetadata", {}).get("sha256") for m in user.get("media", [])]
                if len(values) < len(hashes) or not all(values):
                    return None  # the step arrived before its media
                return values == hashes

            async def confirm():
                await self._until(lambda: taken or index is not None)
                while not taken:
                    self._guard()
                    rows = await self._steps(index)
                    match = recorded(rows[0]) if rows else None
                    if match is not None:
                        _check(match)
                        return
                    await asyncio.sleep(.12)

            async def last_read():
                # After a lost stream or reply, read only the original server.
                # _steps checks source IDs when present. Otherwise pin the
                # conversation to this trajectory through the catalogue.
                async with asyncio.timeout(1.5):
                    await asyncio.sleep(.25)
                    if taken:
                        return True
                    for step in await self._steps(offset):
                        if recorded(step):
                            if step["metadata"].get("sourceTrajectoryStepInfo"):
                                return True
                            result = await _rpc(self.server, "GetAllCascadeTrajectories", {})
                            return result["trajectorySummaries"][self.conversation]["trajectoryId"] == self.trajectory
                return False

            deadline = None
            try:
                while True:
                    try:
                        summary = await self._send_summary(deadline)
                        offset = integer(summary["stepCount"])
                        active = _status(summary["status"]) != "IDLE"
                        check()
                        if active:
                            data["deliveryStrategy"] = "MESSAGE_DELIVERY_STRATEGY_NEXT_INVOCATION"
                        else:
                            data.pop("deliveryStrategy", None)
                        receipt = _Receipt(offset, sha256(encode((cleaned, hashes))).digest())
                        await self._write("SendUserCascadeMessage", data, nonce, check, confirm, observe, receipt)
                        break
                    except _WaitForSend:
                        # Only a refusal before reserve can get here. The
                        # connection has closed, so wait outside the RPC.
                        if deadline is None:
                            deadline = asyncio.get_running_loop().time() + 6
                    except Reject:
                        raise
                    except _ERRORS:
                        raise Reject("unavailable") from None
            except Uncertain:
                if self._observe and not taken:
                    try:
                        if await last_read():
                            taken = True
                    except _ERRORS:
                        pass
                if not taken:
                    raise
            finally:
                self._observe = None
            # The next invocation belongs to the turn that is running: its answer takes the message in.
            return "turn" if active else "new"

    async def answer(self, request_id, answers):
        async with self._lock:
            request = self.requests.get(request_id)
            require(request, "prompt_changed")
            index, count = request.raw
            expected = _interaction(request, answers)
            try:
                await self._fresh()
                rows = await self._steps(index)
                require(rows and rows[0].get("status") == _WAIT, "prompt_changed")
                current = _request(rows[0], index, self.trajectory, self.target.cwd)
                require(current == request, "prompt_changed")
            except Reject as exc:
                if str(exc) == "prompt_changed":
                    self._retire(request)
                raise
            except _ERRORS:
                raise Reject("unavailable") from None

            def check():
                require(self.requests.get(request_id) == request, "prompt_changed")

            async def confirm():
                while True:
                    rows = await self._steps(index)
                    if rows:
                        completed = rows[0].get("completedInteractions", [])
                        if len(completed) > count:
                            record = completed[count]
                            reply = record["response"]
                            self._retire(request)
                            require(record["request"] == current_raw and reply.get("trajectoryId") == self.trajectory
                                    and reply.get("stepIndex", 0) == index and _matches(expected, reply),
                                    "prompt_changed")
                            return
                    await asyncio.sleep(.12)

            current_raw = rows[0]["requestedInteraction"]
            interaction = dict(trajectoryId=self.trajectory, stepIndex=index, **expected)
            await self._write("HandleCascadeUserInteraction", dict(interaction=interaction),
                              request_id, check, confirm)

    async def stop(self, turn):
        def check():
            require(turn and turn == self.turn and "stop" in self.can, "not_running")

        async with self._lock:
            try:
                for attempt in range(2):
                    check()
                    summary = await self._fresh()
                    require(_status(summary["status"]) in ("RUNNING", "BUSY"), "not_running")
                    if execution := summary.get("executionId"):
                        require(execution == turn, "not_running")
                        break
                    # Include the last step that named an execution, even if
                    # newer steps don't. Recheck the whole tail before cancel.
                    index = self._execution_index
                    rows = await self._steps(index)
                    execution = next((s["metadata"]["executionId"] for s in reversed(rows)
                                      if s.get("metadata", {}).get("executionId")), None)
                    require(execution == turn, "not_running")
                    if index + len(rows) == summary["stepCount"]:
                        break
                    require(not attempt, "not_running")  # one append between the two reads
            except Reject:
                raise
            except _ERRORS:
                raise Reject("unavailable") from None

            async def confirm():
                await self._until(lambda: self.can and (self._idle or self.turn and self.turn != turn))

            await self._write("CancelCascadeInvocation", {}, turn, check, confirm)
            # The server may skip CANCELING and go straight to IDLE.
            if self._idle and (not self.finished or self.finished[0] == turn and not self.finished[1]):
                self._ending = self._execution_index, turn, "stopped"
                self.finished = turn, "stopped"
                self._notify()

    async def set_engine(self, model, effort):
        raise Reject("engine")


class AgyLink(Provider):
    def __init__(self, changed, *, directory=None):
        self.changed = changed
        self.backends = {}
        self.unavailable = {}
        self._root = directory or Path.home() / ".gemini/antigravity-cli/daemon"
        self._presence = os.path.realpath(Path(self._root).parent / "presence")
        self.shown = {}  # terminal -> the conversation it shows, also one without a server
        self._given = {}
        self._locks = {}  # terminal -> (process, conversation, descriptor, when all were read)
        self._pause = {}  # terminal -> (failures in a row, not before)
        self._targets = {}
        self._watchers = {}
        self._issued = {}
        self._receipts = {}
        self._wake = asyncio.Event()
        self._tasks = set()

    def _spawn(self, work):
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def __aenter__(self):
        self._spawn(self._monitor())
        self._spawn(self._poll())
        return self

    async def __aexit__(self, *exc):
        self.update({})
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _reserve(self, key):
        if key in self._issued:
            raise Uncertain()
        self._issued[key] = True
        if len(self._issued) > 1024:
            del self._issued[next(iter(self._issued))]

    def _attach(self, backend):
        tid = backend.target.terminal_id
        _check(self._watchers[tid][0] is backend)
        self.unavailable.pop(tid, None)
        self.backends[tid] = backend

    def _lose(self, tid, reason=None):
        watch = self._watchers.pop(tid, None)
        if watch and watch[1] is not asyncio.current_task():
            watch[1].cancel()
        old = self.backends.pop(tid, None)
        if old:
            old.can = frozenset()
            old.state = "idle"
            old.turn = None
            old.requests.clear()
            old._waiting.clear()
            old._pending.clear()
            old._seen.clear()
            old.queued = ()
            old.dropped = ()
            old._checked.clear()
            old.echoes.clear()
            old._signal.set()
        previous = self.unavailable.pop(tid, None)
        if reason:
            self.unavailable[tid] = reason
        if old and tid in self._targets:
            self._wake.set()
        if old or previous != reason:
            self.changed(tid)

    def update(self, targets):
        self._given = {tid: t for tid, t in targets.items() if t.kind == "agy" and t.terminal_id == tid
                       and t.pane_id and t.pid}
        self.follow()

    def look(self, tid):
        """For every snapshot: what the process shows at that very moment."""
        target = self._given.get(tid)
        return target and (lambda: self._look(tid, target.pid))

    def _look(self, tid, pid, sure=False):
        # Reading them all takes about 2 ms, one known descriptor next to
        # nothing. The agents view can open another lock beside the first, so
        # all are read once a second and before every write.
        known, sid, fd, at = self._locks.get(tid, (None, None, -1, 0))
        if (known == pid and not sure and time.monotonic() - at < .9
                and (not sid or _path(pid, fd) == os.fsencode(f"{self._presence}/{sid}.lock"))):
            return sid
        held = _held(pid, self._presence)
        sid = next(iter(held)) if len(held) == 1 else None
        # Several are between two conversations. The next look decides anew.
        self._locks[tid] = pid, sid, held.get(sid, -1), time.monotonic() if len(held) < 2 else 0
        return sid

    def follow(self):
        before, self.shown = self.shown, {}
        wanted = {}
        for tid, target in self._given.items():
            if sid := self._look(tid, target.pid):
                self.shown[tid] = sid
                wanted[tid] = replace(target, session_id=sid)
                if target.health:
                    target.health.see("lock", "send", True, key="lock")
            elif target.health and target.session_id and self._locks.get(tid, (None, None, -1, 0))[3] > 0:
                if _name(target.pid) in _AGY:
                    target.health.see("lock", "send", False, key="lock")
        for past in (self._locks, self._pause):
            for tid in past.keys() - self._given.keys():
                past.pop(tid, None)
        self._follow(wanted)
        for tid in self._given:
            if before.get(tid) != self.shown.get(tid):
                self.changed(tid)

    async def _poll(self):
        while True:
            await asyncio.sleep(1)
            self.follow()

    def _follow(self, wanted):
        if wanted == self._targets:
            return
        for tid, old in self._targets.items():
            new = wanted.get(tid)
            if not new or any(getattr(old, k) != getattr(new, k) for k in (
                    "pane_id", "session_id", "agent_name", "cwd", "pid", "group", "started_at")):
                self._pause.pop(tid, None)
                self._receipts.pop(tid, None)
                self._lose(tid)
            elif tid in self._watchers:
                self._watchers[tid][0].target = new
        self._targets = wanted
        self._wake.set()

    async def _find(self, target):
        """The server is the very process of the terminal. Another one may list
        the same conversation, a message there would not show here."""
        servers = await asyncio.to_thread(_listeners, self._root, target.pid)
        results = await asyncio.gather(*(_rpc(s, "GetAllCascadeTrajectories", {}) for s in servers))
        found = []
        for server, result in zip(servers, results):
            summaries = result.get("trajectorySummaries", {})
            if not isinstance(summaries, dict) or (result and "trajectorySummaries" not in result):
                raise _ShapeError("trajectorySummaries")
            if row := summaries.get(target.session_id):
                if not isinstance(row, dict):
                    raise _ShapeError("trajectorySummaries")
                try:
                    token(row["trajectoryId"])
                except (KeyError, ValueError, TypeError, Reject):
                    raise _ShapeError("trajectoryId") from None
                try:
                    integer(row["stepCount"])
                except (KeyError, ValueError, TypeError, Reject):
                    raise _ShapeError("stepCount") from None
                try:
                    _status(row["status"])
                except (KeyError, ValueError, TypeError):
                    raise _ShapeError("status") from None
                summary = {key: row.get(key) for key in ("trajectoryId", "stepCount", "status")}
                summary["waitingSteps"] = row.get("waitingSteps", [])
                summary["executionId"] = row.get("executorMetadata", {}).get("executionId")
                found.append((server, summary))
        return found

    async def _monitor(self):
        while True:
            await self._wake.wait()
            self._wake.clear()
            if not self._targets:
                continue
            now = time.monotonic()
            paused = {tid: until for tid, (_, until) in self._pause.items() if until > now and tid in self._targets}
            targets = {tid: t for tid, t in self._targets.items() if tid not in paused}
            results = await asyncio.gather(*(self._find(t) for t in targets.values()), return_exceptions=True)
            for (tid, target), found in zip(list(targets.items()), results):
                if self._targets.get(tid) != target:
                    continue  # it went on meanwhile, and that has woken us again
                try:
                    if isinstance(found, BaseException):
                        if isinstance(found, _ShapeError) and target.health:
                            target.health.see("trajectory", "send", False, found.fields, key="trajectory")
                        self._lose(tid, "local server unavailable")
                        continue
                    if len(found) != 1:
                        self._lose(tid, "multiple servers" if found else "no matching server")
                        continue
                    (server, summary), = found
                    if target.health:
                        target.health.versioned(_server_version(server))
                        target.health.see("trajectory", "send", True, key="trajectory")
                    trajectory = summary["trajectoryId"]
                    current = self._watchers.get(tid)
                    if (current and not current[1].done()
                            and (current[0].server, current[0].trajectory) == (server, trajectory)):
                        # A stream can fall silent. Two looks in a row that
                        # contradict it are worth a new one. One that moved on
                        # in between is alive, and ahead of this list.
                        backend = current[0]
                        aligned = ((_status(summary["status"]) == "IDLE") == backend._idle
                                   and summary["stepCount"] == backend._size)
                        differs = not aligned or bool(summary["waitingSteps"]) != (backend.state == "needs_you")
                        stands = backend._size, backend._idle, backend.state
                        backend.doubt = (0 if not (backend.can and differs) else
                                         backend.doubt + 1 if stands == backend.stands else 1)
                        backend.stands = stands
                        if backend.doubt < 2:
                            continue
                        if aligned and summary["waitingSteps"]:
                            # A completed WAITING step alone must not displace a send.
                            if await backend._closed(summary["waitingSteps"], backend._size):
                                backend.doubt = 0
                                continue
                            if (self._watchers.get(tid) is not current or
                                    stands != (backend._size, backend._idle, backend.state)):
                                continue
                    self._lose(tid)
                    backend = _Conversation(self, target, server, trajectory)
                    self._watchers[tid] = backend, self._spawn(self._watch(backend))
                except _ERRORS:
                    self._lose(tid, "unsupported server response")
            # A stream that ends calls for a new look itself, so nothing is asked
            # every few seconds for nothing.
            calm = all(tid in self._watchers for tid in self._targets)
            try:
                await asyncio.wait_for(self._wake.wait(), max(.01, min(paused.values()) - time.monotonic()) if paused
                                       else 30 if calm else 4)
            except TimeoutError:
                self._wake.set()

    async def _watch(self, backend):
        tid = backend.target.terminal_id
        mode = "stream"
        try:
            try:
                async with aclosing(_updates(backend.server, backend.conversation)) as stream:
                    async with asyncio.timeout(5):
                        backend.apply(await anext(stream))
                    async for update in stream:
                        backend.apply(update)
            except _NoStream:
                mode = "poll"
                # Older servers may only have the unary API. Read every open
                # interaction anew before announcing the backend.
                while True:
                    result = await _rpc(backend.server, "GetCascadeTrajectory",
                                        dict(cascadeId=backend.conversation))
                    trajectory = result.get("trajectory")
                    if not isinstance(trajectory, dict):
                        raise _ShapeError("GetCascadeTrajectory")
                    rows = trajectory.get("steps")
                    if not isinstance(rows, list):
                        raise _ShapeError("steps")
                    size = integer(result["numTotalSteps"])
                    _check(len(rows) == size)
                    delta = dict(indices=list(range(size)), steps=rows, totalLength=size)
                    backend.apply(dict(conversationId=trajectory["cascadeId"], trajectoryId=trajectory["trajectoryId"],
                                       executorMetadata=result.get("executorMetadata", {}),
                                       status=result["status"], mainTrajectoryUpdate=dict(stepsUpdate=delta)), False)
                    await asyncio.sleep(.4 if backend.turn else 2)
        except _ERRORS as exc:
            if health := backend.target.health:
                if isinstance(exc, _ShapeError):
                    health.see(mode, "send", False, exc.fields, key="stream")
                elif isinstance(exc, (ValueError, TypeError, KeyError, AttributeError)):
                    health.see(mode, "send", False,
                               ("GetCascadeTrajectory",) if mode == "poll" else ("StreamAgentStateUpdates",),
                               key="stream")
            if tid in self._watchers and self._watchers[tid][0] is backend:
                # What fails at once will fail again. One that worked for a
                # while is worth an early look.
                now = time.monotonic()
                failures = 1 if now - backend.born > 10 else self._pause.get(tid, (0, 0))[0] + 1
                failures = min(6, failures)
                self._pause[tid] = failures, now + .125 * 2 ** failures
                self._lose(tid, "unsupported or disconnected server")
                self._wake.set()  # A failed first snapshot never attached.
