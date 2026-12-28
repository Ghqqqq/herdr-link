"""Recover Codex daemon sessions on Herdr's snapshot threads, before publishing identities."""
from collections import Counter
from compression import zstd
from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from time import monotonic
from unicodedata import normalize


def _nfc(text):
    return normalize("NFC", text) if isinstance(text, str) else ""


def _title(p):
    title = _nfc(p.get("terminal_title_stripped"))
    if not title:
        title = re.sub(r"^[\u2800-\u28ff] ", "", _nfc(p.get("terminal_title")))
    name, _, folder = title.rpartition(" | ")
    if (name.strip() and folder.strip() and "/" not in folder
            and "…" not in title and not name.endswith("...") and not folder.endswith("...")):
        return name, folder


def _user(row):
    source = row.get("source")
    return (not row.get("archived") and row.get("thread_source", "user") == "user"
            and not any(row.get(k) for k in ("agent_path", "agent_nickname", "parent_thread_id"))
            and source not in ("subagent", "exec", "workflow", "sdk")
            and not (isinstance(source, dict) and "subagent" in source)
            and not (isinstance(source, str) and '"subagent"' in source))


def _threads(root, names, deadline):
    # The suffix is a schema version. A stale pre-migration database must
    # never win, even if the newest one cannot currently be opened.
    versions = {int(m[1]): p for p in root.glob("state_*.sqlite")
                if (m := re.fullmatch(r"state_([0-9]+)\.sqlite", p.name))}
    if not versions:
        raise FileNotFoundError()
    path = versions[max(versions)]
    wal, shm = (Path(str(path) + suffix) for suffix in ("-wal", "-shm"))
    if any(file.is_symlink() for file in (path, wal, shm)) or not path.is_file():
        raise OSError()
    # mode=ro alone still creates sidecars for a closed WAL. Never bypass
    # locks on a rollback-journal database or ignore a live writer's WAL.
    flags = "?mode=ro"
    with path.open("rb") as file:
        if file.read(20)[18:] == b"\x02\x02":
            if not wal.exists() and not shm.exists():
                flags += "&immutable=1"
            elif not wal.is_file() or not shm.is_file():
                raise OSError()
    with closing(sqlite3.connect(path.absolute().as_uri() + flags, uri=True, timeout=0)) as db:
        db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        db.execute("pragma trusted_schema=off")
        columns = {r[1] for r in db.execute("pragma table_info(threads)")}
        if not {"id", "name", "cwd", "archived", "thread_source"} <= columns:
            raise sqlite3.DatabaseError()
        fields = ["id", "name", "cwd"] + [k for k in ("source", "agent_path", "agent_nickname")
                                          if k in columns]
        sql = ("select " + ",".join(fields) + " from threads "
               "where archived=0 and thread_source='user' and name is not null")
        for values in db.execute(sql):
            if _nfc(values[1]) in names and _user(dict(zip(fields, values))):
                yield values[:3]


def _leaf(roots, sid):
    # Use the feed's id, session_meta, continuation and path checks. In
    # particular never open arbitrary rollout_path values supplied by SQLite.
    from feed._files import resolve
    return resolve("codex", dict(kind="id", value=sid), roots)[-1][0]


def _index(root, names, roots, deadline):
    from feed._files import FeedUnavailable, stream, valid_id

    latest = {}
    path = root / "session_index.jsonl"
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError()
    with path.open("rb") as index:
        while line := index.readline(1024 * 1024):
            if monotonic() >= deadline or len(line) == 1024 * 1024:
                raise TimeoutError()
            try:
                row = json.loads(line)
            except ValueError:
                if not line.endswith(b"\n"):
                    raise  # a torn rename could otherwise leave its old name live
                continue
            if isinstance(row, dict) and valid_id(sid := row.get("id")):
                latest[sid] = _nfc(row.get("thread_name"))
    for sid, name in latest.items():
        if name not in names:
            continue
        if monotonic() >= deadline:
            raise TimeoutError()
        try:
            path = _leaf(roots, sid)
        except FeedUnavailable as exc:
            if exc.reason == "ambiguous":
                raise ValueError() from exc
            continue  # deleted or moved out of sessions/ into the archive
        if not path.is_relative_to(root.resolve() / "sessions"):
            continue
        with stream(path) as file:
            row = json.loads(file.readline(1024 * 1024))
        meta = row.get("payload") if isinstance(row, dict) else None
        if isinstance(meta, dict) and row.get("type") == "session_meta" and _user(meta):
            yield sid, name, meta.get("cwd")


def _lookup(roots, titles, deadline):
    names = {name for name, _ in titles}
    result = {title: {} for title in titles}
    for root in roots.codex:
        if not root.exists():
            continue
        try:
            rows = list(_threads(root, names, deadline))
        except (OSError, sqlite3.Error):
            if monotonic() >= deadline:
                raise TimeoutError()
            rows = _index(root, names, roots, deadline)
        for sid, name, cwd in rows:
            name = _nfc(name)
            if (name not in names or not isinstance(cwd, str) or not cwd.startswith("/")
                    or ".." in cwd.split("/") or re.search(r"[\x00-\x1f\ud800-\udfff]", cwd)
                    or not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", sid)):
                continue
            cwd = os.path.normpath(cwd)
            title = name, _nfc(os.path.basename(cwd))
            if title in titles:
                if sid in result[title] and result[title][sid] != cwd:
                    raise ValueError()
                result[title][sid] = cwd
    if monotonic() >= deadline:
        raise TimeoutError()
    return result


def _evidence(text, title, choices, roots, deadline):
    """An exact status path or a complete recent message, never recency alone."""
    if not text or monotonic() >= deadline:
        return
    try:
        from history import BAD, Display, codex_log
    except ImportError:
        return

    rows = [line.strip() for line in _nfc(text).splitlines()]
    # Codex can wrap the status line across several terminal rows.
    display = Display(roots.home)
    footers = [sep.join(rows[i:]).rstrip() for i in range(max(0, len(rows)-6), len(rows))
               if re.match(r"^(?:GPT-\d|o[134]\b)", rows[i], re.I) for sep in ("", " ")]
    paths = {sid for sid, cwd in choices.items() if any(
        footer.endswith(" · " + _nfc(path) + " · " + title[0])
        for footer in footers for path in (cwd, display.path(cwd)))}
    if len(paths) == 1:
        return paths.pop()
    # A draft in the last composer is not evidence. A common question in
    # several rollouts must not mask a distinguishing answer, or vice versa.
    messages = {("assistant", s[2:].strip()) for s in rows if s.startswith("• ")}
    users = [s[2:].strip() for s in rows if s.startswith("› ")]
    messages.update(("user", s) for s in users[:-1])
    matches = {}
    for sid in paths or choices:
        if not messages or monotonic() >= deadline:
            return
        try:
            path = _leaf(roots, sid)
            segment = codex_log(path, path.stat().st_size, display)
        except BAD:
            return
        if not segment:
            return
        for _, _, role, message in segment.messages[-2:]:
            line = _nfc(message).strip()
            if len(line) >= 12 and (role, line) in messages and line != title[0] and "[已隐藏]" not in line:
                matches.setdefault((role, line), set()).add(sid)
    if matches and monotonic() < deadline:
        common = set.intersection(*matches.values())
        if len(common) == 1:
            return common.pop()


@dataclass
class Window:
    title: tuple | None = None
    choices: dict | None = None
    bound: str | None = None
    query_at: float = 0
    deferred: bool = False
    probe_at: float = 0
    missing: float | None = None
    sample: int | None = None

    def observe(self, p, now):
        title = _title(p)
        if not title and self.bound and not (p.get("terminal_title_stripped") or p.get("terminal_title")):
            if self.missing is None:
                self.missing = now
            if now - self.missing < 2:
                return self
        self.missing = None
        if title != self.title:
            return Window(title, query_at=self.query_at, deferred=now < self.query_at)
        return self

    def probe(self, p, screen, choices, stores, now):
        if now < self.probe_at or monotonic() >= now + .2 or self.missing is not None:
            return
        self.probe_at = now + 2
        text = screen(p)
        # An equal-name /resume can change only the screen. Don't reread
        # rollouts for an unchanged, already identified frame.
        sample = hash(text)
        if self.bound and sample == self.sample:
            return
        self.sample = sample
        return _evidence(text, self.title, choices, stores, now + .2)


_lock = threading.Lock()
_windows = {}


def repair(panes, screen):
    # Inbox, feed.open and the last action checks can take overlapping
    # snapshots. Share both the cooldown and ownership of an inferred id.
    unknown = {tid: p for tid, p in panes.items() if p["kind"] == "codex" and not p["agent_session"]}
    with _lock:
        if not unknown:
            _windows.clear()
            return
        from readers import roots
        stores = roots()
        now = monotonic()
        windows = {}
        due = set()
        for tid, p in unknown.items():
            key = tid, p["pane_id"], p["agent_name"], tuple(stores.codex)
            window = _windows.get(key, Window()).observe(p, now)
            _windows[key] = windows[tid] = window
            p["codex_watch"] = True
            if window.title and window.choices is None:
                if now >= window.query_at:
                    due.add(window.title)
                elif window.deferred:
                    p["codex_retry"] = window.query_at
        for key in list(_windows):
            if windows.get(key[0]) is not _windows[key]:
                del _windows[key]

        if due:
            try:
                results = _lookup(stores, due, now + .2)
            except (OSError, sqlite3.Error, ValueError, RecursionError, EOFError, ImportError, zstd.ZstdError):
                results = {}
            for window in windows.values():
                if window.title in due and window.choices is None and now >= window.query_at:
                    window.query_at = now + 2
                    window.deferred = False
                    window.choices = results.get(window.title)

        _assign(panes, windows, screen, stores, now)


def _assign(panes, windows, screen, stores, now):
    taken = set()
    paths = []
    for p in panes.values():
        ref = p["agent_session"]
        if p["kind"] == "codex" and isinstance(ref, dict) and isinstance(ref.get("value"), str):
            if ref.get("kind") == "path":
                paths.append(Path(ref["value"]).name.removesuffix(".zst").removesuffix(".jsonl"))
            else:
                taken.add(ref["value"])
    for window in windows.values():
        for sid in window.choices or ():
            if any(path.endswith(("-" + sid, "_" + sid)) or "-" + sid + "_" in path for path in paths):
                taken.add(sid)
        if window.bound in taken:
            window.bound = None
        elif window.bound:
            taken.add(window.bound)

    # No first-pane-wins rule. Two unbound windows claiming even a
    # single remaining record need evidence tying it to one of them.
    eligible = {tid: {sid: cwd for sid, cwd in w.choices.items() if sid not in taken or sid == w.bound}
                for tid, w in windows.items() if w.choices}
    demand = Counter(sid for tid, choices in eligible.items() if not windows[tid].bound for sid in choices)
    proposals = {}
    for tid, choices in eligible.items():
        w = windows[tid]
        if len(choices) == 1 and w.bound:
            continue
        if len(choices) == 1 and demand[next(iter(choices))] == 1:
            proposals[tid] = next(iter(choices))
        elif choices and (sid := w.probe(panes[tid], screen, choices, stores, now)):
            proposals[tid] = sid
    counts = Counter(proposals.values())
    for tid, sid in proposals.items():
        windows[tid].bound = sid if counts[sid] == 1 else None

    for tid, w in windows.items():
        p = panes[tid]
        if w.bound:
            p["agent_session"] = dict(source="herdr:codex", agent="codex", kind="id", value=w.bound)
            p["project"] = w.choices[w.bound]
        elif eligible.get(tid):
            p["feed_reason"] = "ambiguous"
