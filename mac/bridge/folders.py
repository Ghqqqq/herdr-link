"""Folders named by this Mac. Only a live reference can start a task or create a directory."""
import asyncio
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
import errno
from functools import cache
from hashlib import sha256
import os
import re
import secrets
import stat
import sys
import threading
import time
import unicodedata

import herdr
from wire import Reject, require, result, token

VOLUMES = "/Volumes"
LIMIT = 4096
WAIT = 4


def order(name):
    folded = unicodedata.normalize("NFD", name.casefold())
    return tuple(int(s) if i % 2 else s for i, s in enumerate(re.split(r"([0-9]+)", folded))), name


@cache
def finder():
    # Use the Mac's registered package types, including those added by apps.
    import ctypes as c
    lib = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ptr = c.c_void_p
    create = lib.CFURLCreateFromFileSystemRepresentation
    create.argtypes = [ptr, c.c_char_p, c.c_long, c.c_bool]
    create.restype = ptr
    copy = lib.CFURLCopyResourcePropertyForKey
    copy.argtypes = [ptr, ptr, c.POINTER(ptr), ptr]
    copy.restype = c.c_bool
    release = lib.CFRelease
    release.argtypes = [ptr]
    release.restype = None
    keys = [ptr.in_dll(lib, key).value for key in ("kCFURLIsPackageKey", "kCFURLIsHiddenKey")]
    yes = ptr.in_dll(lib, "kCFBooleanTrue").value

    def check(path):
        data = os.fsencode(path)
        url = create(None, data, len(data), True)
        if not url:
            return False
        try:
            for key in keys:
                value = ptr()
                if not copy(url, key, c.byref(value), None):
                    return False
                if value:
                    release(value)
                if value.value == yes:
                    return False
            return True
        finally:
            release(url)

    return check


def visible(path, info):
    if getattr(info, "st_flags", 0) & stat.UF_HIDDEN:
        return False
    if sys.platform == "darwin":
        return finder()(path)
    return not path.casefold().endswith((".app", ".photoslibrary", ".bundle", ".pages", ".xcodeproj", ".rtfd"))


def refusal(exc):
    if isinstance(exc, PermissionError) or exc.errno == errno.EROFS:
        return "denied"
    if isinstance(exc, TimeoutError) or exc.errno in (errno.ESTALE, errno.EBUSY, errno.EAGAIN):
        return "waiting"
    if isinstance(exc, (NotADirectoryError, FileNotFoundError)):
        return "folder_gone"
    return "unavailable"


@dataclass(frozen=True, slots=True)
class Folder:
    path: str
    device: int
    number: int

    @classmethod
    def at(cls, path, info=None):
        info = info or os.stat(path)
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError()
        return cls(path, info.st_dev, info.st_ino)

    def check(self, info=None):
        require(self == Folder.at(self.path, info), "folder_gone")

    @contextmanager
    def open(self):
        self.check()
        fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            self.check(os.fstat(fd))
            yield fd
        finally:
            os.close(fd)

    def children(self):
        children = []
        with self.open() as fd:
            with os.scandir(fd) as entries:
                for entry in entries:
                    name = entry.name
                    if name.startswith(".") or re.search(r"[\ud800-\udfff]", name):
                        continue
                    try:
                        if not entry.is_dir():
                            continue
                        path = os.path.join(self.path, name)
                        info = entry.stat()
                        if entry.is_symlink():
                            if getattr(entry.stat(follow_symlinks=False), "st_flags", 0) & stat.UF_HIDDEN:
                                continue
                            target = os.path.realpath(path, strict=True)
                        else:
                            target = path
                        if visible(target, info):
                            children.append((order(name), Folder.at(path, info)))
                    except OSError:
                        continue
            children.sort()
            rows = [(folder, {"repo": True} if os.path.lexists(os.path.join(folder.path, ".git")) else {})
                    for _, folder in children[:500]]
            parent = os.path.dirname(self.path)
            up = None
            if parent != self.path and not os.path.basename(parent).startswith("."):
                try:
                    info = os.stat(parent)
                    if visible(parent, info):
                        up = Folder.at(parent, info)
                except OSError:
                    pass
            self.check()
            return rows, up, len(children) > 500


def places():
    rows = []
    home = str(herdr.HOME)
    for name in ("", "Desktop", "Documents", "Downloads"):
        try:
            folder = Folder.at(os.path.join(home, name) if name else home)
            rows.append((folder, dict(place=name.lower() or "home")))
        except OSError:
            pass
    disks = []
    try:
        with os.scandir(VOLUMES) as entries:
            for entry in entries:
                try:
                    # The startup disk in /Volumes is a link back to /.
                    if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False):
                        info = entry.stat()
                        if not getattr(info, "st_flags", 0) & stat.UF_HIDDEN:
                            disks.append((order(entry.name), Folder.at(entry.path, info)))
                except OSError:
                    continue
    except OSError:
        pass
    rows.extend((disk, dict(place="volume")) for _, disk in sorted(disks))
    return rows[:500], None, len(rows) > 500


def display_path(path):
    home = str(herdr.HOME)
    if path == home or path.startswith(home + "/"):
        path = "~" + path[len(home):]
    return herdr.SECRET.sub("[已隐藏]", herdr.PRIVATE.sub("[已隐藏]", path))


class Folders:
    def __init__(self, worker):
        self.worker = worker
        self.refs = OrderedDict()
        self.keys = {}
        self.shown = set()
        self.running = {}
        self.lock = threading.Lock()
        self.db = None

    def reference(self, folder):
        with self.lock:
            ref = self.keys.get(folder)
            if not ref:
                ref = self.keys[folder] = "f_" + secrets.token_urlsafe(18)
                self.refs[ref] = folder
                if len(self.refs) > LIMIT:
                    _, old = self.refs.popitem(last=False)
                    del self.keys[old]
            self.refs.move_to_end(ref)
            return ref

    def lookup(self, ref):
        with self.lock:
            require(ref in self.refs, "gone")
            self.refs.move_to_end(ref)
            return self.refs[ref]

    def item(self, folder, **extra):
        path = display_path(folder.path)
        return dict(ref=self.reference(folder), path=path, name=os.path.basename(path) or "/", **extra)

    def start(self, folder, operation, *args):
        # TCC can wait forever. Executor threads are joined at interpreter exit.
        # Before a stat returns we can only share the check by its spelling.
        key = (folder.device, folder.number) if folder else (args[0] if args else operation)
        with self.lock:
            if key in self.running:
                current, future, until = self.running[key]
                require(current == operation and time.monotonic() < until, "waiting")
                return future, until
            require(len(self.running) < 8, "waiting")
            future = Future()
            future.set_running_or_notify_cancel()
            until = time.monotonic() + WAIT
            self.running[key] = operation, future, until

        def run():
            try:
                try:
                    value = operation(*args)
                except OSError as exc:
                    raise Reject(refusal(exc)) from exc
                finally:
                    with self.lock:
                        del self.running[key]
            except Exception as exc:
                future.set_exception(exc)
            else:
                future.set_result(value)

        try:
            threading.Thread(target=run, name="folder", daemon=True).start()
        except RuntimeError:
            with self.lock:
                del self.running[key]
            future.set_exception(Reject("unavailable"))
        return future, until

    async def read(self, folder, operation, *args):
        future, until = self.start(folder, operation, *args)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), until - time.monotonic())
        except TimeoutError:
            raise Reject("waiting") from None

    def missing(self, path):
        # The history scanner must get past a sleeping disk too. A slow
        # check is inconclusive. The picker can still await the same stat.
        try:
            future, _ = self.start(None, Folder.at, path)
            future.result(.025)
        except Reject as exc:
            return str(exc) == "folder_gone"
        except TimeoutError:
            pass
        return False

    async def recent(self, paths):
        remaining = iter(paths)
        found = {}

        async def collect():
            for path in remaining:
                try:
                    found[path] = await self.read(None, Folder.at, path)
                except Reject:
                    pass

        try:
            async with asyncio.timeout(1):
                await asyncio.gather(*(collect() for _ in range(4)))
        except TimeoutError:
            pass
        return found

    def confirm(self, folder, resume=None, *, by_ref=False):
        # The socket is connected and the creation gate may be exclusive.
        def check(path):
            if resume:
                require(resume.launch_directory() == folder, "changed")
            else:
                folder.check()

        # Keep the same key as the first check if it is still hanging on retry.
        future, _ = self.start(folder if by_ref else None, check, folder.path)
        try:
            future.result(.25)
        except TimeoutError:
            raise Reject("waiting") from None

    def folder(self, ref):
        folder = self.lookup(ref)
        self.confirm(folder, by_ref=True)
        return folder.path

    def run(self, db, operation, *args):
        # Ledger.files runs this on the private SQLite thread. Keep only a
        # fingerprint for browsing. A make result also needs its path for replay.
        if self.db is not db:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS folder_labels (label BLOB PRIMARY KEY) WITHOUT ROWID")
                db.execute("CREATE TABLE IF NOT EXISTS folder_results (nonce TEXT PRIMARY KEY, path TEXT, dev TEXT, ino TEXT)")
                db.execute("DELETE FROM folder_results WHERE nonce NOT IN (SELECT nonce FROM actions)")
            self.db = db
        return operation(db, *args)

    async def store(self, operation, *args):
        return await self.worker.persist("files", self, operation, *args)

    def announce(self, items):
        # A card can disappear before the phone next opens its picker.
        # Save each new label off the inbox path, without touching the disk it names.
        fresh = {path for item in items if (path := item.get("path")) and path not in self.shown
                 and (path == "~" or path.startswith(("~/", "/")))}
        if not fresh:
            return
        if len(self.shown) + len(fresh) > LIMIT:
            self.shown.clear()
        self.shown.update(fresh)

        async def save():
            try:
                await self.store(self.remember, (), None, fresh)
            except Exception:
                self.shown.difference_update(fresh)

        self.worker.spawn(self.worker.serial, save())

    @staticmethod
    def remember(db, folders, nonce, shown=()):
        labels = set()
        for label in shown or (display_path(f.path) for f in folders):
            while label and label not in labels:
                labels.add(label)
                label = os.path.dirname(label)
        with db:
            db.executemany("INSERT OR IGNORE INTO folder_labels VALUES (?)",
                           ((sha256(label.encode()).digest(),) for label in labels))
            if nonce:
                f, = folders
                db.execute("INSERT OR REPLACE INTO folder_results VALUES (?,?,?,?)",
                           (nonce, f.path, str(f.device), str(f.number)))

    @staticmethod
    def recover(db, label):
        return db.execute("SELECT 1 FROM folder_labels WHERE label=?", (sha256(label.encode()).digest(),)).fetchone()

    async def named(self, label):
        require(isinstance(label, str) and label and not re.search(r"[\x00\ud800-\udfff]", label))
        require("[已隐藏]" not in label, "folder_gone")
        path = str(herdr.HOME) + label[1:] if label == "~" or label.startswith("~/") else label
        if not await self.store(self.recover, label):
            # A card or a history item can be the first place chosen.
            prefix = "/" if label == "/" else label + "/"

            def matches(cwd):
                shown = display_path(cwd)
                return shown == label or shown.startswith(prefix)

            history = self.worker.history
            require(any(matches(p["project"]) for p in self.worker.inbox.panes.values()) or
                    history and any(matches(r.cwd) for r in history.refs.values()), "folder_gone")
        # Only a ref pins the identity. A path can refer to a remounted disk.
        return await self.read(None, Folder.at, path)

    async def restore(self, records):
        keys = [r["nonce"] for r in records if not r.get("id") and "folder" not in r and
                (r.get("status") == "delivered" or r.get("code") == "exists")]
        if not keys:
            return

        def saved(db):
            marks = ",".join("?" for _ in keys)
            return {key: Folder(path, int(dev), int(ino)) for key, path, dev, ino in db.execute(
                "SELECT nonce,path,dev,ino FROM folder_results JOIN actions USING (nonce) "
                f"WHERE kind='folders.make' AND nonce IN ({marks})", keys)}

        rows = await self.store(saved)
        for record in records:
            if folder := rows.get(record["nonce"]):
                record["folder"] = self.item(folder)

    async def listing(self, message, key):
        try:
            require(not ("path" in message and "ref" in message))
            folder = None
            if "ref" in message:
                folder = self.lookup(token(message["ref"]))
            elif "path" in message:
                folder = await self.named(message["path"])
            rows, up, more = await self.read(folder, folder.children if folder else places)
            named = [f for f, _ in rows]
            if "path" in message:
                named.append(folder)
            if up:
                named.append(up)
            await self.store(self.remember, named, None)
            reply = dict(type="folders.list", nonce=key, items=[self.item(f, **extra) for f, extra in rows])
            if folder:
                reply["here"] = self.item(folder)
            if up:
                reply["up"] = self.item(up)
            if more:
                reply["more"] = True
            return reply
        except Reject as exc:
            return result(key, "rejected", str(exc))

    async def make(self, data, serial, full):
        key = data["nonce"]
        try:
            saved = await self.worker.persist("reserve", data, full)
            if saved is not None:
                await self.restore([saved])
                return saved
        except Exception:
            return result(key, "unknown", "unavailable", kind="folders.make")
        issued = False
        until = time.monotonic() + WAIT

        def create():
            nonlocal issued
            with parent.open() as fd:
                require(self.worker.serial == serial and not self.worker.stop.is_set(), "offline")
                require(time.monotonic() < until, "waiting")
                name = data["name"]
                issued = True
                try:
                    os.mkdir(name, dir_fd=fd)
                except FileExistsError:
                    issued = False
                    exists = True
                except OSError:
                    issued = False
                    raise
                else:
                    exists = False
                path = os.path.join(parent.path, name)
                try:
                    folder = Folder.at(path, os.stat(name, dir_fd=fd))
                except OSError:
                    if exists:
                        return True, None
                    raise
                return exists, folder

        try:
            parent = self.lookup(data["ref"])
            exists, folder = await self.read(parent, create)
            record = result(key, "rejected", "exists") if exists else result(key, "delivered")
            if folder:
                await self.store(self.remember, [folder], key)
                record["folder"] = self.item(folder)
        except Exception as exc:
            code = str(exc) if isinstance(exc, Reject) else "unavailable"
            # Once mkdir has left, a timeout cannot promise nothing was made.
            record = result(key, "unknown" if issued else "rejected", code, kind="folders.make")
        try:
            await self.worker.persist("complete", record, record["code"], data)
        except Exception:
            return result(key, "unknown", "unavailable", kind="folders.make")
        return record
