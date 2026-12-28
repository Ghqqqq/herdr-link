"""Local, single-threaded Fugato Live. Never part of the phone protocol."""
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
import re
from secrets import token_hex

import crew
import crew_agy
import crews
from crew_live_events import MAX_ENTRIES, clean, fields, job_view, private, result
from crew_live_native import Native, agy_output, native_output
from crew_live_rooms import Rooms
from feed import claude
from feed._files import Log, valid_id
from feed._shared import Display, obj
from history import BAD, title_index


def _round(info):
    return fields(startedAt=info.get("roundAt"), endedAt=info.get("endedAt"), state=info["state"])


def _timed(rows):
    """Undated entries follow their predecessor without acquiring its time."""
    previous = {}
    for row in rows:
        turn = row["round"]
        if "at" in row:
            previous[turn] = row["at"]
        yield (turn, previous.get(turn, -1)), row


def _worker(info):
    # Keep every lifecycle decision from Crew. Some of its public labels can
    # themselves be shortened messages or file names, so filter those too.
    out = info.copy()
    # Crew labels have already lost their source record's visibility flags.
    # Rebuild them only from the locally vetted events and result documents.
    for key in ("question", "summary", "activity", "activityAt"):
        out.pop(key, None)
    for key in ("name", "task", "model", "effort"):
        if key in out:
            out[key] = clean(out[key])
    return out


def _extend(worker, info):
    for name, value in info.items():
        if name == "question":
            if worker["state"] == "waiting":
                worker["question"] = value
        elif name == "role":
            match = re.fullmatch(r"fugato:(?:codex|gemini)-(.+)", value)
            if match and match[1] == "native":
                worker.pop("role", None)
            else:
                worker[name] = match[1] if match else value
        elif name == "queued":
            worker[name] = value and worker["state"] == "running"
        else:
            worker[name] = value


class Live:
    def __init__(self, host, conversation, roots=None):
        if host not in ("claude", "codex", "agy") or not valid_id(conversation):
            raise ValueError("invalid conversation")
        roots = roots or crews.roots()
        self.host, self.conversation = host, conversation
        self.display = Display(roots.home)
        self.reader = crews.open_reader(host, conversation, roots)
        self.cache = crew._Cache()
        self._rooms = []
        self._posts, self._history, self._cursors = {}, {}, {}
        self._revision = self._snapshot = self._sent = None
        for store in self.reader._stores:
            if host == "claude":
                self.reader._claude.capture = lambda agent: Native(agent, self.display)
                self._rooms.append(Rooms(store.root, host, conversation))
            else:
                if host == "codex":
                    store.native.capture = lambda sid, meta: Native(sid, self.display, meta)
                self._rooms.append(Rooms(store.folder, store.host, conversation))

    def close(self):
        self.reader.close()
        self._rooms.clear()
        self._posts.clear()
        self._history.clear()
        self._cursors.clear()
        self.cache.entries.clear()
        self._revision = self._snapshot = self._sent = None

    def _title(self):
        sid = self.conversation
        if self.host == "claude":
            def title(p):
                log = Log(p, sid, None)
                try:
                    return claude.Titles(sid, self.display).lookup(log, log.end)
                finally:
                    log.file.close()
            for path in sorted(self.reader._claude.sessions):
                name = self.cache.read(path.with_suffix(".jsonl"), title)
                if name:
                    return clean(name, 200)
        for store in self.reader._stores:
            if self.host == "codex":
                path = store.root / "session_index.jsonl"
                name = self.cache.read(path, lambda p: title_index(p, p.stat().st_size, self.display).get(sid))
                if name:
                    return clean(name, 200)
            elif self.host == "agy":
                with ExitStack() as stack:
                    files = crew._Files(store.root, stack, self.cache)
                    row = crew_agy._sqlite(files, store.root / "conversation_summaries.db",
                        lambda db: db.execute("select title from conversation_summaries where conversation_id=?",
                                              (sid,)).fetchone())
                    if row:
                        return clean(row[0], 200)

    def _run(self):
        run = self.reader._last.get("run")
        if not run:
            return None
        data = {k: v for k, v in run.items() if k != "criteria"}
        data["goal"] = clean(data["goal"], 8000)
        if self.host == "claude" and self.reader.run_path:
            with ExitStack() as stack:
                files = crew._Files(self.reader.run_root, stack, self.cache)
                def criteria(p):
                    items = {}
                    current = crew._journal(p, files, items)
                    if current and current[0] == self.conversation:
                        return [dict(text=t, state=state) for text, state in items.items() if (t := clean(text))]
                if (items := files.read(self.reader.run_path, criteria)) is not None:
                    data["criteria"] = items
        return data

    def _job(self, files, path, store=None, wanted=None):
        """Recheck private ownership, including when opening one output."""
        plugin = store is not None
        def read(p):
            raw = files.json(p, (8 if plugin else 32) * crew._MB)
            if plugin:
                if not crew_agy._job(raw, p.stem, self.conversation, self.display, False, store.host):
                    return
                return job_view(raw, self.display, plugin=True, wanted=wanted)
            if raw.get("id") != p.stem or raw.get("sessionId") != self.conversation:
                return
            side = {}
            if files.stamp(sidecar):
                side = files.json(sidecar)
                if side.get("sessionId", self.conversation) != self.conversation or side.get("jobId", p.stem) != p.stem:
                    side = {}
            return job_view(raw, self.display, sidecar=side, wanted=wanted)
        if not path:
            return
        sidecar = path.with_suffix(".result.json")
        if wanted:
            return read(path)
        stamp = files.stamp(path)
        if stamp and not plugin:
            stamp = stamp, files.stamp(sidecar)
        return self.cache.cached(path, stamp, read)

    def _chain(self, worker, chain, history):
        turns = []
        totals, changed = {}, {}
        for index, job in enumerate(chain, worker["round"] - len(chain) + 1):
            info = job.view(self.reader._clock)
            turn = _round(info)
            if verdict := crew._verdict(job, self.reader.verdicts):
                turn["verdict"] = verdict
            turns.append(turn)
            root = job.root or job.path.parents[3]
            files = self._files[root]
            if job.root:
                path = root / "crew" / self.conversation / "jobs" / (job.id + ".json")
                def indexed(p):
                    data = files.json(p, 65536)
                    if not private(data) and crew._v1(data, self.conversation) and data.get("jobId") == p.stem:
                        return fields(role=clean(data.get("role"), 120),
                                      folder=clean(self.display.path(data.get("workspaceRoot")), 1024),
                                      queued=data["status"] == "queued" if "status" in data else None)
                if index == worker["round"]:
                    _extend(worker, files.read(path, indexed) or {})
            view = self._job(files, job.path)
            if not view:
                continue
            history.append((view, index, job.path, None))
            if "summary" in view.info:
                worker["summary"] = view.info["summary"]
            for key in ("commands", "failedCommands", "tokensIn", "tokensOut"):
                if key in view.info:
                    totals[key] = totals.get(key, 0) + view.info[key]
            for f in view.info.get("files", []):
                changed[f["path"]] = f
            if index == worker["round"]:
                _extend(worker, view.info)
        worker.update(totals, rounds=turns)
        if changed:
            worker["files"] = list(changed.values())[:200]

    def _doing(self, worker):
        """There is room for the command itself, not only for the name of its program as on the phone."""
        if worker["state"] in ("running", "waiting"):
            last, latest = None, -1
            for view, number, *_ in self._history[worker["id"]]:
                for (turn, at), row in _timed(view.rows.values()):
                    if (number or turn) != worker["round"] or at < latest:
                        continue
                    if row["kind"] in ("command", "message", "tool", "edit"):
                        last, latest = row, at
                if (number or worker["round"]) == worker["round"] and view.current:
                    last = view.current
            if last and last["kind"] == "command" and worker["state"] == "running":
                worker["activity"] = last["text"].strip().split("\n")[0][:300]
            elif last:
                worker["activity"] = crew._label(last["kind"], last["text"])
            if last and last.get("at"):
                worker["activityAt"] = last["at"]
        return worker

    def _one(self, info):
        worker = _worker(info)
        ident = worker["id"]
        source = self.reader._sources[ident]
        history = self._history[ident] = []
        if isinstance(source, list):
            self._chain(worker, source, history)
            return worker
        view = None
        if isinstance(source, Path):
            log = self.reader._claude.logs[source]
            view = log.capture
            path = source
            meta = source.with_suffix(".meta.json")
            def metadata(p):
                data = crew._json(p)
                if private(data):
                    return
                return fields(role=clean(data.get("agentType"), 100),
                              parent=data.get("parentAgentId") if valid_id(data.get("parentAgentId")) else None)
            worker.update(self.cache.read(meta, metadata) or {})
        elif self.host == "codex" and ident in source.threads:
            log = source.native.logs.get(ident)
            if log:
                view = log.capture
                path = log.file
                if log.parent != self.conversation:
                    worker["parent"] = log.parent
                parent = source.native.logs.get(log.parent)
                sent = parent and parent.capture.sent.get(ident)
                if sent and sent[2] == worker["round"] and "brief" not in view.info:
                    worker["brief"] = sent[0]
                    brief = Native(ident, self.display)
                    brief.emit(("sent", sent[2]), "brief", sent[0], sent[1], sent[2])
                    history.append((brief, None, None, None))
        else:
            files = self._files[source.root]
            prefix, _, key = ident.removeprefix("fugato:").partition("-")
            if prefix == "job":
                path = source.folder / "jobs" / (key + ".json")
                view = self._job(files, path, source)
            elif prefix == "agy":
                path = source.root / "conversations" / (key + ".db")
                stamp = files.stamp(path)
                cached = self.cache.entries.get(path)
                if cached and stamp and cached[0][0][0] == stamp[0] and cached[1]:
                    native = cached[1]
                else:
                    native = Native(key, self.display)
                view = crew_agy._sqlite(files, path, native.trajectory)
        rounds = {}
        if view:
            history.append((view, None, path, source))
            _extend(worker, view.info)
            if isinstance(view, Native) and "summary" in info:
                summary = clean(info["summary"])
                if summary and any(r["kind"] in ("report", "message") and r["text"].startswith(summary)
                                   for r in view.rows.values()):
                    worker["summary"] = summary
            rounds = view.rounds.copy()
        latest = _round(worker)
        if "verdict" in worker:
            latest["verdict"] = worker["verdict"]
        rounds[worker["round"]] = latest
        worker["rounds"] = [rounds[k] for k in sorted(rounds)]
        return worker

    def _update(self):
        reader = self.reader
        reader.poll()
        rooms, self._posts = {}, {}
        for store in self._rooms:
            for ident, room in store.poll().items():
                if ident not in rooms:
                    rooms[ident] = room
                    self._posts[ident] = store.logs[ident]
        title = self._title()
        # An append can change just a plan, output or option. The phone's
        # unchanged summary alone is insufficient to decide whether to parse.
        if self.host == "claude":
            stamps = [s.version for s in reader._stores], [l.stamp for l in reader._claude.logs.values()]
        else:
            stamps = [s.cache.revision for s in reader._stores]
            if self.host == "codex":
                stamps.extend(l.stamp for s in reader._stores for l in s.native.logs.values())
        revision = (reader.workers, stamps, rooms, title)
        if revision == self._revision:
            return
        self._history = {}
        with ExitStack() as stack:
            roots = {store.root for store in reader._stores}
            self._files = {root: crew._Files(root, stack, self.cache) for root in roots}
            workers = [self._doing(self._one(w)) for w in reader.workers]
            self._files = {}
        tokens = [w["tokens"] for w in workers if "tokens" in w]
        snapshot = dict(host=self.host, conversation=self.conversation, run=self._run(),
                        workers=workers, rooms=list(rooms.values()), tokens=sum(tokens) if tokens else None)
        if title:
            snapshot["title"] = title
        self._snapshot, self._revision = snapshot, revision
        for key in self._cursors.keys() - self._history.keys() - rooms.keys():
            del self._cursors[key]
        if len(self.cache.entries) > 1024 + 4 * len(workers):
            self.cache.entries.clear()

    def poll(self):
        self._update()
        if self._snapshot != self._sent:
            self._sent = self._snapshot
            return deepcopy(self._sent)

    def _delta(self, ident, cursor, rows, key="id"):
        # Cursors are opaque. A changed in-flight row is an upsert. If the
        # old order is no longer a prefix, the UI must replace its window.
        before, old = self._cursors.get(ident, (None, {}))
        current = {r[key]: r for r in rows}
        reset = cursor is not None and (cursor != before or list(old) != list(current)[:len(old)])
        fresh = list(current.values()) if reset or cursor is None else [
            row for k, row in current.items() if row != old.get(k)]
        token = token_hex(12) if fresh or reset or not before else before
        if ident in self._history or ident in self._posts:
            self._cursors[ident] = token, current
        return {"cursor": token, "reset": reset, "entries" if key == "id" else "posts": deepcopy(fresh)}

    def log(self, worker_id, cursor=None):
        self._update()
        rows = []
        for view, number, _, _ in self._history.get(worker_id, ()):
            for item in view.rows.values():
                rows.append(dict(item, round=number) if number else item)
        # Question history is stored separately. Merge by time within a round.
        rows = [row for _, row in sorted(_timed(rows), key=lambda pair: pair[0])]
        return self._delta(worker_id, cursor, rows[-MAX_ENTRIES:])

    def room(self, room_id, cursor=None):
        self._update()
        log = self._posts.get(room_id)
        return self._delta(room_id, cursor, log.posts if log else [], "number")

    def output(self, worker_id, entry_id):
        self._update()
        for view, number, path, store in self._history.get(worker_id, ()):
            if entry_id not in view.refs or not path:
                continue
            ref = view.refs[entry_id]
            try:
                with ExitStack() as stack:
                    if number or path.suffix == ".json":
                        root = path.parents[3] if number else store.root
                        files = crew._Files(root, stack)
                        return self._job(files, path, store, entry_id) or result()
                    if self.host == "agy":
                        files = crew._Files(store.root, stack, crew._Cache())
                        return crew_agy._sqlite(files, path, lambda db: agy_output(
                            db, self.display, view.ident, ref)) or result()
                    if self.host == "claude":
                        root, sid, agent = path.parents[4], self.conversation, worker_id
                        log = self.reader._claude.logs[path]
                    else:
                        root, sid, agent = store.root, worker_id, None
                        log = store.native.logs[worker_id]
                    files = crew._Files(root, stack)
                    if files.stamp(path) == log.stamp:
                        with files.open(path, 256 * crew._MB) as stream:
                            return native_output(stream, ref, self.display, sid, agent)
            except BAD:
                break
        return result()
