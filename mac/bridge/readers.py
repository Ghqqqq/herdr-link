"""Thread-affine feed handles. Only bounded batches leave the reader thread."""
import asyncio
from collections import OrderedDict, namedtuple
from contextlib import closing
from copy import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

import feed
import engine
import herdr
from terminal import links
from wire import Reject, encode, require

# Leave space for the envelope and any nonce labels added after projection.
BUDGET = 512 * 1024
EngineSource = namedtuple("EngineSource", "offset turn command at")


def window(sizes=None):
    space = BUDGET
    count = 0

    def accept(item):
        nonlocal space, count
        size = len(encode(item)) + 96
        if sizes is not None:
            sizes[item["id"]] = size
        space -= size
        if space < 0 or count == 512:
            require(count, "too_long")
            return False
        count += 1
        return True

    return accept


def bounded(batch, sizes=None):
    accept = window(sizes)
    count = 0
    for item in reversed(batch.items):
        if not accept(item):
            break
        count += 1
    if count == len(batch.items):
        return batch
    tail = copy(batch)
    tail.items = batch.items[-count:]
    tail.has_more = True
    return tail


def roots():
    home = Path.home()

    def directories(key, *defaults):
        override = os.getenv("HERDR_LINK_" + key + "_ROOTS")
        if override:
            return [Path(x).expanduser() for x in override.split(os.pathsep) if x]
        return [Path(item).expanduser() for item in defaults]

    return feed.Roots(claude=directories("CLAUDE", os.getenv("CLAUDE_CONFIG_DIR") or home / ".claude"),
                      codex=directories("CODEX", os.getenv("CODEX_HOME") or home / ".codex"),
                      agy=directories("AGY", home / ".gemini/antigravity-cli", home / ".gemini/antigravity"),
                      home=home)


def source(p):
    return herdr.identity(p), p["project"]


def same_launch(original, current):
    # The agent can report its session id and project after the first
    # message. A previously known session must still match exactly.
    (pid, kind, ref, _), _ = original
    (new_pid, new_kind, new_ref, _), _ = current
    return pid == new_pid and kind == new_kind and (ref is None or ref == new_ref)


def digest(text):
    # Record writers may normalize newlines and strip trailing blanks.
    # Preserve interior indentation and the exact text sent to Herdr.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    normalized = "\n".join(line.rstrip() for line in lines).strip()
    return hashlib.sha256(normalized.encode()).digest()


def sent_nonces(tid, candidates):
    # The phone and the home pane each own a private ledger. A client id
    # alone proves nothing, even if it has the right length and alphabet.
    root = Path.home() / ".config/herdr"
    paths = {Path(os.getenv("HERDR_LINK_STATE") or root / "iphone-net"),
             Path(os.getenv("HERDR_DESK_STATE") or root / "desk-state").expanduser()}
    if "HERDR_LINK_HOME_PANE" in os.environ:
        paths.add(root / "iphone-net")
    found = set()
    for directory in paths:
        path = directory / "ledger.db"
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o077 or directory.is_symlink()):
                continue
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                query = ("SELECT nonce FROM actions WHERE target=? AND kind='send' "
                         "AND status IN ('reserved','delivered','unknown') AND nonce IN ("
                         + ",".join("?" for _ in candidates) + ")")
                found.update(key for key, in db.execute(query, (tid, *candidates)))
        except FileNotFoundError:
            continue
        except (OSError, sqlite3.Error):
            return None  # transient errors must not become negative evidence
    return found


def preview(item):
    text = herdr.display(item.get("text", ""))
    line = next((s for s in text.splitlines() if s.strip()), "")
    line = re.sub(r"^#{1,6} ", "", line)
    return re.sub(r"^(\*\*|__|`)(.+)\1$", r"\2", line)[:160]


class Reader:
    def __init__(self, p, pool):
        self.pool = pool
        self.lock = asyncio.Lock()
        self.source = source(p)
        self.handle = None
        self.card = {}
        self.seen = OrderedDict()
        self.verified = OrderedDict()
        self.users = OrderedDict()
        self.user_bytes = 0
        self.user_cursor = None
        self.revision = ""
        self.repaired = set()
        self.echoes = {}
        self.records = OrderedDict()
        self.blocks = OrderedDict()
        self.turn = "idle"
        self.gen = None
        self.empty_gen = None
        self.first_user = None
        self.due = 0
        self.urls = []
        self.recent = None
        self.sizes = {}

    def move(self, pool):
        # A handle (notably SQLite) must stay on its creating thread. Hand
        # over only the immutable view and cursor, then close in FIFO order.
        other = copy(self)
        other.pool = pool
        other.handle = None
        other.seen = self.seen.copy()
        other.lock = asyncio.Lock()
        self.run(self.close)
        return other

    def run(self, operation, *args):
        return asyncio.get_running_loop().run_in_executor(self.pool, operation, *args)

    def attach(self, p):
        if p["kind"] == "shell":
            raise feed.FeedUnavailable("unsupported")
        self.handle = feed.open_feed(p["kind"], p.get("agent_session"), p["project"], roots())

    def read(self, p, request):
        batch, snapshot = self.batch(p, request)
        sizes = {}
        if batch is not None:
            limited = bounded(batch, sizes)
            if limited is not batch and not snapshot:
                # Dropping the beginning of a delta would skip upserts.
                # Replace it with a complete tail at a valid cursor.
                sizes.clear()
                batch = self.handle.snapshot(40)
                limited = bounded(batch, sizes)
                snapshot = True
            while limited is not batch and isinstance(self.handle, getattr(feed, "Feed", ())):
                # The cursor must start at the first item actually sent.
                # Each retry strictly reduces the requested item count.
                sizes.clear()
                batch = self.handle.snapshot(len(limited.items))
                batch.reset = limited.reset
                limited = bounded(batch, sizes)
            batch = limited
        if p["kind"] == "agy" and hasattr(self.handle, "_title"):
            title = self.handle._title  # same SQLite snapshot as the items
        else:
            lookup = getattr(self.handle, "title", None)
            title = lookup() if lookup else None
        return batch, snapshot, title, self.summary(batch, snapshot), sizes

    def picture(self, request, previous=None, cached=None):
        require(self.handle and self.handle.gen == request["gen"], "gone")
        try:
            version = self.handle.picture_version()
            source = self.handle.picture_source(request["item"])
            known = previous or cached
            if known and known[0] == version and known[2] is source:
                return None, known
            data = self.handle.picture(request["item"], request["n"])
        except (LookupError, FileNotFoundError):
            raise Reject("gone") from None
        stamp = hashlib.sha256(data).digest()
        if previous:
            # An append is fine. A rewritten source during conversion is not.
            require(previous[1] == stamp, "gone")
        else:
            return data, (version, stamp, source)

    def page(self, before, limit):
        if isinstance(self.handle, getattr(feed, "Feed", ())):
            return self.handle.before(before, limit, accept=window())
        return bounded(self.handle.before(before, limit))

    def summary(self, batch, snapshot):
        card = dict(feed="ready") if snapshot else dict(self.card, feed="ready")
        card.pop("engine", None)
        card.pop("_engine_source", None)
        if observed := getattr(self.handle, "engine", None):
            card["engine"] = observed.copy()
            if getattr(self.handle, "_claude", False):
                from feed._shared import timestamp
                # The feed already located the newest evidence, even on a
                # backwards page. Read only its provenance on this same handle.
                offset = max(self.handle._engine_at.values())
                source = self.card.get("_engine_source")
                if not source or source.offset != offset or snapshot:
                    row = json.loads(self.handle._log.line(offset))
                    command = engine.record("claude", row) if row["type"] == "user" else None
                    turn = row.get("turnId")
                    if command and source and not (batch and batch.reset):
                        turn = source.turn  # a local command isn't a new assistant turn
                    source = EngineSource(offset, turn if isinstance(turn, str) else None, command, timestamp(row))
                card["_engine_source"] = source
        urls = [] if snapshot else self.urls
        first = self.first_user
        if batch:
            if batch.reset:
                first = None
            if snapshot and not batch.has_more:
                first = ""
            if batch.turn != "working":
                card.pop("activity", None)
            for item in batch.items:
                if item["kind"] == "user" and first == "":
                    text = herdr.display(item.get("text", "")).strip()
                    if text:
                        first = text.splitlines()[0][:96]
                if snapshot or (batch.gen, item["id"]) not in self.seen:
                    card["lastItem"] = item["id"]
                    if type(item.get("at")) is int:
                        card["lastAt"] = item["at"]
                if item["kind"] == "assistant":
                    card["preview"] = preview(item)
                if item.get("text") or item.get("sub"):
                    found = links(herdr.plain(item.get("text") or item.get("sub"))[-4096:])
                    if found:
                        urls = list(dict.fromkeys(found + urls))[:12]
                if item.get("state") == "running" and item.get("label") and batch.turn == "working":
                    card["activity"] = herdr.display(item["label"]).split("\n", 1)[0][:120]
        return card, urls, first

    def batch(self, p, request):
        fresh = not self.handle
        if fresh:
            self.attach(p)
            if self.recent and request and "gen" not in request:
                # Keep the original generation (including echo labels) when
                # a snapshot is requested just after a thread handover.
                if type(self.handle) is getattr(feed, "Feed", None):
                    self.handle.since(self.gen, self.recent["cursor"], snapshot=True)
                else:
                    self.handle.since(self.gen, self.recent["cursor"])
            if not request:
                if self.recent:
                    request = dict(gen=self.gen, cursor=self.recent["cursor"], limit=40)
                else:
                    return self.handle.snapshot(32), True
        if request:
            if "gen" in request:
                if not fresh:
                    self.handle.poll()
                delta = self.handle.since(request["gen"], request["cursor"])
                if delta is not None:
                    return delta, False
                if self.handle.gen == request["gen"]:
                    self.close()
                    self.attach(p)
            return self.handle.snapshot(request["limit"]), True
        batch = self.handle.poll()
        return batch, bool(batch and batch.reset)

    def close(self):
        if self.handle:
            try:
                self.handle.close()
            except Exception:
                pass
            self.handle = None
