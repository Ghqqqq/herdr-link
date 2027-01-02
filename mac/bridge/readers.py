"""Thread-affine feed handles. Only bounded batches leave the reader thread."""
import asyncio
from collections import OrderedDict, namedtuple
from concurrent.futures import Future
from contextlib import closing
from copy import copy
import hashlib
import json
import os
from pathlib import Path
from queue import Queue, ShutDown
import re
import sqlite3
import stat
import threading
import time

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


_DRAFT = re.compile(r"\s*:::writing(?:\{(.*)\})?\s*")
_NAMED = re.compile(r"""(?:^|\s)(?:title|subject)\s*=\s*(["'])((?:\\.|(?!\1)[^\\])+)\1""")


def opening(text):
    """The first line that says something. ChatGPT's desktop app has its assistants write a line of its own
    above a text for somebody else, `:::writing{variant="email" subject="…"}`. That one stands for its title."""
    for line in text.splitlines():
        if draft := _DRAFT.fullmatch(line):
            name = _NAMED.search(draft[1] or "")
            line = re.sub(r"\\(.)", r"\1", name[2]) if name else ""
        if line.strip():
            return line
    return ""


def preview(item):
    line = opening(herdr.display(item.get("text", "")))
    line = re.sub(r"^#{1,6} ", "", line)
    return re.sub(r"^(\*\*|__|`)(.+)\1$", r"\2", line)[:160]


def failure(error):
    # Not with the module: the bridge also starts where the readers of records are replaced.
    from feed._shared import failure_reason
    return "limit" if failure_reason(error) == "limit" else "failed"


def background_calls(handle, batch):
    """Require a receipt or an executing step. A proposed call can remain unanswered."""
    result = set()
    if hasattr(handle, "_db"):
        if batch.turn == "working":
            return result
        # A planner step and the command it requests share the same item id.
        pending = {}
        for idx in handle._indices[-128:]:
            step = handle._steps[idx]
            if step.active and step.calls:
                for key, name in step.calls.items():
                    if name == "run_command" and handle._items.get(key, {}).get("state") == "running":
                        pending[idx] = key
        if not pending:
            return result
        try:
            rows = handle._db.execute("select idx from steps where idx>=? and step_type=132 and status=2 limit 128",
                                      (min(pending),))
            result = {pending[idx] for idx, in rows if idx in pending}
            return result if handle._version_now() == handle._version else set()
        except (sqlite3.Error, feed.FeedUnavailable):
            return set()
    if not getattr(handle, "_timeline", None):
        return result

    def line(pos):
        log = handle._logs[pos[0]]
        return json.loads(log.read(pos[1], min(pos[1]+65536, log.end)).split(b"\n", 1)[0])

    for (turn, key), origin in handle._timeline.running.items():
        if handle._claude and not origin.patches:
            continue
        try:
            row = line(origin.patches[-1] if origin.patches else origin.pos)
            if not handle._claude:
                payload = row.get("payload", {})
                if (payload.get("type") == "item_completed" and payload["item"]["type"] == "CommandExecution"
                        and payload["item"].get("status", "").lower() in ("running", "in_progress", "inprogress")):
                    result.add(f"{turn or handle._logs[origin.pos[0]].sid}:{key}")
                continue
            if not row.get("toolUseResult", {}).get("backgroundTaskId"):
                continue
            call = line(origin.pos)
            blocks = [call] if call["type"] == "call-started" else call["message"]["content"]
            for index, block in enumerate(blocks):
                if block.get("id", block.get("toolUseId")) == key and block.get("name") not in (
                        "Agent", "Task", "SendMessage"):
                    result.add(f"{call.get('uuid') or key}:{index}")
                    break
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError, feed.FeedUnavailable):
            continue
    return result


def step_line(steps):
    """“2/4 生成批次” of a step list that is being worked on."""
    now = next((n for n, step in enumerate(steps or [], 1) if step["state"] == "running"), None)
    return f"{now}/{len(steps)} {herdr.display(steps[now-1]['title'])}"[:120] if now else None


def _serve(jobs):
    while True:
        try:
            future, operation, args = jobs.get()
        except ShutDown:
            return
        if future.set_running_or_notify_cancel():
            try:
                future.set_result(operation(*args))
            except BaseException as exc:
                future.set_exception(exc)
        del future, operation, args  # release the last batch while waiting


class Reader:
    def __init__(self, p, pool=None):
        # Each followed conversation keeps its handle and unfinished proof on
        # one thread. A different conversation cannot queue ahead of its page.
        self.pool = pool
        self.jobs = None
        self.lock = asyncio.Lock()
        self.source = source(p)
        self.handle = None
        self.changes = None, None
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
        self.scan_after = 0
        self.urls = []
        self.recent = None
        self.sizes = {}
        self.active = {}
        self.background = set()
        self.output = ""
        self.steps = []

    def update(self, p, request, foreground):
        thread = threading.current_thread()
        role = "feed" if foreground else "feed-background"
        if thread.name != role:
            thread.name = role
        data = self.read(p, request)
        written = self.handle.output() if foreground and hasattr(self.handle, "output") else ""
        self.output = herdr.display(written)[:200] if isinstance(written, str) else ""
        steps = getattr(self.handle, "steps", None)
        self.steps = [dict(s, title=herdr.display(s["title"])) for s in steps] if isinstance(steps, list) else []
        if foreground:
            source = getattr(self.handle, "changes", None)
            if source is not self.changes[0]:
                self.changes = source, source.fileno() if hasattr(source, "fileno") else None
        return data

    def run(self, operation, *args):
        if self.pool is not None:
            return asyncio.get_running_loop().run_in_executor(self.pool, operation, *args)
        if self.jobs is None:
            # Python joins executor threads on exit, even inside a stalled read.
            self.jobs = Queue()
            threading.Thread(target=_serve, args=(self.jobs,), name="feed", daemon=True).start()
        future = Future()
        self.jobs.put_nowait((future, operation, args))
        if operation == self.close:
            self.jobs.shutdown()  # drain earlier work, close on its owner, then exit
        return asyncio.wrap_future(future)

    def attach(self, p):
        if p["kind"] == "shell":
            raise feed.FeedUnavailable("unsupported")
        self.handle = feed.open_feed(p["kind"], p.get("agent_session"), p["project"], roots())
        if isinstance(self.handle, getattr(feed, "Feed", ())):
            self.handle._display.commands = True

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
            if snapshot:
                self.active.clear()
                self.background.clear()
            card.pop("activity", None)
            if (hasattr(self.handle, "_db") and batch.turn == "idle") or any(
                    i.get("state") == "running" and i["kind"] == "tool" for i in batch.items):
                self.background = background_calls(self.handle, batch)
            turn, last, kind, _ = card.get("_record", (None, None, None, False))
            progress = card.get("_progress")
            for item in batch.items:
                if item["kind"] == "user" and first == "":
                    text = herdr.display(item.get("text", "")).strip()
                    if text:
                        first = text.splitlines()[0][:96]
                ident = item["id"]
                fresh = snapshot or (batch.gen, ident) not in self.seen
                if fresh:
                    card["lastItem"] = ident
                    if type(item.get("at")) is int:
                        card["lastAt"] = item["at"]
                    else:
                        card.pop("lastAt", None)
                    if item["kind"] != "user" and not item.get("_unreadable"):
                        progress = item.get("turn"), ident, item.get("notice") or item["kind"]
                if (fresh or ident == last) and (item["kind"] in ("assistant", "user")
                                               or item.get("notice") in ("error", "interrupted")):
                    turn, previous = item.get("turn"), turn
                    last, kind = ident, item["kind"]
                    if kind == "user" and (not turn or turn != previous):
                        self.active.clear()
                    if turn != previous or kind == "user" or not turn and kind == "notice":
                        card.pop("preview", None)
                    card.pop("outcome", None)
                    if kind == "assistant":
                        card["preview"] = preview(item)
                    elif kind == "notice":
                        if item["notice"] == "interrupted":
                            card["outcome"] = "stopped"
                        else:
                            card["outcome"] = "limit" if item.get("reason") == "limit" else "failed"
                if item.get("text") or item.get("sub"):
                    found = links(herdr.plain(item.get("text") or item.get("sub"))[-4096:])
                    if found:
                        urls = list(dict.fromkeys(found + urls))[:12]
                if item.get("state") == "running" and item.get("label") and item["kind"] != "worker":
                    if ident not in self.background and batch.turn == "working":
                        self.active[ident] = herdr.display(item["label"]).split("\n", 1)[0][:120]
                        if len(self.active) > 1024:
                            del self.active[next(iter(self.active))]
                    else:
                        self.active.pop(ident, None)
                elif "state" in item:
                    self.active.pop(ident, None)
                    self.background.discard(ident)
            timeline = getattr(self.handle, "_timeline", None)
            if timeline and timeline.turn:
                if timeline.turn != turn:
                    turn, last, kind = timeline.turn, None, None
                    card.pop("preview", None)
                    card.pop("outcome", None)
                if timeline.state == "idle" and kind in (None, "user"):
                    kind = "complete"  # task_complete need not have a visible reply
            card["_record"] = turn, last, kind, batch.turn == "idle"
            if progress:
                card["_progress"] = progress
            if batch.turn != "working":
                self.active.clear()
            elif self.active:
                card["activity"] = next(reversed(self.active.values()))
            if line := step_line(getattr(self.handle, "steps", None)):
                card["_step"] = line
            else:
                card.pop("_step", None)
            if self.background:
                card["background"] = len(self.background)
            else:
                card.pop("background", None)
        return card, urls, first

    def batch(self, p, request):
        fresh = not self.handle
        if fresh or request:
            self.scan_after = 0
        if fresh:
            self.attach(p)
            if self.recent and request and "gen" not in request:
                # Keep the original generation (including echo labels) when
                # a snapshot follows a transient loss of the handle.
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
                # The native since() refreshes on this owner. Polling first
                # would consume its delta and force a replay at the old cursor.
                if not fresh and not isinstance(self.handle, getattr(feed, "Feed", ())):
                    self.handle.poll()
                delta = self.handle.since(request["gen"], request["cursor"])
                if delta is not None:
                    return delta, False
                if self.handle.gen == request["gen"]:
                    self.detach()
                    self.attach(p)
            return self.handle.snapshot(request["limit"]), True
        paced = p["kind"] == "agy" and getattr(self.handle, "has_history", False)
        if paced:
            # Every commit can rewrite an old step. Pace full checks instead
            # of skipping the prefix. Leave room for the 250 ms poll tick.
            start = time.monotonic()
            if start < self.scan_after:
                return None, False
        batch = self.handle.poll()
        if paced:
            cost = time.monotonic() - start
            if cost >= .005:
                self.scan_after = start + min(.75, 40 * cost)
        return batch, bool(batch and batch.reset)

    def detach(self):
        if self.handle:
            try:
                self.handle.close()
            except Exception:
                pass
            self.handle = None

    def close(self):
        self.detach()
