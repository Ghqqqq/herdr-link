"""Codex daemon window identities. All stores, panes and screens are invented."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import arbiter
import codex_sessions as sessions
from crews import session_id
import herdr
from run_feed import append, item, meta, ref
from run_history import listing
from run_worker import fixture, pane, TID, OTHER, NEW, stamp


def window(title="Find peaches | grove", tid=TID):
    return dict(pane(tid), agent_session=None, terminal_title_stripped=title,
                cwd="/launch/site", foreground_cwd="/launch/site")


def store(root, sid, name="Find peaches", cwd="/garden/grove", *, version=5, **fields):
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"state_{version}.sqlite"
    data = dict(id=sid, name=name, cwd=str(cwd), archived=0, thread_source="user", source="cli",
                agent_path=None, agent_nickname=None, updated_at=1, title="A different first message")
    data.update(fields)
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.execute("create table if not exists threads(id primary key, name, cwd, archived, thread_source, "
                   "source, agent_path, agent_nickname, updated_at, title)")
        db.execute("insert or replace into threads values(?,?,?,?,?,?,?,?,?,?)", tuple(data.values()))
    return path


def rollout(root, sid, cwd="/garden/grove", *, name="Find peaches", reply=None, effort="low", **fields):
    path = root / "sessions/2031/02/03" / f"rollout-date-{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    append(path, meta(sid, cwd=str(cwd), **fields),
           dict(type="turn_context", payload=dict(model="gpt-6.3-astra", effort=effort)),
           item("UserMessage", "start", content="Which fruit is ripe?"),
           item("AgentMessage", "reply", content=reply or f"Look in section {sid} for ripe peaches."))
    append(root / "session_index.jsonl", dict(id=sid, thread_name=name, updated_at=1))
    return path


class Resolver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "test-store"
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.root),
                                     HERDR_LINK_SHARED=str(self.home / "shared"), HERDR_LINK_CODEX_ROOTS=""))
        self.enterContext(patch.object(herdr, "HOME", self.home))
        self.enterContext(patch.object(herdr, "_seen", {}))
        self.enterContext(patch.object(sessions, "_windows", {}))
        self.enterContext(patch.object(sessions, "_claims", {}))
        self.now = 100
        self.enterContext(patch.object(sessions, "monotonic", lambda: self.now))
        self.enterContext(patch.object(herdr, "api", self.api))
        self.panes = {TID: window()}
        self.screens = {}
        self.argv = {}

    def api(self, method, **kwargs):
        if method == "session.snapshot":
            return dict(snapshot=dict(panes=deepcopy(list(self.panes.values()))))
        pid = kwargs["pane_id"]
        tid = next(tid for tid, p in self.panes.items() if p["pane_id"] == pid)
        if method == "pane.process_info":
            return dict(process_info=dict(foreground_processes=[dict(argv=self.argv.get(tid, ["codex"]))]))
        self.assertEqual(method, "pane.read")
        return dict(read=dict(text=self.screens.get(tid, ""), format="ansi"))

    def current(self, title=None):
        if title is not None:
            self.panes[TID]["terminal_title_stripped"] = title
        return herdr.resolve(TID)

    def test_latest_exact_unicode_folder(self):
        name = "Pêches | été"
        cwd = "/orchard/île"
        store(self.root, "stale", name, cwd, version=9)
        db = store(self.root, "fresh", name, cwd, version=10)
        store(self.root, "other", name, "/orchard/Île", version=10)
        store(self.root, "case", name.lower(), cwd, version=10)
        store(self.root, "extra", name + " ", cwd, version=10)
        store(self.root, "notname", "Other", cwd, version=10, title=name)
        self.panes[TID]["terminal_title"] = "⠙ Pe\u0302ches | e\u0301te\u0301 | i\u0302le"
        with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
            p = self.current("")
        self.assertIn(db.as_uri() + "?mode=ro", connect.call_args.args[0])
        self.assertTrue(connect.call_args.kwargs["uri"])
        self.assertEqual(p["project"], cwd)
        self.assertEqual(herdr.session_ref(p), ref("codex", "fresh"))
        self.assertEqual(session_id(p), ("codex", "fresh"))
        self.assertEqual(herdr.project_labels(p)["folder"], "île")
        self.assertEqual(herdr.recipient(p), herdr.recipient(dict(p, agent_session=ref("codex", "fresh"))))

    def test_never_prefix_guess_or_take_wrong_folder(self):
        store(self.root, "long", "Find peaches around the grove")
        store(self.root, "other", cwd="/grove/farm")
        store(self.root, "cut", "Find peaches…")
        store(self.root, "bad", cwd="relative/grove")
        store(self.root, "archived", archived=1)
        store(self.root, "child", thread_source="subagent")
        store(self.root, "nickname", agent_nickname="Sprout")
        store(self.root, "path", agent_path="/root/sprout")
        store(self.root, "auto", source='{"subagent":{"thread_spawn":{}}}')
        for title in ("Find peaches | grove", "Find peaches… | grove", "Find peaches... | grove",
                      "Find peaches | Grove", "grove", "Find peaches", " | grove"):
            self.now += 3
            self.assertIsNone(self.current(title)["agent_session"])

    def test_the_word_of_the_server(self):
        store(self.root, "older", name="Find pears")
        self.argv[TID] = ["codex", "resume", "00000000-0000-0000-0000-000000000001"]
        def info(method, **kwargs):
            got = self.api(method, **kwargs)
            if method == "pane.process_info":
                got["process_info"].update(foreground_process_group_id=7, shell_pid=3)
            return got
        with patch.object(herdr, "api", info):
            def value(title):
                p = self.current(title)
                return (p["agent_session"] or {}).get("value"), p.get("codex_moving"), p["project"]
            started = value("Find peaches | grove")[0]
            self.assertTrue(started.endswith("1"))
            sessions.claim(TID, 7, "new", "/garden/shed", "⠋ Find plums | shed")
            self.assertEqual(value("[ ! ] Action Required | Find plums | shed"), ("new", False, "/garden/shed"))
            # A new title: still the same card, and nothing may be typed.
            self.assertEqual(value("shed")[:2], ("new", True))
            with self.assertRaises(herdr.ViewportChanged):
                herdr.confirm_recipient(self.current("shed"), "")
            # A lost connection has twenty seconds to come back.
            sessions.release(TID)
            self.assertEqual(value("Find plums | shed")[0], "new")
            self.assertIsNone(value("shed")[0])
            self.now += 21
            self.assertIsNone(value("Find plums | shed")[0])
            # It left. Its arguments count no more, a title search does.
            sessions.claim(TID, 7, started, "/garden/grove", "Find peaches | grove")
            sessions.leave(TID, 7, started)
            self.assertIsNone(value("grove")[0])
            self.now += 3
            self.assertEqual(value("Find pears | grove")[0], "older")
            sessions.claim(TID, 8, "other", "/", "Find pears | grove")  # another process
            self.now += 3
            self.assertEqual(value("Find pears | grove")[0], started)
            self.panes.pop(TID)
            herdr.snapshot()
            self.assertFalse(sessions._claims)

    def test_departed_resume_stays_gone_after_the_claim_expires(self):
        started = ref("codex", "started")
        def resolve(group=7):
            p = dict(window(), kind="codex", agent_name="codex", agent_session=started,
                     argv_session=started, argv_group=group, project="/launch/site")
            sessions.repair({TID: p}, lambda _: "")
            return p["agent_session"]
        sessions.claim(TID, 7, "started", "/launch/site", "Start | site")
        sessions.leave(TID, 7, "started")
        sessions.claim(TID, 7, "next", "/garden/grove", "Find peaches | grove")
        sessions.release(TID)
        self.now += 19
        self.assertEqual(resolve(), ref("codex", "next"))
        self.now += 2
        self.assertIsNone(resolve())
        store(self.root, "found")
        self.now += 3
        self.assertEqual(resolve(), ref("codex", "found"))
        self.assertEqual(resolve(8), started)

    def test_precedence_and_reservations(self):
        sid = "00000000-0000-0000-0000-000000000001"
        for ident in (sid, "known", "free"):
            store(self.root, ident)
        self.panes[OTHER] = dict(window(tid=OTHER), agent_session=ref("codex", "known"))
        self.panes[NEW] = window(tid=NEW)
        self.argv[NEW] = ["codex", "resume", sid]
        panes = herdr.snapshot()
        self.assertEqual([panes[tid]["agent_session"]["value"] for tid in (TID, OTHER, NEW)],
                         ["free", "known", sid])
        self.assertEqual(panes[OTHER]["project"], "/launch/site")
        self.panes[OTHER]["agent_session"] = ref("codex", "free")
        self.assertEqual(self.current()["agent_session"], ref("codex", "known"))
        self.panes[TID]["agent_session"] = ref("codex", "authoritative")
        self.panes[NEW] = dict(pane(NEW, "agy"), agent_session=None)
        self.panes[OTHER] = dict(pane(OTHER, "claude"), agent_session=None)
        with patch.object(sessions, "_lookup", side_effect=AssertionError):
            panes = herdr.snapshot()
        self.assertEqual(panes[TID]["agent_session"], ref("codex", "authoritative"))
        self.assertEqual(panes[TID]["project"], "/launch/site")
        for tid in (NEW, OTHER):
            self.assertIsNone(panes[tid]["agent_session"])
            self.assertNotIn("codex_watch", panes[tid])

    def test_busy_falls_back_and_last_naming_wins(self):
        db = store(self.root, "stale")
        rollout(self.root, "before")
        append(self.root / "session_index.jsonl", dict(id="before", thread_name="Other", updated_at=0))
        rollout(self.root, "child", source=dict(subagent=dict(thread_spawn={})))
        rollout(self.root, "child2", thread_source="subagent")
        rollout(self.root, "archive", archived=True)
        rollout(self.root, "wrong", cwd="/grove/elsewhere")
        rollout(self.root, "correct")
        with closing(sqlite3.connect(db)) as locked:
            locked.execute("begin exclusive")
            start = time.monotonic()
            self.assertEqual(self.current()["agent_session"], ref("codex", "correct"))
            self.assertLess(time.monotonic() - start, .2)
        self.now += 4
        self.assertEqual(self.current()["agent_session"], ref("codex", "correct"))

    def test_missing_and_new_schema(self):
        rollout(self.root, "a")
        self.assertEqual(self.current()["agent_session"], ref("codex", "a"))
        store(self.root, "old", "Second")
        with closing(sqlite3.connect(self.root / "state_12.sqlite")) as db:
            db.execute("create table threads(id, name, unrelated)")
        rollout(self.root, "b", name="Second")
        self.now += 2
        self.assertEqual(self.current("Second | grove")["agent_session"], ref("codex", "b"))

    def test_closed_and_live_wal(self):
        db = store(self.root, "peach")
        with closing(sqlite3.connect(db, autocommit=True)) as writer:
            writer.execute("pragma journal_mode=wal")
        self.assertEqual(self.current()["agent_session"], ref("codex", "peach"))
        self.assertEqual(list(self.root.iterdir()), [db])
        with closing(sqlite3.connect(db, autocommit=True)) as writer:
            writer.execute("pragma wal_autocheckpoint=0")
            writer.execute("update threads set name='Changed'")
            self.now += 2
            self.assertEqual(self.current("Changed | grove")["agent_session"], ref("codex", "peach"))

    def test_failed_lookup_can_recover(self):
        db = store(self.root, "retry")
        with closing(sqlite3.connect(db)) as locked:
            locked.execute("begin exclusive")
            self.assertIsNone(self.current()["agent_session"])
        self.now += 2
        self.assertEqual(self.current()["agent_session"], ref("codex", "retry"))
        with closing(sqlite3.connect(db)) as locked:
            locked.execute("begin exclusive")
            self.now += 3
            with patch.object(sessions, "_lookup", side_effect=AssertionError):
                self.assertEqual(self.current()["agent_session"], ref("codex", "retry"))

    def test_five_and_two_windows(self):
        for i in range(5):
            store(self.root, str(i), updated_at=i)
            rollout(self.root, str(i))
        self.panes[OTHER] = window(tid=OTHER)
        self.screens[TID] = "› Which fruit is ripe?\n• No distinguishing message here"
        self.screens[OTHER] = "• Look in section 3 for ripe peaches. More text"
        with patch.object(sessions, "_lookup", wraps=sessions._lookup) as lookup:
            for p in herdr.snapshot().values():
                self.assertIsNone(p["agent_session"])
                self.assertEqual(p["feed_reason"], "ambiguous")
            self.now += 2
            self.screens[TID] = "› Which fruit is ripe?\n• Look in section 2 for ripe peaches.\n› Draft"
            self.screens[OTHER] = "• Look in section 3 for ripe peaches."
            panes = herdr.snapshot()
            self.assertEqual(panes[TID]["agent_session"], ref("codex", "2"))
            self.assertEqual(panes[OTHER]["agent_session"], ref("codex", "3"))
            self.now += 10
            self.screens.clear()
            self.assertEqual(herdr.snapshot(), panes)
            self.assertEqual(lookup.call_count, 1)

    def test_collision_no_winner_by_order(self):
        self.panes[OTHER] = window(tid=OTHER)
        store(self.root, "only")
        rollout(self.root, "only")
        for tid in self.panes:
            self.screens[tid] = "• Look in section only for ripe peaches."
        for p in herdr.snapshot().values():
            self.assertIsNone(p["agent_session"])
            self.assertEqual(p["feed_reason"], "ambiguous")
        self.now += 2
        self.screens[OTHER] = ""
        panes = herdr.snapshot()
        self.assertEqual(panes[TID]["agent_session"], ref("codex", "only"))
        self.assertIsNone(panes[OTHER]["agent_session"])
        self.assertIsNone(herdr.resolve(OTHER)["agent_session"])

    def test_same_title_resume_needs_fresh_evidence(self):
        for sid in ("north", "south"):
            store(self.root, sid)
            rollout(self.root, sid)
        self.screens[TID] = "• Look in section north for ripe peaches."
        self.panes[TID]["scroll"]["offset_from_bottom"] = 10
        self.assertEqual(self.current()["feed_reason"], "ambiguous")
        self.panes[TID]["scroll"]["offset_from_bottom"] = 0
        with patch.object(sessions, "_lookup", side_effect=AssertionError):
            self.now += 2
            self.assertEqual(self.current()["agent_session"], ref("codex", "north"))
            self.screens[TID] = "• Look in section south for ripe peaches."
            self.now += 2
            self.assertEqual(self.current()["agent_session"], ref("codex", "south"))

    def test_late_index_and_new_candidate(self):
        rollout(self.root, "a", name="Other")
        self.assertIsNone(self.current()["agent_session"])
        append(self.root / "session_index.jsonl", dict(id="a", thread_name="Find peaches"))
        self.now += 2
        self.assertEqual(self.current()["agent_session"], ref("codex", "a"))
        rollout(self.root, "b")
        self.assertEqual(self.current()["feed_reason"], "ambiguous")
        self.screens[TID] = "• Look in section b for ripe peaches."
        self.now += 2
        self.assertEqual(self.current()["agent_session"], ref("codex", "b"))

    def test_two_late_rollouts_without_index_change(self):
        self.panes[OTHER] = window(tid=OTHER)
        paths = []
        for tid, sid in ((TID, "east"), (OTHER, "west")):
            path = rollout(self.root, sid, f"/{sid}/grove")
            paths.append((path, path.rename(self.home / path.name)))
            self.screens[tid] = f"GPT-6.3 high · /{sid}/grove · Find peaches"
        generation = sessions._generation(self.root)
        with patch.object(sessions, "_lookup", wraps=sessions._lookup) as lookup:
            self.assertFalse(any(p["agent_session"] for p in herdr.snapshot().values()))
            for path, saved in paths:
                saved.rename(path)
            self.assertEqual(sessions._generation(self.root), generation)
            self.now += 1
            self.assertFalse(any(p["agent_session"] for p in herdr.snapshot().values()))
            self.assertEqual(lookup.call_count, 1)
            self.now += 1
            panes = herdr.snapshot()
            self.assertEqual(panes[TID]["agent_session"], ref("codex", "east"))
            self.assertEqual(panes[OTHER]["agent_session"], ref("codex", "west"))
            self.now += 10
            self.assertEqual(herdr.snapshot(), panes)
            self.assertEqual(lookup.call_count, 2)

    def test_partial_index_retries_without_generation_change(self):
        rollout(self.root, "north", "/north/grove")
        path = rollout(self.root, "south", "/south/grove")
        hidden = path.rename(self.home / path.name)
        generation = sessions._generation(self.root)
        self.screens[TID] = "GPT-6.3 high · /north/grove · Find peaches"
        with patch.object(sessions, "_lookup", wraps=sessions._lookup) as lookup:
            first = self.current()
            self.assertIsNone(first["agent_session"])
            self.assertEqual(first["feed_reason"], "ambiguous")
            sessions.confirm(first, self.screens[TID])
            hidden.rename(path)
            self.assertEqual(sessions._generation(self.root), generation)
            self.now += 1
            self.screens[TID] = "GPT-6.3 high · /south/grove · Find peaches"
            cached = self.current()
            self.assertEqual(lookup.call_count, 1)
            self.assertIsNone(cached["agent_session"])
            self.assertEqual(first["codex_pending"], cached["codex_pending"])
            self.now += 1
            self.assertEqual(self.current()["agent_session"], ref("codex", "south"))
            self.now += 4
            self.assertEqual(self.current()["agent_session"], ref("codex", "south"))
            self.assertEqual(lookup.call_count, 2)

    def test_swap_inferred_reservations(self):
        self.panes[OTHER] = window(tid=OTHER)
        for tid, sid in ((TID, "east"), (OTHER, "west")):
            store(self.root, sid, cwd=f"/{sid}/grove")
            self.screens[tid] = f"GPT-6.3 high · /{sid}/grove · Find peaches"
        first = herdr.snapshot()
        self.assertEqual(first[TID]["agent_session"], ref("codex", "east"))
        self.assertEqual(first[OTHER]["agent_session"], ref("codex", "west"))
        self.screens[TID], self.screens[OTHER] = self.screens[OTHER], self.screens[TID]
        for tid, p in herdr.snapshot().items():
            with self.subTest(tid=tid), self.assertRaisesRegex(herdr.Reject, "changed"):
                sessions.confirm(p, self.screens[tid])
        self.now += 2
        swapped = herdr.snapshot()
        for tid, sid in ((TID, "west"), (OTHER, "east")):
            self.assertEqual(swapped[tid]["agent_session"], ref("codex", sid))
            self.assertEqual(set(swapped[tid]["codex_choices"]), {"east", "west"})
            sessions.confirm(swapped[tid], self.screens[tid])
        self.screens[OTHER] = self.screens[TID]
        self.now += 2
        for p in herdr.snapshot().values():
            self.assertIsNone(p["agent_session"])
            self.assertEqual(p["feed_reason"], "ambiguous")

    def test_same_title_live_wal(self):
        db = store(self.root, "a")
        for sid in ("a", "b"):
            rollout(self.root, sid)
        with closing(sqlite3.connect(db, autocommit=True)) as writer:
            writer.execute("pragma journal_mode=wal")
            writer.execute("pragma wal_autocheckpoint=0")
            writer.execute("update threads set updated_at=2")
            self.assertEqual(self.current()["agent_session"], ref("codex", "a"))
            writer.execute("insert into threads select 'b',name,cwd,archived,thread_source,source,"
                           "agent_path,agent_nickname,updated_at,title from threads")
            self.screens[TID] = "• Look in section b for ripe peaches."
            self.assertEqual(self.current()["agent_session"], ref("codex", "b"))

    def test_shell_ends_argv_binding(self):
        sid = "00000000-0000-0000-0000-000000000002"
        self.argv[TID] = ["codex", "resume", sid]
        self.assertEqual(self.current()["agent_session"], ref("codex", sid))
        self.panes[TID] = pane(TID, None)
        self.assertIsNone(self.current()["agent_session"])
        self.panes[TID] = window()
        self.argv[TID] = ["codex"]
        store(self.root, "fresh")
        self.assertEqual(self.current()["agent_session"], ref("codex", "fresh"))
        first = "00000000-0000-0000-0000-000000000001"
        self.panes[TID] = dict(pane(TID, "agy"), agent_session=None)
        self.argv[TID] = ["agy", "--conversation", first]
        self.assertEqual(self.current()["agent_session"]["value"], first)
        self.panes[TID] = pane(TID, None)
        self.assertIsNone(self.current()["agent_session"])
        self.panes[TID] = dict(pane(TID, "agy"), agent_session=None)
        self.argv[TID] = ["agy", "--conversation", sid]
        self.assertEqual(self.current()["agent_session"]["value"], sid)

    def test_status_path(self):
        store(self.root, "east", cwd=self.home / "east/grove")
        store(self.root, "west", cwd=self.home / "west/grove")
        self.screens[TID] = "  GPT-6.3 high · ~/we\n  st/grove · Find peaches"
        self.assertEqual(self.current()["agent_session"], ref("codex", "west"))

    def test_project_or_truncated_folder_needs_the_full_status_path(self):
        project = self.home / "grove"
        (project / ".git").mkdir(parents=True)
        for sid, leaf, label in (("short", "shed", "grove"),
                                 ("long", "abcdefghijklmnopqrstuvwxy", "abcdefghijklmnopqrstu...")):
            with self.subTest(label=label):
                cwd = project / leaf
                cwd.mkdir()
                store(self.root, sid, name=sid, cwd=cwd)
                self.screens[TID] = ""
                self.now += 3
                self.assertIsNone(self.current(sid + " | " + label)["agent_session"])
                self.now += 3
                status = "  GPT-6.3 high · ~/grove/" + leaf + " · " + sid
                self.screens[TID] = status
                p = self.current()
                self.assertEqual(p["agent_session"], ref("codex", sid))
                sessions.confirm(p, status)
                with self.assertRaisesRegex(herdr.Reject, "changed"):
                    sessions.confirm(p, status.replace("grove", "other"))

    def test_wrapped_status_above_hint(self):
        for sid in ("east", "west"):
            store(self.root, sid, cwd=self.home / sid / "grove")
        status = "  GPT-6.3 high · ~/we\n  st/grove · Find peaches"
        self.screens[TID] = status + "\n  ? for shortcuts"
        p = self.current()
        self.assertEqual(p["agent_session"], ref("codex", "west"))
        for note in ("72% context left", "2 background terminals"):
            with self.subTest(note=note):
                sessions.confirm(p, status + "\n  ? for shortcuts                      " + note)
        for extra in ("\n  unknown panel", "\n  › new draft\n  ? for shortcuts"):
            with self.assertRaisesRegex(herdr.Reject, "changed"):
                sessions.confirm(p, status + extra)

    def test_cache_resume_rename_and_shell(self):
        store(self.root, "a")
        store(self.root, "b", "Grapes", "/other/vine")
        with patch.object(sessions, "_lookup", wraps=sessions._lookup) as lookup:
            self.assertIsNone(self.current("grove")["agent_session"])
            self.assertFalse(lookup.called)
            self.current("Find peaches | grove")
            with ThreadPoolExecutor(5) as pool:
                self.assertEqual([p["agent_session"] for p in pool.map(herdr.resolve, [TID] * 12)],
                                 [ref("codex", "a")] * 12)
            self.assertEqual(self.current("")["agent_session"], ref("codex", "a"))
            self.now += 15
            first = self.current("Find peaches | grove")
            self.assertEqual(lookup.call_count, 1)
            store(self.root, "a", "Fruit")
            renamed = self.current("Fruit | grove")
            self.assertEqual(herdr.identity(first), herdr.identity(renamed))
            self.assertEqual(lookup.call_count, 2)
            self.now += .1
            self.assertIsNone(self.current("Grapes | vine")["agent_session"])
            self.assertEqual(lookup.call_count, 2)
            self.now += 1.9
            switched = self.current()
            self.assertEqual(switched["agent_session"], ref("codex", "b"))
            self.assertEqual(switched["project"], "/other/vine")
            self.assertNotEqual(herdr.recipient(first), herdr.recipient(switched))
            self.assertEqual(lookup.call_count, 3)
            self.panes[TID] = pane(TID, None)
            self.assertIsNone(self.current()["agent_session"])
            self.assertFalse(sessions._windows)

    def test_late_query_is_discarded_then_retried(self):
        store(self.root, "late")
        original = sessions._threads

        def slow(*args):
            yield from original(*args)
            self.now += .201

        with patch.object(sessions, "_threads", slow):
            self.assertIsNone(self.current()["agent_session"])
        self.now += 2
        self.assertEqual(self.current()["agent_session"], ref("codex", "late"))


class Worker(unittest.TestCase):
    def test_pending_window_actions(self):
        for op in ("send", "answer", "stop", "close"):
            for change in (None, "title", "group"):
                with self.subTest(op=op, change=change), fixture(
                        panes={TID: window("Find peaches… | grove")}) as (phone, server):
                    params = {}
                    if op == "send":
                        params["text"] = "still here"
                    elif op == "answer":
                        server.change()
                        prompt = phone.wait_card(state="needs_you")["prompt"]
                        params.update(prompt=prompt["id"], fp=prompt["fp"], option="yes")
                    elif op == "stop":
                        server.change(status="working", text="running")
                        params["turnAt"] = phone.wait_card(state="working")["stateAt"]
                    if change == "title":
                        server.panes[TID]["terminal_title_stripped"] = "Other… | grove"
                    elif change == "group":
                        server.groups[TID] = 444
                    key = phone.issue(op, **params)
                    result = phone.get("result", lambda m: m["nonce"] == key)
                    if change:
                        self.assertEqual(result["status"], "rejected")
                        self.assertIn(result["code"], ("changed", "prompt_changed", "not_running"))
                        self.assertFalse(server.effects)
                    else:
                        self.assertEqual(result["status"], "delivered", result)
                        self.assertEqual(len(server.effects), 2 if op == "send" else 1)

    def test_pending_title_gets_id(self):
        with fixture(panes={TID: window()}) as (phone, server):
            key = phone.cards[TID]["key"]
            phone.act("send", key=key, text="before")
            store(phone.base / ".custom", TID)
            server.event()
            phone.wait_card(feed="ready", was=key)
            phone.act("send", key=key, text="after")
            self.assertEqual([m["text"] for m in server.items[TID][-2:]], ["before", "after"])

    def test_new_conversation_keeps_its_key_while_it_is_named(self):
        # As a real Codex does it: the folder alone, the first message at
        # once, its own title some seconds later, and only then an id.
        with fixture(panes={TID: window("grove")}, items={TID: []}) as (phone, server):
            p, key = server.panes[TID], phone.cards[TID]["key"]
            for n, title in enumerate(("Which fruit is ripe?", "Which fruit is ri…", "Find peaches")):
                p["terminal_title_stripped"] = title + " | grove"
                with self.subTest(title=title, seen="by the action"):
                    phone.act("send", key=key, text=f"first {n}")
                p["label"] = title
                server.event()
                self.assertEqual(phone.wait_card(title=title)["key"], key)
                with self.subTest(title=title, seen="by both"):
                    phone.act("send", key=key, text=f"second {n}")
            store(phone.base / ".custom", TID)
            server.event()
            bound = phone.wait_card(feed="ready", was=key)["key"]
            phone.act("send", key=key, text="after")
            # It has its id. From now on another title is another conversation.
            p["terminal_title_stripped"] = "Something else | grove"
            for old in (key, bound):
                phone.act("send", "rejected", "changed", key=old, text="For the first one")

    def test_pending_key_still_checks_title_after_binding(self):
        with fixture(panes={TID: window()}) as (phone, server):
            key = phone.cards[TID]["key"]
            server.panes[TID]["agent_session"] = ref("codex", TID)
            server.event()
            phone.wait_card(was=key)
            server.panes[TID]["terminal_title_stripped"] = "Changed | grove"
            phone.act("send", "rejected", "changed", key=key, text="For the original title")
            self.assertFalse(server.effects)

    def test_cooldown_provisional_recipient(self):
        with fixture(panes={TID: window("grove")}, items={TID: [], "b": [], "c": []}) as (phone, server):
            for sid, title in ((TID, "First"), ("b", "Second"), ("c", "Third")):
                store(phone.base / ".custom", sid, title)
            p = server.panes[TID]
            p["terminal_title_stripped"] = "First | grove"
            server.event()
            phone.wait_card(feed="ready", folder="grove")
            p["terminal_title_stripped"] = "Second | grove"
            server.event()
            second = phone.wait_card(path="/launch/site")["key"]
            p["terminal_title_stripped"] = "Third | grove"
            phone.act("send", "rejected", "changed", key=second, text="For second")
            p["label"] = "Third"
            server.event()
            third = phone.wait_card(title="Third", path="/launch/site")["key"]
            self.assertNotEqual(third, second)
            self.assertFalse(server.writes)
            phone.act("send", key=third, text="Still resolving")
            self.assertEqual(phone.wait_card(folder="grove")["was"], third)

    def test_ambiguous_key_follows_only_the_same_title(self):
        with fixture(panes={TID: window()}) as (phone, server):
            p = server.panes[TID]
            waiting = phone.cards[TID]["key"]
            for sid in ("north", "south"):
                store(phone.base / ".custom", sid)
            p["label"] = "Unresolved"
            server.event()
            ambiguous = phone.wait_card(title="Unresolved")["key"]
            with self.subTest(transition="missing to ambiguous"):
                self.assertEqual(ambiguous, waiting)
            phone.act("send", key=ambiguous, text="Same window")
            writes = len(server.effects)
            p["terminal_title_stripped"] = "Other | grove"
            p["agent_session"] = ref("codex", TID)
            server.event()
            bound = phone.wait_card(feed="ready")
            with self.subTest(transition="ambiguous to resolved"):
                self.assertNotIn("was", bound)
            phone.act("send", "rejected", "changed", key=ambiguous, text="For the old title")
            self.assertEqual(len(server.effects), writes)

    def test_clipped_title_is_not_an_unnamed_start(self):
        with fixture(panes={TID: window("First… | grove")}) as (phone, server):
            first = phone.cards[TID]["key"]
            p = server.panes[TID]
            p["terminal_title_stripped"] = "Second… | grove"
            phone.act("send", "rejected", "changed", key=first, text="For first")
            p["label"] = "Second"
            server.event()
            second = phone.wait_card(title="Second")["key"]
            self.assertNotEqual(first, second)
            self.assertFalse(server.writes)
            phone.act("send", key=second, text="Unresolved")
            self.assertEqual(server.items[TID][-1]["text"], "Unresolved")

    def test_partial_index_rejects_old_address(self):
        from daily_cases import editor

        def screen(sid):
            return editor("codex").replace("? for shortcuts", f"GPT-6.3 high · /{sid}/grove · Find peaches")

        with fixture(real_worker=True, panes={TID: window("grove")}) as (phone, server):
            root = phone.base / ".custom"
            rollout(root, "north", "/north/grove")
            server.panes[TID]["terminal_title_stripped"] = "Find peaches | grove"
            server.change(status="idle", text=screen("north"))
            key = phone.wait_card(feed="ready", path="/north/grove")["key"]
            path = rollout(root, "south", "/north/grove")
            hidden = path.rename(phone.base / path.name)
            server.change(status="idle", text="• Look in section south for ripe peaches.\n" + screen("north"),
                          notify=False)
            nonce = phone.issue("send", key=key, text="For north")
            result = phone.get("result", lambda m: m["nonce"] == nonce)
            self.assertFalse(server.writes)
            self.assertEqual((result["status"], result["code"]), ("rejected", "changed"))
            self.assertNotEqual(phone.wait_card(path="/launch/site")["key"], key)
            hidden.rename(path)
            self.assertNotEqual(phone.wait_card(feed="ready", path="/north/grove")["key"], key)

    def test_send_with_status_above_hints(self):
        frames = json.loads((HERE / "prompt_screens/composers/codex.json").read_bytes())

        def frame(name):
            text = "\n".join(frames[name]["ansi"]).replace("~/Documents/demo--repo/.lab/proj", "/north/grove")
            return text.replace("Run specified command", "Find peaches")

        for hints in (True, False):
            with self.subTest(before_paste=hints), fixture(real_worker=True, panes={TID: window("grove")}) as (phone, server):
                for sid in ("north", "south"):
                    store(phone.base / ".custom", sid, cwd=f"/{sid}/grove")
                    rollout(phone.base / ".custom", sid, cwd=f"/{sid}/grove")
                server.panes[TID]["terminal_title_stripped"] = "Find peaches | grove"
                bare = frame("idle").rsplit("\n", 1)[0]
                server.change(status="idle", text=bare)
                phone.wait_card(feed="ready", path="/north/grove")
                server.screens[TID] = frame("idle") if hints else bare
                reply = server.reply

                def paint(method, params):
                    if method == "pane.send_text":
                        server.screens[TID] = frame("ascii")
                    return reply(method, params)

                server.reply = paint
                phone.act("send", text=frames["ascii"]["paste"])
                self.assertEqual([method for method, _, _ in server.effects], ["pane.send_text", "pane.send_keys"])
                self.assertEqual(server.effects[-1][1]["keys"], ["enter"])

    def test_replaced_argv_before_send(self):
        first = "00000000-0000-0000-0000-000000000001"
        second = "00000000-0000-0000-0000-000000000002"
        for kind, flag in (("agy", "--conversation"), ("codex", "resume")):
            with self.subTest(agent=kind), fixture(
                    panes={TID: dict(pane(TID, kind), agent_session=None)},
                    argv={TID: [kind, flag, first]}, items={first: [], second: [], TID: []}) as (phone, server):
                key = phone.wait_card(agent=kind, feed="ready")["key"]
                server.groups[TID] = 444
                server.argv[TID] = [kind, flag, second]
                phone.act("send", "rejected", "changed", key=key, text="old")
                self.assertFalse(server.effects)
                server.event()
                phone.get("inbox", lambda _: phone.cards[TID]["key"] != key)
                phone.act("send", text="new")
                self.assertEqual(len(server.effects), 2)

    def test_new_same_title_rejects_before_refresh(self):
        from daily_cases import editor

        with fixture(real_worker=True, panes={TID: window("grove")}) as (phone, server):
            root = phone.base / ".custom"
            store(root, "north")
            rollout(root, "north")
            server.panes[TID]["terminal_title_stripped"] = "Find peaches | grove"
            server.change(status="idle", text=editor("codex"))
            first = phone.wait_card(feed="ready", title="Find peaches")
            phone.send("feed.open", id=TID)
            self.assertIn("section north", phone.get("feed.snapshot")["items"][-1]["text"])
            rollout(root, "south")
            store(root, "south")
            server.change(status="idle", text="• Look in section south for ripe peaches.\n" + editor("codex"),
                          notify=False)
            phone.act("send", "rejected", "changed", key=first["key"], text="Old address")
            expected = herdr.recipient(dict(window(), kind="codex", unsupported=False,
                                            agent_session=ref("codex", "south")))
            second = phone.wait_card(feed="ready", key=expected)
            # Both candidates are already known. The cached probe is still cooling down.
            server.change(status="idle", text="• Look in section north for ripe peaches.\n" + editor("codex"),
                          notify=False)
            phone.act("send", "rejected", "changed", key=second["key"], text="Also old")
            self.assertFalse(server.writes)

    def test_swapped_windows_reject_old_keys(self):
        from daily_cases import editor

        panes = {tid: window("grove", tid) for tid in (TID, OTHER)}
        with fixture(real_worker=True, panes=panes) as (phone, server):
            root = phone.base / ".custom"
            for sid in ("east", "west"):
                store(root, sid, cwd=f"/{sid}/grove")
                rollout(root, sid, cwd=f"/{sid}/grove")

            def show(tid, sid):
                screen = editor("codex").replace("? for shortcuts", f"GPT-6.3 high · /{sid}/grove · Find peaches")
                server.change(tid, "idle", screen, notify=False)
                panes[tid]["terminal_title_stripped"] = "Find peaches | grove"

            show(TID, "east")
            show(OTHER, "west")
            server.event()
            keys = {tid: phone.wait_card(tid, feed="ready", path=f"/{sid}/grove")["key"]
                    for tid, sid in ((TID, "east"), (OTHER, "west"))}
            show(TID, "west")
            show(OTHER, "east")
            for tid, old in keys.items():
                nonce = phone.issue("send", id=tid, key=old, text="Old address")
                result = phone.get("result", lambda m: m["nonce"] == nonce)
                self.assertFalse(server.writes)
                self.assertEqual((result["status"], result["code"]), ("rejected", "changed"))
            for tid, sid in ((TID, "west"), (OTHER, "east")):
                card = phone.wait_card(tid, feed="ready", path=f"/{sid}/grove")
                self.assertNotEqual(card["key"], keys[tid])

    def test_inherited_key_and_later_rejection(self):
        with fixture(panes={TID: window("grove")}) as (phone, server):
            key = phone.cards[TID]["key"]
            root = phone.base / ".custom"
            store(root, TID)
            store(root, OTHER, "Other")
            server.panes[TID]["terminal_title_stripped"] = "Find peaches | grove"
            server.event("pane.updated")
            bound = phone.wait_card(feed="ready", folder="grove", was=key)
            self.assertNotEqual(bound["key"], key)
            phone.act("send", key=key, text="First fruit", madeAt=stamp()-1000)
            self.assertEqual(server.items[TID][-1]["text"], "First fruit")
            shared = phone.base / ".config/herdr/link-shared"
            record, = shared.glob("*/*.prompt")
            self.assertEqual(json.loads(record.read_bytes())["key"], bound["key"])
            phone.send("feed.open", id=TID)
            initial = phone.get("feed.snapshot")
            server.panes[TID]["terminal_title_stripped"] = "Other | grove"
            server.event("pane.updated")
            phone.get("feed.snapshot", lambda m: m["gen"] != initial["gen"])
            self.assertFalse(any(m["type"] == "feed.none" for _, m in phone.received))
            self.assertNotEqual(phone.wait_card(feed="ready", lastItem="msg1")["key"], bound["key"])
            phone.act("send", "rejected", "changed", key=key, text="Too late")
            phone.act("send", "rejected", "changed", key=bound["key"], text="Also late")

    def test_real_feed_history_engine_and_resume(self):
        with fixture(real_worker=True, panes={TID: window("grove")}) as (phone, server):
            root = phone.base / ".custom"
            for sid, name, effort in [("one", "First", "low"), ("two", "Second", "high")]:
                store(root, sid, name, phone.base / "grove")
                rollout(root, sid, phone.base / "grove", name=name, effort=effort)
            server.panes[TID]["terminal_title_stripped"] = "First | grove"
            server.event("pane.updated")
            card = phone.wait_card(feed="ready", path="~/grove", title="First")
            self.assertEqual(card["engine"]["effort"], "low")
            phone.send("feed.open", id=TID)
            first = phone.get("feed.snapshot")
            self.assertIn("section one", first["items"][-1]["text"])
            self.assertEqual({r["title"]: r["open"] for r in listing(phone)}, {"First": TID, "Second": None})
            # No status event: /resume changes only the terminal title.
            server.panes[TID]["terminal_title_stripped"] = "Second | grove"
            second = phone.get("feed.snapshot", lambda m: m["gen"] != first["gen"])
            self.assertIn("section two", second["items"][-1]["text"])
            changed = phone.wait_card(feed="ready", title="Second")
            self.assertNotEqual(card["key"], changed["key"])
            self.assertEqual(changed["engine"]["effort"], "high")
            self.assertEqual({r["title"]: r["open"] for r in listing(phone)}, {"First": None, "Second": TID})

    def test_ambiguous_is_a_wire_reason(self):
        with fixture(real_worker=True, panes={TID: window("grove")}) as (phone, server):
            root = phone.base / ".custom"
            for i in range(5):
                store(root, str(i))
                rollout(root, str(i))
            server.panes[TID]["terminal_title_stripped"] = "Find peaches | grove"
            server.event("pane.updated")
            phone.send("feed.open", id=TID)
            self.assertEqual(phone.get("feed.none")["reason"], "ambiguous")


if __name__ == "__main__":
    unittest.main()
