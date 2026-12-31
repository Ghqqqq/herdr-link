"""On-demand index of resumable conversations. Only chosen names go to disk."""
import asyncio
from collections import OrderedDict, defaultdict
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time
from urllib.parse import quote, unquote, urlsplit

import arbiter
from feed import FeedUnavailable, agy, claude, codex, resolve
from feed._files import valid_id
from feed._shared import Display, array, human, obj, string
from folders import Folder, Folders, refusal
import herdr
from ledger import private_file
from readers import roots
from wire import AGENTS, Reject, encode, integer, nonce, require, token

WINDOW = 256 * 1024
DELEGATED = ("[Fugato ", "[Fugato]", "Delegated worker contract:")
TEMPORARY = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
# Recoverable errors in one record must not invalidate the other two stores.
BAD = (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, EOFError,
       FeedUnavailable, sqlite3.Error, zstd.ZstdError)


def safe(name):
    name = name.casefold()
    return "token" not in name and "oauth" not in name and name != "auth.json"


def identifier(s):
    # This value may ultimately become a CLI operand, never another switch.
    return valid_id(s) and not s.startswith("-")


def absolute(value):
    if (isinstance(value, str) and value.startswith("/") and ".." not in value.split("/")
            and not re.search(r"[\x00-\x1f\ud800-\udfff]", value)):
        path = os.path.normpath(value)
        if "/.config/herdr/" not in path + "/":
            return path
    return ""


def search_only(cwd):
    # A home that itself lies in a hidden folder hides nothing.
    return ("/." in cwd.removeprefix(str(herdr.HOME)) or any(cwd == root or cwd.startswith(root + "/") for root in TEMPORARY))


def stamp(path):
    try:
        st = os.lstat(path)
        if stat.S_ISREG(st.st_mode):
            return st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns
    except OSError:
        pass


def names_path(home):
    return Path(os.getenv("HERDR_LINK_SHARED") or home / ".config/herdr/link-shared") / "history-names.db"


def name_key(agent, path, sid):
    # Codex can move the same session into a later day's rollout.
    folder = path.parents[4] if agent == "codex" else path.parent
    return arbiter.digest((agent, str(folder), sid))


def claude_key(folder, sid, prefixes):
    # Same JSON array as name_key. Encode and hash the common directory once
    # for thousands of filenames without constructing a Path for each one.
    try:
        if folder not in prefixes:
            prefixes[folder] = sha256(encode(("claude", folder))[:-1] + b",")
        key = prefixes[folder].copy()
        key.update(json.encoder.encode_basestring(sid).encode() + b"]")
        return key.hexdigest()
    except UnicodeEncodeError:
        return None


def remember(pane, title, agent, key):
    """A successful pane rename alone says nothing about which log it belongs to."""
    try:
        ref = herdr.session_ref(pane)
        if not ref:
            return
        dirs = roots()
        if agent == "agy":
            with closing(agy.Antigravity(ref, dirs)) as reader:
                path = reader._path
                sid = path.stem
        else:
            path, sid, _ = resolve(agent, ref, dirs)[-1]
        current = herdr.resolve(pane["terminal_id"])
        require(current["kind"] == agent and herdr.recipient(current) == key
                and herdr.identity(current) == herdr.identity(pane), "changed")
        if current.get("label") != title:
            return
        file = names_path(dirs.home)
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(private_file(file))
        with closing(sqlite3.connect(file, timeout=.1, autocommit=True)) as db:
            db.execute("create table if not exists names (id text primary key, title text not null)")
            title = herdr.display(title)
            db.execute("insert or replace into names values (?,?)", (name_key(agent, path, sid), title))
        return agent, path, sid, title
    except (herdr.ApiError, *BAD):
        # Neither an unconfirmed conversation nor a busy store undoes the rename.
        return


def files(directory, depth, suffix, *, raw=False):
    """Only descend the fixed layouts used by feed. Never follow a store entry."""
    try:
        if directory.is_symlink():
            return
        with os.scandir(directory) as entries:
            for e in entries:
                if not safe(e.name):
                    continue
                if depth and e.is_dir(follow_symlinks=False):
                    yield from files(Path(e.path), depth - 1, suffix, raw=raw)
                elif not depth and e.name.endswith(suffix) and e.is_file(follow_symlinks=False):
                    yield e.path if raw else Path(e.path)
    except OSError:
        return


def windows(path, size, limit=WINDOW):
    """Offsets refer to uncompressed bytes. Drop torn lines at both boundaries."""
    with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
        if path.suffix == ".zst":
            # A single zstd frame cannot seek to its tail. In particular, never
            # ask ZstdFile to seek from EOF (it replays the entire archive).
            with zstd.ZstdFile(BytesIO(f.read(2 * limit))) as stream:
                # Most archives are automatic runs. Stop decompressing as soon
                # as their session_meta identifies them.
                header = stream.readline(2 * limit)
                yield 0, header, False
                body = stream.read(2 * limit - len(header))
                full = size <= 2 * limit and len(header) + len(body) < 2 * limit and body.endswith(b"\n")
                yield len(header), body, full
            return
        if size <= 2 * limit:
            data = f.read(size)
            yield 0, data, len(data) == size and data.endswith(b"\n")
            return
        # A paste can straddle the first cut. A tool result can fill the
        # entire last window. Grow only the missing end, up to 4 MiB.
        # A link lookup starts smaller but a pasted opening can still span it.
        cap = 16 * WINDOW if limit <= WINDOW else limit
        head = f.read(limit)
        while True:
            # Often only the header fits before a large paste.
            end = head.find(b"\n") + 1
            if end and head.find(b"\n", end) >= 0:
                end = head.rfind(b"\n") + 1
            if (len(head) >= min(size, cap) or head.find(b'"user"', 0, end) >= 0
                    or head.find(b'"UserMessage"', 0, end) >= 0 or head.find(b'"user_message"', 0, end) >= 0):
                break
            more = f.read(min(size - len(head), len(head)))
            if not more:
                break
            head += more
        yield 0, head[:end], False
        start = size
        tail = b""
        step = limit
        while start > end:
            previous = start
            start = max(end, size - step)
            tail = os.pread(f.fileno(), previous - start, start) + tail
            skip = 0 if start == end else tail.find(b"\n") + 1
            data = tail[skip:] if skip or start == end else b""
            if (step == cap or start == end or data.rfind(b'"assistant"') >= 0
                    or data.rfind(b'"user"') >= 0 and b'"tool_result"' not in data
                    or b'"AgentMessage"' in data or b'"agent_message"' in data
                    or b'"UserMessage"' in data or b'"user_message"' in data):
                if data:
                    yield start + skip, data, False
                break
            step *= 2


def lines(path, size, limit=WINDOW):
    for start, data, full in windows(path, size, limit):
        first = int(bool(start) and path.suffix == ".zst")
        for ordinal, line in enumerate(data.split(b"\n")[:-1], first):
            yield start, ordinal, line, full
            start += len(line) + 1


def title_index(path, size, display):
    return codex.index_titles(path, display)


def plugin_workers(path, size, host):
    # Only consume the bound provider and stable handle from a matching job.
    # Searching raw text here could mistake a prompt example for a real session.
    if size > 8 * 1024 * 1024:
        return
    with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
        row = codex._object(f.read(size))
    if row.get("id") != path.stem or row.get("host", "antigravity") != host:
        return
    provider = {"codex": "codex", "claude": "claude", "antigravity": "agy"}.get(
        string(row.get("backend", "codex")))
    if provider and identifier(row.get("threadId")):
        return provider, row["threadId"]


def worker_ids(path, size):
    # crew.py v1 crew/<session>/jobs/<id>.json and the older state/<ws>/jobs/
    # records. Never open results, activity logs or paths supplied by a job.
    with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
        if size <= 65536:
            row = codex._object(f.read(size))
            return {sid for sid in (row.get("threadId"), obj(row.get("request")).get("threadId"))
                    if identifier(sid)}
        # Jobs can be large, single-line JSON records. Keep both fragments.
        chunks = [f.read(32768)]
        f.seek(size - 32768)
        chunks.append(f.read(32768))
    return {sid.decode() for data in chunks for sid in
            re.findall(rb'"threadId"\s*:\s*"([a-zA-Z0-9_-]{1,160})"', data)}


def automated(row):
    source = row.get("source")
    return (source in ("exec", "print", "sdk", "workflow", "subagent", "workflow_agent")
            or any(k in obj(source) for k in ("subagent", "workflow"))
            or row.get("sessionKind") in ("workflow", "workflow-agent", "subagent", "print", "sdk")
            or any(row.get(k) for k in ("agent_path", "agent_nickname", "agent_role", "agentId",
                                         "parent_thread_id", "workflowId", "workflow_id", "isPrintMode",
                                         "isWorkflowAgent", "isSubagent"))
            or string(row.get("entrypoint")).startswith(("sdk", "print", "workflow"))
            or string(row.get("agentType")).startswith(("workflow", "fugato:")))


@dataclass(frozen=True, slots=True)
class Segment:
    sid: str
    cwd: str
    title: str | None
    messages: tuple
    thread: str = ""
    base: dict | None = None
    complete: bool = True
    links: tuple = ()
    fork: str = ""
    turns: int | None = None
    forward: tuple = ()

    def fork_of(self, parent):
        return self.sid != parent.sid and bool(self.fork) and self.fork in (parent.sid, parent.thread)


# One pass over long progress records, including when a window had to grow.
CLAUDE_ENTRY = re.compile(rb'"(?:user|assistant|custom-title|ai-title|continued-in|'
                          rb'(?:continued|resumed|forked)FromSessionId|continuedInSessionId)"')


def claude_log(path, size, display, *, links_only=False):
    sid = path.stem
    if not identifier(sid) or sid.startswith("agent-"):
        return
    titles = claude.Titles(sid, display)
    cwd = ""
    first = last = None
    trailing = []
    turns = 0
    bound = False
    links, forward, fork = set(), set(), ""
    # A cold name lookup needs the continuation markers and one verified
    # human turn, never a preview or a turn count from the older log.
    for off, ordinal, line, full in lines(path, size, 8192 if links_only else WINDOW):
        if links_only and first and b"SessionId" not in line and b'"session_id"' not in line:
            continue
        if not CLAUDE_ENTRY.search(line) and (bound or b'"sessionId"' not in line):
            continue
        row = codex._object(line)
        if row.get("isSidechain") or row.get("sessionId", sid) != sid:
            continue
        if row.get("sessionId") == sid:
            bound = True
            cwd = cwd or absolute(row.get("cwd"))
        # A continuation marker can omit sessionId. It never establishes
        # ownership of a log on its own, only a human turn can do that.
        if row.get("sessionId") == sid or row.get("type") == "continued-in":
            for key in ("continuedInSessionId", "continuedFromSessionId", "resumedFromSessionId", "session_id"):
                if identifier(other := row.get(key)) and other != sid:
                    links.add(other)
                    if key == "continuedInSessionId" or (key == "session_id" and row.get("type") == "continued-in"):
                        forward.add(other)
            if identifier(other := row.get("forkedFromSessionId")):
                fork = other
        if automated(row):
            return
        if links_only and first:
            continue
        if row.get("type") in ("custom-title", "ai-title"):
            titles.observe(row, off)
            continue
        kind = row.get("type")
        if kind not in ("user", "assistant") or not bound:
            continue
        cwd = cwd or absolute(row.get("cwd"))
        if (row.get("toolUseResult") is not None or obj(row.get("origin")).get("kind") == "task-notification"
                or obj(row.get("message")).get("role", kind) != kind):
            continue
        # Exclude mixed tool results before decoding so
        # indexing cannot fan out to worker records, tool arguments or diffs.
        msg = obj(row.get("message"))
        content = msg.get("content")
        if isinstance(content, list):
            if any(obj(b).get("type") == "tool_result" for b in content):
                continue
            msg["content"] = [b for b in content if obj(b).get("type") in ("text", "image")]
        if kind == "assistant":
            trailing.append((off, ordinal, row))
            continue
        event = claude.decode(row, (0, off), display, sid, workers=None)
        text = "\n".join(p.data["text"] for p in event.parts if p.data["kind"] == kind)
        if not text.strip() and any(p.pictures for p in event.parts):
            text = "图片"
        if text.strip():
            last = off, ordinal, kind, text
            first = first or last
            turns += 1
            trailing.clear()
    if first:
        if links_only:
            return Segment(sid, cwd, None, (first,), links=tuple(links), fork=fork, forward=tuple(forward))
        for off, ordinal, row in reversed(trailing):
            event = claude.decode(row, (0, off), display, sid, workers=None)
            text = "\n".join(p.data["text"] for p in event.parts if p.data["kind"] == "assistant")
            if text.strip():
                last = off, ordinal, "assistant", text
                break
        return Segment(sid, cwd, titles.value or display.title(first[3]), (first, last), complete=full,
                       links=tuple(links), fork=fork, turns=turns, forward=tuple(forward))


def codex_log(path, size, display):
    sid = cwd = ""
    base = None
    links, fork = (), ""
    messages = []
    source = None
    boundary = 0
    turn = ""

    def add(role, text, rank):
        nonlocal source, boundary
        # Compatibility records flank the item in the same turn. A later
        # turn may have been written by a different version of Codex.
        if not text.strip():
            return
        if source is None or messages[-1][2] != role:
            boundary = len(messages)
        elif rank < source:
            return
        elif rank > source:
            del messages[boundary:]
        source = rank
        messages.append((off, ordinal, role, text))

    for off, ordinal, line, full in lines(path, size):
        if not any(tag in line for tag in (b'"session_meta"', b'"history_base"', b'"UserMessage"',
                                           b'"AgentMessage"', b'"message"', b'"user_message"',
                                           b'"agent_message"', b'"turn_context"', b'"task_started"')):
            continue
        row = codex._object(line)
        payload = obj(row.get("payload"))
        kind, subtype = row.get("type"), payload.get("type")
        if current := string(payload.get("turn_id")):
            if turn and current != turn:
                source = None
            turn = current
        if kind == "session_meta":
            sid = payload.get("id")
            if (not identifier(sid) or sid not in path.name or automated(payload)
                    or automated(obj(payload.get("source")))):
                return
            cwd = absolute(payload.get("cwd"))
            base = payload.get("history_base") or row.get("history_base")
            links = tuple(value for k in ("session_id", "resumed_from_id", "continued_from_id")
                          if identifier(value := payload.get(k)) and value != sid)
            if identifier(value := payload.get("forked_from_id")):
                fork = value
        elif kind == "history_base":
            base = payload
        elif kind == "turn_context":
            cwd = cwd or absolute(payload.get("cwd"))
            source = None
        elif kind == "event_msg" and subtype == "task_started":
            source = None
        elif (kind == "event_msg" and subtype == "item_completed"
              and obj(payload.get("item")).get("type") in ("UserMessage", "AgentMessage")):
            item = payload["item"]
            part = codex._item(item, display, False, False)
            if part:
                add(part.data["kind"], part.data["text"] or ("图片" if part.data["kind"] == "user" else ""), 2)
            elif item["type"] == "UserMessage" and ("origin" not in item or obj(item["origin"]).get("kind") == "human"):
                # UserInput images can be references rather than response_item bytes.
                blocks = [obj(b) for b in array(item.get("content"))]
                if (not any(string(b.get("text")).strip() for b in blocks)
                        and any(b.get("type") == "image" and (b.get("url") or b.get("file_id") or b.get("fileId"))
                                for b in blocks)):
                    add("user", "图片", 2)
        elif kind == "response_item" and subtype == "message":
            if "origin" in payload and obj(payload["origin"]).get("kind") != "human":
                continue
            part = codex._fallback(payload, display, False)
            if part:
                add(part.data["kind"], part.data["text"] or ("图片" if part.pictures else ""), 0)
        elif kind == "event_msg" and subtype in ("user_message", "agent_message"):
            # Pre-item rollouts. Never inspect task_complete summaries or reasoning.
            role = "user" if subtype == "user_message" else "assistant"
            text = string(payload.get("message"))
            if (human(text) and ("origin" not in payload or obj(payload["origin"]).get("kind") == "human")
                    and payload.get("phase") in (None, "commentary", "final_answer")):
                add(role, display.text(text, user=role == "user"), 1)
    if not sid:
        return
    suffix = path.name.removesuffix(".zst").removesuffix(".jsonl").partition("-" + sid + "_")[2]
    thread = suffix if identifier(suffix) else sid
    return Segment(sid, cwd, None, tuple(messages), thread, base, full, links, fork)


def sqlite_uri(path):
    # Path.as_uri loads the whole network library. The scan would pay for that with a pause.
    return "file://" + quote(os.fsencode(path))


def database(path):
    # Closed WAL stores often have no -shm. Immutable prevents SQLite creating
    # sidecars. Only attach a live WAL when both sidecars already exist.
    wal, shm = (Path(str(path) + suffix) for suffix in ("-wal", "-shm"))
    if path.is_symlink() or wal.is_symlink() or shm.is_symlink():
        raise ValueError
    flags = "?mode=ro" if stamp(wal) and stamp(shm) else "?mode=ro&immutable=1"
    db = sqlite3.connect(sqlite_uri(path) + flags, uri=True, timeout=0, autocommit=True)
    db.execute("pragma query_only=on")
    db.execute("pragma trusted_schema=off")
    return db


def summaries(path, size):
    result = {}
    with closing(database(path)) as db:
        columns = {r[1] for r in db.execute("pragma table_info(conversation_summaries)")}
        fields = [k for k in ("parent_conversation_id", "non_top_level", "nesting_depth",
                              "spawner_conversation_id", "agent_name", "source", "is_print_mode",
                              "non_interactive_mode", "last_modified_time") if k in columns]
        names = ", ".join(["conversation_id", "substr(workspace_uris,1,8192)", "substr(title,1,1024)"] + fields)
        for sid, raw, title, *values in db.execute("select " + names + " from conversation_summaries"):
            attrs = dict(zip(fields, values))
            source = string(attrs.pop("source", "")).lower()
            modified = attrs.pop("last_modified_time", None)
            if not identifier(sid) or any(attrs.values()) or source in (
                    "workflow", "subagent", "print", "sdk", "non_interactive",
                    "cortex_trajectory_source_subagent", "cortex_trajectory_source_sdk"):
                continue
            try:
                at = int(datetime.fromisoformat(modified).timestamp() * 1000)
            except BAD:
                at = 0
            try:
                uris = json.loads(raw) if string(raw).startswith("[") else [raw]
                uri = urlsplit(uris[0])
                if uri.scheme == "file" and uri.netloc in ("", "localhost"):
                    if cwd := absolute(unquote(uri.path)):
                        result[sid] = cwd, title, at
            except (IndexError, *BAD):
                continue
    return result


def trajectory(path, size, display):
    with closing(database(path)) as db:
        if db.execute("pragma user_version").fetchone() != (1,):
            return
        if db.execute("select cascade_id from trajectory_meta limit 2").fetchall() != [(path.stem,)]:
            return
        # Read a bounded number of rowids from either end, then just the
        # person, planner and checkpoint blobs. No scan across tool output.
        rows = {}
        for order in ("asc", "desc"):
            rows.update((row[0], row[1:]) for row in db.execute(
                "select idx, step_type, status, step_format, length(step_payload) "
                f"from steps order by idx {order} limit 49"))
        # A lookahead row at each end detects a missing middle even if
        # the database uses non-contiguous step indices.
        complete = len(rows) <= 96
        messages = []
        title = None
        for idx, (kind, status, fmt, length) in sorted(rows.items()):
            if kind not in (agy.USER, agy.PLANNER, agy.CHECKPOINT) or fmt != 0 or not 0 < length <= WINDOW:
                if kind == agy.USER:
                    complete = False
                continue
            with db.blobopen("steps", "step_payload", idx, readonly=True) as blob:
                try:
                    step, _ = agy._decode(display, idx, kind, status, blob.read(WINDOW), 0)
                except agy.UNREADABLE:
                    complete = False
                    continue
            title = step.title or title
            for item in step.items:
                if item["kind"] in ("user", "assistant"):
                    messages.append((idx, idx, item["kind"], item["text"]))
        return Segment(path.stem, "", title, tuple(messages), complete=complete)


@dataclass(frozen=True, slots=True)
class Conversation:
    agent: str
    sid: str
    paths: tuple
    ids: tuple
    cwd: str
    title: str
    at: int
    turns: int | None
    first: str
    last: str
    gone: bool = False
    aliases: tuple = ()
    dependencies: tuple = ()
    name: str = ""
    name_order: int = 0

    def opened(self, panes):
        for tid, pane in panes.items():
            if pane["kind"] == self.agent and self.matches(pane, include_aliases=True):
                return tid

    def active(self, by_ref):
        for value in self.ids + self.paths + self.aliases:
            if tid := by_ref.get((self.agent, value)):
                return tid

    def matches(self, pane, *, include_aliases=False):
        # An older copy already open in Herdr prevents a second launch.
        # It must not authorize a first paste into a different recipient.
        ref = herdr.session_ref(pane)
        if not ref:
            return False
        value = ref["value"] if ref["kind"] == "id" else Path(ref["value"]).expanduser()
        return value in self.ids + self.paths or (include_aliases and value in self.aliases)

    def launch_directory(self):
        try:
            for path in self.paths + self.dependencies:
                require(stat.S_ISREG(path.lstat().st_mode) and path.resolve(strict=True) == path, "gone")
        except OSError as exc:
            code = refusal(exc)
            raise Reject("gone" if code == "folder_gone" else code) from exc
        try:
            return Folder.at(self.cwd)
        except OSError as exc:
            raise Reject(refusal(exc)) from exc

    def launch_folder(self):
        return self.launch_directory().path


def conversation(agent, path, seg, at, display, *, chain=(), title=None, cwd=None):
    messages = []
    ordinal = 0
    for _, parent, cut in chain:
        offset = cut.get("end_byte_offset")
        end = cut.get("end_ordinal_exclusive")
        if type(offset) is int:
            messages.extend(m for m in parent.messages if m[0] < offset)
        elif type(end) is int:
            messages.extend(m for m in parent.messages if ordinal + m[1] < end)
        else:
            return
        if type(end) is int:
            ordinal = end
    messages.extend(seg.messages)
    people = [m[3] for m in messages if m[2] == "user" and m[3].strip()]
    cwd = cwd or seg.cwd or next((p.cwd for _, p, _ in chain if p.cwd), "")
    if not people or not cwd or people[0].lstrip().startswith(DELEGATED):
        return
    title = display.title(title) or seg.title or display.title(people[0]) or AGENTS[agent]
    ids, paths = {seg.sid, seg.thread}, [path]
    # A fork may borrow its first messages from the source via history_base.
    # Keep those files for validation, without treating the source as a pane
    # belonging to the fork. Equal endpoints are handled in continuations().
    dependencies, child = [], seg
    for p, parent, _ in reversed(chain):
        if dependencies or child.fork_of(parent):
            dependencies.append(p)
        else:
            paths.append(p)
            ids.update((parent.sid, parent.thread))
        child = parent
    complete = seg.complete and all(s.complete for _, s, _ in chain)
    turns = seg.turns if seg.turns is not None else len(people)
    return Conversation(agent, seg.sid, tuple(paths), tuple(ids - {""}), cwd, title, at,
                        turns if complete else None, people[0], messages[-1][3],
                        dependencies=tuple(dependencies))


class Cancelled(Exception):
    pass


class Index:
    """One writer. Only immutable tuples of conversation projections are published."""

    def __init__(self, dirs, folders=None):
        self.roots = dirs
        self.folders = folders
        self.display = Display(dirs.home)
        self.cache = {}
        self.rows = ()
        self.complete = False
        self.demand = 0
        self.notify = None
        self.names = {}
        self.name_version = self.named = None

    def pace(self):
        # Sleep on this thread alone. Measure actual CPU, not I/O or wall time.
        if self.stop.is_set() or time.monotonic() > self.demand:
            raise Cancelled
        cpu = time.thread_time() - self.cpu
        if cpu >= .003:
            delay = cpu / .26 - (time.monotonic() - self.wall)
            if delay > 0 and self.stop.wait(delay):
                raise Cancelled
            self.cpu, self.wall = time.thread_time(), time.monotonic()

    def read(self, path, reader, *args, version=None, full=False):
        self.pace()
        self.seen.add(path)
        version = version or stamp(path)
        if not version:
            return
        if path.suffix == ".db":
            version += (stamp(Path(str(path) + "-wal")),)
        cached = self.cache.get(path)
        if cached and cached[0] == version and (not full or not cached[1] or cached[1].turns is None):
            return cached[1]
        try:
            value = reader(path, version[1], *args)
        except BAD:
            return  # retry a busy database or a concurrently replaced file
        if reader is codex_log and value and not full and not value.base and len(value.messages) > 2:
            people = [m for m in value.messages if m[2] == "user" and m[3].strip()]
            if people:
                value = replace(value, messages=(people[0], value.messages[-1]), turns=len(people))
        self.cache[path] = version, value
        return value

    def exclusions(self):
        override = os.getenv("HERDR_LINK_FUGATO")
        stores = ([Path(s).expanduser() for s in override.split(os.pathsep) if s] if override
                  else [self.roots.home / ".claude/codex-isolated/duet"])
        workers = set()
        for store in stores:
            for base in (store / "crew", store / "state"):
                for path in files(base, 2, ".json"):
                    if path.parent.name == "jobs" and identifier(path.stem):
                        workers.update(self.read(path, worker_ids) or ())
        per_agent = {agent: set(workers) for agent in ("claude", "codex", "agy")}
        for host, roots, plugin in (("antigravity", self.roots.agy, "anti-fugato"),
                                    ("codex", self.roots.codex, "codex-fugato")):
            for root in roots:
                data = root / "plugin_data"
                if data.is_symlink() or (data / plugin).is_symlink():
                    continue
                for path in files(data / plugin / "jobs", 0, ".json"):
                    if identifier(path.stem) and (pair := self.read(path, plugin_workers, host)):
                        per_agent[pair[0]].add(pair[1])
        return per_agent

    def scan(self, stop):
        self.stop, self.seen = stop, set()
        self.missing = {}
        self.cpu, self.wall = time.thread_time(), time.monotonic()
        file = names_path(self.roots.home)
        version = stamp(file)
        if version != self.name_version:
            self.name_version, self.names = version, {}
        self.db = None
        if version:
            try:
                self.db = sqlite3.connect(sqlite_uri(file) + "?mode=ro", uri=True, timeout=0, autocommit=True)
            except BAD:
                pass
        try:
            self.build()
        except Cancelled:
            return
        finally:
            if self.db:
                self.db.close()
        self.cache = {path: value for path, value in self.cache.items() if path in self.seen}
        self.complete, self.named = True, version

    def renamed(self):
        return stamp(names_path(self.roots.home)) != self.named

    def checked(self, row):
        # A directory can disappear or return without changing any transcript.
        # Stat once per directory on this scan, never on the message loop.
        if row.cwd not in self.missing:
            self.missing[row.cwd] = self.folders.missing(row.cwd) if self.folders else not os.path.isdir(row.cwd)
        order, name = 0, ""
        if self.db:
            key = row.agent, row.paths[0], row.sid
            try:
                if key not in self.names:
                    # INSERT OR REPLACE gives each rename a new rowid, even on an older log.
                    hit = self.db.execute("select rowid,title from names where id=?", (name_key(*key),)).fetchone()
                    self.names[key] = hit or (0, "")
                order, name = self.names[key]
            except sqlite3.Error:
                pass
        return replace(row, gone=self.missing[row.cwd], name=name, name_order=order) if name or self.missing[row.cwd] else row

    def build(self):
        excluded = self.exclusions()
        todo, names, workspaces = [], {}, {}
        rollouts = defaultdict(list)
        saved, prefixes, logs, inherited = {}, {}, {}, {}
        if not self.complete and self.db:
            try:
                saved = {key: (n, title) for key, n, title in self.db.execute("select id,rowid,title from names")}
            except sqlite3.Error:
                pass
        stores = (("claude", "projects", 1, ".jsonl"), ("codex", "sessions", 3, (".jsonl", ".jsonl.zst")),
                  ("agy", "conversations", 0, ".db"))
        for agent, directory, depth, ext in stores:
            for root in {p.resolve() for p in getattr(self.roots, agent)}:
                if agent == "codex":
                    if root == self.roots.home / ".claude/codex-isolated":
                        continue
                    names[root] = self.read(root / "session_index.jsonl", title_index, self.display) or {}
                if agent == "agy":
                    workspaces[root] = self.read(root / "conversation_summaries.db", summaries) or {}
                # Claude needs only the timestamp before sorting. Leave the
                # thousands of older Path objects until their page is scanned.
                for path in files(root / directory, depth, ext, raw=agent == "claude"):
                    self.pace()
                    if agent == "codex" and not path.name.startswith("rollout-"):
                        continue
                    if agent == "agy" and (path.stem in excluded[agent] or path.stem not in workspaces[root]):
                        continue
                    if version := stamp(path):
                        at = version[0] // 1_000_000
                        if agent == "agy":
                            at = workspaces[root][path.stem][2] or at
                        if agent == "codex" and not self.complete:
                            rollouts[root].append((path, version))
                        if agent == "claude" and saved:
                            folder, _, file = path.rpartition("/")
                            sid = file[:-6]
                            # Some continuations are recorded only on the older side.
                            if sid in logs:
                                logs[sid] = None
                                inherited.pop(sid, None)
                            else:
                                logs[sid] = root, path, version
                                if hit := saved.get(claude_key(folder, sid, prefixes)):
                                    inherited[sid] = hit
                        todo.append((at, agent, path, root, version))
        todo.sort(reverse=True)
        rows, parts = [], defaultdict(list)
        added = set()
        named, linked = sorted(inherited, key=inherited.get, reverse=True), {}
        publish = time.monotonic() + .10
        for i, (at, agent, path, root, version) in enumerate(todo):
            if agent == "claude":
                path = Path(path)
            if path in added:
                continue
            reader = {"agy": trajectory, "claude": claude_log, "codex": codex_log}[agent]
            seg = self.read(path, reader, self.display, version=version)
            workers = excluded[agent]
            if not seg or seg.sid in workers or seg.thread in workers:
                continue
            if agent == "codex":
                self.rollout(parts[root], rollouts[root], added, workers, path, seg, at)
            else:
                cwd, title = workspaces[root][seg.sid][:2] if agent == "agy" else (None, None)
                row = conversation(agent, path, seg, at, self.display, cwd=cwd, title=title)
                if row:
                    rows.append(self.checked(row))
                    if agent == "claude" and inherited and seg.links and not seg.fork:
                        linked[seg.sid] = seg
            # Never split a millisecond tie across two partial publications.
            if (not self.complete and i + 1 < len(todo) and todo[i + 1][0] != at
                    and (time.monotonic() >= publish or i == 39)):
                if named or linked:
                    self.claude_links(named, linked, logs, excluded["claude"], inherited)
                    named.clear()
                    linked.clear()
                self.publish(rows, parts, names, at, inherited)
                publish = time.monotonic() + .12
        self.publish(rows, parts, names)

    def claude_links(self, named, linked, logs, workers, inherited):
        # Prioritize the scanned rows. Both ends can point at the same middle
        # id, so revisit those rows after following the older side's markers.
        checked = linked.copy()
        for first in (*linked, *named, *linked):
            pending, chain = [(first, None)], set()
            while pending:
                sid, previous = pending.pop()
                if sid in chain or len(chain) >= 12 or not logs.get(sid) or sid in workers:
                    break
                root, raw, version = logs[sid]
                if root != logs[first][0]:
                    break
                if sid not in checked:
                    if len(checked) >= len(linked) + 160:
                        break
                    self.pace()
                    path = Path(raw)
                    if (cached := self.cache.get(path)) and cached[0] == version:
                        checked[sid] = cached[1]
                    else:
                        try:
                            checked[sid] = claude_log(path, version[1], self.display, links_only=True)
                        except BAD:
                            checked[sid] = None
                seg = checked[sid]
                if not seg or seg.fork or not seg.cwd or seg.messages[0][3].lstrip().startswith(DELEGATED):
                    break
                # Two ends can confirm the same step, but cannot both precede each other.
                if previous and previous.sid in seg.links and (previous.sid in seg.forward) == (sid in previous.forward):
                    break
                chain.add(sid)
                pending.extend((other, seg) for other in seg.links if not previous or other != previous.sid)
            else:
                latest = max((inherited[sid] for sid in chain if sid in inherited), default=None)
                if latest:
                    for sid in chain:
                        inherited[sid] = latest

    def rollout(self, logs, candidates, added, workers, path, seg, at):
        # Before publishing a cold page, load the actual chain of a newly
        # discovered child. Otherwise an older page might advance the cursor
        # past that child while its first human message is still unscanned.
        pending = [(path, seg, at)]
        while pending:
            path, seg, at = pending.pop()
            if path in added:
                continue
            added.add(path)
            logs.append((path, seg, at))
            parent = obj(seg.base).get("thread_id")
            if not identifier(parent):
                continue
            for file, version in candidates:
                if file in added or parent not in file.name:
                    continue
                prior = self.read(file, codex_log, self.display, version=version)
                if prior and prior.thread == parent and prior.sid not in workers and parent not in workers:
                    pending.append((file, prior, version[0] // 1_000_000))

    def publish(self, rows, parts, names, cutoff=None, inherited=None):
        all_rows = rows.copy()
        for root, logs in parts.items():
            by_thread = defaultdict(list)
            for path, seg, _ in logs:
                by_thread[seg.thread].append((path, seg))
            superseded = set()
            for _, seg, _ in logs:
                parent = obj(seg.base).get("thread_id")
                if identifier(parent) and seg.thread != parent:
                    if any(not seg.fork_of(prior) for _, prior in by_thread.get(parent, ())):
                        superseded.add(parent)
            for path, seg, at in logs:
                if seg.thread in superseded:
                    continue
                chain, seen, base = [], {path}, seg.base
                while base:
                    ident = obj(base).get("thread_id")
                    if not identifier(ident):
                        break
                    parents = [(p, s) for p, s in by_thread.get(ident, ()) if p not in seen]
                    if len(parents) != 1:
                        break
                    parent, prior = parents[0]
                    if prior.turns is not None:
                        # A later fork can cut a previously standalone log anywhere.
                        if stamp(parent) != self.cache[parent][0]:
                            break
                        prior = self.read(parent, codex_log, self.display, full=True)
                        if not prior or prior.thread != ident:
                            break
                    seen.add(parent)
                    chain.append((parent, prior, base))
                    base = prior.base
                else:
                    title = names[root].get(seg.sid) or names[root].get(seg.thread)
                    row = conversation("codex", path, seg, at, self.display, chain=chain[::-1], title=title)
                    if row:
                        all_rows.append(self.checked(row))
        # A duplicate id in two roots or branching rollouts is not a unique
        # launch target. A parent linked by the same session id is superseded.
        unique = {}
        for row in all_rows:
            key = row.agent, row.sid
            if key in unique:
                old = unique[key]
                if old is None or row.paths[0] in old.paths:
                    continue
                if old.paths[0] not in row.paths:
                    unique[key] = None
                    continue
            unique[key] = row
        ordered = sorted(filter(None, unique.values()), key=lambda r: (-r.at, r.agent, r.sid))
        # A prefetched fork source may be a distinct, much older conversation.
        # Do not let it advance a cold cursor beyond the scanned prefix.
        snapshot = tuple(r for r in self.continuations(ordered) if cutoff is None or r.at >= cutoff)
        if inherited:
            snapshot = tuple(replace(r, name_order=inherited[r.sid][0], name=inherited[r.sid][1])
                             if r.agent == "claude" and r.sid in inherited and inherited[r.sid][0] > r.name_order
                             else r for r in snapshot)
        if snapshot != self.rows:
            self.rows = snapshot
            if cutoff is not None and self.notify:
                # A progressing cold scan needn't wait for another phone query.
                self.demand = time.monotonic() + 12
                self.notify()

    def continuations(self, ordered):
        """Collapse linked copies before paging, retaining all valid pane references.

        Explicit forks can evolve independently. Tie them back to their source
        only while both visible endpoints match. Text alone never identifies a
        conversation (a person can make the same request more than once).
        """
        owners, neighbours = {}, defaultdict(set)
        for i, row in enumerate(ordered):
            if row.agent == "agy":
                continue
            segments = [self.cache[p][1] for p in row.paths]
            root = row.paths[0].parents[2 if row.agent == "claude" else 4]
            fork = next((s.fork for s in segments if s.fork), "")
            ids = row.ids if fork else row.ids + tuple(v for s in segments for v in s.links)
            keys = [(sid,) for sid in ids]
            # The same opening and ending can frame different work on a Claude fork.
            ends = (row.first, row.last)
            if row.agent == "claude":
                ends += (row.turns, row.name)
            keys.extend((sid, *ends) for sid in (*row.ids, fork) if sid)
            for key in keys:
                other = owners.setdefault((root, row.agent, key), i)
                if other != i:
                    neighbours[i].add(other)
                    neighbours[other].add(i)

        seen = set()
        for i, row in enumerate(ordered):
            if i in seen:
                continue
            if i not in neighbours:
                yield row
                continue
            seen.add(i)
            pending, aliases = [i], set()
            turns = row.turns
            named = row
            while pending:
                for j in neighbours[pending.pop()] - seen:
                    seen.add(j)
                    pending.append(j)
                    old = ordered[j]
                    if row.agent == "claude" and old.name_order > named.name_order:
                        named = old
                    aliases.update(old.ids)
                    aliases.update(old.paths)
                    if (old.first, old.last, old.turns) != (row.first, row.last, turns):
                        turns = None
            yield replace(row, aliases=tuple(aliases), turns=turns, name=named.name, name_order=named.name_order)


def for_reopen(p):
    """Only a complete Claude history index can rule out aliases and duplicate ids."""
    dirs = roots()
    index = Index(replace(dirs, codex=[], agy=[]))
    index.demand = time.monotonic() + 12
    index.scan(threading.Event())
    require(index.complete, "busy")
    rows = [row for row in index.rows if row.matches(p)]
    require(len(rows) == 1, "gone")
    row = rows[0]
    require(row.launch_folder() == (p.get("foreground_cwd") or p.get("cwd")), "folder_gone")
    return row, index.cache[row.paths[0]][0]


def excerpt(row, words, item):
    # Keep the preview used for renewal unchanged. Put a hidden hit near the
    # beginning of its own short line, even after a long opening paste.
    # A long title can itself be the first line, cut short on the phone.
    shown = (item["title"][:12] + "\n" + item["path"]).casefold()
    hidden = [word for word in words if word not in shown]
    if not hidden:
        return
    for field, text in (("first", row.first), ("last", row.last), ("title", row.title), ("name", row.name)):
        folded = text.casefold()
        pos = min((i for word in hidden if (i := folded.find(word)) >= 0), default=-1)
        if pos < 0:
            continue
        if len(folded) != len(text):
            # A character such as ß can occupy two positions in the search.
            offset = 0
            for i, char in enumerate(text):
                offset += len(char.casefold())
                if offset > pos:
                    pos = i
                    break
        start = max(0, pos - 6)
        return dict(field=field, text=("…" if start else "") + " ".join(text[start:start+119].split()))


class History:
    """Pages are fixed snapshots. A cold cursor may also await an unscanned suffix."""

    def __init__(self, worker, dirs=None):
        self.worker = worker
        self.folders = getattr(worker, "folders", None) or Folders(worker)
        self.index = Index(dirs or roots(), self.folders)
        self.pool = ThreadPoolExecutor(1, "history")
        self.task = None
        self.stop = threading.Event()
        self.published = asyncio.Event()
        self.refs, self.keys = {}, {}
        self.given = {}
        self.pages = OrderedDict()

    def disconnect(self):
        self.stop.set()
        self.pages.clear()

    def close(self):
        self.disconnect()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def named(self, saved):
        # The next scan of a large archive takes a second or more, and people
        # look for a conversation right after naming it.
        agent, path, sid, title = saved
        self.given.pop((agent, path, sid), None)
        self.given[agent, path, sid] = title

    def with_names(self, rows):
        if not self.given:
            return rows
        rows = list(rows)
        for (agent, path, sid), title in self.given.items():
            key = name_key(agent, path, sid)
            for i, row in enumerate(rows):
                if row.agent == agent and (path in row.paths[:1] + row.aliases if agent == "claude" else
                                           row.sid == sid and name_key(agent, row.paths[0], sid) == key):
                    rows[i] = replace(row, name=title)
        return tuple(rows)

    def lookup(self, ref, agent):
        row = self.refs.get(ref)
        require(row and row.agent == agent, "gone")
        # A cold page may have preceded the discovery of an older alias.
        # Refresh those pane matches without changing the selected target.
        return next((r for r in self.index.rows if r.agent == agent and r.sid == row.sid
                     and r.cwd == row.cwd and r.paths[0] == row.paths[0]), row)

    def reference(self, row):
        key = row.agent, row.sid, row.cwd
        if key not in self.keys:
            self.keys[key] = "h_" + secrets.token_urlsafe(18)
        ref = self.keys[key]
        # Launch targets live as long as the worker. Transcript text needn't.
        self.refs[ref] = replace(row, first="", last="", title="", name="")
        return ref

    def folder(self, ref):
        return self.folders.folder(ref)

    async def folder_items(self, rows):
        found = await self.folders.recent(r.cwd for r in rows)
        if found and hasattr(self.worker, "persist"):
            await self.folders.store(self.folders.remember, found.values(), None)
        inbox = self.worker.inbox
        opened = {p["project"] for p in inbox.panes.values()} if inbox.online else set()
        items = []
        for row in rows:
            cwd = row.cwd
            if cwd not in found:
                continue
            ref = self.folders.reference(found[cwd])
            labels = herdr.project_labels({"project": cwd})
            items.append(dict(ref=ref, name=labels["folder"], path=labels["path"],
                              at=row.at, open=cwd in opened))
        return items

    def labels(self):
        panes = self.worker.inbox.panes if self.worker.inbox.online else {}
        by_ref, keys = {}, {}
        for tid, pane in panes.items():
            if ref := herdr.session_ref(pane):
                value = ref["value"] if ref["kind"] == "id" else Path(ref["value"]).expanduser()
                by_ref.setdefault((pane["kind"], value), tid)
                if "unsupported" in pane:
                    keys[tid] = pane.get("provisional") or herdr.recipient(pane)
        return by_ref, {tid: pane.get("user_title") for tid, pane in panes.items()}, keys

    async def select(self, source, start, criteria, labels, floor, limit, serial, folders=False):
        agent, folder, words, before = criteria
        by_ref, titles, _ = labels
        selected = []
        seen = set()
        until = time.monotonic() + .001
        for i in range(start, len(source)):
            if time.monotonic() >= until:
                await asyncio.sleep(0)
                if self.worker.serial != serial:
                    return [], None
                until = time.monotonic() + .001
            row = source[i]
            if before is not None and row.at >= before:
                continue
            if floor and (-row.at, row.agent, row.sid) <= floor:
                continue
            if agent and row.agent != agent:
                continue
            if folders:
                if row.cwd in seen:
                    continue
                seen.add(row.cwd)
            if not words and (row.gone or search_only(row.cwd)):
                continue
            if folder and folder != row.cwd and folder not in herdr.project_labels({"project": row.cwd}).values():
                continue
            if words:
                title = titles.get(row.active(by_ref))
                text = "\n".join((title or "", row.name, row.title, self.index.display.path(row.cwd), row.first, row.last)).casefold()
                if not all(word in text for word in words):
                    continue
            if len(selected) == limit:
                return selected, i
            selected.append(row)
            if folders and len(selected) == limit:
                break
        return selected, None

    async def page(self, message, serial):
        key = nonce(message.get("nonce"))
        folders = message.get("type") == "folders"
        if folders:
            message = {}  # no history filters or cursors on this request
        agent, folder = message.get("agent"), message.get("folder")
        require(agent in (None, "claude", "codex", "agy"))
        if folder is not None:
            token(folder, 4096)
        limit = integer(message.get("limit", 40), 1, 200)
        query = message.get("query", "")
        require(isinstance(query, str) and len(query) <= 512)
        before = message.get("before")
        if before is not None:
            require(isinstance(before, str) and re.fullmatch(r"[0-9]{1,15}", before))
            before = int(before)
        words = tuple(query.casefold().split())
        criteria = agent, folder, words, before
        after = message.get("after")
        source, offset, floor, search = None, 0, None, None
        if after is not None:
            cursor = self.pages.get(token(after))
            require(cursor and cursor[0] == criteria, "gone")
            _, source, offset, floor, search = cursor
        if self.worker.serial != serial:
            return
        self.index.demand = time.monotonic() + 12
        if source is None:
            loop = asyncio.get_running_loop()
            if not self.task or self.task.done() or self.stop.is_set():
                self.stop = threading.Event()
                self.index.notify = lambda: loop.call_soon_threadsafe(self.published.set)
                self.task = loop.run_in_executor(self.pool, self.index.scan, self.stop)
                self.task.add_done_callback(lambda _: self.published.set())
            budget = .06 if self.index.complete else (.18 if self.index.rows or after else 1.65)
            deadline = loop.time() + budget
            if self.index.complete:
                await asyncio.wait([self.task], timeout=budget)
        while True:
            if self.worker.serial != serial:
                return
            partial = source is None and not self.index.complete
            if partial:
                self.published.clear()
            if self.given and not self.index.renamed():
                self.given.clear()  # the list published by now has read them all
            snapshot = self.index.rows if source is None else source
            labels = ({}, {}, {}) if folders else self.labels()
            shown = snapshot if folders or source is not None else self.with_names(snapshot)
            rows, more = await self.select(shown, offset, criteria, search or labels,
                                           floor, limit, serial, folders)
            if not partial or len(rows) >= limit or loop.time() >= deadline:
                break
            if self.task.done():
                if self.index.complete:
                    continue
                break
            if self.index.rows is not snapshot:
                continue
            try:
                await asyncio.wait_for(self.published.wait(), deadline - loop.time())
            except TimeoutError:
                pass
        if self.worker.serial != serial:
            return
        if source is None and self.task.done():
            self.task.result()
        if folders:
            return dict(type="folders", nonce=key, items=await self.folder_items(rows))
        by_ref, titles, keys = labels
        items = []
        until = time.monotonic() + .001
        for row in rows:
            if words and time.monotonic() >= until:
                await asyncio.sleep(0)
                if self.worker.serial != serial:
                    return
                until = time.monotonic() + .001
            tid = row.active(by_ref)
            title = titles.get(tid)
            item = dict(ref=self.reference(row), agent=row.agent, at=row.at, open=tid,
                        title=herdr.display(title)[:96] if title else row.name or row.title,
                        last=next(iter(row.last.splitlines()), "")[:200],
                        **herdr.project_labels({"project": row.cwd}))
            if words and (match := excerpt(row, words, item)):
                item["match"] = match
            if tid in keys:
                item["openKey"] = keys[tid]
            if row.turns is not None:
                item["turns"] = row.turns
            if row.gone:
                item["gone"] = True
            items.append(item)
            floor = -row.at, row.agent, row.sid
        cursor = None
        if partial or more is not None:
            cursor = secrets.token_urlsafe(16)
            if partial:
                self.pages[cursor] = criteria, None, 0, floor, None
            else:
                self.pages[cursor] = criteria, shown, more, None, search or labels
                # Bound old snapshots even if the archive changes on every query.
                generations = set()
                for page_id in reversed(list(self.pages)):
                    if (saved := self.pages[page_id][1]) is not None and id(saved) not in generations:
                        if len(generations) == 2:
                            del self.pages[page_id]
                        else:
                            generations.add(id(saved))
            if len(self.pages) > 96:
                self.pages.popitem(last=False)
        return dict(type="history", nonce=key, items=items, after=cursor)
