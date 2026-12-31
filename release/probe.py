"""Read-only Herdr snapshot and disposable v2 worker. Never use the real ledger."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import selectors
import shutil
import socket
import subprocess
import sys
import time

PYTHON = "/opt/homebrew/bin/python3"
LAB = Path(__file__).resolve().parents[1] / ".lab"
LAB_SOCKET = LAB / "x/herdr/herdr.sock"


class Failure(Exception):
    """Only constant, safe user-facing messages belong here."""


def require(value, message):
    if not value:
        raise Failure(message)


def rpc(path, method, **params):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect(str(path))
        sock.sendall(json.dumps(dict(id="release", method=method, params=params)).encode() + b"\n")
        with sock.makefile("rb") as output:
            msg = json.loads(output.readline(8 * 1024 * 1024))
    require(not msg.get("error") and "result" in msg, "Herdr 没有确认操作。")
    return msg["result"]


def scratch(*, socket_suffix=""):
    parent = LAB / "tmp"
    if socket_suffix and len(os.fsencode(parent / "XXXXXX" / socket_suffix)) >= 104:
        # Darwin's sockaddr_un has 104 bytes, including the final NUL.
        parent = Path("/private/tmp")
    parent.mkdir(parents=True, exist_ok=True)
    return Path(subprocess.check_output(["/usr/bin/mktemp", "-d", parent / "XXXXXX"], text=True).strip())


@contextmanager
def temporary(work, keep_failed=False):
    try:
        yield work
    except BaseException:
        if keep_failed:
            print("已保留本次失败的构建目录：", work, file=sys.stderr)
        else:
            shutil.rmtree(work)
        raise
    else:
        shutil.rmtree(work)


def live(p):
    tokens = p.get("tokens") or {}
    return tokens.get("hd_live") == "1" and bool(p.get("terminal_id")) and tokens.get("hd_live_own") == p["terminal_id"]


def expected_terminals(panes):
    return {p["terminal_id"] for p in panes if p.get("terminal_id")
                and not live(p)
                and (p.get("tokens") or {}).get("hd_home") != "1" and p.get("label") != "Herdr · 首页"}


def probe(worker, path, work, panes):
    # No device, real user records, access.json or production ledger in the worker's HOME.
    env = dict(HOME=str(work), HERDR_SOCKET_PATH=str(path), HERDR_LINK_STATE=str(work / "ledger"),
               LANG="en_US.UTF-8", PATH="/opt/homebrew/bin:/usr/bin:/bin")
    expected = expected_terminals(panes)
    stamp = secrets.randbelow(1_000_000) + 1
    req = [dict(type="conn.open", conn=1, resumed=False, route="direct", rtt=0),
           dict(type="ping", conn=1, t=stamp)]
    with subprocess.Popen([PYTHON, "-I", "-B", worker], cwd=work, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        try:
            child.stdin.write(b"".join(json.dumps(m).encode() + b"\n" for m in req))
            child.stdin.flush()
            due = time.monotonic() + 12
            seen = set()
            buf = b""
            with selectors.DefaultSelector() as events:
                events.register(child.stdout, selectors.EVENT_READ)
                while time.monotonic() < due and events.select(max(0, due - time.monotonic())):
                    data = os.read(child.stdout.fileno(), 65536)
                    if not data:
                        break
                    buf += data
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        msg = json.loads(line)
                        if msg.get("conn") != 1:
                            continue
                        kind = msg.get("type")
                        if (kind == "welcome" or (kind == "pong" and msg.get("t") == stamp)
                                or (kind == "inbox" and (not expected or
                                    expected.intersection(x["id"] for x in msg["sessions"])))):
                            seen.add(kind)
                        if len(seen) == 3:
                            return
                    require(len(buf) <= 2 * 1024 * 1024, "桥接进程返回了过长的数据。")
            raise Failure("桥接进程未通过握手、收件箱和心跳检查。")
        finally:
            child.stdin.close()
            try:
                child.wait(3)
            except subprocess.TimeoutExpired:
                child.terminate()
                try:
                    child.wait(2)
                except subprocess.TimeoutExpired:
                    child.kill()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not LAB_SOCKET.is_socket() or LAB_SOCKET.resolve() != LAB_SOCKET:
        sys.exit("隔离 Herdr 不可用，已停止。")
    with temporary(scratch()) as work:
        probe(Path(sys.argv[1]).resolve(), LAB_SOCKET, work,
              rpc(LAB_SOCKET, "session.snapshot")["snapshot"]["panes"])
    print("隔离 Herdr 已通过桥接握手、收件箱和心跳检查。")
