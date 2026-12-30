"""Reserve, serialize and complete a single operation, using one session binding."""
import asyncio
import fcntl
from contextlib import AsyncExitStack
import time

import arbiter
import herdr
import ledger
import looks
from screen import ScreenAction, QUEUE_KEYS, Redraw, paste, steps, turn
from sessions import SCREEN, SettledElsewhere
import trouble
from wire import Reject, now, require, result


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
    async def execute(self, full=False):
        # The single SQLite thread serializes lookup and reservation. A
        # second request must not sit behind the whole first operation.
        self.driver = self.inbox.sessions.reserve(self)
        self.began = time.monotonic()
        try:
            saved = await self.worker.persist("reserve", self.data, full)
        except Exception:
            return result(self.nonce, "unknown", "unavailable", self.target)
        if saved is not None:
            return saved
        try:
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
            if self.kind == "send" and code == "unknown_command":
                return await self.finish("rejected", code)
            if self.kind == "launch" and self.target and code == "busy":
                return await self.finish("delivered", "busy")
            return await self.finish("unknown" if self.issued else "rejected", code)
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
        if self.kind in ("send", "rename"):
            # Preserve the order of sends and renames without holding a
            # terminal lock or delaying an answer while the editor repaints.
            await self.take_turn(activity)
        if self.kind == "send":
            return await self.send_when_ready(activity)
        if self.kind != "launch":
            await activity.enter_async_context(arbiter.active(self.worker, self.tid))
        async with arbiter.hold(self.worker, self.tid):
            self.connected()
            if self.kind == "launch":
                await self.launch(activity)
                return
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

    async def take_turn(self, activity):
        lines = vars(self.worker).setdefault("send_order", {})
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
                try:
                    await asyncio.wait_for(turn.wait(), (self.data["madeAt"] + 43_200_001 - now()) / 1000)
                except TimeoutError:
                    raise Reject("expired")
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
        left = min(delay, self.wait_until - ledger.elapsed(), self.data["madeAt"] + 43_200_001 - now())
        self.connected()
        self.check_time()
        events = [self.worker.stop, self.inbox.resync, self.inbox.check_screens]
        if change:
            events.append(change.finished)
        # The inbox owns these events and clears them itself. An old set
        # bit must never drive a spin loop while the phone is disconnected.
        reads = [asyncio.create_task(event.wait()) for event in events if not event.is_set()]
        try:
            await asyncio.wait(reads, timeout=left / 1000, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await cancel_waiters(*reads)

    async def send_when_ready(self, activity):
        delays = iter((60, 120, 250))
        initial = None
        while True:
            self.connected()
            self.check_time()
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
                    else:
                        self.check_target(initial, p)
                    require(not await self.worker.io(arbiter.engine_waiting, self.tid), "busy")
                    checking = False
                    return await self.driver.send(self, p)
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
            await self.worker.persist("complete", record, code, self.data)
        except Exception:
            return result(self.nonce, "unknown", "unavailable", self.target)
        return record
