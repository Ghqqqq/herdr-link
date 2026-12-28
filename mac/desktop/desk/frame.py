"""What every page behind the home shares: title, way back, key hints, meters."""
import look
from paint import BAD, DIM, INK, QUIET, RULE, width


# How a new session starts, in the words of the phone. See docs/protocol-v2.md, "access."
ACCESS = look.ACCESS | dict(mixed=("分别设定", "每个助手不一样，按 , 去看"))


def access(c, d, x, y, room):
    """The key and the word that switch it, as short as the room asks for. Returns the column behind it, or x."""
    word = ACCESS[d.access][0]
    word = next((w for w in (word, word[2:]) if width(w)+2 <= room), None)
    return c.key(x, y, "P", word, "access") if word else x


def page(c, d, title, hint=""):
    """Frame of every page behind the home. Returns the left edge, first row and width."""
    pad = 5 if c.w >= 132 else 3 if c.w >= 90 else 2
    w = min(c.w-2*pad, 104)
    y = 0 if c.h < 20 else 1
    c.pad = c.w-pad-w
    c.put(pad, y, title, INK, bold=True)
    if hint and w >= 60:
        c.put(pad+width(title)+3, y, hint, QUIET, n=w-width(title)-16)
    c.key(pad+w-8, y, "Esc", "返回", "esc")
    return pad, y+2, w


def hints(c, d, x, w, items):
    y = c.h-1 if c.h < 24 else c.h-2
    if d.msg:
        c.put(x, y, d.msg, INK, bold=True, n=w)
        return y
    for key, text, act in items:
        if x+width(key+text)+1 > w+4:
            break
        x = c.key(x, y, key, text, act)+3
    return y


def meter(c, x, y, w, left):
    """What is left of an allowance. Below 15 percent it changes colour, as on the phone."""
    if w < 5 or left is None:
        return
    full = round(w*left/100)
    c.put(x, y, "━"*full, BAD if left < 15 else DIM)
    c.put(x+full, y, "━"*(w-full), RULE)
