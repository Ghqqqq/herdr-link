"""Contention on a simulated Mac. Run in run_worker's timed group."""
import time

from run_worker import TID, OTHER, clock, eventually, fixture
from load_cases import busy


def tap_latency():
    samples = []
    for delay in (.25, .9):
        for kind in ("send", "answer", "stop"):
            flags = busy(15)
            if kind == "answer":
                flags["panes"][TID]["agent_status"] = "blocked"
                flags["screens"][TID] = "approve:1"
            elif kind == "send":
                flags["panes"][TID]["agent_status"] = "idle"
                flags["screens"][TID] = "ready"
            with fixture(**flags) as (phone, server):
                fields = {}
                if kind == "answer":
                    prompt = phone.prompt()
                    fields.update(prompt=prompt["id"], fp=prompt["fp"], option="yes")
                elif kind == "send":
                    fields.update(text="sample")
                # Slow just one complete sweep, including the addressed pane.
                # The action still has to take its own fresh screen afterwards.
                reads = set()
                original = server.reply
                def slow(method, params):
                    if method == "pane.read" and params["pane_id"] not in reads:
                        reads.add(params["pane_id"])
                        time.sleep(delay)
                    return original(method, params)
                server.reply = slow
                eventually(lambda: len(reads) >= 8 and server.panes[TID]["pane_id"] in reads, 2)
                # Let every passive slot enter slow() so an unsplit pool is saturated too.
                time.sleep(.05)
                count = len(server.snapshot_at)
                start = clock()
                key = phone.issue(kind, **fields)
                phone.outcome(key, timeout=5)
                assert server.snapshot_at[count] >= start
                samples.append((kind, int(delay*1000), (server.snapshot_at[count]-start)*1000))
                eventually(lambda: len(reads) == 15, 2)
    assert max(ms for _, _, ms in samples) < 20, samples
    return ", ".join(f"{kind}/{delay} {ms:.2f}" for kind, delay, ms in samples) + " ms to first snapshot"


def passive_progress():
    with fixture(**busy(15)) as (phone, server):
        original = server.reply
        def slow(method, params):
            if method == "pane.rename":
                time.sleep(.04)
            return original(method, params)
        server.reply = slow
        start = clock()
        pending = {phone.issue("rename", id=tid, title="sample"): tid for tid in list(server.panes)[:4]}
        seen = set()
        while pending:
            reply = phone.get("result")
            assert reply["status"] == "delivered", reply
            tid = pending.pop(reply["nonce"])
            seen.update(key for key, at in server.read_at if at >= start)
            if (len(seen) < 15 or len(server.effects) < 6) and clock() - start < 1.5:
                pending[phone.issue("rename", id=tid, title="sample")] = tid
        assert seen == set(server.panes) and len(server.effects) > 4
        return f"all 15 screens during {len(server.effects)} actions"


def launch_scans():
    with fixture(panes={}) as (phone, server):
        flags = busy(15)
        for p in flags["panes"].values():
            p["agent_status"] = "idle"
        original = server.reply
        scans = []
        def slow(method, params):
            if method == "pane.process_info":
                scans.append(clock())
                time.sleep(.25)
            return original(method, params)
        server.reply = slow
        server.items, server.screens, server.panes = flags["items"], flags["screens"], flags["panes"]
        server.event("pane.created")
        eventually(lambda: len(scans) >= 4)
        phone.wait_card(state="idle")
        count = len(server.snapshot_at)
        start = clock()
        phone.act("launch", kind="claude", access="ask")
        elapsed = server.snapshot_at[count] - start
        assert elapsed < .02, elapsed
        return f"{elapsed*1000:.1f} ms during process scans"


def busy_window():
    with fixture() as (phone, server):
        phone.wait_card(feed="ready")
        polls = []
        original = server.reply
        def count(method, params):
            if method == "test.feed" and params["tid"] == TID and not params.get("background"):
                polls.append(clock())
            return original(method, params)
        server.reply = count
        def sample(changing):
            phone.send("feed.open", id=TID)
            phone.get("feed.snapshot")
            polls.clear()
            start = clock()
            for i in range(60):
                if changing:
                    server.panes[OTHER]["revision"] += 1
                    server.event("pane.updated", OTHER)
                time.sleep(max(0, start + (i+1)*.035 - clock()))
            return len(polls)
        quiet, busy_count = sample(False), sample(True)
        # A completion on the open window still wakes it between polls.
        last = len(polls)
        eventually(lambda: len(polls) > last)
        time.sleep(.01)
        server.items[TID].append(dict(id="end", kind="assistant", text="ready"))
        server.turns[TID] = "idle"
        start = clock()
        server.change(TID, "done", "ready")
        assert phone.get("feed.delta")["items"][-1]["id"] == "end"
        end = phone.last_time - start
        assert end < .1, end
        # A replaced session on the open window also wakes it between polls.
        last = len(polls)
        eventually(lambda: len(polls) > last)
        time.sleep(.01)
        server.panes[TID]["agent_session"] = dict(kind="id", value="replaced")
        server.items["replaced"] = [dict(id="fresh", kind="assistant", text="after")]
        start = clock()
        server.event("pane.updated", TID)
        assert phone.get("feed.snapshot")["items"][-1]["id"] == "fresh"
        replaced = phone.last_time - start
        assert replaced < .1, replaced
        assert 0 < busy_count <= quiet + 1, (quiet, busy_count)
        return f"{quiet}/{busy_count} polls, final reply {end*1000:.1f} ms, replaced {replaced*1000:.1f} ms"


def feed_sweep():
    with fixture(panes={}) as (phone, server):
        flags = busy(15)
        original = server.reply
        reads = {}
        def slow(method, params):
            if method == "test.feed" and params.get("background"):
                reads.setdefault(params["tid"], clock())
                time.sleep(.04)
            return original(method, params)
        server.reply = slow
        server.items, server.screens, server.panes = flags["items"], flags["screens"], flags["panes"]
        server.event("pane.created")
        eventually(lambda: bool(reads))
        start = clock()
        while clock() - start < 1.5 and len(reads) < 15:
            server.panes[TID]["revision"] += 1
            server.event("pane.updated")
            time.sleep(.02)
        assert set(reads) == set(server.panes), len(reads)
        assert {tid for tid, _ in server.read_at} == set(server.panes)
        return f"15 panes within {(max(reads.values())-start)*1000:.1f} ms"
