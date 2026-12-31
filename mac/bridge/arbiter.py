"""Local, crash-released input locks and opaque cross-client prompt appearances."""
import asyncio
from contextlib import asynccontextmanager, contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from ledger import elapsed, private_file
from wire import Reject, encode, now, require


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def directory():
    root = Path(os.getenv("HERDR_LINK_SHARED") or Path.home() / ".config/herdr/link-shared")
    sock = os.getenv("HERDR_SOCKET_PATH") or Path.home() / ".config/herdr/herdr.sock"
    path = root / digest(os.path.realpath(sock))[:32]
    for folder in (root, path):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        st = folder.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise PermissionError()
        if stat.S_IMODE(st.st_mode) != 0o700:
            folder.chmod(0o700)
    return path


def open_file(tid, suffix):
    return os.fdopen(private_file(directory() / (digest(tid) + suffix)), "r+b", buffering=0)


def lock(file, mode=fcntl.LOCK_EX):
    fcntl.flock(file, mode | fcntl.LOCK_NB)
    # A descriptor opened just before reclamation must never act as a
    # second lock for a terminal whose name has since been reused.
    require(os.fstat(file.fileno()).st_nlink == 1, "busy")


def prune(tids):
    """Start the seven days on observed absence, not on the last key."""
    root = directory()
    live = {digest(tid) for tid in tids}
    names = {p.stem for p in root.iterdir()
             if re.fullmatch(r"[0-9a-f]{64}\.(lock|active|prompt|engine|bound|answers)", p.name)}
    for name in names:
        path = root / (name + ".lock")
        try:
            if name in live and (not path.exists() or not path.lstat().st_size):
                continue
            with ExitStack() as stack:
                def acquire(path):
                    file = stack.enter_context(os.fdopen(private_file(path), "r+b", buffering=0))
                    lock(file)
                    return file

                marker = acquire(path)
                if name in live:
                    marker.truncate(0)
                    continue
                since = marker.read(32)
                if not since.isdigit() or int(since) > now():
                    marker.seek(0)
                    marker.truncate(0)
                    marker.write(str(now()).encode())
                    continue
                if now() - int(since) < 7 * 86400_000:
                    continue
                files = [root / (name + suffix) for suffix in (".active", ".prompt", ".engine", ".bound", ".answers")]
                for other in files:
                    acquire(other)
                for old in [*files, path]:
                    old.unlink()
        except (OSError, Reject):
            continue  # never wait for an observer, writer or another sweep


@asynccontextmanager
async def creation_gate(worker, *, creating=False, try_only=False):
    # tab.create can publish a pane.created event before it returns the
    # terminal id. Fence that gap until the per-terminal lock is held.
    with await worker.io(open_file, "@launch", ".creating") as file:
        mode = fcntl.LOCK_EX if creating else fcntl.LOCK_SH
        deadline = time.monotonic() + 3
        while True:
            try:
                fcntl.flock(file, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                require(not try_only and time.monotonic() < deadline, "busy")
                await asyncio.sleep(.01)
        yield


@asynccontextmanager
async def hold(worker, tid, *, immediate=False, generation=None, newborn=False, try_only=False):
    """Never sleep on a file lock in the Herdr executor."""
    deadline = time.monotonic() + 3
    local = worker.lock("terminal", tid)
    if immediate and local.locked():
        raise Reject("busy")
    try:
        async with asyncio.timeout_at(deadline):
            if not newborn and not immediate:
                async with creation_gate(worker, try_only=try_only):
                    pass
            require(not try_only or not local.locked(), "busy")
            await local.acquire()
    except TimeoutError:
        raise Reject("busy")
    try:
        try:
            async with asyncio.timeout_at(deadline):
                handle = await worker.io(open_file, tid, ".lock")
        except TimeoutError:
            raise Reject("busy")
        with handle as file:
            while True:
                require(time.monotonic() < deadline, "busy")
                try:
                    lock(file)
                    break
                except BlockingIOError:
                    if immediate or try_only:
                        raise Reject("busy")
                    await asyncio.sleep(.02)
            if immediate:
                # A different client can be waiting for confirmation with
                # the write lock released. Discard manual input then too.
                with await worker.io(open_file, tid, ".active") as active:
                    try:
                        lock(active)
                    except BlockingIOError:
                        raise Reject("busy")
                    require(generation is not None and generation == os.pread(active.fileno(), 16, 0), "busy")
                    # The manual writer can release the marker once sendall
                    # returns. Keep the terminal lock until Herdr replies.
                    yield active
                    return
            yield
    finally:
        local.release()


@asynccontextmanager
async def stop_claim(worker, tid, turn):
    # Share the turn across workers. The ordinary lock sweep also collects
    # these keys, which cannot collide with a string terminal id.
    with await worker.io(open_file, (tid, turn), ".lock") as file:
        try:
            lock(file)
        except BlockingIOError:
            raise Reject("busy")
        yield


@asynccontextmanager
async def active(worker, tid, *, try_only=False):
    """Shared presence marker. Other actions can proceed during confirmation."""
    with await worker.io(open_file, tid, ".active") as file:
        # A manual key already at the socket may be finishing its write.
        deadline = time.monotonic() + 3
        while True:
            try:
                lock(file, fcntl.LOCK_SH)
                break
            except BlockingIOError:
                require(not try_only and time.monotonic() < deadline, "busy")
                await asyncio.sleep(.001)
        require(os.pwrite(file.fileno(), secrets.token_bytes(16), 0) == 16, "unavailable")
        yield


def engine_waiting(tid):
    """Under hold: an empty marker or a crashed owner cannot block a send."""
    with open_file(tid, ".engine") as file:
        if file.read(16):
            try:
                lock(file)
            except BlockingIOError:
                return True
    return False


def generation(file):
    # The controller keeps this descriptor open. Only a nonblocking local
    # lock and a fixed-size read occur at receipt, before scheduling input.
    try:
        lock(file)
    except (BlockingIOError, Reject):
        return None
    try:
        return os.pread(file.fileno(), 16, 0)
    finally:
        fcntl.flock(file, fcntl.LOCK_UN)


@contextmanager
def record(tid, *, background=False):
    """Serialize the actual samples across processes, including the last
    observation, claim and sendall. An observer never queues behind input.
    """
    path = directory() / (digest(tid) + ".prompt")
    fresh = not path.exists()
    with os.fdopen(private_file(path), "r+b", buffering=0) as file:
        deadline = elapsed() + 1000
        while True:
            try:
                lock(file)
                break
            except BlockingIOError:
                require(not background and elapsed() < deadline, "busy")
                time.sleep(.002)
        require(elapsed() <= deadline, "busy")
        observed = Record(file, fresh)
        observed.bound = path.with_suffix(".bound")
        yield observed


class Record:
    def __init__(self, file, fresh=False):
        self.file = file
        self.raw = file.read(1024)
        if fresh and not self.raw:
            self.data = dict(key="", base="", fp="", changes=0, appearance=secrets.token_hex(16))
            self.save()
            return
        try:
            self.data = json.loads(self.raw)
            if not isinstance(self.data, dict) or len(self.raw) > 512:
                raise ValueError()
            if "presentation" in self.data:
                old = self.data
                self.data = {}
                if old.get("answered") == old["presentation"]:
                    self.data.update(legacy=old["base"], answeredAt=old.get("answeredAt"))
            elif self.data != {"damaged": True}:
                if (not all(isinstance(self.data[k], str) for k in ("key", "base", "appearance", "fp"))
                        or type(self.data["changes"]) is not int or len(self.raw) != 512):
                    raise ValueError()
        except (ValueError, KeyError, RecursionError):
            # A torn record could have contained a durable claim. Even a
            # different parsed base cannot establish what was answered.
            self.data = {"damaged": True}
            self.save(sync=True)

    def backend_waiting(self):
        # Shared locks are released by the kernel on a crashed worker.
        # No extra descriptor on the ordinary screen-only path.
        if not self.bound.exists():
            return False
        with os.fdopen(private_file(self.bound), "r+b", buffering=0) as marker:
            try:
                lock(marker)
            except BlockingIOError:
                return True
        return False

    def save(self, *, sync=False):
        raw = encode(self.data).ljust(512)
        if raw != self.raw:
            require(len(raw) == 512 and os.pwrite(self.file.fileno(), raw, 0) == 512, "unavailable")
            if len(self.raw) > 512:
                os.ftruncate(self.file.fileno(), 512)
            self.raw = raw
        if sync:
            os.fsync(self.file.fileno())

    def release(self):
        for field in ("consumed", "legacy", "owner", "answeredAt"):
            self.data.pop(field, None)

    def stamp(self):
        d = self.data
        return d["appearance"], d["changes"], bool(d.get("consumed") or d.get("legacy") or d.get("damaged"))

    def rotate(self):
        if "appearance" in self.data:
            self.data["appearance"] = secrets.token_hex(16)
            self.save()

    def observe(self, key, parsed, clear=False, page=None):
        # A cut frame ends an unclaimed appearance, but cannot authorize
        # another answer to a question that may already have been answered.
        d = self.data
        base = digest(parsed.base) if parsed else digest(page) if page else ""
        fp = digest(parsed.prompt["fp"]) if parsed else base
        # The snapshot supplying key may be older than the screen. A
        # metadata change alone must never clear an answered question.
        if parsed and "legacy" in d:
            if d.pop("legacy") == digest((key, parsed.base)):
                d["consumed"] = base
        # An answer through the backend names no frame. Once it has had time to
        # leave the screen, what is there is another question.
        over = d.get("consumed") == "bound" and now() - d.get("answeredAt", 0) > 3000
        if clear or (base and (over or d.get("consumed") not in (base, "bound"))):
            self.release()
        if clear:
            d.pop("damaged", None)
        if d.get("base") != base or d.get("key") != key:
            d.update(key=key, base=base, appearance=secrets.token_hex(16), fp=None)
        if d.get("fp") != fp:
            d.update(fp=fp, changes=d.get("changes", 0) + 1)
        self.save()
        return self.stamp()

    def claim(self, owner):
        require(self.data.get("owner", owner) == owner, "prompt_changed")
        self.data.update(consumed=self.data["base"], owner=owner, answeredAt=now())
        self.save(sync=True)

    def hold_queue(self, parsed):
        # A pending or lost Shift+Left still counts, without consuming the answer.
        self.data["opened"] = True
        if parsed:
            self.data["held"] = parsed.base[:24]
        self.save(sync=True)


def claim_request(tid, identity):
    """Under hold(). The other worker may still have a stale provider view.
    Retain only opaque request digests and fence a lingering terminal repaint."""
    with record(tid) as observed, open_file(tid, ".answers") as claims:
        data = observed.data
        # Keys may just have answered this very question on the screen.
        require(not observed.stamp()[2] or data.get("consumed") == "bound"
                or now() - data.get("answeredAt", 0) > 3000, "busy")
        key = bytes.fromhex(identity)
        old = claims.read()
        require(len(old) % 32 == 0 and all(old[i:i+32] != key for i in range(0, len(old), 32)), "prompt_changed")
        require(claims.write(key) == len(key), "unavailable")
        os.fsync(claims.fileno())
        previous = data.get("consumed")
        data.update(consumed="bound", answeredAt=now())
        observed.rotate()
        observed.save(sync=True)
        return len(old), previous


class Answers:
    """One terminal's observations. Only claim_request can authorize a write."""
    saved = None

    def read(self, file):
        info = os.fstat(file.fileno())
        stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        saved = self.saved
        keys = frozenset()
        if saved:
            before, last, known = saved
            if before == stamp:
                return known
            # Only the last claim can be rolled back. A refusal and two
            # new answers can all fall between consecutive observations.
            if before[:2] == stamp[:2] and 0 < before[2] < info.st_size:
                file.seek(before[2] - 32)
                if file.read(32) == last:
                    keys = known
                else:
                    file.seek(0)
        data = file.read()
        keys = keys.union(data[i:i+32] for i in range(0, len(data) - 31, 32))
        if info.st_size % 32 == 0 and file.tell() == info.st_size:
            self.saved = stamp, data[-32:], keys
        else:
            self.saved = None
        return keys

    def prepare(self, tid):
        # Load surviving claims with the process check, before the provider
        # can announce an already answered request during attachment.
        try:
            if (directory() / (digest(tid) + ".answers")).exists():
                with open_file(tid, ".answers") as file:
                    self.read(file)
        except OSError:
            pass


def claimed(tid, identity, answers=None):
    """Whether some worker has answered it already, also one before a restart."""
    key = bytes.fromhex(identity)
    try:
        with open_file(tid, ".answers") as claims:
            return key in (answers or Answers()).read(claims)
    except OSError:
        return False


def release_request(tid, claim):
    """Only a definite pre-write refusal may undo a reservation."""
    size, previous = claim
    with record(tid) as observed, open_file(tid, ".answers") as claims:
        claims.truncate(size)
        os.fsync(claims.fileno())
        if previous is None and observed.data.get("consumed") == "bound":
            observed.release()
            observed.save(sync=True)
