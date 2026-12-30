"""Observe already-owned native rows while the crew readers advance their offsets."""
from collections import deque

from crew import _MB, _command, _decode, _ms, _number, _parts
from crew_live_events import Events, clean, fields, fingerprint, outcome, paths, plan, private, question, result, sensitive, usage
from feed import FeedUnavailable, agy, claude, codex
from feed._files import digest, valid_id
from feed._shared import array, command, obj, string, tool


def _hidden(record):
    return private(record) or any(private(obj(part)) for part in array(record.get("content")))


def _questions(item, args):
    # The feed abbreviates titles and labels. Retain only the vetted fields.
    if item.get("kind") == "question" and args.get("questions"):
        item["questions"] = [question(q | dict(text=q.get("text") or q.get("title") or q.get("header")))
                             for q in map(obj, array(args["questions"])[:32])]


class Native(Events):
    def __init__(self, ident, display, meta=None):
        super().__init__(ident, display)
        if meta:
            self.info.update(fields(folder=clean(display.path(meta.get("cwd")), 1024),
                                    role=clean(meta.get("agent_role"), 100)))

    def reset(self):
        super().reset()
        self.assignments, self.sent, self.seen = {}, {}, deque(maxlen=128)
        self.pending, self.edits = {}, {}
        self.totals = {}
        self.steps = {}

    @staticmethod
    def hidden(row):
        p = obj(row.get("payload"))
        return _hidden(row) or _hidden(p) or _hidden(obj(p.get("item")))

    def assignment(self, call, message):
        self.assignments[call] = clean(message)
        if len(self.assignments) > 200:
            self.assignments.pop(next(iter(self.assignments)))

    def dispatch(self, item, children, at):
        key = string(item.get("id"))
        body = self.assignments.pop(key, "") or clean(item.get("prompt"))
        if not body:
            return
        ids = [item.get("agent_thread_id"), *array(item.get("receiver_thread_ids"))]
        for child in ids:
            if valid_id(child) and child in children and children[child].rounds:
                turn = children[child].rounds
                self.sent[child] = (body, at, turn)

    def _start(self, turn, at):
        if turn not in self.rounds:
            if self.rounds:
                self.edits.clear()
                self.pending.clear()
                self.seen.clear()
                for key in ("commands", "failedCommands", "unresolvedCommands", "files"):
                    self.info.pop(key, None)
            self.rounds[turn] = fields(startedAt=at or None)
            if len(self.rounds) > 100:
                del self.rounds[next(iter(self.rounds))]

    def evidence(self):
        return {k: self.info[k] for k in ("commands", "failedCommands", "unresolvedCommands") if k in self.info}

    def _item(self, item, key, turn, at, ref=None, raw=None, original=""):
        raw = raw or {}
        kind = item.get("kind")
        text = item.get("text") or item.get("label")
        state = item.get("state")
        extra = outcome(raw)
        if state in ("running", "ok", "failed"):
            extra.update(state=state)
        if kind == "tool" and item.get("tool") == "run":
            kind = "command"
            original = original or string(item.get("sub"))
            if not key:
                key = (kind, at, fingerprint(original))
            previous = self.pending.get(key)
            if item.get("masked") or (previous and previous[0].get("masked")) or sensitive(original):
                item = dict(item, masked=True, sub="Bash")
            text = _command(item.get("sub"))
            if text == "Bash":
                ref = None
        elif kind == "edit":
            if files := paths(self.display, item.get("files", [])):
                extra["files"] = files
                if state == "ok":
                    for f in files:
                        if len(self.edits) < 200:
                            self.edits[f["path"]] = f
                    self.info["files"] = list(self.edits.values())
        elif kind == "question":
            extra["state"] = "running" if state == "running" else "answered" if state == "ok" else "stopped"
        elif kind not in ("message", "report", "tool", "plan", "notice", "brief", "answer"):
            return
        if kind == "brief":
            if text := clean(text):
                self.info["brief"] = text
        if kind in ("message", "report") and self.rows:
            prev = next(reversed(self.rows.values()))
            if prev["kind"] == kind and prev["text"] == text and prev["round"] == turn:
                return
        if kind in ("tool", "command", "edit", "question", "plan"):
            if kind == "command" and key not in self.seen:
                # Count the call once, even if there is never a tool_result.
                if key not in self.pending:
                    self.info["commands"] = self.info.get("commands", 0) + 1
                    self.info["unresolvedCommands"] = self.info.get("unresolvedCommands", 0) + 1
                    self.info.setdefault("failedCommands", 0)
                if state in ("ok", "failed"):
                    self.seen.append(key)
                    self.info["unresolvedCommands"] -= 1
                    self.info["failedCommands"] += int(state == "failed")
            if state == "running":
                self.pending[key] = (item, at, turn)
                if len(self.pending) > 200:
                    del self.pending[next(iter(self.pending))]
            else:
                old = self.pending.pop(key, None)
                if old:
                    extra["endedAt"] = at or None
                    at = old[1]
                    turn = old[2]
        if kind == "question":
            for i, q in enumerate(item.get("questions", [])):
                if q:
                    self.emit((turn, key, i), kind, q.get("text") or q.get("title"), at, turn,
                              options=q.get("options", []), expiresAt=q.get("expiresAt"), **extra)
            return
        if ref and item.get("more"):
            extra["revision"] = ref[2] if len(ref) == 3 else fingerprint(str(raw))
        return self.emit((turn, key), kind, text, at, turn, ref=ref if item.get("more") else None, **extra)

    def claude(self, row, transcript, pos):
        msg, at = obj(row.get("message")), _ms(row.get("timestamp"))
        turn = transcript.round
        if private(row) or private(msg) or row.get("isMeta"):
            return
        if row.get("type") == "assistant":
            self._start(turn, transcript.round_at or transcript.start)
            if transcript.final:
                self.rounds[turn].update(fields(endedAt=at or None, state="done"))
            if counts := usage(obj(msg.get("usage"))):
                key = string(msg.get("id")) or pos
                prior = self.totals.get(key, {})
                for name, value in counts.items():
                    self.info[name] = self.info.get(name, 0) + value - prior.get(name, 0)
                self.totals[key] = counts
                if len(self.totals) > 128:
                    del self.totals[next(iter(self.totals))]
            for i, block in enumerate(_parts(msg.get("content"))):
                if private(block):
                    continue
                key = string(block.get("id"))
                if block.get("type") == "text":
                    self.emit((pos, i), "report" if transcript.final else "message", block.get("text"), at, turn)
                elif block.get("type") == "tool_use":
                    name, args = string(block.get("name")), obj(block.get("input"))
                    if private(args):
                        continue
                    if name == "TodoWrite":
                        steps = plan(args)
                        self.emit(key or (pos, i), "plan", "\n".join(s["text"] for s in steps), at, turn, steps=steps)
                        continue
                    item = tool(self.display, name, args)
                    _questions(item, args)
                    if item.get("tool") == "other":
                        item["label"] = name
                    if item.get("kind") == "edit":
                        item["files"] = paths(self.display, [args.get("file_path")])
                    if not key and item.get("tool") != "run":
                        key = (pos, i)
                    self._item(dict(item, state="running"), key, turn, at,
                               original=command(args.get("command") or args.get("cmd")))
        elif row.get("type") == "user":
            for i, block in enumerate(_parts(msg.get("content"))):
                if _hidden(block) or private(obj(row.get("toolUseResult"))):
                    continue
                if block.get("type") == "text" and not self.rows and not row.get("isSynthetic"):
                    self._item(dict(kind="brief", text=block.get("text")), pos, turn, at)
                key = string(block.get("tool_use_id"))
                if block.get("type") != "tool_result" or key not in self.pending:
                    continue
                old, _, number = self.pending[key]
                data = obj(row.get("toolUseResult"))
                try:
                    part = claude._result(self.display, block, data, False, claude._declined(row))
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
                # Never mistake arbitrary tool results (a file read, for instance)
                # for output of a command.
                ref = (pos, i) if old.get("tool") == "run" else None
                item = old | part.data
                if ref and item.get("more"):
                    ref = (*ref, fingerprint(str((data, block))))
                self._item(item, key, number, at, ref, data)
                for j, answer in enumerate((part.answers or {}).values()):
                    self.emit((key, j), "answer", answer, at, number)

    def codex(self, row, log, at, pos):
        if self.hidden(row):
            return
        p = obj(row.get("payload"))
        turn = max(log.rounds, 1)
        sub = p.get("type")
        if row.get("type") == "turn_context":
            self.info.update(fields(folder=clean(self.display.path(p.get("cwd")), 1024),
                                    sandbox=clean(obj(p.get("sandbox_policy")).get("type"), 100)))
            return
        if sub == "task_started":
            self._start(turn, at)
            return
        if sub in ("task_complete", "turn_aborted", "error", "task_error", "turn_error"):
            self.rounds.setdefault(turn, {}).update(fields(endedAt=log.end or None, state=log.state))
        if sub == "token_count":
            self.info.update(usage(obj(obj(p.get("info")).get("total_token_usage"))))
            return
        if sub == "agent_message":
            if row.get("type") == "response_item" and p.get("recipient") == log.path:
                body = "".join(string(obj(x).get("text")) for x in array(p.get("content"))
                               if obj(x).get("type") == "input_text")
                if body.startswith("Message Type: NEW_TASK"):
                    self._item(dict(kind="brief", text=body.partition("\nPayload:")[2]), pos, turn, at)
            elif row.get("type") == "event_msg" and p.get("phase") in (None, "commentary", "final_answer"):
                self._item(dict(kind="report" if p.get("phase") == "final_answer" else "message",
                                text=p.get("message")), pos, turn, at)
            return
        try:
            event = codex.decode(row, (0, pos), self.display, log.sid)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return
        if not event or not event.parts:
            return
        part = event.parts[0]
        item, key = part.data, part.key
        if item.get("kind") == "assistant":
            if event.provisional:
                return
            item = dict(item, kind="report" if event.final else "message")
        if part.result:
            if key not in self.pending:
                return
            item = self.pending[key][0] | item
        raw = obj(p.get("item")) or p
        args = codex._object(raw.get("arguments") or raw.get("action") or raw)
        if private(args):
            return
        _questions(item, args)
        if not key and item.get("tool") != "run":
            key = pos
        self._item(item, key, turn, at, (pos, 0), raw, command(args.get("command") or args.get("cmd")))
        for j, answer in enumerate((part.answers or {}).values()):
            self.emit((key, j), "answer", answer, at, turn)

    def trajectory(self, db):
        # Hold one read snapshot while validating the old prefix and decoding
        # the suffix. SQLite may rewrite any step, including a completed one.
        db.execute("begin")
        if (db.execute("pragma user_version").fetchone() != (1,)
                or db.execute("select cascade_id from trajectory_meta limit 2").fetchall() != [(self.ident,)]):
            return
        rows = db.execute("select idx, step_type, status, step_format, length(step_payload) "
                          "from steps order by idx desc limit ?", (MAX_STEPS,)).fetchall()
        rows = [(idx, kind, status, size) for idx, kind, status, fmt, size in reversed(rows)
                if kind in (agy.PLANNER, agy.GENERIC, agy.ERROR) and not fmt and size and 0 < size <= _MB]
        # A rewrite or deletion can also invalidate joins, counts and pending
        # commands. Rebuild the bounded window only if it is no longer a prefix.
        if (list(self.steps) != [r[0] for r in rows[:len(self.steps)]]
                or any(self.steps[idx] != (kind, status, digest(_payload(db, idx, size)))
                       for idx, kind, status, size in rows[:len(self.steps)])):
            self.reset()
        for idx, kind, status, size in rows[len(self.steps):]:
            data = _payload(db, idx, size)
            checksum = digest(data)
            self.steps[idx] = kind, status, checksum
            try:
                step, _ = agy._decode(self.display, idx, kind, status, data, 0)
                masked = _masked_calls(data, kind) if step.calls else set()
            except FeedUnavailable:
                continue
            for item in step.items:
                if item["kind"] == "assistant":
                    item = dict(item, kind="report" if not step.calls and status == 3 else "message")
                if item["id"] in masked:
                    item = dict(item, masked=True)
                ref = (idx, item["id"], checksum)
                self._item(item, item["id"], 1, item.get("at") or step.updated, ref)
        return self


MAX_STEPS = 512


def _payload(db, idx, size):
    with db.blobopen("steps", "step_payload", idx, readonly=True) as blob:
        return blob.read(size)


def _masked_calls(data, kind):
    """The public feed keeps only a short command label. Check both the
    planner's arguments and the executed CommandLine in the typed result."""
    envelope = agy.Message(data)
    meta = envelope.child(5)
    generic = kind == agy.GENERIC
    calls = [meta.child(4)] if generic else envelope.child(20).many(7, 256)
    masked = set()
    for call in calls:
        name = call.text(2)
        if name != "run_command" and not name.endswith("_bash"):
            continue
        args = codex._object(call.text(3))
        original = command(args.get("CommandLine") or args.get("command"))
        executed = ""
        if generic and name == "run_command":
            executed = envelope.child(140).child(2).child(6).child(2).text(6)
        if private(args) or sensitive(original) or sensitive(executed):
            masked.add(f"call:{meta.text(12)}:{call.text(1)}")
    return masked


def agy_output(db, display, sid, ref):
    idx, expected, checksum = ref
    db.execute("begin")
    if db.execute("select cascade_id from trajectory_meta limit 2").fetchall() == [(sid,)]:
        row = db.execute("select step_type,status,step_format,length(step_payload) from steps where idx=?",
                         (idx,)).fetchone()
        if row and row[0] == agy.GENERIC and not row[2] and 0 < row[3] <= _MB:
            data = _payload(db, idx, row[3])
            if digest(data) == checksum:
                step, text = agy._decode(display, idx, row[0], row[1], data, 0, True)
                if any(i.get("id") == expected and i.get("tool") == "run" for i in step.items):
                    return result(text)
    return result()


def native_output(stream, ref, display, sid, agent=None):
    pos, index = ref[:2]
    stream.seek(pos)
    row = _decode(stream.readline(2 * _MB + 1))
    if Native.hidden(row):
        return result()
    if agent:
        if (row.get("type") == "user" and row.get("sessionId", sid) == sid
                and row.get("agentId", agent) == agent):
            message, data = obj(row.get("message")), obj(row.get("toolUseResult"))
            blocks = _parts(message.get("content"))
            if (not private(message) and not private(data) and index < len(blocks)
                    and not _hidden(blocks[index]) and blocks[index].get("type") == "tool_result"):
                return result(claude._result(display, blocks[index], data, True, False).body)
    else:
        event = codex.decode(row, (0, pos), display, sid, True)
        if event and event.parts:
            body = event.parts[0].body
            item = obj(obj(row.get("payload")).get("item"))
            if item.get("type") == "CommandExecution" and body:
                error = display.clean(string(item.get("stderr")))
                if error and not body.endswith(error):
                    body += ("" if body.endswith("\n") else "\n") + error
            return result(body)
    return result()
