"""Optional Claude Code function hooks. One private listener per bridge worker.

There is no outgoing connection to the user's services. A relay in each mod
checks the listener's Herdr server and asks the live module for a fresh snapshot.
"""
import asyncio
from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass, field
import difflib
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
from urllib.parse import urlsplit

from backend import Answer, Option, Provider, Question, Queued, Request, Target, Uncertain
from screen_files import plan
import trouble
from wire import MESSAGES, Refused, Reject, WaitTurn, encode, nonce, require, token, typed

LIMIT = 2 * 1024 * 1024
FILE_LIMIT = 1024 * 1024
DIFF_LIMIT = 32 * 1024
FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
TIMEOUT = 15
MISSING = 30
MOD_NEEDS = (2, 1, 354)
MOD_FILES = (".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/register.js", "relay.py")
PICTURE = re.compile(r"\.(?:png|jpe?g|gif|webp)\Z", re.I)  # Claude makes one of a pasted path
WAITING = {"permission prompt", "input needed", "dialog open", "goal proposal",
           "sandbox request", "worker request"}


def _text(value):
    require(isinstance(value, str))
    value.encode()
    return value


def _remember(updates):
    """One indivisible suggestion. Never pick rules out of a set or invent any."""
    if updates == [dict(type="setMode", mode="acceptEdits", destination="session")]:
        return Option("always", "Yes, and switch to accept edits (auto-approve file edits and "
                      "common file commands) for this session (shift+tab)", "accept_more")
    scopes = []
    labels = []
    single_label = ""
    for item in updates:
        where = item.get("destination")
        if where not in ("session", "userSettings", "localSettings", "projectSettings"):
            return None
        if item.get("type") == "addRules" and item.get("behavior") == "allow":
            if not isinstance(item.get("rules"), list) or not item["rules"]:
                return None
            values = []
            for rule in item["rules"]:
                tool = token(rule["toolName"])
                content = _text(rule.get("ruleContent", ""))
                value = f"{tool}({content})" if content else tool
                values.append(value)
                labels.append(content if tool == "Bash" and content else value)
                if tool == "WebFetch" and content.startswith("domain:"):
                    single_label = "Yes, and don't ask again for " + content[7:]
        elif (item.get("type") == "addDirectories" and isinstance(item.get("directories"), list)
              and item["directories"]):
            values = [_text(path) for path in item["directories"]]
            labels.extend(values)
            single_label = "Yes, and allow access to " + values[0]
        else:
            # A Bash suggestion can pair addDirectories with a switch to
            # acceptEdits even though the dialog offers directory access.
            # Neither split this bundle nor silently enable a new mode.
            return None
        if not all(v and v.isprintable() for v in values):
            return None
        scopes.append(f"{where} · {', '.join(values)}")
    hint = "\n".join(scopes)
    if not hint or len(hint) > 1024:
        return None
    label = (single_label if single_label and len(labels) == 1 else
             "Yes, and don’t ask again for: " + ", ".join(labels))
    return Option("always", label if len(label) <= 512 else "Yes, and allow", "accept_more", hint)


_PRIVATE = re.compile(r"token|oauth|login|credential|password|secret|^\.env(?:\.|$)|\.(?:pem|key)$"
                      r"|^(?:\.claude|\.codex|\.gemini|\.ssh|\.aws|\.netrc|\.npmrc|auth\.json)$", re.I)


def _original(cwd, name):
    """Return (missing, text). Unknown or unsafe is not evidence of a new file."""
    path = Path(cwd) / name
    if (not path.is_absolute() or ".." in path.parts or not name or "\0" in name
            or not path.name or name.endswith(("/", "/."))
            or "/.config/herdr/" in str(path).casefold()
            or any(_PRIVATE.search(s) for s in path.parts)):
        return False, None
    # Walk the named directories by descriptor. Neither a parent link nor a
    # replacement of the final entry can redirect the read to another file.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with ExitStack() as stack:
        try:
            folder = None
            for part in path.parts[:-1]:
                folder = os.open(part, flags | os.O_DIRECTORY, dir_fd=folder)
                stack.callback(os.close, folder)
            info = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return True, None
        except OSError:
            return False, None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > FILE_LIMIT:
            return False, None
        try:
            fd = os.open(path.name, flags | os.O_NOCTTY, dir_fd=folder)
            stack.callback(os.close, fd)
            if not os.path.samestat(info, os.fstat(fd)):
                return False, None
            data = os.read(fd, info.st_size)
            after = os.fstat(fd)
            if (len(data) == info.st_size == after.st_size and info.st_mtime_ns == after.st_mtime_ns
                    and b"\0" not in data):
                return False, data.decode()
        except (OSError, UnicodeError):
            pass
    return False, None


def _edits(text, edits):
    """Replay literal edits in order only if each match is unambiguous."""
    if text is None:
        return None
    for old, new, every in edits:
        count = text.count(old)
        if not old or not count or (count != 1 and not every):
            return None
        if len(text) + (len(new) - len(old)) * count > LIMIT:
            return None  # A short replace_all input can expand enormously.
        text = text.replace(old, new)
    return text


def _cell(cwd, name, body, notes):
    mode = body.get("edit_mode", "replace")
    cell = _text(body.get("cell_id", ""))
    new = "" if mode == "delete" else _text(body["new_source"])
    action = {"insert": "Insert cell" + (" after " + cell if cell else " at the beginning"),
              "delete": "Delete cell " + cell, "replace": "Replace cell contents for cell " + cell}
    notes.append(action[mode] + (f" ({body['cell_type']})" if body.get("cell_type") else ""))
    if mode == "insert":
        return "", new
    text = _original(cwd, name)[1] if cell else None
    if text:
        try:
            match, = [c for c in json.loads(text)["cells"] if c.get("id") == cell]
            src = match["source"]
            return _text("".join(src) if isinstance(src, list) else src), new
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, Reject):
            pass
    notes.append("Original cell unavailable. Showing only the supplied text.")
    return _text(body.get("old_source", body.get("old_string", ""))), new


def _unified(path, pairs, create, notes):
    source, target = (path, path) if path.startswith("/") else ("a/" + path, "b/" + path)
    lines, size = [], 0
    for before, after in pairs:
        rows = difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                    "/dev/null" if create else source, target, n=3, lineterm="")
        for row in rows:
            if row.startswith("@@ "):
                # Match the screen parser's explicit counts, including one.
                row = re.sub(r"([+-]\d+)(?= )", r"\1,1", row)
            row = row.removesuffix("\n").removesuffix("\r")
            size += len(row.encode()) + bool(lines)
            if size > DIFF_LIMIT:
                notes.insert(0, "Diff truncated at a line boundary (32 KiB limit).")
                return "\n".join(lines)
            lines.append(row)
    return "\n".join(lines)


def _file_preview(tool, body, cwd, notes):
    name = _text(body["notebook_path" if tool == "NotebookEdit" else "file_path"])
    if tool == "NotebookEdit":
        pair = _cell(cwd, name, body, notes)
        title = f"Do you want to make this edit to {Path(name).name}?"
        return title, name, _unified(name, [pair], False, notes), "notebook"
    missing, original = _original(cwd, name)
    create = missing and tool == "Write"
    action = "make this edit to"
    if tool == "Write":
        action = "create" if create else "overwrite"
        if original is None and not create:
            notes.append("Original file unavailable. Showing only the proposed content.")
        pairs = [(original or "", _text(body["content"]))]
    else:
        changes = body["edits"] if tool == "MultiEdit" else [body]
        edits = [(_text(e["old_string"]), _text(e["new_string"]), e.get("replace_all", False))
                 for e in changes]
        if any(every for _, _, every in edits):
            notes.append("Replace all matching occurrences.")
        result = _edits(original, edits)
        if result is None:
            notes.append("File context unavailable. Showing only the supplied edits.")
            pairs = [(old, new) for old, new, _ in edits]
        else:
            pairs = [(original, result)]
    title = f"Do you want to {action} {Path(name).name}?"
    kind = "overwrite" if tool == "Write" and original is not None else None
    return title, name, _unified(name, pairs, create, notes), kind


def _value(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return ", ".join(f"{k}: {_value(v)}" for k, v in value.items()) or "{}"
    if isinstance(value, list):
        return ", ".join(_value(v) for v in value) or "[]"
    return json.dumps(value, allow_nan=False)


def _clip(text, limit):
    return text.encode()[:limit - 3].decode("utf-8", "ignore") + "…"


def _arguments(args, cuts):
    lines, size = [], 0
    for key, value in args.items():
        line = f"{key}: {_value(value)}"
        lines.append(line)
        size += len(line.encode()) + (len(lines) > 1)
        if size > 4096:
            rest = len(args) - len(lines)
            more = f" and {rest} more omitted" if rest else ""
            cuts.append(f"Arguments truncated at {key[:64]}{more} (4 KiB limit).")
            return _clip("\n".join(lines), 4096)
    return "\n".join(lines)


@dataclass(frozen=True)
class _Approval(Question):
    action: tuple[str, str] | None = field(default=None, compare=False)


def _approval(raw, tool, body, cwd):
    options = []
    if raw["via"] == "hook":
        options.append(Option("once", "Yes", "accept"))
        if more := _remember(raw.get("suggestions", [])):
            options.append(more)
        no = "No, and tell Claude what to do differently" if tool == "WebFetch" else "No"
        options.append(Option("no", no, "reject"))

    title, detail, diff = tool, "", ""
    action = None
    notes, warnings, cuts = [], [], []
    args = dict(body)
    for key, value in body.items():
        if re.match(r"dangerously|unsafe|bypass|disable_?sandbox|force$|run_in_background$", key, re.I):
            args.pop(key)
            if value:
                flag = f"{key}: {_value(value)}"
                warnings.append(f"Runs outside the sandbox ({flag})" if key == "dangerouslyDisableSandbox" else flag)
    if isinstance(args.get("description"), str):
        notes.append(args.pop("description"))
    if tool == "Bash":
        title = "Bash command"
        detail = _text(args.pop("command"))
        notes.extend(f"{k}: {_value(v)}" for k, v in args.items())
    elif tool in FILE_TOOLS:
        if options:
            title, detail, diff, kind = _file_preview(tool, args, cwd, notes)
            if kind:
                action = kind, detail
        else:
            # A rendered dialog can arrive before PermissionRequest binds
            # it to a cwd. Leave the preview to the screen in that case.
            detail = _text(args.get("file_path", args.get("notebook_path", "")))
    elif tool == "Read" and "file_path" in args:
        title, detail = "Read file", _text(args.pop("file_path"))
        action = "read", detail
        notes.extend(f"{k}: {_value(v)}" for k, v in args.items())
    else:
        if tool == "WebFetch":
            title = "Fetch"
            url = _text(args.pop("url"))
            action = "fetch", url
            args = {"url": url, **args}
            try:
                if host := urlsplit(url).hostname:
                    notes.append(f"Claude wants to fetch content from {host}")
            except ValueError:
                pass
        elif tool.startswith("mcp__") and tool.count("__") >= 2:
            _, server, name = tool.split("__", 2)
            title = f"{server} - {name} (MCP)"
        detail = _arguments(args, cuts)

    reason = _text(raw.get("reason", "")).strip().removeprefix("Reason: ")
    if re.search(r"^(?:⚠|(?:Warning|Caution|Danger):|Quoted text in this command\b)"
                 r"|\b(?:unsafe|dangerous|suspicious|destructive|outside the sandbox)\b", reason, re.I | re.M):
        warnings.append(reason)
    elif reason:
        notes.append(reason)
    if len(title) > 160:
        title = title[:159] + "…"
        cuts.append("Title truncated.")
    # A command or a path that does not fit stays whole. The session layer then shows
    # no buttons: nobody can allow what they have not been able to read.
    warning = "\n".join(warnings)
    if len(warning.encode()) > 1024:
        warning = _clip(warning, 1024)
        cuts.append("Warning truncated.")
    note = "\n".join(dict.fromkeys(filter(None, notes)))
    if len("\n".join([*cuts, note]).encode()) > 1024:
        cuts.append("Note truncated.")
        note = _clip(note, 1024 - len("\n".join(cuts).encode()) - 1)
    if (tool in ("Bash", "Read") and not detail.strip() or tool == "WebFetch" and not url.strip()
            or tool in FILE_TOOLS and (not detail.strip() or not any(
                line.startswith(("+", "-")) for line in diff.splitlines()[3:]))):
        options = [o for o in options if o.role == "reject"]
    return _Approval("1", title, tuple(options), detail, free_text=bool(options),
                     note="\n".join(filter(None, [*cuts, note])), warning=warning, diff=diff, action=action)


def _choice(index, q):
    kind = q.get("kind", "choice")
    require(kind in ("choice", "text"))
    options = []
    for i, o in enumerate(q.get("options", [])):
        hint = "\n\n".join(filter(None, (_text(o.get("description", "")), _text(o.get("preview", "")))))
        options.append(Option(str(i + 1), _text(o["label"]), hint=hint))
    require((kind == "text" and not options) or (kind == "choice" and 2 <= len(options) <= 4))
    require(type(q.get("multiSelect", False)) is bool)
    return Question(str(index + 1), _text(q["question"]), tuple(options),
                    _text(q.get("description", "")), _text(q.get("header", "")),
                    q.get("multiSelect", False), True)


def _request(raw, cwd):
    kind = raw["kind"]
    tool = token(raw["tool"])
    body = raw["input"]
    cwd = _text(raw.get("cwd", cwd))
    require(isinstance(body, dict))
    require(raw.get("via") in ("hook", "keys"))
    if kind == "choice":
        require(tool == "AskUserQuestion" and 1 <= len(body["questions"]) <= 4)
        questions = tuple(_choice(i, q) for i, q in enumerate(body["questions"]))
        require(len({q.title for q in questions}) == len(questions))
    elif kind == "plan":
        # ExitPlanMode's consent is owned by the terminal. Keep the text but
        # let the screen driver verify the actual plan file, menu and keys.
        require(tool == "ExitPlanMode" and raw["via"] == "keys")
        questions = (Question("1", "Would you like to proceed?", detail=_text(body.get("plan", ""))),)
    else:
        require(kind == "approval" and tool not in ("AskUserQuestion", "ExitPlanMode"))
        questions = (_approval(raw, tool, body, cwd),)
    # Without a turn: its id is unique, and one of a background agent stays
    # open when the main turn ends.
    return Request(token(raw["id"]), kind, questions, None, cwd, _text(raw.get("agent", "")), raw=raw)


def _answers(request, answers):
    by_id = {a.question_id: a for a in answers}
    require(len(by_id) == len(answers) == len(request.questions))
    result = []
    for q in request.questions:
        a = by_id.get(q.id)
        require(a and isinstance(a, Answer) and isinstance(a.text, str))
        ids = set(a.options)
        require(len(ids) == len(a.options) and ids <= {o.id for o in q.options})
        if a.text:
            require(q.free_text)
            typed(a.text, newline=False)
        if request.kind == "approval":
            require((len(ids) == 1 or (not ids and a.text)) and (not a.text or ids <= {"no"}))
        else:
            require((ids or a.text) and (q.multi or len(ids) + bool(a.text) == 1))
        result.append(dict(id=q.id, options=sorted(ids), text=a.text))
    return result


class ClaudeBackend:
    def __init__(self, target, peer, changed=None):
        self.target = target
        self.peer = peer
        self.changed = changed
        self.conversation = peer.session
        self.attached = True
        self.turn = self.finished = self._stopped = None
        self.refresh()

    def refresh(self):
        view = self.peer.view
        self.cwd = view["cwd"]
        if view["turn"]:
            self.finished = None
        elif self.turn:
            # Esc and an acknowledged abort are explicit. Other endings are in the record.
            stopped = view.get("held") is True or self.turn == self._stopped
            self.finished = self.turn, "stopped" if stopped else None
        elif self.finished and view.get("held") is True:
            self.finished = self.finished[0], "stopped"
        self.turn = view["turn"]
        self.waiting_for = view.get("waitingFor")
        self.status = view["status"]
        self.requests = self.peer.requests
        self.queued = self.peer.queued
        self.echoes = self.peer.echoes
        self.dropped = self.peer.dropped
        self.builtins = getattr(self.peer, "builtins", None)
        self.held = view.get("held") is True
        self.state = ("needs_you" if self.requests or self.status == "waiting" else
                      "working" if self.turn or self.status == "busy" else "idle")
        can = set()
        # A reload can miss turn.start. Never name the next turn as this one.
        if self.turn or self.status == "idle":
            can.add("turn")
        if self.turn:
            can.add("stop")
        if self.state != "needs_you":
            can.add("requests")
            # After Esc at the Mac Claude takes nothing from a module, until somebody types there.
            if not self.held:
                can.update(("send", "files"))
                if view["engine"] and self.state == "idle":
                    can.add("engine")
        elif self.requests and all(r.raw["via"] == "hook" for r in self.requests.values()):
            can.update(("requests", "answer"))
        # Only submissions still entering through this mod are known. There
        # is no complete queue or support for submitting media in this API.
        self.can = frozenset(can)
        if status := self.target.health:
            status.versioned(view.get("version"))
            status.see("module", "send", True)
            status.see("listener", "send", True)
            status.see("handshake", "send", True)
            status.see("state", "send", True)
            if issue := getattr(self.peer, "status_issue", ()):
                status.see("state", "ask", False, issue, key="status")
            else:
                status.see("state", "ask", True, key="status")
            if view["engine"]:
                status.see("commands", "model", True)
            elif self.builtins is not None:
                missing = tuple(n for n in ("model", "effort") if n not in self.builtins)
                status.see("commands", "model", False, missing or ("command.list",))
            else:
                status.see("commands", "model", False, ("command.list",))

    def detach(self):
        self.attached = False
        self.can = frozenset()
        self.turn = self.waiting_for = None
        self.state = self.status = "idle"
        self.requests = OrderedDict()
        self.queued = self.dropped = ()
        self.echoes = {}
        self.builtins = None
        self.held = False

    def plain(self, text):
        """Begins like a command of another assistant and is none here, a price for
        instance. What begins with a slash is typed: Claude Code 2.1.354 takes no
        path from a plugin, seen with the real one."""
        return text.lstrip()[:1] == "$"

    async def send_next(self, text, files, nonce):
        return await self.send(text, files, nonce, defer=True)

    async def send(self, text, files, nonce, *, defer=False):
        """Reject("terminal"): Claude has none of it, and the terminal can still carry it."""
        require(self.attached, "offline")
        require(not self.held and not any(PICTURE.search(path) for path in files), "terminal")
        require("send" in self.can, "prompt_pending")
        if defer and (self.turn or self.state == "working" or self.queued):
            raise WaitTurn("busy")
        if text or not files:
            typed(text)
        if files:
            text = "".join(part for part, _ in plan([(path, "") for path in files], text))
        return await self.peer.call("send", text=text, nonce=nonce, **({"when": "next"} if defer else {}))

    async def answer(self, request_id, answers):
        request = self.requests.get(request_id)
        require(request and "answer" in self.can, "prompt_changed")
        await self.peer.call("answer", request=request_id, answers=_answers(request, answers))

    async def stop(self, turn):
        require("stop" in self.can and turn == self.turn, "not_running")
        await self.peer.call("stop", turn=turn)
        self._stopped = turn
        if self.finished and self.finished[0] == turn:
            self.finished = turn, "stopped"
            if self.changed:
                self.changed(self.target.terminal_id)

    async def set_engine(self, model, effort):
        require("engine" in self.can, "unavailable")
        require((model or effort) and (model is None or model in ("opus", "sonnet", "fable", "haiku"))
                and (effort is None or effort in ("low", "medium", "high", "xhigh", "max")), "engine")
        await self.peer.call("engine", model=model, effort=effort)


class _Peer:
    def __init__(self, writer):
        self.writer = writer
        self.token = secrets.token_hex(32)
        self.pending = {}
        self.session = self.pane = self.pid = self.group = None
        self.view = None
        self.builtins = None
        self.status_issue = ()

    def matches(self, target):
        # A window that moved to another workspace has another pane id. Its process keeps the old one.
        moved = target.pid and target.group and (target.pid, target.group) == (self.pid, self.group)
        return (self.view is not None and (self.pane == target.pane_id or moved)
                and (not target.session_id or self.session == target.session_id)
                and (not target.pid or not self.pid or target.pid == self.pid)
                and (not target.group or not self.group or target.group == self.group))

    async def snapshot(self, view):
        session, pane = token(view["session"]), token(view["pane"])
        require(self.pane is None or (self.pane, self.session) == (pane, session))
        for key in ("pid", "group"):
            value = view.get(key)
            if value is not None:
                require(type(value) is int and value > 1 and getattr(self, key) in (None, value))
                setattr(self, key, value)
        cwd = _text(view["cwd"])
        require(cwd.startswith("/") and "\0" not in cwd)
        turn = view["turn"]
        require(turn is None or token(turn))
        require(type(view["engine"]) is bool)
        status_issue = ()
        if view["status"] not in ("busy", "waiting", "idle"):
            # Of a later Claude Code. Something is open, and the screen shows it.
            status_issue = ("status",)
            view.update(status="waiting", waitingFor="dialog open", requests=[])
        elif view["status"] == "waiting" and view.get("waitingFor") not in WAITING:
            status_issue = ("waitingFor",)
            view.update(status="waiting", waitingFor="dialog open", requests=[])
        elif view["status"] != "waiting":
            view["waitingFor"] = None
        builtins = None
        if "commands" in view:
            raw_commands = view["commands"]
            if (isinstance(raw_commands, list) and len(raw_commands) <= 256
                    and all(isinstance(name, str) and name for name in raw_commands)):
                builtins = frozenset(raw_commands)
        requests = OrderedDict()
        for raw in view["requests"]:
            if raw.get("kind") == "approval" and raw.get("via") == "hook":
                # An approval may read a file or format up to a frame of
                # arguments. Publish the completed snapshot on the loop.
                r = await asyncio.to_thread(_request, raw, cwd)
            else:
                r = _request(raw, cwd)
            require(r.id not in requests)
            requests[r.id] = r
        queued = tuple(Queued(token(q["id"]), _text(q["text"]), nonce(q["nonce"])) for q in view["queued"])
        echoes = {nonce(n): token(i) for n, i in view["echoes"].items()}
        dropped = tuple(nonce(n) for n in view.get("dropped", ()))
        require(len(echoes) <= 64 and len(dropped) <= 64)
        self.session, self.pane = session, pane
        self.view, self.requests, self.queued, self.echoes, self.dropped = view, requests, queued, echoes, dropped
        self.builtins, self.status_issue = builtins, status_issue

    async def call(self, method, **params):
        require(not self.writer.is_closing(), "offline")
        if method == "send":
            nonce(params["nonce"])
        ident = secrets.token_hex(16)
        data = encode(dict(type=method, token=self.token, session=self.session, id=ident, **params)) + b"\n"
        require(len(data) <= LIMIT, "too_long")
        future = self.pending[ident] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(TIMEOUT):
                self.writer.write(data)
                await self.writer.drain()
                code, into, untaken = await future
        except (OSError, TimeoutError, asyncio.CancelledError):
            # It could be in Claude's input queue. Never reissue via keys.
            raise Uncertain() from None
        finally:
            self.pending.pop(ident, None)
        if code == "unknown":
            raise Uncertain()
        if code == "wait_turn" and params.get("when") == "next":
            raise WaitTurn("busy")
        if code == "unavailable" and method == "send" and "held" not in self.view:
            code = "terminal"  # an older module, which says so only when Claude took nothing
        if code:
            # Claude did take this one, and a hook of the user stopped it there.
            raise (Refused if untaken is False else Reject)(code)
        if method == "send" and into in ("turn", "new"):
            return into

    def result(self, message):
        code = message["code"]
        require(code in ("", "unknown", "wait_turn") or code in MESSAGES)
        if code and message.get("untaken") is True:
            code = "terminal"
        future = self.pending.get(token(message["id"]))
        if future is not None and not future.done():
            future.set_result((code, message.get("into"), message.get("untaken")))

    def close(self):
        self.writer.close()
        for future in self.pending.values():
            if not future.done():
                future.set_result(("unknown", None, None))


def _private(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700)


def _folder():
    return Path(os.getenv("HERDR_LINK_CLAUDE_DIR") or Path.home() / ".config/herdr/claude-link")


@lru_cache(maxsize=4)
def _version(path, modified, size):
    text = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=3, check=True,
                          env=dict(PATH=os.defpath + ":/opt/homebrew/bin", HOME=str(Path.home()))).stdout.decode()
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, found.groups())) if found else ()


def reopen_args(argv, sid, cwd):
    """Only options whose operands have the same meaning in the saved folder."""
    require(argv and all(isinstance(arg, str) and arg and arg.isprintable() for arg in argv)
            and Path(argv[0]).name in ("claude", "claude.exe"), "reopen_args")
    kept = []
    i = 1
    while i < len(argv):
        arg = argv[i]
        i += 1
        if arg in ("--continue", "-c"):
            continue
        if arg in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
                   "--verbose", "--chrome", "--no-chrome", "--ide"):
            kept.append(arg)
            continue
        flag, equals, value = arg.partition("=")
        require(flag in ("--model", "--effort", "--permission-mode", "--settings", "--add-dir", "--mcp-config",
                         "--plugin-dir", "--resume", "-r", "--setting-sources", "--append-system-prompt",
                         "--agent", "--fallback-model"), "reopen_args")
        if flag in ("--resume", "-r") and not equals and (i == len(argv) or argv[i].startswith("-")):
            continue  # the current session was chosen in the picker
        if not equals:
            require(i < len(argv), "reopen_args")
            value = argv[i]
            i += 1
        require(value and not value.startswith("-"), "reopen_args")
        if flag in ("--resume", "-r"):
            require(value == sid, "changed")
            continue
        kept.extend([arg] if equals else [arg, value])
        while True:
            if flag in ("--plugin-dir", "--add-dir"):
                require((Path(cwd) / value).is_dir(), "reopen_args")
            if flag in ("--settings", "--mcp-config"):
                if value.lstrip().startswith("{"):
                    try:
                        require(isinstance(json.loads(value), dict), "reopen_args")
                    except (ValueError, RecursionError):
                        raise Reject("reopen_args")
                else:
                    file = Path(cwd) / value
                    require(file.is_file() and os.access(file, os.R_OK), "reopen_args")
            if flag not in ("--add-dir", "--mcp-config") or i == len(argv) or argv[i].startswith("-"):
                break
            value = argv[i]
            kept.append(value)
            i += 1
    return kept


_last_version = None


def last_version():
    return _last_version


def switches():
    """--plugin-dir with a copy of claude-link for a session started here.

    Claude writes its declarations into that folder and reloads it when a file
    changes. So the copy is outside the signed app and named by its content: an
    update of Herdr Link never touches one that a running session uses.
    """
    global _last_version
    version = "unknown"
    stage = None
    try:
        # The terminal's own PATH decides which one runs, so all have to do.
        chosen = os.getenv("HERDR_LINK_CLAUDE")
        found = [Path(p).resolve() for p in ([chosen] if chosen else
                 (Path.home() / ".local/bin/claude", "/opt/homebrew/bin/claude")) if Path(p).exists()]
        if not found:
            return []
        stage = "probe"
        versions = []
        for path in set(found):
            info = path.stat()
            parsed = _version(str(path), info.st_mtime_ns, info.st_size)
            if not parsed:
                trouble.health("claude", "unknown", "send", "probe", ("--version",))
                return []
            versions.append(parsed)
        version = ".".join(map(str, min(versions)))
        _last_version = version
        if min(versions) < MOD_NEEDS:
            return []
        stage = "module"
        source = Path(__file__).resolve().with_name("claude-link")
        files = {name: (source / name).read_bytes() for name in MOD_FILES}
        name = "mod-" + hashlib.sha256(repr(sorted(files.items())).encode()).hexdigest()[:12]
        root = _folder()
        require(root.is_absolute() and _private(root))
        target = root / name
        if not target.is_dir():
            fresh = root / (".new-" + secrets.token_hex(6))
            try:
                for name, data in files.items():
                    (fresh / name).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    (fresh / name).write_bytes(data)
                fresh.rename(target)
            except OSError:
                shutil.rmtree(fresh, ignore_errors=True)
                if not target.is_dir():  # not even another bridge did it
                    raise
        require(not target.is_symlink() and all(not (target / name).is_symlink() and (target / name).read_bytes() == data
                                                for name, data in files.items()))
        return ["--plugin-dir", str(target)]
    except (OSError, ValueError, subprocess.SubprocessError, Reject):
        if stage:
            trouble.health("claude", version, "send", stage, ("--version",) if stage == "probe" else ())
        return []


def refresh():
    """The copy for sessions started by hand, which Claude loads by itself.

    Only the user puts it there. From then on it follows this bridge. Claude
    loads one of the two when a session started here brings its own.
    """
    target = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "skills/herdr-link"
    source = Path(__file__).resolve().with_name("claude-link")
    try:
        if target.is_symlink() or json.loads((target / MOD_FILES[0]).read_bytes()).get("name") != "herdr-link":
            return
        for name in reversed(MOD_FILES):  # the manifest last
            data = (source / name).read_bytes()
            path = target / name
            if path.is_symlink() or path.is_file() and path.read_bytes() == data:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
            try:
                fresh.write_bytes(data)
                fresh.replace(path)
            finally:
                fresh.unlink(missing_ok=True)
    except (OSError, ValueError, AttributeError):
        pass


def _same_user(sock):
    if sys.platform == "darwin":
        # Darwin SOL_LOCAL = 0. struct xucred begins with version and uid.
        return struct.unpack_from("II", sock.getsockopt(0, socket.LOCAL_PEERCRED, 80))[1] == os.getuid()
    return struct.unpack("iii", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] == os.getuid()


@lru_cache(maxsize=1)
def _module_name():
    """As `switches` calls it. Another bridge brings another one, so once is enough."""
    source = Path(__file__).resolve().with_name("claude-link")
    files = {name: (source / name).read_bytes() for name in MOD_FILES}
    return "mod-" + hashlib.sha256(repr(sorted(files.items())).encode()).hexdigest()[:12]


class ClaudeLink(Provider):
    def __init__(self, changed, *, directory=None, herdr_socket=None):
        self.changed = changed
        self.herdr_socket = (herdr_socket or os.getenv("HERDR_SOCKET_PATH")
                             or Path.home() / ".config/herdr/herdr.sock")
        self.directory = Path(directory or _folder())
        self.path = self.directory / (secrets.token_hex(6) + ".sock")
        self.backends: dict[str, ClaudeBackend] = {}
        self.unavailable: dict[str, str] = {}
        self.targets: dict[str, Target] = {}
        self.peers = set()
        self.met = set()  # process and pane of every module that has ever come
        self.server = None
        self.tasks = set()
        self.paused = None
        self._waiters = {}

    async def __aenter__(self):
        try:
            await asyncio.to_thread(refresh)
            self.herdr_socket = await asyncio.to_thread(os.path.realpath, self.herdr_socket)
            if self.directory.is_absolute() and await asyncio.to_thread(_private, self.directory):
                self.server = await asyncio.start_unix_server(self._accept, self.path, limit=LIMIT)
        except (ValueError, OSError):
            pass
        return self

    async def __aexit__(self, *exc):
        if self.server:
            self.server.close()
        for peer in self.peers:
            peer.close()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.server:
            await self.server.wait_closed()

    def _module_arg(self, target):
        prefix = str(self.directory / "mod-")
        for arg in target.argv:
            if arg.startswith("--plugin-dir="):
                arg = arg.split("=", 1)[1]
            if arg.startswith(prefix):
                return arg
        return None

    def _has_module(self, target):
        return self._module_arg(target) is not None

    def _older_module(self, target):
        installed = self._module_arg(target)
        return bool(installed and installed != str(self.directory / _module_name()))

    def resume_missing(self, tid):
        if event := self._waiters.get(tid):
            event.set()

    def update(self, targets):
        current = {k: t for k, t in targets.items() if t.kind == "claude" and t.terminal_id == k}
        if current == self.targets:
            return
        old, self.targets = self.targets, current
        for tid in old.keys() | current.keys():
            if (tid in current and (t := current[tid]).health and self._has_module(t)
                    and (self.server is None or not self._older_module(t))):
                t.health.see("module", "send", True)
                t.health.see("listener", "send", self.server is not None)
            if not self._same(tid, old.get(tid)):
                self.unavailable.pop(tid, None)
                if tid in current:
                    task = asyncio.create_task(self._missing(tid, current[tid]))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
        self._match()

    def _same(self, tid, target):
        now = self.targets.get(tid)
        return now and target and (now.pid, now.group) == (target.pid, target.group)

    def _came(self, target):
        return any(pid == target.pid if pid and target.pid else pane == target.pane_id for pid, pane in self.met)

    async def _missing(self, tid, target):
        """A session that was started without the module never gets it. Opened again it would."""
        event = asyncio.Event()
        self._waiters[tid] = event
        try:
            while True:
                event.clear()
                if self.paused and self.paused(tid):
                    try:
                        await asyncio.wait_for(event.wait(), min(1, MISSING))
                    except TimeoutError:
                        pass
                    if not self._same(tid, target) or self._came(target):
                        return
                    continue
                try:
                    await asyncio.wait_for(event.wait(), MISSING)
                except TimeoutError:
                    if not self._same(tid, target) or self._came(target):
                        return
                    if self.paused and self.paused(tid):
                        continue
                    break
                if not self._same(tid, target) or self._came(target):
                    return
        finally:
            if self._waiters.get(tid) is event:
                del self._waiters[tid]
        given = await asyncio.to_thread(switches)
        if not self._same(tid, target) or self._came(target):
            return
        installed = self._module_arg(target)
        wanted = given[1] if len(given) >= 2 and given[0] == "--plugin-dir" else None
        if installed and (not wanted or installed == wanted):
            if target.health:
                target.health.see("module", "send", True)
                if "handshake" not in target.health.missing:
                    target.health.see("listener" if self.server is None else "state", "send", False)
            return
        if wanted:
            self.unavailable[tid] = "reopen"
            self.changed(tid)

    def _match(self, updated=None):
        for tid in set(self.backends) | set(self.targets):
            old = self.backends.get(tid)
            target = self.targets.get(tid)
            matches = [p for p in self.peers if target and p.matches(target)]
            missed = target and self._came(target) and self.unavailable.pop(tid, None)
            # A double load, two nested CLIs or an overlapping reload can be
            # ambiguous. Hand back to the screen until there is only one.
            peer = matches[0] if len(matches) == 1 else None
            if old and peer is old.peer:
                if old.target == target and updated is not peer:
                    continue
                old.target = target
                old.refresh()
            elif old or peer or missed:
                if old:
                    self.backends.pop(tid).detach()
                if peer:
                    self.backends[tid] = ClaudeBackend(target, peer, self.changed)
            else:
                continue
            self.changed(tid)

    def _attribute(self, message, peer):
        if peer.view is not None:
            matches = [t for t in self.targets.values() if peer.matches(t)]
        elif isinstance(message, dict) and isinstance(message.get("pane"), str):
            pane, pid, group = message["pane"], message.get("pid"), message.get("group")
            matches = [t for t in self.targets.values()
                       if (t.pane_id == pane or pid and group and (t.pid, t.group) == (pid, group))
                       and (not t.pid or not pid or t.pid == pid)
                       and (not t.group or not group or t.group == group)]
        else:
            matches = []
        return matches[0] if len(matches) == 1 else None

    async def _accept(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        peer = _Peer(writer)
        self.peers.add(peer)
        try:
            require(_same_user(writer.get_extra_info("socket")))
            # Filesystem permissions and peer credentials authenticate the
            # user. This ephemeral token binds each frame to one connection.
            # Pane ids are local to one Herdr server. A foreign relay can
            # decline this handshake before disclosing any conversation.
            writer.write(encode(dict(v=2, token=peer.token, server=self.herdr_socket)) + b"\n")
            while True:
                line = await asyncio.wait_for(reader.readline(), 5 if not peer.view else None)
                require(line.endswith(b"\n"))
                message = json.loads(line.decode())
                require(secrets.compare_digest(message.pop("token"), peer.token))
                if message["type"] == "state":
                    server = _text(message["server"])
                    if peer.view is None:
                        if not os.path.isabs(server):
                            break
                        if await asyncio.to_thread(os.path.realpath, server) != self.herdr_socket:
                            break
                    elif server != peer.view["server"]:
                        break
                    if peer.view == message:
                        continue
                    # Older relays do not echo the negotiated version.
                    compatible = message.get("v", 2) == 2
                    try:
                        require(compatible)
                        await peer.snapshot(message)
                    except (ValueError, TypeError, KeyError, AttributeError, Reject):
                        if ((target := self._attribute(message, peer)) and target.health and not self._older_module(target)
                                and (not target.session_id or message.get("session", target.session_id) == target.session_id)
                                and (target.terminal_id not in self.backends or self.backends[target.terminal_id].peer is peer)):
                            target.health.versioned(message.get("version"))
                            target.health.see("module", "send", True)
                            target.health.see("handshake", "send", compatible, ("v",))
                            if compatible:
                                fields = ("session", "cwd", "turn", "status", "requests", "queued", "echoes")
                                missing = tuple(k for k in fields if k not in message)
                                if type(message.get("engine")) is not bool:
                                    missing += ("engine",)
                                target.health.see("state", "send", False, missing)
                        raise
                    self.met.add((peer.pid, peer.pane))
                    self._match(peer)
                elif message["type"] == "result" and peer.view:
                    peer.result(message)
                else:
                    break
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, Reject, struct.error):
            pass
        finally:
            self.tasks.discard(task)
            peer.close()
            self.peers.discard(peer)
            self._match()
