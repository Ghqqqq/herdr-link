"""The deciding keys shown beside a single question on Home."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import approve, choose, session
import run_home as home


class Keys(home.Case):
    def test_a_written_refusal(self):
        for agent, w in (("claude", 80), ("agy", 60), ("agy", 36)):
            with self.subTest(agent=agent, w=w):
                prompt = approve("make", always="") | dict(freeText=True, assurance="bound")
                row = session("a", agent, "测试", "app", "needs_you", prompt=prompt)
                world = self.world([row], w, 24)
                with self.subTest("key"):
                    self.assertIn("E 拒绝并说明原因", world.text())
                world.click("write").paste("请先检查")
                with self.subTest("editor"):
                    self.assertIn("↵ 拒绝并说明原因", world.text())
                    self.assertIn("请先检查", world.text())
                    self.assertNotIn("回答", home.card(world))
                    self.whole(world)
                with patch.object(world.client, "answer", wraps=world.client.answer) as answer:
                    world.key("enter")
                    answer.assert_called_once_with("term_a", prompt, text="请先检查")
                self.assertNotIn("已拒绝", world.text())
                self.assertIn("已拒绝，原因已送达", world.finish().text())

    def follow_up(self, w=80):
        prompt = choose("还需要什么？", [], optional=True, step="2/2")
        prompt.update(assurance="bound", options=[dict(id="skip", label="跳过", role="reject")])
        return self.world([session("a", "codex", "测试", "app", "needs_you", prompt=prompt)], w, 24)

    def test_cancel_as_the_only_option(self):
        for click in (True, False):
            with self.subTest(click=click):
                world = self.follow_up()
                self.assertIn("N 取消", world.text())
                self.assertFalse(world.key("y").answers())
                if click:
                    world.click("no")
                else:
                    world.key("n")
                self.assertEqual([a[3] for a in world.answers()], ["skip"])
                self.assertEqual(len(world.key("n").answers()), 1)

    def test_cancel_needs_the_same_visible_offer(self):
        world = self.follow_up()
        world.turn(b"nn")
        self.assertFalse(world.answers())
        world.resize(40, 20)
        self.assertFalse(world.desk.last.offers("no"))
        self.assertFalse(world.key("n").answers())
        self.assertIn("E 填写", world.text())
        self.assertEqual(world.key("e", "答", "enter").answers()[0][3], "答")


if __name__ == "__main__":
    unittest.main()
