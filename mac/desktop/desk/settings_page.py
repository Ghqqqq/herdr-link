"""The page 设置: one row for each thing that can be chosen, and it holds at once. What a choice does to files: look.py."""
from frame import hints, page
import look
from paint import ACCENT, BG, DIM, HERE, INK, QUIET, SEL, fit, width
from phone_page import standing

SAYS = dict(wallpaper="铺在整个窗口的后面", strength="壁纸透出来多少", sky="首页最下面的天空和小动物", icon="程序坞里 Ghostty 的图标",
            fugato="worker 开工时在旁边打开",
            model="新会话用哪个模型", effort="想得越深越慢，也越费额度", phone="连接、授权、怎么在手机上打开")
BY_HAND = "按 ⌘⇧, 生效"
SHORT = dict(claude="Claude", codex="Codex", agy="Agy")


class SettingsPage:
    def __init__(self, desk):
        self.d = desk
        self.at = ""
        self.off = 0
        self.asking = look.learn()

    def consent(self):
        """Nothing here needs a second question. Everything can be taken back."""
        return None

    def rows(self):
        """(key, name, what of it). Without a key: a heading, or a free row."""
        now = self.d.settings
        new = [(f"{kind}.{part}", name if part == look.PARTS[0] else "", look.LABELS[part])
               for kind, name in look.NAMES.items() for part in look.PARTS]
        return [("", "外观", ""), *((key, look.LABELS[key], "") for key in ("wallpaper", "strength", "sky", "icon", "fugato") if key in now),
                ("", "", ""), ("", "新会话", ""), *new, ("", "", ""), ("phone", "手机", "")]

    def here(self):
        keys = [key for key, *_ in self.rows() if key]
        return self.at if self.at in keys else keys[0]

    # ---------- what a key does ----------

    def handle(self, k):
        low = k.lower()
        if low == "esc":
            return self.d.clear()
        if low in ("up", "down", "tab"):
            keys = [key for key, *_ in self.rows() if key]
            self.at = keys[(keys.index(self.here())+(-1 if low == "up" else 1)) % len(keys)]
        elif k.startswith("row:"):
            self.at = k[4:]
        elif low in ("enter", "right", "i") and (self.here() == "phone" or low == "i"):
            self.d.show("phone")
        elif low in ("left", "right", "enter") and self.here() != "phone":
            values = [v for v, _ in look.options(self.here(), self.d.settings)]
            step = values[(values.index(self.d.settings[self.here()])+(-1 if low == "left" else 1)) % len(values)]
            self.change(look.put, {self.here(): step})
        elif low == "z":
            before = self.d.settings
            if self.change(look.undo) is None:
                self.d.notify("没有可以撤回的了", 2)
            self.at = next((key for key, value in self.d.settings.items() if value != before.get(key)), self.at)
        else:
            return False
        return None

    def change(self, act, *args):
        try:
            reload = act(*args)
        except (OSError, ValueError):       # the disk, or another program was faster
            self.d.notify("没能保存，再试一次")
            reload = False
        self.d.reread()
        if reload:
            say = lambda done: None if done is True else self.d.notify(BY_HAND, 10)
            self.d.hands.ask("reload", look.tell, then=say, failed=say, again=True)
        return reload

    # ---------- what the page says ----------

    def value(self, key):
        """(words, whether somebody has chosen it)."""
        if key == "phone":
            return standing(self.d.link, self.d.connection).short, True
        value = self.d.settings[key]
        return dict(look.options(key, self.d.settings))[value], value != ""

    def says(self, key):
        now, (kind, _, part) = self.d.settings, key.rpartition(".")
        if part == "access":
            return look.ACCESS[now[key]][1]
        if key == "wallpaper" and now[key] not in look.PAPERS:
            return "没有图片，只留底色" if now[key] == "plain" else "你的图片。字不清楚就调淡"
        if key == "fugato" and now[key] == "off":
            return "按 Ctrl+B 再按 F 打开和关闭"
        if key == "strength" and now["wallpaper"] == "plain":
            return "有壁纸时才看得出来"
        if kind and not look.MODELS[kind]:
            return "正在问它有哪些模型" if self.asking.is_alive() else "现在问不到它有哪些模型"
        return SAYS[part]

    # ---------- drawing ----------

    def draw(self, c, small=False):
        """small: the phone layout. No round ends there, and buttons that a thumb can hit."""
        if small:
            from mobile import title
            title(c, "设置")
            x, y, w = 1, 1 if c.h < 14 else 2, c.w-2
            c.told = True
        else:
            x, y, w = page(c, self.d, "设置", "选了就生效")
        wide, tight = w >= 76, w < 44
        foot = c.h-1 if small or c.h < 24 else c.h-2
        rows, here = self.rows(), self.here()
        room = foot-y-(not wide)-(c.h >= 24)
        if len(rows) > room:
            rows = [row for row in rows if any(row)]
        at = next(i for i, row in enumerate(rows) if row[0] == here)
        self.off = max(0, min(at-(at == 1), len(rows)-room, max(self.off, at-room+1)))
        name = 3 if not tight else 2
        part = name+(13 if not tight else 7)
        col = part+(11 if not tight else 9)
        for i, (key, text, what) in enumerate(rows[self.off:self.off+room]):
            row, on = y+i, key == here
            ground = SEL if on else BG
            if key:
                c.hit(x, row, w, 1, "row:"+key)
            if on:
                c.fill(x, row, w, 1, SEL) if small else c.soft(x, row, w)
                c.put(x+(not tight), row, HERE, ACCENT, ground, True)
            if not key:
                c.put(x, row, text, INK, bold=True)
                if text == "外观" and "wallpaper" not in self.d.settings:
                    c.put(x+7, row, "没有找到 Ghostty 的设置，壁纸和图标在这里改不了", QUIET, n=w-7)
                continue
            if what and (text or not i):        # its first row may not be in view
                text = (SHORT if tight else look.NAMES)[key.partition(".")[0]]
            c.put(x+name, row, text, INK if on else DIM, ground, on)
            c.put(x+part, row, what, INK if on else DIM, ground)
            self.choice(c, key, x+col, row, w-col-1, on, ground)
            if wide:
                c.put(x+45, row, self.says(key), DIM if on else QUIET, ground, n=w-46)
        if len(rows) > room:
            c.key(*((x+6, 0) if small else (x+w-3, y-1)), "↑↓", "", "down")
        if not wide:
            c.put(x, foot-1, self.says(here), DIM, n=w)
        self.keys(c, x, foot, w, small)

    def choice(self, c, key, x, y, room, on, ground):
        """The value, between the two ways to change it on the row where you are."""
        text, chosen = self.value(key)
        if key == "phone":
            c.key(c.put(x, y, text, INK, ground, on)+2, y, "↵", "打开", "enter", ground)
            return
        if on:
            c.put(x-2, y, "‹", ACCENT, ground, True)
            c.hit(x-3, y, 3, 1, "left")
        text = fit(text, min(room, 18))
        end = c.put(x, y, text, INK if chosen or on else DIM, ground, on)
        if on:
            end = c.put(end+1, y, "›", ACCENT, ground, True)
            c.hit(x, y, end-x+1, 1, "right")

    def keys(self, c, x, y, w, small):
        d, back = self.d, bool(look.history())
        if small and not d.msg:
            from mobile import buttons
            buttons(c, y, [("↑", "up", INK), ("↓", "down", INK), ("‹", "left", INK), ("›", "right", INK), ("Z 撤回", "z", INK if back else DIM)])
        elif small:
            c.put(x, y, d.msg, INK, bold=True, n=w)
        else:
            does = ("↵", "打开", "enter") if self.here() == "phone" else ("← →", "更改", "right")
            hints(c, d, x, w, [("↑↓", "选择", "down"), does, *[("Z", "撤回", "z")]*back])
