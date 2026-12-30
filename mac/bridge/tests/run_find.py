"""Search and detail pages on invented conversations, through the bridge."""
import asyncio
import base64
from compression import zstd
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import threading
import time
import tracemalloc
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import run_feed as logs
from run_feed import AGY, CLAUDE, CODEX, agy_call, agy_result, append, item, msg, pb
from feed import _history, _large, _pages, _proto, _shared
from feeds import validate
from wire import Reject
import worker


class Reading(unittest.IsolatedAsyncioTestCase):
    tid = logs.EchoTests.tid
    stamp = logs.EchoTests.stamp
    prepare = logs.EchoTests.prepare
    write = logs.EchoTests.write
    answer = logs.EchoTests.answer
    read = logs.EchoTests.read

    def request(self, kind, **fields):
        return validate(dict(type="feed." + kind, id=self.tid, gen=self.gen, nonce="request1") | fields)

    async def ask(self, kind, **fields):
        request = self.request(kind, **fields)
        before = len(self.frames)
        op = getattr(self.feeds, kind) if kind in ("find", "around") else self.feeds.more
        await op(request, self.feeds.active)
        self.assertEqual(len(self.frames), before + 1)
        frame = self.frames[-1]
        self.assertEqual((frame["type"], frame["gen"], frame["nonce"], frame["id"]),
                         ({"find": "feed.found", "before": "feed.page"}.get(kind, request["type"]), self.gen, "request1", self.tid))
        return frame

    async def only(self, query):
        """The one hit. One request looks for a quarter of a second, and a busy Mac needs more of them."""
        page = await self.ask("find", query=query)
        hits = list(page["hits"])
        while "next" in page:
            page = await self.ask("find", query=query, after=page["next"])
            hits += page["hits"]
        hit, = hits
        return hit

    async def open(self, limit=3):
        snap = await self.read(limit=limit)
        self.gen = snap["gen"]
        return snap

    def output(self, raw, truncated=False):
        if self.agent == AGY:
            self.log.step(80, 132, agy_result("RunCommand", b"", raw),
                          call=agy_call("key", "run_command", CommandLine="date"))
        elif self.agent == CLAUDE:
            result = logs.end_call("key")
            result["toolUseResult"] = dict(stdout=raw, truncated=truncated)
            append(self.log.paths[CLAUDE], logs.start_call("key"), result)
        else:
            append(self.log.paths[CODEX], item("CommandExecution", "key", command="date",
                                               aggregated_output=raw, truncated=truncated))

    def growing(self, text, done=False):
        if self.agent == AGY:
            self.log.step(90, 15, pb((8, text), (3, "private")), status=3 if done else 8)
        elif self.agent == CLAUDE:
            row = dict(type="assistant", uuid="answer", sessionId="garden",
                       message=dict(content=[dict(type="thinking", thinking="private"),
                                             dict(type="text", text=text)]))
            if done:
                row["message"]["stop_reason"] = "end_turn"
            append(self.log.paths[CLAUDE], row)
        else:
            append(self.log.paths[CODEX], item("AgentMessage", "answer", started=not done, content=text))

    async def test_messages_and_neighbours(self):
        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                ids = [self.write(n, f"😀山 ＦoＯ\n雪 {n}")[0] for n in range(1, 44)]
                self.output("foo 雪 private")
                self.growing("foo 雪 Straße")
                snap = await self.open()
                reader = self.feeds.cache[self.tid]
                live = reader.handle
                self.assertEqual((await self.ask("find", query="private"))["hits"], [])
                hit = await self.only("ＳＴＲＡＳＳＥ")
                self.assertEqual(hit["item"], snap["items"][-1]["id"])
                self.assertEqual(hit["marks"], [[6, 6]])
                args = dict(query="雪 foo")
                hits = []
                while True:
                    found = await self.ask("find", **args)
                    self.assertLessEqual(len(found["hits"]), 20)
                    hits.extend(found["hits"])
                    if "next" not in found:
                        break
                    args["after"] = found["next"]
                self.assertEqual([h["item"] for h in hits], [hit["item"]] + ids[::-1])
                self.assertEqual(hits[1]["role"], "user")
                self.assertEqual(hits[1]["text"], "😀山 ＦoＯ 雪 43")
                self.assertEqual(hits[1]["marks"], [[4, 3], [8, 1]])
                around = await self.ask("around", item=ids[2])
                self.assertEqual([row["id"] for row in around["items"]], ids[:5])
                self.assertEqual(around["item"], ids[2])
                self.assertTrue(all(not k.startswith("_") for row in around["items"] for k in row))
                # Boundary neighbours: oldest and newest items.
                oldest = await self.ask("around", item=ids[0])
                self.assertEqual([row["id"] for row in oldest["items"]][-2:], ids[1:3])
                newest = await self.ask("around", item=hit["item"])
                self.assertEqual(newest["items"][-1]["id"], hit["item"])
                self.assertEqual(len(newest["items"]), 3)
                # Phone-sent user nonce is preserved in feed.around just like feed.page.
                self.feeds.label((self.tid, self.gen, ids[2]), "phone_nonce1")
                marked = await self.ask("around", item=ids[2])
                self.assertEqual(marked["items"][2]["nonce"], "phone_nonce1")
                self.assertEqual(await reader.run(live._cursor), snap["cursor"])
                self.assertEqual(reader.recent["cursor"], snap["cursor"])
                with self.assertRaisesRegex(Reject, "gone"):
                    await self.ask("around", item="no-such-id")
                with self.assertRaisesRegex(Reject, "gone"):
                    await self.ask("find", gen="another", query="foo")
                self.growing("finished", True)
                delta = await self.read()
                self.assertEqual(delta["type"], "feed.delta")
                fresh = await self.only("finished")
                self.assertEqual(fresh["item"], hit["item"])
                self.assertEqual((await self.ask("find", query="Straße"))["hits"], [])
                self.assertEqual((await self.ask("around", item=hit["item"]))["items"][-1]["text"], "finished")

    def test_unicode_marks(self):
        cases = [
            ("ß" + "e\u0301", "é", [[1, 2]]),
            ("ß" + "e\u0301", "ss", [[0, 1]]),
            ("aßb", "as", [[0, 2]]),
            ("a\ufb01b", "af", [[0, 2]]),
            ("😀😀中文 ＦｏＯ", "foo", [[7, 3]]),
            ("😀😀中文 ＦｏＯ", "😀", [[0, 2], [2, 2]]),
            ("ｶﾞｷﾞ", "ガ", [[0, 2]]),
            ("a" * 100 + "z" * 130 + "b" * 100, "z" * 130, [[30, 130]]),
        ]
        for text, query, want in cases:
            with self.subTest(text=text, query=query):
                words = tuple(dict.fromkeys(_history._fold(query).split()))
                hit = _history.match({"id": "m1", "kind": "assistant", "text": text}, words)
                self.assertIsNotNone(hit)
                self.assertEqual(hit["marks"], want)
                self.assertLessEqual(len(hit["text"]), 160)
                utf16_len = len(hit["text"].encode("utf-16-le")) // 2
                for start, length in hit["marks"]:
                    self.assertGreater(length, 0)
                    self.assertGreaterEqual(start, 0)
                    self.assertLessEqual(start + length, utf16_len)

    async def test_continuation_and_rotation(self):
        self.prepare(CODEX)
        path = self.log.paths[CODEX]
        self.write(1, "old")
        base = dict(thread_id="garden", end_byte_offset=path.stat().st_size)
        self.write(2, "omitted")
        await self.open()
        old = self.gen
        leaf = path.with_name("rollout-0002-garden_next.jsonl")
        append(leaf, logs.meta(history_base=base), msg(3, "new"))
        self.gen = (await self.read())["gen"]
        self.assertNotEqual(self.gen, old)
        self.assertEqual((await self.ask("find", query="omitted"))["hits"], [])
        hit = await self.only("old")
        rows = (await self.ask("around", item=hit["item"]))["items"]
        self.assertEqual([r["text"] for r in rows], ["0", "old", "new"])
        replacement = path.with_suffix(".replacement")
        append(replacement, logs.meta(history_base=base), msg(4, "rotated"))
        replacement.replace(leaf)
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("find", query="new")
        self.gen = (await self.read())["gen"]
        self.assertEqual((await self.ask("find", query="rotated"))["hits"][0]["text"], "rotated")

    async def test_replacement_invalidates_paused_search_and_zst(self):
        # Claude replacement invalidates a paused search before poll notices.
        self.prepare(CLAUDE)
        path = self.log.paths[CLAUDE]
        for n in range(1, 26):
            self.write(n, f"alpha {n}")
        await self.open()
        first = await self.ask("find", query="alpha")
        self.assertIn("next", first)
        replacement = path.with_suffix(".replacement")
        append(replacement, dict(type="user", uuid="fresh1", sessionId="garden",
                                 message=dict(role="user", content="reborn")))
        replacement.replace(path)
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("find", query="alpha", after=first["next"])
        self.gen = (await self.read())["gen"]
        self.assertEqual((await self.ask("find", query="reborn"))["hits"][0]["text"], "reborn")

        # Antigravity DB replacement invalidates a paused search before poll notices.
        self.prepare(AGY)
        for n in range(1, 26):
            self.write(n, f"beta {n}")
        await self.open()
        first = await self.ask("find", query="beta")
        self.assertIn("next", first)
        db_path = self.log.path
        alt = db_path.with_suffix(".replacement")
        alt.write_bytes(db_path.read_bytes())
        alt.replace(db_path)
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("find", query="beta", after=first["next"])

        # Codex zstd-compressed rollout search and around.
        self.prepare(CODEX)
        raw_path = self.log.paths[CODEX]
        self.write(1, "archived 雪")
        self.write(2, "second")
        zst_path = raw_path.with_suffix(".jsonl.zst")
        zst_path.write_bytes(zstd.compress(raw_path.read_bytes()))
        raw_path.rename(raw_path.with_suffix(".bak"))
        await self.open()
        hit = await self.only("雪")
        around = await self.ask("around", item=hit["item"])
        self.assertEqual([r["text"] for r in around["items"]], ["0", "archived 雪", "second"])

    def test_oversized_json_line_cuts(self):
        # Verify _Log.line never corrupts JSON or UTF-8 when cutting at 512 KiB.
        base = Path(self.log.root) if hasattr(self, "log") else None
        if base is None:
            self.prepare(CLAUDE)
            base = self.log.paths[CLAUDE].parent
        cases = [
            ("backslash", "a" * (512 * 1024 - 1) + "\n" + "b" * (700 * 1024), True),
            ("unicode_escape", "a" * (512 * 1024 - 3) + "雪" + "b" * (700 * 1024), True),
            ("surrogate_pair", "a" * (512 * 1024 - 6) + "😀" + "b" * (700 * 1024), True),
            ("utf8_multibyte", "a" * (512 * 1024 - 1) + "雪" + "b" * (700 * 1024), False),
        ]
        for label, payload, ascii_mode in cases:
            with self.subTest(label=label):
                p = base / f"cut-{label}.jsonl"
                row = {"type": "user", "uuid": "u1", "sessionId": "s1",
                       "message": {"role": "user", "content": [
                           {"type": "tool_result", "content": payload},
                           {"type": "text", "text": "after-giant"},
                       ]}}
                raw = (json.dumps(row, ensure_ascii=ascii_mode) + "\n").encode("utf-8")
                p.write_bytes(raw)
                with ExitStack() as stack:
                    log = _history._Log((p, "s1", p.stat(), len(raw)), stack, lambda: None, True)
                    cut = log.line(0)
                    parsed = json.loads(cut)
                    parsed["message"]["content"][0]["content"].encode("utf-8")
                    self.assertEqual(parsed["message"]["content"][1]["text"], "after-giant")

    async def test_cancel_and_live_page(self):
        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                for n in range(1, 30):
                    self.write(n, "match")
                snap = await self.open()
                for mode in ("new", "empty", "close"):
                    started, release = threading.Event(), threading.Event()
                    original = _history.match

                    def block(*args):
                        started.set()
                        release.wait(5)
                        return original(*args)

                    with patch.object(_history, "match", block):
                        pending = asyncio.create_task(self.feeds.find(
                            self.request("find", query="match", nonce="obsolete"), self.feeds.active))
                        try:
                            self.assertTrue(await asyncio.to_thread(started.wait, 2))
                            if mode == "new":
                                page = await self.ask("before", before=snap["items"][0]["id"], limit=2)
                                self.assertEqual(len(page["items"]), 2)
                                self.write(40, "live")
                                self.assertEqual((await self.read())["type"], "feed.delta")
                            if mode == "close":
                                self.feeds.close()
                            else:
                                query = "live" if mode == "new" else ""
                                newer = self.feeds.find(self.request("find", query=query), self.feeds.active)
                        finally:
                            release.set()
                        await pending
                        if mode != "close":
                            await newer
                        self.assertFalse(any(f.get("nonce") == "obsolete" for f in self.frames))
                        if mode == "new":
                            self.assertEqual(self.frames[-1]["hits"][0]["text"], "live")

    async def test_detail_tail_cuts_and_cleaning(self):
        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                secret = "sk-" + "x"*40
                private = "-----BEGIN PRIVATE KEY-----\n" + "p"*70000 + "\n-----END PRIVATE KEY-----"
                raw = ("x"*65529 + " " + secret + "\n" + private + "\n" +
                       "雪"*110000 + "\n\x1b[31mfinished\x1b[m\n")
                expected = raw.replace(secret, "[已隐藏]").replace(private, "[已隐藏]").replace(
                    "\x1b[31m", "").replace("\x1b[m", "")
                self.output(raw)
                key = (await self.open())["items"][-1]["id"]
                old = await self.ask("detail", item=key)
                self.assertEqual(old["body"], expected.encode()[:262144].decode("utf-8", "ignore"))
                self.assertTrue(old["truncated"])
                self.assertFalse(set(old) & {"from", "tail", "next", "cut"})
                args = dict(page=True, item=key)
                body = ""
                while True:
                    answer = await self.ask("detail", **args)
                    self.assertFalse(answer["truncated"])
                    self.assertEqual(answer["from"], dict(line=body.count("\n") + 1))
                    self.assertTrue(0 < len(answer["body"].encode()) <= 65536)
                    if not body:
                        self.assertTrue(answer["tail"].endswith("finished\n"))
                        self.assertLessEqual(len(answer["tail"].encode()), 4096)
                        with self.assertRaisesRegex(Reject, "gone"):
                            await self.ask("detail", page=True, item="other", after=answer["next"])
                    else:
                        self.assertNotIn("tail", answer)
                    if body and not body.endswith("\n") or "next" in answer and not answer["body"].endswith("\n"):
                        self.assertTrue(answer["cut"])
                    body += answer["body"]
                    if "next" not in answer:
                        break
                    args["after"] = answer["next"]
                self.assertEqual(body, expected)

    async def test_stale_and_prefix(self):
        self.prepare(AGY)
        self.output("start\n"*20000)
        key = (await self.open())["items"][-1]["id"]
        first = await self.ask("detail", page=True, item=key)
        self.output("other\n"*20000)
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("detail", page=True, item=key, after=first["next"])
        self.prepare(CODEX)
        self.output("part\n"*20000, truncated=True)
        key = (await self.open())["items"][-1]["id"]
        first = await self.ask("detail", page=True, item=key)
        self.assertNotIn("tail", first)
        self.assertFalse(first["truncated"])
        second = await self.ask("detail", page=True, item=key, after=first["next"])
        self.assertTrue(second["truncated"])
        self.assertNotIn("next", second)
        # Single-page truncated output has truncated=True and no tail/next.
        self.prepare(CLAUDE)
        self.output("short prefix\n", truncated=True)
        key = (await self.open())["items"][-1]["id"]
        only = await self.ask("detail", page=True, item=key)
        self.assertTrue(only["truncated"])
        self.assertNotIn("tail", only)
        self.assertNotIn("next", only)

    async def test_patch_positions(self):
        self.prepare(CODEX)
        changes, expected, starts = {}, b"", {}
        files = [
            ("src/a.py", 4, [
                "diff --git a/src/a.py b/src/a.py",
                "index 1111111..2222222 100644",
                "--- a/src/a.py",
                "+++ b/src/a.py",
                "@@ -4,12000 +9,12002 @@",
            ]),
            ("字/b.txt", 20, [
                'diff --git "a/\\345\\255\\227/b.txt" "b/\\345\\255\\227/b.txt"',
                "new file mode 100644",
                "--- /dev/null",
                '+++ "b/\\345\\255\\227/b.txt"',
                "@@ -20,12000 +25,12002 @@",
            ]),
        ]
        for name, start, header in files:
            lines = header + ["-before", "+++ text", "+after", "+" + "字"*50000] + [" 中文"]*11999
            old, new = start, start + 5
            for line in lines:
                starts[len(expected)] = (name, old, new)
                expected += (line + "\n").encode()
                if line not in header:
                    old += not line.startswith("+")
                    new += not line.startswith("-")
            changes[name] = dict(type="update", unified_diff="\n".join(lines) + "\n")
        append(self.log.paths[CODEX], item("FileChange", "patch", changes=changes))
        key = (await self.open())["items"][-1]["id"]
        data = b""
        args = dict(item=key, page=True)
        while True:
            page = await self.ask("detail", **args)
            self.assertTrue(page["diff"])
            offset = data.rfind(b"\n") + 1
            name, old, new = starts[offset]
            self.assertEqual(page["from"], dict(file=name, old=old, new=new, line=data.count(b"\n") + 1))
            chunk = page["body"].encode()
            self.assertTrue(0 < len(chunk) <= 65536)
            if offset != len(data) or not chunk.endswith(b"\n"):
                self.assertTrue(page["cut"])
            data += chunk
            if "next" not in page:
                break
            args["after"] = page["next"]
        self.assertEqual(data, expected)

    async def test_large_trajectory(self):
        self.prepare(AGY)
        secret = "sk-" + "z" * 40
        # Place secret across a 64 KiB boundary, plus a non-key "-----BEGIN FOO-BAR " run and an end secret.
        long = ("a" * 65530 + " " + secret + "\n" +
                "-----BEGIN FOO-BAR " + "b" * (5 * 65536) + "\n" +
                "c" * (9 * 1024 * 1024))
        self.output(long + "\nend " + secret + "\n")
        # Include an extra protobuf field (1) inside UnifiedDiff alongside repeated line field (3).
        diff_line = "d" * (9 * 1024 * 1024)
        diff = pb((3, pb((1, "extra"), (3, pb((1, diff_line), (2, 1))))))
        self.log.step(81, 132, agy_result("FileEdit", pb((1, 1), (2, "notes"), (3, diff))),
                      call=agy_call("e", "write_file", Path="notes"))
        run, edit = (await self.open())["items"][-2:]
        self.assertTrue(edit["more"])
        self.assertIn("notes", edit["label"])
        legacy_edit = await self.ask("detail", item=edit["id"])
        self.assertTrue(legacy_edit["truncated"])
        self.assertFalse(legacy_edit["diff"])
        self.assertIn("省略", legacy_edit["body"])
        tracemalloc.start()
        try:
            first = await self.ask("detail", page=True, item=run["id"])
            self.assertNotIn(secret, first["body"])
            self.assertIn("[已隐藏]", first["tail"])
            self.assertTrue(first["tail"].endswith("end [已隐藏]\n"))
            second = await self.ask("detail", page=True, item=run["id"], after=first["next"])
            self.assertNotIn(secret, second["body"])
            self.assertIn("[已隐藏]", first["body"] + second["body"])
            page = await self.ask("detail", page=True, item=edit["id"])
            self.assertEqual(page["body"], "--- /dev/null\n+++ b/notes\n@@ -0,0 +1,1 @@\n")
            page = await self.ask("detail", page=True, item=edit["id"], after=page["next"])
            self.assertTrue(page["cut"])
            self.assertEqual(page["body"], "+" + diff_line[:65535])
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 8 * 1024 * 1024)
        # Invalid UTF-8 in an oversized command output fails cleanly with gone.
        self.log.step(82, 132, pb((2, pb((1, b"x" * (9 * 1024 * 1024) + b"\xff\xfe"),
                                         (6, pb((1, "type.googleapis.com/exa.cortex.core.tools.RunCommand"),
                                                (2, b"")))))),
                      call=agy_call("badutf8", "run_command", CommandLine="date"))
        bad = (await self.read())["items"][-1]
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("detail", page=True, item=bad["id"])

    async def test_large_record_200mb_budget_and_deltas(self):
        # Criterion 2: 200 MB synthetic record, bounded memory, responsive deltas.
        self.prepare(CODEX)
        path = self.log.paths[CODEX]
        with path.open("ab") as fp:
            fp.write((json.dumps(msg(1, "origin 雪花 needle")) + "\n").encode())
            filler = "x" * 1800
            chunk = b"".join((json.dumps(msg(100 + i, f"fill {i} {filler}")) + "\n").encode() for i in range(256))
            written = path.stat().st_size
            while written < 200 * 1024 * 1024:
                fp.write(chunk)
                written += len(chunk)
            fp.write((json.dumps(msg(999999, "latest tail")) + "\n").encode())
        await self.open(limit=5)
        tracemalloc.start()
        try:
            t0 = time.monotonic()
            first = await self.ask("find", query="origin 雪花")
            elapsed = time.monotonic() - t0
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertIn("next", first)
        self.assertLess(peak, 16 * 1024 * 1024)
        self.assertLess(elapsed, 1.5)
        # While another batch scans, a live delta arrives without being delayed.
        pending = asyncio.create_task(self.feeds.find(
            self.request("find", query="origin 雪花", after=first["next"]), self.feeds.active))
        await asyncio.sleep(0.01)
        t_delta = time.monotonic()
        self.write(999998, "live while searching")
        delta = await self.read()
        delta_ms = (time.monotonic() - t_delta) * 1000
        self.assertEqual(delta["type"], "feed.delta")
        self.assertLess(delta_ms, 100)
        await pending

        # Single 200 MB JSON line: bounded memory and hit before it found + around works.
        self.prepare(CODEX)
        path2 = self.log.paths[CODEX]
        with path2.open("ab") as fp:
            fp.write((json.dumps(msg(1, "before giant")) + "\n").encode())
            fp.write(b'{"type":"event_msg","payload":{"type":"item_completed","turn_id":"t1",'
                     b'"item":{"type":"CommandExecution","id":"big1","command":"cat","aggregated_output":"')
            block = b"a" * (1024 * 1024)
            for _ in range(200):
                fp.write(block)
            fp.write(b'","status":"completed"}}}\n')
            fp.write((json.dumps(msg(2, "after giant")) + "\n").encode())
        await self.open(limit=5)
        tracemalloc.start()
        try:
            args = dict(query="before giant")
            hits = []
            while True:
                found = await self.ask("find", **args)
                hits.extend(found["hits"])
                if "next" not in found:
                    break
                args["after"] = found["next"]
            _, peak2 = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak2, 16 * 1024 * 1024)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["text"], "before giant")
        around = await self.ask("around", item=hits[0]["item"])
        self.assertTrue(any(r["id"] == hits[0]["item"] for r in around["items"]))

    async def test_wire_and_empty_gen(self):
        self.gen = "gen"
        self.assertTrue({"feed.find", "feed.around"} <= worker.FEED)
        self.assertTrue({"feed.found", "feed.around"} <= worker.BULK)
        # Verify welcome advertises feed.find and feed.detail.pages.
        sent = []
        w = worker.Worker.__new__(worker.Worker)
        w.serial = 0
        w.high, w.bulk, w.queued, w.paused = worker.deque(), worker.deque(), 0, False
        w.stop = asyncio.Event()
        w.writable, w.output = asyncio.Event(), asyncio.Event()
        w.writable.set()
        w.conn = None
        w.phone = False
        w.epoch = "e1"
        w.look = False
        w.look_files = []
        w.history = None
        w.term = None
        w.pending = set()
        w.files = type("F", (), {"device": None})()
        w.crews = type("C", (), {"available": False})()
        w.feeds = type("Fd", (), {"close": lambda self: None, "versions": {}})()
        w.inbox = type("I", (), {"disconnect": lambda self: None, "connect": lambda self: None})()
        w.send = lambda msg, *a, **k: sent.append(msg) or True
        w.tell_dropped = lambda *a, **k: None
        w.connection(dict(type="conn.open", conn=1, resumed=False, route="direct", rtt=10), 1)
        self.assertTrue({"feed.find", "feed.detail.pages"} <= set(sent[0]["features"]))
        self.assertEqual(self.request("find", query="", after="abc")["query"], "")
        self.assertNotIn("after", self.request("detail", item="x", page=False, after="abc"))
        for kind, fields in (("find", {}), ("find", dict(query=1)), ("find", dict(query="\ud800")),
                             ("around", {}), ("detail", dict(item="x", page=1)), ("find", dict(query="x", after=1))):
            with self.assertRaises(Reject):
                self.request(kind, **fields)
        # Empty waiting generation answers empty hits for find and gone for around.
        self.prepare(CLAUDE)
        await self.open()
        reader = self.feeds.cache[self.tid]
        reader.gen = None
        reader.empty_gen = "e" * 24
        self.gen = reader.empty_gen
        found = await self.ask("find", query="anything")
        self.assertEqual(found["hits"], [])
        self.assertNotIn("next", found)
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("around", item="any")
        # Codex worker events in rollout respect search check/cancel/pause.
        self.prepare(CODEX)
        self.write(1, "before worker")
        append(self.log.paths[CODEX], dict(
            type="event_msg",
            payload=dict(type="item_completed", turn_id="spring", item=dict(
                type="SubAgentActivity", id="sub1", kind="completed",
                agent_thread_id="child_1", agent_path="/root/helper",
                agent_nickname="helper", last_agent_message="worker secret"))))
        await self.open()
        self.assertEqual((await self.ask("find", query="worker secret"))["hits"], [])
        hit = await self.only("before worker")
        around = await self.ask("around", item=hit["item"])
        self.assertTrue(any(r["kind"] == "worker" for r in around["items"]))

        # Lane works even when inbox.panes no longer contains tid.
        self.prepare(CLAUDE)
        self.write(1, "orphan pane")
        await self.open()
        self.feeds.worker.inbox.panes.pop(self.tid, None)
        hit = await self.only("orphan")
        self.assertEqual((await self.ask("around", item=hit["item"]))["items"][-1]["id"], hit["item"])

    async def test_large_multi_string_and_many_short_records(self):
        png = base64.b64encode(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            + (640).to_bytes(4, "big") + (480).to_bytes(4, "big")
            + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00" + b"P" * (410 * 1024)
        ).decode("ascii")

        # Claude: 4 large base64 images (> 2 MiB combined) + caption in one user message.
        self.prepare(CLAUDE)
        path = self.log.paths[CLAUDE]
        append(path,
               dict(type="user", uuid="u1", parentUuid="a0", sessionId="garden",
                    message=dict(role="user", content="earlier claude needle")),
               dict(type="user", uuid="u2", parentUuid="u1", sessionId="garden",
                    message=dict(role="user", content=[
                        *[dict(type="image", source=dict(type="base64", media_type="image/png", data=png))
                          for _ in range(4)],
                        dict(type="text", text="claude caption after four images"),
                    ])),
               dict(type="assistant", uuid="u3", parentUuid="u2", sessionId="garden",
                    message=dict(content=[dict(type="text", text="newest reply")])))
        await self.open()
        old_hit = await self.only("earlier claude needle")
        cap_hit = await self.only("claude caption after four images")
        around_old = await self.ask("around", item=old_hit["item"])
        self.assertTrue(any(r["id"] == old_hit["item"] for r in around_old["items"]))
        around_cap = await self.ask("around", item=cap_hit["item"])
        cap_row = next(r for r in around_cap["items"] if r["id"] == cap_hit["item"])
        self.assertEqual(len(cap_row.get("pictures", ())), 4)

        # Claude: > 2 MiB of short strings (structuredPatch lines) with envelope fields after payload.
        self.prepare(CLAUDE)
        path = self.log.paths[CLAUDE]
        short_lines = [f"+line {i:06d} short text here" for i in range(90_000)]
        append(path,
               dict(type="user", uuid="p1", parentUuid="a0", sessionId="garden",
                    message=dict(role="user", content="before huge patch")),
               dict(type="assistant", uuid="p2", parentUuid="p1", sessionId="garden",
                    message=dict(content=[dict(type="tool_use", id="edit1", name="Edit",
                                               input=dict(file_path="a.py"))])))
        # Put envelope fields after the giant array to ensure full-line envelope preservation.
        big_tool = {
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "edit1", "content": "ok"}]},
            "toolUseResult": {"filePath": "a.py", "structuredPatch": [{"oldStart": 1, "newStart": 1, "lines": short_lines}]},
            "type": "user",
            "uuid": "p3",
            "parentUuid": "p2",
            "sessionId": "garden",
            "isSidechain": False,
            "turnId": "turn-p3",
        }
        big_offset = path.stat().st_size
        append(path, big_tool,
               dict(type="system", subtype="compact_boundary", uuid="p4", parentUuid=None,
                    logicalParentUuid="p3", sessionId="garden",
                    extra=[f"s{i:06d} padding string!!" for i in range(90_000)]),
               dict(type="assistant", uuid="p5", parentUuid="p4", sessionId="garden",
                    message=dict(content=[dict(type="text", text="after huge patch")])))
        await self.open()
        # _Log.line never returns empty bytes for an existing record and keeps envelope fields.
        with ExitStack() as stack:
            log = _history._Log((path, "garden", path.stat(), path.stat().st_size), stack, lambda: None, True)
            raw_line = log.line(big_offset)
            self.assertTrue(raw_line)
            env = json.loads(raw_line)
            self.assertEqual((env["type"], env["uuid"], env["parentUuid"], env["sessionId"],
                              env["isSidechain"], env["turnId"]),
                             ("user", "p3", "p2", "garden", False, "turn-p3"))
        hit = await self.only("before huge patch")
        around = await self.ask("around", item=hit["item"])
        self.assertTrue(any(r["id"] == hit["item"] for r in around["items"]))

        # Codex: 4 large base64 images + text in one UserMessage.
        self.prepare(CODEX)
        path = self.log.paths[CODEX]
        self.write(1, "earlier codex needle")
        data_url = "data:image/png;base64," + png
        append(path, dict(
            type="event_msg",
            payload=dict(type="item_completed", turn_id="t_img", item=dict(
                type="UserMessage", id="u_imgs", content=[
                    *[dict(type="input_image", image_url=data_url) for _ in range(4)],
                    dict(type="input_text", text="codex caption after four images"),
                ]))))
        self.write(2, "after codex images")
        await self.open()
        codex_old = await self.only("earlier codex needle")
        codex_cap = await self.only("codex caption after four images")
        around_old = await self.ask("around", item=codex_old["item"])
        self.assertTrue(any(r["id"] == codex_old["item"] for r in around_old["items"]))
        around_cap = await self.ask("around", item=codex_cap["item"])
        cap_row = next(r for r in around_cap["items"] if r["id"] == codex_cap["item"])
        self.assertEqual(len(cap_row.get("pictures", ())), 4)

        # Codex: > 2 MiB of many short strings between older and newer messages.
        self.prepare(CODEX)
        path = self.log.paths[CODEX]
        self.write(1, "before codex many short")
        short_offset = path.stat().st_size
        append(path, dict(
            type="event_msg",
            payload=dict(type="item_completed", turn_id="t_short", item=dict(
                type="CommandExecution", id="c_short", command="echo", status="completed",
                extra=[f"item-{i:06d}-short-val" for i in range(90_000)]))))
        self.write(2, "after codex many short")
        await self.open()
        with ExitStack() as stack:
            log = _history._Log((path, "garden", path.stat(), path.stat().st_size), stack, lambda: None, True)
            raw_line = log.line(short_offset)
            self.assertTrue(raw_line)
            self.assertEqual(json.loads(raw_line)["type"], "event_msg")
        hit = await self.only("before codex many short")
        around = await self.ask("around", item=hit["item"])
        self.assertTrue(any(r["id"] == hit["item"] for r in around["items"]))

    async def test_detail_memory_and_cleanup(self):
        secret = "sk-" + "m" * 40
        large = ("a" * 65530 + " " + secret + "\n"
                 + "😀雪\"\\" * 20000 + "\n"
                 + "b" * (16 * 1024 * 1024) + "\nend " + secret + "\n")
        for agent in (CLAUDE, CODEX):
            with self.subTest(large_agent=agent):
                self.prepare(agent)
                self.output(large)
                key = (await self.open())["items"][-1]["id"]
                reader = self.feeds.cache[self.tid]
                tracemalloc.start()
                try:
                    first = await self.ask("detail", page=True, item=key)
                    second = await self.ask("detail", page=True, item=key, after=first["next"])
                    third = await self.ask("detail", page=True, item=key, after=second["next"])
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                self.assertLess(peak, 8 * 1024 * 1024)
                combined = first["body"] + second["body"] + third["body"]
                expected_prefix = large.replace(secret, "[已隐藏]")[:len(combined)]
                self.assertEqual(combined, expected_prefix)
                self.assertTrue(first["tail"].endswith("end [已隐藏]\n"))
                cached = reader.handle._pages.cached
                if cached is not None:
                    self.assertFalse(isinstance(cached[2], _shared.Detail) and len(cached[2].body) > 8 * 1024 * 1024)
                # Closing the feed clears cached detail state immediately.
                self.feeds.close()
                self.assertIs(reader.handle._pages.cached, None)

        # Non-streamable compressed > 8 MiB detail is never retained between pages.
        self.prepare(CODEX)
        self.output("z" * (9 * 1024 * 1024) + "\n")
        raw_path = self.log.paths[CODEX]
        zst_path = raw_path.with_suffix(".jsonl.zst")
        zst_path.write_bytes(zstd.compress(raw_path.read_bytes()))
        raw_path.rename(raw_path.with_suffix(".bak"))
        key = (await self.open())["items"][-1]["id"]
        reader = self.feeds.cache[self.tid]
        first = await self.ask("detail", page=True, item=key)
        self.assertIn("next", first)
        self.assertIs(reader.handle._pages.cached, None)
        second = await self.ask("detail", page=True, item=key, after=first["next"])
        self.assertTrue(second["body"])
        self.assertIs(reader.handle._pages.cached, None)

        # Cleanup on last page, feed.close, pane switch (feed.open), and disconnect.
        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(cleanup_agent=agent):
                self.prepare(agent)
                self.output("line\n" * 20000)
                key = (await self.open())["items"][-1]["id"]
                reader = self.feeds.cache[self.tid]
                first = await self.ask("detail", page=True, item=key)
                self.assertIsNotNone(reader.handle._pages.cached)
                self.feeds.close()
                self.assertIsNone(reader.handle._pages.cached)

                await self.open()
                first = await self.ask("detail", page=True, item=key)
                self.assertIsNotNone(reader.handle._pages.cached)
                self.feeds.open(dict(type="feed.open", id="term_other", limit=10))
                self.assertIsNone(reader.handle._pages.cached)

                await self.open()
                args = dict(page=True, item=key)
                while True:
                    ans = await self.ask("detail", **args)
                    if "next" not in ans:
                        break
                    args["after"] = ans["next"]
                self.assertIsNone(reader.handle._pages.cached)

    async def test_detail_pages_survive_working_appends(self):
        # Antigravity LargeBody (> 8 MiB): unrelated commits keep LargeBody.source alive.
        self.prepare(AGY)
        long_out = "".join(f"row-{i:06d}-" + "x" * 90 + "\n" for i in range(95_000))
        self.output(long_out)
        key = (await self.open())["items"][-1]["id"]
        reader = self.feeds.cache[self.tid]
        raw_calls = 0
        orig_raw = _large._raw

        def counted_raw(*args, **kwargs):
            nonlocal raw_calls
            raw_calls += 1
            return orig_raw(*args, **kwargs)

        with patch.object(_large, "_raw", counted_raw):
            p1 = await self.ask("detail", page=True, item=key)
            # 2 raw calls on page 1: one for page stream, one for tail scan.
            self.assertEqual(raw_calls, 2)
            # Append a new step WITHOUT running poll() yet.
            self.log.step(91, 15, pb((8, "working step 1")), status=8)
            p2 = await self.ask("detail", page=True, item=key, after=p1["next"])
            self.assertEqual(raw_calls, 2)
            # Now run poll() so _version advances, and append again.
            self.assertEqual((await self.read())["type"], "feed.delta")
            self.log.step(92, 15, pb((8, "working step 2")), status=8)
            p3 = await self.ask("detail", page=True, item=key, after=p2["next"])
            self.assertEqual(raw_calls, 2)
        self.assertEqual(p1["body"] + p2["body"] + p3["body"],
                         long_out[:len(p1["body"] + p2["body"] + p3["body"])])
        # Modifying the item's own step still invalidates the token.
        self.output("overwritten\n" * 20000)
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("detail", page=True, item=key, after=p3["next"])

        # Antigravity LargeBody diff (> 8 MiB) also stays streaming across appends.
        diff_line = "d" * (9 * 1024 * 1024)
        diff = pb((3, pb((1, "extra"), (3, pb((1, diff_line), (2, 1))))))
        self.log.step(93, 132, agy_result("FileEdit", pb((1, 1), (2, "big.txt"), (3, diff))),
                      call=agy_call("e_big", "write_file", Path="big.txt"))
        edit_key = (await self.read())["items"][-1]["id"]
        raw_calls = 0
        with patch.object(_large, "_raw", counted_raw):
            d1 = await self.ask("detail", page=True, item=edit_key)
            self.assertEqual(raw_calls, 1)
            self.log.step(94, 15, pb((8, "working step 3")), status=8)
            d2 = await self.ask("detail", page=True, item=edit_key, after=d1["next"])
            self.assertEqual(raw_calls, 1)
            self.assertEqual(d2["body"], "+" + diff_line[:65535])

        # Claude & Codex: unrelated appends do not re-read/re-parse/restart detail paging.
        for agent in (CLAUDE, CODEX):
            for size_label, payload in (("medium", "line\n" * 40_000), ("large", "line\n" * 1_900_000)):
                with self.subTest(agent=agent, size=size_label):
                    self.prepare(agent)
                    self.output(payload)
                    key = (await self.open())["items"][-1]["id"]
                    reader = self.feeds.cache[self.tid]
                    loads = 0
                    orig_body = reader.handle._page_body

                    def counted_body(*args, **kwargs):
                        nonlocal loads
                        loads += 1
                        return orig_body(*args, **kwargs)

                    with patch.object(reader.handle, "_page_body", counted_body):
                        p1 = await self.ask("detail", page=True, item=key)
                        self.assertEqual(loads, 1)
                        # Append before poll().
                        self.answer(10)
                        p2 = await self.ask("detail", page=True, item=key, after=p1["next"])
                        self.assertEqual(loads, 1)
                        # Poll advances stat/end, then append again.
                        self.assertEqual((await self.read())["type"], "feed.delta")
                        self.answer(11)
                        p3 = await self.ask("detail", page=True, item=key, after=p2["next"])
                        self.assertEqual(loads, 1)
                    self.assertEqual(p1["body"] + p2["body"] + p3["body"],
                                     payload[:len(p1["body"] + p2["body"] + p3["body"])])
                    if agent == CODEX and size_label == "medium":
                        # Updating the very same item invalidates the token after poll.
                        self.output("changed\n" * 40_000)
                        self.assertEqual((await self.read())["type"], "feed.delta")
                        with self.assertRaisesRegex(Reject, "gone"):
                            await self.ask("detail", page=True, item=key, after=p3["next"])

    async def test_large_zst_search_linear(self):
        self.prepare(CODEX)
        raw_path = self.log.paths[CODEX]
        with raw_path.open("ab") as fp:
            fp.write((json.dumps(msg(1, "early zst needle")) + "\n").encode())
            filler = "q" * 1800
            chunk = b"".join((json.dumps(msg(10 + i, f"pad {i} {filler}")) + "\n").encode() for i in range(256))
            while raw_path.stat().st_size < 16 * 1024 * 1024:
                fp.write(chunk)
            fp.write((json.dumps(msg(99999, "late zst tail")) + "\n").encode())
        uncompressed_size = raw_path.stat().st_size
        zst_path = raw_path.with_suffix(".jsonl.zst")
        zst_path.write_bytes(zstd.compress(raw_path.read_bytes()))
        raw_path.rename(raw_path.with_suffix(".bak"))
        await self.open(limit=5)

        decompressed = 0
        orig_stream = _history.stream

        class CountingStream:
            def __init__(self, inner):
                self._inner = inner

            def read(self, n=-1):
                nonlocal decompressed
                data = self._inner.read(n)
                decompressed += len(data)
                return data

            def seek(self, offset, whence=0):
                nonlocal decompressed
                if whence == 0 and offset < self._inner.tell():
                    # Seeking backwards on zstd re-decompresses from 0.
                    decompressed += offset
                return self._inner.seek(offset, whence)

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

        with patch.object(_history, "stream", lambda p: CountingStream(orig_stream(p))):
            args = dict(query="early zst needle")
            hits = []
            while True:
                found = await self.ask("find", **args)
                hits.extend(found["hits"])
                if "next" not in found:
                    break
                args["after"] = found["next"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["text"], "early zst needle")
        self.assertLessEqual(decompressed, int(uncompressed_size * 1.1))
        around = await self.ask("around", item=hits[0]["item"])
        self.assertTrue(any(r["id"] == hits[0]["item"] for r in around["items"]))
        # Unlinked temporary file leaves no files behind in the bridge's private folder.
        state_dir = Path(os.environ["HERDR_LINK_STATE"])
        if state_dir.exists():
            self.assertEqual(list(state_dir.iterdir()), [])

    async def test_stale_page_after_item_update_polled(self):
        # Finding 5: reading page 2 before poll must not let stale body survive poll.
        self.prepare(CODEX)
        old_body = "".join(f"old-{i:06d}\n" for i in range(25_000))
        new_body = "".join(f"new-{i:06d}\n" for i in range(25_000))
        self.output(old_body)
        key = (await self.open())["items"][-1]["id"]
        p1 = await self.ask("detail", page=True, item=key)
        self.assertTrue(p1["body"].startswith("old-000000\n"))
        self.assertIn("next", p1)
        # Append an updated result for the same item before poll().
        self.output(new_body)
        p2 = await self.ask("detail", page=True, item=key, after=p1["next"])
        self.assertIn("next", p2)
        # Poll publishes the update; the old continuation must now fail as gone,
        # and a new first page must show the new body.
        delta = await self.read()
        self.assertEqual(delta["type"], "feed.delta")
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("detail", page=True, item=key, after=p2["next"])
        fresh = await self.ask("detail", page=True, item=key)
        self.assertTrue(fresh["body"].startswith("new-000000\n"))

        # Same sequence on Antigravity: a newer step updates the same call id.
        self.prepare(AGY)
        self.log.step(80, 132, agy_result("RunCommand", b"", old_body),
                      call=agy_call("key", "run_command", CommandLine="date"))
        key = (await self.open())["items"][-1]["id"]
        p1 = await self.ask("detail", page=True, item=key)
        self.assertTrue(p1["body"].startswith("old-000000\n"))
        self.log.step(81, 132, agy_result("RunCommand", b"", new_body),
                      call=agy_call("key", "run_command", CommandLine="date"))
        p2 = await self.ask("detail", page=True, item=key, after=p1["next"])
        self.assertIn("next", p2)
        delta = await self.read()
        self.assertEqual(delta["type"], "feed.delta")
        with self.assertRaisesRegex(Reject, "gone"):
            await self.ask("detail", page=True, item=key, after=p2["next"])
        fresh = await self.ask("detail", page=True, item=key)
        self.assertTrue(fresh["body"].startswith("new-000000\n"))

    async def test_search_caption_after_screenshot_with_escapes(self):
        # Finding 6: media must not consume text room, and 64 KiB decoded applies after escapes.
        png = base64.b64encode(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            + (640).to_bytes(4, "big") + (480).to_bytes(4, "big")
            + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00" + b"P" * (900 * 1024)
        ).decode("ascii")
        line = '{"k":"v","q":"\\"hello\\"","n":"line"}\n'
        caption = line * 1550 + "distinctive-claude-end-needle"
        self.assertLess(len(caption.encode("utf-8")), 64 * 1024)
        self.assertGreater(len(json.dumps(caption).encode("utf-8")), 75 * 1024)

        self.prepare(CLAUDE)
        path = self.log.paths[CLAUDE]
        append(path, dict(
            type="user", uuid="u_shot", parentUuid="a0", sessionId="garden",
            message=dict(role="user", content=[
                dict(type="image", source=dict(type="base64", media_type="image/png", data=png)),
                dict(type="text", text=caption),
            ])))
        snap = await self.open()
        feed_item = snap["items"][-1]
        self.assertEqual(feed_item["text"], caption)
        self.assertNotIn("clipped", feed_item)
        hit = await self.only("distinctive-claude-end-needle")
        self.assertEqual(hit["item"], feed_item["id"])
        around = await self.ask("around", item=feed_item["id"])
        row = next(r for r in around["items"] if r["id"] == feed_item["id"])
        self.assertEqual(row["text"], caption)
        self.assertEqual(len(row.get("pictures", ())), 1)

        # Codex: 4 large data-URL screenshots + ~60 KiB escaped JSON log caption.
        self.prepare(CODEX)
        data_url = "data:image/png;base64," + png
        codex_caption = line * 1550 + "distinctive-codex-end-needle"
        append(self.log.paths[CODEX], dict(
            type="event_msg",
            payload=dict(type="item_completed", turn_id="t_shot", item=dict(
                type="UserMessage", id="u_shot", content=[
                    *[dict(type="input_image", image_url=data_url) for _ in range(4)],
                    dict(type="input_text", text=codex_caption),
                ]))))
        snap = await self.open()
        feed_item = snap["items"][-1]
        self.assertEqual(feed_item["text"], codex_caption)
        hit = await self.only("distinctive-codex-end-needle")
        self.assertEqual(hit["item"], feed_item["id"])
        around = await self.ask("around", item=feed_item["id"])
        row = next(r for r in around["items"] if r["id"] == feed_item["id"])
        self.assertEqual(row["text"], codex_caption)
        self.assertEqual(len(row.get("pictures", ())), 4)

        # Clipped (> 64 KiB decoded) message after screenshot: matches ordinary feed & clipped flag.
        over_caption = line * 1650 + " inside-clip " + line * 200 + "beyond-clip-needle"
        self.assertGreater(len(over_caption.encode("utf-8")), 64 * 1024)
        self.prepare(CLAUDE)
        append(self.log.paths[CLAUDE], dict(
            type="user", uuid="u_clip", parentUuid="a0", sessionId="garden",
            message=dict(role="user", content=[
                dict(type="image", source=dict(type="base64", media_type="image/png", data=png)),
                dict(type="text", text=over_caption),
            ])))
        snap = await self.open()
        feed_item = snap["items"][-1]
        self.assertTrue(feed_item.get("clipped"))
        self.assertEqual((await self.ask("find", query="beyond-clip-needle"))["hits"], [])
        hit = await self.only("inside-clip")
        around = await self.ask("around", item=feed_item["id"])
        row = next(r for r in around["items"] if r["id"] == feed_item["id"])
        self.assertEqual(row["text"], feed_item["text"])
        self.assertTrue(row.get("clipped"))

        # Escaped Unicode (\uXXXX and surrogate pairs) with ensure_ascii=True keeps 64 KiB decoded,
        # and cuts cleanly when a non-base64 string exceeds 64 KiB decoded across escape boundaries.
        self.prepare(CLAUDE)
        uni_caption = ("雪😀\"\\\n" * 5800) + "uni-tail-needle"
        self.assertLess(len(uni_caption.encode("utf-8")), 64 * 1024)
        raw_row = (json.dumps(dict(
            type="user", uuid="u_uni", parentUuid="a0", sessionId="garden",
            message=dict(role="user", content=[
                dict(type="image", source=dict(type="base64", media_type="image/png", data=png)),
                dict(type="text", text=uni_caption),
            ])), ensure_ascii=True) + "\n").encode("utf-8")
        with self.log.paths[CLAUDE].open("ab") as fp:
            fp.write(raw_row)
        snap = await self.open()
        feed_item = snap["items"][-1]
        self.assertEqual(feed_item["text"], uni_caption)
        hit = await self.only("uni-tail-needle")
        self.assertEqual(hit["item"], feed_item["id"])

        # Non-base64 string cut right at _TEXT_LIMIT with escapes and multibyte chars stays valid JSON/UTF-8.
        cut_dir = self.log.paths[CLAUDE].parent
        for label, payload, ascii_mode in (
            ("nonb64_backslash", "a " * (32 * 1024 + 31) + "a\n" + "b " * 400_000, True),
            ("nonb64_unicode", "a " * (32 * 1024 + 31) + "雪" + "b " * 400_000, True),
            ("nonb64_surrogate", "a " * (32 * 1024 + 31) + "😀" + "b " * 400_000, True),
            ("nonb64_utf8", "a " * (32 * 1024 + 31) + "a雪" + "b " * 400_000, False),
        ):
            with self.subTest(cut_label=label):
                p = cut_dir / f"cut-{label}.jsonl"
                row = {"type": "user", "uuid": "u1", "sessionId": "s1",
                       "message": {"role": "user", "content": [
                           {"type": "tool_result", "content": payload},
                           {"type": "text", "text": "after-nonb64"},
                       ]}}
                raw = (json.dumps(row, ensure_ascii=ascii_mode) + "\n").encode("utf-8")
                p.write_bytes(raw)
                with ExitStack() as stack:
                    log = _history._Log((p, "s1", p.stat(), len(raw)), stack, lambda: None, True)
                    cut = log.line(0)
                    parsed = json.loads(cut)
                    parsed["message"]["content"][0]["content"].encode("utf-8")
                    self.assertEqual(parsed["message"]["content"][1]["text"], "after-nonb64")

    async def test_legacy_detail_source_truncation(self):
        # Finding 7: unpaged feed.detail must propagate source truncation even under 256 KiB.
        for agent in (CLAUDE, CODEX):
            with self.subTest(agent=agent):
                self.prepare(agent)
                self.output("short prefix\n", truncated=True)
                key = (await self.open())["items"][-1]["id"]
                legacy = await self.ask("detail", item=key)
                self.assertEqual(legacy["body"], "short prefix\n")
                self.assertFalse(legacy["diff"])
                self.assertTrue(legacy["truncated"])

        # Codex response_item fallback path also propagates source truncation.
        self.prepare(CODEX)
        append(self.log.paths[CODEX],
               dict(type="turn_context", payload=dict(turn_id="fallback_turn")),
               dict(type="response_item", payload=dict(type="local_shell_call", call_id="c1",
                                                       action=dict(command=["date"]))),
               dict(type="response_item", payload=dict(type="function_call_output", call_id="c1",
                                                       status="completed", output="short fallback\n",
                                                       truncated=True)))
        key = (await self.open())["items"][-1]["id"]
        legacy = await self.ask("detail", item=key)
        self.assertEqual(legacy["body"], "short fallback\n")
        self.assertTrue(legacy["truncated"])

    async def test_agy_many_short_lines_edit_under_8mb(self):
        # Finding 8: Antigravity edit with > 65,536 short lines and total size < 8 MiB.
        self.prepare(AGY)
        n_lines = 70_000
        one_line = pb((3, pb((1, "x"), (2, 1))))
        diff = pb((3, one_line * n_lines))
        stats = pb((1, n_lines), (2, 0))
        payload = pb((1, 1), (2, "gen.txt"), (3, diff), (4, stats))
        self.assertLess(len(payload), 8 * 1024 * 1024)
        self.log.step(81, 132, agy_result("FileEdit", payload),
                      call=agy_call("e_many", "write_file", Path="gen.txt"))
        edit = (await self.open())["items"][-1]
        self.assertTrue(edit["more"])
        # Paged detail succeeds instead of returning gone.
        args = dict(page=True, item=edit["id"])
        body = ""
        while True:
            page = await self.ask("detail", **args)
            self.assertTrue(page["diff"])
            body += page["body"]
            if "next" not in page:
                break
            args["after"] = page["next"]
        expected = "--- /dev/null\n+++ b/gen.txt\n@@ -0,0 +1,70000 @@\n" + ("+x\n" * n_lines)
        self.assertEqual(body, expected)
        # Unpaged detail also succeeds and clips cleanly.
        legacy = await self.ask("detail", item=edit["id"])
        self.assertTrue(legacy["diff"])
        self.assertFalse(legacy["truncated"])
        self.assertEqual(legacy["body"], expected)

        # Also works without DiffStats (when feed construction decodes lines).
        self.prepare(AGY)
        payload_no_stats = pb((1, 1), (2, "gen2.txt"), (3, diff))
        self.log.step(81, 132, agy_result("FileEdit", payload_no_stats),
                      call=agy_call("e_many2", "write_file", Path="gen2.txt"))
        edit2 = (await self.open())["items"][-1]
        self.assertEqual(edit2["files"][0]["add"], n_lines)
        first = await self.ask("detail", page=True, item=edit2["id"])
        self.assertTrue(first["diff"])
        self.assertTrue(first["body"].startswith("--- /dev/null\n+++ b/gen2.txt\n@@ -0,0 +1,70000 @@\n"))

    async def test_agy_oversized_edit_legacy_explanation_not_diff(self):
        # Finding 9: legacy oversized Antigravity edit explanation is plain text, not diff.
        self.prepare(AGY)
        diff_line = "d" * (9 * 1024 * 1024)
        diff = pb((3, pb((3, pb((1, diff_line), (2, 1))))))
        self.log.step(81, 132, agy_result("FileEdit", pb((1, 1), (2, "big.txt"), (3, diff))),
                      call=agy_call("e_over", "write_file", Path="big.txt"))
        edit = (await self.open())["items"][-1]
        legacy = await self.ask("detail", item=edit["id"])
        self.assertEqual(legacy["body"], "改动过长，已省略详情")
        self.assertFalse(legacy["diff"])
        self.assertTrue(legacy["truncated"])
        # Paged detail still streams it as a real diff.
        paged = await self.ask("detail", page=True, item=edit["id"])
        self.assertTrue(paged["diff"])
        self.assertEqual(paged["body"], "--- /dev/null\n+++ b/big.txt\n@@ -0,0 +1,1 @@\n")


if __name__ == "__main__":
    unittest.main()
