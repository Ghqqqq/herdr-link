"""Anonymous percentages from the switcher's local metadata caches only."""
from datetime import datetime
import json
import math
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
            return datetime.fromisoformat(value).timestamp()
        if type(value) in (float, int) and math.isfinite(value):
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


def rows():
    root = Path.home() / "Library/Application Support/Codex Account Switcher"
    accounts = load(root / "accounts.json")
    if not isinstance(accounts.get("accounts"), list):
        return []
    cache = load(root / "usage-cache.json").get("entries")
    entries = {}
    for e in cache if isinstance(cache, list) else []:
        key = identity(e.get("profileID")) if isinstance(e, dict) else None
        if key and stamp(e.get("fetchedAt")) >= stamp(entries.get(key, {}).get("fetchedAt")):
            entries[key] = e
    result = []
    now = time.time()
    for account in accounts["accounts"]:
        if not isinstance(account, dict) or account.get("provider", "codex") != "codex":
            continue
        key = identity(account.get("id"))
        if not key:
            continue
        e = entries.get(key, {})
        row = dict(label=f"账号 {len(result)+1}", active=key == identity(accounts.get("activeAccountID")),
                   stale=now - stamp(e.get("fetchedAt")) > 900)
        values = e.get("usage")
        if isinstance(values, dict):
            for field, source, reset in (("week", "remainingPercent", "resetsAt"),
                                         ("fiveHour", "fiveHourRemainingPercent", "fiveHourResetsAt")):
                n = values.get(source)
                deadline = stamp(values.get(reset))
                if type(n) in (float, int) and math.isfinite(n) and (not deadline or deadline > now):
                    row[field] = round(max(0, min(100, n)))
        result.append(row)
    return result

