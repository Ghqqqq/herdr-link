#!/opt/homebrew/bin/python3 -IB
"""Generic builds only use local signing inputs. Device operations are a separate explicit entry point."""
import ctypes
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import plistlib
import re
import select
import shutil
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iphone_reminder import latest, remember, summary
from package import HERE, ROOT, copy, digest, release_version, stamp
from probe import Failure, require, scratch, temporary

PREVIOUS = Path.home() / "Documents/Codex/2026-12-26/he/work/ios-install"
OUT = HERE / "out/iphone"
BUNDLE = "local.herdr.handheld"
VERSION = release_version(ROOT)    # a new build number for every delivery, iOS skips an equal one
OLD = ("1.2.0", "3")
APP = "HerdrLink.app"
PRODUCT = "Build/Products/Release-iphoneos/" + APP
REACHED = ("wired", "localNetwork")       # a cable, or the same Wi-Fi as this Mac
LOGIN = "Xcode 未确认原个人账户。请打开 Xcode → Settings → Apple Accounts，登录原账户后重试。"
CONNECT = "请让原 iPhone 和这台 Mac 连同一个 Wi-Fi，或用数据线连接。"
UNLOCK = "请解锁 iPhone 并保持亮屏。"
UNCLEAR = "Xcode 无法完成手机操作。请检查数据线、解锁状态和开发者信任。"
CLOSE = "请先保存草稿，从多任务界面划掉 Herdr Link，完全退出应用。"
MODE = "请在 iPhone 的「设置 → 隐私与安全性 → 开发者模式」中开启开发者模式，按提示重新启动。"
PROFILE_DIRS = ("Library/Developer/Xcode/UserData/Provisioning Profiles", "Library/MobileDevice/Provisioning Profiles")
LIFETIME = timedelta(days=7)
DAY = timedelta(days=1)
WAIT = ContextVar("phone_wait", default=None)


def say(text):
    print(text, flush=True)


def remaining(seconds=math.inf):
    if deadlines := WAIT.get():
        # macOS uptime can stop during sleep. Waking up must not extend consent.
        seconds = min(seconds, deadlines[0] - time.monotonic(), deadlines[1] - time.time())
        require(seconds > 0, "等待时间已到，未安装。")
    return seconds


def command(args, error, timeout=30, **kwargs):
    result = subprocess.run(args, timeout=remaining(timeout), capture_output=True, **kwargs)
    require(result.returncode == 0, error)
    return result.stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


def now():
    return datetime.now(timezone.utc)


def local(expiry):
    return expiry.astimezone().strftime("%Y-%m-%d %H:%M %Z")


@dataclass(frozen=True)
class Target:
    team: str
    pin: str

    def matches(self, udid):
        return isinstance(udid, str) and bool(re.fullmatch(r"[A-Fa-f0-9-]{18,50}", udid)) and (
            sha(udid.encode()) == self.pin)


def local_target():
    pin = (PREVIOUS / "target.sha256").read_text().strip()
    project = (PREVIOUS / "Personal/HerdrLink.xcodeproj/project.pbxproj").read_bytes()
    require(re.fullmatch(r"[a-f0-9]{64}", pin) and
            sha(project) == (PREVIOUS / "personal-project.sha256").read_text().strip(),
            "上次安装的配对记录或个人工程已变动，停止安装。")
    teams = set(re.findall(rb'\bDEVELOPMENT_TEAM = "?([A-Z0-9]{10})"?;', project))
    require(len(teams) == 1 and BUNDLE.encode() in project, "无法确定上次安装的团队或应用标识。")
    return Target(next(iter(teams)).decode(), pin)


def previous_target():
    target = local_target()
    prefix = ["/usr/bin/defaults", "read", "com.apple.dt.Xcode"]
    prefs = command([*prefix, "IDEProvisioningTeamByIdentifier"], LOGIN)
    accounts = command([*prefix, "DVTDeveloperAccountManagerAppleIDLists"], LOGIN)
    require(re.search(rb"[0-9A-Fa-f-]{32,36}|[^\s]+@[^\s]+", accounts) and
            set(re.findall(rb'\bteamID\s*=\s*"?([A-Z0-9]{10})"?\s*;', prefs)) == {target.team.encode()} and
            b"isFreeProvisioningTeam = 1;" in prefs and b'teamType = "Personal Team";' in prefs, LOGIN)
    return target


def read_profile(path):
    return plistlib.loads(command(["/usr/bin/security", "cms", "-D", "-i", path], "无法读取开发描述文件。"))


def profile(path, target, *, exclusive=False):
    data = read_profile(path)
    devices = data["ProvisionedDevices"]
    require(data["TeamIdentifier"] == [target.team] and
            data["Entitlements"]["application-identifier"] == target.team + "." + BUNDLE and
            data.get("LocalProvision") is True and
            any(target.matches(v) for v in devices) and
            (not exclusive or (isinstance(devices, list) and len(devices) == 1 and not data.get("ProvisionsAllDevices"))),
            "描述文件与原个人团队、应用标识或手机不匹配。")
    return data["ExpirationDate"].replace(tzinfo=timezone.utc)


def local_profiles(target, *, exclusive=False):
    for index, base in enumerate(PROFILE_DIRS):
        for p in (Path.home().resolve() / base).glob("*.mobileprovision"):
            try:
                identity = p.lstat()
                if exclusive and (not stat.S_ISREG(identity.st_mode) or p.parent.resolve() != p.parent):
                    continue
                yield index, p, profile(p, target, exclusive=exclusive), identity
            except (Failure, KeyError, OSError, ValueError, TypeError, AttributeError, plistlib.InvalidFileException):
                continue


def has_local_profile(target):
    return any(end > now() + timedelta(minutes=5) for _, _, end, _ in local_profiles(target))


def move_profile(src, dst):
    # Darwin RENAME_EXCL never replaces a file Xcode created in the meantime.
    lib = ctypes.CDLL(None, use_errno=True)
    if lib.renamex_np(os.fsencode(src), os.fsencode(dst), 4):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def private_folder(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(path.resolve() == path and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "请检查描述文件备份目录的权限。")


def restore_profiles(checked=None):
    # The directory itself is the journal. A crash between any two renames is safe.
    pending = OUT / "renewing"
    target = None
    for index, base in enumerate(PROFILE_DIRS):
        for saved in (pending / str(index)).glob("*.mobileprovision"):
            dest = Path.home().resolve() / base / saved.name
            require(saved.resolve() == saved and dest.parent.resolve() == dest.parent and saved.is_file(),
                    "描述文件目录已变动，请检查后重试。")
            if checked is not None:
                # Even the local signature reader may have failed during this build.
                require(checked.get(saved) == sha(saved.read_bytes()), "备份的描述文件有变化，请检查后重试。")
            else:
                if target is None:
                    target = local_target()  # Recovery must also work when Xcode is logged out.
                profile(saved, target, exclusive=True)
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                move_profile(saved, dest)
            except FileExistsError:
                move_profile(saved, dest.with_name(stamp() + ".mobileprovision"))


class Expiring(Failure):
    pass


def verify(app, target, expected):
    command(["/usr/bin/codesign", "--verify", "--strict", "--deep", app], "应用签名校验未通过。")
    ent = plistlib.loads(command(["/usr/bin/codesign", "-d", "--entitlements", ":-", app], "无法核对签名团队。"))
    info = plistlib.loads((app / "Info.plist").read_bytes())
    require(ent.get("application-identifier") == target.team + "." + BUNDLE and
            ent.get("com.apple.developer.team-identifier") == target.team and
            info["CFBundleIdentifier"] == BUNDLE and info["DTPlatformName"] == "iphoneos" and
            (info["CFBundleShortVersionString"], info["CFBundleVersion"]) == expected,
            "签名团队、应用标识、版本或构建号不符。")
    expiry = profile(app / "embedded.mobileprovision", target)
    if expiry <= now() + timedelta(minutes=5):
        raise Expiring("签名即将到期或已到期，请重新签名。")
    return expiry


NODE = "ios/_build/Node"                 # the built-in connection, made by ios/NodeBridge/build.sh


def node(base):
    """A delivery always has it. Builds it again when its source is newer."""
    made, source = base / NODE / "HerdrNode.xcframework/Info.plist", base / "ios/NodeBridge"
    newest = max(p.stat().st_mtime for p in source.iterdir() if p.suffix in (".go", ".mod", ".sum", ".py", ".sh"))
    if not made.is_file() or made.stat().st_mtime < newest:
        say("正在构建内置连接，需要几分钟…")
        done = subprocess.run(["/bin/bash", source / "build.sh"], cwd=base, capture_output=True, timeout=900)
        require(done.returncode == 0 and made.is_file(), "内置连接构建失败，请运行 ios/NodeBridge/build.sh 查看原因。")
        os.utime(made)
    for part in ("ios-arm64/libHerdrNode.a", "ios-arm64/Headers/module.modulemap"):
        require((base / NODE / "HerdrNode.xcframework" / part).is_file(), "内置连接不完整，请重新运行 ios/NodeBridge/build.sh。")


def source_hash(base):
    parts = ("ios/project.yml", "ios/Source", "ios/Vendor", "ios/Resources", "ios/NodeBridge", NODE, "assets")
    return sha("".join(digest(base / part) for part in parts).encode())


def cached(target, source=None, installed=False, version=VERSION):
    expiring = None
    for record in sorted(OUT.glob("*/signed.json"), reverse=True):
        try:
            meta = json.loads(record.read_text())
            app = record.parent / APP
            if installed and not (record.parent / "installed").exists():
                continue
            if source and meta["source"] != source:
                continue
            if meta["app"] == digest(app):
                return app, verify(app, target, version)
        except Expiring as exc:
            expiring = exc
        except (Failure, ValueError, KeyError, OSError):
            continue
    if installed and expiring:
        raise expiring
    return None


class NoRenewal(Failure):
    pass


@dataclass
class Renewal:
    previous: datetime | None = None
    declined: bool = False


def build(target, *, generic, renewal=None, keep_failed=False):
    if generic:
        require(has_local_profile(target), "没有与原手机匹配的有效本地描述文件。此次不会向 Apple 请求新签名。")
    node(ROOT)
    source = source_hash(ROOT)
    if generic:
        return signed_build(target, source, updates=False, keep_failed=keep_failed)
    existing = cached(target, source)
    cutoff = now() + LIFETIME - DAY
    if existing and existing[1] > cutoff:
        say("已核对源码，复用签名仍有效的构建。")
        return existing

    profiles = list(local_profiles(target, exclusive=True))
    before = existing[1] if existing else max((end for _, _, end, _ in profiles), default=None)
    if before is None or before > cutoff:
        return signed_build(target, source, updates=True, keep_failed=keep_failed)
    if renewal is None:
        renewal = Renewal()
    renewal.previous = before
    say("正在向 Apple 申请续签…")
    pending = OUT / "renewing"
    checked = {}
    try:
        for index, path, end, identity in profiles:
            if end > cutoff:
                continue
            folder = pending / str(index)
            private_folder(pending)
            private_folder(folder)
            saved = folder / path.name
            checked[saved] = sha(path.read_bytes())
            current = path.lstat()
            require(os.path.samestat(identity, current) and identity.st_ctime_ns == current.st_ctime_ns,
                    "描述文件有变化，请重试。")
            move_profile(path, saved)
        result = signed_build(target, source, updates=True, minimum=before, keep_failed=keep_failed)
        if result[1] > before:
            if checked:
                move_profile(pending, OUT / ("profiles-" + stamp()))
            return result
    except NoRenewal:
        result = None
    finally:
        restore_profiles(checked)

    renewal.declined = True
    if result:
        return result
    if existing:
        require(source_hash(ROOT) == source, "构建期间源码有变化，请重新构建。")
        return existing
    require(has_local_profile(target), "Apple 这次没有给新的描述文件，原签名已到期。请联网后重试。")
    return signed_build(target, source, updates=False, minimum=before, keep_failed=keep_failed)


def signed_build(target, source, *, updates, minimum=None, keep_failed=False):
    say("正在构建 {}（{}）并核对个人开发签名…".format(*VERSION))
    with temporary(scratch(), keep_failed) as work:
        return sign_in(work, target, source, updates, minimum)


def sign_in(work, target, source, updates, minimum):
    project = work / "ios"
    project.mkdir()
    for name in ("Source", "Vendor", "Resources", "Tests", "UITests", "NodeBridge", "_build/Node"):
        (project / name).parent.mkdir(exist_ok=True)
        copy(ROOT / "ios" / name, project / name)
    copy(ROOT / "assets", work / "assets")
    shutil.copy2(ROOT / "ios/project.yml", project)
    require(source_hash(work) == source, "源码正在更新，请稍后再试。")
    command(["/opt/homebrew/bin/xcodegen", "generate"], "生成工程失败，请检查 XcodeGen 和项目文件。", cwd=project)
    args = ["/usr/bin/xcodebuild", "-project", project / "HerdrLink.xcodeproj", "-scheme", "HerdrLink",
            "-configuration", "Release", "-destination", "generic/platform=iOS", "-destination-timeout", "30",
            "-derivedDataPath", work / "DerivedData", "-disableAutomaticPackageResolution",
            "CODE_SIGN_STYLE=Automatic", "CODE_SIGN_IDENTITY=Apple Development", "DEVELOPMENT_TEAM=" + target.team]
    if updates:
        args.append("-allowProvisioningUpdates")
    result = subprocess.run([*args, "build"], cwd=project, capture_output=True, timeout=420)
    if result.returncode:
        error = (result.stdout + result.stderr).lower()
        if updates and minimum and b".swift:" not in error and any(word in error for word in (
                b"no profiles", b"failed to register bundle identifier", b"failed to create provisioning profile",
                b"communication with apple failed", b"couldn't communicate with apple", b"network is offline",
                b"not connected to the internet", b"network connection was lost")):
            raise NoRenewal("Apple 这次没有给新的描述文件。")
        if any(word in error for word in (b"no accounts", b"log in", b"authentication", b"failed to load account")):
            raise Failure(LOGIN)
        if any(word in error for word in (b"no profiles", b"provisioning profile", b"signing certificate", b"codesign failed")):
            raise Failure("Xcode 未能使用原团队的开发证书或描述文件，请检查签名和证书有效期。")
        # Only source basenames and line numbers. Never expose accounts, devices or raw build output.
        lines = re.findall(rb"/([A-Za-z0-9_+.-]+\.swift:\d+:\d+): error:", result.stdout + result.stderr)
        if lines:
            raise Failure("Swift 编译失败，请检查 " + "、".join(dict.fromkeys(x.decode() for x in lines[:5])) + "。")
        raise Failure("Xcode 构建失败，退出码 " + str(result.returncode) + "。请检查项目和开发签名。")
    built = work / "DerivedData" / PRODUCT
    expiry = verify(built, target, VERSION)
    require((built / "HerdrLink").stat().st_size > 15_000_000, "签出的 App 里没有内置连接。")
    if minimum and expiry < minimum:
        raise NoRenewal("新签名比原来的更早到期，停止覆盖。")
    dest = OUT / stamp()
    dest.mkdir(parents=True)
    app = dest / APP
    shutil.copytree(built, app, symlinks=True)
    expiry = verify(app, target, VERSION)
    (dest / "signed.json").write_text(json.dumps(dict(source=source, app=digest(app))))
    require(source_hash(ROOT) == source, "构建期间源码有变化，请重新构建。")
    return app, expiry


def device_result(*args, timeout=20):
    result = subprocess.run(["/usr/bin/xcrun", "devicectl", *args, "--timeout", str(timeout), "--json-output", "-"],
                            capture_output=True, timeout=remaining(timeout + 15))
    if result.returncode:
        text = (result.stdout + result.stderr).lower()
        for word, msg in [(b"developer mode is disabled", MODE), (b"locked", UNLOCK), (b"unlock", UNLOCK),
                          (b"untrusted", "请在「设置 → 通用 → VPN 与设备管理」确认自己的开发者账户。"),
                          (b"not paired", CONNECT), (b"timed out", CONNECT), (b"disconnected", CONNECT),
                          (b"device is not connected", CONNECT), (b"unable to find a device", CONNECT)]:
            if word in text:
                raise Failure(msg)
        raise Failure(UNCLEAR)
    data = json.loads(result.stdout)
    require(data.get("info", {}).get("outcome") == "success" and isinstance(data.get("result"), dict),
            "未取得 Xcode 的成功回执。")
    return data["result"]


def choose(rows, target):
    wired = [r for r in rows if r.get("connectionProperties", {}).get("transportType") in REACHED
             and (r.get("hardwareProperties", {}).get("deviceType", "").lower() == "iphone"
                  or r.get("hardwareProperties", {}).get("productType", "").startswith("iPhone"))]
    require(wired, CONNECT)
    require(len(wired) == 1 and target.matches(wired[0]["hardwareProperties"].get("udid")),
            "请只连接上次安装使用的那台 iPhone，不能安装到其他设备。")
    d = wired[0]
    require(d["connectionProperties"].get("pairingState") == "paired", CONNECT)
    require(d["deviceProperties"].get("developerModeStatus") == "enabled", MODE)
    return d["identifier"]


def invoke(device, group, action, *args, timeout=25):
    return device_result("device", group, action, "--device", device, *args, timeout=timeout)


def phone(target):
    device = choose(device_result("list", "devices")["devices"], target)
    state = invoke(device, "info", "lockState")
    require(state.get("passcodeRequired") is False and state.get("unlockedSinceBoot") is True, UNLOCK)
    return device


def installed_version(device):
    rows = invoke(device, "info", "apps", "--bundle-id", BUNDLE)["apps"]
    require(len(rows) == 1 and rows[0].get("bundleIdentifier") == BUNDLE and rows[0].get("builtByDeveloper")
            and rows[0].get("name") in ("HerdrLink", "Herdr Link"), "未确认旧版 Herdr Link，已停止覆盖。")
    return rows[0].get("version"), str(rows[0].get("bundleVersion"))


def processes(device):
    rows = invoke(device, "info", "processes", "--search", "HerdrLink")["runningProcesses"]
    return [p.get("processIdentifier") for p in rows if str(p.get("executable", "")).endswith("/HerdrLink.app/HerdrLink")]


def running(device):
    return bool(processes(device))


def attached():
    """Whether the phone is connected to this Mac now. Unknown counts as connected."""
    try:
        return bool(json.loads((Path.home() / ".config/herdr/iphone-net/status.json").read_text())["attached"])
    except (OSError, ValueError, KeyError, TypeError):
        return True


def close_leftover(device, wait=6):
    """Give iOS time to finish closing. A running process may be serving another Mac."""
    if running(device) and not attached():
        time.sleep(wait)


def original(target):
    app = PREVIOUS / "DerivedData" / PRODUCT
    meta = json.loads((PREVIOUS / "signed-target.json").read_text())
    require(meta["bundle"] == BUNDLE and meta["sourceVersion"] == OLD[0] and
            meta["digest"] == sha((app / "HerdrLink").read_bytes()), "旧版安装包已变化，停止覆盖。")
    return app, verify(app, target, OLD)


def deploy(device, app, expected):
    invoke(device, "install", "app", str(app), timeout=115)
    require(installed_version(device) == expected, "手机上的实际版本不符。")
    invoke(device, "process", "launch", BUNDLE, timeout=35)
    time.sleep(1.6)
    require(running(device) and installed_version(device) == expected, "未确认新版持续运行。")


def may_replace(old, new=VERSION):
    """Never back to an older one: its data may be more than that one can read."""
    def order(version):
        return tuple(int(part) for part in version[0].split(".")), int(version[1])
    return old == OLD or (3, 0, 0) <= order(old)[0] <= order(new)[0] and order(old)[1] <= order(new)[1]


def last_install():
    # An older build may have been installed again more recently than a newer one.
    try:
        path = latest(OUT)
        if not path:
            return None
        text = path.read_text()
        if text.strip() == "verified":
            app = path.parent / APP
            info = plistlib.loads((app / "Info.plist").read_bytes())
            end = read_profile(app / "embedded.mobileprovision")["ExpirationDate"]
            return (info["CFBundleShortVersionString"], info["CFBundleVersion"]), end.replace(tzinfo=timezone.utc)
        data = json.loads(text)
        end = datetime.fromisoformat(data["expiry"])
        if end.tzinfo:
            return (data["version"], data["build"]), end
    except (Failure, KeyError, ValueError, OSError, TypeError, AttributeError, plistlib.InvalidFileException,
            subprocess.TimeoutExpired):
        return None


def record_install(app, version, expiry):
    folder = OUT / "rollback" if version == OLD else app.parent
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "installed.tmp"
    tmp.write_text(json.dumps(dict(version=version[0], build=version[1], expiry=expiry.isoformat())) + "\n")
    tmp.replace(folder / "installed")
    remember(Path.home(), OUT)


def duration(delta):
    hours = delta.seconds // 3600
    if delta.days:
        return f"{delta.days} 天" + (f" {hours} 小时" if hours else "")
    return f"{hours} 小时" if hours else "不到 1 小时"


def status(as_json=False):
    last = last_install()
    if as_json:
        return say(summary(last[1] if last else None))
    if not last:
        say("这台 Mac 还没有可读取的 iPhone 安装记录。")
        return
    (version, build), end = last
    left = end - now()
    if left <= timedelta():
        note = "已到期，请尽快续签。"
    elif LIFETIME - left >= DAY:
        note = f"还剩 {duration(left)}，现在续签预计可多 {duration(LIFETIME - left)}。"
    else:
        note = f"还剩 {duration(left)}，现在续签预计延长不足 1 天，暂时无需续签。"
    say(f"这台 Mac 上次安装了 {version}（构建 {build}）。签名有效至 {local(end)}，{note}")


def signature_result(expiry, before, declined):
    retry = "Apple 这次没有给新的，到期前一天再试。" if declined else ""
    if declined and before == expiry:
        return f"签名仍到 {local(expiry)}，" + retry
    text = f"签名有效至 {local(expiry)}"
    if not before:
        return text + "。没有上次的到期记录。" + retry
    if expiry == before:
        return text + "，到期时间不变。"
    change = "多" if expiry > before else "少"
    return text + f"，比之前{change} {duration(abs(expiry - before))}。" + retry


def ready(target, restore, prepared, renewal, keep_failed):
    device = phone(target)
    old = installed_version(device)
    require(may_replace(old), "当前版本与本次更新不匹配，停止覆盖。")
    if not prepared:
        close_leftover(device)
    require(not running(device), CLOSE)
    if restore:
        require(old == VERSION, "手机上已是旧版。")
        app, _ = original(target)
        expected = OLD
    else:
        app, _ = prepared or build(target, generic=False, renewal=renewal, keep_failed=keep_failed)
        expected = VERSION
    confirmed = False
    try:
        fallback = original(target) if old == OLD else cached(target, installed=True, version=old)
    except Expiring:
        fallback = None
        if not restore and old != expected:
            say("原版本签名已到期或即将到期，升级后无法回退。仍要升级请输入 y 并回车。")
            try:
                while WAIT.get() and not select.select([sys.stdin], [], [], remaining(5))[0]:
                    pass
                answer = input()
            except (EOFError, OSError):
                answer = ""
            confirmed = answer.strip().lower() == "y"
            require(confirmed, "已取消升级，未安装。")
            remaining()
    if restore and not fallback:
        # An interrupted update may have reached the phone but missed its final receipt.
        fallback = cached(target)
    require(fallback or old == expected or confirmed, "没有可验证的原版本备份，停止覆盖。")
    expiry = verify(app, target, expected)
    require(phone(target) == device and installed_version(device) == old,
            "安装前手机状态有变化，请解锁、退出应用后重试。")
    require(not running(device), CLOSE)
    return device, old, app, expected, fallback, expiry


def wait_ready(target, renewal, hours, keep_failed):
    prepared = build(target, generic=False, renewal=renewal, keep_failed=keep_failed)
    say(f"最多等待 {hours:g} 小时，条件满足后将安装。按 Ctrl+C 可取消等待。")
    seen = set()
    with WAIT.set((time.monotonic() + hours * 3600, time.time() + hours * 3600)):
        while True:
            remaining()
            try:
                result = ready(target, False, prepared, renewal, keep_failed)
                remaining()
                return result
            except subprocess.TimeoutExpired as exc:
                remaining()
                if isinstance(exc.cmd, (list, tuple)) and "devicectl" not in exc.cmd:
                    raise
                message = CONNECT
            except Failure as exc:
                message = str(exc)
                if message == UNCLEAR:
                    message = CONNECT    # a radio link can drop for a moment, and nothing has been installed yet
                if message not in (CONNECT, UNLOCK, CLOSE):
                    raise
            if message not in seen:
                say(message)
                seen.add(message)
            time.sleep(remaining(5))


def install(target, restore=False, *, hours=None, keep_failed=False):
    last = last_install()
    renewal = Renewal()
    if hours is None:
        result = ready(target, restore, None, renewal, keep_failed)
    else:
        result = wait_ready(target, renewal, hours, keep_failed)
    # Once an installation starts, only the normal verification and recovery path may run.
    device, old, app, expected, fallback, expiry = result
    say("已核对原手机、原个人团队和应用标识。正在覆盖安装并启动，不会卸载应用。")
    try:
        deploy(device, app, expected)
    except (Exception, KeyboardInterrupt) as exc:
        msg = str(exc) if isinstance(exc, Failure) else "安装或启动未得到确认。"
        try:
            require(phone(target) == device, CONNECT)
            current = installed_version(device)
            if old != expected and current == old:
                raise OriginalKept
            require(current == expected and fallback, "没有可用备份。")
            old_expiry = verify(fallback[0], target, old)
            require(phone(target) == device and installed_version(device) == expected and not running(device),
                    "回退前手机状态有变化。")
            deploy(device, fallback[0], old)
        except OriginalKept:
            raise Failure(msg + " 已核对手机，旧版仍在。") from None
        except Exception:
            raise Failure(msg + " 未能确认回退。请保持手机连接并检查实际版本，切勿卸载。") from None
        record_install(fallback[0], old, old_expiry)
        raise Failure(msg + " 已恢复并启动原版本。") from None
    before = fallback[1] if fallback else renewal.previous
    if last and last[0] == old:
        before = last[1]
    record_install(app, expected, expiry)
    say(f"已从手机核对 {expected[0]}（构建 {expected[1]}）正在运行。" +
        signature_result(expiry, before, renewal.declined))


class OriginalKept(Exception):
    pass


def main(args):
    if args in (["--status"], ["--status", "--json"]):
        return status("--json" in args)
    keep = "--keep-failed" in args
    if keep:
        args = args.copy()
        args.remove("--keep-failed")
    hours = None
    if args[:1] == ["--when-near"] and len(args) <= 2:
        try:
            hours = float(args[1]) if len(args) == 2 else 1.0
        except ValueError:
            hours = 0
        require(hours > 0 and math.isfinite(hours * 3600), "请填写大于零的等待小时数。")
    else:
        require(args in (["--generic"], ["--install"], ["--rollback"]),
                "请指定 --status [--json]、--generic、--install、--when-near [小时] 或 --rollback。")
    require(args == ["--generic"] or ("HERDR_TEST_ROOT" not in os.environ and not os.getenv("CODEX_CI")),
            "测试环境禁止操作真机，请退出测试环境后双击安装入口。")
    os.umask(0o077)
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "install.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("另一项签名或安装正在进行。") from None
        restore_profiles()
        target = previous_target()
        if args == ["--generic"]:
            _, expiry = build(target, generic=True, keep_failed=keep)
            say("签名、原设备范围、团队与 {}（{}）已核对。有效至 ".format(*VERSION) + local(expiry) + "。未安装到手机。")
        else:
            install(target, restore=args == ["--rollback"], hours=hours, keep_failed=keep)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Failure as exc:
        sys.exit(str(exc))
    except subprocess.TimeoutExpired:
        sys.exit("操作超时。请检查 Xcode、数据线和手机解锁状态。")
    except (Exception, KeyboardInterrupt):
        sys.exit("无法确认原工程、配对记录或签名信息，请检查本机原安装目录和 Xcode。请勿卸载旧版。")
