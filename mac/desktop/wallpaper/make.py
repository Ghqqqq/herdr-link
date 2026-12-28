"""Draws the wallpaper behind Ghostty: the pasture. make.py <file.png> [night | dusk | dawn]
make.py --phone <folder> draws the same three for the iPhone app, each for its dark and its light look.

Same world as the strip of sky on the home: flat pixels, its blues, the lavender
of the accent at the horizon. No animals, they mean sessions. Ghostty shows it at
34 percent at most over #1b1c30, so everything here is brighter than it will look, and
nothing large is bright: words stand on it. The hours are one place in another
light: only what stands in HOURS differs. Standard library only.
"""
import math
import struct
import sys
import zlib

W, H, PIXEL = 384, 240, 9
SKY = ((0, "0d0f2b"), (.26, "121538"), (.46, "191d49"), (.6, "242a5e"), (.7, "32386f"), (.77, "434882"), (.83, "585793"))
BANDS = 26
# stars, river: how many and how bright. glow: where the sun is below the horizon (x, y, how far, how strong).
# mist: how high it lies at the feet of the ranges. window: None when nobody has a lamp on.
HOURS = dict(
    night=dict(sky=SKY, stars=1, river=("5a5fae", .42), clouds="8a88c6", glow=None, mist=.085,
               ranges=(("383d7a", "4f5191"), ("2b3068", "42478a")), crest="8f94d8", hill=("1c2150", "161a40", "3a4185"),
               pine="141839", hut=("0f122c", "1b1f4b", "4a51a0"), window="ffcf87", smoke="a9a9dc",
               meadow=("10132f", "0b0d22", "2a3068"), grass="232858", fence=("262c62", "1d2250", "3a4185"), near=("0d102a", "20265a")),
    dusk=dict(sky=((0, "15122f"), (.26, "1f1840"), (.46, "33224f"), (.6, "492c5b"), (.7, "5c3661"), (.77, "6b3f61"), (.83, "754560")),
              stars=.35, river=("6a4a86", .16), clouds="a4627e", glow=(232, .83, 120, "985452", .5), mist=.085,
              ranges=(("42305e", "583d64"), ("35284f", "4a345b")), crest="d08c92", hill=("251b42", "1b1534", "5e3f66"),
              pine="181230", hut=("130f26", "2a1d44", "7a4f72"), window="ffcf87", smoke="b79ab8",
              meadow=("171230", "0f0c20", "3c2a52"), grass="2c2044", fence=("34244e", "281c40", "5e3f66"), near=("110d24", "33234c")),
    dawn=dict(sky=((0, "0e1c38"), (.26, "122745"), (.46, "1a3654"), (.6, "23425e"), (.7, "2e4c66"), (.77, "3c526c"), (.83, "50546f")),
              stars=.12, river=("4a7a9a", .12), clouds="7f7f9e", glow=(96, .85, 105, "845a72", .5), mist=.16,
              ranges=(("2a4862", "42586e"), ("213c54", "3a5066")), crest="8fb0c0", hill=("16303f", "10222f", "365a68"),
              pine="0f1f2c", hut=("0c1822", "1b3242", "4c7484"), window=None, smoke="a8b8c8",
              meadow=("0f2029", "0a161d", "264550"), grass="1d3842", fence=("28434f", "1a313c", "3c5c68"), near=("0b1820", "1c3640")))
# The phone also has a light look. The same place then lies in haze, and dark words stand on it.
PALE = dict(
    night=dict(sky=((0, "d3d8e8"), (.26, "d9ddeb"), (.46, "dfe2ee"), (.6, "e4e7f0"), (.7, "e6e6f1"), (.77, "e9e7f3"), (.83, "eeebf4")),
               stars=0, river=("ffffff", .5), clouds="ffffff", glow=None, mist=.085,
               ranges=(("b9bfdb", "d6d8e8"), ("a4abce", "c3c8de")), crest="dfe2f0", hill=("8f97c0", "a5acce", "b9bfda"),
               pine="7f88b4", hut=("747ca8", "848cb6", "a9b0d0"), window="fff0c4", smoke="ffffff",
               meadow=("9aa2c6", "8b93bb", "b9bfda"), grass="aab1d0", fence=("7d86b2", "727ba9", "a9b0d0"), near=("6f78a6", "8f97c0")),
    dusk=dict(sky=((0, "e6dcec"), (.26, "ecd6e2"), (.46, "f2cdd2"), (.6, "f7c2b8"), (.7, "fab6a0"), (.77, "fcae8c"), (.83, "fdb584")),
              stars=0, river=("fff4ee", .4), clouds="fff1e6", glow=(232, .83, 120, "ffd9a0", .6), mist=.085,
              ranges=(("d9a9b8", "eec4bc"), ("c793ac", "deb0b6")), crest="ffe0d0", hill=("b27f9d", "c391a8", "d9a9b8"),
              pine="9f6f91", hut=("8f6184", "a07293", "c391a8"), window="fff0c4", smoke="fff4ee",
              meadow=("b9879f", "aa7894", "d3a0b2"), grass="c695aa", fence=("9a6c8e", "8e6184", "c391a8"), near=("8a5d80", "ab7b98")),
    dawn=dict(sky=((0, "ccdbea"), (.26, "d3e1ea"), (.46, "dde5e6"), (.6, "e9e2d8"), (.7, "f0dbc6"), (.77, "f5d2b2"), (.83, "f9cba0")),
              stars=0, river=("ffffff", .4), clouds="fffaf2", glow=(96, .85, 105, "fff0cc", .6), mist=.16,
              ranges=(("adc2d0", "d8dcd8"), ("98b2c0", "bccbcc")), crest="e6eef2", hill=("83a29c", "97b2aa", "b3c8c0"),
              pine="6f918c", hut=("64857f", "76968f", "9db8b0"), window="fff0c4", smoke="ffffff",
              meadow=("8fae9f", "80a092", "b0c8b8"), grass="a2bdad", fence=("6d8f86", "62847c", "9db8b0"), near=("5f827a", "83a29c")))
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def rgb(c):
    return tuple(int(c[i:i+2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(round(x+(y-x)*t) for x, y in zip(a, b))


def rand(x, y, seed=0):
    n = (x*374761393+y*668265263+seed*2147483647) & 0xffffffff
    n = ((n ^ (n >> 13))*1274126177) & 0xffffffff
    return ((n ^ (n >> 16)) & 65535)/65535


def noise(x, y, seed):
    """Smooth, 0 to 1."""
    i, j = math.floor(x), math.floor(y)
    u, v = x-i, y-j
    u, v = u*u*(3-2*u), v*v*(3-2*v)
    top = rand(i, j, seed)*(1-u)+rand(i+1, j, seed)*u
    low = rand(i, j+1, seed)*(1-u)+rand(i+1, j+1, seed)*u
    return top*(1-v)+low*v


def cloudy(x, y, seed):
    return noise(x, y, seed)*.55+noise(x*2.1, y*2.1, seed+1)*.3+noise(x*4.3, y*4.3, seed+2)*.15


def level(t, x, y, steps):
    """One of a few levels. The way from one to the next is dithered."""
    t = max(0, min(1, t))*steps
    return min(steps, int(t)+(t-int(t) > (BAYER[y % 4][x % 4]+.5)/16))/steps


def sky(f, tones=SKY):
    for (a, one), (b, two) in zip(tones, tones[1:]):
        if f <= b:
            return mix(rgb(one), rgb(two), (f-a)/(b-a))
    return rgb(tones[-1][1])


def ridge(x, base, height, seed, wide):
    return round(base-height*(cloudy(x/wide, seed*7.7, seed)-.5)*2)


def draw(hour="night", hours=HOURS):
    of = hours[hour]
    g = [[None]*W for _ in range(H)]
    end = SKY[-1][0]

    # The sky: calm bands, a faint river of stars from the left up to the right.
    for y in range(H):
        for x in range(W):
            c = sky(level(y/H/end, x, y, BANDS)*end, of["sky"])
            if of["glow"]:
                gx, gy, far, tone, much = of["glow"]
                c = mix(c, rgb(tone), level(1-math.hypot((x-gx)/far, (y/H-gy)/.3), x, y, 12)*much)
            away = ((y-H*.47)+(x-W*.02)*.47)/math.hypot(1, .47)
            cloud = max(0, cloudy(x/34, y/22, 5)-.27)*1.7*math.exp(-(away/23)**2)
            g[y][x] = mix(c, rgb(of["river"][0]), level(cloud, x, y, 5)*of["river"][1])
            river = math.exp(-(away/26)**2)
            if y < H*.7 and rand(x, y, 9) > 1-(.0009+.0045*river)*of["stars"]:
                shine = rand(x, y, 10)
                tone = "8f94d2" if shine > .8 else "7276b8" if shine > .45 else "575c9c"
                g[y][x] = mix(g[y][x], rgb(tone), min(1, 1.5-y/H*1.6))
    # Thin clouds just above the horizon. They thin out to all sides.
    for cx, cy, long, high, seed in ((262, 157, 60, 3.2, 1), (60, 166, 46, 2.6, 2), (338, 170, 40, 2.4, 3), (156, 172, 34, 2, 4)):
        for y in range(round(cy-high*1.6), round(cy+high*1.6)+1):
            for x in range(max(0, cx-long), min(W, cx+long)):
                thin = 1-((x-cx)/long)**2-((y-cy)/high/1.5)**2
                t = thin*(cloudy(x/13+seed*9, y/1.7, 40+seed)*1.7-.35)
                if t > 0:
                    g[y][x] = mix(g[y][x], rgb(of["clouds"]), level(t, x, y, 4)*.42)

    # Two far ranges. Mist lies at their feet.
    for (base, height, seed, wide), (top, foot) in zip(((.80, 15, 21, 60), (.853, 13, 33, 44)), of["ranges"]):
        for x in range(W):
            crest = ridge(x, H*base, height, seed, wide)
            for y in range(crest, H):
                g[y][x] = mix(rgb(top), rgb(foot), level((y-crest)/(H*of["mist"]), x, y, 5))
            g[crest][x] = mix(rgb(top), rgb(of["crest"]), .30)

    # The hill with the pines and the hut.
    hill = [ridge(x, H*.90, 11, 47, 86) for x in range(W)]
    for x in range(W):
        for y in range(hill[x], H):
            g[y][x] = mix(rgb(of["hill"][0]), rgb(of["hill"][1]), level((y-hill[x])/16, x, y, 3))
        g[hill[x]][x] = rgb(of["hill"][2])

    def pine(x, foot, tall, tone, light):
        for j in range(tall):
            half = 0 if j < 2 else round((j % 4+1)*.55+j*.17)
            for i in range(-half, half+1):
                a, b = x+i, foot-tall+j
                if 0 <= a < W and 0 <= b < H:
                    g[b][a] = rgb(light) if light and i == -half and half else rgb(tone)
        for j in range(2):
            if 0 <= x < W:
                g[foot+j][x] = rgb(tone)

    for x, tall in ((3, 13), (9, 9), (14, 15), (20, 10), (88, 9), (94, 14), (99, 11), (104, 17), (110, 12), (117, 8),
                    (206, 8), (212, 12), (217, 16), (223, 10), (229, 13), (236, 7)):
        pine(x, hill[x]+1, tall, of["pine"], None)

    # A hut with one window, and its smoke.
    hx, hy = 290, min(hill[290:304])+2
    wall, roof, edge = map(rgb, of["hut"])
    for j in range(6):
        for i in range(1, 14):
            g[hy-j][hx+i] = wall
    for j in range(6):
        for i in range(j, 15-j):
            g[hy-6-j][hx+i] = edge if i == j or j == 5 else roof
    for j in range(3):
        g[hy-11-j][hx+10] = g[hy-11-j][hx+11] = wall
    for j, i in ((-2, 5), (-2, 6), (-3, 5), (-3, 6)):
        g[hy+j][hx+i] = rgb(of["window"] or of["hut"][2])
    for j in range(1, 5 if of["window"] else 1):        # its light on the grass
        for i in range(-3, 6):
            t = max(0, 1-math.hypot(i*.6, j-1)/4)*.3
            if hy+j < H:
                g[hy+j][hx+5+i] = mix(g[hy+j][hx+5+i], rgb("e9a56a"), level(t, i, j, 5))
    for n in range(17):
        i = 10+n*.28+1.3*math.sin(n*.55)
        g[hy-15-n][hx+round(i)] = mix(g[hy-15-n][hx+round(i)], rgb(of["smoke"]), max(0, .38-.021*n))

    # The meadow in front, with a fence that comes from the left.
    near = [ridge(x, H*.958, 5, 77, 120) for x in range(W)]
    for x in range(W):
        for y in range(near[x], H):
            g[y][x] = mix(rgb(of["meadow"][0]), rgb(of["meadow"][1]), level((y-near[x])/9, x, y, 3))
        g[near[x]][x] = rgb(of["meadow"][2])
        if rand(x, 4, 81) > .72:
            g[near[x]-1][x] = rgb(of["grass"])
            if rand(x, 5, 81) > .7:
                g[near[x]-2][x] = rgb(of["grass"])
    for x in range(6, 176, 13):
        for rail in (4, 7):
            for i in range(13):
                a = x+i
                y = round(near[x]+(near[min(W-1, x+13)]-near[x])*i/13)-rail
                if x < 163:
                    g[y][a] = rgb(of["fence"][0])
        for j in range(9):
            g[near[x]-j][x] = g[near[x]-j][x+1] = rgb(of["fence"][1])
        g[near[x]-9][x] = g[near[x]-9][x+1] = rgb(of["fence"][2])
    for x, tall in ((352, 34), (366, 45), (378, 30), (341, 19)):
        pine(x, near[x]+2, tall, *of["near"])
    return g


def haze(g):
    """For the light look: everything keeps its colour and becomes pale, the dark things most."""
    done = {}
    def pale(c):
        if c not in done:
            light = (.2126*c[0]+.7152*c[1]+.0722*c[2])/255
            want = .82+.17*max(0, min(1, (light-.42)/.54))
            t = max(0, (want-light)/(1-light)) if light < 1 else 0
            done[c] = mix(c, (255, 255, 255), t*.97)
        return done[c]
    return [[pale(c) for c in row] for row in g]


def png(g, path, scale=PIXEL):
    colours = sorted({c for row in g for c in row})
    shades = 256
    while len(colours) > shades:        # merge what the eye cannot tell apart
        g = [[tuple(v//3*3 for v in c) for c in row] for row in g] if len(colours) < 1200 else \
            [[tuple(v//4*4 for v in c) for c in row] for row in g]
        fewer = sorted({c for row in g for c in row})
        if len(fewer) == len(colours):
            break
        colours = fewer
    deep = len(colours) > shades
    index = {c: i for i, c in enumerate(colours)}
    raw = bytearray()
    for row in g:
        line = b"\0"+(b"".join(bytes(c)*scale for c in row) if deep else bytes(index[c] for c in row for _ in range(scale)))
        raw += line*scale
    chunk = lambda kind, data: struct.pack(">I", len(data))+kind+data+struct.pack(">I", zlib.crc32(kind+data))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR", struct.pack(">IIBBBBB", W*scale, H*scale, 8, 2 if deep else 3, 0, 0, 0)))
        if not deep:
            f.write(chunk(b"PLTE", b"".join(map(bytes, colours))))
        f.write(chunk(b"IDAT", zlib.compress(bytes(raw), 9))+chunk(b"IEND", b""))
    return len(colours)


if __name__ == "__main__":
    if sys.argv[1] == "--phone":        # one drawn pixel is one pixel of the file, the app enlarges it
        for look, hours in (("dark", HOURS), ("light", PALE)):
            for hour in hours:
                g = draw(hour, hours)
                png(g if look == "dark" else haze(g), f"{sys.argv[2]}/pasture-{hour}-{look}.png", 1)
    else:
        print(png(draw(*sys.argv[2:]), sys.argv[1]), "colours")
