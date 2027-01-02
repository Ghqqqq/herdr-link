"""One Session per Herdr pane, owned by the inbox on the worker loop.

A Driver wraps one attached Backend. Choose by ability, with ScreenDriver
as the permanent fallback. Bind the action immediately before submitting
its original wire data to reserve(). Recheck that binding under the shared
terminal lock. Losing it before a write refuses the action. Once called,
only that driver can confirm it, report a different settlement or report
uncertainty. None of these outcomes permits a second write.

Providers publish complete replacements through changed(tid). Detach drops
the binding, not the session. A returning driver must supply its open requests
again. Keep the id of an unchanged bound question, never reinterpret a checked
screen id as a backend request (or vice versa). The arbiter fences screen keys
and remembers answered requests across workers. Herdr still owns key/was and
the ledger still owns nonce replay, independent of the driver.
"""
import asyncio
from dataclasses import replace
import fcntl
import importlib
import json
import os
import secrets
import subprocess
import time

import arbiter
from backend import ABILITIES, Answer, Backend, Provider, Request, Target, Uncertain, before_write
import codex_sessions
import engine
import health
import herdr
import prompts
from screen import ScreenDriver
import trouble
from wire import MESSAGES, NONCE, Refused, Reject, WaitTurn, now, require


SCREEN = ScreenDriver()


class SettledElsewhere(Reject):
    """The assistant proved a different outcome. Keep the write claim."""


class QuestionView:
    """Project one question at a time. Neither raw nor assistant ids go on the wire."""
    def __init__(self, conversation, request: Request):
        self.request = request
        self.conversation = conversation
        self.answers = ()
        self.checked = set()
        codex = request.id.startswith("cx_") and isinstance(request.raw, dict)
        self.asynchronous = codex and request.raw.get("item", {}).get("delivery") == "async"
        self.batch = secrets.token_urlsafe(16) if len(request.questions) > 1 and not self.asynchronous else None
        self.hints = ()
        self.looked = False
        self.user_input = codex and "questions" in request.raw
        self.form = codex and request.kind == "choice" and request.raw.get("mode") == "form"
        require(request.id and request.kind in ("choice", "approval", "plan"))
        require(request.questions and (request.kind == "choice" or len(request.questions) == 1))
        require(len({q.id for q in request.questions}) == len(request.questions))
        for q in request.questions:
            # Validate even later pages before accepting any local answer.
            require(q.id and q.title and herdr.display(q.title).strip())
            require(q.options or q.free_text)
            require(len(self.words(q)[1].encode()) <= (24576 if request.kind == "plan" else 4096))
            require(all(len(s.encode()) <= 1024 for s in (q.header, q.note, q.warning)))
            require(len(q.diff.encode()) <= 32768 and len(q.options) <= (9 if q.multi else 40))
            require(len({o.id for o in q.options}) == len(q.options))
            shown = set()
            for opt in q.options:
                require(opt.id and opt.label and len(opt.label) <= 512 and len(opt.hint) <= 1024)
                require(opt.role in ("neutral", "accept", "accept_more", "reject"))
                require(not q.multi or request.kind == "choice" and opt.role == "neutral")
                row = herdr.display(opt.label), herdr.display(opt.hint)
                require(row[0].strip() and row not in shown)
                shown.add(row)
        facts = [(q.id, q.title, q.detail, q.header, q.note, q.warning, q.diff, q.multi, q.free_text,
                  [(o.id, o.label, o.hint, o.role) for o in q.options]) for q in request.questions]
        self.identity = arbiter.digest((conversation, request.turn, request.id))
        if self.asynchronous:
            # Resolving a sibling elsewhere cannot lift the write fence for this one.
            self.identity = arbiter.digest((conversation, request.turn, request.questions[0].id))
        self.base = arbiter.digest((self.identity, request.kind, request.cwd, request.subagent, facts))
        self.render()

    @staticmethod
    def words(q):
        """A title that is too long for one stands in full above the detail."""
        if len(q.title) <= 160:
            return q.title, q.detail
        return q.title[:159].rstrip() + "…", "\n\n".join(filter(None, (q.title, q.detail)))

    def render(self):
        req = self.request
        index = len(self.answers)
        q = req.questions[index]
        options = []
        ids = {}
        for i, opt in enumerate(q.options, 1):
            ids[str(i)] = opt.id
            row = dict(id=str(i), label=herdr.display(opt.label), role=opt.role)
            if opt.hint:
                row["hint"] = herdr.display(opt.hint)
            elif self.hints:
                row["hint"] = self.hints[i - 1]
            if self.batch and self.form and opt.id in ("cancel", "decline"):
                row["endsBatch"] = True
            if q.multi:
                row["checked"] = str(i) in self.checked
                row["label"] = ("[x] " if row["checked"] else "[ ] ") + row["label"]
            options.append(row)
        if self.checked:
            # Local submit control for the Mac and step-by-step phones. It
            # never becomes an additional option in the backend answer.
            options.append(dict(id="continue", label="Submit", role="neutral"))
        title, detail = self.words(q)
        if self.asynchronous:
            options.append(dict(id="skip", label="跳过", role="reject"))
            require(len(options) <= 40)
        prompt = dict(kind=req.kind, title=herdr.display(title), options=options,
                      freeText=q.free_text, assurance="bound", id=secrets.token_urlsafe(16),
                      fp=arbiter.digest((self.base, index, sorted(self.checked))),
                      waitID=arbiter.digest((self.identity, index))[:24])
        if q.multi:
            prompt["multi"] = True
        if req.optional:
            prompt["optional"] = True
        if self.batch:
            prompt["batch"] = self.batch
        if self.hints:
            prompt["fp"] = arbiter.digest((prompt["fp"], self.hints))
        if detail:
            prompt["detail"] = herdr.display(detail)
            if action := getattr(q, "action", None):
                kind, subject = action
                if (subject.strip() and subject.isprintable() and not herdr._UNSEEN.search(subject)
                        and subject in prompt["detail"]):
                    prompt["action"] = dict(kind=kind, subject=subject)
        note = q.note or q.header
        if req.subagent:
            note = ("来自 " + req.subagent + "\n" + note).rstrip()
            require(len(note.encode()) <= 1024)
        if note:
            prompt["note"] = herdr.display(note)
        if q.warning:
            prompt["warning"] = herdr.display(q.warning)
        if q.diff:
            prompt["diff"] = herdr.display(q.diff)
            # Only Antigravity supplies these fragments, without file offsets.
            preview = {"Overwrite this file?": "overwrite", "Append to this file?": "append",
                       "Accept this file edit?": "replace"}.get(q.title)
            if preview and req.kind == "approval":
                prompt["preview"] = preview
        total = len(req.questions)
        if self.asynchronous:
            # The item keeps its original order as answered questions disappear.
            index, total = json.loads(q.id)[2], len(req.raw["item"]["questions"])
        if total > 1:
            prompt["step"] = f"{index + 1}/{total}"
        self.prompt, self.ids = prompt, ids

    def accept(self, data):
        q = self.request.questions[len(self.answers)]
        text = data.get("text", "")
        require(not text or self.prompt["freeText"] and (not self.user_input or text.strip()))
        key = data.get("option")
        if key is not None:
            require(any(o["id"] == key for o in self.prompt["options"]))
        if self.asynchronous and key == "skip":
            return (Answer(q.id, ("skip",)),)
        if key == "continue" and self.checked:
            keys = sorted(self.checked)
        elif "option" in data:
            require(key in self.ids)
            if q.multi:
                # A step-by-step client toggles one checkbox. Only an explicit
                # submission may answer the question.
                self.checked.symmetric_difference_update((key,))
                self.render()
                return
            keys = [key]
        else:
            keys = data.get("options", [])
            require(("options" not in data or q.multi) and (keys or text))
            require(all(key in self.ids for key in keys))
        answer = Answer(q.id, tuple(self.ids[k] for k in keys), text)
        answers = (*self.answers, answer)
        if (self.asynchronous or len(answers) == len(self.request.questions)
                or self.form and answer.options in (("cancel",), ("decline",))):
            return answers
        self.answers = answers
        self.checked.clear()
        self.hints = ()
        self.looked = False
        self.render()


class Driver:
    """A binding has one lifetime, even if a provider reuses its backend object."""
    def __init__(self, session, backend: Backend):
        self.session = session
        self.backend = backend
        self.conversation = backend.conversation
        self.target = backend.target
        self.can = frozenset(backend.can) & ABILITIES
        # Abilities may come and go, for instance while Codex names the
        # conversation. That makes a new driver in the same lifetime.
        self.life = object()

    def check(self, op, pane):
        session = self.session
        code = "prompt_changed" if op.kind == "answer" else "changed"
        op.connected()
        if (op.kind == "send" and op.data.get("when") and op.untouched()
                and (session.driver is SCREEN or session.driver.life is not self.life)):
            raise WaitTurn("busy")  # a held one looks again whether it is the same conversation
        require(session.driver is not SCREEN and session.driver.life is self.life and session.matches(pane)
                and self.conversation == self.backend.conversation
                and target(pane).session_id in (None, self.conversation), code)
        require(not pane["unsupported"] and not pane["launch_pending"], "busy")
        if op.kind not in ("answer", "send.cancel"):
            require(not session.locked, "prompt_pending")

    def shows(self, pane):
        """Whether the window still shows what the provider last looked at."""
        return True

    def certain(self, op, pane):
        """A new title is on its way to the provider. It says within milliseconds
        whether this is still the same conversation."""
        current = self.session.driver
        if current is SCREEN or current.life is not self.life:
            return True
        if op.kind in ("answer", "stop"):
            return self.shows(pane)
        ability = ("engine" if op.kind == "engine.set" else "queue" if op.kind == "send.cancel"
                   else "files" if op.data.get("files") else "send")
        return self.shows(pane) and (ability in current.can or self.session.soon(ability))

    async def guard(self, op, pane):
        self.check(op, pane)
        # The provider owns the request channel. Herdr still owns the foreground
        # process and the recipient, including inferred/resumed conversations.
        def verify():
            group = herdr.foreground(pane)
            latest = herdr.resolve(op.tid)
            require(self.target.group in (None, group), "changed")
            if op.kind in ("send", "engine.set"):
                op.check_recipient(latest)
            return latest

        latest = await op.worker.io(verify)
        end = time.monotonic() + 2.5
        while not self.certain(op, latest):
            require(time.monotonic() < end, "prompt_changed" if op.kind == "answer" else "changed")
            op.inbox.resync.set()
            await asyncio.sleep(.03)
            latest = await op.worker.io(verify)
        self.check(op, latest)
        if op.kind not in ("answer", "send.cancel") and "requests" not in self.can:
            require(latest["agent_status"] != "blocked" and op.tid not in op.inbox.dialogs, "prompt_pending")
        return latest

    async def write(self, op, operation):
        # The provider may have written even though the assistant confirmed
        # a different settlement. Only ordinary refusals release the claim.
        op.issued = True

        def allowed():
            op.connected()
            if op.kind == "send":
                op.check_time()
                if op.data.get("when"):
                    require(not self.session.locked and not self.session.pending and not self.session.unshown
                            and (op.tid not in op.inbox.dialogs or op.closes()
                                 or self.session.browsing(self.session.pane)), "prompt_pending")
            if self.target.kind == "codex":
                # This runs after the last await, just before writer.write.
                current = self.session.driver
                require(current is not SCREEN and current.life is self.life, "changed")
                require(self.shows(self.session.pane) and getattr(self.backend, "focus_valid", True),
                        "terminal" if op.kind == "send" else "changed")

        token = before_write.set(allowed)
        try:
            return await operation
        except WaitTurn:
            op.issued = False
            raise
        except Reject as exc:
            if str(exc) == "prompt_changed":
                raise SettledElsewhere("prompt_changed") from None
            op.issued = False
            kind = Refused if isinstance(exc, Refused) else Reject
            raise kind(str(exc) if str(exc) in MESSAGES or str(exc) == "terminal" else "unavailable") from None
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise Uncertain from None
        except Uncertain:
            raise
        except Exception:
            raise Uncertain from None
        finally:
            before_write.reset(token)

    async def send(self, op, pane):
        store = op.worker.files
        keys = op.data.get("files")
        paths = await store.call(store.claim, keys, op.nonce) if keys else ()
        try:
            current = await self.guard(op, pane)
            op.check_time()
            send = self.backend.send
            if op.data.get("when"):
                op.check_next(current)
                send = getattr(self.backend, "send_next", send)
            op.worker.feeds.expect(current, op.nonce, op.message, now(), first=not current["agent_session"])
            op.text_issued = True
            op.into = await self.write(op, send(op.message, tuple(path for path, _ in paths), op.nonce))
        except WaitTurn:
            op.text_issued = False
            op.worker.feeds.retire(op.nonce)
            raise
        except Reject as exc:
            # Nothing was written. The next look says whether it is still the same conversation,
            # and a question that came during the turn is waited for like the turn.
            asked = str(exc) == "prompt_pending" and self.backend.turn
            if (not op.issued and op.data.get("when") and not isinstance(exc, Refused)
                    and (asked or str(exc) in ("offline", "unavailable", "changed"))):
                op.text_issued = False
                if asked or op.short_loss():
                    op.worker.feeds.retire(op.nonce)
                    raise WaitTurn("busy") from None
                op.text_issued = True
            raise
        finally:
            if keys and not op.issued:
                await store.call(store.release, op.nonce)

    async def act(self, op, pane):
        current = await self.guard(op, pane)
        if op.kind == "stop":
            require(op.bound_turn and self.backend.turn == op.bound_turn
                    and op.data.get("turnAt", op.bound_at) >= op.bound_at, "not_running")
            return await self.write(op, self.backend.stop(op.bound_turn))

        session = self.session
        view = session.view
        require(view and view.prompt["id"] == op.data["prompt"] and view.prompt["fp"] == op.data["fp"]
                and self.backend.requests.get(view.request.id) == view.request, "prompt_changed")
        require(session.has("answer"), "unavailable")  # these may have come back while it waited
        answers = view.accept(op.data)
        if not answers:
            if current["kind"] == "agy" and not view.looked:
                op.inbox.request_screen(op.tid)
            op.inbox.changed.set()
            return
        # The shared write lock spans claim, call and confirmation. Leave a
        # durable fence even if the process disappears during the call.
        try:
            claim = await op.worker.io(arbiter.claim_request, op.tid, view.identity)
        except Reject as exc:
            if str(exc) == "prompt_changed":
                session.settled(view)
            raise
        try:
            self.check(op, current)
            require(session.view is view and self.backend.requests.get(view.request.id) == view.request,
                    "prompt_changed")
            await self.write(op, self.backend.answer(view.request.id, answers))
        finally:
            if op.issued:
                session.settled(view)
            else:
                await op.worker.io(arbiter.release_request, op.tid, claim)

    @staticmethod
    async def confirm(op, pane, first):
        # An interface call already waited for confirmation under hold().
        pass

    @staticmethod
    def describe(op, status, code, extra):
        # No screen or editor preview belongs to a bound result.
        pass

    async def engine(self, op, activity):
        models = await op.engines.models(op.agent)
        lease = activity.enter_context(await op.worker.io(arbiter.open_file, op.tid, ".engine"))
        ticket = None
        while True:
            if ticket:
                try:
                    await asyncio.wait_for(op.retry.wait(), .35)
                except TimeoutError:
                    pass
                op.retry.clear()
                # A request during the running turn pauses a queued change.
                # Keep its ticket, but let the answer take the input lock.
                current = self.session.driver
                if (current is not SCREEN and current.life is self.life and self.session.locked
                        and os.pread(lease.fileno(), 16, 0) == ticket):
                    continue
            async with op.hold():
                pane = await op.worker.io(herdr.resolve, op.tid)
                op.check_recipient(pane)
                self.check(op, pane)
                if ticket:
                    require(os.pread(lease.fileno(), 16, 0) == ticket, "replaced")
                current = op.inbox.engine(pane)
                current.pop("next", None)
                if models:
                    engine.validate(models, op.data, current)
                if op.agent == "claude":
                    require(not await op.worker.io(arbiter.engine_waiting, op.tid), "busy")
                working = self.session.feed_turn(herdr.state(pane)) == "working"
                if not ticket:
                    # Use the same cross-bridge replacement ticket and send
                    # priority as a queued picker. Never hold input waiting
                    # for the current turn (it may itself need an answer).
                    arbiter.lock(lease, fcntl.LOCK_SH)
                    lease.truncate(0)
                    if op.agent != "claude" and working:
                        ticket = secrets.token_bytes(16)
                        require(os.pwrite(lease.fileno(), ticket, 0) == 16, "unavailable")
                        op.engines.waiting[op.tid] = op
                        op.observed = dict(current, next=op.wanted)
                        op.worker.send(await op.finish("queued"))
                        op.inbox.changed.set()
                        op.worker.acting.discard(op)
                if op.agent != "claude" and working:
                    continue
                op.worker.acting.add(op)
                await self.guard(op, pane)
                model, effort = op.data.get("model"), op.data.get("effort")
                await self.write(op, self.backend.set_engine(model, effort))
                # A confirmed model change can reset the old effort.
                if model and model != current.get("model"):
                    current = {}
                if model:
                    for row in models:
                        if row["model"] == model:
                            current["label"] = row["label"]
                            break
                op.observed = {**current, **op.wanted}
                if self.session.driver is self:
                    op.inbox.note_engine(pane, op.observed, verified_at=now())
                return


async def elsewhere(op, pane, conversation):
    """Two conversations can have the same title, and Codex changes between them without a
    word. The keys go where the window is, so refuse when its text proves the other one."""
    if pane["kind"] == "codex" and conversation:
        other = await op.worker.io(codex_sessions.namesake, pane, conversation, herdr.screen)
        require(not other, "changed")


class CodexDriver(Driver):
    def shows(self, pane):
        title = pane.get("terminal_title_stripped") or pane.get("terminal_title") or ""
        backend = self.backend
        return (codex_sessions.caption(title) == codex_sessions.caption(getattr(backend, "title", backend.target.title))
                and not getattr(backend, "checking", False))

    async def send(self, op, pane):
        try:
            return await super().send(op, pane)
        except Reject as exc:
            if str(exc) != "terminal":
                raise
        # Only the pre-write focus check returns this refusal.
        await elsewhere(op, pane, self.conversation)
        op.driver, op.screen_only, op.text_issued = SCREEN, True, False
        op.worker.feeds.retire(op.nonce)
        await SCREEN.send(op, pane)

    async def cancel(self, op, pane):
        require(hasattr(self.backend, "recall"), "busy")
        await self.guard(op, pane)
        await self.write(op, self.backend.recall(op.data["target"]))

    @staticmethod
    def record_id(ident):
        # feed._timeline prefixes the item with the turn or rollout id.
        return ident.partition(":")[2]


class ClaudeDriver(Driver):
    def certain(self, op, pane):
        # Refused after Esc at the Mac it goes on by the keys at once.
        return super().certain(op, pane) or op.kind == "send" and self.backend.held

    async def send(self, op, pane):
        try:
            return await super().send(op, pane)
        except Reject as exc:
            if str(exc) != "terminal":
                raise
        # Claude has said that it took nothing, so the keys cannot send it twice.
        op.driver, op.screen_only, op.text_issued = SCREEN, True, False
        op.worker.feeds.retire(op.nonce)
        await SCREEN.send(op, pane)

    @staticmethod
    def record_id(ident):
        # feed.claude may project several blocks from one uuid.
        uid, _, block = ident.rpartition(":")
        return uid if block.isdecimal() else ""


class AgyDriver(Driver):
    @staticmethod
    def record_id(ident):
        return ident.removesuffix(":user")


PROVIDERS = {
    "codex": ("codex_server", "CodexLink", CodexDriver),
    "claude": ("claude_link", "ClaudeLink", ClaudeDriver),
    "agy": ("agy_link", "AgyLink", AgyDriver),
}


class Session:
    def __init__(self, inbox, pane):
        self.inbox = inbox
        self.pane = pane
        self.tid = pane["terminal_id"]
        self.health = health.Status(pane.get("kind"), getattr(getattr(inbox, "changed", None), "set", None))
        self.history = health.History(self.health)
        self._suppressed = False
        self.unavailable = ""
        self.backend = None
        self.had_backend = False
        self.reported_missing = False
        self.via_terminal = self.hint = self.hint_timer = None
        self.said = self.followed = None
        self.target = self.marker = None
        self.retry_marker = None
        self.driver = SCREEN
        self.view = self.previous = None
        self.drafts = {}  # request id -> its view, with the steps already answered
        self.proposal = None
        self.ended = None
        self.finished = self.last_record = self.before = None
        self.end_source = self.end = None
        self.labels = None
        self.conversation = None
        self.pending = False  # a question that is this session's to show
        self.locked = False   # and nothing else goes in before it
        self.unshown = False  # one that only the screen can show
        self.covered = False  # something unrecognized lies over the editor
        self.running = None
        self.waited = False
        self.background_turn = None
        self.unsettled = None
        self.started = 0
        self.queued = ()
        self.echoes = {}
        self.consumed = {}  # answered here, and when
        self.fenced = False
        self.dropped = set()  # last observation; the worker keeps retrying the correction
        self.taken = None  # a question another bridge has answered, since when
        self.claims = arbiter.Answers()

    def matches(self, p):
        old = self.pane
        if (p.get("agent_name") != old.get("agent_name")
                or p.get("argv_group", old.get("argv_group")) != old.get("argv_group")):
            return False
        if p.get("shown") and all(p[k] == old[k] for k in ("pane_id", "kind", "unsupported")):
            return True  # the same process, whichever conversation it shows by now
        if self.driver is SCREEN:
            return herdr.identity(p) == herdr.identity(old)
        # The provider says which conversation this is. A title that changes
        # while the assistant asks or names it says nothing about that.
        return (all(p[k] == old[k] for k in ("pane_id", "kind", "unsupported"))
                and target(p).session_id in (None, self.driver.conversation))

    def has(self, ability):
        return self.driver is not SCREEN and ability in self.driver.can

    def soon(self, ability):
        return self.driver is not SCREEN and ability in getattr(self.driver.backend, "soon", ())

    def moving(self):
        return self.driver is not SCREEN and getattr(self.driver.backend, "checking", False)

    def owns(self):
        return self.has("requests") and not self.unshown

    def direct(self, ability):
        # During a check the driver waits. Typing could reach another conversation.
        return (self.has(ability) or self.soon(ability)
                or ability in ("send", "engine", "stop") and self.moving())

    def _suppressed_warning(self):
        p = self.pane
        return bool(p.get("launch_pending") or p.get("newborn")
                    or self.tid in self.inbox.launches
                    or p.get("agent_status") in ("stopped", "booting", "background")
                    or self.inbox.process_cache.get(self.tid, (0, False))[1])

    def _claude_waiting(self):
        p = self.pane
        return (self._suppressed_warning()
                or not self.had_backend and not p.get("agent_session")
                and (p.get("agent_status") == "blocked" or self.tid in self.inbox.dialogs or self.screen_menu()))

    def warning(self):
        p = self.pane
        if self._suppressed_warning():
            self._suppressed = True
            return
        if self._suppressed:
            self._suppressed = False
            if p["kind"] == "claude" and not self.had_backend:
                self.health.defer("state")
                if (provider := self.inbox.sessions.providers.get("claude")) and hasattr(provider, "resume_missing"):
                    provider.resume_missing(self.tid)
        if (not self.health.missing
                or p["kind"] == "claude" and not (self.had_backend or self.health.seen.get("module"))):
            return
        return self.health.card()

    def record_read(self, row, *, error=None, unknown=0, phases=0):
        if error:
            if getattr(error, "reason", None) == "unsupported":
                self.health.see("database", "history", False, getattr(error, "fields", ()))
            return
        self.health.see("database", "history", True)
        self.history.read(row, unknown, phases)

    def note_backend(self, status, waited):
        rect = self.pane.get("rect") or {}
        facts = dict(width=rect.get("width"), height=rect.get("height"))
        code = "reopen" if status == "missing" and self.hint == "reopen" else "unavailable"
        if isinstance(self.unavailable, str) and self.unavailable.startswith("version "):
            code = "version"
            facts["cli"] = self.unavailable[8:]
        trouble.note("backend", status, code, "bind" if self.target else "prepare",
                     agent=self.pane["kind"], link="backend", waited=waited, facts=facts)

    def fallback(self):
        p, inbox, tid = self.pane, self.inbox, self.tid
        value = delay = None
        if (not inbox.online or p["kind"] not in PROVIDERS or p.get("launch_pending") or p.get("newborn")
                or tid in inbox.launches or p.get("agent_status") in ("blocked", "stopped")
                or inbox.process_cache.get(tid, (0, False))[1] or tid in inbox.dialogs or self.screen_menu()
                or self.pending or self.locked or self.unshown or self.direct("send")
                or self.backend and (self.backend.state == "needs_you" or self.backend.requests)):
            self.via_terminal = None
        else:
            stamp = time.monotonic()
            if self.via_terminal is None:
                self.via_terminal = stamp
            delay = self.via_terminal + 10 - stamp
            if delay <= 0:
                value = "terminal"
                if self.backend is None and self.had_backend:
                    value = "reconnecting"
                elif (p["kind"] == "claude" and not self.had_backend and self.unavailable == "reopen"
                      and self.target and self.target.started_at):
                    delay = self.target.started_at + 30 - time.time()
                    if delay < 0:
                        value = "reopen"
                    else:
                        delay += .001
        if delay and delay > 0:
            if not self.hint_timer and (loop := getattr(inbox.worker, "loop", None)):
                self.hint_timer = loop.call_later(delay, self.check_hint)
        elif self.hint_timer:
            self.hint_timer.cancel()
            self.hint_timer = None
        self.hint = value
        if value and not self.had_backend and not self.reported_missing:
            self.reported_missing = True
            self.note_backend("missing", stamp - self.via_terminal)
        return value

    def check_hint(self):
        self.hint_timer = None
        old = self.hint
        if self.fallback() != old:
            self.inbox.changed.set()

    def reserve(self, op):
        if self.driver is SCREEN:
            return SCREEN
        if op.kind == "answer":
            # Read-only ownership is still exclusive. Never translate an old
            # screen button into an answer on an unrelated reply channel.
            if self.owns() and (self.pending or not self.screen_menu()):
                return self.driver
            return SCREEN
        if op.kind == "send":
            data = op.data
            if (data.get("mode") == "fill" or data.get("mac") or op.closes() or data.get("sure")
                    or self.pane["kind"] == "codex" and not self.driver.target.argv
                    or data.get("files") and not (self.has("files") or self.soon("files"))
                    or not data.get("files") and op.message.startswith(("/", "!", "$"))
                    and not (hasattr(self.driver.backend, "plain") and self.driver.backend.plain(op.message))):
                return SCREEN  # local editor, command or picker semantics
        if op.kind == "stop":
            op.bound_turn, op.bound_at = op.seen_turn, self.started
        if op.kind == "send.cancel":
            return (self.driver if isinstance(self.driver, CodexDriver)
                    and self.has("queue") and hasattr(self.driver.backend, "recall") else SCREEN)
        ability = "engine" if op.kind == "engine.set" else op.kind
        return self.driver if self.direct(ability) else SCREEN

    def bind(self, backend):
        old = self.driver
        owned = self.owns()
        if (backend is None and old is not SCREEN and old.conversation == self.conversation
                and getattr(old.backend, "finished", None)):
            self.finished = old.backend.finished
            if self.finished[1] == "stopped":
                self.history.stopped(self.finished[0])
        if self.backend is not None and backend is None and not self.inbox.worker.stop.is_set():
            self.note_backend("lost", 0)
        self.backend = backend
        self.had_backend |= backend is not None
        if backend is None or not backend.can:
            self.driver = SCREEN
        elif (old is SCREEN or old.backend is not backend or old.conversation != backend.conversation
              or old.can != backend.can):
            self.driver = PROVIDERS[self.pane["kind"]][2](self, backend)
            if old is not SCREEN and old.backend is backend and old.conversation == backend.conversation:
                self.driver.life = old.life
            if self.conversation != backend.conversation:
                self.previous = None
                self.echoes.clear()
                self.finished = None
                self.unsettled = None
                self.conversation = backend.conversation
        self.claim()
        proposal = self.plan()
        if proposal != self.proposal or proposal and old is not self.driver and (
                old is SCREEN or old.backend is not backend):
            self.proposal = proposal
            # The same three rows can appear again for completely different work.
            self.inbox.invalidate(self.tid)
            self.inbox.request_screen(self.tid)
        if old is SCREEN and self.driver is SCREEN:
            previous = self.hint
            if self.fallback() != previous:
                self.inbox.changed.set()
            return
        view = None
        asked = self.has("requests") and (bool(backend.requests) or backend.state == "needs_you")
        if asked:
            # What holds up the assistant comes before what doesn't.
            rows = sorted((r for key, r in backend.requests.items() if key == r.id), key=lambda r: r.optional)
            self.locked = not rows or not rows[0].optional
            if getattr(backend, "terminal_request", False):
                self.locked = bool(rows and not rows[0].optional) or not getattr(backend, "terminal_optional", False)
            # A request that only the terminal can handle must not hide a neighbour.
            self.drafts = {r.id: self.drafts[r.id] for r in rows if r.id in self.drafts}
            for row in rows:
                # A visible blocker that must use the screen still comes before a follow-up.
                if row.optional and self.locked:
                    break
                try:
                    view = self.drafts.get(row.id) or self.previous
                    if not view or view.conversation != backend.conversation or view.request != row:
                        view = QuestionView(backend.conversation, row)
                        if view.identity not in self.consumed and arbiter.claimed(self.tid, view.identity, self.claims):
                            self.settled(view)
                    self.drafts[row.id] = view
                    break
                except Exception:
                    view = None
                    if not isinstance(self.driver, CodexDriver):
                        break
        else:
            # Codex announces a question before it says which one. Nothing is
            # typed into what is about to open there.
            self.locked = (self.driver is not SCREEN and self.pane["kind"] == "codex"
                           and backend.state == "needs_you")
        # What cannot be shown whole, was announced and never came, or is still
        # open long after its answer, is left to the screen as without a backend.
        answered = self.consumed.get(view.identity) if view else None
        self.unshown = asked and (view is None or answered is not None and time.monotonic() - answered > 6)
        if asked and getattr(backend, "unknown_write", False):
            self.unshown = False  # Keep the input fence. No screen approval for an unknown write.
        pending = asked and not self.unshown
        if owned != self.owns() or pending != self.pending:
            # Drop even a passive read already queued in the executor. A page that the phone's own command
            # has opened makes Claude wait as well, and stays the phone's to close.
            self.inbox.invalidate(self.tid, keep_command=not pending)
            self.inbox.request_screen(self.tid)
        if pending and answered is not None and view is not self.previous:
            # Another one stood before it when its own time to look again came.
            asyncio.get_running_loop().call_later(max(.1, 6.5 - time.monotonic() + answered), self.look_again, view)
        if self.has("requests"):
            self.previous = view  # else keep its id, the same question may come back
        self.view = None if view is None or answered is not None else view
        self.pending = pending
        self.waiting(pending and self.locked)
        active = backend.turn if self.has("turn") or self.has("stop") else None
        background = ((self.driver.life, active) if active and self.has("turn") and self.owns()
                      and not self.pending and not self.locked and not self.moving() and not proposal
                      and backend.state == "working" and not getattr(backend, "terminal_request", False) else None)
        if self.background_turn and background != self.background_turn:
            self.inbox.request_screen(self.tid)
        self.background_turn = background
        end = getattr(backend, "finished", None) if self.has("turn") else None
        if active != self.running:
            if self.running and self.has("turn") and old is not SCREEN and old.backend is backend:
                if end and end[0] == self.running:
                    self.history.end(*end)
                    self.unsettled = None
                elif not active:
                    self.unsettled = backend, self.running
                else:
                    self.unsettled = None
            else:
                self.unsettled = None
            if active:
                self.history.begin()
                self.new_turn()
                self.unsettled = None
            self.ended = time.monotonic() if self.running and not active else None
            self.running, self.started = active, now()
            # The time between two runs belongs to the work, and so does the next run.
            waits = self.waits() is not None
            if (self.has("turn") or self.has("stop")) and not waits and not self.waited:
                self.inbox.states.pop(self.tid, None)
        elif (not active and end and self.unsettled == (backend, end[0])
              and old is not SCREEN and old.backend is backend):
            self.history.end(*end)
            self.unsettled = None
        elif self.unsettled and (self.unsettled[0] is not backend or active):
            self.unsettled = None
        # The next run works for a moment before it has a name.
        self.waited = self.waits() is not None or self.waited and not active and backend.state == "working"
        if self.has("turn") and not active and end:
            self.finished = end
        if getattr(backend, "finished", None) and backend.finished[1] == "stopped":
            self.history.stopped(backend.finished[0])
        previous = self.queued
        self.queued = tuple(backend.queued) if self.has("queue") else ()
        if self.pane["kind"] == "agy" and self.queued != previous:
            # A new stream can show the return even after the bridge restarted.
            seen = {item.nonce for item in previous}
            for item in self.queued:
                if item.nonce and NONCE.fullmatch(item.nonce) and item.nonce not in seen:
                    self.inbox.worker.tell_dropped("drop", item.nonce, True)
                    self.dropped.discard(item.nonce)
        for nonce in getattr(backend, "dropped", ()):
            if nonce not in self.dropped:
                self.inbox.worker.tell_dropped("drop", nonce)
                self.dropped.add(nonce)
        if self.target:
            self.fallback()
        if self.driver is not SCREEN:
            for nonce, ident in backend.echoes.items():
                if isinstance(nonce, str) and NONCE.fullmatch(nonce) and isinstance(ident, str) and ident:
                    self.echoes[ident] = nonce
            while len(self.echoes) > 512:
                del self.echoes[next(iter(self.echoes))]
        self.inbox.changed.set()
        feeds = self.inbox.worker.feeds
        if getattr(feeds, "active", None) and feeds.active["id"] == self.tid:
            feeds.backend_changed(self)
        if waiting := self.inbox.worker.engines.waiting.get(self.tid):
            waiting.retry.set()
        for op in getattr(self.inbox.worker, "held_sends", {}).values():
            if op.tid == self.tid:
                op.wake.set()

    def waiting(self, pending):
        """Keep keys of the phone's terminal and of other bridges off a question
        that has buttons or was just answered. For one that is left to the
        screen, those keys are a way to answer it, and one beside the work
        is not in their way."""
        if pending == self.fenced:
            return
        self.fenced = pending
        if self.retry_marker:
            self.retry_marker.cancel()
            self.retry_marker = None
        if self.marker:
            if pending:
                self.mark_pending()
            else:
                fcntl.flock(self.marker, fcntl.LOCK_UN)

    def mark_pending(self):
        # A peer checking backend_waiting() holds LOCK_EX for the duration
        # of its probe. Keep local keys fenced and retry off the write path.
        self.retry_marker = None
        try:
            arbiter.lock(self.marker, fcntl.LOCK_SH)
        except BlockingIOError:
            self.retry_marker = asyncio.get_running_loop().call_later(.001, self.mark_pending)

    def settled(self, view):
        self.consumed[view.identity] = time.monotonic()
        while len(self.consumed) > 256:
            del self.consumed[next(iter(self.consumed))]
        if self.view is view:
            self.view = None
            self.inbox.changed.set()
        asyncio.get_running_loop().call_later(6.5, self.look_again, view)

    def look_again(self, view):
        """An answer that did not take must not leave a question without buttons,
        whichever connection asks it by now."""
        if self.driver is not SCREEN and self.pending and self.previous is view:
            self.bind(self.driver.backend)

    def elsewhere(self, checked=None):
        """The other bridge, of the home or of the phone, answered this and never
        heard whether it took. After a moment it is as open here as there."""
        view = self.view
        claimed = checked.get(view) if checked else None
        if view and claimed is None:
            claimed = arbiter.claimed(self.tid, view.identity, self.claims)
        if not claimed:
            self.taken = None
        elif not self.taken or self.taken[0] is not view:
            self.taken = view, time.monotonic()
        elif time.monotonic() - self.taken[1] > 3:
            self.settled(view)

    def claim(self, *, ending=False):
        """Which conversation a Codex window shows is for its server to say."""
        if self.pane["kind"] != "codex":
            return
        backend = None if self.driver is SCREEN else self.driver.backend
        title = backend and getattr(backend, "title", backend.target.title)
        said = backend and (backend.conversation, codex_sessions.caption(title))
        if self.target and not backend and not ending:
            provider = self.inbox.sessions.providers.get("codex")
            shown = getattr(provider, "displays", {}).get(self.tid)
            if shown and shown[0] == self.target:
                said = shown[1], codex_sessions.caption(self.target.title)
        self.followed = said[0] if said and not backend else None
        if said != self.said:
            self.said = said
            if backend:
                codex_sessions.claim(self.tid, backend.target.group, backend.conversation,
                                     getattr(backend, "cwd", None), title)
            elif said:
                codex_sessions.claim(self.tid, self.target.group, self.followed, self.target.cwd, self.target.title)
            else:
                codex_sessions.release(self.tid)
            self.inbox.resync.set()

    def follow(self, sid, look=None):
        """The conversation the process itself shows, bound or not. Every
        snapshot looks again, the provider's word only says when to take one."""
        if look:
            herdr.shown[self.tid] = self.pane["kind"], look
        else:
            herdr.shown.pop(self.tid, None)
        if sid != self.followed:
            self.followed = sid
            self.inbox.resync.set()

    def close(self, *, keep_hint=False):
        if self.hint_timer and not keep_hint:
            self.hint_timer.cancel()
            self.hint_timer = None
        self.backend = None
        self.driver = SCREEN
        self.background_turn = None
        self.unsettled = None
        self.claim(ending=True)
        self.follow(None)
        self.pending = self.locked = self.unshown = False
        self.waiting(False)
        if self.marker:
            self.marker.close()
            self.marker = None

    def state(self, p):
        if self.inbox.process_cache.get(self.tid, (0, False))[1]:
            return SCREEN.state(self, p)  # stopped in the shell, it can't do anything
        # While somebody reads further up the screen cannot show it, and the provider knows. Otherwise
        # the screen decides: an answered one can stay open there for a moment.
        if self.pending or (self.covered and self.has("turn") and self.driver.backend.state == "needs_you"
                            and self.tid not in self.inbox.menus and not self.inbox.starting(self.tid)):
            return "needs_you"
        dialog = self.tid in self.inbox.dialogs
        if self.has("turn") and (not dialog or self.browsing(p)):
            state = self.driver.backend.state
            if state == "idle" and self.waits() is not None:
                return "working"  # it goes on by itself when the command is over
            if state == "idle":
                # The backend knows no difference between idle and just done.
                # Herdr does, a moment later.
                seen = herdr.state(p) if dialog else SCREEN.state(self, p)
                lately = self.ended is not None and time.monotonic() - self.ended < 3
                if seen == "done" or seen == "working" and lately:
                    return "done"
            return state
        return SCREEN.state(self, p)

    def waits(self):
        """What an assistant between two runs is waiting for, None without."""
        return getattr(self.driver.backend, "waits", None) if self.has("turn") and not self.running else None

    def browsing(self, p):
        """Somebody at the Mac reads: scrolled up, searches, has a page open.
        The assistant sends its own requests over the link. What it asks on
        the screen alone is recognized, or announced by it or by Herdr."""
        return (self.covered and self.owns() and herdr.state(p) != "needs_you"
                and self.tid not in self.inbox.menus and not getattr(self.backend, "terminal_request", False)
                and not self.plan())

    def turn(self, p, state):
        if self.has("turn"):
            return "working" if self.running or self.driver.backend.state == "working" else "idle"
        return SCREEN.turn(self, p, state)

    def new_turn(self):
        if self.last_record:
            self.before = self.last_record
        self.last_record = self.finished = None

    def result(self, card, p, state):
        turn, last, kind, idle = card.pop("_record", (None, None, None, False))
        card.pop("_progress", None)
        record = (turn, last) if last else None
        done = state in ("idle", "done") and card["turn"] == "idle"
        ident, outcome = self.finished or (None, None)
        # Provider and Herdr events can both beat the transcript append.
        current = self.running or ident
        old = record and record == self.before or turn and current and turn != current
        if old:
            card.pop("preview", None)
            card.pop("outcome", None)
        if not done:
            card.pop("outcome", None)
            if state != "working" or card["turn"] == "working":
                card.pop("background", None)
            return
        # Conversely the next record can arrive before the screen changes.
        # Keep the first result we matched to this completion as the cutoff.
        seq = p.get("completion_seq")
        if not old and kind in ("assistant", "notice") and (not self.last_record or seq is None):
            self.last_record = record
        if outcome:
            if outcome != "failed" or not card.get("outcome"):
                card["outcome"] = outcome
            if not turn:
                card.pop("preview", None)
        elif outcome == "":
            card.pop("outcome", None)
        if seq is None and p["agent_status"] not in ("idle", "done"):
            return  # Herdr counts it in a moment. One end must not have two names.
        receipt = ident or ((turn or last) if idle and not old and kind in ("assistant", "notice", "complete") else None)
        if seq is not None or receipt:
            key = herdr.recipient(p) if p.get("provisional") else card["key"]
            source = key, seq, receipt if seq is None else None
            if self.end_source != source:
                self.end_source = source
                self.end = arbiter.digest(source)[:24]
            card["end"] = self.end

    def echo(self, ident):
        if self.echoes:
            adapter = PROVIDERS[self.pane["kind"]][2]
            return self.echoes.get(ident) or self.echoes.get(adapter.record_id(ident))

    def feed_turn(self, fallback):
        return self.turn(self.pane, None) if self.has("turn") else fallback

    def present(self, card, state):
        if self.view:
            card["prompt"] = self.view.prompt
        elif state == "needs_you" and not self.pending and getattr(self.backend, "terminal_request", False):
            card["blocking"] = self.locked
        elif not self.pending and not getattr(self.backend, "terminal_request", False):
            SCREEN.present(self, card, state)
        if "prompt" in card:
            card["prompt"] = herdr.reveal(card["prompt"])

    def screen_menu(self):
        """A page, a list or a question of the terminal itself, see observe."""
        return self.tid in self.inbox.pages or self.tid in self.inbox.prompts

    def local(self):
        """Trust, hooks, news and the like never reach the provider. They come
        while nothing runs. An answered approval can stay painted for a while."""
        lately = max(self.consumed.values(), default=0)
        return self.driver.backend.state == "idle" and time.monotonic() - lately > 5

    def plan(self):
        if (isinstance(self.driver, CodexDriver) and self.driver.shows(self.pane)
                and self.driver.conversation == self.backend.conversation
                and target(self.pane).session_id in (None, self.driver.conversation)):
            return getattr(self.backend, "proposal", None)

    def observe(self, p, parsed, pending, stamp, view):
        if getattr(self.backend, "terminal_request", False) and not self.pending:
            parsed, pending = None, True
        if getattr(parsed, "plan_choices", None) and isinstance(self.driver, CodexDriver):
            proposal = self.plan() if self.driver.shows(p) else None
            backend = self.backend
            parsed = prompts.codex_plan(parsed, proposal, lambda: self.backend is backend and self.plan() == proposal)
        if self.owns():
            if self.pending:
                return
            if parsed and parsed.prompt["kind"] != "menu" and not self.local():
                if self.screen_menu():
                    self.inbox.invalidate(self.tid)
                return
        self.covered = bool(pending and not parsed)
        if p["kind"] == "agy" and view and (self.covered or "picker" in self.health.missing):
            # Screen evidence is local to the report, not a lost backend ability.
            missed = self.covered and "↑/↓" in view.text and prompts.missed_agy_picker(view)
            self.health.see("picker", "screen", not missed)
        SCREEN.observe(self, p, parsed, pending, stamp, view)
        if self.via_terminal is not None and (pending or parsed):
            self.fallback()  # a brief question can open and close between cards

    async def check(self, p, version):
        if not self.pending:
            return await SCREEN.check(self, p, version)
        # No screen actions, live strip, or automatic queue key for a bound request.
        inbox = self.inbox
        if self.tid in inbox.unread:
            del inbox.unread[self.tid]
            if inbox.first_timer and not inbox.unread:
                inbox.first_inbox()
        view = self.view
        if p["kind"] == "agy" and view and view.request.kind == "choice" and not view.looked:
            # Only borrow explanations before publication. Never move choices
            # under a finger, or take ticks or controls from the panel.
            view.looked = True
            prompt = view.prompt

            def published():
                return inbox.last and any((card.get("prompt") or {}).get("id") == prompt["id"]
                                          for card in inbox.last["sessions"])

            if published():
                return
            questions = view.request.questions
            index = len(view.answers)
            q = questions[index]
            expected = (tuple(item.title for item in questions), index + 1, q.multi, tuple(o.label for o in q.options))

            def read():
                with arbiter.record(self.tid, background=True):
                    screen = herdr.screen(p)
                parsed = None if screen.scrolled else prompts.parse("agy", screen)
                if parsed and parsed.agy_question == expected:
                    return tuple(o["hint"] for o in parsed.prompt["options"] if o["id"] != "continue")

            try:
                hints = await inbox.worker.io(read)
            except Exception:
                return
            if (hints and len(hints) == len(q.options) and self.view is view and view.prompt is prompt
                    and inbox.online and version == inbox.versions.get(self.tid) and not published()):
                view.hints = hints
                view.render()
                inbox.changed.set()

    def live(self, p, view):
        if not self.pending:
            return SCREEN.live(p, view)


def target(p, previous=None):
    ref = herdr.session_ref(p)
    # What was read off the title or the arguments is no evidence for a write.
    guess = p.get("codex_watch") or p["kind"] == "codex" and p.get("argv_session")
    sid = ref["value"] if ref and ref["kind"] == "id" and not guess else None
    status = p.get("agent_status")
    cwd = p.get("project", "")
    title = p.get("terminal_title_stripped") or p.get("terminal_title")
    if p["kind"] == "codex":
        # A title lookup may have replaced project with its own guess.
        cwd = p.get("foreground_cwd") or p.get("cwd") or ""
    else:
        title = title or p.get("user_title")
    return replace(previous or Target(p["terminal_id"], p["pane_id"], p["kind"]),
                   agent_name=p.get("agent_name"), cwd=cwd, title=title or "",
                   session_id=sid, agent_status=status if status in ("working", "blocked", "done", "idle") else "")


def process_start(pid):
    if type(pid) is not int or pid <= 1:
        return None
    try:
        raw = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "lstart="],
                                      env={"LC_ALL": "C"}, timeout=.35, stderr=subprocess.DEVNULL)
        return time.mktime(time.strptime(raw.decode().strip(), "%a %b %d %H:%M:%S %Y"))
    except (OSError, subprocess.SubprocessError, ValueError, OverflowError):
        return None


def foreground_agent(p, info):
    group = herdr.foreground(p, info)
    require(p.get("foreground_process_group_id") in (None, group), "changed")
    matches = herdr.assistants(p["kind"], info)
    require(len(matches) == 1, "changed")
    return group, matches[0]


def prepare(p, claims=None):
    """Off the loop, once per occupant. No process RPC for a missing provider."""
    value = target(p)
    info = herdr.process(p)
    group, proc = foreground_agent(p, info)
    pid, argv = proc.get("pid"), proc.get("argv") or ()
    require(type(pid) is int and pid > 1 and isinstance(argv, (list, tuple))
            and all(isinstance(arg, str) for arg in argv), "changed")
    started = proc.get("started_at")
    if type(started) not in (int, float) or not 0 < started <= time.time():
        started = process_start(pid)
    value = replace(value, pid=pid, group=group, argv=tuple(argv), started_at=started)
    if claims is not None:
        claims.prepare(p["terminal_id"])
    return value, arbiter.open_file(p["terminal_id"], ".bound")


class Sessions:
    """Own providers for the life of one bridge, including phone reconnects."""
    def __init__(self, inbox):
        self.inbox = inbox
        self.panes = {}
        self.providers: dict[str, Provider] = {}
        self.wake = {kind: asyncio.Event() for kind in PROVIDERS}
        self.failed = set()

    def for_pane(self, p):
        tid = p["terminal_id"]
        session = self.panes.get(tid)
        if session is None:
            session = self.panes[tid] = Session(self.inbox, p)
        return session

    def reserve(self, op):
        session = self.panes.get(op.tid)
        return session.reserve(op) if session else SCREEN

    def update(self, panes, dirty=None):
        if not self.inbox.online:
            self.online_at = now()
        kinds = set()
        for tid, session in list(self.panes.items()):
            p = panes.get(tid)
            if not p or not session.matches(p) or (
                    session.target and p.get("foreground_process_group_id") not in (None, session.target.group)):
                kinds.add(session.pane["kind"])
                # /new replaces the record, not the client. Keep the prepared
                # process across the screen-only interval, never its driver.
                carry = (p and session.target and p["kind"] == "codex" and session.target.group
                         and p.get("argv_group") == session.target.group
                         and p.get("foreground_process_group_id", session.target.group) == session.target.group
                         and all(p.get(k) == session.pane.get(k) for k in
                                 ("pane_id", "kind", "agent_name", "unsupported")))
                if carry:
                    session.waiting(False)
                    marker, session.marker = session.marker, None
                session.close()
                # Only Herdr's verified first binding can carry a question
                # or exact echo over to a newly reported conversation id.
                if (p and p.get("previous_key") and p["previous_key"] == session.pane.get("provisional")
                        and target(p).session_id == session.conversation):
                    replacement = Session(self.inbox, p)
                    replacement.previous = session.previous
                    replacement.conversation = session.conversation
                    replacement.had_backend = session.had_backend
                    replacement.echoes = session.echoes
                    replacement.consumed = session.consumed
                    replacement.health = session.health
                    replacement.history = session.history
                    self.panes[tid] = replacement
                else:
                    del self.panes[tid]
                if carry:
                    replacement = self.for_pane(p)
                    replacement.target, replacement.marker = target(p, session.target), marker
                    replacement.claims = session.claims
                    replacement.health = session.health
                    replacement.history = health.History(session.health)
                    replacement.history.progress()
        for p in panes.values():
            session = self.for_pane(p)
            if session.pane.get("agent_session") and session.pane["agent_session"] != p.get("agent_session"):
                session.finished = session.last_record = session.before = None
                session.history = health.History(session.health)
                session.health.see("records", "history", True)
                session.health.see("database", "history", True)
            was_waiting = p["kind"] == "claude" and session._claude_waiting()
            session.pane = p
            if p["kind"] == "claude":
                if session._suppressed_warning():
                    session._suppressed = True
                elif session._suppressed and not session.had_backend:
                    session._suppressed = False
                    session.health.defer("state")
                if was_waiting and not session._claude_waiting():
                    if (provider := self.providers.get("claude")) and hasattr(provider, "resume_missing"):
                        provider.resume_missing(session.tid)
            kinds.add(p["kind"])
            if dirty is not None and session.tid not in dirty and session.target:
                continue
            if session.conversation and target(p).session_id not in (None, session.conversation):
                # The same process goes on with another conversation. Row ids of
                # Antigravity are mere numbers and would match the old messages.
                session.conversation = session.previous = None
                session.echoes.clear()
            if session.target:
                session.target = target(p, session.target)
            elif session.via_terminal is not None:
                session.fallback()
        for kind in kinds & self.wake.keys():
            # status deliberately has compare=False on Target. Forward every
            # applied snapshot, even if all the targets still compare equal.
            if kind in self.providers:
                self.publish(kind, dirty)
            self.wake[kind].set()

    def changed(self, kind, tid, *, quiet=False):
        session = self.panes.get(tid)
        if not session or session.pane["kind"] != kind or not session.target or kind in self.failed:
            return
        if not quiet:
            self.inbox.cards.pop(tid, None)
        session.unavailable = ""
        try:
            provider = self.providers[kind]
            if hasattr(provider, "look"):
                session.follow(provider.shown.get(tid), provider.look(tid))
            session.unavailable = getattr(provider, "unavailable", {}).get(tid, "")
            backend = provider.backends.get(tid)
            if (backend and backend.target == session.target and backend.conversation
                    and session.target.session_id in (None, backend.conversation)
                    and backend.state in ("working", "idle", "needs_you")
                    and backend.can <= ABILITIES):
                # A full provider update can revoke a quiet window. Skip
                # rebinding only after rechecking its live permissions and
                # all the work bind() could have picked up in the meantime.
                driver = session.driver
                if (quiet and driver is not SCREEN and backend is driver.backend
                        and backend.can == driver.can and backend.conversation == driver.conversation
                        and backend.state != "needs_you" and backend.turn == session.running
                        and not backend.requests and not session.pending and not session.unshown
                        and not session.locked and not session.view and not getattr(backend, "checking", False)
                        and not session.unavailable and tid not in self.inbox.worker.engines.waiting
                        and backend.queued == session.queued and not getattr(backend, "dropped", ())
                        and all(session.echoes.get(ident) == nonce for nonce, ident in backend.echoes.items())
                        and (not session.said or session.said == (
                            backend.conversation, getattr(backend, "title", backend.target.title)))):
                    return
                session.bind(backend)
                return
        except Exception:
            pass
        session.bind(None)

    def publish(self, kind, dirty=None):
        targets = {tid: s.target for tid, s in self.panes.items() if s.pane["kind"] == kind and s.target}
        try:
            self.providers[kind].update(targets)
        except Exception:
            self.failed.add(kind)
            for tid in targets:
                self.panes[tid].unavailable = ""
                self.panes[tid].bind(None)
            return
        self.failed.discard(kind)
        for tid in targets:
            self.changed(kind, tid, quiet=dirty is not None and tid not in dirty)

    def claude_paused(self, tid):
        session = self.panes.get(tid)
        return bool(session and session._claude_waiting())

    async def serve(self, kind):
        wake = self.wake[kind]
        await wake.wait()
        module, name, _ = PROVIDERS[kind]
        worker = self.inbox.worker
        try:
            factory = getattr(await worker.slow(importlib.import_module, module), name)
            async with factory(lambda tid: self.changed(kind, tid)) as provider:
                if kind == "codex" and hasattr(provider, "refresh"):
                    provider.refresh = self.inbox.codex_refresh
                if kind == "claude" and hasattr(provider, "paused"):
                    provider.paused = self.claude_paused
                self.providers[kind] = provider
                retry = False
                while True:
                    try:
                        await asyncio.wait_for(wake.wait(), 2 if retry or kind in self.failed else None)
                    except TimeoutError:
                        if kind in self.failed:
                            self.publish(kind)
                    retry = False
                    wake.clear()
                    for tid, session in list(self.panes.items()):
                        if session.pane["kind"] != kind or session.target:
                            continue
                        try:
                            value, marker = await worker.slow(prepare, session.pane, session.claims)
                        except Exception:
                            retry = True  # foreground may still be the launching shell
                            continue
                        if self.panes.get(tid) is not session:
                            marker.close()
                            continue
                        if session.pane.get("foreground_process_group_id") not in (None, value.group):
                            marker.close()
                            retry = True
                            continue
                        facts = health.launched(value.agent_name)
                        session.health.versioned(facts.get("version"))
                        if value.kind == "codex" and facts.get("stage"):
                            session.health.see(facts["stage"], "send", False, facts.get("names", ()), key="launch")
                        session.target = replace(target(session.pane, value), health=session.health)
                        session.marker = marker
                        self.publish(kind)
        except Exception:
            pass  # each provider is optional, including import and cleanup
        finally:
            self.providers.pop(kind, None)
            for session in self.panes.values():
                if session.pane["kind"] == kind:
                    session.unavailable = ""
                    session.bind(None)
                    session.close(keep_hint=not worker.stop.is_set())

    async def run(self):
        await asyncio.gather(self.inbox.worker.stop.wait(), *(self.serve(kind) for kind in PROVIDERS))
