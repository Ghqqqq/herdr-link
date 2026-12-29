"""Small local record of uncertain actions and unavailable backends."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import time
import unicodedata

import files
from wire import AGENTS, MESSAGES, encode


_WORDS = frozenset(("mode on off esc enter to interrupt for shortcuts agents agent shell shells tasks task "
                    "manage plan auto accept edits bypass permissions tokens shift tab cycle").split())
_MARKERS = {"claude": "❯", "codex": "›", "agy": ">"}
_STAGES = frozenset(("reserve prepare bind provider guard editor paste enter submit write dispatch confirm "
                     "persist finish start answer stop send backend").split())
_NAMES = ("current.jsonl", "previous.jsonl", "oldest.jsonl")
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


def _open(folder, name, create=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags | (os.O_CREAT if create else 0), 0o600, dir_fd=folder)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise PermissionError()
        if stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        return os.fdopen(fd, "r+b")
    except Exception:
        os.close(fd)
        raise


def _recent(file, cutoff):
    lines = file.read(_LIMIT * _ROWS + 1).splitlines(keepends=True)
    recent = []
    for line in lines[-_ROWS:]:
        if not line.endswith(b"\n") or len(line) > _LIMIT:
            continue
        try:
            if datetime.fromisoformat(json.loads(line)["time"]).timestamp() >= cutoff:
                recent.append(line)
        except (ValueError, KeyError, TypeError, OverflowError):
            pass
    if recent != lines:
        file.seek(0)
        file.writelines(recent)
        file.truncate()
    return recent


def _write(folder, record):
    cutoff = time.time() - 7 * 86400
    # Compare what fits on disk, leaving room for a larger count.
    if record:
        while len(encode(record)) > _LIMIT - 16:
            record["screen"] = [row[:len(row)//2] for row in record["screen"]]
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
        for old, new in reversed(list(zip(_NAMES, _NAMES[1:]))):
            try:
                os.replace(old, new, src_dir_fd=folder, dst_dir_fd=folder)
            except FileNotFoundError:
                pass
        with _open(folder, _NAMES[0], create=True) as file:
            file.write(encode(record) + b"\n")


def _save(root, record):
    try:
        with files.folder(root, create=bool(record)) as parent:
            with files.directory(parent, "trouble", create=bool(record)) as (folder, _):
                info = os.fstat(folder)
                if info.st_uid != os.getuid():
                    return
                if stat.S_IMODE(info.st_mode) != 0o700:
                    os.fchmod(folder, 0o700)
                _write(folder, record)
    except Exception:
        pass
    finally:
        _slots.release()


def _queue(record):
    if not root or not _slots.acquire(blocking=False):
        return
    try:
        _writer.submit(_save, root, record)
    except Exception:
        _slots.release()


def start(folder):
    """The folder of the worker's state."""
    global root
    root = Path(folder)
    prune()


def prune():
    _queue(None)


def note(kind, status, code, stage, *, agent, link, waited, view=None, facts=None):
    """Best effort. Only the masked rows and fixed fields can enter the queue.
    waited is in seconds. Versions in facts are cli, module, protocol and bridge."""
    try:
        if kind not in ("send", "answer", "stop", "launch", "backend"):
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
