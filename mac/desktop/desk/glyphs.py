"""The only source of character widths.

Herdr 0.9.5 and Ghostty 1.4 (grapheme-width-method = unicode) agree on the
clusters that are let through here. Whatever they could count differently, or
what could hide or reorder text, is replaced by a simple character.
"""
from functools import lru_cache, wraps
import unicodedata as ud

ODD = "\ufffd"
ON, GAP = "↩", "␣"       # the line goes on below. A blank that nothing follows
JOIN, TEXT, PICTURE, KEYCAP = "\u200d", "\ufe0e", "\ufe0f", "\u20e3"
SKIN = ("\U0001f3fb", "\U0001f3ff")
# Characters below U+1F000 that become a two cell picture with U+FE0F.
PICTURES = set("©®‼⁉™ℹ↔↕↖↗↘↙↩↪⌚⌛⌨⏏⏩⏪⏫⏬⏭⏮⏯⏰⏱⏲⏳⏸⏹⏺Ⓜ▪▫▶◀◻◼◽◾☀☁☂☃☄☎☑☔☕☘☝☠☢☣☦☪☮☯☸☹☺♀♂"
               "♈♉♊♋♌♍♎♏♐♑♒♓♟♠♣♥♦♨♻♾♿⚒⚓⚔⚕⚖⚗⚙⚛⚜⚠⚡⚧⚪⚫⚰⚱⚽⚾⛄⛅⛈⛎⛏⛑⛓⛔⛩⛪⛰⛱⛲⛳⛴⛵⛷⛸⛹⛺⛽"
               "✂✅✈✉✊✋✌✍✏✒✔✖✝✡✨✳✴❄❇❌❎❓❔❕❗❣❤➕➖➗➡➰➿⤴⤵⬅⬆⬇⬛⬜⭐⭕〰〽㊗㊙")
SKINNED = set("☝⛹✊✋✌✍")

def kept(size):
    """A cache for short texts. A long one is worked out again, because thousands of them would fill the memory."""
    def wrap(work):
        cached = lru_cache(size)(work)

        @wraps(work)
        def call(s, *more):
            return (cached if len(s) <= 200 else work)(s, *more)
        return call
    return wrap


@lru_cache(16384)
def _single(c):
    """Width of one character that stands alone, 0 for a mark, None when it must not be shown."""
    kind = ud.category(c)
    if kind[0] == "C" or kind in ("Zl", "Zp"):
        return None
    if kind in ("Mn", "Me"):
        # A virama joins letters, which terminals count differently.
        return 0 if ud.combining(c) != 9 else None
    if kind == "Mc" or c in "\u0e33\u0eb3" or "\u1160" <= c <= "\u11ff" or "\ud7b0" <= c <= "\ud7fb":
        return None
    if "\U0001f1e6" <= c <= "\U0001f1ff" or SKIN[0] <= c <= SKIN[1]:
        return None
    return 2 if ud.east_asian_width(c) in ("W", "F") else 1


def _picture(s, i):
    """End of the emoji that starts at i, and whether it is two cells wide."""
    c = s[i]
    if _single(c) is None or not (c in PICTURES or (c >= "\U0001f000" and ud.category(c) == "So")):
        return i, False
    end = i+1
    wide = _single(c) == 2
    if s[end:end+1] == PICTURE:
        end, wide = end+1, True
    elif SKIN[0] <= s[end:end+1] <= SKIN[1] and len(s[end:end+1]) and (c in SKINNED or c >= "\U0001f000"):
        end, wide = end+1, True
    return end, wide


def _next(s, i):
    c = s[i]
    if c in "0123456789#*" and s[i+1:i+3] == PICTURE+KEYCAP:
        return s[i:i+3], 2, i+3
    pair = s[i:i+2]
    if len(pair) == 2 and all("\U0001f1e6" <= x <= "\U0001f1ff" for x in pair):
        return pair, 2, i+2
    end, wide = _picture(s, i)
    if end > i:
        if c == "\U0001f3f4" and "\U000e0020" <= s[end:end+1] <= "\U000e007e":
            stop = end
            while "\U000e0020" <= s[stop:stop+1] <= "\U000e007e":
                stop += 1
            if s[stop:stop+1] == "\U000e007f":
                return s[i:stop+1], 2, stop+1
        while wide and s[end:end+1] == JOIN and end+1 < len(s):
            after, _ = _picture(s, end+1)
            if after == end+1:
                break
            end = after
        return s[i:end], 2 if wide else _single(c), end
    size = _single(c)
    if size is None or size == 0:
        return ODD, 1, i+1
    end = i+1
    while end < len(s) and _single(s[end]) == 0 and s[end] not in (TEXT, PICTURE, KEYCAP):
        end += 1
    return s[i:end], size, end


ASCII = {chr(c): (chr(c), 1) for c in range(32, 127)}


@lru_cache(4096)
def _pair(text, size):
    """The same character is the same object in every text."""
    return text, size


@kept(2048)
def clusters(s):
    """The text as a tuple of (what to print, cells). Marks stay with their letter."""
    if s.isascii() and s.isprintable():
        return tuple(map(ASCII.__getitem__, s))
    s = ud.normalize("NFC", s.replace(TEXT, ""))
    out, i = [], 0
    while i < len(s):
        if s[i] in "\t\n":
            out.append((" ", 1))
            i += 1
            continue
        if s[i] in (PICTURE, KEYCAP):       # left over behind something that is no picture
            if s[i] == KEYCAP:
                out.append((ODD, 1))
            i += 1
            continue
        text, size, i = _next(s, i)
        out.append(_pair(text, size))
    return tuple(out)


@kept(4096)
def width(s):
    if s.isascii() and s.isprintable():
        return len(s)
    return sum(size for _, size in clusters(s))


def faithful(s):
    """Whether every character is printed as it is, and can be seen. Decisions need that.

    The two signs of the home must not occur, and no blank but the plain one.
    """
    return ("".join(text for text, _ in clusters(s)) == s and ODD not in s and ON not in s and GAP not in s
            and (s.isascii() or not any(ud.category(c) == "Zs" for c in s if c != " ")))


def fit(s, n, middle=False):
    """Shorten to n cells. An ellipsis marks what is missing."""
    if n < 1:
        return ""
    if width(s) <= n:
        return s
    parts = clusters(s)
    tail, keep = "", n-1
    if middle and n >= 9:
        keep = (n-1)//2
        room = n-1-keep
        for text, size in reversed(parts):
            if room < size:
                break
            tail = text+tail
            room -= size
        keep += room
    head = ""
    for text, size in parts:
        if keep < size:
            break
        head += text
        keep -= size
    return head.rstrip()+"…"+tail


CLOSING = frozenset("，。、；：？！）」』》”…,.;:?!)")
OPENING = frozenset("（「『《“")


def lines(parts, n, outside=0):
    """(line, whether it goes on) for the characters of one line: (what to print, cells, and whatever the caller
    adds). Together the lines are the characters, with every blank.

    outside: how many blanks may stand behind the n cells at the end of a line.
    """
    n = max(2, n)
    line, size, gap, solid = [], 0, 0, False        # gap: where the line can be broken
    for part in parts:
        text, k = part[:2]
        if size+k > n+(outside if text == " " else 0):
            if not gap or sum(p[1] for p in line[gap:]) > n*3//5:
                # Chinese text may break anywhere, but no line starts with closing punctuation.
                gap = len(line)-1 if text in CLOSING and len(line) > 1 else len(line)
            yield line[:gap], True
            line = line[gap:]
            size, gap, solid = sum(p[1] for p in line), 0, bool(line)
        # A name of a file between Chinese words begins where it can stay whole.
        word = k == 1 and line and line[-1][1] == 2 and line[-1][0] not in OPENING and text not in CLOSING and text != " "
        line.append(part)
        size += k
        solid = solid or text != " "
        gap = len(line) if text == " " and solid else 0 if k == 2 else len(line)-1 if word else gap
    yield line, False


def _wrap(s, n, outside):
    for line, more in lines(clusters(s), n, outside):
        yield "".join(t for t, _ in line), more


def places(s):
    """(what to print, cells, begin, end) for every character of one line, as a cursor goes through them."""
    out, i = [], 0
    while i < len(s):
        text, size, end = _next(s, i)
        out.append((text, size, i, end))
        i = end
    return out


@kept(1024)
def fold(s, n):
    """Wrap to n cells. Break at spaces, so that an option like --force stays whole."""
    return tuple(line.rstrip(" ") for part in s.replace("\t", "    ").split("\n") for line, _ in _wrap(part, n, len(part)))


@kept(1024)
def exact(s, n):
    """One line of text in n cells, so that nothing of it is lost, not even a blank.

    Returns (what to print, whether it goes on). ON belongs behind a line that goes on. Blanks at the very
    end are printed as GAP.
    """
    bare = s.rstrip(" ")
    text = bare+GAP*(len(s)-len(bare))
    return ((text, False),) if width(text) <= n else tuple(_wrap(text, n-2, 1))
