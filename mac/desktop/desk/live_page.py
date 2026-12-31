"""The page of Fugato Live: the workers of one conversation, and what the chosen one does.

Pure: from what `crew_live.Live` says and where the person is to a Canvas. It answers nothing and
starts nothing. A question of a worker waits for the main conversation, and says so.
"""
from bisect import bisect
import re

from paint import ACCENT, ADD, BAD, BG, BOLD, Canvas, DIM, HERE, INK, LAMP, MARKS, QUIET, RULE, SEL, fit, fold, width  # noqa: F401
import sky

KINDS = {"codex": "Codex", "claude": "Claude", "gemini": "Gemini"}
ANIMAL = {"codex": "codex", "claude": "claude", "gemini": "agy", "antigravity": "agy"}
HOSTS = {"codex": "Codex", "claude": "Claude", "agy": "Antigravity"}
ACTIVE = ("running", "waiting")
STATES = dict(running="在跑", waiting="等主对话回答", done="已交回", failed="没做完", stopped="已停止")
VERDICTS = dict(accepted="已验收", rework="退回重做", reassigned="已转交")
MODES = dict(ultra="ultra", pair="结对", duel="对练", roundtable="圆桌", review="评审")
CHECK = {"running": "●", "ok": "✓", "failed": "✗"}
BLOCK = 3               # rows of a worker with its animal
SEVERAL = 3             # quiet steps in a row that become one line
FEW = 4                 # rows for what has ended, while somebody is at work
LEAST = 44              # columns below which nothing is promised


def span(ms):
    s = max(0, int(ms))//1000
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s//60}m {s%60:02}s"
    return f"{s//3600}h {s%3600//60:02}m"


def count(n):
    if n is None:
        return ""
    return f"{n/1e6:.1f}M" if n >= 999_500 else f"{n/1000:.0f}k" if n >= 9_950 else f"{n/1000:.1f}k" if n >= 1000 else str(n)


class View:
    """Where the person is. Everything else comes from the records."""

    def __init__(self):
        self.chosen = None      # worker or room
        self.steered = False    # chosen by hand. Before that the page goes to whoever needs a look
        self.back = 0           # rows above the end. 0 follows
        self.beginning = None   # first row when the reader has gone all the way up
        self.anchor = None      # the last row in view, as (entry, row of it), while the person reads further up
        self.seen = None        # the last entry when the person left the end
        self.open = set()       # what is unfolded
        self.goal = False
        self.cleared = set()
        self.past = False       # all that have ended, not only the newest
        self.next_past = None   # first hidden result reached by the count
        self.outputs = {}       # (worker, entry) -> text
        self.frame = 0          # of the animals
        self.calm = False       # less motion
        self.reading = False    # the conversation of the chosen one is on its way
        self.problem = ""
        self.layout = None
        self.wrapped = {}

    def follow(self):
        self.back, self.seen, self.anchor = 0, None, None
        self.beginning = None


def result(one):
    return one["id"], one.get("round"), one.get("roundAt"), one.get("endedAt")


def listed(snapshot, view):
    """(at work, over), workers and rooms. Waiting first, then running; of what is over the newest first."""
    rank = dict(waiting=0, running=1, open=1, paused=2)
    everyone = [*snapshot["workers"], *(snapshot.get("rooms") or ())]
    # Those at work stay in the order of their start, so that nothing jumps under a finger.
    live = sorted((one for one in everyone if one.get("state") in rank),
                  key=lambda one: ("backend" not in one, rank[one["state"]], one.get("startedAt") or 0, one["id"]))
    past = sorted((one for one in everyone if one.get("state") not in rank
                   and one["id"] not in view.cleared and result(one) not in view.cleared),
                  key=lambda one: (-(one.get("endedAt") or one.get("startedAt") or 0), one["id"]))
    return live, past


def order(snapshot, view):
    return sum(listed(snapshot, view), [])


def pick(snapshot, view):
    """The one that is shown below. By itself it is whoever waits, else who has begun last."""
    live, past = listed(snapshot, view)
    ids = [one["id"] for one in live+past]
    if view.chosen in ids and (view.steered or view.back or view.goal):
        return view.chosen
    workers = [w["id"] for w in live if "backend" in w]
    if workers:
        if live[0]["state"] == "waiting":
            return workers[0]
        return view.chosen if view.chosen in workers else workers[-1]
    return view.chosen if view.chosen in ids else ids[0] if ids else None


# ---------- text with a little style ----------

MARK = re.compile(r"\*\*(?P<bold>[^*\n]+)\*\*|`(?P<code>[^`\n]+)`|\[(?P<name>[^\[\]\n]+)\]\((?P<to>[^)\s\[]+)\)")


def styled(text, tone):
    """[(plain, [(start, colour, bold)])] for each line of light Markdown."""
    out, fence = [], False
    for line in text.replace("\t", "    ").split("\n"):
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence:
            out.append((line, [(0, DIM, False)], True))
            continue
        head = re.match(r"#{1,4} +(.*)", line)
        line = re.sub(r"^(\s*)[-*] +", r"\1• ", head[1] if head else line)
        plain, marks, at = "", [(0, tone, bool(head))], 0
        for m in MARK.finditer(line):
            plain += line[at:m.start()]
            inside = m["bold"] or m["code"] or m["name"]
            marks.append((len(plain), ACCENT if m["code"] or m["to"] else INK if tone != QUIET else DIM, bool(m["bold"]) or bool(head)))
            plain += inside
            marks.append((len(plain), tone, bool(head)))
            at = m.end()
        out.append((plain+line[at:], marks, False))
    return out


class Line:
    """One row of the lower half: pieces from the left, one at the right, and what a click does."""
    __slots__ = ("pieces", "right", "act", "spin", "surface", "of")

    def __init__(self, *pieces, right=None, act=None, spin=False, surface=None):
        self.pieces, self.right, self.act, self.spin, self.surface = list(pieces), right, act, spin, surface
        self.of = None          # (entry, row of it)


def prose(text, w, tone=INK, indent=0, act=None):
    lines = []
    for plain, marks, code in styled(text, tone):
        starts = [m[0] for m in marks]
        at = 0
        bullet = re.match(r"\s*(?:• |\d{1,2}[.)] )", plain)
        hang = 0 if code or not bullet else width(bullet[0])
        rows = [fit(plain, w-indent)] if code else fold(plain, w-indent-hang) if hang else fold(plain, w-indent)
        for n, row in enumerate(rows or ("",)):
            found = plain.find(row, at) if row else at
            start = found if found >= 0 else at
            pieces, i = [(" "*(indent+(hang if n else 0)), None, False)], 0
            while i < len(row):
                k = bisect(starts, start+i)-1
                end = min(len(row), (starts[k+1]-start) if k+1 < len(starts) else len(row))
                end = max(end, i+1)
                pieces.append((row[i:end], marks[k][1], marks[k][2]))
                i = end
            at = start+len(row)
            lines.append(Line(*pieces, act=act))
    return lines


# ---------- the upper half ----------

def headline(c, snapshot, view, now):
    workers = snapshot["workers"]
    waits, runs = (sum(w["state"] == s for w in workers) for s in ("waiting", "running"))
    queued = sum(1 for w in workers if w["state"] == "running" and w.get("queued"))
    runs -= queued
    x = c.put(2, 0, "Fugato", INK, bold=True)+2
    if view.problem:
        c.put(x, 0, "读取失败，正在重试…", LAMP)
        return 1
    if waits:
        x = c.put(x, 0, f"{waits} 个在等", LAMP, bold=True)
        x = c.put(x, 0, "，" if runs or queued else "", DIM)
    if runs:
        x = c.put(x, 0, f"{runs} 个在跑", DIM)
    if queued:
        x = c.put(x, 0, ("，" if runs else "")+f"{queued} 个排队", DIM)
    if not waits and not runs and not queued:
        x = c.put(x, 0, f"{len(workers)} 个都停了" if workers else HOSTS.get(snapshot["host"], ""), DIM)
    right = "  ".join(filter(None, [count(snapshot.get("tokens")) and "↓ "+count(snapshot.get("tokens")), ""]))
    if right and x+width(right)+3 < c.w:
        c.right(c.w-2, 0, right.strip(), QUIET)
    return 1


PROOF = dict(passed=("✓", ADD), failed=("✗", BAD))


def goal(c, snapshot, view, y, compact=False):
    """What all of it is for, in one line, and how much of that is proved. All of it: purpose."""
    run = snapshot.get("run")
    if not run or not run.get("goal"):
        return y
    w, tests = c.w-4, run.get("criteria") or []
    total = tests if isinstance(tests, int) else len(tests)
    if isinstance(tests, int):
        tests = []
    passed, failed = (sum(t.get("state") == s for t in tests) for s in ("passed", "failed"))
    lines = fold(run["goal"].strip(), w)
    c.put(2, y, fit(lines[0].rstrip("，。、；：")+"……", w) if len(lines) > 1 else lines[0], INK)
    y += 1
    if compact:
        c.hit(0, y-1, c.w, 1, "goal")
        return y
    if tests:
        x = 2
        for t in tests[:max(1, (w-24)//2)]:
            x = c.put(x, y, *PROOF.get(t.get("state"), ("○", QUIET)))+1
        words = f"{passed}/{len(tests)} 条验收通过"+(f"，{failed} 条没过" if failed else "")
        c.put(x+1, y, words, DIM, n=c.w-x-3)
        y += 1
    elif total:
        c.put(2, y, f"{total} 条验收", DIM)
        y += 1
    c.hit(0, 1, c.w, y-1, "goal")
    return y


def purpose(run, w):
    """The goal and its criteria in full, in the place of the conversation."""
    out = prose(run["goal"].strip(), w)
    tests = run.get("criteria") or []
    for t in tests if isinstance(tests, list) else []:
        sign, tone = PROOF.get(t.get("state"), ("○", QUIET))
        rows = prose((t.get("text") or "").strip(), w-2, DIM if t.get("state") == "passed" else INK)
        for n, r in enumerate(rows):
            r.pieces.insert(0, (sign+" " if not n else "  ", tone, False))
        out += [Line(), *rows]
    for n, line in enumerate(out):
        line.of = "goal", n
    return out


def first(text):
    """The first line that says something, without its Markdown."""
    line = next((line for line in (text or "").split("\n") if line.strip()), "")
    return re.sub(r"^\s*(?:•|\d{1,2}[.)]|>)\s+", "", styled(line, INK)[0][0]).strip() if line and not line.lstrip().startswith("```") else line


def doing(w):
    """One line: what it asks, does or has said last."""
    q = w.get("question")
    q = q.get("text") if isinstance(q, dict) else q
    if w["state"] == "waiting":
        return "问主对话："+first(q), LAMP
    if w["state"] == "running":
        return ("排队，等别的先做完" if w.get("queued") else plain(first(w.get("activity")) or "还没有动静")), DIM
    word = VERDICTS.get(w.get("verdict")) or STATES.get(w["state"], w["state"])
    text = first(w.get("summary"))
    return word+("："+text if text else ""), BAD if w["state"] == "failed" else DIM


def lasted(w, now, room):
    start = w.get("roundAt") or w.get("startedAt")
    end = None if w["state"] in ACTIVE else w.get("endedAt")
    elapsed = span((end or now)-start) if start else ""
    moved = w.get("movedAt")
    if moved and w["state"] in ACTIVE and not w.get("queued"):
        age = now-moved*1000
        quiet = "静了 "+span(age) if age >= 10000 else "刚有动静"
        both = " · ".join(filter(None, (elapsed, quiet)))
        if width(both) <= room:
            return both
    return elapsed


def about(w):
    parts = [w.get("model"), w.get("effort"), "fast" if w.get("speed") == "fast" else None,
             f"第 {w['round']} 轮" if w.get("round", 1) > 1 else None,
             w["tokens"] and "↓ "+count(w["tokens"]) if w.get("tokens") else None]
    return " · ".join(p for p in parts if p)


def pose(w, view):
    if w["state"] == "running" and not w.get("queued"):
        return "look" if view.calm else ("a", "b")[view.frame % 2]
    return "look" if w["state"] == "waiting" else "rest"


def block(c, w, view, y, on, now):
    """A worker with its animal, three rows."""
    if on:
        c.fill(1, y, c.w-2, BLOCK, SEL)
    bg = SEL if on else BG
    animal = sky.beside(ANIMAL.get(w["backend"], "shell"), pose(w, view))
    if animal:
        ground = SEL if on else None
        c.pixels(3, y, [[p or ground for p in row] for row in animal])
    left = 11 if animal else 3
    time = c.right(c.w-3, y, lasted(w, now, c.w-left-12), QUIET, bg)
    x = c.put(left, y, w["name"], INK, bg, True, n=time-left-3)
    mark = dict(waiting=("!", LAMP), failed=("✗", BAD)).get(w["state"])
    if mark:
        x = c.put(x+1, y, *mark, bg, True)
    task = w.get("task") or w.get("role") or ""
    if task and task != w["name"]:
        c.put(x+2, y, task, DIM, bg, n=time-x-4)
    text, tone = doing(w)
    c.put(left, y+1, text, tone, bg, n=c.w-left-3)
    c.put(left, y+2, about(w), QUIET, bg, n=c.w-left-3)
    if on:
        c.put(1, y, HERE, ACCENT, bg, True)
    c.hit(0, y, c.w, BLOCK, "pick:"+w["id"])


def row(c, w, view, y, on, now):
    """One line for a worker that has ended, or when there is no room for its animal."""
    bg = SEL if on else BG
    if on:
        c.fill(1, y, c.w-2, 1, SEL)
        c.put(1, y, HERE, ACCENT, bg, True)
    mark = dict(running="●", waiting="!", done="✓", failed="✗").get(w["state"], "■")
    tone = dict(running=ACCENT, waiting=LAMP, failed=BAD).get(w["state"], QUIET)
    c.put(3, y, mark, tone, bg)
    if w["state"] == "running" and not w.get("queued"):
        c.spin(3, y)
    live = w["state"] in ACTIVE
    time = c.right(c.w-3, y, lasted(w, now, c.w-23), QUIET, bg)
    text, said = doing(w)
    if not live and w["state"] != "failed":
        # An agent of Claude Code has its task for a name. Then there is nothing to add to it.
        text, said = w["task"] if w.get("task") != w["name"] and w.get("task") else "", QUIET
    x = c.put(5, y, w["name"], INK if live or on else DIM, bg, live, n=min(14, time-7) if text else time-7)
    c.put(max(x+2, 15), y, text, said, bg, n=time-max(x+2, 15)-2)
    c.hit(0, y, c.w, 1, "pick:"+w["id"])


def table(c, r, y, on):
    bg = SEL if on else BG
    if on:
        c.fill(1, y, c.w-2, 1, SEL)
        c.put(1, y, HERE, ACCENT, bg, True)
    c.put(3, y, "◈", ACCENT if r.get("state") == "running" else QUIET, bg)
    end = c.right(c.w-3, y, f"{r.get('posts', 0)} 条", QUIET, bg)
    x = c.put(5, y, "圆桌", INK, bg, True)
    c.put(x+2, y, r.get("decision") and "结论："+r["decision"] or r.get("goal") or "", DIM, bg, n=end-x-4)
    c.hit(0, y, c.w, 1, "pick:"+r["id"])


def window(sizes, at, room):
    """(first, last) of the rows that are shown: the chosen one is among them, and the words for the others fit."""
    first = 0
    while True:
        left, last = room-bool(first), first
        while last < len(sizes) and left-sizes[last]-(last+1 < len(sizes)) >= 0:
            left -= sizes[last]
            last += 1
        if at < last or first >= at:
            return first, max(last, min(first+1, len(sizes)))
        first += 1


def roster(c, snapshot, view, y, bottom, now):
    """Animals for who is at work, as far as there is room. Of what has ended only the newest, one line each."""
    live, past = listed(snapshot, view)
    room = max(1, bottom-y)
    place = lambda some: next((i for i, one in enumerate(some) if one["id"] == view.chosen), None)
    # Keep the animals until the reader opens the results.
    reserve = min(room, len(live)*(1 if view.past else BLOCK+1))
    if place(past) is not None:
        reserve = min(reserve, max(0, room-2))
    most = room-reserve
    few = min(len(past), max(0, most-(room > 1 and len(past) > most)))
    if live and not view.past:
        few = min(few, FEW)
    count_past = len(past) > few and room > 1
    space = room-few-count_past
    big, rows = set(), len(live)
    for one in live:
        if view.past or "backend" not in one or rows+BLOCK > space:
            continue
        big.add(one["id"])
        rows += BLOCK
    if not live and past and "backend" in past[0] and len(past)+BLOCK <= room:
        big.add(past[0]["id"])

    def draw(one, y):
        on = one["id"] == view.chosen
        if "backend" not in one:
            table(c, one, y, on)
        elif one["id"] in big:
            block(c, one, view, y, on, now)
            return y+BLOCK+1
        else:
            row(c, one, view, y, on, now)
        return y+1

    sizes = [BLOCK+1 if one["id"] in big else 1 for one in live]
    if space < 3:
        first = max(0, (place(live) or 0)-space+1)
        last = first+space
    else:
        first, last = window(sizes, place(live) or 0, space)
    if first and space >= 3:
        c.put(5, y, f"上面还有 {first} 个", QUIET)
        y += 1
    for one in live[first:last]:
        y = draw(one, y)
    if last < len(live) and space >= 3:
        c.put(5, y, f"下面还有 {len(live)-last} 个", QUIET)
        y += 1
    first = max(0, min((place(past) or 0)-few+1, len(past)-few))
    if view.past and few:
        first = min((place(past) or 0)//few*few, len(past)-few)
    for one in past[first:first+few]:
        y = draw(one, y)
    view.next_past = None
    if count_past:
        after = first+few
        view.next_past = past[after if few and (view.past or not first) and after < len(past) else 0]["id"]
        failed = sum(one.get("state") in ("failed", "stopped") for one in past[:first]+past[after:])
        label = "个结果" if failed else "个做完的"
        x = c.put(5, y, ("还有 " if few else "")+f"{len(past)-few} {label}", QUIET)
        if failed:
            c.put(x, y, f"，{failed} 个没做完", BAD)
        c.hit(0, y, c.w, 1, "past")
        y += 1
    return y


# ---------- the lower half ----------

def program(text):
    word = re.sub(r"^(?:\S+=\S+ +|(?:env|time|nice|sudo) +)*", "", text.strip()).split(" ")[0]
    return word.rstrip(";&|").rsplit("/", 1)[-1] or text[:12]


TOOLS = dict(Bash="一条命令", bash="一条命令", exec_command="一条命令", shell="一条命令", run_command="一条命令",
             Read="读文件", read_file="读文件", view_file="读文件", Glob="找文件", find_by_name="找文件", LS="列目录", list_dir="列目录",
             list_directory="列目录", Grep="搜索", grep_search="搜索", codebase_search="搜索", Edit="改文件", MultiEdit="改文件", Write="写文件",
             WebFetch="打开网页", WebSearch="搜网页", web_search="搜网页", ToolSearch="找工具", Skill="用技能", TodoWrite="写计划",
             SendMessage="发消息")


def plain(text):
    """Some records only know the tool and not what it was told. Then its name, in words."""
    name = re.sub(r" → (?:completed|ok|success|succeeded|done)$", "", text.strip())
    return TOOLS.get(name.rsplit(".", 1)[-1], name) if re.fullmatch(r"[\w.-]+", name) else text


def quiet(e):
    """A step that went well and quickly. It says less than what it was for."""
    return e["kind"] in ("command", "tool") and e.get("state") == "ok" and (e.get("ms") or 0) < 10_000


def steps(run):
    """Several quiet steps in one line."""
    files, names = [], {}
    for e in run:
        text = plain(e["text"]) if e["kind"] == "tool" else program(e["text"])
        text = plain(text)
        if text.startswith("读取 "):
            files.append(text[3:])
        else:
            names[text] = names.get(text, 0)+1
    files = list(dict.fromkeys(files))
    read = [f"读了 {'、'.join(files[:3])}"+(f" 等 {len(files)} 个文件" if len(files) > 3 else "")] if files else []
    words = "、".join(read+[n+(f" ×{k}" if k > 1 else "") for n, k in names.items()])
    return f"{len(run)} 条命令：{words}" if all(e["kind"] == "command" for e in run) else f"{len(run)} 步：{words}"


def command(e, w, view, worker, now):
    text = " ".join(plain(e["text"]).split())
    first, _, rest = text.partition(" ")
    state = e.get("state")
    ms = e.get("ms") if e.get("ms") is not None else now-e["at"] if state == "running" and e.get("at") else None
    right = (f"退出 {e['exit']}" if state == "failed" and e.get("exit") is not None else "失败" if state == "failed" else "")
    right = " · ".join(filter(None, [right, span(ms) if ms is not None and (ms >= 1000 or state == "running") else ""]))
    tone = dict(running=ACCENT, failed=BAD).get(state, QUIET)
    room = w-3-(width(right)+2 if right else 0)
    shown = fit(text, room, True)
    cut = min(len(first), len(shown))
    lines = [Line((CHECK.get(state, "$") if state != "ok" else "$", tone, False), (" ", None, False), (shown[:cut], INK, False), (shown[cut:], DIM, False),
                  right=(right, BAD if state == "failed" else tone if state == "running" else QUIET) if right else None,
                  act="open:"+e["id"] if e.get("more") else None, spin=state == "running")]
    return lines


def output_lines(e, w, view, worker):
    lines = []
    state = e.get("state")
    output = view.outputs.get((worker, e["id"])) if e.get("more") else None
    if output is not None and (e["id"] in view.open or state == "failed"):
        rows = [r for r in output.rstrip("\n").split("\n") if r.strip() or e["id"] in view.open]
        most = 40 if e["id"] in view.open else 4
        if len(rows) > most:
            lines.append(Line((f"  … 前面还有 {len(rows)-most} 行", QUIET, False), act="open:"+e["id"]))
        lines += [Line(("  "+fit(r.replace("\t", "    "), w-2), QUIET, False), act="open:"+e["id"]) for r in rows[-most:]]
    return lines


class Rows:
    """Index the entries and wrap long messages in small pieces. Only the
    piece being drawn needs a Line for each row of a many-line message."""
    def __init__(self, w):
        self.w, self.rows, self.starts, self.ids = w, [], [], []
        self.last, self.piece = None, None

    def begin(self, ident):
        self.starts.append(len(self.rows))
        self.ids.append(ident)

    def append(self, line):
        self.rows.append(line)

    def __iadd__(self, lines):
        self.rows.extend(lines)
        return self

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, at):
        if isinstance(at, slice):
            return [self[i] for i in range(*at.indices(len(self)))]
        if at < 0:
            at += len(self)
        line = self.rows[at]
        if not isinstance(line, Line):
            first, text = line
            if self.last != first:
                self.piece = prose(text, self.w)
                self.last = first
            line = self.piece[at-first]
        entry = bisect(self.starts, at)-1
        line.of = self.ids[entry], at-self.starts[entry]
        return line

    def message(self, text, wrapped):
        if text.count("\n") < 64:
            self.rows.extend(prose(text, self.w))
            return
        if text not in wrapped:
            parts, fence = [], False
            raw = text.split("\n")
            for i in range(0, len(raw), 64):
                lines = raw[i:i+64]
                piece = ("```\n" if fence else "")+"\n".join(lines)
                fence ^= bool(sum(s.lstrip().startswith("```") for s in lines) % 2)
                parts.append((piece, len(prose(piece, self.w))))
            wrapped[text] = parts
        for piece, count in wrapped[text]:
            self.rows.extend([(len(self.rows), piece)]*count)


def entries(log, w, view, worker, now):
    """The conversation of a worker as rows."""
    clock = now//1000 if any(e.get("expiresAt") or e.get("state") == "running" and e.get("at") for e in log) else None
    key = worker, w, clock, frozenset(view.open), dict(view.outputs)
    if view.layout and view.layout[0] == key and view.layout[1] == log:
        return view.layout[2]
    if not view.layout or view.layout[0][:2] != key[:2]:
        view.wrapped = {}
    elif view.wrapped:
        here = {e["text"].strip() for e in log if e["kind"] in ("message", "report")}
        view.wrapped = {k: v for k, v in view.wrapped.items() if k in here}
    out = Rows(w)
    many = max((e.get("round") or 1 for e in log), default=1) > 1
    last, i, whole = None, 0, 0         # whole: up to here a row of steps was unfolded

    def gap():
        if out and out[-1].pieces and any(p[0].strip() for p in out[-1].pieces):
            out.append(Line())
    while i < len(log):
        e = log[i]
        kind = e["kind"]
        turn = e.get("round") or 1
        out.begin(e["id"])
        if many and turn != last:
            gap()
            out.append(Line((f"第 {turn} 轮", QUIET, True)))
        last = turn
        if kind == "tool" and not e.get("more") and e["text"].split(".")[-1].startswith("ask_parent"):
            i += 1              # the question stands there itself
            continue
        if i >= whole and quiet(e) and e["id"] not in view.open:
            j = i
            while j < len(log) and quiet(log[j]) and (log[j].get("round") or 1) == turn and log[j]["id"] not in view.open:
                j += 1
            if "run:"+e["id"] in view.open:
                whole = j
            elif j-i >= SEVERAL:
                sign = "$ " if all(one["kind"] == "command" for one in log[i:j]) else "◇ "
                out.append(Line((sign, QUIET, False), (fit(steps(log[i:j]), w-3), DIM, False), act="open:run:"+e["id"]))
                i = j
                continue
        if kind == "brief":
            gap()
            rows = prose(e["text"].strip(), w-2, DIM)
            most = len(rows) if e["id"] in view.open else 3
            out.append(Line(("主对话交代", QUIET, True), act="open:"+e["id"]))
            for r in rows[:most]:
                r.pieces.insert(0, ("▏ ", RULE, False))
                r.act = "open:"+e["id"]
                out.append(r)
            if len(rows) > most:
                out.append(Line(("▏ ", RULE, False), (f"还有 {len(rows)-most} 行", ACCENT, False), act="open:"+e["id"]))
            out.append(Line())
        elif kind == "message":
            gap()
            out.message(e["text"].strip(), view.wrapped)
            out.append(Line())
        elif kind == "command":
            out += command(e, w, view, worker, now)
        elif kind == "edit":
            for f in e.get("files") or [dict(path=e["text"])]:
                sums = [(f" +{f['add']}", ADD, False)] if f.get("add") else []
                sums += [(f" −{f['del']}", BAD, False)] if f.get("del") else []
                out.append(Line(("± ", QUIET, False), (fit(f["path"], w-2-sum(width(s[0]) for s in sums), True), INK, False), *sums,
                                act="open:"+e["id"] if e.get("more") else None))
        elif kind == "plan":
            gap()
            for step in e.get("steps") or [dict(text=t, state=None) for t in e["text"].split("\n") if t.strip()]:
                state = step.get("state")
                sign, tone = {"done": ("✓", QUIET), "running": ("●", ACCENT)}.get(state, ("○", QUIET))
                rows = prose(step["text"], w-2, QUIET if state == "done" else INK if state == "running" else DIM)
                for n, r in enumerate(rows):
                    r.pieces.insert(0, (sign+" " if not n else "  ", tone, False))
                out += rows
            out.append(Line())
        elif kind == "question":
            gap()
            left = (e["expiresAt"]-now)//60000 if e.get("expiresAt", 0) and e["expiresAt"] > now and e.get("state") in ("running", "pending", "open", "waiting") else None
            left = None if left is None else "快过期了" if left < 1 else f"还剩 {left} 分钟"
            out.append(Line(("◆ 问主对话", LAMP, True), right=(left, QUIET) if left else None))
            out += prose(e["text"].strip(), w, INK, 2)
            for n, option in enumerate(e.get("options") or (), 1):
                out += [Line(("  ", None, False), (f"{n}. ", QUIET, False), (fit(option, w-6), DIM, False))]
            out.append(Line())
        elif kind in ("answer", "steer"):
            rows = prose(e["text"].strip(), w-2, DIM)
            out.append(Line(("↳ ", LAMP if kind == "answer" else ACCENT, False), ("主对话回答" if kind == "answer" else "主对话补充", QUIET, True)))
            for r in rows:
                r.pieces.insert(0, ("  ", None, False))
            out += rows
            out.append(Line())
        elif kind == "report":
            gap()
            verdict = VERDICTS.get(e.get("verdict"))
            out.append(Line(("✓ 交回的报告" if e.get("state") != "failed" else "✗ 没做完", INK if e.get("state") != "failed" else BAD, True),
                            right=(verdict, ADD if e.get("verdict") == "accepted" else LAMP) if verdict else None))
            out.message(e["text"].strip(), view.wrapped)
            if e.get("verification"):
                out += prose("它说验证过："+"\n".join(e["verification"]), w, DIM)
            out.append(Line())
        elif kind == "tool":
            state = e.get("state")
            out.append(Line((CHECK.get(state, "◇") if state in ("running", "failed") else "◇", dict(running=ACCENT, failed=BAD).get(state, QUIET), False),
                            (" ", None, False), (fit(" ".join(plain(e["text"]).split()), w-2), DIM, False), act="open:"+e["id"] if e.get("more") else None,
                            spin=state == "running"))
        else:
            out.append(Line((fit(e["text"], w), QUIET, False)))
        if kind in ("command", "tool", "edit") and e.get("more"):
            out += output_lines(e, w, view, worker)
        i += 1
    while out and not any(p[0].strip() for p in out[-1].pieces):
        out.rows.pop()
    view.layout = key, [e.copy() for e in log], out
    return out


def posts(room, log, w):
    out, before = [], 0
    kinds = dict(proposal="提议", objection="反对", support="赞成", question="提问", answer="回答", decision="结论", evidence="证据")
    for p in log:
        if out:
            out.append(Line())
        kind = kinds.get(p.get("kind"), p.get("kind") or "")
        tone = {"decision": ADD, "objection": BAD, "question": LAMP}.get(p.get("kind"), ACCENT)
        to = f"  → #{p['parent']}" if p.get("parent") else ""
        out.append(Line((f"#{p['number']} ", QUIET, False), (p["name"], INK, True), ("  "+kind, tone, False), (to, QUIET, False)))
        out += prose(p["text"].strip(), w-2, INK if p.get("kind") == "decision" else DIM, 2)
        for n, line in enumerate(out[before:]):
            line.of = p["number"], n
        before = len(out)
    return out


def locate(lines, anchor):
    """Where the row is that was at the lower edge. When its entry was folded, the nearest one of it."""
    if isinstance(lines, Rows):
        if anchor[0] not in lines.ids:
            return None
        i = lines.ids.index(anchor[0])
        end = lines.starts[i+1] if i+1 < len(lines.ids) else len(lines)
        return min(lines.starts[i]+anchor[1], end-1) if end > lines.starts[i] else None
    best = None
    for i, line in enumerate(lines):
        if line.of and line.of[0] == anchor[0] and (best is None or line.of[1] <= anchor[1]):
            best = i
    return best


def title(c, snapshot, view, y, now):
    """Who it is. Two rows that stay when the conversation below is scrolled."""
    c.put(1, y, "─"*(c.w-2), RULE)
    if view.goal:
        tests = snapshot["run"].get("criteria") or []
        total = tests if isinstance(tests, int) else len(tests)
        c.put(2, y+1, "目标"+(f"和 {total} 条验收" if total else ""), INK, bold=True)
        return y+2
    w = next((x for x in snapshot["workers"] if x["id"] == view.chosen), None)
    if not w:
        r = next((x for x in snapshot.get("rooms", ()) if x["id"] == view.chosen), None)
        if r:
            c.put(2, y+1, fit(r.get("goal") or "圆桌", c.w-4), INK, bold=True)
            seats = "、".join(s["name"] for s in r.get("seats") or ())
            c.put(2, y+2, fit(seats, c.w-4), QUIET)
        return y+3
    state = VERDICTS.get(w.get("verdict")) if w["state"] == "done" else None
    word = state or ("排队" if w.get("queued") else STATES.get(w["state"], w["state"]))
    tone = dict(waiting=LAMP, failed=BAD, running=ACCENT).get(w["state"], ADD if w.get("verdict") == "accepted" else DIM)
    end = c.right(c.w-2, y+1, word, tone, bold=w["state"] in ACTIVE)
    x = c.put(2, y+1, w["name"], INK, bold=True, n=end-6)
    facts = [KINDS.get(w["backend"], w["backend"]), w.get("role"), {"read-only": "只读", "workspace-write": "可改文件", "danger-full-access": "不受限"}.get(w.get("sandbox"), w.get("sandbox")), w.get("folder")]
    c.put(x+2, y+1, " · ".join(f for f in facts if f), QUIET, n=end-x-4)
    files = w.get("files") or []
    add, gone = (sum(f.get(k) or 0 for f in files) for k in ("add", "del"))
    scope = "累计" if w.get("cumulative") else ""
    command = scope+f"跑了 {w['commands']} 条命令" if w.get("commands") else None
    sums = [scope+f"改了 {len(files)} 个文件" if files else None, command or ("命令没有记录" if w["state"] not in ACTIVE else None),
            f"{w['failedCommands']} 条失败" if w.get("failedCommands") else None,
            f"{w['unresolvedCommands']} 条没有结果" if w.get("unresolvedCommands") else None]
    x = c.put(2, y+2, "，".join(s for s in sums if s) or (w.get("task") or ""), DIM, n=c.w-4)
    if add or gone:
        x = c.put(x+2, y+2, f"+{add}", ADD)
        c.put(x+1, y+2, f"−{gone}", BAD)
    return y+3


def keys(c, snapshot, view, y, behind):
    c.put(1, y, "─"*(c.w-2), RULE)
    x = 2
    ended = listed(snapshot, view)[1]
    items = [("↑↓", "选", "next"), ("空格", "往下", "page"), ("e", "全展开" if not view.open else "收起", "all")]
    if ended:
        unfinished = sum(one.get("state") in ("failed", "stopped") for one in ended)
        items.append(("c", "隐藏已结束的"+(f"（含 {unfinished} 个没做完）" if unfinished else ""), "clear"))
    items += [("g", "目标", "goal")] if (snapshot.get("run") or {}).get("goal") else []
    if view.goal:
        items, behind = [("g", "收起目标", "goal"), ("空格", "往下", "page")], 0
    items += [("q", "关闭", "quit")]
    if behind:
        end = c.put(2, y+1, "↓ ", ACCENT, bold=True)
        end = c.put(end, y+1, f"{behind} 条新的，回到最新" if behind > 0 else "回到最新", ACCENT)
        c.hit(2, y+1, end-2, 1, "end")
        x = end+3
        items = items[-1:]
    # Keep the way out and, when it fits, what clearing the list would hide.
    gap = 3
    size = lambda some: sum(width(k)+1+width(t)+gap for k, t, _ in some)-gap
    while len(items) > 1 and x+size(items) > c.w-2:
        if items[-2][2] == "clear" and gap > 1:
            gap = 1
        else:
            keep = len(items) > 2 and items[-2][2] == "clear" and x+size(items[-2:]) <= c.w-2
            items.pop(-3 if keep else -2)
    for key, label, act in items:
        x = c.key(x, y+1, key, label, act)+gap


def compose(snapshot, log, view, w, h, now, *, picked=False):
    """The whole page. `log`: entries of the chosen worker, or posts of the chosen room."""
    c = Canvas(w, h)
    if w < 20 or h < 8:
        c.put(1, 0, "太窄了", DIM)
        return c
    if not picked:
        view.chosen = pick(snapshot, view)
    view.goal = view.goal and bool((snapshot.get("run") or {}).get("goal"))
    y = headline(c, snapshot, view, now)
    compact = h < 20
    y = goal(c, snapshot, view, y, compact)
    if not view.goal and not snapshot["workers"] and not snapshot.get("rooms"):
        nobody(c, snapshot, y)
        return c
    y += not compact
    if not view.goal and not order(snapshot, view):
        c.put(2, y, "已结束的都隐藏了", QUIET)
        keys(c, snapshot, view, h-2, 0)
        return c
    # The list takes what it needs, but never more than half: the lower part is what one came for.
    bottom = h-2
    if compact:
        # Keep the selected row, a divider and four lines of the answer.
        y = roster(c, snapshot, view, y, min(bottom-5, h//2), now)
        c.put(1, y, "─"*(w-2), RULE)
        top = y+1
    else:
        y = roster(c, snapshot, view, y, min(h-10, max(y+BLOCK+1, h*48//100)), now)
        top = title(c, snapshot, view, y, now)+1
    room = next((r for r in snapshot.get("rooms") or () if r["id"] == view.chosen), None)
    # Of the one that was chosen before, for one picture.
    log = [e for e in log if ("number" if room else "id") in e]
    lines = purpose(snapshot["run"], w-4) if view.goal else posts(room, log, w-4) if room else entries(log, w-4, view, view.chosen, now)
    space = max(1, bottom-top)
    if view.back and view.anchor and view.beginning and (first := locate(lines, view.beginning)) is not None:
        view.back = len(lines)-space-first
    elif view.back and view.anchor and (at := locate(lines, view.anchor)) is not None:
        view.back = len(lines)-1-at         # what is read stays where it is, whatever comes below it
    view.back = max(0, min(view.back, len(lines)-space))
    view.beginning = lines[0].of if view.back and view.back == len(lines)-space else None
    end = len(lines)-view.back
    view.anchor = lines[end-1].of if view.back else None
    if not lines and not view.reading:
        c.put(2, top, "还没有动静。", QUIET)
    for i, line in enumerate(lines[max(0, end-space):end]):
        x, at = 2, top+i
        for text, tone, bold in line.pieces:
            x = c.put(x, at, text, tone or INK, bold=bold, n=w-2-x) if text else x
        if line.right:
            c.right(w-2, at, *line.right)
        if line.spin:
            c.spin(2, at)
        if line.act:
            c.hit(2, at, w-4, 1, line.act)
    behind = 0
    if view.back:
        ids = [e["id"] for e in log] if not room else [p["number"] for p in log]
        behind = len(ids)-1-ids.index(view.seen) if view.seen in ids else 0
        behind = behind or -1
    keys(c, snapshot, view, h-2, behind)
    return c


def sorry(w, h):
    c = Canvas(w, h)
    c.put(1, 0, "这一页暂时画不出来，有新动静时再试。", DIM, n=max(0, w-2))
    c.put(1, 1, "q 关闭", QUIET, n=max(0, w-2)) if h > 1 else None
    return c


def nobody(c, snapshot, y):
    """Nobody has been sent out yet, or it is not known yet."""
    if snapshot.get("reading"):
        c.put(2, y+1, "正在读取…", QUIET)
        c.key(2, c.h-1, "q", "关闭", "quit")
        return
    animals = [sky.beside(kind, "rest") for kind in ("codex", "claude", "agy")]
    x, top = max(2, (c.w-26)//2), max(y+2, c.h//2-4)
    if all(animals):
        for i, animal in enumerate(animals):
            left = x+i*9
            c.pixels(left, top, [row[:max(0, c.w-left)] for row in animal])
    text = "还没有派出子 agent"
    c.put(max(2, (c.w-width(text))//2), top+5, text, INK)
    text = "主对话一派活，这里就会出现"
    c.put(max(2, (c.w-width(text))//2), top+6, text, QUIET)
    c.key(2, c.h-1, "q", "关闭", "quit")
