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
import herdr
import runtime
from crew_live import Live
from live_app import App
from live_window import mark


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
    def __init__(self, pane, terminal=None):
        self.pane, self.terminal = pane, terminal
        self.sid, self.handle, self.missing = None, _Waiting(), None

    def __call__(self):
        panes = herdr.snapshot()
        p = next((p for p in panes.values() if p["pane_id"] == self.pane), None)
        if not p or (self.terminal and self.terminal != p["terminal_id"]):
            return None
        self.terminal = p["terminal_id"]
        sid = crews.session_id(p)
        if p["kind"] == "shell" or p.get("agent_status") == "stopped":
            sid = None
        if not sid:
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
    owner = parser.parse_args().pane
    terminal = os.getenv("HD_LIVE_TID")
    try:
        if terminal and os.getenv("HERDR_PANE_ID") and owner == os.getenv("HD_LIVE_FOR"):
            if not mark(os.environ["HERDR_PANE_ID"], owner, terminal):
                sys.exit(1)
        App(Source(owner, terminal), calm=calm()).run()
    except (OSError, herdr.ApiError, runtime.DeskError, ValueError, KeyError):
        sys.exit(1)
