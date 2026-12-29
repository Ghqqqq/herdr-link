"""Event-driven snapshots and independently refreshed, cached enrichments."""
import asyncio
from contextlib import nullcontext
from dataclasses import dataclass
import json
import re
import secrets
import threading
import time

import arbiter
import codex_sessions
import herdr
import engine
import prompts
import usage
import usage_live
from actions import Action, turn
from crews import activity
from wire import AGENTS, Reject, now, require


def binding(p):
    return (herdr.identity(p), p["agent_status"], p["launch_pending"])


def same_occupant(old, p):
    title = old.get("codex_pending") or old.get("binding_title")
    if title and p.get("agent_session"):
        if codex_sessions.observed_title(p) != title:
            return False
    elif title != p.get("codex_pending") or (title and old.get("argv_group") != p.get("argv_group")):
        return False
    if old.get("provisional") and "argv_group" in old and p.get("agent_session"):
        group = old["argv_group"]
        if not group or p.get("argv_group", p.get("binding_group")) != group:
            return False
    return (all(old.get(k) == p.get(k) for k in ("pane_id", "kind", "agent_name"))
            and (not old.get("argv_group") or "argv_group" not in p or p["argv_group"] == old["argv_group"]))


def command_binding(p):
    return herdr.identity(p), p.get("agent_name"), p.get("completion_seq")


def same_command(sent, now):
    # Herdr leaves the number out while a page counts as blocked.
    return sent[:2] == now[:2] and now[2] in (None, sent[2])


@dataclass
class Menu:
    state: str
    navigation: str | tuple
    appearance: str
    cut: bool = False

    def matches(self, stamp, navigation):
        return not self.cut and self.appearance == stamp[0] and self.navigation == navigation


@dataclass
class Launch:
    owner: tuple
    deadline: float
    group: int | None = None
    pending: bool = True


class Inbox:
    def __init__(self, worker):
        self.worker = worker
        self.panes = {}
        self.resolved = {}
        self.launches = {}
        self.binding_lock = threading.Lock()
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
        self.unread = {}
        self.first_timer = None
        self.connected = asyncio.Event()
        self.restart = asyncio.Event()
        self.scanning = asyncio.Event()
        self.account_refresh = asyncio.Event()
        self.usage_schedule = usage_live.Schedule()
        self.usage_jobs = {}
        self.usage_lock = asyncio.Lock()
        self.usage_requested = False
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
        if self.worker.phone:
            self.account_refresh.set()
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
        self.usage_schedule = usage_live.Schedule()
        self.usage_requested = False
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
                same_occupant(current, p) and request["id"] == data["prompt"] and request["fp"] == data["fp"], "prompt_changed")

    def first_binding(self, p, key):
        # Under binding_lock. An action may see the first id before apply.
        tid = p["terminal_id"]
        token, bound = self.resolved.get(tid, (None, None))
        if not key or token != key:
            return False
        if not p["agent_session"]:
            return bound is None
        current = herdr.recipient(p)
        if bound is None:
            self.resolved[tid] = key, current
        return bound is None or bound == current

    def submission_key(self, p):
        # A first message can name its own conversation before the editor
        # clears. Only a verified first binding keeps the provisional key.
        key = herdr.recipient(p)
        token, bound = self.resolved.get(p["terminal_id"], (None, None))
        return token if token and bound == (key if p["agent_session"] else None) else key

    def begin_launch(self, tid, pane, kind, name, deadline):
        self.launches[tid] = Launch((pane, kind, name), deadline)

    def end_launch(self, tid, agent):
        # The first id may already have arrived. Don't publish its old
        # key until the start reply agrees with the observed foreground.
        with self.binding_lock:
            launch = self.launches.get(tid)
            if not launch:
                return
            p = self.panes.get(tid, {})
            group = (agent or {}).get("foreground_process_group_id")
            session = (agent or {}).get("agent_session")
            observed = launch.group or p.get("binding_group") or p.get("argv_group")
            if agent is None or (group and observed and group != observed) or (
                    session and p.get("agent_session") and session != p["agent_session"]):
                self.launches.pop(tid)
                if p.get("agent_name") == launch.owner[2] and p.pop("previous_key", None):
                    p.pop("binding_group", None)
                    p.pop("binding_title", None)
                    self.resolved.pop(tid, None)
            elif p.get("agent_session"):
                self.launches.pop(tid)
                self.changed.set()
            else:
                launch.pending = False
                launch.group = group or launch.group

    def launch_binding(self, old, p):
        # A card can precede the shell handing the foreground to the
        # assistant. Only our own agent.start can bridge that gap.
        tid = p["terminal_id"]
        launch = self.launches.get(tid)
        if (not launch or not old or not old.get("provisional") or old.get("argv_group")
                or not p["agent_session"] or (p["pane_id"], p["kind"], p["agent_name"]) != launch.owner
                or time.monotonic() >= launch.deadline):
            return old
        group = p.get("argv_group")
        if group and launch.group in (None, group):
            launch.group = group
            return dict(old, argv_group=group)
        return old

    def check_recipient(self, p, key):
        if (p["kind"] == "shell" or p["agent_session"]) and key == herdr.recipient(p):
            return
        # An action may have beaten the launch's first inbox snapshot.
        # Keep the foreground RPC outside the event loop's binding lock.
        if p["agent_session"] and p["terminal_id"] in self.launches and "argv_group" not in p:
            p["argv_group"] = herdr.foreground(p)
        with self.binding_lock:
            seen = self.launch_binding(self.panes.get(p["terminal_id"]), p)
            require(seen, "changed")
            if group := seen.get("binding_group") or seen.get("argv_group"):
                # The action can see the permanent id before the inbox.
                # Check the original group in the final foreground RPC.
                p["binding_group"] = group
            require(same_occupant(seen, p) and self.first_binding(p, key), "changed")

    def command(self, p, text, made_at=0):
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
            self.commands[tid] = command_binding(p), state, text, time.monotonic(), made_at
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

    def inspect_command(self, p, record=None, *, background=False):
        tid = p["terminal_id"]
        with nullcontext(record) if record else arbiter.record(tid, background=background) as locked:
            menu = self.menus.get(tid)
            before = locked.stamp()[0]
            cut = True
            try:
                dialog = herdr.inspect_dialog(p, record=locked, background=background, command=True)
                require(not menu or dialog[3].text.strip(), "bottom")
                cut = False
                return dialog
            finally:
                # Only Esc can follow our own unreadable frames back to the
                # same panel. A key or another appearance breaks the chain.
                if menu and menu.appearance == before and (cut or menu.cut):
                    menu.appearance, menu.cut = locked.stamp()[0], cut

    def observe(self, p, parsed, pending, stamp, view=None):
        if not self.online:
            return
        tid = p["terminal_id"]
        if view:
            self.screen_engine(p, view)
        command = self.commands.get(tid)
        navigation = None
        if command:
            _, state, text, at, _ = command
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
                previous = self.menus.get(tid)
                if navigation and previous and not previous.matches(stamp, navigation) and not any(
                        op.tid == tid and (op.follows_escape(p, parsed, stamp, view, navigation)
                                           or op.kind == "answer" and not op.page and op.issued)
                        for op in (self.worker.acting if self.worker else ())):
                    # A different panel appeared without a navigation key.
                    navigation = None
                if navigation:
                    pending = True
                    if not previous or not previous.matches(stamp, navigation):
                        self.menus[tid] = Menu(state, navigation, stamp[0])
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
            return self.menus[tid].state if tid in self.menus else "needs_you"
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
            if p.get("previous_key") and tid not in self.launches:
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
                if completed and self.worker.phone:
                    self.usage_schedule.ended(new["kind"], time.monotonic())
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
            if not new or herdr.identity(old) != herdr.identity(new) or not same_occupant(old, new):
                self.invalidate(tid)
                self.footers.pop(tid, None)
                self.old_notices.pop(tid, None)
                self.states.pop(tid, None)
                self.worker.feeds.replaced(tid)
            if not new or binding(old) != binding(new):
                self.process_cache.pop(tid, None)
            if not new or new["kind"] == "shell":
                with self.binding_lock:
                    self.resolved.pop(tid, None)
            if not new:
                self.launches.pop(tid, None)
                self.unread.pop(tid, None)
                self.due.pop(tid, None)
                self.versions.pop(tid, None)
        fresh = not self.online
        for tid, p in panes.items():
            old = self.panes.get(tid)
            # Some snapshots omit sequence numbers. An observed exit and
            # restart still fences an Esc queued during the previous turn.
            if p["agent_status"] == "working":
                if (old and binding(old) == binding(p) and same_occupant(old, p)
                        and old.get("run_group") == p.get("run_group")
                        and all(old[k] == p[k] for k in ("sequence", "completion_seq"))):
                    p["run"], p["run_at"] = old["run"], old["run_at"]
                else:
                    p["run"], p["run_at"] = time.monotonic_ns(), now()
                    self.states.pop(tid, None)
            if p["kind"] == "shell":
                self.due.pop(tid, None)
                self.unread.pop(tid, None)
                continue
            with self.binding_lock:
                old = self.launch_binding(old, p)
                launch = self.launches.get(tid)
                if launch and not launch.pending and (p["agent_session"] or p.get("argv_group")):
                    self.launches.pop(tid, None)
            same = old and same_occupant(old, p)
            same_session = same and herdr.identity(old) == herdr.identity(p)
            if not same_session or binding(old) != binding(p) or p["completion_seq"] != old["completion_seq"]:
                feeds = self.worker.feeds
                if reader := feeds.cache.get(tid):
                    reader.due = 0
                feeds.background_wake.set()
            with self.binding_lock:
                key = same and (old.get("provisional") or old.get("previous_key"))
                if not p["agent_session"]:
                    if not same or not old.get("provisional"):
                        key = secrets.token_urlsafe(24)
                        self.resolved[tid] = key, None
                    p["provisional"] = key
                elif self.first_binding(p, key):
                    p["previous_key"] = key
                    if title := old.get("codex_pending") or old.get("binding_title"):
                        p["binding_title"] = title
                    if group := old.get("binding_group") or old.get("argv_group"):
                        p["binding_group"] = group
                else:
                    self.resolved.pop(tid, None)
            # A status event can be the only hint of a prompt while idle.
            # A busy agent routinely sends identical status events.
            if (fresh or not same_session
                    or (herdr.state(p) == "needs_you" and herdr.state(old) != "needs_you")):
                self.unread[tid] = time.monotonic() + .4
                self.versions[tid] = object()
                self.request_screen(tid)
            elif binding(old) != binding(p) or (p["pane_id"] in hints and p["agent_status"] != "working"):
                self.request_screen(tid)
        changed = fresh or panes != self.panes
        if changed:
            self.worker.engines.wake(self.panes, panes)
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
                    panes = await self.worker.io(herdr.snapshot, timeout=5, previous=self.panes)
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

    async def hold_question(self, p, parsed, stamp, view):
        # Use the normal pane samples for the three quiet seconds. No
        # terminal lock, extra polls or sleeping tasks during that time.
        tid = p["terminal_id"]
        frame, hidden = getattr(parsed, "queue_frame", ""), False
        if not parsed and p["kind"] == "codex" and prompts.has_queue(view):
            # Nobody can answer what stands above a small window. Herdr may
            # already count this one as blocked.
            frame = prompts.hidden_question(view)
            hidden = bool(frame) and p["agent_status"] == "blocked"
        if (not frame or stamp[2] or not (turn(p) or hidden) or not self.worker.phone
                or self.worker.writing(tid) or (p.get("scroll") or {}).get("offset_from_bottom")):
            self.folded.pop(tid, None)
            return
        sample = p.get("run"), stamp, frame
        previous, since = self.folded.get(tid, (None, 0))
        now = time.monotonic()
        if sample != previous:
            self.folded[tid] = sample, now
        elif now - since >= 3:
            self.folded[tid] = sample, float("inf")
            try:
                await Action.open_queue(self.worker, p, parsed, stamp, frame)
            except Exception:
                pass  # No retry or phone response. Keep observing the real screen.
            self.request_screen(tid)
        else:
            self.due[tid] = min(self.due[tid], since + 3)

    async def check(self, p, version):
        tid = p["terminal_id"]
        try:
            inspect = self.inspect_command if self.command_active(p) else herdr.inspect_dialog
            parsed, pending, stamp, view = await self.worker.io(inspect, p, background=True)
        except Exception as exc:
            if not self.online or version != self.versions.get(tid):
                return
            busy = isinstance(exc, Reject) and str(exc) == "busy"
            if busy:
                self.due[tid] = time.monotonic() + .1
            if tid in self.unread and time.monotonic() >= self.unread[tid] and herdr.state(p) == "needs_you":
                # Don't hide a blocked pane indefinitely behind a broken read.
                del self.unread[tid]
                self.invalidate(tid)
                self.changed.set()
            elif not busy and tid not in self.unread:
                self.invalidate(tid, keep_dialog=True)
            return
        current = self.panes.get(tid)
        if (self.online and current and herdr.identity(current) == herdr.identity(p)
                and version == self.versions.get(tid)):
            if tid in self.unread:
                del self.unread[tid]
                self.changed.set()
            self.observe(current, parsed, pending, stamp, view)
            if self.first_timer and not self.unread:
                self.first_inbox()
            self.worker.feeds.live_view(current, view)
            await self.hold_question(current, parsed, stamp, view)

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

    def read_usage(self, kind, age):
        def finished(job):
            if self.usage_jobs.get(kind) != (age, job):
                return
            del self.usage_jobs[kind]
            if not job.cancelled() and not job.exception():
                self.usage_schedule.observed(kind, job.result())
            self.account_refresh.set()

        # A manual request must not settle for a just-started, less strict cache check.
        if kind not in self.usage_jobs or self.usage_jobs[kind][0] > age:
            # A slow CLI must not occupy a session scanner or the control pool.
            job = self.worker.loop.run_in_executor(None, usage_live.refresh, kind, age)
            self.usage_jobs[kind] = age, job
            job.add_done_callback(finished)
        return self.usage_jobs[kind][1]

    async def usage_rows(self):
        async with self.usage_lock:
            rows = await self.worker.slow(usage.rows)
            if not self.worker.phone and not self.usage_requested:
                # Keep the old snapshot shape for the local bridge client.
                rows = [{k: v for k, v in row.items() if k not in ("kind", "at", "weekAt", "fiveHourAt")}
                        for row in rows]
            if rows != self.usage:
                self.usage = rows
                self.changed.set()

    async def refresh_usage(self, key, serial):
        if self.worker.serial != serial:
            return
        self.usage_requested = True
        jobs = [self.read_usage(kind, 10) for kind in usage_live.PERIOD]
        try:
            async with asyncio.timeout(15.8):
                await asyncio.wait(jobs, timeout=15.3)
                await self.usage_rows()
        except TimeoutError:
            pass
        result = dict(type="usage", nonce=key, usage=self.usage)
        if not any(job.done() and not job.cancelled() and not job.exception() and job.result() for job in jobs):
            result["code"] = "failed"
        return result

    async def accounts(self):
        while True:
            self.account_refresh.clear()
            if not self.online and not self.worker.phone:
                await self.account_refresh.wait()
                continue
            for kind, age in self.usage_schedule.due(self.worker.phone, time.monotonic()).items():
                self.read_usage(kind, age)
            try:
                await self.usage_rows()
            except Exception:
                pass
            try:
                await asyncio.wait_for(self.account_refresh.wait(), 5)
            except TimeoutError:
                pass

