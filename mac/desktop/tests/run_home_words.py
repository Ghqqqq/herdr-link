"""What the home says in small, daily moments: an answer that was interrupted, requests that can wait, a finished
search, the allowance that stops the work, the way to the phone page. Invented data only."""
import os
from pathlib import Path
import select
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes
from fakes import World, approve, choose, quiet, session
from hands import Hands
import look

SIZES = [(58, 25), (80, 24), (116, 30), (160, 44), (220, 60), (46, 16), (80, 17), (92, 20)]


def later_question(tag="opt", title="文案用哪一版？", **more):
    return choose(title, [("短的", ""), ("长的", "")], tag, optional=True) | more


class Case(unittest.TestCase):
    def setUp(self):
        self.worlds = []

    def world(self, *args, **more):
        self.worlds.append(World(*args, **more))
        return self.worlds[-1]

    def tearDown(self):
        for world in self.worlds:
            self.assertEqual(world.desk.faults, [], "nothing went wrong unnoticed")
            self.assertEqual(world.screen.cells, world.desk.last.cells)


class Interrupted(Case):
    """A question ends while its answer is being typed."""

    def typing(self, w, h, text="先看完日志再说"):
        rows = [session("ask", "codex", "补充说明", "app", "needs_you", 3, prompt=choose("要补充什么？", [("不用", "")], "one"))]
        world = self.world(rows, w, h).click("write")
        return world.key(*text)

    def test_the_text_stays_in_view_with_the_way_out(self):
        for size in SIZES:
            for change in ("ended", "replaced"):
                with self.subTest(size=size, change=change):
                    world = self.typing(*size)
                    if change == "ended":
                        del world.sessions[0]["prompt"]
                        world.news(state="working", activity="继续改")
                    else:
                        world.news(prompt=choose("另一个问题？", [("甲", "")], "two"))
                    text = world.text()
                    self.assertIn("先看完日志再说", text)
                    self.assertIn("没有发送", text)
                    self.assertIn("Esc", text)
                    self.assertTrue(world.desk.last.offers("esc"))
                    self.assertFalse(world.desk.last.offers("send_write"))
                    world.key("后", "back", "back", "enter")
                    world.turn(b"\x1b[200~more\x1b[201~").turn()
                    self.assertEqual(world.desk.write_draft, "先看完日志再说", "it is only shown")
                    self.assertFalse(world.client.sent)
                    self.assertFalse(world.calls)
                    world.settle(6).click("esc")
                    self.assertIsNone(world.desk.writing)
                    self.assertNotIn("先看完日志再说", world.text())

    def test_it_survives_a_resize(self):
        world = self.typing(116, 30)
        del world.sessions[0]["prompt"]
        world.news(state="working")
        for size in SIZES:
            self.assertIn("先看完日志再说", world.resize(*size).text(), size)

    def test_a_long_text_keeps_its_end_and_the_hint(self):
        for size in SIZES:
            world = self.typing(*size)
            world.turn(b"\x1b[200~"+("很长的回答"*40+"结尾").encode()+b"\x1b[201~").turn()
            del world.sessions[0]["prompt"]
            text = world.news(state="working").text()
            self.assertIn("结尾", text, size)
            self.assertIn("没有发送", text, size)
            self.assertIn("Esc", text, size)

    def test_the_next_question_starts_empty(self):
        world = self.typing(100, 30)
        world.news(prompt=choose("另一个问题？", [("甲", "")], "two")).key("enter")
        self.assertFalse(world.answers())
        world.key("esc").settle(2).key("e")
        self.assertEqual(world.desk.write_draft, "")


class CanWait(Case):
    """Codex can ask and go on working. Such a question never stands before one that holds up the work."""

    def rows(self):
        return [session("opt", "codex", "写发布说明", "atlas", "needs_you", 9, prompt=later_question()),
                session("old", "codex", "整理图标", "atlas", "needs_you", 7, prompt=later_question("opt2", "图标用哪一套？")),
                session("blk", "claude", "发布 2.4 版本", "afterglow", "needs_you", 2, prompt=approve("git push", tag="blk"))]

    def test_the_one_that_blocks_comes_first(self):
        for size in SIZES:
            world = self.world(self.rows(), *size)
            self.assertEqual([p["pane_id"] for p in world.desk.groups()[0]], ["w1:blk", "w1:opt", "w1:old"], size)
            self.assertEqual(world.desk.picked, "w1:blk", size)

    def test_an_optional_one_says_that_work_goes_on(self):
        for size in SIZES:
            world = self.world(self.rows(), *size)
            self.assertIn("可晚点答" if world.desk.phone() else "还在做", world.text(), size)
            world.key("down")
            self.assertEqual(world.desk.picked, "w1:opt")
            self.assertIn("它还在继续做", world.text(), size)
            blocking = self.world(self.rows()[2:], *size).text()
            self.assertNotIn("继续做", blocking)
            self.assertNotIn("还在做", blocking)
            self.assertNotIn("可晚点答", blocking)

    def test_it_can_still_be_answered(self):
        world = self.world(self.rows(), 80, 24).key("down", "y")
        self.assertEqual(world.answers()[0][:3], ("answer", "term_opt", "popt"))

    def test_a_request_that_is_being_read_stays_selected(self):
        world = self.world(self.rows()[:2], 116, 30)
        self.assertEqual(world.desk.picked, "w1:opt")
        world.sessions.append(self.rows()[2])
        world.news().settle(.5)
        self.assertEqual(world.desk.picked, "w1:opt", "nothing changes under the eyes")
        self.assertEqual(world.desk.groups()[0][0]["pane_id"], "w1:blk")
        # Whoever comes back later sees the one that blocks.
        world.turn(b"\x1b[O").settle(.5)
        world.turn(b"\x1b[I").settle(.5)
        self.assertEqual(world.desk.picked, "w1:blk")

    def test_a_selection_by_hand_stays(self):
        world = self.world(self.rows()[:2], 116, 30).key("down")
        self.assertEqual(world.desk.picked, "w1:old")
        world.sessions.append(self.rows()[2])
        world.news().settle(.5)
        self.assertEqual(world.desk.picked, "w1:old")
        world.turn(b"\x1b[O").settle(.5)
        world.turn(b"\x1b[I").settle(.5)
        self.assertEqual(world.desk.picked, "w1:old")


class FinishedSearch(Case):
    def requests(self):
        return [session("a", "claude", "发布甲", "app", "needs_you", 9, prompt=approve("make a", tag="a")),
                session("b", "claude", "发布乙", "app", "needs_you", 5, prompt=approve("make b", tag="b")),
                session("c", "codex", "别的", "app", "idle", 5)]

    def test_a_key_and_a_click_keep_the_match(self):
        for size in SIZES:
            for how in ("key", "click", "row"):
                with self.subTest(size=size, how=how):
                    world = self.world(self.requests(), *size).key("/", "乙")
                    self.assertFalse(world.desk.last.offers("yes"))
                    if how == "key":
                        world.key("tab")
                    elif how == "click":
                        if size[0] < 46:
                            continue
                        world.click("found")
                    elif world.desk.last.offers("pickrow:w1:b"):
                        world.click("pickrow:w1:b")
                    else:
                        continue
                    self.assertFalse(world.desk.find)
                    self.assertEqual((world.desk.query, world.desk.picked), ("乙", "w1:b"))
                    self.assertEqual([p["pane_id"] for p in world.desk.filtered()], ["w1:b"])
                    self.assertFalse(world.calls)
                    self.assertIn("乙", world.text())
                    if world.desk.last.offers("yes"):
                        world.key("y")
                        self.assertEqual(world.answers()[0][:4], ("answer", "term_b", "pb", "1"))
                        self.assertEqual(world.desk.query, "乙")
                    world.key("esc")
                    self.assertEqual(world.desk.query, "")
                    self.assertEqual(len(world.desk.filtered()), 3)

    def test_the_letters_are_text_until_then(self):
        world = self.world(self.requests(), 100, 30).key("/")
        world.turn(b"\x1b[200~\xe4\xb9\x99y\x1b[201~").turn()
        self.assertEqual(world.desk.query, "乙y")
        self.assertFalse(world.key("tab").client.sent)
        self.assertEqual(world.desk.filtered(), [])
        self.assertEqual(world.key("y").client.sent, [])
        self.assertIn("没有匹配的会话", world.text())

    def test_a_request_that_changes_meanwhile(self):
        world = self.world(self.requests(), 100, 30).key("/", "乙", "tab")
        world.sessions[1]["prompt"] = approve("rm -r build", tag="new")
        world.client.changed = True
        world.turn(b"y").turn()
        self.assertFalse(world.answers())
        world.settle(1).key("y")
        self.assertEqual(world.answers()[0][2], "pnew")

    def test_nothing_was_typed(self):
        world = self.world(self.requests(), 100, 30).key("/", "tab")
        self.assertFalse(world.desk.find)
        self.assertFalse(world.desk.filtering())


class ShortAllowance(Case):
    """Five hours can be used up while the week has plenty."""

    def quota(self, short, week=72, due=7200, size=(160, 44), **more):
        world = self.world(quiet(), *size)
        row = next(r for r in world.desk.manager.rows if r["active"] and r["provider"] == "codex")
        row["usage"] = dict(remainingPercent=week, resetsAt=time.time()+4*86400, fiveHourRemainingPercent=short,
                            fiveHourResetsAt=time.time()+due) | more
        world.desk.dirty = True
        return world.turn()

    def test_it_is_shown_beside_the_week(self):
        for size in SIZES:
            world = self.quota(0, size=size)
            text = world.text()
            self.assertIn("72%", text, size)
            self.assertRegex(text, r"5 ?(小时|h) *(\d\d:\d\d 恢复)? *0%", size)
            if size[0] >= 160:
                self.assertIn(time.strftime("%H:%M", time.localtime(time.time()+7200)), text, size)
                self.assertIn("恢复", text, size)

    def test_only_when_it_is_what_stops_the_work(self):
        for short, week, due, seen in ((14, 72, 7200, True), (15, 72, 7200, False), (84, 72, 7200, False),
                                       (10, 3, 7200, False), (0, 0, 7200, False), (0, 72, -60, False), (None, 72, 7200, False)):
            for size in ((160, 44), (80, 24)):
                text = self.quota(short, week, due, size).text()
                self.assertEqual("5 小时" in text or "5h" in text, seen, (short, week, due, size))

    def test_it_is_warned_of_in_the_low_colour(self):
        import paint
        for size in ((80, 24), (160, 44)):
            page = self.quota(3, size=size).desk.last
            y, row = next((y, row) for y, row in enumerate(page.text()) if "3%" in row and "5" in row)
            x = next(x for x in range(page.w) if "".join(c[0] for c in page.cells[y][x:x+2]) == "3%")
            self.assertEqual(page.cells[y][x][1], paint.BAD, size)

    def test_a_group_of_antigravity(self):
        world = self.world(quiet())
        usage = world.desk.manager.current("antigravity")["usage"]
        usage.update(fiveHourRemainingPercent=2, fiveHourResetsAt=time.time()+600)
        world.desk.dirty = True
        self.assertIn("5 小时", world.turn().text())


class Rest(Case):
    def test_a_late_bell_does_not_keep_the_home_awake(self):
        """A result can be taken between its arrival and its bell. The bell then rings with nothing to take, and as
        long as nobody hears it the loop never sleeps."""
        world = self.world(quiet(), 100, 30)
        hand = Hands()
        self.addCleanup(hand.close)
        world.desk.usage_hands = dict(codex=hand)
        os.write(hand.writer, b".")
        self.assertTrue(select.select([hand], [], [], 0)[0])
        world.turn()
        self.assertFalse(select.select([hand], [], [], 0)[0])


class OpenPhone(Case):
    def test_open_never_changes_a_setting(self):
        """In every window and from every row, by the word itself and by its key."""
        self.addCleanup(fakes.fresh)
        for size in ((58, 25), (80, 24), (116, 30), (160, 44), (220, 60)):
            fakes.fresh()
            world = self.world(quiet(), *size).key(",")
            keys = [key for key, *_ in world.desk.subpage.rows() if key]
            with patch.object(look, "put") as put:
                for here in keys:
                    world.desk.subpage.at = here
                    world.desk.dirty = True
                    world.turn()
                    if not world.desk.last.offers("row:phone"):
                        continue
                    world.click("i")
                    self.assertEqual(world.desk.view, "phone", (size, here))
                    world.key("esc", ",")
                put.assert_not_called()


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[1:]])
