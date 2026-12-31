"""Desktop payload, image selection, render guards and exact TOML migrations."""
from pathlib import Path
import sys
import tomllib
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config_merge import BASELINE, SETTINGS, SHIPPED, merge, undo_merge
from home import Home, healthy_screen
from package import ROOT, RUNTIME, copy, package_desk, validate_desk
from probe import Failure, expected_terminals, scratch, temporary

NEW = (ROOT / "mac/desktop/config.toml").read_bytes()
OLD = BASELINE.encode()


class Appearance(unittest.TestCase):
    def test_undo_one_binding_at_a_time_preserving_later_settings(self):
        source = b'[ui]\nsidebar_width = 42'
        installed = merge(source, NEW)[0]
        added = b'[mine]\nname = "personal"\n'
        result = undo_merge(source, installed, installed + added)
        self.assertEqual(result, source + b"\n" + added)
        changed = installed.replace(b"prefix+enter", b"prefix+custom") + b"# later\n"
        result = undo_merge(source, installed, changed)
        self.assertEqual(result.count(b"[[keys.command]]"), 1)
        self.assertIn(b"prefix+custom", result)
        self.assertIn(b"# later", result)
        for latest in (b'keys = "custom"\n', b'[keys]\ncommand = "mine"\n', b"[unfinished"):
            self.assertEqual(undo_merge(source, installed, latest), latest)

    def test_every_earlier_release_and_idempotence(self):
        for source, changed in zip(SHIPPED, (20, 19), strict=True):
            source = source.encode()
            updated, *counts = merge(source, NEW)
            self.assertEqual(counts, [3, 0, changed, len(SETTINGS)-changed])
            self.assertEqual(tomllib.loads(updated.decode()), tomllib.loads(NEW.decode()))
            self.assertEqual([s for s in updated.splitlines() if s.startswith(b"#")],
                             [s for s in source.splitlines() if s.startswith(b"#")])
            self.assertEqual(merge(updated, NEW), (updated, 0, 0, 0, len(SETTINGS)))

    def test_multiline_array_is_all_or_nothing(self):
        for modified in (b'["machine",\n    {token=', b'["different", {token='):
            with self.subTest(modified=modified):
                source = OLD.replace(b'["machine", {token=', modified)
                updated, *counts = merge(source, NEW)
                self.assertEqual(counts, [3, 0, 19, 1])
                def group(data):
                    return data.split(b"[ui.sidebar.agents]")[1].split(b"[ui.sidebar.spaces]")[0]
                self.assertEqual(group(updated), group(source))
                self.assertIn(b"$hd_line", updated)

    def test_a_comment_on_a_row_that_goes_away_keeps_the_rows(self):
        source = OLD.replace(b'"$hd_home_hint",fg="#a8c7ff"}]', b'"$hd_home_hint",fg="#a8c7ff"}] # mine')
        updated, *counts = merge(source, NEW)
        self.assertEqual(counts, [3, 0, 19, 1])
        self.assertEqual(updated.rsplit(b"\n[[keys.command]]", 3)[0].split(b"[ui.sidebar.spaces]")[1],
                         source.split(b"[ui.sidebar.spaces]")[1])

    def test_comments_whitespace_and_crlf_survive(self):
        source = OLD.replace(b'green = "#8de0ca"', b"  green  =  '#8de0ca'   # note")
        source = source.replace(b'  ["machine",', b'  # own comment\n\t["machine",')
        source = source.replace(b'#a8b4ce"}],', b'#a8b4ce"}], # keep')
        source = source.replace(b"\n", b"\r\n").rstrip()
        updated, *counts = merge(source, NEW)
        self.assertEqual(counts, [3, 0, 20, 0])
        self.assertIn(b"  green  =  '#989cb6'   # note\r\n", updated)
        self.assertIn(b'  # own comment\r\n\t["machine", {token="$hd_kind",fg="#989cb6"}, ', updated)
        self.assertIn(b'"#ffc673"}]}], # keep\r\n', updated)
        self.assertNotIn(b"\n", updated.replace(b"\r\n", b""))
        self.assertFalse(updated.rsplit(b"\r\n[[keys.command]]", 3)[0].endswith(b"\r\n"))

    def test_old_line_in_a_multiline_string_is_never_changed(self):
        source = OLD.replace(b'green = "#8de0ca"', b'green = """#8de0ca"""')
        source += b'\n[extra]\nexample = """\ngreen = "#8de0ca"\n"""\n'
        updated, *counts = merge(source, NEW)
        self.assertEqual(counts, [3, 0, 19, 1])
        self.assertEqual(updated.rsplit(b"\n[[keys.command]]", 3)[0].split(b"[extra]")[1], source.split(b"[extra]")[1])
        self.assertIn(b'green = """#8de0ca"""', updated)

    def test_nothing_is_added_to_a_palette_of_the_users_own(self):
        latest = SHIPPED[-1].encode()
        new = ("surface0", "surface1", "surface_dim", "overlay0", "overlay1", "text", "subtext0", "teal", "mauve")
        for before, after in ((b'name = "catppuccin"', b'name = "gruvbox"'), (b'accent = "#b1baff"', b'accent = "#ff8800"'),
                              (b'sidebar_bg = "#161722"\n', b"")):
            source = latest.replace(before, after)
            self.assertNotEqual(source, latest)
            updated = tomllib.loads(merge(source, NEW)[0].decode())
            self.assertFalse(set(new) & set(updated["theme"]["custom"]), after)
            self.assertNotIn("pane_outer_borders", updated["ui"])
            if after:
                self.assertIn(after.split(b" = ")[1].strip(b'"').decode(), str(updated["theme"]))
            else:
                self.assertNotIn("sidebar_bg", updated["theme"]["custom"], "a removed setting stays away")
        source = latest.replace(b"pane_gaps = false", b"pane_gaps = false\npane_outer_borders = true")
        self.assertIn(b"pane_outer_borders = true", merge(source, NEW)[0])
        foreign = b"[ui]\nsidebar_width = 30\n"
        self.assertEqual(merge(foreign, NEW)[3:], (0, 0))
        self.assertTrue(merge(foreign, NEW)[0].startswith(foreign))


class Payload(unittest.TestCase):
    def test_review_demo_command_and_address(self):
        for name in ("README.md", "README.zh-CN.md"):
            text = (ROOT / name).read_text()
            self.assertIn("\nopen ios/HerdrLink.xcodeproj\n", text)
            self.assertIn("先看演示", text)
        self.assertIn("Mac’s Tailscale IP address", (ROOT / "README.md").read_text())

    def test_review_compact_warning_and_session_title(self):
        body = "\n C Codex   A Claude   G Agy    T 终端\n 会话 1\n 1 Codex\n 正在重新连接"
        self.assertTrue(healthy_screen(" HERDR  ~/example  / 搜索" + body, True))
        for warning in ("正在重新连接", "连不上 Herdr", "暂时读不到请求的内容", "暂时只能看到基本状态"):
            self.assertFalse(healthy_screen(" " + warning + "   / 搜索" + body, True))

    def test_packaged_home_draws_without_source_fallback(self):
        work = self.enterContext(temporary(scratch()))
        copy(ROOT / "mac/desktop/desk", work / "mac/desktop/desk")
        copy(ROOT / "mac/bridge", work / "mac/bridge", RUNTIME)
        copy(ROOT / "assets", work / "assets")
        copy(ROOT / "mac/desktop/wallpaper", work / "mac/desktop/wallpaper")
        (work / "mac/desktop/config.toml").write_bytes(NEW)
        for path in ("mac/desktop/desk/tests/demo.py", "mac/desktop/desk/launch.lock",
                     "mac/bridge/feed/other.lock", "mac/bridge/tests/fixture.py", "assets/icon.lock"):
            file = work / path
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text("ignore")
        output = work / "isolated/stage/home"
        package_desk(work, output, work / "mac/bridge")
        folder = output / "desk"
        self.assertEqual((folder / "bridge/desk_launch.py").read_bytes(), (ROOT / "mac/bridge/desk_launch.py").read_bytes())
        self.assertEqual((folder / "assets/scene.json").read_bytes(), (ROOT / "assets/scene.json").read_bytes())
        self.assertFalse(any(p.name in {"tests", "__pycache__"} or p.name.endswith(".lock")
                             for p in folder.rglob("*")))
        for name in ("asks.py", "frame.py", "sky.py", "assets/scene.json", "bridge/worker.py",
                     "phone_page.py", "phone_link.py", "qr.py", "live-boot/.zshenv", "live_window.py", "live.py"):
            file = folder / name
            self.assertTrue(file.is_file())
            moved = work / file.name
            file.rename(moved)
            with self.assertRaises(Failure):
                validate_desk(folder)
            moved.rename(file)
        validate_desk(folder)
        (folder / "forbidden.lock").write_text("")
        with self.assertRaises(Failure):
            validate_desk(folder)

    def test_live_is_neither_a_home_nor_an_expected_terminal(self):
        page = Home(Path("/isolated"), False, lambda _: None)
        normal = dict(terminal_id="term_one", pane_id="one")
        companion = dict(terminal_id="term_two", pane_id="two", tokens={"hd_live": "1", "hd_live_own": "term_two"})
        panes = [normal, companion]
        page.call = Mock(return_value=dict(snapshot=dict(panes=panes)))
        self.assertEqual(page.snapshot()["panes"], [normal])
        self.assertEqual(expected_terminals(panes), {"term_one"})

    def test_live_owner_is_workspace_reference_only_while_valid(self):
        page = Home(Path("/isolated"), False, lambda _: None)
        owner = dict(terminal_id="term_one", pane_id="one", workspace_id="right")
        companion = dict(terminal_id="term_two", pane_id="two", workspace_id="other",
                         tokens=dict(hd_live="1", hd_live_own="term_two", hd_live_for="one", hd_live_tid="term_one"))
        panes = [owner, companion]
        page.call = lambda method: dict(snapshot=dict(panes=panes, focused_pane_id="two"))
        self.assertEqual(page.plan()["workspace"], "right")
        self.assertEqual(page.snapshot()["focused_pane_id"], "two")
        owner["terminal_id"] = "term_new"
        with self.assertRaises(Failure):
            page.plan()
        companion["terminal_id"] = "term_changed"
        self.assertEqual(page.plan()["workspace"], "other")
        self.assertEqual(expected_terminals(panes), {"term_new", "term_changed"})

    def test_live_preserves_a_custom_binding(self):
        existing = b'[[keys.command]]\nkey="prefix+f"\ncommand="other"\n'
        merged, added, conflicts, *_ = merge(OLD + existing, NEW)
        self.assertEqual((added, conflicts), (2, 1))
        self.assertIn(existing, merged)
        self.assertNotIn(b"live_window.py", merged)

    def test_screen_checks(self):
        for word in ("需要你", "进行中", "最近", "2 个新结果", "还没有会话"):
            self.assertTrue(healthy_screen("新开  " + word, True))
            self.assertFalse(healthy_screen(word, True))
        for word in ("连不上 Herdr", "正在重新连接", "暂时读不到请求的内容", "暂时只能看到基本状态",
                     "暂时读不到…", "Traceback"):
            self.assertFalse(healthy_screen("新开  需要你  " + word, True))
        self.assertFalse(healthy_screen("新开", True))
        self.assertFalse(healthy_screen("Herdr 任务看板 继续工作", True))
        self.assertTrue(healthy_screen("Herdr 任务看板 继续工作", False))

    def test_only_the_desk_and_its_worker_are_eligible(self):
        page = Home(Path("/isolated"), False, lambda _: None)
        pane = dict(tab_id="home", pane_id="home", tokens={"hd_home": "1"})
        leader = dict(pid=12, name="Python", argv=["Python", "-I", "/isolated/desk/desk.py", "page"])
        worker = dict(pid=14, name="Python", argv=["Python", "-I", "-B", "/isolated/desk/bridge/worker.py"])
        info = dict(shell_pid=12, foreground_process_group_id=12, foreground_processes=[worker, leader])
        page.call = Mock(return_value=dict(process_info=info))
        self.assertTrue(page.guard(dict(panes=[pane]), pane))
        info["foreground_processes"] = [leader]
        self.assertFalse(page.guard(dict(panes=[pane]), pane))
        through = [*worker["argv"][:3], "/isolated/desk/desktop_bridge.py", worker["argv"][3]]
        info["foreground_processes"] = [leader, dict(worker, argv=through)]
        self.assertTrue(page.guard(dict(panes=[pane]), pane))
        for argv in (["Python", "-I", "-B", "/different.py"], [*through[:4], "/different.py"], through[:4],
                     [*through, "more"]):
            info["foreground_processes"] = [leader, dict(worker, argv=argv)]
            with self.subTest(argv), self.assertRaises(Failure):
                page.guard(dict(panes=[pane]), pane)
