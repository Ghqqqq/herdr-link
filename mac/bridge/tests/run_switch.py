"""Conversation switches on invented records. Pass --measure to print the load table."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
import os
import sqlite3
import sys
import tempfile
import threading
from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_worker import TID, fixture
from run_feed import event, human, item, line, meta, pb, ref, response
import feed
from feed import _files, agy
from feeds import Feeds
from readers import Reader


KiB = 1024
MiB = 1024 * KiB
FORMATS = ("claude", "codex", "codex-legacy", "agy")


class Meter:
    """Count logical preads, stream reads and SQLite step-payload fetch batches."""
    def __init__(self, stack):
        self.reset()
        self.check_owner = False
        original_stream = _files.stream
        original_pread = os.pread
        original_batch = agy.Antigravity._batch_rows

        def pread(*args):
            return self.read(original_pread(*args))

        def batch(*args):
            rows = original_batch(*args)
            self.calls += 1
            self.bytes += sum(len(r[-1]) for r in rows)
            return rows

        def parsed(fun):
            def count(*args, **kwargs):
                self.rows += 1
                return fun(*args, **kwargs)
            return count

        class Stream:
            def __init__(inner, path):
                inner.stream = original_stream(path)
                inner.owner = threading.get_ident()

            def fileno(inner):
                if self.check_owner:
                    assert inner.owner == threading.get_ident()
                return inner.stream.fileno()

            def __getattr__(inner, key):
                return getattr(inner.stream, key)

            def __enter__(inner):
                return inner

            def __exit__(inner, *args):
                inner.stream.close()

            def readline(inner, *args):
                return self.read(inner.stream.readline(*args))

            def read(inner, *args):
                return self.read(inner.stream.read(*args))

        for obj, name, replacement in (
                (_files, "stream", Stream), (os, "pread", pread),
                (agy.Antigravity, "_batch_rows", batch),
                (feed.Feed, "_record", parsed(feed.Feed._record)), (agy, "_decode", parsed(agy._decode))):
            stack.enter_context(patch.object(obj, name, replacement))

    def reset(self):
        self.bytes = self.calls = self.rows = 0

    def read(self, data):
        self.bytes += len(data)
        self.calls += 1
        return data


class Record:
    def __init__(self, stack, home, number, fmt, length):
        self.fmt = fmt
        self.agent = "codex" if fmt == "codex-legacy" else fmt
        self.sid = f"seed{number}"
        self.pane = dict(terminal_id=f"term_{number}", pane_id=f"p{number}", kind=self.agent,
                         project="", unsupported=False, agent_session=ref(self.agent, self.sid),
                         launch_pending=False, agent_status="idle", completion_seq=None)
        self.n = 0
        if fmt == "agy":
            self.path = home / f"conversations/{self.sid}.db"
            self.path.parent.mkdir(exist_ok=True)
            self.db = stack.enter_context(closing(sqlite3.connect(self.path, autocommit=True)))
            self.db.executescript("""
                pragma user_version=1;
                pragma journal_mode=wal;
                create table steps(idx integer primary key, step_type integer, status integer,
                                   step_format integer, step_payload blob);
                create table trajectory_meta(cascade_id text);
            """)
            self.db.execute("insert into trajectory_meta values(?)", (self.sid,))
            self.db.execute("begin")
            total = max(length, 5000 * 128)
            size, extra = divmod(total, 5000)
            for i in range(5000):
                self.step(size + (i < extra))
            self.db.execute("commit")
            return
        if fmt == "claude":
            self.path = home / f"projects/fake/{self.sid}.jsonl"
            header = line(dict(human("first"), sessionId=self.sid))
        else:
            self.path = home / f"sessions/2026/01/01/rollout-fake-{self.sid}.jsonl"
            header = line(meta(self.sid)) + line(item("UserMessage", "first", content="Start"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("wb") as file:
            file.write(header)
            # Put the padding inside each physical record, preserving exact offsets.
            while length - file.tell() >= 8192:
                file.write(self.row(4096))
            file.write(self.row(length - file.tell()))

    def row(self, size):
        n = self.n
        self.n += 1
        if self.fmt == "claude":
            row = dict(human(n), sessionId=self.sid)
        elif self.fmt == "codex":
            row = item("UserMessage", f"u{n}", content=str(n), turn_id=f"t{n}")
        else:
            row = event("task_started", turn_id=f"t{n}")
            header = line(row)
            row = response("user", str(n))
            row["payload"]["turn_id"] = f"t{n}"
        data = line(row)
        if self.fmt == "codex-legacy":
            data = header + data
        return data[:-1] + b" " * (size - len(data)) + b"\n"

    def step(self, size):
        # Padding is an ignored protobuf field. Every payload fits one inline fetch.
        text = str(self.n)
        payload = pb((1, 14), (4, 3), (5, pb((3, 4))), (19, pb((2, text))))
        tag = pb((100, b"x" * (size - len(payload) - 4)))
        if len(payload) + len(tag) != size:
            tag = pb((100, b"x" * (size - len(payload) - 3)))
        assert len(payload) + len(tag) == size
        self.db.execute("insert into steps values(?,14,3,0,?)", (self.n, payload + tag))
        self.n += 1

    def grow(self, size):
        if self.fmt == "agy":
            self.db.execute("begin")
            for _ in range(max(1, size // 4096)):
                self.step(min(size, 4096))
            self.db.execute("commit")
        else:
            with self.path.open("ab") as out:
                for _ in range(max(1, size // 4096)):
                    out.write(self.row(min(size, 4096)))


class Switches:
    def __init__(self, stack, fmt, count, size):
        home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        roots = feed.Roots([home], [home], [home], home)
        stack.enter_context(patch("readers.roots", return_value=roots))
        formats = [fmt] * count if isinstance(fmt, str) else fmt
        self.records = [Record(stack, home, i, kind, size) for i, kind in enumerate(formats)]
        self.meter = Meter(stack)
        live = asyncio.Event()
        live.set()
        panes = {r.pane["terminal_id"]: r.pane for r in self.records}
        inbox = SimpleNamespace(online=True, live=live, panes=panes, changed=asyncio.Event(),
                                sessions=SimpleNamespace(panes={}))
        self.frames = []

        def send(frame, **kwargs):
            if frame["type"] in ("feed.snapshot", "feed.delta"):
                self.frames.append((perf_counter(), frame, self.meter.bytes, kwargs["owner"]))
            return True

        self.feeds = Feeds(SimpleNamespace(inbox=inbox, send=send, crews=SimpleNamespace(refresh=asyncio.Event()),
                                           readers=stack.enter_context(ThreadPoolExecutor(1, "feed")),
                                           background_readers=stack.enter_context(ThreadPoolExecutor(1, "feed-background"))))

    async def switch(self, i):
        pane = self.records[i].pane
        self.feeds.open(dict(id=pane["terminal_id"], type="feed.open", limit=60))
        await self.feeds.update(pane, self.feeds.active, True)
        assert self.frames and self.frames[-1][1]["id"] == pane["terminal_id"]

    async def follow(self, i):
        await self.feeds.update(self.records[i].pane)

    async def close(self):
        self.feeds.close()
        await self.feeds.shutdown()


async def measure(fmt):
    with ExitStack() as stack:
        case = Switches(stack, fmt, 3, 50 * MiB)
        meter = case.meter

        async def tap(i, leave=None):
            case.frames.clear()
            start = perf_counter()
            before = meter.bytes
            await case.switch(i)
            delay = 1000 * (case.frames[0][0] - start)
            if leave is not None:
                await case.follow(leave)
            return delay, case.frames[0][2] - before, 1000 * (perf_counter() - start)

        def report(label, sample):
            delay, first, complete = sample
            print(f"{fmt:12} {label:12} {meter.bytes:11} {meter.calls:7} {meter.rows:7} {first:11} {delay:8.2f} {complete:8.2f}", flush=True)
            meter.reset()

        try:
            report("cold", await tap(0))
            await case.follow(1)
            await case.follow(2)
            meter.reset()
            report("unchanged", await tap(1))
            for size, i in [(KiB, 2), (MiB, 0)]:
                if i == 0:
                    await case.follow(0)
                case.records[i].grow(size)
                meter.reset()
                report(f"+{size//KiB}KiB", await tap(i))
            await case.follow(1)
            meter.reset()
            report("switch-back", await tap(1))
            await case.follow(2)
            meter.reset()
            last = 1
            delays = []
            for _ in range(10):
                i = (last + 1) % 3
                case.records[i].grow(KiB)
                delays.append(await tap(i, last))
                last = i
            report("ten-switches", tuple(map(max, zip(*delays))))
        finally:
            await case.close()


def rewrite(record, mode, n):
    if mode == "step":
        payload = pb((1, 14), (4, 3), (5, pb((3, 4))), (19, pb((2, "edited"))))
        size, = record.db.execute("select length(step_payload) from steps where idx=?", (n,)).fetchone()
        pad = size - len(payload) - (4 if size > 256 else 3)
        payload += pb((100, b"x" * pad))
        assert len(payload) == size
        record.db.execute("update steps set step_payload=? where idx=?", (payload, n))
        return
    path = record.path
    data = path.read_bytes()
    marker = (f'"content":"{n}"' if record.fmt != "codex-legacy" else f'"text":"{n}"').encode()
    offset = data.index(marker)
    end = data.index(b"\n", offset)
    change = data[offset:end].replace(f'"{n}"'.encode(), b'"edited"', 1)
    change = change.rstrip().ljust(end-offset)
    assert len(change) == end-offset
    if mode == "middle":
        with path.open("r+b") as file:
            file.seek(offset)
            file.write(change)
    else:
        updated = data[:offset] + change + data[end:]
        if mode == "replace":
            next_path = path.with_suffix(".new")
            next_path.write_bytes(updated)
            next_path.replace(path)
        else:
            path.write_bytes(updated)
            if mode == "regrow-larger":
                record.grow(KiB)


def resources():
    return len(os.listdir("/dev/fd")), {t.ident for t in threading.enumerate()}


class SwitchTests(unittest.IsolatedAsyncioTestCase):
    async def test_small_append_read_budget(self):
        for fmt in FORMATS[:-1]:
            with self.subTest(fmt=fmt), ExitStack() as stack:
                case = Switches(stack, fmt, 1, 50 * MiB)
                try:
                    await case.follow(0)
                    case.records[0].grow(KiB)
                    case.meter.reset()
                    await case.switch(0)
                    self.assertLessEqual(case.meter.bytes, 6_000_000 if fmt == "codex-legacy" else 3_000_000)
                    self.assertEqual(case.frames[-1][1]["items"][-1]["text"], str(case.records[0].n - 1))
                finally:
                    await case.close()

    async def test_unchanged_database_reuses_5000_steps(self):
        with ExitStack() as stack:
            case = Switches(stack, "agy", 1, 0)
            try:
                await case.follow(0)
                case.meter.reset()
                await case.switch(0)
                self.assertEqual((case.meter.bytes, case.meter.rows), (0, 0))
                self.assertEqual(len(case.frames[-1][1]["items"]), 60)
            finally:
                await case.close()

    async def test_database_commit_checks_once_after_first_rows(self):
        with ExitStack() as stack:
            case = Switches(stack, "agy", 1, 50 * MiB)
            record = case.records[0]
            try:
                await case.follow(0)
                # Within the checked page, just before the 24-step mutable tail.
                changed = record.n - 30
                rewrite(record, "step", changed)
                record.grow(KiB)
                case.meter.reset()
                await case.switch(0)
                self.assertEqual(case.frames[0][2], 0)
                self.assertTrue(all(owner is case.feeds.active for _, _, _, owner in case.frames))
                first, last = case.frames
                self.assertEqual(first[1]["type"], "feed.snapshot")
                self.assertNotIn("edited", [r["text"] for r in first[1]["items"]])
                self.assertEqual(last[1]["type"], "feed.snapshot")
                self.assertNotEqual(last[1]["gen"], first[1]["gen"])
                old_id = next(row["id"] for row in first[1]["items"] if row["text"] == str(changed))
                self.assertEqual([row["text"] for row in last[1]["items"] if row["id"] == old_id], ["edited"])
                self.assertEqual((case.meter.bytes, case.meter.rows), (50 * MiB + KiB, 2))
            finally:
                await case.close()

    async def test_resume_budget_after_followed_append(self):
        for fmt in FORMATS[:-1]:
            with self.subTest(fmt=fmt), ExitStack() as stack:
                case = Switches(stack, fmt, 1, 50 * MiB)
                record = case.records[0]
                try:
                    await case.switch(0)
                    first = case.frames[-1][1]
                    case.feeds.close()
                    await case.follow(0)
                    record.grow(KiB)
                    case.meter.reset()
                    case.feeds.open(dict(type="feed.open", id=first["id"], limit=60,
                                         gen=first["gen"], cursor=first["cursor"]))
                    await case.feeds.update(record.pane, case.feeds.active, True)
                    delta = case.frames[-1][1]
                    self.assertEqual(delta["type"], "feed.delta")
                    self.assertEqual([i["text"] for i in delta["items"]], [str(record.n-1)])
                    self.assertLessEqual(case.meter.bytes, 6_000_000 if fmt == "codex-legacy" else 3_000_000)
                finally:
                    await case.close()

    async def test_rewrites_across_switch(self):
        # Keep the pending sweep below the rate-limited large-file threshold.
        # Drive the real foreground/background reads until a new snapshot arrives.
        for fmt in FORMATS:
            changes = ("step",) if fmt == "agy" else ("middle", "regrow-same", "regrow-larger", "replace")
            for change in changes:
                for when in ("before", "during", "after"):
                    with self.subTest(fmt=fmt, change=change, when=when), ExitStack() as stack:
                        case = Switches(stack, fmt, 1, 2 * MiB)
                        record = case.records[0]
                        middle = record.n // 2
                        try:
                            await case.follow(0)
                            old = case.feeds.cache[record.pane["terminal_id"]].gen
                            if when == "before":
                                rewrite(record, change, middle)
                            if when == "during":
                                # Change the record after the thread built its batch,
                                # before the open can publish it on the event loop.
                                entered, release = asyncio.Event(), threading.Event()
                                loop = asyncio.get_running_loop()
                                original = Reader.read
                                def held(reader, *args, **kwargs):
                                    result = original(reader, *args, **kwargs)
                                    loop.call_soon_threadsafe(entered.set)
                                    assert release.wait(3)
                                    return result
                                with patch.object(Reader, "read", held):
                                    task = asyncio.create_task(case.switch(0))
                                    try:
                                        await asyncio.wait_for(entered.wait(), 2)
                                        rewrite(record, change, middle)
                                    finally:
                                        release.set()
                                        await task
                            else:
                                await case.switch(0)
                            if when == "after":
                                rewrite(record, change, middle)
                            for _ in range(20):
                                if case.frames[-1][1]["gen"] != old:
                                    break
                                await case.feeds.update(record.pane, case.feeds.active)
                            frame = case.frames[-1][1]
                            self.assertNotEqual(frame["gen"], old)
                            self.assertEqual(frame["type"], "feed.snapshot")
                            reader = case.feeds.cache[record.pane["terminal_id"]]
                            page = frame["items"]
                            while page and not any(r["text"] == "edited" for r in page):
                                batch = await reader.run(reader.page, page[0]["id"], 200)
                                page = batch.items
                            self.assertIn("edited", [r["text"] for r in page])
                        finally:
                            await case.close()

    async def test_later_write_rechecks_already_swept_blocks(self):
        with ExitStack() as stack:
            case = Switches(stack, "claude", 1, 2 * MiB)
            r = case.records[0]
            try:
                await case.follow(0)
                r.grow(KiB)
                await case.switch(0)
                old = case.frames[-1][1]["gen"]
                # Block one has already passed the first sweep. The next
                # growth must queue a complete new sweep behind it.
                rewrite(r, "regrow-larger", 20)
                for _ in range(16):
                    case.feeds.close()
                    await case.follow(0)
                    await case.switch(0)
                    if case.frames[-1][1]["gen"] != old:
                        break
                self.assertNotEqual(case.frames[-1][1]["gen"], old)
            finally:
                await case.close()

    async def test_blocked_read_does_not_hold_next_open(self):
        with ExitStack() as stack:
            case = Switches(stack, "claude", 2, 64 * KiB)
            feeds = case.feeds
            a, b = case.records
            inbox = feeds.worker.inbox
            feeds.worker.writable = inbox.live
            async def resolve(_, tid):
                return inbox.panes[tid]
            feeds.worker.io = resolve
            entered, release, painted = asyncio.Event(), threading.Event(), asyncio.Event()
            loop = asyncio.get_running_loop()
            original = Reader.read
            def held(reader, p, request, **kwargs):
                result = original(reader, p, request, **kwargs)
                if p is a.pane and not entered.is_set() and not request:
                    loop.call_soon_threadsafe(entered.set)
                    assert release.wait(3)
                return result
            send = feeds.worker.send
            def observe(frame, **kwargs):
                if frame["type"] == "feed.snapshot" and frame["id"] == b.pane["terminal_id"]:
                    painted.set()
                return send(frame, **kwargs)
            feeds.worker.send = observe
            try:
                await case.follow(1)
                await case.switch(0)
                first = case.frames[-1][1]
                feeds.opened.set()
                a.grow(KiB)
                with patch.object(Reader, "read", held):
                    task = asyncio.create_task(feeds.poll())
                    try:
                        await asyncio.wait_for(entered.wait(), 2)
                        feeds.open(dict(type="feed.open", id=b.pane["terminal_id"], limit=60))
                        await asyncio.wait_for(painted.wait(), 2)
                        self.assertFalse(release.is_set())
                        a.grow(KiB)
                        release.set()
                        await asyncio.gather(*feeds.inflight)
                    finally:
                        release.set()
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                frames = [f for _, f, _, _ in case.frames if f["id"] == a.pane["terminal_id"]]
                self.assertEqual(frames, [first])
                feeds.open(dict(type="feed.open", id=a.pane["terminal_id"], limit=60,
                                gen=first["gen"], cursor=first["cursor"]))
                await feeds.update(a.pane, feeds.active, True)
                delta = case.frames[-1][1]
                self.assertEqual(delta["type"], "feed.delta")
                self.assertEqual([r["text"] for r in delta["items"]], [str(a.n-2), str(a.n-1)])
            finally:
                await case.close()

    async def test_reopen_during_first_read_gets_its_own_snapshot(self):
        with ExitStack() as stack:
            case = Switches(stack, "claude", 2, MiB)
            feeds = case.feeds
            a, b = case.records
            inbox = feeds.worker.inbox
            feeds.worker.writable = inbox.live
            async def resolve(_, tid):
                return inbox.panes[tid]
            feeds.worker.io = resolve
            entered, release = asyncio.Event(), threading.Event()
            original = Reader.read
            loop = asyncio.get_running_loop()
            def held(reader, pane, request):
                result = original(reader, pane, request)
                if request is first_open:
                    loop.call_soon_threadsafe(entered.set)
                    assert release.wait(4)
                return result
            await case.follow(0)
            await case.follow(1)
            first_open = dict(type="feed.open", id=a.pane["terminal_id"], limit=60)
            second_open = dict(first_open, limit=12)
            feeds.open(first_open)
            with patch.object(Reader, "read", held):
                poll = asyncio.create_task(feeds.poll())
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    a.grow(KiB)
                    feeds.open(dict(first_open, id=b.pane["terminal_id"]))
                    await asyncio.wait_for(feeds.opened.wait(), 2)
                    feeds.open(second_open)
                    # Let the return subscription reach the still-locked reader.
                    async with asyncio.timeout(2):
                        while not case.frames or case.frames[-1][3] is not second_open:
                            await asyncio.sleep(.001)
                    a.grow(KiB)
                    release.set()
                    await asyncio.wait_for(feeds.opened.wait(), 2)
                    self.assertTrue(all(owner is not first_open for _, _, _, owner in case.frames))
                    snapshots = [frame for _, frame, _, owner in case.frames
                                 if owner is second_open and frame["type"] == "feed.snapshot"]
                    self.assertEqual([i["text"] for i in snapshots[-1]["items"]],
                                     [str(n) for n in range(a.n-second_open["limit"], a.n)])
                    a.grow(KiB)
                    await feeds.update(a.pane, second_open)
                    self.assertIs(case.frames[-1][3], second_open)
                    self.assertEqual(case.frames[-1][1]["type"], "feed.delta")
                    self.assertEqual([i["text"] for i in case.frames[-1][1]["items"]], [str(a.n-1)])
                finally:
                    release.set()
                    poll.cancel()
                    await asyncio.gather(poll, return_exceptions=True)
                    await case.close()

    async def test_window_close_and_record_replacement_retire_200_readers(self):
        from run_days import Picture, windows
        with ExitStack() as stack:
            case = Switches(stack, "claude", 200, 8192)
            counts = resources()
            sim = Picture(0)
            sim.worker.feeds = case.feeds
            pane = windows(1)["term_0"]
            try:
                for i, record in enumerate(case.records):
                    # Open a window, replace its conversation with /clear, then close it.
                    tid = f"term_{i//2}"
                    record.pane.update(terminal_id=tid, pane_id=f"p{i//2}")
                    sim.box.apply({tid: pane | record.pane}, set())
                    await case.switch(i)
                    reader = case.feeds.cache[tid]
                    owner = await reader.run(threading.current_thread)
                    handle = reader.handle._log.file
                    if i % 2:
                        async with asyncio.timeout(2):
                            while previous.is_alive():
                                await asyncio.sleep(.001)
                        self.assertTrue(previous_file.closed)
                        sim.box.apply({}, set())
                        async with asyncio.timeout(2):
                            while owner.is_alive():
                                await asyncio.sleep(.001)
                        self.assertTrue(handle.closed)
                        self.assertFalse(case.feeds.cache)
                    previous, previous_file = owner, handle
                self.assertEqual(resources(), counts)
            finally:
                await case.close()

    async def test_1000_switches_keep_owners_and_descriptors(self):
        before = resources()
        with ExitStack() as stack:
            case = Switches(stack, FORMATS, len(FORMATS), 64 * KiB)
            case.meter.check_owner = True
            owners = {}
            for cls in (feed.Feed, agy.Antigravity):
                for name in ("snapshot", "poll", "since", "before", "detail", "close"):
                    original = getattr(cls, name)
                    def checked(handle, *args, operation=original, **kwargs):
                        tid = threading.get_ident()
                        self.assertEqual(owners.setdefault(handle, tid), tid)
                        return operation(handle, *args, **kwargs)
                    stack.enter_context(patch.object(cls, name, checked))
            try:
                for i in range(1, len(FORMATS)):
                    await case.follow(i)
                await case.switch(0)
                initial = resources()
                for n in range(1000):
                    await case.switch((n+1) % len(FORMATS))
                    await case.follow(n % len(FORMATS))
                    case.frames.clear()
                self.assertEqual(resources(), initial)
                self.assertEqual(len(owners), len(FORMATS))
            finally:
                await case.close()
        for _ in range(100):
            if resources() == before:
                break
            await asyncio.sleep(.001)
        self.assertEqual(resources(), before)


class ShutdownTests(unittest.TestCase):
    def test_worker_exits_during_record_read(self):
        with fixture() as (phone, server):
            phone.wait_card(feed="ready")
            entered, release = threading.Event(), threading.Event()
            original = server.reply
            def held(method, params):
                if method == "test.feed" and params["tid"] == TID and not params.get("background"):
                    entered.set()
                    release.wait()
                return original(method, params)
            with patch.object(server, "reply", held):
                try:
                    phone.send("feed.open", id=TID)
                    self.assertTrue(entered.wait(3))
                    phone.process.stdin.close()
                    self.assertEqual(phone.process.wait(timeout=1), 0)
                finally:
                    release.set()


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]:
        print("format       case               bytes   reads   parsed first-bytes first-ms total-ms (max over ten)")
        for fmt in FORMATS:
            asyncio.run(measure(fmt))
    else:
        unittest.main()
