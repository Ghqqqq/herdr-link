"""Private diagnostics, using only invented screens and a temporary state."""
import asyncio
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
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
import run_worker
from prompts import Screen
import trouble
from wire import Reject


def screen(text):
    return Screen(text, "PRIVATE ANSI", 93, 27, False)


class Trouble(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "trouble"
        self.enterContext(patch.object(trouble, "root", self.root))
        self.addCleanup(self.flush)

    def flush(self):
        trouble._writer.submit(lambda: None).result(10)

    def rows(self):
        self.flush()
        lines = []
        for path in sorted(self.folder.iterdir(), reverse=True):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            parts = path.read_bytes().splitlines(keepends=True)
            self.assertLessEqual(len(parts), 300)
            for line in parts:
                self.assertLessEqual(len(line), 2048)
                self.assertTrue(line.endswith(b"\n"))
                lines.append(json.loads(line))
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        return lines

    def send(self, view=None, **kw):
        trouble.note("send", "rejected", "bottom", "editor", agent="claude", link="terminal",
                     waited=.125, view=view, **kw)

    def test_footer_only_for_all_editors(self):
        for agent, marker in (("claude", "❯"), ("codex", "›"), ("agy", ">")):
            view = screen(f"Hidden message\n──────────\n{marker} private draft\n──────────\n"
                          "  ⏵⏵ bypass permissions on · ２ shells · esc to interrupt · ⧉ Plan Lemon 版本Ель٤\n"
                          "  ~/secret/agent/auto mode/peach.md · πß９\n  ? for shortcuts")
            trouble.note("send", "unknown", "bottom", "enter", agent=agent, link="terminal",
                         waited=.75, view=view, facts=dict(cli="2.1.354", module=(1, 4), protocol=2,
                                                          title="Lemon", id="private", path="/secret",
                                                          bridge="3.1-private", draft="private"))
        rows = self.rows()
        self.assertEqual([r["agent"] for r in rows], ["claude", "codex", "agy"])
        for row in rows:
            self.assertEqual((row["height"], row["width"], row["waited"]), (27, 93, .75))
            self.assertIsNotNone(datetime.fromisoformat(row["time"]).tzinfo)
            self.assertEqual(row["versions"], dict(cli="2.1.354", module="1.4", protocol="2"))
            self.assertEqual(row["screen"], [
                "──────────", "  ⏵⏵ bypass permissions on · 9 shells · esc to interrupt · ⧉ xxxx xxxxx 字字xxx9",
                "  ~/xxxxxx/xxxxx/xxxx xxxx/xxxxx.xx · xx9", "  ? for shortcuts"])
            raw = json.dumps(row, ensure_ascii=False).lower()
            for word in ("hidden", "draft", "private", "lemon", "plan", "版本", "ель", "secret", "peach"):
                self.assertNotIn(word, raw)

    def test_marker_or_nothing_and_fixed_vocabulary(self):
        self.send(screen("Agate\n❯ plan User٣\n  onyx OFF mode_2 mode"))
        self.send(screen("a message\n? for shortcuts"))
        self.send(screen("────────────\n" + "中🪴" * 4000 + "\n" + "  foo\n" * 8))
        trouble.note("answer", "unknown", "secret text", "secret stage", agent="secret agent",
                     link="/secret", waited=1, facts=dict(cli="secret", detail="secret"))
        rows = self.rows()
        self.assertEqual(rows[0]["screen"][0], "❯ xxxx xxxx9")
        self.assertEqual(rows[0]["screen"][1], "  xxxx OFF xxxx_9 mode")
        self.assertFalse(rows[1].get("screen"))
        self.assertLessEqual(len(rows[2]["screen"]), 6)
        self.assertNotIn("secret", str(rows))

    def test_wrapped_title_and_path_do_not_whitelist_their_words(self):
        self.send(screen("──────────\n  plan mode on · ⧉ Amber\n  Task On Edits\n  ? for shortcuts"))
        self.send(screen("──────────\n  ~/Amber/\n  task On Edits\n  esc to interrupt"))
        title, path = self.rows()
        self.assertEqual(title["screen"][1:], ["  plan mode on · ⧉ xxxxx", "  xxxx xx xxxxx", "  ? for shortcuts"])
        self.assertEqual(path["screen"][1:], ["  ~/xxxxx/", "  xxxx xx xxxxx", "  esc to interrupt"])

    def test_counts_equal_states_rotates_and_expires_by_line(self):
        earlier = time.time() - 8 * 86400
        with patch.object(time, "time", return_value=earlier):
            self.send(screen("❯ Garden"))
            self.flush()
        self.send(screen("❯ Orchard"))
        self.send(screen("❯ Harvest"))
        row, = self.rows()
        self.assertEqual(row["count"], 2)
        for i in range(901):
            trouble.note("stop" if i % 2 else "answer", "unknown", "unavailable", "confirm",
                         agent="codex", link="backend", waited=i)
            if i % 32 == 0:
                self.flush()
        rows = self.rows()
        self.assertEqual(len(list(self.folder.iterdir())), 3)
        self.assertEqual(len(rows), 602)
        self.assertEqual(rows[-1]["waited"], 900)
        self.assertEqual(rows[-1]["link"], "backend")
        with patch.object(time, "time", return_value=time.time() + 8 * 86400):
            trouble.prune()
            self.assertFalse(self.rows())

    def test_no_links_even_in_ancestors(self):
        outside = self.root / "outside"
        outside.mkdir(mode=0o700)
        self.folder.symlink_to(outside)
        self.send()
        self.flush()
        self.assertFalse(list(outside.iterdir()))
        with patch.object(trouble, "root", self.folder / "state"):
            self.send()
            self.flush()
        self.assertFalse(list(outside.iterdir()))
        self.folder.unlink()
        self.send()
        self.flush()
        path, = self.folder.iterdir()
        target = outside / "keep"
        target.write_bytes(b"safe")
        path.unlink()
        path.symlink_to(target)
        self.send()
        self.flush()
        self.assertEqual(target.read_bytes(), b"safe")
        path.unlink()
        os.link(target, path)
        self.send()
        self.flush()
        self.assertEqual(target.read_bytes(), b"safe")

    def test_writes_off_caller_and_io_failure_is_harmless(self):
        caller = threading.get_ident()
        threads = []

        def fail(*args, **kw):
            threads.append(threading.get_ident())
            raise OSError("private path")

        with patch.object(os, "open", side_effect=fail):
            self.send()
            self.flush()
        self.assertTrue(threads)
        self.assertNotIn(caller, threads)
        with patch.object(trouble._writer, "submit", side_effect=RuntimeError):
            self.send()
        view = screen("──────────\n" + ("字" * 600 + "\n") * 5)
        self.send(view)
        self.send(view)
        row, = self.rows()
        self.assertTrue(row["screen"])
        self.assertEqual(row["count"], 2)

    def phone_note(self, **fields):
        return dict(dict(at=run_worker.stamp(), kind="open", stage="cached", ms=500, size="s"), **fields)

    def test_phone_vocabulary_and_types(self):
        raw = self.phone_note(kind="send", stage="delivered", agent="codex", link="backend", n=1,
                              code="prompt_changed")
        bad = self.phone_note(**dict.fromkeys(("kind", "stage", "link", "agent", "size", "code",
                                               "title", "reason", "text", "path", "nonce"), "PRIVATE"))
        wrong = [dict(raw, **{k: v}) for k in raw for v in (True, [], None, {})]
        wrong.extend([dict(raw, **{k: v}) for k, v in (("ms", -1), ("ms", 86400001), ("n", 0),
                      ("n", 1000000000), ("at", 0), ("at", 2**63), ("at", raw["at"] + 86400000))])
        wrong.extend([{}, [], "PRIVATE", 1, None])
        phone = trouble.Phone()
        self.assertTrue(asyncio.run(phone.put("PRIVATE", [bad, raw] + wrong)))
        rows = self.rows()
        self.assertNotIn("PRIVATE", str(rows))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1], dict(raw, app="unknown"))
        self.assertEqual(rows[0]["stage"], "unknown")
        self.assertFalse(set(rows[0]) - set(rows[1]))
        self.assertTrue(asyncio.run(phone.put("3.4.0 (17)", wrong)))
        self.assertEqual(self.rows(), rows)

    def test_phone_rotation_age_and_rate(self):
        phone = trouble.Phone()
        for i in range(19):
            with patch.object(trouble, "monotonic", return_value=60 * (i // 4)):
                batch = [self.phone_note(ms=i * 50 + j + 500) for j in range(50)]
                self.assertTrue(asyncio.run(phone.put("3.4.0 (17)", batch)))
                if i % 4 == 3:
                    with self.assertRaisesRegex(Reject, "^busy$"):
                        asyncio.run(phone.put("3.4.0 (17)", [self.phone_note()]))
        self.assertEqual(len(list(self.folder.iterdir())), 3)
        self.assertEqual(len(self.rows()), 650)
        self.assertEqual(len((self.folder / "phone.jsonl").read_bytes().splitlines()), 50)
        with patch.object(time, "time", return_value=time.time() + 8 * 86400):
            trouble.prune()
            self.assertFalse(self.rows())

    def test_phone_write_refusal_and_replay(self):
        phone = trouble.Phone()
        item = self.phone_note()
        self.folder.mkdir(mode=0o700)
        path = self.folder / "phone.jsonl"
        target = self.root / "keep"
        target.write_bytes(b"safe")
        path.symlink_to(target)
        with self.assertRaisesRegex(Reject, "^busy$"):
            asyncio.run(phone.put("3.4.0 (17)", [item]))
        self.assertEqual(target.read_bytes(), b"safe")
        path.unlink()
        with patch.object(trouble, "_queue", return_value=None), self.assertRaisesRegex(Reject, "^busy$"):
            asyncio.run(phone.put("3.4.0 (17)", [item]))
        for _ in range(2):
            self.assertTrue(asyncio.run(phone.put("3.4.0 (17)", [item])))
        self.assertEqual(self.rows(), [dict(item, app="3.4.0 (17)")])

    def test_report_uses_only_counts_and_fixed_words_and_never_writes(self):
        self.send()
        self.flush()
        batch = [self.phone_note(ms=i, n=2) for i in (500, 502, 601)]
        self.assertTrue(asyncio.run(trouble.Phone().put("3.4.0 (17)", batch)))
        path = self.folder / "phone.jsonl"
        with path.open("ab") as file:
            file.write(run_worker.line(self.phone_note(kind="PRIVATE", stage="PRIVATE")))
            file.write(b"broken")
        path.chmod(0o400)

        def contents():
            return [(p, p.stat().st_mode, p.stat().st_mtime_ns, p.read_bytes()) for p in self.folder.iterdir()]

        before = contents()
        report = subprocess.check_output([sys.executable, "-I", "-B", trouble.__file__, self.folder], text=True)
        self.assertEqual(before, contents())
        self.assertNotIn("PRIVATE", report)
        self.assertIn("open cached 6 502 601", " ".join(report.split()))
        self.assertIn("send editor 1 125 125", " ".join(report.split()))

    def test_only_phone_worker_receives_batches_outside_ledger(self):
        item = self.phone_note()
        app = "3.4.0 (17)"
        with run_worker.fixture() as (desk, _):
            self.assertNotIn("trouble.put", desk.features)
            desk.send("hello", client="ios-2")
            desk.send("trouble.put", nonce="not_phone", app=app, items=[item])
            self.assertEqual(desk.get("result")["code"], "invalid")
        original = subprocess.Popen

        def paired(*args, **kw):
            kw["env"]["HERDR_LINK_PHONE"] = "paired-device"
            return original(*args, **kw)

        with patch.object(subprocess, "Popen", paired), run_worker.fixture() as (phone, server):
            self.assertIn("trouble.put", phone.features)
            for items in ([], [item] * 51, {}, None):
                phone.send("trouble.put", nonce="bad_batch", app=app, items=items)
                result = phone.get("result")
                self.assertEqual((result["status"], result["code"]), ("rejected", "invalid"))
            phone.send("trouble.put", nonce="bad_version", app=None, items=[item])
            result = phone.get("result")
            self.assertEqual((result["status"], result["code"]), ("rejected", "invalid"))
            state = phone.base / "state"
            path = state / "trouble/phone.jsonl"
            invalid = [{}, dict(item, at=item["at"] + 600_000), dict(item, at=item["at"] - 7 * 86400_000 - 1)]
            phone.send("trouble.put", nonce="discarded", app=app, items=invalid)
            result = phone.get("result")
            self.assertEqual((result["nonce"], result["status"]), ("discarded", "delivered"))
            self.assertFalse(path.exists())
            path.parent.mkdir(mode=0o700, exist_ok=True)
            path.symlink_to(phone.base / "outside")
            phone.send("trouble.put", nonce="new_batch", app=app, items=[item])
            error = phone.get("error")
            self.assertEqual((error["nonce"], error["code"]), ("new_batch", "busy"))
            path.unlink()
            phone.send("trouble.put", nonce="new_batch", app=app, items=[item])
            result = phone.get("result")
            self.assertEqual((result["nonce"], result["status"]), ("new_batch", "delivered"))
            # Discarded rows and failed writes also consume the rolling budget.
            for size in (50, 50, 50, 45):
                phone.send("trouble.put", nonce="empty_batch", app=app, items=[{}] * size)
                self.assertEqual(phone.get("result")["status"], "delivered")
            phone.send("conn.close")
            phone.open()
            phone.send("trouble.put", nonce="over_limit", app=app, items=[item])
            error = phone.get("error")
            self.assertEqual((error["nonce"], error["code"]), ("over_limit", "busy"))
            self.assertEqual(json.loads(path.read_text()), dict(item, app=app))
            with closing(sqlite3.connect(state / "ledger.db")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
            self.assertFalse(server.effects)


if __name__ == "__main__":
    unittest.main()
