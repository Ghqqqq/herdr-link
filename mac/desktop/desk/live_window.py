"""Open and identify a Fugato Live companion pane. No drawing or session I/O."""
import argparse
import fcntl
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
import runtime

SOURCE = "local.desk.live"


def placement(width, height):
    """Herdr's ratio is the original pane's share of the available cells."""
    if height < 24:
        return None
    columns = min(90, round(width * .42), width - 80)
    if columns >= 44:
        return "right", (width - columns) / width
    return "down", .55


def mark(pid, owner, terminal, *, starting=None):
    """Only the exec'd child can publish the durable mark. Its shell PID
    identifies it even when Herdr has already recycled a pane id."""
    session = runtime.api("session.snapshot")["snapshot"]
    pane = runtime.current(session, pid)
    own = pane and pane.get("terminal_id")
    if not own or (runtime.current(session, owner) or {}).get("terminal_id") != terminal:
        return False
    if starting is not None:
        if own != starting:
            return False
        # A separate source cannot shorten a faster child's mark.
        metadata = dict(source=SOURCE + ".boot", ttl_ms=4000)
    else:
        info = runtime.api("pane.process_info", pane_id=pid)["process_info"]
        if info.get("shell_pid") != os.getpid():
            return False
        metadata = dict(source=SOURCE)
    runtime.api("pane.report_metadata", pane_id=pid, **metadata,
                tokens={"hd_live": "1", "hd_live_for": owner, "hd_live_tid": terminal, "hd_live_own": own})
    return True


def _notify(reason):
    runtime.api("notification.show", title="Fugato Live", body=reason)


def beside(pane, terminal, kind, conversation):
    """Auto-open is right only, and must recheck the front tab at execution."""
    return change("auto", pane, (terminal, kind, conversation))


def change(action, pane=None, expected=None):
    # Serialize concurrent key presses through split + metadata publication.
    with Path(__file__).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        s = runtime.resolve(runtime.api("session.snapshot")["snapshot"])
        owner = pane if action != "toggle" else s.get("focused_pane_id")
        auto = action == "auto"
        target = owner and runtime.current(s, owner)
        if not target or runtime.home(target) or not target.get("terminal_id"):
            return "gone" if auto else None
        terminal = target["terminal_id"]
        kind = runtime.norm(target.get("agent"))
        if auto:
            session = target.get("agent_session")
            conversation = session.get("value") if isinstance(session, dict) else None
            if (runtime.live(target) or kind not in ("agy", "codex") or target.get("agent_status") == "stopped"
                    or (terminal, kind, conversation) != expected or not target.get("tab_id")
                    or target["tab_id"] != (runtime.current(s) or {}).get("tab_id")):
                return "gone"
        if runtime.live(target):
            companion = target if action == "toggle" else None
        else:
            companion = next((p for p in s["panes"] if runtime.live(p)
                              and p["tokens"].get("hd_live_for") == owner
                              and p["tokens"].get("hd_live_tid") == terminal), None)
        if companion:
            if action in ("toggle", "close") and not companion.get("agent"):
                runtime.api("pane.close", pane_id=companion["pane_id"])
            return "there" if auto else None
        if action == "close" or runtime.live(target):
            return
        if kind not in runtime.NAMES:
            return _notify("请先在会话窗格中打开助手。")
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
        created = runtime.api("pane.split", target_pane_id=owner, direction=direction,
                              ratio=ratio, focus=False, env=dict(ZDOTDIR=str(ROOT / "live-boot"),
                              HDESK_BOOT="live", HD_LIVE_FOR=owner, HD_LIVE_TID=terminal))
        pid = created["pane"]["pane_id"]
        own = created["pane"].get("terminal_id")
        if not own or not mark(pid, owner, terminal, starting=own):
            return "gone" if auto else None
        return "opened" if auto else pid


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
