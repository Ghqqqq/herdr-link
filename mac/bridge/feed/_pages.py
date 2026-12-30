"""Line-preserving slices of the cleaned detail, with replayable positions."""
from collections import OrderedDict
from copy import copy
from dataclasses import dataclass
from hashlib import sha256
import re
from secrets import token_hex
import threading

from ._files import BLOCK, identity
from ._shared import Detail
from ._timeline import remember

_LARGE = 8 * 1024 * 1024

_HUNK = re.compile(rb"@@ -(\d{1,10})(?:,(\d{1,10}))? \+(\d{1,10})(?:,(\d{1,10}))? @@")
_ESCAPES = {b"n": b"\n", b"t": b"\t", b"r": b"\r"}
_GIT_HEADER = (
    b"index ", b"old mode ", b"new mode ", b"new file mode ", b"deleted file mode ",
    b"similarity index ", b"dissimilarity index ", b"copy from ", b"copy to ",
)


def _unescape(match):
    part = match[1]
    if len(part) == 3:
        return bytes([int(part, 8)])
    return _ESCAPES.get(part, part)


def _path(raw):
    name = raw.partition(b"\t")[0]
    if name.startswith(b'"') and len(name) >= 2 and name.endswith(b'"'):
        name = re.sub(rb'\\([0-3][0-7]{2}|.)', _unescape, name[1:-1])
    if name == b"/dev/null":
        return ""
    return (name[2:] if name.startswith((b"a/", b"b/")) else name).decode("utf-8", "replace")[:1024]


@dataclass
class Position:
    offset: int = 0
    line: int = 1
    file: str = ""
    old: int = 0
    new: int = 0
    left: int = 0
    right: int = 0
    partial: bytes = b""

    def header(self, raw):
        if self.left or self.right:
            if raw.startswith((b" ", b"+", b"-", b"\\")):
                return False
        if match := _HUNK.match(raw):
            self.old, self.left, self.new, self.right = (int(n or 1) for n in match.groups())
        elif raw.startswith(b"--- "):
            self.file = _path(raw[4:])
            self.new = self.old = 0
        elif raw.startswith(b"+++ "):
            self.file = _path(raw[4:]) or self.file
        elif raw.startswith(b"diff --git "):
            paths = raw[11:]
            _, sep, right = paths.partition(b" b/")
            if not sep:
                _, sep, right = paths.partition(b' "b/')
                if sep:
                    right = b'"b/' + right
            self.file = _path(right) if sep else ""
            self.new = self.old = 0
        elif raw.startswith(b"rename from "):
            self.file = _path(raw[12:]) or self.file
            self.new = self.old = 0
        elif raw.startswith(b"rename to "):
            self.file = _path(raw[10:]) or self.file
            self.new = self.old = 0
        elif raw.startswith(_GIT_HEADER):
            return True
        else:
            return False
        return True

    def start(self, data, diff):
        if not diff:
            return dict(line=self.line)
        # Header lines refer to the following file/hunk, not the previous one.
        pos = copy(self)
        if not pos.partial:
            for raw in data.split(b"\n", 16):
                if not pos.header(raw) or raw.startswith(b"@@ "):
                    break
        return dict(line=self.line, file=pos.file, old=pos.old, new=pos.new)

    def advance(self, page, diff):
        self.offset += len(page)
        self.line += page.count(b"\n")
        if not diff:
            self.partial = b"" if page.endswith(b"\n") else b"x"
            return
        lines = page.split(b"\n")
        lines[0] = self.partial + lines[0]
        self.partial = lines.pop()[:4096]
        for line in lines:
            if self.header(line):
                continue
            if self.left and line.startswith((b" ", b"-")):
                self.old += 1
                self.left -= 1
            if self.right and line.startswith((b" ", b"+")):
                self.new += 1
                self.right -= 1


def _tail(raw):
    tail = raw[-4096:].decode("utf-8", "ignore")
    if len(raw) > 4096 and raw[-4097] != 10 and "\n" in tail.rstrip("\n"):
        tail = tail.partition("\n")[2]
    return tail


class Pages:
    def __init__(self):
        self._lock = threading.Lock()
        self._epoch = 0
        self.tokens = OrderedDict()
        self.cached = None

    def clear(self):
        with self._lock:
            self._epoch += 1
            self.cached = None

    def read(self, feed, item, after):
        with self._lock:
            epoch, cached = self._epoch, self.cached
        key = feed.gen, item
        position = Position()
        if after is not None:
            bound, version, position = self.tokens[after]
            if bound != key:
                raise LookupError
            position = copy(position)
        stamp = feed.picture_version()
        body = state = origin = None
        if cached and cached[0] == key:
            if cached[4] is not None and feed._page_origin(item, cached[2]) == cached[4] and (
                    cached[1] == stamp or feed._page_unchanged(item, cached[4], stamp)):
                body, state, origin = cached[2:]
        if body is None:
            if hasattr(feed, "_logs"):
                for log, (ident, size, modified, changed) in zip(feed._logs, stamp):
                    old = log.stat
                    if (log.path.is_symlink() or ident != identity(old) or size < old.st_size
                            or (size == old.st_size and (modified, changed) != (old.st_mtime_ns, old.st_ctime_ns))
                            or (size > old.st_size and (log is not feed._log or log.compressed
                                or log.fingerprint(log.end) != feed._boundary))):
                        raise LookupError
            body = feed._page_body(item)
            origin = feed._page_origin(item, body)
            if isinstance(body, Detail):
                body.body = body.body.encode("utf-8", "replace")
                state = sha256(body.body).digest(), body.diff, body.truncated
            else:
                state = body.version
            end_stamp = feed.picture_version()
            if end_stamp != stamp:
                if feed._page_unchanged(item, origin, end_stamp):
                    stamp = end_stamp
                else:
                    raise LookupError
        if after is not None and version != state:
            with self._lock:
                if self._epoch == epoch:
                    self.cached = None
            raise LookupError
        first = after is None
        start = position.offset
        if isinstance(body, Detail):
            data = body.body[start:start + BLOCK + 1]
            tail = body.body[-4097:]
        else:
            data, tail = body.window(feed, start)
            end_stamp = feed.picture_version()
            if end_stamp != stamp:
                if feed._page_unchanged(item, origin, end_stamp):
                    stamp = end_stamp
                else:
                    with self._lock:
                        if self._epoch == epoch:
                            self.cached = None
                    raise LookupError
        more = len(data) > BLOCK
        if more:
            end = data.rfind(b"\n", 0, BLOCK) + 1
            data = data[:end] if end else data[:BLOCK].decode("utf-8", "ignore").encode()
        keep = more and not (isinstance(body, Detail) and len(body.body) > _LARGE)
        with self._lock:
            if self._epoch == epoch:
                self.cached = (key, stamp, body, state, origin) if keep else None
        reply = dict(body=data.decode(), diff=body.diff, truncated=body.truncated and not more)
        reply["from"] = position.start(data, body.diff)
        if position.partial or more and not data.endswith(b"\n"):
            reply["cut"] = True
        if more:
            position.advance(data, body.diff)
            reply["next"] = token_hex(16)
            remember(self.tokens, reply["next"], (key, state, position), 512)
            if first and not body.diff and not body.truncated:
                reply["tail"] = _tail(tail)
        return reply
