"""Small local records. Run with the trouble folder to read a summary."""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import threading
import time
from time import monotonic
import unicodedata

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import files
from wire import AGENTS, MESSAGES, encode, require


_WORDS = frozenset(("mode on off esc enter to interrupt for shortcuts agents agent shell shells tasks task "
                    "manage plan auto accept edits bypass permissions tokens shift tab cycle").split())
_MARKERS = {"claude": "❯", "codex": "›", "agy": ">"}
_STAGES = frozenset(("reserve prepare bind provider guard editor paste enter submit write dispatch confirm "
                     "persist finish start answer stop send backend").split())
_NAMES = ("current.jsonl", "previous.jsonl", "oldest.jsonl")
_PHONE = ("phone.jsonl", "phone-previous.jsonl", "phone-oldest.jsonl")
_KINDS = {"send", "answer", "stop", "launch", "backend"}
_PHONE_STAGES = {
    "hang": {"main"}, "scroll": {"tracking"}, "start": {"drawn", "fresh"}, "open": {"cached", "fresh"},
    "reconnect": {"address", "disconnected", "outdated", "unavailable", "timeout", "storage"},
    "send": {"delivered", "failed", "unknown"},
    "act": {"answer", "stop", "launch", "close", "engine", "history"},
    "tap": {"checking", "answered", "renewed", "moving", "repeated"},
}
_OPTIONAL = {"agent": AGENTS, "size": {"s", "m", "l"}, "code": MESSAGES, "link": {"backend", "terminal"}}
_WEEK = 7 * 86400
_LIMIT = 2048
_ROWS = 300
_writer = ThreadPoolExecutor(1, "trouble")
_slots = threading.BoundedSemaphore(1024)
root = None  # only a running worker writes anything, see start()


def _mask(row, end):
    def word(match):
        text = match[0]
        if match.end() <= end and text.isascii() and text.lower() in _WORDS:
            return text
        return "".join(c if c == "_" else "9" if unicodedata.category(c).startswith("N")
                       else "字" if unicodedata.east_asian_width(c) in "WF" else "x" for c in text)

    masked = re.sub(r"\w+", word, row)
    return "".join(c if unicodedata.category(c)[0] not in "CM" else "x" for c in masked)


def _screen(agent, view):
    if not view or agent not in _MARKERS or getattr(view, "scrolled", False):
        return []
    text = view.text[-16384:]
    rows = text.rstrip().split("\n")
    if len(text) < len(view.text):
        rows.pop(0)  # the middle of a row is no evidence of an editor
    for i in range(len(rows) - 1, -1, -1):
        row = rows[i].strip()
        editor = row[:1] in (_MARKERS[agent], "!") and (len(row) == 1 or row[1].isspace())
        if editor or re.fullmatch(r"─{6,}", row):
            result = []
            wrapped = False
            for j, line in enumerate(rows[i:i+6], i):
                # "plan" can be a draft, part of a path or even the next
                # line of a page title. Resume only at a known control.
                if line.strip().lower() in ("? for shortcuts", "esc to interrupt"):
                    wrapped = False
                private = re.search(r"⧉|(?<!\S)(?:\S*[/\\@~]|\S*[^\d\s.]\.\S+)", line)
                end = private.start() if private else len(line)
                if wrapped or editor and j == i:
                    end = 0
                result.append(_mask(line[:513], end)[:512])
                wrapped |= private is not None
            return result
    return []


def _versions(facts):
    versions = {}
    for name in ("cli", "module", "protocol", "bridge"):
        value = facts.get(name)
        if type(value) is int:
            value = str(value)
        elif isinstance(value, tuple) and len(value) <= 4 and all(type(n) is int for n in value):
            value = ".".join(map(str, value))
        if type(value) is str and re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){0,3}", value):
            versions[name] = value
    return versions


def _open(folder, name, create=False, *, read=False):
    flags = (os.O_RDONLY if read else os.O_RDWR) | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags | (os.O_CREAT if create else 0), 0o600, dir_fd=folder)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise PermissionError()
        if not read and stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        return os.fdopen(fd, "rb" if read else "r+b")
    except Exception:
        os.close(fd)
        raise


def _recent(file, cutoff, *, phone=False):
    lines = file.read(_LIMIT * _ROWS + 1).splitlines(keepends=True)
    recent = []
    for line in lines[-_ROWS:]:
        if not line.endswith(b"\n") or len(line) > _LIMIT:
            continue
        try:
            row = json.loads(line)
            if phone and _phone_note(row, cutoff + _WEEK) or not phone and datetime.fromisoformat(row["time"]).timestamp() >= cutoff:
                recent.append(line)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError, OSError):
            pass
    if recent != lines:
        file.seek(0)
        file.writelines(recent)
        file.truncate()
    return recent


def _rotate(folder, names):
    for old, new in reversed(list(zip(names, names[1:]))):
        try:
            os.replace(old, new, src_dir_fd=folder, dst_dir_fd=folder)
        except FileNotFoundError:
            pass


def _write(folder, record):
    cutoff = time.time() - _WEEK
    # Compare what fits on disk, leaving room for a larger count.
    if record:
        while len(encode(record)) > _LIMIT - 16:
            if "screen" in record and any(record["screen"]):
                record["screen"] = [row[:len(row)//2] for row in record["screen"]]
            elif record.get("names"):
                record["names"] = record["names"][:-1]
            else:
                return
    for name in reversed(_NAMES):
        try:
            file = _open(folder, name, create=bool(record and name == _NAMES[0]))
        except FileNotFoundError:
            continue
        with file:
            lines = _recent(file, cutoff)
            if not record or name != _NAMES[0]:
                continue
            if lines:
                last = json.loads(lines[-1])
                if all(last.get(k) == v for k, v in record.items() if k not in ("time", "count", "waited")):
                    record["count"] = min(999999999, last["count"] + 1)
                    file.seek(-len(lines.pop()), os.SEEK_END)
                    file.truncate()
            if len(lines) < _ROWS:
                file.write(encode(record) + b"\n")
                return
    if record:
        _rotate(folder, _NAMES)
        with _open(folder, _NAMES[0], create=True) as file:
            file.write(encode(record) + b"\n")


def _phone_note(row, now):
    if type(row) is not dict:
        return
    at, ms, n = row.get("at"), row.get("ms"), row.get("n", 1)
    kind, stage = row.get("kind"), row.get("stage")
    if (type(at) is not int or not (now - _WEEK) * 1000 <= at <= (now + 300) * 1000
            or type(ms) is not int or not 0 <= ms <= 86400000 or type(n) is not int or not 1 <= n <= 999999999
            or type(kind) is not str or type(stage) is not str):
        return
    note = dict(at=at, ms=ms, kind=kind if kind in _PHONE_STAGES else "unknown",
                stage=stage if stage in _PHONE_STAGES.get(kind, ()) else "unknown")
    if "n" in row:
        note["n"] = n
    for key, words in _OPTIONAL.items():
        if key in row:
            if type(row[key]) is not str:
                return
            note[key] = row[key] if row[key] in words else "unknown"
    return note


def _write_phone(folder, batch):
    cutoff = time.time() - _WEEK
    seen = set()
    count = 0
    for name in _PHONE:
        try:
            file = _open(folder, name)
        except FileNotFoundError:
            continue
        with file:
            lines = _recent(file, cutoff, phone=True)
            if name == _PHONE[0]:
                count = len(lines)
            seen.update(lines)
    # The last acknowledgement may have gone with the socket, even across rotation.
    pending = [line for line in batch if line not in seen]
    while pending:
        if count == _ROWS:
            _rotate(folder, _PHONE)
            count = 0
        chunk = pending[:_ROWS-count]
        with _open(folder, _PHONE[0], create=True) as file:
            file.seek(0, os.SEEK_END)
            file.writelines(chunk)
        count += len(chunk)
        del pending[:len(chunk)]


def _save(root, record):
    try:
        with files.folder(root, create=bool(record)) as parent:
            with files.directory(parent, "trouble", create=bool(record)) as (folder, _):
                info = os.fstat(folder)
                if info.st_uid != os.getuid():
                    return False
                if stat.S_IMODE(info.st_mode) != 0o700:
                    os.fchmod(folder, 0o700)
                if isinstance(record, list):
                    _write_phone(folder, record)
                else:
                    _write(folder, record)
                    if record is None:
                        _write_phone(folder, [])
                return True
    except Exception:
        return False
    finally:
        _slots.release()


def _queue(record):
    if not root or not _slots.acquire(blocking=False):
        return
    try:
        return _writer.submit(_save, root, record)
    except Exception:
        _slots.release()


def start(folder):
    """The folder of the worker's state."""
    global root
    root = Path(folder)
    prune()


def prune():
    _queue(None)


class Phone:
    """One budget across reconnects. Acknowledge only after the writer has closed the file."""
    def __init__(self):
        self.arrivals = deque()

    async def put(self, app, items):
        if type(app) is not str or type(items) is not list or not 1 <= len(items) <= 50:
            return False
        tick = monotonic()
        while self.arrivals and self.arrivals[0] <= tick - 60:
            self.arrivals.popleft()
        require(len(self.arrivals) + len(items) <= 200, "busy")
        self.arrivals.extend([tick] * len(items))
        if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){1,2} \([0-9]{1,10}\)", app):
            app = "unknown"
        now = time.time()
        batch = [encode(dict(note, app=app)) + b"\n" for row in items if (note := _phone_note(row, now))]
        if batch:
            job = _queue(batch)
            require(job and await asyncio.shield(asyncio.wrap_future(job)), "busy")
        return True


def note(kind, status, code, stage, *, agent, link, waited, view=None, facts=None):
    """Best effort. Only the masked rows and fixed fields can enter the queue.
    waited is in seconds. Versions in facts are cli, module, protocol and bridge."""
    try:
        if kind not in _KINDS:
            return
        if status not in ("unknown", "rejected", "lost", "missing") and code != "not_sent":
            return
        facts = facts or {}
        record = dict(time=datetime.fromtimestamp(time.time()).astimezone().isoformat(timespec="milliseconds"),
                      kind=kind, status="not_sent" if code == "not_sent" else status,
                      code=code if code in MESSAGES or code in ("version", "reopen") else "unavailable",
                      stage=stage if stage in _STAGES else "unknown",
                      agent=agent if agent in AGENTS else "unknown",
                      link=link if link in ("backend", "terminal") else "unknown",
                      waited=round(min(86400., max(0., waited)), 3) if math.isfinite(waited) else 0,
                      versions=_versions(facts), screen=_screen(agent, view), count=1)
        for field, attr in (("width", "cols"), ("height", "rows")):
            n = getattr(view, attr, None) or facts.get(field)
            record[field] = n if type(n) is int and 0 < n < 65536 else None
        _queue(record)
    except Exception:
        pass


# Only shipped names can appear here. Check again when reading the report.
_HEALTH = frozenset(("probe module listener handshake state commands help prepare shell host socket grant "
                     "upgrade initialize mismatch generate schema title columns rpc requests lock trajectory "
                     "stream poll database records sessions events screen picker").split())
_ABILITIES = frozenset("send ask model queue history sessions events screen".split())
_FIELDS = frozenset((
    "version v status waitingFor command.list model effort --remote --listen --no-daemon --version "
    "session turn engine requests queued echoes "
    "snapshot panes agents pane_id terminal_id agent_status agent type format source text read result event "
    "session.snapshot pane.read events.subscribe threads id name cwd archived thread_source first_user_message title "
    "user_version steps step_type step_payload requestedInteraction trajectorySummaries trajectoryId stepCount "
    "GetAllCascadeTrajectories GetCascadeTrajectory StreamAgentStateUpdates mainTrajectoryUpdate stepsUpdate "
    "userAgent initialize initialized thread/loaded/list thread/read thread/resume thread/unsubscribe "
    "thread/turns/list thread/queue/list thread/queue/add thread/queue/delete thread/settings/update turn/start turn/steer turn/interrupt "
    "thread/status/changed thread/name/updated thread/queue/changed thread/closed thread/reverted thread/deleted "
    "thread/archived thread/started turn/started turn/completed item/started item/completed item/fileChange/patchUpdated "
    "serverRequest/resolved item/commandExecution/requestApproval item/fileChange/requestApproval "
    "item/permissions/requestApproval item/tool/requestUserInput mcpServer/elicitation/request applyPatchApproval "
    "execCommandApproval request_user_input_async").split())


def release(value):
    return _versions({"cli": value}).get("cli", "unknown")


def _facts(program, version, ability, stage, names):
    if program not in ("claude", "codex", "agy", "herdr") or ability not in _ABILITIES or stage not in _HEALTH:
        return
    if not isinstance(names, (tuple, list)):
        return
    return dict(program=program, version=release(version), ability=ability, stage=stage,
                names=sorted({s for s in names if type(s) is str and s in _FIELDS})[:48])


def health(program, version, ability, stage, names=()):
    try:
        if facts := _facts(program, version, ability, stage, names):
            _queue(dict(time=datetime.fromtimestamp(time.time()).astimezone().isoformat(timespec="milliseconds"),
                        kind="health", count=1, **facts))
    except Exception:
        pass


def report(folder):
    from statistics import median

    groups = {}
    changes = {}
    now = time.time()
    fd = os.open(folder, files.FOLDER)
    try:
        for name in _NAMES + _PHONE:
            try:
                file = _open(fd, name, read=True)
            except OSError:
                continue
            with file:
                lines = file.read(_LIMIT * _ROWS).splitlines(keepends=True)
            for line in lines[:_ROWS]:
                if len(line) > _LIMIT or not line.endswith(b"\n"):
                    continue
                try:
                    row = json.loads(line)
                    if name in _PHONE:
                        row = _phone_note(row, now)
                        if not row:
                            continue
                        day = datetime.fromtimestamp(row["at"] / 1000).date()
                        n, ms = row.get("n", 1), row["ms"]
                    else:
                        when = datetime.fromisoformat(row["time"])
                        if when.timestamp() < now - _WEEK:
                            continue
                        day = when.astimezone().date()
                        if row["kind"] == "health":
                            facts = _facts(row["program"], row["version"], row["ability"], row["stage"], row["names"])
                            if facts and type(row["count"]) is int and 1 <= row["count"] <= 999999999:
                                key = day, *list(facts.values())[:-1], ",".join(facts["names"]) or "-"
                                changes[key] = changes.get(key, 0) + row["count"]
                            continue
                        if row["kind"] not in _KINDS or row["stage"] not in _STAGES | {"unknown"}:
                            continue
                        n, ms = row["count"], round(row["waited"] * 1000)
                        if type(n) is not int or not 1 <= n <= 999999999 or not 0 <= ms <= 86400000:
                            continue
                    key = day, "phone" if name in _PHONE else "mac", row["kind"], row["stage"]
                    groups.setdefault(key, []).append((n, ms))
                except (KeyError, TypeError, ValueError, OverflowError, RecursionError, OSError):
                    continue
    finally:
        os.close(fd)
    print("day        from  kind      stage            count median_ms longest_ms")
    for (day, source, kind, stage), values in sorted(groups.items()):
        times = [ms for _, ms in values]
        count = sum(n for n, _ in values)
        print(f"{day} {source:5} {kind:9} {stage:16} {count:5} {median(times):9g} {max(times):10}")
    if changes:
        print("day        program version ability stage changed count")
        for key, count in sorted(changes.items()):
            print(*key, count)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: trouble.py <trouble folder>")
    try:
        report(sys.argv[1])
    except OSError:
        raise SystemExit("Cannot read the trouble folder.")
