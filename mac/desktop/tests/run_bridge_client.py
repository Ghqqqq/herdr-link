"""The actual stdio worker and desktop client, using only a private fake socket."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parents[1] / "bridge"
sys.path[:0] = [str(HERE.parent / "desk"), str(BRIDGE / "tests")]
import bridge_client
from bridge_client import BridgeClient
from run_worker import NEW, OTHER, SHELL, TID, Phone, Server, eventually, line, pane, scratch

clock = time.monotonic
delays = []


def pump(client):
    start = clock()
    changed = client.pump()
    delays.append(clock() - start)
    assert delays[-1] < .005, delays[-1]
    return changed


def wait(client, condition, timeout=4):
    end = clock() + timeout
    while clock() < end:
        if condition():
            return
        select.select([client.fileno()], [], [], .02)
        pump(client)
    raise AssertionError("client condition timed out")


def done(client, ticket, state="done"):
    wait(client, lambda: ticket.state != "sending")
    assert ticket.state == state, (ticket.state, ticket.message)
    return ticket


def card(client, tid=OTHER):
    return next((c for c in client.sessions if c["id"] == tid), {})


def frame(name):
    path = BRIDGE / "tests/prompt_screens/real" / (name + ".json")
    return json.loads(path.read_bytes())["ansi"]


@contextmanager
def fixture(*, override=False):
    with scratch() as home, Server(home / "h") as server:
        server.real_worker = True
        server.panes["term_home"] = dict(pane("term_home", None), tokens={"hd_home": "1"})
        server.panes["term_label"] = dict(pane("term_label", None), label="Herdr · 首页")
        server.panes["term_boot"] = pane("term_boot", None)
        server.screens["term_boot"] = "$"
        thread = threading.Thread(target=server.serve_forever, args=(.025,), daemon=True)
        thread.start()
        env = dict(PATH="/usr/bin:/bin", HOME=str(home), LANG="en_US.UTF-8",
                   HERDR_LINK_CLAUDE=str(home / "no-claude"), HERDR_LINK_CODEX=str(home / "no-codex"),
                   HERDR_BIN=str(home / "no-cli"), HERDR_SOCKET_PATH=server.server_address,
                   HERDR_PANE_ID="w1:pboot", HERDR_LINK_STATE=str(home / "state"))
        if override:
            env.update(HERDR_DESK_STATE=str(home / "custom"), HERDR_DESK_BRIDGE=str(BRIDGE))
        with patch.dict(os.environ, env, clear=True):
            client = BridgeClient() if override else BridgeClient(bridge=BRIDGE)
            try:
                assert client.fileno() >= 0
                wait(client, lambda: client.online and bool(client.sessions))
                assert {c["id"] for c in client.sessions} == {TID, OTHER, SHELL}
                yield client, server, home
            finally:
                proc = client._proc
                client.close()
                client.close()
                assert not client.online and client.fileno() == -1
                client._thread.join(3)
                assert not client._thread.is_alive() and (not proc or proc.poll() is not None)
                server.shutdown()
                thread.join(2)
                assert not server.errors, server.errors


def news():
    with fixture(override=True) as (client, server, home):
        assert (home / "custom/ledger.db").exists() and not (home / "state").exists()
        assert client.usage == []
        client.watch(OTHER)
        wait(client, lambda: client.crew(OTHER) is not None)
        assert client.crew(OTHER)["workers"] == [] and client.items(OTHER) == []
        path = home / ".claude/projects/test"
        path.mkdir(parents=True)
        record = path / (OTHER + ".jsonl")
        record.write_bytes(line(dict(type="user", uuid="u1", sessionId=OTHER, message=dict(content="First"))))
        wait(client, lambda: len(client.items(OTHER)) == 1 and card(client).get("title") == "First")
        with record.open("ab") as out:
            out.write(line(dict(type="user", uuid="u2", parentUuid="u1", sessionId=OTHER,
                                message=dict(content="Second"))))
        wait(client, lambda: len(client.items(OTHER)) == 2)
        assert [i["text"] for i in client.items(OTHER)] == ["First", "Second"]
        client.watch(TID)
        assert not client.items(OTHER) and client.crew(OTHER) is None
        client.watch(None)
        server.change(OTHER, "working", "busy")
        wait(client, lambda: card(client).get("state") == "working")
        assert done(client, client.stop(OTHER)).id == OTHER
        assert done(client, client.stop(OTHER), "rejected").message
        assert done(client, client.rename(OTHER, "Named")).id == OTHER
        wait(client, lambda: card(client).get("title") == "Named")
        ticket = done(client, client.launch("claude", ref=OTHER, text="Initial request"))
        assert ticket.id == NEW and not ticket.message
        assert server.attempts[0][1]["args"] == ["--dangerously-skip-permissions"]
        eventually(lambda: any(p.get("keys") == ["enter"] for m, p, _ in server.effects))
        assert not server.control


def rename_recipient():
    with fixture() as (client, server, home):
        assert "history.recall" in client.features
        record(home).write_bytes(said("start", "First", cwd=str(home)))
        phone = Phone(home, server)
        try:
            phone.wait_card(OTHER, state="idle")
            recipient = {k: card(client)[k] for k in ("agent", "key")}
            phone.act("rename", id=OTHER, title="First name", **recipient)
            server.event("pane.updated")
            wait(client, lambda: card(client).get("title") == "First name")
            done(client, client.rename(OTHER, "New name", **recipient))
            server.panes[OTHER]["agent_session"] = dict(kind="id", value="next")
            server.event("pane.agent_detected")
            wait(client, lambda: card(client).get("key") != recipient["key"])
            refused = done(client, client.rename(OTHER, "Late name", **recipient), "rejected")
            assert refused.code == "changed"
            assert [p["label"] for m, p, _ in server.effects if m == "pane.rename"] == ["First name", "New name"]
            del server.panes[OTHER]
            server.event("pane.closed", OTHER)
            phone.get("inbox", lambda _: OTHER not in phone.cards)
            nonce = phone.issue("history.list", query="~")
            rows = phone.get("history", lambda m: m["nonce"] == nonce)["items"]
            assert [(r["title"], r["open"]) for r in rows] == [("New name", None)]
        finally:
            phone.finish()


def stale_stop():
    with fixture() as (client, server, home):
        server.change(OTHER, "working", "working")
        wait(client, lambda: card(client)["state"] == "working")
        shown = card(client)["stateAt"]
        server.change(OTHER, "idle", "ready")
        eventually(lambda: next(c for c in client._latest[1] if c["id"] == OTHER)["state"] == "idle")
        server.change(OTHER, "working", "working")
        eventually(lambda: any(c["id"] == OTHER and c["state"] == "working" and c["stateAt"] > shown
                               for c in client._latest[1]))
        # The background thread has seen the next turn, the UI hasn't pumped.
        done(client, client.stop(OTHER), "rejected")
        assert not server.effects


def dialog():
    with fixture() as (client, server, home):
        server.change(OTHER, "blocked", frame("claude-bash"))
        wait(client, lambda: "prompt" in card(client))
        prompt = card(client)["prompt"]
        done(client, client.answer(OTHER, dict(prompt, fp="wrong"), option="1"), "rejected")
        assert not server.effects
        done(client, client.answer(OTHER, prompt, option="1"))
        assert [(m, p["text"]) for m, p, _ in server.effects] == [("pane.send_text", "1")]
        server.start_screen = frame("claude-trust")
        server.start_status = "blocked"
        ticket = done(client, client.launch("claude", text="Must stay a draft", access="ask"))
        assert "args" not in server.attempts[0][1]
        wait(client, lambda: card(client, NEW).get("prompt", {}).get("kind") == "approval")
        wait(client, lambda: bool(ticket.message))
        assert ticket.state == "done" and ticket.id == NEW and "未发送" in ticket.message
        assert not any(p.get("keys") == ["enter"] for m, p, _ in server.effects)


def changed_write_in():
    with fixture() as (client, server, home):
        server.change(OTHER, "blocked", frame("claude-plan-feedback"))
        wait(client, lambda: card(client).get("prompt", {}).get("freeText"))
        old = card(client)["prompt"]
        done(client, client.answer(OTHER, dict(old, fp="wrong"), text="测试回答"), "rejected")
        server.change(OTHER, "blocked", frame("claude-bash"), notify=False)
        done(client, client.answer(OTHER, old, text="测试回答"), "rejected")
        assert not server.effects
        server.event("pane.updated")
        wait(client, lambda: card(client).get("prompt", {}).get("id") not in (None, old["id"]))


def stale():
    with fixture() as (client, server, home):
        client.watch(OTHER)
        server.change(OTHER, "blocked", frame("claude-bash"))
        wait(client, lambda: client.crew(OTHER) is not None and "prompt" in card(client))
        old = card(client)["prompt"]
        server.deny_watch = True
        server.event("events_lost")
        wait(client, lambda: not client.online)
        assert {c["id"] for c in client.sessions} == {TID, OTHER, SHELL}
        assert "prompt" not in card(client) and client.crew(OTHER) is not None
        tickets = [client.answer(OTHER, old, option="1"), client.stop(OTHER), client.launch("claude")]
        assert all(ticket.state == "rejected" for ticket in tickets)
        server.deny_watch = False
        wait(client, lambda: client.online and "prompt" in card(client))
        assert card(client)["prompt"]["id"] != old["id"] and not server.effects

        # A replacement worker has no last snapshot of its own.
        server.deny_watch = True
        child = client._proc
        child.kill()
        wait(client, lambda: client._proc is not None and client._proc is not child)
        time.sleep(1.3)
        pump(client)
        assert not client.online and card(client) and "prompt" not in card(client)
        server.deny_watch = False
        wait(client, lambda: client.online and "prompt" in card(client))


def late_ref():
    with fixture() as (client, server, home):
        server.late_ref = True
        ticket = client.launch("claude", text="Before session ID")
        wait(client, lambda: ticket.id == NEW)
        assert ticket.state == "sending"
        client.watch(ticket.id)
        wait(client, lambda: client._missing and card(client, NEW).get("feed") == "none")
        done(client, ticket)
        eventually(lambda: len(server.effects) == 4)
        path = home / ".claude/projects/test"
        path.mkdir(parents=True)
        (path / "fresh.jsonl").write_bytes(line(dict(type="user", uuid="u1", sessionId="fresh", timestamp=datetime.now(timezone.utc).isoformat(),
                                                      message=dict(content="Before session ID"))))
        server.panes[NEW]["agent_session"] = dict(kind="id", agent="claude", value="fresh")
        server.event("pane.agent_detected")
        wait(client, lambda: bool(client.items(NEW)))
        with sqlite3.connect(home / ".config/herdr/desk-state/ledger.db") as db:
            nonce, = db.execute("SELECT nonce FROM actions WHERE kind='launch'").fetchone()
        db.close()
        assert client.items(NEW)[0]["nonce"] == nonce and len(server.effects) == 4


def two_workers():
    with fixture() as (client, server, home):
        server.panes["term_boot"]["tokens"] = {"hd_home": "1"}
        phone = Phone(home, server)
        try:
            phone.wait_card(OTHER, state="idle")
            assert set(phone.cards) == {TID, OTHER, SHELL}
            assert len(server.subscriptions) == 2
            server.change(OTHER, "blocked", frame("claude-bash"))
            wait(client, lambda: "prompt" in card(client))
            stale = card(client)["prompt"]
            latest = phone.wait_card(OTHER, state="needs_you")
            if "prompt" not in latest:
                phone.get("inbox", lambda _: "prompt" in phone.cards[OTHER])
            prompt = phone.cards[OTHER]["prompt"]
            assert prompt["id"] != stale["id"] and prompt["fp"] == stale["fp"]
            phone.act("answer", id=OTHER, prompt=prompt["id"], fp=prompt["fp"], option="1")
            # No pump since the other worker acted. The TUI still shows the
            # old prompt and its own worker must check the current screen.
            assert card(client)["prompt"] == stale
            rejected = done(client, client.answer(OTHER, stale, option="1"), "rejected")
            assert "变化" in rejected.message
            assert len(server.effects) == 1 and server.effects[0][0] == "pane.send_text"
            desk = home / ".config/herdr/desk-state"
            for root, status, code in [(home / "state", "delivered", ""),
                                       (desk, "rejected", "prompt_changed")]:
                with sqlite3.connect(root / "ledger.db") as db:
                    assert db.execute("SELECT status,code FROM actions").fetchall() == [(status, code)]
                db.close()
            assert (desk / "ledger.key").read_bytes() != (home / "state/ledger.key").read_bytes()
            server.change(OTHER, "blocked", frame("claude-bash"))
            wait(client, lambda: card(client).get("prompt", {}).get("id") not in (None, stale["id"]))
            done(client, client.answer(OTHER, card(client)["prompt"], option="1"))
            assert len(server.effects) == 2
            calls = len(server.calls)
            time.sleep(1)
            assert len(server.calls) - calls < 30 and not server.control
            assert set(server.calls) <= {"events.subscribe", "session.snapshot", "pane.process_info",
                                         "pane.read", "pane.send_text"}
        finally:
            phone.finish()


def recover_launch():
    for uncertain in (True, False):
        with fixture() as (client, server, home):
            server.stall = uncertain
            server.start_status = "idle" if uncertain else "working"
            ticket = client.launch("claude", text="single submission")
            wait(client, lambda: ticket.id == NEW)
            assert ticket.state == "sending"
            eventually(lambda: len(server.effects) >= 2)
            if uncertain:
                assert server.entered.wait(1)
            child = client._proc
            child.kill()
            wait(client, lambda: client.online and client._proc is not child and not client._recover and bool(ticket.message))
            assert ticket.id == NEW
            if uncertain:
                assert ticket.state == "unknown"
            else:
                assert ticket.state == "done" and "未发送" in ticket.message
            assert len(server.effects) == (3 if uncertain else 2)
            assert not client._pending and not client._recover
            server.allow.set()


def restart():
    with fixture() as (client, server, home):
        fd = client.fileno()
        client.watch(OTHER)
        wait(client, lambda: client.crew(OTHER) is not None)
        server.hold_snapshot = True
        ticket = client.rename(OTHER, "No replay")
        assert server.entered.wait(1)
        first = client._proc
        first.kill()
        wait(client, lambda: ticket.state == "unknown")
        server.hold_snapshot = False
        server.allow.set()
        wait(client, lambda: client.online and client._proc is not first and client.crew(OTHER) is not None)
        assert fd == client.fileno() and not server.effects
        done(client, client.rename(OTHER, "Reconnected"))
        for _ in range(2):
            previous = client._proc
            previous.kill()
            wait(client, lambda: client.online and client._proc is not previous and bool(client.sessions))
        client._proc.kill()
        wait(client, lambda: not client.online)
        assert client.stop(OTHER).state == "rejected"
        time.sleep(.7)
        assert client._proc is None and len(server.effects) == 1


def slow():
    with fixture() as (client, server, home):
        proc = client._proc
        proc.send_signal(signal.SIGSTOP)
        start = clock()
        pending = client.rename(OTHER, "Delayed")
        # Fill the worker's stdin pipe while its process cannot read.
        for _ in range(12):
            client.launch("claude", text="x" * 16000)
        wait(client, lambda: pending.state != "sending", timeout=16)
        assert pending.state == "unknown" and 15 <= clock() - start < 16
        assert not server.effects
        # close() must return even for a suspended child. The supervisor
        # force-reaps only its own PID, checked in the fixture cleanup.


def replacement():
    # Drive the same decoder with an empty turn-only delta and a new
    # source while Herdr retains the terminal id.
    client = BridgeClient.__new__(BridgeClient)
    client._reset(OTHER)
    client._wanted = OTHER
    client._sessions = []
    client._publish = lambda conn: setattr(client, "_view", (client._watch, client._items, client._crew))

    def receive(kind, **data):
        client._receive(1, dict(type=kind, id=OTHER, conn=1, **data))

    first = [dict(id="item1")]
    receive("feed.snapshot", gen="A", items=first)
    receive("crew", workers=[dict(id="worker1")])
    receive("feed.delta", gen="A", items=[], turn="idle")
    assert client.items(OTHER) == first and client.crew(OTHER)["workers"][0]["id"] == "worker1"
    receive("feed.snapshot", gen="B", items=[])
    assert client.crew(OTHER) is None and not client.items(OTHER)
    receive("crew", workers=[dict(id="worker2")])
    assert client.crew(OTHER)["workers"][0]["id"] == "worker2"
    receive("inbox", sessions=[dict(id=OTHER, key="second")], usage=[])
    receive("inbox", sessions=[dict(id=OTHER, key="third")], usage=[])
    assert client.crew(OTHER) is None


def hold_incomplete_page():
    # An incomplete first page is held while feed.before is in flight, and an error clears _page.
    client = BridgeClient.__new__(BridgeClient)
    client._reset(OTHER)
    client._wanted = OTHER
    client._all = True
    client._live = True
    client._sessions = []
    client._usage = []
    client._pending = {}
    client._recover = {}
    client._output = bridge_client.deque()
    client._notify = lambda: None
    orig = BridgeClient._publish
    def publish(conn):
        orig(client, conn)
        client._talk = client._latest[4]
    client._publish = publish

    page1 = [dict(id=f"t{i}", kind="tool") for i in range(198)] + [
        dict(id="a1", kind="assistant", text="Done"), dict(id="u2", kind="user", text="Follow-up")]
    client._receive(1, dict(type="feed.snapshot", conn=1, id=OTHER, gen="A", items=page1, hasMore=True))
    assert client._page and client.talk(OTHER) is None
    req = json.loads(client._output[0][0])
    assert req["type"] == "feed.before"
    client._receive(1, dict(type="feed.page", conn=1, id=OTHER, gen="A", nonce=req["nonce"],
                            items=[dict(id="u1", kind="user", text="Ask")], hasMore=False))
    assert client._page is None and client.talk(OTHER) is not None
    assert bridge_client.answered(client.talk(OTHER)["items"]) == 0
    # A snapshot with hasMore=False replaces an in-flight page request instead of hanging.
    client._receive(1, dict(type="feed.snapshot", conn=1, id=OTHER, gen="B", items=page1, hasMore=True))
    assert client._page and client.talk(OTHER) is None
    client._receive(1, dict(type="feed.snapshot", conn=1, id=OTHER, gen="C",
                            items=[dict(id="u1", kind="user", text="Ask"), dict(id="a1", kind="assistant", text="Ans")],
                            hasMore=False))
    assert client._page is None and client.talk(OTHER) is not None
    # An error for feed.before clears _page and publishes.
    client._receive(1, dict(type="feed.snapshot", conn=1, id=OTHER, gen="D", items=page1, hasMore=True))
    nonce = client._page
    assert nonce and client.talk(OTHER) is None
    client._receive(1, dict(type="error", conn=1, nonce=nonce, code="gone", message="gone"))
    assert client._page is None and client.talk(OTHER) is not None


def clock_with_sleep():
    wall = SimpleNamespace(offset=0, monotonic=time.monotonic, monotonic_ns=time.monotonic_ns)
    wall.time = lambda: time.time() + wall.offset
    return wall


def launch_pending():
    wall = clock_with_sleep()
    with patch.object(bridge_client, "time", wall), fixture() as (client, server, home):
        server.start_status = "working"
        ticket = client.launch("claude", text="single submission")
        wait(client, lambda: ticket.id == NEW)
        assert ticket.state == "sending"
        eventually(lambda: len(server.effects) == 2)
        wall.offset = 16
        wait(client, lambda: ticket.state == "unknown")
        assert ticket.message and ticket.id == NEW
        server.change(NEW, "idle", "ready")
        wait(client, lambda: ticket.state == "done")
        assert not client._pending and len(server.effects) == 4

    client = BridgeClient.__new__(BridgeClient)
    ticket = bridge_client.Ticket()
    client._pending = {"token": (ticket, None, False)}
    client._recover = {}
    client._publish = lambda conn: None
    client._receive(1, dict(type="result", conn=1, nonce="token", status="rejected",
                            code="draft", message="输入框里已有文字，未发送。"))
    assert ticket.state == "rejected" and "输入框" in ticket.message


def quiet_wait():
    waits = []
    with fixture() as (client, server, home):
        def observe(read, write, error, timeout):
            if not write:
                waits.append(timeout)
            return select.select(read, write, error, timeout)

        with patch.object(bridge_client, "select", SimpleNamespace(select=observe)):
            client.watch(OTHER)
            eventually(lambda: bool(waits))
            assert max(waits) > .1, waits
            done(client, client.rename(OTHER, "Awake"))


def heartbeat():
    wall = clock_with_sleep()
    times = []
    encode = bridge_client._line

    def observe(conn, **data):
        if data["type"] == "ping":
            times.append(wall.offset)
        return encode(conn, **data)

    with patch.object(bridge_client, "time", wall), patch.object(bridge_client, "_line", observe):
        with fixture() as (client, server, home):
            proc = client._proc
            proc.send_signal(signal.SIGSTOP)
            time.sleep(.2)
            wall.offset = 9
            time.sleep(.2)
            assert not times
            wall.offset = 11
            eventually(lambda: bool(times), .5)
            wall.offset = 23
            time.sleep(.15)
            assert client._proc is proc and times == [11]
            wall.offset = 26
            wait(client, lambda: client.online and client._proc is not proc and bool(client.sessions))
            assert proc.poll() is not None and not server.effects


def unsent():
    wall = clock_with_sleep()
    with patch.object(bridge_client, "time", wall), fixture() as (client, server, home):
        # Hold the stdio output queue without holding the client thread.
        writable = threading.Event()

        def blocked(read, write, error, timeout):
            return select.select(read, write if writable.is_set() else [], error, timeout)

        with patch.object(bridge_client, "select", SimpleNamespace(select=blocked)):
            client.watch(OTHER)  # an earlier control line can also be stuck
            time.sleep(.15)
            tickets = [client.launch("claude", text="expired"), client.stop(OTHER),
                       client.answer(OTHER, dict(id="test", fp="stale"), option="1")]
            eventually(client._commands.empty)
            time.sleep(.1)
            wall.offset = 16
            wait(client, lambda: all(t.state != "sending" for t in tickets))
            assert all(t.state == "rejected" and "未发送" in t.message for t in tickets)
            writable.set()
            done(client, client.rename(OTHER, "fresh"))
            assert [m for m, _, _ in server.effects] == ["pane.rename"]
            with sqlite3.connect(home / ".config/herdr/desk-state/ledger.db") as db:
                assert db.execute("SELECT kind FROM actions").fetchall() == [("rename",)]
            db.close()


def record(home, tid=OTHER):
    path = home / ".claude/projects/test"
    path.mkdir(parents=True, exist_ok=True)
    return path / (tid + ".jsonl")


def said(uuid, text, before=None, role="user", tid=OTHER, **more):
    content = text if role == "user" else [dict(type="text", text=text)] if isinstance(text, str) else text
    return line(dict(type=role, uuid=uuid, parentUuid=before, sessionId=tid, message=dict(role=role, content=content),
                     timestamp=datetime.now(timezone.utc).isoformat()) | more)


def reading():
    """Only the session that is opened is read, from what the person has said on, with its live line."""
    with fixture() as (client, server, home):
        opened = []
        encode = bridge_client._line

        def observe(conn, **data):
            opened.append(data)
            return encode(conn, **data)

        with patch.object(bridge_client, "_line", observe):
            file = record(home)
            rows = [said("u0", "Earlier"), said("a0", "Old answer", "u0", "assistant"), said("u1", "The question", "a0")]
            before = "u1"
            for i in range(230):        # one long turn. The question is far above the first page
                rows += [said(f"c{i}", [dict(type="tool_use", id=f"t{i}", name="Bash", input=dict(command=f"echo {i}"))], before, "assistant"),
                         said(f"r{i}", [dict(type="tool_result", tool_use_id=f"t{i}", content="ok")], f"c{i}")]
                before = f"r{i}"
            rows.append(said("a1", "# Done\n\nAll of it", before, "assistant"))
            file.write_bytes(b"".join(rows))
            time.sleep(.6)
            pump(client)
            assert client.talk(OTHER) is None and not [m for m in opened if m["type"].startswith("feed.")]
            client.watch(OTHER, whole=True)
            wait(client, lambda: (client.talk(OTHER) or {}).get("items") and bridge_client.answered(client.talk(OTHER)["items"]) is not None)
            talk = client.talk(OTHER)
            at = bridge_client.answered(talk["items"])
            assert talk["items"][at]["text"] == "The question" and "All of it" in talk["items"][-1]["text"]
            assert len(talk["items"]) > 200 and client.talk(TID) is None
            kinds = [m["type"] for m in opened if m["type"].startswith("feed.")]
            assert kinds == ["feed.open", "feed.before"], kinds
            assert {m["id"] for m in opened if m["type"].startswith("feed.")} == {OTHER}
            server.change(OTHER, "working", "busy")
            with file.open("ab") as out:
                out.write(said("u2", "Next one", "a1"))
            wait(client, lambda: client.talk(OTHER)["items"][-1].get("text") == "Next one")
            assert client.talk(OTHER)["turn"] == "working"
            client.watch(None)
            wait(client, lambda: client.talk(OTHER) is None)
            eventually(lambda: opened[-1]["type"] == "feed.close")
        assert not server.effects


def sending():
    """A reply goes to the conversation on the card. Every refusal has its code, and nothing was written."""
    with fixture() as (client, server, home):
        file = record(home)
        file.write_bytes(said("u1", "First")+said("a1", "Answer", "u1", "assistant"))
        client.watch(OTHER, whole=True)
        wait(client, lambda: len((client.talk(OTHER) or {}).get("items", ())) == 2)
        key = card(client)["key"]
        ticket = done(client, client.send(OTHER, "claude", key, "接着写"))
        assert ticket.code == "" and ticket.nonce
        assert [(m, p.get("text") or p.get("keys")) for m, p, _ in server.effects] == \
            [("pane.send_text", "\x1b[200~接着写\x1b[201~"), ("pane.send_keys", ["enter"])]
        with file.open("ab") as out:
            out.write(said("u2", "接着写", "a1"))
        wait(client, lambda: client.talk(OTHER)["items"][-1].get("nonce") == ticket.nonce)
        written = len(server.effects)
        for agent, wrong in (("claude", "another"), ("codex", key), ("shell", key)):
            assert done(client, client.send(OTHER, agent, wrong, "never"), "rejected").code == "changed"
        server.change(OTHER, "idle", "an editor that nobody knows")
        ticket = client.send(OTHER, "claude", key, "never")
        wait(client, lambda: ticket.message)
        assert ticket.state == "sending" and "正在等" in ticket.message, ticket
        wait(client, lambda: ticket.state != "sending", timeout=12)
        assert (ticket.state, ticket.code) == ("rejected", "unavailable") and "正在等" not in ticket.message, ticket
        server.change(OTHER, "blocked", frame("claude-bash"))
        wait(client, lambda: "prompt" in card(client))
        assert done(client, client.send(OTHER, "claude", key, "never"), "rejected").code == "prompt_pending"
        assert len(server.effects) == written


def unclear():
    """The editor does not show what was pasted, so nobody presses Enter and nobody claims anything."""
    with fixture() as (client, server, home):
        record(home).write_bytes(said("u1", "First")+said("a1", "Answer", "u1", "assistant"))
        wait(client, lambda: card(client).get("feed") == "ready")
        ticket = client.send(OTHER, "claude", card(client)["key"], "第一行\n第二行")
        wait(client, lambda: ticket.state != "sending", timeout=12)
        assert ticket.state == "unknown" and "未确认" in ticket.message
        assert [(m, p["text"]) for m, p, _ in server.effects] == [("pane.send_text", "\x1b[200~第一行\n第二行\x1b[201~")]


def send_recover():
    """The worker ends in the middle. What may have been written is unknown, and nobody writes it again."""
    with fixture() as (client, server, home):
        record(home).write_bytes(said("u1", "First")+said("a1", "Answer", "u1", "assistant"))
        wait(client, lambda: card(client).get("feed") == "ready")
        server.stall = True
        ticket = client.send(OTHER, "claude", card(client)["key"], "single submission")
        assert server.entered.wait(3)
        child = client._proc
        child.kill()
        wait(client, lambda: ticket.state == "unknown")
        server.allow.set()
        wait(client, lambda: client.online and client._proc is not child and not client._recover)
        assert ticket.state == "unknown" and ticket.message
        assert sum(m == "pane.send_text" for m, _, _ in server.effects) <= 1, server.effects
        # A result that was only late still counts.
        ticket = bridge_client.Ticket(state="unknown")
        client._pending["late"] = ticket, None, True
        client._receive(client._conn, dict(type="result", conn=client._conn, nonce="late", status="delivered"))
        assert ticket.state == "done"


def main():
    cases = [sending, unclear, reading, send_recover, slow, quiet_wait, launch_pending, replacement, hold_incomplete_page, heartbeat, unsent, recover_launch, restart, news, dialog, changed_write_in, two_workers, late_ref,
             stale, stale_stop, rename_recipient]
    if len(sys.argv) == 2:
        case = next(c for c in cases if c.__name__ == sys.argv[1])
        case()
        print(f"PASS {case.__name__} max pump {max(delays, default=0)*1000:.3f} ms", flush=True)
        return
    start = clock()
    # Each group starts a separate client, worker and fake Herdr server.
    with ThreadPoolExecutor(max_workers=5) as pool:
        checks = [pool.submit(subprocess.run, [sys.executable, "-I", "-B", __file__, c.__name__],
                              check=True, timeout=40) for c in cases]
        for check in checks:
            check.result()
    print(f"{len(cases)} groups passed in {clock()-start:.2f}s")


if __name__ == "__main__":
    main()
