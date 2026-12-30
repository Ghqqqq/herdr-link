"""One confirmed relay upgrade. The old pty never receives a shell command."""
import asyncio
from contextlib import closing, contextmanager
import ctypes
import errno
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import termios
import time

import arbiter
import claude_link
import crews
import feed
import herdr
import history
import prompts
from ledger import elapsed
from readers import background_calls, roots
from sessions import foreground_agent, process_start
from wire import Reject, require, terminal_id

SHELL_WAIT = 10
EXIT_WAIT = 15
START_WAIT = 20
SERVERS = 20
SHELL_PROMPT = re.compile(r"[^$#%❯➜\x00-\x1f]*[$#%❯➜] ?")


def process_gone(pid):
    # A missing member of the foreground group may only have been suspended.
    # ESRCH from libproc proves the process ended, even if the pane disappeared.
    buf = ctypes.create_string_buffer(4096)
    lib = ctypes.CDLL(None, use_errno=True)
    if lib.proc_pidpath(pid, buf, len(buf)) > 0:
        return False
    require(ctypes.get_errno() == errno.ESRCH, "unavailable")
    return True


def keeps_awake(name):
    # Claude leaves one running for some minutes after a turn. It ends by itself.
    return (name or "").split("/")[-1] == "caffeinate"


def process_identity(p, target):
    info = herdr.process(p)
    members = [m for m in info.get("foreground_processes") or () if not keeps_awake(m.get("name"))]
    require(len(members) == 1 and members[0].get("pid") == target.pid
            and target.group == target.pid == info.get("foreground_process_group_id")
            and p.get("foreground_process_group_id") in (None, target.group)
            and tuple(members[0].get("argv") or ()) == target.argv, "changed")
    return info


def original_process(p, target):
    info = process_identity(p, target)
    require(target.started_at and process_start(target.pid) == target.started_at, "changed")
    tty = terminal_device(target.pid, info.get("tty"))
    # A one-process foreground group does not exclude redirects or a pipe.
    result = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p", str(target.pid), "-d", "0,1,2", "-Ffn"],
                            capture_output=True, timeout=1, check=True)
    require(result.stdout.decode().splitlines() == [f"p{target.pid}", "f0", "n" + tty, "f1", "n" + tty,
                                                    "f2", "n" + tty], "unavailable")
    # A background shell or worker can have its own process group and no
    # transcript receipt yet. An unclassified child keeps the window open.
    childless(target.pid, target.started_at)
    return info.get("shell_pid")


def terminal_device(pid, tty):
    if not tty:
        # Herdr 0.9.5 leaves tty null even on Darwin.
        dev = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "tty="],
                                      timeout=.4, text=True, stderr=subprocess.DEVNULL).strip()
        tty = "/dev/" + ("tty" + dev if re.fullmatch(r"s[0-9]+", dev) else dev)
    require(re.fullmatch(r"/dev/ttys?[0-9A-Za-z]+", tty), "unavailable")
    return tty


def childless(pid, started_at=None):
    children = subprocess.run(["/usr/bin/pgrep", "-l", "-P", str(pid)], timeout=.4, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    require(children.returncode in (0, 1), "unavailable")
    for line in children.stdout.splitlines():
        child, _, name = line.partition(" ")
        if keeps_awake(name):
            continue
        # MCP servers and the like start together with Claude, before anybody could ask for work.
        since = started_at and process_start(int(child))
        require(since and since - started_at <= SERVERS, "at_work")


def other_windows(row, panes, except_id=None):
    for tid, pane in panes.items():
        if tid != except_id and pane["kind"] == "claude":
            require(herdr.session_ref(pane), "unavailable")
            require(not row.matches(pane, include_aliases=True), "open")


def registry(row, pid=None):
    # Claude updates its own per-process sessionId on /clear and /resume.
    # Another terminal outside this Herdr server is visible here as well.
    folder = row.paths[0].parents[2] / "sessions"
    require(folder.resolve(strict=True) == folder, "unavailable")
    own = False
    ids = {row.sid, *row.ids, *(a for a in row.aliases if isinstance(a, str))}
    for path in folder.iterdir():
        if not re.fullmatch(r"[1-9][0-9]{0,9}\.json", path.name):
            continue
        number = int(path.stem)
        if number != pid and process_gone(number):
            continue
        with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            info = os.fstat(f.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size <= 65536, "unavailable")
            entry = json.loads(f.read(65537))
        require(entry.get("pid") == number and isinstance(entry.get("sessionId"), str), "unavailable")
        if number == pid:
            require(entry["sessionId"] == row.sid and entry.get("cwd") == row.cwd, "changed")
            own = True
        else:
            require(entry["sessionId"] not in ids, "open")
    require(pid is None or own, "changed")


def rest(p, row):
    dirs = roots()
    with closing(feed.open_feed("claude", p["agent_session"], row.cwd, dirs)) as handle:
        batch = handle.snapshot(40)
        require(batch.turn == "idle" and not background_calls(handle, batch), "at_work")
    with closing(crews.open_reader("claude", row.sid, dirs)) as crew:
        crew.poll()
        counts = crew.counts()
        require(not counts.get("running") and not counts.get("waiting"), "at_work")


def idle_editor(view):
    require(not view.scrolled and prompts.clear("claude", view), "prompt_pending")
    require(prompts.draft("claude", view) == "", "draft")
    # The shared composer treats whitespace-only input as empty for pasting.
    # For exit, require one normal prompt row and an empty cursor or a ghost.
    lines = view.text.split("\n")
    marker = next((i for i in reversed(range(len(lines))) if lines[i].startswith("❯")), -1)
    require(0 < marker < len(lines)-1 and lines[marker-1].startswith("─")
            and re.fullmatch("─+", lines[marker+1].rstrip()) and lines[marker].startswith("❯\xa0"), "draft")
    body = lines[marker][2:]
    raw = view.ansi.replace("\r\n", "\n").split("\n")[marker]
    require(body and (not body[0].isspace() or body == " " and prompts._ink(raw)[2][1]), "draft")
    busy = r"\b[1-9]\d* (?:background )?(?:shell|task|agent|teammate|monitor|workflow)s?\b|esc to interrupt"
    # "← 2 agents" leads to the other sessions of this person, none of this one.
    footer = re.sub(r"← \d+ agents?\b", "", "\n".join(lines[marker:]))
    require(not re.search(busy, footer, re.I), "at_work")


def check_card(op, target):
    box = op.inbox
    session = box.sessions.panes.get(op.tid)
    pin = box.reopen_cards.get(op.tid)
    require(box.online and session and session.target == target and session.hint == "reopen"
            and session.unavailable == "reopen" and not session.had_backend and session.backend is None,
            "changed")
    require(pin and pin[0] == op.data["turnAt"] and pin[1][0] == target
            and box.states.get(op.tid, ())[:2] in (("done", pin[0]), ("idle", pin[0])), "changed")
    require(not session.pending and not session.locked and not session.screen_menu()
            and not any(op.tid in m for m in (box.prompts, box.menus, box.pages, box.dialogs)), "prompt_pending")
    p = session.pane
    summary = op.worker.feeds.summary(p)
    require(not summary.get("background") and not crews.activity(op.worker.crews.counts(p)
                                                                 or dict(running=0, waiting=0)), "at_work")
    return pin[1][1:]


def current(op, target, *, quick=False):
    sequence = check_card(op, target)
    panes = herdr._panes(herdr.api("session.snapshot")["snapshot"]) if quick else herdr.snapshot()
    p = panes.get(op.tid)
    require(p and p["kind"] == "claude" and p["pane_id"] == target.pane_id
            and p["agent_name"] == target.agent_name and not p["unsupported"], "changed")
    require(herdr.recipient(p) == op.data["key"], "changed")
    require(not p["launch_pending"] and p["agent_status"] in ("done", "idle"), "at_work")
    require((p["sequence"], p["completion_seq"]) == sequence and p["sequence"] is not None, "changed")
    return p, panes


def foreground_shell(p, pane_id, workspace, cwd, pid):
    require(p["pane_id"] == pane_id and p["workspace_id"] == workspace
            and (cwd is None or (p.get("foreground_cwd") or p.get("cwd")) == cwd) and p["kind"] == "shell"
            and not p["unsupported"] and not p["launch_pending"] and not p.get("agent_name"), "changed")
    info = herdr.process(p)
    members = info.get("foreground_processes") or []
    require(herdr.shell_foreground(info) and pid in (None, info["shell_pid"])
            and len(members) == 1 and members[0].get("pid") == info["shell_pid"]
            and (members[0].get("name") or "").split("/")[-1].lstrip("-") in (
                "sh", "bash", "dash", "zsh", "fish", "ksh", "mksh", "csh", "tcsh", "nu",
                "elvish", "xonsh", "pwsh", "powershell"), "busy")
    return info


def editing(pid, tty):
    # Interactive zsh and readline draw their own input with kernel echo off.
    # A silent canonical read, as for a password, is not a shell editor.
    modes = herdr.tty_modes(terminal_device(pid, tty))
    require(modes & termios.ECHO or not modes & termios.ICANON, "busy")


def shell_line(p):
    view = herdr.screen(p)
    require(not view.scrolled, "bottom")
    return view.text.rstrip("\n").rsplit("\n", 1)[-1]


def close_shell(tid, pane_id, workspace, cwd, pid, prompt, *, original):
    @contextmanager
    def guard():
        p = herdr.resolve(tid)
        info = foreground_shell(p, pane_id, workspace, cwd if original else None, pid)
        childless(info["shell_pid"])
        read_at = elapsed()
        if original:
            require(pid and prompt, "changed")
            editing(pid, info.get("tty"))
            require(shell_line(p) == prompt, "draft")
        else:
            # An unfocused tab which never reached its first prompt may still be blank.
            line = shell_line(p)
            unused = line == prompt if prompt is not None else not line or SHELL_PROMPT.fullmatch(line)
            require(not p.get("focused") and unused, "draft")
        latest = herdr.process(p)
        require(herdr.shell_foreground(latest) and latest["shell_pid"] == info["shell_pid"]
                and elapsed() - read_at < 250, "changed")
        yield

    try:
        herdr.api("pane.close", pane_id=pane_id, guard=guard)
    except Exception:
        pass  # Optional cleanup never decides the outcome of the conversation.


async def reopen(op, activity):
    worker, tid = op.worker, op.tid
    await activity.enter_async_context(arbiter.stop_claim(worker, ("reopen", tid), "shell"))
    await activity.enter_async_context(arbiter.active(worker, tid))
    await activity.enter_async_context(arbiter.hold(worker, tid))
    op.connected()
    session = op.inbox.sessions.panes.get(tid)
    require(session and session.fallback() == "reopen" and session.target, "changed")
    target = session.target
    p, _ = await worker.io(current, op, target)
    row, version = await worker.slow(history.for_reopen, p)
    await activity.enter_async_context(arbiter.stop_claim(worker, ("resume", "claude"), row.sid))
    flags = await worker.io(claude_link.reopen_args, target.argv, row.sid, row.cwd)
    provider = op.inbox.sessions.providers.get("claude")
    require(provider and provider.server, "unavailable")
    plugin = await worker.io(claude_link.switches)
    require(plugin, "unavailable")
    args = ["--resume", row.sid, *flags, *plugin]
    cwd = row.launch_folder()
    folder_stat = os.stat(cwd)
    workspace = p.get("workspace_id")
    require(workspace and cwd == target.cwd and (target.session_id is None or target.session_id == row.sid), "changed")

    old_shell = None

    @contextmanager
    def exit_guard():
        nonlocal old_shell
        rest(p, row)
        claude_link.reopen_args(target.argv, row.sid, row.cwd)
        registry(row, target.pid)
        with arbiter.record(tid) as record:
            latest, panes = current(op, target)
            other_windows(row, panes, tid)
            require(row.matches(latest) and latest["workspace_id"] == workspace
                    and (latest.get("foreground_cwd") or latest.get("cwd")) == row.launch_folder()
                    and os.path.samestat(folder_stat, os.stat(cwd)) and history.stamp(row.paths[0]) == version, "changed")
            shell = original_process(latest, target)
            require(old_shell in (None, shell), "changed")
            old_shell = shell
            read_at = elapsed()
            parsed, pending, _, view = herdr.inspect_dialog(latest, record=record, command=True)
            require(not parsed and not pending, "prompt_pending")
            idle_editor(view)
            final, _ = current(op, target, quick=True)
            process_identity(final, target)
            require(herdr.same_viewport(latest, final) and herdr.identity(final) == herdr.identity(latest)
                    and history.stamp(row.paths[0]) == version and elapsed() - read_at < 250, "changed")
            yield

    # Named explicitly, even its usual folder makes Claude look for its settings
    # elsewhere and greet the person as a new one.
    home = row.paths[0].parents[2]
    params = {} if home == Path.home() / ".claude" else dict(env={"CLAUDE_CONFIG_DIR": str(home)})
    op.full_access = "--dangerously-skip-permissions" in flags
    async with arbiter.creation_gate(worker, creating=True):
        reply = await op.write("tab.create", workspace_id=workspace, label=p.get("user_title") or "Claude Code",
                               cwd=cwd, **params,
                               focus=False, guard=exit_guard, commits=False)
        root = reply["root_pane"]
        new, pane_id = terminal_id(root["terminal_id"]), root["pane_id"]
        require(new not in op.previous and pane_id not in op.previous, "changed")
        try:
            await activity.enter_async_context(arbiter.active(worker, new))
            await activity.enter_async_context(arbiter.hold(worker, new, newborn=True))
        except BaseException:
            await worker.io(close_shell, new, pane_id, workspace, cwd, None, None, original=False)
            raise

    shell_pid = prompt = banner = None

    def inspect_shell():
        nonlocal shell_pid, prompt, banner
        dest = herdr.resolve(new)
        require(not dest.get("focused"), "changed")
        info = foreground_shell(dest, pane_id, workspace, cwd, shell_pid)
        shell_pid = info["shell_pid"]
        line = shell_line(dest)
        if banner in (None, "") and not re.search(r"[$#%❯➜]", line):
            banner = line  # A login can stall before drawing the first prompt.
        require(SHELL_PROMPT.fullmatch(line) and prompt in (None, line), "draft")
        prompt = line
        editing(shell_pid, info.get("tty"))

    try:
        until = time.monotonic() + SHELL_WAIT
        while True:
            op.connected()
            try:
                await worker.io(inspect_shell)
                break
            except Reject:
                require(time.monotonic() < until, "busy")
                await asyncio.sleep(.1)

        @contextmanager
        def commit():
            inspect_shell()
            with exit_guard():
                yield

        try:
            await op.write("pane.send_input", pane_id=p["pane_id"], text="/exit", keys=["enter"], guard=commit)
        except Exception:
            if not op.issued:
                raise
        until = time.monotonic() + EXIT_WAIT
        while not await worker.io(process_gone, target.pid):
            require(time.monotonic() < until, "reopen_unconfirmed")
            await asyncio.sleep(.1)
    except BaseException:
        await worker.io(close_shell, new, pane_id, workspace, cwd, shell_pid, prompt or banner, original=False)
        raise

    op.reopen_ended = True
    until = time.monotonic() + START_WAIT
    while True:
        panes = await worker.io(herdr.snapshot)
        other_windows(row, panes, tid)
        if not row.opened({tid: panes[tid]} if tid in panes else {}):
            break
        require(time.monotonic() < until, "reopen_failed")
        await asyncio.sleep(.1)
    if await worker.io(history.stamp, row.paths[0]) != version:
        saved, version = await worker.slow(history.for_reopen, p)
        require(saved.sid == row.sid and saved.paths == row.paths and saved.cwd == cwd, "gone")

    @contextmanager
    def start_guard():
        require(history.stamp(row.paths[0]) == version, "gone")
        require(os.path.samestat(folder_stat, os.stat(row.launch_folder())), "folder_gone")
        claude_link.reopen_args(target.argv, row.sid, cwd)
        registry(row)
        other_windows(row, herdr.snapshot())
        inspect_shell()
        yield

    op.target, op.pid, op.resume = new, pane_id, row
    op.deadline, op.until = time.monotonic() + START_WAIT, elapsed() + START_WAIT * 1000
    op.session, op.saw_agent, op.reopen_starting = None, False, False
    try:
        await op.start_in_shell(args, time.monotonic() + SHELL_WAIT, guard=start_guard)
    except (OSError, herdr.ApiError) as exc:
        if isinstance(exc, herdr.ApiError) and str(exc) in (
                "invalid_agent_name", "unsupported_agent_kind", "invalid_agent_argument", "invalid_agent_timeout",
                "agent_pane_not_found", "agent_start_input_failed", "agent_name_taken"):
            raise Reject("reopen_failed") from exc
        if not op.reopen_starting:
            raise
        # The reply may have been lost after submission. Observe the named launch.
    if op.scope:
        try:
            await op.wait_for_start()
        except Exception:
            op.inbox.request_screen(new)

    while True:
        panes = await worker.io(herdr.snapshot)
        dest = panes.get(new)
        require(dest and dest["pane_id"] == pane_id and dest["workspace_id"] == workspace, "reopen_failed")
        info = await worker.io(herdr.process, dest)
        require(info.get("shell_pid") == shell_pid, "changed")
        at_shell = herdr.shell_foreground(info)
        if dest["kind"] == "claude" and dest["agent_name"] == op.start_name and not at_shell:
            op.saw_agent = True
            try:
                group, proc = foreground_agent(dest, info)
            except Reject:
                pass  # Herdr can name the launch before the CLI takes the foreground.
            else:
                peers = [peer for peer in provider.peers if peer.view and peer.pid == proc["pid"]
                         and peer.group == group and peer.session == row.sid and peer.view["cwd"] == cwd]
                # Herdr still calls it a launch for a moment. Until then nothing may be sent.
                if len(peers) == 1 and row.matches(dest) and (not dest["launch_pending"] or time.monotonic() >= op.deadline):
                    break
        expired = time.monotonic() >= op.deadline
        if dest["kind"] == "shell" and not dest["agent_name"] and at_shell and (op.saw_agent or expired):
            raise Reject("reopen_failed")
        require(not expired, "reopen_unconfirmed")
        await asyncio.sleep(.1)
    await worker.io(close_shell, tid, p["pane_id"], workspace, cwd, old_shell, prompt, original=True)
    return "reopened." + herdr.recipient(dest)
