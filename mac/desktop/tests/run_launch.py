"""Direct home and one-shot launches, with a private socket and a staged desk."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
DESK = HERE.parent / "desk"
BRIDGE = HERE.parents[1] / "bridge"
sys.path[:0] = [str(DESK), str(BRIDGE / "tests")]
from launch_cases import SWITCHES, inputs
from run_worker import NEW, SHELL, TID, Server, eventually, scratch
from startup_timeline import Timeline
from trust_screens import trust_screen
import runtime


@contextmanager
def fixture():
    with scratch() as home, Server(home / "h") as server:
        ref = server.panes[SHELL]
        ref["cwd"] = str(home)
        server.start_status = "blocked"
        server.start_screen = ""
        thread = threading.Thread(target=server.serve_forever, args=(.025,), daemon=True)
        thread.start()
        env = dict(HOME=str(home), PATH="/usr/bin:/bin", LANG="en_US.UTF-8", HERDR_LINK_CLAUDE=str(home / "claude"), HERDR_LINK_CODEX=str(home / "codex"),
                   HERDR_ACTIVE_PANE_ID=ref["pane_id"], HERDR_SOCKET_PATH=server.server_address)
        try:
            with patch.dict(os.environ, env, clear=True), patch.object(runtime, "ROOT", home), \
                    patch.object(runtime, "SOCK", server.server_address):
                yield home, server, ref
        finally:
            server.shutdown()
            thread.join(2)
            assert not server.errors, server.errors


def one_shot():
    for kind, switch in SWITCHES.items():
        with fixture() as (home, server, ref):
            # The installed copy, isolated from the source directory. No
            # running bridge client. Only the helper survives to answer.
            replay = Timeline(server, home, ref, kind)
            desk = home / "desk"
            omit = shutil.ignore_patterns("bridge", "__pycache__", "tests", "*.lock", "lock")
            shutil.copytree(DESK, desk, ignore=omit)
            shutil.copytree(BRIDGE, desk / "bridge", ignore=omit)
            subprocess.run([sys.executable, "-I", "-B", str(desk / "desk.py"), kind], cwd=home,
                           check=True, capture_output=True, timeout=3)
            create, start = server.effects
            assert create[0] == "tab.create" and create[1]["focus"] and create[1]["cwd"] == ref["cwd"]
            assert start[0] == "agent.start" and start[1]["kind"] == kind
            assert start[1]["args"] == [switch]
            eventually(lambda: replay.accepted is not None, 3)
            replay.check_answer()
            assert inputs(server) == ([["down"]] if kind == "claude" else []) + [["enter"]]
            assert not (home / ".config/herdr/iphone-net/ledger.db").exists()


def direct():
    for kind in SWITCHES:
        with fixture() as (home, server, ref):
            os.environ["HERDR_DESK_BRIDGE"] = str(BRIDGE)
            server.start_screen = trust_screen(kind, "~")
            pid = runtime.launch(ref, kind, access="ask")
            assert pid == server.panes[NEW]["pane_id"]
            assert "args" not in server.attempts[0][1] and not inputs(server)
            assert runtime.launch(ref, kind) == pid
            assert [m for m, _, _ in server.effects] == ["tab.create", "agent.start", "pane.focus"]
    with fixture() as (home, server, ref):
        os.environ["HERDR_DESK_BRIDGE"] = str(BRIDGE)
        place = home / "another folder"
        place.mkdir()
        server.start_screen = trust_screen("codex", str(place))
        server.start_busy = 1
        pid = runtime.launch(ref, "codex", place=str(place))
        assert pid == server.panes[NEW]["pane_id"]
        assert server.effects[0][0] == "workspace.create" and server.effects[0][1]["cwd"] == str(place)
        assert len(server.attempts) == 2 and server.attempts[0][1] == server.attempts[1][1]
        eventually(lambda: inputs(server) == [["enter"]])
    with fixture() as (home, server, ref):
        server.panes[TID]["cwd"] = str(home)
        for access in ("ask", "full"):
            assert runtime.launch(ref, "codex", access=access) == server.panes[TID]["pane_id"]
        try:
            runtime.launch(ref, "claude", access="unknown")
            raise AssertionError("invalid mode accepted")
        except runtime.DeskError as exc:
            assert str(exc) == "invalid"
        assert runtime.launch(ref, "", access=None) == server.panes[NEW]["pane_id"]
        assert [m for m, _, _ in server.effects] == ["pane.focus", "pane.focus", "tab.create"]


if __name__ == "__main__":
    direct()
    print("PASS direct")
    one_shot()
    print("PASS one_shot")
