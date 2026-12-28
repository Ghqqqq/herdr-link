#!/usr/bin/env python3
"""Paints the app icon from assets/scene.json: the sheepdog at sunset, by
moonlight in dark mode, and in grey for tinted icons. Standard library only.

    python3 QA/icon.py Resources/scene.json Resources/Assets.xcassets/AppIcon.appiconset
"""
import json
import math
import struct
import sys
import zlib
from pathlib import Path

GRID, CELL, SIZE = 22, 47, 1024
BAYER = [(v + .5) / 16 for v in (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)]


def rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def paint(scene, light, land, stars):
    colors = scene["skies"]["dark"][light]
    ink = {k: rgb(v) for k, v in scene["inks"]["dark"].items()}
    sky = [rgb(c) for c in colors["sky"]]
    sun = [rgb(c) for c in colors["sun"]]
    # The dog walks across the low sun. Seen from the front, with the sun behind
    # its head, it would have hair.
    base, cx, cy, r = 17, 10.5, 10.5, 8.4
    dither = lambda x, y: BAYER[(y & 3) * 4 + (x & 3)]
    grid = [[None] * GRID for _ in range(GRID)]
    for y in range(GRID):
        for x in range(GRID):
            t = max(0, (y - 3) / (base - 3)) ** 1.2 * 4.6
            # The light around the disc reaches into the sky.
            t = min(5, t + max(0, 1 - math.hypot(x - cx, y - cy) / (r * 2.4)) * 1.5)
            i = int(t)
            grid[y][x] = sky[min(5, i + 1 if t - i > dither(x, y) else i)]
    for x, y in stars:
        grid[y][x] = mix(grid[y][x], rgb(colors["star"]), .55)
    for y in range(GRID):
        for x in range(GRID):
            if math.hypot(x - cx, y - cy) <= r:
                grid[y][x] = sun[1 if (y - cy) / r + .15 > dither(x, y) * 1.2 else 0]
    for y in range(base, GRID):
        grid[y] = [land] * GRID
    dog = scene["sprites"]["claude"]["a"]
    x0, y0 = 4, base - 9
    filled = lambda x, y: 0 <= y < 10 and 0 <= x < 12 and dog[y][x] != "."
    for y in range(-1, 11):
        for x in range(-1, 13):
            if filled(x, y):
                grid[y0 + y][x0 + x] = ink[dog[y][x]]
            elif any(filled(x + a, y + b) for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                grid[y0 + y][x0 + x] = land
    return grid


def grey(grid):
    """Tinted icons take their colour from the user. Only brightness counts."""
    values = [[.2126 * r + .7152 * g + .0722 * b for r, g, b in row] for row in grid]
    low, high = min(map(min, values)), max(map(max, values))
    return [[(round((v - low) / (high - low) * 255),) * 3 for v in row] for row in values]


def png(grid, path):
    inset = (GRID * CELL - SIZE) // 2
    rows = []
    for y in range(SIZE):
        row = grid[(y + inset) // CELL]
        rows.append(b"\0" + b"".join(bytes(row[(x + inset) // CELL]) for x in range(SIZE)))
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"sRGB", b"\0")
                     + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


scene, folder = json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2])
stars = [(2, 3), (19, 2), (20, 8)]
day = paint(scene, "sunset", rgb("#211a28"), stars)
night = paint(scene, "night", rgb("#0d121b"), stars)
png(day, folder / "AppIcon.png")
png(night, folder / "AppIcon-dark.png")
png(grey(night), folder / "AppIcon-tinted.png")
image = lambda name, look=None: {"filename": name, "idiom": "universal", "platform": "ios", "size": "1024x1024",
                                 **({"appearances": [{"appearance": "luminosity", "value": look}]} if look else {})}
(folder / "Contents.json").write_text(json.dumps({
    "images": [image("AppIcon.png"), image("AppIcon-dark.png", "dark"), image("AppIcon-tinted.png", "tinted")],
    "info": {"author": "xcode", "version": 1}}, indent=2) + "\n")
