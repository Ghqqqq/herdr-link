"""Generate the phone's wire examples with -I -B run_wire_contract.py --write.

Without --write this is the freshness test. All sources are invented.
"""
import asyncio
from itertools import count
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import commands
import crew
import crews
from feed import _pages
import folders
import herdr
import history
import inbox
import looks
import pictures
import run_crew
import run_find
from run_worker import pane
from sessions import SCREEN
import wire
import worker

FIXTURE = HERE.parents[2] / "ios/Tests/HostMessages.jsonl"
WRITE = __name__ == "__main__" and sys.argv[1:] == ["--write"]
T = 1767225600000
ENGINE = dict(model="sun", label="Sun", effort="low")


async def call(fn, *args):
    return fn(*args)


class WireContract(unittest.IsolatedAsyncioTestCase):
    # The same real reader, synthetic transcript and captured writes as the search suite.
    tid, stamp = run_find.Reading.tid, T
    prepare, write, answer = run_find.Reading.prepare, run_find.Reading.write, run_find.Reading.answer
    read, open, output = run_find.Reading.read, run_find.Reading.open, run_find.Reading.output
    ask, request = run_find.Reading.ask, run_find.Reading.request

    async def test_host_messages(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("run_feed.scratch", return_value=home))
        self.enterContext(patch.object(herdr, "HOME", home))
        self.prepare("claude")
        w = self.feeds.worker
        w.loop, w.serial, w.epoch, w.look = asyncio.get_running_loop(), 1, "epoch1", True
        w.files.device, w.crews.available = "phone", True
        w.feeds, w.io, w.slow, w.lock = self.feeds, call, call, lambda *_: asyncio.Lock()
        with patch("worker.now", return_value=T):
            worker.Worker.connection(w, dict(type="conn.open", route="direct", rtt=38, resumed=False), 1)
        # live2.go adds build and web2.go adds the paired host's features.
        welcome = self.frames[0]
        welcome["build"] = dict(version="1.2.3", number=7, source="012345abcdef")
        welcome["features"].extend(["web", "node.allow"])
        await self.conversation(w)
        await self.cards_and_lists(w, home)
        await self.settings_and_actions(w)
        await self.terminal(w)
        self.host_replies()
        worker.Worker.dispatch(w, dict(type="ping", conn=1, t=T), None)

        # Generation and cursor values depend on the temporary file's identity.
        cursors = {}
        for frame in self.frames:
            for key in ("gen", "cursor"):
                if key in frame:
                    self.assertIsInstance(frame[key], str)
                    frame[key] = cursors.setdefault((key, frame[key]), key + str(len(cursors)))
        data = b"".join(wire.encode(frame) + b"\n" for frame in self.frames)
        if WRITE:
            FIXTURE.write_bytes(data)
        self.assertEqual(FIXTURE.read_bytes(), data, "Refresh HostMessages.jsonl with run_wire_contract.py --write")

    async def conversation(self, w):
        self.write(1, "orchard")
        self.output("first line\nsecond line\n")
        peek = dict(type="feed.peek", limit=2, nonce="peek_list", versions={self.tid: 0})
        await self.feeds.update(self.p, peek=peek, serial=w.serial)
        snapshot = await self.open(limit=2)
        self.feeds.opened.set()
        await self.ask("before", before=snapshot["items"][0]["id"], limit=2)
        hit = (await self.ask("find", query="orchard"))["hits"][0]
        await self.ask("around", item=hit["item"])
        key = snapshot["items"][-1]["id"]
        await self.ask("detail", item=key)
        with patch.object(_pages, "BLOCK", 12), patch.object(_pages, "token_hex", return_value="a" * 32):
            first = await self.ask("detail", page=True, item=key)
            await self.ask("detail", page=True, item=key, after=first["next"])
        self.answer(2)
        await self.read()
        self.feeds.cache[self.tid].turn = "working"
        w.inbox.sessions.for_pane.return_value.live.return_value = ["Reading"]
        self.feeds.live_view(self.p, None)
        # Between two runs, with a list and a command that writes.
        reader = self.feeds.cache[self.tid]
        reader.turn, reader.output = "idle", "40 of 90"
        reader.steps = [dict(title="Count trees", state="done"), dict(title="Water", state="running"), dict(title="Rest", state="pending")]
        self.feeds.live_at = 0
        with patch.object(self.feeds, "waits", return_value=True):
            self.feeds.live_view(self.p, None)
        reader.turn, reader.output, reader.steps = "working", "", []
        pics = pictures.Pictures()
        pics.open = AsyncMock(side_effect=[b"image", pictures.NoFile("missing")])
        with patch("pictures.render", return_value=(b"image", dict(w=1, h=1))):
            for nonce in ("image_ok", "image_gone"):
                await pics.file(w, dict(id=self.tid, path="tree.jpg", size="small", nonce=nonce), self.feeds.active)

        run_crew.append(self.log.home / "state/east/runs/spring/journal.jsonl",
                        dict(type="run_started", sessionId="garden", goal="Check trees", startedAt=T, criteria=["Oak"]))
        run_crew.write(self.log.home / "state/east/jobs/bud.json",
                       dict(id="bud", sessionId="garden", agentName="Bud", status="running", runId="spring",
                            createdAt=T, pendingQuestion=dict(id="q", text="Which?", askedAt=T+1,
                                                              expiresAt=T+60000, options=["Oak", "Ash"])))
        run_crew.write(self.log.home / "state/east/jobs/leaf.json",
                       dict(id="leaf", sessionId="garden", agentName="Leaf", status="completed", runId="spring",
                            createdAt=T, completedAt=T+2, report=dict(summary="Checked"),
                            activity=[dict(type="message", text="Reading", at=T+1)]))
        w.crews = crews.Crews(w)
        self.addAsyncCleanup(w.crews.shutdown)
        reader = w.crews.cache[self.tid] = crews.Reader(("claude", "garden"))
        reader.handle = crew.Crew("garden", self.log.roots, [self.log.home])
        active = self.feeds.active
        with patch("crew.time.time_ns", return_value=T*1000000):
            await w.crews.poll(self.tid, reader, active)
        ident = self.frames[-1]["workers"][-1]["id"]
        with patch("crews.secrets.token_hex", return_value="b" * 24):
            await w.crews.detail(active, ident, "full_log")
            await w.crews.detail(active, ident, "same_log", self.frames[-1]["logRev"])
        await self.feeds.update(dict(self.p, feed_reason="ambiguous"), active)

    async def cards_and_lists(self, w, home):
        box = w.inbox = inbox.Inbox(w)
        box.live.set()
        box.health.card = lambda: dict(herdr="events")
        w.engines = worker.Engines(w)
        w.engines.models = AsyncMock(return_value=[dict(model="sun", label="Sun", efforts=["low"])])
        raw = [dict(pane(tid, "codex", status), cwd=str(home / folder))
               for tid, status, folder in (("term_a", "working", "orchard"), ("term_b", "blocked", "grove"),
                                           ("term_c", "done", "/long/" + "x"*196 + "/garden"))]
        box.panes = herdr._panes(dict(panes=raw))
        box.panes["term_a"]["previous_key"] = "earlier"
        box.panes["term_c"]["completion_seq"] = 3
        box.prompts["term_b"] = dict(id="question1", fp="choice1", kind="choice", title="Which tree?",
                                     options=[dict(id="one", label="Oak", role="neutral")],
                                     freeText=True, assurance="checked")
        box.menus["term_c"] = SimpleNamespace(state="done")
        box.previews["term_c"], box.pages["term_c"] = ["Settings"], ("page1",)
        session = box.sessions.for_pane(box.panes["term_a"])
        session.backend = SimpleNamespace(inline_limit=64000, builtins={"compact"})
        session.has = lambda name: name in ("files", "send")
        session.warning = lambda: dict(version="1.0", lost=["ask"])
        session.fallback = lambda: None
        box.sessions.for_pane(box.panes["term_c"]).fallback = lambda: "terminal"
        summaries = dict(term_a=dict(feed="ready", activity="Reading", engine=ENGINE),
                         term_c=dict(feed="ready", preview="Paused", lastItem="a3", lastAt=T,
                                     outcome="stopped", background=1))
        box.usage = [dict(label="Codex", kind="codex", active=True, week=37.9, fiveHour=60, stale=False,
                          at=T, weekAt=T+604800000, fiveHourAt=T+18000000)]
        box.read_usage = lambda *_: asyncio.create_task(asyncio.sleep(0, result=True))
        with (patch("inbox.now", return_value=T), patch("usage.rows", return_value=box.usage),
              patch.object(w.feeds, "summary", lambda p: summaries.get(p["terminal_id"], {})),
              patch.object(w.crews, "counts", lambda p: dict(running=1, waiting=1, done=2, failed=1)
                           if p["terminal_id"] == "term_a" else None)):
            box.pulled = "fresh_box"
            box.publish()
            self.frames.append(await box.refresh_usage("usage_now", w.serial))
            self.frames.append(await w.engines.list(dict(id=self.tid), "engine_now", w.serial))
        with patch("commands.roots", return_value=self.log.roots):
            self.frames.append(await commands.Commands(w).list(self.tid, "commands_now", w.serial))
        (home / "orchard/apples/.git").mkdir(parents=True)
        db = self.enterContext(sqlite3.connect(":memory:"))
        db.execute("CREATE TABLE actions (nonce TEXT)")
        w.persist = lambda kind, *args: call(args[0].run, db, *args[1:]) if kind == "files" else call(lambda: None)
        w.folders = folders.Folders(w)
        w.stop = SimpleNamespace(is_set=lambda: False)
        names = count(1)
        archive = w.history = history.History(w, self.log.roots)
        self.addCleanup(archive.close)
        archive.index.scan = lambda _: None
        archive.index.complete = True
        archive.index.rows = (history.Conversation("codex", self.tid, (), (self.tid,), str(home / "orchard"),
                                                   "Trees", T, 1, "Seed", "Oak"),)
        with (patch("history.secrets.token_urlsafe", side_effect=lambda _: f"{next(names):024d}"),
              patch("history.TEMPORARY", ()), patch("folders.VOLUMES", str(home / "none"))):
            for kind in ("history.list", "folders"):
                self.frames.append(await archive.page(dict(type=kind, nonce="read_list"), w.serial))
            self.frames.append(await w.folders.listing({}, "walk_places"))
            self.frames.append(await w.folders.listing(dict(path="~/orchard"), "walk_into"))
            self.frames.append(await w.folders.listing(dict(path="~/meadow"), "walk_gone"))
            pears = dict(nonce="walk_make", ref=self.frames[-2]["here"]["ref"], name="pears")
            self.frames.append(await w.folders.make(pears, w.serial, False))

    async def settings_and_actions(self, w):
        settings = [dict(key=key, label=key, value="one", options=[dict(value="one", label="One")])
                    for key in wire.LOOK_ITEMS]
        view, _ = looks.snapshot(dict(settings=settings))
        with patch("looks.run", side_effect=[(view, []), dict(stamp="stamp1", jpeg="aW1hZ2U=")]):
            self.frames.append(await worker.Worker.get_look(w, "get_look"))
            await worker.Worker.get_picture(w, "get_wall", "lake.jpg", None)
        # Only finish the invented actions. No input or launch is ever performed.
        w.persist = AsyncMock(return_value=None)
        for kind in sorted(wire.ACTIONS - {"folders.make"}):  # that one is answered by the folders themselves
            data = dict(type=kind, nonce="act_" + kind.replace(".", "_"), agent="codex")
            if kind in ("look.set", "send.cancel"):
                data["ref"] = "@look" if kind == "look.set" else "@cancel"
            else:
                data["id"] = self.tid
            op = worker.Action(w, data)
            op.driver, op.observed, op.into = SCREEN, ENGINE, "turn"
            op.look, op.reload = view, True
            status = "queued" if kind == "engine.set" else "delivered"
            self.frames.append(await op.finish(status, "reopened.garden" if kind == "launch" else ""))
        self.frames.extend([wire.result("send_wait", "pending", "waiting", self.tid, kind="send"),
                            wire.result("send_busy", "rejected", "prompt_pending", self.tid, kind="send",
                                        screen=["Choose"], can_close=True),
                            wire.result("send_lost", "unknown", "draft", self.tid, kind="send", draft="Draft"),
                            wire.error("busy", "read_busy")])
        w.trouble.put = AsyncMock(return_value=True)
        self.frames.append(await worker.Worker.put_trouble(w, "note_ack", {}))

    async def terminal(self, w):
        term = w.term = worker.Terminal(w, self.tid, (48, 30), 1)
        term.pane = w.inbox.panes[self.tid]
        term.frame(dict(type="terminal.frame", encoding="ansi", width=48, height=30, full=True, bytes="SGk="))
        await term.input("input", n=1)  # no generation, so the key is dropped
        with patch("terminal.history", return_value=(["Earlier"], True, [])):
            await term.history(30)
        term.close()

    def host_replies(self):
        # The Go host writes these itself (web2*.go and node.go), outside the Python bridge.
        self.frames.extend([
            dict(type="node.allowed", nonce="node_allow", stableID="nSecond"),
            dict(type="node.error", nonce="node_error", stableID="nThird", code="notVisible"),
            dict(type="file.ready", nonce="file_send", token="f_" + "f"*32),
            dict(type="file.done", token="f_" + "f"*32),
            dict(type="file.error", nonce="file_large", code="too_large"),
            dict(type="web.ready", nonce="web_open", ticket="d"*48, port=8090, hosts=["example.test"]),
            dict(type="web.error", nonce="web_fail", message="无法在私网建立连接，请检查 Mac 连接"),
            dict(type="web.ports", ports=[8080]),
            dict(type="web.file.ready", nonce="open_file", token="e"*32, path="/page.html", name="page.html"),
            dict(type="web.file.error", nonce="gone_file", reason="missing"),
        ])


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1] if WRITE else sys.argv, verbosity=2)
