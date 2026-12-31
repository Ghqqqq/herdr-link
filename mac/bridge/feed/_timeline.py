"""Reverse pages and forward deltas share the same per-item join rules.

Positions are (file, byte offset, part). The backward iterator retains the next
page boundary, not the pages read. The forward side retains a bounded set of
positions for calls which might receive an update.
"""
from collections import OrderedDict
from dataclasses import dataclass
import json
import re

from ._shared import Detail, obj, string


SEARCH = 1024 * 1024
CALLS = 1024
RECENT = 256


def _size(item):
    return len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))


def remember(cache, key, value, limit=CALLS):
    cache[key] = value
    cache.move_to_end(key)
    if len(cache) > limit:
        cache.popitem(last=False)


def _part(feed, pos, detail=False):
    event = feed._record(pos[:2], feed._logs[pos[0]].line(pos[1]), detail)
    if event and pos[2] < len(event.parts):
        return event.parts[pos[2]]


def _shell(feed, pos, part):
    if part.maybe_shell is None or not feed._workers.is_shell(part):
        return False
    # In reverse order a nameless completion can precede the first reference
    # to its agent. Look for its receipt before classifying it as a shell.
    if "worker" in part.data:
        agent = part.data["worker"]["id"]
        log = feed._logs[pos[0]]
        for off, raw in log.matching(pos[1], json.dumps(agent).encode(), max(0, pos[1] - SEARCH)):
            if b'"toolUseResult"' in raw:
                feed._record((pos[0], off), raw)
                if not feed._workers.is_shell(part):
                    return False
    return True


def _called(feed, pos, name):
    """The full call before a start record. Of several calls in one message, Claude records
    all first and then starts one after the other."""
    log = feed._logs[pos[0]]
    needle = json.dumps(name, ensure_ascii=False).encode("utf-8", "replace")
    for n, (off, raw) in enumerate(log.backwards(pos[1])):
        if n >= CALLS:
            break
        if raw is None:
            if b'"assistant"' not in log.read(off, min(off + 2048, pos[1])):
                continue
            raw = log.line(off)
        if needle not in raw or b'"tool_use"' not in raw:
            continue
        event = feed._record((pos[0], off), raw)
        for n, part in enumerate(event.parts if event and not event.provisional else ()):
            if part.key == name and not part.result:
                return pos[0], off, n


@dataclass(slots=True)
class Origin:
    pos: tuple
    turn: str
    patches: tuple = ()
    settled: str = ""
    background: bool = False
    provisional: bool = False


def _picture_matches(log, end, needle):
    # A single screenshot between two concurrent calls can exceed SEARCH.
    # Count records instead of bytes, and skip spanning output bodies.
    for n, (off, line) in enumerate(log.backwards(end)):
        if n >= CALLS:
            return
        head = line if line is not None else log.read(off, min(off + 2048, end))
        if b'"task_started"' in head:
            return
        if needle in head and any(tag in head for tag in (
                b'"function_call"', b'"local_shell_call"', b'"item_started"', b'"item_completed"')):
            yield off, line if line is not None else log.line(off)


def _local_before(feed, pos, wrapper):
    # Equal captions (including empty ones) can alternate item, wrapper,
    # item, wrapper or the reverse. Pair from the start of that run.
    log = feed._logs[pos[0]]
    local = False
    for n, (off, line) in enumerate(log.backwards(pos[1])):
        if n == CALLS or pos[1] - off > 48 * SEARCH:
            break
        if line is None:
            line = log.line(off)
        if b'"local_image"' not in line and b'"response_item"' not in line:
            if any(tag in line for tag in (b'"item_completed"', b'"task_started"', b'"task_complete"')):
                break
            continue
        event = feed._record((pos[0], off), line)
        if not event or not event.parts:
            break
        part = event.parts[0]
        if (part.data.get("kind") != "user" or part.data["text"] != wrapper.data["text"]
                or not (part.fallback and part.pictures if local else part.companion)):
            break
        local = not local
    return local


def _companion(feed, pos, part):
    # Codex can put the input before the authoritative item. Restrict this
    # look-behind to the neighbouring message, never crossing a turn.
    log = feed._logs[pos[0]]
    for n, (off, line) in enumerate(log.backwards(pos[1])):
        if n == 12 or pos[1] - off > 48 * SEARCH:
            break
        if line is None:
            line = log.line(off)
        if b'"response_item"' in line:
            if part.data["kind"] == "tool" and json.dumps(part.key).encode() not in line:
                return
            event = feed._record((pos[0], off), line)
            if not event or not event.parts:
                continue
            candidate = event.parts[0]
            if not candidate.fallback:
                return
            if part.data["kind"] == "user":
                if (candidate.data.get("kind") != "user" or candidate.data["text"] != part.data["text"]
                        or _local_before(feed, (pos[0], off), candidate)):
                    return
            elif not candidate.result or candidate.key != part.key:
                return
            if candidate.pictures:
                return candidate
            return
        if any(tag in line for tag in (b'"item_completed"', b'"task_started"', b'"task_complete"')):
            break


class Row:
    __slots__ = ("origin", "key", "data", "detail", "command", "pictures")

    def __init__(self, feed, pos, part, turn):
        self.origin = Origin(pos, turn, background=part.background)
        self.key = ("" if feed._claude else turn, part.key) if part.key else None
        self.data = part.data.copy()
        if part.result and part.pictures and not feed._claude:
            # Some custom tools have no corresponding visible call item.
            self.data.update(kind="tool", tool="other", label="调用工具", id=part.key)
        if not feed._claude and self.data["kind"] != "worker":
            prefix = turn or feed._logs[pos[0]].sid
            self.data["id"] = f"{prefix}:{self.data['id']}"
        if turn:
            self.data["turn"] = turn
        if feed._claude and self.data["kind"] == "worker":
            feed._workers.resolve(self.data, part.key)
        self.detail = pos if self.data.get("more") else None
        self.command = pos if self.data.get("command") == "" else None
        self._answers(part.answers)
        self.pictures = None
        self._pictures(part)
        if part.companion and not part.pictures and (other := _companion(feed, pos, part)):
            self._pictures(other)

    def _pictures(self, part):
        if part.pictures and self.data["kind"] in ("user", "tool"):
            self.pictures = part.source, part.pictures
            self.data["pictures"] = [picture.size for picture in part.pictures]

    def _answers(self, answers):
        if answers and self.data.get("questions"):
            self.data["questions"] = [dict(q, answer=answers[q["title"]])
                                      if q["title"] in answers else q for q in self.data["questions"]]

    def patch(self, feed, pos, part):
        self._pictures(part)
        if part.pictures and part.fallback and self.data["kind"] == "user":
            # The authoritative message supplies the text, time and id.
            self.origin.patches = (*self.origin.patches[-3:], pos)
            return
        if part.maybe_shell is not None and feed._workers.is_shell(part):
            if self.data.get("tool") == "run" and "state" in part.data:
                self.data["state"] = part.data["state"]
        else:
            data = part.data.copy()
            if part.pictures and part.fallback and self.data.get("state") != "running":
                data.pop("state", None)
            if (part.result and not part.target and self.data.get("tool") != "run"
                    and data.get("kind") != "edit"):
                data.pop("more", None)
            data.pop("id", None)
            if "at" in self.data:
                data.pop("at", None)
            if feed._claude and data.get("kind") == "worker":
                feed._workers.resolve(data, part.key)
            if "text" in data:
                self.data.pop("clipped", None)
            if "sub" in data:
                self.data.pop("command", None)
                self.command = pos if data.get("command") == "" else None
            self.data.update(data)
            self._answers(part.answers)
            if data.get("more"):
                self.detail = pos
        # A start can be followed by the full call, receipt and background completion.
        self.origin.patches = (*self.origin.patches[-3:], pos)
        self.origin.settled = ""
        self.origin.background |= part.background
        self.origin.provisional = False

    @classmethod
    def read(cls, feed, origin):
        part = _part(feed, origin.pos)
        if not part:
            return None
        row = cls(feed, origin.pos, part, origin.turn)
        for pos in origin.patches:
            patch = _part(feed, pos)
            if patch:
                row.patch(feed, pos, patch)
        if origin.settled:
            row.settle(origin.settled)
        return row

    def settle(self, state):
        if (not self.origin.background and self.data.get("state") == "running"
                and (state == "cancelled" or self.data.get("tool") == "run")):
            self.data["state"] = self.origin.settled = state
            return True
        return False


class Starts:
    """Look behind completed calls for optional earlier start records.

    Search one shared interval per group of calls. Ordinary Codex completions
    have no item_started, and must not cause a scan per command.
    """
    def __init__(self, initial=None):
        self.index = self.low = self.high = -1
        self.initial = initial
        self.found = {}

    def get(self, feed, pos, key):
        index, offset = pos[:2]
        log = feed._logs[index]
        if index != self.index or not self.low <= offset <= self.high:
            self.index, self.low, self.high = index, 0, offset
            # Include the small tail after the last call so the first live
            # append can reuse the snapshot's index of earlier starts.
            if self.initial and index == self.initial[0] and 0 < self.initial[1] - offset <= 65536:
                self.high = self.initial[1]
            self.found.clear()
            marker = re.compile(b'"call-started"' if feed._claude else b'"item_started"')
            # Count records across spanning results. Only starts need their
            # entire line. Refresh halfway through the indexed interval.
            scanned = 0
            for n, (off, line) in enumerate(log.backwards(self.high)):
                if not self.low and (n >= CALLS or scanned >= SEARCH):
                    self.low = off
                if n >= 2 * CALLS or scanned >= 2 * SEARCH:
                    break
                head = line if line is not None else log.read(off, min(off + 2048, self.high))
                scanned += len(head)
                if not marker.search(head):
                    continue
                try:
                    row = obj(json.loads(line if line is not None else log.line(off)))
                except (ValueError, RecursionError):
                    continue
                if feed._claude:
                    if (row.get("type") != "call-started" or row.get("sessionId", log.sid) != log.sid
                            or row.get("isSidechain")):
                        continue
                    k = ("", string(row.get("toolUseId")))
                else:
                    payload = obj(row.get("payload"))
                    if row.get("type") != "event_msg" or payload.get("type") != "item_started":
                        continue
                    k = (string(payload.get("turn_id")), string(obj(payload.get("item")).get("id")))
                if k[1]:
                    self.found[k] = off
                if len(self.found) >= CALLS:
                    break
        start = self.found.get(key)
        if start is None or start >= offset:
            return None
        # Some empty FileChange and message starts produce no item at all.
        # They cannot own the position of a later visible completion.
        part = _part(feed, (index, start, 0))
        if not part or part.key != key[1]:
            return None
        if feed._claude:
            # A provisional start from an abandoned turn must not move a later
            # dispatch ahead of intervening messages from the person.
            for off, raw in log.matching(offset, b'"user"', start):
                event = feed._record((index, off), raw)
                if event and any(p.data.get("kind") == "user" for p in event.parts):
                    return None
        return Origin((index, start, 0), key[0])


def _older(feed, pos):
    for i in range(pos[0], -1, -1):
        log = feed._logs[i]
        for off, line in log.backwards(pos[1] if i == pos[0] else log.end):
            yield (i, off), line


def _turn_info(feed, pos, turn="", check_authority=False):
    """Establish the left edge of a fallback run before publishing any of it."""
    bound = (0, 0)
    authoritative = False
    for older, line in _older(feed, pos):
        if line is None:
            line = feed._logs[older[0]].line(older[1])
        if b'"turn_id"' not in line and b'"item_completed"' not in line and b'"item_started"' not in line:
            continue
        event = feed._record(older, line)
        if event is None:
            continue
        if turn and event.turn and event.turn != turn:
            bound = older
            break
        turn = turn or event.turn
        authoritative |= event.authoritative
        if turn and (not check_authority or authoritative or b'"task_started"' in line):
            bound = older
            break
    return turn, bound, authoritative, check_authority


class Timeline:
    def __init__(self, feed, end):
        self.end = (len(feed._logs) - 1, end)
        self.initial = self.end
        self.floor = (*self.end, 0)
        self.state = ""
        self.tip = self.turn = ""
        self.authoritative = self.fallback = False
        self.calls = OrderedDict()
        self.running = OrderedDict()
        self.provisional = OrderedDict()
        self.details = OrderedDict()
        self.pictures = {}
        self.user = None
        self.begin = None
        self.jobs = OrderedDict()
        self.starts = Starts(self.initial)
        self.anchor = None
        self.pages = None
        self.peek = None
        self.oldest = self.end

    def keep(self, row, historical=False):
        if row.pictures:
            self.pictures[row.data["id"]] = row.pictures
        if row.data["kind"] == "user" and (not self.user or row.origin.pos >= self.user.pos):
            self.user = row.origin
        if row.key and (not historical or row.key not in self.calls):
            remember(self.calls, row.key, row.origin)
            if row.origin.provisional:
                remember(self.provisional, row.key, True)
            else:
                self.provisional.pop(row.key, None)
            if row.data.get("state") == "running":
                remember(self.running, row.key, row.origin)
            else:
                self.running.pop(row.key, None)
        if row.detail:
            remember(self.details, row.data["id"], (row.detail, row.data["kind"] == "edit"), RECENT)
        if row.command:
            remember(self.details, "@command/" + row.data["id"], (row.command, False), RECENT)
        if row.data.get("kind") == "worker" and not row.key:
            remember(self.jobs, row.data["id"], True)

    def backwards(self, feed, seed=False):
        """Reverse projection holds offsets of results until the call is reached."""
        want = settlement = None
        live = True
        pending, jobs, called = OrderedDict(), OrderedDict(), OrderedDict()
        media, paired, generated = OrderedDict(), OrderedDict(), OrderedDict()
        seen = OrderedDict()
        paste = None
        starts = self.starts if seed else Starts()
        turn = ""
        authority = checked = False
        context = None
        latest_turn = False
        boundary = self.end
        for pos, line in _older(feed, self.end):
            self.oldest = pos
            if line is None:
                # The previous offset is the exact end of a spanning row.
                log = feed._logs[pos[0]]
                end = boundary[1] if pos[0] == boundary[0] else log.end
                line = log.row(pos[1], end)
            boundary = pos
            event = feed._record(pos, line)
            line = None
            if not event:
                continue
            if feed._claude:
                if event.uid:
                    if want is not None and want != event.uid:
                        continue
                    want = None if any(p.result for p in event.parts) else event.parent
                    if seed and not self.tip:
                        self.tip = event.uid
                turn = event.turn
            else:
                fallback = bool(event.parts and event.parts[0].fallback)
                current = event.turn
                if not current:
                    if context is None or pos <= context[1]:
                        context = _turn_info(feed, pos, check_authority=fallback)
                    current = context[0]
                    # A trimmed rollout may start with the call wrapper
                    # before the first turn id, on the item it wraps.
                    if not current and authority and fallback and event.parts[0].key:
                        continue
                if current != turn or not latest_turn:
                    turn, authority, checked = current, False, False
                if not latest_turn:
                    if seed:
                        self.turn = turn
                    latest_turn = True
                authority |= event.authoritative
                if fallback and not authority and not checked:
                    if not event.turn and context and context[3]:
                        authority = context[2]
                    else:
                        authority = _turn_info(feed, pos, turn, True)[2]
                    checked = True
                if seed and turn == self.turn:
                    self.authoritative |= authority
                    self.fallback |= fallback and not authority and not (
                        event.parts[0].data.get("kind") == "user" and not event.parts[0].data["text"])
                if fallback and authority:
                    wrapper = event.parts[0]
                    if not wrapper.pictures or pos in paired:
                        continue
                    if not wrapper.result:
                        if _local_before(feed, pos, wrapper):
                            paste = (turn, wrapper)
                            continue
                        if wrapper.data.get("text"):
                            continue  # wait for the matching local image
            if seed and not self.state and event.state:
                self.state = "final" if event.final else event.state
            if event.begins:
                settlement = None
                if seed and self.begin is None:
                    self.begin = pos
            if event.interrupt or event.finished:
                settlement = (turn, "cancelled" if event.interrupt else "failed")
            if event.state == "idle" or (not event.steer and any(
                    p.data.get("kind") == "user" for p in event.parts)):
                live = False
            for i in reversed(range(len(event.parts))):
                part = event.parts[i]
                loc = (*pos, i)
                if part.target:
                    remember(pending, part.target[0], (loc,))
                    continue
                shell = _shell(feed, pos, part)
                name = part.maybe_shell if shell else part.key
                key = ("" if feed._claude else turn, name)
                result = part.result
                if part.pictures and not feed._claude:
                    if result:
                        # Attach even when ordinary wrapper text is suppressed.
                        result = bool(self._find(feed, pos, key, picture=True, canonical=authority))
                    elif part.data.get("kind") == "tool" and name:
                        if key in generated:
                            continue
                        remember(generated, key, True)
                if result or shell or (name and not event.provisional and starts.get(feed, pos, key)):
                    if name:
                        # We encounter the newest patches first.
                        remember(pending, key, (*pending.get(key, ()), loc)[:4])
                        if (part.pictures or part.data.get("tool") == "run"
                                or (feed._claude and part.result and not part.body
                                    and not part.answers and "kind" not in part.data)):
                            # No body or image bytes. Avoid parsing a multi-MB result twice.
                            remember(media, loc, part)
                        if not part.result and not shell:
                            remember(called, key, True)
                    continue
                if feed._claude and event.provisional and (not live and key not in pending or
                                                           key not in called and _called(feed, pos, name)):
                    continue
                if not name and part.data.get("kind") == "worker":
                    if part.data["id"] in jobs:
                        continue
                    remember(jobs, part.data["id"], True)
                    if not feed._claude:
                        key = loc  # a later native FINAL_ANSWER points here
                row = Row(feed, loc, part, turn)
                row.origin.provisional = feed._claude and event.provisional
                for patch_pos in reversed(pending.pop(key, ())):
                    patch = media.pop(patch_pos, None) or _part(feed, patch_pos)
                    if patch:
                        row.patch(feed, patch_pos, patch)
                if row.data["kind"] == "user" and paste:
                    if turn == paste[0] and not part.pictures:
                        row.patch(feed, (*paste[1].source[:2], 0), paste[1])
                    paste = None
                if row.pictures and row.pictures[0][:2] < pos:
                    remember(paired, row.pictures[0][:2], True)
                if settlement and (not turn or not settlement[0] or turn == settlement[0]):
                    row.settle(settlement[1])
                # A growing answer or a completion without a start can be
                # recorded repeatedly. Count and cache only its newest row.
                if row.data["id"] in seen:
                    continue
                remember(seen, row.data["id"], True)
                yield row

    def restore(self, feed, floor):
        # A page cursor can reach much further back than the initial
        # snapshot. A floor without its call origins loses late results.
        self.pages = self.backwards(feed, True)
        for _ in range(CALLS):
            row = next(self.pages, None)
            if not row or row.origin.pos < floor:
                self.peek = row
                return floor == (*self.end, 0)
            self.keep(row)
            self.anchor = row.data["id"]
            self.floor = row.origin.pos
            if self.floor == floor:
                return True
        return False

    def page(self, feed, limit, before=None, *, accept=None):
        seed = before is None
        if seed or not self.pages or self.anchor != before:
            self.pages = self.backwards(feed, seed)
            self.peek = None
            if before is not None:
                for row in self.pages:
                    if row.data["id"] == before:
                        break
        items = []
        while len(items) < limit:
            row = self.peek or next(self.pages, None)
            self.peek = None
            if not row:
                break
            if accept and not accept(row.data):
                self.peek = row
                break
            self.keep(row, historical=not seed)
            items.append(row.data)
            self.anchor = row.data["id"]
            self.floor = min(self.floor, row.origin.pos)
        if self.peek is None:
            self.peek = next(self.pages, None)
        items.reverse()
        return items, self.peek is not None

    def close(self):
        # Break the owner -> generator -> owner cycle immediately on reopen.
        if self.pages is not None:
            self.pages.close()
            self.pages = None

    def detail_pos(self, feed, item_id):
        key = item_id.removeprefix("@command/")
        command = key != item_id
        info = self.details.get(item_id)
        if info is None:
            for row in self.backwards(feed):
                if row.data["id"] == key:
                    info = (row.command if command else row.detail), row.data["kind"] == "edit"
                    if info[0]:
                        remember(self.details, item_id, info, RECENT)
                    break
        if info and info[0]:
            return info[0], info[1], command
        return None

    def detail(self, feed, item_id, *, page=False):
        found = self.detail_pos(feed, item_id)
        if found:
            pos, is_edit, command = found
            part = _part(feed, pos, detail=True)
            if part:
                if command:
                    return Detail(part.data.get("command", ""), False, False)
                return Detail(part.body, is_edit, part.truncated)
        if page:
            raise LookupError
        return Detail("", False, False)

    def _has_picture(self, feed):
        # Then the next one without words is a message of its own.
        row = self.user and Row.read(feed, self.user)
        return bool(row and row.pictures)

    def _find(self, feed, pos, key, *, picture=False, canonical=False):
        """A late result can predate the snapshot or the bounded call cache."""
        needle = json.dumps(key[1], ensure_ascii=False).encode("utf-8", "replace")
        left = SEARCH
        candidates = 0
        for i in range(pos[0], -1, -1):
            log = feed._logs[i]
            end = pos[1] if i == pos[0] else log.end
            matches = (_picture_matches(log, end, needle) if picture else
                       log.matching(end, needle, max(0, end - left)))
            for off, raw in matches:
                if not picture and not any(k in raw for k in (b'"tool_use"', b'"call-started"', b'"function_call"',
                                                               b'"local_shell_call"', b'"item_started"')):
                    continue
                candidates += 1
                if candidates > 64:
                    return None
                event = feed._record((i, off), raw)
                if event is None or (canonical and not event.authoritative):
                    continue
                turn = event.turn
                if not feed._claude:
                    turn = turn or _turn_info(feed, (i, off))[0]
                    if turn != key[0]:
                        continue
                for n, part in enumerate(event.parts):
                    if part.key == key[1] and not part.result:
                        if feed._claude and event.provisional and (full := _called(feed, (i, off), key[1])):
                            return Origin(full, turn)
                        origin = Origin((i, off, n), turn)
                        if feed._claude and not event.provisional:
                            start = Starts().get(feed, (i, off), key)
                            if start:
                                start.patches = (origin.pos,)
                                return start
                        return origin
            left -= end
            if left <= 0:
                break

    def append(self, feed, events):
        """Project only the appended parts. None signals a non-append change."""
        changes = {}
        size = 0
        for event in events:
            if feed._claude:
                if event.uid:
                    if (self.tip and event.parent is not None and event.parent != self.tip
                            and not any(p.result for p in event.parts)):
                        return None
                    self.tip = event.uid
                turn = event.turn
            else:
                if event.turn and event.turn != self.turn:
                    if not self.turn and self.fallback and event.authoritative:
                        return None  # replace initial unkeyed wrappers
                    self.turn = event.turn
                    self.authoritative = self.fallback = False
                turn = self.turn
                if event.authoritative:
                    if self.fallback:
                        return None
                    self.authoritative = True
                if event.parts and event.parts[0].fallback:
                    if self.authoritative:
                        if not event.parts[0].pictures:
                            continue
                        event.state = ""
                    elif event.parts[0].data.get("kind") != "user" or event.parts[0].data["text"]:
                        self.fallback = True
            if event.state:
                self.state = "final" if event.final else event.state
            if event.begins:
                self.begin = event.pos
            for i, part in enumerate(event.parts):
                loc = (*event.pos, i)
                shell = _shell(feed, event.pos, part)
                name = part.maybe_shell if shell else part.key
                key = ("" if feed._claude else turn, name)
                if part.fallback and self.authoritative and part.data.get("kind") == "user":
                    if not _local_before(feed, event.pos, part) or self._has_picture(feed):
                        if part.data["text"]:
                            continue  # a wrapper can precede the next prompt
                        origin = None
                    elif not self.user or self.user.turn != turn:
                        continue
                    else:
                        origin = self.user
                elif part.target:
                    origin = Origin(*part.target)
                else:
                    origin = (self.running.get(key) or self.calls.get(key)) if name else None
                if not origin and (part.result or shell):
                    if not name:
                        continue
                    origin = self._find(feed, event.pos, key, picture=bool(part.pictures and not feed._claude),
                                        canonical=part.fallback and self.authoritative)
                    if not origin and not (part.pictures and part.fallback):
                        # Its call may still be waiting on the next page.
                        self.pages = self.peek = None
                        feed.dropped_results += 1
                        continue
                elif not origin and name and not event.provisional and (self.peek or self.oldest != (0, 0)):
                    # Only the part of the file predating this live subscription
                    # is unindexed. New starts enter the call cache immediately.
                    origin = self.starts.get(feed, self.initial, key)
                elif (feed._claude and event.provisional and not origin
                      and (self.begin is None or self.begin < self.floor[:2])):
                    if full := _called(feed, event.pos, name):
                        origin = Origin(full, turn)
                if origin:
                    row = Row.read(feed, origin)
                    if not row:
                        return None
                    # A delayed dispatch can lack the full call's description.
                    if not (feed._claude and event.provisional and not origin.provisional):
                        row.patch(feed, loc, part)
                else:
                    if not name and part.data.get("kind") == "worker" and part.data["id"] in self.jobs:
                        continue
                    row = Row(feed, loc, part, turn)
                    row.origin.provisional = feed._claude and event.provisional
                    if (row.data["kind"] == "user" and self.user and row.pictures
                            and (*row.pictures[0][:2], 0) in self.user.patches):
                        row.pictures = None
                        row.data.pop("pictures")
                    if (row.data["kind"] == "user" and self.user and row.pictures
                            and row.pictures[0][:2] == self.user.pos[:2]):
                        # The wrapper came first. Replace it in this batch, or
                        # reset if its temporary ordinal was already sent.
                        old = next((k for k, r in changes.items() if r.origin is self.user), None)
                        if old is None:
                            return None
                        size -= _size(changes.pop(old).data)
                self.keep(row)
                if row.origin.pos >= self.floor:
                    # No delta larger than the wire budget can be delivered.
                    # Stop replay early and reset to a bounded snapshot.
                    previous = changes.get(row.data["id"])
                    if previous:
                        size -= _size(previous.data)
                    size += _size(row.data)
                    if size > 2 * 1024 * 1024:
                        return None
                    changes[row.data["id"]] = row
                else:
                    # A later page must join this patch before exposing the call.
                    self.pages = self.peek = None
            if self.provisional and (event.state == "idle" or not event.steer and any(
                    p.data.get("kind") == "user" for p in event.parts)):
                return None  # an abandoned provisional start is no longer visible
            if event.interrupt or event.finished:
                if self.begin is None or self.begin < self.floor[:2]:
                    self.pages = self.peek = None  # an unseen call may have ended
                for origin in list(self.running.values()):
                    if (origin.background or (self.begin and origin.pos[:2] < self.begin)
                            or (turn and origin.turn and origin.turn != turn)):
                        continue
                    if origin.pos >= self.floor:
                        row = Row.read(feed, origin)
                        if row and row.settle("cancelled" if event.interrupt else "failed"):
                            self.keep(row)
                            changes[row.data["id"]] = row
        return [row.data for row in sorted(changes.values(), key=lambda r: r.origin.pos)]

