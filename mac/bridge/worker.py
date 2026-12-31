"""Herdr Link v2 stdio worker. One process per authorized phone."""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import partial
import json
import os
from pathlib import Path
import secrets
import signal
import sys
from weakref import WeakValueDictionary

sys.path.insert(0, str(Path(__file__).resolve().parent))

import arbiter
from files import Files
from folders import Folders
from actions import Action
from engines import Change, Engines
from crews import Crews
from feeds import Feeds, validate as feed_request
from inbox import Inbox
from ledger import Ledger, folder
import looks
from pictures import Pictures
from terminal import Terminal, size
import trouble
from wire import (ACTIONS, DOWN, MESSAGES, NONCE, UP, Reject, action, encode, error,
                  integer, nonce, now, require, result, terminal_id, token)

BULK = {"term.frame", "term.history", "feed.page", "feed.found", "feed.around", "feed.peek", "feed.detail", "feed.picture", "crew.detail", "look.picture"}
TERM = {"term.open", "term.close", "term.size", "term.text", "term.key", "term.scroll", "term.history"}
FEED = {"feed.open", "feed.find", "feed.around", "feed.close", "feed.detail", "feed.picture", "feed.before", "feed.peek"}

# True in an action and in every task that it starts.
acting = ContextVar("acting", default=False)


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def invalid(_):
    raise Reject("invalid")


class WindowFeeds(Feeds):
    def open(self, message):
        super().open(message)
        session = self.worker.inbox.sessions.panes.get(message["id"])
        if session and session.background_turn:
            self.worker.inbox.request_screen(session.tid)

    def bump(self, tid):
        # A closed terminal may return with the very same id. An old
        # peek must never match the first version of its replacement.
        if tid in self.worker.inbox.panes:
            self.versions[tid] = object()
        else:
            self.versions.pop(tid, None)


class Worker:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        self.epoch = secrets.token_urlsafe(16)
        self.conn = self.term = None
        self.phone = False
        self.serial = 0
        self.route = {}
        self.control = asyncio.Lock()
        self.locks = WeakValueDictionary()
        # Slots of their own for actions, including opening their arbiter
        # files and reading launch defaults. What takes seconds stays with
        # the scanners. Both pools start their threads only when needed.
        self.pool = ThreadPoolExecutor(10, "herdr")
        self.controls = ThreadPoolExecutor(8, "action")
        self.scanners = ThreadPoolExecutor(4, "scan")
        self.readers = ThreadPoolExecutor(1, "feed")
        self.background_readers = ThreadPoolExecutor(1, "feed-background")
        self.storage = ThreadPoolExecutor(1, "ledger")
        self.ledger = self.loop.run_in_executor(self.storage, Ledger)
        self.files = Files(self)
        self.folders = Folders(self)
        self.trouble = trouble.Phone()
        self.feeds = WindowFeeds(self)
        self.pictures = Pictures()
        self.crews = Crews(self)
        self.history = self.commands = None
        self.inbox = Inbox(self)
        self.ledger.add_done_callback(lambda _: self.inbox.maintenance.set())
        self.engines = Engines(self)
        self.pending = set()
        self.acting = set()
        self.look_files = []
        self.partial = b""
        self.skipping = False
        self.high = deque()
        self.bulk = deque()
        self.queued = 0
        self.paused = False
        self.writable = asyncio.Event()
        self.writable.set()
        self.output = asyncio.Event()

    def io(self, operation, *args, **kwargs):
        pool = self.controls if acting.get() else self.pool
        return self.loop.run_in_executor(pool, partial(operation, *args, **kwargs))

    def slow(self, operation, *args):
        return self.loop.run_in_executor(self.scanners, operation, *args)

    async def persist(self, method, *args):
        # Replace only a failed constructor. Concurrent callers share the
        # next opening attempt, and a failed operation is never replayed.
        if self.ledger.done() and self.ledger.exception() is not None:
            if method in ("maintain", "close"):
                return
            self.ledger = self.loop.run_in_executor(self.storage, Ledger)
            self.ledger.add_done_callback(lambda _: self.inbox.maintenance.set())
        ledger = await asyncio.shield(self.ledger)
        job = self.loop.run_in_executor(self.storage, getattr(ledger, method), *args)
        if method == "complete":
            job.add_done_callback(lambda _: self.inbox.maintenance.set())
        return await job

    async def maintain(self):
        sweep = 0
        known = None
        while True:
            self.inbox.maintenance.clear()
            if self.inbox.online and (self.loop.time() >= sweep or known != self.inbox.panes.keys()):
                known = set(self.inbox.panes)
                sweep = self.loop.time() + 3600
                try:
                    await self.slow(arbiter.prune, known)
                except OSError:
                    pass
            waits = [sweep - self.loop.time()] if self.inbox.online else []
            if self.ledger.done() and not self.ledger.exception():
                await self.files.maintain()
                if self.files.device:
                    waits.append((self.files.sweep - now()) / 1000)
                ledger = self.ledger.result()
                if ledger.unflushed or ledger.time() >= ledger.next_prune:
                    try:
                        await self.persist("maintain")
                    except Exception:
                        pass
                waits.append(1 if ledger.unflushed else (ledger.next_prune - ledger.time()) / 1000)
            try:
                await asyncio.wait_for(self.inbox.maintenance.wait(), max(1, min(waits)) if waits else None)
            except TimeoutError:
                pass

    def lock(self, kind, key):
        return self.locks.setdefault((kind, key), asyncio.Lock())

    def flow(self, _=None):
        if self.queued > 262144 or len(self.bulk) >= 64:
            self.writable.clear()
        else:
            self.writable.set()
        # Apply backpressure to stdin too, before accepting an unbounded
        # number of requests whose replies the host hasn't drained.
        pause = self.queued >= 2 * DOWN or len(self.pending) >= 512 or len(self.high) >= 2048
        if pause != self.paused and not self.stop.is_set():
            self.paused = pause
            if pause:
                self.loop.remove_reader(0)
            else:
                self.loop.add_reader(0, self.stdin)

    def send(self, message, owner=None, version=None):
        if self.conn is None:
            return False
        kind = message["type"]
        if kind in ("feed.snapshot", "feed.delta", "feed.peek"):
            pane = self.inbox.panes.get(message["id"])
            if pane and (value := self.inbox.engine(pane)):
                message = dict(message, engine=value)
        raw = encode(dict(message, conn=self.conn))
        if len(raw) > DOWN:
            return False
        queue = self.bulk if kind in BULK else self.high
        # An ordinary view cannot replace the answer to a pull.
        tid = message.get("nonce") if kind == "inbox" else message.get("id")
        if kind == "feed.delta" and self.bulk:
            # Send the page that introduced an item before its first upsert.
            for _ in range(len(self.bulk)):
                entry = self.bulk.popleft()
                if (entry[0] == self.serial and entry[1] is owner and entry[2:4] == ("feed.page", tid)
                        and entry[4] in (None, self.feeds.page_version)):
                    self.high.append(entry)
                else:
                    self.bulk.append(entry)
        if self.queued > 262144 and kind in ("inbox", "crew", "live", "links"):
            # Replace obsolete complete views, never a result or delta.
            for entry in reversed(queue):
                if entry[2:4] == (kind, tid):
                    self.queued -= len(entry[-1])
                    queue.remove(entry)
                    break
        queue.append((self.serial, owner, kind, tid, version, raw + b"\n"))
        self.queued += len(raw) + 1
        self.flow()
        self.output.set()
        if kind in ("inbox", "history") and getattr(self, "folders", None):
            self.folders.announce(message["sessions" if kind == "inbox" else "items"])
        return True

    async def bulk_send(self, message, owner=None, version=None):
        serial = self.serial
        await self.writable.wait()
        if self.serial == serial:
            return self.send(message, owner, version)
        return False

    async def produce(self, operation, *args):
        # Bound outstanding payloads, including responses waiting for space.
        serial = self.serial
        async with self.lock("bulk", operation.__name__):
            await self.writable.wait()
            if self.serial == serial:
                await operation(*args)

    async def writer(self):
        """Only this coroutine writes stdout. Never interleave two JSON lines."""
        os.set_blocking(1, False)
        try:
            while True:
                await self.output.wait()
                queue = self.high or self.bulk
                if not queue:  # disconnect cleared both queues while waking
                    continue
                entry = queue.popleft()
                serial, owner, kind, tid, version, data = entry
                self.queued -= len(data)
                if not self.high and not self.bulk:
                    self.output.clear()
                if (serial != self.serial
                        or (owner is not None and owner is not self.term and owner is not self.feeds.active)
                        or (version is not None and not self.feeds.current(tid, version, page=kind in ("feed.page", "feed.around", "feed.detail")))):
                    self.flow()
                    continue
                buf = memoryview(data)
                while buf:
                    try:
                        buf = buf[os.write(1, buf):]
                    except BlockingIOError:
                        # Until the first byte, a blocked line can still be
                        # overtaken by controls or invalidated by a newer view.
                        untouched = len(buf) == len(data)
                        if untouched:
                            queue.appendleft(entry)
                            self.queued += len(data)
                            self.output.set()
                        ready = asyncio.Event()
                        self.loop.add_writer(1, ready.set)
                        try:
                            await ready.wait()
                        finally:
                            self.loop.remove_writer(1)
                        if untouched:
                            break
                self.flow()
                await asyncio.sleep(0)
        except OSError:
            self.stop.set()

    def drop_views(self):
        # A lost watch invalidates even views still waiting for stdout.
        # Retire the feed owner so in-flight pages and crew cannot follow
        # the new snapshot. Results and the terminal are independent.
        for entry in list(self.high):
            if entry[2] in ("inbox", "feed.none"):
                self.high.remove(entry)
                self.queued -= len(entry[-1])
        if not self.high and not self.bulk:
            self.output.clear()
        self.flow()
        for tid in self.inbox.panes:
            self.feeds.bump(tid)
        if self.feeds.active:
            self.feeds.open(dict(self.feeds.active))

    def disconnect(self):
        self.serial += 1
        self.high.clear()
        self.bulk.clear()
        self.output.clear()
        self.queued = 0
        self.flow()
        self.conn = None
        self.phone = False
        self.look_files = []
        if self.history:
            self.history.disconnect()
        self.feeds.close()
        self.inbox.disconnect()
        self.feeds.versions.clear()
        if self.term:
            self.term.close(False)

    def connection(self, message, conn):
        route = message.get("route")
        require(route in ("", "direct", "relay"))
        metrics = dict(route=route, rtt=integer(message.get("rtt"), 0, 100000))
        if message["type"] == "conn.open":
            require(type(message.get("resumed")) is bool)
            self.disconnect()
            self.conn = conn
            self.phone = bool(self.files.device)  # the phone host binds a paired device
            self.route = metrics
            features = ["feed", "prompt", "live", "term", "preview"]
            features.extend(("send.next", "send.recall", "launch.folders", "close.clean"))
            features.extend(("history", "reopen", "commands", "send2", "menu", "engine", "feed.picture", "usage.refresh", "inbox.refresh"))
            features.extend(("feed.find", "feed.detail.pages", "health", "history.recall"))
            features.append("folders.browse")
            features.append("term.program")
            if self.look:
                features.extend(("look", "look.picture"))
            if self.files.device:
                features.extend(("files", "trouble.put"))
            if self.crews.available:
                features.extend(("crew", "crew.detail.rev"))
            self.send(dict(type="welcome", epoch=self.epoch, features=features, serverAt=now()))
            self.inbox.connect()
            self.tell_dropped("dropped")
        else:
            self.route = metrics
            self.inbox.changed.set()

    def tell_dropped(self, method, *args):
        async def run():
            # A failed drop must never overtake the return of the same entry.
            async with self.lock("correction", args[0] if args else None):
                while True:
                    serial = self.serial
                    try:
                        records = await self.persist(method, *args)
                        break
                    except Exception:
                        await asyncio.sleep(1)
                        if not args and self.serial != serial:
                            return
            for record in records if isinstance(records, list) else [records]:
                if record and self.serial == serial:
                    self.send(record)

        task = asyncio.create_task(run())
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    def spawn(self, serial, operation, key=""):
        async def run():
            try:
                record = await operation
                if record and self.serial == serial:
                    self.send(record)
            except Exception as exc:
                if self.serial == serial:
                    code = str(exc) if isinstance(exc, Reject) else "unavailable"
                    self.send(error(code, key))

        task = asyncio.create_task(run())
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)
        task.add_done_callback(self.flow)
        self.flow()

    async def outcomes(self, serial, keys):
        if serial != self.serial:
            return
        try:
            records = await self.persist("outcomes", keys)
            await self.folders.restore(records)
        except Exception:
            records = [error("busy", key) for key in keys]
        if serial == self.serial:
            await self.restore_look(records)
            for record in records:
                if serial != self.serial:
                    return
                if self.queued >= DOWN:
                    await self.writable.wait()
                    if serial != self.serial:
                        return
                self.send(record)

    async def restore_look(self, records):
        # A restarted worker has the outcome and reload flag, not the
        # picture names. Rebuild the view without repeating the change.
        missing = [r for r in records if "reload" in r and "look" not in r]
        if missing:
            try:
                view = await looks.request(self)
            except Exception:
                return
            for record in missing:
                record["look"] = view

    async def put_trouble(self, key, message):
        if await self.trouble.put(message.get("app"), message.get("items")):
            return dict(type="result", nonce=key, status="delivered")
        return result(key, "rejected", "invalid")

    async def get_picture(self, key, ident, known):
        self.send(dict(type="look.picture", nonce=key, id=ident, **await looks.picture(self, ident, known)))

    async def get_look(self, key):
        return dict(type="look", nonce=key, **await looks.request(self))

    async def perform(self, op, full):
        token = acting.set(True)
        try:
            record = await op.execute(full)
            if op.kind == "look.set" and self.serial == op.serial:
                await self.restore_look([record])
            if self.serial == op.serial or (op.kind in ("launch", "send", "engine.set")
                                            and record.get("status") in ("delivered", "unknown", "rejected")):
                self.send(record)
        finally:
            acting.reset(token)
            self.acting.discard(op)
            if op.answering_question and self.serial == op.serial:
                # The only changed inbox may have been ready before the
                # result. Release it even if the turn now stays still.
                self.inbox.changed.set()
                self.inbox.request_screen(op.tid)

    def writing(self, tid):
        return any((op.target or op.tid) == tid for op in self.acting)

    def dispatch(self, message, key):
        require(isinstance(message, dict))
        kind = token(message.get("type"), 96)
        conn = integer(message.get("conn"))
        if kind == "conn.open":
            return self.connection(message, conn)
        if self.conn != conn:
            return
        # Capture the owner before scheduling anything. A single read can
        # contain messages from both sides of a reconnect.
        serial = self.serial
        if kind == "conn.close":
            return self.disconnect()
        if kind == "conn.route":
            return self.connection(message, conn)
        if kind == "session.folder":
            # Host-only lookup. The inbox path is a shortened display label.
            tid = terminal_id(message.get("id"))
            reply = dict(type=kind, id=tid, nonce=nonce(message.get("nonce")))
            pane = self.inbox.panes.get(tid)
            if pane and self.inbox.online:
                reply["path"] = pane["project"]
            return self.send(reply)
        if kind == "trouble.put":
            key = nonce(message.get("nonce"))
            if not self.files.device or not self.phone:
                return self.send(result(key, "rejected", "invalid"))
            require(len(self.pending) < 256, "busy")
            return self.spawn(serial, self.put_trouble(key, message), key)
        if kind in ("file.put", "file.finish"):
            return self.spawn(serial, self.files.handle(message), key)
        if kind == "ping":
            return self.send(dict(type="pong", t=integer(message.get("t"))))
        if kind == "inbox.refresh":
            self.inbox.pull = nonce(message.get("nonce"))
            if self.inbox.pull_timer is None:
                self.inbox.pull_timer = self.loop.call_at(self.inbox.next_pull, self.inbox.resync.set)
            return
        if kind == "look.picture":
            key = nonce(message.get("nonce"))
            require(len(self.pending) < 256, "busy")
            ident, known = token(message.get("id")), message.get("stamp")
            require(known is None or isinstance(known, str) and known.isalnum() and len(known) <= 64)
            return self.spawn(serial, self.get_picture(key, ident, known), key)
        if kind == "folders.make":
            data = action(message)
            return self.spawn(serial, self.folders.make(data, serial, len(self.pending) >= 256), data["nonce"])
        if kind == "folders.list":
            key = nonce(message.get("nonce"))
            require(len(self.pending) < 256, "busy")
            return self.spawn(serial, self.folders.listing(message, key), key)
        if kind in ("history.list", "folders", "commands.list", "engine.list", "look.get", "usage.refresh"):
            key = nonce(message.get("nonce"))
            require(len(self.pending) < 256, "busy")
            if kind == "usage.refresh":
                return self.spawn(serial, self.inbox.refresh_usage(key, serial), key)
            if kind == "look.get":
                return self.spawn(serial, self.get_look(key), key)
            if kind == "engine.list":
                return self.spawn(serial, self.engines.list(message, key, serial), key)
            if kind in ("history.list", "folders"):
                if self.history is None:
                    from history import History
                    self.history = History(self)
                return self.spawn(serial, self.history.page(message, serial), key)
            if self.commands is None:
                from commands import Commands
                self.commands = Commands(self)
            return self.spawn(serial, self.commands.list(terminal_id(message.get("id")), key, serial), key)
        if kind == "hello":
            phone = token(message.get("client")) == "ios-2"
            if phone != self.phone:
                self.phone = phone
                self.inbox.account_refresh.set()
            if "open" not in message:
                return
            require(isinstance(message["open"], dict))
            kind = "feed.open"
            message = dict(message["open"], type=kind)
        if kind in ACTIONS:
            op = (Change if kind == "engine.set" else Action)(self, action(message))
            self.acting.add(op)
            self.spawn(serial, self.perform(op, len(self.pending) >= 256), key)
        elif kind == "outcome":
            keys = message.get("nonces")
            require(isinstance(keys, list) and 1 <= len(keys) <= 512)
            self.spawn(serial, self.outcomes(serial, [nonce(n) for n in keys]))
        elif kind == "crew.detail":
            tid = terminal_id(message.get("id"))
            worker_id = token(message.get("worker"))
            key = nonce(message.get("nonce"))
            active = self.feeds.active
            require(active and active["id"] == tid, "gone")
            require(len(self.pending) < 256, "busy")
            log_rev = token(message["logRev"], 64) if "logRev" in message else None
            self.spawn(serial, self.produce(self.crews.detail, active, worker_id, key, log_rev), key)
        elif kind in FEED:
            request = feed_request(message)
            if kind == "feed.open":
                self.feeds.open(request)
                return
            if kind == "feed.peek":
                require(len(self.pending) < 256, "busy")
                request["versions"] = {tid: self.feeds.versions.setdefault(tid, object())
                                       if tid in self.inbox.panes else object() for tid in request["ids"]}
                self.spawn(serial, self.feeds.peek(request, serial), key)
                return
            active = self.feeds.active
            require(active and active["id"] == request["id"], "gone")
            if kind == "feed.close":
                self.feeds.close()
            else:
                require(len(self.pending) < 256, "busy")
                if kind == "feed.find":
                    return self.spawn(serial, self.feeds.find(request, active), key)
                if kind == "feed.around":
                    return self.spawn(serial, self.produce(self.feeds.around, request, active), key)
                if kind == "feed.picture":
                    return self.spawn(serial, self.pictures.request(self, request, active), key)
                if kind == "feed.before":
                    request["version"] = self.feeds.page_version
                self.spawn(serial, self.produce(self.feeds.more, request, active), key)
        elif kind in TERM:
            tid = terminal_id(message.get("id"))
            view = integer(message.get("view"))
            if kind == "term.open":
                dims = size(message)
                if len(self.pending) >= 256:
                    return self.send(dict(type="term.closed", id=tid, view=view, code="busy"))
                if self.term:
                    self.term.retire()
                self.term = Terminal(self, tid, dims, view)
                self.spawn(serial, self.term.run())
                return
            if not self.term or self.term.view != view:
                return
            require(self.term.tid == tid, "gone")
            if kind == "term.close":
                self.term.retire()
            else:
                if len(self.pending) >= 256 and kind in ("term.key", "term.text"):
                    self.term.unwritten.add(integer(message.get("n")))
                    return self.term.fail_input()
                if len(self.pending) >= 256 and kind == "term.size":
                    return self.term.close(code="busy")
                require(len(self.pending) < 256, "busy")
                self.spawn(serial, self.term.accept(message))

    def line(self, data):
        message = None
        key = ""
        try:
            message = json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
            if isinstance(message, dict):
                field = message.get("nonce")
                if isinstance(field, str) and NONCE.fullmatch(field):
                    key = field
            self.dispatch(message, key)
        except Exception as exc:
            code = str(exc) if isinstance(exc, Reject) and str(exc) in MESSAGES else "invalid"
            if (key and isinstance(message.get("type"), str) and message["type"] in ACTIONS):
                self.send(result(key, "rejected", code))
            else:
                self.send(error(code, key))

    def stdin(self):
        try:
            data = os.read(0, 16384)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self.stop.set()
            self.loop.remove_reader(0)
            return
        pieces = data.split(b"\n")
        for index, piece in enumerate(pieces):
            complete = index < len(pieces) - 1
            if not self.skipping:
                self.partial += piece
                if len(self.partial) > UP:
                    self.send(error("too_long"))
                    self.skipping = True
                    self.partial = b""
                elif complete:
                    self.line(self.partial)
                    self.partial = b""
            if complete:
                self.skipping = False

    async def run(self):
        self.look = await self.slow(looks.program)
        os.set_blocking(0, False)
        self.loop.add_reader(0, self.stdin)
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            self.loop.add_signal_handler(sig, self.stop.set)
        tasks = [asyncio.create_task(op()) for op in (
            self.writer, self.maintain, self.inbox.sessions.run, self.inbox.watch, self.inbox.publisher, self.inbox.screens,
            self.inbox.scans, self.inbox.accounts, self.feeds.poll, self.feeds.background,
            self.crews.watch, partial(looks.watch, self))]
        for task in tasks:
            task.add_done_callback(lambda _: self.stop.set())
        try:
            await self.stop.wait()
        finally:
            self.loop.remove_reader(0)
            self.disconnect()
            tasks.extend(self.pending)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self.history:
                self.history.close()
            await self.feeds.shutdown()
            await self.crews.shutdown()
            try:
                await self.persist("close")
            except Exception:
                pass
            for pool in (self.readers, self.background_readers, self.scanners, self.pool, self.controls, self.storage):
                pool.shutdown(wait=False, cancel_futures=True)


async def main():
    trouble.start(folder())
    await Worker().run()


if __name__ == "__main__":
    if os.isatty(0):
        raise SystemExit(1)
    # No raw exception contexts, request objects or terminal output on stderr.
    asyncio.run(main())

