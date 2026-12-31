"""Reserve, serialize and complete a single operation, using one session binding."""
import asyncio
import fcntl
from contextlib import AsyncExitStack
import time

import arbiter
import codex_sessions
import herdr
import ledger
import looks
from screen import ScreenAction, QUEUE_KEYS, Redraw, paste, steps, turn
from sessions import SCREEN, SettledElsewhere, elsewhere, target
import trouble
from wire import Reject, WaitTurn, now, require, result


# Preserve the input helpers imported by the recognizer and evidence suites.
__all__ = ["Action", "QUEUE_KEYS", "Redraw", "paste", "steps", "turn", "now"]

WAITING = {
    "busy": "正在等 Mac 上的会话空下来。",
    "draft": "正在等上一条消息发出。",
    "prompt_pending": "正在等终端画面稳定下来。",
    "bottom": "正在等输入框就绪。",
    "unavailable": "正在等 Mac 响应。",
}


async def cancel_waiters(*tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class Action(ScreenAction):
    delayed = False  # Direct screen actions start immediately.

    async def execute(self, full=False):
        # The single SQLite thread serializes lookup and reservation. A
        # second request must not sit behind the whole first operation.
        self.driver = self.inbox.sessions.reserve(self)
        # Includes old outbox entries arriving on a new connection. Use the
        # same age at which an ordinary send gets its waiting notice.
        self.delayed = self.kind == "send" and (
            not self.received_online or self.data["madeAt"] < getattr(self.inbox.sessions, "online_at", 0)
            or now() - self.data["madeAt"] >= 1500)
        # Before the first wait: it was written for what the window shows now.
        self.meant = self.kept = getattr(self.live(), "conversation", None) if self.data.get("when") else None
        self.began = time.monotonic()
        try:
            # One step with the reservation, so that no restart finds only half of it.
            saved = await self.worker.persist("reserve", self.data, full, *([self.meant] if self.meant else []))
        except Exception:
            return result(self.nonce, "unknown", "unavailable", self.target)
        if saved is not None:
            if self.kind == "send.cancel" and saved.get("status") == "delivered":
                target = self.data["target"]
                held = getattr(self.worker, "held_sends", {}).get(target)
                if held:
                    held.cancelled.set()
                    if held.slot:
                        held.slot.set()
                else:
                    cancelled = vars(self.worker).setdefault("cancelled_holds", {})
                    cancelled[target] = True
                    while len(cancelled) > 256:
                        del cancelled[next(iter(cancelled))]
            return saved
        held_map = None
        if self.data.get("when"):
            held_map = vars(self.worker).setdefault("held_sends", {})
            self.cancelled = asyncio.Event()
            self.wake = asyncio.Event()
            self.slot = None
            self.dispatching = False
            self.lost = self.refused = None
            if self.nonce in getattr(self.worker, "cancelled_holds", ()):
                self.worker.cancelled_holds.pop(self.nonce, None)
                self.cancelled.set()
            held_map[self.nonce] = self
        try:
            if self.data.get("when"):
                # One that comes again after a restart belongs where it did before.
                self.meant = self.kept = await self.worker.persist("mean", self.nonce, self.meant)
            if self.kind == "send.cancel":
                self.worker.acting.discard(self)
                tid = await self.worker.persist("recall_target", self.nonce)
                require(tid, "busy")
                self.tid = tid
                self.driver = self.inbox.sessions.reserve(self)
                require(self.driver is not SCREEN, "busy")
                self.connected()
                p = await self.worker.io(herdr.resolve, self.tid)
                self.connected()
                await self.driver.cancel(self, p)
                # The same words, typed at the Mac later, are another message.
                self.worker.feeds.retire(self.data["target"])
                return await self.finish("delivered")
            if "reopen" in self.data:
                from screen_reopen import reopen
                async with AsyncExitStack() as activity:
                    code = await reopen(self, activity)
                # Messages that waited follow at once, so the window has to be free.
                return await self.finish("delivered", code)
            async with AsyncExitStack() as activity:
                await self.perform(activity)
                if self.kind == "launch" and self.data["kind"] != "shell":
                    if "resume" in self.data and not self.issued:
                        return await self.finish("delivered", "open")
                    await self.start_agent()
                    if "resume" in self.data:
                        self.worker.spawn(self.serial, self.wait_for_binding(self.resuming.pop_all()))
                    if self.first:
                        return await self.first_message()
                    if self.scope:
                        # No draft means only a final result. Hand off both
                        # locks without a gap, so the app can open the tab now.
                        self.worker.spawn(self.serial, self.watch_start(activity.pop_all()))
        except SettledElsewhere:
            # A confirmed loss to another answer is final even for a
            # multi-select whose reply had already been submitted.
            return await self.finish("rejected", "prompt_changed")
        except Exception as exc:
            if "reopen" in self.data and self.issued:
                self.target = None  # Only a matching relay can publish the replacement id.
                failed = getattr(self, "reopen_ended", False) and (
                    not getattr(self, "reopen_starting", False) or isinstance(exc, Reject) and str(exc) == "reopen_failed")
                if failed:
                    return await self.finish("rejected", "reopen_failed")
                return await self.finish("unknown", "reopen_unconfirmed")
            if self.kind == "answer":
                self.inbox.request_screen(self.tid)
                if "options" in self.data:
                    if self.issued:
                        return await self.finish("unknown", "submit_uncertain")
                    if self.tick_issued:
                        return await self.finish("rejected", "ticks_changed")
            if self.first and self.target:
                return await self.finish("delivered", "not_sent")
            code = str(exc) if isinstance(exc, Reject) else "unavailable"
            if self.kind == "send.cancel" and not self.issued:
                code = "offline" if self.serial != self.worker.serial else "busy"
                return await self.finish("rejected", code)
            if self.kind == "send" and code == "unknown_command":
                return await self.finish("rejected", code)
            if self.kind == "launch" and self.target and code == "busy":
                return await self.finish("delivered", "busy")
            return await self.finish("unknown" if self.issued else "rejected", code)
        finally:
            if held_map is not None:
                held_map.pop(self.nonce, None)
        return await self.finish("delivered")

    async def perform(self, activity):
        self.connected()
        if self.kind == "look.set":
            self.look, self.reload = await looks.request(self.worker, self)
            return
        if self.kind == "send" and self.data.get("agent") == "shell":
            # A shell card can briefly appear while its old Claude is reopening.
            with await self.worker.io(arbiter.open_file, (("reopen", self.tid), "shell"), ".lock") as marker:
                try:
                    arbiter.lock(marker, fcntl.LOCK_SH)
                except BlockingIOError:
                    raise Reject("busy")
        if self.data.get("when"):
            await self.take_turn(activity, held=True)
            return await self.send_next()
        if self.kind in ("send", "rename"):
            # Preserve the order of sends and renames without holding a
            # terminal lock or delaying an answer while the editor repaints.
            await self.take_turn(activity)
        if self.kind == "send":
            return await self.send_when_ready(activity)
        if self.kind == "launch":
            # A folder check must not hold the reference shared by all @focused launches.
            return await self.launch(activity)
        await activity.enter_async_context(arbiter.active(self.worker, self.tid))
        async with arbiter.hold(self.worker, self.tid):
            self.connected()
            p = await self.worker.io(herdr.resolve, self.tid)
            self.connected()
            if self.kind == "stop" and self.requested_turn:
                # Workers may receive the session fields in a different order.
                claim = herdr.recipient(p), *self.requested_turn[1:]
                await activity.enter_async_context(arbiter.stop_claim(self.worker, self.tid, claim))
            first = await self.driver.act(self, p)
        # Observers and other actions can proceed during confirmation.
        # Launch holds the new terminal (not the reference) through Enter.
        if self.kind in ("stop", "answer"):
            await self.driver.confirm(self, p, first)

    async def take_turn(self, activity, *, held=False):
        lines = vars(self.worker).setdefault("held_order" if held else "send_order", {})
        line = lines.setdefault(self.tid, [])
        turn = asyncio.Event()
        line.append(turn)

        def release():
            line.remove(turn)
            if line:
                line[0].set()
            else:
                del lines[self.tid]

        activity.callback(release)
        if line[0] is not turn:
            self.worker.acting.discard(self)
            if self.kind == "send":
                self.check_time()
                if self.data.get("when"):
                    self.delayed = True
                    self.slot = turn
                    if held:
                        await self.tell_waiting(result(self.nonce, "pending", "waiting")["message"])
                try:
                    await asyncio.wait_for(turn.wait(), (self.data["madeAt"] + 43_200_001 - now()) / 1000)
                except TimeoutError:
                    raise Reject("expired")
                finally:
                    self.slot = None
                self.check_time()
            else:
                await turn.wait()
            self.worker.acting.add(self)

    async def tell_waiting(self, message):
        if self.told_waiting or self.issued or self.text_issued or self.worker.stop.is_set():
            return
        self.told_waiting = True
        self.worker.send(dict(result(self.nonce, "pending", "waiting", self.tid), message=message))

    async def waiting_notice(self):
        await asyncio.sleep(1.5)
        if self.untouched() and ledger.elapsed() < self.wait_until:
            await self.tell_waiting(WAITING[self.wait_code])

    async def wait_for_screen(self, delay, change):
        self.worker.acting.discard(self)
        left = min(delay, self.data["madeAt"] + 43_200_001 - now())
        if self.wait_until is not None:
            left = min(left, self.wait_until - ledger.elapsed())
        self.connected()
        self.check_time()
        if self.data.get("when") and self.wake.is_set():
            self.wake.clear()
            return
        events = [self.worker.stop, self.inbox.resync, self.inbox.check_screens]
        if self.data.get("when"):
            events.extend((self.cancelled, self.wake))
        if change:
            events.append(change.finished)
        # The inbox owns these events and clears them itself. An old set
        # bit must never drive a spin loop while the phone is disconnected.
        reads = [asyncio.create_task(event.wait()) for event in events if not event.is_set()]
        try:
            await asyncio.wait(reads, timeout=left / 1000, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await cancel_waiters(*reads)

    def refresh_driver(self):
        if self.untouched() and not self.dispatching:
            self.driver = SCREEN if getattr(self, "screen_only", False) else self.inbox.sessions.reserve(self)

    def short_loss(self):
        """A held one that the provider has not taken: look again for up to a minute."""
        if self.refused is None:
            self.refused = ledger.elapsed()
        return self.untouched() and ledger.elapsed() - self.refused < 60_000

    def live(self):
        session = self.inbox.sessions.panes.get(self.tid)
        return session.driver if session else SCREEN

    def check_window(self, initial, current, view):
        """At each locked screen write. The same process can have resumed another conversation."""
        if not self.delayed and (self.serial == self.worker.serial or now() - self.data["madeAt"] < 1500):
            return
        if not current["agent_session"] or current["kind"] not in ("codex", "agy"):
            return
        ref = herdr.session_ref(current)
        if not ref or ref["kind"] != "id":
            return
        # Another conversation stops it. That nothing can be proved does not: most sessions are what they were.
        if current["kind"] == "agy":
            link = self.inbox.sessions.providers.get("agy")
            pid = self.input_process and self.input_process[0]
            seen = link._look(self.tid, pid, True) if link and type(pid) is int and pid > 1 else None
            require(seen in (None, ref["value"]), "changed")
        else:
            require(codex_sessions.shows(current, ref["value"], view) is not False, "changed")

    def check_meant(self, p):
        """Hours can pass before a held message goes, and after /clear or /resume at the
        Mac Herdr names the old conversation until the next message. Only the provider
        knows what the window shows. Without it a short loss is waited for."""
        if self.meant is None:
            return
        live = self.live()
        if live is not SCREEN and (self.driver is not SCREEN or live.shows(p)):
            self.lost = None
            return
        if self.lost is None:
            self.lost = ledger.elapsed()
        require(ledger.elapsed() - self.lost < 60_000, "changed")
        if self.untouched():
            raise WaitTurn("busy")
        raise Reject("busy")

    def check_next(self, p):
        live = self.live()
        if live is not SCREEN:
            if self.meant is None:
                self.meant = live.conversation
            require(live.conversation == self.meant, "changed")
        session = self.inbox.sessions.panes.get(self.tid)
        backend = session.backend if session else None
        queue = (self.driver is not SCREEN and p["kind"] == "codex" and session and session.has("queue")
                 and bool(backend and backend.turn) and hasattr(backend, "send_next"))
        running = backend and (backend.turn or backend.state == "working")
        if self.driver is SCREEN or not session or not session.has("turn"):
            running = running or turn(p)
        # A question that can wait is open while the turn goes on. The queue does not take anything then.
        asks = session and (session.pending or session.locked or session.unshown or backend and backend.requests)
        if running and (not queue or asks):
            self.lost = None
            if self.untouched():
                raise WaitTurn("busy")
            raise Reject("busy")
        self.check_meant(p)
        require(p["agent_status"] != "blocked" and not (backend and (backend.requests or backend.state == "needs_you"))
                and not (session and (session.pending or session.locked or session.unshown))
                and (self.tid not in self.inbox.dialogs or self.data.get("close")
                     or self.driver is not SCREEN and session and session.browsing(p)), "prompt_pending")

    async def send_next(self):
        # Only the head checks the turn. While it runs, ordinary sends,
        # including /clear and /resume, have the whole input lane.
        self.initial = None
        while True:
            self.connected()
            self.check_time()
            self.wake.clear()
            try:
                try:
                    p = await self.worker.io(herdr.resolve, self.tid)
                except (OSError, herdr.ApiError):
                    pass  # use the ordinary bounded retry below
                else:
                    self.check_recipient(p)
                    if self.initial is None:
                        self.initial = p
                    else:
                        self.check_target(self.initial, p)
                    self.refresh_driver()
                    self.check_next(p)
                async with AsyncExitStack() as ready:
                    await self.take_turn(ready)
                    return await self.send_when_ready(ready, self.initial)
            except WaitTurn:
                require(self.untouched(), "busy")
                self.delayed = True
                await self.release_send()
                if self.meant != self.kept:
                    self.meant = self.kept = await self.worker.persist("mean", self.nonce, self.meant)
                self.wait_until = None
                self.last_view = self.last_draft = self.navigation = self.check_editor = None
                await self.tell_waiting(result(self.nonce, "pending", "waiting")["message"])
                await self.wait_for_screen(500, None)

    async def release_send(self):
        if self.dispatching:
            req = asyncio.ensure_future(self.worker.persist("dispatch", self.nonce, True))
            try:
                ok = await asyncio.shield(req)
            except asyncio.CancelledError:
                try:
                    await req
                except Exception:
                    pass
                self.dispatching = False
                raise
            require(ok, "gone")
            self.dispatching = False

    async def send_when_ready(self, activity, initial=None):
        delays = iter((60, 120, 250))
        while True:
            self.connected()
            self.check_time()
            if self.data.get("when"):
                self.wake.clear()
            change = next((op for op in self.worker.engines.changes if op.tid == self.tid), None)
            checking = True
            try:
                require(not change, "busy")
                await self.worker.engines.before_send(self)
                async with (arbiter.active(self.worker, self.tid, try_only=True),
                            arbiter.hold(self.worker, self.tid, try_only=True)):
                    p = await self.worker.io(herdr.resolve, self.tid)
                    self.connected()
                    self.check_time()
                    self.check_recipient(p)
                    if initial is None:
                        initial = p
                        if self.data.get("when") and getattr(self, "initial", None) is None:
                            self.initial = p
                    else:
                        self.check_target(initial, p)
                    require(not await self.worker.io(arbiter.engine_waiting, self.tid), "busy")
                    checking = False
                    if self.data.get("when"):
                        self.refresh_driver()
                        self.check_next(p)
                        dispatched = asyncio.ensure_future(self.worker.persist("dispatch", self.nonce))
                        try:
                            ok = await asyncio.shield(dispatched)
                        except asyncio.CancelledError:
                            try:
                                if await dispatched:
                                    await self.worker.persist("dispatch", self.nonce, True)
                            except Exception:
                                pass
                            raise
                        require(ok, "gone")
                        self.dispatching = True
                    try:
                        if self.data.get("when"):
                            self.connected()
                            self.check_time()
                            self.check_next(p)
                        if self.driver is SCREEN:
                            # The provider knows the conversation also where Herdr names none.
                            await elsewhere(self, p, getattr(self, "meant", None) or getattr(self.live(), "conversation", None)
                                            or target(p).session_id)
                        return await self.driver.send(self, p)
                    except asyncio.CancelledError:
                        if self.data.get("when") and self.dispatching and self.untouched():
                            try:
                                await self.worker.persist("dispatch", self.nonce, True)
                            except Exception:
                                pass
                            self.dispatching = False
                        raise
            except WaitTurn:
                raise
            except Reject as exc:
                # Only the screen guard signals a passive refusal. In
                # particular, never repeat a rejected provider dispatch.
                if not self.untouched() or not (checking and str(exc) == "busy" or isinstance(exc, Redraw)):
                    raise
                self.wait_code = str(exc)
            except (OSError, herdr.ApiError):
                if not checking or not self.untouched():
                    raise
                self.wait_code = "unavailable"
            if self.data.get("when"):
                await self.release_send()
            if self.wait_until is None:
                self.wait_until = ledger.elapsed() + 8000
                activity.push_async_callback(cancel_waiters, asyncio.create_task(self.waiting_notice()))
            await self.wait_for_screen(next(delays, 500), change)

    def note(self, status, code):
        """For the next day: why something did not go through, without a word of it."""
        terminal = self.driver is SCREEN
        stage = ("submit" if self.text_issued else "confirm" if self.issued else "editor" if self.last_view else "guard"
                 ) if terminal else "dispatch"
        pane = self.inbox.panes.get(self.tid) or {}
        trouble.note(self.kind, status, code, stage, agent=pane.get("kind") or self.data.get("agent"),
                     link="terminal" if terminal else "backend", waited=time.monotonic() - self.began,
                     view=self.last_view, facts=pane.get("rect"))

    async def finish(self, status, code=""):
        self.inbox.resync.set()
        if self.text_issued and (status != "delivered" or code):
            self.worker.feeds.retire(self.nonce)
        extra = {}
        if self.kind == "send" and status == "delivered" and getattr(self, "into", None) in ("turn", "queue", "new"):
            code = self.into
        if self.kind == "engine.set" and status in ("delivered", "queued"):
            extra["engine"] = self.observed
            extra["agent"] = self.data["agent"]
        self.driver.describe(self, status, code, extra)
        if status in ("rejected", "unknown") or code == "not_sent":
            self.note(status, code)
        record = result(self.nonce, status, code, self.target, kind=self.kind, **extra)
        if self.kind == "launch" and status == "delivered" and self.launch_engine:
            record["engine"] = self.launch_engine
        if self.kind == "look.set" and status == "delivered":
            record.update(look=self.look, reload=self.reload)
        try:
            saved = await self.worker.persist("complete", record, code, self.data)
            if saved:
                return saved
        except Exception:
            return result(self.nonce, "unknown", "unavailable", self.target)
        return record
