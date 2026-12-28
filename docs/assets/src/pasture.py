"""The pasture of the README pictures: one small canvas of large pixels, in the light of night or of morning.

Animals and their inks come from assets/scene.json, like everywhere else. The night has the blues of the
wallpaper (mac/desktop/wallpaper/make.py), the morning those of the phone in its light look.
"""
import base64
import json
import math
import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SCENE = json.load(open(os.path.join(HERE, "..", "..", "..", "assets", "scene.json")))
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
PIXEL = 8
# sky from the zenith to the horizon, two ranges (top, foot), the crest of a range, the meadow (top, foot, edge),
# pines, the rails of the fence unlit, its posts (face, light), stars, words, quiet words
LIGHT = dict(
    dark=dict(ink="dark", sky=("0d0f2b", "121538", "191d49", "242a5e", "32386f", "434882", "585793"),
              ranges=(("383d7a", "4f5191"), ("2b3068", "42478a")), crest="6469ab", meadow=("171b45", "0d102a", "3a4185"), pine="121534",
              rail="535aa6", post=("343a7c", "6a71c0"), stars=("8f94d2", "7276b8", "575c9c"), moon=("fff1c4", "e9d9a8"),
              words="#f7efe9", soft="#b9b6e2", window="ffcf87", hut=("0f122c", "1b1f4b", "4a51a0")),
    light=dict(ink="light", sky=("c3d6ea", "ccdbea", "d8e2ea", "e6e2dc", "f1dac2", "f7cca4", "fbc08c"),
               ranges=(("b3c3d8", "d3d3da"), ("9db2c9", "bcc6d3")), crest="d9e3ec", meadow=("a9bfb4", "93aea3", "c9d8cb"), pine="7f9c98",
               rail="8d9fb6", post=("7487a2", "a9b8ca"), stars=(), moon=("fff6e0", "ffe9c0"),
               words="#2b2140", soft="#5b5480", window="ffcf87", hut=("6b7c92", "8496ab", "b9c6d4")))


def rgb(c):
    return tuple(int(c.lstrip("#")[i:i+2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(round(x+(y-x)*t) for x, y in zip(a, b))


def rand(x, y, seed=0):
    n = (x*374761393+y*668265263+seed*2147483647) & 0xffffffff
    n = ((n ^ (n >> 13))*1274126177) & 0xffffffff
    return ((n ^ (n >> 16)) & 65535)/65535


def noise(x, seed):
    i = math.floor(x)
    u = x-i
    u = u*u*(3-2*u)
    return rand(i, 0, seed)*(1-u)+rand(i+1, 0, seed)*u


def level(t, x, y, steps):
    t = max(0, min(1, t))*steps
    return min(steps, int(t)+(t-int(t) > (BAYER[y % 4][x % 4]+.5)/16))/steps


class Pasture:
    def __init__(self, theme, wide, high, horizon, ground, seed=3, clear=(0, 0)):
        """clear: no stars left of this column and above this row, words stand there."""
        self.of, self.w, self.h, self.ground = LIGHT[theme], wide, high, ground
        self.ink = {k: rgb(v) for k, v in SCENE["inks"][self.of["ink"]].items()}
        self.g = [[None]*wide for _ in range(high)]
        tones = [rgb(c) for c in self.of["sky"]]
        for y in range(high):
            for x in range(wide):
                t = level(y/horizon, x, y, 18)*(len(tones)-1)
                i = min(int(t), len(tones)-2)
                self.g[y][x] = mix(tones[i], tones[i+1], t-i)
                if self.of["stars"] and y < horizon-6 and not (x < clear[0] and y < clear[1]) and rand(x, y, 9) > .9925:
                    tone = self.of["stars"][min(2, int(rand(x, y, 10)*3))]
                    self.g[y][x] = mix(self.g[y][x], rgb(tone), min(1, 1.4-y/horizon))
        for n, ((top, foot), base, tall, long) in enumerate(zip(self.of["ranges"], (horizon-2, horizon+3), (9, 6), (31, 23))):
            for x in range(wide):
                crest = round(base-tall*(noise(x/long, seed+n)*.65+noise(x/long*2.3, seed+7+n)*.35-.35))
                for y in range(max(0, crest), high):
                    self.g[y][x] = mix(rgb(top), rgb(foot), level((y-crest)/10, x, y, 5))
                self.put(x, crest, self.of["crest"], .55 if n else .8)
        top, foot, edge = map(rgb, self.of["meadow"])
        self.line = [round(ground-1.6*noise(x/19, seed+20)) for x in range(wide)]
        for x in range(wide):
            for y in range(self.line[x], high):
                self.g[y][x] = mix(top, foot, level((y-self.line[x])/12, x, y, 4))
            self.g[self.line[x]][x] = edge
            if rand(x, 1, 31) > .72:
                self.put(x, self.line[x]-1, "%02x%02x%02x" % edge, .75)

    def put(self, x, y, tone, much=1):
        if 0 <= x < self.w and 0 <= y < self.h:
            self.g[y][x] = mix(self.g[y][x], rgb(tone) if isinstance(tone, str) else tone, much)

    def pine(self, x, tall, foot=None):
        foot = self.line[x]+1 if foot is None else foot
        for j in range(tall):
            half = 0 if j < 2 else round((j % 4+1)*.5+j*.15)
            for i in range(-half, half+1):
                self.put(x+i, foot-tall+j, self.of["pine"])

    def hut(self, x):
        y = min(self.line[x:x+9])+1
        wall, roof, edge = self.of["hut"]
        for j in range(4):
            for i in range(1, 9):
                self.put(x+i, y-j, wall)
        for j in range(4):
            for i in range(j, 10-j):
                self.put(x+i, y-4-j, edge if i == j or j == 3 else roof)
        for j in (1, 2):
            self.put(x+4, y-j, self.of["window"])
            self.put(x+5, y-j, self.of["window"])

    def animal(self, kind, pose, x, feet, flip=False, small=False):
        """Stands on the row `feet`."""
        rows = (SCENE["small"]["sprites"] if small else SCENE["sprites"])[kind][pose]
        for j, row in enumerate(rows):
            for i, c in enumerate(reversed(row) if flip else row):
                if c != ".":
                    self.put(x+i, feet-len(rows)+j, self.ink[c])
        return len(rows[0])

    def box(self, x, y, w, h, fill, edge=None, round_=1):
        """A rectangle with its corners taken off."""
        for j in range(h):
            for i in range(w):
                if min(i, w-1-i)+min(j, h-1-j) < round_:
                    continue
                rim = edge and (i in (0, w-1) or j in (0, h-1) or min(i, w-1-i)+min(j, h-1-j) == round_ and round_ > 1)
                self.put(x+i, y+j, edge if rim else fill)

    def png(self, scale=PIXEL):
        rows = [b"\0"+b"".join(bytes(c)*scale for c in row) for row in self.g for _ in range(scale)]
        chunk = lambda kind, data: struct.pack(">I", len(data))+kind+data+struct.pack(">I", zlib.crc32(kind+data))
        head = struct.pack(">IIBBBBB", self.w*scale, self.h*scale, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR", head)+chunk(b"IDAT", zlib.compress(b"".join(rows), 9))+chunk(b"IEND", b"")

    def areas(self, scale):
        """The same as shapes. For small pictures."""
        out = []
        for y, row in enumerate(self.g):
            x = 0
            while x < self.w:
                end = x
                while end < self.w and row[end] == row[x]:
                    end += 1
                out.append(f'<path fill="#{"%02x%02x%02x" % row[x]}" d="M{x*scale} {y*scale}h{(end-x)*scale}v{scale}H{x*scale}z"/>')
                x = end
        return "".join(out)

    def image(self, scale=PIXEL):
        return (f'<image width="{self.w*scale}" height="{self.h*scale}" '
                f'href="data:image/png;base64,{base64.b64encode(self.png(scale)).decode()}"/>')


def animal(kind, pose="look", scale=4):
    """One animal alone, in inks that stand on a light and on a dark page."""
    rows, ink = SCENE["sprites"][kind][pose], SCENE["inks"]["light" if kind == "codex" else "dark"]
    shapes = "".join(f'<path fill="{ink[row[x]]}" d="M{x*scale} {y*scale}h{scale}v{scale}h-{scale}z"/>'
                     for y, row in enumerate(rows) for x in range(len(row)) if row[x] != ".")
    w, h = len(rows[0])*scale, len(rows)*scale
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'shape-rendering="crispEdges">{shapes}</svg>\n')
