"""The latest answer of a session, read and replied to on the home. Invented data only: no Herdr, no bridge."""
from collections import deque
import fcntl
import json
import os
from pathlib import Path
import pty
import random
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import unicodedata
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes
from fakes import Clock, World, approve, busy, choose, later, now, quiet, session
import bridge_client
import desk as desk_module
import glyphs
import keys
import paint
import prose
from talk_page import BYTES, KEPT, Note

SIZES = [(58, 25), (80, 24), (116, 30), (160, 44), (220, 60)]
TIGHT = [(30, 7), (34, 9), (46, 16), (60, 20), (80, 17), (92, 20), (131, 27), (132, 24)]
ANSWER = """三条意见都已回复。

## 改了什么

1. **基线太弱**：补了 `HanLP` 的对照，见 [sample.py](/work/draft/scripts/sample.py#L12)
2. 代码放在 [项目页面](https://example.org/afterglow)
   - 嵌套的一条

| 方法 | 准确率 |
|---|---:|
| jieba | 94.6% |

```bash
make tables SEED=17   # 约 4 分钟
```

> 截止时间是周五。

最后一句。"""


def bare(text):
    return "".join(unicodedata.normalize("NFC", text).split())


def talk(answer=ANSWER, ask="把审稿人的意见都回复掉", more=(), **facts):
    return dict(items=[dict(id="u1", kind="user", at=now()-60000, text=ask),
                       dict(id="a0", kind="assistant", text="先通读三份意见。"),
                       *[dict(id=f"t{i}", kind="tool", label="运行 pytest", state="ok") for i in range(4)],
                       dict(id="e1", kind="edit", label="reply.md", files=[dict(path="reply.md", add=3, op="update")]),
                       dict(id="a1", kind="assistant", text=answer), *more]) | facts


class Case(unittest.TestCase):
    def setUp(self):
        self.worlds = []

    def tearDown(self):
        for world in self.worlds:
            self.assertEqual(world.desk.faults, [], "nothing went wrong unnoticed")
            self.whole(world)

    def whole(self, world):
        page, (w, h) = world.desk.last, world.size
        self.assertEqual(world.screen.cells, page.cells)
        for x, y, w_, h_, act in page.hits:
            self.assertTrue(0 <= x and 0 <= y and w_ > 0 and h_ > 0 and x+w_ <= w and y+h_ <= h, act)
        if page.cursor:
            self.assertTrue(0 <= page.cursor[0] < w and 0 <= page.cursor[1] < h, page.cursor)

    def world(self, w=116, h=30, tid="rev", rows=None, **more):
        """A home with one session selected whose conversation the bridge would send."""
        world = World(quiet() if rows is None else rows, w, h)
        self.worlds.append(world)
        world.client.talks["term_"+tid] = talk(**more)
        self.pick(world, tid)
        return world

    @staticmethod
    def pick(world, tid):
        world.desk.picked, world.desk.steered = "w1:"+tid, True
        world.desk.build()
        world.turn().turn()

    def open(self, *args, **more):
        return self.world(*args, **more).key(" ").settle()

    def page(self, world):
        return world.desk.subpage

    @staticmethod
    def said(world):
        """The rows between the text and the line where one writes."""
        page, rows = world.desk.subpage, world.desk.last.text()
        line = next(y for y, row in enumerate(rows) if "────" in row and y >= page.text_at[1]+page.room)
        return rows[page.text_at[1]+page.room:line]

    def result(self, world, state, code="", message=""):
        ticket = world.replies()[-1][-1]
        ticket.code, ticket.message, ticket.state = code, message, state
        return world.turn().turn()

    def drawn(self, world):
        """All rows of the text, by reading from its beginning to its end with a key."""
        self.press(world, "home").settle()
        seen = {}
        for _ in range(200):
            page, rows = self.page(world), self.view(world)
            for i, row in enumerate(rows):
                if page.top+i < page.total:
                    seen[page.top+i] = row
            before = page.top
            world.key("pagedown")
            if page.top == before:
                break
        self.assertEqual(sorted(seen), list(range(page.total)))
        return "\n".join(seen[i] for i in sorted(seen))

    @staticmethod
    def view(world, less=0):
        """The rows of the page where the text stands, without the list beside it."""
        page = world.desk.subpage
        x, y = page.text_at
        return ["".join(c[0] for c in row[x:]) for row in world.desk.last.cells[y:y+page.room-less]]

    @staticmethod
    def press(world, name):
        later(.7)
        return world.turn(dict(home=b"\x1b[H", end=b"\x1b[F", newline=b"\x1b\r")[name]).turn()


class Read(Case):
    def test_one_key_shows_the_whole_answer(self):
        for size in SIZES+TIGHT[2:]:
            with self.subTest(size=size):
                world = self.world(*size)
                self.assertTrue(world.desk.last.offers("talk") or world.desk.last.offers("talk:w1:rev"), "there is a place to click")
                self.assertEqual(world.client.opened, [], "nothing is loaded before somebody wants it")
                world.key(" ").settle()
                self.assertEqual(world.client.opened, ["term_rev"])
                text = world.text()
                self.assertIn("回复审稿意见", text)
                line = next(row for row in text.split("\n") if "你  " in row)
                self.assertIn("把审稿人的意见都回复", line)
                self.assertIn("三条意见都已回复", text)
                self.assertNotIn("**", text)
                self.assertFalse(world.calls, "no other tab was opened")
                shown = self.drawn(world)
                for words in ("先通读三份意见", "5 步，改了 1 个文件", "改了什么", "基线太弱", "HanLP", "sample.py", "https://example.org/afterglow",
                              "嵌套的一条", "94.6%", "make tables SEED=17   # 约 4 分钟", "截止时间是周五", "最后一句。"):
                    self.assertIn(bare(words), bare(shown), size)
                world.key("esc")
                self.assertFalse(world.desk.view)
                self.assertEqual(world.desk.picked, "w1:rev")
                self.assertIsNone(world.client.watched)

    def test_the_smallest_windows(self):
        for size in TIGHT:
            world = self.open(*size)
            self.assertIn("回复", world.text(), size)
            self.whole(world)
            world.key("好", "enter")
            self.assertEqual([r[4] for r in world.replies()], ["好"], size)

    def test_a_click_on_what_it_said(self):
        for size in SIZES:
            for board in (False, True):
                world = self.world(*size)
                if board and size[0] >= 60:
                    world.key("v").settle()
                world.click("talk:w1:rev").settle()
                self.assertEqual(world.desk.view, "talk", size)
                self.assertIn("三条意见都已回复", world.text())
                world.click("esc")
                self.assertFalse(world.desk.view)
        world = self.world().click("talk").settle()
        self.assertEqual(world.desk.view, "talk")

    def test_it_begins_with_the_last_answer(self):
        long = "\n\n".join(f"第 {i} 段，写得比较长。" for i in range(80))
        world = self.open(answer=long)
        self.assertIn("第 0 段", world.text())
        self.assertNotIn("先通读", world.text())
        self.assertNotIn("第 79 段", world.text())
        self.assertRegex(world.text(), r"↓ \d+ 行")
        world.key("up")
        world.key("up", "up", "up", "up")
        self.assertIn("先通读", world.text())
        self.press(world, "end")
        self.assertIn("第 79 段", world.text())

    def test_scrolling_with_keys_and_wheel(self):
        world = self.open(answer="\n".join(f"第 {i} 行" for i in range(300)))
        page = self.page(world)
        start = page.top
        world.key("down")
        self.assertEqual(page.top, start+1)
        world.wheel(4)
        self.assertEqual(page.top, start+13)
        world.wheel(-2)
        self.assertEqual(page.top, start+7)
        # Many reports of one movement arrive together. None of them is lost.
        world.turn(b"\x1b[<65;9;9M"*5).turn()
        self.assertEqual(page.top, start+22)
        world.key("pagedown", " ", "pageup")
        self.assertEqual(page.top, start+22+page.room-2)
        self.press(world, "end")
        self.assertEqual(page.top, page.total-page.room)
        before = page.top
        world.output = ""
        world.wheel(3)
        self.assertEqual((page.top, world.output), (before, ""), "nothing below, nothing drawn")

    def test_a_shell_has_no_answer(self):
        world = self.world(tid="log").key(" ")
        self.assertFalse(world.desk.view)
        self.assertIn("终端没有回答", world.text())
        self.assertFalse(world.desk.last.offers("talk:w1:log"))
        self.assertEqual(world.client.opened, [])

    def test_the_next_session(self):
        world = self.open()
        world.client.talks["term_dep"] = talk("依赖已换掉。", "升级到 Node 24")
        world.key("tab").settle()
        self.assertEqual(world.desk.picked, "w1:dep")
        self.assertIn("依赖已换掉", world.text())
        world.key("tab").settle()
        self.assertEqual(world.desk.picked, "w1:doc", "the shell between them is left out")
        world.turn(b"\x1b[Z").settle()
        self.assertEqual(world.desk.picked, "w1:dep")
        self.assertEqual(world.client.opened, ["term_rev", "term_dep", "term_doc", "term_dep"])
        wide = self.open(160, 44)
        wide.client.talks["term_dep"] = talk("依赖已换掉。")
        wide.click("talk:w1:dep").settle()
        self.assertIn("依赖已换掉", wide.text())

    def test_no_record_is_said_in_words(self):
        for reason, words in (("no_record", "读不到"), ("ambiguous", "分不清"), ("unsupported", "读不了")):
            world = self.world(80, 24)
            world.client.talks["term_rev"] = dict(none=reason)
            world.key(" ").settle()
            self.assertIn(words, world.text())
        world.client.talks["term_rev"] = dict(items=[])
        world.key("esc", " ").settle()
        self.assertIn("还没有回答", world.text())

    def test_a_question_without_an_answer_yet(self):
        more = [dict(id="u2", kind="user", text="再检查一遍附录"), dict(id="t9", kind="tool", label="运行 rg")]
        world = self.open(more=more, turn="working")
        text = world.text()
        self.assertIn("最后一句", text, "the latest answer is still there")
        self.assertIn("再检查一遍附录", text)
        self.assertLess(text.index("最后一句"), text.index("再检查一遍附录"))

    def test_what_was_read_here_is_not_new_any_more(self):
        rows = quiet()
        world = self.world(rows=rows)
        self.assertTrue(world.desk.row("w1:rev")["unread"])
        world.key(" ").settle()
        world.key("esc")
        self.assertFalse(world.desk.row("w1:rev")["unread"])
        self.assertNotIn("新结果，三条", world.text())
        next(r for r in world.sessions if r["id"] == "term_rev")["stateAt"] += 1000
        world.client.changed = True
        world.turn().turn()
        self.assertTrue(world.desk.row("w1:rev")["unread"], "the next one is")

    def test_only_the_answer_in_the_delivered_frame_is_read(self):
        world = self.open(turn="working")
        world.client.talks["term_rev"].update(turn="idle", items=talk("已经完成")["items"])
        world.pipe.stuck = True
        world.news(end="first", lastItem="a1", preview="已经完成").settle()
        self.assertIn("已经完成", world.text())
        self.assertNotIn("已经完成", world.screen.text())
        self.assertNotIn("term_rev", world.desk.talks.read)
        world.pipe.stuck = False
        world.turn().key("esc")
        self.assertFalse(world.desk.row("w1:rev")["unread"])
        world.news(end="second", lastItem="a1", preview=None).key(" ").settle().key("esc")
        self.assertTrue(world.desk.row("w1:rev")["unread"], "the completion came before the transcript")
        world.news(end="second", lastItem="a2").key(" ").settle().key("esc")
        self.assertTrue(world.desk.row("w1:rev")["unread"], "the snapshot still ends at the old answer")

    def test_offscreen_answer_stays_new_until_scrolled_into_view(self):
        rows = quiet()
        rows[0].update(state="working", fresh=False)
        world = self.open(rows=rows, turn="working", answer="较早的内容\n"*100).wheel(3)
        record = world.client.talks["term_rev"]
        record["items"].append(dict(id="a2", kind="assistant", text="新的结果"))
        record["turn"] = "idle"
        world.news(state="done", fresh=True, end="second", lastItem="a2").settle(1)
        self.assertNotIn("新的结果", world.text())
        self.assertIn("有新内容", world.text())
        world.key("esc")
        self.assertTrue(world.desk.row("w1:rev")["unread"])
        world.key(" ").settle()
        self.assertIn("新的结果", world.text())
        world.key("esc")
        self.assertFalse(world.desk.row("w1:rev")["unread"])

    def test_late_tool_after_the_visible_answer_does_not_hide_it(self):
        world = self.world(answer="整理好了", more=[dict(id="late", kind="tool", state="ok")])
        world.news(lastItem="late", end="first", preview="整理好了").key(" ").settle()
        self.assertIn("整理好了", world.text())
        world.key("esc")
        self.assertFalse(world.desk.row("w1:rev")["unread"])

    def test_only_successful_edits_count_as_changed_files(self):
        def edit(ident, state, path):
            return dict(id=ident, kind="edit", state=state, files=[dict(path=path)])
        world = self.open(answer="完成", more=[edit("e2", "cancelled", "a"), edit("e3", "failed", "a"),
                                               edit("e4", "running", "b")])
        self.assertIn("3 次修改未完成", world.text())
        self.assertNotIn("3 步，改了", world.text())
        world.client.talks["term_rev"]["items"] += [
            edit("e5", "ok", "a"), edit("e6", "ok", "a"), dict(id="e7", kind="edit", files=[dict(path="c")])]
        world.news()
        self.assertIn("6 步，改了 2 个文件，3 次修改未完成", world.text())

    def test_the_list_behind_it_stays(self):
        world = self.world().key("/", "审", "tab")
        self.assertEqual([p["pane_id"] for p in world.desk.filtered()], ["w1:rev"])
        world.key(" ").settle()
        world.key("esc")
        self.assertEqual((world.desk.query, len(world.desk.filtered())), ("审", 1))

    def test_extended_esc_and_ctrl_c_right_after_closing_talk(self):
        for follow in (b"\x1b[27u", b"\x1b[99;5u"):
            for stuck in (False, True):
                with self.subTest(follow=follow, stuck=stuck):
                    world = self.world().key("/", "审", "tab")
                    self.assertEqual(world.desk.query, "审")
                    world.key(" ").settle()
                    if stuck:
                        world.pipe.stuck = True
                    later(.7)
                    world.turn(b"\x1b[27u")
                    self.assertFalse(world.desk.view)
                    later(.02)
                    world.turn(follow)
                    if stuck:
                        world.pipe.stuck = False
                        world.turn()
                    self.assertEqual(world.desk.query, "", "second extended Esc/Ctrl+C still clears home filter")


class Live(Case):
    def rows(self, **more):
        return [session("job", "codex", "优化搜索", "atlas", "working", 12, activity="正在跑 tests/search") | more, *quiet()]

    def test_the_line_of_what_it_does_now(self):
        for size in SIZES:
            world = self.open(*size, tid="job", rows=self.rows(), turn="working", lines=["217 / 380 passed"])
            self.assertIn("正在跑 tests/search", world.text(), size)
            self.assertIn("217 / 380", world.text(), size)
            world.client.talks["term_job"]["lines"] = ["Working (12s · esc to interrupt)"]
            world.client.changed = True
            self.assertIn("Working (12s)", world.turn().turn().text(), size)
            self.assertTrue(world.desk.last.spins)
            world.client.talks["term_job"]["lines"] = ["218 / 380 passed"]
            world.client.changed = True
            self.assertIn("218 / 380", world.turn().turn().text())

    def test_what_is_read_never_moves(self):
        """While it works, new steps and messages come below. The row under the eyes stays where it is."""
        rng = random.Random(3)
        for size in SIZES:
            for scroll in (0, 5, -3):
                world = self.open(*size, tid="job", rows=self.rows(), turn="working", lines=[],
                                  answer="\n".join(f"第 {i} 行" for i in range(120)))
                world.wheel(scroll)
                page = self.page(world)
                items = world.client.talks["term_job"]["items"]
                view = lambda: self.view(world, 3)
                before = view()
                for i in range(12):
                    items.append(rng.choice([dict(id=f"n{i}", kind="tool", label="运行 rg"), dict(id=f"n{i}", kind="edit", files=[dict(path="a.py")])]))
                    world.client.talks["term_job"].update(items=list(items), lines=[f"step {i}"]*rng.randrange(2))
                    world.client.changed = True
                    world.turn().turn()
                    self.assertEqual(view(), before, (size, scroll, i))
                items.append(dict(id="new", kind="assistant", text="另一段新的回答。"))
                world.client.talks["term_job"].update(items=list(items), turn="idle")
                world.sessions[0].update(state="done", activity="")
                world.client.changed = True
                world.turn().turn()
                if scroll:
                    self.assertEqual(view(), before, "the reader is not taken away")
                    self.assertIn("有新内容", world.text())
                    world.click("bottom").settle()
                self.assertIn("另一段新的回答", world.text())

    def test_the_end_of_the_work_moves_nothing(self):
        world = self.open(tid="job", rows=self.rows(), turn="working")
        before = self.view(world)
        world.client.talks["term_job"].update(turn="idle")
        world.sessions[0].update(state="done", activity="")
        world.client.changed = True
        world.turn().turn()
        self.assertEqual(self.view(world), before)

    def test_nothing_happens_nothing_is_drawn(self):
        for rows, tid in ((quiet(), "rev"), (self.rows(), "job")):
            world = self.open(tid=tid, rows=rows)
            world.desk.sky.calm = True
            world.settle()
            world.output = ""
            wakes = 0
            for _ in range(60):
                later(.25)
                world.turn()
                wakes += world.wake-Clock.t > .3
            self.assertEqual(world.output, "")
        self.assertGreater(wakes, 30)

    def test_it_is_followed_only_while_the_tab_is_open(self):
        world = self.open()
        self.assertEqual((world.client.watched, world.client.whole), ("term_rev", True))
        world.turn(b"\x1b[O").settle()
        self.assertEqual(world.client.watched, "term_rev", "it can be read beside another window")
        world.key("好")
        world.focused = "w1:dep"
        world.settle(1)
        self.assertIsNone(world.client.watched)
        world.focused = "w1:home"
        world.settle(1)
        self.assertEqual(world.desk.view, "")
        self.assertIn("草稿：好", world.text())

    def test_a_long_turn_without_the_question(self):
        world = self.world()
        world.client.talks["term_rev"] = dict(items=[dict(id="a", kind="assistant", text="做完了。")], more=True)
        self.assertIn("做完了", world.key(" ").settle().text())

    def test_leaving_talk_clears_keyboard_mode_at_once(self):
        # (a) Switching via Herdr watch to a pane not in self.s["panes"] yet (new tab or Fugato Live).
        world = self.open().key(*"草稿还在")
        self.assertTrue(world.screen.fields)
        world.listen()
        world.stream.read = lambda: ({"focus"}, [], "w1:brandnew")
        world.desk.herdr_news()
        self.assertFalse(world.screen.fields, "extended mode leaves at once for an unknown pane")
        self.assertFalse(world.desk.fields)
        self.assertEqual(world.desk.view, "")
        self.assertIsNone(world.desk.subpage)
        # Snapshot arrives for the new pane (or a companion omitted from panes), then returns to home.
        world.focused = "w1:brandnew"
        world.settle(.3)
        self.assertFalse(world.screen.fields)
        self.assertIsNone(world.desk.subpage)
        world.focused = "w1:home"
        world.settle(.3)
        self.assertEqual(world.desk.view, "")
        self.assertIn("草稿：草稿还在", world.text())

        # (b) Switching via Herdr watch to an already-known pane does not wait for the 1s hidden throttle.
        world = self.open().key(*"留着")
        self.assertTrue(world.screen.fields)
        world.listen()
        world.stream.read = lambda: ({"focus"}, [], "w1:dep")
        world.desk.herdr_news()
        self.assertFalse(world.screen.fields, "no 1s delay before leaving extended mode")
        world.focused = "w1:home"
        world.settle(.3)
        self.assertEqual(world.desk.view, "")
        self.assertIn("草稿：留着", world.text())

        # (c) Leaving via Ctrl+O or empty Return flushes ESC[<u before focus() runs.
        for key in (b"\x0f", b"\r"):
            with self.subTest(key=key):
                world = self.open()
                if key == b"\x0f":
                    world.key(*"暂存")
                seen = []
                old_focus = desk_module.focus
                desk_module.focus = lambda pid: (seen.append((pid, world.screen.fields, world.desk.fields)), old_focus(pid))
                later(.7)
                world.turn(key).turn()
                self.assertEqual(seen, [("w1:rev", False, False)], "ESC[<u flushed before focus")
                if key == b"\x0f":
                    self.assertEqual(world.desk.talks.notes["term_rev"].text, "暂存")

        # (d) Closing the page via Esc queues ESC[<u even while a previous frame is still landing.
        world = self.open()
        self.assertTrue(world.screen.fields)
        world.pipe.stuck = True
        world.desk.landing = world.desk.last
        world.turn(b"\x1b[27u")
        self.assertFalse(world.desk.fields)
        self.assertIn("\x1b[<u", world.pipe.left)
        world.pipe.stuck = False
        world.turn()
        self.assertFalse(world.screen.fields)

    def test_sigterm_and_sighup_restore_terminal(self):
        desk_path = str(Path(__file__).resolve().parents[1] / "desk" / "desk.py")
        desk_dir = str(Path(__file__).resolve().parents[1] / "desk")
        teardown = (b"\x1b[0 q", b"\x1b[?2004l", b"\x1b[?1004l", b"\x1b[?1006l",
                    b"\x1b[?1000l", b"\x1b[?7h", b"\x1b[?25h", b"\x1b[?1049l")
        for sig in (signal.SIGTERM, signal.SIGHUP):
            for with_fields in (False, True):
                with self.subTest(sig=sig.name, with_fields=with_fields), tempfile.TemporaryDirectory() as td:
                    home = Path(td)
                    (home / "ghostty").mkdir()
                    master, slave = pty.openpty()
                    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
                    env = dict(PATH="/usr/bin:/bin", HOME=str(home), LANG="en_US.UTF-8", TERM="xterm-256color",
                               HERDR_LINK_CLAUDE=str(home / "no-c"), HERDR_LINK_CODEX=str(home / "no-x"),
                               HERDR_LINK_AGY=str(home / "no-a"), HERDR_LINK_CODEX_ROOTS=str(home / "no-r"),
                               HERDR_BIN=str(home / "no-cli"), HERDR_SOCKET_PATH=str(home / "no-sock"),
                               HERDR_PANE_ID="w1:home", HERDR_DESK_BRIDGE=str(home / "no-bridge"),
                               HERDR_DESK_STATE=str(home / "state"), HERDR_GHOSTTY=str(home / "ghostty"))
                    if with_fields:
                        code = f"import sys; sys.path.insert(0, {desk_dir!r}); import desk; d = desk.Desk(); d.fields = True; d.run()"
                        cmd = [sys.executable, "-I", "-B", "-c", code]
                    else:
                        cmd = [sys.executable, "-I", "-B", desk_path, "page"]
                    proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=subprocess.PIPE,
                                            env=env, start_new_session=True,
                                            preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))
                    try:
                        out = bytearray()
                        deadline = fakes.REAL() + 5.0
                        while fakes.REAL() < deadline and b"\x1b[?2026l" not in out:
                            if select.select([master], [], [], .05)[0]:
                                out += os.read(master, 65536)
                        self.assertIn(b"\x1b[?1049h", out)
                        self.assertFalse(termios.tcgetattr(slave)[3] & termios.ICANON, "raw mode active")
                        proc.send_signal(sig)
                        deadline = fakes.REAL() + 5.0
                        while proc.poll() is None and fakes.REAL() < deadline:
                            if select.select([master], [], [], .05)[0]:
                                out += os.read(master, 65536)
                        rc = proc.wait(1)
                        end = fakes.REAL() + .2
                        while fakes.REAL() < end:
                            if select.select([master], [], [], .05)[0]:
                                out += os.read(master, 65536)
                            else:
                                break
                        self.assertEqual(rc, 0, proc.stderr.read().decode())
                        for seq in teardown:
                            self.assertIn(seq, out, (sig.name, seq))
                        if with_fields:
                            self.assertIn(b"\x1b[<u", out, sig.name)
                        flags = termios.tcgetattr(slave)[3]
                        self.assertTrue(flags & termios.ICANON and flags & termios.ECHO, "cooked mode restored")
                    finally:
                        if proc.poll() is None:
                            proc.send_signal(signal.SIGKILL)
                            proc.wait()
                        os.close(master)
                        os.close(slave)
                        proc.stderr.close()

    def test_scrolled_to_the_bottom_still_stays_under_the_eyes(self):
        answer = "\n".join(f"第 {i} 行" for i in range(30))
        for how in ("wheel", "down", "pagedown", "space"):
            with self.subTest(how=how):
                world = self.open(116, 30, tid="job", rows=self.rows(), turn="working", lines=[], answer=answer)
                page = self.page(world)
                last = max(0, page.total - page.room)
                self.assertGreater(last, 0)
                if how == "wheel":
                    world.wheel(20)
                elif how == "down":
                    for _ in range(last + 2):
                        world.key("down")
                elif how == "pagedown":
                    for _ in range(4):
                        world.key("pagedown")
                else:
                    for _ in range(4):
                        world.key(" ")
                self.assertEqual(page.top, last)
                before = self.view(world)
                items = world.client.talks["term_job"]["items"]
                # (a) Appending steps keeps the bottom lines still.
                items.append(dict(id="s1", kind="tool", label="运行 rg"))
                world.client.talks["term_job"].update(items=list(items))
                world.client.changed = True
                world.turn().turn()
                self.assertEqual(self.view(world), before, "appending steps must not shift")
                # (b) Adding a reply line shrinks room without shifting the top lines under the eyes.
                world.key("甲")
                self.press(world, "newline")
                self.assertEqual(self.view(world), before[:len(self.view(world))], "growing reply box must not shift")
                world.turn(b"\x15").turn().turn(b"\x15").turn()
                # (c) A new assistant message does not jump away; clicking bottom does.
                items.append(dict(id="a2", kind="assistant", text="全新的第二段回答。"))
                world.client.talks["term_job"].update(items=list(items), turn="idle")
                world.sessions[0].update(state="done", activity="")
                world.client.changed = True
                world.turn().turn()
                self.assertEqual(self.view(world), before, "new answer must not jump away")
                self.assertIn("有新内容", world.text())
                world.click("bottom").settle()
                self.assertIn("全新的第二段回答", world.text())

        # Pressing End does follow the end and a new answer.
        world = self.open(116, 30, tid="job", rows=self.rows(), turn="working", lines=[], answer=answer)
        self.press(world, "end")
        page = self.page(world)
        items = world.client.talks["term_job"]["items"]
        items.append(dict(id="s1", kind="tool", label="运行 rg"))
        world.client.talks["term_job"].update(items=list(items))
        world.client.changed = True
        world.turn().turn()
        self.assertEqual(page.top, page.total - page.room, "End follows appended steps")
        items.append(dict(id="a2", kind="assistant", text="自动跟上的新回答。"))
        world.client.talks["term_job"].update(items=list(items), turn="idle")
        world.sessions[0].update(state="done", activity="")
        world.client.changed = True
        world.turn().turn()
        self.assertIn("自动跟上的新回答", world.text())

    def test_incomplete_long_turn_and_older_page_never_jump(self):
        # (a) BridgeClient holds talk publication while feed.before is in flight.
        client = bridge_client.BridgeClient.__new__(bridge_client.BridgeClient)
        client._reset("term_long")
        client._wanted = "term_long"
        client._all = True
        client._live = True
        client._sessions = []
        client._usage = []
        client._pending = {}
        client._recover = {}
        client._output = deque()
        client._notify = lambda: None
        published = []
        orig_publish = bridge_client.BridgeClient._publish
        def track(conn):
            orig_publish(client, conn)
            client._talk = client._latest[4]
            published.append(client._talk)
        client._publish = track

        first_page = ([dict(id=f"t{i}", kind="tool", label="run") for i in range(198)]
                      + [dict(id="a1", kind="assistant", text="完整回答"),
                         dict(id="u2", kind="user", text="追问一句")])
        client._receive(1, dict(type="feed.snapshot", conn=1, id="term_long", gen="g1", items=first_page, hasMore=True))
        self.assertIsNotNone(client._page, "asked for older page")
        self.assertIsNone(client.talk("term_long"), "incomplete first page is held back")
        req = json.loads(client._output[0][0])
        self.assertEqual(req["type"], "feed.before")
        # A delta while paging stays held.
        client._receive(1, dict(type="feed.delta", conn=1, id="term_long", gen="g1", items=[dict(id="t198", kind="tool")], turn="working"))
        self.assertIsNone(client.talk("term_long"))
        # Once the older page brings u1, the complete talk publishes once.
        client._receive(1, dict(type="feed.page", conn=1, id="term_long", gen="g1", nonce=req["nonce"],
                                items=[dict(id="u1", kind="user", text="最初问题"), dict(id="t_old", kind="tool")], hasMore=False))
        self.assertIsNone(client._page)
        got = client.talk("term_long")
        self.assertIsNotNone(got)
        self.assertEqual(prose.answered(got["items"]), 0)
        self.assertTrue(all(p is None for p in published[:-1]))

        # An error for feed.before clears _page so talk never hangs.
        client._receive(1, dict(type="feed.snapshot", conn=1, id="term_long", gen="g2", items=first_page, hasMore=True))
        nonce = client._page
        self.assertIsNone(client.talk("term_long"))
        client._receive(1, dict(type="error", conn=1, nonce=nonce, code="gone", message="gone"))
        self.assertIsNone(client._page)
        self.assertIsNotNone(client.talk("term_long"))

        # (b) Even past OLDER pages (no u1 in items), a trailing unanswered u2 never hides an earlier answer.
        for tail in ((), (dict(id="t200", kind="tool", label="rg"),)):
            with self.subTest(tail=bool(tail)):
                world = self.world()
                world.client.talks["term_rev"] = dict(
                    items=[dict(id=f"t{i}", kind="tool") for i in range(10)]
                          + [dict(id="a1", kind="assistant", text="长轮次的回答"),
                             dict(id="u2", kind="user", text="追问一句"), *tail],
                    more=True)
                text = world.key(" ").settle().text()
                self.assertIn("长轮次的回答", text)
                self.assertNotIn("还没有回答", text)

        # (c) Prepending older steps while anchored on the leading step group does not jump to the top.
        world = self.world()
        long_ans = "\n".join(f"正文第 {i} 行" for i in range(50))
        items = [dict(id=f"t{i}", kind="tool") for i in range(100, 111)] + [dict(id="a1", kind="assistant", text=long_ans)]
        world.client.talks["term_rev"] = dict(items=list(items), more=True)
        world.key(" ").settle()
        self.press(world, "home")
        self.assertIn("11 步", self.view(world)[0])
        older = [dict(id="u1", kind="user", text="原问题"), dict(id="a0", kind="assistant", text="开场白")] + [
            dict(id=f"t{i}", kind="tool") for i in range(100)]
        world.client.talks["term_rev"] = dict(items=older + items, more=False)
        world.client.changed = True
        world.turn().turn()
        self.assertIn("111 步", self.view(world)[0], "stayed on the step group instead of jumping to a0")
        self.assertNotIn("开场白", self.view(world)[0])


class Reply(Case):
    def test_upgrade_sees_only_the_presence_of_unsent_replies(self):
        world = self.open()
        desk = world.desk
        flag = Path(os.environ["HERDR_DESK_STATE"]) / f"replies-{os.getpid()}"
        desk.publish_replies()
        self.assertEqual(flag.read_bytes(), b"0")
        world.key(*"写了一半", "esc")
        desk.publish_replies()
        self.assertEqual(flag.read_bytes(), b"1")
        world.key(" ").settle().key("enter")
        desk.publish_replies()
        self.assertEqual(flag.read_bytes(), b"1")
        self.result(world, "done")
        desk.publish_replies()
        self.assertEqual(flag.read_bytes(), b"0")
        desk.write_drafts["other"] = "留在另一道题里"
        desk.publish_replies()
        self.assertEqual(flag.read_bytes(), b"1")

    def key_of(self, world, tid="rev"):
        return next(c["key"] for c in world.client.sessions if c["id"] == "term_"+tid)

    def test_a_reply_goes_to_the_conversation_in_the_heading(self):
        for size in SIZES:
            world = self.open(*size)
            self.assertIn("回复 Claude Code", world.text())
            self.assertTrue(world.desk.last.cursor)
            world.key(*"留在正文")
            self.assertIn("留在正文", world.text())
            world.key("enter")
            self.assertEqual(world.replies()[0][:5], ("send", "term_rev", "claude", self.key_of(world), "留在正文"))
            self.assertIn("正在送", world.text())
            self.assertFalse(world.calls)
            self.result(world, "done")
            self.assertIn("送到了", world.text())
            self.assertEqual(self.page(world).note.text, "")
            # The record names the message. It stands there once.
            nonce = world.replies()[0][-1].nonce = "nonce-0001"
            world.client.talks["term_rev"]["items"].append(dict(id="u9", kind="user", text="留在正文", nonce=nonce))
            world.client.changed = True
            text = world.turn().turn().text()
            self.assertNotIn("送到了", text)
            self.assertEqual(text.count("留在正文"), 1, size)
            self.assertEqual(len(world.replies()), 1)

    def test_several_lines_and_the_clipboard(self):
        for size in SIZES:
            world = self.open(*size)
            world.paste("第一行：谢谢他\r\n第二行\t讲结论")
            world.turn(b"\x1b\r").turn()                                # Option and Return
            world.turn(b"\n").turn()                                    # Ctrl J
            world.turn(b"\x1b[13;2u").turn().key("第", "三")            # Shift and Return, as a terminal can report it
            text = "第一行：谢谢他\n第二行    讲结论\n\n\n第三"
            self.assertEqual(self.page(world).note.text, text)
            self.assertFalse(world.replies(), "nothing but Return sends")
            for line in ("第一行：谢谢他", "第二行    讲结论", "第三"):
                self.assertIn(line, world.text(), size)
            world.key("enter")
            self.assertEqual(world.replies()[0][4], text)

    def test_letters_are_text(self):
        world = self.open()
        world.key(*"qynwcagt?/,1")
        self.assertEqual(self.page(world).note.text, "qynwcagt?/,1")
        self.assertFalse(world.client.sent or world.calls)
        self.assertEqual(world.desk.view, "talk")

    def test_a_draft_is_seen_in_every_list(self):
        for size in SIZES:
            world = self.open(*size).key(*"写了一半", "esc")
            self.assertIn("草稿", world.text(), size)

    def test_the_draft_stays_with_its_session(self):
        world = self.open().key(*"写了一半", "esc")
        self.assertIn("草稿：写了一半", world.text())
        world.client.talks["term_dep"] = talk("依赖已换掉。")
        self.pick(world, "dep")
        world.key(" ").settle()
        self.assertNotIn("写了一半", world.desk.subpage.note.text)
        world.key("别", "esc")
        self.pick(world, "rev")
        world.key(" ").settle()
        self.assertEqual(self.page(world).note.text, "写了一半")
        world.key("。", "enter")
        self.assertEqual(world.replies()[0][1:5:3], ("term_rev", "写了一半。"))
        world.key("esc")
        self.result(world, "done")
        self.assertNotIn("写了一半", world.text())
        self.assertIn("草稿：别", world.text())

    def test_refusals_are_said_and_nothing_is_lost(self):
        for code, words in (("changed", "另一个对话"), ("draft", "输入框里有没发出的字"), ("prompt_pending", "等你回答"), ("busy", "正忙"),
                            ("unavailable", "看不清"), ("offline", "连接断开"), ("gone", "已经关闭"), ("odd", "桥说的话")):
            for size in ((58, 25), (80, 24), (160, 44)):
                with self.subTest(code=code, size=size):
                    world = self.open(*size).paste("第一行\n第二行").key("enter")
                    self.result(world, "rejected", code, "桥说的话")
                    self.assertIn(words, bare(world.text()))
                    self.assertNotIn("…", "".join(self.said(world)), "the whole reason")
                    self.assertIn("第一行", world.text())
                    self.assertEqual(self.page(world).note.text, "第一行\n第二行")
                    self.assertEqual(len(world.replies()), 1, "never again by itself")
                    world.settle(3)
                    self.assertEqual(len(world.replies()), 1)
                    self.assertIn(words, bare(world.text()), "it does not go away unread")
                    world.key("enter")
                    self.assertEqual([r[4] for r in world.replies()], ["第一行\n第二行"]*2)

    def test_what_was_written_meanwhile_stays_too(self):
        world = self.open().key("甲", "enter", "乙")
        self.assertEqual(self.page(world).note.text, "乙")
        world.key("enter")
        self.assertEqual(len(world.replies()), 1, "one after the other")
        self.assertIn("上一条还在送", world.text())
        self.result(world, "rejected", "busy")
        self.assertEqual(self.page(world).note.text, "乙")

    def test_a_failed_reply_waits_beside_the_next_draft(self):
        for state, words in (("rejected", "上一条没发出：甲 第一行"), ("unknown", "上一条不确定有没有发出，先看一眼终端：甲 第一行")):
            world = self.open().paste("甲\n第一行").key("enter").paste("乙\n第二行").key("left")
            self.result(world, state, "busy")
            note = self.page(world).note
            self.assertEqual((note.text, note.at), ("乙\n第二行", 4))
            self.assertIn(words, world.text())
            world.key("esc", " ").settle().key("enter")
            self.assertEqual([r[4] for r in world.replies()], ["甲\n第一行", "乙\n第二行"])
            self.assertEqual(note.text, "甲\n第一行")
            self.assertIn("不确定" if state == "unknown" else "正忙", world.text())
            self.result(world, "rejected", "offline")
            self.assertIn("上一条没发出：乙 第二行", world.text())
            world.key("clearline", "back", "back")
            self.assertEqual(note.text, "乙\n第二行")
            self.assertEqual(len(world.replies()), 2)

    def test_a_late_receipt_only_removes_its_own_draft(self):
        for kept in (True, False):
            world = self.open().key("甲", "enter")
            if kept:
                world.paste("甲\n乙")
            self.result(world, "unknown")
            if not kept:
                world.paste("\n乙")
            ticket = world.replies()[0][-1]
            ticket.nonce = "late"
            world.client.talks["term_rev"]["items"].append(dict(id="u2", kind="user", text="甲", nonce=ticket.nonce))
            world.news()
            self.assertEqual(self.page(world).note.text, "甲\n乙")
            self.assertNotIn("不确定", world.text())
            world.key("enter")
            self.assertEqual([r[4] for r in world.replies()], ["甲", "甲\n乙"])
            self.assertEqual(self.page(world).note.text, "")

    def test_clearing_an_identical_next_draft_still_restores_the_warning(self):
        world = self.open().key("甲", "enter", "甲")
        self.result(world, "unknown").key("back")
        self.assertEqual(self.page(world).note.text, "甲")
        self.assertIn("再按↵会再发一次", bare(world.text()))
        self.assertNotIn("上一条不确定", world.text())

    def test_an_unknown_result_is_never_called_sent_or_lost(self):
        for size in SIZES:
            world = self.open(*size).key("甲", "enter")
            self.assertIn("再按↵会再发一次", bare("".join(self.said(self.result(world, "unknown")))), size)
        world = self.open().key("甲", "enter")
        self.result(world, "unknown")
        self.assertIn("不确定有没有送到", world.text())
        self.assertEqual((self.page(world).note.text, len(world.replies())), ("甲", 1))
        world.settle(5)
        # The record shows that it did arrive after all.
        world.replies()[0][-1].nonce = "nonce-0002"
        world.client.talks["term_rev"]["items"].append(dict(id="u9", kind="user", text="甲", nonce="nonce-0002"))
        world.client.changed = True
        world.turn().turn()
        self.assertEqual(self.page(world).note.text, "")
        self.assertNotIn("不确定", world.text())
        # The same when only its result was late, and what was added since stays.
        world.settle(1).key("乙", "enter")
        self.result(world, "unknown")
        world.settle(1).key("丙")
        self.assertEqual(self.page(world).note.text, "乙丙")
        self.result(world, "done")
        self.assertEqual(self.page(world).note.text, "乙丙", "a changed text is not taken away")
        self.assertIn("其实送到了", world.text())

    def test_the_wait_is_explained(self):
        world = self.open().key("甲", "enter")
        world.replies()[0][-1].message = "正在等输入框就绪。"
        world.client.changed = True
        self.assertIn("正在等输入框就绪", world.turn().turn().text())

    def test_a_result_for_nobody_is_told_on_the_home(self):
        for size in SIZES:
            world = self.open(*size).key("甲", "enter", "esc")
            self.result(world, "rejected", "draft")
            self.assertIn("输入框里有没", world.text(), size)
            self.assertIn("回复审稿", world.text())
            world.settle(20)
            self.assertIn("输入框里有没", world.text())
            self.pick(world, "rev")
            world.key(" ").settle()
            self.assertEqual(self.page(world).note.text, "甲")
            self.assertFalse(world.desk.outcomes, "it was read")

    def test_return_that_is_held_or_typed_too_early(self):
        world = self.open()
        world.turn("好的\r".encode()).turn()
        self.assertFalse(world.replies(), "it came with text, as an unmarked paste does")
        self.assertEqual(self.page(world).note.text, "好的")
        later(.7)
        for _ in range(30):
            world.turn(b"\r")
            later(.03)
        self.assertEqual(len(world.replies()), 1)
        self.assertFalse(world.calls, "and the key that has sent it does not open the session")
        world = self.world()
        later(1)
        world.turn(b" ").turn(b"a").turn(b"\r").turn()
        self.assertFalse(world.replies(), "whom it goes to has to be in view first")

    def test_fast_typing_is_not_held_up(self):
        world = self.open()
        later(.4)
        for letter in ("o", "k"):
            later(.05)
            world.turn(letter.encode())
        later(.05)
        world.turn(b"\r").turn()
        self.assertEqual([r[4] for r in world.replies()], ["ok"])

    def test_return_without_text_opens_the_session(self):
        world = self.open().key("enter")
        self.assertEqual(world.calls, [("focus", "w1:rev")])
        world = self.open().key(*"写了")
        world.turn(b"\x0f").turn()
        self.assertEqual(world.calls, [("focus", "w1:rev")])
        self.assertEqual(world.desk.talks.notes["term_rev"].text, "写了")

    def test_another_conversation_in_the_same_window(self):
        world = self.open().key(*"接着写")
        old = self.key_of(world)
        row = next(r for r in world.sessions if r["id"] == "term_rev")
        row.update(key="key-other", preview="")
        world.client.talks["term_rev"] = talk("新对话里的回答。", "新的问题")
        world.client.changed = True
        world.desk.next = 0
        world.turn(b"\r").turn()
        self.assertFalse(world.replies(), "not in the round in which it changed")
        world.settle(3)
        self.assertIn("之前那个对话", world.text())
        self.assertIn("新对话里的回答", world.text())
        self.assertEqual(self.page(world).note.text, "接着写")
        world.key("enter")
        self.assertEqual(len(world.replies()), 1)
        self.assertNotEqual(world.replies()[0][3], old)
        self.assertEqual(world.replies()[0][3], self.key_of(world))

    def test_the_first_key_of_a_new_conversation(self):
        """Before an assistant has named its conversation the bridge has a key of its own for it."""
        world = self.open().key(*"接着写")
        page = self.page(world)
        card = world.desk.row("w1:rev")["card"]
        card.update(was=card["key"], key="f"*64)
        page.look()
        self.assertFalse(page.moved())
        self.assertEqual((page.key, page.note.key), ("f"*64, "f"*64))
        self.assertTrue(page.items, "it is the same text")

    def test_a_question_comes_first(self):
        rows = busy()
        for size in SIZES:
            world = self.open(*size, tid="seg", rows=busy()).key("好")
            self.assertIn("两种都能跑通", world.text(), size)
            self.assertRegex("".join(self.said(world)), "按 Esc 回去回答|先回去答")
            world.key("enter")
            self.assertFalse(world.client.sent)
            self.assertIn("它在等你回答", world.text())
            self.assertEqual(self.page(world).note.text, "好")
            world.key("esc")
            self.assertEqual(world.desk.picked, "w1:seg")
        rows[1]["prompt"] = choose("文案用哪一版？", [("短的", ""), ("长的", "")], "opt", optional=True)
        world = self.open(tid="seg", rows=rows).key("好", "enter")
        self.assertEqual(len(world.replies()), 1, "one that can wait does not hold up a message")

    def test_nothing_answers_a_request_from_here(self):
        world = self.open(80, 24, tid="seg", rows=busy())
        world.key("y", "n", "right", "enter")
        self.assertFalse(world.client.sent)
        world.turn(b"\x1b")
        later(.02)
        world.turn().turn(b"y").turn()
        self.assertFalse(world.client.sent, "nor does a letter that is still held")
        world.key("y")
        self.assertEqual(len(world.answers()), 1)

    def test_without_a_connection(self):
        world = self.open().key("甲")
        world.client.online = False
        world.client.changed = True
        world.turn().turn().key("enter")
        self.assertFalse(world.replies())
        self.assertIn("重新连接", world.text())
        self.assertIn("最后一句", world.text(), "what was read stays")
        world.client.online = world.client.changed = True
        world.settle(1).key("enter")
        self.assertEqual(len(world.replies()), 1)
        world = World(quiet(), 100, 30, client=False).settle(4)
        self.worlds.append(world)
        world.key(" ").settle()
        self.assertIn("现在读不到", world.text())
        world.key("甲", "enter")
        self.assertIn("基本状态", world.text())

    def test_the_session_closes(self):
        world = self.open().key("甲")
        world.sessions[:] = [r for r in world.sessions if r["id"] != "term_rev"]
        world.client.changed = True
        world.settle(1).key("enter")
        self.assertFalse(world.replies())
        self.assertIn("已经关闭", world.text())
        self.assertIn("甲", world.text())
        world.key("esc")
        self.assertFalse(world.desk.view)

    def test_the_assistant_ends_and_leaves_a_shell(self):
        for size in SIZES:
            world = self.open(*size).key("甲")
            next(r for r in world.sessions if r["id"] == "term_rev").update(agent="shell", key="key-shell", state="shell", feed="none")
            world.client.talks["term_rev"] = dict(none="unsupported")
            world.client.changed = True
            world.settle(1).key("enter")
            self.assertFalse(world.client.sent, "nothing is ever typed into a shell")
            self.assertIn("只剩终端", world.text())
            self.assertIn("甲", world.text())

    def test_the_question_belongs_to_the_text_in_view(self):
        long = lambda name: "\n".join(f"{name} {i}" for i in range(60))
        world = self.open(answer=long("甲"))
        asked = lambda: next(row for row in world.text().split("\n") if "你  " in row)
        self.assertIn("把审稿人", asked())
        world.key("好", "enter")
        self.result(world, "done")
        world.replies()[0][-1].nonce = "nonce-0003"
        world.client.talks["term_rev"]["items"] += [dict(id="u2", kind="user", text="好", nonce="nonce-0003"), dict(id="a2", kind="assistant", text=long("乙"))]
        world.client.changed = True
        world.turn().turn()
        self.assertIn("乙 0", world.text(), "the new answer from its beginning")
        self.assertRegex(asked(), "你  好 ")
        world.wheel(-5)
        self.assertIn("把审稿人", asked())

    def test_too_much_text(self):
        world = self.open().key("甲")
        world.paste("字"*(BYTES//3+1))
        self.assertEqual(self.page(world).note.text, "甲")
        self.assertIn("内容太长", world.text())
        world.settle(4).paste("字"*(BYTES//3-1))
        self.assertEqual(len(self.page(world).note.text), BYTES//3)
        world.key("enter")
        self.assertEqual(len(world.replies()), 1)

    def test_a_paste_that_breaks_off(self):
        world = self.open()
        world.turn(b"\x1b[200~abc")
        later(2.5)
        world.turn().turn(b"\x1b")
        later(.6)
        world.turn().turn(b"\r").turn()
        self.assertFalse(world.replies() or world.calls)

    def test_the_terminal_reports_more_only_here(self):
        world = self.world()
        self.assertFalse(world.screen.fields)
        world.key(" ").settle()
        self.assertTrue(world.screen.fields)
        world.turn(b"\x1b[27u").turn()
        self.assertFalse(world.desk.view, "Escape in its long form")
        self.assertFalse(world.screen.fields)

    def test_a_resize_keeps_text_and_place(self):
        world = self.open(answer="\n".join(f"第 {i} 行" for i in range(200))).key(*"草稿")
        world.wheel(5)
        for size in SIZES+TIGHT:
            world.resize(*size)
            self.assertEqual(self.page(world).note.text, "草稿")
        world.resize(116, 30)
        self.assertIn("第 15 行", world.text())

    def test_delivered_and_never_named(self):
        world = self.open().key("甲", "enter")
        self.result(world, "done")
        world.settle(KEPT+1)
        self.assertNotIn("送到了", world.text())

    def test_another_conversation_comes_first_after_refusal(self):
        for state, code, old_words in (("rejected", "busy", "正忙"), ("rejected", "offline", "连接断开"),
                                       ("rejected", "draft", "输入框"), ("rejected", "expired", "等得太久"),
                                       ("rejected", "unavailable", "看不清"), ("unknown", "", "不确定")):
            for size in ((58, 25), (80, 24), (160, 44)):
                with self.subTest(state=state, code=code, size=size):
                    world = self.open(*size).key(*"写给旧对话", "enter")
                    self.result(world, state, code)
                    self.assertIn(old_words, bare("".join(self.said(world))))
                    row = next(r for r in world.sessions if r["id"] == "term_rev")
                    row.update(key="key-other", preview="")
                    world.client.talks["term_rev"] = talk("新对话里的回答。", "新问题")
                    world.client.changed = True
                    world.desk.next = 0
                    world.turn().turn()
                    status = bare("".join(self.said(world)))
                    self.assertIn("之前那个对话", status)
                    self.assertNotIn(old_words, status)
                    # Even a transient d.msg cannot hide the conversation-changed warning.
                    world.desk.notify("松开一秒再按", 2)
                    world.turn()
                    self.assertIn("之前那个对话", bare("".join(self.said(world))))
                    # Editing the draft keeps the warning (including after unknown/doubt) and deleting it leaves no old refusal.
                    world.key("补")
                    self.assertIn("之前那个对话", bare("".join(self.said(world))))
                    world.turn(b"\x15").turn()
                    self.assertEqual(self.page(world).note.text, "")
                    self.assertNotIn(old_words, bare("".join(self.said(world))))

        # consent counts only from the moment the warning is actually in view.
        world = self.open().key(*"写给旧对话", "enter")
        self.result(world, "rejected", "busy")
        old_key = self.key_of(world)
        world.pipe.stuck = True
        row = next(r for r in world.sessions if r["id"] == "term_rev")
        row.update(key="key-other", preview="")
        world.client.talks["term_rev"] = talk("新对话里的回答。", "新问题")
        world.client.changed = True
        world.desk.next = 0
        world.turn().turn()
        later(1.0)
        world.turn(b"\r").turn()
        self.assertEqual(len(world.replies()), 1, "cannot send before warning frame lands")
        world.pipe.stuck = False
        world.turn()
        self.assertIn("之前那个对话", bare("".join(self.said(world))))
        later(.1)
        world.turn(b"\r").turn()
        self.assertEqual(len(world.replies()), 1, "must wait STAND after warning is in view")
        self.assertIn("之前那个对话", bare("".join(self.said(world))))
        later(.7)
        world.turn(b"\r").turn()
        self.assertEqual(len(world.replies()), 2)
        self.assertNotEqual(world.replies()[-1][3], old_key)
        self.assertEqual(world.replies()[-1][3], self.key_of(world))

        # Refusal before change when TalkPage was closed and reopened on the new conversation.
        world = self.open().key(*"写给旧对话", "enter", "esc")
        self.result(world, "rejected", "busy")
        next(r for r in world.sessions if r["id"] == "term_rev").update(key="key-other", preview="")
        world.client.talks["term_rev"] = talk("新对话里的回答。", "新问题")
        world.client.changed = True
        world.settle(1)
        self.pick(world, "rev")
        world.key(" ").settle()
        status = bare("".join(self.said(world)))
        self.assertIn("之前那个对话", status)
        self.assertNotIn("正忙", status)
        world.turn(b"\x15").turn()
        self.assertNotIn("正忙", bare("".join(self.said(world))))

    def test_command_chords_do_not_send_or_type(self):
        world = self.open().key(*"第一行")
        self.press(world, "newline").key(*"第二行")
        for raw in (b"\x1b[13;9u", b"\x1b[122;9u", b"\x1b[120;9u", b"\x1b[115;9u", b"\x1b[122;10u",
                    b"\x1b[97;17u", b"\x1b[97;33u", b"\x1b[13;17u", b"\x1b[13;33u"):
            later(.7)
            world.turn(raw).turn()
        self.assertEqual(self.page(world).note.text, "第一行\n第二行")
        self.assertFalse(world.replies() or world.calls)
        later(.7)
        world.turn(b"\x1b[127;9u").turn()
        self.assertEqual(self.page(world).note.text, "第一行\n", "Command+Backspace clears the current line")

    def test_blank_draft_counts_as_empty(self):
        long_answer = "\n".join(f"第 {i} 行" for i in range(120))
        world = self.open(answer=long_answer)
        page = self.page(world)
        start = page.top
        # Two lines cleared with Ctrl+U used to leave "\n".
        world.key(*"第一行")
        self.press(world, "newline").key(*"第二行")
        world.turn(b"\x15").turn().key("up").turn(b"\x05").turn(b"\x15").turn()
        self.assertEqual(page.note.text, "")
        self.assertIn("回复 ", world.text())
        self.assertIn("空格 往下", world.text())
        world.key(" ")
        self.assertGreater(page.top, start, "Space pages down when cleared to blank")
        self.assertEqual(page.note.text, "")
        self.press(world, "end")
        self.assertEqual(page.top, page.total - page.room)
        self.press(world, "home")
        self.assertEqual(page.top, 0)

        # Pasting blanks onto an empty draft stays empty and Space still scrolls.
        world.paste("   \n\t  ")
        self.assertEqual(page.note.text, "")
        world.key(" ")
        self.assertGreater(page.top, 0)

        # Deleting non-space characters around a space leaves empty, not " ".
        world.key("a", " ", "left", "back")
        self.assertEqual(page.note.text, "")
        world.key("enter")
        self.assertEqual(world.calls, [("focus", "w1:rev")])
        self.assertEqual(world.desk.talks.notes["term_rev"].text, "")


class Anything(Case):
    def test_random(self):
        """Keys, clicks, pastes, news, results and resizes in any order. A message goes only to the conversation that
        the page shows and only once, no text disappears, and nothing breaks."""
        total = 0
        for seed in range(12):
            total += self.wander(random.Random(seed), seed)
        self.assertGreater(total, 60, "it does send something")

    def wander(self, rng, seed):
        world = self.world(rows=busy(), tid="rev")
        for tid in ("srch", "seg", "dep"):
            world.client.talks["term_"+tid] = talk()
        d, serial, kept = world.desk, 0, {}         # terminal -> what was typed and has not arrived anywhere
        send = world.client.send

        def sent(tid, agent, key, text):
            card = next(c for c in world.client.sessions if c["id"] == tid)
            self.assertEqual((agent, key), (card["agent"], card["key"]), (seed, step))
            self.assertEqual((d.subpage.tid, d.last.says[3]), (tid, key), "the frame in view said so")
            self.assertIn(op, ("enter", "click"))
            self.assertIn(d.row("w1:"+tid[5:])["state"], ("working", "done", "idle", "stopped"))
            self.assertEqual(text.strip("\n"), kept[tid].strip("\n"), (seed, step))
            return send(tid, agent, key, text)

        world.client.send = sent
        for step in range(400):
            later(rng.choice([.02, .3, .7, 1]))
            op = rng.choice(["type"]*6+["enter"]*9+["open"]*5+["ticket"]*6+["new"]*4+["move", "move", "wheel", "esc", "tab", "click", "paste", "erase",
                                                                                                "news", "news", "key", "resize", "online", "ask"])
            page = d.subpage if d.view == "talk" else None
            raw = b""
            if op == "type":
                raw = rng.choice(["中", "y", "n", "q", " ", "，"]).encode()
            elif op in ("open", "enter") and not page:
                raw = b" "
            elif op in ("enter", "esc", "tab"):
                raw = dict(enter=b"\r", esc=b"\x1b", tab=b"\t")[op]
            elif op == "move":
                raw = rng.choice([fakes.BYTES["up"], fakes.BYTES["left"], fakes.BYTES["right"], fakes.BYTES["pageup"], b"\x1b[H", b"\x1b[F"])
            elif op == "wheel":
                raw = b"\x1b[<65;9;9M"*rng.randrange(1, 4)
            elif op == "erase":
                raw = fakes.BYTES["back"]
            elif op == "paste":
                raw = b"\x1b[200~"+rng.choice(["一\n二", "y\r", "三"]).encode()+b"\x1b[201~"
            elif op == "click":
                x, y, w, h, act = rng.choice(d.last.hits or [(0, 0, 1, 1, "")])
                raw = f"\x1b[<0;{x+1};{y+1}M".encode() if page or act.startswith("talk") else b""
            elif op in ("news", "new", "key", "ask"):
                serial += 1
                row = rng.choice([r for r in world.sessions if r["id"] in world.client.talks])
                items = world.client.talks[row["id"]]["items"]
                if op == "key":
                    row["key"] = f"k{serial}"
                elif op == "ask":
                    row.update(state="needs_you", prompt=approve(f"make {serial}", tag=str(serial)))
                elif op == "new":
                    for row in [r for r in world.sessions if r["id"] in world.client.talks]:
                        row.pop("prompt", None)
                        row.update(state=rng.choice(["working", "done", "idle"]))
                else:
                    items = items+[rng.choice([dict(id=f"i{serial}", kind="tool"), dict(id=f"i{serial}", kind="assistant", text="又一段"),
                                               dict(id=f"i{serial}", kind="notice", notice="interrupted"), dict(id=f"i{serial}", kind="user", text="从手机写的")])]
                    world.client.talks[row["id"]] = dict(items=items[-30:], turn=rng.choice(["working", "idle"]), lines=["…"]*rng.randrange(2))
                world.client.changed = True
                d.next = 0
            elif op == "ticket":
                for *_, ticket in world.replies():
                    if ticket.state == "sending":
                        ticket.state, ticket.code = rng.choice(["done", "done", "rejected", "unknown"]), rng.choice(["", "draft", "changed"])
            elif op == "resize":
                world.size = rng.choice(SIZES+TIGHT[1:])
                world.screen, world.pipe.left = fakes.Screen(*world.size), ""
                d.resized()
            elif op == "online":
                world.client.online = rng.random() < .9
                world.client.changed = True
            before = {tid: n.text for tid, n in d.talks.notes.items()}
            count = len(world.replies())
            world.turn(raw)
            if raw == b"\x1b":
                later(.02)
            world.turn().turn()
            self.assertEqual(d.faults, [], (seed, step, op))
            self.whole(world)
            for tid, note in d.talks.notes.items():
                gone = [r for r in world.replies()[count:] if r[1] == tid]
                if op not in ("erase", "ticket") and not gone and note.text != before.get(tid, ""):
                    self.assertGreater(len(note.text), len(before.get(tid, "")), (seed, step, op))
                kept[tid] = note.text
        return len(world.replies())


class Editing(unittest.TestCase):
    def test_a_cursor_goes_through_every_text(self):
        """Compared with a plain list of characters."""
        rng, pieces = random.Random(8), ["中", "a", "b", " ", "，", "👍🏽", "é", "🇩🇪", "\n", "word", "👩‍💻"]
        for _ in range(150):
            note, model, at = Note(), [], 0
            for _ in range(60):
                act = rng.choice(["put"]*5+["back", "left", "right", "left", "right"])
                if act == "put":
                    piece = rng.choice(pieces)
                    for part in [piece] if piece != "word" else piece:
                        # A character that would join the one before it is one character.
                        if at and glyphs.width(model[at-1]+part) != glyphs.width(model[at-1])+glyphs.width(part) and part != "\n" != model[at-1]:
                            continue
                        note.put(part)
                        model.insert(at, part)
                        at += 1
                elif act == "back" and at:
                    note.cut(note.left(), note.at)
                    at -= 1
                    del model[at]
                elif act == "left" and at:
                    note.at, at = note.left(), at-1
                elif act == "right" and at < len(model):
                    note.at, at = note.right(), at+1
                self.assertEqual((note.text, note.at), ("".join(model), len("".join(model[:at]))))
                w = rng.randrange(4, 30)
                rows, (x, y) = note.rows(w)
                self.assertEqual("".join(note.text[a:b] for a, b, _ in rows), note.text.replace("\n", ""))
                self.assertTrue(all(sum(p[1] for p in part) <= w for _, _, part in rows))
                self.assertTrue(rows[y][0] <= note.at <= max(rows[y][1], rows[y][0]) and 0 <= x <= w)

    def test_words_lines_and_rows(self):
        note = Note()
        note.put("first second\n第三行 abc")
        note.cut(note.word(-1), note.at)
        self.assertEqual(note.text, "first second\n第三行 ")
        self.assertTrue(note.jump(40, -1))
        self.assertEqual(note.at, 7)
        self.assertFalse(note.jump(40, -1), "above it is the answer")
        self.assertTrue(note.jump(40, 1))
        self.assertEqual(note.text[:note.at], "first second\n第三行 ")
        note.put("\x1b[31m\x00\u2028x\ty\r")
        self.assertEqual(note.text, "first second\n第三行 [31m\nx    y\n")

    def test_keys_that_only_a_text_field_has(self):
        for raw, want in ((b"\n", "newline"), (b"\x1b[13;2u", "newline"), (b"\x1b[27;2;13~", "newline"), (b"\x1b[13u", "enter"), (b"\r", "enter"),
                          (b"\x1b[27u", "esc"), (b"\x1b[99;5u", "esc"), (b"\x1b[117;5u", "clearline"), (b"\x15", "clearline"), (b"\x01", "home"),
                          (b"\x1b[119;5u", "wordback"), (b"\x1b[Z", "backtab"), (b"\x1b[9;2u", "backtab"), (b"\x1b[127;3u", "wordback"),
                          (b"\x1b[111;5u", "ctrl-o"), (b"\x1b[97;69u", "home"), (b"\x1b[122;5u", None), (b"\x1b[57358u", None), (b"\x1b[104;5u", "back")):
            decoder = keys.Decoder(lambda: 0)
            decoder.fields = True
            self.assertEqual(decoder.feed(raw), [("key", want)] if want else [], raw)
        self.assertEqual(keys.Decoder(lambda: 0).feed(b"\n\x01\x1b[13;2u\x1b[Z"), [("key", "enter")], "elsewhere nothing has changed")

    def test_command_hyper_meta_chords(self):
        ignored = (b"\x1b[13;9u", b"\x1b[27;9;13~", b"\x1b[122;9u", b"\x1b[120;9u", b"\x1b[115;9u",
                   b"\x1b[122;10u", b"\x1b[99;9u", b"\x1b[97;9u", b"\x1b[27;9u", b"\x1b[9;9u",
                   b"\x1b[127;10u", b"\x1b[99;13u", b"\x1b[97;17u", b"\x1b[13;17u", b"\x1b[127;17u",
                   b"\x1b[97;33u", b"\x1b[13;33u", b"\x1b[127;33u",
                   b"\x1b[1;9A", b"\x1b[1;9D", b"\x1b[1;17B", b"\x1b[1;33C")
        for fields in (True, False):
            for raw in ignored:
                decoder = keys.Decoder(lambda: 0)
                decoder.fields = fields
                self.assertEqual(decoder.feed(raw), [], (fields, raw))
        for raw in (b"\x1b[127;9u", b"\x1b[127;73u", b"\x1b[27;9;127~"):
            decoder = keys.Decoder(lambda: 0)
            decoder.fields = True
            self.assertEqual(decoder.feed(raw), [("key", "clearline")], raw)
            decoder = keys.Decoder(lambda: 0)
            self.assertEqual(decoder.feed(raw), [], ("fields=False", raw))

    def test_extended_escape_after_closing_field(self):
        for raw in (b"\x1b[27u", b"\x1b[27;1u", b"\x1b[27;65u", b"\x1b[99;5u", b"\x1b[99;69u", b"\x1b[27;5;99~"):
            decoder = keys.Decoder(lambda: 0)
            self.assertEqual(decoder.feed(raw), [("key", "esc")], raw)
        for raw in (b"\x1b[13;2u", b"\x1b[121u", b"\x1b[13u", b"\x1b[27;9u", b"\x1b[99;13u"):
            decoder = keys.Decoder(lambda: 0)
            self.assertEqual(decoder.feed(raw), [], raw)


class Prose(unittest.TestCase):
    def plain(self, text, w=60):
        return ["".join(p[0] for p in row) for row in prose.rows(text, w)]

    def look(self, text, words, w=60):
        """(colour, bold) of these words."""
        return next(p[1:] for row in prose.rows(text, w) for p in row if words in p[0])

    def test_marks_become_looks(self):
        self.assertEqual(self.plain("## 标题\n\n**粗** 和 `code` 和 *斜* ~~旧~~ \\*星\\*"), ["标题", "粗 和 code 和 斜 旧 *星*"])
        self.assertEqual(self.look("# 标题", "标题"), (paint.INK, True))
        self.assertEqual(self.look("a **粗**", "粗"), (paint.INK, True))
        self.assertEqual(self.look("a `code`", "code"), (paint.ACCENT, False))
        self.assertEqual(self.look("***都要*** 和 **a*b**", "都要"), (paint.INK, True))
        self.assertEqual(self.plain("2 * 3 * 4，a*b*c，snake_case_name，__init__.py"), ["2 * 3 * 4，a*b*c，snake_case_name，__init__.py"])

    def test_a_text_for_somebody_else(self):
        text = '好了：\n:::writing{variant="email" id="1" subject="周\\"报\\""}\n**你好**\n```\n:::\n```\n:::\n要改吗？'
        self.assertEqual(self.plain(text), ["好了：", "", '周"报"', "你好", "▏ :::", "", "要改吗？"])
        self.assertEqual(self.look(text, "周"), (paint.INK, True))
        self.assertEqual(self.plain(":::writing\n甲\n:::"), ["甲"])
        for other in ("```\n:::writing\n:::\n```", ":::note\n甲\n:::"):
            self.assertIn(":::", "".join(self.plain(other)))

    def test_lists_hang(self):
        self.assertEqual(self.plain("- 一二三四五六七八\n  1. 甲\n- [x] 好\n- [ ] 没好", 12), ["• 一二三四五", "  六七八", "  1. 甲", "✓ 好", "○ 没好"])

    def test_links_stay_readable(self):
        self.assertEqual(self.plain("[文档](https://example.org/a_(b)) 和 https://example.org/x_y_z。"),
                         ["文档 https://example.org/a_(b) 和", "https://example.org/x_y_z。"])
        self.assertEqual(self.plain("[desk.py](/a/b/desk.py#L10) [这里](src/other.py#L4-L9) [https://a.org](https://a.org)"),
                         ["desk.py 这里 src/other.py:4 https://a.org"])
        self.assertEqual(self.look("见 https://example.org/x。", "https"), (paint.ACCENT, False))

    def test_code_is_exact(self):
        code = "def f(x):\n\treturn  x  # **not bold**\n\n"+"a"*90
        rows = self.plain("```python\n"+code+"\n```")
        self.assertEqual(rows[:3], ["▏ def f(x):", "▏     return  x  # **not bold**", "▏ "])
        self.assertTrue(rows[3].endswith("↩"))
        self.assertEqual("".join(r[2:].rstrip("↩") for r in rows[3:]), "a"*90)
        self.assertEqual(self.look("```diff\n+new\n-old\n```", "+new"), (paint.ADD, False))
        self.assertEqual(self.plain("```\nnever closed"), ["▏ never closed"])

    def test_tables(self):
        text = "| 名 | 值 |\n|---|--:|\n| 甲 | 1 |\n| 乙乙 | 22 |"
        rows = self.plain(text)
        self.assertEqual([rows[0].split(), rows[2].split(), rows[3].split()], [["名", "值"], ["甲", "1"], ["乙乙", "22"]])
        self.assertEqual(len({paint.width(r) for r in rows}), 1, "the right column ends in one line")
        long = "| 名 | 说明 |\n|---|---|\n| 甲 | "+"很长的说明"*12+" |"
        shown = self.plain(long, 40)
        self.assertTrue(all(paint.width(r) <= 40 for r in shown))
        self.assertEqual(bare("".join(shown)).count("很长的说明") >= 11, True)
        many = "|"+"|".join(f"列{i}" for i in range(12))+"|\n|"+"---|"*12+"\n|"+"|".join(f"值{i}" for i in range(12))+"|"
        self.assertIn("列11  值11", self.plain(many, 40))

    def test_nothing_is_lost_and_nothing_sticks_out(self):
        """Any text at any width: every letter and digit is there, in order."""
        rng = random.Random(5)
        parts = ["中文", "word", "，", " ", "  ", "\n", "\n\n", "- ", "1. ", "# ", "> ", "**", "`", "*", "_", "|", "```", "```py\n", "---\n", "[a](b)",
                 "https://x.org/y", "👍🏽", "\t", "~~", "<", "\\", "| a | b |\n|---|---|\n| c | d |\n", "x"*50, "é", "\u202e", "(", ")", "[", "]"]
        letters = lambda s: re.sub(r"[^\w]|_", "", unicodedata.normalize("NFC", s))
        for _ in range(2500):
            text = "".join(rng.choice(parts) for _ in range(rng.randrange(1, 40)))
            w = rng.randrange(20, 110)
            rows = prose.rows(text, w)
            self.assertTrue(all(sum(paint.width(p[0]) for p in row) <= w for row in rows), (text, w))
            if not re.search(r"\||```|~~~", text):         # what names a block of code is not text
                self.assertEqual(letters("".join("".join(p[0] for p in row) for row in rows)), letters(text), (text, w))

    def test_a_very_long_answer_is_quick(self):
        import timeit
        text = ("一段 **普通** 的话，带 `code` 和 [链接](https://example.org)。\n\n- 一条\n- 两条\n\n"*900)[:64*1024]
        for text in (text, "**a "*16000, "` `` "*13000, "|a"*32000, "[a]("*16000):      # and marks that never close
            self.assertLess(timeit.timeit(lambda: prose.rows(text, 90), number=1), 1.5)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
