"""The page of Fugato Live, with invented workers. No terminal, no Herdr, no records."""
import json
import os
from pathlib import Path
import random
import statistics
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"desk"))
import live_app
import live_page
from live_page import View, compose, order
from paint import width

NOW = 1_798_500_000_000
MIN = 60_000


def one(ident, state="running", backend="codex", ago=5, **more):
    w = dict(id=ident, name=ident.title(), backend=backend, state=state, task="Aufgabe "+ident, startedAt=NOW-ago*MIN, roundAt=NOW-ago*MIN, round=1)
    if state not in ("running", "waiting"):
        w["endedAt"] = NOW-MIN
    return w | more


def snap(*workers, **more):
    return dict(host="codex", workers=list(workers), rooms=[], run=None, tokens=None) | more


def said(ident, kind="message", text="Hallo **Welt**, `code`", **more):
    return dict(id=ident, kind=kind, text=text, at=NOW-MIN) | more


FULL = [said("1", "brief", "Bau das.\n- eins\n- zwei\n- drei\n- vier\n- fünf"), said("2"), *[said(f"c{i}", "command", f"rg -n x{i}", state="ok", ms=50) for i in range(5)],
        said("3", "command", "npm test", state="failed", exit=1, ms=9000, more=True), said("4", "edit", "a.ts", files=[{"path": "src/sehr/lang/a.ts", "add": 3, "del": 1}]),
        said("5", "plan", "a\nb", steps=[dict(text="a", state="done"), dict(text="b", state="running")]), said("6", "tool", "browser.open"),
        said("7", "question", "Darf ich?", state="running", options=["Ja", "Nein"], expiresAt=NOW+3*MIN), said("8", "answer", "Ja"), said("9", "steer", "Und schnell."),
        said("10", "report", "Fertig:\n1. alles\n```\ncode   mit   Abstand\n```", verdict="accepted"), said("11", "notice", "Pause"), said("12", "message", "Runde zwei", round=2)]


def text(page):
    return "\n".join(page.text())


class Page(unittest.TestCase):
    def test_narrow_animals(self):
        for w in range(20, 46):
            for snapshot in (snap(), snap(one("a"))):
                page = compose(snapshot, FULL, View(), w, 30, NOW)
                self.check(page)
                self.assertIn("Fugato", text(page))

    def test_unfinished_links(self):
        times = []
        for n in (4000, 8000, 16000):
            message = "partial "+"["*n
            start = time.process_time()
            rows = live_page.entries([said("1", text=message)], 70, View(), "a", NOW)
            times.append(time.process_time()-start)
            self.assertEqual("".join(p[0] for r in rows for p in r.pieces).count("["), n)
        self.assertLess(times[-1], times[0]*7+.01)
        self.assertEqual(live_page.first("[a](https://here) and [b](there)"), "a and b")

    def test_two_waiters_and_equal_starts(self):
        older, newer = one("a", "waiting", ago=9), one("b", "waiting")
        self.assertEqual(live_page.pick(snap(newer, older), View()), "a")
        a, b = one("a"), one("b", roundAt=NOW)
        self.assertEqual(order(snap(a, b), View()), order(snap(b, a), View()))

    def test_pending_question(self):
        question = said("q", "question", "Which?", state="pending", expiresAt=NOW+3*MIN, options=["One", "Two"])
        for state in ("pending", "answered", "expired"):
            page = compose(snap(one("a", "waiting")), [dict(question, state=state)], View(), 60, 40, NOW)
            self.assertEqual("还剩 3 分钟" in text(page), state == "pending")
            self.assertIn("2. Two", text(page))

    def check(self, page):
        for line in page.cells:
            self.assertEqual(len(line), page.w)
            for i, cell in enumerate(line):
                if cell[0] and width(cell[0]) == 2:
                    self.assertEqual(line[i+1][0], "", "a wide sign owns two cells")
        for x, y, w, h, _ in page.hits:
            self.assertTrue(0 <= x and x+w <= page.w and 0 <= y and y+h <= page.h)

    def test_every_size(self):
        """Whatever the window and the crew: nothing breaks, and the chosen one and the way out are there."""
        rng = random.Random(4)
        states = ("running", "waiting", "done", "failed", "stopped")
        for _ in range(400):
            crew = [one(f"w{i}", rng.choice(states), rng.choice(("codex", "claude", "gemini")), rng.randint(0, 900),
                        activity=rng.choice(("", "npm test", "正在读一个名字很长很长很长的文件")), tokens=rng.choice((None, 12, 9_999, 4_000_000)), round=rng.randint(1, 3),
                        summary="好了\n再见", question=dict(text="行吗？\n真的？")) for i in range(rng.randint(0, 24))]
            rooms = [dict(id="r", goal="要不要搬", posts=3, seats=[dict(name="A")])] if rng.random() < .3 else []
            run = dict(goal="一个很长的目标，"*rng.randint(1, 9), criteria=[dict(text="条件 "*9, state=rng.choice(("open", "passed", "failed")))]*rng.randint(0, 9)) if rng.random() < .6 else None
            view = View()
            view.back, view.goal = rng.choice((0, 0, 5, 900)), rng.random() < .2
            if crew and rng.random() < .5:
                view.chosen, view.steered = rng.choice(crew)["id"], True
            w, h = rng.randint(24, 120), rng.randint(8, 70)
            page = compose(snap(*crew, rooms=rooms, run=run), FULL, view, w, h, NOW)
            self.check(page)
            if crew and w >= live_page.LEAST and h >= 24 and not view.goal:
                self.assertIn(f"pick:{view.chosen}", [hit[4] for hit in page.hits], (w, h, len(crew)))
                self.assertIn("quit", [hit[4] for hit in page.hits])

    def test_who_is_shown(self):
        view = View()
        a, b, c = one("a", ago=9), one("b", ago=3), one("c", "done")
        compose(snap(a, b, c), [], view, 60, 40, NOW)
        self.assertEqual(view.chosen, "b", "the one that has begun last")
        compose(snap(a | dict(state="waiting", question=dict(text="?")), b, c), [], view, 60, 40, NOW)
        self.assertEqual(view.chosen, "a", "somebody waits")
        view.chosen, view.steered = "c", True
        compose(snap(a | dict(state="waiting"), b, c), [], view, 60, 40, NOW)
        self.assertEqual(view.chosen, "c", "chosen by hand stays")
        view.cleared = {"c"}
        compose(snap(a, b, c), [], view, 60, 40, NOW)
        self.assertNotEqual(view.chosen, "c")

    def test_nothing_jumps(self):
        a, b, c = one("a", ago=9), one("b", ago=3), one("c", ago=1)
        self.assertEqual([w["id"] for w in order(snap(c, a, b), View())], ["a", "b", "c"])
        self.assertEqual([w["id"] for w in order(snap(c, a, b | dict(state="waiting")), View())], ["b", "a", "c"])

    def test_what_is_over_takes_little_room(self):
        """Dozens that have ended leave the one at work its animal. Every one of them can still be chosen."""
        crew = [one("now", ago=2)]+[one(f"old{i}", "done", ago=100+i, endedAt=NOW-i*MIN) for i in range(70)]
        view = View()
        page = compose(snap(*crew), [], view, 76, 50, NOW)
        height = {hit[4]: hit[3] for hit in page.hits}
        self.assertEqual((height["pick:now"], height["pick:old0"], height["pick:old3"]), (live_page.BLOCK, 1, 1))
        self.assertNotIn("pick:old4", height)
        self.assertIn("还有 66 个做完的", text(page))
        for i in (4, 40, 69):
            view.chosen, view.steered = f"old{i}", True
            page = compose(snap(*crew), [], view, 76, 50, NOW)
            height = {hit[4]: hit[3] for hit in page.hits}
            self.assertEqual((height["pick:now"], height[f"pick:old{i}"]), (live_page.BLOCK, 1))
        view.past = True
        self.assertGreater(sum("pick:old" in hit[4] for hit in compose(snap(*crew), [], view, 76, 50, NOW).hits), 10)
        # Many at work: those that have ended give way first.
        busy = [one(f"w{i}", ago=i) for i in range(9)]+crew[1:]
        page = compose(snap(*busy), [], View(), 76, 40, NOW)
        self.assertEqual(sum(hit[4].startswith("pick:w") for hit in page.hits), 9)
        self.assertIn("70 个做完的", text(page))

    def test_hiding_results_counts_every_unfinished_one(self):
        crew = [one("a"), one("b", "done"), one("c", "failed"), one("d", "stopped")]
        view = View()
        for w in (60, 90):
            page = compose(snap(*crew), [], view, w, 30, NOW)
            self.assertIn("c 隐藏已结束的（含 2 个没做完）", text(page))
            self.assertTrue(page.offers("clear"))
            self.check(page)
        view.cleared = {live_page.result(crew[2])}
        self.assertIn("c 隐藏已结束的（含 1 个没做完）", text(compose(snap(*crew), [], view, 90, 30, NOW)))
        view.cleared.add(live_page.result(crew[3]))
        self.assertIn("c 隐藏已结束的 ", text(compose(snap(*crew), [], view, 90, 30, NOW)))
        many = snap(*(one(str(i), "stopped") for i in range(12)))
        page = compose(many, [], View(), live_page.LEAST, 30, NOW)
        self.assertIn("c 隐藏已结束的（含 12 个没做完）", text(page))
        self.assertTrue(page.offers("quit"))
        self.check(page)

    def test_stopped_is_not_done_in_the_overflow_count(self):
        crew = [one("a")]+[one(str(i), "done") for i in range(5)]+[one("z", "stopped")]
        self.assertIn("还有 2 个结果，1 个没做完", text(compose(snap(*crew), [], View(), 76, 40, NOW)))

    def test_everything_cleared(self):
        view = View()
        view.cleared = {"a", "r"}
        page = compose(snap(one("a", "done"), rooms=[dict(id="r", state="closed", goal="Ob", posts=1)]), [], view, 60, 30, NOW)
        self.assertIn("已结束的都隐藏了", text(page))
        self.assertIn("quit", [hit[4] for hit in page.hits])

    def test_command_results_and_claims(self):
        worker = one("a", "done", commands=3, failedCommands=1, unresolvedCommands=1)
        log = [said("result", "report", "Done.", verification=["pytest failed"])]
        page = text(compose(snap(worker), log, View(), 90, 40, NOW))
        self.assertIn("跑了 3 条命令，1 条失败，1 条没有结果", page)
        self.assertIn("它说验证过：pytest failed", page)
        worker.update(cumulative=True, unresolvedCommands=0)
        self.assertIn("累计跑了 3 条命令，1 条失败", text(compose(snap(worker), log, View(), 90, 40, NOW)))
        self.assertIn("命令没有记录", text(compose(snap(one("a", "done")), log, View(), 90, 40, NOW)))

    def test_what_a_command_is_called(self):
        for line, name in (("/usr/bin/git log", "git"), ("date; ls", "date"), ("A=1 B=2 npm test", "npm"), ("env X=1 python3 -c 1", "python3")):
            self.assertEqual(live_page.program(line), name)
        found = text(compose(snap(one("a", activity="Bash")), [said("1", "command", "Bash", state="running")], View(), 60, 30, NOW))
        self.assertEqual((found.count("一条命令"), "Bash" in found), (2, False))

    def test_quiet_steps_become_one_line(self):
        step = lambda i, words, kind="tool", state="ok", **more: said(f"s{i}", kind, words, state=state, **more)
        log = [step(i, f"读取 {n}.md") for i, n in enumerate("abcde")]+[step(6, "claude.Glob → completed"), step(7, "rg x", "command"), step(8, "rg y", "command")]
        self.assertIn("◇ 8 步：读了 a.md、b.md、c.md 等 5 个文件、找文件、rg ×2", text(compose(snap(one("a")), log, View(), 90, 30, NOW)))
        view = View()
        view.open = {"run:s0"}
        found = text(compose(snap(one("a")), log, view, 90, 40, NOW))
        for words in ("读取 e.md", "找文件", "rg y"):
            self.assertIn(words, found)
        found = text(compose(snap(one("a")), [step(1, "dynamic.read_file", state="failed"), step(2, "cua_repl.js"), step(3, "x y → completed")], View(), 90, 30, NOW))
        for words in ("✗ 读文件", "◇ cua_repl.js", "◇ x y"):
            self.assertIn(words, found)

    def test_the_first_line_is_plain(self):
        for raw, shown in (("- **Alles** in `a.md`", "Alles in a.md"), ("\n\n2. Punkt\nmehr", "Punkt"), ("## Titel", "Titel"), ("", ""), (None, ""), ("npm test -- a*b", "npm test -- a*b")):
            self.assertEqual(live_page.first(raw), shown)

    def test_a_name_that_is_the_task(self):
        page = text(compose(snap(one("a"), one("b", "done", name="Look at every page of the phone", task="Look at every page of the phone", summary="Fertig")), [], View(), 70, 30, NOW))
        self.assertIn("Look at every page of the phone", page)

    def test_words(self):
        view = View()
        page = compose(snap(one("a", "waiting", question=dict(text="Darf ich?"), tokens=2_060_000, effort="high", model="sonnet"), one("b", "failed", summary="Kein Entwurf."),
                            tokens=2_060_000, run=dict(goal="Ziel", criteria=[dict(text="x", state="passed"), dict(text="y", state="open")])), FULL, view, 90, 70, NOW)
        found = text(page)
        for words in ("1 个在等", "1/2 条验收通过", "问主对话：Darf ich?", "sonnet · high · ↓ 2.1M", "没做完：Kein Entwurf.", "5 条命令：rg ×5", "退出 1 · 9s", "src/sehr/lang/a.ts +3 −1",
                      "还剩 3 分钟", "1. Ja", "主对话回答", "主对话补充", "交回的报告", "已验收", "code   mit   Abstand", "第 2 轮", "还有 3 行", "↓ 2.1M"):
            self.assertIn(words, found)
        for raw in ("**", "`", "```"):
            self.assertNotIn(raw, found)
        self.assertIn("还没有派出子 agent", text(compose(snap(), [], View(), 60, 30, NOW)))

    def test_what_is_new_while_reading(self):
        view = View()
        view.chosen, view.steered, view.back, view.seen = "a", True, 8, "10"
        page = compose(snap(one("a")), FULL, view, 60, 30, NOW)
        self.assertIn("2 条新的，回到最新", text(page))
        self.assertIn("end", [hit[4] for hit in page.hits])

    def test_what_is_read_stays_where_it_is(self):
        log = [said(str(i), text=f"Absatz {i}\nzweite Zeile {i}") for i in range(30)]
        view = View()
        view.back = 20
        lower = lambda page: text(page).split("───")[-2].split("\n")[3:]
        before = lower(compose(snap(one("a")), log, view, 60, 40, NOW))
        for more in (log+[said("30"), said("31", "command", "npm test", state="running")], [said("0", text="kurz")]+log[1:]+[said("x")]*1):
            self.assertEqual(lower(compose(snap(one("a")), more, view, 60, 40, NOW)), before)
        view.follow()
        self.assertIn("Absatz 29", text(compose(snap(one("a")), log, view, 60, 40, NOW)))
        # What stood there was folded away: near it, and no error.
        log = [said(f"c{i}", "command", f"rg {i}", state="ok") for i in range(60)]
        view.open, view.back = {"run:c0"}, 30
        compose(snap(one("a")), log, view, 60, 40, NOW)
        view.open = set()
        self.assertIn("60 条命令", text(compose(snap(one("a")), log, view, 60, 40, NOW)))

    def test_the_whole_goal(self):
        """However long it is: the list stays, and every criterion can be read."""
        run = dict(goal="Ziel "*60, criteria=[dict(text=f"Bedingung {i}", state=("open", "passed", "failed")[i % 3]) for i in range(26)])
        view = View()
        view.goal, view.back = True, 10**6
        page = compose(snap(one("a"), run=run), FULL, view, 60, 24, NOW)
        self.assertIn("pick:a", [hit[4] for hit in page.hits])
        self.assertIn("目标和 26 条验收", text(page))
        seen = text(page)
        while view.back:
            view.back, view.anchor = max(0, view.back-5), None
            seen += text(compose(snap(one("a"), run=run), FULL, view, 60, 24, NOW))
        for i in range(26):
            self.assertIn(f"Bedingung {i}", seen)

    def test_records_with_holes(self):
        """Nobody knows what a record looks like tomorrow. What is missing is left out."""
        rng = random.Random(11)
        need = {"id", "name", "backend", "state", "kind", "text"}
        for _ in range(300):
            holes = lambda d: {k: v for k, v in d.items() if k in need or rng.random() < .5}
            crew = [holes(one(f"w{i}", rng.choice(("running", "waiting", "done", "failed", "stopped")), rng.choice(("codex", "claude", "gemini", "neu")),
                              question=dict(text="?"), activity="", tokens=0, files=[dict(path="a")])) for i in range(rng.randint(1, 5))]
            view = View()
            view.goal = rng.random() < .3
            page = compose(snap(*crew, run=holes(dict(goal="Ziel", criteria=[dict(text="x")])), rooms=[holes(dict(id="r", name="", state="closed", goal="Ob", posts=2)) | dict(id="r")]),
                           [holes(e) for e in FULL]+[said("u", "command", "sleep 9", state="running", at=None)], view, rng.randint(24, 90), rng.randint(8, 50), NOW)
            self.check(page)

    def test_failed_output_is_there(self):
        view = View()
        view.outputs = {("a", "3"): "\n".join(f"Zeile {i}" for i in range(9))}
        found = text(compose(snap(one("a")), FULL[:8], view, 60, 40, NOW))
        self.assertIn("Zeile 8", found)
        self.assertNotIn("Zeile 4", found)
        self.assertIn("前面还有 5 行", found)
        view.open = {"3"}
        self.assertIn("Zeile 0", text(compose(snap(one("a")), FULL[:8], view, 60, 40, NOW)))

    def test_prose_keeps_every_letter(self):
        rng = random.Random(7)
        for _ in range(300):
            words = " ".join(rng.choice(("ein", "**fett**", "`x y`", "路径", "很长的一句话没有空格", "[Name](https://e.org)", "a/b/c-d_e")) for _ in range(rng.randint(1, 30)))
            lines = live_page.prose(words, rng.randint(12, 70))
            plain = "".join(p[0] for line in lines for p in line.pieces).replace(" ", "")
            wanted = "".join(t for t, *_ in live_page.styled(words, "f1f1f7")).replace(" ", "")
            self.assertEqual(plain, wanted)


class FakeLive:
    def __init__(self, *steps):
        self.steps, self.closed, self.calls = list(steps), False, []
        self.entries = [said("1"), said("2", "command", "npm test", state="running", more=True)]
        self.reset = False

    def poll(self):
        return self.steps.pop(0) if self.steps else None

    def log(self, worker, cursor=None):
        self.calls.append((worker, cursor))
        fresh = self.entries[cursor or 0:]
        return dict(cursor=len(self.entries), reset=cursor is None or self.reset, entries=fresh)

    def output(self, worker, entry):
        self.calls.append((worker, entry))
        return dict(text="kaputt", truncated=False)

    def room(self, room, cursor=None):
        return dict(cursor=1, reset=cursor is None, posts=[dict(number=1, name="A", kind="proposal", text="So")] if cursor is None else [])

    def close(self):
        self.closed = True


class Application(unittest.TestCase):
    def app(self, live):
        app = live_app.App(lambda: live, size=lambda: (70, 40), clock=lambda: NOW/1000)
        app.reader.look()
        app.frame()
        app.reader.look()
        app.frame()
        return app

    def test_reading(self):
        live = FakeLive(snap(one("a", ago=3), one("b", ago=9)))
        app = self.app(live)
        self.assertEqual(app.view.chosen, "a")
        self.assertEqual([e["id"] for e in app.log], ["1", "2"])
        # The same command again, with its end. It stays where it was.
        live.entries.append(said("2", "command", "npm test", state="failed", exit=1, ms=2000, more=True))
        app.reader.look()
        app.reader.look()
        page = app.frame()
        self.assertEqual([(e["id"], e.get("state")) for e in app.log], [("1", None), ("2", "failed")])
        self.assertIn("kaputt", text(page), "the end of what failed is there without being asked for")
        app.key("up")
        app.frame()
        self.assertEqual(app.view.chosen, "b", "the older one stands above")
        app.reader.look()
        self.assertIn(("b", None), live.calls)

    def test_post_poll_failure_and_replacement(self):
        for replace in (False, True):
            first = FakeLive(snap(one("a")))
            later = FakeLive(snap(one("z"))) if replace else first
            reader = live_app.Reader(lambda: later, lambda: None)
            with patch.object(reader, "source", side_effect=[first, OSError()]), patch.object(live_app, "SLOW", -1):
                with self.assertRaises(OSError):
                    reader.look()
            self.assertIsNone(reader.snapshot)
            reader.look()
            self.assertEqual(reader.snapshot["workers"][0]["id"], "z" if replace else "a")

    def test_slow_detail_crossing_a_change(self):
        for field in ("log", "room", "output"):
            first, second = FakeLive(snap(one("a"), rooms=[dict(id="r", state="open")])), FakeLive(snap(one("z")))
            app = self.app(first)
            reader = app.reader
            reader.want("r" if field == "room" else "a")
            if field == "output":
                reader.ask("a", "2")
            original = getattr(first, field)
            def slow(*args):
                reader.source = lambda: second
                time.sleep(.01)
                return original(*args)
            with patch.object(first, field, slow), patch.object(live_app, "SLOW", .005):
                reader.look()
            self.assertEqual((reader.snapshot, reader.logs, reader.outputs), (None, {}, {}), field)

    def test_home_end_and_uppercase(self):
        live = FakeLive(snap(one("a"), one("b", "done")))
        live.entries = [said("start", text="begin\n"+"middle\n"*60), said("cmd", "command", "date", state="ok", more=True)]
        app = self.app(live)
        decoder = live_app.Decoder()
        for home, end in ((b"[H", b"[F"), (b"OH", b"OF"), (b"[1~", b"[4~"), (b"[7~", b"[8~")):
            app.take(decoder.feed(b"\x1b")+decoder.feed(home))
            self.assertIn("begin", text(app.frame()))
            app.take(decoder.feed(b"\x1b"+end))
            self.assertIn("date", text(app.frame()))
        app.take(decoder.feed(b"EC"))
        app.reader.look()
        self.assertIn("kaputt", text(app.frame()))
        self.assertNotIn("b", app.ids())
        app.take(decoder.feed(b"Q"))
        self.assertTrue(app.done)

    def test_click_tool_retry_and_revision(self):
        live = FakeLive(snap(one("a")))
        entry = said("x", "tool", "read_file", state="ok", more=True, revision="first")
        live.entries = [entry]
        app = self.app(live)
        x, y, *_ = next(h for h in app.hits.hits if h[4] == "open:x")
        app.take([("mouse", (0, x, y, 0))])
        with patch.object(live, "output", side_effect=OSError()), self.assertRaises(OSError):
            app.reader.look()
        app.reader.look()
        self.assertIn("kaputt", text(app.frame()))
        live.output = lambda *_: dict(text="corrected")
        live.entries.append(dict(entry, revision="second"))
        app.reader.look()
        self.assertNotIn("kaputt", text(app.frame()))
        app.reader.look()
        self.assertIn("corrected", text(app.frame()))
        live.entries.append(dict(entry, revision="second", more=False))
        app.reader.look()
        self.assertNotIn("corrected", text(app.frame()))
        self.assertFalse(app.reader.outputs)

    def test_output_reset_with_no_revision(self):
        live = FakeLive(snap(one("a")))
        entry = said("x", "command", "date", state="failed", more=True)
        live.entries = [entry]
        app = self.app(live)
        self.assertIn("kaputt", text(app.frame()))
        live.output = lambda *_: dict(text="corrected")
        live.entries.append(entry)
        live.reset = True
        app.reader.look()
        self.assertIn("corrected", text(app.frame()))

    def test_correction_and_removal_of_failed_command_output(self):
        live = FakeLive(snap(one("a")))
        entry = said("cmd", "command", "date", state="failed", exit=1, more=True, revision="one")
        live.entries = [entry]
        app = self.app(live)
        self.assertIn("kaputt", text(app.frame()))
        live.entries.append(dict(entry, revision="two"))
        live.output = lambda *_: dict(text="last error", truncated=True)
        app.reader.look()
        page = text(app.frame())
        self.assertIn("last error", page)
        self.assertNotIn("kaputt", page)
        live.entries.append(dict(entry, revision="two", more=False))
        app.reader.look()
        self.assertNotIn("last error", text(app.frame()))

    def test_missing_output_retries_without_a_new_delta(self):
        for missing in (dict(text="", truncated=False), {}, None):
            for state in ("ok", "failed"):
                with self.subTest(state=state, missing=missing):
                    live = FakeLive(snap(one("a")))
                    live.entries = [said("cmd", "command", "date", state=state, more=True, revision="one")]
                    with patch.object(live, "output", side_effect=[missing, dict(text="arrived")]) as read:
                        app = self.app(live)
                        if state == "ok":
                            app.key("e")
                            app.reader.look()
                        self.assertNotIn(("a", "cmd"), app.reader.outputs)
                        self.assertEqual(read.call_count, 1)
                        app.reader.look()
                        self.assertIn("arrived", text(app.frame()))
                        app.reader.look()
                        self.assertEqual(read.call_count, 2)

    def test_filtered_job_is_read_once_per_output_revision(self):
        from live import Live
        import crew
        from feed import Roots

        for count in (3, 40):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                job = home/"duet/state/garden/jobs/leaf.json"
                job.parent.mkdir(parents=True)
                rows = [dict(type="commandExecution", command=f"make {i}", seq=i+1, callId=str(i),
                             exitCode=1, stdout="password=filtered") for i in range(count)]
                def write():
                    job.write_text(json.dumps(dict(id="leaf", sessionId="orchard", createdAt=NOW,
                        status="failed", completedAt=NOW+1, activity=rows)))
                write()
                with patch.dict(os.environ, HERDR_LINK_FUGATO=str(home/"duet")):
                    live = Live("claude", "orchard", Roots([home/"cc"], [home/"cx"], [home/"agy"], home))
                self.addCleanup(live.close)
                reader = live_app.Reader(lambda: live, lambda: None)
                reader.look()
                worker, = reader.snapshot["workers"]
                key = worker["id"]
                reader.want(key)
                entries = live.log(key)["entries"]
                self.assertEqual(len(entries), count)
                if count == 40:
                    for entry in entries:
                        reader.ask(key, entry["id"])
                with patch.object(crew._Files, "json", autospec=True, side_effect=crew._Files.json) as read:
                    for _ in range(24):
                        reader.look()
                    self.assertEqual(read.call_count, count)
                    self.assertEqual(list(reader.outputs.values()), [""]*count)
                    rows[-1]["stdout"] = "corrected"
                    write()
                    reader.look()
                    self.assertEqual(reader.outputs[key, entries[-1]["id"]], "corrected")
                    self.assertFalse(live.output(key, "absent").get("available"))

    def test_misses_back_off_and_a_new_revision_tries_at_once(self):
        live = FakeLive(snap(one("a", "failed")))
        entry = said("cmd", "command", "make", state="failed", more=True, revision="one")
        live.entries = [entry]
        with (patch.object(live_app.time, "monotonic", return_value=0) as clock,
              patch.object(live, "output", return_value=dict(text="")) as read):
            app = self.app(live)
            attempts = [0]
            for tick in range(1, 24):
                clock.return_value = tick*live_app.REST
                app.reader.look()
                if read.call_count > len(attempts):
                    attempts.append(tick)
            self.assertEqual(attempts[:2], [0, 1])
            self.assertLessEqual(read.call_count, 7)
            self.assertGreater(len(attempts), 3)
            self.assertGreater(attempts[-1]-attempts[-2], attempts[1]-attempts[0])
            live.entries.append(dict(entry, revision="two"))
            read.return_value = dict(text="found")
            app.reader.look()
            self.assertEqual(app.reader.outputs["a", "cmd"], "found")

    def test_empty_output_survives_a_metadata_change_with_the_same_revision(self):
        live = FakeLive(snap(one("a", "failed")))
        entry = said("cmd", "command", "make", state="failed", more=True, revision="one")
        live.entries = [entry]
        with patch.object(live, "output", return_value=dict(available=True, text="")) as read:
            app = self.app(live)
            live.entries.append(dict(entry, ms=40))
            app.reader.look()
            self.assertEqual(read.call_count, 1)
            self.assertEqual(app.reader.outputs["a", "cmd"], "")

    def test_first_visible_message_survives_an_earlier_insert(self):
        live = FakeLive(snap(one("a")))
        live.entries = [said(str(i), text=f"message {i}") for i in range(60)]
        app = self.app(live)
        app.key("home")
        app.frame()
        anchor = app.view.anchor
        live.entries.extend([said("earlier", text="earlier")]+live.entries)
        live.reset = True
        app.reader.look()
        self.assertNotIn("earlier", text(app.frame()))
        self.assertEqual(app.view.anchor, anchor)

    def test_all_follows_the_visible_output(self):
        live = FakeLive(snap(one("a")))
        live.entries = [said(str(i), "command", "date", state="ok", more=True) for i in range(100)]
        app = self.app(live)
        app.key("e")
        app.frame()
        app.reader.look()
        self.assertIn("kaputt", text(app.frame()))
        self.assertLessEqual(len(app.reader.outputs), live_app.KEPT)
        app.key("home")
        app.frame()
        app.reader.look()
        self.assertIn(("a", "0"), app.reader.outputs)

    def test_goal_without_workers(self):
        for crew in ([], [one("b", "done")]):
            live = FakeLive(snap(*crew, run=dict(goal="Aim", criteria=[dict(text="Reach it")])))
            app = self.app(live)
            app.key("C")
            app.frame()
            app.key("g")
            self.assertIn("Reach it", text(app.frame()))
        app = self.app(FakeLive(snap(run=dict(goal="Aim", criteria=7))))
        app.key("g")
        self.assertIn("目标和 7 条验收", text(app.frame()))

    def test_reading_pins_the_worker(self):
        live = FakeLive(snap(one("a"), one("b", ago=9)))
        live.entries = [said(str(i), text=f"message {i}") for i in range(60)]
        app = self.app(live)
        app.scroll(10)
        app.frame()
        anchor = app.view.anchor
        live.steps = [snap(one("a"), one("b", "waiting", ago=9))]
        live.entries.append(said("61"))
        app.reader.look()
        app.frame()
        self.assertEqual((app.view.chosen, app.view.anchor), ("a", anchor))
        self.assertIn("1 条新的", text(app.hits))
        app.key("end")
        app.frame()
        self.assertEqual(app.view.chosen, "b")

    def test_clear_one_result_and_keep_active_rooms(self):
        rooms = [dict(id=k, state=k) for k in ("open", "paused", "closed")]
        live = FakeLive(snap(one("a", "done"), rooms=rooms))
        app = self.app(live)
        app.key("c")
        app.frame()
        self.assertCountEqual(app.ids(), ["open", "paused"])
        for state in ("running", "done"):
            live.steps = [snap(one("a", state, round=2), rooms=rooms)]
            app.reader.look()
            app.frame()
            self.assertIn("a", app.ids())

    def test_many_short_lines_redraw_and_scroll(self):
        live = FakeLive(snap(one("a")))
        live.entries = [said(str(i), text=f"part {i}\n"+"z\n"*9990) for i in range(3)]+[said("end", text="x"*342)]
        app = self.app(live)
        app.draw()
        times = []
        for _ in range(9):
            start = time.process_time()
            self.assertEqual(app.draw(), "")
            times.append(time.process_time()-start)
        self.assertLess(statistics.median(times), .005)
        app.key("home")
        self.assertIn("part 0", text(app.frame()))
        app.size = lambda: (40, 30)
        self.assertIn("part 0", text(app.frame()))
        app.key("end")
        self.assertIn("xxxx", text(app.frame()))

    def test_another_conversation_and_the_end(self):
        first, second = FakeLive(snap(one("a"))), FakeLive(snap(one("z")))
        now = [first]
        app = live_app.App(lambda: now[0], size=lambda: (70, 40), clock=lambda: NOW/1000)
        app.reader.look()
        app.frame()
        now[0] = second
        app.reader.look()
        app.frame()
        self.assertTrue(first.closed)
        self.assertEqual(app.view.chosen, "z")
        now[0] = None
        app.reader.look()
        self.assertTrue(app.reader.ended)

    def test_nothing_of_the_one_before_stays(self):
        """A read that took long ends after the pane has moved on: it is thrown away, and the page starts anew."""
        first, second = FakeLive(snap(one("a"))), FakeLive(snap(one("z")))
        now, woken = [first], []
        app = live_app.App(lambda: now[0], size=lambda: (70, 40), clock=lambda: NOW/1000)
        app.reader.look()
        app.frame()
        app.reader.look()
        app.view.open, app.view.cleared, app.view.steered, app.view.back = {"1"}, {"a"}, True, 4
        app.reader.ask("a", "2")

        def slow():
            now[0] = second
            time.sleep(.02)
            return snap(one("a"), one("b"))
        first.poll = slow
        app.reader.wake = lambda: woken.append(app.reader.snapshot)
        with patch.object(live_app, "SLOW", .01):
            app.reader.look()
        self.assertEqual((app.reader.snapshot, app.reader.logs, woken), (None, {}, [None]), "emptied at once")
        page = app.frame()
        self.assertIn("正在读取", text(page))
        app.reader.look()
        app.frame()
        app.reader.look()
        self.assertEqual((app.view.chosen, app.view.open, app.view.cleared, app.view.steered, app.view.back), ("z", set(), set(), False, 0))
        self.assertNotIn(("a", "2"), second.calls)

    def test_an_output_belongs_to_one_command(self):
        live = FakeLive(snap(one("a")))
        live.entries = [said("1", "command", "npm test", state="failed", exit=1, more=True)]
        app = self.app(live)
        self.assertEqual(dict(app.reader.outputs), {("a", "1"): "kaputt"})
        live.entries.append(said("1", "command", "make", state="failed", exit=2, more=True))
        live.output = lambda *_: dict(text="anders", truncated=False)
        app.reader.look()
        self.assertEqual(dict(app.reader.outputs), {("a", "1"): "anders"})

    def test_memory_has_an_end(self):
        crew = [one(f"w{i}", "done") for i in range(60)]
        live = FakeLive(snap(*crew))
        live.log = lambda worker, cursor=None: dict(cursor=1, reset=cursor is None, entries=[
            said(f"e{i}", "command", f"make {i}", state="failed", more=True) for i in range(5)] if cursor is None else [])
        app = self.app(live)
        for w in crew:
            app.choose(w["id"])
            app.frame()
            live.steps = [snap(*crew)]
            app.reader.look()
        self.assertLessEqual(len(app.reader.logs), live_app.LOGS+2)
        self.assertLessEqual(len(app.reader.outputs), live_app.KEPT)
        live.steps = [snap(crew[0])]
        app.reader.look()
        self.assertLessEqual(set(app.reader.logs), {"w0"})

    def test_browsing_a_static_roster_has_the_same_limit(self):
        live = FakeLive(snap(*(one(str(i), "done") for i in range(65))))
        app = self.app(live)
        for worker in app.ids():
            app.choose(worker)
            app.frame()
            app.reader.look()
        self.assertLessEqual(len(app.reader.logs), live_app.LOGS+1)
        self.assertEqual(app.reader.logs.keys(), app.reader.cursors.keys())

    def test_a_page_that_cannot_be_drawn_is_no_end(self):
        app = self.app(FakeLive(snap(one("a"))))
        with patch.object(live_page, "compose", side_effect=KeyError("x")):
            self.assertIn("暂时画不出来", text(app.frame()))
        self.assertIn("Fugato", text(app.frame()))

    def test_a_broken_record_is_no_end(self):
        live = FakeLive(snap(one("a")))
        app = self.app(live)
        live.poll = lambda: 1/0
        app.reader.ended = False
        thread = threading.Thread(target=app.reader.run, daemon=True)
        thread.start()
        time.sleep(.1)
        self.assertEqual(app.reader.problem, "ZeroDivisionError")
        self.assertIn("重试", text(app.frame()))
        self.assertIn("a", [w["id"] for w in app.reader.snapshot["workers"]])
        app.reader.stop()
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def test_hands(self):
        live = FakeLive(snap(one("a", ago=3), one("b", ago=9), one("c", "done"), rooms=[dict(id="r", state="running", goal="Ob", posts=1)]))
        live.entries = FULL
        app = self.app(live)
        app.key(" ")
        self.assertGreater(app.view.back, 0)
        self.assertEqual(app.view.seen, "12")
        app.key("G")
        self.assertEqual(app.view.back, 0)
        app.take([("mouse", (64, 5, 35, 0))])
        self.assertEqual(app.view.back, 3)
        app.key("c")
        app.frame()
        self.assertNotIn("c", app.ids())
        x, y, *_ = next(h for h in app.hits.hits if h[4] == "pick:r")
        app.take([("mouse", (0, x, y, 0))])
        app.frame()
        app.reader.look()
        self.assertIn("提议", text(app.frame()))
        app.key("e")
        app.key("q")
        self.assertTrue(app.done)

    def test_only_what_moves_costs(self):
        app = self.app(FakeLive(snap(one("a"))))
        self.assertIsNotNone(app.beat(0))
        app.draw()
        self.assertEqual(app.draw(), "", "the same picture is not sent again")
        app = self.app(FakeLive(snap(one("a", "done"))))
        self.assertIsNone(app.beat(0), "nobody works, nothing moves")
        app = self.app(FakeLive(snap(one("a"))))
        app.focused = False
        self.assertGreater(app.beat(0), 4)


if __name__ == "__main__":
    unittest.main()
