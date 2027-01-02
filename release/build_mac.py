"""Build a tested snapshot without using mac/phone/bin or touching an installed app."""
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package import APP, EXCLUDE, HERE, PANEL, ROOT, RUNTIME, VERSION, build_stamp, copy, manifest, package_desk, stamp, validate
from probe import Failure, LAB_SOCKET, PYTHON, require, scratch, temporary


def run(*args, cwd=HERE, limit=180):
    subprocess.run(args, cwd=cwd, check=True, timeout=limit)


def parts(file, count):
    """One long suite as several short ones that can run at once. Together they name every test."""
    names = [f"{group.name}.{test.name}" for group in ast.parse(file.read_text()).body if isinstance(group, ast.ClassDef)
             for test in group.body if isinstance(test, (ast.FunctionDef, ast.AsyncFunctionDef)) and test.name.startswith("test")]
    require(len(names) >= count and len(set(names)) == len(names), "测试无法分组。")
    return [[PYTHON, "-I", "-B", file, *names[i::count]] for i in range(count)]


def own_home():
    """The build works in an empty home. Keychains are in the real one."""
    return dict(os.environ, HOME=pwd.getpwuid(os.getuid()).pw_dir)


LOCAL = "Herdr Link Local Signing"


def identities(name, *valid):
    found = subprocess.run(["/usr/bin/security", "find-identity", *valid, "-p", "codesigning"],
                           capture_output=True, text=True, timeout=20, env=own_home())
    return set(re.findall(rf'^ *\d+\) ([0-9A-F]{{40}}) "{name}', found.stdout, re.M))


def signer():
    """With a certificate macOS knows the app again after an update, and what the person has allowed stays
    allowed: folders, the local network. A temporary signature is another app each time."""
    # The one made here comes first: an Apple certificate that arrives later must not make it another app.
    # Nobody vouches for it, so it is never among the valid ones. Signing does not need that.
    for names in (identities(LOCAL + '"'), identities("Apple Development: ", "-v")):
        if len(names) == 1:
            return names.pop()
    return "-"


def make_certificate():
    """A certificate of this Mac alone, for a Mac without Xcode or an Apple account. The key goes into the
    person's keychain and cannot be taken out again. The files on the way there are gone afterwards."""
    with tempfile.TemporaryDirectory(prefix="herdr-link-") as folder:
        work = Path(folder)
        (work / "request").write_text(
            "[req]\ndistinguished_name=name\nx509_extensions=use\nprompt=no\n"
            f"[name]\nCN={LOCAL}\n"
            "[use]\nbasicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=critical,codeSigning\n")
        env = dict(own_home(), HERDR_LINK_ONCE=secrets.token_hex(16))
        for args in (["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "7300",
                      "-config", "request", "-keyout", "key", "-out", "certificate"],
                     ["/usr/bin/openssl", "pkcs12", "-export", "-inkey", "key", "-in", "certificate",
                      "-name", LOCAL, "-out", "both", "-passout", "env:HERDR_LINK_ONCE"],
                     ["/usr/bin/security", "import", "both", "-f", "pkcs12", "-x", "-P", env["HERDR_LINK_ONCE"],
                      "-T", "/usr/bin/codesign"]):
            done = subprocess.run(args, cwd=work, env=env, capture_output=True, timeout=120)
            require(done.returncode == 0, "证书没有建成，钥匙串没有接受它。请解锁登录钥匙串后重试。"
                    if args[1] == "import" else "证书没有建成。")


def try_certificate(name):
    """The keychain asks the first time. Here somebody is waiting for the question, in a build nobody is."""
    with tempfile.TemporaryDirectory(prefix="herdr-link-") as folder:
        file = Path(folder) / "trial"
        file.write_text("trial")
        try:
            signed = not subprocess.run(["/usr/bin/codesign", "-s", name, "--timestamp=none", file],
                                        env=own_home(), capture_output=True, timeout=300).returncode
        except subprocess.TimeoutExpired:
            signed = False
    require(signed, "钥匙串没有允许签名。请再运行一次，输入登录密码，点「始终允许」。")


def certificate():
    name = signer()
    if name == "-":
        require(not identities(LOCAL + '"'), "钥匙串里有多张同名证书，请在「钥匙串访问」里只留一张。")
        make_certificate()
        name = signer()
        require(name != "-", "证书没有建成。")
    print("正在试签。如果弹出钥匙串窗口，请输入这台 Mac 的登录密码，点「始终允许」。", flush=True)
    try_certificate(name)
    print("这台 Mac 有固定的签名证书了。重新构建并安装一次，再重新打开文件夹权限，以后更新就不用再开。", flush=True)


def desktop_suites(mac):
    tests = mac / "desktop/tests"
    require(all((tests / name).is_file() for name in ("run_home.py", "run_bridge_client.py", "run_phone_link.py")),
            "缺少首页测试。")
    for file in sorted(tests.glob("run*.py")):
        if file.name in ("run_home.py", "run_settings.py"):
            # unittest adds the test directory to sys.path, needed for the local fakes under -I.
            yield [PYTHON, "-I", "-B", "-m", "unittest", "discover", "-s", tests, "-p", file.name]
        else:
            yield [PYTHON, "-I", "-B", file]
    if any(tests.glob("test*.py")):
        yield [PYTHON, "-I", "-B", "-m", "unittest", "discover", "-s", tests]


def build():
    args = sys.argv[1:]
    keep = "--keep-failed" in args
    if keep:
        args.remove("--keep-failed")
    if args == ["--certificate"]:
        return certificate()
    desk_only = args == ["--desk-only"]
    # For another Mac: what was tested and pushed here only has to be built there.
    quick = args == ["--quick"]
    require((not args or desk_only or quick) and sys.version_info >= (3, 14), "请使用项目的构建脚本及 Python 3.14。")
    with temporary(scratch(socket_suffix="sim1234567890/.config/herdr/herdr.sock"), keep) as work:
        build_in(work, desk_only, quick)


def build_in(work, desk_only, quick):
    (work / ".lab/tmp").mkdir(parents=True)  # Worker tests use their own disposable socket directories here.
    for name in list(os.environ):
        if name.startswith(("HERDR_", "HD_", "XDG_", "GOWORK_")):
            del os.environ[name]
    os.environ.update(HOME=str(work), TMPDIR=str(work), HERDR_SOCKET_PATH=str(work / "unused.sock"))
    mac = work / "mac"
    copy(ROOT / "mac", mac)
    copy(ROOT / "assets", work / "assets")
    # The tests of the home merge its keys as the installer does.
    copy(HERE, work / "release", (*EXCLUDE, "out"))
    if desk_only:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(run, *cmd, cwd=mac) for cmd in desktop_suites(mac)]
            for result in results:
                result.result()
        output = work / "stage"
        package_desk(work, output, mac / "bridge")
        print("首页独立检查通过，未生成最终应用。")
        return

    source = mac / "phone/source"
    swift = mac / "phone/swift"
    (work / "ios/Tests").mkdir(parents=True)
    shutil.copy2(ROOT / "ios/project.yml", work / "ios")
    # The bridge checks what it says against the examples that the phone reads.
    shutil.copy2(ROOT / "ios/Tests/HostMessages.jsonl", work / "ios/Tests")
    build = build_stamp(work, tested=not quick)
    info = plistlib.loads((swift / "Info.plist").read_bytes())
    require(info["CFBundleShortVersionString"] == VERSION and info["CFBundleVersion"] == "12"
            and re.search(r'^const appVersion = "3\.0"$', (source / "main.go").read_text(), re.M)
            and re.search(r'^const appBuild = "12"$', (source / "control.go").read_text(), re.M),
            "Mac 版本需为 3.0（12），并同步 Go 主机版本。")
    flags = ("-tags", "ts_omit_peerapiserver", "-mod=readonly", "-trimpath")
    go = ROOT / ".toolchain/go/bin/go"
    run(go, "mod", "verify", cwd=source)
    jobs = [([go, "test", "-count=1", *flags, "./..."], source),
            ([PYTHON, "-I", "-B", swift / "test_server.py"], swift),
            (["/bin/zsh", mac / "desktop/switcher/test.zsh"], mac),
            ([PYTHON, "-I", "-B", mac / "qa/legacy.py"], mac)]
    # The installer alone exercises dozens of full swaps. Keep each job within the normal limit.
    for file in sorted((HERE / "tests").glob("test*.py")):
        if file.name == "test_install.py":
            jobs.extend((cmd, HERE) for cmd in parts(file, 6))
        else:
            jobs.append(([PYTHON, "-I", "-B", "-m", "unittest", "discover", "-s", file.parent, "-p", file.name], HERE))
    jobs.extend((cmd, mac) for cmd in desktop_suites(mac))
    for folder in (mac / "bridge/tests", mac / "desktop/desk/tests"):
        for file in sorted(folder.glob("run*.py")):
            jobs.extend((cmd, mac) for cmd in (parts(file, 6) if file.name == "run_engine.py" else [[PYTHON, "-I", "-B", file]]))
        if any(folder.glob("test*.py")):
            jobs.append(([PYTHON, "-I", "-B", "-m", "unittest", "discover", "-s", folder], mac))
    require(all((mac / "bridge/tests" / name).is_file() for name in
                ("run_crew.py", "run_feed.py", "run_prompts.py", "run_worker.py")), "缺少桥接测试。")
    if not quick:
        print("运行 Mac 自动化测试与隔离安装测试…", flush=True)
        # These measure milliseconds and start many processes of their own. Next to
        # each other or to a compiler they would only measure the load.
        timed = [job for job in jobs if str(job[0][-1]).endswith(("run_worker.py", "run_feed.py", "run_crew.py"))]
        require(len(timed) == 3, "缺少桥接的计时测试。")
        for cmd, base in timed:
            run(*cmd, cwd=base)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = [pool.submit(run, *cmd, cwd=base) for cmd, base in jobs if (cmd, base) not in timed]
            for result in results:
                result.result()

    output = HERE / "out" / stamp()
    print("跳过测试，正在构建…" if quick else "测试通过，正在构建…", flush=True)
    app = output / APP
    binaries = app / "Contents/MacOS"
    resources = app / "Contents/Resources"
    binaries.mkdir(parents=True)
    resources.mkdir()
    with ThreadPoolExecutor(max_workers=2) as pool:
        peer = pool.submit(run, go, "build", *flags, "-ldflags=-s -w", "-o",
                           binaries / "HerdrPeer", ".", cwd=source)
        run("/usr/bin/swiftc", "-module-cache-path", work / "SwiftCache", "-O",
            swift / "main.swift", "-o", binaries / "HerdrLink")
        peer.result()
    info.update(HerdrHostVersion=VERSION, CFBundleShortVersionString=build["version"], CFBundleVersion=str(build["number"]))
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    (resources / "build.json").write_text(json.dumps(build))
    shutil.copy2(mac / "phone/icon/HerdrLink.icns", resources)
    copy(mac / "desk", resources / "Phone", RUNTIME)
    copy(mac / "bridge", resources / "Bridge", RUNTIME)
    package_desk(work, output, resources / "Bridge")
    switcher = mac / "desktop/switcher"
    if not (switcher / "build/libSwitcherCore.a").is_file():
        run("/bin/zsh", switcher / "build-core.zsh")
    run("/bin/zsh", switcher / "build-helper.zsh")
    shutil.copy2(switcher / "build/AccountBridge", output / "desk")
    shutil.copy2(switcher / "src/LICENSE", output / "desk/LICENSE-SwitcherCore.txt")
    panel = mac / "desktop/panel"
    run("/bin/zsh", panel / "build.zsh")
    copy(panel / "build" / PANEL, output / PANEL)
    name = signer()
    for entry in (binaries / "HerdrPeer", app):
        subprocess.run(["/usr/bin/codesign", "-s", name, "--force", "--timestamp=none", entry], check=True, timeout=300, env=own_home())
    if name == "-":
        print("没有固定的签名证书，用临时签名。每次更新后，macOS 会再问一次能不能读取桌面、文稿和下载文件夹。", flush=True)
        print("运行 release/build-mac.zsh --certificate 建一张这台 Mac 自己的证书，再构建一次，就不会再问。", flush=True)
    run("/usr/bin/codesign", "--verify", "--strict", "--deep", "--verbose=1", app)
    if LAB_SOCKET.is_socket():
        run(PYTHON, "-I", "-B", HERE / "probe.py", resources / "Bridge/worker.py")
    else:
        print("这台 Mac 没有项目隔离的 Herdr，跳过这项检查。安装时还会检查桥接，不通过就自动恢复原来的版本。", flush=True)
    (output / "ready.json").write_text(json.dumps(manifest(output)))
    validate(output)
    print(f"Mac {build['version']}（{build['number']}）构建完成，未安装。", "release/out/" + output.name + "/")


if __name__ == "__main__":
    try:
        build()
    except Failure as exc:
        sys.exit(str(exc))
    except (subprocess.SubprocessError, OSError):
        sys.exit("构建或测试失败，未安装。")
