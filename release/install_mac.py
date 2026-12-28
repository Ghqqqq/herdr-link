"""User-invoked local upgrade. Journal the swap identities before the first live change."""
import ctypes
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
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_merge import merge
from home import Home
from package import APP, HERE, VERSION, digest, stamp, validate, verify, version
from probe import Failure, probe, require, scratch

KEEP = ("AccountBridge", "LICENSE-SwitcherCore.txt", ".zshenv", "lock", "launch.lock")
VOLATILE = {"status.json", "tailscaled.log1.txt", "tailscaled.log2.txt", "ledger.db", "ledger.db-journal"}
STEPS = ("预检开始", "备份完成", "准备完成", "菜单已退出", "应用已交换", "新菜单已启动", "首页文件已交换",
         "配置合并完成", "配置已重新加载", "主机授权通过", "桥接心跳通过", "新首页已创建",
         "首页绘制通过", "首页切换完成", "私网状态校验通过", "安装完成")
PATTERN = r"\d{8}-\d{6}-\d{6}"
SAFE_PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def same_path(p):
    require(p.is_absolute() and p.resolve() == p and not p.is_symlink(), "路径包含链接或越界，已停止。")


def state_hash(root):
    # Hash all stable content, including access.json, tailscaled.state, SSH keys and ledger.key.
    h = hashlib.sha256()
    for file in sorted(root.rglob("*")):
        name = file.relative_to(root).as_posix()
        require(not file.is_symlink(), "私网目录有链接，已停止。")
        if (name in VOLATILE or re.fullmatch(r"\.tmp-[0-9]+", name)
                or re.fullmatch(r"profile-data/[^/]+/netmap-cache/.*", name)):
            continue
        if file.is_file():
            h.update(name.encode() + b"\0")
            h.update(bytes.fromhex(digest(file)))
    return h.hexdigest()


def swap(one, two):
    # Darwin RENAME_SWAP leaves both objects present even if interrupted at the syscall.
    lib = ctypes.CDLL(None, use_errno=True)
    rc = lib.renamex_np(os.fsencode(one), os.fsencode(two), 2)
    require(rc == 0, "原子交换失败，请确认目录位于同一块支持交换的磁盘。")


def node(p):
    st = p.lstat()
    return [st.st_dev, st.st_ino]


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
        self.dest = {APP: self.home / "Applications" / APP, "desk": self.root / "desk",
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

    def status(self, target):
        try:
            obj = load(self.state / "status.json")
            if not self.fake:
                pid = int(obj["pid"])
                buf = ctypes.create_string_buffer(4096)
                lib = ctypes.CDLL("/usr/lib/libproc.dylib")
                if pid <= 1 or lib.proc_pidpath(pid, buf, len(buf)) <= 0 or (
                        Path(os.fsdecode(buf.value)) != self.menu / "Contents/MacOS/HerdrPeer"):
                    return False
            return (obj.get("state") == "Running" and obj.get("enabled") is True and
                    obj.get("version") == target and obj.get("herdrAvailable") is True and
                    obj.get("webReady") is True)
        except (OSError, ValueError, KeyError):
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
        self.menu_running(quit_app=True)
        def stopped():
            if self.menu_running():
                return False
            if self.fake:
                return True
            with (self.state / "running.lock").open("rb") as fd:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except BlockingIOError:
                    return False
        self.wait(stopped, "菜单或主机仍在运行，没有强制退出。", 20)

    def start(self):
        if self.fake:
            self.run(self.tools / "menu", "start")
        else:
            self.run("/usr/bin/open", "-g", "-j", self.menu)
        self.wait(self.menu_running, "菜单启动失败。", 12)

    def reload(self):
        self.run(self.tools / "herdr", "server", "reload-config")

    def preflight(self, check=False):
        builds = [p for p in self.out.glob("*") if re.fullmatch(PATTERN, p.name)
                  and (p / "ready.json").is_file()]
        release = max(builds, default=None)
        require(release, "未找到已通过检查的构建，请先运行 release/build-mac.zsh。")
        same_path(release)
        current_desk = validate(release, self.fake, preview=check)
        for p in self.dest.values():
            digest(p)
        if not self.fake:
            verify(self.menu)
        old = version(self.menu)
        require(old in ("2.3", VERSION), "当前 Mac 版本不在支持范围内。")
        access = load(self.state / "access.json")
        require(access.get("owner") and access.get("device") and access.get("enabled") is True and
                (self.state / "tailscaled.state").is_file(), "原有授权或私网身份不完整。")
        stable = state_hash(self.state)
        template = release / "config.toml" if current_desk else HERE.parent / "mac/desktop/config.toml"
        merged, added, conflicts, replaced, kept = merge(self.dest["config.toml"].read_bytes(), template.read_bytes())
        attached = load(self.state / "status.json").get("attached")
        ready = self.status(old)
        require(all(p.stat().st_dev == self.root.stat().st_dev for p in self.dest.values()),
                "备份与应用不在同一磁盘。")
        if check:
            if current_desk:
                print(f"只读检查 · Mac {old} → {VERSION}（12），构建 {release.name}，签名与文件通过。")
            else:
                print(f"只读检查 · Mac {old} → {VERSION}（12）。已有构建仍带旧首页，无法安装。")
                print("请重新构建。以下按当前源码的新版首页与配置预览。")
            print("原授权已启用，私网身份可读取。", "主机 Running。" if ready else "主机尚未就绪。")
            print("备份应用、desk 与 config.toml 到 ~/.config/herdr/backups/<时间>-v3/。")
            print("正常退出菜单，原子交换 ~/Applications/Herdr Link.app，启动新菜单。")
            print("安装 desk、bridge 与 assets，保留账号助手、许可、启动文件及锁。")
            print(f"主题和侧栏更新 {replaced} 项，保留 {kept} 项。")
            print(f"补充 {added} 项快捷键，保留 {conflicts} 项冲突和其他用户设置。")
            print("执行 herdr server reload-config。只替换独立首页，缺失则新建，保留其他窗格。")
            print("核对主机、原授权、桥接心跳、首页画面与私网哈希。失败自动回滚。")
            if attached:
                print("当前有远控连接，请先断开手机端远控再安装。")
            print("未调用运行中的 Herdr，首页数量和进程将在安装前核对。未写入任何文件。")
            return
        require(ready and self.menu_running(), "请先确认原菜单和已授权主机正常运行。")
        require(not attached, "远控正在使用，请先断开远控后重试。")
        require(self.page.sock.is_socket(), "未找到当前 Herdr 服务。")
        plan = self.page.plan()
        return release, merged, dict(old=old, stable=stable, page=plan,
                                     config=digest(self.dest["config.toml"]))

    def prepare(self, release, merged, record):
        folder = self.current
        self.log("已核对原菜单、授权、首页与构建。")
        self.begin("备份现有文件")
        for name, p in self.dest.items():
            if p.is_dir():
                shutil.copytree(p, folder / name, symlinks=True)
            else:
                shutil.copy2(p, folder / name)
            require(digest(folder / name) == digest(p), "备份与现有文件不一致。")
        self.log("备份完成")
        self.begin("准备原子交换")
        stage = folder / "swap"
        stage.mkdir()
        for name in (APP, "desk"):
            shutil.copytree(release / name, stage / name, symlinks=True)
            require(digest(stage / name) == digest(release / name), "复制后校验失败。")
        if not self.fake:
            verify(stage / APP)
        for name in KEEP:
            old = self.dest["desk"] / name
            dest = stage / "desk" / name
            if old.is_file():
                if name in ("lock", "launch.lock"):
                    os.link(old, dest)
                else:
                    shutil.copy2(old, dest)
        if merged != (folder / "config.toml").read_bytes():
            (stage / "config.toml").write_bytes(merged)
            shutil.copymode(self.dest["config.toml"], stage / "config.toml")
        record["pairs"] = {name: [node(dest), node(stage / name)] for name, dest in self.dest.items()
                           if (stage / name).exists()}
        save(folder / "record.json", record)
        self.log("准备完成")

    def exchange(self, record, name, restore=False):
        pair = record["pairs"].get(name)
        if not pair:
            return
        p, other = self.dest[name], self.current / "swap" / name
        same_path(other)
        state = [node(p), node(other)]
        if restore and state == pair:
            return
        require(state == (pair[::-1] if restore else pair), "目标已变化，拒绝覆盖其他安装。")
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
            require(state_hash(self.state) == record["stable"] and
                    not load(self.state / "status.json").get("attached"),
                    "备份期间授权或远控连接已变化。")
            save(self.current / "begun", True)
            self.stop()
            self.log("菜单已退出")
            self.begin("交换应用")
            self.exchange(record, APP)
            self.log("应用已交换")
            self.begin("启动新菜单")
            self.start()
            self.log("新菜单已启动")
            self.begin("交换首页")
            self.exchange(record, "desk")
            self.log("首页文件已交换")
            self.begin("合并配置")
            require(digest(self.dest["config.toml"]) == record["config"], "配置被同时修改，已停止。")
            self.exchange(record, "config.toml")
            self.log("配置合并完成")
            self.begin("重新加载配置")
            save(self.current / "reload", True)
            self.reload()
            self.log("配置已重新加载")
            self.begin("检查主机和原授权")
            self.wait(lambda: self.status(VERSION), "主机未报告 Running、原授权或网页服务未就绪。")
            require(state_hash(self.state) == record["stable"], "原授权或私网身份发生变化。")
            self.log("主机授权通过")
            self.begin("检查桥接")
            work = self.work if self.fake else scratch()
            probe(self.menu / "Contents/Resources/Bridge/worker.py", self.page.sock,
                  work, self.page.snapshot()["panes"])
            self.log("桥接心跳通过")
            self.begin("替换首页")
            save(self.current / "reopen", True)
            self.page.replace(record["page"], self.current)
            self.begin("复核私网状态")
            require(self.status(VERSION) and state_hash(self.state) == record["stable"],
                    "主机、授权或私网身份发生变化。")
            self.log("私网状态校验通过")
            save(self.current / "installed", True)
            self.log("安装完成")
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

    def rollback(self, folder):
        same_path(folder)
        require(folder.parent == self.backups and re.fullmatch(PATTERN + "-v3", folder.name)
                and folder.is_dir() and folder.stat().st_uid == os.getuid(), "备份路径不正确。")
        self.current = folder
        self.recovering = True
        if (folder / "restored").exists() or not (folder / "begun").exists():
            self.log("未修改现有安装，或已回滚。")
            return
        record = load(folder / "record.json")
        # A later manual rollback may follow legitimate key rotation or a
        # newly created ledger. Compare with the state at rollback time.
        baseline = state_hash(self.state) if (folder / "installed").exists() else record["stable"]
        stage = folder / "swap"
        for name, pair in list(record["pairs"].items()):
            same_path(stage / name)
            if name == "config.toml" and node(stage / name) == pair[1]:
                # Our draft is still in staging, e.g. an editor saved a new inode
                # just before the merge. Leave that live file alone.
                del record["pairs"][name]
                continue
            require([node(self.dest[name]), node(stage / name)] in (pair, pair[::-1]),
                    "安装后文件已更换，请从最新备份开始逐次回滚。")
        self.begin("回滚")
        switched = node(self.menu) == record["pairs"][APP][1]
        if switched:
            self.stop()
            self.log("新菜单已退出")
        for name in ("config.toml", "desk", APP):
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

        def restart():
            if not self.menu_running():
                self.start()
            self.wait(lambda: self.status(record["old"]), "原主机未就绪。")
        attempt("恢复原菜单", restart)
        if (folder / "reload").exists():
            attempt("重新加载原配置", self.reload)
        if (folder / "reopen").exists():
            attempt("恢复原首页", lambda: self.page.restore(record["page"], folder))
        if state_hash(self.state) != baseline:
            errors.append("私网内容有变化，安装器未改写私网文件。")
        require(not errors, "回滚后仍需检查。" + "".join(errors))
        save(folder / "restored", True)
        self.log("回滚完成")


def main(args):
    check = not args or args == ["--check"]
    require(check or args == ["--apply"] or (len(args) == 2 and args[0] == "--rollback"),
            "用法 install-mac.zsh --check | --apply | --rollback <备份目录>")
    installer = Installer(check)
    if check:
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
            for folder in installer.backups.glob("*-v3"):
                require(not (folder / "begun").exists() or (folder / "installed").exists()
                        or (folder / "restored").exists(), "检测到中断的安装，请先用对应备份回滚。")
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
