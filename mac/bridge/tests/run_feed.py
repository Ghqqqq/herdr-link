"""Run with python3 -I -B. Use the lab scratch area when present."""
import asyncio
from base64 import b64encode
from collections import deque
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import cache
import json
import os
from pathlib import Path
import random
import resource
import sqlite3
import subprocess
import sys
import tempfile
from time import perf_counter, thread_time, time
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "feed_fixtures"
sys.path.insert(0, str(HERE.parent))
from feed import Detail, FeedUnavailable, Roots, latest_engine, open_feed
from feed._files import BLOCK

CLAUDE = "claude"
CODEX = "codex"
AGY = "agy"


@cache
def lab_scratch():
    lab = HERE.parents[2] / ".lab/tmp"
    if lab.is_dir():
        # The unattended run retains generated fixtures for inspection.
        return Path(subprocess.check_output(["mktemp", "-d", lab / "XXXXXX"], text=True).strip())


def scratch(test):
    if lab := lab_scratch():
        return Path(tempfile.mkdtemp(dir=lab))
    tmp = tempfile.TemporaryDirectory(dir=FIXTURES)
    test.addCleanup(tmp.cleanup)
    return Path(tmp.name)


def gif(width):
    # A one-pixel frame on a logical screen of the given width.
    return b"GIF89a" + width.to_bytes(2, "little") + bytes.fromhex(
        "0100800000000000ffffff2c00000000010001000002024401003b")


def line(row):
    return (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def meta(session="garden", **kwargs):
    return {"type": "session_meta", "payload": {"id": session, **kwargs}}


def event(kind, **kwargs):
    return {"type": "event_msg", "payload": {"type": kind, "turn_id": "spring", **kwargs}}


def item(kind, name, started=False, **kwargs):
    return event("item_started" if started else "item_completed",
                 item={"type": kind, "id": name, **kwargs})


def human(n, text=None, **kwargs):
    return dict(type="user", uuid=f"u{n}", sessionId="garden",
                message={"content": str(n) if text is None else text}, **kwargs)


def msg(n, text=None):
    return item("AgentMessage", f"a{n}", phase="commentary", content=str(n) if text is None else text)


def response(role, text):
    return {"type": "response_item", "payload": {"type": "message", "role": role, "content": [
        {"type": "output_text" if role == "assistant" else "input_text", "text": text}]}}


def ref(agent, sid="garden", kind="id"):
    return {"source": "herdr:" + agent, "agent": agent, "kind": kind, "value": sid}


def append(path, *rows):
    with path.open("ab") as f:
        for row in rows:
            f.write(row if isinstance(row, bytes) else line(row))


def texts(batch):
    return [i["text"] for i in batch.items]


def start_call(key):
    return dict(type="assistant", uuid="c" + key, message={"content": [
        dict(type="tool_use", id=key, name="Bash", input={"command": "date"})]})


def end_call(key):
    return dict(type="user", uuid="r" + key, message={"content": [
        dict(type="tool_result", tool_use_id=key, content="Friday")]})


def mixed(agent, n):
    key = str(n // 8)
    if agent == CLAUDE:
        return (human(n), dict(type="assistant", uuid=f"m{n}", message={"content": "working"}),
                dict(type="call-started", name="Bash", toolUseId=key, input={"command": "date"}),
                start_call(key), end_call(key), dict(type="progress", uuid=f"p{n}"),
                dict(type="assistant", uuid=f"a{n}", message={"content": "done", "stop_reason": "end_turn"}),
                dict(type="system", subtype="turn_duration", uuid=f"e{n}"))[n % 8]
    return (event("task_started"), item("UserMessage", f"u{n}", content="start"),
            item("CommandExecution", key, True, command="date"), msg(n),
            item("CommandExecution", key, command="date", output="Friday"),
            event("token_count"), item("AgentMessage", f"f{n}", phase="final_answer", content="done"),
            event("task_complete"))[n % 8]


def check_portions(test, agent, portions):
    def reader():
        return closing(open_feed(agent, ref(agent), "", test.roots))

    def apply(rows, batch):
        if batch.reset:
            rows.clear()
        test.assertEqual(len({i["id"] for i in batch.items}), len(batch.items))
        rows.update((i["id"], i) for i in batch.items)

    with reader() as live:
        old = live.snapshot(200)
        rows = {i["id"]: i for i in old.items}
        away, cursor = rows.copy(), old
        for n in portions:
            if delta := live.poll():
                apply(rows, delta)
                old = delta
            with reader() as fresh, reader() as back:
                expected = fresh.snapshot(200)
                resumed = back.since(cursor.gen, cursor.cursor)
                restored = away.copy()
                if resumed is None:
                    restored.clear()
                    resumed = back.snapshot(200)
                apply(restored, resumed)
                test.assertEqual(list(rows.values()), expected.items, ("live", n))
                test.assertEqual(list(restored.values()), expected.items, ("resume", n))
                test.assertEqual((old.turn, resumed.turn), (expected.turn, expected.turn), n)
                test.assertEqual(fresh.bad_records, 0)
            if n % 3 == 0:
                away, cursor = rows.copy(), old


def plugin_report(**fields):
    return dict(dict(schemaVersion=2, jobId="job_rose", worker="Iris", title="核对颜色",
                     status="running", turnCount=1, backend="claude", threadId="hidden-thread",
                     cwd="/hidden-root", recentActivity=["hidden-activity"]), **fields)


def codex_mcp(key, op, args, report, *, started=False, **extra):
    name = op if op.startswith("forum_") else "fugato_" + op
    fields = dict(server="fugato", pluginId="codex-fugato@garden", tool=name, arguments=args)
    if not started:
        fields.update(status="completed", result=dict(content=["hidden-output"], structuredContent=report))
    return item("McpToolCall", key, started, **(fields | extra))


def activity(agent, key, kind, **fields):
    return event("item_completed", item=dict(type="SubAgentActivity", id=key, kind=kind,
                 agent_path="/root/" + agent, agent_thread_id="child-" + agent, **fields))


def delivery(agent, body, kind="FINAL_ANSWER"):
    author = "/root/" + agent
    text = f"Message Type: {kind}\nTask name: /root\nSender: {author}\nPayload:\n{body}"
    return dict(type="response_item", payload=dict(type="agent_message", author=author,
                recipient="/root", content=[dict(type="input_text", text=text)]))


def check_worker_stream(test, reader, write):
    # One set of wire expectations for structured and Markdown-only receipts.
    write("start", dict(title="核对颜色", prompt="hidden-brief"), plugin_report())
    f = reader()
    first = f.snapshot(1)
    start, = first.items
    test.assertEqual(start["worker"], dict(id="job-job_rose", name="Iris", event="started"))
    test.assertEqual((start["kind"], start["label"], start["sub"]), ("worker", "Iris", "核对颜色"))
    write("wait", {}, plugin_report())
    write("steer", dict(message="也查夜间模式\nhidden-instructions"), plugin_report())
    for qid in ("question1", "question2"):
        pending = plugin_report(status="needs_answer",
                                pendingQuestion=dict(id=qid, question="哪种红色？", context="hidden-context"))
        write("wait", {}, pending)
        write("status", {}, pending)
        write("answer", dict(answer="深红\nhidden-note", questionId=qid), plugin_report())
    secret = "sk-" + "x"*23
    done = plugin_report(status="completed", summary="\x1b[32m检查通过。\x1b[0m\n" + secret)
    write("wait", {}, done)
    batch = f.poll()
    test.assertEqual([i["worker"]["event"] for i in batch.items], ["message"]*5 + ["finished"])
    test.assertEqual([i.get("sub") or i.get("text") for i in batch.items],
                     ["也查夜间模式", "哪种红色？", "深红", "哪种红色？", "深红", "检查通过。\n[已隐藏]"])
    write("status", {}, dict(done, summary="hidden-repeat"))
    for op in ("mode", "models", "journal", "forum_start", "forum_post", "forum_read", "forum_close"):
        write(op, {}, {})
    test.assertEqual(f.poll().items, [])
    test.assertEqual(reader().since(batch.gen, batch.cursor).items, [])
    failed = plugin_report(status="failed", turnCount=2, summary="缺少样本。")
    write("continue", dict(prompt="hidden-next", waitSec=1), failed)
    write("status", {}, failed)
    write("review", dict(focus="hidden-focus", title="复查", waitSec=1),
          plugin_report(jobId="job_green", title="复查", worker="Reed", backend="codex",
                        status="cancelled", summary="已停止。"))
    delta = f.poll()
    test.assertEqual([i["worker"]["event"] for i in delta.items],
                     ["message", "finished", "started", "finished"])
    test.assertNotIn("sub", delta.items[0])
    test.assertEqual(delta.items[2]["sub"], "复查")
    test.assertEqual(delta.items[2]["worker"]["id"], "job-job_green")
    test.assertEqual(reader().since(first.gen, first.cursor).items, batch.items + delta.items)
    expected = first.items + batch.items + delta.items
    test.assertEqual(len(set(i["id"] for i in expected)), len(expected))
    test.assertEqual(FeedTests.pages(test, reader(), 1), expected)
    test.assertEqual(reader().snapshot(100).items, expected)
    reports = [i for i in expected if i["worker"]["event"] == "finished"]
    test.assertEqual([r["state"] for r in reports], ["ok", "failed", "cancelled"])
    for r in reports:
        test.assertTrue(r["more"])
        test.assertEqual(f.detail(r["id"]), Detail(r["text"], False, False))
    test.assertNotIn("hidden", str(expected))
    test.assertNotIn(secret, str(expected))
    test.assertEqual(f.bad_records, 0)
    # The short cancel acknowledgement has no turnCount. It belongs to
    # the third turn, even on a cold read after a fourth has started.
    write("continue", dict(prompt="hidden"), plugin_report(turnCount=3))
    write("cancel", {}, dict(jobId="job_rose", worker="Iris", status="cancelled"))
    write("status", {}, plugin_report(turnCount=3, status="cancelled"))
    write("continue", dict(prompt="hidden"), plugin_report(turnCount=4))
    tail = f.poll().items
    test.assertEqual([i["worker"]["event"] for i in tail], ["message", "finished", "message"])
    test.assertEqual(tail[1]["state"], "cancelled")
    test.assertEqual(FeedTests.pages(test, reader(), 2), expected + tail)
    # The first terminal observation can be a status call. A serialized
    # result contributes the public summary alone, including to detail.
    report = plugin_report(turnCount=4, status="completed",
                           summary=json.dumps(dict(summary="OK", prompt="hidden", cwd="/hidden")))
    write("status", {}, report)
    write("wait", {}, report)
    last, = f.poll().items
    test.assertEqual(last["text"], "OK")
    test.assertEqual(f.detail(last["id"]), Detail("OK", False, False))


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.home = scratch(self)
        self.paths = {
            CLAUDE: self.home / "config/projects/unrelated-slug/garden.jsonl",
            CODEX: self.home / "code/sessions/2026/01/01/rollout-0001-garden.jsonl",
        }
        for path in self.paths.values():
            path.parent.mkdir(parents=True)
        self.roots = Roots([self.home / "config"], [self.home / "code"], [], self.home)

    def reader(self, agent, match=None):
        f = open_feed(agent, match or ref(agent), "different-folder", self.roots)
        self.addCleanup(f.close)
        return f

    def test_first_record_is_a_screenshot(self):
        path = self.paths[CLAUDE]
        data = gif(7) + b"x" * (900 * 1024)
        image = dict(type="image", source=dict(type="base64", data=b64encode(data).decode()))
        row = human(1, [image, dict(type="text", text="look")])
        sid = row.pop("sessionId")
        row["message"]["sessionId"] = sid
        refs = (ref(CLAUDE), ref(CLAUDE, str(path), "path"))
        for record in (line(dict(row, sessionId=sid))[:-1], line(row),
                       line(dict(row, sessionId="other")) + line(human(2))):
            path.write_bytes(record)
            for match in refs:
                with self.assertRaisesRegex(FeedUnavailable, "no_record"):
                    self.reader(CLAUDE, match)
        path.write_bytes(line(dict(row, sessionId=sid)))
        for match in refs:
            with self.subTest(kind=match["kind"]):
                f = self.reader(CLAUDE, match)
                self.assertEqual(texts(f.snapshot(5)), ["look"])
                self.assertEqual(f.picture("u1:1", 0), data)
        path.write_bytes(line(human(0)))
        f = self.reader(CLAUDE)
        f.snapshot(5)
        path.rename(path.with_suffix(".old"))
        append(path, dict(sessionId=sid, **row), human(2))
        batch = f.poll()
        self.assertTrue(batch.reset)
        self.assertEqual(texts(batch), ["look", "2"])

    def test_claude_pictures(self):
        path = self.paths[CLAUDE]
        def image(w):
            return dict(type="image", source=dict(type="base64", media_type="image/gif",
                                                   data=b64encode(gif(w)).decode()))
        text = dict(type="text", text="[Image #1] check this")
        read = dict(type="tool_use", name="Read", id="read", input=dict(file_path="sprout.gif"))
        snap = dict(type="tool_use", name="screenshot", id="snap", input={})
        append(path, human(0, [image(1), text, image(2)]),
               dict(type="assistant", uuid="calls", message=dict(content=[read, snap])))
        f = self.reader(CLAUDE)
        prior = f.snapshot(10)
        self.assertEqual(prior.items[0], dict(id="u0:1", kind="user", text=text["text"],
                                             pictures=[dict(w=1, h=1), dict(w=2, h=1)]))
        self.assertEqual(f.picture("u0:1", 1), gif(2))
        malformed = dict(type="image", source=dict(type="base64", data="dGVzdA=="))
        result = human(1, [dict(type="tool_result", tool_use_id="read", content=[image(3)]),
                           dict(type="tool_result", tool_use_id="snap", content=[malformed, image(4), image(5)])],
                       toolUseResult=dict(content=[image(7)]))
        append(path, result, dict(type="api-request-blob", message=result["message"]),
               dict(type="attachment", uuid="queued", attachment=dict(type="queued_command", commandMode="prompt",
                    origin={"kind": "human"}, prompt=[text, image(6)])))
        delta = f.poll()
        self.assertEqual(delta.gen, prior.gen)
        self.assertEqual([i["id"] for i in delta.items], ["calls:0", "calls:1", "queued:0"])
        for row, widths in zip(delta.items, [[3], [4, 5], [6]]):
            self.assertEqual(row["pictures"], [dict(w=w, h=1) for w in widths])
            self.assertNotIn("more", row)
            for n, w in enumerate(widths):
                self.assertEqual(f.picture(row["id"], n), gif(w))
        self.assertEqual(self.reader(CLAUDE).since(prior.gen, prior.cursor), delta)
        snapshot = f.snapshot(1)
        page = f.before(snapshot.items[0]["id"], 3)
        self.assertEqual(page.items, prior.items[:1] + delta.items[:-1])
        self.assertEqual(f.picture("calls:1", 1), gif(5))
        self.assertNotIn("base64", str(page.items))
        with self.assertRaises(LookupError):
            f.picture("calls:1", 2)

    def test_codex_picture_wrappers(self):
        path = self.paths[CODEX]
        def block(w):
            return dict(type="input_image", image_url="data:image/gif;base64," + b64encode(gif(w)).decode(),
                        detail="original")
        def result(key, kind):
            return dict(type="response_item", payload=dict(type=kind, call_id=key, output=[
                block(3), dict(type="input_image", image_url="data:image/gif;base64,Zm9v"), block(4),
                dict(type="input_text", text="keep hidden")]))
        paste = response("user", "a sprout")
        paste["payload"]["content"].append(block(1))
        user = item("UserMessage", "u", content=[dict(type="text", text="a sprout"),
                    dict(type="local_image", path="never-open.gif")])
        append(path, meta(), event("task_started"), paste, user,
               item("McpToolCall", "snap", tool="screenshot"))
        f = self.reader(CODEX)
        before = f.snapshot(10)
        self.assertEqual([i["id"] for i in before.items], ["spring:u", "spring:snap"])
        self.assertEqual(before.items[0]["pictures"], [dict(w=1, h=1)])
        self.assertEqual(f.picture("spring:u", 0), gif(1))
        append(path, result("snap", "custom_tool_call_output"),
               dict(type="compacted", payload=dict(replacement_history=[paste, result("other", "function_call_output")])))
        delta = f.poll()
        self.assertEqual(delta.gen, before.gen)
        self.assertEqual(delta.items, [dict(before.items[1], pictures=[dict(w=3, h=1), dict(w=4, h=1)])])
        self.assertEqual(f.picture("spring:snap", 1), gif(4))
        self.assertEqual(self.reader(CODEX).since(before.gen, before.cursor), delta)
        append(path, event("task_started", turn_id="summer"),
               dict(type="response_item", payload=dict(type="function_call", name="view_image",
                    arguments="{}", call_id="read")), result("read", "function_call_output"))
        tool, = f.poll().items
        self.assertEqual((tool["id"], tool["state"]), ("summer:read", "ok"))
        self.assertNotIn("more", tool)
        self.assertEqual(f.picture(tool["id"], 1), gif(4))
        expected = [before.items[0], delta.items[0], tool]
        self.assertEqual(self.pages(self.reader(CODEX), 1), expected)
        self.assertNotIn("base64", str(expected))

    def test_codex_picture_without_caption(self):
        path = self.paths[CODEX]
        picture = response("user", "")
        picture["payload"]["content"].append(dict(type="input_image",
            image_url="data:image/gif;base64," + b64encode(gif(6)).decode()))
        local = [dict(type="local_image", path="never-open.gif")]
        append(path, meta(), event("task_started"), picture, msg(0))
        f = self.reader(CODEX)
        original = f.snapshot(10)
        self.assertEqual(original.items[0]["pictures"], [dict(w=6, h=1)])
        append(path, event("task_started", turn_id="summer"),
               event("item_completed", turn_id="summer", item=dict(type="UserMessage", id="a", content=local)))
        f.poll()
        append(path, picture)
        delta = f.poll()
        self.assertEqual([i["id"] for i in delta.items], ["summer:a"])
        self.assertEqual(f.picture("summer:a", 0), gif(6))
        self.assertEqual(self.pages(self.reader(CODEX), 1), original.items + delta.items)
        append(path, event("task_started", turn_id="fall"),
               event("item_completed", turn_id="fall", item=dict(type="AgentMessage", id="b", content="note")))
        f.poll()
        append(path, picture)
        standalone, = f.poll().items
        self.assertEqual(f.picture(standalone["id"], 0), gif(6))
        self.assertEqual(self.reader(CODEX).snapshot(1).items, [standalone])

    def test_consecutive_codex_pictures(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"))
        live = self.reader(CODEX)
        live.snapshot(4)
        for i in (1, 2):
            picture = response("user", "")
            picture["payload"]["content"].append(dict(type="input_image",
                image_url="data:image/gif;base64," + b64encode(gif(i)).decode()))
            append(path, item("UserMessage", f"p{i}", content=[dict(type="local_image")]))
            self.assertNotIn("pictures", live.poll().items[0])
            append(path, picture)
            row, = live.poll().items
            self.assertEqual(live.picture(row["id"], 0), gif(i))
        f = self.reader(CODEX)
        rows = self.pages(f, 1)
        self.assertEqual([r["id"] for r in rows], ["spring:p1", "spring:p2"])
        self.assertEqual([f.picture(r["id"], 0) for r in rows], [gif(1), gif(2)])

    def test_two_codex_pictures_before_their_items(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"))
        live = self.reader(CODEX)
        live.snapshot(4)
        for i in (1, 2):
            picture = response("user", "")
            picture["payload"]["content"].append(dict(type="input_image",
                image_url="data:image/gif;base64," + b64encode(gif(i)).decode()))
            append(path, picture, item("UserMessage", f"p{i}", content=[dict(type="local_image")]))
            row, = live.poll().items
            self.assertEqual((row["id"], live.picture(row["id"], 0)), (f"spring:p{i}", gif(i)))
        self.assertEqual([r["id"] for r in self.pages(self.reader(CODEX), 1)], ["spring:p1", "spring:p2"])

    def test_captioned_paste_while_answering(self):
        path = self.paths[CODEX]
        for reverse in (True, False):
            for separate in (True, False):
                with self.subTest(wrapper_first=reverse, separate=separate):
                    path.write_bytes(line(meta()))
                    append(path, event("task_started"), item("UserMessage", "first", content="first"), msg(0))
                    f = self.reader(CODEX)
                    before = f.snapshot(20)
                    rows = {i["id"]: i for i in before.items}
                    for n in (1, 2):
                        caption = f"new picture {n}"
                        picture = response("user", caption)
                        picture["payload"]["content"].append(dict(type="input_image",
                            image_url="data:image/gif;base64," + b64encode(gif(n)).decode()))
                        prompt = item("UserMessage", f"p{n}", content=[
                            dict(type="text", text=caption), dict(type="local_image")])
                        pair = [picture, prompt] if reverse else [prompt, picture]
                        for chunk in ([pair[:1], pair[1:]] if separate else [pair]):
                            append(path, *chunk)
                            delta = f.poll()
                            if delta.reset:
                                rows.clear()
                            rows.update((i["id"], i) for i in delta.items)
                            self.assertNotIn("pictures", rows["spring:first"])
                            self.assertEqual(list(rows.values()), self.reader(CODEX).snapshot(20).items)
                            replay = self.reader(CODEX)
                            resumed = replay.since(before.gen, before.cursor)
                            self.assertEqual((resumed or replay.snapshot(20)).items, delta.items)
                            before = delta
                        self.assertEqual(f.picture(f"spring:p{n}", 0), gif(n))
                    self.assertEqual(self.pages(self.reader(CODEX), 1), list(rows.values()))

    def test_codex_standalone_picture_does_not_resend(self):
        path = self.paths[CODEX]
        picture = response("user", "")
        picture["payload"]["content"].append(dict(type="input_image",
            image_url="data:image/gif;base64," + b64encode(gif(1)).decode()))
        append(path, meta(), event("task_started"), picture)
        f = self.reader(CODEX)
        snap = f.snapshot(10)
        append(path, msg(1))
        delta = f.poll()
        self.assertEqual(delta.gen, snap.gen)
        self.assertEqual([r["id"] for r in delta.items], ["spring:a1"])

    def test_concurrent_picture_results(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"),
               item("McpToolCall", "first", tool="snapshot"),
               item("McpToolCall", "second", tool="snapshot"))
        f = self.reader(CODEX)
        before = f.snapshot(10)
        for k, w in [("first", 1), ("second", 2)]:
            # A long GIF comment between one call and the other's result.
            image = gif(w)
            if w == 1:
                image = image[:19] + b"\x21\xfe" + (b"\xff" + b"x"*255)*8200 + b"\0" + image[19:]
            append(path, dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=k,
                   output=[dict(type="input_image", image_url="data:image/gif;base64," + b64encode(image).decode())])))
        delta = f.poll()
        self.assertEqual([i["id"] for i in before.items], [i["id"] for i in delta.items])
        self.assertEqual(self.reader(CODEX).snapshot(10).items, delta.items)
        self.assertEqual(f.picture("spring:second", 0), gif(2))

    def test_pictures_codex_reverse_order_and_generation(self):
        path = self.paths[CODEX]
        encoded = b64encode(gif(8)).decode()
        paste = response("user", "a tree")
        paste["payload"]["content"].extend([dict(type="input_image", image_url="data:image/gif;base64," + encoded)] * 15)
        append(path, meta(), event("task_started"),
               item("UserMessage", "u", content=[dict(type="text", text="a tree"),
                    dict(type="local_image", path="never-open.gif")]))
        f = self.reader(CODEX)
        first = f.snapshot(10)
        self.assertNotIn("pictures", first.items[0])
        append(path, paste, dict(type="response_item", payload=dict(type="image_generation_call", id="g", result=encoded)),
               event("image_generation_end", call_id="g", result=encoded, saved_path="ignored.gif"),
               event("image_generation_end", call_id="path", saved_path="ignored.gif"))
        delta = f.poll()
        self.assertEqual([i["id"] for i in delta.items], ["spring:u", "spring:g"])
        self.assertEqual([len(i["pictures"]) for i in delta.items], [12, 1])
        self.assertEqual(f.picture("spring:u", 11), gif(8))
        self.assertEqual(f.picture("spring:g", 0), gif(8))
        self.assertEqual(self.reader(CODEX).snapshot(10).items, delta.items)
        path.write_bytes(path.read_bytes().replace(encoded.encode(), b64encode(gif(9))))
        with self.assertRaises(LookupError):
            f.picture("spring:g", 0)
        self.assertTrue(f.poll().reset)

    def test_engine_observations(self):
        path = self.paths[CLAUDE]
        append(path, human(1), dict(type="assistant", uuid="a1", effort="high",
                                    message=dict(model="claude-opus-5-6", content="one")),
               dict(type="assistant", uuid="a2", effort="low", isSidechain=True,
                    message=dict(model="claude-haiku-5-5", content="other")))
        f = self.reader(CLAUDE)
        f.snapshot(20)
        self.assertEqual(f.engine, dict(model="opus", label="Opus 5.6", effort="high"))
        append(path, human(2, "<local-command-stdout>Set effort level to xhigh</local-command-stdout>"))
        f.poll()
        self.assertEqual(f.engine["effort"], "xhigh")
        self.assertEqual(latest_engine(CLAUDE, ref(CLAUDE), self.roots), f.engine)
        path = self.paths[CODEX]
        append(path, meta(), dict(type="turn_context", payload=dict(model="gpt-6.3-astra", effort="low")),
               msg(1), dict(type="turn_context", payload=dict(model="gpt-6.2-sol", effort="medium")), msg(2))
        f = self.reader(CODEX)
        f.snapshot(20)
        self.assertEqual(f.engine, dict(model="gpt-6.2-sol", label="GPT-6.2 Sol", effort="medium"))
        self.assertEqual(latest_engine(CODEX, ref(CODEX), self.roots), f.engine)
        append(path, dict(type="turn_context", payload=dict(model="gpt-6.3-astra")))
        f.poll()
        self.assertNotIn("effort", f.engine)
        self.assertEqual(latest_engine(CODEX, ref(CODEX), self.roots), f.engine)

    def test_engine_tail_boundaries(self):
        path = self.paths[CLAUDE]
        def read():
            return latest_engine(CLAUDE, ref(CLAUDE), self.roots)

        self.assertFalse(read())
        row = dict(type="assistant", sessionId="garden", effort="high", message=dict(model="claude-opus-5-6"))
        append(path, row, b"x" * (3 * 1024 * 1024))
        self.assertFalse(read())  # Do not scan backwards through an unfinished record.
        append(path, b"\n", row, dict(row, sessionId="other", effort="low"), b'{"model":\n',
               line(dict(row, effort="max"))[:-1])
        self.assertEqual(read(), dict(model="opus", label="Opus 5.6", effort="high"))
        duplicate = path.parents[1] / "another/garden.jsonl"
        duplicate.parent.mkdir()
        append(duplicate, row)
        self.assertFalse(read())

    def test_engine_archive(self):
        path = self.paths[CODEX].with_suffix(".jsonl.zst")
        data = line(meta()) + line(dict(type="turn_context", payload=dict(model="gpt-6.3-astra", effort="high")))
        path.write_bytes(zstd.compress(data))
        self.assertEqual(latest_engine(CODEX, ref(CODEX), self.roots)["effort"], "high")
        path.write_bytes(zstd.compress(data + b"x" * (3 * 1024 * 1024)))
        self.assertFalse(latest_engine(CODEX, ref(CODEX), self.roots))

    def test_exact_projection(self):
        for agent in self.paths:
            with self.subTest(agent=agent):
                self.paths[agent].write_bytes((FIXTURES / (agent + ".jsonl")).read_bytes())
                f = self.reader(agent)
                b = f.snapshot(60)
                expected = [
                    dict(kind="user", text="检查种子", at=1767225600000),
                    dict(kind="assistant", text="检查 **芽率**。"),
                    dict(kind="tool", tool="run", label="运行 pytest", sub="pytest beds", state="ok", more=True),
                    dict(kind="tool", tool="run", label="运行 lint", sub="lint beds", state="failed", more=True),
                    dict(kind="edit", tool="edit", label="beds.py", state="ok", more=True,
                         files=[{"path": "src/beds.py", "op": "update", "add": 3, "del": 2}]),
                    dict(kind="edit", tool="edit", label="notes.txt", state="ok", more=True,
                         files=[{"path": "notes.txt", "op": "create", "add": 2, "del": 0}]),
                    dict(kind="question", state="ok",
                         questions=[{"title": "颜色？", "options": ["蓝", "金"], "multi": False, "answer": "金"}]),
                    dict(kind="notice", notice="interrupted", text="已中断"),
                    dict(kind="notice", notice="error", text="执行出错，请在终端里查看"),
                    dict(kind="notice", notice="compacted", text="上下文已压缩"),
                    dict(kind="assistant", text="已完成。"),
                ]
                ids = ["c1:0", "c2:1", "call1:0", "c5:0", "c7:0", "c9:0",
                       "c11:0", "c13:interrupted", "c14:0", "c15:0", "c16:0"]
                if agent == CODEX:
                    ids = ["spring:" + s for s in "uabcdefghij"]
                    for d in expected:
                        d["turn"] = "spring"
                for i, name in enumerate(ids):
                    expected[i]["id"] = name
                self.assertEqual(b.items, expected)
                self.assertEqual((b.turn, b.has_more, f.bad_records), ("idle", False, 0))
                self.assertEqual(f.detail(ids[2]), Detail("7 passed", False, False))
                self.assertEqual(f.detail(ids[3]), Detail("lint failed", False, False))
                self.assertEqual(f.detail(ids[4]), Detail(
                    "--- a/src/beds.py\n+++ b/src/beds.py\n@@ -8,2 +8,3 @@\n soil\n-red\n+blue\n+gold\n"
                    "@@ -14,1 +15,1 @@\n-dry\n+wet\n", True, False))
                self.assertEqual(f.detail(ids[5]), Detail(
                    "--- /dev/null\n+++ b/notes.txt\n@@ -0,0 +1,2 @@\n+a\n+b\n", True, False))
                self.assertEqual(f.since(b.gen, b.cursor).items, [])
                self.assertIsNone(f.poll())
                self.assertEqual(self.pages(self.reader(agent), 2), expected)

    def test_resolver(self):
        p = self.paths[CLAUDE]
        append(p, human(1))
        for agent, match, reason in (
            ("other", None, "unsupported"), (AGY, None, "no_record"), (CLAUDE, None, "no_record"),
            (CLAUDE, ref(CLAUDE, "different"), "no_record"),
            (CLAUDE, ref(CODEX), "no_record"), (CLAUDE, ref(CLAUDE, "../garden"), "no_record"),
        ):
            with self.assertRaises(FeedUnavailable) as ex:
                open_feed(agent, match, "", self.roots)
            self.assertEqual(ex.exception.reason, reason)
        child = p.parent / "subagents/garden.jsonl"
        child.parent.mkdir()
        child.write_bytes(p.read_bytes())
        with self.assertRaises(FeedUnavailable):
            self.reader(CLAUDE, ref(CLAUDE, str(child), "path"))
        other = p.parents[1] / "second/garden.jsonl"
        other.parent.mkdir()
        append(other, dict(human(2), sessionId="wrong"))
        self.assertEqual(texts(self.reader(CLAUDE).snapshot(1)), ["1"])
        other.write_bytes(p.read_bytes())
        with self.assertRaisesRegex(FeedUnavailable, "ambiguous"):
            self.reader(CLAUDE)
        self.assertEqual(texts(self.reader(CLAUDE, ref(CLAUDE, str(p), "path")).snapshot(2)), ["1"])
        append(self.paths[CODEX], meta("wrong"), msg(1))
        with self.assertRaises(FeedUnavailable):
            self.reader(CODEX)

    def test_concealed_text(self):
        append(self.paths[CODEX], meta(), msg(1, "start\x1b[8mhidden\n雪\x1b[1;28mend"))
        self.assertEqual(texts(self.reader(CODEX).snapshot(10)), ["start      \n  end"])

    def test_live_claude(self):
        path = self.paths[CLAUDE]
        row = line(human(2, "你好", parentUuid="u1"))
        append(path, human(1), row[:-4])
        f = self.reader(CLAUDE)
        b = f.snapshot(60)
        self.assertEqual(texts(b), ["1"])
        self.assertIsNone(f.poll())
        append(path, row[-4:-1])
        self.assertIsNone(f.poll())
        append(path, b"\n", b"not-json\n", b"[]\n",
               dict(type="call-started", toolUseId="early", name="Bash", input={"command": "build -v"}))
        delta = f.poll()
        self.assertEqual(delta.turn, "working")
        self.assertEqual(f.bad_records, 2)
        self.assertEqual(delta.items[0]["text"], "你好")
        active = delta.items[1]
        self.assertEqual(active["state"], "running")
        append(path, dict(type="assistant", uuid="a", parentUuid="u2", message={"content": [
            {"type": "tool_use", "id": "early", "name": "Bash", "input": {"command": "build -v"}}]}),
            dict(type="user", uuid="r", parentUuid="a", message={"content": [
                {"type": "tool_result", "tool_use_id": "early"}]}, toolUseResult={"stdout": "ok"}),
            dict(type="system", subtype="turn_duration", uuid="end", parentUuid="r"))
        result = f.poll()
        self.assertEqual(result.turn, "idle")
        self.assertFalse(result.reset)
        self.assertEqual(result.items, [dict(active, state="ok", more=True)])
        self.assertEqual(f.detail(active["id"]).body, "ok")
        self.assertEqual(f.since(delta.gen, delta.cursor), result)
        self.assertEqual(self.reader(CLAUDE).since(delta.gen, delta.cursor), result)
        self.assertEqual(self.reader(CLAUDE).since(b.gen, b.cursor).items, [delta.items[0], *result.items])
        self.assertIsNone(f.since(b.gen, "bad"))
        self.assertIsNone(f.poll())

    def test_live_codex(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"), item("CommandExecution", "id", True, command="date"))
        f = self.reader(CODEX)
        b = f.snapshot(60)
        self.assertEqual(b.items[0]["state"], "running")
        append(path, item("CommandExecution", "id", command="date", aggregated_output="Friday",
                          status="completed", exit_code=0), msg(1), event("task_complete"))
        result = f.poll()
        self.assertEqual(result.turn, "idle")
        self.assertEqual(result.items[0], dict(b.items[0], state="ok", more=True))
        self.assertEqual(result.items[1]["text"], "1")
        self.assertEqual(f.since(b.gen, b.cursor), result)
        self.assertEqual(self.reader(CODEX).since(b.gen, b.cursor), result)
        self.assertEqual(f.detail("spring:id"), Detail("Friday", False, False))
        self.assertEqual(f.snapshot(60).items, result.items)

    def test_rewrites(self):
        path = self.paths[CLAUDE]
        append(path, human(1), human(2), human(3))
        f = self.reader(CLAUDE)
        for mode in ("truncate", "overwrite", "replace"):
            with self.subTest(mode=mode):
                old = f.snapshot(60)
                if mode == "truncate":
                    path.write_bytes(line(human(4)))
                elif mode == "overwrite":
                    path.write_bytes(line(human(5)))
                else:
                    new = path.with_suffix(".new")
                    new.write_bytes(path.read_bytes())
                    new.replace(path)
                self.assertIsNone(f.since(old.gen, old.cursor))
                self.assertIsNone(self.reader(CLAUDE).since(old.gen, old.cursor))
                batch = f.poll()
                self.assertTrue(batch.reset)
                self.assertNotEqual(batch.gen, old.gen)
                self.assertEqual(texts(batch), ["4" if mode == "truncate" else "5"])

    def test_regrown_prefix(self):
        path = self.paths[CLAUDE]
        append(path, *(human(i, str(i).zfill(4) + "x"*128) for i in range(80)))
        f = self.reader(CLAUDE)
        old = f.snapshot(80)
        path.write_bytes(path.read_bytes().replace(b"0020xxx", b"editxxx") + line(human(80)))
        self.assertIsNone(self.reader(CLAUDE).since(old.gen, old.cursor))
        reset = f.poll()
        self.assertTrue(reset.reset)
        self.assertNotEqual(reset.gen, old.gen)
        self.assertTrue(texts(reset)[19].startswith("edit"))

    def test_regrown_long_prefix(self):
        path = self.paths[CLAUDE]
        append(path, *(human(i, f"{i:04}" + "x"*4096) for i in range(500)))
        f = self.reader(CLAUDE)
        old = f.snapshot(4)
        path.write_bytes(path.read_bytes().replace(b"0210xxx", b"editxxx") + line(human(500)))
        self.assertIsNone(self.reader(CLAUDE).since(old.gen, old.cursor))
        with patch.object(f._log, "read", wraps=f._log.read) as read:
            f.poll()
            self.assertLess(sum(end-start for (start, end), _ in read.call_args_list), 512 * 1024)
        for _ in range(10):
            if (delta := f.poll()) and delta.reset:
                break
        self.assertNotEqual(f.gen, old.gen)
        with patch.object(f._log, "read", wraps=f._log.read) as read:
            self.assertIsNone(f.poll())
            read.assert_not_called()

    def test_growth_during_verification(self):
        path = self.paths[CLAUDE]
        row = line(human(0, "x"*12000 + "old"))
        append(path, row, b" " * (10*BLOCK - len(row) - 1) + b"\n")
        f = self.reader(CLAUDE)
        f.snapshot(4)
        append(path, human(1))
        old = f.poll()
        with path.open("r+b") as file:
            file.seek(row.index(b"old"))
            file.write(b"new")
        append(path, b" " * (4*BLOCK-1) + b"\n", human(2))
        self.assertIsNone(self.reader(CLAUDE).since(old.gen, old.cursor))
        for _ in range(21):
            if (delta := f.poll()) and delta.reset:
                break
        self.assertNotEqual(old.gen, f.gen)
        self.assertIsNone(f.since(old.gen, old.cursor))
        self.assertTrue(texts(delta)[0].endswith("new"))

    def test_verification_budget(self):
        path = self.paths[CLAUDE]
        append(path, human(0))
        tail = line(human(1)) + line(human(2))
        with path.open("ab") as file:
            file.truncate(4096 * BLOCK - len(tail) - 1)
        append(path, b"\n" + tail)
        f = self.reader(CLAUDE)
        f.snapshot(1)
        for chunk in (b" "*BLOCK, b" "*BLOCK, line(human(3))):
            append(path, chunk)
            with patch.object(f._log, "read", wraps=f._log.read) as read:
                delta = f.poll()
                self.assertLessEqual(sum(b-a for (a,b), _ in read.call_args_list), 8*BLOCK)
        self.assertEqual(texts(delta), ["3"])
        self.assertEqual(self.reader(CLAUDE).since(delta.gen, delta.cursor).items, [])

    def test_quiet_verification(self):
        path = self.paths[CLAUDE]
        append(path, human(0))
        with path.open("ab") as file:
            file.truncate(200 * 1024**2)
        append(path, b"\n", human(1), human(2))
        f = self.reader(CLAUDE)
        f.snapshot(1)
        with patch("feed._files.time.monotonic", return_value=0) as clock:
            append(path, human(3))
            self.assertEqual(texts(f.poll()), ["3"])
            with patch.object(f._log, "read", wraps=f._log.read) as read:
                for _ in range(800):
                    clock.return_value += .25
                    self.assertIsNone(f.poll())
                self.assertLessEqual(sum(b-a for (a,b), _ in read.call_args_list), 50 * 1024**2)
            for _ in range(610):
                clock.return_value += 1
                self.assertIsNone(f.poll())
            with patch.object(f._log, "read", wraps=f._log.read) as read:
                clock.return_value += 1
                self.assertIsNone(f.poll())
                read.assert_not_called()

    def test_partial_verification_budget(self):
        path = self.paths[CLAUDE]
        append(path, human(0))
        f = self.reader(CLAUDE)
        f.snapshot(1)
        for _ in range(16):
            append(path, b" " * BLOCK)
            with patch.object(f._log, "read", wraps=f._log.read) as read:
                self.assertIsNone(f.poll())
                self.assertLessEqual(sum(b-a for (a,b), _ in read.call_args_list), 4*BLOCK)
        # Even when the new tail is itself incomplete, an earlier newline
        # in a regrown suffix must be found once the writer goes quiet.
        with path.open("r+b") as file:
            file.seek(f._log.end)
            file.write(line(human(1)))
        append(path, b" ")
        for _ in range(40):
            if delta := f.poll():
                break
        self.assertEqual(texts(delta), ["1"])
        append(path, human(2))
        self.assertEqual(texts(f.poll()), ["2"])

    def test_answer_before_long_partial_write(self):
        for agent, path in self.paths.items():
            with self.subTest(agent=agent):
                append(path, human(0) if agent == CLAUDE else meta())
                f = self.reader(agent)
                old = f.snapshot(5)
                def answer(n, text):
                    if agent == CODEX:
                        return msg(n, text)
                    return dict(type="assistant", uuid=f"a{n}", message=dict(content=text))
                unfinished = line(answer(2, "x" * 2**21))
                append(path, answer(1, "ready"), answer(3, "y"*BLOCK), unfinished[:-1])
                delta = f.poll()
                self.assertIsNotNone(delta)
                self.assertEqual(texts(delta), ["ready", "y"*BLOCK])
                self.assertEqual(self.reader(agent).since(old.gen, old.cursor), delta)
                self.assertIsNone(f.poll())
                append(path, b"\n")
                self.assertEqual(texts(f.poll()), ["x" * 65536])
                self.assertIsNone(f.poll())

    def test_page_then_completion(self):
        from readers import Reader
        from worker import Feeds, Worker
        path = self.paths[CLAUDE]
        append(path, human(0), start_call("old"), *(human(i) for i in range(1, 61)))
        p = dict(pane_id="p", project="", agent_session=ref(CLAUDE), kind=CLAUDE, unsupported=False)
        reader = Reader(p, None)
        reader.handle = f = self.reader(CLAUDE)
        snap = f.snapshot(60)
        reader.gen = snap.gen
        worker = Worker.__new__(Worker)
        worker.conn = worker.serial = 1
        worker.high, worker.bulk, worker.queued = deque(), deque(), 0
        worker.inbox, worker.flow = Mock(panes={}), Mock()
        worker.writable, worker.output = asyncio.Event(), asyncio.Event()
        worker.writable.set()
        feeds = worker.feeds = Feeds(worker)
        feeds.cache["term_a"] = reader
        feeds.open(dict(id="term_a", limit=60))
        worker.send(dict(type="feed.picture", id="term_a"))
        worker.send(dict(type="feed.page", id="term_b"))
        asyncio.run(feeds.more(dict(type="feed.before", id="term_a", gen=snap.gen, nonce="before_01",
                                    before=snap.items[0]["id"], limit=60, version=0), feeds.active))
        page = json.loads(worker.bulk[-1][-1])
        append(path, end_call("old"))
        delta = f.poll()
        feeds.send_batch(feeds.active, delta, delta.items, False)
        with self.subTest("reconnect"):
            cold = self.reader(CLAUDE).since(page["gen"], page.get("cursor", snap.cursor))
            self.assertEqual(cold.items, [dict(page["items"][1], state="ok", more=True)])
        with self.subTest("queue"):
            self.assertEqual([entry[2] for entry in worker.high], ["feed.page", "feed.delta"])
            self.assertEqual([entry[3] for entry in worker.bulk], ["term_a", "term_b"])
            self.assertEqual(worker.queued, sum(len(entry[-1]) for entry in worker.high + worker.bulk))

    def test_resume_expanded_page(self):
        path = self.paths[CLAUDE]
        append(path, human(0), start_call("distant"), dict(type="progress", data="x"*1_100_000),
               *(human(i) for i in range(1, 61)))
        f = self.reader(CLAUDE)
        snap = f.snapshot(60)
        page = f.before(snap.items[0]["id"], 60)
        append(path, end_call("distant"))
        expected = [dict(page.items[-1], state="ok", more=True)]
        self.assertEqual(f.poll().items, expected)
        self.assertEqual(self.reader(CLAUDE).since(page.gen, page.cursor).items, expected)

    def test_resume_without_undelivered_page(self):
        path = self.paths[CLAUDE]
        append(path, human(0), start_call("old"), human(1))
        f = self.reader(CLAUDE)
        snap = f.snapshot(1)
        page = f.before(snap.items[0]["id"], 2)
        self.assertEqual(page.items[-1]["state"], "running")
        append(path, end_call("old"))
        self.assertEqual(f.since(snap.gen, snap.cursor).items, [])
        self.assertIsNone(f.poll())
        again = f.before(snap.items[0]["id"], 2)
        self.assertEqual(again.items[-1], dict(page.items[-1], state="ok", more=True))

    def test_distant_result_on_next_page(self):
        path = self.paths[CLAUDE]
        append(path, human(0), start_call("unseen"), dict(type="progress", data="x"*1_100_000), human(1))
        f = self.reader(CLAUDE)
        snap = f.snapshot(1)
        append(path, end_call("unseen"))
        self.assertEqual(f.poll().items, [])
        page = f.before(snap.items[0]["id"], 2)
        self.assertEqual(page.items[-1]["state"], "ok")

    def test_page_wire_floor(self):
        from readers import Reader
        path = self.paths[CLAUDE]
        append(path, human(0), start_call("older"), *(human(i, "x"*64000) for i in range(1, 10)),
               *(human(i) for i in range(10, 70)))
        p = dict(pane_id="p", project="", agent_session=ref(CLAUDE), kind=CLAUDE, unsupported=False)
        reader = Reader(p, None)
        reader.handle = f = self.reader(CLAUDE)
        initial = Reader(p, None)
        initial.handle = self.reader(CLAUDE)
        bounded = initial.read(p, dict(limit=100))[0]
        snap = f.snapshot(60)
        page = reader.page(snap.items[0]["id"], 60)
        self.assertEqual((page.has_more, len(page.items)), (True, 8))
        append(path, end_call("older"))
        with self.subTest("snapshot"):
            self.assertTrue(bounded.has_more)
            self.assertEqual(initial.handle.poll().items, [])
        cold = self.reader(CLAUDE)
        for handle, batch in ((f, f.poll()), (cold, cold.since(page.gen, page.cursor))):
            with self.subTest(live=handle is f):
                self.assertEqual(batch.items, [])
                older = handle.before(page.items[0]["id"], 60)
                self.assertEqual(older.items[1]["state"], "ok")

    def test_handover_results(self):
        from readers import Reader
        path = self.paths[CLAUDE]
        append(path, human(0))
        for i in range(80):
            append(path, start_call(str(i)), end_call(str(i)))
        old = self.reader(CLAUDE).snapshot(32)
        p = dict(pane_id="p", project="", agent_session=ref(CLAUDE), kind=CLAUDE, unsupported=False)
        reader = Reader(p, None)
        self.addCleanup(reader.close)
        reader.gen, reader.recent = old.gen, dict(cursor=old.cursor)
        f = self.reader(CLAUDE)
        with patch("readers.feed.open_feed", return_value=f), patch.object(f, "_record", wraps=f._record) as decode:
            batch, snapshot = reader.batch(p, dict(limit=60))
            self.assertTrue(snapshot)
            self.assertEqual((batch.gen, len(batch.items), batch.items[-32:]), (old.gen, 60, old.items))
            self.assertLessEqual(decode.call_count, 122)
        self.assertEqual(f.detail(batch.items[-1]["id"]).body, "Friday")
        append(path, start_call("later"))
        pending, = f.poll().items
        append(path, end_call("later"))
        self.assertEqual(f.poll().items, [dict(pending, state="ok", more=True)])
        new = path.with_suffix(".new")
        new.write_bytes(path.read_bytes())
        new.replace(path)
        reader.close()
        with patch("readers.roots", return_value=self.roots):
            self.assertNotEqual(reader.batch(p, dict(limit=60))[0].gen, old.gen)

    def test_shared_rollout_names(self):
        path = self.paths[CODEX]
        append(path, meta(), msg(1))
        for i in range(16):
            sid = f"other{i}"
            day = path.parent.with_name(f"day{i}")
            day.mkdir()
            append(day / f"rollout-01-{sid}.jsonl", meta(sid), msg(i))
        with patch("os.scandir", wraps=os.scandir) as scans:
            for i in range(16):
                self.reader(CODEX, ref(CODEX, f"other{i}")).snapshot(1)
            self.assertLess(scans.call_count, 32)
        f = self.reader(CODEX)
        f.snapshot(5)
        child = path.with_name("rollout-0002-garden_next.jsonl")
        header = line(meta(history_base={"thread_id": "garden", "end_byte_offset": path.stat().st_size}))
        append(child, header[:-1])
        self.assertIsNone(f.poll())
        append(child, b"\n", msg(2))
        self.assertEqual(texts(f.poll()), ["1", "2"])
        append(path.with_name("rollout-0003-garden_fork.jsonl"), header, msg(3))
        with self.assertRaisesRegex(FeedUnavailable, "ambiguous"):
            f.poll()

    def test_same_stamp_rollout(self):
        from feed._files import RolloutWatch
        path = self.paths[CODEX]
        append(path, meta(), msg(1))
        coarse = 1_700_000_000_000_000_000
        with patch.object(RolloutWatch, "_stamp", return_value=(1, 2, coarse, coarse, 0, 64)):
            f = self.reader(CODEX)
            f.snapshot(5)
            append(path.with_name("rollout-0002-garden.jsonl"), meta(), msg(2))
            with self.subTest("open"), self.assertRaisesRegex(FeedUnavailable, "ambiguous"):
                self.reader(CODEX)
            with self.subTest("poll"), self.assertRaisesRegex(FeedUnavailable, "ambiguous"):
                with patch("feed._files.time.monotonic", return_value=10**10):
                    f.poll()

    def test_recent_rollout_same_stamp(self):
        from feed._files import RolloutWatch
        path = self.paths[CODEX]
        append(path, meta(), msg(1))
        recent = int(time()) * 10**9 - 500_000_123
        with patch.object(RolloutWatch, "_stamp", return_value=(1, 2, recent, recent, 0, 64)):
            self.reader(CODEX).snapshot(5)
            append(path.with_name("rollout-0002-garden.jsonl"), meta(), msg(2))
            with self.assertRaisesRegex(FeedUnavailable, "ambiguous"):
                self.reader(CODEX)

    def test_branch_and_compaction(self):
        path = self.paths[CLAUDE]
        append(path, human(1, parentUuid=None), human(2, parentUuid="u1"), human(3, parentUuid="u2"))
        f = self.reader(CLAUDE)
        b = f.snapshot(60)
        append(path, human(4, parentUuid="u1"))
        reset = f.poll()
        self.assertTrue(reset.reset)
        self.assertNotEqual(reset.gen, b.gen)
        self.assertEqual(texts(reset), ["1", "4"])
        self.assertIsNone(f.since(b.gen, b.cursor))
        self.assertIsNone(self.reader(CLAUDE).since(b.gen, b.cursor))
        append(path, dict(type="system", subtype="compact_boundary", uuid="s", parentUuid=None,
                          logicalParentUuid="u4"), human(5, parentUuid="s"))
        delta = f.poll()
        self.assertFalse(delta.reset)
        self.assertEqual(texts(delta), ["上下文已压缩", "5"])
        self.assertEqual(texts(f.snapshot(60)), ["1", "4", "上下文已压缩", "5"])

    def pages(self, f, size):
        batch = f.snapshot(size)
        items = batch.items
        while batch.has_more:
            self.assertTrue(batch.items)
            batch = f.before(batch.items[0]["id"], size)
            self.assertLessEqual(len(batch.items), size)
            self.assertFalse({i["id"] for i in items} & {i["id"] for i in batch.items})
            items = batch.items + items
        self.assertEqual(f.before(items[0]["id"], size).items, [])
        return items

    def test_pages_and_boundaries(self):
        for agent, make in ((CLAUDE, human), (CODEX, msg)):
            path = self.paths[agent]
            records = [line(meta())] if agent == CODEX else []
            records.extend(line(make(i, "花" * (i % 29 * 32) + str(i))) for i in range(200))
            records.append(line(make(200, "s" * (BLOCK * 3))))
            # Start the last record exactly on a reverse-block boundary.
            records.append(line(make(201, "e" * (BLOCK - len(line(make(201, "")))))))
            path.write_bytes(b"".join(records))
            actual = self.pages(self.reader(agent), 7)
            self.assertEqual(len(actual), 202)
            self.assertEqual([i["text"] for i in actual[:200]], ["花" * (i % 29 * 32) + str(i) for i in range(200)])
            self.assertEqual(actual[200]["text"], "s" * BLOCK)
            self.assertEqual(actual, self.reader(agent).snapshot(500).items)

    def test_newest_answer_on_older_page(self):
        def answer(text):
            return dict(type="assistant", uuid="answer", message=dict(content=text))
        append(self.paths[CLAUDE], human(0), answer("draft"), answer("final"),
               *(human(n) for n in range(1, 61)))
        f = self.reader(CLAUDE)
        snap = f.snapshot(60)
        page = f.before(snap.items[0]["id"], 2)
        self.assertEqual(texts(page), ["0", "final"])
        self.assertFalse(page.has_more)
        self.assertEqual(f.before("answer:0", 1).items, page.items[:1])
        self.assertEqual(f.snapshot(62).items, page.items + snap.items)

    def test_newest_command_detail_on_reverse_read(self):
        path = self.paths[CODEX]
        def command(output):
            return item("CommandExecution", "key", command="date", output=output)
        for started in (False, True):
            with self.subTest(started=started):
                path.write_bytes(line(meta()) + line(msg(0)))
                if started:
                    append(path, item("CommandExecution", "key", True, command="date"))
                append(path, *(command(str(i)) for i in range(6)), msg(1))
                f = self.reader(CODEX)
                snap = f.snapshot(10)
                self.assertEqual(f.detail("spring:key").body, "5")
                self.assertEqual([i["id"] for i in snap.items], ["spring:a0", "spring:key", "spring:a1"])
                self.assertEqual(self.pages(f, 1), snap.items)
                self.assertEqual(f.detail_page("spring:key")["body"], "5")

    def test_continuation(self):
        for use_bytes in (False, True):
            for shared in (True, False):
                with self.subTest(use_bytes=use_bytes, shared=shared):
                    sid = "garden" if shared else "old"
                    base = self.paths[CODEX].with_name(f"rollout-0000-{sid}.jsonl")
                    prefix = line(meta(sid)) + b"".join(line(msg(n)) for n in range(15))
                    base.write_bytes(prefix + line(msg(99)))
                    cut = {"thread_id": sid, "end_ordinal_exclusive": 16}
                    if use_bytes:
                        cut["end_byte_offset"] = len(prefix)
                    path = self.paths[CODEX]
                    path.write_bytes(line(meta(history_base=cut)) + b"".join(line(msg(n)) for n in range(15, 29)))
                    self.assertEqual([i["text"] for i in self.pages(self.reader(CODEX), 4)],
                                     list(map(str, range(29))))
                    for saved in (path, base):
                        saved.rename(saved.with_suffix(f".saved-{use_bytes}-{shared}"))

    def test_thread_suffix_and_branch_ambiguity(self):
        parent = self.paths[CODEX]
        one = line(meta()) + line(msg(1))
        append(parent, one, msg(99))
        middle = parent.with_name("rollout-0002-garden_next.jsonl")
        base = {"thread_id": "garden", "end_byte_offset": len(one), "end_ordinal_exclusive": 2}
        two = line(meta(history_base=base)) + line(msg(2))
        append(middle, two, msg(98))
        child = parent.with_name("rollout-0003-garden_final.jsonl")
        link = {"thread_id": "next", "end_ordinal_exclusive": 4}
        append(child, meta(history_base=link), msg(3))
        for match in (ref(CODEX), ref(CODEX, "final"), ref(CODEX, str(child), "path")):
            self.assertEqual(texts(self.reader(CODEX, match).snapshot(60)), ["1", "2", "3"])
        sibling = child.with_name("rollout-0004-garden_sibling.jsonl")
        append(sibling, meta(history_base=link), msg(4))
        with self.assertRaisesRegex(FeedUnavailable, "ambiguous"):
            self.reader(CODEX)

    def test_rotation_grace(self):
        for agent, head in ((CODEX, line(meta())), (CLAUDE, line(human(0)))):
            path = self.paths[agent]
            append(path, head)
            f = self.reader(agent)
            snap = f.snapshot(5)
            path.rename(path.with_suffix(".old"))
            with patch("feed.time.monotonic", return_value=10) as clock:
                for i in range(4):
                    self.assertIsNone(f.poll())
                    clock.return_value += .06
                append(path, head[:-1])
                self.assertIsNone(f.poll())
                append(path, b"\n", msg(1) if agent == CODEX else human(1))
                reset = f.poll()
                self.assertTrue(reset.reset)
                self.assertNotEqual(reset.gen, snap.gen)
                self.assertEqual(texts(reset)[-1], "1")
                path.rename(path.with_suffix(".gone"))
                self.assertIsNone(f.poll())
                clock.return_value += 2
                with self.assertRaisesRegex(FeedUnavailable, "no_record"):
                    f.poll()

    def test_wrong_session_after_rotation(self):
        path = self.paths[CODEX]
        append(path, meta(), msg(1))
        f = self.reader(CODEX)
        b = f.snapshot(60)
        path.write_bytes(b"")
        self.assertEqual(f.poll().items, [])
        append(path, meta("another"), msg("private"))
        self.assertIsNone(f.since(b.gen, b.cursor))
        with self.assertRaisesRegex(FeedUnavailable, "no_record"):
            f.poll()

    def test_parallel_calls_and_late_result(self):
        path = self.paths[CLAUDE]
        def call(key, parent):
            return dict(type="assistant", uuid=key, parentUuid=parent, message={"content": [
                {"type": "tool_use", "name": "Bash", "id": key, "input": {"command": "check"}}]})
        def result(key, interrupted):
            return dict(type="user", uuid=key + "-result", parentUuid=key, message={"content": [
                {"type": "tool_result", "tool_use_id": key}]},
                        toolUseResult={"stdout": key, "interrupted": interrupted})
        append(path, human(1), call("left", "u1"), call("right", "left"),
               dict(type="attachment", uuid="attachment", parentUuid="right"))
        f = self.reader(CLAUDE)
        b = f.snapshot(60)
        append(path, result("left", False), result("right", True))
        delta = f.poll()
        self.assertFalse(delta.reset)
        self.assertEqual([i["id"] for i in delta.items[:2]], [i["id"] for i in b.items[-2:]])
        self.assertEqual([i["state"] for i in delta.items[:2]], ["ok", "cancelled"])
        self.assertEqual(delta.items[-1]["notice"], "interrupted")
        self.assertEqual(delta.turn, "idle")
        self.assertEqual(self.reader(CLAUDE).since(b.gen, b.cursor), delta)
        self.assertEqual(f.detail("left:0").body, "left")

    def test_old_call_outside_snapshot(self):
        path = self.paths[CLAUDE]
        append(path, human(1), dict(type="assistant", uuid="old", message={"content": [
            {"type": "tool_use", "id": "cmd", "name": "Bash", "input": {"command": "check"}}]}))
        append(path, *(human(n) for n in range(2, 100)))
        f = self.reader(CLAUDE)
        b = f.snapshot(5)
        self.assertEqual(texts(b), ["95", "96", "97", "98", "99"])
        append(path, dict(type="user", uuid="result", message={"content": [
            {"type": "tool_result", "tool_use_id": "cmd", "content": "done"}]}))
        delta = f.poll()
        self.assertEqual(delta.items, [])
        page = f.before(b.items[0]["id"], 120)
        self.assertEqual([i["id"] for i in page.items if i.get("state") == "ok"], ["old:0"])
        self.assertEqual(texts(f.snapshot(1)), ["99"])
        self.assertEqual(f.detail("old:0").body, "done")
        self.assertEqual(self.reader(CLAUDE).since(b.gen, b.cursor), delta)

    def test_soak(self):
        # Separate processes give each reader its own peak RSS measurement.
        def run(agent):
            return subprocess.run([sys.executable, "-I", "-B", __file__, "--soak", agent],
                                  capture_output=True, text=True, timeout=60)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for result in pool.map(run, (CLAUDE, CODEX)):
                print(result.stdout, end="")
                self.assertEqual(result.returncode, 0, result.stderr)

    def soak(self, agent):
        path = self.paths[agent]
        make = human if agent == CLAUDE else msg
        with path.open("wb") as out:
            if agent == CODEX:
                out.write(line(meta()))
            for n in range(15360):
                out.write(line(make(-n-1, "x" * 4096)))
        size = path.stat().st_size / 1024**2
        self.assertGreaterEqual(size, 60)
        def rss():
            high = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return high / (1024**2 if sys.platform == "darwin" else 1024)
        base = rss()
        reader = self.reader(agent)
        first = reader.snapshot(60)
        anchor = first.items[0]["id"]
        samples = []
        worst_p99 = worst_mean = 0
        with path.open("ab", buffering=0) as out:
            for n in range(200000):
                out.write(line(mixed(agent, n)))
                # Work of this thread, not waiting for a processor that others use.
                start = thread_time()
                delta = reader.poll()
                samples.append((thread_time()-start)*1000)
                self.assertIsNotNone(delta)
                self.assertFalse(delta.reset)
                if n % 8 == 4:
                    self.assertEqual(delta.items[0]["state"], "ok")
                if n % 1000 == 999:
                    worst_p99 = max(worst_p99, sorted(samples)[989])
                    worst_mean = max(worst_mean, sum(samples) / len(samples))
                    samples.clear()
                    page = reader.before(anchor, 50)
                    self.assertEqual(len(page.items), 50)
                    anchor = page.items[0]["id"]
                    self.assertLess(rss() - base, 15)
        self.assertEqual(reader.dropped_results, 0)
        print(f"{agent} {size:.1f} MiB + 200000 records, worst 1000-append mean {worst_mean:.3f} ms, "
              f"worst p99 {worst_p99:.3f} ms, peak RSS growth {rss()-base:.2f} MiB")
        self.assertLess(worst_mean, 1)
        self.assertLess(worst_p99, 1)

    def test_differential_replay(self):
        # Ordered dict assignment has the phone's upsert semantics. No sorting
        # or repair is allowed on the client after applying a batch.
        for agent in (CLAUDE, CODEX):
            for seed in (123, 456, 987):
                with self.subTest(agent=agent, seed=seed):
                    rng = random.Random(seed)
                    path = self.paths[agent]
                    path.write_bytes(line(meta()) if agent == CODEX else line(human("begin")))
                    pending = []
                    def generate(n):
                        if pending and rng.random() < .22:
                            name = pending.pop(rng.randrange(len(pending)))
                            return (end_call(name) if agent == CLAUDE else
                                    item("CommandExecution", name, command="date", output="Friday"))
                        if rng.random() < .25:
                            key = str(n)
                            pending.append(key)
                            return (start_call(key) if agent == CLAUDE else
                                    item("CommandExecution", key, True, command="date"))
                        if agent == CLAUDE:
                            return rng.choice([human(n), dict(type="progress", uuid=f"p{n}"),
                                               dict(type="assistant", uuid=f"m{n}", message={"content": str(n)})])
                        return rng.choice([msg(n), event("token_count"), item("UserMessage", f"u{n}", content=str(n)),
                                           response("assistant", "duplicate"), item("ContextCompaction", f"x{n}")])

                    append(path, *(generate(n) for n in range(45)))
                    f = self.reader(agent)
                    b = f.snapshot(rng.randint(1, 18))
                    client = {i["id"]: i for i in b.items}

                    def older():
                        nonlocal b, client
                        if not client:
                            return False
                        page = f.before(next(iter(client)), rng.randint(1, 20))
                        self.assertFalse(client.keys() & {i["id"] for i in page.items})
                        client = {i["id"]: i for i in page.items} | client
                        b = page
                        return page.has_more

                    def compare(full=False):
                        with closing(open_feed(agent, ref(agent), "", self.roots)) as reference:
                            fresh = reference.snapshot(10000).items
                        expected = fresh if full else fresh[len(fresh)-len(client):]
                        self.assertEqual(list(client), [i["id"] for i in expected])
                        self.assertEqual(list(client.values()), expected)

                    for n in range(45, 345):
                        if rng.random() < .25:
                            older()
                        append(path, generate(n))
                        action = rng.randrange(12)
                        if action == 0:
                            batch = f.snapshot(rng.randint(1, 25))
                            client.clear()
                        elif action < 5:
                            if action == 1:
                                f.close()
                                f = self.reader(agent)
                            batch = f.since(b.gen, b.cursor)
                            if batch is None:
                                batch = f.snapshot(20)
                                client.clear()
                        else:
                            batch = f.poll()
                            self.assertIsNotNone(batch)
                        if batch.reset:
                            client.clear()
                        for entry in batch.items:
                            client[entry["id"]] = entry
                        b = batch
                        if n % 25 == 0:
                            compare()
                    while older():
                        pass
                    compare(full=True)

    def test_random_record_portions(self):
        def records():
            for n, end in enumerate(rng.sample(["error", "stop", "done", "large"], 4)):
                turn = f"turn{n}"
                a, b = f"a{n}", f"b{n}"
                output = "x" * (2**20 + 1) if end == "large" else "ok"
                image = b64encode(gif(n + 1)).decode()
                if agent == CLAUDE:
                    yield human(n, [dict(type="image", source=dict(type="base64", data=image)),
                                    dict(type="text", text=turn)])
                    yield start_call(a)
                    yield start_call(b)
                    result = end_call(a)
                    result["message"]["content"][0]["content"] = output
                    yield result
                    yield dict(type="call-started", name="Bash", toolUseId=b, input=dict(command="date"))
                    if end == "stop":
                        yield human(f"stop{n}", interruptedMessageId=b)
                        continue
                    if end == "error":
                        yield dict(type="system", subtype="api_error")
                    else:
                        yield end_call(b)
                    yield dict(type="assistant", uuid=f"end{n}", message=dict(content=turn, stop_reason="end_turn"))
                else:
                    def native(row):
                        row["payload"]["turn_id"] = turn
                        return row
                    yield native(event("task_started"))
                    yield native(item("UserMessage", "start", content=turn))
                    yield native(msg(f"note{n}"))
                    for k in (1, 2):
                        text = rng.choice(["caption", f"picture {k}"])
                        pic = response("user", text)
                        pic["payload"]["content"].append(dict(type="input_image",
                            image_url="data:image/gif;base64," + b64encode(gif(2*n + k)).decode()))
                        user = native(item("UserMessage", f"p{k}", content=[
                            dict(type="text", text=text), dict(type="local_image")]))
                        yield from rng.choice([(pic, user), (user, pic)])
                    for key in (a, b):
                        yield native(item("CommandExecution", key, True, command="date"))
                    yield native(item("CommandExecution", a, command="date", output=output))
                    if end == "stop":
                        yield native(event("turn_aborted"))
                        continue
                    if end == "error":
                        yield native(event("error"))
                    else:
                        yield native(item("CommandExecution", b, command="date", output="ok"))
                    yield native(item("AgentMessage", "answer", phase="final_answer", content=turn))
                    yield native(event("task_complete"))

        def portions():
            lines = list(map(line, records()))
            pending = b""
            n = 0
            while lines:
                count = rng.randint(1, 4)
                chunk = pending + b"".join(lines[:count])
                del lines[:count]
                cut = rng.randint(1, len(chunk)) if lines and rng.randrange(3) else len(chunk)
                append(path, chunk[:cut])
                pending = chunk[cut:]
                yield n
                n += 1

        for agent, path in self.paths.items():
            for seed in (11, 14, 22, 29, 71):
                with self.subTest(agent=agent, seed=seed):
                    rng = random.Random(seed)
                    path.write_bytes(line(meta() if agent == CODEX else human("first")))
                    check_portions(self, agent, portions())

    def test_live_cost_and_orphan(self):
        path = self.paths[CLAUDE]
        append(path, *(human(n, "s" * 320) for n in range(12000)))
        f = self.reader(CLAUDE)
        b = f.snapshot(5)
        append(path, dict(type="user", uuid="lost", message={"content": [
            {"type": "tool_result", "tool_use_id": "not-on-disk", "content": "done"}]}))
        with patch.object(f, "_record", wraps=f._record) as decode:
            self.assertEqual(f.poll().items, [])
            self.assertLess(decode.call_count, 16)
        self.assertEqual(f.dropped_results, 1)
        anchor = b.items[0]["id"]
        for _ in range(40):
            page = f.before(anchor, 100)
            anchor = page.items[0]["id"]
        with patch.object(f, "_record", wraps=f._record) as decode:
            append(path, human(12000))
            self.assertEqual(texts(f.poll()), ["12000"])
            self.assertLess(decode.call_count, 5)
        self.assertLess(len(f._timeline.details) + len(f._timeline.calls), 512)

    def test_visible_and_hidden_upserts(self):
        path = self.paths[CODEX]
        append(path, meta(), item("CommandExecution", "old", True, command="date"),
               *(msg(n) for n in range(10)))
        f = self.reader(CODEX)
        b = f.snapshot(3)
        append(path, item("CommandExecution", "old", command="date", output="Friday"), msg(10))
        d = f.poll()
        self.assertEqual(d.items, [dict(id="spring:a10", kind="assistant", turn="spring", text="10")])
        self.assertEqual(self.reader(CODEX).since(b.gen, b.cursor), d)
        first = f.before(b.items[0]["id"], 12)
        self.assertEqual(first.items[0]["state"], "ok")
        self.assertEqual(f.detail(first.items[0]["id"]).body, "Friday")
        self.assertEqual(texts(f.snapshot(3)), ["8", "9", "10"])
        append(path, item("CommandExecution", "other", True, command="date"), *(msg(n) for n in range(11, 20)))
        b = f.snapshot(3)
        prior = f.before(b.items[0]["id"], 8)
        append(path, item("CommandExecution", "other", command="date", output="Saturday"))
        updated, = f.poll().items
        self.assertEqual(updated["id"], prior.items[1]["id"])
        self.assertEqual(updated["state"], "ok")
        self.assertEqual(texts(f.snapshot(1)), ["19"])

    def test_authority_before_fallback(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"), msg(0, "canonical"),
               *(response("assistant", str(n)) for n in range(240)))
        f = self.reader(CODEX)
        b = f.snapshot(60)
        self.assertEqual(texts(b), ["canonical"])
        self.assertEqual(f.before(b.items[0]["id"], 10).items, [])
        self.assertEqual(f.snapshot(60), b)
        append(path, event("task_started", turn_id="later"), response("assistant", "legacy"))
        self.assertEqual(texts(f.poll()), ["legacy"])
        append(path, event("item_completed", turn_id="later",
                           item=dict(type="AgentMessage", id="next", content="latest")))
        reset = f.poll()
        self.assertTrue(reset.reset)
        self.assertEqual(texts(reset), ["canonical", "latest"])
        self.assertNotEqual(reset.gen, b.gen)

    def test_backlog_exceeds_wire_budget(self):
        path = self.paths[CLAUDE]
        append(path, human(0))
        f = self.reader(CLAUDE)
        b = f.snapshot(5)
        with path.open("ab") as out:
            for n in range(1, 501):
                out.write(line(human(n, "s" * 16000)))
        with patch.object(f, "_record", wraps=f._record) as decode:
            d = f.poll()
            self.assertLess(decode.call_count, 160)
        self.assertTrue(d.reset)
        self.assertEqual([i["id"] for i in d.items], [f"u{n}:0" for n in range(496, 501)])
        self.assertIsNone(self.reader(CLAUDE).since(b.gen, b.cursor))
        self.assertEqual(len(f.before(d.items[0]["id"], 5).items), 5)

    def test_new_leaf_and_middle_rewrite(self):
        path = self.paths[CODEX]
        prefix = line(meta()) + line(msg(0))
        append(path, prefix, msg(1))
        f = self.reader(CODEX)
        b = f.snapshot(60)
        leaf = path.with_name("rollout-0002-garden_second.jsonl")
        append(leaf, meta(history_base={"thread_id": "garden", "end_byte_offset": len(prefix)}),
               msg(2), msg(3, "a" * 3000), msg(4, "middle"), msg(5, "b" * 9000))
        reset = f.poll()
        self.assertTrue(reset and reset.reset)
        self.assertNotEqual(b.gen, reset.gen)
        self.assertEqual(texts(reset)[:2], ["0", "2"])
        stamp = leaf.stat()
        leaf.write_bytes(leaf.read_bytes().replace(b"middle", b"edited"))
        os.utime(leaf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000))
        again = f.poll()
        self.assertTrue(again and again.reset)
        self.assertEqual(texts(again)[-2], "edited")
        self.assertIsNone(self.reader(CODEX).since(reset.gen, reset.cursor))

    def test_incomplete_continuation_on_another_day(self):
        path = self.paths[CODEX]
        append(path, meta(), msg(1))
        other_day = path.parent.with_name("02")
        other_day.mkdir()
        f = self.reader(CODEX)
        b = f.snapshot(5)
        child = other_day / "rollout-0002-garden_next.jsonl"
        header = line(meta(history_base={"thread_id": "garden", "end_byte_offset": path.stat().st_size}))
        append(child, header[:-1])
        self.assertIsNone(f.poll())
        append(child, b"\n", msg(2))
        reset = f.poll()
        self.assertTrue(reset and reset.reset)
        self.assertEqual(texts(reset), ["1", "2"])
        self.assertIsNone(self.reader(CODEX).since(b.gen, b.cursor))

    def test_provisional_and_empty_codex_starts(self):
        path = self.paths[CODEX]
        append(path, meta(), item("FileChange", "a", True, changes={}),
               item("FileChange", "a", changes={"demo": {"type": "add", "content": "A"}}))
        f = self.reader(CODEX)
        self.assertEqual([i["id"] for i in f.snapshot(10).items], ["spring:a"])
        append(path, item("AgentMessage", "b", True, phase="commentary", content="draft"),
               msg("next"), item("AgentMessage", "b", phase="commentary", content="finished"))
        self.assertEqual(texts(f.poll()), ["finished", "next"])
        self.assertEqual([i["id"] for i in f.snapshot(10).items], ["spring:a", "spring:b", "spring:anext"])

    def test_early_call_abandoned(self):
        path = self.paths[CLAUDE]
        append(path, human(0), dict(type="call-started", toolUseId="abort", name="Bash", input={"command":"date"}))
        f = self.reader(CLAUDE)
        self.assertEqual(f.snapshot(20).items[-1]["state"], "running")
        append(path, human(1))
        reset = f.poll()
        self.assertTrue(reset.reset)
        self.assertEqual(texts(reset), ["0", "1"])

    def test_final_without_completion(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"), item("AgentMessage", "f", phase="final_answer", content="OK"))
        f = self.reader(CODEX)
        b = f.snapshot(60)
        self.assertEqual(b.turn, "working")
        with patch("time.time", return_value=time()+30):
            self.assertEqual(f.before(b.items[0]["id"], 5).items, [])
            d = f.poll()
            self.assertIsNotNone(d)
            self.assertEqual((d.items, d.turn, d.gen), ([], "idle", b.gen))
            self.assertIsNone(f.poll())
            self.assertEqual(self.reader(CODEX).snapshot(60).turn, "idle")
        append(path, event("task_started", turn_id="new"))
        self.assertEqual(f.poll().turn, "working")

    def test_dangling_command_and_background_job(self):
        for agent, path in self.paths.items():
            with self.subTest(agent=agent):
                if agent == CLAUDE:
                    append(path, human(0), start_call("job"),
                           dict(end_call("job"), toolUseResult=dict(backgroundTaskId="job")),
                           start_call("lost"), dict(type="system", subtype="api_error"))
                    finish = [dict(type="assistant", uuid="a", message=dict(content="ok", stop_reason="end_turn"))]
                    stop = [human(1), start_call("current"), human(2, interruptedMessageId="x")]
                else:
                    append(path, meta(), event("task_started"),
                           item("CommandExecution", "job", True, command="date", process_id="42"),
                           item("CommandExecution", "lost", True, command="date"), event("error"))
                    finish = [msg(1), event("task_complete")]
                    stop = [event("task_started", turn_id="summer"),
                            event("item_started", turn_id="summer", item=dict(
                                type="CommandExecution", id="current", command="date")),
                            event("turn_aborted", turn_id="summer")]
                f = self.reader(agent)
                old = f.snapshot(20)
                rows = {i["id"]: i for i in old.items}
                def states():
                    return [i["state"] for i in rows.values() if i["kind"] == "tool"]
                self.assertEqual(states(), ["running", "running"])
                for chunk, expected in [(finish, ["running", "failed"]), (stop, ["running", "failed", "cancelled"])]:
                    append(path, *chunk)
                    delta = f.poll()
                    self.assertEqual(self.reader(agent).since(old.gen, old.cursor), delta)
                    rows.update((i["id"], i) for i in delta.items)
                    self.assertEqual(states(), expected)
                    self.assertEqual(self.pages(self.reader(agent), 1), list(rows.values()))
                    old = delta

    def test_new_turn_end_keeps_older_page(self):
        for agent, path in self.paths.items():
            with self.subTest(agent=agent):
                append(path, human("start") if agent == CLAUDE else meta(),
                       *((human if agent == CLAUDE else msg)(n) for n in range(80)))
                f = self.reader(agent)
                first = f.snapshot(40).items[0]
                append(path, *(mixed(agent, 80 + i) for i in range(8)))
                f.poll()
                with patch.object(f, "_record", wraps=f._record) as decode:
                    self.assertEqual(len(f.before(first["id"], 2).items), 2)
                    self.assertLess(decode.call_count, 10)

    def test_interruption_only_settles_its_turn(self):
        for agent, path in self.paths.items():
            with self.subTest(agent=agent):
                if agent == CLAUDE:
                    append(path, human(0), dict(start_call("old"), turnId="spring"), human(1),
                           dict(start_call("new"), turnId="summer"))
                    stop = human(2, interruptedMessageId="x", turnId="summer")
                else:
                    append(path, meta(), item("CommandExecution", "old", True, command="date"),
                           event("task_started", turn_id="summer"), event("item_started", turn_id="summer",
                           item=dict(type="CommandExecution", id="new", command="date")))
                    stop = event("turn_aborted", turn_id="summer")
                f = self.reader(agent)
                old = f.snapshot(10)
                append(path, stop)
                delta = f.poll()
                self.assertNotIn(old.items[-3 if agent == CLAUDE else -2]["id"], [i["id"] for i in delta.items])
                self.assertEqual(self.reader(agent).since(old.gen, old.cursor), delta)
                fresh = self.reader(agent).snapshot(10)
                self.assertEqual([i["state"] for i in fresh.items if i["kind"] == "tool"], ["running", "cancelled"])

    def test_fallback_duplicates_across_page_boundary(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"))
        for n in range(90):
            append(path, response("assistant", str(n)),
                   {"type": "response_item", "payload": {"type": "function_call", "name": "wrapper",
                    "call_id": str(n), "arguments": "{}"}}, msg(n))
        self.assertEqual([i["text"] for i in self.pages(self.reader(CODEX), 7)], list(map(str, range(90))))

    def test_zstd(self):
        path = self.paths[CODEX].with_suffix(".jsonl.zst")
        with zstd.open(path, "wb") as output:
            output.write(line(meta()) + b"".join(line(msg(n, "z" * 4096 + str(n))) for n in range(55)))
        self.assertEqual([i["text"][4096:] for i in self.pages(self.reader(CODEX), 5)], list(map(str, range(55))))

    def test_legacy_and_injected(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"), response("developer", "PRIVATE"),
               response("user", "# AGENTS.md instructions for PRIVATE"),
               response("user", "<environment_context>PRIVATE</environment_context>"),
               response("user", "<subagent_notification>PRIVATE</subagent_notification>"),
               response("user", "<turn_aborted>PRIVATE</turn_aborted>"),
               response("user", "真问题"), response("assistant", "真回答"),
               {"type": "compacted", "payload": {"replacement_history": [response("user", "PRIVATE")]}},
               event("task_complete", last_agent_message="PRIVATE"))
        self.assertEqual(texts(self.reader(CODEX).snapshot(60)), ["真问题", "真回答"])

    def test_legacy_pages_without_local_turn_id(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"))
        for n in range(140):
            append(path, response("assistant", str(n)))
        self.assertEqual([i["text"] for i in self.pages(self.reader(CODEX), 7)], list(map(str, range(140))))

    def test_detail_limits_and_privacy(self):
        path = self.paths[CODEX]
        secret = "sk-" + "a" * 32
        output = f"token={secret} {self.home}/readme.txt /external/private/folder/only.txt\n" + "雪" * 100000
        output = f"<system-reminder>{secret}</system-reminder> file:///external/private/hidden.txt\n" + output
        append(path, meta(), item("CommandExecution", "exec", command=f"env PASSWORD={secret} --token {secret}",
                                  aggregated_output=output), msg(2, "雪" * 25000),
               item("FileChange", "file", changes={"demo.txt": {"type": "add", "content": "水" * 100000}}))
        f = self.reader(CODEX)
        b = f.snapshot(60)
        self.assertNotIn(secret, repr(b.items))
        self.assertEqual(b.items[0]["sub"], "env PASSWORD=[已隐藏] --token [已隐藏]")
        self.assertEqual(len(b.items[1]["text"].encode()), 65535)
        for name, diff in (("exec", False), ("file", True)):
            detail = f.detail("spring:" + name)
            self.assertEqual((detail.diff, detail.truncated), (diff, True))
            self.assertTrue(256 * 1024 - 3 < len(detail.body.encode()) <= 256 * 1024)
            self.assertNotIn(secret, detail.body)
            if not diff:
                self.assertTrue(detail.body.startswith(output.replace(secret, "[已隐藏]").split("雪")[0]))

    def test_message_clipped_flag(self):
        long = "风" * 21846
        for agent, path in self.paths.items():
            with self.subTest(agent=agent):
                if agent == CLAUDE:
                    append(path, human(1, "x"*65536), human(2, long),
                           dict(type="assistant", uuid="a", message=dict(content=long)))
                else:
                    append(path, meta(), item("UserMessage", "a", content="x"*65536),
                           item("UserMessage", "b", content=long), msg(1, long))
                rows = self.reader(agent).snapshot(10).items
                self.assertNotIn("clipped", rows[0])
                self.assertEqual([r.get("clipped") for r in rows[1:]], [True, True])
                self.assertEqual([len(r["text"].encode()) for r in rows[1:]], [65535, 65535])

    def test_text_preserved(self):
        cases = [
            'fetch("/api/users")',
            'const token = await getToken()',
            'cat /etc/hosts',
            'if (password == nil) { return }',
            '  printf "%s  %s"  "$a" "$b"  ',
            '\tlet api_key = "/api/v2/key";',
            'curl --token "demo" https://local:example@test.invalid/path',
            'Authorization: Bearer ordinary-test-value',
            'Authorization: Basic ordinary-test-value',
            'export SECRET=sample PASSWORD=sample',
            '{"access_token":"demo", "path":"/tmp/a  b", "password":null}',
            r'{"escaped":"\"/var/lib/app\"","url":"file:///etc/hosts"}',
            '-    const secret = config.secret;',
            '+    const password = read("/vault/item");',
            '--- /opt/tools/before.txt',
            '+++ /opt/tools/after.txt',
            '[read docs](/api/docs?token=example)  ',
            '***路径***  /opt/示例/文件名.md',
            f'cat "{self.home}/my  file.txt"',
            'sk-short ghp_short github_pat_short AKIAshort',
        ]
        path = self.paths[CODEX]
        append(path, meta())
        for n, value in enumerate(cases):
            append(path, item("UserMessage", f"u{n}", content=value), msg(n, value),
                   item("CommandExecution", f"c{n}", command=["sh", "-lc", value],
                        aggregated_output=value))
        diff = ('--- "/original path"\n+++ "/next path"\n'
                f'@@ -0,0 +1,{len(cases)} @@\n' + "".join("+" + v + "\n" for v in cases))
        append(path, item("FileChange", "diff", changes={
            "demo": {"type": "update", "unified_diff": diff}}))
        f = self.reader(CODEX)
        items = f.snapshot(100).items
        self.assertEqual(len(items), 3 * len(cases) + 1)
        for n, value in enumerate(cases):
            with self.subTest(line=n):
                user, assistant, run = items[3 * n:3 * n + 3]
                self.assertEqual(user["text"], value)
                self.assertEqual(assistant["text"], value)
                self.assertEqual(run["sub"], value)
                self.assertEqual(f.detail(run["id"]), Detail(value, False, False))
        self.assertEqual(f.detail(items[-1]["id"]), Detail(diff, True, False))

    def test_only_secret_values_masked(self):
        values = ["sk-proj-" + "x" * 30, "github_pat_" + "a_" * 20, "AKIA" + "Z" * 16,
                  "xoxb-1234-sample", "xoxp-1234-sample",
                  *("gh" + c + "_" + "z" * 32 for c in "pousr")]
        values.append("-----BEGIN RSA PRIVATE KEY-----\ninvented\n-----END RSA PRIVATE KEY-----")
        lines = [f'const token = "{value}"' for value in values]
        raw = "\n".join(lines)
        expected = "\n".join(['const token = "[已隐藏]"'] * len(lines))
        path = self.paths[CODEX]
        append(path, meta(), msg(1, raw), item("CommandExecution", "cmd",
               command="curl --token " + values[0], aggregated_output=raw),
               item("FileChange", "diff", changes={"sample": {"type": "add", "content": raw}}))
        f = self.reader(CODEX)
        assistant, run, edit = f.snapshot(10).items
        self.assertEqual(assistant["text"], expected)
        self.assertEqual(run["sub"], "curl --token [已隐藏]")
        self.assertEqual(f.detail(run["id"]).body, expected)
        self.assertEqual(f.detail(edit["id"]).body,
                         f"--- /dev/null\n+++ b/sample\n@@ -0,0 +1,{len(raw.splitlines())} @@\n"
                         + "".join("+" + v + "\n" for v in expected.splitlines()))

    def test_file_fields_and_verbatim_arguments(self):
        path = self.paths[CODEX]
        title = '  Read "/var/a  b"  or\nset password = nil?'
        answer = f'  token = "{self.home}/a  b"  '
        plan = title + "\n" + answer
        append(path, meta(), item("McpToolCall", "q", tool="request_user_input",
               arguments={"questions": [{"id": "q", "question": title, "options": [answer]}]},
               result={"answers": {"q": {"answers": [answer]}}}),
               item("Plan", "plan", plan=plan))
        paths = [(f"{self.home}/src/file  name", "~/src/file  name", "file  name"),
                 ("/etc/hosts", "/etc/hosts", "hosts")]
        for n, (raw, _, _) in enumerate(paths):
            append(path, item("McpToolCall", f"read{n}", tool="Read", arguments={"file_path": raw}),
                   item("FileChange", f"edit{n}", changes={raw: {"type": "add", "content": answer}}))
        f = self.reader(CODEX)
        question, plan_item, *tools = f.snapshot(10).items
        self.assertEqual(question["questions"], [
            {"title": title, "options": [answer], "answer": answer, "multi": False}])
        self.assertEqual(plan_item["text"], plan)
        for n, (raw, shown, label) in enumerate(paths):
            read, edit = tools[2 * n:2 * n + 2]
            self.assertEqual(read["sub"], shown)
            self.assertEqual(read["label"], "读取 " + label)
            self.assertEqual(edit["label"], label)
            self.assertEqual(edit["files"][0]["path"], shown)
            self.assertEqual(f.detail(edit["id"]).body,
                             f"--- /dev/null\n+++ {raw}\n@@ -0,0 +1,1 @@\n+{answer}\n")

    def test_short_labels(self):
        commands = ["/opt/demo/python3 calc.py", f"{self.home}/bin/python3 calc.py",
                    '"~/demo tools/python3" calc.py', "./bin/python3 calc.py"]
        append(self.paths[CODEX], meta(), *(item("CommandExecution", str(i), command=cmd)
                                           for i, cmd in enumerate(commands)))
        runs = self.reader(CODEX).snapshot(10).items
        self.assertEqual([r["label"] for r in runs], ["运行 python3"] * len(commands))
        self.assertEqual([r["sub"] for r in runs], commands)
        path = f"{self.home}/code/calc.py"
        append(self.paths[CLAUDE], human(1),
               dict(type="assistant", uuid="a", message={"content": [
                   {"type": "tool_use", "id": "read", "name": "Read", "input": {"file_path": path}},
                   {"type": "tool_use", "id": "edit", "name": "Write", "input": {"file_path": path}}]}),
               dict(type="user", uuid="r", message={"content": [
                   {"type": "tool_result", "tool_use_id": "edit"}]},
                    toolUseResult={"type": "create", "filePath": path, "content": "print(2)"}))
        _, read, edit = self.reader(CLAUDE).snapshot(10).items
        self.assertEqual((read["label"], read["sub"]), ("读取 calc.py", "~/code/calc.py"))
        self.assertEqual((edit["label"], edit["files"][0]["path"]), ("calc.py", "~/code/calc.py"))

    def test_declined_tools(self):
        path = self.paths[CLAUDE]
        rows = (FIXTURES / "claude-declined.jsonl").read_bytes().splitlines(keepends=True)
        append(path, rows[0])
        f = self.reader(CLAUDE)
        active, = f.snapshot(10).items
        self.assertEqual(active["state"], "running")
        append(path, *rows[1:])
        delta = f.poll()
        self.assertFalse(delta.reset)
        self.assertEqual(delta.items[0]["id"], active["id"])
        self.assertEqual([(i["kind"], i["state"]) for i in delta.items], [
            ("tool", "cancelled"), ("edit", "cancelled"), ("plan", "cancelled"),
            ("question", "cancelled"), ("tool", "failed")])
        self.assertEqual([i.get("label") for i in delta.items[:2]], ["运行 python3", "calc.py"])
        self.assertEqual(self.reader(CLAUDE).snapshot(10).items, delta.items)
        self.assertEqual(f.detail(delta.items[-1]["id"]).body, "User rejected the request")

    def test_structured_decisions(self):
        cases = [({"toolDenialKind": "user-rejected"}, "cancelled"),
                 ({"toolDenialByPerson": True}, "cancelled"),
                 ({"permissionDecision": {"decision": "reject", "source": "user"}}, "cancelled"),
                 ({"permissionDecision": {"decision": "deny", "source": "config"}}, "failed"),
                 ({"toolDenialBeforeRun": True}, "failed"), ({}, "failed")]
        for i, (fields, _) in enumerate(cases):
            append(self.paths[CLAUDE], dict(type="assistant", sessionId="garden", uuid=f"a{i}", message={"content": [
                {"type": "tool_use", "name": "Bash", "id": str(i), "input": {"command": "check"}}]}),
                dict(type="user", uuid=f"r{i}", message={"content": [
                    {"type": "tool_result", "tool_use_id": str(i), "is_error": True,
                     "content": "User rejected the request"}]}, **fields))
        items = self.reader(CLAUDE).snapshot(10).items
        self.assertEqual([i["state"] for i in items], [expected for _, expected in cases])
        append(self.paths[CODEX], meta(),
               item("CommandExecution", "run", command="check", status="rejected"),
               item("FileChange", "edit", status="declined", changes={"calc.py": {"type": "add"}}),
               item("McpToolCall", "question", tool="request_user_input", status="cancelled",
                    result={"isError": True}),
               item("CommandExecution", "failed", command="check", status="completed", exit_code=3))
        self.assertEqual([i["state"] for i in self.reader(CODEX).snapshot(10).items],
                         ["cancelled", "cancelled", "cancelled", "failed"])

    def test_controls_and_injection_are_role_specific(self):
        tag = "<system-reminder>example</system-reminder>"
        text = f"See {tag} here"
        command = '  echo\t"a  b"\r\n  echo /etc/hosts\n' + "花" * 200
        path = self.paths[CLAUDE]
        append(path, human(1, text), human(2, tag),
               dict(type="assistant", uuid="a", message={"content": [
                   {"type": "text", "text": "\x1b[32m" + text + "\x1b[0m"},
                   {"type": "tool_use", "name": "Bash", "id": "run", "input": {"command": command}}]}),
               dict(type="user", uuid="r", message={"content": [
                   {"type": "tool_result", "tool_use_id": "run"}]}, toolUseResult={"stdout": text + "\x07"}))
        f = self.reader(CLAUDE)
        user, assistant, run = f.snapshot(10).items
        self.assertEqual(user["text"], "See  here")
        self.assertEqual(assistant["text"], text)
        self.assertEqual(run["sub"], command.replace("\r\n", " ").replace("\n", " ")[:200])
        self.assertEqual(f.detail(run["id"]).body, text)
        append(self.paths[CODEX], meta(), response("user", text), response("assistant", text),
               event("task_started", turn_id="later"),
               event("item_completed", turn_id="later", item={"type": "UserMessage", "id": "u", "content": text}),
               event("item_completed", turn_id="later", item={"type": "AgentMessage", "id": "a", "content": text}),
               event("item_completed", turn_id="later", item={"type": "FileChange", "id": "edit",
                     "changes": {"demo": {"type": "add", "content": tag}}}))
        f = self.reader(CODEX)
        *messages, edit = f.snapshot(10).items
        self.assertEqual([m["text"] for m in messages], ["See  here", text] * 2)
        self.assertIn("+" + tag + "\n", f.detail(edit["id"]).body)

    def test_codex_native_workers(self):
        path = self.paths[CODEX]
        wrapper = dict(type="response_item", payload=dict(type="function_call", call_id="dispatch",
                       namespace="collaboration", name="spawn_agent", arguments="hidden-brief"))
        done = activity("oak", "completed-one", "completed")
        append(path, meta(), event("task_started"), item("UserMessage", "u", content="检查树木"),
               wrapper, activity("oak", "dispatch", "started"),
               item("CollabAgentToolCall", "dispatch", prompt="hidden-brief"),
               dict(type="response_item", payload=dict(type="function_call_output",
                    call_id="dispatch", output="hidden-receipt")),
               activity("pine", "other", "started", agent_nickname="Piper"),
               done, delivery("oak", "hidden-progress", "MESSAGE"),
               delivery("elm", "hidden-other"))
        f = self.reader(CODEX)
        first = f.snapshot(10)
        user, oak, pine, finished = first.items
        self.assertEqual(oak["worker"], dict(id="child-oak", name="oak", event="started"))
        self.assertEqual(pine["worker"], dict(id="child-pine", name="Piper", event="started"))
        self.assertEqual(finished["worker"], dict(oak["worker"], event="finished"))
        self.assertNotIn("text", finished)
        # The parent can receive a final message well after the activity.
        # Update the original completion even on a cold reconnect.
        append(path, activity("pine", "completed-two", "completed", agent_nickname="Piper"),
               delivery("pine", "松树正常。"), delivery("oak", "\x1b[32m有两棵。\x1b[0m"),
               done, delivery("oak", "hidden-duplicate"))
        delta = f.poll()
        self.assertFalse(delta.reset)
        self.assertEqual(self.reader(CODEX).since(first.gen, first.cursor).items, delta.items)
        oak_done, pine_done = delta.items
        self.assertEqual(oak_done, dict(finished, text="有两棵。", more=True))
        self.assertEqual(pine_done["worker"], dict(pine["worker"], event="finished"))
        self.assertEqual(pine_done["text"], "松树正常。")
        append(path, activity("oak", "follow", "interacted", prompt="hidden-follow"),
               activity("oak", "completed-three", "completed"),
               delivery("oak", json.dumps(dict(summary="已复核。", prompt="hidden-prompt"))),
               activity("oak", "close", "interrupted"), activity("pine", "end", "interrupted"),
               event("task_complete"))
        follow, again = f.poll().items
        self.assertEqual(follow["worker"], dict(oak["worker"], event="message"))
        self.assertEqual(again["worker"], finished["worker"])
        self.assertNotEqual(again["id"], finished["id"])
        self.assertEqual(again["text"], "已复核。")
        expected = [user, oak, pine, oak_done, pine_done, follow, again]
        self.assertNotIn("hidden", str(expected))
        self.assertEqual(self.pages(self.reader(CODEX), 1), expected)
        for row in (oak_done, pine_done, again):
            self.assertEqual(f.detail(row["id"]), Detail(row["text"], False, False))
        self.assertEqual(f.dropped_results, 0)

    def test_codex_native_delayed_report_outside_page(self):
        path = self.paths[CODEX]
        append(path, meta(), activity("elm", "answer", "completed"),
               *(msg(i, "x"*16000) for i in range(80)))
        f = self.reader(CODEX)
        batch = f.snapshot(80)
        append(path, delivery("elm", "Late reply"))
        self.assertEqual(f.poll().items, [])
        previous, = f.before(batch.items[0]["id"], 1).items
        self.assertEqual(f.detail(previous["id"]).body, "Late reply")
        self.assertEqual(previous["text"], "Late reply")
        self.assertEqual(f.dropped_results, 0)

    def test_codex_worker_wrappers_without_turn_context(self):
        path = self.paths[CODEX]
        for name, receipt in (
                ("spawn_agent", activity("elm", "dispatch", "started")),
                ("exec", codex_mcp("start", "start", {}, plugin_report()))):
            wrapper = dict(type="response_item", payload=dict(type="function_call",
                           call_id="wrapper", name=name, arguments="{}"))
            path.write_bytes(line(meta()) + line(wrapper))
            f = self.reader(CODEX)
            self.assertEqual(f.snapshot(5).items[0]["kind"], "tool")  # legacy
            append(path, receipt)
            delta = f.poll()
            self.assertTrue(delta.reset)
            self.assertEqual([i["kind"] for i in delta.items], ["worker"])
            self.assertEqual(self.pages(self.reader(CODEX), 1), delta.items)

    def test_codex_fugato(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"))
        keys = iter(range(100))

        def write(op, args, report):
            key = f"exec-{next(keys)}"
            wrapper = dict(type="response_item", payload=dict(type="function_call", call_id=key,
                           name="exec", arguments="hidden-wrapper"))
            append(path, wrapper, codex_mcp(key, op, args, {}, started=True),
                   codex_mcp(key, op, args, report))

        check_worker_stream(self, lambda: self.reader(CODEX), write)

    def test_codex_fugato_cold_resume(self):
        path = self.paths[CODEX]
        done = plugin_report(status="completed", summary="first")
        append(path, meta(), codex_mcp("s", "start", dict(waitSec=5), done),
               *(msg(i, "x"*16000) for i in range(80)))
        b = self.reader(CODEX).snapshot(2)
        # The original completion is outside both the page and call lookup window.
        append(path, event("task_started", turn_id="summer"))
        repeated = codex_mcp("again", "status", {}, dict(done, summary="late"))
        repeated["payload"]["turn_id"] = "summer"
        append(path, repeated)
        self.assertEqual(self.reader(CODEX).since(b.gen, b.cursor).items, [])
        f = self.reader(CODEX)
        rows = self.pages(f, 3)
        self.assertEqual(len(rows), 82)
        self.assertEqual(rows[1]["text"], "first")
        self.assertEqual(f.detail(rows[1]["id"]).body, "first")

    def test_codex_fugato_guards(self):
        path = self.paths[CODEX]
        report = plugin_report(status="completed", summary="hidden")
        append(path, meta(),
               codex_mcp("a", "start", {}, report, pluginId="other@garden"),
               codex_mcp("b", "start", {}, report, server="other"),
               codex_mcp("c", "start", {}, report, pluginId="codex-fugato-extra@garden"),
               codex_mcp("d", "start", {}, dict(report, jobId="../hidden")),
               codex_mcp("e", "start", {}, dict(report, turnCount=True)),
               codex_mcp("f", "start", {}, dict(report, worker=["hidden"])),
               codex_mcp("g", "wait", {}, dict(report, summary="X"*300000)),
               codex_mcp("h", "review", {}, report, result={"isError": True}),
               codex_mcp("i", "not_a_tool", {}, report),
               codex_mcp("j", "wait", {}, dict(report, status="needs_answer", pendingQuestion={})))
        f = self.reader(CODEX)
        items = f.snapshot(100).items
        self.assertEqual([i["tool"] for i in items], ["other"]*10)
        self.assertNotIn("hidden", str(items))
        self.assertEqual(f.bad_records, 0)

    def test_worker_events(self):
        path = self.paths[CLAUDE]
        rows = (FIXTURES / "claude-workers.jsonl").read_bytes().splitlines(keepends=True)
        append(path, *rows[:5])
        f = self.reader(CLAUDE)

        def worker(ident, agent, name, event, **fields):
            return dict(id=ident, kind="worker", label=name,
                        worker=dict(id=agent, name=name, event=event), **fields)

        expected = [
            dict(id="person:0", kind="user", text="检查三个模块"),
            worker("dispatch:0", "worker1", "Iris", "started", sub="核对颜色", state="ok"),
            worker("dispatch:1", "worker2", "Reed", "started", sub="核对间距", state="ok"),
            worker("dispatch:2", "worker3", "检查文案", "started", sub="检查文案", state="ok"),
            worker("worker-f47196a00ec3fec82de9705725841552", "worker1", "Iris", "message",
                   text="包括深色模式吗？"),
            worker("follow:0", "worker1", "Iris", "message", sub="也检查深色模式", state="ok"),
            worker("worker-0126076264673ba58ee42bdc8a316b71", "worker1", "Iris", "finished",
                   state="ok", text="深色模式通过。\n共检查 8 项。", more=True),
            worker("worker-a34eefa687f7d8ad3dcb3aad19c68616", "worker2", "Reed", "finished",
                   state="failed", text="缺少测试字体。", more=True),
            worker("native:0", "worker3", "检查文案", "finished", state="ok",
                   text="**文案**准确，保留 &amp; 转义。", more=True),
            dict(id="cmd:0", kind="tool", label="运行 lint", sub="lint labels",
                 tool="run", state="failed", more=True),
        ]
        start = f.snapshot(60)
        self.assertEqual(start.items, expected[:4])
        append(path, *rows[5:9])
        self.assertEqual(f.poll().items, expected[4:7])
        append(path, rows[9])  # duplicate job completion with a different notification UUID
        self.assertEqual(f.poll().items, [])
        append(path, *rows[10:14])
        self.assertEqual(f.poll().items, [*expected[7:9], dict(expected[-1], state="running")])
        append(path, *rows[14:])
        self.assertEqual(f.poll().items, expected[-1:])
        self.assertEqual(f.since(start.gen, start.cursor).items, expected[4:])
        self.assertEqual(f.snapshot(60).items, expected)
        for finished in expected[6:9]:
            self.assertEqual(f.detail(finished["id"]), Detail(finished["text"], False, False))
        self.assertEqual(f.detail("cmd:0"), Detail("started", False, False))
        self.assertEqual(self.pages(self.reader(CLAUDE), 2), expected)
        self.assertEqual(f.bad_records, 0)

    def test_calls_of_one_message_that_start_later(self):
        path = self.paths[CLAUDE]

        def started(key):
            return dict(type="call-started", name="Bash", toolUseId=key, input={"command": "date"})

        rows = [dict(human(1), parentUuid=None), started("left"), dict(start_call("left"), parentUuid="u1"),
                dict(start_call("right"), parentUuid="cleft"), dict(end_call("left"), parentUuid="cleft"), started("right"),
                dict(type="attachment", uuid="hook", parentUuid="rleft"), dict(end_call("right"), parentUuid="cright"),
                dict(human(2), parentUuid="rright")]
        append(path, *rows[:4])
        f = self.reader(CLAUDE)
        states = lambda batch: [(i["id"], i["state"]) for i in batch.items if i["kind"] == "tool"]
        first, second = (i["id"] for i in f.snapshot(20).items if i["kind"] == "tool")
        append(path, *rows[4:6])
        self.assertEqual(states(f.poll()), [(first, "ok"), (second, "running")])
        running = f.snapshot(20)
        self.assertEqual(states(running), [(first, "ok"), (second, "running")])
        append(path, *rows[6:])
        self.assertEqual(states(f.poll()), [(second, "ok")])
        whole = f.snapshot(20)
        self.assertEqual(states(whole), [(first, "ok"), (second, "ok")])
        self.assertEqual(self.pages(self.reader(CLAUDE), 1), whole.items)
        # A result for a call which this reader has not shown leaves no second row.
        late = self.reader(CLAUDE)
        late.snapshot(1)
        append(path, dict(end_call("right"), uuid="again", parentUuid="u2"))
        self.assertEqual((late.poll().items, late.dropped_results), ([], 0))
        self.assertEqual(states(late.snapshot(20)), [(first, "ok"), (second, "ok")])

    def test_parallel_calls_across_large_result(self):
        for agent, path in self.paths.items():
            for size in (60000, 2**20 + 1):
                with self.subTest(agent=agent, size=size):
                    if agent == CLAUDE:
                        first = [human(0), start_call("a"), start_call("b")]
                        result = end_call("a")
                        result["message"]["content"][0]["content"] = "x"*size
                        last = [dict(type="call-started", name="Bash", toolUseId="b", input=dict(command="date")),
                                end_call("b")]
                    else:
                        first = [meta(), item("CommandExecution", "a", True, command="date"),
                                 item("CommandExecution", "b", True, command="date")]
                        result = item("CommandExecution", "a", command="date", output="x"*size)
                        last = [item("CommandExecution", "b", command="date", output="Friday")]
                    path.write_bytes(b"".join(map(line, first)))
                    f = self.reader(agent)
                    before = f.snapshot(10)
                    append(path, result)
                    middle = f.poll()
                    append(path, *last)
                    delta = f.poll()
                    self.assertEqual(self.reader(agent).since(middle.gen, middle.cursor), delta)
                    rows = {i["id"]: i for b in (before, middle, delta) for i in b.items}
                    self.assertEqual([i["state"] for i in rows.values() if i["kind"] == "tool"], ["ok","ok"])
                    self.assertEqual(self.reader(agent).snapshot(10).items, list(rows.values()))
                    self.assertEqual(self.pages(self.reader(agent), 1), list(rows.values()))

    def test_delayed_dispatch_uses_the_full_call(self):
        path = self.paths[CLAUDE]
        calls = [start_call(k)["message"]["content"][0] for k in ("left", "right")]
        calls[1]["input"]["description"] = "second command"
        result = end_call("left")
        result["message"]["content"][0]["content"] = "x" * (2**20 + 1)
        append(path, human(0), dict(type="assistant", uuid="both", message=dict(content=calls)),
               dict(type="assistant", uuid="note", message=dict(content="progress")), result)
        visible, hidden = self.reader(CLAUDE), self.reader(CLAUDE)
        before, tail = visible.snapshot(20), hidden.snapshot(1)
        append(path, dict(type="call-started", name="Bash", toolUseId="right", input=dict(command="date")),
               end_call("right"))
        delta = visible.poll()
        self.assertEqual(delta.items, [dict(before.items[2], state="ok", more=True)])
        self.assertEqual(hidden.poll().items, [])
        self.assertEqual(self.reader(CLAUDE).since(tail.gen, tail.cursor).items, [])
        self.assertEqual(hidden.before("note:0", 1).items, delta.items)

    def test_first_start_waits_on_the_previous_page(self):
        path = self.paths[CLAUDE]
        append(path, dict(type="call-started", sessionId="garden", name="Bash", toolUseId="b",
                          input=dict(command="date")),
               dict(type="assistant", uuid="note", message=dict(content="working")))
        f = self.reader(CLAUDE)
        old = f.snapshot(1)
        append(path, start_call("b"), end_call("b"))
        self.assertEqual(f.poll().items, [])
        self.assertEqual(self.reader(CLAUDE).since(old.gen, old.cursor).items, [])
        self.assertEqual(f.before("note:0", 1).items, self.reader(CLAUDE).snapshot(2).items[:1])

    def test_what_was_queued_while_claude_worked(self):
        path = self.paths[CLAUDE]

        def queued(n, prompt, parent, mode="prompt", origin="human", **fields):
            return dict(type="attachment", uuid=f"q{n}", parentUuid=parent, sessionId="garden",
                        timestamp=f"2026-12-28T01:00:0{n}Z",
                        attachment=dict(type="queued_command", prompt=prompt, commandMode=mode,
                                        origin={"kind": origin}, **fields))

        done = ("<task-notification><task-id>shell</task-id><tool-use-id>build</tool-use-id>"
                "<status>completed</status><summary>Background command \"Build\" completed (exit code 0)</summary>"
                "</task-notification>")
        sage = ("<task-notification><task-id>a9</task-id><status>completed</status><summary>Agent \"Sage\" finished"
                "</summary><result>Done</result></task-notification>")
        append(path, dict(human(1, "开始"), parentUuid=None), dict(start_call("build"), parentUuid="u1"),
               dict(end_call("build"), parentUuid="cbuild", toolUseResult={"backgroundTaskId": "shell"}))
        f = self.reader(CLAUDE)
        start = f.snapshot(20)
        self.assertEqual([i.get("state") for i in start.items], [None, "running"])
        append(path, queued(1, "顺便看看深色模式", "rbuild", humanTurn=True),
               dict(type="call-started", name="Bash", toolUseId="next", input={"command": "date"}),
               queued(2, [{"type": "text", "text": "[Image #1] 这里"}, {"type": "image", "source": {}}], "q1"),
               queued(3, done, "q2", "task-notification", "task-notification"),
               queued(4, sage, "q3", "task-notification", "task-notification"),
               queued(5, "PRIVATE", "q4", origin="peer", isMeta=True), queued(6, "PRIVATE", "q5", origin="peer"),
               queued(7, "PRIVATE", "q6", "bash"), queued(8, "<system-reminder>PRIVATE</system-reminder>", "q7"),
               dict(type="attachment", uuid="q9", parentUuid="q8", attachment={"type": "file", "prompt": "PRIVATE"}))
        batch = f.poll()
        self.assertEqual((batch.gen, batch.turn), (start.gen, "working"))
        rows = {i["id"]: i for i in batch.items}
        self.assertEqual(rows["q1:0"], dict(id="q1:0", kind="user", text="顺便看看深色模式", at=1798419601000))
        self.assertEqual(rows["q2:0"]["text"], "[Image #1] 这里")
        self.assertEqual(rows["cbuild:0"]["state"], "ok")
        self.assertEqual(rows["q4:0"]["worker"], dict(id="a9", name="Sage", event="finished"))
        # A message inside the turn does not abandon the call that has just begun.
        self.assertEqual([i["state"] for i in batch.items if i["kind"] == "tool"], ["ok", "running"])
        whole = f.snapshot(20)
        self.assertEqual([i["id"] for i in whole.items], [i["id"] for i in start.items] + [
            i["id"] for i in batch.items if i["id"] != "cbuild:0"])
        self.assertNotIn("PRIVATE", str(whole.items))
        self.assertEqual(self.pages(self.reader(CLAUDE), 2), whole.items)
        self.assertEqual(f.detail("q4:0"), Detail("Done", False, False))
        self.assertEqual((f.bad_records, f.dropped_results), (0, 0))

    def test_worker_metadata_and_long_result(self):
        path = self.paths[CLAUDE]
        append(path, dict(type="assistant", uuid="launch", sessionId="garden", message={"content": [
            {"type": "tool_use", "id": "start", "name": "Agent",
             "input": {"description": "审阅说明", "prompt": "PRIVATE"}}]}))
        f = self.reader(CLAUDE)
        pending, = f.snapshot(10).items
        self.assertEqual(pending["label"], "审阅说明")
        directory = path.with_suffix("") / "subagents"
        directory.mkdir(parents=True)
        append(directory / "agent-sage-id.meta.json", dict(agentType="review", toolUseId="start",
                                                          name="Sage", description="审阅说明"))
        append(path, dict(type="user", uuid="result", message={"content": [
            {"type": "tool_result", "tool_use_id": "start"}]}, toolUseResult={"agentId": "sage-id"}))
        update, = f.poll().items
        self.assertEqual((update["id"], update["label"]), (pending["id"], "Sage"))
        body = "长" * 4100 + "\n完整结果。"
        append(path, dict(type="assistant", uuid="msg", message={"content": [
                   {"type": "tool_use", "id": "follow", "name": "SendMessage",
                    "input": {"to": "Sage", "message": "检查用例\nPRIVATE"}}]}),
               human(2, "<task-notification><task-id>sage-id</task-id><status>stopped</status>"
                     f"<result>{body}</result></task-notification>", origin={"kind": "task-notification"}),
               human(3, "PRIVATE", origin={"kind": "hook"}), human(4, "PRIVATE", rowSource="hook"))
        launch, sent, finished = f.snapshot(60).items
        self.assertEqual([i["worker"] for i in (launch, sent, finished)], [
            {"id": "sage-id", "name": "Sage", "event": event} for event in ("started", "message", "finished")])
        self.assertEqual(launch["sub"], "审阅说明")
        self.assertEqual(sent["sub"], "检查用例")
        self.assertEqual(finished["state"], "cancelled")
        self.assertEqual(finished["text"], body[:4000])
        self.assertEqual(f.detail(finished["id"]), Detail(body, False, False))
        self.assertIsNone(f.title())

    def test_native_structured_results(self):
        path = self.paths[CLAUDE]
        directory = path.with_suffix("") / "subagents"
        directory.mkdir(parents=True)
        append(directory / "agent-leaf.meta.json", dict(toolUseId="call", name="Leaf"))
        append(path, human(0), dict(type="assistant", uuid="launch", message=dict(content=[
            dict(type="tool_use", id="call", name="Agent", input=dict(description="核对清单"))])),
            dict(type="user", uuid="receipt", message=dict(content=[dict(type="tool_result", tool_use_id="call")]),
                 toolUseResult=dict(agentId="leaf", agentName="Leaf")))
        f = self.reader(CLAUDE)
        f.snapshot(10)
        def notice(status, summary, result):
            return ("<task-notification><task-id>leaf</task-id><tool-use-id>call</tool-use-id>"
                    f"<status>{status}</status><summary>{summary}</summary>"
                    f"<result>{json.dumps(result)}</result></task-notification>")
        summary = 'Agent "核对清单" completed'
        append(path, human(1, notice("completed", summary, {"findings": ["hidden"]}),
                           origin=dict(kind="task-notification")),
               dict(type="attachment", uuid="queued", attachment=dict(type="queued_command",
                    commandMode="task-notification", prompt=notice("stopped", "", [{"value": "hidden"}]))),
               human(2, notice("failed", summary, {"status": "ok", "summary": "hidden"}),
                     origin=dict(kind="task-notification")),
               human(3, notice("completed", '{"data":"hidden"}', {}),
                     origin=dict(kind="task-notification")))
        rows = f.poll().items
        self.assertEqual([(r["state"], r["text"]) for r in rows],
                         [("ok", summary), ("cancelled", "结果里没有文字"), ("failed", summary),
                          ("ok", "结果里没有文字")])
        for row in rows:
            self.assertEqual(row["worker"], dict(id="leaf", name="Leaf", event="finished"))
            self.assertEqual(f.detail(row["id"]).body, row["text"])
        self.assertEqual(self.reader(CLAUDE).snapshot(10).items[-4:], rows)

    def test_paging_across_delayed_worker_launch(self):
        path = self.paths[CLAUDE]
        args = dict(description="检查清单", prompt="PRIVATE")
        append(path, human(0), dict(type="call-started", name="Agent", toolUseId="call", input=args))
        append(path, *(human(n) for n in range(1, 9)))
        append(path, dict(type="assistant", uuid="launch", message={"content": [
            {"type": "tool_use", "id": "call", "name": "Agent", "input": args}]}),
            dict(type="user", uuid="receipt", message={"content": [
                {"type": "tool_result", "tool_use_id": "call"}]},
                toolUseResult={"agentId": "a9", "agentName": "Birch"}),
            human("done", "<task-notification><task-id>a9</task-id><status>completed</status>"
                  "<result>Done</result></task-notification>", origin={"kind": "task-notification"}))
        append(path, *(human(n) for n in range(9, 22)))
        f = self.reader(CLAUDE)
        tail = f.snapshot(15)
        start, end = tail.items[:2]
        self.assertEqual(start["worker"], dict(id="a9", name="Birch", event="started"))
        self.assertEqual(end["worker"], dict(id="a9", name="Birch", event="finished"))
        self.assertEqual(texts(f.before(start["id"], 15)), list(map(str, range(9))))
        self.assertEqual(f.snapshot(15).items, tail.items)
        self.assertEqual(f.detail(end["id"]), Detail("Done", False, False))

    def test_claude_titles(self):
        path = self.paths[CLAUDE]
        append(path, human(0, "hidden", origin={"kind": "system"}),
               human(1, "summary", isCompactSummary=True), human(2, "<system-reminder>hidden</system-reminder>"),
               {"type": "ai-title", "sessionId": "elsewhere", "aiTitle": "unrelated"})
        f = self.reader(CLAUDE)
        self.assertIsNone(f.title())
        append(path, human(3, '  First  /api/request   \nsecond line', origin={"kind": "human"}), human(4))
        self.assertEqual(f.title(), "First  /api/request")
        self.assertEqual(texts(f.poll()), ['  First  /api/request   \nsecond line', "4"])
        append(path, {"type": "ai-title", "sessionId": "garden", "aiTitle": "  First suggestion\nignored"})
        f.poll()
        self.assertEqual(f.title(), "First suggestion")
        append(path, {"type": "ai-title", "aiTitle": "New suggestion"})
        self.assertEqual(f.title(), "New suggestion")
        append(path, {"type": "custom-title", "customTitle": "  \x1b[32mMy  title\x1b[0m  "},
               {"type": "ai-title", "aiTitle": "Unwanted suggestion"})
        self.assertEqual(f.title(), "My  title")
        rename = line({"type": "custom-title", "customTitle": "风" * 105})
        append(path, rename[:-1])
        f.poll()
        self.assertEqual(f.title(), "My  title")
        append(path, b"\n", human(5))
        self.assertEqual(f.title(), "风" * 96)
        self.assertEqual(texts(f.poll()), ["5"])
        self.assertEqual(self.reader(CLAUDE).title(), "风" * 96)

    def test_native_plan_and_questions(self):
        path = self.paths[CODEX]
        append(path, meta(), event("task_started"))
        f = self.reader(CODEX)
        old = f.snapshot(10)
        questions = [dict(title="Where?", options=["A", "B"]), dict(title="Why?", options=None)]
        append(path, item("Plan", "p", text="First step"),
               item("AgentMessage", "q", content=[], questions=questions),
               item("AgentMessage", "both", content="Choose", questions=questions))
        delta = f.poll()
        self.assertEqual(delta.items[0]["text"], "First step")
        self.assertEqual([i["kind"] for i in delta.items], ["plan", "question", "assistant", "question"])
        self.assertEqual(delta.items[2]["text"], "Choose")
        for i in (1, 3):
            self.assertEqual(delta.items[i]["questions"], [dict(questions[0], multi=False),
                             dict(title="Why?", options=[], multi=False)])
        self.assertEqual(self.reader(CODEX).since(old.gen, old.cursor), delta)
        self.assertEqual(self.pages(self.reader(CODEX), 1), delta.items)

    def test_codex_reply_to_a_question(self):
        from feed.codex import _text
        given = json.dumps([{"answer": "归档旧数据", "question": "先做哪一件？", "questionItemId": "[]"},
                            {"answer": "由我来决定", "question": "谁来决定？"}], ensure_ascii=False)
        text = "<send_user_message_question_reply>\n" + given + "\n</send_user_message_question_reply>"
        for content in (text, [{"type": "input_text", "text": text}]):
            self.assertEqual(_text(content, "user"), "归档旧数据\n由我来决定")
        self.assertEqual(_text(text, "assistant"), text)
        broken = text.replace("}]", "}")
        self.assertEqual(_text(broken, "user"), broken)

    def test_codex_titles(self):
        path = self.paths[CODEX]
        index = self.roots.codex[0] / "session_index.jsonl"
        append(path, meta(), event("task_started"), response("user", "<environment_context>hidden</environment_context>"),
               response("developer", "hidden"))
        f = self.reader(CODEX)
        self.assertIsNone(f.title())
        append(path, response("user", "Legacy prompt"))
        self.assertEqual(f.title(), "Legacy prompt")
        append(path, item("UserMessage", "u", content=[{"type": "text", "text": "  First prompt \nmore"}]),
               item("UserMessage", "v", content="Later"))
        f.poll()
        self.assertEqual(f.title(), "First prompt")
        def entry(name, day, sid="garden"):
            return dict(id=sid, thread_name=name, updated_at=f"2026-01-{day:02}T00:00:00Z")
        append(index, entry("  /api/v1  ", 3), entry("older", 1), entry("unrelated", 6, "garden-two"))
        self.assertEqual(f.title(), "/api/v1")
        append(index, entry("renamed\nignored", 4))
        self.assertIsNone(f.poll())
        self.assertEqual(f.title(), "renamed")
        stamp = index.stat()
        index.write_bytes(index.read_bytes().replace(b"renamed", b"changed"))
        os.utime(index, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000))
        self.assertEqual(f.title(), "changed")
        append(index, entry("token = sk-" + "a" * 32 + " /etc/hosts", 5))
        self.assertEqual(f.title(), "token = [已隐藏] /etc/hosts")
        append(index, entry("空" * 105, 6))
        self.assertEqual(f.title(), "空" * 96)
        index.rename(index.with_suffix(".saved"))
        self.assertEqual(f.title(), "First prompt")

    def test_legacy_title(self):
        append(self.paths[CODEX], meta(), response("user", "# AGENTS.md instructions for hidden"),
               response("user", "  First <system-reminder>hidden</system-reminder>line\nmore"),
               event("task_complete"), event("task_started", turn_id="next"),
               item("UserMessage", "later", content="Later"))
        self.assertEqual(self.reader(CODEX).title(), "First line")

    def test_large_title_index(self):
        append(self.paths[CODEX], meta(), msg(0))
        index = self.roots.codex[0] / "session_index.jsonl"
        padding = line(dict(id="other", thread_name="x" * 4096, updated_at="2026-01-01T00:00:00Z"))
        with index.open("wb") as out:
            out.write(line(dict(id="garden", thread_name="From index", updated_at="2026-01-01T00:00:00Z")))
            for _ in range(12800):
                out.write(padding)
        self.assertGreaterEqual(index.stat().st_size, 50 * 1024 * 1024)
        t = perf_counter()
        f = self.reader(CODEX)
        f.snapshot(60)
        start = perf_counter()
        self.assertEqual(f.title(), "From index")
        elapsed = perf_counter()
        self.assertLess(elapsed - t, 0.1)
        t = perf_counter()
        self.assertIsNone(f.poll())
        again = perf_counter()
        self.assertEqual(f.title(), "From index")
        done = perf_counter()
        self.assertLess(done - t, 0.005)
        print(f"codex index {index.stat().st_size / 1024**2:.1f} MiB  first title {(elapsed-start)*1000:.3f} ms  "
              f"repeated title {(done-again)*1000:.3f} ms")

    def test_bounded_tail(self):
        for agent, make in ((CLAUDE, human), (CODEX, msg)):
            path = self.paths[agent]
            with path.open("wb") as out:
                if agent == CODEX:
                    out.write(line(meta()))
                    out.write(line(item("UserMessage", "u", content="First prompt\nmore")))
                else:
                    out.write(line(human("first", "First prompt")))
                    out.write(line({"type": "ai-title", "sessionId": "garden", "aiTitle": "Early title"}))
                for n in range(12800):
                    out.write(line(make(n, "a" * 4096 + str(n))))
            self.assertGreaterEqual(path.stat().st_size, 50 * 1024 * 1024)
            with patch("feed._files.os.pread", wraps=os.pread) as read:
                self.reader(agent).snapshot(60)
                self.assertLess(read.call_count, 256)
                self.assertLessEqual(max(c.args[1] for c in read.call_args_list), 1024**2)
            t = perf_counter()
            f = self.reader(agent)
            batch = f.snapshot(60)
            start = perf_counter()
            title = f.title()
            elapsed = perf_counter()
            first = (elapsed - start) * 1000
            snap = (elapsed - t) * 1000
            t = perf_counter()
            update = f.poll()
            start = perf_counter()
            repeated = f.title()
            elapsed = perf_counter()
            repeat = (elapsed - start) * 1000
            poll = (elapsed - t) * 1000
            print(f"{agent} {path.stat().st_size / 1024**2:.1f} MiB  snapshot(60)+title {snap:.2f} ms  "
                  f"poll()+title {poll:.3f} ms  first title {first:.3f} ms  repeated title {repeat:.3f} ms")
            self.assertEqual(title, "Early title" if agent == CLAUDE else "First prompt")
            self.assertEqual(repeated, title)
            self.assertIsNone(update)
            self.assertTrue(batch.has_more)
            self.assertEqual([i["text"][4096:] for i in batch.items], list(map(str, range(12740, 12800))))
            self.assertLess(f._log.end - f._timeline.oldest[1], 1024 * 1024)
            self.assertLess(snap, 100)
            self.assertLess(poll, 5)
            append(path, make(12800))
            with patch.object(f._log, "read", wraps=f._log.read) as read:
                self.assertEqual(texts(f.poll()), ["12800"])
                # Two boundary checks, four verification blocks and the append.
                self.assertLessEqual(read.call_count, 9)


def varint(n):
    out = bytearray()
    while n >= 128:
        out.append(128 | (n & 127))
        n >>= 7
    return bytes(out) + bytes([n])


def pb(*fields):
    """Encode invented varint and length-delimited fields in wire order."""
    out = bytearray()
    for key, value in fields:
        if isinstance(value, int):
            out.extend(varint(key << 3) + varint(value))
        else:
            if isinstance(value, str):
                value = value.encode()
            out.extend(varint((key << 3) + 2) + varint(len(value)) + value)
    return bytes(out)


def agy_call(key, name, **args):
    return pb((1, key), (2, name), (3, json.dumps(args)), (7, b"hidden-signature"))


def agy_result(kind, value, output="hidden-result"):
    typed = pb((1, "type.googleapis.com/exa.cortex.core.tools." + kind), (2, value))
    return pb((2, pb((1, output), (6, typed))))


def anti_receipt(op, args, r):
    if not r:
        return "hidden"
    worker = f"**{r['worker']}**"
    job = f"`{r['jobId']}`"
    if op == "cancel":
        return f"Worker {worker} ({job}) is `cancelled` (turn/interrupt confirmed)."
    if op == "answer":
        return (f"Delivered answer for `{args['questionId']}` to {worker} ({job}). "
                "Worker resumed in the same turn.")
    if op == "steer":
        return f"Steered {worker} ({job}, turn `hidden-turn`) mid-turn."
    text = (f"{worker} ({job}) · status: `{r['status']}` · {r['backend'].title()} · elapsed: 1.0s\n"
            f"threadId: `hidden-thread` (turn {r['turnCount']})\n\n")
    if q := r.get("pendingQuestion"):
        text += (f"### Pending Question (`{q['id']}`)\n{q['question']}\n\n"
                 "Context: hidden-context\nOptions:\n- hidden-option\n\n")
    if r["status"] == "failed":
        text += "### Error\nhidden-runtime-error\n\n"
    if "summary" in r:
        text += "### Worker Report (Model Statement)\n" + r["summary"] + "\n\n"
    return text + "### Observed Evidence (Captured by Runtime)\n- hidden-path\n\n**Next:** hidden"


def anti_call(key, op, args, text, server="anti-fugato_codex", receipt=None, tool=None):
    name = op if op.startswith("forum_") else "codex_" + op
    call = agy_call(key, "call_mcp_tool", ServerName=server, ToolName=name, Arguments=args)
    inner = pb((1, key), (2, tool or name), (3, json.dumps(args)))
    data = pb((1, receipt or server), (2, inner), (3, text))
    return call, agy_result("McpTool", data, text)


class AntigravityTests(unittest.TestCase):
    def setUp(self):
        self.home = scratch(self)
        self.roots = Roots([], [], [self.home / "cli", self.home / "app"], self.home)
        self.path = self.roots.agy[1] / "conversations/garden.db"
        self.writer = self.database(self.path)

    def database(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=0, autocommit=True)
        self.addCleanup(db.close)
        db.executescript("""
            pragma user_version=1;
            pragma journal_mode=memory;
            create table trajectory_meta(trajectory_id text primary key, cascade_id text);
            insert into trajectory_meta values('seed', 'garden');
            create table steps(idx integer primary key, step_type integer not null,
                status integer not null, metadata blob, step_payload blob, step_format integer not null);
        """)
        return db

    def reader(self, match=None):
        f = open_feed(AGY, match or ref(AGY), "", self.roots)
        self.addCleanup(f.close)
        return f

    def test_inline_pictures(self):
        def media(w):
            return pb((1, "image/gif"), (2, gif(w)))
        uri = pb((1, "image/gif"), (5, "never-open.gif"), (6, gif(8)))
        self.step(0, 14, pb((2, "look"), (9, uri), (9, media(1)), (9, media(2))))
        call = agy_call("m", "call_mcp_tool")
        self.step(1, 15, pb((7, call)))
        f = self.reader()
        first = f.snapshot(10)
        self.assertEqual(first.items[0]["pictures"], [dict(w=1, h=1), dict(w=2, h=1)])
        self.assertEqual(f.picture("0:user", 1), gif(2))
        self.step(2, 132, pb((2, pb((4, media(3)), (4, uri)))), call=call)
        tool, = f.poll().items
        self.assertEqual(tool["id"], first.items[1]["id"])
        self.assertEqual(tool["pictures"], [dict(w=3, h=1)])
        self.assertNotIn("more", tool)
        self.assertEqual(f.picture(tool["id"], 0), gif(3))
        self.step(2, 132, pb((2, pb((4, media(4)), (4, uri)))), call=call)
        with self.assertRaises(LookupError):
            f.picture(tool["id"], 0)
        self.assertTrue(f.poll().reset)
        self.step(3, 14, pb((5, pb((1, b64encode(gif(5))), (2, "image/gif")))))
        old, = f.poll().items
        self.assertEqual(f.picture(old["id"], 0), gif(5))

    def test_document_without_caption(self):
        self.step(0, 14, pb((9, pb((1, "text/plain"), (2, b"private document"))), (19, b"\xff")))
        self.step(1, 14, pb((9, pb((1, "text/plain"), (5, "ignored")))))
        self.step(2, 14, pb((9, pb((1, "image/gif"), (2, b"invalid image")))))
        f = self.reader()
        row, = f.snapshot(10).items
        self.assertEqual((row["id"], row["text"]), ("0:user", "[文件]"))
        self.assertNotIn("private", str(row))

    def test_anti_fugato(self):
        ids = iter(range(0, 100, 2))

        def write(op, args, report):
            idx = next(ids)
            call, data = anti_call(f"m{idx}", op, args, anti_receipt(op, args, report))
            self.step(idx, 15, pb((7, call)))
            self.step(idx+1, 132, data, call=call)

        check_worker_stream(self, self.reader, write)

    def test_anti_fugato_guards(self):
        text = anti_receipt("start", {}, plugin_report(status="completed", summary="hidden"))
        for idx, (value, options) in enumerate([
                (text, dict(server="other")), (text, dict(receipt="other")),
                (text, dict(tool="codex_wait")), ("hidden", {}),
                (text.replace("Worker Report (Model Statement)", "Unknown"), {}),
                (text.replace("Observed Evidence", "Missing boundary"), {}),
                (text + "x"*300000, {})]):
            call, data = anti_call(f"call{idx}", "start", {"prompt": "hidden"}, value, **options)
            self.step(idx, 132, data, call=call)
        call, _ = anti_call("invalid", "start", {}, text)
        self.step(7, 132, agy_result("McpTool", b"\xff", text), call=call)
        f = self.reader()
        items = f.snapshot(100).items
        self.assertEqual([i["tool"] for i in items], ["other"]*8)
        self.assertNotIn("hidden", str(items))
        self.assertEqual(f.bad_records, 0)

    def test_anti_fugato_queued_steer(self):
        call, data = anti_call("a", "start", {}, anti_receipt("start", {}, plugin_report()))
        self.step(1, 132, data, call=call)
        call, data = anti_call("b", "steer", dict(jobId="Iris", message="Check dates"),
                               "Steering queued for Iris. Check delivery in status.")
        self.step(2, 132, data, call=call)
        start, message = self.reader().snapshot(10).items
        self.assertEqual(message["worker"], dict(start["worker"], event="message"))
        self.assertEqual(message["sub"], "Check dates")

    def test_engine_latest_generation(self):
        self.assertFalse(latest_engine(AGY, ref(AGY), self.roots))
        self.writer.execute("create table gen_metadata(idx integer primary key, data blob)")
        for idx, level in enumerate(("Low", "High")):
            data = pb((1, pb((21, f"Gemini Neon ({level})"))))
            self.writer.execute("insert into gen_metadata values(?,?)", (idx, data))
        self.assertEqual(latest_engine(AGY, ref(AGY), self.roots),
                         dict(model="gemini-4-neon", label="Gemini Neon", effort="high"))
        self.writer.execute("update trajectory_meta set cascade_id='other'")
        self.assertFalse(latest_engine(AGY, ref(AGY), self.roots))

    def step(self, idx, kind, data, status=3, call=None, at=1767225600, source=None,
             turn="spring", field=None):
        if source is None:
            source = 4 if kind == 14 else 2
        meta = pb((1, pb((1, at), (2, 1000000))), (3, source), (12, turn))
        if call is not None:
            meta += pb((4, call))
        field = field or {14: 19, 15: 20, 17: 24, 23: 30, 101: 114, 132: 140}.get(kind, 150)
        payload = pb((1, kind), (4, status), (5, meta), (field, data))
        self.writer.execute("""insert into steps values(?,?,?,?,?,0) on conflict(idx) do update set
            step_type=excluded.step_type, status=excluded.status, metadata=excluded.metadata,
            step_payload=excluded.step_payload""", (idx, kind, status, meta, payload))

    def test_exact_projection(self):
        self.step(0, 101, pb((1, "hidden-instruction")))
        self.step(1, 14, pb((2, "hidden-implicit")), source=3)
        self.step(2, 14, pb((2, "hidden-system")), source=5)
        self.step(3, 14, pb((2, "<system-reminder>hidden</system-reminder>")))
        self.step(4, 14, pb((3, pb((1, "颜色"))), (3, pb((2, "hidden-scope"))),
                            (3, pb((1, "？"))), (4, "hidden-state")))
        self.step(5, 14, pb((2, "路径 /etc/hosts"), (3, pb((1, "hidden-fallback")))))
        path = str(self.home / "plants/seeds.py")
        read = agy_call("r", "read_file", Path=path)
        run = agy_call("c", "run_command", CommandLine="pytest\n-x", toolSummary="检查花园")
        self.step(6, 15, pb((1, "hidden-original"), (8, "**种子**"), (3, "hidden-thinking"),
                            (16, "hidden-raw"), (7, read), (7, run)))
        self.step(7, 132, agy_result("RunCommand", pb((1, 2)), "failed /api/users"), call=run)
        self.step(8, 132, agy_result("ReadFile", pb((1, "hidden-content"))), call=read)
        edit = agy_call("e", "edit_file", Path=path)
        lines = b"".join(pb((3, pb((1, line), (2, code))))
                         for code, line in [(3, "soil"), (2, "red"), (1, "gold"), (1, "")])
        diff = pb((1, 7), (2, 9), (3, lines))
        self.step(9, 132, agy_result("FileEdit", pb((1, 3), (2, path), (3, diff),
                                                    (4, pb((1, 2), (2, 1))))), call=edit)
        new = agy_call("n", "write_file", Path="notes")
        one = pb((3, pb((3, pb((1, "A"), (2, 1))))))
        self.step(10, 132, agy_result("FileEdit", pb((1, 1), (2, "notes"), (3, one))), call=new)
        ask = agy_call("q", "ask_question", questions=[dict(question="颜色？", options=["蓝", "金"])])
        blue = pb((1, "b"), (2, "蓝"))
        gold = pb((1, "g"), (2, "金"))
        q1 = pb((1, "颜色？"), (2, blue), (2, gold), (3, 1), (4, "g"), (4, "b"))
        q2 = pb((1, "其他？"), (2, blue), (5, "绿"))
        self.step(11, 132, agy_result("AskQuestion", pb((1, q1), (1, q2))), call=ask)
        plan = agy_call("p", "update_steps", steps=[dict(title="浇水", status="in_progress"), dict(title="收种子", status="pending")])
        self.step(12, 132, pb((2, pb((1, "OK")))), call=plan)
        self.step(13, 15, pb((3, "hidden")), status=12)
        self.step(14, 17, pb((3, pb((3, "hidden-error")))))
        self.step(15, 23, pb((5, "hidden-summary"), (10, "  新花园\nignored")))
        self.step(16, 15, pb((1, "已完成。")))
        self.step(17, 900, pb((1, "hidden-unknown")))
        expected = [
            dict(id="4:user", kind="user", text="颜色？"),
            dict(id="5:user", kind="user", text="路径 /etc/hosts"),
            dict(id="6:assistant", kind="assistant", text="**种子**"),
            dict(id="call:spring:r", kind="tool", tool="read", label="读取 seeds.py",
                 sub="~/plants/seeds.py", state="ok"),
            dict(id="call:spring:c", kind="tool", tool="run", label="检查花园", sub="pytest -x",
                 state="failed", more=True),
            dict(id="call:spring:e", kind="edit", tool="edit", state="ok", label="seeds.py", more=True,
                 files=[{"path": "~/plants/seeds.py", "op": "update", "add": 2, "del": 1}]),
            dict(id="call:spring:n", kind="edit", tool="edit", state="ok", label="notes", more=True,
                 files=[{"path": "notes", "op": "create", "add": 1, "del": 0}]),
            dict(id="call:spring:q", kind="question", state="ok", questions=[
                dict(title="颜色？", options=["蓝", "金"], multi=True, answer="金、蓝"),
                dict(title="其他？", options=["蓝"], multi=False, answer="绿")]),
            dict(id="12:steps", kind="plan", state="ok", text="- [ ] **浇水**\n- [ ] 收种子",
                 steps=[dict(title="浇水", state="running"), dict(title="收种子", state="pending")]),
            dict(id="13:notice", kind="notice", notice="interrupted", text="已中断"),
            dict(id="14:notice", kind="notice", notice="error", text="执行出错，请在终端里查看"),
            dict(id="15:notice", kind="notice", notice="compacted", text="上下文已压缩"),
            dict(id="16:assistant", kind="assistant", text="已完成。"),
        ]
        for item in expected:
            item.update(at=1767225600001, turn="spring")
        f = self.reader()
        b = f.snapshot(60)
        self.assertEqual(b.items, expected)
        self.assertEqual((f.title(), f.unknown_steps, b.turn, b.has_more), ("新花园", 1, "idle", False))
        self.assertEqual(FeedTests.pages(self, f, 2), expected)
        self.assertEqual(f.detail("call:spring:r"), Detail("", False, False))
        self.assertEqual(f.detail("call:spring:c"), Detail("failed /api/users", False, False))
        self.assertEqual(f.detail("call:spring:e"), Detail(
            f"--- {path}\n+++ {path}\n@@ -8,2 +8,3 @@\n soil\n-red\n+gold\n+\n", True, False))
        self.assertEqual(f.detail("call:spring:n"),
                         Detail("--- /dev/null\n+++ b/notes\n@@ -0,0 +1,1 @@\n+A\n", True, False))
        self.assertEqual(f.since(b.gen, b.cursor).items, [])
        self.assertIsNone(f.poll())

    def test_live_mutation_and_resume(self):
        self.writer.execute("pragma journal_mode=wal")
        now = int(time())
        f = self.reader()
        empty = f.snapshot(4)
        self.assertIsNone(f.title())
        self.step(0, 14, pb((2, "  First\nsecond")), at=now)
        self.step(1, 15, pb((1, "draft")), status=8, at=now)
        self.assertEqual(f.title(), "First")
        b = f.poll()
        self.assertEqual((b.gen, b.turn, texts(b)), (empty.gen, "working", ["  First\nsecond", "draft"]))
        call = agy_call("cmd", "run_command", CommandLine="/bin/date")
        self.step(1, 15, pb((1, "ready"), (7, call)), at=now)
        self.step(2, 132, b"", status=2, at=now, call=call)
        d = f.poll()
        self.assertEqual(d.items[0], dict(b.items[1], text="ready"))
        self.assertEqual((len(d.items), d.items[1]["state"], d.turn), (2, "running", "working"))
        self.assertEqual(self.reader().since(b.gen, b.cursor), d)
        self.assertIsNone(f.poll())
        self.step(2, 132, agy_result("RunCommand", pb((6, "/bin/date")), "Friday"), call=call, at=now)
        completed = f.poll()
        self.assertEqual(completed.items, [dict(d.items[1], state="ok", more=True)])
        self.assertEqual(completed.turn, "idle")
        self.assertEqual(self.reader().since(d.gen, d.cursor), completed)
        self.assertEqual(f.detail(d.items[1]["id"]), Detail("Friday", False, False))
        self.assertIsNone(f.since(b.gen, "not-a-cursor"))
        self.assertIsNone(f.since("wrong", b.cursor))
        self.assertLess(len(completed.cursor), 512)
        self.step(3, 23, pb((10, "花" * 100)))
        self.assertEqual(f.title(), "花" * 96)
        self.assertEqual(f.poll().items[0]["notice"], "compacted")

    def test_stale_and_cancelled(self):
        now = int(time())
        self.step(0, 15, pb((1, "old")), status=8, at=now-86400)
        f = self.reader()
        self.assertEqual(f.snapshot(60).turn, "idle")
        self.step(1, 15, pb((1, "new")), status=8, at=now)
        self.assertEqual(f.poll().turn, "working")
        with patch("feed.agy.time.time", return_value=now+3600):
            self.assertEqual(f.poll().turn, "idle")
            self.assertIsNone(f.poll())
        self.step(2, 132, b"", status=6, call=agy_call("x", "run_command", CommandLine="false"))
        self.step(3, 132, agy_result("AskQuestion", pb((1, pb((1, "skipped?"), (6, 1))))),
                  call=agy_call("y", "ask_question"))
        self.step(4, 132, b"", status=7, call=agy_call("z", "run_command", CommandLine="x"))
        b = f.poll()
        self.assertEqual([i["state"] for i in b.items], ["cancelled", "cancelled", "failed"])
        self.assertEqual(b.turn, "idle")

    def test_reset(self):
        for i in range(75):
            self.step(i, 15, pb((1, f"s{i}")))
        f = self.reader()
        for change in ("old-content", "missing-row", "replacement"):
            with self.subTest(change=change):
                b = f.snapshot(4)
                if change == "old-content":
                    self.step(0, 15, pb((1, "t0")))
                elif change == "missing-row":
                    self.writer.execute("update steps set idx=75 where idx=73")
                else:
                    self.writer.close()
                    self.path.rename(self.path.with_suffix(".saved"))
                    self.writer = self.database(self.path)
                    self.step(0, 14, pb((2, "new")))
                self.assertIsNone(f.since(b.gen, b.cursor))
                self.assertIsNone(self.reader().since(b.gen, b.cursor))
                reset = f.poll()
                self.assertTrue(reset.reset)
                self.assertNotEqual(reset.gen, b.gen)
                self.assertLessEqual(len(reset.items), 4)
        self.assertEqual(texts(reset), ["new"])

    def test_busy_large_feed(self):
        self.writer.execute("begin")
        for i in range(20000):
            self.step(i, 15, pb((1, f"row {i}"), (3, "x"*900)))
        self.writer.execute("commit")
        f = self.reader()
        rows = f._rows
        commits = []

        def during_read():
            for row in rows():
                if row[0] == 128 and not commits:
                    self.writer.execute("begin exclusive")
                    self.step(19999, 15, pb((1, "committed")))
                    self.writer.execute("commit")
                    commits.append(True)
                yield row

        with patch.object(f, "_read", wraps=f._read) as blobs:
            with patch.object(f, "_rows", during_read):
                old = f.snapshot(40)
            self.assertEqual(texts(old)[-1], "committed")
            self.assertEqual(blobs.call_count, 0)
            for i in range(20000, 20004):
                self.step(i, 15, pb((1, f"row {i}")))
                delta = f.poll()
                self.assertEqual(texts(delta), [f"row {i}"])
                self.assertEqual(delta.gen, old.gen)
            self.assertEqual(blobs.call_count, 0)
        self.step(0, 15, pb((1, "new 0"), (3, "x"*900)))
        self.assertTrue(f.poll().reset)
        self.assertNotEqual(f.gen, old.gen)

    def test_page_after_title(self):
        for i in range(4):
            self.step(i, 15, pb((1, str(i))))
        f = self.reader()
        snap = f.snapshot(2)
        self.step(4, 15, pb((1, "pending")))
        f.title()
        page = f.before(snap.items[0]["id"], 2)
        self.assertEqual(texts(page), ["0", "1"])
        self.assertEqual(texts(self.reader().since(page.gen, page.cursor)), ["pending"])

    def test_continuous_commits(self):
        self.writer.execute("pragma journal_mode=wal")
        for i in range(512):
            self.step(i, 15, pb((1, str(i))))
        f = self.reader()
        snap = f.snapshot(40)
        rows = f._rows
        latest = 511

        def during_read():
            nonlocal latest
            for row in rows():
                if row[0] == 128:
                    latest += 1
                    self.step(latest, 15, pb((1, str(latest))))
                    self.assertEqual(self.writer.execute("pragma wal_checkpoint(truncate)").fetchone()[0], 0)
                yield row

        with patch.object(f, "_rows", during_read):
            for i in range(6):
                latest += 1
                self.step(latest, 15, pb((1, str(latest))))
                delta = f.poll()
                self.assertIsNotNone(delta)
                self.assertEqual((delta.gen, texts(delta)[-1]), (snap.gen, str(latest)))
                self.assertFalse(f._db.in_transaction)
            self.assertEqual(latest, 511 + 2*6)
            self.step(0, 15, pb((1, "x")))
            self.assertTrue(f.poll().reset)
        self.assertIsNone(self.reader().since(snap.gen, snap.cursor))

    def test_atomic_history_and_tail(self):
        self.writer.execute("pragma journal_mode=wal")
        for i in range(256):
            self.step(i, 15, pb((1, str(i))))
        f = self.reader()
        old = f.snapshot(40)
        self.step(255, 15, pb((1, "pre")))
        rows = f._rows
        changed = False

        def during_read():
            nonlocal changed
            for row in rows():
                if row[0] == 128 and not changed:
                    changed = True
                    self.writer.execute("begin")
                    for idx in (231, 255):
                        self.step(idx, 15, pb((1, "new")))
                    self.writer.execute("commit")
                yield row

        with patch.object(f, "_rows", during_read):
            batch = f.poll()
        self.assertTrue(changed)
        self.assertTrue(batch.reset)
        self.assertNotEqual(batch.gen, old.gen)
        self.assertEqual([texts(batch)[-25], texts(batch)[-1]], ["new", "new"])
        self.assertFalse(f._db.in_transaction)

    def test_burst_beyond_tail(self):
        for i in range(256):
            self.step(i, 15, pb((1, str(i))))
        f = self.reader()
        rows = f._rows
        added = False

        def during_read():
            nonlocal added
            for row in rows():
                if row[0] == 128 and not added:
                    added = True
                    self.writer.execute("begin")
                    for i in range(256, 400):
                        self.step(i, 15, pb((1, str(i))))
                    self.writer.execute("commit")
                yield row

        with patch.object(f, "_rows", during_read):
            snap = f.snapshot(40)
        self.assertEqual(texts(snap)[-1], "399")
        self.assertIsNone(f.poll())

    def test_cascade_between_batches(self):
        for i in range(256):
            self.step(i, 15, pb((1, str(i))))
        f = self.reader()
        rows = f._rows
        switches = []

        def during_read():
            for row in rows():
                if row[0] in (127, 128) and len(switches) < 2:
                    switches.append(row[0])
                    sid, text = ("other", "foreign") if row[0] == 127 else ("garden", "231")
                    self.writer.execute("begin")
                    self.writer.execute("update trajectory_meta set cascade_id=?", (sid,))
                    self.step(231, 15, pb((1, text)))
                    self.writer.execute("commit")
                yield row

        with patch.object(f, "_rows", during_read):
            snap = f.snapshot(40)
        self.assertEqual(switches, [127, 128])
        self.assertEqual(texts(snap)[-25], "231")

    def test_title_from_same_snapshot(self):
        from readers import Reader
        self.step(0, 14, pb((2, "before")))
        p = dict(pane_id="p", project="", agent_session=ref(AGY), kind=AGY, unsupported=False)
        reader = Reader(p, None)
        reader.handle = f = self.reader()
        snapshot = f.snapshot

        def after_read(limit):
            batch = snapshot(limit)
            self.step(0, 14, pb((2, "after")))
            return batch

        with patch.object(f, "snapshot", after_read):
            batch, _, title, _, _ = reader.read(p, dict(limit=10))
        self.assertEqual(title, texts(batch)[0])
        self.assertEqual(texts(f.poll()), ["after"])

    def test_tail_blob_snapshot(self):
        self.writer.execute("pragma journal_mode=wal")
        self.step(0, 15, pb((1, "old")))
        self.step(1, 15, pb((1, "old"), (3, "b"*30000)))
        f = self.reader()
        rows = f._rows
        changed = False

        def during_read():
            nonlocal changed
            for row in rows():
                self.assertFalse(f._db.in_transaction)
                if row[0] == 0 and not changed:
                    changed = True
                    self.writer.execute("begin")
                    self.step(0, 15, pb((1, "new")))
                    self.step(1, 15, pb((1, "new"), (3, "b"*30000)))
                    self.writer.execute("commit")
                yield row

        with patch.object(f, "_rows", during_read):
            snap = f.snapshot(40)
        self.assertTrue(changed)
        self.assertIn(texts(snap), (["old", "old"], ["new", "new"]))
        if texts(snap)[0] == "old":
            self.assertEqual(texts(f.poll()), ["new", "new"])

    def test_page_wire_floor(self):
        from readers import Reader
        call = agy_call("older", "run_command", CommandLine="date")
        self.step(0, 132, b"", status=2, call=call)
        for i in range(1, 11):
            self.step(i, 15, pb((1, "x"*64000 if i < 10 else "newest")))
        p = dict(pane_id="p", project="", agent_session=ref(AGY), kind=AGY, unsupported=False)
        reader = Reader(p, None)
        reader.handle = f = self.reader()
        snap = f.snapshot(1)
        page = reader.page(snap.items[0]["id"], 60)
        self.assertEqual((page.has_more, len(page.items)), (True, 8))
        self.step(0, 132, agy_result("RunCommand", b"", "Friday"), call=call)
        self.assertEqual(f.poll().items, [])
        self.assertEqual(self.reader().since(page.gen, page.cursor).items, [])
        self.assertEqual(f.before(page.items[0]["id"], 60).items[0]["state"], "ok")

    def test_resolution_and_locks(self):
        self.step(0, 14, pb((2, "test")))
        f = self.reader(ref(AGY, str(self.path), "path"))
        self.assertEqual(texts(f.snapshot(1)), ["test"])
        with self.assertRaises(sqlite3.OperationalError):
            f._db.execute("update steps set status=8")
        self.writer.execute("begin exclusive")
        self.step(1, 15, pb((1, "after lock")))
        self.assertIsNone(f.poll())
        self.assertEqual(f.title(), "test")
        with self.assertRaisesRegex(FeedUnavailable, "no_record"):
            self.reader()
        self.writer.execute("commit")
        self.assertEqual(texts(f.poll()), ["after lock"])
        for match in (ref(AGY, "../garden"), ref(CLAUDE), ref(AGY, str(self.home / "garden.db"), "path")):
            with self.assertRaisesRegex(FeedUnavailable, "no_record"):
                self.reader(match)
        self.writer.execute("update trajectory_meta set cascade_id='other'")
        with self.assertRaisesRegex(FeedUnavailable, "no_record"):
            f.poll()
        with self.assertRaisesRegex(FeedUnavailable, "no_record"):
            self.reader()
        self.writer.execute("update trajectory_meta set cascade_id='garden'")
        self.database(self.roots.agy[0] / "conversations/garden.db")
        with self.assertRaisesRegex(FeedUnavailable, "ambiguous"):
            self.reader()

    def test_denied_edit(self):
        for n, allow in enumerate((False, True, None)):
            call = agy_call(str(n), "edit_file", Path="demo.py")
            self.step(n, 132, b"", status=7, call=call)
            if allow is None:
                continue
            reply = pb((1, "seed"), (2, n), (21, pb((1, 1)) if allow else b""))
            interaction = pb((1, pb((21, b""))), (2, reply))
            payload, = self.writer.execute("select step_payload from steps where idx=?", (n,)).fetchone()
            self.writer.execute("update steps set step_payload=? where idx=?", (payload + pb((147, interaction)), n))
        self.assertEqual([i["state"] for i in self.reader().snapshot(10).items],
                         ["cancelled", "failed", "failed"])

    def test_update_below_window(self):
        call = agy_call("old", "run_command", CommandLine="date")
        self.step(0, 132, b"", status=2, call=call)
        self.step(1, 15, pb((1, "newest")))
        f = self.reader()
        b = f.snapshot(1)
        self.step(0, 132, agy_result("RunCommand", b"", "Friday"), call=call)
        self.assertEqual(f.poll().items, [])
        self.assertEqual(self.reader().since(b.gen, b.cursor).items, [])
        page = f.before(b.items[0]["id"], 1)
        self.assertEqual(page.items[0]["state"], "ok")
        self.assertIsNone(f.poll())

    def test_resume_without_undelivered_page(self):
        call = agy_call("old", "run_command", CommandLine="date")
        self.step(0, 132, b"", status=2, call=call)
        self.step(1, 15, pb((1, "newest")))
        f = self.reader()
        snap = f.snapshot(1)
        page = f.before(snap.items[0]["id"], 1)
        self.assertEqual(page.items[0]["state"], "running")
        self.step(0, 132, agy_result("RunCommand", b"", "Friday"), call=call)
        self.assertEqual(f.since(snap.gen, snap.cursor).items, [])
        self.assertIsNone(f.poll())
        self.assertEqual(f.before(snap.items[0]["id"], 1).items[0]["state"], "ok")
        self.step(0, 132, agy_result("RunCommand", b"", "Saturday"), call=call)
        self.assertEqual(f.poll().items[0]["id"], page.items[0]["id"])

    def test_schema_and_corruption(self):
        self.step(0, 14, pb((2, "ok")))
        f = self.reader()
        f.snapshot(3)
        for malformed in [b"\x12\x80", b"\x12\x04abc", b"\x10\x01", b"\xff" * 11, pb((35, "new")),
                          b"\x12\x01\xff", b"\x00", b"\x13", pb((2, "a"), (2, "b"))]:
            self.step(1, 14, malformed)
            f.poll()
            self.assertEqual([i["id"] for i in f.snapshot(9).items], ["0:user", "1:unreadable"], malformed)
        self.step(1, 14, pb((1, "unknown")), field=21)
        f.poll()
        self.assertEqual([i["id"] for i in f.snapshot(9).items], ["0:user", "1:unreadable"])
        # A tool that cannot be read is no gap in what was said.
        self.step(1, 132, agy_result("RunCommandV2", pb((1, 1))), call=agy_call("k", "run_command"))
        f.poll()
        self.assertEqual([i["id"] for i in f.snapshot(9).items], ["0:user"])
        self.assertEqual(f.unknown_steps, 1)
        self.writer.execute("update steps set step_format=2")
        with self.assertRaisesRegex(FeedUnavailable, "unsupported"):
            self.reader().snapshot(5)
        self.writer.execute("pragma user_version=2")
        with self.assertRaisesRegex(FeedUnavailable, "unsupported"):
            self.reader()
        self.writer.execute("pragma user_version=1")
        self.writer.execute("alter table steps rename column step_payload to v2")
        with self.assertRaisesRegex(FeedUnavailable, "unsupported"):
            self.reader()

    def test_cleared_steps_and_an_empty_message(self):
        # An old conversation of the owner had 178 of them: status 5, the body gone.
        self.step(0, 14, pb((2, "First question")))
        self.step(1, 15, pb((8, "First answer")))
        for idx, kind in enumerate((101, 23, 132, 15, 14), 2):
            payload = pb((1, kind), (4, 5), (5, pb((3, 2), (12, "spring"))))
            self.writer.execute("insert into steps values(?,?,5,null,?,0)", (idx, kind, payload))
        self.step(7, 14, pb((19, "client-1")))
        self.step(8, 14, pb((2, "Second question")))
        self.step(9, 15, pb((8, "Second answer")))
        f = self.reader()
        self.assertEqual([i.get("text") for i in f.snapshot(60).items],
                         ["First question", "First answer", "Second question", "Second answer"])
        self.assertEqual(f.unknown_steps, 0)
        self.step(9, 14, pb((44, "something new")))
        f.poll()
        self.assertEqual(f.snapshot(60).items[-1]["id"], "9:unreadable")

    def test_one_unreadable_step_costs_only_itself(self):
        # Seen on 2026-12-31: an old conversation with one step of another make
        # was in the list, and opened it said that nothing can be read.
        self.step(0, 14, pb((2, "First question")))
        self.step(1, 15, pb((8, "First answer")))
        for idx in (2, 3, 4):
            self.step(idx, 15, pb((8, "lost")), source=5)
        self.step(5, 14, pb((2, "Second question")))
        self.writer.execute("insert into steps values(6,15,3,null,?,7)", (b"another format",))
        for idx in range(7, 60):
            self.step(idx, 15, pb((8, f"Answer {idx}")))
        f = self.reader()
        items = f.snapshot(100).items
        self.assertEqual([i["id"] for i in items[:6]],
                         ["0:user", "1:assistant", "2:unreadable", "5:user", "6:unreadable", "7:assistant"])
        self.assertEqual(items[-1]["text"], "Answer 59")
        self.assertNotIn("lost", str(items))
        self.assertEqual((items[2]["kind"], items[2]["state"]), ("tool", "ok"))
        self.assertEqual(f.unknown_steps, 4)
        self.assertIsNone(f.poll())
        # New answers keep coming, and a repaired step takes its place.
        self.step(60, 15, pb((8, "News")))
        self.assertEqual([i["text"] for i in f.poll().items], ["News"])
        self.step(2, 15, pb((8, "Found")))
        self.assertTrue(f.poll().reset)
        self.assertEqual([i["id"] for i in f.snapshot(100).items[:5]],
                         ["0:user", "1:assistant", "2:assistant", "3:unreadable", "5:user"])

    def test_shapes_and_call_identity(self):
        f = self.reader()
        self.step(0, 15, pb((1, "hidden")), source=5)
        with self.assertRaisesRegex(FeedUnavailable, "unsupported"):
            f.snapshot(60)
        self.step(0, 15, pb((7, agy_call("a", "run_command", CommandLine="\ud800"))))
        with self.assertRaisesRegex(FeedUnavailable, "unsupported"):
            f.snapshot(60)
        self.step(0, 15, pb((7, agy_call("a", "read_file", Path="notes"))))
        self.step(1, 132, agy_result("RunCommand", b"", "hidden"),
                  call=agy_call("a", "run_command", CommandLine="date"))
        # One id for two different calls. The result is not shown under the first.
        self.assertNotIn("hidden", str(f.snapshot(60).items))
        self.assertEqual(f.unknown_steps, 1)
        self.step(1, 132, agy_result("ReadFile", b""), call=agy_call("a", "read_file", Path="notes"))
        other = agy_call("a", "run_command", CommandLine="date")
        self.step(2, 132, agy_result("RunCommand", b"", "Friday"), turn="fall", call=other)
        self.step(3, 132, agy_result("McpTool", b"", "hidden"), call=agy_call("b", "extension"))
        b = f.snapshot(60)
        self.assertEqual([item["tool"] for item in b.items], ["read", "run", "other"])
        self.assertEqual(f.detail(b.items[1]["id"]), Detail("Friday", False, False))
        self.assertEqual(f.detail(b.items[2]["id"]), Detail("", False, False))

    def test_random_step_portions(self):
        def records():
            idx = 0
            for n, end in enumerate(rng.sample(["error", "stop", "done", "large"], 4)):
                turn = f"turn{n}"
                call = agy_call("cmd", "run_command", CommandLine="date")
                picture = pb((2, gif(n + 1)))
                yield (idx, 14, pb((2, turn), (9, picture))), dict(turn=turn)
                yield (idx + 1, 15, pb((1, "draft")), 8), dict(turn=turn)
                yield (idx + 1, 15, pb((1, turn), (7, call))), dict(turn=turn)
                yield (idx + 2, 132, b"", 2), dict(call=call, turn=turn)
                if end == "stop":
                    yield (idx + 3, 15, b"", 12), dict(turn=turn)
                else:
                    if end == "error":
                        yield (idx + 3, 17, b""), dict(turn=turn)
                    else:
                        size = 2**20 + 1 if end == "large" else rng.randrange(1, 200)
                        yield (idx + 2, 132, agy_result("RunCommand", b"", "x"*size)), dict(call=call, turn=turn)
                    yield (idx + 4, 15, pb((1, "done"))), dict(turn=turn)
                idx += 5

        def portions():
            steps = list(records())
            n = 0
            while steps:
                self.writer.execute("begin")
                for _ in range(rng.randint(1, min(3, len(steps)))):
                    args, kwargs = steps.pop(0)
                    self.step(*args, **kwargs)
                self.writer.execute("commit")
                yield n
                n += 1

        for seed in (11, 29, 71):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                self.writer.execute("delete from steps")
                check_portions(self, AGY, portions())

    def test_oversized_steps(self):
        import tracemalloc
        self.step(0, 14, pb((2, "start")))
        f = self.reader()
        old = f.snapshot(10)
        large = "x" * (9 * 1024**2)
        run = agy_call("r", "run_command", CommandLine="date")
        self.step(1, 15, pb((7, run)))
        self.step(2, 132, agy_result("RunCommand", b"", large), call=run)
        edit = agy_call("e", "write_file", Path="notes")
        diff = pb((3, pb((3, pb((1, large), (2, 1))))))
        self.step(3, 132, agy_result("FileEdit", pb((1, 1), (2, "notes"), (3, diff))), call=edit)
        self.step(4, 15, pb((1, "done")))
        tracemalloc.start()
        try:
            delta = f.poll()
            self.assertLess(tracemalloc.get_traced_memory()[1], 4 * 1024**2)
        finally:
            tracemalloc.stop()
        self.assertEqual([i["id"] for i in delta.items], ["call:spring:r", "call:spring:e", "4:assistant"])
        for row in delta.items[:2]:
            self.assertIn("过长", row["label"])
            self.assertEqual(row["state"], "ok")
        self.assertEqual(delta.items[-1]["text"], "done")
        self.assertEqual(self.reader().since(old.gen, old.cursor), delta)
        self.assertEqual(self.reader().snapshot(10).items, old.items + delta.items)
        self.assertEqual(f.detail("call:spring:r"), Detail("x" * (256 * 1024), False, True))
        self.step(5, 132, agy_result("ReadFile", b""),
                  call=agy_call("big", "read_file", Path="notes", toolSummary=large))
        self.step(6, 15, pb((1, "after")))
        skipped, last = f.poll().items
        self.assertIn("过长", skipped["label"])
        self.assertEqual(last["text"], "after")

    def test_dangling_command_after_error(self):
        call = agy_call("lost", "run_command", CommandLine="date")
        self.step(0, 15, pb((7, call)))
        self.step(1, 132, b"", status=1, call=call)
        self.step(2, 17, pb((3, pb((3, "hidden")))))
        f = self.reader()
        old = f.snapshot(10)
        self.assertEqual(old.items[0]["state"], "running")
        self.step(3, 15, pb((1, "done")))
        delta = f.poll()
        self.assertEqual(delta.items, [dict(old.items[0], state="failed"), self.reader().snapshot(1).items[0]])
        self.assertEqual(self.reader().since(old.gen, old.cursor), delta)
        self.step(4, 15, pb((7, call)), turn="summer")
        self.step(5, 15, pb((3, "hidden")), status=12, turn="summer")
        self.assertEqual(f.poll().items[0]["state"], "cancelled")
        states = [i["state"] for i in self.reader().snapshot(10).items if i["kind"] == "tool"]
        self.assertEqual(states, ["failed", "cancelled"])

    def test_command_that_executes_beside_the_answer(self):
        # WaitMsBeforeAsync puts it there by itself. Nothing in the call says so.
        call = agy_call("server", "run_command", CommandLine="serve", WaitMsBeforeAsync=500)
        self.step(0, 15, pb((7, call)))
        self.step(1, 132, b"", status=2, call=call)
        self.step(2, 15, pb((1, "started")))
        self.assertEqual(self.reader().snapshot(10).items[0]["state"], "running")
        self.step(1, 132, agy_result("RunCommand", b"", "bye"), call=call)
        self.assertEqual(self.reader().snapshot(10).items[0]["state"], "ok")

    def steps(self, idx, *states, status=3, turn="spring"):
        rows = [dict(title=f"Bed {n}", status=s) for n, s in enumerate(states, 1)]
        self.step(idx, 132, pb((2, pb((1, "OK")))) if status == 3 else b"", status=status, turn=turn,
                  call=agy_call(f"s{idx}", "update_steps", steps=rows))

    def test_step_list_is_one_row_that_changes(self):
        self.writer.execute("pragma journal_mode=wal")
        self.step(0, 14, pb((2, "plant")))
        self.step(1, 15, pb((1, "starting"), (7, agy_call("s2", "update_steps", steps=[dict(title="Bed 1", status="done")]))))
        self.steps(2, "in_progress", "pending", "skipped")
        self.step(3, 15, pb((1, "digging")))
        f = self.reader()
        old = f.snapshot(20)
        self.assertEqual([i["id"] for i in old.items], ["0:user", "1:assistant", "2:steps", "3:assistant"])
        self.assertEqual([(s["title"], s["state"]) for s in old.items[2]["steps"]],
                         [("Bed 1", "running"), ("Bed 2", "pending"), ("Bed 3", "skipped")])
        self.assertEqual(old.items[2]["text"], "- [ ] **Bed 1**\n- [ ] Bed 2\n- [x] Bed 3")
        # The next run goes on with the same list. The row keeps its place and its time.
        self.steps(4, "done", "in_progress", "skipped", turn="summer")
        delta = f.poll()
        self.assertEqual([i["id"] for i in delta.items], ["2:steps"])
        self.assertEqual([s["state"] for s in delta.items[0]["steps"]], ["done", "running", "skipped"])
        self.assertEqual({k: delta.items[0][k] for k in ("at", "turn")}, {k: old.items[2][k] for k in ("at", "turn")})
        self.assertEqual(self.reader().since(old.gen, old.cursor), delta)
        self.assertEqual(f.steps, delta.items[0]["steps"])
        # One that did not go through changes nothing. A new request has a list of its own.
        self.steps(5, "done", "done", "done", status=7)
        self.assertEqual(f.poll().items, [])
        self.step(6, 14, pb((2, "and water")))
        self.assertEqual((f.poll().items[0]["id"], f.steps), ("6:user", []))
        self.steps(7, "in_progress")
        self.assertEqual([i["id"] for i in f.poll().items], ["7:steps"])
        self.assertEqual([i["id"] for i in self.reader().snapshot(20).items if i["kind"] == "plan"], ["2:steps", "7:steps"])

    def test_step_list_of_another_make(self):
        for n, args in enumerate((dict(steps="all"), dict(steps=[1, dict(name="x")]), dict(), dict(steps=[dict(title=" ")]))):
            self.step(n, 132, pb((2, pb((1, "OK")))), call=agy_call(f"s{n}", "update_steps", **args))
        self.step(9, 132, pb((2, pb((1, "OK")))), call=agy_call("s9", "update_steps", steps=[
            dict(title="a\nb" + "x"*400, status="soon")]))
        row, = self.reader().snapshot(20).items
        self.assertEqual((len(row["steps"]), row["steps"][0]["state"]), (1, "pending"))
        self.assertTrue(row["steps"][0]["title"].startswith("a bxx") and len(row["steps"][0]["title"]) <= 200)

    def test_every_tool_says_what_it_does(self):
        def shown(about):
            return pb((5, "Checked task"), (9, pb((1, about))))
        calls = [("manage_task", dict(Action="status", TaskId="a/task-1"), pb((2, pb((1, "Status: RUNNING"), (3, shown("Typecheck")))))),
                 ("manage_task", dict(Action="kill", TaskId="a/task-1"), pb((2, pb((1, "cancelled"), (3, shown("Typecheck")))))),
                 ("manage_task", dict(Action="list"), pb((2, pb((1, "none"), (3, shown("0 tasks")))))),
                 ("schedule", dict(DurationSeconds=110, Prompt="look\nagain"), pb((2, pb((1, "over"))))),
                 ("call_mcp_tool", dict(ServerName="pi_3caddd0d72a4", ToolName="read", Arguments=dict(key="hidden")), pb((2, pb((1, "hidden"))))),
                 ("call_mcp_tool", dict(ServerName="duet_parent_3734dc319aa6", ToolName="workspace_git_read"), pb((2, pb((1, "hidden"))))),
                 ("call_mcp_tool", dict(Arguments="hidden"), pb((2, pb((1, "hidden"))))),
                 ("browser_open", dict(toolSummary="Open the garden", Url="hidden"), pb((2, pb((1, "hidden"))))),
                 ("new_tool", dict(Secret="hidden"), pb((2, pb((1, "hidden")))))]
        for n, (name, args, result) in enumerate(calls):
            self.step(n, 132, result, call=agy_call(f"c{n}", name, **args))
        f = self.reader()
        rows = f.snapshot(20).items
        self.assertEqual([(i["label"], i.get("sub"), i.get("more")) for i in rows], [
            ("查看后台任务", "Typecheck", True), ("停止后台任务", "Typecheck", True), ("列出后台任务", None, True),
            ("定时等待 1 分 50 秒", "look again", None), ("调用 read", "pi", None),
            ("调用 workspace_git_read", "Fugato", None), ("调用工具", None, None),
            ("Open the garden", "browser_open", None), ("调用工具", "new_tool", None)])
        self.assertNotIn("hidden", json.dumps(rows))
        self.assertEqual(f.detail(rows[0]["id"]).body, "Status: RUNNING")

    def running(self, idx, written="", name="task-3.log", status=2, **kw):
        """A command that went on beside the answer. Field 148 is its TaskDetails."""
        call = agy_call("run", "run_command", CommandLine="water", WaitMsBeforeAsync=5000)
        self.step(idx, 132, b"", status=status, call=call, **kw)
        payload = self.writer.execute("select step_payload from steps where idx=?", (idx,)).fetchone()[0]
        task = pb((1, "garden/task-3"), (2, "file:///elsewhere/" + name), (3, written), (4, "water"))
        self.writer.execute("update steps set step_payload=? where idx=?", (payload + pb((148, task)), idx))

    def test_output_of_a_command_that_runs(self):
        self.writer.execute("pragma journal_mode=wal")
        self.running(0, "one\r\n")
        f = self.reader()
        row, = f.snapshot(5).items
        self.assertEqual((row["state"], row["more"]), ("running", True))
        # Without the file the record has to do.
        self.assertEqual((f.detail(row["id"]).body.strip(), f.output()), ("one", ""))
        logs = self.roots.agy[1] / "brain/garden/.system_generated/tasks"
        logs.mkdir(parents=True)
        (logs / "task-3.log").write_bytes(b"one\r\ntwo\r\n\x1b[32mthree\x1b[0m\r\n\r\n")
        self.assertEqual((f.detail(row["id"]).body.split(), f.output()), (["one", "two", "three"], "three"))
        # It writes on without a change in the record, and the record changes without a loss of the row.
        with (logs / "task-3.log").open("ab") as file:
            file.write("浇水 40%\r浇水 60%".encode())
        self.assertEqual(f.output(), "浇水 60%")
        self.running(0, "one\r\ntwo\r\n")
        self.assertIn("浇水 60%", f.detail(row["id"]).body)
        self.step(0, 132, agy_result("RunCommand", b"", "all"), call=agy_call("run", "run_command", CommandLine="water"))
        self.assertEqual(f.poll().items[0]["state"], "ok")
        self.assertEqual((f.detail(row["id"]).body, f.output()), ("all", ""))

    def test_output_only_from_the_place_of_this_conversation(self):
        secret = self.home / "secret"
        secret.write_text("hidden")
        brain = self.roots.agy[1] / "brain"
        logs = brain / "garden/.system_generated/tasks"
        for name in ("../../../../../secret", "task-3.log", "notes.txt"):
            self.running(0, "", name=name)
            f = self.reader()
            f.snapshot(5)
            self.assertEqual(f.output(), "", name)
        logs.mkdir(parents=True)
        (logs / "task-3.log").symlink_to(secret)
        self.running(0)
        f = self.reader()
        f.snapshot(5)
        self.assertEqual(f.output(), "")
        (self.home / "elsewhere").mkdir()
        (self.home / "elsewhere/task-4.log").write_text("hidden")
        (brain / "garden/.system_generated").rename(brain / "garden/old")
        (brain / "garden/.system_generated").mkdir()
        logs.symlink_to(self.home / "elsewhere")
        self.running(0, name="task-4.log")
        f = self.reader()
        f.snapshot(5)
        self.assertEqual(f.output(), "")

    def test_end_rewritten_with_background_job(self):
        fg = agy_call("fg", "run_command", CommandLine="date")
        bg = agy_call("bg", "run_command", CommandLine="watch", Blocking=False)
        self.step(0, 15, pb((7, fg), (7, bg)))
        self.step(1, 17, b"")
        self.step(2, 15, pb((1, "done")))
        f = self.reader()
        old = f.snapshot(20)
        self.assertEqual([i["state"] for i in old.items[:2]], ["failed", "running"])
        self.step(2, 15, pb((1, "still going")), status=8)
        delta = f.poll()
        self.assertEqual(delta.items[0], dict(old.items[0], state="running"))
        self.assertEqual(self.reader().since(old.gen, old.cursor), delta)
        self.step(3, 132, agy_result("RunCommand", b"", "done"), call=fg)
        self.assertEqual(f.poll().items[0]["state"], "ok")

    def test_oversized_messages(self):
        long = "风" * (3 * 1024**2)
        self.step(0, 14, pb((2, long)))
        self.step(1, 15, pb((8, long)))
        self.step(2, 15, pb((1, "done")))
        rows = self.reader().snapshot(10).items
        self.assertEqual([i.get("clipped") for i in rows], [True, True, None])
        self.assertEqual([i["text"] for i in rows], ["风"*21845, "风"*21845, "done"])

    def test_clipped_messages(self):
        self.step(0, 14, pb((2, "风"*21846)))
        self.step(1, 15, pb((1, "风"*21846)))
        self.step(2, 15, pb((1, "x"*65536)))
        rows = self.reader().snapshot(10).items
        self.assertEqual([i.get("clipped") for i in rows], [True, True, None])
        self.assertEqual([len(i["text"].encode()) for i in rows], [65535, 65535, 65536])

    def test_text_and_detail_limits(self):
        secret = "sk-" + "a"*25
        self.step(0, 14, pb((2, "  " + secret + " /etc/hosts\nsecond")))
        self.step(1, 15, pb((8, "风" * 40000)))
        raw = "fetch('/api/users')\n" + secret + " " + "A"*201
        out = "\x1b[31m" + secret + " token = 4\n" + "雪" * 90000
        self.step(2, 132, agy_result("RunCommand", b"", out),
                  call=agy_call("large", "run_command", CommandLine=raw))
        self.step(3, 132, agy_result("ReadFile", pb((1, "hidden" * 400000))),
                  call=agy_call("big", "read_file", Path="/garden/large"))
        f = self.reader()
        b = f.snapshot(4)
        self.assertEqual(f.title(), "[已隐藏] /etc/hosts")
        self.assertEqual(len(b.items[1]["text"].encode()), 65535)
        self.assertEqual(b.items[2]["sub"], raw.replace("\n", " ").replace(secret, "[已隐藏]")[:200])
        detail = f.detail(b.items[2]["id"])
        self.assertTrue(detail.truncated)
        self.assertTrue(detail.body.startswith("[已隐藏] token = 4\n雪"))
        self.assertLessEqual(len(detail.body.encode()), 256*1024)
        self.assertNotIn("hidden", json.dumps(b.items))


class EchoTests(unittest.IsolatedAsyncioTestCase):
    tid = "term_a"
    stamp = 1767225600000

    def prepare(self, agent):
        from feeds import Feeds
        from sessions import Session

        self.agent = agent
        self.log = log = AntigravityTests() if agent == AGY else FeedTests()
        log.setUp()
        self.addCleanup(log.doCleanups)
        self.enterContext(patch.dict(os.environ, HOME=str(log.home),
                                     HERDR_LINK_STATE=str(log.home / "phone"),
                                     HERDR_DESK_STATE=str(log.home / "desk")))
        self.enterContext(patch("readers.roots", return_value=log.roots))
        self.enterContext(patch("feeds.now", return_value=self.stamp + 100))
        self.p = dict(terminal_id=self.tid, kind=agent, pane_id="p", project="", agent_session=ref(agent),
                      unsupported=False, agent_status="idle", launch_pending=False, completion_seq=None)
        inbox = Mock(panes={self.tid: self.p}, online=True, live=asyncio.Event())
        inbox.live.set()
        self.session = Session(inbox, self.p)
        inbox.sessions.panes = {self.tid: self.session}
        self.frames = []

        def send(message, *args, **kw):
            self.frames.append(json.loads(line(message)))
            return True

        async def bulk(*args, **kw):
            return send(*args, **kw)

        pool = self.enterContext(ThreadPoolExecutor(1))
        worker = Mock(inbox=inbox, send=send, bulk_send=bulk, readers=pool, writable=inbox.live,
                      background_readers=self.enterContext(ThreadPoolExecutor(1)))
        self.feeds = Feeds(worker)
        self.addAsyncCleanup(self.feeds.shutdown)
        self.addCleanup(self.feeds.close)
        if agent == CODEX:
            append(log.paths[CODEX], meta(), event("task_started"))
        self.answer(0)

    def answer(self, n):
        if self.agent == AGY:
            self.log.step(n, 15, pb((1, str(n))))
        else:
            append(self.log.paths[self.agent], msg(n) if self.agent == CODEX else
                   dict(type="assistant", uuid=f"a{n}", sessionId="garden", message=dict(content=str(n))))

    def write(self, n, text, client=None):
        picture = text == "picture"
        document = text == "document"
        if document:
            text = '"/link-files/2026-01-01/leaf.pdf"'
        if self.agent == AGY:
            if document or picture:
                mime, raw = ("image/gif", gif(n)) if picture else ("application/pdf", b"%PDF-private")
                data = pb((9, pb((1, mime), (2, raw))))
            else:
                data = pb((2, text))
            self.log.step(n, 14, data + (pb((19, client)) if client else b""))
            return f"{n}:user", f"{n}:user"
        if self.agent == CLAUDE:
            if picture:
                text = [dict(type="image", source=dict(type="base64", data=b64encode(gif(n)).decode()))]
            append(self.log.paths[CLAUDE], human(n, text, timestamp=self.stamp + 1))
            return f"u{n}:0", f"u{n}"
        if picture:
            paste = response("user", "")
            paste["payload"]["content"].append(dict(type="input_image",
                image_url="data:image/gif;base64," + b64encode(gif(n)).decode()))
            append(self.log.paths[CODEX], paste)
            text = [dict(type="local_image", path="never-open.gif")]
        row = item("UserMessage", f"u{n}", content=text, **({"client_id": client} if client else {}))
        append(self.log.paths[CODEX], dict(row, timestamp=self.stamp + 1))
        return f"spring:u{n}", f"u{n}"

    async def read(self, *, limit=None, resume=None):
        before = len(self.frames)
        if limit:
            cursor = {k: resume[k] for k in ("gen", "cursor")} if resume else {}
            self.feeds.open(dict(type="feed.open", id=self.tid, limit=limit, **cursor))
        await self.feeds.update(self.p, self.feeds.active, bool(limit))
        self.assertEqual(len(self.frames), before + 1)
        return self.frames[-1]

    async def page(self, snap):
        await self.feeds.more(dict(type="feed.before", id=self.tid, gen=snap["gen"], nonce="before_01",
                                   before=snap["items"][0]["id"], limit=100), self.feeds.active)
        return self.frames[-1]

    async def test_pace_expensive_trajectory_scans(self):
        self.prepare(AGY)
        await self.read(limit=5)
        handle = self.feeds.cache[self.tid].handle
        scan = handle._scan
        clock = Mock()
        clock.monotonic.return_value = 100
        def costly_scan():
            clock.monotonic.return_value += .06
            return scan()
        with patch("readers.time", clock), patch.object(handle, "_scan", side_effect=costly_scan) as scans:
            # A slow wake on a short conversation is not a history scan.
            self.answer(1)
            await self.read()
            self.answer(2)
            await self.read()
            for n in range(3, 40):
                self.answer(n)
            await self.read(limit=5)
            scans.reset_mock()
            self.answer(40)
            await self.read()
            self.log.step(40, 15, pb((1, "BB")))
            for _ in range(3):
                clock.monotonic.return_value += .1
                await self.feeds.update(self.p, self.feeds.active)
            self.assertEqual(scans.call_count, 1)
            clock.monotonic.return_value += .7
            self.assertEqual((await self.read())["items"][-1]["text"], "BB")
            self.assertEqual(scans.call_count, 2)
            self.answer(41)
            self.feeds.open(dict(type="feed.open", id=self.tid, limit=5))
            await self.feeds.update(self.p, self.feeds.active, True)
            self.assertEqual([frame["items"][-1]["text"] for frame in self.frames[-2:]], ["BB", "41"])
            scans.side_effect = scan
            for n in (42, 43):
                self.answer(n)
                self.assertEqual((await self.read())["items"][-1]["text"], str(n))

    async def test_copy_command(self):
        from feeds import validate

        async def detail(key):
            request = validate(dict(type="feed.detail", id=self.tid, gen=snap["gen"],
                                    nonce="copy_line", item=key))
            await self.feeds.more(request, self.feeds.active)
            frame = self.frames[-1]
            self.assertEqual((frame["type"], frame["item"], frame["diff"]), ("feed.detail", key, False))
            return frame["body"], frame["truncated"]

        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                home = self.log.roots.home = Path("/sample/home")
                token = "sk-" + "x" * 22
                doc = "cat <<'END'\n  中文 \"$a\"\t"
                tail = f"\n{home}/raw\nEND\n"
                source = [
                    "printf '%s' '春天'\n  printf \"%s\" \"$seed\"",
                    "echo '" + "花" * 194 + "'",
                    doc + "种" * (5000 - len(doc) - len(tail)) + tail,
                    f"cd {home}/beds && cat \"{home}/my file\" '{home}/b'\necho {token}",
                    "echo " + "a" * 195,
                    f"cat {home}/plain '{home}/quoted' {home}/again",
                    "date",
                    "echo " + "x" * 262144,
                ]
                self.assertEqual([len(source[i]) for i in (1, 2, 4)], [201, 5000, 200])
                for n, command in enumerate(source, 1):
                    key = f"run{n}"
                    output = "ordinary output" if n % 2 == 0 else ""
                    if agent == CLAUDE:
                        call = start_call(key)
                        call["message"]["content"][0]["input"]["command"] = command
                        append(self.log.paths[agent], call, human(n, [
                            dict(type="tool_result", tool_use_id=key, content=output)]))
                    elif agent == CODEX:
                        append(self.log.paths[agent], item("CommandExecution", key,
                               command=["sh", "-lc", command], aggregated_output=output))
                    else:
                        self.log.step(n, 132, agy_result("RunCommand", pb((6, command)), output),
                                      call=agy_call(key, "run_command", CommandLine="draft"))
                snap = await self.read(limit=3)
                page = await self.page(snap)
                runs = [r for r in page["items"] + snap["items"] if r.get("tool") == "run"]
                self.assertEqual(len(runs), len(source))
                for n, (run, command) in enumerate(zip(runs, source), 1):
                    with self.subTest(record=n):
                        shown = command.replace(token, "[已隐藏]").replace("\n", " ")[:200]
                        self.assertEqual(run["sub"], shown)
                        self.assertEqual(bool(run.get("more")), n % 2 == 0)
                        if n % 2 == 0:
                            self.assertEqual(await detail(run["id"]), ("ordinary output", False))
                        if n in (5, 6, 7):
                            expected = command.replace(f" {home}/", " ~/")
                            self.assertEqual(run.get("command", shown), expected)
                            if n == 5:
                                self.assertIn("command", run)
                            continue
                        self.assertEqual(run.get("command"), "")
                        body, cut = await detail("@command/" + run["id"])
                        if n == 8:
                            self.assertTrue(cut)
                            self.assertEqual(len(body.encode()), 262144)
                        else:
                            expected = command.replace(token, "[已隐藏]").replace(f"cd {home}/", "cd ~/")
                            self.assertFalse(cut)
                            self.assertEqual(body.encode(), expected.encode())

    async def test_command_completion_and_output_are_separate(self):
        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                command = "echo '一'\n\techo '二'\n"
                if agent == CLAUDE:
                    call = start_call("cmd")
                    call["message"]["content"][0]["input"]["command"] = command
                    append(self.log.paths[agent], call)
                elif agent == CODEX:
                    append(self.log.paths[agent], item("CommandExecution", "cmd", started=True, command=command))
                else:
                    call = agy_call("cmd", "run_command", CommandLine=command)
                    self.log.step(1, 15, pb((7, call)))
                snap = await self.read(limit=10)
                row = snap["items"][-1]
                self.assertEqual(row["command"], "")
                key = "@command/" + row["id"]
                request = dict(type="feed.detail", gen=snap["gen"], id=self.tid, item=key, nonce="read_cmd")
                await self.feeds.more(request, self.feeds.active)
                self.assertEqual(self.frames[-1]["body"], command)
                if agent == CLAUDE:
                    append(self.log.paths[agent], end_call("cmd"))
                elif agent == CODEX:
                    command += "date\n"
                    append(self.log.paths[agent], item("CommandExecution", "cmd", command=command,
                                                      aggregated_output="Friday"))
                else:
                    command += "date\n"
                    self.log.step(2, 132, agy_result("RunCommand", pb((6, command)), "Friday"), call=call)
                updated = (await self.read())["items"][-1]
                self.assertEqual((updated["id"], updated["command"], updated["more"]), (row["id"], "", True))
                await self.feeds.more(request, self.feeds.active)
                self.assertEqual(self.frames[-1]["body"], command)
                await self.feeds.more(dict(request, item=row["id"]), self.feeds.active)
                self.assertEqual(self.frames[-1]["body"], "Friday")

    def users(self, *frames):
        rows = {}
        for frame in frames:
            items = {r["id"]: r.get("nonce") for r in frame["items"] if r["kind"] == "user"}
            self.assertEqual(len(items), sum(r["kind"] == "user" for r in frame["items"]))
            if frame["type"] == "feed.snapshot":
                rows.clear()
            rows = items | rows if frame["type"] == "feed.page" else rows | items
            nonces = [n for n in rows.values() if n]
            self.assertEqual(len(nonces), len(set(nonces)))
        return list(rows.items())

    async def test_frame_count(self):
        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                await self.read(limit=10)
                self.frames.clear()
                self.feeds.refresh.clear()
                for _ in range(20):
                    await self.feeds.update(self.p, self.feeds.active)
                self.assertEqual(self.frames, [])
                self.assertFalse(self.feeds.refresh.is_set())
                for i in range(1, 21):
                    self.answer(i)
                    delta = await self.read()
                    self.assertEqual(delta["type"], "feed.delta")
                    self.assertEqual([r["text"] for r in delta["items"]], [str(i)])
                self.assertEqual(len(self.frames), 20)

    async def test_send_table(self):
        sends = [("repeat", "repeat"), ("repeat", "repeat"), ("a seed  ", "a seed"),
                 ("seed", "seed"), ("  a  \r\n  b  ", "a\n  b"), ("", "document"), ("", "picture")]
        for agent in (CLAUDE, CODEX, AGY):
            for late in (False, True):
                with self.subTest(agent=agent, late=late):
                    self.prepare(agent)
                    await self.read(limit=1)
                    expected, echoes = [], {}
                    for i, words in enumerate([None, sends[0], None, *sends[1:], None], 1):
                        ident, key = self.write(i, words[1] if words else "repeat")
                        nonce = f"phone_{i:02}" if words else None
                        if words:
                            self.feeds.expect(self.p, nonce, words[0], self.stamp)
                            echoes[key] = nonce
                        expected.append((ident, nonce))
                    if not late:
                        self.session.echoes.update(echoes)
                    batch = await self.read()
                    frames = [batch]
                    if late:
                        self.session.echoes.update(echoes)
                        frames.append(await self.read())
                    self.assertEqual(self.users(*frames), expected)
                    self.assertEqual(sum(bool(i.get("pictures")) for i in batch["items"]), 1)
                    self.assertEqual(next(i["pictures"] for i in batch["items"] if i.get("pictures")),
                                     [dict(w=9, h=1)])
                    self.feeds.close()
                    resumed = await self.read(limit=2, resume=frames[-1])
                    self.assertEqual(self.users(*frames, resumed), expected)
                    snap = await self.read(limit=1)
                    self.assertEqual(self.users(snap, await self.page(snap)), expected)

    async def test_move_with_append(self):
        for agent in (CLAUDE, CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
                mac, _ = self.write(1, "seed")
                first = await self.read(limit=10)
                self.assertEqual(self.users(first), [(mac, "phone_01")])
                phone, key = self.write(2, "seed")
                self.session.echoes[key] = "phone_01"
                delta = await self.read()
                self.assertEqual(self.users(first, delta), [(mac, None), (phone, "phone_01")])
                await self.feeds.update(self.p, self.feeds.active)
                self.assertEqual(len(self.frames), 2)

    async def test_late_after_page_and_close(self):
        for agent in (CLAUDE, CODEX, AGY):
            for where in ("page", "tail", "closed"):
                with self.subTest(agent=agent, where=where):
                    self.prepare(agent)
                    self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
                    ident, key = self.write(1, "altered")
                    if where != "closed":
                        for i in range(2, 48):
                            self.answer(i)
                    snap = await self.read(limit=1 if where == "page" else 60)
                    prior = await self.page(snap) if where == "page" else snap
                    self.assertEqual(self.users(prior), [(ident, None)])
                    self.session.echoes[key] = "phone_01"
                    if where == "closed":
                        self.feeds.close()
                        await self.feeds.update(self.p)
                        await self.feeds.update(self.p)
                        self.assertEqual(len(self.frames), 1)
                        delta = await self.read(limit=60, resume=prior)
                    else:
                        delta = await self.read()
                    self.assertEqual(self.users(delta), [(ident, "phone_01")])
                    self.assertEqual(delta["type"], "feed.delta")
                    again = await self.read(limit=60, resume=delta)
                    self.assertEqual(again["items"], [])

    async def test_client_ids_are_not_nonces(self):
        for agent in (CODEX, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                self.feeds.expect(self.p, "launch_01", "seed", self.stamp, first=True)
                launch, key = self.write(1, "seed", "local_01")
                self.session.echoes[key] = "local_01"
                mac, key = self.write(2, "seed", "local_02")
                self.session.echoes[key] = "local_02"
                snap = await self.read(limit=10)
                self.assertEqual(self.users(snap), [(launch, "launch_01"), (mac, None)])
                await self.feeds.update(self.p, self.feeds.active)
                self.assertEqual(len(self.frames), 1)

    async def test_plugin_and_combined(self):
        self.prepare(CLAUDE)
        origin = dict(kind="plugin", name="herdr-link", asUser=True)
        prompt = [dict(type="text", text=t) for t in ("a seed", "seed")]
        append(self.log.paths[CLAUDE], human(1, prompt, origin=origin),
               dict(type="attachment", uuid="q", attachment=dict(type="queued_command", commandMode="prompt",
                    origin=origin, prompt="later")),
               human(2, "hidden", origin=dict(origin, asUser=False)),
               human(3, "hidden", origin=dict(origin, name="other")),
               human(4, "hidden", origin=origin, isMeta=True))
        for i, text in enumerate(("a seed  ", "seed", "later")):
            self.feeds.expect(self.p, f"phone_0{i}", text, self.stamp)
        self.session.echoes.update(u1="phone_01", q="phone_02")
        snap = await self.read(limit=10)
        expected = [("u1:0", "phone_00"), ("u1:1", "phone_01"), ("q:0", "phone_02")]
        self.assertEqual(self.users(snap), expected)
        self.assertNotIn("hidden", str(snap))
        small = await self.read(limit=2)
        self.assertEqual(self.users(small, await self.page(small)), expected)

    async def test_one_uuid_for_two_blocks(self):
        self.prepare(CLAUDE)
        self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
        self.session.echoes["u1"] = "phone_01"
        append(self.log.paths[CLAUDE], human(1, [dict(type="text", text="a seed"), dict(type="text", text="seed")]))
        snap = await self.read(limit=10)
        self.assertEqual(self.users(snap), [("u1:0", None), ("u1:1", "phone_01")])
        await self.feeds.update(self.p, self.feeds.active)
        self.assertEqual(len(self.frames), 1)

    async def test_record_nonce_evidence(self):
        from readers import Reader

        self.prepare(AGY)
        reader = Reader(self.p, None)
        rows = [dict(kind="user", id=f"{i}:user", text="seed", nonce=key, at=self.stamp)
                for i, key in enumerate(("mac_only", "x", "phone_01"))]
        self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
        marked = self.feeds.mark(self.tid, reader, "gen", rows)
        self.assertEqual([r.get("nonce") for r in marked], [None, None, "phone_01"])

    async def test_same_words_split_over_pages(self):
        self.prepare(CLAUDE)
        self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
        self.feeds.expect(self.p, "phone_02", "seed", self.stamp)
        self.session.echoes["u1"] = "phone_01"
        origin = dict(kind="plugin", name="herdr-link", asUser=True)
        append(self.log.paths[CLAUDE], human(1, [dict(type="text", text="seed "),
                                              dict(type="text", text="seed")], origin=origin))
        snap = await self.read(limit=1)
        self.assertEqual(self.users(snap, await self.page(snap)), [("u1:0", "phone_01"), ("u1:1", "phone_02")])

    async def test_screen_files(self):
        self.prepare(CLAUDE)
        self.feeds.expect(self.p, "phone_01", "", self.stamp)
        self.feeds.expect(self.p, "phone_02", "", self.stamp)
        append(self.log.paths[CLAUDE], human(1, '"/link-files/2026-01-01/leaf.pdf"', timestamp=self.stamp),
               human(2, "[Image #1]", timestamp=self.stamp))
        self.assertEqual(self.users(await self.read(limit=10)), [("u1:0", "phone_01"), ("u2:0", "phone_02")])

    async def test_client_id_cannot_duplicate_a_confirmed_nonce(self):
        self.prepare(AGY)
        self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
        mac, _ = self.write(1, "seed", "phone_01")
        first = await self.read(limit=10)
        phone, key = self.write(2, "seed")
        self.session.echoes[key] = "phone_01"
        self.assertEqual(self.users(first, await self.read()), [(mac, None), (phone, "phone_01")])

    async def test_correction_in_flight_on_close(self):
        self.prepare(AGY)
        self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
        ident, key = self.write(1, "different")
        first = await self.read(limit=10)
        self.session.echoes[key] = "phone_01"
        await self.read()  # queued for the old owner, discarded on close
        self.feeds.close()
        resumed = await self.read(limit=10, resume=first)
        self.assertEqual(self.users(first, resumed), [(ident, "phone_01")])
        self.assertEqual((await self.read(limit=10, resume=resumed))["items"], [])

    async def test_page_displaces_a_guess(self):
        self.prepare(AGY)
        self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
        phone, key = self.write(1, "seed")
        mac, _ = self.write(2, "seed")
        snap = await self.read(limit=1)
        self.assertEqual(self.users(snap), [(mac, "phone_01")])
        self.session.echoes[key] = "phone_01"
        await self.page(snap)
        self.assertEqual(self.users(*self.frames), [(phone, "phone_01"), (mac, None)])
        self.assertEqual([f["type"] for f in self.frames], ["feed.snapshot", "feed.delta", "feed.page"])

    async def test_two_late_echoes_while_busy(self):
        for agent in (AGY, CODEX, CLAUDE):
            with self.subTest(agent=agent):
                self.prepare(agent)
                self.feeds.expect(self.p, "phone_01", "seed", self.stamp)
                self.feeds.expect(self.p, "phone_02", "seed", self.stamp)
                mac, _ = self.write(1, "seed")
                first, key = self.write(2, "seed")
                initial = await self.read(limit=4)
                self.session.echoes[key] = "phone_01"
                second, key = self.write(3, "seed")
                self.session.echoes[key] = "phone_02"
                self.answer(4)
                delta = await self.read()
                self.assertEqual(self.users(initial, delta), [(mac, None), (first, "phone_01"), (second, "phone_02")])
                before = len(self.frames)
                for _ in range(5):
                    await self.feeds.update(self.p, self.feeds.active)
                self.assertEqual(len(self.frames), before)

    async def test_known_ledger_send(self):
        from ledger import Ledger

        for agent in (AGY, CODEX):
            with self.subTest(agent=agent):
                self.prepare(agent)
                expected = []
                for i, (root, kind, target) in enumerate((
                        ("phone", "send", self.tid), ("desk", "send", self.tid),
                        ("desk", "send", "term_other"), ("phone", "stop", self.tid)), 1):
                    nonce = f"client_{i}"
                    with patch.dict(os.environ, HERDR_LINK_STATE=str(self.log.home / root)), closing(Ledger()) as db:
                        db.reserve(dict(nonce=nonce, id=target, type=kind))
                        db.finish(dict(nonce=nonce, id=target, status="delivered"), "")
                    ident, key = self.write(i, "seed", nonce)
                    expected.append((ident, nonce if i <= 2 else None))
                snap = await self.read(limit=10)
                self.assertEqual(self.users(snap), expected)
                self.assertNotIn("client_3", str(snap))
                with patch("sqlite3.connect", side_effect=AssertionError("cached verdict")):
                    again = await self.read(limit=10)
                    self.assertEqual(self.users(again), expected)

    async def test_trajectory_switch(self):
        from readers import Reader
        from sessions import Sessions

        self.prepare(AGY)
        manager = Sessions(self.session.inbox)
        manager.panes[self.tid] = self.session
        self.session.conversation = "garden"
        self.session.echoes["1:user"] = "phone_01"
        self.feeds.expect(self.p, "phone_01", "", self.stamp)
        self.write(1, "picture")
        snap = await self.read(limit=10)
        self.assertEqual(self.users(snap), [("1:user", "phone_01")])
        other = dict(self.p, shown=True, agent_session=ref(AGY, "orchard"))
        self.session.inbox.panes = {self.tid: other}
        manager.update(self.session.inbox.panes)
        self.assertFalse(self.session.echoes)
        row = dict(id="1:user", kind="user", text="", pictures=[dict(w=2, h=1)])
        fresh, = self.feeds.mark(self.tid, Reader(other, None), "other", [row])
        self.assertNotIn("nonce", fresh)
        self.assertEqual(fresh["pictures"], row["pictures"])


def agy_smoke(roots):
    paths = sorted((p for root in roots.agy for p in (root / "conversations").glob("*.db")
                    if p.is_file()), key=lambda p: p.stat().st_size, reverse=True)
    counts = dict(files=len(paths), decoded=0, empty=0, titles=0, items=0, details=0,
                  unknown=0, unsupported=0, invalid_text=0, errors=0)
    snapshot = idle = None
    for i, path in enumerate(paths):
        try:
            start = perf_counter()
            with closing(open_feed(AGY, ref(AGY, str(path), "path"), "", roots)) as f:
                b = f.snapshot(60)
                title = f.title()
                opened = perf_counter()
                f.poll()
                end = perf_counter()
                if i == 0:
                    snapshot = (opened-start)*1000
                    idle = (end-opened)*1000
                counts["titles"] += title is not None
                counts["empty"] += not b.items
                counts["unknown"] += f.unknown_steps
                # Check every page, including trimmed question and command
                # fields. Never log data, identifiers or exception messages.
                while True:
                    counts["items"] += len(b.items)
                    json.dumps([title, b.items], ensure_ascii=False).encode("utf-8")
                    for item in b.items:
                        if item.get("more"):
                            detail = f.detail(item["id"])
                            detail.body.encode("utf-8")
                            counts["details"] += 1
                    if not b.has_more:
                        break
                    b = f.before(b.items[0]["id"], 60)
                counts["decoded"] += 1
        except FeedUnavailable as exc:
            counts["unsupported" if exc.reason == "unsupported" else "errors"] += 1
        except UnicodeError:
            counts["invalid_text"] += 1
        except Exception:
            counts["errors"] += 1
    share = counts["decoded"] / max(1, len(paths))
    print(AGY, *(f"{key}={n}" for key, n in counts.items()), f"share={share:.2%}")
    if snapshot is not None:
        print(f"agy largest_bytes={paths[0].stat().st_size} snapshot_ms={snapshot:.3f} poll_ms={idle:.3f}")
    return (counts["errors"] or counts["invalid_text"] or counts["decoded"] < min(200, len(paths))
            or (paths and (snapshot is None or snapshot >= 100 or idle >= 5)))


def smoke():
    home = Path.home()
    configs = {home / ".claude", Path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude"))}
    codes = {home / ".codex", Path(os.environ.get("CODEX_HOME", home / ".codex"))}
    roots = Roots(list(configs), list(codes), [home / ".gemini/antigravity-cli",
                                             home / ".gemini/antigravity"], home)
    failures = 0
    for agent, dirs, glob in ((CLAUDE, configs, "projects/*/*.jsonl"),
                             (CODEX, codes, "sessions/*/*/*/rollout-*.jsonl*")):
        files = [p for d in dirs for p in d.glob(glob) if p.is_file() and not p.name.startswith("agent-")]
        files.sort(key=lambda path: path.stat().st_size, reverse=True)
        counts = dict(files=0, items=0, titles=0, details=0, bad_records=0, errors=0)
        for path in files[:6] + files[max(6, len(files) - 6):]:
            try:
                with closing(open_feed(agent, ref(agent, str(path), "path"), "", roots)) as f:
                    b = f.snapshot(60)
                    counts["titles"] += f.title() is not None
                    counts["files"] += 1
                    counts["items"] += len(b.items)
                    if b.has_more:
                        counts["items"] += len(f.before(b.items[0]["id"], 10).items)
                    for i in b.items:
                        if i.get("more"):
                            f.detail(i["id"])
                            counts["details"] += 1
                            break
                    f.poll()
                    counts["bad_records"] += f.bad_records
            except Exception:
                counts["errors"] += 1
                failures += 1
        print(agent, *(f"{key}={n}" for key, n in counts.items()))
    agy_failed = agy_smoke(roots)
    return int(bool(failures or agy_failed))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--soak"]:
        case = FeedTests()
        case.setUp()
        try:
            case.soak(sys.argv[2])
        finally:
            case.doCleanups()
        sys.exit(0)
    if sys.argv[1:] == ["--real"]:
        sys.exit(smoke())
    unittest.main()
