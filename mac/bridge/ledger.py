"""Durable reservations. All methods run in the same single-thread executor."""
from collections import OrderedDict
import fcntl
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time

from wire import encode, error, now, result

RETENTION = 48 * 3600 * 1000


def elapsed():
    # Darwin's MONOTONIC_RAW is the continuous (sleep-inclusive) clock.
    clock = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC_RAW)
    return time.clock_gettime_ns(clock) // 1_000_000


def private_file(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise PermissionError()
    if stat.S_IMODE(info.st_mode) != 0o600:
        os.fchmod(fd, 0o600)
    return fd


def folder():
    return Path(os.getenv("HERDR_LINK_STATE") or Path.home() / ".config/herdr/iphone-net")


class Ledger:
    def __init__(self):
        root = folder()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError()
        root.chmod(0o700)
        self.lock = os.fdopen(private_file(root / "ledger.key"), "r+b", buffering=0)
        self.db = None
        self.unflushed = {}
        self.looks = OrderedDict()
        self.early = OrderedDict()  # thrown away before the answer to the send
        try:
            self.open(root)
        except BaseException:
            # A failed Future retains its exception traceback and this object.
            # Release the file lock now so a subsequent opener can succeed.
            self.close()
            raise

    def open(self, root):
        # A replacement must not recover reservations owned by a still-live worker.
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.key = self.lock.read(33)
        if not self.key:
            self.key = secrets.token_bytes(32)
            if self.lock.write(self.key) != len(self.key):
                raise OSError()
            os.fsync(self.lock.fileno())
        if len(self.key) != 32:
            raise ValueError()
        path = root / "ledger.db"
        os.close(private_file(path))
        self.db = sqlite3.connect(path, timeout=2)
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=FULL")
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS actions (
                    nonce TEXT PRIMARY KEY, target TEXT NOT NULL, kind TEXT NOT NULL,
                    digest BLOB NOT NULL, status TEXT NOT NULL, code TEXT NOT NULL,
                    created INTEGER NOT NULL, updated INTEGER NOT NULL, result_id TEXT
                )""")
            # Keep one durable logical clock for retention. A reboot can
            # decrease uptime. Never count that gap as elapsed time.
            self.db.execute("CREATE TABLE IF NOT EXISTS retention (stamp INTEGER, tick INTEGER)")
            stored = self.db.execute("SELECT stamp,tick FROM retention").fetchone()
            self.tick = elapsed()
            if stored:
                self.stamp = stored[0] + max(0, self.tick - stored[1])
            else:
                self.stamp = now()
                # A legacy wall timestamp may be far in the past or future.
                self.db.execute("UPDATE actions SET updated=?", (self.stamp,))
                self.db.execute("INSERT INTO retention VALUES (?,?)", (self.stamp, self.tick))
            self.db.execute("UPDATE actions SET status='unknown',code='unavailable',updated=? "
                            "WHERE status IN ('reserved','submitting','queued')", (self.time(),))
            # Only a digest was held. The phone must supply the same send
            # again, and only one copy may take ownership after a restart.
            self.db.execute("UPDATE actions SET status='paused' WHERE status='held'")
            # Public model/effort evidence only. No screen or draft in SQLite.
            self.db.execute("CREATE TABLE IF NOT EXISTS engines (nonce TEXT PRIMARY KEY, value TEXT)")
            # The conversation that a held message was written for. After a
            # restart nothing else says which one the window showed then.
            self.db.execute("CREATE TABLE IF NOT EXISTS holds (nonce TEXT PRIMARY KEY, conversation TEXT NOT NULL)")
            # The new terminal exists. Only the submitting transition grants
            # permission to write the text, so a pending draft is recoverable.
            self.db.execute("UPDATE actions SET status='delivered',code='not_sent',updated=? "
                            "WHERE status='pending_text'", (self.time(),))
            self.prune()

    def time(self):
        return self.stamp + max(0, elapsed() - self.tick)

    def prune(self):
        tick = elapsed()
        self.stamp += max(0, tick - self.tick)
        self.tick = tick
        self.db.execute("UPDATE retention SET stamp=?,tick=?", (self.stamp, self.tick))
        self.db.execute("DELETE FROM actions WHERE updated < ? AND status IN ('delivered','rejected','unknown','paused') "
                        "AND rowid NOT IN (SELECT rowid FROM actions ORDER BY rowid DESC LIMIT 5000)",
                        (self.time() - RETENTION,))
        self.db.execute("DELETE FROM engines WHERE nonce NOT IN (SELECT nonce FROM actions)")
        self.db.execute("DELETE FROM holds WHERE nonce NOT IN (SELECT nonce FROM actions WHERE status IN ('held','paused','reserved'))")
        self.next_prune = self.time() + 60_000

    def lookup(self, nonce, digest=None):
        if nonce in self.unflushed:
            record, _, stored = self.unflushed[nonce]
            if digest is not None and not hmac.compare_digest(stored, digest):
                return result(nonce, "rejected", "mismatch")
            return record
        row = self.db.execute("SELECT digest,status,code,result_id,kind,created FROM actions WHERE nonce=?",
                              (nonce,)).fetchone()
        if row is None:
            return None
        stored, status, code, tid, kind, created = row
        if digest is not None and not hmac.compare_digest(stored, digest):
            return result(nonce, "rejected", "mismatch")
        if status in ("pending_text", "submitting"):
            return dict(result(nonce, "pending", tid=tid), created=True)
        if status == "reserved":
            return result(nonce, "pending", tid=tid)
        if status == "paused" and kind == "send":
            # Older holds have only the reservation's age on the retention clock.
            age = now() - int(code) if code else self.time() - created
            if age > 43_200_000:
                with self.db:
                    self.db.execute("UPDATE actions SET status='rejected',code='expired',updated=? "
                                    "WHERE nonce=? AND status='paused'", (self.time(), nonce))
                return result(nonce, "rejected", "expired", tid)
        if status in ("held", "paused"):
            return result(nonce, "pending", "waiting", tid)
        if kind == "send" and code == "restored":
            return self.restored(nonce, tid)
        if kind in ("engine.set", "launch") and status in ("queued", "delivered"):
            saved = self.db.execute("SELECT value FROM engines WHERE nonce=?", (nonce,)).fetchone()
            if saved:
                if kind == "launch":
                    return dict(result(nonce, status, code, tid, kind=kind), engine=json.loads(saved[0]))
                if status == "queued":
                    return result(nonce, status, tid=tid, kind=kind, engine=json.loads(saved[0]), agent=code)
                return result(nonce, status, code, tid, kind=kind, engine=json.loads(saved[0]))
        if kind == "look.set" and status == "delivered":
            record = dict(result(nonce, status), reload=code == "reload")
            if nonce in self.looks:
                record["look"] = self.looks[nonce]
            return record
        return result(nonce, status, code, tid, kind=kind)

    def digest(self, action):
        # Keep explicit full available to the launcher but preserve the
        # pre-settings ledger encoding, where full and omitted were equal.
        if action.get("access") == "full":
            action = {k: v for k, v in action.items() if k != "access"}
        return hmac.digest(self.key, encode(action), "sha256")

    def _queued_send(self, target):
        if target in self.unflushed:
            record, code, _ = self.unflushed[target]
            if record.get("status") == "delivered" and code == "queue" and record.get("into") == "queue":
                return record.get("id")
            return None
        row = self.db.execute(
            "SELECT target, result_id FROM actions WHERE nonce=? AND kind='send' AND status='delivered' AND code='queue'",
            (target,)).fetchone()
        return (row[1] or row[0]) if row else None

    def recall_target(self, nonce):
        row = self.db.execute("SELECT target FROM actions WHERE nonce=? AND kind='send.cancel'", (nonce,)).fetchone()
        return row[0] if row and row[0] != "@cancel" else None

    def mean(self, nonce, conversation):
        """Keep the first one. Returns the one that counts."""
        with self.db:
            if conversation:
                self.db.execute("INSERT OR IGNORE INTO holds VALUES (?,?)", (nonce, conversation))
            row = self.db.execute("SELECT conversation FROM holds WHERE nonce=?", (nonce,)).fetchone()
        return row[0] if row else None

    def reserve(self, action, full=False, conversation=None):
        nonce = action["nonce"]
        digest = self.digest(action)
        with self.db:
            old = self.lookup(nonce, digest)
            if old:
                if action.get("when") and old.get("code") == "waiting":
                    if full:
                        if self.db.execute("SELECT 1 FROM actions WHERE nonce=? AND status='paused'",
                                           (nonce,)).fetchone():
                            return error("busy", nonce)
                    else:
                        claimed = self.db.execute("UPDATE actions SET status='held',updated=? "
                                                  "WHERE nonce=? AND status='paused'", (self.time(), nonce))
                        if claimed.rowcount:
                            return None
                return old
            cancel = action["type"] == "send.cancel"
            if full and not cancel:
                return error("busy", nonce)
            stamp = self.time()
            if stamp >= self.next_prune:
                self.prune()
            # While held, keep the start of the send window, even across a reboot.
            status, code = ("held", str(action["madeAt"])) if action.get("when") else ("reserved", "")
            row_target = action.get("id") or action["ref"]
            if cancel:
                # Both outcomes commit together. Compete with dispatch on
                # the ledger thread, never with an in-flight terminal write.
                target = action["target"]
                cancelled = target not in self.unflushed and self.db.execute(
                    "UPDATE actions SET status='rejected',code='gone',updated=? "
                    "WHERE nonce=? AND kind='send' AND status IN ('held','paused')", (stamp, target)).rowcount
                if cancelled:
                    status, code = "delivered", ""
                else:
                    queued = self._queued_send(target)
                    if queued is not None:
                        if full:
                            return error("busy", nonce)
                        row_target = queued
                        cancel = False
                    else:
                        status, code = "rejected", "busy"
            if conversation and status == "held":
                self.db.execute("INSERT OR IGNORE INTO holds VALUES (?,?)", (nonce, conversation))
            self.db.execute("INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?)",
                            (nonce, row_target, action["type"], digest,
                             status, code, stamp, stamp, action.get("id")))
            if cancel:
                return result(nonce, status, code)
        return None  # commit has returned before any terminal input is permitted

    def dispatch(self, nonce, release=False):
        old, new = ("reserved", "held") if release else ("held", "reserved")
        with self.db:
            return self.db.execute("UPDATE actions SET status=?,updated=? "
                                   "WHERE nonce=? AND kind='send' AND status=?",
                                   (new, self.time(), nonce, old)).rowcount == 1

    def stage(self, nonce, tid, submitting=False):
        previous, stage = ("pending_text", "submitting") if submitting else ("reserved", "pending_text")
        with self.db:
            updated = self.db.execute("UPDATE actions SET status=?,updated=?,result_id=? "
                                      "WHERE nonce=? AND kind='launch' AND status=?",
                                      (stage, self.time(), tid, nonce, previous))
            if updated.rowcount != 1:
                raise RuntimeError("missing launch reservation")

    def finish(self, record, code):
        if "look" in record:
            # Persist only the reload flag. Picture filenames stay in memory.
            code = "reload" if record["reload"] else ""
            self.looks[record["nonce"]] = record["look"]
            if len(self.looks) > 16:
                self.looks.popitem(last=False)
        with self.db:
            updated = self.db.execute("UPDATE actions SET status=?,code=?,updated=?,result_id=? "
                                      "WHERE nonce=? AND status IN ('reserved','held','pending_text','submitting','queued')",
                                      (record["status"], code, self.time(), record.get("id"), record["nonce"]))
            if updated.rowcount != 1:
                raise RuntimeError("missing reservation")
            if "engine" in record:
                self.db.execute("INSERT OR REPLACE INTO engines VALUES (?,?)",
                                (record["nonce"], json.dumps(record["engine"])))

    @staticmethod
    def restored(nonce, tid):
        return dict(result(nonce, "unknown", "restored", tid), message="消息又回到了队列，重发前请先核对")

    def drop(self, nonce, restored=False):
        """Only an unsolicited correction is late. Its nonce may reappear in the queue."""
        if restored:
            self.early.pop(nonce, None)
        if nonce in self.unflushed:
            # Replace the buffered answer itself before maintenance can commit it.
            if not self.db.execute("SELECT 1 FROM actions WHERE nonce=? AND kind='send'", (nonce,)).fetchone():
                return
            old, code, digest = self.unflushed[nonce]
            if restored and code == "dropped":
                record = self.restored(nonce, old.get("id"))
            elif not restored and (old["status"] == "delivered" or code == "restored"):
                record = result(nonce, "rejected", "dropped", old.get("id"))
            else:
                return
            self.unflushed[nonce] = record, record["code"], digest
            self.flush(record, record["code"])
            return dict(record, late=True)
        with self.db:
            if restored:
                updated = self.db.execute("UPDATE actions SET status='unknown',code='restored',updated=? "
                                          "WHERE nonce=? AND kind='send' AND status='rejected' AND code='dropped'",
                                          (self.time(), nonce))
            else:
                updated = self.db.execute("UPDATE actions SET status='rejected',code='dropped',updated=? "
                                          "WHERE nonce=? AND kind='send' AND (status='delivered' OR "
                                          "(status='unknown' AND code='restored'))", (self.time(), nonce))
            if not restored and not updated.rowcount and self.db.execute(
                    "SELECT 1 FROM actions WHERE nonce=? AND kind='send' AND status='reserved'", (nonce,)).fetchone():
                # It came and went before the answer to the send. That answer must not say delivered.
                self.early[nonce] = True
                if len(self.early) > 64:
                    self.early.popitem(last=False)
            return dict(self.lookup(nonce), late=True) if updated.rowcount else None

    def dropped(self):
        """For a phone that was away when it happened."""
        saved = [dict(self.lookup(n), late=True) for n, in self.db.execute(
            "SELECT nonce FROM actions WHERE ((status='rejected' AND code='dropped') OR "
            "(status='unknown' AND code='restored')) AND updated>? ORDER BY rowid",
            (self.time() - 86_400_000,)).fetchall()]
        return saved + [dict(record, late=True) for record, code, _ in self.unflushed.values()
                        if code in ("dropped", "restored")]

    def complete(self, record, code, action):
        digest = self.digest(action)
        if action.get("when"):
            saved = self.lookup(record["nonce"], digest)
            if saved and saved["status"] != "pending":
                return saved  # send.cancel won while the last guard was running
        early = self.early.pop(record["nonce"], None) and record["status"] == "delivered"
        if early:
            code = "dropped"
            record = result(record["nonce"], "rejected", code, record.get("id"), kind="send")
        if action["type"] == "engine.set" and record["status"] == "queued":
            # Queued results have no wire code. Keep the agent for replay
            # of the same waiting message until the final result arrives.
            code = action["agent"]
        self.unflushed[record["nonce"]] = record, code, digest
        self.flush(record, code)
        if early:
            return record

    def flush(self, record, code):
        try:
            self.finish(record, code)
        except Exception:
            return
        self.unflushed.pop(record["nonce"])

    def outcomes(self, nonces):
        with self.db:
            if self.time() >= self.next_prune:
                self.prune()
            return [self.lookup(n) or result(n, "rejected", "gone") for n in nonces]

    def files(self, store, operation, *args):
        return store.run(self.db, operation, *args)

    def maintain(self):
        for record, code, _ in list(self.unflushed.values()):
            self.flush(record, code)
        with self.db:
            self.prune()

    def close(self):
        try:
            if self.db is not None:
                self.db.close()
        finally:
            self.lock.close()

