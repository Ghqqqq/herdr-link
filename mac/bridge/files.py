"""Phone attachments. Only the host moves bytes. Only the worker names files."""
import asyncio
from contextlib import contextmanager
from datetime import date
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import unicodedata

import prompts
from wire import Reject, integer, nonce, now, require, token

MIB = 1 << 20
FILE_LIMIT = 25 * MIB
MESSAGE_LIMIT = 200 * MIB
FOLDER_LIMIT = 2 << 30
DAY = 86_400_000
DAY_NAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def safe_name(raw):
    """One paste-safe component. Keep room for a unique suffix even on APFS."""
    require(isinstance(raw, str) and raw)
    clean = "".join(c if c.isalnum() or c in "-_." or unicodedata.category(c).startswith("M")
                    else "_" for c in unicodedata.normalize("NFC", raw)).lstrip(".")
    stem, dot, ext = clean.rpartition(".")
    if not dot or not ext:
        stem, ext = clean, ""
    suffix = "-" + secrets.token_hex(6)
    if ext:
        suffix += "." + ext.lower()[:65]
    while len(suffix.encode()) > 250:
        suffix = suffix[:-1]
    stem = (stem.strip("._") or "file")[:80-len(suffix)]
    while len((stem + suffix).encode()) > 255:
        stem = stem[:-1]
    return stem + suffix


def private(st):
    return st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o700


@contextmanager
def directory(parent, name, create=False):
    """Every lookup is relative to a pinned directory. Never resolve links."""
    created = False
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            created = True
        except FileExistsError:
            pass
    fd = os.open(name, FOLDER, dir_fd=parent)
    try:
        if created:
            os.fchmod(fd, 0o700)
        yield fd, created
    finally:
        os.close(fd)


@contextmanager
def folder(path, create=False):
    require(path.is_absolute() and ".." not in path.parts)
    fd = os.open("/", FOLDER)
    try:
        for name in path.parts[1:]:
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(name, FOLDER, dir_fd=fd)
            os.close(fd)
            fd = child
        require(private(os.fstat(fd)))
        yield fd
    finally:
        os.close(fd)


def entry(fd, name):
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


def usage(fd, reserved):
    """Count foreign files too, but count reservations just once as they fill."""
    size = 0
    parent = identity(os.fstat(fd))
    for name in os.listdir(fd):
        try:
            st = entry(fd, name)
            if stat.S_ISDIR(st.st_mode):
                with directory(fd, name) as (child, _):
                    size += usage(child, reserved)
            elif stat.S_ISREG(st.st_mode) and (parent, name) not in reserved:
                size += st.st_size
        except FileNotFoundError:
            continue  # An upload may just have been renamed.
        if size > FOLDER_LIMIT:
            break
    return size


def identity(st):
    return st.st_dev, st.st_ino


def regular(st):
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.getuid()
            and stat.S_IMODE(st.st_mode) == 0o600)


def digest(key):
    return hashlib.sha256(key.encode("ascii")).digest()


class Files:
    def __init__(self, worker):
        self.worker = worker
        self.device = os.getenv("HERDR_LINK_PHONE")
        # The simulation host gives the worker a private shared-state root
        # even when it reads conversations from the developer's real HOME.
        shared = os.getenv("HERDR_LINK_SHARED")
        self.root = (Path(shared).parent if shared else Path.home() / ".config/herdr") / "link-files"
        self.pending = {}
        self.sweep = 0
        self.db = None

    def run(self, db, operation, *args):
        # Reuse the private, exclusively locked ledger and its FULL commits.
        # No second database, lock or metadata paths among uploaded files.
        if self.db is not db:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS attachments (
                    token BLOB PRIMARY KEY, device TEXT, created INTEGER, used TEXT,
                    day TEXT, name TEXT, kind TEXT, size INTEGER, dev INTEGER, ino INTEGER,
                    modified INTEGER, changed INTEGER)""")
                db.execute("""CREATE TABLE IF NOT EXISTS attachment_days (
                    day TEXT PRIMARY KEY, dev INTEGER, ino INTEGER)""")
                db.execute("""CREATE TABLE IF NOT EXISTS attachment_sweep (
                    id INTEGER PRIMARY KEY, checked INTEGER)""")
            self.db = db
        return operation(*args)

    async def call(self, operation, *args):
        require(self.device, "unavailable")
        ledger = await asyncio.shield(self.worker.ledger)
        return await self.worker.loop.run_in_executor(self.worker.storage, self.run, ledger.db,
                                                      operation, *args)

    async def maintain(self):
        if self.device and now() >= self.sweep:
            try:
                self.sweep = await self.call(self.daily, now())
            except Exception:
                self.sweep = now() + 3600_000

    def daily(self, at):
        row = self.db.execute("SELECT checked FROM attachment_sweep WHERE id=1").fetchone()
        if row and 0 <= at - row[0] < DAY:
            return row[0] + DAY
        self.clean(at)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO attachment_sweep VALUES (1,?)", (at,))
        return at + DAY

    async def handle(self, m):
        key = m.get("token")
        require(isinstance(key, str) and re.fullmatch(r"f_[0-9a-f]{32}", key))
        reply = dict(type="file.error", token=key, nonce=m.get("nonce", ""), code="failed")
        try:
            return await self.call(self.transfer, key, m, reply)
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                reply["code"] = "full"
        except Exception:
            pass
        return reply

    def transfer(self, key, m, reply):
        if m["type"] == "file.finish":
            item = self.pending.pop(key, None)
            if not item or item["conn"] != m["conn"]:
                return
            reply["nonce"] = item["nonce"]
            if m.get("code") != "":
                if m.get("code") in ("too_large", "full"):
                    reply["code"] = m["code"]
                return reply
            return self.complete(key, item, m, reply)

        size = integer(m.get("size"))
        if size > FILE_LIMIT:
            return dict(reply, code="too_large")
        name = safe_name(m.get("name"))
        kind = token(m.get("kind"), 255).lower()
        # A replaced socket can't use any of the previous lease's puts.
        self.pending = {k: a for k, a in self.pending.items() if a["conn"] == m["conn"]}
        require(key not in self.pending and len(self.pending) < 32)
        day = date.today().isoformat()
        with folder(self.root, True) as root:
            if self.total(root) + size > FOLDER_LIMIT:
                return dict(reply, code="full")
            with directory(root, day, True) as (fd, created):
                st = os.fstat(fd)
                require(private(st))
                if created:
                    with self.db:
                        self.db.execute("INSERT OR REPLACE INTO attachment_days VALUES (?,?,?)",
                                        (day, *identity(st)))
                self.pending[key] = dict(name=name, kind=kind, size=size, day=day, conn=m["conn"],
                                         nonce=nonce(m.get("nonce")), directory=identity(st))
                return dict(type="file.ready", token=key, nonce=m["nonce"], name=name,
                            dir=str(self.root / day), dev=st.st_dev, ino=st.st_ino)

    def total(self, root):
        reserved = {(a["directory"], n) for k, a in self.pending.items()
                    for n in (".put-" + k, a["name"])}
        return sum(a["size"] for a in self.pending.values()) + usage(root, reserved)

    def complete(self, key, item, m, reply):
        day, name = item["day"], item["name"]
        with folder(self.root) as root, directory(root, day) as (fd, _):
            d = os.fstat(fd)
            require(private(d) and identity(d) == item["directory"])
            st = entry(fd, name)
            require(regular(st) and identity(st) == (m.get("dev"), m.get("ino")))
            try:
                require(st.st_size == item["size"])
                if self.total(root) > FOLDER_LIMIT:
                    reply["code"] = "full"
                    raise Reject("full")
                with self.db:
                    self.db.execute("INSERT INTO attachments VALUES (?,?,?,NULL,?,?,?,?,?,?,?,?)",
                                    (digest(key), self.device, now(), day, name, item["kind"],
                                     st.st_size, *identity(st), st.st_mtime_ns, st.st_ctime_ns))
            except Exception:
                if identity(entry(fd, name)) == identity(st):
                    os.unlink(name, dir_fd=fd)
                raise
        return dict(type="file.done", token=key)

    @staticmethod
    def same(fd, row):
        day, name, kind, size, dev, ino, modified, changed = row
        require(DAY_NAME.fullmatch(day) and name and not name.startswith(".") and "/" not in name)
        st = entry(fd, name)
        return (regular(st) and identity(st) == (dev, ino) and st.st_size == size
                and st.st_mtime_ns == modified and st.st_ctime_ns == changed)

    def claim(self, keys, operation):
        # Validate the whole message, then consume all its tokens together.
        paths = []
        size = 0
        with self.db:
            for key in keys:
                row = self.db.execute("""SELECT day,name,kind,size,dev,ino,modified,changed,created
                    FROM attachments WHERE token=? AND device=? AND used IS NULL""",
                                      (digest(key), self.device)).fetchone()
                require(row, "gone")
                require(0 <= now() - row[-1] < DAY, "expired")
                day, name, kind, length = row[:4]
                require(DAY_NAME.fullmatch(day))
                try:
                    with folder(self.root) as root, directory(root, day) as (fd, _):
                        require(private(os.fstat(fd)) and self.same(fd, row[:-1]), "gone")
                except OSError:
                    raise Reject("gone")
                size += length
                require(size <= MESSAGE_LIMIT, "full")
                paths.append((str(self.root / day / name), kind))
                self.db.execute("UPDATE attachments SET used=? WHERE token=?", (operation, digest(key)))
        return paths

    def release(self, operation):
        with self.db:
            self.db.execute("UPDATE attachments SET used=NULL WHERE used=? AND device=?",
                            (operation, self.device))

    def clean(self, at):
        """Only ledger-proven files, still private and unchanged at this name."""
        with self.db:
            rows = self.db.execute("""SELECT token,day,name,kind,size,dev,ino,modified,changed
                FROM attachments WHERE created < ?""", (at - 14 * DAY,)).fetchall()
            days = self.db.execute("SELECT day,dev,ino FROM attachment_days").fetchall()
            if not rows and not days:
                return
            with folder(self.root) as root:
                for key, *row in rows:
                    if not DAY_NAME.fullmatch(row[0]):
                        continue
                    try:
                        with directory(root, row[0]) as (fd, _):
                            if private(os.fstat(fd)) and self.same(fd, row):
                                os.unlink(row[1], dir_fd=fd)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        continue
                    self.db.execute("DELETE FROM attachments WHERE token=?", (key,))
                active = {a["day"] for a in self.pending.values()}
                for day, dev, ino in days:
                    if not DAY_NAME.fullmatch(day) or day in active:
                        continue
                    try:
                        st = entry(root, day)
                        if stat.S_ISDIR(st.st_mode) and private(st) and identity(st) == (dev, ino):
                            os.rmdir(day, dir_fd=root)  # atomic empty check
                    except FileNotFoundError:
                        pass
                    except OSError:
                        continue
                    self.db.execute("DELETE FROM attachment_days WHERE day=?", (day,))


# Quote *every* path: a leading slash opens command completion. Claude and
# Codex insert numbered chips. agy keeps pictures outside the text buffer.
PICTURES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
IMAGE = re.compile(r"\[Image #([1-9][0-9]*)\] *\Z")
MEDIA_DRAFT = re.compile(r"已附加 [1-9][0-9]* 个文件(?:\n|$)")


def media_draft(agent, mac):
    # This routes an aside even when the NEW message is text only. The
    # label alone never authorizes a key: verify the separate row below.
    return agent == "agy" and mac and MEDIA_DRAFT.match(mac["text"])


def plan(paths, text):
    for i, (path, kind) in enumerate(paths):
        require(path.isprintable() and '"' not in path and "\\" not in path)
        picture = kind in PICTURES
        gap = " " if not picture and (i + 1 < len(paths) or text) else ""
        yield f'"{path}"' + gap, picture
    if text:
        yield text, False


class Editor:
    """A look can be repeated. Only the next paste advances the count."""

    def __init__(self, agent, before=""):
        self.agent = agent
        self.visible = before
        self.proven = ""
        self.media = 0

    def expect(self, part, picture, *, gap=False):
        self.prefix = self.visible
        self.part, self.picture, self.gap = part, picture, gap
        self.serial = None
        if self.agent == "agy" and picture:
            self.media += 1

    def joined(self, view, addition):
        # A separating blank may first appear when the NEXT piece arrives.
        # Only vary the boundary, never blanks within paths or user text.
        # prompts.joined also checks a folded caption behind the full prefix.
        left = self.prefix.rstrip(" ")
        for prefix in dict.fromkeys((self.prefix, left, left + " " if left else "")):
            if prompts.joined(self.agent, view, prefix, addition):
                return prefix + addition

    def __call__(self, p, view):
        agent = p["kind"]
        require(agent == self.agent, "changed")
        addition = self.part
        if agent == "agy":
            require(prompts.agy_media(view) == self.media, "bottom")
            if self.picture:
                # There is no text chip. The rest of the field must still
                # be ours, including a previous quoted document if any.
                require(prompts.holds(agent, view, self.prefix) if self.prefix
                        else prompts.composer(agent, view) == "", "bottom")
                return
        elif self.picture:
            match = IMAGE.search(prompts.composer(agent, view) or "")
            require(match and match[0].strip() not in self.prefix
                    and self.serial in (None, match[1]), "bottom")
            addition = match[0]

        visible = self.joined(view, addition)
        if not visible and self.gap:
            visible = self.joined(view, addition.removesuffix(" "))
        require(visible, "bottom")
        self.visible = visible
        self.proven = prompts.draft(agent, view)
        if self.picture:
            self.serial = match[1]

    async def override(self, action, p, pictures):
        # Apply send2's fresh-screen check to the representation the user
        # can actually see. A successful picture paste hides its path.
        action.before_paste, action.message = action.last_view, self.part
        if self.picture:
            action.check_editor = self
            await action.worker.io(action.no_prompt, p)
            action.message = (f"📎 {self.media} media attached" if self.agent == "agy"
                              else f"[Image #{self.serial}]")
        await action.sure_look(p)
        if pictures:
            # Keep the count/chips through the final guard. A new caption
            # on its own could otherwise cover up a vanished attachment.
            seen = action.check_editor
            self(p, action.last_view)

            def check(current, view):
                seen(current, view)
                self(current, view)

            action.check_editor = check

    async def recover(self, action, p):
        # Never erase a changed draft, an unrecognised screen, a pre-existing
        # Mac draft joined to ours, or anything after a possible Return.
        if self.agent == "agy" or not action.text_issued:
            return

        def inspect(current, view):
            draft = prompts.draft(self.agent, view)
            require(draft, "draft")
            # The previous piece can remain unchanged, the image can have
            # stayed a literal path, or the last paste reply can be lost.
            if draft != self.proven and not (self.picture and self.joined(view, self.part)):
                self(current, view)
            action.last_draft = draft

        action.check_editor = inspect
        await action.worker.io(action.no_prompt, p)
        # As for aside, recheck identity and this exact draft before each key.
        await action.empty_editor(p, action.last_draft)


async def remove_media(action, p, expected):
    """agy KeyEscape clears its media list before ordinary Esc handling."""
    text = expected.partition("\n")[2]

    def match(current, view):
        action.match_draft(current, view, expected)
        require(prompts.agy_media(view) and prompts.composer("agy", view) == text, "draft")
        require(current["agent_status"] in ("idle", "done") and
                "esc to cancel" not in view.text.rstrip().splitlines()[-1], "draft")

    def inspect(current, view):
        action.last_draft = prompts.draft("agy", view)
        require(action.last_draft in (expected, text), "draft")
        if action.last_draft == text:
            require(prompts.agy_media(view) == 0, "draft")

    try:
        action.check_editor = match
        await action.guarded_write(p, "pane.send_keys", keys=["esc"])
        action.check_editor = inspect
        # Only one Escape. A second might cancel a turn or clear text.
        async with asyncio.timeout(2):
            while True:
                await asyncio.sleep(.06)
                await action.worker.io(action.no_prompt, p)
                if action.last_draft == text:
                    return text
    finally:
        action.check_editor = None


async def send(action, p, mark):
    from actions import paste

    action.check_recipient(p)
    agent = p["kind"]
    require(agent in ("claude", "codex", "agy"))
    store = action.worker.files
    keys = action.data.get("files")
    paths = await store.call(store.claim, keys, action.nonce) if keys else []
    message = action.message
    mac = action.data.get("mac")
    join = mac and mac["do"] == "join"
    editor = Editor(agent, mac["text"] if join else "")
    submitting = False
    try:
        text = action.data["text"]
        sure = action.data.get("sure")
        parts = list(plan(paths, text))
        pictures = any(picture for _, picture in parts)
        if mac and mac["do"] == "aside":
            old = mac["text"]
            if media_draft(agent, mac):
                old = await remove_media(action, p, old)
            if old:
                await action.empty_editor(p, old)
        elif join:
            def match(current, view):
                action.match_draft(current, view, mac["text"])
                if agent == "agy":
                    require(prompts.agy_media(view) == 0, "draft")
            action.check_editor = match
            if agent == "agy":
                # agy consumes a trailing newline. Images occupy no editor
                # text, so keep each path alone and join the first text.
                for i, (part, picture) in enumerate(parts):
                    if not picture:
                        parts[i] = ("\n" + part, False)
                        break
            else:
                parts.insert(0, ("\n", False))
        for i, (part, picture) in enumerate(parts):
            gap = i + 1 < len(parts) and part.endswith(" ")
            previous = getattr(action, "pasted_at", None)
            try:
                await action.guarded_write(p, "pane.send_text", text=paste(part))
            except Exception:
                # before_send ran but the reply may have been lost. A
                # fresh read can still identify this exact partial draft.
                if getattr(action, "pasted_at", None) != previous:
                    editor.expect(part, picture, gap=gap)
                raise
            editor.expect(part, picture, gap=gap)
            await asyncio.sleep(.3)
            if sure:
                await editor.override(action, p, pictures)
            else:
                action.check_editor = editor
        if action.data["mode"] == "submit":
            submitting = True
            await action.guarded_write(p, "pane.send_keys", keys=["enter"], mark=mark)
        elif not sure:
            await action.worker.io(action.no_prompt, p)
    except Exception as exc:
        if not join and (not submitting or isinstance(exc, Reject)):
            try:
                await editor.recover(action, p)
            except Exception:
                pass  # preserve the original failure and its unknown outcome
        raise
    finally:
        action.check_editor = None
        action.message = message
        if keys and not action.issued:
            # A draft, request or recipient change before the first write
            # is safe to correct and send again with a new action nonce.
            await store.call(store.release, action.nonce)
