"""Common deterministic package checks. Does not expand links or private folders."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess

from probe import PYTHON, require, scratch, temporary

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
APP = "Herdr Link.app"
PANEL = "HerdrPanel.app"
VERSION = "3.0"  # Host status and rollback format, independent of the product release.
BUNDLE = "local.ghostty.herdr-link"
DESK_VERSION = "Herdr 首页 3.0"
DESK_FILES = ("VERSION", ".zshenv", "desk.py", "bridge_client.py", "asks.py", "frame.py", "sky.py",
              "live-boot/.zshenv", "live_window.py", "live.py", "live_app.py", "live_page.py",
              "desktop_bridge.py", "conversations.py",
              "phone_page.py", "phone_link.py", "qr.py", "shown_file.py",
              "gate.py", "keys.py", "hands.py", "glyphs.py",
              "layout.py", "runtime.py", "paint.py", "accounts.py", "mobile.py", "remote.py",
              "look.py", "settings_page.py", "talk_page.py", "prose.py", "wallpaper/Ghostty.icns", "wallpaper/herdr-pasture.png",
              "wallpaper/herdr-pasture-dusk.png", "wallpaper/herdr-pasture-dawn.png",
              "bridge/worker.py", "bridge/codex_host.py", "assets/scene.json",
              *("bridge/claude-link/" + name for name in (".claude-plugin/plugin.json", "hooks/hooks.json",
                                                          "hooks/register.js", "relay.py")))
EXCLUDE = ("__pycache__", "*.pyc", ".DS_Store", "bin", "_build", "build", "SwiftCache",
           ".git", "DerivedData", "xcuserdata", ".pytest_cache")
RUNTIME = EXCLUDE + ("tests", "test", "test_*.py", "*_test.py", "run_test*.py", "*.sock", "lock",
                     "*.lock", ".tmp-*", "access.json", "*.key", "*.pem", "*.mobileprovision")


def stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def copy(src, dest, exclusions=EXCLUDE):
    shutil.copytree(src, dest, symlinks=True, ignore=shutil.ignore_patterns(*exclusions))


def digest(path):
    h = hashlib.sha256()
    for f in sorted(path.rglob("*")) if path.is_dir() else [path]:
        mode = f.lstat().st_mode
        require(stat.S_ISREG(mode) or stat.S_ISDIR(mode), "发现链接或特殊文件，已停止。")
        if stat.S_ISREG(mode):
            h.update(str(f.relative_to(path)).encode() + b"\0")
            with f.open("rb") as src:
                h.update(hashlib.file_digest(src, "sha256").digest())
    return h.hexdigest()


def release_version(root):
    project = (root / "ios/project.yml").read_text()
    versions = re.findall(r"""^    MARKETING_VERSION: *['"]?([0-9]+\.[0-9]+\.[0-9]+)['"]? *$""", project, re.M)
    builds = re.findall(r"""^    CURRENT_PROJECT_VERSION: *['"]?([1-9][0-9]*)['"]? *$""", project, re.M)
    require(len(versions) == len(builds) == 1, "请核对 ios/project.yml 的版本和构建号。")
    return versions[0], builds[0]


def build_stamp(work, *, tested):
    version, number = release_version(work)
    # Hash the snapshot before tests and compilers write to it, including uncommitted edits.
    source = hashlib.sha256("".join(digest(work / name) for name in ("mac", "assets", "release")).encode())
    return dict(version=version, number=int(number), source=source.hexdigest()[:12], tested=tested)


def version(app):
    data = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(data["CFBundleIdentifier"] == BUNDLE and data["CFBundleExecutable"] == "HerdrLink",
            "应用标识不符，已停止。")
    return data.get("HerdrHostVersion", data["CFBundleShortVersionString"])


def verify(app):
    result = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app],
                            capture_output=True, timeout=30)
    require(result.returncode == 0, "Mac 应用签名校验未通过。")


def manifest(folder):
    entries = (APP, "desk", "config.toml") + ((PANEL,) if (folder / PANEL).exists() else ())
    result = {entry: digest(folder / entry) for entry in entries}
    path = folder / APP / "Contents/Resources/build.json"
    if path.is_file():
        result["build"] = json.loads(path.read_bytes())
    return result


def verify_panel(app, fake=False):
    info = app / "Contents/Info.plist"
    binary = app / "Contents/MacOS/HerdrPanel"
    require(info.is_file() and binary.is_file() and os.access(binary, os.X_OK),
            "控制面板不完整，请重新构建。")
    data = plistlib.loads(info.read_bytes())
    require(data.get("CFBundleIdentifier") == "local.ghostty.herdr-panel" and
            data.get("CFBundleExecutable") == "HerdrPanel", "控制面板标识不符。")
    if not fake:
        verify(app)


def validate_runtime(folder):
    for item in folder.rglob("*"):
        require(not item.is_symlink() and item.name not in ("tests", "test", "__pycache__", "lock")
                and not item.name.endswith((".lock", ".pyc")), "运行目录含链接、测试、锁文件或缓存。")


def validate_desk(desk):
    validate_runtime(desk)
    require(all((desk / name).is_file() for name in DESK_FILES), "新版首页文件不完整，请重新构建。")
    require((desk / "VERSION").read_text().strip() == DESK_VERSION, "首页版本不符，请重新构建。")


def package_desk(source, output, bridge):
    """Stage the same home for a desk-only check and for the actual Mac release."""
    desk = output / "desk"
    copy(source / "mac/desktop/desk", desk, RUNTIME + ("bridge", "assets", "wallpaper", "AccountBridge"))
    copy(bridge, desk / "bridge", RUNTIME)
    copy(source / "assets", desk / "assets", RUNTIME)
    copy(source / "mac/desktop/wallpaper", desk / "wallpaper", RUNTIME + ("*.py",))
    shutil.copy2(source / "mac/desktop/config.toml", output)
    validate_desk(desk)
    require(digest(desk / "assets/scene.json") == digest(source / "assets/scene.json"), "首页图像副本不一致。")
    # Never run code from the payload during --check. Drawing belongs to the build.
    with temporary(scratch()) as home:
        subprocess.run([PYTHON, "-I", "-B", HERE / "desk_probe.py", desk.resolve()],
                       cwd=home, timeout=20, check=True,
                       env=dict(HOME=str(home), TMPDIR=str(home), LANG="en_US.UTF-8",
                                HERDR_SOCKET_PATH=str(home / "unused.sock"), PATH="/opt/homebrew/bin:/usr/bin:/bin"))
    validate_desk(desk)


def validate(folder, fake=False, *, preview=False):
    receipt = json.loads((folder / "ready.json").read_text())
    require(receipt == manifest(folder),
            "构建不完整或内容已变化，请重新构建。")
    app = folder / APP
    require(version(app) == VERSION, "Mac 版本不符。")
    if not fake:
        verify(app)
    resources = app / "Contents/Resources"
    for item in (resources / "Bridge/worker.py", resources / "Phone/phone_api.py",
                 folder / "desk/desk.py", folder / "desk/assets/scene.json"):
        require(item.is_file(), "构建缺少首页、图像或桥接文件。")
    require(digest(folder / "desk/bridge") == digest(resources / "Bridge"), "桥接副本不一致。")
    validate_runtime(resources / "Bridge")
    validate_runtime(resources / "Phone")
    desk = folder / "desk"
    # Only a read-only preview may open an older, intact build made before
    # the 3.0 dashboard landed. Never let --apply install it as a 3.0 release.
    if preview and (desk / "VERSION").read_text().strip() == "Herdr Dusk 2.4.1 · Afterglow":
        return False
    build = receipt.get("build")
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(isinstance(build, dict) and set(build) == {"version", "number", "source", "tested"}
            and isinstance(build["version"], str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", build["version"])
            and type(build["number"]) is int and build["number"] > 0 and type(build["tested"]) is bool
            and isinstance(build["source"], str) and re.fullmatch(r"[0-9a-f]{12}", build["source"])
            and (build["version"], str(build["number"])) ==
            (info["CFBundleShortVersionString"], info.get("CFBundleVersion")), "构建版本记录不符，请重新构建。")
    verify_panel(folder / PANEL, fake)
    validate_desk(desk)
    helper = desk / "AccountBridge"
    require(helper.is_file() and os.access(helper, os.X_OK) and
            (desk / "LICENSE-SwitcherCore.txt").is_file(), "账号切换程序或许可不完整，请重新构建。")
    if not fake:
        verify(helper)
    return True
