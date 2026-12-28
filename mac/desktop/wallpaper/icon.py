"""Draws Ghostty's icon in the style of the wallpaper. icon.py <folder>

A ghost with a prompt for a face stands over the pasture at night. One drawn
pixel is 16 of the 1024, so 64, 128 and 256 stay sharp. Writes one PNG a size,
named as iconutil wants them. Standard library only.
"""
import math
import os
import struct
import sys
import zlib

from make import level, mix, rand, rgb, sky

N, PIXEL, EDGE = 52, 16, 96        # the picture, one pixel of it, the margin around
SIZE = EDGE*2+N*PIXEL
GHOST = (
    ".........########.........",
    "......##############......",
    "....##################....",
    "...####################...",
    "..######################..",
    ".########################.",
    ".########################.",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "##########################",
    "########.########.########",
    ".######...######...######.",
    "..####.....####.....####..",
)
FACE = (
    "##.........",
    "####.......",
    "..####.....",
    "....####...",
    "..####.....",
    "####.......",
    "##.........",
)


def draw():
    g = [[None]*N for _ in range(N)]
    for y in range(N):
        for x in range(N):
            g[y][x] = sky(level(y/(N*.80), x, y, 13)*.83)
    for x, y, tone in ((6, 9, "c9ccff"), (8, 17, "8f94d2"), (4, 24, "7276b8"), (45, 8, "8f94d2"), (41, 15, "c9ccff"), (47, 21, "8f94d2"),
                       (17, 5, "7276b8"), (33, 4, "8f94d2"), (7, 30, "8f94d2"), (46, 29, "7276b8")):
        g[y][x] = rgb(tone)

    # The light of the ghost on the sky.
    for y in range(N):
        for x in range(N):
            away = math.hypot(x-24.5, (y-23)*.92)
            g[y][x] = mix(g[y][x], rgb("8f8fe0"), level(1-(away-11)/14, x, y, 9)*.40)

    # A far range, the hill, two pines.
    peak = lambda x, at, top, slope: top+abs(x-at)*slope
    far = [round(min(peak(x, 6, 33, .42), peak(x, 21, 37, .3), peak(x, 34, 34.5, .4), peak(x, 50, 31.5, .5))+.7*math.sin(x*1.3)) for x in range(N)]
    hill = [round(43.2+2.1*math.cos(x*.075+.35)-.5*math.sin(x*.3)) for x in range(N)]
    for x in range(N):
        for y in range(far[x], N):
            g[y][x] = mix(rgb("3f4489"), rgb("6263ad"), level((y-far[x])/11, x, y, 4))
        g[far[x]][x] = rgb("7a80cc")
        for y in range(hill[x], N):
            g[y][x] = mix(rgb("232960"), rgb("13173a"), level((y-hill[x])/8, x, y, 4))
        g[hill[x]][x] = rgb("4a51a0")
    for x, tall in ((3, 12), (8, 8)):
        foot = hill[x]+1
        for j in range(tall):
            wide = 0 if j < 2 else round((j % 4+1)*.5+j*.14)
            for i in range(-wide, wide+1):
                if x+i >= 0:
                    g[foot-tall+j][x+i] = rgb("2b3170") if wide and i == wide else rgb("141839")
        g[foot][x] = rgb("141839")

    # The hut with its lit window.
    hx, hy = 38, min(hill[38:48])+1
    wall, roof, edge = rgb("0f122c"), rgb("1b1f4b"), rgb("6a71c4")
    for j in range(5):
        for i in range(1, 9):
            g[hy-j][hx+i] = wall
    for j in range(4):
        for i in range(j, 10-j):
            g[hy-5-j][hx+i] = edge if i == j or j == 3 else roof
    for j, i in ((1, 5), (1, 6), (2, 5), (2, 6)):
        g[hy-j][hx+i] = rgb("ffcf87")
    for j, (one, end, t) in enumerate(((4, 8, .5), (3, 9, .34), (2, 10, .18)), 1):   # its light on the grass
        for i in range(one, end):
            g[hy+j][hx+i] = mix(g[hy+j][hx+i], rgb("e9a56a"), t)

    # The ghost: light from the upper left, its shade to the lower right.
    gx, gy, wide, tall = 11, 11, len(GHOST[0]), len(GHOST)
    solid = lambda i, j: 0 <= j < tall and 0 <= i < wide and GHOST[j][i] == "#"
    for j, (cut, t) in enumerate(((5, .35), (2, .5), (4, .35))):          # its shadow on the hill
        for i in range(cut, wide-cut):
            g[gy+tall+4+j][gx+i] = mix(g[gy+tall+4+j][gx+i], rgb("090b1e"), t)
    for j in range(tall):
        for i in range(wide):
            if not solid(i, j):
                continue
            t = math.hypot((i-9)/wide, (j-7)/tall*.8)
            c = rgb("f6f6ff" if t < .37 else "e6e7ff" if t < .55 else "d0d3fd")
            if not solid(i+1, j) or not solid(i+2, j) and j > 5 or not solid(i, j+1):
                c = rgb("a0a5ee")
            elif not solid(i-1, j) or not solid(i, j-1):
                c = rgb("ffffff")
            g[gy+j][gx+i] = c
    for j, row in enumerate(FACE):
        for i, mark in enumerate(row):
            if mark == "#":
                g[gy+9+j][gx+5+i] = rgb("1b1c40")
    for j in range(2):
        for i in range(7):
            g[gy+14+j][gx+14+i] = rgb("f2a94e") if j else rgb("ffc673")
    return g


def cover(x, y):
    """How far inside the rounded square this point lies, in points; below 0 outside."""
    half, r = N*PIXEL/2, 188
    a, b = abs(x-SIZE/2)-(half-r), abs(y-SIZE/2)-(half-r)
    if a <= 0 or b <= 0:
        return r-max(a, b)
    return r-(a**2.3+b**2.3)**(1/2.3)


def icon():
    """Rows of (r, g, b, a), the colours already times a."""
    g, out = draw(), []
    for y in range(SIZE):
        row = []
        for x in range(SIZE):
            inside = cover(x+.5, y+.5)
            a = max(0, min(1, inside+.5))
            t = max(0, min(1, (cover(x+.5, y+.5-14)+40)/64)) if a < 1 else 0
            shade = t*t*(3-2*t)*.42
            c = (0, 0, 0)
            if a:
                c = g[min(N-1, max(0, (y-EDGE)//PIXEL))][min(N-1, max(0, (x-EDGE)//PIXEL))]
                if inside < 5:         # a thin lit rim, stronger above
                    c = mix(c, rgb("b1baff"), .55-.35*(y-EDGE)/(N*PIXEL))
            row.append((c[0]*a, c[1]*a, c[2]*a, a+(1-a)*shade))
        out.append(row)
    return out


def half(p):
    n = len(p)//2
    return [[tuple(sum(v)/4 for v in zip(p[2*y][2*x], p[2*y][2*x+1], p[2*y+1][2*x], p[2*y+1][2*x+1])) for x in range(n)] for y in range(n)]


def png(p, path):
    n, raw = len(p), bytearray()
    for row in p:
        raw.append(0)
        for r, g, b, a in row:
            raw += bytes((round(r/a), round(g/a), round(b/a), round(a*255))) if a > .002 else b"\0\0\0\0"
    chunk = lambda kind, data: struct.pack(">I", len(data))+kind+data+struct.pack(">I", zlib.crc32(kind+data))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))+chunk(b"sRGB", b"\0")
                + chunk(b"IDAT", zlib.compress(bytes(raw), 9))+chunk(b"IEND", b""))


def save(folder):
    os.makedirs(folder, exist_ok=True)
    p, n = icon(), SIZE
    while n >= 16:
        for name in ([f"icon_{n}x{n}"] if n < 1024 else [])+([f"icon_{n//2}x{n//2}@2x"] if n > 16 else []):
            if name not in ("icon_64x64", "icon_64x64@2x"):
                png(p, os.path.join(folder, name+".png"))
        p, n = half(p), n//2


if __name__ == "__main__":
    save(sys.argv[1])
