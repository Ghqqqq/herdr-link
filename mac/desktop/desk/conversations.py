"""The verified references of the desktop's own bridge, for local readers only."""
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile

LIMIT = 1024 * 1024


def path():
    state = os.getenv("HERDR_DESK_STATE") or Path.home() / ".config/herdr/desk-state"
    return Path(state).expanduser() / "conversations.json"


def generation(socket):
    try:
        st = os.stat(socket)
        return [st.st_dev, st.st_ino, getattr(st, "st_birthtime", 0)]
    except OSError:
        return None


def read(socket, file=None):
    try:
        with os.fdopen(os.open(file or path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return {}
            try:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
                live = False
            except BlockingIOError:
                live = True
            data = json.loads(stream.read(LIMIT))
            server = generation(socket)
            if server is not None and server == data["server"]:
                # After a worker exits, its rows only tell Live where to wait
                # instead of reopening the conversation in an old resume argument.
                return {tid: (pane, kind, group, sid if live else None)
                        for tid, (pane, kind, group, sid) in data["panes"].items()
                        if isinstance(pane, str) and isinstance(kind, str) and type(group) is int and group > 1
                        and (sid is None or isinstance(sid, str) and sid)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {}


class Writer:
    def __init__(self, socket, file):
        self.socket, self.file = socket, file
        self.server = generation(socket)
        self.panes = read(socket, file)
        self.stream = None

    def held(self):
        """Whether a running bridge stands behind the file, this one or that
        of a second home. If that home ends, this one has to write again."""
        try:
            with open(self.file, "rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            pass
        return False

    def publish(self, server, panes):
        if self.server == server and self.panes == panes and (not panes or self.stream and self.held()):
            return
        self.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".conversations-", dir=self.file.parent)
        stream = os.fdopen(fd, "w")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            json.dump(dict(server=server, panes=panes), stream, separators=(",", ":"))
            stream.flush()
            os.replace(name, self.file)
        except BaseException:
            stream.close()
            os.unlink(name)
            raise
        if self.stream:
            self.stream.close()
        self.stream, self.server, self.panes = stream, server, panes
