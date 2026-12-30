"""Hand-started Codex. Invented processes, window titles, records and app-server events."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_codex_server import cx, event, Fake, OTHER, SID, TARGET, SECOND, thread, until
from run_codex_sessions import rollout, store
from run_feed import append, item, meta
from run_sessions import Bridge, pane, TID
import arbiter
from actions import Action
from backend import before_write
import codex_sessions as records
import herdr
import sessions
from wire import action, now


class Windows(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.root = self.home / "records"
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.root),
                                     HERDR_LINK_CODEX_ROOTS="", HERDR_LINK_SHARED=str(self.home / "shared")))
        self.enterContext(patch.object(arbiter, "directory", return_value=self.home))
        self.enterContext(patch.object(records, "_windows", {}))
        self.enterContext(patch.object(records, "_claims", {}))
        self.enterContext(patch.object(herdr, "_seen", {}))
        self.enterContext(patch.object(herdr, "resolve", side_effect=self.snapshot))
        self.info = dict(foreground_process_group_id=25, shell_pid=9, foreground_processes=[
            dict(name="codex", argv=["codex"], pid=25, started_at=100)])
        self.enterContext(patch.object(herdr, "process", return_value=self.info))
        self.enterContext(patch.object(herdr, "api", side_effect=AssertionError("unexpected Herdr call")))
        self.w = Bridge(self.home / "state")
        self.addCleanup(self.w.ledger.close)
        self.manager = self.w.inbox.sessions
        self.server = cx.CodexServer(lambda tid: self.manager.changed("codex", tid))
        self.manager.providers["codex"] = self.server
        self.current = dict(pane(sid=None), argv_group=25, argv_session=None, foreground_process_group_id=25,
                            terminal_title=TARGET.title)
        self.rows = {SID: thread()}
        self.unsupported = set()
        self.writer = self
        self.calls, self.writes = [], []
        self.hook = None

    def is_closing(self):
        return False

    async def rpc(self, method, params, *, effect=False):
        self.calls.append(method)
        if self.hook:
            self.hook(method)
        if effect:
            before_write.get()()
            self.writes.append((method, params["threadId"]))
            return dict(turn=dict(id="summer", status="inProgress"))
        if method == "thread/loaded/list":
            return dict(data=list(self.rows))
        if method in ("thread/read", "thread/resume"):
            return dict(thread=self.rows[params["threadId"]])
        self.assertIn(method, ("thread/turns/list", "thread/queue/list", "thread/unsubscribe"))
        return dict(data=[])

    def snapshot(self, tid=TID):
        p = self.current.copy()
        records.repair({tid: p}, lambda _: "")
        return p

    def paint(self, title=None):
        if title is not None:
            self.current["terminal_title"] = title
        self.w.inbox.apply({TID: self.snapshot()}, set())
        return self.manager.panes[TID]

    def start(self, title=None):
        session = self.paint(title)
        session.target, session.marker = sessions.prepare(session.pane)
        self.addCleanup(session.marker.close)
        self.manager.publish("codex")
        return session

    async def join(self):
        store(self.root, SID, "Orchard", "/garden")
        self.start()
        await self.server._scan(self)
        self.paint()
        self.assertEqual(self.snapshot()["agent_session"]["value"], SID)
        return self.server.backends[TID]

    async def send(self, mode="submit"):
        self.count = getattr(self, "count", 0) + 1
        data = action(dict(type="send", id=TID, nonce=f"fruit_{self.count:04}", text="Water",
                           madeAt=now(), mode=mode, agent="codex", key=herdr.recipient(self.snapshot())))
        op = Action(self.w, data)
        with patch.object(op, "send", AsyncMock()) as keys:
            reply = await op.execute()
        return reply["status"], keys.await_count

    async def test_silent_namesake_in_saved_or_loaded_inventory_uses_keys(self):
        await self.join()
        store(self.root, OTHER, "Orchard", "/garden")
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)
        store(self.root, OTHER, "Shed", "/garden")
        self.rows[OTHER] = thread(OTHER)
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_keys_stay_away_from_a_namesake_that_the_window_shows(self):
        """Codex goes to another conversation of the same title without a word, and Herdr still says the old id."""
        self.current["agent_session"] = dict(kind="id", value=SID)
        await self.join()
        store(self.root, OTHER, "Orchard", "/garden")
        for sid in (SID, OTHER):
            rollout(self.root, sid, "/garden", name="Orchard")
        for shown, want in ((OTHER, ("rejected", 0)), (SID, ("delivered", 1)), ("elsewhere", ("delivered", 1))):
            with self.subTest(shown=shown), patch.object(herdr, "screen", return_value=SimpleNamespace(
                    text=f"• Look in section {shown} for ripe peaches.\n› ")):
                self.assertEqual(await self.send(), want)
                # The same when the keys are meant from the beginning.
                self.assertEqual(await self.send("fill"), want)
        self.assertFalse(self.writes)

    async def test_herdr_needs_no_id_for_that(self):
        await self.join()
        self.assertIsNone(self.current["agent_session"])
        store(self.root, OTHER, "Orchard", "/garden")
        for sid in (SID, OTHER):
            rollout(self.root, sid, "/garden", name="Orchard")
        with patch.object(herdr, "screen", return_value=SimpleNamespace(
                text=f"• Look in section {OTHER} for ripe peaches.\n› ")):
            self.assertEqual(await self.send("fill"), ("rejected", 0))

    async def test_a_draft_is_no_proof_for_the_wanted_one(self):
        self.current["agent_session"] = dict(kind="id", value=SID)
        await self.join()
        store(self.root, OTHER, "Orchard", "/garden")
        path = rollout(self.root, SID, "/garden", name="Orchard")
        append(path, item("UserMessage", "next", content="Water all the trees again."),
               item("AgentMessage", "done", content="Done."))
        rollout(self.root, OTHER, "/garden", name="Orchard")
        with patch.object(herdr, "screen", return_value=SimpleNamespace(
                text=f"• Look in section {OTHER} for ripe peaches.\n› Water all the trees again.")):
            self.assertEqual(await self.send(), ("rejected", 0))

    async def test_a_draft_of_several_lines_proves_nothing_either(self):
        await self.join()
        store(self.root, OTHER, "Orchard", "/garden")
        for sid in (SID, OTHER):
            rollout(self.root, sid, "/garden", name="Orchard")
        for draft in (f"• Look in section {OTHER} for ripe peaches.", f"› Hm\n  • Look in section {OTHER} for ripe peaches."):
            with self.subTest(draft=draft), patch.object(herdr, "screen", return_value=SimpleNamespace(
                    text=f"› Next\n• Done.\n\n› It says\n  {draft}\n\n  gpt-6.3-astra low · /garden · Orchard")):
                self.assertEqual(await self.send("fill"), ("delivered", 1))

    async def test_two_others_in_another_folder_of_the_same_name(self):
        """The status line rules the wanted one out, whichever of the two it is."""
        self.current["agent_session"] = dict(kind="id", value=SID)
        await self.join()
        third = OTHER[:-1] + ("0" if OTHER[-1] != "0" else "1")
        for sid, reply in ((SID, "All the trees are watered."), (OTHER, "All the trees are watered."), (third, "Nothing to do here.")):
            folder = "/garden" if sid == SID else "/east/garden"
            store(self.root, sid, "Orchard", folder)
            rollout(self.root, sid, folder, name="Orchard", reply=reply)
        for text in ("• All the trees are watered.", "• Something else."):
            for folder, want in (("/east/garden", ("rejected", 0)), ("/garden", ("delivered", 1))):
                with self.subTest(text=text, folder=folder), patch.object(herdr, "screen", return_value=SimpleNamespace(
                        text=f"{text}\n\n› Next\n\n  gpt-6.3-astra low · {folder} · Orchard")):
                    self.assertEqual(await self.send(), want)

    async def test_what_both_namesakes_have_said_proves_nothing(self):
        await self.shared_words("/garden")

    async def test_nor_does_it_in_another_folder_of_the_same_name(self):
        await self.shared_words("/east/garden")

    async def shared_words(self, folder):
        self.current["agent_session"] = dict(kind="id", value=SID)
        await self.join()
        store(self.root, OTHER, "Orchard", folder)
        # The wanted one has said it earlier and goes on with something short, the other one ends with it.
        path = rollout(self.root, SID, "/garden", name="Orchard", reply="All the trees are watered.")
        append(path, item("UserMessage", "next", content="Next"), item("AgentMessage", "done", content="Done."))
        rollout(self.root, OTHER, folder, name="Orchard", reply="All the trees are watered.")
        with patch.object(herdr, "screen", return_value=SimpleNamespace(
                text="› Which fruit is ripe?\n• All the trees are watered.\n› Next\n• Done.\n› ")):
            self.assertEqual(await self.send(), ("delivered", 1))

    async def test_old_session_report_is_no_exception_to_the_inventory(self):
        self.current["agent_session"] = dict(kind="id", value=SID)
        await self.join()
        store(self.root, OTHER, "Orchard", "/garden")
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_missing_foreground_arguments_give_no_write_authority(self):
        self.current["agent_session"] = dict(kind="id", value=SID)
        self.info["foreground_processes"][0]["argv"] = []
        await self.join()
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_live_process_cwd_disagrees_with_the_pane(self):
        await self.join()
        self.info["foreground_processes"][0]["cwd"] = "/other/garden"
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_foreground_changes_between_process_and_last_snapshot(self):
        await self.join()
        def change(method):
            if method == "thread/loaded/list":
                self.current["foreground_process_group_id"] = 26
        self.hook = change
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_unique_full_title_direct_then_focus_changes_during_write_check(self):
        await self.join()
        self.assertEqual(await self.send(), ("delivered", 0))
        self.assertEqual(self.writes, [("turn/start", SID)])
        self.writes.clear()
        def change(method):
            if method == "thread/loaded/list":
                self.current["terminal_title"] = "Shed | garden"
        self.hook = change
        await self.send()
        self.assertFalse(self.writes)

    async def test_event_after_guard_before_frame_cannot_authorize_old_focus(self):
        await self.join()
        def change(method):
            if method == "turn/start":
                self.rows[OTHER] = thread(OTHER)
                self.server._notify("thread/status/changed", event("thread/status/changed", OTHER, status=dict(type="idle")))
        self.hook = change
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_status_on_existing_subscription_also_invalidates_write_check(self):
        await self.join()
        def change(method):
            if method == "turn/start":
                self.server._notify("thread/status/changed", event("thread/status/changed", status=dict(type="idle")))
        self.hook = change
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_delayed_markdown_preview_competes_with_saved_title(self):
        await self.join()
        self.rows[OTHER] = thread(OTHER, name=None, preview="**Orchard**")
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_rendered_markdown_only_vetoes_a_saved_match(self):
        await self.join()
        store(self.root, SID, None, "/garden", title="**Orchard**")
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)
        store(self.root, SID, "Orchard", "/garden")
        store(self.root, OTHER, None, "/else/garden", title="**Orchard**")
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_incomplete_live_and_saved_checks_use_keys(self):
        await self.join()
        self.hook = lambda method: None if method != "thread/read" else self.rows[SID].pop("id")
        self.assertEqual(await self.send(), ("delivered", 1))
        self.hook = None
        self.rows[SID] = thread()
        with patch.object(records, "_generation", side_effect=[("before", None), ("after", None)]):
            self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_saved_namesake_missing_from_sqlite_still_competes(self):
        await self.join()
        rollout(self.root, OTHER, "/garden", name="Orchard")
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_first_message_can_paint_before_the_preview_is_readable(self):
        await self.join()
        self.rows[OTHER] = thread(OTHER, name=None, preview="", status=dict(type="active"), path=None)
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_future_path_is_not_a_title_and_cancel_can_restore_focus(self):
        await self.join()
        self.rows[OTHER] = thread(OTHER, name=None, preview="", path="future")
        self.notify_start(OTHER)
        await self.server._scan(self)
        self.assertFalse(self.server.backends)
        self.assertIsNone(self.snapshot()["agent_session"])
        del self.rows[OTHER]
        await self.server._scan(self)
        self.paint()
        self.assertEqual(await self.send(), ("delivered", 0))
        self.assertEqual(self.writes, [("turn/start", SID)])

    async def test_cached_claim_and_unprepared_competing_pane_in_either_order(self):
        self.current["agent_session"] = dict(kind="id", value=SID)
        await self.join()
        def snapshot(tid=TID):
            p = self.current.copy()
            b = dict(p, terminal_id="term_second", pane_id="p2", argv_group=26, agent_session=None)
            records.repair({w["terminal_id"]: w for w in ((b, p) if reverse else (p, b))}, lambda _: "")
            return p
        self.snapshot = snapshot
        herdr.resolve.side_effect = snapshot
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                self.assertEqual(await self.send(), ("delivered", 1))
                self.assertFalse(self.writes)

    async def test_cold_namesake_freezes_cached_claim_and_rechecks(self):
        held = await self.join()
        self.server.wake.clear()
        self.rows[OTHER] = thread(OTHER)
        self.server._notify("thread/status/changed", event("thread/status/changed", OTHER, status=dict(type="idle")))
        self.assertTrue(self.server.wake.is_set())
        self.assertFalse(held.can & cx.WRITES)
        await self.server._scan(self)
        self.assertFalse(held.attached or self.server.backends)
        self.assertIsNone(self.snapshot()["agent_session"])

    async def test_repaired_folder_cannot_supply_its_own_proof(self):
        store(self.root, OTHER, "Orchard", "/else/garden")
        self.rows = {OTHER: thread(OTHER, cwd="/else/garden"), SID: thread(name=None, preview="**Orchard**")}
        for order in (list(self.rows), list(reversed(self.rows))):
            with self.subTest(order=order):
                self.rows = {sid: self.rows[sid] for sid in order}
                session = self.start()
                await self.server._scan(self)
                self.assertEqual(session.target.cwd, "/garden")
                self.assertFalse(self.server.backends)
                self.assertIsNone(self.snapshot()["agent_session"])

    async def test_two_known_clients_never_win_one_id(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                s = cx.CodexServer(lambda tid: None)
                clients = [replace(t, session_id=None, argv=("codex",)) for t in (TARGET, SECOND)]
                if reverse:
                    clients.reverse()
                self.rows = {SID: thread(), OTHER: thread(OTHER, name="Tool shed")}
                s.update({t.terminal_id: t for t in clients})
                await s._scan(self)
                self.assertEqual(len(s.backends), 2)
                held = list(s.backends.values())
                for b in held:
                    records.claim(b.target.terminal_id, b.target.group, b.conversation, b.cwd, b.title)
                self.rows = {SID: thread(createdAt=7200)}
                s._threads.clear()
                s.update({t.terminal_id: replace(t, title=TARGET.title) for t in clients})
                await s._scan(self)
                self.assertFalse(s.backends or any(b.attached for b in held))
                self.assertFalse(any(c.sid for c in records._claims.values()))

    async def test_a_stale_resume_argument_cannot_outrank_a_known_client(self):
        first = replace(TARGET, session_id=None, argv=("codex", "resume", SID))
        other = replace(SECOND, session_id=None, argv=("codex",), title=first.title)
        for order in ((first, other), (other, first)):
            targets = {t.terminal_id: t for t in order}
            self.assertFalse(cx._match(targets, {SID: thread(createdAt=1)}, known=set(targets)))

    async def test_new_first_look_in_either_order_and_late_record(self):
        for event_first in (False, True):
            with self.subTest(event_first=event_first):
                await self.join()
                self.rows[OTHER] = thread(OTHER, name=None, preview="", createdAt=int(time.time()), path=None)
                if not event_first:
                    self.paint("garden")
                    await self.server._scan(self)
                    self.paint()
                    self.assertTrue(self.manager.panes[TID].target)
                self.notify_start(OTHER)
                if event_first:
                    await self.server._scan(self)
                    self.paint()
                    self.assertFalse(self.server.backends)
                    self.assertNotIn(TID, self.server.displays)
                self.paint("garden")
                self.calls.clear()
                await self.server._scan(self)
                ref = self.snapshot()["agent_session"]
                self.assertEqual(ref and ref["value"], OTHER)
                self.assertEqual(self.calls.count("thread/loaded/list"), 1)
                self.assertNotIn("thread/resume", self.calls)
                session = self.paint()
                self.assertEqual(session.followed, OTHER)
                self.assertIs(session.driver, sessions.SCREEN)
                self.rows[OTHER].update(path="rollout", preview="New harvest")
                self.server._notify("thread/status/changed", event("thread/status/changed", OTHER, status=dict(type="idle")))
                self.paint("New harvest | garden")
                await self.server._scan(self)
                self.assertEqual(self.server.backends[TID].conversation, OTHER)
                self.assertEqual(self.snapshot()["agent_session"]["value"], OTHER)
            self.server.update({})
            self.server._clear()
            records._claims.clear()
            self.rows = {SID: thread()}
            self.current["terminal_title"] = TARGET.title

    def notify_start(self, sid):
        self.server._notify("thread/started", dict(params=dict(thread=self.rows[sid])))

    async def test_open_survives_first_look_and_reads_user_before_title(self):
        self.server.refresh = getattr(self.w.inbox, "codex_refresh", None)
        self.addCleanup(self.server._clear)
        self.w.readers = self.w.background_readers = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.w.send = lambda message, **kwargs: self.w.messages.append(message) or True
        feeds = self.w.feeds
        self.start("garden")
        self.rows = {SID: thread(name=None, preview="", path=None)}
        feeds.open(dict(type="feed.open", id=TID, limit=20))
        await feeds.update(self.snapshot(), feeds.active, opening=True)
        self.assertTrue(feeds.active)
        self.notify_start(SID)
        await self.server._scan(self)
        p = self.paint().pane
        await feeds.update(p, feeds.active, opening=True)
        self.assertEqual(self.w.messages[-1]["items"], [])
        self.assertEqual(self.w.inbox.card(TID, p)["feed"], "ready")
        feeds.refresh.clear()
        path = self.root / "sessions/2031/02/03" / f"rollout-date-{SID}.jsonl"
        path.parent.mkdir(parents=True)
        append(path, meta(SID, cwd="/garden"), item("UserMessage", "one", content="Pick pears"))
        self.rows[SID].update(preview="Pick pears", path=str(path))
        self.server._notify("thread/status/changed", event("thread/status/changed", status=dict(type="active")))
        self.assertTrue(feeds.refresh.is_set())
        self.assertEqual(feeds.cache[TID].due, 0)
        await self.server._scan(self)
        await feeds.update(self.paint().pane, feeds.active)
        self.assertEqual(self.w.messages[-1]["items"][0]["text"], "Pick pears")
        self.assertEqual(self.w.inbox.card(TID, p)["title"], "Pick pears")
        await feeds.cache[TID].run(feeds.cache[TID].close)

    async def test_first_start_age_bounds_and_two_fresh_roots(self):
        target = self.start("garden").target
        for age in (-2, -1, 10, 11):
            with self.subTest(age=age):
                self.server.update({})
                self.server._clear()
                self.server.update({TID: target})
                records._claims.clear()
                self.rows = {SID: thread(name=None, preview="", createdAt=100 + age, path=None)}
                self.notify_start(SID)
                await self.server._scan(self)
                ref = self.snapshot()["agent_session"]
                self.assertEqual(ref and ref["value"], SID if -1 <= age <= 10 else None)
        self.server.update({})
        self.server._clear()
        self.server.update({TID: target})
        records._claims.clear()
        self.rows = {SID: thread(name=None, preview=""), OTHER: thread(OTHER, name=None, preview="")}
        self.notify_start(OTHER)
        for _ in range(2):
            await self.server._scan(self)
            self.assertIsNone(self.snapshot()["agent_session"])
            self.assertFalse(self.server.backends)
        del self.rows[SID]
        await self.server._scan(self)
        ref = self.snapshot()["agent_session"]
        self.assertEqual(ref and ref["value"], OTHER)

    async def test_spinner_and_first_temporary_title_keep_the_empty_page(self):
        await self.join()
        self.rows[OTHER] = thread(OTHER, name=None, preview="", createdAt=int(time.time()), path=None)
        self.notify_start(OTHER)
        self.paint("garden")
        await self.server._scan(self)
        self.assertEqual(self.paint().followed, OTHER)
        self.server._fresh.clear()
        self.rows[OTHER].update(preview="**New harvest**", path="rollout")
        for title in ("⠋ garden", "New harvest | garden"):
            self.paint(title)
            await self.server._scan(self)
            self.assertEqual(self.paint().followed, OTHER)
            self.assertIs(self.manager.panes[TID].driver, sessions.SCREEN)

    async def test_save_before_title_paint_keeps_the_same_read_only_page(self):
        self.start("garden")
        self.rows = {SID: thread(name=None, preview="", path=None)}
        self.notify_start(SID)
        await self.server._scan(self)
        self.assertEqual(self.paint().followed, SID)
        self.rows[SID].update(name="Orchard", preview="**New harvest**", path="rollout")
        self.server._notify("thread/name/updated", event("thread/name/updated", threadName="Orchard"))
        await self.server._scan(self)
        self.assertEqual(self.paint().followed, SID)
        self.assertNotIn("thread/resume", self.calls)
        self.paint(TARGET.title)
        await self.server._scan(self)
        self.assertEqual(self.server.backends[TID].conversation, SID)

    async def test_old_client_cannot_reuse_its_launch_window_for_new(self):
        await self.join()
        self.rows[OTHER] = thread(OTHER, name=None, preview="", path=None)
        self.paint("garden")
        await self.server._scan(self)
        self.assertIsNone(self.snapshot()["agent_session"])
        self.rows[OTHER]["createdAt"] = 1
        self.notify_start(OTHER)
        await self.server._scan(self)
        self.assertIsNone(self.snapshot()["agent_session"])

    async def test_partial_restore_does_not_reassign_an_unchanged_caption(self):
        await self.join()
        self.server._clear()
        self.rows = {OTHER: thread(OTHER)}
        with patch.object(cx, "_live", return_value=True):
            await self.server._scan(self)
            self.assertFalse(self.server.backends)
            self.assertIsNone(self.snapshot()["agent_session"])
            self.rows[SID] = thread()
            await self.server._scan(self)
            self.assertFalse(self.server.backends)
            self.assertIsNone(self.snapshot()["agent_session"])
            del self.rows[OTHER]
            await self.server._scan(self)
            self.assertEqual(self.server.backends[TID].conversation, SID)
            self.assertEqual(self.snapshot()["agent_session"]["value"], SID)

    async def test_reconnect_blank_page_needs_same_live_client_and_root(self):
        self.start("garden")
        self.rows = {SID: thread(name=None, preview="", path=None)}
        await self.server._scan(self)
        self.assertEqual(self.paint().followed, SID)
        self.server._clear()
        self.rows = {OTHER: thread(OTHER, name=None, preview="", path=None)}
        with patch.object(cx, "_live", return_value=True):
            await self.server._scan(self)
            self.assertFalse(self.server.displays)
            self.rows = {SID: thread(name=None, preview="", path=None)}
            await self.server._scan(self)
            self.assertEqual(self.paint().followed, SID)
            self.assertNotIn("thread/resume", self.calls)

    async def test_no_daemon_profile_or_override_cannot_join_a_namesake(self):
        for argv in (("--profile", "local"), ("-c", "model='local'"), ("--cloud",), ("--no-daemon",)):
            with self.subTest(argv=argv):
                self.assertIsNone(cx._address(replace(TARGET, argv=("codex", *argv, "resume", "Orchard"))))

    async def test_two_blank_clients_and_only_one_start(self):
        a = replace(TARGET, title="garden", session_id=None)
        b = replace(SECOND, title="garden", session_id=None)
        self.rows = {SID: thread(name=None, preview="")}
        self.server.update({a.terminal_id: a})
        self.assertTrue(await self.server._scan(self))
        self.assertEqual(self.server.displays, {a.terminal_id: (a, SID)})
        for order in ((a, b), (b, a)):
            self.server.update({t.terminal_id: t for t in order})
            self.notify_start(SID)
            await self.server._scan(self)
            self.assertFalse(self.server.displays or self.server.backends)

    async def test_unverified_private_client_does_not_publish_an_empty_root(self):
        self.server.alone = True
        self.start("garden")
        self.rows = {SID: thread(name=None, preview="", path=None)}
        with patch.object(cx.codex_host, "_clients", return_value={25, 26}):
            await self.server._scan(self)
        self.assertIsNone(self.snapshot()["agent_session"])

    async def test_empty_page_is_released_when_the_session_closes(self):
        self.start("garden")
        self.rows = {SID: thread(name=None, preview="", path=None)}
        await self.server._scan(self)
        session = self.paint()
        self.assertEqual(session.followed, SID)
        session.close()
        self.assertIsNotNone(records._claims[TID].until)

    async def test_start_targets_only_readers_in_its_folder(self):
        self.server.update({TARGET.terminal_id: TARGET, SECOND.terminal_id: replace(SECOND, cwd="/shed")})
        looks = []
        self.server.refresh = lambda tids: looks.append(set(tids))
        self.addCleanup(self.server._clear)
        self.notify_start(SID)
        self.assertEqual(looks, [{TARGET.terminal_id}])

    async def test_unidentified_foreground_never_opens_a_shared_socket(self):
        self.assertIsNone(cx._address(replace(TARGET, argv=(), session_id=None)))
        self.assertEqual(cx._address(TARGET), cx.socket_path())  # independent Herdr ID

    async def test_picker_or_named_resume_and_fork_do_not_use_source_as_focus(self):
        for argv in (("codex", "resume"), ("codex", "resume", "--last"), ("codex", "resume", "Orchard"),
                     ("codex", "fork", SID)):
            with self.subTest(argv=argv):
                target = replace(TARGET, argv=argv, session_id=None, title="Orchard | garden")
                self.assertEqual(cx._address(target), cx.socket_path())
                s = cx.CodexServer(lambda tid: None)
                s.update({target.terminal_id: target})
                self.rows = {SID: thread(createdAt=1)}
                if "fork" in argv:
                    await s._scan(self)
                    self.assertFalse(s.backends)
                    self.rows[OTHER] = thread(OTHER, forkedFromId=SID, createdAt=102)
                    await s._scan(self)
                    self.assertFalse(s.backends)
                    del self.rows[SID]
                await s._scan(self)
                self.assertEqual(s.backends[target.terminal_id].conversation, OTHER if "fork" in argv else SID)

    async def test_clear_discards_generation_and_resume_in_flight(self):
        self.start()
        def lose(method):
            if method == "thread/read":
                self.server._clear()
        self.hook = lose
        await self.server._scan(self)
        self.assertFalse(self.server._known or self.server.backends)
        self.assertIsNone(self.snapshot()["agent_session"])

    async def test_start_during_resume_never_publishes_an_incomplete_claim(self):
        self.start()
        def interrupt(method):
            if method == "thread/turns/list":
                self.rows[OTHER] = thread(OTHER)
                self.notify_start(OTHER)
        self.hook = interrupt
        await self.server._scan(self)
        self.assertFalse(self.server.backends or self.snapshot()["agent_session"])

    async def test_fork_does_not_attach_to_fresh_source_or_clipped_namesake(self):
        t = replace(TARGET, argv=("codex", "fork", SID), session_id=None)
        self.server.update({t.terminal_id: t})
        await self.server._scan(self)
        self.assertFalse(self.server.backends)

    async def test_clipped_worktree_is_discovery_only(self):
        root = self.home / ("🍑" * 30)
        (root / "shed").mkdir(parents=True)
        (root / ".git").touch()
        cwd = str(root / "shed")
        self.current.update(cwd=cwd, project=cwd, terminal_title="Orchard | " + "🍑" * 21 + "...")
        self.rows[SID]["cwd"] = cwd
        store(self.root, SID, "Orchard", cwd)
        self.start()
        await self.server._scan(self)
        self.paint()
        self.assertEqual(self.snapshot()["agent_session"]["value"], SID)
        self.assertNotIn("thread/resume", self.calls)
        self.assertEqual(await self.send(), ("delivered", 1))
        self.assertFalse(self.writes)

    async def test_quiet_unwritten_root_needs_no_polling(self):
        self.start("garden")
        self.rows = {SID: thread(name=None, preview="", path=None)}
        self.notify_start(SID)
        self.assertTrue(await self.server._scan(self))
        self.assertFalse(self.server.backends)

    async def test_competing_saved_title_cannot_be_eliminated_by_another_claim(self):
        store(self.root, SID, "Orchard", "/garden")
        store(self.root, OTHER, "Orchard", "/garden")
        for cwd in ("/garden", "/launch"):
            for reverse in (False, True):
                with self.subTest(cwd=cwd, reverse=reverse):
                    a = dict(self.current, cwd=cwd)
                    b = dict(a, terminal_id="term_second", pane_id="p2", argv_group=26)
                    records.claim("term_second", 26, OTHER, "/garden", TARGET.title)
                    records.repair({p["terminal_id"]: p for p in ((b, a) if reverse else (a, b))}, lambda _: "")
                    self.assertIsNone(a["agent_session"])

    async def test_event_burst_revisits_window_then_costs_no_idle_calls(self):
        self.enterContext(patch.object(cx, "POLL", .03))
        fake = Fake()
        path = str(self.home / "fake.sock")
        socket = await asyncio.start_unix_server(fake.serve, path)
        self.addCleanup(socket.close)
        s = await self.enterAsyncContext(cx.CodexServer(lambda tid: None, path))
        looks = []
        s.refresh = lambda *args: looks.append(args)
        s.update({TARGET.terminal_id: TARGET})
        await until(lambda: s.backends)
        fake.emit(event("thread/status/changed", OTHER, status=dict(type="idle")))
        await asyncio.sleep(.32)
        self.assertGreaterEqual(len(looks), 2)
        await asyncio.sleep(.75)
        count = len(fake.seen), len(looks)
        await asyncio.sleep(.35)
        self.assertEqual((len(fake.seen), len(looks)), count)
        self.assertFalse(fake.failures)


if __name__ == "__main__":
    unittest.main()
