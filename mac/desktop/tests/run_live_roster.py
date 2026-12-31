"""A low Live pane, using the same fake clock and worker records as the page suite."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_live_page import FakeLive, MIN, NOW, View, compose, live_app, one, said, snap, text


class Roster(unittest.TestCase):
    def test_low_pane(self):
        run = dict(goal="一段很长的目标"*50, criteria=[dict(text="验收条件")]*8)
        workers = [one("ask", "waiting", question=dict(text="选哪一个？")),
                   *(one(f"w{i}") for i in range(4)), one("last", "done")]
        snapshot = snap(*workers, run=run)
        for h in range(10, 17):
            for key, log, words in (
                    ("ask", said("q", "question", "选哪一个？", options=["甲", "乙"], state="running"),
                     ["问主对话", "选哪一个？", "1. 甲", "2. 乙"]),
                    ("last", said("r", "report", "第一行\n第二行\n最后一行"),
                     ["交回的报告", "第一行", "第二行", "最后一行"])):
                with self.subTest(h=h, key=key):
                    view = View()
                    view.chosen, view.steered = key, True
                    page = compose(snapshot, [log], view, 80, h, NOW)
                    shown = page.text()
                    self.assertIn("目标", "\n".join(shown[:2]))
                    self.assertTrue(page.offers("pick:"+key))
                    self.assertTrue(page.offers("quit"))
                    self.assertIn("关闭", shown[-1])
                    self.assertEqual(shown[-2].strip(), "─"*78)
                    for word in words:
                        self.assertIn(word, "\n".join(shown[:-2]))
                    self.assertTrue(all(y+n <= h-2 for _, y, _, n, act in page.hits
                                        if act.startswith("pick:") or act == "past"))

    def test_one_click_opens_hidden_failure(self):
        for h in range(24, 51):
            with self.subTest(h=h):
                workers = [one(f"w{i}") for i in range(5)]
                page = self.app(workers+[one("failed", "failed")], h)
                if h == 40:
                    self.assertTrue(page.hits.offers("past"))
                if page.hits.offers("past"):
                    self.assertIn("1 个没做完", text(page.hits))
                    self.click_count(page)
                else:
                    self.assertTrue(page.hits.offers("pick:failed"))
                    page.act("pick:failed")
                self.assertEqual(page.view.chosen, "failed")
                self.assertTrue(page.frame().offers("pick:failed"))
                page.reader.look()
                self.assertIn("本次结果 failed", text(page.frame()))

    def test_one_roster_line_belongs_to_selected_result(self):
        workers = [one(f"w{i}", "done") for i in range(6)]
        for active in ([], [one("running")]):
            view = View()
            view.chosen, view.steered = "w4", True
            page = compose(snap(*workers, *active, run=dict(goal="核对结果")),
                           [said("r", "report", "已完成")], view, 80, 10, NOW)
            self.assertTrue(page.offers("pick:w4"))
            self.assertIn("已完成", text(page))

    def test_count_reaches_each_page(self):
        done = [one(f"d{i}", "done", endedAt=NOW-i*MIN) for i in range(40)]
        app = self.app(done, 24)
        seen = set()
        for _ in range(6):
            seen.update(act[5:] for *_, act in app.hits.hits if act.startswith("pick:"))
            self.click_count(app)
            app.frame()
        self.assertEqual(seen, {w["id"] for w in done})

    def test_newest_hidden_result(self):
        for running in (0, 1, 5, 16):
            for h in (24, 40, 50):
                with self.subTest(running=running, h=h):
                    done = [one(f"d{i}", "done", endedAt=NOW-i*MIN) for i in range(40)]
                    page = self.app([one(f"w{i}") for i in range(running)]+done, h)
                    hidden = next(w["id"] for w in done if not page.hits.offers("pick:"+w["id"]))
                    self.click_count(page)
                    self.assertEqual(page.view.chosen, hidden)
                    frame = page.frame()
                    self.assertTrue(frame.offers("pick:"+hidden))
                    self.assertTrue(all(n == 1 for _, _, _, n, act in frame.hits if act.startswith("pick:w")))

    def app(self, workers, height):
        live = FakeLive(snap(*workers))
        live.log = lambda key, cursor: dict(cursor=1, entries=[said("report", "report", "本次结果 "+key)])
        app = live_app.App(lambda: live, size=lambda: (60, height), clock=lambda: NOW/1000)
        for fd in app.pipe:
            self.addCleanup(os.close, fd)
        app.reader.look()
        app.frame()
        return app

    def click_count(self, app):
        x, y, *_ = next(hit for hit in app.hits.hits if hit[-1] == "past")
        app.take([("mouse", (0, x+5, y, 0))])

    def test_one_silent_worker(self):
        for n in range(1, 17):
            with self.subTest(n=n):
                workers = [one(f"w{i}", activity="make check", movedAt=NOW//1000-(240 if i == n-1 else 3))
                           for i in range(n)]
                page = compose(snap(*workers), [], View(), 60, 44, NOW)
                self.assertEqual(text(page).count("静了 4m 00s"), 1)
                y = next(y for _, y, _, _, act in page.hits if act == f"pick:w{n-1}")
                self.assertIn("5m 00s", page.text()[y])
                self.assertIn("静了 4m 00s", page.text()[y])
        page = compose(snap(one("queued", queued=True), one("unknown")), [], View(), 60, 40, NOW)
        self.assertIn("1 个排队", page.text()[0])
        self.assertIn("1 个在跑", page.text()[0])
        self.assertIn("排队，等别的先做完", text(page))
        self.assertNotIn("静了", text(page))
        self.assertNotIn("刚开始", text(page))


if __name__ == "__main__":
    unittest.main()
