"""On-demand phone pictures. Only the short record read uses the feed thread."""
import asyncio
from base64 import b64encode
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import stat
from struct import unpack_from
import subprocess
import tempfile
import threading
import time
from urllib.parse import unquote, urlsplit

from wire import Reject, error, require

_LIMITS = {"small": (720, 90_000), "full": (2400, 1_100_000)}
_CACHE = 8_000_000
# JPEG output retains the input orientation tag. Apply the transformation to
# the pixels first, then discard all application and comment segments.
_TRANSFORMS = {
    2: ("-f", "horizontal"), 3: ("-r", "180"), 4: ("-f", "vertical"),
    5: ("-r", "90", "-f", "vertical"), 6: ("-r", "90"),
    7: ("-r", "90", "-f", "horizontal"), 8: ("-r", "270"),
}


def _strip(data):
    from feed._pictures import segments
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ValueError
    result = bytearray(data[:2])
    for marker, start, _, end in segments(data):
        if marker == 0xda:
            result.extend(data[start:])
            return bytes(result)
        if not (0xe0 <= marker <= 0xef or marker == 0xfe):
            result.extend(data[start:end])
    raise ValueError


def _first_frame(data, info):
    # Keep transparency extensions and the global colour table. Never let
    # a tiny logical screen hide a huge frame from the preflight check.
    def table(flags):
        return 6 << (flags & 7) if flags & 128 else 0

    i = 13 + table(data[10])
    while i < len(data):
        frame = data[i] == 0x2c
        if frame:
            x, y, w, h, flags = unpack_from("<HHHHB", data, i + 1)
            if not w or not h or x + w > info.width or y + h > info.height:
                raise ValueError
            i += 11 + table(flags)  # descriptor, local colours and LZW code size
        elif data[i] == 0x21:
            i += 2  # extension
        else:
            break
        while i < len(data) and data[i]:
            i += 1 + data[i]
        i += 1
        if frame and i < len(data):
            return data[:i] + b";"
    raise ValueError


def _complete(data, kind):
    # ImageIO can recover an incomplete download by painting in missing rows.
    if kind == "jpg":
        return data.rstrip(b"\0\r\n").endswith(b"\xff\xd9")
    if kind == "png":
        return data.endswith(b"\0\0\0\0IEND\xaeB\x60\x82")
    if kind == "gif":
        return data.endswith(b";")
    if kind == "webp":
        return int.from_bytes(data[4:8], "little") + 8 == len(data)
    if kind == "heic":
        from feed._pictures import _boxes
        return any(name == b"mdat" and end <= len(data) for name, _, end in _boxes(data, 0, len(data)))
    return False


def render(data, size):
    from feed._pictures import MAX_BYTES, MAX_PIXELS, header
    info = header(data)
    if (not info or len(data) > MAX_BYTES or info.width * info.height > MAX_PIXELS
            or max(info.width, info.height) > 65535 or not _complete(data, info.format)):
        raise ValueError
    if info.format == "gif":
        data = _first_frame(data, info)
    edge, budget = _LIMITS[size]
    edge = min(edge, max(info.width, info.height))
    deadline = time.monotonic() + 4
    with tempfile.TemporaryDirectory(prefix="feed-picture-") as folder:
        source = Path(folder) / ("in." + info.format)
        target = Path(folder) / "out.jpg"
        source.write_bytes(data)
        # sips composites transparent pixels onto white when writing JPEG.
        # Keep text legible by lowering quality before shrinking the canvas.
        for quality in (85, 65, 45, 45, 45, 45):
            resize = ("-Z", str(edge)) if edge < max(info.width, info.height) else ()
            target.unlink(missing_ok=True)
            subprocess.run(["/usr/bin/sips", *_TRANSFORMS.get(info.orientation, ()), *resize,
                            "-s", "format", "jpeg", "-s", "formatOptions", str(quality),
                            source, "--out", target], check=True, timeout=max(.01, deadline - time.monotonic()),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if target.stat().st_size <= MAX_BYTES:
                jpeg = _strip(target.read_bytes())
                actual = header(jpeg)
                if actual and max(actual.width, actual.height) <= edge and len(jpeg) <= budget:
                    return jpeg, actual.size()
            if quality == 45:
                edge = max(1, edge * 2 // 3)
    raise ValueError


KINDS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic"}
PATIENCE = 4


class NoFile(Exception):
    """Its text is the reason for the phone, as for a page of the Mac."""


def load(path, folder):
    """The same rules as for a page, see resolveWebFile in mac/phone/source/web2_files.go.
    macOS can hold the open while it asks the person at the Mac, so this has threads of its own."""
    if path.lower().startswith("file:"):
        url = urlsplit(path)
        if url.netloc.lower() not in ("", "localhost") or not url.path.startswith("/"):
            raise NoFile("kind")
        path = unquote(url.path)
    if "\0" in path:
        raise NoFile("kind")
    place = Path(path).expanduser() if path.startswith("~/") else Path(path)
    relative = not place.is_absolute()
    if relative:
        if ".." in place.parts:
            raise NoFile("outside")
        if not folder:
            raise NoFile("missing")
        place = Path(folder) / place
    if place.suffix.lower() not in KINDS or place.name.startswith("."):
        raise NoFile("kind")
    try:
        if relative and not place.resolve().is_relative_to(Path(folder).resolve()):
            raise NoFile("outside")
        fd = os.open(place, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise NoFile("kind")
            from feed._pictures import MAX_BYTES
            if info.st_size > MAX_BYTES:
                raise NoFile("failed")
            with open(fd, "rb", closefd=False) as file:
                return file.read(MAX_BYTES + 1)
        finally:
            os.close(fd)
    except PermissionError:
        raise NoFile("access") from None
    except (FileNotFoundError, NotADirectoryError):
        raise NoFile("missing") from None
    except (OSError, ValueError, RuntimeError):
        raise NoFile("failed") from None


class Pictures:
    def __init__(self):
        self.slots = asyncio.Semaphore(3)
        self.files = asyncio.Semaphore(3)
        self.stuck = 0
        self.cache = OrderedDict()
        self.sources = OrderedDict()
        self.used = 0

    async def open(self, path, folder):
        """While macOS asks the person at the Mac a call can stand still for hours. It has a daemon
        thread, so that neither another picture nor the end of the worker waits for it."""
        if self.stuck >= 3:
            raise NoFile("access")
        loop = asyncio.get_running_loop()
        answer = loop.create_future()

        def done(value, problem):
            self.stuck -= 1
            if not answer.done():
                answer.set_exception(problem) if problem else answer.set_result(value)

        def work():
            value = problem = None
            try:
                value = load(path, folder)
            except Exception as exc:
                problem = exc
            try:
                loop.call_soon_threadsafe(done, value, problem)
            except RuntimeError:
                pass  # the worker has ended meanwhile
        self.stuck += 1
        threading.Thread(target=work, name="picture-open", daemon=True).start()
        try:
            return await asyncio.wait_for(answer, PATIENCE)
        except TimeoutError:
            raise NoFile("access") from None

    def keep(self, key, made):
        if key not in self.cache:
            self.cache[key] = made
            self.used += len(made[0])
            while self.used > _CACHE:
                self.used -= len(self.cache.popitem(last=False)[1][0])

    async def file(self, worker, request, active):
        """A picture that a reply names by its path."""
        feeds, tid = worker.feeds, request["id"]
        message = dict(type="feed.picture", id=tid, nonce=request["nonce"])
        async with self.files:
            await worker.writable.wait()
            if feeds.active is not active:
                return
            pane = worker.inbox.panes.get(tid)
            try:
                data = await self.open(request["path"], pane and pane.get("project"))
                key = hashlib.sha256(data).digest(), request["size"]
                if key in self.cache:
                    self.cache.move_to_end(key)
                    made = self.cache[key]
                else:
                    made = await worker.io(render, data, request["size"])
                    self.keep(key, made)
                del data
                message.update(jpeg=await worker.io(lambda: b64encode(made[0]).decode("ascii")), **made[1])
            except NoFile as exc:
                message["reason"] = str(exc)
            except Exception:
                message["reason"] = "failed"
            await worker.writable.wait()
            if feeds.active is active:
                worker.send(message, owner=active)

    async def request(self, worker, request, active):
        if "path" in request:
            return await self.file(worker, request, active)
        # Waiters own no picture bytes. The semaphore admits them in FIFO
        # order and also bounds finished replies waiting for backpressure.
        async with self.slots:
            feeds, tid = worker.feeds, request["id"]
            await worker.writable.wait()
            if feeds.active is not active:
                return
            reader = feeds.cache.get(tid)
            try:
                require(reader, "gone")
                async with reader.lock:
                    if feeds.active is not active:
                        return
                    require(feeds.cache.get(tid) is reader and reader.gen == request["gen"], "gone")
                    slot = tid, request["gen"], request["item"], request["n"], request["size"]
                    cached = self.sources.get(slot)
                    # Hold the rendered result through the version check,
                    # even if another request evicts it meanwhile.
                    saved = cached and self.cache.get((cached[1], request["size"]))
                    data, source = await reader.run(reader.picture, request, None, cached if saved else None)
                if feeds.active is not active:
                    return
                key = source[1], request["size"]
                if data is None:
                    jpeg, dimensions = saved
                    if key in self.cache:
                        self.cache.move_to_end(key)
                elif key in self.cache:
                    self.cache.move_to_end(key)
                    jpeg, dimensions = self.cache[key]
                else:
                    jpeg, dimensions = await worker.io(render, data, request["size"])
                    if feeds.active is not active:
                        return
                    self.keep(key, (jpeg, dimensions))
                del data
                encoded = await worker.io(lambda: b64encode(jpeg).decode("ascii"))
                await worker.writable.wait()
                require(feeds.cache.get(tid) is reader and reader.gen == request["gen"], "gone")
                if feeds.active is not active:
                    return
                await reader.run(reader.picture, request, source)
                require(feeds.cache.get(tid) is reader and reader.gen == request["gen"], "gone")
                self.sources[slot] = source
                self.sources.move_to_end(slot)
                if len(self.sources) > 32:
                    self.sources.popitem(last=False)
                message = dict(type="feed.picture", id=tid, nonce=request["nonce"], jpeg=encoded, **dimensions)
            except Exception as exc:
                code = str(exc) if isinstance(exc, Reject) else "unavailable"
                message = error(code, request["nonce"])
            if feeds.active is active:
                worker.send(message, owner=active)
