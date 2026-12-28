#!/opt/homebrew/bin/python3 -IB
"""Stage a signed Herdr Link build locally. Opening the listener is separate."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

OUT = Path(__file__).resolve().parent / "out/iphone"
INSTALL = Path.home() / ".config/herdr/iphone-net/install"
APP = "HerdrLink.app"
IPA = "HerdrLink.ipa"
META = "install.json"


def newest():
    # sign-iphone.py writes the receipt after copying and verifying the app.
    for receipt in sorted(OUT.glob("*/signed.json"), reverse=True):
        app = receipt.parent / APP
        if app.is_dir():
            return app
    raise FileNotFoundError


def package(source, work):
    # Verify the same private snapshot that goes in the ZIP. Never follow
    # symlinks from the bundle into files elsewhere on the Mac.
    if source.is_symlink() or not (source / "Info.plist").is_file() or source.resolve() in work.resolve().parents:
        raise ValueError
    app = work / "Payload" / APP
    shutil.copytree(source, app, symlinks=True)
    files = sorted(app.rglob("*"))
    if any(f.is_symlink() or not (f.is_file() or f.is_dir()) for f in files):
        raise ValueError
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app],
                   check=True, capture_output=True, timeout=60)
    info = plistlib.loads((app / "Info.plist").read_bytes())
    version, build = info["CFBundleShortVersionString"], info["CFBundleVersion"]
    bundle = info["CFBundleIdentifier"]
    if (bundle != "local.herdr.handheld" or info["DTPlatformName"] != "iphoneos" or
            not all(isinstance(s, str) and s.strip() for s in (version, build))):
        raise ValueError
    with zipfile.ZipFile(work / IPA, "x", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.relative_to(work))
    with (work / IPA).open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    meta = dict(version=version, build=build, bundleId=bundle, size=(work / IPA).stat().st_size,
                sha256=digest, stagedAt=datetime.now(timezone.utc).isoformat())
    (work / META).write_text(json.dumps(meta) + "\n", encoding="utf-8")
    for name in (IPA, META):
        (work / name).chmod(0o600)


def stage(folder, app=None, clear=False):
    if clear and not folder.exists():
        return
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = folder.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise PermissionError
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if clear:
            paths = [folder / name for name in (META, IPA) if (folder / name).is_file()]
            if paths:
                saved = Path(tempfile.mkdtemp(dir=folder.parent, prefix=".install-saved-"))
                for path in paths:
                    path.rename(saved / path.name)
            return
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            work = Path(tmp)
            package(app or newest(), work)
            # Publish metadata last. The host rejects any mismatched pair.
            for name in (IPA, META):
                (work / name).replace(folder / name)
    finally:
        os.close(fd)


def main(args):
    parser = argparse.ArgumentParser(description=__doc__, exit_on_error=False)
    parser.add_argument("--dir", type=Path, default=INSTALL, help="private staging directory")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--app", type=Path, help="use this signed app instead of the latest build")
    group.add_argument("--clear", action="store_true", help="move the staged build aside")
    try:
        opts = parser.parse_args(args)
        stage(opts.dir, opts.app, opts.clear)
    except argparse.ArgumentError:
        sys.exit("请使用 --app PATH 或 --clear，可指定 --dir PATH。")
    except subprocess.SubprocessError:
        sys.exit("应用签名校验未通过。")
    except (Exception, KeyboardInterrupt):
        sys.exit("无法更新安装包。请检查构建和私有目录权限。")
    print("已移走安装包。" if opts.clear else "安装包已就绪。")


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1:])
