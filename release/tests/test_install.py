"""Run the real CLI and Darwin swaps. Only the external apps and server are doubles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import plistlib
import signal
import socketserver
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from install_mac import APP, KEEP, STEPS, digest, merge, state_hash
from package import BUNDLE, DESK_FILES, DESK_VERSION, HERE, manifest
from probe import scratch

CLI = HERE / "install-mac.zsh"
MARK = "Herdr · 首页"
CONFIG = b'# preserved exactly\n[ui]\nsidebar_width = 42\n[[keys.command]]\nkey = "prefix+shift+a"\ncommand = "my own"\ntype = "shell"\n'
MENU = """#!/bin/zsh -f
set -eu
d=$HOME/..
s=$HOME/.config/herdr/iphone-net/status.json
case $1 in
 running) cat "$d/running" ;;
 quit) echo 0 >"$d/running"; echo '{}' >"$s"; echo 1 ;;
 start)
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


def pane(key, home):
    return dict(pane_id=key, tab_id="tab_" + key, workspace_id="w", terminal_id="term_" + key,
                tokens={"hd_home": "1"} if home else {}, label=MARK if home else "leave alone",
                agent=None if home else "claude")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        obj = json.loads(self.rfile.readline())
        value = self.server.double.reply(obj["method"], **obj["params"])
        self.wfile.write(json.dumps(dict(result=value)).encode() + b"\n")


class Double:
    def __init__(self, missing=False):
        self.top = scratch()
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
        put(self.root / "desk/VERSION", "Herdr Dusk 2.4.1 · Afterglow")
        for n in KEEP:
            put(self.root / "desk" / n, "preserve " + n)
        app(self.home / "Applications" / APP, "2.3")
        app(self.out / APP, "3.0")
        for name in DESK_FILES:
            put(self.out / "desk" / name)
        put(self.out / "desk/VERSION", DESK_VERSION)
        put(self.out / "desk/desk.py", "new code")
        put(self.out / "desk/bridge/worker.py", WORKER)
        put(self.out / "desk/bridge/desk_launch.py")
        put(self.out / "desk/assets/scene.json", "{}")
        put(self.out / "desk/.zshenv", "replacement")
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
            self.next += 1
            key = f"h{self.next}"
            p = self.panes[key] = pane(key, True)
            self.labels[p["tab_id"]] = params["label"]
            return dict(root_pane=p, tab=dict(tab_id=p["tab_id"]))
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

    def run(self, *args, crash=""):
        return subprocess.run([CLI, *args], capture_output=True, text=True, timeout=15,
                              env=dict(HOME=str(self.home), HERDR_TEST_ROOT=str(self.top),
                                       HERDR_TEST_KILL=crash, PATH="/usr/bin:/bin"))

    def backup(self):
        return max((self.root / "backups").iterdir())


@contextmanager
def fake(missing=False):
    f = Double(missing)
    with socketserver.UnixStreamServer(str(f.root / "herdr.sock"), Handler) as server:
        server.double = f
        t = threading.Thread(target=server.serve_forever, args=(0.025,), daemon=True)
        t.start()
        try:
            yield f
        finally:
            server.shutdown()
            t.join(2)


class Install(unittest.TestCase):
    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def unchanged(self, f):
        self.assertEqual(f.tree(), f.before)
        self.assertEqual((f.top / "running").read_text().strip(), "1")
        self.assertEqual(f.focus, "keep")
        self.assertEqual(f.panes["keep"], pane("keep", False))
        self.assertFalse(any(k == "keep" for m, k in f.events))
        self.assertEqual(len(f.panes), 2)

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
