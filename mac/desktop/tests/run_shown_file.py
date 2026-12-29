"""The Codex preview and the two keys, with a private Herdr and no Mac apps."""
import json
import os
from pathlib import Path
import shlex
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from unittest.mock import patch

DESK = Path(__file__).resolve().parents[1] / "desk"
sys.path[:0] = [str(DESK), str(DESK.parents[2] / "release")]
from config_merge import merge
from package import DESK_FILES
import shown_file

CONFIG = (DESK.parent / "config.toml").read_bytes()
KEYS = {item["key"]: item for item in tomllib.loads(CONFIG.decode())["keys"]["command"]}
SCREEN = """選稿.html  ×

Could not open file

选稿.html
in /Users/someone/Downloads/
VividBench-WeChat-A-27/review/

Source preview limit is 1 MiB"""


class Screens(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp")))
        self.file = self.cwd / "Downloads/VividBench-WeChat-A-27/review/选稿.html"
        self.file.parent.mkdir(parents=True)
        self.file.touch()

    def test_recorded_preview_and_both_sides_of_a_split(self):
        rows = SCREEN.replace("/Users/someone", str(self.cwd)).splitlines()
        self.assertEqual(shown_file.find(rows, self.cwd), self.file)
        other = self.cwd / "选稿.html"
        other.touch()
        folder = str(self.file.parent) + "/"
        for expected in (self.file, None):
            if not expected:
                self.file.rename(self.file.with_suffix(".old"))
            for width in range(24, 121):
                parts = ["in " + folder[:width-3]]
                parts.extend(folder[i:i+width] for i in range(width-3, len(folder), width))
                view = rows[:5] + parts + rows[7:]
                chat = ["一段对话"] * (len(view)-1) + [str(other)]
                for left, right in ((chat, view), (view, chat)):
                    split = [a.ljust(width) + "│ " + b for a, b in zip(left, right)]
                    self.assertEqual(shown_file.find(split, self.cwd), expected, split)
            for i in range(1, len(folder)):
                view = rows[:5] + ["in " + folder[:i], folder[i:]] + rows[7:]
                self.assertEqual(shown_file.find(view, self.cwd), expected, i)

    def test_mixed_wraps_and_shortened_tab(self):
        target = self.cwd / "my 库/收件箱 2/first 草稿.md"
        target.parent.mkdir(parents=True)
        target.touch()
        rows = ["fir…md  ×  +  ›", "File not found", "", "first", "草稿.md",
                f"in {self.cwd}/my", "库/收", "件箱", "2/", "", "Esc close"]
        self.assertEqual(shown_file.find(rows, self.cwd), target)

    def test_open_document_precedes_paths_in_its_contents(self):
        doc = self.cwd / "read me.md"
        doc.touch()
        rows = ["other.txt  ×  \033[1m\033[7m read me.md  × \033[0m  +  ›", "", str(self.file)]
        self.assertEqual(shown_file.find(rows, self.cwd), doc)
        rows = [f"answer │ {self.file.name}   ×", f"{self.file} │  1 text", f"{doc} │ {doc}"]
        self.assertEqual(shown_file.find(rows, self.cwd), self.file)
        rows = [f"{self.file} │ {self.file.name}   ×", f"{doc} │ 1 title", " │ 2 text"]
        self.assertEqual(shown_file.find(rows, self.cwd), self.file)
        rows = ["read me.md ×", "This article was written", "in /tmp", "", str(self.file)]
        self.assertEqual(shown_file.find(rows, self.cwd), doc)
        rows = ["选…ml ×", "File path", "", f"{self.cwd}/Downloads/", "VividBench-WeChat-A-27/",
                "review/选稿.html", "", str(doc)]
        self.assertEqual(shown_file.find(rows, self.cwd), self.file)

    def test_another_vertical_line_in_the_answer(self):
        rows = SCREEN.replace("/Users/someone", str(self.cwd)).splitlines()
        split = [("     " if i == 0 else "a │ b") + "│ " + r for i, r in enumerate(rows)]
        split.append("other│ earlier.md")
        (self.cwd / "earlier.md").touch()
        self.assertEqual(shown_file.find(split, self.cwd), self.file)

    def test_answers_and_wrapped_paths(self):
        first = self.cwd / "earlier.md"
        first.touch()
        target = self.cwd / "some notes/第 2 稿.html"
        target.parent.mkdir()
        target.touch()
        with patch.dict(os.environ, HOME=str(self.cwd)):
            for answer in (f"• 见 `{target}:12:3`。", f"⏺ 写好了：[报告]({target.as_uri()}:12)",
                           "✦ 完成：~/some notes/第 2 稿.html。", "  ./some notes/第 2 稿.html",
                           "  some notes/第 2 稿.html:12", f"“{target}” 已保存。"):
                rows = [str(first), answer, "", "› ", "  GPT-5 · ~/Downloads"]
                self.assertEqual(shown_file.find(rows, self.cwd), target, answer)
            for path in (str(target), target.as_uri(), "some notes/第 2 稿.html"):
                for i in range(1, len(path)):
                    rows = ["  • " + path[:i].rstrip(), "    " + path[i:].lstrip() + ":12:3"]
                    self.assertEqual(shown_file.find(rows, self.cwd), target, rows)
        self.assertEqual(shown_file.find([first.name, "missing.txt"], self.cwd), first)
        self.assertEqual(shown_file.find([f"已保存到{target}。"], self.cwd), target)
        (self.cwd / "README").touch()
        self.assertEqual(shown_file.find(["• See `README` for details."], self.cwd), self.cwd / "README")
        (self.cwd / "我的 README").touch()
        self.assertEqual(shown_file.find(["我的 README"], self.cwd), self.cwd / "我的 README")
        for line in (str(target.parent), "not a file", "file://other" + str(target), "https://example.org" + str(target)):
            self.assertIsNone(shown_file.find([line], self.cwd), line)


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline())
        answer = self.server.api(request["method"], **request["params"])
        self.wfile.write(json.dumps(dict(result=answer, id=request["id"])).encode() + b"\n")


class Keys(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp")))
        self.file = self.cwd / "选稿.html"
        self.file.touch()
        self.pane = dict(pane_id="p2", terminal_id="t2", agent="codex", cwd="/", foreground_cwd=str(self.cwd))
        self.frame = dict(pane_id="p2", source="visible", format="ansi", text=self.file.name)
        self.calls = []

    def api(self, method, **params):
        self.calls.append((method, params))
        if method == "session.snapshot":
            return dict(snapshot=dict(focused_pane_id="p2", panes=[dict(pane_id="p1"), self.pane]))
        if method == "pane.read":
            return dict(read=self.frame)
        if method != "notification.show":
            raise AssertionError(method)
        return {}

    def test_installed_keys_on_private_socket(self):
        self.assertIn("shown_file.py", DESK_FILES)
        self.file = self.cwd / "Downloads/VividBench-WeChat-A-27/review/选稿.html"
        self.file.parent.mkdir(parents=True)
        with self.file.open("wb") as file:
            file.truncate(1024 * 1024 + 1)
        self.frame["text"] = SCREEN.replace("/Users/someone", str(self.cwd))
        server = self.enterContext(socketserver.UnixStreamServer(str(self.cwd / "sock"), Handler))
        server.api = self.api
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        env = dict(HOME=str(self.cwd), HERDR_SOCKET_PATH=server.server_address)
        stub = """import json, runpy, subprocess, sys, time
def record(argv, **kwargs):
    print(json.dumps([time.monotonic(), argv, kwargs.get("input", b"").decode()]))
subprocess.run = record
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        for key, action, description, args, content, notice in (
                ("prefix+shift+o", "open", "打开这里显示的文件", ["/usr/bin/open", str(self.file)], "", "已打开 选稿.html"),
                ("prefix+y", "copy", "拷贝它的路径", ["/usr/bin/pbcopy"], str(self.file), "已拷贝路径")):
            item = KEYS[key]
            self.assertEqual(item["description"], description)
            command = shlex.split(item["command"])
            self.assertEqual(command, ["exec", "/opt/homebrew/bin/python3", "-I", "-B",
                                       "$HOME/.config/herdr/desk/shown_file.py", action])
            self.calls.clear()
            start = time.monotonic()
            result = subprocess.check_output([*command[1:4], "-c", stub, DESK / "shown_file.py", action],
                                             env=env, timeout=3)
            when, argv, data = json.loads(result)
            self.assertLess(when-start, .2)
            self.assertEqual((argv, data), (args, content))
            self.assertEqual([m for m, _ in self.calls], ["session.snapshot", "pane.read", "notification.show"])
            self.assertEqual(self.calls[1][1]["pane_id"], "p2")
            self.assertEqual(self.calls[1][1]["source"], "visible")
            self.assertEqual(self.calls[-1][1]["body"], notice)

    def test_answers_in_the_foreground_folder(self):
        with patch.object(shown_file.runtime, "api", self.api), patch.object(subprocess, "run") as run:
            for agent, answer in (("codex", "• 见 选稿.html:12"), ("claude", "⏺ 见 `./选稿.html:12:3`"),
                                  ("agy", "✦ 见 [选稿](选稿.html)")):
                self.pane["agent"] = agent
                self.frame["text"] = answer + "\n\n›"
                run.reset_mock()
                shown_file.main("open")
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], ["/usr/bin/open", str(self.file)])

    def test_only_reveal_after_following_links(self):
        with patch.object(shown_file.runtime, "api", self.api), patch.object(subprocess, "run") as run:
            for suffix in ("app", "COMMAND", "terminal", "workflow", "webloc", "pkg", "mpkg", "dmg", "iso",
                           "sh", "zsh", "py", "js", "scpt", "jar", "sparsebundle", "html"):
                target = self.cwd / f"file $(date).{suffix}"
                if suffix in ("app", "workflow", "sparsebundle"):
                    target.mkdir()
                else:
                    target.touch()
                if suffix == "html":
                    target.chmod(0o701)
                link = self.cwd / (suffix + ".txt")
                link.symlink_to(target)
                for path in (link, target):
                    self.frame["text"] = str(path)
                    run.reset_mock()
                    shown_file.main("open")
                    run.assert_called_once()
                    self.assertEqual(run.call_args.args[0], ["/usr/bin/open", "-R", str(target)])
                    self.assertFalse(run.call_args.kwargs.get("shell"))

    def test_no_match_or_changed_terminal(self):
        with patch.object(shown_file.runtime, "api", self.api), patch.object(subprocess, "run") as run:
            for update in (dict(text="none"), dict(text=self.file.name, terminal_id="other"), dict(pane_id="p1")):
                self.calls.clear()
                self.frame.update(update)
                shown_file.main("copy")
                run.assert_not_called()
                self.assertEqual(self.calls[-1][1]["body"], "这里没有看到文件")
                self.assertEqual(sum(m == "notification.show" for m, _ in self.calls), 1)

    def test_merge_keeps_each_custom_key(self):
        for key in ("prefix+shift+o", "prefix+y"):
            initial = f'[[keys.command]]\nkey="{key}"\ncommand="other"\n'.encode()
            updated, _, conflicts, *_ = merge(initial, CONFIG)
            self.assertEqual(conflicts, 1)
            self.assertTrue(updated.startswith(initial))
            self.assertNotIn(KEYS[key]["command"], [r["command"] for r in tomllib.loads(updated.decode())["keys"]["command"]])
            self.assertEqual(merge(updated, CONFIG)[:3], (updated, 0, 1))
            initial = f'[keys]\nzoom="{key}"\n'.encode()
            updated, _, conflicts, *_ = merge(initial, CONFIG)
            self.assertEqual(conflicts, 1)
            self.assertEqual(updated.count(key.encode()), 1)


if __name__ == "__main__":
    unittest.main()
