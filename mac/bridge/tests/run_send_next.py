"""Section 17. Invented turns, local protocol doubles and disposable workers."""
import asyncio
from dataclasses import replace
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import agy_link
import arbiter
import claude_link
import codex_server
from daily_cases import ClockedSend, editor
import health as health_mod
import herdr
import history
import ledger as ledger_mod
import run_agy_link as agy
import run_claude_link as claude
import run_claude_module as module
import run_codex_server as codex
import run_history as archive
import run_sessions as sessions
from run_worker import TID, fixture, stamp
from backend import Uncertain
import wire
from wire import Reject, WaitTurn, action


class Codex(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = codex.Server.asyncSetUp
    asyncTearDown = codex.Server.asyncTearDown
    join = codex.Server.join
    prompt = codex.Server.prompt

    async def test_actual_method(self):
        b = await self.join()
        self.assertEqual(await b.send("a", (), "apple_01"), "new")
        self.assertEqual(await b.send("b", (), "apple_02"), "turn")
        self.fake.fault["turn/steer"] = codex.not_steerable("compact")
        self.assertEqual(await b.send("c", (), "apple_03"), "queue")
        self.assertEqual(len(self.fake.calls("thread/queue/add")), 1)
        self.fake.fault["turn/steer"] = [dict(code=-32600, message="no active turn to steer")]
        self.assertEqual(await b.send("d", (), "apple_04"), "new")

    async def test_next_uses_native_queue_without_steer(self):
        b = await self.join()
        self.assertEqual(await b.send_next("a", (), "apple_01"), "new")
        self.assertEqual(await b.send_next("b", (), "apple_02"), "queue")
        self.fake.fault["thread/queue/add"] = "lost"
        with self.assertRaises(codex.Uncertain):
            await b.send_next("c", (), "apple_03")
        self.assertFalse(self.fake.calls("turn/steer"))
        self.assertEqual(len(self.fake.calls("thread/queue/add")), 2)

    async def test_unsupported_queue_never_steers(self):
        b = await self.join()
        await b.send("a", (), "apple_01")
        self.fake.fault["thread/queue/add"] = "reject"
        with self.assertRaises(WaitTurn):
            await b.send_next("b", (), "apple_02")
        self.assertNotIn("queue", b.can)
        self.assertFalse(self.fake.calls("turn/steer"))

    async def test_active_without_turn_waits_and_question_blocks(self):
        b = await self.join()
        # The server says active and not yet which turn. The backend asks at
        # once, so only this moment can be tested, not waited for.
        b._active = True
        with self.assertRaises(WaitTurn):
            await b.send_next("a", (), "apple_01")
        self.fake.emit(codex.event("turn/started", turn=codex.TURN))
        await codex.until(lambda: b.turn == "spring")
        await self.prompt(b, codex.request(**codex.COMMAND))
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await b.send_next("b", (), "apple_02")
        self.assertFalse(self.fake.calls("turn/steer") or self.fake.calls("thread/queue/add"))

    async def test_recall_and_unsupported_delete(self):
        b = await self.join()
        self.assertEqual(await b.send("a", (), "apple_01"), "new")
        self.assertEqual(await b.send_next("same", (), "apple_02"), "queue")
        self.assertEqual(await b.send_next("same", (), "apple_03"), "queue")
        await b.recall("apple_03")
        self.assertEqual([r["clientUserMessageId"] for r in self.fake.queue], ["herdr-link:apple_02"])
        self.fake.fault["thread/queue/delete"] = "reject"
        with self.assertRaisesRegex(Reject, "busy"):
            await b.recall("apple_02")
        self.assertIn("queue", b.can)
        self.assertEqual(await b.send_next("more", (), "apple_04"), "queue")


class CodexRecall(unittest.IsolatedAsyncioTestCase):
    """End-to-end Codex queue recall through real CodexServer, Fake, CodexDriver, Action and Ledger."""

    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "state")))
        self.enterContext(patch.object(arbiter, "directory", return_value=self.root))
        self.enterContext(patch.object(codex_server.codex_sessions, "_claims", {}))
        self.enterContext(patch.object(codex_server.codex_host, "_clients", return_value={25}))
        self.enterContext(patch.object(codex_server, "TIMEOUT", .6))
        self.enterContext(patch.object(codex_server, "POLL", .05))
        self.fake = codex.Fake()
        self.fake.threads[codex.SID] = codex.thread(status=codex.ACTIVE)
        self.fake.turns[codex.SID] = [codex.TURN]
        self.server_tasks = set()

        async def pair_connect(path, limit=16384):
            client_sock, server_sock = socket.socketpair()
            cr, cw = await asyncio.open_connection(sock=client_sock, limit=limit)
            sr, sw = await asyncio.open_connection(sock=server_sock, limit=limit)
            task = asyncio.create_task(self.fake.serve(sr, sw))
            self.server_tasks.add(task)
            task.add_done_callback(self.server_tasks.discard)
            return cr, cw

        self.enterContext(patch.object(asyncio, "open_unix_connection", side_effect=pair_connect))
        self.tid = codex.TARGET.terminal_id
        self.p = self.make_pane()
        self.enterContext(patch.object(herdr, "resolve", side_effect=lambda tid: self.p.copy()))
        self.enterContext(patch.object(herdr, "foreground", return_value=25))
        self.enterContext(patch.object(herdr, "process", return_value=dict(
            foreground_process_group_id=25,
            foreground_processes=[dict(pid=25, name="codex", argv=["codex"], started_at=100)])))
        self.enterContext(patch.object(herdr, "api", side_effect=AssertionError("unexpected screen I/O")))
        self.w = sessions.Bridge(self.root / "bridge")
        self.w.writing = lambda tid: any((op.target or op.tid) == tid for op in self.w.acting)
        self.addCleanup(lambda: self.w.ledger.close())
        self.w.inbox.apply({self.tid: self.p.copy()}, set())
        self.s = self.w.inbox.sessions.panes[self.tid]
        self.server = codex_server.CodexServer(
            lambda tid: self.w.inbox.sessions.changed("codex", tid),
            str(self.root / "0123456789ab.sock"),
        )
        self.server.alone = True
        self.w.inbox.sessions.providers["codex"] = self.server
        self.s.target = replace(sessions.target(self.p), pid=25, group=25, argv=("codex",),
                                started_at=100, health=self.s.health)
        self.server.start()
        self.w.inbox.sessions.publish("codex")
        await codex.until(lambda: self.tid in self.server.backends and self.s.has("queue"))
        self.b = self.server.backends[self.tid]
        self.seq = 0

    async def asyncTearDown(self):
        await self.server.stop()
        for w in list(self.fake.writers):
            w.close()
        if self.server_tasks:
            await asyncio.gather(*list(self.server_tasks), return_exceptions=True)
        self.assertEqual(self.fake.failures, [])

    def make_pane(self, sid=codex.SID, title="Orchard | garden", status="working"):
        return herdr._panes(dict(panes=[dict(
            terminal_id=self.tid, pane_id="pane1", agent="codex", cwd="/garden",
            terminal_title=title, agent_status=status,
            agent_session=dict(kind="id", value=sid) if sid else None,
        )]))[self.tid]

    def send_op(self, text="after", *, when="next", nonce=None, **extra):
        self.seq += 1
        data = dict(type="send", id=self.tid, agent="codex", key=herdr.recipient(self.p),
                    text=text, mode="submit", madeAt=stamp(),
                    nonce=nonce or f"send_{self.seq:04d}") | extra
        if when is not None:
            data["when"] = when
        return sessions.Action(self.w, action(data))

    def cancel_op(self, target, *, nonce=None):
        self.seq += 1
        return sessions.Action(self.w, action(dict(
            type="send.cancel", target=target, nonce=nonce or f"cancel_{self.seq:04d}")))

    async def run_op(self, op, full=False):
        self.w.acting.add(op)
        try:
            return await op.execute(full)
        finally:
            self.w.acting.discard(op)

    async def queue_send(self, text="after", nonce=None):
        op = self.send_op(text, when="next", nonce=nonce)
        res = await self.run_op(op)
        self.assertEqual((res["status"], res.get("into")), ("delivered", "queue"))
        return op, res

    async def test_taken_back_and_ledger_keeps_both_results(self):
        # 1. Ordinary queued send taken back during running turn.
        s1, send_res = await self.queue_send("pick apples", nonce="send_take1")
        c1 = self.cancel_op(s1.nonce, nonce="canc_take1")
        cancel_res = await self.run_op(c1)
        self.assertEqual(cancel_res, dict(type="result", nonce="canc_take1", status="delivered", code="", message=""))
        self.assertEqual(self.fake.queue, [])
        await codex.until(lambda: not self.b.queued)
        self.assertEqual(self.fake.calls("thread/queue/delete"), [
            dict(threadId=codex.SID, queuedSubmissionId="row-0")])
        # Send keeps its own delivered/into=queue result; cancel keeps delivered.
        self.assertEqual(self.w.ledger.lookup(s1.nonce), send_res)
        self.assertEqual(self.w.ledger.lookup(c1.nonce), cancel_res)
        self.assertEqual(self.w.ledger.outcomes([s1.nonce, c1.nonce]), [send_res, cancel_res])
        # The same words from the Mac are another message.
        self.assertNotIn(s1.nonce, self.w.feeds.expected)

        # 2. Works with paginated thread/queue/list, blocking prompt open, and after interrupt leaves idle.
        s2, _ = await self.queue_send("pick pears", nonce="send_take2")
        s3, _ = await self.queue_send("pick plums", nonce="send_take3")
        # Open a blocking approval prompt on the running turn -> recall still succeeds.
        self.fake.ask(codex.request(**codex.COMMAND))
        await codex.until(lambda: self.s.locked)
        # Paginate thread/queue/list across 2 pages.
        def paged_list(w, msg):
            cur = msg["params"].get("cursor")
            q = list(self.fake.queue)
            if cur is None:
                self.fake.emit(dict(id=msg["id"], result=dict(data=q[:1], nextCursor="p2")), w)
            else:
                self.fake.emit(dict(id=msg["id"], result=dict(data=q[1:], nextCursor=None)), w)
        self.fake.fault["thread/queue/list"] = [paged_list, paged_list]
        res2 = await self.run_op(self.cancel_op(s3.nonce, nonce="canc_take3"))
        self.assertEqual(res2["status"], "delivered")
        self.assertEqual([r["clientUserMessageId"] for r in self.fake.queue], ["herdr-link:send_take2"])
        self.fake.resolve(8)
        await codex.until(lambda: not self.s.locked)

        # Interrupt leaves s2 waiting while thread is idle -> recall still succeeds, even after ledger restart.
        self.fake.emit(codex.event("turn/completed", turn=dict(codex.TURN, status="interrupted")))
        await codex.until(lambda: self.b.turn is None and self.b.state == "idle")
        self.w.ledger.close()
        with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "bridge")):
            self.w.ledger = ledger_mod.Ledger()
        res3 = await self.run_op(self.cancel_op(s2.nonce, nonce="canc_take2"))
        self.assertEqual(res3["status"], "delivered")
        self.assertEqual(self.fake.queue, [])
        self.assertEqual(self.w.ledger.lookup(s2.nonce)["into"], "queue")
        self.assertEqual(self.w.ledger.lookup("canc_take2")["status"], "delivered")

        # 3. Compaction fallback into Codex's queue (without when="next") can also be recalled,
        # and full=True returns retryable busy error without consuming the cancel nonce.
        self.fake.emit(codex.event("turn/started", turn=dict(codex.TURN, id="autumn")))
        await codex.until(lambda: self.b.turn == "autumn")
        self.fake.fault["turn/steer"] = [codex.not_steerable("compact")]
        s4 = self.send_op("during compact", when=None, nonce="send_comp1")
        res4 = await self.run_op(s4)
        self.assertEqual((res4["status"], res4.get("into")), ("delivered", "queue"))
        busy_full = await self.run_op(self.cancel_op(s4.nonce, nonce="canc_comp1"), full=True)
        self.assertEqual((busy_full["type"], busy_full["code"]), ("error", "busy"))
        res_comp = await self.run_op(self.cancel_op(s4.nonce, nonce="canc_comp1"), full=False)
        self.assertEqual(res_comp["status"], "delivered")
        self.assertEqual(self.fake.queue, [])
        self.assertEqual(self.w.ledger.lookup(s4.nonce)["into"], "queue")

    async def test_already_begun_before_list_and_before_delete(self):
        # Case A: Message already popped and begun running before thread/queue/list.
        s1, send_res = await self.queue_send("start soon", nonce="send_begun1")
        self.fake.queue.clear()
        self.fake.emit(codex.event("turn/started", turn=dict(codex.TURN, id="summer")))
        await codex.until(lambda: self.b.turn == "summer")
        c1 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_begun1"))
        self.assertEqual((c1["status"], c1["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        self.assertEqual(self.w.ledger.lookup(s1.nonce), send_res)

        # Case B: Message begins running right between thread/queue/list and thread/queue/delete -> deleted: false.
        s2, _ = await self.queue_send("race start", nonce="send_begun2")
        def delete_already_started(w, msg):
            self.fake.queue.clear()
            self.fake.emit(dict(id=msg["id"], result=dict(deleted=False)), w)
        self.fake.fault["thread/queue/delete"] = [delete_already_started]
        c2 = await self.run_op(self.cancel_op(s2.nonce, nonce="canc_begun2"))
        self.assertEqual((c2["status"], c2["code"]), ("rejected", "busy"))
        self.assertEqual(len(self.fake.calls("thread/queue/delete")), 1)
        self.assertEqual(self.w.ledger.lookup("canc_begun2")["status"], "rejected")

    async def test_removed_on_the_mac(self):
        s1, send_res = await self.queue_send("mac removes me", nonce="send_macrm1")
        self.fake.queue.clear()
        self.fake.emit(codex.event("thread/queue/changed"))
        await codex.until(lambda: not self.b.queued)
        c1 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_macrm1"))
        self.assertEqual((c1["status"], c1["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        self.assertEqual(self.w.ledger.lookup(s1.nonce), send_res)

    async def test_two_with_same_text_mac_and_other_phone_untouched(self):
        # Put a Mac message and another phone's message with identical text in Codex's queue.
        text = "same words"
        mac_row = dict(id="mac-0", input=[dict(type="text", text=text)], clientUserMessageId="terminal")
        other_phone = dict(id="other-0", input=[dict(type="text", text=text)],
                           clientUserMessageId="herdr-link:other_phone1")
        self.fake.queue.extend([mac_row, other_phone])
        s1, _ = await self.queue_send(text, nonce="same_txt_1")
        s2, _ = await self.queue_send(text, nonce="same_txt_2")
        self.assertEqual(len(self.fake.queue), 4)

        # Recall the second identical message: only row for same_txt_2 is deleted.
        c2 = await self.run_op(self.cancel_op(s2.nonce, nonce="canc_same2"))
        self.assertEqual(c2["status"], "delivered")
        self.assertEqual([r["clientUserMessageId"] for r in self.fake.queue],
                         ["terminal", "herdr-link:other_phone1", "herdr-link:same_txt_1"])

        # Attempting to recall another phone's nonce (not in our ledger) never calls Codex.
        before_list = len(self.fake.calls("thread/queue/list"))
        c_other = await self.run_op(self.cancel_op("other_phone1", nonce="canc_other"))
        self.assertEqual((c_other["status"], c_other["code"]), ("rejected", "busy"))
        self.assertEqual(len(self.fake.calls("thread/queue/list")), before_list)

        # Recall the first identical message: Mac and other phone still untouched.
        c1 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_same1"))
        self.assertEqual(c1["status"], "delivered")
        self.assertEqual([r["clientUserMessageId"] for r in self.fake.queue],
                         ["terminal", "herdr-link:other_phone1"])

    async def test_another_conversation_shown_meanwhile(self):
        s1, _ = await self.queue_send("stay in orchard", nonce="send_conv1")
        self.fake.threads[codex.OTHER] = codex.thread(codex.OTHER, name="Tool shed", status=codex.ACTIVE)
        self.fake.turns[codex.OTHER] = [codex.TURN]
        # Give OTHER a queued message with the same text too.
        self.fake.queues[codex.OTHER] = [dict(
            id="other-q0", input=[dict(type="text", text="stay in orchard")],
            clientUserMessageId="herdr-link:unrelated_1")]

        # Sub-case A: Title/session switched in Herdr BEFORE CodexServer updated (while SID is still bound).
        self.p = self.make_pane(sid=codex.OTHER, title="Tool shed | garden")
        c_a = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_conv_a"))
        self.assertEqual((c_a["status"], c_a["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        self.assertEqual(len(self.fake.queue), 1)

        # Sub-case A2: Title-only switch (no Herdr session_id) while SID is still bound -> guard waits
        # for CodexServer to scan and rejects promptly once SID detaches, with 0 deletes.
        self.p = self.make_pane(sid=None, title="Tool shed | garden")
        old_resync = self.w.inbox.resync.set
        def on_resync():
            old_resync()
            self.w.inbox.apply({self.tid: self.p.copy()}, set())
            self.s = self.w.inbox.sessions.panes[self.tid]
            self.s.target = replace(sessions.target(self.p), pid=25, group=25, argv=("codex",),
                                    started_at=100, health=self.s.health)
            self.w.inbox.sessions.publish("codex")
        with patch.object(self.w.inbox.resync, "set", side_effect=on_resync):
            c_a2 = await asyncio.wait_for(self.run_op(self.cancel_op(s1.nonce, nonce="canc_conv_a2")), 2)
        self.assertEqual((c_a2["status"], c_a2["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        self.assertEqual(len(self.fake.queue), 1)

        # Sub-case B: CodexServer has already rebound the pane to OTHER.
        self.p = self.make_pane(sid=codex.OTHER, title="Tool shed | garden")
        self.w.inbox.apply({self.tid: self.p.copy()}, set())
        self.s = self.w.inbox.sessions.panes[self.tid]
        self.s.target = replace(sessions.target(self.p), pid=25, group=25, argv=("codex",),
                                started_at=100, health=self.s.health)
        self.w.inbox.sessions.publish("codex")
        await codex.until(lambda: self.tid in self.server.backends
                          and self.server.backends[self.tid].conversation == codex.OTHER)
        c_b = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_conv_b"))
        self.assertEqual((c_b["status"], c_b["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        self.assertEqual(len(self.fake.queue), 1)
        self.assertEqual(len(self.fake.queues[codex.OTHER]), 1)

        # Switch back to SID for Sub-cases C and D.
        self.p = self.make_pane(sid=codex.SID, title="Orchard | garden")
        self.w.inbox.apply({self.tid: self.p.copy()}, set())
        self.s = self.w.inbox.sessions.panes[self.tid]
        self.s.target = replace(sessions.target(self.p), pid=25, group=25, argv=("codex",),
                                started_at=100, health=self.s.health)
        self.w.inbox.sessions.publish("codex")
        await codex.until(lambda: self.tid in self.server.backends
                          and self.server.backends[self.tid].conversation == codex.SID)
        self.b = self.server.backends[self.tid]

        # Sub-case C: Window switches conversation (title-only) DURING thread/queue/list (before delete).
        def switch_during_list(w, msg):
            self.p = self.make_pane(sid=None, title="Tool shed | garden")
            self.fake.emit(dict(id=msg["id"], result=dict(data=list(self.fake.queue))), w)
        self.fake.fault["thread/queue/list"] = [switch_during_list]
        c_c = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_conv_c"))
        self.assertEqual((c_c["status"], c_c["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        self.assertEqual(len(self.fake.queue), 1)

        # Sub-case D: Shared server warm /resume focus failure before delete.
        self.p = self.make_pane(sid=codex.SID, title="Orchard | garden")
        self.server.alone = False
        with patch.object(self.server, "_focused", AsyncMock(return_value=False)):
            c_d = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_conv_d"))
        self.server.alone = True
        self.assertEqual((c_d["status"], c_d["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        self.assertEqual(len(self.fake.queue), 1)

    async def test_missing_delete_method_is_busy_and_keeps_queue_ability(self):
        clock = [100]
        self.enterContext(patch.object(health_mod, "monotonic", lambda: clock[0]))
        self.s.health.versioned("0.180.0")
        s1, _ = await self.queue_send("keep queue", nonce="send_nodelete1")
        self.fake.fault["thread/queue/delete"] = "reject"
        c1 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_nodelete1"))
        self.assertEqual((c1["status"], c1["code"]), ("rejected", "busy"))
        # queue ability is NOT lost, health does NOT report queue lost, and queue/add still works!
        self.assertIn("queue", self.b.can)
        self.assertTrue(self.s.has("queue"))
        clock[0] += 20
        self.assertIsNone(self.s.health.card())
        s2, res2 = await self.queue_send("still queues", nonce="send_nodelete2")
        self.assertEqual((res2["status"], res2["into"]), ("delivered", "queue"))
        # A subsequent recall on this connection fails fast without calling delete again.
        before = len(self.fake.calls("thread/queue/delete"))
        c2 = await self.run_op(self.cancel_op(s2.nonce, nonce="canc_nodelete2"))
        self.assertEqual((c2["status"], c2["code"]), ("rejected", "busy"))
        self.assertEqual(len(self.fake.calls("thread/queue/delete")), before)

    async def test_connection_lost_before_and_after_write(self):
        # 1. Connection lost during thread/queue/list (BEFORE write) -> rejected/busy, 0 deletes.
        s1, send_res = await self.queue_send("drop before", nonce="send_drop1")
        self.fake.fault["thread/queue/list"] = ["lost"]
        c1 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_drop_list"))
        self.assertEqual((c1["status"], c1["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        await codex.until(lambda: self.tid in self.server.backends and self.server.backends[self.tid] is not self.b)
        self.b = self.server.backends[self.tid]

        # 2. Connection closed right between list reply and delete write (BEFORE write) -> rejected/busy, 0 deletes.
        def close_right_after_list(w, msg):
            self.fake.emit(dict(id=msg["id"], result=dict(data=list(self.fake.queue))), w)
            # Mark client writer closing before thread/queue/delete writes.
            self.b.connection.writer.close()
        self.fake.fault["thread/queue/list"] = [close_right_after_list]
        c2 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_drop_mid"))
        self.assertEqual((c2["status"], c2["code"]), ("rejected", "busy"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))
        await codex.until(lambda: self.tid in self.server.backends and self.server.backends[self.tid] is not self.b)
        self.b = self.server.backends[self.tid]

        # 3. Disconnected (detached) before recall starts -> rejected/busy, 0 RPCs.
        before_list = len(self.fake.calls("thread/queue/list"))
        self.s.bind(None)
        c3 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_detached"))
        self.assertEqual((c3["status"], c3["code"]), ("rejected", "busy"))
        self.assertEqual(len(self.fake.calls("thread/queue/list")), before_list)
        self.s.bind(self.b)

        # 4. Phone disconnected before write -> rejected/offline, 0 deletes.
        op_off = self.cancel_op(s1.nonce, nonce="canc_phone_off")
        self.w.serial += 1
        c_off = await self.run_op(op_off)
        self.assertEqual((c_off["status"], c_off["code"]), ("rejected", "offline"))
        self.assertFalse(self.fake.calls("thread/queue/delete"))

        # 5. Connection lost AFTER thread/queue/delete write -> unknown, never retried, send keeps delivered/queue.
        self.fake.fault["thread/queue/delete"] = ["lost"]
        c4 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_drop_after"))
        self.assertEqual((c4["status"], c4["code"]), ("unknown", "unavailable"))
        self.assertEqual(len(self.fake.calls("thread/queue/delete")), 1)
        await codex.until(lambda: self.tid in self.server.backends and self.server.backends[self.tid] is not self.b)
        self.b = self.server.backends[self.tid]
        # Replaying the same cancel nonce returns unknown without retrying Codex.
        self.assertEqual(await self.run_op(self.cancel_op(s1.nonce, nonce="canc_drop_after")), c4)
        self.assertEqual(len(self.fake.calls("thread/queue/delete")), 1)
        self.assertEqual(self.w.ledger.lookup(s1.nonce), send_res)

        # 6. Internal error (-32603), malformed non-bool response, and silent timeout on delete -> unknown.
        self.fake.fault["thread/queue/delete"] = ["internal"]
        c5 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_internal"))
        self.assertEqual((c5["status"], c5["code"]), ("unknown", "unavailable"))
        await codex.until(lambda: self.tid in self.server.backends and self.server.backends[self.tid] is not self.b)
        self.b = self.server.backends[self.tid]
        self.fake.fault["thread/queue/delete"] = [lambda w, msg: self.fake.emit(dict(id=msg["id"], result=dict(deleted="yes")), w)]
        c6 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_badresp"))
        self.assertEqual((c6["status"], c6["code"]), ("unknown", "unavailable"))
        await codex.until(lambda: self.tid in self.server.backends and self.server.backends[self.tid] is not self.b)
        self.b = self.server.backends[self.tid]
        self.fake.fault["thread/queue/list"] = ["silent"]
        c7 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_list_to"))
        self.assertEqual((c7["status"], c7["code"]), ("rejected", "busy"))
        await codex.until(lambda: self.tid in self.server.backends and self.server.backends[self.tid] is not self.b)
        self.b = self.server.backends[self.tid]
        self.fake.fault["thread/queue/delete"] = ["silent"]
        c8 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_del_to"))
        self.assertEqual((c8["status"], c8["code"]), ("unknown", "unavailable"))
        await codex.until(lambda: self.tid in self.server.backends and self.server.backends[self.tid] is not self.b)

    async def test_same_cancel_nonce_repeated(self):
        s1, send_res = await self.queue_send("repeat test", nonce="send_rep1")

        # 1. Repeated while in-flight -> pending, no second delete.
        in_delete = asyncio.Event()
        release = asyncio.Event()
        saved_msg = []

        def hold_delete(w, msg):
            saved_msg.append((w, msg))
            in_delete.set()

        self.fake.fault["thread/queue/delete"] = [hold_delete]
        task = asyncio.create_task(self.run_op(self.cancel_op(s1.nonce, nonce="canc_rep1")))
        await asyncio.wait_for(in_delete.wait(), 3)
        mid = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_rep1"))
        self.assertEqual(mid["status"], "pending")
        self.assertEqual(len(self.fake.calls("thread/queue/delete")), 1)
        # Complete the first delete.
        w, msg = saved_msg[0]
        self.fake.queue.clear()
        self.fake.emit(dict(id=msg["id"], result=dict(deleted=True)), w)
        first = await asyncio.wait_for(task, 3)
        self.assertEqual(first["status"], "delivered")

        # 2. Repeated after delivered -> identical result, no extra RPC.
        before = len(self.fake.calls("thread/queue/list"))
        self.assertEqual(await self.run_op(self.cancel_op(s1.nonce, nonce="canc_rep1")), first)
        self.assertEqual(len(self.fake.calls("thread/queue/list")), before)

        # 3. Same cancel nonce with a different target -> mismatch.
        mismatch = await self.run_op(self.cancel_op("other_target1", nonce="canc_rep1"))
        self.assertEqual((mismatch["status"], mismatch["code"]), ("rejected", "mismatch"))

        # 4. Repeated after rejected/busy (second cancel nonce) -> identical busy, no extra RPC.
        c2 = await self.run_op(self.cancel_op(s1.nonce, nonce="canc_rep2"))
        self.assertEqual((c2["status"], c2["code"]), ("rejected", "busy"))
        before2 = len(self.fake.calls("thread/queue/list"))
        self.assertEqual(await self.run_op(self.cancel_op(s1.nonce, nonce="canc_rep2")), c2)
        self.assertEqual(len(self.fake.calls("thread/queue/list")), before2)
        self.assertEqual(self.w.ledger.lookup(s1.nonce), send_res)

        # 5. Cancellation during delete records unknown; hard restart with reserved row also recovers as unknown.
        s2, _ = await self.queue_send("crash test", nonce="send_rep2")
        saved_msg.clear()
        in_delete.clear()
        self.fake.fault["thread/queue/delete"] = [hold_delete]
        task2 = asyncio.create_task(self.run_op(self.cancel_op(s2.nonce, nonce="canc_crash1")))
        await asyncio.wait_for(in_delete.wait(), 3)
        task2.cancel()
        crashed = await task2
        self.assertEqual((crashed["status"], crashed["code"]), ("unknown", "unavailable"))
        # Hard crash leaving a reserved row without finish() also becomes unknown on reopen.
        reserved = action(dict(type="send.cancel", target=s2.nonce, nonce="canc_crash2"))
        self.assertIsNone(self.w.ledger.reserve(reserved))
        self.w.ledger.close()
        with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "bridge")):
            self.w.ledger = ledger_mod.Ledger()
        for key in ("canc_crash1", "canc_crash2"):
            self.assertEqual((self.w.ledger.lookup(key)["status"],
                              self.w.ledger.lookup(key)["code"]), ("unknown", "unavailable"))
        self.assertEqual(self.w.ledger.lookup(s2.nonce)["into"], "queue")

    async def test_cancel_for_message_never_in_queue(self):
        # 1. Unknown target nonce.
        before_list = len(self.fake.calls("thread/queue/list"))
        c_missing = await self.run_op(self.cancel_op("never_sent1", nonce="canc_never1"))
        self.assertEqual((c_missing["status"], c_missing["code"]), ("rejected", "busy"))

        # 2. Message delivered with into="turn".
        s_turn = self.send_op("steer now", when=None, nonce="send_turn1")
        r_turn = await self.run_op(s_turn)
        self.assertEqual((r_turn["status"], r_turn.get("into")), ("delivered", "turn"))
        c_turn = await self.run_op(self.cancel_op(s_turn.nonce, nonce="canc_turn1"))
        self.assertEqual((c_turn["status"], c_turn["code"]), ("rejected", "busy"))

        # 3. Message delivered with into="new".
        self.fake.emit(codex.event("turn/completed", turn=dict(codex.TURN, status="completed")))
        await codex.until(lambda: self.b.turn is None)
        s_new = self.send_op("start now", when=None, nonce="send_new1")
        r_new = await self.run_op(s_new)
        self.assertEqual((r_new["status"], r_new.get("into")), ("delivered", "new"))
        c_new = await self.run_op(self.cancel_op(s_new.nonce, nonce="canc_new1"))
        self.assertEqual((c_new["status"], c_new["code"]), ("rejected", "busy"))

        # 4. Rejected send and dropped queued send.
        s_bad = self.send_op("wrong agent", when=None, nonce="send_bad1", key="stale_key")
        r_bad = await self.run_op(s_bad)
        self.assertEqual(r_bad["status"], "rejected")
        c_bad = await self.run_op(self.cancel_op(s_bad.nonce, nonce="canc_bad1"))
        self.assertEqual((c_bad["status"], c_bad["code"]), ("rejected", "busy"))

        s_q, _ = await self.queue_send("dropped later", nonce="send_dropq1")
        self.assertIsNotNone(self.w.ledger.drop(s_q.nonce))
        c_drop = await self.run_op(self.cancel_op(s_q.nonce, nonce="canc_dropq1"))
        self.assertEqual((c_drop["status"], c_drop["code"]), ("rejected", "busy"))

        # None of these ever triggered a queue lookup or delete!
        self.assertEqual(len(self.fake.calls("thread/queue/list")), before_list)
        self.assertFalse(self.fake.calls("thread/queue/delete"))

    async def test_cancel_does_not_block_ordinary_send(self):
        s1, _ = await self.queue_send("queued one", nonce="send_nb1")
        for phase in ("thread/queue/list", "thread/queue/delete"):
            with self.subTest(phase=phase):
                if not self.fake.queue:
                    s1, _ = await self.queue_send("queued two", nonce="send_nb2")
                stalled = asyncio.Event()
                held = []

                def stall(w, msg):
                    held.append((w, msg))
                    stalled.set()

                self.fake.fault[phase] = [stall]
                cancel_task = asyncio.create_task(self.run_op(self.cancel_op(s1.nonce, nonce=f"canc_nb_{phase[-4:]}")))
                await asyncio.wait_for(stalled.wait(), 3)
                self.assertFalse(cancel_task.done())
                self.assertFalse(self.w.writing(self.tid))
                self.assertFalse(self.b._writing)

                # Ordinary send runs and finishes immediately while cancel is stalled!
                ordinary = self.send_op("urgent steer", when=None, nonce=f"ord_nb_{phase[-4:]}")
                ord_res = await asyncio.wait_for(self.run_op(ordinary), 2)
                self.assertEqual((ord_res["status"], ord_res.get("into")), ("delivered", "turn"))
                self.assertFalse(cancel_task.done())

                # Now release the stalled cancel RPC.
                w, msg = held[0]
                if phase == "thread/queue/list":
                    self.fake.emit(dict(id=msg["id"], result=dict(data=list(self.fake.queue))), w)
                else:
                    self.fake.queue.clear()
                    self.fake.emit(dict(id=msg["id"], result=dict(deleted=True)), w)
                c_res = await asyncio.wait_for(cancel_task, 2)
                self.assertEqual(c_res["status"], "delivered")


class Antigravity(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = agy.Tests.asyncSetUp
    asyncTearDown = agy.Tests.asyncTearDown
    server = agy.Tests.server
    attach = agy.Tests.attach

    async def test_next_invocation(self):
        b = await self.attach()
        self.assertEqual(await b.send("a", (), "apple_01"), "new")
        self.fake.mode = "queue"
        self.assertEqual(await b.send("b", (), "apple_02"), "turn")
        with self.assertRaises(WaitTurn):
            await b.send_next("c", (), "apple_03")
        self.assertEqual(len(self.fake.writes), 2)


class Claude(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = claude.Link.asyncSetUp
    provider = claude.Link.provider
    attach = claude.Link.attach
    fake = claude.Link.fake

    async def test_module_receipt(self):
        fake, b = await self.attach()
        for i, fields in enumerate((dict(into="turn"), dict(into="new"), {})):
            task = asyncio.create_task(b.send("a", (), f"apple_0{i}"))
            cmd = await fake.command()
            fake.send(dict(type="result", id=cmd["id"], code="", **fields))
            self.assertEqual(await task, fields.get("into"))

    @unittest.skipUnless(module.NODE, "requires Node.js")
    def test_turn_at_submission(self):
        source = (HERE / "claude_module.mjs").read_text().split("const scenarios =")[0]
        test = """
        const h = await session()
        await h.send('a')
        await h.send('early', {when: 'next', id: 'early', nonce: 'early_01'})
        await settle()
        equal('wait while submitting', h.results('early'), ['wait_turn'])
        await h.turn('first')
        h.submits[0].ok({text: h.submits[0].text})
        await settle()
        await h.send('b')
        await h.send('c', {when: 'next', id: 'deferred', nonce: 'defer_01'})
        await h.advance(400)
        equal('submitted', h.submits.length, 2)
        equal('wait during turn', h.results('deferred'), ['wait_turn'])
        equal('receipts', h.packets.filter(p => p.type === 'result' && !p.code).map(p => p.into), ['new', 'turn'])
        h.submits[1].ok({text: h.submits[1].text})
        await h.done('first')
        await h.is('idle')
        await h.send('c', {when: 'next', id: 'deferred2', nonce: 'defer_01'})
        h.submits[2].ok({text: h.submits[2].text})
        await settle()
        equal('deferred accepted once idle', h.submits.length, 3)
        equal('deferred into', h.packets.find(p => p.type === 'result' && p.id === 'deferred2').into, 'new')
        """
        subprocess.run([module.NODE, "--input-type=module", "-", str(claude.MODULE / "hooks/register.js")],
                       input=source + test, text=True, check=True, cwd=HERE, timeout=10)


class BackendDirect(unittest.IsolatedAsyncioTestCase):
    """In-process backend checks for `into` and `send_next` without socket connects."""

    async def test_codex_into_compaction_next_and_unknown(self):
        class FakeConn:
            def __init__(self):
                self.unsupported = set()
                self.writer = SimpleNamespace(is_closing=lambda: False)
                self.calls = []
                self.fault = {}
                self.closed = False

            def close(self):
                self.closed = True

            async def rpc(self, method, params, *, effect=False):
                self.calls.append((method, params))
                fault = self.fault.pop(method, None)
                if callable(fault):
                    return fault(params)
                if isinstance(fault, BaseException):
                    raise fault
                if method == "turn/start":
                    return dict(turn=dict(id="spring", status="inProgress"))
                if method == "turn/steer":
                    return dict(turnId=params["expectedTurnId"])
                if method == "thread/queue/add":
                    return dict(queuedSubmission=dict(id="q1", clientUserMessageId=params["clientUserMessageId"]))
                raise AssertionError(method)

        server = SimpleNamespace(alone=True, wake=asyncio.Event(), backends={}, changed=lambda tid: None,
                                 _subscriptions={}, _focus_revision=1,
                                 _one_client=AsyncMock(return_value=True))
        conn = FakeConn()
        b = codex_server.CodexBackend(server, conn, codex.TARGET, codex.SID)
        b._sole = True
        server._subscriptions[codex.SID] = b
        b._ready = b._has_queue = True
        b._publish()
        self.assertEqual(await b.send("a", (), "apple_01"), "new")
        self.assertEqual(b.turn, "spring")
        self.assertEqual(await b.send("b", (), "apple_02"), "turn")
        conn.fault["turn/steer"] = codex_server._Refusal(codex.not_steerable("compact"))
        self.assertEqual(await b.send("c", (), "apple_03"), "queue")
        self.assertEqual(await b.send_next("d", (), "apple_04"), "queue")
        self.assertEqual(sum(m == "turn/steer" for m, _ in conn.calls), 2)

        def reject_queue(_):
            conn.unsupported.add("thread/queue/add")
            raise codex_server._Refusal(dict(code=-32601, message="method not found"))

        conn.fault["thread/queue/add"] = reject_queue
        with self.assertRaises(WaitTurn):
            await b.send_next("e", (), "apple_05")
        self.assertNotIn("queue", b.can)
        self.assertEqual(sum(m == "turn/steer" for m, _ in conn.calls), 2)

        # Active turn without turnId yet must wait rather than timeout as busy.
        b.turn = None
        b._active = True
        b._publish()
        with self.assertRaises(WaitTurn):
            await b.send_next("f", (), "apple_06")

        # Turn ended during steer -> falls back to turn/start -> "new".
        b.turn = "spring"
        b._active = True
        b._compacting = False
        b._publish()
        conn.fault["turn/steer"] = codex_server._Refusal(dict(code=-32600, message="no active turn to steer"))
        self.assertEqual(await b.send("g", (), "apple_07"), "new")

        # Open optional/async request refuses send_next.
        b.requests["r1"] = sessions.ASK
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await b.send_next("h", (), "apple_08")
        b.requests.clear()

        # Lost reply raises Uncertain (never guesses `into`).
        conn.fault["turn/steer"] = codex.Uncertain()
        with self.assertRaises(codex.Uncertain):
            await b.send("i", (), "apple_09")

    async def test_claude_into_next_and_unknown(self):
        class FakeWriter:
            def __init__(self):
                self.lines = []
                self.closing = False

            def is_closing(self):
                return self.closing

            def write(self, data):
                self.lines.append(data)

            async def drain(self):
                pass

            def close(self):
                self.closing = True

        writer = FakeWriter()
        peer = claude_link._Peer(writer)
        peer.session, peer.pane = "conv", "pane_one"
        peer.view = claude.snapshot(held=False)
        peer.requests, peer.queued, peer.echoes, peer.dropped = {}, (), {}, ()
        b = claude_link.ClaudeBackend(claude.TARGET, peer)

        async def call_with(coro, result_msg):
            task = asyncio.create_task(coro)
            await asyncio.sleep(0)
            ident = next(iter(peer.pending))
            peer.result(dict(id=ident, **result_msg))
            return await task

        self.assertEqual(await call_with(b.send("a", (), "apple_01"), dict(code="", into="new")), "new")
        self.assertEqual(await call_with(b.send("b", (), "apple_02"), dict(code="", into="turn")), "turn")
        self.assertIsNone(await call_with(b.send("c", (), "apple_03"), dict(code="")))
        with self.assertRaises(WaitTurn):
            await call_with(b.send_next("d", (), "apple_04"), dict(code="wait_turn"))
        with self.assertRaises(claude.Uncertain):
            await call_with(b.send("e", (), "apple_05"), dict(code="unknown"))

        # Python side also defers when state is working, turn set, or queued non-empty.
        peer.view = claude.snapshot(held=False, status="busy", turn="t1")
        b.refresh()
        with self.assertRaises(WaitTurn):
            await b.send_next("f", (), "apple_06")
        peer.view = claude.snapshot(held=False, status="idle", turn=None)
        peer.queued = (claude.Queued("q1", "prev", "prev_001"),)
        b.refresh()
        with self.assertRaises(WaitTurn):
            await b.send_next("g", (), "apple_07")

    async def test_agy_into_next_and_unknown(self):
        link = SimpleNamespace(
            backends={},
            _receipts={},
            _look=lambda tid, pid, fresh=False: agy.T.session_id,
            _reserve=lambda key: None,
            _attach=lambda conv: None,
            _lose=lambda tid, reason: None,
            _spawn=lambda coro: None,
            follow=lambda: None,
            changed=lambda tid: None,
        )
        conv = agy_link._Conversation(link, agy.T, (1, "k"), agy.TRAJ)
        link.backends[agy.T.terminal_id] = conv
        conv.can = frozenset({"turn", "requests", "answer", "send", "files", "queue"})
        conv.state = "idle"
        conv._idle = True
        status = [agy.IDLE]
        writes = []

        async def fake_fresh():
            return dict(status=status[0], stepCount=1, waitingSteps=[])

        async def fake_write(method, data, key, check, confirm, observe=None, receipt=None):
            check()
            writes.append(dict(data))
            if key == "lost_001":
                conv._observe = observe
                raise agy.Uncertain()

        conv._fresh = fake_fresh
        conv._write = fake_write

        self.assertEqual(await conv.send("a", (), "apple_01"), "new")
        self.assertNotIn("deliveryStrategy", writes[-1])

        status[0] = agy.RUN
        self.assertEqual(await conv.send("b", (), "apple_02"), "turn")
        self.assertEqual(writes[-1]["deliveryStrategy"], "MESSAGE_DELIVERY_STRATEGY_NEXT_INVOCATION")

        with self.assertRaises(WaitTurn):
            await conv.send_next("c", (), "apple_03")
        self.assertEqual(len(writes), 2)

        status[0] = agy.IDLE
        conv.queued = (sessions.Queued("q1", "prev", "prev_001"),)
        with self.assertRaises(WaitTurn):
            await conv.send_next("d", (), "apple_04")
        conv.queued = ()

        conv.state = "needs_you"
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await conv.send_next("e", (), "apple_05")
        conv.state = "idle"

        conv._steps = AsyncMock(return_value=[])
        with self.assertRaises(agy.Uncertain):
            await conv.send("f", (), "lost_001")


def refused(code):
    return getattr(wire, "Refused", Reject)(code)


class Holds(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = sessions.Sessions.asyncSetUp
    open = sessions.Sessions.open
    card = sessions.Sessions.card
    op = sessions.Sessions.op
    change = sessions.Sessions.change

    def turn(self, ident):
        self.b.state, self.b.turn = ("working" if ident else "idle"), ident
        self.change()

    async def held(self, **kwargs):
        op = self.op("send", when="next", **kwargs)
        job = asyncio.create_task(op.execute())
        self.addCleanup(job.cancel)
        async with asyncio.timeout(3):
            while not self.w.messages and not job.done():
                await asyncio.sleep(.01)
        self.assertFalse(job.done())
        self.assertEqual(self.w.messages[-1]["code"], "waiting")
        return op, job

    async def test_long_turn_reconnect_replay_and_successor(self):
        self.turn("spring")
        self.b.send = AsyncMock(return_value="new")
        with patch("actions.ledger.elapsed", return_value=100) as elapsed:
            op, job = await self.held()
            elapsed.return_value += 120_000
            self.w.serial += 1
            self.turn("summer")
            other = sessions.Action(self.w, op.data)
            self.assertEqual((await other.execute())["code"], "waiting")
            self.assertEqual((await self.w.persist("outcomes", [op.nonce]))[0]["code"], "waiting")
            self.assertFalse(self.b.send.called)
            self.turn(None)
            record = await asyncio.wait_for(job, 3)
        self.assertEqual(record["into"], "new")
        self.assertEqual(await other.execute(), record)
        self.assertEqual(self.w.ledger.lookup(op.nonce), record)
        self.b.send.assert_awaited_once()

    async def test_native_queue(self):
        self.turn("spring")
        self.b.send_next = AsyncMock(return_value="queue")
        op = self.op("send", when="next")
        reply = await asyncio.wait_for(op.execute(), 3)
        self.assertEqual(reply["into"], "queue")
        self.assertFalse(self.b.calls)
        cancel = self.op("send.cancel", target=op.nonce)
        self.assertEqual((await cancel.execute())["code"], "busy")

    async def test_somebody_reads_the_conversation_at_the_mac(self):
        """Scrolled up is no question. One that only the screen shows is."""
        for asks in (False, True):
            with self.subTest(asks=asks):
                self.b.calls.clear()
                self.b.terminal_request = False
                self.turn("spring")
                self.w.messages.clear()
                op, task = await self.held()
                self.w.inbox.dialogs.add(sessions.TID)
                self.s.covered = True
                self.b.terminal_request = asks
                self.turn(None)
                reply = await asyncio.wait_for(task, 3)
                self.assertEqual((reply["status"], reply["code"]), ("rejected", "prompt_pending") if asks else ("delivered", ""))
                self.assertEqual(len(self.b.calls), not asks)
                self.w.inbox.dialogs.clear()

    async def test_question_at_end(self):
        self.turn("spring")
        op, task = await self.held()
        self.b.requests = {sessions.ASK.id: sessions.ASK}
        self.turn(None)
        self.assertEqual((await asyncio.wait_for(task, 3))["code"], "prompt_pending")
        self.assertFalse(self.b.calls)

    async def test_changed_while_held(self):
        self.turn("spring")
        op, task = await self.held()
        self.p = sessions.pane(sid="other")
        self.assertEqual((await asyncio.wait_for(task, 3))["code"], "changed")
        self.assertFalse(self.b.calls)

    async def test_expiry(self):
        self.turn("spring")
        original = stamp()
        op, task = await self.held(madeAt=original)
        with patch("actions.now", return_value=original + 43_200_001), patch("screen.now", return_value=original + 43_200_001):
            self.assertEqual((await asyncio.wait_for(task, 3))["code"], "expired")
        self.assertFalse(self.b.calls)

    async def test_only_delivered_reports_into(self):
        self.b.send = AsyncMock(return_value="turn")
        first = self.op("send")
        record = await first.execute()
        self.assertEqual(record.get("into"), "turn")
        self.assertEqual(self.w.ledger.lookup(first.nonce), record)
        self.b.send.side_effect = sessions.Uncertain
        unknown = await self.op("send").execute()
        self.assertEqual(unknown["status"], "unknown")
        self.assertNotIn("into", unknown)

    async def test_backend_rebind_and_terminal_fallback_while_held(self):
        self.turn("spring")
        op, job = await self.held()
        # Backend detaches and reconnects with a fresh life while held.
        self.provider.drop()
        fresh = sessions.FakeBackend(self.s.target)
        fresh.state, fresh.turn = "working", "spring"
        fresh.send = AsyncMock(return_value="new")
        self.provider.attach(fresh)
        fresh.state, fresh.turn = "idle", None
        self.change()
        record = await asyncio.wait_for(job, 3)
        self.assertEqual(record["status"], "delivered")
        self.assertEqual(record["into"], "new")
        fresh.send.assert_awaited_once()

        # Codex focus fallback on when="next" while working switches to SCREEN
        # and holds without bouncing back to CodexDriver.
        fresh.state, fresh.turn = "working", "summer"
        fresh.send_next = AsyncMock(side_effect=Reject("terminal"))
        self.change()
        op2 = self.op("send", when="next")
        with patch.object(sessions.SCREEN, "send", new_callable=AsyncMock) as screen_send:
            async def fake_screen_send(action, pane):
                action.check_next(pane)

            screen_send.side_effect = fake_screen_send
            job2 = asyncio.create_task(op2.execute())
            self.addCleanup(job2.cancel)
            async with asyncio.timeout(3):
                while not (self.w.messages and self.w.messages[-1]["nonce"] == op2.nonce):
                    await asyncio.sleep(.01)
            self.assertEqual(fresh.send_next.await_count, 1)
            self.assertTrue(getattr(op2, "screen_only", False))
            fresh.state, fresh.turn = "idle", None
            self.change()
            record2 = await asyncio.wait_for(job2, 3)
        self.assertEqual(record2["status"], "delivered")
        self.assertNotIn("into", record2)
        self.assertEqual(fresh.send_next.await_count, 1)

    async def renew(self, sid):
        self.p = sessions.pane(sid=sid)
        self.w, self.provider = await self.open(f"phone{self.count}")
        self.s = self.w.inbox.sessions.panes[sessions.TID]
        self.b = self.provider.backends[sessions.TID]
        self.b.send = AsyncMock(return_value="new")
        self.turn("spring")

    def replaced(self, conversation="garden"):
        fresh = sessions.FakeBackend(self.s.target)
        fresh.conversation, fresh.send = conversation, AsyncMock(return_value="new")
        self.provider.attach(fresh)
        return fresh

    async def test_the_provider_leaves_and_herdr_still_says_the_old_conversation(self):
        """After /clear or /resume at the Mac the id of Herdr is old until the next message."""
        for text in ("a", "/compact"):
            with self.subTest(text=text):
                await self.renew("garden")
                with (patch("actions.ledger.elapsed", return_value=100) as clock,
                      patch.object(sessions.SCREEN, "send", new_callable=AsyncMock) as keys):
                    op, job = await self.held(text=text)
                    self.b.state, self.b.turn = "idle", None
                    self.provider.drop()
                    await asyncio.sleep(.7)
                    self.assertFalse(job.done() or keys.called, "It may only be a short loss")
                    clock.return_value += 61_000
                    record = await asyncio.wait_for(job, 3)
                self.assertEqual((record["status"], record["code"]), ("rejected", "changed"))
                self.assertFalse(keys.called or self.b.send.called)

    async def test_the_provider_shows_another_conversation_herdr_knows_none(self):
        for ends in (False, True):
            with self.subTest(ends=ends):
                await self.renew(None)
                with patch.object(sessions.SCREEN, "send", new_callable=AsyncMock) as keys:
                    op, job = await self.held()
                    if ends:
                        self.b.state, self.b.turn = "idle", None
                    fresh = self.replaced("winter")
                    record = await asyncio.wait_for(job, 3)
                self.assertEqual((record["status"], record["code"]), ("rejected", "changed"))
                self.assertFalse(keys.called or self.b.send.called or fresh.send.called)

    async def test_a_short_loss_after_the_turn_only_waits(self):
        await self.renew("garden")
        with patch.object(sessions.SCREEN, "send", new_callable=AsyncMock) as keys:
            op, job = await self.held()
            self.b.state, self.b.turn = "idle", None
            self.provider.drop()
            await asyncio.sleep(.7)
            self.assertFalse(job.done() or keys.called)
            fresh = self.replaced()
            record = await asyncio.wait_for(job, 3)
        self.assertEqual((record["status"], record["into"]), ("delivered", "new"))
        fresh.send.assert_awaited_once()
        self.assertFalse(keys.called)

    async def test_the_keys_need_the_window_that_was_meant(self):
        """Codex takes the terminal when the title is another one at the last moment. A held message must not."""
        await self.renew("garden")
        driver = sessions.PROVIDERS["codex"][2]
        shows = [True]
        with (patch("actions.ledger.elapsed", return_value=100) as clock,
              patch.object(driver, "shows", side_effect=lambda pane: shows[0])):
            op, job = await self.held()

            async def moved(*_):
                shows[0] = False
                raise Reject("terminal")

            self.b.send.side_effect = moved
            self.turn(None)
            await asyncio.sleep(.7)
            self.assertFalse(job.done())
            clock.return_value += 61_000
            record = await asyncio.wait_for(job, 3)
        self.assertEqual((record["status"], record["code"]), ("rejected", "changed"))
        self.assertFalse(self.api.called)

    async def restarted(self):
        self.w.ledger.close()
        self.w, self.provider = await self.open(self.name)
        self.s = self.w.inbox.sessions.panes[sessions.TID]
        self.b = self.provider.backends[sessions.TID]

    async def test_after_a_restart_it_still_belongs_to_the_old_conversation(self):
        for moved in (True, False):
            with self.subTest(moved=moved):
                self.name = f"again{moved}"
                self.p = sessions.pane()
                self.w, self.provider = await self.open(self.name)
                self.s = self.w.inbox.sessions.panes[sessions.TID]
                self.b = self.provider.backends[sessions.TID]
                self.turn("spring")
                op, job = await self.held()
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
                await self.restarted()
                # The turn is over, no provider has come yet, and Herdr says what it said before.
                self.provider.drop()
                with (patch("actions.ledger.elapsed", return_value=100) as clock,
                      patch.object(sessions.SCREEN, "send", new_callable=AsyncMock) as keys):
                    job = asyncio.create_task(sessions.Action(self.w, op.data).execute())
                    self.addCleanup(job.cancel)
                    await asyncio.sleep(.7)
                    self.assertFalse(job.done() or keys.called)
                    if moved:
                        clock.return_value += 61_000
                    else:
                        fresh = self.replaced()
                    record = await asyncio.wait_for(job, 3)
                    self.assertFalse(keys.called)
                if moved:
                    self.assertEqual((record["status"], record["code"]), ("rejected", "changed"))
                else:
                    self.assertEqual((record["status"], record["into"]), ("delivered", "new"))
                    fresh.send.assert_awaited_once()

    async def test_a_loss_during_the_last_look_only_waits(self):
        await self.renew("garden")
        op, job = await self.held()
        looks = []

        def foreground(*_):
            looks.append(1)
            if len(looks) == 1:
                self.provider.drop()
            return 17

        herdr.foreground.side_effect = foreground
        self.addCleanup(setattr, herdr.foreground, "side_effect", None)
        self.b.state, self.b.turn = "idle", None
        self.change()
        async with asyncio.timeout(3):
            while not looks:
                await asyncio.sleep(.01)
        await asyncio.sleep(.1)
        self.assertFalse(job.done())
        fresh = self.replaced()
        record = await asyncio.wait_for(job, 3)
        self.assertEqual((record["status"], record["into"]), ("delivered", "new"))
        fresh.send.assert_awaited_once()

    async def test_the_conversation_is_kept_in_one_step(self):
        await self.renew("garden")
        steps = []
        real = self.w.persist

        async def persist(name, *args):
            steps.append(name)
            if name == "mean":
                raise asyncio.CancelledError  # the bridge ends right here
            return await real(name, *args)

        with patch.object(self.w, "persist", persist), self.assertRaises(asyncio.CancelledError):
            op = self.op("send", when="next")
            await op.execute()
        self.assertEqual(steps[:2], ["reserve", "mean"])
        self.assertEqual(self.w.ledger.mean(op.nonce, None), "garden")

    async def test_an_optional_question_during_the_turn_only_waits(self):
        """With a queue of its own the assistant takes nothing while a question is open."""
        await self.renew("garden")
        self.b.send_next = AsyncMock(return_value="queue")
        ask = replace(sessions.ASK, optional=True)
        self.b.requests = {ask.id: ask}
        self.b.state = "needs_you"
        self.change()
        op, job = await self.held()
        self.b.send_next.assert_not_called()
        self.b.requests, self.b.state = {}, "working"
        self.change()
        record = await asyncio.wait_for(job, 3)
        self.assertEqual((record["status"], record["into"]), ("delivered", "queue"))

    async def test_a_refusal_before_anything_was_written_is_tried_again(self):
        """Antigravity looks at its server once more after the last look at the window."""
        for ends in (True, False):
            with self.subTest(ends=ends):
                await self.renew("garden")
                self.b.send = AsyncMock(side_effect=[Reject("unavailable"), "new"] if ends else Reject("unavailable"))
                with patch("actions.ledger.elapsed", return_value=100) as clock:
                    op, job = await self.held()
                    self.turn(None)
                    if not ends:
                        await asyncio.sleep(.7)
                        self.assertFalse(job.done())
                        clock.return_value += 61_000
                    record = await asyncio.wait_for(job, 3)
                self.assertEqual((record["status"], record["code"]), ("delivered", "") if ends else ("rejected", "unavailable"))

    async def test_no_is_no(self):
        """A hook of the user stopped it in Claude. Claude would call the same message a repetition."""
        for error in ("unavailable", "busy"):
            with self.subTest(error=error):
                await self.renew("garden")
                self.b.send = AsyncMock(side_effect=[refused(error), Uncertain()])
                op, job = await self.held()
                self.turn(None)
                record = await asyncio.wait_for(job, 3)
                self.assertEqual((record["status"], record["code"]), ("rejected", error))
                self.b.send.assert_awaited_once()

    async def test_a_question_at_the_last_moment_of_the_turn_only_waits(self):
        """The queue refuses when a question has come since the last look."""
        await self.renew("garden")
        ask = replace(sessions.ASK, optional=True)

        async def asked(*_):
            self.b.requests, self.b.state = {ask.id: ask}, "needs_you"
            raise Reject("prompt_pending")

        self.b.send_next = AsyncMock(side_effect=asked)
        op, job = await self.held()
        await asyncio.sleep(.7)
        self.assertFalse(job.done())
        self.b.send_next.assert_awaited_once()
        self.b.send_next = AsyncMock(return_value="queue")
        self.b.requests, self.b.state = {}, "working"
        self.change()
        record = await asyncio.wait_for(job, 3)
        self.assertEqual((record["status"], record["into"]), ("delivered", "queue"))

    async def test_thrown_away_before_the_answer_to_the_send(self):
        """Antigravity shows it in its queue, somebody stops the turn, and only then the send is answered."""
        async def send(*_):
            self.b.dropped = (op.nonce,)
            self.change()
            await asyncio.sleep(.05)
            return "turn"

        self.b.send = send
        op = self.op("send")
        record = await op.execute()
        self.assertEqual((record["status"], record["code"]), ("rejected", "dropped"))
        self.assertNotIn("late", record)
        self.assertNotIn("into", record)
        self.assertEqual(self.w.ledger.lookup(op.nonce), record)

    async def test_only_news_is_late(self):
        """A phone that never heard “delivered” has to be able to take the answer to its own question."""
        self.b.send = AsyncMock(return_value="turn")
        op = self.op("send")
        self.assertEqual((await op.execute())["status"], "delivered")
        news = self.w.ledger.drop(op.nonce)
        self.assertEqual((news["code"], news["late"]), ("dropped", True))
        self.assertTrue(all(r["late"] for r in self.w.ledger.dropped()))
        for record in (self.w.ledger.outcomes([op.nonce])[0], self.w.ledger.reserve(op.data)):
            self.assertEqual((record["status"], record["code"]), ("rejected", "dropped"))
            self.assertNotIn("late", record)

    async def test_a_queue_return_corrects_the_drop_and_survives_reconnect(self):
        self.p = sessions.pane(kind="agy")
        bridge, provider = await self.open("stream", "agy")
        backend = provider.backends[sessions.TID]
        op = self.op("send", worker=bridge)
        book = bridge.ledger
        self.assertIsNone(book.reserve(op.data))
        book.complete(wire.result(op.nonce, "delivered", "turn", op.tid, kind="send"), "turn", op.data)
        backend.dropped = (op.nonce,)
        provider.changed(op.tid)
        self.assertEqual(book.lookup(op.nonce)["code"], "dropped")
        backend.dropped = ()
        provider.changed(op.tid)
        self.assertEqual(book.lookup(op.nonce)["code"], "dropped", "Silence is not a return")
        backend.queued = (sessions.Queued("entry", "water", op.nonce),)
        provider.changed(op.tid)
        provider.changed(op.tid)
        restored = book.reserve(op.data)
        self.assertEqual((restored["status"], restored["code"]), ("unknown", "restored"))
        self.assertNotIn("late", restored)
        self.assertEqual(bridge.lost[-1], dict(restored, late=True))
        self.assertEqual(book.dropped(), [bridge.lost[-1]])
        self.assertEqual(book.outcomes([op.nonce]), [restored])
        backend.queued, backend.dropped = (), (op.nonce,)
        provider.changed(op.tid)
        self.assertEqual(book.lookup(op.nonce)["code"], "dropped")

    async def test_a_drop_is_retried_without_another_observation(self):
        from worker import Worker
        op = self.op("send")
        self.assertEqual((await op.execute())["status"], "delivered")
        self.w.pending = set()
        self.w.tell_dropped = Worker.tell_dropped.__get__(self.w)
        persist = self.w.persist
        attempts = []

        async def flaky(method, *args):
            attempts.append(method)
            if len(attempts) == 1:
                raise OSError()
            return await persist(method, *args)

        self.w.persist = flaky
        self.b.dropped = (op.nonce,)
        self.change()
        self.change()
        await asyncio.wait_for(asyncio.gather(*self.w.pending), 4)
        self.assertEqual(self.w.ledger.lookup(op.nonce)["code"], "dropped")
        self.assertEqual(self.w.messages, self.w.ledger.dropped())
        self.assertEqual(attempts, ["drop", "drop"])

    async def test_drop_before_a_buffered_delivery_is_flushed(self):
        op = self.op("send")
        book = self.w.ledger
        with patch.object(book, "finish", side_effect=OSError):
            self.assertEqual((await op.execute())["status"], "delivered")
            self.assertIn(op.nonce, book.unflushed)
            late = book.drop(op.nonce)
            self.assertEqual(book.dropped(), [late], "Reconnect before the next flush")
        book.maintain()
        self.assertNotIn(op.nonce, book.unflushed)
        self.assertEqual(book.lookup(op.nonce)["code"], "dropped")
        self.assertEqual(book.dropped(), [late])
        self.assertNotIn(op.nonce, book.early)

    async def test_a_return_during_a_failed_save_cannot_be_overtaken_by_the_retry(self):
        from worker import Worker
        op = self.op("send")
        self.assertEqual((await op.execute())["status"], "delivered")
        self.w.pending = set()
        persist = self.w.persist
        failed = asyncio.Event()

        async def flaky(method, *args):
            if not failed.is_set():
                failed.set()
                raise OSError()
            return await persist(method, *args)

        self.w.persist = flaky
        Worker.tell_dropped(self.w, "drop", op.nonce)
        await asyncio.wait_for(failed.wait(), 3)
        Worker.tell_dropped(self.w, "drop", op.nonce, True)
        await asyncio.wait_for(asyncio.gather(*self.w.pending), 4)
        self.assertEqual(self.w.ledger.lookup(op.nonce)["code"], "restored")
        self.assertEqual(self.w.messages[-1]["status"], "unknown")

    async def test_a_buffered_result_that_is_not_a_send_cannot_be_corrected(self):
        op = self.op("stop")
        book = self.w.ledger
        self.assertIsNone(book.reserve(op.data))
        reply = wire.result(op.nonce, "delivered", tid=op.tid)
        with patch.object(book, "finish", side_effect=OSError):
            book.complete(reply, "", op.data)
            self.assertIsNone(book.drop(op.nonce))
        book.maintain()
        self.assertEqual(book.lookup(op.nonce), reply)

    async def test_mid_turn_question_stays_held_until_end(self):
        self.b.can = self.b.can - {"queue"}
        self.turn("spring")
        self.b.send = AsyncMock(return_value="new")
        op, job = await self.held()
        self.b.requests = {sessions.ASK.id: sessions.ASK}
        self.b.state = "needs_you"
        self.change()
        await asyncio.sleep(.05)
        self.assertFalse(job.done())
        self.b.requests = {}
        self.b.state = "working"
        self.change()
        await asyncio.sleep(.05)
        self.assertFalse(job.done())
        self.turn(None)
        record = await asyncio.wait_for(job, 3)
        self.assertEqual(record["into"], "new")
        self.b.send.assert_awaited_once()

    async def test_second_turn_races_backend_send_next(self):
        self.b.can = self.b.can - {"queue"}
        self.turn("spring")
        attempts = 0

        async def racing_send(text, files, nonce):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                self.turn("summer")
                raise WaitTurn("busy")
            return "new"

        self.b.send_next = racing_send
        op, job = await self.held()
        self.turn(None)
        async with asyncio.timeout(3):
            while attempts < 1:
                await asyncio.sleep(.01)
        await asyncio.sleep(.05)
        self.assertFalse(job.done())
        self.assertEqual(self.w.ledger.lookup(op.nonce)["code"], "waiting")
        self.turn(None)
        record = await asyncio.wait_for(job, 3)
        self.assertEqual(record["into"], "new")
        self.assertEqual(attempts, 2)

    async def test_question_at_before_write_blocks_send_next(self):
        from backend import before_write

        async def send_opening_question(text, files, nonce):
            self.b.requests = {sessions.ASK.id: sessions.ASK}
            self.b.state = "needs_you"
            self.change()
            before_write.get()()
            raise AssertionError("must not write with open question")

        self.b.send_next = send_opening_question
        op = self.op("send", when="next")
        record = await op.execute()
        self.assertEqual((record["status"], record["code"]), ("rejected", "prompt_pending"))

    async def test_only_an_untouched_pause_expires_from_the_original_send_time(self):
        made = stamp() - 30_000
        paused = self.op("send", when="next", madeAt=made)
        issued = self.op("send", when="next", madeAt=made)
        for op in (paused, issued):
            self.assertIsNone(self.w.ledger.reserve(op.data))
        self.assertTrue(self.w.ledger.dispatch(issued.nonce))
        self.w.ledger.close()
        with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "phone")):
            book = ledger_mod.Ledger()
        self.addCleanup(book.close)
        with patch("ledger.now", return_value=made + 43_200_000):
            self.assertEqual(book.outcomes([paused.nonce])[0]["code"], "waiting")
        with patch("ledger.now", return_value=made + 43_200_001):
            no, maybe = book.outcomes([paused.nonce, issued.nonce])
            self.assertEqual((no["status"], no["code"]), ("rejected", "expired"))
            self.assertEqual(maybe["status"], "unknown")
        self.assertEqual(book.reserve(paused.data), no, "A later clock change cannot reopen it")
        self.assertEqual(book.reserve(issued.data), maybe)

    async def test_shutdown_and_restart_paused_semantics(self):
        # Shutdown during pre-write guard (untouched) returns row to 'held' -> 'paused' on restart.
        self.b.can = self.b.can - {"queue"}
        entered = asyncio.Event()
        gate = asyncio.Event()
        original_guard = sessions.sessions.Driver.guard

        async def stalling_guard(drv, op, pane):
            entered.set()
            await gate.wait()
            return await original_guard(drv, op, pane)

        op = self.op("send", when="next")
        with patch.object(sessions.sessions.Driver, "guard", stalling_guard):
            task = asyncio.create_task(op.execute())
            await asyncio.wait_for(entered.wait(), 3)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.w.ledger.close()
        with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "phone")):
            reopened = ledger_mod.Ledger()
        self.addCleanup(reopened.close)
        # Never unknown while nothing was written; paused requires non-full claim.
        self.assertEqual(reopened.lookup(op.nonce)["code"], "waiting")
        self.assertEqual(reopened.reserve(op.data, full=True)["type"], "error")
        self.assertIsNone(reopened.reserve(op.data, full=False))
        # A concurrent second replay sees held and does not take ownership twice.
        self.assertEqual(reopened.reserve(op.data, full=False)["code"], "waiting")
        # Cancel while paused succeeds across restart.
        reopened.close()
        with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "phone")):
            reopened2 = ledger_mod.Ledger()
        self.addCleanup(reopened2.close)
        cancel = action(dict(type="send.cancel", nonce="cancel_p1", target=op.nonce))
        self.assertEqual(reopened2.reserve(cancel)["status"], "delivered")
        self.assertEqual(reopened2.lookup(op.nonce)["code"], "gone")
        self.assertEqual(reopened2.reserve(op.data)["code"], "gone")

        # Shutdown AFTER Driver.write began (untouched() is False) must become unknown on restart.
        with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "phone2")):
            w2 = sessions.Bridge(self.root / "phone2")
        self.addCleanup(w2.ledger.close)
        w2.inbox.apply({sessions.TID: self.p.copy()}, set())
        b2 = sessions.FakeBackend(self.s.target)
        b2.can = b2.can - {"queue"}
        started = asyncio.Event()

        async def slow_write(text, files, nonce):
            started.set()
            await asyncio.Future()

        b2.send = slow_write
        w2.inbox.sessions.panes[sessions.TID].target = self.s.target
        w2.inbox.sessions.panes[sessions.TID].bind(b2)
        op2 = self.op("send", worker=w2, when="next")
        task2 = asyncio.create_task(op2.execute())
        await asyncio.wait_for(started.wait(), 3)
        task2.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task2
        w2.ledger.close()
        with patch.dict(os.environ, HERDR_LINK_STATE=str(self.root / "phone2")):
            reopened3 = ledger_mod.Ledger()
        self.addCleanup(reopened3.close)
        self.assertEqual(reopened3.lookup(op2.nonce)["status"], "unknown")

    async def test_cancel_racing_reserve_before_registration(self):
        self.turn("spring")
        op = self.op("send", when="next")
        cancel = self.op("send.cancel", target=op.nonce)
        ran = False

        def cancel_immediately():
            nonlocal ran
            if not ran:
                ran = True
                res = self.w.ledger.reserve(cancel.data)
                self.assertEqual(res["status"], "delivered")
                self.w.cancelled_holds = {op.nonce: True}

        self.w.at_reserve = cancel_immediately
        record = await op.execute()
        self.assertEqual((record["status"], record["code"]), ("rejected", "gone"))
        self.assertFalse(self.w.messages)
        self.assertFalse(self.b.calls)


class TerminalNextRaces(ClockedSend):
    """Deterministic terminal-route races around held -> written and send.cancel."""

    async def test_delayed_codex_keys_follow_the_live_title_not_a_stale_id(self):
        from run_codex_sessions import store
        import codex_sessions
        root = self.state / "rollouts"
        self.enterContext(patch.dict(os.environ, HERDR_LINK_CODEX_ROOTS=str(root)))
        first, second = "Orchard | grove", "Tool shed | grove"
        self.p["terminal_title"] = first
        with patch.object(codex_sessions, "_lookup", wraps=codex_sessions._lookup) as lookup:
            self.assertEqual((await self.execute(self.op()))["status"], "delivered")
            self.assertEqual(lookup.call_count, 1)  # the existing namesake veto only
        store(root, TID, "Orchard")
        store(root, "other", "Tool shed")
        for stage in ("offline", "held", "unknown", "missing", "no title", "after paste", "same", "namesake"):
            with self.subTest(stage=stage):
                self.window()
                self.p["terminal_title"] = first
                if stage == "held":
                    self.p["agent_status"] = "working"
                    job = asyncio.create_task(self.execute(self.op(when="next")))
                    await asyncio.sleep(.05)
                    self.p.update(terminal_title=second, agent_status="idle")
                    self.w.inbox.resync.set()
                    record = await job
                else:
                    if stage in ("offline", "unknown"):
                        self.p["terminal_title"] = second if stage == "offline" else "New title | grove"
                    if stage == "missing":
                        self.p["terminal_title"] = ""
                    if stage == "no title":
                        self.p.pop("terminal_title")
                        session = self.w.inbox.sessions.panes[TID]
                        session.target = replace(sessions.target(self.p), argv=("codex", "--no-daemon"))
                    if stage == "after paste":
                        self.on_key = lambda _: self.p.update(terminal_title=second)
                    if stage == "namesake":
                        store(root, "parked", name=None, title="Orchard")
                    record = await self.execute(self.op(madeAt=wire.now() - 60_000))
                # Only the title of another conversation stops it. One that is new, missing or shared proves nothing.
                if stage in ("same", "unknown", "missing", "no title", "namesake"):
                    self.assertEqual((record["status"], self.keys), ("delivered", ["mine", ["enter"]]))
                elif stage == "after paste":
                    self.assertEqual((record["status"], self.keys), ("unknown", ["mine"]))
                else:
                    self.assertEqual((record["status"], record["code"], self.keys), ("rejected", "changed", []))

    async def test_delayed_agy_keys_stop_only_for_another_live_lock(self):
        link = agy_link.AgyLink(lambda _: None, directory=self.state)
        self.w.inbox.sessions.providers["agy"] = link
        info = dict(foreground_process_group_id=77, foreground_processes=[dict(pid=78, name="agy", started_at=99)])
        self.enterContext(patch.object(herdr, "foreground", self.foreground))
        self.enterContext(patch.object(herdr, "process", return_value=info))
        locks = self.enterContext(patch.object(agy_link, "_held", return_value={}))
        self.window("agy")
        self.assertEqual((await self.execute(self.op()))["status"], "delivered")
        self.paint = lambda tid: editor("agy", "mine" if self.ms < 300 else self.drafts.get(tid, ""))
        self.assertEqual((await self.execute(self.op("again")))["status"], "delivered")
        locks.assert_not_called()
        for stage in ("lost", "switched", "two", "held", "after paste", "same"):
            with self.subTest(stage=stage):
                self.window("agy")
                locks.return_value = {TID: 3}
                link._look(TID, 78, True)
                if stage == "held":
                    self.p["agent_status"] = "working"
                    job = asyncio.create_task(self.execute(self.op(when="next")))
                    await asyncio.sleep(.05)
                    locks.return_value = {"other": 5}
                    self.p["agent_status"] = "idle"
                    self.w.inbox.resync.set()
                    record = await job
                else:
                    if stage == "after paste":
                        self.on_key = lambda _: setattr(locks, "return_value", {"other": 5})
                    locks.return_value = {"lost": {}, "switched": {"other": 5},
                                          "two": {TID: 3, "other": 5}}.get(stage, {TID: 3})
                    record = await self.execute(self.op(madeAt=wire.now() - 60_000))
                # A lock that is not there, or two between two conversations, prove nothing.
                if stage in ("same", "lost", "two"):
                    self.assertEqual((record["status"], self.keys), ("delivered", ["mine", ["enter"]]))
                elif stage == "after paste":
                    self.assertEqual((record["status"], self.keys), ("unknown", ["mine"]))
                else:
                    self.assertEqual((record["status"], record["code"], self.keys), ("rejected", "changed", []))

    async def test_ordinary_and_clear_pass_two_held(self):
        self.p["agent_status"] = "working"
        h1 = self.op("first", when="next")
        h2 = self.op("second", when="next")
        t1 = asyncio.create_task(self.execute(h1))
        t2 = asyncio.create_task(self.execute(h2))
        await asyncio.sleep(.05)
        self.assertFalse(t1.done() or t2.done())
        self.assertFalse(self.w.acting)
        ordinary = self.op("now")
        res = await self.execute(ordinary)
        self.assertEqual(res["status"], "delivered")
        self.assertNotIn("into", res)
        self.assertEqual(self.keys, ["now", ["enter"]])
        self.p["agent_status"] = "idle"
        self.w.inbox.resync.set()
        r1, r2 = await asyncio.gather(t1, t2)
        self.assertEqual((r1["status"], r2["status"]), ("delivered", "delivered"))
        self.assertNotIn("into", r1)
        self.assertNotIn("into", r2)
        self.assertEqual(self.keys, ["now", ["enter"], "first", ["enter"], "second", ["enter"]])

        # Ordinary /clear passes held send and changes conversation -> held rejects changed.
        self.window()
        self.p["agent_status"] = "working"
        held = self.op("stale", when="next")
        task = asyncio.create_task(self.execute(held))
        await asyncio.sleep(.05)
        self.on_key = lambda key: (
            self.p.update(agent_session=dict(kind="id", value="fresh_conv", agent="codex"), agent_status="idle")
            if key == ["enter"] else None
        )
        clear_res = await self.execute(self.op("/clear"))
        self.assertEqual(clear_res["status"], "delivered")
        self.w.inbox.resync.set()
        held_res = await task
        self.assertEqual((held_res["status"], held_res["code"]), ("rejected", "changed"))
        self.assertEqual(self.keys, ["/clear", ["enter"]])

    async def test_second_turn_races_last_read_and_after_paste(self):
        # Case A: Turn 2 begins right during no_prompt's last read before paste -> WaitTurn, sent once after Turn 2.
        self.p["agent_status"] = "working"
        op = self.op("after_two", when="next")
        task = asyncio.create_task(self.execute(op))
        await asyncio.sleep(.05)
        tripped = False
        real_api = self.api

        def api_start_turn2(method, **kwargs):
            nonlocal tripped
            res = real_api(method, **kwargs)
            if method == "pane.read" and not tripped:
                tripped = True
                self.p["agent_status"] = "working"
            return res

        with patch.object(herdr, "api", api_start_turn2):
            self.p["agent_status"] = "idle"
            self.w.inbox.resync.set()
            await asyncio.sleep(.6)
            self.assertTrue(tripped)
            self.assertFalse(task.done())
            self.assertFalse(self.effects)
            self.assertEqual(self.w.ledger.lookup(op.nonce)["code"], "waiting")
            self.p["agent_status"] = "idle"
            self.w.inbox.resync.set()
            record = await task
        self.assertEqual(record["status"], "delivered")
        self.assertNotIn("into", record)
        self.assertEqual(self.keys, ["after_two", ["enter"]])

        # Case B: Turn 2 begins AFTER paste and BEFORE Enter -> never presses Enter, returns unknown.
        self.window()
        self.p["agent_status"] = "working"
        op2 = self.op("halfway", when="next")
        task2 = asyncio.create_task(self.execute(op2))
        await asyncio.sleep(.05)
        self.on_key = lambda key: self.p.update(agent_status="working") if key == "halfway" else None
        self.p["agent_status"] = "idle"
        self.w.inbox.resync.set()
        record2 = await task2
        self.assertEqual(record2["status"], "unknown")
        self.assertNotIn("into", record2)
        self.assertEqual(self.keys, ["halfway"])

        # Case C: Backend turn starts right between no_prompt and before_send (check_input) -> WaitTurn, no paste.
        self.window()
        self.p["agent_status"] = "working"
        op3 = self.op("at_socket", when="next")
        task3 = asyncio.create_task(self.execute(op3))
        await asyncio.sleep(.05)
        session = self.w.inbox.sessions.panes[TID]
        session.backend = SimpleNamespace(turn=None, state="idle", requests={})
        tripped_c = False

        def api_flip_before_send(method, *, before_send=None, guard=None, **kwargs):
            nonlocal tripped_c
            if method == "pane.send_text" and not tripped_c:
                tripped_c = True

                def flip():
                    session.backend.turn = "late_turn"
                    session.backend.state = "working"
                    before_send()

                return real_api(method, before_send=flip, guard=guard, **kwargs)
            return real_api(method, before_send=before_send, guard=guard, **kwargs)

        with patch.object(herdr, "api", api_flip_before_send):
            self.p["agent_status"] = "idle"
            self.w.inbox.resync.set()
            await asyncio.sleep(.6)
            self.assertTrue(tripped_c)
            self.assertFalse(task3.done())
            self.assertFalse(self.effects)
            session.backend.turn = None
            session.backend.state = "idle"
            op3.wake.set()
            record3 = await task3
        self.assertEqual(record3["status"], "delivered")
        self.assertEqual(self.keys, ["at_socket", ["enter"]])

    async def test_cancel_every_phase_and_end_of_turn_races(self):
        # 1. Cancel middle of 3 held sends; 1st and 3rd stay in order.
        self.p["agent_status"] = "working"
        h1 = self.op("one", when="next")
        h2 = self.op("two", when="next")
        h3 = self.op("three", when="next")
        t1, t2, t3 = [asyncio.create_task(self.execute(h)) for h in (h1, h2, h3)]
        await asyncio.sleep(.05)
        c2 = await self.execute(sessions.Action(self.w, action(dict(type="send.cancel", nonce="cancel_m", target=h2.nonce))))
        self.assertEqual(c2["status"], "delivered")
        r2 = await t2
        self.assertEqual((r2["status"], r2["code"]), ("rejected", "gone"))
        self.p["agent_status"] = "idle"
        self.w.inbox.resync.set()
        r1, r3 = await asyncio.gather(t1, t3)
        self.assertEqual((r1["status"], r3["status"]), ("delivered", "delivered"))
        self.assertEqual(self.keys, ["one", ["enter"], "three", ["enter"]])

        # 2. Cancel while waiting in send_order behind an ordinary send.
        self.window()
        self.paint = lambda tid: " " if self.ms < 500 else editor("codex", self.drafts.get(tid, ""))
        ordinary = self.op("first_ord")
        held_behind = self.op("behind_ord", when="next")
        to = asyncio.create_task(self.execute(ordinary))
        th = asyncio.create_task(self.execute(held_behind))
        await asyncio.sleep(.1)
        cb = await self.execute(sessions.Action(self.w, action(dict(type="send.cancel", nonce="cancel_b", target=held_behind.nonce))))
        self.assertEqual(cb["status"], "delivered")
        rh = await th
        self.assertEqual((rh["status"], rh["code"]), ("rejected", "gone"))
        self.assertEqual((await to)["status"], "delivered")
        self.assertEqual(self.keys, ["first_ord", ["enter"]])

        # 3. Cancel racing end of turn BEFORE dispatch -> cancel wins, zero writes.
        self.window()
        self.p["agent_status"] = "working"
        op_before = self.op("before_d", when="next")
        tb = asyncio.create_task(self.execute(op_before))
        await asyncio.sleep(.05)
        orig_persist = self.w.persist
        cancel_res = {}

        async def cancel_before_dispatch(method, *args):
            if method == "dispatch" and args == (op_before.nonce,) and not cancel_res:
                cancel_res["reply"] = await orig_persist("reserve", action(dict(
                    type="send.cancel", nonce="cancel_pre", target=op_before.nonce)), False)
            return await orig_persist(method, *args)

        with patch.object(self.w, "persist", cancel_before_dispatch):
            self.p["agent_status"] = "idle"
            self.w.inbox.resync.set()
            rb = await tb
        self.assertEqual(cancel_res["reply"]["status"], "delivered")
        self.assertEqual((rb["status"], rb["code"]), ("rejected", "gone"))
        self.assertFalse(self.effects)

        # 4. Cancel racing end of turn AFTER dispatch (before paste) -> cancel busy, delivers once.
        self.window()
        self.p["agent_status"] = "working"
        op_after = self.op("after_d", when="next")
        ta = asyncio.create_task(self.execute(op_after))
        await asyncio.sleep(.05)
        cancel_after = {}
        real_api = self.api

        def cancel_on_read(method, **kwargs):
            if method == "pane.read" and not cancel_after:
                cancel_after["reply"] = self.w.ledger.reserve(action(dict(
                    type="send.cancel", nonce="cancel_post", target=op_after.nonce)))
            return real_api(method, **kwargs)

        with patch.object(herdr, "api", cancel_on_read):
            self.p["agent_status"] = "idle"
            self.w.inbox.resync.set()
            ra = await ta
        self.assertEqual((cancel_after["reply"]["status"], cancel_after["reply"]["code"]), ("rejected", "busy"))
        self.assertEqual(ra["status"], "delivered")
        self.assertEqual(self.keys, ["after_d", ["enter"]])

        # 5. Cancel during Redraw retry (after release_send returned reserved -> held) -> cancel wins!
        self.window()
        self.paint = lambda tid: " "
        op_redraw = self.op("redraw_c", when="next")
        tr = asyncio.create_task(self.execute(op_redraw))
        await asyncio.sleep(.1)
        cr = await self.execute(sessions.Action(self.w, action(dict(type="send.cancel", nonce="cancel_r", target=op_redraw.nonce))))
        self.assertEqual(cr["status"], "delivered")
        rr = await tr
        self.assertEqual((rr["status"], rr["code"]), ("rejected", "gone"))
        self.assertFalse(self.effects)

        # 6. Cancel AFTER paste before Enter -> cancel busy, delivers once.
        self.window()
        self.p["agent_status"] = "working"
        op_mid = self.op("mid_write", when="next")
        tm = asyncio.create_task(self.execute(op_mid))
        await asyncio.sleep(.05)
        cancel_mid = {}

        def cancel_after_paste(key):
            if key == "mid_write":
                cancel_mid["reply"] = self.w.ledger.reserve(action(dict(
                    type="send.cancel", nonce="cancel_mid", target=op_mid.nonce)))

        self.on_key = cancel_after_paste
        self.p["agent_status"] = "idle"
        self.w.inbox.resync.set()
        rm = await tm
        self.assertEqual((cancel_mid["reply"]["status"], cancel_mid["reply"]["code"]), ("rejected", "busy"))
        self.assertEqual(rm["status"], "delivered")
        self.assertEqual(self.keys, ["mid_write", ["enter"]])

        # 7. Cancel AFTER Esc was pressed by close=True (before any paste) -> cancel busy!
        from daily_cases import page_screen
        self.window("claude")
        page = page_screen("claude", "status")
        self.w.inbox.command(self.p, "/status", self.wall - 100)
        self.paint = lambda tid: page
        parsed, pending, stamp_val, view = herdr.inspect_dialog(self.p, command=True)
        self.w.inbox.observe(self.p, parsed, pending, stamp_val, view)
        self.assertIn(TID, self.w.inbox.menus)
        op_close = self.op("after_esc", when="next", close=True)
        cancel_esc = {}

        def on_esc(key):
            if key == ["esc"]:
                cancel_esc["reply"] = self.w.ledger.reserve(action(dict(
                    type="send.cancel", nonce="cancel_esc", target=op_close.nonce)))
                self.paint = lambda tid: editor("claude", self.drafts.get(tid, ""))

        self.on_key = on_esc
        rc = await self.execute(op_close)
        self.assertEqual((cancel_esc["reply"]["status"], cancel_esc["reply"]["code"]), ("rejected", "busy"))
        self.assertEqual(rc["status"], "delivered")
        self.assertEqual(self.keys, [["esc"], "after_esc", ["enter"]])

    async def test_expiry_after_12_hours_clocked(self):
        self.p["agent_status"] = "working"
        op = self.op("too_late", when="next", madeAt=self.wall - 43_200_000 + 1200)
        record = await self.execute(op)
        self.assertEqual((record["status"], record["code"]), ("rejected", "expired"))
        self.assertGreaterEqual(self.ms, 1200)
        self.assertFalse(self.effects)

    async def test_resting_when_next_and_worker_wire(self):
        import worker as worker_mod
        # Resting session: when="next" behaves as an ordinary send (no waiting notice, no into).
        op = self.op("right_now", when="next")
        record = await self.execute(op)
        self.assertEqual((record["status"], record["code"]), ("delivered", ""))
        self.assertNotIn("into", record)
        self.assertFalse(self.notices)
        self.assertEqual(self.keys, ["right_now", ["enter"]])

        # Wire validation for when and send.cancel.
        for bad in (dict(when="later"), dict(when=None), dict(when="next", mode="fill")):
            with self.assertRaisesRegex(Reject, "invalid"):
                action(dict(type="send", nonce="valid_001", id=TID, agent="codex", key="k",
                            text="hi", mode="submit", madeAt=self.wall) | bad)
        with self.assertRaisesRegex(Reject, "invalid"):
            action(dict(type="send.cancel", nonce="valid_002", target="bad"))

        # Worker advertises features, validates send.cancel as an action, and routes folders.
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.dict(os.environ, HERDR_LINK_STATE=str(root / "wstate")):
            w = worker_mod.Worker()
        try:
            sent = []
            w.send = lambda msg, **kw: sent.append(msg) or True
            w.inbox.connect = lambda: None
            w.look = False
            w.connection(dict(type="conn.open", resumed=False, route="direct", rtt=10), 1)
            welcome = next(m for m in sent if m["type"] == "welcome")
            self.assertLessEqual({"send.next", "send.recall", "launch.folders", "close.clean"}, set(welcome["features"]))
            w.line(b'{"type":"send.cancel","conn":1,"nonce":"cancel_bad","target":"x"}')
            bad_cancel = next(m for m in sent if m.get("nonce") == "cancel_bad")
            self.assertEqual((bad_cancel["type"], bad_cancel["status"], bad_cancel["code"]),
                             ("result", "rejected", "invalid"))
            fake_history = SimpleNamespace(page=AsyncMock(return_value=dict(
                type="folders", nonce="folders_w1", items=[])))
            w.history = fake_history
            w.line(b'{"type":"folders","conn":1,"nonce":"folders_w1"}')
            await asyncio.gather(*list(w.pending))
            reply = next(m for m in sent if m.get("nonce") == "folders_w1")
            self.assertEqual(reply, dict(type="folders", nonce="folders_w1", items=[]))
        finally:
            await w.persist("close")
            for pool in (w.readers, w.background_readers, w.scanners, w.pool, w.storage):
                pool.shutdown(wait=False, cancel_futures=True)


class Phone(unittest.TestCase):
    def start(self, phone, server, **args):
        server.change(status="working", text="running")
        phone.wait_card(state="working")
        data = dict(text="after", when="next", madeAt=stamp(), nonce="after_01") | args
        phone.act("send", "pending", "waiting", **data)
        return data

    def test_features_and_validation(self):
        with fixture() as (phone, server):
            self.assertLessEqual({"send.next", "send.recall", "launch.folders", "close.clean"}, set(phone.features))
            for args in (dict(when="later"), dict(when=None), dict(when="next", mode="fill")):
                phone.act("send", "rejected", "invalid", text="a", **args)
            phone.act("send.cancel", "rejected", "invalid", target="bad")
            phone.act("send.cancel", "rejected", "busy", target="missing1")
            phone.act("launch", "rejected", "gone", kind="shell", folder="f_missing")
            self.assertFalse(server.effects)
            self.assertNotIn("into", phone.act("send", text="a", when="next"))
            self.assertNotIn("into", phone.act("send", text="b", mode="fill"))

    def test_ordinary_passes_two_held(self):
        with fixture() as (phone, server):
            first = self.start(phone, server)
            second = dict(first, text="last", nonce="after_02")
            phone.act("send", "pending", "waiting", **second)
            phone.send("conn.close")
            phone.open()
            phone.act("send", "pending", "waiting", **first)
            phone.act("send", "rejected", "mismatch", **{k: v for k, v in first.items() if k != "when"})
            self.assertNotIn("into", phone.act("send", text="now"))
            self.assertEqual(len(server.effects), 2)
            server.change(status="idle", text="ready")
            for req in (first, second):
                self.assertNotIn("into", phone.outcome(req["nonce"]))
                phone.act("send", **req)
            self.assertEqual([r["text"] for r in server.items[TID][1:]], ["now", "after", "last"])

    def test_restart_while_held(self):
        with fixture() as (phone, server):
            data = self.start(phone, server)
            phone.finish()
            phone.start()
            phone.act("send", "rejected", "mismatch", **dict(data, text="other"))
            phone.act("send", "pending", "waiting", **data)
            self.assertFalse(server.effects)
            server.change(status="idle", text="ready")
            phone.outcome(data["nonce"])
            phone.finish()
            phone.start()
            phone.act("send", **data)
            self.assertEqual(len(server.effects), 2)

    def test_cancel_either_waiter_and_replay(self):
        with fixture() as (phone, server):
            first = self.start(phone, server)
            second = dict(first, text="last", nonce="after_02")
            phone.act("send", "pending", "waiting", **second)
            for i, item in enumerate((second, first)):
                args = dict(nonce=f"cancel_{i}", target=item["nonce"])
                record = phone.act("send.cancel", **args)
                self.assertEqual(phone.act("send.cancel", **args), record)
                phone.act("send.cancel", "rejected", "busy", target=item["nonce"])
                phone.act("send.cancel", "rejected", "mismatch", **dict(args, target="other_01"))
            server.change(status="idle", text="ready")
            phone.finish()
            phone.start()
            for item in (first, second):
                phone.issue("send", **item)
                self.assertEqual(phone.get("result", lambda m: m["nonce"] == item["nonce"])["status"], "rejected")
            self.assertFalse(server.effects)

    def test_cancel_after_first_write(self):
        with fixture(stall=True) as (phone, server):
            data = self.start(phone, server)
            server.change(status="idle", text="ready")
            self.assertTrue(server.entered.wait(3))
            phone.act("send.cancel", "rejected", "busy", target=data["nonce"])
            server.allow.set()
            phone.outcome(data["nonce"])
            phone.act("send.cancel", "rejected", "busy", target=data["nonce"])
            self.assertEqual(len(server.effects), 2)

    def test_terminal_prompt_and_new_recipient(self):
        for reason in ("changed", "prompt_pending"):
            with self.subTest(reason=reason), fixture() as (phone, server):
                data = self.start(phone, server)
                if reason == "changed":
                    server.panes[TID]["agent_session"]["value"] = "other"
                    server.change(status="idle", text="ready")
                else:
                    server.change(status="blocked", text="approve:1")
                phone.outcome(data["nonce"], "rejected", reason)
                self.assertFalse(server.effects)


class Folders(unittest.IsolatedAsyncioTestCase):
    setUp = archive.Listing.setUp
    claude = archive.Listing.claude

    async def test_folders(self):
        folders = [self.home / name for name in ("a/api", "b/api", ".hidden/api", "temp/api", "gone")]
        for item in folders[:-1]:
            item.mkdir(parents=True)
        self.panes[TID] = dict(project=str(folders[0]), kind="shell")
        for i, cwd in enumerate([*folders, folders[1]]):
            path = self.claude(f"row{i}", archive.user(f"row{i}", cwd, "a"))
            os.utime(path, (i+1, i+1))
        with patch.object(history, "TEMPORARY", (str(self.home / "temp"),)):
            response = await self.view.page(dict(type="folders", nonce="folders1"), 1)
            self.assertEqual(response["type"], "folders")
            a, b = response["items"]
            self.assertEqual([r["path"] for r in (a, b)], ["~/b/api", "~/a/api"])
            self.assertEqual([r["name"] for r in (a, b)], ["api", "api"])
            self.assertEqual([r["open"] for r in (a, b)], [False, True])
            self.assertEqual([r["at"] for r in (a, b)], [6000, 1000])
            self.assertNotEqual(a["ref"], b["ref"])
            self.assertTrue(a["ref"].startswith("f_"))
            self.view.disconnect()
            folders[1].rename(self.home / "moved")
            with self.assertRaisesRegex(Reject, "folder_gone"):
                self.view.folder(a["ref"])

    async def test_large_index(self):
        projects = [self.cwd / str(i) for i in range(42)]
        for path in projects:
            path.mkdir()
        rows = tuple(history.Conversation("claude", str(i), (), (), str(projects[max(0, i-4958)]),
                                          "", 5000-i, None, "", "") for i in range(5000))
        self.view.index.rows = rows
        self.view.index.complete = True
        with patch.object(self.view.index, "scan"):
            t0 = time.perf_counter()
            hist = await self.view.page(dict(type="history.list", nonce="hist_5000"), 1)
            hist_ms = (time.perf_counter() - t0) * 1000
            t1 = time.perf_counter()
            reply = await self.view.page(dict(type="folders", nonce="folders2", query="ignored", limit=999), 1)
            folders_ms = (time.perf_counter() - t1) * 1000
            reply2 = await self.view.page(dict(type="folders", nonce="folders3"), 1)
        self.assertEqual(len(hist["items"]), 40)
        self.assertEqual(len(reply["items"]), 40)
        self.assertEqual([r["name"] for r in reply["items"]], [str(i) for i in range(40)])
        self.assertEqual([r["ref"] for r in reply["items"]], [r["ref"] for r in reply2["items"]])
        # Both complete well within the 300ms warm history budget.
        self.assertLess(folders_ms, max(hist_ms * 5, 100))

    async def test_launch_folder_in_process_and_vanished_races(self):
        import arbiter
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(arbiter, "directory", return_value=root))
        w = sessions.Bridge(root / "state")
        self.addCleanup(w.ledger.close)
        w.history = self.view
        open_dir = self.home / "proj_open"
        closed_dir = self.home / "proj_closed"
        vanish_dir = self.home / "proj_vanish"
        race_snap = self.home / "proj_race_snap"
        race_send = self.home / "proj_race_send"
        file_dir = self.home / "proj_file"
        for d in (open_dir, closed_dir, vanish_dir, race_snap, race_send, file_dir):
            d.mkdir()
        for i, d in enumerate((open_dir, closed_dir, vanish_dir, race_snap, race_send, file_dir)):
            p = self.claude(f"f{i}", archive.user(f"f{i}", d, "hi"))
            os.utime(p, (i + 1, i + 1))
        self.panes[TID] = dict(project=str(open_dir), kind="shell")
        listing = await self.view.page(dict(type="folders", nonce="folders_l"), 1)
        by_name = {item["name"]: item for item in listing["items"]}
        self.assertTrue(by_name["proj_open"]["open"])
        self.assertFalse(by_name["proj_closed"]["open"])

        created = []

        def make_api(on_snapshot=None, on_create=None):
            def fake_api(method, *, before_send=None, guard=None, **params):
                if method == "session.snapshot":
                    if on_snapshot:
                        on_snapshot()
                    return dict(snapshot=dict(
                        panes=[dict(terminal_id=TID, pane_id="w1:pa", workspace_id="w1", cwd=str(open_dir))],
                        focused_workspace_id="w2",
                    ))
                if method == "tab.create":
                    if on_create:
                        on_create()
                    if before_send:
                        before_send()
                    created.append(dict(params))
                    return dict(root_pane=dict(terminal_id="term_new", pane_id="w1:pnew"))
                raise AssertionError(method)
            return fake_api

        # Opens in workspace of open session (w1), else focused (w2).
        with patch.object(herdr, "api", make_api()):
            r1 = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder=by_name["proj_open"]["ref"], nonce="launch_01"))).execute()
            r2 = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder=by_name["proj_closed"]["ref"], nonce="launch_02"))).execute()
            # Replay with same nonce and different folder -> mismatch.
            rm = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder=by_name["proj_closed"]["ref"], nonce="launch_01"))).execute()
            # Unknown ref -> gone.
            ru = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder="f_unknown", nonce="launch_03"))).execute()
        self.assertEqual((r1["status"], r2["status"]), ("delivered", "delivered"))
        self.assertEqual((rm["status"], rm["code"]), ("rejected", "mismatch"))
        self.assertEqual((ru["status"], ru["code"]), ("rejected", "gone"))
        self.assertEqual([(c["workspace_id"], c["cwd"]) for c in created],
                         [("w1", str(open_dir)), ("w2", str(closed_dir))])

        # 1. Folder vanished before launch -> folder_gone, nothing created.
        created.clear()
        vanish_dir.rename(self.home / "proj_vanished_moved")
        with patch.object(herdr, "api", make_api()):
            rv = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder=by_name["proj_vanish"]["ref"], nonce="launch_04"))).execute()
        self.assertEqual((rv["status"], rv["code"]), ("rejected", "folder_gone"))
        self.assertFalse(created)

        # 2. Folder replaced by regular file -> folder_gone, nothing created.
        file_dir.rename(self.home / "proj_file_moved")
        file_dir.write_text("not a dir")
        with patch.object(herdr, "api", make_api()):
            rf = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder=by_name["proj_file"]["ref"], nonce="launch_05"))).execute()
        self.assertEqual((rf["status"], rf["code"]), ("rejected", "folder_gone"))
        self.assertFalse(created)

        # 3. Folder vanishes during session.snapshot -> folder_gone, nothing created.
        with patch.object(herdr, "api", make_api(
                on_snapshot=lambda: race_snap.rename(self.home / "proj_race_snap_moved"))):
            rs = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder=by_name["proj_race_snap"]["ref"], nonce="launch_06"))).execute()
        self.assertEqual((rs["status"], rs["code"]), ("rejected", "folder_gone"))
        self.assertFalse(created)

        # 4. Folder vanishes right before tab.create before_send -> folder_gone, nothing created.
        with patch.object(herdr, "api", make_api(
                on_create=lambda: race_send.rename(self.home / "proj_race_send_moved"))):
            rc = await sessions.Action(w, action(dict(
                type="launch", kind="shell", folder=by_name["proj_race_send"]["ref"], nonce="launch_07"))).execute()
        self.assertEqual((rc["status"], rc["code"]), ("rejected", "folder_gone"))
        self.assertFalse(created)

    def test_exclusive(self):
        for key in ("ref", "path", "resume", "folderKey", "reopen"):
            with self.subTest(key=key), self.assertRaisesRegex(Reject, "invalid"):
                action(dict(type="launch", nonce="new_task", kind="codex", folder="f_first", **{key: TID}))

    def test_fresh_launch(self):
        for name, workspace in (("open", "w1"), ("closed", "w2")):
            with self.subTest(workspace=workspace), fixture(real_worker=True, anywhere=True) as (phone, server):
                folder = phone.base / name
                folder.mkdir()
                if name == "open":
                    server.panes[TID].update(cwd=str(folder), foreground_cwd=str(folder))
                archive.record(phone.base, "claude", folder)
                key = phone.issue("folders")
                item, = phone.get("folders", lambda m: m["nonce"] == key)["items"]
                args = dict(kind="codex", folder=item["ref"], access="ask", nonce="start_01")
                phone.act("launch", **args)
                phone.act("launch", "rejected", "mismatch", **dict(args, folder="f_other"))
                self.assertEqual(server.effects[0][1]["workspace_id"], workspace)
                self.assertEqual(server.effects[0][1]["cwd"], str(folder))
                self.assertNotIn("resume", server.effects[1][1].get("args", ()))
                phone.finish()
                phone.start()
                phone.act("launch", "rejected", "gone", **dict(args, nonce="start_02"))
                self.assertEqual(len(server.effects), 2)
        with fixture(real_worker=True, anywhere=True) as (phone, server):
            vanishing = phone.base / "disappearing"
            vanishing.mkdir()
            archive.record(phone.base, "claude", vanishing)
            key = phone.issue("folders")
            item, = phone.get("folders", lambda m: m["nonce"] == key)["items"]
            vanishing.rename(phone.base / "elsewhere")
            phone.act("launch", "rejected", "folder_gone", kind="codex", folder=item["ref"], access="ask", nonce="start_03")
            self.assertFalse(server.effects)


if __name__ == "__main__":
    unittest.main(verbosity=2)
