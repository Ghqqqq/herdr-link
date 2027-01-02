"""Read-only recognizers for the bottom dialog of a *visible* terminal frame.

A menu is meaningful only inside one of the grammars below. In particular a
number, a highlighted row, or even a list of Yes/No answers is not sufficient.
There is no generic approval fallback. Unknown versions go to the terminal.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import astuple, dataclass, replace
from hashlib import sha256
import json
import re
import unicodedata

import ansi_text
import engine

PLAN_LIMIT = 24 * 1024


@dataclass
class Screen:
    text: str
    ansi: str
    cols: int
    rows: int
    scrolled: bool
    # What Herdr says about the pane. None: unknown.
    focused: bool | None = None
    codex_side: bool = False
    panel: str = ""


_SGR = re.compile(r"\x1b\[([0-9;]*)m")
_NOTED = re.compile(r"(?m)^((?:\x1b\[[0-9;]*m)*)(▔{10,} [^\r\n]*[^▔\s][^\r\n]*▔)(?=(?:\x1b\[[0-9;]*m)*\r?$)")
_DOCK = re.compile(r"((?:\x1b\[[0-9;]*m)+)│(?:\x1b\[[0-9;]*m| )*✕(?:\x1b\[[0-9;]*m| )*\r?$")


# Codex has a side pane of its own, for example after /diff: its first row has
# the names of its tabs, each with a mark to close it.
_SIDE = re.compile(r"((?:\x1b\[[0-9;]*m)+)│(?:\x1b\[[0-9;]*m| )+[^│]*×[^│]*$")


def _edge(row, column):
    """Where the vertical line stands that has this column, or -1."""
    cells = at = 0
    while at < len(row):
        if style := _SGR.match(row, at):
            at = style.end()
            continue
        if cells >= column:
            return at if cells == column and row[at] == "│" else -1
        cells += _cells(row[at])
        at += 1
    return -1


def unnote(ansi):
    """During a turn Claude writes what it has just done ("Help dialog dismissed") into the rule above the next page."""
    return _NOTED.sub(lambda m: m[1] + "▔" * len(_SGR.sub("", m[2])), ansi)


def undock(ansi, agent="claude", *, panel=None):
    """Take away a pane beside the conversation (a plugin's, for example
    fugato-live, or Codex's own). It shares its rows with the transcript and with
    a request, and would become a part of their text. Its first row is empty up to
    the close mark or has tabs with one. Its left edge stands in one column; the
    pane itself may have a ground of its own or none.
    Return the rest, and its width when the pane is as high as the screen."""
    rows = ansi.split("\n")
    top = (_SIDE if agent == "codex" else _DOCK).search(rows[0])
    if not top:
        return ansi, None
    height = 0
    width = _cells(_SGR.sub("", rows[0][:top.start()]))
    for row in rows:
        at = _edge(row, width)
        if (at < 0 and agent == "codex" and height >= len(rows)-2 and row.count("│") == 1
                and re.match(r"  (?:GPT-|o[134]\b)", _SGR.sub("", row), re.I)):
            # The model/path status can be shorter than the other rows.
            at = row.index("│")
        if at < 0:
            break
        if panel is not None:
            panel.append(row[at+1:])
        # Painted blanks are the ground of Codex's editor, see unfill.
        blank = r"\r?$" if agent == "codex" else r"(?:\x1b\[[0-9;]*m|[ \r])*$"
        rows[height] = re.sub(blank, "", row[:at]) + "\x1b[0m"
        height += 1
    if height < 4:
        return ansi, None
    full = not any(_SGR.sub("", row).strip() for row in rows[height:])
    return "\n".join(rows), width if full else None


def codex_viewer(screen):
    """Only the focused file column owns Esc. A parked tab says 'focus sidebar'."""
    if screen.scrolled or not screen.codex_side or not screen.panel:
        return None
    rows = screen.panel.splitlines()
    if len(rows) < 4 or len(rows) != len(screen.text.splitlines()):
        return None
    tabs = _SGR.sub("", rows[0]).rstrip()
    if not re.fullmatch(r" (?:[^ ×│][^×│]*  × +)+\+  ›", tabs):
        return None
    footer = _SGR.sub("", rows[-1]).strip()
    if footer == "↑/↓ read · f3 find · Tab link · ⌃x [ select":
        footer = _SGR.sub("", rows[-2]).strip()
    if footer in ("esc close · c copy path · p show path", "p/esc hide path · c copy path"):
        return rows[0], footer


# Codex 0.180 bottom_pane/chat_composer/sparkle{,_field}.rs: eight
# single dots, only while the *empty* placeholder is being rendered.
_DOTS = re.compile(r"[⠁⠂⠄⠈⠐⠠⡀⢀]")
_CODEX_GHOST = "Ask Codex to do anything"


def _ground(row, *, uniform=False):
    """The one background of all cells of a row, or None. And its text."""
    grounds, now, at = set(), None, 0
    text = _SGR.sub("", row).removesuffix("\r")
    for m in [*_SGR.finditer(row), None]:
        if row[at:m.start() if m else len(row)].removesuffix("\r"):
            grounds.add(now)
        if m is None:
            break
        at = m.end()
        codes = m[1].split(";")
        while codes:
            c = codes.pop(0)
            if c in ("", "0", "49"):
                now = None
            elif c in ("38", "48") and codes:
                size = 4 if codes[0] == "2" else 2
                if c == "48":
                    now = ";".join(codes[:size])
                del codes[:size]
            elif c.isdigit() and (40 <= int(c) <= 47 or 100 <= int(c) <= 107):
                now = c
    if uniform:
        _require(len(grounds) == 1)  # mixed paint isn't a default background
    return (grounds.pop() if len(grounds) == 1 else None), text


def unfill(ansi):
    """Codex draws its editor between two rules, or, when it knows the colour of
    the terminal, on a ground of its own with an empty row above and below. Give
    the second form the rules of the first, so there is one form to recognise.
    Only the block above the status counts: messages have the same ground.
    For the first ten seconds small dots move over its empty cells."""
    rows = ansi.split("\n")
    seen = [_ground(row) for row in rows]
    end = len(rows) - 1
    status = 0
    while end >= 0 and seen[end][0] is None:
        status += bool(seen[end][1].strip())
        end -= 1
    start = end
    while start > 0 and seen[start-1][0] == seen[end][0]:
        start -= 1
    if end - start < 2 or not status or not _codex_status([s for _, s in seen[end+1:]], rows[end+1:]):
        return ansi
    # No input can occupy either padding row.
    for i in (start, end):
        seen[i] = (seen[i][0], _DOTS.sub(" ", seen[i][1]))
    if _DOTS.search(seen[end-1][1]):
        # A phone paste next to a local Braille character must never
        # verify as the phone text alone. Leave the transcript intact.
        star = end - 1
        label = _DOTS.sub(" ", seen[star][1]).rstrip()
        if label in ("› " + _CODEX_GHOST, "» " + _CODEX_GHOST):
            try:
                ink = _ink(rows[star])
            except _Unsafe:
                return ansi
            if all(style[0] for style in ink[2:2+len(_CODEX_GHOST)]):
                rows[star] = _DOTS.sub(" ", rows[star])
                seen[star] = (seen[star][0], label)
    # Codex may reserve several blank rows on the editor's ground above
    # an image. Keep just its immediate top border. Never skip a message.
    while start + 2 < end and not seen[start][1].strip() and not seen[start+1][1].strip():
        start += 1
    if (seen[start][1].strip() or seen[end][1].strip()
            or not seen[start+1][1].startswith(("›", "»", "!", " voice "))
            or len(seen[start][1]) != len(seen[end][1])):
        return ansi     # with its dots: the caller gets the screen as it is
    for i in range(start, end + 1):
        if i in (start, end):
            rows[i] = "\x1b[0m\x1b[2m" + "─" * len(seen[i][1]) + "\x1b[0m"
        else:       # the ground to the right of the draft is not a part of it
            rows[i] = re.sub(r"(?:\x1b\[[0-9;]*m| )*\r?$", "\x1b[0m", rows[i])
    return "\n".join(rows)


@dataclass(frozen=True)
class State:
    focus: str | None = None
    checked: tuple[str, ...] = ()
    draft: str = ""
    mode: str = ""


@dataclass
class Step:
    keys: list[str] | None = None
    text: str | None = None
    recheck: bool = False
    before: State | None = None
    commits: bool = True


@dataclass(frozen=True)
class FolderTrust:
    """Unredacted scope for the launch guard. Never inferred from a card."""
    folder: str
    inside: str = ""  # Codex names both the working folder and the repository.
    home: bool = False


@dataclass
class Parsed:
    prompt: dict
    actions: dict[str, list[Step]]
    base: str
    state: State
    trust: FolderTrust | None = None
    # Exact, unredacted visible rows. Position in a scrolling window is
    # local to this frame, so never compare a menu's option ids across it.
    menu_rows: tuple = ()
    switch_model: str = ""  # Only the verified Claude cache warning.
    preview: bool = False  # Include the visible screen beside a partial prompt.
    question: bool = False  # A question, including its review or write-in editor.
    queue_frame: str = ""  # Only for an unobstructed folded queue with an empty editor.
    menu_action: str = ""  # What Return does after an arrow, including its scope.
    window: tuple = ()  # First row, last row and total, when the list says.
    plan_choices: tuple = ()  # Only the verified Codex implementation popup.
    plan_current: object = None
    agy_question: tuple = ()  # Complete questions and labels before clipping, redaction or checkbox decoration.


def _same_action(first, now):
    if first.menu_action == now.menu_action:
        return True
    title = first.prompt["title"]
    if title == "Select model":
        # Claude may show the newly focused model's explicit default.
        before, _, old = first.menu_action.partition("\n")
        after, _, new = now.menu_action.partition("\n")
        return (before == after and bool(old) and first.state.focus != now.state.focus
                and new == "◐ Medium effort (default) ←/→ to adjust")
    if title == "Switch Model":
        # Antigravity can reset effort when the range itself changes.
        before, *old = first.menu_action.splitlines()
        after, *new = now.menu_action.splitlines()
        return (before == after and first.state.focus != now.state.focus and
                len(old) == len(new) == 2 and old[1].split() != new[1].split() and
                all(bar.count("◉") == 1 and len(re.findall("[●◉○]", bar)) == len(ticks.split())
                    and ticks.split() == [level for level in engine.LEVELS if level in ticks.split()]
                    for bar, ticks in (old, new)))
    if title.startswith("Select Reasoning Level for "):
        # More reasoning opens a child. The other rows change either the
        # session or the default, and may not switch between those scopes.
        for child, parent in ((now, first), (first, now)):
            if (child.menu_rows[int(child.state.focus)-1][1] == "More reasoning…"
                    and child.menu_action == "enter select · esc back"
                    and parent.menu_action in ("enter session · esc back", "enter default · s session · esc back")):
                return True
    return False


def _same_rows(first, now, shift):
    if first.window or now.window:
        if not first.window or not now.window or first.window[2] != now.window[2]:
            return False
        if "←/→ page" in first.menu_action:
            return not shift and first.window == now.window and first.menu_rows == now.menu_rows
        if first.window[0] + shift != now.window[0]:
            return False
    # The chosen row and every other row still in view must agree.
    return (-len(now.menu_rows) < shift < len(first.menu_rows) and
            all(row == first.menu_rows[j + shift] for j, row in enumerate(now.menu_rows)
                if 0 <= j + shift < len(first.menu_rows)))


def flipped(first, now, direction):
    """Require new rows in the requested direction, not just a moving caret."""
    if (not now or not first.window or not now.window or first.base != now.base or
            direction not in first.prompt.get("flip", ()) or not _same_action(first, now)):
        return False
    forward = direction == "next"
    left, right = (first, now) if forward else (now, first)
    overlap = left.window[1] - right.window[0] + 1
    if (left.window[0] >= right.window[0] or left.window[1] >= right.window[1] or
            overlap < 0 or left.menu_rows == right.menu_rows or
            overlap and left.menu_rows[-overlap:] != right.menu_rows[:overlap]):
        return False
    start, end, total = first.window
    if first.actions[direction][0].keys[0] in ("left", "right"):
        if now.window[2] != total:
            return False
        if not overlap:
            return True
    # Claude can load more history on the way. Page Down moves by the
    # number of rows, even when the first jump puts the caret at the bottom.
    size = end - start + 1
    target = start + int(first.state.focus) - 1 + (size if forward else -size)
    return (now.window[2] >= total and
            now.window[0] + int(now.state.focus) - 1 == min(max(1, target), now.window[2]))


def ready(first: Parsed, now: Parsed | None, step: Step, text: str | None) -> bool:
    """Only for subsequent steps. The first step requires a full fp match."""
    if now is None or first.base != now.base or first.plan_current and not first.plan_current():
        return False
    expected = step.before
    if expected is None:
        return not step.commits
    if first.menu_rows:
        if not now.menu_rows or not now.state.focus or now.state.focus == "0":
            return False
        if step.commits and now.state.focus not in now.actions:
            return False
        wanted = int(expected.focus) - 1
        seen = int(now.state.focus) - 1
        shift = wanted - seen
        if not (0 <= wanted < len(first.menu_rows) and 0 <= seen < len(now.menu_rows)):
            return False
        if not _same_action(first, now):
            return False
        if not (first.prompt["more"] or now.prompt["more"]):
            return first.menu_rows == now.menu_rows and shift == 0
        return _same_rows(first, now, shift)
    if "$text" in expected.draft:
        if not text or "\n" in text or "\r" in text:
            return False
        expected = replace(expected, draft=expected.draft.replace("$text", text))
    return expected == now.state


def selections(agent: str, parsed: Parsed, options: list[str], *, write_in=False) -> list[Step] | None:
    """One checked key at a time. Only the final Enter submits/advances."""
    state = parsed.state
    if (agent not in ("claude", "agy") or state.mode != "multi" or state.draft or parsed.preview
            or not parsed.prompt.get("multi")):
        return None
    # Antigravity accepts an empty selection. Claude shows "Not answered"
    # and puts up another confirmation instead of submitting the answer.
    if not options and agent != "agy" and not write_in:
        return None
    ids = [o["id"] for o in parsed.prompt["options"] if "checked" in o]
    target = set(options)
    checked = set(state.checked)
    if len(target) != len(options) or not (checked | target).issubset(ids):
        return None
    steps = []

    def key(*, name=None, digit=None, commits=False):
        steps.append(Step(keys=[name] if name else None, text=digit, commits=commits,
                          recheck=bool(steps), before=state if steps else None))

    def move(to):
        nonlocal state
        while int(state.focus) != to:
            down = int(state.focus) < to
            key(name="down" if down else "up")
            state = replace(state, focus=str(int(state.focus) + (1 if down else -1)))

    for oid in ids:
        if (oid in checked) == (oid in target):
            continue
        # Claude digits toggle without moving focus. Never type into the
        # write-in row or depend on digit handling on the Next button.
        if agent == "claude" and state.focus in ids:
            key(digit=oid)
        else:
            move(int(oid))
            key(name="space")
        checked.symmetric_difference_update((oid,))
        state = replace(state, checked=tuple(i for i in ids if i in checked))
    if write_in:
        if not parsed.prompt.get("freeText"):
            return None
        move(len(ids) + 1)
        if agent == "claude":
            return steps + _claude_paste(state, True, bool(steps))
        key(name="enter")  # opens Your answer, preserving the verified ticks
        return steps + _agy_paste(state)
    if agent == "claude":
        move(len(ids) + 2)  # past the write-in editor to Submit or Next
    elif int(state.focus) > len(ids):
        move(len(ids))  # Enter on Write-in would open the editor instead
    key(name="enter", commits=True)
    return steps


class _Unsafe(Exception):
    """The whole candidate must be discarded, including any partial menu."""


def _require(ok):
    if not ok:
        raise _Unsafe


# Only styling and OSC 8 links are expected in an already-rendered frame.
# Never interpret terminal motion, concealed text, or directional overrides.
_STYLE = re.compile(r"\x1b\[[0-9:;]*m|\x1b\]8;[^\x1b\x07\n]*(?:\x07|\x1b\\)")
# Common Herdr paint only. Everything else, including combined attributes
# and incomplete colour payloads, still goes through the concealment check.
_PAINT = re.compile(r"\x1b\[(?:[012347]|[34]8;(?:5;\d{1,3}|2;\d{1,3};\d{1,3};\d{1,3}))m")
# Protocol §2. A path, an assignment or a word inside code is data. Only
# redact recognizable credential values, and hash the original content.
_SECRET = re.compile(
    r"\b(?:sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}"
    r"|AKIA[0-9A-Z]{16}|xox[a-z]-[\w-]+)", re.ASCII)
_PRIVATE = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)", re.S)
_OVERLAY = re.compile(r"^(?:keyboard shortcuts|help menu|/?help|/history|/update|history search|"
                      r"search history|\(reverse-i-search\))$", re.I)
_TRUST = re.compile(r"^(?:do you trust (?:the |this )?|trust this (?:folder|project|repository)|"
                    r"folder access$|accessing workspace:|"
                    r"update (?:available|now)|new version available|(?:sign|log) in\b|login\b|"
                    r"(?:confirm |authorize )?(?:payment|purchase|billing)\b|"
                    r"信任此|更新可用|登录)", re.I)
# A neutral confirmation says nothing about the scope of a new tool.
# Check the heading (including a dynamic MCP or skill name), never words
# in an actual command, filename, diff, or the preceding conversation.
_SENSITIVE = re.compile(
    r"\b(?:pay(?:ment|ments|ing|pal)?|paid|purchas\w*|buy\w*|billing|checkout|transaction\w*|"
    r"(?:sign|log) *(?:in(?:to)?|on|up)|accounts?|auth(?:ori[sz]\w*|entic\w*)?|oauth\w*|credentials?|trust\w*|"
    r"passwords?|passcodes?|secrets?|tokens?|api *keys?|private *keys?|otp|mfa|2fa)\b|"
    r"支付|付款|购买|账[户号]|帐号|登录|登陆|授权|认证|凭据|凭证|信任|密码|密钥")
_FOLDER = re.compile(r"\b(?:folders?|director(?:y|ies)|workspaces?|projects?|paths?)\b|文件夹|目录|工作区|项目")
_ACCESS = re.compile(r"\b(?:permissions?|access|allow\w*|grants?|read|write|share|add)\b|权限|访问|允许")
_SECRET_FIELD = re.compile(
    r"^(?:(?:please|kindly) +)?(?P<request>(?:enter|provide|type|paste|supply|input|send|share|give me|"
    r"what(?: is|'s)) +)?(?:(?:a|the|your|an|new|current|my|admin|sudo|account|github|openai|"
    r"anthropic|access|authentication|auth|api|personal|verification|one.time|security|login) +)*"
    r"(?:password|passwd|passphrase|passcode|secret|credential|private[ _-]?key|api[ _-]?key|"
    r"token|pin|otp|2fa|mfa|verification code|code\b(?=[:?]))(?(request)\b|(?=\s*[:?]|$))|"
    r"^(?:请输入|输入|请提供)?(?:密码|口令|密钥|秘钥|令牌|验证码|凭据|私钥)", re.I)
_RAIL = re.compile(r"[─━╌┄┈═-]{6,}")
_BOX = re.compile(r"[╭┌╔][─━═]{6,}[╮┐╗]")
_BOTTOM = re.compile(r"[╰└╚][─━═]{6,}[╯┘╝]")


def _cells(s):
    if s.isascii():
        return len(s)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in s if not unicodedata.combining(c))


def widest(text):
    return max(map(_cells, text.splitlines()), default=0)


def _lines(screen, *, editor=False, dialog=False):
    _require(not screen.scrolled and screen.rows > 0 and screen.cols > 0)
    text = screen.text.replace("\r\n", "\n")
    _require(0 < len(text) <= 512 * 1024)
    if screen.ansi:
        ansi = screen.ansi.replace("\r\n", "\n")
        _require(len(ansi) <= 2 * 1024 * 1024)
        if not editor or _PAINT.sub("", ansi) != text:
            _require(_STYLE.sub("", ansi) == text)
            _require(not re.search(r"\x1b\[(?:[01347];)*8(?:;|m)", ansi))
            _require(ansi_text.plain(ansi) == ansi_text.plain(text))
    # A transcript can contain format characters such as emoji joiners.
    # For dialogs validate these on the consumed fields in _finish instead.
    if dialog or editor:
        _require(not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff]", text))
    else:
        _require(all(c == "\n" or unicodedata.category(c) not in ("Cc", "Cs", "Cf", "Zl", "Zp") for c in text))
    # Only LF starts a terminal row. A Unicode separator inside a transcript
    # must neither shift the ANSI row indices nor create a dialog boundary.
    lines = [s.rstrip() for s in text.removesuffix("\n").split("\n")]
    _require(0 < len(lines) <= screen.rows)
    # A controlling terminal can be either wider or narrower than the
    # layout rect. Bound the input independently of that stale metadata.
    _require(all(len(s) <= 4096 for s in lines))
    while lines and not lines[-1]:
        lines.pop()
    _require(lines)
    return lines


def _public(s):
    return _SECRET.sub("[已隐藏]", _PRIVATE.sub("[已隐藏]", s))


def _question_safe(title):
    title = _words(title.splitlines())
    _require(not _TRUST.match(title) and not _SECRET_FIELD.match(title))


def _before(lines):
    # Only a UI heading outside the dialog can identify an overlay. Never
    # scan arbitrary command, patch, answer or transcript prose for keywords.
    _require(not any(_OVERLAY.fullmatch(s.strip()) for s in lines[-3:]))
    # A model list still showing its own controls above a second dialog
    # leaves keyboard ownership uncertain during a repaint.
    for i, row in enumerate(lines):
        if row.strip() in MODEL_TITLES.values():
            _require(not any(re.search(r"enter (?:to save|select).*esc (?:to cancel|(?:go )?back)$", s, re.I)
                             for s in lines[i+1:]))


def _trim(lines):
    i, j = 0, len(lines)
    while i < j and not lines[i].strip():
        i += 1
    while j > i and not lines[j - 1].strip():
        j -= 1
    return lines[i:j]


def _words(lines):
    return " ".join(s.strip() for s in lines if s.strip())


def _join_question(left, right):
    # Keep the separator between a label and its hint even at a soft wrap.
    if left.endswith(" —") or right.startswith("— ") or "—" in (left, right):
        return left + " " + right
    space = "" if left and right and (_cells(left[-1]) == 2 or _cells(right[0]) == 2) else " "
    return left + space + right


def _question_text(lines):
    text = ""
    for line in lines:
        if line.strip():
            text = _join_question(text, line.strip()) if text else line.strip()
    return text


def _split_hint(row):
    label, separator, hint = row.label.partition(" — ")
    if separator:
        row.label = label.rstrip()
        row.hint = (hint + " " + row.hint).strip()


def _body(lines):
    lines = _trim(lines)
    _require(lines)
    margin = min(len(s) - len(s.lstrip()) for s in lines if s.strip())
    # Never guess where a command or a patch had hard vs. soft newlines.
    return "\n".join(s[margin:] for s in lines)


_BLOCK = re.compile(r"^(?:\s|#{1,6}(?: |$)|[-*+•▪◦] |\d+[.)] |[>$`~│]|[-=_]{3,}|"
                    r"(?:class|def|function|import|return|git|npm|python3?|bash|sh) |\w+\s*=|[\w.]+\()")


def _prose(lines, right, *, padding=None, metadata=False):
    """Undo a word wrap only when the next word exceeded the right edge.

    Measure physical rows, including the UI margin. Keep indentation beyond
    that margin and never feed patches, commands or editor drafts through here.
    """
    lines = _trim(lines)
    _require(lines)
    margin = min(len(s) - len(s.lstrip()) for s in lines if s.strip())
    if padding is not None:
        margin = min(margin, padding)
    out = []
    fence = ""
    previous = ""
    for line in lines:
        text = line[margin:]
        marker = text.lstrip()[:3]
        block = (not text or fence or _BLOCK.match(text) or "|" in text
                 or text.endswith((":", "{", "}", ";", "\\")))
        if marker in ("```", "~~~"):
            fence = "" if marker == fence else fence or marker
        if (previous and not block and not (metadata and _METADATA.match(text))
                and (right is None or _cells(previous) <= right < _cells(previous) + 1 + _cells(text.split()[0]))):
            out[-1] += " " + text
        else:
            out.append(text)
        previous = "" if block else line
    return "\n".join(out)


def _descriptions(lines, right):
    """Only reflow named prose fields, stopping before the next field."""
    out = []
    i = 0
    while i < len(lines):
        start = i
        i += 1
        if re.match(r" *(?:Reason|Description|prompt): ", lines[start]):
            while (i < len(lines) and lines[i]
                   and not re.match(r" *(?:[\w ]+: |\$ |--- )", lines[i])):
                i += 1
        if i == start + 1:
            out.append(lines[start])
        else:
            margin = len(lines[start]) - len(lines[start].lstrip())
            out.extend(" " * margin + line for line in _prose(lines[start:i], right).splitlines())
    return out


_NOTICE = re.compile(r"(?:⚠|(?:Warning|Caution|Danger):|Quoted text in this command\b)", re.I)
_METADATA = re.compile(r"(?:Thread|Environment|Reason|Description|Permission rule): \S")


def _annotations(lines, right, *, bash=False, named=False):
    """Split prose outside the action. Never search the command, plan or patch."""
    notes, warnings = [], []
    target = notes
    for line in lines:
        text = line.strip()
        if _NOTICE.match(text):
            target = warnings
        elif _METADATA.match(text):
            target = notes
        elif bash and text and notes and not notes[-1]:
            # A separate paragraph between the description and the
            # command rail occupies the same slot as a trailing warning.
            target = warnings
        target.append(line)
    note = ""
    if _trim(notes):
        note = _body(_descriptions(notes, right)) if named else _prose(notes, right, metadata=True)
    return note, _prose(warnings, right) if warnings else ""


def _unbox(lines):
    if not _BOTTOM.fullmatch(lines[-1].strip()):
        return lines, False
    top = next((i for i in range(len(lines) - 2, -1, -1)
                if _BOX.fullmatch(lines[i].strip())), None)
    _require(top is not None and len(lines[top].strip()) == len(lines[-1].strip()))
    content = []
    for row in lines[top + 1:-1]:
        row = row.strip()
        _require(len(row) >= 2 and row[0] in "│┃║" and row[-1] == row[0])
        content.append(row[1:-1].rstrip())
    content = _trim(content)
    _require(content)
    return content, True


def _start(lines, pattern):
    for i in range(len(lines) - 1, -1, -1):
        if re.match(pattern, lines[i].strip()):
            return i
    raise _Unsafe


def _footer(lines, patterns, join=" ", *, original=False):
    # Only consume an exact, complete suffix. An input box or overlay below
    # even a perfect copy of an old dialog invalidates that candidate.
    for n in range(min(len(lines), 5), 0, -1):
        suffix = lines[-n:]
        if any(not s.strip() for s in suffix):
            continue
        s = join.join(row.strip().lower() for row in suffix)
        s = re.sub(r"\s*[·•|]\s*", " · ", s)
        s = re.sub(" +", " ", s)
        for pattern in patterns:
            if re.fullmatch(pattern, s):
                return _trim(lines[:-n]), _words(suffix) if original else s
    raise _Unsafe


def _paste(state, *, tab=False):
    steps = []
    if tab:
        steps.append(Step(keys=["tab"], commits=False))
        state = replace(state, mode="notes")
    steps.append(Step(text="$text", recheck=tab, before=state if tab else None))
    steps.append(Step(keys=["enter"], recheck=True, before=replace(state, draft="$text")))
    return steps


def _arrows(state, target):
    start = int(state.focus)
    delta = target - start
    stride = 1 if delta > 0 else -1
    arrow = "down" if delta > 0 else "up"
    steps = []
    for position in range(start, target, stride):
        before = replace(state, focus=str(position)) if steps else None
        steps.append(Step(keys=[arrow], recheck=bool(steps), before=before, commits=False))
    return steps


def _move(state, target, key):
    steps = _arrows(state, target)
    steps.append(Step(keys=[key], recheck=bool(steps),
                      before=replace(state, focus=str(target)) if steps else None))
    return steps


@dataclass
class _Row:
    label: str
    hint: str = ""
    checked: bool | None = None
    marker: str = ""


@dataclass
class _Menu:
    head: list[str]
    rows: list[_Row]
    focus: int  # zero based

    @property
    def labels(self):
        return [r.label for r in self.rows]

    def state(self, mode="", draft=""):
        checks = tuple(str(i) for i, row in enumerate(self.rows, 1) if row.checked)
        return State(str(self.focus + 1), checks, draft, mode)


_NUMBER = re.compile(r"^ *(?:(?P<mark>[›❯▸>]) +)?(?P<number>[1-9])[.)] +(?P<label>\S.*)$")
_TOGGLE = re.compile(r"(\[[ xX✓✔]\]|[☐☑☒]) +(.+)")


def _menu(lines, agent, *, columns=False, descriptions=False, extra_focus=False, approval=False,
          wrap_width=0, command="", label_lines=(), hint_edge=0, question=False, offset=0):
    """Parse all rows or fail. No searching past a broken number or footer."""
    rows, focus = [], None
    hints = {}
    first = column = indent = None
    for i, line in enumerate(lines):
        m = _NUMBER.fullmatch(line)
        if m:
            if first is None:
                first, column = i, m.start("number")
            _require(m.start("number") == column and int(m["number"]) == offset + len(rows) + 1)
            if m["mark"]:
                _require(focus is None and m["mark"] in
                         {"claude": "❯", "codex": "›", "agy": "❯›▸>"}[agent])
                focus = len(rows)
            label = m["label"]
            indent = m.start("label")
            checked = None
            # In a permission list the ordinal (or binding) identifies the
            # decision. Even checkbox-like or repeated wording is literal.
            toggle = None if approval else _TOGGLE.fullmatch(label)
            if toggle:
                checked = toggle[1] not in ("[ ]", "☐")
                label = toggle[2]
            hint = ""
            if columns:
                parts = re.split(" {2,}", label, maxsplit=1)
                if len(parts) == 2:
                    label, hint = parts
            rows.append(_Row(label, hint, checked, toggle[1] if toggle else ""))
            if hint and hint_edge:
                hints[len(rows)] = [" " * _cells(line[:-len(hint)]) + hint]
        elif rows:
            # In particular, a damaged, disabled or unnumbered item must
            # never become the end of the preceding item's label.
            _require(line.strip())
            if not line.startswith(" " * indent):
                # Antigravity 1.6.4 wraps at column zero. Only join a word
                # that could not have fit on the preceding physical row.
                word = line.split()[0]
                _require(agent == "agy" and wrap_width and not line[0].isspace()
                         and (_cells(lines[i-1]) + 1 + _cells(word) > wrap_width
                              or (question and (lines[i-1].endswith(" —") or word == "—"
                                                or _cells(word[0]) == 2))))
                if approval and re.fullmatch(r"[^()]+\)", word):
                    # A detached settings filename can otherwise attach to
                    # the previous denial when its numbered row disappears.
                    prior = rows[-1].label
                    _require(prior.rfind("(") > prior.rfind(")"))
            _require(not re.match(r"[›❯▸>]|\d+[.)] ", line.strip()))
            _require(approval or not line.strip().startswith(("[", "☐", "☑", "☒")))
            prev = rows[-1]
            if prev.hint or len(rows) in hints or (descriptions and i not in label_lines):
                if hint_edge:
                    hints.setdefault(len(rows), []).append(line)
                else:
                    prev.hint = (prev.hint + " " + line.strip()).strip()
            else:
                # Codex can wrap a prefix in the middle of a command. Only
                # remove a boundary when the same literal is visible above.
                tail = line.strip()
                join = " "
                if agent == "claude" and wrap_width and _cells(lines[i-1]) == wrap_width - 1:
                    # A long token can split at the last cell. Only erase
                    # the boundary for a repeated command token or a path
                    # continuing through a separator.
                    left = prev.label.split()[-1]
                    right = tail.split()[0]
                    if (left + right in command or (left.startswith("/") and
                            (right.startswith(("/", "-", ".")) or lines[i-1].strip() == left))):
                        join = ""
                if agent == "codex" and "start with `" in prev.label:
                    prefix = prev.label.partition("start with `")[2]
                    suffix = tail.partition("`")[0]
                    if any(s.strip().startswith("$ " + prefix + suffix) for s in lines[:first]):
                        join = ""
                prev.label = _join_question(prev.label, tail) if question else prev.label + join + tail
    for index, parts in hints.items():
        rows[index - 1].hint = _question_text(parts) if question else _prose(parts, hint_edge)
    if extra_focus:
        _require(focus is None)
        focus = len(rows)
    _require(first is not None and focus is not None and (1 if question else 2) <= len(rows) <= 9)
    _require(approval or len({r.label for r in rows}) == len(rows))
    return _Menu(_trim(lines[:first]), rows, focus)


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                             sort_keys=True).encode()).hexdigest()


def _safe_text(value):
    _require(value.isascii() or all(unicodedata.category(c) not in ("Cf", "Zl", "Zp") for c in value))


def _identity(value):
    """Keep field and option boundaries, but not visual line breaks."""
    if isinstance(value, str):
        _safe_text(value)
        return " ".join(value.split())
    return tuple(_identity(v) for v in value)


def _finish(agent, kind, title, *, detail="", note="", warning="", diff="", step="", menu=None,
            roles=None, keys=None, text=None, state=None, context="", advance="", detail_label="",
            question=False, partial=False, offset=0):
    """Keep private UI state in the digest, never add fields to the wire type."""
    if kind in ("text", "choice"):
        _question_safe(title)
    if question:
        _require(title)
        _safe_text(title)
        if len(title) > 160:
            detail, title = title, _public(title)[:160]
    _require(0 < len(title) <= 160 and len(diff.encode()) <= 32768)
    state = state or (menu.state() if menu else State())
    # Remove only the gutter identified by the action grammar. An unlabelled
    # command can itself begin with any of these strings. Keep the original
    # fields intact for both digests below.
    visible = detail.lstrip().removeprefix(detail_label) if detail_label else detail
    visible_note = re.sub(r"(?m)^( *)(?:Reason|Description): (?=\S)", r"\1", note)
    if agent == "claude" and kind == "plan":
        visible_note = ""  # The fixed introduction, never part of the plan.
    if agent == "codex" and kind == "choice" and text and not question:
        visible = "Notes for: " + menu.rows[menu.focus].label
    # A nonempty local field is read-only. It can prove that a paste arrived,
    # but we never offer to append to or erase someone's existing draft.
    if state.draft:
        text = None
        if kind == "plan":
            # Local feedback is not a line of the proposed plan. Like
            # other drafts it affects fp but not the stable identity.
            visible_note = (visible_note + "\nDraft: " + state.draft).lstrip("\n")
        else:
            visible = (visible + ("\n" if agent == "claude" else "\nDraft: ") + state.draft).lstrip("\n")
    # Bind even the part that does not fit the card. Redact before clipping.
    if question and len(visible.encode()) > 4096:
        visible = _public(visible).encode()[:4096].decode("utf-8", "ignore")
        partial = True
    _require(len(visible.encode()) <= (PLAN_LIMIT if kind == "plan" else 4096)
             and len(visible_note.encode()) <= 1024
             and len(warning.encode()) <= 1024)
    prompt = dict(kind=kind, title=_public(title), options=[], freeText=text is not None,
                  assurance="checked")
    if state.mode == "multi":
        prompt["multi"] = True
    for name, value in (("detail", visible), ("note", visible_note), ("warning", warning),
                        ("diff", diff), ("step", step)):
        if value:
            prompt[name] = _public(value)
    actions, options = {}, []
    if menu:
        displayed = set()
        _require(len(menu.rows) == len(roles) == len(keys))
        for i, (row, role, action) in enumerate(zip(menu.rows, roles, keys), 1):
            _require(row.label)
            if len(row.label) > 512 or len(row.hint) > 1024:
                _require(question)
                partial = True
            oid = str(offset + i)
            label = (row.marker + " " if row.marker else "") + row.label
            option = dict(id=oid, label=_public(label)[:512] if question else _public(label), role=role)
            if row.checked is not None:
                option["checked"] = row.checked
            if row.hint:
                option["hint"] = _public(row.hint)[:1024]
            # Disabled rows are refused by the grammar, never numbered anew.
            options.append(row.label + " " + row.hint)
            # The notes editor consumes printable keys, including digits.
            if state.mode not in ("notes", "write-in"):
                if question:
                    # The phone removes the checkbox from the clipped label.
                    shown = option["label"].removeprefix(row.marker + " "), option.get("hint")
                    _require(shown not in displayed)
                    displayed.add(shown)
                prompt["options"].append(option)
                actions[oid] = action
        # The available submit button depends on checked state. Its
        # binding stays fixed throughout this question, including before
        # the first toggle, so a repaint doesn't create a new appearance.
        if advance and (agent != "agy" or (state.checked and state.mode != "write-in")):
            prompt["options"].append(dict(id="continue", label=advance, role="neutral"))
            target = len(menu.rows) + 2 if agent == "claude" else min(len(menu.rows), int(state.focus))
            actions["continue"] = _move(state, target, "enter")
    if question and agent == "codex":
        prompt["options"].append(dict(id="skip", label="跳过", role="reject"))
        actions["skip"] = [Step(keys=["ctrl+]"])]
    if text is not None:
        actions["text"] = text
    if partial:
        prompt["more"] = True
    _require(actions or state.draft)
    if partial and question:
        prompt.update(options=[], freeText=False, warning="窗口里只显示了部分问题，请到终端里回答")
        actions.clear()
    # Losing colour can move entire words from a label to its hint. That
    # is the same request. Keep exact unredacted content in the action fp.
    facts = (agent, kind, title, detail, note, warning, diff, step, options, context, advance)
    base = _digest(_identity(facts))
    _safe_text(state.draft)
    prompt["fp"] = _digest((facts, astuple(state), prompt))
    return Parsed(prompt, actions, base, state, preview=partial, question=question)


def _digits(menu):
    return [[Step(text=str(i))] for i in range(1, len(menu.rows) + 1)]


def _approval(agent, title, menu, detail, roles, keys=None, *, note="", warning="", diff="",
              kind="approval", context="", detail_label=""):
    _require(all(row.checked is None for row in menu.rows))
    return _finish(agent, kind, title, detail=detail, note=note, warning=warning, diff=diff,
                   menu=menu, roles=roles, keys=keys or _digits(menu), context=context,
                   detail_label=detail_label)


def _approval_roles(menu, yes, no):
    """The plain refusal separates wider grants from wider denials."""
    labels = menu.labels
    refusals = [i for i, label in enumerate(labels) if label in no]
    _require(labels[0] == yes and len(refusals) == 1)
    stop = refusals[0]
    denials = labels[stop + 1:]
    _require(all(re.match(r"No\b", label) for label in denials))
    middle = ["neutral" if re.match(r"(?:No(?:,|$)|Deny\b|Decline\b|Reject\b|Never\b|拒绝|不允许)", label, re.I)
              else "accept_more" for label in labels[1:stop]]
    return ["accept"] + middle + ["reject"] + ["neutral"] * len(denials)


def _patch(lines):
    """Separate only a recognizable, complete unified diff. No synthetic hunks."""
    for i, row in enumerate(lines):
        _require(not row.lstrip().startswith(("+++ ", "@@ ")))
        if not row.lstrip().startswith("--- "):
            continue
        patch = _body(lines[i:]).split("\n")
        _require(len(patch) >= 4 and patch[1].startswith("+++ "))
        j = 2
        while j < len(patch):
            m = re.fullmatch(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@.*", patch[j])
            _require(m)
            old, new = int(m[1] or 1), int(m[2] or 1)
            j += 1
            while j < len(patch) and not patch[j].startswith("@@ "):
                _require(patch[j] and patch[j][0] in " +-")
                old -= patch[j][0] != "+"
                new -= patch[j][0] != "-"
                j += 1
            _require(old == new == 0)
        return _body(lines[:i]) if _trim(lines[:i]) else "", "\n".join(patch)
    return _body(lines), ""


def _step(raw):
    m = re.fullmatch(r"([1-9]\d?)/([1-9]\d?)", raw)
    _require(m and int(m[1]) <= int(m[2]))
    return int(m[1]), int(m[2])


def _field(lines, markers, placeholder):
    # No wrapping, scroll indicator, shortened paste or terminal cursor
    # inference. Compare the *entire* draft following the prompt gutter.
    _require(lines and lines[-1].lstrip()[:1] in markers)
    field = lines[-1].lstrip()[1:]
    _require(not field or field.startswith(" "))
    draft = field[1:]
    _require(not re.search(r"\[.*(?:paste|chars?|lines?|image).*\]|[●•*]{3,}", draft, re.I))
    return _trim(lines[:-1]), "" if draft == placeholder else draft


def _text(agent, title, step, draft, *, context=""):
    state = State(mode="text", draft=draft)
    return _finish(agent, "text", title, step=step, state=state, text=_paste(state), context=context)


def _choice(agent, menu, title, step, *, toggles=False, context="", notes=None):
    _require(all((row.checked is not None) == toggles for row in menu.rows))
    roles = ["neutral"] * len(menu.rows)
    state = menu.state("multi" if toggles else "choice")
    text = None
    if toggles or agent == "agy":
        keys = [_move(state, n, "space" if toggles else "enter")
                for n in range(1, len(menu.rows) + 1)]
    else:
        keys = _digits(menu)
    if agent == "codex":
        # Tab attaches notes to the *focused* answer. Keep the same question
        # and ordered answers as identity, even while the notes editor is up.
        if notes is not None:
            state = menu.state("notes", notes)
            text = _paste(state)
        else:
            text = _paste(state, tab=True)
    advance = "Select" if agent == "agy" and toggles else ""
    return _finish(agent, "choice", title, step=step, menu=menu, roles=roles,
                   keys=keys, state=state, text=text, context=context,
                   advance=advance)


# Codex rust-v0.180.0, approval_overlay.rs, request_user_input and
# chatwidget/plan_implementation.rs. Require known endpoints and a unique
# default binding at the end of every row. Descriptive text can vary.
_COMMAND = "Would you like to run the following command?"
_EDITS = "Would you like to make the following edits?"
_NETWORK = "Do you want to approve network access to"
_CANCEL = "No, and tell Codex what to do differently"
_BLOCK_HOST = "No, and block this host in the future"
_PLAN = "Implement this plan?"
_CONFIRM = r"press enter to confirm or esc to cancel"
_PLAN_ROWS = [
    ("Yes, implement this plan", "Switch to Default and start coding"),
    ("Yes, clear context and implement", "Fresh thread with this plan"),
    ("No, stay in Plan mode", "Continue planning with the model"),
]


def _codex_plan(lines, start, width):
    content, _ = _footer(lines[start + 1:], [r"enter select · esc back",
                                            r"press enter to confirm or esc to go back"])
    menu = _menu(content, "codex", columns=True)
    _require(not menu.head and len(menu.rows) == 3)
    for i, (row, (name, description)) in enumerate(zip(menu.rows, _PLAN_ROWS)):
        _require(row.label == name)
        if i == 1 and re.fullmatch(r"Start a fresh thread \(current context: "
                                   r"[\d.]+(?:%|[KkMm]) used\)", row.hint):
            row.hint = "Start a fresh thread"
        else:
            _require(row.hint == description)
    # The picker itself need not contain the plan. Only attach a preceding
    # explicitly labelled plan, never arbitrary transcript or status rows.
    plan = ""
    for i in range(start - 1, -1, -1):
        if lines[i].strip() in ("Proposed Plan", "• Proposed Plan", "Proposed Plan:"):
            end = start
            while end > i + 1 and (not lines[end-1].strip() or re.fullmatch(r"(?:▸ )?Worked for .+", lines[end-1].strip())):
                end -= 1  # Codex says there how long the turn took
            plan = _prose(lines[i + 1:end], width - 2, padding=2)
            break
    keys = [_move(menu.state(), n, "enter") for n in range(1, 4)]
    # An unfamiliar heading cannot supply the card's plan. Still bind
    # the adjacent passage so a different proposal cannot inherit its keys.
    before = _trim(lines[:start])
    context = "" if plan or len(before) < 2 else "\n".join(before)
    result = _approval("codex", _PLAN, menu, plan, ["accept", "accept", "reject"], keys,
                       kind="plan", context=context)
    result.plan_choices = result.prompt["options"], result.actions
    return result if plan else _decline(result)


def _decline(parsed):
    options = [o for o in parsed.prompt["options"] if o["role"] == "reject"]
    return replace(parsed, prompt=dict(parsed.prompt, options=options),
                   actions={o["id"]: parsed.actions[o["id"]] for o in options})


def codex_plan(parsed, proposal, current):
    """Keep the checked popup's screen fingerprint for the final key guard."""
    def letters(text):
        return "".join(c for c in text if c.isalnum())  # the terminal wraps it and draws the Markdown
    visible = parsed.prompt.get("detail")
    text = proposal and proposal[1]
    known = text and len(text.encode()) <= PLAN_LIMIT and _public(text) == text
    if visible and not (known and letters(visible) == letters(text)):
        return parsed  # what stands above the keys is what they answer
    if not known:
        return _decline(parsed)
    options, actions = parsed.plan_choices
    return replace(parsed, prompt=dict(parsed.prompt, options=options, detail=text),
                   actions=actions, plan_current=current)


def _codex_approval(lines, preview, width):
    content, footer = _footer(lines, [_CONFIRM + r"(?: or o to open thread)?"])
    menu = _menu(content, "codex", approval=True)
    head = menu.head
    _require(head)
    network = head[0].strip().startswith(_NETWORK)
    if network:
        # The Exec overlay displays the host in the title and omits the
        # shell command. Allow a wrap before the quoted host, never inside it.
        n = 2 if head[0].strip() == _NETWORK else 1
        title = _words(head[:n])
        _require(re.fullmatch(_NETWORK + r' "[^"\s]+"\?', title))
    else:
        title = _COMMAND if head[0].strip().startswith("Would you like to run") else _EDITS
        n = 1
        while n < len(head) and len(_words(head[:n])) < len(title):
            n += 1
        _require(_words(head[:n]) == title)
    body = _trim(head[n:])
    _require(footer.endswith("open thread") == bool(body and body[0].strip().startswith("Thread: ")))
    fields = r"(?:Thread|Environment|Reason|Permission rule): \S"
    # Identify the action before reflowing any prose. A line of a script
    # or patch can itself start with "Reason:" or "Warning:".
    detail = diff = detail_label = ""
    if network:
        _require(all(not s or re.match(fields, s.strip()) or _NOTICE.match(s.strip()) for s in body))
        metadata = body
    elif title == _COMMAND:
        command = next((i for i, s in enumerate(body) if s.strip().startswith("$ ")), None)
        _require(command is not None and body[command].strip()[2:].strip())
        if command:
            _require(_METADATA.match(body[0].strip()) or _NOTICE.match(body[0].strip()))
        _require(not any(s.strip().startswith(("›", "❯", "$ ")) for s in body[command + 1:]))
        metadata, detail = body[:command], _body(body[command:])
        detail_label = "$ "
    else:
        _require(body and re.match(r"(?:Thread|Description): \S", body[0].strip()))
        destination = next((i for i, s in enumerate(body) if s.strip().startswith("Destination: ")), None)
        _require(destination is not None)
        metadata = body[:destination]
        _require(any(s.strip().startswith("Description: ") for s in metadata))
        _require(not any(s.strip().startswith(("--- ", "+++ ", "@@ ")) for s in metadata))
        detail, diff = _patch(body[destination:])
        detail_label = "Destination: "
    note, warning = _annotations(metadata, width - 2, named=True)
    bindings, keys = set(), []
    for row in menu.rows:
        m = re.fullmatch(r"(.+) \((y|a|p|d|esc|n)\)", row.label)
        _require(m)
        label, key = m.groups()
        _require(key not in bindings)
        if label == _BLOCK_HOST:
            _require(key == "d")
        bindings.add(key)
        keys.append([Step(keys=["esc"])] if key == "esc" else [Step(text=key)])
        row.label = label
        row.hint = key
    roles = _approval_roles(menu, "Yes, just this once" if network else "Yes, proceed", (_CANCEL,))
    cancel = roles.index("reject")
    for i, (row, role) in enumerate(zip(menu.rows, roles)):
        if role == "accept":
            _require(row.hint == "y")
        elif role == "reject":
            _require(row.hint in ("esc", "n"))
        elif row.hint == "d":
            # A network denial can persist. Only the known command
            # decline-and-continue is another one-time refusal.
            once = title == _COMMAND and row.label == "No, continue without running it"
            roles[i] = "reject" if once and i < cancel else "neutral"
        else:
            _require(i < cancel and row.hint in ("a", "p"))
            roles[i] = "accept_more"
    if title == _EDITS:
        path = detail.removeprefix(detail_label).strip()
        if not diff and preview:
            # Only an adjacent, named preview of this destination can supply the lines.
            names = re.findall(r"(?m)^• (?:Edited|Added|Deleted) (.+) \(\+\d+ -\d+\)$", preview)
            if (len(names) == 1 and (path == names[0] or path.endswith("/" + names[0]))
                    and re.search(r"(?m)^ +\d+ [+-]", preview)
                    and len((detail + "\n" + preview).encode()) <= 4096):
                detail += "\n" + preview
        shown = path and path != "unavailable" and (diff or detail.endswith("\n" + preview) and preview)
    result = _approval("codex", title, menu, detail, roles, keys, note=note, warning=warning,
                       diff=diff, context=preview, detail_label=detail_label)
    return _decline(result) if title == _EDITS and not shown else result


def _codex_question(lines, width):
    m = re.fullmatch(r"Question (\d+/\d+)(?: \(([1-9]\d?) unanswered\))?"
                     r"(?: · auto-resolves in (?:1m 00|[1-5]?\d)s)?", lines[0].strip())
    _require(m)
    _require(not lines[0].endswith(" in 0s"))
    step = m[1]
    current, total = _step(step)
    _require(int(m[2] or 0) <= total)
    submit = "enter to submit " + ("all" if current == total > 1 else "answer")
    options = submit + (" · ←/→ to navigate questions" if total > 1 else "")
    free = submit + (r" · (?:⌃p / ⌃n|ctrl\+p / ctrl\+n) change question" if total > 1 else "")
    content, footer = _footer(lines[1:], [
        "tab to add notes · " + options + " · esc to interrupt",
        "tab or esc to clear notes · " + submit,
        free + " · esc to interrupt",
    ], " · ")
    _require(content)
    context = "Question " + step  # the unanswered count varies on revisits
    if footer.startswith("enter"):
        head, draft = _field(content, "›", "Type your answer (optional)")
        _require(not any(_NUMBER.fullmatch(s) or s.strip().startswith("›") for s in head))
        return _text("codex", _question_text(head), step, draft, context=context)
    notes = None
    if footer.startswith("tab or"):
        content, notes = _field(content, "›", "Add notes")
    menu = _menu(content, "codex", columns=True)
    for row in menu.rows:
        _split_hint(row)
    _require(all(r.hint for r in menu.rows))
    _require(not any(s.strip().startswith("›") for s in menu.head))
    return _choice("codex", menu, _question_text(menu.head), step, context=context, notes=notes)


_QUEUE = "• Queued follow-up inputs"
_ANSWER = ("    ⇧← to answer", "    ⇧← to respond")
_QUEUE_NOTE = re.compile(r"  \? (1 question|(?:[2-9]|[1-9][0-9]) questions)(?: · [0-9]{1,2}s)?")
_QUEUE_KEYS = r"enter submit ⌃\] skip ⇧→ (?:main prompt|prev question)(?: ⇧← next question)?"


def _folded(lines):
    # The same note can survive in history above a later composer.
    if _QUEUE not in lines and not any(row.startswith("    ⇧← ") for row in lines):
        return False
    top = next((i for i in range(len(lines)-1, -1, -1) if _RULE.fullmatch(lines[i])), -1)
    if top < 0:
        return False
    upper = next((i for i in range(top-1, -1, -1) if lines[i] == lines[top]), -1)
    note = _trim(lines[:upper]) if upper >= 2 else []
    if note and note[-1] in _ANSWER:
        return True
    # A changed caption still owns the editor. Only known bindings can
    # open it automatically in _codex.
    return (len(note) >= 2 and note[-2].startswith("  ? ") and
            (note[-1].startswith("    ⇧← ") or len(note) >= 3 and note[-3] == _QUEUE))


def _queue_break(line, following, width):
    # A short row followed by indented text is a separate field. A word
    # (or a single CJK character) that did not fit is a soft wrap.
    word = following.split()[0]
    return _cells(line) + (2 if _cells(word[0]) == 2 else 1 + _cells(word)) <= width


def _queue_title(lines, width):
    if len(lines) > 1 and lines[1].strip():
        header = lines[0].strip()
        if _cells(header) * 2 <= width and not re.search(r"[。！？.!?…]", header):
            return _question_text(lines[1:]), header
    return _question_text(lines), ""


def _queue_descriptions(lines, width, *, folded):
    # Normalize both the transcript bullets and the live numbered list
    # before comparing them. Never reformat the Other row (a local draft).
    rows = lines.copy()
    starts = [i for i, row in enumerate(lines) if
              (row.startswith("  • ") if folded else _NUMBER.fullmatch(row))]
    for i in starts if folded else starts[:-1]:
        if i+1 >= len(lines) or not lines[i+1].strip() or not lines[i+1].startswith("    "):
            continue
        label, tail = lines[i:i+2]
        if (not _NUMBER.fullmatch(tail) and " — " not in label and not label.endswith(" —")
                and not tail.strip().startswith("— ") and _queue_break(label, tail, width)):
            rows[i] += " —"
    return rows


def _followups(lines, width):
    # Read contiguous question/bullet blocks immediately above Working.
    # Previous answers below it no longer take up slots in the queue.
    work = next((i for i in range(len(lines)-1, -1, -1)
                 if _WORK["codex"].fullmatch(lines[i])), len(lines))
    answers = _trim(lines[work+1:])
    if answers:
        _require(answers[0].startswith("• Messages to be submitted "))
    sent = sum(s.startswith("  ↳ > ") for s in answers)
    requests = []
    for i in range(work-1, -1, -1):
        if not lines[i].startswith("? "):
            continue
        body = _trim(lines[i+1:work])
        if not body or any(s and not s.startswith("  ") for s in body):
            break
        head, choices = ["  " + lines[i][2:]], []
        for row in _queue_descriptions(body, width, folded=True):
            if row.startswith("  • "):
                choices.append(row[4:])
            elif row:
                if choices:
                    _require(row.startswith("    "))
                    choices[-1] = _join_question(choices[-1], row.strip())
                else:
                    head.append(row)
        requests.insert(0, (_queue_title(head, width), choices))
        work = i
    _before(lines[:work])
    return requests, sent


def _queued_question(lines, start, width, editor=None):
    earlier, sent = _followups(lines[:max(0, start)], width)
    partial = start < 0
    skipped = 0
    draft = ""
    if editor is not None:
        note = _QUEUE_NOTE.fullmatch(lines[start+1])
        _require(note and lines[start+2] in _ANSWER and not any(row in _ANSWER for row in lines[start+3:]))
        index, count = 1, int(note[1].split()[0])
        _require(len(earlier) >= count)
        (title, header), labels = earlier[-count]
        _require(1 <= len(labels) <= 8 and all(labels) and len(set(labels)) == len(labels))
        menu = _Menu([], [_Row(label) for label in labels], 0)
    else:
        content, footer = _footer(lines[start+1:], [_QUEUE_KEYS])
        _require(content)
        index, count = 1, 1
        if pos := re.fullmatch(r"  ([1-9]\d?) of ([1-9]\d?)", content[0]):
            index, count = int(pos[1]), int(pos[2])
            _require(index <= count)
            content = content[1:]
        _require((index < count) == ("next question" in footer))
        if partial:
            # Only the bottom of the panel survived. The distinct queue
            # bindings and Other row still identify the visible options.
            _require(all(not row or row.startswith("  ") for row in content))
            first = next((m for row in content if (m := _NUMBER.fullmatch(row))), None)
            _require(first)
            skipped = int(first["number"]) - 1
        menu = _menu(_queue_descriptions(content, width - 2, folded=False),
                     "codex", question=True, offset=skipped)
        _require(len(menu.rows) >= 2 and all(row.checked is None for row in menu.rows))
        extra = menu.rows.pop()
        if extra.label != "Other":
            _require(menu.focus == len(menu.rows))
            draft = extra.label
        title, header = _queue_title(menu.head, width)
        if len(earlier) >= count:
            (asked, topic), labels = earlier[index-count-1]
            _require(labels == menu.labels and (not title or (title, header) == (asked, topic)))
            partial = not title
            title, header = asked, topic
        else:
            # The transcript can scroll away. The live numbered rows
            # still identify the choices, never substitute a stale row.
            # A panel that shows its own question is whole without it.
            partial = partial or not title
            _require(title or extra.label == "Other")
    for row in menu.rows:
        _split_hint(row)
    state = menu.state("queued", draft)
    keys = [_move(state, n, "enter") for n in range(1, len(menu.rows)+1)]
    other = len(menu.rows) + 1
    text = _arrows(state, other)
    selected = replace(state, focus=str(other))
    text.append(Step(text="$text", recheck=bool(text), before=selected if text else None))
    text.append(Step(keys=["enter"], recheck=True, before=replace(selected, draft="$text")))
    step = f"{sent+index}/{sent+count}" if start >= 0 or count > 1 else ""
    # Count from the end of the live queue. Taking earlier answers shifts
    # index and count together. Clipping the transcript changes neither.
    position = count - index + 1
    result = _finish("codex", "choice", title, note=header, offset=skipped,
                     menu=menu, state=state, keys=keys, text=text, question=True, partial=partial,
                     roles=["neutral"] * len(menu.rows), context=(_QUEUE, str(position)))
    # The displayed step can include earlier answers still on screen.
    if step:
        result.prompt["step"] = step
    if editor is not None:
        result.state = replace(state, mode="folded")
        # Opening the panel changes how to answer, not which question
        # the phone saw. Still bind a local draft to the initial check.
        if editor:
            result.prompt["fp"] = _digest(("folded", result.prompt["fp"], editor))
        for steps in result.actions.values():
            steps[0] = replace(steps[0], recheck=True, before=state)
            steps.insert(0, Step(keys=["shift+left"], commits=False))
    return result


def _folded_queue(lines, width, screen):
    """Where a folded queue of questions stands above the editor, what is written in
    the editor, and the frame if its key may be pressed for the user."""
    if _QUEUE not in lines:
        return
    start = _start(lines, _QUEUE + "$")
    if not (start+2 < len(lines) and lines[start+2] in _ANSWER and _folded(lines)):
        return
    tail = _trim(lines[start+3:])
    if not (tail and _RULE.fullmatch(tail[0]) and len(tail) >= 4 and tail[1].startswith("›")):
        return
    editor = composer("codex", screen)
    _require(editor is not None and any(_WORK["codex"].fullmatch(s) for s in lines[:start]))
    frame = ""
    if (not editor and not screen.codex_side and not screen.panel and tail[2] == tail[0]
            and lines.count(_QUEUE) == 1 and not _dialog_controls("codex", lines)):
        # Compare the whole frame across the quiet period.
        # Only the working clock and countdown may advance.
        stable = ["Working" if _WORK["codex"].fullmatch(s) else s for s in lines]
        stable[start+1] = stable[start+1].partition(" · ")[0]
        frame = _digest((width, stable))
    return start, editor, frame


def hidden_question(screen):
    """The frame of a folded question whose words have left a small window, or "".
    Codex keeps no scrollback, but its key opens a panel that has all of them."""
    try:
        lines, _ = _unbox(_lines(screen, dialog=True))
        folded = _folded_queue(lines, screen.cols, screen)
        if not folded or not _QUEUE_NOTE.fullmatch(lines[folded[0]+1]):
            return ""
    except _Unsafe:
        return ""
    return folded[2] if parse("codex", screen) is None else ""


def has_queue(screen):
    return _QUEUE in screen.text


def _codex(lines, width, screen):
    if lines[-1].strip().startswith("enter submit"):
        if _QUEUE in lines:
            return _queued_question(lines, _start(lines, _QUEUE + "$"), width)
        # A small window has no room for the heading. Then the panel begins
        # below the working line, and what stands there is still all of it.
        work = [i for i, row in enumerate(lines) if _WORK["codex"].fullmatch(row)]
        return _queued_question(lines, work[-1] if work else -1, width)
    if folded := _folded_queue(lines, width, screen):
        start, editor, frame = folded
        result = _queued_question(lines, start, width, editor)
        result.queue_frame = frame
        return result
    i = _start(lines, r"(?:Would you like to (?:run|make) the|Do you want to approve network access to\b|"
                      r"Implement this plan\?$|Question \d+/)")
    _before(lines[:i])
    if lines[i].strip() == _PLAN:
        return _codex_plan(lines, i, width)
    if lines[i].strip().startswith("Question "):
        return _codex_question(lines[i:], width)
    # A proposed edit can change without changing Description or Destination.
    # Bind the adjacent preview when shown. It may be abbreviated and is
    # transcript output, so never infer a complete unified patch from it.
    preview = ""
    if lines[i].strip().startswith("Would you like to make"):
        before = _trim(lines[:i])
        start = end = len(before)
        while end:
            j = end - 1
            # The expander can change both its caption and its gutter.
            if j and re.match(r"^ +[0-9]+ [+-]", before[j-1]):
                j -= 1
            while j >= 0 and (not before[j] or before[j].startswith(" ")):
                j -= 1
            if j < 0 or not re.match(r"^• (?:Edited|Added|Deleted) ", before[j]):
                _require(not any(re.match(r"^ +(?:\+ |[0-9]+ [+-])", row) for row in before[j+1:end]))
                break
            _require(j + 1 < end)
            start = end = j
        preview = "\n".join(before[start:])
    return _codex_approval(lines[i:], preview, width)


# Claude Code 2.1.354. Start at the defining top rule, not at a similar
# heading, numbered plan item, filename or command inside the dialog.
_RULE = re.compile(r"─{6,}")
_SESSION_RULE = re.compile(r"─{6,} \S(?:.*\S)? ─")
_DASH = re.compile(r"╌{6,}")
_PLAN_FOOTER = r"ctrl\+g to edit in vs code · [^·]+\.md · esc to cancel"
_PLAN_INTRO = "Here is Claude's plan:"
_MANUAL = "Yes, manually approve edits"
_FEEDBACK = "Tell Claude what to change"
_FEEDBACK_HINT = "shift+tab to approve with this feedback"
_OTHER = "Type something else"
_FILE_QUESTIONS = {
    "Edit file": "Do you want to make this edit to ",
    "Overwrite file": "Do you want to overwrite ",
    "Create file": "Do you want to create ",
}


def _neutral_heading(heading):
    # In addition to the captured Bash/Read and file panels, Claude can
    # name a tool dynamically (server - tool (MCP), Use skill "name").
    # Never exempt a dynamic name from the sensitive-decision guard.
    name = unicodedata.normalize("NFKC", heading)
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    words = re.sub(r"[\W_]+", " ", name.casefold())
    _require(not _SENSITIVE.search(words))
    _require(not (_FOLDER.search(words) and _ACCESS.search(words)))
    _require(not re.search(r"\b(?:permissions?|access)\s+(?:(?:to|for)\s+)?[/~]", name.casefold()))


def _claude_body(lines, width, *, command):
    # Claude's displayed rule tracks the actual render width, even during
    # a resize when the enclosing pane rect still has the old dimensions.
    # Both renderers include one space of padding. Preserve every further
    # space, including the one sometimes carried over with the wrapped word.
    gutter = lines[0].startswith(" │")
    if gutter:
        _require(all(s.startswith(" │ ") or s == " │" for s in lines))
    else:
        _require(all(not s or (s.startswith(" ") and not s.startswith(" │")) for s in lines))
    padding = 3 if gutter else 1
    body = lines[0][padding:]
    for previous, current in zip(lines, lines[1:]):
        tail = current[padding:]
        soft = False
        if command and previous[padding:].isascii() and tail and tail.isascii():
            remaining = width - 1 - len(previous)
            word = re.match(r" +\S+", tail)
            soft = remaining == 0 or (remaining > 0 and word and len(word[0]) > remaining)
        body += ("" if soft else "\n") + tail
    _require(body.strip())
    return body


def _numbered_diff(path, lines, create, width):
    """Consume Claude's line-number gutter and (for Edit only) sign column."""
    _require(lines)
    changes = []
    gutter = 0
    complete = True
    for i, line in enumerate(lines):
        if create:
            # A leading '-' in a new Markdown file is part of its content!
            match = re.fullmatch(r" +([1-9]\d{0,7})(?: (.*))?", line)
            if match:
                changes.append((int(match[1]), "+", match[2] or ""))
        else:
            match = re.fullmatch(r" +([1-9]\d{0,7})(?: ([-+ ])(.*))?", line)
            if match:
                gutter = match.end(1) + 2
                changes.append((int(match[1]), match[2] or " ", match[3] or ""))
            elif (gutter and changes[-1][1] == " " and line[gutter:].strip()
                  and line.startswith(" " * gutter) and not line[gutter].isspace()
                  and _cells(lines[i-1]) < width
                  and _cells(lines[i-1]) + 1 + _cells(line.split()[0]) > width):
                # Claude wraps unchanged context in an empty number/sign
                # gutter. Never infer whitespace inside an added/removed line.
                number, sign, prior = changes[-1]
                changes[-1] = (number, sign, prior + " " + line[gutter:])
                continue
        if not match:
            # An indented continuation or a collapsed range doesn't prove
            # its original line contents. Keep the preview verbatim instead.
            _require(line.startswith(" ") and not _NUMBER.fullmatch(line))
            gutter = 0
            complete = False
    _require(changes and any(sign != " " for _, sign, _ in changes))
    diff = _numbered_hunk(path, changes, create) if complete else ""
    if not diff:
        return path + "\n" + "\n".join(lines), ""
    return path, diff


def _numbered_hunk(path, changes, create):
    """Only synthesize a hunk if every visible old/new line number agrees."""
    first = changes[0][0]
    old = new = first
    if create and first != 1:
        return ""
    for number, sign, _ in changes:
        if number != (old if sign == "-" else new):
            return ""
        old += sign != "+"
        new += sign != "-"
    old_count, new_count = old - first, new - first
    old_start = first if old_count else first - 1
    new_start = first if new_count else first - 1
    source, target = (path, path) if path.startswith("/") else ("a/" + path, "b/" + path)
    if create:
        source = "/dev/null"
    hunk = f"@@ -{old_start},{old_count} +{new_start},{new_count} @@"
    return "\n".join([f"--- {source}", f"+++ {target}", hunk] +
                     [sign + text for _, sign, text in changes])


def _claude_answer(menu, state, *, multi=False, plan=False):
    """The last numbered row opens an editor. It isn't an answer by itself."""
    editor = len(menu.rows) + 1
    focus = int(state.focus)
    keys = _digits(menu)
    if focus == editor:
        # Printable digits in the editor are data. Move away first and
        # recheck the target before selecting or toggling.
        keys = [_move(state, i, "space" if multi else "enter") for i in range(1, editor)]
    text = []
    if focus != editor:
        if plan:
            text.append(Step(text=str(editor), commits=False))
        else:
            text.extend(_arrows(state, editor))
    selected = replace(state, focus=str(editor))
    return keys, text + _claude_paste(selected, multi, bool(text))


def _claude_paste(selected, multi, recheck):
    editor = int(selected.focus)
    text = [Step(text="$text", recheck=recheck, before=selected if recheck else None)]
    checks = selected.checked
    if multi and str(editor) not in checks:
        checks += (str(editor),)
    pasted = replace(selected, draft="$text", checked=checks)
    if multi:
        # Pasting ticks Other. Enter in that editor only leaves the editor.
        # Move explicitly and prove Next/Submit has focus before committing.
        text.append(Step(keys=["down"], recheck=True, before=pasted, commits=False))
        pasted = replace(pasted, focus=str(editor + 1))
    text.append(Step(keys=["enter"], recheck=True, before=pasted))
    return text


def _plan_words(text, *, markdown=False):
    """Keep the physical rows for literal code checks after matching prose."""
    words, rows = [], {}
    fence = ""
    for row in text.splitlines():
        s = row.strip()
        if markdown and (not fence and s.startswith(("```", "~~~")) or fence and s == fence):
            fence = "" if fence else s[:3]
            continue
        if not s:
            continue
        if not markdown or fence:
            rows[len(words)] = row
        if not markdown:
            if re.fullmatch(r"[─━┌┐└┘├┤┬┴┼╭╮╯╰]+", s):
                continue
            if s.startswith("│") and s.endswith("│"):
                s = s.replace("│", " | ")
            s = re.sub(r"^[•◦▪] +", "", s)
        elif not fence:
            if (re.fullmatch(r"-{3,}|\*{3,}|_{3,}", s)
                    or re.fullmatch(r"\|[ |:\-]+\|", s)):
                continue
            if s.startswith("|") and s.endswith("|"):
                s = s.replace("|", " | ")
            s = re.sub(r"^(?:#{1,6}|[-+*•◦▪]|>) +", "", s)
            s = re.sub(r"!?\[([^\[\]]+)\]\((?:[^()]|\([^()]*\))*\)", r"\1", s)
            # Paired emphasis, not multiplication, globs or snake_case.
            s = re.sub(r"(?<!\w)(\*{1,3})(?=\S)([^*]+?)(?<=\S)\1(?!\w)", r"\2", s)
            s = re.sub(r"(?<!\w)(_{1,2})(?=\S)([^_]+?)(?<=\S)\1(?!\w)", r"\2", s)
            s = s.replace("`", "")
        words.extend(s.split())
    return " ".join(words), rows


@dataclass
class ClaudePlan:
    """A verified menu and a visible slice. Never itself an actionable prompt."""
    path: str
    visible: str
    above: bool
    below: bool
    menu: _Menu
    state: State
    elided: bool = False

    def decline(self):
        # Only Esc is safe when the file behind a clipped plan is unknown.
        menu = _Menu([], [_Row("No, keep planning")], 0)
        parsed = _finish("claude", "plan", "Would you like to proceed?", menu=menu,
                         state=self.state, roles=["reject"], keys=[[Step(keys=["esc"])]],
                         context=(self.path, self.visible, self.menu.labels))
        return replace(parsed, preview=True)

    def complete(self, markdown: str | None) -> Parsed | None:
        detail = self.visible
        context = ("Ready to code?", self.path, _FEEDBACK, _FEEDBACK_HINT)
        if markdown is not None and self.matches(markdown):
            detail = markdown
            # Unlike a screen wrap, even a whitespace-only edit to the file
            # can change code. Keep its exact digest through _identity.
            context += (sha256(markdown.encode()).hexdigest(),)
        elif self.above or self.below:
            return None
        roles = ["accept" if s == _MANUAL else "accept_more" for s in self.menu.labels]
        keys, text = _claude_answer(self.menu, self.state, plan=True)
        try:
            return _finish("claude", "plan", "Would you like to proceed?", menu=self.menu,
                           detail=detail, note=_PLAN_INTRO, keys=keys, text=text,
                           state=self.state, roles=roles, context=context)
        except _Unsafe:
            return None

    def matches(self, markdown):
        if len(markdown.encode()) > PLAN_LIMIT or any(
                c not in "\n\r\t" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in markdown):
            return False
        visible, rows = _plan_words(self.visible)
        # A line at either scrolled edge can start or end mid-sentence.
        # Require all visible words, including both boundaries, in sequence.
        if not visible or not re.search(r"\w", visible):
            return False
        source, code = _plan_words(markdown, markdown=True)
        start = (" " + source + " ").find(" " + visible + " ")
        if start < 0:
            return False
        first = source.count(" ", 0, start)
        end = first + len(visible.split())
        return all(rows.get(i-first) == row for i, row in code.items()
                   if i < end and i + len(row.split()) > first)


def _claude_plan(menu, body, footer, width, *, above=False, below=False):
    _require(_words(menu.head) == "Would you like to proceed?")
    field = menu.rows.pop()
    _require(field.hint == _FEEDBACK_HINT)
    # Only the editor has a hint. On the other rows a continuation belongs
    # to the label, so a wrapped qualifier cannot be lost from a grant.
    for row in menu.rows:
        if row.hint:
            row.label += " " + row.hint
            row.hint = ""
    _require(menu.labels.count(_MANUAL) == 1 and all(s.startswith("Yes") for s in menu.labels))
    draft = "" if field.label == _FEEDBACK else field.label
    path = re.split(r"[·•|]", footer)[1].strip()
    # Even with both dashed rails present, a right-edge scroll mark must
    # prevent the screen-only fallback. Never strip an inline arrow.
    body = _trim(body)
    _require(body)
    if body[0].endswith("↑") and _cells(body[0]) in (width, width + 2):
        above = True
        body[0] = body[0][:-1].rstrip()
    if body[-1].endswith("↓") and _cells(body[-1]) in (width, width + 2):
        below = True
        body[-1] = body[-1][:-1].rstrip()
    visible = _prose(body, width - 1, padding=1)
    _safe_text(visible)
    _safe_text(path)
    return ClaudePlan(path, visible, above, below, menu, menu.state("plan", draft))


def _inset_plan(panel, width):
    # The overline and decision controls stay fixed while Page Down scrolls
    # the whole approval header and one or both dashed rails out of view.
    rule, dash = "─" * width, "╌" * width
    _require(panel.count(rule) == 1)
    i = panel.index(rule)
    _require(i > 0)
    preview = panel[:i]
    above, below = preview[0].endswith("↑"), preview[-1].endswith("↓")
    controls, footer = _footer(panel[i+1:], [_PLAN_FOOTER], original=True)
    # A narrow picker can omit the introduction and the upper rail.
    # It is always a slice, even when only the lower scroll mark remains.
    elided = "…" in footer and _cells(footer) + len("~/.claude/plans/") > width
    clipped = elided and below and not above and preview[0] != " Ready to code?"
    if not above and not below:
        return _claude_approval(panel, width, False)
    for at, marked in ((0, above), (-1, below)):
        if marked:
            _require(_cells(preview[at]) == width + 2 or
                     (clipped and preview[at].endswith("  ↓") and width-2 <= _cells(preview[at]) <= width))
            preview[at] = preview[at][:-1].rstrip()
    above |= clipped
    preview = _trim(preview)
    if not above:
        _require(preview and preview[0] == " Ready to code?")
        preview = _trim(preview[1:])
        _require(preview and preview[0].strip() == _PLAN_INTRO)
    if preview and preview[0].strip() == _PLAN_INTRO:
        preview = _trim(preview[1:])
    if not above:
        _require(preview and preview[0] == dash)
    if preview and preview[0] == dash:
        preview = preview[1:]
    if not below:
        _require(preview and preview[-1] == dash)
    if preview and preview[-1] == dash:
        preview = preview[:-1]
    _require(not any(_DASH.fullmatch(s) or _RULE.fullmatch(s) for s in preview))
    menu = _menu(controls, "claude", descriptions=True, approval=True, wrap_width=width)
    plan = _claude_plan(menu, preview, footer, width, above=above, below=below)
    return replace(plan, elided=elided)


def _claude_approval(lines, width, bold):
    heading = lines[0].strip()
    plan = heading == "Ready to code?"
    fetch = heading == "Fetch"
    _require(heading and lines[0] == " " + heading and heading[0] not in "›❯▸>")
    _require(not _NUMBER.fullmatch(lines[0]) and not _RAIL.fullmatch(heading)
             and not _OVERLAY.fullmatch(heading))
    _question_safe(heading)
    # An agent in the background asks in the same dialog, with its name behind the title.
    heading, _, agent = heading.partition(" · from the ")
    _require(not agent or re.fullmatch(r"\S.{0,80} agent", agent))
    asker = agent and "From the " + agent
    pattern = (_PLAN_FOOTER if plan else r"enter to confirm · esc to cancel" if fetch
               else r"tab to amend · (?:ctrl\+x ctrl\+k (?:twice )?to stop background agents · )?esc to cancel")
    content, footer = _footer(lines[1:], [pattern], original=True)
    separators = [i for i, s in enumerate(content) if _DASH.fullmatch(s)]
    _require(len(separators) == 2 and all(len(content[i]) == width for i in separators))
    a, b = separators
    summary, body, controls = _trim(content[:a]), content[a + 1:b], _trim(content[b + 1:])
    _require(body and controls and not any(_RULE.fullmatch(s) for s in summary))
    if not bold and heading not in _FILE_QUESTIONS and heading != "Bash command" and not plan:
        # In plain text a lone description above the blank separator could
        # be a clipped heading. Require a distinct summary or an immediately
        # adjacent rail. Don't promote a wrapped description to a heading.
        if summary:
            first_word = summary[0].split()[0]
            _require(len(lines[0]) + 1 + len(first_word) < width)
        else:
            _require(_DASH.fullmatch(lines[1]))
    if plan:
        _require(_words(summary) == _PLAN_INTRO and controls[0] == "─" * width)
        controls = _trim(controls[1:])
    command = heading == "Bash command"
    detail = "" if plan or heading in _FILE_QUESTIONS else _claude_body(
        body, width, command=command or heading == "Read file")
    menu = _menu(controls, "claude", descriptions=plan, approval=True,
                 wrap_width=width, command=detail)
    question = _words(menu.head)
    if plan:
        return _claude_plan(menu, body, footer, width)
    if fetch:
        _require(question == "Do you want to allow Claude to fetch this content?"
                 and _words(summary).startswith("Claude wants to fetch content from ")
                 and re.match(r" url: https?://\S", body[0])
                 and any(line.startswith(" prompt: ") for line in body[1:]))
        roles = _approval_roles(menu, "Yes", ("No, and tell Claude what to do differently",))
        detail = _body(_descriptions(body, width - 1))
        return _approval("claude", heading, menu, detail, roles, note=_prose(summary, width - 1),
                         context=question)
    roles = _approval_roles(menu, "Yes", ("No",))
    warning = ""
    if heading == "Bash command" and len(menu.head) > 1:
        # Bash can interpose a warning paragraph after the lower rail.
        # Keep it on the phone and in the fingerprint. It cannot supply
        # another question, an option, or a continuation of the command.
        notice = menu.head[:-2]
        _require(not menu.head[-2] and notice and all(
            re.fullmatch(r" [^\s❯›>▸].*", line) and not _RAIL.fullmatch(line.strip())
            and not line.strip().startswith("Do you want to") for line in notice))
        warning = _prose(notice, width - 1)
        question = menu.head[-1].strip()
    neutral = question == "Do you want to proceed?"
    if neutral:
        _neutral_heading(heading)
    if heading in _FILE_QUESTIONS:
        _require(summary)
        path = _words(summary)
        create = heading == "Create file"
        prefix = _FILE_QUESTIONS[heading]
        # A wrapped path is verifiable only when it repeats the preview path.
        if summary[0].startswith(" │ "):
            path = _claude_body(summary, width, command=True)
            _require("\n" not in path and all(s.startswith(" ") for s in menu.head))
            question = _claude_body(menu.head, width, command=True)
        _require(neutral or question == prefix + path + "?")
        detail, diff = _numbered_diff(path, body, create, width)
        return _approval("claude", heading if neutral else question, menu, detail, roles,
                         diff=diff, note=asker, context=(heading, question, asker))
    _require((len(menu.head) == 1 or warning) and (summary or not command))
    if heading == "Edit notebook":
        # The gutter describes a cell, not a hunk in the notebook's JSON.
        path = summary[0].strip() if summary else ""
        _require(len(summary) >= 2 and path.endswith(".ipynb"))
        _require(neutral or question == _FILE_QUESTIONS["Edit file"] + path.rsplit("/", 1)[-1] + "?")
        note = _body(summary[1:])
        detail = path + "\n" + detail
    else:
        _require(neutral)
        note, before = _annotations(summary, width - 1, bash=command)
        warning = "\n\n".join(filter(None, (before, warning)))
    return _approval("claude", heading, menu, detail, roles, note="\n".join(filter(None, (asker, note))),
                     warning=warning, context=(question, asker) if asker else question)


_ASK_TIPS = (r"(?:↑/↓ to navigate · )?(?:←/→ to switch · )?"
             r"(?:enter to (?:select|submit|confirm)|space to toggle)"
             r"(?: · ctrl\+g to edit in vs code)? · esc to cancel")


def _ask_tabs(line, ansi, review):
    # The reverse-video tab is authoritative even when every tab has a
    # check. An answered tab can be revisited; counting ticks is unsafe.
    if line.startswith("Ask · "):
        _require(line[6:].strip() and not review)
        return "1/1", (line[6:],)
    cells = re.split(r" {3,}", line.removeprefix("Ask  "))
    _require(line.startswith("Ask  ") and 3 <= len(cells) <= 5 and cells[-1] == "Submit")
    names = tuple(c.removesuffix(" ✔") for c in cells)
    _require(len(set(names)) == len(names) and all(names))
    highlighted = re.findall(r"\x1b\[7m +([^\x1b]+?) *\x1b\[0m", ansi)
    _require(len(highlighted) == 1 and highlighted[0] in cells)
    active = cells.index(highlighted[0])
    _require(review == (active == len(cells) - 1))
    return ("" if review else f"{active + 1}/{len(cells)-1}"), names


def _claude_question(lines, ansi, planning, width, *, clipped=False):
    header = lines[0].strip()
    content, footer = _footer(lines[1:], [_ASK_TIPS])
    _require(content)
    next_row = re.fullmatch(r" *(❯)? +(Next|Submit)", content[-1])
    if next_row:
        content = _trim(content[:-1])
    next_focus = bool(next_row and next_row[1])
    # Claude indents soft-wrapped labels exactly like descriptions. Look
    # up the ordinal's color in this frame. The description shares it,
    # while the label can be highlighted or unstyled. This only affects
    # presentation, never where a numbered option starts.
    label_lines = set()
    if ansi:
        offset = next(i for i in range(1, len(lines)) if lines[i])
        painted = ansi[offset:offset+len(content)]
        colors = {m[1] for line, row in zip(content, painted) if _NUMBER.fullmatch(line)
                  if (m := re.search(r"(\x1b\[38;[0-9;]+m)\d\.", row))}
        if len(colors) == 1:
            dim = colors.pop()
            for i in range(len(painted)-2, -1, -1):
                if (_NUMBER.fullmatch(content[i]) or dim in painted[i]
                        or _NUMBER.fullmatch(content[i+1])):
                    continue
                if dim in painted[i+1] or i+1 in label_lines:
                    label_lines.add(i)
    # Scroll marks belong to the viewport. A slice may start at a later
    # ordinal. Never renumber it or infer a write-in row below the fold.
    for i in (0, -1):
        if content and re.search(r"(?:^|  +)[↑↓]$", content[i]):
            clipped = True
            content[i] = content[i][:-1].rstrip()
    content = _trim(content)
    first = next((m for row in content if (m := _NUMBER.fullmatch(row))), None)
    _require(first)
    skipped = int(first["number"])-1 if clipped else 0
    menu = _menu(content, "claude", descriptions=True, extra_focus=next_focus, question=True,
                 label_lines=label_lines, hint_edge=width - 2, offset=skipped)
    review = menu.labels == ["Submit answers", "Cancel"]
    step, tabs = _ask_tabs(header, ansi[0] if ansi else "", review) if header else ("", ())
    # Narrow layouts and the focused Next row omit navigation hints.
    # The active tab and action-specific footer are still mandatory.
    _require("to switch" not in footer or len(tabs) > 1 or not header)
    if review:
        _require(not next_row and not skipped and "enter to select" in footer)
        answers = []
        for row in menu.head:
            if len(answers) < len(tabs)-1 and row.strip().startswith(tabs[len(answers)] + ":"):
                answers.append(row.strip())
            else:
                _require(answers and row.startswith("    ") and row.strip())
                answers[-1] = _join_question(answers[-1], row.strip())
        _require(len(answers) == len(tabs)-1)
        _require(all(row.checked is None and not row.hint for row in menu.rows))
        return _finish("claude", "choice", "Submit answers", detail="\n".join(answers), question=True,
                       menu=menu, roles=["neutral", "reject"], keys=_digits(menu),
                       context=(tabs, planning))
    title = _question_text(s.removeprefix("  │ ") for s in menu.head)
    partial = clipped or not title
    if skipped or (clipped and menu.labels[-1] != _OTHER and "ctrl+g to edit" not in footer):
        _require("enter to select" in footer and not next_row and all(r.checked is None for r in menu.rows))
        if menu.labels[-1] == _OTHER:
            menu.rows.pop()
        _require(menu.focus < len(menu.rows))
        return _finish("claude", "choice", title, step=step, menu=menu, question=True, partial=True,
                       roles=["neutral"] * len(menu.rows), context=(planning, tabs, str(skipped)),
                       offset=skipped, keys=[[Step(text=str(skipped+i+1))] for i in range(len(menu.rows))])
    multi = next_row is not None
    _require(all((row.checked is not None) == multi for row in menu.rows))
    _require(len(menu.rows) >= 3 and not menu.rows[-1].hint)
    if not all(r.hint for r in menu.rows[:-1]):
        _require(menu.labels[-1] == _OTHER or "ctrl+g to edit" in footer)
        partial = True
    if multi and tabs:
        _require(next_row[2] == ("Submit" if len(tabs) == 1 else "Next"))
    editing = menu.focus == len(menu.rows) - 1
    action = ("enter to confirm" if next_focus or (multi and editing) else
              "space to toggle" if multi else "enter to submit" if editing else "enter to select")
    _require(action in footer and editing == ("ctrl+g to edit" in footer))
    extra = menu.rows[-1]
    draft = "" if extra.label == _OTHER else extra.label
    _require(not multi or bool(draft) == extra.checked)
    state = menu.state("multi" if multi else "choice", draft)
    menu.rows.pop()
    keys, text = _claude_answer(menu, state, multi=multi)
    return _finish("claude", "choice", title, step=step, menu=menu, text=text, state=state,
                   question=True, partial=partial,
                   roles=["neutral"] * len(menu.rows), keys=keys, context=(planning, tabs, _OTHER),
                   advance=next_row[2] if multi else "")


def _claude_switch(lines):
    # The cache warning names the destination twice. Both must agree.
    panel = _claude_panel(lines)
    _require(panel and panel[0] == "  Switch model?" and
             all(not row or row.startswith("  ") for row in panel))
    menu = _menu(panel[1:], "claude")
    match = re.fullmatch(r"Yes, switch to (" + engine.CLAUDE_NAME + ")", menu.labels[0])
    _require(match and menu.labels[1:] == ["No, go back"])
    warning = "Your next response will be slower and use more tokens"
    detail = ("This conversation is cached for the current model. Switching to " +
              match[1] + " means the full history gets re-read.")
    _require(_words(menu.head) == warning + " " + detail)
    answer = _approval("claude", "Switch model?", menu, detail, ["accept", "reject"],
                       [_move(menu.state(), i, "enter") for i in (1, 2)], kind="choice", warning=warning)
    return replace(answer, switch_model=match[1])


def _claude(lines, ansi):
    # A named session adds a single decorative line *below* the controls.
    # Match the actual dialog rail, not the potentially stale pane rect.
    session_width = None
    if _SESSION_RULE.fullmatch(lines[-1]):
        session_width = _cells(lines[-1])
        lines = lines[:-1]
        while lines and not lines[-1]:
            lines.pop()
    if "  Switch model?" in lines and lines[-1:] == ["  enter to confirm · esc to cancel"]:
        return _claude_switch(lines)
    if (lines[0].startswith("  │ ") or _NUMBER.fullmatch(lines[0])) and any(
            row.endswith((". " + _OTHER, "] " + _OTHER)) for row in lines):
        # A tall question can scroll its tabs and the top rule off-screen.
        return _claude_question([""] + lines, [""] + ansi if ansi else [], "", session_width or 80,
                                clipped=True)
    # The inset plan picker has a full-width overline and two cells of
    # padding on each side. Its inner rails and controls use the ordinary
    # plan layout. Do not infer a top edge from a clipped plan body.
    elided = "…" in lines[-1] and re.fullmatch(_PLAN_FOOTER, lines[-1].strip(), re.I)
    inset = next((i for i in range(len(lines)-2, -1, -1)
                  if (lines[i+1] == "   Ready to code?" or lines[i+1].endswith("↑") or elided)
                  and re.fullmatch("▔{10,}", lines[i])), None)
    if inset is not None and not any(_RULE.fullmatch(row) for row in lines[inset+1:]):
        _before(lines[:inset])
        _require(session_width in (None, len(lines[inset])))
        panel = lines[inset+1:]
        _require(all(not row or row.startswith("  ") for row in panel))
        return _inset_plan([row[2:] for row in panel], len(lines[inset])-4)
    # The plan picker has a second solid rule below the preview.
    rules = [i for i, s in enumerate(lines) if _RULE.fullmatch(s)]
    _require(rules)
    top = rules.pop()
    tail = _trim(lines[top+1:])
    if tail and tail[0].strip() == "Would you like to proceed?":
        _require(rules)
        top = rules.pop()
    _require(session_width in (None, len(lines[top])))
    _require(top + 1 < len(lines))
    _before(lines[:top])
    start = top + 1
    heading = lines[start].strip()
    if heading.startswith(("Planning: ", "Ask · ", "Ask  ")):
        ask = _start(lines[start:], r"Ask (?:· | )") + start
        prefix = _trim(lines[start:ask])
        _require(not prefix or prefix[0].strip().startswith("Planning: "))
        # A planning path can hard-wrap inside its filename.
        planning = "".join(s.strip() for s in prefix)
        return _claude_question(lines[ask:], ansi[ask:], planning, len(lines[top]))
    bold = bool(ansi and "\x1b[1m" in ansi[start])
    if ansi and "\x1b[38;" in ansi[top]:
        # On compact layouts a summary or filename can immediately touch
        # the dashed rail. It must never stand in for the colored heading.
        _require(bold and "\x1b[38;" in ansi[start])
    return _claude_approval(lines[start:], len(lines[top]), bold)


# Antigravity CLI 1.6.4. A plain rejection can precede persistent denials.
_AGY_APPROVALS = {
    "Run this command?": ("Command", "Yes, run command", ("No, decline", "No, cancel", "No, deny")),
    "Accept this file edit?": ("Pending edit", "Yes, accept this change", ("No, reject this change",)),
    "Allow creation of this file?": ("Create file", "Yes, allow creation", ("No, deny creation",)),
}
_NAV = r"(?:↑/↓|↑↓|↑ ↓|↕) navigate (?:· )?"
_AGY_FOOTER = _NAV + r"(?:enter (?:select|confirm) (?:· )?)?tab amend(?: (?:· )?esc cancel)?"
_AGY_FILE_FOOTER = _NAV + r"tab amend · f full diff"
_AGY_COMMAND_KEYS = _NAV + r"tab amend · ctrl\+g edit/expand command"
_AGY_FILE_KEYS = _NAV + r"f full diff"
_AGY_QUESTION = r"Question (\d+/\d+)(?::(?: (.+))?)?"
_MODEL = (r"(?:(?:Gemini [\w. -]+|Claude (?:Opus|Sonnet) \d+\.\d+) · (?:none|low|medium|high|xhigh|max)"
          r"|Orchestrator(?: \((?:Neon|Carbon)\))?)")
_AGY_BADGE = r"⚑ [1-9]\d* needs you · (?i:alt\+\[ agents)"
_AGY_STATUS = re.compile(r"(?i:esc to cancel)(?: +(?:(?:(?:auto|accept-edits|plan) · )?" + _MODEL +
                         r"(?: · " + _AGY_BADGE + r")?|" + _AGY_BADGE + r"))?")
_ARTIFACT_KEYS = (r"keyboard: ↑/↓ navigate y/n approve/reject shift\+a approve all "
                  r"p preview ctrl\+g open in editor esc done")


def _artifact_focus(row):
    # Unlike the numbered lists, the focused action on an artifact has no
    # text caret. Require exactly one inverse-video or background-colour span.
    focus = []
    for codes, name in re.findall(r"\x1b\[([\d;]+)m *(open|approve|reject) *(?=\x1b\[)", row):
        codes = re.sub(r"(?:^|;)38;(?:5;\d+|2;\d+;\d+;\d+)", "", codes)
        if re.search(r"(?:^|;)(?:7|4[0-8]|10[0-7])(?:;|$)", codes):
            focus.append(name)
    _require(len(focus) == 1)
    return focus[0]


def _agy_plan(lines, ansi, width):
    # docs/cli/modes, modes-plan-execution. No bulk approval, no hidden
    # artifact, no ellipsized preview, no guessed current keyboard shortcut.
    if re.fullmatch("plan · " + _MODEL, lines[-1].strip()):
        lines = _trim(lines[:-1])
    body, _ = _footer(lines[1:], [_ARTIFACT_KEYS])
    _require(len(body) >= 3 and re.fullmatch(
        r"[›❯>] [□☐] (?:new )?implementation_plan\.md +open +approve +reject", body[0].strip()))
    candidates = [s for s in ansi.splitlines() if _STYLE.sub("", s).rstrip() == body[0]]
    _require(len(candidates) == 1)
    focus = _artifact_focus(candidates[0])
    _require(all(s.strip().startswith("│") for s in body[1:]))
    rows = [s.replace("│", " ", 1) for s in body[1:]]
    _require(not re.search(r"(?im)^ *(?:…|\.{3}(?= |$|\d)|\[?\d+ (?:more (?:lines?|rows?)|(?:lines?|rows?) hidden)\]? *$"
                           r"|还有 *\d+ *行)", "\n".join(rows)))
    # A Markdown paragraph has soft breaks. No rail here proves the
    # width, and the pane rectangle can still describe another layout.
    preview = _prose(rows, None)
    _require(preview.startswith("# ") and "\n" in preview)
    menu = _Menu([], [_Row("Approve", "y"), _Row("Reject", "n")], 0)
    return _finish("agy", "plan", "implementation_plan.md", detail=preview, menu=menu,
                   roles=["accept", "reject"], keys=[[Step(text="y")], [Step(text="n")]],
                   state=State(focus=focus, mode="artifact"), context=body[0].strip())


def _agy_panel(lines, heading):
    """The rail belongs to the named panel immediately above its contents."""
    start = _start(lines, heading + "$")
    _before(lines[:start])
    panel = _trim(lines[start + 1:])
    _require(panel and _RULE.fullmatch(panel[0]))
    return _trim(lines[:start]), len(panel[0]), _trim(panel[1:])


def _agy_preview(body, create, *, numbered):
    _require(len(body) >= 2)
    shortcut = body[-1].strip().lower() == "shift+tab to auto-approve file edits"
    # In accept-edits mode the hint is not there, although a path outside of the
    # workspace still asks.
    _require(not (numbered and shortcut and create))
    if shortcut:
        body = _trim(body[:-1])
    note = ""
    if body and body[-1].strip().startswith("Reason: "):
        note = body[-1].strip()
        body = _trim(body[:-1])
    _require(len(body) >= 2)
    summary = re.fullmatch(r"(.+?) +\+(\d{1,5})(?: +-([0-9]{1,5}))?", body[0].strip())
    _require(summary)
    path, plus, minus = summary[1], int(summary[2]), int(summary[3] or 0)
    _require(plus + minus > 0 and (not create or minus == 0))
    changes = []
    column = None
    for row in body[1:]:
        if numbered:
            # 1.6.4 uses two spaces on either side of the sign column.
            # Terminal right trimming leaves just the number on blank context.
            match = re.fullmatch(r" +([1-9]\d{0,7})(?:  ([ +\-])(?:  (.*))?)?", row)
            _require(match and column in (None, match.end(1)))
            column = match.end(1)
            sign = match[2] or " "
            _require(not create or sign == "+")
            changes.append((int(match[1]), sign, match[3] or ""))
            plus -= sign == "+"
            minus -= sign == "-"
        elif row.strip():
            change = re.match(r"^ *\d+ +([+-])(?: |$)", row)
            _require(change)
            plus -= change[1] == "+"
            minus -= change[1] == "-"
            if create:
                # The compact preview has one space on each side of '+'.
                match = re.fullmatch(r" *([1-9]\d{0,7}) \+(?: (.*))?", row)
                if match:
                    changes.append((int(match[1]), "+", match[2] or ""))
    _require(plus == minus == 0)
    if changes and len(changes) == len(body) - 1:
        diff = _numbered_hunk(path, changes, create)
        if diff:
            return path, diff, note
    # Compact edits and discontinuous previews don't establish an
    # exact hunk. Keep the displayed preview, including the line numbers.
    return _body(body), "", note


def _agy_additions(detail, label):
    """Compact creation can also show additions without line numbers."""
    header, *rows = detail.split("\n")
    if not rows or not header.startswith(label) or not all(row == "+" or row.startswith("+ ") for row in rows):
        return detail, ""
    changes = [(n, "+", row[2:]) for n, row in enumerate(rows, 1)]
    return header, _numbered_hunk(header.removeprefix(label), changes, True)


def _agy_paste(state):
    # Space and paste on Write-in itself do nothing. Enter opens a separate
    # editor, whose only actions are Submit and Back.
    editor = replace(state, mode="write-in")
    return [Step(text="$text", recheck=True, before=editor),
            Step(keys=["enter"], recheck=True, before=replace(editor, draft="$text"))]


def _agy_question(prefix, lines, width, *, clipped=False):
    header = re.fullmatch(_AGY_QUESTION, lines[0].strip())
    _require(header or clipped)
    step = header[1] if header else ""
    index, total = _step(step) if header else (0, 0)
    navigation = ("← back · " if index > 1 else "") + ("→ next · " if index < total else "")
    last = index == total > 1
    submit = "submit all" if last else "select"
    if clipped:
        navigation = "(?:← back · )?(?:→ next · )?"
        submit = "(?:submit all|select)"
    multi_keys = (_NAV + navigation + "space toggle · enter submit"
                  + ("(?: all)?" if clipped else " all" if last else "") + " · esc skip")
    select = _NAV + navigation + "enter " + submit + " · esc skip"
    write_in = _NAV + navigation + "(?:space toggle · )?enter write-in · esc skip"
    editing = "enter submit · esc back"
    content, footer = _footer(lines[1:], [
        multi_keys, select, write_in, editing,
        "(?:" + _NAV + r")?(?:space toggle (?:· )?)?enter select (?:· )?esc skip",
        r"enter submit (?:· )?esc skip",
    ])
    if (clipped or any(" — " in row or "Write-in..." in row for row in content)
            or (prefix and _RAIL.fullmatch(prefix[-1]))):
        # The echo and panel wrap independently. Either prefix can occupy
        # a whole line. A missing echo is possible on a short screen.
        before = []
        if len(prefix) == 1 and _RULE.fullmatch(prefix[0]):
            width = len(prefix[0])  # the heading itself scrolled off
        elif prefix:
            before, width, body = _agy_panel(prefix, "Question")
            _require(not body)
        starts = [i for i, row in enumerate(before) if row == "?" or row.startswith("? ")][-total:]
        questions = [_question_text([before[a][1:]] + before[a+1:b])
                     for a, b in zip(starts, starts[1:] + [len(before)])]
        draft = ""
        if footer == editing:
            field = _start(content, "Your answer:$")
            value = content[field+1:]
            _require(not value or (len(value) == 1 and value[0].startswith("  ")))
            draft = value[0][2:] if value else ""
            content = _trim(content[:field])
        menu = _menu(content, "agy", wrap_width=width, question=True)
        title = _question_text([header[2] or ""] + menu.head) if header else _question_text(menu.head)
        partial = clipped or len(questions) < total or not title
        if len(questions) == total and total:
            echo = questions[index-1]
            _require(not title or not echo or echo == title)
            title = title or echo
        _require(len(menu.rows) >= 3 and menu.rows[-1].label == "Write-in...")
        editor = menu.rows.pop()
        _require(editor.checked is None)
        multi = menu.rows[0].checked is not None
        _require(all((row.checked is not None) == multi for row in menu.rows))
        if menu.focus == len(menu.rows):
            _require(footer == editing or (re.fullmatch(write_in, footer) and multi == ("space toggle" in footer)))
        else:
            _require(re.fullmatch(multi_keys if multi else select, footer))
        for row in menu.rows:
            _split_hint(row)
        _require(all(row.hint for row in menu.rows) or not any(row.hint for row in menu.rows))
        state = menu.state("write-in" if footer == editing else "multi" if multi else "choice", draft)
        keys = [_move(state, n, "space" if multi else "enter") for n in range(1, len(menu.rows)+1)]
        if footer == editing:
            text = _paste(state)
        else:
            text = _move(state, len(menu.rows)+1, "enter")
            text[-1].commits = False
            text.extend(_agy_paste(replace(state, focus=str(len(menu.rows)+1))))
        advance = ("Submit All" if last else "Submit") if multi else ""
        detail = title if _cells(title) > 160 else "Submit All" if last else ""
        parsed = _finish("agy", "choice", title, step=step, detail=detail, menu=menu,
                         state=state, keys=keys, roles=["neutral"] * len(menu.rows), text=text,
                         advance=advance, context=(questions, editor.label), question=True, partial=partial)
        if not parsed.preview and not draft and state.mode != "write-in" and menu.rows[0].hint:
            parsed.agy_question = (tuple(questions), index, multi, tuple(row.label for row in menu.rows))
        return parsed
    _require(not re.fullmatch(multi_keys, footer) and not (total > 1 and re.fullmatch(select, footer))
             and footer != editing and not re.fullmatch(write_in, footer))
    def compact_title(head):
        return _question_text([header[2] or ""] + head)

    if footer.startswith("enter submit"):
        head, draft = _field(content, "❯›>", "Type your answer")
        _require(not any(_NUMBER.fullmatch(s) for s in head))
        return _text("agy", compact_title(head), step, draft)
    menu = _menu(content, "agy", columns=True)
    return _choice("agy", menu, compact_title(menu.head), step, toggles="space toggle" in footer)


def _agy(lines, ansi, width):
    # Some renderers add auto mode, a model or the agents badge to the
    # cancel line. None of these decorations selects a decision.
    if _AGY_STATUS.fullmatch(lines[-1].strip()):
        lines = _trim(lines[:-1])
    if (any(row.endswith(". Write-in...") for row in lines)
            and not any(row.strip() == "Question" or row.strip().startswith("Question ") for row in lines)
            and not any(_RULE.fullmatch(row) for row in lines)):
        # The top of a tall question is gone. Require the numbered
        # Write-in row, cursor and exact question bindings below it.
        _before(lines)
        return _agy_question([], [""] + lines, width, clipped=True)
    start = _start(lines, r"(?:Question \d+/|Run this command\?$|Accept this file edit\?$|"
                          r"Allow creation of this file\?$|Action required \(1 left\)$)")
    title = lines[start].strip()
    if title.startswith("Action required"):
        return _agy_plan(lines[start:], ansi, width)
    if title.startswith("Question "):
        _before(lines[:start])
        return _agy_question(_trim(lines[:start]), lines[start:], width)
    content, footer = _footer(lines[start + 1:], [_AGY_FOOTER, _AGY_FILE_FOOTER,
                                                  _AGY_COMMAND_KEYS, _AGY_FILE_KEYS])
    heading, yes, no = _AGY_APPROVALS[title]
    command = heading == "Command"
    expanded = bool(re.fullmatch(_AGY_COMMAND_KEYS, footer))
    numbered = bool(re.fullmatch(_AGY_FILE_KEYS, footer))
    preview = footer.endswith("f full diff")
    width = 0
    if expanded or preview:
        _require(command == expanded)
        _, width, panel = _agy_panel(lines[:start], heading)
    menu = _menu(content, "agy", approval=True, wrap_width=width if expanded or numbered else 0)
    # Reject the other half of a clipped persistence annotation too.
    _require(not any(row.label.endswith(" (Persist to") for row in menu.rows))
    roles = _approval_roles(menu, yes, no)
    body = menu.head
    if expanded:
        _require(not body and len(panel) >= 2 and panel[0] == "Requesting permission for:")
        # The three-space gutter belongs to the command, including any
        # literal field names in it. Only accept annotations outside it.
        rows = [i for i, s in enumerate(panel) if s.startswith("   ")]
        _require(rows)
        command_rows = panel[rows[0]:rows[-1]+1]
        metadata = panel[1:rows[0]] + panel[rows[-1]+1:]
        _require(all(not s or _METADATA.match(s) or _NOTICE.match(s) for s in metadata))
        _require(all(s.startswith("   ") or not s for s in command_rows))
        detail = "\n".join(s[3:] for s in command_rows)
        _require(detail.strip())
        note, warning = _annotations(metadata, width)
        return _approval("agy", title, menu, detail, roles, note=note, warning=warning)
    if preview:
        _require(not body)
        detail, diff, note = _agy_preview(panel, heading == "Create file", numbered=numbered)
        return _approval("agy", title, menu, detail, roles, diff=diff, note=note)
    if not body:
        # Some builds put the question immediately *below* the command/diff.
        index = _start(lines[:start], r"(?:Command|Edit|New file|File): |\$ ")
        body = _trim(lines[index:start])
        # A compact preview cannot cross a panel boundary and borrow an
        # older command when the current panel's controls are clipped.
        _require(not any(_RULE.fullmatch(s) for s in body))
        start = index
    _before(lines[:start])
    create = heading == "Create file"
    file_label = "New file" if create else "Edit"
    pattern = r"(Command: |\$ )\S" if command else rf"((?:{file_label}|File): )\S"
    match = re.match(pattern, body[0].strip())
    _require(match)
    detail, diff = (_body(body), "") if command else _patch(body)
    if create and not diff:
        detail, diff = _agy_additions(detail, match[1])
    result = _approval("agy", title, menu, detail, roles, diff=diff, detail_label=match[1])
    return result if command or diff else _decline(result)


# Unlike a tool approval, these are entire startup screens. A transcript,
# file viewer or other dialog above or below the controls disqualifies them.
_HOME_TRUST = "This is your home folder, so Yes lasts for this session only."
_CLAUDE_TRUST = ("Files here can run code without asking. "
                 "Learn more: https://code.claude.com/docs/en/permissions")
_CODEX_ROOT = "Note: You’re in a subdirectory of a Git project. Trusting will apply to the repository root:"
_CODEX_TRUST = ("Trust this folder? Codex can read, edit, and run files here, subject to your permission "
                "settings. Folder settings can run code automatically, even without a model request. "
                "Continue only if you trust these files. Your trust decision will be saved.")


def startup_echo(agent, lines):
    """The shell can still be visible between agent.start and the first paint."""
    rows = _trim(lines)
    if not rows:
        return True
    if rows[0].startswith("\uf07c  "):
        rows = rows[1:]
    # One command with switches and nothing else, wrapped anywhere: paths,
    # addresses and quoted values, but no sign that the shell acts on.
    return bool(rows and len(rows) <= 9 and re.fullmatch(
        r"(?:❯|\$|%) " + re.escape(agent) + r"(?: (?:--?\w|resume )[\w .~/:+@%,='\"-]*)?", "".join(rows)))


def codex_splash(screen):
    """Codex paints a decorative empty composer under its startup logo."""
    if "\x1b[2mAsk Codex to do anything\x1b[0m" not in screen.ansi:
        return False
    rows = [row.strip() for row in screen.text.splitlines() if row.strip()]
    return (len(rows) >= 14 and bool(re.fullmatch(r">_ OpenAI Codex \(v[\d.]+\)", rows[0]))
            and (rows[1] in ("~", "loading") or rows[1].startswith(("/", "~/", "…/"))) and rows[-1] == "? for shortcuts"
            and rows[-3] == "› Ask Codex to do anything" and rows[-2] == rows[-4]
            and bool(_RULE.fullmatch(rows[-2]))
            and all(re.fullmatch(r"[\u2800-\u28ff ]+", row) for row in rows[2:-4]))


def _wrapped(rows, expected):
    # The docs URL and long words can break inside a word. Consume every
    # character of the fixed copy, with at most one space at each wrap.
    for row in rows:
        word = row.strip()
        if not word or not expected.startswith(word):
            return False
        expected = expected[len(word):].removeprefix(" ")
    return not expected


def _trust_path(rows, margin, width):
    _require(rows and rows[0].startswith(" " * margin))
    pieces = []
    for i, row in enumerate(rows):
        part = row.removeprefix(" " * margin)
        _require(part and part == part.strip())
        if i:
            # A path has no prose wrap. Do not append arbitrary short rows,
            # infer a missing space, or turn a list of paths into a path.
            _require(width - 4 <= _cells(rows[i-1]) <= width)
        pieces.append(part)
    path = "".join(pieces)
    _require(path == "~" or path.startswith(("/", "~/", "…/", ".../")))
    _require(len(path.encode()) <= 4096 and _public(path) == path)
    _safe_text(path)
    return path


def _codex_trust_focus(heading, selected, other):
    # When Codex knows the terminal background, the whole selected row
    # changes ground instead of going into reverse video. Colours vary by theme.
    panel, _ = _ground(heading, uniform=True)
    ground, text = _ground(selected, uniform=True)
    _require(_ground(other, uniform=True)[0] == panel and not any(reverse for _, reverse, _ in _ink(other)))
    reverse = {on for _, on, _ in _ink(selected)[:len(text.rstrip())]}
    _require(reverse == {True} or (reverse == {False} and panel and ground and ground != panel))


def _trust(agent, lines, screen):
    # Start from a styled heading, not a substring in the last few lines.
    # A plain copy printed by cat can have identical words and indentation.
    _require(screen.ansi)
    ansi = screen.ansi.replace("\r\n", "\n").split("\n")
    start = next(i for i, row in enumerate(lines) if row)
    width = screen.cols
    if agent == "claude":
        rule = _start(lines, r"─{6,}$")
        _require(startup_echo(agent, lines[:rule]) and "\x1b[38;" in ansi[rule])
        start = rule + 1
        width = len(lines[rule])
    _require(start < len(lines) and start < len(ansi) and "\x1b[1m" in ansi[start])
    blocks = []
    for i in range(start, len(lines)):
        if lines[i]:
            if i == start or not lines[i-1]:
                blocks.append([])
            blocks[-1].append(i)

    def rows(block):
        return [lines[i] for i in block]

    def path(block, margin):
        style = "\x1b[2m" if agent == "codex" else "\x1b[1m"
        _require(block and all(style in ansi[i] for i in block))
        return _trust_path(rows(block), margin, width)

    home = repository = False
    inside = ""
    if agent == "claude":
        _require(len(blocks) == 5 and "\x1b[38;" in ansi[start])
        head, folder, notice, controls, footer = blocks
        _require(rows(head) in ([" Trust this folder?"], [" Trust this repository?"]))
        repository = lines[start] == " Trust this repository?"
        scope = path(folder, 1)
        home = not repository and _wrapped(rows(notice), _HOME_TRUST + " " + _CLAUDE_TRUST)
        _require(home or _wrapped(rows(notice), _CLAUDE_TRUST))
        _require(rows(footer) == [" enter to confirm · esc to cancel"])
        marker, gutter = "❯", " "
        labels = ["No, exit", "Yes, I trust this " + ("repository" if repository else "folder")]
        warning = "这里的文件可以直接运行代码。" + ("信任主目录只对本次会话有效。" if home else "")
    elif agent == "codex":
        _require(len(blocks) in (4, 5) and lines[start] == "  Folder access")
        head, *root, notice, controls, footer = blocks
        scope = path(head[1:], 2)
        if root:
            repository = True
            block, = root
            cut = next((i for i, n in enumerate(block) if "\x1b[2m" in ansi[n]), 0)
            _require(cut and _wrapped(rows(block[:cut]), _CODEX_ROOT))
            inside, scope = scope, path(block[cut:], 2)
        _require(_wrapped(rows(notice), _CODEX_TRUST))
        _require(_wrapped(rows(footer), "enter continue · esc back · ⌃c quit"))
        marker, gutter = "›", ""
        labels = ["1. Trust and continue", "2. Back to Agent Command Center"]
        warning = "文件夹设置可以自动运行代码。Codex 会记住这次选择。"
    else:
        _require(len(blocks) == 6 and "\x1b[38;" in ansi[start])
        head, folder, question, notice, controls, footer = blocks
        _require(rows(head) == ["Accessing workspace:"])
        scope = path(folder, 0)
        _require(_wrapped(rows(question), "Do you trust the contents of this project?"))
        _require(_wrapped(rows(notice), "Antigravity CLI requires permission to read, edit, and execute files here."))
        # The model arrives after the question, then the mode. Neither
        # changes the question's identity or the keys it accepts.
        _require(len(footer) in (1, 2) and lines[footer[0]].lower() == "  ↑/↓ navigate · enter confirm")
        if len(footer) == 2:
            _require(re.fullmatch(r"(?:(?:auto|plan) · )?" + _MODEL, lines[footer[1]].strip()))
        marker, gutter = ">", ""
        labels = ["Yes, I trust this folder", "No, exit"]
        warning = "Antigravity 可以读取、修改和执行这里的文件。"

    _require(len(controls) == 2)
    focus = 0 if lines[controls[0]].startswith(gutter + marker) else 1
    _require(rows(controls) == [gutter + (marker if i == focus else " ") + " " + label
                                for i, label in enumerate(labels)])
    if agent == "codex":
        _codex_trust_focus(ansi[start], ansi[controls[focus]], ansi[controls[1-focus]])
    else:
        _require("\x1b[38;" in ansi[controls[focus]])
    trust = FolderTrust(scope, inside, home)
    roles = ["reject", "accept"] if agent == "claude" else ["accept", "reject"]
    choices = {"accept": "信任并继续", "reject": "返回" if agent == "codex" else "退出"}
    menu = _Menu([], [_Row(choices[role]) for role in roles], focus)
    # The base for an Enter after an arrow must distinguish even paths
    # whose only difference is the number of consecutive spaces.
    answer = _approval(agent, "信任这个仓库吗？" if repository else "信任这个文件夹吗？",
                       menu, scope, roles, [_move(menu.state(), i, "enter") for i in (1, 2)],
                       warning=warning, note="当前文件夹为 " + inside if inside else "",
                       context=_digest(astuple(trust)))
    return replace(answer, trust=trust)


def _hooks(lines, screen):
    """Codex asks at every start until the new hooks are trusted, or its plugin is gone.

    Esc goes on without them and saves nothing, the same as the last row. The first row
    opens a table that only the terminal can show, so it is no choice on the card."""
    _require(screen.ansi)
    ansi = screen.ansi.replace("\r\n", "\n").split("\n")
    start = next(i for i, row in enumerate(lines) if row)
    _require("\x1b[1m" in ansi[start])
    blocks = [[]]
    for row in lines[start + 1:]:
        if row:
            blocks[-1].append(row)
        elif blocks[-1]:
            blocks.append([])
    if not blocks[-1]:
        blocks.pop()
    _require(len(blocks) == 3)
    notice, controls, footer = blocks
    count = re.fullmatch(r"  ([1-9]\d*) hooks? (?:is|are) new or changed\.", notice[0])
    _require(count and _wrapped(notice[1:], "Hooks can run outside the sandbox after you trust them."))
    _require(_wrapped(footer, "enter confirm · esc skip"))
    rows = []
    for row in controls:
        if m := re.fullmatch(r"([› ]) ([1-3])\. (\S.*)", row):
            _require(int(m[2]) == len(rows) + 1)
            rows.append([m[1] == "›", m[3]])
        else:
            _require(rows and row.startswith("     "))
            rows[-1][1] += " " + row.strip()
    _require([label for _, label in rows] == ["Review hooks", "Trust all and continue",
                                              "Continue without trusting (hooks won't run)"])
    _require(sum(on for on, _ in rows) == 1)
    focus = next(i for i, (on, _) in enumerate(rows) if on)
    menu = _Menu([], [_Row(label) for label in ("查看钩子", "全部信任并继续", "这次不用，继续")], focus)
    keys = [_move(menu.state(), i, "enter") for i in (1, 2, 3)]
    answer = _approval("codex", "信任新的钩子吗？", menu, "有 " + count[1] + " 个钩子是新的，或者改过。钩子会自动运行命令。",
                       ["neutral", "accept", "reject"], keys, warning="信任以后，钩子可以在沙盒外运行。Codex 会记住这次选择。",
                       note="想先看清楚是哪些钩子，请打开终端。")
    prompt = dict(answer.prompt, options=answer.prompt["options"][1:])
    return replace(answer, prompt=prompt, actions={k: v for k, v in answer.actions.items() if k != "1"})


# A command picker must prove its own input grammar. In particular an
# approval with an unfamiliar title or a familiar-looking Yes/No list
# must never acquire neutral buttons here.
_DECISION = re.compile(
    r"[?？]|\b(?:confirm|proceed|agree|authorize|deny once|allow once|always allow|"
    r"grant|approve this|accept|reject|decline|subscribe|upgrade|credit card|sign[- ]?in|log[- ]?in)\b|"
    r"\b(?:permissions? (?:request|required|needed)|request(?:s|ing)? (?:permission|access))\b|"
    r"^(?:yes|no|allow|deny|permit|approve(?! for me$)|continue|cancel|do not allow)\b|"
    r"允许|批准|拒绝|是否|确认|同意|订阅|登录|信任|授予", re.I)
_PICK_NUMBER = re.compile(r"(?:[›❯] |  ) *([1-9]\d*)[.)] +(\S.*)")
_PICK_MORE = re.compile(r"(?:[↑↓](?: \d+ more)?|\[(\d+)-(\d+) of (\d+) items\])")
_PICK_RETURN = r"(?:enter|return) (?:to )?([a-z]+)"
_PICK_ESCAPE = r"esc (?:to )?(?:go )?([a-z]+)"
_DECISION_KEY = re.compile(
    r"\b(?:approve|submit|authorize|purchase|pay|trust|grant|confirm|allow|accept|reject|deny)\b", re.I)


def _picker_safe(lines, *, conversation=False):
    for raw in lines:
        line = raw.strip()
        _safe_text(line)
        _require(_public(line) == line)
        # A title or matching passage in a verified resume list can
        # itself be a question, or mention a permission or an account.
        if conversation:
            continue
        _require(not (_SENSITIVE.search(line.casefold()) or _TRUST.match(line) or
                      _SECRET_FIELD.match(line) or _DIALOG_HEAD.match(line) or
                      _DECISION.search(line) or re.search(r"[│┃║›❯]", line)))


class _Picker:
    def __init__(self, agent, title, footer):
        self.agent = agent
        self.title = title.strip()
        self.footer = footer
        self.action = footer.strip()
        self.tab = ""
        self.focus = None
        self.rows = []
        self.above = self.below = False
        self.window = ()
        self.keys = []
        self.note = ""
        self.context = []
        self.extra_keys(footer)

    def extra_keys(self, source):
        for key in re.findall(r"(?<!\S)(?:←/→|ctrl\+[a-z]|tab|space|f\d+|[a-z]|/(?= to search))(?= )", source):
            if key not in self.keys:
                self.keys.append(key)

    def marker(self, line):
        mark = _PICK_MORE.fullmatch(line.strip())
        if not mark:
            return False
        if mark[1]:
            self.window = tuple(map(int, mark.groups()))
        else:
            self.above |= mark[0].startswith("↑")
            self.below |= mark[0].startswith("↓")
        return True

    def add(self, line, *, number="", note="", selected=None):
        if selected is None:
            _require(re.match(r"^(?:[›❯>↑↓] |  ) *\S", line))
            selected = line[0] in "›❯>"
            self.above |= line[0] == "↑"
            self.below |= line[0] == "↓"
            line = line[2:].strip()
        if selected:
            _require(self.focus is None)
            self.focus = len(self.rows) + 1
        if not note:
            line, *rest = re.split(r"  +", line, maxsplit=1)
            note = " ".join(rest)
        saved = note == "(current)"
        if saved:
            note = ""
        label = re.sub(r"^(?:[✓✔●] )| (?:[✓✔●]|\(current\))$", "", line).strip()
        _require(0 < len(label) <= 512 and len(note) <= 1024)
        self.rows.append((number, label, note, saved or label != line))

    def numbered(self, lines):
        for raw in lines:
            match = _PICK_NUMBER.fullmatch(raw)
            if match:
                _require(raw[0] in (" ", _MARKER[self.agent]))
                _require(not self.rows or int(match[1]) == int(self.rows[-1][0]) + 1)
                self.add(match[2], number=match[1], selected=raw[0] in "›❯")
            else:
                _require(self.rows and self.rows[-1][2] and re.match(r"^ {8,}\S", raw))
                number, label, note, saved = self.rows[-1]
                self.rows[-1] = number, label, note + " " + raw.strip(), saved
        self.above |= bool(self.rows and self.rows[0][0] != "1")

    def finish(self, *, resume=False):
        _require(self.focus is not None and self.rows and len(self.title) in range(1, 161))
        _require(len(self.note.encode()) <= 1024)
        # Apply the same heading guard as a neutral tool question. In a
        # tabbed picker the other tab names follow a two-space gutter.
        _neutral_heading(self.title.partition("  ")[0])
        _picker_safe([self.title, self.note, *self.context])
        for _, label, note, _ in self.rows:
            _require(len(note) <= 1024)
            _picker_safe([label, note], conversation=resume)
        counts = Counter((r[1], r[2]) for r in self.rows)
        _require(resume or len(counts) == len(self.rows))
        start = max(0, self.focus - 40)
        if self.window:
            first, last, total = self.window
            _require(1 <= first <= last <= total)
            _require((not self.above or first > 1) and (not self.below or last < total))
            self.above, self.below = first > 1, last < total
        self.above |= start > 0
        self.below |= start + 40 < len(self.rows)
        more = self.above or self.below
        rows = tuple(self.rows[start:start+40])
        state = State(str(self.focus-start), mode="menu")
        prompt = dict(kind="menu", title=self.title, keys=self.keys, more=more,
                      options=[], freeText=False, assurance="checked")
        if self.note:
            prompt["note"] = self.note
        actions = {"esc": [Step(keys=["esc"])]}
        if self.window:
            prompt["range"] = f"{first}-{last} / {total}"
        if self.window and (resume or "←/→ page" in self.action):
            # Both Antigravity tabs accept the horizontal page keys.
            back, ahead = ("pageup", "pagedown") if self.agent == "claude" else ("left", "right")
            for direction, exists, key in (("prev", first > 1, back), ("next", last < total, ahead)):
                if exists:
                    prompt.setdefault("flip", []).append(direction)
                    actions[direction] = [Step(keys=[key])]
        for i, (_, label, note, saved) in enumerate(rows, 1):
            # Keep their slots for the arrow checks, but never offer keys
            # for two conversations the person cannot tell apart.
            if counts[label, note] > 1:
                prompt["more"] = True
                continue
            item = dict(id=str(i), label=label, current=saved, role="neutral")
            if note:
                item["note"] = note
            prompt["options"].append(item)
            actions[str(i)] = _move(state, i, "enter")
        # Keep the same appearance while a scroll changes the viewport,
        # or the assistant updates a hint about the highlighted row.
        base = _digest((self.agent, "menu", self.title, self.tab, self.context,
                        None if more else rows))
        prompt["fp"] = _digest((base, rows, prompt, self.focus, self.footer))
        return Parsed(prompt, actions, base, state, menu_rows=rows, menu_action=self.action, window=self.window)


def _picker_footer(pattern, footer):
    # A child picker can change the action names (and the shortcuts)
    # on each cursor move. Never accept a confirmation as navigation.
    match = re.fullmatch(pattern, footer, re.I | re.ASCII)
    _require(match)
    _picker_safe([match[1]])
    _require(not _DECISION_KEY.search(footer))


def _codex_picker(lines):
    _picker_footer(_PICK_RETURN + r"(?: · [a-z] [a-z]+)* · " + _PICK_ESCAPE, lines[-1].strip())
    block = _trim(lines[:-1])
    i = len(block) - 1
    while i > 0 and block[i-1]:
        i -= 1
    head, rows = _trim(block[:i]), block[i:]
    start = len(head)
    while start and head[start-1].startswith("  "):
        start -= 1
    heading = head[start:]
    _require(1 <= len(heading) <= 3 and rows)
    menu = _Picker("codex", heading[0], lines[-1])
    menu.note = _words(heading[1:])
    menu.context = heading[1:]
    preview = rows[0].startswith("  Type to filter ")
    if preview:
        # Only the gutter of a *numbered code preview* proves that the
        # right half is inert. A second list or an active filter is unsafe.
        gutter = re.match(r"  Type to filter [\w -]+\.{3} {4,}(?=\d+ )", rows[0])
        _require(gutter)
        cut = gutter.end()
        left = []
        for row in rows:
            _require(len(row) < cut or (row[cut-4:cut] == "    " and
                     re.match(r"\d+ [ +\-]", row[cut:]) and not re.search(r"[›❯]", row[cut:])))
            left.append(row[:cut].rstrip())
        rows = left[1:]
    rows = _trim(rows)
    for i in (-1, 0):
        if rows and menu.marker(rows[i]):
            rows.pop(i)
    if any(_PICK_NUMBER.fullmatch(r) for r in rows):
        _require(not preview)
        menu.numbered(rows)
    else:
        _require(len(rows) >= 2 and all("  " not in row[2:] for row in rows))
        for row in rows:
            _require(re.match(r"^(?:› |  )\S", row))
            menu.add(row)
    return menu.finish()


_MAX_NOTICE = ("May use excessive tokens resulting in long response times or overthinking. "
               "Use sparingly for the hardest tasks.")


def _claude_layout(screen, lines):
    """Give the two panel renderings the same boundary and controls.

    A solid rule alone is also common in answers and code. Only promote it
    with the inset bold title and painted navigation footer at the live end.
    Never strip an ordinary editor to look for a menu in the transcript.
    """
    if not lines or screen.scrolled:
        return lines
    backdrop = engine.claude_backdrop(lines, screen.ansi)
    end = backdrop if backdrop is not None else len(lines)
    while end and not lines[end-1]:
        end -= 1
    if not end or not re.search(r"(?:back|close|cancel|exit)$", lines[end-1]):
        return lines
    top = next((i for i in range(end-1, -1, -1) if re.fullmatch("─{10,}|▔{10,}", lines[i])), None)
    if (top is None or top+3 >= end or not lines[top+1].startswith("  ")
            or lines[top+1].strip().startswith(("Ask ", "Planning: "))):
        return lines
    start = end-1
    while start > top+1 and lines[start-1] and end-start < 3:
        start -= 1
    footer = _words(lines[start:end])
    if (lines[start-1] or not re.search(r"(?:^| · )esc to (?:go back|close|cancel|exit)$", footer)
            or not all(not s or s.startswith("  ") for s in lines[top+1:end])):
        return lines
    if lines[top].startswith("▔") and backdrop is None:
        return lines[:start] + ["  " + footer] if start < end-1 else lines
    # Herdr's cols can be stale after a phone resize. The panel must
    # actually fit inside its rule, independent of that metadata.
    if not screen.ansi or any(_cells(s) > len(lines[top]) for s in lines[top+1:end]):
        return lines
    raw = screen.ansi.replace("\r\n", "\n").split("\n")
    try:
        if not re.match(r"^  (?:\x1b\[0m)?\x1b\[1m", raw[top+1]):
            return lines
        warning = lines[top+1] == "  Switch model?"
        rail = _ink(raw[top])[0][2]
        if (warning and (not rail or _ink(raw[top+1])[2][2] != rail)) or (not warning and rail):
            return lines
        color = _ink(raw[start])[2][2]
        if not color or any(_ink(raw[i])[2][2] != color for i in range(start, end)):
            return lines
        if backdrop is not None:
            # The chevron loses its tint at turn end, but never acquires
            # an inverse cursor. The status is just the mode and a notice.
            field = _ink(raw[backdrop+1])
            edge = _ink(raw[backdrop])[0][2]
            status = _claude_status_row(lines[backdrop+3:], len(lines[top]))
            if (lines[top] != lines[backdrop] or lines[backdrop+1] != "❯" or not edge or edge == color
                    or _ink(raw[backdrop+2])[0][2] != edge or not _CLAUDE_MODE.fullmatch(status)
                    or _ink(raw[backdrop+3])[2][2] != color or field[0][2] not in ("", color)
                    or any(reverse for _, reverse, _ in field)):
                return lines
    except (IndexError, _Unsafe):
        return lines
    return lines[:top] + ["▔" * len(lines[top])] + lines[top+1:start] + ["  " + footer]


def claude_modal(screen):
    """Only the painted panel over a passive editor can own a mid-turn page, or one that stands in place of the
    editor: below its heavy rule, with keys for moving about in it or with the tabs of Settings and Help."""
    try:
        lines = _lines(screen, dialog=True)
        if engine.claude_backdrop(lines, screen.ansi) is not None:
            return _claude_layout(screen, lines) is not lines
        lines = _joined_tabs(lines)
        top = max((i for i, row in enumerate(lines[:-1]) if re.fullmatch("▔{10,}", row)), default=None)
        return (top is not None and draft("claude", screen) is None
                and (bool(_TABS.fullmatch(lines[top+1].strip())) or page("claude", screen)))
    except _Unsafe:
        return False


def _claude_panel(lines):
    top = next((i for i in range(len(lines)-1, -1, -1) if re.fullmatch(r"▔{10,}", lines[i])), None)
    _require(top is not None)
    _before(lines[:top])
    panel = _trim(lines[top+1:-1])
    # Only this exact warning can mention tokens. Keep it out of the
    # row grammar, even when the narrower panel wraps it.
    if panel and panel[0] == "  Select model":
        for i in range(max(0, len(panel)-4), len(panel)-1):
            if panel[i].startswith("  ◈ Max effort ") and _words(panel[i+1:]) == _MAX_NOTICE:
                return panel[:i+1]
    return panel


# The keys of the list of old conversations. A narrow one leaves out the most obvious.
_RESUME = re.compile(r"(?:(?:↑/↓ to navigate · )?space to preview · enter to resume|space to preview)"
                     r" · ctrl\+a to show all projects · ctrl\+b to only show current branch"
                     r" · ctrl\+r to rename · esc to close")


def _picker_tab(ansi, title, mark):
    rows = [row for row in ansi.splitlines() if _STYLE.sub("", row).strip() == title.strip()]
    _require(len(rows) == 1)
    spans = re.findall(r"\x1b\[" + mark + r"m(?:\x1b\[38;[0-9;]+m)* *([^\x1b]+?) *\x1b\[0m", rows[0])
    _require(len(spans) == 1 and spans[0] in re.split("  +", title.strip()))
    return spans[0]


def _claude_picker(lines, ansi):
    if len(lines) > 1 and _RESUME.fullmatch(_words(lines[-2:])):
        lines = lines[:-2] + [_words(lines[-2:])]
    footer = lines[-1].strip()
    _require(re.search(r" · esc to (?:go )?[a-z]+$", footer, re.I))
    panel = _claude_panel(lines)
    _require(all(not row or row.startswith("  ") for row in panel))
    groups = [part.split("\n") for part in re.split(r"\n{2,}", "\n".join(
        s[2:] for s in panel).strip("\n")) if part]
    _require(len(groups) >= 2)
    head = groups.pop(0)
    title = re.sub(r" \(\d+ of \d+\)$", "", head[0])
    menu = _Picker("claude", title, footer)
    menu.action = footer.removeprefix("↑/↓ to navigate · ")
    menu.note = _words(head[1:])
    menu.context = head[1:]
    if title == "Resume session":
        _require(_RESUME.fullmatch(footer))
        rows = [row for group in groups for row in group]
        _require(rows and rows[0].startswith("⌕ "))
        menu.context.append(rows.pop(0))
        if rows and menu.marker(rows[-1]):
            rows.pop()
        if rows and menu.marker(rows[0]):
            rows.pop(0)
        elif len(rows) > 1 and menu.marker(rows[1]):
            rows.pop(1)
        if len(rows) % 2:
            _require(rows[0].startswith("  ") and " · " not in rows[0])
            menu.context.append(rows.pop(0))
        for label, note in zip(rows[::2], rows[1::2]):
            _require(note.startswith("  ") and " · " in note)
            menu.add(label, note=note.strip())
        count = re.search(r" \((\d+) of (\d+)\)$", head[0])
        if count and menu.focus:
            first = int(count[1]) - menu.focus + 1
            menu.window = first, first + len(menu.rows) - 1, int(count[2])
    elif "←/→ to switch · / to search" in footer:
        # In this layout the first Down moves from the tabs into row 1.
        # No Return from the tabs, even though a dim caret is drawn.
        _require(len(groups) == 3 and groups[1] == ["⌕ type to search"] and
                 groups[2][0].endswith("…") and all(re.fullmatch(
                     r"(?:❯ |  )[\w.:*-]+(?:\([^\n]*\))?", row) for row in groups[2][1:]))
        menu.context += groups[0]
        menu.tab = _picker_tab(ansi, title, r"(?:7|48;[0-9;]+)")
        menu.note = _words(groups[0])
        for row in groups[2]:
            menu.add(row)
        if footer == "↓ to navigate · ←/→ to switch · / to search · esc to close":
            _require(menu.focus == 1)
            menu.focus = 0
            menu.action = "←/→ to switch · / to search · enter to select · esc to close"
        else:
            _require(footer == "↑/↓ to navigate · ←/→ to switch · / to search · enter to select · esc to close")
    else:
        # Claude drops the navigation hint in a narrow model picker.
        if not (title == "Select model" and
                footer == "s to use this session only · enter to save · esc to cancel"):
            _picker_footer(r"↑/↓ to navigate · (?:s to use this session only · )?" + _PICK_RETURN +
                           r" · (?:ctrl\+e to edit · )?" + _PICK_ESCAPE, footer)
        if groups[-1][0].startswith("Learn more: "):
            groups.pop()
        _require(groups)
        if _PICK_NUMBER.fullmatch(groups[0][0]):
            _require(len(groups) == 1 or (len(groups) == 2 and len(groups[1]) == 1
                     and engine.CLAUDE_SLIDER.fullmatch(groups[1][0])))
            if len(groups) == 2:
                menu.extra_keys(groups[1][0])
                menu.note = _words([menu.note, groups[1][0]])
                menu.action += "\n" + groups[1][0]
            menu.numbered(groups[0])
        elif len(groups) == 2 and _DASH.fullmatch(groups[1][0]):
            _require(len(groups[1]) >= 3 and _DASH.fullmatch(groups[1][-2])
                     and not any("❯" in row for row in groups[1]))
            menu.extra_keys(groups[1][-1].replace("(", " "))
            menu.action = menu.action.replace(" · ctrl+e to edit", "")
            for row in groups[0]:
                _require(re.fullmatch(r"(?:❯ |  )(?:✔ |  )\S.*", row))
                menu.add(row)
        elif len(groups) == 1 and all(re.fullmatch(r"(?:❯ |  )\S+(?: \S+)*", row)
                                      and not re.match(r"^..[✔✓✗✘○●] ", row) for row in groups[0]):
            # A follow-up list of actions has no server groups, ticks
            # or settings column. Require the same gutter throughout.
            _require(len(groups[0]) >= 2)
            for row in groups[0]:
                menu.add(row)
        elif "enter to view" in footer:
            for group in groups:
                _require(len(group) >= 2 and group[0].startswith("  "))
                menu.context.append(group[0])
                for row in group[1:]:
                    _require(re.match(r"^(?:❯ |  )[✔✓✗✘○●] \S", row))
                    menu.add(row)
        else:
            # The small on/off disclosure above a separate list has a
            # permanent chevron of its own. Only the lower rows take Enter.
            _require(len(groups) == 2 and len(groups[0]) == 1 and
                     re.fullmatch(r"❯ [^❯]+  (?:off|on)", groups[0][0]))
            menu.context.append(groups[0][0][2:])
            for row in groups[1]:
                _require(re.fullmatch(r"(?:❯ |  )\S.*  +\S.*", row))
                menu.add(row)
    return menu.finish(resume=title == "Resume session")


def _agy_resume(body, footer, ansi):
    _require(len(body) >= 6 and body[1:3] == ["", "  Conversations"] and
             "enter select  " in footer and "tab switch tab  esc go back / clear search" in footer)
    menu = _Picker("agy", body[2], footer)
    menu.context = body[:4]
    if "\x1b[4m" in ansi:
        menu.tab = _picker_tab(ansi, body[0], "4")
    menu.note = menu.tab or body[0].strip()
    search = not body[3].startswith("  Type to search conversations...")
    if search:
        _require(re.fullmatch(r"  \w+: \S.*", body[3]) and not body[4])
        menu.note += " · " + body[3].strip()
    rows = _trim(body[4:])
    if rows and menu.marker(rows[-1]):
        rows = _trim(rows[:-1])
    # A full title can touch the folder. They are painted in separate runs.
    titles = {}
    for raw in ansi.splitlines():
        if " step" in raw:
            runs = [s for s in _STYLE.split(raw) if s]
            if len(runs) > 1:
                titles["".join(runs).rstrip()] = runs[0][2:].rstrip()
    for row in rows:
        if row.startswith("    └ "):
            _require(search and menu.rows)
            number, label, note, current = menu.rows[-1]
            menu.rows[-1] = number, label, note + " " + row.strip(), current
            continue
        _require(re.match(r"(?:> |  )\S", row))
        title = titles.get(row) or re.split(r"  +", row[2:], maxsplit=1)[0]
        note = row[2+len(title):].strip()
        _require(re.fullmatch(r"(?:.+  +)?\d+ steps?  +\S.*", note))
        label = title.removeprefix("[CURRENT] ")
        _require(0 < len(label) <= 512)
        if row.startswith("> "):
            _require(menu.focus is None)
            menu.focus = len(menu.rows) + 1
        menu.rows.append(("", label, note, title != label))
    if menu.window:
        start, end, _ = menu.window
        _require(len(menu.rows) <= end - start + 1 <= len(rows))
    return menu.finish(resume=True)


def _agy_page(lines, *, framed=False):
    # 1.6.7 lowercases the key hints. Fold only those, including the
    # wrapped Esc binding on /resume, never titles, options or the model.
    _require(len(lines) >= 3 and _AGY_COMPOSER.fullmatch(lines[-1].strip()))
    panel = _trim(lines[:-1])
    _require(panel)
    if len(panel) > 1 and panel[-2].lower().startswith("keyboard: ") and panel[-1].lower().startswith("  esc "):
        panel = panel[:-2] + [panel[-2] + panel[-1]]
    start = next((i+1 for i in range(len(panel)-1, 1, -1) if _RULE.fullmatch(panel[i]) and
                  panel[i-1] == ">" and panel[i-2] == panel[i]), 0)
    if not start:
        _require(not framed and (panel[0].strip() == "Antigravity CLI Changelog" or
                                 panel[0].strip().startswith("Diff (git)  ")))
    body = _trim(panel[start:-1])
    _require(body)
    return body, panel[-1].lower()


def missed_agy_picker(screen):
    """Only diagnostic evidence. Most pages never offer selectable rows."""
    try:
        body, footer = _agy_page(_lines(screen, dialog=True), framed=True)
    except _Unsafe:
        return False
    return ("↑/↓ navigate" in footer and "esc " in footer and
            (body[0].strip() in ("Switch Model", "Permission Config Editor", "MCP Servers", "Color Scheme")
             or body[2:3] == ["  Conversations"]))


def _agy_picker(lines, ansi):
    body, footer = _agy_page(lines, framed=True)
    _picker_footer(r"keyboard: ↑/↓ navigate  (?:←/→ (?:effort|page)  )?"
                   r"(?:ctrl\+f grouped view  )?" + _PICK_RETURN +
                   r"  (?:(?:f2 rename  f4 delete  )?tab switch tab  )?" +
                   _PICK_ESCAPE + r"(?: / clear search)?", footer)
    if body[0].lower().endswith("(tab to cycle)") and body[2:3] == ["  Conversations"]:
        return _agy_resume(body, footer, ansi)
    # A boxed, static preview is the one safe second column. It has
    # an unbroken left and right border and no selectable controls.
    preview = next((i for i, row in enumerate(body) if "╭─" in row), None)
    if preview is not None:
        cut = body[preview].index("╭─")
        _require(_BOX.fullmatch(body[preview][cut:]) and _BOTTOM.fullmatch(body[-1][cut:]))
        for row in body[preview+1:-1]:
            _require(row[cut:].startswith("│") and row.endswith("│")
                     and not re.search(r"[›❯]|│ +> (?!you: )", row[cut:]))
        body = _trim(body[:preview] + [row[:cut].rstrip()[2:] for row in body[preview:]])
    _require(not any("│" in row or "┃" in row or "›" in row for row in body))
    cursors = [i for i, row in enumerate(body) if row.startswith("> ")]
    _require(len(cursors) == 1)
    start = end = cursors[0]
    def neighbor(row):
        return re.match(r"^  \S", row) and not _PICK_MORE.fullmatch(row.strip())
    while start and neighbor(body[start-1]) and not body[start-1].startswith("  Type to search "):
        start -= 1
    while end+1 < len(body) and neighbor(body[end+1]):
        end += 1
    head, tail = _trim(body[:start]), _trim(body[end+1:])
    _require(head)
    tabbed = head[0].lower().endswith("(tab to cycle)")
    if tabbed:
        _require("tab switch tab" in footer and len(head) == 4 and
                 head[-1].startswith("  Type to search ") and "..." in head[-1])
        title = head[2]
    else:
        title = head[0]
        _require(len(head) == 1 or
                 (len(head) == 3 and not head[1] and re.fullmatch(r"Select .+:", head[2])) or
                 (len(head) == 4 and head[2].strip() == "Search:" and _RULE.fullmatch(head[3].strip())) or
                 (len(head) == 3 and "enter actions" in footer and head[2].endswith(")")))
    menu = _Picker("agy", title, footer)
    menu.context = head
    if tabbed and "\x1b[4m" in ansi:
        menu.tab = _picker_tab(ansi, head[0], "4")
    if tail and menu.marker(tail[-1]):
        tail.pop()
    if tail:
        _require((len(tail) == 3 and "←/→ effort" in footer and "◂" in tail[0] and "▸" in tail[0])
                 or (len(tail) == 1 and tail[0].startswith("  ") and "enter save" in footer))
        menu.note = tail[-1].strip()
        if len(tail) == 3:
            # Horizontal effort changes must be visible to the final key guard.
            menu.footer += "\n" + "\n".join(tail[:2])
            menu.action = menu.footer
    for row in body[start:end+1]:
        menu.add(row)
    return menu.finish()


def _picker(agent, lines, ansi=""):
    try:
        if agent == "codex":
            return _codex_picker(lines)
        return (_agy_picker if agent == "agy" else _claude_picker)(lines, ansi)
    except _Unsafe:
        return None


MODEL_TITLES = {"claude": "Select model", "agy": "Switch Model", "codex": "Select Model and Effort"}


def _model_depth(agent, title):
    if title == MODEL_TITLES[agent]:
        return 1
    if agent == "codex":
        if title.startswith("Select Reasoning Level for "):
            return 2
        if title == "Advanced Reasoning":
            return 3


def model_panel(agent, screen):
    """Esc only, for a /model opened by the bridge. An unfamiliar row
    layout must never become an answerable menu or a general page."""
    try:
        lines = _lines(screen, dialog=True)
        if agent == "claude":
            lines = _claude_layout(screen, lines)
        footer = lines[-1].strip()
        if agent == "claude":
            body = _claude_panel(lines)
            _require(not any(_RULE.fullmatch(row) for row in body))
            _require(footer == "esc to cancel" or footer.endswith(" · esc to cancel"))
        elif agent == "agy":
            body, footer = _agy_page(lines, framed=True)
            _require(footer.startswith("keyboard: ") and footer.endswith("  esc go back"))
        elif agent == "codex":
            _require(footer == "esc back" or footer.endswith(" · esc back"))
            top = max(i for i, row in enumerate(lines) if row.startswith("  ")
                      and _model_depth(agent, row.strip()))
            body = lines[top:-1]
            _require(not any(_RAIL.fullmatch(s.strip()) or " · esc " in s for s in body))
        else:
            return None
        _require(body and not _DECISION_KEY.search(footer))
        _picker_safe([footer])
        title = body[0].strip()
        depth = _model_depth(agent, title)
        _require(depth)
        _picker_safe(re.sub(r"^(?:[›❯>] +)?(?:\d+[.)] +)?", "", row.strip()) for row in body)
        return title, footer, depth
    except (_Unsafe, ValueError):
        return None


def claude_model_identity(parsed, screen):
    """The offered models, independent of cursor, slider and status notes.
    For an unfamiliar picker require its entire panel body to stay put."""
    panel = model_panel("claude", screen)
    if not panel:
        return None
    if parsed:
        if parsed.prompt["kind"] == "menu" and parsed.prompt["title"] == panel[0]:
            return panel[0], parsed.menu_rows
        return None
    lines = _claude_layout(screen, _lines(screen, dialog=True))
    return panel[0], tuple(_claude_panel(lines))


def claude_incomplete(screen):
    """Only a fragment without a usable input surface can bridge two looks."""
    rows = screen.text.rstrip().splitlines()
    if not rows or screen.scrolled:
        return True
    if len(rows) == 1:
        return not looks_open("claude", screen)
    # A picker repaint may be cut before its controls. Never skip an
    # intact editor, a different panel or an overlay attached below it.
    edge = next((i for i in range(len(rows)-1, -1, -1)
                 if re.fullmatch("─{10,}|▔{10,}", rows[i].rstrip())), None)
    if edge is None:
        return False
    tail = rows[edge+1:]
    return (not tail or (tail[0].strip() in ("Select model", "Switch model?")
                         and all(not s.strip() or s.startswith("  ") for s in tail)
                         and not _HOLDS_INPUT.search(_words(tail[-3:]))))


_TRANSCRIPT = re.compile(r"Browsing transcript · ↑↓/jk scroll · ←→/hl prompts · "
                         r"(?:⌃t details · )?(?:↵ rewind · )?esc back(?:  +.*)?", re.I)
# app_backtrack/prompt_navigation.rs: the hints give way on a narrow window.
_BROWSING = re.compile(r"Browsing(?: transcript)?(?: · (?:↑↓/jk(?: ←→/hl)?(?: scroll)?|←→/hl prompts|\S+ details|"
                       r"↵ rewind|esc(?: back)?))*(?:  +.*)?")
_CODEX_TABS = re.compile(r"←/→ tabs · (?:.+ · )?esc close|←→(?:  \S+(?: \w+)?)*  esc")
_SETTINGS = re.compile(r"Settings +Status +Config +Usage +Stats")
# Two pages with tabs. In a small window they are longer than it, and their keys are not to be seen.
_TABS = re.compile(_SETTINGS.pattern + r"|Help +General +Commands +Custom commands")
# Its own sentences that sound like a question, in a window of any width.
_SETTINGS_SAYS = re.compile("|".join(r"\s+".join(map(re.escape, words.split())) for words in (
    "What's contributing to your usage?", "No attribution data yet", "No usage limits to show for this sign-in.",
    "Other limits and usage credits aren't shown for this sign-in.")))
_HELP_SAYS = re.compile("|".join(r"\s+".join(map(re.escape, words.split())) for words in (
    "New here? Run /powerup to learn the features most people miss.",
    "Something else? Use /feedback to report bugs or request features.")))
# Codex 0.180 resume_picker.rs, picker footer. Even the compact version
# changes sessions with Return. Esc there can exit or start a new session.
_SESSION_PICKER = re.compile(r"\benter (?:resume|fork|restore)\b.*\besc (?:new|exit|clear|start new)\b", re.I)
_METER = re.compile(r"[⠁-⣿✢✳✶✻✽✦✧✷✸✹✺✼✾✿❋◐◓◑◒]|[▀-▟]+|"
                    r"\d{1,2}(?::\d\d){1,2}(?: ?[ap]m)?|\d{1,3}(?:\.\d+)?%|\b\d+[dhms](?: \d+[dhms])*\b", re.I)


def _joined_tabs(lines):
    """In a narrow window the tabs of Claude's pages take two rows. They are one title."""
    for i in range(len(lines)-2, 0, -1):
        if re.fullmatch("▔{10,}", lines[i-1]):
            title = lines[i].strip() + "  " + lines[i+1].strip()
            return lines[:i] + ["  " + title] + lines[i+2:] if _TABS.fullmatch(title) else lines
    return lines


_AGY_READING = re.compile(r"↑/↓ scroll(?: · [^·]+)* · esc close")


def _page_start(agent, lines):
    """Where the words of such a page begin, below its tabs. None without one."""
    if agent == "claude":
        lines = _joined_tabs(lines)
        top = max((i for i, row in enumerate(lines[:-1]) if re.fullmatch("▔{10,}", row)), default=None)
        return top + 2 if top is not None and _TABS.fullmatch(lines[top+1].strip()) else None
    if agent == "codex" and lines and _CODEX_TABS.fullmatch(lines[-1].strip()):
        return max((i for i, row in enumerate(lines) if row.strip().startswith(">_ ")), default=None)
    if agent == "codex":
        return max((i for i, row in enumerate(lines) if row.strip() in ("Usage", "Configuration")), default=None)
    return None


def own_page(agent, screen):
    """A page of the assistant that only tells or sets something: Settings and Help of Claude, the pages with tabs,
    Usage and Configuration of Codex, and what can only be scrolled in Antigravity. Whoever has opened it, nothing in it
    waits for an answer. What stands in it is still checked by navigation()."""
    mark = {"claude": "▔▔▔", "codex": "esc", "agy": "↑/↓"}.get(agent)
    if not mark or not screen or mark not in screen.text:
        return False
    try:
        rows = _lines(screen, dialog=True)
        if agent == "claude":
            return _page_start(agent, _claude_layout(screen, rows)) is not None and claude_modal(screen)
        if agent == "agy":
            body, footer = _agy_page(rows)
            return bool(_AGY_READING.fullmatch(footer.strip()) or body[0].strip().startswith("Antigravity CLI  ")
                        and footer.strip() == "keyboard: ↑/↓ navigate  ←/→ switch view  esc close")
        if screen.panel or _page_start(agent, rows) is None:
            return False
        return bool(_CODEX_TABS.fullmatch(rows[-1].strip())) or _command_controls(agent, screen, rows)[0][0].strip() in (
            "Usage", "Configuration")
    except (_Unsafe, ValueError, IndexError):
        return False


_LIMIT = re.compile(r"Current (session|week)(?: \(([^)]+)\))?(?: · Resets ([^()%]+?)(?: \([\w/+ -]+\))?)? (?:[▀-▟]+ )*(\d+)% used")
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _when(text):
    """“Jan 5 at 5pm” as it is said here. Anything else stays as it is."""
    found = re.fullmatch(r"(?:([A-Z][a-z]{2}) (\d{1,2})(?:,? (?:at )?|$))?(?:(\d{1,2})(?::(\d\d))? ?([ap])m)?", text)
    if not found or not text or found[1] and found[1] not in _MONTHS:
        return text
    day = f"{_MONTHS.index(found[1]) + 1}月{int(found[2])}日" if found[1] else ""
    hour = f"{int(found[3]) % 12 + 12 * (found[5] == 'p')}:{found[4] or '00'}" if found[3] else ""
    return " ".join(filter(None, (day, hour)))


def page_lines(agent, rows):
    """What of such a page is worth a small card: its beginning, not its end. The limits of a plan come first."""
    rows = [row.rstrip() for row in rows]
    while rows and not rows[-1]:
        rows.pop()
    start = _page_start(agent, rows)
    if agent == "claude":
        rows = _joined_tabs(rows)
    rows = [" ".join(row.split()) if "% used" in row else row.strip() for row in rows[start or 0:] if row.strip()]
    if rows and (_CODEX_TABS.fullmatch(rows[-1]) or re.search(r"(?:^| · )esc (?:to )?(?:go back|back|close|cancel)$", rows[-1], re.I)):
        rows.pop()
    if agent == "agy":
        top = max((i + 1 for i, row in enumerate(rows) if row == ">"), default=0)
        kept, skips = [], False
        for row in rows[top:]:
            # The names of the models take the place of the second limit.
            skips = row.startswith(("Models within this group:", "Account:", "└ ")) or skips and not re.match(r"[A-Z]{3}|Weekly|Five|\[", row)
            if not skips and not _RULE.fullmatch(row) and "esc close" not in row:
                kept.append(row)
        return kept
    if agent != "claude":
        return rows
    limits, end = [], 0
    for i, row in enumerate(rows):
        if not row.startswith("Current "):
            continue
        for stop in range(i + 1, min(i + 6, len(rows)) + 1):
            if found := _LIMIT.fullmatch(_words(rows[i:stop])):
                # A wide window has the time on a line of its own, below the meter.
                later = re.fullmatch(r"Resets ([^()%]+?)(?: \([\w/+ -]+\))?", rows[stop]) if stop < len(rows) else None
                when = found[3] or later and later[1]
                name = "5 小时" if found[1] == "session" else "一周" + (
                    "" if found[2] in (None, "all models") else " " + found[2])
                limits.append(f"{name} 已用 {found[4]}%" + (f"，{_when(when)} 重置" if when else ""))
                end = stop + bool(later)
                break
    return limits + rows[end:]


def page(agent, screen):
    """An overlay with navigation controls, including those without safe rows."""
    lines = screen.text.rstrip().splitlines()
    if agent == "claude":
        lines = _joined_tabs(_claude_layout(screen, [s.rstrip() for s in lines]))
    rows = [s.strip() for s in lines if s.strip()]
    if not rows:
        return False
    if agent == "claude":
        if rows[-1] == "↓" and any(_SETTINGS.fullmatch(row) for row in rows):
            return True
        if len(rows) > 1 and rows[-1] == "cancel" and rows[-2].endswith(" · esc to"):
            rows[-1] = _words(rows[-2:])
        if not re.search(r"(?:^| · )esc (?:to )?(?:go back|back|close|cancel|exit)$", rows[-1], re.I):
            return False
        if (any(re.fullmatch(r"▔{10,}", s) for s in rows) and
                re.match(r"(?:↑/↓|↓|←/→|space to (?:preview|change|toggle)|ctrl\+b|enter to (?:add|view)|"
                         r"s to use this session only|esc to) ", rows[-1])):
            return True
        # Rewind can be opened with Esc twice, without a command. The
        # rule editor takes text, so doesn't have a navigation footer.
        return any(re.fullmatch(r"▔{10,}|─{10,}", s) and
                   re.fullmatch(r"Rewind(?: conversation)?|Add a new rule(?:…|\.\.\.)?", rows[i+1], re.I)
                   for i, s in enumerate(rows[:-1]))
    if agent == "agy":
        try:
            _, footer = _agy_page([s.rstrip() for s in lines])
        except _Unsafe:
            return False
        footer = footer.strip()
        return bool(re.search(r"^(?:keyboard: (?:↑/↓ navigate|←/→ effort)|↑/↓ scroll|"
                              r"↑/↓ navigate|←/→ switch view).+esc ", footer)
                    or footer == "↑/↓ navigate · enter select"
                    or footer.startswith("keyboard: ↑/↓ navigate  ←/→ page  enter view output "))
    # A neutral-looking but unrecognized "enter select" can be a request.
    # Only a navigation footer proves this is a page without safe buttons.
    return agent == "codex" and (_TRANSCRIPT.fullmatch(rows[-1]) is not None or
        bool(_SESSION_PICKER.search(" ".join(rows[-3:]))) or
        "tab focus sort/filter" in " ".join(rows[-2:]) or bool(
        _CODEX_TABS.fullmatch(rows[-1])))


def browsing(agent, screen):
    """Somebody at the Mac walks through the older conversation. Nothing asks."""
    rows = screen.text.rstrip().splitlines()
    return agent == "codex" and bool(rows) and _BROWSING.fullmatch(rows[-1].strip()) is not None


def _command_controls(agent, screen, rows):
    """Additional captured layouts that only a submitted command can own."""
    footer = rows[-1].strip()
    if agent == "claude":
        start = max(i for i, row in enumerate(rows) if re.fullmatch("▔{10,}", row))
        body = _trim(rows[start+1:-1])
        _require(body)
        title = body[0].strip()
        _require(_TABS.fullmatch(title)
                 or title == "Changelog" and "  ⌕ type to search" in body and re.fullmatch(r"↓ \d+ more", footer)
                 or title.startswith("Artifacts  All ") and footer.startswith("c to copy url · d to delete · ")
                 and footer.endswith(" · esc to close"))
        return body, footer
    _require(agent == "codex")
    if screen.panel:
        panel = _STYLE.sub("", screen.panel).strip()
        _require(screen.codex_side and re.fullmatch(r"Diff +× +\+  › *\n +[⠁-⣿] Opening…", panel))
        main = replace(screen, codex_side=False, panel="")
        _require(draft(agent, main) == "" and not looks_open(agent, main))
        return ["Diff"], "×"
    if rows[0].strip().startswith("Command Center  by Project "):
        _require(all("│" in row for row in rows) and footer.startswith("? help · esc back · ↑/↓ move "))
        return [row.partition("│")[0] for row in rows[:-1]], footer.partition("│")[0]
    if rows[0].strip() == "Mentions":
        _require(len(rows) > 6 and rows[-6].strip() == "enter/tab insert · esc close · ↑/↓ select · ←/→ filter"
                 and _RULE.fullmatch(rows[-5]) and rows[-4] == "› @" and rows[-3] == rows[-5])
        return rows[:-6] + rows[-2:], rows[-6]
    if re.fullmatch(r"Warnings · \d+ of \d+ · Startup", rows[0].strip()):
        _require(footer == "k keep & next · esc dismiss & close · ⌃o copy · ←/→ warning")
        return rows[:-1], footer
    title = {"space toggle · enter save · esc cancel": "Experimental features", "enter open · esc back": "Usage",
             "enter details · esc close": "Hooks", "t trust all · enter review · esc close": "Hooks",
             "enter select · esc back": "Apps"}.get(footer)
    if re.fullmatch(r"left/right group · / search · .+ · esc clear search/close",
                    _words(rows[-2:]) if footer.startswith("esc ") else footer):
        title = "Configuration"
    _require(title)
    start = max(i for i, row in enumerate(rows[:-1]) if row.strip() == title)
    intro = {"Experimental features": "Checked features are configured on.", "Hooks": "Lifecycle hooks from config",
             "Apps": "Loading installed and available apps", "Usage": "Account usage and resets.",
             "Configuration": "Changes save automatically"}
    _require(start + 2 < len(rows) and rows[start+1].strip().startswith(intro[title]))
    return rows[start:-1], "esc close" if title == "Hooks" else footer


def _command_page(agent, screen, rows):
    """Only Esc, and only for this worker's own slash command. The text
    of a release note or a session title can itself look like a question."""
    if agent not in _MARKER or draft(agent, screen) is not None:
        return None
    # Start at the panel, skipping any transcript above or beside it.
    if screen.panel:
        rows = _STYLE.sub("", screen.panel).splitlines()
    elif agent == "claude":
        start = max((i for i, row in enumerate(rows) if re.fullmatch("▔{10,}", row)), default=-1)
        rows = rows[start+1:]
    elif agent == "agy":
        start = max((i for i in range(2, len(rows)) if _RULE.fullmatch(rows[i])
                     and rows[i-1] == ">" and rows[i-2] == rows[i]), default=-1)
        rows = rows[start+1:]
    changelog = (agent == "agy" and len(rows) >= 3 and rows[0].strip() == "Antigravity CLI Changelog"
                 and rows[-2].strip().lower() == "↑/↓ navigate · esc cancel" and _AGY_COMPOSER.fullmatch(rows[-1].strip()))
    # The same heading can stay above a new question. Keep the body and
    # controls, but let a clock, spinner or progress meter repaint.
    body = []
    for row in rows:
        line = row.strip(" │┃║")
        if not line or re.fullmatch(r"[─━╌┄┈═▔-]{6,}", line):
            continue
        # 1.6.7 describes a binding in prose. Keep it in the page identity.
        keys = line.replace("custom Enter submit bindings,", "") if changelog else line
        if re.search(r"^(?:[›❯>] +)?(?:\d+[.)] +|[›❯>] +)(?:yes|no|allow|deny|approve|reject|accept|decline)\b|"
                     r"\b(?:enter|return) +(?:to +)?(?:confirm|submit|approve|delete|allow|deny|accept|reject)\b|"
                     r"\b(?:yes */ *no|y */ *n)\b", keys, re.I):
            return None
        line = re.sub(r"\bLoading(?:…|\.\.\.)", "", line, flags=re.I)
        if stable := " ".join(_METER.sub("", line).split()):
            body.append(stable)
    if agent == "claude" and body and _TABS.fullmatch(body[0]):
        # One page: its figures arrive later, and Esc first leaves the rows, then the tabs.
        return agent, _digest([body[0].split()[0]])
    return (agent, _digest(body)) if body else None


def navigation(agent, parsed, screen, *, command=False):
    """Stable identity of a panel Esc may dismiss, otherwise None.
    page() is deliberately broader, since even an unsafe dialog owns input.
    """
    if parsed:
        return parsed.base if parsed.prompt["kind"] == "menu" else None
    if not screen:
        return None
    command = command or own_page(agent, screen)
    try:
        known = page(agent, screen)
        _require(known or command)
        rows = _lines(screen, dialog=True)
        if (agent == "codex" and _SESSION_PICKER.search(" ".join(rows[-3:]))
                and "tab focus sort/filter" not in " ".join(rows[-3:])):
            return None
        if agent == "claude":
            rows = _joined_tabs(_claude_layout(screen, rows))
        if not known or command and screen.panel:
            body, footer = _command_controls(agent, screen, rows)
        elif agent == "claude":
            start = max(i for i, row in enumerate(rows) if re.fullmatch(r"▔{10,}|─{10,}", row))
            end = -2 if rows[-1].strip() == "cancel" else -1
            body, footer = _trim(rows[start+1:end]), _words(rows[end:])
            if footer == "↓":
                _require(body and _SETTINGS.fullmatch(body[0].strip()))
        elif agent == "agy":
            body, footer = _agy_page(rows)
            _require(re.search(r"\besc (?:go back|back|cancel|close|dismiss|clear search/exit)$", footer)
                     or footer.strip() == "↑/↓ navigate · enter select" and body[0].strip() == "Hooks"
                     or footer.endswith("  x remove task from list") and body[0].strip() == "Tasks")
        elif _TRANSCRIPT.fullmatch(rows[-1].strip()):
            # The editor is still drawn, but the scroll/rewind keys own it.
            # The transcript itself can contain old questions.
            body, footer = ["Browsing transcript"], "esc back"
            _picker_safe(re.split(r"  +", rows[-1].strip())[1:])
        elif _CODEX_TABS.fullmatch(rows[-1].strip()):
            # The conversation stands above this page, with its questions.
            start = max(i for i, row in enumerate(rows) if row.strip().startswith(">_ "))
            body, footer = _trim(rows[start:-1]), rows[-1]
        else:
            body = _trim(rows[:-2])
            footer = _words(rows[-2:])
        _require(body and not _DECISION_KEY.search(footer))
        title = body[0].strip()
        settings = agent == "claude" and _SETTINGS.fullmatch(title)
        if not (agent == "claude" and title == "Add directory to workspace" and
                footer == "enter to add · esc to cancel"):
            _neutral_heading(title.partition("  ")[0])
        _picker_safe([body[0]])
        says = _SETTINGS_SAYS if settings else _HELP_SAYS if command and agent == "claude" and title.startswith("Help  General ") else None
        if says:
            body = says.sub("", "\n".join(body)).split("\n")
        for i, row in enumerate(body):
            line = re.sub(r"^(?:[›❯>] +)?(?:\d+[.)] +)?", "", row.strip(" │┃║"))
            _safe_text(line)
            if settings:
                line = line.removeprefix("Login method:").strip()
            if command and (title, line) in (("Artifacts", "No artifacts"), ("Hooks", "no hooks yet")):
                continue
            if agent == "agy":
                # A paged list may contain arbitrary prose after each
                # item's name. The View binding has no approval action.
                if ("enter view " in footer and _PICK_MORE.fullmatch(body[-1].strip())
                        and re.match(r"^[\w-]+: ", line)):
                    line = line.partition(": ")[0]
                if title == "Settings" and line.startswith("Billing Plan  "):
                    line = line[len("Billing Plan"):].strip()
                # At 120 columns the description of auto mode breaks at "auto-".
                if (title == "Settings" and body[i-1].endswith("'auto': auto-")
                        and row.startswith("  approve edits and safe commands (enforces terminal sandboxing)")):
                    line = "auto-" + line
                if title.startswith("Diff (git)  "):
                    line = line.removeprefix("? [Untracked] ")
                # Release notes describe old sign-in and permission changes.
                if (title == "Antigravity CLI Changelog" and footer.strip() == "↑/↓ navigate · esc cancel"
                        and re.match(r"• (?:Added|Improved|Fixed|Changed|Removed) ", line)
                        and not line.endswith(("?", "？"))):
                    continue
                if title.startswith("Antigravity CLI  ") and re.fullmatch(r"enter +send message or confirm", line.lower()):
                    continue
            if line in ("No tasks currently running", "No background tasks."):
                continue
            if agent == "codex":
                line = re.sub(r"\blogin shells?\b", "shell", line, flags=re.I)
            # Settings can mention billing or an approval mode. Look for
            # actual questions and decisions, including unparsed ones.
            _require(not (_DIALOG_HEAD.match(line) or _SECRET_FIELD.match(line) or _TRUST.match(line) or re.search(
                r"[?？]|\b(?:trust this|sign[- ]?in|log[- ]?in|confirm|proceed|allow once|always allow|"
                r"grant access|request(?:ing)? (?:access|permission)|permission request|authorize|payment|"
                r"purchase|credit card|pay now)\b|是否|批准|确认|登录|信任|授予|支付|授权", line, re.I)
                # Prose of Settings breaks anywhere. Its numbered or marked answers are looked for below.
                or not (command and settings) and re.match(
                    r"(?:yes|no|allow|deny|approve|reject|accept|decline)\b", line, re.I)))
        if command:
            return _command_page(agent, screen, rows)
        # Tabs can share both a heading and a footer. The selected tab
        # is styled, while a meter, clock or spinner in the body is not
        # part of the page identity.
        tabs = ""
        if screen.ansi and ("←/→ tabs " in footer or "  " in title):
            row = body[2] if agent == "codex" and len(body) > 2 else body[0]
            if "  " in row.strip():
                tabs = next((raw.rstrip() for raw in reversed(screen.ansi.splitlines())
                             if _STYLE.sub("", raw).rstrip() == row), "")
        return title, footer.strip(), tabs
    except (_Unsafe, ValueError):
        return None


def menu_replaced(menu, before, after):
    """An incomplete repaint, new footer or changed clock is not a selection."""
    if before.text == after.text or not after.text.strip(" \r\n─━▔╌"):
        return False
    rows = {row.strip() for row in after.text.splitlines() if row.strip()}
    if any(row == menu.prompt["title"] or row.startswith(menu.prompt["title"] + " (") for row in rows):
        if any(label in row for _, label, _, _ in menu.menu_rows for row in rows):
            return False
    return True


def unknown_command(screen, text):
    """Only the Codex rejection immediately above this exact draft."""
    if draft("codex", screen) != text:
        return False
    rows = [s.rstrip() for s in screen.text.splitlines()]
    rules = [i for i, row in enumerate(rows) if _RULE.fullmatch(row)]
    name = text.partition(" ")[0]
    notice = f"""• Unrecognized command '{name}'. Type "/" for a list of supported commands."""
    above = _trim(rows[:rules[-2]]) if len(rules) >= 2 else []
    # Codex wraps the notice at word boundaries in a narrow pane.
    return any(above[i].startswith("• ") and all(above[i:]) and _words(above[i:]) == notice
               for i in range(max(0, len(above) - 3), len(above)))


def command_redraw(agent, screen):
    """An empty editor between Return and the page, without another echo."""
    if composer(agent, screen) != "":
        return False
    rows = [s.rstrip() for s in screen.text.splitlines()]
    rules = [i for i, row in enumerate(rows) if _RULE.fullmatch(row) or _SESSION_RULE.fullmatch(row)]
    above = _trim(rows[:rules[-2]]) if len(rules) > 1 else []
    return not above or not (above[-1].startswith(_MARKER[agent]) or _WORK[agent].match(above[-1].strip()))


def command_echo(agent, screen, command):
    """The just-submitted completion or its own echo above an empty field.
    Never search transcript history for an earlier occurrence.
    """
    field = draft(agent, screen)
    if field:
        return field == command
    rows = _trim(screen.text.rstrip().splitlines())
    if field == "":
        rules = [i for i, s in enumerate(rows) if _RULE.fullmatch(s.rstrip())
                 or _SESSION_RULE.fullmatch(s.rstrip())]
        if len(rules) < 2:
            return False
        rows = _trim(rows[:rules[-2]])
    return bool(rows and re.fullmatch(_MARKER[agent] + r"[ \xa0]+" + re.escape(command), rows[-1].rstrip()))


def recognize(agent: str, screen: Screen) -> Parsed | ClaudePlan | None:
    if agent not in ("codex", "claude", "agy"):
        return None
    try:
        lines = _lines(screen, dialog=True)
    except _Unsafe:
        return None
    try:
        first = next(s for s in lines if s)
        if ((agent == "claude" and lines[-1] == " enter to confirm · esc to cancel"
             and any(s in (" Trust this folder?", " Trust this repository?") for s in lines))
                or (agent == "codex" and first == "  Folder access")
                or (agent == "agy" and first == "Accessing workspace:")):
            return _trust(agent, lines, screen)
        if agent == "codex" and first == "  Hooks need review":
            return _hooks(lines, screen)
        if agent == "claude":
            ansi = screen.ansi.replace("\r\n", "\n").split("\n") if screen.ansi else []
            return _claude(lines, ansi)
        panel, _ = _unbox(lines)
        if agent == "codex":
            return _codex(panel, screen.cols, screen)
        return _agy(panel, screen.ansi, screen.cols)
    except _Unsafe:
        if agent == "claude":
            lines = _claude_layout(screen, lines)
            if "  Switch model?" in lines and lines[-1:] == ["  enter to confirm · esc to cancel"]:
                try:
                    return _claude_switch(lines)
                except _Unsafe:
                    return None
        return _picker(agent, lines, screen.ansi)


def parse(agent: str, screen: Screen) -> Parsed | None:
    """Screen-only callers must never get actions for a partial plan."""
    candidate = recognize(agent, screen)
    return candidate.complete(None) if isinstance(candidate, ClaudePlan) else candidate


_SPINNER = re.compile(
    r"^(?:[⠁-⣿✢✳✶✻✽✦✧✷✸✹✺✼✾✿❋◐◓◑◒◦◉◌◍◯⏳·]|"
    r"(?:working|thinking|running|planning|generating|loading)(?:…|\.{3}| \())|"
    r"esc to (?:interrupt|stop)|(?:↑|↓|\d)\s*[\d.,kK]* tokens?\b", re.I)
_COMPOSER = re.compile(
    r"^(?:[›❯>](?: |$)|[?$] (?:for shortcuts|help)|"
    r"(?:⏵⏵|⏸) |(?:gpt-[\w.-]+|\d+% context) |(?:shift\+tab|tab to queue)\b|"
    r"type (?:a |your )?(?:message|prompt|answer)|ask (?:anything|codex|claude)\b)", re.I)
_HOLDS_INPUT = re.compile(
    r"\b(?:esc (?:to )?(?:cancel|skip|back|go back|dismiss|close|done)|tab (?:to )?amend|"
    r"tab (?:to add|or esc to clear) notes|(?:enter|return) (?:to )?(?:confirm|submit|select|choose)|"
    r"space (?:to )?toggle|action required \(\d+ left\)|submit with unanswered questions\?|"
    r"press (?:enter|return) to|(?:enter|return) to (?:allow|delete)|"
    r"type your answer \(optional\)|reverse-i-search|search history|"
    r"history search|keyboard shortcuts|help menu)\b|↑/?↓ (?:to )?(?:navigate|choose)|"
    r"^[/](?:help|history|login|update)$|按(?:下)?(?:回车|回車|enter|return)", re.I)
_DIALOG_HEAD = re.compile(
    r"^(?:ask (?:· | .+ +submit$)|question \d+/\d+|implement this plan\?|"
    r"ready to code\?|accept this file edit\?|allow creation of this file\?|run this command\?|"
    r"would you like to (?:run|make) the following|do you want to .+\?$|"
    r"bash command$|edit file$|create file$)", re.I)
_CARET = re.compile(r"^[›❯▸>] +(?:\d+[.)](?: |$)|\[[ ✔x]\]|(?:Yes|No), |Next$|Submit$)")
_AGY_HEADINGS = {"command", "pending edit", "create file", "question"}
_RESULT = re.compile(r"^⎿(?:\s|$)")
_CODEX_RESULT = re.compile(r"^[•▸] (?:Ran|Edited) \S")
_SHORTCUTS = re.compile(r"^(?:(?:⏸|⏵⏵) [^·]+ · |← for agents · )?\? for shortcuts(?:\s|$)", re.I)
_SURVEY_TITLE = {
    "agy": "How's the CLI experience so far?",
    "claude": "How is Claude doing this session?",
}
_RATING_KEYS = re.compile(r"(?:\[1\]|1[.:)]) +\S+ +(?:\[2\]|2[.:)]) +\S+ +"
                          r"(?:\[3\]|3[.:)]) +\S+ +(?:\[0\]|0[.:)]) +\S+")


# A complete field needs one independent sign of the assistant's status.
# Extra text (including clipped, wrapped, or custom status) isn't a control.
_MARKER = {"claude": "❯", "codex": "›", "agy": ">"}
_CLAUDE_MODE = re.compile(r"(?:⏸ (?:manual|plan) mode|⏵⏵ (?:accept edits|auto mode|bypass permissions|"
                          r"don['’]t ask)) on\b(?: \(shift\+tab to cycle\))?")
_CLAUDE_ANCHOR = re.compile(
    r"\? for shortcuts|esc to interrupt|enter to interrupt and send|paste again to expand|"
    r"\d+ (?:background )?(?:shell|task|monitor|agent|teammate|workflow)s?\b|"
    r"← (?:\d+ agents?|for agents)|↓ to manage|enter to view tasks|↑/↓ to select|"
    r"ctrl\+(?:t|x|b)\b|(?:gh auth login|install gh) for PR status|PR #\d+|view artifacts|⧉ |"
    r"/[\w:-]+ to \w|/(?:goal|rc) (?:active|paused|failed)|account memory: |-- INSERT --|"
    r"memory paused|MR !\d+|◆ |fast mode\b|Ultracode\b|Standard speed\b")
_CLAUDE_AWAY = re.compile(r"(?:enter to view tasks|↑/↓ to select)\b", re.I)

# Claude 2.1.354 regions.txt (tasks-subagents, voice, conversation end),
# CHANGELOG 2.1.210/.319, and the main/agent captures in engine/claude-midturn.
_CLAUDE_OTHER = re.compile(
    r"\besc to (?:stop\b|s(?:t(?:o(?:p)?)?)?…)|\besc to ?…|Message @|◯ main\b|"
    r"\b(?:return to team lead|resume subagent)\b", re.I)
_CLAUDE_TAKES = re.compile(
    r"! for shell mode|/ for commands|@ for file paths|Showing detailed transcript|"
    r"Filter history|Claude ended this conversation|tap to send|voice-warmup|Voice input is paused|"
    r"^(?:[❯›▸>] |[+◇] \S|main$|(?:[↑↓] )?\d+ more\??$)|[↑↓]…\S|"
    r"(?:^| · )/[\w:-]+ to (?:delete|.* \d+[.)] )|(?:^| · )\d+ \w+\? …$", re.I)
_CLAUDE_EDIT_KEYS = re.compile(
    r"\b(?:enter to interrupt and send|ctrl\+x then enter to queue|enter to view tasks|"
    r"esc (?:again to clear|to interrupt)|ctrl\+x [yod])\b", re.I)

# Antigravity 1.6.5 strings.txt (usage indicators, statusline, swarm tray,
# second press), and the Keyboard rows in menus/agy and pages/agy.
_AGY_RULE = re.compile(r"─{2,} .*(?:\bctx\b|\bquota\b|%|\bcredits?\b).*", re.I)
_AGY_ANCHOR = re.compile(
    r"\? for shortcuts|Press \S+ to edit queued messages|-- INSERT --|"
    r"(?:auto|accept-edits|plan|always-proceed|proceed-in-sandbox) · |"
    r"\b(?:Gemini|Orchestrator|Claude|GPT|Custom model|Statusline|Sandbox Mode|My Space)\b|"
    r" · (?:none|(?:extra-)?low|medium|high|xhigh|max|extra)\b|"
    r"⚑ \d+ needs you|(?:\d+ (?:subagents?|tasks?|artifacts?)|AI: \d+|Quota available)|"
    r"^[╭┌][─━]+[╮┐]$", re.I)
_AGY_TAKES = re.compile(
    r"^Keyboard:|Read-only ·|activated bash mode|^Requesting permission for:|"
    r"↑/?↓ (?:Scroll|Browse|Select)|←/?→ (?:Page|Switch View|Effort)|"
    r"\b(?:tab Complete|f full diff|edit/expand command|Type to search|Write-in\.\.\.)|"
    r"^(?:[>▸❯] |Question$|Pending edit$|Command$|Create file$)|Enter a message to send to @", re.I)
_AGY_EDIT_KEYS = re.compile(r"\besc again (?:within \d+s to stop the active turn|to (?:browse|rewind|search|detach))\b", re.I)

# Codex 0.180 bottom_pane/{footer,status_line,chat_composer/passive_hints}.rs.
# The native status wraps independently of the queue/interrupt/help row.
_CODEX_ANCHOR = re.compile(
    r"\b(?:GPT-|o[134]\b|Luna Reserve\b)| (?:default|low|medium|high|xhigh|ultra) · |"
    r" for (?:agents|shortcuts)\b| to (?:queue|interrupt)\b|(?:Plan|Default|Shell) mode\b|"
    r"⚠ *\d+|\b(?:IDE|INSERT)\b|(?:∞ )?(?:Persistent|Sleeping)\b|Pursuing goal|"
    r"Goal (?:paused|stalled|hit usage limits|unmet|abandoned|achieved)|"
    r"\d+% context|\d[kmb]? (?:used|window|in|out|credits)\b|again to quit|"
    r"esc (?:latest|(?:esc|again) to edit previous message)|Main \[default\]| for side|Side starting|\+ react to latest|"
    # chatwidget/status_surfaces.rs, clipboard.rs, transcript_view/footer.rs, recap/mod.rs
    r"Context \d+%|(?:profile|provider): |PR #\d+|No changes|\+\d+ -\d+|Daybreak (?:on|off)|raw output|"
    r"Tasks \d+/\d+|(?:\d+h|Weekly) \d+% left|~\$\d|^\s*(?:\d+\.\d+\.\d+|Standard|Fast|Ultrafast|"
    r"Read Only|Workspace|Full Access|Custom permissions|Approve for me|Ask for approval|"
    r"(?:Permissions|Approval mode) unknown)(?: · |$)|"
    r"Copied (?:selection|\d+ chars?)|Copy failed:|Try pasting\.|Ignored one interrupt|"
    r"(?:Replay|Watch later) from /usage|New activity|(?:Loading )?Earlier messages|Retry history:", re.I)
# chat_composer.rs (disabled editors and insert-only completions), textarea.rs,
# app/side.rs, transcript_view/footer.rs and bottom_pane/actionable_banner.rs.
_CODEX_TAKES = re.compile(
    r"Side (?:\d+/\d+\b|from\b)|main needs input|Viewing sub-agent|direct input is disabled|Input disabled|"
    r"to (?:switch|cycle) · \S+ to (?:close|archive|stop & leave)|(?:^| · )\x60[^\x60]+\x60(?: · |$)|"
    # multi_agents.rs format_agent_picker_item_name, app/agent_navigation.rs
    r"\[(?:worker|explorer|awaiter|subagent)\]|(?:^| · |  +)(?:Agent|[\w.-]+ \[(?!default\])[\w.-]+\])(?: · |  +|$)|"
    r"Browsing(?: transcript)? ·|(?:Find|Search):|waiting for chord|Paste pending|"
    r"(?:⌃|ctrl\+)[rc] (?:reconnect|quit|exit)\b|"
    r"↑ previous|↑/?↓ (?:read|browse)|focus sort/filter|enter(?:/tab)? insert|"
    r"Press a number to choose|esc · close|↑/?↓ select · ←/?→ filter", re.I)
_CODEX_EDIT_KEYS = re.compile(
    # transcript_view/footer.rs: scrolled up, an empty editor adds Return to Esc.
    r"\b(?:(?:enter/)?esc latest|esc (?:(?:twice )?to interrupt|(?:esc|again) to edit previous message))\b", re.I)
_CODEX_POPUP = re.compile(
    r"^(?:enter(?:/tab)? ins(?:ert|e?r?…?$)|↑/?↓ select · ←/?→ (?:filter|filt?…)|Press a number to choose|"
    r"Type to search mentions|› .+  +\[(?:Skill|Plugin|App)\]|"
    r"(?:n · new|d · delete).*esc · close|voice [●◌].*?/voice stop)", re.I)
_CODEX_QUERY = re.compile(r"^(?:\x1b\[0m)?  (?:\x1b\[[0-9;]*m)*\x1b\[(?:[01];)*(?:36|38;5;6)m[?/]")
# bottom_pane/status_line_style.rs. A native branch, host, thread title
# or custom model can stand alone. Require the painted two-cell inset.
_CODEX_NATIVE = re.compile(r"^  (?:\x1b\[0m)?\x1b\[38;2;\d+;\d+;\d+m\S")
# chatwidget/realtime/recording_controls.rs and bottom_pane/voice_strip.rs:
# a live conversation on this thread has a strip *inside* the main editor.
_CODEX_VOICE = re.compile(r" voice(?: [●◌⠁-⣿](?: (?:connecting|listening|speaking|muted|heard))?)?"
                          r" +(?:(?:\S+ (?:un)?mute) +)?/voice stop")
_TAKES = {"claude": _CLAUDE_TAKES, "agy": _AGY_TAKES, "codex": _CODEX_TAKES}
_EDITOR_KEYS = {"claude": _CLAUDE_EDIT_KEYS, "agy": _AGY_EDIT_KEYS, "codex": _CODEX_EDIT_KEYS}

# Common to the captured approvals, pickers and pages. Key bindings can
# change. An unknown command on a bare key can intercept a paste or Return;
# a path, a question mark and a modified shortcut cannot establish that.
_KEY_ACTION = re.compile(
    r"(?<![\w+⌃⌥⇧])(?:enter|return|esc(?:ape)?|[a-z0-9]) (?:to\b(?! \d)|[→:])|"
    r"(?:^| · |  +)(?:(?:enter|esc(?:ape)?|[↵⏎])(?:[ /:·]|…)|"
    r"[a-z0-9](?:[:→] | · |  +)|\[[a-z0-9]\] \w+|[b-hj-z] [a-z]{2,}\b|[a-z]/[a-z] \w+|"
    r"\d (?:approve|allow|deny|select|dismiss|skip|retry|reject)\b)|↑/?↓ (?:Nav|Navi|Navig|Naviga|Navigat)…|"
    r"\bpress (?:a (?:number|digit)|(?:enter|return|esc|[a-z0-9])\b)|"
    r"\b\d+ selected: [a-z]\b|(?:^| · )(?:[yn]|[yn]/[yn])$|"
    r"(?:^| · |  +)(?:\d+[.)] |\[[ x✔]\]|[›❯▸>] |(?:delete|remove|allow|approve|confirm)\b[^·]*\?)|"
    r"\b(?:listening|recording|dictating|transcribing)(?:…|\.\.\.)|"
    r"^(?:\w+ ){0,3}(?:overlay|panel)$", re.I)
_CUT_KEY = re.compile(r"(?:^| · |  +)(?:enter|return|esc|[a-z0-9])$", re.I)
_VIM = re.compile(r"(?<!\w)(?:NORMAL|VISUAL|REPLACE|V-LINE)\b|-- (?:N|NO|NOR|NORM|NORMA|V|VI|VIS|VISU|VISUA)…")


def _claude_start(rows):
    for i, row in enumerate(rows):
        s = row.strip()
        if _CLAUDE_MODE.match(s) or _CLAUDE_ANCHOR.match(s):
            return i
    return len(rows)


def _claude_status_row(rows, width):
    """Strict backdrop proof for _claude_layout. A passive editor beneath
    a *dialog* must not give a menu the wrong boundary or controls."""
    status, _, notice = rows[0].strip().partition("    ")
    if len(rows) > 1:
        _require(len(rows) == 2 and not notice and rows[1].startswith("  ")
                 and _input_width(rows[1]) == width - 2)
        notice = rows[1]
    note = notice.strip()
    _require(not (_HOLDS_INPUT.search(note) or _DIALOG_HEAD.match(note) or _SECRET_FIELD.match(note)
                  or re.match(r"[❯›▸>◯⏺]|\d+[.)] |\[[ x✔]\]|[─━╌┄┈═-]{6,}", note)
                  or re.search(r"\besc\b|Message @|[?？]$|↑/↓ to select|enter to view tasks", note, re.I)))
    return status


def _claude_main(rows):
    # Descriptions to the right of passive agent names are transcript
    # text, even when they describe a shortcut. Never skip a new control.
    for i, row in enumerate(rows):
        if row.strip().removeprefix("❯ ").strip() == "⏺ main":
            return i
    return None


def _claude_roster(rows):
    main = _claude_main(rows)
    if main is None:
        return rows
    return rows[:main] + [s for s in rows[main+1:] if s.strip() and not re.fullmatch(
        r"(?:❯ )?◯ (?!main\b).+|[↑↓] \d+ more", s.strip())]


# Beside the mode a narrow window has no room for all of "esc to interrupt". Cut any earlier it could be another key.
_CUT_INTERRUPT = re.compile(r" · esc to i(?:n(?:t(?:e(?:r(?:r(?:u(?:p)?)?)?)?)?)?)?…$")


def _takes_keys(agent, rows):
    if agent == "claude":
        rows = _claude_roster(rows)
    previous = ""
    for row in rows:
        s = row.strip(" │┃║").replace("\u200d", "")
        if not s:
            continue
        if agent == "claude" and _CLAUDE_MODE.match(s):
            s = _CUT_INTERRUPT.sub("", s)
        if s.lower().startswith("to ") and _CUT_KEY.search(previous):
            return True
        previous = s
        if (_VIM.search(s) or _TAKES[agent].search(s) or _DIALOG_HEAD.match(s) or _SECRET_FIELD.match(s)
                or _OVERLAY.fullmatch(s) or _RAIL.fullmatch(s) or _RATING_KEYS.fullmatch(s)
                or (agent == "claude" and (_CLAUDE_OTHER.search(s)
                    or _CLAUDE_MODE.match(s) and re.search(r" · /[\w:-]+$", s.partition("    ")[0])))):
            return True
        if agent == "agy" and s.lower().startswith("esc to cancel "):
            # Normal streaming hint in the left column with status on the right.
            s = s[14:].lstrip()
        if "esc" in s.lower() or "enter" in s.lower() or "ctrl+x" in s.lower():
            s = _EDITOR_KEYS[agent].sub("", s)
        if _HOLDS_INPUT.search(s) or _KEY_ACTION.search(s):
            return True
        for part in s.split("    "):
            if re.match(r"(?:trust this\b|(?:log|sign) in\b|payment\b|purchase\b)", part.strip(), re.I):
                return True
    return False


def _above_editor(agent, prefix):
    # The survey has digit shortcuts. Codex's recap arrow hint, unlike its
    # numbered banner, passes typing through. Neither is a transcript search.
    for row in prefix[-8:]:
        s = row.strip()
        if not s.isascii():
            s = re.sub(r"[\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", "", s)
        if agent == "codex":
            if _CODEX_POPUP.match(s):
                return True
        elif (s.startswith(_SURVEY_TITLE[agent]) or _RATING_KEYS.fullmatch(s)
              or agent == "claude" and s.startswith(("How was Claude's recollection?", "Claude ended this conversation."))):
            return True
    return False


def away(agent, screen):
    """The keys are in the list below the editor. The first Esc only leaves it."""
    if agent != "claude":
        return False
    rows = screen.text.split("\n")
    bottom = next((i for i in range(len(rows)-1, -1, -1) if _RULE.fullmatch(rows[i].rstrip())), len(rows))
    return any(_CLAUDE_AWAY.search(s) for s in _claude_roster(rows[bottom+1:]))


def elsewhere(agent, screen):
    """A sub-agent is open: letters go to it, and Esc stops it."""
    if agent != "claude":
        return False
    rows = [s.strip() for s in screen.text.split("\n")]
    ends = [i for i, s in enumerate(rows) if _RULE.fullmatch(s) or _SESSION_RULE.fullmatch(s)]
    if not ends:
        return False
    return (any(_CLAUDE_OTHER.search(s) for s in _claude_roster(rows[ends[-1]+1:]))
            or len(ends) > 1 and bool(re.match(r"❯\sMessage @", rows[ends[-2]+1])))


def framed(agent, screen):
    """An editor between its rules, whatever stands below it. Not enough to
    write there, but no request either while Herdr sees none."""
    if agent != "claude" or page(agent, screen) or engine.claude_backdrop(screen.text.rstrip().splitlines(), screen.ansi) is not None:
        return False
    rows = screen.text.splitlines()
    rules = [i for i, s in enumerate(rows) if _RULE.fullmatch(s.rstrip()) or _SESSION_RULE.fullmatch(s.rstrip())]
    if len(rules) < 2:
        return False
    top, bottom = rules[-2:]
    field = rows[top + 1:bottom]
    if (_dialog_controls(agent, [s.rstrip() for s in rows]) or
            any(re.match(r"(?:[❯›>] *)?\d+[.)] ", s.strip()) for s in rows[bottom + 1:])):
        return False
    return bool(field and re.match(r"❯(?:\s|$)", field[0]) and
                not any(_CARET.match(s.strip()) or re.match(r"\d+[.)] ", s.strip()) for s in field) and
                not any(_HOLDS_INPUT.search(s) for s in rows[bottom + 1:]))


_CODEX_STATUS = re.compile(
    r"(?:← for agents(?: · )?)?(?:\? for shortcuts|esc (?:twice )?to interrupt|"
    r"tab to queue(?: message)?(?: · esc (?:twice )?to interrupt)?)?"
    r"(?: *(?:Plan mode|Default mode)(?: \(⇧tab to cycle\))?(?: · )?)?"
    r"(?: *⚠ \d+(?: warnings?)? · f2(?: to view)?)?", re.I)
_AGY_COMPOSER = re.compile(
    r"(?:(?i:\? for shortcuts|esc to cancel|press up to edit queued messages) +)?"
    r"(?:(?:auto|accept-edits|plan) · )?" + _MODEL +
    r"|(?i:press up to edit queued messages)")
# What goes on behind the conversation stands between the editor and the status.
_AGY_TASK = re.compile(r"  [^\w\s] (?:\[\d\d:\d\d:\d\d\] |Agent\()\S.*|  [↑↓…] \d+ more")
_PASTE = re.compile(r"\[Pasted text #[1-9]\d*(?: \+(\d+) lines?| (\d+) chars?)?\]")
_CONTENT = re.compile(r"\[Pasted Content (\d+) chars?\]")
_AGY_MEDIA = re.compile(r"▸ 📎 ([1-9][0-9]{0,5}) media attached(?: \(.+\))? +\(\S+ to expand\)")
_AGY_EXPANDED = re.compile(r"▾ 📎 ([1-9][0-9]{0,5}) media attached(?: \(.+\))? +\(\S+ to collapse\)")
_AGY_TRAY = re.compile(r"📎|\d+ media attached\b|^\s*\[attachment:", re.I)
_WORK = {
    # Commands that go on behind it are counted at the end, cut where the window ends.
    "codex": re.compile(r"• (?:Working|Thinking) \([\dhms .]+[•·] esc to interrupt\)"
                        r"(?: · [1-9]\d* b(?:[a-z ·/]*…|ackground terminals?[a-z ·/]*))?"),
    "agy": re.compile(r"[⠁-⣿] (?:Working|Thinking|Loading|Generating|Running)(?:…|\.\.\.)"),
    "claude": re.compile(r"[✢✳✶✻✽✦✧✷✸✹✺✼✾✿❋·] [A-Za-z]+ing…(?: \([^()]*\))?"),
}
_CODEX_TIP = re.compile(r"↑/?↓ choose · enter select · esc dismiss · type to continue", re.I)


def _without_news(agent, rows):
    """Antigravity's announcements and queued messages above the editor
    take no keys. Keep the row numbers for the editor's ANSI checks."""
    if agent != "agy":
        return rows
    queued = " (alt+m to send immediately)"
    end = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].strip().lower() == "┃ esc to dismiss"
                or rows[i].rstrip().lower().endswith(queued)), None)
    if end is None or not (end + 2 < len(rows) and _RULE.fullmatch(rows[end+1].strip()) and
                           re.match(r">(?:\s|$)", rows[end+2])):
        return rows
    start = end
    if rows[end].rstrip().lower().endswith(queued):
        while start and rows[start].startswith(("▸ ", "  ")) and rows[start-1].startswith(("▸ ", "  ")):
            start -= 1
        if rows[start].startswith("▸ "):
            return rows[:start] + [""] * (end - start + 1) + rows[end+1:]
        return rows
    while start and rows[start-1].strip().startswith("┃ "):
        start -= 1
    note = [s.strip()[2:] for s in rows[start:end]]
    if not 1 <= len(note) <= 4 or not re.match(r"(?:Introducing|Announcing|What's new|New:?) \S", note[0]) or any(
            s.startswith(" ") for s in note) or any(_CARET.match(s) or s.endswith(("?", "？")) or _HOLDS_INPUT.search(s)
                                     or re.match(r"[>❯›]|\d+[.)] |\[", s) for s in note):
        return rows
    return rows[:start] + [""] * (end - start + 1) + rows[end+1:]


def _dialog_controls(agent, rows):
    """Check the active panel or the rows beneath a verified editor."""
    rows = _without_news(agent, rows)
    previous = ""
    for i, row in enumerate(rows):
        s = row.strip(" │┃║")
        if not s:
            continue
        if _CARET.match(s) or (_RAIL.fullmatch(previous) and not re.match(r"[›❯>]\s", s)
                               and (s.endswith(("?", "？")) or _DIALOG_HEAD.match(s))):
            return True
        if _HOLDS_INPUT.search(s):
            if agent == "codex" and _CODEX_TIP.fullmatch(s):
                continue
            # This is also Antigravity's normal streaming status, but
            # only below the composer rule and without a needs-you badge.
            if not (agent == "agy" and i == len(rows)-1 and _RULE.fullmatch(previous)
                    and _AGY_COMPOSER.fullmatch(s)):
                return True
        previous = s
    return False


def _claude_examples(rows):
    """Remove only complete pictures of command panels in the history of
    an active editor. Individual controls and real questions still count."""
    start = None
    for i, row in enumerate(rows):
        text = row.strip(" >│┃║")
        if re.fullmatch(r"─{10,}|▔{10,}", text):
            start = i if i+1 < len(rows) and re.match(
                r"(?:Select model$|Switch model\?$|Settings +Status +Config|Resume session\b|"
                r"(?:Permissions|MCP servers|Help|Theme|Hooks|Memory|Plugins|Effort|Background)\b)",
                rows[i+1].strip(" >│┃║")) else None
        elif start is not None and i+1 < len(rows) and re.search(r"(?:back|cancel|close|exit)$", text):
            footer = " ".join(s.strip(" >│┃║") for s in rows[max(start+2, i-2):i+1])
            if re.search(r"\besc to (?:go back|cancel|close|exit)$", footer):
                rows = rows[:start] + [""] * (i+1-start) + rows[i+1:]
                start = None
    return rows


def codex_status_row(row):
    # A right-aligned note can change independently of the hints
    # on the left. Never treat a second set of controls as a note.
    row = row.strip()
    if _CODEX_STATUS.fullmatch(re.sub(" +", " ", row)):
        return True
    parts = re.split("  +", row, maxsplit=1)
    if len(parts) != 2 or not _CODEX_STATUS.fullmatch(parts[0]):
        return False
    note = parts[1]
    if (_HOLDS_INPUT.search(note) or _DIALOG_HEAD.match(note)
            or _SECRET_FIELD.match(note) or _DECISION.search(note)
            or re.search(r"\b(?:payment|trust|purchase|password)\b", note, re.I)):
        return None
    return True


def _codex_status(rows, paint):
    return (any(_CODEX_ANCHOR.search(s) for s in rows) or
            any(_CODEX_NATIVE.match(s) for s in paint[:4]))


def _status(agent, rows, width, paint=()):
    _require(rows and not _takes_keys(agent, rows))
    if agent == "claude":
        _require(_claude_start(rows) < len(rows))
        # The acknowledgement is clipped two cells before the edge
        # (engine/claude-solid mid-set). An overrun signals a mixed frame.
        _require(not any(s.endswith("…") and s.lstrip().startswith("Set model to ")
                         and _input_width(s) > width - 2 for s in rows))
    elif agent == "agy":
        # The custom statusline can completely replace the built-in one.
        # Look for its own paint or a model aligned at the right edge.
        _require(any(_AGY_ANCHOR.search(s.strip()) or s.startswith("    ") and _input_width(s) == width
                     for s in rows) or any(re.search(r"\x1b\[(?:2|3[0-7]|38;[25];[\d;]+)m\S", s.lstrip())
                                           for s in paint))
    else:
        _require(_codex_status(rows, paint))


def _ink(raw):
    """SGR attributes relevant to the editor, indexed by Unicode character.

    In particular, '2' in a true-colour sequence isn't faint, and '7'
    in a palette index isn't a cursor. Herdr emits resets at style changes.
    """
    result = []
    start = 0
    faint = reverse = False
    color = ""
    for m in _STYLE.finditer(raw):
        result.extend([(faint, reverse, color)] * (m.start() - start))
        start = m.end()
        if not m[0].startswith("\x1b["):
            continue
        codes = m[0][2:-1].split(";")
        i = 0
        while i < len(codes):
            c = codes[i]
            i += 1
            if c in ("", "0"):
                faint = reverse = False
                color = ""
            elif c in ("2", "22"):
                faint = c == "2"
            elif c in ("7", "27"):
                reverse = c == "7"
            elif c in ("38", "48"):
                _require(i < len(codes) and codes[i] in ("2", "5"))
                end = i + (4 if codes[i] == "2" else 2)
                _require(end <= len(codes))
                if c == "38":
                    color = ";".join(codes[i:end])
                i = end
            elif c == "39":
                color = ""
            elif c == "90":
                color = "grey"
            else:
                _require(c in ("1", "3", "4", "23", "24", "49"))
    result.extend([(faint, reverse, color)] * (len(raw) - start))
    return result


def _typed_row(line, raw, agent, *, completing=False):
    body = line[2:]
    styles = _ink(raw)[2:]
    _require(len(styles) == len(body))
    # Codex's scroll arrow and Antigravity's hidden-line counter aren't
    # ghost text. Never use a visible suffix to verify a clipped draft.
    _require(not (body.endswith(("↑", "↓")) and styles[-1][0]))
    _require(not re.fullmatch(r"[↑↓] \d+ more lines?", body))
    end = len(body)
    if agent == "claude" and raw.endswith(" ") and raw.rstrip(" ").endswith("\x1b[7m \x1b[0m"):
        # A queued-message suggestion can leave unstyled cells AFTER the
        # inverse cursor. Spaces typed before that cursor are still text.
        end -= len(raw) - len(raw.rstrip(" "))
    while end:
        dim, inverse, color = styles[end-1]
        if inverse or not (dim or color in ("grey", "5;8", "2;168;168;168", "2;154;160;166")):
            break
        end -= 1
    if agent == "codex":
        return "" if not end and body == _CODEX_GHOST and all(s[0] for s in styles) else body
    if agent == "agy":
        if not end and re.fullmatch(r"(?:Accept-edits mode: file edits auto-approved|"
                                    r"Auto mode: edits & safe commands auto-approved|"
                                    r"Plan mode: research & plan only) \((?i:shift\+tab to cycle)\)", body):
            return ""
        if completing and body[:end] == "/skills" and body[end:] == " reload":
            return body[:end]
        return body
    if end and styles[end-1][1]:
        # Claude paints a block cursor on the first ghost character, or
        # on one extra blank after the draft. Preserve real inverted text.
        if body[end-1] == " " or end < len(body):
            end -= 1
        return body[:end]
    return body


def _input_width(s):
    # A joined emoji sequence occupies one glyph. Combining accents add
    # no cells. Do not change the independent command/patch width rules.
    s = re.sub(r"[\U0001f1e6-\U0001f1ff]{2}", "🌐", s)
    s = re.sub(r"[^\s]\ufe0f", "🌐", s)
    return _cells(re.sub(r"\u200d.|[\U0001f3fb-\U0001f3ff\ufe0e]", "", s))


def _break(left, right, width):
    if left and right:
        used = _input_width(left)
        if used + _input_width(right[0]) > width and " " not in left:
            return ""
        if used + 1 + _input_width(right.split(" ", 1)[0]) > width:
            return " "
    return "\n"


# Punctuation holds on to its neighbours, so a row can end some characters early:
# the first kind to what stands before it, the second to what follows.
_CLOSING = "，。、；：？！）》」』】〉”’…—～·%,.;:?!)]}\"'"
_OPENING = "（《「『【〈“‘—([{\"'"


def _wraps(left, right, width):
    """Without a blank between them: did the row end because no more would fit?
    Chinese breaks between any two characters, a word before it or after a hyphen
    or slash, and only a word longer than a row in its middle."""
    def goes_on(at):
        a, b = right[at-1], right[at]
        if b == " ":
            return False
        return b in _CLOSING or a in _OPENING or _cells(a) == _cells(b) == 1 and a not in "-/"

    at = 1
    while at < len(right) and goes_on(at):
        at += 1
    return _input_width(left) + _input_width(right[:at]) > width


@dataclass
class _Input:
    parts: list[str]
    width: int
    chip: bool
    agy_streaming: bool
    media: int = 0

    def value(self):
        return self.parts[0] + "".join(_break(a, b, self.width) + b
                                       for a, b in zip(self.parts, self.parts[1:]))


def _completion(agent, field, prefix, footer, width):
    """Only an exact completion may coexist with the post-paste check.

    Enter on e.g. /comp can run /compact. A picker is never permission
    to start a new paste, even when the highlighted item matches.
    """
    _require(field[1:].strip())
    if agent == "claude" and footer[0].startswith(("  ❯ /", "    + ")):
        # Wide Claude replaces its status with the matches. In the
        # compact layout the same list is above the top rule instead.
        if field.startswith("@"):
            _require(footer[0] == "    + " + field[1:])
            _require(all(re.fullmatch(r"    [+◇] \S.*", s) for s in footer[1:]))
        else:
            _require(field.startswith("/") and footer[0].split()[1] == field)
            # Narrow completion descriptions wrap in the same column.
            first = re.fullmatch(r"  ❯ /\S+  +(\S.*)", footer[0])
            for row in footer[1:]:
                if not re.fullmatch(r"    [/…]\S+(?:  +\S.*)?", row):
                    _require(first and len(row) - len(row.lstrip(" ")) == first.start(1)
                             and not row.lstrip().startswith(("❯", "/", "…")))
        _require(not _dialog_controls(agent, footer))
        return prefix
    if agent == "agy" and any("tab complete" in s.lower() for s in footer):
        _require(len(footer) >= 4 and not footer[-3]
                 and footer[-2].strip().lower() == "↑/↓ navigate · enter select · tab complete")
        _status(agent, footer[-1:], width)
        choices = _trim(footer[:-2])
        _require(choices and field.startswith(("/", "@")))
        chosen = [s[2:].split("  ", 1)[0] for s in choices if s.startswith("> ")]
        _require(len(chosen) == 1 and all(re.fullmatch(
            r"> \S.*|  /\S+(?:  .*)?|   [↓↑] \d+ more", s) for s in choices))
        if field.startswith("/"):
            # agy prints aliases as "/config (settings)". Accept only a
            # complete spelling on the highlighted row, never a prefix.
            command = re.fullmatch(r"(/[^\s()]+)(?: \(([\w:-]+)\))?", chosen[0])
            _require(command and (field == command[1] or command[2] and field == "/" + command[2]))
        else:
            _require(chosen == [field[1:]])
        return prefix
    _status(agent, footer, width)
    # Allow a gap between the matches and the rule. A changed caret is
    # evidence of a list, never evidence that the intended row is selected.
    end = len(prefix)
    while end and not prefix[end-1].strip():
        end -= 1
    start = end
    while start and prefix[start-1].strip():
        start -= 1
    above = [s.strip() for s in prefix[start:end]]
    if agent == "claude" and field.startswith("@"):
        files = [s[2:] for s in above if s.startswith("+ ")]
        _require(not files or files[0] == field[1:])
    if field.startswith("/"):
        # Claude indents the matches, even the selected one. A flush
        # transcript bullet or previous prompt can itself name a path.
        matches = [m for row, s in zip(prefix[start:end], above)
                   if (m := re.match(r"(\S +|[^\w\s/…]+ *)?([/…]\S+)", s))
                   and (agent != "claude" or row.startswith("  ") or m[2].startswith(field))
                   and (m[1] == _MARKER[agent] + " " or "/" not in m[2][1:]
                        and (s.startswith("  ", m.end()) or m[2].startswith(field)))]
        if matches:
            _require([m[2] for m in matches if m[1]] == [field]
                     and all(not m[1] or m[1] == _MARKER[agent] + " " for m in matches))
    return prefix


def _rails(agent, rows, rules):
    """The rules above and below the editor, and where its status begins."""
    top, bottom, foot = *rules[-2:], rules[-1] + 1
    if agent == "agy" and len(rules) > 2:
        tasks = rows[top+1:bottom]
        if (tasks and all(_AGY_TASK.fullmatch(s) and not _HOLDS_INPUT.search(s) for s in tasks)
                and _RULE.fullmatch(rows[bottom]) and rules[-3] + 1 < top):
            top, bottom = rules[-3:-1]
    return top, bottom, foot


def _input(agent, screen, *, after_paste=False):
    _require(agent in _MARKER)
    return _read_input(agent, screen, _lines(screen, editor=True), after_paste)


def _read_input(agent, screen, lines, after_paste):
    rules = [i for i, line in enumerate(lines)
             if line.startswith("─") and (_RULE.fullmatch(line) or
                agent == "claude" and _SESSION_RULE.fullmatch(line) or agent == "agy" and _AGY_RULE.fullmatch(line))]
    _require(len(rules) >= 2)
    top, bottom, foot = _rails(agent, lines, rules)
    _require(top+1 < bottom and foot < len(lines))
    # With the arrow in that list the letters go there.
    _require(agent != "agy" or not _AGY_TASK.fullmatch("  " + lines[top+1][2:]))
    width = len(lines[bottom]) if _RULE.fullmatch(lines[bottom]) else _input_width(lines[bottom])
    _require((_RULE.fullmatch(lines[top]) and len(lines[top]) == width or
              agent == "claude" and _SESSION_RULE.fullmatch(lines[top]) and _input_width(lines[top]) == width)
             and (agent == "agy" or _RULE.fullmatch(lines[bottom])))
    # LF alone separates terminal rows. In particular, a format character
    # or a Unicode line separator in the transcript can't move the cursor.
    plain = screen.text.replace("\r\n", "\n").split("\n")
    raw = screen.ansi.replace("\r\n", "\n").split("\n") if screen.ansi else plain
    _require(all(c == "\u200d" or unicodedata.category(c) not in ("Cc", "Cs", "Cf", "Zl", "Zp")
                 for c in re.findall(r"[^ -~─]", "".join(plain[top:]))))
    footer = lines[foot:]
    start = top+1
    if agent == "claude":
        _require(engine.claude_backdrop(lines, screen.ansi) is None)
        # Do not pass a panel touching the unpainted field to
        # _claude_examples, even during a mixed repaint with leftover text.
        _require("\x1b[7m" in raw[top+1] or not engine.claude_panel_above(lines, top))
    elif agent == "agy" and not _RULE.fullmatch(lines[bottom]):
        _require(not _takes_keys(agent, [lines[bottom].strip("─ ")]))
    elif agent == "codex":
        _require(not any(_CODEX_QUERY.match(line) for line in raw[bottom+1:]))
        if _CODEX_VOICE.fullmatch(lines[start]):
            start += 1
            if re.fullmatch(r" +mic [▁-█]+ +codex [▁-█]+", lines[start]):
                start += 1
            _require(start < bottom and not lines[start])
            start += 1
            _require(start < bottom)
    first = lines[start]
    shell = first.startswith("!")
    mark = "!" if shell else "»" if agent == "codex" and first.startswith("»") else _MARKER[agent]
    _require(first == mark or first.startswith(mark + ("\xa0" if agent == "claude" else " ")))
    _require(all(not s.strip() or s.startswith("  ") for s in lines[start+1:bottom]))
    # The live bottom during scrollback can omit SGR altogether. Without
    # it a visible suggestion and a real draft can be indistinguishable.
    _require(not (agent == "claude" and re.match(r"❯\sMessage @", first)))
    _require(not (agent == "codex" and first[2:].startswith(("Viewing sub-agent", "Input disabled"))))
    rows = [_typed_row(line, style, agent, completing=len(footer) > 1 and bottom == start + 1) for line, style in
            zip(plain[start:bottom], raw[start:bottom])]
    if (agent == "codex" and width-3 == len(rows[0]) and _CODEX_GHOST.startswith(rows[0])
            and all(s[0] for s in _ink(raw[start])[2:])):
        rows[0] = ""
    field = "\n".join(rows)
    prefix = _without_news(agent, lines)[:top]
    _require(not _above_editor(agent, prefix))
    media = 0
    if agent == "agy" and top:
        # 1.6.5 regions.txt, media tray. Expanded files are between
        # the count and the rail. Never count an older tray in history.
        i = top
        while i and re.fullmatch(r"  \[attachment: .+\]", prefix[i-1]):
            i -= 1
        note = prefix[i-1].strip() if i else ""
        if i < top:
            count = _AGY_EXPANDED.fullmatch(note)
            _require(count and int(count[1]) == top-i)
            media = top-i
        elif _AGY_TRAY.search(note):
            count = _AGY_MEDIA.fullmatch(note)
            _require(count)
            media = int(count[1])
    # A plain bottom can retain the blank cell under Claude's cursor.
    # _status below still verifies the complete hint or its clipped prefix.
    status = " · ".join(s.strip() for s in footer)
    if agent == "agy" and "⚑" in status and "esc to cancel" in status.lower():
        # The same line survives a clipped approval without a painted editor.
        _require(any("\x1b[" in s for s in raw[top+1:bottom+1]))
    hint = agent == "claude" and re.search(r"(?:^| · )/", status)
    # Claude renders an unfocused placeholder entirely faint, without
    # the inverse first character. A grey colour alone is still a draft.
    if (agent == "claude" and field and "\x1b[" in raw[start]
            and all(dim and not inverse for line in raw[start:bottom] for dim, inverse, _ in _ink(line)[2:])):
        rows, field = [""], ""
    if field and not (hint and field == " ") and not any(
            re.search(r"\x1b\[(?:[1-9]|0;)", s) for s in raw[top:bottom+1]):
        # Antigravity's plain live-bottom draft drops the shortcuts hint.
        _require(agent == "agy" and not any("? for shortcuts" in row.lower() for row in footer)
                 and any(_AGY_ANCHOR.match(s.strip()) for s in footer))
    # An erased command can leave painted blanks on either side of
    # the cursor. Keep every space if there is any actual text.
    if not field.strip():
        rows, field = [""], ""
    if agent == "claude" and ("\x1b[7m" in raw[top+1] or engine.claude_editor_hint(footer[0])):
        prefix = _claude_examples(prefix)
    if shell:
        _require(after_paste and field.strip())
        if agent == "claude":
            _require(len(footer) == 1 and footer[0].strip() == "! for shell mode")
        else:
            _require(agent == "codex" and "Shell mode" in status)
            _status(agent, footer, width)
        rows[0] = "!" + rows[0]
    elif field.startswith(("!", "/", "@")):
        _require(after_paste)
        prefix = _completion(agent, field, prefix, footer, width)
    else:
        _require(agent != "codex" or "Shell mode" not in status)
        _status(agent, footer, width, raw[foot:])
    if agent == "claude":
        # In the list below the editor the cursor is there instead. The first
        # letter brings it back, and Return is only pressed after a look.
        aside = _CLAUDE_AWAY.search(status)
        _require(not aside or not (field or after_paste))
        # Claude Code paints no cursor at all while its terminal has no focus:
        # another pane is in front, or nobody is at the Mac. If the keys went
        # somewhere else, the look after the paste finds no text and nothing
        # is sent. In a pane without focus only its lower end can tell.
        dark = "\x1b[" in raw[bottom] and not any(
            "\x1b[7m" in s for s in (raw[top:] if screen.focused is False else raw))
        if "\x1b[" in raw[bottom]:
            _require(aside or dark or any("\x1b[7m" in s for s in raw[top+1:bottom]))
        if not field and "\x1b[7m" not in raw[top+1]:
            _require(dark or "? for shortcuts" in status or "esc to interrupt" in status or aside or hint)
    agy_streaming = agent == "agy" and any(s.strip().lower().startswith("esc to cancel") for s in footer)
    if agent == "codex" and screen.codex_side:
        # A proven viewer is closed and rechecked by screen.leave_viewer.
        # A hint in the other column never authorizes a post-paste Enter.
        _require(not after_paste and not field and (codex_viewer(screen) or _folded(lines)))
    # File/command completions can be above the top rule with a normal
    # status below it. Their selection keys have priority over the draft.
    above = [s.strip() for s in prefix[-6:] if s.strip()]
    _require(not (re.search(r"\s@\S*$", field) and any(s.startswith("+ ") for s in above)))
    if shell or field.startswith(("!", "/", "@")):
        _require(not _asks_above(agent, lines))
    chip = (agent == "claude" and "paste again to expand" in status
            # Codex uses cyan for both images and folded text.
            or agent == "codex" and "\x1b[38;5;6m" in raw[start] and bool(_CONTENT.search(field))
            or agent == "agy" and bool(_PASTE.fullmatch(field.lstrip(" ") if agy_streaming else field)))
    return _Input(rows, width - (4 if agent == "claude" else 3), chip, agy_streaming, media)


def agy_media(screen, *, override=False):
    """An explicit override can have an unfamiliar editor below the media row."""
    try:
        return _input("agy", screen, after_paste=True).media
    except _Unsafe:
        if override and not screen.scrolled:
            for line in screen.text.splitlines():
                if _AGY_TRAY.search(line):
                    count = _AGY_MEDIA.fullmatch(line.strip())
                    return int(count[1]) if count else None
            return 0
        return None


def composer(agent: str, screen: Screen) -> str | None:
    """Visible draft, empty field, or no positively identified composer."""
    try:
        return _input(agent, screen).value()
    except _Unsafe:
        return None


def claude_model_command(screen):
    """After holds('/model'), require Claude's own selected command beside the editor.
    A plain draft, a similarly named plugin or a transcript example cannot authorize Return.
    """
    rows = [s.rstrip() for s in screen.text.splitlines()]
    rules = [i for i, s in enumerate(rows) if _RULE.fullmatch(s) or _SESSION_RULE.fullmatch(s)]
    if len(rules) < 2:
        return False
    top, bottom = rules[-2:]
    if bottom + 1 < len(rows) and rows[bottom+1].startswith("  ❯ /"):
        start, end = bottom + 1, len(rows)
    else:
        # Only the list touching the upper rail can own Return.
        end = top
        while end and rows[end-1].startswith("    "):
            end -= 1
        if not end:
            return False
        start, end = end - 1, top
    selected = re.fullmatch(r"  ❯ /model  +(\S.*)", rows[start])
    if not selected:
        return False
    # Claude highlights the command in both the list and the editor. A
    # plain transcript example can have the very same words and indentation.
    raw = (screen.ansi or screen.text).splitlines()
    try:
        color = _ink(raw[start])[4][2]
        if not color or color != _ink(raw[top+1])[2][2]:
            return False
    except (_Unsafe, IndexError):
        return False
    column = selected.start(1)
    description = selected[1]
    other = False
    for row in rows[start+1:end]:
        if row.startswith(("    /", "    …")):
            other = True
        elif len(row) - len(row.lstrip(" ")) != column:
            return False
        elif not other:
            description += " " + row[column:]
    if description.endswith("…"):
        prefix = description[:-1].rstrip()
        return prefix.startswith("Switch model") and any(
            f"Switch model (currently {name})".startswith(prefix) for name, _ in engine.CLAUDE.values())
    return bool(re.fullmatch(r"Switch model \(currently " + engine.CLAUDE_NAME + r"\)", description))


def draft(agent, screen):
    """After a failed slash command the exact spelling can still be in
    the field. It is a draft even though it is unsafe to start a paste.
    The ordinary composer and startup/clear evidence remain stricter."""
    try:
        field = _input(agent, screen, after_paste=True)
        value = field.value()
        if field.media:
            return f"已附加 {field.media} 个文件" + ("\n" + value if value else "")
        return value
    except _Unsafe:
        return None


def _matches_chip(agent, value, text):
    if agent == "codex":
        match = _CONTENT.fullmatch(value)
        return bool(match and len(text) > 1000 and match[1] == str(len(text)))
    match = _PASTE.fullmatch(value)
    if not match:
        return False
    lines, chars = match.groups()
    if agent == "agy":
        # Antigravity consumes one final newline and counts the first row.
        text = text.removesuffix("\n")
        if lines:
            return lines == str(1 + text.count("\n")) and "\n" in text
        return chars == str(len(text)) and len(text) > 1000
    # Claude counts *extra* lines. For a single large line it shows only
    # the paste serial; the separate expand hint is mandatory in _input.
    if lines:
        return lines == str(text.count("\n")) and "\n" in text
    return chars is None and "\n" not in text and len(text.encode("utf-16-le")) > 2 * 800


def placeholder(value):
    # A user cannot consent to losing the contents of a collapsed paste
    # by echoing its visible serial number back to us.
    return bool(_CONTENT.search(value) or _PASTE.search(value))


def joined(agent, screen, old, addition):
    """Only the newly pasted suffix can have folded into a chip."""
    try:
        field = _input(agent, screen, after_paste=True)
    except _Unsafe:
        return False
    value = field.value()
    if field.chip or agent == "agy" and placeholder(value):
        return value.startswith(old) and _matches_chip(agent, value[len(old):], addition)
    return holds(agent, screen, old + addition)


def holds(agent: str, screen: Screen, text: str) -> bool:
    """Compare a verified field with the rendering of the proposed paste."""
    if not text or any(c != "\n" and unicodedata.category(c) in ("Cc", "Cs") for c in text):
        return False
    if len(text.encode()) > 16384:
        return False
    try:
        field = _input(agent, screen, after_paste=True)
    except _Unsafe:
        return False
    value = field.value()
    if not value:
        return False
    if field.chip:
        return _matches_chip(agent, value.lstrip(" ") if field.agy_streaming else value, text)
    if agent == "claude":
        text = unicodedata.normalize("NFC", text)
    if agent == "agy":
        text = text.removesuffix("\n")
        if field.agy_streaming:
            # Previously invisible spaces reappear in front of the paste.
            # Allow only surplus initial spaces. Keep the requested indent,
            # internal spaces and all visible characters in the comparison.
            seen = len(value) - len(value.lstrip(" "))
            wanted = len(text) - len(text.lstrip(" "))
            if seen > wanted:
                text = " " * (seen - wanted) + text
    # Only a plausible wrap can lose a boundary. Allow for the renderers'
    # right padding and for words and punctuation that move as a unit.
    pos = 0
    for i, row in enumerate(field.parts):
        if i + 1 < len(field.parts):
            if not row.strip(" ") and "\n" not in text[pos:pos+len(row)+1] and len(row) < field.width:
                return False
            row = row.rstrip(" ")
        if not text.startswith(row, pos):
            return False
        pos += len(row)
        if i + 1 == len(field.parts):
            return pos == len(text) or (agent != "claude" and not text[pos:].strip(" "))
        spaces = re.compile(" *").match(text, pos).end()
        if text.startswith("\n", spaces):
            pos = spaces + 1
        else:
            following = field.parts[i+1]
            indent = len(following) - len(following.lstrip(" "))
            left, right = row + text[pos:spaces], following[indent:]
            if (not _wraps(left, right, field.width - 5)
                    and _input_width(left) + _input_width(right.split(" ", 1)[0]) <= field.width - 5):
                return False
            pos = max(pos, spaces - indent)
    return False


def _editor_busy(agent, screen):
    """Keep the same control veto for an override and an incomplete redraw."""
    rows = [s.rstrip() for s in screen.text.split("\n")]
    rules = [i for i, s in enumerate(rows) if s.startswith("─") and (_RULE.fullmatch(s)
             or agent == "agy" and _AGY_RULE.fullmatch(s) or agent == "claude" and _SESSION_RULE.fullmatch(s))]
    if len(rules) < 2:
        return False
    top, bottom, foot = _rails(agent, rows, rules)
    if (top+1 >= bottom or foot >= len(rows) or not rows[top+1].startswith((_MARKER[agent], "»", "!"))
            or not all(not s or s.startswith("  ") for s in rows[top+2:bottom])):
        return False
    return (_takes_keys(agent, rows[foot:]) or _above_editor(agent, rows[:top])
            or agent == "agy" and _takes_keys(agent, [rows[bottom].strip("─ ")])
            or agent == "codex" and (rows[top+1][2:].startswith(("Viewing sub-agent", "Input disabled"))
                                    or any(_CODEX_QUERY.match(s) for s in screen.ansi.split("\n")[bottom+1:])))


def safe_to_paste(agent, screen):
    """An explicit override waives only recognition of the editor."""
    if screen.scrolled or screen.codex_side or elsewhere(agent, screen) or looks_open(agent, screen):
        return False
    if agent == "codex":
        # async_questions can crop away every control. Require the main
        # editor even for an override, before and after the paste.
        return draft(agent, screen) is not None
    tail = _input_tail(agent, screen.text)
    for row in tail[-14:]:
        s = re.sub(r"^[›❯>]\s*", "", row)
        if (_TRUST.match(s) or _SECRET_FIELD.match(s) or _DIALOG_HEAD.match(s)
                or _CARET.match(row) or re.search(
                    r"\b(?:password|pass(?:phrase|code)|private key|verification code|"
                    r"login|sign[- ]?in|payment|billing|trust (?:this|the))\b|"
                    r"密码|验证码|登录|信任|付款|支付", s, re.I)):
            return False
    return bool(tail)


def _cursor(screen):
    # Claude and other TUIs draw a reverse-video cell. A change in a
    # spinner, timestamp or line count alone says nothing about a paste.
    rows = screen.ansi.splitlines()
    marks = []
    for i, row in enumerate(rows):
        if "\x1b[7m" in row:
            marks.extend((i, j) for j, (_, reverse, _) in enumerate(_ink(row)) if reverse)
    return marks[0] if len(marks) == 1 else None


def paste_seen(agent, before, after, text):
    """Require new evidence in the same terminal before an override Enter."""
    if not safe_to_paste(agent, after):
        return False
    if agent == "codex":
        if not safe_to_paste(agent, before):
            return False
        old = draft(agent, before)
        if not old:
            return holds(agent, after, text)
        if draft(agent, after) == old:
            return False
        # As in screen_files.Editor, the separator after an attachment
        # may first become visible when the next piece arrives.
        return (joined(agent, after, old, text) or
                bool(re.search(r'\[Image #[1-9]\d*\]$|"/[^"]+"$', old)) and joined(agent, after, old + " ", text))
    # A completion must still be the exact command. An echo elsewhere
    # on screen must never turn a partial command into a selection.
    if text.startswith(("/", "@", "!")) and re.search(
            r"(?m)^ *(?:\S +)?[/…@]\S+  |^ *[›❯>]\s[/…@]|(?i:tab complete)|enter/tab insert", after.text):
        return holds(agent, after, text)
    # An override can use weaker evidence only for an unfamiliar field.
    # Attachments have their own check and do not necessarily insert text.
    if (not text.startswith(("📎 ", "[Image #")) and draft(agent, before) == ""
            and draft(agent, after) is not None):
        return holds(agent, after, text)
    def lower(view):
        rows = ansi_text.plain(view.ansi or view.text).rstrip().splitlines()
        return "\n".join(rows[len(rows)//2:])

    old, new = lower(before), lower(after)
    if old == new:
        return False
    if text.strip() and (text in new and new.count(text) > old.count(text)
                         or holds(agent, after, text) and not holds(agent, before, text)):
        return True
    try:
        cursor = _cursor(before)
    except _Unsafe:
        return False
    if cursor:
        y, x = cursor
        a, b = before.text.splitlines(), after.text.splitlines()
        return (y < min(len(a), len(b)) and y >= len(a)//2 and a[y][:x] == b[y][:x]
                and a[y][x:x+1] != b[y][x:x+1])
    return False


def clear(agent: str, screen: Screen) -> bool:
    """Positive evidence for retiring an answer. Silence is not evidence."""
    if agent not in _WORK or screen.scrolled:
        return False
    try:
        rows = _lines(screen, editor=True)
    except _Unsafe:
        return False
    if (agent == "codex" and _folded(rows)) or _asks_above(agent, rows):
        return False
    try:
        _read_input(agent, screen, rows, False)
        return not away(agent, screen)
    except _Unsafe:
        return bool(_WORK[agent].fullmatch(rows[-1].strip())) and not _dialog_controls(agent, rows)


def _input_tail(agent, text):
    """Limit both the backwards scan and its editor lookbehind to the current turn."""
    rows = _without_news(agent, text.splitlines())
    if agent == "claude" and "⏺ main" in text:
        bottom = next((i for i in range(len(rows)-1, -1, -1) if _RULE.fullmatch(rows[i])), None)
        if bottom is not None and (first := _claude_main(rows[bottom:])):
            rows = rows[:bottom+first]
    tail = []
    for index in range(len(rows) - 1, -1, -1):
        plain = rows[index].strip()
        s = plain.strip(" │┃║\t")
        if not s:
            continue
        if _RESULT.match(plain) or (agent == "codex" and _CODEX_RESULT.match(plain)):
            break
        # Both feedback surveys pass typing through. Require the rating
        # shortcuts as well as the title. Keep any newer controls below it.
        if (agent in _SURVEY_TITLE and plain.startswith(_SURVEY_TITLE[agent])
                and tail and _RATING_KEYS.fullmatch(tail[-1])):
            tail.pop()
            break
        if agent == "agy" and s.lower() in _AGY_HEADINGS:
            # A completed tool call can leave the heading in the transcript.
            # Check physical adjacency before discarding blank rows.
            if index + 1 == len(rows) or not _RULE.fullmatch(rows[index+1].rstrip()):
                continue
        tail.append(s)
    tail.reverse()
    return tail


def _asks_above(agent, rows):
    """A box right above Antigravity's editor that is no announcement."""
    if agent != "agy":
        return False
    rows = _without_news(agent, rows)
    end = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].strip().lower().startswith("┃ esc to ")), None)
    return end is not None and end + 2 < len(rows) and bool(
        _RULE.fullmatch(rows[end+1].strip()) and re.match(r">(?:\s|$)", rows[end+2]))


def looks_open(agent: str, screen: Screen, *, cleared=None) -> bool:
    """Detect who owns input independently of parseability and Herdr status.

    A later ordinary composer supersedes transcript examples. A Codex tip
    that passes typing through to the composer does not own input either.
    Keep this guard useful even for an incomplete or scrolled frame.
    """
    if agent not in _MARKER:
        return False
    if page(agent, screen):
        return True
    if agent == "claude" and engine.claude_backdrop(screen.text.rstrip().splitlines(), screen.ansi) is not None:
        return True
    if agent == "codex" and _folded([s.rstrip() for s in screen.text.splitlines()]):
        return True
    if cleared is None:
        cleared = clear(agent, screen)
    if cleared:
        return False
    if _asks_above(agent, screen.text.splitlines()):
        return True
    if re.search(r"(?m)^(?:[›❯>]\s[!/@]|!\s)", screen.text):
        # The worker checks this guard *before* holds(). An exact command
        # completion belongs to the pasted field, not a separate request.
        try:
            if _input(agent, screen, after_paste=True).value().startswith(("!", "/", "@")):
                return False
        except _Unsafe:
            pass
    if _editor_busy(agent, screen) or away(agent, screen):
        return True
    tail = _input_tail(agent, screen.text)
    # A failed recognition with the input rails still on screen may be a
    # picker or an editor during repaint. Never fall back to its chevron.
    if (screen.scrolled or not screen.text.strip() or
            any(re.search(r"Showing detailed transcript|! for shell mode|Shell mode\b|"
                          r"activated bash mode|reverse-i-search|Filter history…|"
                          r"/ for commands +shift\+tab|^!(?:\s|$)", s, re.I) for s in tail[-10:])):
        return True
    if any(re.match(r"^[›❯>] *(?:/|@|!)", s) for s in tail[-7:]):
        return True
    if (tail and tail[0].startswith(_MARKER[agent]) and
            any(_RULE.fullmatch(row) for row in tail[1:]) and "\x1b[38;" in screen.ansi):
        return True
    for i in range(len(tail) - 1, -1, -1):
        s = tail[i]
        if i == len(tail) - 1 and _SHORTCUTS.match(s):
            # The composer may have no visible input row during a survey.
            # Preserve explicit cancel controls, including the agents badge.
            return bool(_HOLDS_INPUT.search(s))
        if agent == "agy":
            if s.lower() in _AGY_HEADINGS:
                return True
            if s == "Requesting permission for:" or s.lower() in (
                    "shift+tab to auto-approve file edits", "ctrl+g edit/expand command", "f full diff"):
                return True
        if agent == "codex" and _CODEX_TIP.fullmatch(s):
            continue
        if _CARET.match(s):
            return True
        if re.match(r"^[❯›>](?:\s|$)", s):
            # An editor with a missing footer can look like the chat input.
            if _HOLDS_INPUT.search(s) or i and _SECRET_FIELD.match(tail[i - 1]):
                return True
            framed = (0 < i < len(tail)-1 and _RULE.fullmatch(tail[i-1])
                      and tail[i+1] == tail[i-1])
            if not framed and any(_DIALOG_HEAD.match(row) or _HOLDS_INPUT.search(row)
                                  or _SECRET_FIELD.match(row) for row in tail[:i]
                                  if not (agent == "agy" and row.lower() in _AGY_HEADINGS)):
                return True
            if (s.startswith(_MARKER[agent]) and "\x1b[38;" in screen.ansi
                    and any(_RULE.fullmatch(row) for row in tail[max(0, i-1):])):
                return True
            return False
        if (_HOLDS_INPUT.search(s) or _TRUST.match(s) or _DIALOG_HEAD.match(s)
                or _OVERLAY.fullmatch(s) or _SECRET_FIELD.match(s)):
            return True
    return False


# Below a running step stands only which key does what.
_KEY_ROW = re.compile(r"\((?:(?:ctrl|alt|shift)\+\w+|esc|tab)(?: (?:ctrl|alt)\+\w)? to [\w ]+\)")


# Antigravity's own progress line: “⣷ 1/4 steps · Running command... 9s”. Its list follows below.
_AGY_AT_WORK = re.compile(r"[⠁-⣿] (?:✓ )?(?:\d+/\d+ steps? · )?(\S.*)")
_AGY_WORDS = {"generating": "正在生成", "working": "正在处理", "thinking": "正在思考", "loading": "正在载入",
              "running command": "正在运行命令", "managing tasks": "正在查看后台任务", "scheduling": "正在等定时器"}


_AGY_BELOW = re.compile(r"\s*(?:⎿\s*)?[✓●○◌◐✗✘⊘–-] |\s*[└⎿] Tip: |\s*[↑↓…] *\d+ more")


def _agy_time(text):
    return " ".join(n + {"h": " 小时", "m": " 分", "s": " 秒"}[unit] for n, unit in re.findall(r"(\d+)([hms])", text))


def _agy_at_work(lines):
    for line in reversed(lines):
        # Below it stand only the list and a tip.
        if not line.strip() or _RAIL.fullmatch(line.strip()) or _AGY_BELOW.match(line):
            continue
        if not (found := _AGY_AT_WORK.fullmatch(line.strip())):
            return None
        words, dots, since = re.fullmatch(r"(.*?)(\.\.\.|…)?(?: ((?:\d+[hms] ?)+))?", found[1]).groups()
        # Anything else is the headline of what it is thinking about.
        words = _AGY_WORDS.get(words.lower()) or words + ("…" if dots else "")
        return " ".join(filter(None, (words, since and _agy_time(since))))


def live_lines(agent: str, screen: Screen) -> list[str]:
    if agent not in ("codex", "claude", "agy"):
        return []
    try:
        lines = _lines(screen)
        if looks_open(agent, screen) or parse(agent, screen) is not None:
            return []
        # Remove the entire composer, including wrapped drafts and hints.
        for i in range(len(lines) - 1, -1, -1):
            if re.match(r"^(?:[›❯>](?: |$)|type (?:a |your )?(?:message|prompt|answer))",
                        lines[i].strip(" │┃║"), re.I):
                lines = lines[:i]
                break
        if agent == "agy" and (now := _agy_at_work(lines[-24:])):
            return _public(now).splitlines()[-1:]
        result = []
        for line in lines:
            s = line.strip(" │┃║").removeprefix("⎿").strip()
            if not s or _RAIL.fullmatch(s) or re.match(r"^[─━═╭┌╔╰└╚├┤┼]", s) or _KEY_ROW.fullmatch(s):
                continue
            if _SPINNER.search(s) or _COMPOSER.search(s):
                continue
            if re.match(r'^\{"(?:type|role)" *: *"(?:system|developer|reasoning|response_item)"', s):
                return []
            result.append(s)
        return _public("\n".join(result)).splitlines()[-3:]
    except _Unsafe:
        return []
