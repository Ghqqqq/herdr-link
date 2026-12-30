"""Pure evidence checks and real v2 worker against a scripted Herdr only."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
import json
import re
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import arbiter
import engine
import engines
import feed
import herdr
import prompts
from daily_cases import captured, editor, scripted
from feed.agy import generation_model
from feeds import Feeds
from inbox import Inbox
from readers import Reader
from run_worker import Phone, TID, eventually, fixture, pair, pane, stamp
from trust_screens import trust_screen
from wire import Reject, action

AGY = """gemini-4-neon-high	Gemini Neon (High)
gemini-4-neon-xhigh	Gemini Neon (XHigh)
gemini-4-neon-low	Gemini Neon (Low)
gemini-4-neon-medium	Gemini Neon (Medium)
gemini-4-carbon-medium	Gemini Carbon (Medium)
gemini-4-carbon-high	Gemini Carbon (High)
gemini-pro-orchestrator	Orchestrator (Carbon)
"""
CODEX = [dict(slug="gpt-6.3-astra", display_name="GPT-6.3-Astra", visibility="list",
              default_reasoning_level="medium", supported_reasoning_levels=[
                  dict(effort=x) for x in ["high", "medium", "low", "xhigh", "max", "persistent"]])]


def codex_list():
    second = dict(CODEX[0], slug="gpt-6.2-astra", display_name="GPT-6.2-Astra",
                  default_reasoning_level="low", supported_reasoning_levels=[
                      dict(effort=x) for x in ("low", "medium", "high", "xhigh", "max", "ultra")])
    return dict(models=CODEX + [second])


def sources(phone):
    path = phone.base / ".custom/models_cache.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(codex_list()))
    agy = phone.base / ".local/bin/agy"
    agy.parent.mkdir(parents=True, exist_ok=True)
    agy.write_text("#!/bin/sh\n[ \"$*\" = models ] || exit 1\ncat <<'EOF'\n" + AGY + "EOF\n")
    agy.chmod(0o700)


def request(phone, **fields):
    card = phone.cards[TID]
    return dict(dict(agent=card["agent"], key=card["key"]), **fields)


def opened(agent):
    return [("idle", captured(agent, "model-typed")), ("blocked", captured(agent, "model-open"))]


def lab(agent, name):
    rows = json.loads((HERE / "prompt_screens/engine" / (agent + ".json")).read_bytes())
    return "\n".join(rows[name])


def wide(name):
    return lab("claude", "wide-" + name)


MID = {name: (data["status"], "\n".join(data["rows"])) for name, data in json.loads(
    (HERE / "prompt_screens/engine/claude-midturn.json").read_bytes()).items()}
EFFORT = [MID[name] for name in ("midturn-typed", "midturn-model", "mid-adjusted", "mid-set")]
MODEL = "\x1b[200~/model\x1b[201~"
HIGH = dict(model="haiku", label="Haiku 5.5", effort="high")
PERMISSION = json.loads((HERE / "prompt_screens/real/claude-bash.json").read_bytes())["ansi"]
SOLID = {name: "\n".join(rows) for name, rows in json.loads(
    (HERE / "prompt_screens/engine/claude-solid.json").read_bytes()).items()}
NOTES = {name: "\n".join(rows) for name, rows in json.loads(
    (HERE / "prompt_screens/engine/claude-notes.json").read_bytes()).items()}
PING = "Reply with only the word PING."


def solid_view(raw):
    text = herdr.parser_text(raw)
    return prompts.Screen(text, raw, max(map(len, text.splitlines())), len(text.splitlines()), False)


def overline(raw):
    rows = raw.splitlines()
    top = next(i for i, row in enumerate(rows[1:], 1) if herdr.parser_text(row).startswith("────"))
    return "\n".join([rows[0].replace("─", "▔"), *rows[1:top]]).rstrip()


def mid_screen(name):
    raw = MID[name][1]
    return prompts.Screen(herdr.parser_text(raw), raw, 120, 40, False)


def claude_frames(*steps):
    return [("idle", captured("claude", "model-typed"))] + [("blocked", wide(step)) for step in steps]


def fresh():
    # Synthetic start box, with the real effort badge and editor.
    return "\n".join(["╭─── Claude Code v2.1.354 ─────────────╮", "│   Welcome        │ Tips              │",
                      "│   Opus 5.6 · Max │ Fable 5.2 · news  │", "╰──────────────────────────────────────╯",
                      *wide("13-after-s").splitlines()[-5:]])


def second_model():
    return [("idle", captured("codex", "model-typed")),
            ("blocked", lab("codex", "model-1")), ("blocked", lab("codex", "model-2"))]


def done(agent, note):
    if agent == "codex":
        return editor(agent).replace("  ? for shortcuts", "  " + note + " · ~\n  ? for shortcuts")
    if agent == "agy":
        return editor(agent).replace("Gemini Neon · high", note)
    return "  ⎿  " + note + "\n\n" + editor(agent)


def answer_and_send(phone, prompt, send):
    # The queued send can finish during the answer's confirmation window.
    answer = phone.issue("answer", prompt=prompt["id"], fp=prompt["fp"], option="1")
    replies = {r["nonce"]: (r["status"], r["code"]) for r in (phone.get("result"), phone.get("result"))}
    assert replies == {answer: ("delivered", ""), send: ("delivered", "")}, replies


class Evidence(unittest.TestCase):
    def test_solid_panels(self):
        for name, raw in SOLID.items():
            if name.startswith(("editor", "mid-typed", "mid-set", "late-closed")):
                continue
            with self.subTest(name=name):
                view = solid_view(raw)
                # The same panel with the former upper rail and no lower editor.
                old = solid_view(overline(raw) if name.startswith(("mid-", "late-")) else
                                 raw.replace("─", "▔", len(view.text.splitlines()[0])))
                parsed = prompts.parse("claude", view)
                self.assertEqual(parsed, prompts.parse("claude", old))
                self.assertEqual(prompts.page("claude", view), not name.startswith("mid-switch"))
                self.assertEqual(prompts.model_panel("claude", view), prompts.model_panel("claude", old))
                self.assertEqual(engine.slider("claude", view), engine.slider("claude", old))
                self.assertEqual(prompts.navigation("claude", parsed, view, command=True),
                                 prompts.navigation("claude", parsed, old, command=True))
                if "model" in name or name.startswith(("theme", "mcp")) or name == "permissions":
                    self.assertEqual(parsed.prompt["kind"], "menu")
                if "model" in name:
                    self.assertTrue(prompts.model_panel("claude", view))
                    self.assertEqual(parsed.state.focus, "4" if "-up" in name else "5")
                    self.assertIn("s", parsed.prompt["keys"])
                if name.startswith("mid-switch"):
                    self.assertEqual(parsed.switch_model, "Sonnet 5.6")
                    self.assertIsNone(prompts.navigation("claude", parsed, view, command=True))
                self.assertTrue(prompts.looks_open("claude", view))
                self.assertFalse(prompts.elsewhere("claude", view))
                self.assertFalse(prompts.away("claude", view))
                self.assertFalse(prompts.framed("claude", view))
                self.assertFalse(prompts.clear("claude", view))
                self.assertFalse(prompts.safe_to_paste("claude", view))
                self.assertIsNone(prompts.draft("claude", view))
                self.assertIsNone(prompts.composer("claude", view))
                self.assertFalse(engine.screen("claude", view))

    def test_solid_notices(self):
        for suffix in ("", "-147"):
            typed = solid_view(SOLID["mid-typed" + suffix])
            self.assertTrue(prompts.holds("claude", typed, "/model"))
            self.assertTrue(prompts.claude_model_command(typed))
            self.assertFalse(prompts.looks_open("claude", typed))
            for name in ("mid-set", "late-closed"):
                view = solid_view(SOLID[name + suffix])
                self.assertEqual(prompts.composer("claude", view), "")
                self.assertTrue(prompts.clear("claude", view))
                self.assertFalse(prompts.looks_open("claude", view))
                expected = dict(model="haiku", label="Haiku 5.5")
                if name == "mid-set" and suffix:
                    expected["effort"] = "xhigh"
                self.assertEqual(engine.screen("claude", view), expected)
                if name == "late-closed":
                    self.assertFalse(engine.screen("claude", view, saving=True))
        # A partly printed version is not a known model. A misplaced
        # notification or unrelated controls must not count as a toast.
        rows = SOLID["mid-set"].splitlines()
        for notice in ("Set model to Haiku 5…", "Settings dialog dismissed", "Kept model as Hai…"):
            view = solid_view("\n".join(rows[:-1] + [notice.rjust(58)]))
            self.assertEqual(prompts.draft("claude", view), "")
            self.assertFalse(engine.screen("claude", view))
        for notice in (" " + rows[-1], "  enter to confirm · esc to cancel"):
            view = solid_view("\n".join(rows[:-1] + [notice]))
            self.assertIsNone(prompts.draft("claude", view))
            self.assertFalse(engine.screen("claude", view))

    def test_solid_transcript(self):
        for name in ("model", "model-60", "mid-switch", "mid-model-147", "help-60"):
            raw = SOLID[name]
            picture = herdr.parser_text(raw)
            for prefix in (raw, picture, " ```\n" + picture + "\n ```",
                           "\n".join("> " + row for row in picture.splitlines())):
                for ready in ("editor-60", "mid-set-147", "mid-end", "unread-2"):
                    with self.subTest(name=name, ready=ready):
                        editor_rows = SOLID[ready] if ready in SOLID else MID[ready][1]
                        view = solid_view(prefix + "\n\n" + editor_rows)
                        self.assertIsNone(prompts.parse("claude", view))
                        self.assertIsNone(prompts.model_panel("claude", view))
                        self.assertFalse(prompts.page("claude", view))
                        self.assertFalse(prompts.looks_open("claude", view))
                        self.assertTrue(prompts.clear("claude", view))
                        self.assertEqual(prompts.draft("claude", view), "")
                        self.assertIsNone(engine.slider("claude", view))
        for name in ("model", "mid-model", "mid-switch"):
            raw = SOLID[name]
            rail = herdr.parser_text(raw).splitlines()[0]
            weak_frames = [herdr.parser_text(raw), raw.replace("\x1b[1m", ""),
                           raw.replace("\x1b[38;2;168;168;168m", ""), raw.replace(rail, "─"*12, 1)]
            if name.startswith("mid-"):
                weak_frames.append(raw.replace("❯\xa0", "❯\xa0local"))
            for weak in weak_frames:
                view = solid_view(weak)
                self.assertIsNone(prompts.parse("claude", view))
                self.assertIsNone(prompts.model_panel("claude", view))
                self.assertIsNone(prompts.draft("claude", view))
                self.assertTrue(prompts.looks_open("claude", view))
                self.assertFalse(prompts.safe_to_paste("claude", view))

    def test_narrow_model_command(self):
        for width in (48, 64, 90):
            view = mid_screen(f"narrow-{width}")
            self.assertTrue(prompts.holds("claude", view, "/model"))
            self.assertTrue(prompts.claude_model_command(view))
        narrow = MID["narrow-48"][1]
        for raw in (narrow.replace("Switch ", "Plugin "),
                    narrow.replace("Haiku 5.5)", "Fugato…)"),
                    narrow.replace(" " * 23 + "\x1b", " " * 22 + "\x1b"),
                    "  ❯ /model             Switch model (currently Haiku 5.5)\n" + editor("claude", "/model"),
                    MID["narrow-90"][1].replace("─" * 90, "\n" + "─" * 90, 1)):
            view = prompts.Screen(herdr.parser_text(raw), raw, 120, 42, False)
            self.assertTrue(prompts.holds("claude", view, "/model"))
            self.assertFalse(prompts.claude_model_command(view))

    def test_midturn(self):
        for name, expected in (("unread-1", {}), ("unread-2", {}), ("mid-set", HIGH),
                               ("mid-end", {}), ("mid-switched", dict(model="sonnet", label="Sonnet 5.6"))):
            view = mid_screen(name)
            self.assertEqual(prompts.composer("claude", view), "", name)
            self.assertEqual(prompts.draft("claude", view), "", name)
            self.assertFalse(prompts.looks_open("claude", view), name)
            self.assertEqual(engine.screen("claude", view), expected, name)
        typed = mid_screen("midturn-typed")
        self.assertTrue(prompts.holds("claude", typed, "/model"))
        self.assertTrue(prompts.claude_model_command(typed))
        self.assertIsNone(prompts.composer("claude", typed))
        for name, focus, effort in (("midturn-model", "5", "medium"), ("mid-adjusted", "5", "high"),
                                    ("mid-sonnet", "4", "high")):
            view = mid_screen(name)
            menu = prompts.parse("claude", view)
            self.assertEqual(menu.prompt["title"], "Select model")
            self.assertEqual(menu.state.focus, focus)
            self.assertEqual(engine.slider("claude", view), effort)
            self.assertFalse(engine.screen("claude", view))
        switch = prompts.parse("claude", mid_screen("mid-switch"))
        self.assertEqual(switch.switch_model, "Sonnet 5.6")
        self.assertEqual(switch.state.focus, "1")
        self.assertEqual(switch.actions["1"], [prompts.Step(keys=["enter"])])

    def test_old_conversations(self):
        """/resume is a list that the phone can answer, in the new rails as well, wide and narrow."""
        for name, count in (("resume", 12), ("resume-60", 8)):
            number = iter(range(100, 200))
            view = solid_view(re.sub("PONG-ONE", lambda _: f"PONG-{next(number)}", SOLID[name]))
            parsed = prompts.parse("claude", view)
            self.assertEqual((parsed.prompt["kind"], parsed.prompt["title"]), ("menu", "Resume session"), name)
            self.assertEqual(len(parsed.menu_rows), count, name)
            self.assertTrue(parsed.prompt["more"])
            self.assertEqual([step.keys for step in parsed.actions["2"][:2]], [["down"], ["enter"]])
            # Only the two sessions with identical titles and notes are withheld.
            duplicate = prompts.parse("claude", solid_view(SOLID[name]))
            visible = [str(i) for i in range(1, count + 1) if i not in (7, 8)]
            self.assertEqual([o["id"] for o in duplicate.prompt["options"]], visible, name)
            self.assertEqual(set(duplicate.actions), {*visible, "esc", "next"}, name)
            self.assertEqual(duplicate.prompt["flip"], ["next"], name)

    def test_midturn_notice_position(self):
        text = mid_screen("mid-set").text
        for other in (text.replace("    Set model", "   Set model"), text.replace("only with", "only   if"),
                      text.replace("high effort", "high effort\n")):
            self.assertFalse(engine.screen("claude", prompts.Screen(other, "", 120, 41, False)))

    def test_claude_levels(self):
        def read(name):
            raw = wide(name)
            view = prompts.Screen(herdr.parser_text(raw), raw, 147, 42, False)
            self.assertTrue(prompts.model_panel("claude", view))
            self.assertFalse(engine.screen("claude", view))
            return prompts.parse("claude", view), engine.slider("claude", view)

        for names, levels in ((["1-open", "2-left", "3-left"], ["xhigh", "high", "medium"]),
                              (["9-back-on-opus", "10-lowest", "11-highest", "12-one-less"],
                               ["medium", "low", "max", "xhigh"])):
            first, _ = read(names[0])
            seen = set()
            for name, level in zip(names, levels):
                menu, actual = read(name)
                self.assertEqual(actual, level)
                self.assertEqual((menu.base, menu.menu_rows, menu.state), (first.base, first.menu_rows, first.state))
                self.assertNotIn(menu.prompt["fp"], seen)
                seen.add(menu.prompt["fp"])

    def test_claude_cache_warning(self):
        text = herdr.parser_text(wide("5-after-s"))
        def parse(raw):
            return prompts.parse("claude", prompts.Screen(raw, "", 147, 42, False))
        prompt = parse(text)
        self.assertEqual(prompt.switch_model, "Fable 5.2")
        self.assertEqual(prompt.prompt["kind"], "choice")
        self.assertEqual(prompt.actions["1"], [prompts.Step(keys=["enter"])])
        for bad in (text.replace("Fable", "Opus", 1), text.replace("No, go back", "Allow once"),
                    text.replace("enter to confirm", "enter to save"), text.replace("Yes,", "[x] Yes,"),
                    text.replace("cached", "shared"), text.replace("❯", " ")):
            self.assertIsNone(parse(bad))

    def test_claude_badge(self):
        def status(raw):
            return engine.screen("claude", prompts.Screen(herdr.parser_text(raw), raw, 147, 42, False))
        self.assertEqual(status(fresh()), dict(model="opus", label="Opus 5.6", effort="xhigh"))
        self.assertEqual(status(fresh().replace("Opus 5.6", "Other")), dict(effort="xhigh"))
        self.assertEqual(status(fresh().replace("╯", "╯\n❯ a message")), dict(effort="xhigh"))
        self.assertEqual(status("▝▜██████▀  Haiku 5.5 · Plan\n ▝▝   ▝▝   ~\n" + editor("claude"))["model"], "haiku")
        wrapped = herdr.parser_text(wide("7-switched")).replace("with medium effort", "with\n     medium effort")
        self.assertEqual(status(wrapped), dict(model="fable", label="Fable 5.2", effort="medium"))
        for raw in (lab("claude", "editor-called-draft"), wide("16-effort-command"), wide("17-after-esc"),
                    editor("claude", "◉ xhigh · /effort")):
            self.assertFalse(status(raw))

    def test_catalog(self):
        entries = engine.codex_models(dict(models=CODEX + [dict(CODEX[0], visibility="hide"),
                                                          dict(CODEX[0], slug="unsafe; run")]))
        self.assertEqual(entries[0]["efforts"], ["low", "medium", "high", "xhigh", "max", "persistent"])
        self.assertEqual(len(entries), 1)
        entries = engine.agy_models(AGY + "gemini-4-carbon-low\tGemini Carbon (XHigh)\n")
        self.assertEqual(entries[0]["efforts"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(entries[1]["efforts"], ["medium", "high"])
        self.assertEqual(entries[2]["efforts"], [])
        self.assertEqual(engine.switches("agy", entries, dict(model="gemini-4-neon")),
                         ["--model", "gemini-4-neon"])
        self.assertEqual(engine.switches("agy", entries, dict(effort="high")), ["--effort", "high"])
        self.assertEqual(engine.switches("agy", entries, dict(model="gemini-pro-orchestrator")),
                         ["--model", "gemini-pro-orchestrator"])
        with self.assertRaises(Reject):
            engine.switches("agy", entries, dict(model="gemini-pro-orchestrator", effort="low"))

    def test_every_launch_pair(self):
        for kind, rows in (("claude", engine.claude_models()), ("codex", engine.codex_models(codex_list())),
                           ("agy", engine.agy_models(AGY))):
            levels = {r["model"]: r["efforts"] for r in rows}
            efforts = sorted({e for values in levels.values() for e in values})
            choices = [{}, *(dict(model=m) for m in levels), *(dict(effort=e) for e in efforts),
                       *(dict(model=m, effort=e) for m in levels for e in levels[m])]
            for saved in choices:
                for chosen in choices:
                    with self.subTest(kind=kind, saved=saved, chosen=chosen):
                        used = engine.resolve(rows, chosen, saved)
                        args = engine.switches(kind, rows, used)
                        model, effort = used.get("model"), used.get("effort")
                        if model:
                            self.assertIn(model, levels)
                            self.assertEqual(args[:2], ["-m" if kind == "codex" else "--model", model])
                        if effort:
                            self.assertTrue(all(effort in values for m, values in levels.items() if not model or m == model))
                            self.assertEqual(args[-2:], ["-c", f'model_reasoning_effort="{effort}"']
                                             if kind == "codex" else ["--effort", effort])
                        wanted = saved | chosen
                        if "model" in wanted:
                            if "effort" not in wanted or wanted["effort"] in levels[wanted["model"]]:
                                self.assertEqual(used, wanted)
                            elif "model" in chosen:
                                self.assertEqual(model, chosen["model"])
                            else:
                                self.assertEqual(model, saved["model"], "Never another model for the sake of a level")
                                if "effort" in chosen:
                                    lower = [e for e in engine.LEVELS[:engine.LEVELS.index(chosen["effort"])] if e in levels[model]]
                                    self.assertEqual(effort, lower[-1] if lower else None)
            for model in levels:
                for effort in set(efforts)-set(levels[model]):
                    with self.assertRaises(Reject):
                        engine.resolve(rows, dict(model=model, effort=effort), {})

    def test_wire(self):
        data = dict(type="engine.set", nonce="test_nonce", agent="agy", id=TID, key="key")
        for change in ({}, dict(effort=None), dict(model=""), dict(model="--flags"), dict(model="a;ls"),
                       dict(kind="agy", effort="low"), dict(agent="shell", effort="high")):
            with self.assertRaises(Reject):
                action(dict(data, **change))
        self.assertNotIn("ignored", action(dict(data, effort="high", ignored=True)))

    def test_record(self):
        self.assertEqual(engine.record("codex", dict(type="turn_context",
                         payload=dict(model="gpt-6.3-astra", effort="high"))),
                         dict(label="GPT-6.3 Astra", model="gpt-6.3-astra", effort="high"))
        for row in (dict(type="user", message=dict(model="claude-opus-5-6")),
                    dict(type="assistant", message=dict(model="claude-opus-5-6"), isSidechain=True)):
            self.assertFalse(engine.record("claude", row))
        self.assertEqual(engine.record("claude", dict(type="user", message=dict(content=(
            "<local-command-stdout>Set effort level to high (this session only)</local-command-stdout>")))),
            dict(effort="high"))

    def test_agy_blob(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.assertFalse(generation_model(db))
        db.execute("create table gen_metadata(idx integer primary key, data blob)")
        label = b"Gemini Neon (High)"
        meta = b"\xaa\x01" + bytes([len(label)]) + label
        db.execute("insert into gen_metadata values(1,?)", (b"\x0a" + bytes([len(meta)]) + meta,))
        self.assertEqual(generation_model(db), dict(model="gemini-4-neon", label="Gemini Neon", effort="high"))
        db.execute("insert into gen_metadata values(2,?)", (b"\xff",))
        self.assertFalse(generation_model(db))

    def test_screen(self):
        for agent, note, model in (("claude", "Set model to Opus 5.6", "opus"),
                                   ("codex", "GPT-6.3 Astra xhigh fast", "gpt-6.3-astra"),
                                   ("agy", "Gemini Carbon · high", "gemini-4-carbon")):
            raw = done(agent, note)
            view = prompts.Screen(herdr.parser_text(raw), raw, 148, 42, False)
            self.assertEqual(engine.screen(agent, view)["model"], model)
            view.scrolled = True
            self.assertFalse(engine.screen(agent, view))
            if agent != "agy":
                raw = editor(agent, note)
                self.assertFalse(engine.screen(agent, prompts.Screen(herdr.parser_text(raw), raw, 148, 42, False)))


class ColdList(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # No background readers or feed.open. Use the actual card and resolver.
        worker = SimpleNamespace(serial=1, lock=lambda *_: asyncio.Lock(), io=asyncio.to_thread,
                                 slow=asyncio.to_thread, crews=SimpleNamespace(counts=lambda _: None))
        worker.feeds, worker.inbox, worker.engines = Feeds(worker), Inbox(worker), engines.Engines(worker)
        self.worker = worker
        worker.inbox.live.set()
        worker.inbox.panes = herdr._panes(dict(panes=[pane(TID, "claude", "done")]))
        self.p = worker.inbox.panes[TID]
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(engines, "roots", return_value=feed.Roots([home], [], [], home)))
        log = home / "projects/example" / (TID + ".jsonl")
        self.log = log
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps(dict(type="assistant", sessionId=TID, effort="high",
                                       message=dict(model="claude-opus-5-6"))) + "\n")

    def test_midturn_evidence(self):
        w, p = self.worker, self.p
        p["agent_status"] = "working"
        reader = w.feeds.cache[TID] = Reader(p, None)
        reader.handle = feed.open_feed("claude", p["agent_session"], "", engines.roots())
        self.addCleanup(reader.close)

        def append(row):
            with self.log.open("a") as out:
                print(json.dumps(dict(row, sessionId=TID)), file=out)
            w.feeds.project(TID, reader, *reader.read(p, None))
            card = w.inbox.card(TID, p)
            self.assertNotIn("_engine_source", card)
            return card["engine"]

        row = dict(type="assistant", turnId="first", effort="medium",
                   message=dict(model="claude-haiku-5-5", content="working"))
        old = dict(HIGH, effort="medium")
        self.assertEqual(append(row), old)
        w.inbox.note_engine(p, HIGH)
        self.assertEqual(append(dict(row, effort="high")), HIGH)
        short = dict(type="user", message=dict(content=(
            "<local-command-stdout>Set model to Haiku 5.5 for this session only</local-command-stdout>")))
        self.assertEqual(append(short), HIGH)
        self.assertEqual(append(row), HIGH)
        # The local command counts, even though the next assistant rows
        # continue to report the settings from the start of the turn.
        local = dict(type="user", turnId="first", message=dict(content=(
            "<local-command-stdout>Set effort level to low</local-command-stdout>")))
        self.assertEqual(append(local), dict(HIGH, effort="low"))
        self.assertEqual(append(row), dict(HIGH, effort="low"))
        w.inbox.note_engine(p, dict(model="sonnet", label="Sonnet 5.6", effort="high"))
        p["agent_status"] = "done"
        self.assertEqual(append(row), dict(model="sonnet", label="Sonnet 5.6", effort="high"))
        self.assertEqual(append(dict(row, turnId="second")), old)
        # Without turnId, a new run followed by a fresh record also counts.
        row.pop("turnId")
        p["agent_status"] = "working"
        self.assertEqual(append(row), old)
        w.inbox.note_engine(p, HIGH)
        p["agent_status"] = "done"
        self.assertEqual(append(row), HIGH)
        w.crews.refresh = asyncio.Event()
        w.inbox.apply(herdr._panes(dict(panes=[pane(TID, "claude", "working")])), set())
        p = w.inbox.panes[TID]
        self.assertEqual(w.inbox.engine(p), HIGH)
        self.assertEqual(append(row), old)

    async def test_current_before_feed(self):
        w = self.worker
        self.assertEqual(w.inbox.card(TID, self.p)["feed"], "none")
        with patch.object(feed, "latest_engine", wraps=feed.latest_engine) as lookup:
            await w.engines.list(dict(kind="claude"), "start", 1)
            lookup.assert_not_called()
            reply = await w.engines.list(dict(id=TID), "current", 1)
            self.assertEqual(reply["current"], dict(model="opus", label="Opus 5.6", effort="high"))
            self.assertEqual(w.inbox.card(TID, self.p)["engine"], reply["current"])
            self.assertFalse(w.feeds.cache)
            await w.engines.list(dict(id=TID), "again", 1)
            lookup.assert_called_once()

    async def test_lagging_command_after_verification(self):
        w, p = self.worker, self.p
        p["agent_status"] = "working"
        card = {}
        medium = dict(HIGH, effort="medium")
        op = engines.Change(w, dict(type="engine.set", id=TID, key=herdr.recipient(p),
                                    nonce="verified", agent="claude", effort="high"))
        op.committed_at = 2000
        def publish(offset, at, value, command):
            card.update(engine=value, _engine_source=SimpleNamespace(
                offset=offset, turn="one", command=value if command else None, at=at))
            return w.inbox.engine(p)
        with patch.object(w.feeds, "summary", return_value=card):
            await op.confirm_change(p, mid_screen("mid-set"), "haiku")
            self.assertEqual(op.observed, HIGH)
            self.assertEqual(publish(1, 1000, medium, True), HIGH)
            self.assertEqual(publish(2, 3000, medium, False), HIGH)
            self.assertEqual(publish(3, 2000, medium, True), HIGH)
            self.assertEqual(publish(4, 4000, medium, True), medium)
            self.assertEqual(publish(5, 3500, HIGH, True), medium)

    async def test_current_keeps_screen_and_queue(self):
        w = self.worker
        w.inbox.note_engine(self.p, dict(effort="low"))
        w.engines.waiting[TID] = SimpleNamespace(matches=lambda _: True, data=dict(model="fable"))
        reply = await w.engines.list(dict(id=TID), "current", 1)
        self.assertEqual(reply["current"], dict(model="opus", label="Opus 5.6", effort="low",
                                               next=dict(model="fable")))
        w.engines.waiting.clear()
        self.assertNotIn("next", w.inbox.engine(self.p))

    async def test_replaced_during_lookup(self):
        async def change(fn, *args):
            self.worker.inbox.panes[TID] = dict(self.p, agent_session=None)
            return fn(*args)
        self.worker.slow = change
        with self.assertRaisesRegex(Reject, "changed"):
            await self.worker.engines.list(dict(id=TID), "current", 1)
        self.assertFalse(self.worker.inbox.footers)


class Worker(unittest.TestCase):
    def test_solid_midturn(self):
        for suffix, effort in (("", "high"), ("-147", "xhigh")):
            with self.subTest(effort=effort), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=SOLID["editor"])
                frames.extend(("working", SOLID[name + suffix]) for name in
                              ("mid-typed", "mid-model", "mid-model-right", "mid-set"))
                keys = [MODEL, ["enter"], ["right"], "s"]
                if not suffix:
                    # The 60-column notice ends before "effort". Re-open,
                    # verify the saved slider and retire this picker too.
                    frames.extend(("working", SOLID[name]) for name in
                                  ("mid-typed", "mid-model-right", "late-closed"))
                    keys.extend([MODEL, ["enter"], ["esc"]])
                key = phone.issue("engine.set", **request(phone, effort=effort))
                self.assertEqual(phone.outcome(key, timeout=6)["engine"], dict(HIGH, effort=effort))
                self.assertEqual(effects, keys)
                phone.wait_card(state="working", engine=dict(HIGH, effort=effort))

    def test_solid_idle_and_turn_end(self):
        for status, opened, adjusted in (("idle", "model", "model"), ("idle", "model-60", "model-60"),
                                         ("working", "mid-model", "late-model")):
            with self.subTest(opened=opened), scripted("claude") as (phone, server, effects, frames):
                server.change(status=status, text=SOLID["editor"])
                high = SOLID[adjusted].replace("◐", "●").replace("Medium effort (default)", "High effort")
                frames.extend([(status, SOLID["mid-typed"]), (status, SOLID[opened]), ("done", high),
                               ("done", done("claude", "Set model to Haiku 5.5 with high effort"))])
                result = phone.act("engine.set", **request(phone, effort="high"))
                self.assertEqual(result["engine"], HIGH)
                self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_solid_switch(self):
        for suffix in ("", "-147"):
            with self.subTest(suffix=suffix), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=SOLID["editor"])
                frames.extend(("working", SOLID[name + suffix]) for name in
                              ("mid-typed", "mid-model-right", "mid-model-up", "mid-switch"))
                frames.append(MID["mid-switched"])
                result = phone.act("engine.set", **request(phone, model="sonnet"))
                self.assertEqual(result["engine"], dict(model="sonnet", label="Sonnet 5.6"))
                self.assertEqual(effects, [MODEL, ["enter"], ["up"], "s", ["enter"]])

    def test_solid_owns_input(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=SOLID["mid-model"])
            menu = phone.wait_card(state="needs_you")["prompt"]
            for text in ("after", "/model"):
                phone.act("send", "rejected", "prompt_pending", text=text)
            phone.act("engine.set", "queued", **request(phone, effort="high"))
            server.change(status="working", text=SOLID["mid-switch"])
            phone.act("answer", "rejected", "prompt_changed", prompt=menu["id"], fp=menu["fp"], option="esc")
            phone.act("send", "rejected", "prompt_pending", text="no")
            self.assertFalse(effects)

    def test_solid_close_page(self):
        for status, name in (("idle", "help"), ("idle", "effort-60"), ("working", "help-60")):
            with self.subTest(status=status, name=name), scripted("claude") as (phone, server, effects, frames):
                command = "/" + name.split("-")[0]
                panel = SOLID[name]
                if status == "working":
                    panel += "\n\n" + "\n".join(SOLID["mid-model"].splitlines()[-4:])
                server.change(status=status, text=SOLID["editor-60"])
                frames.extend([(status, editor("claude", command)), (status, panel)])
                phone.act("send", text=command)
                token = phone.wait_card(state=status, menu=True)["page"]
                frames.append((status, SOLID["editor-60"]))
                phone.act("answer", prompt=token, fp=token, option="esc")
                phone.wait_card(menu=None, page=None, state=status)
                self.assertEqual(effects, ["\x1b[200~" + command + "\x1b[201~", ["enter"], ["esc"]])

    def test_solid_foreign_picker(self):
        for status, name in (("idle", "model"), ("working", "mid-model")):
            with scripted("claude") as (phone, server, effects, frames):
                server.change(status=status, text=SOLID["editor"])
                frames.append((status, SOLID[name]))
                phone.act("engine.set", "unknown", "prompt_pending", **request(phone, effort="high"))
                self.assertEqual(effects, [MODEL])

    def test_solid_stalled_save(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=SOLID["editor"])
            frames.extend([("working", SOLID["mid-typed"]), ("working", SOLID["mid-model-right"]),
                           ("done", SOLID["late-model"]), ("done", SOLID["late-closed"])])
            nonce = phone.issue("engine.set", **request(phone, effort="high"))
            phone.outcome(nonce, "unknown", "unavailable", timeout=5)
            self.assertEqual(effects, [MODEL, ["enter"], "s", ["esc"]])

    def test_picker_cleanup_both_layouts(self):
        for status in ("idle", "working"):
            for solid in (False, True):
                with self.subTest(status=status, solid=solid), scripted("claude") as (phone, server, effects, frames):
                    picker = SOLID["mid-model" if status == "working" else "model"] if solid else EFFORT[1][1]
                    odd = picker.replace("5. ", "x. ")
                    self.assertIsNone(prompts.parse("claude", solid_view(odd)))
                    self.assertTrue(prompts.model_panel("claude", solid_view(odd)))
                    server.change(status=status, text=SOLID["editor"])
                    frames.extend([(status, SOLID["mid-typed"]), (status, odd), (status, SOLID["editor"])])
                    phone.act("engine.set", "unknown", "prompt_changed", **request(phone, effort="high"))
                    self.assertEqual(effects, [MODEL, ["enter"], ["esc"]])
                    frames.extend([(status, editor("claude", "after")), (status, SOLID["editor"])])
                    phone.act("send", text="after")
                    self.assertEqual(effects[3:], ["\x1b[200~after\x1b[201~", ["enter"]])

    def test_late_picker_both_layouts(self):
        for status in ("idle", "working"):
            for solid in (False, True):
                with self.subTest(status=status, solid=solid), scripted("claude") as (phone, server, effects, frames):
                    picker = SOLID["late-model" if status == "working" else "model"] if solid else EFFORT[1][1]
                    server.change(status=status, text=SOLID["editor"])
                    frames.extend([(status, SOLID["mid-typed"]), (status, SOLID["editor"])])
                    nonce = phone.issue("engine.set", **request(phone, effort="high"))
                    eventually(lambda: len(effects) == 2)
                    time.sleep(3)
                    self.assertEqual(effects, [MODEL, ["enter"]])
                    frames.append(("done", SOLID["late-closed"]))
                    server.change(status="done" if solid else status, text=picker)
                    phone.outcome(nonce, "unknown", "unavailable")
                    self.assertEqual(effects, [MODEL, ["enter"], ["esc"]])
                    self.assertEqual(server.screens[TID], SOLID["late-closed"])

    def test_narrow_command_idle_and_working(self):
        for status in ("idle", "working"):
            for width in (48, 64, 90):
                with self.subTest(status=status, width=width), scripted("claude") as (phone, server, effects, frames):
                    server.change(status=status, text=editor("claude"))
                    frames.extend((status, text) for _, text in [MID[f"narrow-{width}"], *EFFORT[1:]])
                    result = phone.act("engine.set", **request(phone, effort="high"))
                    self.assertEqual(result["engine"], HIGH)
                    self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_clipped_command(self):
        raw = MID["narrow-48"][1].replace("Haiku 5.5)", "Haiku 5…")
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=editor("claude"))
            frames.extend([("working", raw), *EFFORT[1:]])
            self.assertEqual(phone.act("engine.set", **request(phone, effort="high"))["engine"], HIGH)
            self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_idle_command_needs_only_exact_draft(self):
        for raw in (editor("claude", "/model"), MID["narrow-48"][1].replace("Switch ", "Other ")):
            with scripted("claude") as (phone, server, effects, frames):
                frames.extend([("idle", raw), *EFFORT[1:]])
                self.assertEqual(phone.act("engine.set", **request(phone, effort="high"))["engine"], HIGH)
                self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_midturn_effort(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=MID["unread-1"][1])
            phone.wait_card(state="working")
            frames.extend(EFFORT)
            result = phone.act("engine.set", **request(phone, effort="high"))
            self.assertEqual(result["engine"], HIGH)
            self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])
            phone.wait_card(state="working", engine=HIGH)
            server.change(status="done", text=MID["mid-end"][1])
            phone.wait_card(state="done", engine=HIGH)

    def test_midturn_switch(self):
        for status in ("working", "blocked"):
            with self.subTest(status=status), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=MID["unread-1"][1])
                frames.extend([MID["midturn-typed"], MID["mid-adjusted"], MID["mid-sonnet"],
                               (status, MID["mid-switch"][1]), MID["mid-switched"]])
                result = phone.act("engine.set", **request(phone, model="sonnet"))
                self.assertEqual(effects, [MODEL, ["enter"], ["up"], "s", ["enter"]])
                self.assertEqual(result["engine"], dict(model="sonnet", label="Sonnet 5.6"))

    def test_queued_midturn(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=editor("claude", "mine"))
            old = phone.act("engine.set", "queued", **request(phone, effort="low"))
            new = phone.act("engine.set", "queued", **request(phone, effort="high"))
            phone.outcome(old["nonce"], "rejected", "replaced")
            server.change(status="working", text=editor("claude").replace("? for shortcuts", "esc to stop"))
            time.sleep(.5)
            self.assertFalse(effects)
            frames.extend(EFFORT)
            server.change(status="working", text=MID["unread-1"][1])
            self.assertEqual(phone.outcome(new["nonce"])["engine"], HIGH)
            self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_other_agents_wait_for_turn(self):
        for agent in ("codex", "agy"):
            with self.subTest(agent=agent), scripted(agent) as (phone, server, effects, frames):
                sources(phone)
                server.change(status="working", text=editor(agent))
                result = phone.act("engine.set", "queued", **request(phone, effort="low"))
                send = phone.issue("send", text="later")
                time.sleep(.5)
                self.assertFalse(effects)
                phone.send("outcome", nonces=[send])
                phone.outcome(send, "pending")
                server.panes.pop(TID)
                server.event("pane.closed", TID)
                phone.outcome(result["nonce"], "rejected", "gone")
                phone.outcome(send, "rejected", "gone")

    def test_expiry_behind_change(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            server.change(status="working", text=editor("codex"))
            change = phone.act("engine.set", "queued", **request(phone, effort="low"))
            for left in (-1, 180):
                made = stamp() - 43_200_000 + left
                send = phone.issue("send", text="later", madeAt=made)
                expired = phone.outcome(send, "rejected", "expired", timeout=.8)
                self.assertGreater(stamp() - made, 43_200_000)
                phone.send("outcome", nonces=[send, change["nonce"]])
                self.assertEqual(phone.outcome(send, "rejected", "expired"), expired)
                self.assertEqual(phone.outcome(change["nonce"], "queued"), change)
            self.assertFalse(effects)

    def test_queued_turn_end(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            server.change(status="working", text=editor("codex"))
            phone.wait_card(state="working")
            old = phone.act("engine.set", "queued", **request(phone, effort="high"))
            change = phone.act("engine.set", "queued",
                               **request(phone, model="gpt-6.2-astra", effort="low"))
            frames.extend(second_model() + [("blocked", lab("codex", "effort-of-second")),
                                            ("idle", done("codex", "GPT-6.2 Astra low"))])
            time.sleep(.01)
            self.assertFalse(effects)
            start = time.monotonic()
            server.change(status="idle", text=editor("codex"))
            eventually(lambda: effects)
            delay = time.monotonic() - start
            phone.outcome(change["nonce"])
            self.assertEqual(effects, [MODEL, ["enter"], ["down"], ["enter"], "s"])
            self.assertLess(delay, .1)
            self.assertTrue(any(m.get("nonce") == old["nonce"] and m.get("code") == "replaced"
                                for _, m in phone.received))

    def test_queued_unreadable(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text="")
            result = phone.act("engine.set", "queued", **request(phone, effort="high"))
            server.change(status="done", text=editor("claude").replace("? for shortcuts", "something new"))
            time.sleep(30)
            self.assertFalse(effects)
            phone.send("outcome", nonces=[result["nonce"]])
            self.assertEqual(phone.outcome(result["nonce"], "queued"), result)
            frames.extend(EFFORT)
            server.change(status="working", text=MID["unread-1"][1])
            self.assertEqual(phone.outcome(result["nonce"])["engine"], HIGH)
            self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_permission_during_adjust(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=MID["unread-1"][1])
            frames.extend(EFFORT[:2] + [("blocked", PERMISSION)])
            phone.act("engine.set", "unknown", "prompt_pending", **request(phone, effort="high"))
            self.assertEqual(effects, [MODEL, ["enter"], ["right"]])

    def test_question_covers_paste(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=MID["unread-1"][1])
            frames.append(("blocked", PERMISSION))
            change = phone.act("engine.set", "queued", **request(phone, effort="high"))
            send = phone.issue("send", text="after")
            time.sleep(.5)
            self.assertEqual(effects, [MODEL])
            prompt = phone.wait_card(state="needs_you")["prompt"]
            frames.extend([MID["midturn-typed"], MID["unread-1"],
                           ("working", editor("claude", "after")), MID["unread-1"], *EFFORT])
            answer_and_send(phone, prompt, send)
            self.assertEqual(phone.outcome(change["nonce"])["engine"], HIGH)
            self.assertEqual(effects, [MODEL, "1", ["ctrl+u"], "\x1b[200~after\x1b[201~", ["enter"],
                                       MODEL, ["enter"], ["right"], "s"])

    def test_send_during_change(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=MID["unread-1"][1])
            # Keep the old slider on screen after Right while a send arrives.
            frames.extend([*EFFORT[:2], MID["midturn-model"]])
            change = phone.issue("engine.set", **request(phone, effort="high"))
            eventually(lambda: len(effects) == 3)
            send = phone.issue("send", text="after")
            time.sleep(.3)
            self.assertEqual(effects, [MODEL, ["enter"], ["right"]])
            frames.extend([MID["mid-set"], ("working", editor("claude", "after")), MID["unread-1"]])
            server.change(status="working", text=MID["mid-adjusted"][1])
            self.assertEqual(phone.outcome(change)["engine"], HIGH)
            phone.outcome(send)
            self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s", "\x1b[200~after\x1b[201~", ["enter"]])

    def test_cross_client_slow_change(self):
        with scripted("claude") as (phone, server, effects, frames):
            desk = Phone(phone.base, server, "desk")
            try:
                server.change(status="working", text=MID["unread-1"][1])
                desk.wait_card(agent="claude", state="working")
                # Each repaint arrives in time, but the whole operation
                # outlasts a peer's three-second terminal lock acquisition.
                frames.extend([EFFORT[0], EFFORT[0], EFFORT[1], EFFORT[2],
                               ("working", editor("claude", "after")), MID["unread-1"]])
                change = phone.issue("engine.set", **request(phone, effort="high"))
                eventually(lambda: len(effects) == 2)
                send = desk.issue("send", text="after")
                for count, (_, repaint) in enumerate(EFFORT[1:], 2):
                    eventually(lambda: len(effects) == count)
                    time.sleep(1.15)
                    self.assertEqual(len(effects), count)
                    server.change(status="working", text=repaint)
                self.assertEqual(phone.outcome(change)["engine"], HIGH)
                desk.outcome(send)
                self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s", "\x1b[200~after\x1b[201~", ["enter"]])
            finally:
                desk.finish()

    def test_cross_client_staged(self):
        with scripted("claude") as (phone, server, effects, frames):
            desk = Phone(phone.base, server, "desk")
            try:
                server.change(status="working", text=MID["unread-1"][1])
                frames.append(("blocked", PERMISSION))
                change = phone.act("engine.set", "queued", **request(phone, effort="high"))
                send = desk.issue("send", text="after")
                time.sleep(.4)
                desk.send("outcome", nonces=[send])
                desk.outcome(send, "pending")
                self.assertEqual(effects, [MODEL])
                frames.extend([MID["unread-1"], ("working", editor("claude", "after")), MID["unread-1"], *EFFORT])
                server.change(status="working", text=MID["midturn-typed"][1])
                desk.outcome(send)
                self.assertEqual(phone.outcome(change["nonce"])["engine"], HIGH)
                self.assertEqual(effects, [MODEL, ["ctrl+u"], "\x1b[200~after\x1b[201~", ["enter"],
                                           MODEL, ["enter"], ["right"], "s"])
            finally:
                desk.finish()

    def test_covered_paste_edited(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=MID["unread-1"][1])
            frames.append(("blocked", PERMISSION))
            change = phone.act("engine.set", "queued", **request(phone, effort="high"))
            server.change(status="working", text=editor("claude", "/model edited"))
            phone.outcome(change["nonce"], "unknown", "draft")
            self.assertEqual(effects, [MODEL])

    def test_no_command_completion(self):
        for raw in (editor("claude", "/model"), MID["midturn-typed"][1].replace("Switch ", "Plugin "),
                    MID["narrow-48"][1].replace("Switch ", "Plugin ")):
            with scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=MID["unread-1"][1])
                frames.extend([("working", raw), MID["unread-1"]])
                phone.act("engine.set", "unknown", "unavailable", **request(phone, effort="high"))
                self.assertEqual(effects, [MODEL, ["ctrl+u"]])
                self.assertEqual(server.screens[TID], MID["unread-1"][1])

    def test_no_picker(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=MID["unread-1"][1])
            frames.extend([MID["midturn-typed"], MID["midturn-typed"], MID["unread-1"]])
            nonce = phone.issue("engine.set", **request(phone, effort="high"))
            phone.outcome(nonce, "unknown", "unavailable", timeout=5)
            self.assertEqual(effects, [MODEL, ["enter"], ["ctrl+u"]])
            self.assertEqual(server.screens[TID], MID["unread-1"][1])

    def test_send_after_blank(self):
        for agent in ("claude", "agy", "codex"):
            with self.subTest(agent=agent), scripted(agent) as (phone, server, effects, frames):
                empty = lab(agent, "editor-called-draft") if agent == "claude" else editor(agent, "      ")
                server.change(status="idle", text=empty)
                for choice in (None, "join", "aside"):
                    frames.extend([("idle", editor(agent, "next")), ("idle", empty)])
                    mac = dict(mac=dict(text="      ", do=choice)) if choice else {}
                    phone.act("send", text="next", **mac)
                self.assertEqual(effects, ["\x1b[200~next\x1b[201~", ["enter"]] * 3)

    def test_lists(self):
        with fixture(real_worker=True) as (phone, server):
            sources(phone)
            self.assertIn("engine", phone.features)
            for agent in ("codex", "agy", "claude"):
                phone.send("engine.list", kind=agent, nonce="list_kind")
                models = phone.get("engine")
                self.assertEqual(models["kind"], agent)
                self.assertTrue(models["models"])
                self.assertEqual(bool(models.get("shared")), agent == "agy")
            phone.send("engine.list", id=TID, nonce="live_list")
            self.assertEqual(phone.get("engine")["id"], TID)
            for bad in ({}, dict(kind="shell"), dict(kind="agy", id=TID)):
                phone.send("engine.list", nonce="bad_list", **bad)
                self.assertEqual(phone.get("error")["code"], "invalid")
            self.assertFalse(server.effects)

    def test_missing_source(self):
        with fixture() as (phone, server):
            for agent in ("codex", "agy"):
                phone.send("engine.list", kind=agent, nonce="no_models")
                self.assertEqual(phone.get("engine")["models"], [])
                phone.act("launch", "rejected", "engine", kind=agent, model="not-in-list")
            self.assertFalse(server.effects)

    def test_claude_session_key_and_replay(self):
        with scripted("claude") as (phone, server, effects, frames):
            req = request(phone, model="fable", effort="xhigh", nonce="claude_change")
            frames.extend(opened("claude") + [("blocked", captured("claude", "model-down")),
                          ("idle", done("claude", "Set model to Fable 5.2 with xhigh effort"))])
            result = phone.act("engine.set", **req)
            self.assertEqual(result["engine"], dict(model="fable", label="Fable 5.2", effort="xhigh"))
            self.assertEqual(phone.act("engine.set", **req), result)
            phone.act("engine.set", "rejected", "mismatch", **dict(req, model="sonnet"))
            phone.send("outcome", nonces=[req["nonce"]])
            self.assertEqual(phone.outcome(req["nonce"]), result)
            self.assertEqual(effects, ["\x1b[200~/model\x1b[201~", ["enter"], ["down"], "s"])

    def test_claude_verify_saved_effort(self):
        with scripted("claude") as (phone, server, effects, frames):
            high = captured("claude", "model-open").replace("xHigh effort", "High effort")
            frames.extend(opened("claude") + [("blocked", high),
                          ("idle", done("claude", "Set model to Opus 5.6")),
                          ("idle", captured("claude", "model-typed")), ("blocked", high),
                          ("idle", editor("claude"))])
            result = phone.outcome(phone.issue("engine.set", **request(phone, effort="high")), timeout=5)
            self.assertEqual(result["engine"], dict(model="opus", label="Opus 5.6", effort="high"))
            self.assertEqual(effects[2:], [["left"], "s", "\x1b[200~/model\x1b[201~", ["enter"], ["esc"]])
            phone.wait_card(engine=result["engine"])

    def test_claude_narrow(self):
        with scripted("claude") as (phone, server, effects, frames):
            narrow = lab("claude", "picker-narrow")
            high = narrow.replace("xHigh effort", "High effort")
            frames.extend([("idle", captured("claude", "model-typed")), ("blocked", narrow),
                           ("blocked", high), ("idle", done("claude", "Set model to Opus 5.6")),
                           ("idle", captured("claude", "model-typed")), ("blocked", high),
                           ("idle", lab("claude", "after-esc"))])
            result = phone.outcome(phone.issue("engine.set", **request(phone, effort="high")), timeout=5)
            self.assertEqual(result["engine"], dict(model="opus", label="Opus 5.6", effort="high"))
            self.assertEqual(effects[2:], [["left"], "s", effects[0], ["enter"], ["esc"]])

    def test_claude_narrow_working_after_s(self):
        # Only the slider row changes in the lab film. Inject the transient
        # working status on both commits and delay the second proof.
        menu = lab("claude", "picker-narrow").splitlines()
        levels = lab("claude", "narrow-levels").splitlines()
        with scripted("claude") as (phone, server, effects, frames):
            for effort, direction in (("low", "left"), ("xhigh", "right")):
                effects.clear()
                frames.append(("idle", captured("claude", "model-typed")))
                for line in levels:
                    menu[-3] = line
                    frames.append(("blocked", "\n".join(menu)))
                proof = lab("claude", "narrow-" + effort)
                frames.append(("working", proof if effort == "low" else editor("claude")))
                nonce = phone.issue("engine.set", **request(phone, effort=effort))
                if effort == "xhigh":
                    eventually(lambda: len(effects) == 6)
                    time.sleep(.7)
                    server.change(status="working", text=proof)
                result = phone.outcome(nonce)
                self.assertEqual(result["engine"], dict(model="opus", label="Opus 5.6", effort=effort))
                self.assertEqual(effects[2:], [[direction]] * 3 + ["s"])
                server.change(status="done", text=proof)
                levels.reverse()

    def test_claude_working_before_commit(self):
        with scripted("claude") as (phone, server, effects, frames):
            frames.extend(claude_frames("1-open") + [("working", wide("2-left")), ("working", wide("15-effort-only"))])
            phone.act("engine.set", **request(phone, effort="high"))
            self.assertEqual(effects[1:], [["enter"], ["left"], "s"])

    def test_claude_effort_badge_only(self):
        with scripted("claude") as (phone, server, effects, frames):
            raw = "\n".join(wide("15-effort-only").splitlines()[2:])
            frames.extend(claude_frames("1-open", "2-left") + [("working", raw)])
            result = phone.act("engine.set", **request(phone, effort="high"))
            self.assertEqual(result["engine"], dict(effort="high"))

    def test_claude_fresh_effort(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.panes[TID]["agent_session"] = None
            server.change(status="idle", text=fresh())
            current = dict(model="opus", label="Opus 5.6", effort="xhigh")
            phone.wait_card(engine=current)
            phone.send("engine.list", id=TID, nonce="fresh_engine")
            self.assertEqual(phone.get("engine")["current"], current)
            frames.extend(claude_frames("1-open", "2-left") + [("idle", wide("15-effort-only"))])
            result = phone.act("engine.set", **request(phone, effort="high"))
            self.assertEqual(result["engine"], dict(current, effort="high"))
            self.assertEqual(effects[1:], [["enter"], ["left"], "s"])
            phone.wait_card(engine=result["engine"])

    def test_claude_switch_and_return(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="idle", text=lab("claude", "editor-called-draft"))
            frames.extend(claude_frames("1-open", "4-other-model", "5-after-s"))
            nonce = phone.issue("engine.set", **request(phone, model="fable", effort="medium"))
            eventually(lambda: len(effects) == 5)
            time.sleep(.15)  # The same question lingers after Return.
            server.change(status="working", text=wide("7-switched"))
            result = phone.outcome(nonce)
            self.assertEqual(result["engine"], dict(model="fable", label="Fable 5.2", effort="medium"))
            self.assertEqual(effects[1:], [["enter"], ["down"], "s", ["enter"]])
            phone.wait_card(engine=result["engine"])
            server.change(status="idle", text=wide("7-switched"))
            effects.clear()
            # The lab moved through High without a capture on the way back.
            high = wide("9-back-on-opus").replace("◐", "●").replace("Medium effort (default)", "High effort")
            frames.extend(claude_frames("8-fable-open", "9-back-on-opus") +
                          [("blocked", high), ("blocked", wide("12-one-less")), ("idle", wide("13-after-s"))])
            result = phone.act("engine.set", **request(phone, model="opus", effort="xhigh"))
            self.assertEqual(result["engine"], dict(model="opus", label="Opus 5.6", effort="xhigh"))
            self.assertEqual(effects[1:], [["enter"], ["up"], ["right"], ["right"], "s"])

    def test_claude_pass_default(self):
        with scripted("claude") as (phone, server, effects, frames):
            # The captured Low slider has a different saved model. Hold
            # the original list fixed while replaying the final arrow.
            low = wide("3-left").splitlines()
            low[-3] = wide("10-lowest").splitlines()[-3]
            frames.extend(claude_frames("1-open", "2-left", "3-left") + [
                ("blocked", "\n".join(low)), ("idle", wide("15-effort-only").replace("high", "low").replace("●", "○"))])
            result = phone.act("engine.set", **request(phone, effort="low"))
            self.assertEqual(result["engine"]["effort"], "low")
            self.assertEqual(effects[2:], [["left"]] * 3 + ["s"])

    def test_claude_switch_is_scoped(self):
        question = wide("5-after-s")
        other = question.replace("Fable 5.2", "Opus 5.6")
        no = herdr.parser_text(question).replace("❯ 1.", "  1.").replace("    2.", "  ❯ 2.")
        for raw in (other, no):
            with scripted("claude") as (phone, server, effects, frames):
                frames.extend(claude_frames("1-open", "4-other-model") + [("blocked", raw)])
                phone.act("engine.set", "unknown", "prompt_pending", **request(phone, model="fable"))
                self.assertEqual(effects[1:], [["enter"], ["down"], "s"])
        with scripted("claude") as (phone, server, effects, frames):
            server.change(text=question)
            prompt = phone.wait_card(state="needs_you")["prompt"]
            phone.act("engine.set", "queued", **request(phone, model="fable"))
            self.assertFalse(effects)
            frames.extend([("blocked", no), ("idle", editor("claude", "local"))])
            phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option="2")
            self.assertEqual(effects, [["down"], ["enter"]])

    def test_claude_kept_is_not_proof(self):
        with scripted("claude") as (phone, server, effects, frames):
            frames.extend(claude_frames("1-open", "2-left") + [("working", lab("claude", "editor-called-draft"))])
            nonce = phone.issue("engine.set", **request(phone, effort="high"))
            phone.outcome(nonce, "unknown", "unavailable", timeout=5)
            self.assertEqual(effects[1:], [["enter"], ["left"], "s"])

    def test_codex_other_model(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            rows = lab("codex", "effort-of-second")
            footer = lab("codex", "after-esc").replace("GPT-6.3 Astra", "GPT-6.2 Astra")
            frames.extend(second_model() + [("blocked", rows), ("idle", footer)])
            result = phone.act("engine.set", **request(phone, model="gpt-6.2-astra", effort="low"))
            self.assertEqual(result["engine"], dict(model="gpt-6.2-astra", label="GPT-6.2 Astra", effort="low"))
            self.assertEqual(effects[1:], [["enter"], ["down"], ["enter"], "s"])
            phone.wait_card(engine=result["engine"])

    def test_codex_other_model_advanced(self):
        text = herdr.parser_text(lab("codex", "effort-of-second"))
        rows = [text.replace("› 1.", "  1.").replace(f"  {i}. ", f"› {i}. ") for i in range(2, 6)]
        for level in ("xhigh", "ultra"):
            with self.subTest(level=level), scripted("codex") as (phone, server, effects, frames):
                sources(phone)
                menus = [text] + rows[:3]
                keys = [["down"]] * 3
                if level == "ultra":
                    menus.append(rows[-1].replace("enter default · s session", "enter select"))
                    menus += [lab("codex", name).replace("enter session", "enter default · s session")
                              for name in ("advanced-open", "advanced-down")]
                    keys += [["down"], ["enter"], ["down"]]
                frames.extend(second_model() + [("blocked", menu) for menu in menus] +
                              [("idle", done("codex", "GPT-6.2 Astra " + level))])
                reply = phone.act("engine.set", **request(phone, model="gpt-6.2-astra", effort=level))
                self.assertEqual(reply["engine"]["effort"], level)
                self.assertEqual(effects[4:], keys + ["s"])

    def test_codex_no_default(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            effort = herdr.parser_text(lab("codex", "effort-of-second")).replace(" · s session", "")
            frames.extend(second_model() + [("blocked", effort), ("blocked", lab("codex", "model-2")),
                                             ("idle", lab("codex", "after-esc"))])
            phone.act("engine.set", "unknown", "engine", **request(phone, model="gpt-6.2-astra", effort="low"))
            self.assertEqual(effects[1:], [["enter"], ["down"], ["enter"], ["esc"], ["esc"]])

    def test_codex_session_key_is_not_evidence(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            frames.extend(second_model() + [("blocked", lab("codex", "effort-of-second")),
                                             ("idle", lab("codex", "after-esc"))])
            phone.act("engine.set", "unknown", "unavailable", **request(phone, model="gpt-6.2-astra", effort="low"))
            self.assertEqual(effects[1:], [["enter"], ["down"], ["enter"], "s"])

    def test_codex(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            frames.extend(opened("codex") + [("blocked", captured("codex", "model2-open")),
                          ("blocked", captured("codex", "model2-down")),
                          ("idle", done("codex", "GPT-6.3 Astra persistent"))])
            result = phone.act("engine.set", **request(phone, effort="persistent"))
            self.assertEqual(result["engine"]["effort"], "persistent")
            self.assertEqual(effects[1:], [["enter"], ["enter"], ["down"], ["enter"]])
            phone.wait_card(engine=result["engine"])
            phone.send("feed.open", id=TID)
            self.assertEqual(phone.get("feed.snapshot")["engine"], result["engine"])
            server.change(status="idle", text=done("codex", "GPT-6.3 Astra low"))
            phone.wait_card(engine=dict(result["engine"], effort="low"))

    def test_codex_advanced(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            frames.extend(opened("codex") + [("blocked", captured("codex", "model2-open")),
                          ("blocked", captured("codex", "model2-down")),
                          ("blocked", captured("codex", "model2-last")),
                          ("blocked", lab("codex", "advanced-open")),
                          ("idle", done("codex", "GPT-6.3 Astra max"))])
            result = phone.act("engine.set", **request(phone, effort="max"))
            self.assertEqual(result["engine"]["effort"], "max")
            self.assertEqual(effects[2:], [["enter"], ["down"], ["down"], ["enter"], ["enter"]])

    def test_agy_without_effort(self):
        with scripted("agy") as (phone, server, effects, frames):
            sources(phone)
            model = "gemini-pro-orchestrator"
            frames.extend([("idle", editor("agy", "/model " + model)),
                           ("idle", done("agy", "Orchestrator (Carbon)"))])
            observed = phone.act("engine.set", **request(phone, model=model))["engine"]
            self.assertEqual(observed, dict(model=model, label="Orchestrator (Carbon)"))
            self.assertEqual(effects, ["\x1b[200~/model " + model + "\x1b[201~", ["enter"]])

    def test_no_evidence(self):
        with scripted("agy") as (phone, server, effects, frames):
            sources(phone)
            frames.extend(opened("agy") + [("blocked", captured("agy", "model-down")),
                          ("idle", editor("agy"))])
            # It looks for evidence for more than two seconds. The usual three are too close to that.
            no = phone.outcome(phone.issue("engine.set", **request(phone, model="gemini-4-carbon")), "unknown", "unavailable", 6)
            self.assertTrue(no["screen"])
            self.assertEqual(effects[-1], ["enter"])

    def test_agy(self):
        with scripted("agy") as (phone, server, effects, frames):
            sources(phone)
            moved = captured("agy", "model-down")
            adjusted = moved.replace("◉", "●").replace("○", "◉")
            frames.extend(opened("agy") + [("blocked", moved), ("blocked", adjusted),
                          ("idle", done("agy", "Gemini Carbon · high"))])
            result = phone.act("engine.set", **request(phone, model="gemini-4-carbon", effort="high"))
            self.assertEqual(result["engine"]["model"], "gemini-4-carbon")
            self.assertEqual(effects[1:], [["enter"], ["down"], ["right"], ["enter"]])

    def test_refusals(self):
        with scripted("claude") as (phone, server, effects, frames):
            req = request(phone, model="fable")
            phone.act("engine.set", "rejected", "invalid", model="opus")
            phone.act("engine.set", "rejected", "changed", **dict(req, key="different"))
            phone.act("engine.set", "rejected", "engine", **dict(req, model="other"))
            server.change(status="idle", text=editor("claude", "local"))
            self.assertEqual(phone.act("engine.set", "queued", **req)["engine"]["next"], dict(model="fable"))
            server.change(status="blocked", text=trust_screen("claude"))
            self.assertEqual(phone.act("engine.set", "queued", **req)["engine"]["next"], dict(model="fable"))
            self.assertFalse(effects)

    def test_unexpected_row(self):
        with scripted("claude") as (phone, server, effects, frames):
            other = captured("claude", "model-down").replace("Fable", "Example")
            frames.extend(opened("claude") + [("blocked", other)])
            phone.act("engine.set", "unknown", "prompt_changed", **request(phone, model="fable"))
            self.assertEqual(effects[1:], [["enter"], ["down"]])

    def test_unreadable_picker_then_send(self):
        for agent, mark, model in (("claude", "❯", "fable"), ("agy", ">", "gemini-4-carbon"),
                                   ("codex", "›", "gpt-6.2-astra")):
            with self.subTest(agent=agent), scripted(agent) as (phone, server, effects, frames):
                sources(phone)
                raw = (lab(agent, "picker-narrow") if agent == "claude" else
                       lab(agent, "model-1") if agent == "codex" else captured(agent, "model-open"))
                # Lose the cursor, keeping the title, footer and input rules.
                odd = herdr.parser_text(raw).replace(mark + " ", "  ")
                after = editor(agent) if agent == "agy" else lab(agent, "after-esc")
                frames.extend([("idle", captured(agent, "model-typed")), ("blocked", odd), ("idle", after)])
                phone.act("engine.set", "unknown", "prompt_changed", **request(phone, model=model))
                self.assertEqual(effects[1:], [["enter"], ["esc"]])
                frames.extend([("idle", editor(agent, "again")), ("idle", editor(agent))])
                phone.act("send", text="again")
                self.assertEqual(effects[3:], ["\x1b[200~again\x1b[201~", ["enter"]])

    def test_unreadable_child(self):
        with scripted("codex") as (phone, server, effects, frames):
            sources(phone)
            stalled = lab("codex", "effort-of-second").replace("  4. Extra", "\n  4. Extra")
            frames.extend(second_model() + [("blocked", stalled), ("blocked", lab("codex", "model-2")),
                                             ("idle", lab("codex", "after-esc"))])
            phone.act("engine.set", "unknown", "prompt_changed", **request(phone, model="gpt-6.2-astra"))
            self.assertEqual(effects[1:], [["enter"], ["down"], ["enter"], ["esc"], ["esc"]])

    def test_picker_before_enter_is_not_ours(self):
        with scripted("claude") as (phone, server, effects, frames):
            frames.append(("blocked", lab("claude", "picker-narrow")))
            phone.act("engine.set", "unknown", "prompt_pending", **request(phone, model="fable"))
            self.assertEqual(effects, ["\x1b[200~/model\x1b[201~"])

    def test_esc_needs_editor(self):
        with scripted("claude") as (phone, server, effects, frames):
            odd = lab("claude", "picker-narrow").replace("❯", " ")
            frames.extend([("idle", captured("claude", "model-typed")), ("blocked", odd),
                           ("blocked", odd)])
            nonce = phone.issue("engine.set", **request(phone, model="fable"))
            phone.outcome(nonce, "unknown", "unavailable", timeout=5)
            self.assertEqual(effects[1:], [["enter"], ["esc"]])

    def test_queue(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=editor("claude", "local"))
            first = request(phone, model="sonnet", nonce="old_choice")
            second = request(phone, model="fable", nonce="new_choice")
            phone.act("engine.set", "queued", **first)
            result = phone.act("engine.set", "queued", **second)
            phone.wait_card(engine=dict(next=dict(model="fable")))
            self.assertEqual(result, phone.act("engine.set", "queued", **second))
            phone.send("outcome", nonces=[second["nonce"]])
            self.assertEqual(result, phone.outcome(second["nonce"], "queued"))
            refusal = phone.act("send", "rejected", "draft", text="after")
            self.assertEqual(refusal["draft"], "local")
            self.assertEqual(phone.act("engine.set", "queued", **second), result)
            server.change(status="blocked", text=trust_screen("claude"))
            time.sleep(.55)
            self.assertFalse(effects)
            frames.extend(opened("claude") + [("blocked", captured("claude", "model-down")),
                          ("idle", done("claude", "Set model to Fable 5.2"))])
            server.change(status="done", text=editor("claude"))
            phone.outcome(second["nonce"], timeout=5)
            self.assertEqual(effects, [MODEL, ["enter"], ["down"], "s"])
            phone.send("outcome", nonces=[first["nonce"], second["nonce"]])
            phone.outcome(first["nonce"], "rejected", "replaced")
            self.assertEqual(phone.outcome(second["nonce"])["engine"]["model"], "fable")

    def test_queue_recipient(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=editor("claude", "local"))
            req = request(phone, model="fable")
            key = phone.act("engine.set", "queued", **req)["nonce"]
            server.panes[TID]["agent_session"] = dict(kind="id", value="another")
            server.change(status="idle", text=editor("claude"))
            phone.outcome(key, "rejected", "changed")
            self.assertFalse(effects)

    def test_cross_client_queue(self):
        with pair(real_worker=True) as (phone, desk, server):
            server.panes[TID] = pane(TID, "claude")
            server.change(status="working", text=editor("claude", "local"))
            for client in (phone, desk):
                client.wait_card(agent="claude", state="working")
            first = phone.act("engine.set", "queued", **request(phone, model="fable"))
            refusal = desk.act("send", "rejected", "draft", text="later")
            self.assertEqual(refusal["draft"], "local")
            second = desk.act("engine.set", "queued", **request(desk, effort="high"))
            phone.outcome(first["nonce"], "rejected", "replaced")
            server.panes.pop(TID)
            server.event("pane.closed", TID)
            desk.outcome(second["nonce"], "rejected", "gone")
            self.assertFalse(server.effects)

    def test_question_after_command(self):
        with scripted("claude") as (phone, server, effects, frames):
            frames.extend([("idle", captured("claude", "model-typed")), ("blocked", trust_screen("claude"))])
            rejected = phone.act("engine.set", "unknown", "prompt_pending", **request(phone, model="fable"))
            self.assertTrue(rejected["screen"])
            self.assertEqual(effects[1:], [["enter"]])


class ClaudeNotes(unittest.TestCase):
    def test_passive_status_column(self):
        picker = NOTES["effort-5"].rsplit("\n", 1)[0]
        expected = prompts.parse("claude", solid_view(NOTES["effort-5"]))
        for name in ("note-effort-badge", "effort-10", "effort-7"):
            view = solid_view(picker + "\n" + NOTES[name])
            self.assertEqual(prompts.parse("claude", view), expected)
            self.assertTrue(prompts.model_panel("claude", view))
            self.assertIsNone(prompts.draft("claude", view))
            self.assertFalse(engine.screen("claude", view))
        for name in ("mid-model", "mid-set", "mid-model-147", "mid-set-147"):
            raw = SOLID[name]
            modal = "model" in name
            if name == "mid-set":
                raw = raw.rsplit("\n", 1)[0]
            if name == "mid-set-147":
                raw = raw[:raw.index("agent") + 5] + "\x1b[0m"
            for note in ("● high · /effort", "ctrl+y to paste deleted text", "Update available · IDE…",
                         "上下文 27%", "usage    45%", "another hint…", "enter to confirm", "❯ 1. Yes",
                         "esc to stop", "Delete everything?", "Message @agent", "◯ main"):
                with self.subTest(name=name, note=note):
                    passive = note.endswith(("/effort", "text", "…", "%"))
                    width = 147 if name.endswith("147") else 60
                    end = "    " + note if width == 147 else "\n" + " " * (width-2-prompts._cells(note)) + note
                    view = solid_view(raw + end)
                    self.assertEqual(bool(prompts.parse("claude", view)), modal and passive)
                    self.assertEqual(bool(prompts.model_panel("claude", view)), modal and passive)
                    self.assertEqual(prompts.draft("claude", view), "" if passive and not modal else None)
                    self.assertEqual(prompts.clear("claude", view), passive and not modal)
                    self.assertFalse(engine.screen("claude", view))

    def test_cursor_padding_after_queued_message(self):
        for name in ("send-6", "send-12"):
            empty = solid_view(NOTES[name])
            self.assertFalse(prompts.holds("claude", empty, PING))
            self.assertEqual(prompts.draft("claude", empty), "")
            raw = NOTES[name + "-typed"]
            self.assertTrue(prompts.holds("claude", solid_view(raw), PING))
            self.assertEqual(prompts.draft("claude", solid_view(raw)), PING)
            cursor = "\x1b[7m \x1b[0m"
            for before, after in (("  ", ""), ("", " edited"), ("", "  \x1b[2m \x1b[0m")):
                view = solid_view(raw.replace(cursor, before + cursor + after))
                self.assertFalse(prompts.holds("claude", view, PING))
                if before:
                    self.assertTrue(prompts.holds("claude", view, PING + before))

    def test_old_toast_behind_switch(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="idle", text=NOTES["before"])
            frames.extend(("idle", NOTES[name]) for name in ("typed", "model", "up", "switch", "after"))
            # Film ends here. Verify against a re-opened picker with the
            # check mark moved to Sonnet. Keep the stale toast after Esc.
            saved = NOTES["up"].replace("✔", " ").replace("Sonnet\x1b[0m  ", "Sonnet\x1b[0m ✔")
            frames.extend([("idle", NOTES["typed"]), ("idle", saved), ("idle", NOTES["after"])])
            key = phone.issue("engine.set", **request(phone, model="sonnet"))
            value = dict(model="sonnet", label="Sonnet 5.6", effort="medium")
            self.assertEqual(phone.outcome(key, timeout=5)["engine"], value)
            self.assertEqual(effects, [MODEL, ["enter"], ["up"], "s", ["enter"], MODEL, ["enter"], ["esc"]])
            phone.wait_card(engine=value)
            server.change(status="done", text=NOTES["after"])
            phone.wait_card(state="done", engine=value)

    def test_stale_matching_toast_is_not_proof(self):
        with scripted("claude") as (phone, server, effects, frames):
            # An earlier high toast is on screen before and after save.
            # The saved slider is still medium. No shortcut or second s.
            old = NOTES["send-12"]
            server.change(status="working", text=old)
            frames.extend(("working", raw) for raw in (
                NOTES["typed"], NOTES["model"], NOTES["effort-5"], old,
                NOTES["typed"], NOTES["model"], SOLID["editor"]))
            key = phone.issue("engine.set", **request(phone, effort="high"))
            phone.outcome(key, "unknown", "unavailable", timeout=5)
            self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s", MODEL, ["enter"], ["esc"]])
            phone.wait_card(engine=dict(HIGH, effort="medium"))

    def test_missing_model_notice(self):
        with scripted("claude") as (phone, server, effects, frames):
            frames.extend(("idle", raw) for raw in (
                NOTES["typed"], NOTES["model"], SOLID["editor"],
                NOTES["typed"], NOTES["model"], SOLID["editor"]))
            key = phone.issue("engine.set", **request(phone, model="haiku"))
            self.assertEqual(phone.outcome(key, timeout=5)["engine"], dict(HIGH, effort="medium"))
            self.assertEqual(effects, [MODEL, ["enter"], "s", MODEL, ["enter"], ["esc"]])

    def test_repeat_queued_message(self):
        with scripted("claude") as (phone, server, effects, frames):
            for name, message in (("send-6", PING), ("send-12", PING), ("send-12", "继续")):
                effects.clear()
                empty = NOTES[name].replace(PING, message)
                pasted = NOTES[name + "-typed"].replace(PING, message)
                server.change(status="working", text=empty)
                frames.extend([("working", pasted), ("working", empty)])
                phone.act("send", text=message)
                self.assertEqual(effects, ["\x1b[200~" + message + "\x1b[201~", ["enter"]])
                self.assertEqual(server.screens[TID], empty)

    def test_repeat_waits_for_editor_only(self):
        with scripted("claude") as (phone, server, effects, frames):
            empty = NOTES["send-6"]
            server.change(status="working", text=empty)
            frames.extend([("working", empty), ("working", empty)])
            key = phone.issue("send", text=PING)
            eventually(lambda: len(effects) == 1)
            time.sleep(.48)
            self.assertEqual(effects, ["\x1b[200~" + PING + "\x1b[201~"])
            server.change(status="working", text=NOTES["send-6-typed"])
            phone.outcome(key)
            self.assertEqual(effects[1:], [["enter"]])
            edited = NOTES["send-12-typed"].replace(PING, PING + " edit")
            frames.append(("working", edited))
            error = phone.act("send", "unknown", "draft", text=PING)
            self.assertEqual(error["draft"], PING + " edit")
            self.assertIn("没有按回车", error["message"])
            phone.send("outcome", nonces=[error["nonce"]])
            self.assertEqual(phone.outcome(error["nonce"], "unknown", "draft"), error)
            self.assertEqual(server.screens[TID], edited)
            self.assertEqual(effects[2:], effects[:1])


class PickerObserver(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.shared = Path(self.enterContext(tempfile.TemporaryDirectory()))
        w = self.worker = SimpleNamespace(serial=1, io=asyncio.to_thread, stop=asyncio.Event())
        w.feeds, w.inbox, w.engines = Feeds(w), Inbox(w), engines.Engines(w)
        w.inbox.live.set()
        w.inbox.panes = herdr._panes(dict(panes=[pane(TID, "claude", "done")]))
        self.p = w.inbox.panes[TID]

    @contextmanager
    def terminal(self, frames, **wanted):
        """One captured screen per write, or a series of passive repaints.
        Keep the actual reservation, shared record and last socket guard."""
        w, p = self.worker, self.p
        p["agent_status"] = "working"
        w.acting = set()
        locks = {}
        w.lock = lambda *key: locks.setdefault(key, asyncio.Lock())
        w.persist = lambda *args: asyncio.sleep(0)
        w.send = lambda _: None
        op = engines.Change(w, dict(type="engine.set", id=TID, key=herdr.recipient(p),
                                    nonce="test", agent="claude", **wanted))
        effects = []
        def screen(*args, **kwargs):
            raw = frames[len(effects)]
            if isinstance(raw, list):
                raw = raw.pop(0) if len(raw) > 1 else raw[0]
            return solid_view(raw)

        def api(method, before_send, guard, **params):
            with guard():
                before_send()
                effects.append(params.get("keys", params.get("text")))
            return {}

        sleep = asyncio.sleep
        with (tempfile.TemporaryDirectory() as root,
              patch.object(arbiter, "directory", return_value=Path(root)),
              patch.object(herdr, "resolve", return_value=p),
              patch.object(herdr, "foreground", return_value=333),
              patch.object(herdr, "screen", side_effect=screen),
              patch.object(herdr, "api", side_effect=api),
              patch.object(engines, "NOTICE_WAIT", .025, create=True),
              patch.object(asyncio, "sleep", lambda delay: sleep(min(delay, .005)))):
            yield op, effects

    async def test_takeover_surfaces(self):
        captures = json.loads((HERE / "prompt_screens/composers/claude.json").read_bytes())
        for solid in (False, True):
            typed, picker, high, sonnet, switch, _ = claude_sequence(solid)
            for name in ("history", "transcript", "help", "picker", "mention", "shell"):
                foreign = "\n".join(captures[name]["ansi"])
                frames = [SOLID["editor"], typed, high, sonnet, [foreign, switch], MID["mid-switched"][1]]
                with self.subTest(solid=solid, name=name), self.terminal(frames, model="sonnet") as (op, effects):
                    result = await op.execute()
                    self.assertEqual(result["code"], "prompt_changed")
                    self.assertEqual(effects, [MODEL, ["enter"], ["up"], "s"])
            # At the last guard the picker returns before cleanup can look.
            history = "\n".join(captures["history"]["ansi"])
            frames = [SOLID["editor"], typed, [picker, history, picker], SOLID["editor"]]
            with self.terminal(frames, effort="high") as (op, effects):
                self.assertEqual((await op.execute())["code"], "prompt_changed")
                self.assertEqual(effects, [MODEL, ["enter"]])

    async def test_subagent_during_opening(self):
        other = MID["unread-1"][1].replace("⏺ main", "◯ main")
        self.assertTrue(prompts.elsewhere("claude", solid_view(other)))
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            frames = [SOLID["editor"], typed, [other, other, picker], high, MID["mid-set"][1]]
            with self.terminal(frames, effort="high") as (op, effects):
                self.assertEqual((await op.execute())["code"], "prompt_changed")
                self.assertEqual(effects, [MODEL, ["enter"]])

    async def test_second_approval_in_erase_guard(self):
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            ready = SOLID["editor"]
            frames = [ready, [PERMISSION, typed, PERMISSION, typed], ready, typed, picker, high, MID["mid-set"][1]]
            with self.terminal(frames, effort="high") as (op, effects):
                original = herdr.inspect_dialog
                claims = []
                def inspect(*args, **kwargs):
                    result = original(*args, **kwargs)
                    if result[0] and result[0].prompt["kind"] != "menu":
                        # Another phone answers before the next staged poll.
                        claims.append(len(effects))
                        kwargs["record"].claim("answer")
                    return result
                with patch.object(herdr, "inspect_dialog", side_effect=inspect):
                    result = await asyncio.wait_for(op.execute(), 2)
                self.assertEqual(claims, [1, 1])
                self.assertEqual(result["status"], "delivered")
                self.assertEqual(effects, [MODEL, ["ctrl+u"], MODEL, ["enter"], ["right"], "s"])
                self.assertFalse(arbiter.engine_waiting(TID))

    async def test_cleanup_on_expiry_and_cancel(self):
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            for cancel in (False, True):
                frames = [SOLID["editor"], typed, picker, high, high, SOLID["editor"]]
                with self.subTest(solid=solid, cancel=cancel), self.terminal(frames, effort="high") as (op, effects):
                    original = op.changed
                    saving = asyncio.Event()
                    async def change(*args, **kwargs):
                        if kwargs.get("editor"):
                            saving.set()
                            if not cancel:
                                op.budget.reschedule(asyncio.get_running_loop().time() + .01)
                            await asyncio.Event().wait()
                        return await original(*args, **kwargs)
                    with patch.object(op, "changed", side_effect=change):
                        task = asyncio.create_task(op.execute())
                        await asyncio.wait_for(saving.wait(), 2)
                        if cancel:
                            task.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await task
                        else:
                            result = await asyncio.wait_for(task, 2)
                            self.assertEqual((result["status"], result["code"]), ("unknown", "unavailable"))
                    self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s", ["esc"]])
                    self.assertFalse(arbiter.engine_waiting(TID))
                    self.assertTrue(op.finished.is_set())

    async def test_cancel_before_paint(self):
        for solid in (False, True):
            typed, picker, *_ = claude_sequence(solid)
            for enter in (False, True):
                ready = SOLID["editor"]
                frames = [ready] + ([typed] if enter else []) + [[ready, picker if enter else typed], ready]
                with self.subTest(solid=solid, enter=enter), self.terminal(frames, effort="high") as (op, effects):
                    written = asyncio.Event()
                    write = op.guarded_write
                    async def interrupt(*args, **kwargs):
                        result = await write(*args, **kwargs)
                        if len(effects) == 1 + enter:
                            written.set()
                            await asyncio.Event().wait()
                        return result
                    with patch.object(op, "guarded_write", side_effect=interrupt):
                        task = asyncio.create_task(op.execute())
                        await asyncio.wait_for(written.wait(), 2)
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                    expected = [["enter"], ["esc"]] if enter else [["ctrl+u"]]
                    self.assertEqual(effects, [MODEL, *expected])
                    self.assertFalse(arbiter.engine_waiting(TID))

    async def test_dispatch_before_slow_lease(self):
        frames = [editor("claude", "draft"), EFFORT[0][1], EFFORT[1][1],
                  done("claude", "Set model to Haiku 5.5 with medium effort")]
        with self.terminal(frames, effort="high") as (older, effects):
            w = self.worker
            newer = engines.Change(w, dict(older.data, nonce="later", effort="medium"))
            opened, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
            original = w.io
            async def delayed(fn, *args, **kwargs):
                if fn is arbiter.open_file and args[-1] == ".engine" and not opened.is_set():
                    opened.set()
                    await release.wait()
                return await original(fn, *args, **kwargs)
            w.io = delayed
            w.send = lambda _: queued.set()
            first = asyncio.create_task(older.execute())
            await asyncio.wait_for(opened.wait(), 2)
            second = asyncio.create_task(newer.execute())
            await asyncio.wait_for(queued.wait(), 2)
            release.set()
            a = await asyncio.wait_for(first, 2)
            frames[0] = SOLID["editor"]
            b = await asyncio.wait_for(second, 2)
            self.assertEqual((a["code"], b["status"]), ("replaced", "delivered"))
            self.assertEqual(effects, [MODEL, ["enter"], "s"])

    async def test_no_new_paste_at_deadline(self):
        w, p = self.worker, self.p
        op = engines.Change(w, dict(type="engine.set", id=TID, key=herdr.recipient(p),
                                    nonce="late", agent="claude", effort="high"))
        async with asyncio.timeout(.2) as op.budget:
            with patch.object(op, "guarded_write") as write:
                with self.assertRaisesRegex(Reject, "unavailable"):
                    await op.command(p, "/model")
                write.assert_not_called()

    async def test_no_retry_with_partial_budget(self):
        with self.terminal([SOLID["editor"]], effort="high") as (op, effects):
            async with asyncio.timeout(4) as op.budget:
                with self.assertRaisesRegex(Reject, "unavailable"):
                    await op.command(self.p, "/model")
            self.assertFalse(effects)

    async def test_clipped_model_notice_needs_mark(self):
        clipped = solid_view(done("claude", "Set model to Haiku 5.5 for this session only with high …"))
        self.assertFalse(engine.screen("claude", clipped, saving=True))
        for solid in (False, True):
            typed, _, high, sonnet, *_ = claude_sequence(solid)
            # Move the saved mark to Sonnet on both sides of Down.
            if solid:
                sonnet = sonnet.rsplit("\n", 1)[0]  # no old status toast
            start = sonnet.replace("✔", " ").replace("Sonnet\x1b[0m  ", "Sonnet\x1b[0m ✔")
            selected = high.replace("✔", " ").replace("Sonnet  ", "Sonnet ✔")
            frames = [SOLID["editor"], typed, start, selected, SOLID["mid-set"], typed, start, SOLID["editor"]]
            with self.terminal(frames, model="haiku") as (op, effects):
                result = await op.execute()
                self.assertEqual((result["status"], result["code"]), ("unknown", "unavailable"))
                self.assertEqual(effects, [MODEL, ["enter"], ["down"], "s", MODEL, ["enter"], ["esc"]])

    async def test_notice_under_lingering_picker(self):
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            # The first occurrence is below the lingering picker. After
            # the editor returns the identical high notice is still there.
            frames = [SOLID["editor"], typed, picker, high, [NOTES["effort-5"], NOTES["send-12"]],
                      typed, picker, SOLID["editor"]]
            with self.terminal(frames, effort="high") as (op, effects):
                result = await op.execute()
                self.assertEqual((result["status"], result["code"]), ("unknown", "unavailable"))
                self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s", MODEL, ["enter"], ["esc"]])

    async def test_staged_budget_releases_lease_and_send(self):
        w, p = self.worker, self.p
        w.acting = set()
        locks = {}
        w.lock = lambda *key: locks.setdefault(key, asyncio.Lock())
        w.persist = lambda *args: asyncio.sleep(0)
        queued = asyncio.Event()
        w.send = lambda _: queued.set()
        op = engines.Change(w, dict(type="engine.set", id=TID, key=herdr.recipient(p),
                                    nonce="covered", agent="claude", effort="high"))
        sender = engines.Action(w, dict(type="send", id=TID, agent="claude", madeAt=engines.now(), nonce="later"))

        async def covered(*args):
            op.issued = op.staged = True
            p["agent_status"] = "blocked"
            raise Reject("prompt_pending")

        # Scale down the real deadline. An unreadable answer claim persists
        # after unblocking, even with the editor fully painted.
        view = solid_view(SOLID["editor"])
        def inspect(_):
            return None, op.staged, ("appearance", 0, op.staged), view

        with (patch.object(arbiter, "directory", return_value=self.shared),
              patch.object(engines, "ACTIVE_LIMIT", 1),
              patch.object(herdr, "resolve", return_value=p),
              patch.object(herdr, "foreground", return_value=333),
              patch.object(op, "inspect", side_effect=inspect),
              patch.object(op, "apply", side_effect=covered)):
            task = asyncio.create_task(op.execute())
            await asyncio.wait_for(queued.wait(), 2)
            send = asyncio.create_task(w.engines.before_send(sender))
            await asyncio.sleep(1.15)
            self.assertTrue(arbiter.engine_waiting(TID))
            self.assertFalse(send.done())
            p["agent_status"] = "working"
            result = await asyncio.wait_for(task, 2)
            self.assertEqual((result["status"], result["code"]), ("unknown", "unavailable"))
            await asyncio.wait_for(send, .5)
            self.assertFalse(arbiter.engine_waiting(TID))
            self.assertNotIn(op, w.engines.changes)

    async def picker_with_observer(self, solid, status, interfere=None):
        # Exercise the actual record, guard and write boundary deterministically.
        # A second observer has a snapshot from before session binding.
        w, p = self.worker, self.p
        p["agent_status"] = status
        op = engines.Change(w, dict(type="engine.set", id=TID, key=herdr.recipient(p),
                                    nonce="observed", agent="claude", effort="medium"))
        op.group = 333
        ready = SOLID["editor"]
        op.last_view = solid_view(ready)
        high = NOTES["effort-5"]
        medium = NOTES["model"]
        if status == "working":
            medium += "\n" + "\n".join(high.splitlines()[-5:])
        else:
            high = "\n".join(high.splitlines()[:-5])
        if not solid:
            high, medium = (overline(s) if status == "working" else s.replace("─", "▔")
                            for s in (high, medium))
        screens = [ready, NOTES["typed"], high, medium, ready, NOTES["typed"], medium, ready]
        effects = []
        observed = []

        def api(method, before_send, guard, **params):
            i = len(effects)
            raw = screens[i]
            note = "usage changed " + str(i)
            if solid and status == "working" and i in (2, 3, 6):
                raw = raw.rsplit("\n", 1)[0] + "\n" + NOTES["effort-7"] + "    " + note
            else:
                raw = "  " + note + "\n\n" + raw
            screens[i] = raw
            parsed, _, stamp, _ = herdr.inspect_dialog(dict(p, agent_session=None), background=True)
            if parsed:
                # Reading the same frame again is idempotent. Binding the
                # current key rotates the appearance even for identical rows.
                self.assertEqual(herdr.inspect_dialog(dict(p, agent_session=None), background=True)[2], stamp)
                self.assertNotEqual(herdr.inspect_dialog(p, background=True)[2], stamp)
                observed.append(i)
            if interfere and i == 2:
                if interfere == "claim":
                    with arbiter.record(TID) as record:
                        record.claim("another device")
                elif interfere == "rows":
                    screens[i] = raw.replace("Fable", "Example")
                elif interfere == "focus":
                    screens[i] = SOLID["mid-model-up-147"]
                elif interfere == "brief page" and not params.get("keys") == ["esc"]:
                    screens[i] = SOLID["help"]
                elif interfere == "foreground" and params.get("keys") != ["esc"]:
                    herdr.foreground.return_value = op.group + 1
            try:
                with guard():
                    before_send()
                    effects.append(params.get("keys", params.get("text")))
            finally:
                if interfere == "brief page":
                    screens[i] = raw
                elif interfere == "foreground":
                    herdr.foreground.return_value = op.group
            return {}

        with (patch.object(arbiter, "directory", return_value=self.shared),
              patch.object(herdr, "resolve", return_value=p),
              patch.object(herdr, "foreground", return_value=op.group),
              patch.object(herdr, "screen", side_effect=lambda *a, **kw: solid_view(screens[len(effects)])),
              patch.object(herdr, "api", side_effect=api)):
            if interfere:
                if interfere == "focus":
                    screens[3] = ready
                with self.assertRaisesRegex(Reject, "prompt_changed"):
                    await op.apply(p, engine.claude_models())
                self.assertEqual(effects, [MODEL, ["enter"]] + ([["esc"]] if interfere == "focus" else []))
            else:
                await op.apply(p, engine.claude_models())
                self.assertEqual(op.observed, dict(HIGH, effort="medium"))
                self.assertEqual(observed, [2, 3, 6])
                self.assertEqual(effects, [MODEL, ["enter"], ["left"], "s", MODEL, ["enter"], ["esc"]])

    async def test_passive_look_during_picker(self):
        for solid in (True, False):
            for status in ("idle", "working"):
                with self.subTest(solid=solid, status=status):
                    await self.picker_with_observer(solid, status)

    async def test_picker_guard_after_rotation(self):
        for change in ("rows", "focus", "claim", "brief page", "foreground"):
            with self.subTest(change=change):
                await self.picker_with_observer(True, "working", change)

    async def test_fresh_command_over_stale_notice(self):
        w, p = self.worker, self.p
        op = engines.Change(w, dict(type="engine.set", id=TID, key=herdr.recipient(p),
                                    nonce="proof", agent="claude", effort="high"))
        old = solid_view(NOTES["before"])
        op.committed_at = 1000
        op.before_source = SimpleNamespace(offset=1, command=HIGH)
        op.remember_notice(engine.screen("claude", old))
        # A changed row of this same assistant turn and a repeated read
        # of the old command cannot prove the save. A later offset can
        # also predate our key or lack a timestamp altogether.
        sources = [SimpleNamespace(offset=2, command=None), op.before_source,
                   SimpleNamespace(offset=3, command=HIGH), SimpleNamespace(offset=4, command=HIGH, at=999),
                   SimpleNamespace(offset=5, command=HIGH, at=1001)]
        card = dict(engine=HIGH)
        def read(*args, **kwargs):
            card["_engine_source"] = sources.pop(0)
            return p, None, None, old, False
        with patch.object(op, "read", side_effect=read), patch.object(w.feeds, "summary", return_value=card):
            await op.confirm_change(p, old, "haiku")
            self.assertFalse(sources)
            self.assertEqual(op.observed, HIGH)
            w.inbox.screen_engine(p, old)
            self.assertEqual(w.inbox.engine(p), HIGH)


def claude_sequence(solid):
    if solid:
        return tuple(SOLID[k] for k in ("mid-typed", "mid-model", "mid-model-right", "mid-model-up",
                                        "mid-switch", "help-60"))
    return (*(MID[k][1] for k in ("midturn-typed", "midturn-model", "mid-adjusted", "mid-sonnet", "mid-switch")),
            SOLID["help"].replace("─", "▔", 180))


class ClaudeTransitions(unittest.TestCase):
    def test_command_erasure_does_not_chase_edits(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=SOLID["editor"])
            # Missing completion forces cleanup. The user edits while the
            # bridge is waiting for the effect of its single Ctrl-U.
            frames.extend(("working", editor("claude", s)) for s in ("/model", "/mod"))
            phone.act("engine.set", "unknown", "draft", **request(phone, effort="high"))
            self.assertEqual(effects, [MODEL, ["ctrl+u"]])
            self.assertEqual(server.screens[TID], editor("claude", "/mod"))

    def test_replaced_while_partial_question_is_open(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=SOLID["editor"])
            frames.append(("blocked", "\n".join(PERMISSION.splitlines()[:-4])))
            old = phone.act("engine.set", "queued", **request(phone, effort="medium"))
            new = phone.act("engine.set", "queued", **request(phone, effort="high"))
            server.change(status="blocked", text=PERMISSION)
            phone.get("inbox", lambda _: "prompt" in phone.cards[TID])
            prompt = phone.cards[TID]["prompt"]
            frames.extend([EFFORT[0], ("working", SOLID["editor"]), *EFFORT])
            phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option="1")
            # Both changes can finish before the answer confirmation.
            phone.wait_card(engine=HIGH)
            phone.send("outcome", nonces=[new["nonce"]])
            self.assertEqual(phone.outcome(new["nonce"])["engine"], HIGH)
            phone.send("outcome", nonces=[old["nonce"]])
            phone.outcome(old["nonce"], "rejected", "replaced")
            self.assertEqual(effects, [MODEL, "1", ["ctrl+u"], MODEL, ["enter"], ["right"], "s"])

    def test_local_edit_while_waiting_for_notice(self):
        with scripted("claude") as (phone, server, effects, frames):
            frames.extend([("idle", NOTES["typed"]), ("idle", NOTES["model"]), ("idle", SOLID["editor"])])
            key = phone.issue("engine.set", **request(phone, model="haiku"))
            eventually(lambda: effects == [MODEL, ["enter"], "s"])
            time.sleep(.2)
            server.change(status="idle", text=editor("claude", "local"))
            time.sleep(.3)
            server.change(status="idle", text=SOLID["editor"])
            phone.outcome(key, "unknown", "prompt_changed")
            self.assertEqual(effects, [MODEL, ["enter"], "s"])

    def test_takeover_ends_navigation(self):
        for solid in (False, True):
            typed, picker, high, sonnet, switch, help_page = claude_sequence(solid)
            other = PERMISSION.replace("Do you want to proceed?", "Different choice?")
            self.assertIsNone(prompts.parse("claude", solid_view(other)))
            changed_question = switch.replace("enter to confirm", "enter to delete")
            self.assertIsNone(prompts.parse("claude", solid_view(changed_question)))
            for after_save, foreign in ((False, help_page), (True, help_page), (False, editor("claude")),
                                        (False, other), (True, other), (True, changed_question)):
                with self.subTest(solid=solid, save=after_save), scripted("claude") as (phone, server, effects, frames):
                    server.change(status="working", text=SOLID["editor"])
                    if after_save:
                        steps = [typed, high, sonnet, foreign]
                        expected = [MODEL, ["enter"], ["up"], "s"]
                        wanted = dict(model="sonnet")
                    else:
                        steps = [typed, picker, foreign]
                        expected = [MODEL, ["enter"], ["right"]]
                        wanted = dict(effort="high")
                    frames.extend(("working", raw) for raw in steps)
                    key = phone.issue("engine.set", **request(phone, **wanted))
                    eventually(lambda: effects == expected and foreign in server.reads)
                    time.sleep(.2)
                    server.change(status="working", text=switch if after_save else high)
                    phone.outcome(key, "unknown", "prompt_changed")
                    self.assertEqual(effects, expected)

    def test_replacement_after_arrow(self):
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            with self.subTest(solid=solid), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=SOLID["editor"])
                other = high.replace("Fable", "Example")
                frames.extend(("working", raw) for raw in (typed, picker, other))
                phone.act("engine.set", "unknown", "prompt_changed", **request(phone, effort="high"))
                self.assertEqual(effects, [MODEL, ["enter"], ["right"]])
                self.assertEqual(server.screens[TID], other)

    def test_cut_frame_preserves_picker(self):
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            with self.subTest(solid=solid), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=SOLID["editor"])
                frames.extend(("working", raw) for raw in (typed, picker, "repainting", MID["mid-set"][1]))
                key = phone.issue("engine.set", **request(phone, effort="high"))
                eventually(lambda: "repainting" in server.reads)
                time.sleep(.15)
                server.change(status="working", text=high)
                self.assertEqual(phone.outcome(key)["engine"], HIGH)
                self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_partial_question_covers_command(self):
        cut = "\n".join(PERMISSION.splitlines()[:-4])
        self.assertIsNone(prompts.parse("claude", solid_view(cut)))
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            with self.subTest(solid=solid), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=SOLID["editor"])
                frames.append(("blocked", cut))
                change = phone.act("engine.set", "queued", **request(phone, effort="high"))
                send = phone.issue("send", text="after")
                server.change(status="blocked", text=PERMISSION)
                phone.get("inbox", lambda _: "prompt" in phone.cards[TID])
                prompt = phone.cards[TID]["prompt"]
                frames.extend(("working", raw) for raw in (typed, SOLID["editor"], editor("claude", "after"),
                              SOLID["editor"], typed, picker, high, MID["mid-set"][1]))
                answer_and_send(phone, prompt, send)
                self.assertEqual(phone.outcome(change["nonce"])["engine"], HIGH)
                self.assertEqual(effects, [MODEL, "1", ["ctrl+u"], "\x1b[200~after\x1b[201~", ["enter"],
                                           MODEL, ["enter"], ["right"], "s"])

    def test_mixed_panel_then_clean_editor(self):
        for solid in (False, True):
            _, picker, _, _, switch, _ = claude_sequence(solid)
            for panel in (picker, switch):
                if not solid:
                    panel = "\n".join(panel.splitlines()[-13:]) + "\n\n" + "\n".join(
                        SOLID["mid-model"].splitlines()[-4:]).replace("─"*60, "─"*119)
                mixed = panel.replace("manual mode on", "manual mode on · esc to interrupt")
                for repaint in (mixed, re.sub("[─▔]{10,}", lambda m: m[0] + m[0][:5], mixed, count=1)):
                    view = solid_view(repaint)
                    self.assertFalse(prompts.clear("claude", view))
                    self.assertIsNone(prompts.draft("claude", view))
                    self.assertTrue(prompts.looks_open("claude", view))
                    self.assertFalse(prompts.safe_to_paste("claude", view))
            with self.subTest(solid=solid), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=mixed)
                phone.wait_card(state="needs_you")
                phone.act("send", "rejected", "prompt_pending", text="no")
                phone.act("stop", "rejected", "prompt_pending")
                self.assertFalse(effects)
                server.change(status="working", text=SOLID["editor"])
                frames.extend([("working", editor("claude", "yes")), ("working", SOLID["editor"])])
                phone.act("send", text="yes")
                self.assertEqual(effects, ["\x1b[200~yes\x1b[201~", ["enter"]])

    def test_background_touching_live_rails(self):
        for solid in (False, True):
            for name in ("tasks", "tasks-60"):
                panel = SOLID[name] if solid else SOLID[name].replace("─", "▔")
                width = len(herdr.parser_text(panel).splitlines()[0])
                rails = "\n".join(SOLID["mid-model"].splitlines()[-4:]).replace("─"*60, "─"*width)
                mixed = panel + "\n\n" + rails.replace("manual mode on", "manual mode on · esc to interrupt")
                view = solid_view(mixed)
                self.assertFalse(prompts.clear("claude", view))
                self.assertTrue(prompts.looks_open("claude", view))
                self.assertIsNone(prompts.draft("claude", view))
                self.assertIsNone(prompts.composer("claude", view))
                # The inset panel shape also protects an unfamiliar footer.
                unknown = solid_view(mixed.replace("esc to close", "other controls"))
                self.assertIsNone(prompts.draft("claude", unknown))
            with scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=mixed)
                phone.wait_card(state="needs_you")
                phone.act("stop", "rejected", "prompt_pending")
                phone.act("send", "rejected", "prompt_pending", text="fill", mode="fill")
                self.assertFalse(effects)

    def test_late_command_paint(self):
        for solid in (False, True):
            typed, picker, high, *_ = claude_sequence(solid)
            with self.subTest(solid=solid), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=SOLID["editor"])
                frames.extend(("working", raw) for raw in (SOLID["editor"], picker, high, MID["mid-set"][1]))
                key = phone.issue("engine.set", **request(phone, effort="high"))
                eventually(lambda: effects == [MODEL])
                time.sleep(.52)
                self.assertEqual(effects, [MODEL])
                server.change(status="working", text=typed)
                self.assertEqual(phone.outcome(key)["engine"], HIGH)
                self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s"])

    def test_command_paints_after_staging(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=SOLID["editor"])
            frames.append(("working", SOLID["editor"]))
            change = phone.issue("engine.set", **request(phone, effort="high"))
            phone.outcome(change, "queued", timeout=6)
            self.assertEqual(effects, [MODEL])
            frames.extend([("working", SOLID["editor"]), *EFFORT])
            server.change(status="working", text=SOLID["mid-typed"])
            self.assertEqual(phone.outcome(change, timeout=6)["engine"], HIGH)
            self.assertEqual(effects, [MODEL, ["ctrl+u"], MODEL, ["enter"], ["right"], "s"])

    def test_prose_above_active_editor(self):
        with scripted("claude") as (phone, server, effects, frames):
            prefix = "Press esc to exit\n\n"
            ready = prefix + "\n".join(NOTES["send-6"].splitlines()[-4:])
            pasted = prefix + "\n".join(NOTES["send-6-typed"].splitlines()[-4:])
            self.assertEqual(prompts.draft("claude", solid_view(pasted.replace(PING, ""))), "")
            for raw in (pasted, pasted.replace("\x1b[7m \x1b[0m", "")):
                self.assertTrue(prompts.holds("claude", solid_view(raw), PING))
            server.change(status="working", text=ready)
            frames.extend([("working", pasted), ("working", ready)])
            phone.act("send", text=PING)
            self.assertEqual(effects, ["\x1b[200~" + PING + "\x1b[201~", ["enter"]])

    def test_clipped_old_notice_expands(self):
        for kept in ("", "  ⎿  Kept model as Haiku 5.5\n\n"):
            with self.subTest(kept=bool(kept)), scripted("claude") as (phone, server, effects, frames):
                server.change(status="working", text=SOLID["mid-set"])
                full = kept + "\n".join([*SOLID["mid-set-147"].splitlines()[:3], NOTES["send-12"].splitlines()[-1]])
                self.assertEqual(engine.screen("claude", solid_view(full)), HIGH)
                self.assertEqual(engine.claude_kept(solid_view(full)), bool(kept))
                frames.extend(("working", raw) for raw in (SOLID["mid-typed"], SOLID["mid-model"],
                              SOLID["mid-model-right"], full, NOTES["typed"], NOTES["model"], SOLID["editor"]))
                key = phone.issue("engine.set", **request(phone, effort="high"))
                phone.outcome(key, "unknown", "unavailable", timeout=5)
                self.assertEqual(effects, [MODEL, ["enter"], ["right"], "s", MODEL, ["enter"], ["esc"]])

    def test_resume_footer_actions(self):
        for name in ("resume", "resume-60"):
            numbers = iter(range(100, 200))
            raw = re.sub("PONG-ONE", lambda _: f"PONG-{next(numbers)}", SOLID[name])
            for action in ("enter to delete", "enter to confirm", "enter to resume · y to approve"):
                old = "enter to resume" if name == "resume" else "ctrl+a to show all projects"
                bad = raw.replace(old, action)
                self.assertIsNone(prompts.parse("claude", solid_view(bad)))

    def test_change_behind_slow_picker(self):
        for cross_client in (False, True):
            with self.subTest(peer=cross_client), scripted("claude") as (phone, server, effects, frames):
                other = Phone(phone.base, server, "desk") if cross_client else phone
                try:
                    server.change(status="working", text=SOLID["editor"])
                    other.wait_card(agent="claude", state="working")
                    frames.extend([EFFORT[0], ("working", SOLID["editor"])])
                    first = phone.issue("engine.set", **request(phone, effort="medium"))
                    eventually(lambda: len(effects) == 2)
                    second = other.issue("engine.set", **request(other, effort="high"))
                    time.sleep(3.4)
                    frames.extend([("working", SOLID["editor"]), *EFFORT])
                    server.change(status="working", text=EFFORT[1][1])
                    phone.outcome(first, "unknown", "unavailable")
                    self.assertEqual(other.outcome(second)["engine"], HIGH)
                    self.assertEqual(effects, [MODEL, ["enter"], ["esc"], MODEL, ["enter"], ["right"], "s"])
                finally:
                    if cross_client:
                        other.finish()

    def test_queued_message_and_replay(self):
        for agent in ("claude", "codex", "agy"):
            with scripted(agent) as (phone, server, effects, frames):
                sources(phone)
                server.change(status="working", text=editor(agent, "local" if agent == "claude" else ""))
                result = phone.act("engine.set", "queued", **request(phone, effort="medium" if agent == "agy" else "high"))
                if agent == "claude":
                    self.assertIn("Mac", result["message"])
                    self.assertNotIn("这一轮结束后", result["message"])
                else:
                    self.assertEqual(result["message"], "这一轮结束后生效。")
                phone.send("outcome", nonces=[result["nonce"]])
                self.assertEqual(phone.outcome(result["nonce"], "queued"), result)
                self.assertFalse(effects)


if __name__ == "__main__":
    unittest.main()
