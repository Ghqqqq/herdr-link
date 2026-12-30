"""Independent reverse projection, pinned to the open feed's committed ends."""
from collections import deque, OrderedDict
from compression import zstd
from concurrent.futures import Future
from contextlib import closing, ExitStack
from copy import copy
import json
import os
from queue import Queue, ShutDown
import re
from secrets import token_hex
import stat
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
import unicodedata

from ledger import folder as _state_folder
from . import Feed, Log, Timeline, identity, stream
from ._files import BLOCK
from ._timeline import remember

_ENVELOPE = {"type", "uuid", "parentUuid", "logicalParentUuid", "sessionId", "isSidechain", "turnId", "subtype"}
_NESTED = re.compile(rb'["{}\[\]]')
_KEY, _COLON, _VAL, _PRIM, _COMMA = range(5)
_B64_KEEP = 8 * 1024
_TEXT_LIMIT = 64 * 1024 + 64
_B64_URL = re.compile(rb"data:[A-Za-z0-9.+/-]{1,64};base64,")
_B64_BODY = re.compile(rb"[A-Za-z0-9+/]+\Z")


class _StringCap:
    """Cap plainly-base64 media early and keep 64 KiB decoded UTF-8 for text."""
    __slots__ = ("start", "left", "b64", "esc", "cut")

    def __init__(self, start=0):
        self.start = start
        self.left = _TEXT_LIMIT
        self.b64 = None
        self.esc = bytearray()
        self.cut = False

    def reset(self, start):
        self.start = start
        self.left = _TEXT_LIMIT
        self.b64 = None
        self.esc.clear()
        self.cut = False

    def _check_b64(self, out):
        if self.b64 is not None or len(out) - self.start < _B64_KEEP:
            return
        sample = bytes(out[self.start:])
        match = _B64_URL.match(sample)
        body = match.end() if match else 0
        if len(sample) - body < _B64_KEEP:
            return
        limit = body + _B64_KEEP
        if _B64_BODY.fullmatch(sample[body:limit]):
            self.b64 = True
            if len(out) > self.start + limit:
                del out[self.start + limit:]
                self.cut = True
            self.left = 0
        else:
            self.b64 = False

    def _emit_unicode(self, out, seq):
        try:
            code = int(seq[2:], 16)
            cost = 1 if code < 0x80 else 2 if code < 0x800 or 0xD800 <= code <= 0xDFFF else 3
        except ValueError:
            cost = 1
        if cost > self.left:
            self.left = 0
            self.cut = True
            return False
        out.extend(seq)
        self.left -= cost
        return True

    def feed(self, out, seg):
        if not seg:
            return
        if self.left <= 0:
            self.cut = True
            return
        if not self.esc and b"\\" not in seg:
            take = min(len(seg), self.left)
            out.extend(seg[:take])
            self.left -= take
            if take < len(seg):
                self.cut = True
            self._check_b64(out)
            return
        i, n = 0, len(seg)
        while i < n and self.left > 0:
            if self.esc:
                if len(self.esc) == 1:
                    ch = seg[i]
                    i += 1
                    if ch == 117:
                        self.esc.append(ch)
                    else:
                        out.extend((92, ch))
                        self.left -= 1
                        self.esc.clear()
                else:
                    take = min(6 - len(self.esc), n - i)
                    self.esc.extend(seg[i:i + take])
                    i += take
                    if len(self.esc) == 6:
                        seq = bytes(self.esc)
                        self.esc.clear()
                        if not self._emit_unicode(out, seq):
                            break
                continue
            bs = seg.find(92, i)
            lit_end = n if bs < 0 else bs
            if lit_end > i:
                take = min(lit_end - i, self.left)
                out.extend(seg[i:i + take])
                self.left -= take
                i += take
                self._check_b64(out)
                if self.left <= 0:
                    if i < n:
                        self.cut = True
                    break
                if i < lit_end:
                    self.cut = True
                    break
            if bs < 0 or self.left <= 0:
                break
            self.b64 = False
            if i + 1 >= n:
                self.esc.append(92)
                i += 1
                break
            ch = seg[i + 1]
            if ch != 117:
                out.extend(seg[i:i + 2])
                self.left -= 1
                i += 2
            elif i + 6 > n:
                self.esc.extend(seg[i:n])
                i = n
                break
            else:
                if not self._emit_unicode(out, seg[i:i + 6]):
                    break
                i += 6
        if i < n:
            self.cut = True

    def finish(self, out):
        if self.esc and not self.cut:
            out.extend(self.esc)
        self.esc.clear()
        if self.cut:
            _trim_string(out)


def snapshot(reader, gen):
    # On the owner thread. Never pass a live file, generator or SQLite
    # connection to a search. Agy replaces its projection on each commit.
    handle = reader.handle
    if not handle or handle.gen != gen:
        raise LookupError
    if hasattr(handle, "_db"):
        if handle._path.is_symlink() or identity(handle._path.stat()) != handle._identity:
            raise LookupError
        return handle._path, handle._identity, handle._items
    logs = [(log.path, log.sid, log.stat, log.end) for log in handle._logs]
    return copy(handle._display), handle._request, logs


def _backslashes(out, end):
    i = end
    while i > 0 and out[i - 1] == 92:
        i -= 1
    return end - i


def _trim_string(out):
    # Discard an incomplete trailing UTF-8 sequence, escape, or lone high surrogate.
    i = len(out)
    while i > 0 and len(out) - i < 4 and (out[i - 1] & 0xC0) == 0x80:
        i -= 1
    if i > 0 and out[i - 1] >= 0x80:
        try:
            bytes(out[i - 1:]).decode("utf-8")
        except UnicodeDecodeError:
            del out[i - 1:]
    elif len(out) - i > 0:
        del out[i:]
    if m := re.search(rb"u[0-9a-fA-F]{0,3}\Z", bytes(out[-4:])):
        u_pos = len(out) - len(m[0])
        if _backslashes(out, u_pos) % 2:
            del out[u_pos - 1:]
    if _backslashes(out, len(out)) % 2:
        del out[-1:]
    if len(out) >= 6 and re.fullmatch(rb"\\u[dD][89abAB][0-9a-fA-F]{2}", bytes(out[-6:])):
        if _backslashes(out, len(out) - 5) % 2:
            del out[-6:]


def _private_dir():
    root = _state_folder()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError()
    if stat.S_IMODE(info.st_mode) != 0o700:
        root.chmod(0o700)
    return root


class _EnvelopeScanner:
    """Keep only top-level chain fields of a record whose structure exceeds 2 MiB."""
    def __init__(self):
        self.envelope = {}
        self.depth = 0
        self.state = _KEY
        self.quoted = False
        self.escaped = False
        self.capture = False
        self.cap = 0
        self.key = None
        self.buf = bytearray()

    def _take(self, chunk):
        if len(self.buf) + len(chunk) > self.cap:
            self.capture = False
        else:
            self.buf.extend(chunk)

    def _end_string(self):
        if self.state == _KEY:
            self.key = None
            if self.capture:
                try:
                    name = json.loads(b'"' + bytes(self.buf) + b'"')
                    if name in _ENVELOPE:
                        self.key = name
                except ValueError:
                    pass
            self.state = _COLON
        elif self.state == _VAL:
            if self.key is not None and self.capture:
                try:
                    self.envelope[self.key] = json.loads(b'"' + bytes(self.buf) + b'"')
                except ValueError:
                    pass
            self.key = None
            self.state = _COMMA

    def _end_prim(self):
        if self.key is not None:
            raw = bytes(self.buf)
            if raw == b"null":
                self.envelope[self.key] = None
            elif raw == b"true":
                self.envelope[self.key] = True
            elif raw == b"false":
                self.envelope[self.key] = False
        self.key = None

    def feed(self, block):
        i, n = 0, len(block)
        while i < n:
            if self.quoted:
                q = block.find(b'"', i)
                if q < 0:
                    if self.capture:
                        self._take(block[i:])
                    j = n
                    while j > i and block[j - 1] == 92:
                        j -= 1
                    self.escaped = bool(((n - j) % 2) ^ (j == i and self.escaped))
                    break
                j = q
                while j > i and block[j - 1] == 92:
                    j -= 1
                is_esc = bool(((q - j) % 2) ^ (j == i and self.escaped))
                if self.capture:
                    self._take(block[i:q + (1 if is_esc else 0)])
                self.escaped = False
                i = q + 1
                if not is_esc:
                    self.quoted = False
                    if self.depth == 1:
                        self._end_string()
                continue
            if self.depth > 1:
                match = _NESTED.search(block, i)
                if match is None:
                    break
                ch = block[match.start()]
                i = match.start() + 1
                if ch == 34:
                    self.quoted = True
                    self.escaped = False
                    self.capture = False
                elif ch in (123, 91):
                    self.depth += 1
                else:
                    self.depth -= 1
                    if self.depth == 1:
                        self.state = _COMMA
                continue
            if self.depth < 0:
                break
            if self.depth == 0:
                while i < n and block[i] in (9, 10, 13, 32):
                    i += 1
                if i < n:
                    if block[i] == 123:
                        self.depth = 1
                        self.state = _KEY
                        i += 1
                    else:
                        self.depth = -1
                        break
                continue
            ch = block[i]
            i += 1
            if ch in (9, 10, 13, 32):
                if self.state == _PRIM:
                    self._end_prim()
                    self.state = _COMMA
            elif ch == 34:
                self.quoted = True
                self.escaped = False
                self.buf.clear()
                if self.state == _KEY:
                    self.capture, self.cap = True, 64
                elif self.state == _VAL and self.key is not None:
                    self.capture, self.cap = True, 1024
                else:
                    self.capture = False
            elif ch == 58:
                if self.state == _COLON:
                    self.state = _VAL
            elif ch == 44:
                if self.state == _PRIM:
                    self._end_prim()
                self.key = None
                self.state = _KEY
            elif ch in (123, 91):
                self.depth = 2
                self.key = None
            elif ch == 125:
                if self.state == _PRIM:
                    self._end_prim()
                self.depth = -1
                break
            else:
                if self.state == _VAL:
                    self.state = _PRIM
                    self.buf.clear()
                if self.state == _PRIM and self.key is not None and len(self.buf) < 32:
                    self.buf.append(ch)

    def finish(self):
        return (json.dumps(self.envelope, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


class _Log(Log):
    def __init__(self, source, stack, check, leaf):
        self.path, self.sid, self.stat, self.end = source
        self.leaf = leaf
        self.check = check
        self.compressed = self.path.suffix == ".zst"
        self._stack = stack
        self._start, self._window = 0, b""
        self._file = None
        self.validate()
        if not self.compressed:
            self._file = stack.enter_context(stream(self.path))
            self.validate()

    @property
    def file(self):
        if self._file is None:
            self._materialize()
        return self._file

    def _materialize(self):
        # Decompress once into an unlinked file so backward reads are O(1)
        # instead of rewinding zstd from byte 0 on every window.
        try:
            root = _private_dir()
            tmp = self._stack.enter_context(tempfile.TemporaryFile(dir=root))
            written = 0
            with stream(self.path) as src:
                while written < self.end:
                    self.check()
                    chunk = src.read(min(BLOCK, self.end - written))
                    if not chunk:
                        raise LookupError
                    tmp.write(chunk)
                    written += len(chunk)
            self.validate()
            tmp.flush()
            if self.end > 0 and os.pread(tmp.fileno(), 1, self.end - 1) != b"\n":
                raise LookupError
            self._file = tmp
        except (zstd.ZstdError, EOFError) as exc:
            raise LookupError from exc

    def validate(self):
        old, new = self.stat, self.path.stat()
        if (self.path.is_symlink() or identity(new) != identity(old) or new.st_size < old.st_size
                or new.st_size == old.st_size and
                (new.st_mtime_ns, new.st_ctime_ns) != (old.st_mtime_ns, old.st_ctime_ns)
                or new.st_size > old.st_size and (not self.leaf or self.compressed)):
            raise LookupError
        if (self.end > 0 and not self.compressed and self._file is not None
                and os.pread(self._file.fileno(), 1, self.end - 1) != b"\n"):
            raise LookupError

    def read(self, start, end):
        self.check()
        if self.compressed:
            return os.pread(self.file.fileno(), end - start, start)
        return super().read(start, end)

    def row(self, start, end):
        self.check()
        if end - start > 1024 * 1024:
            return self.line(start)
        return self.read(start, end)

    def matching(self, end, needle, floor):
        boundary = end
        for off, raw in self.backwards(end):
            if off < floor:
                break
            if raw is None:
                raw = self.row(off, boundary)
            boundary = off
            if needle in raw:
                yield off, raw

    def line(self, offset):
        # Cap plainly-base64 media early and keep 64 KiB decoded UTF-8 for text
        # strings; if the record still exceeds 2 MiB, keep its chain envelope.
        self.check()
        self.file.seek(offset)
        head = self.file.readline(1024 * 1024)
        if not head or head.endswith(b"\n"):
            return head
        out = bytearray()
        scanner = None
        quoted = escaped = False
        cap = _StringCap()
        block = head
        while block:
            self.check()
            if scanner is not None:
                scanner.feed(block)
            elif quoted and cap.left <= 0 and b'"' not in block:
                trailing = len(block) - len(block.rstrip(b"\\"))
                escaped = bool((trailing + (escaped if trailing == len(block) else 0)) % 2)
                cap.cut = True
            else:
                end = 0
                for quote in re.finditer(b'"', block):
                    i = quote.start()
                    j = i
                    while j and block[j - 1] == 92:
                        j -= 1
                    if quoted and (((i - j) % 2) ^ (not j and escaped)):
                        continue
                    if quoted:
                        cap.feed(out, block[end:i])
                        cap.finish(out)
                    else:
                        out.extend(block[end:i])
                    out.append(34)
                    end, quoted = i + 1, not quoted
                    if quoted:
                        cap.reset(len(out))
                if quoted:
                    cap.feed(out, block[end:])
                    trailing = len(block) - len(block.rstrip(b"\\"))
                    escaped = bool((trailing + (escaped if trailing == len(block) else 0)) % 2)
                else:
                    out.extend(block[end:])
                    escaped = False
                if len(out) > 2 * 1024 * 1024:
                    scanner = _EnvelopeScanner()
                    scanner.feed(out)
                    if quoted:
                        scanner.escaped = escaped
                        if cap.cut or cap.esc:
                            scanner.capture = False
                    out.clear()
            if block.endswith(b"\n"):
                return scanner.finish() if scanner is not None else bytes(out)
            block = self.file.readline(BLOCK)
        if scanner is not None:
            return scanner.finish()
        return bytes(out) if out and not quoted else b"{}\n"


class _Projection(Feed):
    def __init__(self, view, stack, check):
        self._display, self._request, logs = view
        self._claude = self._request[0] == "claude"
        last = len(logs) - 1
        self._logs = [_Log(entry, stack, check, i == last) for i, entry in enumerate(logs)]
        self._log = self._logs[-1]
        self._decoder()
        self.engine, self._engine_at = {}, {}
        self.bad_records = 0
        self.check = check

    def _record(self, pos, line, detail=False):
        self.check()
        return super()._record(pos, line, detail)


def _rows(view, check, bind=None):
    if isinstance(view[2], dict):
        path, ident, items = view

        def validate():
            if path.is_symlink() or identity(path.stat()) != ident:
                raise LookupError

        validate()
        if bind:
            bind(validate)
        yield from reversed(items.values())
        return
    with ExitStack() as stack:
        reader = _Projection(view, stack, check)
        if bind:
            bind(lambda: [log.validate() for log in reader._logs])
        timeline = Timeline(reader, reader._log.end)
        seen = OrderedDict()
        for row in timeline.backwards(reader):
            key = row.data["id"]
            # A growing answer can be recorded more than once under its id.
            if key not in seen:
                remember(seen, key, True)
                yield row.data


def _displayed(item):
    if item["kind"] != "user":
        return item
    result = {k: v for k, v in item.items() if not k.startswith("_") and k != "nonce"}
    if item.get("pictures") and not item.get("text", "").strip():
        result["text"] = " ".join(f"[Image #{i+1}]" for i in range(len(item["pictures"])))
    return result


def around(view, item, cancelled=None):
    yield_at = monotonic() + .00035

    def check():
        nonlocal yield_at
        if cancelled and cancelled():
            raise _Cancelled
        if monotonic() >= yield_at:
            sleep(.00065)
            yield_at = monotonic() + .00035

    rows = deque(maxlen=3)
    try:
        with closing(_rows(view, check)) as source:
            for row in source:
                check()
                rows.append(row)
                if row["id"] == item:
                    nearby = list(rows)
                    for _ in range(2):
                        if older := next(source, None):
                            nearby.append(older)
                    return [_displayed(i) for i in reversed(nearby)]
    except _Cancelled:
        return None
    raise LookupError


def _fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _utf16_spans(snippet, folded):
    if snippet.isascii():
        n = len(snippet)
        return list(range(n)), list(range(1, n + 1))
    utf16 = [0]
    for char in snippet:
        utf16.append(utf16[-1] + 1 + (ord(char) > 65535))
    starts, ends = [], []
    src_a = fold_a = 0
    total = len(snippet)
    for j in range(1, total + 1):
        if j < total:
            pref = _fold(snippet[:j])
            if not folded.startswith(pref) or pref + _fold(snippet[j:]) != folded:
                continue
            fold_b = len(pref)
        else:
            fold_b = len(folded)
        u0, u1 = utf16[src_a], utf16[j]
        for _ in range(fold_b - fold_a):
            starts.append(u0)
            ends.append(u1)
        src_a, fold_a = j, fold_b
    return starts, ends


def match(item, words):
    if item["kind"] not in ("user", "assistant"):
        return
    text = _displayed(item)["text"]
    folded = _fold(text)
    if not all(word in folded for word in words):
        return
    # Case folding can expand one character, width normalization can
    # compose two. Keep source indices until after cropping the snippet.
    first, word_len = min((folded.index(word), len(word)) for word in words)
    if not text.isascii():
        first = _original(text, first)
    lead = min(48, max(0, 160 - word_len))
    start = min(max(first - lead, 0), max(len(text) - 160, 0))
    while start > 0 and unicodedata.combining(text[start]):
        start -= 1
    snippet = re.sub(r"[\r\n\u2028\u2029]", " ", text[start:start + 160])
    folded = _fold(snippet)
    starts, ends = _utf16_spans(snippet, folded)
    marks = []
    for word in words:
        offset = 0
        while (pos := folded.find(word, offset)) != -1:
            end_pos = pos + len(word)
            marks.append((starts[pos], ends[end_pos - 1]))
            offset = end_pos
    ranges = []
    for a, b in sorted(marks):
        if b <= a:
            continue
        if ranges and a < sum(ranges[-1]):
            ranges[-1][1] = max(ranges[-1][1], b - ranges[-1][0])
        else:
            ranges.append([a, b - a])
    hit = dict(item=item["id"], role=item["kind"], text=snippet, marks=ranges)
    if "at" in item:
        hit["at"] = item["at"]
    return hit


def _original(text, index):
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(_fold(text[:mid])) <= index:
            lo = mid
        else:
            hi = mid - 1
    return lo


class _Cancelled(Exception):
    pass


class Search:
    """Pause even in long runs with no visible rows, without losing the
    reverse join state. Only the dedicated reader ever waits for 'after'."""
    def __init__(self, gen, query):
        self.gen, self.query = gen, query
        self.resume = Event()
        self.cancelled = False
        self.answer = Future()
        self.after = None
        self._revalidate = None

    def stop(self):
        self.cancelled = True
        self.resume.set()

    def advance(self):
        self.after = None
        self.answer = Future()
        self.resume.set()

    def check(self):
        if self.cancelled:
            raise _Cancelled
        now = monotonic()
        if now >= self.deadline:
            self.pause()
        elif now >= self.yield_at:
            # A reader that hits only the file cache can keep reacquiring
            # the GIL before an append or a tap gets a chance to run.
            sleep(.00065)
            self.yield_at = monotonic() + .00035

    def pause(self):
        self.resume.clear()
        if self.cancelled:
            raise _Cancelled
        self.after = token_hex(16)
        if not self.answer.done():
            self.answer.set_result(dict(hits=self.hits, next=self.after))
        self.hits = []
        self.resume.wait()
        if self.cancelled:
            raise _Cancelled
        if self._revalidate:
            self._revalidate()
        self.deadline = monotonic() + .26
        self.yield_at = monotonic() + .00035

    def scan(self, view):
        self.hits = []
        self.deadline = monotonic() + .26
        self.yield_at = monotonic() + .00035
        try:
            words = tuple(dict.fromkeys(_fold(self.query).split()))
            with closing(_rows(view, self.check, self._bind)) as source:
                for row in source:
                    self.check()
                    if len(self.hits) == 20:
                        self.pause()
                    if hit := match(row, words):
                        self.hits.append(hit)
            if not self.answer.done():
                self.answer.set_result(dict(hits=self.hits))
        except _Cancelled:
            pass
        except Exception as exc:
            if not self.answer.done():
                self.answer.set_exception(exc)
        finally:
            if not self.answer.done():
                self.answer.set_result(None)

    def _bind(self, revalidate):
        self._revalidate = revalidate


class Lane:
    """One daemon worker thread for reverse reads, decoupled from inbox panes."""
    def __init__(self, name):
        self.jobs = Queue()
        Thread(target=self._serve, name=name, daemon=True).start()

    def _serve(self):
        while True:
            try:
                future, operation, args = self.jobs.get()
            except ShutDown:
                return
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(operation(*args))
                except BaseException as exc:
                    future.set_exception(exc)
            del future, operation, args

    def run(self, operation, *args):
        future = Future()
        self.jobs.put_nowait((future, operation, args))
        return future

    def close(self):
        self.jobs.shutdown()
