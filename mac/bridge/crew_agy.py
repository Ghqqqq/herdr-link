"""Read-only Antigravity and Codex crews. A working directory is never an ownership key."""
from contextlib import closing, ExitStack
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
import time

from crew import (_ACTIVE, _Cache, _Files, _MB, _QUIET, _answered, _asking, _command, _evidence, _gone, _label,
                  _line, _movement, _ms, _number, _report, _reported, _text)
from feed import FeedUnavailable, Roots, agy
from feed._files import valid_id
from feed._shared import Display, array, obj, string
from history import database


_STATES = {"queued": "running", "running": "running", "needs_answer": "waiting",
           "completed": "done", "failed": "failed", "cancelled": "stopped"}
_NATIVE = {"CASCADE_RUN_STATUS_RUNNING": "running", "CASCADE_RUN_STATUS_BUSY": "running",
           "CASCADE_RUN_STATUS_CANCELING": "stopped", "CASCADE_RUN_STATUS_IDLE": "done"}
# Anti-Fugato's own sub-agent only carries a job to Codex and its report back.
# The job is the worker.
_CARRIERS = {"codex-worker", "claude-worker"}
# Anti-Fugato instances.mjs: OWNER_STALE_MS, then two HEARTBEAT_MS observations.
_STALE_MS = 90_000
_CONFIRM_SECONDS = 40


def _owned(row, sid):
    # withRoot prepends the *current* driver. Older roots in this list may
    # still browse the job in Anti-Fugato, but do not direct its latest turn.
    roots = array(row.get("conversationRoots"))
    root = obj(row.get("conversation")).get("rootId")
    return (root or (roots and roots[0])) == sid and (not roots or roots[0] == sid)


def _index(data):
    if type(data.get("version")) is not int or data["version"] != 1:
        return {}
    owners = {}
    for row in map(obj, array(data.get("jobs"))):
        roots = array(row.get("conversationRoots"))
        sid = roots[0] if roots else obj(row.get("conversation")).get("rootId")
        if (valid_id(sid) and _owned(row, sid) and valid_id(row.get("id"))
                and string(row.get("status")) in _STATES):
            owners.setdefault(sid, []).append(row["id"])
    return {sid: tuple(ids) for sid, ids in owners.items()}


@lru_cache(maxsize=8)
def _indexes(folder):
    # One generation per plugin root on the crew thread. Never share job contents.
    return _Cache()


def _task(prompt, role):
    for line in _text(string(prompt)[:4096], 4096).splitlines():
        line = line.strip().lstrip("#").strip()
        if not line or line.upper() in ("OBJECTIVE", "TASK", "TASK:", "任务", "任务："):
            continue
        if re.search(r"(?:^|\s)(?:[A-Za-z_]\w*=|DUET:|--(?:token|password)\b)", line):
            break
        return line[:120]
    return _line(role, 120)


def _event(e):
    kind = e.get("type")
    summary = string(e.get("summary"))
    if kind in ("message", "review", "plan"):
        return "message", _text(e.get("text") or summary)
    if kind in ("command_start", "command"):
        raw = e.get("command") or summary.removeprefix("Running: ")
        return "command", _command(string(raw)[:4096]) or "Bash"
    if kind == "file_change":
        return "edit", _text(e.get("path") or summary)
    if kind in ("tool_start", "tool", "web_search"):
        return "tool", _text(summary)
    if kind in ("question", "answer"):
        return kind, _text(e.get(kind) or summary)
    # In particular, continued and steer summaries contain prompt excerpts.
    return "", ""


def _events(events, start, detail):
    # One line per call. An unmatched start is still the current activity.
    finished = set()
    log = []
    for e in reversed(events):
        at = _ms(e.get("ts")) or start
        # continue resets startedAt before appending a 'continued' event. In
        # either write the previous report is history, never current activity.
        if not detail and (at < start or e.get("type") == "continued"):
            break
        kind, text = _event(e)
        if not text:
            continue
        key = string(e.get("itemId"))
        if key and kind in ("tool", "command"):
            if e["type"].endswith("_start") and (kind, key) in finished:
                continue
            finished.add((kind, key))
        log.append(dict(at=at, kind=kind, text=text))
        if not detail:
            return log, _ms(e.get("ts"))
        if len(log) == 120:
            break
    log.reverse()
    return log, 0


def _activity(info, log):
    if info["state"] in _ACTIVE and log:
        last = log[-1]
        if last["kind"] not in ("question", "answer"):
            info.update(activity=_label(last["kind"], last["text"]), activityAt=last["at"])


def _detail(log, report, ended):
    if report:
        text = report["summary"][:600]
        if log and log[-1]["kind"] == "message" and log[-1]["text"] == text:
            log.pop()
        log.append(dict(at=ended, kind="report", text=text))
    return dict(log=log[-120:], report=report)


def _turn_data(job, start, number):
    """Only this driver's history, even for a job continued under a new root."""
    events = [obj(e) for e in array(job.get("activity"))[-500:]]
    first, prompt = start, job.get("prompt")
    commands, files = array(job.get("commandsRan")), array(job.get("touchedFiles"))
    if len(array(job.get("conversationRoots"))) > 1:
        # A continued job retains the original prompt and cumulative evidence.
        # Only the current turn has a provable owner after cross-root adoption.
        pos = next((i for i, e in enumerate(events) if e.get("type") == "continued"
                    and e.get("turnNumber") == number and _ms(e.get("ts")) >= start), None)
        prompt = events[pos].get("prompt") if pos is not None else None
        events = events[pos:] if pos is not None else []
        commands = [e for e in events if e.get("type") == "command"]
        files = [e for e in events if e.get("type") == "file_change"]
    elif number > 1:
        # startedAt is reset on continue. The first 'started' survives until
        # the writer evicts it from the 500-event history.
        first = next((_ms(e.get("ts")) for e in events if e.get("type") == "started"), 0) or start
    return events, first, prompt, commands, files


def _current(job, events, start):
    if len(array(job.get("conversationRoots"))) <= 1:
        return job
    # The owner changes before the continuation is published. Old fields
    # can survive either write, even after the activity window rolls over.
    job = job.copy()
    for key in ("currentItem", "pendingQuestion", "question"):
        item = obj(job.get(key))
        at = _ms(item.get("at") or item.get("ts") or item.get("createdAt") or item.get("askedAt"))
        if not events or at < start:
            job.pop(key, None)
    if not events or _ms(job.get("completedAt")) < start:
        for key in ("summary", "result", "report", "verification", "checks", "completedAt", "usage"):
            job.pop(key, None)
    return job


def _job_evidence(job, events, commands, files):
    # commandsRan and touchedFiles survive a continuation. A retained boundary
    # identifies this round even when the individual records have no turn id.
    number, turn = _number(job.get("turnCount")), string(job.get("turnId"))

    def belongs(value):
        row = obj(value)
        if number and _number(row.get("turnNumber")):
            return row["turnNumber"] == number
        if turn and string(row.get("turnId")):
            return row["turnId"] == turn

    boundary = next((i for i in reversed(range(len(events))) if events[i].get("type") == "continued"
                     and belongs(events[i])), None)
    if boundary is not None:
        events = events[boundary:]
    cumulative = number != 1 and boundary is None and not any(
        belongs(c) is not None for c in [*commands, *files, *events])
    if not cumulative and number != 1:
        events = [e for e in events if belongs(e) or boundary is not None and belongs(e) is None]
        commands = [c for c in commands if belongs(c)]
        files = [f for f in files if belongs(f)] or [e for e in events if e.get("type") == "file_change"]
    sources = [job, obj(job.get("result")), obj(job.get("report"))]
    sources = [s for s in sources if belongs(s) is not False]
    evidence = _evidence(sources, events, commands=commands, cumulative=cumulative)
    if cumulative and files:
        evidence["cumulative"] = True
    return evidence, files


def _job(job, ident, sid, display, detail, host="antigravity"):
    # Only old Anti-Fugato records predate host and backend. Never turn an
    # unknown provider into a Codex worker, or a child session into an owner.
    provider = job.get("backend", "codex" if "host" not in job else None)
    backend = {"codex": "codex", "claude": "claude", "antigravity": "gemini"}.get(string(provider))
    if not backend or provider == host or job.get("host", "antigravity") != host:
        return
    start = _ms(job.get("startedAt"))
    state = _STATES.get(string(job.get("status")))
    name = _line(job.get("workerName"), 120)
    version = job.get("version", 1)
    if (type(version) is not int or version != 1 or job.get("id") != ident
            or not _owned(job, sid) or not start or not state or not name):
        return
    number = _number(job.get("turnCount")) or 1
    events, first, prompt, commands, files = _turn_data(job, start, number)
    job = _current(job, events, start)
    log, moved = _events(events, start, detail)
    if detail:
        report = None
        if state not in _ACTIVE:
            evidence, files = _job_evidence(job, events, commands, files)
            report = _report(dict(summary=job.get("summary"), touchedFiles=files), display, evidence)
            if report:
                cwd = display.path(job.get("cwd")).rstrip("/")
                if cwd:
                    report["files"] = list(dict.fromkeys(p.removeprefix(cwd + "/") for p in report["files"]))
        return _detail(log, report, _ms(job.get("completedAt")) or _ms(job.get("updatedAt")) or start)

    # New dispatches supply a public title. A transferred job must not
    # carry the previous owner's title over to a different conversation.
    task = _task(prompt, job.get("role")) if "host" not in job else _line(job.get("role"), 120)
    if len(array(job.get("conversationRoots"))) <= 1:
        task = _line(job.get("title"), 120) or task
    info = dict(id="job-" + ident, backend=backend, name=name, task=task,
                state=state, round=number, startedAt=min(first, start), roundAt=start)
    for key, limit in (("model", 100), ("effort", 40)):
        if value := _line((job.get("actualModel") if key == "model" else None) or job.get(key), limit):
            info[key] = value
    if (tokens := _number(obj(job.get("usage")).get("totalTokens"))) is not None:
        info["tokens"] = tokens
    from crew_live_events import current_item, private, question
    pending = obj(job.get("pendingQuestion"))
    if state == "waiting":
        if (_answered(pending, array(job.get("answeredQuestions"))[-100:], events)
                or (not pending and len(array(job.get("conversationRoots"))) > 1)):
            info["state"] = "running"
        elif not private(job) and (text := question(pending).get("text")):
            info["question"] = text[:500]
            if details := _asking(pending):
                info["asking"] = details
    if state not in _ACTIVE:
        if ended := _ms(job.get("completedAt")):
            info["endedAt"] = ended
        if summary := _text(job.get("summary"), 300):
            info["summary"] = summary
    _activity(info, log)
    if state in _ACTIVE:
        current = current_item(job, display, job.get("cwd"))
        if current and current.get("at", start) >= start:
            info["activity"] = _label(current["kind"], current["text"])
            info.pop("activityAt", None)
            if "at" in current:
                info["activityAt"] = current["at"]
                moved = max(moved, current["at"])
        at = max(moved, _ms(pending.get("askedAt") or pending.get("createdAt")))
        _movement(info, at if at >= start else 0, job.get("status") == "queued")
    owner = obj(job.get("owner"))
    ident = string(owner.get("instanceId"))
    if not re.fullmatch("[a-f0-9]{8,32}", ident):
        ident = ""
    return info, (ident, _number(owner.get("pid")), _ms(owner.get("startedAt"))), _ms(pending.get("expiresAt"))


def _alive(files, folder, owner, stale):
    ident, expected_pid, started = owner
    if not ident:
        return False
    path = folder / "instances" / (ident + ".json")
    record = files.read(path, lambda p: files.json(p, 16384))
    if record is None and not files.stamp(path):
        stale.pop(owner, None)
        return False
    record = record or {}
    pid = _number(record.get("pid"))
    if pid and pid < 2**31:
        if (record.get("instanceId", ident) != ident or expected_pid != pid or _gone(pid)
                or (started and record.get("startedAt") and started != _ms(record["startedAt"]))):
            stale.pop(owner, None)
            return False
        beat = _ms(record.get("heartbeatAt"))
        if beat and time.time_ns() // 1_000_000 - beat <= _STALE_MS:
            stale.pop(owner, None)
            return True
    else:
        beat = None
    # A stale or malformed heartbeat may be a sleeping Mac. Observe the
    # *same* beat for the full grace interval, even if no file changes.
    now = time.monotonic()
    if owner not in stale or stale[owner][0] != beat:
        stale[owner] = beat, now
    return now - stale[owner][1] < _CONFIRM_SECONDS


def _sqlite(files, path, load):
    # Include the WAL in the cache key. No connection survives a poll.
    files.used.add(path)
    stamp = files.stamp(path)
    if stamp:
        wal = files.stamp(Path(str(path) + "-wal"))
        stamp = (stamp, wal) if not wal or files.stamp(Path(str(path) + "-shm")) else None

    def read(p):
        try:
            with closing(database(p)) as db:
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * _MB)
                db.set_progress_handler(lambda: 1, 2_000_000)
                return load(db)
        except (sqlite3.Error, FeedUnavailable, TypeError):
            raise ValueError from None

    return files.cache.cached(path, stamp, read)


def _children(db, sid):
    if db.execute("pragma user_version").fetchone() != (3,):
        return {}
    # A fork, a shared workspace, or an invoke_subagent tool label by itself
    # cannot establish a child. Require the CLI's explicit parent and agent.
    rows = db.execute("""
        select conversation_id, agent_name, title, status, last_modified_time
        from conversation_summaries where parent_conversation_id=? and agent_name!=''
        order by last_modified_time desc limit 200
    """, (sid,))
    return {child: (name, _line(title, 120) or name, _NATIVE[state], _ms(at))
            for child, agent, title, state, at in rows
            if valid_id(child) and child != sid and (name := _line(agent, 120)) and state in _NATIVE
            and name.rpartition("/")[2] not in _CARRIERS}


def _native_event(item):
    if item["kind"] == "assistant":
        return "message", _text(item.get("text"))
    if item["kind"] == "edit":
        return "edit", _text(item["label"])
    if item["kind"] == "tool":
        if item["tool"] == "run":
            return "command", _command(item.get("sub")) or "Bash"
        return "tool", _text(item["label"])
    return "", ""


def _trajectory(db, child, display, detail):
    if (db.execute("pragma user_version").fetchone() != (1,)
            or db.execute("select cascade_id from trajectory_meta limit 2").fetchall() != [(child,)]):
        return
    # Decode only the visible tail, never the child's instructions, reasoning
    # or tool output. The first timestamp is metadata, even on a system step.
    first = db.execute("select idx,length(step_payload) from steps order by idx limit 1").fetchone()
    start = 0
    if first and 0 < first[1] <= _MB:
        with db.blobopen("steps", "step_payload", first[0], readonly=True) as blob:
            start = agy._timestamp(agy.Message(blob).child(5), 1)
    rows = db.execute("""
        select idx,step_type,status,step_format,length(step_payload)
        from steps order by idx desc limit ?
    """, (120 if detail else 12,))
    log, summary, end, outcome = [], "", None, None
    paths, commands = [], {}
    budget = 4 * _MB if detail else _MB
    for idx, kind, status, fmt, size in rows:
        if kind not in (agy.GENERIC, agy.PLANNER, agy.ERROR) or fmt != 0 or not 0 < size <= budget:
            continue
        budget -= size
        with db.blobopen("steps", "step_payload", idx, readonly=True) as blob:
            step, _ = agy._decode(display, idx, kind, status, blob.read(size), 0)
        if end is None:
            end = step.updated
            if kind == agy.ERROR or (kind == agy.PLANNER and status in (4, 7)):
                outcome = "failed"
            elif status in (6, 12):
                outcome = "stopped"
            elif kind == agy.PLANNER and status == 3 and not step.calls:
                summary = next((_text(i.get("text"), 65536 if detail else 300)
                                for i in step.items if i["kind"] == "assistant"), "")
        for item in reversed(step.items):
            if detail and item.get("tool") == "run":
                # Newest first. Keep the result over the planner's start.
                commands.setdefault(item["id"], item["state"])
            if kind == agy.PLANNER and item["kind"] != "assistant":
                continue  # the generic step has the execution and its outcome
            label, text = _native_event(item)
            if text:
                log.append(dict(at=item.get("at") or step.updated, kind=label, text=text))
            if label == "edit" and item["state"] == "ok":
                paths.extend(f["path"] for f in item.get("files", []))
        if log and not detail:
            break
    log.reverse()
    if detail:
        evidence = dict(commands=len(commands), failedCommands=sum(s == "failed" for s in commands.values()),
                        unresolvedCommands=sum(s not in ("ok", "failed") for s in commands.values())) if commands else {}
        report = _reported(summary, list(dict.fromkeys(paths)), evidence) if summary else None
        return _detail(log, report, end or start)
    return start, end or 0, outcome, summary, log


def _journal(data, sid):
    if type(data.get("version")) is not int or data["version"] != 1:
        return None, {}
    verdicts, closed = {}, None
    for entry in map(obj, array(data.get("entries"))[:100]):
        if obj(entry.get("conversation")).get("rootId") != sid:
            continue
        at = _ms(entry.get("createdAt"))
        if not at:
            continue
        if closed is None and entry.get("closed") in ("passed", "blocked", "abandoned"):
            closed = entry["closed"]
        if entry.get("type") == "goal":
            run = dict(goal=_line(entry.get("title"), 300), startedAt=at,
                       criteria=_number(entry.get("criteria")) or 0)
            if entry.get("mode") in ("pair", "duel", "ultra", "roundtable"):
                run["mode"] = entry["mode"]
            if closed:
                run["closed"] = closed
            return run, verdicts
        if entry.get("type") == "verdict":
            verdict = string(entry.get("verdict"))
            if verdict in ("accepted", "rework", "reworked", "reassigned"):
                for ident in array(entry.get("jobIds"))[:20]:
                    if valid_id(ident):
                        verdicts.setdefault(ident, (at, "rework" if verdict == "reworked" else verdict))
    return None, verdicts


class _Store:
    host = "antigravity"
    plugin = "anti-fugato"
    def __init__(self, root, sid, display):
        self.root, self.sid, self.display = root, sid, display
        self.folder = root / "plugin_data" / self.plugin
        self.run = None
        self.cache, self.stale = _Cache(), {}
        self.detail_cache = _Cache()

    def _jobs(self, files):
        path = self.folder / "index.json"
        owners = _indexes(self.folder).cached(path, files.stamp(path), lambda p: _index(files.json(p, 8 * _MB)))
        return (owners or {}).get(self.sid, ())

    def _children(self, files):
        return _sqlite(files, self.root / "conversation_summaries.db",
                       lambda db: _children(db, self.sid)) or {}

    def _job(self, files, ident, detail=False):
        path = self.folder / "jobs" / (ident + ".json")
        return files.read(path, lambda p: _job(files.json(p, 8 * _MB), ident, self.sid, self.display, detail, self.host))

    def _native(self, files, child, detail=False):
        path = self.root / "conversations" / (child + ".db")
        return _sqlite(files, path, lambda db: _trajectory(db, child, self.display, detail))

    def poll(self):
        workers, owners = [], {}
        with ExitStack() as stack:
            files = _Files(self.root, stack, self.cache)
            self.run, verdicts = files.read(self.folder / "journal.json",
                lambda p: _journal(files.json(p, 4 * _MB), self.sid)) or (None, {})
            for ident in self._jobs(files):
                job = self._job(files, ident)
                if not job:
                    continue
                info, owner, expires = job
                if info["state"] == "waiting" and expires and time.time_ns() // 1_000_000 >= expires:
                    info = dict(info, state="running")
                    info.pop("question", None)
                    info.pop("asking", None)
                if info["state"] in _ACTIVE:
                    if owner not in owners:
                        owners[owner] = _alive(files, self.folder, owner, self.stale)
                    if not owners[owner]:
                        info = dict(info, state="stopped")
                        for key in ("question", "asking", "activity", "activityAt"):
                            info.pop(key, None)
                if ident in verdicts and info.get("endedAt") and verdicts[ident][0] >= info["endedAt"]:
                    info = dict(info, verdict=verdicts[ident][1])
                workers.append(info)
            for child, (name, task, state, modified) in self._children(files).items():
                data = self._native(files, child)
                if not data:
                    continue
                start, end, outcome, summary, log = data
                last = max(end, modified, start)
                if state == "running" and time.time_ns() // 1_000_000 > last + _QUIET:
                    state = "stopped"
                if state == "done" and outcome:
                    state = outcome
                info = dict(id="agy-" + child, backend="gemini", name=name, task=task,
                            state=state, startedAt=start or last, roundAt=start or last, round=1)
                if state != "running":
                    info["endedAt"] = last
                    if summary:
                        info["summary"] = summary
                _activity(info, log)
                if state == "running" and log:
                    _movement(info, log[-1]["at"])
                workers.append(info)
            for path in self.cache.entries.keys() - files.used:
                del self.cache.entries[path]
            for owner in self.stale.keys() - owners.keys():
                del self.stale[owner]
        return workers

    def detail(self, worker_id):
        # The job may have been adopted, removed or replaced since poll().
        with ExitStack() as stack:
            files = _Files(self.root, stack, self.cache)
            detail = _Files(self.root, stack, self.detail_cache)
            prefix, _, ident = worker_id.partition("-")
            if prefix == "job" and ident in self._jobs(files):
                result = self._job(detail, ident, True)
            elif prefix == "agy" and ident in self._children(files):
                result = self._native(detail, ident, True)
            else:
                return
            for path in self.detail_cache.entries.keys() - detail.used:
                del self.detail_cache.entries[path]
            return result


class _CodexStore(_Store):
    host = "codex"
    plugin = "codex-fugato"

    def __init__(self, root, sid, display):
        from crew_codex import Native
        super().__init__(root, sid, display)
        self.native = Native(root, sid, display)

    def _children(self, files):
        # A Codex thread has no Antigravity trajectory database.
        return {}

    def poll(self):
        jobs = super().poll()
        # Thread ids are normally UUIDs. Preserve even a nonstandard thread
        # id verbatim if it happens to match the plugin's job- prefix.
        return [dict(job, id="fugato:" + job["id"]) if job["id"] in self.thread_ids else job
                for job in jobs] + list(self.threads.values())

    def detail(self, worker_id):
        if worker_id in self.threads:
            return self.native.detail(worker_id)
        return super().detail(worker_id.removeprefix("fugato:"))


class AgyCrew:
    """Same single-threaded reader contract as crew.Crew."""
    store_type = _Store
    source = "agy"

    def __init__(self, session_id: str, roots: Roots):
        self._stores = [self.store_type(Path(root), session_id, Display(roots.home))
                        for root in getattr(roots, self.source) if valid_id(session_id)]
        self._sources = {}
        self._last = None
        self._counts = dict(running=0, waiting=0, done=0, failed=0)

    def poll(self):
        workers = {}
        self._sources.clear()
        for store in self._stores:
            for info in store.poll():
                if info["id"] not in workers:
                    workers[info["id"]] = info
                    self._sources[info["id"]] = store
        ordered = sorted(workers.values(), key=lambda w: (
            w["state"] not in _ACTIVE, -w.get("endedAt", w["roundAt"]), w["id"]))
        self._counts = {key: sum(w["state"] == key for w in ordered) for key in self._counts}
        run = max((s.run for s in self._stores if s.run), key=lambda r: r["startedAt"], default=None)
        self.workers = ordered
        message = dict(run=run, workers=ordered[:60])
        if message != self._last:
            self._last = message
            return message

    def counts(self):
        return self._counts.copy()

    def detail(self, worker_id):
        store = self._sources.get(string(worker_id))
        return (store and store.detail(worker_id)) or dict(log=[], report=None)

    def close(self):
        self._stores.clear()
        self._sources.clear()
        self._last = None


class CodexCrew(AgyCrew):
    """Read native children and codex-fugato jobs for one Codex host thread."""
    store_type = _CodexStore
    source = "codex"

    @property
    def catching_up(self):
        return any(s.native.unread or any(log.more for log in s.native.logs.values()) for s in self._stores)

    def poll(self):
        thread_ids = set()
        for store in self._stores:
            store.threads = store.native.read()
            thread_ids.update(store.threads)
            store.thread_ids = thread_ids
        return super().poll()
