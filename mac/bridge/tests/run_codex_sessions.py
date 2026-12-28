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

    def test_status_path(self):
        store(self.root, "east", cwd=self.home / "east/grove")
        store(self.root, "west", cwd=self.home / "west/grove")
        self.screens[TID] = "  GPT-6.3 high · ~/we\n  st/grove · Find peaches"
        self.assertEqual(self.current()["agent_session"], ref("codex", "west"))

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
