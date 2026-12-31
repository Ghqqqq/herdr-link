"""Herdr 0.9.5, 120 columns. Only the relevant rows, with invented user data."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import engine
import herdr
import prompts
from daily_cases import captured, editor, scripted
from inbox import Inbox
from launch_cases import inputs
from run_worker import NEW, TID, fixture
from startup_timeline import Timeline
from trust_screens import trust_screen


def forms(name):
    path = HERE / "prompt_screens/forms" / (name + ".json")
    return {k: "\n".join(rows) for k, rows in json.loads(path.read_bytes()).items()}


AGY = forms("agy-1.6.7")
CODEX = forms("codex-0.180.0")
FOLDER = "/example/garden"
PANEL = "\x1b[48;2;53;54;64m"
FOCUS = "\x1b[48;2;99;168;248m"
INVERSE = "\x1b[7m"


def screen(raw):
    return prompts.Screen(herdr.parser_text(raw), raw, 120, 40, False)


def hints(raw, change=str.lower):
    rows = herdr.parser_text(raw).splitlines()
    for i, row in enumerate(rows):
        if "↑/↓" in row or row.startswith("  esc "):
            rows[i] = change(row)
    return "\n".join(rows)


def completion(name):
    raw = captured("agy", name + "-typed")
    return raw.replace("Navigate", "navigate").replace("Select · ", "select · ").replace("Complete", "complete")


class Forms(unittest.TestCase):
    def test_trust(self):
        for agent, raw in (("agy", AGY["trust"]), ("agy", AGY["trust"].replace("auto", "plan")),
                           ("codex", CODEX["trust"]), ("codex", CODEX["trust"].replace(
                               PANEL, "\x1b[48;2;0;7;22m").replace(FOCUS, "\x1b[48;2;3;0;7m"))):
            rows = raw.splitlines()
            # Repaint both rows, keeping the labels in their original order.
            if agent == "codex":
                second = "2. Back to Agent Command Center"
                first = "1. Trust and continue".ljust(len(second))
                rows[8], rows[9] = rows[9].replace(second, first), rows[8].replace(first, second)
            else:
                rows[8], rows[9] = (rows[9].replace("No, exit", "Yes, I trust this folder"),
                                    rows[8].replace("Yes, I trust this folder", "No, exit"))
            for selected, frame in enumerate((raw, "\n".join(rows)), 1):
                with self.subTest(agent=agent, selected=selected):
                    old = prompts.parse(agent, screen(trust_screen(agent, FOLDER, selected=selected)))
                    self.assertIsNotNone(old)
                    self.assertEqual(prompts.parse(agent, screen(frame)), old)
                    self.assertIsNone(prompts.parse(agent, screen(herdr.parser_text(frame))))
                    self.assertIsNone(prompts.parse(agent, screen("● File contents\n" + frame)))

    def test_one_highlight_on_the_cursor(self):
        old = trust_screen("codex")
        raw = CODEX["trust"]
        other = PANEL + "  2."
        cases = (old.replace("  2.", INVERSE + "  2."),
                 old.replace("  2.", "  " + FOCUS + "2."),
                 old.replace(INVERSE, "").replace("  2.", INVERSE + "  2."),
                 old.replace(INVERSE, INVERSE + "\x1b[0m"),
                 raw.replace(FOCUS, PANEL), raw.replace(FOCUS, ""),
                 raw.replace(other, FOCUS + "  2."), raw.replace(other, INVERSE + other),
                 raw.replace(other, "\x1b[48;2;1;2;3m  2."),
                 raw.replace("› 1.", "  1.").replace("  2.", "› 2."),
                 raw.replace("› 1.", "› " + PANEL + "1."),
                 raw.replace(PANEL + "  Folder access", FOCUS + "  Folder access"))
        for i, bad in enumerate(cases):
            with self.subTest(i=i):
                self.assertIsNone(prompts.parse("codex", screen(bad)))

    def test_full_launch(self):
        for agent, raw in (("agy", AGY["trust"]), ("codex", CODEX["trust"])):
            with self.subTest(agent=agent), fixture(real_worker=True) as (phone, server):
                replay = Timeline(server, phone.base, server.panes[TID], agent)
                folder = server.panes[TID]["cwd"]
                replay.frames = [dict(replay.frames[-1], at=0, ansi=raw.replace(FOLDER, folder))]
                replay.question = 0
                request = dict(kind=agent, ref=TID, access="full", text="first", nonce="new_folder")
                pending = phone.act("launch", "pending", **request)
                final = phone.outcome(pending["nonce"])
                self.assertEqual(final, phone.act("launch", **request))
                self.assertEqual(inputs(server), [["enter"], "\x1b[200~first\x1b[201~", ["enter"]])
                self.assertEqual([item["text"] for item in server.items[NEW]], ["first"])

    def test_no_launch_answer_for_another_folder_or_question(self):
        for agent, name in (("agy", "trust"), ("codex", "trust"), ("agy", "ask-command"), ("codex", "start")):
            raw = (AGY if agent == "agy" else CODEX)[name]
            with self.subTest(agent=agent, name=name), fixture(
                    real_worker=True, start_status="blocked", start_screen=raw) as (phone, server):
                nonce = phone.act("launch", "pending", kind=agent, access="full", text="first")["nonce"]
                phone.outcome(nonce, "delivered", "not_sent")
                self.assertFalse(inputs(server))

    def test_questions(self):
        self.assertEqual(prompts.composer("agy", screen(AGY["start"])), "")
        for name, count in (("ask-command", 4), ("ask-edit", 3)):
            view = screen(AGY[name])
            answer = prompts.parse("agy", view)
            self.assertEqual(answer.prompt["kind"], "approval")
            self.assertEqual(len(answer.prompt["options"]), count)
            self.assertFalse(prompts.page("agy", view))
            self.assertIsNone(prompts.navigation("agy", answer, view, command=True))
        hooks = prompts.parse("codex", screen(CODEX["start"]))
        self.assertEqual(hooks.prompt["kind"], "approval")
        self.assertIsNone(hooks.trust)
        self.assertEqual(prompts.parse("codex", screen(prompts.unfill(CODEX["choice"]))).state.mode, "folded")
        for name in ("permissions", "skills", "experimental", "hooks"):
            view = screen(CODEX[name])
            menu = prompts.parse("codex", view)
            self.assertTrue(prompts.navigation("codex", menu, view, command=True))
            self.assertEqual(menu and menu.prompt["kind"], "menu" if name in ("permissions", "skills") else None)

    def test_status_keys(self):
        raw = AGY["ask-edit"]
        self.assertEqual(prompts.parse("agy", screen(raw.replace("esc to cancel", "Esc to Cancel")
                                                    .replace("alt+[ agents", "Alt+[ Agents"))),
                         prompts.parse("agy", screen(raw)))
        model = AGY["permissions"].replace("auto · Gemini", "press up to edit queued messages  auto · Gemini")
        self.assertIsNotNone(prompts.parse("agy", screen(model)))
        self.assertIsNotNone(prompts.parse("agy", screen(AGY["resume"].replace("tab to cycle", "Tab to Cycle"))))
        self.assertEqual(prompts.draft("agy", screen(AGY["start"].replace("shift+tab to cycle", "Shift+Tab to Cycle"))), "")
        self.assertTrue(prompts.looks_open("agy", screen("F Full Diff")))
        self.assertTrue(prompts.looks_open("agy", screen(" ┃ Pick a file\n ┃ Esc to Dismiss\n" + AGY["start"])))

    def test_pages(self):
        # Only the binding text was recorded for these three.
        pages = dict(mcp=hints(captured("agy", "mcp-open")), skills=hints(captured("agy", "skills-open")),
                     agents=AGY["tasks"].replace("Tasks", "Agents").replace(
                         "←/→ page  enter view output  k kill task  x remove task from list",
                         "enter select / toggle  k kill active subagent  esc go back"))
        pages.update((name, AGY[name]) for name in
                     "model permissions resume tasks context usage settings help changelog".split())
        for name, raw in pages.items():
            for mode in ("auto", "plan"):
                with self.subTest(name=name, mode=mode):
                    view = screen(raw.replace("auto · Gemini", mode + " · Gemini").replace("auto\x1b", mode + "\x1b"))
                    self.assertTrue(prompts.page("agy", view))
                    self.assertTrue(prompts.looks_open("agy", view))
                    self.assertIsNone(prompts.draft("agy", view))
                    menu = prompts.parse("agy", view)
                    self.assertTrue(prompts.navigation("agy", menu, view))
                    self.assertTrue(prompts.navigation("agy", menu, view, command=True))
                    if name not in ("model", "permissions", "mcp", "resume"):
                        self.assertIsNone(menu)
                        continue
                    self.assertEqual(menu.prompt["kind"], "menu")
                    self.assertEqual(menu.actions["esc"][0].keys, ["esc"])
                    if name == "model":
                        self.assertEqual(len(menu.prompt["options"]), 7)
                        self.assertIn("←/→", menu.prompt["keys"])
                        self.assertEqual(engine.slider("agy", view), "high")
                        self.assertEqual(prompts.model_panel("agy", view)[0], "Switch Model")
                    if name == "resume":
                        self.assertEqual(menu.actions["next"][0].keys, ["right"])
                        self.assertEqual(menu.prompt["range"], "1-2 / 12")

    def test_hint_case_only(self):
        for command in ("model", "mcp", "permissions", "theme", "resume"):
            with self.subTest(command=command):
                old = herdr.parser_text(captured("agy", command + "-open"))
                menu = prompts.parse("agy", screen(old))
                self.assertIsNotNone(menu)
                self.assertEqual(prompts.parse("agy", screen(hints(old, str.swapcase))), menu)
        raw = AGY["model"]
        for bad in (raw.replace("go back", "confirm"), raw.replace("select", "approve"),
                    raw.replace("> Gemini", "  Gemini"), raw.replace("Gemini Neon · high", "unknown"),
                    raw + "\nEnter your password"):
            self.assertIsNone(prompts.parse("agy", screen(bad)))
        for bad in (AGY["trust"].replace("Accessing", "accessing"), AGY["trust"].replace("confirm", "allow"),
                    AGY["trust"].replace("Gemini", "gemini"), AGY["trust"].replace("No, exit", "No, Exit")):
            self.assertIsNone(prompts.parse("agy", screen(bad)))

    def test_completion(self):
        raw = completion("model")
        self.assertTrue(prompts.holds("agy", screen(raw.replace("esc to cancel", "Esc to Cancel")), "/model"))
        for mode in ("auto", "plan"):
            view = screen(raw.replace("auto", mode))
            self.assertTrue(prompts.holds("agy", view, "/model"))
            self.assertFalse(prompts.looks_open("agy", view))
            self.assertFalse(prompts.page("agy", view))
            self.assertFalse(prompts.holds("agy", view, "/mod"))
            self.assertFalse(prompts.holds("agy", screen(view.ansi.replace("complete", "open")), "/model"))

    def test_echo_is_not_a_page(self):
        for hint in ("Keyboard: ↑/↓ Navigate  ←/→ Effort  enter Select  esc Go Back",
                     "↑/↓ Navigate · esc Cancel", "↑/↓ Navigate · enter Confirm",
                     "↑/↓ Navigate · enter Select · tab Complete"):
            for line in (hint, hint.lower(), hint.upper()):
                history = "● Contents of notes.txt\n" + line + "\nauto · Gemini Neon · high"
                for raw in (history, history + "\n" + AGY["start"]):
                    view = screen(raw)
                    self.assertFalse(prompts.page("agy", view))
                    self.assertIsNone(prompts.parse("agy", view))
                    self.assertIsNone(prompts.navigation("agy", None, view))
                    if raw.endswith(AGY["start"]):
                        self.assertFalse(prompts.looks_open("agy", view))

    def test_phone_command(self):
        with scripted("agy") as (phone, server, effects, frames):
            for name in ("model", "settings", "changelog"):
                typed = completion(name) if name != "changelog" else editor("agy", "/changelog")
                frames.extend([("idle", typed), ("blocked", AGY[name]), ("idle", editor("agy"))])
                phone.act("send", text="/" + name)
                card = phone.wait_card(state="idle", menu=True)
                if name == "model":
                    prompt = card["prompt"]
                    self.assertEqual(prompt["kind"], "menu")
                    phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option="esc")
                else:
                    self.assertNotIn("prompt", card)
                    phone.act("answer", prompt=card["page"], fp=card["page"], option="esc")
                phone.wait_card(menu=None, state="idle")
                self.assertEqual(effects[-2:], [["enter"], ["esc"]])

    def test_effort_change(self):
        from run_engine import done, request, sources
        with scripted("agy") as (phone, server, effects, frames):
            sources(phone)
            adjusted = AGY["model"].replace("◉", "●").replace("○", "◉")
            frames.extend([("idle", completion("model")), ("blocked", AGY["model"]),
                           ("blocked", adjusted), ("idle", done("agy", "Gemini Neon · xhigh"))])
            result = phone.act("engine.set", **request(phone, effort="xhigh"))
            self.assertEqual(result["engine"]["effort"], "xhigh")
            self.assertEqual(effects[1:], [["enter"], ["right"], ["enter"]])
            # A binding in the transcript cannot authorize Return in a changed menu.
            changed = "● enter Select  esc Go Back\n" + AGY["model"].replace("select", "view")
            frames.extend([("idle", completion("model")), ("blocked", changed), ("idle", editor("agy"))])
            phone.act("engine.set", "unknown", "engine", **request(phone, effort="high"))
            self.assertEqual(effects[-2:], [["enter"], ["esc"]])

    def test_local_report(self):
        inbox = Inbox(None)
        inbox.live.set()
        pane = dict(terminal_id=TID, pane_id="p", kind="agy", agent_status="idle",
                    unsupported=False, launch_pending=False, completion_seq=None)
        session = inbox.sessions.for_pane(pane)
        session.health.versioned("1.6.7")
        def observe(raw):
            view = screen(raw)
            session.observe(pane, prompts.parse("agy", view), True, ("seen", 1, False), view)
            self.assertIsNone(session.warning())
        with patch("health.monotonic", return_value=0) as clock, patch("trouble._queue") as report:
            for name in ("settings", "tasks", "model", "ask-edit"):
                observe(AGY[name])
                clock.return_value += 12
                self.assertIsNone(session.warning())
            report.assert_not_called()
            changed = AGY["model"].replace("effort", "new binding")
            observe(changed)
            report.assert_not_called()
            clock.return_value += 12
            observe(changed)
            observe(changed)
            report.assert_called_once()
            row, = report.call_args.args
            self.assertEqual(row, dict(time=row["time"], kind="health", count=1, program="agy",
                                       version="1.6.7", ability="screen", stage="picker", names=[]))
            observe(AGY["model"])
            self.assertFalse(session.health.missing)


if __name__ == "__main__":
    unittest.main()
