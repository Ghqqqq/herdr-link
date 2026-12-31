"""Native Codex workers. Keep display data, never a copy of the conversation."""
from collections import defaultdict, deque
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, field
from functools import lru_cache
import os
import re
import stat
import time

from crew import (_Cache, _Files, _MB, _QUIET, _command, _decode, _label,
                  _ms, _number, _reported, _text)
from feed import codex
from feed._files import digest, valid_id
from feed._shared import array, obj, string


_LIMIT = 256 * _MB  # beyond this size, catch up over successive polls
_CATCH_UP = 16 * _MB
_ROW = 2 * _MB
# A host can have hundreds of thousands of rows unrelated to its crew.
_MARKERS = (b'"SubAgentActivity"', b'"CollabAgentToolCall"', b'"spawn_agent"', b'"followup_task"')
# Only the last of consecutive commentary messages can be current activity.
# Other records, including turn boundaries, always go through the decoder.
_COMMENT = re.compile(rb'\{(?:"timestamp":[^,{}]+,)?"type":"event_msg",(?:"timestamp":[^,{}]+,)?'
                      rb'"payload":\{"type":"agent_message","phase":"commentary","message":"[^"]+"\}\}')
_PRIVATE = re.compile(
    r'gAAAAA|(?:^|[\s;\'"])\w+=|--(?:token|password|prompt)\b'
    r'|(?im:^[ \t#]*(?:(?:AGENTS|CLAUDE)\.md instructions|(?:developer|system)(?:\s*:| instructions)))'
    r'|(?i:<(?:instructions|developer|system|environment|reasoning|encrypted_content)\b|<\w+_instructions\b)')


def _visible(value, limit=600):
    text = _text(value, limit)
    return "" if _PRIVATE.search(text) else text


def _field(value, limit):
    return " ".join(_visible(value, limit).splitlines())[:limit]


def _brief(value):
    # One line from an explicit assignment. Never use a copied user prompt,
    # a developer message, or the NEW_TASK envelope itself as a description.
    text = string(value).strip()
    if text.startswith("Message Type:"):
        if not text.startswith("Message Type: NEW_TASK"):
            return ""
        text = text.partition("\nPayload:")[2].strip()
    return _visible(text.partition("\n")[0], 120)


def _header(stream, path):
    line = stream.readline(_MB)
    if line.endswith(b"\n"):
        row = _decode(line)
        data = obj(row.get("payload"))
        sid = data.get("id")
        if row.get("type") == "session_meta" and valid_id(sid) and path.stem.endswith("-" + sid):
            spawn = obj(obj(obj(data.get("source")).get("subagent")).get("thread_spawn"))
            parent = spawn.get("parent_thread_id")
            if not spawn and (data.get("thread_source") == "subagent" or data.get("source") == "subagent"):
                parent = data.get("parent_thread_id")
            if parent is None or valid_id(parent):
                data.setdefault("timestamp", row.get("timestamp"))
                return sid, parent, data, spawn


def _rows(stream, end, host, summary=False):
    """Only complete lines. Leave a torn suffix for the next append."""
    offset = stream.tell()
    stream.seek(offset - 1)
    skip = stream.read(1) != b"\n"
    while stream.tell() < end:
        start = stream.tell()
        block = stream.read(min(_MB, end - start))
        if not block:
            break
        if not block.endswith(b"\n"):
            block += stream.readline(min(_ROW, end - stream.tell()))
        hi = block.rfind(b"\n") + 1
        lo = block.find(b"\n") + 1 if skip else 0
        skip = hi < len(block)
        if not hi:
            continue
        offset = start + hi
        if host:
            # Search in C, then find the boundaries of just the candidate
            # rows. Multiple markers on a row still yield a single event.
            hits = []
            for marker in _MARKERS:
                pos = lo
                while (pos := block.find(marker, pos, hi)) >= 0:
                    hits.append(pos)
                    pos += len(marker)
            for pos in sorted(hits):
                if pos >= lo:
                    left = block.rfind(b"\n", lo, pos) + 1 or lo
                    lo = block.find(b"\n", pos) + 1
                    if lo - left <= _ROW:
                        yield start + left, _decode(block[left:lo])
        else:
            pos = start + lo
            last = None
            for line in block[lo:hi].split(b"\n"):
                if line and len(line) <= _ROW:
                    if summary and _COMMENT.fullmatch(line):
                        last = (pos, line)
                    else:
                        if last:
                            yield last[0], _decode(last[1])
                            last = None
                        yield pos, _decode(line)
                pos += len(line) + 1
            if last:
                yield last[0], _decode(last[1])
    # An oversized unfinished line can never become a readable row.
    stream.seek(end if end - offset > _ROW else offset)


def _fingerprint(stream, end):
    stream.seek(0)
    # Ownership can appear after a long session_meta preamble.
    header = stream.readline(min(_MB, end))
    stream.seek(max(0, end - 4096))
    return digest(header + stream.read(min(end, 4096)))


def _settings(data):
    settings = {}
    for name, raw, limit in (("model", data.get("model"), 100),
                             ("effort", data.get("effort") or data.get("reasoning_effort"), 40)):
        if value := _field(raw, limit):
            settings[name] = value
    return settings


@dataclass
class _Dispatch:
    """Evidence in the sender's rollout, including when the child is missing."""
    start: int = 0
    round_at: int = 0
    rounds: int = 0
    end: int = 0
    closed: int = 0
    observed: int = 0
    state: str = "running"
    name: str = ""
    path: str = ""
    task: str = ""
    settings: dict = field(default_factory=dict)

    def update(self, kind, at, item, task="", followup=False):
        self.observed = 0
        self.settings.update(_settings(item))
        self.path = _field(item.get("agent_path"), 300) or self.path
        self.name = _field(item.get("agent_nickname"), 120) or self.name
        if kind == "interrupted":
            self.closed = at
        if kind == "started" and not self.rounds:
            self.start = self.round_at = at
            self.rounds = 1
            self.task = task or _brief(item.get("prompt") or item.get("message"))
        elif kind == "interacted" and followup and self.state != "running":
            self.rounds += 1
            self.round_at, self.end, self.state = at, 0, "running"
        elif (kind in ("completed", "interrupted", "failed")
              and (self.state == "running" or (self.state == "done" and kind != "interrupted"))):
            self.end = at
            self.state = {"completed": "done", "interrupted": "stopped", "failed": "failed"}[kind]


class _Rollout:
    def __init__(self, sid, parent, data, spawn, display, detail=False):
        self.sid, self.parent, self.display = sid, parent, display
        self.capture = None
        self.name = _field(data.get("agent_nickname") or spawn.get("agent_nickname"), 120)
        self.path = _field(data.get("agent_path") or spawn.get("agent_path"), 300)
        self.start = _ms(data.get("timestamp"))
        self.settings = _settings(data)
        self.copied = False
        self.children, self.calls = {}, {}
        self.rounds = self.round_at = self.end = 0
        self.turn = self.task = self.summary = self.last_id = ""
        self.unphased = ""
        self.state = "running"
        self.tokens = None
        self.expanded = detail
        self.more = False
        self.log = deque(maxlen=120) if detail else []
        self.files = {}

    def _dispatch(self, item, at):
        kind = item.get("type")
        key = string(item.get("id"))
        if kind == "SubAgentActivity":
            child = item.get("agent_thread_id")
            if valid_id(child) and child != self.sid:
                action, task = self.calls.pop(key, ("", ""))
                notice = self.children.setdefault(child, _Dispatch())
                notice.update(item.get("kind"), at, item, task, action == "followup_task")
        elif kind == "CollabAgentToolCall" and item.get("sender_thread_id", self.sid) == self.sid:
            # Waiting on or messaging an arbitrary thread does not prove ownership.
            tool = string(item.get("tool")).lower().replace("_", "")
            states = obj(item.get("agents_states"))
            agents = {a["thread_id"]: a for a in map(obj, array(item.get("receiver_agents")))
                      if valid_id(a.get("thread_id"))}
            ids = set(agents) | {i for i in array(item.get("receiver_thread_ids")) if valid_id(i)}
            for child in ids | states.keys():
                if not valid_id(child) or child == self.sid:
                    continue
                notice = self.children.setdefault(child, _Dispatch())
                if tool in ("spawnagent", "spawn") and (not ids or child in ids):
                    notice.update("started", at, item | agents.get(child, {}), self.calls.get(key, ("", ""))[1])
                status = states.get(child)
                status = obj(status).get("status", status)
                if status in ("completed", "failed", "interrupted"):
                    notice.update(status, at, {})
                elif tool in ("closeagent", "close", "interruptagent"):
                    notice.update("interrupted", at, {})

    def row(self, row, host, position=0):
        kind, p = row.get("type"), obj(row.get("payload"))
        sub = p.get("type")
        item = obj(p.get("item"))
        if (obj(row.get("metadata")).get("inherited_user_message")
                or any(d.get("role") in ("developer", "system") or d.get("encrypted_content")
                       or d.get("encrypted") for d in (p, item))):
            return
        if kind == "session_meta":
            # A fork contains a second session_meta and the parent's entire
            # turn, including a synthetic turn_aborted, before its own turn.
            self.copied = True
            return
        if p.get("thread_id", self.sid) != self.sid:
            return
        if self.copied:
            if kind != "event_msg":
                return
            if sub == "turn_aborted":
                self.copied = False
                return
            if not (p.get("thread_id") == self.sid or
                    (sub == "task_started" and obj(p.get("turn_attribution")).get("initiating_agent_path"))):
                return
            self.copied = False
        if kind == "response_item" and sub == "function_call" and p.get("name") in ("spawn_agent", "followup_task"):
            if valid_id(key := p.get("call_id")):
                args = codex._object(p.get("arguments"))
                if self.capture and (self.capture.hidden(row) or self.capture.hidden(args)):
                    args = {}
                self.calls[key] = p["name"], _brief(args.get("message"))
                if self.capture:
                    self.capture.assignment(key, args.get("message"))
                if len(self.calls) > 200:
                    self.calls.pop(next(iter(self.calls)))
            return
        at = _ms(row.get("timestamp")) or _ms(p.get("completed_at_ms")) or _ms(p.get("started_at_ms"))
        if kind == "event_msg" and sub == "item_completed" and item.get("type") in (
                "SubAgentActivity", "CollabAgentToolCall"):
            hidden = self.capture and self.capture.hidden(row)
            self._dispatch(dict(item, prompt="", message="") if hidden else item, at)
            if self.capture and not hidden:
                self.capture.dispatch(item, self.children, at)
            return
        if host:
            return
        if kind == "turn_context":
            self.settings.update(_settings(p))
        elif kind == "event_msg":
            if sub == "thread_settings_applied":
                self.settings.update(_settings(obj(p.get("thread_settings"))))
            elif sub == "task_started":
                turn = string(p.get("turn_id"))
                if self.rounds and turn and turn == self.turn and self.state == "running":
                    return
                self.rounds += 1
                self.turn, self.round_at, self.end, self.state = turn, at, 0, "running"
                self.files.clear()
                self.summary = self.last_id = self.unphased = ""
            elif sub == "token_count":
                usage = obj(obj(p.get("info")).get("total_token_usage"))
                if (tokens := _number(usage.get("total_tokens"))) is not None:
                    self.tokens = tokens
            elif sub in ("error", "turn_error", "task_error") or (
                    sub == "item_completed" and item.get("type") in ("Error", "ErrorMessage")):
                self.state, self.end = "failed", at
            elif sub in ("task_complete", "turn_aborted"):
                if self.state == "running":
                    self.state, self.end = ("done" if sub == "task_complete" else "stopped"), at
                    if self.state == "done" and self.unphased and not self.summary:
                        # Older versions lack phase. Only promote the last
                        # visible assistant message, never last_agent_message.
                        self.summary = self.unphased
                        self.log[-1] = dict(self.log[-1], kind="report", round=max(1, self.rounds))
            elif sub == "agent_message" and p.get("phase") in (None, "commentary", "final_answer"):
                self._message(at, p.get("message"), p.get("phase"))
            elif sub in ("item_started", "item_completed"):
                self._display(row, at)
        elif kind == "response_item":
            if self.capture and self.capture.hidden(row):
                return
            if sub == "agent_message" and not self.task and p.get("recipient") == self.path:
                parts = array(p.get("content"))
                text = "".join(string(obj(x).get("text")) for x in parts if obj(x).get("type") == "input_text")
                if text.startswith("Message Type: NEW_TASK"):
                    self.task = _brief(text)
            elif sub in ("message", "function_call", "local_shell_call", "function_call_output"):
                self._display(row, at)
        if self.capture and self.expanded:
            self.capture.codex(row, self, at, position)

    def _message(self, at, text, phase, key=""):
        final = phase == "final_answer"
        if text := _visible(text, 65536 if self.expanded and phase != "commentary" else 600):
            if final:
                self.summary = text
            self._log(at, "report" if final else "message", text[:600], key)
            self.unphased = text if phase is None else ""

    def _log(self, at, kind, text, key):
        if not text:
            return
        if (self.log and (not key or key == self.last_id) and self.log[-1]["kind"] == kind
                and self.log[-1]["text"] == text and self.log[-1]["at"] >= self.round_at):
            return  # the matching response_item or completion
        self.last_id = key[:160]
        self.unphased = ""
        if not self.expanded:
            self.log.clear()
        self.log.append(dict(at=at, kind=kind, text=text[:600]))
        if kind == "report":
            self.log[-1]["round"] = max(1, self.rounds)

    def _display(self, row, at):
        # Reuse feed's allowlist for phases, roles, tools and file operations.
        # Never ask for a body, even for crew.detail.
        try:
            event = codex.decode(row, (0, 0), self.display, self.sid)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return
        if not event or not event.parts:
            return
        part = event.parts[0]
        data = part.data
        kind = data.get("kind")
        key = part.key or string(row["payload"].get("id"))
        if kind == "assistant" and not event.provisional:
            payload = row["payload"]
            self._message(at, data.get("text"), obj(payload.get("item") or payload).get("phase"), key)
        elif kind == "user" and not self.task and "origin" not in row["payload"]:
            self.task = _brief(data.get("text"))
        elif kind == "edit":
            for file in data.get("files", []):
                path = _visible(file["path"], 1024)
                if path and data.get("state") == "ok" and len(self.files) < 200:
                    self.files[path] = None
            self._log(at, "edit", _visible(data["label"]), key)
        elif data.get("tool") == "run":
            if not part.result:
                self._log(at, "command", _visible(_command(data.get("sub"))) or "Bash", key)
        elif kind == "tool":
            self._log(at, "tool", _visible(data.get("label")), key)

    def detail(self):
        report = None
        if self.summary:
            report = _reported(self.summary, list(self.files), self.capture.evidence() if self.capture else {})
        return dict(log=list(self.log), report=report)

    def worker(self, notice, now):
        leaf = _field((self.path or notice.path).rstrip("/").rpartition("/")[2], 120)
        start = notice.start or self.start or self.round_at or self.modified
        state, end = self.state, self.end
        rounds = max(1, self.rounds, notice.rounds)
        current = self.round_at or notice.round_at or start
        if notice.rounds > max(1, self.rounds) and notice.round_at > current:
            current, state, end = notice.round_at, notice.state, notice.end
        elif state == "running" and notice.state != "running" and notice.end >= self.round_at:
            state, end = notice.state, notice.end
        elif state == "running" and notice.closed and notice.closed >= current:
            # The sender may have logged only "interacted", while a new
            # task_started in the child proves this was a new turn.
            state, end = "stopped", notice.closed
        if state == "running" and now - self.modified > _QUIET:
            state, end = "stopped", self.modified
        # The terminal and the conversation call it by its path. The nickname is in no row of the host.
        name = (leaf if leaf != "root" else "") or self.name or notice.name or "Agent"
        info = dict(id=self.sid, backend="codex", name=name,
                    task=notice.task or self.task or "Codex 子 agent", state=state, round=rounds,
                    startedAt=start, roundAt=current, **(notice.settings | self.settings))
        if state != "running":
            info["endedAt"] = end or self.modified
        elif self.log and self.log[-1]["at"] >= current:
            last = self.log[-1]
            info.update(activity=_label(last["kind"], last["text"]), activityAt=last["at"])
            if last["at"]:
                info["movedAt"] = last["at"] // 1000
        if self.summary:
            info["summary"] = self.summary[:300]
        if self.tokens is not None:
            info["tokens"] = self.tokens
        return info


class _Index:
    """Share just ids and links between readers on the single crew thread."""
    def __init__(self, root):
        self.sessions = root / "sessions"
        self.cache = _Cache()
        self.watch, self.pending = deque(), set()
        self.retry = set()
        self.paths, self.children = defaultdict(dict), defaultdict(dict)

    def _update(self, files, path):
        def header(p):
            with files.open(p, None) as stream:
                if data := _header(stream, p):
                    return data[:2]

        old = self.cache.entries.get(path, (None, None))[1]
        pair = files.read(path, header)
        if not pair and path in self.cache.entries:
            if old:  # failed to open a changed header; retry on the next poll
                self.cache.entries.pop(path)
            if len(self.pending) < 16:
                self.pending.add(path)
        else:
            self.pending.discard(path)
        if old == pair:
            return
        if old:
            sid, parent = old
            del self.paths[sid][path]
            if not self.paths[sid]:
                del self.paths[sid]
            if parent:
                del self.children[parent][path]
                if not self.children[parent]:
                    del self.children[parent]
        if pair:
            sid, parent = pair
            self.paths[sid][path] = parent
            if parent:
                self.children[parent][path] = sid

    def _visit(self, files, folder):
        depth = len(folder.relative_to(self.sessions).parts)
        old = self.cache.entries.get(folder, (None, None))[1]
        names = files.read(folder, lambda p: set(os.listdir(files._dir(p))), True)
        if names is None and files.stamp(folder, True):
            # Its parent can stay unchanged after a failed first listing.
            self.retry.add(folder)
            return
        self.retry.discard(folder)
        if names is old:
            return
        if old is None and folder != self.sessions:
            self.watch.append(folder)
        for name in (old or set()) | (names or set()):
            if depth < 3:
                if name.isdigit() and len(name) == (4 if not depth else 2):
                    with files.scoped() as branch:
                        self._visit(branch, folder / name)
            elif name.startswith("rollout-") and name.endswith(".jsonl"):
                self._update(files, folder / name)

    def refresh(self, files, logs):
        # Only new or changed dates need listing. Check active folders on
        # every poll and rotate through archived dates as in the feed.
        today = self.sessions / time.strftime("%Y/%m/%d")
        check = {self.sessions} | self.retry
        check.update(p for p in (today, today.parent, today.parent.parent) if p in self.cache.entries)
        for folder in {log.file.parent for log in logs.values()}:
            check.update((folder, folder.parent, folder.parent.parent))
        for _ in range(min(len(self.watch), 8)):
            folder = self.watch.popleft()
            if folder in self.cache.entries:
                self.watch.append(folder)
                check.add(folder)
        for folder in check:
            with files.scoped() as branch:
                self._visit(branch, folder)
        for path in tuple(self.pending):
            with files.scoped() as branch:
                self._update(branch, path)


_index = lru_cache(maxsize=4)(_Index)


def _date(files, path):
    # Most active workers share one date. Keep that one open for the poll.
    if not path or not files.dirs or path.parent in files.dirs:
        return nullcontext(files)
    return files.scoped()


class Native:
    """One host, one store. Recheck the full ancestry on every poll and detail."""
    capture = None

    def __init__(self, root, sid, display):
        self.root, self.sid, self.display = root, sid, display
        self.index = _index(root)
        self.logs = {}
        self.unread = False
        self.published = {}
        self.opened = {}

    def _read(self, files, path, sid, detail=False):
        stamp = files.stamp(path)
        if not stamp:
            return
        old = self.opened.get(sid) if detail else self.logs.get(sid)
        same = old and old.file == path and old.stamp == stamp
        if same and not old.more:
            return old
        try:
            with files.open(path, None) as stream:
                st = os.fstat(stream.fileno())
                if not stat.S_ISREG(st.st_mode):
                    return
                stamp = st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
                if (old and old.file == path and stamp[0] == old.stamp[0]
                        and stamp[1] >= old.offset
                        and (stamp[1] > old.stamp[1] or (stamp == old.stamp and old.more))
                        and old.fingerprint == _fingerprint(stream, old.offset)):
                    log = old
                    stream.seek(log.offset)
                else:
                    stream.seek(0)
                    meta = _header(stream, path)
                    if not meta or meta[:2] != (sid, self.index.paths[sid][path]):
                        self.index._update(files, path)
                        return
                    log = _Rollout(*meta, self.display, detail)
                    if self.capture and (detail or sid == self.sid or sid in self.index.children):
                        log.capture = self.capture(sid, meta[2])
                    elif detail:
                        from crew_live_native import Native as Capture
                        log.capture = Capture(sid, self.display)
                # Keep the verified header and cursor even if the writer pauses
                # mid-row. An explicit detail needs the complete current turn.
                end = stamp[1]
                if not detail and end > _LIMIT:
                    end = min(end, stream.tell() + _CATCH_UP)
                for position, row in _rows(stream, end, sid == self.sid, not detail):
                    log.row(row, sid == self.sid, position)
                log.offset = stream.tell()
                log.more = end < stamp[1]
                log.fingerprint = _fingerprint(stream, log.offset)
                log.file, log.stamp, log.modified = path, stamp, stamp[2] // 1_000_000
                # A subsequent directory change needn't reread this header.
                self.index.cache.entries[path] = stamp, (sid, log.parent)
                return log
        except (OSError, ValueError, RecursionError, OverflowError):
            return

    def read(self):
        workers, logs, published, visited, incomplete_logs = {}, {}, {}, set(), set()
        now = time.time_ns() // 1_000_000
        with ExitStack() as stack:
            files = _Files(self.root, stack, self.index.cache)
            self.index.refresh(files, self.logs)
            self.unread = bool(self.index.retry)
            queue = deque([(self.sid, None, _Dispatch(), False)])
            while queue:
                sid, parent, notice, partial = queue.popleft()
                if sid in visited:
                    continue
                paths = self.index.paths.get(sid, {})
                if len(paths) > 1:
                    continue  # ambiguous thread
                path = next(iter(paths), None)
                if parent and path and paths[path] != parent:
                    continue
                with _date(files, path) as branch:
                    log = self._read(branch, path, sid) if path else None
                if path and not log:
                    self.unread = True
                incomplete = partial or bool(log and log.more)
                if log:
                    if parent and log.parent != parent:
                        continue
                    logs[sid] = log
                    if incomplete:
                        incomplete_logs.add(sid)
                elif parent:
                    if path or not notice.rounds:
                        continue
                    if not incomplete:
                        # The parent can publish started before the child creates
                        # its file. No child content is available at this point.
                        log = _Rollout(sid, parent, {}, {}, self.display)
                        # Unrelated appends to a busy host cannot renew an
                        # abandoned child that never wrote its own rollout.
                        notice.observed = notice.observed or logs[parent].modified
                        log.modified = notice.observed
                visited.add(sid)
                if parent:
                    if incomplete:
                        prev = self.published.get(sid)
                        if prev and prev[0] == parent:
                            workers[sid] = prev[1]
                            published[sid] = (parent, prev[1], path is not None)
                    else:
                        info = log.worker(notice, now)
                        workers[sid] = info
                        published[sid] = (parent, info, path is not None)
                notices = log.children if log else {}
                for child in set(self.index.children.get(sid, {}).values()) | notices.keys():
                    if child != self.sid:
                        queue.append((child, sid, notices.get(child) or _Dispatch(), incomplete))
        for sid, prev in self.published.items():
            parent, info, has_file = prev
            if sid not in visited and not has_file and parent in incomplete_logs and not self.index.paths.get(sid):
                workers[sid] = info
                published[sid] = prev
        self.logs = logs
        self.published = published
        for sid in self.opened.keys() - logs.keys():
            del self.opened[sid]
        return workers

    def expand(self, files, sid):
        log = self.logs.get(sid)
        if not log:
            return
        with _date(files, log.file) as branch:
            if branch.stamp(log.file) != log.stamp:
                return
            opened = self._read(branch, log.file, sid, True)
        self.opened.pop(sid, None)
        if opened and opened.stamp == log.stamp:
            # Live follows several histories. The phone only opens one.
            self.opened[sid] = opened
            if len(self.opened) > (16 if self.capture else 1):
                del self.opened[next(iter(self.opened))]
            return opened

    def detail(self, sid):
        # Revalidate every link in case a parent or child has been replaced.
        if sid in self.read() and sid in self.logs:
            if not self.logs[sid].log and not self.logs[sid].more:
                return self.logs[sid].detail()
            with ExitStack() as stack:
                if log := self.expand(_Files(self.root, stack, self.index.cache), sid):
                    return log.detail()
