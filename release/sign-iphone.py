#!/opt/homebrew/bin/python3 -IB
"""Generic builds only use local signing inputs. Device operations are a separate explicit entry point."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package import HERE, ROOT, copy, digest, stamp
from probe import Failure, require, scratch

PREVIOUS = Path.home() / "Documents/Codex/2026-12-26/he/work/ios-install"
OUT = HERE / "out/iphone"
BUNDLE = "local.herdr.handheld"
VERSION = ("3.3.0", "13")           # a new build number for every delivery, iOS skips an equal one
OLD = ("1.2.0", "3")
APP = "HerdrLink.app"
PRODUCT = "Build/Products/Release-iphoneos/" + APP
REACHED = ("wired", "localNetwork")       # a cable, or the same Wi-Fi as this Mac
LOGIN = "Xcode 未确认原个人账户。请打开 Xcode → Settings → Apple Accounts，登录原账户后重试。"
CONNECT = "请用数据线连接原 iPhone，或让它和这台 Mac 连同一个 Wi-Fi。解锁并保持亮屏。"
UNLOCK = "请解锁 iPhone 并保持亮屏，再重新双击安装。"
MODE = "请在 iPhone 的「设置 → 隐私与安全性 → 开发者模式」中开启开发者模式，按提示重新启动。"


def say(text):
    print(text, flush=True)


def command(args, error, timeout=30, **kwargs):
    result = subprocess.run(args, timeout=timeout, capture_output=True, **kwargs)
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


def previous_target():
    pin = (PREVIOUS / "target.sha256").read_text().strip()
    project = (PREVIOUS / "Personal/HerdrLink.xcodeproj/project.pbxproj").read_bytes()
    require(re.fullmatch(r"[a-f0-9]{64}", pin) and
            sha(project) == (PREVIOUS / "personal-project.sha256").read_text().strip(),
            "上次安装的配对记录或个人工程已变动，停止安装。")
    teams = set(re.findall(rb'\bDEVELOPMENT_TEAM = "?([A-Z0-9]{10})"?;', project))
    require(len(teams) == 1 and BUNDLE.encode() in project, "无法确定上次安装的团队或应用标识。")
    team = next(iter(teams))
    prefix = ["/usr/bin/defaults", "read", "com.apple.dt.Xcode"]
    prefs = command([*prefix, "IDEProvisioningTeamByIdentifier"], LOGIN)
    accounts = command([*prefix, "DVTDeveloperAccountManagerAppleIDLists"], LOGIN)
    require(re.search(rb"[0-9A-Fa-f-]{32,36}|[^\s]+@[^\s]+", accounts) and
            set(re.findall(rb'\bteamID\s*=\s*"?([A-Z0-9]{10})"?\s*;', prefs)) == teams and
            b"isFreeProvisioningTeam = 1;" in prefs and b'teamType = "Personal Team";' in prefs, LOGIN)
    return Target(team.decode(), pin)


def profile(path, target):
    data = plistlib.loads(command(["/usr/bin/security", "cms", "-D", "-i", path], "无法读取开发描述文件。"))
    require(data["TeamIdentifier"] == [target.team] and
            data["Entitlements"]["application-identifier"] == target.team + "." + BUNDLE and
            data.get("LocalProvision") is True and
            any(target.matches(v) for v in data["ProvisionedDevices"]),
            "描述文件与原个人团队、应用标识或手机不匹配。")
    return data["ExpirationDate"].replace(tzinfo=timezone.utc)


def has_local_profile(target):
    for base in ("Library/Developer/Xcode/UserData/Provisioning Profiles", "Library/MobileDevice/Provisioning Profiles"):
        for p in (Path.home() / base).glob("*.mobileprovision"):
            try:
                if profile(p, target) > now() + timedelta(minutes=5):
                    return True
            except (Failure, KeyError, OSError, ValueError):
                continue
    return False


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
    require(expiry > now() + timedelta(minutes=5), "签名即将到期或已到期，请重新签名。")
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
    parts = ("ios/project.yml", "ios/Source", "ios/Resources", "ios/NodeBridge", NODE, "assets")
    return sha("".join(digest(base / part) for part in parts).encode())


def cached(target, source=None, installed=False, version=VERSION):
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
        except (Failure, ValueError, KeyError, OSError):
            continue
    return None


def build(target, *, generic):
    node(ROOT)
    source = source_hash(ROOT)
    if generic:
        require(has_local_profile(target), "没有与原手机匹配的有效本地描述文件。此次不会向 Apple 请求新签名。")
    else:
        existing = cached(target, source)
        if existing and existing[1] > now() + timedelta(hours=2):
            say("已核对源码，复用签名仍有效的构建。")
            return existing
    say("正在构建 {}（{}）并核对个人开发签名…".format(*VERSION))
    work = scratch()
    project = work / "ios"
    project.mkdir()
    for name in ("Source", "Resources", "Tests", "UITests", "NodeBridge", "_build/Node"):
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
    if not generic:
        args.append("-allowProvisioningUpdates")
    result = subprocess.run([*args, "build"], cwd=project, capture_output=True, timeout=420)
    if result.returncode:
        error = (result.stdout + result.stderr).lower()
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
    verify(built, target, VERSION)
    require((built / "HerdrLink").stat().st_size > 15_000_000, "签出的 App 里没有内置连接。")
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
                            capture_output=True, timeout=timeout + 15)
    if result.returncode:
        text = (result.stdout + result.stderr).lower()
        for word, msg in [(b"developer mode is disabled", MODE), (b"locked", UNLOCK), (b"unlock", UNLOCK),
                          (b"untrusted", "请在「设置 → 通用 → VPN 与设备管理」确认自己的开发者账户。"),
                          (b"not paired", CONNECT), (b"timed out", CONNECT)]:
            if word in text:
                raise Failure(msg)
        raise Failure("Xcode 无法完成手机操作。请检查数据线、解锁状态和开发者信任。")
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
    """After the app was closed iOS can keep or prepare a process of it that does nothing. One in use is
    connected, also behind other apps, and is never ended from here. The app saves drafts when it is left."""
    found = processes(device)
    if not found or attached():
        return
    time.sleep(wait)
    if attached() or processes(device) != found:
        return
    for pid in found:
        invoke(device, "process", "terminate", "--pid", str(pid))
    time.sleep(1)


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


def install(target, restore=False):
    device = phone(target)
    old = installed_version(device)
    require(may_replace(old), "当前版本与本次更新不匹配，停止覆盖。")
    close_leftover(device)
    require(not running(device), "请先保存草稿，完全退出手机上的 Herdr Link 后再双击。")
    if restore:
        require(old == VERSION, "手机上已是旧版。")
        app, expiry = original(target)
        expected = OLD
    else:
        app, expiry = build(target, generic=False)
        expected = VERSION
    fallback = original(target) if old == OLD else cached(target, installed=True, version=old)
    if restore and not fallback:
        # An interrupted update may have reached the phone but missed its final receipt.
        fallback = cached(target)
    require(fallback or old == expected, "没有可验证的原版本备份，停止覆盖。")
    require(phone(target) == device and installed_version(device) == old and not running(device),
            "安装前手机状态有变化，请解锁、退出应用后重试。")
    verify(app, target, expected)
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
            verify(fallback[0], target, old)
            deploy(device, fallback[0], old)
        except OriginalKept:
            raise Failure(msg + " 已核对手机，旧版仍在。") from None
        except Exception:
            raise Failure(msg + " 未能确认回退。请保持手机连接并检查实际版本，切勿卸载。") from None
        raise Failure(msg + " 已恢复并启动原版本。") from None
    if expected == VERSION:
        (app.parent / "installed").write_text("verified\n")
    say(f"已从手机核对 {expected[0]}（构建 {expected[1]}）正在运行。签名有效至 {local(expiry)}。")


class OriginalKept(Exception):
    pass


def main(args):
    require(args in (["--generic"], ["--install"], ["--rollback"]), "请指定 --generic，或双击安装入口。")
    require(args == ["--generic"] or ("HERDR_TEST_ROOT" not in os.environ and not os.getenv("CODEX_CI")),
            "测试环境禁止操作真机，请退出测试环境后双击安装入口。")
    os.umask(0o077)
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "install.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("另一项签名或安装正在进行。") from None
        target = previous_target()
        if args == ["--generic"]:
            _, expiry = build(target, generic=True)
            say("签名、原设备范围、团队与 {}（{}）已核对。有效至 ".format(*VERSION) + local(expiry) + "。未安装到手机。")
        else:
            install(target, restore=args == ["--rollback"])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Failure as exc:
        sys.exit(str(exc))
    except subprocess.TimeoutExpired:
        sys.exit("操作超时。请检查 Xcode、数据线和手机解锁状态。")
    except (Exception, KeyboardInterrupt):
        sys.exit("无法确认原工程、配对记录或签名信息，请检查本机原安装目录和 Xcode。请勿卸载旧版。")
