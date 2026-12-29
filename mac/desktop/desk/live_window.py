"""Open and identify a Fugato Live companion pane. No drawing or session I/O."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import sys
import time

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
import look
import runtime
from conversations import generation as server_generation

SOURCE = "local.desk.live"
BOOT = 4
RENEW = 60
PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?", re.I)


def placement(width, height):
    """Herdr's ratio is the original pane's share of the available cells."""
    if height < 24:
        return None
    columns = min(90, round(width * .42), width - 80)
    if columns >= 44:
        return "right", (width - columns) / width
    return "down", .55


@contextmanager
def locked():
    with Path(__file__).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _file():
    return Path(os.getenv("HERDR_DESK_STATE") or Path(runtime.SOCK).parent/"desk-state")/"live.json"


def records():
    try:
        data = json.loads(_file().read_bytes())
        if isinstance(data, dict):
            return {k: r for k, r in data.items() if isinstance(r, dict) and isinstance(r.get("started"), (float, int))
                    and isinstance(r.get("attempt"), int) and
                    all(isinstance(r.get(f), str) for f in ("owner", "terminal", "child", "own", "tab", "workspace", "session"))}
    except (OSError, ValueError):
        pass
    return {}


def _save(book):
    look.write(_file(), json.dumps(book, separators=(",", ":")))


def generation():
    return server_generation(runtime.SOCK)


def _session(p):
    if p.get("desk_pending") or not runtime.named(p):
        return ""
    identity = runtime.norm(p.get("agent")), p["agent_session"]["value"]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _same_tab(p, other):
    return all(p.get(k) and p[k] == other.get(k) for k in ("workspace_id", "tab_id"))


def _snapshot():
    return runtime.verified(runtime.resolve(runtime.api("session.snapshot")["snapshot"]))


def _tokens(p, owner, terminal):
    return dict(hd_live="1", hd_live_for=owner, hd_live_tid=terminal, hd_live_own=p["terminal_id"])


def _agent(s, pid):
    return any(a.get("pane_id") == pid for a in s.get("agents") or () if isinstance(a, dict))


class Uncertain(Exception):
    """An incomplete reply says nothing about whether a page exists."""


def proof(p, book):
    """Only on open, close and a child's own check. Find older installed
    pages by argv even when the server has lost all their metadata."""
    pid, own = p.get("pane_id"), p.get("terminal_id")
    if not pid or not own or p.get("agent") or p.get("launch_pending") or runtime.home(p):
        return
    try:
        info = runtime.api("pane.process_info", pane_id=pid)["process_info"]
        leader = info["shell_pid"]
        proc, = info["foreground_processes"]
        if (info.get("pane_id", pid) != pid or info.get("terminal_id", own) != own
                or type(leader) is not int or leader <= 0 or not info["foreground_process_group_id"] or not proc["name"]):
            raise Uncertain()
        if not PYTHON.fullmatch(proc["name"]):
            return
        argv = proc["argv"]
        if not PYTHON.fullmatch(Path(argv[0]).name) or argv[1:5] != ["-I", "-B", str(ROOT/"live.py"), "--pane"]:
            return
        if leader != info["foreground_process_group_id"] or leader != proc["pid"]:
            raise Uncertain()
        owner = argv[5]
        tokens = p.get("tokens") or {}
        if len(argv) == 6:
            return owner, tokens.get("hd_live_tid"), None, leader
        if len(argv) != 10 or argv[6::2] != ["--terminal", "--ticket"]:
            raise Uncertain()
        terminal, ticket = argv[7], argv[9]
        r = book.get(ticket)
        if (not r or r.get("closed") or r.get("leader", leader) != leader
                or (r["owner"], r["terminal"], r["own"], r["tab"], r["workspace"]) !=
                (owner, terminal, own, p.get("tab_id"), p.get("workspace_id"))
                or tokens.get("hd_live") == "1" and not _tokens(p, owner, terminal).items() <= tokens.items()):
            return owner, terminal, None, leader
        return owner, terminal, ticket, leader
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise Uncertain() from None


def find(s, target, book):
    """Only an ordinary shell in the target tab could be an unmarked page."""
    owner = target["pane_id"]
    inside = not target.get("agent")
    known = {r["own"] for r in book.values() if r["owner"] == owner and not r.get("closed")}
    panes = [target] if inside else [p for p in s["panes"] if _same_tab(p, target)]
    panes.sort(key=lambda p: p.get("terminal_id") not in known and (p.get("tokens") or {}).get("hd_live_for") != owner)
    unknown, probes = False, 0
    for p in panes:
        if p.get("agent") or p.get("launch_pending") or runtime.home(p) or _agent(s, p["pane_id"]):
            continue
        probes += 1
        if probes > 8:
            raise Uncertain()
        try:
            found = proof(p, book)
        except Uncertain:
            unknown = True
            continue
        if found and (inside or found[0] == owner and (not found[1] or found[1] == target["terminal_id"])):
            return p, found
    if unknown:
        raise Uncertain()


def scan(s, book):
    """Lists use only the fresh mark. Recovery is rechecked on the action."""
    pages, companions, cleanup = set(), {}, []
    server = generation() if book else None
    for p in s["panes"]:
        if not runtime.live(p):
            continue
        pid = p["pane_id"]
        pages.add(pid)
        tokens = p["tokens"]
        owner, terminal = tokens.get("hd_live_for"), tokens.get("hd_live_tid")
        target = owner and runtime.current(s, owner)
        if (not target or target.get("terminal_id") != terminal or not _same_tab(p, target)
                or owner in companions.values()):
            if any(r["own"] == p["terminal_id"] and not r.get("closed") for r in book.values()):
                cleanup.append(pid)
        else:
            companions[pid] = owner

    s["companions"], s["live_cleanup"] = companions, cleanup
    restore, automatic, closed = {}, [], []
    sessions = {}
    if book:
        for p in s["panes"]:
            if identity := _session(p):
                sessions.setdefault(identity, []).append(p["pane_id"])
    for ticket, r in book.items():
        target = runtime.current(s, r["owner"])
        if target and target.get("terminal_id") == r["terminal"] and target.get("desk_pending"):
            continue
        retry = (r.get("restore") and not r.get("confirmed") and r["attempt"] < 2
                 and time.time() >= r["started"]+BOOT)
        if not r["session"] or not (r.get("closed") or r.get("confirmed") or retry):
            continue
        matches = sessions.get(r["session"], ())
        if r["owner"] in matches and target.get("terminal_id") == r["terminal"]:
            owner = r["owner"]
        elif len(matches) == 1 and server and r.get("server") != server:
            owner = matches[0]
        else:
            continue
        if r.get("closed"):
            closed.append(owner)
        elif (retry or server and r.get("server") and r["server"] != server) and owner not in companions.values():
            restore[owner] = ticket
            if r.get("auto"):
                automatic.append(owner)
    s["live_restore"], s["live_auto"], s["live_closed"] = restore, automatic, closed
    return pages


def mark(pid, owner, terminal, ticket=None, *, snapshot=None):
    """The exec'd child acknowledges its split and renews on ordinary reads."""
    with locked():
        s, book = snapshot or _snapshot(), records()
        pane, target = runtime.current(s, pid), runtime.current(s, owner)
        # A restored terminal may have another pane id. The same ticket,
        # foreground group and child PID must still agree below.
        if ticket in book and (not pane or pane.get("terminal_id") != book[ticket]["own"]):
            pane = next((p for p in s["panes"] if p.get("terminal_id") == book[ticket]["own"]), None)
            if pane:
                pid = pane["pane_id"]
        if (not pane or not target or _agent(s, pid) or target.get("terminal_id") != terminal or not _same_tab(pane, target)
                or proof(pane, book) != (owner, terminal, ticket, os.getpid())):
            return False
        if ticket:
            r = book[ticket]
            server = generation()
            identity = _session(target)
            if server and server != r.get("server") and (not identity or identity != r["session"]):
                return False
            reading = identity if target.get("desk_pending") else identity or r["session"]
            updated = dict(r, confirmed=True, server=server, child=pid, leader=os.getpid(), session=reading)
            if updated != r:
                book[ticket] = updated
                _save(book)
        runtime.api("pane.report_metadata", pane_id=pid, source=SOURCE, ttl_ms=75000,
                    tokens=dict(_tokens(pane, owner, terminal), hd_live_at=str(int(time.time()))))
        return True


def dismissed(ticket):
    """Q and Esc belong to the conversation in the pane now."""
    with locked():
        book = records()
        if r := book.get(ticket):
            try:
                target = runtime.current(_snapshot(), r["owner"])
            except (OSError, runtime.DeskError, ValueError, KeyError):
                target = None
            r["session"] = _session(target) if target and target.get("terminal_id") == r["terminal"] else ""
            r["closed"] = True
            _save(book)


@contextmanager
def changes():
    """The book is replaced atomically. Watch its directory so even an
    idle page hears the key without polling Herdr or the file."""
    folder = _file().parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(select.kqueue()) as events:
        fd = os.open(folder, os.O_RDONLY)
        try:
            event = select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                  fflags=select.KQ_NOTE_WRITE)
            events.control([event], 0)
            yield events
        finally:
            os.close(fd)


def requested(ticket):
    """Only the child can acknowledge the key. A late request has expired."""
    if not records().get(ticket, {}).get("stop"):
        return False
    with locked():
        book = records()
        r = book.get(ticket)
        if not r or r.get("leader") != os.getpid() or not 0 < r.pop("stop", 0)-time.monotonic() <= 2:
            return False
        r["session"] = r.pop("stop_session")
        r["closed"] = True
        _save(book)
        return True


def _wait(ticket, until):
    with changes() as events:
        while not records().get(ticket, {}).get("closed"):
            left = until-time.monotonic()
            if left <= 0 or not events.control(None, 1, min(2, left)):
                if not records().get(ticket, {}).get("closed"):
                    _notify("这一页暂时没响应，请在页内按 Q 关闭。")
                return


def _close(p, found, book, cleaning):
    owner, terminal, ticket, _ = found
    if not ticket:
        return _notify("请在这一页按 Q 关闭。")
    s = _snapshot()
    pid = p["pane_id"]
    now = runtime.current(s, pid)
    if (not now or not _same_tab(p, now) or now.get("terminal_id") != p["terminal_id"]
            or _agent(s, pid) or proof(now, book) != found):
        return
    s = _snapshot()
    now, target = runtime.current(s, pid), runtime.current(s, owner)
    if (not now or not _same_tab(p, now) or now.get("terminal_id") != p["terminal_id"]
            or now.get("agent") or now.get("launch_pending") or _agent(s, pid)):
        return
    if cleaning:
        scan(s, book)
        if pid not in s["live_cleanup"]:
            return
    elif not target or target.get("terminal_id") != terminal or not _same_tab(now, target):
        return
    r = book[ticket]
    r["stop_session"] = "" if cleaning else _session(target)
    r["stop"] = time.monotonic()+2
    _save(book)
    return ticket, r["stop"]


def _notify(reason):
    runtime.api("notification.show", title="Fugato Live", body=reason)


def beside(pane, terminal, kind, conversation):
    """Auto-open is right only, and must recheck the front tab at execution."""
    return change("auto", pane, (terminal, kind, conversation))


def change(action, pane=None, expected=None):
    try:
        result = _change(action, pane, expected)
    except Uncertain:
        if action in ("auto", "restore", "clean"):
            return "unknown"
        return _notify("暂时看不到窗格里的进程，请稍后再试。")
    if isinstance(result, tuple):
        return _wait(*result)
    return result


def _change(action, pane, expected):
    with locked():
        s, book = _snapshot(), records()
        pages = scan(s, book)
        if action == "clean" and pane not in s["live_cleanup"]:
            return
        owner = pane if action != "toggle" else s.get("focused_pane_id")
        auto = action == "auto"
        target = owner and runtime.current(s, owner)
        if not target or runtime.home(target) or not target.get("terminal_id"):
            return "gone" if auto else None
        terminal = target["terminal_id"]
        kind = runtime.norm(target.get("agent"))
        if action == "restore":
            if not expected or s["live_restore"].get(owner) != expected:
                return
            auto = book[expected].get("auto", False)
        if auto:
            if owner in s["live_closed"]:
                return "closed"
            session = target.get("agent_session")
            conversation = session.get("value") if isinstance(session, dict) else None
            if (owner in pages or kind not in ("agy", "codex") or target.get("agent_status") == "stopped"
                    or target.get("desk_pending")
                    or action == "auto" and (terminal, kind, conversation) != expected or not target.get("tab_id")
                    or target["tab_id"] != (runtime.current(s) or {}).get("tab_id")
                    or look.load().get("fugato") == "off"):
                return "gone"
        if action in ("toggle", "close"):
            # A second key can arrive before exec. Cancel the ticket so the
            # child exits on its own, without touching a possible shell.
            for r in book.values():
                if (not r.get("confirmed") and not r.get("closed") and r.get("server") == generation()
                        and (owner, terminal) in ((r["owner"], r["terminal"]), (r["child"], r["own"]))
                        and time.time() < r["started"]+BOOT):
                    parent = runtime.current(s, r["owner"])
                    r["session"] = _session(parent) if parent and parent.get("terminal_id") == r["terminal"] else ""
                    r["closed"] = True
                    _save(book)
                    return
        if any(not r.get("confirmed") and not r.get("closed") and r.get("server") == generation()
               and (owner, terminal) == (r["owner"], r["terminal"]) and time.time() < r["started"]+BOOT
               for r in book.values()):
            return "starting" if auto else None
        companion = find(s, target, book)
        if companion:
            if action in ("toggle", "close", "clean"):
                return _close(*companion, book, action == "clean")
            return "there" if auto else None
        if action in ("close", "clean") or owner in pages:
            return
        if kind not in runtime.NAMES:
            return _notify("请先在会话窗格中打开助手。")
        server, identity = generation(), _session(target)
        attempt = 1
        for key, r in list(book.items()):
            if (r["owner"], r["terminal"]) != (owner, terminal) and key != s["live_restore"].get(owner):
                continue
            if r.get("server") == server and r["session"] == identity and not r.get("confirmed") and not r.get("closed"):
                if action == "restore" or auto and r.get("auto"):
                    attempt = r["attempt"]+1
                    if attempt > 2:
                        return "failed_boot"
            del book[key]
        rect, zoomed = next(((p["rect"], layout.get("zoomed")) for layout in s.get("layouts", [])
                             for p in layout["panes"] if p["pane_id"] == owner),
                            (target.get("rect") or {}, False))
        where = placement(rect.get("width", 0), rect.get("height", 0))
        if auto and (zoomed or not where or where[0] != "right"):
            return "room"
        if not where:
            return _notify("会话窗格不足 24 行，请先增大窗口。")
        direction, ratio = where
        # The same isolated login shell as the home. No pane.send_* and no
        # interpretation of a pane id, cwd or file name as shell source.
        ticket = secrets.token_hex(16)
        created = runtime.api("pane.split", target_pane_id=owner, direction=direction,
                              ratio=ratio, focus=False, env=dict(ZDOTDIR=str(ROOT / "live-boot"),
                              HDESK_BOOT="live", HD_LIVE_FOR=owner, HD_LIVE_TID=terminal, HD_LIVE_TICKET=ticket))
        pid = created["pane"]["pane_id"]
        own = created["pane"].get("terminal_id")
        fresh = _snapshot()
        child, parent = runtime.current(fresh, pid), runtime.current(fresh, owner)
        if (not own or not child or child.get("terminal_id") != own or child.get("agent") or child.get("launch_pending")
                or not parent or parent.get("terminal_id") != terminal or not _same_tab(child, parent) or not _same_tab(parent, target)):
            return "gone" if auto else None
        record = book[ticket] = dict(owner=owner, terminal=terminal, child=pid, own=own, tab=child["tab_id"],
                                     workspace=child["workspace_id"], session=identity, server=server,
                                     started=time.time(), attempt=attempt, auto=auto, restore=action == "restore")
        found = proof(child, book) if (child.get("tokens") or {}).get("hd_live") == "1" else None
        if found and found[:3] == (owner, terminal, ticket):
            record.update(confirmed=True, leader=found[3])
        else:
            runtime.api("pane.report_metadata", pane_id=pid, source=SOURCE+".boot", ttl_ms=BOOT*1000,
                        tokens={"hd_live_boot": ticket})
        _save(book)
        if auto:
            return "opened" if record.get("confirmed") else "starting"
        return pid


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("toggle")
    for name in ("open", "close"):
        commands.add_parser(name).add_argument("--pane", required=True)
    args = parser.parse_args()
    try:
        change(args.action, getattr(args, "pane", None))
    except (OSError, runtime.DeskError, ValueError, KeyError):
        sys.exit("Fugato Live 无法连接到会话窗格。")


if __name__ == "__main__":
    main()
