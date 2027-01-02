"""Retained feed views with separate foreground and background reads."""
import asyncio
from collections import OrderedDict
import os
import re
import secrets
import select
import time

import feed
import herdr
from readers import BUDGET, Reader, digest, same_launch, sent_nonces, source
from wire import NONCE, encode, error, integer, nonce, now, require, terminal_id, token


_FILES_ONLY = re.compile(r'(?:(?:"[^"\n]*/link-files/\d{4}-\d{2}-\d{2}/[^"/\n]+"|\[Image #\d+\]) *)+')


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
    if kind == "feed.find":
        query = message.get("query")
        require(isinstance(query, str) and not re.search(r"[\ud800-\udfff]", query))
        request.update(nonce=nonce(message.get("nonce")), gen=token(message.get("gen")), query=query)
    if kind == "feed.detail" and "page" in message:
        require(type(message["page"]) is bool)
        request["page"] = message["page"]
    if (kind == "feed.find" or request.get("page")) and "after" in message:
        request["after"] = token(message["after"])
    if kind in ("feed.before", "feed.detail", "feed.picture", "feed.around"):
        request.update(nonce=nonce(message.get("nonce")), gen=token(message.get("gen")))
        field = "before" if kind == "feed.before" else "item"
        value = message.get(field)
        if kind == "feed.detail" and isinstance(value, str) and value.startswith("@command/"):
            request[field] = "@command/" + token(value.removeprefix("@command/"))
        else:
            request[field] = token(value)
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

    def bind(self, source, fd):
        if source is self.source or not hasattr(select, "kqueue"):
            return
        self.close()
        self.source = source
        if source is None:
            return
        self.loop = asyncio.get_running_loop()
        try:
            if fd is None:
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
        self.reading = None
        self.inflight = set()
        self.background_wake = asyncio.Event()
        self.versions = {}
        self.page_version = 0
        self.lines = None
        self.live_at = 0
        self.clear_timer = None
        self.page_timer = None
        self.opened = asyncio.Event()
        self.opened.set()
        self.refresh = asyncio.Event()
        self.watch = RecordWatch(self.refresh)
        self.expected = OrderedDict()
        self.sent = OrderedDict()
        self.labels = OrderedDict()
        self.search = self.find_reader = self.context_reader = None

    def summary(self, p):
        reader = self.cache.get(p["terminal_id"])
        return reader.card if reader and reader.source == source(p) else {}

    def expect(self, p, key, text, at, *, first=False, unpadded=None):
        # Only in memory, never put a message or a text digest in the ledger.
        # Anchor the start so digest's usual trim cannot hide extra spaces.
        expected = (digest(">" + text), digest(">" + unpadded)) if unpadded else (digest(text),)
        self.expected[key] = (p["terminal_id"], source(p), at, expected, first, bool(unpadded))
        self.sent[key] = self.expected[key]
        if len(self.sent) > 512:
            self.sent.popitem(last=False)
        if len(self.expected) > 256:
            self.expected.popitem(last=False)

    def forget(self, key):
        self.expected.pop(key, None)

    def retire(self, key):
        self.forget(key)
        self.sent.pop(key, None)
        for ident, nonce in list(self.labels.items()):
            if nonce == key:
                del self.labels[ident]
                reader = self.cache.get(ident[0])
                if reader and reader.recent:
                    reader.records.pop(ident[2], None)
                    reader.echoes = None

    def session(self, tid, reader):
        inbox = self.worker.inbox
        pane = inbox.panes.get(tid)
        if pane and source(pane) == reader.source:
            return inbox.sessions.panes.get(tid)

    def turn(self, tid, reader, fallback):
        session = self.session(tid, reader)
        if not session:
            return fallback
        pane = self.worker.inbox.panes[tid]
        if fallback == "idle" and pane["kind"] == "agy" and not session.has("turn") and herdr.state(pane) == "working":
            # Antigravity records a step when it is there. Between two of them
            # its record looks finished while the assistant is still thinking.
            return "working"
        return session.feed_turn(fallback)

    def waits(self, tid, reader):
        session = self.session(tid, reader)
        return session is not None and session.waits() is not None

    def backend_changed(self, session):
        # Unchanged questions are rebound even on another pane's snapshot.
        reader = self.cache.get(session.tid)
        if (not reader or (not reader.empty_gen and reader.echoes != session.echoes)
                or reader.turn != session.feed_turn(getattr(reader, "record_turn", reader.turn))):
            self.refresh.set()

    def label(self, ident, key):
        self.labels[ident] = key
        self.forget(key)
        if len(self.labels) > 512:
            self.labels.popitem(last=False)

    def known(self, tid, reader, key):
        if not isinstance(key, str) or not NONCE.fullmatch(key):
            return False
        if key in self.sent:
            target, src, _, _, first, _ = self.sent[key]
            return tid == target and (src == reader.source or first and same_launch(src, reader.source))
        return reader.verified.get(key, False)

    async def verify(self, tid, reader, batch):
        session = self.session(tid, reader)
        candidates = set()
        if session and session.echoes != reader.echoes:
            # The Claude module reports only its own prompt submissions.
            if session.pane["kind"] == "claude":
                for key in session.echoes.values():
                    reader.verified[key] = True
            else:
                candidates.update(session.echoes.values())
        if batch:
            for item in batch.items:
                if item["kind"] == "user":
                    key = item.get("_client", item.get("nonce"))
                    if isinstance(key, str):
                        candidates.add(key)
        candidates = [key for key in candidates if NONCE.fullmatch(key)
                      and key not in self.sent and key not in reader.verified]
        if candidates:
            found = await reader.run(sent_nonces, tid, candidates)
            if found is not None:
                for key in candidates:
                    reader.verified[key] = key in found
        while len(reader.verified) > 1024:
            reader.verified.popitem(last=False)

    def mark(self, tid, reader, gen, items, historical=False, *, recheck=False):
        session = self.session(tid, reader)
        echoes = session.echoes if session else {}
        if not recheck:
            for item in items:
                if item["kind"] != "user":
                    continue
                key = item.get("_client", item.get("nonce"))
                if self.known(tid, reader, key) and reader.records.get(item["id"]) != key:
                    reader.records[item["id"]] = key
                    reader.echoes = None
                    if len(reader.records) > 512:
                        reader.records.popitem(last=False)
                if "_combined" in item:
                    reader.blocks[item["id"]] = item["_combined"]
                    if len(reader.blocks) > 512:
                        reader.blocks.popitem(last=False)
        exact_nonces = set(echoes.values())
        recorded = {key: ident for ident, key in reader.records.items() if key not in exact_nonces}
        exact_nonces.update(recorded)
        reserved = exact_nonces.copy()
        if session:
            reserved.update(q.nonce for q in session.queued if q.nonce)
        used = set()
        result = []
        for original in items:
            item = original
            ident = (tid, gen, item["id"])
            if "_unreadable" in item:
                item = {key: value for key, value in item.items() if key != "_unreadable"}
            if item["kind"] == "user":
                item = item.copy()
                item.pop("nonce", None)
                item.pop("_client", None)
                item.pop("_combined", None)
                block = reader.blocks.get(item["id"])
                index, linked, repeated = block or (0, False, False)
                exact = session and session.echo(item["id"])
                if not self.known(tid, reader, exact):
                    exact = reader.records.get(item["id"])
                    if recorded.get(exact) != item["id"]:
                        exact = None
                if exact and block and item["id"] not in echoes:
                    # An append UUID names the whole message, not every block.
                    sent = self.sent.get(exact)
                    if repeated or (sent and digest(item["text"]) not in sent[3]) or (not sent and index):
                        exact = None
                if exact and exact not in used:
                    used.add(exact)
                    self.label(ident, exact)
                elif self.labels.get(ident) in exact_nonces:
                    # A late record id can disprove an earlier text match,
                    # including on a page that has left the cached tail.
                    del self.labels[ident]
                elif self.expected and not historical and ident[1:] not in reader.seen and ident not in self.labels:
                    text = item.get("text", "")
                    hashed = digest(text)
                    empty = digest("") if _FILES_ONLY.fullmatch(text) else None
                    anchored = None
                    for key, (target, src, start, expected, first, padded) in list(self.expected.items()):
                        if padded and anchored is None:
                            anchored = digest(">" + text)
                        if now() - start > 600_000:
                            self.forget(key)
                        elif (key not in reserved and tid == target and
                              ((anchored if padded else hashed) in expected or empty in expected) and
                              (reader.source == src or (first and same_launch(src, reader.source))) and
                              (type(item.get("at")) is int and item["at"] >= start or
                               linked and item.get("at") is None)):
                            self.label(ident, key)
                            break
                if ident in self.labels:
                    item["nonce"] = self.labels[ident]
                if item.get("pictures") and not item.get("text", "").strip():
                    # Older phones count inline marks. Match echoes first.
                    marks = " ".join(f"[Image #{i+1}]" for i in range(len(item["pictures"])))
                    item["text"] = marks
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
            reader.records.clear()
            reader.blocks.clear()
            reader.users.clear()
            reader.user_bytes = 0
            reader.user_cursor = None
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

    def published(self, reader, items, cursor, snapshot=False):
        # Only rows the phone received may be corrected by a delta. Keep
        # these apart from the 40-row tail that background reads replace.
        if snapshot:
            reader.users.clear()
            reader.user_bytes = 0
            reader.revision = ""
            reader.repaired.clear()
        reader.user_cursor = cursor
        for item in items:
            if item["kind"] != "user":
                continue
            key = item["id"]
            if key in reader.users:
                reader.user_bytes -= reader.users[key][1]
            size = len(encode(item)) + 96
            reader.users[key] = item, size
            reader.user_bytes += size
            while reader.user_bytes > BUDGET or len(reader.users) > 512:
                dropped, (_, size) = reader.users.popitem(last=False)
                reader.user_bytes -= size
                reader.repaired.discard(dropped)

    def corrections(self, tid, reader, items=()):
        session = self.session(tid, reader)
        echoes = session.echoes if session else {}
        if reader.echoes == echoes:
            return []
        reader.echoes = echoes.copy()
        incoming = {item["id"] for item in items}
        visible = ([row for row, _ in reader.users.values()] if reader.user_cursor is not None
                   else reader.recent["items"])
        old = [row for row in visible if row["kind"] == "user" and row["id"] not in incoming]
        marked = self.mark(tid, reader, reader.gen, old, historical=True, recheck=True)
        changed = {row["id"]: row for before, row in zip(old, marked) if before != row}
        if changed:
            # A delta can still be in the old owner's queue at close. The
            # record cursor alone cannot acknowledge a change of label.
            reader.revision = "~" + secrets.token_hex(6)
            reader.repaired.update(changed)
            reader.recent["items"] = [changed.get(row["id"], row) for row in reader.recent["items"]]
        return list(changed.values())

    def bump(self, tid):
        self.versions[tid] = self.versions.get(tid, 0) + 1

    def current(self, tid, version, *, page=False):
        if version is self.search and version is not None:
            return True
        if page:
            return self.page_version == version
        return self.versions.get(tid, 0) == version

    def stop_find(self):
        if self.search:
            self.search.stop()
            self.search = None

    def clear_pages(self, tid=None):
        if self.page_timer:
            self.page_timer.cancel()
            self.page_timer = None
        readers = [self.cache.get(tid)] if tid is not None else list(self.cache.values())
        for reader in readers:
            if reader and reader.handle:
                clear = getattr(reader.handle, "clear_pages", None)
                if clear:
                    clear()

    def close(self):
        self.stop_find()
        self.clear_pages()
        if self.reading:
            self.reading.cancel()
        self.watch.close()
        self.clear_live()
        self.active = None
        self.opened.set()
        self.refresh.set()

    def open(self, message):
        self.stop_find()
        if self.active and self.active["id"] != message["id"]:
            self.clear_pages(self.active["id"])
        # A reopen of the same pane can wait for its read. In particular a
        # queued page must see the final snapshot or the new owner first.
        if self.reading and (not self.active or self.active["id"] != message["id"]):
            self.reading.cancel()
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

    def send_batch(self, request, batch, items, snapshot, turn=None, revision=""):
        message = dict(type="feed.snapshot" if snapshot else "feed.delta", id=request["id"],
                       gen=batch.gen, cursor=batch.cursor, items=items, turn=turn or batch.turn)
        if snapshot:
            if self.search and self.search.gen != batch.gen:
                self.stop_find()
            self.clear_pages(request["id"])
            message["hasMore"] = batch.has_more
            self.page_version += 1
            self.worker.crews.refresh.set()  # both clients clear the roster on a new generation
        else:
            message["cursor"] += revision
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

    def warm_open(self, p, active, *, checking=False):
        # While the background lane is occupied serve the cached tail now
        # and catch up from its exact cursor, including any upserts.
        reader = self.cache.get(active["id"])
        if ("gen" in active or p.get("feed_reason") == "ambiguous" or p.get("codex_retry")
                or not reader or not (checking or self.loading or reader.lock.locked())
                or reader.source != source(p) or not reader.recent):
            return None
        cached = reader.recent
        limit = active["limit"]
        message = dict(cached, type="feed.snapshot", id=active["id"], items=cached["items"][-limit:],
                       hasMore=cached["hasMore"] or len(cached["items"]) > limit)
        message["items"] = self.mark(active["id"], reader, cached["gen"], message["items"],
                                     historical=True, recheck=True)
        message["turn"] = self.turn(active["id"], reader, reader.record_turn)
        if self.worker.send(message, owner=active):
            self.published(reader, message["items"], cached["cursor"], True)
            self.page_version += 1
            if p["kind"] == "agy" or reader.lock.locked():
                return active  # finish the requested page after the in-flight read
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
        reader = self.cache.get(tid)
        if reader and reader.source != source(p):
            reader.run(reader.close)
            reader = None
        if not reader:
            reader = Reader(p)
        self.cache[tid] = reader
        if active and p.get("codex_watch") and not p.get("agent_session") and not p.get("feed_reason"):
            # The project can paint just before thread/started. Keep the open
            # through the bounded looks while waiting for the first ID.
            session = self.worker.inbox.sessions.panes.get(tid)
            if time.monotonic() < getattr(session, "codex_look_until", 0):
                return
        # A different daemon title arrived during the index cooldown.
        # Keep the subscription until the inbox can check that title.
        if p.get("codex_retry"):
            if opening:
                self.worker.inbox.resync.set()
            return
        async with reader.lock:
            if self.cache.get(tid) is not reader or active and self.active is not active:
                return
            reader.due = time.monotonic() + (1.5 if self.turn(tid, reader, herdr.state(p)) == "working" else 6)
            if not active:
                self.loading += 1
            try:
                request = (resume or active) if opening else peek
                replay = False
                if opening and reader.revision and request.get("gen") == reader.gen:
                    cursor, _, version = request["cursor"].partition("~")
                    replay = "~" + version != reader.revision
                    request = dict(request, cursor=cursor)
                if active and reader.empty_gen:
                    request = dict(limit=active["limit"])
                if p.get("feed_reason") == "ambiguous":
                    raise feed.FeedUnavailable("ambiguous")
                if opening and not resume and "gen" not in active and reader.recent:
                    changed = getattr(reader.handle, "history_changed", None)
                    if changed and await reader.run(changed) and self.active is active:
                        # Show the last checked rows while SQLite checks the
                        # commit. Always follow them with the verified snapshot.
                        self.warm_open(p, active, checking=True)
                data = await reader.run(reader.update, p, request, bool(active))
                await self.verify(tid, reader, data[0])
            except Exception as exc:
                if active and self.active is active:
                    await self.worker.inbox.live.wait()
                if self.cache.get(tid) is not reader:
                    return
                if getattr(exc, "transient", False):
                    if active:
                        raise _Retry from exc
                    return
                reader.run(reader.detach)
                if (isinstance(exc, feed.FeedUnavailable) and exc.reason == "no_record"
                        and self.waiting(p, reader, active, opening)):
                    return
                if session := self.session(tid, reader):
                    session.record_read({}, error=exc)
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
                self.watch.bind(*reader.changes)
            previous_urls = reader.urls
            items = self.project(tid, reader, *data)
            if session := self.session(tid, reader):
                session.record_read(reader.card, unknown=getattr(reader.handle, "unknown_steps", 0),
                                    phases=getattr(reader.handle, "skipped_phases", 0))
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
                    if await self.worker.bulk_send(message, version=version):
                        self.published(reader, items, batch.cursor, True)
                return
            if active is None or self.active is not active or not self.worker.inbox.online:
                return
            if not snapshot:
                items = self.corrections(tid, reader, items) + items
                if replay:
                    missing = reader.repaired.difference(row["id"] for row in items)
                    items = [row for key, (row, _) in reader.users.items() if key in missing] + items
            if (resume and not snapshot and not items and batch.cursor == resume["cursor"]
                    and reader.turn == resume["turn"]):
                return
            if reader.urls != previous_urls or (opening and reader.urls):
                self.worker.send(dict(type="links", id=tid, urls=reader.urls), owner=active)
            if reader.turn != "working" and not self.waits(tid, reader):
                self.clear_live()
            if self.send_batch(active, batch, items, snapshot, reader.turn, reader.revision):
                self.published(reader, items, batch.cursor, snapshot)
                if snapshot:
                    session = self.session(tid, reader)
                    # One that could not be looked up yet stays a difference,
                    # so that the next read asks for it again.
                    reader.echoes = {ident: key for ident, key in session.echoes.items() if not NONCE.fullmatch(key)
                                     or key in self.sent or key in reader.verified} if session else {}
            else:
                self.worker.send(error("too_long"))
                self.close()

    def refresh_session(self, tid, reader, active):
        turn = self.turn(tid, reader, reader.record_turn)
        online = active and self.active is active and self.worker.inbox.online
        changed = self.corrections(tid, reader) if online else []
        if not changed and reader.turn == turn:
            return
        reader.turn = reader.recent["turn"] = turn
        if online:
            if turn != "working" and not self.waits(tid, reader):
                self.clear_live()
            self.bump(tid)
            cursor = reader.user_cursor or reader.recent["cursor"]
            if self.worker.send(dict(type="feed.delta", id=tid, gen=reader.gen, cursor=cursor + reader.revision,
                                     items=changed, turn=turn), owner=active):
                self.published(reader, changed, cursor)

    def find(self, request, active):
        from feed._history import Search
        # Cancel synchronously, even when two requests arrive in one read.
        query, gen = request["query"], request["gen"]
        continued = "after" in request and query.strip()
        if continued and self.search:
            search = self.search
            if (search.gen, search.query, search.after) == (gen, query, request["after"]):
                search.advance()
                return self._found(request, active, search, True)
        self.stop_find()
        require(not continued, "gone")
        self.search = Search(gen, query)
        return self._found(request, active, self.search, False)

    async def _found(self, request, active, search, continued):
        from feed import _history
        tid, gen = request["id"], request["gen"]
        if self.active is not active or self.search is not search:
            return
        reader = self.cache.get(tid)
        if not reader or gen not in (reader.gen, reader.empty_gen):
            if self.search is search:
                self.search = None
            require(False, "gone")
        answer = dict(hits=[])
        try:
            if search.query.strip() and gen == reader.gen:
                if not continued:
                    view = await reader.run(_history.snapshot, reader, gen)
                    if self.search is not search:
                        return
                    if not self.find_reader:
                        self.find_reader = _history.Lane("feed-find")
                    self.find_reader.run(search.scan, view)
                answer = await asyncio.shield(asyncio.wrap_future(search.answer))
        except (LookupError, OSError, feed.FeedUnavailable):
            if self.search is search:
                self.search = None
                require(False, "gone")
            return
        if answer and self.search is search and self.active is active:
            await self.worker.writable.wait()
            if self.search is search and self.cache.get(tid) is reader:
                if gen not in (reader.gen, reader.empty_gen):
                    self.search = None
                    require(False, "gone")
                await self.worker.bulk_send(dict(type="feed.found", id=tid, gen=gen, nonce=request["nonce"],
                                                 **answer), active, search)

    async def around(self, request, active):
        from feed import _history
        tid, gen = request["id"], request["gen"]
        if self.active is not active:
            return
        reader = self.cache.get(tid)
        require(reader and reader.gen == gen, "gone")
        version = self.page_version
        try:
            view = await reader.run(_history.snapshot, reader, gen)
            if self.active is not active:
                return
            if not self.context_reader:
                self.context_reader = _history.Lane("feed-around")
            items = await asyncio.wrap_future(
                self.context_reader.run(_history.around, view, request["item"], lambda: self.active is not active))
        except (LookupError, OSError, feed.FeedUnavailable):
            require(False, "gone")
        if items is not None and self.active is active and self.cache.get(tid) is reader:
            require(reader.gen == gen, "gone")
            items = self.mark(tid, reader, gen, items, historical=True, recheck=True)
            await self.worker.bulk_send(dict(request, items=items), active, version)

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
                await self.verify(tid, reader, batch)
                items = self.mark(tid, reader, batch.gen, batch.items, historical=True)
                # A page can settle an earlier guess on a newer row.
                if reader.recent and self.cache.get(tid) is reader:
                    self.refresh_session(tid, reader, active)
                message.update(type="feed.page", cursor=batch.cursor + reader.revision,
                               items=items, hasMore=batch.has_more)
            elif request.get("page"):
                version = self.page_version
                try:
                    page = await reader.run(reader.handle.detail_page, request["item"], request.get("after"))
                except (LookupError, OSError, feed.FeedUnavailable):
                    require(False, "gone")
                if self.page_timer:
                    self.page_timer.cancel()
                    self.page_timer = None
                if "next" in page and self.active is active:
                    self.page_timer = asyncio.get_running_loop().call_later(60, self.clear_pages, tid)
                message.update(type="feed.detail", item=request["item"], **page)
            else:
                detail = await reader.run(reader.handle.detail, request["item"])
                raw = detail.body.encode()
                message.update(type="feed.detail", item=request["item"], diff=detail.diff,
                               body=raw[:262144].decode("utf-8", "ignore"),
                               truncated=bool(detail.truncated or len(raw) > 262144))
            if self.active is active and self.cache.get(tid) is reader:
                sent = await self.worker.bulk_send(message, active,
                                                   version if request.get("page") else request.get("version"))
                if sent and message["type"] == "feed.page":
                    self.published(reader, items, batch.cursor)

    def read_done(self, task):
        self.inflight.discard(task)
        if not task.cancelled():
            task.exception()  # the old subscription may have stopped waiting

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
                    # A switch releases the wait, while the old read still
                    # projects the exact cursor it consumed under its own lock.
                    task = asyncio.create_task(self.update(p, active, opening))
                    self.inflight.add(task)
                    task.add_done_callback(self.read_done)
                    self.reading = asyncio.shield(task)
                    try:
                        await self.reading
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling() or self.active is active:
                            raise
                        continue
                    finally:
                        self.reading = None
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
                # A busy pane can replace the map during every read. Keep
                # this pass's order but take each occupant from the latest map.
                for tid in panes:
                    if not self.worker.inbox.online:
                        break
                    p = self.worker.inbox.panes.get(tid)
                    reader = self.cache.get(tid)
                    if not p or p["kind"] == "shell" or (self.active and self.active["id"] == tid):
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
        if self.lines and any(self.lines) and self.active:
            self.worker.send(dict(type="live", id=self.active["id"], lines=[], at=now()), owner=self.active)
        self.lines = None

    def live_view(self, p, view):
        active = self.active
        tid = p["terminal_id"]
        reader = self.cache.get(tid)
        if (not active or active["id"] != tid or not self.opened.is_set() or not reader
                or reader.source != source(p)):
            return
        session = self.worker.inbox.sessions.for_pane(p)
        waits = self.waits(tid, reader)
        if reader.turn != "working" and not waits:
            return
        # Between two runs the screen has nothing to say. The command still writes.
        lines = [] if waits else session.live(p, view)
        if lines is None:
            return
        if reader.output:
            lines = [*lines[-2:], reader.output]
        if self.clear_timer:
            self.clear_timer.cancel()
        self.clear_timer = self.worker.loop.call_later(5, self.clear_live)
        shown = lines, reader.steps, waits
        if self.lines != shown and (self.lines is None or time.monotonic() >= self.live_at + .7):
            self.live_at = time.monotonic()
            message = dict(type="live", id=tid, lines=lines, at=now())
            if reader.steps:
                message["steps"] = reader.steps
            if waits:
                message["waits"] = True
            self.worker.send(message, owner=active)
            self.lines = shown

    async def shutdown(self):
        self.stop_find()
        self.clear_pages()
        pending = list(self.inflight)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        closing = [reader.run(reader.close) for reader in self.cache.values()]
        for lane in (self.find_reader, self.context_reader):
            if lane:
                lane.close()
        self.find_reader = self.context_reader = None
        self.cache.clear()
        if closing:
            # A stalled filesystem read can outlive the worker. Its owner
            # still closes the handle in order if the read returns.
            await asyncio.wait(closing, timeout=.25)

