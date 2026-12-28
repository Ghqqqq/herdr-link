"""Engine catalog reads and guarded changes under the normal action reservation."""
import asyncio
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
from wire import Reject, require, terminal_id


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
        # Registered at dispatch, before either reservation or a cold list
        # read. No terminal lock while a turn (or a question) is in progress.
        while change := next((op for op in self.changes if op.tid == action.tid), None):
            self.worker.acting.discard(action)
            await change.finished.wait()
            action.check_time()
        self.worker.acting.add(action)


class Change(Action):
    def __init__(self, worker, data):
        super().__init__(worker, data)
        self.agent = data["agent"]
        self.wanted = engine.choice(data)
        self.finished = asyncio.Event()
        self.engines = worker.engines
        self.engines.changes.add(self)
        self.picker = False
        self.claim = None

    def matches(self, p):
        return (p["kind"] == self.agent and self.data["key"] in
                (p.get("provisional"), p.get("previous_key"), herdr.recipient(p)))

    async def execute(self, full=False):
        try:
            return await super().execute(full)
        finally:
            self.engines.changes.discard(self)
            if self.engines.waiting.get(self.tid) is self:
                del self.engines.waiting[self.tid]
            self.inbox.changed.set()
            self.finished.set()

    async def perform(self, activity):
        models = await self.engines.models(self.agent)
        # A shared lease survives a phone disconnect, but not a worker
        # crash. Only its random ticket is shared, never a draft or a key.
        lease = activity.enter_context(await self.worker.io(arbiter.open_file, self.tid, ".engine"))
        ticket = None
        while True:
            if ticket:
                await asyncio.sleep(.35)
                require(os.pread(lease.fileno(), 16, 0) == ticket, "replaced")
                pane = self.inbox.panes.get(self.tid)
                if self.inbox.online and pane and self.matches(pane) and (
                        turn(pane) or pane["agent_status"] == "blocked"):
                    continue  # no lock or RPC while waiting for the turn or an answer
            async with arbiter.active(self.worker, self.tid), arbiter.hold(self.worker, self.tid):
                self.connected()
                p = await self.worker.io(herdr.resolve, self.tid)
                self.check_recipient(p)
                require(not p["launch_pending"], "busy")
                require(self.inbox.state(p) != "stopped", "not_running")
                if ticket:
                    require(os.pread(lease.fileno(), 16, 0) == ticket, "replaced")
                    self.check_target(self.initial, p)
                else:
                    self.initial = p
                    self.group = await self.worker.io(herdr.foreground, p)
                    arbiter.lock(lease, fcntl.LOCK_SH)
                engine.validate(models, self.data)
                _, pending, _, view = await self.worker.io(herdr.inspect_dialog, p)
                self.last_view = view
                seen = engine.screen(self.agent, view)
                self.inbox.note_engine(p, seen)
                current = self.inbox.engine(p)
                current.pop("next", None)
                engine.validate(models, self.data, current)
                if not ticket:
                    require(not pending and p["agent_status"] != "blocked", "prompt_pending")
                    lease.truncate(0)  # supersede a peer, also on a no-op
                    self.engines.waiting.pop(self.tid, None)
                if not pending and p["agent_status"] != "blocked":
                    if engine.meets(seen, self.wanted):
                        self.observed = current
                        return
                    if not turn(p):
                        self.worker.acting.add(self)
                        await self.apply(p, models)
                        return
                if not ticket:
                    ticket = secrets.token_bytes(16)
                    require(os.pwrite(lease.fileno(), ticket, 0) == 16, "unavailable")
                    self.engines.waiting[self.tid] = self
                    self.observed = dict(current, next=self.wanted)
                    self.worker.send(await self.finish("queued"))
                    self.inbox.changed.set()
                    self.worker.acting.discard(self)

    def read(self, initial, switch=None, *, observing=False):
        p = herdr.resolve(self.tid)
        self.check_target(initial, p)
        # A session-only commit can briefly look like a turn. Evidence
        # reads need no idle editor. Every key still has its own guard.
        require(observing or not turn(p), "busy")
        parsed, pending, stamp, view = herdr.inspect_dialog(p)
        self.last_view = view
        require(herdr.foreground(p) == self.group, "changed")
        if parsed and parsed.prompt["kind"] != "menu":
            require(switch and parsed.switch_model == switch and parsed.state.focus == "1", "prompt_pending")
        return p, parsed, stamp, view, pending

    async def changed(self, p, previous=None, *, editor=False, switch=None):
        unreadable = None
        async with asyncio.timeout(2):
            while True:
                await asyncio.sleep(.05)
                frame = await self.worker.io(self.read, p, switch, observing=editor)
                current, menu, stamp, view, pending = frame
                if menu and not stamp[2] and (not previous or menu.prompt["fp"] != previous.prompt["fp"]):
                    if turn(current):
                        continue  # no next key until the question is ready
                    return frame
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

    async def command(self, p, text):
        await self.guarded_write(p, "pane.send_text", text=paste(text))
        await asyncio.sleep(.3)

        def held(current, view):
            require(prompts.holds(self.agent, view, text), "draft")

        self.check_editor = held
        previous, self.issued = self.issued, False
        try:
            await self.guarded_write(p, "pane.send_keys", keys=["enter"])
        finally:
            self.picker = self.issued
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
        self.picker = False
        depth = 4
        async with asyncio.timeout(2):
            while True:
                _, menu, stamp, view, pending = frame or await self.worker.io(self.read, p)
                frame = None
                if not pending and prompts.composer(self.agent, view) == "":
                    return
                panel = prompts.model_panel(self.agent, view)
                # Only back outwards. A repaint or a new highlight on
                # the same level never authorizes a second Esc.
                if panel and panel[2] < depth:
                    await self.guarded_write(p, "pane.send_keys", keys=["esc"], commits=False,
                                             dismiss=(stamp, panel))
                    depth = panel[2]
                elif not panel and menu:
                    raise Reject("prompt_changed")
                await asyncio.sleep(.05)

    async def apply(self, p, models):
        self.before = self.worker.feeds.summary(p).get("engine")
        try:
            async with asyncio.timeout(10):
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
                        await self.key(frame, prompts.Step(text="s"))
                        if "model" in self.data:
                            switch = item["label"]
                    else:
                        require("enter Select  esc Go Back" in frame[3].text, "engine")
                        await self.key(frame, menu.actions[menu.state.focus][-1])
                    final = await self.changed(p, menu, editor=True, switch=switch)
                    if final[1] and final[1].switch_model:
                        # Only the immediate result of our session-only key.
                        await self.key(final, final[1].actions["1"][0])
                        # The claimed question may linger until repaint.
                        final = await self.changed(p, final[1], editor=True, switch=switch)
                require(not final[1], "prompt_changed")
                await self.confirm_change(p, final[3], model)
        except Exception:
            if self.picker:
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

        seen = engine.screen(self.agent, view)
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
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                await asyncio.sleep(.08)
                current, menu, _, view, pending = await self.worker.io(self.read, p, observing=True)
                require(not pending and not menu, "prompt_pending")
                seen = engine.screen(self.agent, view)
                if matches(seen):
                    break
                recorded = feeds.summary(p).get("engine")
                if recorded and recorded != self.before and matches(recorded):
                    self.observed = recorded
                    return
        if (self.agent == "claude" and seen.get("model") == model
                and "effort" in self.wanted and "effort" not in seen
                and current["agent_status"] in ("idle", "done") and prompts.composer(self.agent, view) == ""):
            # Claude's "Set model" notice often omits the effort. Reopen
            # only after seeing the empty editor, and verify the saved mark.
            frame = await self.open(p)
            menu = frame[1]
            marked = [o for o in menu.prompt["options"] if o["current"]]
            require(len(marked) == 1 and marked[0]["id"] == menu.state.focus, "unavailable")
            alias = self.model_id(marked[0])
            require(alias in engine.CLAUDE, "unavailable")
            seen = engine.value(alias, engine.CLAUDE[alias][0], engine.slider(self.agent, frame[3]))
            await self.dismiss(p, frame)
        require(matches(seen), "unavailable")
        self.observed = seen
        self.inbox.note_engine(p, seen)
