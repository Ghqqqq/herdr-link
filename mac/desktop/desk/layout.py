"""The home, the board, the folder browser and the key list, for every window size.

Order on the home: what waits for the user, what runs, what is recent, how to
start something new. Below 132 columns the last part becomes two or three rows
at the bottom. Positions follow docs/design/a/spec.md, "Mac 首页".
"""
from datetime import datetime
from functools import lru_cache
import time
from typing import NamedTuple

from accounts import LOW, resumes
from asks import hint_of, label, options, read, refusal, seal, spelled, verb
from frame import ACCESS, access, hints, meter, page
import mobile
from phone_page import standing
from glyphs import clusters, faithful
from paint import (ACCENT, ADD, BAD, BG, CARD, DIM, FILL, HERE, HUES, INK, LAMP, MARKS, MORE, ON, PICK, QUIET, ROUND,
                   SEL, Canvas, exact, fit, fold, mix, width)
from runtime import KEYS, NAMES, clean, compact
import sky

RUNS = MARKS["working"]
SHORT = {"codex": "Codex", "claude": "Claude", "agy": "Agy", "": "终端"}
GROUPS = ("需要你", "进行中", "最近")
WORDS = dict(running="在跑", waiting="在等主会话", done="已交回", failed="没做完", stopped="已停止")
LATER = "◇"             # it waits too, but the work goes on
WORKER_MARKS = dict(running=RUNS, waiting="○", done="✓", failed="✗", stopped="■")

# From roomy to tight. air: blank row after a heading. gap: between groups.
# two: folded requests take two rows and a padding. rest, work: rows that are
# kept for the sessions, so that a pile of requests does not hide them. tail: a
# long request leaves the sessions one row together.
LEVELS = [
    dict(air=1, gap=1, two=1, pad=1, blank=1, rest=6, work=8, tail=0),
    dict(air=0, gap=1, two=1, pad=1, blank=1, rest=5, work=6, tail=0),
    dict(air=0, gap=1, two=0, pad=1, blank=1, rest=4, work=4, tail=0),
    dict(air=0, gap=1, two=0, pad=1, blank=0, rest=3, work=3, tail=0),
    dict(air=0, gap=0, two=0, pad=0, blank=0, rest=2, work=2, tail=0),
    dict(air=0, gap=0, two=0, pad=0, blank=0, rest=1, work=1, tail=0),
    dict(air=0, gap=0, two=0, pad=0, blank=0, rest=0, work=0, tail=1),
]
BOARD = (60, 18)        # smallest window for the board
DECIDES = {"yes", "widen", "no", "confirm", "local_prompt", "send_write"}  # also every "pick:"
REFUSE_IN_WRITING = "拒绝并说明原因"


# ---------- times and names ----------

def ago(at, now):
    if not at:
        return ""
    m = max(0, now-at)//60000
    return "刚刚" if m < 1 else f"{m} 分钟前" if m < 60 else f"{m//60} 小时前" if m < 1440 else f"{m//1440} 天前"


def span(since, now):
    if not since:
        return ""
    m = max(0, now-since)//60000
    return "刚开始" if m < 1 else f"{m} 分钟" if m < 60 else f"{m//60} 小时" if m < 1440 else f"{m//1440} 天"


def clock(at, now):
    if not at:
        return ""
    then, today = datetime.fromtimestamp(at/1000), datetime.fromtimestamp(now/1000).date()
    days = (today-then.date()).days
    return then.strftime("%H:%M") if days <= 0 or now-at < 12*3600000 else "昨天" if days == 1 else then.strftime("%m/%d")


def timing(row, now):
    if row["state"] == "needs_you":
        return ago(row["since"], now)
    return span(row["since"], now) if row["state"] == "working" else clock(row["at"], now)


def where(row, short=False):
    name = SHORT[row["kind"]] if short and row["kind"] else NAMES.get(row["kind"]) or row["other"]
    return (name+" " if name else "")+"在 "+row["folder"]


def place_name(path, room=None):
    path = compact(path)
    name = "主目录" if path == "~" else clean(path)
    if room is None or width(name) <= room:
        return name
    # Keep the parent as well as the leaf when two projects end alike.
    tail = ""
    for text, size in reversed(clusters(name)):
        if room <= size:
            break
        tail = text+tail
        room -= size
    return "…"+tail if room > 0 else ""


# ---------- a request ----------

LOOKS = {"+": ADD, "-": BAD, "warning": LAMP}
WORDY = ("", "note", "warning")     # what is not a line of a diff


class Piece(NamedTuple):
    """Some text in a row of a card. claim: the part of the request that it shows. turns: a running mark."""
    dx: int
    text: str
    fg: str = DIM
    bold: bool = False
    tone: str | None = None
    act: str | None = None
    claim: object = None
    turns: bool = False


class Block:
    """Rows of text that know their height before they are drawn."""

    def __init__(self, w, left):
        self.w, self.left = w, left
        self.rows = []
        self.ask = None
        self.plan_offer = None
        self.need = None
        self.note = None        # the failed answer that is told here in full
        self.face = self.whose = None
        self.notice = False
        self.cursor = None
        self.animal = None      # who asks, in the margin below the number

    def add(self, *pieces):
        self.rows.append(list(pieces))

    def text(self, s, fg=DIM, bold=False, dx=0):
        self.add(Piece(self.left+dx, s, fg, bold))

    def number(self, num):
        self.rows[0][1] = self.rows[0][1]._replace(text=num)


def exactly(x, text, room, claim, fg=DIM, bold=False, tone=None, act=None):
    """Rows with all of this text, blanks included. A sign says where a line goes on."""
    rows = []
    for line, more in exact(text, room):
        rows.append([Piece(x, line, fg, bold, tone, act, claim if line else None)])
        if more:
            rows[-1].append(Piece(x+width(line), MORE, DIM, False, tone, act))
    return rows


def head(d, row, w, left, on, num, decided, spelled_out):
    """First row of a request: number, diamond, title, where, how long. Before a request can be
    answered it says for whom: the whole title, the agent and the folder, if need be in a row of its own.
    A title that is too long for that is joined by the tab. Returns the rows and what has to be read there."""
    time_text = ago(row["since"], d.now) if w >= 34 else ""
    title, place, side = row["title"], where(row, w < 90), "   "+time_text if time_text else ""
    fits = lambda text: width(title)+width(text)+left+5 <= w
    whole = fits("") and faithful(title)
    beside = fits(place+side) and whole if spelled_out else fits(place+side) or width(place+side) <= w*2//5
    if beside:
        side = place+side
    elif spelled_out and whole and fits(place):     # who asks is more than since when, and a row is precious
        beside, side = True, place
    else:
        side = time_text if fits(time_text) or not spelled_out else ""
        place += "" if whole else "，"+row["spot"]
    need = dict(title=title, who=place) if whole else dict(who=place)
    mark = (RUNS if decided == "sending" else "✓") if decided else "◆"
    tight = left < 9
    rows = [[Piece(1, HERE if on else " ", ACCENT, True),
             Piece((2 if tight else 3), num),
             Piece((4 if tight else 6), mark if decided or not row["optional"] else LATER, ACCENT if mark == RUNS else INK if decided else LAMP, turns=mark == RUNS),
             Piece(left, fit(title, w-left-5-width(side)), INK, True, claim="title" if whole else None)]]
    x = w-2-width(side)
    if beside:
        rows[0] += [Piece(x, place, claim="who"), Piece(x+width(place), side[len(place):])]
    else:
        rows[0].append(Piece(x, side))
        if spelled_out:
            rows += exactly(left, place, w-left-3, "who")
    return rows, need


GOES_ON = "还在做"


def plan_offer(d, row):
    prompt = row["prompt"]
    if prompt and prompt["kind"] == "plan" and not (d.cramped or d.writing or row["torn"]) and d.answering(row) == "open":
        sealed = seal(prompt)
        ask = read(sealed)
        if not (ask.elsewhere or ask.unclear):
            return row["who"], row["terminal_id"], sealed


def request(d, row, w, on, level, num, cap=None, *, write_only=False, reading=False):
    """A request in w columns. Only the selected one is spelled out and can be answered.

    Without cap the card shows everything the bridge has sent. When that does
    not fit, cap is the number of rows it may take: then it shows the beginning,
    has no answer buttons and leaves the rest to the plan reader or the session.
    """
    left = 9 if w >= 56 else 6
    block = Block(w, left)
    room = w-left-3
    flow, prompt = row["flow"], row["prompt"]
    ask = read(seal(prompt)) if prompt else None
    rows, who = head(d, row, w, left, on, num, flow and flow["phase"], on and prompt and not flow)
    block.rows += rows
    if on and d.renaming == row["pane_id"] and d.rename_target():
        draft = tail(d.draft, w-left-4)
        block.rows[0][3:] = [Piece(left, draft, INK, True)]
        block.cursor = left+width(draft), 0
    note = d.outcome_of(row)
    if on and left == 9 and d.settings["sky"] == "on":
        block.animal = sky.beside(row["kind"], "look")
    if not on:
        if flow:
            block.rows.append(progress(flow, left, room, True)[0])
        elif note:
            block.text(fit("! "+note["text"], room), BAD)
        else:
            sign = [Piece(left, GOES_ON, QUIET)] if row["optional"] else []
            x = left+len(sign)*(width(GOES_ON)+2)
            sign += [Piece(x, "⚠", LAMP)] if ask and ask.warning else []
            x += 2*bool(ask and ask.warning)
            if ask and ask.lead and ask.body and ask.kind != "plan":
                block.add(*sign, Piece(x, ask.lead),
                          Piece(x+width(ask.lead)+2, fit(" ".join(ask.body.split()), left+room-x-width(ask.lead)-2)))
            else:
                block.add(*sign, Piece(x, fit(ask.summary if ask else unread_prompt(d, row), left+room-x)))
        return block

    warning = [] if flow or not note else [[Piece(left, line, BAD)] for line in fold("! "+note["text"], room)]
    if not prompt:
        block.text(fit(unread_prompt(d, row), room))
        block.rows += warning
        block.note = warning and note
        if level["blank"]:
            block.text("")
        block.add(*enter(row, left))
        return block

    body, alarm = spell(seal(prompt), left, room)
    state = d.answering(row)
    if form := row.get("form"):
        current = form["current"]
        held = not flow and current.get("held") == prompt["id"]
        before = [f"第 {n} 题：{a['answer']}" for n, a in sorted(form["steps"].items())
                  if (n < form["at"] or n == form["at"] and held) and a.get("answer")]
        if before:
            block.text(fit("已写，等整张表一起发", room))
            for answer in before:
                block.text(fit(" ".join(answer.split()), room), QUIET)
        if not (held or flow or d.writing) and (answer := current.get("answer") or current.get("text")):
            block.text(fit("上次写的："+" ".join(answer.split()), room))
        if not flow and any(o.get("endsBatch") is True for o in prompt["options"]):
            block.text(fit("拒绝或取消会结束整张表", room))
    if row["optional"] and not flow:
        body = (*body, [Piece(left, "不急，它还在继续做", QUIET)])
    if cap is None:
        if reading:
            block.body = len(block.rows), len(body)
        block.rows += [*body, *warning]
        block.note = warning and note
        if not reading and len(block.rows) > d.height:
            return block            # far too long. It is measured like this, but never drawn
        lost = ask.elsewhere
        if not lost and (ask.unclear or not faithful(who["who"])):
            lost = "有些字符这里显示不了，到会话里看过再回答"
        if row["torn"] and d.answers:
            lost = "目录还对不上，按 ↵ 到会话里回答"
        if level["blank"]:
            block.text("")
        controls(d, row, block, prompt, state if not lost else "elsewhere", lost, level["blank"], write_only)
        if block.ask:
            block.need = ask.needed | who
            block.whose = row["who"], prompt["id"]
            # What a user can compare. Not where it stood in the prompt, which nobody sees.
            block.face = (rows[0][3].text, where(row), ["".join(p.text for p in line) for line in body],
                          [(label(o), hint_of(prompt, o)) for o in prompt["options"]])
        return block
    if ask.kind == "plan" and flow:
        block.rows += progress(flow, left, room)
        block.add(*enter(row, left))
        return block
    block.plan_offer = plan_offer(d, row)

    def tell(rest):
        if block.plan_offer:
            return fold((f"还有 {rest} 行，" if rest > 0 else "")+"按 L 翻页或到会话里看完再回答", room)
        return fold(f"还有 {rest} 行没有显示，到会话里看完再回答" if rest > 0 else
                    "这里放不下全部内容，到会话里看完再回答", room)

    fixed = len(block.rows)+len(tell(99999))+1
    block.note = len(warning) <= max(0, cap-fixed-1) and warning and note
    warning = warning[:max(0, cap-fixed-1)]
    # What the agent warns of stays, whatever else has no room.
    keep = max(1, cap-fixed-len(warning))
    rest = [i for i in range(len(body)) if i not in alarm]
    seen = sorted([*rest[:max(1, keep-len(alarm))], *sorted(alarm)[:keep-1]])
    block.rows += [*(body[i] for i in seen), *warning]
    if len(block.rows)+len(tell(99999)) >= cap+2:       # not even that. The name, the sign and the way out
        block.rows, seen = block.rows[:1], []
        tell = lambda _: fold("到会话里看完再回答", room-2)
    sign = ask.warning and not alarm <= set(seen)
    for i, line in enumerate(tell(len(body)-len(seen))):
        block.add(*[Piece(left, "⚠", LAMP)]*(sign and not i), Piece(left+2*sign, line))
    block.add(*enter(row, left))
    return block


def sent(flow):
    if flow["written"] and flow["prompt"]["kind"] == "approval":
        return "已拒绝，原因已送达" if flow["phase"] == "done" else "正在发送拒绝原因"
    if (form := flow.get("form")) and not (form["ends"] or flow["quick"]):
        return "已写，等整张表一起发" if flow["phase"] == "done" else "正在记下回答"
    return f"{flow['said']}已送达" if flow["phase"] == "done" else f"已{flow['said']}，正在送达"


def progress(flow, left, room, short=False):
    """What became of an answer, in full or in one row."""
    done = flow["phase"] == "done"
    lines = [fit(sent(flow), room-2)] if short else fold(sent(flow), room-2)
    return [[Piece(left, "" if i else "✓" if done else RUNS, INK if done else ACCENT, True, turns=not done and not i),
             Piece(left+2, line, INK, True)] for i, line in enumerate(lines)]


def enter(row, left, text="打开会话"):
    act = "go:"+row["pane_id"]
    return Piece(left, "↵", INK, True, act=act), Piece(left+2, text, act=act)


def unread_prompt(d, row):
    if row["unsure"] or d.live and d.now-(row["since"] or 0) < 1500:
        return "正在看它在问什么"
    return "它在等你，要到会话里处理"


@lru_cache(4)
def spell(sealed, left, room):
    """Every line of a request, wrapped and never cut. And which of these rows are a warning."""
    ask, rows, alarm, before = read(sealed), [], [], None

    def add(line, lead, claim=None, space=0):
        """The home's own words stand before the text, or above it where the card is narrow."""
        fg, bold = (INK, True) if not line.look else (LOOKS.get(line.look, DIM), False)
        gap = width(lead)+space if lead else 0
        if gap > 2 and room-gap < 12:
            rows.extend([Piece(left, part, claim=claim)] for part in ([lead] if claim else fold(lead, room)))
            lead, gap = "", 0
        hang = line.look not in WORDY       # the first column of a diff belongs to its signs
        lines = exactly(left+gap, line.text, room-gap-hang, line.key, fg, bold)
        if hang:
            lines[1:] = [[p._replace(dx=p.dx+1) for p in row] for row in lines[1:]]
        if lead:
            lines[0].insert(0, Piece(left, lead, LAMP if line.look == "warning" else DIM, claim=claim))
        rows.extend(lines)
        if line.look == "warning":
            alarm.extend(range(len(rows)-len(lines), len(rows)))

    lead, claim = (ask.lead, None) if ask.lead else (ask.step, "step")
    if ask.lead and ask.step:
        rows += exactly(left, ask.step, room, "step")
    for line in ask.lines:
        at = max(p.dx+width(p.text) for p in rows[-1])+3 if rows else 0
        if line.look == "@" and before and not before.look and at+width(line.text) <= left+room and faithful(line.text):
            rows[-1].append(Piece(at, line.text, claim=line.key))       # which lines of the file, beside its name
        elif line.look:
            add(line, line.lead)
        else:
            add(line, lead, claim, 2)
            lead = " "*width(lead)      # the next lines of a command stand below the first
            claim = None
        before = line
    if ask.lines and ask.lines[0].look and lead:
        top = [[Piece(left, part, INK, True, claim=claim)] for part in ([lead] if claim else fold(lead, room))]
        rows[:0], alarm = top, [i+len(top) for i in alarm]
    return tuple(rows), frozenset(alarm)


def chip(x, text, on, act, claim, more=False):
    """One option of a question, or one line of it. The chosen one stands on a tone of its own."""
    fg, tone = INK if on else DIM, PICK if on else None
    left, right = ROUND if on else "  "
    return [Piece(x, left, PICK, False, None, act), Piece(x+1, text, fg, on, tone, act, claim),
            Piece(x+1+width(text), MORE if more else right, DIM if more else PICK, False, tone if more else None, act)]


def hint_rows(x, hint, room, oid, act):
    return [row for i, line in enumerate(hint.split("\n"))
            for row in exactly(x, line, room, ("hint", oid, i), act=act)]


def choices(prompt, index, left, w):
    """The options of a question. All of them with their explanations, whatever the width."""
    picks = options(prompt)
    room = w-left-3
    whole = lambda text: exact(text, 1 << 30)[0][0]
    labels = [whole(label(o)) for o in picks]
    hints = [hint_of(prompt, o) for o in picks]
    acts = ["pick:"+o["id"] for o in picks]
    claims = [("label", o["id"]) if spelled(prompt, o) else None for o in picks]
    about = [("hint", o["id"], 0) for o in picks]
    multiline = any("\n" in h for h in hints)
    put = lambda i, x: chip(x, labels[i], i == index, acts[i], claims[i])
    sizes = [max(width(a)+2, width(whole(b))+1) for a, b in zip(labels, hints)]
    if not multiline and sum(sizes)+3*(len(picks)-1) <= room:         # side by side, explanations below
        line, under, x = [], [], left
        for i, size in enumerate(sizes):
            line += put(i, x)
            if hints[i]:
                under.append(Piece(x+1, whole(hints[i]), act=acts[i], claim=about[i]))
            x += size+3
        return [line]+([under] if under else [])
    if not any(hints) and max(map(width, labels))+2 <= room:
        rows, line, x = [], [], left
        for i, text in enumerate(labels):
            if x > left and x+width(text)+2 > w-2:
                rows.append(line)
                line, x = [], left
            line += put(i, x)
            x += width(text)+3
        return rows+[line]
    rows = []
    column = max(map(width, labels))+4
    beside = not multiline and column+max(width(whole(h)) for h in hints) <= room
    for i, o in enumerate(picks):
        for line, more in exact(label(o), room-2):
            rows.append(chip(left, line, i == index, acts[i], claims[i], more))
        if hints[i] and beside:
            rows[-1].append(Piece(left+column, whole(hints[i]), act=acts[i], claim=about[i]))
        elif hints[i]:
            rows += hint_rows(left+3, hints[i], room-3, o["id"], acts[i])
    return rows


def extras(prompt, index, left, w, can=True):
    """Below the buttons of an approval: what Y and N mean when it is not just yes or no, then the
    other options in their own words."""
    rows = []
    for i, o in enumerate(options(prompt)):
        hint, act = hint_of(prompt, o), "pick:"+o["id"]
        if i == 0 and not spelled(prompt, o) and not hint:
            continue
        on = i == index and i > 0
        mark = HERE if on else "Y" if i == 0 and index == 0 and can else " "
        for k, (line, more) in enumerate(exact(o["label"], w-left-5)):
            rows.append([Piece(left, " " if k else mark, INK if on else DIM, on, PICK if on else None, act),
                         *chip(left+1, line, on, act, ("label", o["id"]) if spelled(prompt, o) else None, more)])
        if hint:
            rows += hint_rows(left+4, hint, w-left-8, o["id"], act)
    return rows+denial(prompt, left, w, can)


def denial(prompt, left, w, can):
    """What N means, when 拒绝 or 取消 does not say all of it."""
    no, rows = refusal(prompt), []
    if no and (spelled(prompt, no) or hint_of(prompt, no)):
        rows = exactly(left+2, no["label"], w-left-6, ("label", no["id"]) if spelled(prompt, no) else None, act="no")
        rows[0].insert(0, Piece(left, "N" if can else " ", act="no"))
        if hint_of(prompt, no):
            rows += hint_rows(left+4, hint_of(prompt, no), w-left-8, no["id"], "no")
    return rows


def offered(rows, can):
    """The same rows without a way to choose, when nothing can be answered."""
    return rows if can else [[piece._replace(act=None) for piece in row] for row in rows]


def buttons(prompt, index, armed, state, lost, left, w, pid, write_only=False):
    """The rows with the answers and the way into the session."""
    picks, no = options(prompt), refusal(prompt)
    chosen, choice, can = picks[index] if picks else None, prompt["kind"] == "choice", state == "open"
    groups = []
    if state == "offline":
        groups.append([(" 连上后才能批准 " if not choice and picks else " 连上后才能回答 ", DIM, True, CARD)])
    elif state == "answered":
        groups.append([("已经回答过，正在等它继续",)])
    elif state == "unclear":
        groups.append([("不确定有没有送到，到会话里看",)])
    elif state == "swapped":
        groups.append([(" 换了一个请求 ", LAMP, True, CARD)])
    elif state == "elsewhere" and lost:
        groups.append([(lost,)])
    elif can and chosen and not write_only:
        text = " 按 W 确认放宽 " if armed else f" Y {fit(verb(prompt, chosen), max(8, min(40, w-left-8)))} "
        groups.append([(text, ON, True, FILL, "widen" if armed else "yes")])
    if no and can and not write_only:
        action = "取消整张表" if no.get("endsBatch") is True else "取消" if choice else "拒绝"
        groups.append([("N", INK, True, None, "no"), (action, DIM, False, None, "no")])
    if can and prompt.get("freeText") is True:
        groups.append([("E "+(REFUSE_IN_WRITING if prompt["kind"] == "approval" else "填写"), INK, True, None, "write")])
    go = "go:"+pid
    groups.append([("↵", INK, True, None, go),
                   ("打开会话" if prompt["kind"] != "text" or can else "去会话里回答", DIM, False, None, go)])
    if len(picks) > 1 and can and not write_only:
        groups.append([("← →", INK, True, None, "right"), ("选择", DIM, False, None, "right")])
    rows, x, line, gap = [], left, [], 3 if w >= 56 else 2
    for parts in groups:
        size = sum(width(p[0]) for p in parts)+len(parts)-1
        if parts[0][0] == "← →" and x+size > w-2:
            parts, size = parts[:1], 3      # the arrows speak for themselves
        if x > left and x+size > w-2:
            rows.append(line)
            x, line = left, []
        if size > w-left-2 and len(parts) == 1:
            rows += [[Piece(left, part, *parts[0][1:])] for part in fold(parts[0][0], w-left-3)]
            continue
        if parts[0][0] == "← →" and line:
            x = w-2-size
        for text, *rest in parts:
            line.append(Piece(x, text, *rest))
            x += width(text)+1
        x += gap-1
    return rows+[line]


@lru_cache(64)
def tallest(sealed, left, w):
    """The most rows that the buttons of this request can take, whichever option is chosen and also when
    it has to be confirmed. A card that is on the screen has room for all of that."""
    prompt = read(sealed).p
    return max((len(buttons(prompt, i, armed, "open", "", left, w, "")) for i, o in enumerate(options(prompt))
                for armed in {False, o["role"] == "accept_more"}), default=1)


def controls(d, row, block, prompt, state, lost, blank, write_only=False):
    """The answer buttons. Their number of rows does not depend on what was pressed."""
    left, w, pid = block.left, block.w, row["pane_id"]
    picks = options(prompt)
    index = d.pick(row)
    choice, can = prompt["kind"] == "choice", state == "open"
    writing = can and d.writing is not None and d.writing == d.write_binding(row)
    choose = can and not (writing or write_only)
    first = len(block.rows)
    block.notice = state == "swapped"
    if choice and picks:
        block.rows += offered(choices(prompt, index, left, w), choose)
        if blank:
            block.add()
    rows = buttons(prompt, index, can and d.is_armed(row), state, lost, left, w, pid, write_only)
    height = tallest(seal(prompt), left, w) if not write_only and (can or state == "swapped") else len(rows)
    if writing:
        rows, cursor = write_field(d.write_draft, left, w, prompt["kind"] == "approval")
        block.cursor = cursor, len(block.rows)
    rows += [[] for _ in range(height-len(rows))]
    block.rows += rows+offered(denial(prompt, left, w, choose) if choice else extras(prompt, index, left, w, choose), choose)
    if row["flow"]:
        # What was decided stands where the buttons were. The height stays, unless its words need more.
        lines = progress(row["flow"], left, w-left-3)
        gap = max(len(block.rows)-first, len(lines))
        block.rows[first:] = lines+[[] for _ in range(gap-len(lines))]
    elif can and (picks or prompt.get("freeText") is True):
        block.ask = dict(pane=pid, prompt=prompt, picks=[] if write_only else [o["id"] for o in picks])


def tail(value, room):
    """The end of a text, where it is being written."""
    out = []
    for text, size in reversed(clusters(value)):
        if size > room:
            break
        out.append(text)
        room -= size
    return "".join(reversed(out))


def unsent(c, d, x, y, w, bg=BG):
    """An answer that cannot be sent any more, or not now: its question ended, changed, or has no room here."""
    lost = d.live is False or d.stale
    why = d.msg or ("正在重新连接" if lost else "这个问题已经结束" if d.cut_off() else "窗口再大一些才能发送")
    if not d.msg:
        why = why+"，没有发送" if w >= 64 else "没有发送"
    if width(why) > w-18:
        why = "没有发送"
    end = c.put(x, y, why, INK, bg, True, n=w-10)
    at = c.right(x+w, y, "Esc 收起", DIM, bg)
    c.hit(at, y, 8, 1, "esc")
    c.put(end+2, y, tail(d.write_draft, at-end-5), DIM, bg, under=True)


def write_field(value, left, w, approval):
    """The controls give their row to the input. Keep the end of the answer at the cursor."""
    send, close = "↵ "+(REFUSE_IN_WRITING if approval else "发送"), "Esc 关闭"
    right = w-(1 if w < 32 else 3)-width(close)
    at = right-(1 if w < 32 else 2)-width(send)
    if approval and at-left < 10:
        shown = tail(value, right-left-2)
        return [[Piece(left, shown, INK, True), Piece(right, close, DIM, act="esc")],
                [Piece(left, send, INK, True, act="send_write")]], left+width(shown)
    start = left+6 if at-left >= 18 else left
    shown = tail(value, at-start-2)
    field = [Piece(left, "原因" if approval else "回答", DIM)] if start > left else []
    if shown:
        field.append(Piece(start, shown, INK, True))
    field += [Piece(at, send, INK, True, act="send_write"), Piece(right, close, DIM, act="esc")]
    return [field], start+width(shown)


def paint_block(c, block, x, y, on, padded, act):
    """A request, with a free row above. Its first row is the place where you are. What belongs to it
    stands below, on the ground."""
    w, top = block.w, y
    c.hit(x, y, w, len(block.rows)+padded, act)
    y += padded
    for i, pieces in enumerate(block.rows):
        bg = SEL if on and not i else BG
        if on and not i:
            c.soft(x, y, w)
        for dx, text, fg, bold, tone, action, claim, turns in pieces:
            if len(text) == 1 and text in ROUND:       # one end of a chosen option
                c.end(x+dx, y+i, text, fg, bg)
                if action:
                    c.hit(x+dx, y+i, 1, 1, action)
                continue
            end = c.put(x+dx, y+i, text, fg, tone or bg, bold, n=w-dx)
            if tone and text[0] == text[-1] == " " and len(text) > 2:     # a button
                c.ends(x+dx, y+i, end-x-dx, tone, bg)
            if turns:
                c.spin(x+dx, y+i)
            if action:
                c.hit(x+dx, y+i, end-x-dx, 1, action)
            if claim and (block.ask or c.plan_part):
                c.claims.append((x+dx, y+i, text, claim))
    if block.animal and len(block.rows) > 3:
        c.pixels(x+1, y+1, block.animal)
    if block.cursor:
        cx, cy = block.cursor
        c.cursor = (x+cx, y+cy)
    if block.note:
        c.notes.append(block.note["n"])
    c.notice = c.notice or block.notice
    y += len(block.rows)
    if block.plan_offer:
        c.plan_offer = block.plan_offer
    if block.ask or c.plan_part:
        c.ask, c.need, c.whose, c.face = block.ask, block.need, block.whose, block.face
        c.proof = (x, top, w, y-top, [row[x:x+w] for row in c.cells[top:y]]) if y <= c.h else None
    return y


def intact(c):
    """Whether this page, as the terminal gets it, shows all of what it asks: the card stands as it was
    drawn, every part can be read character by character, and there is something to press."""
    if c.ask or c.plan_part:
        if not c.proof:
            return False
        x, y, w, h, cells = c.proof
        if [row[x:x+w] for row in c.cells[y:y+h]] != cells:
            return False
        if c.ask and not any(c.offers(action) for action in ("yes", "widen", "write", "send_write")):
            return False
    elif not (c.offers("confirm") or c.offers("local_prompt")):
        return False
    return c.legible()


# ---------- sessions ----------

def tone(row):
    return INK if row["state"] == "working" or row["unread"] else DIM


def hue(row):
    """The colour of the mark before a name."""
    if row.get("outcome"):
        return HUES[row["outcome"]]
    return ACCENT if row["state"] == "working" else INK if row["unread"] else QUIET


def same_titles(c, rows, w, side):
    """Where two names look alike, keep the folder, or the tab if even the folders look alike."""
    c.names = 24 if w >= 96 else 22 if w >= 70 else max(14, w*2//5)
    c.titles = {}
    groups, labels = {}, {}
    for row in rows:
        # Only measure a long title in full if its beginning could still fit.
        title = row["title"]
        if len(title) > 100 and width(title[:100]) > c.names+2:
            title = title[:100]
        shown = c.titles[row["pane_id"]] = fit(title, c.names)
        groups.setdefault(clusters(shown), []).append(row)
    for group in groups.values():
        if len(group) < 2:
            continue
        room = side if w >= 70 else w-23-c.names
        places = {}
        for row in group:
            place = fit(where(row, w < 96), room) if w >= 70 else fit(row["folder"], room, True)
            places.setdefault(clusters(place), []).append(row)
            labels[row["pane_id"]] = place
        for same in places.values():
            if len(same) < 2:
                continue
            for row in same:
                spot = row["spot"] if width(row["spot"]) <= room else "窗格 "+row["pane_id"]
                both = row["folder"]+"  "+spot
                labels[row["pane_id"]] = both if width(both) <= room else fit(spot, room, True)
    return labels


def session(c, d, row, x, y, w, on, side):
    """One session, one row. side: width of the column that says where."""
    bg = SEL if on else BG
    pid = row["pane_id"]
    if on:
        c.soft(x, y, w)
        c.put(x+1, y, HERE, ACCENT, bg, True)
    c.hit(x, y, w, 1, "go:"+pid)
    c.put(x+3, y, c.number(pid), QUIET, bg)
    c.put(x+6, y, MARKS[row.get("outcome") or row["state"]], hue(row), bg)
    if row["state"] == "working" and row["live"]:
        c.spin(x+6, y)
    end = x+w-2
    if d.renaming == pid and d.rename_target():
        at = c.put(x+9, y, tail(d.draft, w-14), INK, bg, True, under=True)
        c.cursor = (at, y)
        return
    c.right(end, y, timing(row, d.now), QUIET, bg)
    strong = tone(row) == INK
    c.put(x+9, y, c.titles[pid], tone(row), bg, strong)
    at = x+9+c.names+2
    edge = end-9
    place = c.locations.get(pid) or where(row, w < 96)
    line = ("新结果，" if row["unread"] and row["line"] else "新结果" if row["unread"] else "")+row["line"]
    if w >= 70:
        size = min(side, width(place))
        if w >= 96:
            c.put(edge-side, y, place, QUIET, bg, n=side)
            stop = edge-side-2
        else:
            c.put(edge-size, y, fit(place, size), QUIET, bg)
            stop = edge-size-2
    else:
        stop = edge-1
        line = place if pid in c.locations else line or place
    c.put(at, y, line, DIM, bg, n=stop-at)
    if row["crew"] and not (w < 70 and pid in c.locations):
        # The count opens the list of workers, the rest of the row opens the session.
        c.hit(at, y, min(width(line), stop-at), 1, "pickrow:"+pid)
    elif row["kind"] and row["line"] and line is not place:
        c.hit(at, y, min(width(line), stop-at), 1, "talk:"+pid)     # what it has said leads to all of it


def crew_rows(crew, room):
    """The workers that fit, and how many do not."""
    if room <= 0:
        return [], 0
    if len(crew) <= room:
        return crew, 0
    return crew[:room-1], len(crew)-room+1


def worker_mark(c, x, y, state):
    c.put(x, y, WORKER_MARKS[state], ACCENT if state == "running" else BAD if state == "failed" else QUIET)


def worker(c, d, one, x, y, w, side):
    state, verdict = one["state"], one.get("verdict")
    again = state == "running" and one.get("round", 1) > 1 and verdict == "rework"
    word = "返工中" if again else WORDS[state]
    if state == "done":
        word = dict(accepted="已验收", rework="等返工", reassigned="已转交").get(verdict, word)
    worker_mark(c, x+9, y, state)
    if state == "running" and d.live:
        c.spin(x+9, y)
    end = x+w-2
    since = one.get("roundAt") or one.get("startedAt")
    last = one.get("endedAt") if state not in ("running", "waiting") else None
    c.right(end, y, span(since, last or d.now), QUIET)
    name, task = clean(one["name"]), clean(one.get("task") or "")
    doing = clean(one.get("activity") or "")
    if state == "waiting":
        doing = "问主会话："+clean(one.get("question") or "").split("\n")[0]
    elif state != "running":
        doing = clean((one.get("summary") or "").split("\n")[0]) or doing
    edge = end-9
    if w >= 96:
        names = 21 if name == task or not task else 10
        at = c.put(x+12, y, name, INK, n=names)
        if names == 10:
            c.put(max(at+1, x+23), y, task, DIM, n=x+34-max(at+1, x+23))
        c.put(edge-side, y, word, QUIET, n=side)
        c.put(x+35, y, doing, DIM, n=edge-side-2-x-35)
        return
    names = 19 if w >= 70 else max(11, w*2//5-3)
    at = c.put(x+12, y, name, INK, n=names)
    if task and task != name and at+3 < x+12+names:
        c.put(at+2, y, task, DIM, n=x+12+names-at-2)
    at = x+12+names+2
    text = doing if doing and state in ("running", "waiting") else word+("，"+doing if doing else "")
    c.put(at, y, text, DIM, n=edge-at)


def window(items, picked, room):
    """A slice that keeps the selected row in view."""
    if len(items) <= room:
        return 0, items
    i = next((i for i, r in enumerate(items) if r["pane_id"] == picked), 0)
    ahead = room > 1        # one row below the selected one shows that the list goes on
    first = max(0, min(i-room+1+ahead, len(items)-room))
    return first, items[first:first+room]


# ---------- the home ----------

def heading(c, d, x, y, w, text, count, lane=None):
    end = c.put(x, y, text, INK, bold=True)
    if count:
        end = c.put(end+2, y, str(count), QUIET)
    if lane is not None:
        c.hit(x, y, end-x, 1, f"lane:{lane}")
    if d.trouble and not c.troubled:
        c.troubled = True
        c.right(x+w, y, fit(d.trouble, w-(end-x)-3), QUIET)


def headline(need, work, rest):
    if need or work or any(r.get("outcome") or r["card"].get("background") for r in rest):
        return GROUPS[2], len(rest)
    fresh = sum(r["unread"] for r in rest)
    return (f"{fresh} 个新结果" if fresh else "都忙完了"), None


def measure(d, groups, w, level, crew, limit, cap):
    """Rows that this level takes, and the blocks of the requests it shows."""
    need, work, rest = groups
    used, blocks = 0, []
    if need:
        for row in window(need, d.picked, limit)[1]:
            on = row["pane_id"] == d.picked
            block = request(d, row, w, on, level, " ", cap) if on or level["two"] else None
            padded = level["pad"] if on else level["two"]
            used += len(block.rows)+padded if block else 1
            blocks.append((row, block, padded))
        used += 1+level["gap"]+(len(blocks) < len(need))
    if level["tail"]:
        return used+bool(work or rest), blocks
    if work:
        used += 1+level["air"]+min(len(work), level["work"])+level["gap"]
    if rest:
        used += 1+level["air"]+min(len(rest), level["rest"])
    return used+crew, blocks


def arrange(d, groups, w, room, crew, many):
    """The roomiest level that fits. A selected request is shown whole if the window allows it at
    all. Only then it is cut, and with that no longer answerable from here."""
    need, work, rest = groups
    asking = any(r["pane_id"] == d.picked for r in need)
    few = min(crew, many, 3)
    for cap in (None, 12, 9, 7, 5, 4) if asking else (None,):
        if cap is None and d.cramped:
            continue
        for level in LEVELS[:-1] if cap is None else LEVELS[2:-1]:
            lines = few if level in LEVELS[-3:] else min(crew, many)
            used, blocks = measure(d, groups, w, level, lines, len(need), cap)
            if used <= room:
                return level, lines, used, blocks
        while lines > 1 and used > room:
            lines -= 1
            used, blocks = measure(d, groups, w, level, lines, len(need), cap)
        for level in LEVELS[-2:] if asking else LEVELS[-2:-1]:
            for limit in range(len(need), 0, -1):
                used, blocks = measure(d, groups, w, level, lines, limit, cap)
                if used <= room:
                    return level, lines, used, blocks
    return level, lines, used, blocks


def sessions(c, d, x, y, w, bottom):
    """Requests, running and recent sessions. Returns the first free row."""
    groups = d.groups()
    need, work, rest = groups
    y = notices(c, d, x, y, w)
    if not any(groups):
        c.put(x, y, "没有匹配的会话" if d.query else "这一组现在是空的" if d.filtering() else "还没有会话", INK, bold=True)
        heading(c, d, x, y, w, "", None)
        c.put(x, y+2, "Esc 显示全部" if d.filtering() else "按 C、A 或 G 开一个助手，按 T 开终端", DIM)
        return y+3
    room = bottom-y
    picked = next((r for r in work+rest if r["pane_id"] == d.picked), None)
    crew = d.crew(picked) if picked else []
    many = 8 if c.h >= 36 else 4
    level, lines, used, blocks = arrange(d, groups, w, room, len(crew), many)
    spare = max(0, room-used)
    grow = min(spare, len(crew)-lines, many-lines) if len(crew) > lines else 0
    lines, spare = lines+grow, spare-grow
    works = min(len(work), level["work"])
    rests = min(len(rest), level["rest"])
    if not level["tail"]:
        grow = min(spare, len(work)-works)
        works, spare = works+grow, spare-grow
        grow = min(spare, len(rest)-rests)
        rests, spare = rests+grow, spare-grow
    if not level["gap"] and spare >= bool(need)+bool(work):
        level = level | dict(gap=1)

    if need:
        heading(c, d, x, y, w, GROUPS[0], len(need), 0)
        y += 1
        for row, block, padded in blocks:
            num = c.number(row["pane_id"])
            on = row["pane_id"] == d.picked
            if block:
                block.number(num)
                y = paint_block(c, block, x, y, on, padded, "pickrow:"+row["pane_id"])
            else:
                y = folded(c, d, row, x, y, w, num, on)
        if len(blocks) < len(need):
            c.put(x+9, y, f"还有 {len(need)-len(blocks)} 件，按 ↑↓ 查看", QUIET)
            c.hit(x, y, w, 1, "down")
            y += 1
        y += level["gap"]
    if level["tail"]:
        at = x
        for i, rows in enumerate((work, rest), 1):
            if rows:
                end = c.put(at, y, GROUPS[i], INK, bold=True)
                end = c.put(end+2, y, str(len(rows)), QUIET)
                c.hit(at, y, end-at, 1, f"lane:{i}")
                at = end+4
        return y+bool(work or rest)
    side = min(28, max([12]+[width(where(r, w < 96)) for r in work+rest]))
    side = min(side, w//4 if w < 96 else w*27//100)
    c.locations = same_titles(c, work+rest, w, side)
    if work:
        heading(c, d, x, y, w, GROUPS[1], len(work), 1)
        y += 1+level["air"]
        y = listed(c, d, work, x, y, w, works, side, crew, lines)
        y += level["gap"]
    if rest:
        text, count = headline(need, work, rest)
        heading(c, d, x, y, w, text, count, 2)
        y += 1+level["air"]
        y = listed(c, d, rest, x, y, w, rests, side, crew, lines)
    return y


def notices(c, d, x, y, w):
    """Answers that did not arrive, or perhaps did not. Each stays until it was read and put away."""
    rows = [o for o in d.outcomes if not d.beside(o)]
    most = 1 if c.h < 24 else 3
    top = y
    for o in rows[-most:]:
        end = c.put(x, y, "!", BAD, bold=True)
        end = c.put(end+1, y, fit(o["title"], max(10, w//4)), INK, bold=True)
        lines = fold(o["text"], w-(end-x)-12)
        for i, line in enumerate(lines[:2]):
            c.put(end+2, y+i, line if i == 0 or len(lines) == 2 else fit(" ".join(lines[1:]), w-(end-x)-12), BAD)
        way = "talk:" if o["id"] == "reply" else "go:"
        c.hit(x, y, w-10, min(2, len(lines)), way+o["pane"] if d.row(o["pane"]) else f"noted:{o['n']}")
        c.notes.append(o["n"])
        y += min(2, len(lines))
    if rows:
        c.key(x+w-6, top, "X", "收起", "noted")
        if len(rows) > most:
            c.put(x+2, y, f"还有 {len(rows)-most} 条", QUIET)
            y += 1
        y += c.h >= 24
    return y


def folded(c, d, row, x, y, w, num, on):
    """A request in a single row, for low windows."""
    pid, flow, note = row["pane_id"], row["flow"], d.outcome_of(row)
    bg = SEL if on else BG
    if on:
        c.soft(x, y, w)
        c.put(x+1, y, HERE, ACCENT, bg, True)
    c.hit(x, y, w, 1, "pickrow:"+pid)
    c.put(x+3, y, num, DIM, bg)
    c.put(x+6, y, (LATER if row["optional"] else "◆") if not flow else "✓" if flow["phase"] == "done" else RUNS,
          LAMP if not flow else INK if flow["phase"] == "done" else ACCENT, bg)
    names = 24 if w >= 96 else 22 if w >= 70 else max(14, w*2//5)
    c.put(x+9, y, row["title"], INK, bg, True, n=names)
    end = c.right(x+w-2, y, ago(row["since"], d.now), DIM, bg)
    at = x+11+names
    text = sent(flow) if flow else "! "+note["text"] if note else \
        read(seal(row["prompt"])).summary if row["prompt"] else unread_prompt(d, row)
    if not flow and not note and row["optional"]:
        at = c.put(at, y, GOES_ON, QUIET, bg)+2
    if not flow and not note and row["prompt"] and read(seal(row["prompt"])).warning:
        at = c.put(at, y, "⚠", LAMP, bg)+1
    c.put(at, y, text, BAD if note and not flow else DIM, bg, n=end-at-2)
    return y+1


def listed(c, d, rows, x, y, w, room, side, crew, lines):
    first, shown = window(rows, d.picked, room)
    more = len(rows)-len(shown)
    if more and room > 1:
        first, shown = window(rows, d.picked, room-1)
        more = len(rows)-len(shown)
    for row in shown:
        on = row["pane_id"] == d.picked
        session(c, d, row, x, y, w, on, side)
        y += 1
        if on and row["crew"]:
            c.crew_of = row["pane_id"]
        if on and crew:
            show, left = crew_rows(crew, lines)
            for one in show:
                worker(c, d, one, x, y, w, side)
                c.hit(x, y, w, 1, "go:"+row["pane_id"])
                y += 1
            if left:
                c.put(x+12, y, f"还有 {left} 个，按 ↵ 打开会话查看", QUIET)
                y += 1
    if more and room > 1:
        c.put(x+9, y, f"还有 {more} 个，按 ↑↓ 或 / 查找", QUIET)
        c.hit(x, y, w, 1, "find")
        y += 1
    return y


# ---------- start something new ----------

def quota(d):
    return d.manager.weekly()


def column(c, d, x, y, w, bottom):
    c.put(x, y, "新开", INK, bold=True)
    again = [k for k, kind in KEYS.items() if kind and d.in_place(kind)]
    c.right(x+w, y, "Shift 另开一个" if again else "", QUIET)
    y += 2
    for key, kind in KEYS.items():
        there = d.in_place(kind) if kind else []
        c.put(x, y, key.upper(), INK, bold=True)
        c.put(x+3, y, NAMES.get(kind, "终端"), DIM)
        c.hit(x, y, w, 1, "open:"+key)
        if there:
            at = c.right(x+w, y, "另开", DIM)
            c.hit(at-1, y, x+w-at+1, 1, "force:"+key)
            c.right(at-2, y, "回到已有的" if len(there) == 1 else f"{len(there)} 个里选", QUIET)
        y += 1
    roomy = bottom-y >= 21      # so that the folders and the usage below stay as they are
    y += roomy
    c.put(x, y, "P", INK, bold=True)
    c.put(x+3, y, ACCESS[d.access][0], DIM)
    c.hit(x, y, w, 1, "access")
    y += 1
    if roomy:
        c.put(x+3, y, ACCESS[d.access][1], QUIET, n=w-2)        # the narrowest column is one cell short of it
        c.hit(x, y, w, 1, "access")
        c.hinted = True
        y += 1
    y += 1
    c.put(x, y, "在哪里", INK, bold=True)
    c.key(x+w-6, y, "O", "浏览", "folders")
    y += 2
    accounts = quota(d)
    shown = sorted(accounts, key=lambda r: not r[0]["active"])[:max(3, min(5, bottom-y-9))]
    shorts = {(a["key"], name): d.manager.short(a, name, left) for a, name, left in shown if a["active"]}
    kept = 3+3+(2+len(shown)+sum(map(bool, shorts.values()))+1 if shown else 3)
    for i, (name, path) in enumerate(d.places()[:max(1, min(5, bottom-y-kept))]):
        here = str(path) == d.place()
        c.put(x, y, HERE if here else " ", ACCENT, bold=True)
        c.put(x+3, y, place_name(path, w-3), INK if here else DIM, bold=here)
        c.paths.append(path)
        c.hit(x, y, w, 1, f"place:{i}")
        y += 1
    y += 1
    c.put(x, y, "本周额度", INK, bold=True)
    c.hit(x, y, 8, 1, "refresh")
    c.key(x+w-15, y, "F", "刷新", "refresh")
    c.key(x+w-6, y, "U", "账号", "accounts")
    y += 2
    if not accounts:
        c.put(x, y, "正在刷新" if d.manager.refreshing else "还没有用量数据", QUIET)
        y += 1
    for a, name, left in shown:
        low = left is not None and left < LOW
        many = len(accounts) > 1
        if many and a["active"]:
            c.put(x, y, HERE, ACCENT, bold=True)
        end = c.put(x+2*many, y, name, INK if a["active"] else DIM)
        text = "待更新" if left is None else f"{left}%"
        at = c.right(x+w, y, d.manager.updated(a), QUIET)
        at = c.right(at-2, y, text, BAD if low else INK if left is not None else QUIET, bold=left is not None)
        meter(c, end+2, y, at-end-4, left)
        c.hit(x, y, w, 1, "usage:"+a["key"])
        y += 1
        if short := shorts.get((a["key"], name)):       # the week has plenty, and still nothing goes on
            hours, due = short
            end = c.put(x+2*many, y, "5 小时", DIM)
            c.put(end+2, y, resumes(due) if due else "", DIM)
            c.right(at+width(text), y, f"{hours}%", BAD, bold=True)
            c.hit(x, y, w, 1, "usage:"+a["key"])
            y += 1
    y += 1
    c.put(x, y, "手机", INK, bold=True)
    c.key(x+w-6, y, "M", "远控", "remote")
    y += 2
    phone = standing(d.link, d.connection)
    c.key(x, y, "I", fit(phone.long, w-3), "iphone", tone=LAMP if phone.warm else DIM)
    c.hit(x, y, w, 1, "iphone")
    return y+1


def strip(c, d, x, y, w, rows):
    """The right column of a wide window, folded into two or three rows."""
    wide = w >= 90
    gap = 3 if w >= 70 else 2
    at = c.put(x, y, "新开", INK, bold=True)+gap
    for key, kind in KEYS.items():
        name = NAMES.get(kind, "终端") if wide else SHORT[kind]
        there = bool(kind and d.in_place(kind))
        at = c.key(at, y, key.upper(), name, "open:"+key)
        if there:
            c.put(at+1, y, "+", INK, bold=True)
            c.hit(at, y, 3, 1, "force:"+key)
            at += 2
        at += gap
    access(c, d, at, y, x+w-at)
    phone = standing(d.link, d.connection)
    low = d.manager.low()
    gap = 1 if w < 66 else 2 if w < 85 else 3
    at = x if w < 85 else x+4+gap
    handset = "手机"+(phone.short if w >= 70 else "")
    room = x+w-at-18-4*gap-width(handset)  # O, U 账号, F, M 远控, I and the phone status
    hint = "刷新 " if room >= 35 and not d.manager.refreshing and not low else ""
    keep = min(width(place_name(d.place())), 10 if low else 18)
    summary = hint+d.manager.summary(room-keep-width(hint))
    if d.manager.refreshing and "正在刷新" not in summary:
        summary = d.manager.summary(room-4)
    place = place_name(d.place(), room-width(summary))
    for key, text, act in (("O", place, "folders"), ("U", "账号", "accounts"), ("F", summary, "refresh"),
                           ("M", "远控", "remote"), ("I", handset, "iphone")):
        tone = BAD if act == "refresh" and low else LAMP if act == "iphone" and phone.warm else DIM
        at = c.key(at, y+1, key, text, act, tone=tone)+gap


def footer(c, d, x, y, w):
    if d.renaming and not d.rename_target():
        # A name that is being typed is never cut off, or its letters would be taken for keys.
        at = c.put(x, y, "这个会话已经关闭", INK, bold=True)
        at = c.put(at+2, y, tail(d.draft, w-30), DIM, under=True)
        c.cursor = (at, y)
        at = c.right(x+w, y, "Esc 结束", DIM)
        c.hit(at, y, 8, 1, "esc")
        return
    if d.writing and not c.offers("send_write"):
        return unsent(c, d, x, y, w)
    if d.msg:
        c.put(x, y, d.msg, INK, bold=True, n=w-(17 if w >= 70 else 8))
    elif d.find:
        c.put(x, y, "/", INK, bold=True)
        done = "Tab 停在这里   " if d.query else ""
        at = c.put(x+2, y, tail(d.query, w-28-width(done)), INK, bold=True)
        c.cursor = (at, y)
        if not d.query:
            c.put(at+1, y, "找名称、目录或助手", QUIET)
        at = c.right(x+w, y, "↵ 打开   "+done+"Esc 取消", DIM)
        c.hit(at, y, 6, 1, "enter")
        if done:
            c.hit(at+9, y, 12, 1, "found")
        c.hit(at+9+width(done), y, 8, 1, "clear")
        return
    elif d.renaming:
        c.put(x, y, "输入新名称", DIM)
        at = c.right(x+w, y, "↵ 保存   Esc 取消", DIM)
        c.hit(at, y, 6, 1, "save")
        c.hit(at+9, y, 8, 1, "esc")
        return
    elif d.writing:
        return
    else:
        every = ("Esc", "显示全部", "clear") if d.filtering() else ("B", "只看需要你" if w >= 90 else "需要你", "alert")
        items = [("↑↓", "选择", "down"), ("↵", "打开", "enter"), ("空格", "看回答" if w >= 60 else "看", "talk"),
                 ("/", fit(d.query, 12) or "搜索", "find"), every,
                 ("V", "列表" if d.mode == "board" else "看板", "toggle"), ("R", "改名", "rename")]
        if w < 90:
            items = items[1:]
        if c.plan_offer:
            items.insert(0, ("L", "看计划", "plan"))
        gap = 3
        room = w-(17 if w >= 70 else 8)
        while gap > 1 and sum(width(a+b)+1+gap for a, b, _ in items) > room:
            gap -= 1
        for key, text, act in items:
            if x+width(key+text)+1 > c.w-(17 if w >= 70 else 8):
                break
            x = c.key(x, y, key, text, act)+gap
        x = c.w  # only the right end is left
    right = c.w-c.pad
    c.key(right-6, y, "?", "按键", "help")
    if w >= 70:
        c.key(right-15, y, ",", "设置", "settings")


# ---------- the board ----------

def board(c, d, x, y, w, bottom, main):
    groups = d.groups()
    gap = 3 if w >= 72 else 2
    size = (w-2*gap)//3
    c.columns = [[r["pane_id"] for r in g] for g in groups]
    if d.trouble:
        y = max(1, y)
        c.right(x+w, y-1, fit(d.trouble, w), QUIET)
        c.troubled = True
    y = notices(c, d, x, y, w)
    need = groups[0]
    picked = next((r for r in need if r["pane_id"] == d.picked), None)
    card = None
    if picked:
        spare = bottom-y-1-(len(need) > 1)
        # A narrow column can fit the buttons without leaving room to type between them.
        if size >= 30 and not d.cramped:
            card = request(d, picked, size, True, LEVELS[1], " ")
        if not card or len(card.rows)+1 > spare:
            # Above the columns the question gets the same reading width as in the list.
            full = None if d.cramped else request(d, picked, main, True, LEVELS[-1], " ")
            if full and len(full.rows) < bottom-y:
                full.number(c.number(d.picked))
                y = paint_block(c, full, x, y, True, 0, "pickrow:"+d.picked)
                y += bottom-y >= 5
                groups[0] = [r for r in need if r is not picked]
            else:
                card = request(d, picked, size, True, LEVELS[3], " ", max(4, spare-2))
    lowest = y
    order = {r["pane_id"]: i for i, r in enumerate(d.filtered())}
    numbers = []
    for i, rows in enumerate(groups):
        cx, cy = x+i*(size+gap), y
        heading(c, d, cx, cy, size, GROUPS[i], len(c.columns[i]), i)
        cy += 1
        if bottom-cy < (1 if i == 0 else 3):
            lowest = max(lowest, cy)
            continue
        if i == 0:
            cy = asked(c, d, rows, cx, cy, size, bottom, card)
            lowest = max(lowest, cy)
            continue
        cy += 1
        room = bottom-cy
        crew = {r["pane_id"]: d.crew(r) for r in rows if r["pane_id"] == d.picked}
        high = 4 if len(rows)*4-1 <= room else 3 if len(rows)*3 <= room else 2
        extra = max((min(len(v), 6) for v in crew.values()), default=0)
        extra = min(extra, max(0, room-high))
        fits = max(1, (room-extra+(high > 2))//high)
        first, shown = window(rows, d.picked, fits if fits >= len(rows) else max(1, fits-(room-extra-fits*high < 1)))
        for row in shown:
            pid = row["pane_id"]
            on = pid == d.picked
            bg = SEL if on else BG
            body = high-(high > 2)
            if on:
                c.soft(cx, cy, size)
                c.put(cx+1, cy, HERE, ACCENT, bg, True)
            c.hit(cx, cy, size, body, "go:"+pid)
            numbers.append((order[pid], pid, cx+2, cy, bg))
            c.put(cx+4, cy, MARKS[row.get("outcome") or row["state"]], hue(row), bg)
            if row["state"] == "working" and row["live"]:
                c.spin(cx+4, cy)
            when = timing(row, d.now) if size >= 34 else ""
            if d.renaming == pid and d.rename_target():
                at = c.put(cx+6, cy, tail(d.draft, size-9), INK, bg, True, under=True)
                c.cursor = (at, cy)
            else:
                c.put(cx+6, cy, row["title"], tone(row), bg, tone(row) == INK, n=size-9-width(when))
                c.right(cx+size-1, cy, when, QUIET, bg)
            line = ("新结果，" if row["unread"] and row["line"] else "")+row["line"]
            if body > 1:
                c.put(cx+6, cy+1, line or where(row, size < 40), DIM if line else QUIET, n=size-8)
                if line and row["kind"]:
                    c.hit(cx+6, cy+1, min(width(line), size-8), 1, "talk:"+pid)
            if body > 2 and line:
                c.put(cx+6, cy+2, where(row, size < 40), QUIET, n=size-8)
            cy += body
            if on and row["crew"]:
                c.crew_of = pid
            show, left = crew_rows(crew.get(pid) or [], extra)
            for one in show:
                worker_mark(c, cx+6, cy, one["state"])
                at = c.put(cx+8, cy, clean(one["name"]), INK, n=12)
                c.put(at+1, cy, clean(one.get("activity") or one.get("task") or ""), DIM, n=cx+size-1-at-1)
                cy += 1
            if left:
                c.put(cx+6, cy, f"还有 {left} 个", QUIET, n=size-7)
                cy += 1
            cy += high > 2
        if len(shown) < len(rows):
            c.put(cx+6, min(cy, bottom-1), f"还有 {len(rows)-len(shown)} 个", QUIET)
            cy += 1
        lowest = max(lowest, cy)
    for _, pid, nx, ny, bg in sorted(numbers):
        num = c.number(pid)
        c.put(nx, ny, num, QUIET, bg)
    return lowest


def asked(c, d, rows, x, y, w, bottom, card):
    """The column of requests. The selected one is whole or says that it is not."""
    blocks = [(r, card if r["pane_id"] == d.picked else request(d, r, w, False, LEVELS[1], " ")) for r in rows]
    at = next((k for k, (r, _) in enumerate(blocks) if r["pane_id"] == d.picked), None)
    room = bottom-y
    tall = [len(b.rows)+1 for _, b in blocks]
    start = 0
    while at is not None and start < at and sum(tall[start:at+1]) > room-1:
        start += 1
    for k, (row, block) in enumerate(blocks[start:], start):
        on = k == at
        if y+tall[k] > bottom:
            c.put(x+6, min(y, bottom-1), f"还有 {len(blocks)-k} 件", QUIET)
            c.hit(x, min(y, bottom-1), w, 1, "down")
            return min(y+1, bottom)
        block.number(c.number(row["pane_id"]))
        y = paint_block(c, block, x, y, on, 1, "pickrow:"+row["pane_id"])
    return y


# ---------- frame ----------

def home(c, d):
    W, H = c.w, c.h
    pad = 5 if W >= 132 else 3 if W >= 90 else 2
    total = min(W-2*pad, 190)
    x = c.pad = (W-total)//2
    low = H < 24
    foot = H-1 if low else H-2
    as_board = d.mode == "board" and W >= BOARD[0] and H >= BOARD[1]
    main = total
    if total >= 122 and H >= 27:
        right = min(44, max(32, total*24//100))
        apart = 8 if total >= 146 else 5
        main = total-right-apart
    wide = main < total and not as_board
    y = 0 if low else 1
    strip_at = foot-2
    end = foot-1 if wide else strip_at-(0 if low else 1)
    if wide:
        last = max(sessions(c, d, x, y, main, end), column(c, d, x+main+apart, y, right, end))
    elif as_board:
        last = board(c, d, x, y, total, end, main)
    else:
        last = sessions(c, d, x, y, total, end)
    if not wide:
        strip(c, d, x, strip_at, total, 2)
    footer(c, d, x, foot, total)
    # The sky takes what is left, never a row that somebody uses.
    free = end-last-(0 if low else 1)
    if free >= sky.LEAST and d.settings["sky"] == "on":
        h = min(sky.MOST, free)
        scene = d.sky.draw(W, h, (end-h)/H, end/H)
        if scene:
            c.sky = (0, end-h, W, h)
            c.pixels(0, end-h, scene)


def folder_browser(c, d):
    x, y, w = page(c, d, "打开目录")
    c.put(x, y, fit(place_name(d.folder), w, True), INK, bold=True)
    y += 1
    names = d.filtered_dirs()
    if d.find:
        c.put(x, y, "/", INK, bold=True)
        at = c.put(x+2, y, d.query, INK, bold=True, n=w-4)
        c.cursor = (at, y)
    else:
        c.put(x, y, "正在读取" if d.loading else f"{len(d.dirs)} 个子目录" if d.dirs else "没有子目录", QUIET)
        c.key(x+w-6, y, "/", "筛选", "find")
    y += 2
    low = c.h < 24
    strip_at = c.h-3 if low else c.h-4
    room = max(1, strip_at-y-(0 if low else 1))
    d.dline = max(0, min(d.dline, len(names)-1))
    d.scroll = max(0, min(d.dline, max(0, len(names)-room), max(d.scroll, d.dline-room+1)))
    for i, path in enumerate(names[d.scroll:d.scroll+room], d.scroll):
        on, row = d.dline == i, y+i-d.scroll
        bg = SEL if on else BG
        c.hit(x, row, w, 1, f"dir:{i}")
        if on:
            c.soft(x, row, w)
            c.put(x+1, row, HERE, ACCENT, bg, True)
        c.put(x+4, row, clean(path.name), INK if on else DIM, bg, on, n=w-6)
    if not names and d.query:
        c.put(x+4, y, "没有匹配的子目录", QUIET)
    at = c.put(x, strip_at, "在这里新开", INK, bold=True)+3
    for key, kind in KEYS.items():
        at = c.key(at, strip_at, key.upper(), NAMES.get(kind, "终端") if w >= 80 else SHORT[kind], "here:"+key)+3
    access(c, d, at, strip_at, x+w-at)
    hints(c, d, x, w, [("↑↓", "选择", "down"), ("↵", "进入", "enter"), ("←", "上一级", "parent"),
                       ("~", "主目录", "root"), ("O", "打开这个目录", "open_project")])


KEYLIST = (
    ("回答请求", (("Y", "批准，或选定当前选项"), ("N", "拒绝"), ("← →", "换一个选项。放宽权限的选项还要按 W 确认"),
              ("L", "看长计划，按 PgUp、PgDn 翻页，看完再回答"),
              ("↵", "打开会话，在里面看或回答"))),
    ("会话", (("↑ ↓  Tab", "选择"), ("↵  1–9", "打开"), ("空格", "看它的回答，在那里直接回复"), ("退格", "回到刚才的会话"), ("/", "搜索"), ("R", "改名"),
            ("B", "只看需要你的"), ("V", "看板与列表"), ("X", "收起没有送到的回答"))),
    ("新开", (("C  A  G", "Codex、Claude Code、Antigravity。这个目录里已有的会话会直接打开"),
            ("Shift+字母", "另开一个"), ("T", "终端"), ("O", "换一个目录"),
            ("P", "新会话完全放行，还是按需询问。已经开着的不变"))),
    ("其他", (("U", "账号与用量"), ("F", "刷新额度"), ("M", "远程控制"), ("I", "手机"), (",", "设置：壁纸、图标、新会话用什么模型"),
             ("D", "手机上切换单栏和双栏"), ("Q  Esc", "返回"))),
    ("在任何标签页", (("Ctrl+B  ↵", "回到首页"), ("Ctrl+B  Shift+C / A", "打开 Codex、Claude Code"),
                ("Ctrl+B  Ctrl+G", "打开 Antigravity"), ("Ctrl+B  Shift+M / U", "远程控制、账号与用量"),
                ("Ctrl+B  Shift+O / y", "打开这里显示的文件、拷贝它的路径"),
                ("Ctrl+B  v / -", "左右分屏、上下分屏"), ("Ctrl+B  q", "离开，会话继续运行"),
                ("⌘⇧H", "控制面板"), ("Ctrl+B  F", "Fugato Live，看 worker 在做什么"), ("Ctrl+B  ?", "Herdr 的全部按键"))),
)


def guide(c, d):
    x, y, w = page(c, d, "按键")
    split = 23 if w >= 50 else 14
    rows = []
    roomy = c.h >= sum(len(g)+2 for _, g in KEYLIST)+6
    for name, group in KEYLIST:
        if not d.answers and name == KEYLIST[0][0]:
            group = group[-1:]          # the session is the only place to answer
        if rows and roomy:
            rows.append(("", ""))
        rows.append((name, None))
        for key, text in group:
            if key == "退格" and (not d.previous or c.known.get(d.previous[0]) != d.previous):
                continue
            for i, line in enumerate(fold(text, w-split)):
                rows.append(("" if i else key, line))
    room = max(1, c.h-y-3)
    d.guide_row = max(0, min(d.guide_row, len(rows)-room))
    for i, (key, text) in enumerate(rows[d.guide_row:d.guide_row+room]):
        c.put(x if text is None else x+2, y+i, key, INK, bold=True, n=split-3 if text else w)
        if text:
            c.put(x+split, y+i, text, DIM, n=w-split)
    if room < len(rows):
        hints(c, d, x, w, [("↑↓", "滚动", "down"), ("Esc", "返回", "esc")])


def lift(c):
    """The wallpaper glows between two thirds and nine tenths of the window.
    Secondary text that stands directly on it gets a little brighter there."""
    for y, row in enumerate(c.cells):
        f = (y+.5)/c.h
        k = round(min(1, (f-.66)/.07, (.98-f)/.07), 2)
        if k <= 0:
            continue
        for x, (char, fg, bg, attrs) in enumerate(row):
            if bg is None and fg in (QUIET, DIM) and (not char or char not in "▀▄━"):
                row[x] = (char, mix(fg, "bfc2d5", k), None, attrs)
    if c.proof:             # the card is the same, only lighter
        x, y, w, h, _ = c.proof
        c.proof = x, y, w, h, [row[x:x+w] for row in c.cells[y:y+h]]


def layout(d, cols, rows):
    """The finished page. c.consent says what a deciding key would do on it, down to the option, and
    c.place where its card and its buttons are."""
    d.cramped, d.height = False, rows
    c = compose(d, cols, rows)
    if (c.ask or c.plan_part) and not intact(c):
        # Something stands on the card or it was cut. Then it is only shown, not answered.
        d.cramped = True
        c = compose(d, cols, rows)
        d.cramped = False
    wants = None if d.leaving else c.wants
    if c.ask and (c.ask["picks"] or c.offers("no") or d.writing) and not d.leaving:
        wants = d.mark(d.row(c.ask["pane"]))
    whole = intact(c)
    if c.wants and not whole:
        for spot in [h for h in c.hits if h[4] in DECIDES]:
            c.hits.remove(spot)
            x, y, w, *_ = spot
            c.fill(x, y, w, 1, BG)
            c.put(min(x, c.w-19), y, "显示不全，不能确认", DIM)
    if wants and whole:
        c.consent = wants
        c.place = (c.proof and c.proof[:4], *[h for h in c.hits if h[4] in DECIDES or h[4].startswith("pick:")])
    if c.says and not d.leaving:
        c.consent = c.says
    lift(c)
    return c


def simple(d, cols, rows):
    """A page without any art, for the case that the real one cannot be drawn."""
    c = Canvas(cols, rows)
    c.known = {row["pane_id"]: row.get("who") for row in d.rows}
    c.put(1, 0, "这一页现在画不出来，会话都还在", INK, bold=True)
    c.put(1, 1, "Esc 返回   数字键打开会话", DIM)
    for y, row in enumerate(d.rows[:max(0, rows-4)], 3):
        c.put(1, y, c.number(row["pane_id"]), INK, bold=True)
        c.put(4, y, str(row.get("title") or row.get("desk_title") or "会话"), DIM)
        c.hit(1, y, cols-2, 1, "go:"+row["pane_id"])
    return c


def compose(d, cols, rows):
    c = Canvas(cols, rows)
    c.previous = d.previous
    c.pad, c.troubled, c.proof, c.told, c.hinted = 1, False, None, False, False
    c.aim, c.known = d.aimed(), {row["pane_id"]: row["who"] for row in d.rows}
    if not d.s:
        c.put(1, 1, d.trouble or "正在连接 Herdr", DIM)
        return c
    if d.view == "plan":
        d.subpage.draw(c)
    elif mobile.phone_layout(c, d):
        mobile.render(c, d)
        if d.writing and not (d.view or c.offers("send_write")):
            c.told = True
            c.bar(1, max(0, c.h-2), cols-2, 1, CARD)
            unsent(c, d, 2, max(0, c.h-2), cols-4, CARD)
        if d.msg and not c.told:
            y = max(0, c.h-2)
            c.bar(1, y, cols-2, 1, CARD)
            c.put(2, y, fit(d.msg, cols-4), INK, CARD, True)
    elif d.subpage is not None:
        d.subpage.draw(c)
    elif d.view == "dirs":
        folder_browser(c, d)
    elif d.view == "help":
        guide(c, d)
    else:
        home(c, d)
    return c
