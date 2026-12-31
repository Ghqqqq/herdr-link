"""Recover Codex daemon sessions on Herdr's snapshot threads, before publishing identities."""
from collections import Counter
from compression import zstd
from contextlib import closing
from dataclasses import dataclass, replace
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from time import monotonic
import unicodedata
from unicodedata import normalize


def _nfc(text):
    return normalize("NFC", text) if isinstance(text, str) else ""


def caption(title):
    # The spinner while it works, and the two marks that alternate while it asks.
    return re.sub(r"^(?:[\u2800-\u28ff] )?(?:\[ [.!] \] Action Required(?: \| |$))?", "", _nfc(title))


def plain_preview(text):
    # The TUI flattens Markdown before showing a temporary title. Use this
    # approximation only to veto a match, never to authorize one.
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text[:2000])
    text = re.sub(r"(?m)^\s*(?:#+ |[-+*] |\d+\. |> )", "", text)
    return " ".join(re.sub(r"[*_`]", "", text).split())


def _rendered(name):
    name = _nfc(name)
    if len(name) <= 24:
        return name
    if name.isascii():
        return name[:21] + "..."
    # Python 3.14 cannot safely count joined glyphs.
    if hasattr(unicodedata, "iter_graphemes"):
        parts = list(unicodedata.iter_graphemes(name))
        return name[:parts[21].start] + "..." if len(parts) > 24 else name


def _could_render(name, folder):
    name, folder = _nfc(name), _nfc(folder)
    return folder == name or (folder.endswith("...") and len(folder) >= 24 and name.startswith(folder[:-3]))


def folder_match(cwd, folder):
    """True: confirmed match. False: mismatch. None: unmeasurable on this Python."""
    if not folder.strip() or folder.endswith("…") or not os.path.isabs(cwd):
        return False
    path = Path(os.path.normpath(cwd))
    rendered = _rendered(path.name)
    if rendered == folder:
        return True
    unknown = rendered is None and _could_render(path.name, folder)
    parents = [(_rendered(p.name), p.name) for p in path.parents]
    if any(r == folder or (r is None and _could_render(n, folder)) for r, n in parents):
        from herdr import repository
        root = repository(path)
        if root:
            r = _rendered(root.name)
            if r == folder:
                return True
            if r is None and _could_render(root.name, folder):
                return None
    return None if unknown else False


def folder_matches(cwd, folder):
    return folder_match(cwd, folder) is True


def _title(p, *, exact=True):
    title = caption(p.get("terminal_title_stripped") or p.get("terminal_title"))
    name, _, folder = title.rpartition(" | ")
    if name.strip() and not exact:
        return name, folder
    if not exact and ("…" in title or title.endswith("...")):
        return title, ""
    if (name.strip() and folder.strip() and "/" not in folder
            and "…" not in title and not name.endswith("...") and (not folder.endswith("...") or len(folder) >= 24)):
        return name, folder


def observed_title(p):
    return _title(p, exact=False)


def _user(row):
    source = row.get("source")
    return (not row.get("archived") and row.get("thread_source", "user") == "user"
            and not any(row.get(k) for k in ("agent_path", "agent_nickname", "parent_thread_id"))
            and source not in ("subagent", "exec", "workflow", "sdk")
            and not (isinstance(source, dict) and "subagent" in source)
            and not (isinstance(source, str) and '"subagent"' in source))


@lru_cache(maxsize=16)
def _database(root, directory_stamp):
    # The suffix is a schema version. A stale pre-migration database must
    # never win, even if the newest one cannot currently be opened.
    versions = {int(m[1]): p for p in root.glob("state_*.sqlite")
                if (m := re.fullmatch(r"state_([0-9]+)\.sqlite", p.name))}
    return versions[max(versions)] if versions else None


def _stamp(path):
    try:
        st = os.lstat(path)
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
    except OSError:
        return None


def _generation(root):
    directory = _stamp(root)
    if not directory:
        return
    db = _database(root, directory)
    return (db, db and _stamp(db), db and _stamp(str(db) + "-wal"),
            _stamp(str(root) + "/session_index.jsonl"))


_reported_columns = set()


def _note_columns(path, missing):
    key = path, _stamp(path), tuple(sorted(missing))
    if key not in _reported_columns:
        if len(_reported_columns) >= 32:
            _reported_columns.clear()
        _reported_columns.add(key)
        import trouble
        trouble.health("codex", "unknown", "send", "columns", key[2])


def _threads(root, names, deadline, *, focus=False):
    path = _database(root, _stamp(root))
    if not path:
        raise FileNotFoundError()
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
        required = {"id", "name", "cwd", "archived", "thread_source"}
        if not required <= columns:
            _note_columns(path, ("threads",) if not columns else required - columns)
            raise sqlite3.DatabaseError()
        if focus:
            # A parked namesake can be resumed without a notification. Include
            # unnamed first messages and archived rows, even outside the picker.
            preview = "first_user_message" if "first_user_message" in columns else "title"
            if preview not in columns:
                _note_columns(path, ("first_user_message", "title"))
                raise sqlite3.DatabaseError()
            for sid, name, cwd, first in db.execute(
                    f"select id, name, cwd, case when coalesce(name,'')='' then substr({preview},1,2000) end from threads"):
                label = " ".join(_nfc(name or first).split())
                if label in names or not name and plain_preview(_nfc(first)) in names:
                    yield sid, label, cwd
            return
        fields = ["id", "name", "cwd"] + [k for k in ("source", "agent_path", "agent_nickname")
                                          if k in columns]
        sql = ("select " + ",".join(fields) + " from threads "
               "where archived=0 and thread_source='user' and name is not null")
        for values in db.execute(sql):
            if _nfc(values[1]) in names and _user(dict(zip(fields, values))):
                yield values[:3]


def unique_saved(sid, name, cwd, folder):
    """Only a complete, current read can rule out a silent /resume."""
    from readers import roots
    deadline = monotonic() + .2
    found = False
    try:
        stores = roots()
        for root in stores.codex:
            before = _generation(root)
            if not before:
                return False
            for other, label, path in _threads(root, {name}, deadline, focus=True):
                if not isinstance(path, str) or not os.path.isabs(path):
                    return False
                if other == sid:
                    if label != name or _nfc(os.path.normpath(path)) != _nfc(os.path.normpath(cwd)):
                        return False
                    found = True
                elif folder_matches(path, folder):
                    return False
            # A rename or a new rollout can reach the index before SQLite.
            if before[-1]:
                incomplete = set()
                for _, _, path in _index(root, {name}, stores, deadline, incomplete, exclude=sid):
                    if not isinstance(path, str) or not os.path.isabs(path) or folder_matches(path, folder):
                        return False
                if incomplete:
                    return False
            if before != _generation(root):
                return False
    except (OSError, ValueError, sqlite3.Error, RecursionError, EOFError, ImportError, zstd.ZstdError):
        return False
    return found and monotonic() < deadline


def _leaf(roots, sid):
    # Use the feed's id, session_meta, continuation and path checks. In
    # particular never open arbitrary rollout_path values supplied by SQLite.
    from feed._files import resolve
    return resolve("codex", dict(kind="id", value=sid), roots)[-1][0]


def _index(root, names, roots, deadline, incomplete, *, exclude=None):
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
        if exclude:
            if sid == exclude:
                continue
            name = " ".join(name.split())
        if name not in names:
            continue
        if monotonic() >= deadline:
            raise TimeoutError()
        try:
            path = _leaf(roots, sid)
        except FeedUnavailable as exc:
            if exc.reason == "ambiguous":
                raise ValueError() from exc
            # A rollout can become readable without changing the index.
            incomplete.add(name)
            continue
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
    incomplete = set()
    for root in roots.codex:
        if not root.exists():
            continue
        try:
            rows = list(_threads(root, names, deadline))
        except (OSError, sqlite3.Error):
            if monotonic() >= deadline:
                raise TimeoutError()
            rows = _index(root, names, roots, deadline, incomplete)
        for sid, name, cwd in rows:
            name = _nfc(name)
            if (name not in names or not isinstance(cwd, str) or not cwd.startswith("/")
                    or ".." in cwd.split("/") or re.search(r"[\x00-\x1f\ud800-\udfff]", cwd)
                    or not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", sid)):
                continue
            cwd = os.path.normpath(cwd)
            for title in titles:
                if title[0] != name or not folder_matches(cwd, title[1]):
                    continue
                if sid in result[title] and result[title][sid] != cwd:
                    raise ValueError()
                result[title][sid] = cwd
    if monotonic() >= deadline:
        raise TimeoutError()
    return result, incomplete


def _spoken(text):
    """What the messages on the screen begin with, by speaker. The composer below them is no
    message, and the other lines of a draft in it are indented, whatever they begin with."""
    lines = [line for line in _nfc(text).splitlines() if line.strip().startswith(("• ", "› ")) or line.strip() == "›"]
    edge = min((len(line) - len(line.lstrip()) for line in lines), default=0)
    lines = [line.strip() for line in lines if len(line) - len(line.lstrip()) == edge]
    composer = max((i for i, line in enumerate(lines) if line[0] == "›"), default=len(lines))
    return {("assistant" if line[0] == "•" else "user", line[2:].strip()) for line in lines[:composer]}


def _evidence(text, title, choices, roots, deadline, incomplete=False):
    return _proof(text, title, choices, roots, deadline, incomplete)[0]


def _proof(text, title, choices, roots, deadline, incomplete=False):
    """The id by an exact status path or a complete recent message, never recency alone,
    and all ids whose folder stands in the status line."""
    nothing = None, ()
    # An unreadable namesake can share both the status path and the messages.
    if incomplete or not text or monotonic() >= deadline:
        return nothing
    try:
        from history import BAD, Display, codex_log
        from prompts import codex_status_row
    except ImportError:
        return nothing

    rows = [line.strip() for line in _nfc(text).rstrip().splitlines()]
    # Shortcuts and warnings occupy a separate row below the status.
    if rows and codex_status_row(rows[-1]):
        rows.pop()
    # Codex can wrap the status line across several terminal rows.
    display = Display(roots.home)
    footers = [sep.join(rows[i:]).rstrip() for i in range(max(0, len(rows)-6), len(rows))
               if re.match(r"^(?:GPT-\d|o[134]\b)", rows[i], re.I) for sep in ("", " ")]
    paths = {sid for sid, cwd in choices.items() if any(
        footer.endswith(" · " + _nfc(path) + " · " + title[0])
        for footer in footers for path in (cwd, display.path(cwd)))}
    nothing = None, paths
    if len(paths) == 1:
        return *paths, paths
    if any(_nfc(os.path.basename(cwd)) != title[1] for cwd in choices.values()):
        return nothing  # a project label or clipped folder needs an independent path
    # A draft in the last composer is not evidence. A common question in
    # several rollouts must not mask a distinguishing answer, or vice versa.
    messages = _spoken(text)
    matches = {}
    for sid in paths or choices:
        if not messages or monotonic() >= deadline:
            return nothing
        try:
            path = _leaf(roots, sid)
            segment = codex_log(path, path.stat().st_size, display)
        except BAD:
            return nothing
        if not segment:
            return nothing
        for _, _, role, message in segment.messages[-2:]:
            line = _nfc(message).strip()
            if len(line) >= 12 and (role, line) in messages and line != title[0] and "[已隐藏]" not in line:
                matches.setdefault((role, line), set()).add(sid)
    if matches and monotonic() < deadline:
        common = set.intersection(*matches.values())
        if len(common) == 1:
            return common.pop(), paths
    return nothing


@dataclass
class Window:
    title: tuple | None = None
    choices: dict | None = None
    incomplete: bool = False
    bound: str | None = None
    query_at: float = 0
    deferred: bool = False
    probe_at: float = 0
    missing: float | None = None
    sample: int | None = None
    generation: tuple | None = None
    # A new conversation is named twice before it has an id: with its first
    # message at once, and with a title of Codex's own some seconds later.
    # None until the first look.
    fresh: bool | None = None

    def observe(self, p, now):
        title = _title(p)
        if observed_title(p):
            self.fresh = bool(self.fresh) and not self.bound
        elif self.fresh is None or p.get("terminal_title_stripped") or p.get("terminal_title"):
            self.fresh = True  # just the folder
        if not title and self.bound and not (p.get("terminal_title_stripped") or p.get("terminal_title")):
            if self.missing is None:
                self.missing = now
            if now - self.missing < 2:
                return self
        self.missing = None
        if title != self.title:
            return Window(title, query_at=self.query_at, deferred=now < self.query_at, fresh=self.fresh)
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
        if sid := _evidence(text, self.title, choices, stores, now + .2, self.incomplete):
            self.sample = sample
            return sid


_lock = threading.Lock()
_windows = {}
# What Codex's own server says a window shows, by terminal.
_claims = {}


@dataclass(frozen=True)
class Claim:
    group: int  # the foreground process it was said of
    sid: str | None  # None: no longer the one in its arguments
    cwd: str = ""
    title: str = ""
    until: float | None = None  # None while the server follows this window


def claim(tid, group, sid, cwd, title):
    if group and sid:
        _claims[tid] = Claim(group, sid, cwd, caption(title))


def release(tid):
    """The connection is gone. Give it time to come back, then ask the title."""
    if (old := _claims.get(tid)) and old.sid and old.until is None:
        _claims[tid] = replace(old, until=monotonic() + 20)


def leave(tid, group, sid, *, ambiguous=""):
    """The window shows another conversation than sid, or there are two like it."""
    old = _claims.get(tid)
    if group and (not old or old.group != group or old.sid in (None, sid)):
        _claims[tid] = Claim(group, None, title=ambiguous)


def _claimed(p):
    """None: nobody said. False: it has left the conversation it was started with."""
    known = _claims.get(p["terminal_id"])
    if known and p.get("argv_group") == known.group:
        same = caption(p.get("terminal_title_stripped") or p.get("terminal_title")) == known.title
        if not known.sid or known.until is not None and not same:
            return False
        if known.until is None or monotonic() < known.until:
            # A new title while the server still looks into it: nobody types meanwhile.
            p["codex_moving"] = not same
            return known
        # The replacement expired, but this process already left its resume id.
        if known.sid != (p.get("argv_session") or {}).get("value"):
            return False


@lru_cache(maxsize=1)
def _stores(roots, home, codex, override):
    return roots()


def repair(panes, screen):
    # Inbox, feed.open and the last action checks can take overlapping
    # snapshots. Share both the cooldown and ownership of an inferred id.
    unknown = {}
    titles = Counter(caption(p.get("terminal_title_stripped") or p.get("terminal_title"))
                     for p in panes.values() if p["kind"] == "codex")
    for tid in _claims.keys() - panes.keys():
        _claims.pop(tid, None)
    for tid, p in panes.items():
        if p["kind"] != "codex":
            continue
        if titles[caption(p.get("terminal_title_stripped") or p.get("terminal_title"))] > 1:
            p["codex_competing"] = True
        if p["agent_session"] and not p.get("argv_session"):
            continue
        if known := _claimed(p):
            p["codex_watch"] = p["codex_claimed"] = True
            p["agent_session"] = dict(source="herdr:codex", agent="codex", kind="id", value=known.sid)
            p["project"] = known.cwd or p["project"]
        elif not p["agent_session"] or known is False:
            p["agent_session"] = None
            old = _claims.get(tid)
            if (known is False and old and not old.sid and old.title
                    and old.title == caption(p.get("terminal_title_stripped") or p.get("terminal_title"))):
                # A loaded rival may have no saved name yet.
                p["codex_watch"] = True
                p["feed_reason"] = "ambiguous"
                p["codex_pending"] = observed_title(p)
                continue
            unknown[tid] = p
    with _lock:
        if not unknown:
            _windows.clear()
            return
        from readers import roots
        stores = _stores(roots, os.getenv("HOME"), os.getenv("CODEX_HOME"), os.getenv("HERDR_LINK_CODEX_ROOTS"))
        paths = tuple(stores.codex)
        generation = tuple(map(_generation, paths))
        now = monotonic()
        windows = {}
        due = set()
        for tid, p in unknown.items():
            key = tid, p["pane_id"], p["agent_name"], paths, p.get("argv_group"), p.get("foreground_cwd") or p.get("cwd")
            window = (_windows.get(key) or Window()).observe(p, now)
            _windows[key] = windows[tid] = window
            p["codex_watch"] = True
            changed = window.generation is not None and window.generation != generation
            if window.title and (not window.choices or window.incomplete or changed):
                if now >= window.query_at or changed:
                    due.add(window.title)
                elif window.deferred:
                    p["codex_retry"] = window.query_at
        for key in list(_windows):
            if windows.get(key[0]) is not _windows[key]:
                del _windows[key]

        if due:
            try:
                results, incomplete = _lookup(stores, due, now + .2)
            except (OSError, sqlite3.Error, ValueError, RecursionError, EOFError, ImportError, zstd.ZstdError):
                results, incomplete = {}, set()
            for window in windows.values():
                if window.title in due:
                    window.query_at = now + 2
                    window.deferred = False
                    window.generation = generation
                    choices = results.get(window.title)
                    partial = window.title[0] in incomplete
                    if choices != window.choices or partial != window.incomplete:
                        window.bound = window.sample = None
                        window.probe_at = 0
                        window.choices = choices
                        window.incomplete = partial

        _assign(panes, windows, screen, stores, now)


def _assign(panes, windows, screen, stores, now):
    taken = set()
    claimed = set()
    paths = []
    for p in panes.values():
        ref = p["agent_session"]
        if p["kind"] == "codex" and isinstance(ref, dict) and isinstance(ref.get("value"), str):
            if ref.get("kind") == "path":
                paths.append(Path(ref["value"]).name.removesuffix(".zst").removesuffix(".jsonl"))
            else:
                taken.add(ref["value"])
                if p.get("codex_claimed"):
                    claimed.add(ref["value"])
    for window in windows.values():
        for sid in window.choices or ():
            if any(path.endswith(("-" + sid, "_" + sid)) or "-" + sid + "_" in path for path in paths):
                taken.add(sid)

    # Only authoritative ids are reserved. Two inferred windows can swap
    # conversations, so compare all proposals before publishing either.
    eligible = {tid: {sid: cwd for sid, cwd in w.choices.items() if sid not in taken}
                for tid, w in windows.items() if w.choices}
    demand = Counter(sid for choices in eligible.values() for sid in choices)
    proposals = {}
    for tid, choices in eligible.items():
        w = windows[tid]
        p = panes[tid]
        cwd = p.get("foreground_cwd") or p.get("cwd") or ""
        local = folder_matches(cwd, w.title[1])
        if local or not claimed.isdisjoint(w.choices):
            # Two panes can show the same conversation. Removing an occupied
            # id must not make the last namesake look unique.
            choices = eligible[tid] = w.choices
        if w.bound not in choices:
            w.bound = w.sample = None
        if w.incomplete:
            continue
        if (len(choices) == 1 and demand[next(iter(choices))] == 1
                and (not local or _nfc(os.path.normpath(cwd)) == _nfc(next(iter(choices.values()))))
                and _nfc(os.path.basename(next(iter(choices.values())))) == w.title[1]):
            proposals[tid] = next(iter(choices))
        elif choices and (sid := w.probe(panes[tid], screen, choices, stores, now) or w.bound):
            proposals[tid] = sid
    counts = Counter(proposals.values())
    for tid, sid in proposals.items():
        windows[tid].bound = sid if counts[sid] == 1 and sid not in taken else None

    for tid, w in windows.items():
        p = panes[tid]
        if w.bound:
            p["agent_session"] = dict(source="herdr:codex", agent="codex", kind="id", value=w.bound)
            p["project"] = w.choices[w.bound]
            if (w.incomplete or len(eligible[tid]) > 1 or demand[w.bound] > 1
                    or _nfc(os.path.basename(p["project"])) != w.title[1]):
                p["codex_choices"] = eligible[tid]
                p["codex_incomplete"] = w.incomplete
        elif observed := w.title or observed_title(p):
            # Even a clipped name rules out an unnamed startup, but cannot bind an id.
            if not w.fresh:
                p["codex_pending"] = observed
            if w.choices:
                p["feed_reason"] = "ambiguous"


def _said(roots, sid):
    from history import Display, codex_log
    path = _leaf(roots, sid)
    segment = codex_log(path, path.stat().st_size, Display(roots.home))
    return {(role, line) for _, _, role, message in segment.messages if len(line := _nfc(message).strip()) >= 12}


def shows(p, sid, view):
    """Does the window still show this conversation? None when nothing proves either.

    Herdr keeps the last id until the next message, so before a delayed write the title is asked.
    Only another conversation is a reason to stop. A title that is new or not saved yet is none."""
    from readers import roots
    title = _title(p)
    if not title:
        return None
    try:
        deadline = monotonic() + .2
        stores = roots()
        found, incomplete = _lookup(stores, {title}, deadline)
        choices = found.get(title) or {}
        if not choices or title[0] in incomplete:
            return None
        if sid not in choices:
            return False
        if len(choices) == 1 and not p.get("codex_competing") and _nfc(os.path.basename(choices[sid])) == title[1]:
            # Also rule out an unnamed thread showing its first message.
            return unique_saved(sid, title[0], choices[sid], title[1]) or None
        seen = _evidence(view.text, title, choices, stores, deadline)
        return seen == sid if seen else None
    except (OSError, sqlite3.Error, ValueError, RecursionError, EOFError, ImportError, zstd.ZstdError):
        return None


def namesake(p, sid, screen):
    """The other conversation of this title that the window proves to show, or None."""
    from readers import roots
    title = _title(p)
    if not title:
        return
    try:
        deadline = monotonic() + .4
        stores = _stores(roots, os.getenv("HOME"), os.getenv("CODEX_HOME"), os.getenv("HERDR_LINK_CODEX_ROOTS"))
        found, incomplete = _lookup(stores, {title}, deadline)
        choices = found.get(title) or {}
        if len(choices) < 2 or title[0] in incomplete:
            return
        text = screen(p, bottom=True).text
        shown, there = _proof(text, title, choices, stores, deadline)
        if there and sid in choices and sid not in there:
            return shown or min(there)  # the folder in the status line is another one
        if not shown or shown == sid:
            return
        # What both have said proves nothing, nor does it when something of the wanted one stands there as well.
        seen = _spoken(text)
        wanted, other = (_said(stores, s) for s in (sid, shown))
        if seen & (wanted - other) or seen & wanted and not seen & (other - wanted):
            return
    except Exception:
        return  # no proof of anything
    return shown


def confirm(p, view):
    """Check the caller's fresh Screen or plain text without another pane read.

    An unresolved window is addressed by title and foreground group.
    Only a contested inferred id requires evidence from the live frame.
    """
    from wire import require
    if choices := p.get("codex_choices"):
        from readers import roots
        title = _title(p)
        text = view if isinstance(view, str) else getattr(view, "text", "")
        require(title and _evidence(text, title, choices, roots(), monotonic() + .2, p.get("codex_incomplete"))
                == p["agent_session"]["value"], "changed")
