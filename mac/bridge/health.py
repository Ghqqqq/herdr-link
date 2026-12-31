"""Evidence from ordinary work. Owned by the loop and never consulted for permission."""
import asyncio
from time import monotonic

import trouble

GRACE = 10
ABILITIES = ("send", "ask", "model", "queue", "history")
HERDR = ("sessions", "events", "screen")


class Status:
    """One running program. Silence is different from a negative observation."""
    def __init__(self, program, wake=None):
        self.program = program
        self.wake = wake
        self.version = "unknown"
        self.seen = {}
        self.missing = {}
        self.reported = set()

    def versioned(self, version):
        version = trouble.release(version)
        if version == "unknown" or version == self.version:
            return
        if self.version != "unknown":
            self.seen.clear()
            self.missing.clear()
            self.reported.clear()
        self.version = version
        if self.wake:
            self.wake()

    def see(self, stage, ability, works, names=(), *, key=None):
        # Several independent calls can serve one ability. A successful
        # list, for instance, cannot repair a missing queue/add.
        key = key or stage
        if works:
            self.seen[key] = ability
            if self.missing.pop(key, None):
                self.reported.discard(key)
                if self.wake:
                    self.wake()
            return
        names = tuple(sorted({n for n in names if isinstance(n, str) and n}))
        evidence = stage, ability, names
        old = self.missing.get(key)
        if old and old[1:] == evidence:
            return
        since = old[0] if old and old[1:3] == (stage, ability) else monotonic()
        self.missing[key] = since, *evidence
        self.reported.discard(key)
        if self.wake:
            try:
                asyncio.get_running_loop().call_later(GRACE, self.wake)
            except RuntimeError:
                pass

    def clear(self, key):
        if self.missing.pop(key, None):
            self.reported.discard(key)
            if self.wake:
                self.wake()

    def defer(self, key):
        old = self.missing.get(key)
        if not old:
            return
        self.missing[key] = (monotonic(), *old[1:])
        self.reported.discard(key)
        if self.wake:
            try:
                asyncio.get_running_loop().call_later(GRACE, self.wake)
            except RuntimeError:
                pass

    def card(self):
        if not self.missing:
            return
        lost = set()
        now = monotonic()
        for key, (since, stage, ability, names) in self.missing.items():
            if now - since < GRACE:
                continue
            if key not in self.reported:
                self.reported.add(key)
                trouble.health(self.program, self.version, ability, stage, names)
            lost.add(ability)
        if lost:
            if self.program == "herdr":
                kind = next((a for a in HERDR if a in lost), None)
                return {"herdr": kind} if kind else None
            items = [a for a in ABILITIES if a in lost]
            if items:
                return dict(version=self.version, lost=items)


# Transfer the launch probe to that launch only. A new executable on disk
# tells us nothing about a window that was running before the update.
_launches = {}


def remember(name, facts):
    _launches[name] = facts
    if len(_launches) > 256:
        del _launches[next(iter(_launches))]


def launched(name):
    return _launches.get(name, {})


class History:
    """Count completed turns, never snapshots or metadata-only appends."""
    def __init__(self, status):
        self.status = status
        self.ready = False
        self.reply = self.before = None
        self.complete = None
        self.item = self.before_item = None
        self.last_end = None
        self.gaps = []
        self.unknown = self.before_unknown = 0

    def begin(self):
        self.before = self.reply
        self.before_item = self.item
        if not self.gaps:
            self.before_unknown = self.unknown

    def _matched(self, turn):
        if self.complete == turn:
            return True
        for current, before in ((self.reply, self.before), (self.item, self.before_item)):
            if current and (current[0] == turn or current[0] is None and current != before):
                return True
        return False

    def end(self, turn, outcome):
        if self.ready and not outcome and turn and turn != self.last_end:
            self.last_end = turn
            if self._matched(turn):
                self.progress()
            else:
                self.gaps.append(turn)
                if len(self.gaps) > 16:
                    del self.gaps[0]

    def stopped(self, turn):
        if turn in self.gaps:
            self.gaps.remove(turn)
            if len(self.gaps) < 2:
                self.status.clear("records")

    def progress(self):
        self.gaps.clear()
        self.before_unknown = self.unknown
        self.status.see("records", "history", True)

    def read(self, row, unknown=0, phases=0):
        if self.status.program == "codex":
            # A tool or task_complete still counts as progress when the answer was skipped.
            self.status.see("records", "history", phases < 2, key="phases")
        first = not self.ready
        self.ready = True
        if first or unknown < self.unknown:
            self.before_unknown = unknown
        self.unknown = unknown
        turn, last, kind, _ = row.get("_record", (None, None, None, False))
        if last and kind in ("assistant", "notice") and self.reply != (turn, last):
            self.reply = turn, last
            if first and self.before is None:
                self.before = self.reply
            elif self.gaps and (turn is None or not self.before or turn != self.before[0]):
                self.progress()
        if kind == "complete" and turn and self.complete != turn:
            self.complete = turn
            if not first and turn in self.gaps:
                self.progress()
        if (progress := row.get("_progress")) and self.item != progress:
            self.item = progress
            pturn, _, pkind = progress
            if first and self.before_item is None:
                self.before_item = self.item
            elif self.gaps:
                if pkind in ("assistant", "compacted", "error", "interrupted"):
                    if pturn is None or not self.before_item or pturn != self.before_item[0]:
                        self.progress()
                elif pturn is None or pturn in self.gaps:
                    self.progress()
        if len(self.gaps) >= 2:
            field = "step_type" if self.status.program == "agy" else "type"
            self.status.see("records", "history", False, (field,) if unknown > self.before_unknown else ())
