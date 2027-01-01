"""Provider handoffs. Invented panes and messages, private real ledger and arbiter."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import arbiter
from actions import Action
from backend import ABILITIES, Answer, Option, Question, Queued, Request, Uncertain
from engines import Change, Engines
from feeds import Feeds
import herdr
from inbox import Inbox
from ledger import Ledger
import prompts
from readers import Reader
import sessions
from sessions import SCREEN, PROVIDERS, target
import trouble
from wire import Reject, action, now

TID = "term_garden"
ASK = Request("review", "approval", (Question("permission", "Water plants?", (
    Option("once", "Once", "accept"), Option("later", "Later", "reject"))),))


class FakeBackend:
    def __init__(self, pane):
        self.target = pane
        self.conversation = pane.session_id or "garden"
        self.state, self.turn = "idle", None
        self.can = ABILITIES
        self.requests, self.queued, self.echoes = {}, (), {}
        self.calls = []
        self.after_write = self.refusal = None

    async def call(self, kind, *params):
        if self.refusal:
            raise self.refusal
        self.calls.append((kind, *params))
        if self.after_write:
            self.after_write()

    async def send(self, text, files, nonce):
        await self.call("send", text, files, nonce)

    async def answer(self, request_id, answers):
        await self.call("answer", request_id, answers)

    async def stop(self, turn):
        await self.call("stop", turn)

    async def set_engine(self, model, effort):
        await self.call("engine", model, effort)


class FakeProvider:
    def __init__(self, changed):
        self.changed = changed
        self.backends = {}
        self.unavailable = {}
        self.updates = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    def update(self, targets):
        self.updates.append(dict(targets))
        for tid in self.backends.keys() - targets.keys():
            self.backends.pop(tid)
            self.changed(tid)
        for tid, value in targets.items():
            if tid not in self.backends or self.backends[tid].target != value:
                self.backends[tid] = FakeBackend(value)
            self.changed(tid)

    def drop(self):
        self.backends.pop(TID, None)
        self.changed(TID)

    def attach(self, backend):
        self.unavailable.pop(TID, None)
        self.backends[TID] = backend
        self.changed(TID)


class Bridge:
    def __init__(self, root):
        self.loop = asyncio.get_running_loop()
        self.phone = self.serial = 1
        self.stop = asyncio.Event()
        self.acting = set()
        self.locks = {}
        self.feeds = Feeds(self)
        self.crews = SimpleNamespace(counts=lambda p: {}, refresh=asyncio.Event())
        self.engines = Engines(self)
        self.engines.models = AsyncMock(return_value=[dict(model="sun", label="Sun", efforts=["low"])])
        self.inbox = Inbox(self)
        self.inbox.live.set()
        self.files = SimpleNamespace(call=self.io, claim=self.files_claim, release=self.files_release)
        self.tokens = set()
        self.messages = []
        self.at_reserve = self.at_complete = None
        with patch.dict(os.environ, HERDR_LINK_STATE=str(root)):
            self.ledger = Ledger()

    def files_claim(self, tokens, nonce):
        self.tokens.add(nonce)
        return [("flower.png", "image/png")]

    def files_release(self, nonce):
        self.tokens.remove(nonce)

    async def io(self, fn, *args, **kw):
        return fn(*args, **kw)

    slow = io

    def lock(self, kind, tid):
        return self.locks.setdefault((kind, tid), asyncio.Lock())

    def send(self, message, **kwargs):
        self.messages.append(message)

    def tell_dropped(self, method, *args):
        self.lost = [*getattr(self, "lost", ()), getattr(self.ledger, method)(*args)]

    async def persist(self, method, *args):
        if method == "complete" and self.at_complete:
            self.at_complete()
        value = getattr(self.ledger, method)(*args)
        if method == "reserve" and self.at_reserve:
            self.at_reserve()
        return value


def scrolled(name):
    if name == "other":
        raw = "Something new\n\n  enter go on"
    else:
        raw = "\n".join(json.loads((HERE / "prompt_screens/scrolled-codex.json").read_text())[name])
    return prompts.Screen(re.sub(r"\x1b\[[0-9;]*m", "", raw), raw, 120, 40, False)


def pane(kind="codex", status="idle", sid="garden"):
    return herdr._panes(dict(panes=[dict(terminal_id=TID, pane_id="p", agent=kind, cwd="/garden",
                                        agent_status=status,
                                        agent_session=dict(kind="id", value=sid) if sid else None)]))[TID]


class Preparation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(arbiter, "directory", return_value=self.root))
        self.enterContext(patch.dict(os.environ, HERDR_LINK_STATE=str(self.root)))
        self.shell = dict(pid=17, name="wrapper", argv=["wrapper"], started_at=1)
        self.child = dict(pid=19, name="node", argv=["/bin/node", "/opt/Claude-Code.EXE"], started_at=2)
        self.info = dict(foreground_process_group_id=17, shell_pid=12,
                         foreground_processes=[self.shell, self.child])
        self.process = self.enterContext(patch.object(herdr, "process", return_value=self.info))

    def test_foreground_child_owns_the_target(self):
        for agent, proc in (("claude", self.child), ("agy", dict(self.child, argv0="/opt/antigravity-cli")),
                            ("codex", dict(self.child, argv=["bun", "/opt/codex", "--remote", "unix://"]))):
            with self.subTest(agent=agent):
                self.info["foreground_processes"] = [self.shell, proc]
                value, marker = sessions.prepare(pane(agent))
                with marker:
                    self.assertEqual((value.pid, value.group, value.argv, value.started_at),
                                     (19, 17, tuple(proc["argv"]), 2))

    def test_what_an_assistant_starts_is_no_second_one(self):
        # As Herdr 0.9.5 lists them, the newest first.
        claude = dict(pid=17, name="claude.exe", argv0="claude", argv=["claude", "--resume", "x"], started_at=1)
        newborn = dict(pid=31, name="claude.exe", argv0="", argv=[])
        search = dict(pid=32, name="claude.exe", argv0="rg", argv=["rg", "--files"])
        awake = dict(pid=33, name="caffeinate", argv0="caffeinate", argv=["caffeinate", "-i"])
        for others in ([newborn], [search], [newborn, awake], [search, newborn, awake]):
            info = dict(foreground_process_group_id=17, shell_pid=12, foreground_processes=[*others, claude])
            self.assertEqual(herdr.assistants("claude", info), [claude])
            self.assertEqual(sessions.foreground_agent(pane("claude"), info), (17, claude))
        # Codex from npm: the leader is a script, its child the program.
        node = dict(pid=17, name="node", argv0="node", argv=["node", "/opt/bin/codex"])
        child = dict(pid=18, name="codex", argv0="/opt/codex", argv=["/opt/codex"])
        for order in ([child, node], [node, child]):
            info = dict(foreground_process_group_id=17, shell_pid=12, foreground_processes=order)
            self.assertEqual(herdr.assistants("codex", info), [node, child])
        # Only a name, and nobody better. A real other program is still none.
        info = dict(foreground_process_group_id=17, shell_pid=12, foreground_processes=[newborn])
        self.assertEqual(herdr.assistants("claude", info), [newborn])
        info["foreground_processes"] = [awake]
        with self.assertRaisesRegex(Reject, "changed"):
            herdr.foreground(pane("claude"), info)

    async def test_ambiguous_process_and_failed_publish_retry_without_a_snapshot(self):
        ready = asyncio.Event()

        class Flaky(FakeProvider):
            attempts = 0

            def update(self, targets):
                if targets:
                    self.attempts += 1
                    if self.attempts == 1:
                        raise OSError()
                    ready.set()
                super().update(targets)

        ambiguous = dict(self.info, foreground_processes=[self.child, dict(self.child, pid=20)])
        self.process.side_effect = [ambiguous, self.info]
        self.enterContext(patch.dict(sys.modules, {"claude_link": SimpleNamespace(ClaudeLink=Flaky)}))
        worker = Bridge(self.root / "bridge")
        self.addCleanup(worker.ledger.close)
        worker.inbox.apply({TID: pane("claude")}, set())
        manager = worker.inbox.sessions
        task = asyncio.create_task(manager.serve("claude"))
        try:
            await asyncio.sleep(0)
            self.assertIsNone(manager.panes[TID].target)
            async with asyncio.timeout(6):
                await ready.wait()
            self.assertEqual(manager.providers["claude"].attempts, 2)
            self.assertEqual(self.process.call_count, 2)
            self.assertEqual(manager.panes[TID].driver.target.pid, 19)
        finally:
            worker.stop.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class Sessions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HERDR_LINK_STATE=str(self.root)))
        self.note = self.enterContext(patch.object(trouble, "note"))
        self.enterContext(patch.object(arbiter, "directory", return_value=self.root))
        self.enterContext(patch.object(herdr, "foreground", return_value=17))
        self.enterContext(patch.object(herdr, "process", side_effect=lambda p: {
            "foreground_processes": [dict(pid=17, name=p["kind"], argv=[p["kind"]], started_at=1.5)]}))
        self.enterContext(patch.object(herdr, "resolve", side_effect=lambda tid: self.p.copy()))
        self.api = self.enterContext(patch.object(herdr, "api", side_effect=AssertionError("unexpected screen I/O")))
        self.enterContext(patch.dict(sys.modules, {module: SimpleNamespace(**{name: FakeProvider})
                                                 for module, name, _ in PROVIDERS.values()}))
        self.p = pane()
        self.count = 0
        self.w, self.provider = await self.open("phone")
        self.b = self.provider.backends[TID]
        self.s = self.w.inbox.sessions.panes[TID]

    async def open(self, name, kind="codex"):
        worker = Bridge(self.root / name)
        self.addCleanup(worker.ledger.close)
        worker.inbox.apply({TID: self.p.copy()}, set())
        manager = worker.inbox.sessions
        job = asyncio.create_task(manager.serve(kind))

        async def close():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)

        self.addAsyncCleanup(close)
        await asyncio.sleep(0)
        provider = manager.providers[kind]
        self.assertIn(TID, provider.backends)
        return worker, provider

    def card(self, worker=None):
        inbox = (worker or self.w).inbox
        return inbox.card(TID, inbox.panes[TID])

    def op(self, kind, worker=None, **extra):
        worker = worker or self.w
        self.count += 1
        data = dict(type=kind, id=TID, nonce=f"flower_{self.count:04}")
        card = self.card(worker)
        if kind in ("send", "engine.set"):
            data.update(agent=card["agent"], key=card["key"])
        if kind == "send":
            data.update(text="water", madeAt=now(), mode="submit")
        if kind == "answer":
            prompt = card["prompt"]
            data.update(prompt=prompt["id"], fp=prompt["fp"])
            if not extra:
                data.update(option="1")
        if kind == "engine.set":
            data.update(model="sun", effort="low")
        data.update(extra)
        return (Change if kind == "engine.set" else Action)(worker, action(data))

    def change(self):
        self.provider.changed(TID)

    def cycle(self):
        self.provider.drop()
        self.provider.attach(self.b)

    async def claude(self):
        self.p = pane("claude")
        herdr.process.return_value["foreground_processes"][0].update(name="claude", argv=["claude"])
        w, provider = await self.open("claude", "claude")
        b = provider.backends[TID]
        b.held, b.plain = False, lambda text: text[0] == "$" or "/" in text[1:]
        return w, b

    async def test_what_claude_did_not_take_is_typed_in_the_same_action(self):
        w, b = await self.claude()
        b.refusal = Reject("terminal")
        for extra in ({}, dict(files=["f_" + "0" * 32])):
            op = self.op("send", w, **extra)
            seen = []

            async def typed(p):
                seen.append((op.driver is SCREEN, op.issued, op.text_issued, op.nonce in w.feeds.sent, op.nonce in w.tokens))

            with patch.object(op, "send", AsyncMock(side_effect=typed)):
                self.assertEqual((await op.execute())["status"], "delivered")
            self.assertEqual(seen, [(True, False, False, False, False)])
        # A refusal by the keys is final, and shows what is on the screen.
        op = self.op("send", w)
        with patch.object(op, "send", AsyncMock(side_effect=Reject("bottom"))) as keys:
            self.assertEqual((await op.execute())["status"], "rejected")
            keys.assert_awaited_once()
        for refusal, status in ((Reject("unavailable"), "rejected"), (Uncertain(), "unknown")):
            b.refusal = refusal
            op = self.op("send", w)
            with patch.object(op, "send", AsyncMock()) as keys:
                self.assertEqual((await op.execute())["status"], status)
                keys.assert_not_awaited()

    async def test_a_page_of_the_phones_own_command_stays_its_own(self):
        w, b = await self.claude()
        box, idle = w.inbox, b.can
        rail = "▔" * 80
        half = prompts.Screen(rail + "\n  Settings  Status   Config   Usage   Stats", "", 80, 40, False)
        keys = replace(half, text=half.text + "\n\n  Loading usage…\n\n  ←/→ to switch · esc to close")
        # Longer than the window: no keys in sight, and a sentence that begins like an answer.
        full = replace(half, text=half.text + "\n\n  12% used\n  What's contributing to your usage?\n"
                       "  No attribution data yet\n  Usage:   0 input, 0 output")
        editor = replace(half, text="─" * 80 + "\n❯ /usage\n" + "─" * 80 + "\n  ? for shortcuts")

        def look(view, appearance):
            box.observe(box.panes[TID], None, view is not editor, (appearance, 1, False), view)

        def mine():
            card = self.card(w)
            self.assertTrue(card.get("menu"))
            self.assertTrue(card.get("page"))
            self.assertNotEqual(card["state"], "needs_you")
            return card["page"]

        for state in ("idle", "working"):
            with self.subTest(state=state):
                self.p = pane("claude", state)
                self.p.update(sequence=1, completion_seq=5)
                box.apply({TID: self.p.copy()}, set())
                b.state, b.turn, b.can = state, "t" if state == "working" else None, idle
                w.inbox.sessions.providers["claude"].changed(TID)
                box.command(box.panes[TID], "/usage")
                look(editor, "main")
                # Half painted it asks for nothing yet. Then Claude itself reports that it waits.
                look(half if state == "idle" else editor, "main")
                self.assertNotEqual(self.card(w)["state"], "needs_you")
                b.state, b.can = "needs_you", idle - {"requests", "send", "files", "engine"}
                w.inbox.sessions.providers["claude"].changed(TID)
                look(keys, "page")
                page = mine()
                # The command is a short turn of its own below the page.
                for status, sequence, done in (("working", 2, 5), ("done", 3, 6)):
                    self.p.update(agent_status=status, sequence=sequence, completion_seq=done)
                    box.apply({TID: self.p.copy()}, set())
                    b.state, b.can = "idle", idle
                    w.inbox.sessions.providers["claude"].changed(TID)
                    look(full, "page")
                    self.assertEqual(mine(), page)
                # Another panel in its place is not the page of that command.
                look(replace(keys, text=rail + "\n  Garden\n\n  Pears\n\n  ←/→ to switch · esc to close"), "other")
                self.assertNotIn(TID, box.menus)
                self.assertNotIn("page", self.card(w))
                look(editor, "main")

    async def test_a_page_nobody_remembers(self):
        """Its command is forgotten: a turn that began late, a new connection, a window of another size."""
        w, b = await self.claude()
        box = w.inbox
        view = prompts.Screen("▔" * 80 + "\n  Settings  Status   Config   Usage   Stats\n\n  12% used\n"
                              "  What's contributing to your usage?\n  Usage:   0 input, 0 output", "", 80, 40, False)

        def look(appearance="page"):
            box.observe(box.panes[TID], None, True, (appearance, 1, False), view)

        def mine(state):
            card = self.card(w)
            self.assertEqual((card["state"], card.get("menu"), bool(card.get("page"))), (state, True, True))

        def change(status, sequence, done):
            self.p.update(agent_status=status, sequence=sequence, completion_seq=done)
            box.apply({TID: self.p.copy()}, set())
            b.state, b.turn = "working" if status == "working" else "idle", "t" if status == "working" else None
            w.inbox.sessions.providers["claude"].changed(TID)

        self.p = pane("claude", "idle")
        change("done", 1, 5)
        look()
        mine("done")
        box.commands[TID] = *box.commands[TID][:3], 0, 0  # long ago
        change("working", 2, 5)
        self.assertNotEqual(self.card(w)["state"], "needs_you")
        look()
        mine("working")
        change("done", 3, 6)
        look()
        mine("done")
        box.invalidate(TID)
        self.assertNotEqual(self.card(w)["state"], "needs_you")
        look("another width")
        look("and another")
        mine("done")

    async def test_a_stop_at_the_mac_during_a_send_does_not_wait(self):
        w, b = await self.claude()
        op = self.op("send", w)

        def stop():
            b.held, b.can, b.refusal = True, ABILITIES - {"send", "files", "engine"}, Reject("terminal")
            w.inbox.sessions.providers["claude"].changed(TID)

        w.at_reserve = stop
        start = asyncio.get_running_loop().time()
        with patch.object(op, "send", AsyncMock()) as keys:
            self.assertEqual((await op.execute())["status"], "delivered")
            keys.assert_awaited_once()
        self.assertLess(asyncio.get_running_loop().time() - start, 1)

    async def test_a_text_that_only_begins_like_a_command(self):
        w, b = await self.claude()
        session = w.inbox.sessions.panes[TID]
        for text, direct in (("$20 is much", True), ("/garden/plan.txt is wet", True), ("/clear", False), ("!ls", False)):
            self.assertIs(session.reserve(self.op("send", w, text=text)) is SCREEN, not direct, text)
        del b.plain
        self.assertIs(session.reserve(self.op("send", w, text="$20 is much")), SCREEN)
        self.assertIs(self.s.reserve(self.op("send", text="$skill")), SCREEN)

    async def test_status_updates_and_optional_providers(self):
        original = self.s.driver
        for status in ("working", "blocked", "done", "idle", "unknown"):
            self.w.inbox.apply({TID: pane(status=status)}, set())
            value = self.provider.updates[-1][TID]
            self.assertEqual(value.agent_status, status if status != "unknown" else "")
            self.assertEqual(value, self.b.target)
            self.assertIs(self.s.driver, original)
        self.assertEqual((value.session_id, value.pid, value.group, value.argv), ("garden", 17, 17, ("codex",)))
        self.assertIsNone(target(dict(self.p, codex_watch=True)).session_id)
        for kind in ("claude", "agy"):
            self.p = pane(kind)
            worker, provider = await self.open(kind, kind)
            self.assertEqual((await self.op("send", worker).execute())["status"], "delivered")
            self.assertEqual(provider.backends[TID].calls[0][0], "send")
            worker.inbox.apply({}, set())
            self.assertFalse(provider.backends)
        self.w.inbox.apply({TID: pane("agy")}, set())
        with patch("sessions.importlib.import_module", side_effect=RuntimeError):
            await self.w.inbox.sessions.serve("agy")
        self.assertIs(self.w.inbox.sessions.panes[TID].driver, SCREEN)

    async def test_ability_by_ability(self):
        self.b.turn = "run"
        self.b.state = "working"
        self.b.queued = (Queued("q", "seed", "flower_01"),)
        for ability in sorted(ABILITIES):
            with self.subTest(ability=ability):
                self.b.can = frozenset([ability])
                self.b.requests = {ASK.id: ASK} if ability in ("requests", "answer") else {}
                self.change()
                card = self.card()
                self.assertEqual(card["turn"], "working" if ability == "turn" else "idle")
                self.assertEqual("prompt" in card, ability == "requests")
                self.assertEqual(self.s.queued, self.b.queued if ability == "queue" else ())
                self.assertNotIn("queued", card)
                if ability == "requests":
                    self.assertEqual((await self.op("answer").execute())["code"], "unavailable")
                for action_kind in ("send", "engine.set", "stop"):
                    op = self.op(action_kind)
                    if action_kind.split(".")[0] == ability:
                        self.assertEqual((await op.execute())["status"], "delivered")
                    else:
                        self.assertIs(self.s.reserve(op), SCREEN)
                        self.w.engines.changes.discard(op)
                files = self.op("send", files=["f_" + "0"*32])
                self.assertIs(self.s.reserve(files), SCREEN)
        self.assertEqual(sorted(c[0] for c in self.b.calls), ["engine", "send", "stop"])
        self.b.can = frozenset({"requests", "answer"})
        self.b.requests = {ASK.id: ASK}
        self.change()
        self.assertEqual((await self.op("answer").execute())["status"], "delivered")
        self.assertEqual(self.b.calls[-1], ("answer", ASK.id, (Answer("permission", ("once",)),)))
        self.api.assert_not_called()

    async def test_unavailable_is_local(self):
        self.assertEqual(self.s.unavailable, "")
        self.provider.unavailable[TID] = "older version"
        self.provider.drop()
        self.assertIs(self.s.driver, SCREEN)
        self.assertEqual(self.s.unavailable, "older version")
        self.assertNotIn("unavailable", self.card())
        self.assertNotIn("older version", str(self.card()))
        self.provider.unavailable[TID] = "offline"
        self.change()
        self.assertEqual(self.s.unavailable, "offline")
        self.provider.attach(self.b)
        self.assertEqual(self.s.unavailable, "")

    async def test_failed_snapshot_retries_even_with_a_prepared_target(self):
        ready = asyncio.Event()
        update = self.provider.update

        def fail_once(targets):
            self.provider.update = recovered
            raise OSError()

        def recovered(targets):
            update(targets)
            ready.set()

        self.provider.update = fail_once
        self.w.inbox.apply({TID: pane(status="working")}, set())
        self.assertIs(self.s.driver, SCREEN)
        async with asyncio.timeout(4):
            await ready.wait()
        self.assertIsNot(self.s.driver, SCREEN)
        self.assertEqual(self.provider.updates[-1][TID].agent_status, "working")

    def fallback_clock(self):
        self.tick = 100
        self.enterContext(patch.object(sessions, "time", SimpleNamespace(
            monotonic=lambda: self.tick, time=lambda: self.tick)))
        self.timer = self.enterContext(patch.object(self.w.loop, "call_later", side_effect=lambda *a: Mock()))

    def fire(self, delay):
        after, callback, *args = self.timer.call_args.args
        self.assertAlmostEqual(after, delay, delta=.01)
        self.tick += after
        callback(*args)

    async def test_fallback_waits_and_only_changes_wake_the_inbox(self):
        self.fallback_clock()
        inbox = self.w.inbox
        self.provider.drop()
        inbox.changed.clear()
        inbox.resync.clear()
        self.tick += 9
        self.assertNotIn("fallback", self.card())
        self.change()
        self.assertFalse(inbox.changed.is_set())
        self.tick -= 9
        self.fire(10)
        self.assertTrue(inbox.changed.is_set())
        self.assertEqual(self.card()["fallback"], "reconnecting")
        inbox.changed.clear()
        self.change()
        self.assertFalse(inbox.changed.is_set() or inbox.resync.is_set())
        self.assertEqual(self.timer.call_count, 1)
        self.w.conn, self.w.route = 1, {}
        inbox.publish(force=True, stale=True)
        self.assertNotIn("fallback", self.w.messages[-1]["sessions"][0])
        self.provider.attach(self.b)
        self.assertNotIn("fallback", self.card())
        self.assertTrue(inbox.changed.is_set())
        self.api.assert_not_called()

    async def test_backend_trouble_only_on_loss_or_sustained_absence(self):
        self.fallback_clock()
        self.provider.drop()
        self.change()
        self.fire(10)
        self.assertEqual(self.note.call_count, 1)
        self.assertEqual(self.note.call_args.args[:2], ("backend", "lost"))
        self.assertEqual(self.note.call_args.kwargs["agent"], "codex")
        inbox = self.w.inbox
        inbox.apply({TID: pane("agy")}, set())
        self.card()
        self.assertEqual(self.note.call_count, 1)
        self.fire(10)
        self.card()
        self.card()
        self.assertEqual(self.note.call_count, 2)
        self.assertEqual(self.note.call_args.args[:2], ("backend", "missing"))
        self.assertEqual(self.note.call_args.kwargs["waited"], 10)

    async def test_fallback_uses_ordinary_send_and_hides_questions(self):
        self.fallback_clock()
        self.b.can = frozenset({"turn", "requests"})
        for attr, value in (("soon", {"send"}), ("checking", True)):
            setattr(self.b, attr, value)
            self.change()
            self.tick += 12
            self.assertIsNot(self.s.reserve(self.op("send")), SCREEN)
            self.assertNotIn("fallback", self.card())
            delattr(self.b, attr)
        self.change()
        self.assertIs(self.s.reserve(self.op("send")), SCREEN)
        self.fire(10)
        self.assertEqual(self.card()["fallback"], "terminal")
        self.b.requests = {ASK.id: ASK}
        self.change()
        self.assertNotIn("fallback", self.card())
        self.b.requests.clear()
        self.change()
        self.assertNotIn("fallback", self.card())
        self.fire(10)
        self.assertEqual(self.card()["fallback"], "terminal")
        self.provider.drop()
        self.w.inbox.dialogs.add(TID)
        self.assertNotIn("fallback", self.card())
        self.w.inbox.dialogs.clear()
        self.assertNotIn("fallback", self.card())
        self.fire(10)
        self.assertEqual(self.card()["fallback"], "reconnecting")
        self.w.inbox.live.clear()
        self.assertNotIn("fallback", self.card())

    async def test_scrolling_up_at_the_mac_is_no_request(self):
        # Real Codex: a wheel over the conversation changes the footer, and
        # nothing asks. The same goes for any page that somebody opens there.
        view = scrolled("browse")
        for state in ("working", "idle"):
            self.w.inbox.apply({TID: pane(status="working" if state == "working" else "done")}, set())
            self.b.state = state
            self.change()
            before = self.card()["state"]
            self.s.observe(self.w.inbox.panes[TID], None, True, ("a", "", False), view)
            card = self.card()
            self.assertEqual((card["state"], before), (before, "working" if state == "working" else "done"))
            self.assertNotIn("screen", card)
            self.assertIn(TID, self.w.inbox.dialogs)  # keys still belong to that page
            self.s.observe(self.w.inbox.panes[TID], None, False, ("b", "", False), scrolled("rest"))
            self.assertEqual(self.card()["state"], before)

    async def test_what_only_the_screen_can_ask_still_needs_you(self):
        def covered(**change):
            self.w.inbox.apply({TID: pane(**change)}, set())
            self.s.observe(self.w.inbox.panes[TID], None, True, ("a", "", False), scrolled("other"))
            state = self.card()["state"]
            self.w.inbox.dialogs.clear()
            return state

        self.b.state = "working"
        self.change()
        self.assertEqual(covered(status="working"), "working")
        self.assertEqual(covered(status="blocked"), "needs_you")   # Herdr sees a request
        self.b.terminal_request = True
        self.change()
        self.assertEqual(covered(status="working"), "needs_you")   # Codex left one to the terminal
        self.b.terminal_request = False
        self.b.can = ABILITIES - {"requests"}
        self.change()
        self.w.inbox.apply({TID: pane(status="working")}, set())
        self.s.observe(self.w.inbox.panes[TID], None, True, ("a", "", False), scrolled("other"))
        self.assertEqual(self.card()["state"], "needs_you")        # requests don't come over the link

    async def test_browsing_without_a_direct_link(self):
        for status, state in (("working", "working"), ("done", "done")):
            self.w.inbox.apply({TID: pane(status=status)}, set())
            self.provider.drop()
            p = self.w.inbox.panes[TID]
            self.s.observe(p, None, True, ("a", "", False), scrolled("browse"))
            self.assertEqual(self.card()["state"], state)
            self.s.observe(p, None, True, ("b", "", False), scrolled("other"))
            self.assertEqual(self.card()["state"], "needs_you")
            self.s.observe(p, None, False, ("c", "", False), scrolled("rest"))
            self.assertEqual(self.card()["state"], state)

    async def test_reopen_needs_positive_evidence_and_an_old_enough_process(self):
        self.fallback_clock()
        inbox = self.w.inbox
        provider = FakeProvider(lambda tid: inbox.sessions.changed("claude", tid))
        inbox.sessions.providers["claude"] = provider
        inbox.apply({TID: pane("claude")}, set())
        session = inbox.sessions.panes[TID]
        session.target = replace(target(session.pane), started_at=95)
        del provider.unavailable
        provider.changed(TID)
        self.assertNotIn("fallback", self.card())
        self.fire(10)
        self.assertEqual(self.card()["fallback"], "terminal")
        provider.unavailable = {TID: "reopen"}
        inbox.changed.clear()
        provider.changed(TID)
        self.assertFalse(inbox.changed.is_set())
        self.fire(15)
        self.assertTrue(inbox.changed.is_set())
        self.assertEqual(self.card()["fallback"], "reopen")
        inbox.changed.clear()
        provider.unavailable.clear()
        provider.changed(TID)
        self.assertTrue(inbox.changed.is_set())
        self.assertEqual(self.card()["fallback"], "terminal")
        provider.attach(FakeBackend(session.target))
        provider.unavailable[TID] = "reopen"
        provider.drop()
        self.fire(10)
        self.assertEqual(self.card()["fallback"], "reconnecting")

    async def test_fallback_skips_startup_and_cancels_when_replaced(self):
        self.fallback_clock()
        inbox = self.w.inbox
        for p in (dict(pane("agy"), launch_pending=True), pane("agy", status="blocked"),
                  pane("agy", status="stopped"), pane("shell", sid=None)):
            inbox.apply({TID: p}, set())
            self.assertNotIn("fallback", self.card())
            self.tick += 20
            self.assertNotIn("fallback", self.card())
        inbox.apply({TID: pane("agy")}, set())
        self.assertNotIn("fallback", self.card())
        timer = inbox.sessions.panes[TID].hint_timer
        inbox.apply({}, set())
        timer.cancel.assert_called_once()
        inbox.changed.clear()
        self.tick += 12
        self.assertFalse(inbox.changed.is_set())

    async def test_unavailable_provider_leaves_a_terminal_hint(self):
        self.fallback_clock()
        inbox = self.w.inbox
        inbox.apply({TID: pane("agy")}, set())
        self.assertNotIn("fallback", self.card())
        with patch("sessions.importlib.import_module", side_effect=ImportError):
            await inbox.sessions.serve("agy")
        self.assertIsNotNone(inbox.sessions.panes[TID].hint_timer)
        self.fire(10)
        self.assertEqual(self.card()["fallback"], "terminal")

    async def test_brief_question_interrupts_the_ten_seconds_between_cards(self):
        self.fallback_clock()
        self.provider.drop()
        self.tick += 9
        self.w.inbox.observe(self.p, None, True, ("question", 1, False))
        self.w.inbox.observe(self.p, None, False, ("closed", 2, False))
        self.tick += 2
        self.assertNotIn("fallback", self.card())

    async def test_reservation_and_replay(self):
        for kind in ("send", "files", "answer", "stop", "engine.set"):
            for point in ("before", "reserved", "written", "uncertain", "result"):
                with self.subTest(kind=kind, point=point):
                    self.b.turn = "run" if kind == "stop" else None
                    self.b.requests = {}
                    if kind == "answer":
                        req = replace(ASK, id=f"ask-{self.count}")
                        self.b.requests[req.id] = req
                    self.change()
                    op = self.op("send", files=["f_"+"a"*32]) if kind == "files" else self.op(kind)
                    calls = len(self.b.calls)
                    if point == "before":
                        self.cycle()
                    self.w.at_reserve = self.cycle if point == "reserved" else None
                    self.w.at_complete = self.cycle if point == "result" else None

                    def uncertain():
                        self.cycle()
                        raise Uncertain

                    self.b.after_write = {"written": self.cycle, "uncertain": uncertain}.get(point)
                    reply = await op.execute()
                    self.assertEqual(reply["status"], {"reserved": "rejected", "uncertain": "unknown"}.get(point, "delivered"))
                    self.assertEqual(len(self.b.calls), calls + int(point != "reserved"))
                    if kind == "files":
                        self.assertEqual(op.nonce in self.w.tokens, point != "reserved")
                        if point != "reserved":
                            self.assertEqual(self.b.calls[-1], ("send", "water", ("flower.png",), op.nonce))
                    self.provider.drop()
                    self.assertEqual(await type(op)(self.w, op.data).execute(), reply)
                    self.provider.attach(self.b)
                    self.assertEqual(await type(op)(self.w, op.data).execute(), reply)
                    self.assertEqual(len(self.b.calls), calls + int(point != "reserved"))
        self.api.assert_not_called()

    async def test_queued_engine_and_loss(self):
        for loss in (False, True):
            self.b.turn = "run"
            self.b.state = "working"
            self.change()
            op = self.op("engine.set")
            task = asyncio.create_task(op.execute())
            async with asyncio.timeout(1):
                while op.tid not in self.w.engines.waiting:
                    await asyncio.sleep(0)
            self.assertEqual(self.w.messages[-1]["status"], "queued")
            self.assertEqual(self.card()["engine"]["next"], op.wanted)
            if loss:
                self.cycle()
            self.b.turn = None
            self.b.state = "idle"
            self.change()
            reply = await asyncio.wait_for(task, 1)
            self.assertEqual(reply["status"], "rejected" if loss else "delivered")
        self.assertEqual(self.b.calls, [("engine", "sun", "low")])
        self.api.assert_not_called()

    async def test_queued_engine_waits_through_request(self):
        self.b.turn, self.b.state = "run", "working"
        self.change()
        op = self.op("engine.set")
        task = asyncio.create_task(op.execute())
        async with asyncio.timeout(1):
            while op.tid not in self.w.engines.waiting:
                await asyncio.sleep(0)
            self.b.requests = {ASK.id: ASK}
            self.change()
            while op.retry.is_set():
                await asyncio.sleep(0)
            self.assertFalse(task.done())
            self.assertEqual((await self.op("answer").execute())["status"], "delivered")
            self.b.turn, self.b.state, self.b.requests = None, "idle", {}
            self.change()
            self.assertEqual((await task)["status"], "delivered")
        self.assertEqual([call[0] for call in self.b.calls], ["answer", "engine"])

    async def test_screen_reserved_first(self):
        for kind in ("send", "stop", "answer", "engine.set"):
            with self.subTest(kind=kind):
                self.provider.drop()
                if kind == "answer":
                    self.w.inbox.prompts[TID] = dict(id="checked", fp="plane")
                op = self.op(kind)
                self.w.at_reserve = self.cycle
                method = "screen_change" if kind == "engine.set" else kind
                with patch.object(op, method, AsyncMock(side_effect=Reject("busy"))) as screen:
                    result = await op.execute()
                self.assertEqual(result["code"], "busy")
                screen.assert_awaited_once()
                self.assertIs(op.driver, SCREEN)
                self.assertFalse(self.b.calls)

    async def test_focus_changes_the_action_but_not_the_wait(self):
        self.provider.drop()
        def shown(appearance, fp, change):
            parsed = SimpleNamespace(prompt=dict(fp=fp, kind="choice"))
            self.w.inbox.observe(self.p, parsed, True, (appearance, change, False))
            return self.card()["prompt"]
        first = shown("a", "first", 1)
        moved = shown("a", "second", 2)
        again = shown("b", "second", 2)
        self.assertNotEqual(first["id"], moved["id"])
        self.assertNotEqual(first["fp"], moved["fp"])
        self.assertTrue(first.get("waitID"))
        self.assertEqual(first["waitID"], moved["waitID"])
        self.assertNotEqual(moved["waitID"], again["waitID"])

    async def test_request_ownership_and_stale_buttons(self):
        inbox = self.w.inbox
        self.provider.drop()
        parsed = SimpleNamespace(prompt=dict(fp="sky", kind="choice"))
        inbox.observe(self.p, parsed, True, ("appearance", 1, False))
        old = self.op("answer")
        self.b.requests = {ASK.id: ASK}
        self.provider.attach(self.b)
        shown = self.card()["prompt"]
        self.assertEqual(shown["assurance"], "bound")
        self.assertNotIn(TID, inbox.prompts)
        inbox.observe(self.p, parsed, True, ("appearance", 1, False))
        self.assertEqual(self.card()["prompt"], shown)
        self.assertEqual((await old.execute())["code"], "prompt_changed")
        self.assertEqual((await self.op("send").execute())["code"], "prompt_pending")
        self.assertEqual((await self.op("answer", option="3").execute())["code"], "invalid")
        self.assertEqual((await self.op("answer", text="water").execute())["code"], "invalid")
        self.cycle()
        self.assertEqual(self.card()["prompt"], shown)
        stale = self.op("answer")
        self.b.requests.clear()
        self.change()
        self.assertNotIn("prompt", self.card())
        self.assertEqual((await stale.execute())["code"], "prompt_changed")
        self.assertFalse(self.b.calls)
        self.api.assert_not_called()

    async def test_what_holds_it_up_comes_first(self):
        aside = replace(ASK, id="aside", kind="choice", optional=True, questions=(
            Question("fruit", "Which fruit?", (Option("a", "Apple"), Option("b", "Pear"))),))
        self.b.state = "needs_you"
        self.b.requests = {aside.id: aside}
        self.change()
        self.assertEqual(self.card()["prompt"]["title"], "Which fruit?")
        self.assertEqual((await self.op("send").execute())["status"], "delivered")
        self.b.requests = {aside.id: aside, ASK.id: ASK}
        self.change()
        self.assertEqual(self.card()["prompt"]["title"], "Water plants?")
        self.assertEqual((await self.op("send").execute())["code"], "prompt_pending")
        self.assertEqual((await self.op("answer").execute())["status"], "delivered")
        self.b.requests = {aside.id: aside}
        self.change()
        self.assertEqual(self.card()["prompt"]["title"], "Which fruit?")
        self.assertEqual([call[0] for call in self.b.calls], ["send", "answer"])

    async def test_optional_terminal_question_keeps_the_editor(self):
        self.b.state, self.b.terminal_request, self.b.terminal_optional = "needs_you", True, True
        self.change()
        self.assertEqual(self.card()["state"], "needs_you")
        self.assertIs(self.card().get("blocking"), False)
        self.assertFalse(self.s.fenced or self.s.locked)
        self.assertEqual((await self.op("send").execute())["status"], "delivered")

    async def test_terminal_blocker_precedes_optional_question(self):
        for timed in (True, False):
            with self.subTest(timed=timed):
                raw = dict(questions=[]) if timed else dict(item=dict(delivery="async", questions=[{}]))
                question = Question('["ask","fruit",0]', "Which fruit?", (Option("a", "Apple"),))
                aside = replace(ASK, id="cx_aside", kind="choice", questions=(question,), optional=True, raw=raw)
                self.b.state, self.b.requests = "needs_you", {aside.id: aside}
                self.change()
                shown = self.card()["prompt"]
                self.b.terminal_request, self.b.terminal_optional = True, False
                self.change()
                card = self.card()
                self.assertTrue(self.s.locked)
                self.assertFalse(self.s.fenced)
                self.assertNotIn("prompt", card)
                self.assertNotIn("screen", card)
                self.assertIs(card.get("blocking"), True)
                self.b.terminal_request = False
                self.change()
                self.assertEqual(self.card()["prompt"], shown)
                self.assertNotIn("blocking", self.card())

    async def test_terminal_only_question_has_neither_screen_guess_nor_preview(self):
        self.b.state, self.b.terminal_request = "needs_you", True
        self.change()
        inbox = self.w.inbox
        inbox.previews[TID] = ["private form"]
        self.assertEqual(self.card()["state"], "needs_you")
        self.assertNotIn("screen", self.card())
        self.assertFalse(self.s.fenced)
        parsed = SimpleNamespace(prompt=dict(fp="sky", kind="approval"))
        inbox.observe(self.p, parsed, True, ("appearance", 1, False))
        self.assertNotIn("prompt", self.card())
        self.b.requests = {ASK.id: ASK}
        self.change()
        self.assertEqual(self.card()["prompt"]["assurance"], "bound")

    async def test_a_bad_page_does_not_hide_another_request(self):
        big = replace(ASK, id="big", questions=(replace(ASK.questions[0], detail="x" * 5000),))
        self.b.requests = {big.id: big, ASK.id: ASK}
        self.change()
        self.assertEqual(self.card()["prompt"]["assurance"], "bound")
        self.assertEqual((await self.op("answer").execute())["status"], "delivered")
        self.assertEqual(self.b.calls[0][1], ASK.id)

    async def test_worker_on_the_bound_question(self):
        self.b.requests = {ASK.id: replace(ASK, subagent="helper")}
        self.change()
        self.assertIn("helper", self.card()["prompt"]["note"])

    async def test_plan_card_follows_turn_and_popup(self):
        from run_prompts import read
        self.b.can -= {"requests", "answer", "send", "files"}
        self.b.proposal = ("spring", "Pick pears")
        self.change()
        def show(name):
            self.w.inbox.observe(self.p, read("codex", name), True, ("appearance", 1, False))
            return self.card()["prompt"]
        shown = show("plan")
        self.assertEqual(shown["detail"], "Pick pears")
        self.assertEqual([o["id"] for o in shown["options"]], ["1", "2", "3"])
        old = self.op("answer")
        self.b.proposal = ("summer", "Pick pears")
        self.change()
        self.assertNotEqual(shown["id"], show("plan")["id"])
        with self.assertRaises(Reject):
            self.w.inbox.verify(old.data, self.p)
        # Another one stands above the popup: that one is shown, and that one is answered.
        other = show("plan46")
        self.assertEqual((other["detail"], len(other["options"])), ("Split the renderer and add a smoke test.", 3))
        self.b.proposal = None
        self.change()
        self.assertEqual([o["role"] for o in show("plan")["options"]], ["reject"])
        self.b.proposal = ("summer", "Split the renderer and add a smoke test.")
        self.change()
        self.assertEqual(len(show("plan46")["options"]), 3)
        self.b.checking = True
        self.change()
        self.assertEqual([o["role"] for o in show("plan")["options"]], ["reject"])

    async def test_a_question_it_cannot_show_is_the_screens(self):
        inbox = self.w.inbox
        big = replace(ASK, id="big", questions=(replace(ASK.questions[0], detail="x" * 5000),))
        parsed = SimpleNamespace(prompt=dict(fp="sky", kind="approval"))
        for requests in ({big.id: big}, {}):  # too large, or announced and never sent
            with self.subTest(requests=len(requests)):
                self.b.state, self.b.requests = "needs_you", requests
                self.change()
                self.assertEqual(self.card()["state"], "needs_you")
                self.assertFalse(self.s.pending or self.s.fenced)
                inbox.observe(self.p, parsed, True, ("appearance", 1, False))
                self.assertEqual(self.card()["prompt"]["fp"], "sky")
                self.assertIs(self.s.reserve(self.op("answer")), SCREEN)
                self.assertEqual((await self.op("send").execute())["code"], "prompt_pending")
                self.b.state, self.b.requests = "needs_you", {ASK.id: ASK}
                self.change()
                self.assertEqual(self.card()["prompt"]["assurance"], "bound")
                self.assertTrue(self.s.fenced)
        self.assertFalse(self.b.calls)

    async def test_what_nobody_sees_is_shown(self):
        def shown(detail, kind="approval", label="Once"):
            self.count += 1
            req = replace(ASK, id=f"ask-{self.count}")
            self.b.requests = {req.id: replace(req, kind=kind, questions=(replace(
                ASK.questions[0], detail=detail, options=(Option("a", label, "accept" if kind == "approval" else "neutral"),)),))}
            self.change()
            return self.card()["prompt"]
        for plain in ("rm *.txt", "echo 梨 é ñ", "git commit -m '👩\u200d🌾 ❤\ufe0f\u200d🔥'", "a\tb\nc"):
            prompt = shown(plain)
            self.assertEqual((prompt["detail"], prompt.get("warning")), (plain, None))
        for hidden, seen in (("rm \u202egpj.sh", "rm ⟨U+202E⟩gpj.sh"), ("cur\u200bl x", "cur⟨U+200B⟩l x"),
                             ("ls \U000e0072", "ls ⟨U+E0072⟩"), ("a\u200db", "a⟨U+200D⟩b"), ("a\u2800b", "a⟨U+2800⟩b")):
            prompt = shown(hidden)
            self.assertEqual(prompt["detail"], seen)
            self.assertIn("看不见", prompt["warning"])
            # The answer still names the question as the assistant asked it.
            self.assertEqual((await self.op("answer").execute())["status"], "delivered")
        self.assertEqual(shown("می\u200cخواهم", "choice")["detail"], "می\u200cخواهم")
        self.assertIn("⟨U+202E⟩", shown("ls", label="Yes\u202e")["options"][0]["label"])

    async def test_a_question_beside_the_work_says_so(self):
        self.b.requests = {ASK.id: replace(ASK, optional=True)}
        self.change()
        self.assertIs(self.card()["prompt"]["optional"], True)
        self.assertFalse(self.s.fenced)
        self.b.requests = {ASK.id: ASK}
        self.change()
        self.assertNotIn("optional", self.card()["prompt"])

    async def test_an_answer_that_did_not_take(self):
        clock = [1000.0]
        with patch.object(sessions.time, "monotonic", lambda: clock[0]):
            self.b.state, self.b.requests = "needs_you", {ASK.id: ASK}
            self.change()
            self.assertEqual((await self.op("answer").execute())["status"], "delivered")
            for wait, unshown in ((1, False), (7, True)):
                clock[0] += wait
                self.s.look_again(self.s.previous)
                self.assertNotIn("prompt", self.card())
                self.assertEqual((self.s.unshown, self.s.fenced), (unshown, not unshown))
            parsed = SimpleNamespace(prompt=dict(fp="sky", kind="approval"))
            self.w.inbox.observe(self.p, parsed, True, ("appearance", 1, False))
            self.assertEqual(self.card()["prompt"]["fp"], "sky")  # the screen has it
            self.b.state, self.b.requests = "idle", {}
            self.change()
            self.assertFalse(self.s.unshown or self.s.locked or "prompt" in self.card())

    async def test_an_answer_that_did_not_take_after_a_new_connection(self):
        clock = [1000.0]
        with patch.object(sessions.time, "monotonic", lambda: clock[0]):
            self.b.state, self.b.requests = "needs_you", {ASK.id: ASK}
            self.change()
            self.assertEqual((await self.op("answer").execute())["status"], "delivered")
            view = self.s.previous
            self.b.can = ABILITIES - {"send", "files", "answer", "stop", "engine"}
            self.change()
            self.b.can = ABILITIES
            self.change()
            self.assertTrue(self.s.fenced)
            clock[0] += 7
            self.s.look_again(view)
            self.assertEqual((self.s.unshown, self.s.fenced), (True, False))

    async def test_an_answered_question_behind_another_looks_again_too(self):
        beside, first = replace(ASK, id="beside", optional=True), replace(ASK, id="first")
        clock = [1000.0]
        with patch.object(sessions.time, "monotonic", lambda: clock[0]):
            self.b.requests = {beside.id: beside}
            self.change()
            self.assertEqual((await self.op("answer").execute())["status"], "delivered")
            view = self.s.previous
            clock[0] += 1
            self.b.requests = {beside.id: beside, first.id: first}
            self.change()
            loop = asyncio.get_running_loop()
            with patch.object(loop, "call_later", wraps=loop.call_later) as later:
                self.b.requests = {beside.id: beside}  # answered at the Mac, the other one is still open
                self.change()
            (delay, again, shown), = [c.args for c in later.call_args_list if c.args[1] == self.s.look_again]
            self.assertEqual((delay, shown), (5.5, view))
            self.assertTrue(self.s.pending)
            clock[0] += delay
            again(shown)
            self.assertTrue(self.s.unshown)

    async def test_the_answer_of_the_other_bridge(self):
        home, provider = await self.open("home")
        clock = [1000.0]
        with patch.object(sessions.time, "monotonic", lambda: clock[0]):
            self.b.state, self.b.requests = "needs_you", {ASK.id: ASK}
            self.change()
            other = provider.backends[TID]
            other.state, other.requests = "needs_you", {ASK.id: ASK}
            provider.changed(TID)
            self.assertIn("prompt", self.card(home))
            self.assertEqual((await self.op("answer").execute())["status"], "delivered")
            for wait, there in ((0, True), (2, True), (2, False)):
                clock[0] += wait
                home.inbox.apply({TID: self.p.copy()}, set())  # nothing has changed
                self.assertEqual("prompt" in self.card(home), there)

    async def test_an_announced_question_holds_up_messages(self):
        self.b.state, self.b.turn = "needs_you", "run"
        self.b.can = frozenset({"turn", "stop", "queue"})
        self.change()
        op = self.op("send")
        self.assertIs(self.s.reserve(op), SCREEN)
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            op.check_input()
        answer = Action(self.w, action(dict(type="answer", id=TID, nonce="flower_screen", prompt="p", fp="f", option="1")))
        answer.check_input()  # the screen may still answer it
        self.assertFalse(self.s.fenced)
        self.b.state, self.b.can = "working", ABILITIES
        self.change()
        op.check_input()

    async def test_numbers_of_rows_belong_to_one_conversation(self):
        self.b.echoes = {"flower_9999": "0:user"}
        self.change()
        self.assertEqual(self.s.echo("0:user"), "flower_9999")
        self.provider.drop()
        self.assertEqual(self.s.echo("0:user"), "flower_9999")  # only the connection went
        self.p = dict(pane(sid="orchard"), shown=True)
        self.w.inbox.apply({TID: self.p}, set())
        self.assertIs(self.w.inbox.sessions.panes[TID], self.s)
        self.assertIsNone(self.s.echo("0:user"))

    async def test_done_is_said_at_once_and_kept(self):
        def status(value):
            self.p = pane(status=value)
            self.w.inbox.apply({TID: self.p}, set())
            return self.card()["state"]
        self.b.state, self.b.turn = "working", "run"
        self.change()
        self.assertEqual(status("working"), "working")
        clock = [500.0]
        with patch.object(sessions.time, "monotonic", lambda: clock[0]):
            self.b.state, self.b.turn = "idle", None
            self.change()
            # The phone tells its owner about working, then done. Herdr is late.
            self.assertEqual(self.card()["state"], "done")
            self.assertEqual(status("done"), "done")
            clock[0] += 60
            self.assertEqual(status("done"), "done")
            self.assertEqual(status("idle"), "idle")  # seen on the Mac
            self.assertEqual(status("working"), "idle")  # an old word of Herdr's

    async def test_steps_survive_a_question_in_between(self):
        two = replace(ASK, id="two", kind="choice", optional=True, questions=tuple(
            Question(name, f"Which {name}?", (Option("a", "Apple"), Option("b", "Pear"))) for name in ("first", "second")))
        self.b.requests = {two.id: two}
        self.change()
        first = self.card()["prompt"]
        self.assertEqual((await self.op("answer").execute())["status"], "delivered")
        step = self.card()["prompt"]
        self.assertNotEqual(step.get("waitID"), first.get("waitID"))
        self.assertEqual(step["title"], "Which second?")
        self.b.requests = {two.id: two, ASK.id: ASK}
        self.change()
        self.assertEqual(self.card()["prompt"]["title"], "Water plants?")
        self.b.requests = {two.id: two}
        self.change()
        self.assertEqual(self.card()["prompt"], step)
        self.assertEqual((await self.op("answer").execute())["status"], "delivered")
        self.assertEqual(self.b.calls[-1][2], (Answer("first", ("a",)), Answer("second", ("a",))))

    async def test_controls_wait_for_what_the_window_shows(self):
        self.b.state, self.b.turn = "working", "run"
        self.change()
        op = self.op("stop")
        self.b.checking = True
        task = asyncio.create_task(op.execute())
        await asyncio.sleep(.1)
        self.assertFalse(task.done() or self.b.calls)
        self.b.checking = False
        self.assertEqual((await asyncio.wait_for(task, 1))["status"], "delivered")

    async def test_controls_wait_while_their_abilities_are_away(self):
        for kind in ("stop", "answer"):
            with self.subTest(kind):
                self.b.calls.clear()
                self.b.state, self.b.turn = "working", "run"
                self.b.requests = {ASK.id: ASK} if kind == "answer" else {}
                self.change()
                early = self.op("answer") if kind == "answer" else None
                self.b.checking, self.b.can = True, ABILITIES - {"send", "files", "answer", "stop", "engine"}
                self.change()
                op = early or self.op(kind)
                self.assertIs(self.s.reserve(op), self.s.driver)
                task = asyncio.create_task(op.execute())
                await asyncio.sleep(.1)
                self.assertFalse(task.done() or self.b.calls)
                self.b.checking, self.b.can = False, ABILITIES
                self.change()
                self.assertEqual((await asyncio.wait_for(task, 1))["status"], "delivered")
                self.assertEqual([c[0] for c in self.b.calls], [kind])

    async def test_questions_of_the_terminal_itself(self):
        inbox = self.w.inbox
        trust = SimpleNamespace(prompt=dict(fp="gate", kind="approval", title="Trust this folder?"))
        look = lambda: inbox.observe(self.p, trust, True, ("appearance", 1, False))
        look()
        self.assertEqual((self.card()["state"], self.card()["prompt"]["fp"]), ("needs_you", "gate"))
        self.assertIs(self.s.reserve(self.op("answer")), SCREEN)
        inbox.invalidate(TID)
        self.b.state, self.b.turn = "working", "run"
        self.change()
        look()  # painted, but answered long ago
        self.assertNotIn("prompt", self.card())
        self.b.state, self.b.turn, self.b.requests = "needs_you", "run", {ASK.id: ASK}
        self.change()
        self.assertEqual((await self.op("answer").execute())["status"], "delivered")
        self.b.state, self.b.turn, self.b.requests = "idle", None, {}
        self.change()
        look()
        self.assertNotIn("prompt", self.card())
        self.s.consumed = {k: v - 6 for k, v in self.s.consumed.items()}
        look()
        self.assertEqual(self.card()["prompt"]["fp"], "gate")

    async def test_long_title(self):
        title = "Which of the fruit " + "trees " * 40 + "first?"
        self.b.requests = {ASK.id: replace(ASK, questions=(replace(ASK.questions[0], title=title, detail="Now"),))}
        self.change()
        prompt = self.card()["prompt"]
        self.assertLessEqual(len(prompt["title"]), 160)
        self.assertEqual(prompt["detail"], title + "\n\nNow")

    async def test_nothing_goes_out_while_the_window_changes(self):
        for left in (False, True):
            with self.subTest(left=left):
                calls = len(self.b.calls)
                self.b.checking, self.b.can = True, ABILITIES - {"send", "files", "answer", "stop", "engine"}
                self.change()
                op = self.op("send")
                self.assertIs(self.s.reserve(op), self.s.driver)  # not typed
                task = asyncio.create_task(op.execute())
                await asyncio.sleep(.1)
                self.assertFalse(task.done() or self.b.calls[calls:])
                if left:
                    self.provider.drop()
                else:
                    self.b.checking, self.b.can = False, ABILITIES
                    self.change()
                reply = await asyncio.wait_for(task, 1)
                self.assertEqual(reply["status"], "rejected" if left else "delivered")
                self.assertEqual(len(self.b.calls) - calls, not left)

    async def test_an_ability_that_comes_back_by_itself(self):
        self.b.state, self.b.turn = "working", "run"
        self.b.can = ABILITIES - {"send", "files"}
        self.change()
        self.assertIs(self.s.reserve(self.op("send")), SCREEN)
        self.b.soon = frozenset({"send", "files"})
        self.change()
        for extra in ({}, dict(files=["f_" + "0" * 32])):
            op = self.op("send", **extra)
            self.assertIs(self.s.reserve(op), self.s.driver)
            self.assertEqual((await op.execute())["status"], "delivered")
        self.assertIs(self.s.reserve(self.op("send", text="/new")), SCREEN)

    async def test_permission_is_asked_once_more_at_the_write(self):
        from backend import before_write
        for kind, spoil, code in (("send", None, None),
                                  ("stop", None, None), ("stop", "gone", "offline"), ("send", "old", "expired")):
            with self.subTest(kind=kind, spoil=spoil):
                self.b.calls.clear()
                self.b.state, self.b.turn = "working", "run"
                self.change()
                op, serial = self.op(kind), self.w.serial

                async def late(name, *params):
                    if spoil == "gone":
                        self.w.serial += 1
                    if spoil == "old":
                        op.data["madeAt"] -= 43_300_000
                    before_write.get()()
                    self.b.calls.append((name, *params))

                with patch.object(self.b, "call", late):
                    reply = await op.execute()
                self.w.serial = serial
                self.assertEqual((reply["status"], reply["code"]), ("rejected", code) if code else ("delivered", ""))
                self.assertEqual(len(self.b.calls), 0 if code else 1)
        self.assertIsNone(before_write.get())

    async def test_a_queued_message_that_was_thrown_away(self):
        self.b.state, self.b.turn = "working", "run"
        self.change()
        op = self.op("send")
        self.assertEqual((await op.execute())["status"], "delivered")
        self.b.dropped = ("of_another_bridge", op.nonce)
        for _ in range(2):
            self.change()
        unknown, late = self.w.lost
        self.assertIsNone(unknown)
        self.assertEqual({k: late[k] for k in ("nonce", "id", "status", "code", "late")},
                         dict(nonce=op.nonce, id=TID, status="rejected", code="dropped", late=True))
        self.assertIn("没有被读到", late["message"])
        # Whoever asks gets an ordinary result: a phone may never have heard that it was delivered.
        self.assertEqual(self.w.ledger.lookup(op.nonce), {k: v for k, v in late.items() if k != "late"})
        self.assertEqual(self.w.ledger.dropped(), [late])  # again for a phone that comes back
        self.assertIsNone(self.w.ledger.drop(op.nonce))

    async def test_what_did_not_go_through_is_noted(self):
        import trouble
        with patch.object(trouble, "note") as note:
            self.assertEqual((await self.op("send").execute())["status"], "delivered")
            note.assert_not_called()
            self.b.refusal = Reject("busy")
            self.assertEqual((await self.op("send").execute())["status"], "rejected")
        (args, facts), = [(c.args, c.kwargs) for c in note.call_args_list]
        self.assertEqual((args, facts["agent"], facts["link"]), (("send", "rejected", "busy", "dispatch"), "codex", "backend"))
        self.assertNotIn("water", repr((args, facts)))

    async def test_stopped_in_the_shell(self):
        self.b.state, self.b.turn = "working", "run"
        self.change()
        self.w.inbox.process_cache[TID] = 0, True
        self.assertEqual(self.card()["state"], "stopped")

    async def test_two_bridges_one_pane(self):
        other, provider = await self.open("home")
        peer = provider.backends[TID]
        self.b.requests = peer.requests = {ASK.id: ASK}
        self.change()
        provider.changed(TID)
        one, two = self.op("answer"), self.op("answer", other)
        results = await asyncio.gather(one.execute(), two.execute())
        self.assertEqual(sorted(r["status"] for r in results), ["delivered", "rejected"])
        self.assertEqual(len(peer.calls) + len(self.b.calls), 1)
        provider.drop()
        with arbiter.record(TID) as locked:
            self.assertTrue(locked.backend_waiting())
        self.provider.drop()
        with arbiter.record(TID) as locked:
            self.assertFalse(locked.backend_waiting())
            parsed = SimpleNamespace(base="review", prompt=dict(fp="review"))
            self.assertTrue(locked.observe("key", parsed)[2])
            self.assertFalse(locked.observe("key", None, clear=True)[2])

    async def test_peer_probe_during_attach(self):
        with arbiter.open_file(TID, ".bound") as probe:
            arbiter.lock(probe)
            self.b.requests = {ASK.id: ASK}
            self.change()
            self.assertTrue(self.s.pending)
            self.assertIsNotNone(self.s.retry_marker)
            with self.assertRaisesRegex(Reject, "prompt_pending"):
                self.op("stop").check_input()
        async with asyncio.timeout(1):
            while self.s.retry_marker:
                await asyncio.sleep(.001)
        with arbiter.record(TID) as locked:
            self.assertTrue(locked.backend_waiting())
        self.assertEqual(self.card()["prompt"]["assurance"], "bound")

    async def test_takeover_at_socket(self):
        self.provider.drop()
        op = self.op("send")
        sent = []

        def connected(method, before_send, **params):
            self.b.requests = {ASK.id: ASK}
            self.provider.attach(self.b)
            before_send()
            sent.append(method)

        self.api.side_effect = connected
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await op.write("pane.send_keys", pane_id=self.p["pane_id"], keys=["enter"])
        self.assertFalse(sent)
        self.assertFalse(op.issued)

    async def test_multi_question_and_old_phone(self):
        self.b.requests = {"q": Request("q", "choice", (
            Question("fruit", "Fruit?", (Option("a", "Apple"), Option("b", "Pear")), multi=True),
            Question("notes", "Notes?", free_text=True)))}
        self.change()
        self.assertEqual(self.card()["prompt"]["step"], "1/2")
        self.assertEqual((await self.op("answer", option="1").execute())["status"], "delivered")
        self.assertTrue(self.card()["prompt"]["options"][0]["checked"])
        self.assertEqual((await self.op("answer", options=["1", "2"]).execute())["status"], "delivered")
        self.assertEqual(self.card()["prompt"]["step"], "2/2")
        self.assertFalse(self.b.calls)
        self.assertEqual((await self.op("answer", text="pear").execute())["status"], "delivered")
        self.assertEqual(self.b.calls, [("answer", "q", (Answer("fruit", ("a", "b")), Answer("notes", text="pear")))])
        self.assertNotIn("prompt", self.card())
        self.cycle()
        self.assertNotIn("prompt", self.card())

    async def test_kept_together_until_the_last_answer(self):
        self.b.requests = {"q": Request("q", "choice", (
            Question("fruit", "Fruit?", (Option("a", "Apple"), Option("b", "Pear")), multi=True, free_text=True),
            Question("notes", "Notes?", free_text=True)))}
        self.change()
        first = self.card()["prompt"]
        self.assertTrue(first.get("batch"))
        self.assertEqual((await self.op("answer", options=["2"], text="Lime").execute())["status"], "delivered")
        last = self.card()["prompt"]
        self.assertEqual((last["batch"], last["step"]), (first["batch"], "2/2"))
        self.assertFalse(self.b.calls)
        self.assertEqual((await self.op("answer", text="Three").execute())["status"], "delivered")
        self.assertEqual(self.b.calls, [("answer", "q", (Answer("fruit", ("b",), "Lime"), Answer("notes", text="Three")))])

    async def test_form_can_end_early_but_async_never_waits_for_a_batch(self):
        question = Question("fruit", "Fruit?", (Option("1", "Pear"), Option("decline", "拒绝并继续"),
                                                 Option("cancel", "取消请求", "reject")))
        form = Request("cx_q", "choice", (question, Question("note", "Notes?", free_text=True)), raw=dict(mode="form"))
        for key in ("2", "3"):
            view = sessions.QuestionView("garden", form)
            self.assertEqual([o.get("endsBatch") for o in view.prompt["options"]], [None, True, True])
            self.assertIsNotNone(view.accept(dict(option=key)))
        immediate = replace(form, questions=(replace(question, id='["ask","fruit",0]'),), optional=True,
                            raw=dict(item=dict(delivery="async", questions=[{}, {}])))
        view = sessions.QuestionView("garden", immediate)
        self.assertTrue(view.prompt["optional"])
        self.assertNotIn("batch", view.prompt)
        self.assertEqual(view.prompt["step"], "1/2")
        self.assertIsNotNone(view.accept(dict(option="1")))

    async def test_agy_explanations_require_the_whole_panel_in_order(self):
        self.p = pane("agy")
        herdr.process.return_value["foreground_processes"][0].update(name="agy", argv=["agy"])
        worker, provider = await self.open("agy", "agy")
        backend = provider.backends[TID]
        frame = json.loads((HERE / "prompt_screens/lab/agy.json").read_text())["colors-green"]
        raw = "\n".join(frame["ansi"])
        panel = prompts.Screen(herdr.parser_text(raw), raw, frame["cols"], frame["rows"], False)
        screen = prompts.parse("agy", panel).prompt
        rows = [o for o in screen["options"] if "checked" in o]
        options = tuple(Option(o["id"], o["label"][4:]) for o in rows)
        q = Question("1", screen["title"], options, multi=True, free_text=True)

        async def show(question, sample=panel, *, publish=False):
            backend.requests = {"q": Request("q", "choice", (question,))}
            provider.changed(TID)
            def screen(_):
                if publish:
                    worker.inbox.last = dict(sessions=[self.card(worker)])
                return sample
            with patch.object(herdr, "screen", side_effect=screen):
                await worker.inbox.check(self.p, worker.inbox.versions[TID])
            return self.card(worker)["prompt"]

        for other in (replace(q, title=q.title + "?"), replace(q, options=options[::-1]),
                      replace(q, options=options[:-1]), replace(q, multi=False)):
            self.assertFalse(any("hint" in o for o in (await show(other))["options"]))
        first = await show(q, replace(panel, scrolled=True))
        self.assertFalse(any("hint" in o for o in first["options"]))
        # Explanations arriving after publication must not move a choice under a finger.
        await show(replace(q, title=q.title + "?"))
        late = await show(q, publish=True)
        self.assertEqual(late, worker.inbox.last["sessions"][0]["prompt"])
        self.assertFalse(any("hint" in o for o in late["options"]))
        await show(replace(q, title=q.title + "?"))
        shown = await show(q)
        self.assertEqual([o.get("hint") for o in shown["options"]], [o["hint"] for o in rows])
        self.assertFalse(any(o["checked"] for o in shown["options"]))
        self.assertEqual(shown["assurance"], "bound")
        self.assertNotIn(TID, worker.inbox.prompts)
        self.assertEqual((await self.op("answer", worker, options=["2"]).execute())["status"], "delivered")
        self.assertEqual(backend.calls, [("answer", "q", (Answer("1", ("2",)),))])

    async def test_echo_priority_and_turn_without_append(self):
        feeds = self.w.feeds
        reader = Reader(self.p, None)
        feeds.cache[TID] = reader
        feeds.expect(self.p, "flower_01", "same", 100)
        feeds.expect(self.p, "flower_02", "same", 100)
        self.b.echoes = {"flower_01": "second"}
        self.change()
        rows = [dict(kind="user", id=i, text="same", at=101) for i in ("first", "second", "third")]
        rows[1]["nonce"] = "ignored_123"
        rows[2]["nonce"] = "flower_02"
        with patch("feeds.now", return_value=102):
            got = feeds.mark(TID, reader, "gen", rows)
        self.assertEqual([row.get("nonce") for row in got], [None, "flower_01", "flower_02"])
        reader.recent = dict(items=got, cursor="1")
        reader.record_turn = "idle"
        feeds.active = dict(id=TID)
        self.b.turn = "turn"
        self.b.state = "working"
        feeds.expect(self.p, "flower_03", "same", 100)  # an echo alone is no proof that Link sent it
        self.b.echoes["flower_03"] = "first"
        self.change()
        feeds.refresh_session(TID, reader, feeds.active)
        self.assertEqual(self.w.messages[-1]["turn"], "working")
        self.assertEqual(self.w.messages[-1]["items"][0]["nonce"], "flower_03")
        self.provider.drop()
        feeds.refresh_session(TID, reader, feeds.active)
        self.assertEqual(self.w.messages[-1]["turn"], "idle")

    async def test_record_ids(self):
        for kind, record, item in (("codex", "message", "turn:message"),
                                   ("claude", "uuid", "uuid:0"), ("agy", "14", "14:user")):
            self.assertEqual(PROVIDERS[kind][2].record_id(item), record)

    async def test_late_exact_echo_replaces_guess(self):
        feeds = self.w.feeds
        reader = Reader(self.p, None)
        reader.gen, reader.record_turn = "gen", "idle"
        feeds.expect(self.p, "flower_01", "same", 100)
        rows = [dict(kind="user", id=i, text="same", at=101) for i in ("first", "second")]
        with patch("feeds.now", return_value=102):
            got = feeds.mark(TID, reader, reader.gen, rows)
        self.assertEqual([row.get("nonce") for row in got], ["flower_01", None])
        reader.recent = dict(items=got, cursor="1")
        feeds.active = dict(id=TID)
        self.b.echoes = {"flower_01": "second"}
        self.change()
        feeds.refresh_session(TID, reader, feeds.active)
        upserts = self.w.messages[-1]["items"]
        self.assertEqual([row.get("nonce") for row in upserts], [None, "flower_01"])
        self.assertEqual(feeds.mark(TID, reader, reader.gen, rows, historical=True), upserts)

    async def test_reject_releases_claim_uncertain_keeps_it(self):
        self.b.requests = {ASK.id: ASK}
        self.change()
        self.b.refusal = Reject("busy")
        self.assertEqual((await self.op("answer").execute())["status"], "rejected")
        self.b.refusal = None
        def uncertain():
            raise Uncertain
        self.b.after_write = uncertain
        self.assertEqual((await self.op("answer").execute())["status"], "unknown")
        self.cycle()
        self.assertNotIn("prompt", self.card())
        self.assertEqual(len(self.b.calls), 1)
        self.api.assert_not_called()

    async def test_settled_elsewhere_is_final(self):
        other, provider = await self.open("home")
        peer = provider.backends[TID]
        req = Request("q", "choice", (
            Question("fruit", "Fruit?", (Option("a", "Apple"), Option("b", "Pear")), multi=True),))
        self.b.requests = peer.requests = {req.id: req}
        self.change()
        provider.changed(TID)
        first = self.op("answer", options=["1"])
        stale = self.op("answer", other, options=["2"])

        def settled():
            self.provider.drop()
            raise Reject("prompt_changed")

        self.b.after_write = settled
        reply = await first.execute()
        self.assertEqual((reply["status"], reply["code"]), ("rejected", "prompt_changed"))
        self.assertEqual(await Action(self.w, first.data).execute(), reply)
        self.provider.attach(self.b)
        self.assertNotIn("prompt", self.card())
        self.assertEqual(await Action(self.w, first.data).execute(), reply)
        self.assertEqual((await stale.execute())["code"], "prompt_changed")
        self.assertEqual(len(self.b.calls), 1)
        self.assertFalse(peer.calls)
        self.api.assert_not_called()

    async def test_moved_turn_and_replaced_request(self):
        self.b.turn = "old"
        self.b.state = "working"
        self.change()
        stop = self.op("stop", turnAt=self.card()["stateAt"])
        self.b.turn = "new"
        self.change()
        self.assertEqual((await stop.execute())["code"], "not_running")
        self.b.requests = {ASK.id: ASK}
        self.change()
        answer = self.op("answer")
        q = ASK.questions[0]
        expanded = replace(q.options[0], role="accept_more")
        self.b.requests[ASK.id] = replace(ASK, questions=(replace(q, options=(expanded,)),))
        self.change()
        self.assertEqual(self.card()["prompt"]["options"][0]["role"], "accept_more")
        self.assertEqual((await answer.execute())["code"], "prompt_changed")
        self.assertFalse(self.b.calls)
        self.api.assert_not_called()

    async def test_failing_provider_update_and_recovery(self):
        with patch.object(self.provider, "update", side_effect=OSError):
            self.w.inbox.apply({TID: pane(status="working")}, set())
            self.assertIs(self.s.driver, SCREEN)
        self.w.inbox.apply({TID: pane()}, set())
        self.assertIsNot(self.s.driver, SCREEN)
        unknown = replace(self.b.target, pane_id="other")
        self.b.target = unknown
        self.change()
        self.assertIs(self.s.driver, SCREEN)

    async def test_manual_and_automatic_keys_fenced(self):
        self.b.requests = {ASK.id: ASK}
        self.change()
        await self.w.inbox.check(self.p, self.w.inbox.versions[TID])
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            herdr.inspect_dialog(self.p)
        for kind in ("send", "stop", "engine.set"):
            with self.assertRaisesRegex(Reject, "prompt_pending"):
                self.op(kind).check_input()
        self.api.assert_not_called()

    async def test_legacy_step_submission(self):
        self.b.requests = {"q": Request("q", "choice", (
            Question("fruit", "Fruit?", (Option("a", "Apple"), Option("b", "Pear")), multi=True),))}
        self.change()
        await self.op("answer", option="2").execute()
        submit = self.card()["prompt"]["options"][-1]
        self.assertEqual(submit["id"], "continue")
        self.assertEqual((await self.op("answer", option=submit["id"]).execute())["status"], "delivered")
        self.assertEqual(self.b.calls, [("answer", "q", (Answer("fruit", ("b",)),))])

    async def test_identity_and_provisional_key(self):
        self.p = pane(sid=None)
        self.w.inbox.apply({TID: self.p.copy()}, set())
        provisional = self.card()["key"]
        await asyncio.sleep(0)
        self.provider.backends[TID].requests = {ASK.id: ASK}
        self.change()
        self.assertEqual(self.card()["prompt"]["assurance"], "bound")
        self.p = pane()
        self.w.inbox.apply({TID: self.p.copy()}, set())
        await asyncio.sleep(0)
        self.assertEqual(self.card()["was"], provisional)
        self.b = self.provider.backends[TID]
        self.b.requests = {ASK.id: ASK}
        self.cycle()
        self.assertEqual(self.card()["was"], provisional)
        self.b.requests.clear()
        self.change()
        self.assertEqual((await self.op("send", key=provisional).execute())["status"], "delivered")
        bad = self.op("send")
        self.p = pane(sid="other")
        self.assertEqual((await bad.execute())["code"], "changed")
        self.assertEqual(len(self.b.calls), 1)


if __name__ == "__main__":
    unittest.main()
