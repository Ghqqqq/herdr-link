"""Event-driven snapshots and independently refreshed, cached enrichments."""
import asyncio
import json
import re
import secrets
import time

import arbiter
import herdr
import engine
import prompts
import usage
from actions import Action, turn
from crews import activity
from wire import AGENTS, Reject, now, require


def binding(p):
    return (herdr.identity(p), p["agent_status"], p["launch_pending"])


def command_binding(p):
    return herdr.identity(p), p.get("agent_name"), p.get("completion_seq")


def same_command(sent, now):
    # Herdr leaves the number out while a page counts as blocked.
    return sent[:2] == now[:2] and now[2] in (None, sent[2])


class Inbox:
    def __init__(self, worker):
        self.worker = worker
        self.panes = {}
        self.resolved = {}
        self.usage = []
        self.process_cache = {}
        self.prompts = {}
        self.parsed = {}
        self.dialogs = set()
        self.previews = {}
        self.commands = {}
        self.menus = {}
        self.turned = set()
        self.newborn = {}  # assistants that started under our eyes, with the time they are busy since
        self.pages = {}
        self.footers = {}
        self.old_notices = {}
        self.appearances = {}
        self.folded = {}
        self.versions = {}
        self.states = {}
        self.last = None
        self.sent = 0
        self.rev = 0
        self.live = asyncio.Event()
        self.changed = asyncio.Event()
        self.resync = asyncio.Event()
        self.check_screens = asyncio.Event()
        self.due = {}
        self.unread = set()
        self.first_timer = None
        self.connected = asyncio.Event()
        self.restart = asyncio.Event()
        self.scanning = asyncio.Event()
        self.account_refresh = asyncio.Event()
        self.stream = None
        self.stale_timer = None
        self.need_current = True

    @property
    def online(self):
        return self.live.is_set()

    def invalidate(self, tid, *, keep_dialog=False):
        self.folded.pop(tid, None)
        self.appearances.pop(tid, None)
        self.parsed.pop(tid, None)
        self.versions[tid] = object()
        if not keep_dialog:
            self.commands.pop(tid, None)
            self.menus.pop(tid, None)
            self.pages.pop(tid, None)
            self.previews.pop(tid, None)
        if not keep_dialog and tid in self.dialogs:
            self.dialogs.discard(tid)
            self.changed.set()
        if self.prompts.pop(tid, None):
            self.changed.set()

    def connect(self):
        self.connected.set()
        self.restart.set()
        self.resync.set()
        self.need_current = True
        self.stale_timer = self.worker.loop.call_later(1, self.stale)

    def stale(self):
        self.stale_timer = None
        self.need_current = True
        self.worker.drop_views()
        self.publish(force=True, stale=True)

    def pause_screens(self):
        self.live.clear()
        self.folded.clear()
        self.due.clear()
        if self.first_timer:
            self.first_timer.cancel()
            self.first_timer = None
        # Retain the last observations, never a read begun before the loss.
        self.versions = {tid: object() for tid in self.panes}

    def offline(self):
        if not self.online:
            return  # retries never extend the one-second grace period
        self.pause_screens()
        self.stale_timer = self.worker.loop.call_later(1, self.stale)

    def disconnect(self):
        if self.stale_timer:
            self.stale_timer.cancel()
            self.stale_timer = None
        self.pause_screens()
        self.connected.clear()
        self.restart.set()
        self.resync.set()
        if self.stream:
            self.stream.close()

    def request_screen(self, tid):
        if self.panes.get(tid, {}).get("kind") != "shell" and tid in self.due:
            # Repeated status events must not jump ahead of older requests.
            self.due[tid] = min(self.due[tid], time.monotonic())
        self.check_screens.set()

    def verify(self, data, p):
        tid = data["id"]
        request = self.prompts.get(tid)
        current = self.panes.get(tid)
        require(self.online and current and herdr.identity(current) == herdr.identity(p) and request and
                current["agent_name"] == p["agent_name"] and request["id"] == data["prompt"] and request["fp"] == data["fp"], "prompt_changed")

    def command(self, p, text):
        """Only a submitted slash command proves who opened the next page.
        A key typed outside this worker, or a first look after a restart,
        has no such provenance and must not silence a request."""
        tid = p["terminal_id"]
        self.commands.pop(tid, None)
        self.turned.discard(tid)
        if self.menus.pop(tid, None):
            self.pages.pop(tid, None)
            self.changed.set()
        state = herdr.state(p)
        if state in ("working", "done", "idle") and re.fullmatch(r"/[\w:-]+(?: .*)?", text):
            self.commands[tid] = command_binding(p), state, text, time.monotonic()
            self.versions[tid] = object()  # discard any pre-Enter read
            self.request_screen(tid)

    def command_active(self, p):
        tid = p["terminal_id"]
        command = self.commands.get(tid)
        during = p["kind"] == "claude" and turn(p) and command and command[1] == "working"
        if (not during and p["agent_status"] not in ("idle", "done", "blocked")) or p.get("launch_pending"):
            return False
        shown = self.panes.get(tid)
        # Only the wait for the first panel expires. Loading and scrolling
        # can change an open page long after its command was submitted.
        return bool(command and same_command(command[0], command_binding(p))
                    and (not shown or same_command(command[0], command_binding(shown)))
                    and (tid in self.menus or time.monotonic() - command[3] <= 8))

    def starting(self, tid):
        """A command that has just been sent and hasn't opened anything yet.
        Claude counts some as a short turn of their own."""
        command = self.commands.get(tid)
        return bool(command and tid not in self.menus and time.monotonic() - command[3] < 3)

    def page_token(self, tid, stamp, navigation):
        # The appearance is shared with passive observers. Only this
        # worker knows which command opened it.
        command = self.commands.get(tid)
        if command and navigation and not stamp[2] and tid in self.menus:
            return arbiter.digest((stamp[0], command[2], navigation))[:32]

    def observe(self, p, parsed, pending, stamp, view=None):
        if not self.online:
            return
        tid = p["terminal_id"]
        if view:
            self.screen_engine(p, view)
        command = self.commands.get(tid)
        navigation = None
        if command:
            _, state, text, at = command
            during = (p["kind"] == "claude" and state == "working" and turn(p)
                      and view and prompts.claude_modal(view))
            if p["agent_status"] == "working" and not during and self.starting(tid):
                self.turned.add(tid)
                self.due[tid] = time.monotonic() + .2
            elif self.command_active(p) and (p["agent_status"] != "working" or during):
                # After a turn, however short, a list can be the assistant's
                # question. A page only ever takes Esc.
                if not (parsed and tid in self.turned):
                    navigation = prompts.navigation(p["kind"], parsed, view, command=True)
                if navigation:
                    pending = True
                    if tid not in self.menus:
                        self.menus[tid] = state
                        self.changed.set()
                elif parsed or tid in self.menus:
                    self.commands.pop(tid, None)
                elif time.monotonic() - at < 2 and not pending and view and (
                        prompts.command_redraw(p["kind"], view) or prompts.draft(p["kind"], view) is None):
                    # Between Return and the page stand half-painted frames,
                    # some without an editor.
                    self.due[tid] = time.monotonic() + .12
                elif (pending or (view and view.text.strip())) and not (
                        view and prompts.command_echo(p["kind"], view, text)):
                    self.commands.pop(tid, None)
            else:
                self.commands.pop(tid, None)
            if not navigation and self.menus.pop(tid, None):
                self.changed.set()
        token = None if parsed else self.page_token(tid, stamp, navigation)
        page = (token, navigation) if token else None
        if self.pages.get(tid) != page:
            if page:
                self.pages[tid] = page
            else:
                self.pages.pop(tid, None)
            self.changed.set()
        preview = None
        if view and (pending or herdr.state(p) == "needs_you") and (
                not parsed or stamp[2] or getattr(parsed, "preview", False)):
            preview = herdr.screen_lines(view)
        if self.previews.get(tid) != preview:
            if preview is None:
                self.previews.pop(tid, None)
            else:
                self.previews[tid] = preview
            self.changed.set()
        if pending != (tid in self.dialogs):
            if pending:
                self.dialogs.add(tid)
            else:
                self.dialogs.discard(tid)
            # Timestamp the observation, not the next rate-limited publish.
            self.track(tid, self.state(p))
            self.changed.set()
        fp = parsed.prompt["fp"] if parsed else None
        previous = self.prompts.get(tid)
        if not parsed or stamp[2]:
            if previous:
                self.invalidate(tid, keep_dialog=pending)
            return
        same = previous and previous["fp"] == fp and self.appearances.get(tid) == stamp
        ident = previous["id"] if same else secrets.token_urlsafe(16)
        self.appearances[tid] = stamp
        self.parsed[tid] = parsed
        prompt = dict(parsed.prompt, id=ident, assurance="checked")
        if prompt != previous:
            self.prompts[tid] = prompt
            self.changed.set()

    def engine_evidence(self, p):
        tid = p["terminal_id"]
        card = self.worker.feeds.summary(p) if self.worker else {}
        recorded, source = card.get("engine"), card.get("_engine_source")
        seen, baseline, held = self.footers.get(tid, ({}, None, None))
        if held is not None:
            # A running Claude turn continues to log its original settings,
            # including its last rows after Herdr reports completion.
            start, next_turn, verified_at = held
            if source and source != start and source.command:
                # Reading a previously unseen offset is not a clock. A
                # delayed local command can predate our verified save.
                at = getattr(source, "at", None)
                if verified_at and (not at or at <= verified_at):
                    return seen, recorded, source
                if "model" in source.command and source.command["model"] != seen.get("model"):
                    seen = {}
                seen = {**seen, **source.command}
                self.footers[tid] = seen, recorded, (source, False, at or verified_at)
            elif source and source != start and (next_turn or (
                    start and source.turn and start.turn and source.turn != start.turn)):
                self.footers.pop(tid, None)
                seen = {}
            elif source and not start:
                self.footers[tid] = seen, recorded, (source, False, verified_at)
        elif baseline != recorded:
            seen = {}
        return seen, recorded, source

    def screen_engine(self, p, view):
        value = engine.screen(p["kind"], view)
        tid = p["terminal_id"]
        if tid in self.old_notices:
            # A verified mark or newer command can precede the matching
            # notice by several seconds. A covered screen says nothing.
            if value and any(engine.meets(old, value) for old in self.old_notices[tid]):
                return {}
            if value or (view and prompts.composer("claude", view) == ""):
                self.old_notices.pop(tid)
        self.note_engine(p, value)
        return value

    def note_engine(self, p, value, *, verified_at=None):
        tid = p["terminal_id"]
        if not value:
            return
        old, recorded, source = self.engine_evidence(p)
        if "model" not in value or old.get("model") == value["model"]:
            value = {**old, **value}
        held = None
        if p["kind"] == "claude":
            previous = self.footers.get(tid, (None, None, None))[2]
            if verified_at:
                held = source, False, verified_at
            elif old and old == value and previous:
                held = previous  # a lingering notice can outlast the turn
            elif turn(p):
                held = source, False, previous[2] if previous else None
        if (value, recorded, held) != self.footers.get(tid):
            self.footers[tid] = value, recorded, held
            self.changed.set()

    def engine(self, p):
        tid = p["terminal_id"]
        seen, recorded, _ = self.engine_evidence(p)
        # An overlay can temporarily hide the footer. A later record
        # supersedes that observation, even without a new visible footer.
        current = recorded or {}
        if seen.get("model", current.get("model")) != current.get("model"):
            current = {}
        data = {**current, **seen}
        waiting = self.worker.engines.waiting.get(tid)
        if waiting and waiting.matches(p):
            data["next"] = engine.choice(waiting.data)
        return data

    def state(self, p):
        tid = p["terminal_id"]
        if tid in self.dialogs:
            return self.menus.get(tid, "needs_you")
        if self.process_cache.get(tid, (0, False))[1]:
            return "stopped"
        state = herdr.state(p)
        if state == "needs_you" and tid in self.unread:
            # A status event alone doesn't tell us whether to offer buttons.
            return self.states.get(tid, ("working",))[0]
        return state

    def track(self, tid, state):
        if self.states.get(tid, (None,))[0] != state:
            self.states[tid] = (state, now())

    def card(self, tid, p):
        state = self.state(p)
        followup = p["kind"] == "codex" and getattr(self.parsed.get(tid), "question", False)
        turn = "working" if state == "working" or (followup and herdr.state(p) == "working") else "idle"
        counts = self.worker.crews.counts(p)
        running = activity(counts) if counts and state in ("idle", "done") else None
        if running:
            state = "working"
        self.track(tid, state)
        card = dict(id=tid, agent=p["kind"], key=p.get("provisional") or herdr.recipient(p),
                    **herdr.project_labels(p),
                    state=state, stateAt=self.states[tid][1], feed="none")
        card.update(self.worker.feeds.summary(p))
        card.pop("_engine_source", None)
        if p["kind"] != "shell":
            card["turn"] = turn
            if value := self.engine(p):
                card["engine"] = value
            if p.get("previous_key"):
                card["was"] = p["previous_key"]
        if counts:
            card["crew"] = counts
        if running:
            card["activity"] = running
        title = p["user_title"] or card.get("title") or AGENTS[p["kind"]]
        card["title"] = herdr.display(title)[:96]
        if self.online:
            if tid in self.menus:
                card["menu"] = True
            if tid in self.prompts:
                card["prompt"] = self.prompts[tid]
            if tid in self.previews and (state == "needs_you" or tid in self.menus):
                card["screen"] = self.previews[tid]
                if tid in self.menus and tid in self.pages:
                    card["page"] = self.pages[tid][0]
        return card

    def first_inbox(self):
        if self.first_timer:
            self.first_timer.cancel()
            self.first_timer = None
        if self.need_current:
            self.need_current = False
            self.publish(force=True)
        else:
            self.changed.set()  # a short outage may have changed nothing

    def publish(self, force=False, stale=False):
        if self.worker.conn is None or self.first_timer or (not self.online and not stale):
            return
        sessions = [self.card(tid, p) for tid, p in self.panes.items()]
        # Confirmation can span several publishes. Coalesce just the
        # answered card behind its result, without delaying observations,
        # invalidation, other sessions or a change of recipient.
        if self.last and not force:
            answering = {(op.tid, op.data["prompt"]) for op in self.worker.acting
                         if op.answering_question and op.serial == self.worker.serial}
            if answering:
                held = {c["id"]: c for c in self.last["sessions"]
                        if (c["id"], c.get("prompt", {}).get("id")) in answering}
                for i, card in enumerate(sessions):
                    old = held.get(card["id"])
                    if old and old["key"] == card["key"] and old["agent"] == card["agent"]:
                        sessions[i] = old
        obj = dict(type="inbox", sessions=sessions, usage=self.usage, **self.worker.route)
        if stale:
            obj["stale"] = True
        if obj != self.last:
            self.last = obj
            self.rev += 1
        elif not force:
            return
        self.worker.send(dict(obj, rev=self.rev))
        self.sent = time.monotonic()

    async def publisher(self):
        while True:
            await self.changed.wait()
            await asyncio.sleep(max(0, self.sent + .25 - time.monotonic()))
            if time.monotonic() < self.sent + .25:  # reconnect during the delay
                continue
            self.changed.clear()
            self.publish()

    def apply(self, panes, hints):
        self.unread.intersection_update(panes)
        for tid, new in panes.items():
            # A page before the first conversation (the trust of a folder or a hook) counts as done
            # once it is answered, after a second of work for the start itself. Nothing has been said
            # yet, so it isn't. Codex names its conversation with the first message. A long turn
            # without a name means that nobody tells us names here.
            old = self.panes.get(tid)
            busy = new["agent_status"] == "working"
            if (new["kind"] != "shell" and not herdr.session_ref(new)
                    and (tid in self.newborn or new["launch_pending"] or old and old["kind"] == "shell" and not busy)):
                since = self.newborn.get(tid) if busy else None
                self.newborn[tid] = since or (time.monotonic() if busy else None)
                if not since or time.monotonic() - since < 20:
                    new["newborn"] = True
                    continue
            self.newborn.pop(tid, None)
        for tid in self.newborn.keys() - panes.keys():
            del self.newborn[tid]
        for tid, old in self.panes.items():
            new = panes.get(tid)
            # Only a completion observed for this session starts the record
            # grace period. A pre-existing completion on first sight doesn't.
            if new and herdr.identity(old) == herdr.identity(new):
                # A turn may begin and end between two screen reads.
                started = new["agent_status"] == "working" and (
                    old["agent_status"] != "working" or new["sequence"] != old["sequence"])
                completed = ((new["completion_seq"] is not None and new["completion_seq"] != old["completion_seq"])
                             or (new["agent_status"] == "done" and old["agent_status"] != "done")
                             or (new["agent_status"] == "idle" and old["agent_status"] == "working"))
                if started and (completed or old["agent_status"] in ("idle", "done")) and tid in self.footers:
                    # Some Claude records omit turnId. Wait for a new engine
                    # row, not just a status transition or a question closing.
                    seen, recorded, held = self.footers[tid]
                    if held is not None:
                        source = self.worker.feeds.summary(new).get("_engine_source")
                        self.footers[tid] = seen, recorded, (source, True, held[2])
                command = self.commands.get(tid)
                counted = command and not same_command(command[0], command_binding(new))
                if (started or counted) and self.starting(tid):
                    self.turned.add(tid)
                    self.commands[tid] = command_binding(new), *command[1:]
                elif started or counted:
                    self.commands.pop(tid, None)
                    self.menus.pop(tid, None)
                    self.pages.pop(tid, None)
                if "finished_at" in old:
                    new["finished_at"] = old["finished_at"]
                elif completed and tid not in self.newborn:
                    new["finished_at"] = time.monotonic()
            if not new or herdr.identity(old) != herdr.identity(new) or old["agent_name"] != new["agent_name"]:
                self.invalidate(tid)
                self.footers.pop(tid, None)
                self.old_notices.pop(tid, None)
                self.states.pop(tid, None)
                self.worker.feeds.replaced(tid)
            if not new or binding(old) != binding(new):
                self.process_cache.pop(tid, None)
            if not new:
                self.resolved.pop(tid, None)
                self.due.pop(tid, None)
                self.versions.pop(tid, None)
        fresh = not self.online
        for tid, p in panes.items():
            old = self.panes.get(tid)
            # Some snapshots omit sequence numbers. An observed exit and
            # restart still fences an Esc queued during the previous turn.
            if p["agent_status"] == "working":
                if (old and binding(old) == binding(p)
                        and all(old[k] == p[k] for k in ("agent_name", "sequence", "completion_seq"))):
                    p["run"], p["run_at"] = old["run"], old["run_at"]
                else:
                    p["run"], p["run_at"] = time.monotonic_ns(), now()
                    self.states.pop(tid, None)
            if p["kind"] == "shell":
                self.due.pop(tid, None)
                self.unread.discard(tid)
                continue
            same = old and all(old.get(k) == p.get(k) for k in ("pane_id", "kind", "agent_name"))
            same_session = same and herdr.identity(old) == herdr.identity(p)
            if not p["agent_session"]:
                p["provisional"] = (same and old.get("provisional")) or secrets.token_urlsafe(24)
            elif same and old.get("provisional"):
                p["previous_key"] = old["provisional"]
            elif same_session and old.get("previous_key"):
                p["previous_key"] = old["previous_key"]
            # A status event can be the only hint of a prompt while idle.
            # A busy agent routinely sends identical status events.
            if (fresh or not same_session
                    or (herdr.state(p) == "needs_you" and herdr.state(old) != "needs_you")):
                self.unread.add(tid)
                self.versions[tid] = object()
                self.request_screen(tid)
            elif binding(old) != binding(p) or (p["pane_id"] in hints and p["agent_status"] != "working"):
                self.request_screen(tid)
        changed = fresh or panes != self.panes
        if changed:
            self.panes = panes
        self.live.set()
        if fresh:
            if self.stale_timer:
                self.stale_timer.cancel()
                self.stale_timer = None
            # Keep the known state until the new process scan completes.
            self.process_cache = {tid: (-10, stopped) for tid, (_, stopped) in self.process_cache.items()}
            self.scanning.set()
            self.account_refresh.set()
            self.worker.feeds.background_wake.set()
            if self.need_current:
                # A stalled read can reuse the last observation for the
                # same identity, but never an id from a previous connection.
                for tid, prompt in self.prompts.items():
                    self.prompts[tid] = dict(prompt, id=secrets.token_urlsafe(16))
            self.first_timer = self.worker.loop.call_later(.4, self.first_inbox)
        if self.first_timer and not self.unread:
            self.first_inbox()
        if not changed:
            return
        self.changed.set()
        self.worker.feeds.refresh.set()
        self.worker.crews.refresh.set()

    async def events(self, stream, hints):
        # This task drains the subscription even during a slow snapshot.
        # resync is a single waiting bit, never a queue of snapshot jobs.
        try:
            while line := await stream.readline():
                event = json.loads(line)
                if not isinstance(event, dict) or "error" in event or b"events_lost" in line:
                    break
                if event.get("event") in ("pane.agent_status_changed", "pane_agent_status_changed"):
                    hints.add((event.get("data") or {}).get("pane_id"))
                self.resync.set()
        finally:
            if self.stream and not self.stream.is_closing():
                self.offline()
            self.resync.set()

    async def watch(self):
        delay = .1
        ids = set()
        pending = None
        while True:
            await self.connected.wait()
            serial = self.worker.serial
            self.restart.clear()
            reader = None
            failed = False
            try:
                stream, self.stream = await herdr.subscribe(ids)
                hints = set()
                reader = asyncio.create_task(self.events(stream, hints))
                # The discovery snapshot is already usable once the new
                # filters are installed. Reconcile without making the client
                # wait through a second potentially slow snapshot.
                if pending and pending[0] == serial == self.worker.serial:
                    self.apply(*pending[1:])
                    delay = .1
                pending = None
                while self.worker.serial == serial:
                    self.resync.clear()
                    current = hints.copy()
                    hints.clear()
                    # A slow first reply can still recover a stale inbox.
                    # The shorter timeout for action checks is independent.
                    panes = await self.worker.io(herdr.snapshot, timeout=5)
                    if reader.done() or self.worker.serial != serial:
                        break
                    new_ids = {p["pane_id"] for p in panes.values()}
                    if ids != new_ids:
                        ids = new_ids
                        pending = serial, panes, current
                        break
                    self.apply(panes, current)
                    delay = .1
                    try:
                        # A daemon-side /resume or rename need not change
                        # agent_status. Revisit a throttled title when due.
                        wait = 8
                        for p in panes.values():
                            if p.get("codex_watch"):
                                wait = min(wait, 2)
                            if "codex_retry" in p:
                                wait = min(wait, max(0, p["codex_retry"] - time.monotonic()))
                        await asyncio.wait_for(self.resync.wait(), wait)
                    except TimeoutError:
                        pass
                    if reader.done():
                        break
                    await asyncio.sleep(.008)
                failed = reader.done()
            except Exception:
                failed = True
            finally:
                if self.stream:
                    self.stream.close()
                    self.stream = None
                if reader:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
            if failed and self.worker.serial == serial:
                pending = None
                # One pane that is gone refuses the whole subscription. Ask
                # again without any, the next snapshot tells which ones exist.
                ids = set()
                self.offline()
                try:
                    await asyncio.wait_for(self.restart.wait(), delay)
                except TimeoutError:
                    delay = min(5, delay * 2)

    async def hold_question(self, p, parsed, stamp):
        # Use the normal pane samples for the three quiet seconds. No
        # terminal lock, extra polls or sleeping tasks during that time.
        tid = p["terminal_id"]
        frame = getattr(parsed, "queue_frame", "")
        if (not frame or stamp[2] or not turn(p) or not self.worker.phone
                or self.worker.writing(tid) or (p.get("scroll") or {}).get("offset_from_bottom")):
            self.folded.pop(tid, None)
            return
        sample = p["run"], stamp, frame
        previous, since = self.folded.get(tid, (None, 0))
        now = time.monotonic()
        if sample != previous:
            self.folded[tid] = sample, now
        elif now - since >= 3:
            self.folded[tid] = sample, float("inf")
            try:
                await Action.open_queue(self.worker, p, parsed, stamp)
            except Exception:
                pass  # No retry or phone response. Keep observing the real screen.
            self.request_screen(tid)
        else:
            self.due[tid] = min(self.due[tid], since + 3)

    async def check(self, p, version):
        tid = p["terminal_id"]
        try:
            parsed, pending, stamp, view = await self.worker.io(
                herdr.inspect_dialog, p, background=True, command=self.command_active(p))
        except Exception as exc:
            if not self.online or version != self.versions.get(tid):
                return
            if isinstance(exc, Reject) and str(exc) == "busy":
                self.due[tid] = time.monotonic() + .1
            elif tid not in self.unread:
                self.invalidate(tid, keep_dialog=True)
            return
        current = self.panes.get(tid)
        if (self.online and current and herdr.identity(current) == herdr.identity(p)
                and version == self.versions.get(tid)):
            if tid in self.unread:
                self.unread.remove(tid)
                self.changed.set()
            self.observe(current, parsed, pending, stamp, view)
            if self.first_timer and not self.unread:
                self.first_inbox()
            self.worker.feeds.live_view(current, view)
            await self.hold_question(current, parsed, stamp)

    async def screens(self):
        running = set()

        async def read(tid, p, version):
            try:
                await self.check(p, version)
            finally:
                running.remove(tid)
                self.check_screens.set()

        # One job per pane. The Herdr pool bounds concurrency, and a slow
        # pane never prevents another pane's next observation.
        async with asyncio.TaskGroup() as tasks:
            while True:
                self.check_screens.clear()
                now = time.monotonic()
                panes = [p for tid, p in self.panes.items() if self.online and tid not in running
                         and p["kind"] != "shell" and self.due.get(tid, 0) <= now]
                panes.sort(key=lambda p: (self.due.get(p["terminal_id"], 0), p["agent_status"] != "blocked"))
                for p in panes:
                    tid = p["terminal_id"]
                    running.add(tid)
                    self.due[tid] = now + .85
                    tasks.create_task(read(tid, p, self.versions[tid]))
                next_read = min((t for tid, t in self.due.items() if tid not in running), default=now + .85)
                try:
                    await asyncio.wait_for(self.check_screens.wait(), max(.001, next_read - now))
                except TimeoutError:
                    pass

    async def scan(self, p):
        tid = p["terminal_id"]
        serial = self.worker.serial

        def inspect():
            if self.online and self.worker.serial == serial:
                return herdr.stopped(p)

        try:
            stopped = await self.worker.slow(inspect)
        except Exception:
            stopped = False
        current = self.panes.get(tid)
        if self.online and self.worker.serial == serial and current and binding(current) == binding(p):
            self.process_cache[tid] = (time.monotonic(), stopped)
            self.changed.set()

    async def scans(self):
        while True:
            self.scanning.clear()
            if self.online:
                scans = [self.scan(p) for tid, p in self.panes.items() if p["kind"] != "shell"
                         and time.monotonic() - self.process_cache.get(tid, (-10,))[0] >= 5]
                await asyncio.gather(*scans)
            try:
                await asyncio.wait_for(self.scanning.wait(), .3)
            except TimeoutError:
                pass

    async def accounts(self):
        while True:
            self.account_refresh.clear()
            if not self.online:
                await self.account_refresh.wait()
                continue
            try:
                rows = await self.worker.slow(usage.rows)
                if rows != self.usage:
                    self.usage = rows
                    self.changed.set()
            except Exception:
                pass
            try:
                await asyncio.wait_for(self.account_refresh.wait(), 5)
            except TimeoutError:
                pass

