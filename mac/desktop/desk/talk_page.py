"""The page behind 空格: the latest answer of a session, in full, and a line to reply to it.

What is read comes from the bridge, for the one session that is open. What is written goes to the conversation in the
heading and to no other: the message carries its key, and the bridge compares it once more. A text stays here until
the assistant has it. Whatever goes wrong is said in words, and nothing is sent a second time by itself.
"""
import re
import time
import unicodedata as ud

from glyphs import lines, places
from paint import (ACCENT, BAD, BG, CARD, DIM, HERE, HUES, INK, LAMP, MARKS, QUIET, RULE, SEL, fit, fold, width)
import prose
from runtime import NAMES, clean, word
import sky

BYTES = 16384       # the bridge's limit for one message
WHEEL = 3           # rows for one step of the wheel
KEPT = 600          # seconds that a delivered message is shown while the conversation does not name it yet
MANY = 64           # drafts that are kept
LIST = (132, 24)    # from this window on the other sessions stand beside the page
MEASURE = 100       # cells. A longer line is hard to follow
RUNS = MARKS["working"]
THEIRS = re.compile(r"\s*[·•,(]?\s*(?:esc|ctrl[-+]c) to (?:interrupt|cancel)(?=\W|$)", re.I)      # keys that mean something else here

# Why nothing was sent, and what to do. Other reasons come in the words of the bridge.
WHY = dict(
    changed="这里已经是另一个对话，没有发送。看过再按 ↵，就发给现在这个",
    draft="会话的输入框里有没发出的字，没有发送。按 ⌃O 过去看",
    prompt_pending="它在等你回答，没有发送。按 Esc 回去处理",
    busy="会话正忙，没有发送。过一会儿再按 ↵",
    gone="这个会话已经关闭，没有发送",
    offline="连接断开了，没有发送。连上后再按 ↵",
    expired="等得太久，没有发送。再按一次 ↵",
    unavailable="看不清会话的输入框，没有发送。按 ⌃O 过去看",
    too_long="内容太长，没有发送")
UNSURE = "不确定有没有送到，先看看上面。再按 ↵ 会再发一次"
NONE = dict(no_record="读不到这个对话的记录，到会话里看",
            ambiguous="这个目录里有几个同名的对话，分不清是哪一个，到会话里看",
            unsupported="这种会话的内容这里读不了，到会话里看")


def proper(text):
    """What the bridge accepts: no control characters but the line break."""
    text = ud.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n"))
    return "".join(c for c in text.replace("\t", "    ") if c == "\n" or ud.category(c) not in ("Cc", "Cs"))


def one_line(text):
    return " ".join(clean(text.replace("\n", " ")).split())


class Note:
    """What is written to one terminal, and what became of the last message."""

    def __init__(self):
        self.text, self.at = "", 0
        self.key = ""           # the conversation it is written for
        self.sent = None        # on its way or just delivered: ticket, text, key, when it arrived
        self.doubt = None       # the same of one that may have arrived
        self.kept = []          # earlier attempts waiting for an empty editor
        self.told = ""          # what went wrong

    # ---------- the text ----------

    def put(self, text):
        """Write at the cursor. Returns False when it would be too long, and then nothing is written."""
        text = proper(text)
        if len((self.text+text).encode()) > BYTES:
            return False
        self.text = self.text[:self.at]+text+self.text[self.at:]
        self.at += len(text)
        return True

    def cut(self, start, end):
        self.text = self.text[:start]+self.text[end:]
        self.at = start

    def left(self):
        """Where the character before the cursor begins."""
        start = self.text.rfind("\n", 0, self.at)+1
        if self.at == start:
            return max(0, self.at-1)
        return next((a for _, _, a, _ in reversed(places(self.text[start:self.at]))), 0)+start

    def right(self):
        end = self.text.find("\n", self.at)
        rest = self.text[self.at:end if end >= 0 else None]
        return self.at+places(rest)[0][3] if rest else min(len(self.text), self.at+1)

    def word(self, step):
        """The next edge of a word on this side."""
        at, seen = self.at, False
        while 0 < at if step < 0 else at < len(self.text):
            solid = self.text[at-1 if step < 0 else at].isalnum()
            if seen and not solid:
                break
            seen = seen or solid
            at += step
        return at

    def rows(self, w):
        """Rows of w cells as (begin, end, characters), and where the cursor stands in them."""
        out, start = [], 0
        for line in self.text.split("\n"):
            for part, _ in lines(places(line), w):
                out.append((start+part[0][2] if part else start, start+part[-1][3] if part else start, part))
            start += len(line)+1
        y = max(i for i, row in enumerate(out) if row[0] <= self.at)
        begin, _, part = out[y]
        return out, (sum(size for _, size, a, _ in part if begin-part[0][2]+a < self.at), y)

    def jump(self, w, step):
        """Up or down inside a text of several rows. Returns False at its edge."""
        out, (x, y) = self.rows(w)
        if not 0 <= y+step < len(out):
            return False
        begin, end, part = out[y+step]
        for _, size, a, _ in part:
            if x < size:
                end = begin-part[0][2]+a
                break
            x -= size
        self.at = end
        return True

    # ---------- what became of it ----------

    def restore(self):
        if not self.text and self.kept:
            sent = self.kept.pop(0)
            self.text, self.at = sent["text"], len(sent["text"])
            self.key, self.told = sent["key"], sent["told"]
            self.doubt = sent if sent["uncertain"] else None

    def arrived(self, nonces=()):
        """One that nobody knew about has been seen in the conversation, or its result came late."""
        def known(sent):
            return sent["ticket"].state == "done" or sent["ticket"].nonce in nonces
        count = len(self.kept)
        if count:
            self.kept = [s for s in self.kept if not (s["uncertain"] and known(s))]
        doubt = self.doubt
        if not doubt or not known(doubt):
            return count != len(self.kept)
        self.doubt = None
        if self.text == doubt["text"]:
            self.text, self.at = "", 0
        self.told = "刚才那条其实送到了" if self.text.strip() else ""
        self.restore()
        return True


class Talks:
    """All that is written from here, by terminal. It outlives the page."""

    def __init__(self, desk):
        self.d = desk
        self.notes = {}
        self.read = {}          # terminal id -> the result that was read here

    def note(self, tid):
        if tid not in self.notes:
            for old in [k for k, n in self.notes.items() if not (n.text.strip() or n.sent or n.doubt)][:len(self.notes)-MANY]:
                del self.notes[old]
            self.notes[tid] = Note()
        return self.notes[tid]

    def draft(self, tid):
        """The beginning of what is not sent yet, for the list."""
        note = self.notes.get(tid)
        return one_line(note.text[:200]) if note else ""

    def unsent(self):
        return bool(self.d.write_draft or self.d.write_drafts or
                    any(n.text or n.kept or n.doubt or n.sent and not n.sent["done"] for n in self.notes.values()) or
                    any(step.get("text") or step.get("answer") for steps in self.d.forms.values() for step in steps.values()))

    @staticmethod
    def result(card):
        # A completion can precede the transcript. Reading its old tail cannot cover a later append.
        return card.get("key"), card.get("end"), card.get("lastItem") or card.get("stateAt")

    def settle(self):
        """Follow the messages that are on their way. True when something changed."""
        changed = False
        for tid, note in self.notes.items():
            changed = note.arrived() or changed
            sent = note.sent
            state = sent and sent["ticket"].state
            if not sent or state == "sending":
                continue
            if state == "done":
                if not sent["done"]:
                    sent["done"], changed = time.monotonic(), True
                elif time.monotonic()-sent["done"] > KEPT:
                    note.sent, changed = None, True
                continue
            changed, note.sent = True, None
            ticket = sent["ticket"]
            sent["uncertain"] = state == "unknown"
            sent["told"] = UNSURE if sent["uncertain"] else WHY.get(ticket.code) or ticket.message or "没有发送，再试一次"
            note.kept.append(sent)
            note.restore()
            page = self.d.subpage
            if not (isinstance(page, TalkPage) and page.tid == tid):
                self.report(tid, sent)
        return changed

    def report(self, tid, sent):
        """Nobody looks at the page any more. Then the home says it."""
        d = self.d
        row = next((p for p in d.rows if p.get("terminal_id") == tid), None)
        d.told_of += 1
        d.outcomes.append(dict(n=d.told_of, text=sent["told"].split("。")[0]+"。文字还在，按空格接着写", pane=sent["pane"], tid=tid,
                               who=row["who"] if row else None, id="reply", title=sent["title"]))


class Row:
    """One row of the text: pieces from the left, words at the right."""
    __slots__ = ("pieces", "right", "spin")

    def __init__(self, pieces=(), right=None, spin=False):
        self.pieces, self.right, self.spin = pieces, right, spin


class TalkPage:
    def __init__(self, desk, row):
        self.d = desk
        self.open(row)

    def open(self, row):
        self.pid, self.tid = row["pane_id"], row["terminal_id"]
        self.key = row["card"].get("key", "")
        self.items, self.talk, self.none = [], None, ""
        self.start = None       # the message with which the text begins
        self.starts = {}        # entry -> its first row
        self.place = None       # None: where the latest answer begins. "end", or (entry, row of it) at the top
        self.latest = None      # the answer that was the latest when the reader moved
        self.room = self.total = self.top = 0
        self.text_at = 0, 0     # where it stands on the page
        self.wrapped = {}       # entry -> (what it was made of, its rows)
        self.width = 0
        self.warned = False     # whether the conversation-changed warning is in view on the current frame
        self.step_of = {}       # item id -> its collapsed steps entry id
        self.note = self.d.talks.note(self.tid)
        if self.key and self.note.key and self.note.key != self.key:
            if row["card"].get("was") == self.note.key:
                self.note.key = self.key
            else:
                self.note.told = ""
        self.tried = ""         # why Return did nothing. Said for as long as it is true
        self.d.outcomes = [o for o in self.d.outcomes if (o["tid"], o["id"]) != (self.tid, "reply")]

    # ---------- whom it is about ----------

    def row(self):
        row = self.d.row(self.pid)
        return row if row and row.get("terminal_id") == self.tid else None

    def look(self):
        """Take what has come. Another conversation in the same terminal starts with an empty page."""
        row = self.row()
        key = row and row["card"].get("key")
        if key and key != self.key:
            if row["card"].get("was") == self.key:
                if self.note.key == self.key:
                    self.note.key = key
            elif self.key:
                self.items, self.talk, self.none, self.place = [], None, "", None
                self.warned = False
            self.key = key
        if self.key and self.note.key and self.note.key != self.key:
            if row and row["card"].get("was") == self.note.key:
                self.note.key = self.key
            else:
                self.note.told = ""
        talk = self.d.client.talk(self.tid) if self.d.client else None
        if talk is not None and talk is not self.talk:
            self.talk = talk
            if talk["items"] or not talk["none"]:
                self.items = talk["items"]
            self.none = "" if self.items else talk["none"] or ""
            nonces = {i.get("nonce") for i in self.items if i.get("kind") == "user"}-{None}
            if self.note.sent and self.note.sent["ticket"].nonce in nonces:
                self.note.sent = None
            self.note.arrived(nonces)
        return row

    def moved(self):
        """The text was written for the conversation that was here before."""
        return bool(self.note.text.strip() and self.note.key and self.note.key != self.key)

    def blocked(self):
        """Why nothing can be sent now, or None."""
        d, row = self.d, self.row()
        if not row:
            return "这个会话已经关闭，没有发送"
        if not row["kind"]:
            return "助手已经退出，这里只剩终端，没有发送"
        if not (d.live and d.client and d.client.online):
            return "正在重新连接，连上后再发" if d.client else "现在只能看到基本状态，到会话里回复"
        if row["unsure"] or not self.key or self.key != row["card"].get("key"):
            return "正在核对是哪个对话，稍等再按 ↵"
        if row["state"] == "needs_you" and not row["optional"]:
            return "它在等你回答，按 Esc 回去处理"
        if self.note.sent and not self.note.sent["done"]:
            return "上一条还在送，稍等再按 ↵"
        return None

    def consent(self):
        """Who would get what is sent now. The frame in view has to say the same."""
        if self.blocked() or self.moved() and not self.warned:
            return None
        return ("reply", self.pid, self.tid, self.key, self.moved(), self.note.told)

    # ---------- what a key does ----------

    def handle(self, k):
        note, d = self.note, self.d
        blank = not note.text.strip()
        if k == "esc":
            d.close_talk()
        elif k == "ctrl-o" or k == "enter" and blank:
            if k == "enter" and (d.quiet is None or d.quiet < d.gate.lift):
                return False        # still the press that has sent the last message
            if k == "enter" and blank and note.text:
                note.text, note.at = "", 0
            row = self.row()
            if row:
                d.choose(row["pane_id"])
            else:
                d.notify("这个会话已经关闭")
        elif k in ("enter", "send_note"):
            self.send()
        elif k in ("tab", "backtab"):
            self.step(-1 if k == "backtab" else 1)
        elif k.startswith("talk:"):
            row = d.shown(d.known.get(k[5:]))
            if row and row["pane_id"] != self.pid:
                self.turn_to(row)
        elif k in ("wheelup", "wheeldown"):
            return self.scroll(-WHEEL if k == "wheelup" else WHEEL)
        elif k in ("pageup", "pagedown") or k == " " and blank:
            if blank and note.text:
                note.text, note.at = "", 0
            return self.scroll((-1 if k == "pageup" else 1)*max(1, self.room-2))
        elif k == "bottom":
            self.place = "end"
        elif k in ("up", "down"):
            step = -1 if k == "up" else 1
            if blank or not note.jump(self.width, step):
                return self.scroll(step)
        elif blank and k == "home":
            if note.text:
                note.text, note.at = "", 0
            return self.scroll(-10**6)
        elif blank and k == "end":
            if note.text:
                note.text, note.at = "", 0
            last = max(0, self.total-self.room)
            if self.place == "end" and self.top == last:
                return False
            self.top, self.place, self.latest = last, "end", None
        else:
            return self.edit(k)
        return None

    def edit(self, k):
        note = self.note
        text, at = note.text, note.at
        if k == "left":
            note.at = note.left()
        elif k == "right":
            note.at = note.right()
        elif k in ("wordleft", "wordright"):
            note.at = note.word(-1 if k == "wordleft" else 1)
        elif k == "home":
            note.at = text.rfind("\n", 0, at)+1
        elif k == "end":
            note.at = text.find("\n", at) if "\n" in text[at:] else len(text)
        elif k == "back":
            note.cut(note.left(), at)
        elif k == "wordback":
            note.cut(note.word(-1), at)
        elif k == "clearline":
            start = text.rfind("\n", 0, at)+1
            note.cut(start if start < at else max(0, at-1), at)
        elif k == "newline":
            return self.typed("\n") if text.strip() else False
        elif len(k) == 1 and k.isprintable():
            return self.typed(k)
        else:
            return False
        if text and not note.text.strip():
            note.text, note.at, note.told, note.doubt = "", 0, "", None
            note.restore()
            return None
        return None if (note.text, note.at) != (text, at) else False

    def typed(self, text):
        """From a key, an input method or the clipboard. Whole or not at all."""
        note = self.note
        if not note.text.strip():
            note.text, note.at, note.key = "", 0, self.key
            if note.doubt and note.doubt["key"] != self.key:
                note.doubt = None
            text = text.lstrip("\n")
        self.tried = ""
        if not note.put(text):
            self.d.notify("内容太长，没有粘贴" if len(text) > 1 else "内容太长", 3)
        elif not note.text.strip():
            note.text, note.at = "", 0
            return False
        elif note.told and not note.doubt:
            note.told = ""
        self.d.dirty = True

    def send(self):
        d, note = self.d, self.note
        if not note.text.strip():
            return
        why = self.blocked()
        if why:
            d.quiet, self.tried = None, why
            return
        if not d.decide():
            return
        row = self.row()
        d.shut()
        text = note.text.strip("\n")
        ticket = d.client.send(self.tid, row["kind"], self.key, text)
        note.sent = dict(ticket=ticket, text=text, key=self.key, done=0, pane=self.pid, title=row["title"])
        note.text, note.at, note.told, note.doubt, note.key = "", 0, "", None, self.key
        note.restore()
        self.place, d.msg = None, ""
        d.settle()

    def step(self, by):
        """The next session that has an answer, in the order of the home."""
        rows = [p for p in self.d.filtered() if p["kind"]]
        ids = [p["pane_id"] for p in rows]
        if len(ids) > 1 or ids and ids[0] != self.pid:
            self.turn_to(rows[(ids.index(self.pid)+by) % len(ids) if self.pid in ids else 0])

    def turn_to(self, row):
        d = self.d
        d.shut()
        d.picked, d.steered, d.msg = row["pane_id"], True, ""
        d.validate_selection()
        self.open(row)

    def scroll(self, by):
        last = max(0, self.total-self.room)
        top = max(0, min(last, self.top+by))
        if top == self.top:
            return False
        self.top, self.place = top, top
        return None

    # ---------- the text ----------

    def entry(self, ident, source, make):
        """The rows of one entry, made again only when it has changed."""
        old = self.wrapped.get(ident)
        rows = old[1] if old and old[0] == source else make()
        self.fresh[ident] = source, rows
        return rows

    def entries(self, w):
        """(the question, [(entry, rows)]): from the message that had the latest answer when the page was opened. What
        comes later stands below it, so nothing that is read goes away."""
        items, note = self.items, self.note
        self.fresh, self.step_of, out, run = {}, {}, [], []
        start = next((i for i, item in enumerate(items) if item["id"] == self.start), None)
        if start is None:
            start = prose.answered(items)
            self.start = items[start]["id"] if start is not None else None
        if start is None and not any(item.get("kind") in ("assistant", "plan") and (item.get("text") or "").strip() for item in items):
            start = max((i for i, item in enumerate(items) if item.get("kind") == "user"), default=None)
        asked = items[start] if start is not None else None

        def steps():
            if not run:
                return
            ident, files, unfinished = "steps:"+run[0]["id"], set(), 0
            for item in run:
                self.step_of[item["id"]] = ident
                if item["kind"] == "edit":
                    if item.get("state") in (None, "ok"):
                        files.update(f["path"] for f in item.get("files") or () if f.get("path"))
                    else:
                        unfinished += 1
            text = f"· {len(run)} 步"+(f"，改了 {len(files)} 个文件" if files else "")
            if unfinished:
                text += f"，{unfinished} 次修改未完成"
            out.append((ident, [Row([(fit(text, w), QUIET, False)])]))
            run.clear()

        for item in items[start+1 if start is not None else 0:]:
            kind, ident, text = item.get("kind"), item["id"], item.get("text") or ""
            if kind in ("tool", "edit", "worker"):
                run.append(item)
                continue
            if kind in ("assistant", "plan") and not text.strip():
                continue
            steps()
            if kind in ("assistant", "plan"):
                rows = self.entry(ident, (text, w), lambda: [Row(r) for r in prose.rows(text, w)])
                if item.get("clipped"):
                    rows = rows+[Row([("后面太长，到会话里看", QUIET, False)])]
            elif kind == "user":
                rows = [self.words(text or "图片", w, self.clock(item))]
            elif kind == "question":
                rows = []
                for q in item.get("questions") or ():
                    rows += [Row(r) for r in prose.wrap([(one_line(q.get("title") or ""), DIM, False)], w, [("◆ ", QUIET, False)], [("  ", DIM, False)])]
                    if q.get("answer"):
                        rows += [Row(r) for r in prose.wrap([(one_line(q["answer"]), INK, False)], w, [("  ", DIM, False)])]
            elif kind == "notice":
                bad = item.get("notice") == "error"
                said = one_line(text) or dict(error="这一轮出错了", interrupted="这一轮被打断了", compacted="前面的对话已经压缩").get(item.get("notice"), "")
                rows = [Row(r) for r in prose.wrap([(said, BAD if bad else QUIET, False)], w, [("✗ " if bad else "· ", BAD if bad else QUIET, False)], [("  ", DIM, False)])]
            else:
                continue
            if rows:
                out.append((ident, rows))
        steps()
        if note.sent:
            done = note.sent["done"]
            out.append(("sent", [self.words(note.sent["text"], w, ("✓ 送到了" if done else RUNS+" 正在送", QUIET if done else ACCENT))]))
        self.wrapped = self.fresh
        return asked, out

    @staticmethod
    def clock(item):
        at = item.get("at")
        return (time.strftime("%H:%M", time.localtime(at/1000)), QUIET) if type(at) is int and at > 0 else None

    @staticmethod
    def words(text, w, right=None):
        """What the person has said, in one line."""
        room = w-4-(width(right[0])+3 if right else 0)
        return Row([("你  ", QUIET, False), (fit(one_line(text[:2000]), room), DIM, False)], right)

    # ---------- drawing ----------

    def draw(self, c, small=False):
        d, row = self.d, self.look()
        W, H = c.w, c.h
        c.told = True
        if small:
            x, y, w = 1, 0, W-2
        else:
            pad = 5 if W >= 132 else 3 if W >= 90 else 2
            total = min(W-2*pad, 190)
            x, y, w = (W-total)//2, 0 if H < 24 else 1, total
            c.pad = x
            if W >= LIST[0] and H >= LIST[1]:
                beside, apart = (48, 8) if total >= 170 else (38, 6)
                self.others(c, x, y, beside, H-2)
                x, w = x+beside+apart, total-beside-apart
        left = 8 if H >= 16 and w >= 48 and d.settings["sky"] == "on" else 0
        w = min(w, MEASURE+left)
        hang = left if w >= 84 else 0       # the text stands below the name where there is room for it
        y = self.heading(c, row, x, y, w, left, small)
        foot = H-1 if small or H < 24 else H-2
        self.keys(c, x+hang, foot, w-hang, small)
        self.below(c, row, x+hang, y, w-hang, foot-1-(H >= 24))
        c.says = self.consent()

    def heading(self, c, row, x, y, w, left, small):
        """Whose answer it is, what it does, and what it was asked. Returns the first row of the text."""
        d, H = self.d, c.h
        title = row["title"] if row else "这个会话已经关闭"
        if small:
            edge = c.button(x+w-8, y, " ‹ 返回 ", "esc", INK, CARD)-8
        else:
            edge = x+w-8
            c.key(edge, y, "Esc", "返回", "esc")
        at = x+left
        if left:
            pose = "look" if not row or row["state"] in ("needs_you", "working") else "rest"
            c.pixels(x, y, sky.beside(row["kind"] if row else "", pose) or [])
        c.put(at, y, title, INK, bold=True, n=edge-at-2)
        y += 1
        if row and H >= 9:
            from layout import LATER, timing, where
            state = row.get("outcome") or row["state"]
            c.put(at, y, LATER if row["optional"] else MARKS[state], HUES[state])
            if row["state"] == "working" and row["live"]:
                c.spin(at, y)
            end = c.put(at+2, y, word(row), DIM)
            end = c.put(end+1, y, timing(row, d.now), QUIET)
            c.put(end+3, y, where(row, w < 70), QUIET, n=x+w-end-3)
            y += 1
        self.head = (at, y, x+w-at) if H >= 12 else None
        y += H >= 12
        return y+(H >= 16)

    def below(self, c, row, x, top, w, bottom):
        """The text, one row for what happens now, and the line to write in. bottom: its last row."""
        note = self.note
        self.width = max(8, w-3)
        rows, (cx, cy) = note.rows(self.width)
        most = max(1, min(8, (bottom-top)//3))
        above = max(0, min(cy, len(rows)-most, max(0, cy-most+1)))
        shown = rows[above:above+most]
        y = bottom-len(shown)+1
        line = y-1 if bottom-top >= 5 or note.kept else None
        if note.kept:
            kept = note.kept[0]
            lead = "上一条不确定有没有发出，先看一眼终端：" if kept["uncertain"] else "上一条没发出："
            c.put(x, line, fit(lead+one_line(kept["text"][:200]), w), QUIET)
        elif line is not None:
            c.put(x, line, "─"*w, RULE)
        self.field(c, row, x, y, w, shown, (cx, cy-above), above, len(rows))
        self.warned = False
        now = self.now(row, w)
        base = (line if line is not None else y)-len(now)-(c.h >= 28)
        if base-top < 1:
            if len(now) > 1:
                self.warned = False
            now, base = now[-1:], (line if line is not None else y)-1
        first, entries = self.entries(w)
        self.room, self.text_at = max(1, base-top), (x, top)
        base += c.h >= 28
        behind = self.text(c, x, top, w, entries)
        if row and row["unread"] and row["live"] and self.d.visible() and self.answer_in_view(row["card"]):
            c.read_result = self.tid, self.d.talks.result(row["card"])
        asked = self.asked(first)
        if self.head and asked is not None:
            at, ay, aw = self.head
            self.paint(c, at, ay, aw, self.words(asked.get("text") or "图片", aw, self.clock(asked)))
        if self.warned and behind and sum(width(p[0]) for p in now[-1].pieces) > w-width(behind)-2:
            behind = ""
        for i, pieces in enumerate(now):
            self.paint(c, x, base+i, w-(width(behind)+2 if behind and i == len(now)-1 else 0), pieces)
        if behind:
            at = c.right(x+w, base+len(now)-1, behind, ACCENT if "新" in behind else QUIET)
            c.hit(at, base+len(now)-1, x+w-at, 1, "bottom")

    def answer_in_view(self, card):
        if not card or not self.items or not self.talk or self.talk["none"] or self.talk["turn"] == "working":
            return False
        tail = self.items[-1]["id"]
        # The bridge withdraws the previous answer's preview while the new end awaits its record.
        if card.get("end") and not (card.get("lastItem") and card.get("preview")):
            return False
        if card.get("lastItem", tail) != tail:
            return False
        answer = next((i["id"] for i in reversed(self.items) if i["id"] not in self.step_of), None)
        if answer not in self.wrapped or answer not in self.starts:
            return False
        offset = self.top-self.starts[answer]
        return any(line.pieces for line in self.wrapped[answer][1][max(0, offset):max(0, offset+self.room)])

    def asked(self, first):
        """What the person had said before the text at the top. Of the turn that is in view, not only of the last one."""
        passed = [i for i in self.items if i.get("kind") == "user" and self.starts.get(i["id"], self.top) < self.top]
        return passed[-1] if passed else first

    def text(self, c, x, top, w, entries):
        """The part of the text that is in view. Returns what there is below it."""
        flat, starts = [], {}
        for ident, rows in entries:
            if flat:
                flat.append(Row())
            starts[ident] = len(flat)
            flat += rows
        self.total, self.starts = len(flat), starts
        said = [ident for ident, _ in entries if not ident.startswith("steps:")]
        latest = said[-1] if said else None
        kinds = {item["id"]: item.get("kind") for item in self.items}
        last = max(0, len(flat)-self.room)
        if type(self.place) is int:         # the reader moved. What stands at the top stays there from now on
            at = min(self.place, max(0, len(flat)-1))
            ident = next((i for i in reversed(starts) if starts[i] <= at), None)
            self.place, self.latest = (ident, at-starts.get(ident, 0)), latest
        elif self.place == "end":
            if self.latest is None:
                self.latest = latest
            elif self.latest != latest and kinds.get(latest) == "assistant":
                self.place = None           # a new answer is read from its beginning
        if self.place is None:
            self.latest = None
            begin = starts.get(latest, 0) if kinds.get(latest) in ("assistant", "plan") else last
            at = min(last, begin)
        elif self.place == "end":
            at = last
        else:
            key = self.place[0]
            if key not in starts and key and key.startswith("steps:"):
                key = self.step_of.get(key[6:], key)
                if key in starts:
                    self.place = (key, self.place[1])
            at = min(last, starts.get(key, 0)+self.place[1])
        self.top = at
        for i, line in enumerate(flat[at:at+self.room]):
            self.paint(c, x, top+i, w, line)
        if not flat:
            words = self.nothing()
            for i, part in enumerate(fold(words, w)):
                c.put(x, top+i, part, QUIET)
        rest = max(0, len(flat)-at-self.room)
        if rest and self.latest and self.latest != latest:
            return "↓ 有新内容"
        return f"↑ {at}  ↓ {rest} 行" if at and rest else f"↓ 还有 {rest} 行" if rest else f"↑ 上面 {at} 行" if at else ""

    def nothing(self):
        if self.none:
            return NONE.get(self.none, NONE["no_record"])
        if self.talk is None:
            row = self.row()
            return "现在读不到对话的内容" if not self.d.client or self.d.live is None else \
                "正在读取" if row and row["card"].get("feed") != "none" else NONE["no_record"]
        return "还没有回答"

    def now(self, row, w):
        """What has to be known at this moment, nearest to the line where one writes."""
        d, note = self.d, self.note
        full = w-18 if w >= 44 else w       # at the right it says how much text there is
        told = lambda text, tone=INK, mark="", hue=BAD: [Row(r) for r in prose.wrap(
            [(text, tone, False)], full, [(mark+" ", hue, True)] if mark else (), [("  ", tone, False)] if mark else ())][:3]
        self.tried = self.tried and self.blocked() == self.tried and self.tried
        if self.tried:
            return told(self.tried)
        if not row:
            return told("这个会话已经关闭"+("，文字还在这里" if note.text.strip() else ""), DIM)
        if self.moved() and row["kind"]:
            self.warned = True
            return told("下面的字是写给之前那个对话的。按 ↵ 就发给现在这个", INK, "◆", LAMP)
        if d.msg:
            return told(d.msg)
        if note.told:
            return told(note.told, BAD, "!")
        if d.trouble:
            return told(d.trouble, DIM)
        if row["state"] == "needs_you":
            asks, way = row["asks"] or "它在等你回答", "  按 Esc 回去回答" if w >= 60 else "  先回去答"
            return [Row([("◆ " if not row["optional"] else "◇ ", LAMP, True), (fit(asks, max(8, full-2-width(way))), INK, False),
                         (way, QUIET, False)])]
        sent = note.sent
        if sent and not sent["done"] and sent["ticket"].message:
            return [Row([(RUNS+" ", ACCENT, False), (sent["ticket"].message.rstrip("。"), DIM, False)], spin=True)]
        if row["state"] == "working":
            doing = clean(row["card"].get("activity") or "") or "正在想"
            live = self.talk and self.talk["lines"]
            more = THEIRS.sub("", one_line(live[-1])) if live else ""
            more = "" if more in doing else more
            return [Row([(RUNS+" ", ACCENT, False), (doing, DIM, False), ("  "+more if more else "", QUIET, False)], spin=True)]
        return [Row()]

    def field(self, c, row, x, y, w, shown, cursor, first, total):
        note = self.note
        c.put(x, y, HERE, ACCENT, bold=True)
        for i, (_, _, part) in enumerate(shown):
            c.put(x+2, y+i, "".join(p[0] for p in part), INK)
        c.cursor = min(c.w-1, x+2+cursor[0]), y+cursor[1]
        if not note.text.strip():
            c.put(x+3, y, "" if not row or not row["kind"] else "答完才能发，可以先写" if row["state"] == "needs_you" and not row["optional"] else
                  "回复 "+NAMES[row["kind"]], QUIET)
        elif total > len(shown):
            c.right(x+w, y, f"{first+cursor[1]+1}/{total}", QUIET)

    def keys(self, c, x, y, w, small):
        if self.note.text.strip():
            items = [("↵", "发送", "send_note"), ("⌥↵", "换行", "newline"), ("Tab", "下一个", "tab"), ("⌃O", "打开会话", "ctrl-o")]
        else:
            items = [("↵", "打开会话", "ctrl-o"), ("空格", "往下", "pagedown"), ("Tab", "下一个", "tab")]
        if small:
            from mobile import buttons
            if (self.note.told or self.note.kept) and len(items) > 3:
                items[2] = items[3]     # the way to see what is the matter there
            return buttons(c, y, [(key+" "+text, act, INK if not i else DIM) for i, (key, text, act) in enumerate(items[:3])])
        for key, text, act in items:
            if x+width(key+text)+1 > c.w-1:
                break
            x = c.key(x, y, key, text, act)+3
        return None

    def paint(self, c, x, y, w, line):
        end = x+w-(width(line.right[0])+2 if line.right else 0)
        at = x
        for text, tone, bold in line.pieces:
            if at >= end:
                break
            at = c.put(at, y, text, tone, bold=bold, n=end-at)
        if line.spin:
            c.spin(x, y)
        if line.right:
            start = c.right(x+w, y, *line.right)
            if line.right[0].startswith(RUNS):
                c.spin(start, y)

    def others(self, c, x, y, w, bottom):
        """The sessions of the home, so that the next one is one click away."""
        from layout import GROUPS, LATER, hue, timing, tone
        d, rows = self.d, []
        for i, group in enumerate(d.groups()):
            group = [p for p in group if p["kind"]]
            if group:
                rows += [None] if rows else []
                rows += [(GROUPS[i], len(group)), *group]
        at = next((i for i, p in enumerate(rows) if isinstance(p, dict) and p["pane_id"] == self.pid), 0)
        room = max(1, bottom-y)
        first = max(0, min(len(rows)-room, at-room//2))
        for i, p in enumerate(rows[first:first+room]):
            if p is None:
                continue
            if isinstance(p, tuple):
                c.put(c.put(x, y+i, p[0], INK, bold=True)+2, y+i, str(p[1]), QUIET)
                continue
            on = p["pane_id"] == self.pid
            bg = SEL if on else BG
            if on:
                c.soft(x, y+i, w)
                c.put(x+1, y+i, HERE, ACCENT, bg, True)
            c.put(x+3, y+i, LATER if p["optional"] else MARKS[p.get("outcome") or p["state"]], hue(p) if p["state"] != "needs_you" else LAMP, bg)
            if p["state"] == "working" and p["live"]:
                c.spin(x+3, y+i)
            draft = p["pane_id"] != self.pid and d.talks.draft(p["terminal_id"])
            edge = c.right(x+w-2, y+i, "草稿" if draft else timing(p, d.now), QUIET, bg)
            fore = INK if on else tone(p)
            c.put(x+5, y+i, p["title"], fore, bg, fore == INK, n=edge-x-7)
            c.hit(x, y+i, w, 1, "talk:"+p["pane_id"])
