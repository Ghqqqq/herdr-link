"""Read-only Antigravity trajectory v1. Keep projections, never result blobs."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import sqlite3
import stat
import time
from zlib import crc32

from . import Batch, Feed, _fugato
from ._files import FeedUnavailable, digest, identity, valid_id
from ._large import LargeBody, _lines
from ._pictures import MAX_BYTES, decode, header
from ._proto import Message, require
from ._shared import Detail, Display, change, clip, file_label, human, notice, obj, questions, string, tool


# Step.type -> field of its oneof. Field 5 holds CortexStepMetadata.
USER, PLANNER, ERROR, CHECKPOINT, SYSTEM, GENERIC = 14, 15, 17, 23, 101, 132
_BODY = {USER: 19, PLANNER: 20, ERROR: 24, CHECKPOINT: 30, SYSTEM: 114, GENERIC: 140}
_ACTIVE = {1, 2, 8, 9, 11}  # pending, running, generating, waiting, queued
_TYPES = {"run_command": "RunCommand", "edit_file": "FileEdit", "write_file": "FileEdit",
          "ask_question": "AskQuestion", "read_file": "ReadFile"}
# Herdr 0.9.5 reports its integration's name, not the short agent name.
_SOURCES = ("herdr:agy", "herdr:antigravity_cli", "herdr:antigravity-cli", "herdr:antigravity")
# The words agy gives its own list, and what the phone calls them.
_MARKS = {"done": "done", "in_progress": "running", "pending": "pending", "skipped": "skipped", "failed": "failed"}
_TASKS = {"status": "查看后台任务", "kill": "停止后台任务", "list": "列出后台任务"}
_TAIL = 24
_STALE = 120
_CHUNK = 256 * 1024
_LARGE = 8 * 1024 * 1024


def _path(ref, roots):
    if (not isinstance(ref, dict) or ref.get("agent", "agy") != "agy"
            or ref.get("source", "herdr:agy") not in _SOURCES):
        raise FeedUnavailable("no_record")
    dirs = {Path(d).resolve() / "conversations" for d in roots.agy}
    dirs = {d for d in dirs if not d.is_symlink()}
    value = ref.get("value")
    if ref.get("kind") == "id" and valid_id(value):
        paths = {d / (value + ".db") for d in dirs}
    elif ref.get("kind") == "path" and isinstance(value, str) and value.startswith(("/", "~/")):
        path = roots.home / value[2:] if value.startswith("~/") else Path(value)
        paths = {path} if (path.parent in dirs and path.suffix == ".db" and valid_id(path.stem)) else set()
    else:
        paths = set()
    paths = {p for p in paths if p.is_file() and not p.is_symlink()}
    if len(paths) != 1:
        raise FeedUnavailable("ambiguous" if paths else "no_record")
    return paths.pop()


def _timestamp(meta, key):
    stamp = meta.child(key)
    seconds, nanos = stamp.number(1), stamp.number(2)
    require(seconds < 253402300800 and nanos < 1000000000)
    return seconds * 1000 + nanos // 1000000


def _state(status):
    if status in _ACTIVE:
        return "running"
    if status in (6, 12):
        return "cancelled"
    return "failed" if status in (4, 7) else "ok"


def _declined(envelope):
    # A completed user interaction contains the request and its response.
    # An empty PermissionInteraction encodes allow=false in proto3.
    for interaction in envelope.many(147):
        request, reply = interaction.child(1), interaction.child(2)
        if not reply.number(24):  # a timeout is not a personal rejection
            for key in (19, 21, 23):  # file permission, permission, approval
                if key in request and key in reply and not reply.child(key).number(1):
                    return True
    return False


def _edit(display, payload, detail):
    # FileEdit.diff is a DiffBlock. Its start_line is zero-based.
    kind, path = payload.number(1), payload.text(2)
    require(kind in (1, 2, 3) and path and 3 in payload)
    block = payload.child(3)
    start = block.number(1)
    require(start < 2**31 and 3 in block)
    op = "create" if kind == 1 else "update"
    item = tool(display, "edit", {"path": path})
    if 4 in payload and not detail:
        # The writer includes DiffStats even for edits that reproduce the
        # entire file as context. Expand those lines only for feed.detail.
        stats = payload.child(4)
        plus, minus = stats.number(1), stats.number(2)
        require(max(plus, minus) < 2**31)
        item.update(files=[{"path": display.filename(path), "op": op,
                            "add": plus, "del": minus}], more=True)
        return item, ""
    before = after = 0
    lines = []
    for code, line in _lines(block):
        before += code != 1
        after += code != 2
        lines.append("+- "[code - 1] + line.text(1) + "\n")
    header = f"@@ -{start + bool(before)},{before} +{start + bool(after)},{after} @@\n"
    file, body = change(display, path, op, header + "".join(lines), detail=detail)
    item.update(files=[file], more=True)
    return item, body


def _answered(display, payload):
    result = []
    skipped = True
    for entry in payload.many(1, 64):
        title = display.short(entry.text(1), 1024)
        require(title)
        options = {opt.text(1): display.short(opt.text(2)) for opt in entry.many(2, 128)}
        require(all(options) and all(options.values()))
        q = dict(title=title, options=list(options.values()), multi=bool(entry.number(3)))
        if not entry.number(6):
            skipped = False
            selected = list(entry.strings(4, 128))
            require(all(key in options for key in selected))
            values = [options[key] for key in selected]
            if entry.text(5):
                values.append(entry.text(5))
            if values:
                q["answer"] = display.short("、".join(values), 1024)
        result.append(q)
    require(result)
    return dict(kind="question", questions=result), skipped


def _listed(display, args):
    """The step list of update_steps. Each call carries the whole list."""
    rows = []
    for entry in args.get("steps") if isinstance(args.get("steps"), list) else []:
        if title := display.short(obj(entry).get("title"), 200).strip():
            rows.append({"title": " ".join(title.split()), "state": _MARKS.get(obj(entry).get("status"), "pending")})
    return rows[:64]


def _markdown(rows):
    # What a phone shows that does not know the list yet.
    return "\n".join(f"- [{'x' if r['state'] in ('done', 'skipped') else ' '}] "
                     + ("**" + r["title"] + "**" if r["state"] == "running" else r["title"]) for r in rows)


def _lasting(seconds):
    if type(seconds) is not int or not 0 < seconds < 10**6:
        return ""
    minutes, rest = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return " ".join(f"{n} {unit}" for n, unit in ((hours, "小时"), (minutes, "分"), (rest, "秒")) if n)


def _output(task, limit):
    """taskDetails.output: what a command had written when its step was last saved."""
    for start, end in task._ranges(3, 1):
        raw = bytes(task._buf[max(start, end - limit):end])
        return raw.decode("utf-8", "ignore")
    return ""


def _log(task):
    """The file that it goes on writing to. Only the name counts, see Antigravity._written."""
    name = task.text(2, 4096).rpartition("/")[2]
    return name if re.fullmatch(r"task-\d{1,9}\.log", name) else ""


def _written(display, text):
    """As it stands in a terminal: a progress line that was written again counts once."""
    if "\r" in text:
        text = "\n".join(line.rstrip("\r").rpartition("\r")[2] for line in text.split("\n"))
    return display.clean(text)


def _last_line(display, text):
    line = next((line for line in reversed(_written(display, text).splitlines()) if line.strip()), "")
    return " ".join(line.split())[:200]


def _call(display, call, turn, state, result, detail, large, task):
    # ChatToolCall. Never display arguments_json, thinking signatures, or an
    # untyped result. Only command output and structured edits have details.
    key, name = call.text(1), call.text(2)
    require(valid_id(key) and name)
    # A prefix of arguments_json cannot be interpreted as a call.
    omitted = large and any(end - start > _CHUNK for start, end in call._ranges(3, 1))
    arguments = "" if omitted else call.text(3)
    try:
        args = json.loads(arguments or "{}")
        require(isinstance(args, dict))
        # JSON escapes can introduce lone surrogates even in valid UTF-8.
        if "\\ud" in arguments or "\\uD" in arguments:
            json.dumps(args, ensure_ascii=False).encode("utf-8")
    except UnicodeError as exc:
        raise FeedUnavailable("unsupported") from exc
    except (ValueError, RecursionError):
        # The planner can be part-way through writing a call.
        require(state != "ok")
        args = {}
    typed = result.child(6)  # GenericStepResult.payload (google.protobuf.Any)
    payload = None
    if 6 in result and name in _TYPES:
        require(typed.text(1) == "type.googleapis.com/exa.cortex.core.tools." + _TYPES[name])
        # ReadFile.value can include a large document or media. It has
        # nothing to contribute to the feed, even on a detail request.
        payload = Message() if name == "read_file" else typed.child(2)
    if state == "ok" and name in _TYPES:
        require(payload is not None)
    body = ""
    path = args.get("Path") or args.get("path")
    if name == "run_command" or (name.endswith("_bash") and string(args.get("command"))):
        raw = args.get("CommandLine") or args.get("command")
        if payload is not None:
            raw = payload.text(6, _CHUNK if large else None) or raw
            if state == "ok" and (payload.number(1) or payload.number(2)):
                state = "failed"
        require(state != "ok" or string(raw) or omitted)
        description = args.get("description") or args.get("toolSummary")
        item = tool(display, "bash", {"command": raw, "description": description}, detail=detail)
        if large:
            item["label"] = "命令内容过长，已截短"
            if display.commands and payload and any(b - a > _CHUNK for a, b in payload._ranges(6, 1)):
                item["command"] = ""  # the source itself is only a prefix
            elif display.commands and "sub" in item:
                item.setdefault("command", item["sub"])
        if name == "run_command" and 1 in result:
            limit = 2 * _CHUNK if detail else 4
            output = result.text(1, limit if large else None)
            if output:
                item["more"] = True
                if detail:
                    body = _written(display, output)
        elif name == "run_command" and state == "running" and (3 in task or _log(task)):
            # It runs beside the answer. What it has written by now can be read.
            item["more"] = True
            if detail:
                body = _written(display, _output(task, _CHUNK))
    elif name in ("edit_file", "write_file"):
        if large:
            target = payload.text(2, 4096) if payload is not None and 2 in payload else ""
            ready = (payload is not None and payload.number(1) in (1, 2, 3) and
                     bool(target) and 3 in payload and payload.child(3).number(1) < 2**31 and
                     3 in payload.child(3))
            label = file_label(display.filename(target if ready else path), 48)
            item = dict(kind="edit", tool="edit", label=label + "（改动过长）")
            if ready:
                item["more"] = True
        elif payload is not None:
            item, body = _edit(display, payload, detail)
        else:
            item = tool(display, "edit", {"path": path})
    elif name == "ask_question":
        if payload is not None:
            item, skipped = _answered(display, payload)
            if skipped:
                state = "cancelled"
        else:
            entries = args.get("questions", [])
            require(isinstance(entries, list) and len(entries) <= 64)
            item = questions(display, args)
            for q, entry in zip(item["questions"], entries):
                q["multi"] |= bool(obj(entry).get("is_multi_select"))
    elif name == "manage_task":
        # What goes on in the background. The record of its own says which command that was.
        item = tool(display, "other", {})
        item["label"] = _TASKS.get(args.get("Action"), "管理后台任务")
        about = result.child(3).child(9).text(1, 4096) if args.get("Action") != "list" else ""
        if about := display.short(" ".join(about.split())):
            item["sub"] = about
        if 1 in result:
            item["more"] = True
            if detail:
                body = display.clean(result.text(1, 2 * _CHUNK if large else None))
    elif name == "schedule":
        item = tool(display, "other", {})
        item["label"] = "定时等待 " + (_lasting(args.get("DurationSeconds")) or "一会儿")
        if about := display.short(" ".join(string(args.get("Prompt")).split())):
            item["sub"] = about
    elif name == "read_file" and omitted:
        item = dict(kind="tool", tool="read", label="读取参数过长，已省略详情")
    elif name in ("read_file", "list_dir") or (path and name.endswith(("_read", "_list"))):
        require(name != "read_file" or state != "ok" or string(path))
        item = tool(display, "read", {"path": path})
    elif name in ("grep_search", "find_by_name") or name.endswith(("_grep", "_glob")):
        item = tool(display, "grep", args)
    elif name in ("search_web", "read_url_content"):
        item = tool(display, "websearch", args)
    elif name == "invoke_subagent":
        item = tool(display, "agent", {"description": args.get("toolSummary")})
    else:
        item = tool(display, "other", {})
        if purpose := display.short(" ".join(string(args.get("toolSummary")).split()), 80):
            item["label"] = purpose
        item["sub"] = display.short(name, 80)
    item.update(id=f"call:{turn}:{key}", state=state)
    return item, body, args.get("Blocking") is False


def _foreign_tool(display, call):
    """A tool of an MCP server. Its name and its server, never what went in or came out."""
    item = tool(display, "other", {})
    try:
        args = obj(json.loads(call.text(3, _CHUNK) or "{}"))
    except (ValueError, RecursionError):
        return item
    name, server = (" ".join(display.short(string(args.get(key)), 80).split()) for key in ("ToolName", "ServerName"))
    if name:
        item["label"] = "调用 " + name
        # Programs that start a server for one run put a number behind its name.
        if server := re.sub(r"_[0-9a-f]{12}$", "", server):
            item["sub"] = "Fugato" if server == "duet_parent" else server
    return item


@dataclass(slots=True)
class _Step:
    checksum: int
    items: list
    title: str | None = None
    active: bool = False
    updated: int = 0
    calls: dict | None = None
    receipt: _fugato.Receipt | None = None
    pictures: tuple = ()
    end: tuple | None = None
    foreground: set | None = None
    log: str = ""                 # where a command beside the answer writes
    steps: list | None = None     # the whole list of update_steps
    said: bool = False
    turn: str = ""
    at: int = 0
    broken: Exception | None = None


def _media(step, item, buf, message, field):
    # CortexStepUserInput.media (9) and GenericStepResult.media (4)
    # both contain codeium_common_pb.Media. Only inline_data (2) is
    # the original. A uri, blobref or thumbnail is never followed.
    # Older user inputs used images (5) with ImageData.base64_data (1).
    encoded = field == 9 and 9 not in message
    locations, sizes = [], []
    try:
        for media in message.many(5 if encoded else field):
            key = 1 if encoded else 2
            if key not in media:
                continue
            start, end = media._one(key, None)
            for limit in (512, 256 * 1024):
                data = buf[start:min(end, start + limit)]
                try:
                    info = header(decode(data) if encoded else data)
                except ValueError:
                    info = None
                if info or end - start <= limit:
                    break
            if info:
                locations.append((start, end, encoded))
                sizes.append(info.size())
            elif field == 9 and not encoded and end > start and not item["text"].strip():
                # An explicit document can be the entire submission.
                if (mime := media.text(1)) and not mime.startswith("image/"):
                    item["text"] = "[文件]"
            if len(sizes) == 12:
                break
    except (FeedUnavailable, TypeError):
        pass  # Malformed optional media cannot hide an otherwise valid step.
    if sizes:
        step.pictures = tuple(locations)
        item["pictures"] = sizes


def _add_call(step, display, call, turn, state, result, detail, size, executes=False, task=Message(), planned=False):
    name = call.text(2)
    key = f"call:{turn}:{call.text(1)}"
    require(key not in step.calls)
    step.calls[key] = name
    if name == "call_mcp_tool":
        require(valid_id(call.text(1)))
        if size <= _fugato.LIMIT:
            receipt = _fugato.agy_receipt(display, call, turn, result, state, detail)
            if receipt is not None:
                if receipt.job:
                    step.receipt = receipt
                step.items.extend(p.data for p in receipt.parts)
                return next((p.body for p in receipt.parts if p.body), "")
        # Of unknown servers and malformed receipts only the name is shown.
        item, body = dict(_foreign_tool(display, call) if size <= _LARGE else tool(display, "other", {}),
                          state=state, id=key), ""
    elif name == "update_steps" and size <= _LARGE:
        # One list for the conversation, not a row for every mark. See _project_steps.
        if not planned and state in ("ok", "running"):
            try:
                rows = _listed(display, obj(json.loads(call.text(3) or "{}")))
            except (ValueError, RecursionError):
                rows = []
            if rows:
                step.steps = rows
        return ""
    elif size > _LARGE and name not in ("run_command", "edit_file", "write_file", "read_file"):
        require(valid_id(call.text(1)) and name)
        item, body = dict(kind="tool", tool="other", label="内容过长，已省略详情", state=state, id=key), ""
    else:
        item, body, background = _call(display, call, turn, state, result, detail, size > _LARGE, task)
        # A step that executes beside the answer is in the background, whatever the call asked for.
        if item.get("tool") == "run" and state == "running" and not background and not executes:
            if step.foreground is None:
                step.foreground = set()
            step.foreground.add(key)
        if item.get("tool") == "run" and state == "running":
            step.log = _log(task)
    step.items.append(item)
    return body


UNREADABLE = (FeedUnavailable, ValueError, TypeError, LookupError, RecursionError)


def _unreadable(idx, kind, checksum, error):
    """One step of another make costs its own row, not the conversation around it."""
    step = _Step(checksum, [], broken=error)
    if kind in (USER, PLANNER):
        step.items.append({"kind": "tool", "tool": "other", "label": "有一步读不出来，可以在终端里看",
                           "state": "ok", "id": f"{idx}:unreadable", "_unreadable": True})
    return step


def _foreign(kind, status, length, fmt, payload):
    return crc32(f"{kind}:{status}:{length}:{fmt}".encode(), crc32(payload) if isinstance(payload, bytes) else 0)


def _decode(display, idx, kind, status, buf, checksum, detail=False):
    step = _Step(checksum, [])
    if kind not in _BODY:
        return step, ""
    envelope = Message(buf)
    require(envelope.number(1) == kind and envelope.number(4) == status)
    require(status in _ACTIVE or status in (3, 4, 5, 6, 7, 12))
    if status == 5:
        return step, ""  # cleared: agy keeps the shell of an old step, with or without its body
    require(_BODY[kind] in envelope and sum(field in envelope for field in _BODY.values()) == 1)
    if kind == SYSTEM:
        return step, ""
    meta, data = envelope.child(5), envelope.child(_BODY[kind])
    source = meta.number(3)
    if kind == USER:
        step.said = source == 4
        require(source in (3, 4, 5, 6))
        if source != 4:
            return step, ""
        if status == 3 and not any(i in data for i in (2, 3, 5, 9)):
            require(data.only(19))
            return step, ""  # sent without a word
    if kind in (PLANNER, GENERIC):
        require(source == 2)
    turn = meta.text(12)
    require(not turn or valid_id(turn))
    at = _timestamp(meta, 1)
    step.updated = max(at, _timestamp(meta, 22), _timestamp(meta, 32))
    step.active = status in _ACTIVE
    body = ""
    limit = _CHUNK if len(buf) > _LARGE else None
    if kind == USER:
        # Ignore implicit prompts, scope items, attached state, and user_config.
        text = data.text(2, limit)
        if not text:
            pieces = []
            for part in data.many(3):
                pieces.append(part.text(1, limit))
                if limit is not None:
                    limit -= len(pieces[-1].encode())
                    if limit <= 3:
                        break
            text = "".join(pieces)
        item = display.message("user", text)
        text = item["text"]
        if human(text) or not text.strip():
            _media(step, item, buf, data, 9)
            if item["text"].strip() or step.pictures:
                if 19 in data:
                    try:
                        start, end = data._one(19, None)
                        if 8 <= end - start <= 64:
                            item["_client"] = data.text(19)
                    except (FeedUnavailable, TypeError):
                        pass  # A malformed optional client id cannot hide the message.
                step.items.append(item)
    elif kind == PLANNER:
        # Only responses are visible. Neither thinking nor raw_thinking is text.
        require(status != 3 or any(i in data for i in (1, 3, 7, 8, 16, 20)))
        item = display.message("assistant", data.text(8, limit) or data.text(1, limit))
        if item["text"].strip():
            step.items.append(item)
        step.calls = {}
        for call in data.many(7, 256):
            state = "running" if status == 3 else _state(status)
            _add_call(step, display, call, turn, state, Message(), detail, len(buf), planned=True)
            step.active |= state == "running"
        if status == 3 and not step.calls and step.items:
            step.end = turn, "failed"
    elif kind == GENERIC:
        call = meta.child(4)
        state = "cancelled" if status in (4, 7) and _declined(envelope) else _state(status)
        step.calls = {}
        try:
            result = data.child(2)
        except FeedUnavailable:
            if call.text(2) != "call_mcp_tool":
                raise
            result = Message()
        body = _add_call(step, display, call, turn, state, result, detail, len(buf), executes=status == 2,
                         task=envelope.child(148))
        if step.items and step.items[-1]["kind"] == "tool":
            _media(step, step.items[-1], buf, result, 4)
    elif kind == CHECKPOINT:
        step.title = display.title(data.text(10, limit))
        step.items.append(notice("compacted"))
    if status == 12 or (kind == PLANNER and status == 6):
        step.items.append(notice("interrupted"))
        step.end = turn, "cancelled"
    elif kind == ERROR or (kind == PLANNER and status in (4, 7)):
        error = {}
        if kind == ERROR:
            try:
                error["message"] = data.text(1, 2048)
                error["code"] = data.child(3).text(3, 2048)
            except FeedUnavailable:
                pass  # An unfamiliar reason cannot hide the notice.
        step.items.append(notice("error", error))
    step.turn, step.at = turn, at
    for item in step.items:
        item.setdefault("id", f"{idx}:{item['kind']}")
        if turn:
            item["turn"] = turn
        if at:
            item["at"] = at
    return step, body


class _Busy(FeedUnavailable):
    transient = True

    def __init__(self):
        super().__init__("no_record")


@contextmanager
def _reading():
    try:
        yield
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 255
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise _Busy() from exc
        transient = code in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_READONLY)
        raise FeedUnavailable("no_record" if transient else "unsupported") from exc
    except OSError as exc:
        raise FeedUnavailable("no_record") from exc


def generation_model(db):
    # agy 1.6.4: the final generation can contain a very large request.
    # Seek over it. Only field 1.21 is the model's public display name.
    import engine
    try:
        idx, = db.execute("select idx from gen_metadata order by idx desc limit 1").fetchone()
        with db.blobopen("gen_metadata", "data", idx, readonly=True) as blob:
            field = Message(blob).child(1)
            start, end = field._one(21, None)
            if 0 < end-start <= 128:
                return engine.agy_value(blob[start:end].decode())
    except (sqlite3.Error, FeedUnavailable, ValueError, TypeError):
        pass
    return {}


class Antigravity(Feed):
    """Short autocommit reads. No locks held between feed calls."""
    def __init__(self, ref, roots):
        self._path = _path(ref, roots)
        self._display = Display(roots.home)
        self._db = None
        self._limit = 60
        self._last = None
        self._visible = 0
        self._steps = {}
        self.bad_records = self.unknown_steps = 0
        self.gen = token_hex(12)
        with _reading():
            self._connect()

    def _connect(self):
        self.close()
        if self._path.is_symlink():
            raise FeedUnavailable("no_record")
        self._identity = identity(self._path.stat())
        self._file_id = digest(repr((self._identity, self._path.stem)).encode())
        self._version = None
        self._db = sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True,
                                   timeout=.005, autocommit=True)
        try:
            self._db.execute("pragma query_only=on")
            self._db.execute("pragma trusted_schema=off")
            self._check()
            wal = self._db.execute("pragma journal_mode").fetchone() == ("wal",)
            self.changes = self._path.with_suffix(".db-wal") if wal else None
        except BaseException:
            self.close()
            raise

    def _check(self):
        if self._db.execute("pragma user_version").fetchone() != (1,):
            error = FeedUnavailable("unsupported")
            error.fields = ("user_version",)
            raise error
        info = self._db.execute("pragma table_info(steps)").fetchall()
        columns = {r[1]: r[2].upper() for r in info}
        require([r[1] for r in info if r[5]] == ["idx"])  # blobopen uses rowid
        require(all(columns.get(k) == "INTEGER" for k in ("idx", "step_type", "status", "step_format"))
                and columns.get("step_payload") == "BLOB")
        ids = self._db.execute("select cascade_id from trajectory_meta limit 2").fetchall()
        if ids != [(self._path.stem,)]:
            raise FeedUnavailable("no_record")

    @property
    def has_history(self):
        return len(self._steps) > _TAIL

    def history_changed(self):
        # Only the retained connection can compare these data_version values.
        with _reading():
            return (self.has_history and not self._path.is_symlink()
                    and identity(self._path.stat()) == self._identity and self._version_now() != self._version)

    def _version_now(self):
        return self._db.execute("pragma data_version").fetchone()[0]

    def _read(self, idx, kind, status, length, detail=False):
        # Stream the checksum of oversized steps (usually read_file media).
        # Decode just their wire headers and visible fields by offset.
        require(isinstance(length, int) and length >= 0)
        with self._db.blobopen("steps", "step_payload", idx, readonly=True) as blob:
            if len(blob) != length:
                raise _Busy()  # in flight, retry on next poll
            def media():
                try:
                    return Message(blob).child(5).child(4).text(2) in ("read_file", "call_mcp_tool")
                except UNREADABLE:
                    return True

            if length > _LARGE or length > 1024 * 1024 and (kind == USER or kind == GENERIC and media()):
                checksum = 0
                while chunk := blob.read(2 * _CHUNK):
                    checksum = crc32(chunk, checksum)
                return self._decoded(idx, kind, status, blob, checksum, detail)
            buf = blob.read()
        return self._decoded(idx, kind, status, buf, crc32(buf), detail)

    def _decoded(self, idx, kind, status, buf, checksum, detail):
        checksum = crc32(f"{kind}:{status}:{len(buf)}".encode(), checksum)
        old = self._steps.get(idx)
        if not detail and old and old.checksum == checksum:
            return old, ""
        try:
            return _decode(self._display, idx, kind, status, buf, checksum, detail)
        except UNREADABLE as exc:
            if detail or getattr(exc, "reason", "unsupported") != "unsupported":
                raise
            return _unreadable(idx, kind, checksum, exc), ""

    def _batch_rows(self, start, end):
        return self._db.execute(
            "select idx,step_type,status,step_format,length(step_payload),"
            "case when length(step_payload)<=16384 then step_payload end from steps "
            "where idx between ? and ? order by idx limit 128", (start, end)).fetchall()

    def _history(self, end):
        start = -(1 << 63)
        while start <= end:
            rows = self._batch_rows(start, end)
            if not rows:
                break
            yield from rows
            start = rows[-1][0] + 1

    def _rows(self):
        # Leave the mutable tail for a short snapshot that includes appends
        # during the historical scan. No statement stays open while yielding.
        boundary = self._db.execute("select idx from steps order by idx desc limit 1 offset ?",
                                    (_TAIL,)).fetchone()
        self._tail_start = boundary[0] + 1 if boundary else -(1 << 63)
        yield from self._history(self._tail_start - 1)
        self._db.execute("begin")
        try:
            self._check()
            self._tail_version = self._version_now()
            self._tail_engine = generation_model(self._db)
            rows = self._batch_rows(self._tail_start, (1 << 63)-1)
            if len(rows) == 128 and self._db.execute("select max(idx) from steps").fetchone()[0] > rows[-1][0]:
                raise _Busy()  # retry with a new boundary after a large commit
            self._streamed = False
            space = 8 * 1024 * 1024
            for i, (idx, kind, status, fmt, length, payload) in enumerate(rows):
                if payload is None:
                    require(type(length) is int)
                    if length > space:
                        # Keep large media streaming, fenced by data_version.
                        self._streamed = True
                        continue
                    with self._db.blobopen("steps", "step_payload", idx, readonly=True) as blob:
                        rows[i] = idx, kind, status, fmt, length, blob.read()
                    space -= length
        finally:
            self._db.execute("rollback")
        yield from rows

    def _verified(self, steps):
        # A commit during the scan may have changed any historical row.
        # Check the entire ordered prefix against the tail's version.
        indices = iter(steps)
        for idx, kind, status, fmt, length, payload in self._history(self._tail_start - 1):
            if next(indices, None) != idx or type(kind) is not int or type(status) is not int:
                return False
            if fmt != 0:
                checksum = _foreign(kind, status, length, fmt, payload)
            elif isinstance(payload, bytes):
                checksum = crc32(f"{kind}:{status}:{length}".encode(), crc32(payload))
            else:
                step, _ = self._read(idx, kind, status, length)
                checksum = step.checksum
            if checksum != steps[idx].checksum:
                return False
        return next(indices, self._tail_start) >= self._tail_start

    def _scan(self):
        # An older row can be rewritten without changing its idx, type, status
        # or size. Recheck bytes only after a commit, reusing unchanged items.
        self._check()
        steps = {}
        unknown = 0
        calls = {}
        broken, readable = None, False
        for idx, kind, status, fmt, length, payload in self._rows():
            require(type(idx) is int and idx >= 0 and idx not in steps
                    and type(kind) is int and type(status) is int)
            unknown += kind not in _BODY
            if fmt != 0:
                steps[idx] = _unreadable(idx, kind, _foreign(kind, status, length, fmt, payload),
                                         FeedUnavailable("unsupported"))
            elif isinstance(payload, bytes):
                steps[idx], _ = self._decoded(idx, kind, status, payload, crc32(payload), False)
            else:
                steps[idx], _ = self._read(idx, kind, status, length)
            step = steps[idx]
            if step.calls and any(calls.get(key, name) != name for key, name in step.calls.items()):
                step = steps[idx] = _unreadable(idx, kind, step.checksum, FeedUnavailable("unsupported"))
            if step.broken:
                broken = broken or step.broken
                unknown += kind in _BODY
            else:
                calls.update(step.calls or {})
                readable |= kind in (USER, PLANNER)
        if broken and not readable:
            # Nothing that anybody said can be read: another format altogether.
            raise FeedUnavailable("unsupported") from broken
        return steps, unknown

    def _refresh(self):
        with _reading():
            if (not self._db or self._path.is_symlink()
                    or identity(self._path.stat()) != self._identity):
                self._connect()
            for _ in range(3 if self._version is None else 2):
                version = self._version_now()
                if version == self._version:
                    return
                try:
                    steps, unknown = self._scan()
                    if version != self._tail_version and not self._verified(steps):
                        continue
                    if ((version != self._tail_version or self._streamed)
                            and self._version_now() != self._tail_version):
                        continue
                except (FeedUnavailable, sqlite3.Error):
                    if version != self._version_now():
                        continue  # the writer changed a row between short reads
                    raise
                if identity(self._path.stat()) != self._identity:
                    self._connect()
                    continue
                changed = self._project_steps(steps)
                self.engine = self._tail_engine
                self._version = self._tail_version
                self.unknown_steps = self.bad_records = unknown
                return changed
            raise _Busy()

    def _project_steps(self, steps):
        items, details, pictures = {}, {}, {}
        self._receipts = {}
        pending = {}
        self._settled = {}
        self._lists = {}
        listed = None  # where the list began that is being worked on
        logs = {}
        rounds, names = {}, {}
        latest = first = None
        self._expires = 0
        lost = False
        for idx, step in steps.items():
            latest = step.title or latest
            if step.said:
                listed = None
            if step.steps:
                if listed is None:
                    listed = f"{idx}:steps"
                    items[listed] = {"id": listed, "kind": "plan", "state": "ok"}
                    for name, value in (("turn", step.turn), ("at", step.at)):
                        if value:
                            items[listed][name] = value
                items[listed] = dict(items[listed], steps=step.steps, text=_markdown(step.steps))
                self._lists[listed] = idx
            receipt = step.receipt
            if receipt and receipt.count:
                rounds[receipt.job] = receipt.count
            if step.items or step.active or step.updated:
                self._expires = 0
                if step.active:
                    updated = step.updated / 1000 or self._path.stat().st_mtime
                    if updated <= time.time() + 60:
                        self._expires = updated + _STALE
            for item in step.items:
                if lost and item.get("_unreadable"):
                    continue  # one line for a whole stretch
                lost = bool(item.get("_unreadable"))
                if receipt and item["kind"] == "worker":
                    info = item["worker"]
                    if receipt.by_name:
                        item = dict(item, worker=dict(info, id=names.get(info["name"], "")))
                    else:
                        names[info["name"]] = info["id"]
                    if not receipt.count and info["event"] == "finished":
                        item = dict(item, id=_fugato.finish_id(receipt.job, rounds.get(receipt.job, 1)))
                    if self._receipts.setdefault(item["id"], idx) != idx:
                        continue
                key = item["id"]
                if not first and item["kind"] == "user":
                    first = self._display.title(item["text"])
                if key in items and "at" in items[key]:
                    item = dict(item, at=items[key]["at"])
                items[key] = item
                if item.get("state") != "running":
                    logs.pop(key, None)
                elif step.log:
                    logs[key] = step.log
                if item.get("tool") == "run":
                    turn = item.get("turn", "")
                    if step.foreground and key in step.foreground:
                        pending.setdefault(turn, set()).add(key)
                    elif turn in pending:
                        pending[turn].discard(key)
                    self._settled.pop(key, None)
                if item.get("pictures"):
                    pictures[key] = idx
                else:
                    pictures.pop(key, None)
                if item.get("more"):
                    details[key] = idx
                if item.get("command") == "":
                    details["@command/" + key] = idx
            if step.end:
                turn, state = step.end
                for key in pending.pop(turn, ()):
                    # Keep the decoded step intact. The mutable tail can
                    # turn a final answer back into a draft on the next read.
                    items[key] = dict(items[key], state=state)
                    self._settled[key] = idx
        self._pending = pending
        self._title = latest or first
        # What the card and the live line say about the work at hand.
        self.steps = items[listed]["steps"] if listed else []
        self._tasklogs = logs
        rewritten = any(pictures.get(key) != idx or self._steps[idx].checksum != steps[idx].checksum
                        for key, idx in getattr(self, "_pictures", {}).items())
        self._pictures = pictures
        self._steps, self._items, self._details = steps, items, details
        self._indices = list(steps)
        self._ids = list(items)
        self._boundary = self._fingerprint(len(steps), len(items))
        self._tail = "".join(f"{steps[k].checksum:08x}" for k in self._indices[-_TAIL:])
        if self._last:
            changed = self._changed(self._last.cursor)
            if rewritten or changed is None:
                self.gen = token_hex(12)
            return changed

    def _fingerprint(self, n, count):
        # Bind a resume token to the old ordered item ids, row indices and
        # immutable prefix. A disappearing item or row needs a fresh snapshot.
        prefix = [(idx, self._steps[idx].checksum if i < n - _TAIL else None)
                  for i, idx in enumerate(self._indices[:n])]
        return digest(repr((self._file_id, prefix, self._ids[:count])).encode())

    def _cursor(self):
        end = self._indices[-1] if self._indices else -1
        return f"{self.gen}.{end}.{len(self._steps)}.{len(self._ids)}.{self._boundary}.{self._tail}.{self._visible}"

    def _changed(self, cursor):
        try:
            gen, end, n, count, boundary, tail, visible = cursor.split(".")
            end, n, count, visible = int(end), int(n), int(count), int(visible)
        except (ValueError, AttributeError):
            return None
        if (not re.fullmatch("[0-9a-f]{24}", gen) or not 0 <= n <= len(self._steps)
                or not 0 <= visible <= count <= len(self._items) or end != (self._indices[n - 1] if n else -1)
                or boundary != (self._boundary if n == len(self._steps) and count == len(self._items)
                                else self._fingerprint(n, count))
                or not re.fullmatch(f"[0-9a-f]{{{8 * min(n, _TAIL)}}}", tail)):
            return None
        changed = set(self._indices[n:])
        rewritten = False
        for i, idx in enumerate(self._indices[max(0, n - _TAIL):n]):
            if self._steps[idx].checksum != int(tail[8 * i:8 * i + 8], 16):
                changed.add(idx)
                rewritten = True
        ids = {item["id"] for idx in changed for item in self._steps[idx].items if item["kind"] != "worker"}
        ids.update(key for key, idx in self._receipts.items() if idx in changed)
        ids.update(key for key, idx in self._settled.items() if idx in changed)
        ids.update(key for key, idx in self._lists.items() if idx in changed)
        if rewritten:
            ids.update(key for keys in self._pending.values() for key in keys)
        return visible, ids

    def _batch(self, items, more=False):
        return Batch(self.gen, self._cursor(), items, more,
                     "working" if time.time() < self._expires else "idle")

    def snapshot(self, limit: int) -> Batch:
        self._refresh()
        self._limit = max(1, limit)
        self._visible = max(0, len(self._ids) - self._limit)
        self._last = self._batch([self._items[k] for k in self._ids[-self._limit:]],
                                 len(self._ids) > self._limit)
        return self._last

    def poll(self) -> Batch | None:
        try:
            changed = self._refresh()
        except _Busy:
            if self._last:
                return None  # busy, try again without advancing the cursor
            raise
        if not self._last:
            return None  # a reconnect may call poll before since
        if self.gen != self._last.gen:
            batch = self.snapshot(self._limit)
            batch.reset = True
            return batch
        now = self._batch([])
        if now.turn == self._last.turn and now.cursor == self._last.cursor:
            return None
        return self._resume(self.gen, self._last.cursor, changed)

    def since(self, gen: str, cursor: str) -> Batch | None:
        self._refresh()
        return self._resume(gen, cursor)

    def _resume(self, gen, cursor, changed=None):
        if (not isinstance(cursor, str) or cursor.partition(".")[0] != gen
                or (self._last and self.gen != gen)):
            return None
        if changed is None:
            changed = self._changed(cursor)
        if changed is None:
            return None
        # Only the supplied cursor confirms which pages reached the phone.
        self._visible, ids = changed
        self.gen = gen
        self._last = self._batch([self._items[k] for k in self._ids[self._visible:] if k in ids])
        return self._last

    def before(self, item_id: str, limit: int, *, accept=None) -> Batch:
        if not self._last:
            self._refresh()
        end = self._ids.index(item_id) if item_id in self._items else 0
        start = max(0, end - max(0, limit))
        if accept:
            for i in range(end-1, start-1, -1):
                if not accept(self._items[self._ids[i]]):
                    start = i + 1
                    break
        if start < end and start < self._visible:
            self._visible = start
            if self._last:
                # Paging changes the visible floor, not the committed rows.
                base = self._last.cursor.rsplit(".", 1)[0]
                self._last = replace(self._last, cursor=f"{base}.{start}")
        page = self._batch([self._items[k] for k in self._ids[start:end]], start > 0)
        # A title read can observe rows that poll has yet to deliver.
        if self._last and self._last.gen == page.gen:
            page.cursor = self._last.cursor
        return page

    def picture_version(self):
        return identity(self._path.stat()), self._version_now()

    def picture_source(self, item_id):
        return self._steps[self._pictures[item_id]].pictures

    def picture(self, item_id, n):
        idx = self._pictures[item_id]
        step = self._steps[idx]
        if not 0 <= n < len(step.pictures):
            raise LookupError
        start, end, encoded = step.pictures[n]
        if end - start > (4 * ((MAX_BYTES + 2) // 3) if encoded else MAX_BYTES):
            raise ValueError
        with _reading():
            row = self._db.execute("select step_type,status from steps where idx=?", (idx,)).fetchone()
            if not row or identity(self._path.stat()) != self._identity:
                raise LookupError
            with self._db.blobopen("steps", "step_payload", idx, readonly=True) as blob:
                checksum = 0
                while chunk := blob.read(_CHUNK):
                    checksum = crc32(chunk, checksum)
                if crc32(f"{row[0]}:{row[1]}:{len(blob)}".encode(), checksum) != step.checksum:
                    raise LookupError
                raw = blob[start:end]
                return decode(raw) if encoded else raw

    def _written(self, key, limit):
        """What the command has written by now. The place follows from the conversation, whatever the record says."""
        if not (name := self._tasklogs.get(key)):
            return ""
        place = Path("brain", self._path.stem, ".system_generated/tasks")
        try:
            base = self._path.parent.parent.resolve()
            if (base / place).resolve() != base / place:
                return ""
            with open(os.open(base / place / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return ""
                file.seek(max(0, info.st_size - limit))
                return file.read(limit).decode("utf-8", "ignore")
        except OSError:
            return ""

    def output(self):
        """The last line of the command that runs."""
        key = next(reversed(self._tasklogs), None) if self._last else None
        return _last_line(self._display, self._written(key, 4096)) if key else ""

    def _step_checksum(self, idx):
        with _reading():
            row = self._db.execute(
                "select step_type,status,length(step_payload) from steps where idx=?", (idx,)
            ).fetchone()
            if not row or self._path.is_symlink() or identity(self._path.stat()) != self._identity:
                return None
            kind, status, length = row
            if type(length) is not int or length < 0:
                return None
            with self._db.blobopen("steps", "step_payload", idx, readonly=True) as blob:
                if len(blob) != length:
                    return None
                checksum = 0
                while chunk := blob.read(2 * _CHUNK):
                    checksum = crc32(chunk, checksum)
            return crc32(f"{kind}:{status}:{length}".encode(), checksum)

    def _page_origin(self, item_id, body):
        idx = self._details.get(item_id)
        if self._items.get(item_id, {}).get("state") == "running":
            return None  # read again each time, the next page of it is already another text
        return (idx, self._steps[idx].checksum) if idx is not None and idx in self._steps else None

    def _page_unchanged(self, item_id, origin, stamp):
        if not origin or self._details.get(item_id) != origin[0]:
            return False
        idx, checksum = origin
        if self._path.is_symlink() or stamp[0] != self._identity:
            return False
        if stamp[1] == self._version:
            return idx in self._steps and self._steps[idx].checksum == checksum
        if self._step_checksum(idx) != checksum:
            return False
        with _reading():
            return self._version_now() == stamp[1]

    def clear_pages(self):
        if hasattr(self, "_pages"):
            self._pages.clear()

    def _page_body(self, item_id):
        return self._detail(item_id, True)

    def detail(self, item_id: str) -> Detail:
        return self._detail(item_id, False)

    def _detail(self, item_id, page):
        if not self._last:
            self._refresh()
        if item_id in self._details:
            idx = self._details[item_id]
            with _reading():
                row = self._db.execute(
                    "select step_type,status,length(step_payload) from steps where idx=?", (idx,)
                ).fetchone()
                if row and identity(self._path.stat()) == self._identity:
                    if not item_id.startswith("@command/") and row[0] == GENERIC:
                        diff = self._items[item_id]["kind"] == "edit"
                        large = row[2] > _LARGE
                        if large and (page or diff) or page and diff and row[2] >= 128 * 1024:
                            if self._version != self._version_now():
                                step, _ = self._read(idx, *row)
                                if step.checksum != self._steps[idx].checksum:
                                    if page:
                                        raise LookupError
                                    return Detail("", False, False)
                            if page:
                                return LargeBody(idx, self._steps[idx].checksum, diff)
                            return Detail("改动过长，已省略详情", False, True)
                    step, body = self._read(idx, *row, detail=True)
                    # A command that runs writes on. What it has written by now is the answer.
                    growing = self._items.get(item_id, {}).get("state") == "running"
                    if step.checksum == self._steps[idx].checksum or growing:
                        if item_id.startswith("@command/"):
                            key = item_id.removeprefix("@command/")
                            body = next((i.get("command", "") for i in step.items if i["id"] == key), "")
                            diff = False
                        else:
                            diff = self._items[item_id]["kind"] == "edit"
                        if growing and (written := self._written(item_id, _CHUNK)):
                            body = _written(self._display, written)
                        if page:
                            return Detail(body, diff, False)
                        return Detail(clip(body, _CHUNK), diff, len(body.encode()) > _CHUNK)
        if page:
            raise LookupError
        return Detail("", False, False)

    def title(self) -> str | None:
        try:
            self._refresh()
        except _Busy:
            return self._title if self._last and self._version is not None else None
        return self._title

    def close(self) -> None:
        if hasattr(self, "_pages"):
            self._pages.clear()
            del self._pages
        if self._db is not None:
            self._db.close()
            self._db = None
