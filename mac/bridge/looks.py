"""The installed home's settings. Only look.py writes them or interprets Ghostty."""
import asyncio
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import arbiter
from wire import DOWN, LOOK_DEFAULTS, LOOK_ITEMS, Reject, encode, require

TIMEOUT = 6
NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,79}")


def program():
    here = Path(__file__).resolve().parents[1]
    paths = [Path.home() / ".config/herdr/desk/look.py"]
    if here.name == "desk":
        paths.insert(0, here / "look.py")
    if override := os.getenv("HERDR_LINK_LOOK"):
        paths = [Path(override)]
    for path in paths:
        try:
            info = path.lstat()
            if (path.is_absolute() and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and info.st_size and os.access(path, os.R_OK)):
                return path
        except OSError:
            pass


def defaults(kind):
    """A launch must work even without the home, or with an unreadable file."""
    def load(name):
        try:
            root = Path(os.getenv("HERDR_DESK_STATE") or Path.home() / ".config/herdr/desk-state").expanduser()
            with open(root / name, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
                info = os.fstat(f.fileno())
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size <= 1024 * 1024:
                    data = json.loads(f.read(1024 * 1024))
                    if isinstance(data, dict):
                        return data
        except (OSError, ValueError, RecursionError, RuntimeError):
            pass
        return {}

    saved = load("settings.json")
    access = saved.get(kind + ".access")
    if access not in ("ask", "full"):
        access = load("access.json").get("access")
    values = {"access": "ask" if access == "ask" else "full"}
    for part in ("model", "effort"):
        value = saved.get(kind + "." + part)
        if isinstance(value, str) and NAME.fullmatch(value):
            values[part] = value
    return values


def public(value):
    require(isinstance(value, str) and value.isprintable() and len(value) <= 512
            and "/" not in value and "\\" not in value, "unavailable")
    return value


def snapshot(data):
    """Project only public fields. Keep the inverse map for this list alone."""
    items, choices = {}, {}
    saved = {kind: {} for kind in ("claude", "codex", "agy")}
    for row in data["settings"]:
        key = row["key"]
        if key not in LOOK_ITEMS and key not in LOOK_DEFAULTS:
            continue
        require(key not in choices, "unavailable")
        offered = choices[key] = {}
        options = []
        current = None
        for option in row["options"]:
            raw, label = option["value"], option["label"]
            ident = raw
            if key == "wallpaper" and ("/" in raw or "\\" in raw):
                # A config can also point outside the backgrounds folder.
                ident = "picture-" + arbiter.digest(raw)
                label = Path(raw.replace("\\", "/")).stem
            elif key == "wallpaper" and raw.lower().endswith((".png", ".jpeg", ".jpg")):
                label = Path(raw).stem
            require(public(ident) not in offered, "unavailable")
            offered[ident] = raw
            if raw == row["value"]:
                current = ident
            if key in LOOK_ITEMS:
                options.append(dict(id=ident, label=public(label)))
        require(current is not None, "unavailable")
        if key in LOOK_ITEMS:
            items[key] = dict(key=key, label=public(row["label"]), value=current, choices=options)
        elif current:
            kind, part = key.split(".")
            valid = current in ("full", "ask") if part == "access" else NAME.fullmatch(current)
            if valid:
                saved[kind][part] = current
    view = dict(items=[items[key] for key in LOOK_ITEMS], defaults=saved)
    require(len(encode(view)) < DOWN - 1024, "unavailable")
    return view, choices


def state_of(files):
    """Changes when one of the files does."""
    seen = []
    for name in files:
        try:
            info = os.stat(name)
            seen.append((info.st_ino, info.st_mtime_ns, info.st_size))
        except OSError:
            seen.append(None)
    return seen


def run(path, deadline, change, wanted=None, models=None):
    # All three calls must check the same catalogue that the worker showed.
    # For other rows only the saved defaults are needed, even if no list is available.
    env = dict(os.environ, HERDR_LINK_LOOK_MODELS=json.dumps(models or {}))

    def call(*args):
        require(program() == path and time.monotonic() < deadline, "unavailable")
        proc = subprocess.run([sys.executable, "-I", "-B", path, *args], env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=deadline - time.monotonic())
        require(len(proc.stdout) <= DOWN, "unavailable")
        answer = json.loads(proc.stdout)
        require(isinstance(answer, dict), "unavailable")
        if change and args[0] == "set" and answer.get("error") == "unknown":
            change.issued = False
            raise Reject("invalid")
        require(proc.returncode == 0 and "error" not in answer, "unavailable")
        return answer

    # A separate worker serves each phone. Keep the list, write and
    # refreshed page together, including on cancellation of the waiter.
    with arbiter.open_file("@look", ".look") as file:
        while True:
            try:
                arbiter.lock(file)
                break
            except BlockingIOError:
                require(time.monotonic() < deadline, "busy")
                time.sleep(.03)
        data = call("list")
        view, choices = snapshot(data)
        if wanted:
            ident, known = wanted
            raw = choices["wallpaper"].get(ident)
            require(raw is not None, "gone")
            answer = call("picture", raw, *([known] if known else []))
            require(isinstance(answer.get("stamp"), str) and isinstance(answer.get("jpeg", ""), str), "unavailable")
            return {k: answer[k] for k in ("stamp", "jpeg") if k in answer}
        if not change:
            files = data.get("files")
            return view, [f for f in files if isinstance(f, str)][:8] if isinstance(files, list) else []
        key, value = change.data["key"], change.data["value"]
        require(value in choices.get(key, {}))
        change.connected()
        change.issued = True
        answer = call("set", key, choices[key][value])
        require(isinstance(answer.get("changed"), dict), "unavailable")
        return snapshot(call("list"))[0], answer.get("reloaded") is False


async def picture(worker, ident, known):
    """The wallpaper itself. It says nothing about where the file lies."""
    require(worker.look, "unavailable")
    async with asyncio.timeout(2 * TIMEOUT):
        async with worker.lock("settings", "@look"):
            return await worker.slow(run, worker.look, time.monotonic() + 2 * TIMEOUT, None, (ident, known))


async def watch(worker):
    """Tell a phone that has asked for the look when it was changed on the Mac, by the home or in Ghostty's own files."""
    before = None
    while True:
        await asyncio.sleep(2)
        if worker.conn is None or not worker.look_files:
            before = None
            continue
        now = await worker.slow(state_of, worker.look_files)
        if before is not None and now != before:
            serial = worker.serial
            try:
                view = await request(worker)
            except Exception:
                continue            # Half written, or the lock is busy. The next round asks again.
            if serial == worker.serial:
                worker.send(dict(type="look", **view))
        before = now


async def request(worker, change=None):
    require(worker.look, "unavailable")
    deadline = time.monotonic() + TIMEOUT
    async with asyncio.timeout(TIMEOUT):
        models = {}
        if change:
            kind, _, part = change.data["key"].partition(".")
            if part in ("model", "effort"):
                models[kind] = await worker.engines.models(kind)
        async with worker.lock("settings", "@look"):
            answer = await worker.slow(run, worker.look, deadline, change, None, models)
    if change:
        return answer
    view, worker.look_files = answer
    return view
