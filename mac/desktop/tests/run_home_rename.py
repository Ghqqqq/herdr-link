"""The name that was typed belongs to the conversation at the start of the edit."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import approve, session
from bridge_client import Ticket
import run_home as home


class Rename(home.Case):
    def opening(self, agent="claude", features=("history.recall",)):
        row = session("a", agent, "计划", "app", "idle" if agent != "shell" else "shell")
        world = self.world([row], 80, 24)
        world.client.features = features
        world.client.rename = Mock(return_value=Ticket())
        return world

    def test_pane_and_card_learn_about_a_change_at_different_times(self):
        for agent in ("claude", "codex", "agy"):
            with self.subTest(agent=agent):
                world = self.opening(agent)
                shown = world.client.sessions[0]
                world.native = [world.sessions[0].copy()]
                world.key("r").paste("配色")
                world.news(key="next", title="下一个").settle(.5)
                self.assertNotEqual(world.desk.rename_target()["card"].get("key"), shown["key"])
                world.key("enter")
                world.client.rename.assert_called_once_with("term_a", "配色", agent=agent, key=shown["key"])

    def test_only_a_pane_label_without_both_the_ability_and_a_verified_conversation(self):
        for shape in ("older", "no key", "shell"):
            with self.subTest(shape=shape):
                world = self.opening("shell" if shape == "shell" else "claude")
                if shape == "older":
                    world.client.features = ("history",)
                if shape == "no key":
                    world.native = [world.sessions[0].copy()]
                    world.news(key=None).settle(.5)
                world.key("r").paste("配色")
                if shape == "no key":
                    world.news(key=world.native[0]["key"])
                world.key("enter")
                world.client.rename.assert_called_once_with("term_a", "配色")

    def test_wait_for_the_bridge_without_losing_the_recipient(self):
        for start_offline in (False, True):
            with self.subTest(start_offline=start_offline):
                world = self.opening()
                key = world.client.sessions[0]["key"]
                if not start_offline:
                    world.key("r")
                world.client.online, world.client.features = False, ()
                world.news()
                if start_offline:
                    world.key("r")
                world.paste("配色").key("enter")
                self.assertFalse(world.calls)
                self.assertIn("连上", world.text())
                world.settle(14).key("enter")
                self.assertEqual(world.desk.draft, "配色")
                self.assertFalse(world.calls)
                world.client.online, world.client.features = True, ("history.recall",)
                world.news().settle(.5)
                world.client.rename.assert_not_called()
                world.key("enter")
                world.client.rename.assert_called_once_with("term_a", "配色", agent="claude", key=key)

    def test_a_bound_edit_cannot_fall_back_to_an_older_bridge(self):
        for cached in (False, True):
            with self.subTest(cached=cached):
                world = self.opening().news()
                if cached:
                    world.client.online, world.client.features = False, ()
                    world.news()
                world.key("r").paste("配色")
                world.client.online, world.client.features = True, ("history",)
                world.news().key("enter")
                world.client.rename.assert_not_called()
                self.assertEqual(world.desk.draft, "配色")

    def test_lost_before_the_worker_could_receive_it(self):
        world = self.opening().key("r").paste("配色").key("enter")
        world.client.rename.return_value._unsent()
        world.client.online, world.client.features = False, ()
        world.news().settle()
        self.assertEqual(world.desk.draft, "配色")
        self.assertIn("未发送", world.text())
        world.key("enter")
        self.assertFalse(world.calls)
        world.client.rename.assert_called_once()

    def test_unknown_never_means_rejected_or_retried(self):
        for code in ("", "changed"):
            with self.subTest(code=code):
                world = self.opening().key("r").paste("配色").key("enter")
                ticket = world.client.rename.return_value
                ticket.code = code
                ticket._unknown()
                world.settle()
                self.assertIn("还不确定改成没有，先看一眼列表里的名称", world.text())
                self.assertNotIn("名称没有改成", world.text())
                self.assertFalse(world.desk.renaming)
                self.assertNotIn("配色", world.text())
                world.news().settle(20)
                world.client.rename.assert_called_once()

    def test_backspace_on_a_long_label_edits_only_its_end(self):
        world = self.opening()
        name = "甲"*53+"乙丙"

        def labelled(snapshot=world.snapshot):
            data = snapshot()
            data["panes"][1]["label"] = name
            return data

        world.snapshot = labelled
        world.settle(.5).key("r", "back", "enter")
        self.assertEqual(world.client.rename.call_args.args[1], name[:-1])

    def test_sixty_four_characters_and_no_partial_additions(self):
        world = self.opening().key("r", "甲").paste("乙"*64)
        self.assertEqual(world.desk.draft, "甲")
        self.assertIn("最多 64 个字", world.text())
        name = "甲"+"乙"*62+"尾"
        world.paste(name[1:]).settle(5).key("丙")
        self.assertEqual(world.desk.draft, name)
        self.assertIn("最多 64 个字", world.text())
        world.key("enter")
        self.assertEqual(world.client.rename.call_args.args[1], name)

    def test_a_longer_pane_label_can_be_shortened(self):
        world = self.opening()
        world.desk.row(world.desk.picked)["label"] = "甲"*66
        world.key("r", "back", "enter")
        world.client.rename.assert_not_called()
        self.assertIn("最多 64 个字", world.text())
        world.key("back", "enter")
        self.assertEqual(world.client.rename.call_args.args[1], "甲"*64)

    def test_joined_emoji_count_as_the_bridge_counts_them(self):
        name = "甲"*61+"👩‍💻"
        for paste in (True, False):
            with self.subTest(paste=paste):
                world = self.opening().key("r")
                if paste:
                    world.paste(name)
                else:
                    world.key(name)
                self.assertEqual(world.desk.draft, name)
                world.key("乙", "enter")
                self.assertEqual(world.client.rename.call_args.args[1], name)

    def test_the_cursor_follows_the_end_in_each_layout(self):
        for where in ("list", "board", "question", "compact"):
            with self.subTest(where=where):
                world = self.opening()
                if where == "question":
                    world.news(state="needs_you", prompt=approve("make")).settle(.5)
                if where == "board":
                    world.key("v")
                if where == "compact":
                    world.resize(40, 20)
                world.key("r").paste("甲"*45+"最后").key("字")
                self.assertIn("最后字", world.text())
                if where != "compact":
                    x, y = world.desk.last.cursor
                    self.assertEqual(world.desk.last.cells[y][x-2][0], "字")
                self.whole(world)

    def test_a_refusal_keeps_the_name_in_the_editor(self):
        world = self.opening().key("r").paste("配色方案").key("enter")
        ticket = world.client.rename.return_value
        ticket.state, ticket.code, ticket.message = "rejected", "changed", "会话已变化。"
        world.settle()
        self.assertIn("名称没有改成", world.text())
        self.assertIn("会话已变化", world.text())
        self.assertIn("配色方案", world.text())
        self.assertEqual(world.desk.draft, "配色方案")
        world.key("甲")
        self.assertEqual(world.desk.draft, "配色方案甲")
        world.client.rename.assert_called_once()

    def test_a_pending_name_never_labels_a_replacement_or_takes_over_an_edit(self):
        world = self.opening().key("r").paste("旧名称").key("enter")
        self.assertIn("旧名称", world.text())
        world.news(key="next", title="新任务").settle(.5)
        self.assertIn("新任务", world.text())
        self.assertNotIn("旧名称", world.text())
        world.key("r").paste("新名称")
        ticket = world.client.rename.return_value
        ticket.state, ticket.code = "rejected", "changed"
        world.settle()
        self.assertEqual(world.desk.draft, "新名称")
        self.assertIn("新名称", world.text())
        world.client.rename.assert_called_once()

    def test_the_refusal_after_replacement_shows_the_draft_only_for_the_original(self):
        world = self.opening().resize(60, 20).key("r").paste("旧名称").key("enter")
        original = world.sessions[0].copy()
        world.news(key="next", title="新任务").settle(.5)
        ticket = world.client.rename.return_value
        ticket.state, ticket.code = "rejected", "changed"
        ticket.message = "终端里的助手或会话已经变了，没有保存对话名称。"
        world.settle()
        self.assertIn("名称没有改成", world.text())
        self.assertIn("旧名称", world.text())
        self.assertIn("新任务", world.text())
        self.assertEqual(world.key("r").desk.draft, "")
        world.key("esc").news(**original).settle(.5)
        self.assertEqual(world.key("r").desk.draft, "旧名称")
        world.client.rename.assert_called_once()


if __name__ == "__main__":
    unittest.main()
