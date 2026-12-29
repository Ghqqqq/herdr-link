"""Retained feed views with separate foreground and background reads."""
import asyncio
from collections import OrderedDict
import os
import secrets
import select
import time

import feed
import herdr
from readers import BUDGET, Reader, digest, same_launch, source
from wire import NONCE, error, integer, nonce, now, require, terminal_id, token


class _Retry(Exception):
    pass


def validate(message):
    kind = message["type"]
    if kind == "feed.peek":
        ids = message.get("ids")
        require(isinstance(ids, list) and 1 <= len(ids) <= 8)
        return dict(type=kind, ids=list(dict.fromkeys(terminal_id(tid) for tid in ids)),
                    limit=integer(message.get("limit", 30), 1, 40), nonce=nonce(message.get("nonce")))
    request = dict(type=kind, id=terminal_id(message.get("id")))
    if kind == "feed.picture" and "path" in message:
        path = message["path"]
        require(isinstance(path, str) and 0 < len(path.encode("utf-8", "replace")) <= 4096 and path.isprintable()
                and message.get("size") in ("small", "full") and not {"gen", "item", "n"} & message.keys())
        return request | dict(path=path, size=message["size"], nonce=nonce(message.get("nonce")))
    if kind in ("feed.open", "feed.before"):
        request["limit"] = integer(message.get("limit", 60), 1, 200)
    if kind == "feed.open" and ("gen" in message or "cursor" in message):
        request.update(gen=token(message.get("gen")), cursor=token(message.get("cursor")))
    if kind in ("feed.before", "feed.detail", "feed.picture"):
        request.update(nonce=nonce(message.get("nonce")), gen=token(message.get("gen")))
        field = "before" if kind == "feed.before" else "item"
        request[field] = token(message.get(field))
    if kind == "feed.picture":
        require(message.get("size") in ("small", "full") and type(message.get("n")) is int)
        request.update(size=message["size"], n=message["n"])
    return request


class RecordWatch:
    """One wake hint for the open feed. Only the reader decides what changed."""
    def __init__(self, refresh):
        self.refresh = refresh
        self.source = self.queue = self.timer = self.wal = None
        self.next = 0

    def bind(self, source):
        if source is self.source or not hasattr(select, "kqueue"):
            return
        self.close()
        self.source = source
        if source is None:
            return
        self.loop = asyncio.get_running_loop()
        try:
            if hasattr(source, "fileno"):
                fd = source.fileno()
            else:
                # SQLite owns the database and shared-memory locks. Only
                # observe the WAL, never open or close the database here.
                self.wal = fd = os.open(source, os.O_EVTONLY | os.O_NOFOLLOW)
            self.queue = select.kqueue()
            change = select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                   flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                   fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE)
            self.queue.control([change], 0)
            self.loop.add_reader(self.queue, self.ready)
        except (OSError, ValueError, AttributeError):
            self.close()  # polling still covers unsupported filesystems

    def ready(self):
        # Let the kernel collect the rest of this burst. Never postpone
        # a scheduled read when more bytes arrive.
        self.loop.remove_reader(self.queue)
        self.timer = self.loop.call_at(max(self.loop.time() + .005, self.next), self.wake)

    def wake(self):
        self.timer = None
        try:
            events = self.queue.control([], 1, 0)
            if events and events[0].fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME):
                self.close()
            else:
                self.loop.add_reader(self.queue, self.ready)
            if events:
                self.next = self.loop.time() + .02
                self.refresh.set()
        except OSError:
            self.close()

    def close(self):
        if self.timer:
            self.timer.cancel()
        if self.queue is not None:
            self.loop.remove_reader(self.queue)
            self.queue.close()
        if self.wal is not None:
            os.close(self.wal)
        self.source = self.queue = self.timer = self.wal = None


class Feeds:
    def __init__(self, worker):
        self.worker = worker
        self.cache = {}
        self.active = None
        self.peek_lock = asyncio.Lock()
        self.loading = 0
        self.background_wake = asyncio.Event()
        self.versions = {}
        self.page_version = 0
        self.lines = None
        self.live_at = 0
        self.clear_timer = None
        self.opened = asyncio.Event()
        self.opened.set()
        self.refresh = asyncio.Event()
        self.watch = RecordWatch(self.refresh)
        self.expected = OrderedDict()
        self.labels = OrderedDict()

    def summary(self, p):
        reader = self.cache.get(p["terminal_id"])
        return reader.card if reader and reader.source == source(p) else {}

    def expect(self, p, key, text, at, *, first=False, unpadded=None):
        # Only in memory, never put a message or a text digest in the ledger.
        # Anchor the start so digest's usual trim cannot hide extra spaces.
        expected = (digest(">" + text), digest(">" + unpadded)) if unpadded else (digest(text),)
        self.expected[key] = (p["terminal_id"], source(p), at, expected, first, bool(unpadded))
        if len(self.expected) > 256:
            self.expected.popitem(last=False)

    def forget(self, key):
        self.expected.pop(key, None)

    def retire(self, key):
        self.forget(key)
        for ident, nonce in list(self.labels.items()):
            if nonce == key:
                del self.labels[ident]
                reader = self.cache.get(ident[0])
                if reader and reader.recent:
                    for item in reader.recent["items"]:
                        if item.get("nonce") == key:
                            item.pop("nonce")

    def session(self, tid, reader):
        inbox = self.worker.inbox
        pane = inbox.panes.get(tid)
        if pane and source(pane) == reader.source:
            return inbox.sessions.panes.get(tid)

    def turn(self, tid, reader, fallback):
        session = self.session(tid, reader)
        return session.feed_turn(fallback) if session else fallback

    def label(self, ident, key):
        self.labels[ident] = key
        self.forget(key)
        if len(self.labels) > 512:
            self.labels.popitem(last=False)

    def mark(self, tid, reader, gen, items, historical=False):
        session = self.session(tid, reader)
        echoes = session.echoes if session else {}
        exact_nonces = set(echoes.values())
        reserved = exact_nonces.copy()
        if session:
            reserved.update(q.nonce for q in session.queued if q.nonce)
        reserved.update(i["nonce"] for i in items if i["kind"] == "user"
                        and isinstance(i.get("nonce"), str) and NONCE.fullmatch(i["nonce"]))
        result = []
        for original in items:
            item = original
            ident = (tid, gen, item["id"])
            if item["kind"] == "user":
                exact = (session and session.echo(item["id"])) or item.get("nonce")
                if isinstance(exact, str) and NONCE.fullmatch(exact):
                    self.label(ident, exact)
                elif self.labels.get(ident) in exact_nonces:
                    # A late record id can disprove an earlier text match,
                    # including on a page that has left the cached tail.
                    del self.labels[ident]
                elif self.expected and not historical and ident[1:] not in reader.seen and ident not in self.labels:
                    text = item.get("text", "")
                    hashed = digest(text)
                    anchored = None
                    for key, (target, src, start, expected, first, padded) in list(self.expected.items()):
                        if padded and anchored is None:
                            anchored = digest(">" + text)
                        if now() - start > 600_000:
                            self.forget(key)
                        elif (key not in reserved and tid == target and (anchored if padded else hashed) in expected and
                              (reader.source == src or (first and same_launch(src, reader.source))) and
                              type(item.get("at")) is int and item["at"] >= start):
                            self.label(ident, key)
                            break
                if ident in self.labels:
                    item = dict(item, nonce=self.labels[ident])
                if item.get("pictures") and not item.get("text", "").strip():
                    # Older phones count inline marks. Match echoes first.
                    marks = " ".join(f"[Image #{i+1}]" for i in range(len(item["pictures"])))
                    item = dict(item, text=marks)
            result.append(item)
            if not historical:
                reader.seen[ident[1:]] = True
                if len(reader.seen) > 4096:
                    reader.seen.popitem(last=False)
        return result

    def project(self, tid, reader, batch, snapshot, title, summary, sizes):
        if batch and reader.gen != batch.gen:
            reader.seen.clear()
            reader.recent = None
        card, reader.urls, reader.first_user = summary
        card["title"] = title or reader.first_user
        if reader.card != card:
            reader.card = card
            self.worker.inbox.changed.set()
        if batch is None:
            return
        reader.gen = batch.gen
        reader.record_turn = batch.turn
        reader.turn = self.turn(tid, reader, batch.turn)
        reader.empty_gen = None
        cached = reader.recent if not snapshot else None
        tail = {i["id"]: i for i in cached["items"]} if cached else {}
        older = {i["id"] for i in batch.items if not snapshot and i["id"] not in tail
                 and (batch.gen, i["id"]) in reader.seen}
        items = self.mark(tid, reader, batch.gen, batch.items)
        for item in items:
            if item["id"] not in older:
                tail[item["id"]] = item
        if cached:
            sizes = reader.sizes | sizes
        recent = []
        remaining = BUDGET
        for item in reversed(tail.values()):
            remaining -= sizes[item["id"]]
            if remaining < 0 or len(recent) == 40:
                break
            recent.append(item)
        reader.sizes = {i["id"]: sizes[i["id"]] for i in recent}
        more = batch.has_more or len(tail) > len(recent) or (cached and cached["hasMore"])
        reader.recent = dict(gen=batch.gen, cursor=batch.cursor, turn=reader.turn,
                             hasMore=bool(more), items=recent[::-1])
        return items

    def bump(self, tid):
        self.versions[tid] = self.versions.get(tid, 0) + 1

    def current(self, tid, version, *, page=False):
        if page:
            return self.page_version == version
        return self.versions.get(tid, 0) == version

    def close(self):
        self.watch.close()
        self.clear_live()
        self.active = None
        self.opened.set()
        self.refresh.set()

    def open(self, message):
        self.watch.close()
        self.clear_live()
        self.bump(message["id"])
        self.active = message
        self.opened.clear()
        self.refresh.set()

    def replaced(self, tid):
        if self.active and self.active["id"] == tid:
            self.open(dict(type="feed.open", id=tid, limit=self.active["limit"]))
        else:
            self.bump(tid)

    def send_batch(self, request, batch, items, snapshot, turn=None):
        message = dict(type="feed.snapshot" if snapshot else "feed.delta", id=request["id"],
                       gen=batch.gen, cursor=batch.cursor, items=items, turn=turn or batch.turn)
        if snapshot:
            message["hasMore"] = batch.has_more
            self.page_version += 1
        self.bump(request["id"])
        return self.worker.send(message, owner=request)

    async def peek(self, request, serial):
        # Never queue a batch of disk reads ahead of the foreground feed.
        async with self.peek_lock:
            if serial != self.worker.serial:
                return
            panes = self.worker.inbox.panes
            for tid in request["ids"]:
                await asyncio.sleep(0)
                await self.opened.wait()
                await self.worker.writable.wait()
                if serial != self.worker.serial or not self.worker.inbox.online:
                    return
                p = panes.get(tid)
                if p and p["kind"] != "shell" and self.current(tid, request["versions"][tid]):
                    await self.update(p, peek=request, serial=serial)

    def warm_open(self, p, active):
        # While the background lane is occupied serve the cached tail now
        # and catch up from its exact cursor, including any upserts.
        reader = self.cache.get(active["id"])
        if ("gen" in active or not reader or not self.loading
                or reader.source != source(p) or not reader.recent):
            return None
        cached = reader.recent
        limit = active["limit"]
        message = dict(cached, type="feed.snapshot", id=active["id"], items=cached["items"][-limit:],
                       hasMore=cached["hasMore"] or len(cached["items"]) > limit)
        message["turn"] = self.turn(active["id"], reader, reader.record_turn)
        if self.worker.send(message, owner=active):
            self.page_version += 1
            return dict(active, gen=cached["gen"], cursor=cached["cursor"], turn=message["turn"])

    def waiting(self, p, reader, active, opening):
        tid = p["terminal_id"]
        observed = self.worker.inbox.panes.get(tid)
        if observed and herdr.identity(observed) == herdr.identity(p):
            p = observed
        if (reader.gen is not None or not herdr.session_ref(p)
                or ("finished_at" in p and time.monotonic() >= p["finished_at"] + 10)):
            return False
        reader.due = time.monotonic() + .5
        old_turn = reader.turn
        reader.turn = self.turn(tid, reader, "working" if herdr.state(p) == "working" else "idle")
        if reader.empty_gen is None:
            reader.empty_gen = secrets.token_hex(12)
            reader.card = dict(feed="ready")
            self.worker.inbox.changed.set()
        if active and active is self.active and (opening or old_turn != reader.turn):
            message = dict(type="feed.snapshot", id=tid, gen=reader.empty_gen, cursor="0",
                           items=[], hasMore=False, turn=reader.turn)
            if not opening or (active.get("gen") == reader.empty_gen and active.get("cursor") == "0"):
                message["type"] = "feed.delta"
                del message["hasMore"]
            else:
                self.page_version += 1
            self.bump(tid)
            self.worker.send(message, owner=active)
        return True

    async def update(self, p, active=None, opening=False, *, peek=None, serial=None):
        tid = p["terminal_id"]
        resume = self.warm_open(p, active) if opening and active is self.active else None
        if active is None and self.active and self.active["id"] == tid:
            return
        if active and self.active is not active:
            return
        pool = self.worker.readers if active else self.worker.background_readers
        reader = self.cache.get(tid)
        if reader and reader.source != source(p):
            reader.run(reader.close)
            reader = None
        if not reader:
            reader = Reader(p, pool)
        elif reader.pool is not pool:
            reader = reader.move(pool)
        self.cache[tid] = reader
        # A different daemon title arrived during the index cooldown.
        # Keep the subscription until the inbox can check that title.
        if p.get("codex_retry"):
            if opening:
                self.worker.inbox.resync.set()
            return
        async with reader.lock:
            if self.cache.get(tid) is not reader:
                return
            reader.due = time.monotonic() + (1.5 if self.turn(tid, reader, herdr.state(p)) == "working" else 6)
            if not active:
                self.loading += 1
            try:
                request = (resume or active) if opening else peek
                if active and reader.empty_gen:
                    request = dict(limit=active["limit"])
                if p.get("feed_reason") == "ambiguous":
                    raise feed.FeedUnavailable("ambiguous")
                data = await reader.run(reader.read, p, request)
            except Exception as exc:
                if active and self.active is active:
                    await self.worker.inbox.live.wait()
                if self.cache.get(tid) is not reader:
                    return
                if getattr(exc, "transient", False):
                    if active:
                        raise _Retry from exc
                    return
                reader.run(reader.close)
                if (isinstance(exc, feed.FeedUnavailable) and exc.reason == "no_record"
                        and self.waiting(p, reader, active, opening)):
                    return
                reader.card = {}
                reader.recent = None
                reader.empty_gen = None
                self.worker.inbox.changed.set()
                if active is not None and self.active is active:
                    reason = getattr(exc, "reason", "no_record")
                    if reason not in ("no_record", "ambiguous", "unsupported"):
                        reason = "no_record"
                    self.worker.send(dict(type="feed.none", id=tid, reason=reason))
                    self.close()
                return
            finally:
                if not active:
                    self.loading -= 1
            if active and self.active is active:
                # poll() has already advanced the handle. Keep this bounded
                # batch through a short outage instead of losing its delta.
                await self.worker.inbox.live.wait()
            if self.cache.get(tid) is not reader:
                return
            if active and self.active is active:
                self.watch.bind(getattr(reader.handle, "changes", None))
            previous_urls = reader.urls
            items = self.project(tid, reader, *data)
            batch, snapshot = data[:2]
            if batch is None:
                # A provider can report a new turn or exact echo before the
                # next record append. Reuse the existing cursor for upserts.
                if reader.recent:
                    self.refresh_session(tid, reader, active)
                return
            if peek:
                version = peek["versions"][tid]
                if serial == self.worker.serial and self.worker.inbox.online and self.current(tid, version):
                    message = dict(type="feed.peek", id=tid, nonce=peek["nonce"], items=items,
                                   gen=batch.gen, cursor=batch.cursor, turn=reader.turn, hasMore=batch.has_more)
                    await self.worker.bulk_send(message, version=version)
                return
            if active is None or self.active is not active or not self.worker.inbox.online:
                return
            if (resume and not snapshot and not items and batch.cursor == resume["cursor"]
                    and reader.turn == resume["turn"]):
                return
            if reader.urls != previous_urls or (opening and reader.urls):
                self.worker.send(dict(type="links", id=tid, urls=reader.urls), owner=active)
            if reader.turn != "working":
                self.clear_live()
            if not self.send_batch(active, batch, items, snapshot, reader.turn):
                self.worker.send(error("too_long"))
                self.close()

    def refresh_session(self, tid, reader, active):
        session = self.session(tid, reader)
        turn = self.turn(tid, reader, reader.record_turn)
        changed = []
        if session and session.echoes:
            reserved = set(session.echoes.values())
            for item in reader.recent["items"]:
                if item["kind"] != "user":
                    continue
                exact = session.echo(item["id"])
                ident = tid, reader.gen, item["id"]
                if exact and item.get("nonce") != exact:
                    item["nonce"] = exact
                    self.label(ident, exact)
                    changed.append(item)
                elif not exact and item.get("nonce") in reserved:
                    self.labels.pop(ident, None)
                    item.pop("nonce")
                    changed.append(item)
        if not changed and reader.turn == turn:
            return
        reader.turn = reader.recent["turn"] = turn
        if active and self.active is active and self.worker.inbox.online:
            if turn != "working":
                self.clear_live()
            self.bump(tid)
            self.worker.send(dict(type="feed.delta", id=tid, gen=reader.gen, cursor=reader.recent["cursor"],
                                  items=changed, turn=turn), owner=active)

    async def more(self, request, active):
        tid = request["id"]
        await self.worker.writable.wait()
        reader = self.cache.get(tid)
        require(reader, "gone")
        async with reader.lock:
            if (self.active is not active or self.cache.get(tid) is not reader
                    or ("version" in request and not self.current(tid, request["version"], page=True))):
                return
            require(reader and reader.gen == request["gen"], "gone")
            message = dict(id=tid, gen=reader.gen, nonce=request["nonce"])
            if request["type"] == "feed.before":
                batch = await reader.run(reader.page, request["before"], request["limit"])
                require(batch.gen == reader.gen, "gone")
                items = self.mark(tid, reader, batch.gen, batch.items, historical=True)
                message.update(type="feed.page", cursor=batch.cursor, items=items, hasMore=batch.has_more)
            else:
                detail = await reader.run(reader.handle.detail, request["item"])
                raw = detail.body.encode()
                message.update(type="feed.detail", item=request["item"], diff=detail.diff,
                               body=raw[:262144].decode("utf-8", "ignore"),
                               truncated=bool(detail.truncated or len(raw) > 262144))
            if self.active is active and self.cache.get(tid) is reader:
                await self.worker.bulk_send(message, active, request.get("version"))

    async def poll(self):
        retrying = None
        while True:
            self.refresh.clear()
            active = self.active
            if active and self.worker.inbox.online:
                await self.worker.writable.wait()
                try:
                    tid = active["id"]
                    opening = not self.opened.is_set()
                    p = self.worker.inbox.panes.get(tid)
                    if opening or not p:
                        try:
                            p = await self.worker.io(herdr.resolve, tid)
                        except (OSError, ValueError, herdr.ApiError) as exc:
                            raise _Retry from exc
                        if self.active is not active or not self.worker.inbox.online:
                            continue
                    reader = self.cache.get(tid)
                    if not reader or reader.source != source(p):
                        # A different session can take over the same terminal.
                        # Retire the old owner (including queued crew/detail
                        # replies) and never reuse its resume cursor.
                        if not opening and self.active is active:
                            self.replaced(tid)
                            active = self.active
                        opening = True
                    await self.update(p, active, opening)
                    retrying = None
                    if self.active is active:
                        self.opened.set()
                        if opening:
                            self.worker.crews.refresh.set()
                except _Retry:
                    # Keep the owner and cursor. Only a confirmed missing
                    # pane or record ends the subscription.
                    delay = min(1, 2 * delay) if retrying is active else .1
                    retrying = active
                    try:
                        async with asyncio.timeout(delay):
                            while self.active is active and self.worker.inbox.online:
                                self.refresh.clear()
                                await self.refresh.wait()
                    except TimeoutError:
                        pass
                    continue
                except Exception:
                    if self.active is active and self.worker.inbox.online:
                        self.worker.send(dict(type="feed.none", id=active["id"], reason="no_record"))
                        self.close()
            try:
                await asyncio.wait_for(self.refresh.wait(), .25 if active else 5)
            except TimeoutError:
                pass

    async def background(self):
        while True:
            self.background_wake.clear()
            if self.worker.conn is not None and self.worker.inbox.online:
                panes = self.worker.inbox.panes
                for tid in list(self.cache):
                    if tid not in panes:
                        reader = self.cache.pop(tid)
                        reader.run(reader.close)
                        self.bump(tid)
                for tid, p in panes.items():
                    if not self.worker.inbox.online or panes is not self.worker.inbox.panes:
                        break
                    reader = self.cache.get(tid)
                    if p["kind"] == "shell" or (self.active and self.active["id"] == tid):
                        continue
                    if not reader or reader.source != source(p) or reader.due <= time.monotonic():
                        await self.update(p)
            try:
                await asyncio.wait_for(self.background_wake.wait(), .35)
            except TimeoutError:
                pass

    def clear_live(self):
        if self.clear_timer:
            self.clear_timer.cancel()
            self.clear_timer = None
        if self.lines and self.active:
            self.worker.send(dict(type="live", id=self.active["id"], lines=[], at=now()), owner=self.active)
        self.lines = None

    def live_view(self, p, view):
        active = self.active
        tid = p["terminal_id"]
        reader = self.cache.get(tid)
        if (not active or active["id"] != tid or not self.opened.is_set() or not reader
                or reader.turn != "working" or reader.source != source(p)):
            return
        lines = self.worker.inbox.sessions.for_pane(p).live(p, view)
        if lines is None:
            return
        if self.clear_timer:
            self.clear_timer.cancel()
        self.clear_timer = self.worker.loop.call_later(5, self.clear_live)
        if self.lines != lines and (self.lines is None or time.monotonic() >= self.live_at + .7):
            self.live_at = time.monotonic()
            self.worker.send(dict(type="live", id=tid, lines=lines, at=now()), owner=active)
            self.lines = lines

    async def shutdown(self):
        for reader in self.cache.values():
            await reader.run(reader.close)

