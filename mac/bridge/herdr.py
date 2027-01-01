"""Herdr 0.9.5, one request per socket except the dedicated subscription."""
import asyncio
from contextlib import ExitStack, nullcontext
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import termios
import time
from weakref import WeakValueDictionary

import ansi_text
import arbiter
import codex_sessions
import prompts
from ledger import elapsed
from wire import AGENTS, TERMINAL, Reject, encode, require

HOME = Path.home()
SOCKET = os.getenv("HERDR_SOCKET_PATH") or str(HOME / ".config/herdr/herdr.sock")
BINARY = os.getenv("HERDR_BIN") or "/opt/homebrew/bin/herdr"
CODEX = os.getenv("HERDR_LINK_CODEX") or "/opt/homebrew/bin/codex"
HOME_PANE = os.getenv("HERDR_LINK_HOME_PANE")
LIMIT = 8 * 1024 * 1024
ALIASES = {"antigravity-cli": "agy", "antigravity_cli": "agy",
           "antigravity": "agy", "claude-code": "claude"}
CONTROL = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[ -/]*[@-~])"
                     r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
SUBSCRIPTIONS = [
    "pane.created", "pane.closed", "pane.updated", "pane.moved", "pane.exited",
    "pane.agent_detected", "tab.created", "tab.closed", "tab.renamed", "tab.moved",
    "workspace.created", "workspace.updated", "workspace.metadata_updated", "workspace.renamed",
    "workspace.moved", "workspace.reordered", "workspace.closed",
]


class ApiError(Exception):
    pass


class ProtocolError(OSError):
    def __init__(self, stage, field):
        self.stage, self.field = stage, field


class ReadChanged(Reject):
    def __init__(self, field, code="unavailable"):
        super().__init__(code)
        self.field = field


class Panes(dict):
    version = None


def request(method, params):
    return encode(dict(id="link", method=method, params=params)) + b"\n"


def unpack(raw):
    if not raw.endswith(b"\n"):
        raise OSError()
    try:
        message = json.loads(raw)
    except (ValueError, RecursionError):
        raise ProtocolError("response", "result") from None
    if isinstance(message, dict) and isinstance(message.get("error"), dict) and message["error"]:
        raise ApiError(message["error"].get("code"))
    if not isinstance(message, dict) or not isinstance(message.get("result"), dict):
        raise ProtocolError("response", "result")
    return message["result"]


def api(method, *, before_send=None, guard=None, timeout=2.5, **params):
    raw = request(method, params)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10 if method == "agent.start" else timeout)
        sock.connect(SOCKET)
        with guard() if guard else nullcontext():
            if before_send:
                before_send()
            sock.sendall(raw)
        with sock.makefile("rb") as stream:
            return unpack(stream.readline(LIMIT))


async def subscribe(ids):
    subs = [dict(type=name) for name in SUBSCRIPTIONS]
    subs.extend(dict(type="pane.agent_status_changed", pane_id=pid) for pid in sorted(ids))
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(SOCKET, limit=LIMIT), 2)
    try:
        writer.write(request("events.subscribe", dict(subscriptions=subs)))
        await writer.drain()
        try:
            response = unpack(await asyncio.wait_for(reader.readline(), 2))
        except ApiError as exc:
            if exc.args and exc.args[0] == "pane_not_found":
                raise
            raise ProtocolError("events", "events.subscribe") from None
        except ProtocolError:
            raise ProtocolError("events", "result") from None
        if response.get("type") != "subscription_started":
            raise ProtocolError("events", "type")
        reader.herdr_version = response.get("version")
        return reader, writer
    except BaseException:
        writer.close()
        raise


def _shown(p, kind, look):
    if p["kind"] == kind and (sid := look()):
        ref = session_ref(p) or dict(source=_RESUME[kind][1], agent=kind)
        p["agent_session"] = dict(ref, kind="id", value=sid)
        p["shown"] = True
        _seen.pop(_process_key(p), None)


def _has_codex_state(tid):
    if tid in codex_sessions._claims:
        return True
    with codex_sessions._lock:
        return any(key[0] == tid for key in codex_sessions._windows)


def snapshot(timeout=2.5, previous=None, *, target=None):
    try:
        result = api("session.snapshot", timeout=timeout)
    except (ApiError, ProtocolError):
        raise ProtocolError("sessions", "session.snapshot") from None
    try:
        obj = result["snapshot"]
        panes = _panes(obj)
        panes.version = obj.get("version") or result.get("version")
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        field = exc.args[0] if isinstance(exc, KeyError) and exc.args else "snapshot"
        raise ProtocolError("sessions", field if field in ("pane_id", "terminal_id", "panes") else "snapshot") from None
    # A new occupant can start inside the two-second display cache.
    for key in list(_seen):
        p = panes.get(key[0])
        if not p or _process_key(p) != key or p["agent_session"]:
            _seen.pop(key, None)
    checks = shown.copy()
    if target is not None and previous is None and not _has_codex_state(target):
        direct = panes.get(target)
        if direct is None:
            return {}
        ref = session_ref(direct)
        if check := checks.pop(target, None):
            _shown(direct, *check)
        # After /resume the process can disagree with Herdr's last id.
        if not direct["launch_pending"] and (direct["kind"] == "shell" or ref and direct["agent_session"] == ref):
            if direct["kind"] == "codex":
                # A provider retry still needs repair()'s competing-title veto.
                def title(p):
                    return codex_sessions.caption(p.get("terminal_title_stripped") or p.get("terminal_title"))

                name = title(direct)
                if any(p is not direct and p["kind"] == "codex" and title(p) == name for p in panes.values()):
                    direct["codex_competing"] = True
            return {target: direct}
    for tid, check in checks.items():
        if p := panes.get(tid):
            _shown(p, *check)
    for p in panes.values():
        if p["kind"] in _RESUME and not p["agent_session"]:
            p["argv_group"], p["argv_session"] = _resumed(p)
            p["agent_session"] = p["argv_session"]
    # Reserve every authoritative id (including argv) before trying titles.
    codex_sessions.repair(panes, _codex_screen)
    if previous is not None:
        for tid, p in panes.items():
            old = previous.get(tid)
            if old and old.get("provisional") and "argv_group" in old and p["agent_session"]:
                # A direct Herdr id skips the argv lookup. Never migrate a
                # phone key on the strength of a cached process group.
                try:
                    p["argv_group"] = foreground(p)
                except (OSError, ValueError, KeyError, ApiError, Reject):
                    p["argv_group"] = None
            if p["kind"] != "shell" and p["agent_status"] == "working" and not p["launch_pending"]:
                group = p.get("argv_group") or p.get("foreground_process_group_id")
                if (not group and old and identity(old) == identity(p)
                        and all(old[k] == p[k] for k in ("agent_name", "sequence", "completion_seq"))):
                    group = old.get("run_group")
                if not group and "argv_group" not in p:
                    # Some Herdr versions omit the group. Pin it once when
                    # the turn appears, before its card can acquire a Stop.
                    try:
                        group = foreground(p)
                    except (OSError, ValueError, KeyError, ApiError, Reject):
                        pass
                p["run_group"] = group
    return panes


# Codex and Antigravity name their conversation with the first message. One that goes on
# with an old conversation has it in its own arguments from the start.
_RESUME = {"codex": ("resume", "herdr:codex"), "agy": ("--conversation", "herdr:antigravity_cli")}
_seen = {}
# What the process of a terminal itself says it shows: terminal -> (kind, a quick look).
# Herdr's own record follows only with the next message after /clear or /resume.
shown = {}


def _process_key(p):
    return p["terminal_id"], p["pane_id"], p["kind"], p["agent_name"]


def _resumed(p, info=None):
    key = _process_key(p)
    if info is None:
        at, group, ref = _seen.get(key, (0, None, None))
        if at and time.monotonic() - at < 2 and p.get("foreground_process_group_id") in (None, group):
            return group, ref
        try:
            info = process(p)
        except (OSError, ValueError, KeyError, ApiError, Reject):
            return group, ref
    group = info.get("foreground_process_group_id")
    if shell_foreground(info):
        _seen.pop(key, None)
        return None, None
    ref = None
    word, source = _RESUME[p["kind"]]
    for proc in info.get("foreground_processes") or ():
        argv = proc.get("argv") or []
        if not all(isinstance(a, str) for a in argv):
            continue
        at = 1 if len(argv) > 1 and Path(argv[0]).name in ("node", "bun") else 0
        if not argv or Path(argv[at]).name.removesuffix(".js") != p["kind"]:
            continue
        rest = [part for a in argv[at+1:] for part in (a.split("=", 1) if a.startswith(word + "=") else [a])]
        value = rest[rest.index(word) + 1] if word in rest[:-1] else ""
        if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):
            ref = dict(source=source, agent=p["kind"], kind="id", value=value)
        break
    if len(_seen) > 500:
        _seen.clear()
    _seen[key] = time.monotonic(), group, ref
    return group, ref


def _live(p, agent, tokens, tid):
    if (p.get("agent") or p.get("launch_pending") or agent.get("agent") or agent.get("launch_pending")
            or tokens.get("hd_live") != "1" or tokens.get("hd_live_own") != tid):
        return False
    if "hd_live_at" not in tokens:
        if (p.get("terminal_title_stripped") or p.get("terminal_title")) != "Fugato Live":
            return False
        try:
            installed = (Path(SOCKET).parent / "desk/live.py").stat().st_ctime
            return os.stat(SOCKET).st_birthtime < installed and 0 <= time.time()-installed < 86400
        except OSError:
            return False
    stamp = tokens["hd_live_at"]
    return isinstance(stamp, str) and bool(re.fullmatch("[0-9]{1,12}", stamp)) and 0 <= int(time.time())-int(stamp) < 75


def _panes(obj):
    agents = {a["pane_id"]: a for a in obj.get("agents", [])}
    tabs = {t["tab_id"]: t.get("label") for t in obj.get("tabs", [])}
    rects = {p["pane_id"]: p["rect"] for layout in obj.get("layouts", [])
             for p in layout.get("panes", [])}
    panes = Panes()
    if not isinstance(obj["panes"], list):
        raise ProtocolError("sessions", "panes")
    ids = set()
    for p in obj["panes"]:
        tid = p.get("terminal_id")
        if not isinstance(tid, str) or not TERMINAL.fullmatch(tid):
            raise ProtocolError("sessions", "terminal_id")
        if not isinstance(p.get("pane_id"), str) or not p["pane_id"] or p["pane_id"] in ids:
            raise ProtocolError("sessions", "pane_id")
        ids.add(p["pane_id"])
        tokens = p.get("tokens") or {}
        if tokens.get("hd_home") == "1" or _live(p, agents.get(p.get("pane_id"), {}), tokens, tid):
            continue
        if p.get("label") == "Herdr · 首页" or (HOME_PANE and p["pane_id"] == HOME_PANE):
            continue
        pid = p["pane_id"]
        agent = agents.get(pid, {})
        if agent.get("terminal_id", tid) != tid:
            raise ProtocolError("sessions", "terminal_id")
        raw = (p.get("agent") or agent.get("agent") or "").lower()
        name = ALIASES.get(raw, raw)
        p["kind"] = name if name in AGENTS else "shell"
        p["unsupported"] = bool(raw and name not in AGENTS)
        p["agent_status"] = agent.get("agent_status", p.get("agent_status", "unknown"))
        p["launch_pending"] = agent.get("launch_pending", p.get("launch_pending", False))
        p["agent_session"] = agent.get("agent_session") or p.get("agent_session")
        p["sequence"] = agent.get("state_change_seq", p.get("state_change_seq"))
        p["agent_name"] = agent.get("name")
        if agent.get("foreground_process_group_id"):
            p["foreground_process_group_id"] = agent["foreground_process_group_id"]
        p["completion_seq"] = agent.get("completion_seq", p.get("completion_seq"))
        p["rect"] = rects.get(pid, {})
        tab = tabs.get(p.get("tab_id")) or ""
        if tab.isdigit() or tab in AGENTS.values():
            tab = ""
        p["user_title"] = p.get("label") or tab
        cwd = p.get("foreground_cwd") or p.get("cwd") or str(HOME)
        p["project"] = os.path.normpath(cwd) if cwd.startswith("/") else str(HOME)
        if tid in panes:
            raise ProtocolError("sessions", "terminal_id")
        panes[tid] = p
    return panes


def resolve(tid):
    p = snapshot(target=tid).get(tid)
    if p is None:
        raise Reject("gone")
    return p


def launch_location(ref, *, desktop=False):
    obj = api("session.snapshot")["snapshot"]
    previous = {p.get(k) for p in obj["panes"] for k in ("terminal_id", "pane_id")}
    if desktop:
        return None, previous
    if ref is None:
        workspace = obj.get("focused_workspace_id")
        require(isinstance(workspace, str) and workspace, "gone")
        return dict(workspace_id=workspace, project=str(HOME)), previous
    p = _panes(obj).get(ref)
    require(p, "gone")
    return p, previous


def identity(p):
    # Answers and stops carry no card key. Include an unresolved Codex
    # window in their identity, without inventing a session for the feed.
    window = (p["codex_pending"], p.get("argv_group")) if p.get("codex_pending") else p["unsupported"]
    return (p["pane_id"], p["kind"], p.get("agent_session"), window)


def recipient(p):
    if p.get("codex_pending"):
        return arbiter.digest((p["terminal_id"], identity(p)))
    ref = p.get("agent_session") or {}
    if not isinstance(ref, dict):
        ref = {}
    return arbiter.digest((p["terminal_id"], p["pane_id"], p["kind"], p["unsupported"],
                           ref.get("kind"), ref.get("value")))


def session_ref(p):
    """Check the reference shape only. The feed owns file resolution and trust."""
    agent = p["kind"]
    ref = p.get("agent_session")
    if (agent == "shell" or not isinstance(ref, dict) or ref.get("agent", agent) != agent
            or ALIASES.get(name := str(ref.get("source", "herdr:" + agent)).removeprefix("herdr:"), name) != agent):
        return None
    value = ref.get("value")
    if not isinstance(value, str):
        return None
    if ref.get("kind") == "id" and re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", value):
        return ref
    if (ref.get("kind") == "path" and value.startswith(("/", "~/")) and Path(value).name
            and ".." not in Path(value).parts and "\0" not in value):
        return ref
    return None


def changed_agent(p):
    # Herdr also knows programs that Link has never supported. Only a
    # reference to one of our assistants contradicts an unrecognized name.
    ref = p.get("agent_session")
    if not p.get("unsupported") or p.get("launch_pending") or not isinstance(ref, dict):
        return False
    for name in (ref.get("agent"), ref.get("source")):
        if isinstance(name, str):
            key = name.lower().removeprefix("herdr:")
            if ALIASES.get(key, key) in ("claude", "codex", "agy"):
                return True
    return False


def state(p):
    if p["launch_pending"]:
        return "working"
    if p["kind"] == "shell":
        return "shell"
    value = p["agent_status"]
    if value == "blocked":
        return "needs_you"
    if value == "done" and p.get("newborn"):
        return "idle"
    if value in ("working", "done", "stopped"):
        return value
    if value == "idle" and p["completion_seq"] is not None and not p.get("newborn"):
        return "done"
    return "idle"


def read(p, source, lines, *, timeout=2.5):
    # ANSI is passive even for alternate-screen programs. Derive plain text from
    # the same frame so the parser never compares two different screens.
    try:
        obj = api("pane.read", pane_id=p["pane_id"], source=source, timeout=timeout,
                  format="ansi", lines=lines).get("read")
    except ProtocolError:
        raise ReadChanged("result") from None
    except ApiError as exc:
        if exc.args and exc.args[0] in ("method_not_found", "invalid_params", -32601, -32602):
            raise ReadChanged("pane.read") from None
        raise
    if not isinstance(obj, dict):
        raise ReadChanged("read")
    for key, value in (("pane_id", p["pane_id"]), ("source", source), ("format", "ansi")):
        if obj.get(key, value if key != "format" else None) != value:
            raise ReadChanged(key)
    if not isinstance(obj.get("text"), str):
        raise ReadChanged("text")
    return obj


def _codex_screen(p):
    # A tie is not worth waiting behind an action, or reading old scrollback.
    if (p.get("scroll") or {}).get("offset_from_bottom"):
        return ""
    try:
        with arbiter.record(p["terminal_id"], background=True):
            frame = read(p, "visible", 120, timeout=.05)
        if not frame.get("truncated"):
            ansi, _ = prompts.undock(frame["text"], "codex")
            return plain(prompts.unfill(ansi))
    except (OSError, ApiError, Reject, KeyError, ValueError):
        pass
    return ""


def parser_text(s):
    # The dialog recognizer compares this reading with the original ANSI.
    return CONTROL.sub("", s.replace("\r\n", "\n").replace("\r", "\n"))


def plain(s):
    return ansi_text.plain(s.replace("\r\n", "\n").replace("\r", "\n"))


SECRET = re.compile(
    r"\b(?:sk-[\w-]{16,}|ghp_\w{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}"
    r"|xox[a-z]-[\w-]+)", re.ASCII
)
PRIVATE = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)", re.S)


def display(s, *, path=False):
    s = plain(s)
    if path and (s == str(HOME) or s.startswith(str(HOME) + "/")):
        s = "~" + s[len(str(HOME)):]
    return SECRET.sub("[已隐藏]", PRIVATE.sub("[已隐藏]", s))


# Characters nobody sees, or that turn the order of the text around them.
_UNSEEN = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f"
                     "\u2800\u3164\ufeff\uffa0\U000e0000-\U000e007f]")
_JOINED = re.compile("(?<=[\u2190-\u2bff\ufe0f\U0001f000-\U0001faff])\u200d")  # the parts of one emoji


def reveal(prompt):
    """What a person approves has to be what stands on the phone. Only there,
    in an ordinary answer or a plan such characters are part of the language."""
    if prompt.get("kind") != "approval":
        return prompt

    def show(value):
        if isinstance(value, str) and _UNSEEN.search(value):
            parts = _JOINED.split(value)
            return "\u200d".join(_UNSEEN.sub(lambda m: f"⟨U+{ord(m[0]):04X}⟩", part) for part in parts)
        return value

    fields = ("title", "detail", "note", "warning", "diff")
    seen = {k: show(prompt[k]) for k in fields if k in prompt}
    options = [{**o, **{k: show(o[k]) for k in ("label", "hint") if k in o}} for o in prompt.get("options", ())]
    if options == list(prompt.get("options", ())) and all(prompt[k] == v for k, v in seen.items()):
        return prompt
    said = "这里有看不见或会改变文字顺序的字符，已用 ⟨U+…⟩ 标出。"
    return {**prompt, **seen, "options": options, "warning": "\n".join(filter(None, (said, seen.get("warning"))))}


def screen_lines(view):
    """A short, passive drawer preview. Clean *before* taking the tail
    so cutting through a private key cannot undo the redaction."""
    text = display(getattr(view, "panel", "") or view.ansi or view.text)
    lines = []
    for raw in text.splitlines():
        row = raw.strip(" │┃║\t")
        if not row or re.fullmatch(r"[─━╌┄┈═▔-]{6,}", row):
            continue
        if re.match(r'^\{\s*"(?:type|role)"\s*:\s*"(?:system|developer|reasoning|response_item)"', row):
            return []
        if re.search(r"(?:password|passphrase|密码|验证码)\s*[:：]", row, re.I):
            row = "[已隐藏]"
        lines.append(row[:512])
    return lines[-14:]


def page_lines(kind, view):
    """The same for a page that only tells something. It is read from its beginning."""
    rows = display(view.ansi or view.text).splitlines()
    if kind == "agy":  # the line below the editor names the account
        rows = rows[:-1]
    return [row[:512] for row in prompts.page_lines(kind, rows)][:14]


def project_labels(p):
    folder = display(p["project"], path=True)
    return dict(folder=Path(folder).name[:58], path=folder if len(folder) <= 200 else "…" + folder[-199:])


def codex_present():
    try:
        return Path(CODEX).resolve(strict=True).is_file()
    except (OSError, ValueError):
        return False


def codex_flags():
    """Separate flag checks cached by executable identity."""
    try:
        path = Path(CODEX).resolve(strict=True)
        st = path.stat()
        return set(_codex_flags(str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size))
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()


@lru_cache(maxsize=4)
def _codex_flags(path, device, inode, modified, size):
    result = subprocess.run([path, "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=3,
                            env=dict(PATH=os.defpath + ":/opt/homebrew/bin", HOME=str(HOME)))
    if getattr(result, "returncode", 0) != 0:
        return frozenset()
    text = parser_text(result.stdout.decode("utf-8", "replace"))
    return frozenset(flag for flag in ("--no-daemon", "--remote", "--listen")
                     if re.search(rf"^[ \t]*(?:-[a-zA-Z0-9],[ \t]*)?{re.escape(flag)}(?=$|[ \t=,]|\[=)", text, re.M))


def codex_switches():
    """Codex 0.180 leaves its work to one server for all terminals. Then its hook
    runs there, doesn't know the pane, and Herdr never learns which conversation
    it is. Older versions have no such server and no such switch."""
    return ["--no-daemon"] if "--no-daemon" in codex_flags() else []


def real_folder(value):
    """No best-effort resolution of missing, relative or elided paths."""
    if not isinstance(value, str) or "…" in value or "..." in value:
        return None
    if value == "~" or value.startswith("~/"):
        value = str(HOME) + value[1:]
    if not value.startswith("/") or ".." in Path(value).parts:
        return None
    try:
        folder = Path(value).resolve(strict=True)
        return folder if folder.is_dir() else None
    except (OSError, ValueError, RuntimeError):
        return None


def repository(folder):
    # The nearest boundary wins, including a worktree's .git file. Never
    # run a command or interpret configuration from an untrusted project.
    for path in (folder, *folder.parents):
        try:
            mode = (path / ".git").lstat().st_mode
        except FileNotFoundError:
            continue
        except OSError:
            return None
        return path if stat.S_ISDIR(mode) or stat.S_ISREG(mode) else None


def startup_scope(cwd):
    folder = real_folder(cwd)
    return (folder, repository(folder)) if folder else None


def matches_folder(scope, cwd, p, trust):
    """Check the launch location again after possible symlink or cwd changes."""
    if not scope or not trust:
        return False
    folder, root = scope
    if (real_folder(cwd) != folder or real_folder(p.get("foreground_cwd") or p.get("cwd")) != folder
            or (trust.home and real_folder("~") != folder)):
        return False
    shown = real_folder(trust.folder)
    if not shown:
        return False
    if trust.inside:
        if real_folder(trust.inside) != folder or shown == folder:
            return False
    return shown == folder or (shown == root and repository(folder) == root)


def arm_startup(tid, name):
    # creation_gate followed by active + hold fences every Link writer
    # (other workers, the desk and raw terminal keys) from creation through
    # the last startup key. All observers can still revoke this window.
    with arbiter.record(tid) as record:
        if record.data.get("changes") != 0 or record.data.get("key") or record.stamp()[2]:
            return False
        record.data["startup"] = dict(name=arbiter.digest(name)[:24])
        record.save()
        return True


def startup_open(record, name):
    window = record.data.get("startup")
    return isinstance(window, dict) and window.get("name") == arbiter.digest(name)[:24]


def startup_status(p):
    # Herdr keeps launch_pending set throughout the dialog. The status
    # normally changes from unknown to blocked several seconds into it.
    return p.get("agent_status") in ("unknown", "blocked") and not p.get("completion_seq")


def startup_splash(p, view):
    return (p["kind"] == "codex" and (p.get("launch_pending") or startup_status(p))
            and prompts.codex_splash(view))


def _still_starting(record, p, parsed, pending, clear, view):
    # Revoke on a different agent, a turn or idle state, an editor, another
    # question, or a cursor move we didn't issue. Unknown/blank frames break
    # the stable appearance (Record.observe) but aren't evidence of activity.
    if not startup_open(record, p.get("agent_name")) or not startup_status(p):
        return False
    if parsed:
        window = record.data["startup"]
        if not getattr(parsed, "trust", None) or (parsed.state.focus != "1" and not window.get("moving")):
            return False
        # Keep the first question pinned even across an unreadable frame.
        base = arbiter.digest(parsed.base)[:24]
        return window.setdefault("base", base) == base
    if not view.text.strip() or prompts.startup_echo(p["kind"], view.text.splitlines()):
        return True
    # A bare question can have no controls that looks_open recognizes.
    # It still ends this privilege, as does a command-mode input row.
    if re.search(r"(?im)[?？][ \t]*(?:\[y/n\]|\(y/n\))?[ \t]*$|^(?:[›❯>]\s[!/@]|!\s)", view.text):
        return False
    if p.get("launch_pending") and prompts.composer(p["kind"], view) == "":
        # An opening screen may paint an empty editor before the assistant
        # takes input. Until Herdr calls it ready, that is no sign of use.
        clear = False
    return not (pending or clear or prompts.framed(p["kind"], view))


def same_viewport(before, after):
    def viewport(p):
        scroll = p.get("scroll") or {}
        return (bool(scroll.get("offset_from_bottom")), scroll.get("viewport_rows"),
                p["rect"].get("width"), p["rect"].get("height"))

    return viewport(before) == viewport(after)


def viewport_rows(p):
    return min(1000, max(1, (p.get("scroll") or {}).get("viewport_rows") or p["rect"].get("height") or 40))


def screen(p, *, bottom=False, sample=None):
    scroll = p.get("scroll") or {}
    rows = viewport_rows(p)
    scrolled = bool(scroll.get("offset_from_bottom"))
    data = read(p, "detection" if bottom and scrolled else "visible", rows)
    if bottom and data.get("truncated") and not scrolled:
        data = read(p, "detection", rows)
    ansi, width, codex_side = data["text"], None, False
    if sample is not None and not data.get("truncated"):
        raw = (rows, scroll.get("viewport_rows", rows), p["rect"].get("height"),
               p["rect"].get("width"), p.get("focused"), scrolled,
               sha256(ansi.encode("utf-8", "surrogatepass")).digest())
        sample["raw"] = raw
        if sample.get("previous") == raw and sample.get("view") is not None:
            return sample["view"]
    panel = []
    if "✕" in ansi and (p.get("kind") in ("claude", "codex", "agy") or
                        "Folder access" in ansi or "Accessing workspace:" in ansi):
        ansi, width = prompts.undock(ansi)
    if p.get("kind") == "claude" and "▔ " in ansi:
        ansi = prompts.unnote(ansi)
    if p.get("kind") == "codex":
        if width is None:
            ansi, width = prompts.undock(ansi, "codex", panel=panel)
            codex_side = width is not None
        ansi = prompts.unfill(ansi)
    text = parser_text(ansi)
    cols = width or p["rect"].get("width") or max((len(s) for s in text.splitlines()), default=0)
    if not width and scroll.get("viewport_rows", rows) != p["rect"].get("height"):
        # The phone holds the window at its own size, and the layout of the Mac
        # does not know. The rails of every editor are as wide as the window.
        longest = prompts.widest(text)
        cols = longest if 20 <= longest < cols else cols
    return prompts.Screen(text=text, ansi=ansi, cols=cols, rows=rows,
                          scrolled=bool((scrolled and not bottom) or data.get("truncated")),
                          focused=p.get("focused"), codex_side=codex_side,
                          panel="\n".join(panel) if codex_side else "")


class ViewportChanged(Reject):
    """The visible rows may have become scrollback during the read."""


def confirm_recipient(p, view=None):
    """Under the observation lock, using the writing guard's live frame."""
    if not p.get("codex_watch"):
        return
    if p.get("codex_moving"):
        raise ViewportChanged("changed")
    if view is None and p.get("codex_choices"):
        view = screen(p, bottom=True)
        latest = resolve(p["terminal_id"])
        require(identity(p) == identity(latest) and p["agent_name"] == latest["agent_name"], "changed")
        if not same_viewport(p, latest):
            raise ViewportChanged("changed")
        require(not view.scrolled, "changed")
        p = latest
    codex_sessions.confirm(p, view)


@lru_cache(maxsize=64)
def _plan_cache(recipient_key):
    # Only used under the terminal's record lock. Keep plan text in memory
    # in this worker, never in the shared appearance record.
    return {}


def _plan_folder(stack, root):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_DIRECTORY
    config = os.open(root, flags)
    stack.callback(os.close, config)
    folder = os.open("plans", flags, dir_fd=config)
    stack.callback(os.close, folder)
    return folder


def _plan_location(path, elided=False):
    override = os.getenv("HERDR_LINK_CLAUDE_ROOTS")
    roots = override.split(os.pathsep) if override else [os.getenv("CLAUDE_CONFIG_DIR") or HOME / ".claude"]
    if elided:
        # Match both visible ends. Never break a tie by date or contents.
        if not re.fullmatch(r"[\w.-]*…[\w.-]+\.md", path):
            return None
        head, tail = path.split("…")
        found = None
        for raw in roots:
            root = Path(raw).expanduser()
            if not root.is_absolute() or ".." in root.parts:
                return None
            with ExitStack() as stack:
                try:
                    folder = _plan_folder(stack, root)
                except FileNotFoundError:
                    continue
                with os.scandir(folder) as files:
                    for entry in files:
                        name = entry.name
                        if (name.startswith(head) and name.endswith(tail) and len(name) >= len(head) + len(tail)
                                and re.fullmatch(r"[\w-][\w.-]*\.md", name)):
                            if found:
                                return None
                            found = root, name
        return found
    if path.startswith("~/"):
        path = str(HOME) + path[1:]
    folder, _, name = path.rpartition("/")
    if not re.fullmatch(r"[\w-][\w.-]*\.md", name):
        return None
    for raw in roots:
        root = Path(raw).expanduser()
        if root.is_absolute() and ".." not in root.parts and folder == str(root / "plans"):
            return root, name
    return None


def _plan_version(st):
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > prompts.PLAN_LIMIT:
        raise ValueError()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _read_plan(path, cache, appearance, refresh, *, elided=False):
    """No link traversal or blocking special files, even during replacement."""
    try:
        location = _plan_location(path, elided)
        if not location:
            return None
        root, name = location
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with ExitStack() as stack:
            folder = _plan_folder(stack, root)
            version = _plan_version(os.stat(name, dir_fd=folder, follow_symlinks=False))
            source = location, version
            if not refresh and cache.get("appearance") == appearance and cache.get("source") == source:
                return cache["text"]
            fd = os.open(name, flags | os.O_NOCTTY, dir_fd=folder)
            stack.callback(os.close, fd)
            if _plan_version(os.fstat(fd)) != version:
                return None
            raw = os.read(fd, prompts.PLAN_LIMIT + 1)
            if (len(raw) != version[2] or _plan_version(os.fstat(fd)) != version
                    or _plan_version(os.stat(name, dir_fd=folder, follow_symlinks=False)) != version):
                return None
            text = raw.decode("utf-8")
            cache.update(source=source, text=text)
            return text
    except (ValueError, OSError, RuntimeError):
        return None


class _Observation(dict):
    pass


_observations = WeakValueDictionary()


@lru_cache(maxsize=64)
def _quiet_frame(tid):
    # Bounded observations per terminal, never the draft itself.
    value = _observations[tid] = _Observation()
    return value


def forget_frame(tid):
    # Looking up a retired id in the LRU could evict a live submission.
    if (quiet := _observations.get(tid)) is not None:
        quiet.pop("last", None)
        quiet.pop("probe_after", None)
        quiet["retired"] = True


def note_enter(p, key, stamp, *looks):
    # Arm under the observation lock. Even an empty read before the reply
    # must retire this submission. Only the reply confirms the group.
    # A long message is drawn as a chip and Codex drops a leading space,
    # so every look that this text can have counts.
    sent = dict(key=key, name=p["agent_name"], appearance=stamp[0], unnamed=not p["agent_session"],
                texts={arbiter.digest(s) for s in looks if s}, until=elapsed() + 8000)
    _quiet_frame(p["terminal_id"])["sent"] = sent
    return sent


def awaiting_clear(p, key, group, draft):
    sent = _quiet_frame(p["terminal_id"]).get("sent")
    return (sent and sent.get("group") == group and sent["name"] == p["agent_name"]
            and sent["key"] == key and elapsed() < sent["until"]
            and arbiter.digest(draft) in sent["texts"])


def _content_revision(p):
    # Herdr 0.9.5's pane revision is metadata. Its read-only copy motion
    # computes a position without moving anything and returns the terminal's
    # content sequence. An odd sequence means a paint is still in progress.
    try:
        result = api("pane.copy_motion", pane_id=p["pane_id"], cursor=dict(row=0, col=0),
                     motion="line_end", timeout=.02)
        revision = result.get("content_revision")
        if (result.get("type") == "pane_copy_motion" and result.get("pane_id") == p["pane_id"]
                and type(revision) is int and revision > 0 and not revision % 2):
            return revision
    except (ApiError, OSError):
        pass


def inspect_dialog(p, *, record=None, background=False, command=False, working=None):
    if record is None:
        with arbiter.record(p["terminal_id"], background=background) as locked:
            return _inspect_dialog(p, locked, refresh=False, command=command, passive=background, working=working)
    # The caller holding the observation lock through sendall is making the
    # final check. Never rely on cached bytes for that decision.
    return _inspect_dialog(p, record, refresh=not background, command=command)


def _inspect_dialog(p, record, refresh, command, passive=False, working=None):
    require(not record.backend_waiting(), "prompt_pending")
    key = recipient(p)
    cache = None
    quiet = _quiet_frame(p["terminal_id"])
    quiet.pop("retired", None)
    previous = quiet.pop("last", None)
    frame = revision = None
    try:
        sample = frame_key = None
        if (passive and not command and (p.get("agent_status") in ("idle", "done") or working and not quiet.get("sent"))
                and not p.get("launch_pending") and not record.data.get("base")
                and not record.data.keys() & {"startup", "consumed", "legacy", "damaged", "held", "opened"}):
            frame_key = key, p["agent_status"], record.data.get("appearance"), working
            sample = {}
            if previous and previous[0] == frame_key:
                sample.update(previous=previous[1], view=previous[2])
                # Only probe after two identical empty editors. Take the
                # sequence *before* the reference read, never after it.
                if working and previous[2] and previous[3] and time.monotonic() >= quiet.get("probe_after", 0):
                    revision = _content_revision(p)
                    if revision is not None and revision == previous[4]:
                        quiet["last"] = previous
                        return None, False, record.stamp(), previous[2]
                    if revision is None or previous[4] is not None:
                        quiet["probe_after"] = time.monotonic() + (60 if revision is None else 5)
        view = screen(p, bottom=True, sample=sample) if sample is not None else screen(p, bottom=True)
        require(not view.scrolled, "bottom")
        if sample is not None:
            frame = sample.get("raw") or arbiter.digest(vars(view))
        unchanged = frame and sample.get("previous") == frame
        # A screen-only parser implements parse(). The extended recognizer
        # can also return a plan awaiting evidence from its named file.
        if unchanged:
            parsed, pending, clear = None, False, True
        elif p["kind"] == "claude" and hasattr(prompts, "recognize"):
            parsed = prompts.recognize("claude", view)
            if isinstance(parsed, prompts.ClaudePlan):
                cache = _plan_cache(key)
                markdown = _read_plan(parsed.path, cache, record.stamp()[0], refresh, elided=parsed.elided)
                if markdown is None:
                    cache.clear()
                plan = parsed
                parsed = plan.complete(markdown)
                if not parsed and plan.elided:
                    parsed = plan.decline()
        else:
            parsed = prompts.parse(p["kind"], view)
        if not unchanged:
            pending = parsed is not None
            clear = False
            if not pending:
                clear = bool(view.text.strip()) and prompts.clear(p["kind"], view)
                options = dict(cleared=clear) if hasattr(prompts, "recognize") else {}
                pending = prompts.looks_open(p["kind"], view, **options) and (
                    p.get("agent_status") == "blocked" or not prompts.framed(p["kind"], view))
                clear = clear and not pending and not startup_splash(p, view)
        if "startup" in record.data and not _still_starting(record, p, parsed, pending, clear, view):
            record.data.pop("startup")
    except Exception as exc:
        if not startup_status(p) or not startup_open(record, p.get("agent_name")):
            record.data.pop("startup", None)
        record.observe(key, None)
        if isinstance(exc, ReadChanged):
            raise ReadChanged(exc.field, "bottom") from None
        raise Reject("bottom")
    page = None
    # The same page is the same appearance, whether its command is known or not.
    own = not parsed and not clear and prompts.own_page(p["kind"], view)
    if not parsed and (pending or command or own):
        page = prompts.navigation(p["kind"], None, view, command=command)
        pending |= bool(page)
    # A passive worker may recognize the same panel by different rules.
    # Preserve an existing command appearance without granting it Esc.
    if not (parsed or command) and record.data.get("base"):
        same = prompts.navigation(p["kind"], None, view, command=True)
        if same and arbiter.digest(same) == record.data["base"]:
            page = same
    # A manual opening also counts. Remember it across a return to the
    # main prompt and across unreadable repaints, independently of answers.
    if record.data.get("key") != key or (clear and p.get("agent_status") != "working"):
        record.data.pop("held", None)
        record.data.pop("opened", None)
    if (p["kind"] == "codex" and "opened" in record.data and not prompts.has_queue(view)
            and prompts.composer("codex", view) is not None):
        record.data.pop("opened")
    if p["kind"] == "codex" and getattr(parsed, "question", False):
        if parsed.state.mode == "queued" and "⇧→ main prompt" in view.text.rstrip().splitlines()[-1]:
            record.data["held"] = parsed.base[:24]
            record.data["opened"] = True  # whoever folds it again wants it folded
        elif record.data.get("held") == parsed.base[:24]:
            parsed.queue_frame = ""
    sent = quiet.get("sent")
    before = record.stamp()[0] if sent else None
    stamp = record.observe(key, parsed, clear and not page, page)
    if sent:
        draft = prompts.draft(p["kind"], view)
        if (elapsed() >= sent["until"] or sent["appearance"] != before or parsed or page
                or sent["name"] != p.get("agent_name")
                or before != stamp[0] and not (sent["unnamed"] and p["agent_session"])
                or draft is not None and arbiter.digest(draft) not in sent["texts"]):
            quiet.pop("sent")
        elif before != stamp[0]:
            sent.update(appearance=stamp[0], unnamed=False)
    if cache is not None:
        cache["appearance"] = stamp[0]
    elif frame and clear and not page:
        # Only keep a small converted view with a proven empty editor.
        # A draft gets just the digest, as before.
        reuse = sample.get("view") if unchanged else None
        # During output, wait for two matching frames before examining
        # the editor for reuse. Most frames will never recur.
        if (reuse is None and (unchanged if working else not unchanged)
                and len(view.ansi) + len(view.panel) <= 65536 and prompts.draft(p["kind"], view) == ""):
            reuse = view
        quiet["last"] = (key, p["agent_status"], stamp[0], working), frame, reuse, unchanged, revision
        if quiet.get("retired"):
            quiet.pop("last", None)
    return parsed, pending or (stamp[2] and p["kind"] != "shell"), stamp, view


def process(p):
    info = api("pane.process_info", pane_id=p["pane_id"])["process_info"]
    require(info.get("pane_id", p["pane_id"]) == p["pane_id"], "unavailable")
    return info


def shell_foreground(info):
    pid = info.get("shell_pid")
    return type(pid) is int and pid > 1 and info.get("foreground_process_group_id") == pid


def assistants(kind, info):
    """The assistant's own processes in front, the leader of the group first.

    A program that it is just starting still carries its name, without arguments, for
    an instant and is listed first. Its search tools are the same file under another
    name. Neither of them is a second assistant."""
    def named(values):
        for value in values:
            name = Path(value or "").name.lower().removesuffix(".exe")
            if ALIASES.get(name, name) == kind:
                return True

    called, found = [], []
    for proc in info.get("foreground_processes") or ():
        argv = proc.get("argv") or []
        names = [proc.get("argv0"), *argv[:2 if argv and Path(argv[0]).name in ("node", "bun") else 1]]
        if named(names):
            called.append(proc)
        elif named([proc.get("name")]):
            found.append(proc)
    group = info.get("foreground_process_group_id")
    return sorted(called or found, key=lambda proc: proc.get("pid") != group)


def foreground(p, info=None, observe=None):
    if info is None:
        info = process(p)
    group = info.get("foreground_process_group_id")
    require(type(group) is int and group > 1, "changed")
    require(p.get("binding_group", group) == group, "changed")
    if p["kind"] == "shell":
        require(shell_foreground(info) and not p["unsupported"], "changed")
        return group
    require(not shell_foreground(info), "changed")
    if "argv_session" in p:
        # Authorize with the same live process list as the foreground
        # check. The cached conversation alone is only for display.
        require(_resumed(p, info) == (p["argv_group"], p["argv_session"]), "changed")
    procs = assistants(p["kind"], info)
    require(procs, "changed")
    if observe:
        observe(procs)
    return group


def tty_modes(tty):
    fd = os.open(tty, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_NOFOLLOW)
    try:
        return termios.tcgetattr(fd)[3]
    finally:
        os.close(fd)


def echo_on(p):
    """Fail closed. Foreground alone is insufficient, e.g. a shell reading a password."""
    if p["kind"] != "shell" or p["unsupported"] or p["launch_pending"]:
        return False
    info = process(p)
    tty = info.get("tty") or ""
    if not shell_foreground(info) or not re.fullmatch(r"/dev/ttys?[0-9a-zA-Z]+", tty):
        return False
    if not tty_modes(tty) & termios.ECHO:
        return False
    with arbiter.record(p["terminal_id"], background=True):
        view = screen(p)
    return not view.scrolled and view.text.rstrip().endswith(("$", "%", "#", "❯", "➜"))


def stopped(p):
    """Slow diagnostic, never on the event reader or on the input path."""
    info = process(p)
    if not shell_foreground(info):
        return False
    sh = str(info["shell_pid"])
    dev = (info.get("tty") or "").split("/")[-1]
    if not dev:
        dev = subprocess.check_output(["/bin/ps", "-p", sh, "-o", "tty="], text=True,
                                      timeout=.35, stderr=subprocess.DEVNULL).strip().split("/")[-1]
    if re.fullmatch("s[0-9]+", dev):
        dev = "tty" + dev
    if re.fullmatch("ttys?[0-9A-Za-z]+", dev):
        ps = subprocess.run(["/bin/ps", "-t", dev, "-o", "ppid=,stat=,pid=,comm="],
                            capture_output=True, timeout=.4, text=True)
        for line in ps.stdout.splitlines():
            parts = line.split(None, 3)
            if len(parts) != 4 or parts[0] != sh:
                continue
            name = Path(parts[3]).name.lower()
            if name in (p["kind"], p["kind"] + ".exe") or (p["kind"] == "codex" and name == "node"):
                return (int(sh), int(parts[2]), name) if parts[1].startswith("T") else False
    return False


def stopped_child(shell, pid, name):
    """Recheck the scanned child at close without starting ps on the input path."""
    import ctypes
    # Darwin proc_bsdshortinfo starts with pid, ppid, pgid, status and comm.
    info = (ctypes.c_uint32 * 16)()
    size = ctypes.sizeof(info)
    read = ctypes.CDLL(None).proc_pidinfo(pid, 13, ctypes.c_uint64(0), info, size)  # PROC_PIDT_SHORTBSDINFO
    return (read == size and info[0] == pid and info[1] == shell and info[3] == 4  # SSTOP
            and bytes(info)[16:32].split(b"\0")[0].lower() == name.encode())

