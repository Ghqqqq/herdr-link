"""Read just the quotas of the two currently signed-in CLIs, off the UI threads."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import tempfile
import time

import usage

LIMIT = {"codex": 8, "agy": 15}
PERIOD = {"codex": 300, "agy": 600}


def window(out, short, percent, reset):
    if reset not in (None, ""):
        when = usage.stamp(reset)
        if not when:
            return
        out["fiveHourResetsAt" if short else "resetsAt"] = when
    # Drop binary conversion noise without rounding a positive fraction to zero.
    out["fiveHourRemainingPercent" if short else "remainingPercent"] = float(f"{percent:.12g}")


def codex(result):
    limits = result["rateLimits"]
    values = {}
    for name in ("primary", "secondary"):
        part = limits.get(name)
        if not isinstance(part, dict):
            continue
        minutes, used = part.get("windowDurationMins"), part.get("usedPercent")
        if minutes in (300, 10080) and type(used) in (float, int) and 0 <= used <= 100:
            window(values, minutes == 300, 100-used, part.get("resetsAt"))
    if not values:
        return None
    credits = result.get("rateLimitResetCredits")
    if isinstance(credits, dict) and type(credits.get("availableCount")) is int:
        values["resetCreditsRemaining"] = credits["availableCount"]
    entry = dict(usage=values)
    plan = limits.get("planType") or result.get("planType")
    if isinstance(plan, str) and plan.lower() in ("pro", "promax", "pro_max", "business_premium",
                                                "plus", "business", "free", "team", "enterprise", "edu"):
        entry["plan"] = plan.lower()
    return entry


def antigravity(reply):
    groups = {}
    for group in reply["command"]["data"]["groups"]:
        for bucket in group["buckets"]:
            prefix, _, unit = bucket["id"].partition("-")
            fraction = bucket.get("remaining_fraction")
            if prefix in ("gemini", "3p") and unit in ("weekly", "5h") and type(fraction) in (float, int) and 0 <= fraction <= 1:
                window(groups.setdefault(prefix, {}), unit == "5h", fraction*100, bucket.get("reset_time"))
    parts = [dict(groups[key], name=label) for key, label in (("gemini", "Gemini"), ("3p", "Claude 和 GPT"))
             if groups.get(key)]
    if parts:
        first, *others = parts
        first["primaryGroupName"] = first.pop("name")
        return dict(usage=dict(first, secondaryGroups=others))


def query(child, kind, until):
    def send(**message):
        child.stdin.write(json.dumps(message).encode()+b"\n")
        child.stdin.flush()

    def chunks():
        size = 0
        while True:
            left = until-time.monotonic()
            if left <= 0 or not select.select([child.stdout], [], [], left)[0]:
                raise TimeoutError
            data = os.read(child.stdout.fileno(), 65536)
            if not data:
                return
            size += len(data)
            if size > 1048576:
                raise ValueError
            yield data

    if kind == "agy":
        return antigravity(json.loads(b"".join(chunks())))
    send(id=1, method="initialize", params=dict(clientInfo=dict(name="herdr-link", version="1")))
    pending = b""
    waiting = 1
    for chunk in chunks():
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            message = json.loads(line)
            if message.get("id") != waiting:
                continue
            if waiting == 2:
                return codex(message["result"])
            if "result" not in message:
                return None
            send(method="initialized")
            send(id=2, method="account/rateLimits/read")
            waiting = 2


def read(kind):
    """One bounded, read-only request. No provider output is logged or saved verbatim."""
    until = time.monotonic()+LIMIT[kind]
    # The home can be started with a bare PATH, and codex itself needs node from it.
    path = f"{os.getenv('PATH') or os.defpath}:/opt/homebrew/bin:{Path.home()}/.local/bin"
    tool = os.getenv("HERDR_LINK_"+kind.upper()) or shutil.which(kind, path=path)
    if not tool:
        return None
    args = [tool, "app-server"] if kind == "codex" else [tool, "usage", "--json"]
    try:
        with subprocess.Popen(args, cwd="/", start_new_session=True, env=dict(os.environ, PATH=path),
                              stdin=subprocess.PIPE if kind == "codex" else subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            try:
                result = query(child, kind, until)
                if child.stdin:
                    child.stdin.close()
                if result and child.wait(timeout=max(0, until-time.monotonic())) == 0:
                    return result
            finally:
                if child.returncode is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return None


@contextmanager
def locked(path):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def refresh(kind, age=10):
    """Share even a failed attempt. Different providers run in parallel and only serialize the write."""
    path = usage.store()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locked(path.with_suffix("."+kind+".lock")):
            accounts = usage.switcher()/"accounts.json"
            profile = usage.active(usage.load(accounts), kind)
            last = usage.load(path).get(kind)
            if not isinstance(last, dict) or last.get("profile", "") != profile:
                last = {}
            now = time.time()
            fetched = usage.stamp(last.get("fetchedAt"))
            tried = usage.stamp(last.get("triedAt"))
            if 0 <= now-tried < 10 and tried > fetched:
                return 0
            if 0 <= now-fetched < max(10, age):
                return fetched
            value = read(kind)
            if usage.active(usage.load(accounts), kind) != profile:
                return 0
            at = time.time()
            entry = dict(value, fetchedAt=at) if value else dict(last, triedAt=at)
            entry["profile"] = profile
            with locked(path.with_suffix(".lock")):
                saved = usage.load(path)
                saved[kind] = entry
                with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
                    json.dump(saved, tmp, allow_nan=False)
                os.replace(tmp.name, path)
            return at if value else 0
    except (OSError, ValueError):
        return 0


class Schedule:
    """Monotonic deadlines. The store checks the actual age again under the lock."""
    def __init__(self):
        self.next = {}
        self.turns = {}

    def ended(self, kind, now):
        if kind in PERIOD:
            self.turns.setdefault(kind, now+20)

    def due(self, visible, now):
        if not visible:
            self.next.clear()
            return {}
        due = {}
        for kind, period in PERIOD.items():
            if now >= self.next.get(kind, 0):
                due[kind] = period if kind in self.next else 300
            if now >= self.turns.get(kind, float("inf")):
                del self.turns[kind]
                due[kind] = 120
            if kind in due:
                self.next[kind] = now+period
        return due

    def observed(self, kind, fetched):
        if fetched and kind in self.next:
            self.next[kind] = time.monotonic()+max(1, PERIOD[kind]-max(0, time.time()-fetched))
