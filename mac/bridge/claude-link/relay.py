"""One child of a Claude Code hooks module. No terminal, transcript or token files.

Each bridge owns a listener. Watch the private directory for new listeners, and
multiplex the authenticated connections over the module's two pipes. A new
connection gets nothing until the module replies to *its* sync request.
"""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import re
import select
import stat
import sys

LIMIT = 2 * 1024 * 1024


def line(obj):
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(data) > LIMIT:
        raise ValueError()
    return data


class Relay:
    def __init__(self, directory):
        self.directory = directory
        # process.open runs this helper directly under Claude Code. Its own
        # process group may be separate, so ask for the parent's group.
        self.server = os.path.realpath(os.getenv("HERDR_SOCKET_PATH")
                                      or Path.home() / ".config/herdr/herdr.sock")
        self.identity = dict(server=self.server, v=2)
        pid = os.getppid()
        if pid > 1:
            self.identity["pid"] = pid
            try:
                group = os.getpgid(pid)
                if group > 1:
                    self.identity["group"] = group
            except OSError:
                pass
        self.peers = {}
        self.ready = set()
        self.foreign = set()
        self.tasks = {}
        self.again = {}  # path -> its timer and the pause after that one

    def emit(self, obj):
        sys.stdout.buffer.write(line(obj))

    async def connect(self, path):
        # No replay, including after a short write. A read error invalidates
        # this peer's route. A new socket gets its own random token.
        writer = None
        route = None
        loop = asyncio.get_running_loop()
        since = loop.time()
        try:
            # kqueue can report bind just before the listener calls listen.
            try:
                reader, writer = await asyncio.open_unix_connection(path, limit=LIMIT)
            except ConnectionRefusedError:
                await asyncio.sleep(.05)
                reader, writer = await asyncio.open_unix_connection(path, limit=LIMIT)
            first = json.loads(await asyncio.wait_for(reader.readline(), 3))
            if first.get("v") != self.identity["v"] or first.get("server") != self.server:
                self.foreign.add(path)
                return
            route = first["token"]
            if (not isinstance(route, str) or not re.fullmatch("[a-f0-9]{64}", route)
                    or route in self.peers):
                return
            self.emit(dict(type="sync", route=route))
            self.peers[route] = writer
            while data := await reader.readline():
                msg = json.loads(data)
                if route not in self.ready or msg.pop("token") != route:
                    return
                self.emit(dict(msg, route=route))
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
            pass
        finally:
            if writer is not None:
                writer.close()
                if isinstance(route, str) and self.peers.get(route) is writer:
                    del self.peers[route]
                    self.ready.discard(route)
                    self.emit(dict(type="lost", route=route))
            self.tasks.pop(path, None)
            if path not in self.foreign:
                # The listener may only have been busy, or this stream broke. No
                # event tells of that, kqueue finds only new listeners.
                timer, pause = self.again.get(path, (None, .25))
                if timer:
                    timer.cancel()
                if loop.time() - since > 60:
                    pause = .25
                self.again[path] = loop.call_later(pause, self.retry, path), min(pause * 2, 30)

    def retry(self, path):
        if path.is_socket() and not path.is_symlink():
            if path not in self.tasks:
                self.tasks[path] = asyncio.create_task(self.connect(path))
        else:
            self.again.pop(path, None)

    def scan(self):
        info = self.directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            return
        paths = set(self.directory.glob("*.sock"))
        self.foreign.intersection_update(paths)
        for path in paths - self.foreign:
            if path not in self.tasks and re.fullmatch(r"[0-9a-f]{12}\.sock", path.name):
                try:
                    if stat.S_ISSOCK(path.lstat().st_mode):
                        self.tasks[path] = asyncio.create_task(self.connect(path))
                except FileNotFoundError:
                    continue

    async def run(self):
        loop = asyncio.get_running_loop()
        pipe = asyncio.StreamReader(limit=LIMIT)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(pipe), sys.stdin.buffer)
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        with closing(select.kqueue()) as changes:
            event = select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                  flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                  fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE)
            changes.control([event], 0, 0)

            def rescan():
                try:
                    if changes.control(None, 1, 0):
                        self.scan()
                except OSError:
                    pass

            loop.add_reader(changes.fileno(), rescan)
            try:
                self.scan()
                # The phone can come hours after the session. Until then this
                # sleeps on the two descriptors.
                while data := await pipe.readline():
                    msg = json.loads(data)
                    dest = msg.pop("route", None)
                    if msg["type"] == "state":
                        msg.update(self.identity)
                    if msg["type"] == "wake":
                        self.emit(dict(type="wake"))
                        continue
                    for token, writer in tuple(self.peers.items()):
                        if dest is not None and token != dest:
                            continue
                        if dest == token and msg["type"] == "state":
                            self.ready.add(token)
                        if token not in self.ready:
                            continue
                        if writer.transport.get_write_buffer_size() > LIMIT:
                            writer.close()
                        elif not writer.is_closing():
                            writer.write(line(dict(msg, token=token)))
            finally:
                loop.remove_reader(changes.fileno())
                os.close(fd)


if __name__ == "__main__":
    try:
        # A session can be older than the first bridge on this Mac.
        folder = Path(sys.argv[1])
        if folder.parent.is_dir():
            folder.mkdir(mode=0o700, exist_ok=True)
        asyncio.run(Relay(folder).run())
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
