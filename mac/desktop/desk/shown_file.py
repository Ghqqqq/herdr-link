"""Open or copy one existing file from the focused pane's visible screen."""
from itertools import islice, product
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
BRIDGE = ROOT / "bridge"
if not BRIDGE.is_dir() and ROOT.parent.name == "desktop":
    BRIDGE = ROOT.parents[1] / "bridge"
sys.path[:0] = [str(ROOT), str(BRIDGE)]

import ansi_text
import runtime

# Only known document types go to their default app. Unknown types, scripts
# and executable files are selected in Finder instead.
DOCUMENTS = set("""
    txt md markdown rst rtf html htm css pdf csv tsv json jsonl yaml yml toml xml log
    c cpp h hpp go rs diff patch
    doc docx xls xlsx ppt pptx pages numbers key odt ods odp epub
    png jpg jpeg gif webp heic tif tiff bmp svg avif icns ico
    mp3 m4a wav aiff flac mp4 m4v mov avi mkv webm
""".split())
BUNDLES = {"app", "workflow", "pkg", "mpkg", "scptd", "sparsebundle", "bundle"}
ERRORS = ("Could not open file", "File not found", "File too large", "No preview available", "Permission denied")
WORD = re.compile(r"""[^\s`'"“”‘’<>()\[\]{}，。：；、！？（）【】《》│]+""")
LOCATION = re.compile(r":\d+(?::\d+)?$")


def _existing(text, cwd):
    try:
        if text.startswith("file:"):
            url = urlsplit(text)
            if url.netloc not in ("", "localhost") or not url.path.startswith("/"):
                return None
            text = unquote(url.path)
        if text.startswith("~/"):
            text = os.path.expanduser(text)
        path = os.path.join(cwd, text)
        mode = os.stat(path).st_mode
        if stat.S_ISREG(mode):
            return Path(path).resolve(strict=True)
        if stat.S_ISDIR(mode):
            target = Path(path).resolve(strict=True)
            if target.suffix[1:].lower() in BUNDLES:
                return target
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _wrapped(parts):
    # A wrap can swallow a space or split a word.
    if parts:
        for gaps in product(("", " "), repeat=len(parts)-1):
            yield parts[0] + "".join(gap + part for gap, part in zip(gaps, parts[1:]))


def _line(line, seam=0):
    """Word boundaries delimit candidates, spaces inside them are literal."""
    words = list(WORD.finditer(line))
    for start in words:
        if seam and start.start() >= seam:
            break
        for end in reversed(words):
            if end.end() <= max(seam, start.start()):
                break
            text = line[start.start():end.end()].rstrip(".,;!?")
            if start != end and end != words[-1] and "/" not in text and "." not in end[0].rstrip("."):
                continue
            if text:
                text = LOCATION.sub("", text)
                yield text
                # Chinese prose often runs right up to an absolute path.
                if "/" in text and re.match(r"^[^/]*[一-鿿]/", text):
                    yield text[text.index("/"):]


def _paths(rows):
    for i in reversed(range(len(rows))):
        for j, line in enumerate(rows[i]):
            if not line:
                continue
            if i and j < len(rows[i-1]) and (before := rows[i-1][j]):
                for gap in ("", " "):
                    yield from _line(before + gap + line, len(before))
            yield from _line(line)


def _preview(panel, title):
    """A full path view, or the name and directory of a failed preview."""
    for i, line in enumerate(panel):
        if line == "File path" and i+2 < len(panel) and not panel[i+1]:
            start, names = i+2, []
        elif line.startswith(("in /", "in ~/")) and i:
            # The error gives the complete name, even if the tab was clipped.
            first = i
            while first > 1 and panel[first-1]:
                first -= 1
            names = panel[first:i] or [title]
            if names != [title] and not any(row.startswith(ERRORS) for row in panel[1:first]):
                continue
            panel[i] = line[3:]
            start = i
        else:
            continue
        end = start
        while end < len(panel) and panel[end]:
            end += 1
        folders = _wrapped(panel[start:end])
        if not names:
            return folders
        return (os.path.join(folder, name) for folder in folders for name in _wrapped(names))
    return None


def find(rows, cwd):
    """The open Codex tab takes precedence over paths quoted in the answer."""
    cwd = os.fspath(cwd)
    rows = rows.splitlines() if isinstance(rows, str) else list(rows)
    if not rows:
        return None
    screen = [[part.strip() for part in ansi_text.plain(row).split("│")] for row in rows]
    for j, header in enumerate(rows[0].split("│")):
        tabs = header.split("×")[:-1]
        if not tabs:
            continue
        title = next((ansi_text.plain(tab).strip() for tab in tabs
                      if len(tabs) == 1 or re.search(r"\x1b\[(?:1|7)[;m]", tab)), "")
        side = -1 if j and j == len(screen[0])-1 else j
        panel = [row[side] if j < len(row) else "" for row in screen]
        preview = _preview(panel, title)
        if preview is not None:
            # Bound the guesses even if a whole screen looks like one long name.
            for text in islice(preview, 512):
                if path := _existing(text, cwd):
                    return path
            return None
        # On a successful preview only the selected tab gives the name.
        if title:
            for text in _paths(screen):
                if text.endswith("/" + title) and (path := _existing(text, cwd)):
                    return path
            if path := _existing(title, cwd):
                return path
    tried = set()
    for text in _paths(screen):
        if text not in tried:
            tried.add(text)
            if path := _existing(text, cwd):
                return path
    return None


def _focused():
    pane = runtime.current(runtime.api("session.snapshot")["snapshot"])
    if not pane or not pane.get("terminal_id") or runtime.home(pane):
        return None
    pid, terminal = pane["pane_id"], pane["terminal_id"]
    frame = runtime.api("pane.read", pane_id=pid, source="visible", format="ansi")["read"]
    if (frame.get("pane_id", pid) != pid or frame.get("terminal_id", terminal) != terminal
            or frame.get("source", "visible") != "visible"):
        return None
    return find(frame["text"].splitlines(), runtime.project(pane))


def main(action):
    try:
        path = _focused()
        if not path:
            notice = "这里没有看到文件"
        elif action == "copy":
            subprocess.run(["/usr/bin/pbcopy"], input=str(path).encode(), check=True, timeout=3,
                           env={"LANG": "en_US.UTF-8"})
            notice = "已拷贝路径"
        elif action == "open":
            reveal = (path.suffix[1:].lower() not in DOCUMENTS
                      or path.stat().st_mode & 0o111 or os.access(path, os.X_OK))
            args = ["/usr/bin/open", "-R"] if reveal else ["/usr/bin/open"]
            subprocess.run([*args, str(path)], check=True, timeout=5)
            notice = ("已在访达中显示 " if reveal else "已打开 ") + runtime.clean(path.name)
        else:
            raise ValueError("action")
    except (OSError, subprocess.SubprocessError, runtime.DeskError, ValueError, KeyError):
        notice = "没能拷贝路径" if action == "copy" else "没能打开文件"
    runtime.api("notification.show", title="Herdr", body=notice)


if __name__ == "__main__":
    main(sys.argv[1])
