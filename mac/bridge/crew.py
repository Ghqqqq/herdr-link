"""Read-only, session-scoped projections of Fugato and Claude subagents."""
from collections import defaultdict, deque, OrderedDict
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field, replace
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shlex
import stat
import time

from feed import Roots
from feed.claude import queued_command
from feed._files import digest, valid_id
from feed._shared import Display, array, file_label, human, obj, string, timestamp


_ACTIVE = ("running", "waiting")
_QUIET = 2 * 3600 * 1000
_STATES = {"queued": "running", "running": "running", "waiting": "waiting",
           "needs_answer": "waiting", "needs_input": "waiting", "completed": "done",
           "done": "done", "blocked": "failed", "failed": "failed", "error": "failed",
           "interrupted": "stopped", "cancelled": "stopped", "canceled": "stopped",
           "stopped": "stopped"}
_VERDICTS = {"ACCEPT": "accepted", "ACCEPT_WITH_GLUE": "accepted",
             "REWORK": "rework", "REASSIGN": "reassigned"}
_DISPLAY = Display("")
_MB = 1024 * 1024
_RECHECK = 8_000  # ms, keeping 10 s background polls + latency under 20 s


# CLOCK_MONOTONIC on macOS and CLOCK_BOOTTIME on Linux include suspend time.
def _elapsed():
    return time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)) // 1_000_000


# CLOCK_UPTIME_RAW on macOS and CLOCK_MONOTONIC on Linux pause during sleep.
def _awake():
    clock = getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC if hasattr(time, "CLOCK_BOOTTIME") else None)
    return time.clock_gettime_ns(clock) // 1_000_000 if clock is not None else _elapsed()


class _Unparsed(Exception):
    pass


_RETRY = object()


class _Clock:
    """Convert each recorded deadline once. Calendar corrections cannot move it."""
    def __init__(self):
        self.now = self.awake = self.offset = None
        self.grace = 0

    def tick(self):
        now, awake = _elapsed(), _awake()
        if self.now is not None and (now - self.now) - (awake - self.awake) > 10000:
            self.grace = now + 5000
        self.now, self.awake = now, awake
        # Two clocks in whole milliseconds: their difference can be one off
        # either way, and every question would seem to have changed.
        offset = time.time_ns() // 1_000_000 - now
        if self.offset is None or abs(offset - self.offset) > 5:
            self.offset = offset


def _number(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _ms(value):
    return _number(timestamp({"timestamp": value})) or 0


def _text(value, limit=600):
    # Never fall back to stringifying a record, a tool result or a report envelope.
    text = _DISPLAY.clean(value, user=True).strip()
    if (not human(text) or text.startswith(("{", "[{", "```json"))
            or re.search(r'"(?:developerInstructions|rawOutput|key_findings|keyFindings|prompt|status)"\s*:', text)):
        return ""
    return text[:limit].encode("utf-8", "replace").decode()


def _line(value, limit):
    return " ".join(_text(value, limit).splitlines())[:limit]


# Only recognize simple shell prefixes. Keep the spelling and quotes of the
# command itself, and never expand variables or execute any part of a record.
_WORD = r"""(?:[^\s'"\\;&|<>()`]|'[^']*'|"(?:[^"\\]|\\.)*"|\\.)+"""
_CD = re.compile(rf"cd\s+(?:--\s+)?{_WORD}\s*&&\s*")
_ENV = re.compile(r"(?:/usr/bin/)?env\s+(?:(?:-i|--ignore-environment|-u\s+\w+|--)\s+)*")
_ASSIGN = re.compile(rf"""(?:export\s+)?(?:[A-Za-z_]\w*=(?:{_WORD})?|'[A-Za-z_]\w*=[^']*'|"[A-Za-z_]\w*=[^"]*")"""
                     r"(?=\s|;|&&|$)\s*(?:(?:;|&&)\s*)?")
_SHELL = re.compile(r"""['"]?(?:/[^\s'"]*/)?(?:zsh|bash|sh)['"]?\s+(?:-l\s+)?-[il]*c\s+""")


def _command(value):
    rest = string(value).strip()
    if not rest:
        return ""
    prefix = ""
    for _ in range(8):
        if match := _ENV.match(rest):
            rest = rest[match.end():]
        if match := _ASSIGN.match(rest):
            rest = rest[match.end():]
        elif match := _CD.match(rest):
            prefix += match[0]
            rest = rest[match.end():]
        elif match := _SHELL.match(rest):
            rest = rest[match.end():]
            if rest.startswith(("'", '"')):
                # Fugato clips long excerpts before the closing shell quote.
                try:
                    parts = shlex.split(rest + (rest[0] if rest.endswith("…") else ""))
                except ValueError:
                    return "Bash"
                if len(parts) != 1:
                    return "Bash"
                rest = parts[0].strip()
        else:
            break
    command = prefix + rest
    if not rest or re.search(r"""(?:^|[\s;'"|&])(?:[A-Za-z_]\w*=|--(?:prompt|token|password)\b|DUET:)""", command):
        return "Bash"
    return _text(command)


def _label(kind, text):
    if kind == "command":
        rest = text
        while match := _CD.match(rest):
            rest = rest[match.end():]
        word = re.match(_WORD, rest)
        if word and text != "Bash":
            try:
                program = shlex.split(word[0])[0]
            except (ValueError, IndexError):
                return "Bash"
            if program and not program.startswith(("$", "#", "-")):
                return "运行 " + _line(file_label(program, 48), 48)
        return "Bash"
    if kind == "edit":
        return "修改 " + _line(file_label(text, 60), 60)
    if kind == "message":
        # Keep the sentence's punctuation, including a period after a filename.
        text = re.split(r"(?<=[。！？])|(?<=[.!?])(?=\s)|[\r\n]", text, maxsplit=1)[0]
    return _line(text, 160)


def _movement(info, at, queued=False):
    if queued:
        info["activity"] = "排队中"
        info.pop("activityAt", None)
        info.pop("movedAt", None)
    elif at:
        info["movedAt"] = at // 1000


def _asking(q):
    details = {}
    if at := _ms(q.get("askedAt") or q.get("createdAt")):
        details["at"] = at
    if expires := _ms(q.get("expiresAt")):
        details["expiresAt"] = expires
    if q.get("options"):
        from crew_live_events import question
        if options := question(q).get("options"):
            details["options"] = [label[:120] for label in options[:8]]
    return details


def _decode(data):
    try:
        return obj(json.loads(data))
    except (ValueError, RecursionError, OverflowError):
        return {}


def _json(path, decode=None):
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > 32 * _MB:
            return {}
        data = stream.read(size)
    return (decode or _decode)(data)


def _stamp(path, directory=False, *, parent=None, absent=None):
    try:
        s = path.lstat() if parent is None else os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        matches = stat.S_ISDIR if directory else stat.S_ISREG
        if matches(s.st_mode):
            return s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    except FileNotFoundError:
        if absent is not None:
            absent.add(path)
    except OSError:
        pass


def _dirs(path):
    with os.scandir(path) as entries:
        return {path / e.name for e in entries if e.is_dir(follow_symlinks=False)}


class _Cache:
    """Keep only projections. A replacement can have the same size and mtime."""
    def __init__(self):
        self.entries = {}
        self.revision = 0

    def read(self, path, load, directory=False):
        return self.cached(path, _stamp(path, directory), load)

    def cached(self, path, stamp, load):
        if stamp is None:
            if self.entries.pop(path, None) is not None:
                self.revision += 1
            return None
        old = self.entries.get(path)
        if old and old[0] == stamp:
            return old[1]
        try:
            value = load(path)
        except (OSError, ValueError, RecursionError, OverflowError):
            return None
        self.revision += 1
        self.entries[path] = stamp, value
        return value

    def dirs(self, path):
        return self.read(path, _dirs, True) or set()


class _Files:
    """One poll (or detail request). Walk only validated paths below the data root.

    Keep directory handles for this poll so neither a symlink nor a concurrent
    directory replacement can redirect a read between stat and open.
    """
    def __init__(self, root, stack, cache=None):
        self.root, self.stack, self.cache = root, stack, cache
        self.dirs = {}
        self.used = set()

    @contextmanager
    def scoped(self):
        # Borrow the validated ancestors, release this branch before the next.
        with ExitStack() as stack:
            branch = _Files(self.root, stack, self.cache)
            branch.dirs.update(self.dirs)
            branch.used = self.used
            yield branch

    def _dir(self, path):
        if path not in self.dirs:
            if path == self.root:
                name, parent = path, None
            else:
                name, parent = path.name, self._dir(path.parent)
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            self.stack.callback(os.close, fd)
            self.dirs[path] = fd
        return self.dirs[path]

    def stamp(self, path, directory=False):
        try:
            return _stamp(path, directory, parent=self._dir(path.parent))
        except OSError:
            return None

    def open(self, path, limit=32 * _MB):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
        fd = os.open(path.name, flags, dir_fd=self._dir(path.parent))
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or (limit is not None and st.st_size > limit):
                raise OSError("Not a regular file within the size limit")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise

    def json(self, path, limit=32 * _MB, *, strict=False):
        with self.open(path, limit) as stream:
            data = stream.read(min(limit, os.fstat(stream.fileno()).st_size))
        if strict:
            try:
                return obj(json.loads(data))
            except (ValueError, RecursionError, OverflowError):
                raise _Unparsed() from None
        return _decode(data)

    def read(self, path, load, directory=False):
        self.used.add(path)
        return self.cache.cached(path, self.stamp(path, directory), load)

    def jobs(self, path):
        def listing(p):
            return {p / name for name in os.listdir(self._dir(p))
                    if name.endswith(".json") and valid_id(name[:-5])}
        return self.read(path, listing, True) or set()


def _paths(values, display):
    paths = {}
    for value in values:
        path = _text(display.path(obj(value).get("path", value)), 1024)
        if path and not path.endswith("…"):
            paths[os.path.normpath(path)] = None
            if len(paths) == 200:
                break
    return list(paths)


def _completed_edit(item):
    return (item.get("lifecycle", "completed") == "completed"
            and item.get("status") in (None, "completed", "success", "applied"))


def _edits(job):
    # These are this round's own file-change events, including the compact
    # patch summaries that can survive eviction from the activity window.
    for source in ("activity", "completedItems"):
        for raw in array(job.get(source)):
            item = obj(raw)
            if item.get("type") not in ("fileChange", "patch", "apply_patch"):
                continue
            if not _completed_edit(item):
                continue
            yield item.get("path")
            yield from array(item.get("paths"))
            for key in ("changes", "patches"):
                for change in array(item.get(key)):
                    yield obj(change).get("path")


def _command_id(event):
    return string(event.get("itemId") or event.get("callId") or event.get("id"))


def _observed_commands(events, recorded):
    """Pair starts and completions before counting, including an unfinished tail."""
    from crew_live_events import private
    pending, commands = defaultdict(deque), []
    for e in events:
        if e.get("type") not in ("command_start", "command", "commandExecution") or private(e):
            continue
        key = _command_id(e) or string(e.get("command"))
        if e["type"] == "command_start" or e.get("lifecycle") == "started":
            pending[key].append(len(commands))
        elif pending[key]:
            commands[pending[key].popleft()] = e
            continue
        commands.append(e)
    if not recorded:
        return commands or recorded
    # Captured executions can be longer than the activity window. Only join
    # extra calls when their ids prove that they have not been counted.
    ids = {_command_id(obj(c)) for c in recorded}
    if "" in ids:
        return recorded
    return [*recorded, *(e for e in commands if _command_id(e) and _command_id(e) not in ids)]


def _evidence(sources, events=(), *, commands=None, cumulative=False):
    from crew_live_events import clean, private
    sources = [s for s in sources if not private(s)]
    evidence = {}
    if commands is None:
        commands = next((s["commandExecutions"] for s in sources if isinstance(s.get("commandExecutions"), list)), None)
    commands = _observed_commands(events, commands)
    if commands is not None:
        total = failed = unresolved = 0
        for c in commands:
            if not isinstance(c, dict) or not c or private(c):
                continue
            total += 1
            code = c.get("exitCode", c.get("exit_code"))
            status = c.get("status")
            if status in ("failed", "error", "failure") or (type(code) is int and code != 0):
                failed += 1
            elif type(code) is not int and status not in ("ok", "success"):
                unresolved += 1
        evidence.update(commands=total, failedCommands=failed, unresolvedCommands=unresolved)
        if cumulative and total:
            evidence["cumulative"] = True
    for source in sources:
        structured = obj(source.get("structured")) or source
        if private(structured):
            continue
        claims = array(structured.get("verification")) or array(obj(source.get("checks")).get("ran"))
        if words := [text for v in claims[:32] if (text := clean(v, 600))]:
            evidence["verification"] = words
            break
    return evidence


def _reported(summary, files, evidence):
    # Older phones subtract these fields to announce passes. No command proves one.
    failed = evidence.get("failedCommands", 0)
    return dict(summary=summary, files=files, checks=failed, failedChecks=failed, **evidence)


def _report(result, display, evidence=None):
    structured = obj(result.get("structured")) or result
    summary = _text(structured.get("summary"), 65536)
    if not summary:
        return None
    files = _paths(array(result.get("touchedFiles", structured.get("files"))), display)
    return _reported(summary, files, _evidence([result]) if evidence is None else evidence)


def _job_evidence(raw, sources):
    return _evidence([*sources, raw], map(obj, array(raw.get("activity"))[-500:]))


@dataclass(slots=True)
class _Outcome:
    summary: str
    tokens: int | None
    question: str

    def with_fallback(self, other):
        return _Outcome(self.summary or other.summary,
                        self.tokens if self.tokens is not None else other.tokens,
                        self.question or other.question)


def _outcome(result):
    structured = obj(result.get("structured")) or result
    return _Outcome(_text(structured.get("summary"), 300), _number(obj(result.get("usage")).get("totalTokens")),
                    _text(structured.get("question"), 500))


def _result(path, read=_json):
    result = read(path)
    job_id = path.name.removesuffix(".result.json")
    if result and result.get("jobId", job_id) == job_id:
        return result.get("sessionId"), _outcome(result)


def _detail_round(job, display, files=None, on_stale=None, now=0):
    # The job may have been replaced or adopted since the last poll. Recheck
    # ownership before loading a report or evaluating any of the activity.
    path = job.path
    stamp, read = (files.stamp, files.json) if files else (_stamp, _json)
    if path is None or not stamp(path):
        if path and on_stale:
            on_stale(path)
        return [], None
    raw = read(path)
    if raw.get("sessionId") != job.sid or raw.get("id") != job.id:
        if on_stale:
            on_stale(path)
        return [], None
    req = obj(raw.get("request"))
    sources = [obj(raw.get("result")), obj(raw.get("report"))]
    sidecar = path.with_suffix(".result.json")
    if stamp(sidecar):
        data = read(sidecar)
        if data.get("sessionId", job.sid) == job.sid and data.get("jobId", job.id) == job.id:
            sources.insert(0, data)
    evidence = _job_evidence(raw, sources)
    report = next((r for source in sources if source and (r := _report(source, display, evidence))), None)
    if report:
        if any(source.get("sandbox") == "read-only" for source in [req, raw, *sources]):
            paths = []
        elif any(source.get("changedFilesShared") for source in [raw, *sources]):
            paths = _paths(_edits(raw), display)
        else:
            paths = report["files"] or _paths(_edits(raw), display)
        workspace = display.path(raw.get("workspaceRoot") or req.get("cwd"))
        root = workspace.rstrip("/") + "/" if workspace else ""
        report["files"] = list(dict.fromkeys(p.removeprefix(root) for p in paths))
    expired = job.expires is not None and job.expires <= now
    return _activity(raw, job.info["roundAt"], expired), report


def _event(e):
    kind = string(e.get("type"))
    if kind in ("agentMessage", "message"):
        return "message", _text(e.get("body") or e.get("text"))
    if kind in ("commandExecution", "command"):
        return "command", _command(e.get("command") or e.get("text"))
    if kind in ("fileChange", "edit"):
        paths = array(e.get("paths"))
        return "edit", _text(e.get("path") or (paths and paths[0]) or e.get("text"))
    if kind in ("mcpToolCall", "dynamicToolCall", "tool", "webSearch", "collabAgentToolCall"):
        return "tool", _text(e.get("tool") or e.get("name") or e.get("text"))
    if kind in ("question", "answer"):
        return kind, _text(e.get("text"))
    return "", ""


def _activity(job, start, expired=False):
    log = []
    # The same exchange can be in activity, history and a lingering pending
    # record. Keep ids local to this round and never join by wording.
    current = obj(job.get("pendingQuestion") or job.get("question"))
    questions = [*map(obj, array(job.get("questionHistory"))), current]
    aliases = {q["callId"]: _question_id(q) for q in questions if string(q.get("callId"))}
    posted = {}

    def add(kind, text, at, ident=""):
        key = kind, aliases.get(ident, ident)
        if ident and key in posted:
            return posted[key]
        row = dict(at=at, kind=kind, text=text)
        log.append(row)
        if ident:
            posted[key] = row
        return row

    # Match starts and completions before clipping to the phone's log window.
    pending = defaultdict(deque)
    for raw in array(job.get("activity"))[-500:]:
        e = obj(raw)
        kind, text = _event(e)
        if not text:
            continue
        if kind in ("command", "tool"):
            key = kind, string(e.get("callId")) or text
            if e.get("lifecycle") == "started":
                pending[key].append(len(log))
            elif e.get("lifecycle") == "completed" and pending[key]:
                log[pending[key].popleft()] = None
        ident = string(e.get("questionId") or e.get("callId") or e.get("id")) if kind in ("question", "answer") else ""
        add(kind, text, _ms(e.get("at") or e.get("ts")) or start, ident)
    for q in questions:
        if not q:
            continue
        ident = _question_id(q)
        fallback = _ms(q.get("createdAt")) or _ms(job.get("updatedAt")) or start
        row = posted.get(("question", ident))
        if text := _text(q.get("text") or q.get("question")):
            row = add("question", text, _ms(q.get("askedAt")) or fallback, ident)
            row["text"] = text  # activity can contain only an excerpt
        if text := _text(q.get("answer")):
            add("answer", text, _ms(q.get("answeredAt")) or fallback, ident)
        if row:
            if _answered(q):
                row["resolution"] = "answered"
            elif (q is current and expired) or _expired(q):
                row.setdefault("resolution", "expired")
    for (kind, ident), row in posted.items():
        if kind == "question" and ("answer", ident) in posted:
            row["resolution"] = "answered"
    log = [entry for entry in log if entry]
    log.sort(key=lambda item: item["at"])
    return log[-120:]


def _gone(pid):
    if not pid or pid >= 2**31:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass  # Permission denied isn't evidence of exit.
    return False


def _question_id(q):
    return string(q.get("id") or q.get("questionId") or q.get("callId"))


def _expired(q, history=()):
    if q.get("resolution") in ("expired", "timeout", "timed_out"):
        return True
    if key := _question_id(q):
        asked = _ms(q.get("askedAt") or q.get("createdAt"))
        return any(_question_id(item) == key and _expired(item)
                   and _ms(item.get("askedAt") or item.get("createdAt")) >= asked for item in map(obj, history))
    return False


def _answered(q, history=(), activity=()):
    if q.get("answer") is not None or q.get("answeredAt") or q.get("resolution") == "answered":
        return True
    key = _question_id(q)
    if key:
        asked = _ms(q.get("askedAt") or q.get("createdAt"))
        for event in map(obj, activity):
            if event.get("type") == "answer" and _ms(event.get("at") or event.get("ts")) >= asked:
                ident = string(event.get("questionId") or event.get("callId") or event.get("id"))
                if ident and ident in (key, q.get("callId")):
                    return True
        return any(_question_id(item) == key and _answered(item)
                   and (not asked or _ms(item.get("answeredAt")) >= asked) for item in map(obj, history))
    return False


@dataclass(slots=True)
class _Job:
    id: str
    sid: str
    path: Path | None
    previous: str
    thread: str
    run: str
    info: dict
    outcome: _Outcome
    pid: int | None
    lease_at: int | None
    lease: int | None
    expires: int | None
    stopped: bool = False
    round: int = 1
    root: Path | None = None
    question_id: str = ""
    last: int = 0
    quiet: int | None = None

    def view(self, clock):
        info = self.info.copy()
        if info["state"] in _ACTIVE:
            if self.pid and self.lease is not None and clock.now >= max(clock.grace, self.lease):
                self.stopped = self.stopped or _gone(self.pid)
            if self.quiet is not None and clock.now >= max(self.quiet, clock.grace):
                self.stopped = True
            if self.stopped:
                info["state"] = "stopped"
            elif self.expires is not None and clock.now >= self.expires:
                info["state"] = "running"
            elif info["state"] == "waiting" and self.outcome.question:
                info.setdefault("question", self.outcome.question)
        if info["state"] != "waiting":
            info.pop("question", None)
            info.pop("asking", None)
        if info["state"] not in _ACTIVE:
            info.pop("activity", None)
            info.pop("activityAt", None)
        return info


def _job(path, offset, previous, files=None, *, decode=None, strict=False):
    job = files.json(path, strict=strict) if files else _json(path, decode)
    sid = job.get("sessionId")
    status = string(job.get("status"))
    state = _STATES.get(status)
    if not state or not valid_id(sid) or job.get("id") != path.stem:
        return None
    req, res, report = (obj(job.get(k)) for k in ("request", "result", "report"))
    ended = _ms(job.get("completedAt") or job.get("endedAt") or job.get("finishedAt"))
    if ended and state in _ACTIVE and status != "needs_input":
        # Some older records keep the launch status after completion.
        final = string(report.get("status") or res.get("workerStatus"))
        status, state = final, _STATES.get(final, "done")
        if state in _ACTIVE and status != "needs_input":
            state = "done"
    started = _ms(job.get("startedAt"))
    created = _ms(job.get("createdAt")) or started
    if not created:
        return None
    provider = req.get("backend") or job.get("backend") or res.get("backend") or report.get("backend")
    if provider and provider not in ("antigravity", "gemini", "codex"):
        return None
    model = _line(res.get("model") or job.get("selectedModel") or req.get("model"), 100)
    gemini = provider in ("antigravity", "gemini") or (not provider and
             ("gemini" in string(req.get("agentType")).lower() or model.lower().startswith("gemini")))
    backend = "gemini" if gemini else "codex"
    tier = req.get("serviceTier") or res.get("serviceTier") or report.get("serviceTier")
    speed = "fast" if tier == "priority" else "ultrafast" if tier == "ultrafast" else "normal"
    # job.summary initially contains a prompt excerpt and later raw output.
    info = dict(name=_line(job.get("agentName"), 120), backend=backend,
                task=_line(job.get("description") or job.get("title"), 120),
                state=state, startedAt=created, roundAt=started or created, speed=speed)
    if model:
        info["model"] = model
    if effort := _line(res.get("effort") or job.get("selectedEffort") or req.get("effort"), 40):
        info["effort"] = effort
    if (tools := _number(obj(job.get("activityTotals")).get("toolUses"))) is not None:
        info["tools"] = tools
    updated = _ms(job.get("updatedAt")) or info["roundAt"]
    expires, q = 0, {}
    last = max(updated, info["roundAt"])
    if state in _ACTIVE:
        pending = job.get("pendingQuestion") or job.get("question")
        q = obj(pending)
        history = array(job.get("questionHistory"))[-100:]
        question = _text(q.get("text") or q.get("question") or pending, 500)
        question_at = max(_ms(q.get("askedAt") or q.get("createdAt")), _ms(q.get("answeredAt")))
        last = max(last, question_at)
        if status == "needs_input":
            pass  # the final report supersedes any in-turn prompt
        elif _answered(q, history, array(job.get("activity"))[-500:]) or _expired(q, history):
            info["state"] = "running"
        elif question or job.get("phase") == "needs_answer" or state == "waiting":
            info["state"] = "waiting"
            expires = _ms(q.get("expiresAt"))
            if question:
                info["question"] = question
            if details := _asking(q):
                info["asking"] = details
        item = obj(job.get("currentItem"))
        kind, text = _event(item)
        item_at = _ms(item.get("at") or item.get("ts"))
        at = item_at or updated
        recent = obj(next(reversed(array(job.get("activity"))), None))
        recent_at = _ms(recent.get("at") or recent.get("ts"))
        last = max(last, at, recent_at)
        # updatedAt can be just a lease renewal, even mid-command.
        moved = max(recent_at, item_at, question_at)
        if history:
            previous_question = obj(history[-1])
            moved = max(moved, _ms(previous_question.get("answeredAt")), _ms(previous_question.get("askedAt")))
        # currentItem often has only a generic summary such as "shell command".
        # The corresponding activity event has the program or filename.
        if not text:
            for raw in reversed(array(job.get("activity"))):
                event = obj(raw)
                last_kind, last_text = _event(event)
                if last_text:
                    if not kind or kind == last_kind:
                        kind, text, at = last_kind, last_text, _ms(event.get("at")) or info["roundAt"]
                    break
        if not text and kind == "tool":
            text = _line(item.get("summary"), 100).removeprefix("tool ") or string(item.get("type"))
        if not text and kind in ("command", "edit"):
            kind, text = "tool", "Bash" if kind == "command" else "Edit"
        if text and kind not in ("answer", "question"):
            info.update(activity=_label(kind, text), activityAt=at)
        _movement(info, moved, status == "queued")
    if ended:
        info["endedAt"] = ended
    lease = _ms(job.get("leaseExpiresAt"))
    duration = _number(job.get("leaseSec"))
    pid = _number(job.get("pid") or job.get("launcherPid"))
    if pid and pid >= 2**31:
        pid = None
    # Only the old scan estimates a default lease. A guess cannot revive
    # a lapsed v1 entry on the strength of a private record.
    if not lease and (duration or (not files and pid)):
        lease = updated + (duration or 180) * 1000
    outcome = _outcome(res)
    if report:
        outcome = outcome.with_fallback(_outcome(report))
    if outcome.tokens is None:
        outcome.tokens = _number(obj(job.get("usage")).get("totalTokens"))
    question_id = _question_id(q)
    quiet = None
    if not pid and status != "needs_input" and state in _ACTIVE:
        quiet = max(last + _QUIET, lease) - offset
        if previous and previous.sid == sid and previous.last == last and previous.lease_at == lease:
            quiet = previous.quiet if previous.quiet is not None else quiet
    # Progress writes can change the job stamp without renewing the lease.
    # Preserve its original deadline even if the system clock was reset.
    same = (previous is not None and previous.sid == sid and previous.pid == pid
            and previous.lease_at == lease)
    deadline = previous.lease if same and previous.lease is not None else lease - offset
    still_stopped = (same if pid else (previous is not None and previous.sid == sid
                     and not previous.pid and last <= previous.last and lease <= (previous.lease_at or 0)))
    return _Job(path.stem, sid, path, string(job.get("followUpOf")),
                string(job.get("threadId") or req.get("threadId")), string(job.get("runId")), info,
                outcome, pid, lease, deadline if status != "needs_input" else None,
                expires - offset if expires else None, still_stopped and previous.stopped and status != "needs_input",
                round=(_number(job.get("round")) or 0) if files else 1,
                question_id=question_id, last=last, quiet=quiet)


def _journal(path, files=None, details=None, *, decode=None):
    criteria, verdicts = set(), {}
    with (files.open(path) if files else path.open("rb")) as stream:
        first = (decode or _decode)(stream.readline(_MB))
        if (first.get("type") != "run_started" or not valid_id(first.get("sessionId"))
                or (files and first.get("runId", path.parent.name) != path.parent.name)):
            return None
        goal = _text(first.get("goal"), 8000)
        started = _ms(first.get("recordedAt") or first.get("startedAt"))
        if not goal or not started:
            return None
        run = dict(goal=goal, startedAt=started)
        criteria.update(v for v in array(first.get("criteria")) if isinstance(v, str))
        if details is not None:
            details.update(dict.fromkeys((v for v in array(first.get("criteria")) if isinstance(v, str)), "open"))
        for line in stream:
            row = _decode(line)
            kind = row.get("type")
            if kind in ("criteria", "criteria_withdrawn"):
                change = criteria.update if kind == "criteria" else criteria.difference_update
                change(v for v in array(row.get("criteria")) if isinstance(v, str))
                if details is not None:
                    for text in array(row.get("criteria")):
                        if isinstance(text, str):
                            if kind == "criteria":
                                details.setdefault(text, "open")
                            else:
                                details.pop(text, None)
            elif kind == "verdict":
                verdict = _VERDICTS.get(string(row.get("verdict")))
                if verdict and valid_id(row.get("jobId")):
                    # resolves closes an issue. It doesn't change the original
                    # worker's verdict or make the replacement a follow-up.
                    verdicts[row["jobId"]] = verdict
            elif kind == "run_closed" and row.get("judgment") in ("passed", "blocked", "abandoned"):
                run["closed"] = row["judgment"]
            if details is not None and string(row.get("criterion")) in details and row.get("state") in ("passed", "failed", "open"):
                details[row["criterion"]] = row["state"]
    run["criteria"] = len(criteria)
    return first["sessionId"], run, verdicts


def _job_files(path):
    jobs, results = set(), set()
    with os.scandir(path) as entries:
        for entry in entries:
            name = entry.name
            if name.endswith(".result.json"):
                if valid_id(name[:-12]):
                    results.add(path / name)
            elif name.endswith(".json") and valid_id(name[:-5]):
                jobs.add(path / name)
    return jobs, results


def _mode(path, sid, read=_json):
    row = read(path)
    mode = row.get("name") or row.get("mode")
    if row.get("sessionId", sid) == sid and mode in ("ultra", "pair", "duel", "roundtable"):
        return mode


_SESSION = re.compile(rb'"sessionId"\s*:\s*"([a-zA-Z0-9_-]{1,160})"')
_FINISHED = re.compile(rb'"status"\s*:\s*"(?:completed|done|blocked|failed|error|interrupted|cancelled|canceled|stopped)"')
_RUNNING = re.compile(rb'"status"\s*:\s*"(?:queued|running|waiting|needs_answer|needs_input)"')


def _session_ids(data, wanted):
    # Both the key and valid ids are ASCII. Account for JSON escapes before
    # ruling anyone out. A nested match is only a reason to check the owner.
    if b"\0" in data[:4]:
        data = data.decode(json.detect_encoding(data)).encode()
    if b"\\" in data and b"\\u00" in data:
        data = re.sub(rb"\\u00([0-7][0-9a-fA-F])", lambda m: bytes([int(m[1], 16)]), data)
    ids = set()
    for match in _SESSION.finditer(data):
        if match[1] in wanted:
            return {match[1]}
        if len(ids) <= 16:
            ids.add(match[1])
    return ids


class _Folder:
    """One workspace's lightweight projections, shared across session readers."""
    def __init__(self, directory):
        self.directory = directory
        self.cache = _Cache()
        self.paths = {}
        self.results = set()
        self.dirty_sidecars = set()
        self.unparsed = set()
        self.active = set()
        self.finished = []
        self.position = 0
        self.jobs = {}
        self.journals = {}
        self.sessions = set()
        self.foreign = {}

    def poll(self, sids, clock, read, forget, checks, changed=None):
        cache = self.cache
        before = cache.revision
        listing = cache.read(self.directory / "jobs", _job_files, True)
        files, results = listing if listing else (set(), set())
        inventory = before != cache.revision
        if inventory:
            for path in self.paths.keys() - files:
                forget(self, path)
                self.dirty_sidecars.discard(path)
                self.unparsed.discard(path)
                cache.entries.pop(path, None)
                cache.entries.pop(self.paths.pop(path), None)
                if (old := self.jobs.pop(path, None)) is not None and changed is not None:
                    changed.add(old.sid)
            added = files - self.paths.keys()
            for path in added:
                self.paths[path] = path.with_suffix(".result.json")
            for result_path in (results - self.results) | (self.results - results):
                job_path = result_path.with_name(result_path.name[:-12] + ".json")
                if job_path in self.paths:
                    self.dirty_sidecars.add(job_path)
            self.results = results
        if checks is not None:
            watch = self.active | checks
            for job_path in list(self.dirty_sidecars):
                job = self.jobs.get(job_path)
                if job is None:
                    self.dirty_sidecars.discard(job_path)
                elif job.sid in sids:
                    watch.add(job_path)
            if inventory:
                watch.intersection_update(files)
                watch.update(added)
        elif inventory or len(files) <= 60 or self.sessions - sids:
            watch = files
        else:
            # Standalone readers include the fresh check before reopening.
            watch = self.active | files.intersection(self.foreign) | (self.dirty_sidecars & files)
            for _ in range(min(len(self.finished), 8)):
                self.position %= len(self.finished)
                watch.add(self.finished[self.position])
                self.position += 1

        def project(path, decode):
            return _job(path, clock.offset, self.jobs.get(path), decode=decode)

        for path in watch:
            revision = cache.revision
            old_job = self.jobs.get(path)
            job = read(cache, path, project)
            if job is _RETRY:
                self.unparsed.add(path)
                self.active.add(path)
                continue
            self.unparsed.discard(path)
            if job is None:
                if self.jobs.pop(path, None) is not None and changed is not None:
                    changed.add(old_job.sid)
                self.dirty_sidecars.discard(path)
                continue
            if job.sid not in sids:
                sidecar = self.paths[path]
                if (old := cache.entries.get(sidecar)) and _stamp(sidecar) != old[0]:
                    self.dirty_sidecars.add(path)
                continue
            sidecar = self.paths[path]
            dirty = path in self.dirty_sidecars
            check = inventory or dirty or sidecar in cache.entries or sidecar in self.results or path not in self.jobs
            sidecar_stamp = _stamp(sidecar) if check else None
            result = cache.cached(sidecar, sidecar_stamp, _result) if check else None
            if check:
                if sidecar_stamp is not None and cache.entries.get(sidecar, (None,))[0] != sidecar_stamp:
                    self.dirty_sidecars.add(path)
                elif dirty:
                    self.dirty_sidecars.discard(path)
            if revision == cache.revision and path in self.jobs:
                continue
            if result and result[0] in (None, job.sid):
                job = replace(job, outcome=result[1].with_fallback(job.outcome))
            self.jobs[path] = job
            if changed is not None:
                changed.add(job.sid)
                if old_job and old_job.sid != job.sid:
                    changed.add(old_job.sid)
        runs = cache.dirs(self.directory / "runs")
        for path in self.journals.keys() - runs:
            cache.entries.pop(path / "journal.jsonl", None)
            self.foreign.pop(path / "journal.jsonl", None)
            if (old := self.journals.pop(path)) and changed is not None:
                changed.add(old[0])
        for path in runs:
            old = self.journals.get(path)
            row = read(cache, path / "journal.jsonl", lambda p, dec: _journal(p, decode=dec))
            if row is _RETRY:
                continue
            self.journals[path] = row
            if row != old and changed is not None:
                if old:
                    changed.add(old[0])
                if row:
                    changed.add(row[0])
        if before != cache.revision:
            self.active = {p for p in self.paths if p in self.unparsed or (
                           self.jobs[p].info["state"] in _ACTIVE if p in self.jobs
                           else p not in self.foreign or not self.foreign[p][2])}
            self.finished = [p for p in self.jobs if p not in self.active]
            self.sessions = {j.sid for j in self.jobs.values()}
            self.sessions.update(row[0] for row in self.journals.values() if row)


class _Discovery:
    """One inventory per data root. The bridge uses one dedicated crew thread."""
    def __init__(self, root):
        self.state = root / "state"
        self.cache = _Cache()
        self.folders = {}
        self.archive = OrderedDict()
        self.candidates = defaultdict(set)
        self.dirty = defaultdict(set)
        self.checked = None

    def touch(self, path):
        if path and path.parent.name == "jobs" and (folder := self.folders.get(path.parent.parent)):
            self.dirty[folder].add(path)

    def select(self, sid, clock, inventory):
        if inventory is None:
            self.scan({sid}, clock)
        elif self not in inventory.scanned:
            self.scan(inventory.sids, clock, True, inventory.changed)
            inventory.scanned.add(self)
        return tuple(self.folders[p] for p in sorted(p for p, f in self.folders.items() if sid in f.sessions))

    def scan(self, sids, clock, batched=False, changed=None):
        keys = {sid.encode() for sid in sids}

        def forget(folder, path):
            self.archive.pop((folder, path), None)
            old = folder.foreign.pop(path, None)
            if old and old[2]:
                for owner in old[1]:
                    self.candidates[owner].discard((folder, path))
                    if not self.candidates[owner]:
                        del self.candidates[owner]

        def read(cache, path, load):
            stamp = _stamp(path)
            if stamp is None:
                forget(folder, path)
                if cache.entries.pop(path, None) is not None:
                    cache.revision += 1
                return None
            old = cache.entries.get(path)
            if old and old[0] == stamp:
                return old[1]
            missed = folder.foreign.get(path)
            if missed and missed[0] == stamp and keys.isdisjoint(missed[1]):
                return None
            forget(folder, path)
            if path.suffix == ".json" and (old or missed):
                folder.active.add(path)  # retry even if this read fails

            def decode(data):
                ids = _session_ids(data, keys)
                if len(ids) > 16 or not keys.isdisjoint(ids):
                    row = _decode(data)
                    if string(row.get("sessionId")) in sids:
                        return row
                    if not row:
                        try:
                            json.loads(data)
                        except (ValueError, RecursionError, OverflowError):
                            raise _Unparsed() from None
                    owner = row.get("sessionId")
                    ids = {owner.encode()} if valid_id(owner) else set()
                elif path.suffix == ".json" and path in folder.jobs:
                    # A previously owned file cannot be confirmed foreign until it parses.
                    try:
                        row = obj(json.loads(data))
                    except (ValueError, RecursionError, OverflowError):
                        raise _Unparsed() from None
                    if string(row.get("sessionId")) in sids:
                        return row
                    owner = row.get("sessionId")
                    ids = {owner.encode()} if valid_id(owner) else set()
                # Only candidates and a stamp, retired with the path. A fixed
                # size LRU rereads the whole archive once it no longer fits.
                # Only defer complete unescaped terminal jobs. Torn, ambiguous
                # or active records and journals stay on the ordinary poll.
                trimmed = data.strip()
                done = (path.suffix == ".json" and trimmed.startswith(b"{") and trimmed.endswith(b"}")
                        and b"\0" not in data[:4] and b"\\u00" not in data
                        and bool(_FINISHED.search(data)) and not _RUNNING.search(data))
                folder.foreign[path] = stamp, tuple(ids), done
                if done:
                    self.archive[folder, path] = None
                    for owner in ids:
                        self.candidates[owner].add((folder, path))
                return {}

            try:
                result = load(path, decode)
            except _Unparsed:
                cache.entries.pop(path, None)
                return _RETRY
            except OSError:
                if not _stamp(path):
                    if cache.entries.pop(path, None) is not None:
                        cache.revision += 1
                    return None
                cache.entries.pop(path, None)
                return _RETRY
            except (ValueError, RecursionError, OverflowError):
                return None
            if path in folder.foreign:
                cache.entries.pop(path, None)
                cache.revision += 1
                return None
            cache.revision += 1
            cache.entries[path] = stamp, result
            if isinstance(result, _Job) and result.info["state"] not in _ACTIVE:
                self.archive[folder, path] = None
            return result

        revision = self.cache.revision
        dirs = self.cache.dirs(self.state)
        if self.cache.revision != revision:
            for path in self.folders.keys() - dirs:
                folder = self.folders.pop(path)
                if changed is not None:
                    changed.update(folder.sessions)
                self.dirty.pop(folder, None)
                for retired in folder.paths:
                    forget(folder, retired)
            for path in dirs - self.folders.keys() - {self.state / "run-sessions"}:
                self.folders[path] = _Folder(path)
        # One rotation per root, not per workspace or reader: at most 128
        # archived files per warm poll, and at most one complete pass in _RECHECK.
        checks = defaultdict(set)
        for folder, dirty in self.dirty.items():
            if folder.directory in self.folders:
                checks[folder].update(dirty)
        self.dirty.clear()
        if batched:
            for key in keys:
                for folder, path in self.candidates.get(key, ()):
                    checks[folder].add(path)
            if not self.archive:
                self.checked = clock.now
            else:
                due = self.checked is not None and clock.now - self.checked >= _RECHECK
                for _ in range(len(self.archive) if due else min(len(self.archive), 128)):
                    item = next(iter(self.archive))
                    folder, path = item
                    checks[folder].add(path)
                    self.archive.move_to_end(item)
                if due or self.checked is None:
                    self.checked = clock.now
        else:
            self.checked = clock.now
        for folder in self.folders.values():
            folder.poll(sids, clock, read, forget, checks[folder] if batched else None, changed)


_discovery = lru_cache(maxsize=4)(_Discovery)


def _state_path(state, value, *tail):
    """Require exactly state/<one workspace>/<tail>, without resolving links."""
    if not isinstance(value, str) or re.search(r"[\x00\ud800-\udfff]", value):
        return None
    path = Path(value)
    if not path.is_absolute() or str(path) != value or not path.is_relative_to(state):
        return None
    parts = path.relative_to(state).parts
    if len(parts) == 1 + len(tail) and parts[0] != ".." and parts[1:] == tail:
        return path


def _v1(row, sid):
    return _number(row.get("v")) == 1 and row.get("sessionId") == sid


def _private_end(record):
    # In a private job only a final needs_input leaves the deadline unset.
    return record.info["state"] not in _ACTIVE or record.lease is None


@dataclass(slots=True)
class _Entry:
    job: _Job
    directory: Path | None
    question_at: int | None
    previous_end: int | None
    quiet_stopped: tuple[int, int] | None = None
    queued: bool = False

    def project(self, clock, record):
        job = self.job
        info = job.info.copy()
        expires = job.expires
        outcome = job.outcome
        quiet, question_id = job.quiet, job.question_id
        if record:
            outcome = record.outcome
            for key in ("activity", "activityAt", "tools"):
                if key in record.info:
                    info[key] = record.info[key]
            if "movedAt" in record.info:
                info["movedAt"] = max(info.get("movedAt", 0), record.info["movedAt"])
            if question_id and record.question_id and question_id != record.question_id:
                outcome = replace(outcome, question="")
            elif info["state"] == "waiting" and "endedAt" not in info:
                if question_id and record.question_id == question_id and record.info["state"] == "running":
                    info["state"] = "running"
                if "question" in record.info:
                    info["question"] = record.info["question"]
                if "asking" in record.info:
                    info["asking"] = record.info["asking"] | info.get("asking", {})
                if expires is None:
                    expires = record.expires
            if quiet is not None:
                # Old writers can finish the private job without touching the index.
                if _private_end(record):
                    info["state"] = record.info["state"]
                    if "endedAt" in record.info:
                        info["endedAt"] = record.info["endedAt"]
                    quiet, expires = None, record.expires
                elif record.pid and not _gone(record.pid):
                    quiet = None
                else:
                    quiet = max(quiet, record.quiet or record.last + _QUIET - clock.offset)

        # Unlike a private lease, either signal is conclusive for v1. Latch
        # the loss until replacement, even if the OS recycles the pid.
        if info["state"] in _ACTIVE and not job.stopped:
            job.stopped = ((job.lease is not None and clock.now >= max(clock.grace, job.lease))
                           or bool(job.pid and _gone(job.pid)))
        if job.stopped:
            info["state"] = "stopped"
            # An older process can still finish the turn or renew the real
            # lease without publishing another entry. Only trust this job.
            if record:
                ended = _private_end(record)
                if not ended and not record.stopped:
                    record.stopped = (not record.pid or record.pid >= 2**31 or not record.lease_at
                                      or clock.now >= max(clock.grace, record.lease)
                                      or _gone(record.pid))
                if ended or not record.stopped:
                    info["state"] = record.info["state"]
                    expires = record.expires
                    question_id = record.question_id
                    if "question" in record.info:
                        info["question"] = record.info["question"]
                    else:
                        info.pop("question", None)
                    if "asking" in record.info:
                        info["asking"] = record.info["asking"]
                    else:
                        info.pop("asking", None)
                    if "endedAt" in record.info:
                        info["endedAt"] = record.info["endedAt"]
        stopped = False
        if quiet is not None and info["state"] in _ACTIVE:
            proof = max(job.last, record.last if record else 0), record.lease_at or 0 if record else 0
            if self.quiet_stopped is not None:
                if proof[0] > self.quiet_stopped[0] or proof[1] > self.quiet_stopped[1]:
                    self.quiet_stopped = None
                else:
                    stopped = True
            if self.quiet_stopped is None and clock.now >= max(quiet, clock.grace):
                self.quiet_stopped = proof
                stopped = True
        else:
            self.quiet_stopped = None
        if self.queued and info["state"] == "running":
            _movement(info, 0, queued=True)
        # Only the question and inactivity deadlines still need _Job.view.
        return replace(job, info=info, outcome=outcome, pid=None, stopped=stopped, expires=expires,
                       quiet=quiet, question_id=question_id)


def _entry(row, root, sid, ident, offset, previous, now):
    state, backend = row.get("state"), row.get("backend")
    created = _number(row.get("createdAt"))
    if (not _v1(row, sid) or row.get("jobId") != ident or created is None
            or state not in ("running", "waiting", "done", "failed", "stopped")
            or backend not in ("codex", "antigravity")):
        return None
    info = dict(name=_line(row.get("name"), 120), task=_line(row.get("title"), 120),
                backend="gemini" if backend == "antigravity" else backend, state=state,
                startedAt=created, roundAt=_number(row.get("startedAt")) or created,
                speed=row.get("speed") if row.get("speed") in ("fast", "ultrafast") else "normal")
    for key, limit in (("model", 100), ("effort", 40)):
        if value := _line(row.get(key), limit):
            info[key] = value
    if (ended := _number(row.get("endedAt"))) is not None and state != "running":
        info["endedAt"] = ended
    run = obj(row.get("run"))
    run_id = run["id"] if valid_id(run.get("id")) else ""
    directory = _state_path(root / "state", run.get("dir"), "runs", run_id) if run_id else None
    path = _state_path(root / "state", row.get("jobFile"), "jobs", ident + ".json")
    pid = _number(row.get("pid"))
    if pid and pid >= 2**31:
        pid = None
    lease_at = _number(row.get("expiresAt"))
    question = obj(row.get("question"))
    if state == "waiting" and (details := _asking(question)):
        info["asking"] = details
    if state == "waiting":
        _movement(info, _ms(question.get("askedAt")))
    question_at = _number(question.get("expiresAt"))
    question_id = _question_id(question)
    last = max(info["roundAt"], _ms(row.get("updatedAt")), _ms(question.get("askedAt")))
    quiet = last + _QUIET - offset if not pid and lease_at is None and state in _ACTIVE else None
    lease = lease_at - offset if lease_at is not None else None
    expires = question_at - offset if question_at is not None else None
    quiet_stopped = None
    if previous:
        if previous.job.lease_at == lease_at:
            lease = previous.job.lease
        if previous.question_at == question_at and previous.job.question_id == question_id:
            expires = previous.job.expires
        if quiet is not None:
            if previous.job.info["state"] != state or previous.job.stopped:
                # Seeing the transition is fresh evidence even if an old
                # writer left the previous timestamps in place.
                quiet = max(quiet, now + _QUIET)
            elif previous.job.last == last and previous.job.quiet is not None:
                quiet = previous.job.quiet
            if (previous.quiet_stopped is not None and previous.job.info["state"] == state
                    and last <= previous.quiet_stopped[0] and (lease_at or 0) <= previous.quiet_stopped[1]):
                quiet_stopped = previous.quiet_stopped
    if state == "waiting" and (row.get("status") == "needs_input" or
                               ("endedAt" in info and not question and lease is None)):
        expires = quiet = lease = pid = None
        question_id = ""
    job = _Job(ident, sid, path, row["followUpOf"] if valid_id(row.get("followUpOf")) else "",
               row["threadId"] if valid_id(row.get("threadId")) else "", run_id,
               info, _Outcome("", None, ""), pid, lease_at, lease, expires,
               round=_number(row.get("round")) or 1, root=root, question_id=question_id, last=last, quiet=quiet)
    return _Entry(job, directory, question_at, ended if state == "running" else None, quiet_stopped,
                  row.get("status") == "queued")


class _IndexFiles(_Files):
    """Validate the previous complete inventory, including absent results."""
    def __init__(self, root, stack, cache):
        super().__init__(root, stack, cache)
        self.samples = defaultdict(list)
        self.absent = set()
        self.folders = {}

    def stamp(self, path, directory=False):
        parent = path.parent
        try:
            fd = self._dir(parent)
            if parent not in self.folders:
                s = os.fstat(fd)
                self.folders[parent] = s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
            stamp = _stamp(path, directory, parent=fd, absent=self.absent)
        except OSError:
            stamp = None
        if path not in self.absent:
            self.samples[parent].append((path, directory, stamp))
        return stamp

    def checks(self, archived, live=()):
        # One directory stamp covers all absent sidecars in that directory.
        folders = {p.parent for p in self.absent}
        older = deque()
        if archived or live:
            for parent, checks in list(self.samples.items()):
                hot = []
                for check in checks:
                    if check[0] in live:
                        if parent in self.folders:
                            folders.add(parent)
                    elif check[0] in archived:
                        older.append((parent, check))
                        if parent in self.folders:
                            folders.add(parent)
                    else:
                        hot.append(check)
                if hot:
                    self.samples[parent] = hot
                else:
                    del self.samples[parent]
        seen = {(p, d) for checks in self.samples.values() for p, d, _ in checks}
        for folder in folders:
            if not (stamp := self.folders[folder]):
                return
            if (folder, True) not in seen:
                self.samples[folder.parent].append((folder, True, stamp))
                seen.add((folder, True))
        return self.samples, older

    def unchanged(self, samples):
        for parent, checks in samples.items():
            try:
                fd = self._dir(parent)
            except FileNotFoundError:
                if any(stamp for _, _, stamp in checks):
                    return False
                continue
            except OSError:
                return False
            for path, directory, stamp in checks:
                if _stamp(path, directory, parent=fd) != stamp:
                    return False
        return True


class _Fugato:
    live = False

    def __init__(self, root, sid):
        self.root, self.sid = root, sid
        self.discovery = _discovery(root)
        self.state = self.discovery.state
        self.cache = _Cache()
        self.crew = root / "crew"
        self.index = self.crew / sid
        self.index_cache = _Cache()
        self.version = None
        self.validated = None
        self.pending = []
        self.checked = 0
        self.seq = 0
        self.unparsed_index = set()
        self.unparsed_private = set()
        self._folders = ()

    def has_unparsed(self):
        return bool(self.unparsed_index or self.unparsed_private or any(f.unparsed for f in self._folders))

    def _scan(self, clock, inventory):
        if inventory is None and self.live:
            inventory = Crew.Inventory({self.sid})
        pointer = self.cache.read(self.state / "run-sessions" / (self.sid + ".json"), _json) or {}
        active = string(pointer.get("runId"))
        mode = self.cache.read(self.root / "ultra-codex" / (self.sid + ".json"),
                               lambda p: _mode(p, self.sid))
        return mode, active, self.discovery.select(self.sid, clock, inventory)

    def _previous(self, path):
        old = self.index_cache.entries.get(path)
        return old[1] if old else None

    def _project(self, files, clock, entry):
        path = entry.job.path
        record = None
        if path is not None:
            stamp = files.stamp(path)
            old = self.index_cache.entries.get(path)
            files.used.add(path)
            if stamp is None:
                if self.unparsed_private:
                    self.unparsed_private.discard(path)
                if self.index_cache.entries.pop(path, None) is not None:
                    self.index_cache.revision += 1
            elif old and old[0] == stamp:
                if self.unparsed_private:
                    self.unparsed_private.discard(path)
                record = old[1]
            else:
                prev = old[1] if old else None
                try:
                    record = _job(path, clock.offset, prev, files, strict=True)
                except _Unparsed:
                    self.index_cache.entries[path] = None, prev
                    self.unparsed_private.add(path)
                    record = prev if prev and prev.sid == self.sid else None
                except (OSError, ValueError, RecursionError, OverflowError):
                    if not files.stamp(path):
                        self.unparsed_private.discard(path)
                        if self.index_cache.entries.pop(path, None) is not None:
                            self.index_cache.revision += 1
                    else:
                        self.index_cache.entries[path] = None, prev
                        self.unparsed_private.add(path)
                        record = prev if prev and prev.sid == self.sid else None
                else:
                    self.unparsed_private.discard(path)
                    self.index_cache.revision += 1
                    self.index_cache.entries[path] = stamp, record
            if record and record.sid != self.sid:
                record = None
            if record and entry.job.info["state"] in _ACTIVE and _private_end(record) and (
                    record.info["backend"] != entry.job.info["backend"]
                    or record.thread and entry.job.thread and record.thread != entry.job.thread
                    or record.round and record.round < entry.job.round
                    or entry.previous_end and record.info.get("endedAt", 0) <= entry.previous_end
                    or record.info["roundAt"] < entry.job.info["roundAt"]):
                record = None
        job = entry.project(clock, record)
        if record:
            result = files.read(path.with_suffix(".result.json"), lambda p: _result(p, files.json))
            if result and result[0] in (None, self.sid):
                job.outcome = result[1].with_fallback(job.outcome)
        return job

    def _indexed(self, files, clock):
        self.unparsed_private.clear()
        unparsed_index = set()

        def entry(path):
            return _entry(files.json(path, 64 * 1024, strict=True), self.root, self.sid, path.stem,
                          clock.offset, self._previous(path), clock.now)

        def complete_index(path):
            row = files.json(path, 64 * 1024)
            return _v1(row, self.sid) and row.get("complete") is True

        entries = {}
        for path in files.jobs(self.index / "jobs"):
            stamp = files.stamp(path)
            prev = self._previous(path)
            old = self.index_cache.entries.get(path)
            files.used.add(path)
            if stamp is None:
                if self.index_cache.entries.pop(path, None) is not None:
                    self.index_cache.revision += 1
                item = None
            elif old and old[0] == stamp:
                item = old[1]
            else:
                try:
                    item = entry(path)
                except _Unparsed:
                    self.index_cache.entries[path] = None, prev
                    unparsed_index.add(path.stem)
                    item = prev
                except (OSError, ValueError, RecursionError, OverflowError):
                    if not files.stamp(path):
                        if self.index_cache.entries.pop(path, None) is not None:
                            self.index_cache.revision += 1
                        item = None
                    else:
                        self.index_cache.entries[path] = None, prev
                        unparsed_index.add(path.stem)
                        item = prev
                else:
                    self.index_cache.revision += 1
                    self.index_cache.entries[path] = stamp, item
            if item:
                entries[item.job.id] = item
        self.unparsed_index = unparsed_index
        complete = files.read(self.index / "session.json", complete_index)

        # Older Fugato versions can create new jobs after a complete index
        # was published. A stale marker for a deleted job doesn't count.
        def target(marker):
            value = files.json(marker).get("jobFile")
            return _state_path(self.state, value, "jobs", marker.name)

        for marker in files.jobs(self.root / "sessions" / self.sid) if complete else ():
            if marker.stem not in entries:
                path = files.read(marker, target)
                if path and files.stamp(path):
                    complete = False
                    break

        # A terminal v1 entry is authoritative. Live can collect its optional
        # totals later, but must watch both files from the very first poll.
        defer = complete and self.live and len(entries) > 60
        indexed, deferred = {}, set()
        self.pending = []
        for key, item in entries.items():
            path = item.job.path
            if (defer and item.job.info["state"] not in _ACTIVE and path
                    and path not in self.index_cache.entries):
                if files.stamp(path):
                    sidecar = path.with_suffix(".result.json")
                    files.stamp(sidecar)
                    deferred.update((path, sidecar))
                    self.pending.append(item)
                indexed[key] = item.job
            else:
                indexed[key] = self._project(files, clock, item)
        if not complete:
            return indexed, None

        pointer = files.read(self.state / "run-sessions" / (self.sid + ".json"), files.json) or {}
        active = string(pointer.get("runId"))
        mode = files.read(self.root / "ultra-codex" / (self.sid + ".json"),
                          lambda p: _mode(p, self.sid, files.json))
        directories = {e.directory for e in entries.values() if e.directory}
        workspace = _state_path(self.state, pointer.get("stateDir"))
        if workspace and valid_id(active):
            directories.add(workspace / "runs" / active)
        journals = {path: files.read(path / "journal.jsonl", lambda p: _journal(p, files))
                    for path in sorted(directories)}
        # A stopped projection of an active entry still needs liveness checks.
        # Never pin a failed read of an existing file.
        watching = [e for e in entries.values() if e.job.info["state"] in _ACTIVE]
        if (len(watching) < len(entries)
                and all(p in deferred or self.index_cache.entries.get(p, (None,))[0] == stamp
                        for checks in files.samples.values() for p, _, stamp in checks)):
            # Recheck the visible roster, recently changed, and all live jobs
            # every time. Directory changes catch atomic replacements. Rotate
            # 128 older files per poll, with one complete pass every _RECHECK.
            archived = set()
            if len(entries) > 512:
                finished = [j for j in indexed.values() if entries[j.id].job.info["state"] not in _ACTIVE]
                finished.sort(key=lambda j: -j.info.get("endedAt", j.info["roundAt"]))
                recent = sorted(finished, key=lambda j: -max(
                    (self.index_cache.entries.get(p, ((0, 0, 0, 0),))[0][3]
                     for p in (self.index / "jobs" / (j.id + ".json"), j.path) if p),
                    default=0))
                hot = {j.id for j in finished[:60]} | {j.id for j in recent[:60]}
                for job in finished:
                    if job.id not in hot:
                        archived.add(self.index / "jobs" / (job.id + ".json"))
                        if job.path:
                            if job.path not in self.index_cache.entries or self.index_cache.entries[job.path][1] is not None:
                                archived.add(job.path)
                            sidecar = job.path.with_suffix(".result.json")
                            if sidecar not in self.index_cache.entries or self.index_cache.entries[sidecar][1] is not None:
                                archived.add(sidecar)
            live = set()
            for item in watching:
                if item.job.path:
                    live.update((item.job.path, item.job.path.with_suffix(".result.json")))
            if checked := files.checks(archived, live):
                self.validated = checked, watching
                self.checked = clock.now
        return indexed, (mode, active, journals)

    def _reuse(self, files, clock):
        checks, watching = self.validated
        if not checks:
            return None
        samples, older = checks
        if not files.unchanged(samples):
            return None
        if older:
            batch = defaultdict(list)
            due = clock.now - self.checked >= _RECHECK
            for _ in range(len(older) if due else min(len(older), 128)):
                parent, check = older[0]
                batch[parent].append(check)
                older.rotate(-1)
            if not files.unchanged(batch):
                return None
            if due:
                self.checked = clock.now
        revision = self.index_cache.revision
        changed_job = False
        for item in watching:
            updated = self._project(files, clock, item)
            if updated != self.jobs[item.job.id]:
                self.jobs[item.job.id] = updated
                changed_job = True
        changed = changed_job or revision != self.index_cache.revision
        if changed:
            self.seq += 1
            self.version = (*self.version[:3], self.index_cache.revision, self.seq, ())
        return changed

    def poll(self, clock, inventory):
        indexed, complete = {}, None
        if _stamp(self.crew, True) and _stamp(self.index, True):
            with ExitStack() as stack:
                files = _IndexFiles(self.root, stack, self.index_cache)
                if self.validated:
                    reused = self._reuse(files, clock)
                    if reused is not None:
                        if not self.pending:
                            return reused
                        # Publish the total once, never a partial sum.
                        for _ in range(min(8, len(self.pending))):
                            entry = self.pending.pop()
                            self.jobs[entry.job.id] = self._project(files, clock, entry)
                        if not self.pending:
                            self.seq += 1
                            self.version = (*self.version[:3], self.index_cache.revision, self.seq, ())
                        return reused or not self.pending
                    self.validated = None
                    # A deferred file may have changed before entering the cache.
                    self.index_cache.revision += 1
                    files = _IndexFiles(self.root, stack, self.index_cache)
                indexed, complete = self._indexed(files, clock)
                for retired in self.index_cache.entries.keys() - files.used:
                    del self.index_cache.entries[retired]
        else:
            self.validated = None
            self.pending = []
            self.unparsed_index.clear()
            self.unparsed_private.clear()
            self.index_cache.entries.clear()
        if complete is None:
            mode, active, folders = self._scan(clock, inventory)
            journals = {}
            self._folders = folders
        else:
            mode, active, journals = complete
            folders = ()
            self._folders = ()
        version = (mode, active, complete is not None, self.index_cache.revision, indexed,
                   tuple((f, f.cache.revision) for f in folders))
        if version == self.version:
            return False
        self.version = version
        self.jobs, self.runs, self.verdicts = {}, [], {}
        for folder in folders:
            journals.update(folder.journals)
            self.jobs.update((job.id, job) for job in folder.jobs.values() if job.sid == self.sid)
        self.jobs.update(indexed)
        for path, row in journals.items():
            if row and row[0] == self.sid:
                _, run, decisions = row
                self.runs.append((path.name == active, run | ({"mode": mode} if mode else {}),
                                  self.root, path / "journal.jsonl"))
                self.verdicts.update(((path.name, job), v) for job, v in decisions.items())
        return True


def _metadata(path):
    row = _json(path)
    agent_type = string(row.get("agentType"))
    description = _line(row.get("description"), 120)
    name = _line(row.get("name"), 120)
    if agent_type and (name or description):
        return dict(fugato=agent_type.startswith("fugato:"), name=name, task=description,
                    model=_line(row.get("model"), 100), tool=string(row.get("toolUseId")),
                    finished=row.get("finished") is True, started=_ms(row.get("startedAt")))


def _tag(text, tag):
    match = re.search(fr"<{tag}>([^<]*)</{tag}>", text)
    return match[1].strip() if match else ""


def _parts(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [obj(part) for part in array(content)]


@dataclass
class _Transcript:
    """Read only appended JSONL rows. Never retain raw Claude messages."""
    sid: str
    agent: str = ""  # empty for the parent's notifications
    stamp: tuple | None = None
    offset: int = 0
    start: int = 0
    end: int = 0
    final: bool = False
    summary: str = ""
    last: int = 0
    activity: str = ""
    round: int = 1
    round_at: int = 0
    message_id: str = ""
    log: deque | None = None  # allocated only by detail()
    notices: dict = field(default_factory=lambda: defaultdict(list))
    capture: object = None
    tail: str = ""

    def _tail(self, stream):
        stream.seek(max(0, self.offset - 4096))
        return digest(stream.read(min(self.offset, 4096)))

    def refresh(self, path, notices=()):
        stamp = _stamp(path)
        if stamp == self.stamp:
            return
        if self.stamp and (not stamp or stamp[0] != self.stamp[0] or stamp[1] <= self.stamp[1]):
            self.__init__(self.sid, self.agent, capture=self.capture)
            if self.capture:
                self.capture.reset()
        if not stamp:
            return
        with path.open("rb", buffering=-1 if self.agent else 256 * 1024) as stream:
            if self.tail and self.tail != self._tail(stream):
                self.__init__(self.sid, self.agent, capture=self.capture)
                self.capture.reset()
                stream.seek(0)
            # Native transcripts include large API request blobs. Sample the
            # first timestamp and a bounded history on cold open.
            if self.agent and not self.offset and stamp[1] > 8 * _MB:
                first = _decode(stream.readline(_MB))
                self.start = _ms(first.get("timestamp"))
                stream.seek(stamp[1] - 8 * _MB)
                while (chunk := stream.readline(_MB)) and not chunk.endswith(b"\n"):
                    pass
            else:
                stream.seek(self.offset)
            while line := stream.readline(2 * _MB + 1):
                if not line.endswith(b"\n"):
                    if len(line) <= 2 * _MB:
                        break
                    while (chunk := stream.readline(_MB)) and not chunk.endswith(b"\n"):
                        pass
                    if not chunk:
                        break
                    self.offset = stream.tell()
                    continue
                self.offset = stream.tell() if self.agent else self.offset + len(line)
                if len(line) > 2 * _MB:
                    continue
                if self.agent:
                    if not self.capture and self.start and b'"assistant"' not in line[:1024]:
                        continue
                elif (b'"agentId"' not in line and (b"\\" not in line or b"\\u" not in line)
                      and (b"<" not in line or b"<task-notification>" not in line)):
                    continue
                row = _decode(line)
                if row.get("sessionId", self.sid) != self.sid:
                    continue
                at = _ms(row.get("timestamp"))
                if self.agent:
                    if row.get("agentId", self.agent) == self.agent:
                        self.start = self.start or at
                        if row.get("type") == "assistant":
                            self._assistant(obj(row.get("message")), at, notices)
                        if self.capture:
                            self.capture.claude(row, self, self.offset - len(line))
                elif row.get("type") in ("user", "queue-operation", "attachment") and not row.get("isSidechain"):
                    self._notification(row, at)
            if self.capture:
                self.tail = self._tail(stream)
        self.stamp = stamp

    def _notification(self, row, at):
        if row.get("type") == "attachment":
            mode, content, _ = queued_command(row)
            if mode != "task-notification":
                return
        else:
            result = obj(row.get("toolUseResult"))
            status = _STATES.get(string(result.get("status")))
            if valid_id(result.get("agentId")) and status and status not in _ACTIVE:
                self.notices[result["agentId"]].append((at, status))
            content = obj(row.get("message")).get("content", row.get("content"))
        for part in _parts(content):
            text = string(part.get("text")).strip()
            if (part.get("type") != "text" or not text.startswith("<task-notification>")
                    or not text.endswith("</task-notification>")):
                continue
            text = text.partition("<result>")[0]
            status = _STATES.get(_tag(text, "status"))
            if status and status not in _ACTIVE:
                for key in ("task-id", "tool-use-id"):
                    if ident := _tag(text, key):
                        self.notices[ident].append((at, status))

    def _assistant(self, msg, at, notices):
        final = msg.get("stop_reason") in ("end_turn", "stop_sequence")
        message_id = string(msg.get("id"))
        # One model response can be split across thinking and text records.
        # A new response after a terminal event begins exactly one new round.
        continued = self.final or any(t and self.last <= t < at for t, _ in notices)
        if (continued and at > self.last
                and not (message_id and message_id == self.message_id)):
            self.round += 1
            self.round_at = at
            self.activity = ""
        self.message_id = message_id
        self.last = at or self.last
        self.final = final
        self.end = at if final else 0
        self.summary = ""
        for part in _parts(msg.get("content")):
            if part.get("type") == "text":
                text = _text(part.get("text"), 65536 if self.log is not None else 300)
                kind = "report" if self.final else "message"
                if self.final and text:
                    self.summary = (self.summary + "\n" + text).strip()[:65536]
            elif part.get("type") == "tool_use":
                name, args = _text(part.get("name"), 100), obj(part.get("input"))
                kind, text = "tool", name
                if name == "Bash":
                    kind, text = "command", _command(args.get("command")) or name
                elif name in ("Read", "Edit", "Write", "MultiEdit"):
                    path = _text(args.get("file_path"))
                    if path and name == "Read":
                        text = "读取 " + file_label(path, 60)
                    elif path:
                        kind, text = "edit", path
            else:
                continue  # thinking, server responses, tool outputs
            if text:
                self.activity = _label(kind, text)
                if self.log is not None:
                    entry = dict(at=at, kind=kind, text=text[:600])
                    if kind == "report":
                        entry["round"] = self.round
                    self.log.append(entry)

    def worker(self, meta, notices, fallback):
        started = self.start or meta["started"] or fallback
        state = "done" if self.final or (meta["finished"] and self.round == 1) else "running"
        end = self.end
        if notices:
            at, status = max(notices)
            if at >= self.last:
                state, end = status, at
            elif not self.final:
                state = "running"
        info = dict(id=self.agent, name=meta["name"] or meta["task"], task=meta["task"],
                    backend="claude", state=state, startedAt=started, roundAt=self.round_at or started,
                    round=self.round)
        if meta["model"]:
            info["model"] = meta["model"]
        if end:
            info["endedAt"] = end
        if state == "running" and self.activity:
            info.update(activity=self.activity, activityAt=self.last)
        if state == "running":
            _movement(info, self.last)
        if self.summary:
            info["summary"] = self.summary[:300]
        return info

    def detail(self, path, display, notices):
        from crew_live_native import Native
        capture = Native(self.agent, display)
        record = _Transcript(self.sid, self.agent, log=deque(maxlen=120), capture=capture)
        record.refresh(path, notices)
        report = None
        if record.summary:
            report = _reported(record.summary, list(capture.edits), capture.evidence())
        return dict(log=list(record.log), report=report)


def _meta_files(path):
    return {p.name[6:-10]: p for p in path.glob("agent-*.meta.json") if valid_id(p.name[6:-10])}


class _Claude:
    capture = None

    def __init__(self, roots, sid):
        self.sid = sid
        self.projects = [Path(root) / "projects" for root in roots.claude]
        self.cache = _Cache()
        self.sessions = set()
        self.logs = {}

    def _read(self, path, agent="", notices=(), *, expand=True):
        if path not in self.logs:
            capture = self.capture(agent) if expand and agent and self.capture else None
            self.logs[path] = _Transcript(self.sid, agent, capture=capture)
        log = self.logs[path]
        try:
            old = log.stamp
            log.refresh(path, notices)
            self.changed |= old != log.stamp
        except OSError:
            pass  # retry a disappearing or temporarily unreadable log
        return log

    def poll(self):
        if not self.sessions:
            for projects in self.projects:
                for slug in self.cache.dirs(projects):
                    session = slug / self.sid
                    if _stamp(session, True) or _stamp(session.with_suffix(".jsonl")):
                        self.sessions.add(session)
        self.changed = False
        before = self.cache.revision
        names, workers = {}, []
        used, metadata = set(), set()
        for session in sorted(self.sessions):
            if not _stamp(session, True):
                self.cache.entries.pop(session / "subagents", None)
                if not _stamp(session.with_suffix(".jsonl")):
                    self.sessions.discard(session)
                continue
            directory = session / "subagents"
            files = self.cache.read(directory, _meta_files, True) or {}
            parent = None
            for agent, path in sorted(files.items()):
                metadata.add(path)
                meta = self.cache.read(path, _metadata)
                if not meta:
                    continue
                if meta["fugato"]:
                    if meta["name"]:
                        names.setdefault(meta["name"], (agent, meta["task"]))
                    continue
                if parent is None:
                    used.add(session.with_suffix(".jsonl"))
                    parent = self._read(session.with_suffix(".jsonl"))
                notices = parent.notices.get(agent, []) + parent.notices.get(meta["tool"], [])
                source = directory / f"agent-{agent}.jsonl"
                used.add(source)
                log = self._read(source, agent, notices, expand=len(files) <= 8)
                fallback = self.cache.entries[path][0][2] // 1_000_000
                workers.append((log.worker(meta, notices, fallback), source))
        for path in self.logs.keys() - used:
            del self.logs[path]
            self.changed = True
        for path in self.cache.entries.keys() - metadata:
            if path.name.endswith(".meta.json"):
                del self.cache.entries[path]
                self.changed = True
        self.changed |= before != self.cache.revision
        return names, workers


def _chains(jobs):
    # An explicit link can precede the new threadId while the job launches.
    # Otherwise both the worker name and the backend thread must agree.
    groups, threads = {}, {}
    ordered = []
    visited = set()
    for job in sorted(jobs.values(), key=lambda j: (j.info["startedAt"], j.id)):
        # A link has priority over wall-clock order (including equal stamps).
        lineage = []
        while job and job.id not in visited:
            lineage.append(job)
            visited.add(job.id)
            job = jobs.get(job.previous)
        ordered.extend(reversed(lineage))
    for job in ordered:
        name, backend = job.info["name"], job.info["backend"]
        key = backend, name, job.thread
        chain = groups.get(job.previous)
        if chain:
            previous = chain[-1]
            if (backend != previous.info["backend"] or name != previous.info["name"]
                    or (job.thread and previous.thread and job.thread != previous.thread)):
                chain = None
        if not chain:
            chain = threads.get(key, []) if job.thread and name else []
        chain.append(job)
        groups[job.id] = chain
        if job.thread and name:
            threads[key] = chain
    return [groups[job.id] for job in ordered if groups[job.id][0] is job]


def _verdict(job, verdicts):
    if job.run:
        return verdicts.get((job.run, job.id))
    return next((v for (_, job_id), v in verdicts.items() if job_id == job.id), None)


def _worker(chain, names, verdicts, clock):
    first, latest = chain[0], chain[-1]
    info = latest.view(clock)
    match = names.pop(info["name"], None)
    number = max(job.round + n for n, job in enumerate(reversed(chain)))
    info.update(id=match[0] if match else "job-" + first.id, round=number,
                startedAt=first.info["startedAt"], task=(match and match[1]) or first.info["task"])
    info["name"] = info["name"] or info["task"] or info["backend"].capitalize()
    for key, values in (("tools", [j.info["tools"] for j in chain if "tools" in j.info]),
                        ("tokens", [j.outcome.tokens for j in chain if j.outcome.tokens is not None])):
        if values:
            info[key] = sum(values)
    if latest.outcome.summary:
        info["summary"] = latest.outcome.summary
    finished = latest if info["state"] not in _ACTIVE or "endedAt" in info else (
        chain[-2] if len(chain) > 1 else None)
    if finished:
        verdict = _verdict(finished, verdicts)
        if verdict:
            info["verdict"] = verdict
    return info, chain


def _details(chain, display, on_stale=None, blocked=(), now=0):
    log, report = deque(maxlen=120), None
    latest = max(job.round + n for n, job in enumerate(reversed(chain)))
    for number, job in enumerate(chain, latest - len(chain) + 1):
        if job.id in blocked:
            if on_stale:
                on_stale(job.path)
            continue
        try:
            with ExitStack() as stack:
                files = _Files(job.root, stack) if job.root else None
                events, result = _detail_round(job, display, files, on_stale, now)
        except OSError:
            continue
        log.extend(events)
        if result:
            if job is chain[-1]:
                report = result
            text = result["summary"][:600]
            if log and log[-1]["kind"] == "message" and log[-1]["text"] == text:
                log.pop()
            log.append(dict(at=job.info.get("endedAt", log[-1]["at"] if log else job.info["roundAt"]),
                            kind="report", text=text, round=number))
    return dict(log=list(log), report=report)


class Crew:
    """Single-threaded. Expand only one requested worker's history at a time."""
    def __init__(self, session_id: str, roots: Roots, fugato: list[Path]):
        self._last = None
        self._counts = dict(running=0, waiting=0, done=0, failed=0)
        self._sources = {}
        self._detail = None
        self._display = Display(roots.home)
        self._clock = _Clock()
        self._next = float("inf")
        self._liveness = []
        self._claude = _Claude(roots, session_id) if valid_id(session_id) else None
        self._stores = [_Fugato(Path(root), session_id) for root in fugato] if self._claude else []

    class Inventory:
        def __init__(self, sids):
            self.sids = sids
            self.scanned = set()
            self.changed = set()

    def poll(self, inventory=None) -> dict | None:
        clock = self._clock
        clock.tick()
        names, entries = self._claude.poll() if self._claude else ({}, [])
        changed = self._last is None or bool(self._claude and self._claude.changed)
        for store in self._stores:
            changed |= store.poll(clock, inventory)
        if any(store.has_unparsed() for store in self._stores):
            self._detail = None
        if not changed and clock.now >= clock.grace and self._liveness:
            for job in self._liveness:
                if _gone(job.pid):
                    job.stopped = True
                    changed = True
        if not changed and clock.now < self._next:
            return None
        self._next = float("inf")
        self._liveness = []
        for info, _ in entries:
            # A sub-agent that was cut off writes no end. Its longest silence
            # is one command, so after hours nobody works there any more.
            if info["state"] == "running":
                last = max(info.get("activityAt", 0), info["roundAt"], info["startedAt"])
                quiet = last + _QUIET - clock.offset
                if clock.now >= quiet:
                    info.update(state="stopped", endedAt=last)
                    info.pop("activity", None)
                    info.pop("activityAt", None)
                else:
                    self._next = min(self._next, quiet)
        jobs, runs, verdicts = {}, [], {}
        for store in self._stores:
            jobs.update(store.jobs)
            runs.extend(store.runs)
            verdicts.update(store.verdicts)
        for chain in _chains(jobs):
            entries.append(_worker(chain, names, verdicts, clock))
            job = chain[-1]
            if job.info["state"] in _ACTIVE and not job.stopped:
                if job.pid and job.lease is not None:
                    due = max(job.lease, clock.grace)
                    if due > clock.now:
                        self._next = min(self._next, due)
                    else:
                        self._liveness.append(job)
                if job.expires is not None and job.expires > clock.now:
                    self._next = min(self._next, job.expires)
                if job.quiet is not None and max(job.quiet, clock.grace) > clock.now:
                    self._next = min(self._next, max(job.quiet, clock.grace))
        # A criterion may change state without changing the phone's count.
        _, run, self.run_root, self.run_path = max(
            runs, key=lambda r: (r[0], r[1]["startedAt"]), default=(False, None, None, None))
        workers = [info for info, _ in entries]
        workers.sort(key=lambda w: (w["state"] not in _ACTIVE, -w.get("endedAt", w["roundAt"]), w["id"]))
        self._sources = {w["id"]: source for w, source in entries}
        self._detail = None
        self._counts = {key: sum(w["state"] == key for w in workers) for key in self._counts}
        self.workers, self.verdicts = workers, verdicts
        message = dict(run=run, workers=workers[:60])
        if message != self._last:
            self._last = message
            return message
        return None

    def counts(self) -> dict:
        return self._counts.copy()

    def detail(self, worker_id: str) -> dict:
        source = self._sources.get(string(worker_id))
        if source is None:
            return dict(log=[], report=None)
        if not self._detail or self._detail[0] != worker_id:
            if isinstance(source, Path):
                try:
                    parent = self._claude.logs[source.parents[1].with_suffix(".jsonl")]
                    tool = self._claude.cache.entries[source.with_suffix(".meta.json")][1]["tool"]
                    notices = parent.notices.get(worker_id, []) + parent.notices.get(tool, [])
                    result = self._claude.logs[source].detail(source, self._display, notices)
                except OSError:
                    return dict(log=[], report=None)
            else:
                stale = False

                def touch(path):
                    nonlocal stale
                    stale = True
                    if path:
                        for store in self._stores:
                            store.discovery.touch(path)

                blocked = {ident for store in self._stores for ident in store.unparsed_index}
                result = _details(source, self._display, touch, blocked, self._clock.now)
                if stale:
                    return result
            self._detail = worker_id, result
        return self._detail[1]

    def close(self) -> None:
        self._stores.clear()
        self._claude = self._last = self._detail = None
        self._sources.clear()
        self._liveness = []
