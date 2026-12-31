"""The home beside another tab. Only recorded questions and invented sessions."""
from pathlib import Path
import runpy
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes
from fake_phone_link import FakeLink
from fakes import busy, choose, quiet, session
import layout
import look
import run_home as home
import runtime


class Board(home.Case):
    def test_every_question_that_fits_the_list(self):
        prompts = home.real_prompts()
        for size in home.SIZES+home.ODD:
            d = self.world(busy(), *size).desk
            self.assertEqual(len(d.rows), 10)
            row = d.row(d.picked)
            offered = {}
            for mode in ("home", "board"):
                d.mode, d.duo = mode, "board" if mode == "board" else "auto"
                offered[mode] = set()
                for key, prompt in prompts.items():
                    row["prompt"] = prompt
                    page = layout.layout(d, *size)
                    if page.consent or page.offers("write"):
                        self.assertTrue(layout.intact(page), (size, mode, key))
                        self.assertEqual(page.ask["prompt"], prompt)
                        words = "\n".join("".join(" " if i < 7 and cell[0] in ("▄", "▀") else cell[0]
                                                 for i, cell in enumerate(line)) for line in page.proof[-1])
                        self.assertEqual(home.lost(prompt, words), [], (size, mode, key))
                        offered[mode].add(key)
                    else:
                        self.assertFalse(page.offers("yes") or page.offers("no"), (size, mode, key))
            with self.subTest(size=size):
                self.assertFalse(offered["home"]-offered["board"], size)

    def test_a_decision_above_the_columns(self):
        for size in ((60, 20), (80, 24)):
            world = self.world(busy(), *size).key("v")
            self.assertTrue(world.desk.last.columns)
            self.assertEqual(home.lost(world.sessions[1]["prompt"], home.card(world)), [])
            self.whole(world, size)
            self.assertEqual(world.click("yes").answers()[0][1:4], ("term_seg", "pseg", "1"))
            world = self.world(busy(), *size).key("v", "down")
            self.assertEqual(world.key("n").answers()[0][1:4], ("term_rel", "prel", "4"))
            rows = busy()
            rows[1]["prompt"]["more"] = True
            world = self.world(rows, *size).key("v", "y", "n", "e")
            self.assertFalse(world.answers() or world.desk.writing or world.desk.last.consent)

    def test_the_wide_question_leaves_room_for_connection_news(self):
        world = self.world(busy(), 60, 20).key("v")
        world.client.online, world.client.sessions, world.client.changed = False, [], True
        self.assertIn("正在重新连接", world.turn().text())
        self.assertFalse(world.key("y", "n").answers())

    def test_the_end_of_a_draft_survives_resize_and_interruption(self):
        prompt = choose("补充？", [], "write")
        world = self.world([session("a", "codex", "页面", "app", "needs_you", prompt=prompt)]).key("v", "e")
        world.paste("草稿"*20+"甲乙")
        for size in ((80, 24), (60, 20), (61, 45), (30, 7), (58, 25)):
            with self.subTest(size=size):
                self.assertIn("甲乙", world.resize(*size).text())
                self.whole(world, size)
        del world.sessions[0]["prompt"]
        world.news(state="working").resize(30, 7).key("enter", "I")
        self.assertIn("甲乙", world.text())
        self.assertIn("Esc", world.text())
        self.assertEqual(world.desk.write_draft, "草稿"*20+"甲乙")
        self.assertFalse(world.answers())

    def test_finishing_a_search_then_answering(self):
        for size in ((60, 20), (80, 24)):
            for how in ("key", "click"):
                world = self.world(busy(), *size).key("v", "/").paste("分词")
                self.assertFalse(world.desk.last.consent)
                if how == "key":
                    world.key("tab")
                else:
                    world.click("found")
                self.assertEqual(world.desk.query, "分词")
                self.assertEqual(world.key("y").answers()[0][1:4], ("term_seg", "pseg", "1"))

    def test_search_in_the_smallest_window(self):
        for size in ((30, 7), (45, 19), (58, 25), (60, 20)):
            world = self.world(busy(), *size).key("/").paste(" "*30+"分词")
            self.assertIn("分词", next(line for line in world.text().splitlines() if "Tab" in line))
            self.assertIn("Tab", world.text())
            world.click("found")
            self.assertFalse(world.desk.find)
            self.assertEqual(world.desk.picked, "w1:seg")


class Question(home.Case):
    def test_the_detail_already_says_the_title(self):
        import run_prompts
        from prompts import parse
        for agent in ("claude", "agy"):
            for name in ("long-1", "long-2"):
                with self.subTest(agent=agent, name=name):
                    prompt = dict(parse(agent, run_prompts.AskScreens.view(agent, name)).prompt, id="ask")
                    rows = [session("ask", agent, "迁移", "app", "needs_you", prompt=prompt)]
                    world = self.world(rows, 120, 24)
                    self.assertEqual(home.joined(home.card(world)).count(prompt["title"]), 1)
                    self.assertEqual(home.lost(prompt, home.card(world)), [])
                    self.assertTrue(world.desk.last.consent)
                    self.assertEqual(len(world.key("y").answers()), 1)

    def test_a_different_description_is_still_needed(self):
        for detail in ("发布", "先发布吗？", "发布吗!"):
            prompt = choose("发布吗？", [("好", "")], detail=detail)
            world = self.one(80, 24, prompt=prompt)
            self.assertEqual(home.lost(prompt, home.card(world)), [])
            self.assertEqual(world.desk.last.need["title", 0], prompt["title"])
            self.assertEqual(world.desk.last.need["detail", 0], detail)


class Routes(home.Case):
    def page(self, primary, secondary, name="内置设备"):
        app = dict(id="second-node", name=name, online=secondary)
        link = FakeLink("hint" if primary else "away", phoneOnline=primary or secondary, second=app)
        return self.world(quiet(), 80, 24, link=link, phone={}).key("i")

    def test_each_connection_alone(self):
        for primary in (False, True):
            with self.subTest(primary=primary):
                world = self.page(primary, not primary).click("way:2")
                self.assertIn("Tailscale "+("在线" if primary else "现在不在线"), world.text())
                self.assertIn("内置连接"+("现在不在线" if primary else "在线"), world.text())
                self.assertEqual("Termius 需要" in world.text(), not primary)
                self.whole(world)
                if not primary:
                    self.assertIn("授权不变", home.bare(world.key("b").text()))

    def test_removing_the_displayed_connection(self):
        for name in ("内置设备", ""):
            with self.subTest(name=name):
                world = self.page(True, False, name).key("b")
                self.assertIn(name or "未找到", world.text())
                self.assertIn("second-node", world.text())
                self.assertNotIn(world.link.state["phones"][0]["ip"], world.text())
                self.assertEqual(world.settle(1).click("confirm").link.calls, [("second.remove", "second-node")])

    def test_the_connection_changed_while_reading(self):
        for change in (None, dict(id="new", name="后来", online=True), dict(id="second-node", name="后来", online=True)):
            with self.subTest(change=change):
                world = self.page(True, True).key("b").settle(1)
                world.link.show("hint", second=change)
                self.assertFalse(world.turn(b"y").link.calls)
                if not change or change["id"] != "second-node":
                    self.assertFalse(world.settle(1).key("y").link.calls)


class SmallWindows(home.Case):
    def test_time_of_the_short_reset(self):
        world = self.world(quiet())
        usage = world.desk.manager.current()["usage"]
        due = time.time()+7200
        usage.update(remainingPercent=72, fiveHourRemainingPercent=0, fiveHourResetsAt=due)
        for size in ((60, 20), (80, 24), (100, 30), (58, 25), (116, 19)):
            with self.subTest(size=size):
                text = world.resize(*size).text()
                self.assertIn("72%", text)
                self.assertRegex(text, r"5 ?(小时|h) *0%")
                self.assertIn(time.strftime("%H:%M", time.localtime(due)), text)
                self.whole(world, size)

    def test_wallpaper_during_discovery(self):
        fakes.fresh()
        self.addCleanup(fakes.fresh)
        world = self.world(quiet())
        asking, release = threading.Event(), threading.Event()
        def discover():
            asking.set()
            release.wait(5)
        with patch.dict(look.MODELS, agy=[], codex=None), patch.object(look, "ask_agy", discover):
            world.key(",")
            try:
                self.assertTrue(asking.wait(2))
                world.key("right")
                self.assertTrue(world.desk.subpage.asking.is_alive())
                self.assertEqual(look.read()["wallpaper"], "dusk")
            finally:
                release.set()
                world.desk.subpage.asking.join()

    def test_the_return_key_does_not_load_the_interface(self):
        program = home.desk_module.__file__
        with patch.object(sys, "argv", [program, "home"]), patch.object(sys, "path", sys.path[:]), \
                patch.object(runtime, "open_home") as focus, patch("builtins.__import__", wraps=__import__) as imports:
            try:
                runpy.run_path(program, run_name="__main__")
            except SystemExit as stop:
                self.assertIn(stop.code, (None, 0))
            focus.assert_called_once_with()
            self.assertNotIn("layout", [call.args[0] for call in imports.call_args_list])


if __name__ == "__main__":
    unittest.main()
