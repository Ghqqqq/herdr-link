"""Single-threaded, read-only session feeds for the bridge."""
from compression import zstd
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
import json
import os
import time
from secrets import token_hex

import engine
from . import _rollout, claude, codex
from ._files import FeedUnavailable, Log, RolloutWatch, Roots, digest, header_record, identity, resolve, stream
from ._shared import Detail, Display, clip, obj
from ._timeline import Timeline
from ._workers import Workers

__all__ = ["Batch", "Detail", "Feed", "FeedUnavailable", "Roots", "latest_engine", "open_feed"]


@dataclass
class Batch:
    gen: str
    cursor: str
    items: list[dict]
    has_more: bool
    turn: str
    reset: bool = False


def open_feed(agent: str, ref: dict | None, cwd: str, roots: Roots) -> "Feed":
    # A working directory can contain many sessions. It never selects a record.
    try:
        if agent == "agy":
            from .agy import Antigravity
            return Antigravity(ref, roots)
        return Feed(agent, ref, roots)
    except (OSError, EOFError, zstd.ZstdError, ValueError) as exc:
        raise FeedUnavailable("no_record") from exc


def _engine_record(agent, row, sid):
    if agent == "claude" and row.get("sessionId", sid) != sid:
        return {}
    return engine.record(agent, row)


def latest_engine(agent, ref, roots):
    """A cold engine.list needs only the current leaf, never a timeline."""
    limit = 2 * 1024 * 1024
    try:
        if agent == "agy":
            from .agy import Antigravity, generation_model
            with closing(Antigravity(ref, roots)) as reader:
                return generation_model(reader._db)
        path, sid, _ = resolve(agent, ref, roots)[-1]
        with stream(path) as file:
            # Zstd has no random index. Never seek through a large archive.
            if path.suffix == ".zst":
                data = file.read(limit + 1)
                if len(data) > limit:
                    return {}
            else:
                start = max(0, file.seek(0, 2) - limit - 1)
                file.seek(start)
                data = file.read(limit + 1)
                if start:
                    data = data.partition(b"\n")[2]
        current = {}
        # Drop both partial boundaries. A later /effort overrides the
        # last model row, which also ends the search for older efforts.
        for line in reversed((b"\n" + data).rsplit(b"\n", 2049)[1:-1]):
            if b'"model"' not in line and b"local-command-stdout" not in line:
                continue
            row = codex._object(line)
            if row.get("type") in ("assistant", "user", "turn_context"):
                current = {**_engine_record(agent, row, sid), **current}
                if "model" in current:
                    break
        return current
    except (FeedUnavailable, OSError, EOFError, zstd.ZstdError, ValueError):
        return {}


class Feed:
    gen: str

    def __init__(self, agent, ref, roots):
        self._claude = agent == "claude"
        self._display = Display(roots.home)
        self._request = agent, ref, roots
        self._chain = self._resolve()
        self._limit = 60
        self._fresh = True
        self._reset = False
        self._missing = None
        self._timeline = None
        self.bad_records = self.dropped_results = 0
        self._open()

    def _open(self):
        self._logs = []
        try:
            for entry in self._chain:
                self._logs.append(Log(*entry))
            self._log = self._logs[-1]
            self.changes = None if self._log.compressed else self._log.file
            ids = [(identity(log.stat), log.sid, log.end, log.stat.st_mtime_ns)
                   for log in self._logs[:-1]]
            self._file_id = digest(repr((ids, identity(self._log.stat), self._log.sid)).encode())
            self._boundary = self._log.fingerprint(self._log.end)
        except BaseException:
            self.close()
            raise
        self.gen = token_hex(12)
        self._decoder()
        self.unknown_steps = self._counted_end = 0
        self._unknown = set()
        self.skipped_phases = 0
        self._first_title = None
        if not self._claude:
            self._phases = codex.Phases(self._log.end)
            _, ref, roots = self._request
            directory = self._log.path.parents[3]
            home = next(root for root in roots.codex if (root / "sessions").resolve() == directory)
            self._index = home.resolve() / "session_index.jsonl"
            self._thread = ref["value"] if ref["kind"] == "id" else self._log.sid
        self._first_end = -1
        self._title_authoritative = False
        self._provisional_title = False
        self._timeline = None
        self._last_turn = "idle"
        self.engine = {}
        self._engine_at = {}

    def _decoder(self):
        self._workers = Workers(self._log.path, self._display) if self._claude else None
        self._decode = (partial(claude.decode, workers=self._workers) if self._claude else
                        partial(codex.decode, workers=_rollout.Rollout(self._logs, self._display)))
        self._titles = claude.Titles(self._log.sid, self._display) if self._claude else None

    def _record(self, pos, line, detail=False):
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("type"), str):
                raise ValueError("invalid record")
            # The timeline can decode backwards, including pages older
            # than the current view. Never let those displace a newer turn.
            if (not detail and pos[0] == len(self._logs)-1
                    and row["type"] in ("assistant", "user", "turn_context")):
                seen = _engine_record(self._request[0], row, self._log.sid)
                if "model" in seen:
                    seen.setdefault("effort", None)
                for key, value in seen.items():
                    if pos[1] > self._engine_at.get(key, -1):
                        self._engine_at[key] = pos[1]
                        if value is None:
                            self.engine.pop(key, None)
                        else:
                            self.engine[key] = value
            if self._claude and row["type"] in ("ai-title", "custom-title"):
                self._titles.observe(row, pos[1])
                return None
            decode = codex.decode if not self._claude and len(line) > _rollout.LIMIT else self._decode
            event = decode(row, pos, self._display, self._logs[pos[0]].sid, detail)
            if (not detail and hasattr(self, "_phases") and pos[0] == len(self._logs) - 1
                    and pos[1] >= self._phases.start):
                self._phases.observe(row, pos[1], event)
                self.skipped_phases = self._phases.count
            # A join can revisit a row, and a page can be years older. Only
            # count distinct positions in the new part of the current log.
            if (not event and not detail and hasattr(self, "_unknown") and pos[0] == len(self._logs) - 1
                    and pos[1] >= self._counted_end and len(self._unknown) < 256
                    and (claude.unknown_step(row, self._log.sid) if self._claude else codex.unknown_step(row))):
                self._unknown.add(pos[1])
            if event:
                source = None
                for part in event.parts:
                    if part.pictures:
                        source = source or (*pos, len(line), sha256(line).digest())
                        part.source = source
            return event
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            self.bad_records += 1
            return None

    def _resolve(self):
        agent, ref, roots = self._request
        watch = None
        if agent == "codex" and isinstance(ref, dict) and ref.get("kind") == "id":
            watch = RolloutWatch(roots)
        chain = resolve(*self._request, watch=watch)
        self._watch = watch
        return chain

    def _cursor(self):
        log = self._log
        floor = ":".join(map(str, self._timeline.floor))
        return ".".join((self.gen, self._file_id, str(log.end), self._boundary,
                         str(log.stat.st_size), str(log.stat.st_mtime_ns), floor, self._turn()))

    def _turn(self):
        state = self._timeline.state
        if state == "final":
            if time.time() - self._log.stat.st_mtime < 2:
                return "working"
            self._timeline.state = "idle"
            return "idle"
        return state or "idle"

    def _batch(self, items, more=False):
        self._counted_end = self._log.end
        self.unknown_steps += len(self._unknown)
        self._unknown.clear()
        self._last_turn = self._turn()
        return Batch(self.gen, self._cursor(), items, more, self._last_turn)

    def _new_events(self, start):
        log = self._log
        index = len(self._logs) - 1
        while start < log.end:
            line = log.line(start)
            if not line.endswith(b"\n") or start + len(line) > log.end:
                raise FeedUnavailable("no_record")
            event = self._record((index, start), line)
            if event is not None:
                yield event
            start += len(line)

    def _refresh(self):
        log = self._log
        stat = log.path.stat()
        if (identity(stat) != identity(log.stat) and not log.compressed
                and not log.path.is_symlink() and log.path.is_file()):
            with log.path.open("rb") as replacement:
                if header_record(replacement, self._request[0]) is None:
                    raise FileNotFoundError("incomplete replacement")
        if self._watch and self._watch.changed(log.path, stat.st_size > log.stat.st_size):
            chain = self._resolve()
            if chain != self._chain:
                self._chain = chain
                self.close()
                self._open()
                self._reset = True
                return None
        parent_changed = any(parent.path.stat().st_mtime_ns != parent.stat.st_mtime_ns
                             for parent in self._logs[:-1])
        if (not parent_changed and identity(stat) == identity(log.stat) and stat.st_size == log.stat.st_size
                and stat.st_mtime_ns == log.stat.st_mtime_ns and stat.st_ctime_ns == log.stat.st_ctime_ns
                and log.verify()):
            if not log.partial:
                return None
        elif (parent_changed or identity(stat) != identity(log.stat) or stat.st_size <= log.stat.st_size
                or log.compressed or log.fingerprint(log.end) != self._boundary or not log.verify(stat.st_size)
                or (log.end == 0 and log.committed(stat.st_size))):
            if stat.st_size:
                chain = self._resolve()
                if chain[-1][1] != log.sid:
                    raise FeedUnavailable("no_record")
                self._chain = chain
            self.close()
            self._open()
            self._reset = True
            return None
        start = log.end
        end = log.advance(stat.st_size)
        log.stat = stat
        if end == start:
            return None
        log.end, self._boundary = end, log.fingerprint(end)
        if self._timeline is None:
            self._timeline = Timeline(self, start)
            self._timeline.page(self, self._limit)
        changes = self._timeline.append(self, self._new_events(start))
        self._timeline.end = (len(self._logs) - 1, end)
        if changes is None:
            self.gen = token_hex(12)
            self._reset = True
            self._timeline.close()
            self._timeline = None
        return changes

    def snapshot(self, limit: int) -> Batch:
        self._limit = max(1, limit)
        self._refresh()
        if self._timeline:
            self._timeline.close()
        self._timeline = Timeline(self, self._log.end)
        items, more = self._timeline.page(self, self._limit)
        self._fresh = self._reset = False
        return self._batch(items, more)

    def poll(self) -> Batch | None:
        try:
            changes = self._refresh()
            self._missing = None
        except (OSError, EOFError, zstd.ZstdError) as exc:
            if isinstance(exc, FileNotFoundError) and self._timeline:
                # Several wake hints can arrive during a single rotation.
                now = time.monotonic()
                if self._missing is None:
                    self._missing = now
                if now - self._missing < 1:
                    return None
            raise FeedUnavailable("no_record") from exc
        if self._reset:
            batch = self.snapshot(self._limit)
            batch.reset = True
            return batch
        if self._timeline is None:
            return None
        if changes is not None or self._turn() != self._last_turn:
            return self._batch(changes or [])
        return None

    def since(self, gen: str, cursor: str, *, snapshot=False) -> Batch | None:
        try:
            current = self._timeline and self._cursor() == cursor and gen == self.gen
            changes = self._refresh()
            token, file_id, offset, boundary, size, mtime, floor, state = cursor.split(".")
            end = int(offset)
            index, byte, part = map(int, floor.split(":"))
            if (self._reset or token != gen or file_id != self._file_id or len(gen) != 24
                    or not all(c in "0123456789abcdef" for c in gen)
                    or (not self._fresh and gen != self.gen) or not 0 <= end <= self._log.end
                    or not 0 <= index < len(self._logs) or not 0 <= byte <= self._logs[index].end
                    or part < 0 or state not in ("working", "idle")
                    or self._log.stat.st_size < int(size)
                    or (self._log.stat.st_size == int(size) and int(mtime) != self._log.stat.st_mtime_ns)
                    or self._log.committed(end) != end or self._log.fingerprint(end) != boundary):
                return None
            if snapshot and self._fresh and end == self._log.end:
                # The snapshot will build this exact timeline immediately.
                self.gen = gen
                return None
            if current:
                return self._batch(changes or [])
            # Reconstruct the state at the old newline, then play only records
            # after it. In particular a peek cursor may belong to a new reader.
            replay = Timeline(self, end)
            floor = (index, byte, part)
            if self._timeline and not self._fresh:
                # The phone may never have received the reader's last page.
                replay.pictures = self._timeline.pictures | replay.pictures
            if not replay.restore(self, floor):
                replay.close()
                return None
            changes = replay.append(self, self._new_events(end))
            if changes is None:
                replay.close()
                return None
            replay.end = (len(self._logs) - 1, self._log.end)
            if self._timeline:
                self._timeline.close()
            self._timeline = replay
            self.gen, self._fresh = gen, False
            return self._batch(changes)
        except (AttributeError, ValueError, OSError, EOFError, zstd.ZstdError, FeedUnavailable):
            return None

    def before(self, item_id: str, limit: int, *, accept=None) -> Batch:
        if self._timeline is None:
            self.snapshot(self._limit)
        items, more = self._timeline.page(self, max(0, limit), item_id, accept=accept)
        # Pages carry no turn on the wire. Leave a pending idle delta for poll.
        return Batch(self.gen, self._cursor(), items, more, self._turn())

    def picture_version(self):
        return tuple((identity(s), s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                     for s in (log.path.stat() for log in self._logs))

    def picture_source(self, item_id):
        if not self._timeline:
            raise LookupError
        return self._timeline.pictures[item_id]

    def picture(self, item_id, n):
        """Resolve only projected items. A rewrite must never retarget an old request."""
        from ._pictures import decode
        source = self.picture_source(item_id)
        if not source or not 0 <= n < len(source[1]):
            raise LookupError
        (index, offset, length, stamp), pictures = source
        log = self._logs[index]
        try:
            for record in self._logs:
                stat, old = record.path.stat(), record.stat
                if (identity(stat) != identity(old) or stat.st_size < old.st_size or
                        (stat.st_size == old.st_size and
                         (stat.st_mtime_ns, stat.st_ctime_ns) != (old.st_mtime_ns, old.st_ctime_ns)) or
                        (stat.st_size > old.st_size and (record is not self._log or record.compressed
                         or record.fingerprint(record.end) != self._boundary))):
                    raise LookupError
            # Bypass any read-ahead left in the file buffer on a regular log.
            raw = log.line(offset) if log.compressed else os.pread(log.file.fileno(), length, offset)
            if sha256(raw).digest() != stamp:
                raise LookupError
        except FileNotFoundError:
            raise LookupError from None
        picture = pictures[n]
        value = json.loads(raw)
        for field in picture.path:
            value = value[field]
        return decode(value, picture.start)

    def detail(self, item_id: str) -> Detail:
        if self._timeline is None:
            self.snapshot(self._limit)
        detail = self._timeline.detail(self, item_id)
        return Detail(clip(detail.body, 256 * 1024), detail.diff,
                      detail.truncated or len(detail.body.encode("utf-8", "replace")) > 256 * 1024)

    def _page_body(self, item):
        if self._timeline is None:
            raise LookupError
        found = self._timeline.detail_pos(self, item)
        if found and not found[2]:
            from ._large import LargeJsonBody
            streamed = LargeJsonBody.open(self, found[0], found[1])
            if streamed is not None:
                return streamed
        return self._timeline.detail(self, item, page=True)

    def _page_origin(self, item, body):
        origin = self._timeline.details.get(item) if self._timeline else None
        if origin is not None:
            self._timeline.details.move_to_end(item)
        return origin

    def _page_unchanged(self, item, origin, stamp):
        if not self._timeline or not origin or self._timeline.details.get(item) != origin:
            return False
        if len(self._logs) != len(stamp):
            return False
        for log, (ident, size, modified, changed) in zip(self._logs, stamp):
            old = log.stat
            if (log.path.is_symlink() or ident != identity(old) or size < old.st_size
                    or (size == old.st_size and (modified, changed) != (old.st_mtime_ns, old.st_ctime_ns))
                    or (size > old.st_size and (log is not self._log or log.compressed
                        or log.fingerprint(log.end) != self._boundary))):
                return False
        self._timeline.details.move_to_end(item)
        return True

    def clear_pages(self):
        if hasattr(self, "_pages"):
            self._pages.clear()

    def detail_page(self, item, after=None):
        from ._pages import Pages
        if not hasattr(self, "_pages"):
            self._pages = Pages()
        return self._pages.read(self, item, after)

    def _first_message(self, end):
        # Use the same origin, injection and tool-result filters as the feed.
        # A legacy response_item may precede a real completion in the same turn.
        fallback = self._first_title if self._provisional_title else None
        self._provisional_title = False
        for index, log in enumerate(self._logs):
            if log is not self._log and self._first_end >= 0:
                continue
            for line in log.head(end if log is self._log else log.end, max(0, self._first_end)):
                if not (b'"user"' in line or b'"UserMessage"' in line or
                        (not self._claude and (b'"task_complete"' in line or b'"task_started"' in line
                                              or (fallback and b'"item_completed"' in line)))):
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict):
                    continue
                if self._claude:
                    if (row.get("type") != "user" or "toolUseResult" in row
                            or ("origin" in row and obj(row["origin"]).get("kind") != "human")):
                        continue
                else:
                    payload = row.get("payload")
                    if not isinstance(payload, dict):
                        continue
                    if payload.get("type") in ("task_complete", "task_started"):
                        if fallback:
                            return fallback
                        self._title_authoritative = False
                        continue
                    if row.get("type") == "event_msg" and payload.get("type") != "item_completed":
                        continue
                # Title lookup has no item position and must not seed the
                # worker receipt index with a fictitious offset.
                decode = self._decode if self._claude else codex.decode
                event = decode(row, (index, 0), self._display, log.sid)
                if event is None:
                    continue
                if event.authoritative:
                    self._title_authoritative, fallback = True, None
                for part in event.parts:
                    if part.data.get("kind") == "user":
                        title = self._display.title(part.data.get("text"))
                        if title and not part.fallback:
                            return title
                        if not self._title_authoritative:
                            fallback = fallback or title
        if fallback:
            self._provisional_title = True
        return fallback

    def _thread_name(self):
        try:
            return codex.index_titles(self._index, self._display).get(self._thread)
        except OSError:
            return None

    def title(self) -> str | None:
        # Observing a changed title must not consume a pending poll delta.
        log = self._log
        try:
            stat = log.path.stat()
            if identity(stat) != identity(log.stat) or stat.st_size < log.stat.st_size:
                return None  # poll revalidates the session after rotation
            end = log.end
            if not log.compressed and stat.st_size > log.stat.st_size:
                end = log.committed(stat.st_size, log.end)
            title = self._titles.lookup(log, end) if self._claude else self._thread_name()
            if title:
                return title
            if self._first_end != end and (self._first_title is None or self._provisional_title):
                self._first_title = self._first_message(end)
                self._first_end = end
            return self._first_title
        except (OSError, EOFError, zstd.ZstdError):
            return None

    def close(self) -> None:
        if hasattr(self, "_pages"):
            self._pages.clear()
            del self._pages
        if self._timeline:
            self._timeline.close()
        self._timeline = None
        for log in self._logs:
            log.file.close()
