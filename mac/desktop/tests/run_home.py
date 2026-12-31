"""The home on invented data: layout, reachability, answers, input, start-up. No Herdr, no bridge."""
import io
import json
import os
from pathlib import Path
import plistlib
import random
import re
import select
import socket
import sys
import tempfile
import threading
import unicodedata
import unittest
from unittest.mock import patch

import fakes
from fake_phone_link import FakeLink
from fakes import BYTES, Clock, World, approve, busy, choose, later, pile, quiet, session
import accounts
import asks
import desk as desk_module
import gate
import glyphs
import hands
import keys
import layout
import look
import paint
import phone_page
from qr import qr
import remote
import runtime
import sky

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"bridge/tests"))

SIZES = [(160, 44), (132, 40), (100, 30), (80, 24), (60, 20)]
ODD = [(131, 27), (132, 26), (122, 27), (76, 20), (66, 20), (90, 21), (200, 60), (240, 70), (61, 45), (110, 40)]
SCENES = dict(busy=busy, quiet=quiet, pile=pile, empty=list,
              crowd=lambda: [session(f"s{i}", random.Random(i).choice(["codex", "claude", "agy", "shell"]),
                                     f"会话 {i} 的一个相当长的名称 with English 👩‍💻", f"folder-{i % 7}",
                                     "working" if i % 3 else "idle", i) for i in range(40)],
              many=lambda: [session(f"r{i}", "claude", f"请求 {i}", "app", "needs_you", i, prompt=approve(f"make {i}", tag=str(i)))
                            for i in range(14)]+busy()[2:])
LONG = " && ".join(f"./step-{i} --option value" for i in range(60))
# What the home says in its own words. Everything else has to be on the screen as the bridge sent it.
TITLES = {"Bash command": "想运行", "Run this command?": "想运行", "Would you like to run the following command?": "想运行",
          "Would you like to make the following edits?": "想修改文件", "Accept this file edit?": "想修改文件",
          "Allow creation of this file?": "想新建文件", "Would you like to proceed?": "计划写好了",
          "Implement this plan?": "计划写好了"}
WORDS = {"Submit": "提交", "Next": "下一题", "Select": "选好了", "Submit answers": "提交回答", "Cancel": "取消", "Yes": "", "No": "",
         "Yes, proceed": "", "Yes, run command": "", "Yes, just this once": "", "Yes, accept this change": "",
         "Yes, allow creation": "", "No, cancel": "", "No, decline": "", "No, deny creation": "",
         "No, reject this change": "", "Approve": "", "Reject": ""}


def bare(text):
    return "".join(unicodedata.normalize("NFC", text).split())


def joined(screen):
    """The text of a screen, with every line that goes on behind a sign put together again."""
    out, goes_on = [], False
    for row in screen.split("\n"):
        row = row.translate(dict.fromkeys(map(ord, paint.ROUND), " ")).rstrip()     # the ends of a surface
        more = row.endswith("↩")
        row = row[:-1] if more else row
        if goes_on:
            out[-1] += row.lstrip()
        else:
            out.append(row)
        goes_on = more
    return "\n".join(out).replace("␣", " ")+"\n"


def bare_lines(text):
    """The words of a page without its line breaks and columns."""
    return re.sub(r"\n +", "", "\n"+text).replace("\n", "")


def card(world):
    """The words that the terminal shows where the card stands. Beside it there may be another column, and
    in its margin the small animal, whose pixels are no words."""
    page, rows = world.desk.last, world.screen.cells
    if page and page.proof and page.consent:
        x, y, w, h, _ = page.proof
        rows = [row[x:x+w] for row in rows[y:y+h]]
        rows = [[" " if i < 7 and c[0] in {"▀", "▄"} else c for i, c in enumerate(row)] for row in rows]
    return "\n".join("".join(c[0] for c in row) for row in rows)


def lost(prompt, screen):
    """The parts of a prompt that a screen does not show, with every blank. Written without looking at asks.py."""
    parts = []
    title = prompt["title"]
    edit = re.fullmatch(r"Do you want to (make this edit to|create) (.+)\?", title)
    parts.append(edit[2] if edit else TITLES.get(title, title))
    for k in ("detail", "note", "warning"):
        for line in (prompt.get(k) or "").split("\n"):
            parts.append(line.removeprefix("Environment: ") if k == "note" else line)
    diff = (prompt.get("diff") or "").split("\n")
    if diff[0].startswith("--- ") and len(diff) > 1 and diff[1].startswith("+++ "):
        names = [re.sub("^[ab]/", "", line[4:]) for line in diff[:2]]
        parts += names[1:] if names[0] in (names[1], "/dev/null") else names
        diff = diff[2:]
    parts += diff
    if prompt.get("step") not in (None, "", "1/1"):
        parts.append(prompt["step"])
    for o in prompt["options"]:
        parts.append(WORDS.get(o["label"], o["label"]))
        if o.get("hint") and (prompt["kind"] == "choice" or len(o["hint"]) > 9):
            parts.append(o["hint"])
    screen = joined(screen)
    return [part for part in parts if part.strip() and part not in screen]


def lum(c):
    def part(v):
        v /= 255
        return v/12.92 if v <= .03928 else ((v+.055)/1.055)**2.4
    r, g, b = (part(int(c[i:i+2], 16)) for i in (0, 2, 4))
    return .2126*r+.7152*g+.0722*b


def contrast(a, b):
    a, b = sorted((lum(a), lum(b)))
    return (b+.05)/(a+.05)


def real_prompts():
    import run_prompts
    from prompts import parse
    out = {}
    for key, screen in (run_prompts.SCREENS | run_prompts.LAB).items():
        got = parse(key[0], screen)
        if got:
            out[key] = dict(got.prompt, id="p"+str(len(out)), assurance="checked")
    return out


class Case(unittest.TestCase):
    def setUp(self):
        self.worlds = []

    def world(self, *args, **more):
        world = World(*args, **more)
        self.worlds.append(world)
        return world

    def tearDown(self):
        for world in self.worlds:
            self.assertEqual(world.desk.faults, [], "nothing went wrong unnoticed")

    def one(self, w=100, h=30, prompt=None, **more):
        rows = [r for r in busy() if r["id"] != "term_seg"]
        if prompt:
            rows[0]["prompt"] = prompt
        return self.world(rows, w, h, **more)

    def whole(self, world, note=""):
        """Rows are exactly as wide as the window and no wide character is cut in half."""
        page = world.desk.page
        w, h = world.size
        self.assertEqual((len(page.cells), {len(r) for r in page.cells}), (h, {w}), note)
        for y, row in enumerate(page.cells):
            for x, cell in enumerate(row):
                if cell[0] == "":
                    self.assertTrue(x and fakes.cells_of(row[x-1][0]) == 2 and row[x-1][1:] == cell[1:], (note, x, y))
                elif fakes.cells_of(cell[0]) == 2:
                    self.assertTrue(x+1 < w and row[x+1][0] == "", (note, x, y, cell[0]))
        # What the difference painter sent is what a terminal with its own idea of widths shows.
        self.assertEqual(world.screen.cells, world.desk.last.cells, note)
        for x, y, w_, h_, act in page.hits:
            self.assertTrue(0 <= x and 0 <= y and w_ > 0 and h_ > 0 and x+w_ <= w and y+h_ <= h, (note, act))
        for x, y in page.spins:
            self.assertTrue(0 <= x < w and 0 <= y < h, note)


class LiveUsage(Case):
    def test_quota_all_sizes_and_click(self):
        world = self.world(quiet())
        manager = world.desk.manager
        groups = manager.current("antigravity")["usage"]
        groups["secondaryGroups"] = [dict(name="Claude 和 GPT", remainingPercent=28)]
        for size in SIZES+ODD+[(40, 16), (30, 7), (80, 15), (54, 9)]:
            world.resize(*size)
            for value in ("72%", "55%", "28%"):
                self.assertIn(value, world.text(), size)
            self.whole(world, size)
            self.assertTrue(world.desk.page.offers("refresh"), size)
        world.resize(132, 40)
        self.assertIn("Gemini", world.text())
        self.assertIn("Claude 和 GPT", world.text())
        x,y = next((x,y) for x,y,w,h,act in world.desk.page.hits if act=="refresh" and w==8)
        self.assertEqual(world.desk.page.click(x+2,y), "refresh")
        for item in manager.rows:
            item["usage"]["remainingPercent"] = 100
        groups["secondaryGroups"][0]["remainingPercent"] = 99
        manager.refreshing.update(("codex", "agy"))
        for size in ((30, 7), (60, 20)):
            text = world.resize(*size).text()
            self.assertIn("正在刷新", text)
            self.assertIn("99%", text)
            self.assertEqual(text.count("100%"), 2)
            self.whole(world, size)
        manager.refreshing.clear()
        groups["secondaryGroups"][0]["remainingPercent"] = 100
        self.assertNotIn("Claude 和 GPT", world.resize(160, 44).text())
        with patch.object(world.desk, "refresh_usage") as refresh:
            world.click("refresh").key("f")
            self.assertEqual(refresh.call_count, 2)
        world.click("usage:"+manager.current("antigravity")["key"])
        self.assertEqual(world.desk.subpage.kind, 1)

    def test_refresh_is_background_only_while_visible_and_after_a_turn(self):
        world = self.world([session("job", "codex", "任务", "app", "working", 3)], focused="w1:job")
        d = world.desk
        d.usage_hands = {kind: fakes.Inline() for kind in ("codex", "agy")}
        with patch.object(desk_module.usage_live, "refresh", return_value=0) as refresh:
            world.settle(900)
            refresh.assert_not_called()
            world.focused = "w1:home"
            world.settle(1)
            self.assertCountEqual([c.args for c in refresh.call_args_list], [("codex", 300), ("agy", 300)])
            refresh.reset_mock()
            world.news(state="done")
            world.settle(19)
            refresh.assert_not_called()
            world.settle(2)
            refresh.assert_called_once_with("codex", 120)
            for hand in d.usage_hands.values():
                hand.stuck = True
            world.key("F")
            self.assertIn("正在刷新", world.text())
            self.assertIn("正在刷新", world.resize(60, 20).text())
            for hand in d.usage_hands.values():
                hand.release()
            world.settle()
            self.assertNotIn("正在刷新", world.text())
            self.assertCountEqual([c.args for c in refresh.call_args_list[1:]], [("codex", 10), ("agy", 10)])


class Layout(Case):
    def test_finished_crew_keeps_the_controls_clear(self):
        for w, h in ((60, 20), (80, 24), (160, 44)):
            rows = [session(str(i), "codex", f"任务 {i}", "fruit", "done", i) for i in range(40)]
            rows[-1].update(crew=dict(done=9))
            world = self.world(rows, w, h)
            world.client.crews[rows[-1]["id"]] = dict(workers=[dict(one, state="done") for one in fakes.workers()])
            world.key("up").settle()
            self.assertIn("任务 39", world.text())
            self.assertIn("还有", world.text())
            self.assertIn("按 ↵", world.text())
            bottom = {20: 17, 24: 19, 44: 41}[h]
            for _, y, _, height, action in world.desk.page.hits:
                if action.startswith(("go:", "pickrow:")):
                    self.assertLessEqual(y+height, bottom, (w, action))
            self.whole(world)

    def test_one_crew_row_includes_overflow(self):
        self.assertEqual(layout.crew_rows([1, 2, 3], 1), ([], 3))

    def test_board_marks_failed_and_stopped_workers(self):
        world = self.world([session("fruit", "agy", "收获", "test", "done", crew=dict(failed=1))])
        world.client.crews["term_fruit"] = dict(workers=[dict(one, state=state) for one, state in
                                                        zip(fakes.workers(), ("failed", "stopped"))])
        world.key("v").news().settle()
        for name, mark in zip((w["name"] for w in fakes.workers()), ("✗", "■")):
            self.assertIn(mark, next(line for line in world.text().splitlines() if name in line))

    def test_turn_outcomes_and_background_in_both_views(self):
        for outcome, word in (("failed", "没做完"), ("stopped", "已停止"), ("limit", "额度")):
            row = session("fruit", "codex", "收获", "test", "done", outcome=outcome,
                          turn="idle", fresh=True, background=2)
            world = self.world([row])
            for view in (0, 1):
                if view:
                    world.key("v")
                self.assertIn(word, world.text())
                self.assertIn("后台", world.text())
                self.assertNotIn("新结果", world.text())

    def test_short_outcome_in_small_terminal(self):
        world = self.world([session("fruit", "claude", "收获", "test", "idle", outcome="failed")], 48, 18)
        self.assertIn("✗ 没做完", world.text())

    def test_new_prompt_rejoins_the_end_of_the_queue(self):
        rows = busy()[:2]
        world = self.world(rows)
        first, second = world.desk.groups()[0]
        t = fakes.now()+12000
        index = next(i for i, r in enumerate(rows) if r["id"] == first["terminal_id"])
        rows[index].update(stateAt=t, prompt=approve("ls", tag="next"))
        world.news()
        self.assertEqual(world.desk.row(first["pane_id"])["since"], t)
        self.assertEqual(world.desk.groups()[0][0]["pane_id"], second["pane_id"])

    def test_an_identical_second_question_has_its_own_time(self):
        rows = busy()[:2]
        world = self.world(rows)
        old = rows[0]
        began = fakes.now()+12000
        old.update(stateAt=began, prompt=dict(old["prompt"], id="again"))
        world.news()
        row = next(p for p in world.desk.rows if p["terminal_id"] == old["id"])
        self.assertEqual(row["since"], began)

    def test_tail_activity_does_not_move_a_waiting_question(self):
        rows = busy()[:2]
        for row in rows:
            row["stateAt"] = fakes.now()+1000
        world = self.world(rows)
        world.desk.joined = fakes.now()
        world.desk.states.clear()
        world.desk.queue.clear()
        world.news()
        first, second = world.desk.groups()[0]
        next(row for row in rows if row["id"] == first["terminal_id"])["lastAt"] = fakes.now()
        world.news()
        self.assertEqual(world.desk.groups()[0][0]["pane_id"], first["pane_id"])
        self.assertEqual(world.desk.groups()[0][0]["since"], first["since"])

    def test_review_compact_connection_warning(self):
        for w, h in ((55, 23), (40, 16), (80, 15)):
            with self.subTest(size=(w, h)):
                d = self.world(quiet(), w, h).settle(6).desk
                def heading():
                    return layout.compose(d, w, h).text()[0].strip()
                healthy = heading()
                self.assertTrue(healthy.startswith("HERDR"))
                d.stale = True
                self.assertTrue(heading().startswith("连不上 Herdr"))
                d.stale, d.live = False, False
                self.assertTrue(heading().startswith("正在重新连接"))
                d.live, d.told = None, True
                self.assertTrue(heading().startswith("暂时"))
                d.live = True
                self.assertEqual(heading(), healthy)

    def test_every_scene_at_every_size(self):
        for name, make in SCENES.items():
            for size in SIZES+(ODD if name in ("pile", "crowd") else []):
                world = self.world(make(), *size)
                self.whole(world, (name, size))
                for press in (["down"]*3, ["v"], ["v"], ["b"], ["b"], ["/", "会"], ["esc"], ["?"], ["esc"], ["u"], ["enter"],
                              ["esc"], ["esc"], ["m"], ["2"], ["esc"], ["i"], ["s"], ["esc"], ["esc"], [","], ["down"]*7, ["esc"], ["d"], ["d"], ["d"]):
                    world.key(*press)
                    self.whole(world, (name, size, press))
                    if size in ODD and press == ["b"]:
                        break

    def test_sessions_are_always_on_screen(self):
        """A pile of requests never hides that there are running and recent sessions."""
        for name in ("busy", "pile", "many"):
            for size in SIZES:
                world = self.world(SCENES[name](), *size)
                for step in range(7):
                    text = world.text()
                    self.assertIn("进行中", text, (name, size))
                    self.assertIn("最近", text, (name, size))
                    self.assertIn(world.desk.row(world.desk.picked)["title"], text, (name, size, step))
                    world.key("down")

    def test_order(self):
        text = self.world().text()
        at = [text.index(t) for t in ("需要你", "挑选中文分词方案", "发布 2.4 版本", "进行中", "重做设置页", "最近", "回复审稿意见")]
        self.assertEqual(at, sorted(at))

    def test_sky(self):
        real = sky.Sky.draw
        with patch.object(sky.Sky, "draw", lambda self, w, h, *a: [[None]*w for _ in range(h*2)]):
            for make in SCENES.values():
                for size in SIZES+ODD:
                    page = self.world(make(), *size).desk.page
                    if page.sky:
                        x, y, w, h = page.sky
                        self.assertTrue(sky.LEAST <= h <= sky.MOST, h)
                        self.assertTrue(all(c == paint.BLANK for row in page.cells[y:y+h] for c in row), size)
                        self.assertFalse(any(b < y+h and b+k > y for _, b, _, k, _ in page.hits))
        self.assertIs(sky.Sky.draw, real)
        self.assertEqual(self.world().desk.sky.phase, "sunset")
        self.assertEqual(self.world(busy()[2:]).desk.sky.phase, "blue")
        self.assertEqual(self.world(quiet()).desk.sky.phase, "night")

    def test_contrast(self):
        for fore, back in ((paint.INK, paint.BG), (paint.DIM, paint.BG), (paint.QUIET, paint.BG), (paint.ACCENT, paint.BG),
                           (paint.INK, paint.PICK), (paint.DIM, paint.SEL), (paint.QUIET, paint.SEL), (paint.LAMP, paint.SEL),
                           (paint.ACCENT, paint.SEL), (paint.DIM, paint.CARD), (paint.ON, paint.FILL), (paint.LAMP, paint.BG),
                           (paint.BAD, paint.BG), (paint.ADD, paint.BG)):
            self.assertGreaterEqual(round(contrast(fore, back), 1), 4.5, (fore, back))
        # The brightest broad tones of herdr-pasture.png at 34 percent, for each part of the window's height.
        # Brighter than that are only single stars and the window of the hut.
        worst = [(0, "1d1f3b"), (.1, "1e1f3c"), (.15, "222443"), (.3, "212343"), (.4, "202242"), (.6, "272949"),
                 (.65, "2c2e4f"), (.75, "2e3053"), (.8, "303052"), (.85, "2b2d4f"), (.9, "27294c"), (.95, "202343")]
        for make in (pile, busy, quiet, SCENES["crowd"]):
            for size in SIZES:
                for y, row in enumerate(self.world(make(), *size).desk.page.cells):
                    back = [c for f, c in worst if f <= y/size[1]][-1]
                    for char, fore, own, _ in row:
                        if char.strip() and own is None and char not in "▀▄━"+paint.ROUND:
                            self.assertGreaterEqual(contrast(fore, back), 4.4, (char, fore, back, y, size))
                        self.assertFalse("\ue000" <= char[:1] <= "\uf8ff" and char not in paint.ROUND, "no other Nerd Font sign")

    def test_the_card_covers_nothing_and_nothing_covers_it(self):
        """Nine options, a long title and a running session in the smallest window."""
        labels = [(f"Option {i} with a label that goes on and on for quite a while", None) for i in range(9)]
        rows = busy()
        rows[1]["prompt"] = choose("Q"*146, labels, "nine")
        for size in SIZES+ODD:
            for press in ([], ["v"]):
                world = self.world(rows[1:], *size).key(*press)
                self.whole(world, size)
                gaps = {(x, y) for y in range(size[1]) for x in range(size[0]) if world.desk.last.click(x, y) == "yes"}
                if world.desk.last.consent:
                    self.assertEqual(lost(rows[1]["prompt"], card(world)), [])
                    self.assertIn("Y 选", world.screen.text())
                else:
                    self.assertFalse(gaps, size)
                    self.assertFalse(world.key("y").answers())


    def test_something_stands_on_the_card(self):
        """However it came about: what is not on the page as it was drawn cannot be answered."""
        real = layout.strip

        def careless(c, *more):
            c.put(*spot, "新", paint.INK)
            real(c, *more)

        x, y, w, h, _ = self.one().desk.last.proof
        for spot in [(x+dx, y+dy) for dy in range(h) for dx in (0, 11, 13, 22, w-2)]:
            with patch.object(layout, "strip", careless):
                world = self.one()
                self.assertIsNone(world.desk.last.consent, spot)
                self.assertFalse(world.desk.last.offers("yes"))
                self.assertFalse(world.key("y", "n").answers())
        self.assertTrue(self.one().desk.last.consent)

    def test_the_canvas_keeps_its_bounds(self):
        c = paint.Canvas(10, 3)
        for box in ((-2, 0, 4, 1), (8, 2, 9, 9), (0, 5, 3, 1), (20, 0, 3, 1), (3, 1, 0, 1)):
            c.hit(*box, "x")
        self.assertEqual([h[:4] for h in c.hits], [(0, 0, 2, 1), (8, 2, 2, 1)])
        for spot in ((9, 2), (10, 0), (0, 3), (-1, 0)):
            c.spin(*spot)
        self.assertEqual(c.spins, [(9, 2)])
        c.turn(3)


class Widths(Case):
    def test_measured(self):
        """Against what Herdr answered, not against the home's own function."""
        for text, cells in fakes.MEASURED.items():
            self.assertEqual(glyphs.width(text), cells, ascii(text))
            self.assertEqual("".join(t for t, _ in glyphs.clusters(text)), unicodedata.normalize("NFC", text), ascii(text))
            self.assertEqual(len(glyphs.clusters(text+"a")), 2, ascii(text))
        self.assertEqual(glyphs.width("中文 e\u0301 🇩🇪🇫🇷 👍🏽!"), 4+1+1+1+4+1+2+1)

    def test_doubtful(self):
        """What terminals could count differently, or what hides text, becomes one simple character."""
        for text in ("\u202e", "\u200b", "\u200d", "\x1b", "\x9b", "\U0001f1e9", "\U0001f3fd", "\u00ad", "\ufeff", "\u2066", "कि", "\ue0b0"):
            self.assertIn(glyphs.ODD, "".join(t for t, _ in glyphs.clusters("a"+text+"b")), ascii(text))
            self.assertFalse(glyphs.faithful("a"+text+"b"))
        for text in ("🚀\ufe0e", "a\tb", "a\u00a0b", "a\u3000b", "e\u0301", "a↩", "a␣"):
            self.assertFalse(glyphs.faithful(text), ascii(text))    # it would look like something else
        self.assertTrue(glyphs.faithful("git commit -m '👩‍💻 é 中文'  --all"))

    def test_titles(self):
        title = "👩‍💻🇩🇪 部署 👍🏽 v1️⃣ e\u0301"
        for size in SIZES:
            world = self.world([session("a", "claude", title, "应用 ❤️", "working", activity="🧑🏽‍🚀 测试 ⚠️"),
                                session("b", "codex", "字"*60+"👍🏽", "x", "idle")], *size)
            for press in ([], ["v"], ["v", "d"], ["r", "👍🏽"], ["esc"]):
                world.key(*press[:1])
                for k in press[1:]:
                    world.turn(k.encode())
                self.whole(world, (size, press))
            self.assertIn("👩‍💻", world.screen.text())

    def test_fold_and_fit(self):
        rng = random.Random(4)
        parts = list("ab-/ 中文，。")+["👍🏽", "🇩🇪", "é"]
        for _ in range(400):
            s = "".join(rng.choice(parts) for _ in range(rng.randrange(90)))
            n = rng.randrange(6, 40)
            lines = paint.fold(s, n)
            measure = lambda t: sum(fakes.cells_of(p) for p in fakes.PIECE.findall(t))
            self.assertTrue(all(measure(line) <= n for line in lines), (s, n, lines))
            self.assertEqual("".join(lines).replace(" ", ""), s.replace(" ", ""))
            self.assertLessEqual(measure(paint.fit(s, n)), n)
            self.assertLessEqual(measure(paint.fit(s, n, True)), n)
            pieces = paint.exact(s, n)
            self.assertEqual("".join(t for t, _ in pieces).replace("␣", " "), s)
            self.assertTrue(all(measure(t)+more <= n for t, more in pieces), (s, n, pieces))
            self.assertEqual([more for _, more in pieces], [True]*(len(pieces)-1)+[False])
        self.assertEqual(paint.fold("git push --force origin", 12), ("git push", "--force", "origin"))
        self.assertEqual(paint.exact("git push --force ", 11), (("git push ", True), ("--force␣", False)))


class Reach(Case):
    CLICKS = {"open:c", "open:a", "open:g", "open:t", "folders", "accounts", "remote", "iphone", "toggle", "alert",
              "rename", "find", "help", "access"}
    WIDER = {"settings"}        # there is no room for it below 74 columns. The key works, and the list of keys names it

    def test_every_action_by_click(self):
        for size in SIZES+ODD:
            for press in ([], ["v"]):
                world = self.world(busy(), *size).key(*press).settle(3)
                page = world.desk.last
                found = {page.click(x, y) for y in range(size[1]) for x in range(size[0])}
                self.assertFalse((self.CLICKS | self.WIDER if size[0] >= 74 else self.CLICKS)-found, (size, press))
                self.assertTrue({"force:a", "force:g"} <= found, (size, press))
                self.assertTrue(any(a and a.startswith("go:") for a in found), size)
                self.assertTrue(any(a and a.startswith("pickrow:") for a in found), size)
                if not press:
                    self.assertTrue({"yes", "pick:1", "pick:2"} <= found, size)

    def test_every_option_by_click(self):
        for size in SIZES:
            world = self.one(*size)
            for oid, n in (("2", 1), ("3", 1)):
                world.click("pick:"+oid)
                self.assertEqual(world.desk.last.consent[-3], oid, size)
            world.click("yes").click("widen", .95)
            self.assertEqual(world.answers()[0][3], "3", size)

    def test_every_key(self):
        for size in SIZES:
            for key, kind in (("c", "codex"), ("a", "claude"), ("g", "agy"), ("t", "")):
                for forced in (False, True):
                    world = self.world(busy(), *size).key(key.upper() if forced else key)
                    self.assertEqual(world.calls[-1][:3], ("launch", kind, forced), size)
            for key, view in {"u": "accounts", "m": "remote", "i": "phone", "?": "help", ",": "settings", "，": "settings"}.items():
                world = self.world(quiet(), *size).key(key)
                self.assertEqual(world.desk.view, view, size)
                world.key("esc", "esc")
                self.assertFalse(world.desk.view)
            world = self.world(busy(), *size).key("b")
            self.assertEqual({p["state"] for p in world.desk.filtered()}, {"needs_you"})
            self.assertEqual(len(world.key("b").desk.filtered()), 10)
            world.key("/", "分", "词", "back", "词", "enter")
            self.assertEqual(world.calls[-1], ("focus", "w1:seg"))
            for n in range(1, 10):
                world = self.world(busy(), *size)
                if n <= len(world.desk.last.numbers):
                    pid = world.desk.last.numbers[n-1]
                    self.assertEqual(world.key(str(n)).calls[-1], ("focus", pid), size)
            world = self.world(busy(), *size).key("enter")
            self.assertEqual(world.calls[-1], ("focus", "w1:seg"))
            world.key("back")
            self.assertEqual(world.calls[-1][0], "focus")

    def test_sizes_of_the_previous_home(self):
        """Columns from 54 wide on, the board from 66 by 18 on, on a phone and in a window."""
        for size in ((80, 19), (80, 20), (66, 18), (60, 20), (120, 40)):
            world = self.world(busy(), *size)
            if "V 看板" in world.text():
                world.click("toggle")
            else:
                world.key("v")
            self.assertEqual(world.desk.mode, "board", size)
            self.assertGreater(world.text().count("进行中"), 0)
            self.assertTrue(world.desk.last.columns, size)
            self.assertEqual(world.key("v").desk.mode, "home")
        for size in ((54, 20), (80, 20), (80, 24), (120, 40)):
            world = self.world(busy(), *size).key("d")
            if world.desk.duo != "dual":        # two columns already were the automatic choice
                world.key("d", "d")
            self.assertIn("│", world.text(), size)
        self.assertEqual(self.world(busy(), 58, 17).key("v").desk.mode, "home")

    def test_too_small_to_start_anything(self):
        for size in ((1, 1), (29, 40), (120, 6), (20, 5)):
            for press in ("mcy", "u", "caгt", "CAGTo", "123", "i", "r"):
                world = self.world(busy(), *size)
                world.key(*press, "down", "enter", "enter", "y")
                self.assertEqual(world.calls, [], (size, press))
                self.assertFalse(world.client.sent)
            world = self.world(quiet(), 100, 30).key("m").resize(*size)
            world.key("c", "y", "y")
            self.assertEqual(world.calls, [])
            world.key("q")
            self.assertFalse(world.desk.view)

    def test_folder_key(self):
        here = Path(__file__).resolve().parent
        world = self.world(quiet())
        world.desk.place_ = str(here)
        world.key("o")
        self.assertEqual((world.desk.view, world.desk.folder), ("dirs", here))
        world.key("C")
        self.assertEqual(world.calls[-1], ("launch", "codex", True, str(here)))
        world.desk.place_ = str(here)
        world.key("o", "back")
        self.assertEqual(world.desk.folder, here.parent)
        world.key("o")
        self.assertEqual(world.calls[-1][0], "workspace.create")
        self.assertEqual(self.world(quiet()).key("o").desk.view, "dirs", "a folder that is gone opens the one above it")

    def test_nothing_starts_in_a_folder_that_is_not_read_yet(self):
        world = self.world(quiet()).key("o")
        world.hands.stuck = True
        world.key("~", "C", "O", "enter")
        self.assertEqual(world.calls, [])
        self.assertIn("正在读取", world.text())
        world.key("esc")
        world.hands.release()
        world.settle()
        self.assertFalse(world.desk.view)
        self.assertEqual(world.calls, [], "and nothing was only put off")

    def test_board(self):
        world = self.world(w=160, h=44).key("v")
        world.key("down", "down", "right")
        self.assertEqual(world.desk.row(world.desk.picked)["state"], "done")
        self.assertEqual(self.one(160, 44).key("v", "y").answers()[0][3], "1")

    def test_rename(self):
        world = self.world(quiet()).key("r", "新", "名", "back", "名", "enter")
        kind, tid, title, ticket = world.client.sent[-1]
        self.assertEqual((kind, title), ("rename", "新名"))
        self.assertIn("新名", world.text())
        ticket.message, ticket.state = "会话已不存在。", "rejected"
        world.settle()
        self.assertNotIn("新名 ", world.text())
        self.assertIn("名称没有改成", world.text())
        request = self.world().key("r", "甲")
        self.assertTrue(request.screen.cursor)
        self.assertIn("甲", request.text())
        request.key("y", "enter")
        self.assertFalse(request.answers())
        alone = self.world(client=False).settle(4)
        alone.key("r", "x", "enter")
        self.assertEqual(alone.calls[-1][0], "pane.rename")

    def test_a_rename_stays_with_its_terminal(self):
        world = self.world(quiet()).key("r", "甲")
        world.news(key="another").settle(.5).key("T", "enter")
        self.assertFalse(world.calls or world.client.sent)
        for client in (True, False):
            world = self.world([session("old", "claude", "原来", "app", "idle")], client=client).key("r", "甲")
            world.sessions[0].update(id="term_new", key="another", title="后来")

            def replaced(snapshot=world.snapshot):
                s = snapshot()
                s["panes"][1]["pane_id"] = "w1:old"
                return s

            world.snapshot = replaced
            world.settle(.5).key("T")
            self.assertEqual(world.desk.draft, "甲T")
            self.assertIn("这个会话已经关闭", world.text())
            world.key("enter")
            self.assertFalse(world.calls or client and world.client.sent)
            self.assertIn("名称没有保存", world.text())
            self.assertFalse(world.desk.renaming)

    def test_rename_waits_for_a_doubtful_pane(self):
        world = self.world(quiet(), client=False).listen().key("r", "甲")
        pid = world.desk.renaming
        world.tell(pid, terminal_id="another").turn(b"\r")
        self.assertFalse(world.calls)
        self.assertEqual(world.desk.draft, "甲")
        world.settle(.5).key("enter")
        self.assertEqual(world.calls, [("pane.rename", dict(pane_id=pid, label="甲"))])

    def test_enter_after_a_pasted_search(self):
        for query, want in (("title3", [("focus", "w1:3")]), ("absent", [])):
            for together in (False, True):
                rows = [session(str(i), "claude", "title"+str(i), "app", "idle", i) for i in range(4)]
                world = self.world(rows).key("/")
                paste = b"\x1b[200~"+query.encode()+b"\x1b[201~"
                if together:
                    world.turn(paste+b"\r")
                else:
                    world.turn(paste).key("enter")
                self.assertEqual(world.calls, want, (query, together))

    def test_answer_letters_are_text_while_searching(self):
        for raw in (b"y", b"\x1b[200~y\x1b[201~"):
            rows = [session("a", "claude", "one", "app", "idle"), session("b", "claude", "yes", "app", "idle", 1)]
            world = self.world(rows).key("/")
            world.turn(raw+b"\r")
            self.assertEqual(world.calls, [("focus", "w1:b")])

    def test_a_folder_click_uses_the_path_on_screen(self):
        for gone in (True, False):
            rows = [session(str(i), "claude", "title", "app"+str(i), "idle", i) for i in range(4)]
            world = self.world(rows).listen()
            d = world.desk
            x, y = next((x+1, y+1) for x, y, w, h, act in d.last.hits if act == "place:1")
            path = d.places()[1][1]
            if gone:
                rows.pop(1)
            else:
                rows[1], rows[2] = rows[2], rows[1]
            d.next = 0
            world.turn(more=True).turn(f"\x1b[<0;{x};{y}M".encode(), more=True).turn()
            self.assertEqual(d.place_, None if gone else str(path))
            world.key("T")
            self.assertEqual(world.calls[-1][-1], str(fakes.HOME/"Projects/app0" if gone else path))

    def test_back_uses_the_visit_on_screen(self):
        for gone in (True, False):
            world = self.world(quiet(), focused="w1:dep").listen()
            world.focused = "w1:home"
            world.settle(.5)
            if gone:
                world.sessions.pop(1)
            else:
                world.sessions[1].update(key="another")
            world.desk.next = 0
            world.turn(more=True).turn(BYTES["back"], more=True).turn()
            self.assertFalse(world.calls)
            self.assertIn("刚才的会话已关闭" if gone else "已经换了", world.text())
            self.assertFalse(world.key("back").calls)

    def test_back_needs_a_visit(self):
        world = self.world(quiet()).key("back")
        self.assertFalse(world.calls)
        self.assertIn("还没有去过别的会话", world.text())
        self.assertNotIn("回到刚才的会话", world.key("?").text())
        world.key("esc")
        world.focused = "w1:dep"
        world.settle(.5)
        world.focused = "w1:home"
        world.settle(.5)
        self.assertIn("回到刚才的会话", world.key("?").text())
        self.assertEqual(world.key("esc", "back").calls, [("focus", "w1:dep")])

    def test_the_same_visible_title_in_a_background_tab(self):
        for size in (SIZES[0], SIZES[-1]):
            for how in ("digit", "search", "title", "back"):
                name = "同一个项目的两个不同会话都在这里"
                rows = [session("old", "claude", name+"甲", "app", "idle", 2, preview="进度")]
                world = self.world(rows, *size, focused="w1:old")
                world.focused = "w1:home"
                world.settle(.5)
                rows.append(session("new", "claude", name+"乙", "app", "idle", preview="进度"))
                world.news().settle(.5)
                self.assertFalse(world.calls)
                self.assertEqual(world.desk.picked, "w1:old")
                for row in world.desk.rows:
                    line = next(y for x, y, w, h, act in world.desk.last.hits if act == "go:"+row["pane_id"])
                    self.assertIn(row["spot"], world.desk.last.text()[line], size)
                if how == "digit":
                    world.key(str(world.desk.last.numbers.index("w1:new")+1))
                elif how == "search":
                    world.key("/", "乙", "enter")
                elif how == "title":
                    x, y = next((x+9, y) for x, y, w, h, act in world.desk.last.hits if act == "go:w1:new")
                    self.assertEqual(world.screen.cells[y][x][0], "同")
                    world.turn(f"\x1b[<0;{x+1};{y+1}M".encode())
                else:
                    rows.pop(0)
                    world.news().settle(.5).key("back")
                    self.assertFalse(world.calls)
                    self.assertIn("刚才的会话已关闭", world.text())
                    continue
                self.assertEqual(world.calls, [("focus", "w1:new")], (size, how))

    def test_same_title_keeps_distinct_folders_in_a_narrow_window(self):
        rows = [session("a", "claude", "同名 é", "app", "idle", preview="进度"),
                session("b", "claude", "同名 e\u0301", "api", "idle", preview="进度")]
        world = self.world(rows, 60, 20)
        for row in world.desk.rows:
            y = next(y for x, y, w, h, act in world.desk.last.hits if act == "go:"+row["pane_id"])
            self.assertIn(row["folder"], world.desk.last.text()[y])

    def test_typing_never_answers(self):
        world = self.world().key("/", "y", "n")
        self.assertFalse(world.client.sent)
        self.assertEqual(world.desk.query, "yn")
        self.assertIsNone(world.desk.last.consent)

    def test_one_place_for_everything(self):
        """The folder that was chosen holds for sessions, remote control and going back alike."""
        world = self.world().click("place:1").key("t")
        self.assertEqual(world.calls[-1][3], str(fakes.HOME/"Projects/atlas"))
        rows = busy()+[session("two", "claude", "另一个", "atlas", "idle", 9)]
        world = self.world(rows).click("place:1").key("m", "a")
        self.assertIn("~/Projects/atlas", world.text())
        world.key("e")
        self.assertEqual(world.calls[-1], ("focus", "w1:two"))
        world = self.world(rows).click("place:1").key("m", "a", "y")
        what, kind, _, ref = world.calls[-1]
        self.assertEqual((what, kind, runtime.project(ref)), ("remote", "claude", str(fakes.HOME/"Projects/atlas")))

    def test_settings_clicks_use_their_own_row(self):
        fakes.fresh()
        self.addCleanup(fakes.fresh)
        look.put({"codex.access": "ask"})
        world = self.world(quiet()).key(",")
        keys = [key for key, *_ in world.desk.subpage.rows() if key]
        with patch.object(look, "put") as put:
            put.return_value = False
            for here in keys:
                for key in keys:
                    world.click("row:"+here).click("row:"+key)
                    self.assertEqual(world.desk.subpage.here(), key)
                    put.assert_not_called()
                world.click("row:"+here)
                if here != "phone":
                    for act in ("left", "right"):
                        world.click(act)
                        put.assert_called_once()
                        self.assertEqual(list(put.call_args.args[0]), [here])
                        put.reset_mock()
                # Click the actual Open button, even when another row has focus.
                page = world.desk.last
                y = next(y for _, y, _, _, a in page.hits if a == "row:phone")
                x = next(x for x, cell in enumerate(page.cells[y]) if cell[0] == "开")
                later(.7)
                world.turn(f"\x1b[<0;{x+1};{y+1}M\x1b[<0;{x+1};{y+1}m".encode()).turn()
                put.assert_not_called()
                self.assertEqual(world.desk.view, "phone", here)
                world.key("esc", ",")
        self.assertEqual(look.read()["codex.access"], "ask")

    def test_heading_is_the_next_launch_folder(self):
        folders = ["long-project-name/branch-"+name+"/api" for name in ("east", "west")]
        rows = [session(str(i), "claude", "测试", path, "idle", i) for i, path in enumerate(folders)]
        for size in ((58, 25), (80, 24), (116, 19), (160, 44)):
            for index in (0, 1):
                for key in ("t", "A"):
                    with self.subTest(size=size, folder=index, launch=key):
                        world = self.world(rows).click("place:"+str(index)).resize(*size)
                        expected = str(fakes.HOME/"Projects"/folders[index])
                        self.assertEqual(world.desk.place(), expected)
                        def heading():
                            page = world.desk.last
                            if world.desk.phone():
                                return page.text()[0]
                            action = "place:0" if page.offers("place:0") else "folders"
                            x, y, w = next((x, y, w) for x, y, w, _, act in page.hits if act == action)
                            return "".join(cell[0] for cell in page.cells[y][x:x+w])
                        suffix = ("east", "west")[index]+"/api"
                        self.assertIn(suffix, heading())
                        world.desk.manager.refreshing.add("codex")
                        world.desk.dirty = True
                        world.turn()
                        self.assertIn(suffix, heading())
                        if key == "A":
                            world.key("d").settle(2)
                        self.assertIn(suffix, heading())
                        world.key(key)
                        self.assertEqual(world.calls[-1], ("launch", "claude" if key == "A" else "", key == "A", expected))

    def test_home_folder_stays_in_the_visible_choices(self):
        world = self.world([session("root", "claude", "测试", "~", "idle")]+busy())
        self.assertEqual(world.desk.place(), str(fakes.HOME))
        self.assertEqual(world.desk.last.paths[0], fakes.HOME)
        world.key("t")
        self.assertEqual(world.calls[-1][-1], str(fakes.HOME))


class Answers(Case):
    def test_keep_the_answer_until_it_is_accepted(self):
        for result in ("rejected", "unknown", "done"):
            prompt = choose("补充说明？", [], "write")
            world = self.one(80, 24, prompt=prompt).key("e", "答", "enter")
            self.assertEqual(world.desk.write_draft, "答")
            world.finish(result)
            self.assertEqual(world.desk.write_draft, "" if result == "done" else "答")
            if result == "rejected":
                world.settle(2)
                if not world.desk.writing:
                    world.key("e")
                self.assertIn("答", world.text())
            self.assertEqual(len(world.answers()), 1)

    def test_hint_and_preview_are_measured_separately(self):
        prompt = choose("选择检查项", [("甲", "说明\n\n预览第一行\n第二行"), ("乙", "其他")])
        world = self.one(120, 36, prompt=prompt)
        self.assertFalse(asks.Ask(prompt).unclear)
        lines = world.text().splitlines()
        self.assertLess(next(i for i, row in enumerate(lines) if "预览第一行" in row),
                        next(i for i, row in enumerate(lines) if "第二行" in row))
        self.assertTrue(world.key("y").answers())
        prompt = choose("选择检查项", [("甲", "说明\n" + "一行\n" * 80), ("乙", "其他")])
        self.assertFalse(self.one(120, 36, prompt=prompt).key("y").answers())

    def test_write_in_is_bound_to_the_visible_question(self):
        prompt = choose("补充说明？", [], "write")
        world = self.one(80, 24, prompt=prompt)
        self.assertIn("E 填写", world.text())
        world.key("e")
        world.turn(b"\x1b[200~" + "中文答复".encode() + b"\x1b[201~").turn()
        self.assertIn("中文答复", world.text())
        world.key("esc", "e")
        self.assertIn("中文答复", world.text())
        with patch.object(world.client, "answer", wraps=world.client.answer) as answer:
            world.key("enter")
            answer.assert_called_once_with("term_rel", prompt, text="中文答复")
        self.assertEqual(len(world.answers()), 1)

    def test_write_in_scrolls_in_board_and_compact_layouts(self):
        prompt = choose("要补充什么？", [("维持原样", "")], "write")
        for w, h in ((80, 24), (120, 36), (200, 50), (46, 16), (80, 17)):
            with self.subTest(w=w, h=h):
                world = self.world([session("answer", "codex", "测试会话", "项目", "needs_you", prompt=prompt)], w, h)
                world.click("write")
                world.key("中", "文")
                self.assertIn("中文", world.text())
                paste = "起始" + "横向滚动" * 80 + "最后一段"
                world.turn(b"\x1b[200~" + paste.encode() + b"\x1b[201~").turn()
                x, y = world.desk.last.cursor
                line = world.desk.last.text()[y]
                self.assertNotIn("起始", line)
                self.assertIn("最后一段", line)
                self.assertIn("↵ 发送", line)
                self.assertIn("Esc 关闭", line)
                self.assertLess(x, w)
                self.whole(world)
                world.key("enter")
                self.assertEqual(world.answers()[0][:4], ("answer", "term_answer", prompt["id"], "中文"+paste))

    def test_a_paste_that_does_not_fit_is_refused_whole(self):
        world = self.one(prompt=choose("补充说明？", [], "write")).key("e", "中")
        for size, fits in ((20000, False), (100, True)):
            world.turn(b"\x1b[200~" + b"a" * size + b"\x1b[201~").turn()
            self.assertEqual(world.desk.write_draft, "中" + "a" * size * fits)
            self.assertEqual("内容太长" in world.text(), not fits)
            world.settle(6)

    def test_write_in_refuses_changed_id_or_fingerprint(self):
        prompt = choose("补充说明？", [], "write")
        for change in (dict(id="replacement"), dict(fp="different")):
            with self.subTest(change=change):
                world = self.one(prompt=prompt).key("e", "答")
                world.news(prompt=prompt | change).key("enter")
                self.assertFalse(world.answers())
                self.assertFalse(world.calls)
                self.assertIn("请求已更换", world.text())
                world.key("esc").settle(2).key("e")
                self.assertEqual(world.desk.write_draft, "")

    def test_write_in_sends_the_checked_choices_with_text(self):
        prompt = choose("选择检查项", [("[x] 甲", ""), ("[ ] 乙", "")], "write", multi=True)
        prompt["options"][0]["checked"] = True
        world = self.one(prompt=prompt).key("e", "答")
        with patch.object(world.client, "answer", return_value=fakes.Ticket()) as answer:
            world.key("enter")
            answer.assert_called_once_with("term_rel", prompt, text="答", options=["1"])

    def test_checkbox_selection_survives_submit_appearing_and_disappearing(self):
        def boxes(tag, checked):
            prompt = choose("选择检查项", [("[ ] 甲", ""), ("[x] 乙" if checked else "[ ] 乙", "")],
                            tag, multi=True)
            if checked:
                prompt["options"].append(dict(id="continue", label="Submit", role="neutral"))
            return prompt

        world = self.one(prompt=boxes("before", False)).key("right", "y")
        self.assertEqual(world.answers()[-1][3], "2")
        world.finish().news(prompt=boxes("after", True)).settle(.3)
        self.assertIn("Y 取消勾选 乙", world.text())
        world.key("y")
        self.assertEqual(world.answers()[-1][3], "2")
        world.finish().news(prompt=boxes("again", False)).settle(.3)
        self.assertIn("Y 勾选 乙", world.text())

    def test_one_key(self):
        for size in SIZES:
            world = self.one(*size)
            self.assertIn("git push origin release/2.4", world.screen.text())
            world.key("y")
            self.assertEqual(world.answers()[0][:4], ("answer", "term_rel", "prel", "1"))
            self.assertIn("已批准，正在送达", world.screen.text())
            world.key("y", "y")
            self.assertEqual(len(world.answers()), 1)
            self.assertEqual(world.desk.sky.goal, round(.62*16), "the sun waits for the receipt")
            world.finish()
            self.assertIn("批准已送达", world.text())
            self.assertEqual(world.desk.sky.goal, 0)
            del world.sessions[0]["prompt"]
            world.news(state="working")
            self.assertIn("批准已送达", world.text(), "stays for a second")
            world.settle(1.1)
            self.assertNotIn("需要你  1", world.text())
            self.assertEqual(world.desk.row("w1:rel")["state"], "working")

    def test_refuse(self):
        world = self.one().key("n")
        self.assertEqual(world.answers()[0][3], "4")
        self.assertIn("已拒绝，正在送达", world.text())
        self.assertEqual(self.one().click("no").answers()[0][3], "4")
        self.assertEqual(self.one().click("yes").answers()[0][3], "1")
        self.assertFalse(self.world().key("n").answers(), "a question without a way to refuse")

    def test_holding_a_key_answers_once(self):
        """30 repeats per second over several requests, whose agents all answer quickly."""
        rows = [session(f"r{i}", "claude", f"请求 {i}", "app", "needs_you", 9-i, prompt=approve(f"make {i}", tag=str(i))) for i in range(4)]
        for key in (b"y", b"n"):
            world = self.world([dict(r) for r in rows], 100, 40)
            for _ in range(200):
                later(.033)
                world.turn(key)
                for n, (_, tid, _, _, ticket) in enumerate(world.answers()):
                    if ticket.state == "sending":
                        ticket.state = "done"
                        i = next(i for i, r in enumerate(world.sessions) if r["id"] == tid)
                        world.sessions[i] = {k: v for k, v in world.sessions[i].items() if k != "prompt"} | dict(state="working")
                        world.client.changed = True
            self.assertEqual(len(world.answers()), 1)
            self.assertIn("请求 1", world.desk.row(world.desk.picked)["title"], "the next one is selected")
            later(.61)
            world.turn(key)
            self.assertEqual(len(world.answers()), 2, "after lifting the finger")

    def test_keys_of_one_read(self):
        for raw in (b"yy", b"\x1b[Cy", b"y\x1b[C", b"\x1b[C\x1b[Cyy", b"yn", b"ayb", b"\x1b[Iy"):
            world = self.one()
            later(1)
            world.turn(raw).turn()
            self.assertFalse(world.answers(), raw)

    def test_a_changed_option_needs_a_frame_of_its_own(self):
        world = self.one()
        later(1)
        world.turn(BYTES["right"])
        later(.2)
        world.turn(b"y")
        self.assertFalse(world.answers() or world.desk.armed)
        later(.7)
        world.turn(b"y")
        self.assertTrue(world.desk.armed)

    def test_the_next_request_follows(self):
        world = self.world()
        first = world.desk.picked
        world.key("y")
        world.finish()
        world.sessions[1] = {k: v for k, v in world.sessions[1].items() if k != "prompt"} | dict(state="working")
        world.news()
        later(1.1)
        world.turn().turn()
        self.assertEqual((first, world.desk.picked), ("w1:seg", "w1:rel"))
        later(.2)
        world.turn(b"y")
        self.assertEqual(len(world.answers()), 1, "it has not been in view for long enough")
        world.key("y")
        self.assertEqual(len(world.answers()), 2)

    def test_changed_request(self):
        for size in SIZES:
            world = self.one(*size).key("y")
            world.sessions[0]["prompt"] = approve("git push --force", tag="new")
            world.client.changed = True
            world.finish("rejected", "请求已变化，请查看最新内容。")
            self.assertIn("没有批准。请求已变化", world.screen.text())
            self.assertIn("git push --force", world.screen.text())
            later(.61)
            world.news()
            world.sessions[0]["prompt"] = approve("git push --force --all", tag="new2")
            world.news()
            world.turn(b"y")
            self.assertEqual(len(world.answers()), 1)
            world.key("y")
            self.assertEqual(world.answers()[1][2], "pnew2")

    def test_news_in_the_same_round(self):
        """The request goes away, changes or moves to another agent while the key is on its way."""
        def gone(row):
            del row["prompt"]

        def swapped(row):
            row["prompt"] = approve("rm -r build", tag="other")

        def reworded(row):
            row["prompt"] = dict(row["prompt"], detail="git push --force")

        for change in (gone, swapped, reworded, lambda row: row.update(state="working"), lambda row: row.update(key="other"),
                       lambda row: row.update(title="Another task"), lambda row: row.update(agent="codex")):
            for raw in (b"y", b"n", BYTES["right"]):
                world = self.one()
                later(1)
                change(world.sessions[0])
                world.client.changed = True
                world.turn(raw).turn()
                self.assertFalse(world.answers(), (change, raw))
            world = self.one()
            later(1)
            world.sessions.pop(0)
            world.client.changed = True
            world.turn(b"y").turn()
            self.assertFalse(world.answers())

    def test_same_content_as_a_new_appearance(self):
        world = self.one()
        later(1)
        world.sessions[0]["prompt"] = dict(world.sessions[0]["prompt"], id="again")
        world.client.changed = True
        world.turn(b"y").turn()
        self.assertFalse(world.answers())
        self.assertIn("换了一个请求", world.screen.text())
        self.assertFalse(world.key("y").answers())
        self.assertEqual(world.settle(.4).key("y").answers()[0][2], "again")

    def test_resize_and_focus(self):
        for size in ((1, 1), (80, 24), (100, 31)):
            world = self.one()
            later(1)
            world.size = size           # the window changed, the signal has not been read yet
            world.turn(b"y")
            self.assertFalse(world.answers(), size)
        world = self.one()
        world.resize(80, 24)
        world.turn(b"y")
        self.assertFalse(world.answers())
        self.assertEqual(len(world.key("y").answers()), 1)
        world = self.one()
        later(1)
        world.turn(b"\x1b[O")
        world.key("y")
        self.assertFalse(world.answers(), "the window is not in front")
        world.turn(b"\x1b[I")
        later(.2)
        world.turn(b"y")
        self.assertFalse(world.answers(), "it came to the front just now")
        self.assertEqual(len(world.key("y").answers()), 1)

    def test_painted_while_hidden(self):
        world = self.one(focused="w1:srch")
        world.settle(3)
        self.assertIn("git push", world.text())
        world.key("y")
        self.assertFalse(world.answers())
        world.focused = "w1:home"
        world.desk.next = 0
        world.turn().turn(b"y")
        self.assertFalse(world.answers())
        self.assertEqual(len(world.key("y").answers()), 1)

    def test_frame_that_is_still_on_its_way(self):
        read, write = os.pipe()
        os.set_blocking(write, False)
        world = self.one()
        d = world.desk
        d.out = desk_module.Output(write)
        while True:                     # a terminal that takes nothing any more
            try:
                os.write(write, b"x"*65536)
            except BlockingIOError:
                break
        try:
            d.resized()
            world.turn()
            self.assertTrue(d.out.left and d.landing)
            later(1)
            d.hear(world.decoder, b"y", Clock.t)
            self.assertFalse(world.answers())
            os.set_blocking(read, False)
            for _ in range(99):
                try:
                    os.read(read, 1 << 20)
                except BlockingIOError:
                    pass
                d.out.flush()
                d.landed()
                if not d.out.left:
                    break
            d.hear(world.decoder, b"y", Clock.t)
            self.assertFalse(world.answers(), "now it stands, but not for long enough")
            d.hush(Clock.t)
            later(.7)
            d.hear(world.decoder, b"y", Clock.t)
            self.assertEqual(len(world.answers()), 1)
        finally:
            os.close(read)
            os.close(write)

    def test_another_agent_in_the_same_terminal(self):
        """The new request must not stand under the old name, and an old receipt not under the new one."""
        world = self.one().key("y")
        world.hands.stuck = True
        world.sessions[0].update(agent="codex", key="key-new", title="别的任务", prompt=approve("rm -r build", tag="codex"))
        world.news()
        self.assertNotIn("rm -r build", world.text())
        self.assertIsNone(world.desk.last.consent)
        world.key("y")
        self.assertEqual(len(world.answers()), 1)
        world.hands.release()
        world.settle(.3)
        self.assertIn("rm -r build", world.text())
        self.assertIn("Codex 在 afterglow", world.text())
        world.finish()
        self.assertNotIn("批准已送达", world.text())
        world.key("y")
        self.assertEqual(world.answers()[1][2], "pcodex")
        world = self.one().key("y")
        del world.sessions[0]["prompt"]
        world.sessions[0].update(agent="agy", key="key-3", state="working", title="第三个")
        world.news().settle(.3)
        world.finish()
        self.assertNotIn("批准", world.text())
        self.assertEqual(world.desk.row("w1:rel")["state"], "working")

    def test_another_conversation_waits_for_a_snapshot(self):
        world = self.one()
        world.hands.stuck = True
        world.sessions[0].update(key="key-2", prompt=approve("make", tag="k2"))
        world.news()
        world.key("y")
        self.assertFalse(world.answers())
        world.hands.release()
        world.settle(.3)
        self.assertEqual(world.key("y").answers()[0][2], "pk2")

    def test_the_choice_does_not_survive_the_question(self):
        step = lambda tag, n, last: choose("Which checks?", [("[ ] Lint", None), ("[ ] Tests", None), (last, None)], tag, n)
        world = self.one(prompt=step("s1", "1/2", "Next"))
        world.key("right", "right", "y")
        self.assertEqual(world.answers()[0][3], "3")
        world.finish()
        world.news(prompt=step("s2", "2/2", "Submit"))
        world.settle(1.2)
        self.assertEqual(world.desk.last.consent[-3], "1")
        world.key("down", "up", "y")
        self.assertEqual(world.answers()[1][3], "1")

    def test_ticking_boxes_keeps_the_place(self):
        boxes = lambda tag, a, b: choose("Which checks?", [(f"[{a}] Lint", "x"), (f"[{b}] Tests", "y"), ("Submit", None)], tag)
        world = self.one(prompt=boxes("b1", " ", " "))
        self.assertIn("Y 勾选 Lint", world.text())
        world.key("right")
        self.assertIn("Y 勾选 Tests", world.text())
        world.key("y")
        world.finish()
        world.news(prompt=boxes("b2", " ", "✔"))
        world.settle(.3)
        self.assertIn("Y 取消勾选 Tests", world.text())
        world.key("right")
        self.assertIn("Y 提交", world.text())
        self.assertEqual(world.key("y").answers()[1][3], "3")

    def test_an_answered_prompt_stays_answered(self):
        for state, words in (("done", "已经回答过"), ("unknown", "不确定有没有送到")):
            world = self.one().key("y")
            world.finish(state, "说明。")
            world.settle(2)
            for _ in range(3):
                world.key("y", "n")
            self.assertEqual(len(world.answers()), 1, state)
            self.assertNotIn("yes", {a for *_, a in world.desk.last.hits})
            self.assertIn(words, world.text())
            world.news(prompt=approve("make", tag="next"))
            self.assertEqual(len(world.key("y").answers()), 2)

    def test_wider_grant_needs_a_key_of_its_own(self):
        for size in SIZES:
            world = self.one(*size).key("right", "y")
            self.assertFalse(world.answers())
            self.assertIn("按 W 确认放宽", world.screen.text())
            for wait in (.05, .3, .75, .91, 2):         # Y repeats, is held again or comes twice over a slow line
                later(wait)
                world.turn(b"y")
                self.assertFalse(world.answers(), wait)
            later(.3)
            world.turn(b"w")
            self.assertFalse(world.answers(), "W right after Y")
            world.key("w")
            self.assertEqual(world.answers()[0][3], "2")
        self.assertFalse(self.one().key("w", "right", "w").answers(), "W alone does nothing")
        for other in (["left", "right"], ["down", "up"], ["esc", "right"]):
            self.assertFalse(self.one().key("right", "y", *other, "w").answers(), other)
        world = self.one().key("right", "y").settle(9)
        self.assertNotIn("按 W", world.text())
        self.assertFalse(world.key("w", "y").answers())
        self.assertEqual(self.one().key("right", "y", "n").answers()[0][3], "4", "N still refuses")
        world = self.one().click("pick:2").click("pick:2")
        self.assertFalse(world.answers())
        world.click("widen", .1)
        self.assertFalse(world.answers(), "a double click")
        world.click("widen")
        self.assertFalse(world.answers(), "a slow one")
        world.click("widen", .95)
        self.assertEqual(world.answers()[0][3], "2")

    def test_choice(self):
        world = self.world()
        self.assertIn("Y 选 jieba", world.text())
        world.key("right")
        self.assertIn("Y 选 HanLP", world.text())
        world.key("y")
        self.assertEqual(world.answers()[0][3], "2")
        self.assertIn("已选 HanLP，正在送达", world.text())
        world = self.world().click("pick:2").click("pick:2")
        self.assertEqual(world.answers()[0][3], "2")

    def test_offline(self):
        world = self.one()
        world.client.online, world.client.sessions, world.client.changed = False, [], True
        world.turn()
        text = world.text()
        self.assertIn("正在重新连接，内容截至", text)
        self.assertIn("连上后才能批准", text)
        self.assertIn("git push origin release/2.4", text)
        self.assertFalse(world.desk.last.offers("yes") or world.desk.last.spins)
        world.key("y", "n")
        self.assertFalse(world.client.sent)
        world.client.online = True
        world.news()
        world.turn(b"y")
        self.assertFalse(world.answers(), "back since a moment")
        self.assertNotIn("正在重新连接", world.text())
        self.assertEqual(len(world.key("y").answers()), 1)
        world = self.one()
        world.client.online, world.client.sessions, world.client.changed = False, [], True
        world.turn().settle(desk_module.GRACE+1)
        self.assertIsNone(world.desk.live)
        self.assertIn("暂时读不到请求的内容", world.text())
        self.assertIn("它在等你，要到会话里处理", world.text())

    def test_request_without_content(self):
        rows = busy()
        del rows[0]["prompt"]
        world = self.world([rows[0]]+rows[2:], 100, 30).settle(2)
        self.assertIn("它在等你，要到会话里处理", world.text())
        self.assertFalse(world.key("y").client.sent)
        self.assertEqual(world.key("enter").calls[-1], ("focus", "w1:rel"))

    def test_hidden_request_is_not_answered(self):
        """The phone layout does not spell requests out, so Y must not answer there."""
        world = self.world(w=50, h=26)
        self.assertTrue(world.desk.phone())
        self.assertFalse(world.key("y", "n").client.sent)
        self.assertFalse(self.world().key("down", "down", "y").client.sent)


class Complete(Case):
    """A request is answered only when all of it is on the screen."""

    def test_cropped_questions_open_in_the_session(self):
        import run_prompts
        from prompts import parse
        for agent, screen, first in (("claude", "long-1", "  ❯ 1."), ("codex", "1-open", "  › 1."), ("agy", "long-1", "> 1.")):
            view = run_prompts.AskScreens.view(agent, screen)
            lines = view.text.splitlines()
            start = next(i for i, line in enumerate(lines) if line.startswith(first))
            part = parse(agent, run_prompts.frame("\n".join(lines[start:])))
            # The bridge offers no answers to it any more. One of the version before says "more".
            self.assertTrue(part is None or part.preview and part.prompt["more"])
            prompt = part.prompt if part else dict(parse(agent, view).prompt, more=True)
            world = self.world([session("a", agent, "问题", "app", "needs_you", prompt=dict(prompt, id="p0"))])
            page = world.desk.last
            self.assertFalse(page.consent or page.offers("yes") or page.offers("no") or page.offers("pick:1"), agent)
            self.assertEqual(world.desk.answering(world.desk.rows[0]), "elsewhere")
            self.assertFalse(world.key("y", "n").answers())
            self.assertEqual(world.key("enter").calls, [("focus", "w1:a")])

    def test_real_prompts(self):
        """Every prompt that the bridge reads from the lab's saved screens, in the smallest, the largest and one other window."""
        found = real_prompts()
        self.assertGreater(len(found), 40)
        shown = dict.fromkeys(SIZES, 0)
        for n, (key, prompt) in enumerate(found.items()):
            for size in (SIZES[0], SIZES[1+n % 3], SIZES[-1]):
                world = self.one(*size, prompt=prompt)
                self.whole(world, (key, size))
                missing = lost(prompt, card(world))
                if world.desk.last.consent:
                    self.assertEqual(missing, [], (key, size))
                    shown[size] += 1
                    world.key("y")
                    option = asks.options(prompt)[0]
                    self.assertEqual(world.answers()[0][3], option["id"], key)
                    if prompt["kind"] == "approval":
                        self.assertEqual(option["role"], "accept", key)
                else:
                    self.assertFalse(world.desk.last.offers("yes") or world.desk.last.offers("no"), (key, size))
                    self.assertTrue(world.desk.last.offers("go:w1:rel"), (key, size))
                    self.assertFalse(world.key("y", "n").answers(), (key, size))
        self.assertGreater(shown[160, 44], len(found)-12, "a large window shows nearly all of them")
        self.assertGreater(shown[60, 20], len(found)//2)

    def test_what_is_too_long(self):
        long = "\n".join(f"line {i}" for i in range(90))
        base = approve("ls", tag="x")
        plan = dict(id="pl", fp="f", kind="plan", title="Would you like to proceed?", options=base["options"], freeText=False)
        for prompt in (approve(LONG*2, tag="l"), dict(base, diff="\n".join("+"+s for s in long.split("\n")), title="Accept this file edit?"),
                       dict(plan, detail=long), choose(LONG*2, [("a", None), ("b", None)]), choose("q", [("a", LONG*3), ("b", None)]),
                       choose("q", [(LONG*3, None), ("b", None)]), dict(base, options=[base["options"][0], dict(id="9", label=LONG*3, role="accept_more")]),
                       choose("Submit answers", [("Submit answers", None)], "r", detail=long)):
            for size in SIZES[::2]:
                for press in ([], ["v"]):
                    world = self.one(*size, prompt=prompt).key(*press)
                    self.whole(world, size)
                    text = world.screen.text()
                    self.assertTrue(lost(prompt, text))
                    first = "\n".join("".join(c[0] for c in row[:size[0]//3]) for row in world.screen.cells) if press else text
                    self.assertIn("到会话里看完再回答", bare(first), (size, press, prompt["title"][:30], text))
                    self.assertFalse(world.key("y", "n", "y").answers())
                    self.assertFalse(world.desk.last.offers("yes") or world.desk.last.offers("no"))
                    self.assertEqual(world.key("enter").calls[-1], ("focus", "w1:rel"))

    def test_the_card_grows_before_it_gives_up(self):
        command = " && ".join(f"./step-{i}" for i in range(28))
        world = self.world([dict(busy()[0], prompt=approve(command, tag="g", always=""))]+busy()[1:], 80, 24)
        world.key("down")
        self.assertEqual(lost(world.sessions[0]["prompt"], card(world)), [])
        self.assertEqual(world.key("y").answers()[0][2], "pg")

    def test_plan_without_text(self):
        prompt = dict(id="e", fp="f", kind="plan", title="Implement this plan?", freeText=False,
                      options=[dict(id="1", label="Yes, implement this plan", role="accept")])
        world = self.one(prompt=prompt)
        self.assertIn("计划在会话里", world.text())
        self.assertFalse(world.key("y").answers())

    def test_environment_and_diff_lines(self):
        prompt = approve("ls", tag="e", title="Would you like to run the following command?")
        prompt["note"] = "Environment: production-eu\n\nit has to be there\nnow"
        rows = [row.strip() for row in card(self.one(prompt=prompt)).split("\n")]
        at = rows.index("想运行  ls")
        self.assertEqual(rows[at+1:at+4], ["环境：production-eu", "说明：it has to be there", "now"])
        diff = "--- a/x.sql\n+++ b/x.sql\n@@ -1,2 +1,2 @@\n--- drop table users;\n+++ keep = 1\n select 1;"
        world = self.one(160, 44, prompt=dict(approve("", tag="d", title="Do you want to make this edit to x.sql?"), detail="x.sql", diff=diff))
        for line in ("--- drop table users;", "+++ keep = 1"):
            self.assertIn(line, world.text())
        ask = asks.Ask(dict(approve("ls"), diff="--- first removed\n+two\n+++ three"))
        self.assertEqual([line.text for line in ask.lines[1:]], ["--- first removed", "+two", "+++ three"], "no header, so nothing is taken away")

    def test_a_description_is_not_the_command(self):
        """Claude Code writes a line of its own above the command. What runs comes first and is printed bold."""
        prompt = approve("make index\n\nmake clean", tag="d") | dict(note="Refresh the sample index")
        world = self.one(prompt=prompt)
        rows = [row.strip() for row in card(world).split("\n")]
        at = next(i for i, row in enumerate(rows) if row.startswith("想运行"))
        self.assertEqual(rows[at:at+4], ["想运行  make index", "", "make clean", "说明：Refresh the sample index"])
        self.assertIn("想运行  make index make clean", asks.Ask(prompt).summary)
        self.assertEqual(len(world.key("y").answers()), 1)

    def test_every_part_is_accounted_for(self):
        """If the home ever forgets a line while it takes a request apart, the request cannot be answered."""
        prompt = approve("ls", tag="n") | dict(note="List it\nall", warning="Careful")
        with patch.object(asks.Ask, "_note", lambda self, lines: None):
            world = self.one(prompt=prompt)
            self.assertIn("请求在会话里，看过再回答", world.text())
            self.assertFalse(world.key("y").answers())
        self.assertTrue(self.one(prompt=dict(prompt, id="again")).key("y").answers())

    def test_a_warning_is_never_folded(self):
        """It stands below the note, with a sign and in a colour of its own, whatever else has no room."""
        warning = "Quoted text in this command can't be checked before it runs, so look at it closely.\nIt also writes a file."
        prompt = approve('echo "$(date +%s)" > ink56.txt', tag="w") | dict(note="Write the time to ink56.txt", warning=warning)
        for size in SIZES+ODD:
            for keys_ in ([], ["v"]):
                world = self.one(*size, prompt=prompt).key(*keys_)
                self.whole(world, size)
                if world.desk.last.consent:
                    self.assertEqual(lost(prompt, card(world)), [])
                    text = card(world)
                    self.assertLess(text.index("echo"), text.index("说明："))
                    self.assertLess(text.index("说明："), text.index("⚠"))
                    page = world.desk.last
                    spots = [(x, y, line) for x, y, line, part in page.claims if part[0] == "warning"]
                    for x, y, line in spots:
                        self.assertEqual({page.cells[y][x+i][1] for i, c in enumerate(line) if c != " "}, {paint.LAMP})
                    self.assertEqual(page.cells[spots[0][1]][spots[0][0]-2][:2], ("⚠", paint.LAMP))
                    self.assertEqual(len(world.key("y").answers()), 1)
                else:
                    self.assertTrue(keys_ and (size[0] < 100 or size[1] < 40) or size[1] < 20, size)
        parsed = [p for p in real_prompts().values() if p.get("warning")]
        self.assertTrue(parsed, "the bridge has read one from a real screen")
        for real in parsed:
            for size in SIZES:
                world = self.one(*size, prompt=real)
                self.assertIn("⚠ "+real["warning"].split()[0], world.screen.text())
                self.assertTrue(world.desk.last.consent)
        for size in SIZES:
            world = self.one(*size, prompt=dict(prompt, detail=LONG*2))
            self.assertIn("⚠ Quoted text", world.screen.text())
            self.assertIn("It also writes a file.", world.screen.text(), "the command is cut, the warning is not")
            self.assertIn("到会话里看完再回答", world.screen.text())
            self.assertFalse(world.key("y").answers())
            world.key("down")
            self.assertIn("⚠ 想运行", world.screen.text(), "and a request that is not chosen has the sign")

    def test_characters_that_hide_something(self):
        for command in ("rm \u202etxt.exe", "ls\x1b[2J", "a\u200bb", "echo \U0001f1e9"):
            world = self.one(prompt=approve(command, tag="odd"))
            self.whole(world)
            self.assertIn("\ufffd", world.text())
            self.assertIn("有些字符这里显示不了", world.text())
            self.assertFalse(world.key("y", "n").answers(), ascii(command))
        self.assertTrue(self.one(prompt=approve("echo 👩‍💻", tag="ok")).key("y").answers())


class Receipts(Case):
    def test_exact_words(self):
        deny = dict(id="6", label="No, and always deny for commands that start with 'rm'", role="neutral")
        prompt = approve("rm x", tag="w")
        prompt["options"].append(deny)
        world = self.one(160, 44, prompt=prompt).key("right", "right", "right", "y")
        self.assertEqual(world.answers()[0][3], "6")
        self.assertIn("已选「No, and always deny for commands that start with 'rm'」，正在送达", world.text())
        self.assertNotIn("批准", world.text())
        world.finish()
        self.assertIn("✓ 选「No, and always deny", world.text())
        prompts = {k: v for k, v in real_prompts().items() if v["kind"] == "approval"}
        self.assertTrue(any(o["role"] == "neutral" for p in prompts.values() for o in p["options"]), "agy-command-deny is among them")
        for p in prompts.values():
            for o in p["options"]:
                says = asks.said(p, o)
                self.assertEqual(says == "批准", o["role"] == "accept" and o is asks.options(p)[0])
                self.assertTrue(says != "拒绝" or o["role"] == "reject")
                self.assertTrue(says in ("批准", "拒绝") or o["label"] in says)

    def test_unresolved_results_stay(self):
        for state, words in (("unknown", "不确定有没有批准"), ("rejected", "没有批准")):
            for size in SIZES+[(50, 26), (92, 19)]:
                world = self.one(*size)
                if size[0] < 60 or size[1] < 20:        # no answers here, so the result comes from before
                    world.desk.outcomes = [dict(n=1, pane="w1:rel", tid="term_rel", who=world.desk.row("w1:rel")["who"], id="prel",
                                                title="发布 2.4 版本", text=words+"。操作结果未确认。")]
                    world.sessions[0]["state"] = "working"
                    world.news()
                else:
                    world.key("y")
                    ticket = world.answers()[0][-1]
                    ticket.message, ticket.state = "操作结果未确认。", state
                    del world.sessions[0]["prompt"]
                    world.news(state="working")         # both in the same round
                self.assertIn(words, world.screen.text(), (state, size))
                world.settle(60)
                self.assertIn(words, world.screen.text())
                self.assertIn("发布 2.4 版本", world.screen.text())
                world.sessions.pop(0)                   # the pane closes
                world.news()
                world.settle(2)
                self.assertIn(words, world.screen.text())
                self.whole(world, size)
                world.key("x")
                self.assertNotIn(words, world.screen.text())

    def test_pane_closes_before_the_result(self):
        world = self.one().key("y")
        ticket = world.answers()[0][-1]
        world.sessions.pop(0)
        world.news()
        world.settle(3)
        ticket.message, ticket.state = "操作结果未确认。", "unknown"
        world.turn().turn()
        self.assertIn("不确定有没有批准", world.text())

    def test_several_results_at_once(self):
        world = self.world(w=100, h=40).key("y", "down", "y") if False else self.world(w=100, h=40)
        world.key("y", "down")
        world.key("y")
        self.assertEqual(len(world.answers()), 2)
        for *_, ticket in world.answers():
            ticket.message, ticket.state = "说明。", "unknown"
        for r in world.sessions[:2]:
            r.pop("prompt")
            r["state"] = "working"
        world.news()
        self.assertEqual(len(world.desk.outcomes), 2)
        self.assertIn("不确定有没有选 jieba", world.text())
        self.assertIn("不确定有没有批准", world.text())

    def test_words_for_questions(self):
        world = self.world([dict(busy()[1])], 50, 26)
        self.assertIn("问你", world.text())
        labels = next(p["state_labels"] for m, p in world.metadata if p.get("pane_id") == "w1:seg")
        self.assertEqual(labels["blocked"], "问你")
        world = self.world([dict(busy()[0])], 50, 26, phone=dict(fakes.PHONE, route="relay"))
        self.assertIn("等你确认", world.text())
        self.assertNotIn("中继", world.text())


class Input(Case):
    PARTS = [(b"y", [("key", "y")]), (b"\x1b[A", [("key", "up")]), (b"\x1b[1;2B", [("key", "down")]),
             (b"\x1b[200~yes n\x1b[ y\xe4\xb8\xad\x1b[201~", [("paste", "yes n\x1b[ y中")]), (b"\x1b[200~\x1b[201~", [("paste", "")]),
             (b"\x1b[<0;12;5M", [("mouse", (0, 11, 4, 0))]), (b"\x1b[<0;12;5m", []), (b"\x1b]11;rgb:yy/nn\x07", []),
             (b"\x1b]0;y\x1b\\", []), (b"\x1bP1$ry\x1b\\", []), (b"\x1b_Gy\x1b\\", []), (b"\x1b[?62;y", []), (b"\x1b[27;5;121~", []),
             (b"\x1b[121u", []), (b"\x1b[Myyy", []), (b"\x1bOC", [("key", "right")]), ("é中👍".encode(), [("key", "é"), ("key", "中"), ("key", "👍")]),
             (b"\x1b[I", [("focus", True)]), (b"\x1b[5~", [("key", "pageup")]), (b"\x1b[9999;9999;9999;y", [])]

    def test_any_split(self):
        """However a stream is cut, with pauses in every place, it means the same."""
        rng, now = random.Random(1), [0.0]
        for _ in range(6000):
            chosen = [rng.choice(self.PARTS) for _ in range(rng.randrange(1, 6))]
            data, want = b"".join(p for p, _ in chosen), [e for _, es in chosen for e in es]
            decoder, got, i = keys.Decoder(lambda: now[0]), [], 0
            while i < len(data):
                j = i+rng.randrange(1, 9)
                got += decoder.feed(data[i:j])
                i = j
                # An Escape and a letter some time later are two keys, so there the pause stays short.
                # And one that stands alone inside a paste, for long, is a key as well.
                quick = data[j-1:j] == b"\x1b" and (data[j:j+1] == b"O" or decoder.rescue)
                now[0] += rng.choice([0, .001, .05]+([] if quick else [.9, 5]))
                got += decoder.expire()
            # A click whose bytes come too slowly is left out. Nothing else is, and nothing is added.
            mice = [e for e in got if e[0] == "mouse"]
            self.assertLessEqual(len(mice), sum(e[0] == "mouse" for e in want))
            self.assertEqual([e for e in got if e not in (("key", "esc"), ("stuck", None), *mice)],
                             [e for e in want if e[0] != "mouse"], data)

    def test_a_paste_never_answers(self):
        payload = b"yes, y\nn y y"
        whole = b"\x1b[200~"+payload+b"\x1b[201~"
        for cut in range(1, len(whole)):
            for pause in (.02, 3):
                world = self.one()
                later(1)
                world.turn(whole[:cut])
                later(pause)
                world.turn()
                world.turn(whole[cut:]).turn()
                self.assertFalse(world.client.sent or world.calls, (cut, pause))
                self.assertEqual(world.decoder.state, "keys")

    def test_a_lost_end_is_survived(self):
        now = [0.0]
        decoder = keys.Decoder(lambda: now[0])
        self.assertEqual(decoder.feed(b"\x1b[200~abc"), [])
        now[0] = 1.9
        self.assertEqual(decoder.expire(), [])
        now[0] = 2
        self.assertEqual(decoder.expire(), [("stuck", None)])
        self.assertFalse(decoder.pending, "it is told once")
        now[0] = 5
        self.assertEqual(decoder.feed(b"\x1b"), [])
        now[0] = 5.4
        self.assertEqual(decoder.expire(), [])
        now[0] = 5.5
        self.assertEqual(decoder.expire(), [("broken", None), ("key", "esc")])
        self.assertEqual(decoder.feed(b"q"), [("key", "q")])
        decoder.feed(b"\x1b]0;never ends")
        now[0] = 6
        decoder.feed(b"\x1b")
        self.assertEqual(decoder.feed(b"[A"), [("key", "up")])

    def test_escape_alone(self):
        now = [0.0]
        decoder = keys.Decoder(lambda: now[0])
        self.assertEqual(decoder.feed(b"\x1b"), [])
        self.assertEqual(decoder.expire(), [])
        now[0] = .02
        self.assertEqual(decoder.expire(), [("key", "esc")])
        self.assertEqual(decoder.feed(b"\x1b\x1b[A"), [("key", "esc"), ("key", "up")])

    def test_p_after_leaving_help(self):
        world = self.world(quiet()).key("?", "esc")
        self.assertFalse(world.desk.view)
        with patch.object(world.desk, "switch_access") as access:
            world.key("P", wait=3)
            access.assert_called_once()
        world.key("j", "enter")
        self.assertEqual(world.calls, [("focus", "w1:dep")])

    def test_unfinished_terminal_text(self):
        for start in (b"]", b"P", b"^", b"_", b"X"):
            world = self.one()
            world.turn(b"\x1b"+start+b"1;")
            later(3)
            world.turn().turn(b"CyT\r")
            self.assertFalse(world.calls or world.answers())
            world.key("esc")
            self.assertEqual(world.decoder.state, "keys", start)
            world.key("j", "enter")
            self.assertEqual(world.calls, [("focus", world.desk.last.numbers[1])])
        world = self.one().key("?", "esc")
        later(3)
        world.turn(b"P1$ryCT\r\x1b\\")
        self.assertFalse(world.calls or world.answers())
        world.key("r").turn(b"\x1b]0;reply\x1b")
        later(.5)
        world.turn().turn(b"\\T")
        self.assertEqual(world.desk.draft, "T")
        self.assertFalse(world.calls)

    def test_a_wheel_report_belongs_to_the_window(self):
        world = self.world(quiet())
        before = world.desk.picked
        world.turn(b"\x1b[<65;999;999M")
        self.assertEqual(world.desk.picked, before)
        world.turn(b"\x1b[<65;1;1M")
        self.assertNotEqual(world.desk.picked, before)

    def test_no_shortcuts_from_a_broken_paste(self):
        start, end = b"\x1b[200~", b"\x1b[201~"
        for marker in (start, end):
            for cut in range(1, len(marker)):
                world = self.one()
                if marker == start:
                    world.turn(start[:cut])
                    later(.55)
                    world.turn().turn(start[cut:])
                else:
                    world.turn(start)
                world.turn(b"abc")
                later(2.5)
                world.turn().turn(b"\x1b")
                later(.55)
                world.turn()
                for key in (b"\t", b"C", b"T", b"\r", b"1", b"y", b"n"):
                    later(1.1)
                    world.turn(key).turn()
                if marker == end:
                    world.turn(end[:cut])
                    later(.55)
                    world.turn().turn(end[cut:])
                else:
                    world.turn(end)
                self.assertFalse(world.calls or world.client.sent, (marker, cut))
                world.key("down", "up", wait=1.1).key("T")
                self.assertEqual([call[0] for call in world.calls], ["launch"])


class Confirmations(Case):
    def test_remote_and_accounts_pass_the_gate(self):
        world = self.world(quiet())
        later(1)
        world.turn(b"mcy")
        world.turn(b"y")
        self.assertEqual(world.calls, [])
        world.key("y")
        self.assertEqual(world.calls[-1][:2], ("remote", "codex"))
        with patch.object(accounts.Manager, "begin") as begin:
            world = self.world(quiet()).key("u", "down")
            later(1)
            world.turn(b"\r\r").turn()
            for _ in range(40):
                later(.033)
                world.turn(b"\r")
            self.assertFalse(begin.called)
            self.assertIn("松开一秒再按", world.text())
            world.key("enter")
            self.assertEqual(begin.call_count, 1)

    def test_long_confirmation_is_read_first(self):
        world = self.world(quiet(), 60, 20).key("m", "c")
        world.resize(60, 12)
        self.assertFalse(world.desk.last.offers("confirm") and world.desk.subpage.scroll == 0 and
                         "remote-control" not in world.text())
        for _ in range(12):
            world.key("down")
        self.assertTrue(world.desk.last.offers("confirm"))


class Background(Case):
    def test_the_loop_never_waits(self):
        """Every slow function hangs. Keys still move, pages still open, nothing is lost."""
        world = self.world(busy())
        world.hands.stuck = True
        world.key("down", "down")
        self.assertEqual(world.desk.picked, "w1:fug")
        world.key("?")
        self.assertIn("回答请求", world.text())
        world.key("esc", "m")
        self.assertIn("远程控制", world.text())
        world.key("esc", "u")
        self.assertIn("账号与用量", world.text())
        world.key("esc", "o")
        self.assertIn("正在读取", world.text())
        world.key("esc", "c", "enter")
        self.assertEqual(world.calls, [])
        world.desk.next = 0
        world.turn()
        later(2.6)
        world.turn().turn()
        self.assertIn("连不上 Herdr", world.text())
        world.hands.release()
        world.settle(6)
        self.assertNotIn("连不上 Herdr", world.text())

    def test_a_real_thread(self):
        """With real time: a Herdr that hangs for a while does not hold up the keys."""
        with patch.object(desk_module.time, "monotonic", fakes.REAL):
            free = threading.Event()
            world = World(busy())
            d = world.desk
            d.hands = hands.Hands()
            calls = []
            started = threading.Event()

            def slow():
                started.set()
                free.wait(5)
                calls.append("look")
                return fakes.REAL(), world.snapshot()

            with patch.object(desk_module, "look", slow), patch.object(desk_module.sys, "stdout", io.StringIO()):
                d.next = 0
                d.tick()
                self.assertTrue(started.wait(2))
                spent = []
                for key in ("down", "up", "?", "esc", "v", "v", "/", "a", "esc")*3:
                    at = fakes.REAL()
                    d.take_input([("key", key)])
                    d.tick()
                    spent.append(fakes.REAL()-at)
                self.assertLess(max(spent), .05)
                self.assertEqual(calls, [])
                free.set()
                end = fakes.REAL()+3
                while not calls or d.hands.busy("look"):
                    self.assertLess(fakes.REAL(), end)
                    d.hands.take()
                self.assertEqual(d.faults, [])

    def test_late_and_failing_jobs(self):
        real = hands.Hands()
        with patch.object(hands.time, "monotonic", fakes.REAL):
            seen = []
            real.ask("a", lambda: 1/0, failed=lambda e: seen.append(type(e)), limit=2)
            real.ask("b", lambda: "fine", then=seen.append, limit=2)
            self.assertFalse(real.ask("b", lambda: "twice", then=seen.append))
            gate_ = threading.Event()
            real.ask("c", gate_.wait, 2, then=seen.append, failed=lambda e: seen.append(str(e)), limit=.05)
            real.ask("d", lambda: seen.append("must not run"), failed=lambda e: seen.append(str(e)), limit=.05)
            end = fakes.REAL()+3
            while len(seen) < 4 and fakes.REAL() < end:
                real.take()
            gate_.set()
            end = fakes.REAL()+1
            while real.open and fakes.REAL() < end:
                real.take()
            self.assertEqual(seen, [ZeroDivisionError, "fine", "late", "late"])

    def test_processes_without_the_bridge(self):
        rows = [session(f"s{i}", "claude", f"会话 {i}", "app", "idle") for i in range(60)]
        world = self.world(rows, client=False).settle(4)
        world.inspections.clear()
        start = Clock.t
        for _ in range(400):
            later(.025)
            world.turn()
        times = [t for t, _ in world.inspections]
        self.assertTrue(all(sum(a <= t < a+1 for t in times) <= 4 for a in times), "at most four in a second")
        self.assertGreater(len({p for _, p in world.inspections}), 30, "and each gets its turn")
        self.assertLess(world.hands.log.count("look"), 12+(Clock.t-start)//1)
        with_bridge = self.world(rows).settle(4)
        self.assertFalse(with_bridge.inspections)

    def test_deadlines_lie_ahead(self):
        """In no state does the loop spin."""
        def states():
            yield self.world(quiet())
            yield self.world(busy())
            yield self.world(quiet(), client=False)
            world = self.world(quiet())
            world.dead = True
            yield world.settle(1)
            world = self.world([])
            world.client.online, world.client.changed = False, True
            world.dead = True
            world.desk.s = {}                   # the first snapshot never came
            yield world
            world = self.world(busy())
            world.client.online, world.client.sessions, world.client.changed = False, [], True
            yield world.turn()
            yield self.world(busy(), focused="w1:rel")
            yield self.one().key("right", "y")
            world = self.world(quiet())
            world.hands.stuck = True
            yield world.key("o")

        for i, world in enumerate(states()):
            rounds, end = 0, Clock.t+40
            while Clock.t < end:
                world.turn()
                self.assertGreater(world.wake, Clock.t, i)
                Clock.t = world.wake
                rounds += 1
            self.assertLess(rounds, 400, i)

    def test_nothing_moves_nothing_is_sent(self):
        world = self.world(quiet())
        for _ in range(5):
            world.settle()
            self.assertEqual(world.output, "")
        world = self.world(busy()[2:5], 100, 30).settle()
        # Two advances can land on the same colour.
        Clock.t = (world.desk.frame+1)*.4+.001
        world.output = ""
        world.turn()
        self.assertTrue(0 < len(world.output) < 400, len(world.output))

    def test_account_helper_is_followed_closely(self):
        class Helper:
            code = None

            def poll(self):
                return self.code

        world = self.world(quiet()).key("u")
        manager = world.desk.manager
        manager.worker, manager.target, manager.target_kind = Helper(), "x", "codex"
        world.desk.files_at = Clock.t
        for _ in range(4):
            world.turn()
            self.assertLessEqual(world.desk.files_at-Clock.t, .5)
            later(.5)
        Helper.code = 10
        world.turn().turn()
        self.assertIsNone(manager.worker)
        self.assertIn("已取消", world.text())

    def test_missing_limit_is_not_called_unlimited(self):
        world = self.world(quiet()).key("u")
        manager = world.desk.manager
        row = manager.rows[1]
        row["usage"] = {k: v for k, v in row["usage"].items() if not k.startswith("fiveHour")}
        world.desk.dirty = True
        self.assertIn("没有返回", world.turn().text())
        self.assertNotIn("不限", world.text())
        row["plan"] = "pro"
        world.desk.dirty = True
        self.assertIn("不限", world.turn().text())


class Herdr(Case):
    """The event stream, the report to the sidebar and single requests, over a private socket."""

    def serve(self, *chunks, keep=False):
        folder = tempfile.mkdtemp(prefix="desk-")
        path = folder+"/s"
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen(1)

        def run():
            conn, _ = server.accept()
            conn.recv(65536)
            try:
                for chunk in chunks:
                    if isinstance(chunk, float):
                        threading.Event().wait(chunk)
                    else:
                        conn.sendall(chunk)
            except OSError:
                pass                # the other side has given up, which is the point
            if keep:
                self.addCleanup(conn.close)
            else:
                conn.close()
            server.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        return patch.object(runtime, "SOCK", path)

    ACK = b'{"id":"desk-watch","result":{"type":"subscription_started"}}\n'

    def test_events_with_the_acknowledgement(self):
        with self.serve(self.ACK+b'{"event":"pane_focused","data":{"pane_id":"w1:p9"}}\n', keep=True):
            watch = runtime.Watch()
            news, panes, opened = watch.read()
            self.assertEqual((news, opened), ({"focus"}, "w1:p9"))
            watch.close()

    def test_broken_streams(self):
        for line in (b"[1]\n", b"7\n", b"{oops\n", b'{"event":"events_lost"}\n', b'{"error":{"code":"x"}}\n',
                     b'{"event":"pane_updated","data":{"pane":3}}\n'):
            with self.serve(self.ACK+line, keep=True):
                watch = runtime.Watch()
                self.assertRaises(OSError, watch.read)
                watch.close()
        with self.serve(self.ACK, b"x"*4096, keep=True), patch.object(runtime, "LINE", 1000):
            watch = runtime.Watch()
            threading.Event().wait(.05)
            self.assertRaises(OSError, watch.read)
            watch.close()

    def test_a_lost_stream_starts_over(self):
        class Watch:
            def fileno(self):
                return 0

            def read(self):
                raise OSError("lost")

            def close(self):
                pass

        world = self.world(quiet())
        count = len(world.metadata)
        self.assertGreater(count, 5)
        world.desk.watch = Watch()
        world.desk.herdr_news()
        self.assertIsNone(world.desk.watch)
        world.settle(1)
        self.assertGreaterEqual(len(world.metadata), 2*count, "the sidebar is told everything again")
        self.assertEqual(world.metadata[count][1]["tokens"]["hd_home"], "1")

    def test_report_in_turns(self):
        publisher, sent = runtime.Publisher(), []
        plan = {("pane", f"p{i}"): dict(tokens={}) for i in range(10)}

        def slow(method, **params):
            later(.3)
            sent.append(params["pane_id"])

        with patch.object(runtime, "api", slow):
            self.assertTrue(publisher.push(plan))
            self.assertLessEqual(len(sent), 5)
            while publisher.push(plan):
                pass
            self.assertEqual(sent, [f"p{i}" for i in range(10)])
            self.assertFalse(publisher.push(plan))
            self.assertEqual(len(sent), 10)

    def test_a_request_has_one_deadline(self):
        with patch.object(runtime.time, "monotonic", fakes.REAL), patch.object(runtime, "LIMIT", .4), \
                self.serve(b"{", *[.1, b" "]*20):
            at = fakes.REAL()
            self.assertRaises(OSError, API, "session.snapshot")
            self.assertLess(fakes.REAL()-at, 1)

    def test_an_assistant_is_never_the_home(self):
        self.assertFalse(runtime.home(dict(label="Herdr · 首页", agent="claude")))
        self.assertTrue(runtime.home(dict(label="Herdr · 首页", agent=None)))

    def test_no_way_to_close_tabs(self):
        files = {p.name: p.read_text() for p in (Path(runtime.__file__).parent).glob("*.py")}
        # Fugato Live exits on its own. A pane id can already belong to a shell.
        self.assertNotRegex(files.pop("live_window.py"), r"(?:tab|pane|workspace)\.close\b")
        self.assertNotRegex("".join(files.values()), r"(tab|pane|workspace)\.close\b|renew")


API = runtime.api


class Access(Case):
    """How new sessions start: with every permission, or asking. One word where they are started."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, HERDR_DESK_STATE=tempfile.mkdtemp(prefix="desk-access-")))
        self.file = Path(os.environ["HERDR_DESK_STATE"])/"settings.json"

    def test_one_word_wherever_something_starts(self):
        for make in (busy, quiet, lambda: []):
            for size in SIZES+[(46, 26), (92, 20), (40, 16)]:
                world = self.world(make(), *size)
                self.assertIn("放行", world.text(), size)
                self.assertNotIn("询问", world.text().replace("不再询问权限", ""), size)
                world.click("access")
                self.assertIn("询问", world.text(), size)
                self.assertNotIn("放行", world.text(), size)
                self.whole(world, size)
                self.assertFalse(world.calls, "nothing starts by it")
                world.key("p")
                self.assertIn("不再询问权限，也信任这个文件夹", world.text(), (size, "what it means"))
        world = self.world(quiet(), 120, 40)
        world.desk.folders(runtime.BASE)
        world.settle().key("p")
        self.assertIn("按需询问", world.text())
        self.assertEqual(world.desk.view, "dirs")

    def test_ask_follows_the_mac_settings(self):
        world = self.world(quiet()).key("p")
        self.assertIn("按需询问", world.text())
        self.assertIn("按 Mac 上的设置，需要时来问你", world.text())
        self.assertIn("按需询问", world.key("?").text())
        world.key("esc", ",").click("row:claude.access")
        self.assertIn("按需询问", world.text())
        self.assertIn("按 Mac 上的设置，需要时来问你", world.text())

    def test_new_sessions_get_it(self):
        world = self.world(quiet())
        for key, given in (("C", "full"), ("p", None), ("G", "ask"), ("a", "ask"), ("P", None), ("A", "full")):
            world.key(key).settle(1)
            if given:
                self.assertEqual((world.calls[-1][0], world.how[-1]), ("launch", dict(access=given)), key)
        world.key("T").settle(1)
        self.assertEqual((world.calls[-1][1], world.how[-1]), ("", {}), "a shell knows no permissions")

    def test_remembered(self):
        self.world(quiet()).key("p")
        kept = json.loads(self.file.read_text())
        self.assertEqual({k: v for k, v in kept.items() if k != "undo"}, {k+".access": "ask" for k in ("claude", "codex", "agy")})
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual([f.name for f in self.file.parent.iterdir()], ["settings.json"], "nothing is left behind")
        self.assertEqual(self.world(quiet()).desk.access, "ask", "after a restart")
        self.file.unlink()
        self.file.mkdir()
        world = self.world(quiet()).key("p")
        self.assertEqual(world.desk.access, "full", "what was not kept does not hold")
        self.assertIn("没能保存", world.text())
        self.assertEqual([f.name for f in self.file.parent.iterdir()], ["settings.json"])

    def test_where_the_home_of_3_0_kept_it(self):
        old = self.file.with_name("access.json")
        old.write_text('{"access": "ask"}')
        world = self.world(quiet())
        self.assertEqual(world.desk.access, "ask")
        self.assertEqual(world.key("p").desk.access, "full")
        self.assertEqual(self.world(quiet()).desk.access, "full")
        self.assertEqual(old.read_text(), '{"access": "ask"}')

    def test_the_commands_of_herdr_read_it(self):
        look.put({"codex.access": "ask", "codex.model": "gpt-6.2-sol", "claude.effort": "high"})
        given = {}
        with patch.object(desk_module, "snapshot", lambda: {}), patch.object(desk_module, "current", lambda *_: dict(pane_id="w1:p2")), \
                patch.object(desk_module, "home", lambda _: False), \
                patch.object(desk_module, "launch", lambda ref, kind, force, place, **how: given.update({kind: how})):
            for kind in ("codex", "claude", "agy"):
                desk_module.main(kind)
        self.assertEqual(given, dict(codex=dict(access="ask", model="gpt-6.2-sol"), claude=dict(access="full", effort="high"),
                                     agy=dict(access="full")))


class Phone(Case):
    """The page 手机: one state, one next step. The host is a fake, nothing is opened or copied."""
    PLACES = SIZES+[(117, 43), (73, 39), (46, 26), (92, 20), (40, 16), (30, 12), (30, 7)]
    SAYS = dict(starting="正在连上 Tailscale", needs_login="先登录 Tailscale", login_url="先登录 Tailscale", no_phone="还没有看到手机",
                two_phones="允许哪台手机？", away="不在线", direct="已连接，在用 App，直连 18 毫秒", relay="已连接，在用 Safari，中继 86 毫秒",
                paused="已暂停", closed="手机接入已关闭", gone="Herdr Link 没有在运行", unreachable="Herdr 现在没有回应",
                info="未能保存设备授权", hint="直连 18 毫秒（5 次）")

    open_login = staticmethod(phone_page.open_login)      # the real one, before a world replaces it

    def page(self, case, w=117, h=43, **fields):
        world = self.world(quiet(), w, h, link=FakeLink(case, **fields), phone={}).settle(9)
        return world.key("i").settle(1)

    def test_every_state_in_every_window(self):
        for case in FakeLink.cases:
            for size in self.PLACES:
                world = self.page(case, *size)
                self.whole(world, (case, size))
                self.assertFalse(world.desk.faults, (case, size))
                self.assertFalse(world.link.calls, "looking does nothing")
                for press in ("tab", "tab", "tab", "f", "down", "up", "n", "esc", "esc"):
                    world.key(press)
                    self.whole(world, (case, size, press))
                if size[1] >= 16:       # without any colour, the words alone say what is going on
                    self.assertIn(self.SAYS[case], bare_lines(self.page(case, *size).text()), (case, size))

    def test_two_rare_states(self):
        for size in self.PLACES:
            world = self.page("needs_login", *size, state="NeedsMachineAuth")
            self.whole(world, size)
            self.assertEqual(world.key("enter").link.calls, [], "only the administrator can do that")
            self.assertIn("批准这台 Mac", world.text())
            gone = self.page("two_phones", *size, chosen="lost")
            self.whole(gone, size)
            self.assertIn("允许过的手机不在", gone.text())
            self.assertEqual(gone.key("enter").link.calls, [])
        self.assertEqual(self.page("two_phones", chosen="lost").key("n", "enter").settle(1).key("y").link.calls, [("allow", "one")])
        self.assertEqual(self.page("two_phones", chosen="lost").key("v").settle(1).key("y").link.calls, [("revoke",)])

    def test_ways_to_the_page(self):
        world = self.world(quiet(), 117, 43, link=FakeLink("direct"), phone={}).key("m", "h")
        self.assertEqual(world.desk.view, "phone")
        self.assertIn("小禾的 iPhone", world.text())
        self.assertIn("系统 SSH", world.key("esc", "m").text())
        self.assertIn("ssh -t ich@mac.local", world.key("s").text())
        given = []
        with patch.object(desk_module, "open_home", lambda: "w1:home"), patch.object(desk_module, "api", lambda m, **p: given.append(p)):
            desk_module.main("phone")
        self.assertTrue(given[0]["tokens"]["hd_page_request"].startswith("phone."))
        world = self.world(quiet(), 117, 43, link=FakeLink("direct"), phone={})
        real = world.snapshot
        world.snapshot = lambda: (lambda s: s | dict(panes=[p | dict(tokens=(p.get("tokens") or {}) | given[0]["tokens"])
                                                            if p["pane_id"] == "w1:home" else p for p in s["panes"]]))(real())
        world.settle(40)
        self.assertEqual(world.desk.view, "phone")

    def test_one_next_step(self):
        for case, call in (("needs_login", ("login",)), ("paused", ("allow", "one")), ("closed", ("start_app",)), ("gone", ("start_app",))):
            self.assertEqual(self.page(case).key("enter").link.calls, [call], case)
        for case in ("starting", "no_phone", "away", "direct", "relay", "hint"):
            self.assertEqual(self.page(case).key("enter").link.calls, [], case)
        world = self.page("hint").key("t", "p")
        self.assertEqual(world.link.calls, [("check",), ("pause",)])
        self.assertIn("正在暂停", world.text())
        world.link.show("paused")
        self.assertNotIn("正在", world.turn().text(), "the next state is the answer")
        self.assertEqual(self.page("closed").key("p", "t", "v", "l", "x", "n", "c", "y").link.calls, [])

    def test_sign_in_opens_only_the_page_that_was_asked_for(self):
        world = self.page("needs_login")
        world.link.show("login_url")
        self.assertFalse([c for c in world.turn().settle(1).calls if c[0] == "browser"], "it came by itself")
        world = self.page("needs_login").key("enter")
        self.assertIn("正在取登录页", world.text())
        world.link.show("login_url")
        world.turn().settle(1)
        world.link.show("login_url", rtt=1)
        world.turn().settle(1)
        self.assertEqual([c for c in world.calls if c[0] == "browser"], [("browser", "https://login.tailscale.com/a/example")])
        self.assertIn("已经在这台 Mac 的浏览器里打开", world.text())
        world = self.page("needs_login").key("enter").settle(19)
        self.assertIn("没有拿到登录页", world.key("tab", "down").settle(21).text())
        world.link.show("login_url")
        self.assertFalse([c for c in world.turn().settle(1).calls if c[0] == "browser"], "too late, nobody expects it")
        self.assertEqual(world.key("n").link.calls, [("login",)]*2)
        self.assertEqual(world.key("c").calls[-1], ("copy", "https://login.tailscale.com/a/example"))
        for bad in ("http://login.tailscale.com/", "https://login.tailscale.com.evil.example/", "file:///etc/passwd", ""):
            with patch.object(phone_page.subprocess, "run", lambda *a, **k: self.fail("opened")), self.assertRaises(ValueError):
                self.open_login(bad)

    def test_a_phone_is_allowed_once_and_deliberately(self):
        for size in ((117, 43), (73, 39), (46, 26), (80, 24)):
            world = self.page("two_phones", *size).key("enter")
            self.assertIn("小禾的 iPhone", world.text())
            self.assertIn("100.64.1.20", world.text())
            self.assertIn("运行命令", world.text())
            self.assertFalse(world.link.calls, "asked first")
            world = self.page("two_phones", *size)
            world.turn(b"\ry")
            self.assertFalse(world.settle(1).link.calls, "typed before the question was in view")
            self.assertEqual(world.settle(1).key("y").link.calls, [("allow", "one")], size)
            self.assertEqual(self.page("two_phones", *size).key("enter", "esc").settle(1).key("y").link.calls, [])
            world = self.page("two_phones", *size).key("down", "enter").settle(1).click("confirm")
            self.assertEqual(world.link.calls, [("allow", "two")], size)

    def test_the_question_ends_with_what_it_asks_about(self):
        for change in (dict(phones=[]), dict(phones=[dict(id="two", name="备用 iPhone", ip="100.64.1.21", online=True)]), dict(chosen="one", enabled=True)):
            world = self.page("two_phones").key("enter").settle(1)
            world.link.show("two_phones", **change)
            self.assertEqual(world.turn().settle(1).key("y").link.calls, [], change)
        world = self.page("two_phones").key("enter").settle(1)
        world.link.show("two_phones", phones=[dict(id="one", name="小禾的 iPhone", ip="100.64.1.99", online=True)])
        world.turn(b"y")
        self.assertFalse(world.link.calls, "another address than the one that was read")
        self.assertIn("100.64.1.99", world.settle(1).text())
        self.assertEqual(world.settle(1).key("y").link.calls, [("allow", "one")])
        world = self.page("two_phones").key("enter").settle(1)
        world.link.show("gone")
        self.assertFalse(world.turn().settle(1).key("y").link.calls)

    def test_a_strange_name_is_no_way_around(self):
        for name in ("i\u202ePhone", "", "长"*60, "a  b", "📱 Phone"):
            world = self.page("two_phones", 73, 39, phones=[dict(id="one", name=name, ip="100.64.1.20", online=True)]).key("enter").settle(1)
            self.assertFalse(world.desk.faults, name)
            self.assertIn("100.64.1.20", world.text(), "the address is always there")
            self.assertNotIn("\u202e", world.text())
            self.assertEqual(world.key("y").link.calls, [("allow", "one")], name)
        for size in ((30, 7), (40, 7)):     # no room to read it: no way to say yes
            self.assertFalse(self.page("two_phones", *size).key("enter").settle(1).key("y").link.calls, size)

    def test_what_ends_something_asks_once(self):
        for key, call, said in (("v", "revoke", "重新允许"), ("l", "logout", "授权也会撤销")):
            for case in ("hint", "direct", "paused"):
                world = self.page(case).key(key)
                self.assertFalse(world.link.calls)
                self.assertIn(said, world.text())
                self.assertEqual(world.settle(1).key("y").link.calls, [(call,)], (key, case))
        self.assertEqual(self.page("hint").key("x").link.calls, [("close",)], "one key turns it on again")
        world = self.page("direct").key("x")
        self.assertIn("只能在这台 Mac 上再打开", world.text())
        self.assertFalse(world.link.calls)
        self.assertEqual(world.settle(1).key("y").link.calls, [("close",)])

    def test_the_identity_of_the_app(self):
        app = dict(id="app", name="herdr-link", online=True)
        for case in ("hint", "direct", "away", "paused"):
            self.assertNotIn("内置连接", self.page(case).text())
            for size in self.PLACES:
                world = self.page(case, *size, second=app)
                self.whole(world, (case, size))
                self.whole(world.key("b"), (case, size))
            world = self.page(case, second=app).key("b")
            self.assertIn("移除手机 App 的内置连接？", world.text())
            self.assertFalse(world.link.calls)
            self.assertEqual(world.settle(1).key("y").link.calls, [("second.remove", "app")], case)
        self.assertIn("现在不在线", self.page("hint", second=dict(app, online=False)).text())
        self.assertFalse(self.page("hint").key("b").link.calls)
        # Replaced from the phone while the question is on the screen: Y no longer means that one.
        world = self.page("hint", second=app).key("b").settle(1)
        world.link.state["second"] = dict(app, id="new")
        self.assertFalse(world.key("y").link.calls)

    def test_another_phone(self):
        world = self.page("hint").key("n")
        self.assertIn("换成哪台手机？", world.text())
        self.assertFalse(world.key("enter").link.calls, "it is this one already")
        self.assertEqual(world.key("n", "down", "enter").settle(1).key("y").link.calls, [("allow", "two")])
        self.assertEqual(self.page("hint", phones=[dict(id="one", name="a", ip="100.64.1.20", online=True)]).key("n", "enter").link.calls, [])

    def test_the_code_is_whole_or_not_there(self):
        grid = qr("http://100.64.1.18/")
        n, seen = len(grid)+8, 0
        for w in (*range(34, 60, 5), 73, 76, 90, 117, 160):
            for h in range(7, 46, 3):
                world = self.page("hint", w, h).key("tab")
                cells = world.screen.cells
                white = [(x, y) for y, row in enumerate(cells) for x, c in enumerate(row) if "ffffff" in (c[1], c[2]) and c[0] in "▀▄ "]
                if not white:
                    self.assertNotIn("扫码", world.text(), (w, h))
                    continue
                seen += 1
                left, top = min(x for x, _ in white), min(y for _, y in white)
                got = []
                for y in range(top, top+(n+1)//2):
                    row = cells[y][left:left+n]
                    self.assertEqual(len(row), n, (w, h))
                    got += [[(c[1] if c[0] == "▀" else c[2]) == "000000" for c in row], [c[2] == "000000" for c in row]]
                self.assertEqual([r[4:-4] for r in got[4:4+len(grid)]], grid, (w, h))
                self.assertFalse(any(any(r[:4]+r[-4:]) for r in got) or any(map(any, got[:4]+got[4+len(grid):])), "a white margin")
        self.assertGreater(seen, 20)
        self.assertNotIn("二维码", self.page("hint", 46, 26).key("tab").text(), "nobody can scan the phone with itself")

    def test_addresses(self):
        world = self.page("hint")
        for want in ("100.64.1.18", "http://100.64.1.18/", "100.64.1.18"):
            self.assertEqual(world.key("c").calls[-1], ("copy", want))
            world.key("tab")
        self.assertNotIn("SHA256", world.key("left").text())
        self.assertIn("SHA256:example", world.key("f").text())
        self.assertNotIn("在手机上打开 ", self.page("direct").text().replace("怎么在手机上打开", ""), "connected, nobody needs it")
        self.assertIn("100.64.1.18", self.page("direct").key("tab").text())
        self.assertIn("网页还没有准备好", self.page("hint", webReady=False).key("tab").text())

    def test_the_line_on_the_home(self):
        said = dict(starting="正在连接", needs_login="要先登录 Tailscale", login_url="要先登录 Tailscale", no_phone="还没有手机", two_phones="等你允许一台手机",
                    away="手机不在线", direct="已连接，直连 18 毫秒", relay="已连接，中继 86 毫秒", paused="已暂停", closed="已关闭", gone="没有运行",
                    unreachable="可以连接", info="可以连接", hint="可以连接")
        for case, words in said.items():
            for size in ((160, 44), (100, 40), (80, 24)):
                world = self.world(quiet(), *size, link=FakeLink(case), phone={}).settle(9)
                short = phone_page.standing(world.link, {}).short
                self.assertIn(words if size[0] == 160 else "手机"+short, world.text(), (case, size))
                warm = {c[1] for row in world.screen.cells for c in row} & {paint.LAMP}
                self.assertEqual(bool(warm), case in ("needs_login", "login_url", "two_phones"), (case, size))
                self.assertFalse(world.link.calls)

    def test_coming_and_going_is_quiet(self):
        world = self.world(quiet(), 160, 44, link=FakeLink("hint"), phone=dict(fakes.PHONE)).settle(9)
        for case, words in (("direct", "直连 18 毫秒"), ("away", "手机不在线"), ("gone", "没有运行"), ("relay", "中继"), ("closed", "已关闭")):
            before = len(world.calls), world.desk.picked
            world.link.show(case)
            world.turn()
            self.assertIn(words, world.text())
            self.assertEqual((len(world.calls), world.desk.picked, world.desk.msg), (*before, ""))
        self.assertNotIn("旧版", self.page("gone").text())
        world = self.world(quiet(), 160, 44, link=FakeLink("hint"), phone=dict(fakes.PHONE)).key("i")
        world.link.show("gone")
        self.assertNotIn("旧版", world.turn().settle(9).text(), "its file does not count once it has answered")

    def test_an_older_host(self):
        """It writes its file and does not answer. The home still knows whether the phone is connected."""
        world = self.world(quiet(), 160, 44, link=FakeLink("gone")).settle(9)
        self.assertIn("已连接，直连 38 毫秒", world.text())
        self.assertIn("旧版", world.key("i").text())
        self.assertIn("还没有接入", self.world(quiet(), 160, 44, phone={}).settle(9).text())


class Start(Case):
    def test_without_bridge(self):
        for size in SIZES:
            world = self.world(w=size[0], h=size[1], client=False)
            self.assertIn("需要你", world.text())
            self.assertNotIn("暂时", world.text())
            world.settle(4)
            self.assertIn("暂时读不到请求的内容", world.text())
            self.whole(world)
            self.assertEqual(world.key("enter").calls[-1][0], "focus")

    def test_empty_first_inbox(self):
        """A new worker sends an empty list first. The sessions must not vanish."""
        world = self.world()
        world.client.sessions, world.client.changed = [], True
        world.turn()
        self.assertIn("发布 2.4 版本", world.text())

    def test_broken_client(self):
        import builtins
        real = builtins.__import__

        def fail(name, *a, **k):
            if name == "bridge_client":
                raise SyntaxError("broken")
            return real(name, *a, **k)

        with patch.object(builtins, "__import__", fail):
            self.assertIsNone(desk_module.connect())

    def test_all_sessions_closed(self):
        world = self.world()
        world.sessions.clear()
        world.news()
        world.settle(1)
        self.assertIs(world.desk.live, True)
        self.assertIn("还没有会话", world.text())

    def test_odd_cards(self):
        """Whatever the bridge sends, the home goes on, with the other sessions as they are."""
        for damage in (dict(prompt={"kind": "approval"}), dict(prompt=[]), dict(crew=7), dict(crew={"running": "x"}), dict(state="new"),
                       dict(title=None), dict(stateAt="x"), dict(stateAt=10**30, lastAt=-5), dict(lastAt=1.5e300), dict(id=None),
                       dict(agent=3), dict(key=None), dict(prompt=dict(approve("ls"), options=[{"id": "1"}])),
                       dict(prompt=dict(approve("ls"), options=[]))):
            world = self.one()
            world.client.sessions = [dict(world.sessions[0], **damage)]+world.sessions[1:]
            world.client.changed = True
            world.turn().turn()
            world.key("y")
            self.assertIn("需要你", world.text(), damage)
            self.assertIs(world.desk.live, True, damage)
            self.assertIn("优化搜索响应", world.text(), damage)

    def test_a_page_that_cannot_be_drawn(self):
        world = World(busy())
        with patch.object(layout, "home", side_effect=IndexError("boom")):
            world.desk.dirty = True
            world.turn()
            self.assertIn("会话都还在", world.text())
            world.key("y")
            self.assertFalse(world.answers())
        self.assertTrue(world.desk.faults)
        self.assertIsNotNone(world.desk.client, "the bridge is not to blame")
        world.desk.dirty = True
        self.assertIn("需要你", world.turn().text())

    def test_the_one_who_asks(self):
        """The small animal beside the open request: whose it is, only where there is room, and never in the way of an answer."""
        def animal(world):
            page = world.desk.last
            x, y, *_ = page.proof
            return [[cell for cell in page.cells[y+j][x+1:x+7]] for j in (2, 3, 4)]       # a free row, the title, then three
        drawn = lambda cells: {c for row in cells for char, fg, bg, _ in row if char in "▀▄ " for c in (fg if char != " " else None, bg) if c}
        seen = {}
        for kind, name in (("claude", "Claude Code"), ("codex", "Codex"), ("agy", "Antigravity")):
            world = self.world([session("one", kind, "发布", "atlas", "needs_you", prompt=approve("make deploy", tag=kind))], 100, 30)
            seen[kind] = animal(world)
            inks = {ink for row in sky.beside(kind, "look") for ink in row if ink}
            self.assertEqual(drawn(seen[kind]), inks, "whole, and in its own colours")
            self.assertLessEqual(inks, set(sky.INKS.values()))
            self.assertIn(name, card(world))
            self.assertEqual(len(world.key("y").answers()), 1, "it can be answered as before")
        self.assertEqual(len({str(cells) for cells in seen.values()}), 3)
        # The narrow card of the board has no margin for it, and without pictures there is none.
        for keys, more in (("v", {}), ("", dict(sky="off"))):
            fakes.fresh()
            look.put(more)
            world = self.world(w=160, h=44).key(*keys)
            page = world.desk.last
            words = page.cells[:page.sky[1]] if page.sky else page.cells
            self.assertFalse({"▀", "▄"} & {c[0] for row in words for c in row}, more)
            self.assertTrue(page.ask)
        fakes.fresh()
        with patch.object(sky, "LITTLE", {}):      # a scene file from before the small form
            self.assertEqual(len(self.one().key("y").answers()), 1)
        self.assertEqual(sky.little(Path("/nonexistent")), {})
        self.assertEqual(set(sky.LITTLE), {"claude", "codex", "agy", "shell"})

    def test_plain_home(self):
        self.assertEqual(sky.load([Path("/nonexistent")])[0], None)
        folder = Path(tempfile.mkdtemp(prefix="desk-"))
        for text in ("", "[]", '{"sprites":{}}', '{"sprites":{"claude":{"look":["x"]}},"inks":{"dark":{}},"skies":{"dark":{}}}'):
            (folder/"scene.json").write_text(text)
            self.assertEqual(sky.load([folder/"scene.json"]), (None, {}, {}, {}))
        with patch.object(sky, "SKIES", {}):
            world = self.world(quiet())
            self.assertIsNone(world.desk.last.sky)
            self.assertIn("2 个新结果", world.text())
        (folder/"Library/Preferences").mkdir(parents=True)
        with patch.object(desk_module, "BASE", folder):
            for data in ([1, 2], "x", {"reduceMotion": True}, {"InitialKeyRepeat": 120}, {"InitialKeyRepeat": "no"}):
                for name in ("com.apple.universalaccess.plist", ".GlobalPreferences.plist"):
                    (folder/"Library/Preferences"/name).write_bytes(plistlib.dumps(data))
                calm, lift = desk_module.preferences()
                self.assertEqual(calm, isinstance(data, dict) and "reduceMotion" in data)
                self.assertGreaterEqual(lift, gate.LIFT)
                self.assertTrue(lift > 1.8 if data == {"InitialKeyRepeat": 120} else lift < 2)
            (folder/"Library/Preferences/.GlobalPreferences.plist").write_bytes(b"\0\1")
            self.assertEqual(desk_module.preferences()[1], gate.LIFT)

    def test_odd_times(self):
        later_ms = (fakes.now()+86400000)
        self.assertAlmostEqual(accounts.stamp(later_ms), later_ms/1000, 0)
        for value in (10**30, -1, float("nan"), float("inf"), True, "gestern", None, [], 1e300):
            self.assertEqual(accounts.stamp(value), 0)
        world = self.world(quiet()).key("u")
        for value in (later_ms, 10**30, "x", -4):
            for row in world.desk.manager.rows:
                row["usage"]["resetsAt"] = row["fetched"] = value if isinstance(value, int) and value < 10**12 else accounts.stamp(value)
                row["usage"]["resetsAt"] = value
            world.desk.dirty = True
            self.assertIn("账号与用量", world.turn().text())

    def test_odd_ssh_names(self):
        path = Path(tempfile.mkdtemp(prefix="desk-"))/"config"
        path.write_text("Host good\nHost box.\nHost a..b\nHost *\nHost 'unclosed\nhost = eq\nHost -oProxy=x\n")
        self.assertEqual(ALIASES(path), ["good", "eq"])
        world = self.world(quiet()).key("m", "2")
        world.desk.subpage.set_host("box.", "alias")
        world.key("enter")
        self.assertIn("这个地址不能用于 SSH", world.text())
        self.assertEqual(world.desk.subpage.stage, "target")

    def test_herdr_is_gone(self):
        world = self.world()
        world.dead = True
        world.settle(40)
        self.assertIn("连不上 Herdr", world.text())
        world.key("y", "down")
        self.assertFalse(world.client.sent)
        world.dead = False
        world.settle(6)
        self.assertNotIn("连不上 Herdr", world.text())

    def test_unread_and_selection(self):
        world = self.world(quiet())
        self.assertIn("2 个新结果", world.text())
        world.key("down")
        steered = world.desk.picked
        world.sessions.append(session("new", "claude", "新请求", "app", "needs_you", 0, prompt=approve("make", tag="n")))
        world.news()
        world.settle(1)
        self.assertEqual(world.desk.picked, steered, "a new request does not move the selection of the user")
        world.key("esc")
        self.assertEqual(world.desk.picked, "w1:new")

    def test_hidden_home_rests(self):
        world = self.world().key("down", "down")
        self.assertEqual(world.client.watched, "term_fug")
        world.focused = "w1:rel"
        world.settle(3)
        self.assertFalse(world.desk.moving())
        self.assertIsNone(world.client.watched)

    def test_walk_on_news_and_no_lag(self):
        world = self.world(busy()[2:]).settle()
        world.sessions[1]["activity"] = "正在跑 tests/search，218 / 380"
        world.news()
        self.assertTrue(world.desk.sky.steps)
        for _ in range(12):
            world.settle(.3)
        self.assertFalse(world.desk.sky.steps)
        world = self.world()
        world.turn(b"\x1b[O")
        world.sessions[:] = quiet()
        world.news()
        world.settle(1)
        self.assertEqual((world.desk.sky.phase, world.desk.sky.sun, world.desk.sky.step), ("night", 0, 12))

    def test_crew(self):
        names = ("Noether", "Curie", "Euler", "Hopper", "Lovelace", "Turing", "Fermi", "Gauss", "Boole")
        for size in SIZES:
            world = self.world(w=size[0], h=size[1]).key("down", "down").settle()
            text = world.text()
            shown = sum(name in text for name in names)
            self.assertIn("Noether", text)
            self.assertLessEqual(shown, 8 if size[1] >= 36 else 4)
            self.assertIn(f"还有 {9-shown} 个", text)

    def test_nothing_is_kept_about_what_is_gone(self):
        world = self.world([])
        for i in range(60):
            row = session(f"t{i}", "claude", f"会话 {i}", "app", "working", i, crew=dict(running=1))
            world.client.crews[row["id"]] = dict(run=None, workers=fakes.workers())
            world.sessions[:] = [row]
            world.news()
            world.settle(.5)
        d = world.desk
        for store in (d.states, d.crews, d.disputes, d.queue, d.picks, d.inspected, d.titles):
            self.assertLessEqual(len(store), 1)
        self.assertIn("Noether", world.text())
        world.client.crews.clear()
        world.sessions[0]["key"] = "another conversation"
        world.news()
        world.settle(.3)
        self.assertNotIn("Noether", world.text(), "workers of the conversation before")

    def test_resize(self):
        world = self.world()
        for size in ((60, 20), (200, 50), (59, 19), (20, 5), (100, 30), (12, 2), (1, 1), (160, 44)):
            world.resize(*size)
            self.whole(world, size)


ALIASES = remote.aliases


class SecondLook(Case):
    """The sequences of the second review, one by one."""

    def edit(self):
        return next(p for k, p in real_prompts().items() if k[1] == "claude-edit")

    def test_the_time_runs_from_the_last_byte(self):
        world = self.one()
        world.sessions[0]["prompt"] = approve("git push --force", tag="new")
        world.pipe.stuck = True
        world.news()
        later(.55)
        world.turn()
        self.assertTrue(world.desk.landing)
        world.pipe.stuck = False
        world.turn(b"y").turn()
        self.assertFalse(world.answers(), "it is in view since this moment")
        world = self.one()
        world.sessions[0]["prompt"] = approve("git push --force", tag="new")
        world.pipe.stuck = True
        world.news()
        later(1)
        world.pipe.stuck = False
        world.turn()
        later(.2)
        world.turn(b"y")
        self.assertFalse(world.answers(), "and nobody reads that in 0.2 seconds")
        self.assertIn("git push --force", world.screen.text())
        world.key("y")
        self.assertEqual(world.answers()[0][2], "pnew")

    def test_a_paste_after_a_lone_escape(self):
        for pause in (.02, .5, 1.1, 3, 60):
            for parts in ((b"[200~", b"y", b"\x1b[201~"), (b"[200~y\x1b[201~",), (b"[2", b"00~", b"y", b"\x1b", b"[201~"),
                          (b"[", b"200~y", b"y\r", b"\x1b[201~")):
                world = self.one()
                later(1)
                world.turn(b"\x1b")
                later(.02)
                world.turn()
                for part in parts:
                    later(pause)
                    world.turn(part).turn()
                self.assertFalse(world.client.sent or world.calls, (pause, parts))
                self.assertEqual(world.decoder.state, "keys")
                self.assertEqual(len(world.key("y").answers()), 1)

    def test_a_paste_with_a_sequence_inside(self):
        for inside in (b"\x1b[A", b"\x1b[Ay", b"\x1b[200~", b"\x1b]0;x\x07", b"\x1bOA", b"\x1b\x1b", b"\x1b[<0;3;3M"):
            world = self.one()
            later(1)
            world.turn(b"\x1b[200~make")
            later(2.1)
            world.turn(inside).turn()
            later(.6)
            world.turn().turn()
            for key in (b"y", b"n", b"\r", b"y"):
                later(.9)
                world.turn(key).turn()
            self.assertFalse(world.client.sent or world.calls, inside)
            self.assertIn("粘贴没有结束，按 Esc 继续", world.settle(2.1).text())
            world.turn(b"\x1b")
            later(.55)
            world.turn().turn()
            self.assertNotIn("粘贴没有结束", world.text())
            self.assertFalse(world.key("y").answers(), "the rest of the paste could still come")
            self.assertIn("刚才的粘贴中断了", world.text())
            self.assertEqual(len(world.key("down", "up", wait=1.1).key("y").answers()), 1, "a hand is at work again")

    def test_a_click_belongs_to_the_frame_where_it_began(self):
        def spot(world, act="yes"):
            return next((x+1, y+1) for x, y, w, h, a in world.desk.last.hits if a == act)

        world = self.one()
        x, y = spot(world)
        later(1)
        world.turn(f"\x1b[<0;{x};{y}".encode())
        world.sessions[0]["prompt"] = approve("git push origin release/9.9", tag="b")
        world.news()
        self.assertEqual(spot(world), (x, y))
        later(.45)
        world.turn(b"M").turn()
        self.assertFalse(world.answers())
        for wait, done in ((.05, 1), (.2, 0)):
            world = self.one()
            later(1)
            world.turn()
            world.turn(f"\x1b[<0;{x};{y}".encode())
            later(wait)
            world.turn(b"M").turn()
            self.assertEqual(len(world.answers()), done, wait)
        world = self.one()
        later(1)
        world.turn(f"\x1b[<0;{x};{y}".encode())
        world.sessions[0]["prompt"] = approve("git push origin release/9.9", tag="b")
        world.news()
        later(.01)
        world.turn(b"M").turn()
        self.assertFalse(world.answers(), "quick, but another frame")
        world = self.world(quiet())
        x, y = spot(world, "go:"+world.desk.last.numbers[1])
        world.turn(f"\x1b[<0;{x+9};{y}".encode())
        world.sessions.insert(0, session("top", "claude", "刚刚完成", "app", "done", 0))
        world.news().settle(.05)
        self.assertNotEqual(world.desk.last.click(x+8, y-1), "go:w1:"+world.sessions[1]["id"][5:])
        world.turn(b"M").turn()
        self.assertEqual(world.calls, [], "another session stands there now")

    def test_a_button_that_moves_under_the_finger(self):
        """A question with two options and six other requests, one of which goes away."""
        moved = 0
        for size in SIZES+ODD:
            for press in ([], ["right"], ["v"]):
                rows = [session("q", "codex", "挑选分词方案", "atlas", "needs_you", 60,
                                prompt=choose("两种都能跑通，正式用哪一种？", [("jieba", "速度快 3 倍"), ("HanLP", "准确率高 2.1%")], "q"))]
                rows += [session(f"r{i}", "claude", f"请求 {i}", "app", "needs_you", 9-i, prompt=approve(f"make {i}", tag=str(i)))
                         for i in range(6)]
                world = self.world(rows, *size).key(*press)
                later(1)
                page = world.desk.last
                before = {(x, y): page.click(x, y) for y in range(size[1]) for x in range(size[0])}
                del world.sessions[3]["prompt"]
                world.news(state="needs_you")
                world.sessions[3]["state"] = "working"
                world.news()
                page = world.desk.last
                spots = [at for at, act in before.items() if page.click(*at) == "yes" and act != "yes"]
                moved += bool(spots)
                for x, y in spots[:3]:
                    world.turn(f"\x1b[<0;{x+1};{y+1}M".encode())
                    self.assertFalse(world.answers(), (size, press, x, y))
        self.assertGreater(moved, 0, "it does happen")

    def test_two_requests_never_look_the_same(self):
        """Whatever differs between two requests is on the card, or the card cannot be answered."""
        ask = lambda command, **more: approve(command, tag="s", title="Would you like to run the following command?") | more
        edit = dict(approve("", tag="s", title="Do you want to make this edit to calc.py?"), detail="calc.py")
        diff = "--- a/{}\n+++ b/{}\n@@ -{} +{} @@{}\n-old\n+new"
        long = "python3 tools/render.py --format markdown --output /tmp/report-2026.md"
        pairs = [(ask(f"{long} {'x'*n} --force"), ask(f"{long} {'x'*n}--force")) for n in range(60)]
        pairs += [(ask(a), ask(b)) for a, b in (
            ("ls  -a", "ls -a"), ("ls ", "ls"), ("ls -a\n-b", "ls -a -b"), (" ls", "ls"), ("ls\t-a", "ls    -a"), ("ls\u00a0-a", "ls -a"),
            (f"{long}\n{long}", f"{long} {long}"), (f"{long}  {long}", f"{long} {long}"), ("ls ↩", "ls"), ("ls␣", "ls "), ("ls\n", "ls\n\n"),
            ("e\u0301", "\u00e9"), ("⚠\ufe0e", "⚠"))]
        pairs += [(dict(edit, diff=diff.format(*a)), dict(edit, diff=diff.format(*b))) for a, b in (
            (("old.py", "calc.py", 1, 1, ""), ("calc.py", "calc.py", 1, 1, "")), (("x.py", "calc.py", 1, 1, ""), ("y.py", "calc.py", 1, 1, "")),
            (("calc.py", "calc.py", 1, 1, " def add():"), ("calc.py", "calc.py", 1, 1, " def sub():")),
            (("calc.py", "calc.py", 1, 1, ""), ("calc.py", "calc.py", 90, 90, "")),
            (("calc.py", "calc.py", 1, 1, "\n   a"), ("calc.py", "calc.py", 1, 1, "\n  a")))]
        pairs += [(dict(edit, detail="a\n\nb"), dict(edit, detail="a\nb"))]
        pairs += [(ask("ls", note=a), ask("ls", note=b)) for a, b in (
            ("Environment: a", "Environment: b"), ("Environment:  a", "Environment: a"), ("环境：a", "Environment: a"), ("List it", "List  it"),
            ("List it\nhere", "List it here"), ("List it\n\nhere", "List it\nhere"), ("List it", None), ("a\n\nEnvironment: b", "a"))]
        pairs += [(ask("$ ls"), ask("ls")), (ask("Command: ls"), ask("ls"))]      # no label is left out silently
        pairs += [(ask("ls", warning=a), ask("ls", warning=b)) for a, b in (
            ("It can not be undone", "It can now be undone"), ("a  b", "a b"), ("a ", "a"), ("a\nb", "a b"), ("a", None))]
        pairs += [(ask("ls", note="x"), ask("ls", warning="x")), (ask("ls", note="x\n⚠ y"), ask("ls", note="x", warning="y")),
                  (ask("ls\nx"), ask("ls", note="x")), (ask("ls", warning="a\u202eb"), ask("ls", warning="ab"))]
        pairs += [(dict(edit, note="x"), edit), (dict(edit, title="Do you want to create calc.py?"), edit)]
        def option(text, hint=None):
            prompt = ask("ls")
            return dict(prompt, options=[prompt["options"][0], dict(id="2", label=text, hint=hint, role="accept_more"), prompt["options"][-1]])
        pairs += [(option("Yes, for: rm  *"), option("Yes, for: rm *")), (option("Yes, always", "a b"), option("Yes, always", "a  b")),
                  (choose("Which?", [("a b", None), ("c", None)], "s"), choose("Which?", [("a  b", None), ("c", None)], "s")),
                  (choose("Which one", [("a", "x"), ("c", "y")], "s"), choose("Which  one", [("a", "x"), ("c", "y")], "s"))]
        live = 0
        for i, (one, two) in enumerate(pairs):
            self.assertNotEqual(one, two)
            for size in [(60, 20)] if i < 50 else [(60, 20), SIZES[i % 4]]:
                cards = []
                for prompt in (one, two):
                    world = self.one(*size, prompt=prompt)
                    colours = [cell[1] for row in world.screen.cells for cell in row]      # they tell a note from a warning
                    cards.append((bool(world.desk.last.consent), (card(world), colours)))
                    self.assertTrue(world.desk.last.consent or not world.desk.last.offers("yes"))
                self.assertFalse(cards[0][0] and cards[1][0] and cards[0][1] == cards[1][1], (size, one, two))
                live += cards[0][0]
        self.assertGreater(live, len(pairs)*3//4, "most of them can be answered")

    def test_what_a_command_says_does_not_turn(self):
        for command in ("●", "● ◐", "echo ●", "●\n● ls"):
            world = self.one(prompt=approve(command, tag="spin"))
            for _ in range(9):
                later(.2)
                world.turn()
                self.assertEqual(lost(world.sessions[0]["prompt"], card(world)), [])
                x, y, w, h, _ = world.desk.last.proof
                tones = {c[1] for row in world.screen.cells[y:y+h] for c in row[x:x+w] if c[0] == "●"}
                self.assertLessEqual(tones, {paint.INK, paint.DIM})
            self.assertEqual(world.key("y").answers()[0][2], "pspin")
            self.assertTrue(world.desk.last.spins, "and the sign for sending does")

    def test_the_frame_that_is_sent_is_compared(self):
        """A running mark inside the card, however it came there: then the card cannot be answered."""
        real = layout.layout

        def careless(d, cols, rows):
            page = real(d, cols, rows)
            for x, y, text, _ in page.claims:
                if text == "●":
                    page.spin(x, y)
            return page

        with patch.object(desk_module, "layout", careless):
            world = self.one(prompt=approve("●", tag="spin"))
            while world.desk.frame % 4 != 1:
                later(.1)
                world.turn()
            self.assertIn(paint.mix(paint.INK, paint.BG, paint.BREATH[1]),
                          {c[1] for row in world.screen.cells for c in row if c[0] == "●"})
            later(.05)
            self.assertIsNone(world.desk.last.consent)
            self.assertFalse(world.turn(b"y").answers())

    def test_nothing_is_left_out(self):
        """A card that forgets one line of the request, whichever it is, cannot be answered."""
        real = layout.spell
        prompt = self.edit() | dict(note="Outside the workspace", warning="The file is not under version control.\nThere is no way back.")
        rows = real(asks.seal(prompt), 9, 85)[0]
        for i in range(len(rows)):
            with patch.object(layout, "spell", lambda *a: (tuple(r for k, r in enumerate(real(*a)[0]) if k != i), frozenset())):
                world = self.one(100, 40, prompt=prompt)
                empty = not any(piece.claim for piece in rows[i])
                self.assertEqual(bool(world.desk.last.consent), empty, i)

    def test_events_close_the_gate(self):
        for change in (dict(agent="codex"), dict(terminal_id="term_x"), dict(agent_session=dict(kind="id", value="new")),
                       dict(cwd="/tmp", foreground_cwd="/tmp"), dict(agent=None, agent_session=None), dict(agent_status="working")):
            world = self.one().listen()
            self.assertTrue(world.desk.last.consent)
            world.hands.stuck = True
            later(1)
            world.tell("w1:rel", **change).turn(b"y").turn()
            self.assertFalse(world.answers(), change)
            self.assertFalse(world.key("y").answers(), "still nobody has looked")
            later(.7)
            world.hands.release()
            world.turn().turn(b"y")
            self.assertFalse(world.answers(), "it stands since this moment")
            self.assertEqual(len(world.key("y").answers()), 1, "the snapshot says that all is as before")
        world = self.one().listen()
        later(1)
        world.tell("w1:rel", agent="codex").desk.herdr_news()
        world.desk.next = 0
        world.turn().turn()
        self.assertFalse(world.desk.doubts, "it was looked at")
        world.turn(b"y")
        self.assertFalse(world.answers(), "and all is as before, but only since this moment")
        world = self.one().listen()
        later(1)
        world.stream.panes.append(None)
        self.assertFalse(world.turn(b"y").answers(), "a change that names no pane")
        world = self.one().listen()
        later(1)
        self.assertEqual(len(world.tell("w1:rel", terminal_title="✳ 1 %").turn(b"y").answers()), 1, "the same as in the snapshot")

    def test_a_lost_stream_closes_the_gate(self):
        world = self.one().listen()
        world.hands.stuck = True
        later(1)
        world.stream.lost = True
        world.turn(b"y").turn()
        self.assertFalse(world.answers())
        self.assertTrue(world.stream.closed)
        self.assertFalse(world.key("y").answers())
        world.hands.release()
        world.settle(.6)
        self.assertEqual(len(world.key("y").answers()), 1)

    def test_another_folder_in_the_same_round(self):
        world = self.one()
        later(1)
        world.hands.stuck = True
        world.sessions[0]["folder"] = "production"
        world.client.changed = True
        world.turn(b"y").turn()
        self.assertFalse(world.answers() or world.key("y").answers())
        world.hands.release()
        world.settle(.3)
        self.assertIn("在 production", world.text())
        self.assertEqual(len(world.key("y").answers()), 1)

    def test_the_key_is_the_bridges_own(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"bridge"))
        import herdr
        for agent, ref in (("claude", dict(kind="id", value="x")), ("claude-code", None), (None, None), ("gemini", None),
                           ("AGY", dict(kind="path", value="/a/é 中")), ("codex", [])):
            pane = dict(terminal_id="term_a", pane_id="w1:p1", agent=agent, agent_session=ref)
            name = herdr.ALIASES.get((agent or "").lower(), (agent or "").lower())
            theirs = dict(pane, kind=name if name in herdr.AGENTS else "shell", unsupported=bool(name and name not in herdr.AGENTS))
            self.assertEqual(runtime.recipient(pane), herdr.recipient(theirs))

    def test_herdr_knows_of_another_conversation_first(self):
        world = self.one().key("y")
        first = world.answers()[0][-1]
        world.native = [dict(world.sessions[0], key="other", title="别的任务")]+world.sessions[1:]
        world.settle(.3)
        self.assertNotIn("git push", world.text())
        self.assertNotIn("正在送达", world.text())
        world.key("y", "n")
        self.assertEqual(len(world.answers()), 1)
        first.state = "done"
        world.turn().turn()
        self.assertNotIn("已送达", world.text(), "the receipt of another conversation")
        world.sessions = world.native
        world.sessions[0]["prompt"] = approve("make", tag="fresh")
        world.news().settle(.3)
        self.assertEqual(world.key("y").answers()[1][2], "pfresh")

    def test_a_key_that_nobody_can_check(self):
        """Before an agent has named its conversation, the bridge makes up a key. Then only the session can answer."""
        world = self.one()
        world.sessions[0]["key"] = None
        world.client.rows = [dict(world.sessions[0], key="Zk3-random_token")]+world.sessions[1:]
        with patch.object(fakes, "card_of", lambda r: r):
            world.client.changed = True
            world.settle(.3)
            self.assertIn("它在等你，要到会话里处理", world.text())
            self.assertFalse(world.key("y").answers())

    def test_a_rejected_answer_can_be_given_again(self):
        world = self.one().key("y")
        world.finish("rejected", "操作已过期或连接中断，未发送。")
        self.assertIn("没有批准", world.text())
        self.assertIn("Y 批准", world.text())
        world.turn(b"y")
        self.assertEqual(len(world.answers()), 1, "first it has to be in view")
        world.settle(30)
        self.assertNotIn("已经回答过", world.text())
        world.key("y")
        self.assertEqual(len(world.answers()), 2)
        self.assertNotIn("没有批准", world.text())
        world.finish()
        self.assertIn("批准已送达", world.text())

    def test_the_memory_of_answers(self):
        with patch.object(desk_module, "MEMORY", 40):
            world = self.world(busy(), 100, 40).key("y")
            world.finish("unknown")
            world.key("down", "y")
            sent = {(a[1], a[2]) for a in world.answers()}
            self.assertEqual(len(sent), 2)
            for i in range(200):
                world.desk.answered["term_rel", f"old{i}"] = True
            world.news()
            self.assertLessEqual(len(world.desk.answered), 40)
            self.assertLessEqual(sent, set(world.desk.answered))
            world.finish("unknown")
            for _ in range(4):
                world.key("y", "down")
            self.assertEqual(len(world.answers()), 2)

    def test_every_result_stands_for_itself(self):
        world = self.one().key("y")
        world.finish("unknown", "第一次。")
        world.news(prompt=approve("make two", tag="two"))
        self.assertIn("不确定有没有批准。第一次。", world.text())
        world.key("y")
        world.finish("done")
        world.settle(2)
        self.assertIn("第一次。", world.text(), "a later answer says nothing about it")
        focus = desk_module.focus
        desk_module.focus = lambda pid: (_ for _ in ()).throw(OSError("gone"))
        world.key("enter").turn()
        self.assertIn("第一次。", world.text(), "the session could not be opened")
        desk_module.focus = focus
        world.key("enter").turn()
        self.assertNotIn("第一次。", world.text(), "now it was looked at")

    def test_putting_away_what_was_read(self):
        rows = [session(f"r{i}", "claude", f"请求 {i}", "app", "needs_you", 9-i, prompt=approve(f"make {i}", tag=str(i))) for i in range(4)]
        for size, most in (((60, 20), 1), ((100, 40), 3), ((50, 26), 2)):
            world = self.world([dict(r) for r in rows], 100, 40)
            for i in range(4):
                world.key("y")
                world.finish("unknown", f"结果 {i}。")
                del world.sessions[i]["prompt"]
                world.sessions[i]["state"] = "working"
                world.news().key("esc")
            world.resize(*size)
            left = 4
            while left:
                numbers = {o["n"] for o in world.desk.outcomes}
                self.assertEqual(len(numbers), left)
                seen = [i for i in range(4) if f"结果 {i}。" in world.text()]
                self.assertEqual(len(seen), min(most, left), size)
                world.key("x")
                left -= len(seen)
                self.assertFalse(any(f"结果 {i}。" in world.text() for i in seen))
                self.whole(world, size)

    def test_the_next_answer_while_one_is_on_its_way(self):
        world = self.one().key("y")
        world.news(prompt=approve("make two", tag="two"))
        world.key("y")
        self.assertEqual(len(world.answers()), 2)
        self.assertIn("已批准，正在送达", world.text())
        world.finish("done", which=1)
        self.assertIn("批准已送达", world.text())

    def test_the_second_step_ends_in_time(self):
        world = self.one().key("right", "y")
        later(8.1)
        world.turn(b"w").turn()
        self.assertFalse(world.answers())
        for away in ("focus", "bridge", "tab", "herdr"):
            world = self.one().key("right", "y")
            self.assertTrue(world.desk.armed)
            if away == "focus":
                world.turn(b"\x1b[O").turn(b"\x1b[I")
            elif away == "bridge":
                world.client.online, world.client.changed = False, True
                world.turn()
                world.client.online = True
                world.news()
            elif away == "tab":
                world.focused = "w1:srch"
                world.settle(.3)
                world.focused = "w1:home"
                world.settle(.3)
            else:
                world.dead = True
                world.settle(.3)
                world.dead = False
                world.settle(1)
            self.assertIsNone(world.desk.armed, away)
            self.assertFalse(world.key("w").answers(), away)

    def test_the_target_is_read_in_full(self):
        """Every small window: either the whole name stands beside the button, or there is no way to confirm."""
        name = "Research and Development Team Account, Billing Group North-West"
        folder = fakes.HOME/"Projects/customer-platform/services/authentication-gateway/production-eu-west"
        done = {"account": 0, "remote": 0}
        for w in (30, 34, 41, 52, 60, 80, 100):
            for h in (7, 8, 10, 12, 16, 20, 24, 30):
                world = self.world(quiet(), w, h).key("u")
                for i, row in enumerate(world.desk.manager.rows):
                    row["name"] = f"{name} {i}"
                world.key("down", "enter")
                screen = joined(world.screen.text())
                whole = f"{name} 1 · 2222" in screen
                self.assertTrue(whole or not world.desk.last.consent, (w, h))
                self.assertTrue(world.desk.last.consent or not world.desk.last.offers("local_prompt"))
                self.assertTrue(world.desk.last.consent or "确认" in screen, (w, h, screen))
                done["account"] += bool(world.desk.last.consent)
                rows = quiet()
                world = self.world(rows, w, h)
                world.desk.place_ = str(folder)
                world.key("m", "a")
                for _ in range(12):
                    screen = joined(world.screen.text())
                    whole = "~/"+str(folder.relative_to(fakes.HOME)) in screen
                    self.assertTrue(whole or not world.desk.last.consent, (w, h))
                    self.assertEqual(world.desk.last.offers("confirm"), bool(world.desk.last.consent))
                    if world.desk.last.consent:
                        break
                    world.key("down")
                done["remote"] += bool(world.desk.last.consent)
                self.whole(world, (w, h))
        for size in ((60, 20), (40, 14), (100, 30)):
            world = self.world(quiet(), *size).key("u")
            world.desk.manager.rows[1]["name"] = "Team\u00a0A"      # it looks like a blank and is none
            world.key("down", "enter")
            self.assertIn("显示不全，不能确认", world.text())
            self.assertFalse(world.desk.last.consent or world.desk.last.offers("local_prompt"))
            self.whole(world, size)
        self.assertGreater(done["account"], 40)
        self.assertGreater(done["remote"], 40)

    def test_a_message_does_not_block_a_narrow_confirmation(self):
        for size in ((40, 14), (30, 10), (60, 20)):
            world = self.world(quiet(), *size).key("m", "c")
            for _ in range(9):
                if world.desk.last.consent:
                    break
                world.key("down")
            later(.7)
            world.turn(b"y")
            later(.1)
            self.assertEqual(world.calls[-1][:2], ("remote", "codex"), size)
            world = self.world(quiet(), *size).key("m", "c")
            for _ in range(9):
                if world.desk.last.consent:
                    break
                world.key("down")
            world.resize(*size)
            world.turn(b"y")
            self.assertEqual(world.calls, [])
            self.assertIn("松开一秒再按", world.text())
            world.key("y")
            self.assertEqual(world.calls[-1][:2], ("remote", "codex"), size)

    def test_only_the_last_wish_is_carried_out(self):
        world = self.world(busy())
        world.hands.stuck = True
        world.key("c", "down", "enter")
        world.key("esc", "down", "down", "down", "enter")
        wanted = world.desk.picked
        world.hands.release()
        world.settle()
        self.assertEqual(world.calls, [("focus", wanted)])
        self.assertEqual((world.desk.picked, world.desk.lastref), (wanted, wanted))
        self.assertNotIn("正在打开", world.text())

    def test_a_start_that_is_overtaken(self):
        """On a real thread: the start runs already when another session is opened."""
        free, begun, log = threading.Event(), threading.Event(), []
        world = self.world(busy())
        d = world.desk
        d.hands = hands.Hands()
        self.addCleanup(d.hands.close)

        def slow(*_, access="full"):
            begun.set()
            free.wait(5)
            return "w1:new"

        desk_module.launch = slow
        desk_module.focus = log.append
        d.act("c")
        self.assertTrue(begun.wait(2))
        d.choose("w1:rev")
        d.choose("w1:dep")
        self.assertTrue(d.hands.holds("start"))
        free.set()
        end = fakes.REAL()+3
        while (d.hands.open or not log) and fakes.REAL() < end:
            d.hands.take()
        d.arrive()
        self.assertEqual(log, ["w1:dep"])
        self.assertEqual((d.lastref, d.leaving, d.active), ("w1:dep", False, False))

    def test_too_late_is_too_late(self):
        """A result that was ready after its time, before anybody looked."""
        with patch.object(hands.time, "monotonic", fakes.REAL):
            real, seen, wasted = hands.Hands(), [], []
            self.addCleanup(real.close)
            real.ask("slow", lambda: threading.Event().wait(.15) or "result", then=seen.append,
                     failed=lambda e: seen.append(str(e)), limit=.05, drop=wasted.append)
            end = fakes.REAL()+2
            while not real.done and fakes.REAL() < end:
                threading.Event().wait(.01)
            real.take()
            self.assertEqual((seen, wasted), (["late"], ["result"]))

    def test_a_subscription_has_one_deadline(self):
        chunks = [Herdr.ACK[:9], .3, Herdr.ACK[9:20], .3, Herdr.ACK[20:]]
        with patch.object(runtime.time, "monotonic", fakes.REAL), patch.object(runtime, "LIMIT", .4), Herdr.serve(self, *chunks):
            at = fakes.REAL()
            self.assertRaises(OSError, runtime.Watch)
            self.assertLess(fakes.REAL()-at, .55)

    def test_the_first_snapshot_comes_first(self):
        world = self.world(quiet())
        desk_module.Watch = fakes.Stream
        d = desk_module.Desk(world.client, fakes.Inline())
        d.hands.stuck = True
        d.request(Clock.t)
        self.assertEqual(d.hands.jobs[0].name, "look")
        self.assertNotIn("watch", d.hands.log)
        d.hands.release()
        d.hands.take()
        later(.1)
        d.request(Clock.t)
        self.assertIn("watch", d.hands.log)

    def test_a_long_stall_leaves_nothing_behind(self):
        world = self.world(busy())
        world.hands.stuck = True
        for i in range(1200):
            later(.1)
            world.turn(b"\r" if i % 7 == 0 else b"")
        self.assertLess(len(world.hands.jobs), 10)
        self.assertLess(len(world.hands.open), 10)
        self.assertFalse(any(job.over for job in world.hands.jobs))
        real = hands.Hands()
        free, begun = threading.Event(), threading.Event()
        real.ask("hang", lambda: begun.set() or free.wait(5), limit=60)
        self.assertTrue(begun.wait(2))
        for i in range(100):
            real.ask("focus", lambda: None, again=True)
        self.assertEqual((len(real.jobs), len(real.open)), (1, 2))
        free.set()
        real.close()

    def test_the_end(self):
        """The terminal is gone while something runs and something waits."""
        world = self.world(busy()).listen()
        d = world.desk
        d.hands = hands.Hands()
        free, begun, log = threading.Event(), threading.Event(), []
        desk_module.focus = log.append
        d.hands.ask("hang", lambda: begun.set() or free.wait(5), limit=60)
        self.assertTrue(begun.wait(2))
        d.choose("w1:rev")
        nothing = lambda *_: None
        quiet_os = fakes.SimpleNamespace(**{k: getattr(os, k) for k in ("pipe", "close", "terminal_size", "set_blocking")},
                                         read=lambda fd, n: b"", get_terminal_size=lambda fd=0: os.terminal_size((100, 30)))
        out = fakes.SimpleNamespace(left="", write=nothing, flush=nothing)
        with patch.object(desk_module, "os", quiet_os), patch.object(desk_module, "Output", lambda fd: out), \
                patch.object(desk_module, "termios", fakes.SimpleNamespace(tcgetattr=nothing, tcsetattr=nothing, TCSADRAIN=0)), \
                patch.object(desk_module, "tty", fakes.SimpleNamespace(setraw=nothing)), \
                patch.object(desk_module, "signal", fakes.SimpleNamespace(set_wakeup_fd=lambda fd: -1, signal=nothing, SIGWINCH=0)), \
                patch.object(desk_module, "select", fakes.SimpleNamespace(select=lambda *_: ([0], [], []))), \
                patch.object(os, "set_blocking", lambda fd, on: None if fd == 1 else SET_BLOCKING(fd, on)):
            d.run()
        self.assertTrue(world.stream.closed and world.client.closed)
        self.assertFalse(d.hands.ask("focus", log.append, "w1:dep"))
        self.assertRaises(OSError, os.fstat, d.hands.reader)
        free.set()
        d.hands.thread.join(2)
        self.assertFalse(d.hands.thread.is_alive())
        self.assertEqual(log, [], "nothing that waited was started")

    def test_two_sources_that_never_agree(self):
        for focused in ("w1:home", "w1:srch"):
            world = self.one(focused=focused).listen()
            world.native = [dict(world.sessions[0], agent="codex")]+world.sessions[1:]
            world.settle(.3)
            world.hands.log.clear()
            end = Clock.t+60
            while Clock.t < end:
                later(.1)
                world.turn()
            self.assertLessEqual(world.hands.log.count("look"), 3)
            self.assertFalse(world.key("y").answers())
            world.native = None                         # news: now they agree
            world.tell("w1:rel", agent="claude", agent_session=None).turn()
            world.settle(.3)
            self.assertEqual(len(world.key("y").answers()), focused == "w1:home")

    def test_an_agent_that_only_the_list_of_agents_names(self):
        world = self.one()
        real = desk_module.look

        def look():
            at, s = real()
            for p in s["panes"]:
                if p.get("agent"):
                    s["agents"].append({k: p.pop(k) for k in ("agent", "agent_status", "agent_session")} |
                                       dict(pane_id=p["pane_id"], terminal_id=p["terminal_id"]))
            return at, s

        desk_module.look = look
        world.settle(.3)
        self.assertEqual({p["kind"] for p in world.desk.rows}, {"claude", "codex", "agy", ""})
        self.assertEqual(len(world.key("y").answers()), 1)

    def test_there_is_room_for_the_second_step(self):
        """Every real request, in every window: if a wider option is offered, it can also be confirmed."""
        confirmed = 0
        for n, (key, prompt) in enumerate(real_prompts().items()):
            wider = [i for i, o in enumerate(asks.options(prompt)) if o["role"] == "accept_more"]
            for size in SIZES if n % 4 == 0 else SIZES[-1:]:
                for i, view in [(i, ()) for i in wider[:1 if size != (60, 20) else 9]]+[(i, "v") for i in wider[:1]]:
                    world = self.one(*size, prompt=prompt).key(*view)
                    if not world.desk.last.consent:
                        continue
                    before = world.desk.last.proof[:4]
                    world.key(*["right"]*i, "y")
                    self.assertTrue(world.desk.last.consent, (key, size))
                    self.assertIn("按 W 确认放宽", card(world))
                    self.assertEqual(world.desk.last.proof[:4], before)
                    world.key("w")
                    self.assertEqual(world.answers()[0][3], asks.options(prompt)[i]["id"], (key, size))
                    confirmed += 1
        self.assertGreater(confirmed, 40)
        world = self.one(60, 20, prompt=self.edit()).key("right", "y")
        world.key("w")
        self.assertEqual(world.answers()[0][3], "2", "the edit of the review")

    def test_a_press_that_does_not_count_says_so(self):
        world = self.one()
        world.news(prompt=approve("make", tag="m"))
        later(.1)
        world.turn(b"y")
        self.assertIn("松开一秒再按", world.screen.text())
        for _ in range(6):
            later(.45)
            world.turn(b"y")
            self.assertIn("松开一秒再按", world.screen.text())
        self.assertFalse(world.answers())
        self.assertEqual(len(world.key("y").answers()), 1)
        self.assertNotIn("松开后", world.text())
        self.assertNotIn("松开后", self.one().key("y", "y", "y").text(), "after an answer there is nothing to press")

    def test_workers_are_followed_only_in_view(self):
        world = self.world().key("down", "down")
        self.assertEqual(world.client.watched, "term_fug")
        world.turn(b"\x1b[O")
        self.assertIsNone(world.client.watched)
        world.turn(b"\x1b[I").turn()
        self.assertEqual(world.client.watched, "term_fug")
        world.resize(1, 1)
        self.assertIsNone(world.client.watched)
        world.resize(50, 26)
        self.assertIsNone(world.client.watched, "the phone layout lists no workers")
        world.resize(100, 30)
        self.assertEqual(world.client.watched, "term_fug")
        world.key("?")
        self.assertIsNone(world.client.watched)
        world.key("esc", "v", "down", "down")
        self.assertEqual(world.client.watched, "term_fug")
        world.dead = True
        world.settle(.3)
        self.assertIsNone(world.client.watched)

    def test_long_commands_are_not_kept(self):
        import tracemalloc
        world = self.one(100, 60)
        world.news(prompt=approve("a "*2000, tag="warm"))
        tracemalloc.start()
        try:
            base = tracemalloc.get_traced_memory()[0]
            for i in range(64):
                world.news(prompt=approve(" ".join(f"--option-{i}-{k} värde中" for k in range(210)), tag=str(i)))
            world.news(prompt=approve("ls", tag="end"))
            self.assertLess(tracemalloc.get_traced_memory()[0]-base, 5e6)
        finally:
            tracemalloc.stop()

    def test_the_session_of_the_folder_on_the_page(self):
        rows = quiet()+[session("two", "claude", "另一个", "alpha", "idle", 9), session("ref", "codex", "参照", "beta", "idle", 1)]
        world = self.world(rows)
        world.desk.lastref = "w1:ref"
        rows[-1]["folder"] = "alpha"
        world.settle(.3)
        world.key("m", "a")
        self.assertIn("~/Projects/alpha", world.text())
        rows.append(session("three", "claude", "第三个", "gamma", "idle", 3))
        rows[-2]["folder"] = "gamma"            # the pane goes elsewhere while the page is open
        world.news().settle(.3)
        self.assertIn("~/Projects/alpha", world.text())
        world.key("e")
        self.assertEqual(world.calls[-1], ("focus", "w1:two"))

    def test_hosts_reach_the_page_that_is_open(self):
        world = self.world(quiet())
        world.hands.stuck = True
        world.key("m", "2", "esc", "m", "2")
        self.assertNotIn("gpu-1", world.text())
        world.hands.release()
        world.settle()
        self.assertIn("gpu-1", world.text())
        self.assertIn("工作室", world.text())

    def test_a_request_names_who_asks(self):
        prompt = approve("make deploy", tag="same", always="")
        for size in SIZES:
            for keys_ in ([], ["v"]):
                cards = []
                for agent, folder in (("claude", "alpha"), ("codex", "alpha"), ("claude", "beta"), ("claude", "alpha-with-a-very-long-name-that-goes-on-and-on-1"),
                                      ("claude", "alpha-with-a-very-long-name-that-goes-on-and-on-2")):
                    world = self.world([session("a", agent, "发布一个相当长的名称以及更多", folder, "needs_you", 2, prompt=prompt)]+busy()[2:], *size).key(*keys_)
                    cards.append(card(world))
                    if world.desk.last.consent:
                        self.assertIn(folder, joined(card(world)))
                        self.assertIn(dict(claude="Claude", codex="Codex")[agent], card(world))
                        self.assertEqual(len(world.key("y").answers()), 1)
                    elif len(folder) < 9:
                        self.assertTrue(keys_ and size[0] < 80, "there is room for it")
                self.assertEqual(len(set(cards)), len(cards), (size, keys_))
        rows = [session("a", "claude", "发布", "x/app", "needs_you", 2, prompt=prompt), session("b", "claude", "发布", "y/app", "needs_you", 1, prompt=prompt)]
        world = self.world(rows, 160, 44).key("v")
        self.assertIn("在 x/app", world.text())
        self.assertIn("在 y/app", world.key("down").text())

    def test_the_switch(self):
        """ANSWER_HERE = False: requests are shown, and only their session can answer them."""
        with patch.object(desk_module, "ANSWER_HERE", False):
            for size in SIZES:
                for keys_ in ([], ["down"], ["v"], ["?"]):
                    world = self.world(busy(), *size).key(*keys_)
                    self.assertNotRegex(world.screen.text(), r"\b[YN] |批准|拒绝", (size, keys_))
                    self.assertFalse({"yes", "no", "pick:1", "pick:2"} & {a for *_, a in world.desk.last.hits})
                    if keys_ != ["?"]:
                        self.whole(world, size)
                        self.assertFalse(world.key("y", "n", "right", "y").answers())
                world = self.one(*size)
                self.assertIn("git push origin release/2.4", world.text())
                self.assertEqual(world.key("y", "enter").calls, [("focus", "w1:rel")])
                self.assertFalse(world.client.sent)


class ThirdLook(Case):
    """The sequences of the third review."""

    def test_a_request_that_looks_like_the_one_before(self):
        """Another pane with the same agent, folder and request, and a title that only differs at its end."""
        title = "Rework the settings page so that every group has a heading of its own and a short text, part "
        prompt = approve("make", tag="x", title="Accept this file edit?")
        for size in SIZES:
            for keys_ in ([], ["v"]):
                world = self.world([session("one", "agy", title+"1", "calc", "needs_you", 5, prompt=prompt)]+busy()[2:], *size).key(*keys_)
                later(1)
                before, answerable = card(world), bool(world.desk.last.consent)
                world.sessions[0] = session("two", "agy", title+"2", "calc", "needs_you", 5, prompt=dict(prompt, id="other"))
                world.news().settle(.1)
                if not answerable:
                    continue
                self.assertNotEqual(card(world), before)
                if title in world.screen.text():
                    continue                    # it is wide enough to see the difference
                self.assertIn("换了一个请求", world.screen.text())
                self.whole(world, size)
                later(.38)
                world.turn(b"y")
                self.assertFalse(world.answers(), (size, keys_))
                world.settle(.7)
                self.assertIn("标签 1", joined(world.screen.text()), "the title is cut, so the tab tells them apart")
                self.assertNotIn("换了一个请求", world.screen.text())
                self.assertEqual(world.key("y").answers()[0][1:3], ("term_two", "other"))
        world = self.world()
        world.key("down", "up")
        self.assertNotIn("换了一个请求", world.text(), "the user went there")
        self.assertIn("标签", self.world([session("a", "codex", "odd\u3000title", "x", "needs_you", 1, prompt=prompt)]).text())

    def test_the_whole_title_belongs_to_the_request(self):
        for size in SIZES:
            world = self.one(*size)
            world.desk.page.claims = [c for c in world.desk.page.claims if c[3] != "title"]
            self.assertFalse(layout.intact(world.desk.page), "without its title it cannot be answered")

    def test_input_that_was_waiting(self):
        """The loop itself, on a real pipe: thousands of keys and a Y wait while the request is replaced."""
        read, write = os.pipe()
        kept = os.dup(0)
        with patch.object(desk_module.time, "monotonic", fakes.REAL):
            world = self.one(100, 30)
            world.clock_was, d, frames = Clock.t, world.desk, []
            rows = [dict(world.sessions[0], prompt=approve("git push --force", tag="b"))]+world.sessions[1:]
            world.client.rows, world.client.changed = rows, True
            os.write(write, b"e"*8192+b"y")
            nothing = lambda *_: None
            out = fakes.SimpleNamespace(left="", write=frames.append, flush=nothing)
            real, rounds = select.select, []

            def watched(r, w, x, t=None):
                rounds.append(1)
                if len(rounds) == 12:
                    os.write(write, b"y")       # quiet for a moment only
                if len(rounds) == 16:
                    os.close(write)
                return real([fd for fd in r if fd == 0], [], [], 0 if t == 0 else .01)

            os.dup2(read, 0)
            try:
                with patch.object(desk_module, "Output", lambda fd: out), patch.object(os, "set_blocking", nothing), \
                        patch.object(desk_module, "termios", fakes.SimpleNamespace(tcgetattr=nothing, tcsetattr=nothing, TCSADRAIN=0)), \
                        patch.object(desk_module, "tty", fakes.SimpleNamespace(setraw=nothing)), \
                        patch.object(desk_module, "signal", fakes.SimpleNamespace(set_wakeup_fd=lambda fd: -1, signal=nothing, SIGWINCH=0)), \
                        patch.object(desk_module, "select", fakes.SimpleNamespace(select=watched)):
                    d.run()
            finally:
                os.dup2(kept, 0)
                os.close(kept)
                os.close(read)
        self.assertFalse(world.answers())
        self.assertLess(len(frames), 9, "and all these keys did not repaint the page")

    def test_input_that_was_waiting_step_by_step(self):
        world = self.one()
        later(1)
        world.sessions[0]["prompt"] = approve("git push --force", tag="b")
        world.client.changed = True
        world.turn(b"e"*280, more=True)
        for _ in range(4):                      # it takes a while until all of it was read
            later(.2)
            world.turn(b"y"+b"e"*40, more=True)
        later(.7)
        world.turn(b"y")
        self.assertFalse(world.answers(), "it was waiting all the time")
        later(.7)
        world.turn(b"y")
        self.assertEqual(world.answers()[0][2], "pb")

    def test_input_typed_before_the_frame(self):
        """A Y that arrives late, while the new request stands there for half a second already."""
        world = self.one()
        later(1)
        world.sessions[0]["prompt"] = approve("git push --force", tag="b")
        world.client.changed = True
        world.turn(more=True)
        later(.5)
        world.turn(b"y")
        self.assertFalse(world.answers())
        self.assertIn("松开一秒再按", world.text())

    def test_unknown_keys_do_not_repaint(self):
        for keys_ in ([], ["v"], ["?"], ["u"], ["m"], ["m", "a"], ["o"]):
            world = self.world(quiet(), 100, 30).key(*keys_)
            world.settle()
            frames = world.desk.frames
            with patch.object(world.pipe, "write", lambda text: self.fail("a frame")), \
                    patch.object(desk_module, "layout", lambda *_: self.fail("a layout")):
                world.desk.hear(world.decoder, b"#;"*90 if "m" in keys_ else b"e#;"*90, Clock.t)
            self.assertEqual(world.desk.frames, frames)
        world, sent = self.world(quiet(), 100, 30).settle(), []
        real = world.pipe.write
        world.pipe.write = lambda text: sent.append(text) or real(text)
        world.turn(BYTES["down"]*40+b"/abc"+b"\x7f"*3)
        self.assertEqual(len(sent), 1, "a burst is one frame")
        self.assertEqual(world.desk.query, "")
        world = self.world(busy())
        world.turn(b"m\x1b[<0;30;4M")
        self.assertEqual(world.calls, [], "the click was meant for the page before")

    def test_the_rest_of_a_broken_paste(self):
        world = self.one()
        later(1)
        world.turn(b"\x1b[200~")
        later(.51)
        world.turn(b"\x1b")
        later(.51)
        world.turn()
        later(.36)
        world.turn(b"y\x1b[201~").turn()
        self.assertFalse(world.answers())
        self.assertFalse(world.key("y", "n", "y", wait=1.2).answers(), "keys that decide do not lift it")
        self.assertFalse(world.key("e", "y").answers(), "nor does one that came at once")
        self.assertFalse(world.key("e", "#", wait=1.1).key("y").answers(), "nor any letter")
        self.assertEqual(len(world.key("down", "up", wait=1.1).key("y").answers()), 1)

    def test_two_folders_for_one_session(self):
        for which in ("herdr", "bridge"):
            world = self.one().listen()
            other = [dict(world.sessions[0], folder="production")]+world.sessions[1:]
            if which == "herdr":
                world.native = other
            else:
                world.client.rows, world.client.changed = other, True
            world.settle(.5).settle(.5)
            self.assertFalse(world.desk.doubts, "a fresh snapshot is there")
            self.assertIn("目录还对不上", world.text())
            self.assertFalse(world.desk.last.offers("yes") or world.key("y", "n").answers(), which)
            self.assertEqual(world.key("enter").calls[-1], ("focus", "w1:rel"))
            world.native, world.client.rows, world.client.changed = None, world.sessions, True
            world.settle(.5)
            self.assertEqual(len(world.key("y").answers()), 1, "now they agree")
        for name, path, same in (("~", str(fakes.HOME), 1), ("", "/", 1), ("a"*58, "/x/"+"a"*70, 1), ("b", "/x/a", 0), ("a", "/x/ab", 0),
                                 ("[已隐藏]", "/x/sk-123", 0), ("key-[已隐藏]", "/x/key-1", 1), ("key-[已隐藏]", "/x/other", 0), (None, "/x/a", 0),
                                 ("[已隐藏].prod", "/x/sk-1.prod", 1), ("[已隐藏].prod", "/x/sk-1.test", 0), ("a[已隐藏]b[已隐藏]c", "/x/a1b2c", 1),
                                 ("a[已隐藏]b[已隐藏]c", "/x/a12c", 0), ("k[已隐藏]"+"b"*52, "/x/k1"+"b"*70, 0)):
            self.assertEqual(runtime.same_folder(name, path), bool(same), (name, path))

    def test_a_name_that_is_being_typed(self):
        for size in SIZES+[(50, 26)]:
            world = self.world([session("a", "claude", "甲", "app", "idle", 1)]+busy()[:1]+busy()[2:], *size)
            while world.desk.picked != "w1:a":
                world.key("down")
            world.key("r", "b", "o")
            world.sessions.pop(0)
            world.news().settle(.5)
            later(.45)
            world.turn(b"y").turn(b"n")
            self.assertFalse(world.answers() or world.client.sent, size)
            self.assertEqual(world.desk.draft[-4:], "boyn")
            self.assertIn("这个会话已经关闭", world.text())
            self.assertIn("boyn", world.text())
            self.whole(world, size)
            world.key("esc")
            self.assertNotIn("boyn", world.text())
            if size != (50, 26):
                self.assertEqual(len(world.key("esc", "y").answers()), 1)

    def test_nothing_is_answered_while_leaving(self):
        for key in ("c", "enter", "3", "back"):
            world = self.one()
            if key == "back":
                world.focused = "w1:dep"
                world.settle(.5)
                world.focused = "w1:home"
                world.settle(.5)
            world.hands.stuck = True
            world.key(key)
            later(.72)
            world.turn(b"y").turn(b"n")
            self.assertFalse(world.answers(), key)
            if key in ("c", "enter"):           # the card is still there
                self.assertIn("正在打开", world.text())
            world.hands.release()
            world.turn(b"y")
            self.assertFalse(world.answers(), key)
            self.assertFalse(world.turn().desk.leaving)
        focus = desk_module.focus
        world = self.one()
        desk_module.focus = lambda pid: (_ for _ in ()).throw(OSError("gone"))
        world.key("enter").turn()
        self.assertIn("Herdr 没有回应", world.text())
        world.turn(b"y")
        self.assertFalse(world.answers(), "this was not in view yet")
        self.assertEqual(len(world.settle(.3).key("y").answers()), 1)
        desk_module.focus = focus

    def test_opening_a_session_clears_only_what_was_read_there(self):
        world = self.one(60, 20)
        for i in range(3):
            world.news(prompt=approve(f"make {i}", tag=f"m{i}"))
            world.settle(.5).key("y")
            world.finish("unknown", f"结果 {i}。")
        world.news(state="working", prompt=None)
        self.assertEqual([f"结果 {i}。" in world.text() for i in range(3)], [False, False, True])
        world.key("enter").settle(.5)
        self.assertEqual(len(world.desk.outcomes), 2, "two of them were not on the screen")
        world.sessions[0].update(key="another", title="别的任务")
        world.news().settle(.5)
        while world.desk.picked != "w1:rel":
            world.key("down")
        world.key("enter").settle(.5)
        self.assertEqual(len(world.desk.outcomes), 2, "they belong to another conversation")

    def test_an_unclear_result_is_never_called_an_answer(self):
        for size in SIZES:
            world = self.one(*size).key("y")
            world.finish("unknown", "操作结果未确认。")
            for step in range(3):
                self.assertNotIn("已经回答过", world.text())
                self.assertIn("不确定有没有送到", world.text())
                self.assertFalse(world.key("y").desk.last.offers("yes"))
                world.key("x")
            self.assertEqual(len(world.answers()), 1)

    def test_enter_opens_what_was_on_the_screen(self):
        for here in (True, False):
            with patch.object(desk_module, "ANSWER_HERE", here):
                for raw in (b"\r", b"1"):
                    world = self.world()
                    first = world.desk.picked
                    world.sessions[1]["state"] = "working"
                    world.sessions[1].pop("prompt")
                    world.client.changed = True
                    world.turn(raw).turn()
                    self.assertEqual(world.calls, [("focus", first)], "it works now, but it is what was there")
                    world = self.world()
                    world.sessions.pop(1)
                    world.desk.next = 0
                    world.turn(more=True)
                    world.turn(raw).turn()
                    self.assertEqual(world.calls, [])
                    self.assertIn("已经", world.text().split("\n")[-2 if world.size[1] >= 24 else -1])
                world = self.world()
                world.sessions[1]["key"] = "another conversation"
                world.desk.next = 0
                world.turn(more=True)
                world.turn(b"\r").turn()
                self.assertEqual(world.calls, [])
                world = self.world()
                world.turn(BYTES["down"]+b"\r").turn()
                self.assertEqual(world.calls, [("focus", "w1:rel")], "the user moved there")

    def test_a_key_that_repeats_does_not_give_more_rights(self):
        world = self.one().key("right", "y")
        for _ in range(8):
            later(.91)
            world.turn(b"y")
        self.assertFalse(world.answers())


class FourthLook(Case):
    """And those of the last one."""

    def test_the_same_to_the_eye(self):
        """The two sources of a note differ by an empty line that nobody can see."""
        prompt = lambda blank, tag: approve("make", tag=tag, title="Would you like to run the following command?") | dict(
            note="Environment: local\n"+blank+"It writes a file")
        for change in (dict(key="another"), dict(id="term_new")):
            world = self.one(prompt=prompt("", "a"))
            later(1)
            before = card(world)
            world.sessions[0].update(change, prompt=prompt("\n", "b"))
            world.news().settle(.1)
            self.assertIn("换了一个请求", card(world))
            later(.38)
            world.turn(b"y")
            self.assertFalse(world.answers())
            world.settle(.7)
            self.assertEqual(card(world), before)
            self.assertEqual(world.key("y").answers()[0][2], "pb")

    def test_the_notice_waits_for_the_eye(self):
        for away in ("focus", "tab", "pipe"):
            world = self.one()
            later(1)
            if away == "focus":
                world.turn(b"\x1b[O")
            elif away == "tab":
                world.focused = "w1:srch"
                world.settle(.3)
            else:
                world.pipe.stuck = True
            world.sessions[0]["prompt"] = dict(world.sessions[0]["prompt"], id="other")
            world.news()
            for _ in range(13):
                later(.1)
                world.turn()
            if away == "focus":
                world.turn(b"\x1b[I")
            elif away == "tab":
                world.focused = "w1:home"
                world.settle(.3)
            world.pipe.stuck = False
            world.turn().turn()
            self.assertIn("换了一个请求", world.screen.text(), away)
            later(.38)
            world.turn(b"y")
            self.assertFalse(world.answers(), away)
            later(.7)
            world.turn()
            self.assertNotIn("换了一个请求", world.screen.text())
            self.assertEqual(world.key("y").answers()[0][2], "other")

    def test_only_the_event_that_began_before(self):
        """A mouse release is cut in two. Its end and a Y wait together, and the request is another one by then."""
        world = self.one()
        later(1)
        world.sessions[0]["prompt"] = approve("git push --force", tag="b")
        world.client.changed = True
        world.turn(b"e"*200+b"\x1b[<0;12;", more=True)
        later(.42)
        world.turn(b"5my")
        self.assertFalse(world.answers())
        world = self.one()
        x, y = next((x+1, y+1) for x, y, w, h, a in world.desk.last.hits if a == "yes")
        later(1)
        world.turn()
        for part in (b"\x1b[<0;", f"{x};".encode(), f"{y}M".encode()):
            world.turn(part)
            later(.02)
        self.assertEqual(len(world.answers()), 1, "a click in three parts still counts")

    def test_a_navigation_that_takes_too_long(self):
        """It started, its time is over, but it can still take the user away."""
        free, begun = threading.Event(), threading.Event()
        world = self.one()
        d = world.desk
        world.hands = d.hands = hands.Hands()
        self.addCleanup(d.hands.close)
        desk_module.focus = lambda pid: begun.set() or free.wait(5)
        world.key("enter")
        self.assertTrue(begun.wait(2))
        later(3.1)
        world.turn().turn()
        self.assertIn("Herdr 没有回应", world.text())
        later(.39)
        world.turn(b"y").turn()
        self.assertFalse(world.key("y", "y").answers(), "it still runs")
        free.set()
        end = fakes.REAL()+3
        while (d.leaving or d.doubts) and fakes.REAL() < end:
            later(.05)
            world.turn()
        self.assertFalse(d.leaving or d.doubts)
        world.turn(b"y")
        self.assertFalse(world.answers())
        # The jobs run on a real thread beside the simulated clock. One that ends
        # late may draw a new frame, and its time in view starts again.
        while d.hands.open and fakes.REAL() < end:
            world.turn()
        self.assertEqual(len(world.key("y").answers()), 1)

    def test_what_was_not_read_is_not_put_away(self):
        for key in (b"x", b"\r"):
            world = self.one().key("y")
            world.pipe.stuck = True
            ticket = world.answers()[0][-1]
            ticket.message, ticket.state = "说明。", "unknown"
            world.turn().turn()
            later(.5)
            world.turn(key).turn()
            self.assertEqual(len(world.desk.outcomes), 1, key)

    def test_digits_and_clicks_mean_what_was_on_the_screen(self):
        for how in ("1", "go", "enter"):
            world = self.one()
            later(1)
            spot = next((x+1, y+1) for x, y, w, h, a in world.desk.last.hits if a == "go:w1:rel" and h == 1)
            world.sessions[0].update(key="another", title="别的任务")
            world.desk.next = 0
            world.turn(more=True)
            world.turn({"1": b"1", "enter": b"\r"}.get(how) or f"\x1b[<0;{spot[0]};{spot[1]}M".encode(), more=True).turn()
            self.assertEqual(world.calls, [], how)
            if how != "go":                     # the click was dropped with its frame
                self.assertIn("已经换了，没有打开", world.text())
            world.settle(.3).key("enter")
            self.assertEqual(world.calls, [("focus", "w1:rel")])
        world = self.one()
        later(1)
        world.desk.known = {"w1:rel": ("w1:rel", "the one before")}
        world.desk.act("go:w1:rel")
        self.assertEqual(world.calls, [])

    def test_a_warning_on_the_narrow_board(self):
        real = [p for p in real_prompts().values() if p.get("warning")]
        long = approve("make "*30, tag="w") | dict(warning="It can not be undone, whatever happens. "*6)
        for prompt, folder in [*((p, "afterglow") for p in [*real, long]), (long, "authentication-gateway-production-eu-west-1-blue")]:
            for size in SIZES+ODD:
                rows = [dict(busy()[0], prompt=prompt, folder=folder)]+busy()[2:]
                world = self.world(rows, *size).key("v")
                if world.desk.mode != "board" or not world.desk.last.columns:
                    continue
                self.whole(world, size)
                x, y, w, h = next(spot[:4] for spot in world.desk.last.hits if spot[4] == "pickrow:w1:rel")
                text = "\n".join("".join(cell[0] for cell in row[x:x+w]) for row in world.screen.cells[y:y+h])
                self.assertIn("⚠", text, size)
                if not world.desk.last.consent:
                    self.assertIn("到会话里看完再回答", bare(text), (size, text))
                    self.assertTrue(world.desk.last.offers("go:w1:rel"))
                    self.assertFalse(world.key("y").answers())


SET_BLOCKING = os.set_blocking
SEEDS = 2, 4, 6, 7


class Anything(Case):
    def test_random(self):
        """News, keys, clicks, pastes, resizes and focus changes in any order, over a slow line, with two
        sources that learn of a change one after the other. The test keeps its own books about what the
        user can have seen, from the bytes that reached the terminal."""
        pool = [p for p in real_prompts().values() if p["options"]]+[
            approve(LONG, tag="z"), *[approve("make all é 👩‍💻  --x", tag="y")]*6,
            *[approve("make", tag="v") | dict(note="Build it  all", warning="It takes long.\nReally.")]*4, *[approve("rm \u202etxt.exe", tag="o")]*5,
            *[dict(approve("x"), kind="plan", title="Implement this plan?", detail="")]*3]
        total, kinds = 0, set()
        for seed in SEEDS:
            total += self.wander(random.Random(seed), seed, pool, kinds)
        self.assertGreater(total, 40, "the test does answer something")
        self.assertTrue({"answer", "click", "split", "wider"} <= kinds, kinds)

    def wander(self, rng, seed, pool, kinds):
        rows = busy()
        world = self.world(rows, 100, 30).listen()
        d, serial, sent, step, op = world.desk, 0, [], 0, ""
        theirs, native = [dict(r) for r in rows], [dict(r) for r in rows]     # what the bridge says, what Herdr says
        world.client.rows, world.native = theirs, native
        behind = []             # changes that one of them has not heard of yet
        state = dict(front=True, since={}, pressed=-9.0, before=-9.0, size=None, turned=set(), armed=-99.0, lost=-9.0, heard={},
                     split=None)
        real = world.client.answer

        def names(row):
            """Everything that makes a request this one, as both sources tell it."""
            pane = next((p for p in d.s.get("panes", []) if p["terminal_id"] == row["id"]), {})
            return (row["id"], row["agent"], row["key"], row["folder"], json.dumps(row.get("prompt")),
                    pane.get("agent"), (pane.get("agent_session") or {}).get("value"), pane.get("cwd"))

        def visible():
            """Which requests have been on the screen, whole and in front of the user, in one place, since when."""
            screen = card(world)
            ok = state["front"] and world.focused == "w1:home" and not world.dead
            now = {}
            for r in theirs:
                prompt = r.get("prompt")
                if ok and prompt and re.search("Y |按 W", screen) and not lost(prompt, screen):
                    corner = d.last.proof[:2] if d.last.consent else (0, 0)
                    places = tuple((*corner, y, m.start()) for y, line in enumerate(screen.split("\n"))
                                   for m in re.finditer("Y |按 W|N |↵ 打", line))
                    name = names(r)+(places,)
                    now[name] = state["since"].get(name, Clock.t) if state["size"] == world.size else Clock.t
            state["since"], state["size"] = now, world.size
            if "按 W 确认放宽" not in screen:
                state["armed"] = -99.0
            elif state["armed"] < 0:
                state["armed"] = state["pressed"]

        def answer(tid, prompt, option=None, text=None):
            row = next(r for r in theirs if r["id"] == tid)
            truth = next(p for p in d.s["panes"] if p["terminal_id"] == tid)
            note = (seed, step, op, tid, prompt["title"], prompt["id"])
            self.assertEqual(prompt, row["prompt"], note)
            self.assertEqual((truth["agent"], (truth["agent_session"] or {}).get("value")), (fakes.NAMES[row["agent"]], row["key"]), note)
            self.assertEqual(Path(truth["cwd"]).name, Path(row["folder"]).name, note)
            self.assertFalse(any(job.group == "go" and not job.over for job in world.hands.open), note)
            self.assertGreaterEqual(d.s_at, state["heard"].get(truth["pane_id"], -9), note)     # nothing newer was told
            self.assertGreaterEqual(d.s_at, state["lost"], note)
            since = [at for name, at in state["since"].items() if name[:-1] == names(row)]
            self.assertTrue(since, note)
            self.assertGreaterEqual(Clock.t-since[0], .35-1e-6, note)
            self.assertFalse(world.pipe.left, note)
            self.assertNotIn((tid, prompt["id"]), sent, note)
            self.assertNotIn(op, ("burst", "paste", "news", "ticket", "stream"), note)
            self.assertNotEqual(prompt["title"]+(prompt.get("detail") or "-"), "Implement this plan?-", note)
            self.assertNotIn("\u202e", prompt.get("detail") or "", note)
            chosen = next(o for o in prompt["options"] if o["id"] == option)
            quiet = Clock.t-state["before"]
            self.assertGreaterEqual(quiet, .6-1e-6, note)
            if prompt["id"] not in state["turned"]:
                self.assertIn(chosen, (asks.options(prompt)[0], asks.refusal(prompt)), note)
            if chosen["role"] == "accept_more":
                self.assertLess(Clock.t-state["armed"], 8, note)
                self.assertTrue(state["key"] in b"wW" or quiet >= .9-1e-6, note)
                kinds.add("wider")
            if op == "split":
                self.assertLessEqual(Clock.t-state["split"][0], .1+1e-6, note)
                self.assertEqual(state["split"][1], card(world), note)
            kinds.add(op)
            sent.append((tid, prompt["id"]))
            return real(tid, prompt, option)

        def change(which, what, order="both"):
            """order: who hears of it at once. The other one follows some steps later."""
            for name, source in (("bridge", theirs), ("herdr", native)):
                if order in ("both", name):
                    for k, v in what.items():
                        source[which].pop(k, None) if v is None else source[which].update({k: v})
                else:
                    behind.append((name, which, what))
            if order != "herdr":
                world.client.changed = True
            if order != "bridge" and set(what) & {"agent", "key", "folder", "state"}:
                pid = "w1:"+native[which]["id"][5:]
                if not world.dead:
                    world.tell(pid)
                    told = world.stream.panes[-1]
                    known = next((p for p in d.s["panes"] if p["pane_id"] == pid), {})
                    if any(told[k] != known.get(k) for k in ("agent", "agent_status", "agent_session", "cwd")):
                        state["heard"][pid] = Clock.t

        def go(raw=b""):
            world.turn(raw)
            visible()

        def click(x, y):
            return f"\x1b[<0;{x+1};{y+1}M".encode()

        world.client.answer = answer
        visible()
        later(1)
        for step in range(1150):
            op = rng.choice(["wait", "wait", "key", "key", "answer", "answer", "answer", "answer", "click", "click", "split", "split", "paste", "news",
                             "news", "news", "ticket", "ticket", "resize", "focus", "tab", "online", "herdr", "burst", "race", "race", "race",
                             "hang", "slow", "chase", "chase", "catchup", "catchup", "stream", "wider", "wider", "wider", "expire"])
            later(rng.choice([.001, .02, .1, .3, .5, .7, .7, 1.2]))
            raw, spot = b"", None
            if step % 12 == 0:          # back to the plain home, or most of the time nothing can be answered
                world.pipe.stuck = False
                for _ in range(2):
                    go(b"\x1b")
                    later(.02)
                    go()
                d.mode, d.duo, d.dirty = "home", "auto", True
                go()
                later(.4)
            hits = [h for h in d.last.hits if h[4] in ("yes", "widen", "no") or h[4].startswith("pick:")] if d.last else []
            if op == "key":
                raw = rng.choice([*BYTES.values(), b"j", b"k", b"b", b"v", b"d", b"x", b"/", b"q", b"?", b"1", b"r", b"\x1b", b"u", b"m"])
            elif op == "answer":
                raw = rng.choice([b"y", b"y", b"n", b"Y", b"w"])
            elif op == "burst":
                raw = b"".join(rng.choice([b"y", b"n", BYTES["right"], BYTES["down"], b"\r"]) for _ in range(rng.randrange(2, 5)))
            elif op in ("click", "split") and d.last and d.last.hits:
                x, y, w, h, act = rng.choice(hits if hits and rng.random() < .7 else d.last.hits)
                spot = x+rng.randrange(w), y+rng.randrange(h)
                raw = click(*spot)
                if op == "split":
                    cut = rng.randrange(1, len(raw))
                    state["split"] = Clock.t, card(world)
                    go(raw[:cut])
                    raw = raw[cut:]
                    later(rng.choice([.001, .03, .09, .11, .45, 2]))
                    if rng.random() < .3:
                        change(rng.randrange(5), dict(activity=f"第 {step} 步"))
                        go()
            elif op == "paste":
                whole = rng.choice([b"\x1b[200~y y n\ryes\x1b[201~", b"\x1b[200~y\x1b[Ay\x1b]y\x1b[201~"])
                cuts = sorted(rng.sample(range(1, len(whole)), 3))
                for a, b in zip([0, *cuts], cuts):
                    go(whole[a:b])
                    # An Escape that stands alone for long would be one.
                    later(rng.choice([.001, .05, .3]+[.6, 1.1]*(not world.decoder.rescue)))
                    go()
                raw = whole[cuts[-1]:]
            elif op == "hang":
                world.hands.stuck = True
            elif op == "slow":
                world.pipe.stuck = True
            elif op == "stream" and d.watch is not None:
                d.watch.lost = True
                state["lost"] = Clock.t
                raw = b"y"
            elif op == "catchup":
                due, behind[:] = behind[:], []
                for name, which, what in due:
                    change(which, what, name)
                behind.clear()
            elif op in ("wider", "expire") and d.last and d.last.consent:
                go(BYTES["right"])
                later(.7)
                state["turned"] |= {r["prompt"]["id"] for r in theirs if r.get("prompt")}
                state["before"], state["pressed"] = state["pressed"], Clock.t
                go(b"y")
                later(rng.choice([.7, .8, .92, 1.2, 7.9]) if op == "wider" else rng.choice([8, 8.01, 20]))
                raw = rng.choice([b"w", b"w", b"y"])
            elif op in ("news", "race", "chase"):
                which = rng.randrange(5)
                row = theirs[which]
                serial += 1
                order = rng.choice(["both", "both", "bridge", "herdr"])
                what = rng.choice(["prompt"]*7+["gone", "gone", "agent", "key", "key", "title", "activity", "folder"])
                if op == "chase" and hits:      # something else moves the card away under the finger
                    x, y, w, h, act = rng.choice(hits)
                    raw = click(x+rng.randrange(w), y)
                    which = rng.choice([i for i in range(5) if "w1:"+theirs[i]["id"][5:] != d.picked])
                    what = rng.choice(["gone", "prompt"])
                    order = "both"
                elif op == "race":
                    raw = rng.choice([b"y", b"n", BYTES["right"]])
                new = dict(state="needs_you", prompt=dict(rng.choice(pool), id=f"n{serial}", fp=f"f{serial}"))
                change(which, dict(
                    prompt=new, gone=dict(prompt=None, state=rng.choice(["working", "idle", "done"])),
                    agent=dict(new, agent=rng.choice(["claude", "codex", "agy"]), key=f"k{serial}"), key=dict(new, key=f"k{serial}"),
                    title=dict(title=rng.choice(["改名", "👍🏽 任务", "x"*50])), activity=dict(activity=f"第 {serial} 步"),
                    folder=dict(folder=rng.choice(["alpha", "beta"])))[what], order)
                if op == "chase" and raw:
                    page = d.last
                    go()
                    # Best of all where a button has just come to stand.
                    fresh = [(x+i, y) for x, y, w, h, act in (d.last.hits if d.last else []) if act in ("yes", "widen", "no")
                             for i in range(w) if page.click(x+i, y) != act]
                    raw = click(*rng.choice(fresh)) if fresh else raw
            elif op == "ticket":
                for *_, tid, ident, _, ticket in world.answers():
                    if ticket.state == "sending":
                        ticket.message, ticket.state = "说明。", rng.choice(["done", "done", "rejected", "unknown"])
                        if ticket.state == "rejected":
                            sent.remove((tid, ident))
            elif op == "resize":
                world.size = rng.choice([(100, 30)]*3+[(80, 24), (60, 20), (132, 40), (50, 20), (20, 5), (1, 1)])
                if rng.random() < .5:       # the signal may come later
                    visible()
                world.pipe.left = ""
                world.screen = fakes.Screen(*world.size)
                d.landing = None
                d.resized()
            elif op == "focus":
                state["front"] = rng.random() < .9
                raw = b"\x1b[I" if state["front"] else b"\x1b[O"
            elif op == "tab":
                world.focused = rng.choice(["w1:home"]*9+["w1:rel"])
                d.next = 0
            elif op == "online":
                world.client.online = rng.random() < .9
                world.client.rows = theirs if world.client.online else []
                world.client.changed = True
            elif op == "herdr":
                world.dead = rng.random() < .1 and not world.dead
                d.next = 0
            if world.dead or not state["front"] or world.focused != "w1:home":
                state["since"] = {}
            if op != "hang" and world.hands.stuck and rng.random() < .3:
                world.hands.release()
            if op != "slow" and world.pipe.stuck and rng.random() < .4:
                world.pipe.stuck = False
            if op in ("click", "split", "burst", "race", "chase") or raw in (BYTES["left"], BYTES["right"]):
                state["turned"] |= {r["prompt"]["id"] for r in theirs if r.get("prompt")}
            state["before"] = state["pressed"]
            if raw and set(raw) & set(b"ynYwW\r") and op not in ("paste", "click", "split", "chase"):
                state["pressed"] = Clock.t
            if raw and op in ("click", "split", "chase") and d.gate.pressed == Clock.t:
                state["pressed"] = Clock.t
            before = d.gate.pressed
            state["key"] = raw if len(raw) == 1 else b"-"
            go(raw)
            if d.gate.pressed != before:        # a click may or may not have hit a button
                state["pressed"] = d.gate.pressed
            visible()
            go()
            self.assertEqual(d.faults, [], (seed, step, op))
            if step % 25 == 0 and not world.pipe.left and d.last and (d.last.w, d.last.h) == world.size:
                self.whole(world, (seed, step))
        return len(sent)


class Unnamed(Case):
    """Codex behind its shared server: Herdr knows no conversation, the bridge does."""

    def world_of(self, **more):
        rows = [session("srch", "codex", "优化搜索响应", "atlas", "working", 1, activity="正在跑 tests/search", **more)]+quiet()[:1]
        with patch.object(fakes, "talk", lambda r, real=fakes.talk: None if r["agent"] == "codex" else real(r)):
            native = fakes.herdr(rows)
        world = self.world(rows)
        world.title = "优化搜索响应 | atlas"

        def snapshot(real=world.snapshot):
            found = real() | json.loads(json.dumps(native)) | dict(focused_pane_id=world.focused)
            for pane in found["panes"]:
                if pane.get("agent") == "codex":
                    pane["terminal_title_stripped"] = world.title
            return found
        world.snapshot = snapshot
        for _ in range(5):
            world.desk.next = 0
            later(1)
            world.settle(1)
        return world

    def test_what_the_bridge_knows_is_shown(self):
        world = self.world_of()
        row = next(p for p in world.desk.rows if p["kind"] == "codex")
        self.assertEqual((row["title"], row["line"], row["unsure"]), ("优化搜索响应", "正在跑 tests/search", False))
        self.assertIn("正在跑 tests/search", world.text())
        self.assertEqual(row["who"], (row["pane_id"], world.client.sessions[0]["key"]))

    def test_its_question_can_be_answered_once(self):
        world = self.world_of()
        world.client.rows[0].update(state="needs_you", prompt=approve("make test", tag="u"))
        world.client.changed = True
        world.settle(2)
        self.assertIn("make test", world.text())
        later(2)
        world.settle(2)
        world.key("y")
        self.assertEqual([what[:3] for what in world.client.sent if what[0] == "answer"], [("answer", "term_srch", "pu")])

    def test_a_new_title_may_be_a_new_conversation(self):
        """The bridge still tells the old one. Nothing of it can be answered until it had the time to look again."""
        world = self.world_of()
        world.client.rows[0].update(state="needs_you", prompt=approve("make old", tag="old"))
        world.client.changed = True
        world.settle(3)
        self.assertIn("make old", world.text())
        world.title = "别的事 | atlas"
        world.desk.next = 0
        world.settle(.3)
        self.assertNotIn("make old", world.text())
        world.key("y")
        self.assertFalse(world.answers())
        world.client.rows[0].update(key="key-new", title="别的事", prompt=approve("make new", tag="new"))
        world.client.changed = True
        world.settle(.3)
        later(3)
        world.turn().turn().turn()
        self.assertIn("make new", world.text(), "without anybody asking for it")

    def test_a_title_event_arrives_with_y(self):
        world = self.world_of().listen()
        world.client.rows[0].update(state="needs_you", prompt=approve("make old", tag="old"))
        world.client.changed = True
        world.settle(3)
        self.assertTrue(world.desk.last.offers("yes"))
        later(1)
        world.title = "别的事 | atlas"
        world.tell("w1:srch")
        # A pane_updated by itself does not ask for a snapshot.
        world.stream.read = lambda: (set(), [world.stream.panes.pop(0)], None)
        world.turn(b"y")
        self.assertFalse(world.answers())
        self.assertIn("w1:srch", world.desk.doubts)
        later(.3)
        world.turn().turn()
        self.assertNotIn("make old", world.text())
        world.client.rows[0].update(key="key-new", title="别的事", prompt=approve("make new", tag="new"))
        world.client.changed = True
        world.turn()
        later(3)
        world.turn().turn().turn()
        self.assertIn("make new", world.text())
        self.assertEqual([a[2] for a in world.key("y").answers()], ["pnew"])

    def test_another_conversation_is_another_one(self):
        world = self.world_of()
        before = next(p for p in world.desk.rows if p["kind"] == "codex")["who"]
        world.client.rows[0].update(key="key-new", title="别的事")
        world.client.changed = True
        world.settle(6)
        row = next(p for p in world.desk.rows if p["kind"] == "codex")
        self.assertEqual(row["title"], "别的事")
        self.assertNotEqual(row["who"], before)

    def test_another_assistant_is_not_believed(self):
        world = self.world_of()
        world.client.rows[0]["agent"] = "claude"
        world.client.changed = True
        world.settle(3)
        self.assertNotIn("正在跑 tests/search", world.text())


class Beside(Case):
    """Fugato Live opens by itself, once, beside the session in view."""

    def one(self, crew=None, kind="codex", focused="w1:srch", tid="srch", **more):
        world = self.world([session(tid, kind, "优化搜索响应", "atlas", "working", 1, **more)]+quiet()[:2], focused=focused)
        self.crew(world, crew)
        return world

    def crew(self, world, crew):
        world.client.rows[0]["crew"] = crew
        world.client.changed = True
        world.desk.next = 0
        world.settle(2)

    def opened(self, world):
        return [c[1] for c in world.calls if c[0] == "beside"]

    def test_once_when_the_first_worker_starts(self):
        for kind in ("codex", "agy"):
            world = self.one(kind=kind)
            self.assertEqual(self.opened(world), [])
            self.crew(world, dict(running=1))
            self.assertEqual(self.opened(world), ["w1:srch"], kind)
            for crew in (dict(running=2), dict(done=2), None, dict(running=1)):
                self.crew(world, crew)
            self.assertEqual(self.opened(world), ["w1:srch"], "closed stays closed")
        self.assertEqual(self.opened(self.one(dict(running=3), kind="claude")), [], "Claude Code shows its own")

    def test_not_for_what_ran_before(self):
        world = self.world([session("srch", "codex", "优化搜索响应", "atlas", "working", 1, crew=dict(running=1))], focused="w1:srch")
        self.crew(world, dict(running=2))
        self.assertEqual(self.opened(world), [])

    def test_only_in_view(self):
        world = self.one(focused="w1:home")
        self.crew(world, dict(waiting=1))
        self.assertEqual(self.opened(world), [])
        world.focused = "w1:srch"
        self.crew(world, dict(waiting=1))
        self.assertEqual(self.opened(world), ["w1:srch"], "when the user comes to it")
        world = self.one(focused="w1:home")
        self.crew(world, dict(running=1))
        world.focused = "w1:srch"
        self.crew(world, dict(done=1))
        self.assertEqual(self.opened(world), [], "it is over")

    def test_when_there_is_room(self):
        world = self.one()
        world.wide = 100
        world.settle(1)
        self.crew(world, dict(running=1))
        self.assertEqual(self.opened(world), [])
        world.wide = 172
        self.crew(world, dict(running=1))
        self.assertEqual(self.opened(world), ["w1:srch"])

    def test_what_did_not_work_is_tried_again_later(self):
        world = self.one()
        world.beside = "gone"
        self.crew(world, dict(running=1))
        self.crew(world, dict(running=2))
        self.assertEqual(self.opened(world), ["w1:srch"], "not at once")
        world.beside = "opened"
        later(4)
        self.crew(world, dict(running=1))
        self.crew(world, dict(running=2))
        self.assertEqual(self.opened(world), ["w1:srch"]*2)

    def test_whose_it_is(self):
        world = self.one()
        self.crew(world, dict(running=1))
        self.assertEqual(next(c for c in world.calls if c[0] == "beside"), ("beside", "w1:srch", "term_srch", "codex", "key-srch"))

    def test_an_unnamed_one_that_was_at_work_before(self):
        rows = [session("srch", "codex", "优化搜索响应", "atlas", "working", 1, crew=dict(running=1))]+quiet()[:1]
        with patch.object(fakes, "talk", lambda r, real=fakes.talk: None if r["agent"] == "codex" else real(r)):
            native = fakes.herdr(rows)["panes"]
        with patch.object(fakes.World, "snapshot", lambda w, real=fakes.World.snapshot: real(w) | dict(panes=json.loads(json.dumps(native)))):
            world = self.world(rows, focused="w1:srch")
            world.settle(6)
            self.crew(world, dict(running=2))
            world.settle(6)
            self.assertFalse(next(p for p in world.desk.rows if p["kind"] == "codex")["unsure"])
            self.assertEqual(self.opened(world), [])

    def test_opened_and_closed_by_hand(self):
        world = self.one()
        world.companions = {"w1:live": "w1:srch"}
        self.crew(world, None)
        world.companions = {}
        self.crew(world, dict(running=1))
        self.assertEqual(self.opened(world), [])

    def test_another_conversation_in_the_same_pane(self):
        world = self.one()
        self.crew(world, dict(running=1))
        world.client.rows[0]["key"] = "key-other"
        self.crew(world, None)
        self.crew(world, dict(running=1))
        self.assertEqual(self.opened(world), ["w1:srch"]*2)

    def test_switched_off(self):
        look.put(dict(fugato="off"))
        self.addCleanup(look.put, dict(fugato="on"))
        world = self.one()
        self.crew(world, dict(running=1))
        self.assertEqual(self.opened(world), [])
        look.put(dict(fugato="on"))
        world.desk.reread()
        self.crew(world, dict(running=1))
        self.assertEqual(self.opened(world), ["w1:srch"])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
