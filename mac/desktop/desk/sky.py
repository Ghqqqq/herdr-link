"""The strip of sky below the sessions. Rules: docs/design/final.md.

Sunset: something waits for the user. Blue: work is running. Night: all quiet.
The scene is only looked at. It takes no clicks and never covers text. Its
upper edge and its ground are the terminal's own background.
"""
from functools import lru_cache
import json
import math
from pathlib import Path
import re

from paint import BG, mix

LEAST, MOST = 6, 12
# The native background with the wallpaper behind it, from the top of the window
# to the bottom. Only used to let the edges run out, so a guess is enough.
# For the wallpapers of look.py, at the strength that they were made for.
MADE = .34
BEHIND = dict(
    night=((0, "171930"), (.2, "191b34"), (.4, "1a1c38"), (.55, "1d1f3d"), (.63, "202242"), (.7, "242747"), (.75, "27294a"),
           (.8, "2a2c4d"), (.85, "242646"), (.9, "1e203e"), (.95, "1a1d38"), (1, "16172c")),
    dusk=((0, "1a1930"), (.2, "1c1b35"), (.4, "211d39"), (.55, "28203d"), (.63, "2e233f"), (.7, "342640"), (.75, "372840"),
          (.8, "342840"), (.85, "28223c"), (.9, "211e37"), (.95, "1d1b33"), (1, "17172c")),
    dawn=((0, "171c33"), (.2, "181f37"), (.4, "1a243b"), (.55, "1d283f"), (.63, "202a41"), (.7, "252d43"), (.75, "272e44"),
          (.8, "282e44"), (.85, "20293e"), (.9, "1b2436"), (.95, "192132"), (1, "161b2a")))
SUN = (0, .62, .86, 1)

_here = Path(__file__).resolve()


def colour(c):
    if not re.fullmatch(r"#[0-9a-f]{6}", c):
        raise ValueError(c)
    return c[1:]


def load(places):
    """The drawings, or nothing. Without them the home simply has no sky."""
    for path in places:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            sprites = {k: {pose: rows for pose, rows in v.items() if rows} for k, v in data["sprites"].items()}
            inks = {k: colour(v) for k, v in data["inks"]["dark"].items()}
            skies = {name: {k: [colour(c) for c in v] if isinstance(v, list) else colour(v) for k, v in sky.items()}
                     for name, sky in data["skies"]["dark"].items()}
            whole = all(len(rows) == 10 and all(len(row) == 12 and set(row) <= {".", *inks} for row in rows)
                        for v in sprites.values() for rows in v.values())
            if (whole and all({"look", "rest"} <= set(sprites[k]) for k in ("claude", "codex", "agy", "shell"))
                    and all(len(skies[k]["sky"]) == 6 and len(skies[k]["sun"]) == 2
                            and {"dust", "far", "land", "star"} <= set(skies[k]) for k in ("sunset", "blue", "night"))):
                return path, sprites, inks, skies
        except Exception:       # missing, cut off or of another shape
            continue
    return None, {}, {}, {}


# Installed next to the home. In the source tree the phone and the home share one file.
_file, SPRITES, INKS, SKIES = load([_here.parent/"assets/scene.json", *([_here.parents[3]/"assets/scene.json"]
                                    if len(_here.parents) > 3 else [])])

# Workers behind the dog. They are part of the strip and stay as they are. The
# small form that stands beside words is `small` in the scene file.
SMALL = {
    "codex": dict(a=["......", ".cccc.", "ccccff", "cccsff", ".f..f."],
                  b=["......", ".cccc.", "ccccff", "cccsff", "..ff.."],
                  rest=["......", "......", ".cccc.", "ccccff", "ccccsf"]),
    "claude": dict(a=["o...o.", ".oooko", ".ooooo", ".owwo.", ".d..d."],
                   b=["o...o.", ".oooko", ".ooooo", ".owwo.", "..dd.."],
                   rest=["......", "......", "...o.o", "oooook", "oowwoo"]),
    "gemini": dict(a=[".p..p.", ".plkk.", ".plln.", ".qllq.", "..nn.."],
                   b=[".p..p.", ".plkk.", ".plln.", "qqllqq", "..nn.."],
                   rest=[".p..p.", ".pkkp.", ".plnp.", ".qllq.", "..nn.."]),
}


def little(path):
    try:
        found = json.loads(path.read_text(encoding="utf-8"))["small"]["sprites"]
        whole = all(len(rows) == 5 and all(len(row) == 6 and set(row) <= {".", *INKS} for row in rows)
                    for poses in found.values() for rows in poses.values())
        return found if whole else {}
    except Exception:       # a file from before the small form
        return {}


LITTLE = little(_file) if _file else {}


def beside(kind, pose):
    """The small animal of this assistant, for a place beside its words. None without the drawings."""
    rows = LITTLE.get(kind or "shell", {}).get(pose)
    return rows and [[INKS.get(c) for c in row] for row in ["."*6, *rows]]


def rand(x, y):
    n = (x*374761393+y*668265263) & 0xffffffff
    n = ((n ^ (n >> 13))*1274126177) & 0xffffffff
    return ((n ^ (n >> 16)) & 65535)/65535


def behind(f, paper, strength):
    """Of a picture of the user nothing is known, so it counts as none."""
    tones = BEHIND.get(paper, ((0, BG), (1, BG)))
    a, one, b, two = next((a, one, b, two) for (a, one), (b, two) in zip(tones, tones[1:]) if f <= b)
    found = mix(one, two, round((f-a)/(b-a), 2))
    return found if strength == MADE else mix(BG, found, strength/MADE)


def ridge(x, base):
    return round(base+.7*math.sin(x*.062+.6)+.5*math.sin(x*.151+3.4))


def blend(a, b, t):
    if t >= 1:
        return SKIES[b]
    return {k: [mix(p, q, t) for p, q in zip(v, SKIES[b][k])] if isinstance(v, list)
            else mix(v, SKIES[b][k], t) for k, v in SKIES[a].items()}


@lru_cache(24)
def backdrop(w, h, phase, before, step, sun, fog, sx, upper, ground):
    """Everything but the animals. step runs from 0 to 12 while the sky changes.

    sx: middle of the sun or the moon. upper, ground: what lies above and below.
    """
    pal = blend(before, phase, step/12)
    ph = h*2
    base = ph-2
    colours = [upper, *pal["sky"]]
    last = len(colours)-1
    grid = [[None]*w for _ in range(ph)]
    radius = max(3.4, min(7, ph*.29))
    sy = base+radius-sun/16*radius*2
    lit = sun > 0
    for y in range(ph):
        flat = max(0, y/base)**1.1*last
        for x in range(w):
            t = flat
            if lit:
                away = math.hypot((x-sx)*.86, y-sy)
                t += max(0, 1-away/(radius*3.4))*1.5
            i = min(last-1, int(t))
            f = min(1, t-i)
            grid[y][x] = mix(upper, mix(colours[i], colours[i+1], round(f*4)/4), min(1, y/(ph*.36)))
    for y in range(1, round(base*.62)):
        for x in range(w):
            if rand(x+11, y+5) > .991:
                grid[y][x] = mix(grid[y][x], pal["dust"], min(.6, y/ph*2.4))
    if lit:
        for y in range(max(0, round(sy-radius)), ph):
            for x in range(max(0, round(sx-radius*1.3)), min(w, round(sx+radius*1.3)+1)):
                if math.hypot((x-sx)*.86, y-sy) <= radius+.15:
                    grid[y][x] = mix(pal["sun"][0], pal["sun"][1], min(1, max(0, (y-sy)/radius+.35)))
    elif phase == "night" and step >= 12:
        r = max(2.6, min(4.2, ph*.17))
        mx, my = sx, round(ph*.36)
        for y in range(round(my-r), round(my+r)+1):
            for x in range(round(mx-r*1.2), round(mx+r*1.2)+1):
                if (0 <= y < ph and 0 <= x < w and math.hypot((x-mx)*.86, y-my) <= r+.15
                        and math.hypot((x-mx)*.86-r*.6, y-my+r*.35) > r*.9):
                    grid[y][x] = pal["sun"][0]
    for x in range(w):
        top = round(base-2.2-1.7*math.sin(x*.043+2.2)-1.1*math.sin(x*.105+.4))
        if rand(x, 77) > .88:
            top -= 1+int(rand(x, 78)*1.9)
        for y in range(max(0, top), ph):
            grid[y][x] = pal["far"]
    for x in range(w):
        floor = ridge(x, base)
        for y in range(ph):
            if y >= floor:
                grid[y][x] = None
            elif floor-y <= 3:
                grid[y][x] = mix(grid[y][x], ground, (4-(floor-y))*.24)
    if fog:
        for y in range(ph):
            band = max(0, 1-abs(y-base*.86)/(base*.34))
            for x in range(w):
                c = grid[y][x]
                if c:
                    m = sum(int(c[i:i+2], 16) for i in (0, 2, 4))//3
                    c = mix(c, f"{m:02x}"*3, .72)
                    grid[y][x] = mix(c, "8a8794", band*(.3+.12*math.sin(x*.05+y*1.7)))
    # The upper rows and both sides run out into the native background. Pixels
    # drop out only where their colour already is close to it.
    soft = min(12, w//8)
    for x in range(w):
        near = min(x, w-1-x)
        for y in range(ph):
            if not grid[y][x]:
                continue
            if fog:
                grid[y][x] = mix(upper, grid[y][x], min(1, y/(ph*.4)))
            if near < soft:
                grid[y][x] = mix(mix(upper, ground, y/ph), grid[y][x], ((near+.5)/soft)**1.5)
            if rand(x, y+301) > min((y+1)/3.2, (near+1)/2.4):
                grid[y][x] = None
    return tuple(map(tuple, grid)), pal


def stand(grid, pal, sprite, x, base, fog=False, flip=False):
    """Draw one animal with a dark outline, so an orange dog shows on an orange sky."""
    h, w = len(grid), len(grid[0])
    sh, sw = len(sprite), len(sprite[0])
    feet = max(ridge(x+k, base) for k in range(1, sw-1))
    edge = mix(pal["land"], "000000", .15)
    on = set()
    for j, line in enumerate(sprite):
        for i, c in enumerate(line[::-1] if flip else line):
            if c != ".":
                on.add((x+i, feet-sh+j))
    for i, j in on:
        for a, b in ((i-1, j), (i+1, j), (i, j-1), (i, j+1)):
            if (a, b) not in on and 0 <= a < w and 0 <= b < h and grid[b][a]:
                grid[b][a] = edge
    for j, line in enumerate(sprite):
        for i, c in enumerate(line[::-1] if flip else line):
            a, b = x+i, feet-sh+j
            if c == "." or not (0 <= a < w and 0 <= b < h):
                continue
            colour = INKS[c]
            if fog:
                m = sum(int(colour[k:k+2], 16) for k in (0, 2, 4))//3
                colour = mix(mix(colour, f"{m:02x}"*3, .7), pal["far"], .35)
            grid[b][a] = colour
    return feet-sh


class Sky:
    """Keeps what moves: how high the sun stands, the colour change, the steps."""

    def __init__(self, calm=False):
        self.calm = calm
        self.phase = self.before = "night"
        self.step = 12
        self.sun = 0
        self.goal = 0
        self.fog = False
        self.steps = {}
        self.herd = []
        self.moved = self.walked = 0
        self.fresh = True
        self.paper = "night", MADE      # what is behind it, and how strong

    def update(self, rows, waiting, working, fog):
        """rows: dicts with id, kind, state, unread, stamp and crew (a list of workers)."""
        phase = "sunset" if waiting else "blue" if working else "night"
        self.goal = round(SUN[min(3, waiting)]*16)
        if self.fresh or self.calm:
            self.phase = self.before = phase
            self.step, self.sun = 12, self.goal
        elif phase != self.phase:
            self.before, self.phase, self.step = self.phase, phase, 0
        self.fog = fog
        known = {a["id"]: a for a in self.herd}
        for a in rows:
            old = known.get(a["id"])
            if old and a["state"] == "working" and a["stamp"] != old["stamp"] and not self.calm:
                self.steps[a["id"]] = 5
        self.herd = rows
        self.steps = {a["id"]: self.steps[a["id"]] for a in rows if self.steps.get(a["id"])}
        self.fresh = False

    def arrive(self):
        """Skip the way. Nobody is looking."""
        self.step, self.sun = 12, self.goal

    @property
    def turning(self):
        return self.step < 12 or self.sun != self.goal

    def due(self):
        """When the next movement happens. None: nothing moves."""
        times = [self.moved+.09] if self.turning else []
        if self.steps:
            times.append(self.walked+.27)
        return min(times) if times else None

    def tick(self, now):
        changed = False
        if self.turning and now >= self.moved+.09:
            self.moved = now
            self.step = min(12, self.step+1)
            self.sun += (self.goal > self.sun)-(self.goal < self.sun)
            changed = True
        if self.steps and now >= self.walked+.27:
            self.walked = now
            self.steps = {k: n-1 for k, n in self.steps.items() if n > 1}
            changed = True
        return changed

    def pose(self, a):
        if a["state"] == "needs_you":
            return "look"
        if a["state"] == "working":
            return "ab"[self.steps.get(a["id"], 0) % 2] if self.steps.get(a["id"]) else "b"
        return "rest"

    def slots(self, w, sun):
        """Whom to draw and where, and the middle of the gap for the sun.

        Waiting and running sessions come first, then the workers behind them,
        then the others. The order on the ground is that of the tabs.
        """
        rank = dict(needs_you=0, working=1)
        width, space = w-12, 3
        chosen, tails, used = [], {}, sun
        for a in sorted(self.herd, key=lambda a: (rank.get(a["state"], 2), not a["unread"])):
            if rank.get(a["state"], 2) == 2 and not tails.get("set"):
                tails["set"] = True
                for b in [b for b in chosen if b["state"] == "working" and b["crew"]]:
                    tails[b["id"]] = max(0, min(5, len(b["crew"]), (width-used)//7))
                    used += 7*tails[b["id"]]
            if used+12+space > width:
                break
            chosen.append(a)
            used += 12+space
        if not tails.get("set"):
            for b in [b for b in chosen if b["state"] == "working" and b["crew"]]:
                tails[b["id"]] = max(0, min(5, len(b["crew"]), (width-used)//7))
                used += 7*tails[b["id"]]
        chosen.sort(key=lambda a: a["place"])
        gap = space+min(9, (width-used)//(len(chosen)+1))
        total = sum(12+7*tails.get(a["id"], 0) for a in chosen)+gap*max(0, len(chosen)-1)+sun
        x = max(4, (w-total)//2)
        middle, out = w//2, []
        half = total*.44
        placed = 0
        for a in chosen:
            if sun and placed is not None and placed >= half-sun/2:
                middle, x, placed = x+sun//2, x+sun, None
            size = 12+7*tails.get(a["id"], 0)
            out.append((a, x+size-12, tails.get(a["id"], 0)))
            x += size+gap
            placed = None if placed is None else placed+size+gap
        if sun and placed is not None:
            middle = min(w-sun//2-4, x+sun//2)
        if not sun:     # the moon keeps clear of the stars over new results
            spots = [round(w*f) for f in (.8, .7, .88, .6, .5, .3, .2)]
            middle = next((m for m in spots if all(abs(x+6-m) > 11 for a, x, _ in out if a["unread"])), -99)
        return out, middle

    def draw(self, w, h, top=.7, bottom=.93):
        """top, bottom: where in the window the strip lies. None without the drawings."""
        if not SKIES:
            return None
        lit = self.sun or self.goal
        herd, middle = self.slots(w, round(min(7, h*.58)*2.3)+4 if lit else 0)
        scene, pal = backdrop(w, h, self.phase, self.before, self.step, self.sun, self.fog, middle,
                              behind(top, *self.paper), behind(bottom, *self.paper))
        grid = [list(row) for row in scene]
        base = h*2-2
        for a, x, tail in herd:
            pose = self.pose(a)
            sprite = SPRITES[a["kind"] or "shell"]
            for i, worker in enumerate(a["crew"][:tail]):
                small = SMALL.get(worker["backend"], SMALL["codex"])
                kind = "rest" if worker["state"] not in ("running", "waiting") else \
                    ("ab"[(self.steps.get(a["id"], 0)+i) % 2] if worker["state"] == "running" else "b")
                stand(grid, pal, small[kind], x-7*(i+1), base, self.fog,
                      flip=worker["state"] == "waiting")
            drawing = sprite.get(pose) or sprite["look"]
            top = stand(grid, pal, drawing, x, base, self.fog)
            top += next(i for i, line in enumerate(drawing) if line.strip("."))
            if a["state"] == "needs_you":
                # Above the head, or beside it when the strip is low.
                mark = (0, 1, 2, 4) if top >= 7 or top < 5 else (0, 1, 3)
                at = max(0, top-mark[-1]-(3 if top >= 8 else 2)) if top >= 5 else top
                for j in mark:
                    for i in (5, 6) if top >= 5 else (12, 13):
                        if x+i < w:
                            grid[at+j][x+i] = "fff4d6"
            elif a["unread"] and top >= 5:
                cx, cy = x+6, max(1, top-4)
                for i, j, t in ((0, 0, 1), (-1, 0, .55), (1, 0, .55), (0, -1, .55), (0, 1, .55)):
                    under = grid[cy+j][cx+i] or BG
                    grid[cy+j][cx+i] = mix(under, pal["star"], t)
        return grid
