"""Claude worker identity and task notifications, local to one transcript."""
from collections import OrderedDict
import json
import re

from ._files import digest, valid_id
from ._shared import Part, obj, string


def _field(header, name):
    value, closing, _ = header.partition(f"<{name}>")[2].partition(f"</{name}>")
    return value.strip() if closing else ""


def _status(value):
    if value in ("completed", "success", "ok"):
        return "ok"
    if value in ("cancelled", "canceled", "aborted", "stopped", "interrupted"):
        return "cancelled"
    return "failed"


def _structured(text):
    if text.startswith(("{", "[")) or text[:7].lower() == "```json":
        try:
            return obj(json.loads(text))
        except (ValueError, RecursionError):
            if not text.startswith("["):  # a Markdown link can start with [
                return {}


class Workers:
    def __init__(self, path, display):
        self.directory = path.with_suffix("") / "subagents"
        self.display = display
        self.stamp = None
        self.by_call = OrderedDict()
        self.by_name = OrderedDict()
        self.names = OrderedDict()
        self.descriptions = OrderedDict()

    def _line(self, value, limit=200):
        text = self.display.clean(value).strip()
        return text.splitlines()[0][:limit].rstrip() if text else ""

    def _remember(self, agent, key, name, description):
        if not valid_id(agent):
            return
        if key:
            self.by_call[key] = agent
        if name:
            self.names[agent] = name
            self.by_name[name] = agent
        if description:
            self.descriptions[agent] = description
        for index in (self.by_call, self.by_name, self.names, self.descriptions):
            if len(index) > 1024:
                index.popitem(last=False)

    def _metadata(self):
        # Only the small metadata files are needed. Never read subagent prompts.
        try:
            if self.directory.is_symlink() or self.directory.parent.is_symlink():
                return
            stamp = self.directory.stat().st_mtime_ns
            if stamp == self.stamp:
                return
            self.stamp = stamp
            paths = list(self.directory.glob("agent-*.meta.json"))
        except OSError:
            return
        for path in paths:
            agent = path.name[6:-10]
            if not valid_id(agent) or path.is_symlink():
                continue
            try:
                with path.open("rb") as file:
                    meta = obj(json.loads(file.read(64 * 1024)))
            except (OSError, ValueError, RecursionError):
                continue
            self._remember(agent, string(meta.get("toolUseId")), self._line(meta.get("name"), 120),
                           self._line(meta.get("description"), 120))

    def result(self, key, result):
        agent = result.get("agentId") or result.get("resumedAgentId") or result.get("revivedAgentId")
        if valid_id(agent):
            # Claude can create the metadata file between dispatch and receipt.
            self._metadata()
            self._remember(agent, key, self._line(result.get("agentName") or result.get("name"), 120),
                           self._line(result.get("description"), 120))

    def call(self, name, args, key):
        self._metadata()
        if name == "SendMessage":
            target = self._line(args.get("to") or args.get("recipient"), 120)
            if (not target or target == "*" or args.get("type") == "broadcast"
                    or args.get("recipient_kind") in ("broadcast", "user")):
                return None
            summary = self._line(args.get("summary")) or self._line(args.get("message") or args.get("content"))
            info = {"event": "message", "name": target, "id": ""}
        else:
            target = self._line(args.get("name"), 120)
            summary = self._line(args.get("description"))
            agent = args.get("agentId")
            info = {"event": "started", "name": target, "id": agent if valid_id(agent) else ""}
            self._remember(info["id"] or self.by_call.get(key), key, target, summary[:120])
        data = {"kind": "worker", "worker": info}
        if summary:
            data["sub"] = summary
        return data

    def resolve(self, data, key):
        # Projection runs after decoding, so a later launch result can supply
        # the id for an earlier call regardless of which direction we read.
        info = data["worker"]
        name = info["name"]
        agent = info["id"] or self.by_call.get(key) or self.by_name.get(name, "")
        if not agent and (name in self.names or name in self.descriptions):
            agent = name
        if info["event"] == "started":
            self._remember(agent, key, name, self._line(data.get("sub"), 120))
            if not data.get("sub") and agent in self.descriptions:
                data["sub"] = self.descriptions[agent]
        name = self.names.get(agent) or (name if name != agent else "") or self.descriptions.get(agent)
        if not name and info["event"] == "started":
            name = self._line(data.get("sub"), 120)
        data["label"] = name or "子任务"
        data["worker"] = dict(info, id=agent, name=data["label"])

    def is_shell(self, part):
        # We read backwards. The launch may have supplied the missing evidence
        # since the result was parsed, so decide at projection time.
        info = part.data.get("worker")
        if not info:
            return True
        agent = info["id"]
        return agent not in self.names and agent not in self.descriptions and agent not in self.by_call.values()

    def notification(self, block, detail):
        # The result is arbitrary Markdown or JSON, not necessarily XML-safe.
        block = block.strip()
        if not (block.startswith("<task-notification>") and block.endswith("</task-notification>")):
            return None
        header, _, rest = block.partition("<result>")
        raw = rest.rpartition("</result>")[0].strip()
        agent = _field(header, "task-id")
        key = _field(header, "tool-use-id")
        status = _field(header, "status")
        summary = _field(header, "summary")
        if not status:
            return None
        self._metadata()
        if summary.startswith("Background command "):
            return Part({"state": _status(status)}, maybe_shell=key)

        report = {}
        payload = _structured(raw)
        if payload is not None:
            # Native agents can return arbitrary data, including a status
            # of their own. Only a worker report overrides the notification.
            if string(payload.get("status")) and (valid_id(payload.get("jobId"))
                                                  or string(payload.get("worker"))):
                report = payload
            else:
                raw = ""
        if not valid_id(agent):
            agent = self.by_call.get(key, "")
        if not agent:
            return Part({"state": _status(status)}, maybe_shell=key)

        name = self._line(report.get("worker"), 120)
        description = re.match(r'^Agent "([^"]+)"', summary)
        identified = bool(name or report.get("jobId") or summary.startswith("Agent "))
        if identified:
            self._remember(agent, key, name, self._line(description[1], 120) if description else "")
        status = string(report.get("status")) or status
        question = report.get("question")
        asking = status == "needs_answer"
        if asking:
            body = string(obj(question).get("text") or question)
        elif report:
            body = string(report.get("summary"))
        else:
            body = raw
        body = self.display.clean(body or summary)
        if not asking and (not body.strip() or _structured(body.strip()) is not None):
            body = "结果里没有文字"
        event = "message" if asking else "finished"
        data = {"kind": "worker", "worker": {"id": agent, "name": name, "event": event},
                "text": self.display.text(body) if report else body[:4000]}
        if not asking:
            data.update(state=_status(status), more=bool(body))
        # A question and a later completion share a job, but repeated copies of
        # the completion must retain one identity across pages and reconnects.
        job = string(report.get("jobId"))
        if job:
            question_id = (string(obj(question).get("id")) or body) if asking else ""
            token = json.dumps([agent, job, event, question_id]).encode()
            data["id"] = "worker-" + digest(token)
        return Part(data, body=body if detail else "", maybe_shell=None if identified else key)
