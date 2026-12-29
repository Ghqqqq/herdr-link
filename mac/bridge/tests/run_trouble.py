"""Private diagnostics, using only invented screens and a temporary state."""
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prompts import Screen
import trouble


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


if __name__ == "__main__":
    unittest.main()
