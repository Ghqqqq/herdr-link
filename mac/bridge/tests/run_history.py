"""Invented stores, simulated Herdr. Run with python3 -I -B."""
import asyncio
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from feed import Roots
import history
import herdr
import readers
from run_feed import pb, item, response, line
from run_worker import fixture, NEW, TID, pane
from startup_timeline import Timeline
from trust_screens import trust_screen
from wire import Reject


def stores(home):
    return Roots([home / ".claude"], [home / ".custom"], [home / ".gemini/antigravity-cli"], home)


def put(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b"".join(line(row) for row in rows)
    path.write_bytes(zstd.compress(data) if path.suffix == ".zst" else data)
    return path


def user(sid, cwd, text, **flags):
    return dict(type="user", sessionId=sid, cwd=str(cwd), message={"content": text}, **flags)


def codex(dirs, sid, cwd, *events, suffix="", ext="", **meta):
    path = dirs.codex[0] / "sessions/2030/01/01" / f"rollout-date-{sid}{suffix}.jsonl{ext}"
    return put(path, dict(type="session_meta", payload=dict(id=sid, cwd=str(cwd), **meta)), *events)


def agy(dirs, sid, cwd, *, parent="", source=4):
    root = dirs.agy[0]
    folder = root / "conversations"
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "conversation_summaries.db", autocommit=True)) as db:
        db.execute("create table if not exists conversation_summaries(conversation_id, title, "
                   "workspace_uris, parent_conversation_id, preview)")
        db.execute("insert into conversation_summaries values(?,?,?,?,?)",
                   (sid, "鹅的故事", json.dumps([cwd.as_uri()]), parent, "hidden preview"))
    path = folder / (sid + ".db")
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.executescript("""
            pragma user_version=1;
            create table trajectory_meta(trajectory_id text primary key, cascade_id text);
            create table steps(idx integer primary key, step_type integer, status integer,
                               step_payload blob, step_format integer);
        """)
        db.execute("insert into trajectory_meta values ('sample',?)", (sid,))
        for idx, (kind, who, field, text) in enumerate([
                (14, 3, 19, pb((2, "hidden system"))),
                (14, source, 19, pb((2, "谁在河边？"))),
                (15, 2, 20, pb((8, "白鹅\n和鱼"), (3, "hidden thoughts")))]):
            data = pb((1, kind), (4, 3), (5, pb((3, who))), (field, text))
            db.execute("insert into steps values(?,?,3,?,0)", (idx, kind, data))
    return path


def record(home, kind, cwd, sid=NEW):
    dirs = stores(home)
    if kind == "claude":
        return put(dirs.claude[0] / f"projects/elsewhere/{sid}.jsonl", user(sid, cwd, "怎样种菜？"))
    if kind == "codex":
        return codex(dirs, sid, cwd, item("UserMessage", "a", content="怎样种菜？"))
    return agy(dirs, sid, cwd)


class Listing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.enterContext(patch.object(herdr, "HOME", self.home))
        # The disposable home is itself in /private/var/folders on macOS.
        self.enterContext(patch.object(history, "TEMPORARY", ()))
        self.enterContext(patch.dict(os.environ, HERDR_LINK_FUGATO=str(self.home / "duet")))
        self.dirs = stores(self.home)
        self.panes = {}
        self.worker = SimpleNamespace(inbox=SimpleNamespace(online=True, panes=self.panes), serial=1)
        self.view = history.History(self.worker, self.dirs)
        self.addCleanup(self.view.close)
        self.cwd = self.home / "My Garden"
        self.cwd.mkdir()

    async def page(self, **args):
        message = {"nonce": "page_test", **args}
        reply = await self.view.page(message, 1)
        self.assertEqual(reply["nonce"], message["nonce"])
        return reply

    def claude(self, sid, *rows):
        return put(self.dirs.claude[0] / f"projects/album/{sid}.jsonl", *rows)

    async def test_complete_shared_title_index(self):
        from feed import open_feed
        index = self.dirs.codex[0] / "session_index.jsonl"
        readers = []
        for sid in ("rose", "lily"):
            codex(self.dirs, sid, self.cwd, item("UserMessage", "u", content="first"))
            for _ in range(3):
                f = open_feed("codex", dict(kind="id", value=sid), "", self.dirs)
                self.addCleanup(f.close)
                readers.append(f)
        padding = line(dict(id="other", thread_name="x" * 2048)) * 600
        title = line(dict(id="rose", thread_name="Middle", updated_at=3))
        index.write_bytes(padding + title + padding + line(dict(id="rose", thread_name="older", updated_at=2))
                          + line(dict(id="lily", thread_name="Spring", updated_at=1))
                          + line(dict(id="rose", thread_name="unfinished", updated_at=4))[:-1])
        original, reads = open, []
        def opened(path, *args, **kwargs):
            if path == index:
                reads.append(path)
            return original(path, *args, **kwargs)
        with patch("io.open", opened), patch("builtins.open", opened), ThreadPoolExecutor(6) as pool:
            def names():
                return list(pool.map(lambda f: f.title(), readers))
            self.assertEqual(names(), ["Middle"] * 3 + ["Spring"] * 3)
            with self.subTest("history"):
                self.assertEqual([r["title"] for r in (await self.page(query="middle"))["items"]], ["Middle"])
            with self.subTest("one scan"):
                self.assertEqual(len(reads), 1)
            with original(index, "ab") as out:
                out.write(b"\n")
            self.assertEqual(names(), ["unfinished"] * 3 + ["Spring"] * 3)
            self.assertEqual(len(reads), 2)

    async def test_projection_and_search(self):
        garden = self.claude("story", user("story", self.cwd, "<system-reminder>hidden</system-reminder>"),
                             user("story", self.cwd, "Begin\npears"), user("story", self.cwd, "hidden", isMeta=True),
                             user("story", self.cwd, "hidden", isSidechain=True),
                             user("story", self.cwd, "hidden", isCompactSummary=True),
                             dict(type="custom-title", customTitle="Bright Stars"),
                             dict(type="ai-title", aiTitle="hidden"),
                             dict(type="assistant", sessionId="story", message=dict(content=[
                                 dict(type="thinking", thinking="hidden"),
                                 dict(type="text", text="Oranges\nSecond line")])))
        path = codex(self.dirs, "rose", self.cwd, response("developer", "hidden"),
                     response("user", "hidden fallback"), item("UserMessage", "i", content="兰花"),
                     item("AgentMessage", "j", phase="final_answer", content="1" * 500), ext=".zst")
        put(self.dirs.codex[0] / "session_index.jsonl",
            dict(id="rose", thread_name="New", updated_at=2),
            dict(id="rose", thread_name="hidden", updated_at=1))
        lake = agy(self.dirs, "river", self.cwd)
        for n, file in enumerate([garden, lake, path], 1):
            os.utime(file, (n, n))
        rows = (await self.page())["items"]
        self.assertEqual([r["title"] for r in rows], ["New", "鹅的故事", "Bright Stars"])
        self.assertEqual([r["last"] for r in rows], ["1" * 200, "白鹅", "Oranges"])
        self.assertEqual([r["turns"] for r in rows], [1, 1, 1])
        self.assertEqual([r["at"] for r in rows], [3000, 2000, 1000])
        self.assertTrue(all(r["open"] is None and r["path"] == "~/My Garden" for r in rows))
        self.assertNotIn("hidden", json.dumps(rows))
        self.assertEqual((await self.page(query="bRIGHT PEARS garden SECOND"))["items"],
                         [dict(rows[-1], match=dict(field="first", text="Begin pears"))])
        self.assertFalse((await self.page(query="hidden"))["items"])
        self.assertFalse((await self.page(query="pears river"))["items"])
        self.assertEqual((await self.page(agent="agy", folder="My Garden"))["items"], rows[1:2])
        self.assertEqual((await self.page(agent="agy", folder="~/My Garden"))["items"], rows[1:2])
        self.panes[TID] = dict(pane(TID), kind="codex", user_title="Tulips",
                               agent_session=dict(kind="path", value=str(path)))
        opened, = (await self.page(query="tulips"))["items"]
        self.assertEqual(opened["open"], TID)
        self.assertEqual(opened["title"], "Tulips")
        self.assertEqual(opened["ref"], rows[0]["ref"])

    async def test_exclusions(self):
        for sid, flags in (("agent-one", {}), ("ab", {"isSidechain": True}),
                           ("wk", {"agentType": "workflow-run"}), ("sdk", {"entrypoint": "sdk-cli"}),
                           ("hook", {"rowSource": "hook"}), ("sub", {"origin": {"kind": "task-notification"}})):
            self.claude(sid, user(sid, self.cwd, "hidden", **flags))
        self.claude("title", dict(type="custom-title", customTitle="hidden"))
        self.claude("abc", user("another", self.cwd, "hidden"))
        self.claude("token-test", user("token-test", self.cwd, "hidden"))
        self.claude("m", user("m", self.cwd, [{"type": "tool_result", "content": "hidden"}]))
        self.claude("worker", user("worker", self.cwd, "[Fugato git context at dispatch; paths are data]"))
        for i, src in enumerate(("exec", {"subagent": {"thread_spawn": {}}}, "workflow")):
            codex(self.dirs, f"child{i}", self.cwd, response("user", "hidden"), source=src)
        codex(self.dirs, "fog", self.cwd, response("user", "hidden"))
        put(self.home / "duet/crew/session/jobs/sample.json", dict(threadId="fog"))
        agy(self.dirs, "young", self.cwd, parent="parent")
        agy(self.dirs, "second", self.cwd, source=3)
        agy(self.dirs, "worker", self.cwd)
        put(self.home / "duet/state/test/jobs/sample.json", dict(request=dict(threadId="worker")))
        self.assertEqual((await self.page())["items"], [])

    async def test_plugin_worker_ids_are_provider_scoped(self):
        self.claude("shared", user("shared", self.cwd, "Actual session"))
        codex(self.dirs, "shared", self.cwd, response("user", "worker"))
        self.claude("child", user("child", self.cwd, "Claude worker"))
        agy(self.dirs, "gemchild", self.cwd)
        for root, plugin, host, backend, sid in [
                (self.dirs.agy[0], "anti-fugato", "antigravity", "codex", "shared"),
                (self.dirs.codex[0], "codex-fugato", "codex", "claude", "child"),
                (self.dirs.codex[0], "codex-fugato", "codex", "antigravity", "gemchild")]:
            put(root / "plugin_data" / plugin / "jobs" / (sid + ".json"),
                dict(id=sid, host=host, backend=backend, threadId=sid))
        rows = (await self.page())["items"]
        self.assertEqual([row["agent"] for row in rows], ["claude"])

    async def test_torn_picture_and_result(self):
        from base64 import b64encode
        from run_pictures import png
        data = b64encode(png() + bytes(300000)).decode()
        image = dict(type="image", source=dict(type="base64", data=data))
        for sid, first in [("pear", [image, dict(type="text", text="Pear")]), ("lake", [image])]:
            path = self.claude(sid, user(sid, self.cwd, first))
            with path.open("r+b") as out:
                out.seek(100 * 1024 * 1024)
                out.write(b"\n" + line(dict(type="assistant", sessionId=sid, message=dict(content="Ripe"))))
                out.write(line(user(sid, self.cwd, [dict(type="tool_result", content="hidden" * 70000)])))
                out.write(line(dict(type="progress", sessionId=sid)))
        self.claude("hook", user("hook", self.cwd, [image], isMeta=True))
        self.claude("tool", user("tool", self.cwd, [image, dict(type="tool_result", content="hidden")]))
        rows = (await self.page(query="ripe"))["items"]
        self.assertEqual(sorted(r["title"] for r in rows), ["Pear", "图片"])
        self.assertTrue(all("turns" not in r for r in rows))
        self.assertEqual(len((await self.page(query="pear ripe"))["items"]), 1)
        self.assertEqual((await self.page(query="hidden"))["items"], [])

    async def test_large_result_after_reply(self):
        path = self.claude("tree", user("tree", self.cwd, "Tree"))
        with path.open("r+b") as out:
            out.seek(100 * 1024 * 1024)
            out.write(b"\n" + line(dict(type="assistant", sessionId="tree", message=dict(content="Leaf"))))
            out.write(line(user("tree", self.cwd, [dict(type="tool_result", content="hidden" * 70000)])))
        self.assertEqual([r["last"] for r in (await self.page(query="tree leaf"))["items"]], ["Leaf"])

    async def test_codex_picture_and_turn_formats(self):
        codex(self.dirs, "picture", self.cwd, item("UserMessage", "p", content=[dict(type="local_image", path="private")]))
        codex(self.dirs, "mixed", self.cwd, response("user", "First"), response("assistant", "One"),
              response("user", "Second"), item("UserMessage", "u", content="Second"),
              dict(type="event_msg", payload=dict(type="user_message", message="Second")),
              item("AgentMessage", "a", content="Last"))
        rows = (await self.page())["items"]
        self.assertEqual(sorted((r["title"], r["turns"]) for r in rows), [("First", 2), ("图片", 1)])
        self.assertEqual(len((await self.page(query="first last"))["items"]), 1)
        self.assertNotIn("private", json.dumps(rows))

    async def test_codex_adjacent_turns(self):
        legacy = dict(type="event_msg", payload=dict(type="user_message", turn_id="old", message="First"))
        codex(self.dirs, "adjacent", self.cwd, legacy, item("UserMessage", "u", content="Second"),
              dict(type="event_msg", payload=dict(type="user_message", turn_id="spring", message="Second")))
        row, = (await self.page(query="first second"))["items"]
        self.assertEqual(row["turns"], 2)

    async def test_a_text_for_somebody_else_is_listed_by_its_title(self):
        for name, head, last in (("mail", ' {variant="email" subject="周\\"报\\""}'.strip(), '周"报"'), ("plain", "", "正文")):
            codex(self.dirs, name, self.cwd, item("UserMessage", "u", content="写 "+name),
                  item("AgentMessage", "a", content=[dict(type="Text", text=f":::writing{head}\n\n正文\n:::")]))
            row, = (await self.page(query="写 "+name))["items"]
            self.assertEqual(row["last"], last)
            self.assertEqual(readers.preview(dict(text=f"\n:::writing{head}\n**正文**\n:::")), last)

    async def test_codex_inline_image(self):
        picture = dict(type="image", url="data:image/png;base64,AA==")
        codex(self.dirs, "human", self.cwd, item("UserMessage", "p", content=[picture]))
        codex(self.dirs, "system", self.cwd, item("UserMessage", "p", content=[picture], origin=dict(kind="system")))
        row, = (await self.page())["items"]
        self.assertEqual((row["title"], row["last"], row["turns"]), ("图片", "图片", 1))

    async def test_first_turn_after_large_preamble(self):
        path = self.claude("pear", dict(type="progress", data="x" * 300000), user("pear", self.cwd, "Pear"))
        with path.open("r+b") as out:
            out.seek(100 * 1024 * 1024)
            out.write(b"\n" + line(dict(type="assistant", sessionId="pear", message=dict(content="Ripe"))))
        self.assertEqual(len((await self.page(query="pear ripe"))["items"]), 1)

    async def test_bounded_tail_and_cache(self):
        path = self.claude("forest", user("forest", self.cwd, "Trees"))
        with path.open("r+b") as out:
            out.seek(100 * 1024 * 1024)
            out.write(b"\n" + line(user("forest", self.cwd, "End")))
        with patch.object(history, "claude_log", wraps=history.claude_log) as read:
            first, = (await self.page())["items"]
            self.assertEqual(first["last"], "End")
            self.assertNotIn("turns", first)
            await self.page()
            self.assertEqual(read.call_count, 1)
            with path.open("ab") as out:
                out.write(line(dict(type="custom-title", customTitle="Green")))
            updated, = (await self.page())["items"]
            self.assertEqual(read.call_count, 2)
            self.assertEqual(first["ref"], updated["ref"])
            self.assertEqual(updated["title"], "Green")
        path.unlink()
        self.assertFalse((await self.page())["items"])

    async def test_hidden_and_missing(self):
        hidden, removed, temp = self.cwd / ".lab/work", self.cwd / "old", self.cwd / "scratch"
        hidden.mkdir(parents=True)
        temp.mkdir()
        self.enterContext(patch.object(history, "TEMPORARY", (str(temp),)))
        for sid, cwd in (("visible", self.cwd), ("hidden", hidden), ("missing", removed), ("temp", temp)):
            self.claude(sid, user(sid, cwd, "Pear " + sid))
        for filters in ({}, {"query": "  "}, {"agent": "claude"}):
            rows = (await self.page(**filters))["items"]
            self.assertEqual([r["title"] for r in rows], ["Pear visible"])
        self.assertEqual((await self.page(folder="scratch"))["items"], [])
        matches = (await self.page(query="pear"))["items"]
        self.assertEqual(len(matches), 4)
        self.assertEqual([r["title"] for r in matches if r.get("gone")], ["Pear missing"])
        self.assertEqual([r["title"] for r in matches if "gone" not in r], [
            r["title"] for r in matches if r["title"] != "Pear missing"])
        removed.mkdir()
        self.assertEqual(len((await self.page())["items"]), 2)
        self.assertNotIn("gone", (await self.page(query="missing"))["items"][0])
        removed.rmdir()
        self.assertEqual(len((await self.page())["items"]), 1)

    async def test_turn_coverage(self):
        for ext, sid in ((".zst", "archive"), ("", "plain")):
            codex(self.dirs, sid, self.cwd, response("user", "fruit"),
                  response("developer", "f" * (2 * history.WINDOW)), response("user", "more"), ext=ext)
        db_path = agy(self.dirs, "pond", self.cwd)
        with closing(sqlite3.connect(db_path, autocommit=True)) as db:
            db.executemany("insert into steps values(?,101,3,?,0)", [(i, b"") for i in range(3, 120)])
        rows = (await self.page())["items"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all("turns" not in row for row in rows))

    async def test_claude_continuations(self):
        old = self.claude("earlier", user("earlier", self.cwd, "Prologue"),
                          dict(type="continued-in", continuedInSessionId="middle"))
        middle = self.claude("middle", user("middle", self.cwd, "Chapter"))
        latest = self.claude("later", user("later", self.cwd, "Epilogue", session_id="middle"))
        for n, file in enumerate((old, middle, latest), 1):
            os.utime(file, (n, n))
        self.panes[TID] = dict(pane(TID), kind="claude", agent_session=dict(kind="id", value="earlier"))
        row, = (await self.page(limit=1))["items"]
        self.assertEqual((row["title"], row["at"], row["open"]), ("Epilogue", 3000, TID))
        selected = self.view.lookup(row["ref"], "claude")
        self.assertEqual(selected.sid, "later")
        self.assertEqual(selected.opened(self.panes), TID)
        self.assertFalse(selected.matches(self.panes[TID]))
        self.panes[TID]["agent_session"] = dict(kind="path", value=str(old))
        self.assertEqual(selected.opened(self.panes), TID)
        self.assertFalse(selected.matches(self.panes[TID]))
        self.panes[TID]["agent_session"] = dict(kind="id", value="later")
        self.assertTrue(selected.matches(self.panes[TID]))
        self.assertNotIn("turns", row)
        self.assertIsNone((await self.page(limit=1))["after"])

    async def cold_page(self, saved):
        self.enterContext(patch.dict(os.environ, HERDR_LINK_SHARED=str(self.home / "shared")))
        file = history.names_path(self.home)
        file.parent.mkdir()
        with closing(sqlite3.connect(file, autocommit=True)) as db:
            db.execute("create table names (id text primary key, title text not null)")
            for path, title in saved:
                db.execute("insert into names values (?,?)", (history.name_key("claude", path, path.stem), title))
        for i in range(80):
            sid = f"other-{i}"
            path = self.claude(sid, user(sid, self.cwd, sid))
            os.utime(path, (100 + i, 100 + i))
        index = self.view.index
        publish, resume = index.publish, threading.Event()
        read, opened = history.claude_log, set()

        def track(path, *args, **kwargs):
            opened.add(path.stem)
            return read(path, *args, **kwargs)

        def pause(*args):
            publish(*args)
            if len(index.rows) >= 40 and not resume.is_set():
                resume.wait(4)

        with patch.object(index, "publish", pause), patch.object(history, "claude_log", track):
            try:
                start = time.monotonic()
                first = await self.page()
                self.assertLess(time.monotonic() - start, 1)
                self.assertFalse(index.complete)
                self.assertEqual(len(first["items"]), 40)
                self.assertIsNotNone(first["after"])
                self.assertNotIn("other-0", opened)
                self.assertNotIn("link-50", opened)
                return first
            finally:
                resume.set()
                await self.view.task

    async def test_cold_claude_names(self):
        old = self.claude("old", user("old", self.cwd, "Old"), dict(type="continued-in", session_id="middle"))
        middle = self.claude("middle", user("middle", self.cwd, "Middle", continuedFromSessionId="old"))
        prior = self.claude("prior", user("prior", self.cwd, "Prior " * 4000))
        forward = put(self.dirs.claude[0] / 'projects/花"园/forward.jsonl', user("forward", self.cwd, "First"),
                      dict(type="continued-in", continuedInSessionId="next"))
        for n, path in enumerate((old, middle, prior, forward), 1):
            os.utime(path, (n, n))
        self.claude("last", user("last", self.cwd, "Generated", resumedFromSessionId="middle"))
        self.claude("new", user("new", self.cwd, "Another", session_id="prior"))
        self.claude("next", user("next", self.cwd, "After"))
        self.claude("fork", user("fork", self.cwd, "Separate", forkedFromSessionId="prior"))
        codex(self.dirs, "old", self.cwd, response("user", "Water"))
        agy(self.dirs, "pond", self.cwd)
        first = await self.cold_page([(middle, "Earlier"), (old, "Orchard"), (prior, "Garden"), (forward, "Flowers")])
        rows = {r["last"]: r for r in first["items"]}
        self.assertEqual(rows["Generated"]["title"], "Orchard")
        self.assertEqual(rows["Another"]["title"], "Garden")
        self.assertEqual(rows["After"]["title"], "Flowers")
        self.assertEqual(rows["Separate"]["title"], "Separate")
        self.assertEqual((rows["Water"]["agent"], rows["Water"]["title"]), ("codex", "Water"))
        self.assertEqual(rows["白鹅"]["title"], "鹅的故事")
        found, = (await self.page(query="Orchard"))["items"]
        self.assertEqual(found["ref"], rows["Generated"]["ref"])
        second = await self.page(after=first["after"])
        self.assertFalse({r["ref"] for r in second["items"]}.intersection(r["ref"] for r in first["items"]))

    async def test_cold_claude_unusable_links(self):
        loop = self.claude("loop", user("loop", self.cwd, "Loop", continuedFromSessionId="circular"))
        unreadable = self.claude("unreadable", user("unreadable", self.cwd, "Before"))
        gap = self.claude("gap", user("gap", self.cwd, "Gap", continuedFromSessionId="absent"))
        duplicate = self.claude("twice", user("twice", self.cwd, "One"))
        copy = put(duplicate.parent.parent / "second/twice.jsonl", user("twice", self.cwd, "Two"))
        for path in (loop, unreadable, gap, duplicate, copy):
            os.utime(path, (1, 1))
        for i in range(100):
            sid = f"link-{i}"
            parent = dict(continuedFromSessionId=f"link-{i+1}") if i < 99 else {}
            path = self.claude(sid, user(sid, self.cwd, sid, **parent))
            os.utime(path, (2, 2))
        self.claude("broken", user("broken", self.cwd, "Broken", continuedFromSessionId="gap"))
        self.claude("ambiguous", user("ambiguous", self.cwd, "Ambiguous", continuedFromSessionId="twice"))
        self.claude("circular", user("circular", self.cwd, "Circular", continuedFromSessionId="loop"))
        self.claude("recent", user("recent", self.cwd, "Recent", continuedFromSessionId="unreadable"))
        self.claude("long", user("long", self.cwd, "Long", continuedFromSessionId="link-0"))
        read = history.claude_log

        def load(file, *args, **kwargs):
            if file == unreadable:
                raise PermissionError()
            return read(file, *args, **kwargs)

        with patch.object(history, "claude_log", load):
            first = await self.cold_page([(loop, "Loop name"), (unreadable, "Old name"), (path, "Distant name"),
                                          (gap, "Incomplete"), (duplicate, "Unsure")])
        for row in first["items"][:5]:
            self.assertEqual(row["title"], row["last"])
        self.assertEqual({r["title"] for r in first["items"][:5]}, {"Broken", "Circular", "Recent", "Long", "Ambiguous"})

    async def test_codex_forks(self):
        def thread(sid, answer, **fields):
            return codex(self.dirs, sid, self.cwd, response("user", "Continue"),
                         response("assistant", answer), **fields)

        paths = [thread("a", "One"), thread("b", "One", forked_from_id="a"),
                 thread("c", "Two", forked_from_id="a"), thread("d", "One"),
                 thread("e", "Old", session_id="original"), thread("f", "New", session_id="original")]
        for n, file in enumerate(paths, 1):
            os.utime(file, (n, n))
        rows = (await self.page())["items"]
        self.assertEqual([self.view.lookup(r["ref"], "codex").sid for r in rows], ["f", "d", "c", "b"])
        self.assertEqual([r["last"] for r in rows], ["New", "One", "Two", "One"])
        selected = self.view.lookup(rows[-1]["ref"], "codex")
        self.assertEqual(selected.ids, ("b",))
        self.assertIn("a", selected.aliases)

    async def test_fork_sharing_compacted_history(self):
        parent = codex(self.dirs, "parent", self.cwd, response("user", "Pears"),
                       response("assistant", "Sweet"))
        link = dict(thread_id="parent", end_byte_offset=parent.stat().st_size)
        copy = codex(self.dirs, "copy", self.cwd, forked_from_id="parent", history_base=link)
        branch = codex(self.dirs, "branch", self.cwd, response("user", "Apples"),
                       forked_from_id="parent", history_base=link)
        for n, file in enumerate((parent, copy, branch), 1):
            os.utime(file, (n, n))
        self.panes[TID] = dict(pane(TID), kind="codex", agent_session=dict(kind="id", value="parent"))
        items = (await self.page())["items"]
        self.assertEqual([(i["last"], i["open"]) for i in items], [("Apples", None), ("Sweet", TID)])
        self.assertEqual([self.view.lookup(i["ref"], "codex").sid for i in items], ["branch", "copy"])
        self.panes[TID]["agent_session"] = dict(kind="path", value=str(parent))
        self.assertIsNone(self.view.lookup(items[0]["ref"], "codex").opened(self.panes))

    async def test_cold_compaction(self):
        original = codex(self.dirs, "old", self.cwd, response("user", "Garden"))
        middle = self.claude("pear", user("pear", self.cwd, "Pear"))
        newest = codex(self.dirs, "new", self.cwd, response("assistant", "Grass"),
                       forked_from_id="old", history_base=dict(thread_id="old", end_byte_offset=original.stat().st_size))
        for n, path in enumerate((original, middle, newest), 1):
            os.utime(path, (n, n))
        index = self.view.index
        original_read = index.read

        def slow_read(path, *args, **kwargs):
            if path == newest:
                time.sleep(.13)  # trigger partial publication before the middle row
            return original_read(path, *args, **kwargs)

        seen = []
        publish = index.publish

        def snapshot(*args):
            publish(*args)
            seen.append([r.sid for r in index.rows])

        with patch.object(index, "read", slow_read), patch.object(index, "publish", snapshot):
            page = await self.page()
        self.assertEqual(seen[0], ["new"])
        self.assertEqual(seen[-1], ["new", "pear", "old"])
        self.assertEqual([r["last"] for r in page["items"]], ["Grass", "Pear", "Garden"])
        self.assertEqual(page["items"][0]["turns"], 1)

    async def test_compaction_and_ambiguity(self):
        first = codex(self.dirs, "abc", self.cwd, response("user", "Garden"))
        link = dict(thread_id="abc", end_byte_offset=first.stat().st_size)
        with first.open("ab") as out:
            out.write(line(response("user", "discarded")))
        codex(self.dirs, "abc", self.cwd, response("assistant", "Grass"), suffix="_tail", history_base=link)
        row, = (await self.page())["items"]
        self.assertEqual((row["title"], row["last"], row["turns"]), ("Garden", "Grass", 1))
        codex(self.dirs, "abc", self.cwd, response("assistant", "Other"), suffix="_side", history_base=link)
        self.assertFalse((await self.page())["items"])

    async def test_page_nonces(self):
        for sid in ("a", "b", "c", "d", "e"):
            path = self.claude(sid, user(sid, self.cwd, "Pear " + sid))
            os.utime(path, (1, 1))
        await self.page()
        await self.view.task
        for i, filters in enumerate(({}, dict(agent="claude", folder="My Garden", query="pear"))):
            after = None
            for page, expected in enumerate(("ab", "cd", "e")):
                nonce = f"history_{i}_{page}"
                reply = await self.view.page(dict(nonce=nonce, after=after, limit=2, **filters), 1)
                with self.subTest(filters=filters, page=page):
                    self.assertEqual(reply["nonce"], nonce)
                self.assertEqual([r["title"] for r in reply["items"]], ["Pear " + s for s in expected])
                after = reply["after"]
                self.assertEqual(after is None, page == 2)

    async def test_cursors(self):
        for sid in ("a", "b", "c"):
            path = self.claude(sid, user(sid, self.cwd, sid))
            os.utime(path, (1, 1))
        first = await self.page(limit=1)
        self.claude("new", user("new", self.cwd, "Just added"))
        self.assertEqual((await self.page())["items"][0]["title"], "Just added")
        next_page = await self.page(after=first["after"])
        self.assertEqual([r["title"] for r in next_page["items"]], ["b", "c"])
        self.assertEqual(next_page, await self.page(after=first["after"]))
        self.assertIsNone(next_page["after"])
        with self.assertRaises(Reject):
            await self.page(after=first["after"], query="other")
        with self.assertRaises(Reject):
            await self.page(limit=True)
        with self.assertRaises(Reject):
            await self.page(after="madeup")

    async def test_large_claude_history(self):
        for i in range(3000):
            sid = f"thread-{i:04d}"
            entries = []
            for turn in range(12):
                entries.extend((user(sid, self.cwd, f"Question {i} " + "garden " * 20),
                                dict(type="assistant", sessionId=sid,
                                     message=dict(content=f"Answer {i} / {turn}. " + "explanation " * 340))))
            entries.append(dict(type="assistant", sessionId=sid, message=dict(content=[])))
            path = self.claude(sid, *entries)
            os.utime(path, (i, i))
        start = time.monotonic()
        first = await self.page()
        delay = time.monotonic() - start
        self.assertEqual(len(first["items"]), 40)
        self.assertLess(delay, .4)
        self.assertIsNotNone(first["after"])
        await self.view.task
        index = self.view.index
        self.assertTrue(index.complete)
        self.assertEqual(len(index.rows), 3000)
        for i, row in enumerate(reversed(index.rows)):
            self.assertTrue(row.title.startswith(f"Question {i} "))
            self.assertTrue(row.last.startswith(f"Answer {i} / 11. "))
            self.assertEqual(row.turns, 12)
        self.assertLess(sum(len(m[3]) for _, seg in index.cache.values() for m in seg.messages), 20_000_000)
        match, = (await self.page(query="garden ANSWER 2108"))["items"]
        self.assertEqual(match["at"], 2108000)

    async def test_search_yields(self):
        index = self.view.index
        index.rows = tuple(history.Conversation("claude", str(i), (self.cwd / str(i),), (str(i),),
                           str(self.cwd), "标题", 3000-i, 1, "问题 " + str(i), "风景和水面" * 1200)
                           for i in range(3000))
        index.complete = True
        self.view.task = asyncio.get_running_loop().create_future()
        self.addCleanup(self.view.task.cancel)
        gaps = []

        async def heartbeat():
            # Measure how long the search owns the loop, excluding time the
            # entire test process was descheduled by other suites.
            last = time.thread_time()
            while True:
                await asyncio.sleep(0)
                current = time.thread_time()
                gaps.append(current - last)
                last = current

        tick = asyncio.create_task(heartbeat())
        try:
            found, = (await self.page(query="问题 水面 2567"))["items"]
            self.assertEqual(found["at"], 433)
            index.rows = tuple(history.Conversation("claude", str(i), (self.cwd / str(i),), (str(i),),
                               str(self.cwd), "Title", 5000-i, 1, "ß " * 20000 + "Orchard", "Done")
                               for i in range(40))
            hits = (await self.page(query="orchard"))["items"]
            self.assertEqual(len(hits), 40)
            self.assertTrue(all("Orchard" in r["match"]["text"] for r in hits))
            await asyncio.sleep(.005)
            self.assertLess(max(gaps), .015)
        finally:
            tick.cancel()
            await asyncio.gather(tick, return_exceptions=True)

    async def test_shared_pages_and_launch_targets(self):
        for i in range(400):
            path = codex(self.dirs, f"thread{i}", self.cwd, *[
                item("UserMessage", str(n), content=f"question {i} {n} " + "x" * 1000) for n in range(20)])
            os.utime(path, (i, i))
        await self.page()
        await self.view.task
        index = self.view.index
        self.assertLess(sum(len(m[3]) for _, seg in index.cache.values() for m in seg.messages), 900_000)
        for _ in range(96):
            first = await self.page()
            await self.view.task
        self.assertEqual(len(self.view.pages), 96)
        self.assertEqual(len({id(cursor[1]) for cursor in self.view.pages.values()}), 1)
        ref = first["items"][0]["ref"]
        self.assertEqual(self.view.lookup(ref, "codex").launch_folder(), str(self.cwd))
        folder = self.dirs.codex[0] / "sessions"
        folder.rename(folder.with_name("archived"))
        await self.page()
        await self.view.task
        self.view.disconnect()
        self.assertFalse(index.cache or index.rows or self.view.pages)
        self.assertFalse(any(r.first or r.last or r.title for r in self.view.refs.values()))
        row = self.view.lookup(ref, "codex")
        self.assertEqual(row.sid, "thread399")
        with self.assertRaisesRegex(Reject, "gone"):
            row.launch_folder()
        folder.with_name("archived").rename(folder)
        self.assertEqual(row.launch_folder(), str(self.cwd))

    async def test_late_codex_cut(self):
        path = codex(self.dirs, "base", self.cwd, response("user", "Start"),
                     response("assistant", "Middle"), response("user", "Cut here"))
        offset = path.stat().st_size
        with path.open("ab") as out:
            out.write(line(response("user", "Not in fork")))
        await self.page()
        codex(self.dirs, "fork", self.cwd, forked_from_id="base",
              history_base=dict(thread_id="base", end_byte_offset=offset))
        for _ in range(2):
            matches = (await self.page(query="cut"))["items"]
            self.assertEqual([(r["title"], r["last"], r["turns"]) for r in matches], [("Start", "Cut here", 2)])

    async def test_cancel(self):
        self.claude("a", user("a", self.cwd, "sample"))
        stop = threading.Event()
        stop.set()
        self.view.index.demand = time.monotonic() + 60
        self.view.index.scan(stop)
        self.assertFalse(self.view.index.complete)
        self.assertFalse(self.view.index.rows)

    async def test_new_name_is_found_at_once(self):
        self.enterContext(patch.dict(os.environ, HERDR_LINK_SHARED=str(self.home / "shared")))
        old = self.claude("a", user("a", self.cwd, "How do plums grow?"))
        self.claude("b", user("b", self.cwd, "And in winter?", continuedFromSessionId="a"))
        self.claude("c", user("c", self.cwd, "Pears"))
        log = codex(self.dirs, "d", self.cwd, item("UserMessage", "u", content="Apples"))
        os.utime(old, (1, 1))
        index = self.view.index
        file = history.names_path(self.home)
        file.parent.mkdir()

        def name(agent, path, sid, title):
            with closing(sqlite3.connect(file, autocommit=True)) as db:
                db.execute("create table if not exists names (id text primary key, title text not null)")
                db.execute("insert or replace into names values (?,?)", (history.name_key(agent, path, sid), title))
            self.view.named((agent, path, sid, title))

        async def titles(query):
            return sorted(r["title"] for r in (await self.page(query=query))["items"])

        everything = await titles("~")
        self.assertEqual(everything, ["And in winter?", "Apples", "Pears"])
        resume, scan = threading.Event(), index.scan

        def early(stop):
            scan(stop)  # this one has read the store before the names are in it
            resume.wait(5)

        with patch.object(index, "scan", early):
            begun = time.monotonic()
            await titles("~")
            name("claude", old, "a", "Summer")
            name("claude", old, "a", "Spring")
            name("codex", log, "d", "Autumn")
            # The name of an older part belongs to its continuation.
            self.assertEqual(await titles("spring"), ["Spring"])
            self.assertEqual(await titles("autumn"), ["Autumn"])
            self.assertEqual(await titles("summer"), [])
            self.assertEqual(await titles("~"), ["Autumn", "Pears", "Spring"])
            self.assertLess(time.monotonic() - begun, 1)
            resume.set()
            await self.view.task
        self.assertEqual(await titles("~"), ["Autumn", "Pears", "Spring"])
        await self.view.task
        self.assertEqual(await titles("spring"), ["Spring"])
        self.assertFalse(self.view.given)
        self.assertEqual(sorted(r.name for r in index.rows), ["", "Autumn", "Spring"])

    async def test_one_unreadable_step_keeps_the_conversation_in_the_list(self):
        path = agy(self.dirs, "fox", self.cwd)
        with closing(sqlite3.connect(path, autocommit=True)) as db:
            db.execute("insert into steps values(9,15,3,?,0)", (b"\xff" * 11,))
        row, = (await self.page())["items"]
        self.assertEqual((row["title"], row["last"]), ("鹅的故事", "白鹅"))

    def test_store_addresses(self):
        for name in ("a b.db", "50% #1?.db", "鹅.db"):
            path = self.home / name
            self.assertEqual(history.sqlite_uri(path), path.as_uri())
            with closing(sqlite3.connect(path)) as db:
                db.execute("create table t (a)")
            with closing(sqlite3.connect(history.sqlite_uri(path) + "?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("select name from sqlite_master").fetchall(), [("t",)])

    async def test_partial_page(self):
        for n in (1, 2, 3):
            path = self.claude(str(n), user(str(n), self.cwd, str(n)))
            os.utime(path, (n, n))
        await self.page()
        index = self.view.index
        complete, resume = index.rows, threading.Event()
        index.rows, index.complete = complete[:1], False

        def finish(stop):
            resume.wait(2)
            index.rows, index.complete = complete, True

        with patch.object(index, "scan", finish):
            first = await self.page()
            resume.set()
            self.assertEqual([r["title"] for r in first["items"]], ["3"])
            self.assertIsNotNone(first["after"])
            next_page = await self.page(after=first["after"])
            self.assertEqual([r["title"] for r in next_page["items"]], ["2", "1"])
            self.assertIsNone(next_page["after"])


def listing(phone, **filters):
    # The worker's isolated HOME lives below .lab or the system temp directory.
    filters.setdefault("query", "~")
    key = phone.issue("history.list", **filters)
    return phone.get("history", lambda m: m["nonce"] == key)["items"]


class Launch(unittest.TestCase):
    def test_folder_boundaries(self):
        for folder in ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders",
                       "/project/.lab", "/Users/me/.code/work"):
            self.assertTrue(history.search_only(folder))
            self.assertTrue(history.search_only(folder + "/child"))
        for folder in ("/tmp2", "/private/tmp-not", "/var/folders2", "/Users/me/app.v2"):
            self.assertFalse(history.search_only(folder))

    def test_ready_and_changed_recipient(self):
        for sid in (NEW, "different"):
            with self.subTest(sid=sid), fixture(real_worker=True) as (phone, server):
                record(phone.base, "claude", phone.base, sid=sid)
                row, = listing(phone)
                request = dict(kind="claude", access="ask", resume=row["ref"], text="first pear")
                pending = phone.act("launch", "pending", **request)
                phone.outcome(pending["nonce"], code="" if sid == NEW else "not_sent")
                self.assertEqual([v["text"] for v in server.items[NEW]], ["first pear"] if sid == NEW else [])

    def test_existing_and_gone(self):
        with fixture(real_worker=True) as (phone, server):
            self.assertIn("history", phone.features)
            missing = phone.base / "removed"
            record(phone.base, "codex", missing, sid=TID)
            row, = listing(phone)
            self.assertEqual(row["open"], TID)
            self.assertEqual(row["openKey"], phone.cards[TID]["key"])
            self.assertIs(row["gone"], True)
            request = dict(kind="codex", resume=row["ref"], text="do not paste")
            self.assertEqual(phone.act("launch", code="open", **request)["id"], TID)
            server.panes[TID]["agent_session"] = None
            phone.act("launch", "rejected", "folder_gone", **request)
            for extra in (dict(path="anything"), dict(ref=TID), dict(kind="shell")):
                phone.act("launch", "rejected", "invalid", **(request | extra))
            for extra in (dict(resume="h_missing"), dict(kind="agy")):
                phone.act("launch", "rejected", "gone", **(request | extra))
            phone.finish()
            phone.start()
            phone.act("launch", "rejected", "gone", **request)
            self.assertFalse(server.effects)

    def test_launch(self):
        for agent, switch in (("claude", "--resume"), ("codex", "resume"), ("agy", "--conversation")):
            for access in ("full", "ask"):
                with self.subTest(agent=agent, access=access), fixture(real_worker=True) as (phone, server):
                    folder = phone.base / "start"
                    folder.mkdir()
                    record(phone.base, agent, folder)
                    if agent == "claude" and access == "full":
                        cli = phone.base / "claude"
                        cli.write_text("#!/bin/sh\necho '2.1.354 (Claude Code)'\n")
                        cli.chmod(0o755)
                    row, = listing(phone)
                    self.assertEqual(row["path"], "~/start")
                    request = dict(kind=agent, access=access, resume=row["ref"], nonce="old_thread")
                    answer = phone.act("launch", **request)
                    self.assertEqual(phone.act("launch", **request), answer)
                    phone.act("launch", "rejected", "mismatch", **(request | dict(resume="h_missing")))
                    self.assertEqual(server.effects[0][1]["cwd"], str(folder))
                    args = [switch, NEW]
                    if agent == "claude" and access == "full":
                        mod, = (phone.base / ".config/herdr/claude-link").glob("mod-*")
                        args += ["--plugin-dir", str(mod)]
                    if access == "full":
                        args.append("--dangerously-bypass-approvals-and-sandbox" if agent == "codex"
                                    else "--dangerously-skip-permissions")
                    self.assertEqual(server.effects[1][1]["args"], args)
                    self.assertEqual(len(server.effects), 2)

    def test_first_message(self):
        for agent in ("claude", "codex", "agy"):
            for access in ("full", "ask"):
                with self.subTest(agent=agent, access=access), fixture(real_worker=True) as (phone, server):
                    if access == "full":
                        timeline = Timeline(server, phone.base, {}, agent)
                        folder = Path(phone.base) / "work" / ("agy3" if agent == "agy" else "repo/sub")
                    else:
                        folder = phone.base
                        server.start_status = "blocked"
                        server.start_screen = trust_screen(agent, "~", home=agent == "claude")
                    record(phone.base, agent, folder)
                    row, = listing(phone)
                    request = dict(kind=agent, access=access, resume=row["ref"], text="first pear", nonce="resume_new")
                    pending = phone.act("launch", "pending", **request)
                    self.assertTrue(pending["created"])
                    final = phone.outcome(pending["nonce"], code="not_sent" if access == "ask" else "", timeout=12)
                    self.assertEqual(phone.act("launch", code=final["code"], **request), final)
                    if access == "ask":
                        self.assertEqual(len(server.effects), 2)
                    else:
                        timeline.check_answer()
                        self.assertEqual([v["text"] for v in server.items[NEW]], ["first pear"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
