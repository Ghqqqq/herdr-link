"""The page 手机, and the words for the phone on the home. Contract: docs/host-control.md.

The page says what is going on, offers one next step, and shows how to open Herdr on the phone.
Everything else are quiet keys at the bottom. `standing` decides the state for all of it.
"""
from functools import lru_cache
import subprocess
import time
from typing import NamedTuple

from frame import page
from glyphs import faithful
from paint import (ACCENT, BAD, BG, CARD, DIM, FILL, HERE, INK, LAMP, MARKS, ON, PICK, QUIET, SEL, fit, fold, width)
from qr import qr
from runtime import clean

WAYS = ("App", "Safari", "Termius")
LOGIN = "https://login.tailscale.com/"
QUIET_ZONE = 4                  # white modules around the code, as the standard asks
DARK, LIGHT = "000000", "ffffff"
# What the test page of Termius has heard from the phone.
HEARD = dict(keyboard="测试收到了键盘输入。触控没有反应时，按 Q 返回，再按数字进入。",
             touch="收到触控了。再按任意字母，试试手机键盘。",
             both="键盘和触控都正常。按 Q 返回，按数字进入会话。")


def open_login(url):
    """Only ever the sign-in page of Tailscale, in the browser of this Mac."""
    if not url.startswith(LOGIN):
        raise ValueError("address")
    subprocess.run(["/usr/bin/open", url], check=True, timeout=5, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    return True


def copy(text):
    subprocess.run(["/usr/bin/pbcopy"], input=text.encode(), check=True, timeout=3, env={"LANG": "en_US.UTF-8"},
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


class Now(NamedTuple):
    """key: the state. long, short: what the home says about it. warm: it waits for the user."""
    key: str
    long: str
    short: str
    warm: bool = False


def way_of(facts):
    """How the phone is connected, in words, as far as it is known."""
    ms = facts.get("rtt")
    known = type(ms) is int and 0 < ms < 100000
    route = dict(direct="直连", relay="中继").get(facts.get("route"), "往返" if known else "")
    return route+(f" {ms} 毫秒" if known else "")


def primary_online(facts):
    # phoneOnline counts both identities. Only the chosen one can open SSH.
    return any(p["id"] == facts.get("chosen") and p["online"] for p in facts["phones"])


def standing(link, status):
    """link: the connection to the host, or None. status: what an older host has written to its file."""
    if link is None or not link.online:
        if link is not None and link.closed:
            return Now("closed", "已关闭", "已关闭")
        if status.get("attached"):
            way = way_of(status)
            return Now("old", "已连接"+("，"+way if way else ""), "已连接")
        if status.get("enabled"):
            return Now("old", "已授权，现在没连着", "没连着")
        if link is not None and link.installed:
            return Now("gone", "没有运行", "没运行")
        return Now("missing", "还没有接入", "接入")
    s = link.state
    if s.get("attached"):
        way = way_of(s)
        return Now("attached", "已连接"+("，"+way if way else ""), "已连接")
    if s.get("enabled"):
        if s.get("second") and s["second"]["online"] and not primary_online(s):
            return Now("ready", "仅 App 内置连接在线", "仅 App 在线")
        return (Now("ready", "可以连接，现在没连着", "没连着") if s.get("phoneOnline") else
                Now("away", "手机不在线", "不在线"))
    if s.get("state") == "NeedsMachineAuth":
        return Now("admin", "等网络管理员批准", "要批准", True)
    if s.get("state") == "NeedsLogin" or s.get("url"):
        return Now("login", "要先登录 Tailscale", "要登录", True)
    if s.get("state") != "Running" or not s.get("address"):
        return Now("starting", "正在连接", "连接中")
    if s.get("chosen"):
        return (Now("paused", "已暂停", "已暂停") if any(p["id"] == s["chosen"] for p in s["phones"]) else
                Now("absent", "手机不在私网里", "不在线"))
    return Now("pick", "等你允许一台手机", "要允许", True) if s.get("phones") else Now("alone", "还没有手机", "没手机")


def called(phone):
    return clean(phone["name"]) or "iPhone"


class Row(list):
    """Pieces of a row: (dx, text, colour, bold, action, ground). code: a row of the QR code, at its dx."""
    code = None
    whole = None        # (action of the whole row, whether it is the place where you are)


def words(text, room, fg=DIM, dx=2, bold=False):
    return [Row([(dx, part, fg, bold, None, None)]) for part in fold(text, room)]


@lru_cache(4)
def code_pixels(text):
    """The code in black on white with its white margin, two rows of pixels to a cell."""
    grid = qr(text)
    n = len(grid)+2*QUIET_ZONE
    full = [[LIGHT]*n for _ in range(n+n % 2)]
    for y, line in enumerate(grid):
        for x, dark in enumerate(line):
            if dark:
                full[y+QUIET_ZONE][x+QUIET_ZONE] = DARK
    return tuple(tuple(map(tuple, full[y:y+2])) for y in range(0, len(full), 2)), n


def code_rows(text, dx):
    pairs, n = code_pixels(text)
    rows = []
    for pair in pairs:
        row = Row()
        row.code = dx, pair
        rows.append(row)
    return rows, n


KEYS = {"esc", "enter", "up", "down", "tab", "left", "right", "y", "confirm", "c", "f", "p", "t", "n", "b", "v", "l", "x"}


class PhonePage:
    def __init__(self, desk):
        self.d = desk
        self.stage = "main"         # main, pick, confirm
        self.ask = None             # what is asked: (action, id of the phone)
        self.way = 0
        self.ways = None            # whether the ways to open it are shown. None: as the state asks for
        self.prints = False
        self.line = ""              # the phone that is selected in the list
        self.scroll = 0
        self.want = 0               # until when a sign-in page is opened as soon as it arrives
        self.opened = ""
        self.started = float("-inf")
        self.since = "", 0          # the state and since when it stands

    # ---------- what is going on ----------

    @property
    def link(self):
        return self.d.link

    @property
    def facts(self):
        return self.link.state if self.link is not None and self.link.online else {}

    def now(self):
        found = standing(self.link, self.d.connection)
        if found.key != self.since[0]:
            self.since = found.key, time.monotonic()
        return found

    def phone(self, ident=None):
        ident = self.facts.get("chosen") if ident is None else ident
        return next((p for p in self.facts.get("phones", ()) if p["id"] == ident), None)

    def selected(self):
        phones = self.facts.get("phones", ())
        return self.phone(self.line) or self.phone() or (phones[0] if phones else None)

    def listing(self):
        return self.stage == "pick" or self.stage == "main" and self.now().key == "pick"

    def news(self):
        """The host has said something, or it came or went."""
        url = self.facts.get("url", "")
        if url and url != self.opened and time.monotonic() < self.want:
            self.browse(url)
        if self.stage == "confirm" and self.consent() is None or self.stage == "pick" and not self.facts.get("phones"):
            self.stage, self.ask = "main", None
        if self.d.msg in ("正在允许", "正在暂停", "正在继续", "正在撤销", "正在移除", "正在退出", "正在关闭"):
            self.d.msg = ""

    # ---------- what a key does ----------

    def browse(self, url):
        self.want, self.opened = 0, url
        self.d.hands.ask("browser", open_login, url, limit=6, failed=lambda _: self.d.notify("没能打开浏览器，可以按 C 复制地址"))

    def sign_in(self, fresh=False):
        url = self.facts.get("url", "")
        if url and not fresh:
            return self.browse(url)
        self.want, self.opened = time.monotonic()+18, url
        self.link.login()

    def go(self, text, act, *args):
        self.d.notify(act(*args) or text, 5)

    def step(self):
        """The one next step."""
        key = self.now().key
        if self.stage == "pick" or key == "pick":
            phone = self.selected()
            if phone and phone["id"] == self.facts.get("chosen"):
                self.stage = "main"
                if key == "paused":
                    self.go("正在继续", self.link.go_on)
            elif phone:
                self.question("allow", phone["id"])
        elif key == "login":
            self.sign_in()
        elif key == "paused":
            self.go("正在继续", self.link.go_on)
        elif key in ("closed", "gone") and self.link is not None:
            self.started = time.monotonic()
            self.link.start_app()
        else:
            return False

    def question(self, action, ident=""):
        self.stage, self.ask, self.scroll = "confirm", (action, ident), 0

    def address(self):
        """What C copies: the sign-in page, or where the phone finds this Mac."""
        key = self.now().key
        if key == "login":
            return self.facts.get("url", "")
        at = self.facts.get("address", "") if self.opening(key) else ""
        return f"http://{at}/" if at and self.way == 1 else at

    def opening(self, key):
        """Whether the ways to open it on the phone are on the page. Connected, nobody needs them."""
        if key not in ("ready", "away", "attached"):
            return False
        return key != "attached" if self.ways is None else self.ways

    def consent(self):
        """What Y would do, down to the name and the address of the phone. None when that is not true any more."""
        if self.stage != "confirm" or not self.ask or self.link is None or not self.link.online:
            return None
        action, ident = self.ask
        if action == "second":
            second = self.facts.get("second")
            if not second or second["id"] != ident:
                return None
            return ("phone", action, ident, second["name"], self.facts.get("address"))
        phone = self.phone(ident) if action == "allow" else self.phone()
        if action == "allow" and (not phone or ident == self.facts.get("chosen")) \
                or action == "revoke" and not self.facts.get("chosen") \
                or action == "logout" and self.facts.get("state") != "Running":
            return None
        return ("phone", action, ident, phone and (phone["id"], phone["name"], phone["ip"]), self.facts.get("address"))

    def decided(self):
        action, ident = self.ask
        self.stage, self.ask = "main", None
        text, act = dict(allow=("正在允许", lambda: self.link.allow(ident)), revoke=("正在撤销", self.link.revoke),
                         second=("正在移除", lambda: self.link.drop_second(ident)),
                         logout=("正在退出", self.link.logout), close=("正在关闭", self.link.close_service))[action]
        self.go(text, act)

    def handle(self, k):
        if k.startswith("phone:"):
            self.line = k[6:]
            return None
        if k.startswith("way:"):
            self.way, self.ways, self.scroll = int(k[4:]), True, 0
            return None
        low = k.lower()
        if low not in KEYS:
            return False
        if self.stage == "confirm":
            if low in ("y", "confirm"):
                if self.d.decide():
                    self.decided()
            elif low == "esc":
                self.stage, self.ask = "main", None
            elif low in ("up", "down"):
                self.scroll = max(0, self.scroll+(1 if low == "down" else -1))
            else:
                return False
            return None
        if low == "esc":
            if self.stage == "pick":
                self.stage = "main"
                return None
            return self.d.clear()
        if low in ("up", "down"):
            if self.listing():
                ids = [p["id"] for p in self.facts["phones"]]
                self.line = ids[(ids.index(self.selected()["id"])+(1 if low == "down" else -1)) % len(ids)]
            else:
                self.scroll = max(0, self.scroll+(1 if low == "down" else -1))
            return None
        if low == "enter":
            return self.step()
        offered = {key for key, *_ in self.quiet()}
        if low in ("tab", "left", "right"):
            if "Tab" not in offered and not self.opening(self.now().key):
                return False            # nothing to open yet
            if self.opening(self.now().key):
                self.way = (self.way+(-1 if low == "left" else 1)) % len(WAYS)
            self.ways, self.scroll = True, 0
            return None
        if low == "c":
            text = self.address()
            if not text:
                return False
            self.d.hands.ask("copy", copy, text, then=lambda _: self.d.notify("已复制 "+(text if len(text) < 40 else "登录地址"), 2),
                             failed=lambda _: self.d.notify("没能复制"), limit=4)
            return None
        if low == "f" and self.way == 2 and self.opening(self.now().key) and self.facts.get("keys"):
            self.prints, self.scroll = not self.prints, 0
            return None
        if low.upper() not in offered:
            return False
        if low == "p":
            self.go("正在暂停", self.link.pause)
        elif low == "t":
            self.link.check()
        elif low == "n":
            if self.now().key == "login":
                self.sign_in(True)
            else:
                self.stage, self.line = "pick", self.facts.get("chosen", "")
        elif low == "b":
            self.question("second", self.facts["second"]["id"])
        elif low == "x" and not self.facts.get("attached"):
            self.go("正在关闭", self.link.close_service)
        else:
            self.question(dict(v="revoke", l="logout", x="close")[low])
        return None

    # ---------- what the page says ----------

    def quiet(self):
        """The rest that can be done here: (key, words, action)."""
        key, facts = self.now().key, self.facts
        items = []
        if self.stage == "pick":
            return items
        if key == "attached" and not self.opening(key):
            items.append(("Tab", "怎么在手机上打开", "tab"))
        if key == "login" and facts.get("url"):
            items += [("C", "复制登录地址", "c"), ("N", "换一个登录页", "n")]
        if key in ("ready", "away", "attached"):
            items.append(("P", "暂停", "p"))
        if key in ("ready", "attached"):
            items.append(("T", "测延迟", "t"))
        if facts.get("chosen") and any(p["id"] != facts["chosen"] for p in facts.get("phones", ())):
            items.append(("N", "换一台", "n"))
        if facts.get("chosen"):
            if facts.get("second"):
                items.append(("B", "移除内置连接", "b"))
            items.append(("V", "撤销授权", "v"))
        if facts.get("state") == "Running" and facts.get("address"):
            items.append(("L", "退出 Tailscale", "l"))
        if self.link is not None and self.link.online:
            items.append(("X", "关闭接入", "x"))
        return items

    def headline(self):
        """(mark, its colour, title, lines, button). button: (words, whether it waits for the user)."""
        now, facts = self.now(), self.facts
        key, phone = now.key, self.phone()
        name = called(phone) if phone else "手机"
        long = time.monotonic()-self.since[1]
        if key == "missing":
            return "○", QUIET, "这台 Mac 上没有 Herdr Link", ["装好以后，手机就能从这里接着用终端里的会话。"], None
        if key == "old" and time.monotonic()-self.d.born < 3:
            return "●", ACCENT, "正在读取手机的状态", [], None
        if key == "old":
            return ("●" if now.short == "已连接" else "○", ACCENT if now.short == "已连接" else QUIET, now.long,
                    ["正在运行的 Herdr Link 还是旧版。更新以后，手机就在这里管理。"], None)
        if key == "closed":
            return "■", QUIET, "手机接入已关闭", ["手机现在连不进来。允许过的手机还记着。"], ("打开接入", False)
        if key == "gone":
            if time.monotonic()-self.started < 12 or time.monotonic()-self.d.born < 8:
                return "●", ACCENT, "正在启动", ["它在菜单栏里运行，通常几秒钟就好。"], None
            return "✗", BAD, "Herdr Link 没有在运行", ["它在菜单栏里运行，平时会自己启动。"], ("再启动一次", False)
        if key == "starting":
            return ("●", ACCENT, "正在连上 Tailscale",
                    ["还没有连上。检查一下网络或代理。" if long > 16 else "通常几秒钟就好。"], None)
        if key == "admin":
            return "◆", LAMP, "等网络管理员批准这台 Mac", ["在 Tailscale 的管理页面里批准它，这里会自己更新。"], None
        if key == "login":
            if self.want > time.monotonic():
                line = "正在取登录页，马上在浏览器里打开。"
            elif self.want and not facts.get("url"):
                line = "没有拿到登录页。检查网络或代理，再试一次。"
            elif self.opened and self.opened == facts.get("url"):
                line = "登录页已经在这台 Mac 的浏览器里打开。登录后，这里会自己更新。"
            else:
                line = "Mac 和手机用同一个账号，就在同一个私网里，别人连不进来。"
            return "◆", LAMP, "先登录 Tailscale", [line], ("在浏览器里登录", True)
        if key == "alone":
            return "○", QUIET, "还没有看到手机", ["在手机上打开 Tailscale，登录同一个账号并连上，它就会出现在这里。"], None
        if key == "pick":
            return ("◆", LAMP, "允许哪台手机？" if len(facts["phones"]) > 1 else "允许这台手机？",
                    ["这里只列出同一个账号里的 iPhone 和 iPad。"], ("允许这台", True))
        if key == "absent":
            return "○", QUIET, "允许过的手机不在这个私网里", ["在手机上打开 Tailscale，登录同一个账号。"], None
        if key == "paused":
            return "■", QUIET, name, ["已暂停。它现在连不进来，授权还在。"], ("继续接入", False)
        if key in ("ready", "away") and facts.get("second"):
            return "○", INK if key == "ready" else QUIET, name, [], None
        if key == "away":
            return "○", QUIET, name, ["不在线。在手机上打开 Tailscale。"], None
        if key == "ready":
            return "○", INK, name, ["在线，随时可以打开。"], None
        way = way_of(facts)
        client = dict(ios="App", safari="Safari").get(facts.get("webKind"), "Termius")
        return "●", ACCENT, name, [f"已连接，在用 {client}"+(f"，{way}" if way else "")+"。"], None

    def notes(self, room):
        """What the host has to say: something is wrong, or the result of a measurement."""
        facts, rows = self.facts, []
        if facts.get("info"):
            rows += words(clean(facts["info"]), room, BAD)
        if facts and not facts.get("available"):
            rows += words("Herdr 现在没有回应，手机打开后看不到会话。", room, BAD)
        if facts.get("second") and self.now().key in ("ready", "away", "attached", "paused"):
            second = facts["second"]
            primary = "在线" if primary_online(facts) else "现在不在线"
            app = "在线" if second["online"] else "现在不在线" if second["name"] else "未找到"
            rows += words(f"Tailscale {primary}，App 内置连接{app}。", room, DIM)
        if self.now().key in ("ready", "attached"):
            said = " ".join(clean(facts.get("check", "")).replace(" ms", " 毫秒").split())
            rows += words(said, room, QUIET) if said else []
            rows += words(clean(facts["hint"]), room, QUIET) if facts.get("hint") else []
        if facts.get("attached") and facts.get("webKind") not in ("ios", "safari") and facts.get("inputCheck") in HEARD:
            rows += words(HEARD[facts["inputCheck"]], room)
        return rows

    def phones(self, w):
        """The list, one row for each phone. Narrow windows put the address below."""
        rows, chosen, tight = [], self.facts.get("chosen"), w < 46
        names = min(24, max(width(called(p)) for p in self.facts["phones"]))
        for phone in self.facts["phones"]:
            on = phone["id"] == self.selected()["id"]
            live = "在线" if phone["online"] else "不在线"
            row = Row([(1, HERE if on else " ", ACCENT, True, None, None),
                       (3, fit(called(phone), w-14 if tight else names), INK, on, None, None)])
            row.whole = "phone:"+phone["id"], on
            state = "已允许" if phone["id"] == chosen else ""
            rows.append(row)
            if tight:
                row.append((w-1-width(live), live, INK if phone["online"] else QUIET, False, None, None))
                below = Row([(3, phone["ip"]+("  "+state if state else ""), QUIET, False, None, None)])
                below.whole = "phone:"+phone["id"], False
                rows.append(below)
            else:
                row += [(5+names, phone["ip"], DIM, False, None, None), (22+names, live, INK if phone["online"] else QUIET, False, None, None)]
                if state:
                    row.append((30+names, state, QUIET, False, None, None))
        return rows

    def how(self, w, code):
        """How to open it on the phone. code: "below" the words' heading, "aside" when the page draws it
        beside everything, or "" when there is no room for all of it."""
        facts, room = self.facts, w-2
        tabs = Row([(0, "在手机上打开", INK, True, None, None)])
        at = 15
        for i, name in enumerate(WAYS):
            tabs.append((at, name, INK if i == self.way else DIM, i == self.way, f"way:{i}", "under" if i == self.way else None))
            at += len(name)+3
        if at+8 <= w:
            tabs += [(at, "Tab", INK, True, "tab", None), (at+4, "切换", DIM, False, "tab", None)]
        rows, address = [tabs, Row()], facts.get("address", "")
        copying = lambda text, dx: Row([(dx, text, ACCENT, False, "c", None), (dx+width(text)+3, "C", INK, True, "c", None),
                                        (dx+width(text)+5, "复制", DIM, False, "c", None)])
        if self.way == 0:
            rows += words("在手机上的 Herdr Link 里填这个地址：", room)+[copying(address, 2)]
            rows += words("只有允许过的手机连得上，不用输 Mac 的密码。", room, QUIET)
        elif self.way == 1:
            url = f"http://{address}/"
            if not facts.get("webReady"):
                return rows+words("网页还没有准备好，等几秒钟。", room)
            text = [("用手机的相机扫码，或在 Safari 里打开：" if code else "在手机的 Safari 里打开：", DIM), (url, None),
                    ("在分享菜单里，可以把它加到主屏幕。", QUIET), ("只有允许过的手机打得开，传输由 Tailscale 加密。", QUIET)]
            if code != "below":
                if not code and w >= 58:        # on the phone itself nobody can scan it
                    text.append(("窗口再大一些，这里会显示二维码。", QUIET))
                for part, fg in text:
                    rows += [copying(url, 2)] if fg is None else words(part, room, fg)
                return rows
            block, n = code_rows(url, 2)
            if n+2 > w:
                return self.how(w, "")
            beside = w-n-6 >= 24
            side = []
            for part, fg in text:
                side += [copying(url, 0)] if fg is None else words(part, w-n-6 if beside else room, fg, 0)
                side += [Row()]*(fg is None or part.endswith("："))*beside
            if not beside:
                shifted = [Row([(dx+2, *rest) for dx, *rest in row]) for row in side]
                return rows+shifted+[Row()]+block
            top = max(0, (len(block)-len(side))//2)
            for row, more in zip(block[top:], side):
                row += [(dx+n+5, *rest) for dx, *rest in more]
            return rows+block
        else:
            if facts.get("second") and not primary_online(facts):
                rows += words("Termius 需要手机上的 Tailscale 在线，请先打开它。", room, LAMP)
            rows += [copying(address, 10)]
            rows[-1].insert(0, (2, "主机", QUIET, False, None, None))
            for label, value in (("端口", "22"), ("用户名", "herdr"), ("密码", "留空，密钥也是")):
                rows.append(Row([(2, label, QUIET, False, None, None), (10, value, INK, False, None, None)]))
            if facts.get("keys"):
                rows.append(Row([(2, "F", INK, True, "f", None),
                                 (4, "收起指纹" if self.prints else "第一次连接时，核对主机指纹", DIM, False, "f", None)]))
            if self.prints:
                for key in facts["keys"]:
                    rows += [Row([(4, part, INK, False, None, None)]) for part in split(" ".join(key.split()), room-2)]
            elif facts.get("inputCheck") not in HEARD:
                rows += words("打开后按数字进入会话，Ctrl+B 后按回车回到首页。", room, QUIET)
        return rows

    def body(self, w, code):
        """All rows of the page above its keys."""
        air = [Row()]
        if self.stage == "pick":
            rows = [Row([(0, "换成哪台手机？", INK, True, None, None)])]+words("换过以后，原来的手机就连不进来了。", w-2, DIM, 0)
            return rows+air+self.phones(w)+air+[self.pressed("允许这台" if self.selected()["id"] != self.facts.get("chosen") else "就用这台", False)]
        mark, hue, title, lines, button = self.headline()
        rows = [Row([(0, mark, hue, False, None, None), (2, fit(title, w-2), INK, True, None, None)])]
        for line in lines:
            rows += words(line, w-2)
        rows += self.notes(w-2)
        if self.now().key == "pick":
            rows += air+self.phones(w)
        if button:
            rows += air+[self.pressed(*button)]
        if self.opening(self.now().key):
            rows += air+self.how(w, code)
        return rows

    @staticmethod
    def pressed(text, warm):
        return Row([(2, f" ↵ {text} ", ON if warm else INK, True, "enter", FILL if warm else PICK)])

    def asked(self):
        """(title, lines, words on the button) of the question."""
        return dict(
            allow=("允许这台手机？", ["它能看到并操作这里的所有终端，运行命令，访问你的文件。",
                                "先打开手机上的 Tailscale，核对上面的地址。只允许你自己的设备。", "以后随时可以暂停或撤销。"], "允许这台手机"),
            revoke=("撤销这台手机的授权？",
                    ["它会马上断开，也不能再连进来。", "要再用它，得重新允许一次。"], "撤销授权"),
            second=("移除手机 App 的内置连接？",
                    ["它是 Herdr Link 在手机上自己登录的身份，正在用的话会马上断开。", "手机上 Tailscale 的授权不变。要再用内置连接，在手机的连接页里重新设一次。"], "移除"),
            logout=("让这台 Mac 退出 Tailscale？", ["手机会断开，授权也会撤销。", "要再用手机，得重新登录，再允许一次手机。"], "退出 Tailscale"),
            close=("关闭手机接入？", ["手机现在连着，会马上断开。", "以后只能在这台 Mac 上再打开。"], "关闭接入"))[self.ask[0]]

    def subject(self):
        """What has to be read before Y counts: part -> text."""
        action, ident = self.ask
        if action == "second":
            return dict(name=self.facts["second"]["name"] or "未找到这台设备", id=ident)
        phone = self.phone(ident) if action == "allow" else self.phone()
        if action in ("logout", "close") or not phone:
            return dict(address="herdr-mac "+self.facts.get("address", ""))
        name = phone["name"]
        # A name with signs that cannot be shown exactly is no proof. The address always is.
        return {**(dict(name=name) if name and faithful(name) else {}), "address": phone["ip"]}

    # ---------- drawing ----------

    def draw(self, c, small=False):
        """small: the phone layout. No round ends there, and buttons that a thumb can hit."""
        if small:
            from mobile import title
            title(c, "手机")
            x, y, w = 1, 1 if c.h < 14 else 2, c.w-2
            c.told = True
        else:
            x, y, w = page(c, self.d, "手机", "在 iPhone 上接着用这里的会话")
        if self.stage == "confirm" and self.ask and self.consent() is not None:
            return self.draw_question(c, x, y, w, small)
        last = c.h-1 if small or c.h < 24 else c.h-2
        keys = self.flow(self.quiet(), w)
        low = c.h < 14          # there the quiet keys come after the rest, instead of taking its room
        top = last+1-(0 if low else len(keys)) if keys and not low else last if self.d.msg else last+1
        room = top-y-(c.h >= 24)
        rows, aside = self.body(w, "below"), None
        if len(rows) > room and any(row.code for row in rows):
            # Never a part of a code. It stands beside everything, or not at all.
            aside, n = code_rows(f"http://{self.facts['address']}/", 0)
            if len(aside) > top-y or w-n-3 < 34:
                aside = None
            rows = self.body(w-n-3 if aside else w, "aside" if aside else "")
        if low and keys:
            rows += [Row([part for dx, key, text, act in items for part in
                          ((dx, key, INK, True, act, None), (dx+width(key)+1, text, DIM, False, act, None))]) for items in keys]
            keys = []
        if len(rows) > room:
            rows = [row for row in rows if row or row.code]
        self.scroll = max(0, min(self.scroll, len(rows)-room))
        if self.listing() and len(rows) > room:
            at = next((i for i, row in enumerate(rows) if row.whole and row.whole[1]), 0)
            self.scroll = min(at, max(0, min(len(rows)-room, max(self.scroll, at-room+2))))
        for i, row in enumerate(rows[self.scroll:self.scroll+room]):
            self.put(c, row, x, y+i, w, small)
        for i, row in enumerate(aside or ()):
            c.pixels(x+w-len(row.code[1][0]), y+i, row.code[1])
        for i, items in enumerate(keys):
            for dx, key, text, act in items:
                c.key(x+dx, top+i, key, text, act)
        if len(rows) > room:
            c.key(*((x+6, 0) if small else (x+w-3, y-1)), "↑↓", "", "down")
        if self.d.msg:
            c.fill(x, last, w, 1, BG)
            for spot in [h for h in c.hits if h[1] == last and h[4] != "esc"]:
                c.hits.remove(spot)
            c.put(x, last, self.d.msg, INK, bold=True, n=w)

    @staticmethod
    def flow(items, w):
        """The quiet keys in as many rows as they need. None is ever left out."""
        rows, x = [], 0
        for key, text, act in items:
            size = width(key)+1+width(text)
            if not rows or x+size > w:
                rows.append([])
                x = 0
            rows[-1].append((x, key, text, act))
            x += size+3
        return rows

    def put(self, c, row, x, y, w, small):
        ground = BG
        if row.whole:
            act, on = row.whole
            c.hit(x, y, w, 1, act)
            if on:
                ground = SEL
                span = min(w, 66)
                c.fill(x, y, span, 1, SEL) if small else c.soft(x, y, span)
        if row.code:
            dx, pair = row.code
            c.pixels(x+dx, y, pair)
        for dx, text, fg, bold, act, tone in row:
            under = tone == "under"
            tone = None if under else tone
            if small and tone:
                end = c.button(x+dx, y, text, act, INK, CARD)
                continue
            end = c.put(x+dx, y, text, fg, tone or ground, bold, n=w-dx, under=under)
            if tone:
                c.ends(x+dx, y, end-x-dx, tone)
            if act:
                c.hit(x+dx, y, end-x-dx, 1, act)

    def draw_question(self, c, x, y, w, small):
        """What will happen, in full, before it happens. Asked once, inside of the page."""
        head, lines, button = self.asked()
        need = self.subject()
        c.put(x, y, fit(head, w), INK, bold=True)
        y += 1
        foot = c.h-1 if small or c.h < 24 else c.h-2
        most = foot-y-3
        for part, text in need.items():
            used = c.spell(x, y, w, text, part, most=max(1, most))
            if used > most:
                c.put(x, y, "窗口再大一些才能确认", DIM, n=w)
                return
            y, most = y+used, most-used
        c.need = need
        y += c.h >= 16
        rows = [part for line in lines for part in fold(line, w)]
        room = max(1, foot-y-(2 if c.h >= 16 else 1))
        self.scroll = max(0, min(self.scroll, len(rows)-room))
        for i, text in enumerate(rows[self.scroll:self.scroll+room]):
            c.put(x, y+i, text, DIM, n=w)
        y += min(room, len(rows))+(c.h >= 16)
        if self.scroll+room >= len(rows):
            end = c.button(x, y, f" Y {button} ", "confirm", INK if small else ON, CARD if small else FILL, soft=not small)
            c.wants = self.consent()
            if end+10 <= x+w:
                c.key(end+3, y, "Esc", "取消", "esc")
        else:
            c.key(x, y, "↓", "看完再确认", "down")
        if self.d.msg:
            c.put(x, foot if foot > y else c.h-1, self.d.msg, INK, bold=True, n=w)


def split(text, n):
    """Break anywhere. A fingerprint has no words."""
    return [text[i:i+n] for i in range(0, len(text), max(1, n))]
