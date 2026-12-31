"""Phone file storage and guarded editor integration. Only temporary homes."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import files
import herdr
import prompts
import run_worker as lab
from daily_cases import ClockedSend, editor as field
from wire import Reject, action, now


def key():
    return "f_" + secrets.token_hex(16)


def put_request(name="截图.JPG", size=1):
    return dict(type="file.put", nonce=secrets.token_hex(8), token=key(),
                name=name, size=size, kind="image/jpeg", conn=1)


def write_file(ready, size=1):
    path = Path(ready["dir"]) / ready["name"]
    with path.open("xb") as out:
        out.truncate(size)
    path.chmod(0o600)
    st = path.lstat()
    return path, dict(type="file.finish", conn=1, token=ready["token"],
                      code="", dev=st.st_dev, ino=st.st_ino)


class Storage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "link-files"
        self.store = files.Files(None)
        self.store.device = "one"
        self.store.root = self.root
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.store.run(self.db, lambda: None)

    def transfer(self, m):
        return self.store.transfer(m["token"], m, dict(type="file.error", code="failed"))

    def upload(self, size=1):
        ready = self.transfer(put_request(size=size))
        path, done = write_file(ready, size)
        self.assertEqual(self.transfer(done), {"type": "file.done", "token": ready["token"]})
        return path, ready["token"]

    def test_names(self):
        names = set()
        for raw in ("..", "...a/B\\C:中\x00\n\u202e\".JpG", "中文" * 300 + ".PNG",
                    "𐐷" * 12000 + ".JPEG", "e\u0301ت中🎉.TXT", ".hidden", "a." + "𐐷" * 100):
            for _ in range(2):
                name = files.safe_name(raw)
                self.assertTrue(name.isprintable() and not name.startswith("."))
                self.assertFalse(set('/\\:"\x00') & set(name))
                self.assertLessEqual(len(name), 80)
                self.assertLessEqual(len(name.encode()), 255)
                self.assertNotIn(name, names)
                names.add(name)
        name = files.safe_name("../A/我爱北京（圖）.JPG")
        self.assertIn("我爱北京", name)
        self.assertTrue(name.endswith(".jpg"))
        path, _ = self.upload()
        other, _ = self.upload()
        self.assertNotEqual(path, other)
        for d in (self.root, path.parent):
            self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)

    def test_cleanup_provenance(self):
        old, _ = self.upload()
        edited, _ = self.upload()
        swapped, _ = self.upload()
        linked, _ = self.upload()
        edited.write_bytes(b"user data")
        swapped.rename(swapped.with_suffix(".keep"))
        swapped.write_bytes(b"x")
        swapped.chmod(0o600)
        linked.unlink()
        linked.symlink_to(old)
        unknown = old.with_name("stranger.jpg")
        unknown.touch()
        os.utime(unknown, (1, 1))
        other = self.root / "2000-01-01"
        other.mkdir(mode=0o700)
        self.store.clean(now() + 13 * files.DAY)
        self.assertTrue(old.exists())
        self.store.clean(now() + 15 * files.DAY)
        self.assertFalse(old.exists())
        self.assertTrue(linked.is_symlink() and edited.exists() and swapped.exists() and unknown.exists())
        self.assertTrue(other.is_dir() and old.parent.is_dir())
        for name in old.parent.iterdir():
            name.unlink()
        self.store.clean(now() + 16 * files.DAY)
        self.assertFalse(old.parent.exists())
        self.assertTrue(other.is_dir())

    def staged(self, tail):
        ready = self.transfer(put_request(size=8))
        token = ready["token"]
        path = Path(ready["dir"]) / (".put-" + files.digest(token).hex())
        path.touch(mode=0o600)
        for proof, data in ((b"abcd", b"abcd"), (b"abcdefgh", tail)):
            st = path.stat()
            reply = self.transfer(dict(type="file.finish", conn=1, token=token, code="stage",
                                       dev=st.st_dev, ino=st.st_ino, modified=st.st_mtime_ns,
                                       changed=st.st_ctime_ns, upto=len(proof),
                                       sha256=hashlib.sha256(proof).hexdigest()))
            self.assertEqual(reply["type"], "file.ready")
            with path.open("ab") as out:
                out.write(data)
        return path, files.digest(token)

    def test_torn_write_rechecked(self):
        path, token = self.staged(b"ef")
        row = "SELECT size,upto,proof FROM attachment_puts WHERE token=?"
        for day in (13, 15, 17):
            self.store.daily(now() + day * files.DAY)
            self.assertEqual(path.read_bytes(), b"abcdef")
            self.assertEqual(self.db.execute(row, (token,)).fetchone(),
                             (4, 8, hashlib.sha256(b"abcdefgh").digest()))
        with path.open("ab") as out:
            out.write(b"gh")
        self.store.daily(now() + 19 * files.DAY)
        self.assertFalse(path.exists())
        self.assertIsNone(self.db.execute(row, (token,)).fetchone())

    def test_interrupted_rollback(self):
        for edit in (False, True):
            path, token = self.staged(b"efgh")
            box = path.parent / (".discard-" + token.hex()[:32])
            box.mkdir(mode=0o700)
            moved = path.rename(box / token.hex()[32:])
            if edit:
                moved.write_bytes(b"useredit")
            self.store.clean(now() + 15 * files.DAY)
            pending = self.db.execute("SELECT 1 FROM attachment_puts WHERE token=?", (token,)).fetchone()
            self.assertEqual(bool(pending), edit)
            if edit:
                self.assertEqual(moved.read_bytes(), b"useredit")
            else:
                self.assertFalse(box.exists())

    def test_replacement_at_delete(self):
        remove = os.unlink
        for upload in (lambda: self.staged(b"efgh"), self.upload):
            path, _ = upload()
            with self.subTest(name=path.name):
                def replace(name, *, dir_fd):
                    # The last check has passed. Reuse the original name now.
                    if path.exists():
                        path.rename(path.with_suffix(".saved"))
                    path.write_bytes(b"foreign")
                    remove(name, dir_fd=dir_fd)

                with patch.object(os, "unlink", replace):
                    self.store.clean(now() + 15 * files.DAY)
                self.assertTrue(path.exists())
                self.assertEqual(path.read_bytes(), b"foreign")

    def test_recheck_moved_file(self):
        move = files.move_exclusive
        for case in ("replaced", "edited", "occupied"):
            with self.subTest(case=case):
                path, _ = self.staged(b"efgh")
                original = path.stat()

                def swap(src, name, dst, target):
                    if name != path.name:
                        return move(src, name, dst, target)
                    if case == "replaced":
                        path.rename(path.with_suffix(".saved"))
                    path.write_bytes(b"abcdefgh" if case == "replaced" else b"useredit")
                    path.chmod(0o600)
                    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
                    move(src, name, dst, target)
                    if case == "occupied":
                        path.write_bytes(b"new arrival")

                with patch.object(files, "move_exclusive", swap):
                    self.store.clean(now() + 15 * files.DAY)
                if case == "occupied":
                    self.assertEqual(path.read_bytes(), b"new arrival")
                    saved, = path.parent.glob(".discard-*/*")
                    self.assertEqual(saved.read_bytes(), b"useredit")
                elif case == "edited":
                    self.assertEqual(path.read_bytes(), b"useredit")
                else:
                    self.assertNotEqual(path.stat().st_ino, original.st_ino)
                    self.assertEqual(path.read_bytes(), b"abcdefgh")

    def test_interrupted_uploads(self):
        # Commit each next prefix before the host writes it. Interrupt on
        # either side of a write, at rename and before the final commit.
        db = sqlite3.connect(self.root.parent / "ledger.db")
        self.store.run(db, lambda: None)
        self.addCleanup(db.close)
        owned, keep = [], []
        for step in ("created", "before", "partial", "written", "renamed", "commit",
                     "replaced", "edited", "shorter", "linked"):
            ready = self.transfer(put_request(size=8))
            token = ready["token"]
            path = Path(ready["dir"]) / (".put-" + files.digest(token).hex())
            path.touch(mode=0o600)
            st = path.stat()
            m = dict(type="file.finish", conn=1, token=token, dev=st.st_dev, ino=st.st_ino)

            def stage(data):
                current = path.stat()
                proof = dict(m, code="stage", upto=len(data), sha256=hashlib.sha256(data).hexdigest(),
                             modified=current.st_mtime_ns, changed=current.st_ctime_ns)
                self.assertEqual(self.transfer(proof)["type"], "file.ready")

            stage(b"")
            if step != "created":
                stage(b"abcd")
                if step != "before":
                    path.write_bytes(b"abcd")
                    stage(b"abcdefgh")
                    if step != "partial":
                        with path.open("ab") as f:
                            f.write(b"efgh")
            if step in ("renamed", "commit", "replaced", "edited"):
                path = path.rename(path.with_name(ready["name"]))
            if step == "commit":
                db.execute("CREATE TRIGGER fail BEFORE INSERT ON attachments BEGIN SELECT RAISE(ABORT, 'test'); END")
                st = path.stat()
                with self.assertRaises(sqlite3.IntegrityError):
                    self.transfer(dict(m, code="", modified=st.st_mtime_ns, changed=st.st_ctime_ns))
            if step == "replaced":
                keep.append(path.rename(path.with_suffix(".saved")))
                path.write_bytes(b"abcdefgh")
                path.chmod(0o600)
            if step == "edited":
                path.write_bytes(b"useredit")
                os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            if step == "shorter":
                path.write_bytes(b"abcd")
            if step == "linked":
                keep.append(path.rename(path.with_suffix(".link")))
                path.symlink_to(keep[-1])
            (keep if step in ("replaced", "edited", "shorter", "linked") else owned).append(path)
        foreign = path.with_name(".put-" + "0" * 64)
        foreign.write_bytes(b"not ours")
        keep.append(foreign)
        db.close()
        db = sqlite3.connect(self.root.parent / "ledger.db")
        self.addCleanup(db.close)
        self.store = files.Files(None)
        self.store.device, self.store.root = "one", self.root
        self.store.run(db, self.store.daily, now() + 13 * files.DAY)
        self.assertTrue(all(p.exists() for p in owned + keep))
        self.store.daily(now() + 15 * files.DAY)
        self.assertFalse(any(p.exists() for p in owned))
        self.assertTrue(all(p.exists() for p in keep))
        with files.folder(self.root) as root:
            self.assertEqual(self.store.total(root), sum(p.stat().st_size for p in keep if not p.is_symlink()))

    def test_no_links_or_overwrite(self):
        target = self.root.parent / "foreign"
        target.mkdir(mode=0o700)
        self.root.symlink_to(target)
        with self.assertRaises(OSError):
            self.transfer(put_request())
        self.assertFalse(list(target.iterdir()))
        self.root.unlink()
        path, k = self.upload()
        path.parent.rename(target / "moved")
        path.parent.symlink_to(target / "moved")
        with self.assertRaisesRegex(Reject, "gone"):
            self.store.claim([k], "operation")
        self.store.clean(now() + 15 * files.DAY)
        self.assertTrue(path.exists())
        self.assertTrue(path.parent.is_symlink())

    def test_limits_atomic_and_device(self):
        m = put_request(size=files.FILE_LIMIT + 1)
        self.assertEqual(self.transfer(m)["code"], "too_large")
        keys = [self.upload(files.FILE_LIMIT)[1] for _ in range(8)]
        keys.append(self.upload()[1])
        with self.assertRaisesRegex(Reject, "full"):
            self.store.claim(keys, "all")
        self.store.device = "two"
        with self.assertRaisesRegex(Reject, "gone"):
            self.store.claim(keys[:1], "wrong")
        self.store.device = "one"
        self.assertEqual(len(self.store.claim(keys[:8], "ok")), 8)
        # A held message whose worker ended while it took them comes again under its own name.
        self.assertEqual(len(self.store.claim(keys[:8], "ok")), 8)
        with self.assertRaisesRegex(Reject, "gone"):
            self.store.claim(keys[:1], "again")
        with patch.object(files, "now", return_value=now() + files.DAY):
            with self.assertRaisesRegex(Reject, "expired"):
                self.store.claim(keys[-1:], "late")

    def test_wire(self):
        m = dict(type="send", id=lab.TID, nonce="abcdefgh", key="abc", agent="claude",
                 text="", mode="submit", madeAt=now())
        k = key()
        self.assertEqual(action(dict(m, files=[k]))["files"], [k])
        for bad in (None, k, [], [k, k], [None], ["../a"], [key() for _ in range(11)]):
            with self.assertRaises(Reject):
                action(dict(m, files=bad))
        with self.assertRaises(Reject):
            action(dict(m, agent="shell", files=[k]))
        with self.assertRaises(Reject):
            action(dict(m, text="a\x01b", files=[k]))

    def test_daily_sweep_and_substitution(self):
        path, k = self.upload()
        at = now() + 14 * files.DAY - 10_000
        self.assertEqual(self.store.daily(at), at + files.DAY)
        self.assertEqual(self.store.daily(at + 20_000), at + files.DAY)
        self.assertTrue(path.exists())
        self.store.daily(at + files.DAY)
        self.assertFalse(path.parent.exists())
        path, k = self.upload()
        path.unlink()
        path.symlink_to(self.root)
        with self.assertRaisesRegex(Reject, "gone"):
            self.store.claim([k], "wrong-file")


def captured(agent, case):
    # The actual 148-column editor and status rows, with transcript removed
    # and local filenames and conversation titles replaced for the fixtures.
    raw = (HERE / "file_screens" / f"{agent}-{case}.ansi").read_text()
    if agent == "codex":
        raw = prompts.unfill(raw)
    return prompts.Screen(herdr.parser_text(raw), raw, 148, 43, False)


class Captures(unittest.TestCase):
    def test_image_serials_and_separators(self):
        for agent, first, pair, caption, mixed in (("claude", 8, 9, 11, 13), ("codex", 1, 1, 1, 1)):
            for case, prefix, part, picture, expected in (
                ("one", "", '"/tmp/图 一.png"', True, f"[Image #{first}]"),
                ("two", f"[Image #{pair}]", '"/tmp/图二.jpg"', True,
                 f"[Image #{pair}] [Image #{pair+1}]"),
                ("two-text", f"[Image #{caption}] [Image #{caption+1}]", "两张图什么颜色", False,
                 f"[Image #{caption}] [Image #{caption+1}] 两张图什么颜色"),
                ("mix", f'[Image #{mixed}] "/tmp/demo files/说明.txt"', "看看这两个", False,
                 f'[Image #{mixed}] "/tmp/demo files/说明.txt" 看看这两个')):
                with self.subTest(agent=agent, case=case):
                    view = captured(agent, case)
                    self.assertEqual(prompts.composer(agent, view), expected)
                    self.assertTrue(prompts.holds(agent, view, expected))
                    editor = files.Editor(agent, prefix)
                    editor.expect(part, picture)
                    editor(dict(kind=agent), view)
                    editor(dict(kind=agent), view)  # another guard look, same step
                    self.assertEqual(editor.visible, expected)
                    editor.expect('"/tmp/missing.png"', True)
                    with self.assertRaises(Reject):
                        editor(dict(kind=agent), view)

    def test_repeated_look_cannot_replace_a_chip(self):
        for agent in ("claude", "codex"):
            view = captured(agent, "one")
            editor = files.Editor(agent)
            editor.expect('"/tmp/图 一.png"', True)
            editor(dict(kind=agent), view)
            raw = view.ansi.replace("[Image #", "[Image #9")
            changed = prompts.Screen(herdr.parser_text(raw), raw, 148, 43, False)
            with self.assertRaises(Reject):
                editor(dict(kind=agent), changed)

    def test_media_is_separate_from_agy_text(self):
        for case, count, value in (("one", 1, ""), ("two", 3, ""), ("two-text", 5, "两张图什么颜色"),
                                   ("mix", 6, '"/tmp/demo files/说明.txt" 看看这两个')):
            with self.subTest(case=case):
                view = captured("agy", case)
                self.assertEqual(prompts.agy_media(view), count)
                self.assertEqual(prompts.composer("agy", view), value)
                self.assertEqual(prompts.draft("agy", view), f"已附加 {count} 个文件" + ("\n" + value if value else ""))
                plain = prompts.Screen(view.text, "", 148, 43, False)
                self.assertEqual(prompts.agy_media(plain), count)
                self.assertEqual(prompts.composer("agy", plain), value)
                if value:
                    self.assertTrue(prompts.holds("agy", plain, value))
                editor = files.Editor("agy")
                editor.media = count - int(not value)
                editor.expect(value or '"/tmp/图 一.png"', not value)
                editor(dict(kind="agy"), view)
                editor(dict(kind="agy"), view)
                editor.media += 1
                with self.assertRaises(Reject):
                    editor(dict(kind="agy"), view)
        editor = files.Editor("agy")
        editor.expect('"/tmp/image.png"', True)
        with self.assertRaises(Reject):  # recording has three, not one
            editor(dict(kind="agy"), captured("agy", "two"))
        view = captured("agy", "one")
        raw = view.ansi.replace("to expand)\x1b[0m", "to expand)\x1b[0m\nold transcript")
        view = prompts.Screen(herdr.parser_text(raw), raw, 148, 43, False)
        self.assertEqual(prompts.agy_media(view), 0)


class Server(lab.Server):
    """Actual prompt recognisers read this stand-in's ANSI composer."""
    real_worker = True
    fault = None
    media = 0

    def reply(self, method, params):
        tid = next((k for k, p in self.panes.items() if p["pane_id"] == params.get("pane_id")), None)
        old = self.drafts.get(tid, "")
        result = super().reply(method, params)
        if tid is None or tid == lab.SHELL:
            return result
        agent = self.panes[tid]["agent"]
        if method == "pane.read":
            draft = self.drafts.get(tid, "").replace("\n", "\n  ")
            rule = "─" * 240
            mark = dict(claude="❯ ", codex="› ", agy="> ")[agent]
            cursor = "\x1b[7m \x1b[0m" if agent == "claude" else ""
            foot = "? for shortcuts" if agent != "agy" else (
                "" if draft else "? for shortcuts  ") + "auto · Gemini Neon · high"
            if draft.endswith("[Pasted text #1]"):
                foot = "paste again to expand"
            media = f"  ▸ 📎 {self.media} media attached  (ctrl+o to expand)\n" if self.media else ""
            result["read"]["text"] = f"history\n\n\n\n\n{media}{rule}\n{mark}\x1b[1m{draft}\x1b[0m{cursor}\n{rule}\n  {foot}"
        elif method == "pane.send_text":
            part = params["text"][6:-6]
            if part.endswith(('.jpg"', '.png"')) and part.startswith('"/') and self.fault != "literal":
                if agent == "agy":
                    self.media += 2 if self.fault == "jump" else 1
                    part = ""
                else:
                    part = f"[Image #{old.count('[Image #')+1}]"
            if agent == "claude" and len(part) > 800:
                part = "[Pasted text #1]"
            if self.fault == "drop" or self.fault == "partial" and old:
                part = ""
            if self.fault == "replace" and old:
                old = ""
            if self.fault == "change":
                self.foreground[tid] = "zsh"
            self.drafts[tid] = old + (" " if part and old.endswith("]") else "") + part
            if self.fault == "lost_paste":
                return None
        elif method == "pane.send_keys" and params["keys"] == ["enter"] and self.fault == "lost_enter":
            self.drafts[tid] = old  # even if the old editor is still visible
            return None
        elif method == "pane.send_keys" and params["keys"] in (["ctrl+u"], ["ctrl+c"]):
            self.drafts.pop(tid, None)
        elif method == "pane.send_keys" and params["keys"] == ["esc"] and self.fault != "stuck":
            self.media = 0
        return result


@contextmanager
def phone(agent="claude"):
    original = subprocess.Popen

    def start(*args, **kwargs):
        if "env" in kwargs:
            kwargs["env"]["HERDR_LINK_PHONE"] = "paired-device"
        return original(*args, **kwargs)

    with patch.object(lab, "Server", Server), patch.object(subprocess, "Popen", start):
        with lab.fixture(panes={lab.TID: lab.pane(lab.TID, agent), lab.SHELL: lab.pane(lab.SHELL, None)}) as pair:
            yield pair


def upload(client, name="图.JPG", kind="image/jpeg"):
    request = dict(put_request(name), kind=kind)
    del request["conn"]
    client.send(request.pop("type"), **request)
    ready = client.get("file.ready")
    path, done = write_file(ready)
    del done["conn"]
    client.send(done.pop("type"), **done)
    assert client.get("file.done")["token"] == request["token"]
    return str(path), request["token"]


def pastes(server):
    return [params["text"][6:-6] for method, params, _ in server.effects if method == "pane.send_text"]


class DelayedPieces(ClockedSend):
    async def test_changed_media_tray(self):
        for icon in ("▶ 📎", "▶ 🖼"):
            tray = f"  {icon} 1 media attached  (ctrl+o to expand)\n"
            for sure in (False, True):
                for after in (False, True):
                    with self.subTest(icon=icon, sure=sure, after=after):
                        self.window("agy")
                        self.paint = lambda tid: (tray if self.effects or not after else "") + field(
                            "agy", self.drafts.get(tid, ""))
                        reply = await self.execute(self.op(sure=sure))
                        self.assertEqual(self.keys, ["mine"] if after else [])
                        self.assertEqual(reply["status"], "unknown" if after else "rejected")
            odd = prompts.Screen(tray + "Other editor >", "", 80, 30, False)
            self.assertIsNone(prompts.agy_media(odd, override=True))

    async def test_summary_is_not_a_copy_of_the_mac_draft(self):
        for agent, visible in (("agy", "[Pasted text #1 +3 lines]"), ("codex", "[Pasted Content 1512 chars]"),
                               ("claude", "[Pasted text #1]"), ("claude", "[Image #1] caption"),
                               ("codex", "photo [Image #2]"), ("agy", "已附加 1 个文件\ncaption")):
            with self.subTest(agent=agent, visible=visible):
                self.window(agent)
                if visible.startswith("已附加"):
                    self.paint = lambda tid: "▸ 📎 1 media attached  (ctrl+o to expand)\n" + field(agent, "caption")
                else:
                    self.drafts[lab.TID] = visible
                refusal = await self.execute(self.op())
                self.assertEqual(refusal.get("draft"), visible)
                self.assertIs(refusal.get("draftReadOnly"), True)
                self.assertEqual(self.w.ledger.lookup(refusal["nonce"]), refusal)
                for choice in ("aside", "join"):
                    reply = await self.execute(self.op(mac=dict(do=choice, text=visible)))
                    self.assertEqual((reply["status"], reply["code"]), ("rejected", "draft"))
                    self.assertTrue(reply["draftReadOnly"])
                    self.assertFalse(self.keys)

    async def test_codex_folds_only_the_caption(self):
        self.w.files.claim = lambda keys, nonce: [("/tmp/file.txt", "text/plain")]
        text = "\n".join("第" + str(i) + "行" for i in range(40))
        path = '"/tmp/file.txt" '
        for count in (1000, 1001, 1002):
            with self.subTest(count=count):
                self.window()
                def paint(tid):
                    if len(self.keys) == 2:
                        return field("codex", path + f"\x1b[38;5;6m[Pasted Content {count} chars]\x1b[0m")
                    return field("codex", self.drafts.get(tid, ""))
                self.paint = paint
                result = await self.execute(self.op(text, files=[key()]))
                self.assertEqual(result["status"], "delivered" if count == 1001 else "unknown")
                self.assertEqual(self.keys, [path, text.ljust(1001)] + ([["enter"]] if count == 1001 else []))

    async def test_dialog_revokes_the_attachment(self):
        from trust_screens import trust_screen
        self.w.files.claim = lambda keys, nonce: [("/tmp/file.txt", "text/plain")]
        def paint(tid):
            if len(self.reads) == 3:
                return trust_screen("codex")
            return field("codex", self.drafts.get(tid, ""))
        self.paint = paint
        result = await self.execute(self.op(files=[key()]))
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(self.keys, ['"/tmp/file.txt" '])

    async def test_slow_document_and_caption(self):
        self.w.files.claim = lambda keys, nonce: [("/tmp/file.txt", "text/plain")]
        for agent in ("claude", "agy", "codex"):
            for mode in ("fill", "submit"):
                for sure in (True, False):
                    with self.subTest(agent=agent, mode=mode, sure=sure):
                        self.window(agent)
                        def paint(tid):
                            if not self.effects:
                                return field(agent)
                            draft = self.drafts[tid]
                            if self.ms - self.effects[-1][0] < 650:
                                draft = draft.removesuffix(self.keys[-1])
                            return field(agent, draft)
                        self.paint = paint
                        result = await self.execute(self.op("text\\", files=[key()], mode=mode, sure=sure))
                        self.assertEqual(result["status"], "delivered")
                        caption = "text\\" if agent == "codex" else "text\\ "
                        self.assertEqual(self.keys, ['"/tmp/file.txt" ', caption] +
                                         ([["enter"]] if mode == "submit" else []))

    async def test_no_enter_after_wrong_caption(self):
        self.w.files.claim = lambda keys, nonce: [("/tmp/file.txt", "text/plain")]
        for sure in (True, False):
            with self.subTest(sure=sure):
                self.window()
                wrong = []
                def paint(tid):
                    if len(self.keys) == 2 and not wrong:
                        wrong.append(True)
                        return field("codex", "local words mine")
                    return field("codex", self.drafts.get(tid, ""))
                self.paint = paint
                result = await self.execute(self.op(files=[key()], sure=sure))
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(self.keys, ['"/tmp/file.txt" ', "mine"])


class Paste(unittest.TestCase):
    def test_codex_path_caption(self):
        with phone("codex") as (c, s):
            path, token = upload(c)
            s.drafts[lab.TID] = "local"
            c.act("send", text="/Users question", files=[token], mac=dict(do="join", text="local"))
            self.assertEqual(pastes(s), ["\n", f'"{path}"', " /Users question"])
            self.assertEqual(s.items[lab.TID][-1]["text"], "local\n[Image #1]  /Users question")

    def test_agy_local_media_after_text_paste(self):
        for before in ("", "from Mac"):
            with self.subTest(before=before), phone("agy") as (c, s):
                s.drafts[lab.TID] = before
                fields = dict(mac=dict(do="join", text=before)) if before else {}
                n = c.issue("send", text="new", **fields)
                lab.eventually(lambda: s.drafts[lab.TID].endswith("new"))
                s.media = 5
                c.outcome(n, "unknown", "draft")
                self.assertEqual(s.media, 5)
                self.assertEqual(s.drafts[lab.TID], "from Mac\nnew" if before else "new")
                self.assertEqual([method for method, _, _ in s.effects], ["pane.send_text"])

    def test_first_upload_reopens_failed_ledger(self):
        with phone() as (c, s):
            c.finish()
            path = c.base / "state/ledger.db"
            saved = path.rename(path.with_suffix(".saved"))
            path.mkdir()
            c.start()
            request = put_request()
            del request["conn"]
            c.send(request.pop("type"), **request)
            self.assertEqual(c.get("file.error")["code"], "failed")
            path.rename(path.with_suffix(".failed"))
            saved.rename(path)
            self.assertTrue(Path(upload(c)[0]).exists())

    def test_what_claude_starts_meanwhile_does_not_stop_a_picture(self):
        with phone() as (c, s):
            path, token = upload(c)
            reply, turns = s.reply, []

            def starting(method, params):
                result = reply(method, params)
                if method == "pane.process_info" and s.effects:
                    # From the paste on, every other look meets a program that
                    # Claude has just begun to start: still under its own name.
                    turns.append(method)
                    if len(turns) % 2:
                        result["process_info"]["foreground_processes"].insert(0, dict(pid=900 + len(turns), name="claude", argv0="", argv=[]))
                return result

            s.panes[lab.TID]["agent"] = "claude"
            s.argv[lab.TID] = ["claude"]
            s.reply = starting
            c.act("send", text="", files=[token])
            self.assertGreater(len(turns), 1)
            self.assertEqual(pastes(s), [f'"{path}"'])
            self.assertEqual(s.items[lab.TID][-1]["text"].strip(), "[Image #1]")

    def test_restart_chips_and_ledger(self):
        with phone() as (c, s):
            self.assertIn("files", c.features)
            first, x = upload(c)
            second, y = upload(c)
            doc, z = upload(c, "混合.TXT", "text/plain")
            c.finish(kill=True)
            c.start()
            message = dict(text="看这两个 pictures", madeAt=now(), files=[x, y, z], nonce="restart_1")
            c.act("send", **message)
            self.assertEqual(pastes(s), [f'"{first}"', f'"{second}"', f'"{doc}" ', message["text"]])
            self.assertEqual(s.items[lab.TID][-1]["text"],
                             f'[Image #1] [Image #2] "{doc}" ' + message["text"])
            c.finish(kill=True)
            c.start()
            c.act("send", **message)
            c.act("send", status="rejected", code="mismatch", **dict(message, files=[y, x, z]))
            c.act("send", text="", files=[x], status="rejected", code="gone")
            self.assertEqual(len(s.effects), 5)

    def test_fill_shell_draft_retry(self):
        with phone() as (c, s):
            path, k = upload(c)
            c.act("send", id=lab.SHELL, text="", files=[k], status="rejected", code="invalid")
            c.act("send", id=lab.SHELL, agent="claude", text="", files=[k], status="rejected", code="changed")
            s.drafts[lab.TID] = "from Mac"
            c.act("send", text="", files=[k], status="rejected", code="draft")
            self.assertFalse(s.effects)
            s.drafts.clear()
            c.act("send", text="", mode="fill", files=[k])
            self.assertEqual(pastes(s), [f'"{path}"'])
            self.assertEqual(len(s.effects), 1)
            self.assertEqual(s.drafts[lab.TID], "[Image #1]")

    def test_quoted_paths(self):
        for agent in ("codex", "agy"):
            with self.subTest(agent=agent), phone(agent) as (c, s):
                path, a = upload(c)
                data, b = upload(c, "notes.pdf", "application/pdf")
                c.act("send", text="", files=[a, b])
                self.assertEqual(pastes(s), [f'"{path}"', f'"{data}"'])
                self.assertEqual(s.effects[-1][1]["keys"], ["enter"])

    def test_missing_or_replaced_never_returns(self):
        for fault in ("drop", "replace", "change"):
            with self.subTest(fault=fault), phone() as (c, s):
                _, k = upload(c)
                s.fault = fault
                n = c.issue("send", text="caption", files=[k])
                c.outcome(n, "unknown", "changed" if fault == "change" else "unavailable",
                          timeout=9 if fault == "drop" else 5)
                if fault == "drop":
                    self.assertTrue(7.95 < c.last_time - s.effects[0][2] < 8.5)
                self.assertEqual(len(pastes(s)), 2 if fault == "replace" else 1)
                self.assertTrue(all(method == "pane.send_text" for method, _, _ in s.effects))
                c.act("send", text="", files=[k], status="rejected", code="gone")

    def test_join_and_override(self):
        with phone() as (c, s):
            _, a = upload(c)
            s.drafts[lab.TID] = "原文"
            for mode in ("join", "aside"):
                c.act("send", text="new", mac=dict(do=mode, text="原文"), files=[key()],
                      status="rejected", code="gone")
            self.assertFalse(s.effects)
            c.act("send", text="new", mac=dict(do="join", text="原文"), files=[a])
            self.assertEqual(pastes(s)[0], "\n")
            self.assertEqual(s.items[lab.TID][-1]["text"], "原文\n[Image #1] new")
            _, b = upload(c, "doc.pdf", "application/pdf")
            c.act("send", text="extra", sure=True, files=[b])
            self.assertEqual(s.effects[-1][1]["keys"], ["enter"])

    def test_aside_and_folded_caption(self):
        with phone() as (c, s):
            _, a = upload(c)
            s.drafts[lab.TID] = "Mac draft"
            c.act("send", text="注释" * 600, mac=dict(do="aside", text="Mac draft"), files=[a])
            self.assertEqual(s.items[lab.TID][-1]["text"], "[Image #1] [Pasted text #1]")
            self.assertEqual(s.effects[-1][1]["keys"], ["enter"])

    def test_override_uses_the_visible_image_evidence(self):
        for agent in ("claude", "codex", "agy"):
            with self.subTest(agent=agent), phone(agent) as (c, s):
                _, first = upload(c)
                _, second = upload(c)
                c.act("send", text="看两张图", files=[first, second], sure=True)
                self.assertEqual(s.effects[-1][1]["keys"], ["enter"])
                self.assertEqual(len(s.effects), 4)
        with phone("agy") as (c, s):
            _, a = upload(c)
            s.fault = "jump"
            c.act("send", text="", files=[a], sure=True, status="unknown", code="unavailable")
            self.assertEqual(len(s.effects), 1)

    def test_agy_refuses_old_media_until_verified_aside(self):
        with phone("agy") as (c, s):
            s.media = 2
            s.drafts[lab.TID] = "from Mac"
            result = c.act("send", text="new", status="rejected", code="draft")
            self.assertEqual(result["draft"], "已附加 2 个文件\nfrom Mac")
            _, a = upload(c)
            c.act("send", text="", files=[a], status="rejected", code="draft")
            c.act("send", text="new", mac=dict(do="join", text=result["draft"]),
                  status="rejected", code="draft")
            self.assertFalse(s.effects)
            c.act("send", "rejected", "draft", text="new", mac=dict(do="aside", text=result["draft"]))
            self.assertFalse(s.effects)
            self.assertEqual((s.media, s.drafts[lab.TID]), (2, "from Mac"))
            s.media = 0
            s.drafts.clear()
            _, b = upload(c, "another.png", "image/png")
            c.act("send", text="看两张图", files=[a, b])
            self.assertEqual(s.media, 2)

    def test_agy_no_second_escape_or_wrong_count(self):
        with phone("agy") as (c, s):
            s.media, s.fault = 1, "stuck"
            n = c.issue("send", text="new", mac=dict(do="aside", text="已附加 1 个文件"))
            c.outcome(n, "rejected", "draft", timeout=5)
            self.assertFalse(s.effects)
            s.media, s.fault = 0, "jump"
            _, a = upload(c)
            n = c.issue("send", text="caption", files=[a])
            c.outcome(n, "unknown", "unavailable", timeout=5)
            self.assertEqual(len(s.effects), 1)

    def test_agy_join_keeps_picture_paste_separate(self):
        with phone("agy") as (c, s):
            s.drafts[lab.TID] = "原文"
            path, a = upload(c)
            c.act("send", text="看图", mac=dict(do="join", text="原文"), files=[a])
            self.assertEqual(pastes(s), [f'"{path}"', "\n看图"])
            self.assertEqual(s.items[lab.TID][-1]["text"], "原文\n看图")
            self.assertEqual(s.media, 1)

    def test_agy_aside_requires_actual_matching_media(self):
        with phone("agy") as (c, s):
            old = "已附加 2 个文件"
            s.drafts[lab.TID] = old
            c.act("send", text="new", mac=dict(do="aside", text=old), status="rejected", code="draft")
            s.drafts.clear()
            s.media = 1
            c.act("send", text="new", mac=dict(do="aside", text=old), status="rejected", code="draft")
            self.assertFalse(s.effects)
            _, a = upload(c)
            c.act("send", "rejected", "draft", text="", mac=dict(do="aside", text="已附加 1 个文件"), files=[a])
            self.assertFalse(s.effects)
            self.assertEqual(s.media, 1)

    def test_recover_only_a_proven_partial_draft(self):
        for agent, keypress in (("claude", "ctrl+u"), ("codex", "ctrl+c")):
            with self.subTest(agent=agent), phone(agent) as (c, s):
                _, a = upload(c)
                s.fault = "partial"
                n = c.issue("send", text="caption", files=[a])
                c.outcome(n, "unknown", "unavailable", timeout=9)
                self.assertTrue(7.95 < c.last_time - s.effects[0][2] < 8.5)
                self.assertEqual([params.get("keys") for _, params, _ in s.effects], [None, None, [keypress]])
                self.assertFalse(s.drafts.get(lab.TID))

    def test_lost_reply_or_literal_path(self):
        for fault in ("lost_paste", "lost_enter", "literal"):
            with self.subTest(fault=fault), phone("codex") as (c, s):
                _, a = upload(c)
                s.fault = fault
                n = c.issue("send", text="", files=[a])
                c.outcome(n, "unknown", "unavailable", timeout=5)
                keypress = "enter" if fault == "lost_enter" else "ctrl+c"
                self.assertEqual([params.get("keys") for _, params, _ in s.effects], [None, [keypress]])
                self.assertEqual(bool(s.drafts.get(lab.TID)), fault == "lost_enter")


if __name__ == "__main__":
    unittest.main(verbosity=2)
