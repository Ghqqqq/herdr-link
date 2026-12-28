"""Pure evidence checks and real v2 worker against a scripted Herdr only."""
import asyncio
from pathlib import Path
import json
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import engine
import engines
import feed
import herdr
import prompts
from daily_cases import captured, editor, scripted
from feed.agy import generation_model
from feeds import Feeds
from inbox import Inbox
from run_worker import TID, eventually, fixture, pair, pane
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


def sources(phone):
    path = phone.base / ".custom/models_cache.json"
    path.parent.mkdir(exist_ok=True)
    second = dict(CODEX[0], slug="gpt-6.2-astra", display_name="GPT-6.2-Astra",
                  default_reasoning_level="low", supported_reasoning_levels=[
                      dict(effort=x) for x in ("low", "medium", "high", "xhigh", "max", "ultra")])
    path.write_text(json.dumps(dict(models=CODEX + [second])))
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


class Evidence(unittest.TestCase):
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
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps(dict(type="assistant", sessionId=TID, effort="high",
                                       message=dict(model="claude-opus-5-6"))) + "\n")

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
            frames.extend(claude_frames("1-open") + [("working", wide("2-left"))])
            phone.act("engine.set", "unknown", "busy", **request(phone, effort="high"))
            self.assertEqual(effects[1:], [["enter"], ["left"]])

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
            phone.act("engine.set", "rejected", "prompt_pending", **request(phone, model="fable"))
            self.assertFalse(effects)
            frames.extend([("blocked", no), ("idle", editor("claude"))])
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
            no = phone.act("engine.set", "unknown", "unavailable", **request(phone, model="gemini-4-carbon"))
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
            self.assertEqual(phone.act("engine.set", "rejected", "draft", **req)["draft"], "local")
            server.change(status="blocked", text=trust_screen("claude"))
            self.assertTrue(phone.act("engine.set", "rejected", "prompt_pending", **req)["screen"])
            self.assertFalse(effects)

    def test_unexpected_row(self):
        with scripted("claude") as (phone, server, effects, frames):
            other = captured("claude", "model-down").replace("Fable", "Example")
            frames.extend(opened("claude") + [("blocked", other), ("idle", editor("claude"))])
            phone.act("engine.set", "unknown", "prompt_changed", **request(phone, model="fable"))
            self.assertEqual(effects[1:], [["enter"], ["down"], ["esc"]])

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
            server.change(status="working", text=editor("claude"))
            first = request(phone, model="sonnet", nonce="old_choice")
            second = request(phone, model="fable", nonce="new_choice")
            phone.act("engine.set", "queued", **first)
            result = phone.act("engine.set", "queued", **second)
            phone.wait_card(engine=dict(next=dict(model="fable")))
            self.assertEqual(result, phone.act("engine.set", "queued", **second))
            phone.send("outcome", nonces=[second["nonce"]])
            self.assertEqual(result, phone.outcome(second["nonce"], "queued"))
            msg = phone.issue("send", text="after")
            server.change(status="blocked", text=trust_screen("claude"))
            time.sleep(.55)
            self.assertFalse(effects)
            frames.extend(opened("claude") + [("blocked", captured("claude", "model-down")),
                          ("idle", done("claude", "Set model to Fable 5.2")),
                          ("idle", editor("claude", "after")), ("idle", editor("claude"))])
            server.change(status="done", text=editor("claude"))
            phone.outcome(msg, timeout=5)
            self.assertEqual(effects[3:], ["s", "\x1b[200~after\x1b[201~", ["enter"]])
            phone.send("outcome", nonces=[first["nonce"], second["nonce"]])
            phone.outcome(first["nonce"], "rejected", "replaced")
            self.assertEqual(phone.outcome(second["nonce"])["engine"]["model"], "fable")

    def test_queue_recipient(self):
        with scripted("claude") as (phone, server, effects, frames):
            server.change(status="working", text=editor("claude"))
            req = request(phone, model="fable")
            key = phone.act("engine.set", "queued", **req)["nonce"]
            server.panes[TID]["agent_session"] = dict(kind="id", value="another")
            server.change(status="idle", text=editor("claude"))
            phone.outcome(key, "rejected", "changed")
            self.assertFalse(effects)

    def test_cross_client_queue(self):
        with pair(real_worker=True) as (phone, desk, server):
            server.panes[TID] = pane(TID, "claude")
            server.change(status="working", text=editor("claude"))
            for client in (phone, desk):
                client.wait_card(agent="claude", state="working")
            first = phone.act("engine.set", "queued", **request(phone, model="fable"))
            desk.act("send", "rejected", "busy", text="later")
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


if __name__ == "__main__":
    unittest.main()
