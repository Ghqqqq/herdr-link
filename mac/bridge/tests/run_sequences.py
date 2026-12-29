"""Stateful session tests. Run directly, or set HERDR_LINK_SEED to replay one trace.

The window, assistant, clock and editor are fakes. Both clients have their own
real inbox, sessions and ledger. Only the terminal and its arbiter are shared.
Random choices are all made before execution, so deleting events during
reduction never changes the meaning of a later random choice.
"""
import asyncio
from contextlib import ExitStack, nullcontext
from dataclasses import replace
import fcntl
import os
from pathlib import Path
from random import Random
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_sessions import (ABILITIES, ASK, SCREEN, TID, Action, Answer, Bridge, Change, Engines,
                          FakeBackend, FakeProvider, Feeds, Inbox, Ledger, Option, Question,
                          Reject, Request, Uncertain, action, arbiter, herdr, now, pane)
import ledger
import prompts
import screen
import sessions

YIELD = asyncio.sleep
WRITES = {"send", "files", "engine", "answer", "stop"}
MULTI = Request("survey", "choice", (
    Question("fruit", "Which fruit?", (Option("a", "Apple"), Option("b", "Pear")), multi=True),
    Question("note", "Any notes?", free_text=True)))
QUESTIONS = {
    "ask": ASK,
    "optional": replace(ASK, optional=True, questions=(replace(ASK.questions[0], title="Also water?"),)),
    "large": replace(ASK, questions=(replace(ASK.questions[0], detail="梨" * 1500),)),
    "long": replace(ASK, questions=(replace(ASK.questions[0], title="Which tree? " * 20, detail="Today"),)),
    "multi": MULTI,
    "survey": replace(MULTI, optional=True),
    "announced": ASK,
}


class Violation(AssertionError):
    """The rule name must survive minimisation, even if the particular ids change."""

    def __init__(self, rule, evidence=""):
        super().__init__(rule, evidence)
        self.rule = rule


def check(ok, rule, evidence=""):
    if not ok:
        raise Violation(rule, evidence)


class Clock:
    def __init__(self):
        self.tick = 1_800_000_000_000
        self.on_sleep = None

    def pulse(self):
        # Tick on scheduler turns too. Even a forgotten wake-up with no
        # sleepers must hit its timeout instead of freezing the suite.
        self.tick += 25
        self.handle = asyncio.get_running_loop().call_soon(self.pulse)

    async def sleep(self, delay, result=None):
        self.tick += max(1, round(1000 * delay))
        if self.on_sleep:
            callback, self.on_sleep = self.on_sleep, None
            callback()
        await YIELD(0)
        return result


class Sandbox:
    """Reuse private files, never a session or a reservation, between traces."""

    def __init__(self, stack):
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        self.world = None
        self.ledgers = {}

        def install(obj, name, fn):
            stack.enter_context(patch.object(obj, name, fn))

        for module in (arbiter, ledger, screen):
            install(module, "elapsed", lambda: self.clock.tick)
        install(time, "time_ns", lambda: self.clock.tick * 1_000_000)
        install(time, "monotonic", lambda: self.clock.tick / 1000)
        self.clock.pulse()
        stack.callback(lambda: self.clock.handle.cancel())
        install(asyncio, "sleep", self.clock.sleep)
        install(Change, "apply", pick_model)
        install(arbiter, "directory", lambda: self.root)
        install(herdr, "resolve", lambda tid: self.world.resolve(tid))
        install(herdr, "foreground", lambda p, *args: self.world.group)
        install(herdr, "api", lambda method, **kw: self.world.socket(method, **kw))
        install(herdr, "inspect_dialog", lambda p, **kw: self.world.inspect(p, **kw))
        # The recognizer is tested separately. Expose an empty editor, its
        # exact paste, or the question which the window is actually showing.
        for name in ("draft", "composer"):
            install(prompts, name, lambda agent, view: self.world.draft)
        install(prompts, "holds", lambda agent, view, text: text == self.world.draft)
        install(prompts, "agy_media", lambda view, **kw: 0)
        install(prompts, "clear", lambda agent, view: not self.world.modal)
        self.probes = {}
        for suffix in (".bound", ".active", ".lock", ".engine", ".creating", ".answers", ".prompt"):
            tid = "@launch" if suffix == ".creating" else TID
            self.probes[suffix] = stack.enter_context(arbiter.open_file(tid, suffix))
        stack.callback(self.close)

    def ledger(self, name, restart=False):
        if restart:
            self.ledgers.pop(name).close()
        if name not in self.ledgers:
            with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / name)):
                db = self.ledgers[name] = Ledger()
            # Reopen the same real SQLite file on crash. No power-loss
            # simulation here, so avoid flushing to the physical disk per row.
            db.db.execute("PRAGMA journal_mode=MEMORY")
            db.db.execute("PRAGMA synchronous=OFF")
            db.db.execute("PRAGMA locking_mode=EXCLUSIVE")
        db = self.ledgers[name]
        if not restart:
            with db.db:
                db.db.execute("DELETE FROM actions")
                db.db.execute("DELETE FROM engines")
        return db

    def held(self, suffix):
        file = self.probes[suffix]
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(file, fcntl.LOCK_UN)
        return False

    def reset(self):
        self.clock.on_sleep = None
        for suffix in (".answers", ".engine", ".prompt"):
            self.probes[suffix].truncate(0)
        file = self.probes[".prompt"]
        file.seek(0)
        arbiter.Record(file, fresh=True)

    def close(self):
        for db in self.ledgers.values():
            db.close()
        # Include turn-specific stop locks and the ledger ownership files.
        for path in self.root.rglob("*"):
            if path.suffix in (".key", ".lock"):
                with path.open("r+b") as handle:
                    arbiter.lock(handle)


async def pick_model(op, p, models):
    # A one-key fake picker. Keep the real Change queue, reservation,
    # recipient checks, write guard, handoff to the socket and final result.
    await op.guarded_write(p, "pane.send_keys", keys=["enter"])
    op.observed = op.wanted
    op.inbox.note_engine(p, op.observed, verified_at=now())


class Provider(FakeProvider):
    def update(self, targets):
        # A snapshot and a provider notification can arrive separately.
        # World publishes the notification after the inbox has the snapshot.
        if TID not in targets:
            self.backends.clear()


class Backend(FakeBackend):
    async def call(self, kind, *params):
        w = self.worker
        world = w.world
        op = w.op
        if op.reply == "refuse":
            raise Reject("busy")
        world.write(op, self.conversation, kind, params)
        if op.reply == "uncertain":
            raise Uncertain
        if op.reply in ("late", "race"):
            await asyncio.sleep(.4)
        if op.reply == "late":
            world.disconnect()


class Client(Bridge):
    def __init__(self, world, name, restart=False):
        self.world, self.name = world, name
        self.loop = asyncio.get_running_loop()
        self.phone = name == "phone"
        self.serial = 1
        self.stop = asyncio.Event()
        self.acting, self.locks = set(), {}
        self.feeds = Feeds(self)
        self.crews = SimpleNamespace(counts=lambda p: {}, refresh=asyncio.Event())
        self.engines = Engines(self)
        self.engines.models = self.models
        self.files = SimpleNamespace(call=self.io, claim=self.files_claim, release=self.files_release)
        self.tokens = set()
        self.inbox = Inbox(self)
        self.inbox.live.set()
        self.ledger = world.lab.ledger(name, restart)
        self.provider = Provider(lambda tid: self.inbox.sessions.changed(world.agent, tid))
        self.inbox.sessions.providers[world.agent] = self.provider
        self.at_reserve = self.at_complete = None
        self.op = self.backend = self.last_card = None
        self.steps, self.ticks = set(), set()
        self.expired, self.rebound, self.witnessed = set(), set(), set()

    async def models(self, agent):
        # No catalog is visible under a terminal dialog.
        if self.op.driver is SCREEN and self.world.modal:
            return []
        return [dict(model="sun", label="Sun", efforts=["low"])]

    def send(self, message, **kw):
        if message.get("status") == "queued":
            self.world.queued = self.card().get("engine", {}).get("next")
            self.loop.call_soon(self.world.finish_turn)

    @property
    def session(self):
        return self.inbox.sessions.panes[TID]

    def card(self):
        return self.inbox.card(TID, self.inbox.panes[TID])

    def close(self):
        self.inbox.disconnect()
        self.inbox.sessions.update({})

    def publish(self):
        world = self.world
        self.inbox.apply({TID: world.window.copy()}, set())
        session = self.session
        if not session.target:
            session.target = replace(sessions.target(world.window), group=world.group, pid=world.group,
                                     argv=(world.agent,))
            session.marker = arbiter.open_file(TID, ".bound")
        if not world.online:
            self.provider.drop()
            self.backend = None
        else:
            b = self.backend
            if not b or b.target != session.target:
                b = self.backend = Backend(session.target)
                b.worker = self
            b.can = world.abilities
            if world.question and world.question.id == world.announced:
                b.can -= {"requests", "answer", "send", "files"}
            b.checking = world.checking
            b.conversation = "elsewhere" if world.foreign else world.sid
            b.turn = world.turn
            b.state = "needs_you" if world.question else "working" if world.turn else "idle"
            b.requests = {q.id: q for q in world.questions.values() if q.id != world.announced}
            self.provider.attach(b)

    def observe(self):
        p = self.inbox.panes[TID]
        try:
            parsed, pending, stamp, _ = self.world.inspect(p)
        except Reject as exc:
            raise Violation("screen blocked by backend", str(exc)) from exc
        self.inbox.unread.pop(TID, None)
        self.inbox.observe(p, parsed, pending, stamp)


class World:
    def __init__(self, lab, agent):
        lab.reset()
        lab.world = self
        self.lab, self.agent = lab, agent
        self.sid, self.title, self.group = "garden", "Garden", 17
        self.history, self.keys, self.old_key = [], {}, "unseen-key"
        self.online, self.foreign, self.checking = True, False, False
        self.abilities = ABILITIES
        self.template = pane(self.agent)
        self.number = 0
        self.turn = self.announced = self.queued = None
        self.completed = False
        self.questions, self.writes = {}, {}
        self.answers, self.unknown, self.claims = set(), set(), set()
        self.last = self.old_prompt = self.move = self.screen_op = None
        self.draft = ""
        self.problems = []
        self.phone = Client(self, "phone")
        self.clients = [self.phone]
        self.publish()
        self.verify()

    @property
    def question(self):
        return self.questions.get("blocking") or self.questions.get("optional")

    @property
    def connected(self):
        return self.online and not self.foreign

    @property
    def owns(self):
        return (self.connected and "requests" in self.abilities
                and not (self.question and self.question.id == self.announced))

    @property
    def bound(self):
        q = self.question
        return bool(q and self.owns and q.id not in self.claims and len(q.questions[0].detail.encode()) <= 4096)

    @property
    def modal(self):
        # An optional follow-up leaves a usable editor beside the buttons.
        # On fallback we model a visible terminal dialog instead.
        return self.question and not (self.question.optional and self.bound)

    def snapshot(self):
        status = "blocked" if self.modal else "working" if self.turn else "done" if self.completed else "idle"
        return dict(self.template, agent_status=status, agent_session=dict(kind="id", value=self.sid),
                    user_title=self.title, terminal_title=self.title, foreground_process_group_id=self.group,
                    run_group=self.group, sequence=self.turn)

    def publish(self):
        self.window = self.snapshot()
        for w in self.clients:
            w.publish()
        if not self.bound and not self.recovering:
            for w in self.clients:
                if self.question or TID in w.inbox.dialogs:
                    w.observe()

    @property
    def recovering(self):
        return self.question and self.owns and self.question.id in self.claims

    async def settle(self):
        # No new provider notification. Let the actual look_again timer fire,
        # even if the driver or worker has changed since the answer.
        q = self.question
        if any(q.id not in w.expired for w in self.clients):
            for delay in (5400, 1600):
                self.lab.clock.tick += delay
                await YIELD(0)
                await YIELD(0)
                if delay == 5400:
                    for w in self.clients:
                        if q.id not in w.expired and q.id not in w.witnessed:
                            self.grace(w)
        if any(w.session.pending and w.session.view and q.id in w.witnessed for w in self.clients):
            # One that only watched looks at the shared claim with every snapshot.
            for _ in range(3):
                self.lab.clock.tick += 8000
                for w in self.clients:
                    w.inbox.apply({TID: self.window.copy()}, set())
                await YIELD(0)
                await YIELD(0)
        for w in self.clients:
            check(w.session.unshown and not w.session.pending and not w.session.fenced,
                  "no screen handoff after answer", w.name)
            w.expired.add(q.id)
        # The screen is read about every second. For three seconds after any
        # answer what it shows can be the paint of what was just answered.
        self.lab.clock.tick += 3100
        for w in self.clients:
            w.observe()

    def resolve(self, tid):
        if self.move:
            self.move -= 1
            if not self.move:
                # The window has moved. The provider and inbox haven't
                # heard yet. This is BEFORE the last look, not after it.
                self.switch("same-name", notify=False)
        return self.window.copy()

    def switch(self, event, notify=True):
        self.old_key = self.phone.last_card["key"]
        previous = self.sid
        self.sid = self.history.pop() if event == "resume" and self.history else f"room{self.number}"
        self.history.append(previous)
        if event != "same-name":
            self.title = self.sid
        if event == "process":
            for w in self.clients:
                w.inbox.apply({TID: pane("shell", sid=None)}, set())
                shell = w.card()
                check(shell["state"] == "shell" and shell["key"] != self.old_key and "prompt" not in shell,
                      "old process still owns pane")
            self.group += 1
        self.completed = False
        self.turn = None
        self.questions.clear()
        self.draft = ""
        self.window = self.snapshot()
        if notify:
            self.publish()

    def finish_turn(self, completed=False):
        # Both outcomes end the backend turn. Herdr keeps a completion
        # badge on success, including when a backend supplies the turn.
        self.completed = completed
        self.turn = None
        self.questions.clear()
        self.publish()

    def disconnect(self):
        self.phone.serial += 1
        self.phone.inbox.disconnect()

    def reconnect(self):
        self.phone.inbox.connect()
        self.phone.inbox.apply({TID: self.window.copy()}, set())
        if self.phone.inbox.first_timer:
            self.phone.inbox.first_timer.cancel()
            self.phone.inbox.first_timer = None
        if not self.bound:
            self.phone.observe()

    def restart(self):
        self.phone.close()
        self.clients[0] = self.phone = Client(self, "phone", restart=True)
        self.publish()

    def inspect(self, p, record=None, **kw):
        q = self.question
        parsed = None
        if self.modal and q.kind == "approval":
            title = q.questions[0].title[:160]
            parsed = prompts.Parsed(dict(fp=title, kind="approval", title=title,
                                         options=[dict(id="1", label="Once", role="accept")], freeText=False),
                                    {"1": [prompts.Step(keys=["enter"])]}, title, prompts.State())
        with nullcontext(record) if record else arbiter.record(TID) as locked:
            if locked.backend_waiting():
                raise Reject("prompt_pending")
            stamp = locked.observe(herdr.recipient(p), parsed, clear=not self.modal)
        return parsed, bool(self.modal), stamp, prompts.Screen("> " + self.draft, "", 80, 24, False)

    def socket(self, method, *, before_send, guard, **kw):
        op = self.screen_op
        with guard():
            before_send()
            if method == "pane.send_text":
                self.write(op, self.sid, "send", (op.message, (), op.nonce))
                self.draft = kw["text"][6:-6]
            elif op.kind == "send":
                if self.draft != op.message or op.destination != self.sid:
                    self.problems.append("Enter sent to wrong editor")
                self.draft = ""
            elif op.kind == "engine.set":
                self.write(op, self.sid, "engine", (op.data["model"], op.data["effort"]))
            elif op.kind == "answer":
                self.write(op, self.sid, "answer", (self.question.id, None))
                self.questions.pop("blocking" if "blocking" in self.questions else "optional")
            else:
                self.write(op, self.sid, "stop", (self.turn,))
                self.turn = None
            self.window = self.snapshot()
        return {}

    def write(self, op, destination, kind, params):
        # The bridge translates exceptions to wire results. Collect faults
        # here and assert OUTSIDE execute(), even on an uncertain write.
        if op.destination != self.sid or destination != self.sid:
            self.problems.append("write to wrong conversation")
        if op.nonce in self.unknown:
            self.problems.append("retried unknown")
        if op.nonce in self.writes:
            self.problems.append("nonce written twice")
        self.writes[op.nonce] = kind
        if self.checking:
            self.problems.append("write while checking")
        if kind == "answer":
            request, answers = params
            if request in self.answers or (answers is not None and request in self.claims):
                self.problems.append("question answered twice")
            # A lost reply here models a write that did not settle the
            # request. A new, explicit screen answer may still be accepted.
            if answers is not None:
                self.claims.add(request)
            if answers is None or op.reply != "uncertain":
                self.answers.add(request)
            if not self.question or request != self.question.id or request != op.request:
                self.problems.append("answered stale question")
            if answers is not None and answers != op.expected:
                self.problems.append("wrong answer payload")
        elif "blocking" in self.questions:
            self.problems.append("write through blocking question")
        elif kind == "stop" and (not self.turn or params != (self.turn,)):
            self.problems.append("stopped wrong turn")
        elif kind == "send" and params != (op.message, (), op.nonce):
            self.problems.append("wrong message")
        elif kind == "engine" and self.turn and self.agent != "claude":
            self.problems.append("model changed before turn ended")
        elif kind == "engine" and params != ("sun", "low"):
            self.problems.append("wrong model")

    def prepare(self, w, event):
        card = w.last_card or w.card()
        kind = {"stop": "stop", "model": "engine.set"}.get(event, "send")
        extra = {}
        q = self.question
        expected = None
        if event in ("answer", "tick", "stale", "race", "timeout-answer", "lost-answer", "disconnect-answer",
                     "refuse-answer", "move-answer"):
            kind = "answer"
            prompt = self.old_prompt if event == "stale" else card.get("prompt")
            if not prompt:
                prompt = dict(id="absent", fp="absent")
            extra = dict(prompt=prompt["id"], fp=prompt["fp"])
            if prompt.get("multi") and event != "tick":
                extra.update(options=["1", "2"])
            elif prompt.get("step") == "2/2":
                extra.update(text="pear")
                expected = (Answer("fruit", ("a", "b")), Answer("note", text="pear"))
            else:
                extra.update(option="1")
                expected = (Answer("permission", ("once",)),)
        if kind in ("send", "engine.set"):
            extra.update(agent=self.agent, key=self.old_key if event == "old" else card["key"])
        if kind == "send":
            extra.update(text="/new" if event == "slash" else "water",
                         mode="fill" if event == "fill" else "submit", madeAt=now())
            if event == "files":
                extra["files"] = ["f_" + "0" * 32]
        if kind == "stop":
            extra.update(turnAt=card["stateAt"])
        if kind == "engine.set":
            extra.update(model="sun", effort="low")
        data = action(dict(type=kind, id=TID, nonce=f"{w.name}_{self.number:05}", **extra))
        op = (Change if kind == "engine.set" else Action)(w, data)
        op.destination = self.sid if event != "old" else "old"
        op.request = q.id if q and event != "stale" else None
        op.expected = expected
        op.reply = {"timeout-answer": "uncertain", "lost-answer": "uncertain", "refuse-answer": "refuse"}.get(event, event)
        return op

    async def execute(self, op):
        w = op.worker
        w.op = op
        w.acting.add(op)
        self.screen_op = op
        try:
            async with asyncio.timeout(20):
                result = await op.execute()
        except TimeoutError:
            raise Violation("action never settled", op.kind) from None
        finally:
            w.acting.discard(op)
            w.at_reserve = None
            w.op = None
        if self.problems:
            raise Violation(self.problems[0])
        if op.reply != "race":
            for suffix in (".lock", ".active", ".creating", ".engine", ".prompt"):
                check(not self.lab.held(suffix), "action retained file lock", suffix)
        return result

    async def replay(self):
        if not self.last:
            return
        data, destination, saved = self.last
        op = (Change if data["type"] == "engine.set" else Action)(self.phone, data)
        op.destination, op.request, op.expected, op.reply = destination, None, None, "confirm"
        result = await self.execute(op)
        check((result["status"], result["code"]) == saved, "ledger changed result", (result, saved))

    def checking_done(self):
        self.checking = False
        self.abilities = ABILITIES
        self.publish()

    def begin_check(self):
        self.checking = True
        self.abilities = ABILITIES - WRITES
        self.publish()

    async def control(self, event):
        # Compare checking at reservation with checking that starts after
        # reservation. In both cases the *same* conversation is confirmed.
        phase, kind = event.split("-")
        if not self.connected or self.agent != "codex" or self.abilities != ABILITIES:
            return
        if kind == "stop" and (not self.turn or self.question):
            return
        if kind == "answer" and not (self.bound and self.question.kind == "approval"):
            return
        local = kind in ("slash", "fill", "files")
        if local and self.question:
            return
        w = self.phone
        if phase in ("during", "wait"):
            w.at_reserve = self.begin_check
        else:
            self.begin_check()
        op = self.prepare(w, kind)
        if not local and phase != "wait":
            self.lab.clock.on_sleep = self.checking_done
        before = self.lab.clock.tick
        result = await self.execute(op)
        elapsed = self.lab.clock.tick - before
        waited = not self.checking
        self.lab.clock.on_sleep = None
        self.checking_done()
        wrote = op.nonce in self.writes
        if local:
            check(op.driver is SCREEN and not wrote and not w.tokens and
                  (result["status"], result["code"]) == ("rejected", "busy"),
                  "checking did not refuse " + kind, result)
        elif phase == "wait":
            check(2500 <= elapsed < 2800 and not wrote and result["status"] == "rejected",
                  "incorrect checking timeout", (elapsed, result))
        else:
            check(waited and wrote and result["status"] == "delivered" and op.driver is not SCREEN,
                  kind + " failed while checking", (elapsed, result))
            if kind == "answer":
                self.questions.pop("optional" if self.question.optional else "blocking")
                self.publish()
            else:
                self.finish_turn()

    async def act(self, event):
        w = self.phone
        if event == "replay":
            return await self.replay()
        if event in ("peer", "race"):
            if len(self.clients) == 1:
                other = Client(self, "home")
                self.clients.append(other)
                self.publish()
                if self.recovering:
                    self.grace(other)
                    await self.settle()
                self.verify()
            if event == "peer":
                w = self.clients[1]
                event = "answer" if self.question else "send"
        checking = event.startswith("check-") and self.connected and self.agent == "codex"
        if checking:
            self.begin_check()
            if event == "check-back":
                self.lab.clock.on_sleep = self.checking_done
            if event == "check-lost":
                self.lab.clock.on_sleep = lambda: self.link("loss")
        q, turn, bound, owned = self.question, self.turn, self.bound, self.owns
        # With no request channel our fake presents a modal screen. Sections
        # 6b and 7 allow no blind input through that dialog, even if the
        # original notification was a nonblocking one.
        blocked = "blocking" in self.questions or (q and not bound)
        # Record ownership before a queued model change ends the turn.
        # What Codex has announced holds a change up, whether or not it has buttons.
        can_queue = (event == "model" and turn and self.agent != "claude" and not self.owns
                     and not (self.agent == "codex" and self.questions))
        op = self.prepare(w, event)
        prompt = (w.last_card or w.card()).get("prompt")
        if event == "stale" and self.old_prompt == prompt:
            op.data["prompt"] = "expired"
        if event in ("disconnect", "disconnect-answer"):
            w.at_reserve = self.disconnect
        if event == "lose":
            w.at_reserve = lambda: self.link("loss")
        if event in ("move", "move-answer"):
            self.move = 2
        if event == "replace":
            w.at_reserve = lambda: self.switch("process")
        if event == "crash":
            def crash():
                raise asyncio.CancelledError
            w.at_complete = crash
        if event == "race" and bound and prompt and q.kind == "approval":
            peer = self.prepare(self.clients[1], "race")
            results = await asyncio.gather(self.execute(op), self.execute(peer))
            check(sorted(r["status"] for r in results) == ["delivered", "rejected"],
                  "two clients did not settle exactly once", results)
            result = results[0]
        elif event == "crash":
            try:
                await self.execute(op)
            except asyncio.CancelledError:
                self.restart()
                result = self.phone.ledger.lookup(op.nonce)
                check(result and result["status"] == "unknown", "reservation lost on restart", result)
            else:
                raise Violation("crash point not reached")
        else:
            result = await self.execute(op)
        status = result["status"]
        wrote = op.nonce in self.writes
        if op.driver is not SCREEN and owned and "blocking" not in self.questions:
            blocked = False  # nothing is typed, and the assistant goes on beside it
        if event not in ("lose", "replace") and op.kind != "answer":
            ability = "engine" if op.kind == "engine.set" else op.kind
            backend = self.connected and ability in self.abilities
            if q and q.id == self.announced and ability == "send":
                backend = False
            # A check can lose its provider after the action has been bound.
            if checking or backend:
                check(op.driver is not SCREEN, "backend action sent by screen")
            else:
                check(op.driver is SCREEN, "unavailable backend selected")
        if status == "unknown":
            self.unknown.add(op.nonce)
        if w.name == "phone":
            self.last = op.data, op.destination, (status, result["code"])
        if not self.phone.inbox.online:
            self.reconnect()
        if checking:
            self.lab.clock.on_sleep = None
            self.checking_done()
        if event in ("move", "move-answer"):
            self.move = None
            check(not wrote and status == "rejected", "write raced conversation change", result)
            self.publish()
        elif event == "crash":
            await self.replay()
        elif event in ("old", "stale", "replace", "disconnect-answer"):
            check(not wrote and status == "rejected", "stale input accepted", result)
        elif op.kind == "answer":
            if not prompt:
                check(status == "rejected" and not wrote, "invisible question accepted", result)
            elif bound and op.reply == "refuse" and prompt.get("step") != "1/2":
                check(status == "rejected" and not wrote, "refused answer written", result)
            elif bound and prompt.get("step") == "1/2":
                check(status == "delivered" and not wrote, "intermediate step submitted", result)
                if event == "tick":
                    w.ticks.symmetric_difference_update((q.id,))
                else:
                    w.steps.add(q.id)
            else:
                # Protocol §7: an unreadable next dialog is no evidence of
                # settlement, even though the first screen key was written.
                unseen = not bound and self.modal and self.question.kind != "approval"
                uncertain = unseen or bound and op.reply == "uncertain"
                check(status == ("unknown" if uncertain else "delivered"),
                      "open question could not be answered", result)
                check(wrote, "answer acknowledged without effect", result)
                if bound:
                    if status == "unknown":
                        self.grace(w)
                        for other in self.clients:
                            if other is not w:
                                other.witnessed.add(q.id)
                        if event == "lost-answer":
                            w.rebound.add(q.id)
                            self.link("loss")
                            self.link("back")
                            self.grace(w)
                        # The request is still open. Its durable claim
                        # must also exclude a new worker or a restart.
                        await self.replay()
                        return
                    self.questions.pop("optional" if q.optional else "blocking")
                self.publish()
        elif op.kind == "stop":
            if not turn or blocked:
                check(status == "rejected" and not wrote, "invalid stop accepted", result)
            else:
                check(status == "delivered" and wrote, "valid stop failed", result)
                self.finish_turn()
        elif op.kind == "engine.set":
            # A queued model request can outlive a screen-only dialog. Our
            # fake ends the turn (and closes that dialog) on the queued result.
            if blocked and (op.driver is SCREEN or not can_queue):
                check(status == "rejected" and not wrote, "invalid model change", result)
            else:
                check(status == "delivered" and wrote, "valid model change failed", result)
                if turn and self.agent != "claude":
                    check(self.queued == op.wanted, "model not queued")
                self.queued = None
        elif (blocked or checking and event != "check-back"
              or event == "lose" and (q or op.driver is not SCREEN)):
            check(status == "rejected" and not wrote, "unsafe send accepted", result)
        elif op.driver is not SCREEN and event in ("refuse", "uncertain"):
            check((status, wrote) == (("rejected", False) if event == "refuse" else ("unknown", True)),
                  "incorrect provider outcome", result)
        else:
            check(status == "delivered" and wrote, "valid send failed", result)
        if event in ("twice", "uncertain") or status == "unknown" and event != "crash":
            await self.replay()

    def link(self, event):
        self.online = event != "loss"
        self.foreign = event == "foreign"
        self.abilities = {"no-send": ABILITIES - {"send", "files"},
                          "no-questions": ABILITIES - {"requests", "answer"},
                          "no-turn": ABILITIES - {"turn", "stop", "engine"},
                          "read-only": frozenset({"turn"})}.get(event, ABILITIES)
        self.publish()

    def grace(self, w):
        blocking = not self.question.optional
        check("prompt" not in w.card() and w.session.pending and not w.session.unshown,
              "consumed answer offered again")
        check(w.session.fenced == blocking and self.lab.held(".bound") == blocking,
              "incorrect marker during answer grace")

    async def step(self, event, restarting=False):
        self.number += 1
        self.lab.clock.tick += 100
        prompt = (self.phone.last_card or self.phone.card()).get("prompt")
        if event in QUESTIONS or event == "identical":
            if event == "identical" and self.question:
                request = self.question
            else:
                request = QUESTIONS.get(event, ASK)
            request = replace(request, id=f"{event}-{self.number}", turn=self.turn)
            if event == "announced":
                self.announced = request.id
                self.questions.clear()
            self.questions["optional" if request.optional else "blocking"] = request
            self.publish()
        elif event == "mac":
            if self.question:
                self.answers.add(self.question.id)
                self.questions.pop("optional" if self.question.optional else "blocking")
            self.publish()
        elif event == "start":
            self.completed = False
            self.turn = f"turn-{self.number}"
            self.questions.clear()
            self.publish()
        elif event in ("end", "fail", "lag"):
            if (event == "lag" and self.turn and not self.question
                    and self.connected and "turn" in self.abilities):
                # A backend completion before the working snapshot catches up.
                self.turn = None
                for w in self.clients:
                    w.publish()
                for delay, state in ((0, "done"), (2900, "done"), (200, "idle")):
                    self.lab.clock.tick += delay
                    for w in self.clients:
                        card = w.card()
                        check((card["state"], card["turn"]) == (state, "idle"),
                              "wrong completion badge", (delay, card))
            self.finish_turn(completed=event != "fail")
        elif event.startswith(("before-", "during-", "wait-")):
            await self.control(event)
        elif event in ("new", "clear", "resume", "process", "same-name"):
            self.switch(event)
        elif event == "rename":
            self.title = f"Flowers {self.number}"
            self.publish()
        elif event in ("loss", "back", "foreign", "no-send", "no-questions", "no-turn", "read-only"):
            self.link(event)
        elif event == "restart":
            self.restart()
            if self.recovering:
                self.grace(self.phone)
        elif event == "return":
            self.disconnect()
            self.reconnect()
        else:
            await self.act(event)
        if self.recovering:
            if restarting:
                self.grace(self.phone)
                return
            await self.settle()
        self.verify()
        if event == "identical" and prompt and self.bound and prompt["assurance"] == "bound":
            check(prompt["id"] != self.phone.last_card["prompt"]["id"], "stale id on identical question")
        if prompt and prompt != self.phone.last_card.get("prompt"):
            self.old_prompt = prompt

    def verify(self):
        q = self.question
        fenced = False
        for w in self.clients:
            card = w.last_card = w.card()
            key = card["key"]
            check(self.keys.setdefault(self.sid, key) == key, "key changed without conversation")
            check(list(self.keys.values()).count(key) == 1, "key reused by different conversations")
            idle = "done" if self.completed else "idle"
            expected = "needs_you" if q else "working" if self.turn else idle
            check(card["state"] == expected, "wrong card state", (card["state"], expected))
            running = self.turn and (not q or self.connected and "turn" in self.abilities)
            check(card["turn"] == ("working" if running else "idle"), "wrong card turn", card["turn"])
            prompt = card.get("prompt")
            if not q:
                check(not prompt and not w.session.locked and not w.session.pending and not w.session.fenced,
                      "phantom question or lock")
            elif self.bound:
                fenced = not q.optional
                check(w.session.pending and w.session.locked == fenced and w.session.fenced == fenced,
                      "wrong question lock")
                check(prompt and prompt["assurance"] == "bound", "missing bound prompt", prompt)
                check(prompt.get("optional", False) == q.optional, "wrong optional flag")
                index = int(q.id in w.steps)
                page = q.questions[index]
                if len(page.title) > 160:
                    check(len(prompt["title"]) <= 160 and prompt.get("detail") == page.title + "\n\n" + page.detail,
                          "lost long title")
                else:
                    check(prompt["title"] == page.title, "wrong prompt", prompt["title"])
                check(prompt["freeText"] == page.free_text, "wrong free text")
                if len(q.questions) > 1:
                    check(prompt["step"] == f"{index + 1}/2", "wrong question step")
                if page.multi:
                    check(prompt.get("multi") and [o["checked"] for o in prompt["options"] if "checked" in o]
                          == [q.id in w.ticks, False], "wrong selection")
            else:
                check(not w.session.pending and not w.session.fenced and not w.session.owns(),
                      "screen path unavailable")
                if self.recovering and q.kind == "approval":
                    check(prompt, "missing screen answer after grace")
                check(not prompt or prompt["assurance"] == "checked" and prompt["title"] == q.questions[0].title[:160],
                      "wrong screen prompt")
            check(not w.acting and not w.engines.waiting and not w.engines.changes and
                  all(not lock.locked() for lock in w.locks.values()), "action stayed locked")
            check(not w.session.retry_marker, "lock retry left pending")
        held = self.lab.held(".bound")
        check(held == fenced, "terminal path fenced without buttons")
        if self.problems:
            raise Violation(self.problems[0])

    def close(self):
        for w in self.clients:
            w.close()
        for suffix in self.lab.probes:
            check(not self.lab.held(suffix), "lock file still held", suffix)
        check(len(asyncio.all_tasks()) == 1, "unfinished task")


# Ordered tuples, including the short interacting runs, are part of the seed.
UPDATES = """
start end fail ask optional identical multi large long announced mac new clear resume rename
same-name loss back foreign no-send no-questions no-turn read-only return process
""".split()
ACTIONS = """
answer answer tick stale send send twice old move move-answer stop model check-back check-lost check-timeout
refuse refuse-answer uncertain late lose disconnect replay race peer restart crash replace lost-answer
""".split()
PAIRS = (
    "ask race", "multi tick answer answer", "large answer", "optional ask answer answer",
    "start model", "start stop", "send restart replay", "uncertain loss replay", "ask move-answer",
    "ask refuse-answer answer", "ask mac identical stale", "ask loss answer back", "check-back",
    "same-name old", "loss twice back replay", "crash replay", "ask timeout-answer",
    "ask lost-answer restart", "announced optional", "new send restart replay", "ask disconnect-answer",
)


def generate(seed):
    rng = Random(seed)
    agent = rng.choice(("codex", "claude", "agy"))
    length = rng.randint(10, 60 if rng.randrange(32) == 0 else 14)
    events = [rng.choice(ACTIONS if rng.randrange(5) == 0 else UPDATES) for _ in range(length)]
    focus = rng.choice(PAIRS).split()
    # Preserve the original reproductions and vary the interleavings on
    # another subset of seeds.
    if seed % 4 == 0:
        cases = ("start lag", "survey tick ask mac answer answer", "survey answer ask answer answer",
                 "optional no-send send", "ask timeout-answer answer", "ask lost-answer", "peer ask timeout-answer")
        if agent == "codex":
            cases += ("start before-stop", "ask before-answer", "start during-stop", "ask during-answer",
                      "start wait-stop", "ask wait-answer", "before-slash before-fill before-files")
        focus = rng.choice(cases).split()
    i = rng.randrange(length - len(focus) + 1)
    events[i:i + len(focus)] = focus
    return agent, events


async def run(lab, agent, events):
    world = World(lab, agent)
    try:
        for i, event in enumerate(events):
            restarting = event in ("lost-answer", "timeout-answer") and events[i + 1:i + 2] == ["restart"]
            await world.step(event, restarting)
    finally:
        world.close()


async def reduce_trace(lab, agent, events, rule):
    # Delta debugging followed by single deletions to a fixed point. Keep
    # the same failure, not just any failure encountered while shrinking.
    size = max(1, len(events) // 2)
    while size:
        for start in range(0, len(events), size):
            candidate = events[:start] + events[start + size:]
            try:
                await run(lab, agent, candidate)
            except Violation as exc:
                if exc.rule == rule:
                    events = candidate
                    break
        else:
            size //= 2
    return events


class Sequences(unittest.TestCase):
    def regression(self, agent, events):
        async def exercise():
            with ExitStack() as stack:
                await run(Sandbox(stack), agent, events.split())

        asyncio.run(exercise())

    def test_codex_capabilities(self):
        # Validate the fake against the actual provider's notifications,
        # without a running server or transport.
        from run_codex_server import ASYNC_ITEM, WAITING, cx, event

        async def exercise():
            with ExitStack() as stack:
                world = World(Sandbox(stack), "codex")
                try:
                    w = world.phone
                    b = cx.CodexBackend(w.provider, SimpleNamespace(unsupported=set()), w.session.target, world.sid)
                    b._ready, b._events, b.turn = True, None, "spring"
                    b._publish()
                    before = b.can
                    self.assertTrue(WRITES <= before)
                    b.checking = True
                    b._publish()
                    self.assertEqual(b.can, before - WRITES)
                    self.assertTrue(w.session.moving())
                    b.checking = False
                    b._status(WAITING)
                    b._publish()
                    self.assertFalse(w.session.has("requests"))
                    message = event("item/completed", world.sid, turnId=b.turn, item=ASYNC_ITEM)
                    b.event(message["method"], message)
                    self.assertTrue(b.requests and all(r.optional for r in b.requests.values()))
                    self.assertFalse(b.can & {"requests", "answer", "send", "files"})
                    self.assertFalse(w.session.owns() or w.session.fenced)
                finally:
                    world.close()

        asyncio.run(exercise())

    def test_announced_approval_behind_optional(self):
        # Seed 31. Only the follow-up was replayed. Answer the blocker on screen.
        self.regression("codex", "announced optional answer")

    def test_model_change_waits_for_an_announced_approval(self):
        # Seed 17900. It is refused as with one that is shown.
        self.regression("codex", "start announced model")

    def test_uncertain_answer_releases_terminal(self):
        # Seed 126. An answer lacks confirmation and no new snapshot follows.
        self.regression("agy", "ask timeout-answer answer replay")

    def test_restart_hands_claimed_answer_to_screen(self):
        # Seed 17. The still-open request survives both backend and worker loss.
        self.regression("agy", "ask lost-answer restart answer")

    def test_peer_hands_claimed_request_to_screen(self):
        # Seed 12. A peer already showing the request gives up its buttons.
        self.regression("claude", "peer ask timeout-answer")

    def test_reconnected_driver_hands_answer_to_screen(self):
        # Seed 13. Reconnecting during grace replaces the driver, not the timer.
        self.regression("claude", "optional lost-answer")

    def test_claimed_question_behind_another_one(self):
        # Seed 73522. The follow-up comes back after the other is answered.
        self.regression("agy", "optional lost-answer multi answer answer")

    def test_stop_while_already_checking(self):
        # Seed 8. The checking snapshot has already removed stop, it waits.
        self.regression("codex", "start before-stop")

    def test_answer_while_already_checking(self):
        # Seed 28. Answer comes back in the same lifetime.
        self.regression("codex", "ask before-answer")

    def test_sequences(self):
        seed = os.environ.get("HERDR_LINK_SEED")
        seeds = [int(seed)] if seed is not None else range(int(os.environ.get("HERDR_LINK_SEQUENCES", 5000)))

        async def exercise():
            with ExitStack() as stack:
                lab = Sandbox(stack)
                failures = {}
                for n in seeds:
                    agent, events = generate(n)
                    try:
                        await run(lab, agent, events)
                    except Violation as exc:
                        if exc.rule not in failures:
                            trace = await reduce_trace(lab, agent, events, exc.rule)
                            failures[exc.rule] = f"HERDR_LINK_SEED={n} {agent}: {' -> '.join(trace)}\n{exc}"
                    except Exception as exc:
                        raise AssertionError(f"HERDR_LINK_SEED={n} {agent}: {events}") from exc
                if failures:
                    self.fail("\n".join(failures.values()))

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
