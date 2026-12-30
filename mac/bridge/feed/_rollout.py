"""Sparse Codex worker receipts shared by reverse pages and live updates."""
import json
import re

from . import _fugato
from ._files import FeedUnavailable, digest, valid_id
from ._fugato import LIMIT
from ._shared import Part, array, obj, string


_PLUGIN = re.compile(b"codex-fugato@")
_ACTIVITY = re.compile(b'"SubAgentActivity"')
_FINAL = b"Message Type: FINAL_ANSWER"
_EVENTS = {"started": "started", "interacted": "message", "completed": "finished"}


def _native(item):
    event = _EVENTS.get(string(item.get("kind")))
    agent, key = item.get("agent_thread_id"), item.get("id")
    if not event or not valid_id(agent) or not valid_id(key):
        return None
    # Codex uses subagent-completed-<child turn> for completions, even
    # when multiple child turns are part of one parent turn.
    ident = "worker-" + digest(json.dumps(["native", agent, event, key]).encode())
    return ident, event


def _final(payload):
    # Only an explicit final delivery from the matching agent to its parent.
    # System messages, calls, instructions and list_agents are never reports.
    author, recipient = string(payload.get("author")), string(payload.get("recipient"))
    if not recipient.startswith("/") or author.rpartition("/")[0] != recipient:
        return ""
    text = "".join(string(obj(c).get("text")) for c in array(payload.get("content"))
                   if obj(c).get("type") == "input_text")
    header = f"Message Type: FINAL_ANSWER\nTask name: {recipient}\nSender: {author}\nPayload:\n"
    return text[len(header):].strip() if text.startswith(header) else ""


class Rollout:
    """Index the first receipt in file order, even when reading from the end.

    Only a worker event needs a look behind the page. Scan each prefix
    once, skipping unrelated history without decoding it. Keep offsets and
    ids, never reports. A rotation constructs a new index.
    """
    def __init__(self, logs, display):
        self.logs = logs
        self.display = display
        self.through = [0] * len(logs)
        self.first = {}
        self.rounds = {}
        self.inferred = {}
        self.pending = {}
        self.replies = {}

    def _candidates(self, index, end):
        # Do not split or decode unrelated history. Include a spanning
        # record only up to LIMIT, then skip the remainder in bounded reads.
        offset = self.through[index]
        if offset >= end:
            return
        log = self.logs[index]
        check = getattr(log, "check", None)
        file = log.file
        file.seek(offset)
        while offset < end:
            if check:
                check()
            base = offset
            block = file.read(min(end - offset, LIMIT))
            if not block:
                raise FeedUnavailable("no_record")
            offset += len(block)
            if offset < end and not block.endswith(b"\n"):
                tail = file.readline(min(end - offset, LIMIT))
                block += tail
                offset += len(tail)
                while offset < end and not tail.endswith(b"\n"):
                    if check:
                        check()
                    tail = file.readline(min(end - offset, LIMIT))
                    if not tail:
                        raise FeedUnavailable("no_record")
                    offset += len(tail)
            if not (_PLUGIN.search(block) or _ACTIVITY.search(block) or (self.pending and _FINAL in block)):
                continue
            for line in block.split(b"\n")[:-1]:
                if len(line) < LIMIT and (_PLUGIN.search(line) or _ACTIVITY.search(line) or _FINAL in line):
                    yield (index, base), line
                base += len(line) + 1
        self.through[index] = end

    def _scan(self):
        for i, log in enumerate(self.logs):
            for pos, line in self._candidates(i, log.end):
                try:
                    row = obj(json.loads(line))
                except (ValueError, RecursionError):
                    continue
                payload = obj(row.get("payload"))
                if row.get("type") == "response_item" and payload.get("type") == "agent_message":
                    if _final(payload):
                        target = self.pending.pop(payload["author"], None)
                        if target:
                            self.replies[pos] = target
                    continue
                if row.get("type") != "event_msg" or payload.get("type") != "item_completed":
                    continue
                item = obj(payload.get("item"))
                if item.get("type") == "McpToolCall":
                    receipt = _fugato.codex_receipt(item, string(payload.get("turn_id")), self.display)
                    if receipt:
                        self._index(pos, receipt)
                elif item.get("type") == "SubAgentActivity" and (native := _native(item)):
                    ident, event = native
                    if self.first.setdefault(ident, pos) != pos:
                        continue
                    path = string(item.get("agent_path"))
                    if path and event == "finished":
                        self.pending[path] = ((*pos, 0), string(payload.get("turn_id")))
                    elif event == "started":
                        self.pending.pop(path, None)

    def _index(self, pos, receipt):
        # Short cancel receipts omit turnCount. Pin their inferred round
        # at the original offset, not at the time of a later page request.
        if receipt.count:
            self.rounds[receipt.job] = receipt.count
        for p in receipt.parts:
            if not receipt.count and p.data["worker"]["event"] == "finished":
                number = self.rounds.get(receipt.job, 1)
                self.inferred[pos] = _fugato.finish_id(receipt.job, number)
            self.first.setdefault(self.inferred.get(pos, p.data["id"]), pos)

    def parts(self, item, pos, turn, started, detail):
        receipt = _fugato.codex_receipt(item, turn, self.display, detail, started)
        if receipt is None:
            return None
        if not receipt.parts:
            return []
        self._scan()
        if pos in self.inferred:
            receipt.parts[-1].data["id"] = self.inferred[pos]
        return [p for p in receipt.parts if self.first.get(p.data["id"]) == pos]

    def activity(self, item, pos, detail):
        native = _native(item)
        if not native:
            return []
        ident, event = native
        self._scan()
        if self.first.get(ident) != pos:
            return []
        path = string(item.get("agent_path"))
        name = string(item.get("agent_nickname")).strip() or path.rstrip("/").rsplit("/", 1)[-1]
        name = self._body(name)[:120].strip()
        if not name or len(name.splitlines()) > 1:
            return []
        data = dict(kind="worker", id=ident, label=name, state="ok",
                    worker=dict(event=event, id=item["agent_thread_id"], name=name))
        part = Part(data)
        if event == "finished":
            body = self._body(item.get("last_agent_message") or item.get("final_message"))
            if body:
                data.update(text=self.display.text(body), more=True)
                if detail:
                    part.body = body
        return [part]

    def _body(self, text):
        try:
            return _fugato.public(self.display, text, {})
        except (ValueError, RecursionError):
            return ""

    def reply(self, payload, pos, detail):
        text = _final(payload)
        if not text:
            return None
        self._scan()
        target = self.replies.get(pos)
        if target and (body := self._body(text)):
            return Part(dict(text=self.display.text(body), more=True), target=target, result=True,
                        body=body if detail else "")
