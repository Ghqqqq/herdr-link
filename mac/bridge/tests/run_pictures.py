"""Invented in-memory pictures and a local stdio worker facade. No live services."""
import asyncio
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from feed import open_feed, Roots
from feed._pictures import collect, header, segments
from feeds import Feeds, validate
from pictures import Pictures, render
from readers import Reader
from run_feed import append, event, item, meta, ref
from wire import Reject
from worker import BULK, Worker


def chunk(tag, payload):
    return (struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload)))


def png(w=32, h=16, *, noise=False):
    rng = random.Random(18)
    data = b"".join(b"\0" + (rng.randbytes(w * 4) if noise else b"\x01\x02\x03\0" * w) for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"tEXt", b"Description\0never share") + chunk(b"IDAT", zlib.compress(data))
            + chunk(b"IEND", b""))


def sips(data, source, target):
    with tempfile.TemporaryDirectory() as folder:
        original, out = Path(folder) / ("input." + source), Path(folder) / ("out." + target)
        original.write_bytes(data)
        subprocess.run(["/usr/bin/sips", "-s", "format", target, original, "--out", out],
                       check=True, capture_output=True, timeout=4)
        return out.read_bytes()


def rotated(orientation):
    data = render(png(), "small")[0]
    exif = (b"Exif\0\0II*\0\x08\0\0\0\x01\0" + struct.pack("<HHIH", 274, 3, 1, orientation) + bytes(6))
    return data[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + data[2:]


def output(key, raw):
    return dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=key, output=[
        dict(type="input_image", image_url="data:image/png;base64," + b64encode(raw).decode())]))


class Conversion(unittest.TestCase):
    def test_formats(self):
        # An invented 80x40 two-colour lossless WebP, half transparent.
        webp = b64decode("UklGRioAAABXRUJQVlA4TB0AAAAvT8AJEA8w/xHzHww1bRsw4U+6C0G/iP5PgJZ9AQA=")
        gif = sips(png(), "png", "gif")
        for raw, expected in [(gif, (32, 16)), (webp, (80, 40)), (png(), (32, 16)),
                              (rotated(6), (16, 32)), (rotated(3), (32, 16)), (rotated(5), (16, 32))]:
            with self.subTest(format=header(raw)):
                self.assertEqual(header(raw).size(), dict(zip(("w", "h"), expected)))
                data, size = render(raw, "small")
                self.assertEqual(size, header(raw).size())
                self.assertEqual(size, header(data).size())
                self.assertFalse(any(224 <= m <= 239 or m == 254 for m, *_ in segments(data)))
                self.assertNotIn(b"never share", data)
                bmp = sips(data, "jpeg", "bmp")
                self.assertGreaterEqual(min(bmp[-12:]), 248)  # transparent pixels became white

    def test_first_frame_and_sparse_orientation(self):
        # Two 1x1 frames with different palette indices.
        first = bytes.fromhex("47494638396101000100800000ff000000ff00")
        frame = bytes.fromhex("2c0000000001000100000202440100")
        animated = first + frame + frame.replace(b"\x44", b"\x4c") + b";"
        jpeg, _ = render(animated, "small")
        bmp = sips(jpeg, "jpeg", "bmp")
        self.assertGreater(bmp[56], 230)
        self.assertLess(bmp[55], 25)
        exif = b"II*\0\x08\0\0\0\x01\0" + struct.pack("<HHIH", 274, 3, 1, 6) + bytes(6)
        raw = png()
        raw = raw[:33] + chunk(b"tEXt", b"Note\0" + b"p"*10000) + chunk(b"eXIf", exif) + raw[33:]
        value = b64encode(raw).decode()
        with patch("feed._pictures.b64decode", wraps=b64decode) as decode:
            pic, = collect([(("field",), value, False)])
        self.assertEqual(pic.size, dict(w=16, h=32))
        self.assertLess(sum(len(c.args[0]) for c in decode.call_args_list), 1024)

    def test_heic_primary(self):
        # A primary grid with a smaller tile first and a 90-degree rotation.
        def box(name, contents):
            return struct.pack(">I4s", len(contents) + 8, name) + contents
        props = (box(b"ispe", struct.pack(">III", 0, 8, 8)) +
                 box(b"ispe", struct.pack(">III", 0, 120, 80)) + box(b"irot", b"\1"))
        ipma = struct.pack(">IIHBBBB", 0, 1, 7, 3, 0, 2, 3)
        meta_box = (box(b"pitm", struct.pack(">IH", 0, 7)) +
                    box(b"iprp", box(b"ipco", props) + box(b"ipma", ipma)))
        data = box(b"ftyp", b"heic\0\0\0\0mif1heic") + box(b"meta", bytes(4) + meta_box)
        self.assertEqual(header(data).size(), dict(w=80, h=120))
        with self.assertRaises(ValueError):
            render(data, "full")

    def test_header_only(self):
        value = b64encode(png(1000, 750, noise=True)).decode()
        with patch("feed._pictures.b64decode", wraps=b64decode) as decode:
            pic, = collect([(("field",), value, False)])
        self.assertEqual(pic.size, dict(w=1000, h=750))
        self.assertLessEqual(sum(len(c.args[0]) for c in decode.call_args_list), 512)
        self.assertLess(len(repr(pic)), 150)

    def test_limits_and_failures(self):
        data = png(2520, 1520, noise=True)
        for size, edge, limit in [("small", 720, 90_000), ("full", 2400, 1_100_000)]:
            jpeg, dimensions = render(data, size)
            self.assertLessEqual(len(jpeg), limit)
            self.assertLessEqual(max(dimensions.values()), edge)
            self.assertEqual(dimensions, header(jpeg).size())
        start = time.monotonic()
        bomb = png()[:8] + chunk(b"IHDR", struct.pack(">IIBBBBB", 60000, 60000, 8, 6, 0, 0, 0)) + png()[33:]
        for bad in (b"not a picture", data[:-24], bomb, rotated(6)[:-10]):
            with self.assertRaises(ValueError):
                render(bad, "small")
        self.assertLess(time.monotonic() - start, 4)

    def test_timeout_and_private_cleanup(self):
        paths = []

        def timeout(command, **options):
            folder = command[-1].parent
            paths.append(folder)
            self.assertEqual(folder.stat().st_mode & 0o077, 0)
            self.assertLessEqual(options["timeout"], 4)
            raise subprocess.TimeoutExpired(command, options["timeout"])

        with patch("pictures.subprocess.run", side_effect=timeout), self.assertRaises(subprocess.TimeoutExpired):
            render(png(), "small")
        self.assertFalse(paths[0].exists())


class Requests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.path = root / "sessions/2026/01/01/rollout-seed-garden.jsonl"
        self.path.parent.mkdir(parents=True)
        append(self.path, meta(), event("task_started"))
        for i in range(7):
            append(self.path, item("McpToolCall", str(i), tool="snapshot"), output(str(i), png(20 + i)))
        append(self.path, item("McpToolCall", "bad", tool="snapshot"), output("bad", png()[:-8]))
        self.pool = ThreadPoolExecutor(1)
        self.addCleanup(self.pool.shutdown)
        self.reader = Reader.__new__(Reader)
        self.reader.pool, self.reader.lock = self.pool, asyncio.Lock()
        self.reader.handle = await self.reader.run(open_feed, "codex", ref("codex"), "", Roots([], [root], [], root))
        batch = await self.reader.run(self.reader.handle.snapshot, 20)
        self.reader.gen = batch.gen
        self.req = dict(type="feed.picture", id="term_a", gen=batch.gen, item="spring:0", n=0, size="small",
                        nonce="picture1", conn=1)
        self.answers = []
        worker = self.worker = Worker.__new__(Worker)
        worker.serial = worker.conn = 1
        worker.loop, worker.pool = asyncio.get_running_loop(), None
        worker.feeds = Feeds(worker)
        worker.feeds.cache["term_a"] = self.reader
        worker.feeds.open(dict(id="term_a", type="feed.open", limit=60))
        worker.pictures, worker.writable = Pictures(), asyncio.Event()
        worker.writable.set()
        worker.pending = set()
        worker.flow = lambda *_: None
        worker.send = lambda message, **kw: self.answers.append(message)

    async def asyncTearDown(self):
        await self.reader.run(self.reader.close)

    def send(self, **kwargs):
        self.worker.line(json.dumps(self.req | kwargs).encode())

    async def wait(self):
        await asyncio.wait_for(asyncio.gather(*self.worker.pending), 8)

    async def test_round_trip_and_cache(self):
        self.assertIn("feed.picture", BULK)
        with patch("pictures.render", wraps=render) as convert:
            for i in range(2):
                self.send()
                await self.wait()
            self.assertEqual(convert.call_count, 1)
            self.assertEqual(self.answers[0], self.answers[1])
            response = self.answers[0]
            self.assertEqual(response.keys(), {"type", "id", "nonce", "jpeg", "w", "h"})
            self.assertEqual(response["type"], "feed.picture")
            self.assertEqual(header(b64decode(response["jpeg"])).size(), dict(w=20, h=16))
            self.path.write_bytes(self.path.read_bytes().replace(b"snapshot", b"replaced"))
            self.send()
            await self.wait()
            self.assertEqual(self.answers[-1]["code"], "gone")
            self.assertEqual(convert.call_count, 1)

    async def test_source_cache(self):
        handle = self.reader.handle
        with patch.object(handle, "picture", wraps=handle.picture) as read:
            for _ in range(3):
                self.send()
                await self.wait()
            self.assertEqual(read.call_count, 1)
            sources = handle._timeline.pictures
            marker = sources.pop(self.req["item"])
            self.send()
            await self.wait()
            self.assertEqual(self.answers[-1]["code"], "gone")
            sources[self.req["item"]] = tuple(list(marker))
            self.send()
            await self.wait()
            self.assertEqual(self.answers[-1], self.answers[0])
            before = read.call_count
            append(self.path, event("task_complete"))
            self.send()
            await self.wait()
            self.assertEqual(read.call_count, before + 1)
            self.assertEqual(self.answers[-1], self.answers[0])
            self.worker.pictures.cache.clear()
            self.send()
            await self.wait()
            self.assertEqual(read.call_count, before + 2)
            self.path.write_bytes(self.path.read_bytes().replace(b"snapshot", b"replaced"))
            self.send()
            await self.wait()
            self.assertEqual(self.answers[-1]["code"], "gone")

    async def test_by_path(self):
        """What a reply names. The rules are those of a page of the Mac."""
        folder = Path(self.path).parent / "garden"
        (folder / "plots").mkdir(parents=True)
        (folder / "plots/bed.png").write_bytes(png(40, 20))
        (folder / "notes.txt").write_text("no picture")
        (folder / "fake.png").write_text("no picture either")
        (folder / ".secret.png").write_bytes(png())
        (folder / "dir.png").mkdir()
        outside = Path(self.path).parent / "outside.png"
        outside.write_bytes(png(8, 8))
        (folder / "link.png").symlink_to(outside)
        locked = folder / "locked.png"
        locked.write_bytes(png())
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o600)
        self.worker.inbox = SimpleNamespace(panes=dict(term_a=dict(project=str(folder))), online=True)

        async def ask(path, **more):
            request = {k: v for k, v in self.req.items() if k not in ("gen", "item", "n")} | dict(path=path) | more
            self.worker.line(json.dumps(request).encode())
            await self.wait()
            return self.answers[-1]

        for path in ("plots/bed.png", str(folder / "plots/bed.png"), "./plots/bed.png", (folder / "plots/bed.png").as_uri(), str(outside)):
            answer = await ask(path)
            self.assertEqual(answer.keys(), {"type", "id", "nonce", "jpeg", "w", "h"}, path)
        self.assertEqual((answer["w"], answer["h"]), (8, 8))
        with patch.dict("os.environ", HOME=str(folder)):
            self.assertIn("jpeg", await ask("~/plots/bed.png"))
        for path, reason in (("plots/none.png", "missing"), ("notes.txt", "kind"), (".secret.png", "kind"), ("dir.png", "kind"),
                             ("../outside.png", "outside"), ("link.png", "outside"), ("locked.png", "access"), ("fake.png", "failed"),
                             ("file://elsewhere/a.png", "kind"), ("notes.txt/a.png", "missing")):
            answer = await ask(path)
            self.assertEqual((answer["type"], answer.get("reason")), ("feed.picture", reason), path)
        self.worker.inbox.panes.clear()
        self.assertEqual((await ask("plots/bed.png"))["reason"], "missing")
        for change in (dict(path=""), dict(path=3), dict(path="a\n.png"), dict(path="x" * 5000), dict(path="a.png", size="huge")):
            with self.assertRaises(Reject):
                validate({k: v for k, v in self.req.items() if k not in ("gen", "item", "n")} | change)
        with self.assertRaises(Reject):
            validate(self.req | dict(path="a.png"))

    async def test_macos_asks_meanwhile(self):
        """The open stands still until somebody at the Mac answers. Nothing else waits for that."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.worker.inbox = SimpleNamespace(panes={}, online=True)
        base = {k: v for k, v in self.req.items() if k not in ("gen", "item", "n")}

        def slow(path, folder):
            gate.wait(20)
            return png()
        with patch("pictures.load", slow), patch("pictures.PATIENCE", .1):
            for i in range(5):
                self.worker.line(json.dumps(base | dict(path=f"/a{i}.png", nonce=f"locked{i:02}")).encode())
            self.send(nonce="another1")
            began = time.monotonic()
            await self.wait()
            self.assertLess(time.monotonic() - began, 3)
            self.assertEqual(sorted(a.get("reason", "") for a in self.answers), [""] + ["access"] * 5)
            self.assertEqual(self.worker.pictures.stuck, 3)
            gate.set()
            while self.worker.pictures.stuck:
                await asyncio.sleep(.01)
            self.worker.line(json.dumps(base | dict(path="/again.png", nonce="again001")).encode())
            await self.wait()
            self.assertIn("jpeg", self.answers[-1])

    async def test_errors_and_closed(self):
        for change in (dict(n=True), dict(n=1.5), dict(size="large"), dict(nonce="x"), dict(item="")):
            with self.assertRaises(Reject):
                validate(self.req | change)
        for change in (dict(gen="stale"), dict(n=12), dict(n=-1), dict(item="removed"), dict(id="term_other")):
            self.send(**change)
            await self.wait()
            self.assertEqual(self.answers[-1]["code"], "gone")
        self.send(item="spring:bad")
        await self.wait()
        self.assertEqual(self.answers[-1]["code"], "unavailable")
        self.worker.feeds.close()
        self.send()
        self.assertEqual(self.answers[-1]["code"], "gone")

    async def test_three_in_order_and_drop(self):
        started = []
        release = threading.Event()

        def convert(data, size):
            started.append(header(data).width)
            release.wait(3)
            return b"jpeg", dict(w=1, h=1)

        with patch("pictures.render", side_effect=convert):
            for i in range(7):
                self.send(item=f"spring:{i}")
            try:
                async with asyncio.timeout(2):
                    while len(started) < 3:
                        await asyncio.sleep(.01)
                self.assertCountEqual(started, [20, 21, 22])
                self.assertFalse(self.reader.lock.locked())
                self.assertIsNone(await self.reader.run(self.reader.handle.poll))
                self.worker.feeds.close()
            finally:
                release.set()
            await self.wait()
            self.assertEqual(len(started), 3)
            self.assertFalse(self.answers)

    async def test_rewrite_during_render(self):
        def convert(data, size):
            self.path.write_bytes(self.path.read_bytes().replace(b"snapshot", b"replaced"))
            return b"jpeg", dict(w=1, h=1)

        with patch("pictures.render", side_effect=convert):
            self.send()
            await self.wait()
        self.assertEqual(self.answers[-1]["code"], "gone")

    async def test_generation_during_render(self):
        waiting, release = threading.Event(), threading.Event()

        def convert(data, size):
            waiting.set()
            release.wait(3)
            return b"jpeg", dict(w=1, h=1)

        with patch("pictures.render", side_effect=convert):
            self.send()
            try:
                self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                self.reader.gen = "new"
            finally:
                release.set()
            await self.wait()
        self.assertEqual(self.answers[-1]["code"], "gone")


if __name__ == "__main__":
    unittest.main()
