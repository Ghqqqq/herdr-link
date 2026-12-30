"""The page 设置, what it does to files, and the wallpapers. Everything in folders of its own, with a stand-in for osascript."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fakes
from fakes import WALLPAPER, World, busy, later, quiet
from run_home import SIZES, Case, contrast, lum
import desk as desk_module
import look
import paint
import runtime
import settings_page
import sky

sys.path.insert(0, str(WALLPAPER))
import make

GHOSTTY = "/Applications/Ghostty.app/Contents/MacOS/ghostty"
LOOKS = (*look.PAPERS, "plain")
PLACES = SIZES+[(76, 20), (46, 26), (92, 20), (40, 16), (30, 12), (30, 7)]
REAL = subprocess.run


def program(path, text):
    path.write_text("#!/bin/sh\n"+text)
    path.chmod(0o755)
    return path


class Page(Case):
    def setUp(self):
        super().setUp()
        self.ghostty = fakes.fresh()
        self.config, self.own = self.ghostty/"config", self.ghostty/"herdr-look.conf"
        self.file = Path(os.environ["HERDR_DESK_STATE"])/"settings.json"
        self.before = self.config.read_bytes()

    def backups(self):
        return [f for f in self.ghostty.iterdir() if ".bak-" in f.name]


class Files(Page):
    def test_what_is_in_force_at_first(self):
        now = look.read()
        self.assertEqual({k: now[k] for k in ("wallpaper", "strength", "sky", "icon")},
                         dict(wallpaper="night", strength="medium", sky="on", icon="pasture"))
        self.assertEqual({now[f"{k}.{p}"] for k in look.NAMES for p in ("model", "effort")}, {""})
        self.assertEqual({now[k+".access"] for k in look.NAMES}, {"full"})
        self.assertFalse(self.own.exists() or self.file.exists() or self.backups(), "looking changes nothing")

    def test_only_what_is_ours(self):
        """Every other byte of the user's config stays, whatever stands in it."""
        for text in (self.before, self.before.rstrip(b"\n"), self.before.replace(b"\n", b"\r\n"), b"# caf\xe9 \xff\n"+self.before,
                     b"# config-file = herdr-look.conf\n"+self.before):
            self.ghostty = fakes.fresh()
            self.setUpPaths()
            self.config.write_bytes(text)
            self.config.chmod(0o640)
            for value in ("dusk", "plain", "dawn", "night"):
                look.put(dict(wallpaper=value))
                self.assertEqual(look.read()["wallpaper"], value)
            look.put(dict(strength="strong"))
            look.put(dict(icon="xray"))
            after = self.config.read_bytes()
            self.assertEqual(after.removeprefix(text).strip(), b"config-file = ?herdr-look.conf")
            self.assertTrue(after.startswith(text))
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)
            self.assertEqual([f.read_bytes() for f in self.backups()], [text], "one backup, of what was there")
            self.assertRegex(self.backups()[0].name, r"^config\.bak-before-look-\d{8}-\d{6}$")
            self.assertEqual(self.own.read_text(), "background-image-opacity = 0.39\nmacos-icon = xray\n",
                             "what the user's own lines say needs no line of ours")
            self.assertFalse([f for f in self.ghostty.iterdir() if f.name.startswith(".look")])

    def setUpPaths(self):
        self.config, self.own = self.ghostty/"config", self.ghostty/"herdr-look.conf"

    def test_the_line_is_there_already(self):
        for line in ("config-file = ?herdr-look.conf", 'config-file="?herdr-look.conf"', f"config-file = {self.own}", "  config-file = herdr-look.conf  "):
            self.config.write_bytes(self.before+line.encode()+b"\nfont-size = 15")
            look.put(dict(strength="light"))
            look.put(dict(strength="medium"))
            self.assertEqual(self.config.read_bytes(), self.before+line.encode()+b"\nfont-size = 15")
        self.assertFalse(self.backups())

    def test_foreign_lines_in_our_file(self):
        self.own.write_text("# mine\nbackground-blur = 20\nbackground-image-opacity = 0.5\n")
        self.assertEqual((look.read()["strength"], dict(look.options("strength", look.read()))["0.5"]), ("0.5", "50%"))
        look.put(dict(strength="strong"))
        self.assertEqual(self.own.read_text(), "# mine\nbackground-blur = 20\nbackground-image-opacity = 0.39\n")
        look.undo()
        self.assertEqual(self.own.read_text(), "# mine\nbackground-blur = 20\nbackground-image-opacity = 0.5\n")

    def test_a_link_stays_a_link(self):
        real = self.ghostty/"dotfiles"
        self.config.rename(real)
        self.config.symlink_to(real)
        look.put(dict(wallpaper="dawn"))
        self.assertTrue(self.config.is_symlink())
        self.assertIn("herdr-look.conf", real.read_text())

    def test_no_config_yet(self):
        self.config.unlink()
        self.assertEqual(look.read()["wallpaper"], "plain")
        look.put(dict(wallpaper="night"))
        self.assertEqual(self.config.read_text(), "config-file = ?herdr-look.conf\n")
        self.assertIn("background-image-opacity = 0.34", self.own.read_text(), "Ghostty itself would show it in full")
        self.assertEqual((look.read()["wallpaper"], look.read()["strength"], self.backups()), ("night", "medium", []))

    def test_what_cannot_be_read_is_not_written(self):
        self.config.chmod(0)
        self.assertNotIn("wallpaper", look.read())
        self.assertRaises(ValueError, look.put, dict(wallpaper="dusk"))
        self.assertRaises(PermissionError, look.include)
        self.config.chmod(0o600)
        self.assertEqual(self.config.read_bytes(), self.before)

    def test_pictures_of_the_user(self):
        folder = self.ghostty/"backgrounds"
        for name in ("山 (2).png", "b.JPG", "notes.txt", ".hidden.png", "copy.png"):
            (folder/name).write_bytes(b"x"*len(name.encode()))
        (folder/"copy.png").write_bytes((WALLPAPER/"herdr-pasture-dusk.png").read_bytes())
        before = {f.name: (f.read_bytes(), f.stat().st_mtime_ns) for f in folder.iterdir()}
        offered = look.options("wallpaper", look.read())
        self.assertEqual(offered, [("night", "牧场 夜"), ("dusk", "牧场 黄昏"), ("dawn", "牧场 清晨"), ("plain", "纯色"), ("b.JPG", "b"), ("山 (2).png", "山 (2)")])
        look.put(dict(wallpaper="山 (2).png"))
        self.assertIn(f"background-image = {folder}/山 (2).png\n", self.own.read_text())
        self.assertEqual(look.read()["wallpaper"], "山 (2).png")
        self.assertEqual({f.name: (f.read_bytes(), f.stat().st_mtime_ns) for f in folder.iterdir()}, before)
        # One that lies elsewhere is still offered, because the user's own config names it.
        fakes.ghostty(self.ghostty, background_image="/pictures/lake.png", macos_custom_icon="/pictures/lake.icns")
        look.undo()
        self.assertEqual(look.read()["wallpaper"], "/pictures/lake.png")
        look.put(dict(wallpaper="dawn", icon="official"))
        self.assertIn(("/pictures/lake.png", "lake"), look.options("wallpaper", look.read()))
        look.put(dict(wallpaper="/pictures/lake.png", icon="custom"))
        self.assertEqual((look.read()["wallpaper"], look.read()["icon"]), ("/pictures/lake.png", "custom"))
        self.assertNotRegex(self.own.read_text(), "image =|icon")

    def test_the_picture_for_the_phone(self):
        for key, (_, name) in look.PAPERS.items():
            seen = look.picture(key)
            data = base64.b64decode(seen["jpeg"])
            self.assertTrue(data.startswith(b"\xff\xd8") and 10_000 < len(data) <= look.PICTURE[1], (key, len(data)))
            self.assertEqual(look.picture(key, seen["stamp"]), dict(stamp=seen["stamp"]), "the phone has it already")
        folder = self.ghostty/"backgrounds"
        (folder/"mine.png").write_bytes((WALLPAPER/"herdr-pasture.png").read_bytes()+b"\0")       # not one of ours
        first = look.picture("mine.png")
        (folder/"mine.png").write_bytes((WALLPAPER/"herdr-pasture-dawn.png").read_bytes()+b"\0")
        os.utime(folder/"mine.png", ns=(1, 1))
        self.assertNotEqual(look.picture("mine.png", first["stamp"])["stamp"], first["stamp"], "another picture under the same name")
        (folder/"text.png").write_bytes(b"no picture")
        for wrong in ("text.png", "plain", "../herdr-pasture.png", "gone.png", "--help"):
            self.assertEqual(look.main(["picture", wrong]), dict(error="unknown"), wrong)
        self.assertEqual({Path(f).name for f in look.main(["list"])["files"]}, {"config", "herdr-look.conf", "settings.json"})

    @unittest.skipUnless(os.path.exists(GHOSTTY), "without Ghostty nobody can say how it reads its files")
    def test_ghostty_reads_it_as_we_do(self):
        """The user's own lines stand in the main file. Ours have to win, and Ghostty has to accept them."""
        home = Path(tempfile.mkdtemp(prefix="xdg-"))
        os.environ["HERDR_GHOSTTY"] = str(home/"ghostty")
        (home/"ghostty").mkdir()
        fakes.ghostty()
        (home/"ghostty/backgrounds/a # \"b\".png").write_bytes(b"x")
        run = lambda *args: subprocess.run([GHOSTTY, *args], capture_output=True, text=True, timeout=20, env=dict(os.environ, XDG_CONFIG_HOME=str(home)))
        for change in (dict(strength="light"), dict(wallpaper="dusk"), dict(wallpaper="plain"), dict(wallpaper='a # "b".png'), dict(icon="official"),
                       dict(wallpaper="night", strength="strong"), *(dict(icon=v) for v in look.ICONS), dict(strength="medium")):
            look.put(change)
            self.assertEqual((run("+validate-config").returncode, run("+validate-config").stdout), (0, ""))
            said = dict(line.split(" = ", 1) for line in run("+show-config").stdout.splitlines() if " = " in line)
            now = look.read()
            self.assertEqual({k: now[k] for k in look.CONF}, look.seen({k: v for k, v in said.items() if any(k in g for g in look.CONF.values())}), change)
            if now["wallpaper"] != "plain":
                self.assertEqual((said["background-image-fit"], said["background-image-position"]), ("cover", "bottom-center"))

    def test_take_back(self):
        self.assertIsNone(look.undo())
        start, states = look.read(), []
        for change in ({"wallpaper": "dusk"}, {"wallpaper": "plain"}, {"strength": "strong"}, {"sky": "off"}, {"claude.model": "opus"},
                       {"claude.effort": "max"}, {"claude.model": "haiku"}, {"icon": "retro"}, {"codex.access": "ask", "agy.access": "ask"}):
            states.append(look.read())
            look.put(change)
        self.assertEqual(look.read()["claude.effort"], "", "Haiku has no such level")
        look.put({"icon": "retro"})         # no change, so nothing to take back
        for before in reversed(states):
            look.undo()
            self.assertEqual(look.read(), before)
        self.assertEqual((look.read(), look.undo()), (start, None))
        self.assertEqual((self.own.read_text(), json.loads(self.file.read_text())), ("", {}))
        for i in range(look.STEPS+5):
            look.put(dict(sky="off" if i % 2 == 0 else "on"))
        self.assertEqual(len(look.history()), look.STEPS)

    def test_a_damaged_file(self):
        self.file.parent.mkdir(exist_ok=True)
        for damaged in (b"", b"{", b"null", b"[]", b'"ask"', b"\xff\xfe", b'{"sky": 3, "claude.access": [], "claude.model": {}, "undo": 7}',
                        b'{"claude.model": "--help", "claude.effort": "a b", "claude.access": "all", "undo": [3, {}, {"font-size": "9"}, {"sky": 4}, {"sky": "a\\nb"}]}'):
            self.file.write_bytes(damaged)
            self.assertEqual({v for k, v in look.read().items() if "." in k}, {"", "full"}, damaged)
            self.assertEqual((look.read()["sky"], look.undo()), ("on", None))
            world = self.world(quiet()).key(",", "down", "down", "right")
            self.assertEqual((world.desk.settings["sky"], json.loads(self.file.read_text())["sky"]), ("off", "off"))
        self.file.write_text('{"mine": [1], "claude.model": "claude-next-7"}')
        self.assertEqual(look.options("claude.model", look.read())[-1], ("claude-next-7", "claude-next-7"), "a newer one is kept")
        look.put({"claude.access": "ask"})
        self.assertEqual({k: v for k, v in json.loads(self.file.read_text()).items() if k != "undo"},
                         {"mine": [1], "claude.model": "claude-next-7", "claude.access": "ask"})


class Ways(Page):
    """Ghostty is told, or the user does it."""

    def test_told_refused_and_silent(self):
        folder = Path(tempfile.mkdtemp(prefix="osa-"))
        said = lambda text: patch.object(look, "OSASCRIPT", str(program(folder/"osascript", text)))
        with said(f'printf "%s\\n" "$@" > {folder}/heard; echo true'):
            self.assertTrue(fakes.TELL())
        self.assertEqual((folder/"heard").read_text().strip().split("\n"), ["-e", look.RELOAD])
        self.assertNotRegex(look.RELOAD, "keystroke|key code|System Events|activate|launch")
        for text in ("echo 'Not authorized to send Apple events. (-1743)' >&2; exit 1", "echo false", "exit 0"):
            with said(text):
                self.assertFalse(fakes.TELL())
        with said("exec sleep 20"):
            began = fakes.REAL()
            self.assertFalse(fakes.TELL())
            self.assertLess(fakes.REAL()-began, 3)
        self.assertFalse(fakes.TELL(), "no such program")

    def test_only_a_ghostty_that_listens_gets_the_signal(self):
        folder, me = Path(tempfile.mkdtemp(prefix="apps-")), os.getuid()
        def app(name, says):
            path = folder/f"{name} 1.app/Contents/MacOS/ghostty"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"\0"*5000+says+b"\0")
            return path
        stamp = lambda at: time.strftime("%a %b %e %H:%M:%S %Y", time.localtime(at))
        new, old = (app(*x) for x in (("New", b"reloading configuration in response to SIGUSR2"), ("Old", b"reload")))
        now = new.stat().st_mtime+1
        rows = [(11, me, now+60, new), (12, me, now+60, old), (13, me+1, now+60, new), (14, me, now-3600, new), (15, me, now+60, "/usr/bin/ghostty"),
                (16, me, now+60, folder/"Gone.app/Contents/MacOS/ghostty"), (17, me, now+118, new), (18, me, now+60, str(new)+"-helper")]
        table = "".join(f"{pid:>5} {uid:>5} {stamp(at)}     {path}\n" for pid, uid, at, path in rows)
        with (patch.object(look.subprocess, "run", return_value=SimpleNamespace(stdout=table)), patch.object(look.time, "time", lambda: now+120)):
            self.assertEqual(fakes.LISTENERS(), [11], "14 was replaced since its start, 17 has only just begun")
        heard = []
        with patch.object(look, "listeners", lambda: [11]), patch.object(look.os, "kill", lambda *a: heard.append(a)):
            self.assertTrue(fakes.TELL())
        self.assertEqual(heard, [(11, look.signal.SIGUSR2)])
        with patch.object(look, "listeners", lambda: [11]), patch.object(look.os, "kill", side_effect=ProcessLookupError):
            self.assertFalse(fakes.TELL())

    def test_the_page_says_so(self):
        for size in PLACES:
            fakes.fresh()
            world = self.world(quiet(), *size).key(",", "right")
            self.assertEqual(world.calls, [("reload",)])
            self.assertNotIn(settings_page.BY_HAND, world.text())
            with patch.object(look, "tell", lambda: False):
                world.key("right")
                self.assertIn(settings_page.BY_HAND, world.text(), size)
                self.whole(world, size)
            world.settle(11)
            self.assertNotIn(settings_page.BY_HAND, world.text())
            world.key("down", "down", "right")
            self.assertEqual(world.calls, [("reload",)], "Ghostty has nothing to do with the sky")

    def test_waiting_for_ghostty_is_not_a_lost_herdr(self):
        world = self.world(quiet()).key(",")
        world.hands.stuck = True
        world.key("right", "right", "right")
        self.assertEqual(sum(job.name == "reload" for job in world.hands.open), 1, "only the last one counts")
        world.hands.log.clear()
        world.desk.next = 0
        later(1)
        world.turn()
        self.assertNotIn("look", world.hands.log)
        world.hands.release()
        world.settle(1)
        self.assertIn("look", world.hands.log)
        self.assertFalse(world.desk.stale)


class Settings(Page):
    def test_every_row_at_every_size(self):
        for size in PLACES:
            world = self.world(quiet(), *size).key(",")
            page = world.desk.subpage
            keys = [key for key, *_ in page.rows() if key]
            self.assertEqual(len(keys), 15)
            for key in keys:
                self.assertEqual(page.here(), key, size)
                self.whole(world, (size, key))
                line = next(row for row in world.text().split("\n") if paint.HERE in row)
                self.assertIn(page.value(key)[0], line, (size, key))
                self.assertIn(paint.fit(page.says(key), size[0]-2)[:12], world.text(), (size, key))
                for k in ("right", "left"):
                    world.key(*[k]*(key != "phone"))
                    self.whole(world, (size, key, k))
                world.key("down")
            self.assertEqual(page.here(), keys[0], "around")
            self.assertEqual(world.key("up").desk.subpage.here(), "phone")
            self.assertEqual(world.key("enter").desk.view, "phone")
            world.key("esc")
            self.assertEqual((world.desk.view, world.desk.faults), ("", []))

    def test_a_choice_holds_at_once_and_after_leaving(self):
        for size in ((160, 44), (60, 20), (46, 26)):
            fakes.fresh()
            world = self.world(quiet(), *size).key(",", "right")
            self.assertIn("牧场 黄昏", world.text())
            self.assertEqual((look.read()["wallpaper"], world.desk.sky.paper), ("dusk", ("dusk", .34)))
            world.key("down", "left", "esc")
            self.assertEqual((look.read()["strength"], world.desk.sky.paper, world.desk.view), ("light", ("dusk", .22), ""))
            self.assertEqual(self.world(quiet(), *size).desk.settings, world.desk.settings, "after a restart")
            world.key(",", *["down"]*6, "z")
            self.assertEqual((world.desk.subpage.here(), look.read()["strength"]), ("strength", "medium"), "it shows what it has taken back")
            world.key("Z", "z")
            self.assertEqual(look.read()["wallpaper"], "night")
            self.assertIn("没有可以撤回的", world.text())

    def test_all_the_way_round(self):
        world = self.world(quiet()).key(",")
        for key in [key for key, *_ in world.desk.subpage.rows() if key][:-1]:
            values = [v for v, _ in look.options(key, world.desk.settings)]
            seen = []
            for _ in values:
                seen.append(world.desk.settings[key])
                world.key("right")
            self.assertEqual((sorted(seen), world.desk.settings[key]), (sorted(values), seen[0]), key)
            world.key("left", "right", "down")

    def test_by_click(self):
        for size in ((160, 44), (80, 24), (46, 26), (92, 20)):
            fakes.fresh()
            world = self.world(quiet(), *size)
            world.click("settings").click("row:sky").click("right")
            self.assertEqual(look.read()["sky"], "off", size)
            world.click("left").click("row:strength").click("left").click("z")
            self.assertEqual((look.read()["sky"], look.read()["strength"]), ("on", "medium"))
            world.click("esc")
            self.assertEqual(world.desk.view, "")

    def test_unknown_keys(self):
        world = self.world(quiet()).key(",").settle()
        world.output = ""
        world.key("x", "7", "y", "n")
        self.assertEqual((world.output, world.calls, self.file.exists()), ("", [], False))

    def test_without_ghostty(self):
        os.environ["HERDR_GHOSTTY"] = "/nonexistent/ghostty"
        for size in PLACES:
            world = self.world(quiet(), *size).key(",")
            self.assertIn("没有找到 Ghostty", world.text())
            self.assertNotIn("壁纸  ", world.text())
            self.assertEqual(world.desk.subpage.here(), "sky")
            world.key("right", "left", "z", "z", "down", "right", "esc")
            self.assertEqual(world.calls, [])
            self.whole(world, size)
        self.assertEqual(look.main(["set", "wallpaper", "dusk"]), dict(error="unknown"))
        self.assertFalse(Path("/nonexistent").exists())

    def test_a_full_disk(self):
        with patch.object(look, "write", side_effect=OSError):
            world = self.world(quiet()).key(",", "right")
            self.assertIn("没能保存", world.text())
            self.assertIn("牧场 夜", world.text())
            world.key("esc", "p")
            self.assertEqual(world.desk.access, "full")

    def test_the_sky_of_the_home(self):
        world = self.world(quiet())
        self.assertTrue(world.desk.page.sky)
        rows = world.text()
        world.key(",", "down", "down", "right", "esc")
        self.assertFalse(world.desk.page.sky)
        bare = lambda text: re.sub("[▀▄]", " ", text)
        self.assertEqual([r.rstrip() for r in bare(world.text()).split("\n")], [r.rstrip() for r in bare(rows).split("\n")], "all else stays")

    def test_another_program_has_changed_it(self):
        world = self.world(quiet())
        look.put(dict(wallpaper="dawn", sky="off") | {"codex.access": "ask"})
        world.settle(31)
        self.assertEqual((world.desk.sky.paper[0], world.desk.page.sky, world.desk.access), ("dawn", None, "mixed"))
        self.assertIn("分别设定", world.text())
        self.assertEqual(world.key("p").desk.access, "ask", "from there first to the careful one")


class New(Page):
    """What new sessions start with."""

    def test_the_home_starts_them_so(self):
        look.put({"claude.model": "opus", "claude.effort": "xhigh", "agy.model": "", "agy.access": "ask"})
        world = self.world(quiet())
        for key, how in (("A", dict(access="full", model="opus", effort="xhigh")), ("C", dict(access="full")), ("G", dict(access="ask")), ("T", {})):
            world.key(key).settle(1)
            self.assertEqual(world.how[-1], how)

    def test_down_to_the_bridge(self):
        folder = Path(tempfile.mkdtemp(prefix="bridge-"))
        (folder/"desk_launch.py").write_text(f"import sys\nopen({str(folder/'heard')!r}, 'w').write(sys.stdin.read())\nprint('{{\"pane_id\": \"w1:p9\"}}')\n")
        opts = dict(workspace_id="w1", focus=True, cwd="/")
        with patch.dict(os.environ, HERDR_DESK_BRIDGE=str(folder)):
            for engine in ({}, dict(model="opus", effort="high")):
                self.assertEqual(runtime._start_assistant("claude", "ask", opts, engine), "w1:p9")
                self.assertEqual(json.loads((folder/"heard").read_text()), dict(kind="claude", access="ask", options=opts, **engine))

    def test_the_assistant_does_not_take_it(self):
        def refuse(*_, **how):
            raise runtime.DeskError("engine")
        world = self.world(quiet())
        with patch.object(desk_module, "launch", refuse):
            self.assertIn("模型或思考深度现在用不了", world.key("A").settle().text())

    def test_antigravity_is_asked_itself(self):
        folder = Path(tempfile.mkdtemp(prefix="agy-"))
        program(folder/"agy", '[ "$1" = models ] || exit 1\nprintf "Fetching available models...\\ngemini-4-neon-high\\tGemini Neon (High)\\n'
                'gemini-4-neon-low\\tGemini Neon (Low)\\ngemini-pro-orchestrator\\tOrchestrator (Carbon)\\nclaude-opus-5-5-low\\tClaude Opus 5.5 (Low)\\n"')
        with patch.dict(look.MODELS, agy=[]), patch.dict(os.environ, PATH=f"{folder}:/usr/bin:/bin"):
            self.assertEqual(look.options("agy.model", look.read()), [("", "跟随助手")])
            fakes.ASK()
            self.assertEqual(look.options("agy.model", look.read()), [("", "跟随助手"), ("gemini-4-neon", "Gemini Neon"),
                             ("gemini-pro-orchestrator", "Orchestrator (Carbon)"), ("claude-opus-5-5", "Claude Opus 5.5")])
            look.put({"agy.model": "gemini-4-neon"})
            self.assertEqual([v for v, _ in look.options("agy.effort", look.read())], ["", "low", "high"])
            program(folder/"agy", "exit 1")
            look.MODELS["agy"] = []
            fakes.ASK()
            self.assertEqual(look.MODELS["agy"], [])
            self.assertEqual(look.options("agy.model", look.read()), [("", "跟随助手"), ("gemini-4-neon", "gemini-4-neon")])

    def test_the_answer_of_antigravity_counts_for_a_day(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tool = folder/"agy"
        tool.write_text("#!/bin/sh\necho asked >> \"$0.log\"\nprintf 'gemini-4-neon-low\\tGemini Neon (Low)\\n'\n")
        tool.chmod(0o755)
        asked = lambda: len((folder/"agy.log").read_text().splitlines())
        with patch.dict(look.MODELS, agy=[]), patch.dict(os.environ, PATH=f"{folder}:/usr/bin:/bin", HERDR_DESK_STATE=str(folder/"state")):
            for times, change in enumerate((lambda: None, lambda: os.utime(tool, (1, 1)), lambda: self.old(folder/"state")), 1):
                change()
                for _ in range(2):
                    look.MODELS["agy"] = []
                    fakes.ASK()
                    self.assertEqual(look.MODELS["agy"], [dict(model="gemini-4-neon", label="Gemini Neon", efforts=["low"])])
                self.assertEqual(asked(), times)

    def old(self, state):
        file = state/look.ANSWER
        file.write_text(json.dumps(json.loads(file.read_text()) | dict(at=time.time()-90000)))

    def test_what_the_page_says_meanwhile(self):
        with patch.dict(look.MODELS, agy=[]):
            world = self.world(quiet())
            with patch.object(look, "ask_agy", lambda: None):
                world.key(",")
                world.desk.subpage.asking.join()
                self.assertIn("现在问不到", world.key("down").text())
                self.assertEqual(world.text().count("现在问不到"), 2)


class Program(Page):
    """The same without an interface."""

    def test_answers(self):
        World(quiet())                              # puts the stand-ins in place
        with patch.object(look, "tell", lambda: False):
            self.assertEqual(look.main(["set", "wallpaper", "dusk"]), dict(changed=dict(wallpaper="dusk"), reloaded=False))
        self.assertEqual(look.main(["set", "claude.effort", "high"]), dict(changed={"claude.effort": "high"}))
        self.assertEqual(look.main(["set", "claude.effort", "high"]), dict(changed={}))
        self.assertEqual(look.main(["get", "wallpaper"]), dict(wallpaper="dusk"))
        self.assertEqual(look.main(["get"]), look.read())
        self.assertEqual(look.main(["undo"]), dict(changed={"claude.effort": ""}))
        for wrong in ([], ["get", "font"], ["set", "font", "9"], ["set", "wallpaper", "../../x.png"], ["set", "claude.model", "--help"], ["set", "sky"], ["what"]):
            self.assertEqual(look.main(wrong), dict(error="unknown"), wrong)
        self.assertEqual((look.main(["undo"])["changed"], look.main(["undo"])), (dict(wallpaper="night"), dict(error="nothing")))
        with patch.object(look, "write", side_effect=OSError):
            self.assertEqual(look.main(["set", "sky", "off"]), dict(error="unsaved"))
        rows = {row["key"]: row for row in look.main(["list"])["settings"]}
        self.assertEqual(list(rows), list(look.read()))
        self.assertEqual((rows["claude.model"]["label"], rows["wallpaper"]["value"]), ("Claude Code 模型", "night"))
        self.assertEqual(rows["agy.model"]["options"][:2], [dict(value="", label="跟随助手"), dict(value="gemini-4-neon", label="Gemini Neon")])

    def test_from_the_command_line(self):
        run = lambda *args: subprocess.run([sys.executable, "-I", "-B", look.__file__, *args], capture_output=True, text=True, timeout=20, cwd="/")
        self.assertEqual(json.loads(run("set", "sky", "off").stdout), dict(changed=dict(sky="off")))
        self.assertEqual(json.loads(run("get", "sky").stdout), dict(sky="off"))
        self.assertEqual((run("nonsense").returncode, json.loads(run("nonsense").stdout)), (1, dict(error="unknown")))


class Wallpapers(unittest.TestCase):
    def test_words_stand_on_them(self):
        """Quiet words keep 4.5:1 at every strength on every patch of the size of a letter, but the lit window and stars."""
        drawn = {paper: make.draw(hour) for paper, hour in dict(night="night", dusk="dusk", dawn="dawn").items()}
        ground, quiet_ = make.rgb(paint.BG), lum(paint.QUIET)+.05
        for paper, g in drawn.items():
            for name, much in look.STRENGTHS.values():
                bad = []
                for y in range(0, make.H-5, 6):
                    for x in range(0, make.W-2, 3):
                        patch_ = [sum(g[y+j][x+i][k] for j in range(6) for i in range(3))/18 for k in range(3)]
                        tone = "".join(f"{round(a*(1-much)+b*much):02x}" for a, b in zip(ground, patch_))
                        if quiet_/(lum(tone)+.05) < 4.5:
                            bad.append((x, y, tone))
                self.assertLess(len(bad), 6, (paper, name, bad[:9]))

    def test_the_files_are_what_is_drawn(self):
        """The night is the picture that the user has liked, to the last pixel."""
        folder = Path(tempfile.mkdtemp(prefix="paper-"))
        for hour, (_, name) in zip(("night", "dusk", "dawn"), look.PAPERS.values()):
            make.png(make.draw(hour), folder/name)
            self.assertEqual((folder/name).read_bytes(), (WALLPAPER/name).read_bytes(), hour)
        self.assertEqual(set(sky.BEHIND), set(look.PAPERS))
        self.assertEqual(sky.behind(.7, "night", .34), "242747")
        self.assertEqual({sky.behind(f/9, "plain", .34) for f in range(10)}, {paint.BG})
        self.assertGreater(contrast(paint.QUIET, sky.behind(.75, "dusk", .22)), contrast(paint.QUIET, sky.behind(.75, "dusk", .34)))


if __name__ == "__main__":
    unittest.main()
