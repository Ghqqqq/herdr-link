"""Read oversized trajectory and JSONL details by field range, without retaining a blob."""
from codecs import getincrementaldecoder
from hashlib import sha256
from itertools import chain
import json
import os
import re
from secrets import token_hex

import ansi_text
from ._files import BLOCK, FeedUnavailable
from ._proto import Message, _varint, require
from ._shared import _SECRET, array, obj, prefix_only

_LARGE = 8 * 1024 * 1024

_INCOMPLETE = re.compile(r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*\x1b?\Z|"
                         r"(?:\x1b\[|\x9b)[0-?]*[ -/]*\Z|\x1b[ -/]*\Z")
_BEGIN = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----")
_END = re.compile(r"-----END [^-\n]*PRIVATE KEY-----")
_HIDDEN = "[已隐藏]"


def _plain(chunks):
    decoder = getincrementaldecoder("utf-8")()
    pending = ""
    hidden = False
    for data in chain(chunks, (None,)):
        try:
            text = pending + decoder.decode(data or b"", final=data is None)
        except UnicodeError as exc:
            raise FeedUnavailable("unsupported") from exc
        pending = ""
        if data is not None and ("\x1b" in text or "\x9b" in text or "\x9d" in text):
            if mark := _INCOMPLETE.search(text):
                if len(text) - mark.start() <= 4 * BLOCK:
                    pending, text = text[mark.start():], text[:mark.start()]
        yield ansi_text.plain(("\x1b[8m" if hidden else "") + text)
        if "\x1b" in text or "\x9b" in text:
            for mark in ansi_text.CONTROL.finditer(text):
                if mark["sgr"] is not None:
                    hidden = ansi_text._conceal(hidden, mark["sgr"])


def _marker_prefix(rest):
    if "\n" in rest or len(rest) > 4 * BLOCK:
        return False
    if "-" not in rest:
        return True
    trimmed = rest.rstrip("-")
    return "-" not in trimmed and trimmed.endswith("PRIVATE KEY") and len(rest) - len(trimmed) < 5


def _private(chunks):
    # Keep only an unfinished marker. The key between markers is skipped,
    # however many blocks it occupies.
    hidden = False
    pending = ""
    for part in chain(chunks, (None,)):
        text = pending + (part or "")
        start = 0
        while match := (_END if hidden else _BEGIN).search(text, start):
            if not hidden:
                yield text[start:match.start()] + _HIDDEN
            hidden = not hidden
            start = match.end()
        stop = len(text)
        if part is not None:
            marker = "-----END " if hidden else "-----BEGIN "
            last = text.rfind(marker, start)
            if last >= 0 and _marker_prefix(text[last + len(marker):]):
                stop = last
            else:
                stop = max(start, stop - len(marker))
        pending = text[stop:]
        if not hidden:
            yield text[start:stop]


def _clean(chunks):
    # Keep the longest possible *prefix* of a token, plus its left word
    # boundary. Once a variable-length value matches, skip its continuation.
    pending = previous = ""
    skip = None
    for part in chain(_private(_plain(chunks)), (None,)):
        text = pending + (part or "")
        start = 0
        if skip:
            start = skip.match(text).end()
            if start == len(text):
                pending = ""
                continue
            skip = None
        text = previous + text[start:]
        start = len(previous)
        stop = len(text) if part is None else max(start, len(text) - 40)
        for match in _SECRET.finditer(text, start):
            if match.start() >= stop:
                break
            yield (text[start:match.start()] + _HIDDEN).encode()
            start = match.end()
            if start == len(text) and not match[0].startswith("AKIA"):
                skip = re.compile(r"\w*" if match[0].startswith("g") else r"[\w-]*", re.ASCII)
        if start < stop:
            yield text[start:stop].encode()
        stop = max(start, stop)
        previous, pending = text[max(0, stop - 1):stop], text[stop:]


def _lines(block):
    # Unlike the small Message index, this iterator has no line-count
    # limit and keeps only the current line's protobuf fields.
    buf = block._buf
    for pos, end in block._ranges(3, 1):
        while pos < end:
            tag, pos = _varint(buf, pos, end)
            field, wire = divmod(tag, 8)
            require(0 < field < 1 << 29)
            if wire == 0:
                require(field != 3)
                _, pos = _varint(buf, pos, end)
            elif wire == 2:
                size, pos = _varint(buf, pos, end)
                require(pos + size <= end)
                if field == 3:
                    line = Message(buf, pos, pos + size)
                    code = line.number(2)
                    require(code in (1, 2, 3))
                    yield code, line
                pos += size
            else:
                require(field != 3 and wire in (1, 5))
                pos += 8 if wire == 1 else 4
                require(pos <= end)


def _field(message):
    for start, end in message._ranges(1, 1):
        for i in range(start, end, BLOCK):
            yield message._buf[i:min(i + BLOCK, end)]


def _raw(buf, diff):
    result = Message(buf).child(140).child(2)
    if not diff:
        yield from _field(result)
        return
    payload = result.child(6).child(2)
    kind = payload.number(1)
    path = payload.text(2)
    require(kind in (1, 2, 3) and path and 3 in payload)
    block = payload.child(3)
    start = block.number(1)
    require(start < 2**31 and 3 in block)
    before = after = 0
    for code, _ in _lines(block):
        before += code != 1
        after += code != 2
    old = "/dev/null" if kind == 1 else path if path.startswith("/") else "a/" + path
    new = path if path.startswith("/") else "b/" + path
    yield (f"--- {old}\n+++ {new}\n"
           f"@@ -{start + bool(before)},{before} +{start + bool(after)},{after} @@\n").encode()
    data = bytearray()
    for code, line in _lines(block):
        data.append(b"+- "[code - 1])
        for part in _field(line):
            data.extend(part)
            if len(data) >= BLOCK:
                yield bytes(data)
                data.clear()
        data.append(10)
    if data:
        yield bytes(data)


class LargeBody:
    truncated = False

    def __init__(self, idx, checksum, diff):
        self.idx, self.version, self.diff = idx, (idx, checksum), diff
        self.source = None
        self.blob = None

    def __getitem__(self, index):
        return self.blob[index]

    def __len__(self):
        return len(self.blob)

    def window(self, feed, offset):
        from .agy import _reading
        with _reading(), feed._db.blobopen("steps", "step_payload", self.idx, readonly=True) as blob:
            self.blob = blob
            try:
                if not self.source or offset < self.start:
                    self.source = _clean(_raw(self, self.diff))
                    self.start, self.data = 0, b""
                while self.start + len(self.data) <= offset + BLOCK:
                    chunk = next(self.source, None)
                    if chunk is None:
                        break
                    self.data += chunk
                    consumed = min(len(self.data), offset - self.start)
                    self.start += consumed
                    self.data = self.data[consumed:]
                data = self.data[offset - self.start:offset - self.start + BLOCK + 1]
                tail = b""
                if not offset and not self.diff and len(data) > BLOCK:
                    for chunk in _clean(_raw(self, False)):
                        tail = (tail + chunk)[-4097:]
                return data, tail
            except BaseException:
                self.source = None
                raise
            finally:
                self.blob = None


def _backslashes(chunk, end):
    i = end
    while i > 0 and chunk[i - 1] == 92:
        i -= 1
    return end - i


def _safe_json_cut(chunk):
    cut = len(chunk)
    i = cut
    while i > 0 and cut - i < 4 and (chunk[i - 1] & 0xC0) == 0x80:
        i -= 1
    if i > 0 and chunk[i - 1] >= 0x80:
        try:
            chunk[i - 1:cut].decode("utf-8")
        except UnicodeDecodeError:
            cut = i - 1
    elif cut - i > 0:
        cut = i
    if match := re.search(rb"u[0-9a-fA-F]{0,3}\Z", chunk[max(0, cut - 4):cut]):
        u_pos = cut - len(match[0])
        if _backslashes(chunk, u_pos) % 2:
            cut = u_pos - 1
    if _backslashes(chunk, cut) % 2:
        cut -= 1
    if cut >= 6 and re.fullmatch(rb"\\u[dD][89abAB][0-9a-fA-F]{2}", chunk[cut - 6:cut]):
        if _backslashes(chunk, cut - 5) % 2:
            cut -= 6
    return cut


def _json_string(fd, start, end):
    pos = start
    pending = b""
    while pos < end:
        raw = os.pread(fd, min(BLOCK, end - pos), pos)
        if not raw:
            raise LookupError
        pos += len(raw)
        chunk = pending + raw
        pending = b""
        if pos < end:
            cut = _safe_json_cut(chunk)
            pending, chunk = chunk[cut:], chunk[:cut]
        if not chunk:
            continue
        if b"\\" in chunk:
            try:
                yield json.loads(b'"' + chunk + b'"').encode("utf-8", "replace")
            except ValueError as exc:
                raise FeedUnavailable("unsupported") from exc
        else:
            yield chunk
    if pending:
        try:
            yield json.loads(b'"' + pending + b'"').encode("utf-8", "replace")
        except ValueError as exc:
            raise FeedUnavailable("unsupported") from exc


def _line_exceeds(fd, offset, end, limit):
    stop = min(end, offset + limit)
    pos = offset
    while pos < stop:
        chunk = os.pread(fd, min(BLOCK, stop - pos), pos)
        if not chunk or b"\n" in chunk:
            return False
        pos += len(chunk)
    return pos < end


def _scan_json_line(fd, offset, log_end, *, header=None):
    marker = f"__HERDR_SPAN_{token_hex(8)}_"
    skeleton = bytearray()
    str_buf = bytearray()
    spans = []
    hasher = sha256() if header is None else None
    quoted = escaped = str_large = done = False
    str_start = 0
    pos = offset
    while pos < log_end:
        chunk = header or os.pread(fd, min(BLOCK, log_end - pos), pos)
        header = None
        if not chunk:
            return None
        nl = chunk.find(b"\n")
        if nl >= 0:
            chunk = chunk[:nl + 1]
            done = True
        if hasher:
            hasher.update(chunk)
        end = 0
        for quote in re.finditer(b'"', chunk):
            i = quote.start()
            j = i
            while j and chunk[j - 1] == 92:
                j -= 1
            if quoted and (((i - j) % 2) ^ (not j and escaped)):
                continue
            if quoted:
                if not str_large:
                    if len(str_buf) + (i - end) <= BLOCK:
                        skeleton.append(34)
                        skeleton.extend(str_buf)
                        skeleton.extend(chunk[end:i])
                        skeleton.append(34)
                    else:
                        str_large = True
                if str_large:
                    idx = len(spans)
                    spans.append((str_start, pos + i))
                    skeleton.extend(f'"{marker}{idx}"'.encode())
                str_buf.clear()
                str_large = False
                quoted = False
            else:
                skeleton.extend(chunk[end:i])
                quoted = True
                str_start = pos + i + 1
                str_buf.clear()
                str_large = False
            end = i + 1
        if quoted:
            if not str_large:
                if len(str_buf) + (len(chunk) - end) <= BLOCK:
                    str_buf.extend(chunk[end:])
                else:
                    str_buf.clear()
                    str_large = True
            trailing = len(chunk) - len(chunk.rstrip(b"\\"))
            escaped = bool((trailing + (escaped if trailing == len(chunk) else 0)) % 2)
        else:
            skeleton.extend(chunk[end:])
            escaped = False
        if len(skeleton) > 2 * 1024 * 1024:
            return None
        pos += len(chunk)
        if done:
            break
    if not done or quoted:
        return None
    try:
        row = json.loads(skeleton)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict):
        return None
    return pos - offset, hasher and hasher.digest(), row, marker, spans


def _piece(value, marker, spans):
    if not isinstance(value, str) or not value:
        return None
    if value.startswith(marker):
        return "span", spans[int(value[len(marker):])]
    return "text", value.encode("utf-8", "replace")


def _peek_decoded(fd, piece, limit=64):
    kind, val = piece
    if kind == "text":
        return val[:limit].decode("utf-8", "ignore")
    start, end = val
    raw = os.pread(fd, min(limit, end - start), start)
    cut = _safe_json_cut(raw) if start + len(raw) < end else len(raw)
    raw = raw[:cut]
    if b"\\" in raw:
        try:
            return json.loads(b'"' + raw + b'"')
        except ValueError:
            return ""
    return raw.decode("utf-8", "ignore")


class LargeJsonBody:
    """Stream oversized JSONL command output or diff strings directly from disk."""
    def __init__(self, log_index, offset, length, digest, pieces, sep, diff, truncated):
        self.log_index = log_index
        self.version = (log_index, offset, length, digest, diff, truncated)
        self.pieces = pieces
        self.sep = sep
        self.diff = diff
        self.truncated = truncated
        self.source = None
        self.fd = None

    @classmethod
    def open(cls, feed, pos, is_edit):
        log_index, offset, part_index = pos
        log = feed._logs[log_index]
        if log.compressed:
            return None
        fd = log.file.fileno()
        if not _line_exceeds(fd, offset, log.end, _LARGE):
            return None
        scanned = _scan_json_line(fd, offset, log.end)
        if not scanned:
            return None
        length, digest, row, marker, spans = scanned
        pieces = []
        sep = b"\n"
        truncated = False
        if feed._claude:
            if (is_edit or row.get("type") != "user"
                    or row.get("sessionId", log.sid) != log.sid or row.get("isSidechain")
                    or row.get("isApiErrorMessage") or row.get("isVirtual")
                    or row.get("isCompactSummary") or row.get("isMeta")
                    or obj(row.get("origin")).get("kind") == "task-notification"):
                return None
            result = obj(row.get("toolUseResult"))
            if row.get("interruptedMessageId") or result.get("interrupted"):
                part_index -= 1
            blocks = array(obj(row.get("message")).get("content"))
            results = [b for b in blocks if obj(b).get("type") == "tool_result" and b.get("tool_use_id")]
            if not 0 <= part_index < len(results):
                return None
            part = results[part_index]
            raw = [result.get("stdout"), result.get("stderr")]
            if not any(isinstance(x, str) and x for x in raw):
                content = part.get("content")
                raw = ([content] if isinstance(content, str) else
                       [obj(c).get("text") for c in array(content) if obj(c).get("type") == "text"])
            pieces = [p for x in raw if (p := _piece(x, marker, spans))]
            truncated = prefix_only(result) or prefix_only(part)
        else:
            kind = row.get("type")
            payload = obj(row.get("payload"))
            subtype = payload.get("type")
            if kind == "event_msg" and subtype == "item_completed":
                item = obj(payload.get("item"))
                if not is_edit and item.get("type") == "CommandExecution":
                    first = item.get("aggregated_output") or item.get("output")
                    raw = [first] if isinstance(first, str) and first else [item.get("stdout"), item.get("stderr")]
                    pieces = [p for x in raw if (p := _piece(x, marker, spans))]
                    truncated = prefix_only(item)
                elif is_edit and item.get("type") == "FileChange":
                    sep = b""
                    for rec in obj(item.get("changes")).values():
                        d = obj(rec)
                        op = {"add": "create", "create": "create", "delete": "delete",
                              "update": "update", "move": "move"}.get(d.get("type"))
                        if op is None:
                            continue
                        if op in ("create", "delete") and d.get("content"):
                            return None
                        piece = _piece(d.get("unified_diff"), marker, spans)
                        if piece is None:
                            continue
                        if not _peek_decoded(fd, piece, 16).startswith(("--- ", "diff --git ")):
                            return None
                        pieces.append(piece)
            elif not is_edit and kind == "response_item" and subtype == "function_call_output":
                piece = _piece(payload.get("output"), marker, spans)
                if piece and piece[0] == "span":
                    if _peek_decoded(fd, piece, 64).lstrip().startswith("{"):
                        return None
                    pieces = [piece]
                    truncated = prefix_only(payload)
        if not pieces or not any(kind == "span" for kind, _ in pieces):
            return None
        return cls(log_index, offset, length, digest, pieces, sep, is_edit, truncated)

    def _raw(self):
        for i, (kind, val) in enumerate(self.pieces):
            if i and self.sep:
                yield self.sep
            if kind == "text":
                yield val
            else:
                yield from _json_string(self.fd, val[0], val[1])

    def window(self, feed, offset):
        self.fd = feed._logs[self.log_index].file.fileno()
        try:
            if not self.source or offset < self.start:
                self.source = _clean(self._raw())
                self.start, self.data = 0, b""
            while self.start + len(self.data) <= offset + BLOCK:
                chunk = next(self.source, None)
                if chunk is None:
                    break
                self.data += chunk
                consumed = min(len(self.data), offset - self.start)
                self.start += consumed
                self.data = self.data[consumed:]
            data = self.data[offset - self.start:offset - self.start + BLOCK + 1]
            tail = b""
            if not offset and not self.diff and not self.truncated and len(data) > BLOCK:
                for chunk in _clean(self._raw()):
                    tail = (tail + chunk)[-4097:]
            return data, tail
        except BaseException:
            self.source = None
            raise
        finally:
            self.fd = None
