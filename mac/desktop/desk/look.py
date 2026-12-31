"""What can be chosen for the look and for new sessions, without any interface.

Writes two files of its own, each whole or not at all: herdr-look.conf beside Ghostty's config, which holds only
the lines of CONF, and settings.json (docs/design/settings.md, "The file"). The user's config gets one line, once.

look.py list | get [key] | set <key> <value> | undo         answers in JSON, for other programs
look.py picture <wallpaper> [<stamp>]                        the picture itself, small enough for a phone
"""
import base64
import filecmp
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

HOME = Path.home()
_here = Path(__file__).resolve()
_bridge = _here.parent/"bridge"
if not _bridge.is_dir() and _here.parents[1].name == "desktop":
    _bridge = _here.parents[2]/"bridge"
sys.path.insert(0, str(_bridge))
import engine

# Installed next to the home. In the source tree they lie where they are drawn.
DRAWN = next((p for p in (_here.parent/"wallpaper", _here.parents[1]/"wallpaper") if p.is_dir()), _here.parent/"wallpaper")
OSASCRIPT, SIPS = "/usr/bin/osascript", "/usr/bin/sips"
PICTURE = 1200, 700_000                 # for the phone: rows, and bytes at most
RELOAD = ('if application id "com.mitchellh.ghostty" is running then '
          'tell application id "com.mitchellh.ghostty" to perform action "reload_config" on terminal 1')

PAPERS = dict(night=("牧场 夜", "herdr-pasture.png"), dusk=("牧场 黄昏", "herdr-pasture-dusk.png"),
              dawn=("牧场 清晨", "herdr-pasture-dawn.png"))
# More than this, and the quiet words fall below 4.5:1 where the pictures are brightest.
STRENGTHS = dict(light=("淡", .22), medium=("中", .34), strong=("浓", .39))
ICONS = dict(pasture="牧场", official="官方", blueprint="蓝图", chalkboard="黑板", microchip="芯片", glass="玻璃",
             holographic="全息", paper="纸", retro="复古", xray="X 光")
CONF = dict(wallpaper=("background-image", "background-image-position", "background-image-fit", "background-image-repeat"),
            strength=("background-image-opacity",), icon=("macos-icon", "macos-custom-icon"))

NAMES = dict(claude="Claude Code", codex="Codex", agy="Antigravity")
MODELS = dict(claude=engine.claude_models(), codex=None, agy=[])
ACCESS = dict(full=("完全放行", "不再询问权限，也信任这个文件夹"), ask=("按需询问", "按 Mac 上的设置，需要时来问你"))
FOLLOW = "跟随助手"
LABELS = dict(wallpaper="壁纸", strength="浓淡", sky="首页天空", icon="Ghostty 图标", fugato="Fugato Live", model="模型", effort="思考深度", access="权限")
PARTS = ("model", "effort", "access")
STEPS = 30              # how many changes can be taken back
ANSWER = "agy-models.json"


def ghostty():
    return Path(os.environ.get("HERDR_GHOSTTY") or HOME/".config/ghostty")


def state():
    """Beside the state of the desk's bridge, which outlives an update of the home."""
    return Path(os.environ.get("HERDR_DESK_STATE") or HOME/".config/herdr/desk-state").expanduser()


# ---------- files ----------

def content(path):
    """Down to the last sign, so that what is not ours can be written back. Unreadable is not the same as empty."""
    try:
        return path.read_text(encoding="utf-8", errors="surrogateescape", newline="")
    except FileNotFoundError:
        return ""


def write(path, text):
    """Whole or not at all, with the rights that the file has had. A new one is only for this user."""
    path = path.resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".look-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            shutil.copymode(path, name)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


def load(name="settings.json"):
    """A file that is missing, damaged or of another shape holds nothing."""
    try:
        kept = json.loads((state()/name).read_bytes())
        return kept if isinstance(kept, dict) else {}
    except (OSError, ValueError):
        return {}


def lines(path):
    """The lines of CONF in one file of Ghostty. The last one counts."""
    found = re.findall(r"^[ \t]*([a-z-]+)[ \t]*=[ \t]*(.*?)[ \t\r]*$", content(path), re.M)
    return {k: re.sub(r'^"(.*)"$', r"\1", v) for k, v in found if any(k in keys for keys in CONF.values())}


def theirs():
    """The user's own config."""
    return next((p for p in (ghostty()/"config", ghostty()/"config.ghostty") if p.exists()), ghostty()/"config")


def include():
    """The one line in the user's config. What it names is read after all the rest, so it wins wherever it stands."""
    path, text = theirs(), content(theirs())
    if re.search(r'^\s*config-file\s*=\s*"?\??(.*/)?herdr-look\.conf"?\s*$', text, re.M):
        return
    if text:
        shutil.copy2(path, path.with_name(f"{path.name}.bak-before-look-{time.strftime('%Y%m%d-%H%M%S')}"))
    write(path, text+"\n"*(bool(text) and not text.endswith("\n"))+"config-file = ?herdr-look.conf\n")


def store(raw, history):
    """raw: lines of CONF and keys of settings.json with their new values. None: not set any more."""
    conf = {k: v for k, v in raw.items() if k not in keys()}
    if conf:
        path = ghostty()/"herdr-look.conf"
        rest = [line for line in content(path).splitlines() if line.partition("=")[0].strip() not in conf]
        write(path, "".join(line+"\n" for line in rest+[f"{k} = {v}" for k, v in conf.items() if v is not None]))
        include()
    kept = load() | {k: v for k, v in raw.items() if k not in conf} | dict(undo=history[-STEPS:] or None)
    write(state()/"settings.json", json.dumps({k: v for k, v in kept.items() if v is not None}, ensure_ascii=False, indent=1)+"\n")
    return bool(conf)


# ---------- what is in force ----------

def keys():
    return ["sky", "fugato", *(f"{kind}.{part}" for kind in NAMES for part in PARTS)]


def same(path, name):
    """Whether this is a drawing of ours, wherever it lies. The first ones were put into the user's folder."""
    try:
        return filecmp.cmp(path, DRAWN/name, shallow=False)
    except OSError:
        return False


def drawing(path):
    return next((key for key, (_, name) in PAPERS.items() if same(path, name)), "")


def seen(conf):
    """What these lines of Ghostty mean, as values of the page."""
    image = conf.get("background-image", "")
    path = ghostty()/Path(image).expanduser()
    paper = drawing(path) or (path.name if path.parent == ghostty()/"backgrounds" else str(path)) if image else "plain"
    try:
        much = float(conf.get("background-image-opacity") or (1 if image else .34))
    except ValueError:
        much = 1
    icon = conf.get("macos-icon") or "official"
    if icon == "custom" and same(Path(conf.get("macos-custom-icon") or ghostty()/"Ghostty.icns").expanduser(), "Ghostty.icns"):
        icon = "pasture"
    return dict(wallpaper=paper, strength=next((k for k, (_, v) in STRENGTHS.items() if abs(v-much) < .005), f"{much:g}"), icon=icon)


def read():
    """key -> the value in force. "" means that the assistant decides. Without Ghostty its keys are missing."""
    kept, before = load(), load("access.json").get("access")        # where the home of 3.0 kept it
    try:
        now = seen(lines(theirs()) | lines(ghostty()/"herdr-look.conf")) if ghostty().is_dir() else {}
    except OSError:
        now = {}
    for key in ("sky", "fugato"):
        now[key] = "off" if kept.get(key) == "off" else "on"
    for key in keys()[2:]:
        value = kept.get(key)
        if key.endswith("access"):
            now[key] = next((v for v in (value, before) if isinstance(v, str) and v in ACCESS), "full")
        else:
            now[key] = value if isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,79}", value) else ""
    return now


def opacity(now):
    value = now.get("strength", "medium")
    return STRENGTHS[value][1] if value in STRENGTHS else float(value)


def start(kind, now):
    """What a new session of this assistant is started with. What it decides itself is left out."""
    return {part: now[f"{kind}.{part}"] for part in PARTS if kind and now[f"{kind}.{part}"]}


# ---------- what there is to choose ----------

def ask_agy():
    """The models of Antigravity, in its own order. This takes seconds, so the answer counts for a day of this version."""
    tool = os.getenv("HERDR_LINK_AGY") or shutil.which("agy") or str(HOME/".local/bin/agy")
    try:
        # The file behind the name is another one after an update.
        there = Path(tool).resolve().stat()
        which = f"{there.st_ino}-{there.st_mtime_ns}-{there.st_size}"
    except OSError:
        return
    kept = load(ANSWER)
    if kept.get("which") == which and 0 <= time.time()-_number(kept.get("at")) < 86400 and (known := agy_models(kept.get("said"))):
        MODELS["agy"] = known
        return
    try:
        said = subprocess.run([tool, "models"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    if known := agy_models(said):
        MODELS["agy"] = known
        try:
            write(state()/ANSWER, json.dumps(dict(which=which, at=time.time(), said=said), ensure_ascii=False))
        except OSError:
            pass


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def agy_models(said):
    return [dict(model=r["model"], label=r["label"], efforts=r["efforts"])
            for r in engine.agy_models(said if isinstance(said, str) else "")]


def models(kind):
    if MODELS[kind] is None:
        from engines import catalog
        MODELS[kind] = catalog(kind)
    return MODELS[kind]


def learn():
    """Keep the last list on screen while asking again, off the input thread."""
    def ask():
        from engines import catalog
        MODELS["codex"] = catalog("codex")
        if not MODELS["agy"]:
            ask_agy()

    if MODELS["codex"] is None:
        MODELS["codex"] = []
    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    return asking


def efforts(kind, model):
    return engine.efforts(models(kind), model)


def pictures():
    """The user's own pictures, without copies of ours. Ghostty shows PNG and JPEG."""
    try:
        found = sorted((ghostty()/"backgrounds").iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return []
    return [p.name for p in found if p.suffix.lower() in (".png", ".jpg", ".jpeg") and p.name.isprintable()
            and not p.name.startswith(".") and p.is_file() and not drawing(p)]


def options(key, now):
    """(value, its name). What is in force is always among them, and what the user's own config says."""
    kind, _, part = key.rpartition(".")
    extra = {now[key]: now[key]}
    if key in CONF:
        extra = {v: v for v in (seen(lines(theirs()))[key], now[key])}
    if key == "wallpaper":
        known = {k: name for k, (name, file) in PAPERS.items() if (DRAWN/file).is_file()} | dict(plain="纯色")
        extra = {v: Path(v).stem for v in (*pictures(), *extra)}
    elif key == "strength":
        known, extra = {k: name for k, (name, _) in STRENGTHS.items()}, {v: f"{float(v):.0%}" for v in extra if v not in STRENGTHS}
    elif key == "icon":
        known, extra = dict(ICONS), {v: "自己的" for v in extra}
        if not (DRAWN/"Ghostty.icns").is_file():
            del known["pasture"]
    elif key == "sky":
        known = dict(on="显示", off="不显示")
    elif key == "fugato":
        known = dict(on="自动打开", off="手动打开")
    elif part == "access":
        known = {k: word for k, (word, _) in ACCESS.items()}
    else:
        known = {"": FOLLOW} | ({r["model"]: r["label"] for r in models(kind)} if part == "model" else
                                {level: level for level in efforts(kind, now[kind+".model"])})
    return list((known | {k: v for k, v in extra.items() if k not in known}).items())


# ---------- changes ----------

def meant(key, value):
    """The lines of Ghostty for this value. What the user's own config already says needs none."""
    if value == seen(lines(theirs()))[key]:
        return dict.fromkeys(CONF[key])
    if key == "strength":
        return {CONF[key][0]: f"{STRENGTHS[value][1] if value in STRENGTHS else float(value):g}"}
    if key == "icon":
        return dict(zip(CONF[key], ("custom", str(DRAWN/"Ghostty.icns")) if value == "pasture" else (value, None)))
    path = "" if value == "plain" else DRAWN/PAPERS[value][1] if value in PAPERS else ghostty()/"backgrounds"/value
    return dict(zip(CONF[key], (str(path), "bottom-center", "cover", "false")))


def put(wanted):
    """Set some keys, as one change. True when Ghostty has to read its files again. ValueError: not offered."""
    now, raw = read(), {}
    for key, value in wanted.items():
        kind, _, part = key.rpartition(".")
        check = now
        if part == "effort" and kind+".model" in wanted:
            check = now | {kind+".model": wanted[kind+".model"], key: ""}
        if key not in now or value not in dict(options(key, check)):
            raise ValueError(key)
        if value == now[key]:
            continue
        raw |= meant(key, value) if key in CONF else {key: value or None}
        if part == "model" and kind+".effort" not in wanted and now[kind+".effort"] not in ("", *efforts(kind, value)):
            raw[kind+".effort"] = None
    if "background-image" in raw and "background-image-opacity" not in lines(theirs()) | lines(ghostty()/"herdr-look.conf"):
        raw["background-image-opacity"] = "0.34"        # Ghostty's own default would hide every word
    if not raw:
        return False
    kept, conf = load(), lines(ghostty()/"herdr-look.conf")
    return store(raw, history(kept)+[{k: (kept if k in keys() else conf).get(k) for k in raw}])


def history(kept=None):
    """What the changes have replaced, the last one at the end."""
    allowed = {*keys(), *(line for group in CONF.values() for line in group)}
    fits = lambda step: isinstance(step, dict) and step and step.keys() <= allowed and all(
        v is None or isinstance(v, str) and v.isprintable() for v in step.values())
    steps = (load() if kept is None else kept).get("undo")
    return [step for step in steps if fits(step)] if isinstance(steps, list) else []


def undo():
    """Take the last change back. None when there is none, else the same as put."""
    steps = history()
    return store(steps[-1], steps[:-1]) if steps else None


def picture(value, known=None):
    """The wallpaper as a JPEG for the phone, and a stamp that changes with the file. With that stamp it is not sent again.
    ValueError: not offered, or there is nothing to see."""
    if value == "plain" or value not in dict(options("wallpaper", read())):
        raise ValueError(value)
    # The user's own config needs no lines of ours for what it says itself.
    path = ghostty()/Path(meant("wallpaper", value)["background-image"] or lines(theirs())["background-image"]).expanduser()
    try:
        info = path.stat()
    except OSError:
        raise ValueError(value) from None
    stamp = hashlib.blake2s(f"{path} {info.st_mtime_ns} {info.st_size}".encode(), digest_size=12).hexdigest()
    if stamp == known:
        return dict(stamp=stamp)
    said = subprocess.run([SIPS, "-g", "pixelHeight", path], capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL).stdout
    high = re.search(r"pixelHeight: (\d+)", said)
    if not high:
        raise ValueError(value)
    with tempfile.TemporaryDirectory(prefix="look-") as folder:
        # A phone is taller than wide, so the height decides. Behind words nobody misses more than this.
        for tall, quality in ((PICTURE[0], 72), (PICTURE[0], 45), (720, 45)):
            smaller = ["--resampleHeight", str(tall)] if int(high[1]) > tall else []
            subprocess.run([SIPS, *smaller, "-s", "format", "jpeg", "-s", "formatOptions", str(quality), path, "--out", Path(folder)/"p.jpg"],
                           capture_output=True, timeout=4, stdin=subprocess.DEVNULL)
            try:
                data = (Path(folder)/"p.jpg").read_bytes()
            except OSError:
                break
            if len(data) <= PICTURE[1]:
                return dict(stamp=stamp, jpeg=base64.b64encode(data).decode())
    raise ValueError(value)


def files():
    """What decides about the look. When one of them changes, it may have changed."""
    return [str(p) for p in (theirs(), ghostty()/"herdr-look.conf", state()/"settings.json")]


def listeners():
    """The Ghosttys of this user that read their files again on SIGUSR2, since 1.2. Any other one would end by it, so the
    program that runs has to say so itself: its file names the signal, and was not replaced since the start."""
    out = subprocess.run(["/bin/ps", "-axo", "pid=,uid=,lstart=,comm="], capture_output=True, text=True, timeout=2,
                         stdin=subprocess.DEVNULL, env={"LC_ALL": "C"}).stdout
    found, says = [], {}
    for line in out.splitlines():
        m = re.fullmatch(r"\s*(\d+)\s+(\d+)\s+(\w+ +\w+ +\d+ [\d:]+ \d+)\s+(/.*\.app/Contents/MacOS/ghostty)", line)
        if not m or int(m[2]) != os.getuid():
            continue
        try:
            started = time.mktime(time.strptime(m[3], "%a %b %d %H:%M:%S %Y"))
            info = os.stat(m[4])
            # It listens once it has started. Until then it reads the new files anyway.
            if started < max(info.st_mtime, info.st_ctime) or time.time()-started < 10:
                continue
            if m[4] not in says:
                with open(m[4], "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as program:
                    says[m[4]] = program.find(b"in response to SIGUSR2") >= 0
            if says[m[4]]:
                found.append(int(m[1]))
        except (OSError, ValueError):
            continue
    return found


def tell():
    """Let Ghostty read its files again. False when it does not run, does not allow it, or takes too long.
    The signal needs no permission. A script does, and macOS cannot ask for it when the change comes from the phone."""
    try:
        told = [pid for pid in listeners() if not os.kill(pid, signal.SIGUSR2)]
        return bool(told) or subprocess.run([OSASCRIPT, "-e", RELOAD], capture_output=True, timeout=2,
                                            stdin=subprocess.DEVNULL).stdout.strip() == b"true"
    except (OSError, subprocess.SubprocessError):
        return False


def main(args):
    try:
        if supplied := os.getenv("HERDR_LINK_LOOK_MODELS"):
            # The bridge already knows what it offered, including models with no levels.
            MODELS.update(dict(codex=[], agy=[]) | json.loads(supplied))
        elif args and args[0] == "list" or args[:1] == ["set"] and args[1:2] and args[1].startswith("agy."):
            ask_agy()
        now = read()
        match args:
            case ["list"]:
                name = lambda key: " ".join(filter(None, (NAMES.get(key.partition(".")[0]), LABELS[key.rpartition(".")[2]])))
                return dict(settings=[dict(key=key, label=name(key), value=now[key],
                                           options=[dict(value=v, label=text) for v, text in options(key, now)]) for key in now], files=files())
            case ["picture", value]:
                return picture(value)
            case ["picture", value, known]:
                return picture(value, known)
            case ["get"]:
                return now
            case ["get", key] if key in now:
                return {key: now[key]}
            case ["set", key, value]:
                reload = put({key: value})
            case ["undo"]:
                reload = undo()
                if reload is None:
                    return dict(error="nothing")
            case _:
                return dict(error="unknown")
        after = read()
        changed = {k: v for k, v in after.items() if v != now.get(k)}
        return dict(changed=changed) | (dict(reloaded=tell()) if reload else {})
    except ValueError:
        return dict(error="unknown")
    except subprocess.SubprocessError:
        return dict(error="late")
    except OSError:
        return dict(error="unsaved")


if __name__ == "__main__":
    answer = main(sys.argv[1:])
    print(json.dumps(answer, ensure_ascii=False))
    sys.exit("error" in answer)
