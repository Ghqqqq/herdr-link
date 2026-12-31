"""Run the real CLI and Darwin swaps. Only the external apps and server are doubles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import plistlib
import signal
import socketserver
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from install_mac import APP, KEEP, STEPS, Installer, digest, legacy_template, merge, state_hash, swap
from package import BUNDLE, DESK_FILES, DESK_VERSION, HERE, manifest
from probe import Failure, scratch, temporary

CLI = HERE / "install-mac.zsh"
MARK = "Herdr · 首页"
PANEL = "HerdrPanel.app"
CONFIG = b'# preserved exactly\n[ui]\nsidebar_width = 42\n[[keys.command]]\nkey = "prefix+shift+a"\ncommand = "my own"\ntype = "shell"\n'
MENU = """#!/bin/zsh -f
set -eu
d=$HOME/..
s=$HOME/.config/herdr/iphone-net/status.json
case $1 in
 running) cat "$d/running" ;;
 quit) echo 0 >"$d/running"; echo '{}' >"$s"; echo 1 ;;
 start)
    mkdir -p "${s:h}"
    v=$(cat "$HOME/Applications/Herdr Link.app/id")
    if [[ $v == 3.0 && -f $d/fail-start ]]; then exit 5; fi
    if [[ $v == 3.0 && -f $d/fail-health ]]; then v=0; fi
    echo 1 >"$d/running"
    cp "$d/$v" "$s" ;;
 *) exit 7 ;;
esac
"""
HERDR = """#!/bin/zsh -f
set -eu
[[ "$*" == 'server reload-config' && $HERDR_SOCKET_PATH == "$HOME/.config/herdr/herdr.sock" ]]
if [[ -f $HOME/../fail-reload && $(cat "$HOME/Applications/Herdr Link.app/id") == 3.0 ]]; then exit 8; fi
echo reload >>"$HOME/../reloads"
"""
WORKER = """import json,os,sys
assert os.environ['HERDR_LINK_STATE'].endswith('/work/ledger')
for line in sys.stdin:
    req=json.loads(line)
    if req['type']=='conn.open':
        print(json.dumps(dict(type='welcome',conn=1)),flush=True)
        print(json.dumps(dict(type='inbox',conn=1,sessions=[dict(id='term_keep')])),flush=True)
    if req['type']=='ping':
        print(json.dumps(dict(type='pong',conn=1,t=req['t'])),flush=True)
"""


def put(path, data="", mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    if mode:
        path.chmod(mode)


def app(folder, ver):
    put(folder / "id", ver)
    put(folder / "Contents/Info.plist", plistlib.dumps(dict(
        CFBundleIdentifier=BUNDLE, CFBundleShortVersionString=ver, CFBundleExecutable="HerdrLink")))
    put(folder / "Contents/Resources/Bridge/worker.py", WORKER)
    put(folder / "Contents/Resources/Bridge/desk_launch.py")
    put(folder / "Contents/Resources/Phone/phone_api.py")


def panel(folder, content):
    put(folder / PANEL / "Contents/Info.plist", plistlib.dumps(dict(
        CFBundleIdentifier="local.ghostty.herdr-panel", CFBundleExecutable="HerdrPanel")))
    put(folder / PANEL / "Contents/MacOS/HerdrPanel", content, 0o700)


def pane(key, home):
    return dict(pane_id=key, tab_id="tab_" + key, workspace_id="w", terminal_id="term_" + key,
                tokens={"hd_home": "1"} if home else {}, label=MARK if home else "leave alone",
                agent=None if home else "claude")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        obj = json.loads(self.rfile.readline())
        value = self.server.double.reply(obj["method"], **obj["params"])
        self.wfile.write(json.dumps(dict(result=value)).encode() + b"\n")


@contextmanager
def control(f, state="Running", info=""):
    class State(socketserver.StreamRequestHandler):
        def handle(self):
            report = dict(type="state", version="3.0", state=state, enabled=False, info=info)
            self.wfile.write(json.dumps(report).encode() + b"\n")

    with socketserver.UnixStreamServer(str(f.net / "control.sock"), State) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.025,), daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join(2)


class Double:
    def __init__(self, missing=False):
        self.top = scratch(socket_suffix="home/.config/herdr/iphone-net/control.sock")
        self.home = self.top / "home"
        self.root = self.home / ".config/herdr"
        self.net = self.root / "iphone-net"
        self.out = self.top / "out/20261226-081010-000000"
        self.panes = {"keep": pane("keep", False)}
        self.focus = "keep"
        self.events = []
        self.next = 0
        self.labels = {}
        self.bad = False
        self.screens = []
        self.views = []
        self.foreign = set()
        self.through = {}  # pane -> what its bridge is started through
        if not missing:
            self.panes["old"] = pane("old", True)
        (self.top / "work").mkdir()
        put(self.top / ".herdr-release-test")
        put(self.top / "bin/menu", MENU, 0o700)
        put(self.top / "bin/herdr", HERDR, 0o700)
        put(self.top / "running", "1")
        for version in ["2.3", "3.0", "0"]:
            put(self.top / version, json.dumps(dict(version=version, enabled=True, state="Running",
                webReady=True, attached=False, herdrAvailable=True)))
        put(self.net / "status.json", (self.top / "2.3").read_bytes())
        put(self.net / "access.json", json.dumps(dict(owner=12, device="DONOTLOG", enabled=True)))
        put(self.net / "tailscaled.state", "PRIVATE-CONTENT")
        put(self.root / "config.toml", CONFIG)
        put(self.root / "desk/desk.py", "old code")
        put(self.root / "desk-state/replies-7", "0")
        put(self.root / "desk/VERSION", "Herdr Dusk 2.4.1 · Afterglow")
        for n in KEEP:
            put(self.root / "desk" / n, "preserve " + n)
        app(self.home / "Applications" / APP, "2.3")
        app(self.out / APP, "3.0")
        contents = self.out / APP / "Contents"
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        info.update(HerdrHostVersion="3.0", CFBundleShortVersionString="3.6.0", CFBundleVersion="21")
        put(contents / "Info.plist", plistlib.dumps(info))
        put(contents / "Resources/build.json", json.dumps(dict(version="3.6.0", number=21, source="0123456789ab", tested=True)))
        panel(self.out, "new panel")
        for name in DESK_FILES:
            put(self.out / "desk" / name)
            if name.startswith("bridge/") and name != "bridge/worker.py":
                put(self.out / APP / "Contents/Resources/Bridge" / name.removeprefix("bridge/"))
        put(self.out / "desk/VERSION", DESK_VERSION)
        put(self.out / "desk/desk.py", "new code")
        put(self.out / "desk/bridge/worker.py", WORKER)
        put(self.out / "desk/bridge/desk_launch.py")
        put(self.out / "desk/assets/scene.json", "{}")
        put(self.out / "desk/.zshenv", "replacement")
        put(self.out / "desk/AccountBridge", "new helper", 0o700)
        put(self.out / "desk/LICENSE-SwitcherCore.txt", "new license")
        put(self.out / "config.toml", (HERE.parent / "mac/desktop/config.toml").read_bytes())
        put(self.out / "ready.json", json.dumps(manifest(self.out)))
        self.before = self.tree()

    def tree(self):
        return {str(p.relative_to(self.home)): digest(p) for p in self.home.rglob("*")
                if "backups" not in p.parts and p.is_file()}

    def reply(self, method, **params):
        key = params.get("pane_id")
        self.events.append((method, key))
        if method == "session.snapshot":
            return dict(snapshot=dict(panes=list(self.panes.values()), focused_pane_id=self.focus,
                        tabs=[dict(tab_id=p["tab_id"], label=self.labels.get(p["tab_id"], "首页"))
                              for p in self.panes.values()]))
        if method == "tab.create":
            self.launch_env = params["env"]
            self.next += 1
            key = f"h{self.next}"
            p = self.panes[key] = pane(key, True)
            self.labels[p["tab_id"]] = params["label"]
            # A home starts its bridge the way the files of that moment do.
            script = self.root / "desk/desktop_bridge.py"
            self.through[key] = [str(script)] if script.exists() else []
            return dict(root_pane=p, tab=dict(tab_id=p["tab_id"]))
        if method == "pane.process_info":
            desk = self.root / "desk"
            leader = dict(pid=7, name="Python", argv=["Python", "-I", str(desk / "desk.py"), "page"])
            worker = dict(pid=8, name="Python", argv=["Python", "-I", "-B", *self.through.get(key, ()),
                                                      str(desk / "bridge/worker.py")])
            if key in self.foreign:
                leader = dict(pid=7, name="vim", argv=["vim", "draft"])
            return dict(process_info=dict(shell_pid=7, foreground_process_group_id=7,
                                          foreground_processes=[leader, worker]))
        if method == "pane.read":
            if (self.root / "desk/VERSION").read_text() == DESK_VERSION:
                text = "Traceback" if self.bad else "需要你  进行中  最近   新开"
                if self.screens:
                    text = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
            else:
                text = "Herdr · 任务看板 继续工作"
            self.views.append(text)
            return dict(read=dict(text=text))
        if method == "pane.close":
            self.panes.pop(key)
        elif method == "tab.rename":
            self.labels[params["tab_id"]] = params["label"]
        elif method == "pane.focus":
            self.focus = key
        elif method not in {"pane.rename", "tab.move"}:
            raise AssertionError(method)
        return {}

    def run(self, *args, crash="", answer=""):
        return subprocess.run([CLI, *args], input=answer, capture_output=True, text=True, timeout=15,
                              env=dict(HOME=str(self.home), HERDR_TEST_ROOT=str(self.top),
                                       HERDR_TEST_KILL=crash, PATH="/usr/bin:/bin"))

    def backup(self):
        return max((self.root / "backups").iterdir())


@contextmanager
def fake(missing=False, *, fresh=False):
    f = Double(missing)
    if fresh:
        f.home.rename(f.top / "unused")
        f.root.mkdir(parents=True)
        f.panes.pop("old", None)
        put(f.root / "desk-state/replies-7", "0")
        put(f.top / "running", "0")
        put(f.top / "3.0", json.dumps(dict(version="3.0", enabled=False, state="NeedsLogin",
                                           webReady=False, attached=False, herdrAvailable=True)))
        f.before = f.tree()
    with temporary(f.top), socketserver.UnixStreamServer(str(f.root / "herdr.sock"), Handler) as server:
        server.double = f
        t = threading.Thread(target=server.serve_forever, args=(0.025,), daemon=True)
        t.start()
        try:
            yield f
        finally:
            server.shutdown()
            t.join(2)


class Install(unittest.TestCase):
    def test_legacy_replies_require_consent_before_apply_and_rollback(self):
        with fake() as f:
            flag = f.root / "desk-state/replies-7"
            flag.rename(f.top / "unused-flag")
            for args in (("--apply",), ("--rollback",)):
                if args[0] == "--rollback":
                    args += (f.backup(),)
                before, panes = f.tree(), set(f.panes)
                for answer in ("", "n\n"):
                    result = f.run(*args, answer=answer)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("没发出的回复", result.stdout)
                    self.assertEqual((f.tree(), set(f.panes)), (before, panes))
                self.ok(f.run(*args, answer="y\n"))

    def test_unsent_reply_stops_apply_and_rollback_before_the_swap(self):
        with fake() as f:
            flag = f.root / "desk-state/replies-7"
            for args in (("--apply",), ("--rollback",)):
                if args[0] == "--rollback":
                    args += (f.backup(),)
                flag.write_bytes(b"1")
                before, panes = f.tree(), set(f.panes)
                result = f.run(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("没发出的回复", result.stderr)
                self.assertEqual((f.tree(), set(f.panes)), (before, panes))
                flag.write_bytes(b"0")
                self.ok(f.run(*args, answer=""))

    def test_reply_appearing_during_swap_protects_original_pane(self):
        with fake() as f:
            reply = f.reply
            closing = False
            def change(method, **params):
                nonlocal closing
                if method == "tab.create":
                    put(f.root / "desk-state/replies-9", "0")
                if method == "pane.process_info" and params["pane_id"] == "old" and "h1" in f.panes:
                    closing = True
                if method == "session.snapshot" and closing:
                    put(f.root / "desk-state/replies-7", "1")
                    closing = False
                value = reply(method, **params)
                if method == "pane.process_info" and params["pane_id"] == "h1":
                    info = value["process_info"]
                    info["shell_pid"] = info["foreground_process_group_id"] = info["foreground_processes"][0]["pid"] = 9
                return value
            f.reply = change
            result = f.run("--apply")
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(("pane.close", "old"), f.events)
            self.assertEqual(set(f.panes), {"keep", "old"})
            self.assertTrue((f.backup() / "restored").exists())

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def unchanged(self, f):
        self.assertEqual(f.tree(), f.before)
        self.assertEqual((f.top / "running").read_text().strip(), "1")
        self.assertEqual(f.focus, "keep")
        self.assertEqual(f.panes["keep"], pane("keep", False))
        self.assertFalse(any(k == "keep" for m, k in f.events))
        self.assertEqual(len(f.panes), 2)

    def test_review_stopped_in_memory_never_reloads_saved_grant(self):
        for action in ("--check", "--apply", "--rollback", "interrupted"):
            with self.subTest(action=action), fake() as f:
                app(f.home / "Applications" / APP, "3.0")
                status = f.net / "status.json"
                put(status, (f.top / "3.0").read_bytes())
                if action == "--rollback":
                    self.ok(f.run("--apply"))
                if action == "interrupted":
                    self.assertEqual(f.run("--apply", crash="新菜单已启动").returncode, -signal.SIGKILL)
                # The same write failure left both the grant and the summary enabled.
                before = f.tree()
                grant = (f.net / "access.json").read_bytes()
                with control(f, info="本次访问已停止，但重启后授权可能恢复。"):
                    if action in ("--check", "--apply"):
                        result = f.run(action)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("授权", result.stderr)
                        self.assertEqual(f.tree(), before)
                        self.assertEqual((f.top / "running").read_text().strip(), "1")
                    else:
                        result = f.run("--rollback", f.backup())
                        self.ok(result)
                        self.assertTrue((f.backup() / "restored").exists())
                        self.assertEqual((f.root / "config.toml").read_bytes(), CONFIG)
                        self.assertEqual((f.root / "desk/desk.py").read_text(), "old code")
                        self.assertEqual((f.top / "running").read_text().strip(), "0")
                        self.assertTrue((f.net / "closed").exists())
                        self.assertIn("打开接入", result.stdout)
                self.assertEqual((f.net / "access.json").read_bytes(), grant)

    def test_startup_failure_restores_files_and_restarts_previous_host(self):
        for state in ("Starting", "NeedsLogin", "Running"):
            for manual in (False, True):
                with self.subTest(state=state, manual=manual), fake() as f, control(f, state):
                    healthy = (f.top / "3.0").read_bytes()
                    report = dict(json.loads(healthy), state=state, enabled=False, webReady=False, eligiblePhones=0)
                    put(f.top / "3.0", json.dumps(report))
                    if manual:
                        self.assertEqual(f.run("--apply", crash="配置已重新加载").returncode, -signal.SIGKILL)
                        result = f.run("--rollback", f.backup())
                        self.ok(result)
                    else:
                        result = f.run("--apply")
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("未就绪", result.stderr)
                    self.assertIn("回滚完成", result.stdout)
                    self.assertTrue((f.backup() / "restored").exists())
                    self.unchanged(f)
                    put(f.top / "3.0", healthy)
                    self.ok(f.run("--check"))

    def test_unreadable_grant_does_not_block_file_recovery(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            put(f.net / "access.json", "{")
            (f.net / "access.json").chmod(0)
            folder = f.backup()
            result = f.run("--rollback", folder)
            (f.net / "access.json").chmod(0o600)
            self.ok(result)
            self.assertTrue((folder / "restored").exists())
            self.assertEqual((f.home / "Applications" / APP / "id").read_text(), "2.3")
            self.assertEqual((f.root / "config.toml").read_bytes(), CONFIG)
            self.assertEqual((f.root / "desk/desk.py").read_text(), "old code")
            self.assertEqual((f.net / "access.json").read_text(), "{")
            self.assertEqual((f.top / "running").read_text().strip(), "0")
            self.assertTrue((f.net / "closed").exists())
            self.assertIn("打开接入", result.stdout)
            self.ok(f.run("--check"))

    def test_failed_host_summary_does_not_block_file_recovery(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            put(f.net / "status.json", "{")
            self.ok(f.run("--rollback", f.backup()))
            self.unchanged(f)

    def test_rollback_keeps_unsaved_stop_across_interruption(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            folder = f.backup()
            with control(f, info="本次访问已停止，但重启后授权可能恢复。"):
                result = f.run("--rollback", folder, crash="新菜单已退出")
            self.assertEqual(result.returncode, -signal.SIGKILL)
            self.assertTrue((f.net / "closed").exists())
            self.ok(f.run("--rollback", folder))
            self.assertEqual((f.top / "running").read_text().strip(), "0")
            self.assertEqual((f.root / "config.toml").read_bytes(), CONFIG)

    def test_menu_failure_does_not_block_file_recovery(self):
        for action in ("quit", "start"):
            with self.subTest(action=action), fake() as f:
                self.ok(f.run("--apply"))
                folder = f.backup()
                put(f.top / "bin/menu", MENU.replace("case $1 in", f"[[ $1 != {action} ]] || exit 6\ncase $1 in"))
                result = f.run("--rollback", folder)
                self.ok(result)
                self.assertIn("菜单" if action == "quit" else "主机", result.stdout)
                self.assertTrue((folder / "restored").exists())
                self.assertEqual((f.home / "Applications" / APP / "id").read_text(), "2.3")
                self.assertEqual((f.root / "config.toml").read_bytes(), CONFIG)
                self.assertEqual((f.root / "desk/desk.py").read_text(), "old code")

    def test_reinstall_with_retained_grant_persists_closed_marker(self):
        with fake(fresh=True) as f:
            put(f.net / "access.json", json.dumps(dict(owner=12, device="saved", enabled=True)))
            put(f.net / "tailscaled.state", "retained")
            grant = (f.net / "access.json").read_bytes()
            self.ok(f.run("--check"))
            marker = f.net / "closed"
            self.assertFalse(marker.exists())
            first = f.run("--apply")
            self.ok(first)
            self.assertTrue(marker.exists())
            self.assertEqual(marker.read_bytes(), b"")
            self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
            self.assertIn("打开接入", first.stdout)
            self.ok(f.run("--apply"))
            self.ok(f.run("--rollback", f.backup()))
            self.assertTrue(marker.exists())
            self.assertEqual((f.net / "access.json").read_bytes(), grant)
            self.assertEqual((f.top / "running").read_text().strip(), "0")

    def test_review_closed_reinstall_and_update(self):
        for fresh in (True, False):
            with self.subTest(fresh=fresh), fake(fresh=fresh) as f:
                if not fresh:
                    app(f.home / "Applications" / APP, "3.0")
                    put(f.root / "desk/VERSION", DESK_VERSION)
                put(f.top / "running", "0")
                put(f.net / "status.json", "{}")
                put(f.net / "closed")
                before = state_hash(f.net)
                for _ in range(2):
                    self.ok(f.run("--check"))
                    result = f.run("--apply")
                    self.ok(result)
                    self.assertIn("关闭", result.stdout)
                    self.assertTrue(f.views)
                    self.assertEqual((f.top / "running").read_text().strip(), "0")
                    self.assertEqual(state_hash(f.net), before)
                self.ok(f.run("--rollback", f.backup()))
                self.assertEqual((f.top / "running").read_text().strip(), "0")
                self.assertEqual(state_hash(f.net), before)

    def test_review_atomic_editor_save_at_swap(self):
        with fake() as f:
            path = f.root / "config.toml"
            edit = CONFIG.replace(b"42", b"41 # editor")
            def race(one, two, **kwargs):
                if one == path and path.read_bytes() == CONFIG:
                    put(f.top / "edit", edit)
                    (f.top / "edit").replace(path)
                swap(one, two, **kwargs)
            with patch.dict(os.environ, HOME=str(f.home), HERDR_TEST_ROOT=str(f.top)), \
                    patch("install_mac.swap", side_effect=race), patch("builtins.print"):
                with self.assertRaisesRegex(Failure, "交换时配置"):
                    Installer(False).apply()
            self.assertEqual(path.read_bytes(), edit)
            self.assertTrue((f.backup() / "restored").exists())
            self.ok(f.run("--rollback", f.backup()))
            self.ok(f.run("--apply"))
            self.assertTrue(path.read_bytes().startswith(edit))

    def test_review_interrupted_undo_rebuilds_draft_after_save(self):
        for atomic in (True, False):
            with self.subTest(atomic=atomic), fake() as f:
                path = f.root / "config.toml"
                self.ok(f.run("--apply"))
                folder = f.backup()
                put(path, path.read_bytes() + b"\n# first\n")
                with patch.dict(os.environ, HOME=str(f.home), HERDR_TEST_ROOT=str(f.top)), \
                        patch("install_mac.swap", side_effect=KeyboardInterrupt), patch("builtins.print"):
                    with self.assertRaises(KeyboardInterrupt):
                        Installer(False).rollback(folder)
                self.assertTrue((folder / "undo.json").exists())
                saved = f.top / "editor" if atomic else path
                put(saved, path.read_bytes().replace(b"42", b"41 # second"))
                if atomic:
                    saved.replace(path)
                self.ok(f.run("--rollback", folder))
                self.assertEqual(path.read_bytes(), CONFIG.replace(b"42", b"41 # second") + b"\n# first\n")
                self.ok(f.run("--apply"))

    def test_review_killed_during_rollback_swap_after_editor_save(self):
        for draft in (True, False):
            with self.subTest(draft=draft), fake() as f:
                path = f.root / "config.toml"
                self.ok(f.run("--apply"))
                folder = f.backup()
                extra = b"\n# first\n" if draft else b""
                put(path, path.read_bytes() + extra)
                def race(one, two):
                    self.assertEqual(one, path)
                    self.assertEqual(two.name, "undo.toml" if draft else "config.toml")
                    put(path, path.read_bytes().replace(b"42", b"41 # late"))
                    swap(one, two)
                    raise KeyboardInterrupt
                with patch.dict(os.environ, HOME=str(f.home), HERDR_TEST_ROOT=str(f.top)), \
                        patch("install_mac.swap", side_effect=race), patch("builtins.print"):
                    with self.assertRaises(KeyboardInterrupt):
                        Installer(False).rollback(folder)
                self.ok(f.run("--rollback", folder))
                self.assertEqual(path.read_bytes(), CONFIG.replace(b"42", b"41 # late") + extra)

    def test_review_surviving_original_on_subpage(self):
        for page in ("手机", "账号与用量", "设置"):
            with self.subTest(page=page), fake() as f:
                app(f.home / "Applications" / APP, "3.0")
                put(f.net / "status.json", (f.top / "3.0").read_bytes())
                put(f.root / "desk/VERSION", DESK_VERSION)
                self.assertEqual(f.run("--apply", crash="新首页已创建").returncode, -signal.SIGKILL)
                f.screens = [page + "   ‹ Q 返回"]
                self.ok(f.run("--rollback", f.backup()))
                self.assertNotIn(("pane.read", "old"), f.events)
                self.assertEqual(set(f.panes), {"keep", "old"})
                self.ok(f.run("--check"))

    def test_review_legacy_shortcuts_without_live(self):
        template = legacy_template(live=False)
        # The exact template from 0887840, before Live.
        self.assertEqual(hashlib.sha256(template).hexdigest(),
                         "c3c21fdeac50ba53b0646f80a403773df59e034a8a719e161dc056171e1ba018")
        custom = b"[ui]\nsidebar_width = 42\n"
        all_keys = merge(custom, template)[0]
        for source in (custom, all_keys.rsplit(b"\n[[keys.command]]", 1)[0], (HERE / "config-v3.toml").read_bytes()):
            with self.subTest(size=len(source)), fake() as f:
                path = f.root / "config.toml"
                app(f.home / "Applications" / APP, "3.0")
                put(f.net / "status.json", (f.top / "3.0").read_bytes())
                put(f.root / "desk/VERSION", DESK_VERSION)
                put(path, source)
                self.ok(f.run("--apply"))
                folder = f.backup()
                record = json.loads((folder / "record.json").read_bytes())
                record.pop("merged")
                record["config"] = digest(folder / "config.toml")
                put(folder / "record.json", json.dumps(record))
                (f.root / "desk/live_window.py").rename(f.top / "unused-live")
                previous = merge(source, template)[0] + b"\n# later\n"
                put(path, previous)
                if source == custom:
                    self.ok(f.run("--apply"))
                    self.assertIn(b"live_window.py", path.read_bytes())
                    self.ok(f.run("--rollback", f.backup()))
                    self.assertEqual(path.read_bytes(), previous)
                self.ok(f.run("--rollback", folder))
                self.assertEqual(path.read_bytes(), source + b"\n# later\n")

    def test_legacy_live_keeps_later_shortcuts(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            folder = f.backup()
            record = json.loads((folder / "record.json").read_bytes())
            record.pop("merged")
            put(folder / "record.json", json.dumps(record))
            # The user added the two file shortcuts after the Live release.
            (f.root / "desk/shown_file.py").rename(f.top / "unused-shown-file")
            path = f.root / "config.toml"
            live = merge(CONFIG, legacy_template(live=True))[0]
            header = b"\n[[keys.command]]"
            later = b"".join(header + row for row in path.read_bytes().split(header)[1:] if b"shown_file.py" in row)
            self.assertEqual(later.count(b"shown_file.py"), 2)
            put(path, live + later)
            self.ok(f.run("--rollback", folder))
            self.assertEqual(path.read_bytes(), CONFIG + later)

    def test_existing_30_panel_needs_only_a_backup(self):
        with fake() as f:
            app(f.home / "Applications" / APP, "3.0")
            put(f.net / "status.json", (f.top / "3.0").read_bytes())
            put(f.root / PANEL / "Contents/MacOS/HerdrPanel", "older panel")
            f.before = f.tree()
            self.ok(f.run("--check"))
            self.ok(f.run("--apply"))
            self.assertEqual((f.backup() / PANEL / "Contents/MacOS/HerdrPanel").read_text(), "older panel")
            self.ok(f.run("--rollback", f.backup()))
            self.unchanged(f)

    def test_review_bootstrap_with_custom_zshenv(self):
        with fake(fresh=True) as f:
            desk = f.root / "desk"
            put(desk / ".zshenv", "# custom\nexit 77\n")
            put(f.out / "desk/desk.py", "import sys; print(sys.flags.isolated, *sys.argv)")
            put(f.out / "ready.json", json.dumps(manifest(f.out)))
            self.ok(f.run("--apply"))
            env = dict(f.launch_env, HOME=str(f.home), HERDR_PANE_ID="new", HERDR_SOCKET_PATH=str(f.root / "herdr.sock"))
            output = subprocess.check_output(["/bin/zsh", "-lc", "exit 71"], env=env, text=True, timeout=5)
            self.assertEqual(output.strip(), "1 " + str(desk / "desk.py") + " page")
            self.assertEqual((desk / ".zshenv").read_text(), "# custom\nexit 77\n")

    def test_review_user_settings_survive_repeated_updates(self):
        with fake(fresh=True) as f:
            path = f.root / "config.toml"
            source = b'[ui]\nstatus_indicators = "symbols"\n'
            put(path, source)
            for _ in range(3):
                self.ok(f.run("--apply"))
                self.assertTrue(path.read_bytes().startswith(source))
            self.ok(f.run("--rollback", f.backup()))
            self.ok(f.run("--apply"))
            self.assertTrue(path.read_bytes().startswith(source))

    def test_review_first_install_undo_managed_shortcuts(self):
        for edited in (False, True):
            with self.subTest(edited=edited), fake(fresh=True) as f:
                path = f.root / "config.toml"
                self.ok(f.run("--apply"))
                data = path.read_bytes()
                self.assertEqual(data.count(b"[[keys.command]]"), 11)
                if edited:
                    data = data.replace(b"prefix+enter", b"prefix+custom")
                put(path, data + b"\n# my comment\n")
                self.ok(f.run("--rollback", f.backup()))
                remaining = path.read_bytes()
                self.assertEqual(remaining.count(b"[[keys.command]]"), int(edited))
                self.assertEqual(b"prefix+custom" in remaining, edited)
                self.assertIn(b"# my comment", remaining)

    def test_first_install_and_repeat_before_login(self):
        for prior in (None, CONFIG):
            with self.subTest(config=bool(prior)), fake(fresh=True) as f:
                path = f.root / "config.toml"
                if prior:
                    put(path, prior)
                    put(f.root / "desk/.zshenv", "# custom")
                before = f.tree()
                checked = f.run("--check")
                self.ok(checked)
                self.assertIn("首次安装", checked.stdout)
                self.assertEqual(f.tree(), before)
                self.assertFalse(f.events or (f.root / "backups").exists())
                result = f.run("--apply")
                self.ok(result)
                self.assertIn("登录 Tailscale", result.stdout)
                self.assertIn("「手机」", result.stdout)
                self.assertIn("允许", result.stdout)
                self.assertNotIn("主机授权通过", result.stdout)
                first = f.backup()
                self.assertEqual((f.top / "running").read_text().strip(), "1")
                self.assertEqual(json.loads((f.net / "status.json").read_bytes())["state"], "NeedsLogin")
                self.assertTrue(f.views and MARK == f.panes["h1"]["label"])
                self.assertEqual(f.panes["keep"], pane("keep", False))
                if prior:
                    self.assertEqual((first / "config.toml").read_bytes(), prior)
                    self.assertTrue(path.read_bytes().startswith(prior))
                    self.assertEqual((f.root / "desk/.zshenv").read_text(), "# custom")
                else:
                    self.assertEqual(path.read_bytes(), (f.out / "config.toml").read_bytes())
                put(path, path.read_bytes() + b"\n# mine\n")
                put(f.net / "network.json", '{"policy":"mixed"}')
                user = f.tree()
                self.ok(f.run("--check"))
                self.ok(f.run("--apply"))
                self.assertEqual(f.tree(), user)
                self.assertFalse((f.net / "access.json").exists() or (f.net / "tailscaled.state").exists())
                self.ok(f.run("--rollback", f.backup()))
                self.assertEqual(f.tree(), user)
                self.ok(f.run("--rollback", first))
                self.assertEqual((f.top / "running").read_text().strip(), "0")
                self.assertFalse((f.home / "Applications" / APP).exists())
                self.assertIn(b"# mine", path.read_bytes())
                self.assertEqual(list(f.panes), ["keep"])

    def test_panel_backup_install_verify_and_rollback(self):
        for existing in (False, True):
            with self.subTest(existing=existing), fake() as f:
                if existing:
                    panel(f.root, "original")
                f.before = f.tree()
                self.ok(f.run("--apply"))
                self.assertEqual((f.root / PANEL / "Contents/MacOS/HerdrPanel").read_text(), "new panel")
                self.ok(f.run("--rollback", f.backup()))
                self.unchanged(f)
                panel(f.out, "changed")
                self.assertNotEqual(f.run("--check").returncode, 0)
                self.unchanged(f)

    def test_editor_save_during_preflight(self):
        with fake() as f:
            path = f.root / "config.toml"
            previous = f.reply
            def reply(method, **params):
                if method == "session.snapshot":
                    f.reply = previous
                    put(path, CONFIG.replace(b"42", b"41"))
                return previous(method, **params)
            f.reply = reply
            self.assertNotEqual(f.run("--apply").returncode, 0)
            self.assertEqual(path.read_bytes(), CONFIG.replace(b"42", b"41"))
            self.assertEqual((f.home / "Applications" / APP / "id").read_text(), "2.3")
            self.ok(f.run("--apply"))
            self.assertIn(b"width = 41", path.read_bytes())

    def test_editor_save_after_install(self):
        for atomic in (True, False):
            with self.subTest(atomic=atomic), fake() as f:
                path = f.root / "config.toml"
                self.ok(f.run("--apply"))
                edited = path.read_bytes().replace(b"42", b"41 # changed")
                saved = f.root / "editor" if atomic else path
                put(saved, edited)
                if atomic:
                    saved.replace(path)
                self.ok(f.run("--rollback", f.backup()))
                self.assertEqual(path.read_bytes(), CONFIG.replace(b"42", b"41 # changed"))
                self.ok(f.run("--apply"))
                self.assertIn(b"41 # changed", path.read_bytes())

    def test_editor_save_during_exchange(self):
        for restore in (False, True):
            with self.subTest(restore=restore), fake() as f:
                path = f.root / "config.toml"
                if restore:
                    self.ok(f.run("--apply"))
                saved = path.read_bytes().replace(b"42", b"41 # last moment")
                def race(one, two, **kwargs):
                    if one == path and b"42" in path.read_bytes():
                        put(path, saved)
                    swap(one, two, **kwargs)
                with patch.dict(os.environ, HOME=str(f.home), HERDR_TEST_ROOT=str(f.top)), \
                        patch("install_mac.swap", side_effect=race), patch("builtins.print"):
                    installer = Installer(False)
                    if restore:
                        installer.rollback(f.backup())
                    else:
                        with self.assertRaises(Failure):
                            installer.apply()
                self.assertEqual(path.read_bytes(), CONFIG.replace(b"42", b"41 # last moment"))
                self.assertTrue((f.backup() / "restored").exists())

    def test_interrupted_first_install(self):
        def interrupt(step):
            with fake(fresh=True) as f:
                if step == "主机授权通过":
                    step = "主机已启动，接入未启用"
                crash = f.run("--apply", crash=step)
                self.assertEqual(crash.returncode, -signal.SIGKILL, step + crash.stderr)
                self.ok(f.run("--rollback", f.backup()))
                self.assertFalse(any(p.exists() for p in (f.home / "Applications" / APP, f.root / PANEL,
                                                          f.root / "desk", f.root / "config.toml")))
                self.assertEqual(list(f.panes), ["keep"])
                self.assertEqual((f.top / "running").read_text().strip(), "0")
                self.ok(f.run("--check"))
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(interrupt, STEPS))

    def test_foreign_process_in_pending_home_is_never_closed(self):
        for marked in (True, False):
            with self.subTest(marked=marked), fake() as f:
                self.assertEqual(f.run("--apply", crash="新首页已创建").returncode, -signal.SIGKILL)
                if not marked:
                    f.panes["h1"].update(tokens={}, label="editor")
                f.foreign.add("h1")
                f.run("--rollback", f.backup())
                self.assertIn(("pane.process_info", "h1"), f.events)
                self.assertNotIn(("pane.close", "h1"), f.events)
                self.assertIn("h1", f.panes)

    def test_retry_must_finish_drawing_restored_home(self):
        with fake() as f:
            put(f.root / "desk/VERSION", DESK_VERSION)
            self.ok(f.run("--apply"))
            folder = f.backup()
            self.assertEqual(f.run("--rollback", folder, crash="恢复首页已创建").returncode, -signal.SIGKILL)
            f.bad = True
            before = len(f.views)
            self.assertNotEqual(f.run("--rollback", folder).returncode, 0)
            self.assertGreater(len(f.views), before)
            self.assertIn("h1", f.panes)
            self.assertFalse((folder / "restored").exists())
            f.bad = False
            self.ok(f.run("--rollback", folder))
            self.assertEqual(set(f.panes), {"keep", "h2"})
            self.assertEqual(f.labels["tab_h2"], "首页")
            self.assertIn(("tab.move", None), f.events)

    def test_interrupted_private_change_and_paused_rollback(self):
        for paused in (False, True, "status only"):
            with self.subTest(paused=paused), fake() as f:
                if paused:
                    self.ok(f.run("--apply"))
                    if paused is True:
                        access = f.net / "access.json"
                        put(access, json.dumps(dict(json.loads(access.read_bytes()), enabled=False)))
                    reports = [f.net / "status.json"]
                    if paused is True:
                        reports.extend((f.top / "3.0", f.top / "2.3"))
                    for file in reports:
                        put(file, json.dumps(dict(json.loads(file.read_bytes()), enabled=False, webReady=False)))
                else:
                    self.assertEqual(f.run("--apply", crash="新菜单已启动").returncode, -signal.SIGKILL)
                put(f.net / "network.json", '{"policy":"mixed"}')
                private = state_hash(f.net)
                folder = f.backup()
                recovered = f.run("--rollback", folder)
                self.ok(recovered)
                self.assertEqual((f.top / "running").read_text().strip(), "1")
                self.assertIn("私网", recovered.stdout)
                self.assertTrue((folder / "restored").exists())
                self.assertEqual((f.root / "config.toml").read_bytes(), CONFIG)
                self.assertEqual((f.home / "Applications" / APP / "id").read_text(), "2.3")
                self.assertEqual(state_hash(f.net), private)
                self.ok(f.run("--apply"))
                self.assertEqual(state_hash(f.net), private)

    def test_rollback_does_not_reopen_closed_access(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            put(f.top / "running", "0")
            put(f.net / "status.json", "{}")
            put(f.net / "closed")
            self.ok(f.run("--rollback", f.backup()))
            self.assertEqual((f.top / "running").read_text().strip(), "0")
            self.assertTrue((f.net / "closed").exists())
            self.assertEqual((f.home / "Applications" / APP / "id").read_text(), "2.3")

    def test_check_and_rollback_refuse_attached_phone(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            path = f.net / "status.json"
            put(path, json.dumps(dict(json.loads(path.read_bytes()), attached=True)))
            before = f.tree()
            f.events.clear()
            for args in (("--check",), ("--apply",), ("--rollback", f.backup())):
                result = f.run(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("断开", result.stderr)
                self.assertEqual(f.tree(), before)
                self.assertFalse(f.events)

    def test_check_tools_space_and_path(self):
        with fake() as f:
            tool = f.top / "bin/herdr"
            tool.chmod(0o600)
            for flag in ("--check", "--apply"):
                result = f.run(flag)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Herdr", result.stderr)
                self.unchanged(f)
            tool.chmod(0o700)
            with patch.dict(os.environ, HOME=str(f.home), HERDR_TEST_ROOT=str(f.top)):
                installer = Installer(True)
                with patch("install_mac.shutil.disk_usage") as disk:
                    disk.return_value.free = 1
                    with self.assertRaisesRegex(Failure, "空间"):
                        installer.preflight(True)
                installer.page.sock = f.root / ("长"*36 + ".sock")
                with self.assertRaisesRegex(Failure, "路径过长"):
                    installer.preflight(True)
            self.assertFalse(f.events)

    def test_compact_home_and_traceback_title(self):
        for view in (" HERDR  ~/example  / 搜索\n C Codex   A Claude   G Agy    T 终端\n 会话 1\n 1 Traceback in loader",
                     "进行中  1\n  ❯ 1  ●  Traceback in loader  Codex\n 新开  C Codex  T 终端"):
            with self.subTest(view=view), fake() as f:
                f.screens = [view]
                self.ok(f.run("--apply"))
                self.assertEqual(f.views[-1], view)

    def test_live_boot_on_preserved_330_and_custom_zshenv(self):
        source = HERE.parent / "mac/desktop/desk"
        original = (source / ".zshenv").read_bytes()
        # The 0887840 bootstrap must stay usable without access to git.
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         "bf6382bd531e9d880cc1c6541d2fd105960c4f18998b598996202c3dee353878")
        for extra in (b"", b"\nexit 77\n"):
            with self.subTest(custom=bool(extra)), fake() as f:
                desk = f.root / "desk"
                put(desk / ".zshenv", original + extra)
                put(f.out / "desk/live-boot/.zshenv", (source / "live-boot/.zshenv").read_bytes())
                put(f.out / "desk/live.py", "import sys; print(sys.flags.isolated, sys.dont_write_bytecode, *sys.argv[1:])")
                put(f.out / "ready.json", json.dumps(manifest(f.out)))
                self.ok(f.run("--apply"))
                self.assertEqual((desk / ".zshenv").read_bytes(), original + extra)
                env = dict(HOME=str(f.home), ZDOTDIR=str(desk / "live-boot"), HERDR_PANE_ID="two",
                           HERDR_SOCKET_PATH=str(f.root / "herdr.sock"), HDESK_BOOT="live", HD_LIVE_FOR="one",
                           HD_LIVE_TID="term_one")
                output = subprocess.check_output(["/bin/zsh", "-lc", "exit 71"], env=env, text=True, timeout=5)
                self.assertEqual(output.strip(), "1 True --pane one")

    def test_check_merge_and_manual_rollback(self):
        with fake() as f:
            self.ok(f.run("--check"))
            self.unchanged(f)
            self.assertFalse(f.events or (f.root / "backups").exists())
            self.ok(f.run("--apply"))
            backup = f.backup()
            self.assertEqual((backup / "config.toml").read_bytes(), CONFIG)
            self.assertEqual((backup / APP / "id").read_text(), "2.3")
            self.assertEqual((f.home / "Applications" / APP / "id").read_text(), "3.0")
            updated = (f.root / "config.toml").read_bytes()
            self.assertTrue(updated.startswith(CONFIG))
            self.assertIn(b"desk.py", updated)
            self.assertEqual(updated.count(b'prefix+shift+a'), 1)
            self.assertNotIn(b"HerdrPanel", updated)
            self.assertEqual(merge(updated, (f.out / "config.toml").read_bytes()), (updated, 0, 1, 0, 0))
            for n in KEEP:
                self.assertEqual((f.root / "desk" / n).read_text(), "preserve " + n)
            self.assertTrue((f.root / "desk/assets/scene.json").exists())
            self.assertFalse("old" in f.panes)
            log = (backup / "install.log").read_text()
            for secret in ("DONOTLOG", "PRIVATE-CONTENT", str(f.home), "leave alone"):
                self.assertNotIn(secret, log)
            for step in STEPS:
                self.assertIn(step, log)
            self.ok(f.run("--rollback", backup))
            self.unchanged(f)
            self.assertIn("任务看板", f.views[-1])
            self.ok(f.run("--rollback", backup))
            self.unchanged(f)

    def test_windowed_30_upgrade_and_rollback(self):
        with fake() as f:
            old = f.home / "Applications" / APP
            app(old, "3.0")
            put(old / "Contents/MacOS/HerdrLink", "windowed")
            put(f.out / APP / "Contents/MacOS/HerdrLink", "menu only")
            put(f.out / "ready.json", json.dumps(manifest(f.out)))
            put(f.root / "desk/VERSION", DESK_VERSION)
            put(f.net / "status.json", (f.top / "3.0").read_bytes())
            f.before = f.tree()
            self.ok(f.run("--apply"))
            self.assertEqual((old / "Contents/MacOS/HerdrLink").read_text(), "menu only")
            self.assertTrue((f.root / "desk/phone_link.py").is_file())
            self.assertFalse((f.net / "closed").exists())
            self.ok(f.run("--rollback", f.backup()))
            self.unchanged(f)

    def test_list_names_oldest_mac_and_legacy_record_rolls_back(self):
        with fake() as f:
            template = legacy_template(live=True)
            self.assertEqual(hashlib.sha256(template).hexdigest(),
                             "ae401f4fd5f40edd917dccaf42e0b0dd047e4a1c122e5a033d8f8e44d3544227")
            put(f.out / "config.toml", template)
            put(f.out / "ready.json", json.dumps(manifest(f.out)))
            app(f.home / "Applications" / APP, "3.0")
            put(f.net / "status.json", (f.top / "3.0").read_bytes())
            panel(f.root, "previous")
            f.before = f.tree()
            self.ok(f.run("--apply"))
            folder = f.backup()
            record = json.loads((folder / "record.json").read_bytes())
            for key in ("enabled", "merged"):
                record.pop(key)
            record["config"] = digest(folder / "config.toml")
            record["pairs"].pop(PANEL)
            (folder / "merged.toml").rename(f.top / "unused")
            (f.root / PANEL).rename(f.top / PANEL)
            (folder / "swap" / PANEL).rename(f.root / PANEL)
            put(folder / "record.json", json.dumps(record))
            listing = subprocess.run([HERE / "back-to-2.3.command", "--list"], capture_output=True, text=True,
                                     env=dict(HOME=str(f.home), HERDR_TEST_ROOT=str(f.top)))
            self.ok(listing)
            self.assertIn("3.0", listing.stdout)
            self.ok(f.run("--rollback", folder))
            self.unchanged(f)

    def test_second_apply_then_reverse_both(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            one = f.backup()
            first = f.tree()
            self.ok(f.run("--apply"))
            two = f.backup()
            self.assertNotEqual(one, two)
            self.assertEqual(f.tree(), first)
            self.assertNotEqual(f.run("--rollback", one).returncode, 0)
            self.assertEqual(f.tree(), first)
            self.ok(f.run("--rollback", two))
            self.assertEqual(f.tree(), first)
            restored = set(f.panes) - {"keep"}
            self.ok(f.run("--rollback", one))
            self.unchanged(f)
            self.assertFalse(restored.intersection(f.panes))

    def test_focused_home_and_unchanged_config(self):
        with fake() as f:
            f.focus = "old"
            path = f.root / "config.toml"
            put(path, (f.out / "config.toml").read_bytes())
            f.before = f.tree()
            original = path.stat().st_ino
            self.ok(f.run("--apply"))
            self.assertEqual(path.stat().st_ino, original)
            self.assertEqual(f.focus, "h1")
            self.ok(f.run("--rollback", f.backup()))
            self.assertEqual(f.focus, "h2")
            self.assertEqual(f.tree(), f.before)
            self.assertFalse(any(k == "keep" for m, k in f.events))

    def test_missing_home(self):
        with fake(missing=True) as f:
            self.ok(f.run("--apply"))
            self.assertEqual(len(f.panes), 2)
            self.ok(f.run("--rollback", f.backup()))
            self.assertEqual(list(f.panes), ["keep"])
            self.assertEqual(f.tree(), f.before)

    def test_no_worker_after_apparently_healthy_first_frame(self):
        with fake() as f:
            put(f.root / "config.toml", (HERE / "config-v2.toml").read_bytes())
            f.before = f.tree()
            f.screens = ["新开 进行中", "新开 进行中 暂时只能看到基本状态"]
            result = f.run("--apply")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("回滚完成", result.stdout)
            self.assertGreater(len(f.views), 1)
            self.assertIn("old", f.panes)
            self.unchanged(f)

    def test_waits_for_bridge_and_rejects_legacy_instead_of_new_home(self):
        with fake() as f:
            f.screens = ["新开 需要你 暂时读不到请求的内容"]*4 + ["新开 需要你"]
            self.ok(f.run("--apply"))
            self.assertGreaterEqual(len(f.views), 6)
            self.ok(f.run("--rollback", f.backup()))
            self.assertIn("任务看板", f.views[-1])
            self.unchanged(f)
            f.screens = ["Herdr 任务看板 继续工作"]
            self.assertNotEqual(f.run("--apply").returncode, 0)
            self.unchanged(f)

    def test_exact_original_config_and_customised_colour_restored_byte_for_byte(self):
        original = (HERE / "config-v2.toml").read_bytes()
        for edited in (False, True):
            with self.subTest(edited=edited), fake() as f:
                path = f.root / "config.toml"
                source = original
                if edited:
                    source = source.replace(b'#9dc2ff"', b'#112233" # personal')
                    source = source.replace(b"\n", b"\r\n")
                put(path, source)
                f.before = f.tree()
                check = f.run("--check")
                self.ok(check)
                self.assertIn("更新 9 项，保留 1 项" if edited else "更新 20 项，保留 0 项", check.stdout)
                self.unchanged(f)
                self.ok(f.run("--apply"))
                self.assertEqual(path.read_bytes(), merge(source, (f.out / "config.toml").read_bytes())[0])
                if edited:
                    self.assertIn(b'#112233" # personal\r\n', path.read_bytes())
                self.ok(f.run("--rollback", f.backup()))
                self.unchanged(f)
                self.assertEqual(path.read_bytes(), source)

    def test_pre_merge_artifact_can_only_preview(self):
        with fake() as f:
            put(f.out / "desk/VERSION", "Herdr Dusk 2.4.1 · Afterglow")
            put(f.out / "ready.json", json.dumps(manifest(f.out)))
            check = f.run("--check")
            self.ok(check)
            self.assertIn("无法安装", check.stdout)
            self.assertFalse(f.events)
            self.assertNotEqual(f.run("--apply").returncode, 0)
            self.unchanged(f)

    def test_automatic_rollback(self):
        for failure in ("start", "health", "reload", "home", "bridge"):
            with self.subTest(failure=failure), fake() as f:
                put(f.top / ("fail-" + failure))
                f.bad = failure == "home"
                if failure == "bridge":
                    for p in (f.out / APP / "Contents/Resources/Bridge", f.out / "desk/bridge"):
                        put(p / "worker.py", "raise SystemExit(1)")
                    put(f.out / "ready.json", json.dumps(manifest(f.out)))
                result = f.run("--apply")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("回滚完成", result.stdout, result.stderr)
                self.unchanged(f)

    def test_interrupted_at_every_step(self):
        def interrupt(step):
            with fake() as f:
                result = f.run("--apply", crash=step)
                self.assertEqual(result.returncode, -signal.SIGKILL, step + result.stdout + result.stderr)
                self.ok(f.run("--rollback", f.backup()))
                self.unchanged(f)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(interrupt, STEPS))

    def test_conflicting_home_and_test_guards(self):
        with fake() as f:
            f.panes["old"]["agent"] = "claude"
            self.assertNotEqual(f.run("--apply").returncode, 0)
            self.unchanged(f)
            self.assertNotEqual(f.run("--rollback", f.top).returncode, 0)
            guard = subprocess.run([CLI, "--check"], env={"HERDR_TEST_KILL": "x"},
                                   capture_output=True, text=True)
            self.assertNotEqual(guard.returncode, 0)
            self.assertIn("HERDR_TEST_ROOT", guard.stderr)

    def test_private_hash(self):
        with fake() as f:
            before = state_hash(f.net)
            for file in ["status.json", "tailscaled.log1.txt", "tailscaled.log2.txt",
                         "ledger.db", "ledger.db-journal", "profile-data/12/netmap-cache/cache", ".tmp-123"]:
                put(f.net / file, "runtime change")
            self.assertEqual(state_hash(f.net), before)
            put(f.net / "access.json", "different device")
            self.assertNotEqual(state_hash(f.net), before)

    def test_later_manual_rollback_preserves_new_private_state(self):
        with fake() as f:
            self.ok(f.run("--apply"))
            put(f.net / "ledger.key", "created after first v2 connection")
            before = state_hash(f.net)
            self.ok(f.run("--rollback", f.backup()))
            self.assertEqual(state_hash(f.net), before)
            self.assertEqual((f.home / "Applications" / APP / "id").read_text(), "2.3")


if __name__ == "__main__":
    unittest.main()
