"""Wire limits and the small, explicit set of fields that can cause effects."""
from functools import lru_cache
import json
import re
import time
import unicodedata

# The host enforces the 100 KiB WebSocket limit before adding routing fields.
UP = 128 * 1024
DOWN = 2 * 1024 * 1024
TERMINAL = re.compile(r"term_[A-Za-z0-9_-]{1,96}")
# Internal lock/ledger target. An explicit ref can never name this value.
FOCUSED = "@focused"
NONCE = re.compile(r"[A-Za-z0-9_-]{8,64}")
AGENTS = {"codex": "Codex", "claude": "Claude Code", "agy": "Antigravity", "shell": "终端"}
ACTIONS = {"send", "send.cancel", "answer", "launch", "rename", "stop", "close", "engine.set", "look.set", "folders.make"}
LOOK_ITEMS = ("wallpaper", "strength", "sky", "icon")
LOOK_DEFAULTS = {f"{agent}.{part}" for agent in ("claude", "codex", "agy")
                 for part in ("model", "effort", "access")}
MESSAGES = {
    "gone": "会话或操作记录已不存在，请返回列表查看。",
    "engine": "这个模型或思考深度不可用，请重新选择。",
    "stale": "页面已变化，请查看最新内容。",
    "replaced": "已被新的模型或思考深度选择替代。",
    "folder_gone": "原来的文件夹已不存在，无法接着聊。",
    "denied": "无法访问这个文件夹，请在 Mac 上检查权限。",
    "waiting": "还在等 Mac 打开文件夹，请稍后再试。",
    "exists": "这里已有同名项目。",
    "open": "这个会话已经打开。",
    "changed": "终端中的助手或会话已变化，未发送。",
    "draft": "输入框里已有文字，请在终端中查看，未发送。",
    "paste_unverified": "没能核对粘贴的长文，没有按回车。重发前请先在 Mac 上查看输入框。",
    "busy": "会话正忙，请稍后查看。",
    "prompt_pending": "有待处理的请求，请先查看。",
    "prompt_changed": "请求已变化，请查看最新内容。",
    "unknown_command": "助手不认识这条命令，已清空输入框。",
    "ticks_changed": "部分勾选可能已改变，未提交答案。请查看最新选项。",
    "submit_uncertain": "答案可能已提交，请查看会话确认，勿重复提交。",
    "expired": "消息已过期，请检查时间后重新发送。",
    "invalid": "操作无效，请检查内容后重试。",
    "too_long": "内容过长，请缩短后重试。",
    "full": "附件总大小超过限制，请减少文件后重试。",
    "offline": "连接已断开，请重新连接。",
    "mismatch": "此操作与原来的内容不同，请检查会话。",
    "not_running": "任务没有运行，请查看会话。",
    "unavailable": "目前无法确认结果，请查看会话。",
    "bottom": "无法确认终端底部的当前画面，请在终端中查看。",
    "one_line": "此处只能输入一行，请去掉换行。",
    "not_sent": "会话已创建，第一条消息未发送。",
    "dropped": "打断时它还在排队，没有被读到。",
    "at_work": "会话刚刚开始工作，没有关闭。请再确认一次。",
    "close_unclear": "没能看清会话是否还在工作，没有关闭。请再确认一次。",
    "still_open": "没有关闭，请在 Mac 上查看这个会话。",
}


class Reject(Exception):
    """No effect, unless an earlier step has already been issued."""


class Refused(Reject):
    """The assistant has looked at it and said no. The same again brings nothing."""


class WaitTurn(Reject):
    """No input was accepted. A new turn won the race with a deferred send."""


def require(value, code="invalid"):
    if not value:
        raise Reject(code)


def now():
    return time.time_ns() // 1_000_000


def encode(message):
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def integer(value, low=0, high=2**63 - 1):
    require(type(value) is int and low <= value <= high)
    return value


def token(value, length=512):
    require(isinstance(value, str) and 0 < len(value) <= length and value.isprintable())
    return value


def terminal_id(value):
    require(isinstance(value, str) and TERMINAL.fullmatch(value))
    return value


def nonce(value):
    require(isinstance(value, str) and NONCE.fullmatch(value))
    return value


def typed(value, newline=True):
    require(isinstance(value, str) and value)
    require(all((newline and ch == "\n") or unicodedata.category(ch) not in ("Cc", "Cs")
                for ch in value))
    require(len(value.encode()) <= 16384, "too_long")
    return value


def action(message):
    """Ignore extensions and routing metadata. Only these values enter the MAC."""
    kind = message["type"]
    data = dict(type=kind, nonce=nonce(message.get("nonce")))
    if kind == "send.cancel":
        return dict(data, ref="@cancel", target=nonce(message.get("target")))
    if kind == "folders.make":
        name = message.get("name")
        require(isinstance(name, str) and all(unicodedata.category(ch) not in ("Cc", "Cs") for ch in name))
        name = name.strip()
        require(1 <= len(name.encode()) <= 255 and not name.startswith(".") and "/" not in name and ":" not in name)
        return dict(data, ref=token(message.get("ref")), name=name)
    if kind == "launch" and "folder" in message:
        require(not message.keys() & {"ref", "path", "folderKey", "resume", "reopen"})
        data["folder"] = token(message["folder"])
    if kind == "look.set":
        key, value = message.get("key"), message.get("value")
        require(isinstance(key, str) and (key in LOOK_ITEMS or key in LOOK_DEFAULTS))
        require(isinstance(value, str) and len(value) <= 512 and value.isprintable() and "/" not in value)
        return dict(data, ref="@look", key=key, value=value)
    if kind == "launch" and "reopen" in message:
        require(message.get("kind") == message.get("agent") == "claude")
        require(not message.keys() & {"ref", "path", "folderKey", "resume", "text", "access", "model", "effort"})
        tid = terminal_id(message["reopen"])
        return dict(data, ref=tid, reopen=tid, kind="claude", agent="claude",
                    key=token(message.get("key")), turnAt=integer(message.get("turnAt")))
    if kind in ("launch", "engine.set"):
        for field in ("model", "effort"):
            if field in message:
                value = message[field]
                require(isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,79}", value), "engine")
                data[field] = value
        if kind == "engine.set":
            require("model" in data or "effort" in data)
            require("kind" not in message and message.get("agent") in ("claude", "codex", "agy"))
            data.update(agent=message["agent"], key=token(message.get("key")))
        elif message.get("kind") == "shell":
            require("model" not in data and "effort" not in data, "engine")
    if kind == "launch":
        require(isinstance(message.get("kind"), str) and message["kind"] in AGENTS)
        data.update(ref=terminal_id(message["ref"]) if "ref" in message else FOCUSED,
                    kind=message["kind"])
        if "resume" in message:
            require(data["kind"] != "shell" and "ref" not in message and "path" not in message)
            data["resume"] = token(message["resume"])
        if data["kind"] != "shell" and "access" in message:
            require(message["access"] in ("full", "ask"))
            data["access"] = message["access"]
        if "path" in message:
            require(isinstance(message["path"], str))
            require(len(message["path"]) <= 200, "too_long")
            data["path"] = message["path"]
        if "folderKey" in message:
            key = message["folderKey"]
            require("ref" in message and data.get("path", "").startswith("…")
                    and isinstance(key, str) and re.fullmatch(r"[a-f0-9]{64}", key), "folder_gone")
            data["folderKey"] = key
        if "text" in message:
            # Never turn a launch draft into an unconfirmed shell command.
            require(data["kind"] != "shell")
            data["text"] = typed(message["text"])
        return data
    data["id"] = terminal_id(message.get("id"))
    if kind == "send":
        require(message.get("mode") in ("submit", "fill"))
        if "when" in message:
            require(message["when"] == "next" and message["mode"] == "submit")
            data["when"] = "next"
        require(isinstance(message.get("agent"), str) and message["agent"] in AGENTS)
        for flag in ("sure", "close"):
            if flag in message:
                require(type(message[flag]) is bool)
            if message.get(flag):
                require(message["agent"] != "shell" and "mac" not in message)
                data[flag] = True
        if "mac" in message:
            mac = message["mac"]
            require(message["agent"] != "shell" and isinstance(mac, dict)
                    and mac.get("do") in ("join", "aside"))
            # A blank editor needs neither an erasure nor a joining newline.
            old = typed(mac.get("text"))
            if old.strip():
                data["mac"] = dict(text=old, do=mac["do"])
        files = message.get("files", [])
        require(isinstance(files, list) and len(files) <= 10)
        if files:
            require(message["agent"] != "shell" and all(
                isinstance(f, str) and re.fullmatch(r"f_[0-9a-f]{32}", f) for f in files))
            require(len(set(files)) == len(files))
            data["files"] = files
        text = message.get("text")
        data.update(agent=message["agent"], key=token(message.get("key")),
                    text="" if files and text == "" else typed(text), mode=message["mode"],
                    madeAt=integer(message.get("madeAt")))
    elif kind == "rename":
        title = typed(message.get("title"), newline=False).strip()
        require(title and title != "Herdr · 首页")
        require(len(title) <= 64, "too_long")
        data["title"] = title
        if "agent" in message or "key" in message:
            require(isinstance(message.get("agent"), str) and message["agent"] in AGENTS)
            data.update(agent=message["agent"], key=token(message.get("key")))
    elif kind == "close":
        require(isinstance(message.get("agent"), str) and message["agent"] in AGENTS)
        require(type(message.get("working")) is bool)
        data.update(agent=message["agent"], key=token(message.get("key")), working=message["working"])
        if "clean" in message:
            require(type(message["clean"]) is bool)
            if message["clean"]:
                data["clean"] = True
    elif kind == "stop" and "turnAt" in message:
        data["turnAt"] = integer(message["turnAt"])
    elif kind == "answer":
        data.update(prompt=token(message.get("prompt")), fp=token(message.get("fp")))
        fields = message.keys() & {"option", "options", "text"}
        require(len(fields) == 1 or fields == {"options", "text"})
        if "options" in message:
            ids = message["options"]
            require(isinstance(ids, list) and len(ids) <= 9)
            # The answer is a set. Its order must not affect nonce replay.
            data["options"] = sorted(token(i) for i in ids)
            require(len(set(ids)) == len(ids))
        elif "option" in message:
            data["option"] = token(message["option"])
            require(data["option"] != "text")
        if "text" in message:
            if isinstance(message["text"], str):
                require(not re.search(r"[\r\n\u2028\u2029]", message["text"]), "one_line")
            data["text"] = typed(message["text"])
    return data


@lru_cache(maxsize=128)
def _send_preview(nonce, tid, code):
    # One worker per device. Let outcome and nonce replay include a recent
    # refusal without ever putting the draft or terminal text in SQLite.
    return {}


def result(nonce, status, code="", tid=None, *, kind=None, screen=None, draft=None, can_close=False, engine=None,
           agent=None, draft_read_only=False):
    record = dict(type="result", nonce=nonce, status=status, code=code,
                  message=MESSAGES.get(code, ""))
    if kind == "send" and status == "delivered" and code in ("turn", "queue", "new"):
        record.update(code="", into=code)
    if status == "pending" and code == "waiting":
        record["message"] = "正在等这一轮结束。"
    if kind == "engine.set":
        if engine is not None:
            record["engine"] = engine
        if status == "queued":
            record["message"] = "等 Mac 上空出来就立即生效。" if agent == "claude" else "这一轮结束后生效。"
    if ((kind == "send" and (status == "rejected" or status == "unknown" and code == "draft")
         or kind == "engine.set")
            and code in ("draft", "bottom", "prompt_pending", "prompt_changed", "unavailable")):
        preview = _send_preview(nonce, tid, code)
        if draft is not None:
            preview["draft"] = draft
            if draft_read_only:
                preview["draftReadOnly"] = True
            else:
                preview.pop("draftReadOnly", None)
        if screen is not None:
            preview["screen"] = screen
            if can_close and code == "prompt_pending":
                preview["canClose"] = True
            else:
                preview.pop("canClose", None)
        record.update(preview)
        if code == "prompt_pending":
            # The terminal can be blocked while its live bottom is
            # unreadable. Never substitute scrollback or invent a key.
            record.setdefault("screen", [])
    if code == "one_line":
        record["code"] = "invalid"
    if code == "ticks_changed":
        record["code"] = "prompt_changed"
    if code in ("bottom", "submit_uncertain", "still_open", "close_unclear"):
        record["code"] = "unavailable"
    if code == "at_work":
        record["code"] = "busy"
    if kind == "close" and code == "draft":
        record["message"] = "Mac 的输入框里还有没发的字，没有关闭。"
    if kind == "close" and code == "changed":
        record["message"] = "终端里的助手或会话已经变了，没有关闭。"
    if kind == "rename" and code == "changed":
        record["message"] = "终端里的助手或会话已经变了，没有保存对话名称。"
    if tid:
        record["id"] = tid
    if status == "delivered" and code == "busy":
        record["message"] = "只创建了终端，登录命令行尚未就绪，助手未启动。"
    if status == "unknown" and (kind == "send" or (kind == "launch" and tid)):
        record["message"] = "发送结果未确认，文字可能还在输入框里，请在终端中查看。"
        if kind == "send" and code == "draft" and "draft" in record:
            record["message"] = "未能核对粘贴的文字，没有按回车。请在终端中查看输入框。"
        if code in ("paste_unverified", "paste_unreadable"):
            record.update(code="draft" if code == "paste_unverified" else "unavailable",
                          message=MESSAGES["paste_unverified"])
    if status == "unknown" and kind == "folders.make":
        record["message"] = "无法确认文件夹是否已创建，请在 Mac 上查看。"
    # The ledger reconstructs results from their internal code, including after reconnect.
    if kind == "launch" and status == "delivered" and code.startswith("reopened."):
        record.update(code="", key=code.removeprefix("reopened."))
    if code == "reopen_args":
        record.update(code="unavailable", message="无法保留原来的启动参数，对话仍然开着。")
    if code == "reopen_failed":
        record.update(code="unavailable", message="对话已关闭，但没能重新打开，可以在历史里找到它")
    if code == "reopen_unconfirmed":
        record.update(code="unavailable", message="还不能确认对话是否重新打开，请查看终端")
    return record


def error(code="invalid", nonce=""):
    return dict(type="error", nonce=nonce, code=code, message=MESSAGES[code])

