"""Merge the active login's live quota with switcher metadata. Only anonymous rows leave the Mac."""
from datetime import datetime
import json
import math
import os
from pathlib import Path
import time
from uuid import UUID


def identity(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


def stamp(value):
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        if type(value) in (float, int) and math.isfinite(value):
            if value > 1e11:
                value /= 1000
            if 946684800 <= value < 4102444800:
                return value
    except (ValueError, OSError, OverflowError):
        pass
    return 0


def load(path):
    try:
        if not path.is_symlink() and path.stat().st_size <= 4194304:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def store():
    root = os.getenv("HERDR_DESK_STATE") or Path.home()/".config/herdr/desk-state"
    return Path(root).expanduser()/"usage.json"


def switcher():
    return Path.home()/"Library/Application Support/Codex Account Switcher"


def active(info, kind):
    key = "activeAccountID" if kind == "codex" else "activeAntigravityAccountID"
    profile = identity(info.get(key))
    return str(profile) if profile else ""


def profiles(root):
    """Keep the switcher's order and never attach a previous login's reading to a new one."""
    info = load(root/"accounts.json")
    cache = load(root/"usage-cache.json").get("entries")
    entries = {}
    for e in cache if isinstance(cache, list) else []:
        key = identity(e.get("profileID")) if isinstance(e, dict) else None
        if key and stamp(e.get("fetchedAt")) >= stamp(entries.get(key, {}).get("fetchedAt")):
            entries[key] = e
    live = load(store())
    accounts = info.get("accounts")
    for kind, provider in (("codex", "codex"), ("agy", "antigravity")):
        current = active(info, kind)
        fresh = live.get(kind)
        if not isinstance(fresh, dict) or fresh.get("profile", "") != current:
            fresh = {}
        fetched = stamp(fresh.get("fetchedAt")) if isinstance(fresh.get("usage"), dict) else 0
        found = False
        for account in accounts if isinstance(accounts, list) else []:
            if not isinstance(account, dict) or account.get("provider", "codex") != provider:
                continue
            key = identity(account.get("id"))
            if not key:
                continue
            item = entries.get(key, {})
            selected = str(key) == current
            if selected:
                found = True
                if fetched > stamp(item.get("fetchedAt")):
                    item = fresh
                elif kind == "agy" and not fetched and fresh.get("triedAt"):
                    # Older agy has no usage command. Do not revive a switcher-only group.
                    item = {}
            yield provider, str(key), account, selected, item
        if fetched and not found:
            yield provider, kind, {}, True, fresh


def groups(values):
    """Only the two known group labels may reach the phone."""
    others = values.get("secondaryGroups")
    for group in [values, *(others if isinstance(others, list) else [])]:
        if not isinstance(group, dict):
            continue
        label = str(group.get("primaryGroupName") or group.get("name")).lower()
        if "gemini" in label:
            yield "Gemini", group
        elif "claude" in label or "gpt" in label:
            yield "Claude 和 GPT", group


def current(rows, now):
    """A cached inbox can outlive either reset while the accounts are being read."""
    fresh = rows
    for i, row in enumerate(rows):
        for field in ("week", "fiveHour"):
            at = field+"At"
            if row.get(at) and row[at] <= now:
                if fresh is rows:
                    fresh = rows.copy()
                if fresh[i] is row:
                    fresh[i] = row.copy()
                fresh[i].pop(field, None)
                del fresh[i][at]
    return fresh


def rows():
    result = []
    now = time.time()
    for provider, key, _, selected, item in profiles(switcher()):
        at = stamp(item.get("fetchedAt"))
        values = item.get("usage")
        if not isinstance(values, dict):
            values = {}
        if provider == "codex":
            label = "Codex" if key == "codex" else f"账号 {len(result)+1}"
            windows = [(label, values)]
        elif selected:
            windows = [("Antigravity · "+name, group) for name, group in groups(values)]
        else:
            continue
        for label, group in windows:
            row = dict(label=label, active=selected, stale=now-at > 900,
                       kind="codex" if provider == "codex" else "agy")
            if at:
                row["at"] = int(at*1000)
            for field, source, reset in (("week", "remainingPercent", "resetsAt"),
                                         ("fiveHour", "fiveHourRemainingPercent", "fiveHourResetsAt")):
                n = group.get(source)
                deadline = stamp(group.get(reset))
                if type(n) in (float, int) and 0 <= n <= 100 and (not deadline or deadline > now):
                    row[field] = round(n)
                    if deadline:
                        row[field+"At"] = int(deadline*1000)
            result.append(row)
    return result
