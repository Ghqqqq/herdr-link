"""Read only rooms chaired by this session. Never acknowledge a forum cursor."""
from collections import deque
from contextlib import ExitStack
import os
import re

from crew import _Cache, _Files, _MB, _decode, _ms, _number
from crew_agy import _owned
from crew_live_events import clean, fields
from feed._shared import array, obj, string


def _metadata(data, ident, host, sid):
    if host == "claude":
        if data.get("sessionId") != sid:
            return
    elif data.get("host", host) != host or not _owned(data, sid):
        return
    state = data.get("status")
    if (data.get("roomId") != ident or state not in ("open", "paused", "closed")
            or not isinstance(data.get("members"), list) or len(data["members"]) > 6):
        return
    seats = []
    for member in map(obj, data["members"]):
        name = clean(member.get("name"), 100)
        if not name:
            return
        backend = string(member.get("backend"))
        seats.append(fields(name=name, backend="gemini" if backend == "antigravity" else clean(backend, 60),
                            state=clean(member.get("state") or member.get("status"), 60)))
    count = _number(data.get("nextSeq"))
    return fields(id=ident, goal=clean(data.get("goal"), 10000), state=state, seats=seats,
                  startedAt=_ms(data.get("createdAt")) or None, posts=count-1 if count else None,
                  decision=clean(data.get("decision"), 4000))


def _post(p):
    author = obj(p.get("author"))
    name = clean(author.get("name"), 100)
    seq, at = _number(p.get("seq")), _ms(p.get("at"))
    kind, text = p.get("kind"), clean(p.get("body"), 4000)
    if (not name or author.get("kind") not in ("chair", "member") or not seq or not at or not text
            or kind not in ("idea", "finding", "question", "request", "intent", "candidate", "decision",
                            "proposal", "objection", "support", "answer", "evidence")):
        return
    post = fields(number=seq, name=name, at=at, kind=kind, text=text,
                  parent=_number(p.get("replyTo")), thread=_number(p.get("thread")),
                  title=clean(p.get("title"), 160), label=clean(p.get("label"), 100))
    for field, count, size in (("mentions", 8, 100), ("refs", 16, 512)):
        if values := [t for x in array(p.get(field))[:count] if (t := clean(x, size))]:
            post[field] = values
    return post


class _Posts:
    def __init__(self):
        self.stamp, self.offset, self.count = None, 0, 0
        self.posts, self.decision = deque(maxlen=256), None
        self.skipping = False

    def read(self, files, path):
        stamp = files.stamp(path)
        if stamp == self.stamp:
            return
        if self.stamp and (not stamp or self.stamp[0] != stamp[0] or stamp[1] <= self.stamp[1]):
            self.__init__()
        if not stamp:
            return
        with files.open(path, 256 * _MB) as stream:
            stream.seek(self.offset)
            limit = 128 * 1024
            while line := stream.readline(limit):
                if not line.endswith(b"\n"):
                    if len(line) == limit:
                        # Remember the boundary even across polls. Never
                        # decode a suffix of an oversized post as a new one.
                        self.skipping = True
                        self.offset = stream.tell()
                        continue
                    break
                self.offset = stream.tell()
                if self.skipping:
                    self.skipping = False
                    continue
                p = _decode(line)
                post = _post(p)
                if not post or post["number"] <= self.count:
                    continue
                self.count = post["number"]
                self.posts.append(post)
                if post["kind"] == "decision" and p["author"]["kind"] == "chair":
                    self.decision = post["text"]
        self.stamp = stamp


class Rooms:
    def __init__(self, root, host, sid):
        self.root, self.host, self.sid = root, host, sid
        self.cache, self.logs = _Cache(), {}

    def poll(self):
        base = self.root / "roundtables"
        with ExitStack() as stack:
            files = _Files(self.root, stack, self.cache)
            def names(p):
                return sorted(x for x in os.listdir(files._dir(p)) if re.fullmatch(r"rt-[a-z0-9-]{1,125}", x))
            rooms = {}
            ids = files.read(base, names, True) or ()
            if ids:
                try:
                    files._dir(base)  # also share the parent on a cached listing
                except OSError:
                    return {}
            for ident in ids:
                folder = base / ident
                with files.scoped() as branch:
                    def read(p):
                        return _metadata(branch.json(p, 4 * _MB), folder.name, self.host, self.sid)
                    room = branch.read(folder / "room.json", read)
                    if not room:
                        continue
                    if ident not in self.logs:
                        self.logs[ident] = _Posts()
                    log = self.logs[ident]
                    try:
                        log.read(branch, folder / "events.jsonl")
                    except OSError:
                        continue
                    rooms[ident] = room | fields(posts=log.count if log.count or log.stamp else None,
                                                 decision=log.decision)
            for ident in self.logs.keys() - rooms.keys():
                del self.logs[ident]
            for path in self.cache.entries.keys() - files.used:
                del self.cache.entries[path]
            return rooms
