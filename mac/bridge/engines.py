"""Engine catalog reads and guarded changes under the normal action reservation."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import fcntl
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

import arbiter
import engine
import feed
import herdr
import prompts
from actions import Action, paste, turn
from readers import roots
from wire import Reject, now, require, terminal_id


ACTIVE_LIMIT = 30
ATTEMPT_LIMIT = 10
CLEANUP_LIMIT = 2
PASTE_WAIT = 2
NOTICE_WAIT = 1


class AwaitingPaste(Reject):
    """Return was declined before any write. The editor is still empty."""


def catalog(agent):
    if agent == "claude":
        return engine.claude_models()
    try:
        if agent == "codex":
            path = roots().codex[0] / "models_cache.json"
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as f:
                    data = f.read(2**21 + 1)
                if len(data) <= 2**21:
                    return engine.codex_models(json.loads(data))
        if agent == "agy":
            path = Path(os.getenv("HERDR_LINK_AGY") or Path.home() / ".local/bin/agy")
            text = subprocess.check_output([path, "models"], stdin=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, timeout=8)
            if len(text) <= 65536:
                return engine.agy_models(text.decode())
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, RecursionError, IndexError):
        pass
    return []


class Engines:
    def __init__(self, worker):
        self.worker = worker
        self.cache = {}
        self.waiting = {}
        self.changes = set()

    async def models(self, agent):
        async with self.worker.lock("models", agent):
            until, models = self.cache.get(agent, (0, []))
            if time.monotonic() >= until:
                models = await self.worker.io(catalog, agent)
                self.cache[agent] = time.monotonic() + (30 if models else 2), models
            return models

    async def list(self, message, key, serial):
        inbox = self.worker.inbox
        require(("id" in message) != ("kind" in message))
        tid = terminal_id(message["id"]) if "id" in message else None

        def target():
            require(inbox.online, "offline")
            p = inbox.panes.get(tid)
            require(p, "gone")
            return p

        p = target() if tid else None
        agent = p["kind"] if p else message["kind"]
        require(agent in ("claude", "codex", "agy"))
        models = await self.models(agent)
        tail = {}
        if tid and serial == self.worker.serial and (ref := herdr.session_ref(p)):
            current = inbox.engine(p)
            if "model" not in current or "effort" not in current:
                tail = await self.worker.slow(feed.latest_engine, agent, ref, roots())
        if serial != self.worker.serial:
            return
        response = dict(type="engine", nonce=key, rev=arbiter.digest(models), models=models, current={})
        if tid:
            latest = target()
            require(herdr.identity(p) == herdr.identity(latest) and
                    p["agent_name"] == latest["agent_name"], "changed")
            # Keep newer screen observations and any queued change. A
            # reader that caught up during the lookup takes precedence.
            current = inbox.engine(latest)
            current.pop("next", None)
            if (tail and not self.worker.feeds.summary(latest).get("engine")
                    and current.get("model", tail.get("model")) == tail.get("model")):
                inbox.note_engine(latest, {**tail, **current})
            response.update(id=tid, current=inbox.engine(latest))
        else:
            response["kind"] = agent
        if agent == "agy":
            response["shared"] = True
        return response

    async def before_send(self, action):
        # Codex and Antigravity have priority from dispatch. Claude joins
        # only while operating the picker or recovering a covered paste.
        while change := next((op for op in self.changes if op.tid == action.tid), None):
            self.worker.acting.discard(action)
            action.check_time()
            # Recheck wall time after sleep or a clock adjustment too.
            left = (action.data["madeAt"] + 43_200_001 - now()) / 1000
            try:
                await asyncio.wait_for(change.finished.wait(), min(left, 1))
            except TimeoutError:
                continue
            action.check_time()
        self.worker.acting.add(action)

    def wake(self, before, after):
        for tid, change in self.waiting.items():
            if before.get(tid, {}).get("agent_status") != after.get(tid, {}).get("agent_status"):
                change.retry.set()


class Change(Action):
    def __init__(self, worker, data):
        super().__init__(worker, data)
        self.agent = data["agent"]
        self.wanted = engine.choice(data)
        self.finished = asyncio.Event()
        self.retry = asyncio.Event()
        self.engines = worker.engines
        if self.agent != "claude":
            self.engines.changes.add(self)
        else:
            # Dispatch runs before the first await, including reservation
            # and opening the shared file. The Mac's clock spans workers.
            self.order = time.monotonic_ns()
        self.picker = False
        self.opening = self.pasted = self.command_seen = False
        self.cleaning = None
        self.staged = False
        self.saved = False
        self.claim = None
        self.old_notices = []
        self.old_prefixes = set()
        self.committed_at = None
        self.kept = False
        self.budget = None
        self.attempt_until = None

    def connected(self):
        super().connected()
        # A shielded write can still be in the executor when the deadline
        # fires. Check it again on the writing thread before sendall.
        if self.cleaning is not None:
            require(time.monotonic() < self.cleaning, "unavailable")
        elif self.budget is not None and (deadline := self.budget.when()) is not None:
            require(time.monotonic() < deadline, "unavailable")

    def remember_notice(self, value):
        if value and value not in self.old_notices:
            self.old_notices.append(value)

    def remember_screen(self, view):
        text = engine.claude_toast(view, raw=True)
        if text.endswith("…"):
            self.old_prefixes.add(text[:-1].rstrip())
        self.remember_notice(engine.claude_notice(text))
        self.remember_notice(engine.screen("claude", view))

    def editor_status(self, p):
        return super().editor_status(p) or (self.agent == "claude" and bool(turn(p)))

    def matches(self, p):
        return (p["kind"] == self.agent and self.data["key"] in
                (p.get("provisional"), p.get("previous_key"), herdr.recipient(p)))

    def check_frame(self, phase, parsed, view, *, switch=None, claimed=False):
        """The only Claude surfaces that can continue an operation.
        Anything else ends ownership, including during the final write guard."""
        if not claimed and not prompts.away("claude", view) and not prompts.elsewhere("claude", view):
            identity = prompts.claude_model_identity(parsed, view)
            if identity:
                if phase == "opening" or (phase in ("picker", "save", "closing") and identity == self.picker):
                    return "picker"
            elif parsed:
                if (phase in ("save", "switch") and switch and parsed.switch_model == switch
                        and parsed.state.focus == "1"):
                    self.picker = False
                    return "switch"
            elif not prompts.looks_open("claude", view):
                if phase in ("pasted", "opening") and prompts.holds("claude", view, "/model"):
                    return "command"
                if (phase in ("pasted", "opening", "save", "switch", "editor", "closing")
                        and prompts.composer("claude", view) == ""):
                    return "editor"
            if not parsed and not identity and prompts.claude_incomplete(view):
                return "cut"
        self.picker = self.opening = self.pasted = False
        raise Reject("prompt_pending" if parsed and parsed.prompt["kind"] != "menu" else "prompt_changed")

    def inspect(self, p):
        if not self.staged or not self.editor_status(p):
            return herdr.inspect_dialog(p)
        with arbiter.record(self.tid) as record:
            parsed, pending, stamp, view = herdr.inspect_dialog(p, record=record)
            # A phone answer claims its question until the editor returns.
            # Normal clear() deliberately excludes slash completions. Only
            # our unchanged command proves the question is gone, even if
            # it was only half painted when it first covered the paste.
            if (not parsed and stamp[2] and not record.data.get("base") and not prompts.looks_open("claude", view)
                    and not prompts.elsewhere("claude", view) and not prompts.away("claude", view)):
                if prompts.draft("claude", view) not in (None, "/model"):
                    self.pasted = False
                    raise Reject("draft")
                if prompts.holds("claude", view, "/model"):
                    require(herdr.foreground(p) == self.group, "changed")
                    stamp = record.observe(herdr.recipient(p), None, clear=True)
                    pending = False
            return parsed, pending, stamp, view

    async def execute(self, full=False):
        try:
            return await super().execute(full)
        finally:
            self.release_sends()
            if self.engines.waiting.get(self.tid) is self:
                del self.engines.waiting[self.tid]
            self.inbox.changed.set()

    def release_sends(self, lease=None):
        if lease is not None:
            # Keep the replacement ticket, but let another worker send.
            fcntl.flock(lease, fcntl.LOCK_UN)
        self.engines.changes.discard(self)
        self.finished.set()

    @asynccontextmanager
    async def hold(self):
        # Serialize local attempts in arrival order. A peer can spend
        # longer than the ordinary lock timeout waiting for its picker.
        async with AsyncExitStack() as locks:
            if self.agent == "claude":
                await locks.enter_async_context(self.worker.lock("engine", self.tid))
            await locks.enter_async_context(arbiter.active(self.worker, self.tid))
            while True:
                try:
                    await locks.enter_async_context(arbiter.hold(self.worker, self.tid))
                    break
                except Reject as exc:
                    if (self.agent != "claude" or str(exc) != "busy" or
                            not await self.worker.io(arbiter.engine_waiting, self.tid)):
                        raise
            yield

    async def perform(self, activity):
        models = await self.engines.models(self.agent)
        # A shared lease survives a phone disconnect, but not a worker
        # crash. Only its dispatch ticket is shared, never a draft or a key.
        lease = activity.enter_context(await self.worker.io(arbiter.open_file, self.tid, ".engine"))
        if self.agent == "claude":
            # Staging releases the input lock between polls. On expiry or
            # cancellation, take one last guarded look before losing the lease.
            activity.push_async_callback(self.cleanup)
        self.budget = budget = await activity.enter_async_context(asyncio.timeout(None))
        remaining = ACTIVE_LIMIT
        clock = asyncio.get_running_loop().time
        ticket = None
        while True:
            if ticket:
                try:
                    await asyncio.wait_for(self.retry.wait(), .35)
                except TimeoutError:
                    pass
                self.retry.clear()
                require(self.staged or os.pread(lease.fileno(), 16, 0) == ticket, "replaced")
                pane = self.inbox.panes.get(self.tid)
                if not self.staged and self.inbox.online and pane and self.matches(pane) and (
                        (self.agent != "claude" and turn(pane)) or pane["agent_status"] == "blocked"):
                    continue  # no lock or RPC while waiting for the turn or an answer
            paused = self.staged and budget.when() is None
            if paused:
                budget.reschedule(clock() + remaining)
            async with self.hold():
                self.connected()
                p = await self.worker.io(herdr.resolve, self.tid)
                self.check_recipient(p)
                require(not p["launch_pending"], "busy")
                require(self.inbox.state(p) != "stopped", "not_running")
                if ticket:
                    require(self.staged or os.pread(lease.fileno(), 16, 0) == ticket, "replaced")
                    self.check_target(self.initial, p)
                else:
                    self.initial = p
                    self.group = await self.worker.io(herdr.foreground, p)
                if self.staged:
                    # Only a freshly resolved blocked terminal pauses the
                    # budget. A stale inbox or lingering claim cannot pin it.
                    if p["agent_status"] == "blocked":
                        if not paused:
                            remaining = budget.when() - clock()
                        budget.reschedule(None)
                        continue
                peer = (self.agent == "claude" and not self.staged and
                        await self.worker.io(arbiter.engine_waiting, self.tid))
                if not ticket or (self.agent == "claude" and not self.staged):
                    arbiter.lock(lease, fcntl.LOCK_SH)
                engine.validate(models, self.data)
                try:
                    _, pending, _, view = await self.worker.io(self.inspect, p)
                except Reject as exc:
                    if self.staged and str(exc) in ("busy", "prompt_pending", "unavailable"):
                        continue
                    if self.agent != "claude" or str(exc) != "bottom":
                        raise
                    pending, view = True, None
                self.last_view = view
                ready = not pending and p["agent_status"] != "blocked"
                if self.agent == "claude":
                    ready = (ready and self.editor_status(p) and not prompts.elsewhere(self.agent, view)
                             and not prompts.away(self.agent, view))
                    draft = prompts.draft(self.agent, view) if ready else None
                    if self.staged:
                        # A question covered the paste before Return. Leave the lock
                        # free for answers. Even a replaced request must clean up its
                        # own unchanged text before a waiting send can proceed.
                        if draft is None or (not draft and not self.command_seen):
                            continue
                        if draft and draft != "/model":
                            self.pasted = False
                            raise Reject("draft")
                        if draft:
                            self.command_seen = True
                            try:
                                await self.empty_editor(p, "/model")
                            except Reject as exc:
                                if str(exc) == "draft" and self.last_draft not in (None, "", "/model"):
                                    self.pasted = False
                                    raise
                                if str(exc) in ("changed", "gone", "not_running"):
                                    raise
                                # A second question can arrive in either
                                # erasure guard. Yield for its answer too.
                                continue
                        self.pasted = False
                        require(not self.saved, "unavailable")  # interrupted verification, never save twice
                        self.staged = self.issued = False
                        self.release_sends(lease)
                        remaining = budget.when() - clock()
                        budget.reschedule(None)
                        continue
                    ready = ready and not peer and draft == ""
                seen = self.inbox.screen_engine(p, view)
                current = self.inbox.engine(p)
                current.pop("next", None)
                engine.validate(models, self.data, current)
                if not ticket:
                    require(ready or self.agent == "claude", "prompt_pending")
                    # Supersede a peer even on a no-op. A Claude change
                    # needs its marker during the first attempt too, so a
                    # send can distinguish a slow picker from other writers.
                    if self.agent == "claude":
                        # A newer dispatch may already have acquired and
                        # released the lease while this one awaited I/O.
                        previous = os.pread(lease.fileno(), 16, 0)
                        if previous.startswith(b"CC"):
                            order = int.from_bytes(previous[2:10], "big")
                            require(not self.order < order <= time.monotonic_ns(), "replaced")
                        replacement = b"CC" + self.order.to_bytes(8, "big") + secrets.token_bytes(6)
                        require(os.pwrite(lease.fileno(), replacement, 0) == 16, "unavailable")
                    else:
                        replacement = secrets.token_bytes(16)
                        lease.truncate(0)
                    self.engines.waiting.pop(self.tid, None)
                if ready:
                    # Claude serializes notifications. Even a matching one
                    # can belong to the change before the last one.
                    if self.agent != "claude" and engine.meets(seen, self.wanted):
                        self.observed = current
                        return
                    if not turn(p) or self.agent == "claude":
                        self.worker.acting.add(self)
                        if self.agent == "claude":
                            self.finished.clear()
                            self.engines.changes.add(self)
                            require(remaining > 0, "unavailable")
                            budget.reschedule(clock() + remaining)
                        try:
                            await self.apply(p, models)
                            return
                        except Reject as exc:
                            # Only a declined guard is retryable. No replay after
                            # Return, or after an uncertain terminal write.
                            if (self.agent != "claude" or (self.issued and not self.staged)
                                    or str(exc) not in ("bottom", "draft", "prompt_pending", "busy")):
                                raise
                if self.agent == "claude" and not self.staged:
                    self.release_sends(lease)
                    if budget.when() is not None:
                        remaining = budget.when() - clock()
                        budget.reschedule(None)
                if not ticket:
                    ticket = replacement
                    if self.agent != "claude":
                        require(os.pwrite(lease.fileno(), ticket, 0) == 16, "unavailable")
                    self.engines.waiting[self.tid] = self
                    self.observed = dict(current, next=self.wanted)
                    self.worker.send(await self.finish("queued"))
                    self.inbox.changed.set()
                self.worker.acting.discard(self)

    def read(self, initial, *, observing=False):
        p = herdr.resolve(self.tid)
        self.check_target(initial, p)
        # A session-only commit can briefly look like a turn. Evidence
        # reads need no idle editor. Every key still has its own guard.
        require(observing or self.agent == "claude" or not turn(p), "busy")
        if self.agent == "claude":
            with arbiter.record(self.tid) as record:
                parsed, pending, stamp, view = herdr.inspect_dialog(p, record=record)
                owner = record.data.get("owner")
            if stamp[2] and (not self.claim or owner != self.claim):
                self.check_frame("claimed", parsed, view, claimed=True)
        else:
            parsed, pending, stamp, view = herdr.inspect_dialog(p)
        self.last_view = view
        require(herdr.foreground(p) == self.group, "changed")
        if self.agent != "claude":
            require(not parsed or parsed.prompt["kind"] == "menu", "prompt_pending")
        return p, parsed, stamp, view, pending

    async def changed(self, p, previous=None, *, editor=False, switch=None):
        unreadable = None
        opening = self.agent == "claude" and previous is None and not editor
        phase = ("opening" if opening else "picker" if not editor else
                 "switch" if previous and previous.switch_model else "save")
        deadline = time.monotonic() + 2
        # Keep the reservation after a slow Return. A late picker is for
        # cleanup only, never for another selection or a second Return.
        async with asyncio.timeout(None if opening else 2):  # still inside apply's ten-second limit
            while True:
                await asyncio.sleep(.05)
                try:
                    frame = await self.worker.io(self.read, p, observing=editor)
                except Reject as exc:
                    if self.agent == "claude" and str(exc) == "bottom" and (opening or self.picker):
                        continue  # the next intact frame can still identify our picker
                    raise
                current, menu, stamp, view, pending = frame
                if self.agent == "claude":
                    surface = self.check_frame("picker" if unreadable else phase, menu, view, switch=switch)
                    if editor and surface == "editor":
                        self.picker = False
                        require(not pending, "prompt_changed")
                        return frame
                    # Even after s a notice under the old picker or the
                    # switch question predates the returned editor.
                    self.remember_screen(view)
                    if surface == "cut":
                        continue
                    if surface in ("command", "editor"):
                        if surface == "command" and time.monotonic() >= deadline + 2:
                            raise TimeoutError
                        continue
                    if surface == "picker":
                        if opening:
                            identity = prompts.claude_model_identity(menu, view)
                            self.picker = identity
                            self.opening = self.pasted = False
                            if not menu and unreadable is None:
                                unreadable = identity
                                continue
                            require(menu, "prompt_changed")
                            require(time.monotonic() < deadline, "unavailable")
                        if editor or not menu:
                            continue
                    if phase == "switch":
                        continue  # our confirmation is still painted
                if menu and not stamp[2] and (not previous or menu.prompt["fp"] != previous.prompt["fp"]):
                    if self.agent != "claude" and turn(current):
                        continue  # no next key until the question is ready
                    return frame
                if self.agent == "claude":
                    continue
                if editor and not pending and (prompts.composer(self.agent, view) == ""
                                               or engine.screen(self.agent, view)):
                    self.picker = False
                    return frame
                # Allow a partial repaint. A persistent picker without
                # readable rows only authorizes guarded cleanup.
                panel = prompts.model_panel(self.agent, view) if not menu and pending else None
                require(not panel or panel != unreadable, "prompt_changed")
                unreadable = panel

    async def key(self, frame, step):
        p, menu, stamp, view, _ = frame
        require(not stamp[2] and menu and menu.state.focus, "prompt_changed")
        # A claim belongs to this menu commit alone. Earlier command
        # pastes must not retain a claim if this last guard declines.
        previous, self.issued = self.issued, False
        try:
            await self.answer_steps(p, menu, stamp, menu_step=step)
        finally:
            self.issued |= previous

    def check_paste_time(self):
        # Reserve a whole attempt before a fresh paste, including after
        # staged recovery. Cleanup has its own independent deadline.
        remaining = self.budget and self.budget.when()
        require(remaining is None or remaining - time.monotonic() >= ATTEMPT_LIMIT, "unavailable")
        require(self.attempt_until is None or self.attempt_until - time.monotonic() > .3 + PASTE_WAIT, "unavailable")

    async def command(self, p, text):
        if self.agent == "claude":
            self.check_paste_time()
        await self.guarded_write(p, "pane.send_text", text=paste(text))
        await asyncio.sleep(.3)

        def held(current, view):
            if not prompts.holds(self.agent, view, text):
                if self.agent == "claude":
                    draft = prompts.draft(self.agent, view)
                    if draft == "":
                        raise AwaitingPaste("bottom")
                    if draft is None:
                        raise Reject("bottom")
                raise Reject("draft")
            if self.agent == "claude" and turn(current):
                require(prompts.claude_model_command(view), "unavailable")

        self.check_editor = held
        previous, self.issued = self.issued, False
        try:
            deadline = time.monotonic() + PASTE_WAIT
            while True:
                try:
                    await self.guarded_write(p, "pane.send_keys", keys=["enter"])
                    break
                except AwaitingPaste:
                    if self.issued or time.monotonic() >= deadline:
                        raise  # keep the paste staged until it can be cleared
                    await asyncio.sleep(.06)
        except Reject as exc:
            if self.agent == "claude" and not self.issued:
                if str(exc) == "unavailable" and self.last_view and prompts.holds("claude", self.last_view, text):
                    # No positive command completion. Never submit a bare /model.
                    self.command_seen = True
                elif str(exc) in ("prompt_pending", "bottom", "busy") and not (
                        self.last_view and prompts.model_panel("claude", self.last_view)):
                    self.staged = True
                else:
                    self.pasted = False
            raise
        finally:
            # For Claude only the observed picker appearance permits Esc.
            self.picker = self.issued and self.agent != "claude"
            self.issued |= previous
            self.check_editor = None

    async def open(self, p):
        await self.command(p, "/model")
        frame = await self.changed(p)
        require(frame[1].prompt["title"] == prompts.MODEL_TITLES[self.agent], "prompt_changed")
        return frame

    async def focus(self, frame, wanted, *, number=None):
        """One existing menu step at a time. Verify the entire overlap
        after a scroll and the chosen row again just before committing."""
        for _ in range(40):
            p, menu, stamp, view, _ = frame
            matches = [o["id"] for o in menu.prompt["options"] if wanted(o)]
            if not matches and number and menu.prompt["more"] and all(r[0] for r in menu.menu_rows):
                # Codex's numbered viewport does not always fit the last
                # model. A number can guide an arrow, never a selection.
                rows = {int(r[0]): r for r in menu.menu_rows}
                require(number not in rows, "engine")
                at = int(menu.menu_rows[int(menu.state.focus)-1][0])
                delta = 1 if at < number else -1
                await self.key(frame, prompts.Step(keys=["down" if delta > 0 else "up"], commits=False))
                frame = await self.changed(p, menu)
                now = frame[1]
                require(now.base == menu.base and all(r[0] for r in now.menu_rows), "prompt_changed")
                overlap = [r for r in now.menu_rows if int(r[0]) in rows]
                require(overlap and all(rows[int(r[0])] == r for r in overlap)
                        and int(now.menu_rows[int(now.state.focus)-1][0]) == at + delta, "prompt_changed")
                continue
            require(len(matches) == 1, "engine")
            steps = menu.actions[matches[0]]
            if steps[0].commits:
                require(menu.state.focus == matches[0], "prompt_changed")
                return frame
            await self.key(frame, steps[0])
            frame = await self.changed(p, menu)
            require(prompts.ready(menu, frame[1], steps[1], None), "prompt_changed")
        raise Reject("engine")

    async def adjust(self, frame, effort):
        for _ in range(len(engine.LEVELS)):
            p, menu, stamp, view, _ = frame
            level = engine.slider(self.agent, view)
            if not effort or level == effort:
                return frame
            require(level and "←/→" in menu.prompt["keys"], "engine")
            direction = "right" if engine.LEVELS.index(level) < engine.LEVELS.index(effort) else "left"
            await self.key(frame, prompts.Step(keys=[direction], commits=False))
            frame = await self.changed(p, menu)
            require(menu.base == frame[1].base and menu.state == frame[1].state and
                    menu.menu_rows == frame[1].menu_rows and engine.slider(self.agent, frame[3]) != level,
                    "prompt_changed")
        raise Reject("engine")

    async def codex(self, frame, item):
        p, menu, _, view, _ = frame
        require(view.text.rstrip().endswith("enter select · esc back"), "engine")
        await self.key(frame, menu.actions[menu.state.focus][-1])
        frame = await self.changed(p, menu, editor=not item["efforts"])
        if not frame[1] and not item["efforts"]:
            return frame
        menu = frame[1]
        title = "Select Reasoning Level for "
        require(menu and menu.prompt["title"].startswith(title) and
                engine.slug(menu.prompt["title"][len(title):]) == item["model"], "prompt_changed")
        effort = self.data.get("effort") or item.get("effort")
        if effort in ("max", "ultra") and not any(
                engine.level(o["label"]) == effort for o in menu.prompt["options"]):
            frame = await self.focus(frame, lambda o: o["label"] == "More reasoning…")
            menu = frame[1]
            require(frame[3].text.rstrip().endswith("enter select · esc back"), "engine")
            await self.key(frame, menu.actions[menu.state.focus][-1])
            frame = await self.changed(p, menu)
            require(frame[1].prompt["title"] == "Advanced Reasoning", "prompt_changed")
        frame = await self.focus(frame, lambda o: engine.level(o["label"]) == effort)
        menu = frame[1]
        footer = frame[3].text.rstrip().splitlines()[-1].strip()
        if footer == "enter default · s session · esc back" and "s" in menu.prompt["keys"]:
            await self.key(frame, prompts.Step(text="s"))
        else:
            require(footer == "enter session · esc back", "engine")
            await self.key(frame, menu.actions[menu.state.focus][-1])
        return await self.changed(p, menu, editor=True)

    async def dismiss(self, p, frame=None):
        if self.agent != "claude":
            self.picker = False
        depth = 4
        async with asyncio.timeout(CLEANUP_LIMIT):
            while True:
                try:
                    _, menu, stamp, view, pending = frame or await self.worker.io(self.read, p)
                except Reject as exc:
                    if self.agent != "claude" or str(exc) != "bottom":
                        raise
                    await asyncio.sleep(.05)
                    continue
                frame = None
                if self.agent == "claude":
                    phase = "opening" if self.opening else "pasted" if self.pasted else "closing"
                    surface = self.check_frame(phase, menu, view)
                    if surface == "cut" or (surface == "editor" and
                                            (self.opening or self.pasted and not self.command_seen)):
                        # Cancellation can arrive before the write paints.
                        # Watch only within the independent cleanup window.
                        await asyncio.sleep(.05)
                        continue
                    if surface == "command":
                        return await self.empty_editor(p, "/model")
                    if surface == "editor":
                        return  # no later picker can inherit this cleanup
                    if self.opening and surface == "picker":
                        self.picker = prompts.claude_model_identity(menu, view)
                        self.opening = self.pasted = False
                if not pending and prompts.composer(self.agent, view) == "":
                    return
                panel = prompts.model_panel(self.agent, view)
                # Only back outwards. A repaint or a new highlight on
                # the same level never authorizes a second Esc.
                if panel and panel[2] < depth:
                    identity = self.picker if self.agent == "claude" else stamp
                    await self.guarded_write(p, "pane.send_keys", keys=["esc"], commits=False,
                                             dismiss=(identity, panel))
                    depth = panel[2]
                elif not panel and menu:
                    raise Reject("prompt_changed")
                await asyncio.sleep(.05)

    async def cleanup(self, p=None, frame=None):
        """Finish under the lease, even if the enclosing deadline fired.
        Only the exact command or an owned picker can authorize a key."""
        if not (self.picker or self.opening or self.pasted):
            return

        async def finish():
            async with asyncio.timeout(CLEANUP_LIMIT) as limit, AsyncExitStack() as locks:
                self.cleaning = limit.when()
                if p is None:
                    await locks.enter_async_context(self.hold())
                await self.dismiss(p or self.initial, frame)

        task = asyncio.create_task(finish())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise
        except TimeoutError:
            raise Reject("unavailable")
        finally:
            self.picker = self.opening = self.pasted = False
            self.cleaning = None

    async def apply(self, p, models):
        self.before = self.worker.feeds.summary(p).get("engine")
        if self.agent == "claude":
            self.remember_screen(self.last_view)
            self.kept = engine.claude_kept(self.last_view)
        try:
            async with asyncio.timeout(ATTEMPT_LIMIT) as attempt:
                self.attempt_until = attempt.when()
                if self.agent == "agy" and self.data.get("model") in engine.ORCHESTRATORS.values():
                    # One "Orchestrator" row stands for two different ids.
                    # 1.6.4's inline command accepts the exact catalog id.
                    await self.command(p, "/model " + self.data["model"])
                    final = await self.changed(p, editor=True)
                    require(not final[1], "prompt_changed")
                    return await self.confirm_change(p, final[3], self.data["model"])
                frame = await self.open(p)
                model = self.data.get("model")
                if not model:
                    marked = [o for o in frame[1].prompt["options"] if o["current"]]
                    require(len(marked) == 1, "engine")
                    model = self.model_id(marked[0])
                item = next((m for m in models if m["model"] == model), None)
                require(item and ("effort" not in self.data or self.data["effort"] in item["efforts"]), "engine")
                number = models.index(item) + 1 if self.agent == "codex" else None
                frame = await self.focus(frame, lambda o: self.model_id(o) == model
                                         and ("model" in self.data or o["current"]), number=number)
                if self.agent == "codex":
                    final = await self.codex(frame, item)
                else:
                    frame = await self.adjust(frame, self.data.get("effort"))
                    menu = frame[1]
                    switch = None
                    if self.agent == "claude":
                        require("s" in menu.prompt["keys"] and "s to use this session only" in frame[3].text,
                                "engine")
                        self.before_source = self.worker.feeds.summary(p).get("_engine_source")
                        await self.key(frame, prompts.Step(text="s"))
                        self.saved = True
                        # Keep the picker identity until we see its replacement.
                        # The switch confirmation never inherits Esc.
                        if "model" in self.data:
                            switch = item["label"]
                    else:
                        require("enter Select  esc Go Back" in frame[3].text, "engine")
                        await self.key(frame, menu.actions[menu.state.focus][-1])
                    final = await self.changed(p, menu, editor=True, switch=switch)
                    if final[1] and final[1].switch_model:
                        # Only the immediate result of our session-only key.
                        self.before_source = self.worker.feeds.summary(p).get("_engine_source")
                        await self.key(final, final[1].actions["1"][0])
                        # The claimed question may linger until repaint.
                        final = await self.changed(p, final[1], editor=True, switch=switch)
                require(not final[1], "prompt_changed")
                await self.confirm_change(p, final[3], model)
        except (Exception, asyncio.CancelledError) as exc:
            if self.agent == "claude" and str(exc) in ("changed", "gone", "not_running"):
                self.picker = self.opening = self.pasted = False
            if self.agent == "claude" and not self.staged:
                try:
                    await self.cleanup(p)
                except Reject:
                    if isinstance(exc, asyncio.CancelledError):
                        raise exc
                    raise
            elif self.picker and not isinstance(exc, asyncio.CancelledError):
                try:
                    await self.dismiss(p)
                except TimeoutError:
                    raise Reject("unavailable")
            raise
        finally:
            self.inbox.request_screen(self.tid)

    def model_id(self, option):
        label = option["label"]
        if self.agent == "agy":
            return engine.AGY.get(label) or engine.ORCHESTRATORS.get(label)
        if self.agent == "codex":
            return engine.slug(label)
        if label == "Default (recommended)" and option["current"] and "model" not in self.data:
            for alias, (name, _) in engine.CLAUDE.items():
                if option.get("note", "").startswith(name + " · "):
                    return alias
        return label.lower()

    async def confirm_change(self, p, view, model):
        # An effort-only change can leave just the effort badge visible.
        def matches(value):
            return value.get("model", model) == model and engine.meets(value, self.wanted)

        def proof(view):
            value = engine.screen(self.agent, view, saving=True)
            if self.agent == "claude":
                # A wider paint of an old clipped toast is still old.
                toast = engine.claude_toast(view, raw=True)
                if (any(matches(old) or engine.meets(value, old) for old in self.old_notices)
                        or any(toast.startswith(prefix) for prefix in self.old_prefixes)
                        or not self.kept and engine.claude_kept(view)):
                    return {}
            return value

        seen = proof(view)
        verified_at = self.committed_at
        current = p
        if not matches(seen):
            # A CLI can omit the status while writing its local-command
            # record. Wake the existing reader, without opening a second log.
            feeds = self.worker.feeds
            reader = feeds.cache.get(self.tid)
            if reader:
                reader.due = 0
                feeds.background_wake.set()
                feeds.refresh.set()
            deadline = time.monotonic() + (NOTICE_WAIT if self.agent == "claude" else 2)
            while time.monotonic() < deadline:
                await asyncio.sleep(.08)
                current, menu, _, view, pending = await self.worker.io(self.read, p, observing=True)
                if self.agent == "claude":
                    if self.check_frame("editor", menu, view) == "cut":
                        continue
                require(not pending and not menu, "prompt_pending")
                seen = proof(view)
                if matches(seen):
                    break
                card = feeds.summary(p)
                recorded = card.get("engine")
                if self.agent == "claude":
                    source = card.get("_engine_source")
                    # Moving the reader's offset proves only that it caught
                    # up. Require a dated local command after our actual key.
                    at = getattr(source, "at", None)
                    if (at and self.committed_at and self.committed_at < at <= now()
                            and source != self.before_source and source.command and matches(source.command)
                            and (self.kept or not engine.claude_kept(view))):
                        self.remember_notice(engine.screen("claude", view))
                        seen = source.command
                        verified_at = at
                        break
                elif recorded and recorded != self.before and matches(recorded):
                    self.observed = recorded
                    return
        verified = False
        if (self.agent == "claude" and not matches(seen)
                and self.editor_status(current) and prompts.composer(self.agent, view) == ""):
            # The toast may be missing, clipped or several changes behind.
            # Re-open once to read the saved mark and slider. Never save twice.
            require(self.kept or not engine.claude_kept(view) or engine.claude_toast(view, raw=True), "unavailable")
            self.remember_notice(engine.screen("claude", view))
            frame = await self.open(p)
            menu = frame[1]
            marked = [o for o in menu.prompt["options"] if o["current"]]
            require(len(marked) == 1 and marked[0]["id"] == menu.state.focus, "unavailable")
            alias = self.model_id(marked[0])
            require(alias in engine.CLAUDE, "unavailable")
            seen = engine.value(alias, engine.CLAUDE[alias][0], engine.slider(self.agent, frame[3]))
            verified_at = now()
            await self.cleanup(p, frame)
            verified = True
        # A verified different mark also supersedes the stale notice, even
        # though the requested change cannot be reported as delivered.
        if verified or matches(seen):
            if self.old_notices:
                self.inbox.old_notices[self.tid] = self.old_notices
            self.inbox.note_engine(p, seen, verified_at=verified_at)
        require(matches(seen), "unavailable")
        self.observed = seen
