"""Cell grid of the home: colours, widths, hit regions and the difference painter.

Every cell holds one colour pair. A wide character owns two cells, the second
one is empty. Text on the native background never sets a background colour, so
Ghostty's wallpaper keeps showing through it.
"""
from functools import lru_cache
import sys

from glyphs import GAP, ON as MORE, clusters, exact, faithful, fit, fold, width  # noqa: F401  used by every page through this module

# Roles of docs/design/mac-look.md. BG stands for the terminal's own background
# and is never sent. Warm colours only mark what waits for the user.
BG = "1b1c30"
INK, DIM, QUIET = "f1f1f7", "b0b3c8", "989cb6"
ACCENT = "b1baff"     # running, chosen
SEL = "2d3154"        # the row where you are. The only surface
CARD = "25273c"       # fields, buttons that cannot be pressed
PICK = "3f4369"       # the option chosen in a request
LAMP = "ffc673"       # the diamond
FILL, ON = "ffbe5c", "2a1900"
RULE = "3b3e5c"
BAD, ADD = "ff9a92", "86d6a6"

# Names used by the narrow phone layout. Assistants carry no colour of their own.
BLUE = MINT = INK
LILAC = DIM
PEACH, GOLD = BAD, LAMP
FAINT = QUIET
TONES = {"codex": INK, "claude": INK, "agy": INK, "": INK}
TINT = dict.fromkeys(TONES, CARD)
# All in the user's font, so that they have one size and one height.
MARKS = dict(needs_you="◆", working="●", done="✓", idle="○", stopped="■", shell="›")
HUES = dict(needs_you=LAMP, working=ACCENT, done=INK, idle=DIM, stopped=DIM, shell=DIM)
MARKS.update(failed="✗", limit="✗")
HUES.update(failed=BAD, limit=BAD)
HERE = "❯"            # where you are, as in Claude Code
BREATH = (0, .24, .48, .24)     # how far a running mark steps back, one after the other
ROUND = "\ue0b6\ue0b4"    # the ends of a surface, half circles. The only Nerd Font signs here

ESC = "\033["
BOLD, UNDER = 1, 2
BLANK = (" ", None, None, 0)


@lru_cache(4096)
def rgb(c):
    return ";".join(str(int(c[i:i+2], 16)) for i in (0, 2, 4))


@lru_cache(65536)
def mix(a, b, t):
    t = min(1, max(0, t))
    return "".join(f"{round(int(a[i:i+2], 16)*(1-t)+int(b[i:i+2], 16)*t):02x}" for i in (0, 2, 4))


@lru_cache(8192)
def style(fg, bg, attrs=0):
    codes = ["0"]
    if attrs & BOLD:
        codes.append("1")
    if attrs & UNDER:
        codes.append("4")
    if fg:
        codes.append("38;2;"+rgb(fg))
    # The native background is a separate attribute. Sending its RGB value
    # would paint an opaque tile over the wallpaper.
    codes.append("48;2;"+rgb(bg) if bg else "49")
    return ESC+";".join(codes)+"m"


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.cells = [[BLANK]*w for _ in range(h)]
        self.hits = []
        self.numbers = []
        self.spins = []       # cells of the running marks. Nothing else ever changes by itself
        self.columns = None   # board: pane ids per column
        self.ask = None       # the request that is spelled out on screen, with its options
        self.plan_offer = None  # a complete plan too long for its card
        self.plan_part = None   # which rows of it this frame carries
        self.wants = None     # what a page asks to have confirmed
        self.says = None      # who gets what is written on this page
        self.claims = []      # (x, y, text, part): what has to be read there before a decision
        self.need = None      # part -> its text, as it was sent
        self.consent = None   # what Y or a confirming key would decide, for the gate
        self.place = ()       # where the card and its buttons are
        self.notes = []       # the failed answers that can be read here
        self.crew_of = None   # the session whose workers are listed
        self.aim = None       # the selected session and its conversation
        self.known = {}       # pane id -> the same for every session
        self.previous = None
        self.paths = []
        self.notice = False   # a request is announced here that looks like the one before
        self.whose = None     # who asks, and which appearance of the request
        self.face = None      # what of that a user can see
        self.cursor = None    # where text is being typed
        self.sky = None

    def number(self, pid):
        self.numbers.append(pid)
        return str(len(self.numbers)) if len(self.numbers) <= 9 else " "

    def _set(self, y, x, cell):
        row = self.cells[y]
        if not row[x][0]:                       # right half of a wide character
            row[x-1] = (" ", None, row[x-1][2], 0)
        after = x+1
        if after < self.w and not row[after][0]:
            row[after] = (" ", None, row[after][2], 0)
        row[x] = cell

    def put(self, x, y, s, fg=INK, bg=BG, bold=False, n=None, middle=False, under=False):
        """Write text and return the column behind it."""
        if not (0 <= y < self.h and 0 <= x < self.w):
            return x
        text = fit(s, min(self.w-x, n if n is not None else self.w), middle)
        attrs = (BOLD if bold else 0) | (UNDER if under else 0)
        ground = None if bg == BG else bg
        row = self.cells[y]
        for c, k in clusters(text):
            if c == " " and not attrs & UNDER:
                self._set(y, x, (" ", None, ground, 0) if ground else BLANK)
            else:
                self._set(y, x, (c, fg, ground, attrs))
                if k == 2:
                    self._set(y, x+1, BLANK)
                    row[x] = (c, fg, ground, attrs)
                    row[x+1] = ("", fg, ground, attrs)
            x += k
        return x

    def right(self, x, y, s, fg=DIM, bg=BG, bold=False):
        """Write text that ends before column x. Return where it starts."""
        start = x-width(s)
        self.put(start, y, s, fg, bg, bold)
        return start

    def fill(self, x, y, w, h, bg):
        for row in range(max(0, y), min(self.h, y+h)):
            self.put(x, row, " "*max(0, min(w, self.w-x)), INK, bg)

    def bar(self, x, y, w, h, bg, act=None):
        self.fill(x, y, w, h, bg)
        if act:
            self.hit(x, y, w, h, act)

    def soft(self, x, y, w, bg=SEL):
        """A surface with round ends. It is one row high, because nothing higher can be round in a
        terminal. Text keeps one cell away from both ends."""
        self.fill(x, y, w, 1, bg)
        if w > 2:
            self.ends(x, y, w, bg)

    def ends(self, x, y, w, bg, under=BG):
        self.end(x, y, ROUND[0], bg, under)
        self.end(x+w-1, y, ROUND[1], bg, under)

    def end(self, x, y, sign, bg, under=BG):
        if 0 <= y < self.h and 0 <= x < self.w:
            self._set(y, x, (sign, bg, None if under == BG else under, 0))

    def hit(self, x, y, w, h, act):
        """What a click does here. Only cells of this window count."""
        left, top = max(0, x), max(0, y)
        w, h = min(self.w, x+w)-left, min(self.h, y+h)-top
        if w > 0 and h > 0:
            self.hits.append((left, top, w, h, act))

    def offers(self, act):
        return any(a == act for *_, a in self.hits)

    def button(self, x, y, text, act, fg=INK, bg=CARD, soft=False):
        end = self.put(x, y, text, fg, bg, True)
        if soft:
            self.ends(x, y, end-x, bg)
        if 0 <= y < self.h:
            self.hit(x, y, end-x, 1, act)
        return end

    def key(self, x, y, key, label, act, bg=BG, tone=DIM):
        """A key and what it does. The whole phrase can be clicked."""
        end = self.put(x, y, key, INK, bg, True)
        if label:
            end = self.put(end+1, y, label, tone, bg)
        self.hit(x, y, end-x, 1, act)
        return end

    def click(self, x, y):
        return next((act for l, t, w, h, act in reversed(self.hits)
                     if l <= x < l+w and t <= y < t+h), None)

    def pixels(self, x, y, grid):
        """Two pixels per cell. None leaves the terminal's own background."""
        for dy in range(len(grid)//2):
            if not 0 <= y+dy < self.h:
                continue
            row = self.cells[y+dy]
            for dx, (upper, lower) in enumerate(zip(grid[dy*2], grid[dy*2+1])):
                if upper is None and lower is None:
                    continue
                if upper == lower:
                    cell = (" ", None, upper, 0)
                elif upper is None:
                    cell = ("▄", lower, None, 0)
                else:
                    cell = ("▀", upper, lower, 0)
                row[x+dx] = cell

    def spell(self, x, y, w, text, part, fg=INK, bg=BG, bold=False, most=None):
        """Write one line of text in w cells so that it can be read character by character, and claim it.
        Returns the rows it takes. With more than most rows nothing is written."""
        lines = exact(text, w)
        if most is not None and len(lines) > most:
            return len(lines)
        for i, (line, more) in enumerate(lines):
            end = self.put(x, y+i, line, fg, bg, bold)
            if more:
                self.put(end, y+i, MORE, DIM, bg)
            self.claims.append((x, y+i, line, part))
        return len(lines)

    def legible(self):
        """Whether all that is needed stands on this page, character by character and with every blank."""
        if not self.need or not all(map(faithful, self.need.values())):
            return False
        got = {}
        for x, y, text, part in self.claims:
            if not (0 <= y < self.h and 0 <= x) or \
                    "".join(cell[0] for cell in self.cells[y][x:x+width(text)]) != text:
                return False
            got[part] = got.get(part, "")+text
        return {part: text.replace(GAP, " ") for part, text in got.items()} == self.need

    def spin(self, x, y):
        if 0 <= x < self.w and 0 <= y < self.h:
            self.spins.append((x, y))

    def turn(self, frame):
        """The same frame with its running marks a breath later. Nothing is laid out again."""
        page = Canvas(0, 0)
        page.__dict__.update(self.__dict__)
        page.cells = list(self.cells)
        for y in {y for _, y in self.spins}:
            page.cells[y] = list(self.cells[y])
        for x, y in self.spins:
            char, fg, bg, attrs = page.cells[y][x]
            if char == MARKS["working"]:
                page.cells[y][x] = (char, mix(fg, bg or BG, BREATH[frame % 4]), bg, attrs)
        return page

    def text(self):
        return ["".join(c[0] for c in row) for row in self.cells]

    def paint(self, old, out=None):
        """Send only the cells that differ from the last frame."""
        same = old is not None and (old.w, old.h) == (self.w, self.h)
        spans = [] if same else [ESC+"0;49m"+ESC+"2J"]
        for y, row in enumerate(self.cells):
            # A new frame writes every cell. Herdr reports cells that were never
            # written in the style of the text before them.
            before = old.cells[y] if same else [None]*self.w
            if before == row:
                continue
            x = 0
            while x < self.w:
                if before[x] == row[x]:
                    x += 1
                    continue
                start = end = x
                if not row[start][0]:
                    start -= 1
                # Join changes that lie close together. A cursor move costs
                # about as much as eight unchanged cells.
                while x < self.w and x-end < 8:
                    if before[x] != row[x]:
                        end = x
                    x += 1
                end += 1
                if end < self.w and not row[end][0]:
                    end += 1
                x = end
                pen = None
                run = [f"{ESC}{y+1};{start+1}H"]
                for char, fg, bg, attrs in row[start:end]:
                    if (fg, bg, attrs) != pen:
                        pen = (fg, bg, attrs)
                        run.append(style(*pen))
                    run.append(char)
                spans.append("".join(run))
        cursor = old.cursor if same else None
        if spans or cursor != self.cursor or not same:
            tail = ESC+"0;49m"
            if self.cursor:
                tail += f"{ESC}{self.cursor[1]+1};{self.cursor[0]+1}H{ESC}?25h"
            elif cursor or not same:
                tail += ESC+"?25l"
            data = ESC+"?2026h"+"".join(spans)+tail+ESC+"?2026l"
            (out or sys.stdout).write(data)
            (out or sys.stdout).flush()
            return len(data)
        return 0
