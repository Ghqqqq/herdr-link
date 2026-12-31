"""The selected plan, read a page at a time. Only a frame that reached the terminal counts."""
from typing import NamedTuple

from asks import seal
from layout import LEVELS, intact, paint_block, request, tail, unsent
from paint import DIM, GAP, INK, LAMP, width


class Part(NamedTuple):
    edition: object
    top: int
    stop: int
    total: int
    last: int
    step: int


def claims(rows):
    """Rejoin the labelled pieces, including blanks at the end of a wrapped line."""
    out = {}
    for line in rows:
        for p in line:
            if p.claim:
                out[p.claim] = out.get(p.claim, "")+p.text.replace(GAP, " ")
    return out


class PlanPage:
    def __init__(self, desk, offer):
        self.d = desk
        self.who, self.tid, self.sealed = offer
        self.project = self.row()["project"]
        self.size = None
        self.reset("")

    def row(self):
        row = self.d.row(self.who[0])
        if row and row["who"] == self.who and row["terminal_id"] == self.tid and self.d.picked == self.who[0]:
            return row

    def reset(self, notice):
        if self.d.armed:
            self.d.msg = ""
        self.d.shut()
        self.notice = notice
        self.edition = object()
        self.top = self.covered = 0
        self.shown = None

    def resize(self, size):
        if self.size and size != self.size:
            self.reset("窗口已调整，从头阅读")
        self.size = size

    def update(self):
        row = self.row()
        prompt = row and row["prompt"]
        sealed = seal(prompt) if prompt and prompt["kind"] == "plan" else None
        project = row and row["project"]
        if (sealed, project) != (self.sealed, self.project):
            self.sealed, self.project = sealed, project
            self.d.picks.pop(self.who[0], None)
            self.reset("计划已更新，从头阅读")

    def landed(self, page):
        part = page.plan_part
        if (part and part != self.shown and part.edition is self.edition and part.top == self.top <= self.covered
                and self.row() and intact(page)):
            self.shown = part
            self.covered = max(self.covered, part.stop)
            if self.notice and not page.ask:
                # The change was announced here, before the answers can reappear.
                self.d.face = None

    def reviewed(self):
        part, row = self.shown, self.row()
        return (part and part.top == self.top == part.last and self.covered == part.total
                and row and row["prompt"] and seal(row["prompt"]) == self.sealed)

    def consent(self):
        if self.reviewed():
            return self.d.mark(self.row())

    def handle(self, k):
        d = self.d
        if d.writing and k not in ("pageup", "pagedown", "wheelup", "wheeldown"):
            return d.edit_write(k)
        if k == "esc":
            d.shut()
            d.view, d.subpage, d.msg = "", None, ""
            return
        if k in ("enter", "go:"+self.who[0]) and self.row():
            return d.home_action(k)
        part = self.shown
        if not (part and d.visible() and d.view_now() is not None and part == d.last.plan_part
                and part.top == self.top):
            return False
        if k in ("pageup", "pagedown", " ", "up", "down", "wheelup", "wheeldown"):
            by = dict(up=-1, down=1, wheelup=-3, wheeldown=3, pageup=-part.step).get(k, part.step)
            top = min(part.last, self.covered, max(0, part.top+by))
            if top == self.top:
                return False
            if d.armed:
                d.msg = ""
            d.shut()
            self.top, self.notice = top, ""
            return
        if not self.reviewed():
            return False
        if k in ("left", "right"):
            return d.turn_option(1 if k == "right" else -1)
        if k.lower() in ("y", "n", "w", "e", "yes", "no", "widen", "write") or k.startswith("pick:"):
            return d.home_action(k)
        return False

    def draw(self, c):
        d, row = self.d, self.row()
        self.resize((c.w, c.h))
        pad = 2 if c.w >= 60 else 1
        w = min(120, c.w-2*pad)
        x = (c.w-w)//2
        y = int(c.h >= 24)
        foot = c.h-1-y
        if not d.writing:
            c.key(x+w-8, foot, "Esc", "返回", "esc")
        if not row or not self.sealed or d.trouble or d.cut_off():
            why = "请求已更换" if row and row["prompt"] else "这个计划已结束"
            c.put(x, y, d.trouble or why, INK, bold=True, n=w)
            if d.writing:
                unsent(c, d, x, foot, w)
            return
        state = d.answering(row)
        if state == "swapped":
            c.put(x, y, "换了一个请求", LAMP)
            c.notice = True
            return
        if not d.cramped and w >= 30 and state == "open" and not row["torn"]:
            block = request(d, row, w, True, LEVELS[-1], " ", reading=True)
            if block.ask and claims(block.rows) == block.need and self.paint(c, block, x, y, foot):
                return
        c.put(x, y, "这里显示不全，请到会话里看完再回答", DIM, n=w)
        if d.writing:
            unsent(c, d, x, foot, w)
        else:
            c.key(x, foot, "↵", "打开会话", "enter")

    def paint(self, c, block, x, y, foot):
        d = self.d
        before, total = block.body
        after = len(block.rows)-before-total
        room = foot-y-1-before
        if room <= after or self.top > self.covered:
            return False
        # Leave the options together on the last page. Adjacent pages overlap by two rows.
        last = max(0, total-room+after)
        top = self.top = min(self.top, last)
        final = top == last
        stop = total if final else min(top+room, total-1)
        part = Part(self.edition, top, stop, total, last, max(1, room-2))
        c.plan_part = part
        if not final:
            block.rows = block.rows[:before+stop]
            block.ask = block.cursor = block.note = None
        elif block.cursor:
            block.cursor = block.cursor[0], block.cursor[1]-top
        del block.rows[before:before+top]
        # The complete card matched the wire above. Each slice must now match its actual cells.
        block.need = claims(block.rows)
        paint_block(c, block, x, y+1, True, 0, "none")
        title = f"计划  {top+1}–{stop} / {total} 行" if block.w >= 45 else f"{top+1}–{stop}/{total}"
        at = c.put(x, y, title, INK, bold=True)
        hint = self.notice or d.msg or ("" if final else "看完再回答")
        c.put(at+3, y, hint, LAMP if self.notice else DIM, n=x+block.w-at-3)
        if d.writing and final:
            return True
        at = x
        for key, text, act in (("PgUp", "上页", "pageup"), ("PgDn", "下页", "pagedown"),
                               ("空格", "往下", "pagedown"), ("↵", "打开会话", "enter")):
            if d.writing and key == "空格":
                break
            if d.writing and block.w < 40:
                text = ""
            if at+width(key+text)+1 <= x+block.w-9:
                at = c.key(at, foot, key, text, act)+2
        if d.writing:
            end = x+block.w-8
            c.key(end, foot, "Esc", "收起", "esc")
            c.put(at, foot, tail(d.write_draft, end-at-1), DIM, under=True)
        return True
