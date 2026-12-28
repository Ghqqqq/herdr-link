"""Draws the icon of Herdr Link: the dog of the app before the evening sun.
link_icon.py <folder>

The same pasture as Ghostty's icon, at dusk. Writes AppIcon.png, -dark and
-tinted for the iPhone (full squares) and an .iconset for the Mac app.
The dog is the sprite of the app, one of its pixels is three of the picture.
"""
import json
import math
import os
import struct
import sys
import zlib

import icon
from make import level, mix, rgb

N, PIXEL, BIG = 64, 16, 3
SCENE = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../../assets/scene.json")))
DUSK = dict(sky=("1f1a4a", "4a2f74", "8f4482", "d9626f", "f59a62"), sun=("fff3cf", "ffd98f"), far=("6b3f7d", "8a4d80"), hill=("2c2358", "191539"),
            rim="b86a86", star="d9c4ee", glow="ffb070")
NIGHT = dict(sky=("0b0c22", "14153a", "24235a", "3d3474", "5d4684"), sun=("e9e6ff", "b9b6ea"), far=("2b2a62", "393675"), hill=("15173a", "0b0c20"),
             rim="5a5aa6", star="b9bdf4", glow="8f8fe0")


def scene(c, dog=True):
    g = [[None]*N for _ in range(N)]
    stops = [rgb(v) for v in c["sky"]]
    for y in range(N):
        for x in range(N):
            t = level(y/(N*.72), x, y, 15)*(len(stops)-1)
            i = min(len(stops)-2, int(t))
            g[y][x] = mix(stops[i], stops[i+1], t-i)
    for x, y in ((7, 8), (14, 14), (22, 6), (51, 7), (57, 15), (44, 11), (5, 21), (34, 4)):
        g[y][x] = rgb(c["star"])
    # The sun stands on the horizon, behind the dog.
    sx, sy, r = 32, 30, 20
    for y in range(N):
        for x in range(N):
            away = math.hypot(x+.5-sx, y+.5-sy)
            if away < r:
                g[y][x] = mix(rgb(c["sun"][0]), rgb(c["sun"][1]), level((y-sy+r)/(2*r), x, y, 4))
            else:
                g[y][x] = mix(g[y][x], rgb(c["glow"]), level(1-(away-r)/13, x, y, 7)*.5)
    far = [round(45-3*math.sin(x*.1+.4)-1.4*math.sin(x*.27+2)) for x in range(N)]
    hill = [round(53-2.2*math.cos((x-32)*.07)-.5*math.sin(x*.4)) for x in range(N)]
    for x in range(N):
        for y in range(far[x], N):
            g[y][x] = mix(rgb(c["far"][0]), rgb(c["far"][1]), level((y-far[x])/9, x, y, 4))
        g[far[x]][x] = mix(rgb(c["far"][0]), rgb(c["rim"]), .7)
        for y in range(hill[x], N):
            g[y][x] = mix(rgb(c["hill"][0]), rgb(c["hill"][1]), level((y-hill[x])/9, x, y, 4))
        g[hill[x]][x] = rgb(c["rim"])
    if dog:
        ink, look = SCENE["inks"]["dark"], SCENE["sprites"]["claude"]["look"]
        left, top = (N-12*BIG)//2, 54-10*BIG+1
        body = {(left+i*BIG+a, top+j*BIG+b): rgb(ink[k][1:]) for j, row in enumerate(look) for i, k in enumerate(row) if k != "." for a in range(BIG) for b in range(BIG)}
        for x in range(left-2, left+12*BIG+2):
            for y in (top+10*BIG, top+10*BIG+1):
                g[y][x] = mix(g[y][x], rgb("0c0a1e"), .45)
        for (x, y) in body:                # the dark line that all animals of the app have
            for a, b in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                if (x+a, y+b) not in body and 0 <= y+b < N:
                    g[y+b][x+a] = rgb("241724")
        for (x, y), v in body.items():
            g[y][x] = v
    return g


def square(g, path, grey=False):
    raw = bytearray()
    for row in g:
        if grey:
            row = [(round(.3*r+.59*q+.11*b),)*3 for r, q, b in row]
        raw += (b"\0"+b"".join(bytes(v)*PIXEL for v in row))*PIXEL
    chunk = lambda kind, data: struct.pack(">I", len(data))+kind+data+struct.pack(">I", zlib.crc32(kind+data))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR", struct.pack(">IIBBBBB", N*PIXEL, N*PIXEL, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(raw), 9))+chunk(b"IEND", b""))


if __name__ == "__main__":
    out = sys.argv[1]
    os.makedirs(os.path.join(out, "HerdrLink.iconset"), exist_ok=True)
    square(scene(DUSK), os.path.join(out, "AppIcon.png"))
    square(scene(NIGHT), os.path.join(out, "AppIcon-dark.png"))
    square(scene(NIGHT), os.path.join(out, "AppIcon-tinted.png"), grey=True)
    whole = scene(DUSK)                    # the Mac shows a smaller body: cut six pixels at every side
    icon.draw = lambda: [row[6:58] for row in whole[7:59]]
    icon.save(os.path.join(out, "HerdrLink.iconset"))
