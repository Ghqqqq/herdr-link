"""Ordinary use and its recipient guards, against the fake Herdr only."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from daily_cases import ask, captured, editor, open_panel, question, scripted
from run_codex_sessions import rollout, store, window
from run_worker import NEW, OTHER, TID, eventually, fixture, pane, stamp


@contextmanager
def same_title(*, two=False):
    panes = {TID: window("grove")}
    if two:
        panes[OTHER] = window("grove", OTHER)
    with fixture(real_worker=True, panes=panes) as (phone, server):
        for name in ("north", "south"):
            store(phone.base / ".custom", name, cwd=f"/{name}/grove")
            rollout(phone.base / ".custom", name, cwd=f"/{name}/grove")
        for tid, name in zip(panes, ("north", "south")):
            panes[tid]["terminal_title_stripped"] = "Find peaches | grove"
            panes[tid]["scroll"]["viewport_rows"] = 80
            server.change(tid, "idle", area(name) + editor("codex"), notify=False)
        server.event()
        for tid, name in zip(panes, ("north", "south")):
            phone.wait_card(tid, feed="ready", path=f"/{name}/grove")
        yield phone, server


def area(name):
    return f"• Look in section {name} for ripe peaches.\n"


def folded(agent, text):
    """A long message as the three editors draw it."""
    if agent == "codex":
        return editor(agent, f"\x1b[38;5;6m[Pasted Content {len(text)} chars]\x1b[0m")
    lines = text.count("\n") + (agent == "agy" and not text.endswith("\n"))
    return editor(agent, f"[Pasted text #1 +{lines} lines]").replace("? for shortcuts", "paste again to expand")


def beside_viewer(text, *, pad=""):
    """The file column of Codex, focused, to the right of its conversation."""
    from prompts import _SGR, _cells
    rows = text.replace("\r", "").split("\n")
    width = max(_cells(_SGR.sub("", row)) for row in rows) + 2
    side = [" demo.html  ×    +  ›" + pad, *[" "] * (len(rows) - 2), " esc close · c copy path · p show path"]
    return "\n".join(row + "\x1b[0m" + " " * (width - _cells(_SGR.sub("", row))) + "\x1b[2m│\x1b[0m" + column
                     for row, column in zip(rows, side))


def slow_clear(server, agent, delay, *, tid=TID, draft="", draw=editor, strip_escape=False):
    """Keep displaying the submitted text until the assistant clears it."""
    reply = server.reply
    submitted = []
    clear_at = None

    def paint(method, params):
        nonlocal draft, clear_at
        if tid in server.panes and params.get("pane_id") == server.panes[tid]["pane_id"]:
            if method == "pane.read" and clear_at is not None and time.monotonic() >= clear_at:
                draft, clear_at = "", None
                server.screens[tid] = editor(agent)
            if method == "pane.send_text":
                assert clear_at is None
                text = params["text"]
                assert text.startswith("\x1b[200~") and text.endswith("\x1b[201~")
                draft += text[6:-6]
                server.screens[tid] = draw(agent, draft)
                return {}
            if method == "pane.send_keys":
                assert params["keys"] == ["enter"] and draft and clear_at is None
                submitted.append(draft)
                clear_at = time.monotonic() + delay
                echo = draft.removeprefix(" ") if strip_escape else draft
                server.change(tid, "idle" if draft.startswith("/") else "working", draw(agent, echo), notify=False)
                return {}
        return reply(method, params)

    server.reply = paint
    return submitted


class CodexPaths(unittest.TestCase):
    def test_first_word(self):
        with scripted("codex") as (phone, server, effects, frames):
            for text in ("/Users 是什么目录？", "/tmp here", "/src/main", "/a.b", "/aB", "/目录"):
                with self.subTest(text=text):
                    frames.extend([("idle", editor("codex", " " + text)), ("idle", editor("codex"))])
                    phone.act("send", text=text)
                    self.assertEqual(effects[-2:], ["\x1b[200~ " + text + "\x1b[201~", ["enter"]])
            for text in ("/model", "/compact /Users", "/newthing A.b", "/prompts:My.task", " /Users"):
                phone.act("send", mode="fill", text=text)
                self.assertEqual(effects[-1], "\x1b[200~" + text + "\x1b[201~")
        for agent in ("claude", "agy"):
            with scripted(agent) as (phone, _, effects, _):
                phone.act("send", mode="fill", text="/Users")
                self.assertEqual(effects, ["\x1b[200~/Users\x1b[201~"])

    def test_launch(self):
        with fixture(real_worker=True, start_screen=editor("codex")) as (phone, server):
            submitted = slow_clear(server, "codex", .6, tid=NEW, strip_escape=True)
            key = phone.act("launch", "pending", kind="codex", text="/Users question")["nonce"]
            phone.outcome(key)
            phone.wait_card(NEW, agent="codex")
            phone.act("send", id=NEW, text="next")
            self.assertEqual(submitted, [" /Users question", "next"])

    def test_full_size_paste(self):
        with scripted("codex") as (phone, _, effects, frames):
            text = "/Users " + "x" * (16384 - 7)
            chip = "\x1b[38;5;6m[Pasted Content 16385 chars]\x1b[0m"
            frames.extend([("idle", editor("codex", chip)), ("idle", editor("codex"))])
            phone.act("send", text=text)
            self.assertEqual(effects, ["\x1b[200~ " + text + "\x1b[201~", ["enter"]])

    def test_only_one_space(self):
        with scripted("codex") as (phone, server, effects, frames):
            frames.extend([("idle", editor("codex", "/Users")), ("idle", editor("codex"))])
            phone.act("send", text="/Users", sure=True)
            self.assertEqual(effects, ["\x1b[200~ /Users\x1b[201~", ["enter"]])
            frames.append(("idle", editor("codex", "  /Users")))
            phone.act("send", "unknown", "draft", text="/Users")
            self.assertEqual(effects[2:], ["\x1b[200~ /Users\x1b[201~"])

    def test_join(self):
        with scripted("codex") as (phone, server, effects, frames):
            for gap in (" ", ""):
                server.screens[TID] = editor("codex", "local")
                frames.extend([("idle", editor("codex", "local\n" + gap + "/Users")), ("idle", editor("codex"))])
                phone.act("send", text="/Users", mac=dict(do="join", text="local"))
                self.assertEqual(effects[-2:], ["\x1b[200~\n /Users\x1b[201~", ["enter"]])

    def test_record(self):
        with fixture(auto_record=False) as (phone, server):
            phone.send("feed.open", id=TID)
            phone.get("feed.snapshot")
            for i, gap in enumerate(("", " ")):
                text = f"/src/{i}"
                key = phone.act("send", text=text)["nonce"]
                server.items[TID].extend([
                    dict(kind="user", id=f"other{i}", text="  " + text, at=stamp()),
                    dict(kind="user", id=f"match{i}", text=gap + text, at=stamp())])
                items = phone.get("feed.delta")["items"]
                self.assertEqual([item.get("nonce") for item in items], [None, key])


class OrdinaryUse(unittest.TestCase):
    def test_back_to_back(self):
        for agent in ("claude", "codex", "agy"):
            for delay in (0, .05, .2, .6, 1.5):
                with self.subTest(agent=agent, delay=delay), scripted(agent) as (phone, server, effects, _):
                    submitted = slow_clear(server, agent, delay)
                    messages = [f"message {n}" for n in range(5)]
                    for text in messages:
                        phone.act("send", text=text)
                    self.assertEqual(submitted, messages)
                    self.assertFalse(effects)

    def test_folded_back_to_back(self):
        for agent in ("claude", "codex", "agy"):
            for end in ("", "\n") if agent == "agy" else ("",):
                with self.subTest(agent=agent, end=end), scripted(agent) as (phone, server, _, _):
                    submitted = slow_clear(server, agent, .4, draw=folded)
                    messages = [("\n".join(f"{n}: a line of the long message {i}" for i in range(40))) + end
                                for n in range(3)]
                    for text in messages:
                        phone.act("send", text=text)
                    self.assertEqual(submitted, messages)

    def test_answer_behind_viewer(self):
        panel = json.loads((HERE / "prompt_screens/real/codex-cmd.json").read_bytes())["ansi"]
        for pad, delay in (("", 0), ("  ", 0), ("", .15), ("  ", .6)):
            with self.subTest(pad=pad, delay=delay), scripted("codex") as (phone, server, _, _):
                server.panes[TID]["rect"] = dict(server.panes[TID].get("rect", {}), width=220, height=panel.count("\n") + 1)
                server.change(status="blocked", text=beside_viewer(panel, pad=pad))
                phone.get("inbox", lambda _: phone.cards[TID].get("prompt"))
                prompt = phone.cards[TID]["prompt"]
                reply, keys, closed = server.reply, [], None

                def paint(method, params):
                    nonlocal closed
                    if method in ("pane.send_keys", "pane.send_text"):
                        keys.append(params.get("keys", params.get("text")))
                        if keys[-1] == ["esc"]:
                            closed = time.monotonic() + delay
                        else:
                            server.change(status="working", text=editor("codex"), notify=False)
                        return {}
                    if method == "pane.read" and closed and time.monotonic() >= closed:
                        server.screens[TID], closed = panel, None
                    return reply(method, params)

                server.reply = paint
                phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option=prompt["options"][0]["id"])
                self.assertEqual(keys, [["esc"], "y"])

    def test_question_out_of_sight(self):
        """A window as small as the phone makes it: the words of a queued question have left it."""
        frames = json.loads((HERE / "prompt_screens/small-queue.json").read_text())
        folded, opened = frames["folded"], frames["opened"]
        for status in ("working", "blocked"):
            for later in ("answer", "folded again"):
                with self.subTest(status=status, later=later), scripted("codex") as (phone, server, effects, frames):
                    phone.send("hello", client="ios-2")
                    server.panes[TID]["scroll"]["viewport_rows"] = 18
                    start = time.monotonic()
                    frames.append((status, "\n".join(opened)))
                    server.change(status=status, text="\n".join(folded))
                    phone.get("inbox", lambda _: phone.cards[TID].get("prompt"), timeout=8)
                    self.assertGreaterEqual(time.monotonic() - start, 2.9)
                    self.assertEqual(effects, ["\x1b[1;2D"])
                    prompt = phone.cards[TID]["prompt"]
                    self.assertEqual([o["label"] for o in prompt["options"]], ["复用浏览器会话", "第三方中转", "只写提示词", "跳过"])
                    self.assertTrue((prompt.get("note", "") + prompt["title"]).endswith("你希望我按哪一种来做？"))
                    if later == "folded again":
                        # Somebody at the Mac has closed it. It stays as it was left.
                        server.change(status=status, text="\n".join(folded))
                        time.sleep(4)
                        self.assertEqual(effects, ["\x1b[1;2D"])
                        continue
                    frames.extend([(status, "\n".join(opened).replace("› 1.", "  1.").replace("  2. 第", "› 2. 第")), ("working", editor("codex"))])
                    phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option=prompt["options"][1]["id"])
                    self.assertEqual(effects, ["\x1b[1;2D", ["down"], ["enter"]])

    def test_working_line_with_commands_behind_it(self):
        from prompts import _WORK
        row = "• Working (20s • esc to interrupt)"
        for tail in ("", " · 1 backgr…", " · 2 background terminals running · /ps to view"):
            self.assertTrue(_WORK["codex"].fullmatch(row + tail), tail)
        for tail in (" · anything", " · 1 background terminal\n› 1. Yes", " extra"):
            self.assertFalse(_WORK["codex"].fullmatch(row + tail), tail)

    def test_after_join_and_command(self):
        for old, text in (("local", "added"), ("", "/help")):
            with self.subTest(text=text), scripted("claude") as (phone, server, _, _):
                server.screens[TID] = editor("claude", old)
                submitted = slow_clear(server, "claude", .2, draft=old)
                mac = dict(mac=dict(text=old, do="join")) if old else {}
                phone.act("send", text=text, **mac)
                phone.act("send", text="next")
                self.assertEqual(submitted, [old + "\n" + text if old else text, "next"])

    def test_after_first_message(self):
        with fixture(real_worker=True, start_screen=editor("claude")) as (phone, server):
            submitted = slow_clear(server, "claude", .2, tid=NEW)
            key = phone.act("launch", "pending", kind="claude", text="first")["nonce"]
            phone.outcome(key)
            phone.wait_card(NEW, agent="claude")
            phone.act("send", id=NEW, text="next")
            self.assertEqual(submitted, ["first", "next"])

    def test_first_message_names_the_session(self):
        with fixture(real_worker=True, start_screen=editor("agy"), late_ref=True) as (phone, server):
            submitted = slow_clear(server, "agy", .6, tid=NEW)
            nonce = phone.act("launch", "pending", kind="agy", text="first")["nonce"]
            key = phone.wait_card(NEW, agent="agy")["key"]
            phone.outcome(nonce)
            server.panes[NEW]["agent_session"] = pane(NEW, "agy")["agent_session"]
            server.event(tid=NEW)
            phone.wait_card(NEW, was=key)
            phone.act("send", id=NEW, text="next")
            self.assertEqual(submitted, ["first", "next"])

    def test_working_repaint_and_control_prose(self):
        with scripted("claude") as (phone, server, effects, frames):
            prose = "The guide says Press Enter to continue.\n"
            server.change(status="working", text=prose + editor("claude"))
            frames.extend([("working", " "), ("working", editor("claude"))])
            key = phone.issue("send", text="continue")
            eventually(lambda: effects)
            time.sleep(.35)
            server.change(status="working", text=prose + editor("claude", "continue"))
            phone.outcome(key)
            self.assertEqual(effects, ["\x1b[200~continue\x1b[201~", ["enter"]])

    def test_slow_snapshot(self):
        with fixture() as (phone, server):
            server.change()
            prompt = phone.prompt()
            server.snapshot_delay = .135
            phone.act("answer", prompt=prompt["id"], fp=prompt["fp"], option="yes")
            self.assertEqual([p["keys"] for _, p, _ in server.effects], [["enter"]])

    def test_slow_queue_snapshot(self):
        with scripted("codex") as (phone, server, effects, frames):
            phone.send("hello", client="ios-2")
            server.change(status="working", text=ask("codex", "timer-0-folded"))
            question(phone, "1/2")
            server.snapshot_delay = .135
            frames.append(("working", ask("codex", "timer-2-open")))
            eventually(lambda: effects, 5)
            self.assertEqual(effects, ["\x1b[1;2D"])

    def test_shell_still_in_front(self):
        for agent in ("codex", "agy"):
            with self.subTest(agent=agent), fixture(foreground={NEW: None}, late_ref=True) as (phone, server):
                key = phone.act("launch", "pending", kind=agent, text="first")["nonce"]
                eventually(lambda: NEW in server.panes and server.panes[NEW]["agent"] == agent)
                time.sleep(.35)
                server.foreground[NEW] = agent
                phone.outcome(key)
                self.assertEqual([m for m, _, _ in server.effects[2:]], ["pane.send_text", "pane.send_keys"])

    def test_send_from_launch_card(self):
        for agent in ("codex", "agy"):
            with self.subTest(agent=agent), fixture(foreground={NEW: None}, late_ref=True) as (phone, server):
                phone.act("launch", kind=agent)
                key = phone.wait_card(NEW, agent=agent)["key"]
                server.foreground[NEW] = agent
                server.panes[NEW]["agent_session"] = pane(NEW, agent)["agent_session"]
                server.event(tid=NEW)
                phone.get("inbox", lambda _: phone.cards[NEW]["key"] != key)
                self.assertEqual(phone.cards[NEW].get("was"), key)
                phone.act("send", id=NEW, key=key, text="queued")
                self.assertEqual([item["text"] for item in server.items[NEW]], ["queued"])

    def test_send_before_launch_card_refresh(self):
        with fixture(foreground={NEW: None}, late_ref=True) as (phone, server):
            phone.act("launch", kind="agy")
            key = phone.wait_card(NEW, agent="agy")["key"]
            server.foreground[NEW] = "agy"
            server.panes[NEW]["agent_session"] = pane(NEW, "agy")["agent_session"]
            phone.act("send", id=NEW, key=key, text="queued")
            phone.wait_card(NEW, was=key)
            self.assertEqual([item["text"] for item in server.items[NEW]], ["queued"])

    def test_first_id_before_start_reply(self):
        for outcome in ("success", "mismatch", "failure"):
            with self.subTest(outcome=outcome), fixture(foreground={NEW: None}, late_ref=True) as (phone, server):
                reply = server.reply

                def hold_start(method, params):
                    result = reply(method, params)
                    if method == "agent.start":
                        server.allow.wait(5)
                        if outcome == "failure":
                            return dict(error=dict(code="unavailable"))
                        result["agent"]["foreground_process_group_id"] = 444 if outcome == "mismatch" else 333
                    return result

                server.reply = hold_start
                launch = phone.issue("launch", kind="codex")
                try:
                    key = phone.wait_card(NEW, agent="codex")["key"]
                    server.foreground[NEW] = "codex"
                    server.panes[NEW]["agent_session"] = pane(NEW)["agent_session"]
                    server.event(tid=NEW)
                    phone.get("inbox", lambda _: phone.cards[NEW]["key"] != key)
                    self.assertNotIn("was", phone.cards[NEW])
                finally:
                    server.allow.set()
                phone.get("result", lambda m: m["nonce"] == launch)
                if outcome == "success":
                    phone.act("send", id=NEW, key=key, text="queued")
                    phone.wait_card(NEW, was=key)
                    self.assertEqual([item["text"] for item in server.items[NEW]], ["queued"])
                else:
                    phone.act("send", "rejected", "changed", id=NEW, key=key, text="queued")
                    self.assertFalse(server.items[NEW])

    def test_missing_early_title(self):
        with same_title() as (phone, server):
            reply = server.reply
            writes = []

            def repaint(method, params):
                if method == "pane.send_text":
                    writes.append((method, time.monotonic()))
                    server.screens[TID] = area("north") + editor("codex", "hello")
                    server.panes[TID]["terminal_title_stripped"] = ""
                    return {}
                if method == "session.snapshot" and writes and time.monotonic() - writes[0][1] >= .1:
                    server.panes[TID]["terminal_title_stripped"] = "Find peaches | grove"
                if method == "pane.send_keys":
                    writes.append((params["keys"], time.monotonic()))
                    return {}
                return reply(method, params)

            server.reply = repaint
            phone.act("send", text="hello")
            self.assertEqual([m for m, _ in writes], ["pane.send_text", ["enter"]])
            self.assertGreaterEqual(writes[1][1] - writes[0][1], .3)

    def test_close_stopped_child(self):
        for agent in ("claude", "codex", "agy"):
            p = pane(TID, agent)
            if agent != "claude":
                p["agent_session"] = None
            with self.subTest(agent=agent), fixture(panes={TID: p}, foreground={TID: None},
                    test_hooks=True, screens={TID: "unknown:$ "}) as (phone, server):
                phone.finish()
                flag = phone.base / "stopped"
                flag.touch()
                phone.start()
                phone.wait_card(state="stopped")
                flag.write_text("resumed")
                phone.act("close", "rejected", "busy")
                self.assertFalse(server.effects)
                flag.write_text("")
                phone.act("close")
                self.assertEqual([m for m, _, _ in server.effects], ["pane.close"])

    def test_close_before_stopped_scan(self):
        for agent in ("codex", "agy"):
            p = dict(pane(TID, agent), agent_session=None)
            with self.subTest(agent=agent), fixture(panes={TID: p}, foreground={TID: None},
                    test_hooks=True) as (phone, server):
                phone.finish()
                (phone.base / "stopped").touch()
                (phone.base / "slow_scan").touch()
                phone.start()
                self.assertEqual(phone.cards[TID]["state"], "idle")
                phone.act("close")
                self.assertEqual([m for m, _, _ in server.effects], ["pane.close"])

    def test_same_title_windows(self):
        with same_title(two=True) as (phone, server):
            reply = server.reply

            def paint(method, params):
                if method in ("pane.send_text", "pane.send_keys"):
                    tid = next(t for t, p in server.panes.items() if p["pane_id"] == params["pane_id"])
                    server.screens[tid] = area("north" if tid == TID else "south") + editor(
                        "codex", params.get("text", "")[6:-6])
                return reply(method, params)

            server.reply = paint
            for tid in (TID, OTHER):
                phone.act("send", id=tid, text="hello")
            self.assertEqual([tid for tid, *_ in server.writes], [TID, TID, OTHER, OTHER])

    def test_close_own_menu(self):
        with scripted("claude") as (phone, server, effects, frames):
            open_panel(phone, effects, frames, "claude", "/model", captured("claude", "model-open"))
            phone.act("close")
            self.assertEqual([m for m, _, _ in server.effects], ["pane.close"])

    def test_close_draft_and_stopped(self):
        for status, text in (("idle", editor("claude", "/tmp/example")), ("stopped", "$ ")):
            with self.subTest(status=status), fixture(real_worker=True, panes={TID: pane(TID, "claude", status)},
                                                      screens={TID: text}) as (phone, server):
                phone.wait_card(state=status)
                phone.act("close")
                self.assertEqual([m for m, _, _ in server.effects], ["pane.close"])

    def test_sure_agy(self):
        with scripted("agy") as (phone, server, effects, frames):
            odd = "An unfamiliar field\nnew prompt > "
            server.change(status="idle", text=odd)
            for text in ("mine", "No media attached"):
                frames.extend([("idle", odd + text), ("idle", odd)])
                phone.act("send", text=text, sure=True)
                self.assertEqual(effects, ["\x1b[200~" + text + "\x1b[201~", ["enter"]])
                effects.clear()


class RecipientGuards(unittest.TestCase):
    def test_replaced_stop_group(self):
        for agent in ("codex", "agy"):
            p = dict(pane(TID, agent, "working"), agent_session=None)
            with self.subTest(agent=agent), fixture(panes={TID: p}) as (phone, server):
                turn = phone.wait_card(state="working")["stateAt"]
                # Invalidate the argv cache before the inbox sees another turn.
                server.panes[TID]["foreground_process_group_id"] = 555
                server.groups[TID] = 555
                phone.act("stop", "rejected", "not_running", turnAt=turn)
                self.assertFalse(server.effects)

    def test_scroll_during_recipient_check(self):
        for operation in ("paste", "close", "idle_close"):
            for live in ("north", "south"):
                with self.subTest(op=operation, live=live), same_title() as (phone, server):
                    key = phone.cards[TID]["key"]
                    if operation == "paste":
                        phone.send("term.open", id=TID, cols=48, rows=30)
                        phone.get("term.ready")
                    reply = server.reply
                    server.sources.clear()

                    def scroll(method, params):
                        result = reply(method, params)
                        if method == "pane.process_info":
                            server.panes[TID]["scroll"]["offset_from_bottom"] = 40
                            server.screens[TID] = area(live) + editor("codex")
                        if method == "pane.read" and params["source"] == "visible":
                            result["read"]["text"] = area("north") + editor("codex")
                        return result

                    server.reply = scroll
                    changed = live == "south"
                    if operation == "paste":
                        phone.send("term.text", id=TID, agent="codex", to=key, n=1, text="old")
                        self.assertEqual(bool(phone.get("term.echo").get("dropped")), changed)
                    else:
                        phone.act("close", "rejected" if changed else "delivered", "changed" if changed else "",
                                  working=operation == "close", key=key)
                    self.assertIn("detection", server.sources)
                    self.assertEqual(len(server.effects), 0 if changed else 1)

    def test_submitted_text_stays(self):
        with scripted("claude") as (phone, server, _, _):
            submitted = slow_clear(server, "claude", 10)
            phone.act("send", text="same")
            start = time.monotonic()
            result = phone.act("send", "rejected", "draft", text="second")
            self.assertEqual(result["draft"], "same")
            self.assertGreater(time.monotonic() - start, 1.8)
            phone.outcome(phone.issue("send", text="third"), "rejected", "draft", timeout=.8)
            self.assertEqual(submitted, ["same"])

    def test_new_draft_after_enter(self):
        for change in ("retyped", "different", "group", "recipient", "fill"):
            with self.subTest(change=change), scripted("claude") as (phone, server, effects, frames):
                same = editor("claude", "same")
                frames.append(("idle", same))
                if change == "fill":
                    phone.act("send", text="same", mode="fill")
                else:
                    frames.append(("idle", same))
                    phone.act("send", text="same")
                effects.clear()
                if change == "retyped":
                    server.reads.clear()
                    server.change(status="idle", text=editor("claude"))
                    eventually(lambda: editor("claude") in server.reads)
                    server.screens[TID] = same
                elif change == "different":
                    server.screens[TID] = editor("claude", "same!")
                elif change == "group":
                    server.groups[TID] = 555
                elif change == "recipient":
                    old = phone.cards[TID]["key"]
                    server.panes[TID]["agent_session"]["value"] = "replacement"
                    server.event()
                    phone.get("inbox", lambda _: phone.cards[TID]["key"] != old)
                key = phone.issue("send", text="next")
                result = phone.outcome(key, "rejected", "draft", timeout=.8)
                self.assertEqual(result["draft"], "same!" if change == "different" else "same")
                self.assertFalse(effects)

    def test_unacknowledged_enter(self):
        with scripted("claude") as (phone, server, effects, frames):
            reply = server.reply

            def lose_reply(method, params):
                result = reply(method, params)
                if method != "pane.send_keys":
                    return result

            server.reply = lose_reply
            frames.extend([("idle", editor("claude", "same"))] * 2)
            phone.act("send", "unknown", "unavailable", text="same")
            phone.outcome(phone.issue("send", text="next"), "rejected", "draft", timeout=.8)
            self.assertEqual(effects, ["\x1b[200~same\x1b[201~", ["enter"]])

    def test_inferred_answer(self):
        panel = json.loads((HERE / "prompt_screens/real/codex-cmd.json").read_bytes())["ansi"]
        with same_title() as (phone, server):
            server.change(text=area("north") + panel)
            prompt = phone.wait_card(state="needs_you")["prompt"]
            server.screens[TID] = area("south") + panel
            phone.act("answer", "rejected", "prompt_changed", prompt=prompt["id"], fp=prompt["fp"], option="1")
            self.assertFalse(server.writes)

    def test_inferred_picker(self):
        from run_engine import request, sources

        with same_title() as (phone, server):
            sources(phone)
            reply = server.reply
            effects = []

            def swap(method, params):
                if method == "pane.send_text":
                    effects.append(params["text"])
                    server.screens[TID] = area("north") + captured("codex", "model-typed")
                    return {}
                if method == "pane.send_keys":
                    effects.append(params["keys"])
                    server.change(text=area("south") + captured("codex", "model-open"))
                    return {}
                return reply(method, params)

            server.reply = swap
            key = phone.issue("engine.set", **request(phone, effort="persistent"))
            result = phone.get("result", lambda r: r["nonce"] == key, timeout=6)
            self.assertNotEqual(result["status"], "delivered")
            self.assertEqual(effects, ["\x1b[200~/model\x1b[201~", ["enter"]])

    def test_ambiguous_terminal(self):
        with fixture(real_worker=True, panes={TID: window("Earlier task | grove")}) as (phone, server):
            old = phone.cards[TID]["key"]
            for name in ("north", "south"):
                store(phone.base / ".custom", name)
            server.panes[TID]["terminal_title_stripped"] = "Find peaches | grove"
            server.change(status="idle", text=editor("codex"))
            phone.get("inbox", lambda _: phone.cards[TID]["key"] != old)
            phone.send("term.open", id=TID, cols=48, rows=30)
            phone.get("term.ready")
            phone.send("term.text", id=TID, agent="codex", to=old, n=1, text="old")
            self.assertTrue(phone.get("term.echo").get("dropped"))
            self.assertFalse(server.effects)
            phone.send("term.text", id=TID, agent="codex", to=phone.cards[TID]["key"], n=2, text="here")
            self.assertFalse(phone.get("term.echo").get("dropped"))
            self.assertEqual(len(server.effects), 1)

    def test_unrelated_panel_after_esc(self):
        for panel in (captured("claude", "model-open"), "Confirm an unexpected action?\nEnter to continue"):
            with self.subTest(panel=panel[:8]), scripted("claude") as (phone, server, effects, frames):
                open_panel(phone, effects, frames, "claude", "/help", captured("claude", "help-open"))
                frames.append(("blocked", panel))
                key = phone.issue("send", close=True, text="next")
                reply = phone.get("result", lambda m: m["nonce"] == key)
                self.assertEqual(effects, [["esc"]])
                self.assertEqual((reply["status"], reply["code"]), ("rejected", "prompt_pending"))
                self.assertNotIn("canClose", reply)

    def test_group_changed_before_first_id(self):
        for agent in ("codex", "agy"):
            with self.subTest(agent=agent), fixture(panes={TID: dict(pane(TID, agent), agent_session=None)}) as (phone, server):
                key = phone.cards[TID]["key"]
                server.groups[TID] = 555
                server.panes[TID]["agent_session"] = pane(TID, agent)["agent_session"]
                phone.act("send", "rejected", "changed", key=key, text="old")
                server.event()
                phone.get("inbox", lambda _: phone.cards[TID]["key"] != key)
                self.assertNotIn("was", phone.cards[TID])
                self.assertFalse(server.effects)

    def test_live_close_and_terminal(self):
        for op in ("close", "working", "terminal"):
            with self.subTest(op=op), same_title() as (phone, server):
                key = phone.cards[TID]["key"]
                server.screens[TID] = area("south") + editor("codex")
                if op == "terminal":
                    phone.send("term.open", id=TID, cols=48, rows=30)
                    phone.get("term.ready")
                    phone.send("term.text", id=TID, agent="codex", to=key, n=1, text="old")
                    self.assertTrue(phone.get("term.echo").get("dropped"))
                else:
                    phone.act("close", "rejected", "changed", working=op == "working", key=key)
                self.assertFalse(server.effects)

    def test_sure_agy_local_attachment(self):
        with scripted("agy") as (phone, server, effects, frames):
            odd = "An unfamiliar field\nnew prompt > "
            server.change(status="idle", text=odd)
            frames.append(("idle", "▸ 📎 1 media attached  (ctrl+o to expand)\n" + odd + "mine"))
            phone.act("send", "unknown", "draft", text="mine", sure=True)
            self.assertEqual(effects, ["\x1b[200~mine\x1b[201~"])


if __name__ == "__main__":
    unittest.main()
