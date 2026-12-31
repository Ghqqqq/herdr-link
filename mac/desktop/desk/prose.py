"""An answer as rows of a terminal: Markdown with headings, lists, code, tables and links that can be read.

Pure: text and a width in, rows out. A row is a list of (text, colour, bold). Nothing is left out: what is too long
goes on in the next row.
"""
import re

from glyphs import clusters, exact, lines, width
from paint import ACCENT, ADD, BAD, DIM, INK, MORE, QUIET, RULE

FENCE = re.compile(r"\s*(`{3,}|~{3,})\s*([\w+#.-]*)")
HEAD = re.compile(r" {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
DRAFT = re.compile(r"\s*:::writing(?:\{(.*)\})?\s*$")
NAMED = re.compile(r"""(?:^|\s)(?:title|subject)\s*=\s*(["'])((?:\\.|(?!\1)[^\\])+)\1""")
RULER = re.compile(r"\s*([-*_])(?:\s*\1){2,}\s*$")
ITEM = re.compile(r"(\s*)([-*+•]|\d{1,3}[.)])\s+(?:\[([ xX])\]\s+)?(.*)")
QUOTE = re.compile(r"\s*>\s?(.*)")
EDGE = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
SPLIT = re.compile(r"(?<!\\)\|")
INLINE = re.compile(
    r"(?P<tick>`+)(?P<code>.+?)(?<!`)(?P=tick)(?!`)"
    r"|\*\*\*(?=\S)(?P<both>[^*]+)(?<=\S)\*\*\*"
    r"|\*\*(?=\S)(?P<bold>(?:(?!\*\*).)+)(?<=\S)\*\*"
    r"|~~(?=\S)(?P<gone>(?:(?!~~).)+)(?<=\S)~~"
    r"|(?<![\w*])\*(?=[^\s*])(?P<star>[^*]+?)(?<=[^\s*])\*(?![\w*])"
    r"|(?<![\w_])_(?=[^\s_])(?P<line>[^_]+?)(?<=[^\s_])_(?![\w_])"
    r"|!?\[(?P<name>[^\[\]]*)\]\(<?(?P<to>[^\s<>()]*(?:\([^\s<>()]*\)[^\s<>()]*)*)>?(?:\s+\"[^\"]*\")?\)"
    r"|<(?P<bare>https?://[^\s<>]+)>"
    r"|(?P<url>https?://[^\s<>()\[\]`，。；、！？）」]*[^\s<>()\[\]`，。；、！？）」.,:;!?'\"*])"
    r"|\\(?P<plain>[\\`*_{}\[\]()#+.!|<>~-])")
WEB = re.compile(r"(?:https?|mailto):", re.I)
NARROW = 6          # cells. A column of a table is not made narrower


def answered(items):
    """The place of the person's last message that has an answer, or None. items: as the bridge sends a conversation."""
    found = False
    for i in range(len(items)-1, -1, -1):
        kind = items[i].get("kind")
        found = found or kind == "assistant" and bool((items[i].get("text") or "").strip())
        if kind == "user" and found:
            return i
    return None


def target(name, to):
    """What has to be added to the words of a link so that one knows where it leads."""
    if WEB.match(to):
        return "" if name in (to, to.partition(":")[2].strip("/")) else to
    path, _, line = to.removeprefix("file://").partition("#")
    leaf = path.rstrip("/").rpartition("/")[2]
    if not leaf or leaf in name:
        return ""
    return path+(":"+line[1:].partition("-")[0] if re.match(r"L\d", line) else "")


def spans(text, tone=INK, bold=False):
    """The pieces of one line, without its marks."""
    out, at = [], 0
    for m in INLINE.finditer(text):
        out.append((text[at:m.start()], tone, bold))
        at = m.end()
        if m["code"] is not None:
            code = m["code"]
            code = code[1:-1] if len(code) > 2 and code[0] == code[-1] == " " and code.strip() else code
            out.append((code, ACCENT, bold))
        elif m["to"] is not None:
            name = "".join(piece[0] for piece in spans(m["name"])) or m["to"]
            out.append((name, ACCENT, bold))
            more = target(name, m["to"])
            if more:
                out += [(" ", tone, False), (more, QUIET, False)]
        elif m["bare"] or m["url"]:
            out.append((m["bare"] or m["url"], ACCENT, bold))
        elif m["plain"]:
            out.append((m["plain"], tone, bold))
        else:
            strong = m["both"] or m["bold"]
            out += spans(strong or m["gone"] or m["star"] or m["line"], tone, bold or bool(strong))
    out.append((text[at:], tone, bold))
    return [piece for piece in out if piece[0]]


def join(parts):
    """Characters of the same look become one piece."""
    out = []
    for text, _, *look in parts:
        if out and out[-1][1] == look:
            out[-1][0].append(text)
        else:
            out.append(([text], look))
    return [("".join(text), *look) for text, look in out]


def wrap(pieces, w, first=(), rest=None):
    """Rows of w cells. first stands before the first one, rest before the others."""
    lead = [first, first if rest is None else rest]
    room = w-sum(width(piece[0]) for piece in first)
    parts = [(text, size, tone, bold) for piece, tone, bold in pieces for text, size in clusters(piece)]
    out = []
    for i, (line, _) in enumerate(lines(parts, room, len(parts))):
        while line and line[-1][0] == " ":
            line.pop()
        out.append([*lead[bool(i)], *join(line)])
    return out


def code(rows, kind, w):
    """Exactly as it is written. A sign says where a line goes on."""
    out = []
    for text in rows:
        tone = DIM
        if kind in ("diff", "patch"):
            tone = ADD if text.startswith("+") else BAD if text.startswith("-") else QUIET if text.startswith("@") else DIM
        for line, more in exact(text.expandtabs(4).rstrip(), w-3):
            out.append([("▏ ", RULE, False), (line, tone, False)]+([(MORE, QUIET, False)] if more else []))
    return out


def cells(line):
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") and not line.endswith("\\|") else line
    return [re.sub(r"\s*<br\s*/?>\s*", " ", cell.strip().replace("\\|", "|")) for cell in SPLIT.split(line)]


def table(head, edge, body, w):
    """Columns that fit, with long cells on several rows. Too many of them become one line each."""
    n = len(head)
    right = [cell.endswith(":") and not cell.startswith(":") for cell in edge]+[False]*n
    rows = [[spans(cell, INK, not i) for cell in (row+[""]*n)[:n]] for i, row in enumerate([head, *body])]
    size = lambda pieces: sum(width(piece[0]) for piece in pieces)
    widths = [max(1, *(size(row[i]) for row in rows)) for i in range(n)]
    gap = 3 if sum(widths)+3*(n-1) <= w else 2
    room = w-gap*(n-1)
    if n > 1 and room < NARROW*n:
        out = []
        for row in rows[1:]:
            out += [[]] if out else []
            for name, value in zip(head, row):
                if value:
                    lead = [(name+"  ", QUIET, False)] if width(name) < w//2 else []
                    out += wrap(value, w, lead, [("  ", INK, False)])
        return out
    while sum(widths) > room:
        i = widths.index(max(widths))
        others = sorted(widths)[-2] if n > 1 else 0
        widths[i] = max(NARROW if n > 1 else 1, min(widths[i]-1, max(others, widths[i]-(sum(widths)-room))))
    out = []
    for i, row in enumerate(rows):
        parts = [wrap(cell, widths[k]) for k, cell in enumerate(row)]
        for j in range(max(map(len, parts))):
            line = []
            for k, part in enumerate(parts):
                piece = part[j] if j < len(part) else []
                free = widths[k]-size(piece)
                blank = [(" "*free, INK, False)] if free > 0 else []
                line += [*blank, *piece] if right[k] else [*piece, *blank]
                line += [(" "*gap, INK, False)] if k < n-1 else []
            while line and not line[-1][0].strip():
                line.pop()
            out.append(line)
        if not i:
            out.append([("─"*(sum(widths)+gap*(n-1)), RULE, False)])
    return out


def undraft(source):
    """ChatGPT's desktop app has its assistants write `:::writing{variant="email" subject="…"}` above a text for
    somebody else and `:::` below. Here the title stands above it, and nothing below."""
    out, fence, inside = [], None, False
    for line in source:
        mark = FENCE.match(line)
        if fence:
            fence = None if re.match(r"\s*"+re.escape(fence)+r"+\s*$", line) else fence
        elif mark:
            fence = mark[1]
        elif inside and re.match(r"\s*:{3,}\s*$", line):
            inside, line = False, ""
        elif not inside and (m := DRAFT.match(line)):
            inside, name = True, NAMED.search(m[1] or "")
            line = "## "+re.sub(r"\\(.)", r"\1", name[2]) if name else ""
        out.append(line)
    return out


def rows(text, w, tone=INK):
    """All of it in w cells."""
    w, out, source, i = max(8, w), [], text.replace("\r\n", "\n").split("\n"), 0
    source = undraft(source) if ":::writing" in text else source

    def gap():
        if out and out[-1]:
            out.append([])
    while i < len(source):
        line = source[i]
        i += 1
        if m := FENCE.match(line):
            end = next((k for k in range(i, len(source)) if re.match(r"\s*"+re.escape(m[1])+r"+\s*$", source[k])), len(source))
            inside = source[i:end]
            left = min((len(s)-len(s.lstrip(" ")) for s in inside if s.strip()), default=0)
            left = min(left, len(line)-len(line.lstrip(" ")))       # a block in a list is indented as a whole
            out += code([s[left:] for s in inside], m[2].lower(), w)
            i = end+1
        elif "|" in line and i < len(source) and "|" in source[i] and EDGE.match(source[i]) and \
                len(cells(line)) == len(cells(source[i])):
            end = next((k for k in range(i+1, len(source)) if "|" not in source[k]), len(source))
            gap()
            out += table(cells(line), cells(source[i]), [cells(s) for s in source[i+1:end]], w)
            out.append([])
            i = end
        elif not line.strip():
            gap()
        elif m := HEAD.match(line):
            gap()
            out += wrap(spans(m[2], INK, True), w)
            while i < len(source) and not source[i].strip():
                i += 1          # a heading belongs to what follows
        elif RULER.match(line):
            gap()
            out += [[("─"*min(w, 24), RULE, False)], []]
        elif m := QUOTE.match(line):
            bar = [("▏ ", QUIET, False)]
            out += wrap(spans(m[1], DIM), w, bar)
        elif m := ITEM.match(line):
            deep = min(len(m[1].expandtabs(4)), w//3)
            sign = "•" if m[2] in "-*+•" else m[2]
            box = {" ": "○ ", "x": "✓ "}.get((m[3] or "").lower(), "")
            lead = [(" "*deep+(box or sign+" "), QUIET, False)]
            out += wrap(spans(m[4], tone), w, lead, [(" "*width(lead[0][0]), INK, False)])
        else:
            deep = min(len(line)-len(line.lstrip()), w//3)
            lead = [(" "*deep, INK, False)] if deep else []
            out += wrap(spans(line.strip(), tone), w, lead)
    while out and not out[-1]:
        out.pop()
    while out and not out[0]:
        out.pop(0)
    return out
