"""Answers that the bridge holds only until the last question of a form."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import choose, session
from run_home import Case


def question(at, batch="first", choices=(), total=2):
    prompt = choose(f"第 {at} 题？", choices, tag=batch+str(at), step=f"{at}/{total}")
    return prompt | dict(assurance="bound", batch=batch, fp="question"+str(at))


class Forms(Case):
    def form(self, prompt):
        return self.world([session("form", "codex", "填写表格", "app", "needs_you", prompt=prompt)], 100, 30)

    def test_previous_answers_wait_for_the_whole_form(self):
        world = self.form(question(1, total=3)).key("e", "甲", "enter").finish()
        self.assertIn("已写，等整张表一起发", world.text())
        self.assertNotIn("已送达", world.text())
        world.settle(2)
        self.assertIn("已写，等整张表一起发", world.text())
        world.news(prompt=question(2, total=3)).settle(2)
        self.assertIn("已写，等整张表一起发", world.text())
        self.assertIn("甲", world.text())
        world.key("e", "乙", "enter").finish().news(prompt=question(3, total=3)).settle(2)
        self.assertIn("甲", world.text())
        self.assertIn("乙", world.text())
        world.key("e", "丙", "enter").finish("rejected").settle(2)
        self.assertIn("甲", world.text())
        self.assertIn("乙", world.text())
        self.assertIn("丙", world.text())
        world.key("enter").finish()
        self.assertNotIn("等整张表", world.text())
        self.assertIn("已送达", world.text())
        world.news(prompt=question(1, "new", total=3)).settle(4).key("e")
        self.assertTrue(world.desk.writing)
        self.assertEqual(world.desk.write_draft, "")

    def test_restart_offers_the_same_answer_without_sending(self):
        world = self.form(question(1)).key("e").paste("保留原话").key("enter").finish()
        world.news(prompt=question(2)).settle(2).key("e", "乙", "esc")
        world.client.online = False
        world.news().settle(13)
        world.client.online = True
        world.news(prompt=question(1, "restart")).settle(4)
        self.assertIn("保留原话", world.text())
        world.key("e")
        self.assertEqual(world.desk.write_draft, "保留原话")
        self.assertEqual(len(world.answers()), 1)
        world.key("enter").finish().news(prompt=question(2, "restart")).settle(2).key("e")
        self.assertEqual(world.desk.write_draft, "乙")
        self.assertEqual([a[2:4] for a in world.answers()], [("pfirst1", "保留原话"), ("prestart1", "保留原话")])

    def test_a_different_question_or_conversation_gets_nothing(self):
        for changed in (dict(prompt=question(1, "next") | dict(fp="other")),
                        dict(prompt=question(1, "next"), key="another")):
            world = self.form(question(1)).key("e", "甲", "enter").finish()
            world.news(**changed).settle(4).key("e")
            self.assertTrue(world.desk.writing)
            self.assertNotIn("甲", world.text())
            self.assertEqual(world.desk.write_draft, "")
            self.assertEqual(len(world.answers()), 1)

    def test_a_rejected_choice_does_not_discard_the_written_alternative(self):
        choices = [("照旧", "")]
        world = self.form(question(1, choices=choices)).key("e", "甲", "esc", "y").finish("rejected")
        world.news(prompt=question(1, "again", choices)).settle(4).key("e")
        self.assertEqual(world.desk.write_draft, "甲")
        self.assertEqual(len(world.answers()), 1)

    def test_choices_and_ending_the_form_early(self):
        choices = [("朝东", ""), ("朝西", "")]
        world = self.form(question(1, choices=choices, total=3)).key("right", "y").finish()
        second = question(2, total=3)
        second["options"].append(dict(id="decline", label="拒绝并继续", role="neutral", endsBatch=True))
        second["options"].append(dict(id="cancel", label="取消请求", role="reject", endsBatch=True))
        world.news(prompt=second).settle(2)
        self.assertIn("朝西", world.text())
        self.assertIn("取消整张表", world.text())
        world.news(prompt=question(1, "again", choices, 3)).settle(4)
        self.assertIn("朝西", world.text())
        self.assertEqual(len(world.answers()), 1)
        world.key("y").finish()
        self.assertEqual(world.answers()[-1][3], "2")
        world.news(prompt=second | dict(id="again2", batch="again")).settle(2).key("n").finish()
        self.assertEqual(world.answers()[-1][3], "cancel")
        self.assertNotIn("等整张表", world.text())
        self.assertIn("取消整张表", world.text())
        world.news(prompt=question(1, "new", choices, 3)).settle(4).key("y")
        self.assertEqual(world.answers()[-1][3], "1")

    def test_numbered_followups_are_independent(self):
        first = question(1)
        del first["batch"]
        world = self.form(first).key("e", "甲", "enter").finish()
        self.assertIn("已送达", world.text())
        self.assertNotIn("等整张表", world.text())
        world.news(prompt=first | dict(id="next")).settle(4).key("e")
        self.assertTrue(world.desk.writing)
        self.assertEqual(world.desk.write_draft, "")

    def test_a_checkbox_in_the_last_question_does_not_submit_the_form(self):
        world = self.form(question(1)).key("e", "甲", "enter").finish()
        boxes = question(2, choices=[("[ ] 检查", "")]) | dict(multi=True)
        world.news(prompt=boxes).settle(2).key("y").finish().settle(1)
        checked = boxes | dict(id="tick", fp="checked", options=[
            dict(id="1", role="neutral", label="[x] 检查", checked=True),
            dict(id="continue", role="neutral", label="Submit")])
        world.news(prompt=checked).settle(2)
        self.assertIn("甲", world.text())
        world.key("right", "y").finish("unknown").settle(2)
        self.assertEqual(world.answers()[-1][3], "continue")
        world.news(prompt=question(1, "again")).settle(4).key("e")
        self.assertEqual(world.desk.write_draft, "甲")
        self.assertEqual(len(world.answers()), 3)


if __name__ == "__main__":
    unittest.main()
