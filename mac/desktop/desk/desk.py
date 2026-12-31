"""Herdr home. A full-screen program in a terminal tab, and the entry points of the key bindings.

The sessions come from the same bridge worker that serves the phone. Without it
the home reads Herdr directly, shows less and says so. It always starts.

The loop below only takes input, news and results, and draws. Whatever can take
time runs in hands.py. Whatever decides something passes gate.py.
"""
ANSWER_HERE = True  # False: requests are only shown, without Y and N. Then ↵ is the way to answer them

import os
from pathlib import Path
import plistlib
import re
import select
import signal
import sys
import termios
import time
import tty

# The launcher uses python -I. Load helpers only from the private installation.
sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__" and (len(sys.argv) == 1 or sys.argv[1] == "home"):
    # Returning to an existing tab needs the same focus checks, but none of the drawing code.
    from runtime import open_home
    open_home()
    raise SystemExit

from accounts import Accounts, Manager
import usage_live
from asks import follows, options, read, refusal, said, seal, sound, toggles
from frame import ACCESS
from gate import LIFT, Gate
from glyphs import JOIN
from hands import Hands, Late
from keys import Decoder
from layout import BOARD, REFUSE_IN_WRITING, intact, layout, plan_offer, simple
import live_window
import look as looks
from paint import ESC, width
from phone_page import PhonePage
from plan_page import PlanPage
from remote import Remote, link_status, run_link
from runtime import (
    BASE, KEYS, LABELS, NAMES, OUTCOMES, PANE, SAID, STATES, DeskError, Publisher, Watch, api, clean, collect, compact, current,
    focus, home, launch, list_folder, look, named, open_home, project, quick_state, report, same_folder, snapshot, task_state,
    tell_apart,
    usual_folders,
)
from settings_page import SettingsPage
from sky import Sky
from talk_page import Talks, TalkPage

ERRORS = {"agent_pane_busy": "终端还没准备好，请再试一次",
          "shell_timeout": "新标签页已经打开，但终端还没准备好",
          "agent_not_ready": "新标签页已经打开，请看助手的启动提示",
          "already_starting": "正在打开，请稍等", "kind": "还不支持这个助手",
          "pane_gone": "这个会话已经关闭", "pane_not_found": "这个会话已经关闭",
          "engine": "选好的模型或思考深度现在用不了，按 , 去换一个",
          "folder_gone": "这个目录已经不在了", "no_workspace": "还没有可用的工作区",
          "waiting": "读不了这个目录，换一个试试", "denied": "读不了这个目录，换一个试试",
          "address": "这个地址不能用于 SSH，请检查 SSH 配置",
          "not_started": "首页没有启动成功，请检查 Python 环境"}
SETTLE = 2.5        # seconds that the bridge gets to find the conversation behind a new title
GRACE = 12          # seconds during which the last known cards stay, marked as old
HOLD = 1.0          # how long a delivered answer stays on screen
SMALL = (30, 7)     # below this nothing can be read, so only leaving works
ANSWERS = {"y", "Y", "n", "N", "w", "W", "enter", "yes", "widen", "no", "confirm", "local_prompt", "send_write"}
MOVES = {"up", "down", "left", "right", "pageup", "pagedown"}    # a tab can be part of pasted text
AGAIN = "松开一秒再按"
UNENDED = "粘贴没有结束，按 Esc 继续"
INTERRUPTED = "刚才的粘贴中断了，停一秒，按 ↑ 或 ↓"
MEMORY = 2000       # answered requests that are remembered after they are gone
WRITE_BYTES = 16384  # the bridge's limit for one text answer
NAME_LIMIT = 64      # characters in a conversation name


def open_session(ref, kind, force=False, place=None, how=None):
    """Return to a session, or start one as the user wants new ones. A shell has nothing to choose."""
    return launch(ref, kind, force, place, **(how or {}))


def preferences():
    """Reduced motion, and how long a key may be held before it repeats."""
    def read_plist(name):
        try:
            found = plistlib.loads((BASE/"Library/Preferences"/name).read_bytes())
            return found if isinstance(found, dict) else {}
        except Exception:       # missing, unreadable or damaged: the usual values hold
            return {}
    repeat = read_plist(".GlobalPreferences.plist").get("InitialKeyRepeat")
    repeat = repeat*.015 if type(repeat) in (int, float) and 0 < repeat < 1000 else 0
    return bool(read_plist("com.apple.universalaccess.plist").get("reduceMotion")), max(LIFT, repeat+.15 if repeat else 0)


def moment(value):
    """A time in milliseconds, or None for anything that is not one."""
    return value if type(value) is int and 946_684_800_000 <= value < 4_102_444_800_000 else None


def connect():
    try:
        from bridge_client import BridgeClient
        return BridgeClient()
    except Exception:  # the home must start, whatever is wrong with the bridge
        return None


def phone_link():
    """The way to the program that lets the phone in. It is started quietly when it does not run."""
    try:
        from phone_link import PhoneLink
        return PhoneLink()
    except Exception:
        return None


class Output:
    """The terminal, without ever waiting for it. A frame counts once all of it is gone."""

    def __init__(self, fd):
        self.fd = fd
        self.left = bytearray()

    def write(self, text):
        self.left += text.encode("utf-8", "replace")

    def flush(self):
        while self.left:
            try:
                del self.left[:os.write(self.fd, self.left[:65536])]
            except BlockingIOError:
                return


class Desk:
    def __init__(self, client=None, hands=None, link=None):
        self.client = client
        self.link = link        # what the host of the phone says about itself
        self.status = {}        # and what it has written to its file. An older one has nothing else to say
        self.linked = False     # whether it has ever answered. Then its file is not asked any more
        self.hands = hands or Hands()
        self.gate = Gate()
        self.out = None
        self.landing = None     # a frame of which a part is still on its way
        self.frames = 0         # how many have been painted on which a click means something else
        self.seen = 0           # the last one of them with nothing waiting to be read
        self.aim = None         # the session that was selected on the screen when nothing was waiting
        self.numbers = []       # and the sessions behind the digits
        self.known = {}         # and which conversation every pane held
        self.back = None        # the last visit at the time of that frame
        self.paths = []         # the folders shown in the side column
        self.read = ()          # the failed answers on the last page that was in view
        self.quiet = None       # the silence before the deciding key that is worked on
        self.settled = False    # what is read now was typed for the frame in view
        self.heard = float("-inf")
        self.silent = False     # and it follows a second without any input
        self.clicked = False
        self.barred = False     # a paste broke off. Its rest may still come and look like keys
        self.leaving = False    # another tab is being opened
        self.face = None        # (whose, what was visible, since when it is gone) of the last request in view
        self.swapped = None     # (whose, until when, what is visible): announced, as it looks like the one before
        self.faults = []        # what went wrong without stopping the home
        self.s = {}
        self.s_at = 0           # when the current snapshot was asked for
        self.cards = {}
        self.card_features = ()       # kept with the last cards during a disconnect
        self.disputes = {}      # terminal id -> (the bridge's key, Herdr's key, since when they differ)
        self.doubts = {}        # pane id, or None for all -> when Herdr told of a change that no snapshot shows yet
        self.live = None        # True: current. False: just lost, shown as old. None: no bridge
        self.lost = None
        self.born = time.monotonic()
        self.told = False       # the start is over and the missing bridge was mentioned
        self.joined = 0         # wall clock of the last connection
        self.current_at = 0     # wall clock of the last current data
        self.states = {}        # terminal id -> (conversation, state, began, known, question)
        self.queue = {}         # pane id -> (state, order of arrival)
        self.arrivals = 0
        self.crews = {}         # terminal id -> (conversation, when, workers)
        self.accompanied = None # the sessions that have had Fugato Live, or need none. None: not looked yet
        self.live_recheck = {}
        self.early = set()      # terminals whose conversation was not clear at that first look
        self.beside_at = 0      # not again before this time, when it did not work out
        self.rows = []
        self.picked = ""
        self.spot = 0
        self.steered = False    # the user moved the selection by hand
        self.place_ = None
        self.lastref = ""
        self.previous = None    # the last visit, never the fallback for launches
        self.flows = []         # answers on their way
        self.talks = Talks(self)        # and replies, with what is not sent yet
        self.replies_flag = looks.state() / f"replies-{os.getpid()}"
        self.had_replies = None
        self.fields = False     # whether the terminal was asked to tell Return with Shift from Return
        self.outcomes = []      # answers that did not arrive, or perhaps did not, each with a number n
        self.told_of = 0
        self.answered = {}      # (terminal id, prompt id) that cannot be answered again -> "sent" or "unclear"
        self.ticked = {}        # pane id -> (prompt, option) whose box was just ticked
        self.armed = None
        self.armed_until = 0
        self.picks = {}         # pane id -> (prompt id, option id)
        self.titles = {}
        self.renames = []
        self.mode = "home"
        self.view = ""
        self.query = ""
        self.find = False
        self.lane = None
        self.filter_kind = ""
        self.draft = ""
        self.renaming = ""
        self.rename_for = None
        self.rename_recipient = {}
        self.rename_bound = False
        self.rename_drafts = {}
        self.writing = self.write_for = None
        self.write_draft = ""
        self.write_drafts = {}
        self.forms = {}         # (terminal, conversation, batch) -> answers by question number
        self.write_form = None
        self.folder = BASE
        self.dirs = []
        self.loading = False
        self.dline = self.scroll = self.guide_row = self.first = 0
        self.msg = ""
        self.msg_until = self.next = self.refreshed = 0
        self.files_at = self.inspect_at = 0
        self.active = None      # whether this tab is the open one. None: not known yet
        self.focused = True
        self.dirty = True
        self.cramped, self.height = False, 24
        self.page = self.last = None
        self.drawn = 0
        self.frame = 0
        self.publisher = Publisher()
        self.plan = None
        self.inspected = {}     # pane id -> (what it was, state, when), only without the bridge
        self.stale = False
        self.error_count = 0
        self.handoff = 0
        self.watch = None
        self.watch_retry = 0
        self.manager = Manager()
        # Neither CLI may hold up snapshots, keys or the other service.
        self.usage_hands = {kind: Hands() for kind in usage_live.PERIOD} if hands is None else {}
        self.usage_schedule = usage_live.Schedule()
        self.subpage = None
        self.duo = "auto"
        self.connection = {}
        self.last_action = None
        self.sky = Sky()
        self.reread()
        self.locations = [("主目录", BASE)]
        self.hosts = [], []     # SSH names and saved machines, from the last look

    @property
    def answers(self):
        return ANSWER_HERE

    def reread(self):
        """What was chosen on the page 设置, here or by another program."""
        self.settings = looks.read()
        self.sky.paper = self.settings.get("wallpaper"), looks.opacity(self.settings)

    @property
    def access(self):
        """How new sessions start, in one word."""
        found = {self.settings[kind+".access"] for kind in NAMES}
        return found.pop() if len(found) == 1 else "mixed"

    # ---------- data ----------

    @property
    def now(self):
        return int(time.time()*1000)

    def notify(self, text, seconds=4):
        self.msg = text
        self.msg_until = time.monotonic()+seconds
        self.dirty = True

    def failed(self, error):
        """A job of the background did not work out."""
        self.soon()
        self.notify("Herdr 没有回应，请再试一次" if isinstance(error, (Late, OSError)) else
                    ERRORS.get(str(error), "没有完成，请看目标标签页或再试一次"))

    def trip(self, error):
        """Something here has a fault. The home goes on, and nothing can be answered on a doubtful page."""
        self.faults = (self.faults+[repr(error)])[-20:]
        self.shut()

    def shut(self):
        """Something moved. What was half decided is forgotten, and the next frame has to stand first."""
        self.gate.close()
        self.armed = None

    def doubt(self, pid):
        """Herdr told of a change in this pane, or in any. Until a snapshot shows it, nothing is answered there."""
        self.doubts[pid] = time.monotonic()
        if pid in (None, self.picked):
            self.shut()
            self.dirty = True
        self.soon(.05)

    @property
    def trouble(self):
        """The one quiet line about a missing source."""
        at = time.strftime("%H:%M", time.localtime(self.current_at/1000)) if self.current_at else ""
        if self.stale:
            return "连不上 Herdr，正在重试"+(f"，内容截至 {at}" if at else "")
        if self.live is False:
            return f"正在重新连接，内容截至 {at}"
        if self.live is None and self.told:
            return "暂时读不到请求的内容，按 ↵ 到会话里处理" if self.attention() else "暂时只能看到基本状态"
        return ""

    def saw(self, result):
        """A new snapshot of Herdr: which panes exist, where the user is."""
        asked, s = result
        self.s, self.s_at = s, asked
        self.doubts = {pid: at for pid, at in self.doubts.items() if at > asked}
        self.refreshed = time.monotonic()
        self.stale = False
        self.error_count = 0
        self.opened(s.get("focused_pane_id"))
        self.build()
        if not self.active and (row := self.row(s.get("focused_pane_id"))):
            self.previous = row["who"]
        message = ((current(s, PANE) or {}).get("tokens") or {}).get("hd_page_request", "")
        if self.active and isinstance(message, str) and message and message != self.last_action:
            self.last_action = message
            which = message.split(".", 1)[0]
            if which in ("remote", "accounts", "phone"):
                self.show(which)

    def blind(self, error):
        """Herdr did not answer."""
        self.shut()
        self.stale = self.dirty = True
        self.publisher.epoch += 1
        self.error_count += 1
        self.next = time.monotonic()+min(5, self.error_count)
        if self.s:
            self.build()

    def opened(self, pid):
        """The user went to this pane."""
        was, self.active = self.active, pid == PANE
        here = next((p for p in self.s.get("panes", []) if p.get("pane_id") == pid), None)
        if not self.active and here and not home(here):
            if self.lastref != pid:
                self.place_ = None
            self.lastref = pid
            self.previous = here.get("who")     # a fresh snapshot gets its identities in build
        if was != self.active:
            self.shut()
            self.dirty = True
            if not self.active:
                self.set_fields(False)
                if was:
                    self.clear()
            self.follow()
        if self.active and not was:
            self.steered = False

    def read_files(self, now=False):
        """Accounts and phone status, from files that other programs write."""
        def work(manager):
            if now:
                manager.reload(True)
            manager.poll()
            return link_status()

        def then(status):
            self.status = status
            self.reread()
            self.connect()

        if now or time.monotonic() >= self.files_at:
            busy = self.manager.worker or self.hands.busy("switch")
            self.files_at = time.monotonic()+(.5 if busy else 5 if self.active else 30)
            self.hands.ask("files", work, self.manager, then=then, failed=lambda _: None, again=now)

    def refresh_usage(self, kind=None, age=10):
        if kind is None:
            for service in usage_live.PERIOD:
                self.refresh_usage(service, age)
            return

        def finished(fetched):
            self.manager.refreshing.discard(kind)
            self.usage_schedule.observed(kind, fetched)
            self.read_files(True)
            self.dirty = True

        hand = self.usage_hands.get(kind)
        if hand and hand.ask("usage", usage_live.refresh, kind, age, then=finished, again=age == 10,
                             failed=lambda _: finished(0), limit=usage_live.LIMIT[kind]+2):
            self.manager.refreshing.add(kind)
            self.dirty = True

    def connect(self):
        """What is known about the phone: from the host itself, or from its file."""
        online = self.link is not None and self.link.online
        self.linked = self.linked or online
        facts = self.link.state if online else {} if self.linked else self.status
        if facts != self.connection:
            self.connection = dict(facts)
        self.dirty = True

    def phone_news(self):
        """The host of the phone has said something, or it came or went. Nobody is told: the page shows it."""
        if self.link is not None and self.link.pump():
            self.connect()
            if isinstance(self.subpage, PhonePage):
                self.subpage.news()

    def news(self):
        """Take what the bridge has sent."""
        if not self.client or not self.client.pump():
            return
        said = lambda: {tid: (c.get("state"), c.get("key"), c.get("folder")) for tid, c in self.cards.items()}
        before = said()
        self.take()
        self.dirty = True
        if said() != before or self.live and any(r.get("desk_pending") for r in self.rows):
            self.soon(.05)
        if self.s:
            self.build()

    def take(self):
        """The bridge's sessions, or the last ones for a while after it was lost.

        A new worker sends an empty list before it has looked at Herdr.
        """
        client = self.client
        empty = not any(not home(p) for p in self.s.get("panes", []))
        ready = bool(client and client.online and (client.sessions or empty))
        now = time.monotonic()
        if ready:
            if not self.live:
                self.shut()
                self.joined = self.now
            if self.live is None:
                self.queue.clear()      # now it is known how long everything has been waiting
            self.live, self.lost = True, None
            self.current_at = self.now
            before = self.cards
            self.card_features = getattr(client, "features", ())
            self.cards = {c["id"]: c for c in client.sessions if isinstance(c, dict) and isinstance(c.get("id"), str)}
            for p in self.rows:
                tid = p.get("terminal_id")
                if tid in before and before[tid].get("folder") != self.cards.get(tid, before[tid]).get("folder"):
                    self.doubt(p["pane_id"])
        elif self.live is not None:
            if self.live:
                self.shut()
            self.lost = self.lost or now
            self.live = False if now-self.lost < GRACE else None
            if self.live is None:
                self.cards = {}

    def starting(self):
        return bool(self.client) and time.monotonic()-self.born < 3

    def state_of(self, p):
        """Herdr's word for a pane, with what the background has found out about its process."""
        found = self.inspected.get(p["pane_id"])
        quick = quick_state(p)
        if self.live is None and not self.starting() and found and found[0] == self.shape(p, quick):
            return found[1]
        return quick

    @staticmethod
    def shape(p, quick):
        return p.get("terminal_id"), p.get("agent"), quick

    def inspect(self, now):
        """Without the bridge: look at one process at a time, never more than four in a second."""
        if self.live is not None or self.starting() or not self.s or now < self.inspect_at:
            return
        self.inspect_at = now+.25
        due = None
        for p in self.rows:
            quick = quick_state(p)
            if p["kind"] and quick != "booting":
                found = self.inspected.get(p["pane_id"])
                at = found[2] if found and found[0] == self.shape(p, quick) else 0
                if due is None or at < due[0]:
                    due = at, p, quick
        if due is None or now-due[0] < 5:
            self.inspect_at = now+1 if due is None else max(now+.25, due[0]+5)
            return
        _, p, quick = due

        def then(state, pid=p["pane_id"], shape=self.shape(p, quick)):
            before = self.inspected.get(pid)
            self.inspected[pid] = (shape, state if state in STATES else quick, time.monotonic())
            if self.live is None and (not before or before[1] != state):
                self.build()

        self.hands.ask("inspect", task_state, dict(p), then=then, failed=lambda _: then(quick))

    def build(self):
        """Rows for the screen: Herdr's panes, with what the bridge knows about them."""
        s = self.s
        self.take()
        working = {r["who"] for r in self.rows if r["card"].get("turn", r["state"]) == "working"}
        rows = collect(s, self.state_of)
        for p in rows:
            before = p["state"], p["raw"], p["desk_title"], p["folder"]
            try:
                self.describe(p, self.card_of(p))
            except (KeyError, TypeError, ValueError, AttributeError):
                # One card that cannot be read must not take the others with it.
                p["state"], p["raw"], p["desk_title"], p["folder"] = before
                self.describe(p, {})
        self.forget({p["pane_id"] for p in rows}, {p.get("terminal_id") for p in rows})
        places = {}
        for p in rows:
            places.setdefault(p["folder"], set()).add(p["project"])
        tabs = [p["tab_label"] for p in rows]
        for p in rows:
            if len(places[p["folder"]]) > 1:
                p["folder"] = tell_apart(p["project"], places[p["folder"]])
            p["spot"] = "标签 "+p["tab_label"] if tabs.count(p["tab_label"]) == 1 and p["tab_label"] else "窗格 "+p["pane_id"]
        for p in sorted(rows, key=lambda p: p["since"] or 0):
            old = self.queue.get(p["pane_id"])
            key = (p["state"], p["key"], p["since"]) if p["state"] == "needs_you" else p["state"]
            if not old or old[0] != key:
                self.arrivals += 1
                self.queue[p["pane_id"]] = (key, self.arrivals)
        for r in rows:
            if r["who"] in working and r["card"].get("turn", r["state"]) in ("idle", "done"):
                self.usage_schedule.ended(r["kind"], time.monotonic())
        self.rows = rows
        alive = {p["pane_id"] for p in rows}
        if not self.lastref or self.lastref not in alive:
            anchor = current(s, PANE)
            near = next((p for p in rows if anchor and p["workspace_id"] == anchor["workspace_id"]
                         and project(p) == project(anchor)), None)
            self.lastref = (near or (rows[0] if rows else {})).get("pane_id", "")
        self.validate_selection()
        if isinstance(self.subpage, PlanPage):
            self.subpage.update()
        if self.gate.mark and self.current_consent() != self.gate.mark[2]:
            self.shut()             # news about what is on the screen
        need, work, _ = self.groups(everything=True)
        waiting = sum(not (p["flow"] and p["flow"]["phase"] == "done") for p in need)
        self.sky.update([dict(id=p["pane_id"], kind=p["kind"], state=p["state"], unread=p["unread"], place=p["order"],
                              stamp=(p["line"], p["card"].get("lastItem")), crew=self.herd(p)) for p in rows],
                        waiting, len(work), self.live is False or self.stale)
        if not self.moving() or not self.page.sky:
            self.sky.arrive()
        self.plan = report(s, rows, self.lastref or None)
        self.publish()
        self.accompany()
        self.dirty = True

    def accompany(self):
        """Fugato Live opens once beside a Codex or Antigravity session in view, when workers start there. Claude Code shows
        its own. What was already running when the home came opens nothing, and what was closed stays closed."""
        if self.stale:
            return
        focused = next((p for p in self.s["panes"] if p["pane_id"] == self.s.get("focused_pane_id")), {})
        now = time.monotonic()
        self.live_recheck = {k: t for k, t in self.live_recheck.items() if t > now}

        def recover(action, *args):
            # Don't repeat a stalled check on every home refresh. A new ticket can try at once.
            if args not in self.live_recheck and self.hands.ask("live-"+action, live_window.change, action, *args):
                self.live_recheck[args] = now+live_window.RENEW

        for pid in self.s.get("live_cleanup", ()):
            recover("clean", pid)
        for pid, ticket in self.s.get("live_restore", {}).items():
            if pid in self.s.get("live_auto", ()):
                p = next((p for p in self.rows if p["pane_id"] == pid), None)
                if (not p or p["unsure"] or self.settings["fugato"] != "on"
                        or p["tab_id"] != focused.get("tab_id") or not self.has_room(p)):
                    continue
            recover("restore", pid, ticket)
        if not self.live:
            return

        def active(p):
            crew = p["crew"] or {}
            return crew.get("running", 0)+crew.get("waiting", 0)

        def conversation(p):
            ref = p.get("agent_session")
            if isinstance(ref, dict) and isinstance(ref.get("value"), str) and ref["value"]:
                return p["kind"], ref["value"]
            return p["who"]

        if self.accompanied is None:
            self.accompanied = {conversation(p) for p in self.rows if not p["unsure"] and active(p)}
            self.failed_beside = set()
            self.early = {p["terminal_id"] for p in self.rows if p["unsure"]}
        owners = set(self.s.get("companions", {}).values()) | set(self.s.get("live_closed", ()))
        for p in self.rows:
            if p["pane_id"] in owners:
                self.accompanied.add(conversation(p))
            if p["terminal_id"] in self.early and not p["unsure"]:
                self.early.discard(p["terminal_id"])
                if active(p):
                    self.accompanied.add(conversation(p))
        for p in self.rows:
            who = conversation(p)
            if (who in self.accompanied or p["kind"] not in ("codex", "agy") or p["unsure"] or self.settings["fugato"] != "on"
                    or who in self.failed_beside or p["pane_id"] in self.s.get("live_restore", {})
                    or not active(p) or p["tab_id"] != focused.get("tab_id")
                    or time.monotonic() < self.beside_at or not self.has_room(p)):
                continue

            def then(done, who=who):
                if done in ("opened", "there", "closed"):
                    self.accompanied.add(who)
                elif done == "failed_boot":
                    self.failed_beside.add(who)
                else:
                    self.beside_at = time.monotonic()+(4 if done == "starting" else 3)
            self.hands.ask("beside", live_window.beside, p["pane_id"], p["terminal_id"], p["kind"], (p.get("agent_session") or {}).get("value"),
                           then=then, failed=lambda _, then=then: then("failed"))

    def has_room(self, p):
        for page in self.s.get("layouts") or []:
            for pane in page.get("panes") or []:
                if pane.get("pane_id") == p["pane_id"]:
                    where = live_window.placement(pane["rect"]["width"], pane["rect"]["height"])
                    return bool(where) and where[0] == "right" and not page.get("zoomed")
        return False

    def publish(self):
        """Tell the sidebar, in turns, and again when there was something new meanwhile."""
        if self.plan is None or self.stale or self.hands.busy("report"):
            return
        plan, self.plan = self.plan, None

        def then(more):
            if more and self.plan is None:
                self.plan = plan
            self.publish()

        self.hands.ask("report", self.publisher.push, plan, then=then, failed=lambda _: None, limit=5)

    def forget(self, panes, terminals):
        """Nothing is remembered about panes and conversations that are gone."""
        for store in (self.picks, self.queue, self.titles, self.ticked, self.inspected):
            for pid in [k for k in store if k not in panes]:
                del store[pid]
        for store in (self.states, self.crews, self.disputes, self.talks.read):
            for tid in [k for k in store if k not in terminals and k not in self.cards]:
                del store[tid]
        for tid in [k for k, v in self.crews.items() if v[0] != self.cards.get(k, {}).get("key") or
                    time.monotonic()-v[1] > 120]:
            del self.crews[tid]
        if len(self.answered) > MEMORY:
            # What can still be on the screen, or has an open end, never leaves this list.
            live = {(tid, (c.get("prompt") or {}).get("id")) for tid, c in self.cards.items() if isinstance(c.get("prompt"), dict)}
            live |= {(x["tid"], x["id"]) for x in self.flows+self.outcomes}
            for key in [k for k in self.answered if k not in live][:len(self.answered)-MEMORY]:
                del self.answered[key]

    def card_of(self, p):
        """Use the bridge card for the conversation verified for this pane."""
        tid = p.get("terminal_id")
        card = self.cards.get(tid) if self.live is not None else None
        p["unsure"] = False
        if p.get("desk_pending"):
            p["unsure"] = True
            return {}
        if not card:
            return {}
        key = card.get("key")
        if key == p["key"]:
            self.disputes.pop(tid, None)
            return card
        # One of the two is behind. One new snapshot is asked for. After that only news can settle it.
        digest = isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key)
        found = digest and card.get("agent") == p["kind"] == "codex" and not named(p)
        mine = (p["key"], p.get("terminal_title_stripped")) if found else p["key"]
        if self.disputes.get(tid, ())[:2] != (key, mine):
            self.disputes[tid] = key, mine, time.monotonic()
            self.soon()
        since = self.disputes[tid][2]
        p["unsure"] = self.s_at < since
        if p.get("desk_session"):
            p["unsure"] = True
            return {}
        if found:
            # Codex behind its shared server does not tell Herdr what it talks about. The bridge finds it out by the
            # title. After another title it gets the time to look again, before anything of the card can be answered.
            p["unsure"] = self.s_at < since+SETTLE
            if p["unsure"]:
                self.soon(max(.05, since+SETTLE+.05-time.monotonic()))
                return {k: v for k, v in card.items() if k != "prompt"}
            p["key"] = key
            return card
        if card.get("agent") == (p["kind"] or "shell") and isinstance(key, str) and not digest:
            # Before an agent has named its conversation, the bridge makes up a key of its own.
            return {k: v for k, v in card.items() if k != "prompt"}
        return {}

    def describe(self, p, card):
        """Add the bridge's knowledge to one pane, in the words the screen uses."""
        pid, tid = p["pane_id"], p.get("terminal_id")
        p["card"] = card
        p["prompt"] = p["crew"] = p["flow"] = None
        p["live"] = self.live is not False and not self.stale
        p["who"] = pid, p["key"]        # what an answer and its receipt belong to
        p["torn"] = bool(card) and not same_folder(card.get("folder"), p["project"])
        p["unread"] = p["raw"] == "done"
        if card:
            state = card["state"]
            if state not in LABELS:
                raise ValueError(state)
            p["state"] = "working" if p["raw"] == "booting" else state
            if p["raw"] != "booting" and STATES[p["raw"]] != p["state"]:
                p["raw"] = {"needs_you": "blocked"}.get(p["state"], p["state"])
            if p["state"] == "needs_you" and sound(card.get("prompt")):
                p["prompt"] = card["prompt"]
            p["crew"] = {k: int(v) for k, v in (card.get("crew") or {}).items()} or None
            if card.get("title") and not p["named"]:
                p["desk_title"] = clean(card["title"])
        p["unread"] = p["unread"] and p["state"] in ("done", "idle") and \
            not (card and self.talks.read.get(tid) == self.talks.result(card))
        pending = self.titles.get(pid)
        if pending and pending["target"] == (tid, p["who"]):
            p["desk_title"] = pending["draft"].strip()
        p["title"] = p["desk_title"]
        p["since"], p["at"] = self.times(p, card)
        # The next question of the same session is more useful than the receipt of the last one.
        mine = [f for f in self.flows if f["who"] == p["who"] and (not p["prompt"] or p["prompt"]["id"] == f["id"])]
        if mine:
            flow = mine[-1]
            p["flow"], p["state"], p["prompt"], p["since"] = flow, "needs_you", flow["prompt"], flow["since"]
        self.settle_pick(p)
        p["form"] = self.form(p) if p["prompt"] else None
        activity, preview = clean(card.get("activity") or ""), clean(card.get("preview") or "")
        if not any(c.isalnum() for c in preview):
            preview = ""
        busy = p["crew"] and p["crew"].get("running", 0)+p["crew"].get("waiting", 0)
        result = card.get("outcome")
        p["outcome"] = result if result in OUTCOMES and p["state"] in ("idle", "done") else None
        if p["state"] == "working":
            line = activity or ("正在启动" if p["raw"] == "booting" else "")
            if busy and "worker" not in line:
                line = f"{busy} 个 worker"+("，"+line if line else "")
            line = line or preview
        elif p["state"] == "shell":
            line = "" if compact(project(p)).strip("~/") in ("", p["folder"]) else clean(compact(project(p)))
        elif p["state"] == "stopped":
            line = "输入 fg 回到前台"
        else:
            line = preview or activity
        if p["state"] in ("done", "idle") or p["state"] == "working" and card.get("turn") == "idle":
            background = card.get("background")
            if type(background) is int and background > 0:
                line = f"后台 {background} 个"+("，"+line if line else "")
            if result in OUTCOMES:
                p["unread"] = False
                line = OUTCOMES[result]+("，"+line if line else "")
        draft = self.talks.draft(tid)
        p["line"] = "草稿："+draft if draft else line
        p["asks"] = " ".join(read(seal(p["prompt"])).summary.split()) if p["prompt"] else ""
        before = self.row(pid) if self.live is False else None      # a short loss takes the prompts, not the order
        p["optional"] = bool(p["prompt"] and p["prompt"].get("optional") is True or
                             p["state"] == "needs_you" and before and before.get("optional"))

    def settle_pick(self, p):
        """A new prompt starts at its first option. Only a list whose box was just ticked keeps the place."""
        pid, prompt = p["pane_id"], p["prompt"]
        if not prompt or p["flow"]:
            return
        ticked = self.ticked.get(pid)
        if ticked and ticked[0]["id"] != prompt["id"]:
            del self.ticked[pid]
            if ticked[2] == p["who"] and follows(ticked[0], prompt):
                self.picks[pid] = (prompt["id"], ticked[1])
        if pid in self.picks and self.picks[pid][0] != prompt["id"]:
            del self.picks[pid]

    def times(self, p, card):
        """When this state began. A new worker only knows states from its own start on."""
        if not card:
            return None, None
        tid, began, last = p.get("terminal_id"), moment(card.get("stateAt")), moment(card.get("lastAt"))
        if began is None:
            return last, last
        old = self.states.get(tid)
        question = (p.get("prompt") or {}).get("fp"), began, self.joined
        same = old and old[:2] == (card.get("key"), card["state"])
        if same and (card["state"] != "needs_you" or began == old[4][1]
                     or self.joined != old[4][2] and question[0] == old[4][0]):
            began, known = min(began, old[2]), old[3] or began > self.joined+4000
        else:
            known = bool(same) or began > self.joined+4000 or card["state"] == "needs_you" and began < self.joined
        if card["state"] == "needs_you" and not known and last:
            # A later tool result doesn't move an already waiting question.
            began, known = min(began, last), True
        self.states[tid] = (card.get("key"), card["state"], began, known, question)
        if card["state"] == "needs_you":
            return (began if known else last), last
        return (began if known else None), last or (began if known else None)

    def crew(self, row):
        """The workers of the selected session, running ones first. Only what is current."""
        if not row or not row["crew"] or self.live is None or not self.client:
            return []
        tid, now = row["terminal_id"], time.monotonic()
        got = self.client.crew(tid)
        if isinstance(got, dict) and isinstance(got.get("workers"), list):
            good = [w for w in got["workers"] if isinstance(w, dict) and isinstance(w.get("name"), str)
                    and w.get("state") in ("running", "waiting", "done", "failed", "stopped")]
            self.crews[tid] = (row["key"], now, good)
        key, at, workers = self.crews.get(tid, (None, 0, []))
        if key != row["key"] or now-at > 5:
            return []
        order = dict(running=0, waiting=1)
        return sorted(workers, key=lambda w: order.get(w["state"], 2))

    def herd(self, p):
        """Which animals follow this session. How many comes from the card, of which kind from the last look."""
        counts = p["crew"] or {}
        known = self.crews.get(p.get("terminal_id"))
        if known and counts and known[0] == p["key"]:
            order = dict(running=0, waiting=1)
            return sorted(({"state": w["state"], "backend": w.get("backend")} for w in known[2]),
                          key=lambda w: order.get(w["state"], 2))
        return [dict(state=state, backend="codex") for state in ("running", "waiting", "done")
                for _ in range(min(5, counts.get(state, 0)))]

    # ---------- what is on the list ----------

    def groups(self, everything=False):
        out = [[], [], []]
        for p in (self.rows if everything else self.matches()):
            out[{"needs_you": 0, "working": 1}.get(p["state"], 2)].append(p)
        arrival = lambda p: self.queue[p["pane_id"]][1]
        # What holds up the work comes first, then what can wait. Within each of them first come, first shown.
        out[0].sort(key=lambda p: (p["optional"], arrival(p)))
        out[1].sort(key=arrival)
        out[2].sort(key=lambda p: (-(p["at"] or 0), arrival(p)))
        return out

    def matches(self):
        terms = self.query.casefold().split() if self.view != "dirs" else []
        near = {p["pane_id"] for p in self.in_place(self.filter_kind)} if self.filter_kind else None
        for p in self.rows:
            if self.lane is not None and {"needs_you": 0, "working": 1}.get(p["state"], 2) != self.lane:
                continue
            if near is not None and p["pane_id"] not in near:
                continue
            if not terms:
                yield p
                continue
            text = " ".join([p["title"], p["line"], p["asks"], compact(project(p)), p["space"], p["kind"], p["other"],
                             p["tab_label"], LABELS[p["state"]], NAMES.get(p["kind"], "终端")]).casefold()
            if all(t in text for t in terms):
                yield p

    def filtered(self):
        return [p for group in self.groups() for p in group]

    def filtering(self):
        return self.lane is not None or bool(self.filter_kind or self.query)

    @property
    def only_alert(self):
        return self.lane == 0

    def attention(self):
        return [p for p in self.rows if p["state"] == "needs_you"]

    def listing(self):
        """The phone layout shows one column while something is searched or typed."""
        return bool(self.find or self.renaming or self.filtering())

    def ref(self):
        return current(self.s, self.lastref) or current(self.s, PANE) or current(self.s) or {}

    def place(self):
        """The folder in which something new starts."""
        return self.place_ or project(self.ref())

    def anchor(self):
        ref, place = self.ref(), self.place()
        if project(ref) == place:
            return ref
        near = [p for p in self.rows if project(p) == place]
        return next((p for p in near if p["workspace_id"] == ref.get("workspace_id")), near[0] if near else {})

    def context(self):
        """One pane and one folder for everything that is started from here."""
        place = self.place()
        return dict(self.anchor() or self.ref(), cwd=place, foreground_cwd=place)

    def in_place(self, kind):
        ref, place = self.anchor(), self.place()
        return [p for p in self.rows if p["kind"] == kind and p["workspace_id"] == ref.get("workspace_id")
                and project(p) == place]

    in_project = in_place

    def places(self):
        """Folders that are in use, then the usual ones."""
        found, seen, here = [], set(), Path(self.place())
        for path in [here]+[Path(project(p)) for p in self.rows]:
            if path not in seen and (path != BASE or path == here):
                found.append((clean(path.name or "/"), path))
                seen.add(path)
        return found+[(n, path) for n, path in self.locations if path not in seen]

    def validate_selection(self):
        hits = self.filtered()
        ids = [p["pane_id"] for p in hits]
        before, held = self.picked, next((p for p in hits if p["pane_id"] == self.picked and p["flow"]), None)
        if not self.steered and not held and not self.renaming:
            first = next((p for p in hits if p["pane_id"] == before and self.being_read(p)), None) or \
                next((p for p in hits if p["state"] == "needs_you"), None)
            last = next((p for p in hits if p["pane_id"] == self.lastref), None)
            self.picked = (first or last or (hits[0] if hits else {})).get("pane_id", "")
        elif self.picked not in ids:
            self.picked = ids[min(self.spot, len(ids)-1)] if ids else ""
        if self.picked != before:
            self.shut()
        self.spot = ids.index(self.picked) if self.picked in ids else 0
        return hits

    def being_read(self, p):
        """A request that can wait and is spelled out before the user's eyes. One that comes first leaves it there."""
        return bool(p["optional"] and p["prompt"] and self.visible() and self.face
                    and self.face[0] == (p["who"], p["prompt"]["id"]) and self.face[2] is None)

    def follow(self):
        """Ask for workers only while somebody can see them: in the page that was drawn last, in front."""
        if self.client and self.talking():
            # Somebody can read it without the focus, but not behind another tab.
            self.client.watch(self.subpage.tid if self.active is not False and not self.stale else None, whole=True)
        elif self.client:
            row = self.page and self.page.crew_of and self.row(self.page.crew_of)
            self.client.watch(row["terminal_id"] if row and self.visible() else None)

    def set_fields(self, on):
        """Ask the terminal for extended keys only while the reply line is open, and leave it at once."""
        on = bool(on)
        if on != self.fields and self.out:
            self.fields = on
            self.out.write(ESC+(">1u" if on else "<u"))
            self.out.flush()

    def clear(self):
        self.shut()
        self.subpage = None
        self.set_fields(False)
        self.writing = None
        self.view = self.renaming = self.draft = self.query = self.filter_kind = self.msg = ""
        self.find = self.loading = False
        self.lane = None
        self.first = self.guide_row = 0
        self.validate_selection()
        self.dirty = True

    def talking(self):
        return isinstance(self.subpage, TalkPage)

    def open_talk(self, row):
        """The latest answer of a session, and a line to reply. The list behind it stays as it is."""
        if not row:
            return
        if not row["kind"]:
            self.notify("这里没有助手的回答，按 ↵ 打开" if row["other"] else "终端没有回答可看，按 ↵ 打开")
            return
        self.shut()
        self.picked, self.steered, self.find = row["pane_id"], True, False
        self.validate_selection()
        self.msg = ""
        self.view, self.subpage = "talk", TalkPage(self, row)

    def close_talk(self):
        self.shut()
        self.gate.press(time.monotonic())   # a letter of the reply that is still held down answers nothing
        self.view, self.subpage, self.msg = "", None, ""
        self.set_fields(False)
        self.build()

    def show(self, which):
        self.clear()
        self.view = which
        self.subpage = (Remote(self) if which == "remote" else PhonePage(self) if which == "phone" else
                        SettingsPage(self) if which == "settings" else
                        Accounts(self.manager, self))
        self.dirty = True

    def soon(self, delay=0.0):
        self.next = min(self.next, max(time.monotonic()+delay, self.refreshed+.25))

    def row(self, pid):
        return next((p for p in self.rows if p["pane_id"] == pid), None)

    # ---------- answers ----------

    def visible(self):
        return self.active is True and self.focused and not self.stale

    def answering(self, row):
        """Whether this request can be answered from here, or why not."""
        prompt = row["prompt"]
        if not self.answers or prompt.get("more") or not (options(prompt) or prompt.get("freeText") is True):
            return "elsewhere"
        if self.find or self.renaming:
            return "typing"
        known = self.answered.get((row["terminal_id"], prompt["id"]))
        if row["flow"] or known:
            return "unclear" if known == "unclear" and not row["flow"] else "answered"
        if self.live is False or self.stale:
            return "offline"
        if self.swapped and self.swapped[0] == (row["who"], prompt["id"]):
            return "swapped"
        return "open" if self.live and self.client and self.client.online else "typing"

    def pick(self, row):
        """Which option is chosen. A new prompt starts at its first one."""
        prompt = row["flow"]["prompt"] if row["flow"] else row["prompt"]
        known = self.picks.get(row["pane_id"])
        if not known or known[0] != prompt["id"]:
            if not row.get("form") or not (choice := row["form"]["current"].get("option")):
                return 0
            known = prompt["id"], choice
        return next((i for i, o in enumerate(options(prompt)) if o["id"] == known[1]), 0)

    def is_armed(self, row):
        """Whether the wider permission was asked for a moment ago, and only its second press is missing."""
        if not self.armed or time.monotonic() >= self.armed_until:
            return False
        prompt = row["prompt"]
        picks = options(prompt)
        return bool(picks) and self.armed == (row["who"], prompt["id"], picks[self.pick(row)]["id"])

    def mark(self, row):
        """All that makes a request on the screen this one and no other."""
        if not row or not row["prompt"] or row["flow"] or row["pane_id"] != self.picked:
            return None
        if row["pane_id"] in self.doubts or None in self.doubts or self.answering(row) != "open":
            return None
        prompt, no = row["prompt"], refusal(row["prompt"])
        mark = (*row["who"], row["title"], row["folder"], row["project"], row["card"].get("folder"),
                prompt["id"], prompt["fp"], seal(prompt))
        if self.writing:
            return ("write", *mark) if self.writing == self.write_binding(row) else None
        picks = options(prompt)
        chosen = picks[self.pick(row)]["id"] if picks else None
        return ("ask", *mark, chosen, no and no["id"], self.is_armed(row)) if picks or no else None

    def current_consent(self):
        """What a deciding key would do by the data of this moment."""
        if self.leaving:
            return None
        if self.subpage is not None:
            return self.subpage.consent()
        return self.mark(self.row(self.picked)) if not self.view else None

    def decide(self, wide=False):
        """The one gate. True only for a deliberate press on a page that the user has in view, that has
        stood still, and that still says what the data say. wide: a second click for more rights."""
        page, quiet = self.last, self.quiet
        self.quiet = None       # one press decides one thing
        if quiet is None or not page or not (page.consent or page.ask) or not self.visible():
            return False
        if self.leaving:
            self.notify("正在打开，请稍等", 2)
            return False
        if self.barred:
            self.notify(INTERRUPTED)
            return False
        mark = self.current_consent()
        if self.landing is None and mark is not None and mark == page.consent and \
                self.gate.open((*size(), mark, page.place), time.monotonic(), quiet, wide):
            return True
        self.notify(AGAIN, 2)   # a key without any effect looks broken
        return False

    def turn_option(self, step):
        ask = self.last and self.last.ask
        row = ask and self.row(ask["pane"])
        if not ask or len(ask["picks"]) < 2 or not row or not row["prompt"] or row["prompt"]["id"] != ask["prompt"]["id"]:
            return False
        self.set_pick(row, ask["picks"][(self.pick(row)+step) % len(ask["picks"])])
        return True

    def set_pick(self, row, oid):
        self.shut()
        self.picks[row["pane_id"]] = (row["prompt"]["id"], oid)
        self.dirty = True

    def answer(self, accept, widen=False):
        """Answer the request that is on the screen. Every way to answer ends here. widen: the second step."""
        row, pressed = self.row(self.picked), self.quiet is not None
        armed = bool(row and row["prompt"] and self.is_armed(row))
        if accept and armed != widen:
            return              # more rights are given with a key of its own, which means nothing else
        if not self.decide(widen and self.clicked):
            if pressed and not (row and row["prompt"]):
                self.notify("先选中一个请求" if self.attention() else "现在没有要回答的请求", 2)
            elif pressed and not self.answers:
                self.notify("按 ↵ 到会话里回答", 2)
            return
        prompt = row["prompt"]
        picks = options(prompt)
        if accept and not picks:
            return
        option = picks[self.pick(row)] if accept else refusal(prompt)
        if not option:
            self.notify("这个请求没有拒绝的选项，按 ↵ 到会话里处理")
            return
        self.shut()
        self.dirty = True
        if accept and option["role"] == "accept_more" and not armed:
            self.armed, self.armed_until = (row["who"], prompt["id"], option["id"]), time.monotonic()+8
            self.notify("这个选项放宽了权限，按 W 确认", 8)
            return
        self.send_answer(row, said(prompt, option), option=option["id"], quick=toggles(option))

    def form(self, row):
        prompt = row["prompt"]
        batch = prompt.get("batch")
        if not (isinstance(batch, str) and batch and prompt.get("assurance") == "bound" and prompt["kind"] == "choice"):
            return
        step = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", prompt.get("step") or "")
        if not step:
            return
        at, total = map(int, step.groups())
        if at > total or total < 2:
            return
        key = row["terminal_id"], row["who"], batch
        # A restarted worker makes new batch and prompt ids. Its fingerprint still covers the
        # request, every question and this step. It can restore a draft, never authorize a send.
        if key not in self.forms and not row["flow"]:
            previous = next((k for k, steps in self.forms.items() if k[:2] == key[:2]
                             and prompt["fp"] in steps.get(at, {}).get("fps", ())), None)
            if previous:
                self.forms[key] = self.forms.pop(previous)
        steps = self.forms.get(key, {})
        current = steps.get(at)
        if current and prompt["fp"] not in current["fps"]:
            if current.get("boxes") and follows(current["boxes"], prompt):
                current["fps"].add(prompt["fp"])
            else:
                current = None
        return dict(key=key, at=at, total=total, steps=steps, current=current or dict(fps={prompt["fp"]}))

    def keep_answer(self, form, **values):
        form["current"].update(values)
        self.forms.setdefault(form["key"], form["steps"])[form["at"]] = form["current"]

    @staticmethod
    def write_binding(row):
        prompt = row and row["prompt"]
        if prompt and prompt.get("freeText") is True:
            if prompt["kind"] == "plan":
                return row["who"], prompt["id"], prompt["fp"], seal(prompt)
            return row["who"], prompt["id"], prompt["fp"]

    def begin_write(self):
        row, page = self.row(self.picked), self.last
        bound = self.write_binding(row)
        if (not bound or not page or not page.ask or not page.offers("write")
                or page.whose != (row["who"], row["prompt"]["id"])
                or seal(page.ask["prompt"]) != seal(row["prompt"]) or self.answering(row) != "open"):
            return False
        self.shut()
        if self.write_for != bound:
            if self.write_for and self.write_draft and not self.write_form:
                self.write_drafts[self.write_for] = self.write_draft
                if len(self.write_drafts) > 64:
                    self.write_drafts.pop(next(iter(self.write_drafts)))
            self.write_form = row.get("form")
            self.write_draft = self.write_form["current"].get("text", "") if self.write_form else self.write_drafts.pop(bound, "")
        self.writing = self.write_for = bound
        self.steered = True

    def cut_off(self):
        """The question that is being answered has gone, or another one stands in its place."""
        return self.writing is not None and self.write_binding(self.row(self.picked)) != self.writing

    def edit_write(self, key, typed=None):
        if key == "esc":
            self.shut()
            self.writing = None
        elif self.cut_off():
            if key not in ("enter", "send_write"):
                return False        # it stays as it was, to be read
            self.notify("请求已更换，按 Esc 关闭")
        elif key in ("enter", "send_write"):
            row = self.row(self.picked)
            approval = row["prompt"]["kind"] == "approval"
            if not self.write_draft.strip():
                self.notify("请先填写原因" if approval else "请先填写回答")
            elif self.decide():
                text = self.write_draft
                self.writing = None
                picks = [o["id"] for o in row["prompt"]["options"] if o.get("checked") is True]
                fields = {"options": picks} if picks else {}
                self.send_answer(row, REFUSE_IN_WRITING if approval else "发送回答", text=text, **fields)
        elif typed is not None:
            more = "".join(c if c.isprintable() else " " if c.isspace() else "" for c in typed.replace("\r\n", "\n"))
            if len((self.write_draft+more).encode()) > WRITE_BYTES:
                self.notify("内容太长，没有粘贴")
            else:
                self.write_draft += more
        elif key == "back":
            self.write_draft = self.write_draft[:-1]
        elif key == "clearline":
            self.write_draft = ""
        elif len(key) == 1 and key.isprintable():
            if len((self.write_draft+key).encode()) <= WRITE_BYTES:
                self.write_draft += key
        else:
            return False
        if self.writing and self.write_form and not self.cut_off():
            self.keep_answer(self.write_form, text=self.write_draft, answer="", option=None)
        self.dirty = True
        return True

    def send_answer(self, row, words, quick=False, **fields):
        self.shut()
        if isinstance(self.subpage, PlanPage):
            self.view, self.subpage = "", None
        self.msg = ""
        prompt = row["prompt"]
        tid = row["terminal_id"]
        form = row.get("form")
        if form:
            choice = next((o for o in prompt["options"] if o["id"] == fields.get("option")), None)
            ends = choice and choice.get("endsBatch") is True
            if ends:
                words = "取消整张表" if choice is refusal(prompt) else "拒绝整张表"
            elif quick:
                self.keep_answer(form, boxes=prompt)
            else:
                checked = [o["label"] for o in prompt["options"] if o.get("checked") is True]
                if "text" in fields:
                    checked.append(fields["text"])
                    form["current"]["text"] = fields["text"]
                answer = "、".join(checked) or choice["label"]
                self.keep_answer(form, answer=answer, option=fields.get("option"))
            form["ends"] = not quick and (ends or form["at"] == form["total"])
        self.answered[tid, prompt["id"]] = "sent"
        self.forgive(row["who"], prompt["id"])
        if quick:
            self.ticked[row["pane_id"]] = (prompt, fields["option"], row["who"])
        ticket = self.client.answer(tid, prompt, **fields)
        self.flows.append(dict(ticket=ticket, prompt=prompt, id=prompt["id"], tid=tid, said=words, form=form,
                               written=self.write_binding(row) if "text" in fields else None,
                               phase="sending", until=0, quick=quick, pane=row["pane_id"], who=row["who"],
                               title=row["title"], since=row["since"]))
        self.settle()
        self.build()

    def forgive(self, who, ident):
        """A newer answer to the same request makes the older result pointless."""
        self.outcomes = [o for o in self.outcomes if (o["who"], o["id"]) != (who, ident)]

    def noted(self, numbers):
        """These results were read. The others stay."""
        self.outcomes = [o for o in self.outcomes if o["n"] not in numbers]
        self.dirty = True

    def settle(self):
        """Follow the answers that are on their way. True when something changed."""
        now, changed = time.monotonic(), False
        for flow in list(self.flows):
            ticket = flow["ticket"]
            if ticket.state not in ("done", "rejected", "unknown"):
                continue
            if ticket.state == "done":
                if flow["phase"] == "sending":
                    if (form := flow.get("form")) and not flow["quick"]:
                        if form["ends"]:
                            self.forms.pop(form["key"], None)
                        else:
                            form["current"]["held"] = flow["id"]
                    if bound := flow.get("written"):
                        self.write_drafts.pop(bound, None)
                        if self.write_for == bound:
                            self.write_for, self.write_draft, self.write_form = None, "", None
                    flow["phase"], flow["until"] = "done", now+(.15 if flow["quick"] else HOLD)
                    changed = True
                elif now >= flow["until"]:
                    self.flows.remove(flow)
                    if self.picked == flow["pane"]:
                        self.steered = False
                    changed = True
                continue
            self.flows.remove(flow)
            changed = True
            if ticket.state == "rejected":
                # Nothing was written. The same request can be answered again once this was in view.
                self.answered.pop((flow["tid"], flow["id"]), None)
                if (flow.get("written") and self.write_for == flow["written"] and not self.view
                        and self.write_binding(self.row(self.picked)) == self.write_for):
                    self.writing = self.write_for
                text = f"没有{flow['said']}。{ticket.message}"
            else:
                self.answered[flow["tid"], flow["id"]] = "unclear"
                text = f"不确定有没有{flow['said']}。{ticket.message or '按 ↵ 到会话里看一眼。'}"
            self.told_of += 1
            self.outcomes.append(dict(n=self.told_of, text=text, **{k: flow[k] for k in ("pane", "tid", "who", "id", "title")}))
            if self.picked == flow["pane"]:
                self.shut()
                self.steered = True
        changed = self.talks.settle() or changed
        for item in list(self.renames):
            ticket, pid = item["ticket"], item["pane"]
            if ticket.state in ("done", "rejected", "unknown"):
                self.renames.remove(item)
                if self.titles.get(pid) is item:
                    del self.titles[pid]
                self.soon()
                changed = True
                if ticket.state == "unknown":
                    self.notify("还不确定改成没有，先看一眼列表里的名称")
                elif ticket.state == "rejected" and (ticket.code == "changed" or
                                                     item["recipient"] and ticket.code in ("offline", "unsent")):
                    self.name_changed(item)
                elif ticket.state != "done":
                    self.notify("名称没有改成。"+ticket.message)
        if self.armed and now >= self.armed_until:
            self.shut()
            self.dirty = True
        return changed

    def outcome_of(self, row):
        """The failed answer to the very request that this session shows, or to its last one."""
        if row["state"] != "needs_you":
            return None
        return next((o for o in reversed(self.outcomes) if o["who"] == row["who"] and o["id"] != "reply"
                     and (not row["prompt"] or o["id"] == row["prompt"]["id"])), None)

    def beside(self, outcome):
        """Whether the selected card already says it in full."""
        row = self.row(self.picked)
        return bool(row and self.outcome_of(row) is outcome)

    # ---------- actions ----------

    def begin(self, label, work, *args):
        """Start something that opens another tab. One at a time."""
        if self.hands.busy("start"):
            self.notify("正在打开，请稍等")
            return
        self.notify(label, 25)
        self.go("start", work, *args, limit=25)

    def go(self, name, work, *args, told=(), limit=3):
        """Leave for another tab. The last wish counts: what was wished before and has not begun is given up.
        Until it is known how it ends, nothing is answered here."""
        def then(pid):
            self.msg = ""
            pid = args[0] if name == "focus" else pid
            if name == "start" and isinstance(pid, str):
                self.switch(pid)
            self.noted(told)
            self.opened(pid)    # the next snapshot says whether the user really went there

        self.leaving = True
        self.shut()
        self.set_fields(False)
        self.hands.ask(name, work, *args, then=then, failed=self.failed, limit=limit, again=True, first=True, group="go")

    def arrive(self):
        """Even one that was given up can still take the user away. Only when none runs any more, and after
        a new look at Herdr, requests can be answered again."""
        if self.leaving and not any(job.group == "go" for job in self.hands.open):
            self.leaving = False
            self.doubt(None)

    def switch(self, pid):
        self.clear()
        self.picked = self.lastref = pid
        self.place_ = None
        self.soon()
        self.handoff = time.monotonic()+.25

    def choose(self, pid):
        row = self.row(pid)
        if not row:
            self.notify("这个会话已经关闭" if pid else "还没有会话可以打开")
            return
        told = [o["n"] for o in self.outcomes if o["who"] == row["who"] and o["n"] in self.read]
        self.switch(pid)
        self.go("focus", focus, pid, told=told)

    def aimed(self):
        """The selected session, and which conversation it holds."""
        row = self.row(self.picked)
        return row and row["who"]

    def shown(self, who):
        """The session that the screen showed when the key was pressed. News may have moved on since."""
        row = self.row(who[0]) if who else None
        if who and not (row and row["who"] == who):
            self.notify("刚才的会话已经不在了，没有打开" if not row else "刚才的会话已经换了，没有打开")
            return None
        if not row:
            self.notify("还没有会话可以打开")
        return row

    def open_shown(self, who):
        row = self.shown(who)
        if row:
            self.choose(row["pane_id"])

    def move(self, key):
        items = self.validate_selection()
        if not items:
            return
        self.shut()
        self.steered = True
        step = -1 if key in ("left", "up") else 1
        ids = [p["pane_id"] for p in items]
        columns = self.last and self.last.columns
        if columns and key in ("left", "right"):
            columns = [[pid for pid in column if pid in ids] for column in columns]
            filled = [i for i, column in enumerate(columns) if column]
            at = next((i for i in filled if self.picked in columns[i]), None)
            if at is not None and len(filled) > 1:
                there = columns[filled[(filled.index(at)+step) % len(filled)]]
                self.picked = there[min(columns[at].index(self.picked), len(there)-1)]
                self.validate_selection()
                return
        self.picked = ids[(ids.index(self.picked)+step) % len(ids)]
        self.validate_selection()

    def begin_rename(self, pid):
        p = self.row(pid)
        if not p:
            self.notify("先选中一个会话")
            return
        self.clear()
        self.steered = True
        self.picked = self.renaming = pid
        self.rename_for = p.get("terminal_id"), p["who"]
        card = p["card"]
        self.rename_recipient = {}
        if (p["kind"] and not p["unsure"] and card.get("agent") == p["kind"]
                and card.get("key") and card["key"] == p["key"]):
            self.rename_recipient = dict(agent=card["agent"], key=card["key"])
        self.draft, saved = self.rename_drafts.pop(self.rename_for, (clean(p.get("label") or ""), {}))
        self.rename_recipient = saved or self.rename_recipient
        features = getattr(self.client, "features", ()) if self.live else self.card_features
        self.rename_bound = bool(saved) or "history.recall" in features
        self.validate_selection()

    def rename_target(self):
        row = self.row(self.renaming)
        if row and row.get("terminal_id") and (row["terminal_id"], row["who"]) == self.rename_for:
            return row

    def save_name(self):
        draft, pid = self.draft, self.renaming
        name = draft.strip()
        if not name:
            self.notify("名称不能是空的，按 Esc 取消")
            return
        if len(name) > NAME_LIMIT:
            self.notify(f"名称最多 {NAME_LIMIT} 个字，请改短一些")
            return
        if self.stale or pid in self.doubts or None in self.doubts:
            self.notify(AGAIN, 2)
            return
        ready = self.live and self.client and self.client.online
        recall = "history.recall" in getattr(self.client, "features", ())
        if self.rename_recipient and not ready:
            self.notify("连上后再按 ↵ 保存")
            return
        if self.rename_recipient and self.rename_bound and not recall:
            self.notify("暂时不能保存对话名称，请稍后再试")
            return
        row = self.rename_target()
        self.renaming = self.draft = self.msg = ""
        if not row:
            self.notify("这个会话已经关闭，名称没有保存")
            return
        if ready:
            recipient = self.rename_recipient if recall else {}
            ticket = self.client.rename(row["terminal_id"], name, **recipient)
            self.titles[pid] = dict(ticket=ticket, pane=pid, target=self.rename_for, draft=draft, recipient=recipient)
            self.renames.append(self.titles[pid])
            self.build()
        else:
            self.hands.ask("rename", lambda: api("pane.rename", pane_id=pid, label=name),
                           then=lambda _: self.soon(), failed=self.failed)

    def name_changed(self, item):
        """Keep a refused name with its original conversation, without interrupting a newer edit."""
        ticket, pid, target, draft = item["ticket"], item["pane"], item["target"], item["draft"]
        row = self.row(pid)
        why = "会话已变化，名称没有改成。" if ticket.code == "changed" else "名称未发送，请稍后再保存。"
        if (row and self.picked == pid and (row["terminal_id"], row["who"]) == target
                and self.visible() and not (self.view or self.listing() or self.writing or pid in self.titles)):
            self.renaming, self.rename_for, self.rename_recipient = pid, target, item["recipient"]
            self.rename_bound = bool(item["recipient"])
            self.steered, self.draft = True, draft
        else:
            self.rename_drafts[target] = draft, item["recipient"]
            if len(self.rename_drafts) > 64:
                self.rename_drafts.pop(next(iter(self.rename_drafts)))
            why += draft
        self.notify(why)

    def edit_text(self, key, typed=None):
        value = self.draft if self.renaming else self.query
        printable = lambda c: c.isprintable() or self.renaming and c == JOIN
        if typed is not None:
            value += "".join(c for c in typed if printable(c))
        elif key == "back":
            value = value[:-1]
        elif key == "clearline":
            value = ""
        elif len(key) == 1 and printable(key):
            value += key
        else:
            return False
        if self.renaming:
            if len(value) > NAME_LIMIT and len(value) > len(self.draft):
                self.notify(f"名称最多 {NAME_LIMIT} 个字，没有添加")
            else:
                self.draft = value
        else:
            self.query = value[:80]
            self.first = self.scroll = self.dline = 0
            if self.view != "dirs":
                self.steered = True
                self.picked, self.spot = "", 0
                self.validate_selection()
                if self.picked != (self.aim[0] if self.aim else ""):
                    self.aim, self.face, self.swapped = self.aimed(), None, None
        self.dirty = True
        return True

    def folders(self, path):
        """Show a folder at once and fill it when it has been read."""
        before = (self.folder, self.dirs) if self.view == "dirs" and not self.loading else None
        self.clear()
        self.view, self.folder, self.dirs, self.loading = "dirs", Path(path), [], True
        self.dline = self.scroll = 0

        def then(result):
            if self.view == "dirs":
                self.folder, self.dirs = result
            self.loading = False
            self.dirty = True

        def failed(_):
            self.loading = False
            if self.view == "dirs":
                if before:
                    self.folder, self.dirs = before
                else:
                    self.clear()
            self.notify("读不了这个目录，换一个试试")

        self.hands.ask("folder", list_folder, path, then=then, failed=failed, again=True, directory=self.folder)

    def filtered_dirs(self):
        if not self.query:
            return self.dirs
        return [p for p in self.dirs if self.query.casefold() in p.name.casefold()]

    def open_project(self):
        destination = str(self.folder)
        existing = next((p for p in self.rows if project(p) == destination), None)
        if existing:
            self.choose(existing["pane_id"])
        else:
            self.begin("正在打开目录", lambda: api("workspace.create", cwd=destination,
                                             label=clean(self.folder.name)[:40] or "/", focus=True)["root_pane"]["pane_id"])

    def folder_action(self, k):
        names = self.filtered_dirs()
        if k in ("find", "/"):
            self.find = True
            self.query = ""
            self.scroll = self.dline = 0
        elif k == "up":
            self.dline = max(0, self.dline-1)
        elif k == "down":
            self.dline = min(max(len(names)-1, 0), self.dline+1)
        elif k in ("back", "left", "parent"):
            self.folders(self.folder.parent)
        elif k in ("~", "root"):
            self.folders(BASE)
        elif self.loading:
            return False        # nothing starts in a folder that is not on the screen yet
        elif k in ("enter", "right") and self.dline < len(names):
            self.folders(names[self.dline])
        elif k.startswith("dir:"):
            if int(k[4:]) < len(names):
                self.folders(names[int(k[4:])])
        elif k in ("o", "O", "open_project"):
            self.open_project()
        elif k in ("p", "P", "access"):
            self.switch_access()
        elif k.startswith("here:") or (len(k) == 1 and k.lower() in KEYS):
            self.start(k[-1].lower(), k[-1].isupper(), str(self.folder))
        else:
            return False

    def start(self, k, forced, folder=None):
        """Return to a session of this kind in the current folder, or open one."""
        place = folder or self.place_
        self.clear()
        self.place_ = place
        kind = KEYS[k]
        there = self.in_place(kind) if kind else []
        if not forced and len(there) > 1:
            self.filter_kind = kind
            self.steered = True
            self.picked = there[0]["pane_id"]
            self.validate_selection()
            self.notify(f"这个目录里有 {len(there)} 个。选一个按 ↵，或按 Shift+{k.upper()} 另开", 6)
            return
        ref = self.anchor() or self.ref()
        if ref:
            self.begin("正在打开 "+NAMES.get(kind, "终端"), open_session, dict(ref), kind, forced, self.place(),
                       looks.start(kind, self.settings))

    def switch_access(self):
        """The other way to start new sessions. Those that run already keep theirs."""
        wanted = "full" if self.access == "ask" else "ask"
        try:
            looks.put({kind+".access": wanted for kind in NAMES})
        except OSError:
            self.notify("没能保存，还是原来的样子", 6)
            return
        self.reread()
        word, hint = ACCESS[wanted]
        if not (self.page and self.page.hinted):
            text = f"{word}：{hint}"
            self.notify(text if width(text) <= size()[0]-4 else hint, 5)     # the word itself stands on the page

    def phone(self):
        from mobile import phone_layout
        return bool(self.page and phone_layout(self.page, self))

    def act(self, k):
        """One key or click. What means nothing here does not even repaint the page."""
        before, self.dirty = self.dirty, True
        if not k or self.do(k) is False:
            self.dirty = before

    def do(self, k):
        # A printable way back avoids the Escape delay of SSH terminals.
        typing = self.writing or self.renaming or self.find or self.talking() or (isinstance(self.subpage, Remote) and self.subpage.stage == "manual")
        if k in ("q", "Q") and not typing and (self.view or self.subpage or self.filtering()):
            k = "esc"
        cols, rows = size()
        if cols < SMALL[0] or rows < SMALL[1]:
            if k != "esc":
                return False
            self.steered = False
            self.clear()
            return
        if not self.s:
            return False
        if self.subpage is not None:
            return self.subpage.handle(k)
        if self.writing:
            return self.edit_write(k)
        if k == "esc":
            self.shut()
            if self.view == "dirs" and self.find:
                self.find = False
                self.query = ""
                self.dline = self.scroll = 0
            elif self.renaming:
                self.renaming = self.draft = ""
            else:
                self.steered = False
                self.clear()
            return
        if self.renaming:
            if k in ("enter", "save"):
                self.save_name()
            else:
                return self.edit_text(k)
            return
        if self.view == "help":
            if k in ("up", "down", "pageup", "pagedown"):
                self.guide_row = max(0, self.guide_row+dict(up=-1, down=1, pageup=-8, pagedown=8)[k])
            elif k in ("?", "enter", "help"):
                self.clear()
            else:
                return False
            return
        if self.find and self.view != "dirs" and k in ("tab", "found"):
            self.shut()
            self.find = False       # the match stays, and keys mean what they always mean
            return
        if self.find and self.edit_text(k):
            return
        return self.folder_action(k) if self.view == "dirs" else self.home_action(k)

    def home_action(self, k):
        low = k.lower() if len(k) == 1 else k
        if k == "clear":
            self.steered = False
            self.clear()
        elif low in ("l", "plan"):
            row = self.row(self.picked)
            if not (self.last and self.last.offers("plan") and row and self.last.plan_offer
                    and self.last.plan_offer == plan_offer(self, row)):
                return False
            self.steered, self.msg = True, ""
            self.view, self.subpage = "plan", PlanPage(self, self.last.plan_offer)
        elif low in ("e", "write"):
            return self.begin_write()
        elif low in ("y", "yes"):
            self.answer(True)
        elif low in ("n", "no"):
            self.answer(False)
        elif low in ("w", "widen") and self.armed:
            self.answer(True, widen=True)
        elif k.startswith("pick:"):
            ask, row = self.last and self.last.ask, self.row(self.picked)
            if ask and row and row["pane_id"] == ask["pane"] and row["prompt"] and k[5:] in ask["picks"] \
                    and row["prompt"]["id"] == ask["prompt"]["id"]:
                if ask["picks"][self.pick(row)] == k[5:]:
                    self.answer(True)
                else:
                    self.set_pick(row, k[5:])
        elif k in ("left", "right") and self.turn_option(1 if k == "right" else -1):
            pass
        elif k in ("up", "down", "left", "right"):
            self.move(k)
        elif low in ("j", "k"):
            self.move("up" if low == "k" else "down")
        elif k == "tab":
            self.move("down")
        elif k in ("pageup", "pagedown"):
            for _ in range(5):
                self.move("up" if k == "pageup" else "down")
        elif k.startswith("pickrow:"):
            if not self.shown(self.known.get(k[8:])):
                return
            if k[8:] != self.picked:
                self.shut()
            self.picked, self.steered, self.find = k[8:], True, False
            self.validate_selection()
        elif k.startswith("go:"):
            self.open_shown(self.known.get(k[3:]))
        elif k == "enter":
            self.open_shown(self.aim)
        elif k in (" ", "talk"):
            self.open_talk(self.shown(self.aim))
        elif k.startswith("talk:"):
            self.open_talk(self.shown(self.known.get(k[5:])))
        elif low in ("x", "noted"):
            self.noted(self.read)
        elif k.startswith("noted:"):
            self.noted([int(k[6:])])
        elif k.startswith("usage:"):
            self.show("accounts")
            self.subpage.selected = k.split(":", 1)[1]
            if any(a["key"] == self.subpage.selected for a in self.manager.items("antigravity")):
                self.subpage.kind = 1
        elif low in ("f", "refresh"):
            self.refresh_usage()
        elif low in ("p", "access"):
            self.switch_access()
        elif low in ("i", "iphone"):
            self.show("phone")
        elif low in ("m", "remote"):
            self.show("remote")
        elif low in ("u", "accounts"):
            self.show("accounts")
        elif low in (",", "，", "settings"):
            self.show("settings")
        elif low in ("o", "folders"):
            self.folders(self.place())
        elif k.startswith("place:"):
            i = int(k[6:])
            if i >= len(self.paths) or not any(path == self.paths[i] for _, path in self.places()):
                return False
            self.place_ = str(self.paths[i])
        elif k in ("?", "help"):
            self.clear()
            self.view = "help"
        elif low in ("d", "duo"):
            self.toggle_duo()
        elif low in ("v", "toggle"):
            self.toggle_view()
        elif k in ("/", "find"):
            self.clear()
            self.find = True
        elif low in ("alert", "b"):
            self.only(0)
        elif k.startswith("lane:"):
            self.only(int(k[5:]))
        elif low in ("r", "rename"):
            row = self.shown(self.aim)
            if row:
                self.begin_rename(row["pane_id"])
        elif k.startswith("edit:"):
            row = self.shown(self.known.get(k[5:]))
            if row:
                self.begin_rename(row["pane_id"])
        elif k.startswith(("open:", "force:")):
            self.start(k[-1], k.startswith("force:"))
        elif len(k) == 1 and low in KEYS:
            self.start(low, k.isupper())
        elif k in ("back", "prev"):
            if not self.back:
                self.notify("还没有去过别的会话")
            elif not self.row(self.back[0]):
                self.notify("刚才的会话已关闭")
            else:
                self.open_shown(self.back)
        elif len(k) == 1 and k in "123456789" and int(k) <= len(self.numbers):
            self.open_shown(self.known.get(self.numbers[int(k)-1]))
        else:
            return False

    def only(self, lane):
        """Show one group, or all of them again."""
        was = self.lane
        self.clear()
        self.lane = None if was == lane else lane
        self.validate_selection()

    def toggle_duo(self):
        """One or two columns, made for a phone. It works in every window that is wide enough."""
        from mobile import splitpoint
        split = self.phone() and splitpoint(self.page, self) is not None
        self.clear()
        self.mode = "home"
        if self.page.w < 54:
            self.duo = "auto"
            self.notify("请展开或旋转屏幕", 2)
        elif self.duo == "single":
            self.duo = "auto"
            self.notify("自动布局", 1.1)
        elif split:
            self.duo = "single"
            self.notify("单栏，按 D 恢复自动布局", 1.3)
        else:
            self.duo = "dual"
            self.notify("双栏，按 D 切到单栏", 1.3)

    def toggle_view(self):
        cols, rows = size()
        self.clear()
        if self.mode == "board":
            self.mode, self.duo = "home", "auto"
        elif cols >= BOARD[0] and rows >= BOARD[1]:
            self.mode = self.duo = "board"
        else:
            self.notify("窗口再大一些才放得下看板", 2)

    # ---------- screen and input ----------

    def draw(self):
        if self.landing is not None:
            return              # the last frame is still on its way. dirty stays set
        cols, rows = size()
        try:
            page = layout(self, cols, rows)
            if self.looks_the_same(page):
                page = layout(self, cols, rows)
        except Exception as e:  # a page that cannot be drawn must not end the home
            self.trip(e)
            page = simple(self, cols, rows)
        self.page = page
        self.dirty = False
        self.paint()
        self.follow()

    def looks_the_same(self, page):
        """A request took the place of another one, and nobody could see it. Then the card says so for a moment."""
        old = self.face
        if not page.ask or not old or old[0] == page.whose or old[1] != page.face or \
                old[2] is not None and time.monotonic()-old[2] > 3:
            return False
        self.swapped = page.whose, None, page.face
        return True

    def paint(self):
        page = self.page
        if page.spins:
            page = page.turn(self.frame)
            if page.consent and not page.says and not intact(page):
                page.consent = None
        if not self.last or (page.hits, page.consent, page.paths, page.known, page.plan_part, page.plan_offer) != \
                (self.last.hits, self.last.consent, self.last.paths, self.last.known, self.last.plan_part, self.last.plan_offer):
            self.frames += 1    # a click may mean something else than before
        page.paint(self.last, self.out)
        self.set_fields(self.talking() and self.active is not False)
        self.last = self.landing = page
        self.drawn = time.monotonic()
        self.landed()

    def landed(self):
        """The last byte of a frame is out. From now on it is what the user sees."""
        if self.landing is None or (self.out and self.out.left):
            return
        page, self.landing = self.landing, None
        same, now = size() == (page.w, page.h), time.monotonic()
        self.gate.painted((page.w, page.h, page.consent, page.place) if page.consent and same else None,
                          self.visible(), now)
        if not self.visible():
            return              # what the user saw last stays what it was
        if same and getattr(page, "read_result", None):
            tid, result = page.read_result
            self.talks.read[tid] = result
        self.read = page.notes
        if page.ask:
            self.face = page.whose, page.face, None
        elif self.face and self.face[2] is None:
            self.face = (*self.face[:2], now)
        if page.notice and self.swapped and self.swapped[1] is None:
            self.swapped = self.swapped[0], now+1, self.swapped[2]

    def hush(self, now):
        """Nothing is waiting to be read. What comes from now on was typed for the frame on the screen."""
        self.gate.hush(now)
        if self.last and self.landing is None:
            self.seen, self.aim = self.frames, self.last.aim
            self.numbers, self.known = self.last.numbers, self.last.known
            self.back, self.paths = self.last.previous, self.last.paths
            # A queued key can arrive in the same pass that drained a page. Count it only here.
            if (isinstance(self.subpage, PlanPage) and self.visible() and not (self.out and self.out.left)
                    and size() == (self.last.w, self.last.h)):
                self.subpage.landed(self.last)

    def view_now(self):
        """The number of the frame on the screen. None while another one is on its way, or was drawn with
        input still waiting."""
        return self.frames if self.last and self.landing is None and self.seen == self.frames else None

    def hear(self, decoder, raw, now):
        """Some bytes from the terminal, which arrived at this time."""
        settled = self.gate.calm(now)
        self.silent, self.heard, self.gate.empty = now-self.heard >= 1, now, None
        decoder.fields = self.talking() or self.fields
        events = decoder.feed(raw, paste_limit=WRITE_BYTES+1) if self.writing or decoder.fields else decoder.feed(raw)
        self.take_input(events, settled, decoder.older)

    def take_input(self, events, settled=False, older=0):
        """All events of one read, with one repaint. settled: they were typed for the frame in view. The first
        older ones began in an earlier read, so what was true for that one holds for them, and for no other."""
        moved, before_that = False, self.settled
        if older is not None:
            self.settled = settled
        for i, event in enumerate(events):
            if event[0] == "mouse" and moved and not (self.talking() and event[1][0] in (64, 65)):
                continue        # it was meant for the page before the keys in front of it
            before, self.dirty = self.dirty, False
            try:
                self.event(event, len(events) == 1, before_that if i < (older or 0) else self.settled)
            except DeskError as e:
                self.failed(e)
            except Exception as e:
                self.trip(e)
                self.notify("没有完成，请再试一次")
            moved = moved or self.dirty
            self.dirty = self.dirty or before
        if self.dirty:
            self.draw()

    def event(self, event, alone=True, settled=False):
        op, data = event
        self.quiet = None
        if op == "stuck":
            self.notify(UNENDED, 60)
            return
        if op == "broken":
            self.barred = True
            self.shut()
            return
        if self.msg == UNENDED:
            self.msg = ""
            self.dirty = True
        if op == "focus":
            self.focused = data
            self.shut()
            self.follow()
            self.soon()
            self.dirty = True
            return
        if op == "mouse":
            button, x, y, frame = data
            # A click means what was under it when it began.
            if frame is None or frame != self.view_now() or not (0 <= x < self.last.w and 0 <= y < self.last.h):
                return
            data = "up" if button == 64 else "down" if button == 65 else self.last.click(x, y) if button == 0 else None
            if (self.talking() or isinstance(self.subpage, PlanPage)) and button in (64, 65):
                data = "wheel"+data
        self.clicked = op == "mouse"
        if op == "alt" and self.talking():
            op, data = "key", dict(enter="newline", back="wordback", b="wordleft", f="wordright").get(data)
        decides = data in ("enter", "send_write", "send_note") if self.writing or self.talking() else isinstance(data, str) and (
            data in ANSWERS or data.startswith("pick:"))
        if op in ("key", "alt", "mouse") and decides:
            # Every letter of a reply paints a new frame. For whom it is has been in view all the while.
            self.quiet = self.gate.press(time.monotonic(), alone and (settled or self.talking()))
        elif op in ("key", "mouse") and data in MOVES and alone and self.silent:
            self.barred = False         # a hand is at work again
        if op == "alt" or time.monotonic() < self.handoff:
            return
        if self.barred and data and data != "esc":
            if self.msg != INTERRUPTED:
                self.notify(INTERRUPTED)
            return
        if op == "paste":
            if isinstance(self.subpage, Remote) and self.subpage.stage == "manual":
                self.subpage.edit = "".join(c for c in data.strip() if c.isprintable())[:276]
                self.dirty = True
            elif self.writing:
                self.edit_write("", typed=data)
            elif self.talking():
                self.subpage.typed(data)
            elif self.find or self.renaming:
                self.edit_text("", typed=data)
            return
        before = self.picked
        self.act(data)
        if self.picked != before and data not in ANSWERS:
            self.aim, self.face, self.swapped = self.aimed(), None, None        # the user moved, and knows it

    def moving(self):
        return self.active is not False and self.focused and self.page and not self.stale

    def tick(self):
        """Everything that happens without a key. Returns when to wake up next, always later than now."""
        self.hands.take()
        self.arrive()
        now = time.monotonic()
        self.request(now)
        if self.live is False and self.lost and now >= self.lost+GRACE:
            self.take()
            self.dirty = True
            if self.s:
                self.build()
        if self.settle() and self.s:
            self.build()
        if self.swapped and self.swapped[1] and now >= self.swapped[1]:
            self.face, self.swapped = (self.swapped[0], self.swapped[2], None), None
            self.dirty = True
        if not self.told and now >= self.born+3:
            self.told = self.dirty = True
        if self.msg and now >= self.msg_until:
            self.msg = ""
            self.dirty = True
        waiting = self.hands.waiting(now)
        if waiting and not self.msg:
            self.notify(waiting, 1)
        if self.active is not False and now >= self.drawn+20:
            self.dirty = True       # the minutes on screen
        moving = self.moving() and self.page.sky
        if moving and self.sky.tick(now):
            self.dirty = True
        # A hidden home stays up to date, but takes its time.
        if self.dirty and (self.active is not False or now >= self.drawn+1):
            self.draw()
        turning = self.moving() and self.page.spins and not self.sky.calm and self.landing is None
        if turning and int(now/.4) != self.frame:
            self.frame = int(now/.4)
            self.paint()
        return self.wake(now, moving, turning)

    def request(self, now):
        """Ask the background for what is due."""
        # Starting something can take seconds, and nobody looks at the home meanwhile. Ghostty can take two.
        if now >= self.next and not self.hands.busy("look") and not self.hands.holds("start", "reload"):
            quiet = self.watch is not None and self.live
            self.next = now+(30 if quiet else 2 if self.active is not False else 5)
            self.hands.ask("look", look, then=self.saw, failed=self.blind, limit=2.5, first=True)
        if self.watch is None and now >= self.watch_retry and (self.s or self.stale) and not self.hands.busy("watch"):
            self.watch_retry = now+5
            self.hands.ask("watch", Watch, then=self.watching, failed=lambda _: None, drop=lambda watch: watch.close())
        self.read_files()
        for hand in self.usage_hands.values():
            hand.take()         # also when nothing is open: a bell that nobody hears keeps the loop awake
        visible = self.visible() and self.view in ("", "accounts")
        for kind, age in self.usage_schedule.due(visible, now).items():
            self.refresh_usage(kind, age)
        self.inspect(now)

    def wake(self, now, moving, turning):
        times = [now+30, *self.hands.deadlines(now)]
        if not self.hands.busy("look") and not self.hands.holds("start", "reload"):
            times.append(self.next)
        if self.watch is None and (self.s or self.stale) and not self.hands.busy("watch"):
            times.append(self.watch_retry)
        times.append(self.files_at)
        if self.live is None and self.s and not self.starting():
            times.append(self.inspect_at)
        if self.live is False and self.lost:
            times.append(self.lost+GRACE)
        if not self.told:
            times.append(self.born+3)
        if self.msg:
            times.append(self.msg_until)
        if self.armed:
            times.append(self.armed_until)
        if self.swapped and self.swapped[1]:
            times.append(self.swapped[1])
        times += [f["until"] for f in self.flows if f["phase"] == "done"]
        if self.landing is not None:
            return max(min(times), now+.02)     # the terminal is busy. Drawing goes on when it has taken all
        if self.active is not False:
            times.append(self.drawn+20)
        elif self.dirty:
            times.append(self.drawn+1)
        if moving and self.sky.due():
            times.append(self.sky.due())
        if turning:
            times.append((int(now/.4)+1)*.4)
        # What became due while this turn was running comes next, but never in a busy loop.
        return max(min(times), now+.02)

    def watching(self, watch):
        self.watch = watch
        self.publisher.epoch += 1
        self.doubt(None)        # nobody told what happened before it
        self.herdr_news()       # something may have come together with the acknowledgement

    def herdr_news(self):
        try:
            news, panes, opened = self.watch.read()
        except OSError:
            self.watch.close()
            self.watch = None
            self.watch_retry = time.monotonic()+.5
            self.publisher.epoch += 1       # Herdr may have started afresh and know nothing about us
            self.doubt(None)
            return
        if opened:
            self.opened(opened)
        if news & {"focus", "page"}:
            self.next = min(self.next, time.monotonic())
        elif news:
            self.soon(.1)
        known = {p["pane_id"]: p for p in self.s.get("panes", [])}
        for p in panes:
            # A word about a pane that says the same as the snapshot, like a new line in its title, changes nothing.
            pid = p and p.get("pane_id")
            old = known.get(pid)
            if not old or "terminal_id" not in p or any(old["said"].get(k) != p.get(k) for k in SAID) or \
                    (old.get("kind") == "codex" and not named(old) and
                     old.get("terminal_title_stripped") != p.get("terminal_title_stripped")):
                self.doubt(pid)

    def guarded(self, step):
        """One step of the loop. Whatever goes wrong in it, the home goes on."""
        try:
            return step()
        except Exception as e:
            self.trip(e)
            self.dirty = True
            return time.monotonic()+.5

    def publish_replies(self):
        # Old and replacement homes can overlap. Only publish a bit, and only on transitions.
        unsent = self.talks.unsent()
        if unsent == self.had_replies:
            return
        try:
            self.replies_flag.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.replies_flag.write_bytes(b"1" if unsent else b"0")
            self.had_replies = unsent
        except OSError:
            self.had_replies = None

    def run(self):
        saved = termios.tcgetattr(0)
        decoder = Decoder(view=self.view_now)
        # Wake select immediately on signals even when Python restarts interrupted reads.
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)
        oldfd = signal.set_wakeup_fd(wake_w)
        stopping = False

        def stop(*_):
            nonlocal stopping
            stopping = True

        handlers = [(signal.SIGWINCH, lambda *_: None)]
        for name in ("SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                handlers.append((getattr(signal, name), stop))
        old_signals = [(sig, signal.signal(sig, fn)) for sig, fn in handlers]
        tty.setraw(0)
        self.out = Output(1)
        os.set_blocking(1, False)
        try:
            if not stopping:
                self.request(time.monotonic())      # the sessions first
                self.hands.ask("preferences", preferences, then=self.prefer, failed=lambda _: None)
                self.hands.ask("folders", usual_folders, then=self.settle_places, failed=lambda _: None,
                               directory=usual_folders)
                self.out.write(ESC+"?1049h"+ESC+"?25l"+ESC+"?7l"+ESC+"?1000h"+ESC+"?1006h"+ESC+"?1004h"+ESC+"?2004h"+ESC+"5 q")
                self.out.flush()
            while not stopping:
                self.publish_replies()
                wake = self.guarded(self.tick)
                if stopping:
                    break
                if decoder.pending:
                    wake = min(wake, decoder.deadline)
                if not select.select([0], [], [], 0)[0]:
                    self.hush(time.monotonic())
                sources = [0, wake_r, self.hands, *self.usage_hands.values()]+[x for x in (self.client, self.watch, self.link) if x is not None]
                ready, writable, _ = select.select(sources, [1] if self.out.left else [], [],
                                                   max(.001, wake-time.monotonic()))
                if stopping:
                    break
                now = time.monotonic()
                if writable:
                    self.out.flush()
                    self.guarded(self.landed)
                # News first: a key in the same round must not act on what is no longer true.
                if wake_r in ready:
                    os.read(wake_r, 4096)
                    self.resized()
                if self.hands in ready:
                    self.guarded(self.hands.take)
                if self.client and self.client in ready:
                    self.guarded(self.news)
                if self.watch is not None and self.watch in ready:
                    self.guarded(self.herdr_news)
                if self.link is not None and self.link in ready:
                    self.guarded(self.phone_news)
                if 0 in ready:
                    try:
                        raw = os.read(0, 8192)
                    except BlockingIOError:
                        continue
                    except OSError:
                        break           # the terminal is gone
                    if not raw:
                        break
                    self.hear(decoder, raw, now)
                elif decoder.pending:
                    self.take_input(decoder.expire())
        finally:
            try:
                self.close()
                try:
                    if self.out.left:
                        self.out.left = bytearray()
                        self.out.write(ESC+"?2026l")
                    self.set_fields(False)
                    self.out.write(ESC+"0 q"+ESC+"?2004l"+ESC+"?1004l"+ESC+"?1006l"+ESC+"?1000l"+ESC+"?7h"+ESC+"?25h"+ESC+"?1049l")
                    end = time.monotonic()+.2
                    while self.out.left and select.select([], [1], [], max(0, end-time.monotonic()))[1]:
                        self.out.flush()
                except OSError:
                    pass
            finally:
                for sig, old in old_signals:
                    if old is not None:
                        signal.signal(sig, old)
                signal.set_wakeup_fd(oldfd)
                os.close(wake_r)
                os.close(wake_w)
                try:
                    os.set_blocking(1, True)
                    termios.tcsetattr(0, getattr(termios, "TCSANOW", termios.TCSADRAIN), saved)
                except (OSError, getattr(termios, "error", OSError)):
                    pass

    def close(self):
        """The end. Nothing that was asked for starts any more."""
        if self.had_replies is not None:
            try:
                self.replies_flag.unlink(missing_ok=True)
            except OSError:
                pass
        self.hands.close()
        for hand in self.usage_hands.values():
            hand.close()
        if self.watch is not None:
            self.watch.close()
            self.watch = None
        if self.client:
            self.client.close()
        if self.link is not None:
            self.link.close()

    def resized(self):
        self.shut()
        if isinstance(self.subpage, PlanPage):
            self.subpage.resize(size())
        self.last = None
        self.dirty = True

    def prefer(self, found):
        self.sky.calm, self.gate.lift = found

    def settle_places(self, found):
        self.locations = found
        self.dirty = True


def size():
    try:
        found = os.get_terminal_size(0)
        return found.columns, found.lines
    except OSError:
        return 80, 24


def main(arg):
    if arg=="page" and PANE and os.isatty(0):
        Desk(connect(), link=phone_link()).run()
    elif arg in NAMES:
        s=snapshot()
        active=os.environ.get("HERDR_ACTIVE_PANE_ID")
        ref=current(s,s.get("companions",{}).get(active,active))
        if ref and home(ref):
            ref=current(s,(ref.get("tokens") or {}).get("hd_ref")) or ref
        if ref:open_session(ref,arg,how=looks.start(arg,looks.read()))
    elif arg in ("remote","accounts","phone"):
        from secrets import token_hex
        hid=open_home()
        api("pane.report_metadata",pane_id=hid,source="local.desk.nav",ttl_ms=7000,
            tokens={"hd_page_request":arg+"."+token_hex(5)})
    elif arg=="link":run_link()
    elif arg=="home":open_home()
    else:raise SystemExit("Herdr: home | codex | claude | agy | remote | accounts | phone")
if __name__=="__main__":
    main(sys.argv[1] if len(sys.argv)>1 else "home")
