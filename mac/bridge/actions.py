"""Reserve, serialize and complete a single operation, using one session binding."""
import asyncio
from contextlib import AsyncExitStack

import arbiter
import herdr
import looks
from screen import ScreenAction, QUEUE_KEYS, Redraw, paste, steps, turn
from sessions import SettledElsewhere
from wire import Reject, now, require, result


# Preserve the input helpers imported by the recognizer and evidence suites.
__all__ = ["Action", "QUEUE_KEYS", "Redraw", "paste", "steps", "turn", "now"]


class Action(ScreenAction):
    async def execute(self, full=False):
        # The single SQLite thread serializes lookup and reservation. A
        # second request must not sit behind the whole first operation.
        self.driver = self.inbox.sessions.reserve(self)
        try:
            saved = await self.worker.persist("reserve", self.data, full)
        except Exception:
            return result(self.nonce, "unknown", "unavailable", self.target)
        if saved is not None:
            return saved
        try:
            async with AsyncExitStack() as activity:
                await self.perform(activity)
                if self.kind == "launch" and self.data["kind"] != "shell":
                    if "resume" in self.data and not self.issued:
                        return await self.finish("delivered", "open")
                    await self.start_agent()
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
        if self.kind == "send":
            while True:
                await self.worker.engines.before_send(self)
                async with arbiter.active(self.worker, self.tid), AsyncExitStack() as sending:
                    try:
                        await sending.enter_async_context(arbiter.hold(self.worker, self.tid))
                    except Reject as exc:
                        # A peer can take longer than one lock timeout in
                        # the picker. Retry only acquisition, never a send.
                        if (str(exc) != "busy" or self.data["agent"] != "claude" or
                                not await self.worker.io(arbiter.engine_waiting, self.tid)):
                            raise
                        self.check_time()
                        continue
                    self.connected()
                    self.check_time()
                    p = await self.worker.io(herdr.resolve, self.tid)
                    self.connected()
                    self.check_recipient(p)
                    if not await self.worker.io(arbiter.engine_waiting, self.tid):
                        return await self.driver.send(self, p)
                    require(p["kind"] == "claude", "busy")
                # A peer (or a change that started while we acquired the
                # lock) still owns a staged /model. Let it clear the draft.
                self.worker.acting.discard(self)
                await asyncio.sleep(.1)
                self.check_time()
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

    async def finish(self, status, code=""):
        self.inbox.resync.set()
        if self.text_issued and (status != "delivered" or code):
            self.worker.feeds.retire(self.nonce)
        extra = {}
        if self.kind == "engine.set" and status in ("delivered", "queued"):
            extra["engine"] = self.observed
            extra["agent"] = self.data["agent"]
        self.driver.describe(self, status, code, extra)
        record = result(self.nonce, status, code, self.target, kind=self.kind, **extra)
        if self.kind == "look.set" and status == "delivered":
            record.update(look=self.look, reload=self.reload)
        try:
            await self.worker.persist("complete", record, code, self.data)
        except Exception:
            return result(self.nonce, "unknown", "unavailable", self.target)
        return record
