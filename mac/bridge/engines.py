"""Engine catalog reads and guarded changes under the normal action reservation."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

import arbiter
import engine
import feed
import herdr
from actions import Action as Action
from screen_engine import ScreenChange
from readers import roots
from wire import Reject, now, require, terminal_id


ACTIVE_LIMIT = 30
NOTICE_WAIT = 1


def catalog(agent):
    if agent == "claude":
        return engine.claude_models()
    try:
        if agent == "codex":
            path = roots().codex[0] / "models_cache.json"
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as f:
                    data = f.read(2**21 + 1)
                if len(data) <= 2**21:
                    return engine.codex_models(json.loads(data))
        if agent == "agy":
            path = Path(os.getenv("HERDR_LINK_AGY") or Path.home() / ".local/bin/agy")
            text = subprocess.check_output([path, "models"], stdin=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, timeout=8)
            if len(text) <= 65536:
                return engine.agy_models(text.decode())
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, RecursionError, IndexError):
        pass
    return []


class Engines:
    def __init__(self, worker):
        self.worker = worker
        self.cache = {}
        self.waiting = {}
        self.changes = set()

    async def models(self, agent):
        async with self.worker.lock("models", agent):
            until, models = self.cache.get(agent, (0, []))
            if time.monotonic() >= until:
                models = await self.worker.io(catalog, agent)
                self.cache[agent] = time.monotonic() + (30 if models else 2), models
            return models

    async def list(self, message, key, serial):
        inbox = self.worker.inbox
        require(("id" in message) != ("kind" in message))
        tid = terminal_id(message["id"]) if "id" in message else None

        def target():
            require(inbox.online, "offline")
            p = inbox.panes.get(tid)
            require(p, "gone")
            return p

        p = target() if tid else None
        agent = p["kind"] if p else message["kind"]
        require(agent in ("claude", "codex", "agy"))
        models = await self.models(agent)
        tail = {}
        if tid and serial == self.worker.serial and (ref := herdr.session_ref(p)):
            current = inbox.engine(p)
            if "model" not in current or "effort" not in current:
                tail = await self.worker.slow(feed.latest_engine, agent, ref, roots())
        if serial != self.worker.serial:
            return
        response = dict(type="engine", nonce=key, rev=arbiter.digest(models), models=models, current={})
        if tid:
            latest = target()
            require(herdr.identity(p) == herdr.identity(latest) and
                    p["agent_name"] == latest["agent_name"], "changed")
            # Keep newer screen observations and any queued change. A
            # reader that caught up during the lookup takes precedence.
            current = inbox.engine(latest)
            current.pop("next", None)
            if (tail and not self.worker.feeds.summary(latest).get("engine")
                    and current.get("model", tail.get("model")) == tail.get("model")):
                inbox.note_engine(latest, {**tail, **current})
            response.update(id=tid, current=inbox.engine(latest))
        else:
            response["kind"] = agent
        if agent == "agy":
            response["shared"] = True
        return response

    async def before_send(self, action):
        # Codex and Antigravity have priority from dispatch. Claude joins
        # only while operating the picker or recovering a covered paste.
        while change := next((op for op in self.changes if op.tid == action.tid), None):
            self.worker.acting.discard(action)
            action.check_time()
            # Recheck wall time after sleep or a clock adjustment too.
            left = (action.data["madeAt"] + 43_200_001 - now()) / 1000
            try:
                await asyncio.wait_for(change.finished.wait(), min(left, 1))
            except TimeoutError:
                continue
            action.check_time()
        self.worker.acting.add(action)

    def wake(self, before, after):
        for tid, change in self.waiting.items():
            if before.get(tid, {}).get("agent_status") != after.get(tid, {}).get("agent_status"):
                change.retry.set()


class Change(ScreenChange):
    def __init__(self, worker, data):
        super().__init__(worker, data)
        self.agent = data["agent"]
        self.wanted = engine.choice(data)
        self.finished = asyncio.Event()
        self.retry = asyncio.Event()
        self.engines = worker.engines
        if self.agent != "claude":
            self.engines.changes.add(self)
        else:
            # Dispatch runs before the first await, including reservation
            # and opening the shared file. The Mac's clock spans workers.
            self.order = time.monotonic_ns()
        self.picker = False
        self.opening = self.pasted = self.command_seen = False
        self.cleaning = None
        self.staged = False
        self.saved = False
        self.claim = None
        self.old_notices = []
        self.old_prefixes = set()
        self.committed_at = None
        self.kept = False
        self.budget = None
        self.attempt_until = None

    def connected(self):
        super().connected()
        # A shielded write can still be in the executor when the deadline
        # fires. Check it again on the writing thread before sendall.
        if self.cleaning is not None:
            require(time.monotonic() < self.cleaning, "unavailable")
        elif self.budget is not None and (deadline := self.budget.when()) is not None:
            require(time.monotonic() < deadline, "unavailable")

    def matches(self, p):
        return (p["kind"] == self.agent and self.data["key"] in
                (p.get("provisional"), p.get("previous_key"), herdr.recipient(p)))

    async def execute(self, full=False):
        try:
            return await super().execute(full)
        finally:
            self.release_sends()
            if self.engines.waiting.get(self.tid) is self:
                del self.engines.waiting[self.tid]
            self.inbox.changed.set()

    def release_sends(self, lease=None):
        if lease is not None:
            # Keep the replacement ticket, but let another worker send.
            fcntl.flock(lease, fcntl.LOCK_UN)
        self.engines.changes.discard(self)
        self.finished.set()

    @asynccontextmanager
    async def hold(self):
        # Serialize local attempts in arrival order. A peer can spend
        # longer than the ordinary lock timeout waiting for its picker.
        async with AsyncExitStack() as locks:
            if self.agent == "claude":
                await locks.enter_async_context(self.worker.lock("engine", self.tid))
            await locks.enter_async_context(arbiter.active(self.worker, self.tid))
            while True:
                try:
                    await locks.enter_async_context(arbiter.hold(self.worker, self.tid))
                    break
                except Reject as exc:
                    if (self.agent != "claude" or str(exc) != "busy" or
                            not await self.worker.io(arbiter.engine_waiting, self.tid)):
                        raise
            yield

    async def perform(self, activity):
        return await self.driver.engine(self, activity)
