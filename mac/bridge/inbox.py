"""Event-driven snapshots and independently refreshed, cached enrichments."""
import asyncio
from dataclasses import dataclass
import json
import secrets
import threading
import time

import arbiter
import codex_sessions
import herdr
import health
import engine
import usage
import usage_live
from screen_inbox import ScreenInbox, command_binding, same_command, turn
from sessions import Sessions
from crews import activity
from wire import AGENTS, now, require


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


@dataclass
class Launch:
    owner: tuple
    deadline: float
    group: int | None = None
    pending: bool = True


class Inbox(ScreenInbox):
    def __init__(self, worker):
        self.worker = worker
        self.panes = {}
        self.sessions = Sessions(self)
        self.resolved = {}
        self.launches = {}
        self.binding_lock = threading.Lock()
        self.usage = []
        self.process_cache = {}
        self.prompts = {}
        self.parsed = {}
        self.dialogs = set()
        self.browsed = set()  # those of them where somebody only reads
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
        self.reopen_cards = {}
        self.cards = {}
        self.last = None
        self.sent = 0
        self.rev = 0
        self.live = asyncio.Event()
        self.changed = asyncio.Event()
        self.health = health.Status("herdr", self.health_changed)
        self.resync = asyncio.Event()
        self.pull = self.pulled = None
        self.pull_timer = None
        self.next_pull = 0
        self.check_screens = asyncio.Event()
        self.due = {}
        self.unread = {}
        self.first_timer = None
        self.connected = asyncio.Event()
        self.restart = asyncio.Event()
        self.scanning = asyncio.Event()
        self.maintenance = asyncio.Event()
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

    def invalidate(self, tid, *, keep_dialog=False, keep_command=False):
        """keep_command: who opened the page still holds, only what was read of the screen does not."""
        self.cards.pop(tid, None)
        self.folded.pop(tid, None)
        self.appearances.pop(tid, None)
        self.parsed.pop(tid, None)
        self.versions[tid] = object()
        if not keep_dialog:
            if not keep_command:
                self.commands.pop(tid, None)
                self.menus.pop(tid, None)
                self.pages.pop(tid, None)
            self.previews.pop(tid, None)
        if not keep_dialog and tid in self.dialogs:
            self.dialogs.discard(tid)
            self.browsed.discard(tid)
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
        self.scanning.set()
        self.check_screens.set()
        self.cards.clear()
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
        self.pull = self.pulled = None
        if self.pull_timer:
            self.pull_timer.cancel()
            self.pull_timer = None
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

    def observe(self, p, parsed, pending, stamp, view=None):
        self.sessions.for_pane(p).observe(p, parsed, pending, stamp, view)

    def engine_evidence(self, p, card=None):
        tid = p["terminal_id"]
        if card is None:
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

    def engine(self, p, summary=None):
        tid = p["terminal_id"]
        seen, recorded, _ = self.engine_evidence(p, summary)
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
        return self.sessions.for_pane(p).state(p)

    def track(self, tid, state):
        old = self.states.get(tid)
        if state != "needs_you":
            if not old or old[0] != state:
                self.states[tid] = (state, now(), None)
            return
        session = self.sessions.panes.get(tid)
        view = session and session.view
        # A new fingerprint can just mean a checkbox or selection moved.
        question = (view.identity, len(view.answers)) if view else self.appearances.get(tid, (None,))[0]
        at = view.request.at if view and not view.answers else None
        if not old or old[0] != state or question and old[2] != question:
            began = old[1] if old and old[0] == state and not old[2] else now()
            if type(at) in (float, int) and 0 < at < 4102444800:
                began = min(began, int(at*1000))
            self.states[tid] = (state, began, question)

    def card(self, tid, p, *, stale=False):
        session = self.sessions.for_pane(p)
        state = session.state(p)
        turn = session.turn(p, state)
        counts = self.worker.crews.counts(p)
        running = activity(counts) if counts and state in ("idle", "done") else None
        shown = "working" if running else state
        self.track(tid, shown)
        summary = self.worker.feeds.summary(p)
        title = p["user_title"] or summary.get("title") or AGENTS[p["kind"]]
        if not session.labels or session.labels[:2] != (p["project"], title):
            session.labels = p["project"], title, dict(herdr.project_labels(p), title=herdr.display(title)[:96])
            if session.labels[2]["path"].startswith("…"):
                session.labels[2]["folderKey"] = arbiter.digest(p["project"])
        card = dict(id=tid, agent=p["kind"], key=p.get("provisional") or herdr.recipient(p),
                    state=shown, stateAt=self.states[tid][1], feed="none")
        card.update(summary)
        card.update(session.labels[2])
        card.pop("_engine_source", None)
        step = card.pop("_step", None)
        if p["kind"] != "shell":
            card["turn"] = turn
            session.result(card, p, state)
            if value := self.engine(p, summary):
                card["engine"] = value
            if p.get("previous_key") and tid not in self.launches:
                card["was"] = p["previous_key"]
        if counts:
            card["crew"] = counts
        if running:
            card["activity"] = running
        elif state == "working" and turn == "idle" and (waits := session.waits()) is not None:
            card["activity"] = ("在等：" + waits)[:120] if waits else "在等命令跑完"
            card.setdefault("background", 1)
        elif step and turn == "working":
            card["activity"] = step  # where it is says more than which command that takes
        if self.online:
            session.present(card, shown)
            if (not stale and not card.get("menu") and (limit := getattr(session.backend, "inline_limit", None))
                    and getattr(getattr(self.worker, "files", None), "device", None)):
                if session.has("files") and session.has("send"):
                    card["inlineLimit"] = limit
                elif session.has("turn") and session.backend.state == "working":
                    # A polling server takes files directly again once idle.
                    card["inlineLimitAfterTurn"] = limit
            if not stale and (warning := session.warning()):
                card["health"] = warning
            if not stale and (value := session.fallback()):
                card["fallback"] = value
                if value == "reopen":
                    # Two completed turns can fall between inbox publications.
                    mark = (session.target, p["sequence"], p["completion_seq"])
                    previous = self.reopen_cards.get(tid)
                    if previous and previous[1] != mark and card["stateAt"] <= previous[0]:
                        card["stateAt"] = max(now(), previous[0] + 1)
                        self.states[tid] = shown, card["stateAt"], None
                    self.reopen_cards[tid] = card["stateAt"], mark
        return card

    def health_changed(self):
        if self.online:
            self.changed.set()
        elif self.connected.is_set() and self.health.missing:
            self.publish(stale=True)

    def screen_health(self, tid, field=None):
        self.health.see("screen", "screen", not field, (field,), key=("screen", tid))

    def first_inbox(self):
        if self.first_timer:
            self.first_timer.cancel()
            self.first_timer = None
        if self.need_current:
            self.need_current = False
            self.publish(force=True)
        else:
            self.changed.set()  # a short outage may have changed nothing

    def published_card(self, tid, p, stale):
        if stale or not self.online or tid in self.worker.engines.waiting:
            self.cards.pop(tid, None)
            return self.card(tid, p, stale=stale)
        # The feed, workers and questions publish replacements independently
        # of snapshots. Recheck the time-dependent state and hint even when
        # the pane is quiet. Never cache the hold applied during an answer.
        session = self.sessions.for_pane(p)
        state = session.state(p)
        inputs = (session, session.driver, state, session.turn(p, state), session.waits(), session.fallback(), session.warning(),
                  p.get("previous_key"),
                  (p["sequence"], p["completion_seq"]) if session.hint == "reopen" else None,
                  session.pending, session.view and session.view.prompt, session.finished, session.before, session.running,
                  self.prompts.get(tid), self.previews.get(tid), tid in self.menus,
                  self.pages.get(tid), tid in self.launches, self.footers.get(tid),
                  self.worker.feeds.summary(p), self.worker.crews.counts(p))
        old = self.cards.get(tid)
        if old and old[0] == inputs and old[1] == self.states.get(tid):
            return old[2]
        card = self.card(tid, p)
        self.cards[tid] = inputs, self.states.get(tid), card
        return card

    def publish(self, force=False, stale=False):
        if self.worker.conn is None or self.first_timer or (not self.online and not stale):
            return
        sessions = [self.published_card(tid, p, stale) for tid, p in self.panes.items()]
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
        rows = usage.current(self.usage, now()) if self.usage else self.usage
        obj = dict(type="inbox", sessions=sessions, usage=rows, **self.worker.route)
        if warning := self.health.card():
            obj["health"] = warning
        if stale:
            obj["stale"] = True
        reply = None if stale else self.pulled
        if obj == self.last and not force and not reply:
            return
        rev = self.rev + (obj != self.last)
        message = dict(obj, rev=rev)
        if reply:
            message["nonce"] = reply
        if self.worker.send(message) is False:
            # Never truncate a complete view. A stale one preserves the phone's cached cards.
            obj = dict(type="inbox", sessions=[], usage=[], stale=True, **self.worker.route)
            if obj == self.last and not force:
                return
            rev = self.rev + (obj != self.last)
            if self.worker.send(dict(obj, rev=rev)) is False:
                return
        elif reply:
            self.pulled = None
        self.last, self.rev = obj, rev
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
        self.health.versioned(getattr(panes, "version", None))
        known = ("unknown", "idle", "working", "blocked", "booting", "done", "stopped", "background", "shell")
        field = next(("agent_status" for p in panes.values() if not p.get("launch_pending")
                      and p.get("agent_status") not in known
                      # Herdr itself says "unknown" while it looks. Nothing at all is another matter.
                      and not (p["kind"] == "shell" and p.get("agent_status") in (None, ""))), None)
        self.health.see("sessions", "sessions", not field, (field,) if field else ())
        self.health.see("sessions", "sessions", not any(map(herdr.changed_agent, panes.values())), ("agent",), key="agent")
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
                if started or completed and old["agent_status"] in ("done", "idle"):
                    session = self.sessions.panes.get(tid)
                    if session and not session.has("turn"):
                        session.new_turn()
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
                menu = self.menus.get(tid)
                if (started or counted) and (self.starting(tid) or menu and (
                        menu.own or not started or time.monotonic() - command[3] < 3)):
                    # A short turn of the command itself can begin and end below its page, as with
                    # Claude's /usage. What stands there then is still compared with that page.
                    self.turned.add(tid)
                    self.commands[tid] = command_binding(new), *command[1:]
                    if menu and menu.own and started and time.monotonic() - command[3] >= 3:
                        menu.state = "working"  # a turn of its own, below a page that stays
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
                self.turned.discard(tid)
                if old["kind"] != "shell":
                    herdr.forget_frame(tid)
                self.footers.pop(tid, None)
                self.old_notices.pop(tid, None)
                if not new:
                    self.reopen_cards.pop(tid, None)
                self.states.pop(tid, None)
                self.worker.feeds.replaced(tid)
            if not new or binding(old) != binding(new):
                self.process_cache.pop(tid, None)
            if not new or not same_occupant(old, new):
                self.health.missing.pop(("screen", tid), None)
                self.health.seen.pop(("screen", tid), None)
                self.health.reported.discard(("screen", tid))
            if not new or new["kind"] == "shell":
                if reader := self.worker.feeds.cache.pop(tid, None):
                    reader.run(reader.close)
                if not new:
                    self.worker.feeds.versions.pop(tid, None)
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
            dirty = {tid for tid, p in panes.items() if fresh or self.panes.get(tid) != p}
            for tid in dirty:
                self.cards.pop(tid, None)
            if fresh or panes.keys() != self.panes.keys():
                self.maintenance.set()
            if self.panes.keys() != panes.keys() or any(
                    tid not in self.panes or binding(self.panes[tid]) != binding(panes[tid]) for tid in dirty):
                self.scanning.set()
            self.worker.engines.wake(self.panes, panes)
            self.panes = panes
            self.sessions.update(panes, dirty)
        checked = getattr(panes, "checked", None)
        if checked:
            del panes.checked
        for session in self.sessions.panes.values():
            session.elsewhere(checked)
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
        feeds = self.worker.feeds
        if feeds.active and (fresh or feeds.active["id"] in dirty):
            feeds.refresh.set()
        self.worker.crews.refresh.set()

    def codex_refresh(self, tids):
        self.resync.set()
        feeds = self.worker.feeds
        for tid in tids:
            if session := self.sessions.panes.get(tid):
                session.codex_look_until = time.monotonic() + .5
            if reader := feeds.cache.get(tid):
                reader.due = 0
                feeds.background_wake.set()
            if feeds.active and feeds.active["id"] == tid:
                feeds.refresh.set()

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
        def snapshot(previous, waiting):
            panes = herdr.snapshot(timeout=5, previous=previous)
            # Only this exact question may use an observation made during
            # the snapshot. A question arriving meanwhile gets its own look.
            if waiting:
                panes.checked = {view: arbiter.claimed(tid, view.identity, claims)
                                 for tid, view, claims in waiting if tid in panes}
            return panes

        def received(panes, hints, pull):
            self.apply(panes, hints)
            if pull and pull == self.pull:
                self.pull, self.pulled = None, pull
                self.changed.set()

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
                hints = set()
                try:
                    stream, self.stream = await herdr.subscribe(ids)
                except herdr.ProtocolError as exc:
                    # A refusal says nothing about the snapshot. Continue
                    # with that same read and retry events on its next wake.
                    self.health.see("events", "events", False, (exc.field,))
                else:
                    self.health.versioned(getattr(stream, "herdr_version", None))
                    self.health.see("events", "events", True)
                    reader = asyncio.create_task(self.events(stream, hints))
                # The discovery snapshot is already usable once the new
                # filters are installed. Reconcile without making the client
                # wait through a second potentially slow snapshot.
                if pending and pending[0] == serial == self.worker.serial:
                    received(*pending[1:])
                    delay = .1
                pending = None
                while self.worker.serial == serial:
                    self.resync.clear()
                    current = hints.copy()
                    hints.clear()
                    # A slow first reply can still recover a stale inbox.
                    # The shorter timeout for action checks is independent.
                    # A pull that arrives during this read needs the next one.
                    pull = self.pull
                    if pull:
                        # A normal event can get here before the one-second pull timer.
                        if self.pull_timer:
                            self.pull_timer.cancel()
                            self.pull_timer = None
                        self.next_pull = self.worker.loop.time() + 1
                    waiting = [(s.tid, s.view, s.claims) for s in self.sessions.panes.values() if s.view]
                    panes = await self.worker.io(snapshot, self.panes, waiting)
                    if reader and reader.done() or self.worker.serial != serial:
                        break
                    new_ids = {p["pane_id"] for p in panes.values()}
                    if not reader:
                        ids = new_ids  # the next request names what exists
                    elif ids != new_ids:
                        ids = new_ids
                        pending = serial, panes, current, pull
                        break
                    received(panes, current, pull)
                    delay = .1
                    try:
                        # A daemon-side /resume or rename need not change
                        # agent_status. Revisit a throttled title when due.
                        wait = 8 if reader else 1  # nobody tells us of a change
                        for p in panes.values():
                            if p.get("codex_watch") and not p.get("codex_claimed"):
                                wait = min(wait, 2)
                            if "codex_retry" in p:
                                wait = min(wait, max(0, p["codex_retry"] - time.monotonic()))
                        await asyncio.wait_for(self.resync.wait(), wait)
                    except TimeoutError:
                        pass
                    if not reader or reader.done():
                        break
                    await asyncio.sleep(.008)
                failed = reader and reader.done()
            except herdr.ProtocolError as exc:
                self.health.see("sessions", "sessions", False, (exc.field,))
                failed = True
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

    async def check(self, p, version):
        await self.sessions.for_pane(p).check(p, version)

    async def screens(self):
        running = set()
        # Two of the ten Herdr threads stay free for what somebody waits
        # for: opening a conversation or a terminal, a key, the next list.
        room = asyncio.Semaphore(8)

        async def read(tid, p, version):
            try:
                async with room:
                    await self.check(p, version)
            finally:
                running.remove(tid)
                self.check_screens.set()

        # One job per pane. A slow pane never prevents another pane's next
        # observation.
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
                next_read = min((t for tid, t in self.due.items() if tid not in running), default=None)
                if next_read is None:
                    await self.check_screens.wait()
                    continue
                try:
                    await asyncio.wait_for(self.check_screens.wait(), max(.001, next_read - now))
                except TimeoutError:
                    pass

    async def scan(self, p):
        tid = p["terminal_id"]
        serial = self.worker.serial
        session = self.sessions.panes.get(tid)

        def inspect():
            if self.online and self.worker.serial == serial:
                return herdr.stopped(p)

        try:
            stopped = await self.worker.slow(inspect)
        except Exception:
            stopped = False
        current = self.panes.get(tid)
        if (self.online and self.worker.serial == serial and current and binding(current) == binding(p)
                and self.sessions.panes.get(tid) is session):
            self.process_cache[tid] = (time.monotonic(), stopped)
            self.changed.set()

    async def scans(self):
        while True:
            self.scanning.clear()
            if self.online:
                scans = [self.scan(p) for tid, p in self.panes.items() if p["kind"] != "shell"
                         and time.monotonic() - self.process_cache.get(tid, (-10,))[0] >= 5]
                await asyncio.gather(*scans)
            next_scan = min((self.process_cache.get(tid, (-10,))[0] + 5
                             for tid, p in self.panes.items() if self.online and p["kind"] != "shell"), default=None)
            if next_scan is None:
                await self.scanning.wait()
                continue
            try:
                await asyncio.wait_for(self.scanning.wait(), max(.001, next_scan - time.monotonic()))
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
        result = dict(type="usage", nonce=key, usage=usage.current(self.usage, now()))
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
