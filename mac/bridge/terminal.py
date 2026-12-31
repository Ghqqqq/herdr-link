"""A controller only exists for an explicitly opened terminal view."""
import asyncio
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import json
import re

import arbiter
import herdr
from wire import DOWN, Reject, encode, integer, require, typed

KEYS = {
    "enter": b"\r", "esc": b"\x1b", "tab": b"\t", "space": b" ", "up": b"\x1b[A",
    "down": b"\x1b[B", "left": b"\x1b[D", "right": b"\x1b[C", "backspace": b"\x7f",
    "shift-tab": b"\x1b[Z", "delete": b"\x1b[3~", "home": b"\x1b[H", "end": b"\x1b[F",
    "pageup": b"\x1b[5~", "pagedown": b"\x1b[6~",
    "shift-left": b"\x1b[1;2D", "shift-right": b"\x1b[1;2C", "ctrl-]": b"\x1d",
    "f2": b"\x1bOQ", "f4": b"\x1bOS",
}
KEYS.update((key.replace("-", "+"), KEYS[key]) for key in ("shift-left", "shift-right", "ctrl-]"))
KEYS.update(("ctrl-" + c, bytes([ord(c) & 31])) for c in "abcdefghijklmnopqrstuvwxyz")
for number, modifier in enumerate(("shift", "alt", "shift-alt", "ctrl", "shift-ctrl", "alt-ctrl", "shift-alt-ctrl"), 2):
    for arrow, suffix in zip(("up", "down", "right", "left"), "ABCD"):
        KEYS[f"{modifier}-{arrow}"] = f"\x1b[1;{number}{suffix}".encode()
LINK = re.compile(r"""(?<![\w./@-])(?:https?://)?(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):"""
                  r"""([0-9]{2,5})(?![0-9a-zA-Z_@])(?:[/?#][^\s<>"'，。！？、；（）【】《》]{0,1500})?""", re.I)


def size(message):
    return integer(message.get("cols"), 24, 200), integer(message.get("rows"), 6, 90)


def foreground_program(p):
    """Only a known full-screen program, including the pager of man or git."""
    if p["kind"] != "shell" or p["unsupported"] or p["launch_pending"]:
        return None
    try:
        info = herdr.process(p)
        group = integer(info["foreground_process_group_id"], 2)
        if group == integer(info["shell_pid"], 2):
            return None
        program = None
        for proc in info["foreground_processes"]:
            name = (proc.get("name") or proc.get("argv0") or "").rsplit("/", 1)[-1]
            if name in ("man", "git", "mandoc", "groff", "nroff", "col"):
                continue
            if program or name not in ("less", "more", "most", "vi", "vim", "nvim", "nano", "pico",
                                       "emacs", "top", "htop", "btop"):
                return None
            program = arbiter.digest((p["pane_id"], group, integer(proc["pid"], 2), name, proc.get("started_at")))
        return program
    except Exception:
        return None


def links(text):
    urls = []
    for match in LINK.finditer(text):
        url = match[0].rstrip(".,;:!?)]}>")
        if not 0 < int(match[1]) < 65536 or herdr.SECRET.search(url):
            continue
        if "://" not in url:
            url = "http://" + url
        if url in urls:
            urls.remove(url)
        urls.append(url)
        urls = urls[-12:]
    return urls[::-1]


def history(tid, pid, limit, rows):
    p = herdr.resolve(tid)
    require(p["pane_id"] == pid, "gone")
    meta = p.get("scroll") or {}
    count = min(360, max(1, meta.get("viewport_rows") or rows))
    with arbiter.record(tid):
        full = herdr.read(p, "recent", min(3000, limit + count + 2))
    if meta.get("offset_from_bottom"):
        with arbiter.record(tid):
            visible = herdr.parser_text(herdr.read(p, "visible", count)["text"])
    else:
        # A sample of the live bottom counts as a prompt observation,
        # even when it was taken to separate history from the viewport.
        visible = herdr.inspect_dialog(p)[3].text

    # Compare the same raw readings for alignment only. Mask the complete
    # window before taking any suffix, including the shorter link scan.
    recent = herdr.parser_text(full["text"]).removesuffix("\n").split("\n")
    visible = visible.removesuffix("\n").split("\n")
    exclude = len(visible) if recent[-len(visible):] == visible else count
    past = herdr.plain(full["text"]).removesuffix("\n").split("\n")[:-exclude]
    result = []
    used = 0
    for line in reversed(past[-limit:]):
        used += len(line.encode()) + 3
        if used > 262144:
            break
        result.append(line)
    more = (len(result) < len(past) or bool(full.get("truncated")) or
            (meta.get("max_offset_from_bottom") or 0) > len(result))
    try:
        with arbiter.record(tid):
            raw = herdr.read(p, "recent_unwrapped", min(260, count + limit))["text"]
    except Exception:
        raw = full["text"]
    return result[::-1], more, links(herdr.plain(raw)[-98304:])


@dataclass
class Keys:
    generation: bytes
    data: bytearray
    numbers: list[int]
    to: tuple | None = None  # agent and recipient, when the phone names them
    program: str | None = None
    attempted: bool = False


class Terminal:
    def __init__(self, worker, tid, dims, view):
        self.worker = worker
        self.tid = tid
        self.dims = dims
        self.wanted = dims
        self.view = view
        self.draining = None
        self.ready = False
        self.watchdog = None
        self.manual = asyncio.Lock()
        self.marker = None
        self.n = -1
        self.unwritten = set()
        self.sending = self.waiting = None
        self.proc = None
        self.task = None
        self.pane = None
        self.program = None
        self.probe = None

    def active(self):
        return self.worker.term is self or self.draining == self.worker.serial

    def send(self, kind, **fields):
        if self.active():
            self.worker.send(dict(type="term." + kind, id=self.tid, view=self.view, **fields),
                             owner=None if kind == "echo" else self)

    def command(self, op, **fields):
        stream = self.proc.stdin
        require(stream.transport.get_write_buffer_size() < 262144, "busy")
        stream.write(encode(dict(type="terminal." + op, **fields)) + b"\n")

    def expect_frame(self):
        if self.watchdog:
            self.watchdog.cancel()
        # A slow process list must never hold up the first picture or a resize.
        if self.pane["kind"] == "shell":
            self.probe = self.worker.io(foreground_program, self.pane)
        self.watchdog = self.worker.loop.call_later(5, self.close, True, "busy")

    def retire(self):
        if not self.unwritten:
            return self.close()
        # Stop accepting keys now. The replacement waits on worker.control
        # while previously accepted keys pass the same guards as usual.
        self.worker.term = None
        self.draining = self.worker.serial
        self.worker.spawn(self.draining, self.finish())

    async def finish(self):
        try:
            # Scheduled after the input tasks, behind them in the FIFO lock.
            async with asyncio.timeout(.75):
                async with self.manual:
                    pass
        except TimeoutError:
            pass
        finally:
            if self.draining is not None:
                self.close(code="input_failed" if self.unwritten else "closed")

    def close(self, inform=True, code="closed"):
        if self.watchdog:
            self.watchdog.cancel()
        if self.active():
            if self.worker.term is self:
                self.worker.term = None
            if inform:
                self.worker.send(dict(type="term.closed", id=self.tid, view=self.view, code=code))
        self.draining = None
        if self.proc and self.task is not asyncio.current_task():
            self.task.cancel()

    def fail_input(self):
        # A missing reply can mean a partial command. Fence even batches
        # behind resize/scroll barriers before releasing the manual lock.
        # These acknowledgments must survive invalidation of the view.
        # Queue overflow can close us while the RPC is still in another thread.
        if self.sending:
            self.unwritten.difference_update(self.sending[1].numbers)
        for number in sorted(self.unwritten):
            self.worker.send(dict(type="term.echo", id=self.tid, view=self.view,
                                  n=number, echo=False, dropped=True))
        self.unwritten.clear()
        self.close(code="input_failed")

    async def release(self):
        proc = self.proc
        try:
            self.command("release")
        except Exception:
            pass
        proc.stdin.close()
        try:
            async with asyncio.timeout(.3):
                # Drain a flooding child so it can process release and exit.
                while await proc.stdout.read(65536):
                    pass
                await proc.wait()
        except (TimeoutError, OSError):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.communicate()

    async def run(self):
        self.task = asyncio.current_task()
        async with self.worker.control:
            try:
                if not self.active():
                    return
                self.pane = await self.worker.io(herdr.resolve, self.tid)
                if not self.active():
                    return
                # Cross any in-flight creation once, before accepting keys.
                # Later tab creations cannot give us a different terminal.
                async with arbiter.creation_gate(self.worker):
                    self.marker = await self.worker.io(arbiter.open_file, self.tid, ".active")
                self.proc = await asyncio.create_subprocess_exec(
                    herdr.BINARY, "terminal", "session", "control", self.tid,
                    "--cols", str(self.dims[0]), "--rows", str(self.dims[1]),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, limit=DOWN)
                self.expect_frame()
                while self.active():
                    await self.worker.writable.wait()
                    raw = await self.proc.stdout.readline()
                    if not raw:
                        break
                    await self.worker.writable.wait()
                    self.frame(json.loads(raw))
                    # StreamReader may already hold several thousand tiny frames.
                    await asyncio.sleep(0)
            except Exception:
                pass
            finally:
                if self.marker:
                    self.marker.close()
                if self.active():
                    self.close(code="closed" if self.ready else "busy")
                if self.proc:
                    # conn.close may already have cancelled this task when
                    # shutdown cancels it again. Always reap the controller.
                    release = asyncio.create_task(self.release())
                    try:
                        await asyncio.shield(release)
                    except asyncio.CancelledError:
                        await release
                        raise

    def frame(self, msg):
        if msg.get("type") == "terminal.closed":
            return self.close()
        if msg.get("type") != "terminal.frame" or msg.get("encoding") != "ansi":
            return
        if (msg.get("width"), msg.get("height")) != self.dims:
            return
        full = msg.get("full") is True
        if self.watchdog and not full:
            return
        content = msg["bytes"]
        require(isinstance(content, str) and len(content) < 1_500_000)
        base64.b64decode(content, validate=True)
        if not self.ready:
            self.ready = True
            self.send("ready", features=["term.keys"])
        if self.watchdog:
            self.watchdog.cancel()
            self.watchdog = None
        identified = self.probe is not None and self.probe.done()
        if identified:
            self.program, self.probe = self.probe.result(), None
        self.send("frame", cols=self.dims[0], rows=self.dims[1], full=full, bytes=content,
                  **({"program": self.program} if (full or identified) and self.program else {}))

    def accept(self, message):
        kind = message["type"]
        require(self.ready, "busy")
        if kind in ("term.key", "term.text"):
            n = integer(message.get("n"))
            require(n > self.n)
            if kind == "term.key":
                key = message.get("key")
                if key == "newline":
                    # Backslash + Return could submit after an odd number of
                    # backslashes. Paste without a Return. Antigravity eats one LF.
                    from screen import paste
                    require(message.get("agent") in ("claude", "agy"))
                    raw = paste("\n\n" if message["agent"] == "agy" else "\n").encode()
                else:
                    require(isinstance(key, str) and key in KEYS)
                    raw = KEYS[key]
            else:
                raw = typed(message.get("text"), newline=False).encode()
            to = None
            if "agent" in message or "to" in message:
                to = message.get("agent"), message.get("to")
                require(all(isinstance(s, str) and 0 < len(s) <= 128 for s in to))
            program = message.get("program")
            if program is not None:
                require(kind == "term.key" and key == "enter" and isinstance(program, str) and 0 < len(program) <= 128)
            self.n = n
            generation = None
            if not self.worker.writing(self.tid):
                # Only borrow our own generation while this view actually
                # holds the exclusive marker, never while waiting for it.
                if self.sending and not self.sending[0].closed:
                    generation = self.sending[1].generation
                else:
                    generation = arbiter.generation(self.marker)
            self.unwritten.add(n)
            return self.input("input", n=n, generation=generation, raw=raw, to=to, program=program)
        if kind == "term.size":
            self.wanted = size(message)
            return self.resize(self.wanted)
        if kind == "term.scroll":
            require(message.get("direction") in ("up", "down"))
            return self.input("scroll", direction=message["direction"],
                              lines=integer(message.get("lines"), 1, 60))
        return self.worker.produce(self.history, integer(message.get("lines"), 1, 2400))

    async def resize(self, dims):
        for attempt in range(2):
            if not self.active() or self.wanted != dims:
                return
            try:
                return await self.input("resize", cols=dims[0], rows=dims[1])
            except Exception as exc:
                # A busy lock can expire before the frame watchdog even starts.
                if attempt or self.watchdog or not isinstance(exc, Reject) or str(exc) != "busy":
                    if self.active() and self.wanted == dims:
                        self.close(code="busy")
                    return

    async def input(self, op, n=None, generation=None, raw=None, to=None, program=None, **params):
        batch = None
        if n is not None:
            if generation is None:
                self.unwritten.discard(n)
                return self.send("echo", n=n, echo=False, dropped=True)
            tail = self.waiting
            if (tail and not (program or tail.program) and tail.generation == generation
                    and tail.to == to and len(tail.data) + len(raw) <= 4096):
                tail.data.extend(raw)
                tail.numbers.append(n)
                return
            batch = Keys(generation, bytearray(raw), [n], to, program)
        # Only combine adjacent inputs still waiting for the previous RPC.
        # Resize and scroll are ordering barriers. Never delay the first key.
        self.waiting = batch
        async with self.manual:
            if self.waiting is batch:
                self.waiting = None
            if not self.active():
                return
            writing = False
            try:
                async with arbiter.hold(self.worker, self.tid, immediate=batch is not None,
                                        generation=generation) as marker:
                    if not self.active():
                        return
                    if batch:
                        writing = True
                        await self.write_keys(batch, marker)
                        self.unwritten.difference_update(batch.numbers)
                    else:
                        if op == "resize":
                            dims = params["cols"], params["rows"]
                            # A fold back to the current size needs a full
                            # repaint too, unless one is already on the way.
                            if self.wanted != dims or self.dims == dims and self.watchdog:
                                return
                            self.dims = dims
                            self.expect_frame()
                        self.command(op, **params)
                        return
            except Exception as exc:
                if not batch:
                    raise
                if not self.active():
                    return
                if batch.attempted:
                    self.unwritten.difference_update(batch.numbers)
                    return self.fail_input()
                if isinstance(exc, Reject) and (str(exc) == "changed" or str(exc) == "busy"
                        and (not writing or self.worker.writing(self.tid))):
                    if batch.program and batch.program == self.program:
                        self.program = None
                    self.unwritten.difference_update(batch.numbers)
                    for number in batch.numbers:
                        self.send("echo", n=number, echo=False, dropped=True)
                    return
                return self.fail_input()
        echo = False
        if self.pane["kind"] == "shell":
            try:
                echo = await self.worker.slow(herdr.echo_on, self.pane)
            except Exception:
                pass
        for number in batch.numbers:
            self.send("echo", n=number, echo=echo)

    async def write_keys(self, batch, marker):
        @contextmanager
        def guard():
            # Keep the generation pinned through sendall. A peer can then
            # register its action while we wait for this write's reply.
            with marker, arbiter.record(self.tid) as record:
                require(self.active() and not self.worker.writing(self.tid), "busy")
                for _ in range(4):
                    current = herdr.resolve(self.tid)
                    require(current["pane_id"] == self.pane["pane_id"], "gone")
                    if not batch.to and self.draining is None:
                        break
                    if batch.to:
                        agent, key = batch.to
                        require(agent == current["kind"], "changed")
                        self.worker.inbox.check_recipient(current, key)
                    else:
                        # No longer visible: never finish typing into a
                        # replacement conversation in the same pane.
                        require(herdr.identity(current) == herdr.identity(self.pane), "changed")
                    if "argv_session" in current or "binding_group" in current:
                        herdr.foreground(current)
                    try:
                        herdr.confirm_recipient(current)
                        break
                    except herdr.ViewportChanged:
                        continue
                else:
                    raise Reject("changed")
                if batch.program:
                    require(self.program == batch.program and foreground_program(current) == batch.program, "changed")
                require(self.active() and not self.worker.writing(self.tid), "busy")
                require(not record.backend_waiting(), "changed")
                record.rotate()
                # From sendall onwards a missing reply proves nothing about delivery.
                batch.attempted = True
                yield

        self.sending = marker, batch
        write = self.worker.io(herdr.api, "pane.send_text", pane_id=self.pane["pane_id"],
                               text=batch.data.decode(), guard=guard)
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            await asyncio.gather(write, return_exceptions=True)
            raise
        finally:
            self.sending = None
        self.worker.inbox.invalidate(self.tid)
        self.worker.inbox.request_screen(self.tid)

    async def history(self, lines):
        dims = self.dims
        rows, more, urls = await self.worker.io(history, self.tid, self.pane["pane_id"], lines, dims[1])
        if self.active() and self.dims == dims:
            await self.worker.bulk_send(dict(type="term.history", view=self.view, id=self.tid,
                                             lines=rows, hasMore=more), self)
            self.worker.send(dict(type="links", id=self.tid, urls=urls), owner=self)

