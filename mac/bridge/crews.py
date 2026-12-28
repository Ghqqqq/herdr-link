"""Retained crew readers, independent of feed and action I/O."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import time

import herdr
from readers import roots, source
from wire import error

try:
    from crew import Crew
except ImportError:
    Crew = None


def session_id(p):
    if p and p["kind"] in ("claude", "agy", "codex"):
        ref = herdr.session_ref(p)
        if ref and ref["kind"] == "id":
            # A terminal can change agents while retaining the same id text.
            return p["kind"], ref["value"]


def activity(counts):
    running, waiting = counts["running"], counts["waiting"]
    if running:
        text = f"{running} 个 worker 在跑"
        return text + (f"，{waiting} 个在等主会话" if waiting else "")
    if waiting:
        return f"{waiting} 个 worker 在等主会话"


def open_reader(kind, ident, dirs):
    """One resolver for the phone and local Live, with injectable data roots."""
    if kind in ("agy", "codex"):
        from crew_agy import AgyCrew, CodexCrew
        return (AgyCrew if kind == "agy" else CodexCrew)(ident, dirs)
    paths = os.getenv("HERDR_LINK_FUGATO")
    fugato = ([Path(p).expanduser() for p in paths.split(os.pathsep) if p] if paths
              else [dirs.home / ".claude/codex-isolated/duet"])
    return Crew(ident, dirs, fugato)


class Reader:
    def __init__(self, sid):
        self.sid = sid
        self.handle = None
        self.counts = None
        self.message = dict(run=None, workers=[])
        self.checked = -2
        self.checked_for = self.sent_to = None

    # Construct, poll, inspect and close on the same dedicated thread. Copy
    # results before giving them to the event loop in case Crew reuses them.
    def read(self):
        if self.handle is None:
            self.handle = open_reader(*self.sid, roots())
        data = self.handle.poll()
        counts = self.handle.counts()
        card = {k: counts.get(k, 0) for k in ("running", "waiting", "done", "failed")}
        message = None
        if data is not None:
            message = deepcopy(dict(run=data.get("run"), workers=data["workers"][:60]))
        return message, card if any(card.values()) else None

    def detail(self, worker_id):
        data = self.handle.detail(worker_id)
        log = [dict(at=x["at"], kind=x["kind"], text=x["text"][:600]) for x in data["log"][-120:]]
        return dict(log=log, report=deepcopy(data.get("report")))

    def close(self):
        if self.handle is not None:
            try:
                self.handle.close()
            except Exception:
                pass
            self.handle = None


class Crews:
    def __init__(self, worker):
        self.worker = worker
        self.pool = ThreadPoolExecutor(1, "crew")
        self.cache = {}
        self.refresh = asyncio.Event()
        self.available = Crew is not None

    def run(self, fn, *args):
        return asyncio.get_running_loop().run_in_executor(self.pool, fn, *args)

    def counts(self, p):
        reader = self.cache.get(p["terminal_id"])
        if reader and reader.sid == session_id(p):
            return reader.counts

    def owner(self, tid):
        # The feed enqueues its initial snapshot/delta before setting opened.
        feeds = self.worker.feeds
        active = feeds.active
        if self.worker.inbox.online and active and active["id"] == tid and feeds.opened.is_set():
            p = self.worker.inbox.panes.get(tid)
            feed = feeds.cache.get(tid)
            if p and feed and feed.source == source(p) and feed.card.get("feed") == "ready":
                return active

    async def poll(self, tid, reader, owner):
        serial = self.worker.serial

        def read():
            # A slow detail can leave this poll queued through a disconnect.
            if self.worker.serial == serial and (not owner or self.worker.feeds.active is owner):
                return reader.read()

        reader.checked_for = owner
        try:
            result = await self.run(read)
            if result is None:
                return
            data, counts = result
            changed = data is not None and data != reader.message
            if changed:
                reader.message = data
                reader.sent_to = None
            if (owner and self.owner(tid) is owner and reader.sent_to is not owner
                    and session_id(self.worker.inbox.panes.get(tid)) == reader.sid):
                self.worker.send(dict(type="crew", id=tid, **reader.message), owner=owner)
                reader.sent_to = owner
        except Exception:
            # A broken optional reader cannot take down feeds or the worker.
            counts = None
            await self.run(reader.close)
            reader.sent_to = None
            reader.message = dict(run=None, workers=[])
        reader.checked = time.monotonic()
        if counts != reader.counts:
            reader.counts = counts
            self.worker.inbox.changed.set()

    async def watch(self):
        while True:
            self.refresh.clear()
            if not self.available or self.worker.conn is None or not self.worker.inbox.online:
                await self.refresh.wait()
                continue
            panes = self.worker.inbox.panes
            for tid, reader in list(self.cache.items()):
                if reader.sid != session_id(panes.get(tid)):
                    del self.cache[tid]
                    await self.run(reader.close)
            due = time.monotonic() + 2
            for tid in sorted(panes, key=lambda tid: self.owner(tid) is None):
                if not self.worker.inbox.online or panes is not self.worker.inbox.panes:
                    break
                sid = session_id(panes[tid])
                if not sid:
                    continue
                reader = self.cache.get(tid)
                if reader is None:
                    reader = self.cache[tid] = Reader(sid)
                owner = self.owner(tid)
                period = .5 if owner else 2
                if (owner and reader.checked_for is not owner) or time.monotonic() >= reader.checked + period:
                    await self.poll(tid, reader, owner)
                due = min(due, reader.checked + period)
            try:
                await asyncio.wait_for(self.refresh.wait(), max(0, due - time.monotonic()))
            except TimeoutError:
                pass

    async def detail(self, active, worker_id, nonce):
        tid = active["id"]
        reader = self.cache.get(tid)
        if self.worker.feeds.active is not active:
            return
        if (not reader or self.owner(tid) is not active
                or session_id(self.worker.inbox.panes.get(tid)) != reader.sid):
            self.worker.send(error("gone", nonce), owner=active)
            return
        try:
            data = await self.run(reader.detail, worker_id)
            reply = dict(type="crew.detail", id=tid, worker=worker_id, nonce=nonce, **data)
        except Exception:
            reply = error("unavailable", nonce)
        if (self.owner(tid) is active and self.cache.get(tid) is reader
                and session_id(self.worker.inbox.panes.get(tid)) == reader.sid):
            if not await self.worker.bulk_send(reply, owner=active) and self.owner(tid) is active:
                self.worker.send(error("too_long", nonce), owner=active)

    async def shutdown(self):
        for reader in self.cache.values():
            await self.run(reader.close)
        self.pool.shutdown(wait=False, cancel_futures=True)
