"""Plain text for display. What a program hides with SGR 8 becomes blanks."""
import re
import unicodedata


UNPRINTABLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
CONTROL = re.compile(
    r"(?:\x1b\[|\x9b)(?P<sgr>[0-9:;]*)m"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b[ -/]*[@-~]"
    r"|" + UNPRINTABLE.pattern
)


def _conceal(hidden, params):
    # A zero or 28 in an RGB triplet or a palette index is not a reset.
    # Colon-separated subparameters belong to their leading attribute.
    codes = iter(params.split(";"))
    for field in codes:
        code, colon, _ = field.partition(":")
        code = code.lstrip("0") or "0"
        if code in ("38", "48", "58") and not colon:
            mode = next(codes, "").lstrip("0")
            if mode not in ("2", "5"):
                return True  # ambiguous colour payload, wait for another SGR
            for _ in range(3 if mode == "2" else 1):
                next(codes, None)
        elif code == "8":
            hidden = True
        elif code in ("0", "28"):
            hidden = False
    return hidden


def _width(s):
    if s.isascii():
        return len(s)
    # Count terminal cells, including joined emoji and combining accents.
    s = re.sub(r"[\U0001f1e6-\U0001f1ff]{2}|[^\s]\ufe0f", "🌐", s)
    s = re.sub(r"\u200d.|[\U0001f3fb-\U0001f3ff]", "", s)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in s if unicodedata.category(c) not in ("Mn", "Me", "Cf"))


def plain(text):
    """Herdr writes the attributes of every row anew, also at the start of a
    window that begins inside of hidden text. So a row without a sign of its
    own is visible, and plain output needs no colour to be kept.
    """
    if "\x1b" not in text and "\x9b" not in text and "\x9d" not in text:
        return UNPRINTABLE.sub("", text)
    hidden = False
    result = []
    start = 0

    def append(part):
        if hidden:
            # A tab is already blank. Keep its alignment at the viewer's
            # tab stops, even when the hidden run starts mid-row.
            part = re.sub(r"[^\n\t]+", lambda m: " " * _width(m[0]), part)
        result.append(part)

    for match in CONTROL.finditer(text):
        append(text[start:match.start()])
        start = match.end()
        if match["sgr"] is not None:
            hidden = _conceal(hidden, match["sgr"])
    append(text[start:])
    return "".join(result)
