"""Resolve only the requested session. All offsets are uncompressed byte offsets."""
from collections import OrderedDict, deque
from compression import zstd
from dataclasses import dataclass
from functools import lru_cache
from glob import escape
from hashlib import blake2s, sha256
import json
import os
from pathlib import Path
import re
import time
from zlib import crc32

BLOCK = 64 * 1024
_prefixes = OrderedDict()


class FeedUnavailable(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass
class Roots:
    claude: list[Path]
    codex: list[Path]
    agy: list[Path]
    home: Path


def digest(value: bytes) -> str:
    return blake2s(value, digest_size=16).hexdigest()


def identity(stat):
    return stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", 0)


def stream(path):
    return zstd.open(path, "rb") if path.suffix == ".zst" else path.open("rb")


def header_record(file, agent):
    line = file.readline(BLOCK * 16)
    if not line.endswith(b"\n"):
        if agent != "claude" or len(line) < BLOCK * 16:
            return None
        # A first prompt can contain a 32 MiB picture in base64. Parse
        # the complete JSON structure without materializing its long strings.
        from ._large import _scan_json_line
        start = file.tell() - len(line)
        scanned = _scan_json_line(file.fileno(), start, 48 * 1024 * 1024, header=line)
        if not scanned:
            return None
        length, _, row, marker, _ = scanned
        file.seek(start + length)
        sid = row.get("sessionId")
        if isinstance(sid, str) and sid.startswith(marker):
            return None
        return row
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return row if isinstance(row, dict) else {}


def metadata(path, agent):
    # Claude may begin with bookkeeping records. Codex puts session_meta first.
    with stream(path) as file:
        for _ in range(32):
            row = header_record(file, agent)
            if row is None:
                break
            if agent == "claude":
                if row.get("sessionId"):
                    return row["sessionId"], None
            elif row.get("type") == "session_meta":
                data = row.get("payload")
                if not isinstance(data, dict):
                    break
                base = data.get("history_base") or row.get("history_base")
                if not base:
                    # Some writers put the link directly after session_meta.
                    line = file.readline(BLOCK)
                    if b'"history_base"' in line and line.endswith(b"\n"):
                        try:
                            record = json.loads(line)
                            if isinstance(record, dict) and record.get("type") == "history_base":
                                base = record.get("payload")
                        except (ValueError, RecursionError):
                            pass
                return data.get("id"), base
    return None, None


def valid_id(s):
    return isinstance(s, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", s)


@lru_cache(maxsize=1024)
def _listing(path, stamp, depth, epoch):
    # Share names for this directory generation, never a header or a match.
    with os.scandir(path) as entries:
        if depth:
            return tuple(path / e.name for e in entries if e.is_dir() or e.is_symlink())
        return tuple(e.name for e in entries if e.name.startswith("rollout-")
                     and e.name.endswith((".jsonl", ".jsonl.zst")))


class RolloutWatch:
    """Check the active folder on every poll and rotate through archived dates."""
    def __init__(self, roots):
        self.dates = deque()
        self.pending = set()
        self.roots = set()
        self.stamps = {}
        self.next_scan = 0
        self.epoch = time.monotonic() // 60
        self.recent = time.time_ns() - 1_000_000
        self.inventory = []
        for root in roots.codex:
            sessions = Path(root).resolve() / "sessions"
            self.roots.add(sessions)
            self._visit(sessions, 3)

    def _visit(self, path, depth):
        if depth < 3:
            self.dates.append(path)
        stamp = self.stamps[path] = self._stamp(path)
        if stamp is None:
            return
        try:
            # Recent candidate days are enumerated again at resolution.
            mtime = stamp[2]
            scan = (_listing.__wrapped__ if mtime <= stamp[4] or (depth and mtime >= self.recent)
                    or (mtime % 1000 == 0 and (depth or mtime < time.time_ns() - 2_000_000_000)) else _listing)
            names = scan(path, stamp, depth, self.epoch)
        except NotADirectoryError:
            return
        if depth:
            for child in names:
                self._visit(child, depth - 1)
        else:
            self.inventory.append((path, names))

    @staticmethod
    def _stamp(path):
        try:
            s = os.stat(path)
            return (s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns,
                    getattr(s, "st_birthtime_ns", 0), s.st_size)
        except FileNotFoundError:
            return None

    def changed(self, leaf, growing):
        # The active writer can append hundreds of records between UI polls.
        # Check its folder every time. Amortize checks of archived dates.
        folder = leaf.parent
        if self._stamp(folder) != self.stamps.get(folder):
            return True
        if self.pending and any(self._stamp(p) != self.stamps[p] for p in self.pending):
            return True
        now = time.monotonic()
        if growing and now < self.next_scan:
            return False
        self.next_scan = now + .25
        if now // 60 != self.epoch:
            return True
        paths = set(leaf.parents[1:4]) | self.roots
        for _ in range(min(len(self.dates), 8)):
            paths.add(self.dates[0])
            self.dates.rotate(-1)
        return any(self._stamp(p) != self.stamps.get(p) for p in paths)

    def incomplete(self, path):
        if len(self.pending) < 16:
            self.pending.add(path)
            self.stamps[path] = self._stamp(path)


def resolve(agent, ref, roots, watch=None):
    if agent not in ("claude", "codex"):
        raise FeedUnavailable("unsupported")
    if (not isinstance(ref, dict) or ref.get("agent", agent) != agent
            or ref.get("source", "herdr:" + agent) != "herdr:" + agent
            or not isinstance(ref.get("value"), str) or not ref["value"]):
        raise FeedUnavailable("no_record")
    claude = agent == "claude"
    dirs = {Path(root).resolve() / ("projects" if claude else "sessions")
            for root in getattr(roots, agent)}
    dirs = {d.resolve() for d in dirs if d.is_dir()}
    cache = {}

    def check(path):
        if path.is_symlink() or not path.is_file():
            return None
        path = path.resolve()
        # Only top-level Claude transcripts, never subagents/agent-*.jsonl.
        if not any(path.is_relative_to(d) and len(path.relative_to(d).parts) == (2 if claude else 4)
                   for d in dirs):
            return None
        if claude:
            if path.suffix != ".jsonl" or path.name.startswith("agent-"):
                return None
        elif not (path.name.startswith("rollout-") and path.name.endswith((".jsonl", ".jsonl.zst"))):
            return None
        if path not in cache:
            cache[path] = metadata(path, agent)
        actual, base = cache[path]
        if not valid_id(actual) or (claude and actual != path.stem):
            if watch:
                # A just-created continuation may have no complete header yet.
                watch.incomplete(path)
            return None
        return path

    def thread(path):
        # A continuation's stem ends in -<session>_<thread>. Its session_meta
        # still names the original session, while its child refers to <thread>.
        sid = cache[path][0]
        stem = path.name.removesuffix(".zst").removesuffix(".jsonl")
        _, sep, suffix = stem.rpartition("-" + sid + "_")
        return suffix if sep and valid_id(suffix) else sid

    def candidates(sid):
        if not valid_id(sid):
            raise FeedUnavailable("no_record")
        if watch and not claude:
            return {p for day, names in watch.inventory if any(sid in n for n in names)
                    for name in (os.listdir(day) if watch.stamps[day][2] >= time.time_ns() - 2_000_000_000 else names)
                    if sid in name and sid in name[8:name.rfind(".jsonl")]
                    and (p := check(day / name)) and sid in (cache[p][0], thread(p))}
        pattern = f"*/{escape(sid)}.jsonl" if claude else f"*/*/*/rollout-*{escape(sid)}*.jsonl*"
        return {p for d in dirs for f in d.glob(pattern) if (p := check(f))
                and sid in (cache[p][0], thread(p))}

    value = ref["value"]
    if ref.get("kind") == "path":
        path = roots.home / value[2:] if value.startswith("~/") else Path(value)
        leaf = check(path) if path.is_absolute() else None
        matches = {leaf} if leaf else set()
    elif ref.get("kind") == "id":
        matches = candidates(value)
        leaves = matches.copy()
        for child in matches:
            base = cache[child][1]
            if isinstance(base, dict):
                leaves.difference_update(p for p in matches if p != child and thread(p) == base.get("thread_id"))
        if matches and len(leaves) != 1:
            raise FeedUnavailable("ambiguous")
        leaf = next(iter(leaves), None)
    else:
        leaf = None
    if leaf is None:
        raise FeedUnavailable("no_record")

    chain = []
    seen = set()
    cut = None
    while True:
        if leaf in seen:
            raise FeedUnavailable("ambiguous")
        seen.add(leaf)
        sid, base = cache[leaf]
        chain.append((leaf, sid, cut))
        if base is None:
            break
        if not isinstance(base, dict):
            raise FeedUnavailable("no_record")
        parent_id = base.get("thread_id")
        parents = {p for p in candidates(parent_id) - seen if thread(p) == parent_id}
        if len(parents) != 1:
            raise FeedUnavailable("ambiguous" if parents else "no_record")
        cut, leaf = base, parents.pop()
    if matches - seen:
        raise FeedUnavailable("ambiguous")
    chain.reverse()
    # Ordinals in continuation metadata count from the original thread.
    ordinal = 0
    for i, (path, sid, base) in enumerate(chain[:-1]):
        end = base.get("end_ordinal_exclusive")
        if type(end) is int:
            chain[i] = path, sid, dict(base, end_ordinal_exclusive=end - ordinal)
            ordinal = end
    if watch:
        watch.inventory.clear()
    return chain


class Log:
    def __init__(self, path, sid, cut):
        self.path, self.sid = path, sid
        self.stat = path.stat()
        self.file = stream(path)
        try:
            self.compressed = path.suffix == ".zst"
            self._width = 1
            self._blocks = bytearray()
            self._sealed = 0
            self._sweep = None
            self._pending = False
            self._due = 0
            self.partial = self._again = 0
            self._window = b""
            self._start = 0
            if self.compressed and cut is None:
                # A zstd stream has no random index. Decompress it once, retaining
                # just a bounded tail, instead of replaying it for each 64 KiB read.
                chunks = deque(maxlen=4)
                self._header = b""
                while data := self.file.read(1024 * 1024):
                    if not chunks:
                        self._header = data[:512]
                    chunks.append(data)
                self.size = self.file.tell()
                self._window = b"".join(chunks)
                self._start = self.size - len(self._window)
            else:
                self.size = self.stat.st_size
            self.end = self.committed(self.size) if cut is None else self.cutoff(cut)
        except BaseException:
            self.file.close()
            raise

    def cutoff(self, base):
        end = base.get("end_byte_offset")
        if type(end) is int and end >= 0 and self.compressed:
            # Don't decompress an archived parent until a page reaches it.
            return end
        if type(end) is int and 0 <= end <= self.size and self.committed(end) == end:
            return end
        count = base.get("end_ordinal_exclusive")
        if type(count) is int and count >= 0:
            self.file.seek(0)
            for _ in range(count):
                if not self.file.readline().endswith(b"\n"):
                    raise FeedUnavailable("no_record")
            return self.file.tell()
        raise FeedUnavailable("no_record")

    def line(self, offset):
        if self.compressed and self._start <= offset < self._start + len(self._window):
            i = offset - self._start
            j = self._window.find(b"\n", i)
            if j >= 0:
                return self._window[i:j + 1]
        self.file.seek(offset)
        return self.file.readline()

    def row(self, start, end):
        return self.line(start) if self.compressed else self.read(start, end)

    def head(self, end, start=0):
        # A separate stream keeps the archive's decompressed tail available.
        remaining = min(end, 4 * 1024 * 1024) - start
        if remaining <= 0:
            return
        with stream(self.path) as src:
            if start:
                src.seek(start)
            while remaining:
                line = src.readline(remaining)
                if not line.endswith(b"\n"):
                    break
                remaining -= len(line)
                yield line

    def read(self, start, end):
        if self.compressed:
            if not (self._start <= start and end <= self._start + len(self._window)):
                self._start = max(0, end - 4 * 1024 * 1024)
                self.file.seek(self._start)
                self._window = self.file.read(end - self._start)
                if len(self._window) != end - self._start:
                    raise FeedUnavailable("no_record")
            return self._window[start - self._start:end - self._start]
        return os.pread(self.file.fileno(), end - start, start)

    def committed(self, end, floor=0):
        while end > floor:
            start = max(floor, end - BLOCK)
            i = self.read(start, end).rfind(b"\n")
            if i >= 0:
                return start + i + 1
            end = start
        return floor

    def advance(self, size):
        # Check all newly written bytes now, even if a large unfinished
        # record follows an answer. Sweep older, possibly rewritten bytes
        # one block at a time.
        if size > self.stat.st_size:
            floor = max(self.end, self.stat.st_size)
            end = self.committed(size, floor)
            if end > floor or floor == self.end:
                self.partial = self._again = 0
                return end
            if self.partial:
                self._again = floor
            else:
                self.partial = floor
        floor = max(self.end, self.partial - BLOCK)
        end = self.committed(self.partial, floor)
        if end > floor or floor == self.end:
            self.partial, self._again = self._again, 0
            return end
        self.partial = floor
        return self.end

    def fingerprint(self, end):
        # Include the header to catch in-place rewrites with a repeated last line.
        if self.compressed:
            return digest(self._header[:end] + self.read(max(0, end - 4096), end))
        # Seal full blocks once. The cursor also covers every byte of the
        # unfinished block, including on a cold resume after a regrowth.
        count = end // BLOCK
        if count > self._sealed:
            self._extend(count)
        if count == self._sealed:
            prefix = sha256(self._blocks).digest()
        else:
            # Reconstruct only the last, possibly incomplete group of
            # an older cursor. A changed grouping safely forces a snapshot.
            start = count - count % self._width
            blocks = self._blocks[:4 * (start // self._width)]
            for i in range(start, count):
                self._seal(blocks, i - start + 1, self._checksum(i * BLOCK, (i+1) * BLOCK))
            prefix = sha256(blocks).digest()
        # The last 4 KiB and the unsealed block overlap on most appends.
        start = max(0, min(count * BLOCK, end - 4096))
        data = self.read(start, end)
        if len(data) != end - start:
            raise FeedUnavailable("no_record")
        header = self.read(0, 512) if start else data[:512]
        tail = crc32(memoryview(data)[count * BLOCK - start:]).to_bytes(4)
        return digest(header + data[-4096:] + prefix + tail)

    @staticmethod
    def _seal(blocks, n, checksum):
        # Keep a binary tree's unfinished right edge. Each pair folds
        # into the same checksum whether read together or on later polls.
        while not n & 1:
            checksum = crc32(blocks[-4:] + checksum).to_bytes(4)
            del blocks[-4:]
            n >>= 1
        blocks.extend(checksum)

    def _extend(self, count):
        # A second reader opening the exact same file generation can
        # reuse immutable checksums. Never publish a partially verified sweep.
        key = None
        if not self._blocks and count >= 16:
            s = os.fstat(self.file.fileno())
            key = identity(s), s.st_size, s.st_mtime_ns, s.st_ctime_ns, count
            if cached := _prefixes.get(key):
                self._width, blocks = cached
                self._blocks.extend(blocks)
                self._sealed = count
                return
        # Read adjacent blocks together on cold opens, retaining exactly
        # the same per-block proofs as a sequence of small appends.
        for i in range(self._sealed, count):
            if (i - self._sealed) % 16 == 0:
                first = i
                end = min(count, first + 16)
                group = memoryview(self.read(first * BLOCK, end * BLOCK))
                if len(group) != (end - first) * BLOCK:
                    raise FeedUnavailable("no_record")
            if i == 4096 * self._width:
                # Coalesce old proofs in memory, only on committed growth.
                old = self._blocks
                self._blocks = bytearray().join(crc32(old[j:j+8]).to_bytes(4)
                                                for j in range(0, len(old), 8))
                self._width *= 2
            start = (i - first) * BLOCK
            self._seal(self._blocks, i % self._width + 1, crc32(group[start:start + BLOCK]).to_bytes(4))
        self._sealed = count
        if key:
            s = os.fstat(self.file.fileno())
            if key[:4] == (identity(s), s.st_size, s.st_mtime_ns, s.st_ctime_ns):
                _prefixes[key] = self._width, bytes(self._blocks)
                if len(_prefixes) > 32:
                    _prefixes.popitem(last=False)

    def _checksum(self, start, end):
        value = 0
        while start < end:
            stop = min(end, start + 1024 * 1024)
            block = self.read(start, stop)
            if len(block) != stop - start:
                raise FeedUnavailable("no_record")
            value = crc32(block, value)
            start = stop
        return value.to_bytes(4)

    def _verify_blocks(self, count, width, blocks):
        partial = bytearray()
        for i in range(count):
            checksum = self._checksum(i * BLOCK, (i+1) * BLOCK)
            if width == 1:
                yield checksum == blocks[4*i:4*i+4]
                continue
            self._seal(partial, i % width + 1, checksum)
            if (i+1) % width and i+1 < count:
                yield True
            else:
                start = 4 * (i // width)
                yield partial == blocks[start:start + len(partial)]
                partial.clear()

    def verify(self, growth=0):
        # A truncate and regrowth can preserve both ends. Freeze each
        # sweep, including its final partial group. Further writes require
        # another pass, never a moving end that can skip the beginning.
        if not self._sealed or not (growth or self._sweep or self._pending):
            return True
        now = time.monotonic()
        if growth:
            self._pending = True
        elif now < self._due:
            return True
        if self._sealed * BLOCK > 4 * 1024 * 1024:
            self._due = now + 1
        for _ in range(256 * 1024 // BLOCK):
            if self._sweep is None:
                if not self._pending:
                    break
                self._pending = False
                self._sweep = self._verify_blocks(self._sealed, self._width, bytes(self._blocks))
            ok = next(self._sweep, None)
            if ok is None:
                self._sweep = None
            elif not ok:
                return False
        return True

    def matching(self, end, needle, floor):
        """Grow a backwards byte search geometrically. Decode candidate lines only."""
        block_size = 8192
        while end > floor:
            start = max(floor, end - block_size)
            block = self.read(start, end)
            # Leave the partial first record for the next, larger block.
            lo = block.find(b"\n") + 1 if start else 0
            if start > floor and not lo:
                block_size *= 2
                continue
            last = len(block)
            while (match := block.rfind(needle, lo, last)) >= 0:
                last = block.rfind(b"\n", lo, match) + 1 or lo
                yield start + last, block[last:block.find(b"\n", match) + 1]
            if start == floor:
                break
            end = start + lo
            block_size *= 2

    def backwards(self, end):
        """Yield an offset and, for in-block rows, the bytes already in hand.

        The caller reads a spanning row by offset. A suspended page iterator
        must not retain a multi-megabyte attachment split across blocks.
        """
        boundary = end
        while end:
            start = max(0, end - BLOCK)
            block = self.read(start, end)
            if start and b"\n" not in block:
                end = start
                continue
            hi = len(block)
            if boundary > end and block.endswith(b"\n"):
                yield end, None
                boundary = end
            while hi:
                i = block.rfind(b"\n", 0, hi - 1) + 1
                if not i and start:
                    break
                yield start + i, block[i:hi] if boundary <= end else None
                boundary = start + i
                hi = i
            end = start
