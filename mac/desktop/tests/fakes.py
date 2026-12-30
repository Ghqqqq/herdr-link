"""Invented sessions for tests and pictures. No Herdr, no bridge, no accounts of the user."""
from collections import deque
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

os.environ["HERDR_PANE_ID"] = "w1:home"
os.environ["HERDR_SOCKET_PATH"] = "/nonexistent/herdr.sock"
os.environ["HERDR_DESK_STATE"] = os.environ["HERDR_GHOSTTY"] = "/nonexistent"
codex = Path(tempfile.mkdtemp(prefix="desk-models-"))
os.environ["HERDR_LINK_CODEX_ROOTS"] = str(codex)
(codex/"models_cache.json").write_text(json.dumps(dict(models=[
    dict(slug="gpt-6.2-sol", display_name="GPT-6.2 Sol", visibility="list",
         supported_reasoning_levels=[dict(effort="high"), dict(effort="low")])])))
sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "desk"))

import accounts
import desk as desk_module
import live_window
import look
import paint
import phone_page
import remote
import runtime
from bridge_client import Ticket
from hands import Hands
from keys import Decoder

HOME = runtime.BASE
look.OSASCRIPT = "/nonexistent/osascript"       # nothing in a test tells the real Ghostty anything
TELL, ASK, LISTENERS = look.tell, look.ask_agy, look.listeners
look.listeners = lambda: []
WALLPAPER = HERE.parent/"wallpaper"


AGY = [dict(model="gemini-4-neon", label="Gemini Neon", efforts=["high", "xhigh", "medium", "low"]),
       dict(model="claude-opus-5-5", label="Claude Opus 5.5", efforts=["low", "medium", "high"])]


def ghostty(folder=None, **more):
    """A folder of Ghostty as the user has it: the first drawings lie in it, and its config names them."""
    base = Path(folder or os.environ["HERDR_GHOSTTY"])
    (base/"backgrounds").mkdir(exist_ok=True)
    shutil.copy(WALLPAPER/"herdr-pasture.png", base/"backgrounds")
    shutil.copy(WALLPAPER/"Ghostty.icns", base)
    lines = {"background-image": f"{base}/backgrounds/herdr-pasture.png", "background-image-opacity": .34,
             "background-image-position": "bottom-center", "background-image-fit": "cover", "background-image-repeat": "false",
             "macos-icon": "custom", "macos-custom-icon": f"{base}/Ghostty.icns"} | {k.replace("_", "-"): v for k, v in more.items()}
    (base/"config").write_text("# 外观\ntheme = Catppuccin Mocha\n"+"".join(f"{k} = {v}\n" for k, v in lines.items())
                               + "\nkeybind = super+i=text:\\x07\nfont-size = 14\n")
    return base


def fresh():
    """Nothing chosen yet. Never in the folders of the user."""
    os.environ["HERDR_DESK_STATE"] = tempfile.mkdtemp(prefix="desk-state-")
    os.environ["HERDR_GHOSTTY"] = tempfile.mkdtemp(prefix="ghostty-")
    return ghostty()


fresh()
MIN = 60000
NAMES = {"claude": "claude", "codex": "codex", "agy": "agy", "shell": None}


def now():
    return int(time.time()*1000)


def approve(command, reason="", always="Yes, and don’t ask again for: {}", tag="1", title="Bash command"):
    options = [dict(id="1", label="Yes", role="accept"), dict(id="4", label="No", role="reject")]
    if always:
        options.insert(1, dict(id="2", label=always.format(" ".join(command.split()[:2])+" *"), role="accept_more"))
        options.insert(2, dict(id="3", label="Yes, and switch to auto mode · auto mode handles these prompts for you",
                               role="accept_more"))
    prompt = dict(id="p"+tag, fp="f"+tag, kind="approval", title=title, detail=command, options=options,
                  freeText=False, assurance="checked")
    return prompt | dict(note=reason) if reason else prompt


def choose(title, options, tag="2", step=None, **more):
    return dict(id="p"+tag, fp="f"+tag, kind="choice", title=title, step=step, freeText=True, assurance="checked",
                options=[dict(id=str(i), label=a, hint=b, role="neutral") for i, (a, b) in enumerate(options, 1)], **more)


def workers():
    n = now()
    def one(name, task, state, activity, minutes, **more):
        return dict(id=name, name=name, backend="codex", task=task, state=state, startedAt=n-minutes*MIN,
                    roundAt=n-minutes*MIN, round=1, activity=activity) | more
    return [
        one("Noether", "外观分组", "running", "正在改 AppearanceView.swift", 6),
        one("Curie", "通知设置", "running", "正在跑界面测试，12 / 31", 9),
        one("Euler", "账号与额度", "running", "正在读 accounts.py", 4),
        one("Hopper", "快捷键列表", "running", "正在改 ShortcutList.swift", 7),
        one("Lovelace", "无障碍检查", "running", "正在核对文字对比度", 2),
        one("Turing", "旧设置迁移", "waiting", "", 3, question="旧键名要不要保留？"),
        one("Fermi", "图标清单", "done", "", 9, summary="28 个图标都换成了系统符号", verdict="accepted",
            endedAt=n-4*MIN),
        one("Gauss", "文案整理", "running", "提示文字超过 20 个字，正在改短", 11, round=2, verdict="rework"),
        one("Boole", "图标清单的复核", "failed", "", 12, summary="没有找到测试命令", endedAt=n-2*MIN),
    ]


def session(tid, agent, title, folder, state, minutes=0, **more):
    """key: the name of the conversation. Herdr reports it, and the bridge sends a digest that contains it."""
    return dict(id="term_"+tid, agent=agent, key="key-"+tid, title=title, folder=folder, state=state,
                stateAt=now()-minutes*MIN, lastAt=now()-minutes*MIN, feed="ready") | more


def busy():
    crew = dict(running=6, waiting=1, done=1, failed=1)
    return [
        session("rel", "claude", "发布 2.4 版本", "afterglow", "needs_you", 2,
                prompt=approve("git push origin release/2.4", tag="rel")),
        session("seg", "codex", "挑选中文分词方案", "atlas", "needs_you", 6,
                prompt=choose("两种都能跑通，正式用哪一种？", [("jieba", "速度快 3 倍"), ("HanLP", "准确率高 2.1%")], "seg")),
        session("fug", "claude", "重做设置页", "lumen", "working", 18, crew=crew,
                activity="6 个 worker 在跑，1 个在等主会话"),
        session("srch", "codex", "优化搜索响应", "atlas", "working", 12, activity="正在跑 tests/search，217 / 380"),
        session("fig", "agy", "重画消融实验的图", "paper-draft", "working", 3, activity="正在改 plots/fig3_ablation.py"),
        session("rev", "claude", "回复审稿意见", "paper-draft", "done", 42, preview="三条都已回复，第二条补了对照实验", fresh=True),
        session("dep", "codex", "升级到 Node 24", "harbor", "done", 126, preview="全部通过，两个旧依赖已换掉"),
        session("log", "shell", "构建日志", "harbor", "shell", 130, feed="none"),
        session("doc", "agy", "翻译帮助文档", "afterglow", "stopped", 270, preview="停在第 7 篇"),
        session("mtg", "claude", "整理会议纪要", "notes", "idle", 1500, preview="待办已写进 notes/12-25.md"),
    ]


def quiet():
    rows = [r for r in busy() if r["state"] not in ("needs_you", "working")]
    return rows+[session("srch", "codex", "优化搜索响应", "atlas", "done", 12, preview="P95 从 480 降到 142 毫秒", fresh=True)]


def pile():
    long = ("python3 -c \"import json,sys; print(json.dumps({'path':'/usr/local/share/demo/config.json','mode':'strict'}))\""
            " | tee /tmp/check.json && git diff main...HEAD --stat && ./scripts/release.sh --channel stable --force")
    diff = "--- a/calc.py\n+++ b/calc.py\n@@ -1,3 +1,3 @@\n import math\n-def add(a, b):\n+def plus(a, b):\n     return a + b\n"
    edit = approve("", tag="ed", title="Do you want to make this edit to calc.py?") | dict(detail="calc.py", diff=diff)
    edit["options"][1:3] = [dict(id="2", label="Yes, and switch to accept edits (auto-approve file edits and common file "
                                 "commands) for this session (shift+tab)", role="accept_more")]
    plan = dict(id="pl", fp="fl", kind="plan", title="Would you like to proceed?", freeText=True, assurance="checked",
                detail="背景：calc.py 缺一个减法函数。\n1. 在 calc.py 里加 subtract(a, b)\n2. 补两个测试\n3. 更新 README 的例子",
                options=[dict(id="1", label="Yes, and use auto mode", role="accept_more"),
                         dict(id="2", label="Yes, manually approve edits", role="accept")])
    extra = [
        session("lng", "codex", "检查发布脚本", "harbor", "needs_you", 9,
                prompt=approve(long, "需要写 /tmp 之外的文件", tag="lng", always="Yes, and don't ask again for commands that start with `{}`",
                               title="Would you like to run the following command?")),
        session("edt", "claude", "给加法函数改名", "calc", "needs_you", 4, prompt=edit),
        session("pln", "claude", "补一个减法函数", "calc", "needs_you", 1, prompt=plan),
    ]
    return busy()[:2]+extra+busy()[2:]


def talk(r):
    """The conversation as Herdr reports it."""
    return dict(source="herdr:"+r["agent"], agent=r["agent"], kind="id", value=r["key"]) \
        if r["agent"] != "shell" and isinstance(r["key"], str) else None


def card_of(r):
    """The same session as the bridge sends it. Its key is what mac/bridge/herdr.py makes of Herdr's pane."""
    try:
        pane = dict(terminal_id=r["id"], pane_id="w1:"+r["id"][5:], agent=NAMES[r["agent"]], agent_session=talk(r))
        return dict(r, key=runtime.recipient(pane), folder=Path(r["folder"]).name[:58]) if isinstance(r["key"], str) else r
    except (KeyError, TypeError):
        return r                # a damaged card stays damaged


def herdr(sessions, focused="w1:home"):
    """The same sessions as Herdr reports them."""
    native = dict(needs_you="blocked", working="working", done="idle", idle="idle", stopped="idle", shell="unknown")
    panes = [dict(pane_id="w1:home", terminal_id="term_home", workspace_id="w1", tab_id="w1:t0", cwd=str(HOME),
                  tokens={"hd_home": "1"}, label="Herdr · 首页", agent_status="unknown", focused=True)]
    for i, r in enumerate(sessions, 1):
        cwd = HOME if r["folder"] == "~" else HOME/"Projects"/r["folder"]
        status = "done" if r.get("fresh") else native[r["state"]]
        panes.append(dict(pane_id=f"w1:{r['id'][5:]}", terminal_id=r["id"], workspace_id="w1", tab_id=f"w1:t{i}",
                          cwd=str(cwd), foreground_cwd=str(cwd), agent=NAMES[r["agent"]], agent_status=status,
                          label=None, tokens={}, focused=False, agent_session=talk(r)))
    return dict(focused_pane_id=focused, focused_workspace_id="w1", panes=panes, agents=[],
                workspaces=[dict(workspace_id="w1", label="work", focused=True)],
                tabs=[dict(tab_id=p["tab_id"], label=str(i), workspace_id="w1") for i, p in enumerate(panes)])


class Client:
    """Stands in for BridgeClient. Tests decide when an answer arrives."""

    def __init__(self, sessions):
        self.online, self.sessions, self.usage = True, sessions, []
        self.watched, self.crews, self.sent, self.changed = None, {}, [], True
        self.talks, self.whole, self.opened = {}, False, []     # terminal id -> its conversation, when it is read

    @property
    def sessions(self):
        return [card_of(r) for r in self.rows]

    @sessions.setter
    def sessions(self, rows):
        self.rows = rows

    def fileno(self):
        return 0

    def pump(self):
        changed, self.changed = self.changed, False
        return changed

    def watch(self, tid, whole=False):
        self.changed = self.changed or tid != self.watched and tid in self.crews    # the worker answers
        if whole and tid and (tid, whole) != (self.watched, self.whole):
            self.opened.append(tid)
            self.changed = True
        self.watched, self.whole = tid, whole

    def talk(self, tid):
        found = self.talks.get(tid) if self.whole and tid == self.watched else None
        return found and dict(dict(id=tid, gen="g1", items=[], turn="idle", lines=[], more=False, none=False), **found)

    def send(self, tid, agent, key, text):
        return self._send("send", tid, agent, key, text)

    def crew(self, tid):
        return self.crews.get(tid) if tid == self.watched else None

    def items(self, tid):
        return []

    def _send(self, *what):
        ticket = Ticket()
        self.sent.append((*what, ticket))
        return ticket

    def answer(self, tid, prompt, option=None, text=None):
        return self._send("answer", tid, prompt["id"], option or text)

    def rename(self, tid, title):
        return self._send("rename", tid, title)

    def stop(self, tid):
        return self._send("stop", tid)

    def launch(self, kind, ref=None, text=None, access="full"):
        return self._send("launch", kind, ref, text, access)

    def close(self):
        self.closed = True


def store(folder=None):
    """Two invented Codex accounts in the format of the account switcher."""
    base = Path(folder or tempfile.mkdtemp(prefix="desk-"))
    ids = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
           "33333333-3333-4333-8333-333333333333"]
    later = time.time()+4*86400
    (base/"accounts.json").write_text(json.dumps(dict(
        activeAccountID=ids[0], activeAntigravityAccountID=ids[2],
        accounts=[dict(id=ids[0], provider="codex", displayName="工作"), dict(id=ids[1], provider="codex", displayName="个人"),
                  dict(id=ids[2], provider="antigravity", displayName="工作")])))
    (base/"usage-cache.json").write_text(json.dumps(dict(entries=[
        dict(profileID=ids[0], fetchedAt=time.time()-120, usage=dict(remainingPercent=72, resetsAt=later,
             fiveHourRemainingPercent=84, fiveHourResetsAt=time.time()+7200)),
        dict(profileID=ids[1], fetchedAt=time.time()-300, usage=dict(remainingPercent=12, resetsAt=later-86400,
             fiveHourRemainingPercent=60, fiveHourResetsAt=time.time()+3600)),
        dict(profileID=ids[2], fetchedAt=time.time()-60, usage=dict(remainingPercent=55, resetsAt=later,
             primaryGroupName="Gemini"))])))
    return base


BASE = store()
PHONE = dict(pid=os.getpid(), attached=True, enabled=True, state="Running", route="direct", rtt=38, version="2.0")


class Clock:
    """Time in the tests stands still until somebody moves it."""
    t = 1000.0


def later(seconds):
    Clock.t += seconds


REAL = time.monotonic
time.monotonic = lambda: Clock.t


class Inline(Hands):
    """The background without a thread. A test can let it hang."""

    def __init__(self):     # no pipe, because a test run makes thousands of these
        self.jobs, self.done, self.open = deque(), deque(), []
        self.bell = threading.Condition()
        self.closed = False
        self.reader = -1
        self.stuck = False
        self.log = []

    def start(self):
        pass

    def ask(self, name, *args, **more):
        asked = super().ask(name, *args, **more)
        if asked:
            self.log.append(name)
            if not self.stuck:
                self.go()
        return asked

    def close(self):
        self.closed = True

    def go(self):
        while self.jobs:
            self.done.append(self.run(self.jobs.popleft()))

    def release(self):
        self.stuck = False
        self.go()


class Pipe:
    """The way to the terminal. What was written is on the screen once all of it has arrived."""

    def __init__(self, world):
        self.world, self.left, self.stuck = world, "", False

    def write(self, text):
        self.left += text

    def flush(self):
        if not self.stuck and self.left:
            self.world.output += self.left
            self.world.screen.feed(self.left)
            self.left = ""


class Stream:
    """Herdr's events. None in panes: something about any of them."""

    def __init__(self):
        self.panes, self.lost, self.closed = [], False, False

    def fileno(self):
        return 0

    def read(self):
        if self.lost:
            raise OSError("lost")
        panes, self.panes = self.panes, []
        return {"change"} if panes else set(), panes, None

    def close(self):
        self.closed = True


BYTES = dict(up=b"\x1b[A", down=b"\x1b[B", right=b"\x1b[C", left=b"\x1b[D", enter=b"\r", back=b"\x7f", tab=b"\t",
             pageup=b"\x1b[5~", pagedown=b"\x1b[6~", clearline=b"\x15")


class World:
    """A desk on invented data. Keys, clicks and pastes arrive as the bytes that a terminal sends."""

    def __init__(self, sessions=None, w=160, h=44, client=True, phone=PHONE, crews=True, focused="w1:home", link=None):
        self.size = (w, h)
        self.sessions = busy() if sessions is None else sessions
        self.calls = []
        self.focused = focused
        self.dead = False
        self.screen = Screen(w, h)
        self.decoder = Decoder(lambda: Clock.t, lambda: self.desk.view_now())
        self.native = None      # Herdr's own view, when it differs from the bridge's
        self.inspections = []
        m = desk_module
        m.look = lambda: (Clock.t, self.snapshot())
        m.Manager = lambda: accounts.Manager(BASE)
        m.link_status = lambda: dict(phone)
        m.focus = lambda pid: self.calls.append(("focus", pid))
        self.wide = 172         # columns of every pane
        self.beside = "opened"
        m.live_window = SimpleNamespace(beside=lambda pid, *who: self.calls.append(("beside", pid, *who)) or self.beside,
                                        placement=live_window.placement)
        self.companions = {}    # Fugato Live, as pane id -> whose
        self.how = []           # how each new session was started
        m.launch = lambda ref, kind, force=False, place=None, **how: (
            self.how.append(how) or self.calls.append(("launch", kind, force, place)) or "w1:new")
        look.ask_agy = lambda: look.MODELS.update(agy=AGY)
        look.tell = lambda: self.calls.append(("reload",)) or True
        m.api = lambda method, **p: self.calls.append((method, p)) or dict(root_pane=dict(pane_id="w1:new"))
        m.task_state = lambda p: self.inspections.append((Clock.t, p["pane_id"])) or runtime.quick_state(p)
        m.Watch = lambda: (_ for _ in ()).throw(OSError())
        m.os.get_terminal_size = lambda fd=0: os.terminal_size(self.size)
        runtime.api = lambda method, **p: self.sent_to_herdr(method, p)
        self.metadata = []
        remote.aliases = lambda path=None: ["build-box", "gpu-1"]
        remote.saved = lambda: [("studio", "工作室")]
        # Nothing outside the test: no app is opened, no system command runs, no account is switched.
        phone_page.open_login = lambda url: self.calls.append(("browser", url)) or True
        phone_page.copy = lambda text: self.calls.append(("copy", text)) or True
        remote.mac_info = lambda: (True, "ich@mac.local")
        accounts.subprocess = SimpleNamespace(PIPE=-1, DEVNULL=-3,
                                              Popen=lambda *a, **k: (_ for _ in ()).throw(OSError("not in a test")))
        remote.start_tab = lambda *a: self.calls.append(("remote", *a)) or "w1:new"
        self.client = Client(self.sessions) if client else None
        if self.client and crews:
            self.client.crews["term_fug"] = dict(run=None, workers=workers())
        self.hands = Inline()
        self.link = link
        if link is not None:
            link.fileno()       # as the loop does, so that its news arrive
        self.desk = m.Desk(self.client, self.hands, link)
        self.desk.locations = [("主目录", HOME), ("文稿", HOME/"Documents")]
        self.output = ""
        self.pipe = self.desk.out = Pipe(self)
        self.settle()
        if self.client:
            # The tests' sessions began long before this connection.
            self.desk.joined = 0
            self.desk.states.clear()
            self.desk.build()
            self.settle()
        later(.4)

    def sent_to_herdr(self, method, params):
        if self.dead:
            raise OSError("gone")
        self.metadata.append((method, params))
        return {}

    def snapshot(self):
        if self.dead:
            raise OSError("gone")
        return herdr(self.sessions if self.native is None else self.native, self.focused) | dict(
            companions=self.companions, layouts=[dict(zoomed=False, panes=[dict(
                pane_id="w1:"+r["id"][5:], rect=dict(width=self.wide, height=43))]) for r in self.sessions])

    def turn(self, raw=b"", more=False):
        """One round of the input loop, in its order: results, news, input, then what is due.
        more: still more input is waiting at the end."""
        d = self.desk
        if self.pipe.left:
            self.pipe.flush()
            d.landed()
        d.guarded(d.hands.take)
        if self.client and d.client:
            d.guarded(d.news)
        if d.watch is not None and (d.watch.lost or d.watch.panes):
            d.guarded(d.herdr_news)
        if d.link is not None:
            d.guarded(d.phone_news)
        if raw:
            d.hear(self.decoder, raw, Clock.t)
        elif self.decoder.pending:
            d.take_input(self.decoder.expire())
        self.wake = d.guarded(d.tick)
        if not more:
            d.hush(Clock.t)
        return self

    def settle(self, wait=0):
        """Let everything happen that is due, optionally some seconds later."""
        if wait:
            later(wait)
            self.desk.next = 0
        self.output = ""
        for _ in range(4):
            self.turn()
        return self

    def listen(self):
        """From now on Herdr's events come in."""
        def subscribe():
            self.stream = Stream()
            return self.stream

        desk_module.Watch = subscribe
        self.desk.watch_retry = 0
        self.settle(.3)
        self.settle(.3)
        later(.4)
        return self

    def tell(self, pid, **change):
        """Herdr tells of a change in this pane. It is read in the next round."""
        pane = next(p for p in self.snapshot()["panes"] if p["pane_id"] == pid)
        self.stream.panes.append(pane | change)
        return self

    def news(self, **card):
        """The bridge has something new. With arguments: for the first session."""
        if card:
            self.sessions[0].update(card)
        self.client.sessions, self.client.changed = self.sessions, True
        return self.turn().turn()

    def key(self, *keys, wait=.7):
        """Deliberate presses, each with the finger lifted before."""
        for k in keys:
            later(wait)
            self.turn(BYTES.get(k) or (b"\x1b" if k == "esc" else k.encode()))
            if k == "esc":
                later(.02)
            self.turn()
        return self

    def click(self, act, wait=.7):
        """Click a cell of a region with this action."""
        later(wait)
        page = self.desk.last
        for x, y, w, h, a in reversed(page.hits):
            if a == act:
                for cx in range(x, x+w):
                    if page.click(cx, y+h//2) == act:
                        return self.turn(f"\x1b[<0;{cx+1};{y+h//2+1}M\x1b[<0;{cx+1};{y+h//2+1}m".encode()).turn()
        raise AssertionError(f"no way to click {act}")

    def paste(self, text):
        later(.7)
        return self.turn(b"\x1b[200~"+text.encode()+b"\x1b[201~").turn()

    def wheel(self, steps):
        for _ in range(abs(steps)):
            later(.02)
            self.turn(f"\x1b[<{65 if steps > 0 else 64};9;9M".encode())
        return self.turn()

    def replies(self):
        return [s for s in self.client.sent if s[0] == "send"]

    def text(self):
        return "\n".join(self.desk.page.text())

    def answers(self):
        return [s for s in self.client.sent if s[0] == "answer"]

    def finish(self, state="done", message="", which=-1):
        ticket = self.answers()[which][-1]
        ticket.message, ticket.state = message, state
        return self.turn().turn()

    def resize(self, w, h):
        self.size = (w, h)
        self.screen = Screen(w, h)
        self.desk.resized()
        return self.settle()


# Widths that do not come from the home. The clusters were measured in Herdr 0.9.5 on 2026-12-27 with a
# cursor position report after each of them. Ghostty 1.4 counts the same (grapheme-width-method = unicode).
MEASURED = {
    "👍🏽": 2, "👨\u200d👩\u200d👧": 2, "👩\u200d💻": 2, "🧑🏽\u200d🚀": 2, "⛹🏽\u200d♀️": 2, "🏳️\u200d🌈": 2, "🇩🇪": 2, "🇨🇳": 2,
    "🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f": 2, "❤️": 2, "❤": 1, "⚠️": 2, "⚠": 1, "✔️": 2,
    "1️⃣": 2, "#️⃣": 2, "🚀": 2, "⭐️": 2, "⭐": 2, "©️": 2, "™️": 2, "ℹ️": 2, "➡️": 2, "🫩": 2, "é": 1, "ạ́": 1, "한": 2,
    "字\u0301": 2, "ｱ": 1, "\u3000": 2, "①": 1, "…": 1, "◆": 1, "◐": 1, "—": 1, "“": 1, "⌘": 1}
PIECE = re.compile("|".join(map(re.escape, sorted(MEASURED, key=len, reverse=True)))+"|.", re.S)
WIDE = ((0x1100, 0x115f), (0x2e80, 0x303e), (0x3041, 0xa4cf), (0xac00, 0xd7a3), (0xf900, 0xfaff), (0xfe30, 0xfe6f),
        (0xff00, 0xff60), (0xffe0, 0xffe6), (0x1f300, 0x1f320), (0x1f400, 0x1f43e), (0x1f442, 0x1f4fc), (0x1f5fb, 0x1f64f), (0x1f680, 0x1f6c5), (0x1f90c, 0x1f9ff), (0x20000, 0x3fffd))


@lru_cache(None)
def cells_of(piece):
    if piece in MEASURED:
        return MEASURED[piece]
    return 2 if any(a <= ord(piece) <= b for a, b in WIDE) else 1


class Screen:
    """The few control sequences that the desk sends, applied to a grid like a terminal does."""
    TOKEN = re.compile(r"\x1b\[([?0-9;]*)([A-Za-z])|([^\x1b]+)", re.S)
    KEYBOARD = re.compile(r"\x1b\[(>1|<)u")

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.grid = [[paint.BLANK]*w for _ in range(h)]
        self.x = self.y = 0
        self.fg = self.bg = None
        self.attrs = 0
        self.shows_cursor = False
        self.fields = False     # whether keys are reported with what is held
        self.raw = ""

    def feed(self, data):
        """Nothing before the last cleared screen can still be seen, so only the rest is worked through."""
        for mode in self.KEYBOARD.findall(data):
            self.fields = mode == ">1"
        self.raw += self.KEYBOARD.sub("", data)
        cut = self.raw.rfind("\x1b[2J")
        if cut > 0:
            self.raw = self.raw[cut:]

    @property
    def cells(self):
        raw, self.raw = self.raw, ""
        if raw:
            self.apply(raw)
        return self.grid

    @property
    def cursor(self):
        return bool(self.cells) and self.shows_cursor

    def apply(self, data):
        for args, final, text in self.TOKEN.findall(data):
            if text:
                for piece in PIECE.findall(text):
                    self.write(piece)
            elif final == "H":
                self.y, self.x = (int(v)-1 for v in args.split(";"))
            elif final == "J":
                self.grid = [[paint.BLANK]*self.w for _ in range(self.h)]
            elif final == "m":
                self.sgr([int(v) for v in args.split(";")])
            elif final in "hl":
                if args == "?25":
                    self.shows_cursor = final == "h"
            else:
                raise AssertionError(f"unexpected sequence {args}{final}")

    def sgr(self, codes):
        i = 0
        while i < len(codes):
            c = codes[i]
            if c == 0:
                self.fg = self.bg = None
                self.attrs = 0
            elif c == 1:
                self.attrs |= 1
            elif c == 4:
                self.attrs |= 2
            elif c in (38, 48):
                colour = "".join(f"{v:02x}" for v in codes[i+2:i+5])
                if c == 38:
                    self.fg = colour
                else:
                    self.bg = colour
                i += 4
            elif c == 49:
                self.bg = None
            i += 1

    def write(self, char):
        k = cells_of(char)
        assert 0 <= self.x and self.x+k <= self.w, f"written past the edge: {char!r} at {self.x},{self.y}"
        row = self.grid[self.y]
        plain = char == " " and not self.attrs & 2
        row[self.x] = (char, None if plain else self.fg, self.bg, 0 if plain else self.attrs)
        if k == 2:
            row[self.x+1] = ("", self.fg, self.bg, self.attrs)
        self.x += k

    def text(self):
        return "\n".join("".join(c[0] for c in row) for row in self.cells)
