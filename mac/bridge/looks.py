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


def run(path, deadline, change):
    def call(*args):
        require(program() == path and time.monotonic() < deadline, "unavailable")
        proc = subprocess.run([sys.executable, "-I", "-B", path, *args], stdin=subprocess.DEVNULL,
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
        view, choices = snapshot(call("list"))
        if not change:
            return view
        key, value = change.data["key"], change.data["value"]
        require(value in choices.get(key, {}))
        change.connected()
        change.issued = True
        answer = call("set", key, choices[key][value])
        require(isinstance(answer.get("changed"), dict), "unavailable")
        return snapshot(call("list"))[0], answer.get("reloaded") is False


async def request(worker, change=None):
    require(worker.look, "unavailable")
    deadline = time.monotonic() + TIMEOUT
    async with asyncio.timeout(TIMEOUT):
        async with worker.lock("settings", "@look"):
            return await worker.slow(run, worker.look, deadline, change)
