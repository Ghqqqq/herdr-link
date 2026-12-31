"""Small, public projections for the local pane. No raw records in a cache."""
from collections import defaultdict, deque
import re

from crew import _answered, _command, _completed_edit, _ms, _number, _question_id, _text
from crew_agy import _current, _turn_data
from crew_codex import _PRIVATE
from feed._files import digest, valid_id
from feed._shared import array, command, obj, string

# The bridge filters injected blocks, ANSI, concealed text, key material and
# common token formats. Also reject embedded instructions and assignments in
# otherwise public text (including a program's stdout).
_SECRET = re.compile(
    r"""(?i)\b(?:authorization|(?:access[_-]?)?token|api[_-]?key|password|secret)["']?\s*[:=]"""
    r"|--(?:api[-_]?key|(?:access[-_])?token|password|secret|prompt)\b"
    r"|\bbearer\s+\S+|://[^/\s:]+:[^/\s]+@|<\s*(?:thinking|analysis|system[-_]prompt)\b"
    r"|[\u202a-\u202e\u2066-\u2069]|(?:^|[\s;])DUET:")
_ENV_OUTPUT = re.compile(r'(?i)(?:^|[\s;|])(?:printenv|env|set|export)(?:\s|$)|\$[A-Za-z_{]|\benviron\b|\.env\b')
_DUMP = re.compile(r"""(?i)(?:^|[\s;|&('"/])(?:printenv|security|env)(?=$|[\s;|&)'"])""")
_PASSWORD_TOOL = re.compile(
    r"""(?i)(?:^|[\s;|&('"/])(?:sshpass|mysql|mysqldump|mariadb|7z|unzip|sqlcmd|docker\s+login|podman\s+login)\b""")
_SHORT_PASSWORD = re.compile(r"""(?:^|[\s'"])-[pP]""")
MAX_ENTRIES = 512
MAX_TEXT = 512_000


def private(record):
    return (record.get("role") in ("developer", "system") or record.get("phase") == "analysis"
            or record.get("type") in ("analysis", "reasoning", "encrypted")
            or bool(record.get("encrypted") or record.get("encrypted_content") or record.get("encryptedContent")))


def sensitive(raw):
    """Inspect the original arguments, before either feed or crew abbreviates them."""
    if _SECRET.search(raw) or (_PASSWORD_TOOL.search(raw) and _SHORT_PASSWORD.search(raw)):
        return True
    # A simple assignment prefix is stripped by _command. Bare env or a
    # path to an environment dumper can expose its entire environment.
    rest = re.sub(r"^env\s+(?=[A-Za-z_]\w*=\S+\s+\S)", "", raw.strip())
    return bool(_DUMP.search(rest) or _ENV_OUTPUT.search(rest))


def fingerprint(text):
    return digest(string(text).encode("utf-8", "replace"))


def clean(value, limit=20000):
    text = _text(string(value)[:limit+1024], limit)
    return "" if _PRIVATE.search(text) or _SECRET.search(text) else text


def result(text=None, truncated=False):
    if text is None:        # no matching record
        return dict(text="", truncated=False)
    # Filter before taking a suffix. A cut can lose a secret's prefix.
    out = dict(text=clean(text, len(text))[-65536:], truncated=bool(truncated or len(text) > 65536))
    if not out["text"]:
        out["available"] = True
    return out


def fields(**values):
    return {k: v for k, v in values.items() if v is not None and v != ""}


def usage(data):
    return fields(tokensIn=_number(data.get("inputTokens", data.get("input_tokens"))),
                  tokensOut=_number(data.get("outputTokens", data.get("output_tokens"))))


def question(q):
    if private(q):
        return {}
    text = clean(q.get("question") or q.get("text"), 65536)
    if not text:
        return {}
    options = [clean(obj(o).get("label", o), 500) for o in array(q.get("options"))[:32] if not private(obj(o))]
    return fields(text=text, options=list(filter(None, options)), expiresAt=_ms(q.get("expiresAt")) or None)


def paths(display, values, cwd="", *, confirmed=False):
    root = display.path(cwd).rstrip("/") + "/" if cwd else ""
    files = {}
    for value in values:
        f = obj(value)
        if private(f) or confirmed and (not _completed_edit(f) or outcome(f).get("state") == "failed"):
            continue
        path = clean(display.path(f.get("path", value)), 1024)
        if path and not path.endswith("…"):
            path = path.removeprefix(root) or "."
            files.setdefault(path, dict(path=path)).update(fields(
                add=_number(f.get("added", f.get("add"))), **{"del": _number(f.get("removed", f.get("del")))}))
        if len(files) == 200:
            break
    return list(files.values())


def outcome(row):
    status = row.get("status") or row.get("lifecycle")
    code = row.get("exitCode", row.get("exit_code"))
    code = code if type(code) is int and abs(code) < 2**31 else None
    state = None
    if code or status in ("failed", "error", "cancelled", "declined", "aborted", "failure"):
        state = "failed"
    elif code == 0 or status in ("ok", "success", "completed", "applied"):
        state = "ok"
    elif status in ("started", "running", "queued", "in_progress", "inProgress"):
        state = "running"
    return fields(state=state, exit=code, ms=_number(row.get("durationMs", row.get("duration_ms"))))


def plan(e):
    statuses = array(e.get("statuses"))
    steps = []
    for i, step in enumerate(array(e.get("steps") or e.get("todos") or e.get("plan"))[:50]):
        item = obj(step)
        if private(item):
            continue
        text = clean(item.get("step") or item.get("content") or step, 500)
        raw = statuses[i] if i < len(statuses) else item.get("status")
        state = {"completed": "done", "inProgress": "running", "in_progress": "running",
                 "pending": "open"}.get(string(raw))
        if text:
            steps.append(fields(text=text, state=state))
    return steps


class Events:
    """Bound retained text and join completions in place under the start id."""
    def __init__(self, ident, display):
        self.ident, self.display = ident, display
        self.reset()

    def reset(self):
        self.info, self.rows, self.refs, self.rounds = {}, {}, {}, {}
        self.pending_question = None
        self.current = None
        self.action = None
        self.action_turn = self.moved = 0
        self.length = 0

    def emit(self, key, kind, text, at, turn, *, ref=None, **extra):
        text = clean(text, 65536 if kind in ("report", "question") else 20000)
        if kind in ("answer", "steer"):
            text = re.sub(r"^Answer question-[A-Za-z0-9_.-]+:\s*", "", text)
        if not text:
            return
        ident = digest(f"{self.ident}\0{key}".encode("utf-8", "replace"))
        old = self.rows.get(ident)
        if old:
            self.length -= len(old["text"])
        if kind not in ("command", "tool") or _ENV_OUTPUT.search(text):
            ref = None
        if ref is not None:
            self.refs[ident] = ref
        else:
            self.refs.pop(ident, None)
            extra.pop("revision", None)
        entry = fields(id=ident, kind=kind, text=text, at=at or None, round=turn, more=ref is not None, **extra)
        # The last public action can fall out of the log while a command runs.
        if turn > self.action_turn:
            self.action_turn, self.action, self.moved = turn, None, 0
        if turn == self.action_turn and kind != "brief":
            self.moved = max(self.moved, at or 0, entry.get("endedAt", 0))
            if kind in ("command", "message", "tool", "edit") and (
                    not self.action or not at or at >= self.action.get("at", 0)):
                self.action = entry
        self.rows[ident] = entry
        self.length += len(text)
        while len(self.rows) > MAX_ENTRIES or self.length > MAX_TEXT:
            first = next(iter(self.rows))
            self.length -= len(self.rows.pop(first)["text"])
            self.refs.pop(first, None)
        return entry


def _body(event):
    stderr = string(event.get("stderr"))
    for key in ("aggregatedOutput", "output", "stdout", "outputSnippet", "resultSnippet", "body"):
        if text := string(event.get(key)):
            if stderr and not text.endswith(stderr):
                text += ("" if text.endswith("\n") else "\n") + stderr
            return text, key.endswith("Snippet") or event.get("truncated") is True
    return stderr, event.get("truncated") is True


def _activity(e, display, cwd):
    kind = string(e.get("type"))
    text = e.get("text") or e.get("summary")
    if kind in ("agentMessage", "message", "review"):
        return "message", e.get("body") or text, {}
    if kind in ("commandExecution", "command_start", "command"):
        return "command", command(e.get("command")) or string(text).removeprefix("Running: "), {}
    if kind in ("tool_start", "tool", "mcpToolCall", "dynamicToolCall", "webSearch",
                "collabAgentToolCall", "web_search"):
        name = ".".join(filter(None, (clean(e.get("server"), 100), clean(e.get("tool") or e.get("name"), 100))))
        return "tool", name or text, {}
    if kind in ("fileChange", "edit", "file_change", "patch", "apply_patch"):
        values = array(e.get("changes") or e.get("patches") or e.get("paths"))
        files = paths(display, values or [e], cwd)
        return "edit", files[0]["path"] if files else text, fields(files=files or None)
    if kind in ("plan", "todoList", "todo", "planUpdated"):
        steps = plan(e)
        return "plan", "\n".join(s["text"] for s in steps) or text, fields(steps=steps or None)
    if kind in ("question", "answer", "steer", "steered", "notice"):
        kind = "steer" if kind == "steered" else kind
        details = question(e) if kind == "question" else {}
        return kind, details.pop("text", None) or e.get(kind) or e.get("message") or text, details
    return "", "", {}


def current_item(raw, display, cwd):
    current = obj(raw.get("currentItem"))
    if current and not private(raw) and not private(current):
        kind, text, _ = _activity(current, display, cwd)
        if kind == "command":
            text = "Bash" if sensitive(text) else _command(text[:4096])
        if kind in ("command", "message", "edit", "tool") and (text := clean(text)):
            return fields(kind=kind, text=text, at=_ms(current.get("at") or current.get("ts")) or None)


def _edited(e):
    if private(e) or not _completed_edit(e) or outcome(e).get("state") == "failed":
        return
    if e.get("path"):
        yield e
    for key in ("paths", "changes", "patches"):
        yield from array(e.get(key))


def _questions(view, raw, plugin, adopted, turn, calls, posted, question_id, deadline, needs_input):
    # Match by turn as well as id. A continued job may reuse a call id.
    for (number, kind, key), row in posted.items():
        if kind == "question" and (number, "answer", key) in posted:
            row["state"] = "answered"
    history = [] if adopted else array(raw.get("answeredQuestions" if plugin else "questionHistory"))[-100:]
    pending = None if needs_input else raw.get("pendingQuestion") or raw.get("question")
    if question_id and not pending and not needs_input:
        pending = dict(id=question_id)
    for i, item in enumerate([*history, pending]):
        current = i == len(history)
        item = dict(text=item) if isinstance(item, str) else obj(item)
        if not item or private(item):
            continue
        key = _question_id(item)
        if current and question_id and key and question_id != key:
            continue
        at = _ms(item.get("askedAt") or item.get("createdAt"))
        number = _number(item.get("turnNumber")) or turn
        if not current:
            if not valid_id(key):
                continue
            if not plugin:
                call = string(item.get("callId"))
                if call not in calls and (turn, "question", key) not in posted:
                    continue
                if (turn, "question", call) in posted:
                    key = call
            elif not item.get("turnNumber") and turn > 1:
                matches = [n for n, kind, k in posted if kind == "question" and key == k]
                if len(matches) == 1:
                    number = matches[0]
                elif at:
                    number = max((n for n, r in view.rounds.items() if 0 < r.get("startedAt", 0) <= at),
                                 default=0)
                    if not number and turn == 2 and at < _ms(raw.get("startedAt")):
                        number = 1
                else:
                    continue
        if not 1 <= number <= turn or (current and number != turn):
            continue
        row = posted.get((number, "question", key))
        info = question(item)
        if row:
            info["text"] = info.get("text") or row["text"]
            info["options"] = info.get("options") or row.get("options", [])
            if "expiresAt" in row:
                info.setdefault("expiresAt", row["expiresAt"])
            at = at or row.get("at")
        answered = _answered(item, history if current else ()) or (number, "answer", key) in posted
        if info:
            info["state"] = "answered" if answered else "running" if current else "expired"
            if current and deadline is not None:
                info["expiresAt"] = deadline
            row = view.emit((number, "question", key), "question", at=at, turn=number, **info)
            if row and current and not answered:
                view.pending_question = row
                view.info["question"] = info
        if (answered and (number, "answer", key) not in posted
                and (plugin or item.get("resolution") == "answered")):
            view.emit((number, "answer", key), "answer", item.get("answer"), _ms(item.get("answeredAt")), number)


def job_view(raw, display, *, sidecar=None, plugin=False, wanted=None, question_id="", deadline=None,
             needs_input=False):
    """A plugin replaces a single JSON document. Project only on a new stamp.
    When asked for output, replay the same join against the owned document.
    """
    view = Events(raw["id"], display)
    if private(raw):
        return result() if wanted else view
    start = _ms(raw.get("startedAt")) or _ms(raw.get("createdAt"))
    if plugin:
        latest = _number(raw.get("turnCount")) or 1
        events, first_at, brief, commands, files = _turn_data(raw, start, latest)
        raw = _current(raw, events, start)
    req = obj(raw.get("request"))
    if private(req):
        req = {}
    sources = [sidecar or {}, obj(raw.get("result")), obj(raw.get("report")), raw]
    sources = [s for s in sources if not private(s)]
    def first(name):
        return next((s[name] for s in sources if s.get(name) is not None), None)

    cwd = req.get("cwd") or raw.get("cwd") or raw.get("workspaceRoot")
    role = (obj(raw.get("roundtable")).get("persona") or obj(req.get("roundtable")).get("persona")
            or req.get("persona") or raw.get("role") or req.get("role") or raw.get("agentType")
            or req.get("agentType") or raw.get("preset") or req.get("preset"))
    view.info = fields(role=clean(role, 120), sandbox=clean(first("sandbox") or req.get("sandbox"), 100),
                       folder=clean(display.path(cwd), 1024), queued=raw.get("status") == "queued",
                       **usage(obj(first("usage"))))
    turn = 1
    adopted = plugin and len(array(raw.get("conversationRoots"))) > 1
    if plugin:
        if adopted:
            turn = latest
            if events and private(events[0]):
                brief = None
        elif latest > 1 and not any(e.get("type") == "started" for e in events):
            # The surviving suffix may start in the middle of a later turn.
            turn = max(1, latest - sum(e.get("type") == "continued" for e in events))
            if turn != 1:
                brief = None
    else:
        events = [obj(e) for e in array(raw.get("activity"))[-500:]]
        first_at, brief = start, req.get("prompt")
        commands, files = array(first("commandExecutions")), array(first("touchedFiles"))
    if prompt := clean(brief):
        view.info["brief"] = prompt
        view.emit("brief", "brief", prompt, first_at, turn)
    view.current = current_item(raw, display, cwd)
    commands = [c for c in commands if isinstance(c, dict) and not private(c)]
    if first("commandExecutions") is not None or raw.get("commandsRan") is not None:
        checks = [outcome(c) for c in commands]
        view.info.update(commands=len(checks), failedCommands=sum(c.get("state") == "failed" for c in checks))
    evidence = {string(c.get("id") or c.get("itemId") or c.get("callId")): c for c in commands}
    evidence.pop("", None)
    paired, occurrences = defaultdict(deque), defaultdict(int)
    calls, posted, observed = set(), {}, []
    aliases = {}
    if not plugin:
        for q in map(obj, [*array(raw.get("questionHistory"))[-100:], raw.get("pendingQuestion")]):
            if not private(q) and valid_id(q.get("callId")) and valid_id(_question_id(q)):
                aliases[q["callId"]] = _question_id(q)
    selected = ("", False)
    for i, e in enumerate(events):
        if private(e):
            continue
        typ = string(e.get("type"))
        at = _ms(e.get("at") or e.get("ts"))
        if typ in ("started", "continued"):
            turn = _number(e.get("turnNumber")) or (turn + 1 if typ == "continued" else turn)
            if at:
                view.rounds[turn] = dict(startedAt=at)
            if typ == "continued" and (prompt := clean(e.get("prompt"))):
                view.info["brief"] = prompt
                if not adopted:
                    view.emit(f"brief/{turn}", "brief", prompt, at, turn)
            continue
        if typ in ("turn_completed", "turn_failed", "turn_cancelled"):
            view.rounds.setdefault(turn, {}).update(fields(endedAt=at or None, state={
                "turn_completed": "done", "turn_failed": "failed", "turn_cancelled": "stopped"}[typ]))
            continue
        kind, text, extra = _activity(e, display, cwd)
        if not kind:
            continue
        call = string(e.get("callId") or e.get("itemId") or e.get("id"))
        content = fingerprint(text)
        key = (turn, kind, call) if call else (turn, kind, at, content)
        if not call:
            occurrences[key] += 1
            key += (occurrences[key],)
        if kind in ("answer", "question"):
            qid = string(e.get("questionId") or e.get("callId") or e.get("id"))
            qid = aliases.get(qid, qid)
            if kind == "answer" and not valid_id(qid):
                continue
            if valid_id(qid):
                key = (turn, kind, qid)
            if kind == "question":
                extra.update(state="stopped", options=extra.get("options", []))
        if kind == "edit":
            observed.extend(_edited(e))
        ref = None
        if kind in ("command", "tool", "edit"):
            if call:
                calls.add(call)
            pending = paired[turn, kind, call or content]
            cmd = evidence.get(call, {}) if kind == "command" else {}
            masked = kind == "command" and (sensitive(text) or sensitive(command(cmd.get("command"))))
            start_event = typ.endswith("_start") or e.get("lifecycle") == "started"
            if start_event:
                pending.append((key, at, masked))
                extra["state"] = "running"
            else:
                extra.update(outcome(cmd) | outcome(e))
                if pending:
                    key, began, hidden = pending.popleft()
                    masked |= hidden
                    extra.update(fields(endedAt=at or None))
                    at = began or at
                body, truncated = _body(e)
                if not body:
                    body, truncated = _body(cmd)
                if body:
                    ref = i
                    extra["revision"] = fingerprint(body) + ("+" if truncated else "")
                if kind == "command" and not extra.get("state") and plugin:
                    extra["state"] = "ok" if e.get("status") == "completed" else None
            if kind == "command":
                text = "Bash" if masked else _command(text[:4096])
                if text == "Bash":
                    ref = None
        row = view.emit(key, kind, text, at, turn, ref=ref, **extra)
        if wanted and row and row["id"] == wanted:
            selected = (body, truncated) if row["more"] else ("", False)
        if row and kind in ("question", "answer") and valid_id(qid):
            posted[turn, kind, qid] = row
    if wanted:
        return result(*selected) if wanted in view.refs else result()

    turn = latest if plugin else turn
    ended = _ms(raw.get("completedAt") or raw.get("endedAt") or raw.get("finishedAt"))
    needs_input = needs_input or raw.get("status") == "needs_input" or (ended and any(
        s.get("status") == "needs_input" or s.get("workerStatus") == "needs_input" for s in sources))
    _questions(view, raw, plugin, adopted, turn, calls, posted, question_id, deadline, needs_input)
    if not adopted:
        for i, steer in enumerate(map(obj, array(raw.get("steers"))[-100:])):
            if not private(steer) and not any(e.get("type") in ("steer", "steered") for e in events):
                view.emit(("steer", i), "steer", steer.get("message") or steer.get("text"),
                          _ms(steer.get("createdAt")), turn)
    if "commands" not in view.info:
        checks = [r for r in view.rows.values() if r["kind"] == "command" and r.get("state") in ("ok", "failed")]
        if checks:
            view.info.update(commands=len(checks), failedCommands=sum(c["state"] == "failed" for c in checks))
    if any(s.get("changedFilesShared") for s in sources):
        files = []
    if not adopted and (not plugin or latest == 1):
        for item in map(obj, array(raw.get("completedItems"))):
            if item.get("type") in ("fileChange", "edit", "file_change", "patch", "apply_patch"):
                observed.extend(_edited(item))
    if view.info.get("sandbox") != "read-only" and (files or observed):
        view.info["files"] = paths(display, [*files, *observed], cwd, confirmed=True)
    reports = [obj(s.get("structured")) or s for s in (sources if plugin else sources[:-1])]
    reports = [s for s in reports if not private(s)]
    summary = next((s for source in reports if (s := clean(source.get("summary"), 65536))), "")
    if summary and (ended or raw.get("status") in ("completed", "done", "failed", "blocked", "needs_input")):
        view.info["summary"] = summary[:300]
        last = next(reversed(view.rows.values()), {})
        if last.get("kind") == "message" and last["text"] == summary:
            last["kind"] = "report"
        else:
            view.emit(("report", turn), "report", summary, ended, turn)
    if needs_input:
        for source in reports:
            if source.get("question") and (q := question(source)):
                q.pop("expiresAt", None)
                q["state"] = "running"
                view.info["question"] = q
                view.pending_question = view.emit(("request", turn), "question", at=ended, turn=turn, **q)
                break
    return view
