"""Public worker events from the two Fugato MCP plugins. No job-file access."""
from dataclasses import dataclass
import json
import re

from ._files import FeedUnavailable, digest, valid_id
from ._shared import Part, obj, string

LIMIT = 256 * 1024
_ACTIONS = ("start", "review", "continue", "steer", "answer", "wait", "status", "cancel")
_QUIET = ("models", "mode", "journal")
_TERMINAL = {"completed": "ok", "cancelled": "cancelled", "failed": "failed"}
_DEFAULTS = {"completed": "任务已完成", "cancelled": "任务已取消", "failed": "任务失败"}
_JSON = re.compile(r'\{|\[\s*["{\[]|```json', re.I)


def operation(name, prefix):
    if name in ("forum_start", "forum_read", "forum_post", "forum_close"):
        return "quiet"
    if string(name).startswith(prefix):
        suffix = name[len(prefix):]
        if suffix in _QUIET:
            return "quiet"
        if suffix in _ACTIONS:
            return suffix


def public(display, value, report):
    text = display.clean(value).strip()
    # A worker can itself have returned a serialized report. Only its
    # summary is public, never render an envelope or a list of raw records.
    if _JSON.match(text):
        if not text.startswith("{"):
            return ""
        text = display.clean(obj(json.loads(text)).get("summary")).strip()
        if _JSON.match(text):
            return ""
    for field in ("threadId", "turnId"):
        private = string(report.get(field))
        if private:
            text = text.replace(private, "[已隐藏]")
    cwd = string(report.get("cwd"))
    if cwd.startswith("/") and len(cwd) > 1:
        text = text.replace(cwd, ".")
    if display.home:
        text = text.replace(display.home + "/", "~/")
    text.encode("utf-8")  # reject lone surrogates in otherwise valid JSON
    return text


def _id(job, event, token):
    return "worker-" + digest(json.dumps([job, event, token]).encode())


def finish_id(job, count):
    return _id(job, "finished", count)


@dataclass(slots=True)
class Receipt:
    parts: list[Part]
    job: str = ""
    count: int | None = None
    by_name: bool = False


def _receipt(display, op, args, report, key, detail, *, by_name=False):
    """None means an ordinary tool. An empty receipt is a quiet call."""
    if op == "quiet" or (op == "status" and report.get("mode") == "list"):
        return Receipt([])
    job, name = report.get("jobId"), report.get("worker")
    status = report.get("status")
    count = report.get("turnCount", 1)
    if ((not by_name and not valid_id(job)) or type(count) is not int or not 1 <= count <= 2**31
            or report.get("schemaVersion", 2) != 2
            or (status not in ("queued", "running", "needs_answer", *_TERMINAL)
                and not (status is None and op in ("steer", "answer")))):
        return None
    name = public(display, name, report)
    if not name or len(name) > 120 or len(name.splitlines()) != 1:
        return None

    parts = []

    def emit(event, token, **fields):
        ident = _id(job, event, token)
        data = dict(kind="worker", id=ident, label=name,
                    worker=dict(id="" if by_name else "job-" + job, name=name, event=event), **fields)
        parts.append(Part(data))
        return data

    if op in ("start", "review", "continue", "steer", "answer"):
        start = op in ("start", "review")
        # A continuation's prompt and a review's focus are private briefs.
        value = (report.get("title") or args.get("title")) if start else (
            args.get("answer") if op == "answer" else args.get("message"))
        sub = public(display, value, report)
        data = emit("started" if start else "message", ["call", *key], state="ok")
        if sub:
            data["sub"] = sub.splitlines()[0][:200].rstrip()
    if status == "needs_answer":
        question = obj(report.get("pendingQuestion"))
        body = public(display, question.get("question"), report)
        if not valid_id(question.get("id")) or not body:
            return None
        emit("message", ["question", question["id"]], text=display.text(body))
    elif status in _TERMINAL:
        summary = report.get("summary")
        if summary is not None and not isinstance(summary, str):
            return None
        body = public(display, summary, report) or _DEFAULTS[status]
        item = emit("finished", count, state=_TERMINAL[status], text=display.text(body), more=True)
        if "turnCount" in report:
            item["worker"]["round"] = count
        if detail:
            parts[-1].body = body
    return Receipt(parts, job, report.get("turnCount"), by_name)


def codex_receipt(item, turn, display, detail=False, started=False):
    if (item.get("server") != "fugato" or
            not re.fullmatch(r"codex-fugato@[^@\s]+", string(item.get("pluginId")))):
        return None
    op = operation(item.get("tool"), "fugato_")
    if not op or not valid_id(item.get("id")):
        return None
    if started:
        return Receipt([])  # only a receipt can identify the job
    result = obj(item.get("result"))
    if result.get("isError") or item.get("status") not in (None, "completed"):
        return None
    try:
        args = item.get("arguments", {})
        if isinstance(args, str):
            args = json.loads(args)
        report = obj(result.get("structuredContent"))
        if not isinstance(args, dict) or report.get("host", "codex") != "codex":
            return None
        return _receipt(display, op, args, report, [turn, item["id"]], detail)
    except (ValueError, TypeError, RecursionError):
        return None


# Anti-Fugato 0.4.0's McpTool stores formatReportText(), without structuredContent.
# Only the header and the public sections before Observed Evidence are relevant.
_HEADER = re.compile(
    r"\*\*([^*\n]+)\*\* \(`([\w-]+)`\) · status: `([a-z_]+)` · (?:Codex|Claude)"
    r"(?: · [^\n]+)?\n(?:threadId: `([^`\n]+)` \(turn (\d{1,10})\)\n)?\n")
_EVIDENCE = "### Observed Evidence (Captured by Runtime)\n"
_SUMMARY = "### Worker Report (Model Statement)\n"
_QUESTION = re.compile(r"### Pending Question \(`([\w-]+)`\)\n")
_RECEIPTS = {
    "answer": r"Delivered answer for `[\w-]+` to \*\*([^*\n]+)\*\* \(`([\w-]+)`\)\. Worker resumed in the same turn\.",
    "steer": r"Steered \*\*([^*\n]+)\*\* \(`([\w-]+)`, turn `[^`\n]+`\) mid-turn\.",
    "cancel": r"Worker \*\*([^*\n]+)\*\* \(`([\w-]+)`\) is `([a-z_]+)`(?: \(turn/interrupt confirmed\))?\.",
}


def _markdown(op, text):
    if op in _RECEIPTS and (m := re.fullmatch(_RECEIPTS[op], text)):
        return dict(worker=m[1], jobId=m[2], status=m[3] if op == "cancel" else None)
    if op == "status" and re.match(r"workers: \d+ running, \d+ needs_answer,", text):
        return dict(mode="list")
    m = _HEADER.match(text)
    if not m:
        return {}
    report = dict(worker=m[1], jobId=m[2], status=m[3], threadId=m[4])
    if m[5]:
        report["turnCount"] = int(m[5])
    sections, boundary, _ = text[m.end():].partition(_EVIDENCE)
    if not boundary or (sections and not sections.endswith("\n\n")):
        return {}
    if m[3] == "needs_answer":
        q = _QUESTION.match(sections)
        if not q:
            return {}
        body = re.split(r"\n(?:Context: |Options:|### Error|### Worker Report)", sections[q.end():], maxsplit=1)[0]
        report["pendingQuestion"] = dict(id=q[1], question=body)
    elif sections:
        if not sections.startswith((_SUMMARY, "### Error\n")):
            return {}
        report["summary"] = ("\n\n" + sections).partition("\n\n" + _SUMMARY)[2].strip()
    return report


def agy_receipt(display, call, turn, result, state, detail):
    """Authenticate the outer call and the typed server receipt independently."""
    try:
        raw = call.text(3)
        if len(raw) > LIMIT:
            return None
        wrapper = obj(json.loads(raw))
        name = wrapper.get("ToolName")
        op = operation(name, "codex_")
        args = wrapper.get("Arguments", {})
        server = "anti-fugato_codex"
        if not op or wrapper.get("ServerName") != server or not isinstance(args, dict):
            return None
        if state == "running":
            return Receipt([])  # the generic step carries the receipt
        typed = result.child(6)
        if state != "ok" or typed.text(1) != "type.googleapis.com/exa.cortex.core.tools.McpTool":
            return None
        mcp = typed.child(2)
        receipt = mcp.child(2)
        if (mcp.text(1) != server or receipt.text(1) != call.text(1) or receipt.text(2) != name):
            return None
        text = mcp.text(3)
        if len(text) > LIMIT:
            return None
        key = [turn, call.text(1)]
        if op == "steer" and (m := re.fullmatch(r"Steering queued for ([^\n]+)\. Check delivery in status\.", text)):
            # Only this acknowledgement lacks a job id. Its argument can
            # be a name, so resolve the public name during ordered replay.
            job = string(args.get("jobId"))
            report = dict(worker=m[1], jobId=job if job.startswith("job_") else m[1])
            return _receipt(display, op, args, report, key, detail, by_name=not job.startswith("job_"))
        report = {} if op == "quiet" else _markdown(op, text)
        return _receipt(display, op, args, report, key, detail)
    except (FeedUnavailable, ValueError, TypeError, RecursionError):
        return None
