"""Long plans, as they arrive from the bridge. The terminal is the one in fakes."""
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import BYTES, busy, later, session
import run_home as home
import run_prompts
import prompts


SIZES = (80, 24), (100, 30), (60, 20)
TEXT = run_prompts.PlanFiles.markdown


def plan(agent="claude"):
    if agent == "claude":
        screen = run_prompts.captured(run_prompts.PlanFiles.fixtures/"top.json")
        parsed = prompts.recognize(agent, screen).complete(TEXT)
    else:
        picker = prompts.parse(agent, (run_prompts.SCREENS | run_prompts.LAB)[agent, "plan"])
        parsed = prompts.codex_plan(picker, ("turn", TEXT), True)
    return dict(parsed.prompt, id="proposal")


class Plans(home.Case):
    def starting(self, size, agent="claude", **changes):
        rows = [session("p", agent, "调色", "app", "needs_you", 8, prompt=plan(agent) | changes)]
        return self.world(rows+busy()[2:], *size)

    def blocked(self, world):
        page = world.desk.last
        self.assertFalse(page.consent or page.ask)
        self.assertFalse(any(a in ("yes", "no", "write", "send_write", "widen") or a.startswith("pick:")
                             for *_, a in page.hits))
        world.key("y", "n", "e", "w")
        self.assertFalse(world.answers() or world.desk.writing)

    def read(self, world, click=False):
        rows = {}
        for _ in range(30):
            page = world.desk.last
            self.whole(world)
            # Use the range on the screen and the title column, independent of the reader's position.
            start, stop, total = map(int, re.search(r"计划  (\d+)–(\d+) / (\d+) 行", world.screen.text()).groups())
            header = next(y for y, line in enumerate(world.screen.cells) if "调色" in "".join(c[0] for c in line))
            left = next(x for x, cell in enumerate(world.screen.cells[header]) if cell[0] == "调")
            for i in range(start, stop+1):
                cells = world.screen.cells[header+1+i-start]
                line = "".join(c[0] for c in cells[left:]).rstrip()
                self.assertEqual(rows.setdefault(i, line), line)
            if page.consent:
                self.assertEqual(sorted(rows), list(range(1, total+1)))
                displayed = home.joined("\n".join(rows.values()))
                self.assertIn(world.sessions[0]["prompt"]["detail"].rstrip(), displayed)
                return
            self.blocked(world)
            if click:
                world.click("pagedown")
            else:
                world.key("pagedown")
        self.fail("never reached the decision")

    def test_decide_the_plan_that_was_read(self):
        for size in SIZES:
            for action in ("approve", "feedback", "refuse"):
                with self.subTest(size=size, action=action):
                    world = self.starting(size, "codex" if action == "refuse" else "claude")
                    original = dict(world.sessions[0]["prompt"])
                    self.assertEqual(original["detail"], TEXT)
                    self.blocked(world)
                    self.assertIn("L 看计划", world.text())
                    if action == "feedback":
                        world.click("plan")
                    else:
                        world.key("l")
                    self.assertIn("PgUp", world.text())
                    self.assertIn("PgDn", world.text())
                    self.read(world, click=action == "feedback")
                    with patch.object(world.client, "answer", wraps=world.client.answer) as send:
                        if action == "feedback":
                            self.assertFalse(world.desk.last.offers("no"))
                            world.click("write").paste("调整顺序").click("send_write")
                            expected = dict(text="调整顺序")
                        elif action == "refuse":
                            world.click("no")
                            expected = dict(option="3")
                        else:
                            world.key("y")
                            expected = dict(option="2")
                        send.assert_called_once_with("term_p", original, **expected)
                        world.key("y", "n")
                        self.assertEqual(len(world.answers()), 1)

    def test_stay_on_page_two_until_this_plan_changes(self):
        for size in SIZES:
            for change in (dict(id="new"), dict(fp="revised"), dict(detail=TEXT+"\n新的一步")):
                with self.subTest(size=size, field=next(iter(change))):
                    world = self.starting(size).key("v").click("plan").key(" ")
                    page = world.desk.last
                    self.assertGreater(page.plan_part.top, 0)
                    world.sessions[1].update(state="needs_you", prompt=home.approve("make"))
                    world.news().settle(1)
                    self.assertEqual(world.desk.last.plan_part.top, page.plan_part.top)
                    self.assertEqual(world.desk.picked, "w1:p")
                    world.news(prompt=world.sessions[0]["prompt"] | change)
                    self.assertIn("从头", world.text())
                    self.assertEqual(world.desk.last.plan_part.top, 0)
                    self.blocked(world)
                    self.read(world)
                    self.assertEqual(world.key("y").answers()[0][2], change.get("id", "proposal"))

    def test_new_width_and_height_start_at_the_beginning(self):
        for size in SIZES[1:]+((80, 30),):
            world = self.starting(SIZES[0]).key("l", "pagedown")
            self.assertNotIn(TEXT.splitlines()[0], world.text())
            self.assertIn(TEXT.splitlines()[0], world.click("pageup").text())
            world.key("pagedown").resize(*size)
            self.assertIn("从头", world.text())
            self.assertEqual(world.desk.last.plan_part.top, 0)
            self.blocked(world)
            self.read(world)
            world.resize(*SIZES[0])
            self.blocked(world)

    def test_answered_on_the_phone(self):
        for size in SIZES:
            world = self.starting(size).key("l", "pagedown")
            del world.sessions[0]["prompt"]
            world.news(state="working")
            self.assertIn("已结束", world.text())
            self.assertNotIn(TEXT.splitlines()[0], world.text())
            self.blocked(world)
            world.click("esc")
            self.assertFalse(world.calls or world.answers())

    def test_a_short_or_incomplete_plan_stays_as_it_was(self):
        for size in SIZES:
            world = self.starting(size, detail="先看配色，再试用。")
            self.assertNotIn("L 看计划", world.text())
            self.assertEqual(world.key("l", "y").answers()[0][3], "2")
            for changes in (dict(more=True), dict(detail=""), dict(detail=TEXT+"\t")):
                world = self.starting(size, **changes)
                self.assertFalse(world.desk.last.offers("plan"))
                world.key("l", "y", "n", "e")
                self.assertFalse(world.answers() or world.desk.writing)
                self.assertEqual(world.key("enter").calls, [("focus", "w1:p")])

    def test_only_pages_that_reach_the_terminal_count(self):
        world = self.starting(SIZES[0]).key("l")
        world.pipe.stuck = True
        world.turn(BYTES["pagedown"]*20)
        self.assertTrue(world.desk.landing)
        world.key("pagedown", "pagedown", "y")
        self.assertFalse(world.answers())
        world.pipe.stuck = False
        world.turn()
        part = world.desk.last.plan_part
        self.assertLess(part.top, part.stop-part.top)
        world.turn(b"\x1b[O").key(*["pagedown"]*10).turn(b"\x1b[I")
        self.assertEqual(world.desk.last.plan_part.top, part.top)
        self.blocked(world)
        world.key("pageup")
        self.read(world)

    def test_queued_keys_cannot_skip_a_page_that_just_drained(self):
        world = self.starting(SIZES[0]).key("l")
        reader = world.desk.subpage
        first = world.desk.last.plan_part
        world.pipe.stuck = True
        world.turn(BYTES["pagedown"])
        second = world.desk.last.plan_part
        self.assertGreater(second.top, first.top)
        self.assertEqual(reader.covered, first.stop)
        world.pipe.stuck = False
        for _ in range(4):
            world.turn(BYTES["pagedown"], more=True)
            self.assertIsNone(world.desk.view_now())
            self.assertEqual(reader.covered, first.stop)
            self.assertEqual(world.desk.last.plan_part, second)
        world.turn()
        self.whole(world)
        self.assertEqual(reader.covered, second.stop)
        self.assertEqual(world.desk.last.plan_part, second)
        self.blocked(world)
        world.key("pageup")
        self.read(world)
        self.assertEqual(world.key("y").answers()[0][3], "2")

    def test_fast_page_turns_do_not_add_a_timer_to_the_decision(self):
        for action in ("y", "n", "e"):
            with self.subTest(action=action):
                world = self.starting(SIZES[0], "codex" if action == "n" else "claude").key("l")
                for _ in range(10):
                    part = world.desk.last.plan_part
                    if part.top == part.last:
                        break
                    later(.04)
                    world.turn(BYTES["pagedown"])
                    self.assertGreater(world.desk.last.plan_part.top, part.top)
                self.assertTrue(world.desk.subpage.reviewed())
                if action == "e":
                    world.key("e", wait=.04).paste("换个顺序")
                    world.key("enter", wait=.36)
                    self.assertEqual(world.answers()[0][3], "换个顺序")
                else:
                    world.key(action, wait=.36)
                    self.assertEqual(world.answers()[0][3], "2" if action == "y" else "3")

    def test_a_new_plan_cannot_take_a_draft_or_a_decision(self):
        world = self.starting(SIZES[0]).key("l")
        self.read(world)
        world.key("e").paste("先改第二步")
        world.news(prompt=dict(plan(), id="another")).key("i", "enter")
        self.assertIn("先改第二步", world.text())
        self.assertFalse(world.answers())
        world.key("esc")
        self.read(world)
        world.key("e")
        self.assertEqual(world.desk.write_draft, "")
        world.key("esc")
        world.sessions[0]["prompt"] = dict(plan(), fp="different")
        world.client.changed = True
        world.turn(b"y")
        self.assertFalse(world.answers())

    def test_a_new_request_that_looks_the_same(self):
        world = self.starting(SIZES[0]).key("l")
        self.read(world)
        world.news(prompt=dict(plan(), id="other"))
        self.assertIn("从头", world.text())
        world.key("pagedown", "pagedown", "pagedown")
        self.assertTrue(world.desk.last.consent)
        world.news(prompt=home.approve("make"))
        self.assertIn("更换", world.text())
        self.blocked(world)

    def test_a_draft_after_a_resize(self):
        world = self.starting(SIZES[0]).key("l")
        self.read(world)
        world.key("e").paste("先换颜色").resize(*SIZES[2]).key("enter")
        self.assertFalse(world.answers())
        self.assertEqual(world.text().count("Esc"), 1)
        for _ in range(10):
            self.whole(world)
            self.assertIn("先换颜色", world.text())
            if world.desk.last.offers("send_write"):
                break
            world.click("pagedown")
        self.assertEqual(world.key("enter").answers()[0][3], "先换颜色")

    def test_reopen_after_resizing_to_a_compact_mac_window(self):
        for size in ((116, 19), (58, 25)):
            with self.subTest(size=size):
                world = self.starting(SIZES[0]).key("l", "pagedown").resize(*size).key("esc")
                self.assertIn("L 看计划", world.text())
                world.click("plan")
                self.read(world)
                self.assertEqual(world.key("y").answers()[0][3], "2")

    def test_the_end_of_a_draft_stays_visible_at_narrow_widths(self):
        world = self.starting(SIZES[0]).key("l")
        self.read(world)
        world.key("e").paste("先换颜色")
        for size in ((33, 18), (30, 7), (58, 25)):
            world.resize(*size)
            self.whole(world)
            self.assertIn("颜色", world.text())
            self.assertFalse(world.key("enter").answers())

    def test_wider_permission_still_takes_two_presses(self):
        world = self.starting(SIZES[2]).key("l")
        self.read(world)
        world.key("right", "y")
        self.assertTrue(world.desk.last.offers("widen"))
        world.click("pageup")
        self.blocked(world)
        world.click("pagedown").key("w")
        self.assertFalse(world.answers())
        world.key("y", "w")
        self.assertEqual(world.answers()[0][3], "1")
        self.assertIn("正在送达", world.text())
        world.finish()
        self.assertIn("已送达", world.text())

    def test_a_last_page_still_in_the_pipe(self):
        world = self.starting(SIZES[0]).key("l", "pagedown", "pagedown")
        world.pipe.stuck = True
        world.key("pagedown", "y", "n", "e")
        self.assertTrue(world.desk.landing)
        self.assertFalse(world.answers() or world.desk.writing)
        world.news(prompt=dict(plan(), fp="revised"))
        world.pipe.stuck = False
        world.turn(b"y")
        self.assertIn("从头", world.text())
        self.blocked(world)
        self.read(world)

    def test_a_revision_cut_by_the_bridge(self):
        world = self.starting(SIZES[0]).key("l", "pagedown")
        world.news(prompt=dict(plan(), more=True)).key("pagedown", " ")
        self.assertIn("到会话里", world.text())
        self.blocked(world)
        world.news(prompt=plan())
        self.assertIn("从头", world.text())
        self.read(world)


if __name__ == "__main__":
    unittest.main()
