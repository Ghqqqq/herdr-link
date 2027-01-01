"""ScreenDriver input. Each ScreenAction keeps one set of guards through confirmation."""
import asyncio
from contextlib import AsyncExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace
import os
import re
import secrets
import time

import arbiter
from backend import ABILITIES
import builtin_commands
import claude_link
import codex_host
import codex_server
import engine
from folders import Folder, Folders
import health
import screen_files as files
import herdr
import looks
import prompts
import trouble
from ledger import elapsed
from wire import AGENTS, FOCUSED, Reject, WaitTurn, now, require, result, terminal_id, typed


def paste(text):
    return "\x1b[200~" + text + "\x1b[201~"


CODEX_COMMANDS = {c["name"] for c in builtin_commands.USUAL["codex"] + builtin_commands.OTHER["codex"]}
CODEX_PASTE_LIMIT = 1000  # LARGE_PASTE_CHAR_THRESHOLD, in Unicode characters


def codex_path(text):
    word = text.split(None, 1)[0]
    if word in CODEX_COMMANDS or re.fullmatch(r"/prompts:\w[\w.:-]{0,127}", word):
        return False
    return ("/" in word[1:] or "." in word
            or any(c.isupper() or not c.isascii() and c.isalpha() for c in word)
            or os.path.exists(word))


def full_size_path(view, text, agent="codex"):
    # The escape can put a valid 16 KiB message one byte over holds' limit.
    # Check the folded paste's own count, as for a folded attachment caption.
    return len(text.encode()) > 16384 and prompts.joined(agent, view, "", text)


# As in terminal.write_keys, send modified keys as their terminal bytes.
QUEUE_KEYS = {"shift+left": "\x1b[1;2D", "shift+right": "\x1b[1;2C", "ctrl+]": "\x1d"}


def steps(parsed, data, agent):
    if "options" in data:
        require(parsed.prompt.get("multi") is True)
        if "text" in data:
            require(agent in ("agy", "claude") and parsed.prompt.get("freeText") is True)
            plan = prompts.selections(agent, parsed, data["options"], write_in=True)
        else:
            plan = prompts.selections(agent, parsed, data["options"])
    else:
        option = data.get("option", "text")
        plan = parsed.actions.get(option)
        if "text" in data:
            require(parsed.prompt.get("freeText") is True)
        else:
            require((parsed.prompt["kind"] == "menu" and
                     (option == "esc" or option in parsed.prompt.get("flip", ()))) or
                    any(o["id"] == option for o in parsed.prompt["options"]))
    require(plan)
    sequence = []
    placeholders = 0
    for step in plan:
        if step.keys and len(step.keys) > 1:
            # Older recognizers may return several cursor moves in one Step.
            state = step.before or parsed.state
            require(not step.commits and state.focus and state.focus.isdecimal())
            for key in step.keys:
                require(key in ("up", "down"))
                single = replace(step, keys=[key], before=state, recheck=bool(sequence))
                sequence.append(("pane.send_keys", dict(keys=[key]), single))
                state = replace(state, focus=str(int(state.focus) + (1 if key == "down" else -1)))
            continue
        require((step.keys is None) != (step.text is None))
        if step.keys is not None:
            require(step.keys and all(isinstance(k, str) and k for k in step.keys))
            if step.keys[0] in QUEUE_KEYS:
                require(agent == "codex" and parsed.question)
                sequence.append(("pane.send_text", dict(text=QUEUE_KEYS[step.keys[0]]), step))
            elif step.keys[0] in ("pageup", "pagedown"):
                # Herdr has no named page keys. Use the terminal's bytes.
                from terminal import KEYS
                require(agent == "claude" and data.get("option") in parsed.prompt.get("flip", ()))
                sequence.append(("pane.send_text", dict(text=KEYS[step.keys[0]].decode()), step))
            else:
                sequence.append(("pane.send_keys", dict(keys=step.keys), step))
        else:
            value = step.text
            if value == "$text":
                placeholders += 1
                require("text" in data)
                value = paste(data["text"])
            else:
                value = typed(value)
            sequence.append(("pane.send_text", dict(text=value), step))
    require(placeholders == int("text" in data))
    return sequence


def turn(p):
    if p and p["kind"] != "shell" and p["agent_status"] == "working" and not p["launch_pending"]:
        return herdr.identity(p), p["agent_name"], p["sequence"], p["completion_seq"]


INTERRUPTED = {
    "claude": "⎿ Interrupted · What should Claude do instead?",
    "agy": "⎿ Interrupted · What should Antigravity CLI do instead?",
    "codex": "■ Conversation interrupted - use /feedback if something went wrong",
}

FULL_ACCESS = {
    "claude": "--dangerously-skip-permissions",
    "codex": "--dangerously-bypass-approvals-and-sandbox",
    "agy": "--dangerously-skip-permissions",
}


def interruptions(agent, text):
    line = INTERRUPTED[agent]
    return sum(" ".join(row.split()) == line for row in text.splitlines())


class Redraw(Reject):
    """A possible dialog without a parsed prompt. Never authorize input."""


class QueueMoved(Reject):
    """Same answer and fingerprint, different first key."""

    def __init__(self, parsed):
        super().__init__("prompt_changed")
        self.parsed = parsed


@dataclass(frozen=True)
class StartupFrame:
    ready: dict | None = None
    dialog: str | None = None
    trust: tuple | None = None


class ScreenAction:
    def __init__(self, worker, data, *, startup=None):
        self.worker = worker
        self.inbox = worker.inbox
        self.received_online = self.inbox is not None and self.inbox.online
        self.startup = startup  # internal answer under its launch's lock and nonce
        self.serial = worker.serial
        self.data = data
        self.kind = data["type"]
        self.tid = data.get("id") or data["ref"]
        self.target = data.get("id")
        self.nonce = data["nonce"]
        self.issued = False
        self.tick_issued = False
        self.text_issued = False
        self.wait_until = self.paste_until = None
        self.told_waiting = False
        self.saw_paste = False
        self.message = data.get("text", "")
        self.unpadded = None
        self.check_editor = None
        self.last_view = self.last_draft = None
        self.navigation = None
        self.dismissing = False
        self.viewer_keys = set()
        if data.get("close") or self.kind == "close":
            # Pin the displayed command before waiting behind other input.
            self.closing_command = self.inbox.commands.get(self.tid)
            self.closing_page = self.inbox.menus.get(self.tid)
        self.before_paste = None
        self.erase_until = None
        self.first = self.kind == "launch" and "text" in data
        self.own_page = False
        self.page = (self.kind == "answer" and data.get("option") == "esc"
                     and data["prompt"] == data["fp"])
        self.switches = []
        self.launch_engine = None
        self.answered = None
        self.answering_question = False
        self.group = None
        self.input_process = None
        if self.kind == "stop":
            self.leave_queue = None
            observed = self.inbox.panes.get(self.tid, {})
            self.requested_turn = turn(observed)
            session = self.inbox.sessions.panes.get(self.tid)
            self.seen_turn = session.running if session and (session.has("stop") or session.moving()) else None
            self.run_group = observed.get("run_group")
            self.run = observed.get("run")
            self.run_at = observed.get("run_at", 0)
        self.start_group = None
        self.bound_session = None

    def closes(self):
        """A message may close the page in its way: when the user says so, or when it is one that asks for nothing."""
        page = self.inbox and self.kind == "send" and self.inbox.menus.get(self.tid)
        self.own_page = self.own_page or bool(page and page.own)
        return bool(self.data.get("close") or self.own_page)

    def connected(self):
        # Shutdown cancels even a queued executor write. Leave the reservation
        # for recovery, unlike an ordinary loss of the phone connection.
        if self.worker.stop.is_set():
            raise asyncio.CancelledError
        if self.startup:
            require(elapsed() < self.startup.until, "expired")
            return
        if self.kind in ("send", "rename", "engine.set") or (self.kind == "launch" and self.issued):
            return
        if self.kind == "answer":
            require(self.received_online and self.inbox.online, "prompt_changed")
        require(self.serial == self.worker.serial,
                "prompt_changed" if self.kind == "answer" else "offline")

    def check_input(self):
        # Called on the writing thread after the last look, including Esc
        # from leave_viewer and the unreserved queue/startup helpers.
        self.connected()
        if self.kind == "send":
            self.check_time()
            if self.data.get("when") and self.dispatching and getattr(self, "last_target", None):
                self.check_next(self.last_target)
        if self.inbox is not None:
            session = self.inbox.sessions.panes.get(self.target or self.tid)
            if session:
                if self.kind == "answer":
                    # The start of a window has just read its question itself.
                    # Between two Esc the page is claimed by this answer, so nobody else is offered it.
                    require(self.startup or not session.owns() or session.screen_menu()
                            or self.page and self.tid in self.inbox.menus, "prompt_changed")
                else:
                    require(not session.locked, "prompt_pending")
                    require(not session.moving(), "busy")
                require(not session.pending or not session.locked, "prompt_pending")

    async def write(self, method, *, commits=True, mark=None, tick=False, guard=None, **params):
        self.connected()
        submitted = None
        attempted = False

        def before_send():
            nonlocal submitted, attempted
            # The socket is already connected. Do the final observations on
            # the writing thread so no executor queue can age the check.
            if method in ("pane.send_keys", "pane.send_text"):
                self.check_input()
            else:
                self.connected()
                if method in ("tab.create", "workspace.create", "agent.start") and "folder" in self.data:
                    self.folders.folder(self.data["folder"])
                    self.connected()
                elif method in ("tab.create", "workspace.create") and getattr(self, "directory", None):
                    self.folders.confirm(self.directory, getattr(self, "resume", None))
                    self.connected()
            if self.erase_until is not None:
                require(elapsed() < self.erase_until, "draft")
            if method == "agent.start":
                require(time.monotonic() < self.start_deadline, "busy")
                if "reopen" in self.data:
                    self.reopen_starting = True
            if method == "pane.send_text" and (self.kind == "send" or self.first):
                if self.first:
                    require(time.monotonic() < self.deadline and elapsed() < self.until, "busy")
                if self.last_target["kind"] != "shell":
                    if self.paste_until is None:
                        self.paste_until = elapsed() + 8000
                    self.saw_paste = False
                    self.counted = (self.last_target["kind"] == "codex" and
                                    len(params["text"]) - len(paste("")) > CODEX_PASTE_LIMIT)
                    self.weak_until = elapsed() + 550  # usual 300 ms and one fresh guard
                    self.before_paste = self.last_view
                self.text_issued = True
                self.pasted_at = now()
            if mark:
                if (self.last_target["kind"] != "shell" and not self.data.get("files")
                        and not prompts.placeholder(self.message) and params.get("keys") == ["enter"]):
                    key = self.inbox.submission_key(self.last_target)
                    submitted = herdr.note_enter(self.last_target, key, self.last_stamp, self.message, self.unpadded,
                                                 prompts.draft(self.last_target["kind"], self.last_view))
                self.worker.loop.call_soon_threadsafe(mark, self.pasted_at)
            if (self.closes() or self.page) and params.get("keys") == ["esc"]:
                navigation = self.navigation if self.page else self.navigation[1]
                self.dismissing = self.last_stamp[0], navigation, self.last_view
            if self.kind == "engine.set" and self.agent == "claude" and commits:
                if params.get("text") == paste("/model"):
                    self.check_paste_time()
                    self.pasted, self.command_seen = True, False
                elif params.get("keys") == ["enter"] and self.check_editor:
                    self.opening = True
                elif params.get("text") == "s" or params.get("keys") == ["enter"]:
                    self.committed_at = now()
            self.issued |= commits
            self.tick_issued |= tick
            attempted = True

        def issue():
            if method in ("tab.create", "workspace.create"):
                # Resolve after both locks and the executor wait. Never use
                # the phone's display path as a filesystem location.
                if "folder" in self.data:
                    cwd = self.folders.lookup(self.data["folder"]).path
                    snapshot = herdr.api("session.snapshot")["snapshot"]
                    self.previous = {row.get(k) for row in snapshot["panes"] for k in ("terminal_id", "pane_id")}
                    workspace = next((row["workspace_id"] for row in herdr._panes(snapshot).values()
                                      if row["project"] == cwd
                                      and isinstance(row.get("workspace_id"), str) and row["workspace_id"]),
                                     snapshot.get("focused_workspace_id"))
                    require(isinstance(workspace, str) and workspace, "gone")
                    p = dict(workspace_id=workspace, project=cwd)
                else:
                    p, self.previous = herdr.launch_location(None if self.tid == FOCUSED else self.tid,
                                                             desktop="cwd" in params)
                if p:
                    if "folderKey" in self.data:
                        require(arbiter.digest(p["project"]) == self.data["folderKey"], "folder_gone")
                    if self.tid != FOCUSED and "path" in self.data:
                        require(herdr.project_labels(p)["path"] == self.data["path"], "changed")
                    params.update(workspace_id=p["workspace_id"], cwd=p["project"])
                if "resume" in self.data:
                    params["cwd"] = self.resume.cwd
                self.cwd = params["cwd"]
                if "reopen" in self.data:
                    self.scope = herdr.startup_scope(self.cwd) if self.full_access else None
                elif self.directory:
                    require(self.directory.path == self.cwd, "changed")
            try:
                reply = herdr.api(method, before_send=before_send, guard=guard, **params)
            except Reject as exc:
                # Only a refusal before sendall can be a repaint.
                if attempted and (self.kind == "send" or self.first):
                    raise herdr.ApiError() from exc
                raise
            except (OSError, herdr.ApiError) as exc:
                # The last look failed and nothing has left. A slow Mac is no edit.
                if self.kind == "send" and not attempted:
                    raise Redraw("unavailable") from exc
                raise
            if submitted:
                submitted["group"] = self.group
            return reply

        operation = self.worker.io(issue)
        try:
            return await asyncio.shield(operation)
        except asyncio.CancelledError:
            # Keep the input lock until a write already running has stopped.
            await asyncio.gather(operation, return_exceptions=True)
            raise

    def untouched(self):
        return not (self.issued or self.text_issued or self.viewer_keys or self.dismissing)

    def check_time(self):
        if self.data.get("when"):
            require(not self.cancelled.is_set(), "gone")
        require(-300_000 <= now() - self.data["madeAt"] <= 43_200_000, "expired")
        if self.wait_until is not None and self.untouched():
            require(elapsed() < self.wait_until, self.wait_code)
        if self.paste_until is not None and not self.erase_until:
            require(elapsed() < self.paste_until, "bottom")

    def check_recipient(self, p):
        # An unknown program cannot be written to, but it can be closed.
        require(self.data["agent"] == p["kind"] and (self.kind == "close" or not p["unsupported"]), "changed")
        self.inbox.check_recipient(p, self.data["key"])

    def check_target(self, initial, current):
        if self.kind in ("send", "engine.set"):
            self.check_recipient(current)
        require(all(initial[k] == current[k] for k in ("pane_id", "kind", "agent_name")), "changed")
        # An agent may first report its session between paste and Enter.
        # Pin that first id even if the inbox has not caught up yet.
        expected = self.bound_session or initial["agent_session"]
        require(not expected or current["agent_session"] == expected, "changed")
        self.bound_session = current["agent_session"]
        require(not current["unsupported"] and (self.answered or not current["launch_pending"]), "busy")
        if self.data.get("when") and self.dispatching:
            self.check_next(current)
        if self.first and (not self.text_issued or self.answered) and current["agent_status"] != "blocked":
            require(self.editor_status(current), "busy")

    def editor_status(self, p):
        # Herdr may still be starting after the trust answer. The claimed
        # appearance must first be retired by positive evidence, then the
        # editor must pass both empty looks and the normal paste/Enter guards.
        return (p["agent_status"] in ("idle", "done") or
                (self.answered and (p["agent_status"] == "unknown" or
                                    (p["agent_status"] == "blocked" and p["launch_pending"]))))

    def follows_escape(self, p, parsed, stamp, view, navigation):
        if not self.dismissing or not navigation:
            return False
        appearance, previous, before = self.dismissing
        if (stamp[0], navigation) == (appearance, previous):
            return (before == view or bool(prompts.navigation(p["kind"], parsed, view))
                    or p["kind"] == "claude" and prompts.claude_modal(view))
        # Codex returns from reasoning level to model, or from advanced
        # reasoning to the level list. Another picker is not a parent.
        command = self.inbox.commands.get(self.tid)
        if p["kind"] == "codex" and command and command[2] == "/model" and parsed:
            child = prompts.model_panel("codex", before)
            parent = prompts.model_panel("codex", view)
            return bool(child and parent and parent[2] == child[2] - 1)
        return False

    def leave_viewer(self, p, view, record, group):
        viewer = prompts.codex_viewer(view)
        if not viewer:
            return
        require(self.kind in ("send", "answer", "engine.set") and self.nonce and not self.issued,
                "prompt_pending")
        # Never repeat Esc on the same paint. The next Esc could stop a turn.
        require(len(self.viewer_keys) < 3, "prompt_pending")
        if viewer in self.viewer_keys:
            raise Redraw("prompt_pending")

        @contextmanager
        def guard():
            with nullcontext(record) if record else arbiter.record(self.tid) as locked:
                current = herdr.resolve(self.tid)
                self.check_target(p, current)
                require(not (current.get("scroll") or {}).get("offset_from_bottom"), "bottom")
                started = elapsed()
                fresh = herdr.screen(current, bottom=True)
                if prompts.codex_viewer(fresh) != viewer:
                    raise Redraw("prompt_pending")
                require(self.input_group(current) == group, "changed")
                latest = herdr.resolve(self.tid)
                self.check_target(p, latest)
                herdr.confirm_recipient(latest, fresh)
                if self.kind == "send":
                    self.check_window(p, latest, fresh)
                require(not locked.backend_waiting(), "prompt_pending")
                require(herdr.same_viewport(current, latest) and elapsed() - started <= 250, "busy")
                if self.kind == "send":
                    self.check_time()
                self.viewer_keys.add(viewer)
                yield

        herdr.api("pane.send_keys", pane_id=p["pane_id"], keys=["esc"], guard=guard, before_send=self.check_input)
        raise Redraw("prompt_pending")

    def input_group(self, p):
        if self.kind != "send" and not self.first:
            return herdr.foreground(p)

        def pin(procs):
            seen = [(proc.get("pid"), proc.get("started_at")) for proc in procs]
            require(self.input_process is None or self.input_process in seen, "changed")
            self.input_process = self.input_process or seen[0]

        return herdr.foreground(p, None, pin)

    def no_prompt(self, initial, record=None, dismiss=None, *, submitted=False):
        self.navigation = None
        tid = initial["terminal_id"]
        p = herdr.resolve(tid) if self.group is not None else initial
        self.check_target(initial, p)
        if self.group is None:
            self.group = self.input_group(p)
        elif self.kind == "send" and (self.wait_until is not None or self.text_issued):
            require(self.input_group(p) == self.group, "changed")
        if self.start_group is not None:
            require(self.group == self.start_group, "changed")
        started = elapsed()
        self.last_view = self.last_draft = None
        navigating = self.kind == "send" or self.page
        command = navigating and (not self.text_issued or submitted) and self.inbox.command_active(p)
        try:
            inspect = self.inbox.inspect_command if command else herdr.inspect_dialog
            if record is None and self.kind == "send" and self.untouched():
                with arbiter.record(tid, background=True) as locked:
                    parsed, pending, stamp, view = inspect(p, record=locked)
            else:
                parsed, pending, stamp, view = inspect(p, record=record)
        except Reject as exc:
            if str(exc) == "bottom" and p["agent_status"] == "blocked":
                raise Redraw("prompt_pending")
            raise
        self.last_view = view
        require(view.text.strip(), "bottom")
        if (navigating and not pending and not parsed and (command or tid in self.inbox.dialogs)
                and self.inbox.unknown_panel(p, view)):
            pending = True
        if p["kind"] == "codex" and view.codex_side:
            self.leave_viewer(p, view, record, self.group)
        if (self.kind == "send" or self.first) and p["kind"] != "shell":
            require(not prompts.elsewhere(p["kind"], view) and
                    not (self.text_issued and prompts.away(p["kind"], view)), "prompt_pending")
        if self.kind == "engine.set" and p["kind"] == "claude":
            if not self.saved:
                self.remember_screen(view)
            elif dismiss is None and not self.check_editor:
                # A verification paste still requires the same ordinary
                # main editor at the writing boundary.
                require(self.check_frame("editor", parsed, view, claimed=stamp[2]) == "editor", "bottom")
        if self.kind == "stop" and p["kind"] == "codex":
            if self.leave_queue:
                require(parsed and not stamp[2] and parsed.prompt["fp"] == self.leave_queue
                        and "⇧→ main prompt" in view.text.rstrip().splitlines()[-1], "prompt_changed")
                parsed, pending = None, False
            elif parsed and getattr(parsed, "question", False) and not stamp[2]:
                if parsed.state.mode == "folded" and prompts.composer("codex", view) == "":
                    parsed, pending = None, False
                elif self.left:
                    raise Redraw("prompt_pending")
            if self.left_queue:
                require(prompts.composer("codex", view) == "", "bottom")
        if command and pending and p["kind"] == "claude" and turn(p):
            command = prompts.claude_modal(view)
        if command and pending:
            navigation = prompts.navigation(p["kind"], parsed, view, command=True)
            if self.page:
                if not self.dismissing or self.follows_escape(p, parsed, stamp, view, navigation):
                    self.navigation = navigation
            elif token := self.inbox.page_token(tid, stamp, navigation):
                menu = self.inbox.menus.get(tid)
                matches = menu and menu.matches(stamp, navigation)
                if menu and self.closes() and not parsed and prompts.own_page(p["kind"], view):
                    # What stands there now, not what stood there when the message came.
                    matches = not self.dismissing or self.follows_escape(p, parsed, stamp, view, navigation)
                elif self.data.get("close"):
                    owner = self.inbox.commands.get(tid)
                    matches = (owner and owner == self.closing_command and owner[4] <= self.data["madeAt"]
                               and (self.follows_escape(p, parsed, stamp, view, navigation) if self.dismissing
                                    else matches and menu is self.closing_page))
                if matches:
                    self.navigation = token, navigation
        if self.page and not self.issued:
            token = self.inbox.page_token(tid, stamp, self.navigation)
            require(command and not parsed and token == self.data["prompt"]
                    and self.inbox.pages.get(tid) == (token, self.navigation), "stale")
        if dismiss is not None and self.kind == "engine.set":
            expected, panel = dismiss
            identity = prompts.claude_model_identity(parsed, view) if p["kind"] == "claude" else stamp
            if p["kind"] == "claude":
                claimed = stamp[2] and (not self.claim or record.data.get("owner") != self.claim)
                if self.check_frame("picker", parsed, view, claimed=claimed) == "cut":
                    raise Redraw("prompt_pending")
            require((not turn(p) or p["kind"] == "claude") and identity and identity == expected and
                    prompts.model_panel(p["kind"], view) == panel and
                    (not stamp[2] or (self.claim and record.data.get("owner") == self.claim)) and
                    (not parsed or (parsed.prompt["kind"] == "menu" and parsed.prompt["title"] == panel[0])),
                    "prompt_changed")
        elif dismiss is not None:
            if self.page:
                require(command and tid in self.inbox.menus and
                        (not stamp[2] or record.data.get("owner") == self.claim),
                        "stale")
            # The editor or a request can replace a page between the two
            # looks. Only this same navigation screen permits one Esc.
            if dismiss != self.navigation:
                raise Redraw("prompt_pending")
        elif parsed or self.navigation is not None:
            raise Reject("prompt_pending")
        elif pending or (not self.page and p["agent_status"] == "blocked" and not self.editor_status(p)):
            if self.text_issued and pending:
                raise Reject("prompt_pending")
            if (self.kind == "send" or self.first) and p["kind"] != "shell":
                # A stale blocked status cannot hide a visible local edit.
                self.last_draft = prompts.draft(p["kind"], view)
                if self.last_draft is not None:
                    if self.text_issued and not self.erase_until:
                        self.verify_paste(p, view)
                    elif self.check_editor:
                        self.check_editor(p, view)
                    else:
                        require(not self.last_draft, "prompt_pending")
            raise Redraw("prompt_pending")
        elif self.kind == "stop":
            require(self.requested_turn and turn(p) == self.requested_turn and self.group == self.run_group, "not_running")
            self.interruptions = interruptions(p["kind"], view.text)
            require(not prompts.elsewhere(p["kind"], view), "unavailable")
            aside = prompts.away(p["kind"], view)
            require(not (aside and self.left), "unavailable")
            self.aside = aside
        elif p["kind"] != "shell":
            if self.kind == "engine.set":
                require(not prompts.elsewhere(p["kind"], view) and not prompts.away(p["kind"], view), "bottom")
            if self.first:
                require(not herdr.startup_splash(p, view), "bottom")
            if p["kind"] == "agy" and (self.text_issued and not self.data.get("files")
                                       or not self.text_issued and self.data.get("sure")):
                # Antigravity keeps attachments outside the pasted text.
                media = prompts.agy_media(view, override=self.data.get("sure", False))
                require(media is not None, "bottom")
                require(media == 0, "draft")
            if self.data.get("sure"):
                require(prompts.safe_to_paste(p["kind"], view), "prompt_pending")
                if not self.text_issued:
                    self.before_paste = view
                    self.last_draft = prompts.draft(p["kind"], view)
                    require(not self.last_draft, "draft")
            if self.text_issued and not self.erase_until:
                self.verify_paste(p, view)
            elif self.check_editor:
                self.check_editor(p, view)
            elif not self.data.get("sure") or self.closes():
                self.last_draft = prompts.draft(p["kind"], view)
                require(self.last_draft is not None, "bottom")
                require(self.last_draft == "", "draft")
        # A slow read or a wait for another observer can outlive the
        # recipient or the turn. Verify both on the writing thread.
        require(self.input_group(p) == self.group, "changed")
        latest = herdr.resolve(tid)
        self.check_target(initial, latest)
        if not herdr.same_viewport(p, latest):
            raise Redraw("bottom")
        if self.kind == "engine.set" and dismiss is None:
            require(self.editor_status(p) and self.editor_status(latest), "busy")
            if self.check_editor and not turn(p) and turn(latest):
                # A turn started during the look. Return now needs the
                # working editor's proof that this is a local command.
                self.check_editor(latest, view)
        if dismiss is not None:
            if any(latest[k] != p[k] for k in ("agent_status", "sequence", "completion_seq")):
                raise Redraw("stale" if self.page else "prompt_pending")
            if self.kind == "send" and (not self.inbox.command_active(latest)
                    or not self.own_page and self.inbox.commands.get(tid) != self.closing_command
                    or tid not in self.inbox.menus):
                self.navigation = None
                raise Reject("prompt_pending")
        elif not self.page and latest["agent_status"] == "blocked" and not (
                self.editor_status(latest) and p["agent_status"] == "blocked" and latest["sequence"] == p["sequence"]):
            raise Redraw("prompt_pending")
        if self.kind == "stop":
            require(turn(latest) == self.requested_turn and
                    self.inbox.panes.get(tid, {}).get("run") == self.run, "not_running")
        self.last_target = latest
        self.last_stamp = stamp
        return started

    async def close_page(self, p):
        page = self.inbox.pages.get(self.tid)
        shown = self.inbox.panes.get(self.tid)
        require(shown and herdr.identity(shown) == herdr.identity(p) and shown["agent_name"] == p["agent_name"]
                and page and page[0] == self.data["prompt"] and self.tid in self.inbox.menus, "stale")
        self.claim = secrets.token_hex(16)
        await self.guarded_write(p, None)
        self.inbox.invalidate(self.tid)
        self.inbox.request_screen(self.tid)

    async def guarded_write(self, p, method, *, dismiss=None, early=None, **params):
        prepare = self.group is None or self.kind == "send" and self.untouched()
        closing = prepare and (self.page or self.closes())
        dismissed, count, retry = None, 0, 0
        normal, proof = early or (time.monotonic(), None)
        deadline = normal + 2
        verifying = self.paste_until is not None and not self.erase_until
        redrawing = False

        @contextmanager
        def guard(dismiss=dismiss):
            # The identity and foreground RPCs after the read can stall.
            # Repeat only the look, with the socket already connected.
            until = elapsed() + 2000
            for _ in range(4):
                passive = self.kind == "send" and self.untouched()
                with arbiter.record(p["terminal_id"], background=passive) as record:
                    require(elapsed() < until, "busy")
                    started = self.no_prompt(p, record, dismiss)
                    if passive and not herdr.same_viewport(p, self.last_target):
                        # Recompute the paste for the new window height.
                        raise Redraw("bottom")
                    # Codex can briefly drop its title while painting a paste.
                    # An inconclusive early look leaves the normal guard due.
                    if (proof and self.last_target.get("codex_choices")
                            and not self.last_target.get("terminal_title_stripped") and not self.last_target.get("terminal_title")):
                        raise Redraw("bottom")
                    herdr.confirm_recipient(self.last_target, self.last_view)
                    if self.kind == "send":
                        self.check_window(p, self.last_target, self.last_view)
                    if proof and proof != (self.last_view, self.last_target, self.last_stamp):
                        raise Redraw("bottom")
                    require(not record.backend_waiting(), "prompt_pending")
                    checked = elapsed()
                    require(checked < until, "busy")
                    if checked - started > 250:
                        require(not passive, "busy")
                        continue
                    if verifying:
                        require(checked < self.paste_until, "bottom")
                    elif redrawing or dismiss is not None:
                        require(time.monotonic() < deadline, "prompt_pending" if dismiss is not None else "bottom")
                    if not self.page:
                        yield
                        return
                    record.claim(self.claim)
                    try:
                        require(elapsed() - started <= 250, "busy")
                        yield
                    finally:
                        if not self.issued:
                            record.release()
                            record.save(sync=True)
                    return
            raise Reject("busy")

        while True:
            self.connected()
            if self.kind == "send":
                self.check_time()
            try:
                if prepare or redrawing:
                    try:
                        await self.worker.io(self.no_prompt, p)
                    except (OSError, herdr.ApiError) as exc:
                        if not verifying:
                            raise
                        raise Redraw("unavailable") from exc
                    closing = False  # the editor has been seen, no more Esc
                    if self.page:
                        return
                if prepare:
                    child = self.inbox.process_cache.get(self.tid, (0, None))[1]
                    if isinstance(child, tuple) and not await self.worker.io(herdr.stopped_child, *child):
                        # Brought back since the last scan, which is up to five seconds old.
                        self.inbox.process_cache.pop(self.tid, None)
                    require(self.inbox.state(p) != "stopped", "not_running")
                    if self.first:
                        await self.worker.persist("stage", self.nonce, self.target, True)
                    prepare = False
                return await self.write(method, pane_id=p["pane_id"], guard=guard, **params)
            except (OSError, herdr.ApiError) as exc:
                if self.kind == "send" and self.untouched():
                    raise Redraw("unavailable") from exc
                raise
            except WaitTurn:
                raise
            except Reject as exc:
                if (self.kind == "send" and not self.issued and not self.check_editor
                        and str(exc) == "draft" and self.last_draft
                        and herdr.awaiting_clear(p, self.inbox.submission_key(p), self.group, self.last_draft)):
                    # Enter was acknowledged but the old text is still painted.
                    exc = Redraw("draft")
                if proof and (str(exc) == "bottom" or isinstance(exc, Redraw)):
                    # The last look differed. No key was issued. Restore
                    # the ordinary repaint wait and the full guard.
                    await asyncio.sleep(max(0, normal - time.monotonic()))
                    proof = None
                    continue
                if (self.kind == "engine.set" and p["kind"] == "claude" and dismiss is not None
                        and (isinstance(exc, Redraw) or str(exc) == "bottom") and time.monotonic() < deadline):
                    # A repaint or turn end during the final observation.
                    # The guard declined Esc. Recheck the same panel.
                    await asyncio.sleep(.05)
                    continue
                if self.kind == "engine.set" and p["kind"] == "claude" and dismiss is None and not self.erase_until:
                    # The change owns the queue. Release the terminal for
                    # answers instead of waiting through an overlay here.
                    raise
                if closing and str(exc) == "prompt_pending" and self.navigation is not None:
                    # A settings search can consume Esc without changing
                    # the title. Allow time to repaint before another
                    # guarded key, and only on a page opened by the phone.
                    page = self.navigation
                    if page != dismissed or (self.tid in self.inbox.menus and time.monotonic() >= retry):
                        require(count < 4, "prompt_pending")
                        require(self.inbox.state(p) != "stopped", "not_running")
                        try:
                            await self.write("pane.send_keys", pane_id=p["pane_id"], keys=["esc"],
                                             commits=self.page, guard=lambda: guard(page))
                        except Reject as check:
                            # Busy: somebody looks at the screen just now. No key was sent.
                            if not isinstance(check, Redraw) and str(check) not in ("bottom", "busy"):
                                raise
                        else:
                            dismissed, count = page, count + 1
                            retry = time.monotonic() + .45
                            self.inbox.request_screen(self.tid)
                    exc = Redraw("prompt_pending")
                if self.kind == "send" and self.untouched() and (
                        str(exc) in ("bottom", "busy") or isinstance(exc, Redraw)):
                    raise Redraw(str(exc)) from exc
                # Only retry passive observations. A parsed prompt, a
                # changed recipient or any write failure is final.
                remaining = (self.paste_until - elapsed()) / 1000 if verifying else deadline - time.monotonic()
                if remaining <= 0 or not (str(exc) == "bottom" or isinstance(exc, Redraw)
                                          # Under load a look takes too long or waits for another
                                          # bridge. Giving up here would leave the text without Enter.
                                          or verifying and str(exc) == "busy"):
                    raise
                redrawing = True
                self.weak_until = 0
                await asyncio.sleep(min(.06, remaining))
                if (verifying and elapsed() >= self.paste_until or not verifying and time.monotonic() >= deadline):
                    raise

    def match_draft(self, current, view, expected):
        self.last_draft = prompts.draft(current["kind"], view)
        require(self.last_draft is not None, "bottom")
        require(self.last_draft == expected and expected and herdr.display(expected) == expected
                and not prompts.placeholder(expected)
                and (self.text_issued or not files.media_draft(current["kind"], expected)), "draft")

    async def empty_editor(self, p, expected, *, rejected=False):
        """A fresh, exact match before every erasure. Never retry Ctrl-C."""
        def match(current, view):
            self.match_draft(current, view, expected)
            if rejected:
                require(not turn(current) and prompts.unknown_command(view, expected), "draft")
            # A single blank may be just a missing shortcuts hint. Unlike
            # Ctrl-U, Ctrl-C on a genuinely empty Codex editor can exit it.
            require(not codex or expected.strip(), "draft")

        def inspect(current, view):
            self.last_draft = prompts.draft(current["kind"], view)
            require(self.last_draft is not None, "bottom")
            # A lost focus or a new local edit ends the operation. A
            # newline can become a soft wrap after deleting the last row.
            require(expected.replace("\n", "").startswith(self.last_draft.replace("\n", "")), "draft")

        codex = p["kind"] == "codex"
        key = "ctrl+c" if codex else "ctrl+u"
        self.erase_until = elapsed() + 3000
        try:
            async with asyncio.timeout(3):
                while True:
                    self.check_editor = match
                    await self.guarded_write(p, "pane.send_keys", keys=[key])
                    self.check_editor = inspect
                    while True:
                        await asyncio.sleep(.06)
                        await self.worker.io(self.no_prompt, p)
                        if not self.last_draft:
                            return
                        if self.kind == "engine.set" and p["kind"] == "claude":
                            # /model is one line. A stale repaint only
                            # warrants another look, never Backspace into
                            # a shortened command or a local edit.
                            require(self.last_draft == expected, "draft")
                            continue
                        if not codex:
                            expected = self.last_draft
                            key = "backspace" if key == "ctrl+u" else "ctrl+u"
                            break
        except TimeoutError:
            raise Reject("draft")
        finally:
            self.check_editor = self.erase_until = None

    def override_seen(self, agent, view, text, unpadded):
        before = self.before_paste
        return (elapsed() < self.weak_until and before and
                (prompts.paste_seen(agent, before, view, text) or
                 unpadded and prompts.paste_seen(agent, before, view, unpadded)))

    def verify_paste(self, p, view):
        agent = p["kind"]
        before = self.before_paste
        readable = self.data.get("sure") and prompts.draft(agent, view) is not None
        if readable:
            self.weak_until = 0
        try:
            if self.counted:
                # A literal or clipped echo without the counted fold
                # cannot prove the spaces or an escaped leading slash.
                require(prompts.placeholder(prompts.draft(agent, view) or ""), "draft")
            if self.check_editor:
                self.check_editor(p, view)
            elif self.data.get("sure") and not readable:
                # The explicit override can use a cursor change on the
                # ordinary first look, never after an inconclusive one.
                require(self.override_seen(agent, view, self.message, self.unpadded), "unavailable")
            else:
                require(prompts.holds(agent, view, self.message) or
                        not self.counted and self.unpadded and prompts.holds(agent, view, self.unpadded) or
                        full_size_path(view, self.message, agent), "draft")
        except Reject as exc:
            if str(exc) not in ("bottom", "draft", "unavailable"):
                raise
            self.last_draft = prompts.draft(agent, view)
            # A stale paint of the previous piece is possible only up
            # to the first proof. A later disappearance is an edit.
            if self.last_draft is None:
                raise Redraw("unavailable" if self.data.get("sure") else "bottom") from exc
            if not self.saw_paste and before and self.last_draft == (prompts.draft(agent, before) or ""):
                raise Redraw(str(exc)) from exc
            if self.counted:
                raise Reject("paste_unverified") from exc
            if str(exc) == "bottom":
                raise Reject("unavailable") from exc
            raise
        self.saw_paste = True

    async def paste_look(self, p, *, quick=False):
        normal = time.monotonic() + .3
        before, stamp = self.last_target, self.last_stamp
        if not quick:
            await asyncio.sleep(.3)
        while True:
            self.connected()
            if self.kind == "send":
                self.check_time()
            require(elapsed() < self.paste_until, "bottom")
            try:
                await self.worker.io(self.no_prompt, p)
            except (Reject, OSError, herdr.ApiError) as exc:
                if isinstance(exc, Reject) and not isinstance(exc, Redraw) and str(exc) not in ("bottom", "busy"):
                    raise
                self.weak_until = 0
                remaining = self.paste_until - elapsed()
                if remaining > 0:
                    await asyncio.sleep(min(.06, remaining / 1000))
                if elapsed() >= self.paste_until:
                    if self.counted and not self.saw_paste:
                        raise Reject("paste_unreadable") from exc
                    raise
                continue
            require(elapsed() < self.paste_until, "bottom")
            if not quick:
                return
            view, latest = self.last_view, self.last_target
            if (self.last_stamp == stamp and not view.panel and not view.codex_side
                    and herdr.identity(before) == herdr.identity(latest) and herdr.same_viewport(before, latest)
                    and all(before.get(k) == latest.get(k) for k in ("agent_status", "sequence", "completion_seq", "focused"))
                    and self.message in view.text and prompts.composer(p["kind"], view) == self.message):
                # The second, identical sample must be the locked Enter guard.
                await asyncio.sleep(.04)
                return normal, (view, latest, stamp)
            await asyncio.sleep(max(0, normal - time.monotonic()))
            return

    async def send(self, p):
        mac = self.data.get("mac")
        attachments = self.data.get("files")
        join = mac and mac["do"] == "join"
        caption = self.data["text"]
        self.message = typed(mac["text"] + "\n" + caption) if join else caption
        self.unpadded = None
        if mac and not join and not attachments:  # files.send validates tokens before touching a draft
            await self.empty_editor(p, mac["text"])
        # Codex parses a leading slash as a command, then drops the escape
        # space from the echo. Only the phone's part may gain this space.
        if p["kind"] == "codex" and caption.startswith("/") and await self.worker.io(codex_path, caption):
            self.unpadded = self.message
            caption = " " + caption
            self.message = mac["text"] + "\n" + caption if join else caption
        text = self.message
        if p["kind"] == "codex" and caption and "\n" in text and text.count("\n") + 1 > herdr.viewport_rows(p) - 5:
            # Two rules and up to three status rows. Codex folds above
            # 1000 Unicode characters, expands the paste and trims on submit.
            caption = caption.ljust(CODEX_PASTE_LIMIT + (0 if join and not attachments else 1))
        elif p["kind"] in ("claude", "agy") and (len(caption) - len(caption.rstrip("\\"))) % 2:
            # Backslash + Return inserts a newline in these two editors.
            caption += " "
        self.message = mac["text"] + "\n" + caption if join else caption
        submit = self.data.get("mode", "submit") == "submit"

        def mark(at):
            if p["kind"] != "shell":
                self.inbox.command(self.last_target, text if not self.data.get("files") else "",
                                   self.data.get("madeAt", 0))
                self.worker.feeds.expect(p, self.nonce, text, at, first=self.first or not p["agent_session"],
                                         unpadded=self.unpadded)

        if attachments:
            return await files.send(self, p, mark, caption)
        # Append, preserving every local character even if the paste
        # fails. A cursor in the middle cannot pass the combined check.
        addition = "\n" + caption if join else caption
        if join:
            self.check_editor = lambda current, view: self.match_draft(current, view, mac["text"])
        await self.guarded_write(p, "pane.send_text", text=paste(addition))
        early = None
        if submit or join or self.data.get("sure"):
            if join:
                def combined(current, view):
                    require(prompts.joined(current["kind"], view, mac["text"], addition)
                            or not self.counted and self.unpadded and prompts.joined(
                                current["kind"], view, mac["text"], "\n" + self.data["text"]), "draft")
                self.check_editor = combined
            if p["kind"] == "shell":
                await asyncio.sleep(.046)
            else:
                quick = (self.kind == "send" and not mac and not self.data.get("sure") and not self.closes()
                         and len(text.encode()) <= 800 and text.isprintable() and not text.lstrip().startswith(("/", "!"))
                         and "@" not in text and "[Image #" not in text and not prompts.placeholder(text)
                         and not self.inbox.command_active(self.last_target))
                early = await self.paste_look(p, quick=quick)
        if submit:
            await self.guarded_write(p, "pane.send_keys", keys=["enter"], mark=mark, early=early)
            if p["kind"] == "codex" and re.fullmatch(r"/[\w:-]+(?: .*)?", text) and not join:
                # A pre-existing notice isn't evidence about this Return.
                if prompts.unknown_command(self.last_view, text):
                    return
                for delay in (.08, .15, .25):
                    await asyncio.sleep(delay)
                    try:
                        await self.worker.io(self.no_prompt, p, submitted=True)
                    except Reject as exc:
                        if str(exc) == "bottom":
                            continue
                        return  # a new editor, page or question owns input
                    if prompts.unknown_command(self.last_view, text):
                        await self.empty_editor(p, text, rejected=True)
                        self.inbox.invalidate(self.tid)
                        self.inbox.request_screen(self.tid)
                        raise Reject("unknown_command")

    async def stop(self, p):
        require(self.data.get("turnAt", self.run_at) >= self.run_at, "not_running")
        self.aside = self.left = self.left_queue = False
        if p["kind"] == "codex" and turn(p):
            parsed = self.inbox.parsed.get(self.tid)
            if parsed and getattr(parsed, "question", False) and parsed.state.mode == "queued":
                require(not parsed.state.draft, "draft")
                self.leave_queue = parsed.prompt["fp"]
                await self.guarded_write(p, "pane.send_text", text=QUEUE_KEYS["shift+right"], commits=False)
                self.leave_queue = None
                self.left = self.left_queue = True
        await self.guarded_write(p, "pane.send_keys", keys=["esc"])
        if self.aside:
            self.left = True
            # The keys were in the list below the editor, and Esc has only
            # left it. Once more, unless the turn has ended by itself.
            await asyncio.sleep(.15)
            try:
                await self.guarded_write(p, "pane.send_keys", keys=["esc"])
            except Reject as exc:
                if str(exc) != "not_running":
                    raise

    def read_step(self, p, previous):
        self.connected()
        current = herdr.resolve(self.tid)
        require(herdr.identity(current) == herdr.identity(p), "prompt_changed")
        parsed, _, stamp, _ = herdr.inspect_dialog(current)
        require(parsed and stamp[0] == previous[0] and
                0 <= stamp[1] - previous[1] <= 1, "prompt_changed")
        return parsed, stamp

    async def wait_ready(self, p, first, step, previous):
        try:
            async with asyncio.timeout(.8):
                while True:
                    parsed, stamp = await self.worker.io(self.read_step, p, previous)
                    if prompts.ready(first, parsed, step, self.data.get("text")):
                        return stamp
                    if "options" in self.data:
                        require(stamp == previous, "prompt_changed")
                    await asyncio.sleep(.04)
        except TimeoutError:
            raise Reject("prompt_changed")

    async def answer(self, p):
        self.inbox.verify(self.data, p)
        stamp = self.inbox.appearances[self.tid]
        first = self.inbox.parsed[self.tid]
        # Older choice and free-text panels predate Parsed.question.
        self.answering_question = first.prompt["kind"] in ("choice", "text")
        try:
            return await self.answer_steps(p, first, stamp)
        except QueueMoved as moved:
            # The guard saw the panel open or fold before the very first
            # write. Rebuild the plan once and guard the new first key too.
            return await self.answer_steps(p, moved.parsed, stamp)

    @classmethod
    async def open_queue(cls, worker, p, first, stamp, frame):
        """Hold a timed question open, or open one whose words are out of
        sight (`first` is None). No answer reservation or claim."""
        tid = p["terminal_id"]
        prompt = worker.inbox.prompts[tid] if first else dict(id="", fp="")
        op = cls(worker, dict(type="answer", id=tid, nonce="", prompt=prompt["id"], fp=prompt["fp"]))
        step = prompts.Step(keys=["shift+left"], commits=False)

        @contextmanager
        def guard():
            with arbiter.record(tid) as record:
                shown = op.answer_view(p)
                started = elapsed()
                if first:
                    current, latest = op.check_answer(record, shown, first, step, 0, stamp, group)
                    require(current.queue_frame and current.queue_frame == frame, "prompt_changed")
                else:
                    latest = op.check_hidden(record, shown, stamp, frame, group)
                require(turn(latest) == turn(p) and latest["agent_status"] == p["agent_status"]
                        and not (latest.get("scroll") or {}).get("offset_from_bottom")
                        and worker.inbox.panes.get(tid, {}).get("run") == p.get("run")
                        and worker.phone and not worker.writing(tid), "prompt_changed")
                # Shared across workers. Even an uncertain write must
                # never lead to a second Shift+Left on this question.
                record.hold_queue(first)
                require(not record.backend_waiting(), "prompt_changed")
                require(elapsed() - started <= 250 and worker.phone, "busy")
                yield

        async with arbiter.active(worker, tid), arbiter.hold(worker, tid):
            op.connected()
            group = await worker.io(herdr.foreground, p)
            await op.write("pane.send_text", pane_id=p["pane_id"], text=QUEUE_KEYS["shift+left"],
                           guard=guard, commits=False)
            if first:
                opened = prompts.Step(before=replace(first.state, mode="queued"))
                await op.wait_ready(p, first, opened, stamp)

    def check_hidden(self, record, p, stamp, frame, group):
        parsed, _, current, view = herdr.inspect_dialog(p, record=record)
        require(not parsed and current == stamp and not record.data.get("opened")
                and prompts.hidden_question(view) == frame and herdr.foreground(p) == group, "prompt_changed")
        latest = herdr.resolve(self.tid)
        require(herdr.identity(latest) == herdr.identity(p) and latest["agent_name"] == p["agent_name"]
                and herdr.same_viewport(p, latest), "prompt_changed")
        herdr.confirm_recipient(latest, view)
        return latest

    async def answer_steps(self, p, first, stamp, *, menu_step=None):
        if menu_step:
            plan = ([("pane.send_keys", dict(keys=menu_step.keys), menu_step)] if menu_step.keys
                    else [("pane.send_text", dict(text=menu_step.text), menu_step)])
        else:
            plan = steps(first, self.data, p["kind"])
        self.claim = secrets.token_hex(16)
        self.toggle = next((o["id"] for o in first.prompt["options"]
                            if "checked" in o and o["id"] == self.data.get("option")), None)
        try:
            group = self.startup.start_group if self.startup else self.group or await self.worker.io(herdr.foreground, p)
        except Reject:
            raise Reject("prompt_changed")
        for index, (method, params, step) in enumerate(plan):
            back = False
            if index:
                try:
                    stamp = await self.wait_ready(p, first, step, stamp)
                except Reject:
                    # Only the same, still-empty agy editor with Esc Back
                    # permits one escape after a paste that did not appear.
                    if not (p["kind"] == "agy" and self.issued and step.keys == ["enter"]
                            and step.before and step.before.mode == "write-in"):
                        raise
                    back = True
                    params = dict(keys=["esc"])
                    step = replace(step, commits=False, before=replace(step.before, draft=""))

            @contextmanager
            def guard():
                # The socket is connected. Repeat only the observation, never
                # anything after yield (including a failed or lost write).
                deadline = elapsed() + 2000
                slow, repaint = 0, False
                while slow < 4:
                    if repaint:
                        # Outside the record, so that other observers can look.
                        time.sleep(.05)
                        repaint = False
                    require(elapsed() < deadline, "busy")
                    with arbiter.record(self.tid) as record:
                        self.connected()
                        shown = self.answer_view(p)
                        started = elapsed()
                        require(started < deadline, "busy")
                        try:
                            self.check_answer(record, shown, first, step, index, stamp, group,
                                              started=started)
                        except Redraw:
                            repaint = True
                            continue
                        if elapsed() - started > 250:
                            slow += 1
                            continue
                        require(elapsed() < deadline, "busy")
                        try:
                            if back:
                                require(record.data.get("owner") == self.claim, "prompt_changed")
                                record.release()
                                record.save(sync=True)
                            elif step.commits:
                                record.data.pop("startup", None)
                                record.claim(self.claim)
                            elif step.keys == ["shift+left"]:
                                record.hold_queue(first)
                            elif self.startup:
                                # Only Claude needs a Down before Enter. Let
                                # observers see that exact cursor transition.
                                record.data["startup"]["moving"] = True
                                record.save()
                            require(not record.backend_waiting(), "prompt_changed")
                            checked = elapsed()
                            require(checked < deadline, "busy")
                            if checked - started > 250:
                                slow += 1
                                continue
                            yield
                            return
                        finally:
                            # before_send sets issued just before sendall.
                            # A crash or uncertain send retains the claim.
                            if not self.issued and record.data.get("owner") == self.claim:
                                record.release()
                                record.save(sync=True)
                raise Reject("busy")

            tick = "options" in self.data and (step.text is not None or step.keys == ["space"])
            await self.write(method, commits=step.commits, tick=tick, guard=guard,
                             pane_id=p["pane_id"], **params)
            if back:
                raise Reject("prompt_changed")
        self.last_step = stamp
        if self.inbox is not None:
            self.inbox.invalidate(self.tid, keep_dialog=True)
            self.inbox.request_screen(self.tid)
        return first

    def answer_view(self, p):
        # Preserve the original turn and startup checks, but a Mac scroll
        # since the first snapshot can change which screen is live.
        shown = herdr.resolve(self.tid)
        require(herdr.identity(shown) == herdr.identity(p) and
                shown["agent_name"] == p["agent_name"], "prompt_changed")
        return dict(p, scroll=shown.get("scroll"), rect=shown["rect"])

    def check_answer(self, record, p, first, step, index, stamp, group, *, started=None):
        parsed, _, current, view = herdr.inspect_dialog(p, record=record)
        if started is not None and elapsed() - started > 250:
            raise Redraw("busy")
        # A write-in can already have claimed this appearance for its
        # paste. Only its own next step may continue that claim.
        ours = self.issued and record.data.get("owner") == self.claim
        # Only our /model picker is owned across passive observations. A
        # cut frame or a stale pane key can rotate an unclaimed appearance.
        # Still require the exact focus, slider and controls at the write.
        changing = self.kind == "engine.set" and p["kind"] == "claude"
        picker = changing and self.picker and first.prompt["kind"] == "menu"
        if changing:
            self.check_frame("picker" if picker else "switch", parsed, view,
                             switch=first.switch_model, claimed=current[2] and not ours)
        require(parsed and (picker or current[:2] == stamp[:2]) and (not current[2] or ours), "prompt_changed")
        if index:
            require(prompts.ready(first, parsed, step, self.data.get("text")), "prompt_changed")
        else:
            if self.kind == "engine.set":
                require(parsed.prompt["fp"] == first.prompt["fp"], "prompt_changed")
            elif not self.startup:
                self.inbox.verify(self.data, p)
            if self.kind != "engine.set":
                require(parsed.prompt["fp"] == self.data["fp"], "prompt_changed")
            if (p["kind"] == "codex" and getattr(first, "question", False)
                    and first.state.mode != parsed.state.mode):
                raise QueueMoved(parsed)
        if step.commits and first.prompt["kind"] == "menu":
            # Compare against the last checked viewport, after any scrolling.
            self.submitted_menu = parsed
            self.last_view = view
        try:
            require(herdr.foreground(p) == group, "prompt_changed")
        except Reject:
            if picker:
                self.picker = False
            raise Reject("prompt_changed")
        latest = herdr.resolve(self.tid)
        if not herdr.same_viewport(p, latest):
            raise Redraw("prompt_changed")
        if self.kind == "engine.set":
            self.check_target(p, latest)
            require(not turn(latest) or p["kind"] == "claude", "busy")
            if p["kind"] == "claude":
                # A notice can first appear in the final observation
                # before an arrow, session save or switch confirmation.
                self.remember_screen(view)
            if p["kind"] == "claude" and any(
                    latest[k] != p[k] for k in ("agent_status", "sequence", "completion_seq")):
                # The switch warning can become blocked between the two
                # looks. Verify the identical appearance under that status.
                again, _, checked, latest_view = herdr.inspect_dialog(latest, record=record)
                self.remember_screen(latest_view)
                self.check_frame("picker" if picker else "switch", again, latest_view,
                                 switch=first.switch_model, claimed=checked[2])
                require(again and checked == current and again.prompt["fp"] == first.prompt["fp"],
                        "prompt_changed")
        require(herdr.identity(latest) == herdr.identity(p) and
                latest["agent_name"] == p["agent_name"], "prompt_changed")
        try:
            herdr.confirm_recipient(latest, view)
        except Reject:
            raise Reject("prompt_changed")
        if p["kind"] == "codex" and view.codex_side:
            self.leave_viewer(p, view, record, group)
        if self.startup:
            launch = self.startup
            require(herdr.startup_open(record, launch.start_name) and
                    latest["terminal_id"] == launch.target and latest["pane_id"] == launch.pid and
                    latest["kind"] == launch.data["kind"] and latest["agent_name"] == launch.start_name and
                    herdr.startup_status(latest) and
                    (latest["sequence"] == p["sequence"] or
                     (p["agent_status"] == "unknown" and latest["agent_status"] == "blocked")) and
                    herdr.matches_folder(launch.scope, launch.cwd, latest, parsed.trust), "prompt_changed")
        self.connected()
        return parsed, latest

    def evidence(self, current, first):
        with arbiter.record(self.tid) as record:
            parsed, pending, stamp, view = herdr.inspect_dialog(current, record=record)
            if first and self.data.get("option") in first.prompt.get("flip", ()):
                if record.data.get("owner") == self.claim and prompts.flipped(first, parsed, self.data["option"]):
                    record.release()
                    record.save(sync=True)
                    return "flip", (parsed, pending, record.stamp())
                return None, None
            if first and self.toggle:
                if (parsed and stamp[0] == self.last_step[0] and stamp[1] == self.last_step[1] + 1
                        and record.data.get("owner") == self.claim
                        and set(first.state.checked) ^ set(parsed.state.checked) == {self.toggle}):
                    record.release()
                    record.save(sync=True)
                    return "toggle", (parsed, pending, record.stamp())
                return None, None
            if first and parsed:
                if getattr(first, "question", False):
                    if not parsed.question:
                        return None, None
                    # A resize can expose a different slice of the same
                    # question. Only count a new step or the review.
                    if (first.preview or parsed.preview) and first.prompt.get("step") == parsed.prompt.get("step"):
                        return None, None
                if (first.base == parsed.base or
                        (first.prompt["kind"] == parsed.prompt["kind"] == "menu" and
                         first.prompt["title"] == parsed.prompt["title"] and
                         not prompts.menu_replaced(self.submitted_menu, self.last_view, view))):
                    return None, None
                return parsed.base, None
            if first and first.prompt["kind"] == "menu":
                if not prompts.menu_replaced(self.submitted_menu, self.last_view, view):
                    return None, None
                if prompts.navigation(current["kind"], None, view):
                    # A child page is positive evidence, even though it
                    # has no parsed base to retire the parent's claim.
                    if record.data.get("owner") == self.claim:
                        record.release()
                        record.save(sync=True)
                    return "page", None
                if prompts.clear(current["kind"], view):
                    return "clear", None
                # No buttons or claim release on an unknown screen. A
                # stable transition only confirms the menu key was taken.
                return ("changed", view.text), None
            if pending or not view.text.strip():
                return None, None
            status = current["agent_status"]
            if first:
                if getattr(first, "question", False) and prompts.composer(current["kind"], view) is None:
                    return None, None
                if (getattr(first, "trust", None) and current["launch_pending"] and
                        prompts.composer(current["kind"], view) is not None):
                    return "clear", None
                if status in ("working", "idle", "done", "stopped") and prompts.clear(current["kind"], view):
                    return "clear", None
            else:
                tail = "\n".join(view.text.rstrip().splitlines()[-5:])
                if re.search(r"\besc to (interrupt|stop)\b", tail, re.I):
                    return None, None
                if status in ("idle", "done", "stopped"):
                    return "clear", None
                if (interruptions(current["kind"], tail)
                        and interruptions(current["kind"], view.text) > self.interruptions):
                    return "interrupted", None
            return None, None

    async def confirm(self, p, first):
        evidence = None
        menu = first and first.prompt["kind"] == "menu"
        delay = .08 if menu or (first and self.toggle) else 0
        async with asyncio.timeout(5):
            while True:
                if delay:
                    await asyncio.sleep(delay)
                delay = .08
                try:
                    current = await self.worker.io(herdr.resolve, self.tid)
                    require(herdr.identity(current) == herdr.identity(p), "gone")
                    signal, toggle = await self.worker.io(self.evidence, current, first)
                except Exception as exc:
                    if isinstance(exc, Reject) and str(exc) == "gone":
                        raise
                    evidence = None
                    continue
                if toggle:
                    latest = self.inbox.panes.get(self.tid)
                    if (self.worker.serial == self.serial and latest
                            and herdr.identity(latest) == herdr.identity(current)):
                        self.inbox.observe(latest, *toggle)
                    return
                stamp_time = time.monotonic()
                if not signal:
                    evidence = None
                elif menu and not isinstance(signal, tuple):
                    self.inbox.request_screen(self.tid)
                    return
                elif not evidence or evidence[0] != signal:
                    evidence = signal, stamp_time
                elif stamp_time - evidence[1] >= (.3 if menu else .15):
                    return
                if evidence and not menu:
                    delay = min(delay, .15 - (stamp_time - evidence[1]))

    async def rename(self, p):
        agent, key = self.data.get("agent"), self.data.get("key")

        @contextmanager
        def guard():
            current = herdr.resolve(self.tid)
            require(herdr.identity(current) == herdr.identity(p) and current["kind"] == agent, "changed")
            if current["agent_session"] or agent == "shell":
                require(herdr.recipient(current) == key, "changed")
            else:
                # An unnamed pane has a provisional key and no name to save in history.
                self.inbox.check_recipient(current, key)
            yield

        await self.write("pane.rename", pane_id=p["pane_id"], label=self.data["title"], guard=guard if agent else None)
        if agent and herdr.session_ref(p):
            try:
                from history import remember
            except ImportError:
                return  # A pane can still be renamed without history readers.
            saved = await self.worker.io(remember, p, self.data["title"], agent, key)
            if saved and getattr(self.worker, "history", None):
                self.worker.history.named(saved)

    async def close(self, p):
        inspect = not self.data["working"] and p["kind"] != "shell"
        clean = self.data.get("clean")
        require(not clean or inspect, "close_unclear")
        deadline = elapsed() + 2000
        if ("argv_group" in p and p["argv_group"] is None
                and not self.inbox.process_cache.get(self.tid, (0, None))[1]):
            # The shell may be in front of a stopped, unnamed assistant.
            # Let the normal scanner finish before checking its child.
            self.inbox.process_cache.pop(self.tid, None)
            self.inbox.scanning.set()
            while self.tid not in self.inbox.process_cache and elapsed() < deadline:
                await asyncio.sleep(.06)

        if inspect:
            self.check_recipient(p)
            crew = await self.worker.crews.before_close(p)

        def owned(current):
            return (self.closing_page and self.closing_page.state in ("idle", "done")
                    and self.closing_page is self.inbox.menus.get(self.tid)
                    and self.closing_command == self.inbox.commands.get(self.tid)
                    and self.inbox.command_active(current))

        def target():
            current = herdr.resolve(self.tid)
            require(current["pane_id"] == p["pane_id"], "changed")
            self.check_recipient(current)
            state = herdr.state(current)
            if inspect:
                require(self.worker.crews.checked(current) is crew, "busy")
            session = self.inbox.sessions.panes.get(self.tid)
            if session and session.has("turn"):
                require(self.data["working"] or session.state(current) not in ("working", "needs_you"), "at_work")
            require(self.data["working"] or state not in ("working", "needs_you")
                    or state == "needs_you" and owned(current), "at_work")
            if clean:
                require(current["agent_status"] in ("idle", "done", "stopped"), "close_unclear")
            return current

        @contextmanager
        def guard():
            with arbiter.record(self.tid) if inspect or p["kind"] == "codex" else nullcontext() as record:
                current = target()
                view = None
                child = self.inbox.process_cache.get(self.tid, (0, None))[1]
                if inspect:
                    try:
                        read = self.inbox.inspect_command if owned(current) else herdr.inspect_dialog
                        parsed, pending, stamp, view = read(current, record=record)
                        received = elapsed()
                    except Reject as exc:
                        if str(exc) == "bottom":
                            raise Redraw("at_work")
                        raise
                    kind = current["kind"]
                    menu = (owned(current) and not stamp[2] and self.closing_page.matches(
                        stamp, prompts.navigation(kind, parsed, view, command=True)))
                    require(menu or not parsed and herdr.state(current) != "needs_you", "at_work")
                    stopped = herdr.state(current) == "stopped"
                    # Several at once: only those with nothing left to lose.
                    if clean and not (stopped or child):
                        draft = prompts.draft(kind, view)
                        require(draft is not None, "close_unclear")
                        require(not draft, "draft")
                    if not menu and (pending or not (stopped or child or prompts.clear(kind, view)
                                                     or prompts.draft(kind, view))):
                        raise Redraw("at_work")
                if child:
                    info = herdr.process(current)
                    require(herdr.shell_foreground(info) and info["shell_pid"] == child[0]
                            and herdr.stopped_child(*child), "at_work")
                elif "argv_session" in current or "binding_group" in current:
                    herdr.foreground(current)
                if inspect:
                    latest = target()
                    require(not menu or owned(latest), "at_work")
                    require(menu or herdr.state(latest) != "needs_you", "at_work")
                    require(not stopped or herdr.state(latest) == "stopped", "at_work")
                    if not herdr.same_viewport(current, latest) or current.get("sequence") != latest.get("sequence"):
                        raise Redraw("at_work")
                    current = latest
                herdr.confirm_recipient(current, view)
                if inspect and (elapsed() - received > 250 or elapsed() >= deadline):
                    raise Redraw("at_work")
                yield

        try:
            while True:
                try:
                    await self.write("pane.close", pane_id=p["pane_id"], guard=guard)
                    break
                except (Redraw, herdr.ViewportChanged):
                    require(not self.issued and elapsed() < deadline, "close_unclear")
                    await asyncio.sleep(.06)
                    require(elapsed() < deadline, "close_unclear")
        except herdr.ApiError:
            self.issued = False
        except Exception:
            if not self.issued:
                raise
        # Whatever the reply was, or was lost: only the list decides.
        until = time.monotonic() + 3
        while True:
            try:
                await self.worker.io(herdr.resolve, self.tid)
            except Reject:
                return
            except Exception:
                pass
            require(time.monotonic() < until, "still_open")
            await asyncio.sleep(.05)

    async def prepare_folder(self, desktop):
        history = getattr(self.worker, "history", None)
        self.folders = getattr(self.worker, "folders", None) or getattr(history, "folders", None) or Folders(self.worker)
        chosen = resume = None
        if "resume" in self.data:
            require(history, "gone")
            resume = history.lookup(self.data["resume"], self.data["kind"])
            cwd = resume.cwd
        elif "folder" in self.data:
            chosen = self.folders.lookup(self.data["folder"])
            cwd = chosen.path
        elif not self.full_access:
            return None, None
        elif desktop:
            cwd = desktop["cwd"]
        elif self.tid == FOCUSED:
            cwd = str(herdr.HOME)
        else:
            pane, _ = await self.worker.io(herdr.launch_location, self.tid)
            cwd = pane["project"]

        def prepare(path):
            folder = resume.launch_directory() if resume else Folder.at(path)
            require(not chosen or chosen == folder, "folder_gone")
            # macOS can allow the stat but refuse opening the directory.
            with folder.open() if chosen or resume else nullcontext():
                return folder, herdr.startup_scope(path) if self.full_access else None

        return await self.folders.read(chosen, prepare, cwd)

    async def launch(self, activity, *, desktop=None):
        kind = self.data["kind"]
        # The home has already resolved its choices. Phone defaults are
        # read after reservation and never enter the request's digest.
        saved = {}
        if kind != "shell" and desktop is None and not {"model", "effort", "access"} <= self.data.keys():
            saved = await self.worker.io(looks.defaults, kind)
        self.full_access = kind != "shell" and self.data.get("access", saved.get("access", "full")) == "full"
        selected = engine.choice(self.data)
        if selected or engine.choice(saved):
            models = await self.worker.engines.models(kind)
            selected = engine.resolve(models, selected, saved)
            if selected:
                self.switches = engine.switches(kind, models, selected)
                if "model" in selected:
                    selected["label"] = next(row["label"] for row in models if row["model"] == selected["model"])
        self.start_choice = selected
        params = desktop or dict(focus=False)
        method = "workspace.create" if desktop and "workspace_id" not in params else "tab.create"
        if kind != "shell" and not desktop:
            params["label"] = AGENTS[kind]
        failure = None
        try:
            self.directory, self.scope = await self.prepare_folder(desktop)
        except Reject as exc:
            if "resume" not in self.data:
                raise
            failure = exc  # An existing window still wins over a missing or inaccessible folder.
        self.connected()
        reference = arbiter.hold(self.worker, self.tid) if desktop is None else nullcontext()
        async with reference, arbiter.active(self.worker, self.tid), arbiter.creation_gate(self.worker, creating=True):
            if "resume" in self.data:
                require(self.worker.history, "gone")
                self.resume = self.worker.history.lookup(self.data["resume"], kind)
                # Same crash-released claim as a stop, scoped to a conversation
                # across workers. A busy claim can still be open by now.
                self.resuming = await activity.enter_async_context(AsyncExitStack())
                claimed = True
                try:
                    await self.resuming.enter_async_context(
                        arbiter.stop_claim(self.worker, ("resume", kind), self.resume.sid))
                except Reject:
                    claimed = False
                # The list may be minutes old. Check all workspaces under
                # the creation gate, even when the old directory is gone.
                panes = await self.worker.io(herdr.snapshot)
                self.connected()
                self.target = self.resume.opened(panes)
                if self.target:
                    return
                require(claimed, "busy")
                if failure:
                    raise failure
            obj = await self.write(method, **params)
            root = obj["root_pane"]
            tid = terminal_id(root["terminal_id"])
            self.pid = root["pane_id"]
            if kind != "shell":
                require(tid not in self.previous and self.pid not in self.previous, "gone")
            self.target = tid
            self.deadline = time.monotonic() + 20
            self.until = elapsed() + 20_000
            if kind != "shell":
                await activity.enter_async_context(arbiter.active(self.worker, self.target))
                await activity.enter_async_context(arbiter.hold(self.worker, self.target, newborn=True))
        if self.first:
            await self.worker.persist("stage", self.nonce, self.target)
            self.inbox.resync.set()
            self.worker.send(dict(result(self.nonce, "pending", tid=self.target), created=True))

    async def start_agent(self):
        kind = self.data["kind"]
        # The shell of the new tab gets ready while the switches are prepared.
        deadline = time.monotonic() + 10
        args = []
        full_access = self.full_access
        facts = None
        if kind == "claude":
            args = await self.worker.io(claude_link.switches)
            if args and (version := claude_link.last_version()):
                facts = dict(version=version)
        elif kind == "codex":
            flags = await self.worker.io(herdr.codex_flags)
            args = ["--no-daemon"] if "--no-daemon" in flags else []
            if "--remote" in flags:
                address = await codex_host.start(self.cwd, self.pid, herdr.SOCKET, full_access)
                old = full_access and "resume" in self.data
                # A private Unix socket is remote to Codex. The terminal must
                # name the same folder as the server, including on resume.
                if address and (not old or await codex_server.grant(address, self.resume.sid, self.cwd)):
                    args = ["--remote", address, "--cd", self.cwd]
                    # Codex refuses to be told so again for an old conversation.
                    full_access = full_access and not old
                elif not address:
                    if failure := codex_host.failed(self.pid):
                        facts = dict(stage=failure[0], names=failure[1])
                else:
                    facts = dict(stage="grant", names=("thread/resume",))
            elif await self.worker.io(herdr.codex_present):
                missing = ("--remote",) if args else ("--no-daemon", "--remote")
                facts = dict(stage="help", names=missing)
                trouble.health("codex", "unknown", "send", "help", missing)
        if full_access:
            args = [*args, FULL_ACCESS[kind]]
        args.extend(self.switches)
        if "resume" in self.data:
            flag = {"claude": "--resume", "codex": "resume", "agy": "--conversation"}[kind]
            args = [flag, self.resume.sid, *args]
        await self.start_in_shell(args, deadline, launch_facts=facts)
        self.launch_engine = self.start_choice

    async def start_in_shell(self, args, deadline, *, guard=None, launch_facts=None):
        kind = self.data["kind"]
        self.start_name = kind + "-" + secrets.token_hex(4)
        if launch_facts:
            health.remember(self.start_name, launch_facts)
        # However long preparation took, the start itself gets its try.
        self.start_deadline = max(deadline, time.monotonic() + 4)
        options = {"args": args} if args else {}
        if self.scope and not await self.worker.io(herdr.arm_startup, self.target, self.start_name):
            self.scope = None
        delay = .08
        while True:
            await asyncio.sleep(min(delay, max(0, self.start_deadline - time.monotonic())))
            require(time.monotonic() < self.start_deadline, "busy")
            try:
                check = await self.worker.io(herdr.resolve, self.target)
                require(time.monotonic() < self.start_deadline, "busy")
                require(check["pane_id"] == self.pid and check["kind"] == "shell"
                        and not check["unsupported"] and not check["launch_pending"], "gone")
                track = self.inbox is not None and kind in ("codex", "agy")
                if track:
                    self.inbox.begin_launch(self.target, self.pid, kind, self.start_name, self.deadline)
                verified = None
                try:
                    started = await self.write("agent.start", name=self.start_name, kind=kind,
                                               pane_id=self.pid, timeout_ms=7000, guard=guard, **options)
                    agent = started.get("agent") or {}
                    require(agent.get("pane_id", self.pid) == self.pid and
                            agent.get("terminal_id", self.target) == self.target and
                            agent.get("name", self.start_name) == self.start_name, "gone")
                    verified = agent
                finally:
                    if track:
                        self.inbox.end_launch(self.target, verified)
                break
            except herdr.ApiError as exc:
                # Only this refusal guarantees no CLI was started. A lost
                # reply or any other error must never trigger another start.
                if str(exc) != "agent_pane_busy":
                    raise
                if "reopen" in self.data:
                    self.reopen_starting = False
                delay = min(.35, delay * 1.5)
        self.session = agent.get("agent_session")
        self.start_group = agent.get("foreground_process_group_id")
        self.saw_agent = False
        if self.inbox is not None:
            self.inbox.resync.set()

    async def wait_for_binding(self, claim):
        # A successful agent.start can still look like a shell to the next
        # client. Keep only the conversation claim, never the input lock.
        async with claim:
            while elapsed() < self.until and not self.worker.stop.is_set():
                p = self.inbox.panes.get(self.target)
                if p and (p["pane_id"] != self.pid or herdr.session_ref(p)):
                    return
                await asyncio.sleep(.2)

    def ready_agent(self):
        p = herdr.resolve(self.target)
        require(p["pane_id"] == self.pid and not p["unsupported"], "gone")
        require(not p["agent_name"] or p["agent_name"] == self.start_name, "gone")
        require(p["kind"] in ("shell", self.data["kind"]), "gone")
        if p["kind"] == "shell" or not p["agent_name"]:
            # The first snapshots after agent.start can still show the shell.
            require(not self.saw_agent, "gone")
            return StartupFrame()
        if self.session:
            require(p["agent_session"] == self.session, "gone")
        if p["agent_session"]:
            if "resume" in self.data or "reopen" in self.data:
                require(self.resume.matches(p), "changed")
            self.session = p["agent_session"]
        info = herdr.process(p)
        if not self.saw_agent and (herdr.shell_foreground(info) or
                                   ("argv_group" in p and p["argv_group"] is None)):
            return StartupFrame()
        group = herdr.foreground(p, info)
        require(self.start_group in (None, group), "gone")
        self.start_group = group
        self.saw_agent = True
        try:
            with arbiter.record(self.target) as record:
                parsed, pending, stamp, view = herdr.inspect_dialog(p, record=record, background=True)
                opening = self.scope and herdr.startup_open(record, self.start_name)
        except Reject as exc:
            if str(exc) in ("bottom", "busy"):
                return StartupFrame()
            raise
        if not self.first and not opening:
            raise Reject("prompt_changed")
        if parsed:
            if opening and not stamp[2] and getattr(parsed, "trust", None) and herdr.startup_status(p):
                require(herdr.matches_folder(self.scope, self.cwd, p, parsed.trust), "changed")
                return StartupFrame(trust=(p, parsed, stamp))
            if parsed.base == self.answered and stamp[2]:
                # This Enter may still be taking effect. Keep the draft
                # through startup, but never make another attempt to answer.
                return StartupFrame()
            raise Reject("prompt_pending")
        if opening or (self.answered and stamp[2]):
            # Unidentified frames neither end startup nor prove an answer
            # took effect. Wait for evidence within the original 20 seconds.
            return StartupFrame()
        if not view.text.strip() or herdr.startup_splash(p, view):
            return StartupFrame()
        # A login or update can own input for as long as launch_pending
        # remains set. Keep ignoring the startup shortcut footer.
        if p["launch_pending"] and not self.answered:
            if not (pending or p["agent_status"] == "blocked") or view.text.rstrip().endswith("← for agents"):
                return StartupFrame()
        if pending or (p["agent_status"] == "blocked" and not self.editor_status(p)):
            return StartupFrame(dialog=view.text)
        if self.editor_status(p) and prompts.composer(p["kind"], view) == "":
            return StartupFrame(ready=p)
        return StartupFrame()

    async def wait_for_start(self):
        ready = False
        dialog = appearance = None
        async with asyncio.timeout_at(self.deadline):
            while True:
                require(elapsed() < self.until, "expired")
                seen = await self.worker.io(self.ready_agent)
                # The appearance includes the recipient, prompt and cursor.
                # A redraw or a missed look starts the 300 ms over. Changes
                # to the model footer or unknown -> blocked don't interrupt it.
                current = seen.trust[2] if seen.trust else None
                if current != appearance:
                    appearance, visible_at = current, time.monotonic()
                elif seen.trust and time.monotonic() - visible_at >= .3:
                    # A separate issue flag is essential. The launch has
                    # already issued tab.create, the answer has issued no key.
                    p, first, stamp = seen.trust
                    require(self.answered is None, "prompt_changed")
                    self.answered = first.base
                    yes = next(o["id"] for o in first.prompt["options"] if o["role"] == "accept")
                    data = dict(type="answer", id=self.target, nonce=self.nonce, fp=first.prompt["fp"], option=yes)
                    await ScreenAction(self.worker, data, startup=self).answer_steps(p, first, stamp)
                    if not self.first:
                        return
                if ready and seen.ready:
                    return seen.ready
                ready = seen.ready is not None
                # Startup footers can look like pickers for one frame.
                # Count only an uninterrupted, post-start appearance.
                if seen.dialog != dialog:
                    dialog, since = seen.dialog, time.monotonic()
                elif dialog is not None and time.monotonic() - since >= 1.5:
                    raise Reject("prompt_pending")
                await asyncio.sleep(.15)

    async def watch_start(self, activity):
        async with activity:
            try:
                await self.wait_for_start()
            except Exception:
                # A launch without a draft was delivered at agent.start.
                # Leave a missed or uncertain question for normal observation.
                if self.inbox is not None:
                    self.inbox.request_screen(self.target)

    async def first_message(self):
        try:
            pane = await self.wait_for_start()
            await self.send(pane)
        except Exception as exc:
            if self.text_issued:
                code = str(exc) if isinstance(exc, Reject) else "unavailable"
                return await self.finish("unknown", code)
            return await self.finish("delivered", "not_sent")
        return await self.finish("delivered")


def live_lines(p, view):
    try:
        text = herdr.plain(view.ansi)
        if text != view.text:
            view = prompts.Screen(text=text, ansi="", cols=view.cols, rows=view.rows, scrolled=view.scrolled)
        lines = prompts.live_lines(p["kind"], view)[:3]
        return [line[:512] for line in herdr.display("\n".join(lines)).splitlines()[:3]]
    except Exception:
        return


class ScreenDriver:
    """Stateless. ScreenAction and ScreenChange hold the per-write editor guards.
    ScreenInbox holds observations shared by successive actions on this pane."""
    can = ABILITIES

    @staticmethod
    async def send(op, pane):
        return await op.send(pane)

    @staticmethod
    async def act(op, pane):
        if op.page:
            return await op.close_page(pane)
        return await getattr(op, op.kind)(pane)

    @staticmethod
    async def engine(op, activity):
        return await op.screen_change(activity)

    @staticmethod
    async def confirm(op, pane, first):
        if not op.page:
            await op.confirm(pane, first)

    @staticmethod
    def describe(op, status, code, extra):
        draft_after_paste = (op.kind == "send" and op.data["agent"] == "claude" and op.text_issued
                             and status == "unknown" and code == "draft")
        if (op.kind == "send" and status == "rejected" or draft_after_paste or op.kind == "engine.set") and op.last_view:
            if code == "draft" and op.last_draft is not None:
                extra["draft"] = herdr.display(op.last_draft)
                if op.kind == "send" and (prompts.placeholder(op.last_draft)
                                          or files.media_draft(op.data["agent"], op.last_draft)):
                    extra["draft_read_only"] = True
            elif code in ("bottom", "prompt_pending", "unavailable", "prompt_changed"):
                extra["screen"] = herdr.screen_lines(op.last_view)
                extra["can_close"] = op.navigation is not None

    @staticmethod
    def state(session, pane):
        return session.inbox.screen_state(pane)

    @staticmethod
    def turn(session, pane, state):
        return session.inbox.screen_turn(session.tid, pane, state)

    @staticmethod
    def present(session, card, state):
        session.inbox.screen_present(session.tid, card, state)

    @staticmethod
    def observe(session, pane, parsed, pending, stamp, view):
        session.inbox.screen_observe(pane, parsed, pending, stamp, view)

    @staticmethod
    async def check(session, pane, version):
        await session.inbox.screen_check(pane, version)

    live = staticmethod(live_lines)
