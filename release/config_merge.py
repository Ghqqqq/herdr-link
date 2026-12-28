"""Patch shipped settings in place. Never serialize an entire user TOML document."""
import json
from pathlib import Path
import re
import tomllib

from probe import require

# What earlier releases have shipped, oldest first. Only a setting that still has one of these
# values may change. Everything else is the user's own.
SHIPPED = [Path(__file__).with_name(name).read_text() for name in ("config-v2.toml", "config-v3.toml")]
BASELINE = SHIPPED[0]
COLORS = ("sidebar_bg", "active_row_bg", "selection_bg", "surface0", "surface1", "surface_dim", "overlay0", "overlay1",
          "text", "subtext0", "accent", "yellow", "red", "teal", "green", "mauve")
SETTINGS = [("theme.custom", name) for name in COLORS] + [
    ("ui", "status_indicators"), ("ui", "pane_outer_borders"),
    ("ui.sidebar.agents", "rows"), ("ui.sidebar.spaces", "rows")]


def table(data, section):
    for name in section.split("."):
        data = data.get(name, {}) if isinstance(data, dict) else {}
    return data if isinstance(data, dict) else {}


def rows_in_shipped_file(text, section):
    # Only used on the shipped templates, never to parse the user's file.
    block = text.split("[" + section + "]", 1)[1].split("rows = [\n", 1)[1].split("\n]", 1)[0]
    return [s.strip() for s in block.splitlines()]


def replace_lines(text, edits):
    # Match whole old lines. Keep indentation, comments, CRLF and the final newline.
    # A rows array is one setting. Abandon all edits if even one line is ambiguous.
    # A replacement is a list of lines. An empty one removes the line, unless it carries a comment.
    lines = text.splitlines(keepends=True)
    found = []
    for pattern, replacement in edits:
        matcher = re.compile(r"^([ \t]*" + pattern + r")(?P<rest>[ \t]*(?:#[^\r\n]*)?(?P<end>\r?\n)?)\Z")
        hits = [(i, m) for i, line in enumerate(lines) if (m := matcher.match(line))]
        if len(hits) != 1:
            return None
        found.append((*hits[0], replacement))
    for i, match, replacement in found:     # a row may move to where another one was
        start, end = match.span("old")
        if not replacement:
            if "#" in match["rest"]:
                return None
            lines[i] = ""
            continue
        first, *more = replacement
        if more and not match["end"]:
            return None
        head = match[0][:start]
        lines[i] = head + first + match[0][end:] + "".join(head + line + match["end"] for line in more)
    return "".join(lines)


def row_edits(old, new):
    """Each old line with what stands there afterwards. The number of rows may differ."""
    pairs = [[a, [b]] for a, b in zip(old, new)] + [[a, []] for a in old[len(new):]]
    pairs[-1][1] += new[len(old):]
    return [(r"(?P<old>" + re.escape(a) + ")", b) for a, b in pairs]


def literal(value):
    require(isinstance(value, bool) or isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}|[a-z]+", value),
            "主题取值无效。")
    return json.dumps(value)


def insert_line(text, section, line):
    """The line behind the last setting of this table, written like its neighbours."""
    lines = text.splitlines(keepends=True)
    heads = [i for i, s in enumerate(lines) if re.match(r"[ \t]*\[" + re.escape(section) + r"\][ \t]*(#.*)?\r?\n?\Z", s)]
    if len(heads) != 1:
        return None
    at = heads[0]
    for i in range(at + 1, len(lines)):
        if re.match(r"[ \t]*\[", lines[i]):
            break
        if re.match(r"[ \t]*[A-Za-z0-9_]+[ \t]*=", lines[i]):
            at = i
    end = "\r\n" if "\r\n" in text else "\n"
    if not lines[at].endswith("\n"):
        lines[at] += end
    lines.insert(at + 1, line + end)
    return "".join(lines)


def own_palette(data, shipped):
    """Whether the user has another theme or a colour of their own. Then nothing is added to the file."""
    if table(data, "theme").get("name") not in [table(s, "theme").get("name") for s in shipped]:
        return True
    colours = table(data, "theme.custom")
    return any(colours.get(k) not in [table(s, "theme.custom").get(k) for s in shipped] for k in COLORS)


def update_appearance(text, template, expected, target):
    shipped = [tomllib.loads(s) for s in SHIPPED]
    # Asked about the file as it was before the first change.
    own = own_palette(expected, [*shipped, target])
    replaced = kept = 0
    for section, key in SETTINGS:
        settings = table(expected, section)
        after = table(target, section).get(key)
        now = settings.get(key)
        known = [i for i, s in enumerate(shipped) if table(s, section).get(key) == now]
        if after is None or now == after or not known:
            kept += now is not None
            continue
        candidate = None
        if now is None:
            # An earlier release did not have this setting, so nobody has removed it.
            if settings and not own:
                candidate = insert_line(text, section, f"{key} = {literal(after)}")
        elif key == "rows":
            edits = row_edits(rows_in_shipped_file(SHIPPED[known[0]], section), rows_in_shipped_file(template, section))
            candidate = replace_lines(text, edits)
        else:
            candidate = replace_lines(text, [(re.escape(key) + r"""[ \t]*=[ \t]*(?P<quote>["'])(?P<old>""" +
                                              re.escape(now) + r")(?P=quote)", [literal(after)[1:-1]])])
        # Confirm scope even for lookalike lines inside other tables or multiline strings.
        if candidate is not None:
            settings[key] = after
            try:
                valid = tomllib.loads(candidate) == expected
            except tomllib.TOMLDecodeError:
                valid = False
            if valid:
                text = candidate
                replaced += 1
                continue
            if now is None:
                del settings[key]
            else:
                settings[key] = now
        kept += now is not None
    return text, replaced, kept


def commands(data):
    rows = data.get("keys", {}).get("command", [])
    require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "快捷键格式不受支持。")
    return rows


def merge(original, template):
    text = original.decode()
    shipped = template.decode().replace("\r\n", "\n")
    expected = tomllib.loads(text)
    target = tomllib.loads(shipped)
    text, replaced, kept = update_appearance(text, shipped, expected, target)
    rows = commands(expected)
    added = conflicts = 0
    newline = "\r\n" if "\r\n" in text else "\n"
    for item in commands(target):
        cmd = item.get("command", "")
        if not re.search(r'/desk/(?:desk\.py" (home|claude|codex|agy|remote|accounts)|live_window\.py" toggle)$', cmd):
            continue
        if any(r.get("command") == cmd for r in rows):
            continue  # Includes the user's own binding for this action.
        if any(r.get("key") == item["key"] for r in rows):
            conflicts += 1
            continue
        entry = {k: item[k] for k in ("key", "type", "description", "command")}
        text += newline + "[[keys.command]]" + newline + "".join(
            f"{k} = {json.dumps(v, ensure_ascii=False)}" + newline for k, v in entry.items())
        rows.append(entry)
        added += 1
    if added:
        expected.setdefault("keys", {})["command"] = rows
    require(tomllib.loads(text) == expected, "配置合并校验失败。")
    return text.encode(), added, conflicts, replaced, kept
