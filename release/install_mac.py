"""User-invoked local upgrade. Journal the swap identities before the first live change."""
import ctypes
from contextlib import nullcontext
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_merge import merge, undo_merge
from home import Home, marked, matches
from iphone_reminder import remember
from package import APP, HERE, PANEL, VERSION, digest, stamp, validate, verify, verify_panel, version
from probe import Failure, probe, require, scratch, temporary

KEEP = ("AccountBridge", "LICENSE-SwitcherCore.txt", ".zshenv", "lock", "launch.lock")
VOLATILE = {"status.json", "tailscaled.log1.txt", "tailscaled.log2.txt", "ledger.db", "ledger.db-journal"}
STEPS = ("预检开始", "备份完成", "准备完成", "菜单已退出", "应用已交换", "新菜单已启动", "控制面板已交换", "首页文件已交换",
         "配置合并完成", "配置已重新加载", "主机授权通过", "桥接心跳通过", "新首页已创建",
         "首页绘制通过", "首页切换完成", "私网状态校验通过", "安装完成")
PATTERN = r"\d{8}-\d{6}-\d{6}"
SAFE_PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
CLOSED = "接入保持关闭，需要时请在首页「手机」选择「打开接入」。"


def same_path(p):
    require(p.is_absolute() and p.resolve() == p and not p.is_symlink(), "路径包含链接或越界，已停止。")


def state_hash(root):
    # Hash all stable content, including access.json, tailscaled.state, SSH keys and ledger.key.
    h = hashlib.sha256()
    for file in sorted(root.rglob("*")):
        name = file.relative_to(root).as_posix()
        require(not file.is_symlink(), "私网目录有链接，已停止。")
        if (name in VOLATILE or re.fullmatch(r"\.tmp-[0-9]+", name)
                or name.startswith("trouble/")  # what went wrong lately, written at any time
                or re.fullmatch(r"profile-data/[^/]+/netmap-cache/.*", name)):
            continue
        if file.is_file():
            h.update(name.encode() + b"\0")
            h.update(bytes.fromhex(digest(file)))
    return h.hexdigest()


def swap(one, two, *, missing=False):
    # RENAME_EXCL creates a missing destination without overwriting a concurrent creation.
    lib = ctypes.CDLL(None, use_errno=True)
    rc = lib.renamex_np(os.fsencode(one), os.fsencode(two), 4 if missing else 2)
    require(rc == 0, "原子交换失败，请确认目录位于同一块支持交换的磁盘。")


def node(p):
    try:
        st = p.lstat()
    except FileNotFoundError:
        return None
    return [st.st_dev, st.st_ino]


def config_hash(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def read_config(path):
    same_path(path)
    return path.read_bytes() if path.exists() else None


def legacy_template(*, live):
    # The last installer without merged.toml shipped this template. Only Live was new.
    template = (HERE / "config-v3-live.toml").read_bytes()
    return template if live else template.partition(b'\n[[keys.command]]\nkey = "prefix+f"\n')[0]


def size(path):
    return sum(max(4096, f.stat().st_size) for f in (path.rglob("*") if path.is_dir() else [path]))


def save(path, data):
    with path.open("x") as out:
        out.write(json.dumps(data))
        out.flush()
        os.fsync(out.fileno())


def load(path):
    return json.loads(path.read_bytes())


def message(exc):
    return str(exc) if isinstance(exc, Failure) else "操作未完成（" + type(exc).__name__ + "）。"


class Installer:
    def __init__(self, check):
        actual = Path(pwd.getpwuid(os.getuid()).pw_dir)
        self.fake = "HERDR_TEST_ROOT" in os.environ
        if self.fake:
            top = Path(os.environ["HERDR_TEST_ROOT"])
            same_path(top)
            require(top != actual and not top.is_relative_to(actual / ".config") and
                    not top.is_relative_to(actual / "Applications") and
                    (top / ".herdr-release-test").is_file(), "缺少独立测试目录或测试标志。")
            self.home = top / "home"
            self.out = top / "out"
            self.tools = top / "bin"
            self.work = top / "work"
            for p in (self.home, self.tools, self.out, self.work, self.tools / "menu", self.tools / "herdr"):
                same_path(p)
            require(self.home != actual, "测试目录不安全。")
        else:
            self.home = actual
            self.out = HERE / "out"
            self.tools = Path("/opt/homebrew/bin")
            suspicious = any(re.search(r"(^|_)(TEST|TESTING|PYTEST|FAKE|MOCK|QA)(_|$)", k)
                             or k.startswith(("HD_LINK_PREVIEW", "HD_TOUCH_LAB", "HERDR_TEST", "HERDR_LINK_",
                                              "HERDR_DESK_", "XCTest", "PYTEST_")) for k in os.environ)
            require(not suspicious and not os.getenv("CI") and Path.home() == actual and
                    (check or not os.getenv("CODEX_CI")), "检测到测试环境，请设置独立的 HERDR_TEST_ROOT。")
        self.root = self.home / ".config/herdr"
        self.state = self.root / "iphone-net"
        self.backups = self.root / "backups"
        self.dest = {APP: self.home / "Applications" / APP, PANEL: self.root / PANEL, "desk": self.root / "desk",
                     "config.toml": self.root / "config.toml"}
        self.menu = self.dest[APP]
        self.page = Home(self.root, self.fake, self.log)
        self.current = None
        self.stage = "预检"
        self.recovering = False
        for p in (self.root, self.state, self.backups, self.page.sock, *self.dest.values()):
            same_path(p)
        if not self.fake:
            for key, path in [("HERDR_SOCKET_PATH", self.page.sock), ("HERDR_CONFIG_PATH", self.dest["config.toml"]),
                              ("XDG_CONFIG_HOME", self.home / ".config")]:
                require(not os.getenv(key) or Path(os.environ[key]) == path, "Herdr 环境指向其他目录，已停止。")
        self.env = dict(HOME=str(self.home), LANG="en_US.UTF-8", PATH=SAFE_PATH,
                        HERDR_SOCKET_PATH=str(self.page.sock), HERDR_CONFIG_PATH=str(self.dest["config.toml"]))

    def log(self, text):
        if self.current:
            try:
                with (self.current / "install.log").open("a") as log:
                    log.write(datetime.now().isoformat(timespec="seconds") + " " + text + "\n")
                    log.flush()
                    os.fsync(log.fileno())
            except OSError:
                if not self.recovering:
                    raise Failure("日志写入失败，已停止安装。") from None
        try:
            print(text, flush=True)
        except OSError:
            pass  # A closed Terminal must not prevent rollback.
        if self.fake and os.getenv("HERDR_TEST_KILL") == text:
            os.kill(os.getpid(), signal.SIGKILL)

    def begin(self, name):
        self.stage = name
        self.log("正在" + name)

    def run(self, *args, timeout=20):
        result = subprocess.run(args, capture_output=True, env=self.env, timeout=timeout)
        require(result.returncode == 0, self.stage + "失败。")
        return result.stdout.strip()

    def enabled(self):
        path = self.state / "access.json"
        if not path.exists():
            return False
        access = load(path)
        require(isinstance(access, dict) and isinstance(access.get("enabled"), bool), "无法核对手机授权。")
        if access["enabled"]:
            require(access.get("owner") and access.get("device") and (self.state / "tailscaled.state").is_file(),
                    "原有授权或私网身份不完整。")
        return access["enabled"]

    def detached(self):
        path = self.state / "status.json"
        try:
            attached = path.exists() and load(path).get("attached")
        except (OSError, ValueError, AttributeError, RecursionError):
            require(self.recovering, "无法核对手机连接，请先检查主机。")
            attached = self.control_state().get("attached")
        require(not attached, "请在这台 Mac 的菜单栏选「暂停接入」，等远控断开后重试。其他 Mac 可继续使用。")

    def closed(self):
        return (self.state / "closed").exists()

    def keep_closed(self):
        if not self.closed():
            (self.state / "closed").touch(mode=0o600, exist_ok=False)

    def control_state(self):
        path = self.state / "control.sock"
        try:
            if path.is_symlink() or not path.is_socket():
                return {}
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(1)
                sock.connect(str(path))
                with sock.makefile("rb") as stream:
                    report = json.loads(stream.readline(1024 * 1024))
            return report if isinstance(report, dict) and report.get("type") == "state" else {}
        except (OSError, ValueError, RecursionError):
            return {}

    def unsaved_stop(self):
        # The same write failure can leave status.json stale. The menu uses this live warning.
        return "重启后授权可能恢复" in str(self.control_state().get("info", ""))

    def check_restart(self):
        require(not self.unsaved_stop(), "主机未能保存授权更改，请在首页「手机」重新暂停或撤销授权后重试。")

    def restore_host(self, old):
        if self.closed():
            self.log(CLOSED)
            return
        if not old:
            return
        try:
            enabled = self.enabled()
        except (Failure, OSError, ValueError, RecursionError):
            self.keep_closed()
            self.log(CLOSED)
            return
        if not self.menu_running():
            self.start()
        self.wait(lambda: self.status(old, enabled), "原主机未就绪。")
        self.log("恢复原菜单通过")

    def status(self, target, enabled):
        try:
            obj = load(self.state / "status.json")
            if not self.fake:
                pid = int(obj["pid"])
                buf = ctypes.create_string_buffer(4096)
                lib = ctypes.CDLL("/usr/lib/libproc.dylib")
                if pid <= 1 or lib.proc_pidpath(pid, buf, len(buf)) <= 0 or (
                        Path(os.fsdecode(buf.value)) != self.menu / "Contents/MacOS/HerdrPeer"):
                    return False
            if (obj.get("version") != target or obj.get("herdrAvailable") is not True
                    or obj.get("enabled") is not enabled):
                return False
            if enabled:
                return obj.get("state") == "Running" and obj.get("webReady") is True
            return obj.get("state") in ("NeedsLogin", "NeedsMachineAuth", "Running")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return False

    def wait(self, test, reason, seconds=35):
        until = time.monotonic() + (0.35 if self.fake else seconds)
        while not test():
            require(time.monotonic() < until, reason)
            time.sleep(0.1 if self.fake else 0.4)

    def menu_running(self, quit_app=False):
        if self.fake:
            return self.run(self.tools / "menu", "quit" if quit_app else "running") == b"1"
        # NSRunningApplication.terminate requests a normal application quit. It cannot launch a copy.
        js = """ObjC.import('AppKit')
        function run(args) {
          let apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier('local.ghostty.herdr-link');
          for (let i = 0; i < apps.count; i++) {
            let app = apps.objectAtIndex(i);
            if (ObjC.unwrap(app.bundleURL.path) === args[0]) {
              if (args[1] === 'quit' && !app.terminate) throw Error('quit');
              return '1';
            }
          }
          return '0';
        }"""
        return self.run("/usr/bin/osascript", "-l", "JavaScript", "-e", js, self.menu,
                        "quit" if quit_app else "running") == b"1"

    def stop(self):
        if self.menu_running():
            self.menu_running(quit_app=True)
        def stopped():
            if self.menu_running():
                return False
            if self.fake or not (self.state / "running.lock").exists():
                return True
            with (self.state / "running.lock").open("rb") as fd:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except BlockingIOError:
                    return False
        self.wait(stopped, "菜单或主机仍在运行，没有强制退出。", 20)

    def start(self):
        require(not self.closed(), "接入已关闭，保留关闭状态。")
        if self.fake:
            self.run(self.tools / "menu", "start")
        else:
            self.run("/usr/bin/open", "-g", "-j", self.menu, "--args", "--after-install")
        self.wait(self.menu_running, "菜单启动失败。", 12)

    def reload(self):
        self.run(self.tools / "herdr", "server", "reload-config")

    def unfinished(self):
        for folder in self.backups.glob("*-v3"):
            require(not (folder / "begun").exists() or (folder / "restored").exists() or
                    (folder / "installed").exists() and not (folder / "restoring").exists(),
                    "检测到中断的安装，请先用对应备份回滚。")

    def preflight(self, check=False):
        builds = [p for p in self.out.glob("*") if re.fullmatch(PATTERN, p.name)
                  and (p / "ready.json").is_file()]
        release = max(builds, default=None)
        require(release, "未找到已通过检查的构建，请先运行 release/build-mac.zsh。")
        same_path(release)
        current_desk = validate(release, self.fake, preview=check)
        herdr = self.tools / "herdr"
        require(herdr.is_file() and os.access(herdr, os.X_OK), "找不到可执行的 Herdr，请先安装 Herdr 0.9.5。")
        require(all(len(os.fsencode(path)) < 104 for path in (self.page.sock, self.state / "control.sock")),
                "Herdr 套接字路径过长，请使用较短的主目录。")
        require(self.page.sock.is_socket(), "请先启动 Herdr，打开一个工作区。")
        for p in self.dest.values():
            if p.exists():
                digest(p)
                require(p.is_file() if p.name == "config.toml" else p.is_dir(), "安装位置已有其他文件。")
            base = p if p.exists() else p.parent if p.parent.exists() else self.home
            require(base.stat().st_dev == self.root.stat().st_dev, "备份与应用不在同一磁盘。")
        if self.dest[PANEL].exists():
            self.log("已有控制面板会先备份，再换成已校验的新版。")
        old = version(self.menu) if self.menu.exists() else None
        if old is not None:
            if not self.fake:
                verify(self.menu)
            require(old in ("2.3", VERSION), "当前 Mac 版本不在支持范围内。")
        stable = state_hash(self.state)
        self.detached()
        closed = self.closed() or (not old and self.enabled())
        enabled = not closed and self.enabled()
        if old and not closed:
            self.check_restart()
            require(self.status(old, enabled) and self.menu_running(), "请先确认原菜单和主机正常运行。")
        else:
            require(not self.menu_running(), "请先确认原菜单和接入状态。")
        template = release / "config.toml" if current_desk else HERE.parent / "mac/desktop/config.toml"
        original = read_config(self.dest["config.toml"])
        custom = not old or (self.dest["desk"] / ".user-config").is_file()
        if original is None:
            merged = template.read_bytes()
            added = conflicts = replaced = kept = 0
        else:
            merged, added, conflicts, replaced, kept = merge(original, template.read_bytes(), first=custom)
        kept_files = [self.dest["desk"] / name for name in KEEP]
        needed = (sum(size(p) for p in self.dest.values() if p.exists()) + size(release)
                  + sum(size(p) for p in kept_files if p.is_file())
                  + 2 * len(merged) + 1024 * 1024)
        require(shutil.disk_usage(self.root).free >= needed, "磁盘空间不足，请为备份和新版本留出空间。")
        if check:
            if current_desk:
                build = load(release / "ready.json")["build"]
                action = "更新 Mac" if old else "首次安装 Mac"
                tests = "通过测试" if build["tested"] else "快速构建，跳过测试"
                print(f"只读检查 · {action} {build['version']}（{build['number']}），构建 {release.name}，签名与文件通过。")
                print(f"源码 {build['source']}，{tests}。")
            else:
                print("只读检查 · 已有构建仍带旧首页，无法安装。")
                print("请重新构建。以下按当前源码的新版首页与配置预览。")
            if closed:
                print(CLOSED)
            elif old:
                print("主机 Running，原授权已启用。" if enabled else "主机已启动，保留当前接入状态。")
            print(f"备份和安装约需 {needed / 1024**2:.1f} MB，备份位置 ~/.config/herdr/backups/<时间>-v3/。")
            print("安装菜单栏应用、控制面板和首页，保留已有的账号助手、许可、启动文件及锁。")
            if original is None:
                print("新建 config.toml。")
            else:
                print(f"主题和侧栏更新 {replaced} 项，保留 {kept} 项。")
                print(f"补充 {added} 项快捷键，保留 {conflicts} 项冲突和其他用户设置。")
            print("安装时检查工作区和首页进程，重新加载配置，核对主机、桥接和首页画面。")
            print("未调用运行中的 Herdr，未写入任何文件。")
            return
        plan = self.page.plan()
        require(not plan["old"] or (self.root / "desk/desk.py").is_file(), "原首页文件不完整。")
        return release, merged, dict(old=old, stable=stable, page=plan, enabled=enabled, closed=closed,
                                     config=config_hash(original), merged=config_hash(merged), custom=custom)

    def check_config(self, record):
        require(config_hash(read_config(self.dest["config.toml"])) == record["config"],
                "配置被同时修改，已停止。")

    def prepare(self, release, merged, record):
        folder = self.current
        self.log("已核对菜单、接入状态、首页与构建。")
        self.check_config(record)
        self.begin("备份现有文件")
        originals = {name: node(p) for name, p in self.dest.items()}
        for name, p in self.dest.items():
            if originals[name] is None:
                continue
            if p.is_dir():
                shutil.copytree(p, folder / name, symlinks=True)
            else:
                shutil.copy2(p, folder / name)
            require(digest(folder / name) == digest(p), "备份与现有文件不一致。")
        self.log("备份完成")
        self.begin("准备原子交换")
        stage = folder / "swap"
        stage.mkdir()
        for name in (APP, PANEL, "desk"):
            shutil.copytree(release / name, stage / name, symlinks=True)
            require(digest(stage / name) == digest(release / name), "复制后校验失败。")
        if not self.fake:
            verify(stage / APP)
        verify_panel(stage / PANEL, self.fake)
        if record["custom"]:
            (stage / "desk/.user-config").touch()
        for name in KEEP:
            old = self.dest["desk"] / name
            dest = stage / "desk" / name
            if old.is_file():
                if name in ("lock", "launch.lock"):
                    os.link(old, dest)
                else:
                    shutil.copy2(old, dest)
        self.check_config(record)
        if record["merged"] != record["config"]:
            (stage / "config.toml").write_bytes(merged)
            (folder / "merged.toml").write_bytes(merged)
            if record["config"] is not None:
                shutil.copymode(self.dest["config.toml"], stage / "config.toml")
        record["pairs"] = {}
        for name, dest in self.dest.items():
            if (stage / name).exists():
                require(node(dest) == originals[name], "备份期间安装文件有变化。")
                record["pairs"][name] = [originals[name], node(stage / name)]
        save(folder / "record.json", record)
        self.log("准备完成")

    def exchange(self, record, name, restore=False):
        pair = record["pairs"].get(name)
        if not pair:
            return
        p, other = self.dest[name], self.current / "swap" / name
        same_path(p)
        same_path(other)
        state = [node(p), node(other)]
        if restore and state == pair:
            return
        require(state == (pair[::-1] if restore else pair), "目标已变化，拒绝覆盖其他安装。")
        if pair[0] is None:
            src, dest = (p, other) if restore else (other, p)
            swap(src, dest, missing=True)
        else:
            swap(p, other)

    def apply(self):
        self.backups.mkdir(mode=0o700, exist_ok=True)
        folder = self.backups / (stamp() + "-v3")
        folder.mkdir(mode=0o700)
        self.current = folder
        print("备份位置 ~/.config/herdr/backups/" + folder.name, flush=True)
        try:
            self.log("预检开始")
            release, merged, record = self.preflight()
            self.prepare(release, merged, record)
            self.begin("正常退出原菜单")
            require(state_hash(self.state) == record["stable"], "备份期间私网状态已变化。")
            self.check_config(record)
            self.detached()
            if record["old"] and not record["closed"]:
                self.check_restart()
            save(self.current / "begun", True)
            if record["old"]:
                self.stop()
            else:
                if record["closed"] and not self.closed():
                    self.keep_closed()
                    record["stable"] = state_hash(self.state)
                self.menu.parent.mkdir(exist_ok=True)
            self.log("菜单已退出")
            self.begin("交换应用")
            self.exchange(record, APP)
            self.log("应用已交换")
            if not record["closed"]:
                self.begin("启动新菜单")
                self.start()
                self.log("新菜单已启动")
            self.begin("交换首页")
            self.exchange(record, PANEL)
            self.log("控制面板已交换")
            self.exchange(record, "desk")
            self.log("首页文件已交换")
            self.begin("合并配置")
            self.check_config(record)
            self.exchange(record, "config.toml")
            if "config.toml" in record["pairs"]:
                displaced = folder / "swap/config.toml"
                require(node(displaced) == record["pairs"]["config.toml"][0] and
                        config_hash(read_config(displaced)) == record["config"],
                        "交换时配置有变化，正在恢复。")
            self.log("配置合并完成")
            self.begin("重新加载配置")
            save(self.current / "reload", True)
            self.reload()
            self.log("配置已重新加载")
            if not record["closed"]:
                self.begin("检查主机和接入状态")
                self.wait(lambda: self.status(VERSION, record["enabled"]), "主机或接入状态未就绪。")
                # On first launch the host itself creates the private network files.
                if not record["old"]:
                    record["stable"] = state_hash(self.state)
                self.log("主机授权通过" if record["enabled"] else "主机已启动，接入未启用")
            require(state_hash(self.state) == record["stable"], "原授权或私网身份发生变化。")
            self.begin("检查桥接")
            with nullcontext(self.work) if self.fake else temporary(scratch()) as work:
                probe(self.menu / "Contents/Resources/Bridge/worker.py", self.page.sock,
                      work, self.page.snapshot()["panes"])
            self.log("桥接心跳通过")
            self.begin("替换首页")
            save(self.current / "reopen", True)
            self.page.replace(record["page"], self.current)
            self.begin("复核私网状态")
            ready = not self.menu_running() if record["closed"] else self.status(VERSION, record["enabled"])
            require(ready and state_hash(self.state) == record["stable"],
                    "主机、授权或私网身份发生变化。")
            self.log("私网状态校验通过")
            save(self.current / "installed", True)
            self.log("安装完成")
            remember(self.home, self.out / "iphone")
            if record["closed"]:
                self.log(CLOSED)
            elif not record["old"]:
                self.log("1. 在 Mac 菜单栏的 Herdr Link 和手机的 Tailscale App 登录 Tailscale，用同一个账号。")
                self.log("2. 在 Herdr 首页打开「手机」，选中这台手机，允许接入。")
            elif not record["enabled"] and (self.state / "access.json").is_file():
                self.log("若刚才为更新暂停了接入，请在这台 Mac 的菜单栏选「继续接入」。")
        except (Exception, KeyboardInterrupt) as exc:
            reason = self.stage + "未完成。" + message(exc)
            if self.current:
                self.recovering = True
                self.log(reason)
                try:
                    self.rollback(self.current)
                except (Exception, KeyboardInterrupt) as failure:
                    detail = "回滚未完全确认，请使用本次备份重试。" + message(failure)
                    self.log(detail)
                    raise Failure(reason + detail) from None
            raise Failure(reason) from None

    def restore_config(self, record):
        name = "config.toml"
        pair = record["pairs"].get(name)
        if not pair:
            return
        folder = self.current
        path, staged = self.dest[name], folder / "swap" / name
        displaced = node(staged)
        if displaced == pair[1] and ("merged" not in record or node(path) != pair[0] or
                                     config_hash(read_config(staged)) == record["merged"]):
            return  # Never exchanged, or already restored without an editor racing the swap.
        if displaced != pair[0] and node(path) == pair[0]:
            # Killed after swapping out an editor save, before checking the displaced file.
            if read_config(path) != read_config(folder / name):
                return  # A still newer save is already live.
            swap(staged, path, missing=pair[0] is None)
        journal = folder / "undo.json"
        draft = folder / "undo.toml"
        same_path(draft)
        if journal.exists():
            undo = load(journal)
            if node(draft) != undo["draft"]:
                if config_hash(read_config(draft)) == undo["hash"]:
                    return
                require(node(path) == undo["draft"], "回滚期间配置有变化，请核对配置。")
                if "result" in undo and config_hash(read_config(path)) != undo["result"]:
                    return
                swap(draft, path)
            # The draft was never committed. Rebuild it from the latest editor save.
        edited = read_config(path)
        if edited is None:
            self.log("保留安装后移除配置的选择。")
            return
        original = read_config(staged)
        if "merged" in record:
            installed = read_config(folder / "merged.toml")
            require(config_hash(installed) == record["merged"], "配置备份已变化。")
        else:
            # Older journals have only the original and its inode pair.
            desk = self.dest["desk"]
            if node(desk) != record["pairs"]["desk"][1]:
                desk = folder / "swap/desk"
            template = legacy_template(live=(desk / "live_window.py").is_file())
            installed = merge(original, template)[0]
        if edited == installed and node(path) == pair[1]:
            if node(staged) == pair[0]:
                self.exchange(record, name, restore=True)
            else:
                # The editor replaced the original between the inode check and renamex_np.
                swap(path, staged)
            if read_config(staged) == edited:
                return
            # An editor saved at the exchange itself. Put its bytes back before merging.
            swap(staged, path, missing=original is None)
            edited = read_config(path)
        self.log("保留安装后修改的配置。")
        result = undo_merge(original, installed, edited)
        if result == edited:
            return
        # Keep the editor's file and the old swap pair intact across a retry.
        draft.write_bytes(result)
        shutil.copymode(path, draft)
        pending = folder / ("undo-" + stamp() + ".json")
        save(pending, dict(edited=node(path), draft=node(draft), hash=config_hash(edited), result=config_hash(result)))
        pending.replace(journal)
        swap(path, draft)
        if read_config(draft) != edited:
            swap(draft, path)
            self.log("回滚时配置再次变化，保留最新文件。")

    def rollback(self, folder):
        same_path(folder)
        require(folder.parent == self.backups and re.fullmatch(PATTERN + "-v3", folder.name)
                and folder.is_dir() and folder.stat().st_uid == os.getuid(), "备份路径不正确。")
        manual = not self.recovering
        self.current = folder
        self.recovering = True
        if (folder / "restored").exists() or not (folder / "begun").exists():
            self.log("未修改现有安装，或已回滚。")
            return
        record = load(folder / "record.json")
        if manual:
            self.detached()
            if (folder / "reopen").exists():
                session = self.page.snapshot()
                for pane in session["panes"]:
                    if marked(pane) and not matches(pane, record["page"]["old"]):
                        self.page.guard(session, pane, replacing=True)
        def private_hash():
            try:
                return state_hash(self.state)
            except OSError:
                return None  # An unreadable grant must not prevent restoring the files.

        baseline = private_hash()
        if baseline is not None and baseline != record["stable"]:
            self.log("私网状态已变化，保留当前授权和网络设置。")
        stage = folder / "swap"
        for name, pair in list(record["pairs"].items()):
            same_path(stage / name)
            if name == "config.toml" and (node(stage / name) in pair or
                    (stage / name).is_file() and node(self.dest[name]) in pair):
                continue
            require([node(self.dest[name]), node(stage / name)] in (pair, pair[::-1]),
                    "安装后文件已更换，请从最新备份开始逐次回滚。")
        self.begin("回滚")
        switched = node(self.menu) == record["pairs"][APP][1]
        if manual:
            self.detached()
        if not (folder / "restoring").exists():
            save(folder / "restoring", True)
        stopped = True
        if switched:
            try:
                # Preserve a failed pause before quitting loses the only live evidence.
                if not self.closed() and self.unsaved_stop():
                    self.keep_closed()
                self.stop()
                self.log("新菜单已退出")
            except (Failure, OSError, subprocess.SubprocessError):
                stopped = False
        self.restore_config(record)
        for name in ("desk", PANEL, APP):
            self.exchange(record, name, restore=True)
        self.log("原应用、首页文件和配置已恢复")
        errors = []
        def attempt(label, func):
            try:
                func()
                self.log(label + "通过")
            except Exception as exc:
                errors.append(label + "失败。" + message(exc))
                self.log(errors[-1])

        if stopped:
            try:
                self.restore_host(record["old"])
            except (Failure, OSError, subprocess.SubprocessError):
                self.log("原主机尚未就绪，请在首页「手机」查看接入状态。")
        else:
            self.log("未能确认菜单退出，请在首页「手机」核对接入状态。")
        if (folder / "reload").exists():
            attempt("重新加载原配置", self.reload)
        if (folder / "reopen").exists():
            attempt("恢复原首页", lambda: self.page.restore(record["page"], folder))
        if not self.closed() and (baseline is None or private_hash() != baseline):
            self.log("回滚期间私网内容有变化，请核对当前接入状态。")
        require(not errors, "回滚后仍需检查。" + "".join(errors))
        save(folder / "restored", True)
        self.log("回滚完成")


def main(args):
    check = not args or args == ["--check"]
    require(check or args == ["--apply"] or (len(args) == 2 and args[0] == "--rollback"),
            "用法 install-mac.zsh --check | --apply | --rollback <备份目录>")
    installer = Installer(check)
    if check or args == ["--apply"]:
        require(installer.root.is_dir(), "请先启动 Herdr，打开一个工作区。")
    if check:
        installer.unfinished()
        return installer.preflight(True)
    fd = os.open(installer.root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("另一项安装正在运行。") from None
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, signal.default_int_handler)
        if args == ["--apply"]:
            installer.unfinished()
            installer.apply()
        else:
            installer.rollback(Path(args[1]).expanduser().absolute())
    finally:
        os.close(fd)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main(sys.argv[1:])
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit(message(exc))
