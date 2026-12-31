"""The real parser, arbiter and worker, with only a fake Herdr server."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from run_worker import BRIDGE, NEW, TID, eventually, fixture, pair
from startup_timeline import Timeline
from trust_screens import trust_screen

SWITCHES = dict(claude="--dangerously-skip-permissions", codex="--dangerously-bypass-approvals-and-sandbox",
                agy="--dangerously-skip-permissions")


def inputs(server):
    return [params.get("keys", params.get("text")) for method, params, _ in server.effects
            if method in ("pane.send_keys", "pane.send_text")]


def card(phone):
    def shown(_):
        return "prompt" in phone.cards.get(NEW, {})
    if not shown(None):
        phone.get("inbox", shown)
    assert phone.cards[NEW]["state"] == "needs_you"
    return phone.cards[NEW]["prompt"]


def launch_access():
    with fixture() as (phone, server):
        for value in (False, None, "", "FULL", "auto", [], 3, {}):
            phone.act("launch", "rejected", "invalid", kind="claude", access=value)
        assert not server.effects
        shell = dict(kind="shell", nonce="one_shell")
        result = phone.act("launch", access="?", **shell)
        assert result == phone.act("launch", access="ask", **shell)
        assert [m for m, _, _ in server.effects] == ["tab.create"]

    for agent, switch in SWITCHES.items():
        with fixture(real_worker=True, start_status="blocked") as (phone, server):
            server.start_screen = trust_screen(agent, "~", home=agent == "claude")
            request = dict(kind=agent, access="ask", nonce="ask_once", text="keep in draft")
            key = phone.act("launch", "pending", **request)["nonce"]
            phone.outcome(key, "delivered", "not_sent")
            assert "args" not in server.attempts[0][1] and not inputs(server)
            phone.act("launch", "rejected", "mismatch", **dict(request, access="full"))
            prompt = card(phone)
            assert prompt["detail"] == "~" and prompt["kind"] == "approval"
            # The same keys remain available to an explicit human answer.
            if agent == "claude":
                server.trust_moved = trust_screen(agent, "~", home=True, selected=2)
                yes = next(o for o in prompt["options"] if o["role"] == "accept")
                phone.act("answer", id=NEW, prompt=prompt["id"], fp=prompt["fp"], option=yes["id"])
                assert inputs(server) == [["down"], ["enter"]]
        with fixture(real_worker=True, start_status="unknown", start_screen="") as (phone, server):
            # The first frame arrives *after* the no-draft result.
            request = dict(kind=agent, nonce="legacy_01")
            result = phone.act("launch", **request)
            assert result["id"] == NEW and not inputs(server)
            assert server.attempts[0][1]["args"] == [switch]
            legacy = dict(type="launch", nonce=request["nonce"], ref="@focused", kind=agent)
            key = (phone.base / "state/ledger.key").read_bytes()
            with sqlite3.connect(phone.base / "state/ledger.db") as db:
                digest, = db.execute("SELECT digest FROM actions WHERE nonce=?", (request["nonce"],)).fetchone()
            db.close()
            assert digest == hmac.digest(key, json.dumps(legacy, separators=(",", ":")).encode(), "sha256")
            assert phone.act("launch", access="full", **request) == result
            phone.act("launch", "rejected", "mismatch", access="ask", **request)
            if agent == "claude":
                server.trust_moved = trust_screen(agent, "~", home=True, selected=2)
            server.change(NEW, "blocked", trust_screen(agent, "~", home=agent == "claude"))
            expected = ([["down"]] if agent == "claude" else []) + [["enter"]]
            eventually(lambda: inputs(server) == expected)
            assert phone.act("launch", **request) == result
            assert len(server.attempts) == 1 and inputs(server) == expected


def launch_trust():
    with fixture(real_worker=True, start_status="blocked") as (phone, server):
        server.start_screen = trust_screen("claude", str(phone.base), home=True)
        server.trust_moved = trust_screen("claude", str(phone.base), home=True, selected=2)
        request = dict(kind="claude", text="hello", nonce="once_only", access="full")
        pending = phone.act("launch", "pending", **request)
        assert pending["created"] and pending["id"] == NEW
        final = phone.outcome(request["nonce"])
        assert final["id"] == NEW and final == phone.act("launch", **request)
        assert inputs(server) == [["down"], ["enter"], "\x1b[200~hello\x1b[201~", ["enter"]]
        assert [i["text"] for i in server.items[NEW]] == ["hello"]
        phone.finish()
        phone.start()
        assert dict(final, conn=phone.conn) == phone.act("launch", **request)
        assert len(server.effects) == 6

    for agent in ("claude", "codex"):
        with fixture(real_worker=True, start_status="blocked") as (phone, server):
            root = phone.base / "work" / "project"
            (root / ".git").mkdir(parents=True)
            app = root / "app"
            app.mkdir()
            alias = phone.base / "link"
            alias.symlink_to(app)
            server.panes[TID]["foreground_cwd"] = str(alias)
            server.start_screen = trust_screen(agent, "~/work/project/app", root=str(root), width=54)
            if agent == "claude":
                server.trust_moved = trust_screen(agent, "~/work/project/app", root=str(root), width=54, selected=2)
            phone.act("launch", kind=agent, ref=TID, access="full")
            eventually(lambda: ["enter"] in inputs(server))
            assert inputs(server) == ([["down"]] if agent == "claude" else []) + [["enter"]]

    # Leave the same dialog on the screen even after Enter. One durable
    # claim, no second Enter and no attempt to paste into it.
    with fixture(real_worker=True, start_status="blocked", behavior="stay") as (phone, server):
        server.start_screen = trust_screen("agy", "~")
        key = phone.act("launch", "pending", kind="agy", text="not here")["nonce"]
        eventually(lambda: inputs(server) == [["enter"]])
        time.sleep(1.7)
        assert inputs(server) == [["enter"]]
        path = hashlib.sha256(json.dumps(NEW).encode()).hexdigest() + ".prompt"
        record, = (phone.base / ".config/herdr/link-shared").glob("*/" + path)
        assert json.loads(record.read_bytes())["consumed"]
        # A pre-claim inbox can already be queued during the stability wait.
        phone.get("inbox", lambda _: phone.cards.get(NEW, {}).get("state") == "needs_you"
                  and "prompt" not in phone.cards[NEW])
        # Even a second valid trust question is now for the person.
        server.change(NEW, "blocked", trust_screen("agy", str(phone.base)))
        phone.outcome(key, "delivered", "not_sent")
        assert card(phone)["detail"] == str(phone.base)
        assert inputs(server) == [["enter"]]


def launch_scope():
    for reason in ("mismatch", "other-root", "different-subdir", "outer", "symlink", "shortened", "moved",
                   "another-question", "no-longer-new", "other-agent", "other-program"):
        with fixture(real_worker=True, start_status="blocked") as (phone, server):
            root = phone.base / "work"
            app = root / "app"
            app.mkdir(parents=True)
            (root / ".git").mkdir()
            (phone.base / ".git").mkdir()
            other = root / "other"
            other.mkdir()
            link = phone.base / "link"
            link.symlink_to(other)
            server.panes[TID]["cwd"] = str(app)
            current, repo = "~/work/app", "~/work"
            if reason == "mismatch":
                current, repo = str(other), ""
            elif reason == "other-root":
                repo = str(other)
            elif reason == "different-subdir":
                current = str(other)
            elif reason == "outer":
                repo = "~"
            elif reason == "symlink":
                current, repo = str(link), ""
            elif reason == "shortened":
                current = "…/app"
            elif reason == "other-agent":
                server.start_name = "codex-old"
            elif reason == "other-program":
                server.foreground[NEW] = "vim"
            elif reason == "no-longer-new":
                server.start_status = "done"
            server.start_screen = trust_screen("codex", current, root=repo, selected=2 if reason == "moved" else 1)
            if reason == "another-question":
                sample = Path(__file__).parent / "prompt_screens/real/codex-cmd.json"
                server.start_screen = "\n".join(json.loads(sample.read_bytes())["ansi"].splitlines()[-20:])
            key = phone.act("launch", "pending", ref=TID, kind="codex", text="not here")["nonce"]
            phone.outcome(key, "delivered", "not_sent")
            assert not inputs(server), reason
            prompt = card(phone)
            assert prompt["kind"] == "approval"
            if reason != "another-question":
                assert prompt["detail"] == (repo or current)


def launch_changes():
    for reason in ("group", "session", "kind", "pane", "terminal", "cwd", "turn", "composer", "signin", "question",
                   "working", "done", "stopped", "idle"):
        with fixture(real_worker=True, start_status="unknown", start_screen="", start_pending=True) as (phone, server):
            if reason == "composer":
                server.start_screen = "ready"
            if reason == "signin":
                server.start_status, server.start_screen = "blocked", "Sign in to continue"
            if reason == "question":
                server.start_screen = "Use your saved credentials? [y/n]"
            if reason in ("working", "done", "stopped", "idle"):
                server.start_status = reason
            key = phone.act("launch", "pending", kind="claude", text="never")["nonce"]
            # Wait for both the inbox and the launch to have seen the first
            # frame, so even a quiet initial shell has a pinned process group.
            eventually(lambda: sum(t == NEW for t, _ in server.read_at) >= 2)
            p = server.panes[NEW]
            if reason == "group":
                server.groups[NEW] = 999
            elif reason == "session":
                p["agent_session"] = dict(value="second", kind="id", agent="claude")
            elif reason == "kind":
                p["agent"] = "agy"
            elif reason == "pane":
                p["pane_id"] = "w1:replacement"
            elif reason == "terminal":
                p["terminal_id"] = "term_replacement"
            elif reason == "cwd":
                p["foreground_cwd"] = str(phone.base.parent)
            elif reason == "turn":
                p["completion_seq"] = 1
            server.trust_moved = trust_screen("claude", "~", home=True, selected=2)
            server.change(NEW, "blocked", trust_screen("claude", "~", home=True))
            phone.outcome(key, "delivered", "not_sent")
            assert not inputs(server), reason

    # The arrow is not a commit. A different path during repaint, even
    # with the expected focus, must never receive Enter.
    with fixture(real_worker=True, start_status="blocked") as (phone, server):
        server.start_screen = trust_screen("claude", "~", home=True)
        server.trust_moved = trust_screen("claude", "/Users/me/work/app", selected=2)
        key = phone.act("launch", "pending", kind="claude", text="draft")["nonce"]
        phone.outcome(key, "delivered", "not_sent")
        assert inputs(server) == [["down"]]


def launch_timelines():
    for kind in SWITCHES:
        for draft in (False, True):
            with fixture(real_worker=True) as (phone, server):
                replay = Timeline(server, phone.base, server.panes[TID], kind, linger=kind != "codex")
                request = dict(kind=kind, ref=TID, access="full", nonce="recorded")
                expected = ([["down"]] if kind == "claude" else []) + [["enter"]]
                if draft:
                    request["text"] = "first"
                    pending = phone.act("launch", "pending", **request)
                    assert pending["created"] and pending["id"] == NEW
                    result = phone.outcome(pending["nonce"], timeout=5)
                    expected += ["\x1b[200~first\x1b[201~", ["enter"]]
                    assert [item["text"] for item in server.items[NEW]] == ["first"]
                    paste = next(at for method, _, at in server.effects if method == "pane.send_text")
                    looks = [at for at, _, ready in replay.reads if ready and at < paste]
                    assert len(looks) >= 2 and .15 <= paste - looks[0] < 1
                    assert server.panes[NEW]["launch_pending"] == replay.linger
                else:
                    result = phone.act("launch", **request)
                    assert result["id"] == NEW and not inputs(server)
                    eventually(lambda: replay.accepted is not None, 3)
                replay.check_answer()
                assert result == phone.act("launch", **request)
                assert inputs(server) == expected, kind


def launch_pending_cards():
    for kind in SWITCHES:
        with fixture(real_worker=True) as (phone, server):
            replay = Timeline(server, phone.base, server.panes[TID], kind, linger=kind == "claude")
            key = phone.act("launch", "pending", kind=kind, access="ask", ref=TID, text="draft")["nonce"]
            phone.outcome(key, "delivered", "not_sent")
            prompt = card(phone)
            assert not inputs(server) and server.panes[NEW]["agent_status"] == "unknown"
            if kind != "claude":
                # Use the original card through both agy repaints and the
                # real unknown -> blocked sequence change at 3.4 seconds.
                eventually(lambda: server.panes[NEW]["agent_status"] == "blocked", 5)
                assert replay.index == len(replay.frames) - 1
            assert server.panes[NEW]["launch_pending"]
            yes = next(o for o in prompt["options"] if o["role"] == "accept")
            phone.act("answer", id=NEW, prompt=prompt["id"], fp=prompt["fp"], option=yes["id"])
            if replay.linger:
                assert server.panes[NEW]["launch_pending"]
            assert inputs(server) == ([["down"]] if kind == "claude" else []) + [["enter"]]


def launch_races():
    for reason in ("manual", "closed", "late", "cut", "slow-editor"):
        with fixture(real_worker=True) as (phone, server):
            replay = Timeline(server, phone.base, server.panes[TID], "claude")
            replay.manual = reason == "manual"
            if reason == "slow-editor":
                replay.editor_delay = 2
            if reason == "late":
                replay.frames[replay.question]["at"] = 6
                replay.frames[-1]["at"] = 6.2
                replay.frames[replay.question-1]["ansi"] = "Starting the assistant…"
            key = phone.act("launch", "pending", kind="claude", ref=TID, text="once")["nonce"]
            if reason == "late":
                phone.outcome(key, timeout=9)
                assert 6.3 <= replay.accepted - replay.started < 7.4
            elif reason == "slow-editor":
                phone.outcome(key, timeout=5)
                assert replay.ready - replay.accepted >= 2
            elif reason == "cut":
                eventually(lambda: any(i >= replay.question for _, i, _ in replay.reads))
                server.truncated = server.bad_detection = True
                eventually(lambda: "detection" in server.sources)
                server.truncated = server.bad_detection = False
                restored = time.monotonic()
                phone.outcome(key)
                assert replay.accepted - restored >= .295
            else:
                if reason == "closed":
                    eventually(lambda: any(i >= replay.question for _, i, _ in replay.reads))
                    del server.panes[NEW]
                    server.event("pane.closed", NEW)
                phone.outcome(key, "delivered", "not_sent")
                assert inputs(server) == ([["down"]] if reason == "manual" else [])
                continue
            assert inputs(server) == [["down"], ["enter"], "\x1b[200~once\x1b[201~", ["enter"]]


def launch_lock():
    # Both terminal views, including a second worker with its own ledger,
    # must drop manual keys for the entire hand-off to the no-draft watcher.
    with pair(real_worker=True, start_status="unknown", start_pending=True, start_screen="…") as (phone, desk, server):
        phone.act("launch", kind="agy")
        for client in (phone, desk):
            client.send("term.open", id=NEW, cols=48, rows=30)
            client.get("term.ready")
            client.send("term.key", id=NEW, n=1, key="enter")
            assert client.get("term.echo")["dropped"]
        assert not inputs(server)
        server.change(NEW, "unknown", trust_screen("agy", "~"))
        eventually(lambda: inputs(server) == [["enter"]])


def launch_codex_alone():
    """With a server for all terminals Herdr would not learn whose conversation it is."""
    for help_text, alone in (("      --no-daemon\n          Run alone", ["--no-daemon"]), ("  --no-daemons", [])):
        for access, switches in (("full", [SWITCHES["codex"]]), ("ask", [])):
            with fixture(real_worker=True, start_status="unknown", start_screen="") as (phone, server):
                program = phone.base / "codex"
                program.write_text(f"#!/bin/sh\n[ \"$*\" = --help ] && printf '%s\\n' '{help_text}'\n")
                program.chmod(0o700)
                for kind in ("codex", "claude"):
                    server.attempts.clear()
                    server.panes.pop(NEW, None)
                    phone.act("launch", kind=kind, access=access)
                    wanted = [*alone, *switches] if kind == "codex" else [SWITCHES[kind]] if switches else []
                    assert server.attempts[0][1].get("args", []) == wanted, (kind, access, server.attempts[0][1])


def launch_codex_remote():
    from run_engine import sources
    from run_history import listing, record

    sid = "00000000-0000-4000-8000-000000000005"
    model = "gpt-6.3-astra"
    for host_mode in ("remote", "fallback"):
        for resume in (False, True):
            for access in ("ask", "full"):
                with fixture(real_worker=True, start_status="unknown", start_screen="",
                             codex_host=host_mode) as (phone, server):
                    sources(phone)
                    program = phone.base / "codex"
                    program.write_text("#!/bin/sh\n[ \"$*\" = --help ] && printf '%s\\n' '  --no-daemon' '  --remote <URL>'\n")
                    program.chmod(0o700)
                    fields = dict(kind="codex", access=access, model=model, effort="high")
                    expected = []
                    cwd = phone.base
                    if resume:
                        cwd = phone.base / "project worktree"
                        cwd.mkdir()
                        (cwd / ".git").write_text("gitdir: ../other")
                        record(phone.base, "codex", cwd, sid=sid)
                        row, = listing(phone, query="project")
                        fields["resume"] = row["ref"]
                        expected += ["resume", sid]
                    if host_mode == "remote":
                        expected += ["--remote", f"unix://{phone.base}/codex-link/123456abcdef.sock", "--cd", str(cwd)]
                    else:
                        expected.append("--no-daemon")
                    if access == "full" and (host_mode == "fallback" or not resume):
                        expected.append(SWITCHES["codex"])
                    expected += ["-m", model, "-c", 'model_reasoning_effort="high"']

                    assert phone.act("launch", **fields)["id"] == NEW
                    (_, attempt), = server.attempts
                    assert attempt["args"] == expected, (host_mode, resume, access, attempt["args"])
                    calls = [json.loads(row) for row in (phone.base / "host-starts").read_text().splitlines()]
                    assert calls == [[str(cwd), attempt["pane_id"], str(server.server_address), access == "full"]], (
                        host_mode, resume, access, calls, attempt["pane_id"])


def launch_engine():
    from run_engine import sources
    for kind, model, expected in (
            ("claude", "opus", ["--model", "opus", "--effort", "high"]),
            ("codex", "gpt-6.3-astra", ["-m", "gpt-6.3-astra", "-c", 'model_reasoning_effort="high"']),
            ("agy", "gemini-4-neon", ["--model", "gemini-4-neon", "--effort", "high"])):
        with fixture(real_worker=True) as (phone, server):
            sources(phone)
            for fields in (dict(model="nothing"), dict(model="--flag"), dict(model="a;echo"),
                           dict(effort="huge"), dict(model=model, effort="wrong")):
                phone.act("launch", "rejected", "engine", kind=kind, **fields)
            assert not server.effects
            request = dict(kind=kind, access="ask", model=model, effort="high", nonce="engine_launch")
            result = phone.act("launch", **request)
            assert result == phone.act("launch", **request)
            phone.act("launch", "rejected", "mismatch", **dict(request, effort="low"))
            assert len(server.attempts) == 1 and server.attempts[0][1]["args"] == expected


def settings(phone, data):
    folder = phone.base / ".config/herdr/desk-state"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(data if isinstance(data, str) else json.dumps(data))
    return folder


def launch_defaults():
    from run_engine import sources
    for kind, model, expected in (
            ("claude", "opus", ["--model", "opus", "--effort", "high"]),
            ("codex", "gpt-6.3-astra", ["-m", "gpt-6.3-astra", "-c", 'model_reasoning_effort="high"']),
            ("agy", "gemini-4-neon", ["--model", "gemini-4-neon", "--effort", "high"])):
        with fixture(real_worker=True) as (phone, server):
            sources(phone)
            saved = {kind + ".access": "ask", kind + ".model": model, kind + ".effort": "high"}
            settings(phone, saved)
            req = dict(kind=kind, nonce="use_defaults")
            result = phone.act("launch", **req)
            assert server.attempts[0][1]["args"] == expected
            settings(phone, {kind + ".effort": "low"})
            assert phone.act("launch", **req) == result and len(server.attempts) == 1


def launch_precedence():
    saved = {"claude.access": "ask", "claude.model": "opus", "claude.effort": "max"}
    for data, fields, expected in (
            (saved, dict(model="sonnet", access="full"), [SWITCHES["claude"], "--model", "sonnet"]),
            (saved, dict(effort="medium"), ["--model", "opus", "--effort", "medium"]),
            (dict(saved, **{"claude.model": "haiku"}), dict(effort="max"), ["--model", "haiku", "--effort", "xhigh"]),
            (dict(saved, **{"claude.model": "sonnet"}), dict(effort="max"), ["--model", "sonnet", "--effort", "high"]),
            ({"claude.access": "full", "claude.effort": "low"}, dict(access="ask"), ["--effort", "low"]),
            ({"claude.model": "missing", "claude.effort": "low"}, {}, ["--effort", "low"]),
            ({"claude.model": "haiku", "claude.effort": "max"}, {}, ["--model", "haiku"]),
            ({"claude.model": [], "claude.effort": {}, "claude.access": "bad"}, {}, []),
            ("{", {}, []), ([], {}, [])):
        with fixture(real_worker=True) as (phone, server):
            folder = settings(phone, data)
            (folder / "access.json").write_text('{"access":"ask"}')
            reply = phone.act("launch", kind="claude", **fields)
            assert server.attempts[0][1].get("args", []) == expected
            if fields.get("effort") == "max":
                assert reply["engine"]["model"] == data["claude.model"] and reply["engine"]["effort"] == expected[-1]
                phone.send("outcome", nonces=[reply["nonce"]])
                assert phone.outcome(reply["nonce"]) == reply
    with fixture(real_worker=True) as (phone, server):
        # A stale choice cannot require a missing model catalogue to start.
        settings(phone, {"codex.model": "missing", "codex.effort": "bad"})
        phone.act("launch", kind="codex")
        assert server.attempts[0][1]["args"] == [SWITCHES["codex"]]


def desktop_engine():
    from run_engine import sources
    with fixture(real_worker=True) as (phone, server):
        sources(phone)
        settings(phone, {"agy.access": "full", "agy.model": "gemini-4-neon", "agy.effort": "low"})
        def launch(**fields):
            data = dict(kind="agy", access="ask", options=dict(cwd=str(phone.base), focus=True), **fields)
            proc = subprocess.run([sys.executable, "-I", "-B", BRIDGE / "desk_launch.py"],
                                  env=dict(HOME=str(phone.base), PATH=os.defpath,
                                           HERDR_SOCKET_PATH=server.server_address),
                                  input=json.dumps(data).encode(), capture_output=True, timeout=5, check=True)
            return json.loads(proc.stdout)
        assert launch(model="gemini-pro-orchestrator", effort="high") == {"error": "engine"}
        assert not server.effects
        assert launch(model="gemini-pro-orchestrator")["pane_id"]
        assert server.attempts[0][1]["args"] == ["--model", "gemini-pro-orchestrator"]
        server.panes.pop(NEW)
        assert launch(model="gemini-4-neon", effort="high")["pane_id"]
        assert server.attempts[1][1]["args"] == ["--model", "gemini-4-neon", "--effort", "high"]
        server.panes.pop(NEW)
        assert launch()["pane_id"] and "args" not in server.attempts[2][1]


cases = [launch_defaults, launch_precedence, launch_engine, desktop_engine, launch_codex_alone, launch_codex_remote, launch_access,
         launch_trust, launch_scope, launch_changes, launch_timelines, launch_pending_cards,
         launch_races, launch_lock]
