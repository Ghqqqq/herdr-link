"""Synthetic examples and saved lab frames only. No live terminal or Herdr calls."""
import asyncio
from dataclasses import replace
from pathlib import Path
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from trust_screens import trust_screen
import actions
import arbiter
import herdr
import prompts
import terminal
from actions import Action
from prompts import (Screen, State, Step, clear, composer, holds, live_lines, looks_open, parse, ready, selections,
                     startup_echo)
from wire import Reject


def frame(text, width=120, highlight="open"):
    ansi = text
    # Repaint the selected Ask tab just as Claude does in the captures.
    for row in text.splitlines():
        if row.strip().startswith("Ask  "):
            tabs = re.split(r" {3,}", row.strip()[5:])
            if "Submit answers" in text:
                active = "Submit"
            elif len(tabs) > 1 and "Checks" in row and "Which checks" in text:
                active = tabs[1]
            elif "Palette" in row:
                active = "Palette"
            else:
                active = tabs[0]
            padded = " " + active + ("" if row.endswith(active) else " ")
            ansi = ansi.replace(row, row.replace(padded, "\x1b[7m" + padded + "\x1b[0m", 1))
    if "implementation_plan.md" in text and highlight:
        ansi = text.replace(" " + highlight, " \x1b[7m" + highlight + "\x1b[0m", 1)
    return Screen(text, "\x1b[0m" + ansi + "\x1b[0m", width, max(1, len(text.splitlines())), False)


SCREENS = {}
for path in sorted((HERE / "prompt_screens").glob("*.txt")):
    for name, width, text in re.findall(r"^# (\w+) (\d+)\n(.*?)(?=^# |\Z)", path.read_text(), re.M | re.S):
        SCREENS[path.stem, name] = frame(text.rstrip("\n"), int(width))


def captured(path):
    data = json.loads(path.read_text())
    raw = data["ansi"]
    # Same convention as the worker. A resize can leave rect.width stale.
    plain = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))", "", raw)
    scroll = data["scroll"]
    return Screen(plain, raw, data["rect"]["width"], scroll["viewport_rows"],
                  bool(scroll["offset_from_bottom"] or data["truncated"]))


def repaint(view, old, new):
    assert old in view.ansi
    raw = view.ansi.replace(old, new)
    return replace(view, ansi=raw, text=herdr.parser_text(raw), rows=max(view.rows, len(raw.splitlines())))


def command_screen(agent, name):
    path = HERE / "prompt_screens/pages" / (agent + ".json")
    raw = "\n".join(json.loads(path.read_bytes())[name])
    return Screen(herdr.parser_text(raw), raw, 72 if agent == "claude" else 148, 42, False)


class PlanFiles(unittest.TestCase):
    fixtures = HERE / "prompt_screens" / "plans"
    markdown = (fixtures / "colours.md").read_bytes().decode()

    def setUp(self):
        lab = HERE.parents[2] / ".lab/tmp"
        if lab.is_dir():
            self.home = Path(subprocess.check_output(["mktemp", "-d", lab / "XXXXXX"], text=True).strip())
        else:
            self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(herdr, "HOME", self.home))
        self.enterContext(patch.dict(os.environ, HERDR_LINK_SHARED=str(self.home / "shared"),
                                     HERDR_LINK_CLAUDE_ROOTS="", CLAUDE_CONFIG_DIR=""))
        self.path = self.home / ".claude/plans/colours.md"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(self.markdown)
        self.pane = dict(kind="claude", pane_id="p1", terminal_id="term_plan", unsupported=False)
        self.view = self.enterContext(patch.object(herdr, "screen"))
        self.enterContext(patch.object(herdr, "api", side_effect=AssertionError("no controller")))
        self.top = captured(self.fixtures / "top.json")

    def inspect(self, view):
        self.view.return_value = view
        parsed, pending, stamp, _ = herdr.inspect_dialog(self.pane, background=True)
        self.assertTrue(pending)
        return parsed, stamp

    def test_quiet_frames(self):
        self.pane.update(agent_status="idle")
        quiet = REAL["claude-edit2"]
        self.view.return_value = quiet
        recognize = self.enterContext(patch.object(prompts, "recognize", wraps=prompts.recognize))
        observe = self.enterContext(patch.object(arbiter.Record, "observe", autospec=True,
                                                 side_effect=arbiter.Record.observe))

        def look(*, fresh=True, pending=False, **options):
            recognize.reset_mock()
            _, waiting, stamp, _ = herdr.inspect_dialog(self.pane, background=True, **options)
            self.assertEqual(waiting, pending)
            self.assertEqual(recognize.call_count, int(fresh))
            return stamp

        self.assertEqual(look(), look(fresh=False))
        self.assertEqual((self.view.call_count, observe.call_count), (2, 2))
        for change in (dict(focused=False), dict(ansi=quiet.ansi + "\x1b[0m"),
                       dict(rows=quiet.rows + 1), dict(cols=quiet.cols + 1)):
            self.view.return_value = replace(self.view.return_value, **change)
            look()
            look(fresh=False)
        self.pane.update(agent_session=dict(kind="id", value="next"))
        look()
        look(fresh=False)
        look(command=True)
        look()
        with arbiter.record("term_plan") as record:
            look(record=record)  # launch observation
            recognize.reset_mock()
            herdr.inspect_dialog(self.pane, record=record)
            recognize.assert_called_once()
        for change in (dict(launch_pending=True), dict(launch_pending=False, agent_status="working")):
            self.pane.update(change)
            look()
            look()
        self.pane.update(agent_status="idle")
        look()
        look(fresh=False)
        self.view.return_value = REAL["claude-bash"]
        approval = look(pending=True)
        self.assertEqual(approval, look(pending=True))
        self.view.return_value = quiet
        self.assertNotEqual(approval, look())
        self.view.return_value = frame("repainting")
        look()
        look()

    def test_scrolled_appearance_and_last_look(self):
        expected = None
        with patch.object(os, "read", wraps=os.read) as reads:
            for name in ("top", "middle", "end"):
                screen = captured(self.fixtures / (name + ".json"))
                self.assertTrue(looks_open("claude", screen))
                self.assertIsNone(parse("claude", screen))
                preview = prompts.recognize("claude", screen)
                self.assertEqual(preview.path, "~/.claude/plans/colours.md")
                self.assertEqual((preview.above, preview.below), (name != "top", name != "end"))
                parsed, stamp = self.inspect(screen)
                self.assertEqual(parsed.prompt["detail"], self.markdown)
                self.assertEqual(parsed.actions["2"], [Step(text="2")])
                self.assertEqual(parsed.prompt["options"][1]["role"], "accept")
                self.assertTrue(parsed.prompt["freeText"])
                self.assertNotIn("colours.md", json.dumps(parsed.prompt))
                if expected:
                    self.assertEqual((parsed, stamp), expected)
                expected = parsed, stamp
            self.assertEqual(reads.call_count, 1)
            with arbiter.record("term_plan") as record:
                self.assertEqual(herdr.inspect_dialog(self.pane, record=record)[0], parsed)
            self.assertEqual(reads.call_count, 2)
            self.view.return_value = REAL["claude-edit2"]
            herdr.inspect_dialog(self.pane, background=True)
            self.assertNotEqual(self.inspect(self.top)[1][0], stamp[0])
            self.assertEqual(reads.call_count, 3)

    def test_changed_before_answer(self):
        first, stamp = self.inspect(self.top)
        action = Action(SimpleNamespace(inbox=SimpleNamespace(online=True), serial=1),
                        dict(type="answer", id="term_plan", nonce="plan_once", fp=first.prompt["fp"]))
        for replacement in ("SKY_READY_TWO", "SKY_READY_ONE "):
            # Only the off-screen tail changes. Even an invisible edit matters.
            self.path.write_text(self.markdown.replace("SKY_READY_ONE", replacement))
            with arbiter.record("term_plan") as record, self.assertRaisesRegex(Reject, "prompt_changed"):
                action.check_answer(record, self.pane, first, first.actions["2"][0], 0, stamp, 1)
            changed, current = self.inspect(self.top)
            self.assertNotEqual(current[0], stamp[0])
            self.assertNotEqual(first.base, changed.base)
            self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
            self.assertFalse(ready(first, changed, Step(before=first.state), None))

    def test_narrow_elided_plan(self):
        view = command_screen("claude", "plan-approval")
        plan = prompts.recognize("claude", view)
        self.assertTrue(plan.below and plan.elided)
        self.assertIsNone(parse("claude", view))

        def refusal():
            parsed, _ = self.inspect(view)
            self.assertTrue(parsed.preview)
            self.assertEqual(parsed.actions, {"1": [Step(keys=["esc"])]})
            self.assertEqual(parsed.prompt["options"][0]["role"], "reject")
            self.assertFalse(parsed.prompt["freeText"])

        refusal()
        path = self.path.with_name("bright-quiet-harbor.md")
        path.write_text("Not this plan")
        refusal()
        markdown = "# Before\n\n" + plan.visible + "\n\nAfter\n"
        path.write_text(markdown)
        first, stamp = self.inspect(view)
        self.assertEqual(first.prompt["detail"], markdown)
        self.assertEqual(first.prompt["kind"], "plan")
        self.assertEqual([option["role"] for option in first.prompt["options"]], ["accept_more", "accept"])
        self.assertTrue(first.prompt["options"][0]["label"].endswith("for this session"))
        self.assertEqual(first.actions["2"], [Step(text="2")])
        self.assertEqual(first.actions["text"][0], Step(text="3", commits=False))
        path.write_text(markdown + "Changed off-screen")
        with arbiter.record("term_plan") as record:
            changed, _, current, _ = herdr.inspect_dialog(self.pane, record=record)
        self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
        self.assertNotEqual(current[0], stamp[0])
        self.path.with_name("other-quiet-harbor.md").write_text(markdown)
        refusal()
        self.assertEqual(herdr._plan_location("bright…harbor.md", True)[1], path.name)
        self.assertIsNone(herdr._plan_location("bad…harbor.md", True))
        self.path.with_name("new-plan.md").symlink_to(path)
        self.assertIsNone(herdr._read_plan("…new-plan.md", {}, "", True, elided=True))

    def test_visible_words(self):
        middle = captured(self.fixtures / "middle.json")
        for screen, before, after in [
            (self.top, "to test the plan", "to test a different plan"),
            (self.top, "#4B0082", "#4B0082a"),
            (middle, "#4B0082", "#4B0083"),
            (middle, 'primary = "red"', 'primary = "red"\nextra = "white"'),
            (middle, "secondary", "primary"),
            (captured(self.fixtures / "end.json"), "SKY_READY_ONE", "SKY_READY_TWO"),
        ]:
            with self.subTest(before=before):
                self.path.write_text(self.markdown.replace(before, after))
                self.assertIsNone(self.inspect(screen)[0])
        self.path.write_text(self.markdown)
        for old, new in [("↓", " ↓"), ("↓", ""), ("Yes, manually approve edits", "Yes, always"),
                         ("Would you like to proceed?", "Proceed?"), ("1. Yes", "2. Yes")]:
            self.assertIsNone(self.inspect(frame(self.top.text.replace(old, new)))[0])

    def test_plan_code_is_literal(self):
        middle = captured(self.fixtures / "middle.json")
        compact = re.sub(r" *\| *", "|", self.markdown)
        self.assertTrue(prompts.recognize("claude", middle).matches(compact))
        for shown, other in [("echo hello | wc -c", "echo hello wc -c"),
                             ("    run()", "run()"), ("echo  ok", "echo ok"),
                             ("- flag", "flag"), ("echo $HOME", "echo $OTHER")]:
            with self.subTest(shown=shown):
                line = next(row for row in middle.ansi.splitlines() if "primary = " in row)
                view = repaint(middle, line, "   " + shown)
                self.path.write_text(self.markdown.replace('primary = "red"', shown))
                self.assertEqual(self.inspect(view)[0].actions["2"], [Step(text="2")])
                self.path.write_text(self.markdown.replace('primary = "red"', other))
                self.assertIsNone(self.inspect(view)[0])

    def test_uncut_fallback_and_limits(self):
        screen = SCREENS["claude", "plan"]
        plain = parse("claude", screen)
        self.assertEqual(self.inspect(screen)[0], plain)  # missing
        path = self.path.with_name("retry.md")
        path.write_text(self.markdown)
        self.assertEqual(self.inspect(screen)[0], plain)  # different file
        md = "# Add a **retry** button.\n\n- Test the [error](https://example.org/help) `state`.\n"
        path.write_text(md)
        self.assertEqual(self.inspect(screen)[0].prompt["detail"], md)
        width = len(screen.text.splitlines()[0])
        for line, arrow in ((" Add a retry button.", "↑"), (" Test the error state.", "↓")):
            marked = frame(screen.text.replace(line, line.ljust(width - 1) + arrow))
            self.assertIsNone(parse("claude", marked))
            self.assertEqual(self.inspect(marked)[0].prompt["detail"], md)
        inline = frame(screen.text.replace("retry", "retry ↓"))
        self.assertIn("retry ↓", parse("claude", inline).prompt["detail"])
        exact = self.markdown + "界" * ((24576 - len(self.markdown.encode())) // 3)
        exact += "x" * (24576 - len(exact.encode()))
        self.path.write_text(exact)
        self.assertEqual(self.inspect(self.top)[0].prompt["detail"], exact)
        for raw in ((exact + "x").encode(), self.markdown.encode() + b"\xff", self.markdown.encode() + b"\x00"):
            self.path.write_bytes(raw)
            self.assertIsNone(self.inspect(self.top)[0])
            path.write_bytes(md.encode() + raw)
            self.assertEqual(self.inspect(screen)[0], plain)

    def test_file_boundary(self):
        folder = self.path.parent
        outside = self.home / "elsewhere.md"
        outside.write_text(self.markdown)
        (folder / "redirect.md").symlink_to(outside)
        (folder / "directory.md").mkdir()
        os.mkfifo(folder / "pipe.md")
        (folder / "nested").mkdir()
        (folder / "nested/plan.md").write_text(self.markdown)
        for path in ("~/elsewhere.md", "…colours.md", "~/.claude/plans/missing.md",
                     "~/.claude/plans/../../elsewhere.md", "~/.claude/plans/nested/plan.md",
                     "~/.claude/plans/redirect.md", "~/.claude/plans/directory.md", "~/.claude/plans/pipe.md"):
            with self.subTest(path=path):
                screen = frame(self.top.text.replace("~/.claude/plans/colours.md", path))
                self.assertIsNone(self.inspect(screen)[0])
        with patch.object(os, "getuid", return_value=os.getuid() + 1):
            self.assertIsNone(herdr._read_plan("~/.claude/plans/colours.md", {}, "", True))
        config = self.home / "custom"
        (config / "plans").mkdir(parents=True)
        (config / "plans/colours.md").write_text(self.markdown)
        custom = frame(self.top.text.replace("~/.claude", str(config)))
        self.assertIsNone(self.inspect(custom)[0])
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(config)):
            self.assertEqual(self.inspect(custom)[0].prompt["detail"], self.markdown)
        link = self.home / "other"
        link.mkdir()
        (link / "plans").symlink_to(folder)
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(link)):
            self.assertIsNone(self.inspect(frame(self.top.text.replace("~/.claude", str(link))))[0])


REAL = {path.stem: captured(path) for path in (HERE / "prompt_screens" / "real").glob("*.json")}
FREE_SCREENS = {"agy-ready", "agy-after-reject", "agy-survey-typed", "claude-edit2",
                "claude-multi-after-next", "codex-ready"}
STARTUP = {"agy-start", "claude-trust", "codex-start"}
for name, screen in REAL.items():
    if name not in FREE_SCREENS | STARTUP:
        SCREENS[name.split("-")[0], name] = screen


def read(agent, name, *replacements):
    screen = SCREENS[agent, name]
    if not replacements:
        return parse(agent, screen)
    text = screen.text
    for old, new in replacements:
        if old not in text:
            raise ValueError(old)
        text = text.replace(old, new)
    return parse(agent, frame(text, screen.cols))


def focus(text, number):
    rows = text.splitlines()
    pos = max(i for i, row in enumerate(rows) if re.match(r"^ *[❯›▸>] +(?:\d\.|Next|Submit)", row))
    marker = rows[pos].strip()[0]
    rows[pos] = rows[pos].replace(marker, " ", 1)
    target = max(i for i, row in enumerate(rows) if re.match(r"^ +"+str(number)+r"\. ", row))
    offset = rows[target].index(str(number)+".") - 2
    rows[target] = rows[target][:offset] + marker + rows[target][offset+1:]
    return "\n".join(rows)


def permission_menu(screen, labels, selected=1, *, flush=False):
    """Repaint the numbered controls, preserving the captured body and footer."""
    rows = screen.text.splitlines()
    numbered = [(i, m) for i, s in enumerate(rows)
                if (m := re.match(r"^ *(?:([❯›▸>]) )?(\d)\. ", s))]
    start, first = next((i, m) for i, m in reversed(numbered) if m[2] == "1")
    marker = next(m[1] for i, m in numbered if i >= start and m[1])
    column = first.start(2)
    end = numbered[-1][0] + 1
    while (end < len(rows) and rows[end].strip() and "shift+tab" not in rows[end]
           and (rows[end].startswith(" " * (column + 3)) or (flush and not rows[end][0].isspace()))):
        end += 1
    width = min([screen.cols] + [len(row) for row in rows if re.fullmatch("╌+", row)])
    menu = []
    for i, label in enumerate(labels, 1):
        prefix = (marker if i == selected else " ") + f" {i}. "
        menu.extend(textwrap.wrap(label, width=width - 1, initial_indent=prefix.rjust(column + 3),
                                  subsequent_indent="" if flush else " " * (column + 3), break_on_hyphens=False))
    return frame("\n".join(rows[:start] + menu + rows[end:]), screen.cols)


def claude_repaint(screen, target, value=None):
    """Move the visible marker, then render the corresponding input footer."""
    rows = screen.text.splitlines()
    plan = any(s.strip() == "Ready to code?" for s in rows)
    other = max(i for i, s in enumerate(rows) if re.match(r"^ *(?:❯ )?\d+\. ", s))
    multi = rows[other + 1].strip().strip("❯ ") in ("Next", "Submit")
    number = int(re.search(r"(\d)\.", rows[other])[1])
    if target == number + 1:
        rows = [s.replace("❯", " ", 1) if i >= other - 14 and "❯" in s else s for i, s in enumerate(rows)]
        rows[other+1] = "  ❯    " + rows[other+1].strip()
    else:
        rows = focus(screen.text, target).splitlines()
    if value is not None:
        label = "Tell Claude what to change" if plan else "Type something else"
        rows[other] = rows[other].replace(label, value).replace("[ ]", "[✔]")
    if not plan:
        prefix = "←/→ to switch · " if "←/→ to switch" in screen.text else ""
        if target == number:
            hint = ("enter to confirm" if multi else "enter to submit") + " · ctrl+g to edit in VS Code"
        elif target == number + 1:
            hint = "enter to confirm"
        else:
            hint = "space to toggle" if multi else "enter to select"
        rows = rows[:other + (2 if multi else 1)] + ["", "  " + prefix + hint + " · esc to cancel"]
    return frame("\n".join(rows), max(90, screen.cols))


def notes(screen, value):
    lines = screen.text.splitlines()
    pos = next(i for i, s in enumerate(lines) if "tab to add notes" in s)
    return frame("\n".join(lines[:pos] + ["  › " + value, "", "  tab or esc to clear notes",
                                         "  enter to submit answer"]), screen.cols)


# Expected options are ordered triples. The ordering itself fixes digit bindings.
YES = ("Yes", "accept")
NO = ("No", "reject")
PROCEED = ("Yes, proceed", "accept", "y")
STOP = ("No, and tell Codex what to do differently", "reject", "esc")
FILES = ("Yes, and don't ask again for these files", "accept_more", "a")
CODING = ("Yes, implement this plan", "accept", "Switch to Default and start coding")
STAY = ("No, stay in Plan mode", "reject", "Continue planning with the model")
MANUAL = ("Yes, manually approve edits", "accept")
ACCEPT_EDITS = ("Yes, and switch to accept edits (auto-approve file edits and common file commands) "
                "for this session (shift+tab)", "accept_more")
AUTO = ("Yes, and switch to auto mode · auto mode handles these prompts for you", "accept_more")
USE_AUTO = ("Yes, and use auto mode", "accept_more")
CMD = "Would you like to run the following command?"
EDITS = "Would you like to make the following edits?"


def neutral(label, hint=None):
    return (label, "neutral", hint) if hint else (label, "neutral")


def paste(state):
    return [Step(text="$text"), Step(keys=["enter"], recheck=True, before=replace(state, draft="$text"))]


def nav(state, n, final):
    path = []
    pos = int(state.focus)
    while pos != n:
        path.append(Step(["up" if n < pos else "down"], commits=False, recheck=bool(path),
                         before=replace(state, focus=str(pos)) if path else None))
        pos += -1 if n < pos else 1
    return path + [Step([final], recheck=bool(path), before=replace(state, focus=str(n)) if path else None)]


class Examples(unittest.TestCase):
    seen = set()

    def check(self, agent, name, kind, title, detail=None, options=(), *, note=None, step=None, diff=None,
              selected=1, checked=(), mode="", navkey=None, bindings=None, draft="", refuse_only=False):
        with self.subTest(agent=agent, name=name):
            self.seen.add((agent, name))
            result = read(agent, name)
            self.assertIsNotNone(result)
            opt = []
            state = State(str(selected) if options else None, checked, draft, mode)
            self.assertEqual(result.state, state)
            actions = {}
            for i, (label, role, *hint) in enumerate(options, 1):
                oid = "continue" if mode == "multi" and i == len(options) else str(i)
                obj = dict(id=oid, label=label, role=role)
                if mode == "multi" and oid != "continue":
                    obj["checked"] = oid in checked
                if hint:
                    obj["hint"] = hint[0]
                opt.append(obj)
                if oid == "continue":
                    actions[oid] = nav(state, i + 1, "enter") if agent == "claude" else [Step(keys=["enter"])]
                elif navkey:
                    actions[oid] = nav(state, i, navkey)
                    if agent == "agy" and i == 3 and selected == 1:
                        actions[oid] = [Step(["down"], commits=False),
                                        Step(["down"], recheck=True, before=replace(state, focus="2"), commits=False),
                                        Step(["enter"], recheck=True, before=replace(state, focus="3"))]
                elif bindings:
                    key = bindings[i - 1]
                    actions[oid] = [Step(keys=["esc"])] if key == "esc" else [Step(text=key)]
                else:
                    actions[oid] = [Step(text=oid)]
            if agent == "claude" and mode in ("plan", "choice", "multi"):
                editor = len(options) + (0 if mode == "multi" else 1)
                if selected == editor:
                    for i in range(1, editor):
                        actions[str(i)] = nav(state, i, "space" if mode == "multi" else "enter")
                if not draft:
                    selected_state = replace(state, focus=str(editor))
                    edits = []
                    if selected != editor:
                        if mode == "plan":
                            edits.append(Step(text=str(editor), commits=False))
                        else:
                            edits.extend(nav(state, editor, "enter")[:-1])
                    edits.append(Step(text="$text", recheck=bool(edits), before=selected_state if edits else None))
                    marked = checked + (str(editor),) if mode == "multi" else checked
                    pasted = replace(selected_state, draft="$text", checked=marked)
                    if mode == "multi":
                        edits.append(Step(["down"], recheck=True, before=pasted, commits=False))
                        pasted = replace(pasted, focus=str(editor + 1))
                    edits.append(Step(["enter"], recheck=True, before=pasted))
                    actions["text"] = edits
                elif kind == "plan":
                    note = "Draft: " + draft
                else:
                    detail = ((detail + "\n") if detail else "") + draft
            if kind == "text":
                actions["text"] = paste(state)
            elif name == "agy-question":
                editor = replace(state, focus="4", mode="write-in")
                steps = nav(state, 4, "enter")
                steps[-1].commits = False
                actions["text"] = steps + [Step(text="$text", recheck=True, before=editor),
                                          Step(["enter"], recheck=True, before=replace(editor, draft="$text"))]
            elif kind == "choice" and agent == "codex":
                editor = replace(state, mode="notes")
                actions["text"] = [Step(keys=["tab"], commits=False),
                                   Step(text="$text", before=editor, recheck=True),
                                   Step(keys=["enter"], before=replace(editor, draft="$text"), recheck=True)]
            if refuse_only:
                opt = [o for o in opt if o["role"] == "reject"]
                actions = {o["id"]: actions[o["id"]] for o in opt}
            prompt = dict(title=title, kind=kind, options=opt, freeText="text" in actions,
                          assurance="checked")
            if mode == "multi":
                prompt["multi"] = True
            if detail:
                prompt["detail"] = detail
            if note:
                prompt["note"] = note
            if step:
                prompt["step"] = step
            if diff:
                prompt["diff"] = diff
            self.assertRegex(result.base, r"^[0-9a-f]{64}$")
            self.assertRegex(result.prompt["fp"], r"^[0-9a-f]{64}$")
            self.assertEqual(result.prompt, dict(prompt, fp=result.prompt["fp"]))
            self.assertEqual(actions, result.actions)
            self.assertTrue(looks_open(agent, SCREENS[agent, name]))
            self.assertEqual(live_lines(agent, SCREENS[agent, name]), [])

    def test_examples(self):
        self.check("codex", "command", "approval", CMD, "make test UNIT=cart",
                   [PROCEED, ("Yes, and don't ask again for this command in this session", "accept_more", "a"),
                    ("Yes, and don't ask again for commands that start with `make test`", "accept_more", "p"),
                    ("No, continue without running it", "reject", "d"), STOP],
                   note="Verify the local build", bindings=["y", "a", "p", "d", "esc"])
        self.check("codex", "command46", "approval", CMD, "python tools/render_notes.py --locale\nfr --check",
                   [PROCEED, ("Yes, and don't ask again for commands that start with `python tools`",
                              "accept_more", "p"), STOP], selected=2, bindings=["y", "p", "esc"])
        once = ("Yes, just this once", "accept", "y")
        conversation = ("Yes, and allow this host for this conversation", "accept_more", "a")
        self.check("codex", "network", "approval", 'Do you want to approve network access to "updates.example.org"?',
                   None,
                   [once, conversation, ("Yes, and allow this host in the future", "accept_more", "p"), STOP],
                   note="Check the release channel", bindings=["y", "a", "p", "esc"])
        self.check("codex", "network46", "approval", 'Do you want to approve network access to "api.example.org"?',
                   None, [once, conversation, STOP], selected=2, bindings=["y", "a", "esc"])
        self.check("codex", "edits", "approval", EDITS,
                   "~/demo/guide.md", [PROCEED, FILES, STOP],
                   note="Update the example snippets", bindings=["y", "a", "esc"], refuse_only=True)
        self.check("codex", "edits46", "approval", EDITS,
                   "~/demo/docs/handbook.md", [PROCEED, FILES, (STOP[0], "reject", "n")],
                   note="Apply proposed file edits", selected=3, bindings=["y", "a", "n"], refuse_only=True)
        self.check("codex", "choice", "choice", "Which renderer should we use?", "Notes for: Canvas",
                   [neutral("Canvas", "Draw on demand"), neutral("SVG", "Save each path separately")],
                   step="1/2", mode="choice")
        self.check("codex", "choice46", "choice", "Which export format should the script use for the April report?",
                   "Notes for: JSON", [neutral("CSV", "Smaller, easy to inspect"),
                                       neutral("JSON", "Retain the original value types")],
                   step="1/1", selected=2, mode="choice")
        self.check("codex", "plan", "plan", "Implement this plan?", None, [CODING,
                   ("Yes, clear context and implement", "accept", "Start a fresh thread"), STAY], navkey="enter", refuse_only=True)
        self.check("codex", "plan46", "plan", "Implement this plan?", "Split the renderer and add a smoke test.",
                   [CODING, ("Yes, clear context and implement", "accept", "Fresh thread with this plan"), STAY],
                   selected=2, navkey="enter")

        self.check("claude", "command", "approval", "Bash command", "make index",
                   [YES, ("Yes, and don’t ask again for: make index *", "accept_more"),
                    ("Yes, and switch to auto mode · auto mode handles these prompts for you", "accept_more"), NO],
                   note="Refresh the sample index")
        self.check("claude", "command46", "approval", "Bash command",
                   "python scripts/publish_report.py --format markdown --check",
                   [YES, ("Yes, and always allow access to /tmp from this project", "accept_more"), NO],
                   note="Check a report", selected=2)
        self.check("claude", "edits", "approval", "Do you want to make this edit to src/theme.css?", "src/theme.css",
                   [YES, ACCEPT_EDITS, NO],
                   diff="--- a/src/theme.css\n+++ b/src/theme.css\n@@ -1,1 +1,1 @@\n-body { color: gray }\n+body { color: white }")
        self.check("claude", "edits46", "approval", "Do you want to create docs/new-handbook.md?",
                   "docs/new-handbook.md", [YES, NO],
                   diff="--- /dev/null\n+++ b/docs/new-handbook.md\n@@ -0,0 +1,1 @@\n+Guide to making a release")
        self.check("claude", "choice", "choice", "Which palette works better for print?", None,
                   [neutral("Warm gray", "Reduced ink usage"), neutral("Deep blue", "Higher contrast")],
                   step="2/2", mode="choice")
        self.check("claude", "choice46", "choice", "Which destination should we use for the nightly build?",
                   None, [neutral("Staging", "Test distribution only"), neutral("Sandbox", "Local users only")],
                   step="1/1", selected=2, mode="choice")
        toggles = [neutral("[✔] Lint", "Check formatting"), neutral("[ ] Unit", "Check the API"), neutral("Submit")]
        self.check("claude", "multi", "choice", "Which tests should run?", None, toggles,
                   step="1/1", checked=("1",), mode="multi")
        self.check("claude", "multi46", "choice", "Which checks should we include in the release build?",
                   None, toggles, step="1/1", checked=("1",), selected=2, mode="multi")
        self.check("claude", "review", "choice", "Submit answers", "Output:  CSV\nChecks:  Lint, Unit",
                   [neutral("Submit answers"), ("Cancel", "reject")])
        self.check("claude", "plan", "plan", "Would you like to proceed?",
                   "Add a retry button.\nTest the error state.",
                   [("Yes, auto-accept edits", "accept_more"), MANUAL], mode="plan")
        self.check("claude", "plan46", "plan", "Would you like to proceed?",
                   "Save pending changes when the user\nswitches tabs.",
                   [USE_AUTO, MANUAL], selected=2, mode="plan")
        for name, title in [("text", "What short label should we use?"),
                            ("text46", "What short label should we use for the detail header?")]:
            self.check("claude", name, "choice", title, None,
                       [neutral("Title", "Primary"), neutral("Name", "Secondary")],
                       step="1/1", selected=3, mode="choice")

        self.check("agy", "command", "approval", "Run this command?", "python -m unittest tests.test_calendar",
                   [("Yes, run command", "accept"),
                    ("Yes, and always allow for commands that start with 'python' (Persist to user)", "accept_more"),
                    ("No, decline", "reject")])
        self.check("agy", "command46", "approval", "Run this command?", "python tools/render_changes.py\n--dry-run",
                   [("Yes, run command", "accept"), ("No, cancel", "reject")], selected=2)
        self.check("agy", "edits", "approval", "Accept this file edit?", "src/main.py",
                   [("Yes, accept this change", "accept"), ("No, reject this change", "reject")],
                   diff="--- a/src/main.py\n+++ b/src/main.py\n@@ -3 +3 @@\n-print(4)\n+print(5)")
        self.check("agy", "edits46", "approval", "Allow creation of this file?",
                   "~/exports/april.txt",
                   [("Yes, allow creation", "accept"), ("Yes, and always allow non-workspace access", "accept_more"),
                    ("No, deny creation", "reject")], selected=2,
                   diff="--- /dev/null\n+++ b/~/exports/april.txt\n@@ -0,0 +1,1 @@\n+April results")
        self.check("agy", "pending", "approval", "Accept this file edit?",
                   '~/sample/greeting.py  +1 -1\n  4 -   return "Good morning"\n  4 +   return "Welcome"',
                   [("Yes, accept this change", "accept"), ("No, reject this change", "reject")])
        self.check("agy", "pending46", "approval", "Allow creation of this file?",
                   "~/exports/records.py",
                   [("Yes, allow creation", "accept"), ("Yes, and always allow non-workspace access", "accept_more"),
                    ("No, deny creation", "reject")], note="outside workspace",
                   diff="--- /dev/null\n+++ b/~/exports/records.py\n@@ -0,0 +1,2 @@\n"
                        "+def clean(row):\n+    return row.strip()")
        for name, preview in [
            ("plan", "# Batch imports\n\nKeep the old import route available until integration tests pass."),
            ("plan46", "# Batch imports\nKeep the old route until the import integration tests pass."),
        ]:
            self.check("agy", name, "plan", "implementation_plan.md", preview,
                       [("Approve", "accept", "y"), ("Reject", "reject", "n")],
                       mode="artifact", selected="open", bindings=["y", "n"])
        self.check("agy", "choice", "choice", "Which environment should the smoke test use?", None,
                   [neutral("Local", "No network"), neutral("Staging", "Shared resources")],
                   step="1/3", mode="choice", navkey="enter")
        self.check("agy", "choice46", "choice", "Which report should we add to the automatic checks?",
                   None, [neutral("Coverage"), neutral("Memory")], step="2/3", selected=2,
                   mode="choice", navkey="enter")
        self.check("agy", "multi", "choice", "Which locales should be bundled?", None,
                   [neutral("[ ] French"), neutral("[x] German"), neutral("Select")],
                   step="1/1", mode="multi", checked=("2",), navkey="space")
        self.check("agy", "multi46", "choice", "Which languages should we include in the preview?", None,
                   [neutral("[x] German"), neutral("[ ] Polish"), neutral("Select")],
                   step="1/1", mode="multi", checked=("1",), selected=2, navkey="space")
        for agent, name, question, step in [
            ("codex", "text", "Which folder contains the report?", "2/2"),
            ("codex", "text46", "What name should the weekly summary use in the subject line?", "1/1"),
            ("agy", "text", "What is the name of the local test folder?", "1/1"),
            ("agy", "text46", "Which heading should we use for the next section?", "1/2"),
        ]:
            self.check(agent, name, "text", question, step=step, mode="text")
        self.captures()
        self.assertEqual(set(SCREENS), self.seen)


    def captures(self):
        self.assertEqual(len(REAL), 38)
        for name in FREE_SCREENS:
            with self.subTest(name=name):
                agent = name.split("-")[0]
                self.assertIsNone(parse(agent, REAL[name]))
                self.assertFalse(looks_open(agent, REAL[name]))
        for name in STARTUP:
            agent = name.split("-")[0]
            self.assertEqual(parse(agent, REAL[name]).trust.folder, PROJECT)
            self.assertTrue(looks_open(agent, REAL[name]))
        self.check("claude", "claude-hook-bash", "approval", "Bash command",
                   "mkdir -p out_a && date > out_a/stamp.txt",
                   [YES, ("Yes, and don't ask again for mkdir -p out_a and date commands in "
                          "/Users/dem/Documents/herdr-link/.lab/proj", "accept_more"), AUTO, NO],
                   note="Create out_a directory and write date stamp file")
        curl = 'curl -s "https://example.com/api/users?token=abc" -o /tmp/out.json'
        self.check("claude", "claude-bash", "approval", "Bash command",
                   curl + " && git diff main...HEAD -- calc.py",
                   [YES, ("Yes, and don’t ask again for: " + curl, "accept_more"), AUTO, NO],
                   note="Fetch users JSON to /tmp/out.json and show calc.py diff vs main")
        long_command = ('python3 -c "import json,sys; print(json.dumps({\'path\':\'/usr/local/share/demo/config.json\','
                        "'items':[1,2,3],'note':'a fairly long argument so that this command wraps over several "
                        'rows in the dialog\'}))" > /tmp/lab-long.json')
        for name in ("claude-long", "claude-long-46"):
            self.check("claude", name, "approval", "Bash command",
                       long_command,
                       [YES, ("Yes, and always allow access to /tmp from this project", "accept_more"), AUTO, NO],
                       note="Write a JSON sample to /tmp/lab-long.json via python3")
        self.assertEqual(read("claude", "claude-long"), read("claude", "claude-long-46"))
        self.check("claude", "claude-create", "approval", "Do you want to create notes.md?", "notes.md",
                   [YES, ACCEPT_EDITS, NO], diff=(
                       "--- /dev/null\n+++ b/notes.md\n@@ -0,0 +1,3 @@\n"
                       "+- `calc.py`: `add` now returns `a + b`; it previously returned `a - b`.\n"
                       "+- `calc.py`: `total` gained a docstring describing its sum behavior.\n"
                       "+- A curl-and-diff command was rejected by the user, so it was not run and no output was produced."))
        self.check("claude", "claude-edit", "approval", "Do you want to make this edit to calc.py?", "calc.py",
                   [YES, ACCEPT_EDITS, NO], diff=(
                       "--- a/calc.py\n+++ b/calc.py\n@@ -1,6 +1,7 @@\n def add(a, b):\n"
                       "-    return a - b\n+    return a + b\n \n \n def total(items):\n"
                       '+    """Return the sum of all numbers in ``items``."""\n     return sum(items)'))
        self.check("claude", "claude-question", "choice", "Which output format should be used?", None, [
            neutral("JSON", "Machine-readable structured output, easy to parse in scripts and other tools."),
            neutral("CSV", "Flat comma-separated rows, good for spreadsheets and simple tabular data."),
            neutral("Markdown", "Human-readable formatted text with headings and tables, good for reports and docs.")],
            step="1/2", mode="choice")
        versions = [neutral("3.12", "Older, widely deployed release."),
                    neutral("3.13", "Newer release with a broad support window."),
                    neutral("3.14", "The most recent of these three.")]
        for name in ("claude-q1", "claude-other", "claude-other-draft", "claude-other-60"):
            self.check("claude", name, "choice", "Which Python version should the subtract function in calc.py target?",
                       None, versions, step="1/1", mode="choice", selected=1 if name == "claude-q1" else 4,
                       draft="3.11 please" if name.endswith(("draft", "60")) else "")
        for name, checked, selected, draft, many in [
            ("claude-multi", (), 1, "", True),
            ("claude-multi-checked", ("1",), 1, "", True),
            ("claude-m0", (), 1, "", False),
            ("claude-multi-other-focus", ("1",), 4, "", False),
            ("claude-multi-other-draft", ("1", "4"), 4, "format check", False),
            ("claude-multi-next-focus", ("1", "4"), 5, "format check", False),
        ]:
            checks = [
                neutral(("[✔]" if checked else "[ ]") + " Lint",
                        "Static style and error checks for code quality issues, without running the code."),
                neutral("[ ] Tests", "Run the test suite to confirm behavior matches expectations."),
                neutral("[ ] Types", "Static type checking to catch type mismatches before runtime."),
                neutral("Next" if many else "Submit")]
            self.check("claude", name, "choice", "Which checks should be run?", None, checks,
                       step="2/2" if many else "1/1", selected=selected, mode="multi", checked=checked, draft=draft)
        self.check("claude", "claude-review", "choice", "Submit answers", "Output format:  CSV\nChecks:         Lint",
                   [neutral("Submit answers"), ("Cancel", "reject")])
        subtract = ("Context: calc.py needs a subtraction function.\n"
                    "1. In calc.py, add def subtract(a, b): return a - b right after add, in the same style.\n"
                    '2. Verify: python3 -B -c "from calc import subtract; assert subtract(5, 3) == 2"')
        rename = ("Context: Rename add to plus in calc.py (target Python 3.11); no other references found.\n"
                  "1. In calc.py, change def add(a, b): to def plus(a, b):.\n"
                  '2. Verify: python3 -B -c "import calc; assert calc.plus(2,\n   3) == 5 and not hasattr(calc, \'add\')"')
        for name in ("claude-plan", "claude-plan2", "claude-plan-feedback", "claude-plan-feedback-draft"):
            self.check("claude", name, "plan", "Would you like to proceed?",
                       subtract if name == "claude-plan" else rename,
                       [USE_AUTO, MANUAL], mode="plan",
                       selected=3 if "feedback" in name else 1,
                       draft="keep the old name as an alias" if name.endswith("draft") else "")
        cmd = r"touch notes_a.txt && printf 'token=%s\n' abc >> /tmp/demo-lab.txt"
        self.check("codex", "codex-cmd", "approval", CMD, cmd,
                   [PROCEED, ("Yes, and don't ask again for commands that start with `" + cmd + "`",
                              "accept_more", "p"), STOP], bindings=["y", "p", "esc"],
                   note="Environment: local\n\nThe sandbox blocked writing notes_a.txt. Allow Codex to run "
                        "the exact command outside the sandbox?")
        self.check("codex", "codex-edit", "approval", EDITS,
                   "/Users/dem/Documents/herdr-link/.lab/proj/calc.py\n• Edited calc.py (+1 -0)\n"
                   '    2 +    """Return the sum of a and b."""\n    + Show details',
                   [PROCEED, FILES, STOP], note="Apply proposed file edits", bindings=["y", "a", "esc"])
        for name, folder in [("agy-command", "agy_b"), ("agy-command-deny", "agy_c")]:
            cmd = f"mkdir -p {folder} && date > {folder}/stamp.txt"
            prefix = f"for commands that start with '{cmd}'"
            options = [("Yes, run command", "accept"),
                       (f"Yes, and always allow in this conversation {prefix}", "accept_more"),
                       (f"Yes, and always allow {prefix} (Persist to settings.json)", "accept_more"),
                       ("No, cancel", "reject")]
            if name.endswith("-deny"):
                options += [("No, and always deny " + prefix + " in this conversation", "neutral"),
                            ("No, and always deny " + prefix + " (Persist to settings.json)", "neutral")]
            self.check("agy", name, "approval", "Run this command?", cmd, options)
        folder = "/Users/dem/Documents/herdr-link/.lab/proj/"
        self.check("agy", "agy-edit", "approval", "Accept this file edit?", folder + "calc.py",
                   [("Yes, accept this change", "accept"), ("No, reject this change", "reject")],
                   diff=(f"--- {folder}calc.py\n+++ {folder}calc.py\n@@ -1,3 +1,3 @@\n def add(a, b):\n"
                         '-    """Return the sum of ``a`` and ``b``."""\n+    """Return a plus b."""\n     return a + b'))
        self.check("agy", "agy-create", "approval", "Allow creation of this file?", folder + "agy_todo.md",
                   [("Yes, allow creation", "accept"), ("No, deny creation", "reject")],
                   diff=(f"--- /dev/null\n+++ {folder}agy_todo.md\n@@ -0,0 +1,2 @@\n"
                         "+- Review `calc.py` docstrings for consistency.\n"
                         "+- Clean up temporary demo files when finished."))
        self.check("agy", "agy-question", "choice", "Which output format would you like to use?", None, [
            neutral("(Recommended) JSON", "Structured key-value format ideal for APIs and nested data."),
            neutral("CSV", "Flat, comma-separated tabular format ideal for spreadsheets."),
            neutral("Markdown", "Human-readable formatted text ideal for docs and reports.")],
            step="1/1", mode="choice", navkey="enter")


# Cleaned captures, grouped by CLI. Keep the original rect even when the
# controlling terminal rendered a different width. Preserve the captured
# tab and label SGR when mutating other rows.
def lab_frame(ansi, cols, rows, scrolled=False):
    raw = "\n".join(ansi)
    return Screen(re.sub(r"\x1b\[[0-9;]*m", "", raw), raw, cols, rows, scrolled)


LAB = {(path.stem, name): lab_frame(**data)
       for path in sorted((HERE / "prompt_screens" / "lab").glob("*.json"))
       for name, data in json.loads(path.read_text()).items()}
LAB_REFUSED = {("agy", "clipped-footer"): True, ("agy", "scrolled"): True,
               ("agy", "running"): False, ("codex", "collapsed"): True}  # unstyled editor
PROJECT = "/Users/dem/Documents/herdr-link/.lab/proj"


def lab_prompt(agent, name):
    return parse(agent, LAB[agent, name])


class LiveLayouts(unittest.TestCase):
    def test_checked_patch_needs_changes_and_destination(self):
        for title in ("~/demo/guide.md", "unavailable"):
            hidden = read("codex", "edits", ("~/demo/guide.md", title))
            self.assertEqual([o["role"] for o in hidden.prompt["options"]], ["reject"])
            self.assertEqual(hidden.actions, {"3": [Step(keys=["esc"])]})
        for name in ("edit", "create"):
            shown = lab_prompt("codex", name)
            self.assertIn("Mercury", shown.prompt["detail"])
            self.assertEqual(shown.actions["1"], [Step(text="y")])
        wrong = repaint(LAB["codex", "edit"], "Edited ink22.md", "Edited other.md")
        self.assertNotIn("1", parse("codex", wrong).actions)

    def test_agy_path_only_allows_refusal(self):
        for name, reject in (("edits", "2"), ("edits46", "3")):
            view = SCREENS["agy", name]
            lines = [s for s in view.text.splitlines() if not s.strip().startswith(("--- ", "+++ ", "@@ ", "+", "-"))]
            parsed = parse("agy", frame("\n".join(lines), view.cols))
            self.assertEqual([o["role"] for o in parsed.prompt["options"]], ["reject"])
            self.assertEqual(parsed.actions, {reject: [Step(text=reject)]})

    def test_countdown_is_not_a_new_question(self):
        view = SCREENS["codex", "choice"]
        original = parse("codex", view)
        for time in ("1m 00s", "59s", "1s"):
            timed = repaint(view, "unanswered)", "unanswered) · auto-resolves in " + time)
            self.assertEqual(original, parse("codex", timed))
        self.assertIsNone(parse("codex", repaint(view, "unanswered)", "unanswered) · auto-resolves in 0s")))

    def test_incomplete_plan_only_offers_stay(self):
        parsed = read("codex", "plan")
        self.assertEqual([o["role"] for o in parsed.prompt["options"]], ["reject"])
        self.assertEqual(set(parsed.actions), {"3"})

    def test_plan_with_its_time_and_its_markdown(self):
        view = SCREENS["codex", "plan46"]
        timed = repaint(view, "smoke test.", "smoke test.\n\n  Worked for 2s • 03:48")
        shown = parse("codex", timed)
        self.assertEqual(shown.prompt["detail"], "Split the renderer and add a smoke test.")
        source = "Split the **renderer** and\nadd a `smoke test`."
        self.assertEqual(prompts.codex_plan(shown, ("spring", source), bool).prompt["detail"], source)
        for other in (None, ("spring", "Drop the renderer.")):
            self.assertIs(prompts.codex_plan(shown, other, bool), shown)

    def test_adjacent_preview(self):
        for caption in ("Show details", "Show diff", "显示详情"):
            with self.subTest(caption=caption):
                edit, create = [repaint(LAB["codex", n], "Show details", caption) for n in ("edit", "create")]
                first = parse("codex", edit)
                self.assertEqual(first.actions["1"], [Step(text="y")])
                for other in (create, repaint(edit, "Jupiter", "Neptune")):
                    changed = parse("codex", other)
                    self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
                clipped = lab_frame(edit.ansi.splitlines()[1:], edit.cols, edit.rows)
                self.assertIsNone(parse("codex", clipped))
                self.assertTrue(looks_open("codex", clipped))
        edit = LAB["codex", "edit"]
        changed_marker = repaint(edit, "    + Show details", "▶ 显示详情")
        changed_line = repaint(changed_marker, "Jupiter", "Neptune")
        self.assertNotEqual(parse("codex", changed_marker).prompt["fp"], parse("codex", changed_line).prompt["fp"])
        two = frame("• Added notes.md (+1 -0)\n    1 +Notes\n    + Show diff\n\n" + edit.text)
        self.assertNotEqual(parse("codex", two).prompt["fp"],
                            parse("codex", repaint(two, "+Notes", "+Other")).prompt["fp"])

    def test_plan_previews(self):
        code = repaint(SCREENS["agy", "plan"], "tests pass.", "tests pass.\n    │ ```js\n    │ ...items,\n    │ ```")
        self.assertIn("...items,", parse("agy", code).prompt["detail"])
        for omission in ("… 6 more lines", "... 6 more lines", "… 6 more rows", "… 还有 6 行",
                         "… 6 lines hidden", "…", "[6 more lines]", "6 lines hidden"):
            with self.subTest(omission=omission):
                view = repaint(SCREENS["agy", "plan"], "tests pass.", "tests pass.\n    │ " + omission)
                self.assertIsNone(parse("agy", view))
                self.assertTrue(looks_open("agy", view))
        for heading in ("Proposed Plan", "Suggested Plan", "拟议方案"):
            view = frame(heading + "\n  Step one\n\n" + SCREENS["codex", "plan"].text)
            first = parse("codex", view)
            changed = parse("codex", repaint(view, "Step one", "Step two"))
            self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
            self.assertFalse(ready(first, changed, first.plan_choices[1]["2"][-1], None))

    def test_all_lab_frames(self):
        self.assertEqual(len(LAB), 101)
        for key, screen in LAB.items():
            agent, name = key
            with self.subTest(agent=agent, name=name):
                first = parse(agent, screen)
                self.assertEqual(looks_open(agent, screen), LAB_REFUSED.get(key, True))
                if key in LAB_REFUSED:
                    self.assertIsNone(first)
                    continue
                self.assertIsNotNone(first)
                self.assertEqual(live_lines(agent, screen), [])
                self.assertIsNone(parse(agent, replace(screen, scrolled=True)))
                self.assertEqual(first, parse(agent, replace(screen, cols=45)))
                noisy = lab_frame(["✻ Running… 12s · 400 tokens"] + screen.ansi.splitlines(),
                                  screen.cols, screen.rows + 1)
                self.assertEqual(first, parse(agent, noisy))
                closed = frame(screen.text + "\n  ⎿  Done\n───────\n› New message\n───────")
                self.assertIsNone(parse(agent, closed))
                self.assertFalse(looks_open(agent, closed))
                p = first.prompt
                self.assertEqual(p["assurance"], "checked")
                ids = [o["id"] for o in p["options"]]
                self.assertEqual(set(first.actions), set(ids) | ({"text"} if p["freeText"] else set()))
                self.assertNotIn("text", ids)
                if p["kind"] == "approval":
                    self.assertEqual([o["role"] for o in p["options"]],
                                     ["accept"] + ["accept_more"] * (len(ids)-2) + ["reject"])
                    self.assertEqual(ids, list(map(str, range(1, len(ids)+1))))
                    if agent == "codex":
                        grant = "a" if name in ("create", "edit") else "p"
                        expected = {"1": [Step(text="y")], "2": [Step(text=grant)], "3": [Step(["esc"])]}
                    else:
                        expected = {i: [Step(text=i)] for i in ids}
                    self.assertEqual(first.actions, expected)
                elif p["kind"] == "plan":
                    self.assertEqual([(o["label"], o["role"]) for o in p["options"]], [USE_AUTO, MANUAL])
                    self.assertEqual(first.actions["2"], [Step(text="2")])
                    self.assertEqual(first.actions["text"][0], Step(text="3", commits=False))
                    self.assertTrue(p["freeText"])
                else:
                    self.assertEqual(p["kind"], "choice")
                    if agent == "codex":
                        self.assertEqual(ids.pop(), "skip")
                        self.assertEqual(first.actions["skip"], [Step(["ctrl+]"])])
                    roles = ["neutral", "reject"] if name.endswith("-review") else ["neutral"] * len(ids)
                    self.assertEqual([o["role"] for o in p["options"]], roles + (["reject"] if agent == "codex" else []))
                    self.assertEqual(p["freeText"], not name.endswith("-review"))
                    for oid in ids:
                        steps = first.actions[oid]
                        if agent == "claude" and oid != "continue":
                            self.assertEqual(steps, [Step(text=oid)])
                        elif agent in ("agy", "codex") and oid != "continue":
                            target, start = int(oid), int(first.state.focus)
                            self.assertEqual(len(steps), abs(target-start)+1)
                            self.assertEqual([s.keys for s in steps[:-1]],
                                             [["up" if start > target else "down"]] * abs(target-start))
                            self.assertEqual(steps[-1].keys, ["space" if first.state.mode == "multi" else "enter"])
                        else:
                            self.assertEqual(steps[-1].keys, ["enter"])
                for steps in first.actions.values():
                    self.assertTrue(steps[-1].commits)
                    for step in steps[1:]:
                        self.assertTrue(step.recheck)
                        self.assertIsNotNone(step.before)
                        self.assertFalse(ready(first, None, step, "test"))
                        self.assertFalse(ready(first, first, step, "test"))

    def test_several_choices(self):
        for agent, name, target, keys in [
                ("claude", "fruits-checked", ["1"], ["down"] * 4 + ["enter"]),
                ("claude", "palette-60", ["3", "2", "1"], ["1", "2", "3"] + ["down"] * 5 + ["enter"]),
                ("agy", "tree-checked", ["3", "1"], ["up", "space", "down", "space", "down", "space", "enter"]),
                ("agy", "size-question", ["2"], ["down", "space", "enter"]),
                ("agy", "colors-green", [], ["space", "enter"]),
                ("agy", "fruits", [], ["enter"]),
                ("agy", "size-checked", ["3"], ["enter"])]:
            with self.subTest(agent=agent, name=name):
                p = lab_prompt(agent, name)
                self.assertTrue(p.prompt["multi"])
                ids = [o["id"] for o in p.prompt["options"] if "checked" in o]
                self.assertEqual(tuple(o["id"] for o in p.prompt["options"] if o.get("checked")), p.state.checked)
                self.assertNotIn("continue", ids)
                steps = selections(agent, p, target)
                self.assertEqual(steps, selections(agent, p, target[::-1]))
                self.assertEqual([s.keys or s.text for s in steps],
                                 [k if k.isdigit() else [k] for k in keys])
                focus = int(p.state.focus)
                checked = set(p.state.checked)
                for i, s in enumerate(steps):
                    self.assertEqual(s.commits, i == len(steps) - 1)
                    self.assertEqual(s.recheck, i > 0)
                    state = State(str(focus), tuple(sorted(checked)), mode="multi")
                    if i:
                        self.assertTrue(ready(p, replace(p, state=state), s, None))
                        self.assertFalse(ready(p, replace(p, state=replace(state, draft="edit")), s, None))
                        self.assertFalse(ready(p, replace(p, state=state, base="other"), s, None))
                    if s.text or s.keys == ["space"]:
                        checked.symmetric_difference_update([s.text or str(focus)])
                    elif s.keys == ["enter"]:
                        self.assertEqual(checked, set(target))
                        if agent == "claude":
                            self.assertEqual(focus, len(ids)+2)
                    else:
                        focus += 1 if s.keys == ["down"] else -1
                if agent == "claude":
                    self.assertIsNone(selections(agent, p, []))
                for bad in (["continue"], ["text"], ["1", "1"], ["9"]):
                    self.assertIsNone(selections(agent, p, bad))
        self.assertIsNone(selections("claude", read("claude", "claude-multi-other-draft"), ["1"]))
        editor = read("claude", "claude-multi-other-focus")
        self.assertEqual(selections("claude", editor, ["1", "3"])[0], Step(["up"], commits=False))
        for agent, name in [("codex", "choice"), ("claude", "choice"), ("agy", "command")]:
            self.assertIsNone(selections(agent, read(agent, name), ["1"]))

    def test_claude_ticks_and_write_in(self):
        shots = dict(inputs("writein"))
        for name, value in (("multiedit", "Tulip"), ("other1", "Yellow")):
            view = input_screen(shots[name])
            first = parse("claude", view)
            ticked = frame(view.text.replace("2. [ ]", "2. [✔]"), view.cols)
            self.assertEqual(parse("claude", ticked).state.checked, ("2",))
            sequence = actions.steps(first, dict(options=["2"], text=value), "claude")
            self.assertEqual([params.get("text") or params["keys"][0] for _, params, _ in sequence],
                             ["2", "down", "down", "down", actions.paste(value), "down", "enter"])
            for i, (target, draft) in enumerate(((1, None), (2, None), (3, None), (4, None),
                                                   (4, value), (5, value)), 1):
                step = sequence[i][2]
                now = parse("claude", claude_repaint(ticked, target, draft))
                self.assertTrue(ready(first, now, step, value), (name, target, draft))
                self.assertFalse(ready(first, parse("claude", claude_repaint(view, target, draft)), step, value))
                if draft:
                    self.assertEqual(now.state.checked, ("2", "4"))
                    self.assertFalse(ready(first, now, step, "changed"))
            already = parse("claude", ticked)
            self.assertEqual(selections("claude", already, ["2"], write_in=True), already.actions["text"])
            self.assertEqual(selections("claude", first, [], write_in=True), first.actions["text"])
            self.assertIsNone(selections("claude", already, ["4"], write_in=True))

    def test_resize_prose_and_append(self):
        for agent, narrow, wide in [("claude", "palette-60", "palette-120"),
                                    ("agy", "lake-60", "lake-160"),
                                    ("claude", "append-45", "append-120")]:
            with self.subTest(agent=agent, narrow=narrow):
                self.assertEqual(lab_prompt(agent, narrow), lab_prompt(agent, wide))
        p = lab_prompt("claude", "append-45").prompt
        self.assertEqual(p["detail"], "calc.py")
        self.assertEqual(p["diff"], '--- a/calc.py\n+++ b/calc.py\n@@ -7,3 +7,4 @@\n'
                         '     """Return the sum of all numbers in ``items``."""\n'
                         '     return sum(items)\n # mark 45045\n+# end 846')
        text = LAB["claude", "append-45"].text
        for altered in [text.replace("the sum of all numbers in", "the sum"), text.replace(" 10 +", " 11 +"),
                        text.replace("     ``items", "   ``items"), text.replace("# end 846", "# end\n     846")]:
            self.assertNotIn("diff", parse("claude", frame(altered)).prompt)
        self.assertEqual(lab_prompt("agy", "lake-60").prompt["options"][0]["hint"],
                         "Broad canopy provides deep summer shade and lasting structure near picnic tables.")
        self.assertEqual(lab_prompt("claude", "palette-60").prompt["title"],
                         "Which colors should be included in the sample palette that will be displayed "
                         "to the public at our regional exhibition?")

    def test_plan_breaks(self):
        template = SCREENS["claude", "plan46"].text
        def plan(width, rows):
            body = "\n".join(" " + s for s in rows)
            resized = template.replace("─"*46, "─"*width).replace("╌"*46, "╌"*width)
            replaced = resized.replace(" Save pending changes when the user\n switches tabs.", body)
            return parse("claude", frame(replaced, 120))
        a = "Context: you asked to run one command, replacing the"
        b = "earlier ink61.md note plan."
        self.assertEqual(plan(56, [a, b]), plan(100, [a + " " + b]))
        self.assertNotIn("note", plan(56, [a, b]).prompt)
        self.assertEqual(plan(56, [a, b]).prompt["detail"], a + " " + b)
        for lines in [["Context: short", "new"], [a, "", b], [a, "   " + b], ["    " + a, "    " + b],
                      [a, "# Heading"], [a, "1. New item"], [a, "- Bullet"], [a, "| table | row |"],
                      [a, "def example():"], ["```text", a, b, "```"], [a, "    code()"]]:
            with self.subTest(lines=lines):
                self.assertEqual(plan(54, lines).prompt["detail"], "\n".join(lines))

    def test_description_does_not_reflow_command(self):
        reason = "Reason: Verify the operation before starting"
        extra = "another build."
        source = SCREENS["codex", "command"].text
        def command(width, separator):
            text = source.replace("Reason: Verify the local build", reason + separator + extra)
            text = text.replace("make test UNIT=cart", "make test\n  " + reason + "\n  " + extra)
            return parse("codex", frame(text, width))
        narrow = command(48, "\n  ")
        self.assertEqual(narrow, command(120, " "))
        self.assertEqual(narrow.prompt["note"], reason.removeprefix("Reason: ") + " " + extra)
        self.assertEqual(narrow.prompt["detail"], "make test\n" + reason + "\n" + extra)
        hard = command(120, "\n  ")
        self.assertEqual(narrow.base, hard.base)
        self.assertNotEqual(narrow.prompt["fp"], hard.prompt["fp"])

    def test_command_annotations(self):
        # Reposition the captured Bash warning before the command rail.
        screen = LAB["claude", "warning"]
        notice = " Quoted text in this command can't be\n checked before it runs"
        moved = screen.text.replace(notice + "\n\n", "").replace("ink56.txt\n╌", "ink56.txt\n\n" + notice + "\n╌", 1)
        self.assertNotEqual(moved, screen.text)
        self.assertEqual(parse("claude", frame(moved, screen.cols)), parse("claude", screen))

        literal = "Warning: literal\nReason: command input"
        claude = read("claude", "command", (" │ make index", " │ make index\n │ Warning: literal\n │ Reason: command input"))
        codex = read("codex", "command", ("$ make test UNIT=cart", "$ make index\n  Warning: literal\n  Reason: command input"))
        agy = read("agy", "agy-command", ("   mkdir -p agy_b && date > agy_b/stamp.txt",
                                         "   make index\n   Warning: literal\n   Reason: command input"))
        for result in (claude, codex, agy):
            self.assertEqual(result.prompt["detail"], "make index\n" + literal)
            self.assertNotIn("warning", result.prompt)
            self.assertNotIn("command input", result.prompt.get("note", ""))
        outside = read("agy", "agy-create", ("Allow creation of this file?", "Reason: outside workspace\n"
                                            "Allow creation of this file?"))
        self.assertEqual(outside.prompt["note"], "outside workspace")
        for key in ("detail", "diff"):
            self.assertEqual(outside.prompt[key], read("agy", "agy-create").prompt[key])

    def test_fixed_labels_are_private(self):
        for agent, name, old, new in [
            ("agy", "command", "Command: ", "$ "),
            ("agy", "edits", "Edit: ", "File: "),
            ("agy", "edits46", "New file: ", "File: "),
            ("codex", "command", "Reason: ", "Description: "),
        ]:
            with self.subTest(agent=agent, name=name):
                a, b = read(agent, name), read(agent, name, (old, new))
                self.assertEqual(a.prompt, dict(b.prompt, fp=a.prompt["fp"]))
                self.assertNotEqual(a.base, b.base)
                self.assertNotEqual(a.prompt["fp"], b.prompt["fp"])

        literal = "Command: echo '$ File: Edit: New file: Destination: '"
        for agent, name, old in [
            ("claude", "command", "make index"),
            ("agy", "agy-command", "mkdir -p agy_b && date > agy_b/stamp.txt"),
            ("agy", "command", "python -m unittest tests.test_calendar"),
            ("codex", "command", "make test UNIT=cart"),
        ]:
            with self.subTest(agent=agent, name=name):
                self.assertEqual(read(agent, name, (old, literal)).prompt["detail"], literal)
        command = read("codex", "command", ("$ make test UNIT=cart", "$ $ echo\n  File: value"),
                       ("Reason: Verify the local build", "Environment: local\n  Reason: Description: test\n"
                        "  Description: Keep Reason: here"))
        self.assertEqual(command.prompt["detail"], "$ echo\nFile: value")
        self.assertEqual(command.prompt["note"], "Environment: local\nDescription: test\nKeep Reason: here")
        summary = "Description: Verify the local build output"
        narrow = read("claude", "command46", ("Check a report", summary + "\n Reason: manual check"))
        self.assertEqual(narrow.prompt["note"], "Verify the local build output\nmanual check")
        path = read("codex", "edits", ("~/demo/guide.md", "Destination: report"))
        self.assertEqual(path.prompt["detail"], "Destination: report")
        plan = read("claude", "plan", ("Add a retry button.", "Here is Claude's plan:"))
        self.assertEqual(plan.prompt["detail"], "Here is Claude's plan:\nTest the error state.")
        self.assertNotIn("note", plan.prompt)

    def test_compact_creations(self):
        created = read("agy", "edits46", ("~/exports/april.txt", "File: new"),
                       ("+ April results", "+ Reason: example\n  +\n  +     + literal"))
        self.assertEqual(created.prompt["detail"], "File: new")
        self.assertEqual(created.prompt["diff"], "--- /dev/null\n+++ b/File: new\n@@ -0,0 +1,3 @@\n"
                         "+Reason: example\n+\n+    + literal")
        for name, old, new in [
            ("edits46", "+ April results", "+ April\n  wrapped line"),
            ("pending46", "2 +     return", "3 +     return"),
        ]:
            incomplete = read("agy", name, (old, new))
            self.assertNotIn("diff", incomplete.prompt)
            self.assertIn(new.replace("\n  ", "\n"), incomplete.prompt["detail"])
        self.assertIsNone(read("agy", "pending46", ("  +2", "  +3")))

    def test_annotation_limits_and_fingerprints(self):
        def annotated(agent, note, warning):
            if agent == "claude":
                return read(agent, "command", ("Refresh the sample index", note),
                            (" Do you want to proceed?", " " + warning + "\n\n Do you want to proceed?"))
            if agent == "codex":
                return read(agent, "command", ("Reason: Verify the local build", note + "\n\n  " + warning))
            return read(agent, "agy-command",
                        ("Requesting permission for:", "Requesting permission for:\n" + note),
                        ("Run this command?", warning + "\nRun this command?"))

        note = "界" * 341 + "a"
        warning = "Warning: " + "界" * 338 + "a"
        self.assertEqual((len(note.encode()), len(warning.encode())), (1024, 1024))
        for agent in ("claude", "codex", "agy"):
            with self.subTest(agent=agent):
                result = annotated(agent, "Reason: " + note, warning)
                self.assertEqual(result.prompt["note"], note)
                self.assertEqual(result.prompt["warning"], warning)
                self.assertIsNone(annotated(agent, "Reason: " + note + "x", warning))
                self.assertIsNone(annotated(agent, "Reason: " + note, warning + "x"))
                for field in ("note", "warning"):
                    # Redaction cannot make two distinct approvals identical.
                    pair = []
                    for letter in "ab":
                        token = "sk-" + letter * 22
                        pair.append(annotated(agent, "Reason: " + (token if field == "note" else "ok"),
                                             "Warning: " + (token if field == "warning" else "check")))
                    a, b = pair
                    self.assertIn("[已隐藏]", a.prompt[field])
                    self.assertEqual(a.prompt, dict(b.prompt, fp=a.prompt["fp"]))
                    self.assertNotEqual(a.prompt["fp"], b.prompt["fp"])
                    self.assertNotEqual(a.base, b.base)

    def test_original_misses(self):
        edit = lab_prompt("claude", "edit-named")
        self.assertEqual(edit.prompt["title"], "Do you want to make this edit to calc.py?")
        self.assertEqual(edit.prompt["detail"], "calc.py")
        self.assertEqual(edit.prompt["diff"], '--- a/calc.py\n+++ b/calc.py\n@@ -1,4 +1,4 @@\n-def add(a, b):\n'
                         '+def plus(a, b):\n     """Return a plus b."""\n     return a + b\n ')
        self.assertEqual([(o["label"], o["role"]) for o in edit.prompt["options"]], [YES, ACCEPT_EDITS, NO])
        self.assertEqual(edit.state, State("1"))
        self.assertEqual(edit.actions, {i: [Step(text=i)] for i in "123"})
        question = lab_prompt("agy", "question-plain")
        self.assertEqual(question.prompt["title"], "Which colour would you like?")
        self.assertEqual(question.prompt["step"], "1/1")
        self.assertNotIn("detail", question.prompt)
        self.assertEqual(question.prompt["options"], [
            dict(id="1", label="(Recommended) red", role="neutral"),
            dict(id="2", label="green", role="neutral"),
            dict(id="3", label="blue", role="neutral")])
        self.assertEqual(question.actions["3"], [
            Step(["down"], commits=False),
            Step(["down"], recheck=True, before=State("2", mode="choice"), commits=False),
            Step(["enter"], recheck=True, before=State("3", mode="choice"))])

    def test_claude_grants(self):
        token = "alpha-beta-gamma-delta-epsilon-zeta-eta-theta-iota-kappa-lambda-mu"
        commands = {
            "bash-multiline": "echo road > ink31.txt\ntouch ink31-end.txt",
            "waiting-first": "touch ink33a.txt", "waiting-second": "touch ink33b.txt",
            "touch": "touch ink51.txt", "pipe": r"printf '%s\n' one two | sort > ink52.txt",
            "heredoc": "cat > ink53.txt <<'EOF'\nhello\nEOF",
            "compound-long": f"touch ink54.txt && echo {token} > ink54.txt",
            "redirect": "printf moon > ink55.txt",
            "warning": 'echo "$(date +%s)" > ink56.txt',
            "compound": "touch ink59.txt; echo hi >> ink59.txt",
            "quoted": "printf '%s' 'rm sample-only.txt' > ink512.txt",
            "pipeline": r"printf 'sun\nmoon\n' | tr a-z A-Z | sort > ink515.txt",
            "description": "pwd >> ink613.txt",
        }
        prefixes = {"bash-multiline": "echo road * and touch ink31-end.txt",
                    "compound-long": f"touch ink54.txt and echo {token} *",
                    "compound": "touch ink59.txt and echo hi *"}
        summaries = {
            "bash-multiline": "Write ink31.txt and create ink31-end.txt",
            "waiting-first": "Create ink33a.txt", "waiting-second": "Create ink33b.txt",
            "touch": "Create empty file ink51.txt", "pipe": "Write sorted lines one and two to ink52.txt",
            "heredoc": "Write hello to ink53.txt via literal heredoc",
            "compound-long": "Create ink54.txt and write alpha-to-mu string into it",
            "redirect": "Write moon to ink55.txt", "warning": "Write current Unix timestamp to ink56.txt",
            "compound": "Create ink59.txt and append hi to it",
            "quoted": "Write quoted text rm sample-only.txt into ink512.txt",
            "pipeline": "Write uppercased sorted sun and moon to ink515.txt",
            "description": "Lab check: append current folder path to ink613.txt",
        }
        for name, detail in commands.items():
            with self.subTest(name=name):
                p = lab_prompt("claude", name).prompt
                self.assertEqual((p["title"], p["detail"], p["note"]), ("Bash command", detail, summaries[name]))
                if name == "warning":
                    self.assertEqual(p["warning"], "Quoted text in this command can't be checked before it runs")
                else:
                    self.assertNotIn("warning", p)
                wider = (f"Yes, and don't ask again for {prefixes[name]} commands in {PROJECT}"
                         if name in prefixes else f"Yes, and always allow access to {PROJECT} from this project")
                grants = [] if name == "warning" else [(wider, "accept_more")]
                self.assertEqual([(o["label"], o["role"]) for o in p["options"]], [YES, *grants, AUTO, NO])
        fetch = lab_prompt("claude", "fetch").prompt
        self.assertEqual(fetch["title"], "Fetch")
        self.assertEqual(fetch["note"], "Claude wants to fetch content from example.invalid")
        self.assertEqual(fetch["detail"], "url: https://example.invalid/\nprompt: What is the title of this page?"
                         " Reply with only the title.")
        self.assertEqual([o["label"] for o in fetch["options"]],
                         ["Yes", "Yes, and don't ask again for example.invalid", "No, and tell Claude what to do differently"])
        read_file = lab_prompt("claude", "read-outside").prompt
        folder = PROJECT.removesuffix("proj") + "tmp/sample"
        self.assertEqual(read_file["detail"], f"Read({folder}/inkOutside.txt)")
        self.assertEqual(read_file["options"][1]["label"], f"Yes, allow reading from {folder} during this session")
        notebook = lab_prompt("claude", "notebook").prompt
        self.assertEqual(notebook["note"], "Replace cell contents for cell note66")
        self.assertEqual(notebook["detail"], f"{PROJECT}/ink66.ipynb\n 1 -# Blue\n 1 +# Orange")
        self.assertNotIn("diff", notebook)
        path = "ink516-summer-plan-long-title-for-narrow-terminal.md"
        long_file = lab_prompt("claude", "create-long").prompt
        self.assertEqual(long_file["title"], f"Do you want to create {path}?")
        self.assertEqual(long_file["diff"], f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,1 @@\n+summer")
        overwrite = lab_prompt("claude", "overwrite").prompt
        self.assertEqual(overwrite["detail"], "ink61.md")
        self.assertEqual(overwrite["diff"], "--- a/ink61.md\n+++ b/ink61.md\n@@ -1,1 +1,3 @@\n-cardboard\n+one\n+two\n+three")

    def test_live_navigation(self):
        for names in (["color", "form", "count", "fruit"], ["hue", "shape"], ["fruits", "sky", "pet"],
                      ["pets", "size"], ["city", "drink"], ["number", "letter", "level"]):
            agent = "agy" if names[0] in ("city", "number") else "claude"
            for i, name in enumerate(names, 1):
                p = lab_prompt(agent, name).prompt
                self.assertEqual(p["step"], f"{i}/{len(names)}")
                if agent == "agy" and i == len(names):
                    self.assertEqual(p["detail"], "Submit All")
        route = lab_prompt("claude", "long-labels").prompt
        self.assertEqual(route["options"][0]["label"],
                         "Riverside greenway along the water, flat and car-free, about 70 characters long for this label")
        self.assertEqual(route["options"][1]["hint"], "A hilly loop past viewpoints, with steeper climbs and more traffic at times.")
        checked, focused = [lab_prompt("claude", name) for name in ("fruits-checked", "fruits-next")]
        self.assertTrue(ready(checked, focused, checked.actions["continue"][-1], None))
        self.assertFalse(ready(checked, lab_prompt("claude", "fruits"), checked.actions["continue"][-1], None))
        fruits, marked = [lab_prompt("agy", name) for name in ("fruits", "fruits-checked")]
        self.assertEqual(marked.state, State("2", ("2",), mode="multi"))
        self.assertEqual(fruits.base, marked.base)
        self.assertNotIn("continue", fruits.actions)
        self.assertEqual(marked.actions["continue"], [Step(["enter"])])
        self.assertFalse(ready(fruits, marked, fruits.actions["2"][-1], None))
        colors = [lab_prompt("agy", name) for name in ("colors", "colors-green", "colors-both")]
        self.assertEqual([p.state.checked for p in colors], [(), ("3",), ("1", "3")])
        self.assertEqual(len({p.base for p in colors}), 1)
        self.assertEqual(len({p.prompt["fp"] for p in colors}), 3)
        queued, moved = [lab_prompt("codex", name) for name in ("queued", "queued-focus")]
        self.assertEqual(queued.prompt["title"], "Which output format should Codex use?")
        self.assertEqual([(o["label"], o["hint"]) for o in queued.prompt["options"][:-1]],
                         [("JSON", "structured data"), ("CSV", "comma-separated values"), ("TSV", "tab-separated values")])
        self.assertTrue(ready(queued, moved, queued.actions["2"][-1], None))
        self.assertFalse(ready(queued, moved, queued.actions["3"][-1], None))
        self.assertNotEqual(lab_prompt("codex", "create").base, lab_prompt("codex", "edit").base)

    def test_lab_boundaries(self):
        for agent, name, old, new in [
            ("claude", "edit-named", "rename-add-to-plus ─", "rename-add-to-plus ?"),
            ("claude", "edit-named", "tab to amend · esc to cancel", ""),
            ("claude", "edit-named", "   3. No", ""),
            ("claude", "warning", "Do you want to proceed?", "Unrecognized question?"),
            ("claude", "fetch", "No, and tell Claude what to do", "No, and block this host"),
            ("claude", "fetch", "enter to confirm", "tab to amend"),
            ("claude", "create-long", "terminal.md?", "terminal.py?"),
            ("claude", "inset-plan", "Yes, manually approve edits", "Yes, allow everything"),
            ("agy", "question-plain", "Write-in...", "Write-in"),
            ("agy", "colors", "space Toggle · ", ""),
            ("agy", "colors", "[ ] Green", "Green"),
            ("agy", "letter", "← Back · ", ""),
            ("agy", "city", "→ Next · ", ""),
            ("agy", "level", "enter Submit All", "enter Select"),
            # A shorter first word would have fit on the preceding row.
            ("agy", "landscape", "birdsong", "music"),
            ("codex", "queued", "• CSV", "• XLS"),
            ("codex", "queued", "4. Other", "4. Submit"),
            ("codex", "queued", "⇧→ main prompt", "⇧→ next question"),
        ]:
            with self.subTest(agent=agent, name=name, change=old):
                s = LAB[agent, name]
                self.assertIn(old, s.text)
                changed = frame(s.text.replace(old, new), s.cols)
                self.assertIsNone(parse(agent, changed))
                self.assertTrue(looks_open(agent, changed))
        for agent, name, old, new in [
            ("claude", "warning", "Quoted text", "Other text"),
            ("claude", "notebook", "cell note66", "cell note67"),
            ("codex", "edit", "+Jupiter", "+Neptune"),
            ("agy", "landscape", "birdsong", "birdcall"),
        ]:
            s = LAB[agent, name]
            changed = parse(agent, frame(s.text.replace(old, new), s.cols))
            self.assertIsNotNone(changed)
            self.assertNotEqual(lab_prompt(agent, name).base, changed.base)
        running = LAB["agy", "running"].text
        self.assertTrue(looks_open("agy", frame(running + " · ⚑ 1 needs you · alt+[ agents")))

    def test_lab_unfamiliar_grants(self):
        count = 0
        for (agent, name), screen in LAB.items():
            first = parse(agent, screen)
            if not first or first.prompt["kind"] != "approval":
                continue
            count += 1
            with self.subTest(agent=agent, name=name):
                opts = first.prompt["options"]
                middle = ["No, extra permission 523", "Yes, for another folder"]
                if agent == "codex":
                    middle = ["No, extra permission 523 (" + opts[1]["hint"] + ")"]
                suffix = ["No, deny from now on"] if agent != "codex" else []
                labels = [o["label"] + (f" ({o['hint']})" if "hint" in o else "") for o in opts]
                altered = permission_menu(screen, [labels[0], *middle, labels[-1], *suffix], flush=agent == "agy")
                parsed = parse(agent, altered)
                self.assertIsNotNone(parsed)
                roles = ["accept", "accept_more", "reject"] if agent == "codex" else [
                    "accept", "neutral", "accept_more", "reject", "neutral"]
                self.assertEqual([o["role"] for o in parsed.prompt["options"]], roles)
                self.assertEqual(first.actions["1"], parsed.actions["1"])
                self.assertNotEqual(first.base, parsed.base)
        self.assertEqual(count, 42)

    def test_lab_row_mutations(self):
        count = 0
        for (agent, name), screen in LAB.items():
            first = parse(agent, screen)
            rows = screen.ansi.splitlines()
            for i, line in enumerate(screen.text.splitlines()):
                for replacement in ([], [""], ["[unknown row]"], ["  9. Yes, always allow"],
                                    [rows[i] + "…"], ["  › Search history"]):
                    count += 1
                    with self.subTest(agent=agent, name=name, row=i, change=replacement):
                        raw = rows[:i] + replacement + rows[i+1:]
                        changed = parse(agent, lab_frame(raw, screen.cols, screen.rows, screen.scrolled))
                        if changed is None:
                            continue
                        self.assertIsNotNone(first)
                        if not replacement and agent == "claude" and i and re.fullmatch(
                                r"[─▔]{6,}", screen.text.splitlines()[i-1]):
                            self.fail("a clipped heading was accepted")
                        if re.match(r"^ *(?:[❯›>] )?\d+\. ", line):
                            self.assertEqual(replacement, [rows[i] + "…"])
                        self.assertEqual(first.prompt["kind"], changed.prompt["kind"])
                        self.assertEqual(first.state.focus, changed.state.focus)
                        self.assertEqual(first.state.checked, changed.state.checked)
                        self.assertLessEqual(set(changed.actions), set(first.actions))
                        for key, steps in changed.actions.items():
                            self.assertEqual(first.actions[key], steps)
                        previous = {o["id"]: o for o in first.prompt["options"]}
                        for option in changed.prompt["options"]:
                            original = previous[option["id"]]
                            self.assertEqual(original["role"], option["role"])
                            if original["role"] in ("accept", "reject"):
                                self.assertEqual(original, option)
                        if first.prompt != changed.prompt:
                            self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
        self.assertGreaterEqual(count, 8232)


# Live bottom panes from the isolated lab. Store only the relevant rows.
# A [unit, count, tail] value encodes an original repeated paste compactly.
COMPOSERS = HERE / "prompt_screens" / "composers"


def unpack(value):
    if isinstance(value, list):
        unit, count, tail = value
        return unit * count + tail
    return value


def inputs(agent):
    return json.loads((COMPOSERS / (agent + ".json")).read_text()).items()


def input_screen(data):
    return lab_frame(data["ansi"], data["cols"], data["rows"], data.get("scrolled", False))


def viewer_screen(*, path=False, tabs=1, readable=False, change=None, screen=herdr.screen):
    data = json.loads((HERE / "prompt_screens/codex-viewer.json").read_text())
    rows = data["rows"]
    if path:
        rows[-1] = data["path"]
    elif readable:
        rows[-2] += rows[-1].split("│")[1]
        rows[-1] = rows[-1].split("│")[0] + "│ ↑/↓ read · f3 find · Tab link · ⌃x [ select"
    if tabs == 2:
        rows[0] = rows[0].replace("demo.html  × ", "demo.html  ×   notes.md  × ")
    if change:
        rows = change(rows)
    with patch.object(herdr, "read", return_value=dict(text="\n".join(rows))):
        return screen(dict(kind="codex", rect=data))


class OrdinaryUse(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(arbiter, "directory", return_value=Path(root)))
        self.enterContext(patch.object(herdr, "foreground", return_value=1))
        self.resolve = self.enterContext(patch.object(herdr, "resolve"))
        self.screen = self.enterContext(patch.object(herdr, "screen"))
        self.api = self.enterContext(patch.object(herdr, "api"))
        self.enterContext(patch("actions.asyncio.sleep"))

    def submit(self, agent, before, pasted, text, *, viewers=()):
        from inbox import Inbox
        writes = []
        pane = dict(terminal_id="term_send", pane_id="p", kind=agent, agent_name=agent, agent_status="working",
                    unsupported=False, agent_session=dict(kind="id", value="demo"), launch_pending=False,
                    sequence=1, completion_seq=None, rect=dict(width=120, height=40))
        self.resolve.return_value = pane
        frames = iter([*viewers, before, pasted])
        self.screen.return_value = next(frames)

        async def io(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        def issue(method, *, before_send, guard, **params):
            with guard():
                before_send()
                writes.append((method, params.get("text", params.get("keys"))))
                self.screen.return_value = next(frames, pasted)

        self.api.side_effect = issue
        worker = SimpleNamespace(inbox=Inbox(None), serial=1, stop=asyncio.Event(), io=io, loop=Mock())
        request = dict(type="send", agent=agent, id=pane["terminal_id"], key=herdr.recipient(pane),
                       nonce="ordinary", madeAt=actions.now(), text=text)
        self.assertTrue(clear(agent, before))
        self.assertFalse(looks_open(agent, before))
        self.assertEqual(prompts.draft(agent, before), "")
        self.assertFalse(looks_open(agent, pasted))
        self.assertTrue(holds(agent, pasted, text))
        asyncio.run(Action(worker, request).send(pane))
        self.assertEqual(writes, [("pane.send_keys", ["esc"])] * len(viewers) +
                         [("pane.send_text", actions.paste(text)), ("pane.send_keys", ["enter"])])

    def test_codex_viewer(self):
        data = dict(inputs("codex"))
        before = input_screen(data["idle"])
        for screens in ((viewer_screen(),), (viewer_screen(path=True), viewer_screen()),
                        (viewer_screen(path=True, tabs=2), viewer_screen(readable=True, tabs=2))):
            for view in screens:
                self.assertTrue(view.codex_side)
                self.assertTrue(clear("codex", view))
                self.assertFalse(looks_open("codex", view))
            self.submit("codex", before, input_screen(data["ascii"]), "A tiny note.", viewers=screens)
        command = input_screen(dict(inputs("commands"))["codex-compact"])
        self.submit("codex", before, command, "/compact", viewers=(viewer_screen(readable=True),))

    def test_codex_viewer_evidence(self):
        for change in (lambda rows: [rows[0].replace("×", "*"), *rows[1:]],
                       lambda rows: [rows[0], rows[1].replace("│", " "), *rows[2:]],
                       lambda rows: [*rows[:-1], rows[-1].replace("close", "cancel")],
                       lambda rows: [*rows[:-1], rows[-1].split("│")[0] + "│ ⌃x s focus sidebar"]):
            self.assertFalse(prompts.codex_viewer(viewer_screen(change=change)))
        self.assertFalse(prompts.codex_viewer(replace(viewer_screen(), scrolled=True)))
        self.assertFalse(prompts.codex_viewer(replace(viewer_screen(), codex_side=False)))

    def test_viewer_escape_guard(self):
        from inbox import Inbox
        pane = dict(terminal_id="term_view", pane_id="p", kind="codex", agent_name="codex", agent_status="working",
                    unsupported=False, agent_session=dict(kind="id", value="demo"), launch_pending=False,
                    sequence=1, completion_seq=None, rect=dict(width=144, height=47))
        self.resolve.return_value = pane
        worker = SimpleNamespace(inbox=Inbox(None), serial=1, stop=asyncio.Event())
        action = Action(worker, dict(type="send", id="term_view", agent="codex", key=herdr.recipient(pane),
                                     nonce="viewer", madeAt=actions.now(), text="hello"))
        keys = []

        def issue(method, *, guard, before_send, **params):
            with guard():
                before_send()
                keys.extend(params["keys"])
        self.api.side_effect = issue
        editor = input_screen(dict(inputs("codex"))["working"])
        view = viewer_screen()
        # The column disappeared before the write. Esc would stop the turn.
        self.screen.side_effect = [view, editor]
        with self.assertRaises(actions.Redraw):
            action.no_prompt(pane)
        self.assertEqual(keys, [])
        self.screen.side_effect = None
        for screen, count in ((view, 1), (view, 1), (viewer_screen(path=True), 2),
                              (viewer_screen(tabs=2), 3), (viewer_screen(path=True, tabs=2), 3)):
            self.screen.return_value = screen
            with self.assertRaisesRegex(Reject, "prompt_pending"):
                action.no_prompt(pane)
            self.assertEqual(keys, ["esc"] * count)

    def test_agy_queued_messages(self):
        data = dict(inputs("agy"))
        rows = data["queued"]["ansi"]
        for queue in (["▸ Press Enter to continue"], ["▸ A very long message..."], ["▸ 📎 check attachments"],
                      ["▸ /tmp  project folder", "  continued"],
                      ["▸ Is that all?", "▸ Press Enter to", "  continue", "▸ 1. Yes"]):
            head = [rows[0], *queue[:-1], queue[-1] + " (alt+m to send immediately)"]
            for model in ("", " " * 84 + "Gemini Neon · high"):
                before = lab_frame([*head, *rows[2:-1], rows[-1] + model], 143, 47)
                pasted = lab_frame([*head, *data["ascii"]["ansi"]], 143, 47)
                self.submit("agy", before, pasted, "A tiny note.")
                self.assertTrue(prompts.safe_to_paste("agy", before))
                self.assertTrue(holds("agy", repaint(pasted, "A tiny note.", "/tmp/log"), "/tmp/log"))
                bad = repaint(before, "queued messages", "queued messages · enter to confirm")
                self.assertFalse(clear("agy", bad))
                self.assertTrue(looks_open("agy", bad))

    def test_transcripts_and_pastes(self):
        examples = (
            "Should we try again?",
            "1. Check the log\n2. Run tests",
            "Press Enter to continue",
            "Yes / No",
            "⏺ /Users/demo/project",
            "• /tmp/build.log\n• /tmp/report.txt",
            "$ echo '>'\n>>> print('a → b')",
            "Claude Code:\n❯ 1. Yes\n  2. No\nEsc to cancel",
            "Codex:\n› 1. Yes, proceed\n  2. No\n↑/↓ select · Enter to confirm",
            "Antigravity:\n> 1. Allow\n↑/↓ Navigate · enter Select",
            "| Key | Result |\n| --- | --- |\n| Return | Yes |",
            "Press Return to save the file.",
            "按回车确认，然后检查结果。",
            "按下回車鍵繼續",
            "Use Enter to delete a row.",
            "Enter to allow, Esc to cancel",
            "Do you want to proceed?",
            "Question 1/3: Choose a format",
            "Keyboard shortcuts\nTry reverse-i-search.",
            "The footer says: space to toggle",
        )
        for agent in ("claude", "codex", "agy"):
            data = dict(inputs(agent))
            working, ascii_view = (input_screen(data[k]) for k in ("working", "ascii"))
            for text in examples:
                with self.subTest(agent=agent, transcript=text):
                    def above(view):
                        rows = [*text.splitlines(), "", *view.ansi.splitlines()]
                        return lab_frame(rows, view.cols, max(view.rows, len(rows)))
                    self.submit(agent, above(working), above(ascii_view), "A tiny note.")
                with self.subTest(agent=agent, paste=text):
                    pasted = repaint(ascii_view, "A tiny note.", text.replace("\n", "\n  "))
                    self.assertTrue(clear(agent, pasted))
                    self.submit(agent, working, pasted, text)

    def test_path_bullet_before_leading_path(self):
        data = dict(inputs("commands"))["claude-path"]
        view = input_screen(data)
        text = "/Users/demo/example.txt is a sample path. Reply only PATHOK. No tools."
        idle = dict(inputs("claude"))["idle"]
        for bullet in ("⏺ /Users/demo/project", "⏺ /tmp", "• /tmp is the build folder",
                       "⏺ /tmp  project folder", "❯ /tmp/test.log"):
            for gap in ([], [""]):
                with self.subTest(bullet=bullet, gap=gap):
                    prefix = [bullet, *gap]
                    self.submit("claude", lab_frame(prefix + idle["ansi"], 120, 40),
                                lab_frame(prefix + view.ansi.splitlines(), 120, 40), text)

    def test_running_agent_descriptions(self):
        editor = ComposerTests().claude
        footer = ("⏵⏵ bypass permissions on · 16 background tasks · esc to interrupt · ← 16 agents · ↓ to manage",
                  "", "⏺ main", "◯ general-purpose  Document Press Enter to continue",
                  "◯ Explore  Fix: enter to confirm · esc to cancel", "◯ Explore  How does esc to stop work?",
                  "◯ Explore  1. Yes", "◯ Explore  ↑/↓ to navigate", "↓ 10 more")
        before = editor(*footer)
        self.assertEqual(composer("claude", before), "")
        self.submit("claude", before, editor(*footer, field="❯\xa0hello"), "hello")
        self.assertFalse(prompts.elsewhere("claude", before))
        self.assertTrue(prompts.safe_to_paste("claude", before))
        self.assertTrue(prompts.elsewhere("claude", editor(*footer, "esc to stop")))
        for changed in (editor(*footer, "Press Enter to continue"), editor("enter to confirm", *footer),
                        repaint(before, "⏺ main", "◯ main")):
            self.assertFalse(clear("claude", changed))

    def test_quoted_controls_before_command(self):
        for agent in ("claude", "codex", "agy"):
            prefix = ["⏺ The old dialog said: Press Enter to continue", ""]
            idle = dict(inputs(agent))["idle"]
            command = dict(inputs("commands"))[agent + "-compact"]
            self.submit(agent, lab_frame(prefix + idle["ansi"], 120, 40),
                        lab_frame(prefix + command["ansi"], 120, 40), "/compact")

    def test_dim_queued_hint(self):
        data = dict(inputs("claude"))
        hint = "Press up to edit queued messages"
        dim = "\x1b[2m" + hint + "\x1b[0m"
        for name in ("queued", "streaming"):
            original = input_screen(data[name])
            view = repaint(original, "\x1b[7mP\x1b[0m\x1b[2m" + hint[1:] + "\x1b[0m", dim)
            self.assertFalse(holds("claude", view, hint))
            self.submit("claude", replace(view, focused=False), input_screen(data["ascii"]), "A tiny note.")
            # The entire field is dim even if the queued row has left the viewport.
            self.assertEqual(prompts.draft("claude", repaint(view, "Queued ·", "Finished ·")), "")
            self.assertEqual(prompts.draft("claude", repaint(view, dim, dim.replace("queued", "other"))), "")
            for literal in (hint, "local " + dim):
                self.assertEqual(prompts.draft("claude", repaint(view, dim, literal)), herdr.parser_text(literal))
        self.assertEqual(prompts.draft("claude", repaint(input_screen(data["ascii"]),
                                                        "A tiny note.\x1b[0m\x1b[7m \x1b[0m", dim)), "")


class ComposerTests(unittest.TestCase):
    def test_startup_timelines(self):
        for name, question_at in (("claude-repo", .10), ("codex-repo", .85), ("agy-new", .21)):
            agent = name.split("-")[0]
            path = HERE / "prompt_screens/startup" / (name + ".json")
            question = None
            with tempfile.TemporaryDirectory() as tmp, patch.object(arbiter, "directory", return_value=Path(tmp)):
                self.assertTrue(herdr.arm_startup("term_new", "launch"))
                for frame in json.loads(path.read_bytes()):
                    raw = frame["ansi"]
                    view = Screen(herdr.parser_text(raw), raw, 120, 40, False)
                    p = dict(terminal_id="term_new", pane_id="new", kind=agent, agent_name="launch",
                             unsupported=False, agent_status=frame["status"], launch_pending=frame["launch_pending"])
                    with arbiter.record("term_new") as record, patch.object(herdr, "screen", return_value=view):
                        parsed, _, stamp, _ = herdr.inspect_dialog(p, record=record)
                        self.assertTrue(herdr.startup_open(record, "launch"), (name, frame["at"]))
                    self.assertEqual(herdr.startup_splash(p, view), agent == "codex" and frame["at"] in (.31, .51))
                    if frame["at"] < question_at:
                        self.assertIsNone(parsed)
                    else:
                        self.assertIsNotNone(parsed.trust)
                        self.assertEqual(parsed.state.focus, "1")
                        question = question or (parsed.prompt["fp"], stamp)
                        self.assertEqual((parsed.prompt["fp"], stamp), question)

    def test_new_hooks_of_codex(self):
        def page(width=148, focus=1, count="1 hook is", rows=("Review hooks", "Trust all and continue",
                 "Continue without trusting (hooks won't run)"), last="enter confirm · esc skip"):
            wrap = lambda text, first, rest: textwrap.wrap(text, width - 2, initial_indent=first, subsequent_indent=rest)
            lines = ["", "  \x1b[1mHooks need review\x1b[0m", f"  \x1b[38;5;3m{count} new or changed.\x1b[0m",
                     *wrap("Hooks can run outside the sandbox after you trust them.", "  ", "  "), "", ""]
            for i, row in enumerate(rows, 1):
                lines += wrap(f"{i}. {row}", "› " if i == focus else "  ", "     ")
            text = "\n".join([*lines, "", "  " + last])
            return Screen(herdr.parser_text(text), text, width, 40, False)
        first = parse("codex", page())
        self.assertEqual([(o["id"], o["label"], o["role"]) for o in first.prompt["options"]],
                         [("2", "全部信任并继续", "accept"), ("3", "这次不用，继续", "reject")])
        self.assertEqual([s.keys for s in first.actions["3"]], [["down"], ["down"], ["enter"]])
        self.assertEqual(set(first.actions), {"2", "3"})
        self.assertIn("沙盒外", first.prompt["warning"])
        self.assertIsNone(first.trust)      # A launch must never answer this by itself.
        for width in (44, 60, 148):
            self.assertEqual(parse("codex", page(width)).prompt, first.prompt)
        moved = parse("codex", page(focus=3))
        self.assertEqual(moved.base, first.base)
        self.assertEqual([s.keys for s in moved.actions["2"]], [["up"], ["enter"]])
        more = parse("codex", page(count="3 hooks are"))
        self.assertIn("3 个钩子", more.prompt["detail"])
        self.assertNotEqual(more.base, first.base)
        for other in (page(rows=("Review hooks", "Trust all and continue")), page(last="enter confirm · esc quit"),
                      page(rows=("Review hooks", "Trust all forever", "Continue without trusting (hooks won't run)")),
                      page(count="Many hooks are"), page(focus=0)):
            self.assertFalse((found := parse("codex", other)) and found.prompt["options"])
        plain = replace(page(), ansi=page().text)
        self.assertIsNone(parse("codex", plain))

    def test_echo_of_the_launch(self):
        mod = "/Users/me/.config/herdr/claude-link/mod-0123456789ab"
        for agent, command in (
                ("claude", f"claude --plugin-dir {mod} --dangerously-skip-permissions --model opus --effort xhigh"),
                ("claude", f"claude --resume 01234567-89ab-cdef-0123-456789abcdef --plugin-dir '/Users/my me/é 梨/mod-1'"),
                ("codex", "codex --remote unix:///Users/me/.config/herdr/codex-link/0123456789ab.sock "
                          "--dangerously-bypass-approvals-and-sandbox -m gpt-6.3 -c 'model_reasoning_effort=\"high\"'"),
                ("codex", "codex resume 01234567-89ab-cdef-0123-456789abcdef --remote unix:///Users/me/a.sock"),
                ("agy", "agy --dangerously-skip-permissions"), ("claude", "claude")):
            for width in (40, 80, 200):
                line = "❯ " + command
                rows = [line[i:i+width] for i in range(0, len(line), width)]
                with self.subTest(command=command, width=width):
                    self.assertTrue(startup_echo(agent, ["~/work", *rows][1:]))
                    self.assertFalse(startup_echo(agent, rows + ["Trust this folder?"]))
        for other in ("claude; cat dialog", "claude && x", "claude $(cat dialog)", "claude --x `cat`", "cat claude",
                      "claude | tee", "claude --x > y", "claude say Trust", "codex --x"):
            self.assertFalse(startup_echo("claude", ["❯ " + other]), other)

    def test_agent_in_the_background_asks(self):
        raw = (HERE / "prompt_screens/claude-background-agent.ansi").read_text()
        answer = parse("claude", Screen(herdr.parser_text(raw), raw, 119, 60, False))
        self.assertEqual((answer.prompt["title"], answer.prompt["detail"]), ("Bash command", "touch /Users/me/work/marker.txt"))
        self.assertEqual(answer.prompt["note"].split("\n")[0], "From the general-purpose agent")
        self.assertEqual([o["role"] for o in answer.prompt["options"]], ["accept", "accept_more", "accept_more", "reject"])
        own = parse("claude", Screen(*(t.replace(" · from the general-purpose agent", "") for t in (herdr.parser_text(raw), raw)),
                                     119, 60, False))
        other = raw.replace("general-purpose", "Explore")
        other = parse("claude", Screen(herdr.parser_text(other), other, 119, 60, False))
        self.assertNotEqual(answer.prompt["fp"], other.prompt["fp"])
        for wrong in ("from the general-purpose agent, which", "from the agent"):
            bad = raw.replace("from the general-purpose agent", wrong)
            self.assertIsNone(parse("claude", Screen(herdr.parser_text(bad), bad, 119, 60, False)))

    def test_hints_of_a_later_claude_below_the_editor(self):
        rule = "\x1b[38;2;80;83;111m" + "─" * 119 + "\x1b[0m"
        def editor(status):
            raw = "\n".join(("⏺ Done.", "", rule, "❯\xa0\x1b[7m \x1b[0m", rule, "  " + status))
            return composer("claude", Screen(herdr.parser_text(raw), raw, 119, 40, False))
        mode = "⏵⏵ bypass permissions on (shift+tab to cycle)"
        for more in ("", " · gh auth login for PR status · ← 1 agent", " · install gh for PR status", " · PR #123 · ← for agents",
                     " · view artifacts", " · PR #12 approved", " · gh auth login for PR st…",
                     " · 1 shell · ⧉ 花园的计划 · ← 1 agent · ↓ to manage", " · ⧉ Garden plan", " · ⧉ 花园…", " · ⧉…",
                     " · ⧉ Garden · spring · 2027 · ← for agents", " · ⧉ How to enter the garden?",
                     # Nobody knows what a later one adds. It names no key, so it is a remark.
                     " · something nobody knows", " · something nobody kno…", " · 1 shell · ☂ 花园 · ← 1 agent",
                     " · something nobody knows · ⧉ Garden"):
            self.assertEqual(editor(mode + more), "", more)
        for more in (" · esc to stop", " · esc to st…", " · enter to return", " · return to team lead", " · tab to amend",
                     " · enter to confirm", " · ⧉ Garden · esc to stop", " · ⧉ Garden · enter to confirm", " · ⧉ esc to cancel",
                     " · x to delete", " · 2 selected: d", " · press y", " · remove?", " · 1. Yes", " · y"):
            self.assertIsNone(editor(mode + more), more)
        self.assertIsNone(editor("something nobody knows"))
        self.assertEqual(editor("? for shortcuts · something nobody knows"), "")

    def test_folder_trust(self):
        app = "/Users/me/work/a-very-long-repository-name-with-even-more-components/app"
        for agent, folder, scope in (("claude", "/Users/me", dict(home=True)),
                                     ("claude", app, dict(root=app[:-4])),
                                     ("codex", app, dict(root=app[:-4])),
                                     ("codex", app, {}), ("agy", app, {})):
            def screen(ansi):
                return Screen(herdr.parser_text(ansi), ansi, width, 60, False)

            for width in (40, 54, 120):
                originals = []
                for selected in (1, 2):
                    with self.subTest(agent=agent, folder=folder, width=width, selected=selected):
                        raw = trust_screen(agent, folder, **scope, width=width, selected=selected)
                        view = screen(raw)
                        answer = parse(agent, view)
                        self.assertIsNotNone(answer)
                        self.assertTrue(looks_open(agent, view))
                        self.assertIsNone(composer(agent, view))
                        self.assertEqual(answer.prompt["detail"], scope.get("root", folder))
                        self.assertEqual(answer.prompt["kind"], "approval")
                        self.assertIn("信任", answer.prompt["title"])
                        self.assertEqual(answer.trust.inside, folder if agent == "codex" and scope else "")
                        self.assertEqual(answer.state, State(str(selected)))
                        roles = ["reject", "accept"] if agent == "claude" else ["accept", "reject"]
                        self.assertEqual([o["role"] for o in answer.prompt["options"]], roles)
                        self.assertEqual(answer.actions, {str(i): nav(answer.state, i, "enter") for i in (1, 2)})
                        originals.append(answer)
                        self.assertIsNone(parse(agent, replace(view, scrolled=True)))
                        self.assertIsNone(parse(agent, replace(view, ansi="")))
                        docked, _ = self.dock(view)
                        with patch.object(herdr, "read", return_value=dict(text=docked)):
                            left = herdr.screen(dict(kind=agent, rect=dict(width=width + 61, height=60)))
                        self.assertEqual(parse(agent, left), answer)
                        if agent == "agy":
                            # The first complete frame has just the navigation
                            # footer, followed by the model, then its mode.
                            self.assertEqual(parse(agent, screen(raw.rsplit("\n", 1)[0])), answer)
                            self.assertEqual(parse(agent, screen(raw.replace("auto · ", ""))), answer)
                            self.assertIsNone(parse(agent, screen(raw.replace("Gemini Neon · high", "Confirm payment"))))
                        for bad in ("● Displaying a file\n" + raw, "❯ cat sample.txt\n" + raw,
                                    raw + "\n❯ New message", raw + "\n  3. Always allow",
                                    raw.replace("enter", "pay"), raw.replace("trust", "open"),
                                    raw.replace("exit", "accept").replace("Back to", "Open"),
                                    raw.replace("  ↑/↓", "  Another choice\n  ↑/↓")
                                       .replace("enter to", "Maybe later\n enter to")
                                       .replace("  enter continue", "  3. Later\n  enter continue"),
                                    raw.rsplit("\n", 2 if agent == "agy" else 1)[0],
                                    re.sub(r"\x1b\[[0-9;]*m", "", raw)):
                            self.assertNotEqual(bad, raw)
                            self.assertIsNone(parse(agent, screen(bad)))
                first, moved = originals
                self.assertNotEqual(first.prompt["fp"], moved.prompt["fp"])
                self.assertTrue(ready(first, moved, first.actions["2"][-1], None))
                self.assertFalse(ready(first, first, first.actions["2"][-1], None))

    def claude(self, *footer, field="❯\xa0", title=False, width=100, cursor=True):
        """A synthetic editor with its footer, as Claude Code 2.1.354 paints it."""
        top = "─" * (width - 9) + " a name ─" if title else "─" * width
        rows = ["⏺ Done.", "", top, field, "─" * width, *("  " + s for s in footer)]
        ansi = list(rows)
        ansi[2] = "\x1b[38;2;1;1;1m" + ansi[2] + "\x1b[0m"
        ansi[4] = "\x1b[38;2;1;1;1m" + ansi[4] + "\x1b[0m"
        if cursor:
            ansi[3] += "\x1b[7m \x1b[0m"
            rows[3] += " "
        return Screen(text="\n".join(rows), ansi="\n".join(ansi), cols=width, rows=40, scrolled=False)

    def test_agy_news(self):
        def screen(*note, field="> hello", foot="auto · Gemini Neon · high", width=100):
            rows = ["  Antigravity CLI", "", *(" ┃ " + s for s in note), "─" * width, field, "─" * width, foot.rjust(width)]
            ansi = [s if not s.startswith("─") else "\x1b[38;2;1;1;1m" + s + "\x1b[0m" for s in rows]
            return Screen(text="\n".join(rows), ansi="\n".join(ansi), cols=width, rows=40, scrolled=False)
        news = ("Introducing Gemini Helium", "Fast and efficient.", "esc to dismiss")
        self.assertEqual(composer("agy", screen(*news)), "hello")
        self.assertFalse(looks_open("agy", screen(*news)))
        self.assertTrue(clear("agy", screen(*news)))
        for note in (("Delete all files?", "esc to dismiss"), ("Pick one", "> 1. Yes", "esc to dismiss"),
                     ("Introducing", "enter to confirm", "esc to dismiss"), ("Introducing", "esc to cancel"),
                     ("Requesting permission for:", "rm -r build", "esc to dismiss"), ("Introducing Helium", "  Allow", "esc to dismiss")):
            for idle in ({}, dict(field=">", foot="? for shortcuts" + " " * 50 + "auto · Gemini Neon · high")):
                self.assertTrue(looks_open("agy", screen(*note, **idle)), note)
                self.assertFalse(clear("agy", screen(*note, **idle)))
        idle = screen(*news, field=">", foot="? for shortcuts" + " " * 50 + "auto · Gemini Neon · high")
        self.assertFalse(looks_open("agy", idle))

    def test_agy_tasks_below_the_editor(self):
        """Commands and helpers that go on are listed there. Not a question, however long they take."""
        def screen(*tasks, field=">", foot="? for shortcuts", width=100, head=()):
            rule = "─" * width
            foot += "auto · Gemini Neon · high · 4 task(s) · /tasks".rjust(width - len(foot))
            rows = ["  ok", *head, "", rule, field, rule, *tasks, rule, foot]
            ansi = [s if s != rule else "\x1b[38;2;1;1;1m" + s + "\x1b[0m" for s in rows]
            return Screen(text="\n".join(rows), ansi="\n".join(ansi), cols=width, rows=40, scrolled=False)
        run = "  ● [03:17:17] sleep 74 running"
        for tasks in ((run,), (run, run, run, run, "  ↓ 5 more"), ("  ↑ 2 more", run),
                      ("  ● Agent(self: Sleep Runner) · Gemini Neon  Working · 2s", run)):
            for foot in ("? for shortcuts", "esc to cancel"):
                with self.subTest(tasks=tasks, foot=foot):
                    self.assertEqual(composer("agy", screen(*tasks, foot=foot)), "")
                    self.assertTrue(clear("agy", screen(*tasks, foot=foot)))
                    self.assertFalse(looks_open("agy", screen(*tasks, foot=foot)))
                    self.assertEqual(composer("agy", screen(*tasks, field="> hello", foot=foot)), "hello")
        for tasks in (("> ● [03:17:17] sleep 74 running",), ("Requesting permission for:", run), ("  Stop sleep 74?",),
                      (run, "  enter to select"), ("  1. Yes", "  2. No")):
            with self.subTest(other=tasks):
                self.assertIsNone(composer("agy", screen(*tasks)))
                self.assertFalse(clear("agy", screen(*tasks)))

    def test_claude_footers(self):
        mode = "⏵⏵ bypass permissions on"
        agents = ("", "⏺ main", "◯ general-purpose  wait one          4s · ↓ 27.0k tokens", "◯ Explore  look around     3s")
        good = [
            (mode + " (shift+tab to cycle) · ← 1 agent",), (mode + " · 2 shells · ← 1 agent · ↓ to manage",),
            (mode + " · 2 shells · esc to interrupt · ← 1 agent · ↓ to manage",), (mode + " · 2 shells · ←…",),
            (mode + " · 2 shells · ← 1 agent · ↓ to …",), (mode + " (shift+tab to cycle) · ← 1 age…",),
            (mode + " · ← 1 agent · …",), (mode + " (shift+tab to cy…",), ("⏵⏵ don't ask on · ? for shortcuts",),
            ("⏸ plan mode on · 5 background tasks",), (mode + " · 1 shell          Context left until auto-compact: 8%",),
            (mode + " (shift+tab to cycle) · ← 1 agent · ↓ to manage", *agents),
            # More agents than the list shows. It was no editor for the phone then, and nothing could be sent.
            (mode + " · 16 background tasks · esc to interrupt · ← 16 agents · ↓ to manage", *agents, "↓ 10 more"),
            (mode + " · ← 16 agents · ↓ to manage", agents[0], agents[1], "↑ 2 more", *agents[2:], "↓ 8 more"),
        ]
        for footer in good:
            with self.subTest(footer=footer[0], rows=len(footer)):
                for title in (False, True):
                    screen = self.claude(*footer, title=title)
                    self.assertEqual(composer("claude", screen), "")
                    self.assertTrue(clear("claude", screen))
                    self.assertFalse(looks_open("claude", screen))
                    self.assertFalse(prompts.away("claude", screen))
        for footer in ((mode + " · 5 background tasks · enter to view tasks", *agents), ("↑/↓ to select", *agents), ("↑/↓ to select", *agents, "↓ 10 more")):
            with self.subTest(aside=footer[0]):
                screen = self.claude(*footer, cursor=False)
                self.assertEqual(composer("claude", screen), "")
                self.assertTrue(prompts.away("claude", screen))
        # A sub-agent is open. The editor would write to that one.
        other = ("", "◯ main", "⏺ general-purpose  wait one    4s", "◯ general-purpose  wait two    3s")
        bad = [(mode + " · ← 1 agent · ↓ to manage", *other), (mode + " · ← 16 agents · ↓ to manage", *other, "↓ 10 more"),
               (mode + " · ← 16 agents", *agents, "↓ 10 more?"), (mode + " · ← 16 agents", *agents, "2 more"), (mode + " (shift+tab to cycle) · esc to stop · ← 1 agent",),
               (mode + " · Delete everything?",), (mode + " · esc to cancel",), (mode + " · 2 shells      esc to cancel",),
               (mode + " · 2 sh? …",), ("bypass permissions on",), (mode, "", "main"), (mode, "1. Yes", "2. No"), (mode + " · ← 1 agent · ↑…x",),
               (mode + " (shift+tab to cycle) · esc to …",), (mode + "     esc to stop",)]
        for footer in bad:
            with self.subTest(bad=footer[0], rows=len(footer)):
                screen = self.claude(*footer)
                self.assertIsNone(composer("claude", screen))
                self.assertFalse(clear("claude", screen))
        self.assertIsNone(composer("claude", self.claude(mode, field="❯\xa0Message @general-purpose…", title=True)))
        for footer in ((mode + " · ← 1 agent", *other), (mode + " (shift+tab to cycle) · esc to stop",), (mode + " · esc to …",),
                       (mode + " · esc to…",), (mode + " · esc to s…",), (mode + " · esc to st…",), (mode + " · esc to sto…",)):
            self.assertTrue(prompts.elsewhere("claude", self.claude(*footer)))
        for footer in good + [(mode + " · 5 background tasks · enter to view tasks", *agents)]:
            self.assertFalse(prompts.elsewhere("claude", self.claude(*footer)))
        self.assertFalse(prompts.framed("claude", self.claude(mode, "1. Yes", "2. No")))
        dialog = self.claude(mode + " · something new")
        self.assertFalse(prompts.framed("claude", replace(dialog, text="Bash command\n❯ 1. Yes\n" + dialog.text)))
        # Something new below an editor is no request, a list of answers is.
        self.assertTrue(prompts.framed("claude", self.claude(mode + " · something new")))
        self.assertFalse(prompts.framed("claude", self.claude(mode, field="❯ 1. Yes")))
        self.assertFalse(prompts.framed("claude", self.claude("esc to cancel")))

    def test_claude_slash_hints(self):
        prefix = "⏵⏵ bypass permissions on (shift+tab to cycle) · "
        hint = "/tasks to see subagents"
        for part in [hint, "/jobs to view running jobs", "/view-more to show details",
                     *(hint[:i] + "…" for i in range(len(hint)+1))]:
            screen = self.claude(prefix + part)
            self.assertEqual(composer("claude", screen), "", part)
            self.assertTrue(clear("claude", screen), part)
        for part in ("/tasks", "/tasks to delete everything?", "/tasks to see · esc to cancel",
                     "/jobs to see esc to stop", "/tasks to see 1. Yes", "/tasks to see enter to confirm"):
            self.assertIsNone(composer("claude", self.claude(prefix + part)), part)

    def test_notes_above_the_status(self):
        """Pinned notices and the person's own status line stand between the editor and the status."""
        mode = "⏵⏵ bypass permissions on"
        agents = ("", "⏺ main", "◯ general-purpose  wait one          4s · ↓ 27.0k tokens")
        status = (mode + " · 4 background tasks · esc to interrupt · ← 1 agent · ↓ to manage", *agents)
        notes = [("",), tuple("note %d" % i for i in range(9)),
                 ("⚠ fugato-live: Codex · 2 running",), ("● Frege, Curie, Euler · 4m · Tarski asks Claude",),
                 ("○ Tarski queued",), ("Boole blocked · /fugato-live",), ("~/proj  main  Opus 5.6  $1.20", "ctx 41%", "● 5 workers · 5m"),
                 ("⚠ fugato-live: Codex · 2 running" + " " * 30 + "new task? /clear to save 756.4k tokens",)]
        for above in notes:
            for below in (status, (mode + " (shift+tab to cycle) · ← 1 agent",), ("? for shortcuts",), ("⏸ plan mode on (shift+tab to cycle)",)):
                with self.subTest(note=above[0], status=below[0]):
                    screen = self.claude(*above, *below)
                    self.assertEqual(composer("claude", screen), "")
                    self.assertTrue(clear("claude", screen))
                    self.assertFalse(looks_open("claude", screen))
                    self.assertFalse(prompts.elsewhere("claude", screen))
                    self.assertTrue(holds("claude", self.claude(*above, *below, field="❯\xa0hello there"), "hello there"))
            self.assertTrue(prompts.away("claude", self.claude(*above, mode + " · 5 background tasks · enter to view tasks", *agents, cursor=False)))
        for above in (("❯ /compact  Compact",), ("1. Yes", "2. No"), ("Delete everything?",), ("esc to cancel",), ("Esc to stop",),
                      ("+ notes.md",), ("◯ main",), ("enter to confirm",)):
            with self.subTest(bad=above[0]):
                self.assertIsNone(composer("claude", self.claude(*above, mode + " (shift+tab to cycle)")))
        # A note alone is no status.
        for footer in (("⚠ fugato-live: Codex · 2 running",), ("● Frege · 4m", "something new"), ("⚠ a: b", "something new · " + mode)):
            self.assertIsNone(composer("claude", self.claude(*footer)))
        self.assertEqual(composer("claude", self.claude("⚠ a: b", mode + " · something new")), "")
        self.assertTrue(prompts.elsewhere("claude", self.claude("⚠ a: b", mode + " (shift+tab to cycle) · esc to stop")))
        for notice in ("按回车确认", "Press Enter to allow", "Enter to delete", "Enter to confirm"):
            with self.subTest(notice=notice):
                for field in ("❯\xa0", "❯\xa0hello"):
                    view = self.claude(notice, "? for shortcuts", field=field)
                    self.assertIsNone(composer("claude", view))
                    self.assertFalse(holds("claude", view, "hello"))
                    self.assertTrue(looks_open("claude", view))
                    self.assertFalse(prompts.framed("claude", view))
                    self.assertFalse(prompts.safe_to_paste("claude", view))

    def dock(self, screen, width=60, rows=None):
        """The same screen with a plugin's pane beside its first rows, as Claude Code 2.1.354 paints it."""
        edge = "\x1b[0m\x1b[2m\x1b[48;2;38;38;38m│\x1b[0m\x1b[48;2;38;38;38m"
        lines = screen.ansi.split("\n")
        lines = [""] * max(0, 8 - len(lines)) + lines
        left = max(prompts._cells(herdr.parser_text(s)) if s else 0 for s in map(herdr.CONTROL.sub, [""] * len(lines), lines))
        rows = len(lines) if rows is None else rows + len(lines) - len(screen.ansi.split("\n"))
        content = ["✕ ", "Fugato · 6 workers", "❯✓ Adrian  worker", "1. Yes", "esc to cancel", "│ a table │", "› git diff"]
        for i in range(rows):
            text = content[i] if i < len(content) else "done?"
            pad = left - prompts._cells(herdr.CONTROL.sub("", lines[i]))
            text = text.rjust(width) if not i else text.ljust(width)
            lines[i] += " " * pad + edge + text + "\x1b[0m\r"
        return "\n".join(lines), left

    def test_pane_beside_the_conversation(self):
        for name, screen in SCREENS.items():
            if name[0].startswith(("codex", "agy")) or parse("claude", screen) is None:
                continue
            with self.subTest(dialog=name):
                ansi, left = self.dock(screen)
                rest, width = prompts.undock(ansi)
                self.assertEqual(width, left)
                kept, before = ("\n".join(s.rstrip() for s in text.split("\n")).strip() for text in (herdr.parser_text(rest), screen.text))
                self.assertEqual(kept, before)
                self.assertIsNone(parse("claude", Screen(herdr.parser_text(ansi), ansi, left + 61, 60, False)))
                self.assertEqual(parse("claude", Screen(herdr.parser_text(rest), rest, screen.cols, 60, False)).prompt,
                                 parse("claude", screen).prompt)
        # An editor below the pane is as wide as the terminal.
        screen = self.claude("⏵⏵ bypass permissions on (shift+tab to cycle)")
        ansi, left = self.dock(screen, rows=2)
        rest, width = prompts.undock(ansi)
        self.assertIsNone(width)
        self.assertEqual(composer("claude", Screen(herdr.parser_text(rest), rest, 100, 60, False)), "")
        # The pane may have no ground of its own: the terminal shows through.
        clear_pane = ansi.replace("\x1b[48;2;38;38;38m", "")
        rest, width = prompts.undock(clear_pane)
        self.assertIsNone(width)
        self.assertNotIn("Fugato", rest)
        self.assertEqual(composer("claude", Screen(herdr.parser_text(rest), rest, 100, 60, False)), "")
        # Nothing else is cut: a table, a pane without a close mark, one whose edge
        # does not stand in one column, a low one.
        lines = clear_pane.split("\n")
        for other in (screen.ansi, "│ a │ ✕\n" * 9, ansi.replace("✕", "x"), "\n".join(lines[:3]),
                      "\n".join([lines[0], *(" " * i + line for i, line in enumerate(lines[1:], 1))])):
            self.assertEqual(prompts.undock(other), (other, None))

    GROUND = "\x1b[48;2;54;55;72m"

    def filled(self, *field, above=("",), dots=(), width=60, status=("  GPT-6.3 Astra xhigh fast · ~", "  ← for agents · ? for shortcuts")):
        """Codex 0.180 in a terminal that tells its colour, as in Ghostty."""
        rows = [""] + [("› " if not i else "  ") + s for i, s in enumerate(field)] + [""]
        for y, x in dots:
            rows[y] = rows[y].ljust(x) + "⠁" + rows[y][x+1:]
        rows = ["\x1b[0m\x1b[1m" + self.GROUND + r[:1] + "\x1b[0m" + self.GROUND + r[1:] +
                " " * (width - prompts._cells(r)) + "\x1b[0m\r" for r in rows]
        ansi = "\n".join([*above, *rows, *("\x1b[2m" + s + "\x1b[0m" for s in status)])
        return ansi, herdr.parser_text(prompts.unfill(ansi))

    def test_codex_on_a_ground_of_its_own(self):
        def view(*args, **more):
            ansi, text = self.filled(*args, **more)
            return Screen(text, prompts.unfill(ansi), 60, 40, False)
        # The user's own terminal, with the line about where Codex runs.
        ansi = prompts.unfill((HERE / "prompt_screens/ghostty/codex-start.ansi").read_text())
        start = Screen(herdr.parser_text(ansi), ansi, 172, 43, False)
        self.assertEqual(composer("codex", start), "")
        self.assertTrue(clear("codex", start))
        self.assertFalse(looks_open("codex", start))
        hint = "\x1b[2mAsk Codex to do anything\x1b[0m" + self.GROUND
        for dots in ((), ((0, 5), (2, 41))):
            empty = view(hint, dots=dots)
            self.assertEqual(composer("codex", empty), "", dots)
            self.assertEqual(composer("codex", view("hello there", dots=dots)), "hello there")
        self.assertTrue(holds("codex", view("one", "", "two"), "one\n\ntwo"))
        self.assertFalse(holds("codex", view("one", "two"), "one two three"))
        # A message above has the same ground. It is not an editor, with or without one below.
        message = self.filled("an earlier message", status=())[0].split("\n")
        self.assertEqual(composer("codex", view(hint, above=message + [""])), "")
        for below in ((), ("",), ("  1. Yes", "  2. No", "  3. Maybe", "  enter to confirm")):
            ansi = "\n".join([*message, *below])
            self.assertEqual(prompts.unfill(ansi), ansi)

    def test_codex_pages_and_side_pane(self):
        folder = HERE / "prompt_screens/ghostty"
        def view(name):
            with patch.object(herdr, "read", return_value=dict(text=(folder / name).read_text())):
                screen = herdr.screen(dict(kind="codex", rect=dict(width=148, height=43)))
            return screen, screen.cols if screen.codex_side else None
        # /status: a page with tabs. Esc closes it, and it asks nothing.
        status, width = view("codex-status.ansi")
        self.assertIsNone(width)
        self.assertIsNone(composer("codex", status))
        self.assertTrue(prompts.page("codex", status))
        self.assertIsNotNone(prompts.navigation("codex", None, status))
        self.assertIn("›", status.text)
        asked = replace(status, **{k: getattr(status, k).replace("不要别的。", "这样可以？") for k in ("text", "ansi")})
        self.assertNotEqual(asked.text, status.text)
        self.assertIsNotNone(prompts.navigation("codex", None, asked))
        # /diff opens a pane of Codex's own at the right, and that one has the keys:
        # the editor has lost its hint. Nothing may be typed as if it were empty.
        side, width = view("codex-diff.ansi")
        self.assertLess(width, 148)
        self.assertNotIn("Opening", side.text)
        self.assertIn("›", side.text)
        self.assertNotEqual(composer("codex", side), "")
        self.assertFalse(clear("codex", side) and composer("codex", side) == "")
        self.assertFalse(prompts.safe_to_paste("codex", side))

    def test_wrapped_chinese(self):
        """Pasted into the three real editors at 148 columns, below a terminal that tells its colours."""
        folder = HERE / "prompt_screens/ghostty"
        for name, text in json.loads((folder / "texts.json").read_text()).items():
            for agent in ("codex", "claude", "agy"):
                with self.subTest(agent=agent, text=name):
                    ansi = (folder / f"{agent}-{name}.ansi").read_text()
                    screen = Screen(herdr.parser_text(ansi), ansi, 148, 43, False, focused=False)
                    self.assertTrue(holds(agent, screen, text))
                    for other in (text[:-1], text[:-3] + "别的。", text[1:], text[:40] + "\n" + text[40:]):
                        self.assertFalse(holds(agent, screen, other))
        for left, right in (("说" * 26 + "，", "“（这是括号"), ("用 " + "a" * 50 + "/", "build-mac.zsh"), ("字" * 28, "，然后")):
            self.assertTrue(prompts._wraps(left, right, 57), (left, right))
        for left, right in (("短", "，然后"), ("one", "two"), ("短的", "一行")):
            self.assertFalse(prompts._wraps(left, right, 57), (left, right))

    def test_no_focus_no_cursor(self):
        """Without focus Claude Code paints no cursor. This is the normal case while the phone is in use."""
        mode = "⏵⏵ bypass permissions on (shift+tab to cycle) · ← 1 agent"
        for note in ((), ("⚠ fugato-live: Codex · 2 running",)):
            screen = self.claude(*note, mode, cursor=False)
            self.assertEqual(composer("claude", screen), "")
            self.assertTrue(clear("claude", screen))
            self.assertFalse(looks_open("claude", screen))
            full = self.claude(*note, mode, field="❯\xa0hello there", cursor=False)
            self.assertEqual(composer("claude", full), "hello there")
            self.assertTrue(holds("claude", full, "hello there"))
            self.assertFalse(holds("claude", full, "hello"))
            # Something else on the screen has the cursor: the keys go there.
            other = replace(screen, ansi="a \x1b[7mb\x1b[0m\n" + screen.ansi, text="a b\n" + screen.text)
            self.assertIsNone(composer("claude", other))
            self.assertIsNone(composer("claude", replace(other, focused=True)))
            # Herdr says that the pane has no focus: a mark in the transcript is none.
            self.assertEqual(composer("claude", replace(other, focused=False)), "")
            below = self.claude(*note, mode, "", "⏺ main", "◯ general-purpose  wait one    4s", cursor=False)
            marked = replace(below, ansi=below.ansi.replace("⏺ main", "\x1b[7m⏺ main\x1b[0m"), focused=False)
            self.assertIsNone(composer("claude", marked))
            # Without colours nobody can tell a suggestion from a draft.
            self.assertIsNone(composer("claude", replace(screen, ansi=screen.text)))

    def test_every_capture(self):
        for agent, count in [("claude", 66), ("codex", 51), ("agy", 58)]:
            frames = list(inputs(agent))
            self.assertEqual(len(frames), count)
            for name, data in frames:
                with self.subTest(agent=agent, name=name):
                    screen = input_screen(data)
                    invalid = data.get("unsafe", False)
                    paste = unpack(data.get("paste", ""))
                    expected = None if invalid else data.get("field", paste)
                    self.assertIsNone(parse(agent, screen))
                    self.assertEqual(composer(agent, screen), expected)
                    self.assertEqual(composer(agent, replace(screen, cols=231)), expected)
                    self.assertEqual(clear(agent, screen), not invalid)
                    self.assertEqual(looks_open(agent, screen), invalid)
                    self.assertEqual(holds(agent, screen, paste),
                                     bool(expected and not data.get("ambiguous")))
                    self.assertFalse(holds(agent, screen, "unrelated"))
                    self.assertFalse(holds(agent, screen, ""))
                    if paste:
                        self.assertFalse(holds(agent, screen, paste + "\nextra\nextra"))
                        if expected and not expected.startswith("[Pasted"):
                            self.assertFalse(holds(agent, screen, "X" + paste))
                            self.assertFalse(holds(agent, screen, paste + "X"))
                    stale = replace(screen, scrolled=True)
                    self.assertIsNone(composer(agent, stale))
                    self.assertFalse(clear(agent, stale))
                    self.assertFalse(holds(agent, stale, paste))

    def test_streaming_spaces(self):
        frames = dict(inputs("agy"))
        for name in ("working", "busyblank", "busywspace"):
            screen = input_screen(frames[name])
            self.assertEqual(composer("agy", screen), "")
            self.assertFalse(holds("agy", screen, "end"))
        streamed = input_screen(frames["busyword"])
        self.assertEqual(composer("agy", streamed), "    end")
        for text in ("end", "  end", "    end"):
            self.assertTrue(holds("agy", streamed, text))
        for text in ("     end", "en", "nd", "e nd", "end!", "\nend"):
            self.assertFalse(holds("agy", streamed, text))
        for agent in ("agy", "claude", "codex"):
            idle = dict(inputs(agent))
            self.assertEqual(composer(agent, input_screen(idle["blank"])), "")
            self.assertFalse(holds(agent, input_screen(idle["leading"]), "a word"))
        for prefix in ("X ", "\n  "):
            rows = [s.replace("end", prefix + "end") for s in frames["busyword"]["ansi"]]
            self.assertFalse(holds("agy", lab_frame(rows, 120, 40), "end"))
        queued = lab_frame([*frames["busyword"]["ansi"][:-1], frames["queued"]["ansi"][-1]], 120, 40)
        self.assertFalse(holds("agy", queued, "end"))

    def test_placeholder_counts(self):
        for agent in ("codex", "agy", "claude"):
            frames = dict(inputs(agent))
            data = frames["long"]
            full = input_screen(data)
            self.assertTrue(holds(agent, full, "a" * 16384))
            self.assertFalse(holds(agent, full, "a" * 16385))
            self.assertFalse(holds(agent, full, data["field"]))
            if agent == "claude":
                self.assertFalse(holds(agent, full, "a" * 800))
                self.assertFalse(holds(agent, full, "🌷" * 400))
                # A typed serial without the expand hint is just text.
                no_hint = lab_frame([*data["ansi"][:-1], "  ⏸ manual mode on"], 120, 20)
                self.assertFalse(holds(agent, no_hint, "a" * 16384))
            else:
                self.assertFalse(holds(agent, full, "a" * 16383))
            lines = frames["longlines"]
            paste = unpack(lines["paste"])
            self.assertFalse(holds(agent, input_screen(lines), paste.replace("\n", "", 1)))
            self.assertFalse(holds(agent, full, "a\x1b" + "a" * 16382))

    def test_narrow_model_picker(self):
        cases = json.loads((HERE / "prompt_screens/engine/claude.json").read_bytes())
        view = lab_frame(cases["picker-narrow"], 72, 40)
        docked, _ = self.dock(view)
        raw, width = prompts.undock(docked)
        self.assertEqual(width, 72)
        menu = parse("claude", view)
        self.assertEqual(parse("claude", Screen(herdr.parser_text(raw), raw, width, 40, False)), menu)
        self.assertEqual(menu.state.focus, "2")
        self.assertEqual(menu.prompt["keys"], ["s", "←/→"])
        options = menu.prompt["options"]
        self.assertEqual([o["label"] for o in options], ["Default (recommended)", "Opus", "Fable", "Sonnet", "Haiku"])
        self.assertEqual([o["label"] for o in options if o["current"]], ["Opus"])
        self.assertEqual(options[0]["note"], options[1]["note"])
        self.assertTrue(options[0]["note"].endswith("everyday tasks"))
        for width in range(60, 81):
            lines = ["▔"*width, "  Select model"]
            lines += textwrap.wrap(" ".join(row.strip() for row in view.text.splitlines()[2:4]),
                                   width-2, initial_indent="  ", subsequent_indent="  ") + [""]
            for number, label, note, current in menu.menu_rows:
                prefix = ("  ❯ " if current else "    ") + number + ". " + label + (" ✔" if current else "")
                lines += textwrap.wrap(note, width-2, initial_indent=prefix.ljust(30), subsequent_indent=" "*30)
            other = parse("claude", frame("\n".join(lines + view.text.splitlines()[-4:]), width))
            self.assertEqual(other.prompt["options"], options, width)
        self.assertEqual(composer("claude", lab_frame(cases["after-esc"], 72, 40)), "")
        for draft in (" idea", "  idea  ", "idea "):
            self.assertEqual(composer("claude", self.claude("? for shortcuts", field="❯\xa0"+draft)), draft)

    def test_blank_editor(self):
        from daily_cases import editor
        cases = json.loads((HERE / "prompt_screens/engine/claude.json").read_bytes())
        for agent in ("claude", "codex", "agy"):
            frames = [editor(agent, " \n  ").replace("─"*72, "─"*w) for w in (60, 147)]
            if agent == "claude":
                frames.append("\n".join(cases["editor-called-draft"]))
            for raw in frames:
                for ansi in (raw, self.dock(Screen(herdr.parser_text(raw), raw, 148, 42, False))[0]):
                    with patch.object(herdr, "read", return_value=dict(text=ansi)):
                        screen = herdr.screen(dict(kind=agent, rect=dict(width=148, height=42)))
                    self.assertEqual(composer(agent, screen), "", agent)
                    self.assertEqual(prompts.draft(agent, screen), "", agent)

    def test_ghost_and_literal(self):
        for agent, marker, dim in [("claude", "❯\xa0", "2"), ("codex", "› ", "2"),
                                   ("agy", "> ", "38;2;154;160;166")]:
            data = dict(inputs(agent))["idle"]
            rows = data["ansi"]
            i = next(i for i, s in enumerate(rows) if marker[0] in s)
            for value in ("Try some help", "Ask Codex to do anything", "custom completion"):
                with self.subTest(agent=agent, value=value):
                    cursor = "\x1b[7m \x1b[0m" if agent == "claude" else ""
                    ghost = (cursor + f"\x1b[{dim}m{value}\x1b[0m")
                    empty = agent == "claude" or agent == "codex" and value == "Ask Codex to do anything"
                    suffix = "" if agent == "claude" else value
                    for painted, wanted in [(ghost, "" if empty else value), ("typed" + ghost, "typed" + suffix),
                                            (value + cursor, value)]:
                        screen = lab_frame(rows[:i] + [marker + painted] + rows[i+1:], 120, 40)
                        self.assertEqual(composer(agent, screen), wanted)
                        self.assertEqual(holds(agent, screen, value), wanted == value)
                        self.assertFalse(looks_open(agent, screen))
                        self.assertTrue(clear(agent, screen))
                        plain = replace(screen, ansi="")
                        self.assertIsNone(composer(agent, plain))
                        self.assertFalse(holds(agent, plain, value))

    def test_recoloured_draft(self):
        for agent in ("codex", "agy", "claude"):
            view = input_screen(dict(inputs(agent))["ascii"])
            for color in ("38;2;154;160;166", "2", "38;5;8"):
                with self.subTest(agent=agent, color=color):
                    grey = f"\x1b[{color}mA tiny note.\x1b[0m"
                    local = repaint(view, "A tiny note.", grey)
                    self.assertNotEqual(composer(agent, local), "")
                    self.assertNotEqual(prompts.draft(agent, local), "")
                    hidden = repaint(view, "A tiny note.", "hello" + grey)
                    self.assertFalse(holds(agent, hidden, "hello"))
                    hidden = lab_frame([""] * 10 + hidden.ansi.splitlines(), hidden.cols, hidden.rows + 10)
                    self.assertFalse(prompts.paste_seen(agent, input_screen(dict(inputs(agent))["idle"]),
                                                        hidden, "hello"))

    def test_no_colour_no_guess(self):
        for agent in ("claude", "codex", "agy"):
            for name, data in inputs(agent):
                screen = input_screen(data)
                if composer(agent, screen) != "":
                    continue
                lines = screen.text.splitlines()
                top = [i for i, s in enumerate(lines) if s.startswith("────")][-2]
                visible = lines[top+1][2:]
                if not visible:
                    continue
                with self.subTest(agent=agent, name=name):
                    for ansi in ("", screen.text, "\x1b[0m" + screen.text):
                        unstyled = replace(screen, ansi=ansi)
                        self.assertIsNone(composer(agent, unstyled))
                        self.assertFalse(holds(agent, unstyled, visible))
                        self.assertFalse(clear(agent, unstyled))

    def test_codex_command_rejection(self):
        captures = json.loads((HERE / "prompt_screens/pages2.json").read_bytes())
        agent = lab_frame(captures["codex-agent"], 148, 48)
        self.assertFalse(holds("codex", agent, "/agent"))  # completion would submit /agents
        self.assertFalse(prompts.unknown_command(agent, "/agent"))
        rows = captures["codex-memory"]
        self.assertTrue(prompts.unknown_command(lab_frame(rows, 148, 48), "/memory"))
        rows = [s.replace("─" * 148, "─" * 72).replace("supported commands.", "supported\n  commands.")
                for s in rows]
        self.assertTrue(prompts.unknown_command(lab_frame(rows, 72, 48), "/memory"))
        for extra in ("different", "  › newer input"):
            changed = [s.replace("  commands.", extra + "\n  commands.") for s in rows]
            self.assertFalse(prompts.unknown_command(lab_frame(changed, 72, 48), "/memory"))

    def test_command_completions(self):
        commands = {"at": "@calc.py", "exclaim": "!ls", "compact": "/compact", "help": "/help",
                    "clear": "/clear", "foo": "/foo bar", "fooonly": "/foo", "hash": "#test",
                    "helpafter": "/help", "path": "/Users/demo/example.txt is a sample path. Reply only PATHOK. No tools."}
        frames = dict(inputs("commands"))
        self.assertEqual(len(frames), 23)
        for key, data in frames.items():
            agent, *_, case = key.split("-")
            text = ("/he" if agent == "claude" else "/comp") if case == "partial" else commands[case]
            # Even an exact Codex mention consumes Enter to insert the suggestion.
            exact = case not in ("partial", "fooonly") and key != "codex-at"
            screen = input_screen(data)
            with self.subTest(key=key):
                self.assertIsNone(parse(agent, screen))
                self.assertNotEqual(composer(agent, screen), "")
                self.assertEqual(holds(agent, screen, text), exact)
                self.assertEqual(looks_open(agent, screen), not exact)
                for different in (text[1:], text[:-1], text + "x", "/other", "!" + text):
                    self.assertFalse(holds(agent, screen, different))
                self.assertFalse(holds(agent, replace(screen, scrolled=True), text))
                for extra in ("enter to confirm", "❯ 1. Yes", "unrecognised panel"):
                    overlay = lab_frame(data["ansi"] + [extra], screen.cols, screen.rows + 1)
                    self.assertFalse(holds(agent, overlay, text))
                    self.assertFalse(clear(agent, overlay))
                if case in ("at", "compact"):
                    # Keep the draft intact but focus a different suggestion.
                    rows = data["ansi"].copy()
                    token = text.lstrip("@/")
                    lines = screen.text.splitlines()
                    top, bottom = [i for i, s in enumerate(lines) if s.startswith("────")][-2:]
                    row = next(i for i, s in enumerate(lines) if not top < i < bottom
                               and s.strip().startswith(("❯ /", "› /", "> /", "› calc", "> calc", "+ calc")))
                    rows[row] = rows[row].replace(token, "else")
                    changed = lab_frame(rows, screen.cols, screen.rows)
                    self.assertNotEqual(screen.text, changed.text)
                    self.assertFalse(holds(agent, changed, text))

    def test_completion_marker_and_gap(self):
        for agent, name, draft in (("claude", "claude-clear", "/cle"), ("codex", "codex-partial", "/comp")):
            view = input_screen(dict(inputs("commands"))[name])
            if agent == "claude":
                view = repaint(view, "/clear", "/cle")
            idle = input_screen(dict(inputs(agent))["idle"])
            for marker in ("▶ ", "> ", "→ ", "▸ ", "◆ ", "  ", "➔", "** ", "✨️ ", "⏺ ", "• "):
                with self.subTest(agent=agent, marker=marker):
                    changed = repaint(view, prompts._MARKER[agent] + " /", marker + "/")
                    self.assertFalse(holds(agent, changed, draft))
                    self.assertTrue(looks_open(agent, changed))
                    self.assertFalse(prompts.paste_seen(agent, idle, changed, draft))
            rows = view.ansi.splitlines()
            rows.insert(next(i for i, row in enumerate(rows) if "───" in row), "")
            gap = lab_frame(rows, view.cols, view.rows + 1)
            self.assertFalse(holds(agent, gap, draft))
            self.assertTrue(looks_open(agent, gap))

    def test_dialog_controls_override_activity(self):
        working = {"claude": "✢ Thinking…", "agy": "⠋ Working...", "codex": "• Working (1s • esc to interrupt)"}
        for (agent, name), screen in {**SCREENS, **LAB}.items():
            if (agent, name) in LAB_REFUSED:
                continue
            with self.subTest(agent=agent, name=name):
                both = lab_frame(screen.ansi.splitlines() + [working[agent]], screen.cols, screen.rows + 1)
                self.assertFalse(clear(agent, both))
                self.assertTrue(looks_open(agent, both))
        for agent, spinner in working.items():
            idle = dict(inputs(agent))["idle"]["ansi"]
            for fragment in ("❯ 1. Yes", "› 3. Please choose", "> 1. No", "tab to amend · esc to cancel",
                             "↑/↓ Navigate · f full diff", "Press enter to confirm or esc to cancel",
                             "───────────\nWould you continue?", "───────────\n\nQuestion 1/3: Choose"):
                with self.subTest(agent=agent, control=fragment):
                    controls = fragment.splitlines()
                    # A spinner alone cannot retire a dialog. A verified editor
                    # separates transcript examples from controls beneath it.
                    for rows in (controls + [spinner], idle + controls):
                        self.assertFalse(clear(agent, lab_frame(rows, 120, 60)))
                    for suffix in (idle, [spinner] + idle):
                        self.assertTrue(clear(agent, lab_frame(controls + suffix, 120, 60)))

    def test_partial_and_foreign_frames(self):
        for agent in ("claude", "agy", "codex"):
            frames = dict(inputs(agent))
            normal = input_screen(frames["ascii"])
            draft = frames["ascii"]["paste"]
            for k in ("idle", "ascii", "working", "during"):
                rows = frames[k]["ansi"]
                indexes = [i for i, s in enumerate(rows) if "─────" in s]
                for changed in [rows[:indexes[-1]], rows[:indexes[-1]+1],
                                rows[indexes[0]+1:], rows + ["  Unknown overlay"],
                                rows + ["  reverse-i-search: "], rows + ["  enter to confirm"]]:
                    with self.subTest(agent=agent, frame=k, last=changed[-1][:35]):
                        screen = lab_frame(changed, 120, 100)
                        self.assertIsNone(composer(agent, screen))
                        self.assertFalse(holds(agent, screen, draft))
                        self.assertFalse(clear(agent, screen))
                        self.assertTrue(looks_open(agent, screen))
            for broken in (replace(normal, text=normal.text + "x"),
                           replace(normal, ansi=normal.ansi + "\x1b[A"),
                           replace(normal, rows=1), frame(""), frame("not ready"),
                           frame("❯"), frame("› Your answer"), frame("⎿  Done")):
                self.assertIsNone(composer(agent, broken))
                self.assertFalse(holds(agent, broken, draft))
                self.assertFalse(clear(agent, broken))
            self.assertIsNone(composer("shell", normal))
            self.assertFalse(clear("shell", normal))
            self.assertFalse(holds("shell", normal, draft))
        for agent, text in [("claude", "✢ Thinking…"), ("agy", "⠋ Working..."),
                            ("codex", "• Working (1s • esc to interrupt)")]:
            self.assertIsNone(composer(agent, frame(text)))
            self.assertTrue(clear(agent, frame(text)))
            self.assertFalse(looks_open(agent, frame(text)))
            self.assertFalse(clear(agent, frame(text + "\nUnknown overlay")))

    def test_dialog_never_becomes_a_composer(self):
        for (agent, name), screen in {**SCREENS, **LAB}.items():
            if (agent, name) in LAB_REFUSED and not LAB_REFUSED[agent, name]:
                continue
            with self.subTest(agent=agent, name=name):
                self.assertIsNone(composer(agent, screen))
                self.assertFalse(clear(agent, screen))
                self.assertFalse(holds(agent, screen, "Yes"))
                parsed = parse(agent, screen)
                if parsed:
                    for steps in parsed.actions.values():
                        for i, step in enumerate(steps):
                            if step.keys:
                                self.assertEqual(len(step.keys), 1)
                            if i:
                                self.assertTrue(step.recheck)
                                self.assertIsNotNone(step.before)
        for n in (6, 19, 64):
            for marker in ("  › ", "› ", "❯ ", "> "):
                for value in ("", "Type your answer (optional)", "text", "paste"):
                    box = frame("  Question 2/2 (1 unanswered)\n" + "  long question\n" * n + marker + value)
                    self.assertIsNone(composer("codex", box))
                    self.assertFalse(holds("codex", box, value))
                    self.assertFalse(clear("codex", box))
                    self.assertTrue(looks_open("codex", box))

    def test_known_pairs_only(self):
        for agent, screen, original in [
            ("claude", REAL["claude-bash"], "Do you want to proceed?"),
            ("claude", REAL["claude-create"], "Do you want to create notes.md?"),
            ("claude", REAL["claude-edit"], "Do you want to make this edit to calc.py?"),
            ("claude", LAB["claude", "notebook"], "Do you want to make this edit to ink66.ipynb?"),
            ("claude", LAB["claude", "fetch"], "Do you want to allow Claude to fetch this\n content?"),
            ("agy", REAL["agy-command"], "Run this command?"),
            ("agy", REAL["agy-edit"], "Accept this file edit?"),
            ("codex", REAL["codex-cmd"], CMD), ("codex", REAL["codex-edit"], EDITS),
        ]:
            self.assertIn(original, screen.text)
            for request in ("pay the invoice", "sign in", "grant trust", "delete the database",
                            "make this edit to other.py", "create another.md", "use this tool"):
                question = "Do you want to " + request + "?"
                with self.subTest(agent=agent, original=original, question=question):
                    # Filenames can be bold. Replace the whole painted
                    # question, not just plain text (an invalid frame).
                    rows = screen.ansi.splitlines()
                    i = screen.text[:screen.text.index(original)].count("\n")
                    indent = screen.text.splitlines()[i].split(original.splitlines()[0])[0]
                    n = len(original.splitlines())
                    changed = lab_frame(rows[:i] + [indent + question] + rows[i+n:], screen.cols, screen.rows)
                    self.assertEqual(changed.text.splitlines(), screen.text.replace(original, question).splitlines())
                    self.assertIsNone(parse(agent, changed))
                    self.assertTrue(looks_open(agent, changed))
                    self.assertIsNone(composer(agent, changed))
                    self.assertFalse(clear(agent, changed))
        for name, old, new in [("edits", "Edit: ", "New file: "), ("edits46", "New file: ", "Edit: ")]:
            self.assertIsNone(read("agy", name, (old, new)))

    def test_neutral_heading_and_summary(self):
        source = REAL["claude-bash"]
        def changed(heading):
            return replace(source, text=source.text.replace("Bash command", heading),
                           ansi=source.ansi.replace("Bash command", heading))

        for heading in ("Confirm account payment", "Authorize sign-in", "Grant folder trust", "Confirm purchase",
                        "Request sign in", "Cloud login", "Allow access to this directory", "Folder permissions",
                        "New account", "Use saved credentials", "Workspace access", "Allow access to /tmp",
                        "Request authorisation", "Tool authorization", "Project read permissions",
                        "server - authenticate (MCP)", "server - complete authentication (MCP)",
                        "tools - confirm_payment (MCP)", 'Use skill "sign-in"', "确认付款", "授予目录访问权限"):
            for screen in (changed(heading), replace(changed(heading), ansi="")):
                with self.subTest(heading=heading, styled=bool(screen.ansi)):
                    self.assertIsNone(parse("claude", screen))
                    self.assertTrue(looks_open("claude", screen))
                    self.assertFalse(clear("claude", screen))
        original = parse("claude", source)
        for heading in ("Tool use", "demo - list_items (MCP)", "mcp__demo__list_items", 'Use skill "demo:inspect"',
                        'Load skill "report"', "New tool type"):
            with self.subTest(heading=heading):
                tool = parse("claude", changed(heading))
                self.assertEqual(tool.prompt["title"], heading)
                self.assertIn("Fetch users JSON", tool.prompt["note"])
                self.assertNotEqual(tool.base, original.base)
        for summary in ("Check local project", "Transfer money to Alice", "Transfer money to Bob"):
            updated = read("claude", "command", ("Refresh the sample index", summary))
            self.assertEqual(updated.prompt["detail"], "make index")
            self.assertEqual(updated.prompt["note"], summary)
            self.assertNotEqual(updated.base, read("claude", "command").base)

    def test_live_writein(self):
        shots = {key: input_screen(data) for key, data in inputs("writein")}
        parsed = {key: parse("claude", view) for key, view in shots.items()}
        for key, view in shots.items():
            self.assertIsNotNone(parsed[key])
            self.assertTrue(looks_open("claude", view))
            self.assertFalse(clear("claude", view))
            self.assertIsNone(composer("claude", view))
        first = parsed["other1"]
        steps = first.actions["text"]
        self.assertEqual([s.text or s.keys[0] for s in steps], ["down"] * 3 + ["$text", "down", "enter"])
        for i, key in enumerate(("other2", "other3", "other4", "otherpaste", "otherafter4"), 1):
            step = steps[i]
            self.assertTrue(step.recheck)
            self.assertTrue(ready(first, parsed[key], step, "Yellow"))
            for other in set(parsed) - {key}:
                self.assertFalse(ready(first, parsed[other], step, "Yellow"))
        self.assertEqual(parsed["otherafter5"].prompt["step"], "2/2")
        single = parsed["multiedit"]
        paste, move, enter = single.actions["text"][-3:]
        self.assertTrue(ready(single, parsed["editor"], paste, "Tulip"))
        self.assertTrue(ready(single, parsed["writein"], move, "Tulip"))
        self.assertEqual(move.keys, ["down"])
        self.assertFalse(move.commits)
        self.assertFalse(ready(single, parsed["writein"], enter, "Tulip"))
        self.assertTrue(ready(single, parsed["writein-enter"], enter, "Tulip"))
        self.assertFalse(ready(single, parsed["writein-enter"], enter, "Lily"))


class Safety(unittest.TestCase):
    def test_stable_identity_on_every_dialog(self):
        writeins = {("claude", name): input_screen(data) for name, data in inputs("writein")}
        for (agent, name), screen in {**SCREENS, **LAB, **writeins}.items():
            if (agent, name) in LAB_REFUSED:
                continue
            with self.subTest(agent=agent, name=name):
                first = parse(agent, screen)
                self.assertIsNotNone(first)
                # Strip every colour. Keep reverse video only where it
                # supplies the sole evidence of an active tab or action.
                mono = re.sub(r"\x1b\[(?![07]m)[\d;]*m", "", screen.ansi)
                grey = parse(agent, replace(screen, ansi=mono))
                self.assertEqual(first.base, grey.base)
                for raw in ("", screen.text):
                    plain = parse(agent, replace(screen, ansi=raw))
                    if first.state.mode == "artifact" or "  Ask  " in screen.text:
                        self.assertIsNone(plain)
                        self.assertFalse(clear(agent, replace(screen, ansi=raw)))
                        self.assertTrue(looks_open(agent, replace(screen, ansi=raw)))
                    else:
                        self.assertEqual(first.base, plain.base)
                for cols in (45, 200):
                    resized = parse(agent, replace(screen, cols=cols))
                    self.assertEqual(first.base, resized.base)
                    self.assertEqual(first.prompt["fp"], resized.prompt["fp"])
                transcript = "Earlier 👩‍👩‍👧‍👦 · 👨🏾‍💻 · e\u0301 · \u2066note\u2069\u2028text\u2029end"
                noisy = replace(screen, rows=screen.rows + 1, text=transcript + "\n" + screen.text,
                                ansi=transcript + "\n" + screen.ansi)
                self.assertEqual(first, parse(agent, noisy))
                if first.state.mode == "artifact" or not first.state.focus:
                    continue  # test_fingerprint moves the inverse-video action
                target = 2 if first.state.focus == "1" else 1
                if agent == "claude" and first.state.mode in ("choice", "multi"):
                    rows = claude_repaint(screen, target).text.splitlines()
                else:
                    rows = focus(screen.text, target).splitlines()
                # A tab can be revisited. Never infer it from checked marks.
                for i, row in enumerate(screen.text.splitlines()):
                    if row.strip().startswith("Ask  "):
                        rows[i] = screen.ansi.splitlines()[i]
                moved = parse(agent, lab_frame(rows, screen.cols, len(rows)))
                self.assertEqual(moved.state.focus, str(target))
                self.assertEqual(first.base, moved.base)
                self.assertNotEqual(first.prompt["fp"], moved.prompt["fp"])

    def test_identity_content_and_width(self):
        for agent, narrow, wide in [("claude", "palette-60", "palette-120"),
                                    ("claude", "append-45", "append-120"),
                                    ("agy", "lake-60", "lake-160")]:
            self.assertEqual(lab_prompt(agent, narrow).base, lab_prompt(agent, wide).base)
        for narrow, wide in [("claude-long-46", "claude-long"), ("claude-other-60", "claude-other-draft")]:
            self.assertEqual(read("claude", narrow).base, read("claude", wide).base)
        for agent, name, old, new in [
            ("codex", "command", "make test UNIT", "make  test UNIT"),
            ("claude", "command", "Refresh the sample", "Refresh  the   sample"),
            ("agy", "choice", "No network", "No   network"),
        ]:
            original = read(agent, name)
            changed = read(agent, name, (old, new))
            self.assertEqual(original.base, changed.base)
            self.assertNotEqual(original.prompt["fp"], changed.prompt["fp"])
        for agent in ("claude", "agy", "codex"):
            question = read(agent, "text")
            changed = read(agent, "text", (question.prompt["title"], "A different question?"))
            self.assertNotEqual(question.base, changed.base)
        source = LAB["claude", "long-labels"]
        styled = parse("claude", source)
        plain = parse("claude", replace(source, ansi=""))
        self.assertNotEqual(styled.prompt["options"], plain.prompt["options"])
        self.assertEqual(styled.base, plain.base)

    def test_generated_permission_labels(self):
        rng = random.Random(354180)
        covered = set()
        for name, screen in sorted(REAL.items()):
            if name in STARTUP:
                continue  # Folder trust has exactly two fixed choices, never a wider grant.
            agent = name.split("-")[0]
            first = parse(agent, screen)
            if not first or first.prompt["kind"] != "approval":
                continue
            covered.add(name)
            options = first.prompt["options"]
            actions = first.actions
            if name in ("agy-edit", "agy-create"):
                # Exercise a broader permission even on two-button captures.
                self.assertEqual(len(options), 2)
                options = [options[0], dict(id="2", role="accept_more"), dict(options[-1], id="3")]
                actions = {str(i): [Step(text=str(i))] for i in range(1, 4)}
            self.assertGreater(len(options), 2)
            for prefix in ("Yes,", "No,", "2026", "[ ]", "(y) (esc)", "Use", "disabled…", "Password:"):
                for wrapped in (False, True):
                    with self.subTest(name=name, prefix=prefix, wrapped=wrapped):
                        expected = [dict(o) for o in options]
                        stop = next(i for i, option in enumerate(expected) if option["role"] == "reject")
                        for i, option in enumerate(expected[1:], 1):
                            if i == stop:
                                continue
                            words = [rng.choice(["allow", "No", "Yes", "42", "token", "test", "v1.2", "(d)"])
                                     for _ in range(36 if wrapped else 1)]
                            label = " ".join([prefix, str(rng.randrange(10000))] + words)
                            option["label"] = label if i < stop else "No, " + label
                            self.assertEqual(option["role"], "accept_more" if i < stop else "neutral")
                            if prefix == "No," and agent != "codex":
                                option["role"] = "neutral"
                        labels = [o["label"] + (f" ({o['hint']})" if agent == "codex" else "")
                                  for o in expected]
                        changed = permission_menu(screen, labels, int(first.state.focus), flush=agent == "agy")
                        if wrapped:
                            self.assertNotIn(labels[1], changed.text)
                            for label in labels[stop+1:]:
                                self.assertNotIn(label, changed.text)
                        parsed = parse(agent, changed)
                        self.assertIsNotNone(parsed)
                        self.assertEqual(parsed.actions, actions)
                        self.assertEqual(parsed.state, first.state)
                        self.assertEqual(parsed.prompt, dict(first.prompt, options=expected, fp=parsed.prompt["fp"]))
                        self.assertNotEqual(parsed.base, first.base)
                        self.assertNotEqual(parsed.prompt["fp"], first.prompt["fp"])
                        self.assertTrue(looks_open(agent, changed))
        self.assertEqual(covered, {"claude-hook-bash", "claude-bash", "claude-long", "claude-long-46",
                                   "claude-create", "claude-edit", "codex-cmd", "codex-edit",
                                   "agy-command", "agy-command-deny", "agy-create", "agy-edit"})

    def test_numbered_permission_boundaries(self):
        for agent, name in [("claude", "claude-hook-bash"), ("claude", "claude-create"),
                            ("claude", "claude-edit"), ("agy", "command"), ("agy", "edits"),
                            ("agy", "pending"), ("agy", "pending46"), ("agy", "agy-command"),
                            ("agy", "agy-edit"), ("agy", "agy-create")]:
            screen = SCREENS[agent, name]
            options = read(agent, name).prompt["options"]
            for n in range(9):
                with self.subTest(agent=agent, name=name, middle=n):
                    middle = ["No longer ask", "Yes", "Permission 3", "No" if agent == "agy" else "No, ask later",
                              "Permission 3", "Extra", "Allow until exit", "Too many"][:n]
                    labels = [options[0]["label"], *middle, options[-1]["label"]]
                    changed = permission_menu(screen, labels, n+2)
                    parsed = parse(agent, changed)
                    if n + 2 > 9:
                        self.assertIsNone(parsed)
                        continue
                    self.assertIsNotNone(parsed)
                    self.assertEqual(parsed.state.focus, str(n+2))
                    self.assertEqual([o["label"] for o in parsed.prompt["options"]], labels)
                    roles = ["accept_more"] * n
                    if n >= 4:
                        roles[3] = "neutral"  # No / No, ask later
                    self.assertEqual([o["role"] for o in parsed.prompt["options"]],
                                     ["accept"] + roles + ["reject"])
                    self.assertEqual(parsed.actions, {str(i): [Step(text=str(i))] for i in range(1, n+3)})
                    self.assertIsNone(parse(agent, permission_menu(screen, labels, 0)))
                    if n:
                        for number in ("", "   ", "3. ", "9. "):
                            broken = changed.text.replace("2. No longer", number + "No longer", 1)
                            self.assertIsNone(parse(agent, frame(broken, changed.cols)))

        codex = REAL["codex-cmd"]
        for key in ("y", "esc", "n", "x", "ctrl+p", "P", "a b"):
            with self.subTest(key=key):
                self.assertIsNone(read("codex", "codex-cmd", ("(p)", "(" + key + ")")))
        labels = ["Yes, proceed (y)", "No, something new (p)", "Yes, with (p) in text (a)",
                  "Different decline (d)", "No, and tell Codex what to do differently (esc)"]
        parsed = parse("codex", permission_menu(codex, labels))
        self.assertEqual([opt["role"] for opt in parsed.prompt["options"]],
                         ["accept", "accept_more", "accept_more", "neutral", "reject"])
        self.assertEqual([opt["hint"] for opt in parsed.prompt["options"]], ["y", "p", "a", "d", "esc"])
        self.assertEqual(parsed.actions["3"], [Step(text="a")])
        self.assertEqual(parsed.actions["4"], [Step(text="d")])
        for i, bad in [(0, "Yes, always (y)"), (-1, "No, continue (esc)"), (1, "Other (a)")]:
            invalid = labels.copy()
            invalid[i] = bad
            self.assertIsNone(parse("codex", permission_menu(codex, invalid)))

    def test_denials_after_plain_no(self):
        for agent, name in [("claude", "claude-hook-bash"), ("claude", "claude-edit"),
                            ("claude", "claude-create"), ("agy", "agy-command-deny"),
                            ("agy", "agy-edit"), ("agy", "agy-create")]:
            screen = REAL[name]
            original = parse(agent, screen).prompt["options"]
            yes = original[0]["label"]
            no = next(o["label"] for o in original if o["role"] == "reject")
            # Move the one-request refusal through every legal ordinal,
            # keeping nine decisions and focus on the final row.
            for position in range(2, 10):
                with self.subTest(agent=agent, name=name, position=position):
                    grants = [f"Yes, remember rule {i}" for i in range(2, position)]
                    denials = [f"No, remember rule {i}" for i in range(position + 1, 10)]
                    labels = [yes] + grants + [no] + denials
                    changed = permission_menu(screen, labels, 9, flush=agent == "agy")
                    parsed = parse(agent, changed)
                    self.assertIsNotNone(parsed)
                    roles = ["accept"] + ["accept_more"] * len(grants) + ["reject"] + ["neutral"] * len(denials)
                    self.assertEqual(parsed.prompt["options"], [
                        dict(id=str(i), label=label, role=role)
                        for i, (label, role) in enumerate(zip(labels, roles), 1)])
                    self.assertEqual(parsed.state.focus, "9")
                    self.assertEqual(parsed.actions, {str(i): [Step(text=str(i))] for i in range(1, 10)})
                    too_many = permission_menu(screen, labels + ["No, extra"], 9, flush=agent == "agy")
                    self.assertIsNone(parse(agent, too_many))

            for labels in ([yes, "No, always deny"], [yes, no, no], [yes, no, "Yes"],
                           [yes, no, "Never ask again"], [yes, no, "No, forever", "Allow"],
                           [yes, no, "Notebook access"], [yes, no, "no, remember"]):
                with self.subTest(agent=agent, name=name, labels=labels):
                    invalid = permission_menu(screen, labels, flush=agent == "agy")
                    self.assertIsNone(parse(agent, invalid))
                    self.assertTrue(looks_open(agent, invalid))
        for old, new in [("No, and always deny", "Yes, and always deny"),
                         ("  5. No, and always deny", "  5. No, decline\n  5. No, and always deny"),
                         ("  6. No, and", "  7. No, and")]:
            self.assertIsNone(read("agy", "agy-command-deny", (old, new)))
        original = read("agy", "agy-command-deny")
        changed = read("agy", "agy-command-deny", ("No, and always deny", "No, and only deny"))
        self.assertEqual(original.actions, changed.actions)
        self.assertNotEqual(original.prompt["fp"], changed.prompt["fp"])

    def test_permission_variants(self):
        # Installed label strings, placed in otherwise verified layouts.
        for agent, name, rows in [
            ("claude", "claude-hook-bash",
             ["Yes", "Yes, and remember this directory", "Yes, and don't ask again for this tool in this project",
              "No", "No, and don't ask again"]),
            ("agy", "agy-edit",
             ["Yes, accept this change", "Yes, and use Auto mode until you exit (auto-approve edits and safe commands)",
              "Yes, and always allow access to '/tmp/demo' in this conversation", "No, reject this change",
              "No, and always deny access to '/tmp/demo' (Persist to settings.json)"]),
        ]:
            parsed = parse(agent, permission_menu(REAL[name], rows))
            self.assertEqual([o["role"] for o in parsed.prompt["options"]],
                             ["accept", "accept_more", "accept_more", "reject", "neutral"])
            for denial in ("No, always deny this", "Deny from now on"):
                changed = parse(agent, permission_menu(REAL[name], [rows[0], denial, rows[-2]]))
                self.assertEqual([o["role"] for o in changed.prompt["options"]], ["accept", "neutral", "reject"])
                self.assertEqual(changed.actions["3"], [Step(text="3")])
        for labels in (["Yes", "No, and tell Claude what to do differently"],
                       ["Yes", "No", "Permission 3", "No"]):
            self.assertIsNone(parse("claude", permission_menu(REAL["claude-hook-bash"], labels)))
        for labels in (["Yes, run command", "No, cancel", "No, decline"],
                       ["Yes, allow tool call", "No, deny tool call"]):
            self.assertIsNone(parse("agy", permission_menu(REAL["agy-command"], labels)))

        # The standalone permission overlay grants at least a whole turn.
        # It cannot be substituted for a one-command confirmation.
        permissions = frame("  Would you like to grant these permissions?\n\n"
                            "  Permission rule: network\n\n"
                            "› 1. Yes, grant these permissions for this turn (y)\n"
                            "  2. Yes, grant for this turn with strict auto review (r)\n"
                            "  3. Yes, grant these permissions for this session (a)\n"
                            "  4. No, continue without permissions (d)\n\n"
                            "  Press enter to confirm or esc to cancel")
        self.assertIsNone(parse("codex", permissions))
        self.assertTrue(looks_open("codex", permissions))

    def test_codex_denial_keys(self):
        block = "No, and block this host in the future (d)"
        for name in ("codex-cmd", "codex-edit", "network"):
            screen = SCREENS["codex", name]
            first = read("codex", name)
            labels = [f"{o['label']} ({o['hint']})" for o in first.prompt["options"]]
            with self.subTest(name=name):
                final = len(labels) + 1
                denial = block if name == "network" else "No, deny this rule in future (d)"
                parsed = parse("codex", permission_menu(screen, labels + [denial]))
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed.prompt["options"], first.prompt["options"] + [
                    dict(id=str(final), label=denial[:-4], role="neutral", hint="d")])
                self.assertEqual(parsed.actions, {**first.actions, str(final): [Step(text="d")]})
                for extra in ("Yes, proceed (d)", "No, always deny (x)", "No, always deny",
                              "No, block (a)", "No, block (p)", "No, block (n)", labels[-1]):
                    self.assertIsNone(parse("codex", permission_menu(screen, labels + [extra])))
                self.assertIsNone(parse("codex", permission_menu(screen, labels[:-1] + [denial])))
                self.assertIsNone(parse("codex", permission_menu(screen, labels + [denial, denial])))

        # The Exec overlay takes its row order from available_decisions.
        # A host block is still a persistent denial when shown before Esc.
        screen = SCREENS["codex", "network"]
        net = ["Yes, just this once (y)", block, "No, and tell Codex what to do differently (esc)"]
        before = parse("codex", permission_menu(screen, net))
        self.assertEqual(before.actions["2"], [Step(text="d")])
        self.assertEqual(before.prompt["options"][1]["role"], "neutral")
        for denial in (block.replace("block", "ban"), block.replace("in the future", "permanently")):
            changed = parse("codex", permission_menu(screen, [net[0], denial, net[2]]))
            self.assertEqual([o["role"] for o in changed.prompt["options"]], ["accept", "neutral", "reject"])
            self.assertEqual(changed.actions["3"], [Step(keys=["esc"])])
        for old, new in [("updates.example.org", "updates.example.org\n  other"),
                         ("Yes, just this once", "Yes, proceed"), ("Reason:", "$")]:
            self.assertIsNone(read("codex", "network", (old, new)))
        self.assertIsNone(parse("codex", permission_menu(screen, [net[0], block.replace("(d)", "(p)"), net[2]])))
        self.assertNotEqual(read("codex", "network").base,
                            read("codex", "network", ("updates.example.org", "updates.example.net")).base)

    def test_agy_panels(self):
        # The anonymized ready frame includes a damaged style sequence.
        # Also test the visible composer independently of ANSI validation.
        plain = frame(REAL["agy-ready"].text, REAL["agy-ready"].cols)
        self.assertIsNone(parse("agy", plain))
        self.assertFalse(looks_open("agy", plain))
        for name in ("agy-command", "agy-command-deny", "agy-edit", "agy-create", "agy-question"):
            screen = REAL[name]
            first = parse("agy", screen)
            rows = screen.text.splitlines()
            heading = max(i for i, row in enumerate(rows)
                          if row in ("Command", "Pending edit", "Create file", "Question"))
            with self.subTest(name=name):
                # Even an incomplete repaint must block composer input. The
                # status alone must never substitute for the controls footer.
                for end in range(heading + 2, len(rows) - 1):
                    partial = frame("\n".join(rows[:end]), screen.cols)
                    self.assertTrue(looks_open("agy", partial), end)
                    self.assertIsNone(parse("agy", partial), end)
                    self.assertEqual(live_lines("agy", partial), [])
                for index in (heading, heading+1, len(rows)-2):
                    partial = frame("\n".join(rows[:index] + rows[index+1:]), screen.cols)
                    self.assertIsNone(parse("agy", partial))
                    self.assertTrue(looks_open("agy", partial))
                for status in ("esc to cancel", "esc to cancel     Gemini Neon · high",
                               "esc to cancel  auto · Gemini Neon · high · ⚑ 2 needs you · alt+[ agents"):
                    updated = frame("\n".join(rows[:-1] + [status]), screen.cols)
                    self.assertEqual(parse("agy", updated), first)
                    self.assertTrue(looks_open("agy", updated))
                if name != "agy-question":
                    for oid, action in first.actions.items():
                        self.assertEqual(action, [Step(text=oid)])
                        # An approval is a single committing digit. It cannot
                        # be reused as a later step of an unrelated answer.
                        self.assertFalse(ready(first, first, action[0], None))

        for name, old, new in [
            ("agy-command", "Requesting permission for:", "Permission:"),
            ("agy-command", "   mkdir -p", "mkdir -p"),
            ("agy-command", "settings.json)", "  unnumbered permission"),
            ("agy-command", "Yes, run command", "Yes, always run command"),
            ("agy-edit", "shift+tab to auto-approve file edits", "shift+tab"),
            ("agy-edit", "+1 -1", "+1 -2"),
            ("agy-edit", "  2  -", "  2  +"),
            ("agy-create", "  +2", "  +3"),
            ("agy-create", "No, deny creation", "Maybe later"),
            ("agy-question", "? Which output format", "? Which input format"),
            ("agy-question", "Question 1/1:", "Question 2/1:"),
            ("agy-question", "Write-in...", "Write answer"),
            ("agy-question", "CSV — ", "CSV - "),
            ("agy-question", "enter Select", "enter Edit"),
        ]:
            with self.subTest(name=name, old=old):
                self.assertIsNone(read("agy", name, (old, new)))
                self.assertTrue(looks_open("agy", frame(REAL[name].text.replace(old, new))))
        ambiguous = read("agy", "agy-edit", ("  3         return", "  5         return"))
        self.assertNotIn("diff", ambiguous.prompt)
        self.assertIn("  5         return", ambiguous.prompt["detail"])
        compact = permission_menu(REAL["agy-command"], ["Yes, run command", "No, cancel"])
        clipped = "$ older command\n" + compact.text.replace(" · ctrl+g edit/expand command", "")
        self.assertIsNone(parse("agy", frame(clipped)))
        self.assertTrue(looks_open("agy", frame(clipped)))

    def test_agy_question_checks_each_key(self):
        screen = REAL["agy-question"]
        questions = {i: parse("agy", frame(focus(screen.text, i))) for i in range(1, 5)}
        self.assertIsNone(questions[4])  # focus changed before the binding was repainted
        questions[4] = parse("agy", frame(focus(screen.text, 4).replace("enter Select", "enter Write-in")))
        for initial, first in questions.items():
            self.assertEqual(first.state.focus, str(initial))
            self.assertTrue(first.prompt["freeText"])
            self.assertEqual(set(first.actions), {"1", "2", "3", "text"})
            for target in range(1, 4):
                with self.subTest(initial=initial, target=target):
                    steps = first.actions[str(target)]
                    direction = 1 if target > initial else -1
                    self.assertEqual(len(steps), abs(target - initial) + 1)
                    for index, step in enumerate(steps):
                        position = initial + index * direction
                        expected = "enter" if position == target else "down" if direction > 0 else "up"
                        self.assertEqual(step.keys, [expected])
                        self.assertEqual(step.commits, position == target)
                        self.assertEqual(step.recheck, index > 0)
                        if index:
                            for row, now in questions.items():
                                self.assertEqual(ready(first, now, step, None), row == position)
                            for other in ("agy-edit", "agy-create", "agy-command", "agy-ready", "agy-start"):
                                self.assertFalse(ready(first, parse("agy", REAL[other]), step, None))
                            replaced = focus(screen.text, position).replace("CSV — ", "TSV — ")
                            self.assertFalse(ready(first, parse("agy", frame(replaced)), step, None))

    def test_plan_grants_and_feedback_binding(self):
        screen = REAL["claude-plan2"]
        manual = MANUAL[0]
        for options in ([manual], [manual, "Yes, and remember this choice"],
                        ["Yes, allow everything for the next several hours automatically", manual,
                         "Yes, manually approve edits and all future operations"]):
            with self.subTest(options=options):
                editor = len(options) + 1
                updated = permission_menu(screen, [*options, "Tell Claude what to change"])
                parsed = parse("claude", updated)
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed.prompt["options"], [
                    dict(id=str(i), label=s, role="accept" if s == manual else "accept_more")
                    for i, s in enumerate(options, 1)])
                for i in range(1, editor):
                    self.assertEqual(parsed.actions[str(i)], [Step(text=str(i))])
                move, paste_step, enter = parsed.actions["text"]
                self.assertEqual(move, Step(text=str(editor), commits=False))
                self.assertEqual(paste_step.text, "$text")
                self.assertTrue(paste_step.recheck and enter.recheck)
                focused = parse("claude", claude_repaint(updated, editor))
                typed = parse("claude", claude_repaint(updated, editor, "keep the old name"))
                self.assertTrue(ready(parsed, focused, paste_step, "keep the old name"))
                self.assertTrue(ready(parsed, typed, enter, "keep the old name"))
                self.assertFalse(ready(parsed, focused, enter, "keep the old name"))
        for bad in (["Yes, new mode"], [manual, manual], ["No, do something else", manual]):
            self.assertIsNone(parse("claude", permission_menu(screen, [*bad, "Tell Claude what to change"])))

    def test_permission_frames(self):
        # Removing the heading must not promote the summary or its first
        # wrapped line to a new permission type, even without ANSI styling.
        for (agent, name), screen in SCREENS.items():
            if agent != "claude" or read(agent, name).prompt["kind"] != "approval":
                continue
            rows = screen.text.splitlines()
            top = next(i for i, row in enumerate(rows) if row.startswith("──────"))
            with self.subTest(name=name):
                clipped = "\n".join(rows[:top+1] + rows[top+2:])
                self.assertIsNone(parse(agent, frame(clipped, screen.cols)))
                self.assertTrue(looks_open(agent, frame(clipped, screen.cols)))

        for heading in ("Tool use", "Network request", "MCP tool permission", "Notebook operation"):
            with self.subTest(heading=heading):
                source = SCREENS["claude", "command"].text
                source = source.replace("Bash command", heading)
                source = source.replace(" │ make index", " /tmp/example\n   token = disabled…")
                parsed = parse("claude", frame(source))
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed.prompt["title"], heading)
                self.assertEqual(parsed.prompt["note"], "Refresh the sample index")
                self.assertEqual(parsed.prompt["detail"], "/tmp/example\n  token = disabled…")
                self.assertEqual(parsed.actions, read("claude", "command").actions)
                compact = source.replace(" Refresh the sample index\n\n", "")
                self.assertEqual(parse("claude", frame(compact)).prompt["title"], heading)
                for wording in ("use this tool?", "use another tool?", "pay now?", "sign in?", "delete data?"):
                    changed = frame(source.replace("proceed?", wording))
                    self.assertIsNone(parse("claude", changed))
                    self.assertTrue(looks_open("claude", changed))
                for old, new in [(heading, ""), (heading, "Trust this folder?"), (heading, "Log in"),
                                 (heading, "Update available"), (heading, "Enter your password"),
                                 ("proceed?", "trust this folder?"), ("proceed?", "enter your password?"),
                                 ("proceed?", "trust the files here?"), ("proceed?", "update Claude Code?"),
                                 ("Do you want to", "Want to"), ("proceed?", "use this tool."),
                                 ("proceed?", "use this\n tool?"), ("❯ 1.", "  1."), ("   2.", " ❯ 2."),
                                 ("1. Yes", "1. Yes, automatically"), ("4. No", "4. No, proceed"),
                                 ("tab to amend · ", ""), ("esc to cancel", "esc to close")]:
                    self.assertIsNone(parse("claude", frame(source.replace(old, new))), (old, new))
                rows = source.splitlines()
                for i, row in enumerate(rows):
                    if row.startswith(("─", "╌")) or "Do you want" in row or "esc to cancel" in row:
                        self.assertIsNone(parse("claude", frame("\n".join(rows[:i] + rows[i+1:]))))

        # The pane width may be stale. The rule is 46 cells and the right
        # margin is one cell, leaving 44 cells after the single leading space.
        for body, expected in [
            ("   keep these spaces\n  and this indent", "  keep these spaces\n and this indent"),
            (" " + "a" * 44 + "\n b", "a" * 44 + "b"),
            (" " + "a" * 41 + "\n  word", "a" * 41 + " word"),
            (" " + "a" * 40 + "\n next", "a" * 40 + "\nnext"),
        ]:
            parsed = read("claude", "command46", (" │ python scripts/publish_report.py --format\n │  markdown --check",
                                                   body))
            self.assertEqual(parsed.prompt["note"], "Check a report")
            self.assertEqual(parsed.prompt["detail"], expected)
        self.assertIsNone(read("claude", "command46", (" │  markdown", "  markdown")))
        self.assertIsNone(read("claude", "command46", (" │ python", " python")))
        self.assertIsNone(read("claude", "command", (" │ make index", "make index")))

    def test_captured_repaints(self):
        def lab(name):
            return parse("claude", REAL["claude-" + name])

        for start, editor, pasted, value in [
            ("q1", "other", "other-draft", "3.11 please"),
            ("q1", "other", "other-60", "3.11 please"),
            ("plan2", "plan-feedback", "plan-feedback-draft", "keep the old name as an alias"),
        ]:
            first, focused, typed = map(lab, (start, editor, pasted))
            *moves, paste_step, enter = first.actions["text"]
            self.assertTrue(moves and all(not m.commits for m in moves))
            self.assertTrue(ready(first, focused, paste_step, value))
            self.assertTrue(ready(first, typed, enter, value))
            self.assertFalse(ready(first, typed, paste_step, value))
            self.assertFalse(ready(first, focused, enter, value))
            self.assertFalse(ready(first, typed, enter, value + "!"))
            self.assertFalse(ready(first, lab("review"), enter, value))

        initial, checked = lab("multi"), lab("multi-checked")
        self.assertEqual(initial.actions["1"], [Step(text="1")])
        self.assertEqual(initial.base, checked.base)
        self.assertNotEqual(initial.prompt["fp"], checked.prompt["fp"])
        self.assertEqual(checked.state.checked, ("1",))
        self.assertFalse(ready(initial, checked, initial.actions["text"][1], "format check"))

        single, focused, typed, submit = map(lab, ("m0", "multi-other-focus",
                                                   "multi-other-draft", "multi-next-focus"))
        self.assertEqual({p.base for p in [single, focused, typed, submit]}, {single.base})
        self.assertEqual(len({p.prompt["fp"] for p in [single, focused, typed, submit]}), 4)
        # Replay the check performed before moving to Other in this capture.
        one = read("claude", "claude-m0", ("[ ] Lint", "[✔] Lint"))
        self.assertTrue(ready(one, focused, one.actions["text"][-3], "format check"))
        self.assertTrue(ready(one, typed, one.actions["text"][-2], "format check"))
        self.assertFalse(ready(one, submit, one.actions["text"][-2], "format check"))
        self.assertTrue(ready(one, submit, one.actions["text"][-1], "format check"))
        self.assertFalse(ready(one, typed, one.actions["text"][-1], "format check"))
        self.assertEqual(typed.actions["continue"][0], Step(["down"], commits=False))
        self.assertTrue(ready(typed, submit, typed.actions["continue"][1], None))
        self.assertFalse(ready(one, submit, one.actions["continue"][1], None))
        self.assertIsNone(lab("multi-after-next"))

    def test_closed_dialog_guard(self):
        # Include trust dialogs as well as all actionable captures.
        dialogs = set(REAL) - FREE_SCREENS
        self.assertEqual(len(dialogs), 32)
        for name in sorted(dialogs):
            agent = name.split("-")[0]
            screen = REAL[name]
            marker = {"agy": ">", "claude": "❯", "codex": "›"}[agent]
            rail = "─" * (screen.cols - 1)
            result = "▸ Ran make check (exit 0)" if agent == "codex" else "  ⎿  User declined the tool call"
            composer = f"{rail}\n{marker} New message\n{rail}"
            with self.subTest(name=name):
                self.assertTrue(looks_open(agent, screen))
                for suffix in (result, result + "\n" + rail, result + "\n" + composer,
                               result + "\n" + composer + "\n? for shortcuts"):
                    closed = frame(screen.text + "\n" + suffix, screen.cols)
                    self.assertIsNone(parse(agent, closed))
                    self.assertFalse(looks_open(agent, closed))
                # A new prompt below the old result must still hold input.
                for control in (marker + " 1. New decision", "esc to cancel", "Password:"):
                    reopened = frame(closed.text + "\n" + control, screen.cols)
                    self.assertTrue(looks_open(agent, reopened))

        for heading in ("Command", "Pending edit", "Create file", "Question"):
            panel = heading + "\n────────────"
            with self.subTest(heading=heading):
                self.assertTrue(looks_open("agy", frame(panel)))
                for stale in (heading, heading + "\n\n────────────", heading + "\n  ⎿  Done",
                              panel + "\n  ⎿  Done", panel + "\n> Draft", panel + "\n? for shortcuts"):
                    self.assertFalse(looks_open("agy", frame(stale)), stale)
        for agent, heading in [("claude", "Bash command"), ("claude", "Edit file"),
                               ("claude", "Create file"), ("codex", CMD), ("codex", EDITS),
                               ("codex", "Question 1/1"), ("claude", "Ask · Format")]:
            self.assertFalse(looks_open(agent, frame(heading + "\n  ⎿  Tool finished\n› Draft")))
            self.assertFalse(looks_open(agent, frame(heading + "\n  ⎿  Tool finished")))

    def test_feedback_surveys(self):
        for agent, survey, composer in [
            ("agy", "How's the CLI experience so far? Help us improve:\n [1] Good  [2] Fine  [3] Bad  [0] Skip",
             "> hello there"),
            ("claude", "How is Claude doing this session?\n 1: Bad  2: Fine  3: Good  0: Dismiss", "❯"),
        ]:
            with self.subTest(agent=agent):
                previous = REAL["agy-edit" if agent == "agy" else "claude-bash"].text
                for suffix in ("", "\n? for shortcuts", "\n──────────\n" + composer + "\n──────────"):
                    for prefix in ("", previous + "\n"):
                        screen = frame(prefix + survey + suffix)
                        self.assertIsNone(parse(agent, screen))
                        self.assertFalse(looks_open(agent, screen))
                self.assertTrue(looks_open(agent, frame(previous + "\n" + survey.splitlines()[0])))
                self.assertTrue(looks_open(agent, frame(survey + "\n❯ 1. Decide\nesc to cancel")))
        status = "esc to cancel     Gemini Neon · high · ⚑ 1 needs you · alt+[ agents"
        self.assertTrue(looks_open("agy", frame(status)))
        self.assertTrue(looks_open("agy", frame(REAL["agy-after-reject"].text + "\n" + status)))
        for agent, name, closed in [("agy", "agy-edit", "agy-after-reject"),
                                    ("claude", "claude-bash", "claude-edit2"),
                                    ("codex", "codex-cmd", "codex-ready")]:
            shortcuts = next(s for s in reversed(REAL[closed].text.splitlines()) if "? for shortcuts" in s)
            self.assertFalse(looks_open(agent, frame(REAL[name].text + "\n" + shortcuts)))

    def test_dialog_guard(self):
        tip = "↑↓ choose · enter select · esc dismiss · type to continue"
        self.assertFalse(looks_open("codex", frame(tip)))
        for dialog in ("enter select · esc back", "› 1. Open", "Search history", "Password:"):
            self.assertTrue(looks_open("codex", frame(tip + "\n" + dialog)))
        for agent in ("claude", "agy", "codex"):
            for s in ["❯ 1. unrecognized", "› 2. command", "↑/↓ Navigate · tab Amend",
                      "Trust this folder?", "Select a mode\nenter select · esc back",
                      "Keyboard shortcuts", "Search history", "Log in to continue", "Password:"]:
                self.assertTrue(looks_open(agent, frame(s)), s)
            for s in ["⠋ Working… (12s · 900 tokens)", "Running tests\nesc to interrupt",
                      "1. Read the spec\n2. Test the result\n3. Ship", "❯", "› Ask a question",
                      "───────\n❯ Open docs\n───────\n? for shortcuts"]:
                self.assertFalse(looks_open(agent, frame(s)), s)
        for (agent, name), screen in SCREENS.items():
            with self.subTest(agent=agent, name=name):
                rows = screen.text.rstrip().splitlines()
                self.assertTrue(looks_open(agent, frame("\n".join(rows[:-1]), screen.cols)))
                self.assertFalse(looks_open(agent, frame(screen.text + "\n───────\n› New message\n───────",
                                                         screen.cols)))
        for name, old, new in [
            ("claude-bash", "│ curl", "│ wget"),
            ("claude-edit", "return a + b", "return a + c"),
            ("claude-create", "previously returned", "formerly returned"),
            ("claude-plan2", "ng-parasol.md", "ng-parasol2.md"),
            ("codex-cmd", "Environment: local", "Environment: local2"),
            ("codex-edit", "Destination: /Users/dem/", "Destination: /Users/dev/"),
            ("agy-command", "   mkdir -p agy_b", "   mkdir -p agy_c"),
            ("agy-command", "settings.json)", "settings.yaml)"),
            ("agy-edit", "Return a plus b.", "Return a plus c."),
            ("agy-create", "/proj/agy_todo.md", "/proj/agy_done.md"),
            ("agy-question", "ideal for spreadsheets", "ideal for worksheets"),
        ]:
            agent = name.split("-")[0]
            first = read(agent, name)
            changed = read(agent, name, (old, new))
            self.assertNotEqual(first.base, changed.base)
            self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
        self.assertEqual(read("claude", "claude-create"),
                         read("claude", "claude-create", ("short bullet", "shorter bullet")))

    def test_repaint(self):
        count = 0
        for (agent, name), screen in SCREENS.items():
            first = parse(agent, screen)
            if (agent, name) == ("codex", "plan"):
                first = prompts.codex_plan(first, ("spring", "Pick pears"), lambda: True)
            for option, plan in first.actions.items():
                if len(plan) == 1:
                    continue
                count += 1
                with self.subTest(agent=agent, name=name, action=option):
                    value = "report.csv" if option == "text" else None
                    for previous, step in zip(plan, plan[1:]):
                        self.assertTrue(step.recheck)
                        self.assertIsNotNone(step.before)
                        if agent == "claude":
                            now_screen = claude_repaint(screen, int(step.before.focus),
                                                        value if step.before.draft == "$text" else None)
                        elif name == "agy-question" and step.before.focus == "4":
                            body = focus(screen.text, 4)
                            if step.before.mode == "write-in":
                                field = "  " + value if step.before.draft else ""
                                body = body.replace("  ↑/↓ Navigate · enter Select · esc Skip",
                                                    f"  Your answer:\n{field}\n\n  enter Submit · esc Back")
                            else:
                                body = body.replace("enter Select", "enter Write-in")
                            now_screen = frame(body, screen.cols)
                        elif previous.keys == ["tab"]:
                            now_screen = notes(screen, "Add notes")
                        elif previous.text == "$text":
                            if name.startswith("choice"):
                                now_screen = notes(screen, value)
                            else:
                                placeholder = {"agy": "Type your answer", "claude": "Type something else",
                                               "codex": "Type your answer (optional)"}[agent]
                                now_screen = frame(screen.text.replace(placeholder, value), screen.cols)
                        else:
                            target = step.before.focus
                            now_screen = frame(focus(screen.text, target), screen.cols)
                        now = parse(agent, now_screen)
                        self.assertIsNotNone(now)
                        self.assertEqual(first.base, now.base)
                        self.assertNotEqual(first.prompt["fp"], now.prompt["fp"])
                        self.assertTrue(ready(first, now, step, value))
                        self.assertFalse(ready(first, None, step, value))
                        self.assertFalse(ready(first, first, step, value))
                        self.assertFalse(ready(first, now, replace(step, before=None, commits=True), value))
                        for state in [replace(now.state, focus="9"), replace(now.state, checked=("8",)),
                                      replace(now.state, mode="unknown"), replace(now.state, draft="incorrect")]:
                            self.assertFalse(ready(first, replace(now, state=state), step, value))
                        for other in (read("codex", "command", ("cart", "card")),
                                      read("agy", "edits", ("main.py", "menu.py"))):
                            self.assertFalse(ready(first, replace(other, state=now.state), step, value))
                        if now.state.focus:
                            wrong = focus(now_screen.text, 2 if now.state.focus == "1" else 1)
                            self.assertFalse(ready(first, parse(agent, frame(wrong, screen.cols)), step, value))
                            swapped = swap_rows(now_screen.text)
                            self.assertFalse(ready(first, parse(agent, frame(swapped, screen.cols)), step, value))
                        if step.before.draft == "$text":
                            self.assertNotIn("text", now.actions)
                            self.assertFalse(ready(first, now, step, value + " "))
                            self.assertFalse(ready(first, now, step, None))
                            for changed in ("report.tsv", "report", "rep\nort.csv", "rep…", "[Pasted 42 chars]"):
                                wrong = parse(agent, frame(now_screen.text.replace(value, changed), screen.cols))
                                self.assertFalse(ready(first, wrong, step, value))
        self.assertEqual(count, 65)

    def test_notes_and_order(self):
        original = read("codex", "choice")
        screen = SCREENS["codex", "choice"]
        editor = parse("codex", notes(screen, "Add notes"))
        self.assertEqual(editor.state, State("1", mode="notes"))
        self.assertEqual(editor.prompt["options"], [])
        self.assertEqual(editor.actions, {"text": paste(editor.state)})
        reordered = parse("codex", frame(swap_rows(screen.text)))
        self.assertNotEqual(reordered.base, original.base)
        self.assertNotEqual(reordered.prompt["fp"], original.prompt["fp"])
        self.assertEqual(reordered.state, original.state)
        changed = parse("codex", frame(swap_rows(notes(screen, "Add notes").text)))
        self.assertFalse(ready(original, changed, original.actions["text"][1], "reply"))

    def test_fingerprint(self):
        for (agent, name), screen in SCREENS.items():
            with self.subTest(agent=agent, name=name):
                first = parse(agent, screen)
                for status in ("⠸ Thinking… 7s · 102 tokens", "✻ Running… 6m 41s · 4k tokens"):
                    noisy = frame(status + "\n" + screen.text, screen.cols)
                    self.assertEqual(first, parse(agent, noisy))
                if first.state.mode == "artifact":
                    self.assertIsNone(parse(agent, replace(screen, ansi="")))
                    moved = parse(agent, frame(screen.text, screen.cols, "approve"))
                    self.assertEqual(moved.state.focus, "approve")
                    self.assertEqual(first.base, moved.base)
                    self.assertNotEqual(first.prompt["fp"], moved.prompt["fp"])
                    continue
                if "  Ask  " in screen.text:
                    self.assertIsNone(parse(agent, replace(screen, ansi="")))
                else:
                    self.assertEqual(first, parse(agent, replace(screen, ansi="")))
                if first.state.focus:
                    target = 1 if first.state.focus == "2" else 2
                    if agent == "claude" and first.state.mode in ("choice", "multi", "plan"):
                        moved = parse(agent, claude_repaint(screen, target))
                    else:
                        moved = parse(agent, frame(focus(screen.text, target), screen.cols))
                    self.assertIsNotNone(moved)
                    self.assertNotEqual(first.prompt["fp"], moved.prompt["fp"])
                    self.assertEqual(first.base, moved.base)
        for agent, name, old, new in [
            ("codex", "command", "cart", "card"),
            ("claude", "command", "make index", "make annex"), ("agy", "edits", "main.py", "data.py"),
            ("codex", "edits", "guide.md", "index.md"), ("agy", "edits", "print(4)", "print(3)"),
            ("codex", "command", "make test UNIT", "make test -j 4 UNIT"),
            ("codex", "choice", "1/2", "2/3"), ("codex", "plan46", "smoke", "unit"),
            ("codex", "choice", "Draw on demand", "Draw as needed"),
        ]:
            with self.subTest(agent=agent, name=name, old=old):
                first, changed = read(agent, name), read(agent, name, (old, new))
                self.assertIsNotNone(changed)
                self.assertNotEqual(first.base, changed.base)
                self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
        for agent, name, old, new in [
            ("codex", "plan", "71% used", "85% used")
        ]:
            self.assertEqual(read(agent, name), read(agent, name, (old, new)))
        for agent, name, old, new in [
            ("agy", "multi", "[x]", "[ ]"), ("claude", "multi", "[ ] Unit", "[✔] Unit"),
            ("codex", "text", "(optional)", "April"), ("claude", "text", "Type something else", "May"),
        ]:
            first, changed = read(agent, name), read(agent, name, (old, new))
            self.assertNotEqual(first.prompt["fp"], changed.prompt["fp"])
            self.assertEqual(first.base, changed.base)

    def test_normal_and_unsafe(self):
        for agent in ("claude", "codex", "agy"):
            screen = SCREENS[agent, "command"]
            for index, invalid in enumerate([
                frame("• Some options\n  1. Yes\n  2. No\nWhich would you prefer?"),
                frame("Previous dialog\n" + screen.text + "\n───────\n› Prompt here\n───────"),
                frame("Do you trust the contents of this folder?\n❯ 1. Yes\n  2. No\nEnter to select · Esc to cancel"),
                frame("Update available\n› 1. Update now\n  2. Skip\nPress enter to confirm or esc to cancel"),
                frame("Password: "), frame("Enter your secret API key:"),
                frame("Keyboard shortcuts\n" + screen.text), frame("/help\n" + screen.text),
                frame(screen.text + "\nSearch history"), frame(screen.text + "\n(reverse-i-search)"),
                frame("\n".join(screen.text.splitlines()[:-2])), replace(screen, rows=2),
                replace(screen, scrolled=True), replace(screen, ansi=screen.ansi.replace("1.", "2.")),
                replace(screen, ansi="\x1b[8m" + screen.ansi), replace(screen, ansi=screen.ansi + "\x1b[A"),
                *(replace(screen, ansi="\x1b[" + code + "m" + re.sub(r"\x1b\[[0-9;:]*m", "", screen.ansi))
                  for code in ("2;8", "31;8", "38;5;8;8", "0;8", "8;2")),
            ]):
                with self.subTest(agent=agent, excerpt=invalid.text[:16]):
                    self.assertEqual(looks_open(agent, invalid), index >= 2)
                    self.assertIsNone(parse(agent, invalid))
            for question in ("Password?", "API key?", "Enter your access token", "Enter your secret",
                             "Do you trust this folder?", "Update now?", "Enter OTP", "请输入密码", "Enter PIN"):
                base = SCREENS[agent, "text"]
                subject = {"codex": "Which folder contains the report?", "claude": "What short label should we use?",
                           "agy": "What is the name of the local test folder?"}[agent]
                bad = frame(base.text.replace(subject, question), base.cols)
                self.assertIsNone(parse(agent, bad))
                self.assertTrue(looks_open(agent, bad))
                self.assertEqual([], live_lines(agent, bad))
            self.assertIsNone(parse("shell", screen))
            self.assertFalse(looks_open("shell", screen))
            self.assertEqual([], live_lines("shell", screen))
        for agent, name, old, new in [
            ("codex", "command", "(y)", "(a)"), ("codex", "command", "(p)", "(d)"),
            ("codex", "command", "(y)", "(ctrl+y)"), ("codex", "command", " (y)", ""),
            ("codex", "plan", "clear context and implement", "clear context…"),
            ("codex", "plan", "implement this plan", "implement this plan (disabled)"),
            ("codex", "choice", "add notes", "edit history"),
            ("codex", "choice", "(2 unanswered)", "(3 unanswered)"),
            ("codex", "text", "2/2", "3/2"), ("codex", "text", "enter to submit", "tab to submit"),
            ("claude", "command", "1. Yes", "1. Yes, always allow"),
            ("claude", "plan", "manually approve", "always approve"),
            ("agy", "edits", "accept this change", "always allow"), ("agy", "edits", "-print(4)", ""),
            ("agy", "command", "No, decline", "Yes, allow forever"),
            ("agy", "command", "tests.test_calendar", "\u202etests.test_calendar"),
            ("agy", "choice", "Esc Skip", "Esc Help"), ("agy", "multi", "Space Toggle · ", ""),
            ("agy", "plan", "(1 left)", "(2 left)"),
            ("agy", "plan", "tests pass.", "tests pass.\n    │ ... 29 more lines"),
            ("agy", "plan", "y/n Approve/reject", "y/n Reject/approve"),
            ("agy", "pending", "+1 -1", "+2 -1"),
        ]:
            with self.subTest(agent=agent, name=name, value=new):
                self.assertIsNone(read(agent, name, (old, new)))

    def test_limits_and_paths(self):
        ambiguous = read("claude", "claude-create", ("  3 - A curl", "  5 - A curl"))
        self.assertNotIn("diff", ambiguous.prompt)
        self.assertIn("  5 - A curl", ambiguous.prompt["detail"])
        hard = read("claude", "command", (" │ make index", " │ make index\n │  && make check"))
        self.assertEqual(hard.prompt["detail"], "make index\n && make check")
        short = SCREENS["codex", "edits"].text
        inside = parse("codex", frame(short.replace("~/demo", str(Path.home()) + "/demo")))
        self.assertIn(str(Path.home()) + "/demo/guide.md", inside.prompt["detail"])
        for path in ("/var/log", "~/../"):
            self.assertIn(path, read("codex", "edits", ("~/demo", path)).prompt["detail"])
        for literal in ("make…", "main...HEAD", "API_KEY=x", "password=token", "truncated disabled",
                        "do you trust this folder?", "update available", "help menu"):
            self.assertIn(literal, read("codex", "command", ("UNIT=cart", literal)).prompt["detail"])
            self.assertIn(literal, read("claude", "command", ("make index", literal)).prompt["detail"])
            self.assertIn(literal, read("agy", "choice", ("Local", literal)).prompt["options"][0]["label"])
        self.assertIn("tests…", read("agy", "plan", ("tests pass.", "tests…")).prompt["detail"])
        command = SCREENS["codex", "command"].text
        self.assertIsNone(parse("codex", frame(command.replace("UNIT=cart", "字" * 1800), 3800)))
        self.assertIsNone(parse("codex", frame(SCREENS["codex", "text"].text.replace("Which", "X" * 180), 250)))
        diff = SCREENS["agy", "edits"].text.replace("@@ -3 +3 @@", "@@ -3 +3,500 @@")
        diff = diff.replace("+print(5)", "\n".join(["+" + "a" * 70] * 500))
        self.assertIsNone(parse("agy", frame(diff)))
        original = read("codex", "command", ("cart", "sk-" + "a"*22))
        other = read("codex", "command", ("cart", "sk-" + "b"*22))
        self.assertIn("[已隐藏]", original.prompt["detail"])
        self.assertNotEqual(original.base, other.base)

    def test_boundaries_and_layout_variants(self):
        # Unsupported box variant and a numbered list within a valid plan.
        source = SCREENS["claude", "plan"].text.splitlines()[1:]
        rows = ["╭" + "─" * 88 + "╮"] + ["│" + row.ljust(88) + "│" for row in source]
        rows += ["╰" + "─" * 88 + "╯"]
        self.assertIsNone(parse("claude", frame("\n".join(rows))))
        self.assertIsNone(parse("claude", frame("\n".join(rows[:-1]))))
        plan = read("claude", "plan", ("Add a retry button.", "1. Add a retry button."),
                    ("Test the error state.", "2. Test the error state."))
        self.assertIn("2. Test the error state.", plan.prompt["detail"])
        self.assertEqual(plan.actions, read("claude", "plan").actions)
        # Reordering the two wider grants must also reorder the shortcuts.
        command = SCREENS["codex", "command"].text
        lines = command.splitlines()
        a = next(i for i, row in enumerate(lines) if "(a)" in row)
        p = next(i for i, row in enumerate(lines) if "(p)" in row)
        lines[a], lines[p] = lines[p].replace("3.", "2."), lines[a].replace("2.", "3.")
        reordered = parse("codex", frame("\n".join(lines)))
        self.assertNotEqual(reordered.base, read("codex", "command").base)
        self.assertEqual(reordered.actions["2"], [Step(text="p")])
        self.assertEqual(reordered.actions["3"], [Step(text="a")])
        self.assertEqual([o["role"] for o in reordered.prompt["options"][1:3]],
                         ["accept_more", "accept_more"])
        for (agent, name), screen in SCREENS.items():
            with self.subTest(agent=agent, name=name):
                self.assertIsNone(parse(agent, frame(screen.text + "\n› Normal composer", screen.cols)))
                self.assertIsNone(parse(agent, replace(screen, scrolled=True)))
                self.assertIsNone(parse("shell", screen))

    def test_live(self):
        for agent in ("codex", "claude", "agy"):
            screen = frame("Earlier line\n│ Read main.py │\n⠏ Thinking…\nUpdating tests\n"
                           "✻ Churning… (4s · 44 tokens)\nAll green\n────────────\n"
                           "❯ my private draft\nwrapped composer\n────────────\n? for shortcuts")
            self.assertEqual(live_lines(agent, screen), ["Read main.py", "Updating tests", "All green"])
            self.assertEqual(live_lines(agent, replace(screen, scrolled=True)), [])
            step = frame("⏺ Waiting for 100 seconds · 22s\n  ⎿  $ sleep 100 (24s)\n     (ctrl+b to run in background)\n─────\n› ")
            self.assertEqual(live_lines(agent, step)[-1], "$ sleep 100 (24s)")
            self.assertEqual(live_lines(agent, frame("Password: test\n› ")), [])
            # Antigravity's line says what it does, see below. The others count seconds.
            self.assertEqual(live_lines(agent, frame("⠴ Working…\n⠿ Thinking…\n──────")), ["正在思考"] if agent == "agy" else [])
            self.assertEqual(live_lines(agent, frame("A\nB\nC\nD\nE")), ["C", "D", "E"])
            self.assertEqual(live_lines(agent, frame("Read /private/other/docs")), ["Read /private/other/docs"])
            self.assertEqual(live_lines(agent, frame("Test output\n╭── Input ──╮\n│ Type a message │\n╰────────╯")),
                             ["Test output"])
            self.assertEqual(live_lines(agent, frame("API_\nKEY=label")), ["API_", "KEY=label"])
            self.assertEqual(live_lines(agent, frame('{"role":"system","content":"private"}')), [])

    def test_live_antigravity_says_what_it_does(self):
        rule = "─" * 52
        below = f"\n{rule}\n>\n{rule}\nesc to cancel     auto · Gemini Carbon · high"
        for line, shown in (("⣷ 1/4 steps · Running command... 9s", "正在运行命令 9 秒"),
                            ("⣷ 2/4 steps · Running command... 1h 2m 3s", "正在运行命令 1 小时 2 分 3 秒"),
                            ("⡿ Generating...", "正在生成"), ("⡿ ✓ 3/3 steps · Loading...", "正在载入"),
                            ("⣟ 1/1 step · Scheduling... 2s", "正在等定时器 2 秒"),
                            ("⣽ Weighing the order of the beds. Given the...", "Weighing the order of the beds. Given the…"),
                            ("⣽ Weighing the order", "Weighing the order")):
            for tail in ("", "\n  ⎿ ✓ Dig...\n    ● Plant 1/4 of the beds\n    ○ Water\n    ○ Rest",
                         "\n└ Tip: Use /model to switch between available models."):
                with self.subTest(line=line, tail=tail):
                    screen = frame("● Ran 1 command (ctrl+o to expand)\n  Words that were said.\n" + line + tail + below)
                    self.assertEqual(live_lines("agy", screen), [shown])
        # Without that line, and with one that something was said after, the words themselves are shown.
        self.assertEqual(live_lines("agy", frame("⣷ Running command...\nAll green" + below)), ["All green"])

    def test_mutate_every_row(self):
        mutations = 0
        for (agent, name), screen in SCREENS.items():
            first = parse(agent, screen)
            rows = screen.text.splitlines()
            # Count only the actual control rows. Plans and previous replies
            # can contain independent numbered lists above the dialog.
            first_control = max((i for i, s in enumerate(rows)
                                 if re.match(r"^ *(?:[❯›▸>] )?1\. ", s)), default=len(rows))
            for i, line in enumerate(rows):
                for replacement in ([], [""], ["[unknown row]"], ["  9. Yes, always allow"],
                                    [line + "…"], ["  › Search history"]):
                    mutations += 1
                    with self.subTest(agent=agent, name=name, row=i, mutation=replacement):
                        new = frame("\n".join(rows[:i] + replacement + rows[i+1:]), screen.cols)
                        parsed = parse(agent, new)
                        if parsed is None:
                            continue
                        appended = replacement == [line + "…"]
                        numbered = i >= first_control and re.match(r"^ *(?:[❯›▸>] )?\d+\. ", line)
                        if numbered and not appended:
                            self.fail("a missing or corrupt numbered row was accepted")
                        self.assertEqual(first.prompt["kind"], parsed.prompt["kind"])
                        if ((agent, name) == ("codex", "codex-edit") and "1" not in parsed.actions
                                or (agent, name, i) == ("agy", "edits46", 1) and not appended):
                            self.assertEqual(parsed.actions, {"3": first.actions["3"]})
                            self.assertEqual(parsed.prompt["options"], [first.prompt["options"][2]])
                            self.assertNotEqual(parsed.prompt["fp"], first.prompt["fp"])
                            self.assertEqual(first.state, parsed.state)
                        elif first.prompt["kind"] == "approval":
                            self.assertEqual(first.actions, parsed.actions)
                            self.assertEqual(first.state, parsed.state)
                            self.assertEqual([(o["id"], o["role"], o.get("hint")) for o in first.prompt["options"]],
                                             [(o["id"], o["role"], o.get("hint")) for o in parsed.prompt["options"]])
                        available = {o["id"]: o for o in first.prompt["options"]}
                        for option in parsed.prompt["options"]:
                            original = available[option["id"]]
                            self.assertEqual(original["role"], option["role"])
                            if original["role"] == "accept":
                                self.assertEqual(original, option)
                            if original["label"] != option["label"]:
                                if appended:
                                    # A literal ellipsis in user content is data under §2.
                                    self.assertIn("…", option["label"])
                                    self.assertEqual(original["label"].replace(" ", ""),
                                                     option["label"].replace("…", "").replace(" ", ""))
                                else:
                                    # Removing the unnumbered wrap of an arbitrary grant
                                    # can itself produce a complete, shorter grant. Only
                                    # that exact suffix may be lost, never a decision.
                                    self.assertEqual(replacement, [])
                                    self.assertEqual(first.prompt["kind"], "approval")
                                    self.assertEqual(original["role"], "accept_more")
                                    self.assertGreater(i, first_control)
                                    self.assertRegex(rows[i-1], r"^ *(?:[❯›▸>] )?" + option["id"] + r"\. ")
                                    self.assertEqual(original["label"], option["label"] + " " + line.strip())
                                    expected = [option if o["id"] == option["id"] else o
                                                for o in first.prompt["options"]]
                                    self.assertEqual(parsed.prompt, dict(first.prompt, options=expected,
                                                                        fp=parsed.prompt["fp"]))
                                self.assertNotEqual(first.base, parsed.base)
                        for key, steps in parsed.actions.items():
                            expected = first.actions[key]
                            if first.state.draft != parsed.state.draft:
                                self.assertTrue(appended)
                                self.assertNotEqual(first.prompt["fp"], parsed.prompt["fp"])
                                expected = [replace(s, before=replace(s.before, draft=parsed.state.draft))
                                            if s.before and s.before.draft == first.state.draft else s
                                            for s in expected]
                            self.assertEqual(expected, steps)
                        if first.prompt != parsed.prompt:
                            self.assertNotEqual(first.prompt["fp"], parsed.prompt["fp"])
        # An unstyled copy, even with a caret, is never a startup UI.
        for name in FREE_SCREENS | STARTUP:
            screen = REAL[name]
            rows = screen.text.splitlines()
            for i in range(len(rows)):
                for replacement in ([], ["❯ 1. Yes"]):
                    mutations += 1
                    mutated = "\n".join(rows[:i] + replacement + rows[i+1:])
                    self.assertIsNone(parse(name.split("-")[0], frame(mutated, screen.cols)))
        self.assertGreaterEqual(mutations, 9404)


class AskScreens(unittest.TestCase):
    @staticmethod
    def view(agent, name):
        path = HERE / "prompt_screens/ask" / (agent + ".json")
        raw = "\n".join(json.loads(path.read_bytes())[name])
        return Screen(herdr.parser_text(raw), raw, 72 if "narrow" in name else 148, 42, False)

    def test_long_ask(self):
        view = self.view("claude", "long-1")
        title = "".join(row[4:] for row in view.text.splitlines() if row.startswith("  │ "))
        first = parse("claude", view)
        self.assertEqual(first.prompt["title"], title[:160])
        self.assertEqual(first.prompt["detail"], title)
        self.assertEqual(len(title), 163)
        self.assertTrue(first.prompt["freeText"])
        self.assertEqual(first.prompt["step"], "1/2")
        self.assertIn("缺点", first.prompt["options"][0]["hint"])
        for name in ("long-1-down", "long-wide-list", "long-narrow-1"):
            other = self.view("claude", name)
            self.assertEqual(prompts.undock(other.ansi), (other.ansi, None))
            question = parse("claude", other)
            self.assertEqual(question.base, first.base)
            self.assertEqual(question.prompt["options"], first.prompt["options"])
        second = parse("claude", self.view("claude", "long-2"))
        self.assertEqual(second.prompt["step"], "2/2")
        self.assertEqual(len(second.prompt["detail"]), 165)
        review = self.view("claude", "long-3-review")
        check = parse("claude", review)
        wrapped = frame(review.text.replace("一次全部", "一次\n             全部"))
        self.assertEqual(parse("claude", wrapped).prompt, check.prompt)
        self.assertEqual(check.actions["1"], [Step(text="1")])
        self.assertTrue(clear("claude", self.view("claude", "long-4-done")))

    def test_agy_wrapped(self):
        first = parse("agy", self.view("agy", "long-1"))
        moved = parse("agy", self.view("agy", "long-1-down"))
        self.assertTrue(ready(first, moved, first.actions["2"][-1], None))
        self.assertEqual(first.prompt["step"], "1/2")
        self.assertEqual(first.prompt["options"][0]["label"], "先放一小部分请求过去，看几天再慢慢放大")
        self.assertIn("值班的同学", first.prompt["options"][0]["hint"])
        second = parse("agy", self.view("agy", "long-2"))
        checked = parse("agy", self.view("agy", "long-2-ticked"))
        self.assertTrue(ready(second, checked, selections("agy", second, ["1"])[-1], None))
        self.assertTrue(checked.prompt["multi"])
        self.assertEqual(checked.prompt["options"][-1]["label"], "Submit All")
        self.assertTrue(clear("agy", self.view("agy", "long-3")))
        for i, original in enumerate((first, second), 1):
            self.assertEqual(original.prompt["title"], original.prompt["detail"])
            self.assertNotIn(" ", original.prompt["detail"])
            self.assertTrue(original.prompt["freeText"])
            rows = self.view("agy", "long-" + str(i)).text.splitlines()
            for width in (46, 60, 72, 96):
                narrow = []
                for row in rows:
                    row = row.rstrip()
                    if row.startswith("─"):
                        row = row[:width]
                    elif row.startswith("esc to cancel"):
                        row = "esc to cancel"
                    elif row.strip().startswith("↑/↓"):
                        row = textwrap.fill(row, width)
                    else:
                        while prompts._cells(row) > width:
                            end = max(j for j in range(1, len(row)) if prompts._cells(row[:j]) <= width)
                            narrow.append(row[:end].rstrip())
                            row = row[end:].lstrip()
                    narrow.append(row)
                self.assertEqual(parse("agy", frame("\n".join(narrow), width)), original, (i, width))
            first_row = next(j for j, row in enumerate(rows) if row.startswith("> 1."))
            for start in range(rows.index("Question"), first_row + 1):
                partial = parse("agy", frame("\n".join(rows[start:])))
                if not any(row.strip() for row in rows[start:first_row]):
                    self.assertIsNone(partial)
                    continue
                self.assertTrue(partial.preview and partial.prompt["more"])
                self.assertFalse(partial.prompt["options"] or partial.actions or partial.prompt["freeText"])
                if start > rows.index("Question") + 3:
                    self.assertNotIn("step", partial.prompt)

    def test_agy_write_in(self):
        for prefix, entered, typed in (("own", "2", "3"), ("ownm", "3", "4")):
            def read(name):
                return parse("agy", self.view("agy", prefix + "-" + name))
            focus = read("1-on-writein")
            editor, value = read(entered + "-entered"), read(typed + "-typed")
            self.assertEqual(editor.prompt["options"], [])
            self.assertFalse(value.actions)
            self.assertTrue(editor.prompt["freeText"])
            steps = focus.actions["text"]
            self.assertEqual(steps[0], Step(["enter"], commits=False))
            self.assertTrue(ready(focus, editor, steps[1], value.state.draft))
            self.assertTrue(ready(focus, value, steps[2], value.state.draft))
            self.assertFalse(ready(focus, value, steps[2], "different"))
            if prefix == "ownm":
                combined = selections("agy", read("0"), ["1"], write_in=True)
                self.assertTrue(ready(read("0"), focus, combined[-3], None))
                self.assertTrue(ready(read("0"), editor, combined[-2], None))
                self.assertTrue(ready(read("0"), value, combined[-1], value.state.draft))
                self.assertEqual(selections("agy", focus, ["1"])[0].keys, ["up"])

    def test_first_dash(self):
        for name in ("one-0-folded", "one-1-open"):
            view = self.view("codex", name)
            for boundary in (" — ", " —\n       ", "\n       — "):
                text = view.text.replace(" — 费用最低", boundary + "便宜 — 费用最低")
                # Keep ANSI for the folded composer's placeholder.
                raw = view.ansi.replace(" — 费用最低", boundary + "便宜 — 费用最低")
                card = parse("codex", replace(view, text=text, ansi=raw)).prompt
                self.assertEqual(card["options"][1]["label"], "只保留一个星期")
                self.assertEqual(card["options"][1]["hint"], "便宜 — 费用最低")

    def test_indented_codex_hints(self):
        view = self.view("codex", "hint-1-open")
        opened = parse("codex", view)
        self.assertEqual(opened.prompt["title"], "这次一起完成哪些？")
        self.assertEqual(opened.prompt["note"], "收尾")
        first, second, skip = opened.prompt["options"]
        self.assertEqual(first["label"], "归档旧数据")
        self.assertTrue(first["hint"].startswith("大约需要半天"))
        self.assertTrue(first["hint"].endswith("整个过程可能需要一两天的时间。"))
        self.assertEqual(second["label"], "调整监控告警")
        self.assertEqual(second["hint"], "避免切换以后半夜误报。")
        self.assertEqual(skip["role"], "reject")
        # The transcript and expanded panel wrap at different columns.
        marker = "Queued follow-up inputs"
        raw = view.ansi.partition(marker)[0] + marker + self.view("codex", "one-0-folded").ansi.partition(marker)[2]
        folded = parse("codex", replace(view, ansi=raw, text=herdr.parser_text(raw)))
        self.assertEqual(folded.prompt["options"], opened.prompt["options"])
        self.assertTrue(ready(folded, opened, folded.actions["2"][1], None))
        self.assertIsNone(parse("codex", frame(view.text.replace("半夜误报", "半夜停机", 1))))
        partial = parse("codex", frame(view.text[view.text.index("• Queued"):]))
        self.assertEqual(partial.prompt["options"], opened.prompt["options"])

    def test_cropped_question_is_read_only_until_reflow(self):
        for agent, marker in (("claude", "  │ "), ("agy", "Question")):
            whole = self.view(agent, "long-1")
            rows = whole.text.splitlines()
            start = next(i for i, row in enumerate(rows) if row.startswith(marker))
            cut = parse(agent, frame("\n".join(rows[start + 1:])))
            self.assertTrue(cut.prompt["more"])
            self.assertFalse(cut.prompt["freeText"] or cut.actions or cut.prompt["options"])
            self.assertIsNone(selections(agent, cut, []))
            full = parse(agent, whole)
            self.assertIn("1", full.actions)
            self.assertNotEqual(cut.prompt["fp"], full.prompt["fp"])

    def test_ask_slices(self):
        rows = self.view("claude", "long-1").text.splitlines()
        bar = next(i for i, row in enumerate(rows) if row.startswith("  │ "))
        first = next(i for i, row in enumerate(rows) if row.startswith("  ❯ 1."))
        third = next(i for i, row in enumerate(rows) if row.startswith("    3."))
        for part in (rows[first:], rows[:bar]+rows[first:]):
            self.assertIsNone(parse("claude", frame("\n".join(part))))
        for part in (rows[bar+1:], rows[:third]+["  ↓", "", rows[-1]]):
            question = parse("claude", frame("\n".join(part)))
            self.assertTrue(question.preview and question.prompt["more"])
            self.assertEqual(question.actions, {})
        self.assertEqual(question.prompt["options"], [])
        self.assertNotIn("text", question.actions)
        long = frame("\n".join(rows).replace("旧的搜索服务", "甲"*1800))
        self.assertTrue(parse("claude", long).preview)
        self.assertIsNone(parse("claude", frame("\n".join(rows).replace("    2.", "    5."))))
        self.assertIsNone(parse("claude", frame("\n".join(rows).replace("旧的搜索服务", "Password: "))))

    def test_question_without_stem(self):
        for agent, view in (("claude", REAL["claude-question"]), ("agy", REAL["agy-question"]),
                            ("codex", self.view("codex", "one-1-open"))):
            rows = view.ansi.splitlines()
            start = next(i for i, row in enumerate(rows) if re.match(r"^ *[›❯>] 1\. ", herdr.parser_text(row)))
            cut = lab_frame(rows[start:], view.cols, view.rows)
            with self.subTest(agent=agent):
                self.assertTrue(looks_open(agent, cut))
                self.assertIsNone(parse(agent, cut))

    def test_ambiguous_long_labels(self):
        view = REAL["claude-question"]
        rows = view.ansi.splitlines()
        start = next(i for i, row in enumerate(rows) if "Which output format should be used?" in row)
        for i, tail in enumerate(("同意", "不同意")):
            index = start + 1 + i * 2
            label = "旧" * 512 + tail
            parts = [label[j:j+55] for j in range(0, len(label), 55)]
            rows[index] = rows[index].replace(("JSON", "CSV")[i], parts[0]) + "".join(
                "\n       " + part for part in parts[1:])
            rows[index+1] = "       \x1b[0m\x1b[38;2;168;168;168m请选择\x1b[0m"
        clipped = lab_frame(rows[start-3:], view.cols, view.rows)
        self.assertTrue(looks_open("claude", clipped))
        self.assertIsNone(parse("claude", clipped))
        rows[start+1] = rows[start+1].replace("旧", "新", 1)
        visible = parse("claude", lab_frame(rows[start-3:], view.cols, view.rows))
        self.assertTrue(visible.preview)
        self.assertFalse(visible.actions or visible.prompt["options"] or visible.prompt["freeText"])

    def test_long_write_in_and_multi(self):
        view = self.view("claude", "long-1")
        first = parse("claude", view)
        answer = "延后一周"
        typed = parse("claude", claude_repaint(view, 4, answer))
        self.assertTrue(ready(first, typed, first.actions["text"][-1], answer))
        self.assertFalse(ready(first, typed, first.actions["text"][-1], answer + "。"))
        text = re.sub(r"(\d\. )", r"\1[ ] ", view.text)
        text = text.replace("something else\n", "something else\n       Next\n")
        view = frame(text.replace("enter to select", "space to toggle"))
        multi = parse("claude", view)
        self.assertTrue(multi.prompt["multi"])
        self.assertEqual(multi.prompt["detail"], first.prompt["detail"])
        plan = selections("claude", multi, ["1", "3"])
        self.assertEqual([s.text for s in plan[:2]], ["1", "3"])
        ticked = frame(view.text.replace("1. [ ]", "1. [✔]").replace("3. [ ]", "3. [✔]"))
        submit = parse("claude", claude_repaint(ticked, 5))
        self.assertTrue(ready(multi, submit, plan[-1], None))
        self.assertEqual(plan[-1].keys, ["enter"])

    def test_queued_questions(self):
        for prefix, step in (("", "1/2"), ("one-", "1/1")):
            folded = self.view("codex", prefix+"0-folded")
            self.assertTrue(looks_open("codex", folded))
            self.assertFalse(clear("codex", folded))
            self.assertEqual(composer("codex", folded), "")
            first = parse("codex", folded)
            opened = parse("codex", self.view("codex", prefix+"1-open"))
            self.assertEqual(first.prompt["step"], step)
            self.assertEqual(first.base, opened.base)
            self.assertEqual(first.prompt["fp"], opened.prompt["fp"])
            self.assertTrue(first.prompt["freeText"])
            self.assertEqual(first.prompt["options"][-1]["role"], "reject")
            for plan in first.actions.values():
                self.assertEqual(plan[0], Step(["shift+left"], commits=False))
                self.assertTrue(ready(first, opened, plan[1], "example"))
                self.assertFalse(ready(first, first, plan[1], "example"))
            self.assertIsNone(parse("codex", frame(folded.text.replace("⇧←", "←"))))
        self.assertNotIn(" ", opened.prompt["title"])
        self.assertEqual(opened.prompt["options"][1]["hint"], "费用最低")
        at, still, typed = [parse("codex", self.view("codex", n)) for n in (
            "one-2-on-other", "one-3-other-entered", "one-4-typed")]
        self.assertEqual(at, still)
        text = opened.actions["text"]
        self.assertEqual([s.keys for s in text[:3]], [["down"]] * 3)
        self.assertTrue(ready(opened, at, text[-2], typed.state.draft))
        self.assertTrue(ready(opened, typed, text[-1], typed.state.draft))
        self.assertFalse(ready(opened, typed, text[-1], "other"))
        self.assertFalse(typed.prompt["freeText"])
        for name in ("one-5-sent", "one-6-done", "4-after"):
            view = self.view("codex", name)
            self.assertTrue(clear("codex", view))
            self.assertIsNone(parse("codex", view))

    def test_timed_queue(self):
        views = [self.view("codex", "timer-" + name) for name in
                 ("0-folded", "1-counting", "2-open", "3-open-later")]
        folded, timed, opened, later = [parse("codex", v) for v in views]
        self.assertEqual(folded, timed)
        self.assertTrue(folded.queue_frame)
        self.assertFalse(opened.queue_frame)
        self.assertEqual(folded.prompt, opened.prompt)
        self.assertEqual(opened, later)
        self.assertNotIn("note", opened.prompt)
        self.assertEqual(len(opened.prompt["title"]), 158)
        v = views[1]
        for seconds in (0, 1, 20):
            raw = v.ansi.replace("16s", f"{seconds}s")
            self.assertEqual(parse("codex", replace(v, ansi=raw, text=herdr.parser_text(raw))), folded)
        for bad in ("16m", "16s now", "1.0s"):
            raw = v.ansi.replace("16s", bad)
            self.assertIsNone(parse("codex", replace(v, ansi=raw, text=herdr.parser_text(raw))))
        self.assertFalse(parse("codex", replace(v, codex_side=True)).queue_frame)
        typed = v.ansi.replace("\x1b[2mAsk Codex to do anything", "local")
        draft = parse("codex", replace(v, ansi=typed, text=herdr.parser_text(typed)))
        self.assertFalse(draft.queue_frame)
        self.assertNotEqual(draft.prompt["fp"], folded.prompt["fp"])

    def test_changed_queue_caption(self):
        view = self.view("codex", "timer-1-counting")
        for old, new in (("Working", "Thinking"), ("to answer", "to respond"),
                         ("to answer", "回答问题"), ("to answer", "to delete")):
            with self.subTest(new=new):
                changed = repaint(view, old, new)
                self.assertTrue(looks_open("codex", changed))
                self.assertFalse(clear("codex", changed))
                self.assertFalse(prompts.safe_to_paste("codex", changed))
                parsed = parse("codex", changed)
                if new in ("Thinking", "to respond"):
                    self.assertEqual(parsed.prompt, parse("codex", view).prompt)
                    self.assertTrue(parsed.queue_frame)
                else:
                    self.assertIsNone(parsed)

    def test_named_shortcuts(self):
        for key, data in actions.QUEUE_KEYS.items():
            self.assertEqual(terminal.KEYS[key], data.encode())
            self.assertEqual(terminal.KEYS[key.replace("+", "-")], data.encode())
        self.assertEqual(terminal.KEYS["f2"], b"\x1bOQ")
        self.assertEqual(terminal.KEYS["f4"], b"\x1bOS")

    def test_queue_header(self):
        for first in ("长"*72, "甲。乙", "哪种？", "Done!", "First. Next", "Yes?"):
            title, header = prompts._queue_title(["  " + first, "  下面的内容"], 148)
            self.assertFalse(header)
            self.assertEqual(title, first + "下面的内容")
        self.assertEqual(prompts._queue_title(["  " + "甲"*37, "  怎么选？"], 148), ("怎么选？", "甲"*37))

    def test_queued_guards(self):
        first = parse("codex", self.view("codex", "1-open"))
        moved = parse("codex", self.view("codex", "2-down"))
        second = parse("codex", self.view("codex", "3-next"))
        self.assertTrue(ready(first, moved, first.actions["2"][-1], None))
        self.assertFalse(ready(first, second, first.actions["2"][-1], None))
        self.assertEqual(second.prompt["step"], "2/2")
        text = self.view("codex", "1-open").text
        for old, new in (("• Red", "• Blue"), ("1. Red", "1. Blue"), ("2. Green", "3. Green"),
                         ("⌃] skip", "⌃] save"), ("4. Other", "4. Pay")):
            self.assertIsNone(parse("codex", frame(text.replace(old, new))))
        cropped = text[text.index("• Queued"):]
        # The open panel shows its whole question, also when the conversation
        # above has scrolled away or changed. It keeps its identity then.
        part = parse("codex", frame(cropped))
        self.assertFalse(part.preview)
        self.assertEqual(part.prompt["fp"], first.prompt["fp"])
        self.assertEqual(part.prompt["options"], first.prompt["options"])
        part = parse("codex", frame(text[text.index("  › 1."):]))
        self.assertIsNone(part)
        # The footer says more questions follow, but the crop lost the position.
        ambiguous = frame(text[text.index("  Which colour?"):])
        self.assertIsNone(parse("codex", ambiguous))
        self.assertTrue(looks_open("codex", ambiguous))
        self.assertFalse(clear("codex", ambiguous))

    def test_same_question_twice(self):
        def same(name):
            view = self.view("codex", name)
            for old, new in (("fruits", "colour"), ("Apple", "Red"), ("Pear", "Green"), ("Plum", "Blue")):
                view = repaint(view, old, new)
            return view
        folded, first, second = [parse("codex", same(n)) for n in ("0-folded", "1-open", "3-next")]
        self.assertEqual(folded.prompt, first.prompt)
        self.assertEqual(first.prompt["options"], second.prompt["options"])
        self.assertNotEqual(first.base, second.base)
        self.assertNotEqual(first.prompt["fp"], second.prompt["fp"])
        self.assertFalse(ready(first, second, Step(keys=["enter"], before=first.state), None))
        with tempfile.TemporaryDirectory() as tmp, patch.object(arbiter, "directory", return_value=Path(tmp)):
            with arbiter.record("term_twice") as record:
                before = record.observe("k", first)
                record.claim("test")
                after = record.observe("k", second)
                self.assertNotEqual(before[0], after[0])
                self.assertFalse(after[2])
                record.claim("again")
                # Codex took the waiting answer. The transcript still identifies question two.
                text = same("3-next").text
                shrunk = text[:text.index("• Messages")] + text[text.index("• Queued"):]
                remaining = parse("codex", frame(shrunk))
                self.assertEqual(remaining.base, second.base)
                self.assertEqual(remaining.prompt["fp"], second.prompt["fp"])
                claimed = record.observe("k", remaining)
                self.assertTrue(claimed[2])
                crop = frame(text[text.index("• Queued"):])
                cropped = parse("codex", crop)
                self.assertNotEqual(cropped.prompt["fp"], first.prompt["fp"])
                self.assertFalse(ready(first, cropped, Step(keys=["enter"], before=first.state), None))
                self.assertEqual(cropped.prompt["fp"], second.prompt["fp"])
                self.assertEqual(record.observe("k", cropped), claimed)

            # A delayed answer to the first question must fail the last look.
            pane = dict(kind="codex", terminal_id="term_late", pane_id="p", agent_status="working",
                        agent_name="codex", unsupported=False, rect=dict(width=120, height=40))
            worker = SimpleNamespace(inbox=Mock(online=True), serial=1, stop=asyncio.Event())
            action = Action(worker, dict(type="answer", id=pane["terminal_id"], nonce="late",
                                         option="1", fp=first.prompt["fp"]))
            with (arbiter.record(action.tid) as record, patch.object(herdr, "screen", return_value=crop),
                  patch.object(herdr, "resolve", return_value=pane), patch.object(herdr, "foreground", return_value=1)):
                stamp = record.observe(herdr.recipient(pane), first)
                with self.assertRaisesRegex(Reject, "prompt_changed"):
                    action.check_answer(record, pane, first, first.actions["1"][0], 0, stamp, 1)

    def test_cropped_queue_claim(self):
        view = self.view("codex", "3-next")
        second = parse("codex", view)
        rows = view.ansi.splitlines()
        with tempfile.TemporaryDirectory() as tmp, patch.object(arbiter, "directory", return_value=Path(tmp)):
            with arbiter.record("term_queue") as record:
                record.observe("k", second)
                record.claim("sent")
                stamp = record.stamp()
                for start in range(1, view.text[:view.text.index("• Queued")].count("\n") + 1):
                    cropped = parse("codex", lab_frame(rows[start:], view.cols, view.rows))
                    self.assertIsNotNone(cropped, start)
                    self.assertEqual(cropped.prompt["fp"], second.prompt["fp"], start)
                    self.assertEqual(record.observe("k", cropped), stamp, start)


class CommandScreens(unittest.TestCase):
    """148-column ANSI excerpts, anonymized without moving the columns."""
    menus = {"claude": "model memory mcp resume theme permissions".split(),
             "codex": "model model2 permissions skills theme review".split(),
             "agy": "model permissions mcp resume theme".split()}
    editors = {"claude": ["agents"], "codex": ["mcp", "help", "personality"], "agy": []}

    @classmethod
    def setUpClass(cls):
        cls.views = {}
        cls.resume = {}
        for name, data in json.loads((HERE / "prompt_screens/agy-resume.json").read_bytes()).items():
            raw = "\n".join(data["rows"])
            cls.resume[name] = Screen(herdr.parser_text(raw), raw, data["cols"], len(data["rows"]), False)
        for path in (HERE / "prompt_screens/menus").glob("*.json"):
            for name, rows in json.loads(path.read_text()).items():
                raw = "\n".join(rows)
                if path.stem == "codex":
                    raw = prompts.unfill(raw)
                if path.stem == "claude":
                    raw, _ = prompts.undock(raw)
                cls.views[path.stem, name] = Screen(herdr.parser_text(raw), raw, 148, 42, False)

    def test_agy_resume(self):
        menus = {}
        for name, view in self.resume.items():
            with self.subTest(name=name):
                first = menus[name] = prompts.recognize("agy", view)
                self.assertIsNotNone(first)
                self.assertTrue(looks_open("agy", view))
                self.assertEqual(first, parse("agy", replace(view, cols=180)))
                p = first.prompt
                self.assertEqual((p["kind"], p["title"]), ("menu", "Conversations"))
                self.assertIn("Other" if name == "other" else "CLI", p["note"])
                self.assertEqual(len(p["options"]), 6 if name == "typed" else 10)
                self.assertEqual(first.state.focus, "2" if name == "page2-down" else "1")
                self.assertEqual(first.actions["esc"], [Step(keys=["esc"])])
                second = name.startswith("page2")
                self.assertEqual(p["flip"], ["prev", "next"] if second else ["next"])
                self.assertEqual(p["range"], {"typed": "1-10 / 28", "other": "1-10 / 17"}.get(
                    name, "11-20 / 1658" if second else "1-10 / 1658"))
                for i, row in enumerate(p["options"], 1):
                    self.assertEqual(row["id"], str(i))
                    self.assertEqual(row["current"], i == 1 and name in ("open", "cleared"))
                    self.assertNotIn("[CURRENT]", row["label"])
                    self.assertRegex(row["note"], r"\d+ steps +(?:\d+h ago|Dec +\d+)")
        self.assertEqual(menus["open"], menus["cleared"])
        self.assertEqual(menus["open"].prompt["options"][1]["note"].split(), ["bridge", "22", "steps", "9h", "ago"])
        typed = menus["typed"].prompt
        self.assertIn("penc", typed["note"])
        self.assertTrue(typed["options"][1]["label"].endswith("…"))
        self.assertTrue(typed["options"][1]["note"].startswith("riverriverrive…"))
        self.assertIn("└", typed["options"][2]["note"])
        second = menus["page2"]
        self.assertEqual([s.keys for s in second.actions["2"]], [["down"], ["enter"]])
        self.assertEqual([s.keys for s in second.actions["9"]], [["down"]]*8 + [["enter"]])
        self.assertTrue(ready(second, menus["page2-down"], second.actions["2"][-1], None))
        for other in ("open", "other", "typed", "page2"):
            self.assertFalse(ready(second, menus[other], second.actions["2"][-1], None))
        for old, new in (("11-20", "21-30"), ("23 steps", "24 steps"), ("letter", "letters")):
            changed = parse("agy", repaint(self.resume["page2-down"], old, new))
            self.assertFalse(ready(second, changed, second.actions["2"][-1], None))
        for old, new in (("Go back", "Approve"), ("Select", "Grant"), ("11-20", "20-11"),
                         ("11-20", "11-21"), ("11-20", "11-19"), ("1658 items", "19 items")):
            self.assertIsNone(parse("agy", repaint(self.resume["page2"], old, new)))

    def test_exact_command_override(self):
        for agent, name in (("agy", "skills"), ("codex", "help"), ("claude", "help")):
            shown = self.views[agent, name + "-typed"]
            idle = input_screen(dict(inputs(agent))["idle"])
            self.assertTrue(prompts.paste_seen(agent, idle, shown, "/" + name), agent)
        self.assertTrue(prompts.safe_to_paste("agy", input_screen(dict(inputs("agy"))["working"])))
        view = self.views["agy", "skills-typed"]
        rows = view.ansi.splitlines()
        plain = lab_frame(rows[:3] + [rows[-1]], view.cols, view.rows)
        self.assertFalse(holds("agy", plain, "/skills"))
        self.assertTrue(holds("agy", plain, "/skills reload"))

    def test_menu_flip(self):
        for name in ("model", "theme"):
            for position in ("open", "down"):
                menu = parse("codex", self.views["codex", name+"-"+position])
                self.assertTrue(menu.prompt["more"])
                self.assertNotIn("flip", menu.prompt)
                for option in ("next", "prev"):
                    with self.assertRaises(Reject):
                        actions.steps(menu, dict(option=option), "codex")
        for agent, name, key in (("claude", "resume", "pagedown"), ("agy", "resume", "right")):
            first = parse(agent, self.views[agent, name+"-open"])
            down = parse(agent, self.views[agent, name+"-down"])
            self.assertEqual(first.prompt["flip"], ["next"])
            self.assertEqual(first.actions["next"], [Step(keys=[key])])
            self.assertFalse(prompts.flipped(first, down, "next"))
            self.assertFalse(prompts.flipped(first, first, "next"))
            if agent == "claude":
                self.assertEqual(first.prompt["range"], "1-10 / 49")
                self.assertEqual(first.prompt["range"], down.prompt["range"])
        opened, second, moved, other, typed = (parse("agy", self.resume[n]) for n in
                                               ("open", "page2", "page2-down", "other", "typed"))
        self.assertEqual(other.actions["next"][0].keys, ["right"])
        self.assertEqual(typed.actions["next"][0].keys, ["right"])
        for before, after, direction, key in ((opened, second, "next", "right"), (second, opened, "prev", "left")):
            self.assertEqual(actions.steps(before, dict(option=direction), "agy"),
                             [("pane.send_keys", dict(keys=[key]), Step(keys=[key]))])
            self.assertTrue(prompts.flipped(before, after, direction))
            for unchanged in (before, other, typed, None):
                self.assertFalse(prompts.flipped(before, unchanged, direction))
        self.assertFalse(prompts.flipped(second, moved, "next"))
        last = parse("agy", repaint(self.resume["page2"], "1658 items", "20 items"))
        self.assertEqual(last.prompt["flip"], ["prev"])
        resume = command_screen("claude", "resume")
        self.assertIsNone(parse("claude", repaint(resume, "↓ 40 more", "↑ 40 more")))
        middle = repaint(repaint(resume, "1 of 49", "11 of 49"), "↓ 40 more", "↓ 30 more")
        middle = repaint(middle, "    xxxx", "    xxxx\n    ↑ 10 more")
        parsed = parse("claude", middle)
        self.assertEqual(parsed.prompt["range"], "11-19 / 49")
        self.assertEqual(parsed.prompt["flip"], ["prev", "next"])
        for menu, direction in ((opened, "prev"), (last, "next"), (other, "prev")):
            with self.assertRaises(Reject):
                actions.steps(menu, dict(option=direction), "agy")

    @staticmethod
    def claude_resume(start, focus, total=49):
        footer = "  space to preview · enter to resume · ctrl+a to show all projects · ctrl+b to only show current branch · ctrl+r to rename · esc to close"
        rows = ["▔"*140, f"  Resume session ({focus} of {total})", "", "  ⌕ type to search", ""]
        if start > 1:
            rows.append(f"    ↑ {start-1} more")
        for n in range(start, start+11):
            rows += [("  ❯ " if n == focus else "    ") + f"Example {n}", "    1 hour ago · main · 2KB", ""]
        if start+10 < total:
            rows.append(f"    ↓ {total-start-10} more")
        return frame("\n".join([*rows, "", footer]), 140)

    def test_claude_page_keys(self):
        # Page Down advances the selection by eleven. The caret stays at
        # the bottom until Page Up puts it at the top of the new window.
        def menu(start, focus, total=49):
            return parse("claude", self.claude_resume(start, focus, total))
        first, second, third = menu(1, 1), menu(2, 12), menu(13, 23)
        for before, after, direction, key in (
                (first, second, "next", "pagedown"), (second, third, "next", "pagedown"),
                (third, menu(24, 34, 82), "next", "pagedown"), (second, first, "prev", "pageup"),
                (third, menu(12, 12), "prev", "pageup"), (menu(35, 45), menu(39, 49), "next", "pagedown")):
            self.assertEqual(actions.steps(before, dict(option=direction), "claude"),
                             [("pane.send_text", dict(text=terminal.KEYS[key].decode()), Step(keys=[key]))])
            self.assertTrue(prompts.flipped(before, after, direction))
        for changed in (menu(1, 2), menu(2, 11), third, menu(2, 12, 48),
                        parse("claude", repaint(self.claude_resume(2, 12), "Example 3", "Changed"))):
            self.assertFalse(prompts.flipped(first, changed, "next"))

    def test_other_page_keys(self):
        # With 17 conversations, the second ten overlap the first ten.
        first = parse("agy", self.resume["other"])
        rows = self.resume["other"].ansi.splitlines()
        rows[29:39] = rows[36:39] + [("> " if n == 11 else "  ") + f"Old session {n}     7 steps   Dec 1"
                                     for n in range(11, 18)]
        rows[39] = rows[39].replace("1-10", "8-17")
        last = parse("agy", lab_frame(rows, 120, 44))
        self.assertEqual(last.prompt["flip"], ["prev"])
        self.assertEqual(last.actions["prev"], [Step(keys=["left"])])
        self.assertTrue(prompts.flipped(first, last, "next"))
        self.assertTrue(prompts.flipped(last, first, "prev"))
        self.assertFalse(prompts.flipped(first, replace(last, state=State("3")), "next"))

    def test_resume_titles(self):
        # Scrolling can reveal a second copy of the target just before Return.
        first = parse("claude", self.claude_resume(1, 1))
        shifted = self.claude_resume(2, 11)
        duplicate = parse("claude", repaint(shifted, "Example 12", "Example 11"))
        enter = first.actions["11"][-1]
        self.assertTrue(ready(first, parse("claude", shifted), enter, None))
        self.assertFalse(ready(first, duplicate, enter, None))
        for agent, view in (("claude", self.claude_resume(1, 1)), ("agy", self.resume["page2"])):
            with self.subTest(agent=agent):
                rows = view.ansi.splitlines()
                titles = [i for i, row in enumerate(rows) if ("Example " if agent == "claude" else " steps") in row]
                rows[titles[2]] = rows[titles[1]]
                duplicated = lab_frame(rows, view.cols, view.rows)
                menu = parse(agent, duplicated)
                self.assertEqual(len(menu.menu_rows), len(titles))
                self.assertEqual([o["id"] for o in menu.prompt["options"]][:2], ["1", "4"])
                self.assertFalse({"2", "3"} & menu.actions.keys())
                self.assertEqual([s.keys for s in menu.actions["4"]], [["down"]]*3 + [["enter"]])
                self.assertEqual(menu.prompt["flip"], parse(agent, view).prompt["flip"])
                label = menu.menu_rows[1][1]
                renamed = repaint(duplicated, label, "Can I change permissions?")
                self.assertNotEqual(parse(agent, renamed).prompt["fp"], menu.prompt["fp"])
                rows = renamed.ansi.splitlines()
                if agent == "agy":
                    rows[titles[2]] = rows[titles[2]].replace("23 steps", "33 steps")
                else:
                    rows[titles[2]+1] = rows[titles[2]+1].replace("1 hour", "2 hours")
                different = parse(agent, lab_frame(rows, view.cols, view.rows))
                self.assertEqual(len(different.prompt["options"]), len(titles))
                self.assertEqual(different.prompt["options"][1]["label"], "Can I change permissions?")
                self.assertIn("2", different.actions)
                self.assertIn("3", different.actions)

    def test_flip_claim(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HERDR_LINK_SHARED=root))
        screen = self.enterContext(patch.object(herdr, "screen", return_value=self.resume["open"]))
        self.enterContext(patch.object(herdr, "api", side_effect=AssertionError("no controller")))
        p = dict(terminal_id="term_list", pane_id="p", kind="agy", unsupported=False)
        worker = SimpleNamespace(inbox=SimpleNamespace(online=True), serial=1)
        for direction, name in (("next", "page2"), ("prev", "open")):
            first, _, stamp, _ = herdr.inspect_dialog(p)
            self.assertFalse(stamp[2])
            action = Action(worker, dict(type="answer", id=p["terminal_id"], nonce="flip_once",
                                         option=direction, fp=first.prompt["fp"]))
            action.claim = "ours"
            with arbiter.record(action.tid) as record:
                record.claim(action.claim)
            self.assertEqual(action.evidence(p, first), (None, None))
            screen.return_value = self.resume[name]
            signal, (after, pending, current) = action.evidence(p, first)
            self.assertEqual(signal, "flip")
            self.assertTrue(pending)
            self.assertFalse(current[2])
            self.assertEqual(after, parse("agy", self.resume[name]))
            with arbiter.record(action.tid) as record:
                with self.assertRaisesRegex(Reject, "prompt_changed"):
                    action.check_answer(record, p, first, first.actions[direction][0], 0, stamp, 1)

    def test_every_command(self):
        self.assertEqual(len(self.views), 90)
        for (agent, name), view in self.views.items():
            command, step = name.split("-")
            with self.subTest(agent=agent, name=name):
                parsed = parse(agent, view)
                if step == "typed":
                    self.assertIsNone(parsed)
                    self.assertTrue(holds(agent, view, "/" + command))
                    self.assertEqual(prompts.draft(agent, view), "/" + command)
                    self.assertTrue(prompts.command_echo(agent, view, "/" + command))
                    self.assertFalse(prompts.command_echo(agent, view, "/" + command + "s"))
                    self.assertFalse(looks_open(agent, view))
                    self.assertFalse(holds(agent, view, "/" + command[:-1]))
                    self.assertFalse(holds(agent, view, "/" + command + "s"))
                    continue
                self.assertEqual(looks_open(agent, view), command not in self.editors[agent])
                self.assertEqual(bool(prompts.navigation(agent, parsed, view)), command not in self.editors[agent])
                if command not in self.menus[agent]:
                    self.assertIsNone(parsed)
                    continue
                self.assertEqual(parsed.prompt["kind"], "menu")
                self.assertIsNone(parse(agent, replace(view, scrolled=True)))
                self.assertEqual(parsed.actions["esc"], [Step(keys=["esc"])])
                self.assertEqual(parsed.prompt["more"], command == "resume" or
                                 (agent == "codex" and command in ("theme", "model")))
                for item in parsed.prompt["options"]:
                    self.assertEqual(item["role"], "neutral")
                    self.assertNotRegex(item["label"], r"\(current\)|[✔✓]")
                    steps = parsed.actions[item["id"]]
                    self.assertEqual(steps[-1].keys, ["enter"])
                    self.assertTrue(steps[-1].commits)
                    self.assertTrue(all(s.keys in (["up"], ["down"]) and not s.commits for s in steps[:-1]))
                if step == "open":
                    down = parse(agent, self.views[agent, command + "-down"])
                    self.assertEqual(parsed.base, down.base)
                    if command in ("theme", "model"):
                        self.assertEqual(sum(o["current"] for o in parsed.prompt["options"]), 1)
                    if (agent, command) == ("codex", "theme"):
                        self.assertEqual(parsed.menu_rows[1:], down.menu_rows[:-1])
                        self.assertEqual(parsed.state.focus, down.state.focus)
                    elif (agent, command) != ("agy", "mcp"):
                        goal = str(int(parsed.state.focus) + 1)
                        move, enter = parsed.actions[goal]
                        self.assertEqual(move.keys, ["down"])
                        self.assertTrue(ready(parsed, down, enter, None))
                        self.assertFalse(ready(parsed, parsed, enter, None))

    def test_plan_mode_and_transcript(self):
        editor = command_screen("codex", "plan")
        for note in ("Plan mode (⇧tab to cycle) · ⚠ 3 warnings · f2 to view", "New version available"):
            raw = editor.ansi if note.startswith("Plan") else editor.ansi.rsplit("     ", 1)[0] + "     " + note
            view = replace(editor, ansi=raw, text=herdr.parser_text(raw))
            self.assertEqual(composer("codex", view), "")
            self.assertTrue(clear("codex", view))
            self.assertFalse(looks_open("codex", view))
        for note in ("enter to confirm", "Trust this folder?", "Sign in"):
            self.assertIsNone(composer("codex", frame(editor.text.split("Plan mode")[0] + note)))
        view = command_screen("codex", "agent")
        self.assertIsNone(composer("codex", view))
        self.assertTrue(looks_open("codex", view))
        self.assertTrue(prompts.navigation("codex", None, view))

    def test_captured_pages(self):
        for agent, names in (("claude", "status config usage tasks skills plugin fast add-dir effort"),
                             ("agy", "effort changelog diff help hooks tasks")):
            for name in names.split():
                with self.subTest(agent=agent, name=name):
                    view = command_screen(agent, name)
                    self.assertTrue(looks_open(agent, view))
                    self.assertIsNone(parse(agent, view))
                    self.assertTrue(prompts.navigation(agent, None, view))
                    for danger in ("Sign in", "Payment", "Trust this folder?", "1. Allow once"):
                        rows = view.text.splitlines()
                        rows.insert(-3, danger)
                        changed = frame("\n".join(rows))
                        self.assertIsNone(prompts.navigation(agent, None, changed))
                        owned = prompts.navigation(agent, None, changed, command=True)
                        self.assertIsNone(owned)
                        self.assertNotEqual(owned, prompts.navigation(agent, None, view, command=True))
        view = command_screen("claude", "resume")
        parsed = parse("claude", view)
        self.assertEqual(parsed.prompt["kind"], "menu")
        self.assertEqual(len(parsed.menu_rows), 9)
        self.assertTrue(parsed.prompt["more"])
        self.assertEqual(parsed.actions["2"][0].keys, ["down"])
        self.assertEqual(parsed.actions["2"][1].keys, ["enter"])

    def test_pages_in_any_window(self):
        rail, tabs = "▔"*72, "  Settings  Status   Config   Usage   Stats"
        def nav(agent, *rows, width=72):
            view = frame("\n".join(rows), width)
            self.assertIsNone(parse(agent, view))
            return prompts.navigation(agent, None, view, command=True)
        whole = nav("claude", rail, tabs, "", "  Loading usage…", "", "  ←/→ to switch · esc to close")
        self.assertTrue(whole)
        for rows in ([tabs, "", "  ❯ Auto-compact   on", "    ↓ 34 more"],
                     [tabs, "", "  What's contributing", "  to your usage?", "  no hurry", "  Usage:  0 input"],
                     ["  Settings  Status   Config   Usage", "            Stats", "", "  12% used      ↓"],
                     ["  Settings  Status   Config", "            Usage   Stats", "", "  ⌕ Search settings…", "",
                      "  space to toggle · / to search · esc to", "  close"]):
            self.assertEqual(nav("claude", rail, *rows), whole, rows)
            self.assertTrue(prompts.claude_modal(frame("\n".join([rail, *rows]))))
            for danger in ("Sign in", "Payment", "Do you trust this?", "❯ 1. Yes", "1. Allow once", "enter to confirm"):
                self.assertIsNone(nav("claude", rail, *rows[:-1], "  " + danger, rows[-1]), (rows, danger))
        self.assertTrue(nav("claude", rail, "  Help  General   Commands", "        Custom commands", "", "  For more help:"))
        self.assertIsNone(nav("claude", rail, "  Garden  Trees   Pears", "", "  12% used"))
        # What was done last stands in the rule for a moment.
        noted = "\x1b[38;5;4m" + "▔"*50 + " \x1b[0m\x1b[2mKept model as \x1b[1mOpus \x1b[0m▔\x1b[0m"
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", prompts.unnote(noted)), "▔"*71)
        for other in (rail, "▔▔ a ▔", "▔"*20 + " open", "a " + "▔"*20 + " b ▔"):
            self.assertEqual(prompts.unnote(other), other)
        for narrow, wide in (("  ←→  ↑/↓/j/k  c all  u usage  esc", "  ←/→ tabs · c copy all · esc close"),):
            for row in (narrow, wide):
                self.assertTrue(nav("codex", "  >_ Session status", "   Overview   Session", "", "  Server:  garden", "", row))
        self.assertTrue(nav("codex", "  Usage", "  Account usage and resets.", "", "› 1. View analytics", "", "  enter open · esc back"))
        self.assertIsNone(nav("codex", "  Usage", "  Buy water", "", "› 1. View analytics", "", "  enter open · esc back"))
        for keys in (["  left/right group · / search · space toggle · esc clear search/close"],
                     ["  left/right group · / search · enter open ·", "  esc clear search/close"]):
            self.assertTrue(nav("codex", "  Configuration", "  Changes save automatically", "", "› Theme   Automatic ›", "", *keys))
        page = ["─"*72, ">", "─"*72, "Models", "Refreshes in 2d 1h 13m", "Keyboard: ↑/↓ Navigate  esc Close", "Gemini Neon · high"]
        later = [row.replace("2d 1h 13m", "59m") for row in page]
        self.assertTrue(nav("agy", *page))
        self.assertEqual(nav("agy", *page), nav("agy", *later))

    def test_the_card_of_a_page_begins_with_what_matters(self):
        rail, tabs = "▔"*44, ["  Settings  Status   Config   Usage", "            Stats"]
        def card(agent, *rows):
            return herdr.page_lines(agent, frame("\n".join(rows), 44))
        narrow = ["", "  Current session · Resets 2:50pm", "  (Europe/Berlin)", "", "  0% used", "",
                  "  Current week (all models) · Resets Jan 5", "  at 5pm (Europe/Berlin)", "  ████▊", "  42% used", "",
                  "  Current week (Fable)", "  7% used", "", "  What's contributing to your usage?"]
        limits = ["5 小时 已用 0%，14:50 重置", "一周 已用 42%，1月5日 17:00 重置", "一周 Fable 已用 7%"]
        self.assertEqual(card("claude", "  Older words", rail, *tabs, *narrow, *["  more"]*30),
                         [*limits, "What's contributing to your usage?", *["more"]*10])
        wide = ["▔"*80, "  Settings  Status   Config   Usage   Stats", "", "  Current session · Resets 12:05am (Europe/Berlin)",
                "  ██▌                12% used", "", "  Esc to cancel"]
        self.assertEqual(card("claude", *wide), ["5 小时 已用 12%，0:05 重置"])
        wide = ["▔"*80, "  Settings  Status   Config   Usage   Stats", "", "  Current session", "  ▌           1% used",
                "  Resets 2:50pm (Europe/Berlin)", "", "  Current week (all models)", "  ██████      42% used",
                "  Resets Jan 5 at 5pm (Europe/Berlin)", "", "  What's contributing to your usage?"]
        self.assertEqual(card("claude", *wide), ["5 小时 已用 1%，14:50 重置", "一周 已用 42%，1月5日 17:00 重置",
                                                 "What's contributing to your usage?"])
        self.assertEqual(card("codex", "  >_ OpenAI Codex", "", "• Older words", "  >_ Session status", "   Overview   Session", "",
                              "  Server:  garden", "", "  ←/→ tabs · c copy all · esc close", "", ""),
                         [">_ Session status", "Overview   Session", "Server:  garden"])
        # Another page, and words that this version does not know, stay as they are.
        self.assertEqual(card("claude", rail, *tabs, "", "  Current session", "  Loading usage…", "", "  esc to close"),
                         ["Current session", "Loading usage…"])
        self.assertEqual(prompts._when("in 3 hours"), "in 3 hours")
        group = ["  Models within this group: Apple, Pear,", "  Plum", "", "  Weekly Limit Remaining", "    [███░] 80.00%",
                 "    Refreshes in 2d", "", "  Five Hour Limit Remaining", "    [████] 100.00%", "    Quota available", ""]
        rows = card("agy", "─"*44, ">", "─"*44, "└ Models & Quota", "  Account: a@example.org", "", "GARDEN MODELS", *group,
                    "FIELD MODELS", *group, "  ↑/↓ scroll · esc close", "Gemini Neon · high")
        self.assertEqual((len(rows), rows[0], rows[7], rows[-1]), (14, "GARDEN MODELS", "FIELD MODELS", "Quota available"))
        self.assertEqual(card("codex", "• Older words", "  Usage", "  Account usage and resets.", "", "› 1. View", "",
                              "  enter open · esc back")[0], "Usage")

    def test_a_question_is_never_a_page_of_its_own(self):
        rail, tabs = "▔"*72, "  Settings  Status   Config   Usage   Stats"
        for rows in (["  " + rail, "  " + tabs, "", "  12% used"],                       # quoted in the conversation
                     [rail, tabs, "", "  12% used", "─"*72, "❯ ", "─"*72, "  ? for shortcuts"],  # above an editor
                     [rail, "  Garden  Trees   Pears", "", "  12% used"]):
            self.assertFalse(prompts.own_page("claude", frame("\n".join(rows), 72)), rows)
        for danger in ("Sign in", "Do you trust this?", "❯ 1. Yes", "1. Allow once", "enter to confirm"):
            view = frame("\n".join([rail, tabs, "", "  12% used", "  " + danger, "  more"]), 72)
            self.assertIsNone(prompts.navigation("claude", None, view), danger)
        for path in (HERE / "prompt_screens/ghostty").glob("*.ansi"):
            raw = path.read_text()
            for agent in ("claude", "codex", "agy"):
                if path.name != "codex-status.ansi":
                    self.assertFalse(prompts.own_page(agent, Screen(herdr.parser_text(raw), raw, 148, 43, False)), path.name)

    def test_a_clipped_interrupt_hint(self):
        claude = ComposerTests().claude
        for end in range(11, 19):
            hint = " · esc to interrupt"[:end] + "…"
            view = claude("⏵⏵ bypass permissions on" + hint)
            self.assertEqual(composer("claude", view), "", hint)
        for hint in (" · esc to cancel", " · esc to c…", " · esc to…", " · esc to …", " · enter to…"):
            self.assertIsNone(composer("claude", claude("⏵⏵ bypass permissions on" + hint)), hint)

    def report_page(self, agent, text):
        if agent == "agy":
            return frame("\n".join(["─"*72, ">", "─"*72, text, "Keyboard: ↑/↓ Navigate  esc Close", "Gemini Neon · high"]))
        if agent == "claude":
            return frame("\n".join(["▔"*72, text, "  ←/→ to switch · esc to close"]))
        return frame("\n".join(["  >_ Report", text, "  ←/→ tabs · esc close"]))

    def test_unfamiliar_command_page(self):
        for agent in self.menus:
            text = "Garden report\n12:31  ⠸  72%\nResults"
            def nav(value):
                view = self.report_page(agent, value)
                return prompts.navigation(agent, parse(agent, view), view, command=True)
            self.assertFalse(prompts.navigation(agent, None, frame(text)))
            self.assertIsNone(prompts.navigation(agent, None, frame(text), command=True))
            self.assertTrue(nav(text))
            self.assertEqual(nav(text), nav("Garden report\n12:32  ⠼  84%\nResults"))
            self.assertEqual(nav(text), nav("Garden report  ⠼ Loading…\nResults"))
            self.assertNotEqual(nav(text), nav("Garden report  ⠼ Loading…\nUpdates"))
            self.assertNotEqual(nav(text), nav("Garden tools\nResults"))
            self.assertNotEqual(nav(text), nav(text.replace("Results", "Another item")))
            self.assertEqual(nav(text), nav("─"*72 + "\nGarden report\n███  60%\nResults"))
            for danger in ("Payment", "Log-in", "Sign in", "Do you trust this?",
                           "Purchase credits", "Password:", "Allow edits", "Permission request",
                           "Grant access", "Confirm", "请授权", "esc to interrupt", "Folder access"):
                self.assertNotEqual(nav(text), nav(text + "\n" + danger), (agent, danger))
            raw = trust_screen(agent)
            ask = Screen(herdr.parser_text(raw), raw, 120, 40, False)
            self.assertIsNone(prompts.navigation(agent, parse(agent, ask), ask, command=True))
        beside = replace(frame("Sign in to continue\nChoose account"), codex_side=True,
                         panel=" Diff       ×    +  ›\n ⠙ Opening…")
        self.assertIsNone(prompts.navigation("codex", None, beside, command=True))

    def test_replaced_report(self):
        from inbox import Inbox
        for agent in self.menus:
            with self.subTest(agent=agent):
                inbox = Inbox(None)
                inbox.live.set()
                p = dict(terminal_id="term_report", pane_id="p", kind=agent, agent_status="idle",
                         unsupported=False, launch_pending=False, completion_seq=None)
                inbox.command(p, "/details")
                stamp = ("same", 1, False)
                inbox.observe(p, None, True, stamp, self.report_page(agent, "Garden report\nResults"))
                self.assertIn("term_report", inbox.pages)
                changed = frame("Garden report\nDelete all files?\n  1. Yes\n  2. No\nenter to confirm · esc to cancel")
                self.assertTrue(looks_open(agent, changed))
                self.assertIsNone(prompts.navigation(agent, None, changed, command=True))
                inbox.observe(dict(p, agent_status="blocked"), None, True, stamp, changed)
                self.assertFalse(inbox.pages)
                self.assertFalse(inbox.menus)

    def test_child_lists(self):
        text = self.views["codex", "model2-open"].text
        menu = parse("codex", frame(text))
        self.assertEqual(menu.state.focus, "4")
        self.assertTrue(menu.prompt["options"][3]["current"])
        for update in ("", "─"*80, "New transcript line\n" + text, self.views["codex", "model2-down"].text,
                       text.rsplit("\n", 1)[0]):
            self.assertFalse(prompts.menu_replaced(menu, frame(text), frame(update)))
        for footer, keys in (("enter default · s session · esc back", ["s"]),
                             ("return choose · x temporary · esc exit", ["x"])):
            child = parse("codex", frame(text.replace("enter session · esc back", footer)))
            self.assertEqual(child.prompt["keys"], keys)
            self.assertEqual(child.base, menu.base)
        for footer in ("enter confirm · esc back", "enter grant · esc cancel",
                       "enter select · tab switch · esc back", "enter select · esc"):
            self.assertIsNone(parse("codex", frame(text.replace("enter session · esc back", footer))))
        for agent, lines in (
                ("claude", ["▔"*80, "  Server actions", "", "  ❯ View tools", "    Restart", "",
                            "  ↑/↓ to navigate · enter to open · esc to go back"]),
                ("agy", ["─"*80, ">", "─"*80, "Server actions", "", "> View tools", "  Restart", "",
                         "Keyboard: ↑/↓ Navigate  enter Open  esc Back", "", "Gemini Neon · high"])):
            view = frame("\n".join(lines))
            self.assertEqual(parse(agent, view).prompt["kind"], "menu")
            confirm = frame(re.sub("open", "confirm", view.text, flags=re.I))
            self.assertIsNone(parse(agent, confirm))
            self.assertFalse(prompts.navigation(agent, None, confirm))
            for danger in ("Request access", "Trust this folder?", "Sign in", "Payment"):
                changed = frame(view.text.replace("Server actions", danger))
                self.assertIsNone(parse(agent, changed))
                self.assertFalse(prompts.navigation(agent, None, changed))
        for title in ("Add a new rule…", "Rewind"):
            page = frame("\n".join(["▔"*80, "  " + title, "", "  enter to continue · esc to cancel"]))
            self.assertTrue(prompts.navigation("claude", None, page))
            self.assertTrue(looks_open("claude", page))
            self.assertIsNone(parse("claude", page))

    def test_picker_action_and_tab(self):
        for agent, command, option, old, new in [
                ("codex", "model2", "5", " session · ", " default · s session · "),
                ("codex", "permissions", "4", "select", "remove"),
                ("agy", "resume", "2", "Select", "Delete"),
                ("claude", "model", "3", "xHigh", "low"),
                ("claude", "model", "3", "save", "delete")]:
            with self.subTest(agent=agent, command=command, new=new):
                first = parse(agent, self.views[agent, command + "-open"])
                down = self.views[agent, command + "-down"]
                enter = first.actions[option][-1]
                self.assertTrue(ready(first, parse(agent, down), enter, None))
                self.assertFalse(ready(first, parse(agent, repaint(down, old, new)), enter, None))
        first = parse("claude", self.views["claude", "permissions-open"])
        down = self.views["claude", "permissions-down"]
        active = "\x1b[0m\x1b[1m\x1b[7m"
        moved = repaint(down, active + " Allow   \x1b[0mAsk   Deny   Auto mode",
                        " Allow   Ask  " + active + " Deny   \x1b[0mAuto mode")
        self.assertEqual(moved.text, down.text)
        deny = parse("claude", moved)
        self.assertNotEqual(deny.prompt["fp"], parse("claude", down).prompt["fp"])
        self.assertFalse(ready(first, deny, first.actions["1"][-1], None))
        reasoning = parse("codex", self.views["codex", "model2-open"])
        child = parse("codex", self.views["codex", "model2-last"])
        self.assertTrue(ready(reasoning, child, reasoning.actions["6"][-1], None))
        cases = json.loads((HERE / "prompt_screens/engine/claude.json").read_bytes())
        original, default = [parse("claude", lab_frame(cases[name], 147, 42))
                             for name in ("wide-1-open", "wide-4-other-model")]
        self.assertTrue(ready(original, default, original.actions["3"][-1], None))
        # Antigravity also changes the slider range for a different model.
        # An unexplained horizontal move on the same range is different.
        source = self.views["agy", "model-open"]
        first = parse("agy", source)
        moved = repaint(repaint(source, "> Gemini Neon", "  Gemini Neon"), "  Gemini Carbon", "> Gemini Carbon")
        self.assertTrue(ready(first, parse("agy", moved), first.actions["2"][-1], None))
        changed = repaint(repaint(moved, "◉", "●"), "○", "◉")
        self.assertFalse(ready(first, parse("agy", changed), first.actions["2"][-1], None))

    def test_two_active_panels(self):
        for agent, name, start in (("claude", "claude-bash", 14), ("agy", "agy-command", 25),
                                   ("codex", "codex-edit", 22)):
            lower = REAL[name].ansi.splitlines()[start:]
            self.assertIsNotNone(parse(agent, lab_frame(lower, 120, 90)))
            higher = self.views[agent, "model-open"].ansi.rstrip().splitlines()
            stacked = lab_frame(higher + lower, 148, 90)
            with self.subTest(agent=agent):
                self.assertTrue(looks_open(agent, stacked))
                self.assertIsNone(parse(agent, stacked))

    def test_command_window(self):
        from inbox import Inbox
        p = dict(terminal_id="term_demo", pane_id="p", kind="agy", agent_status="idle",
                 unsupported=False, launch_pending=False, completion_seq=None)
        view = self.views["agy", "model-open"]
        menu = parse("agy", view)
        for delay, expected in ((7.99, "idle"), (8.01, "needs_you")):
            inbox = Inbox(None)
            inbox.live.set()
            with patch("inbox.time.monotonic", return_value=100):
                inbox.command(p, "/model")
            with patch("inbox.time.monotonic", return_value=100 + delay):
                inbox.observe(p, menu, True, ("appearance", 1, False), view)
            self.assertEqual(inbox.state(p), expected)

        inbox.command(p, "/plugins")
        def show(text):
            inbox.observe(p, None, False, ("same", 1, False), self.report_page("agy", text))
            return inbox.pages.get(p["terminal_id"])
        token = show("Plugins\nLoading…")
        self.assertTrue(token)
        with patch("inbox.time.monotonic", return_value=10**12):
            self.assertEqual(show("Plugins\nLoading… 24%"), token)
            for change in (dict(completion_seq=5), dict(agent_status="working"), dict(pane_id="other")):
                self.assertFalse(inbox.command_active(dict(p, **change)))
            self.assertIsNone(show("Plugins\nLogin? 24%"))
        inbox.command(p, "/other")
        self.assertNotEqual(show("Plugins\nLoading…"), token)
        inbox.observe(p, None, False, ("gone", 2, False), self.views["agy", "model-typed"])
        self.assertIsNone(show("Plugins\nLoading…"))

    def test_page_identity(self):
        from inbox import Inbox
        raw = prompts.unfill((HERE / "prompt_screens/ghostty/codex-status.ansi").read_text())
        for agent, view in (("codex", Screen(herdr.parser_text(raw), raw, 148, 43, False)),
                            ("claude", self.views["claude", "help-open"]),
                            ("agy", self.views["agy", "usage-open"])):
            with self.subTest(agent=agent):
                ident = prompts.navigation(agent, None, view)
                self.assertTrue(ident)
                inbox = Inbox(None)
                inbox.live.set()
                p = dict(terminal_id="term_page", kind=agent, pane_id="page", agent_status="idle",
                         unsupported=False, launch_pending=False, completion_seq=None)
                # Opened at the Mac, or forgotten: what it is can be seen, and it asks for nothing.
                inbox.observe(p, None, True, ("before", 1, False), view)
                self.assertTrue(inbox.pages)
                self.assertEqual(inbox.state(p), "idle")
                inbox.command(p, "/status")
                owned = prompts.navigation(agent, None, view, command=True)
                seen = set()
                for n in range(3):
                    lines = view.ansi.splitlines()
                    lines.insert(-3, f"  {n}:02   ⠸  {n}%")
                    raw = "\n".join(lines)
                    updated = replace(view, text=herdr.parser_text(raw), ansi=raw, rows=len(lines))
                    self.assertEqual(prompts.navigation(agent, None, updated), ident)
                    inbox.observe(p, None, True, ("page_id", n, False), updated)
                    token, panel = inbox.pages["term_page"]
                    self.assertEqual(panel, owned)
                    seen.add(token)
                self.assertEqual(len(seen), 1)
                raw = trust_screen(agent)
                ask = Screen(herdr.parser_text(raw), raw, 120, 40, False)
                inbox.observe(p, parse(agent, ask), True, ("next", 5, False), ask)
                self.assertFalse(inbox.pages)

    def test_existing_screens_never_fall_back_to_menu(self):
        examples = [*SCREENS.values(), *LAB.values(), *REAL.values()]
        for name in ("commands", "writein"):
            examples.extend(input_screen(data) for _, data in inputs(name))
        for path in (HERE / "prompt_screens/ghostty").glob("*.ansi"):
            if path.name == "codex-status.ansi":
                continue    # a page that Esc may close, see test_codex_pages_and_side_pane
            raw = path.read_text()
            examples.append(Screen(herdr.parser_text(raw), raw, 148, 43, False))
        for path in (HERE / "prompt_screens/plans").glob("*.json"):
            examples.append(captured(path))
        for path in (HERE / "prompt_screens/startup").glob("*.json"):
            for entry in json.loads(path.read_text()):
                raw = entry["ansi"]
                examples.append(Screen(herdr.parser_text(raw), raw, 120, 40, False))
        for agent in self.menus:
            examples.extend(input_screen(data) for _, data in inputs(agent))
            for selected in (1, 2):
                raw = trust_screen(agent, selected=selected)
                examples.append(Screen(herdr.parser_text(raw), raw, 120, 40, False))
        for agent in self.menus:
            for i, view in enumerate(examples):
                parsed = parse(agent, view)
                self.assertFalse(parsed and parsed.prompt["kind"] == "menu", (agent, i))
                self.assertFalse(prompts.navigation(agent, parsed, view), (agent, i))
                self.assertIsNone(prompts._picker(agent, view.text.rstrip().splitlines()), (agent, i))

    def test_model_escape_only(self):
        for agent, title in prompts.MODEL_TITLES.items():
            text = self.views[agent, "model-open"].text
            odd = text.replace(prompts._MARKER[agent] + " ", "  ")
            self.assertIsNone(parse(agent, frame(odd)))
            self.assertEqual(prompts.model_panel(agent, frame(odd))[0], title)
            self.assertIsNone(prompts.model_panel(agent, replace(frame(odd), scrolled=True)))
            for unsafe in (odd.replace(title, "Other list"), odd.replace("esc ", "tab "),
                           trust_screen(agent), *(odd.replace(title, title + "\n  1. " + question)
                           for question in ("Trust this folder?", "Allow once", "Sign in", "Payment"))):
                self.assertIsNone(prompts.model_panel(agent, frame(unsafe)), agent)

    def test_safety_and_shape(self):
        for agent, title in (("claude", "Select model"), ("agy", "Switch Model"),
                             ("codex", "Select Model and Effort")):
            text = self.views[agent, "model-open"].text
            self.assertEqual(parse(agent, frame(text.replace(title, "Garden varieties"))).prompt["kind"], "menu")
            for danger in ("Trust this workspace", "Log-in", "Sign in to continue", "Payment",
                           "Purchase credits", "Allow edits", "Grant access", "Password:",
                           "Approve command", "Do you want to continue?", "授权", "确认支付", "是否允许",
                           "Folder permissions", "Permission request", "confirm_payment", "Request access"):
                changed = frame(text.replace(title, danger))
                self.assertIsNone(parse(agent, changed), (agent, danger))
                self.assertFalse(prompts.navigation(agent, None, changed), (agent, danger))
            for bad in (text.replace("enter ", "other "), text.replace("esc ", "other "),
                        text.replace(prompts._MARKER[agent] + " ", "  ")):
                self.assertIsNone(parse(agent, frame(bad)))
        view = self.views["agy", "usage-typed"]
        for other in ("/use", "/usage-now", "/usage arg", "/Usage"):
            raw = view.ansi.replace("> /usage ", "> " + other + " ")
            self.assertNotEqual(raw, view.ansi)
            self.assertFalse(holds("agy", replace(view, ansi=raw, text=herdr.parser_text(raw)), "/usage"))
        config = self.views["agy", "settings-typed"]
        raw = config.ansi.replace("(settings)", "(settings2)")
        self.assertFalse(holds("agy", replace(config, ansi=raw, text=herdr.parser_text(raw)), "/settings"))
        # The word No inside a conversation title is not a second decision button.
        text = self.views["agy", "resume-open"].text.replace("Garden 23", "A trip. No maps")
        self.assertEqual(parse("agy", frame(text)).prompt["kind"], "menu")

    def test_scrolling(self):
        def window(first, focus, count=4, change=None):
            rows = ["  Select a fruit", "", "↑"]
            for n in range(first, first+count):
                rows.append(("› " if n == focus else "  ") + f"{n}. Apple {change if n == 7 and change else n}")
            return parse("codex", frame("\n".join([*rows, "↓", "  enter select · esc back"])))
        first = window(5, 5)
        down, again, enter = first.actions["3"]
        self.assertTrue(ready(first, window(6, 6), again, None))
        self.assertTrue(ready(first, window(7, 7), enter, None))
        self.assertFalse(ready(first, window(7, 7, change="orange"), enter, None))
        self.assertFalse(ready(first, window(8, 8), enter, None))
        self.assertFalse(ready(first, window(5, 6), enter, None))
        long = window(1, 46, count=50)
        self.assertEqual(len(long.prompt["options"]), 40)
        self.assertTrue(long.prompt["more"])
        self.assertEqual(long.actions["40"][0].keys, ["enter"])

    def test_override_and_redaction(self):
        old = frame("foo\nEnter a message\n-> \x1b[7m \x1b[0m")
        # For evidence tests use an actual screen derived from its ANSI.
        old = replace(old, text=herdr.parser_text(old.ansi))
        self.assertTrue(prompts.paste_seen("claude", old, frame("foo\nEnter a message\n-> draft"), "draft"))
        self.assertTrue(prompts.paste_seen("claude", old, frame("foo\nEnter a message\n-> [collapsed]"), "long text"))
        self.assertFalse(prompts.paste_seen("claude", old, frame("changed\nEnter a message\n->  "), "draft"))
        self.assertFalse(prompts.paste_seen("claude", old, old, "foo"))
        for line in ("Password:", "[sudo] password for me:", "Trust this folder?", "请输入密码", "Sign in"):
            self.assertFalse(prompts.safe_to_paste("codex", frame("Title\n" + line + "\n› ")))
        for agent in self.menus:
            self.assertFalse(prompts.safe_to_paste(agent, self.views[agent, "model-open"]))
        raw = "x\n" * 20 + "\x1b[8mhidden\x1b[0m\nsk-" + "x" * 24 + "\n----" + "-BEGIN RSA PRIVATE KEY-----\nprivate data"
        seen = herdr.screen_lines(frame(raw))
        self.assertEqual(len(seen), 14)
        self.assertNotRegex(" ".join(seen), "hidden|sk-|private|\x1b")

    def test_joined_chip(self):
        for agent in self.menus:
            data = dict(inputs(agent))["longlines"]
            chip = data["field"]
            rows = [s.replace(chip, "hello" + chip) for s in data["ansi"]]
            view = lab_frame(rows, data["cols"], data["rows"])
            original = unpack(data["paste"])
            self.assertTrue(prompts.joined(agent, view, "hello", original), agent)
            self.assertFalse(prompts.joined(agent, view, "changed", original))
            self.assertFalse(prompts.joined(agent, view, "hello", original + "\nmore"))
            self.assertFalse(prompts.joined(agent, input_screen(data), "hello", original))

    def test_wrap_properties(self):
        for agent in self.menus:
            newline = input_screen(dict(inputs(agent))["newline"])
            self.assertTrue(holds(agent, newline, "first\nsecond"))
            self.assertFalse(holds(agent, newline, "firstsecond"))
            self.assertFalse(holds(agent, newline, "first second"))
        rng = random.Random(95273061)
        units = ["微", "风", " 云", "orchard", "code/", "L-", " tree", "🌹", "🌻", "👩‍💻",
                 "!", "？", "……", "「", "」", "。", "，", ",", ".", ":", "(", ")", "想一想"]
        for agent in self.menus:
            for width in range(40, 201):
                tokens = [rng.choice(units) for _ in range(rng.randrange(60, 160))]
                text = "头" + "".join(tokens) + "尾"
                rows = []
                row = ""
                for unit in ["头", *tokens, "尾"]:
                    if prompts._input_width(row + unit) > width - rng.randint(3, 8):
                        rows.append(row)
                        row = ""
                        if agent == "codex":
                            unit = unit.lstrip(" ")
                    row += unit
                rows.append(row)
                # Claude sometimes paints to the edge, Codex removes
                # blanks and agy can carry the space to the next row.
                if agent == "claude":
                    for i, part in enumerate(rows[:-1]):
                        rows[i] += " " * max(0, width-4-prompts._input_width(part))
                rail = "\x1b[2m" + "─"*width + "\x1b[0m"
                rows = [("  " if i else prompts._MARKER[agent] + ("\xa0" if agent == "claude" else " ")) + s
                        for i, s in enumerate(rows)]
                if agent == "claude":
                    rows[-1] += "\x1b[7m \x1b[0m"
                status = dict(claude="  ? for shortcuts", codex="  GPT-6.3 high · ~",
                              agy="Gemini Neon · high")[agent]
                view = lab_frame([rail, *rows, rail, status], width, len(rows)+3)
                with self.subTest(agent=agent, width=width):
                    self.assertTrue(holds(agent, view, text))
                    for other in (text.replace("头", "别"), text[1:], text + " extra", text[:-1],
                                  text[-1] + text[1:-1] + text[0]):
                        self.assertFalse(holds(agent, view, other))


class EditorChrome(unittest.TestCase):
    """Keyboard ownership must survive a repaint of unrelated status items."""

    def editor(self, agent, *footer, text="", above=(), width=119, usage=""):
        marker = {"claude": "❯\xa0", "agy": "> ", "codex": "› "}[agent]
        cursor = "\x1b[7m \x1b[0m" if agent == "claude" else ""
        top = "─" * width
        bottom = "─" * (width - prompts._input_width(usage)) + usage
        rows = [*above, "\x1b[2m" + top + "\x1b[0m", marker + text.replace("\n", "\n  ") + cursor,
                "\x1b[2m" + bottom + "\x1b[0m", *footer]
        return lab_frame(rows, width, len("\n".join(rows).split("\n")))

    def free(self, agent, view, value=""):
        self.assertEqual(composer(agent, view), value)
        self.assertTrue(clear(agent, view))
        self.assertFalse(looks_open(agent, view))
        self.assertEqual(prompts.draft(agent, view), value)
        if value:
            self.assertTrue(holds(agent, view, value))

    def taken(self, agent, view):
        self.assertIsNone(composer(agent, view))
        self.assertFalse(clear(agent, view))
        self.assertFalse(holds(agent, view, "hello"))
        self.assertTrue(looks_open(agent, view))
        self.assertFalse(prompts.safe_to_paste(agent, view))

    def test_claude_status(self):
        mode = "⏵⏵ bypass permissions on"
        for hint in ("/goal active", "/goal paused", "/rc active", "/rc failed", "account memory: off",
                     "memory paused", "MR !23", "◆ release? · /tmp/a", "fast mode (cooling down)",
                     "account memory: read-only", "← 3 agents (2 waiting for input)", "-- INSERT --",
                     "enter to interrupt and send · ctrl+x then enter to queue",
                     "ctrl+b ctrl+b to run in background · alt+p to toggle thinking"):
            for status in (hint, mode + " · " + hint, "? for shortcuts · " + hint):
                with self.subTest(status=status):
                    self.free("claude", self.editor("claude", status))
        for line in ("/tmp/工作树 · main", "Are the tests ready?", "文档？", "custom · alt+o to open",
                     "Build 1 to 5", "Esc", "Press ctrl+x y to detach", "Enter", "new shortcut · tab to inspect"):
            rows = (line, mode + "       wrong model?     Esc again to clear", "        What's next?",
                    "workflow · ▰▰▱ · 3 agents · 7s", "Using another model until you pick one with /model")
            self.free("claude", self.editor("claude", *rows, text="hello"), "hello")
        self.free("claude", self.editor("claude", mode + " · ← 1 agent    ● high · /effort"))
        for hint in ("Press up to edit queued messages, Enter to send them now", "Try a different task",
                     "How does this work?", "You can start typing — messages send once the session is ready"):
            dim = "\x1b[2m" + hint + "\x1b[0m"
            view = ComposerTests().claude(mode, field="❯\xa0" + dim, cursor=False)
            view = replace(view, text=herdr.parser_text(view.ansi), focused=False)
            self.free("claude", view)
            self.free("claude", repaint(view, "\x1b[2m", "\x1b[0;2m"))
            self.assertFalse(holds("claude", view, hint))
            self.free("claude", repaint(view, dim, hint), hint)
            self.assertEqual(prompts.draft("claude", repaint(view, dim, "own " + dim)), "own " + hint)

    def test_agy_status(self):
        for status in (("? for shortcuts",), ("Gemini Flash",), ("Orchestrator (Argon)",),
                       ("Custom model",), ("Claude Haiku 5.5",), ("GPT-6.3",), ("New model · extra-low",),
                       ("esc to cancel      accept-edits · Gemini Neon · high · ⚑ 1 needs you · alt+[ agents",),
                       ("1 subagent · /agents     2 tasks · /tasks", "Gemini Neon · high", "1 artifact generated"),
                       ("AI: 38 (/credits to add more)", "Quota available · 40% (3h)", "Gemini 4 Argon"),
                       ("-- INSERT -- · Sandbox Mode · My Space · shared", "Orchestrator · Default (Gemini Pro)"),
                       ("Press ctrl+r to review pending artifacts…", "   ? for shortcuts        Gemini…"),
                       ("press esc again to search in the conversation", "? for shortcuts"),
                       ("Shared room: press Esc again within 8s to stop the active turn for all controllers.",
                        "Press ctrl+c or ctrl+d twice to exit.", "Press up to edit queued messages"),
                       ("⚠ Statusline error: no data", "accept-edits · Gemini Flash"),
                       ("  ╭──────────╮", "  │ 自选 🌾  │", "  ╰──────────╯")):
            with self.subTest(status=status):
                self.free("agy", self.editor("agy", *status))
        for usage in (" ctx 42% ─", " ctx 42% · Quota 75% (1h) ───", " ctx 42%"):
            view = self.editor("agy", "Gemini Flash", text="hello", usage=usage)
            self.free("agy", view, "hello")
            self.assertIsNone(composer("agy", repaint(view, usage, usage + "─")))
        for mode in ("auto", "accept-edits", "plan"):
            view = self.editor("agy", mode + " · Gemini Neon · high", text="hello")
            self.free("agy", replace(view, ansi=""), "hello")
        for status in ("Delta X".rjust(119), "⚡ 工程 · 3m", "press esc again to browse or rewind",
                       "Press ctrl+r to review pending artifacts…", "Press ctrl+c or ctrl+d twice to exit."):
            self.free("agy", self.editor("agy", "\x1b[2m" + status + "\x1b[0m"))
        self.taken("agy", self.editor("agy", "Gemini Flash", usage=" ctx 42%  enter select ─"))
        stacked = self.editor("agy", "2 tasks · /tasks", "Gemini Flash", "AI: 42", text="/tmp/report")
        self.assertTrue(holds("agy", stacked, "/tmp/report"))
        self.assertFalse(holds("agy", stacked, "/tmp"))

    def test_agy_accept_edits_approval(self):
        # agy 1.6.5, isolated lab, 119 columns. Only the command text is changed.
        panel = ["Command", "─" * 119, "", "Requesting permission for:", "   sleep 9", "",
                 "Run this command?", "> 1. Yes, run command",
                 "  2. Yes, and always allow in this conversation for commands that start with 'sleep'",
                 "  3. Yes, and always allow for commands that start with 'sleep' (Persist to settings.json)",
                 "  4. No, cancel", "", "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command"]
        for mode in ("accept-edits", "plan", "auto"):
            right = mode + " · Gemini Neon · high · ⚑ 1 needs you · alt+[ agents"
            status = "esc to cancel".ljust(119 - len(right)) + right
            view = lab_frame([*panel, status], 119, 40)
            self.taken("agy", view)
            parsed = parse("agy", view)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed.prompt["detail"], "sleep 9")
            self.assertEqual([o["role"] for o in parsed.prompt["options"]],
                             ["accept", "accept_more", "accept_more", "reject"])
            self.assertEqual(parsed.actions, {k: [Step(text=k)] for k in "1234"})
            for bad in (panel[:-1], panel[1:], panel[:7] + panel[8:], panel + ["enter to accept"]):
                self.assertIsNone(parse("agy", lab_frame([*bad, status], 119, 40)))

    def test_agy_edit_outside_of_the_workspace(self):
        # agy 1.6.5, isolated lab, 119 columns. In accept-edits mode an edit elsewhere
        # still asks, without the hint for shift+tab.
        top = ["Pending edit", "─" * 119, "", "/Users/me/notes/y2  +1", "  1     hello", "  2  +  world 你好",
               "Reason: outside workspace"]
        rest = ["", "Accept this file edit?", "> 1. Yes, accept this change",
                "  2. Yes, and always allow non-workspace access", "  3. No, reject this change", "",
                "  ↑/↓ Navigate · f full diff"]
        right = "accept-edits · Gemini Neon · high · ⚑ 1 needs you · alt+[ agents"
        status = "esc to cancel".ljust(119 - len(right)) + right
        for hint in ([], ["", "shift+tab to auto-approve file edits"]):
            parsed = parse("agy", lab_frame([*top, *hint, *rest, status], 119, 40))
            self.assertIsNotNone(parsed)
            self.assertEqual((parsed.prompt["detail"], [o["role"] for o in parsed.prompt["options"]]),
                             ("/Users/me/notes/y2", ["accept", "accept_more", "reject"]))
            self.assertIn("+world 你好", parsed.prompt["diff"])
            self.assertIn("outside workspace", parsed.prompt["note"])
        for bad in (top[:5] + top[6:], [top[0], *top[2:]]):  # the counted line, the rule
            self.assertIsNone(parse("agy", lab_frame([*bad, *rest, status], 119, 40)))

    def test_agy_media(self):
        collapsed = "▸ 📎 1 media attached (a (copy).png, 11 KB)  (alt+o to expand)"
        expanded = "▾ 📎 2 media attached  (ctrl+o to collapse)"
        files = ["  [attachment: one.png]", "  [attachment: two.png · 3 KB]"]
        for above, count in (([collapsed], 1), ([expanded, *files], 2), ([expanded, *files, "older"], 0)):
            view = self.editor("agy", "accept-edits · Gemini Flash", above=above, text="hello")
            with self.subTest(count=count):
                self.assertEqual(prompts.agy_media(view), count)
                self.assertEqual(composer("agy", view), "hello")
                self.assertTrue(holds("agy", view, "hello"))
                if count:
                    self.assertEqual(prompts.draft("agy", view), f"已附加 {count} 个文件\nhello")
        for above in ([expanded, files[0]], files, [expanded], [collapsed, *files]):
            view = self.editor("agy", "Gemini Flash", above=above)
            self.assertIsNone(prompts.agy_media(view))
            self.assertIsNone(composer("agy", view))

    def test_codex_streaming_narrow_and_padded(self):
        helper = ComposerTests()
        for status, text, width in [(("  GPT-6.3 Astra low · /tmp/project", "  tab to queue message · esc to interrupt"),
                                     "hello", 119),
                                    (("  GPT-6.3 Astra low · /tmp/project/subdir/", "  another/subdir · A conversation with a",
                                      "  long title", "  ← for agents     ⚠ 1 warning · f2 to view"), "hello", 44),
                                    (("  tab to queue",), "\n".join(f"line {i}" for i in range(40)), 120)]:
            raw, plain = helper.filled(*text.split("\n"), width=width, status=status,
                                       above=("a streaming response without a gap",))
            for cols in (width, 119, 120):
                with self.subTest(width=width, cols=cols):
                    self.free("codex", Screen(plain, prompts.unfill(raw), cols, 60, False), text)
        text = "\n".join("第%d行 🌿" % i for i in range(40)).ljust(1001)
        chip = "\x1b[38;5;6m[Pasted Content 1001 chars]\x1b[0m"
        raw, plain = helper.filled(chip + helper.GROUND, width=119,
                                   status=("  GPT-6.3 Astra low", "  tab to queue message · esc to interrupt"))
        view = Screen(plain, prompts.unfill(raw), 120, 40, False)
        self.assertTrue(holds("codex", view, text))
        for other in (text.rstrip(), text[:-1], text + " ", text.encode().hex()):
            self.assertFalse(holds("codex", view, other))

    def test_codex_override_needs_main_field(self):
        for answer in ("\n" + "  A lengthy prompt. A lengthy prompt.\n" * 5 + "  visible answer",
                       "\n  2 of\n  Secon\n  d\n  › x\n  ente…\n  ⌃]…"):
            before = frame(answer, 40)
            self.assertFalse(prompts.safe_to_paste("codex", before))
            self.assertFalse(prompts.paste_seen("codex", before, frame(answer + "z", 40), "z"))
        for action in ("resume", "fork", "restore"):
            for esc in ("new", "exit", "clear"):
                before = frame(f"  Type to search\n  › First\n    Second\n enter {action}   esc {esc}   ⌃c quit\n"
                               " ⌃o dense   ⌃t preview   ↑/↓ browse", 38)
                self.assertTrue(prompts.page("codex", before))
                self.assertIsNone(prompts.navigation("codex", None, before))
                self.assertIsNone(prompts.navigation("codex", None, before, command=True))
                self.assertFalse(prompts.safe_to_paste("codex", before))
                self.assertFalse(prompts.paste_seen("codex", before, repaint(before, "Second", "match"), "match"))
        empty = self.editor("codex", "? for shortcuts")
        self.assertFalse(prompts.paste_seen("codex", empty, self.editor("codex", "? for shortcuts", above=("z",)), "z"))
        new = self.editor("codex", "? for shortcuts", text="hello")
        self.assertTrue(prompts.paste_seen("codex", empty, new, "hello"))
        first = self.editor("codex", "? for shortcuts", text="[Image #1]")
        for gap in ("", " "):
            pair = self.editor("codex", "? for shortcuts", text="[Image #1]" + gap + "[Image #2]")
            self.assertTrue(prompts.paste_seen("codex", first, pair, "[Image #2]"))
            self.assertFalse(prompts.paste_seen("codex", first, pair, "[Image #1]"))
        self.assertFalse(prompts.paste_seen("codex", new, self.editor("codex", "? for shortcuts",
                                                                   text="hello z"), "z"))
        self.assertFalse(prompts.paste_seen("codex", replace(empty, codex_side=True), new, "hello"))
        folded = self.editor("codex", "? for shortcuts",
                             above=("• Queued follow-up inputs", "  ? 1 question · 3s", "    ⇧← to answer"))
        self.assertEqual(composer("codex", folded), "")
        self.assertTrue(looks_open("codex", folded))
        self.assertFalse(clear("codex", folded))
        self.assertFalse(prompts.paste_seen("codex", folded, new, "hello"))
        for rows, text in (("a", "\n".join(str(i) for i in range(40))),
                           ("> local\n> first\n> last", "> local\nfirst\nlast"), ("[Image #1]", "/tmp/demo.png")):
            self.assertFalse(holds("codex", self.editor("codex", "? for shortcuts", text=rows), text))
        self.assertFalse(prompts.joined("codex", self.editor("codex", "? for shortcuts",
                                                           text="> local\n> first\n> last"), "> local", "\nfirst\nlast"))
        short = self.editor("codex", "? for shortcuts", width=70, text="文"*33 + "\n" + "文")
        self.assertTrue(holds("codex", replace(short, cols=80), "文"*34))
        self.assertFalse(holds("codex", self.editor("codex", "? for shortcuts", width=80,
                                                  text="文"*33 + "\n" + "文"), "文"*34))

    def test_codex_braille_and_insert_only(self):
        for dot in "⠁⠂⠄⠈⠐⠠⡀⢀⣿":
            for text in (dot, "hello" + dot):
                raw, plain = ComposerTests().filled(text)
                view = Screen(plain, prompts.unfill(raw), 60, 12, False)
                self.free("codex", view, text)
                self.assertFalse(holds("codex", view, "hello"))
            hint = "\x1b[2mAsk Codex to do anything\x1b[0m" + ComposerTests.GROUND
            raw, plain = ComposerTests().filled(hint, dot)
            view = Screen(plain, prompts.unfill(raw), 60, 12, False)
            self.assertNotEqual(composer("codex", view), "")
            self.assertIn(dot, view.text)
        for value, popup in (("$stat", "enter insert · esc close"),
                             ("finish with $", "enter insert · esc close"),
                             ("@demo", "enter/tab insert · esc close · ↑/↓ select · ←/→ filter")):
            view = self.editor("codex", "  GPT-test default", text=value, above=("  Mentions", "› demo", "", popup))
            self.taken("codex", view)
            self.assertFalse(holds("codex", view, value))
        for width in range(40, 201):
            model = "  GPT-test default · /" + "x" * (width - 24)
            for key in "/?":
                view = self.editor("codex", model, "  \x1b[38;5;6m" + key + "\x1b[0m", width=width)
                self.assertIsNone(composer("codex", view))
                self.assertFalse(prompts.safe_to_paste("codex", view))

    def test_codex_native_hints(self):
        for status in ("esc esc to edit previous message", "⌃c again to quit", "Luna Reserve default · /tmp/project",
                       "100% context left", "1.5K used", "Plan mode (⇧tab to cycle)", "∞ Sleeping", "∞ Persistent",
                       "Persistent (2m)", "Goal paused (/goal resume)", "Pursuing goal (2m)", "Goal achieved",
                       "IDE", "IDE context", "INSERT", "⚠ 3 warnings · f2 to view", "esc latest",
                       "enter/esc latest · ? shortcuts", "enter/esc latest", "New activity · enter/esc latest · ? shortcuts",
                       "Context 24% left", "Context 90% used", "6K window", "1M in", "4.2K out",
                       "profile: run", "provider: example", "PR #14", "No changes", "+24 -0", "5.2 credits",
                       "Daybreak off", "raw output", "Main [default]", "ctrl+/ for side", "Side starting...",
                       "+ react to latest", "Tasks 2/5", "5h 90% left", "Weekly 89% left", "~$0.12", "0.180.0",
                       "Read Only", "Workspace", "Full Access", "Custom permissions", "Permissions unknown",
                       "Approve for me", "Ask for approval", "Approval mode unknown", "Standard", "ultrafast",
                       "Copied selection to clipboard", "Copy failed: no clipboard", "Try pasting.",
                       "Message received. Ignored one interrupt.", "Replay from /usage", "Watch later from /usage",
                       "New activity", "Earlier messages available.", "Loading earlier messages…", "Retry history: ⌥<"):
            with self.subTest(status=status):
                view = self.editor("codex", status.rjust(72), text="hello")
                self.free("codex", repaint(view, "› ", "» "), "hello")
        for width in range(40, 201):
            hint = "tab to queue" + (" message" if width >= 42 else "") + " · esc to interrupt"
            view = self.editor("codex", hint, width=width, text="hello")
            self.assertTrue(holds("codex", view, "hello"))
            self.assertFalse(looks_open("codex", view))
        for width in (12, 26):
            hint = "Ask Codex to do anything"[:width-3]
            view = self.editor("codex", "  ? for shortcuts", text="\x1b[2m" + hint + "\x1b[0m", width=width)
            self.free("codex", view)
            self.free("codex", repaint(view, "\x1b[2m" + hint + "\x1b[0m", hint), hint)
        for ending in ("Shell mode · Plan mode", "tab to queue message · Shell mode · esc to interrupt"):
            view = repaint(self.editor("codex", ending, text="ls"), "› ", "! ")
            self.assertTrue(holds("codex", view, "!ls"))
            self.assertIsNone(composer("codex", view))
        # Native model, path, branch, host and title are user-defined strings.
        for text in ("Mercury", "workstation", "branch/dev", "/tmp/project", "看不懂的标题？"):
            status = "  \x1b[0m\x1b[38;2;171;223;167m" + text + "\x1b[0m"
            self.free("codex", self.painted([], [], ["› hello"], [status], "↑ Loading…"), "hello")
            self.free("codex", self.editor("codex", status))
        self.assertIsNone(composer("codex", self.editor("codex", "unknown widget")))

    def test_cut_controls(self):
        for agent in ("claude", "agy", "codex"):
            for key in ("Enter", "Esc", "7", "x"):
                view = self.editor(agent, "? for shortcuts", "pending · " + key, "  to dismiss")
                with self.subTest(key=key, agent=agent):
                    self.taken(agent, view)
        for query in ("\x1b[0m  \x1b[38;5;6m?needle", "  \x1b[1;38;5;6m/", "  \x1b[0;36m?"):
            with self.subTest(query=query):
                self.taken("codex", self.editor("codex", "  GPT-test", query))
        for popup in ("enter/tab ins…", "enter/tab ins", "  enter ins…", "↑/↓ select · ←/→ filt…",
                      "› status   [Skill]", "› editor   [Plugin]   description", "  Type to search mentions"):
            with self.subTest(popup=popup):
                self.taken("codex", self.editor("codex", "  GPT-test", above=(popup,), text="$stat"))
        for control in ("esc to st…", "esc to stop", "↓ to return to team lead"):
            self.assertTrue(prompts.elsewhere("claude", self.editor("claude", "? for shortcuts", control)))
        for text in ("hello", ""):
            view = replace(self.editor("codex", "  ? for shortcuts", text=text), codex_side=True)
            self.assertIsNone(composer("codex", view))
            self.assertFalse(holds("codex", view, text))

    def test_codex_voice(self):
        for line in (" voice ◌ connecting            /voice stop",
                     " voice ● listening   f9 mute   /voice stop", " voice ◌ muted   f9 unmute   /voice stop"):
            for meters in ([], ["   mic ▁▁██  codex ▁▄▇▇"]):
                voice = [line, *meters, ""]
                view = self.painted([], voice, ["› hello"], ["  ? for shortcuts"], "remark")
                self.free("codex", view, "hello")
                for broken in (voice[:-1], [" voice ● listening", ""], [line, "lost text", ""]):
                    self.assertIsNone(composer("codex", self.painted([], broken, ["› hello"],
                                                                  ["  ? for shortcuts"], "remark")))

    def test_codex_scrolled_up(self):
        frames = json.loads((HERE / "prompt_screens/scrolled-codex.json").read_text())

        def shown(rows):
            with patch.object(herdr, "read", return_value=dict(text="\n".join(rows))):
                return herdr.screen(dict(kind="codex", rect=dict(width=119, height=40)))

        for name, draft in (("rest", ""), ("up", ""), ("draft", "draft")):
            with self.subTest(name=name):
                view = shown(frames[name])
                self.assertEqual(composer("codex", view), draft)
                self.assertFalse(prompts.looks_open("codex", view))
                self.assertFalse(prompts.browsing("codex", view))
        view = shown(frames["browse"])
        self.assertTrue(prompts.looks_open("codex", view))   # its keys are not the editor's
        for footer in ("Browsing transcript · ↑↓/jk scroll · ←→/hl prompts · ⌃t details · ↵ rewind · esc back    Plan mode",
                       "Browsing · ↑↓/jk scroll · ←→/hl prompts · ↵ rewind · esc back", "Browsing · ↑↓/jk ←→/hl · ↵ rewind · esc",
                       "Browsing · ↵ rewind · esc back", "Browsing · esc back", "Browsing · esc", "Browsing"):
            with self.subTest(footer=footer):
                rows = frames["browse"][:-1] + ["  " + footer]
                self.assertTrue(prompts.browsing("codex", shown(rows)))
                self.assertFalse(prompts.browsing("claude", shown(rows)))
        for footer in ("Browsing transcript · enter delete", "enter confirm · esc skip", "Browsing files · y allow", ""):
            with self.subTest(footer=footer):
                rows = frames["browse"][:-1] + ["  " + footer] if footer else ["  Yes"]
                self.assertFalse(prompts.browsing("codex", shown(rows)))

    def test_keyboard_owners(self):
        hints = {
            "claude": ("⏸ manual mode on", ["-- VISUAL LINE --", "esc to sto…", "resume subagent",
                                          "return to team lead", "tap to send", "listening…", "◯ main"]),
            "agy": ("Gemini Neon · high", ["-- V-LINE --", "Read-only · type follow-up + Enter · Esc to search",
                                          "Keyboard: ↑/↓ Navigate  enter Open  esc Close", "Recording…"]),
            "codex": ("GPT-6.3 Astra low", ["NORMAL", "REPLACE", "Side from main thread · ⌃/ to switch",
                                           "Browsing transcript · ↑↓/jk scroll", "Find: example", "Paste pending.",
                                           "child-0 [worker]", "Ctrl+X waiting for chord", "⌃r reconnect · ⌃c quit",
                                           "Side 2/3 · from parent (test)", "Side 1/2 from main", "⎇ · `root/a`",
                                           "child [reviewer]", "Agent", "Side 2/3 from par…"]),
        }
        for agent, (status, cases) in hints.items():
            for danger in cases + ["-- NORMAL --", "-- VISUAL --", "enter to reparent", "Esc to jump",
                                   "press k to inspect", "4 to retry", "x to delete", "Enter to…", "Esc to…",
                                   "x: inspect", "5 · choose", "[k] retry", "k inspect", "3 approve", "j/k move",
                                   "-- NORMA…", "-- VISUA…", "Dictating…", "Recording · esc to finish",
                                   "↑/↓ Navig…", "en\u200dter to send elsewhere",
                                   "reverse-i-search: term", "1. Yes", "↑/↓ Navigate · tab Amend"]:
                for footer in ((status + " · " + danger,), (danger, status), (status + "     " + danger,)):
                    with self.subTest(agent=agent, footer=footer):
                        self.taken(agent, self.editor(agent, *footer, text="hello"))
            for value in ("x\u200by", "enter\u202eto confirm", "\u2066esc to cancel"):
                self.assertIsNone(composer(agent, self.editor(agent, value, status)))
                self.assertIsNone(composer(agent, self.editor(agent, status, text=value)))
            for extra in ("\u200b", "\u200c", "\u2028", "\u2029", "\u202e", "\ufeff"):
                view = self.editor(agent, status, above=("• a" + extra + "quote",), text="hello")
                self.free(agent, view, "hello")
        for agent, note in (("claude", "How is Claude doing this session? (optional)"),
                            ("claude", "How was Claude's recollection?"), ("agy", "How's the CLI experience so far?")):
            self.taken(agent, self.editor(agent, "? for shortcuts", above=(note, " 1: Bad  2: Fine  3: Good  0: Dismiss", "")))
        for agent, rows in (("claude", ["Claude ended this conversation. Start a new session (or /clear) to continue."]),
                            ("codex", ["  Press a number to choose · esc to dismiss · type to continue"]),
                            ("codex", [" voice ● listening      f9 mute     /voice stop", "   mic ▁▁▁  codex ▁▁▁", ""]),
                            ("codex", ["  n · new   s · from settings   e · edit   d · delete   esc · close", ""]),
                            ("codex", ["› item  [Skill]", "", "  enter insert · esc close", ""])):
            self.taken(agent, self.editor(agent, "? for shortcuts", above=rows))
        for field in ("Input disabled until setup completes.", "Viewing sub-agent — direct input is disabled"):
            self.taken("codex", self.editor("codex", "? for shortcuts", text=field))
        self.taken("codex", self.editor("codex", "? for shortcuts", above=("  en\u200bter insert · esc close",)))
        hidden = self.editor("codex", "\x1b[38;6m? for shortcuts\x1b[0m")
        self.assertIsNone(composer("codex", hidden))
        self.assertFalse(clear("codex", hidden))
        self.assertFalse(prompts.safe_to_paste("codex", hidden))

    @staticmethod
    def remark(rng, width):
        words = ("🌿", "🧑‍💻", "新进度", "计划？", "⧉", "alt+o", "what now?", "/tmp/a", "quota: 3%",
                 "⚑ 1 needs you", "/goal active", "⟡", "⟨試験⟩", "·", "v9.3", "updated", "ctl: [ok]")
        row = " ".join(rng.choices(words, k=rng.randint(1, 18)))
        row += " " + "".join(rng.choices("qpxwui", k=rng.randint(3, 16)))
        if prompts._input_width(row) > width:
            row = row[:width]
            while prompts._input_width(row) >= width or row.endswith("\u200d"):
                row = row[:-1]
            row += "…"
        return row

    def test_generated_editors(self):
        rng = random.Random(354165)
        for width in range(40, 201):
            for agent in ("claude", "codex", "agy"):
                with self.subTest(width=width, agent=agent):
                    left = self.remark(rng, width)
                    right = self.remark(rng, width - 19)
                    footer = (left, "? for shortcuts    " + right, self.remark(rng, width))
                    text = rng.choice(("", "hello", "你好 🌿"))
                    self.free(agent, self.editor(agent, *footer, width=width, text=text), text)

        for agent in ("claude", "agy", "codex"):
            for name, data in inputs(agent):
                if data.get("unsafe"):
                    continue
                view = input_screen(data)
                with self.subTest(agent=agent, name=name):
                    bottom = max(i for i, s in enumerate(view.text.split("\n")) if s.startswith("─────"))
                    rows = view.ansi.rstrip("\n").split("\n")
                    rows.insert(bottom+1, self.remark(rng, view.cols))
                    rows[-1] += "    " + self.remark(rng, view.cols)
                    rows.append(self.remark(rng, view.cols))
                    raw = "\n".join(rows)
                    changed = replace(view, ansi=raw, text=herdr.parser_text(raw), rows=len(rows))
                    self.assertEqual(composer(agent, changed), composer(agent, view))
                    self.assertEqual(prompts.draft(agent, changed), prompts.draft(agent, view))
                    self.assertTrue(clear(agent, changed))
                    self.assertFalse(looks_open(agent, changed))
                    if "paste" in data:
                        # Whitespace only and a literal chip have no proof.
                        pasted = unpack(data["paste"])
                        self.assertEqual(holds(agent, changed, pasted), holds(agent, view, pasted))

    def dialogs(self):
        root = HERE / "prompt_screens"
        for path in root.glob("*.txt"):
            for name, width, text in re.findall(r"^# (\w+) (\d+)\n(.*?)(?=^# |\Z)", path.read_text(), re.M | re.S):
                yield path.stem, name, frame(text.rstrip("\n"), int(width))
        for (agent, name), view in {**SCREENS, **LAB}.items():
            if (agent, name) != ("agy", "running"):
                yield agent, name, view
        for name in sorted(set(REAL) - FREE_SCREENS):
            yield name.split("-")[0], name, REAL[name]
        for path in sorted((root / "plans").glob("*.json")):
            yield "claude", path.stem, captured(path)
        for agent in ("claude", "agy", "codex"):
            for name, data in inputs(agent):
                if data.get("unsafe"):
                    yield agent, name, input_screen(data)
        for name, data in inputs("writein"):
            yield "claude", name, input_screen(data)
        for name, data in inputs("commands"):
            if name != "claude-hash":  # literal #test, without completions
                yield name.split("-")[0], name, input_screen(data)
        for path in sorted((root / "startup").glob("*.json")):
            for entry in json.loads(path.read_bytes()):
                raw = entry["ansi"]
                if entry["at"] >= {"claude-repo": .10, "codex-repo": .85, "agy-new": .21}[path.stem]:
                    yield path.stem.split("-")[0], path.stem, Screen(herdr.parser_text(raw), raw, 120, 40, False)
        for path in (root / "claude-background-agent.ansi", root / "ghostty/codex-status.ansi",
                     root / "ghostty/codex-diff.ansi"):
            raw = path.read_text()
            yield path.stem.split("-")[0], path.stem, Screen(herdr.parser_text(raw), raw, 148, 60, False)
        yield "codex", "viewer", viewer_screen()
        # Includes open menus, model-switch backdrops, pending questions and pages.
        # Exclude captures of editors before/after the dialog, by fixture identity.
        editors = {
            "ask/agy": "long-3 own-4-after own-5-done ownm-5-after ownm-6-later",
            "ask/claude": "long-4-done", "ask/codex": "4-after one-5-sent one-6-done",
            "pages/codex": "plan", "pages2": "agy-resume",
            "engine/claude": "after-esc editor-called-draft wide-13-after-s wide-15-effort-only "
                             "wide-17-after-esc wide-7-switched narrow-low narrow-xhigh",
            "engine/claude-solid": "editor-60 editor late-closed-147 late-closed mid-set-147 mid-set",
            "engine/claude-notes": "send-6 send-6-typed send-12 send-12-typed before after",
            "engine/claude-midturn": "mid-end mid-set mid-switched unread-1 unread-2",
            "engine/codex": "after-esc",
        }
        for folder in ("menus", "pages", "ask", "engine", ""):
            for path in sorted((root / folder).glob("*.json")):
                if not folder and path.stem == "codex-viewer":
                    continue
                key = str(path.relative_to(root).with_suffix(""))
                for name, rows in json.loads(path.read_bytes()).items():
                    agent = (name if key == "pages2" else path.stem).split("-")[0]
                    if key == "small-queue":
                        agent = "codex"
                    if name in editors.get(key, "").split():
                        continue
                    if folder == "menus" and name.split("-")[0] in CommandScreens.editors[agent]:
                        continue
                    if isinstance(rows, dict):
                        rows = rows["rows"]
                    raw = "\n".join(rows)
                    if agent == "codex":
                        raw = prompts.unfill(raw)
                    elif agent == "claude":
                        raw, _ = prompts.undock(raw)
                    yield agent, (key, name), Screen(herdr.parser_text(raw), raw, 148, len(rows), False)

    def test_generated_dialogs(self):
        rng = random.Random(180354)
        for agent, name, view in self.dialogs():
            with self.subTest(agent=agent, name=name):
                if looks_open(agent, view):
                    self.assertFalse(prompts.safe_to_paste(agent, view))
                note = self.remark(rng, rng.randint(40, 200))
                raw = "  " + note + "\n" + view.ansi.rstrip("\n") + "    " + note + "\n  " + note
                changed = replace(view, text=herdr.parser_text(raw), ansi=raw, rows=view.rows + 3)
                # A folded question retains an editor for the answer workflow.
                self.assertFalse(clear(agent, changed))
                if not (agent == "codex" and "⇧←" in view.text):
                    self.assertIsNone(composer(agent, changed))
                self.assertFalse(holds(agent, changed, "hello"))
                # Preserve the actual control rows on another repaint, even
                # with a genuine passive status item after them.
                raw = note + "\n" + view.ansi.rstrip("\n") + "\n  ? for shortcuts    " + note
                changed = replace(view, text=herdr.parser_text(raw), ansi=raw, rows=view.rows + 2)
                self.assertFalse(clear(agent, changed))
                self.assertFalse(holds(agent, changed, "hello"))

    @staticmethod
    def widgets(rows):
        """Insta strips the paint. Rebuild candidate bottom panes independently
        of recognition, including menus that share the chevron and padding."""
        for i, line in enumerate(rows):
            if not re.match(r"^[›»!](?: |[⠁-⣿]|$)", line):
                continue
            j = i + 1
            while j < len(rows) and rows[j].startswith("  ") and rows[j].strip():
                j += 1
            if j == len(rows) or rows[j].strip(" ⠁⠂⠄⠈⠐⠠⡀⢀"):
                continue
            k = j + 1
            while k < len(rows) and not rows[k].strip():
                k += 1  # Widget slack isn't an extra newline in the draft.
            end = k
            while end < len(rows) and rows[end].startswith("  ") and rows[end].strip():
                end += 1
            if end == k:
                continue
            top = i
            if i >= 2 and not rows[i-1].strip():
                voice = i-3 if rows[i-2].startswith("   mic ") else i-2
                if voice >= 0 and rows[voice].startswith(" voice "):
                    top = voice
            # Consecutive voice states in the same snapshot have captions.
            before = [] if top < i and top and rows[top-1].endswith(":") else rows[max(0, top-9):top]
            yield before, rows[top:i], rows[i:j], rows[k:end]

    def painted(self, before, voice, field, status, note):
        placeholder = "Ask Codex to do anything"
        first = field[0].rstrip()
        guess = re.sub("[⠁⠂⠄⠈⠐⠠⡀⢀]", " ", first[2:]).rstrip()
        width = max(map(len, field + status))
        if guess and placeholder.startswith(guess) and len(guess) < len(placeholder):
            width = len(guess) + 3
        elif len(field[0]) == len(first):
            width = max(80, width)
        ground = ComposerTests.GROUND
        rows = [*voice, *field]
        painted = []
        for row in ["", *rows, ""]:
            body = row.rstrip()
            pad = " " * (width - prompts._input_width(body))
            if body == first and guess and placeholder.startswith(guess):
                body = body[:2] + "\x1b[2m" + body[2:] + "\x1b[22m"
            body = re.sub(r"\[Pasted Content \d+ chars\]", lambda m: "\x1b[38;5;6m" + m[0] + "\x1b[39m", body)
            painted.append(ground + body + pad + "\x1b[0m")
        footer = []
        for row in status:
            if re.match(r"^  [/?](?! )", row):
                row = "  \x1b[38;5;6m" + row[2] + "\x1b[0m" + row[3:]
            footer.append(row.rstrip())
        raw = prompts.unfill("\n".join([note, *before, *painted, *footer, "  " + note]))
        return Screen(herdr.parser_text(raw), raw, width, len(raw.split("\n")), False)

    def test_codex_snapshots(self):
        # Optional release source beside the worktree. No download or CLI required.
        root = Path(os.environ.get("CODEX_TUI_0180", HERE.parents[3] / "ref/codex-0.180.0/codex-rs/tui"))
        if not root.is_dir():
            return
        rng = random.Random(1800)
        files = sorted(root.rglob("*.snap"))
        self.assertEqual(len(files), 1662)
        # Snapshot expectations use the fixture's controls and captions, never
        # the recognizer's patterns. Check every raw panel too (including crops).
        status_label = re.compile(
            r"GPT-|Luna Reserve|test-model-a|MODEL · ~/project|context left|for shortcuts|"
            r"Plan mode|tab to queue|again to quit|edit previous message|Copied \d+ chars|Shell mode", re.I)
        control = re.compile(
            r"reverse-i|close|back\b|Find:|waiting for chord|↑ previous|NORMAL|REPLACE|"
            r"Side from|child-\d+|⌃c quit|reconnect|Paste pending|› \d+\.")
        good = busy = inserts = 0
        for path in files:
            name = path.stem.split("__")[-1]
            text = path.read_text().split("---\n", 2)[-1].rstrip()
            rows = [m[1] if (m := re.fullmatch(r'"(.*)"(?: Hidden by multi-width symbols: .*)?', s)) else s
                    for s in text.splitlines()]
            note = self.remark(rng, rng.randint(40, 200))
            raw = lab_frame([note, *rows, note], 120, len(rows)+2)
            self.assertIsNone(composer("codex", raw), name)
            for before, voice, field, footer in self.widgets(rows):
                top = "\n".join(before)
                status = " ".join(s.strip() for s in footer)
                value = field[0][2:].rstrip()
                insert = re.search(r"enter(?:/tab)? insert", top)
                blocked = (insert or "Press a number to choose" in top or "esc · close" in top
                           or control.search(status) or value.startswith(("Viewing sub-agent", "Input disabled")))
                with self.subTest(name=name, footer=status[:60]):
                    view = self.painted(before, voice, field, footer, note)
                    if blocked or not status_label.search(status) or value.startswith(("/", "@", "!")) or field[0][0] == "!":
                        busy += 1
                        self.assertIsNone(composer("codex", view))
                        self.assertFalse(clear("codex", view))
                        if insert:
                            inserts += 1
                            self.assertFalse(holds("codex", view, value))
                            self.assertFalse(prompts.safe_to_paste("codex", view))
                        continue
                    good += 1
                    ghost = re.sub("[⠁⠂⠄⠈⠐⠠⡀⢀]", " ", value).rstrip()
                    if "Ask Codex to do anything".startswith(ghost):
                        self.free("codex", view)
                    else:
                        self.assertTrue(clear("codex", view))
                        self.assertFalse(looks_open("codex", view))
                        self.assertTrue(composer("codex", view).startswith(value))
                        if len(field) == 1 and "[Pasted Content" not in value:
                            self.assertTrue(holds("codex", view, value))
        self.assertGreater(good, 250)
        self.assertGreater(busy, 200)
        self.assertGreaterEqual(inserts, 14)


def swap_rows(text):
    matches = list(re.finditer(r"^ *[❯›▸>]? *[12]\. +(.+)$", text, re.M))
    a, b = matches[-2:]
    return text[:a.start(1)] + b[1] + text[a.end(1):b.start(1)] + a[1] + text[b.end(1):]


if __name__ == "__main__":
    unittest.main(verbosity=2)
