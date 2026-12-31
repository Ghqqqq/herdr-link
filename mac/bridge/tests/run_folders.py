"""Folder picker over stdio, with a disposable Mac and a simulated Herdr."""
from contextlib import contextmanager
import os
from pathlib import Path
import runpy
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_worker import TID, eventually, fixture


def worker():
    import folders
    import run_worker

    home = Path.home()
    folders.VOLUMES = str(home / ".disks")
    scan = os.scandir
    open_directory = os.open

    def wait_for_access(path, flags, *args, **kwargs):
        if path == str(home / "permission") and flags & os.O_DIRECTORY:
            while not (home / ".allow").exists():
                time.sleep(.01)
        return open_directory(path, flags, *args, **kwargs)

    def scandir(path):
        if isinstance(path, int):
            info = os.fstat(path)
        else:
            info = os.stat(path)
        for name in ("sleep", "denied", "Desktop", "slow"):
            target = home / name
            if target.exists() and os.path.samestat(info, target.stat()):
                with (home / ".visits").open("a") as log:
                    print(name, file=log)
                if name == "sleep":
                    threading.Event().wait()
                if name == "slow":
                    time.sleep(.12)
                    break
                raise PermissionError()
        return scan(path)

    os.scandir = scandir
    os.open = wait_for_access
    sys.argv[1:] = ["--real-worker"]
    runpy.run_path(run_worker.__file__, run_name="__main__")


@contextmanager
def mac():
    popen = subprocess.Popen

    def start(args, **kwargs):
        if args[-1] == "--real-worker":
            args = [*args[:-2], __file__, "--folders"]
        return popen(args, **kwargs)

    with patch.object(subprocess, "Popen", start), fixture(real_worker=True, anywhere=True) as pair:
        yield pair


def page(phone, **fields):
    key = phone.issue("folders.list", **fields)
    return phone.get("folders.list", lambda m: m["nonce"] == key)


def child(reply, name):
    return next(item for item in reply["items"] if item["name"] == name)


def home(phone):
    return page(phone)["items"][0]["ref"]


class Browse(unittest.TestCase):
    def test_feature(self):
        with fixture(real_worker=True) as (phone, _):
            self.assertIn("folders.browse", phone.features)

    def test_places(self):
        with mac() as (phone, _):
            root = phone.base
            for name in ("Desktop", "Downloads", ".disks/Disk 10", ".disks/Disk 2", ".disks/.hidden"):
                (root / name).mkdir(parents=True)
            (root / ".disks/Boot").symlink_to(root)
            self.assertNotIn("documents", [item["place"] for item in page(phone)["items"]])
            (root / "Documents").mkdir()
            places = page(phone)
            self.assertNotIn("here", places)
            self.assertNotIn("up", places)
            self.assertEqual([item["place"] for item in places["items"]],
                             ["home", "desktop", "documents", "downloads", "volume", "volume"])
            self.assertEqual([item["name"] for item in places["items"]],
                             ["~", "Desktop", "Documents", "Downloads", "Disk 2", "Disk 10"])
            self.assertFalse((root / ".visits").exists())
            phone.act("folders.list", "rejected", "denied", ref=child(places, "Desktop")["ref"])

    def test_root_has_no_up(self):
        import folders
        with tempfile.TemporaryDirectory() as empty:
            info = os.stat(empty)
            root = folders.Folder.at("/", info)
            fd = os.open(empty, os.O_RDONLY | os.O_DIRECTORY)
            with patch.object(os, "open", return_value=fd), patch.object(os, "stat", return_value=info):
                self.assertEqual(root.children(), ([], None, False))
            self.assertEqual(folders.Folders(None).item(root)["name"], "/")

    def test_walk(self):
        with mac() as (phone, _):
            root = phone.base / "work"
            root.mkdir()
            names = ["api 2", "API 10", 'b "c"', "d\ne", "Zoo", "中文", "🌱"]
            for name in [*names, ".private", "Viewer.app", "Album.photoslibrary", "Book.pages",
                         "Code.xcodeproj", "More.bundle", "Other.rtfd", "invisible"]:
                (root / name).mkdir()
            os.chflags(root / "invisible", stat.UF_HIDDEN)
            (root / "note").write_text("ordinary file")
            (root / "api 2/.git").mkdir()
            (root / "Zoo/.git").touch()
            (root / "link").symlink_to("api 2")
            (root / "loop").symlink_to("loop")
            (root / "missing").symlink_to("absent")
            (root / "viewer").symlink_to("Viewer.app")
            top = page(phone, ref=home(phone))
            work = child(top, "work")
            view = page(phone, ref=work["ref"])
            self.assertEqual(view["here"], work)
            self.assertEqual(view["up"], top["here"])
            self.assertEqual([i["name"] for i in view["items"]], names[:4] + ["link"] + names[4:])
            self.assertEqual([i["name"] for i in view["items"] if i.get("repo")], ["api 2", "link", "Zoo"])
            for name in names + ["link"]:
                row = child(view, name)
                self.assertEqual(row["path"], "~/work/" + name)
                inside = page(phone, ref=row["ref"])
                self.assertEqual(inside["here"]["path"], row["path"])
                self.assertEqual(inside["up"], work)
                self.assertEqual(inside["items"], [])
            self.assertEqual(page(phone, ref=view["up"]["ref"])["here"], top["here"])
            self.assertNotIn("more", view)

    def test_vanished_and_replaced(self):
        with mac() as (phone, server):
            folder = phone.base / "garden"
            folder.mkdir()
            ref = child(page(phone, ref=home(phone)), folder.name)["ref"]
            folder.rename(phone.base / "old")
            phone.act("folders.list", "rejected", "folder_gone", ref=ref)
            folder.mkdir()
            phone.act("folders.list", "rejected", "folder_gone", ref=ref)
            phone.act("folders.make", "rejected", "folder_gone", ref=ref, name="apple")
            phone.act("launch", "rejected", "folder_gone", kind="shell", folder=ref)
            self.assertFalse(server.effects)
            self.assertFalse(list(folder.iterdir()))
            self.assertNotEqual(child(page(phone, ref=home(phone)), folder.name)["ref"], ref)
            phone.act("folders.list", "rejected", "gone", ref="f_absent")
            phone.act("folders.make", "rejected", "gone", ref="f_absent", name="apple")

    def test_path_survives_worker(self):
        with mac() as (phone, _):
            (phone.base / "one").mkdir()
            row = child(page(phone, ref=home(phone)), "one")
            phone.finish()
            (phone.base / "two").mkdir()
            phone.start()
            phone.act("folders.list", "rejected", "gone", ref=row["ref"])
            phone.act("folders.list", "rejected", "folder_gone", path="~/two")
            again = page(phone, path=row["path"])
            self.assertNotEqual(again["here"]["ref"], row["ref"])
            self.assertEqual(again["here"]["path"], "~/one")
            self.assertEqual(again["up"]["path"], "~")
            phone.act("folders.list", "rejected", "invalid", path="~/one", ref=again["here"]["ref"])
            (phone.base / "one").rename(phone.base / "old")
            phone.act("folders.list", "rejected", "folder_gone", path="~/one")

    def test_folder_from_a_card_or_history(self):
        from run_history import record

        with mac() as (phone, server):
            project = phone.base / "card"
            project.mkdir()
            old = phone.base / "recent"
            old.mkdir()
            record(phone.base, "claude", old)
            server.panes[TID]["cwd"] = str(project)
            server.event(tid=TID)
            card = phone.wait_card(path="~/card")
            key = phone.issue("folders")
            row, = phone.get("folders", lambda m: m["nonce"] == key)["items"]
            self.assertEqual(page(phone, ref=row["ref"])["here"]["path"], "~/recent")
            self.assertEqual(page(phone, path=card["path"])["here"]["path"], "~/card")
            phone.finish()
            server.panes[TID]["cwd"] = str(phone.base)
            phone.start()
            for item in (card, row):
                self.assertEqual(page(phone, path=item["path"])["here"]["path"], item["path"])

    def test_card_crumbs(self):
        with mac() as (phone, server):
            for name in ("work/atlas", "wor", "other", ".settings/tool", ".sibling"):
                (phone.base / name).mkdir(parents=True)
            server.panes[TID]["cwd"] = str(phone.base / "work/atlas")
            server.event(tid=TID)
            phone.wait_card(path="~/work/atlas")
            phone.act("folders.list", "rejected", "folder_gone", path="~/other")
            phone.act("folders.list", "rejected", "folder_gone", path="~/wor")
            self.assertEqual(page(phone, path="~/work")["here"]["path"], "~/work")
            server.panes[TID]["cwd"] = str(phone.base / ".settings/tool")
            server.event(tid=TID)
            phone.wait_card(path="~/.settings/tool")
            self.assertEqual(page(phone, path="~/.settings")["here"]["path"], "~/.settings")
            phone.act("folders.list", "rejected", "folder_gone", path="~/.sibling")
            top = page(phone, path="~")
            self.assertEqual(top["here"]["path"], "~")
            self.assertFalse(any(i["name"].startswith(".") for i in top["items"]))

    def test_persisted_crumbs_and_redaction(self):
        from run_history import record

        with mac() as (phone, _):
            deep = phone.base / "work/books/atlas"
            deep.mkdir(parents=True)
            record(phone.base, "claude", deep)
            key = phone.issue("folders")
            row, = phone.get("folders", lambda m: m["nonce"] == key)["items"]
            phone.act("folders.make", ref=row["ref"], name="maps")
            phone.finish()
            phone.start()
            self.assertEqual(page(phone, path="~/work")["here"]["path"], "~/work")
            (phone.base / "part[已隐藏]").mkdir()
            top = page(phone, path="~")
            masked = child(top, "part[已隐藏]")
            phone.act("folders.list", "rejected", "folder_gone", path=masked["path"])

    def test_crumbs_from_previous_cards_and_history(self):
        from run_history import record

        with mac() as (phone, server):
            card = phone.base / "work/atlas"
            old = phone.base / "notes/garden"
            card.mkdir(parents=True)
            old.mkdir(parents=True)
            server.panes[TID]["cwd"] = str(card)
            server.event(tid=TID)
            phone.wait_card(path="~/work/atlas")
            record(phone.base, "claude", old)
            key = phone.issue("history.list")
            item, = phone.get("history", lambda m: m["nonce"] == key)["items"]
            self.assertEqual(item["path"], "~/notes/garden")
            phone.finish()
            server.panes[TID]["cwd"] = str(phone.base)
            phone.start()
            for label in ("~/work", "~/notes"):
                self.assertEqual(page(phone, path=label)["here"]["path"], label)

    def test_absolute_crumbs(self):
        with tempfile.TemporaryDirectory() as outside, mac() as (phone, server):
            root = Path(outside).resolve()
            project = root / "Disk" / "work" / "atlas"
            project.mkdir(parents=True)
            server.panes[TID]["cwd"] = str(project)
            server.event(tid=TID)
            phone.wait_card(path=str(project))
            for parent in (root / "Disk", root):
                self.assertEqual(page(phone, path=str(parent))["here"]["path"], str(parent))

    def test_path_finds_replacement_but_ref_does_not(self):
        with mac() as (phone, _):
            project = phone.base / "garden"
            project.mkdir()
            row = child(page(phone, ref=home(phone)), "garden")
            project.rename(phone.base / "previous")
            (project / "new").mkdir(parents=True)
            phone.act("folders.list", "rejected", "folder_gone", ref=row["ref"])
            phone.finish()
            with sqlite3.connect(phone.base / phone.state / "ledger.db") as db:
                db.execute("CREATE TABLE IF NOT EXISTS folder_paths (path BLOB PRIMARY KEY, dev TEXT, ino TEXT)")
            db.close()
            phone.start()
            current = page(phone, path=row["path"])
            self.assertEqual([item["name"] for item in current["items"]], ["new"])
            self.assertNotEqual(current["here"]["ref"], row["ref"])

    def test_limit_and_order(self):
        with mac() as (phone, _):
            root = phone.base / "big"
            root.mkdir()
            for i in reversed(range(2000)):
                (root / f"part {i}").mkdir()
            view = page(phone, ref=child(page(phone, ref=home(phone)), "big")["ref"])
            self.assertTrue(view["more"])
            self.assertEqual([item["name"] for item in view["items"]], [f"part {i}" for i in range(500)])

    def test_overlapping_page_requests_share_one_read(self):
        with mac() as (phone, _):
            (phone.base / "slow").mkdir()
            ref = child(page(phone, ref=home(phone)), "slow")["ref"]
            keys = {phone.issue("folders.list", ref=ref) for _ in range(2)}
            replies = [phone.get("folders.list", lambda m: m["nonce"] in keys) for _ in range(2)]
            self.assertEqual({r["nonce"] for r in replies}, keys)
            self.assertEqual((phone.base / ".visits").read_text().splitlines(), ["slow"])

    def test_oldest_unused_reference_goes(self):
        import folders
        browser = folders.Folders(None)
        refs = [browser.reference(folders.Folder(f"/item{i}", 1, i)) for i in range(folders.LIMIT)]
        self.assertEqual(browser.lookup(refs[0]).number, 0)
        browser.reference(folders.Folder("/another", 1, folders.LIMIT))
        self.assertEqual(len(browser.refs), folders.LIMIT)
        self.assertEqual(len(browser.keys), folders.LIMIT)
        self.assertEqual(browser.lookup(refs[0]).number, 0)
        with self.assertRaisesRegex(folders.Reject, "gone"):
            browser.lookup(refs[1])

    def test_first_page_time(self):
        with mac() as (phone, _):
            root = phone.base / "projects"
            root.mkdir()
            for i in range(500):
                (root / f"project-{i}").mkdir()
            ref = child(page(phone, ref=home(phone)), "projects")["ref"]
            start = time.perf_counter()
            reply = page(phone, ref=ref)
            cost = (time.perf_counter() - start) * 1000
            print(f"first 500 over stdio: {cost:.2f} ms", flush=True)
            self.assertEqual(len(reply["items"]), 500)
            self.assertFalse(reply.get("more"))
            self.assertLess(cost, 50)

    def test_hang(self):
        with mac() as (phone, _):
            for name in ("sleep", "awake", "denied"):
                (phone.base / name).mkdir()
            (phone.base / "alias").symlink_to("sleep")
            log = phone.base / ".visits"
            places = page(phone, ref=home(phone))
            ref = child(places, "sleep")["ref"]
            started = time.monotonic()
            first = phone.issue("folders.list", ref=ref)
            eventually(log.exists)
            self.assertEqual(page(phone, ref=child(places, "awake")["ref"])["items"], [])
            phone.act("folders.list", "rejected", "denied", ref=child(places, "denied")["ref"])
            phone.send("inbox.refresh", nonce="pull_now")
            phone.get("inbox", lambda m: m.get("nonce") == "pull_now")
            phone.act("rename", title="spring")
            self.assertLess(time.monotonic() - started, 3)
            phone.outcome(first, "rejected", "waiting", timeout=5)
            self.assertGreaterEqual(time.monotonic() - started, 3.9)
            self.assertLess(time.monotonic() - started, 5)
            for name in ("sleep", "alias"):
                phone.act("folders.list", "rejected", "waiting", ref=child(places, name)["ref"])
            self.assertEqual(log.read_text().splitlines().count("sleep"), 1)
            before = time.monotonic()
        self.assertLess(time.monotonic() - before, 2)


class Recent(unittest.IsolatedAsyncioTestCase):
    async def check_blocked(self, cold):
        from run_history import Listing, user

        Listing.setUp(self)
        for i, name in enumerate(("first", "closed", "last", "sleep")):
            folder = self.home / name
            folder.mkdir()
            file = Listing.claude(self, name, user(name, folder, "garden"))
            os.utime(file, (i + 1, i + 1))
        stat_path = os.stat
        release = threading.Event()
        visits = []

        def slow(path, *args, **kwargs):
            if path == str(self.home / "sleep"):
                visits.append(threading.current_thread())
                release.wait()
            if path == str(self.home / "closed"):
                raise PermissionError()
            return stat_path(path, *args, **kwargs)

        request = dict(type="folders", nonce="recent_1")
        if not cold:
            await self.view.page(request, 1)
        try:
            with patch.object(os, "stat", slow):
                for i in range(2):
                    before = time.monotonic()
                    reply = await self.view.page(dict(request, nonce=f"recent_{i}"), 1)
                    self.assertLess(time.monotonic() - before, 2)
                    self.assertEqual([r["name"] for r in reply["items"]], ["last", "first"])
                    self.assertEqual(len(visits), 1)
                    self.assertTrue(visits[0].daemon)
                    self.assertEqual(sum(t.name == "folder" for t in threading.enumerate()), 1)
        finally:
            release.set()
            await self.view.task

    async def test_blocked_stat(self):
        await self.check_blocked(False)

    async def test_blocked_on_cold_scan(self):
        await self.check_blocked(True)


class Make(unittest.TestCase):
    def test_permission_after_timeout_does_not_create(self):
        with mac() as (phone, _):
            root = phone.base / "permission"
            root.mkdir()
            ref = child(page(phone, ref=home(phone)), root.name)["ref"]
            key = phone.issue("folders.make", ref=ref, name="late")
            phone.act("folders.make", "pending", ref=ref, name="late", nonce=key)
            phone.outcome(key, "rejected", "waiting", timeout=5)
            (phone.base / ".allow").touch()
            time.sleep(.1)
            self.assertEqual(page(phone, ref=ref)["items"], [])
            phone.act("folders.make", "rejected", "waiting", ref=ref, name="late", nonce=key)
            self.assertFalse((root / "late").exists())

    def test_make_and_replay(self):
        with mac() as (phone, _):
            ref = home(phone)
            name = '花 "seed" 🌱'
            request = dict(ref=ref, name="  " + name + " ", nonce="make_once")
            made = phone.act("folders.make", **request)
            item = made["folder"]
            self.assertEqual(item["name"], name)
            self.assertEqual(item["path"], "~/" + name)
            self.assertTrue((phone.base / name).is_dir())
            self.assertEqual(page(phone, ref=item["ref"])["here"], item)
            phone.act("launch", kind="shell", folder=item["ref"])
            self.assertEqual(phone.act("folders.make", **request), made)
            phone.act("folders.make", "rejected", "mismatch", **dict(request, name="other"))
            old = phone.act("folders.make", "rejected", "exists", ref=ref, name=name)
            self.assertEqual(old["folder"], item)
            phone.finish()
            phone.start()
            replay = phone.act("folders.make", **request)
            self.assertEqual(replay["folder"]["path"], item["path"])
            self.assertEqual(page(phone, ref=replay["folder"]["ref"])["here"], replay["folder"])
            phone.send("outcome", nonces=[request["nonce"]])
            self.assertEqual(phone.outcome(request["nonce"]), replay)
            (phone.base / name).rename(phone.base / "moved")
            phone.act("folders.make", **request)
            self.assertFalse((phone.base / name).exists())

    def test_name_and_no_rights(self):
        with mac() as (phone, _):
            root = phone.base / "project"
            root.mkdir()
            ref = child(page(phone, ref=home(phone)), root.name)["ref"]
            for name in ("", "   ", " .dot", ".", "..", "a/b", "a:b", "a\nb", "a\x7fb", "\tend",
                         "🌱" * 64, "x" * 256, None, 123):
                phone.act("folders.make", "rejected", "invalid", ref=ref, name=name)
            self.assertFalse(list(root.iterdir()))
            phone.act("folders.make", ref=ref, name="x" * 255)
            (root / "file").write_text("keep")
            reply = phone.act("folders.make", "rejected", "exists", ref=ref, name="file")
            self.assertNotIn("folder", reply)
            self.assertEqual((root / "file").read_text(), "keep")
            root.chmod(0o555)
            try:
                phone.act("folders.make", "rejected", "denied", ref=ref, name="no")
            finally:
                root.chmod(0o755)
            self.assertFalse((root / "no").exists())


class Launch(unittest.TestCase):
    def test_history_ref_does_not_follow_replacement(self):
        from run_history import record

        with fixture(real_worker=True, anywhere=True) as (phone, server):
            project = phone.base / "garden"
            project.mkdir()
            record(phone.base, "claude", project)
            key = phone.issue("folders")
            row, = phone.get("folders", lambda m: m["nonce"] == key)["items"]
            project.rename(phone.base / "moved")
            project.mkdir()
            phone.act("launch", "rejected", "folder_gone", folder=row["ref"], kind="shell")
            self.assertFalse(server.effects)

    def test_new_location(self):
        for kind in ("codex", "claude", "agy", "shell"):
            with self.subTest(kind=kind), mac() as (phone, server):
                folder = phone.base / 'new "项目"'
                folder.mkdir()
                ref = child(page(phone, ref=home(phone)), folder.name)["ref"]
                phone.act("launch", kind=kind, folder=ref, access="full" if kind == "codex" else "ask")
                self.assertEqual(server.effects[0][0], "tab.create")
                self.assertEqual(server.effects[0][1]["cwd"], str(folder))
                if kind == "shell":
                    self.assertEqual(len(server.effects), 1)
                else:
                    self.assertEqual(server.effects[1][0], "agent.start")
                    self.assertEqual(server.effects[1][1]["kind"], kind)


if __name__ == "__main__":
    if sys.argv[1:] == ["--folders"]:
        worker()
    else:
        unittest.main(verbosity=2)
