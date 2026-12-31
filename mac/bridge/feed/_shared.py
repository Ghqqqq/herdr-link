"""Small in-memory projections. Output and diff bodies are re-read on demand."""
from dataclasses import dataclass, field
from datetime import datetime
import re
import shlex

import ansi_text


@dataclass
class Detail:
    body: str
    diff: bool
    truncated: bool


@dataclass(slots=True)
class Part:
    data: dict
    key: str = ""                 # call id (also used for item_started)
    result: bool = False
    fallback: bool = False        # response_item with no authoritative completion
    answers: dict | None = None
    body: str = ""                # populated only by detail()
    maybe_shell: str | None = None  # tool-use id for a possible background command
    companion: bool = False      # Codex stores the bytes in a neighbouring response_item
    pictures: tuple = ()
    source: tuple | None = None   # (file, offset, line length, digest), only for pictures
    target: tuple | None = None   # known (position, turn) of a native worker completion
    background: bool = False
    truncated: bool = False


@dataclass(slots=True)
class Event:
    pos: tuple[int, int]
    parts: list[Part] = field(default_factory=list)
    uid: str = ""
    parent: str | None = None     # None for records outside Claude's parent chain
    turn: str = ""
    state: str = ""               # explicit turn state transition
    interrupt: bool = False
    authoritative: bool = False   # Codex item event
    provisional: bool = False     # Claude call-started without an assistant UUID
    final: bool = False          # Codex final_answer awaiting task_complete
    steer: bool = False          # Claude read a queued message inside the running turn
    begins: bool = False
    finished: bool = False       # a service error alone can be retried


def prefix_only(record):
    return any(record.get(key) is True for key in
               ("truncated", "isTruncated", "output_truncated", "outputTruncated", "isOutputTruncated"))


def string(value):
    return value if isinstance(value, str) else ""


def obj(value):
    return value if isinstance(value, dict) else {}


def array(value):
    return value if isinstance(value, list) else []


def timestamp(row):
    value = row.get("timestamp")
    if type(value) is int:
        return value
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value).timestamp() * 1000)
        except (ValueError, OSError, OverflowError):
            pass


def clip(text, size):
    return text.encode("utf-8", "replace")[:size].decode("utf-8", "ignore")


# Match the value itself. Variable names, flags and URL syntax are ordinary text.
_SECRET = re.compile(
    r"\b(?:sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}"
    r"|AKIA[0-9A-Z]{16}|xox[a-z]-[\w-]+)", re.ASCII
)
_PRIVATE = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)", re.S)
_INTERNAL = re.compile(
    r"(?is)<(system-reminder|environment_context|developer_message|user_instructions|"
    r"subagent_notification|task-notification)\b[^>]*>.*?(?:</\1>|\Z)"
)
_INJECTED = re.compile(
    r"(?is)^\s*(?:#\s*(?:AGENTS\.md|CLAUDE\.md) instructions\b|"
    r"<(?:environment_context|user_instructions|instructions|permissions[_-]instructions|"
    r"developer(?:_message)?|system(?:-reminder|_instructions)?|context|"
    r"turn_aborted|task[-_]notification|notifications?|subagent_notification|agent_notification|"
    r"collaboration_mode|local-command-[\w-]+|command-name|ide_[\w-]+|"
    r"attachment|skills_instructions|app_context|hook[-_][\w-]+|reminder|teammate-message|safe_guard|"
    r"system_prompt|environment|user_message_metadata|tool_result|command-message|"
    r"command-args|local-command|agent_message|injected[-_]instructions)\b|"
    r"\[Request interrupted by user\b)"
)


def human(text):
    return bool(text.strip()) and not _INJECTED.match(text)


class Display:
    commands = False

    def __init__(self, home):
        self.home = str(home).rstrip("/")

    def path(self, value):
        path = string(value)
        if path == self.home:
            return "~"
        if path.startswith(self.home + "/") and ".." not in path.split("/"):
            return "~" + path[len(self.home):]
        return path

    def clean(self, text, *, user=False):
        text = ansi_text.plain(string(text))
        if user and "<" in text:
            text = _INTERNAL.sub("", text)
        if "-----BEGIN" in text:
            text = _PRIVATE.sub("[已隐藏]", text)
        return _SECRET.sub("[已隐藏]", text)

    def text(self, value, *, user=False):
        return clip(self.clean(value, user=user), 64 * 1024)

    def message(self, role, value):
        text = self.clean(value, user=role == "user")
        shown = text[:64 * 1024] if text.isascii() else clip(text, 64 * 1024)
        item = {"kind": role, "text": shown}
        if len(shown) < len(text):
            item["clipped"] = True
        return item

    def title(self, value):
        text = self.clean(value).strip()
        return text.splitlines()[0][:96].rstrip() if text else None

    def short(self, value, n=200):
        return self.clean(value)[:n]

    def filename(self, value):
        return self.short(self.path(value), 1024) or "文件"

    def shell(self, text):
        # Abbreviate only plain shell words. Leave quoted text, substitutions
        # and here-document bodies exactly as they were recorded.
        if not self.home or self.home not in text or not re.fullmatch(r"/[\w./+-]+", self.home):
            return text
        words = re.compile(r"""'[^']*'|"[^"\\$\x60]*"|(?P<stop>['"\\$\x60#(){}]|<<)|"""
                           r"(?<![^ \t\n;&|])" + re.escape(self.home) + r"(?=/|[ \t\n;&|]|\Z)")
        pieces, start = [], 0
        for match in words.finditer(text):
            if match["stop"]:
                break
            if match[0] == self.home:
                pieces.extend((text[start:match.start()], "~"))
                start = match.end()
        return "".join(pieces) + text[start:]


def file_label(path, name_limit=None):
    return (path.rstrip("/").rsplit("/", 1)[-1] or "/")[:name_limit]


_LIMIT = re.compile(r"usage[ _-]?limit|rate[ _-]?limit|quota[ _-]?(?:exceeded|exhausted)|"
                    r"resource_exhausted|hit your (?:.*? )?limit|too many requests|\b429\b", re.I)
_TEMPORARY = re.compile(r"overloaded|(?:service|temporarily)[ _-]?unavailable|^unavailable$|temporarily refused|"
                        r"try again later|\b(?:502|503|504|529)\b", re.I)


def failure_reason(error, depth=0):
    """Only service errors. A specific limit takes priority over a suggestion to retry."""
    if isinstance(error, dict) and depth < 5:
        found = None
        for key in ("codexErrorInfo", "codex_error_info", "code", "type", "status", "statusCode",
                    "status_code", "error", "message", "content"):
            value = error.get(key)
            if value is None:
                continue
            if key == "content" and isinstance(value, list):
                parts = [b.get("text") for b in value[:8] if isinstance(b, dict)]
            elif isinstance(value, dict):
                for name in value:
                    if isinstance(name, str):
                        if _LIMIT.search(name[:128]):
                            return "limit"
                        if _TEMPORARY.search(name[:128]):
                            found = "temporary"
                parts = [value]
            else:
                parts = [value]
            for part in parts:
                reason = failure_reason(part, depth + 1)
                if reason == "limit":
                    return reason
                found = reason or found
        return found
    if error == 429 or isinstance(error, str) and _LIMIT.search(error[:2048]):
        return "limit"
    if error in (502, 503, 504, 529) or isinstance(error, str) and _TEMPORARY.search(error[:2048]):
        return "temporary"


def notice(kind, error=None):
    text = {"error": "执行出错，请在终端里查看", "interrupted": "已中断",
            "compacted": "上下文已压缩"}[kind]
    item = {"kind": "notice", "notice": kind, "text": text}
    if kind == "error" and (reason := failure_reason(error)):
        item["reason"] = reason
    return item


def state(status, code=None):
    status = string(status).lower()
    if status in ("cancelled", "canceled", "aborted", "interrupted", "declined", "rejected"):
        return "cancelled"
    if status in ("failed", "error", "failure") or (type(code) is int and code):
        return "failed"
    if status in ("running", "in_progress", "inprogress", "started", "pending"):
        return "running"
    return "ok"


def command(value):
    if isinstance(value, list):
        args = [arg for arg in value if isinstance(arg, str)]
        if len(args) == 3 and args[1] in ("-c", "-lc", "-ic"):
            return args[-1]
        return shlex.join(args)
    return string(value)


def _program(raw):
    # Parse only the first shell word for the label. Keep quoting intact in sub.
    lexer = shlex.shlex(raw, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return lexer.get_token() or "命令"
    except ValueError:
        return "命令"


def questions(display, args):
    items = []
    for entry in array(args.get("questions")):
        q = obj(entry)
        title = display.short(q.get("question") or q.get("title") or q.get("header"), 1024)
        if not title:
            continue
        options = [display.short(obj(o).get("label") or o) for o in array(q.get("options"))]
        items.append({"title": title, "options": [o for o in options if o],
                      "multi": bool(q.get("multiSelect") or q.get("multi") or q.get("multi_select"))})
    return {"kind": "question", "questions": items}


def answers(display, args, data):
    result = {}
    answers = obj(data.get("answers"))
    for entry in array(args.get("questions")):
        q = obj(entry)
        title = q.get("question") or q.get("title") or q.get("header")
        if not isinstance(title, str):
            continue
        answer = answers.get(title, answers.get(string(q.get("id"))))
        if isinstance(answer, dict):
            answer = answer.get("answers")
        if isinstance(answer, list):
            answer = "、".join(string(v) for v in answer)
        if answer:
            result[display.short(title, 1024)] = display.short(answer, 1024)
    return result


def tool(display, name, args, *, detail=False):
    name = string(name).lower().split("__")[-1]
    path = args.get("file_path") or args.get("path")
    if name in ("askuserquestion", "request_user_input", "request_user_input_async",
                "requestuserinput", "userinput", "question"):
        return questions(display, args)
    if name in ("exitplanmode", "update_plan", "plan"):
        steps = [string(obj(step).get("step")) for step in array(args.get("plan"))]
        return {"kind": "plan", "text": display.text(string(args.get("plan")) or "\n".join(steps))}
    if name in ("write", "edit", "multiedit", "notebookedit", "apply_patch"):
        return {"kind": "edit", "tool": "edit", "label": file_label(display.filename(path))}
    kind, label, sub = "other", "调用工具", ""
    if name in ("bash", "shell", "exec_command", "commandexecution", "shell_command", "local_shell"):
        raw = command(args.get("command") or args.get("cmd"))
        preview = display.clean(re.sub(r"\r\n|[\r\n]", " ", raw))
        sub = preview[:200]
        program = file_label(display.filename(_program(raw)), 48)
        # Claude states the purpose of a command. That beats "运行 for".
        kind, label = "run", display.short(args.get("description"), 80) or "运行 " + program
    elif name in ("read", "read_file", "list_dir", "ls"):
        shown = display.filename(path)
        kind, label, sub = "read", "读取 " + file_label(shown, 60), shown
    elif name in ("grep", "glob", "search", "rg", "search_files"):
        kind, label, sub = "search", "搜索文件", args.get("pattern") or args.get("query")
    elif name in ("websearch", "webfetch", "web_search", "websearchcall", "open_url"):
        kind, label, sub = "web", "查询网页", args.get("query") or args.get("url")
    elif name in ("agent", "task", "spawn_agent"):
        kind, label, sub = "agent", "委派任务", args.get("description")
    item = {"kind": "tool", "tool": kind, "label": label}
    if sub:
        item["sub"] = sub if kind == "run" else display.short(sub)
        if kind == "run" and display.commands:
            # A page never retains the script. Only a detail read expands it.
            if detail:
                item["command"] = display.shell(display.clean(re.sub(r"\r\n?", "\n", raw)))
            elif len(preview) > 200 or (("\n" in raw or "\r" in raw) and sub != display.clean(raw)):
                item["command"] = ""
            elif (copy := display.shell(sub)) != sub or len(sub) == 200 or sub.endswith("…"):
                item["command"] = copy
    return item


def change(display, path, op, hunks="", content="", move=None, detail=False):
    target = move or path
    original = hunks
    if op in ("create", "delete") and content:
        lines = content.splitlines()
        plus = len(lines) if op == "create" else 0
        minus = len(lines) if op == "delete" else 0
        if detail:
            prefix = "+" if plus else "-"
            hunks = f"@@ -{int(bool(minus))},{minus} +{int(bool(plus))},{plus} @@\n"
            hunks += "".join(prefix + line + "\n" for line in lines)
    else:
        # FileChange can include ---/+++ headers or just the unified hunks.
        match = re.search(r"(?m)^@@ ", hunks)
        hunks = hunks[match.start():] if match else ""
        plus = hunks.count("\n+")
        minus = hunks.count("\n-")
    file = {"path": display.filename(target), "op": "move" if move else op, "add": plus, "del": minus}
    body = ""
    if detail and (hunks or move):
        if original.startswith(("--- ", "diff --git ")):
            body = display.clean(original)
        else:
            old = "/dev/null" if op == "create" else path if path.startswith("/") else "a/" + path
            new = "/dev/null" if op == "delete" else target if target.startswith("/") else "b/" + target
            body = display.clean(f"--- {old}\n+++ {new}\n" + hunks)
    return file, body
