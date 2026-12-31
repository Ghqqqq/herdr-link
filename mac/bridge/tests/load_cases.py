"""Contention, lifecycle and sustained-load checks for the stdio worker."""
import fcntl
import json
import os
import random
import sqlite3
import statistics
import subprocess
import sys
import time

from run_worker import (BRIDGE, HERE, NEW, OTHER, SHELL, TID, Phone, answer, clock, eventually,
                        fixture, line, pair, pane, scratch, stamp, wait_recorded)


def busy(count):
    ids = [TID, OTHER] + [f"term_busy{i}" for i in range(2, count)]
    return dict(panes={tid: pane(tid, status="working") for tid in ids},
                screens=dict.fromkeys(ids, "running"),
                items={tid: [dict(id="msg1", kind="assistant", text="ok")] for tid in ids})


def metrics(phone):
    phone.send("ping", t=123456)
    return phone.get("pong", lambda m: m["t"] == 123456)


def foreground():
    with fixture(monitor=True) as (phone, server):
        phone.wait_card(TID, feed="ready")
        phone.wait_card(OTHER, feed="ready")
        # An inactive reader consumes a delta before a different large file
        # ties up the background thread.
        server.items[TID].append(dict(id="msg2", kind="assistant", text="latest"))
        server.change(status="working", text="running")
        phone.wait_card(state="working")
        phone.send("feed.peek", ids=[TID], nonce="warm_tail")
        phone.get("feed.peek")
        server.items[TID].append(dict(id="msg3", kind="assistant", text="new tail"))
        phone.wait_card(lastItem="msg3")
        server.slow_tid = "term_large"
        server.large[server.slow_tid] = 512
        server.items[server.slow_tid] = []
        server.screens[server.slow_tid] = "ready"
        server.panes[server.slow_tid] = pane(server.slow_tid)
        server.event("pane.created")
        assert server.slow_entered.wait(1)
        delays = []
        start = clock()
        phone.send("feed.open", id=TID)
        snap = phone.get("feed.snapshot")
        delays.append(phone.last_time - start)
        assert snap["items"][-1]["id"] == "msg3"
        start = clock()
        phone.send("feed.open", id=TID, gen=snap["gen"], cursor=snap["cursor"])
        assert phone.get("feed.delta")["items"] == []
        delays.append(phone.last_time - start)
        start = clock()
        phone.send("feed.before", id=TID, before="msg1", gen=snap["gen"], nonce="old_page")
        phone.get("feed.page")
        delays.append(phone.last_time - start)
        assert max(delays) < .05, delays
        assert not server.slow_allow.is_set()
        server.slow_allow.set()
        server.large[TID] = 512
        update = phone.get("feed.snapshot")
        assert update["hasMore"] and update["items"][-1]["id"] == "long511"
        assert metrics(phone)["largest"] < 10
        return "open/resume/page " + "/".join(f"{1000*d:.1f}" for d in delays) + " ms"


def coalescing():
    with fixture(**busy(10)) as (phone, server):
        phone.wait_card(feed="ready")
        server.hold_snapshot = True
        start = len(server.snapshot_at)
        server.event("pane.updated")
        assert server.entered.wait(1)
        for _ in range(80):
            server.event("pane.updated")
        time.sleep(.06)
        server.hold_snapshot = False
        server.allow.set()
        time.sleep(.18)
        assert len(server.snapshot_at) - start <= 2, len(server.snapshot_at) - start
        start = clock()
        for step in range(34):
            for tid in server.panes:
                server.event(tid=tid)
            time.sleep(max(0, start + (step + 1)*.1 - clock()))
        elapsed = clock() - start
        reads = len([t for tid,t in server.read_at if t >= start])
        assert 30 <= reads <= 50, reads
        start = clock()
        server.change(OTHER, "blocked", "approve:fast")
        phone.get("inbox", lambda _: "prompt" in phone.cards.get(OTHER, {}))
        first = next(t for tid,t in server.read_at if tid == OTHER and t >= start)
        assert first - start < .1
        return f"{reads/elapsed:.2f} reads/s over 10 panes, changed pane {(first-start)*1000:.1f} ms"


def dormant():
    with fixture(monitor=True) as (phone, server):
        phone.wait_card(feed="ready")
        eventually(lambda: "test.account" in server.calls)
        phone.send("conn.close")
        eventually(lambda: not server.subscriptions, .3)
        time.sleep(.15)
        count = len(server.calls)
        time.sleep(5.2)
        assert len(server.calls) == count, server.calls[count:]
        start = clock()
        phone.open()
        methods = {"events.subscribe", "session.snapshot", "pane.process_info", "pane.read", "test.account"}
        eventually(lambda: methods.issubset(server.calls[count:]), .1)
        assert clock() - start < .1
        return f"restart {(clock()-start)*1000:.1f} ms"


def cold(delay):
    # A shell has no later feed, prompt or crew updates to mask a duplicate.
    with fixture(snapshot_delay=delay, deny_watch=not delay,
                 panes={SHELL: pane(SHELL, None)}) as (phone, server):
        welcome = phone.received[0]
        assert welcome[1]["type"] == "welcome" and welcome[0] - phone.start_time < .5
        if delay > 1:
            phone.get("inbox", lambda m: not m.get("stale"))
        time.sleep(.35 if delay else 1.2)
        phone.ping()
        boxes = [(t-welcome[0], m) for t,m in phone.received if m["type"] == "inbox"]
        assert len(boxes) == (2 if delay > 1 else 1), boxes
        if not delay or delay > 1:
            t, stale = boxes[0]
            assert .97 <= t < 1.2 and stale["stale"] and stale["sessions"] == [], boxes
        if delay:
            t, current = boxes[-1]
            assert delay - .03 <= t < delay + .35 and "stale" not in current, boxes
            assert [s["id"] for s in current["sessions"]] == [SHELL]
        return "inbox at " + ", ".join(f"{t:.2f}s" for t,_ in boxes)


def cold_fast():
    return cold(.3)


def cold_slow():
    return cold(3)


def cold_unreachable():
    return cold(0)


def blocked(count):
    flags = busy(count)
    for tid, p in flags["panes"].items():
        p["agent_status"] = "blocked"
        flags["screens"][tid] = "approve:" + tid
    return flags


def first_screens():
    flags = blocked(3)
    with fixture(**flags, delay_reads=dict.fromkeys(flags["panes"], .06)) as (phone, server):
        welcome, msg = phone.received[0]
        assert msg["type"] == "welcome"
        delay = phone.last_time - welcome
        assert .06 <= delay < .2, delay
        assert set(phone.cards) == set(server.panes)
        for tid, card in phone.cards.items():
            assert card["state"] == "needs_you" and card["prompt"]["fp"] == tid
        time.sleep(.35)
        phone.ping()
        assert sum(m["type"] == "inbox" for _,m in phone.received) == 1
        return f"one complete inbox {delay*1000:.1f} ms after welcome"


def hung_screen():
    # One stalled read must not hold up any of the rest.
    with fixture(**blocked(7), pause_read=TID) as (phone, server):
        delay = phone.last_time - phone.received[0][0]
        assert server.slow_entered.is_set() and .38 <= delay < .55, delay
        assert phone.cards[TID]["state"] == "working" and "prompt" not in phone.cards[TID]
        assert all(phone.cards[t]["prompt"]["fp"] == t for t in server.panes if t != TID)
        server.change(OTHER, "blocked", "approve:other")
        phone.get("inbox", lambda _: phone.cards[OTHER]["prompt"]["fp"] == "other", timeout=.6)
        assert phone.cards[TID]["state"] == "working"
        server.slow_allow.set()
        phone.prompt(TID)
        return f"first inbox after {delay*1000:.1f} ms, other panes still responsive"


def reconnect_screen():
    with fixture(**blocked(2)) as (phone, server):
        old = phone.prompt(TID)
        for replaced in (False, True):
            phone.send("conn.close")
            eventually(lambda: not server.subscriptions)
            if replaced:
                server.panes[TID]["agent_session"]["value"] = "replacement"
                server.items["replacement"] = []
                server.screens[TID] = "approve:replacement"
            server.slow_allow.clear()
            server.pause_read = TID
            phone.open()
            try:
                card = phone.cards[TID]
                if replaced:
                    assert "prompt" not in card and card["state"] == "working"
                else:
                    assert card["prompt"]["fp"] == TID and card["prompt"]["id"] != old["id"]
            finally:
                server.slow_allow.set()
            phone.prompt("replacement" if replaced else TID)


def newly_blocked():
    with fixture() as (phone, server):
        phone.wait_card(feed="ready")
        time.sleep(.3)
        server.pause_read = TID
        server.change()
        assert server.slow_entered.wait(.3)
        phone.send("conn.route", route="relay", rtt=500)
        phone.get("inbox", lambda m: m["route"] == "relay")
        assert phone.cards[TID]["state"] == "idle"
        server.slow_allow.set()
        phone.prompt()
        assert all(c.get("prompt") for _,m in phone.received for c in m.get("sessions", [])
                   if c["id"] == TID and c["state"] == "needs_you")

    with fixture() as (phone, server):
        phone.wait_card(feed="ready", state="idle")
        server.truncated = server.bad_detection = True
        server.change(text="approve:later")
        card = phone.wait_card(state="needs_you")
        assert "prompt" not in card and "menu" not in card
        assert server.reads.count("approve:later") >= 4
        server.truncated = server.bad_detection = False
        phone.prompt("later")  # no new status event


def short_loss():
    with fixture() as (phone, server):
        server.change()
        prompt = phone.prompt()
        phone.send("feed.open", id=OTHER)
        phone.get("crew")
        if not any(m["type"] == "live" for _, m in phone.received):
            phone.get("live")
        phone.ping()
        split = len(phone.received)
        start = clock()
        server.hold_snapshot = True
        server.event("events_lost")
        assert server.entered.wait(.3)
        answer(phone, prompt)
        assert not server.effects
        time.sleep(max(0, start + .4 - clock()))
        server.hold_snapshot = False
        server.allow.set()
        time.sleep(.5)
        phone.ping()
        assert all(m["type"] in ("result", "pong") for _,m in phone.received[split:]), [
            m["type"] for _,m in phone.received[split:]]
        server.items[OTHER].append(dict(id="after", kind="assistant", text="new"))
        delta = phone.get("feed.delta")
        assert [i["id"] for i in delta["items"]] == ["after"]
        assert not any(m["type"] == "feed.snapshot" for _,m in phone.received[split:])
        answer(phone, prompt, "delivered", "")


def reconnect_lost():
    with fixture() as (phone, server):
        server.change()
        old = phone.prompt()
        server.deny_watch = True
        server.event("events_lost")
        eventually(lambda: not server.subscriptions)
        time.sleep(.35)
        phone.send("conn.close")
        start = clock()
        stale = phone.open()
        assert .97 <= phone.last_time-start < 1.2 and stale["stale"]
        assert set(phone.cards) == set(server.panes) and "prompt" not in phone.cards[TID]
        answer(phone, old)
        server.deny_watch = False
        assert phone.prompt()["id"] != old["id"] and not server.effects
        assert sum(m.get("stale") is True for _,m in phone.received) == 1


def unavailable():
    usage = [dict(label="test", active=True, week=42, stale=False)]
    with fixture(monitor=True, usage=usage) as (phone, server):
        server.change()
        p = phone.prompt()
        phone.send("feed.open", id=OTHER)
        phone.get("crew")
        server.deny_watch = True
        start = len(server.attempt_times)
        lost = clock()
        server.event("events_lost")
        stale = phone.get("inbox")
        assert .97 <= phone.last_time-lost < 1.2 and stale["stale"]
        assert set(phone.cards) == set(server.panes) and "prompt" not in phone.cards[TID]
        assert phone.cards[TID]["state"] == "needs_you" and stale["usage"] == usage
        split = len(phone.received)
        server.items[OTHER].append(dict(id="waiting", kind="assistant", text="while offline"))
        answer(phone, p)
        assert not server.effects
        eventually(lambda: len(server.attempt_times) >= start+4, 2)
        attempts = server.attempt_times[start:]
        gaps = [b-a for a,b in zip(attempts, attempts[1:])]
        assert all(d >= minimum for d,minimum in zip(gaps, (.095, .19, .39))), gaps
        time.sleep(max(0, lost + 3 - clock()))
        phone.ping()
        assert not any(m["type"] in ("inbox", "crew", "feed.snapshot", "feed.delta")
                       for _,m in phone.received[split:])
        next_snapshot = len(server.snapshot_at)
        server.deny_watch = False
        phone.get("crew")
        if not any(m["type"] == "inbox" for _,m in phone.received[split:]):
            phone.get("inbox")
        recovery = [(t,m) for t,m in phone.received[split:] if m["type"] == "inbox"]
        assert recovery and "stale" not in recovery[0][1] and recovery[0][1]["sessions"]
        assert next(c for c in recovery[0][1]["sessions"] if c["id"] == TID)["prompt"]["id"] != p["id"]
        assert 0 <= recovery[0][0] - server.snapshot_at[next_snapshot] < .1
        assert any(m["type"] == "feed.snapshot" and m["items"][-1]["id"] == "waiting"
                   for _,m in phone.received[split:])
        assert phone.prompt()["id"] != p["id"]


def turn():
    with fixture() as (phone, server):
        phone.send("feed.open", id=TID)
        snap = phone.get("feed.snapshot")
        assert phone.get("live")["lines"]
        server.turns[TID] = "idle"
        done = phone.get("feed.delta")
        assert done["items"] == [] and done["cursor"] == snap["cursor"] and done["turn"] == "idle"
        assert [m["lines"] for _,m in phone.received if m["type"] == "live"][-1] == []
        server.turns[TID] = "working"
        assert phone.get("feed.delta")["turn"] == "working"
        assert phone.get("live")["lines"]
        start = clock()
        server.truncated = server.bad_detection = True
        assert phone.get("live", timeout=6)["lines"] == []
        assert 4.9 <= clock() - start < 5.7


def resize():
    with fixture(silent=True) as (phone, server):
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.frame")
        start = clock()
        phone.send("term.size", id=TID, cols=52, rows=40)
        assert phone.get("term.closed", timeout=6)["code"] == "busy"
        assert 4.95 <= clock() - start < 5.5
        eventually(lambda: server.control[-1]["action"] == "release", .5)


def pressure():
    with fixture(monitor=True) as (phone, server):
        phone.send("feed.open", id=TID)
        gen = phone.get("feed.snapshot")["gen"]
        initial = metrics(phone)["rss"]
        phone.drain.clear()
        for i in range(140):
            phone.send("feed.detail", id=TID, gen=gen, item="msg1", nonce=f"detail_{i:03}")
        # Ensure the pipe has filled before issuing requests that a newer
        # open should invalidate. A line already in the pipe is irrevocable.
        eventually(lambda: server.calls.count("test.detail") >= 2)
        time.sleep(.05)
        phone.send("feed.before", id=TID, gen=gen, before="msg1", nonce="old_page")
        phone.send("feed.peek", ids=[OTHER], nonce="old_peek")
        time.sleep(float(os.environ.get("HERDR_TEST_STALL", ".8")))
        assert phone.process.poll() is None
        phone.send("feed.open", id=OTHER)
        phone.send("ping", t=8888)
        time.sleep(.06)
        phone.drain.set()
        pong = phone.get("pong", lambda m:m["t"] == 8888)
        assert pong["peak"] < 4*1024*1024 and pong["rss"] - initial < 32*1024*1024, pong
        phone.get("feed.snapshot", lambda m:m["id"] == OTHER)
        time.sleep(.2)
        phone.ping()
        assert not any(m.get("nonce") in ("old_page", "old_peek") for _,m in phone.received)
        return f"peak queue {pong['peak']} bytes, RSS growth {(pong['rss']-initial)/1048576:.1f} MiB"


def late_page():
    with fixture(hold_detail=True) as (phone, server):
        phone.send("feed.open", id=TID)
        gen = phone.get("feed.snapshot")["gen"]
        phone.send("feed.detail", id=TID, gen=gen, item="msg1", nonce="slow_detail")
        assert server.entered.wait(1)
        phone.send("feed.before", id=TID, gen=gen, before="msg1", nonce="late_page")
        server.items[TID].append(dict(kind="assistant", id="msg2", text="new"))
        time.sleep(.35)
        server.allow.set()
        phone.get("feed.delta")
        time.sleep(.2)
        phone.ping()
        assert [(m["type"], m.get("gen")) for _, m in phone.received
                if m.get("nonce") == "late_page"] == [("feed.page", gen)]
        phone.send("feed.before", id=TID, gen=gen, before="msg1", nonce="current_page")
        assert phone.get("feed.page")["nonce"] == "current_page"


def late_peek():
    with fixture(peek_delay=.5) as (phone, server):
        phone.wait_card(feed="ready")
        phone.send("feed.peek", ids=[TID], nonce="stale_peek", limit=30)
        assert server.peek_begin.wait(1)
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        phone.send("feed.close", id=TID)
        time.sleep(.65)
        phone.ping()
        assert not any(m.get("nonce") == "stale_peek" for _,m in phone.received)


def clock_jumps():
    with scratch() as home:
        script = """
import os, sys
sys.path.insert(0, sys.argv[1])
import ledger
ledger.now = lambda: wall
ledger.elapsed = lambda: tick
wall, tick = 2_000_000_000_000, 1_000
book = ledger.Ledger()
with book.db:
    book.db.executemany("INSERT INTO actions VALUES (?,'t','rename',x'00','delivered','',?,?,NULL)",
                        [(str(n), wall, wall) for n in range(5002)])
wall += 9 * 86400000
book.maintain()
assert book.lookup("0")
book.close()
book = ledger.Ledger()
assert book.lookup("0")
wall -= 20 * 86400000
tick += ledger.RETENTION + 1
book.maintain()
assert not book.lookup("0") and book.lookup("2")
book.close()
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", script, str(BRIDGE)],
                       env=dict(HOME=str(home), HERDR_LINK_STATE=str(home/"state")), check=True)


def observer_lock():
    with fixture() as (phone, server):
        server.change()
        p = phone.prompt()
        shared = phone.base / ".config/herdr/link-shared"
        record = next(f for f in shared.glob("*/*.prompt") if json.loads(f.read_bytes())["base"])
        with record.open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            key = phone.issue("answer", prompt=p["id"], fp=p["fp"], option="yes")
            time.sleep(.3)
            assert not server.effects
        phone.outcome(key)
        assert len(server.effects) == 1


def missing_frames():
    with fixture(behavior="stay") as (phone, server):
        server.change()
        p = phone.prompt()
        nonce = phone.issue("answer", prompt=p["id"], fp=p["fp"], option="yes")
        eventually(lambda: bool(server.effects))
        server.truncated = server.bad_detection = True
        time.sleep(.35)
        server.truncated = server.bad_detection = False
        server.change(status="idle", text="done")
        phone.outcome(nonce)
        assert len(server.effects) == 1


def stale_frame():
    # The disappearance B is sampled, but its reply is held until after
    # another worker has had time to try the original answer against A'.
    for other in ("clear", "approve:other"):
        with pair() as (phone, desk, server):
            server.change()
            first = phone.prompt()
            desk.prompt()
            server.pause_read = TID
            server.change(status="idle", text=other)
            assert server.slow_entered.wait(1)
            server.screens[TID] = "approve:1"
            nonce = phone.issue("answer", prompt=first["id"], fp=first["fp"], option="yes")
            time.sleep(.15)
            assert not server.effects
            server.slow_allow.set()
            phone.outcome(nonce, "rejected", "prompt_changed")
            assert other in server.reads and not server.effects

    # Nor may a slow old A restore the prompt after a newer clear.
    with pair() as (phone, desk, server):
        server.change()
        first = phone.prompt()
        desk.prompt()
        server.pause_read = TID
        server.event()
        assert server.slow_entered.wait(1)
        server.change(status="idle", text="clear")
        nonce = phone.issue("stop")
        time.sleep(.12)
        server.slow_allow.set()
        phone.outcome(nonce, "rejected", "not_running")
        shared = phone.base / ".config/herdr/link-shared"
        assert not any(json.loads(f.read_bytes()).get("base") for f in shared.glob("*/*.prompt"))
        server.change()
        answer(phone, first)
        assert not server.effects


def approvals():
    # The 250 ms safety deadline includes scheduling. Isolate the fake
    # server from the Python GIL of the other stress tests.
    script = "import sys; sys.path.insert(0, sys.argv[1]); import load_cases; print(load_cases.slow_approvals())"
    return subprocess.check_output([sys.executable, "-I", "-B", "-c", script, str(HERE)],
                                   timeout=55, text=True).strip()


def slow_approvals():
    # Ten different terminals in parallel, ten rounds each. All three
    # clients observe every terminal, each read takes 200 milliseconds.
    flags = busy(10)
    ids = list(flags["panes"])
    with pair(**flags, delay_reads=dict.fromkeys(ids, .2)) as (phone, desk, server):
        third = Phone(phone.base, server, "third")
        try:
            clients = [phone, desk, third]
            durations = []
            for turn in range(10):
                fp = f"question{turn}"
                for tid in ids:
                    server.change(tid, "blocked", "approve:" + fp, notify=False)
                server.event()
                actor = clients[turn % len(clients)]
                actor.get("inbox", lambda _: all(actor.cards.get(t, {}).get("prompt", {}).get("fp") == fp
                                                 for t in ids), timeout=4)
                keys = {}
                for tid in ids:
                    started = clock()
                    keys[actor.issue("answer", id=tid, prompt=actor.cards[tid]["prompt"]["id"],
                                     fp=fp, option="yes")] = started
                while keys:
                    m = actor.get("result", timeout=6)
                    assert m["status"] == "delivered", (turn, m["code"], m["status"])
                    durations.append(actor.last_time - keys.pop(m["nonce"]))
            assert len(server.effects) == 100
            assert len({(tid, frame) for tid,frame,_,_,_ in server.writes}) == 100
            assert all(p.get("keys") == ["enter"] for _,p,_ in server.effects)
            return f"100/100 delivered, 100 distinct writes, median {statistics.median(durations)*1000:.1f} ms"
        finally:
            third.finish()


def soak():
    seed = random.SystemRandom().getrandbits(48)
    rng = random.Random(seed)
    flags = busy(12)
    ids = list(flags["panes"])
    large = ids[-1]
    with pair(**flags, monitor=True, slow_tid=large, large={large:512}) as (phone, desk, server):
        clients = [phone, desk]
        for w in clients:
            w.wait_card(feed="ready")
        assert server.slow_entered.wait(2)
        latency = []
        peak = prompts = drops = 0
        start = clock()
        baseline = {}
        growth = 0
        step = 0
        while clock() - start < 20:
            actor = rng.choice(clients)
            if rng.random() < .13:
                actor.send("conn.close")
                actor.open()
                drops += 1
            tid = rng.choice(ids[:-1])
            for t in ids:
                server.event("pane.updated", t)
            t = clock()
            actor.send("feed.open", id=tid)
            actor.get("feed.snapshot", lambda m:m["id"] == tid)
            latency.append(actor.last_time - t)
            if step % 13 == 3:
                target = rng.choice(ids[:-1])
                fp = f"soak{step}"
                server.change(target, "blocked", "approve:" + fp)
                for w in clients:
                    w.get("inbox", lambda _: w.cards.get(target, {}).get("prompt", {}).get("fp") == fp,
                          timeout=1.5)
                    prompts += 1
                server.change(target, "working", "running")
            for w in clients:
                msg = metrics(w)
                peak = max(peak, msg["peak"])
                if clock() - start > 3:
                    growth = max(growth, msg["rss"] - baseline.setdefault(w, msg["rss"]))
            step += 1
            time.sleep(.085)
        p95 = sorted(latency)[int(.95 * len(latency))]
        detail = (f"{len(latency)} opens, p95 {p95*1000:.1f} ms, queue peak {peak} B, "
                  f"max RSS growth {growth/1048576:.2f} MiB after warmup, {prompts} prompt observations, "
                  f"{drops} reconnects, seed {seed}")
        assert p95 < .050 and peak < 4*1024*1024 and growth < 32*1024*1024, detail
        assert prompts >= 12 and drops and len(latency) >= 80, detail
        return detail


def consumed():
    with pair(lost_digit=True) as (phone, desk, server):
        server.change(text="approve:digit")
        first = phone.prompt("digit")
        stale = desk.prompt("digit")
        answer(phone, first, "unknown", "unavailable")
        server.truncated = server.bad_detection = True
        server.event()
        eventually(lambda: "detection" in server.sources)
        desk.get("inbox", lambda _: "prompt" not in desk.cards[TID])
        server.truncated = server.bad_detection = False
        server.change(text="unknown:parser version")
        eventually(lambda: "unknown:parser version" in server.reads)
        server.change(text="approve:digit")
        time.sleep(.45)
        for client, old in ((desk, stale), (phone, first)):
            client.ping()
            assert "prompt" not in client.cards[TID] and client.cards[TID]["state"] == "needs_you"
            answer(client, old)
        assert len(server.effects) == 1
        server.change(status="idle", text="ready")
        desk.wait_card(state="idle")
        server.change(text="approve:digit")
        assert desk.prompt("digit")["id"] != stale["id"]


def paused_claim(crash=False):
    with pair(test_hooks=True) as (phone, desk, server):
        phone.finish()
        server.allow.clear()
        (phone.base / "pause_claim").touch()
        phone.start()
        server.change(text="approve:digit")
        old = desk.prompt("digit")
        p = phone.prompt("digit")
        n = phone.issue("answer", prompt=p["id"], fp=p["fp"], option="yes")
        assert server.entered.wait(1)
        if crash:
            phone.finish(kill=True)
            server.event()
            desk.get("inbox", lambda _: "prompt" not in desk.cards[TID])
            answer(desk, old)
        else:
            server.change(text="approve:replacement")
            time.sleep(.28)
            server.allow.set()
            phone.outcome(n, "rejected", "prompt_changed")
        assert (phone.base / "synced").exists() and not server.effects


def crash_claim():
    paused_claim(True)


def answer_foreground():
    with fixture() as (phone, server):
        server.change(text="approve:digit")
        p = phone.prompt("digit")
        server.foreground[TID] = "claude"
        answer(phone, p)
        assert not server.effects


def arrows():
    sequence = [(["down"], "approve:arrows:2"), (["down"], "approve:arrows:3"), (["enter"], "approve:next")]
    with fixture(panes={TID: pane(TID)}, repaints=sequence.copy()) as (phone, server):
        server.change(text="approve:arrows:1")
        p = phone.prompt("arrows:1")
        answer(phone, p, "delivered", "")
        assert [params["keys"] for _,params,_ in server.effects] == [step for step,_ in sequence]
        assert [frame for _,frame,_,_,_ in server.writes] == [f"approve:arrows:{n}" for n in (1, 2, 3)]


def wrong_tick():
    with fixture(behavior="wrong_tick") as (phone, server):
        server.change(text="approve:select:")
        p = phone.prompt("select:")
        n = phone.issue("answer", prompt=p["id"], fp=p["fp"], option="toggle")
        phone.outcome(n, "unknown", "unavailable", timeout=6)
        assert len(server.effects) == 1


def intermediate_tick():
    with pair(hold_key=True, behavior="stay") as (phone, desk, server):
        server.change(text="approve:list:")
        p = phone.prompt("list:")
        desk.prompt("list:")
        n = phone.issue("answer", prompt=p["id"], fp=p["fp"], options=["1"])
        assert server.entered.wait(1)
        server.change(text="approve:list:2")
        desk.prompt("list:2")
        server.change(text="approve:list:1")
        desk.prompt("list:1")
        server.allow.set()
        r = phone.outcome(n, "rejected", "prompt_changed")
        assert "未提交" in r["message"]
        assert [p["keys"] for _,p,_ in server.effects] == [["space"]]


def writein():
    with fixture(behavior="stay") as (phone, server):
        server.change(text="approve:writein:")
        p = phone.prompt("writein:")
        n = phone.issue("answer", prompt=p["id"], fp=p["fp"], text="mine")
        phone.outcome(n, "unknown", "unavailable", timeout=6)
        assert [m for m,_,_ in server.effects] == ["pane.send_text", "pane.send_keys"]


def drafts():
    with fixture() as (phone, server):
        n = phone.issue("send", text="X")
        eventually(lambda: TID in server.drafts)
        server.change(text="approve:interrupt")
        phone.outcome(n, "unknown", "prompt_pending")
        server.change(status="idle", text="ready")
        for mode in ("submit", "fill"):
            phone.act("send", "rejected", "draft", mode=mode, text="Y")
        assert len(server.effects) == 1 and server.drafts[TID] == "X"
        server.drafts.pop(TID)
        n = phone.issue("send", text="Z")
        eventually(lambda: TID in server.drafts)
        server.drafts[TID] = "edited on Mac"
        assert "输入框" in phone.outcome(n, "unknown", "draft")["message"]
        assert len(server.effects) == 2 and server.drafts[TID] == "edited on Mac"


def incomplete_question():
    with fixture() as (phone, server):
        server.change(status="idle", text="cut:long question\n" + "context\n"*6 + "› ")
        start = clock()
        n = phone.issue("send", text="no append")
        assert phone.outcome(n, "pending", "waiting")["message"]
        assert 1.49 < clock()-start < 2 and not server.effects
        phone.outcome(n, "rejected", "unavailable", timeout=7)
        assert 7.95 < clock()-start < 8.5 and not server.effects


def known_questions():
    capture = HERE / "prompt_screens/real/claude-bash.json"
    frame = json.loads(capture.read_text())["ansi"]
    for change in ("Do you want to pay?", "Sign in now?", "Grant trust?", "Delete production data?", "Unfamiliar tool"):
        if change == "Unfamiliar tool":
            modified = frame.replace("Bash command", change).replace("Do you want to proceed?", "Allow payment?")
        else:
            modified = frame.replace("Do you want to proceed?", change)
        assert modified != frame
        with fixture(real_worker=True, panes={TID: pane(TID, "claude")}, screens={TID:frame}) as (phone, server):
            old = phone.cards[TID]["prompt"]
            server.change(status="idle", text=modified)
            phone.get("inbox", lambda _: "prompt" not in phone.cards[TID])
            assert phone.cards[TID]["state"] == "needs_you"
            answer(phone, old, option="1")
            assert not server.effects


def cut_editor():
    capture = (HERE / "prompt_screens/codex.txt").read_text()
    editor = capture.split("# text 100\n")[1].split("  enter to submit all")[0]
    editor = editor.replace("  ›", "  extra context\n"*7 + "  ›")
    with fixture(real_worker=True, panes={TID:pane(TID)}, screens={TID:editor}) as (phone, server):
        start = clock()
        n = phone.issue("send", text="not for this editor")
        assert phone.outcome(n, "pending", "waiting")["message"]
        assert 1.49 < clock()-start < 2 and not server.effects
        r = phone.get("result", lambda m: m["nonce"] == n, timeout=7)
        assert 7.95 < clock()-start < 8.5
        assert r["status"] == "rejected" and r["code"] in ("prompt_pending", "unavailable") and not server.effects


def provisional():
    with fixture(panes={TID:dict(pane(TID), agent_session=None)}) as (phone, server):
        key = phone.cards[TID]["key"]
        server.panes[TID]["agent_session"] = pane(TID)["agent_session"]
        server.event()
        phone.get("inbox", lambda _: phone.cards[TID]["key"] != key)
        phone.act("send", key=key, text="first", madeAt=stamp()-61_000)
        server.panes[TID]["agent_session"]["value"] = "replacement"
        server.items["replacement"] = []
        phone.act("send", "rejected", "changed", key=key, text="wrong conversation")
        assert [i["text"] for i in server.items[TID] if i["kind"] == "user"] == ["first"]


def early_launch_event():
    with pair(hold_launch="tab.reply") as (phone, desk, server):
        first = phone.issue("launch", kind="claude", text="FIRST")
        assert server.entered.wait(1)
        desk.wait_card(NEW, agent="shell")
        second = desk.issue("rename", id=NEW, title="after launch")
        time.sleep(.15)
        assert [m for m,_,_ in server.effects] == ["tab.create"]
        server.allow.set()
        assert phone.outcome(first, "pending")["created"]
        phone.outcome(first)
        desk.outcome(second)
        assert [m for m,_,_ in server.effects] == [
            "tab.create", "agent.start", "pane.send_text", "pane.send_keys", "pane.rename"]


def launch_reserved():
    with pair(start_status="working") as (phone, desk, server):
        key = phone.issue("launch", kind="claude", text="FIRST")
        early = phone.get("result")
        assert early["status"] == "pending" and early["created"] and early["id"] == NEW
        desk.wait_card(NEW, state="working")
        phone.send("outcome", nonces=[key])
        assert phone.outcome(key, "pending") == early
        other = desk.issue("send", id=NEW, text="SECOND")
        time.sleep(.35)
        assert not server.drafts and not server.items[NEW]
        server.change(NEW, "idle", "ready")
        phone.outcome(key)
        desk.outcome(other)
        assert [i["text"] for i in server.items[NEW]] == ["FIRST", "SECOND"]
        assert [m["status"] for _,m in phone.received if m.get("nonce")==key] == [
            "pending", "pending", "delivered"]


def launch_replaced():
    with fixture(start_status="working", late_ref=True) as (phone, server):
        key = phone.issue("launch", kind="claude", text="FIRST")
        phone.get("result")
        eventually(lambda: sum(t == NEW for t,_ in server.read_at) >= 2)
        server.groups[NEW] = 444
        server.change(NEW, "idle", "ready")
        phone.outcome(key, "delivered", "not_sent")
        assert [m for m,_,_ in server.effects] == ["tab.create", "agent.start"]


def retired_echo():
    with fixture(block=True) as (phone, server):
        phone.send("feed.open", id=TID)
        phone.get("feed.snapshot")
        r = phone.act("send", "unknown", "unavailable", text="identical")
        server.items[TID].append(dict(id="local", kind="user", text="identical", at=stamp()))
        assert "nonce" not in phone.get("feed.delta")["items"][-1]
        phone.send("outcome", nonces=[r["nonce"]])
        assert phone.outcome(r["nonce"], "unknown", "unavailable") == r


def typing_burst():
    for interrupt in (False, True):
        with pair(input_delay=.008, hold_key=True) as (phone, desk, server):
            phone.send("term.open", id=TID, cols=48, rows=30)
            phone.get("term.ready")
            start = clock()
            expected = []
            for n in range(1, 68):
                time.sleep(max(0, start + (n-1)*.012 - clock()))
                if n % 5:
                    ch = chr(64+n%26) if n % 3 else "字"
                    phone.send("term.text", id=TID, n=n, text=ch)
                else:
                    ch = "\x1b[A"
                    phone.send("term.key", id=TID, n=n, key="up")
                if not interrupt or n <= 33:
                    expected.append(ch)
                if interrupt and n == 33:
                    # Start a peer answer during the last RPC's 8 ms reply
                    # delay. Keep the answer outstanding for the remaining keys.
                    eventually(lambda: "".join(p["text"] for _,p,_ in server.effects) == "".join(expected))
                    server.change()
                    prompt = desk.prompt()
                    key = desk.issue("answer", prompt=prompt["id"], fp=prompt["fp"], option="yes")
                    assert server.entered.wait(1)
                    start = clock() - n*.012
            echoes = [phone.get("term.echo") for _ in range(67)]
            assert sorted(e["n"] for e in echoes) == list(range(1, 68))
            assert sorted(e["n"] for e in echoes if e.get("dropped")) == (
                list(range(34, 68)) if interrupt else [])
            if interrupt:
                server.allow.set()
                desk.outcome(key)
                assert [p["keys"] for _,p,_ in server.effects if "keys" in p] == [["enter"]]
            assert "".join(p.get("text", "") for _,p,_ in server.effects) == "".join(expected)
    return "67 ordered, then 33 ordered and 34 dropped with echoes during approval"


def coalesced_keys():
    with fixture(input_delay=.025) as (phone, server):
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        keys = [("text", "x"), ("text", "字"*1364), ("up", "\x1b[A"), ("text", "a"),
                ("enter", "\r"), ("text", "中"), ("tab", "\t"), ("text", "end")]
        packets = []
        for n, (key, text) in enumerate(keys, 1):
            data = dict(text=text) if key == "text" else dict(key=key)
            packets.append(line(dict(conn=phone.conn, id=TID, view=1, n=n,
                                     type="term." + next(iter(data)), **data)))
        phone.raw(b"".join(packets))
        echoes = [phone.get("term.echo") for _ in keys]
        assert [e["n"] for e in echoes if not e.get("dropped")] == list(range(1, len(keys)+1))
        writes = [p["text"] for _,p,_ in server.effects]
        assert "".join(writes) == "".join(text for _,text in keys)
        assert len(writes) < len(keys) and all(len(s.encode()) <= 4096 for s in writes)
        return f"{len(keys)} mixed inputs in {len(writes)} writes"


def aged_answer():
    with fixture() as (phone, server):
        server.change()
        prompt = phone.prompt()
        # Initial resolve is fast, then two final snapshots take 300 ms
        # each. The successful third observation is fresh.
        server.snapshot_delays = [0] + [0, .3] * 2  # viewport, then post-read snapshot
        start = clock()
        answer(phone, prompt, "delivered", "")
        assert len(server.effects) == 1 and server.effects[0][1]["keys"] == ["enter"]
        written = server.effects[0][2]
        assert written-start >= .6 and sum(t == TID and start < at < written for t,at in server.read_at) >= 3
        return f"one key after {(written-start)*1000:.1f} ms"


def aged_claim():
    with fixture(test_hooks=True) as (phone, server):
        phone.finish()
        (phone.base / "pause_claim").touch()
        server.allow.clear()
        phone.start()
        server.change(text="approve:digit")
        p = phone.prompt("digit")
        key = phone.issue("answer", prompt=p["id"], fp=p["fp"], option="yes")
        assert server.entered.wait(1)
        time.sleep(.28)
        server.allow.set()
        phone.outcome(key)
        assert server.calls.count("test.claim") == 2
        assert [p["text"] for _,p,_ in server.effects] == ["1"]


def aged_limit():
    with fixture() as (phone, server):
        server.change()
        prompt = phone.prompt()
        server.snapshot_delays = [0] + [0, .3] * 6
        start = clock()
        answer(phone, prompt, "rejected", "busy")
        assert not server.effects and .9 <= clock()-start < 2
        assert len(server.snapshot_delays) >= 2


def delayed_keys():
    with pair(test_hooks=True) as (phone, desk, server):
        phone.finish()
        (phone.base / "pause_manual").touch()
        server.allow.clear()
        phone.start()
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        phone.send("term.text", id=TID, n=1, text="queued")
        assert server.entered.wait(1)
        server.stall = True
        other = desk.issue("send", text="action")
        eventually(lambda: TID in server.drafts)
        phone.send("term.key", id=TID, n=2, key="enter")
        echo = phone.get("term.echo", timeout=.3)
        assert echo["n"] == 2 and echo["dropped"]
        server.allow.set()
        desk.outcome(other)
        echo = phone.get("term.echo")
        assert echo["n"] == 1 and echo["dropped"]
        assert not any(m.get("action") == "input" for m in server.control)
        assert [m for m,_,_ in server.effects] == ["pane.send_text", "pane.send_keys"]


def key_generation():
    with pair(test_hooks=True) as (phone, desk, server):
        phone.finish()
        (phone.base / "pause_manual").touch()
        server.allow.clear()
        phone.start()
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        phone.send("term.key", id=TID, n=1, key="enter")
        assert server.entered.wait(1)
        # These inputs can be joined behind the first key. A complete
        # action in the gap invalidates every original sequence number.
        phone.send("term.text", id=TID, n=2, text="queued")
        phone.send("term.key", id=TID, n=3, key="tab")
        phone.send("term.key", id=TID, n=4, key="enter")
        phone.ping()
        desk.act("rename", title="generation")
        server.allow.set()
        echoes = [phone.get("term.echo") for _ in range(4)]
        assert [e["n"] for e in echoes if e.get("dropped")] == [1, 2, 3, 4]
        assert len(server.effects) == 1 and len(server.control) == 1


def stop_ignored():
    with fixture(behavior="stay") as (phone, server):
        server.change(status="working", text="❯\n? for shortcuts")
        phone.wait_card(state="working")
        key = phone.issue("stop")
        phone.outcome(key, "unknown", "unavailable", timeout=6)
        assert len(server.effects) == 1


def interruption_lines():
    lines = {"claude": "  ⎿  Interrupted · What should Claude do instead?",
             "agy": "  ⎿  Interrupted · What should Antigravity CLI do instead?",
             "codex": "■ Conversation interrupted - use /feedback if something went wrong"}
    for agent, line in lines.items():
        with fixture(behavior="stay", panes={TID:pane(TID, agent, "working")},
                     screens={TID:line + "\nworking"}) as (phone, server):
            n = phone.issue("stop")
            eventually(lambda: bool(server.effects))
            time.sleep(.45)
            phone.ping()
            assert not any(m.get("nonce") == n for _,m in phone.received)
            server.screens[TID] += "\n" + line
            phone.outcome(n)
            assert len(server.effects) == 1


def stop_reappears():
    with fixture() as (phone, server):
        server.change(status="working", text="busy")
        phone.wait_card(state="working")
        server.pause_read = TID
        n = phone.issue("stop")
        assert server.slow_entered.wait(1)
        server.change(status="idle", text="ready")
        phone.wait_card(state="idle")
        server.change(status="working", text="other turn")
        phone.wait_card(state="working")
        server.slow_allow.set()
        phone.outcome(n, "rejected", "not_running")
        assert not server.effects


def stop_replaced():
    with fixture() as (phone, server):
        server.panes[TID]["state_change_seq"] = 1
        server.change(status="working", text="busy")
        phone.wait_card(state="working")
        server.pause_read = TID
        n = phone.issue("stop")
        assert server.slow_entered.wait(1)
        server.panes[TID].update(state_change_seq=3, completion_seq=2)
        server.change(status="working", text="new turn")
        server.slow_allow.set()
        phone.outcome(n, "rejected", "not_running")
        assert not server.effects


def persistence():
    with fixture(test_hooks=True) as (phone, server):
        (phone.base / "fail_finish").touch()
        data = dict(text="once", nonce="finish_01", madeAt=stamp())
        r = phone.act("send", **data)
        assert phone.act("send", **data) == r
        phone.act("send", "rejected", "mismatch", **dict(data, text="other"))
        phone.send("outcome", nonces=[r["nonce"]])
        assert phone.outcome(r["nonce"]) == r
        (phone.base / "write_ok").touch()
        wait_recorded(phone, [r["nonce"]], "delivered")
        phone.finish()
        phone.start()
        assert phone.act("send", **data) == dict(r, conn=phone.conn) and len(server.effects) == 2


def failed_query():
    with fixture(stall=True, test_hooks=True) as (phone, server):
        n = phone.issue("send", text="in progress")
        assert server.entered.wait(1)
        (phone.base / "fail_query").touch()
        phone.send("outcome", nonces=[n])
        m = phone.get("error", lambda m: m["nonce"] == n)
        assert m["code"] == "busy" and not any(m["type"] == "result" for _,m in phone.received)
        (phone.base / "read_ok").touch()
        server.allow.set()
        phone.outcome(n)
        assert len(server.effects) == 2


def rollback_fresh():
    with fixture() as (phone, server):
        data = dict(text="once", nonce="clock_replay", madeAt=stamp())
        phone.act("send", **data)
        phone.finish()
        path = phone.base / "state/ledger.db"
        # 48 h of sleep-inclusive elapsed time. The wall clock is back
        # inside the original window when the process restarts.
        with sqlite3.connect(path) as db:
            db.executemany("INSERT INTO actions SELECT ?,target,kind,digest,status,code,created,updated,result_id "
                           "FROM actions WHERE nonce='clock_replay'", [(f"newer_{i}",) for i in range(5000)])
            db.execute("UPDATE retention SET tick=tick-?", (48*3600*1000+1000,))
        db.close()
        phone.start()
        phone.send("outcome", nonces=[data["nonce"]])
        phone.outcome(data["nonce"], "rejected", "gone")
        phone.act("send", text="fresh", madeAt=stamp())
        phone.act("send", "rejected", "expired", text="stale", madeAt=stamp()-43_201_000)
        assert len(server.effects) == 4


def aged_input():
    for stage in ("paste", "enter", "stop"):
        with fixture() as (phone, server):
            server.change(status="working", text="working")
            phone.wait_card(state="working")
            eventually(lambda: "pane.process_info" in server.calls)
            # Initial foreground + post-read foreground, then the final
            # guard for paste/Esc and one more for Enter.
            server.pause_foreground = 4 if stage == "enter" else 3
            n = phone.issue("stop") if stage == "stop" else phone.issue("send", text="guarded")
            assert server.entered.wait(1)
            server.screens[TID] = "approve:appeared"
            time.sleep(.30)
            server.allow.set()
            phone.outcome(n, "unknown" if stage == "enter" else "rejected", "prompt_pending")
            assert [m for m,_,_ in server.effects] == (["pane.send_text"] if stage == "enter" else [])
    with fixture() as (phone, server):
        eventually(lambda: "pane.process_info" in server.calls)
        server.pause_foreground = 3
        n = phone.issue("send", text="once")
        assert server.entered.wait(1)
        time.sleep(.3)
        server.allow.set()
        phone.outcome(n)
        assert [m for m,_,_ in server.effects] == ["pane.send_text", "pane.send_keys"]


def manual_appearance():
    with pair(behavior="stay") as (phone, desk, server):
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        server.change(text="approve:digit")
        old = desk.prompt("digit")
        phone.send("term.text", id=TID, n=1, text="1")
        assert not phone.get("term.echo").get("dropped")
        answer(desk, old)
        assert [p["text"] for _,p,_ in server.effects] == ["1"]
        desk.get("inbox", lambda _: desk.cards[TID].get("prompt", {}).get("id") not in (None, old["id"]))


def failed_keys():
    for lost in (True, False):
        with fixture(hold_launch="pane.send_text", lost_digit=lost) as (phone, server):
            phone.send("term.open", id=TID, cols=48, rows=30)
            phone.get("term.ready")
            phone.send("term.text", id=TID, n=1, text="1")
            assert server.entered.wait(1)
            phone.send("term.text", id=TID, n=2, text="tail")
            phone.send("term.key", id=TID, n=3, key="enter")
            phone.ping()
            if lost:
                server.allow.set()  # no reply, or leave the RPC to time out
            assert phone.get("term.closed", timeout=4)["code"] == "input_failed"
            echoes = [e for _, e in phone.received if e["type"] == "term.echo"]
            assert [(e["n"], e.get("dropped")) for e in echoes] == [(2, True), (3, True)], echoes
            server.allow.set()
            phone.send("term.key", id=TID, n=4, key="enter")
            phone.ping()
            assert [p["text"] for _,p,_ in server.effects] == ["1"]
    with fixture() as (phone, server):
        server.change()
        phone.prompt()
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        shared = phone.base / ".config/herdr/link-shared"
        path = next(f for f in shared.glob("*/*.prompt") if json.loads(f.read_bytes())["base"])
        with path.open("rb") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX)
            phone.send("term.text", id=TID, n=1, text="line")
            phone.send("term.key", id=TID, n=2, key="enter")
            assert [phone.get("term.echo")["n"] for _ in range(2)] == [1, 2]
            assert phone.get("term.closed")["code"] == "input_failed"
        assert not server.effects


def unrelated_launch():
    with pair(hold_launch="tab.reply") as (phone, desk, server):
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        n = desk.issue("launch", kind="shell", ref=OTHER)
        assert server.entered.wait(1)
        phone.send("term.text", id=TID, n=1, text="line")
        assert not phone.get("term.echo", timeout=.6).get("dropped")
        server.allow.set()
        desk.outcome(n)
        assert [p["text"] for m,p,_ in server.effects if m == "pane.send_text"] == ["line"]


def provisional_race():
    with fixture(test_hooks=True, panes={TID:dict(pane(TID), agent_session=None)}) as (phone, server):
        phone.finish()
        (phone.base / "provisional").touch()
        phone.start()
        key = phone.cards[TID]["key"]
        phone.send("term.open", id=TID, cols=48, rows=30)
        phone.get("term.ready")
        phone.send("term.text", id=TID, n=1, text="early", agent="codex", to=key)
        early = phone.get("term.echo")
        # Only action snapshots see the new session until the inbox catches up.
        server.panes[TID]["agent_session"] = pane(TID)["agent_session"]
        phone.act("send", key=key, text="first")
        server.panes[TID]["agent_session"]["value"] = "second"
        server.items["second"] = []
        phone.act("send", "rejected", "changed", key=key, text="wrong")
        assert phone.cards[TID]["key"] == key
        (phone.base / "caught_up").touch()
        server.event()
        phone.get("inbox", lambda _: phone.cards[TID]["key"] != key)
        card = phone.cards[TID]
        # The client rewrites queued drafts only when was matches.
        migrated = card["key"] if card.get("was") == key else key
        phone.act("send", "rejected", "changed", key=migrated, text="still wrong")
        assert "was" not in card and not early.get("dropped")
        phone.send("term.text", id=TID, n=2, text="late", agent="codex", to=key)
        assert phone.get("term.echo")["dropped"]
        assert server.effects[0][1]["text"] == "early"
        assert [m for m,_,_ in server.effects[1:]] == ["pane.send_text", "pane.send_keys"]


def launch_identity():
    with fixture(start_name="someone-else", late_ref=True) as (phone, server):
        n = phone.act("launch", "pending", kind="claude", text="never")["nonce"]
        phone.outcome(n, "delivered", "not_sent")
        assert len(server.effects) == 2
    with fixture(foreground={NEW:None}) as (phone, server):
        n = phone.act("launch", "pending", kind="claude", text="once")["nonce"]
        eventually(lambda: len(server.effects) == 2)
        time.sleep(.4)
        server.foreground[NEW] = "claude"
        phone.outcome(n)
        assert [i["text"] for i in server.items[NEW]] == ["once"]


def release_claim():
    for disconnect in (True, False):
        with fixture(test_hooks=True, slow_claim=not disconnect) as (phone, server):
            phone.finish()
            (phone.base / "pause_claim").touch()
            if disconnect:
                server.allow.clear()
            phone.start()
            server.change()
            p = phone.prompt()
            n = phone.issue("answer", prompt=p["id"], fp=p["fp"], option="yes")
            assert server.entered.wait(1)
            if disconnect:
                phone.send("conn.close")
                phone.open()
                server.allow.set()
                wait_recorded(phone, [n], "rejected")
            else:
                phone.outcome(n, "rejected", "busy")
                assert server.calls.count("test.claim") == 4
            assert not server.effects
            phone.finish()
            server.slow_claim = False
            phone.start()
            answer(phone, phone.prompt(), "delivered", "")
            assert len(server.effects) == 1


def torn_prompt():
    with fixture() as (phone, server):
        server.change()
        phone.prompt()
        phone.finish()
        shared = phone.base / ".config/herdr/link-shared"
        record = next(f for f in shared.glob("*/*.prompt") if json.loads(f.read_bytes())["base"])
        for damaged in (b"", b'{"consumed":'):
            record.write_bytes(damaged)
            phone.start()
            eventually(lambda: b'"damaged"' in record.read_bytes())
            phone.finish()
        phone.start()
        server.panes[TID]["label"] = "repaired"
        server.change(text="approve:different")
        eventually(lambda: "approve:different" in server.reads)
        phone.wait_card(title="repaired")
        assert "prompt" not in phone.cards[TID]
        server.change(status="idle", text="ready")
        phone.wait_card(state="idle")
        phone.act("send", text="recovered")
        server.change()
        answer(phone, phone.prompt(), "delivered", "")


def stop_card():
    with fixture() as (phone, server):
        server.change(status="working", text="busy")
        old = phone.wait_card(state="working")["stateAt"]
        server.panes[TID].update(state_change_seq=5, completion_seq=4)
        server.change(status="working", text="next turn")
        phone.get("inbox", lambda _: phone.cards[TID]["stateAt"] > old)
        phone.act("stop", "rejected", "invalid", turnAt=True)
        phone.act("stop", "rejected", "not_running", turnAt=old)
        assert not server.effects
        phone.act("stop", turnAt=phone.cards[TID]["stateAt"])
        assert len(server.effects) == 1


def fair_screens():
    flags = busy(5)
    for p in flags["panes"].values():
        p["agent_status"] = "blocked"
    with fixture(**flags, delay_reads=dict.fromkeys(flags["panes"], .9)) as (phone, server):
        # Concurrent RPCs may arrive in any order.
        eventually(lambda: len(server.read_at) >= 8)
        assert {tid for tid,_ in server.read_at[:8]} == set(server.panes)


def retired_terminals():
    with scratch() as home:
        script = """
import sys, fcntl
sys.path.insert(0, sys.argv[1])
import arbiter
wall = 2_000_000_000_000
arbiter.now = lambda: wall
for suffix in ('.active', '.lock', '.prompt'):
    arbiter.open_file('term_old', suffix).close()
paths = list(arbiter.directory().iterdir())
arbiter.prune(set())
wall += 6 * 86400_000
arbiter.prune(set())
assert all(p.exists() for p in paths)
arbiter.prune({'term_old'})
arbiter.prune(set())
wall += 2 * 86400_000
arbiter.prune(set())
assert all(p.exists() for p in paths)
wall += 6 * 86400_000
for p in paths:
    with p.open('rb') as locked:
        fcntl.flock(locked, fcntl.LOCK_EX)
        arbiter.prune(set())
        assert all(q.exists() for q in paths)
with paths[0].open('rb') as stale:
    arbiter.prune(set())
    assert not any(p.exists() for p in paths)
    try:
        arbiter.lock(stale)
    except arbiter.Reject:
        pass
    else:
        raise AssertionError('detached lock')
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", script, str(BRIDGE)],
                       env=dict(HOME=str(home), HERDR_LINK_SHARED=str(home/"shared")), check=True)


review = [wrong_tick, writein, stop_ignored, arrows, consumed, crash_claim, paused_claim, answer_foreground,
          intermediate_tick, drafts, incomplete_question, known_questions, cut_editor, provisional, early_launch_event, launch_reserved, launch_replaced,
          retired_echo, typing_burst, coalesced_keys, aged_answer, aged_claim, aged_limit,
          delayed_keys, key_generation, interruption_lines, stop_reappears, stop_replaced, persistence, failed_query, rollback_fresh,
          aged_input, manual_appearance, failed_keys, unrelated_launch, provisional_race, launch_identity,
          release_claim, torn_prompt, stop_card, fair_screens, retired_terminals]


cases = [soak, approvals, dormant, turn, resize, coalescing, foreground, pressure, late_peek,
         clock_jumps, unavailable, missing_frames, stale_frame, observer_lock, late_page,
         cold_fast, cold_slow, cold_unreachable, first_screens, hung_screen, reconnect_screen,
         newly_blocked, short_loss, reconnect_lost, *review]
