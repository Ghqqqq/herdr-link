"""Claude Code transcript projection. Never treat a result as user text, nor an attachment
other than a message which was queued while Claude worked."""
import json

from ._pictures import collect
from ._shared import (Event, Part, answers, array, change, file_label, human, notice, obj, prefix_only, state,
                      string, timestamp, tool)


class Titles:
    """Keep the latest explicit rename ahead of all generated suggestions."""
    WINDOW = 1024 * 1024

    def __init__(self, sid, display):
        self.sid = sid
        self.display = display
        self.rank = (0, -1)
        self.value = None
        self.end = 0

    def observe(self, row, offset):
        if row.get("sessionId", self.sid) != self.sid or row.get("isSidechain"):
            return
        custom = row["type"] == "custom-title"
        rank = (int(custom), offset)
        if rank > self.rank:
            title = self.display.title(row.get("customTitle" if custom else "aiTitle"))
            if title:
                self.rank, self.value = rank, title

    def lookup(self, log, end):
        # An initial open samples both ends. Poll and paging also call observe,
        # so a title stays known even after it scrolls out of the tail window.
        if end > self.end:
            start = self.end
            if end - start > 2 * self.WINDOW:
                self._scan(log, start, start + self.WINDOW)
                start = end - self.WINDOW
            self._scan(log, start, end)
            self.end = end
        return self.value

    def _scan(self, log, start, end):
        data = log.read(start, end)
        if b'-title"' not in data:
            return
        offset = start
        for line in data.split(b"\n")[:-1]:
            if b'-title"' in line:
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    # The normal record reader counts malformed transcript rows.
                    pass
                else:
                    if obj(row).get("type") in ("ai-title", "custom-title"):
                        self.observe(row, offset)
            offset += len(line) + 1


def _patch(result):
    hunks = []
    for patch in array(result.get("structuredPatch")):
        patch = obj(patch)
        lines = [s for s in array(patch.get("lines")) if isinstance(s, str)]
        if not lines:
            continue
        old = int(patch["oldStart"])
        new = int(patch["newStart"])
        minus = sum(s.startswith((" ", "-")) for s in lines)
        plus = sum(s.startswith((" ", "+")) for s in lines)
        hunks.append(f"@@ -{old},{minus} +{new},{plus} @@\n")
        hunks.extend(line.rstrip("\n") + "\n" for line in lines)
    return "".join(hunks)


def _declined(row):
    # A policy denial can also happen before execution. Require evidence of
    # a personal decision, independent of the text or language of the error.
    if row.get("toolDenialByPerson") is True or row.get("toolDenialKind") in (
            "user-rejected", "user-declined", "user-cancelled", "user-canceled"):
        return True
    permission = row.get("permissionDecision")
    source = string(obj(permission).get("source"))
    decision = string(obj(permission).get("decision", permission)).lower()
    return (not source or source.startswith("user")) and decision in (
        "reject", "rejected", "decline", "declined", "deny", "denied", "cancel", "cancelled", "canceled")


def _images(blocks, path):
    def sources():
        for i, block in enumerate(blocks):
            if obj(block).get("type") == "image":
                source = obj(block.get("source"))
                if source.get("type") == "base64":
                    yield (*path, i, "source", "data"), source.get("data"), False
    return collect(sources())


def _link(origin):
    return (origin.get("kind") == "plugin" and origin.get("name") == "herdr-link"
            and origin.get("asUser") is True)


def queued_command(row):
    queued = obj(row.get("attachment"))
    if queued.get("type") != "queued_command" or row.get("isMeta") or queued.get("isMeta"):
        return None, [], {}
    author = obj(queued.get("origin", row.get("origin")))
    mode = queued.get("commandMode")
    if mode == "task-notification" and author.get("kind") not in (None, "task-notification"):
        return None, [], {}
    prompt = queued.get("prompt")
    blocks = [{"type": "text", "text": prompt}] if isinstance(prompt, str) else array(prompt)
    return mode, blocks, author


def _result(display, part, result, detail, declined):
    key = string(part.get("tool_use_id"))
    failed = part.get("is_error") or result.get("isError")
    status = "cancelled" if declined or result.get("interrupted") else "failed" if failed else "ok"
    if status == "ok" and result.get("backgroundTaskId"):
        status = "running"
    data = {"state": state(status, result.get("exitCode", result.get("exit_code")))}
    update = Part(data, key, result=True, background=bool(result.get("backgroundTaskId")))
    if result.get("filePath") and (result.get("structuredPatch") or "content" in result):
        op = "create" if result.get("type") in ("create", "add") or (
            not result.get("structuredPatch") and result.get("originalFile") is None) else "update"
        file, body = change(display, result["filePath"], op, _patch(result),
                            string(result.get("content")), detail=detail)
        data.update(kind="edit", tool="edit", label=file_label(file["path"]),
                    files=[file], more=bool(file["add"] or file["del"]))
        update.body = body
    elif result.get("answers"):
        update.answers = answers(display, result, result)
        if not update.answers:
            update.answers = {display.short(k, 1024): display.short(v, 1024)
                              for k, v in obj(result["answers"]).items() if isinstance(v, str)}
    else:
        # Only command items may expose tool_result.content. The join enforces this.
        output = [string(result.get(k)) for k in ("stdout", "stderr")]
        if not any(output):
            content = part.get("content")
            output = [string(content)] if isinstance(content, str) else [
                string(obj(c).get("text")) for c in array(content) if obj(c).get("type") == "text"]
        if any(output):
            data["more"] = True
            if detail:
                update.truncated = prefix_only(result) or prefix_only(part)
                update.body = display.clean("\n".join(s for s in output if s))
    return update


def unknown_step(row, sid):
    return (row.get("sessionId", sid) == sid and not row.get("isSidechain") and not row.get("isMeta")
            and row["type"] != "api-request-blob" and any(k in row for k in ("message", "content", "text")))


def decode(row, pos, display, sid, detail=False, *, workers):
    kind = row.get("type")
    if row.get("sessionId", sid) != sid or row.get("isSidechain"):
        return None
    if kind not in ("user", "assistant", "system", "attachment", "progress", "call-started"):
        return None
    uid = string(row.get("uuid"))
    event = Event(pos, uid=uid, turn=string(row.get("turnId")))
    if uid and ("parentUuid" in row or "logicalParentUuid" in row):
        event.parent = string(row.get("logicalParentUuid") or row.get("parentUuid"))
    at = timestamp(row)
    message = obj(row.get("message"))

    def add(data, index=0, key=""):
        data["id"] = f"{uid or key or pos[1]}:{index}"
        if at is not None:
            data["at"] = at
        event.parts.append(Part(data, key))

    def pasted(blocks, path, author):
        if len(event.parts) > 1:
            seen = set()
            for i, part in enumerate(event.parts):
                text = "\n".join(line.rstrip() for line in part.data["text"].splitlines()).strip()
                part.data["_combined"] = (i, _link(author), text in seen)
                seen.add(text)
        pictures = _images(blocks, path)
        if not pictures:
            return
        # A paste belongs to the prompt, even when the image block precedes
        # its text. Preserve the existing block index and text verbatim.
        if not event.parts:
            if any(string(obj(block).get("text")).strip() for block in blocks):
                return  # filtered instructions cannot turn into a picture-only prompt
            add({"kind": "user", "text": ""}, pictures[0].path[-3])
        event.parts[0].pictures = pictures

    def add_call(name, args, key, index=0):
        if name in ("Agent", "Task", "SendMessage"):
            data = workers.call(name, args, key)
            if data is None:
                return
        else:
            data = tool(display, name, args, detail=detail)
        add(dict(data, state="running"), index, key)

    def add_notices(blocks):
        for index, block in enumerate(blocks):
            if obj(block).get("type") == "text":
                part = workers.notification(string(block.get("text")), detail)
                if part:
                    part.data.setdefault("id", f"{uid or pos[1]}:{index}")
                    if at is not None:
                        part.data["at"] = at
                    event.parts.append(part)

    if kind == "system":
        if row.get("subtype") == "turn_duration":
            event.state = "idle"
            event.finished = True
        elif row.get("subtype") == "compact_boundary":
            add(notice("compacted"))
        elif row.get("subtype") in ("api_error", "error"):
            event.state = "idle"
            add(notice("error", row))
        return event
    if kind == "attachment":
        # What reaches Claude in the middle of a turn has no user row. It is
        # recorded only here, with the time at which it was sent.
        mode, blocks, author = queued_command(row)
        if mode == "task-notification":
            add_notices(blocks)
        elif mode == "prompt" and (author.get("kind") in (None, "human") or _link(author)):
            for index, block in enumerate(blocks):
                text = string(obj(block).get("text"))
                if obj(block).get("type") == "text" and human(text):
                    add(display.message("user", text), index)
            pasted(blocks, ("attachment", "prompt"), author)
            if event.parts:
                event.steer = True
                event.state = "working"
        return event
    if kind == "progress":
        return event
    if row.get("isApiErrorMessage"):
        add(notice("error", row))
        event.state = "idle"
        return event
    result = obj(row.get("toolUseResult"))
    if row.get("interruptedMessageId") or result.get("interrupted"):
        event.interrupt = True
        event.state = "idle"
        add(notice("interrupted"), "interrupted")
    if row.get("isVirtual") or row.get("isCompactSummary"):
        return event
    content = message.get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else array(content)
    if kind == "user" and obj(row.get("origin")).get("kind") == "task-notification":
        add_notices(blocks)
        return event
    if row.get("isMeta"):
        return event
    if kind == "call-started":
        event.provisional = True
        key = string(row.get("toolUseId"))
        if key:
            add_call(row.get("name"), obj(row.get("input")), key)
            event.state = "working"
        return event

    if kind == "user":
        results = [(i, b) for i, b in enumerate(blocks) if obj(b).get("type") == "tool_result"]
        if results or "toolUseResult" in row:
            for i, part in results:
                if part.get("tool_use_id"):
                    workers.result(string(part["tool_use_id"]), result)
                    update = _result(display, part, result, detail, _declined(row))
                    update.pictures = _images(array(part.get("content")), ("message", "content", i, "content"))
                    event.parts.append(update)
            return event
        origin = obj(row.get("origin"))
        if (event.interrupt or ("origin" in row and origin.get("kind") != "human" and not _link(origin))
                or row.get("rowSource") in ("hook", "task-notification", "system-reminder")
                or row.get("promptSource") in ("hook", "task-notification", "system-reminder")
                or row.get("isVisibleInTranscriptOnly") or row.get("sourceToolUseID")
                or message.get("role", "user") != "user"):
            return event
    for index, block in enumerate(blocks):
        b = obj(block)
        if b.get("type") == "text":
            text = string(b.get("text"))
            if text.strip() and (kind == "assistant" or human(text)):
                add(display.message(kind, text), index)
        elif kind == "assistant" and b.get("type") == "tool_use" and string(b.get("id")):
            add_call(b.get("name"), obj(b.get("input")), b["id"], index)
    if kind == "user":
        pasted(blocks, ("message", "content"), origin)
        event.begins = bool(event.parts)
    if event.parts and not event.interrupt:
        event.state = "working"
    if message.get("stop_reason") == "end_turn":
        event.state = "idle"
        event.finished = True
    return event
