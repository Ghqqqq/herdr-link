"""Draws the banners of the family. banner.py <folder> [fugato | anti-fugato | codex-fugato | herdr-link ...]

A fugato is a passage in which one voice enters after another. Here the voices are the animals, and the fence of the
pasture is their stave: from where an animal has stepped on, its rail is lit. The first one is the assistant that leads.
Needs fontTools and Cormorant Garamond (SIL Open Font License) in the folder README_FONTS.
"""
import os
import sys

from pasture import PIXEL, Pasture, animal
from type import Glyphs, load

W, H = 200, 58
VOICE = dict(dark=dict(claude="o", codex="c", agy="p"), light=dict(claude="o", codex="f", agy="p"))
FAMILY = {
    "fugato": ("Fugato", "for Claude Code", ("claude", "codex", "agy", "codex")),
    "anti-fugato": ("Anti-Fugato", "for Antigravity", ("agy", "codex", "claude", "codex")),
    "codex-fugato": ("Codex Fugato", "for Codex", ("codex", "claude", "agy", "claude")),
}
TOLD = {"claude": "a dog", "codex": "a sheep", "agy": "an owl"}


def words(theme, of, title, about, y=128, size=132):
    gl = Glyphs()
    big, w = gl.use(load("CormorantGaramond-Italic.ttf", {"wght": 600}), title, size, 72, y, of["words"])
    small, _ = gl.use(load("CormorantGaramond-Italic.ttf", {"wght": 500}), about, 46, 72+w+30, y, of["soft"])
    return gl.block()+big+small


def frame(p, body, title):
    w, h = p.w*PIXEL, p.h*PIXEL
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" fill="none"><title>{title}</title>'
            f'<defs><clipPath id="r"><rect width="{w}" height="{h}" rx="20"/></clipPath></defs><g clip-path="url(#r)">{p.image()}{body}</g></svg>\n')


def voices(theme, name):
    title, about, herd = FAMILY[name]
    p = Pasture(theme, W, H, horizon=36, ground=50, clear=(125, 26))
    for x, tall in ((3, 9), (8, 13), (13, 8)):
        p.pine(x, tall)
    p.hut(178)
    rails = [51-4*n for n in range(5)]                                      # the lowest line first
    enter = [22, 60, 98, 136]
    end = 170
    for y in rails:
        for x in range(16, end):
            p.put(x, y, p.of["rail"], .8)
    for x in (*range(16, end-6, 22), end-3, end, end+1):                    # a double bar at the end
        for y in range(rails[-1]-2, rails[0]+3):
            p.put(x, y, p.of["post"][0])
        p.put(x, rails[-1]-2, p.of["post"][1])
    for n, (kind, x) in enumerate(zip(herd, enter)):
        for i in range(x, end):
            p.put(i, rails[n], p.ink[VOICE[theme][kind]], .92)
    for n, (kind, x) in enumerate(zip(herd, enter)):
        p.animal(kind, "look" if n == 0 else "b" if kind == "claude" and n % 2 else "look", x, rails[n])
    told = f"{title}: {', '.join(TOLD[k] for k in herd)} step one after another onto the rails of a pasture fence, like the voices of a fugue onto a stave"
    return frame(p, words(theme, p.of, title, about), told)


def link(theme):
    """The rails run from the terminal on the Mac to the phone, and the animals walk along them."""
    p = Pasture(theme, W, H, horizon=36, ground=50, seed=11, clear=(125, 26))
    dark = theme == "dark"
    for x, tall in ((2, 8), (6, 12), (74, 7), (79, 10), (193, 12), (198, 9)):
        p.pine(x, tall)
    rails = (51, 45, 39)
    for y in rails:
        for x in range(50, 170):
            p.put(x, y, p.of["rail"], .85)
    for x in range(66, 170, 22):
        for y in range(36, 54):
            p.put(x, y, p.of["post"][0])
        p.put(x, 36, p.of["post"][1])
    # the terminal: a bar with three lights, and its sessions
    page, edge, bar, line = ("1b1c30", "6a71c0", "2a2c4a", "565cab") if dark else ("fbfaff", "7487a2", "e4e3f0", "b9b6d6")
    p.box(12, 26, 40, 28, page, edge)
    for x in range(13, 51):
        for y in (27, 28):
            p.put(x, y, bar)
    for x, tone in ((14, "f38ba8"), (16, "f9e2af"), (18, "a6e3a1")):
        p.put(x, 27, tone)
    for n, kind in enumerate(("claude", "codex", "agy")):
        y = 37+n*7
        p.animal(kind, "rest" if n == 1 else "look", 15, y, small=True)
        for x in range(23, 23+(18, 12, 15)[n]):
            p.put(x, y-4, p.of["words"][1:], .75)
        for x in range(23, 23+(24, 21, 25)[n]):
            p.put(x, y-2, line)
    for n, (kind, x) in enumerate((("agy", 68), ("codex", 98), ("claude", 128))):
        for i in range(52, x):
            p.put(i, rails[2-n], p.ink[VOICE[theme][kind]], .92)
        p.animal(kind, "look" if kind == "agy" else "b", x, rails[2-n])
    # the phone: an evening sky, what waits, and the field for an answer
    p.box(164, 22, 21, 33, "0d102a" if dark else "2b2140", "8f94d2" if dark else "5b5480", 2)
    for n, tone in enumerate(("33264a", "4d2f5c", "7d416b", "b9546b", "e67b5a") if dark else ("e6dcec", "efd0d9", "f7c0b4", "fbab8c", "fd9c68")):
        for x in range(166, 183):
            for y in (24+n*2, 25+n*2):
                p.put(x, y, tone)
    for x, y in ((169, 25), (178, 26), (174, 24)):
        p.put(x, y, "ffeeb8")
    p.animal("claude", "look", 171, 34, small=True)
    for y in range(34, 53):
        for x in range(166, 183):
            p.put(x, y, "211a28" if dark else "f5f0f3")
    for n, long in enumerate((12, 9)):
        for x in range(168, 168+long):
            p.put(x, 37+n*4, "f7efe9" if dark else "2b2130")
        for x in range(168, 168+long+2):
            p.put(x, 39+n*4-1, "6b5a70" if dark else "c9bcc9")
    for x in range(168, 181):
        for y in (48, 49, 50):
            p.put(x, y, "34293c" if dark else "e2d8e2")
    p.put(179, 49, "ffb469" if dark else "e2602c")
    return frame(p, words(theme, p.of, "Herdr Link", "your agents, in your pocket"),
                 "Herdr Link: a dog, a sheep and an owl walk along the rails of a pasture fence from a terminal to a phone")


def icon(kind):
    """A square of the night with one animal."""
    p = Pasture("dark", 18, 18, horizon=11, ground=14, seed=5)
    for x, y in ((3, 2), (14, 3), (9, 1), (1, 6), (16, 7)):
        p.put(x, y, p.of["stars"][0])
    for x in range(18):
        for y in range(14, 18):
            p.put(x, y, "171b45" if y < 16 else "0d102a")
        p.put(x, 14, p.ink[VOICE["dark"][kind]])
    p.animal(kind, "look", 3, 14)
    return p


def main(folder, names):
    os.makedirs(folder, exist_ok=True)
    for name in names or (*FAMILY, "herdr-link"):
        for theme in ("dark", "light"):
            path = os.path.join(folder, f"{name}-banner-{theme}.svg")
            with open(path, "w") as f:
                f.write(link(theme) if name == "herdr-link" else voices(theme, name))
            print(path, os.path.getsize(path))


def icons(folder):
    for kind in VOICE["dark"]:
        square = icon(kind)
        with open(os.path.join(folder, f"icon-{kind}.png"), "wb") as f:
            f.write(square.png(57))
        with open(os.path.join(folder, f"icon-{kind}.svg"), "w") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 126 126" width="126" height="126" shape-rendering="crispEdges">'
                    '<clipPath id="r"><rect width="126" height="126" rx="28" shape-rendering="auto"/></clipPath>'
                    f'<g clip-path="url(#r)">{square.areas(7)}</g></svg>\n')
        with open(os.path.join(folder, f"{kind}.svg"), "w") as f:
            f.write(animal(kind))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
    icons(sys.argv[1])
