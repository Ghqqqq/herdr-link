"""Fake Herdr with the real worker, input arbiter, ledger and recognizers."""
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest.mock import patch

from run_worker import HERE, TID, Phone, clock, eventually, fixture, pane, stamp
from trust_screens import trust_screen


def editor(agent, text=""):
    rail = "─" * 72
    marker = {"claude": "❯\xa0", "codex": "› ", "agy": "> "}[agent]
    status = "  ? for shortcuts"
    if agent == "agy":
        status = ("" if text else status).ljust(40) + "Gemini Neon · high"
    cursor = "\x1b[7m \x1b[0m" if agent == "claude" else ""
    return "\n".join(["\x1b[2m" + rail + "\x1b[0m",
                      marker + text.replace("\n", "\n  ") + cursor, rail, status])


class ClockedSend(unittest.IsolatedAsyncioTestCase):
    """Advance the loop to each timer, including those racing screen events."""
    async def asyncSetUp(self):
        import arbiter
        import herdr
        import ledger
        import screen
        from run_sessions import Bridge

        self.ms = 0
        self.wall = 1_800_000_000_000
        loop = asyncio.get_running_loop()
        loop.set_debug(False)
        select = loop._selector.select

        def advance(delay):
            if delay:
                self.ms += max(1, round(delay * 1000))
            return select(0)

        self.enterContext(patch.object(loop._selector, "select", advance))
        self.enterContext(patch.object(time, "monotonic", lambda: 1000 + self.ms / 1000))
        self.enterContext(patch.object(time, "time_ns", lambda: (self.wall + self.ms) * 1_000_000))
        for module in (arbiter, herdr, ledger, screen):
            self.enterContext(patch.object(module, "elapsed", lambda: self.ms))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = root / "state"
        self.enterContext(patch.object(arbiter, "directory", lambda: root))
        self.foreground = herdr.foreground
        self.enterContext(patch.object(herdr, "foreground", lambda p, *args: self.group))
        self.enterContext(patch.object(herdr, "resolve", lambda tid: self.panes[tid].copy()))
        self.enterContext(patch.object(herdr, "api", self.api))
        self.w = Bridge(self.state)
        self.addCleanup(self.w.ledger.close)
        self.notices = []
        self.w.send = lambda m: self.notices.append((self.ms, m))
        self.expect = self.enterContext(patch.object(self.w.feeds, "expect"))
        self.count = 0
        self.window()

    def window(self, agent="codex", rows=30):
        import herdr
        herdr._quiet_frame.cache_clear()
        self.panes = herdr._panes(dict(panes=[pane(tid, agent) for tid in (TID, "term_other")]))
        self.p = self.panes[TID]
        self.p["scroll"]["viewport_rows"] = rows
        self.group = 77
        self.w.inbox.apply(self.panes.copy(), set())
        self.w.inbox.check_screens.clear()
        self.w.inbox.resync.clear()
        self.effects, self.reads, self.drafts = [], [], {}
        self.paint = lambda tid: editor(agent, self.drafts.get(tid, ""))
        self.on_key = None
        self.notices.clear()

    def api(self, method, *, pane_id, before_send=None, guard=None, **params):
        tid = next(k for k, p in self.panes.items() if p["pane_id"] == pane_id)
        if method == "pane.read":
            self.reads.append((self.ms, tid, bool(self.effects)))
            return dict(read=dict(format="ansi", text=self.paint(tid)))
        with guard():
            before_send()
            if method == "pane.send_text":
                text = params["text"]
                self.assertTrue(text.startswith("\x1b[200~") and text.endswith("\x1b[201~"))
                effect = text[6:-6]
                self.drafts[tid] = self.drafts.get(tid, "") + effect
            else:
                self.assertEqual(method, "pane.send_keys")
                effect = params["keys"]
                self.drafts[tid] = ""
            self.effects.append((self.ms, tid, effect))
            if self.on_key:
                self.on_key(effect)
        return {}

    @property
    def keys(self):
        return [key for _, _, key in self.effects]

    def op(self, text="mine", tid=TID, **fields):
        from run_sessions import Action, action, herdr, now
        self.count += 1
        data = dict(type="send", mode="submit", text=text, nonce=f"message_{self.count}",
                    id=tid, madeAt=now(), agent=self.panes[tid]["kind"], key=herdr.recipient(self.panes[tid]))
        data.update(fields)
        return Action(self.w, action(data))

    async def execute(self, op):
        self.w.acting.add(op)
        try:
            return await op.execute()
        finally:
            self.w.acting.discard(op)


def captured(agent, name):
    path = HERE / "prompt_screens/menus" / (agent + ".json")
    return "\n".join(json.loads(path.read_bytes())[name])


def page_screen(agent, name):
    path = HERE / "prompt_screens/pages" / (agent + ".json")
    return "\n".join(json.loads(path.read_bytes())[name])


def ask(agent, name):
    path = HERE / "prompt_screens/ask" / (agent + ".json")
    return "\n".join(json.loads(path.read_bytes())[name])


def question(phone, step):
    def shown(_):
        card = phone.cards[TID]
        prompt = card.get("prompt", {})
        return card["state"] == "needs_you" and prompt.get("kind") == "choice" and prompt.get("step") == step
    if not shown(None):
        phone.get("inbox", shown)
    card = phone.cards[TID]
    assert card["agent"] != "codex" or card["turn"] == "working"
    return dict(prompt=card["prompt"]["id"], fp=card["prompt"]["fp"])


@contextmanager
def scripted(agent, *, notify=True):
    """Provide exactly one repaint per key. Any surplus effect fails the case."""
    with fixture(real_worker=True) as (phone, server):
        server.panes[TID] = pane(TID, agent)
        server.panes[TID]["scroll"]["viewport_rows"] = 48
        server.change(status="idle", text=editor(agent))
        phone.wait_card(agent=agent, state="idle")
        original = server.reply
        effects, frames = [], []

        def reply(method, params):
            if method in ("pane.send_keys", "pane.send_text"):
                effects.append(params.get("keys", params.get("text")))
                if frames:
                    status, text = frames.pop(0)
                    server.change(status=status, text=text, notify=notify)
                return {}
            return original(method, params)

        server.reply = reply
        yield phone, server, effects, frames
        assert not frames, frames


def paste_repaints():
    for agent in ("claude", "codex", "agy"):
        with scripted(agent, notify=False) as (phone, server, effects, frames):
            reply = server.reply

            def painted(method, params):
                nonlocal pasted
                if method == "pane.send_text":
                    pasted = clock()
                if pasted and method == "pane.read" and clock() - pasted >= delay:
                    looks.append(clock())
                    server.screens[TID] = editor(agent, "same message")
                if method == "pane.send_keys":
                    assert server.screens[TID] == editor(agent, "same message")
                    entered.append(clock())
                    pasted = None
                return reply(method, params)

            pasted = None
            server.reply = painted
            for delay in (0, .05, .12, .25, .4):
                looks, entered = [], []
                frames.extend([("idle", editor(agent))] * 2)
                start = clock()
                phone.act("send", text="same message")
                assert effects == ["\x1b[200~same message\x1b[201~", ["enter"]]
                effects.clear()
                assert len(entered) == 1 and looks[-1] - looks[0] >= .04, (agent, delay, looks)
                if not delay:
                    assert entered[0] - start < .15, (agent, entered[0] - start)


def paste_changes():
    with scripted("codex", notify=False) as (phone, server, effects, frames):
        reply = server.reply

        def repaint(method, params):
            result = reply(method, params)
            if method == "pane.read" and len(effects) == 1:
                # An inbox read may intervene. Give every sample distinct ANSI.
                server.screens[TID] = changed if code else "\x1b[0m" + server.screens[TID]
            return result

        server.reply = repaint
        draft = editor("codex", "mine")
        for code, changed in (("", None), ("draft", editor("codex", "edited")),
                              ("prompt_pending", trust_screen("codex"))):
            server.screens[TID] = editor("codex")
            frames.append(("idle", draft))
            if not code:
                frames.append(("idle", editor("codex")))
                start = clock()
                phone.act("send", text="mine")
                assert clock() - start >= .3 and effects[-1] == ["enter"]
            else:
                phone.act("send", "unknown", code, text="mine")
                assert effects == ["\x1b[200~mine\x1b[201~"]
            effects.clear()

    with scripted("claude", notify=False) as (phone, server, effects, frames):
        for text, shown in (("/help", captured("claude", "help-typed")),
                            ("two\nlines", editor("claude", "two\nlines")),
                            ("[Pasted text #3]", editor("claude", "[Pasted text #3]"))):
            frames.extend([("idle", shown), ("idle", editor("claude"))])
            start = clock()
            phone.act("send", text=text)
            assert clock() - start >= .3 and effects[-1] == ["enter"]

    with fixture() as (phone, server):
        reply = server.reply

        def lost_enter(method, params):
            result = reply(method, params)
            if method != "pane.send_keys":
                return result

        server.reply = lost_enter
        request = dict(text="once", nonce="enter_once", madeAt=stamp())
        for _ in range(2):
            phone.act("send", "unknown", "unavailable", **request)
        assert [m for m, _, _ in server.effects] == ["pane.send_text", "pane.send_keys"]


def send_drafts():
    for agent in ("claude", "codex", "agy"):
        with scripted(agent) as (phone, server, effects, frames):
            old = "unfinished 旧稿"
            for choice in ("aside", "join"):
                server.change(status="idle", text=editor(agent, old))
                denied = phone.act("send", "rejected", "draft", text="new")
                assert denied["draft"] == old
                phone.send("outcome", nonces=[denied["nonce"]])
                assert phone.outcome(denied["nonce"], "rejected", "draft") == denied
                changed = phone.act("send", "rejected", "draft", text="new", mac=dict(text="stale", do=choice))
                assert changed["draft"] == old
                expected = old + "\nnew" if choice == "join" else "new"
                erase = []
                if choice == "aside":
                    erase = [["ctrl+c"]] if agent == "codex" else [["ctrl+u"], ["backspace"]]
                    if agent != "codex":
                        frames.append(("idle", editor(agent, old[0])))
                    frames.append(("idle", editor(agent)))
                frames.extend([("idle", editor(agent, expected)), ("idle", editor(agent))])
                request = dict(text="new", nonce="put_mac_" + choice, madeAt=stamp(), mac=dict(text=old, do=choice))
                result = phone.act("send", **request)
                assert result == phone.act("send", **request)
                phone.act("send", "rejected", "mismatch", **dict(request, mac=dict(text=old + "!", do=choice)))
                addition = "new" if choice == "aside" else "\nnew"
                assert effects == erase + ["\x1b[200~" + addition + "\x1b[201~", ["enter"]], effects
                effects.clear()
            # In particular no Ctrl-C when Codex is already empty.
            no = phone.act("send", "rejected", "draft", text="new", mac=dict(text=old, do="aside"))
            assert no["draft"] == "" and not effects
            for bad in (None, "yes", {}, dict(text=old, do="drop"), dict(text="", do="join")):
                phone.act("send", "rejected", "invalid", text="unchanged", mac=bad)
            assert not effects
            server.change(status="idle", text=editor(agent, old))
            frames.append(("idle", editor(agent, old[:4] + "\nnew" + old[4:])))
            phone.act("send", "unknown", "draft", text="new", mac=dict(text=old, do="join"))
            assert effects == ["\x1b[200~\nnew\x1b[201~"]
    with scripted("codex") as (phone, server, effects, frames):
        server.change(status="idle", text=editor("codex", "leave me"))
        started = clock()
        key = phone.issue("send", text="new", mac=dict(text="leave me", do="aside"))
        phone.outcome(key, "unknown", "draft", timeout=4)
        assert effects == [["ctrl+c"]] and clock() - started < 3.7


def send_sure():
    with scripted("agy") as (phone, server, effects, frames):
        odd = "\n".join([f"show {i}" for i in range(18)] + ["new prompt > "])
        server.change(status="idle", text=odd)
        refused = phone.act("send", "rejected", "unavailable", text="message")
        assert len(refused["screen"]) == 14 and refused["screen"][-1] == "new prompt >"
        assert not effects
        for bad in ("yes", None, 1, [], {}):
            phone.act("send", "rejected", "invalid", text="message", sure=bad)
        phone.act("send", "rejected", "changed", text="message", sure=True, key="other")
        server.foreground[TID] = "claude"
        phone.act("send", "rejected", "changed", text="message", sure=True)
        server.foreground.clear()
        for unsafe in (trust_screen("agy"), captured("agy", "model-open"), "[sudo] password for ivy:"):
            server.change(status="idle", text=unsafe)
            phone.act("send", "rejected", "prompt_pending", text="ignored", sure=True)
        server.change(status="idle", text=editor("agy", "local"))
        phone.act("send", "rejected", "draft", text="ignored", sure=True)
        assert not effects
        server.change(status="idle", text=odd)
        start = clock()
        phone.outcome(phone.issue("send", text="invisible", sure=True), "unknown", "unavailable", timeout=9)
        assert 7.95 <= clock()-start < 8.5
        assert effects == ["\x1b[200~invisible\x1b[201~"]
        frames.extend([("idle", odd + "message"), ("idle", odd)])
        req = dict(text="message", nonce="same_nonce", madeAt=stamp())
        phone.act("send", sure=True, **req)
        phone.act("send", "rejected", "mismatch", **req)
        assert effects[1:] == ["\x1b[200~message\x1b[201~", ["enter"]]
        frames.append(("blocked", trust_screen("agy")))
        phone.act("send", "unknown", "prompt_pending", text="do not confirm", sure=True)
        assert effects[-1] == "\x1b[200~do not confirm\x1b[201~"
    # A question of Codex can be cut so that nothing of it shows but the row it
    # takes text in. There the main editor has to be seen, even for this.
    with scripted("codex") as (phone, server, effects, frames):
        server.change(status="idle", text="\n".join([f"show {i}" for i in range(18)] + ["new prompt > "]))
        phone.act("send", "rejected", "prompt_pending", text="message", sure=True)
        assert not effects


def menu_answers():
    for agent, command in [("claude", "permissions"), ("agy", "model"), ("codex", "review")]:
        with scripted(agent) as (phone, server, effects, frames):
            shown = captured(agent, command+"-open")
            moved = captured(agent, command+"-down")
            initial = phone.cards[TID]["stateAt"]
            frames.extend([("idle", captured(agent, command+"-typed")), ("blocked", shown)])
            phone.act("send", text="/" + command)
            card = phone.wait_card(state="idle", menu=True)
            assert card["stateAt"] == initial and card["prompt"]["kind"] == "menu"
            prompt = card["prompt"]
            frames.extend([("blocked", moved), ("idle", editor(agent))])
            target = "1" if command == "permissions" else "2"
            phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option=target)
            assert effects == ["\x1b[200~/" + command + "\x1b[201~", ["enter"], ["down"], ["enter"]], effects
            phone.wait_card(menu=None, prompt=None, state="idle")
            # It appears again, this time with no command by this worker.
            server.change(status="idle", text=shown)
            prompt = phone.wait_card(state="needs_you")["prompt"]
            frames.append(("idle", editor(agent)))
            phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option="esc")
            assert effects[-1] == ["esc"]


def drawer_page():
    with scripted("agy") as (phone, server, effects, frames):
        page = captured("agy", "usage-open")
        frames.extend([("idle", captured("agy", "usage-typed")), ("blocked", page)])
        phone.act("send", text="/usage")
        card = phone.wait_card(state="idle", menu=True)
        assert "prompt" not in card and len(card["screen"]) == 14
        assert effects == ["\x1b[200~/usage\x1b[201~", ["enter"]]
        server.change(status="blocked", text=trust_screen("agy"))
        request = phone.wait_card(state="needs_you")
        assert "menu" not in request and request["prompt"]["kind"] == "approval"
        phone.act("answer", "rejected", "stale", prompt=card["page"], fp=card["page"], option="esc")
        assert effects == ["\x1b[200~/usage\x1b[201~", ["enter"]]
        server.change(status="idle", text=editor("agy"))
        phone.wait_card(state="idle", prompt=None)
        server.change(status="idle", text=page)
        # Somebody at the Mac has opened it. It asks for nothing either.
        card = phone.wait_card(state="idle", menu=True)
        assert "prompt" not in card and card["page"] and len(card["screen"]) == 14


def answer_pages():
    for agent, command, page in (
            ("claude", "help", captured("claude", "help-open")),
            ("codex", "status", (HERE / "prompt_screens/ghostty/codex-status.ansi").read_text()),
            ("agy", "usage", captured("agy", "usage-open"))):
        with scripted(agent) as (phone, server, effects, frames):
            typed = editor(agent, "/status") if agent == "codex" else captured(agent, command+"-typed")
            frames.extend([("idle", typed), ("blocked", page)])
            phone.act("send", text="/" + command)
            card = phone.wait_card(state="idle", menu=True)
            token = card["page"]
            assert "screen" in card and "prompt" not in card
            answer = dict(prompt=token, fp=token, option="esc")
            frames.append(("idle", editor(agent, "      ")))
            done = phone.act("answer", **answer)
            phone.act("answer", "rejected", "stale", **answer)
            assert phone.act("answer", nonce=done["nonce"], **answer) == done
            assert effects[1:] == [["enter"], ["esc"]]
            phone.wait_card(menu=None, page=None, state="idle")


def settings_page():
    """Its rows take the first Esc, its tabs the second."""
    top = "▔"*80 + "\n  Settings  Status   Config   Usage   Stats\n\n  ❯ Auto-compact   on\n\n  "
    with scripted("claude") as (phone, server, effects, frames):
        frames.extend([("idle", editor("claude", "/config")), ("idle", top + "↓ to navigate · ↑ to switch tabs · esc to go back")])
        phone.act("send", text="/config")
        token = phone.wait_card(state="idle", menu=True)["page"]
        frames.extend([("idle", top + "↑/↓ to navigate · space to toggle · / to search · esc to\n  close"),
                       ("idle", editor("claude"))])
        phone.act("answer", prompt=token, fp=token, option="esc")
        assert effects[1:] == [["enter"], ["esc"], ["esc"]], effects
        phone.wait_card(menu=None, page=None, state="idle")


def page_of_its_own():
    """Opened at the Mac, or by a command that is forgotten: it asks for nothing, closes, and no message waits for it."""
    usage = ("▔"*80 + "\n  Settings  Status   Config   Usage   Stats\n\n  Current session · Resets 2:50pm (Europe/Berlin)\n"
             "  0% used\n\n  What's contributing to your usage?\n  No attribution data yet\n  Usage:   0 input, 0 output")
    sent = "\x1b[200~next\x1b[201~", ["enter"]
    with scripted("claude") as (phone, server, effects, frames):
        for status in ("idle", "blocked", "working"):
            below = "working" if status == "working" else "idle"
            server.change(status=below, text=editor("claude"))
            phone.wait_card(state=below, menu=None)
            server.change(status=status, text=usage)
            card = phone.wait_card(menu=True, state=below)
            assert card["page"] and card["screen"][:2] == ["5 小时 已用 0%，14:50 重置", "What's contributing to your usage?"], card
            frames.append((below, editor("claude")))
            phone.act("answer", prompt=card["page"], fp=card["page"], option="esc")
            phone.wait_card(menu=None, page=None, state=below)
            assert effects == [["esc"]], effects
            effects.clear()
            for sure in ({}, {"sure": True}):
                server.change(status=status, text=usage)
                phone.wait_card(menu=True)
                # Its rows take the first Esc.
                frames.extend([(status, usage), (below, editor("claude")), (below, editor("claude", "next")), (below, editor("claude"))])
                phone.act("send", text="next", **sure)
                assert effects == [["esc"], ["esc"], *sent], (status, sure, effects)
                effects.clear()
                phone.wait_card(menu=None, state=below)
        # What somebody has written below the page stays theirs.
        server.change(status="idle", text=usage)
        phone.wait_card(menu=True)
        frames.append(("idle", editor("claude", "my own words")))
        assert phone.act("send", "rejected", "draft", text="next")["draft"] == "my own words"
        assert effects == [["esc"]]
        # A question in its place is one.
        server.change(status="blocked", text=ask("claude", "long-narrow-1"))
        assert phone.wait_card(state="needs_you", menu=None)["prompt"]


def page_replaced():
    with scripted("agy") as (phone, server, effects, frames):
        frames.extend([("idle", captured("agy", "usage-typed")), ("blocked", captured("agy", "usage-open"))])
        phone.act("send", text="/usage")
        token = phone.wait_card(menu=True)["page"]
        server.change(text=captured("agy", "help-open"), notify=False)
        phone.act("answer", "rejected", "stale", prompt=token, fp=token, option="esc")
        assert effects[1:] == [["enter"]]


def plan_and_transcript():
    with scripted("codex") as (phone, server, effects, frames):
        plan = page_screen("codex", "plan")
        frames.extend([("idle", editor("codex", "/plan")), ("idle", plan)])
        phone.act("send", text="/plan")
        frames.extend([("idle", editor("codex", "/agent")), ("idle", page_screen("codex", "agent"))])
        phone.act("send", text="/agent")
        card = phone.wait_card(state="idle", menu=True)
        assert card["screen"] and card["page"] and "prompt" not in card
        frames.extend([("idle", plan), ("idle", editor("codex", "next")), ("idle", plan)])
        phone.act("send", text="next", close=True)
        assert effects[4:] == [["esc"], "\x1b[200~next\x1b[201~", ["enter"]]
        phone.wait_card(menu=None, state="idle")


def long_questions():
    with scripted("claude") as (phone, server, effects, frames):
        server.change(text=ask("claude", "long-narrow-1"))
        frames.extend([("blocked", ask("claude", "long-2")), ("blocked", ask("claude", "long-3-review")),
                       ("done", ask("claude", "long-4-done"))])
        phone.act("answer", option="2", **question(phone, "1/2"))
        phone.act("answer", option="1", **question(phone, "2/2"))
        phone.act("answer", option="1", **question(phone, None))
        phone.wait_card(state="done", prompt=None)
        assert effects == ["2", "1", "1"]
        raw = ask("claude", "long-1").splitlines()
        server.change(text="\n".join(raw[4:]))
        card = phone.wait_card(state="needs_you")
        assert card["prompt"]["more"] and card["screen"]


def answer_inbox():
    # A caller waiting for its result may only start reading cards again
    # afterwards. No event, further repaint or end of turn can rescue it.
    for agent, before, after, step in (("codex", "3-next", "4-after", "2/2"),
                                       ("claude", "long-3-review", "long-4-done", None),
                                       ("agy", "long-2-ticked", "long-3", "2/2")):
        with scripted(agent, notify=False) as (phone, server, effects, frames):
            if agent == "codex":
                server.change(status="working", text=ask(agent, "1-open"))
                first = question(phone, "1/2")
                frames.append(("working", ask(agent, before)))
                phone.act("answer", option="1", **first)
                phone.get("inbox", timeout=1)
                assert phone.cards[TID]["prompt"]["step"] == step
                assert effects == [["enter"]]
                effects.clear()
            else:
                server.change(status="working", text=ask(agent, before))
            request = question(phone, step)
            time.sleep(.3)  # leave the publisher free to run during confirmation
            frames.append(("working", ask(agent, after)))
            choice = dict(options=["1"]) if agent == "agy" else dict(option="1")
            phone.act("answer", **request, **choice)
            # wait_card would also accept a cached pre-result inbox.
            phone.get("inbox", timeout=1)
            card = phone.cards[TID]
            assert card["turn"] == card["state"] == "working" and "prompt" not in card, agent
            assert len(effects) == 1


def timed_queue():
    with scripted("codex") as (phone, server, effects, frames):
        peer = Phone(phone.base, server, "second")
        try:
            for client in (phone, peer):
                client.send("hello", client="ios-2")
            folded = ask("codex", "timer-0-folded")
            counting = ask("codex", "timer-1-counting")
            opened = ask("codex", "timer-2-open")
            frames.append(("working", opened))
            began = clock()
            server.change(status="working", text=folded)
            first = question(phone, "1/2")
            question(peer, "1/2")
            server.change(status="working", text=counting)
            eventually(lambda: counting in server.reads)
            eventually(lambda: opened in server.reads, 5)
            assert clock() - began >= 3 and effects == ["\x1b[1;2D"]
            # Timers and folding must not change the question's id or fp.
            server.change(status="working", text=ask("codex", "timer-3-open-later"))
            time.sleep(.9)
            phone.ping(1)
            assert question(phone, "1/2") == first
            # ⇧→ on the Mac. Neither worker may open the same question again.
            server.reads.clear()
            server.change(status="working", text=counting)
            eventually(lambda: counting in server.reads)
            time.sleep(3.6)
            assert effects == ["\x1b[1;2D"]
            # The screen opens again just before an answer based on the
            # folded card. Shift+Left here would select the next question.
            server.change(status="working", text=opened, notify=False)
            frames.append(("working", editor("codex")))
            phone.act("answer", option="1", **first)
            assert effects == ["\x1b[1;2D", ["enter"]]
            assert not any(m["type"] == "error" for _, m in phone.received)
        finally:
            peer.finish()


def queue_quiet():
    with scripted("codex") as (phone, server, effects, frames):
        folded = ask("codex", "timer-0-folded")
        phone.send("hello", client="mac-home")
        server.change(status="working", text=folded)
        question(phone, "1/2")
        time.sleep(3.6)
        assert not effects
        phone.send("hello", client="ios-2")
        time.sleep(1.4)
        draft = folded.replace("\x1b[2mAsk Codex to do anything", "local")
        server.change(status="working", text=draft)
        eventually(lambda: draft in server.reads)
        time.sleep(3.6)
        assert not effects
        started = clock()
        server.change(status="working", text=folded)
        eventually(lambda: effects, 5)
        assert clock() - started >= 3
        # The key has no visible effect. Reconnection doesn't permit a
        # second attempt, and the ordinary answer remains available.
        phone.send("conn.close")
        phone.open()
        phone.send("hello", client="ios-2")
        first = question(phone, "1/2")
        time.sleep(3.6)
        assert effects == ["\x1b[1;2D"]
        frames.extend([("working", ask("codex", "timer-2-open")), ("working", editor("codex"))])
        phone.act("answer", option="1", **first)
        assert effects == ["\x1b[1;2D", "\x1b[1;2D", ["enter"]]


def queue_disconnected():
    with scripted("codex") as (phone, server, effects, frames):
        phone.send("hello", client="ios-2")
        server.change(status="working", text=ask("codex", "timer-1-counting"))
        question(phone, "1/2")
        # Drop the phone while checking the foreground just before the key.
        time.sleep(1)
        server.pause_foreground = 1
        assert server.entered.wait(4)
        phone.send("conn.close")
        eventually(lambda: not server.subscriptions)
        server.allow.set()
        phone.open()
        question(phone, "1/2")
        assert not effects


def queued_questions():
    with scripted("codex") as (phone, server, effects, frames):
        server.change(status="working", text=ask("codex", "0-folded"))
        first = question(phone, "1/2")
        phone.act("send", "rejected", "prompt_pending", text="later")
        assert not effects
        frames.extend(("working", ask("codex", name)) for name in ("1-open", "2-down", "3-next", "4-after"))
        result = phone.act("answer", option="2", **first)
        assert phone.act("answer", nonce=result["nonce"], option="2", **first) == result
        phone.act("answer", option="1", **question(phone, "2/2"))
        phone.wait_card(state="working", turn="working", prompt=None)
        assert effects == ["\x1b[1;2D", ["down"], ["enter"], ["enter"]], effects
        effects.clear()
        raw = ask("codex", "hint-1-open")
        marker = "Queued follow-up inputs"
        folded = raw.partition(marker)[0] + marker + ask("codex", "one-0-folded").partition(marker)[2]
        server.change(status="working", text=folded)
        first = question(phone, "1/1")
        card = phone.cards[TID]["prompt"]
        assert card["note"] == "收尾" and card["options"][0]["label"] == "归档旧数据"
        assert card["options"][0]["hint"].endswith("一两天的时间。")
        frames.extend([("working", raw), ("working", editor("codex"))])
        phone.act("answer", option="1", **first)
        assert effects == ["\x1b[1;2D", ["enter"]]


def agy_questions():
    with scripted("agy") as (phone, server, effects, frames):
        server.change(text=ask("agy", "long-1"))
        frames.extend(("blocked", ask("agy", "long-" + name)) for name in ("1-down", "2", "2-ticked"))
        frames.append(("working", ask("agy", "long-3")))
        phone.act("answer", option="2", **question(phone, "1/2"))
        phone.act("answer", options=["1"], **question(phone, "2/2"))
        assert effects == [["down"], ["enter"], ["space"], ["enter"]]
        phone.wait_card(state="working", prompt=None)
        raw = ask("agy", "long-1").splitlines()
        server.change(text="\n".join(raw[7:]))
        question(phone, "1/2")
        assert phone.cards[TID]["screen"] and phone.cards[TID]["prompt"]["more"]


def agy_write_in():
    for case in ("single", "ticks", "combined", "missing", "changed"):
        with scripted("agy") as (phone, server, effects, frames):
            multi = case in ("ticks", "combined")
            prefix = "ownm-" if multi else "own-"
            start, focused, entered, typed, sent = [ask("agy", prefix + name) for name in (
                "0", "1-on-writein", "3-entered" if multi else "2-entered",
                "4-typed" if multi else "3-typed", "5-after" if multi else "4-after")]
            first = re.sub(r"\x1b\[[;\d]*m", "", start)
            checked = first.replace("[ ] 归档", "[x] 归档")
            server.change(text=checked if case == "ticks" else start)
            answer = question(phone, "1/1")
            expected = []
            if case == "combined":
                answer["options"] = ["1"]
                expected.append(["space"])
                frames.append(("blocked", checked))
            middle = checked.replace("> 1.", "  1.").replace("  2.", "> 2.")
            frames.extend(("blocked", raw) for raw in (middle, focused, entered))
            value = "写一份回退的步骤" if multi else "保留三个月，由我来决定"
            expected += [["down"], ["down"], ["enter"], "\x1b[200~" + value + "\x1b[201~"]
            if case in ("missing", "changed"):
                frames.append(("blocked", entered if case == "missing" else typed.replace(value, "本地文字")))
                if case == "missing":
                    frames.append(("blocked", focused))
                    expected.append(["esc"])
                phone.act("answer", "unknown", "prompt_changed", text=value, **answer)
            else:
                frames.extend([("blocked", typed), ("working", sent)])
                result = phone.act("answer", text=value, **answer)
                assert phone.act("answer", nonce=result["nonce"], text=value, **answer) == result
                expected.append(["enter"])
            assert effects == expected, case


def queued_other():
    raw = ask("codex", "one-1-open")
    choices = re.sub(r"\x1b\[[;\d]*m", "", raw).replace("› 1.", "  1.")
    for accepted in (True, False):
        with scripted("codex") as (phone, server, effects, frames):
            server.change(status="working", text=ask("codex", "one-0-folded"))
            first = question(phone, "1/1")
            frames.append(("working", raw))
            for n in (2, 3):
                frames.append(("working", choices.replace(f"    {n}.", f"  › {n}.")))
            frames.append(("working", ask("codex", "one-2-on-other")))
            frames.append(("working", ask("codex", "one-4-typed" if accepted else "one-3-other-entered")))
            text = "保留三个月，由我来决定"
            if accepted:
                frames.append(("working", ask("codex", "one-5-sent")))
                phone.act("answer", text=text, **first)
            else:
                phone.act("answer", "unknown", "prompt_changed", text=text, **first)
            assert effects == ["\x1b[1;2D"] + [["down"]]*3 + ["\x1b[200~" + text + "\x1b[201~"] + (
                [["enter"]] if accepted else []), effects


def queued_guards():
    for case in ("skip", "stop", "open-stop", "changed", "draft"):
        with scripted("codex") as (phone, server, effects, frames):
            folded, opened = (ask("codex", "one-" + name) for name in ("0-folded", "1-open"))
            server.change(status="working", text=opened if case == "open-stop" else folded)
            first = question(phone, "1/1")
            if case.endswith("stop"):
                if case == "open-stop":
                    frames.append(("working", folded))
                frames.append(("idle", editor("codex")))
                phone.act("stop")
                assert effects == (["\x1b[1;2C"] if case == "open-stop" else []) + [["esc"]]
            elif case == "skip":
                frames.extend([("working", opened), ("working", editor("codex"))])
                phone.act("answer", option="skip", **first)
                assert effects == ["\x1b[1;2D", "\x1d"]
            elif case == "draft":
                server.change(status="working", text=folded.replace("\x1b[2mAsk Codex to do anything", "local"),
                              notify=False)
                phone.act("answer", "rejected", "prompt_changed", option="2", **first)
                assert not effects
            else:
                frames.append(("working", opened.replace("一个星期", "两个星期")))
                phone.act("answer", "rejected", "prompt_changed", option="2", **first)
                assert effects == ["\x1b[1;2D"]


def narrow_plan():
    with scripted("claude") as (phone, server, effects, frames):
        raw = page_screen("claude", "plan-approval")
        server.change(text=raw)
        card = phone.wait_card(state="needs_you")
        prompt = card["prompt"]
        assert card["screen"] and "menu" not in card and "page" not in card
        assert prompt["kind"] == "plan" and len(prompt["options"]) == 1
        assert prompt["options"][0]["role"] == "reject" and not prompt["freeText"]
        frames.append(("idle", editor("claude")))
        phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option=prompt["options"][0]["id"])
        assert effects == [["esc"]]
        phone.wait_card(state="idle", prompt=None)
        path = phone.base / ".claude/plans/example-quiet-harbor.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        sentence = "Move the cache to its own file and keep the tests green."
        path.write_text("# Example\n" + (sentence + "\n") * raw.count(sentence) + "Check the result.")
        server.change(text=raw)
        prompt = phone.wait_card(state="needs_you")["prompt"]
        assert prompt["detail"] == path.read_text() and prompt["freeText"]
        frames.append(("idle", editor("claude")))
        phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option="2")
        assert effects == [["esc"], "2"]


def command_pages():
    for agent, names in (("claude", "status usage config tasks skills plugin fast add-dir effort"),
                         ("agy", "effort changelog diff help hooks tasks")):
        with scripted(agent) as (phone, server, effects, frames):
            for name in names.split():
                raw = page_screen(agent, name)
                frames.extend([("idle", editor(agent, "/" + name)), ("idle", raw)])
                phone.act("send", text="/" + name)
                card = phone.wait_card(state="idle", menu=True)
                assert card["screen"] and "prompt" not in card, name
                token = card["page"]
                if name == "config":
                    # Search can take the first Esc, leaving Settings open.
                    frames.append(("idle", raw))
                frames.append(("idle", editor(agent)))
                phone.act("answer", prompt=token, fp=token, option="esc")
                assert effects[2:] == [["esc"]] * (2 if name == "config" else 1), (name, effects)
                phone.wait_card(state="idle", menu=None)
                effects.clear()


def more_command_pages():
    captures = json.loads((HERE / "prompt_screens/pages2.json").read_bytes())
    for agent, names in (("codex", "apps diff experimental hooks agents mention warnings"),
                         ("agy", "skills artifact"), ("claude", "usage fast plugin usage-end artifacts changelog")):
        with scripted(agent) as (phone, server, effects, frames):
            for name in names.split():
                raw = "\n".join(captures[agent + "-" + name])
                command = "/" + name.removesuffix("-end")
                frames.append(("idle", editor(agent, command)))
                # The editor may repaint empty before the page arrives.
                delay = name in ("plugin", "fast")
                frames.append(("idle", editor(agent) if delay else raw))
                phone.act("send", text=command)
                if delay:
                    time.sleep(.25)
                    server.change(status="idle", text=raw)
                card = phone.wait_card(menu=True, state="idle")
                assert card["screen"] and "prompt" not in card
                if name == "diff":
                    assert "Diff" in card["screen"][0]
                token = card["page"]
                if name == "apps":
                    desk = Phone(phone.base, server, "desk")
                    try:
                        assert "page" not in desk.wait_card(state="needs_you")
                    finally:
                        desk.finish()
                frames.append(("idle", editor(agent)))
                phone.act("answer", prompt=token, fp=token, option="esc")
                assert effects[1:] == [["enter"], ["esc"]], name
                phone.wait_card(menu=None, page=None)
                effects.clear()
            if agent == "agy":
                # The first Esc has restored the editor. A second would
                # open Rewind, even if the next send asks to close first.
                frames.extend([("idle", editor(agent, "/effort")), ("idle", page_screen("agy", "effort"))])
                phone.act("send", text="/effort")
                token = phone.wait_card(menu=True)["page"]
                restored = "\n".join(captures["agy-resume"])
                frames.append(("blocked", restored))  # status may lag the editor
                phone.act("answer", prompt=token, fp=token, option="esc")
                server.change(status="idle", text=restored)
                phone.wait_card(menu=None, page=None, state="idle")
                frames.extend([("idle", editor(agent, "next")), ("idle", editor(agent))])
                phone.act("send", text="next", close=True)
                assert effects[2:] == [["esc"], "\x1b[200~next\x1b[201~", ["enter"]]


def unknown_command():
    captures = json.loads((HERE / "prompt_screens/pages2.json").read_bytes())
    raw = "\n".join(captures["codex-memory"])
    with scripted("codex") as (phone, server, effects, frames):
        request = dict(text="/memory", nonce="not_offered", madeAt=stamp())
        frames.extend(("idle", view) for view in (editor("codex", "/memory"), raw, editor("codex")))
        error = phone.act("send", "rejected", "unknown_command", **request)
        assert "命令" in error["message"]
        assert phone.act("send", "rejected", "unknown_command", **request) == error
        assert effects == ["\x1b[200~/memory\x1b[201~", ["enter"], ["ctrl+c"]]
        frames.extend([("idle", editor("codex", "next")), ("idle", editor("codex"))])
        phone.act("send", text="next")
        assert effects[-1] == ["enter"]
        for changed in (raw.replace("'/memory'", "'/another'"), raw.replace("m/memory", "m/memory extra"),
                        raw.replace("Unrecognized", "Recognized")):
            assert changed != raw
            server.change(status="idle", text=editor("codex"))
            frames.extend([("idle", editor("codex", "/memory")), ("idle", changed)])
            phone.act("send", text="/memory")
            assert effects[-1] == ["enter"]
        server.change(status="idle", text=raw)
        phone.act("send", "rejected", "draft", text="hello")
        assert effects.count(["ctrl+c"]) == 1


def unfamiliar_pages():
    with scripted("claude") as (phone, server, effects, frames):
        raw = "Garden report\n12:01  ⠼  41%\nResults"
        server.change(text=raw)
        card = phone.wait_card(state="needs_you")
        assert "page" not in card and "menu" not in card
        refused = phone.act("send", "rejected", "prompt_pending", text="next", close=True)
        assert "canClose" not in refused and not effects
        server.change(status="idle", text=editor("claude"))
        phone.wait_card(state="idle", menu=None)
        frames.extend([("idle", editor("claude", "/details")), ("blocked", "Sign in to continue\nChoose account")])
        phone.act("send", text="/details")
        card = phone.wait_card(state="needs_you")
        assert card["screen"] and not {"menu", "prompt", "page"}.intersection(card)
        assert effects == ["\x1b[200~/details\x1b[201~", ["enter"]]
        effects.clear()
        # A navigation footer lets us exercise identity and repeated Esc.
        raw = "▔"*72 + "\n" + raw + "\n  ←/→ to switch · esc to close"
        for end in ("editor", "trust", "limit", "draft", "replaced", "send"):
            server.change(status="idle", text=editor("claude"))
            phone.wait_card(state="idle", menu=None)
            frames.extend([("idle", editor("claude", "/details")), ("idle", raw)])
            phone.act("send", text="/details")
            card = phone.wait_card(menu=True, state="idle")
            token = card["page"]
            assert card["screen"] and "prompt" not in card
            server.change(status="idle", text=raw.replace("41%", "55%"), notify=False)
            answer = dict(prompt=token, fp=token, option="esc")
            if end == "replaced":
                server.change(status="idle", text=raw.replace("Garden report", "Other"), notify=False)
                phone.act("answer", "rejected", "stale", **answer)
                assert not effects[2:]
                effects.clear()
                continue
            if end == "send":
                frames.extend(("idle", editor("claude", text)) for text in ("", "next", ""))
                phone.act("send", text="next", close=True)
                assert effects[2:] == [["esc"], "\x1b[200~next\x1b[201~", ["enter"]]
                continue
            # A search can eat the first Esc while leaving this page open.
            frames.append(("idle", raw.replace("41%", "55%")))
            if end == "limit":
                frames.extend([("idle", raw.replace("41%", "55%"))] * 3)
                phone.act("answer", "unknown", "prompt_pending", **answer)
            elif end == "trust":
                frames.append(("blocked", trust_screen("claude")))
                phone.act("answer", "unknown", "prompt_pending", **answer)
                assert "page" not in phone.wait_card(state="needs_you", menu=None)
            elif end == "draft":
                frames.append(("idle", editor("claude", "local")))
                phone.act("answer", "unknown", "draft", **answer)
            else:
                frames.append(("idle", editor("claude")))
                phone.act("answer", **answer)
            assert effects[2:] == [["esc"]] * (4 if end == "limit" else 2), (end, effects)
            effects.clear()


def scrolling_menu():
    def view(offset, changed=False):
        labels = ["Birch", "Apple", "Lime", "Peach", "Cherry", "Plum"]
        if changed:
            labels[2] = "Pear"
        lines = [f"{'›' if i == offset else ' '} {i+1}. {labels[i]}" for i in range(offset, offset+4)]
        return "\n".join(["  Garden varieties", "", "↑", *lines, "↓", "  enter select · esc back"])

    for changed in (False, True):
        with scripted("codex") as (phone, server, effects, frames):
            server.change(status="idle", text=view(0))
            prompt = phone.wait_card(state="needs_you")["prompt"]
            frames.extend([("idle", view(1)), ("idle", view(2, changed))])
            if not changed:
                frames.append(("idle", editor("codex")))
            args = ("rejected", "prompt_changed") if changed else ()
            phone.act("answer", *args, prompt=prompt["id"], fp=prompt["fp"], option="3")
            assert effects == [["down"], ["down"]] + ([] if changed else [["enter"]]), effects


def child_menus():
    with scripted("codex") as (phone, server, effects, frames):
        frames.extend([("idle", captured("codex", "model-typed")),
                       ("blocked", captured("codex", "model-open"))])
        phone.act("send", text="/model")
        first = phone.wait_card(menu=True)["prompt"]
        frames.append(("blocked", captured("codex", "model2-open")))
        started = clock()
        phone.act("answer", prompt=first["id"], fp=first["fp"], option="1")
        assert clock()-started < 1
        def reasoning(_):
            return phone.cards[TID].get("prompt", {}).get("title", "").startswith("Select Reasoning")
        if not reasoning(None):
            phone.get("inbox", reasoning)
        card = phone.cards[TID]
        assert card["menu"] and card["state"] == "idle"
        second = card["prompt"]
        assert second["id"] != first["id"] and second["options"][3]["current"]
        frames.extend([("blocked", captured("codex", "model2-down")),
                       ("blocked", captured("codex", "model2-last")), ("blocked", trust_screen("codex"))])
        phone.act("answer", prompt=second["id"], fp=second["fp"], option="6")
        assert effects[2:] == [["enter"], ["down"], ["down"], ["enter"]]
        assert phone.wait_card(state="needs_you", menu=None)["prompt"]["kind"] == "approval"

    for agent, child in (("agy", captured("agy", "usage-open")),
                         ("claude", "An unfamiliar screen\nMore details")):
        with scripted(agent) as (phone, server, effects, frames):
            server.change(text=captured(agent, "mcp-open"))
            prompt = phone.wait_card(state="needs_you")["prompt"]
            frames.append(("blocked", child))
            started = clock()
            phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option="1")
            duration = clock() - started
            assert duration < 1.5 and (agent != "claude" or duration >= .3), duration
            assert effects == [["enter"]]
            # After a recognized page, even returning to the very same
            # list is a new appearance, with new usable buttons.
            if agent == "agy":
                phone.wait_card(prompt=None)
                server.change(text=captured(agent, "mcp-open"))
                phone.get("inbox", lambda _: "prompt" in phone.cards[TID])
                assert phone.cards[TID]["prompt"]["id"] != prompt["id"]


def delayed_menu():
    with scripted("agy") as (phone, server, effects, frames):
        typed = captured("agy", "model-typed")
        menu = captured("agy", "model-open")
        echo = "> /model\n\n" + editor("agy")
        frames.extend([("idle", typed), ("idle", typed)])
        phone.act("send", text="/model")
        time.sleep(1)
        server.change(status="idle", text=echo)
        eventually(lambda: echo in server.reads)
        time.sleep(2.25)
        server.change(text=menu)
        assert phone.wait_card(menu=True, state="idle")["prompt"]["kind"] == "menu"
        assert effects[-1] == ["enter"]
        # Claude counts some of these commands as a short turn of their own.
        # What opens after it can be closed, a list there stays a question.
        server.change(status="idle", text=editor("agy"))
        phone.wait_card(menu=None, state="idle", prompt=None)
        frames.extend([("idle", typed), ("working", echo)])
        phone.act("send", text="/model")
        eventually(lambda: echo in server.reads)
        time.sleep(.3)
        server.change(status="idle", text=captured("agy", "usage-open"))
        assert phone.wait_card(menu=True)["page"]
        for status, text in (("idle", echo.replace("/model", "/models")), ("working", echo),
                             ("blocked", trust_screen("agy"))):
            server.change(status="idle", text=editor("agy"))
            phone.wait_card(menu=None, state="idle", prompt=None)
            server.reads.clear()
            frames.extend([("idle", typed), (status, text)])
            phone.act("send", text="/model")
            eventually(lambda: text in server.reads)
            if status == "working":
                phone.wait_card(state="working")
            if status == "blocked":
                phone.wait_card(state="needs_you")
            server.change(text=menu)
            phone.get("inbox", lambda _: phone.cards[TID].get("prompt", {}).get("kind") == "menu")
            assert phone.cards[TID]["state"] == "needs_you" and "menu" not in phone.cards[TID]


def open_panel(phone, effects, frames, agent, command, panel):
    frames.extend([("idle", editor(agent, command)), ("blocked", panel)])
    phone.act("send", text=command)
    phone.wait_card(menu=True)
    assert effects == ["\x1b[200~" + command + "\x1b[201~", ["enter"]]
    effects.clear()


def close_navigation():
    for agent, pages in (
            ("claude", ["▔"*80 + "\n  Rewind\n\n  enter to continue · esc to cancel"]),
            ("agy", [captured("agy", "skills-open")]),
            ("codex", [captured("codex", name+"-open") for name in ("model2", "model")])):
        with scripted(agent) as (phone, server, effects, frames):
            command = {"claude": "/rewind", "agy": "/skills", "codex": "/model"}[agent]
            open_panel(phone, effects, frames, agent, command, pages[0])
            refused = phone.act("send", "rejected", "prompt_pending", text="next")
            assert refused["canClose"] and 0 < len(refused["screen"]) <= 14
            phone.send("outcome", nonces=[refused["nonce"]])
            assert phone.outcome(refused["nonce"], "rejected", "prompt_pending") == refused
            phone.act("send", "rejected", "changed", close=True, key="stale", text="next")
            for bad in (None, "true", 1, {}):
                phone.act("send", "rejected", "invalid", close=bad, text="next")
            assert not effects
            frames.extend(("blocked", page) for page in pages[1:])
            frames.extend([("idle", editor(agent, "      ")), ("idle", editor(agent, "next")), ("idle", editor(agent))])
            request = dict(text="next", nonce="close_test", madeAt=stamp())
            sent = phone.act("send", close=True, **request)
            assert phone.act("send", close=True, **request) == sent
            phone.act("send", "rejected", "mismatch", **request)
            assert effects == [["esc"]]*len(pages) + ["\x1b[200~next\x1b[201~", ["enter"]]
            # A stale close request must not open Rewind on an empty editor.
            effects.clear()
            phone.act("send", close=True, mode="fill", text="next")
            assert effects == ["\x1b[200~next\x1b[201~"]


def close_limits():
    with scripted("claude") as (phone, server, effects, frames):
        open_panel(phone, effects, frames, "claude", "/config", captured("claude", "config-open"))
        frames.extend([("blocked", captured("claude", "config-open"))] * 4)
        refused = phone.act("send", "rejected", "prompt_pending", close=True, text="next")
        assert refused["canClose"] and effects == [["esc"]]*4
        effects.clear()
        server.change(status="idle", text=editor("claude"))
        phone.wait_card(menu=None)
        open_panel(phone, effects, frames, "claude", "/help", captured("claude", "help-open"))
        # The same page is painted for several reads after Esc. Wait for
        # the actual next frame instead of sending another key.
        nonce = phone.issue("send", close=True, text="next")
        eventually(lambda: effects)
        server.change(text="Background update\n" + captured("claude", "help-open"))
        time.sleep(.3)
        server.change(status="idle", text=editor("claude", "local"))
        draft = phone.outcome(nonce, "rejected", "draft")
        assert draft["draft"] == "local" and effects == [["esc"]]
        effects.clear()
        server.change(status="idle", text=editor("claude"))
        phone.wait_card(menu=None)
        open_panel(phone, effects, frames, "claude", "/model", captured("claude", "model-open"))
        frames.append(("blocked", trust_screen("claude")))
        refused = phone.act("send", "rejected", "prompt_pending", close=True, text="next")
        assert "canClose" not in refused and effects == [["esc"]]


def close_questions():
    for agent, name in (("claude", "question"), ("agy", "question"), ("codex", "cmd")):
        with scripted(agent) as (phone, server, effects, frames):
            sample = HERE / "prompt_screens/real" / (agent+"-"+name+".json")
            for view in (trust_screen(agent), json.loads(sample.read_bytes())["ansi"]):
                server.change(text=view)
                for close in (False, True):
                    denied = phone.act("send", "rejected", "prompt_pending", text="no", close=close)
                    assert denied["screen"] and "canClose" not in denied
            assert not effects


def close_replaced():
    for transition in ("editor", "unseen", "direct"):
        with scripted("claude") as (phone, server, effects, frames):
            open_panel(phone, effects, frames, "claude", "/help", captured("claude", "help-open"))
            if transition == "editor":
                server.change(status="idle", text=editor("claude"))
                phone.wait_card(menu=None)
            server.change(text=captured("claude", "model-open"), notify=transition != "unseen")
            if transition != "unseen":
                assert phone.wait_card(state="needs_you")["prompt"]["kind"] == "menu"
            for asked in ({"close": True}, {}):
                refused = phone.act("send", "rejected", "prompt_pending", text="next", **asked)
                assert "canClose" not in refused and not effects, (transition, asked)


def close_redraw():
    for name in ("help", "model"):
        with scripted("claude") as (phone, server, effects, frames):
            before = captured("claude", name + "-open")
            open_panel(phone, effects, frames, "claude", "/" + name, before)
            server.truncated = server.bad_detection = True
            server.sources.clear()
            if name == "model":
                # The inbox can see the cut before the request even arrives.
                server.reads.clear()
                server.event()
                eventually(lambda: len(server.reads) >= 2)
                server.sources.clear()
            n = phone.issue("send", close=True, text="next")
            eventually(lambda: "detection" in server.sources)
            assert not effects
            frames.extend(("idle", editor("claude", text)) for text in ("", "next", ""))
            server.truncated = server.bad_detection = False
            phone.outcome(n)
            assert effects == [["esc"], "\x1b[200~next\x1b[201~", ["enter"]]


cases = [timed_queue, queue_quiet, queue_disconnected, more_command_pages, unknown_command, agy_questions, agy_write_in,
         long_questions, answer_inbox, queued_questions, queued_other, queued_guards, paste_repaints, paste_changes,
         plan_and_transcript, narrow_plan, command_pages, unfamiliar_pages,
         menu_answers, drawer_page, answer_pages, settings_page, page_of_its_own, page_replaced, scrolling_menu, send_drafts, send_sure, child_menus,
         delayed_menu, close_navigation, close_limits, close_questions, close_replaced, close_redraw]
