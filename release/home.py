"""Replace one positively identified Herdr home, preserving every other pane."""
import json
import os
from pathlib import Path
import secrets
import shlex
import tempfile
import time

from package import DESK_VERSION
from probe import live, require, rpc

LABEL = "Herdr · 首页"
NEW_WORDS = ("需要你", "进行中", "最近", "个新结果", "都忙完了", "没有")
OLD_WORDS = ("Herdr", "HERDR", "等你确认", "进行中", "待处理", "会话", "首页", "终端",
             "任务看板", "继续工作", "打开项目")
NOT_READY = ("正在重连 Herdr", "正在连接 Herdr", "连不上 Herdr", "正在重新连接",
             "暂时只能看到基本状态", "暂时读不到")


def healthy_screen(view, modern):
    lines = [line.strip() for line in view.splitlines() if line.strip()]
    if modern and lines and any(line.startswith("会话 ") for line in lines[:5]):
        # Compact mode replaces the first heading when disconnected.
        if lines[0].startswith("HERDR"):
            return True
        if lines[0].startswith(NOT_READY):
            return False
    # Desk puts connection warnings in a heading. Titles and activities are free text.
    for line in lines:
        if line.startswith("Traceback (most recent call last)") or (len(lines) == 1 and "Traceback" in line):
            return False
        heading = line.startswith((*NEW_WORDS, "还没有", "新开", *NOT_READY)) or "个新结果" in line
        if (len(lines) == 1 or heading) and any(word in line for word in NOT_READY):
            return False
    if modern:
        return "新开" in view and any(word in view for word in NEW_WORDS)
    return any(word in view for word in OLD_WORDS)


def identity(p):
    return {k: p[k] for k in ("pane_id", "tab_id", "workspace_id", "terminal_id")}


def matches(p, key):
    return bool(key) and identity(p) == key


def marked(p):
    return (p.get("tokens") or {}).get("hd_home") == "1"


class Home:
    def __init__(self, root, fake, log):
        self.root, self.fake, self.log = root, fake, log
        self.sock = root / "herdr.sock"
        self.confirmed = set()

    def call(self, method, **params):
        return rpc(self.sock, method, **params)

    def snapshot(self):
        s = self.call("session.snapshot")["snapshot"]
        focus = s.get("focused_pane_id")
        tokens = next((p["tokens"] for p in s["panes"] if p["pane_id"] == focus and live(p)), None)
        s["panes"] = [p for p in s["panes"] if not live(p)]
        owner = tokens.get("hd_live_for") if tokens else focus
        ref = next((p for p in s["panes"] if p["pane_id"] == owner), None)
        if ref and tokens and (not ref.get("terminal_id") or ref["terminal_id"] != tokens.get("hd_live_tid")):
            ref = None
        s["reference"] = ref
        return s

    def check_replies(self, pid):
        try:
            flag = (self.root / "desk-state" / f"replies-{pid}").read_bytes()
        except FileNotFoundError:
            if pid in self.confirmed:
                return
            try:
                answer = input("无法检查首页草稿。重开首页会丢失没发出的回复，请先另存。确认继续请输入 y 并回车：")
            except (EOFError, OSError):
                answer = ""
            require(answer.strip().lower() == "y", "已取消，保留原首页。")
            self.confirmed.add(pid)
            return
        require(flag == b"0", "首页有没发出的回复，请先处理草稿再重试。")

    def guard(self, session, pane, *, starting=False, replacing=False):
        members = [p for p in session["panes"] if p["tab_id"] == pane["tab_id"]]
        require(len(members) == 1 and not pane.get("agent") and
                not any(a.get("pane_id") == pane["pane_id"] for a in session.get("agents", []))
                and (starting or marked(pane)), "首页标志不明确、有分屏或有助手，拒绝关闭。")
        info = self.call("pane.process_info", pane_id=pane["pane_id"])["process_info"]
        pid = info["shell_pid"]
        processes = info["foreground_processes"]
        # Herdr includes the bridge in the dashboard's foreground group.
        # Allow exactly the launcher and its optional local worker, never a shell or an agent.
        page = ["-I", str(self.root / "desk/desk.py"), "page"]
        worker = ["-I", "-B", str(self.root / "desk/bridge/worker.py")]
        # Since 3.4 the home starts it through its own script. An installation
        # meets both, the home it replaces and the one it has just opened.
        through = ["-I", "-B", str(self.root / "desk/desktop_bridge.py"), worker[-1]]
        require(pid == info["foreground_process_group_id"] and len(processes) in (1, 2) and
                sum(proc["pid"] == pid for proc in processes) == 1 and
                all(proc["name"].lower().startswith("python") and
                    proc.get("argv", [])[1:] in ([page] if proc["pid"] == pid else [worker, through])
                    for proc in processes),
                "首页进程已变化，拒绝关闭。")
        if replacing:
            self.check_replies(pid)
        return len(processes) == 2

    def plan(self):
        s = self.snapshot()
        found = [p for p in s["panes"] if marked(p) or p.get("label") == LABEL]
        require(len(found) <= 1, "有多个首页，无法安全地确定目标。")
        old = found[0] if found else None
        if old:
            self.guard(s, old, replacing=True)
        ref = old or s["reference"]
        require(ref, "没有可供首页使用的工作区。")
        return dict(old=identity(old) if old else None, workspace=ref["workspace_id"],
                    focused=bool(old and old["pane_id"] == s["focused_pane_id"]),
                    tag="首页-" + secrets.token_hex(8))

    @staticmethod
    def find(s, key):
        return next((p for p in s["panes"] if matches(p, key)), None)

    def rendered(self, key, *, modern=True, starting=False):
        deadline = time.monotonic() + (0.4 if self.fake else 12)
        ready_after = None
        while True:
            s = self.snapshot()
            p = self.find(s, key)
            require(p, "首页已退出。")
            if marked(p):
                worker = self.guard(s, p)
                if ready_after is None:
                    # Desk suppresses its missing-worker warning for three seconds.
                    # An unfocused home can take five seconds to refresh without a client.
                    delay = (0.1 if self.fake else 5.5) if modern and starting else 0
                    ready_after = time.monotonic() + delay
                view = self.call("pane.read", pane_id=p["pane_id"], source="visible", strip_ansi=True)["read"]["text"]
                if ((worker or not modern) and ready_after <= time.monotonic() < deadline
                        and healthy_screen(view, modern)):
                    return
            require(time.monotonic() < deadline, "首页未能正常绘制或桥接尚未就绪。")
            time.sleep(0.04 if self.fake else 0.25)

    def create(self, plan, backup, restoring=False):
        tag = plan["tag"] + ("-恢复" if restoring else "")
        s = self.snapshot()
        ref = self.find(s, plan["old"])
        folder = (ref or {}).get("foreground_cwd") or (ref or {}).get("cwd")
        if not folder or not os.path.isdir(folder):
            folder = str(self.root.parents[1])
        # The user's desk/.zshenv may be entirely their own, including on rollback.
        boot = Path(tempfile.mkdtemp(prefix="home-boot-", dir=backup))
        script = shlex.quote(str(self.root / "desk/desk.py"))
        (boot / ".zshenv").write_text(
            '[[ -n $HERDR_SOCKET_PATH && -n $HERDR_PANE_ID && $HDESK_BOOT == 1 ]] || exit 1\n'
            'unset ZDOTDIR HDESK_BOOT\n'
            f'exec /opt/homebrew/bin/python3 -I {script} page\n')
        created = self.call("tab.create", workspace_id=plan["workspace"], label=tag, focus=False,
                            cwd=folder, env={"ZDOTDIR": str(boot), "HDESK_BOOT": "1"})
        root = created["root_pane"]
        key = identity(next(p for p in self.snapshot()["panes"]
                            if p["pane_id"] == root["pane_id"] and
                            p["tab_id"] == created["tab"]["tab_id"]))
        require(key["terminal_id"] and root.get("terminal_id", key["terminal_id"]) == key["terminal_id"],
                "首页终端已变化。")
        (backup / ("restored.json" if restoring else "created.json")).write_text(json.dumps(key))
        self.log("恢复首页已创建" if restoring else "新首页已创建")
        return self.finish(key, restoring)

    def modern(self):
        # Both releases use hd_version=2. After swapping files back, the
        # restored desk's own VERSION distinguishes a 2.x from a 3.0 rollback.
        version = self.root / "desk/VERSION"
        return version.is_file() and version.read_text().strip() == DESK_VERSION

    def finish(self, key, restoring):
        self.rendered(key, modern=not restoring or self.modern(), starting=True)
        self.call("pane.rename", pane_id=key["pane_id"], label=LABEL)
        self.call("tab.rename", tab_id=key["tab_id"], label="首页")
        self.call("tab.move", tab_id=key["tab_id"], insert_index=0)
        self.log("首页绘制通过")
        return key

    def close(self, key, tag=None):
        s = self.snapshot()
        p = self.find(s, key)
        if p:
            starting = tag and not marked(p) and any(
                t["tab_id"] == key["tab_id"] and t.get("label") == tag for t in s["tabs"])
            self.guard(s, p, starting=starting, replacing=True)
            s = self.snapshot()
            p = self.find(s, key)
            require(key["terminal_id"] and p, "首页终端已变化，拒绝关闭。")
            # A confirmation or the final snapshot can take time. Check the live process and draft again.
            self.guard(s, p, starting=starting, replacing=True)
            self.call("pane.close", pane_id=p["pane_id"])
            require(not self.find(self.snapshot(), key), "首页仍在运行。")

    def replace(self, plan, backup):
        current = self.plan()
        require(current["old"] == plan["old"] and current["workspace"] == plan["workspace"],
                "安装期间首页或工作区已变化，已停止切换。")
        new = self.create(plan, backup)
        if plan["focused"] and self.snapshot()["focused_pane_id"] == plan["old"]["pane_id"]:
            self.call("pane.focus", pane_id=new["pane_id"])
        if plan["old"]:
            self.close(plan["old"])
        self.log("首页切换完成")
        self.rendered(new)
        require([identity(p) for p in self.snapshot()["panes"] if marked(p)] == [new],
                "首页数量或标志已变化。")

    def restore(self, plan, backup):
        s = self.snapshot()

        def recorded(name, tag):
            try:
                return json.loads((backup / name).read_text())
            except (FileNotFoundError, ValueError):
                # A kill can fall between tab.create and recording its terminal.
                pending = {t["tab_id"] for t in s["tabs"] if t.get("label") == tag}
                panes = [p for p in s["panes"] if p["tab_id"] in pending]
                require(len(panes) <= 1, "临时首页不明确，已保留所有窗格。")
                if panes:
                    key = identity(panes[0])
                    (backup / name).write_text(json.dumps(key))
                    return key
                return None

        new = recorded("created.json", plan["tag"])
        old = self.find(s, plan["old"])
        saved = recorded("restored.json", plan["tag"] + "-恢复")
        if not old and not self.find(s, new) and (backup / "installed").exists() and not saved:
            # A later upgrade can have restored this home with a fresh terminal.
            active = [p for p in s["panes"] if marked(p) and p.get("label") == LABEL]
            require(len(active) <= 1, "有多个首页，已保留所有窗格。")
            if active:
                self.guard(s, active[0])
                new = identity(active[0])
                (backup / "created.json").write_text(json.dumps(new))
        restored = plan["old"]
        if restored:
            if old:
                self.guard(s, old)  # The original can still be on a settings page.
            else:
                require(all(matches(p, new) or matches(p, saved) or not marked(p) for p in s["panes"]),
                        "出现其他首页，已保留所有窗格。")
                if self.find(s, saved):
                    restored = self.finish(saved, restoring=True)
                else:
                    restored = self.create(plan, backup, restoring=True)
        if new:
            if restored and s["focused_pane_id"] == new["pane_id"]:
                self.call("pane.focus", pane_id=restored["pane_id"])
            self.close(new, plan["tag"])
        if old:
            current = self.snapshot()
            survivor = self.find(current, restored)
            require(survivor, "原首页已退出。")
            self.guard(current, survivor)
        elif restored:
            self.rendered(restored, modern=self.modern())
        self.log("原首页状态已恢复")
