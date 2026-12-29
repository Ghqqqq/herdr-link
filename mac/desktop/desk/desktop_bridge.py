"""Run the desktop's bridge with a private conversation handoff to Home and Live."""
import asyncio
import os
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conversations import Writer, generation


def handoff(writer, inbox, bridge):
    server = generation(writer.socket)
    if not server:
        return
    previous = writer.panes if writer.server == server else {}
    if not inbox.online:
        writer.publish(server, {tid: (*row[:3], None) for tid, row in previous.items()})
        return
    panes = {}
    for tid, pane in inbox.panes.items():
        kind, pid = pane["kind"], pane["pane_id"]
        session = inbox.sessions.panes.get(tid)
        target = session and session.target
        old = previous.get(tid)
        if old and (old[:2] != (pid, kind) or target and target.group and old[2] != target.group):
            old = None  # another process, what the last one showed says nothing about it
        group = target.group if target else old and old[2]
        if not group:
            continue
        backend = session and getattr(session.driver, "backend", None)
        sid = session and session.followed or getattr(backend, "conversation", None)
        claim = bridge.codex_sessions._claims.get(tid) if kind == "codex" else None
        left = claim and claim.group == group and claim.sid is None
        if not (sid or old or left):
            continue
        ref = bridge.session_ref(pane)
        current = (target and sid and not left and not pane.get("codex_moving")
                   and not getattr(backend, "checking", False)
                   and pane.get("foreground_process_group_id", group) == group
                   and ref and ref["kind"] == "id" and ref["value"] == sid)
        panes[tid] = pid, kind, group, sid if current else None
    writer.publish(server, panes)


def main(entry):
    sys.argv[:] = [str(entry)]
    sys.path.insert(0, str(entry.parent))
    # Older or overridden workers without the provider API still run as before.
    if not (entry.parent / "sessions.py").is_file():
        runpy.run_path(str(entry), run_name="__main__")
        return
    import worker
    import herdr

    writer = Writer(herdr.SOCKET, Path(os.environ["HERDR_LINK_STATE"]) / "conversations.json")

    class DesktopInbox(worker.Inbox):
        def publish(self, *args, **kwargs):
            try:
                handoff(writer, self, herdr)
            except (OSError, AttributeError, KeyError, TypeError, ValueError):
                pass
            super().publish(*args, **kwargs)

    worker.Inbox = DesktopInbox
    asyncio.run(worker.main())


if __name__ == "__main__":
    if not os.isatty(0):
        main(Path(sys.argv[1]))
