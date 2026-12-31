"""Codex rollout projection. Compacted history and reasoning never enter the feed."""
from collections import OrderedDict
from datetime import datetime
import json
import os
import re
import stat
from threading import Lock

from ._files import identity, valid_id
from ._pictures import collect
from ._shared import (Event, Part, answers, array, change, file_label, human, notice, obj, prefix_only, questions, state,
                      string, timestamp, tool)


_indexes = OrderedDict()
_index_lock = Lock()


def _index_stamp(info):
    return identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns


def index_titles(path, display):
    # History and every feed read on separate threads. Publish one complete
    # generation per root, never a partially read rename.
    with _index_lock:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not a session index")
        stamp = _index_stamp(info)
        cached = _indexes.get(path)
        if cached and cached[0] == stamp:
            _indexes.move_to_end(path)
            return cached[1]
        newest, titles = {}, {}
        previous = None
        with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as index:
            for line in index:
                if line == previous or not line.endswith(b"\n"):
                    continue
                previous = line
                row = _object(line)
                sid, updated = row.get("id"), row.get("updated_at")
                if not valid_id(sid):
                    continue
                try:
                    when = (datetime.fromisoformat(updated).timestamp()
                            if isinstance(updated, str) else float(updated))
                except (TypeError, ValueError, OSError, OverflowError):
                    when = 0
                if sid not in newest or when >= newest[sid]:
                    newest[sid] = when
                    titles[sid] = display.title(row.get("thread_name"))
            if _index_stamp(os.fstat(index.fileno())) != stamp:
                raise OSError("session index changed")
        _indexes[path] = stamp, titles
        _indexes.move_to_end(path)
        if len(_indexes) > 8:
            _indexes.popitem(last=False)
        return titles


def _object(value):
    if isinstance(value, (bytes, str)):
        try:
            return obj(json.loads(value))
        except (ValueError, RecursionError):
            return {}
    return obj(value)


def _text(content, role):
    if isinstance(content, str):
        return content if role == "assistant" else _reply(content) if human(content) else ""
    kinds = ("text", "Text", "input_text") if role == "user" else ("text", "Text", "output_text")
    pieces = [string(obj(p).get("text")) for p in array(content) if obj(p).get("type") in kinds]
    text = "\n".join(s for s in pieces if s and (role == "assistant" or human(s)))
    return _reply(text) if role == "user" else text


def _reply(text):
    """What the user answered to questions, without the envelope Codex puts around it."""
    found = re.fullmatch(r"\s*<(send_user_message_question_reply)>\s*(\[.*\])\s*</\1>\s*", text, re.S)
    try:
        given = [string(obj(a).get("answer")) for a in array(json.loads(found[2]))] if found else []
    except (ValueError, RecursionError):
        given = []
    return "\n".join(a for a in given if a) or text


def _files(item, display, detail):
    files, bodies = [], []
    for path, record in obj(item.get("changes")).items():
        d = obj(record)
        op = {"add": "create", "create": "create", "delete": "delete",
              "update": "update", "move": "move"}.get(d.get("type"))
        if op is None:
            continue
        file, body = change(display, path, op, string(d.get("unified_diff")),
                            string(d.get("content")), d.get("move_path"), detail)
        files.append(file)
        if body:
            bodies.append(body)
    if files:
        label = file_label(files[0]["path"])
        more = any(f["add"] or f["del"] or f["op"] == "move" for f in files)
        return Part({"kind": "edit", "tool": "edit", "label": label,
                     "files": files, "more": more}, body="".join(bodies))


def _images(blocks, path):
    return collect(((*path, i, "image_url"), block.get("image_url"), True)
                   for i, block in enumerate(array(blocks)) if obj(block).get("type") == "input_image")


def _pasted(message, path, text):
    content = message.get("content")
    if not text.strip() and any(string(obj(block).get("text")).strip() for block in array(content)):
        return ()  # the message only contained filtered instructions
    return _images(content, (*path, "content"))


def _generated(item, path):
    pictures = collect([((*path, "result"), item.get("result"), False)])
    if pictures:
        key = string(item.get("call_id")) or string(item.get("id"))
        return Part(dict(kind="tool", tool="other", label="生成图片", state=state(item.get("status"))),
                    key, pictures=pictures)


def _item(item, display, detail, started):
    kind = item.get("type")
    if kind in ("UserMessage", "AgentMessage"):
        role = "user" if kind == "UserMessage" else "assistant"
        if role == "user" and "origin" in item and obj(item["origin"]).get("kind") != "human":
            return None
        if role == "assistant" and item.get("phase") not in (None, "commentary", "final_answer"):
            return None
        text = _text(item.get("content", item.get("text")), role)
        pictures = _pasted(item, ("payload", "item"), text) if role == "user" else ()
        blocks = array(item.get("content"))
        local = (role == "user" and item.get("id") and any(obj(b).get("type") == "local_image" for b in blocks)
                 and not any(string(obj(b).get("text")).strip() for b in blocks))
        if text.strip() or pictures or local:
            data = display.message(role, text)
            # The bridge marks what it sends. A terminal gives ids as well.
            client = string(item.get("client_id") or item.get("clientId")).removeprefix("herdr-link:")
            if role == "user" and 8 <= len(client) <= 64:
                data["_client"] = client
            return Part(data, pictures=pictures)
        return None
    if kind == "ImageGeneration":
        return _generated(item, ("payload", "item"))
    if kind == "ContextCompaction":
        return Part(notice("compacted"))
    if kind in ("Error", "ErrorMessage"):
        return Part(notice("error", item))
    code = item.get("exit_code")
    if kind == "FileChange":
        part = _files(item, display, detail)
    elif kind in ("CommandExecution", "McpToolCall", "WebSearchCall", "RequestUserInput",
                  "UserInput", "Question", "Plan", "ToolRequestUserInput", "DynamicToolCall"):
        name = item.get("tool") or item.get("name") or kind
        if kind == "ToolRequestUserInput":
            name = "request_user_input"
        args = _object(item.get("arguments", item))
        result = _object(item.get("result"))
        data = ({"kind": "plan", "text": display.text(item["text"])}
                if kind == "Plan" and isinstance(item.get("text"), str) else tool(display, name, args, detail=detail))
        part = Part(data)
        if data["kind"] == "tool":
            part.pictures = _images(item.get("content_items"), ("payload", "item", "content_items"))
        if data["kind"] == "question":
            part.answers = answers(display, args, result or item)
        elif data.get("tool") == "run":
            part.background = bool(item.get("process_id")
                                   or not started and state(item.get("status"), code) == "running")
            output = string(item.get("aggregated_output") or item.get("output"))
            if not output:
                output = "\n".join(s for s in (string(item.get("stdout")), string(item.get("stderr"))) if s)
            if output:
                data["more"] = True
                if detail:
                    part.truncated = prefix_only(item)
                    part.body = display.clean(output)
        if result.get("isError"):
            code = 1
    else:
        return None
    if part:
        part.data["state"] = "running" if started else state(item.get("status"), code)
    return part


def _fallback(payload, display, detail):
    kind = payload.get("type")
    if kind == "message":
        role = payload.get("role")
        if role not in ("user", "assistant"):
            return None
        if role == "assistant" and payload.get("phase") not in (None, "commentary", "final_answer"):
            return None
        text = _text(payload.get("content"), role)
        pictures = _pasted(payload, ("payload",), text) if role == "user" else ()
        if text.strip() or pictures:
            return Part(display.message(role, text), fallback=True, pictures=pictures)
    if kind == "image_generation_call":
        return _generated(payload, ("payload",))
    key = string(payload.get("call_id"))
    if kind in ("function_call", "local_shell_call") and key:
        args = _object(payload.get("arguments") or payload.get("action"))
        data = tool(display, payload.get("name", "local_shell"), args, detail=detail)
        return Part(dict(data, state="running"), key, fallback=True)
    if kind in ("function_call_output", "custom_tool_call_output") and key:
        pictures = _images(payload.get("output"), ("payload", "output"))
        if kind == "custom_tool_call_output" and not pictures:
            return None
        output = string(payload.get("output"))
        parsed = _object(output) if detail or len(output) <= 8192 else {}
        code = obj(parsed.get("metadata")).get("exit_code")
        output = string(parsed.get("output")) or output
        data = {"state": state(payload.get("status"), code)}
        if output:
            data["more"] = True
        return Part(data, key, result=True, fallback=True, pictures=pictures,
                    truncated=prefix_only(payload) or prefix_only(parsed) or prefix_only(obj(parsed.get("metadata"))),
                    body=display.clean(output) if detail else "")
    return None


class Phases:
    """Only new answers, once per turn even when both message forms are written."""
    def __init__(self, start):
        self.start = start
        self.turn = self.missed = None
        self.count = 0

    def observe(self, row, offset, event):
        self.start = offset + 1
        payload = obj(row.get("payload"))
        if row["type"] == "event_msg":
            if payload.get("type") == "task_started":
                self.turn = string(payload.get("turn_id")) or offset
            elif payload.get("type") == "task_complete":
                self.turn = None
            if payload.get("type") != "item_completed":
                return
            item = obj(payload.get("item"))
            if item.get("type") != "AgentMessage":
                return
        elif row["type"] == "response_item" and payload.get("type") == "message" and payload.get("role") == "assistant":
            item = payload
        else:
            return
        phase = item.get("phase")
        turn = string(payload.get("turn_id")) or self.turn or offset
        if phase in (None, "final_answer"):
            if event and event.parts:
                self.count = 0
        elif phase != "commentary" and turn != self.missed and (item.get("content") or item.get("text")):
            self.missed = turn
            self.count += 1


def unknown_step(row):
    payload = obj(row.get("payload"))
    if row["type"] == "event_msg" and payload.get("type") in ("item_started", "item_completed"):
        kind = obj(payload.get("item")).get("type")
        return isinstance(kind, str) and kind not in ("Reasoning", "AgentMessage", "UserMessage", "ImageGeneration",
                                                      "FileChange", "SubAgentActivity")
    if row["type"] == "response_item":
        return (payload.get("role") == "assistant" and "content" in payload
                and payload.get("type") not in (None, "message", "agent_message", "reasoning"))
    return (row["type"] not in ("event_msg", "session_meta", "history_base")
            and any(k in payload for k in ("message", "item", "content", "text")))


def decode(row, pos, display, sid, detail=False, *, workers=None):
    kind = row.get("type")
    if kind not in ("turn_context", "event_msg", "response_item"):
        return None
    payload = obj(row.get("payload"))
    event = Event(pos, turn=string(payload.get("turn_id")))
    subtype = payload.get("type")
    item = payload
    extra = None
    if kind == "turn_context":
        return event
    if kind == "response_item":
        if workers and subtype == "agent_message":
            part = workers.reply(payload, pos, detail)
        else:
            part = _fallback(payload, display, detail)
        if part and not part.result:
            event.state = "working"
            event.final = payload.get("phase") == "final_answer"
    elif subtype == "image_generation_end":
        part = _generated(payload, ("payload",))
    elif subtype in ("task_started", "task_complete"):
        event.state = "working" if subtype == "task_started" else "idle"
        event.begins = subtype == "task_started"
        event.finished = subtype == "task_complete"
        return event
    elif subtype == "turn_aborted":
        event.state, event.interrupt = "idle", True
        part = Part(notice("interrupted"))
    elif subtype in ("error", "turn_error", "task_error"):
        event.state = "idle"
        part = Part(notice("error", payload))
    elif subtype in ("item_started", "item_completed"):
        item = obj(payload.get("item"))
        started = subtype == "item_started"
        parts = None
        if workers and item.get("type") == "McpToolCall":
            parts = workers.parts(item, pos, event.turn, started, detail)
        elif workers and item.get("type") == "SubAgentActivity":
            parts = [] if started else workers.activity(item, pos, detail)
        if parts is not None:
            # Even a quiet status call supersedes its response_item
            # wrapper. A synchronous start can carry two events.
            event.authoritative = True
            if parts or item.get("type") == "McpToolCall":
                event.state = "working"
            event.parts = parts
            for part in parts:
                field = "completed_at_ms" if part.data.get("text") else "started_at_ms"
                at = payload.get(field)
                if type(at) is not int:
                    at = timestamp(row)
                if at is not None:
                    part.data["at"] = at
            return event
        part = _item(item, display, detail, started)
        if (not started and item.get("type") == "AgentMessage" and item.get("questions")
                and item.get("phase") in (None, "commentary", "final_answer")):
            data = questions(display, item)
            if data["questions"]:
                if part:
                    extra = Part(data)
                else:
                    part = Part(data)
        if part:
            part.companion = (item.get("type") in ("McpToolCall", "DynamicToolCall") or
                              (item.get("type") == "UserMessage" and any(
                                  obj(b).get("type") == "local_image" for b in array(item.get("content")))))
            event.provisional = started
            event.final = not started and item.get("phase") == "final_answer"
            # Message previews and their completions can share an id too.
            part.key = string(item.get("id"))
            event.authoritative = item.get("type") != "ImageGeneration"
            if part.data["kind"] != "notice":
                event.state = "working"
            elif part.data["notice"] == "error":
                event.state = "idle"
    else:
        return None
    if not part:
        return None
    if not part.result:
        # A byte ordinal is stable even when reading from the tail of a rollout.
        part.data["id"] = (string(item.get("id")) or string(item.get("call_id"))
                           or f"r{pos[0]}-{pos[1]}")
        at = payload.get("started_at_ms")
        if type(at) is not int:
            at = timestamp(row)
        if at is not None:
            part.data["at"] = at
    event.parts.append(part)
    if extra:
        extra.data["id"] = part.data["id"] + ":questions"
        if "at" in part.data:
            extra.data["at"] = part.data["at"]
        event.parts.append(extra)
    return event
