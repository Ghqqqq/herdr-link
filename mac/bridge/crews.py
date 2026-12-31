"""Retained crew readers, independent of feed and action I/O."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import secrets
import time

import herdr
from readers import roots, source
from wire import Reject, error, require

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
        self.ready = self.attempt = None
        self.checked_for = self.sent_to = None
        self.page = None
        self.busy = time.monotonic()  # when somebody was last at work here
        self.catching_up = False
        self.roster = self.opened = None

    # Construct, poll, inspect and close on the same dedicated thread. Copy
    # results before giving them to the event loop in case Crew reuses them.
    def read(self, inventory=None):
        if self.handle is None:
            self.handle = open_reader(*self.sid, roots())
        if inventory is not None and self.sid[0] == "claude":
            data = self.handle.poll(inventory)
        else:
            data = self.handle.poll()
        self.catching_up = bool(getattr(self.handle, "catching_up", False))
        counts = self.handle.counts()
        card = {k: counts.get(k, 0) for k in ("running", "waiting", "done", "failed")}
        message = None
        if data is not None:
            self.roster = data
            message = deepcopy(dict(run=data.get("run"), workers=data["workers"][:60]))
        return message, card if any(card.values()) else None

    def detail(self, worker_id, log_rev=None):
        # Revalidate the source even on a hit. An adoption or a detail-only
        # correction need not have changed anything in the roster.
        data = self.handle.detail(worker_id)
        roster = self.roster or {}
        row = next((w for w in roster.get("workers", ()) if w["id"] == worker_id), {})
        key = (worker_id, (roster.get("run") or {}).get("startedAt"),
               row.get("startedAt"), row.get("round"), row.get("roundAt"))
        if self.opened and self.opened[0] == key and self.opened[1] == data:
            if log_rev == self.opened[2]:
                return dict(logRev=log_rev, unchanged=True)
            return dict(self.opened[1], logRev=self.opened[2])
        log = [dict(at=x["at"], kind=x["kind"], text=x["text"][:600],
                    **{k: x[k] for k in ("round", "resolution") if k in x}) for x in data["log"][-120:]]
        window = dict(log=log, report=deepcopy(data.get("report")))
        self.opened = key, window, secrets.token_hex(12)
        return dict(window, logRev=self.opened[2])

    def close(self):
        self.roster = self.opened = None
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

    def checked(self, p):
        if sid := session_id(p):
            reader = self.cache.get(p["terminal_id"])
            # The final guard runs on the writing thread. Read the counts
            # and their successful poll as one snapshot.
            ready = reader and reader.sid == sid and reader.ready
            require(ready and ready[0] == self.worker.serial, "busy")
            require(not ready[1] or not activity(ready[1]), "at_work")
            return reader

    async def before_close(self, p):
        # A quiet card can be ten seconds old. Recheck on the crew thread,
        # without holding up input behind a slow scan or detail request.
        # Right after the connection there is none yet. It comes within a moment, so wait for it.
        until = time.monotonic() + 1.5
        while True:
            try:
                reader = self.checked(p)
                break
            except Reject as exc:
                if str(exc) != "busy" or time.monotonic() >= until:
                    raise
            self.refresh.set()
            await asyncio.sleep(.05)
        if reader is None:
            return
        tid = p["terminal_id"]
        inventory = None
        if reader.sid[0] == "claude" and hasattr(Crew, "Inventory"):
            inventory = Crew.Inventory({r.sid[1] for r in self.cache.values() if r.sid[0] == "claude"})
        try:
            await asyncio.wait_for(asyncio.shield(self.poll(tid, reader, None, inventory, closing=True)), 1)
        except TimeoutError:
            raise Reject("busy")
        require(self.checked(p) is reader, "busy")
        return reader

    def owner(self, tid):
        # The feed enqueues its initial snapshot/delta before setting opened.
        feeds = self.worker.feeds
        active = feeds.active
        if self.worker.inbox.online and active and active["id"] == tid and feeds.opened.is_set():
            p = self.worker.inbox.panes.get(tid)
            feed = feeds.cache.get(tid)
            if p and feed and feed.source == source(p) and feed.card.get("feed") == "ready":
                return active

    def pace(self, tid, p, reader, owner):
        """A worker begins in a turn. Beside a quiet conversation with nobody at work
        there is nothing to wait for, and with a long history of jobs each look costs."""
        now = time.monotonic()
        counts = reader.counts
        if (p.get("agent_status") in ("working", "blocked") or counts and (counts["running"] or counts["waiting"])
                or reader.catching_up
                or self.worker.inbox.states.get(tid, (None,))[0] in ("working", "needs_you")):
            reader.busy = now
        quiet = now - reader.busy > 6
        return (2 if quiet else .5) if owner else .5 if reader.catching_up else 10 if quiet else 2

    async def poll(self, tid, reader, owner, inventory=None, *, closing=False):
        serial = self.worker.serial
        started = time.monotonic()
        attempt = reader.attempt = object()

        def read():
            # A slow detail can leave this poll queued through a disconnect.
            if self.worker.serial == serial and (not owner or self.worker.feeds.active is owner):
                return reader.read(inventory)

        # A close check must not send an extra roster or postpone its next update.
        if not closing:
            reader.checked_for = owner
        page = self.worker.feeds.page_version
        if owner and reader.page != page:
            reader.page, reader.sent_to = page, None
        try:
            result = await self.run(read)
            if result is None:
                return
            data, counts = result
            changed = data is not None and data != reader.message
            if changed:
                reader.message = data
                reader.sent_to = None
            if counts is None and not self.worker.phone and reader.message["workers"]:
                # Home opens the roster only when it sees crew. Stopped workers
                # have no counter of their own and aren't failures.
                counts = dict(running=0, waiting=0, done=0, failed=0)
            if (owner and self.owner(tid) is owner and page == self.worker.feeds.page_version
                    and reader.sent_to is not owner
                    and session_id(self.worker.inbox.panes.get(tid)) == reader.sid):
                if self.worker.send(dict(type="crew", id=tid, **reader.message), owner=owner):
                    reader.sent_to = owner
        except Exception:
            # A broken optional reader cannot take down feeds or the worker.
            counts = None
            await self.run(reader.close)
            if reader.attempt is not attempt:
                return
            reader.ready = None
            reader.sent_to = None
            reader.message = dict(run=None, workers=[])
        else:
            # The last complete reading counts until the next is there, so a look in between refuses nothing.
            if reader.attempt is attempt:
                reader.ready = None if reader.catching_up else (serial, counts)
        # Counted from the start, but a read that takes longer than its period
        # must not follow itself without a pause.
        if not closing:
            reader.checked = max(started, time.monotonic() - .3)
        elif reader.catching_up:
            self.refresh.set()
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
            # Give readers due together the same next deadline. Timing from
            # each completion would split a round into one scan per reader.
            started = time.monotonic()
            batch = []
            due = None
            for tid in sorted(panes, key=lambda tid: (self.owner(tid) is None,
                                                      bool(self.cache.get(tid) and self.cache[tid].catching_up))):
                if not self.worker.inbox.online or panes is not self.worker.inbox.panes:
                    break
                sid = session_id(panes[tid])
                if not sid:
                    continue
                reader = self.cache.get(tid)
                if reader is None:
                    reader = self.cache[tid] = Reader(sid)
                owner = self.owner(tid)
                period = self.pace(tid, panes[tid], reader, owner)
                if (owner and (reader.checked_for is not owner or reader.page != self.worker.feeds.page_version)
                        or started >= reader.checked + period):
                    batch.append((tid, reader, owner))
                    continue
                deadline = reader.checked + period
                due = deadline if due is None else min(due, deadline)
            inventory = None
            if batch and hasattr(Crew, "Inventory"):
                due_claude = {r.sid[1] for _, r, _ in batch if r.sid[0] == "claude"}
                if due_claude:
                    # Include other open Claude readers so a fast poll does not
                    # evict or skip updates belonging to a slower background reader.
                    active_claude = due_claude | {r.sid[1] for r in self.cache.values()
                                                  if r.sid[0] == "claude" and r.checked >= 0}
                    inventory = Crew.Inventory(active_claude)
            checked = None
            polled = set()
            for tid, reader, owner in batch:
                if not self.worker.inbox.online or panes is not self.worker.inbox.panes:
                    break
                polled.add(tid)
                await self.poll(tid, reader, owner, inventory)
                if not owner and reader.sid[0] == "claude" and reader.checked >= 0:
                    if checked is None:
                        checked = reader.checked
                    reader.checked = checked
                deadline = reader.checked + self.pace(tid, panes[tid], reader, owner)
                due = deadline if due is None else min(due, deadline)
            if inventory and getattr(inventory, "changed", None):
                for tid, reader in list(self.cache.items()):
                    if not self.worker.inbox.online or panes is not self.worker.inbox.panes:
                        break
                    if (tid in polled or tid not in panes or reader.sid[0] != "claude"
                            or reader.sid[1] not in inventory.changed or reader.checked < 0
                            or session_id(panes[tid]) != reader.sid):
                        continue
                    owner = self.owner(tid)
                    await self.poll(tid, reader, owner, inventory)
                    if not owner and reader.checked >= 0:
                        if checked is None:
                            checked = reader.checked
                        reader.checked = checked
                    deadline = reader.checked + self.pace(tid, panes[tid], reader, owner)
                    due = deadline if due is None else min(due, deadline)
            try:
                await asyncio.wait_for(self.refresh.wait(), None if due is None else max(0, due - time.monotonic()))
            except TimeoutError:
                pass

    async def detail(self, active, worker_id, nonce, log_rev=None):
        tid = active["id"]
        reader = self.cache.get(tid)
        if self.worker.feeds.active is not active:
            return
        if (not reader or self.owner(tid) is not active
                or session_id(self.worker.inbox.panes.get(tid)) != reader.sid):
            self.worker.send(error("gone", nonce), owner=active)
            return
        try:
            data = await self.run(reader.detail, worker_id, log_rev)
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
