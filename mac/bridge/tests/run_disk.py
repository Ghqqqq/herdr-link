"""Launch against a sleeping folder, with a private arbiter and a simulated Herdr."""
import asyncio
from functools import partial
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import arbiter
import folders
import herdr
import looks
import run_history
from run_sessions import Action, Bridge
from wire import action


class Disk(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        run_history.Listing.setUp(self)
        run_history.record(self.home, "claude", self.cwd)
        self.enterContext(patch.object(arbiter, "directory", return_value=self.home))
        self.enterContext(patch.object(looks, "defaults", return_value={}))
        self.enterContext(patch.object(herdr, "api", self.api))
        self.w = Bridge(self.home / "state")
        self.addCleanup(self.w.ledger.close)
        self.w.io = lambda fn, *a, **kw: self.w.loop.run_in_executor(None, partial(fn, *a, **kw))
        self.w.history, self.w.folders = self.view, self.view.folders
        self.created = []
        self.creating = threading.Event()

    def api(self, method, *, before_send=None, **params):
        if method == "session.snapshot":
            return dict(snapshot=dict(panes=[], focused_workspace_id="w1"))
        self.assertEqual(method, "tab.create")
        self.creating.set()
        before_send()
        self.created.append(params["cwd"])
        self.assertEqual(params["cwd"], str(self.home))
        return dict(root_pane=dict(terminal_id="term_new", pane_id="w1:new"))

    async def resume(self):
        row, = (await self.view.page(dict(type="history.list", nonce="history1"), 1))["items"]
        self.assertFalse(row.get("gone"))
        return dict(kind="claude", resume=row["ref"])

    def launch(self, nonce, **params):
        return Action(self.w, action(dict(type="launch", nonce=nonce, **params))).execute()

    async def test_denied_stays_in_history(self):
        stat = os.stat

        def denied(path, *args, **kw):
            if path == str(self.cwd):
                raise PermissionError()
            return stat(path, *args, **kw)

        with patch.object(os, "stat", denied):
            request = await self.resume()
            result = await self.launch("closed_1", **request)
        self.assertEqual((result["status"], result["code"]), ("rejected", "denied"))
        self.assertEqual(self.created, [])

    async def test_closed_after_listing(self):
        request = await self.resume()
        stat = os.stat
        for i, (error, code) in enumerate(((PermissionError(), "denied"), (TimeoutError(), "waiting"),
                                           (FileNotFoundError(), "folder_gone"))):
            def unavailable(path, *args, **kw):
                if path == str(self.cwd):
                    raise error
                return stat(path, *args, **kw)

            with self.subTest(code=code), patch.object(os, "stat", unavailable):
                result = await self.launch(f"closed_{i}", **request)
                self.assertEqual((result["status"], result["code"]), ("rejected", code))
        self.assertEqual(self.created, [])

    async def test_stat_allowed_but_open_denied(self):
        request = await self.resume()
        original = os.open

        def denied(path, flags, *args, **kw):
            if path == str(self.cwd) and flags & os.O_DIRECTORY:
                raise PermissionError()
            return original(path, flags, *args, **kw)

        with patch.object(os, "open", denied):
            result = await self.launch("closed_1", **request)
        self.assertEqual((result["status"], result["code"]), ("rejected", "denied"))
        self.assertEqual(self.created, [])

    async def test_resume_does_not_follow_a_replacement(self):
        request = await self.resume()

        def move(method, **params):
            if method == "tab.create":
                self.cwd.rename(self.home / "old")
                self.cwd.mkdir()
            return self.api(method, **params)

        with patch.object(herdr, "api", move):
            reply = await self.launch("remount1", **request)
        self.assertEqual((reply["status"], reply["code"]), ("rejected", "changed"))
        self.assertEqual(self.created, [])

    async def blocked(self, request, *, scope=False, final=False):
        entered, release = threading.Event(), threading.Event()
        visits = []
        obj, name = (herdr, "startup_scope") if scope else (os, "stat")
        original = getattr(obj, name)

        def sleep(path, *args, **kw):
            if path == str(self.cwd) and (not final or self.creating.is_set()):
                visits.append(threading.current_thread())
                entered.set()
                release.wait(5)
                raise PermissionError()
            return original(path, *args, **kw)

        with patch.object(obj, name, sleep), patch.object(folders, "WAIT", 3 if final else 1.5):
            first = asyncio.create_task(self.launch("sleeping", **request))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                if not final:
                    # The gate and the shared @focused reference must both be free.
                    async with arbiter.hold(self.w, "term_other", try_only=True):
                        pass
                    other = await asyncio.wait_for(self.launch("local_now", kind="shell"), 1)
                    self.assertEqual(other["status"], "delivered")
                done, _ = await asyncio.wait([first], timeout=1 if final else 2)
                self.assertIn(first, done)
                reply = first.result()
                self.assertEqual((reply["status"], reply["code"]), ("rejected", "waiting"))
                second = await asyncio.wait_for(self.launch("sleeping2", **request), 1)
                self.assertEqual((second["status"], second["code"]), ("rejected", "waiting"))
                self.assertEqual(len(visits), 1)
                self.assertTrue(visits[0].daemon)
            finally:
                release.set()
                await first
        self.assertEqual(self.created, [] if final else [str(self.home)])

    async def test_resume_stat(self):
        await self.blocked(await self.resume())

    async def test_repository_walk(self):
        await self.blocked(await self.resume(), scope=True)

    async def test_browsed(self):
        ref = self.w.folders.reference(folders.Folder.at(str(self.cwd)))
        await self.blocked(dict(kind="shell", folder=ref))

    async def test_final_check_is_short(self):
        await self.blocked(await self.resume(), final=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
