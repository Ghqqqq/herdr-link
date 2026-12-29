"""Fugato Live beside one pane: finds its conversation, reads it with crew_live, shows it with live_app."""
import argparse
import os
from pathlib import Path
import plistlib
import sys
import time

ROOT = Path(__file__).resolve().parent
BRIDGE = ROOT / "bridge"
if not BRIDGE.is_dir() and ROOT.parent.name == "desktop":
    BRIDGE = ROOT.parents[1] / "bridge"
sys.path[:0] = [str(ROOT), str(BRIDGE)]

import crews
import conversations
import herdr
import runtime
from crew_live import Live
from live_app import App
from live_window import RENEW, changes, dismissed, generation, mark, requested


class _Waiting:
    """Nothing has been said in this pane yet, or a new conversation has no name yet."""
    def __init__(self):
        self.said = False

    def poll(self):
        if not self.said:
            self.said = True
            return dict(host="", workers=[], rooms=[], run=None, tokens=None)

    def close(self):
        pass


class Source:
    """Called on the reader thread. The caller closes each replaced handle."""
    def __init__(self, pane, terminal=None, child=None, ticket=None):
        self.pane, self.terminal = pane, terminal
        self.child, self.ticket, self.next_mark = child, ticket, 0
        self.check_at, self.server = 0, None
        self.binding = None
        self.sid, self.handle, self.missing = None, _Waiting(), None

    def __call__(self):
        book = conversations.read(runtime.SOCK)
        if self.child:
            now, server = time.monotonic(), generation()
            if self.sid and not (self.binding or book.get(self.terminal)) and server == self.server and now < self.check_at:
                return self.handle
        snapshot = runtime.verified(runtime.resolve(runtime.api("session.snapshot")["snapshot"]), book, self.pane)
        owner = runtime.current(snapshot, self.pane)
        record = owner and book.get(owner.get("terminal_id"))
        binding = (record, owner.get("desk_pending")) if record else None
        if self.child:
            if now >= self.next_mark or server != self.server or binding != self.binding:
                if not mark(self.child, self.pane, self.terminal, self.ticket, snapshot=snapshot):
                    return None
                self.next_mark = now+RENEW
        panes = herdr._panes(snapshot)
        p = next((p for p in panes.values() if p["pane_id"] == self.pane), None)
        if not p or (self.terminal and self.terminal != p["terminal_id"]):
            return None
        self.terminal = p["terminal_id"]
        self.binding = binding
        if p.get("desk_session"):
            p["agent_session"] = p["desk_session"]
        if (not p.get("desk_pending") and not p["agent_session"] and p["kind"] in herdr._RESUME
                and p.get("agent_status") != "stopped"):
            _, p["agent_session"] = herdr._resumed(p)
            if not p["agent_session"] and p["kind"] == "codex":
                # Keep named reservations and ties on this title, but only read our owner's screen.
                sessions = herdr.codex_sessions
                title = sessions._title(p)
                peers = {tid: q for tid, q in panes.items() if q["kind"] == "codex" and
                         (q["agent_session"] or q is p or title and sessions._title(q) == title)}
                sessions.repair(peers, lambda q: herdr._codex_screen(q) if q is p else "")
        if self.child:
            self.check_at, self.server = min(now+15, self.next_mark), server
        sid = crews.session_id(p)
        if p.get("desk_pending") or p["kind"] == "shell" or p.get("agent_status") == "stopped":
            sid = None
        if not sid and not p.get("desk_pending"):
            now = time.monotonic()
            if self.missing is None:
                self.missing = now
            if now - self.missing >= 6:
                return None
        else:
            self.missing = None
        if sid != self.sid:
            self.handle = Live(*sid) if sid else _Waiting()
            self.sid = sid
        return self.handle


def calm():
    """Whether the Mac asks for less motion."""
    try:
        return bool(plistlib.loads((Path.home()/"Library/Preferences/com.apple.universalaccess.plist").read_bytes()).get("reduceMotion"))
    except Exception:           # missing, unreadable or damaged
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pane", required=True)
    parser.add_argument("--terminal")
    parser.add_argument("--ticket")
    args = parser.parse_args()
    owner, terminal = args.pane, os.getenv("HD_LIVE_TID")
    child = os.getenv("HERDR_PANE_ID")
    try:
        if args.ticket and (not child or not terminal or owner != os.getenv("HD_LIVE_FOR")
                            or terminal != args.terminal or args.ticket != os.getenv("HD_LIVE_TICKET")):
            sys.exit(1)
        source = Source(owner, terminal, child if terminal and owner == os.getenv("HD_LIVE_FOR") else None, args.ticket)
        app = App(source, calm=calm())
        if args.ticket:
            with changes() as events:
                app.run(events, lambda: requested(args.ticket))
        else:
            app.run()
        if app.done and args.ticket:
            dismissed(args.ticket)
    except (OSError, herdr.ApiError, runtime.DeskError, ValueError, KeyError):
        sys.exit(1)
