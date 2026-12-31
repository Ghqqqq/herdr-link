"""What a request says and how it can be answered. Pure functions on protocol v2 prompts."""
from collections import namedtuple
from functools import cached_property, lru_cache
import json
import re

from glyphs import faithful

COMMANDS = {"Bash command", "Run this command?", "Would you like to run the following command?"}
EDITS = {"Would you like to make the following edits?": "想修改文件", "Accept this file edit?": "想修改文件",
         "Allow creation of this file?": "想新建文件"}
PLANS = {"Would you like to proceed?", "Implement this plan?"}
CONTROLS = {"Submit": "提交", "Next": "下一题", "Select": "选好了", "Submit answers": "提交回答", "Cancel": "取消"}
PLACE = "Environment: "      # the one label of an agent that the bridge leaves in a note
MADE = re.compile(r"Do you want to (?:make this edit to|(create)) (.+)\?")
BOX = re.compile(r"\[(.)\]\s+(.*)")
KEY = re.compile(r"[a-z]|esc|enter|tab|shift\+tab")
# Labels that 批准 and 拒绝 say completely. Every other label is spelled out.
PLAIN = {"yes", "no", "approve", "reject", "yes, proceed", "yes, run command", "yes, just this once",
         "yes, accept this change", "yes, allow creation", "no, cancel", "no, decline",
         "no, deny creation", "no, reject this change"}

# One line of what the bridge has sent. raw: its beginning that lead says in the home's own words. text: the
# rest, which has to be on the screen character by character. look: "" for the main text, "note", "warning",
# or the first character of a line of a diff.
Line = namedtuple("Line", "key raw lead text look")
PARTS = "title", "detail", "note", "warning", "diff"


class Ask:
    """lead: what it wants, body: the exact command, file or question. lines: everything, for the card."""

    def __init__(self, p):
        self.p, self.kind = p, p["kind"]
        self.lead = ""
        self.elsewhere = ""     # what the bridge could not send
        self.step = "" if p.get("step") in (None, "1/1") else p["step"]
        self.lines, self.own = [], []       # own: said in the home's words, or a second time
        title = p["title"]
        sent = {k: p[k].split("\n") for k in PARTS if p.get(k)}
        detail, made = sent.get("detail", []), MADE.fullmatch(title)
        main, given = 0, bool("".join(detail).strip())      # how many lines of the detail are what it is about
        if self.kind == "plan":
            self.lead = "计划写好了，照着做吗？"
            self.elsewhere = "" if given else "计划在会话里，看过再回答"
        elif title in COMMANDS:
            self.lead, main = "想运行", len(detail)
            self.elsewhere = "" if given else "命令在会话里，看过再回答"
        elif made:
            self.lead = "想新建" if made[1] else "想修改"
        elif title in EDITS:
            self.lead, main = EDITS[title], 1
        if title in COMMANDS or title in EDITS or self.kind == "plan" and title in PLANS:
            self.own.append(Line(("title", 0), title, "", "", ""))
        elif made:
            sent["title"] = [title[:-1]]
            self.lines.append(Line(("title", 0), title[:-1-len(made[2])], "", made[2], ""))
        elif self.kind in ("choice", "text") and given and p["detail"].startswith(title):
            # The title is the beginning of this same question. Prove the entire detail on screen.
            self.own += [Line(("title", i), s, "", "", "") for i, s in enumerate(sent["title"])]
            main = len(detail)
        else:
            self.lines += [Line(("title", i), "", "", s, "") for i, s in enumerate(sent["title"])]
        self.lines += [Line(("detail", i), "", "", s, "") for i, s in enumerate(detail[:main])]
        self.body = "\n".join(line.text for line in self.lines)
        more = [Line(("detail", i), "", "", s, "note") for i, s in enumerate(detail[main:], main)]
        self.plan = [line.text for line in more]
        if self.kind != "plan":
            (self.own if made and detail == [made[2]] else self.lines).extend(more)
        self._note(sent.get("note", []))
        for i, s in enumerate(sent.get("warning", [])):
            self.lines.append(Line(("warning", i), "", "  " if i else "⚠ ", s, "warning"))
        self.warning = "warning" in sent
        self._diff(sent.get("diff", []), title, made)
        if self.kind == "plan":
            self.lines += more
        if p.get("more") or {key: raw+text for key, raw, _, text, _ in self.lines+self.own} != \
                {(k, i): s for k in sent for i, s in enumerate(sent[k])}:
            self.elsewhere = "请求在会话里，看过再回答"      # something would be left out

    def _note(self, lines):
        """What the agent says about it. Where it runs stands in a line of its own, with an empty one behind it."""
        lead, before = "说明：", ""
        for i, s in enumerate(lines):
            if s.startswith(PLACE):
                self.lines.append(Line(("note", i), PLACE, "环境：", s[len(PLACE):], "note"))
            elif not s and before.startswith(PLACE):
                self.own.append(Line(("note", i), "", "", "", "note"))
            else:
                self.lines.append(Line(("note", i), "", lead, s, "note"))
                lead = ""
            before = s

    def _diff(self, lines, title, made):
        """A header that only repeats the file named above is left out. Every other line is shown."""
        put = lambda i, *what: Line(("diff", i), *what)
        if len(lines) > 1 and not lines[-1]:
            self.own.append(put(len(lines)-1, "", "", "", ""))
            lines = lines[:-1]
        start = 0
        if len(lines) > 1 and lines[0].startswith("--- ") and lines[1].startswith("+++ "):
            old, new = lines[0][4:], lines[1][4:]
            bare = new.removeprefix("b/")
            named = {line.text for line in self.lines}
            fresh = old == "/dev/null" and (made and made[1] or title in ("Allow creation of this file?", "Create file"))
            if fresh or old.removeprefix("a/") == bare and old.startswith("a/") == new.startswith("b/"):
                start = 2
                self.own.append(put(0, lines[0], "", "", ""))
                if bare in named:
                    self.own.append(put(1, lines[1], "", "", ""))
                else:
                    self.lines.append(put(1, lines[1][:-len(bare)], "文件：", bare, "note"))
        for i, s in enumerate(lines[start:], start):
            head = i < 2 and not start and lines[0].startswith("--- ") and lines[1:2] and lines[1].startswith("+++ ")
            # An empty line of the file is sent with or without its blank.
            self.lines.append(put(i, s, "", "", "note") if s in ("", " ") else put(i, "", "", s, "note" if head else s[0]))

    @property
    def summary(self):
        """One line for a list, for the sidebar and for a folded request."""
        body = self.body or next((s for s in self.plan if s.strip()), "")
        body = " ".join(body.split())
        if self.kind == "plan":
            return "计划写好了，等你看" + ("  "+body if body else "")
        return self.lead+"  "+body if self.lead and body else self.lead or body

    @cached_property
    def needed(self):
        """Everything that the user has to have seen before an answer, by its place in the prompt."""
        p = self.p
        out = {line.key: line.text for line in self.lines if line.text}
        if self.step:
            out["step"] = self.step
        for o in p["options"]:
            if spelled(p, o):
                out["label", o["id"]] = o["label"]
            hint = hint_of(p, o)
            if hint:
                for i, line in enumerate(hint.split("\n")):
                    if line:
                        out["hint", o["id"], i] = line
        return out

    @cached_property
    def unclear(self):
        """Whether something in it cannot be shown exactly as it is."""
        return not all("\n" not in text and faithful(text) for text in self.needed.values())


def seal(p):
    """The complete prompt as one string. Two prompts with the same seal are the same."""
    return json.dumps(p, sort_keys=True, ensure_ascii=False)


@lru_cache(48)
def read(sealed):
    return Ask(json.loads(sealed))


def spelled(p, o):
    """Whether the words of an option have to be on the card. Yes and No are said by its buttons."""
    if o["label"] in CONTROLS:
        return False
    return not (p["kind"] != "choice" and plain(o) and (o is refusal(p) or o is options(p)[0] and o["role"] == "accept"))


def hint_of(p, o):
    """The explanation of an option. A single letter is only the agent's own key."""
    text = o.get("hint") or ""
    return "" if p["kind"] != "choice" and KEY.fullmatch(text) else text


def sound(p):
    """Whether a prompt has all that is needed to show it and to answer it."""
    text = lambda o, *keys: all(isinstance(o.get(k), str) and o[k] for k in keys)
    if not (isinstance(p, dict) and text(p, "id", "fp", "kind", "title") and isinstance(p.get("options"), list)):
        return False
    return (p["kind"] in ("approval", "choice", "plan", "text")
            and all(isinstance(p.get(k) or "", str) for k in ("detail", "note", "warning", "diff", "step"))
            and all(isinstance(o, dict) and text(o, "id", "label", "role") and isinstance(o.get("hint") or "", str)
                    for o in p["options"])
            and len({o["id"] for o in p["options"]}) == len(p["options"]))


def options(p):
    """What the arrow keys go through. The first one is what Y means at the start."""
    rows = p["options"]
    if p["kind"] == "choice":
        return [o for o in rows if o["role"] != "reject"]
    first = next((o for o in rows if o["role"] == "accept"), None)
    no = refusal(p)
    return ([first] if first else []) + [o for o in rows if o is not first and o is not no]


def refusal(p):
    return next((o for o in p["options"] if o["role"] == "reject"), None)


def label(o):
    return CONTROLS.get(o["label"], o["label"])


def plain(o):
    return o["label"].lower() in PLAIN


def verb(p, o):
    """The words on the main button."""
    if p["kind"] == "choice":
        box = BOX.match(o["label"])
        if box:
            return ("勾选 " if box[1] == " " else "取消勾选 ")+box[2]
        return CONTROLS.get(o["label"]) or "选 "+o["label"]
    if o["role"] == "accept" and o is options(p)[0]:
        return "批准"
    return "选这一项"


def said(p, o):
    """What the user decided. 批准 and 拒绝 only for what they really mean."""
    if o is refusal(p):
        return "取消" if p["kind"] == "choice" else "拒绝"
    if p["kind"] == "choice":
        return verb(p, o)
    return "批准" if verb(p, o) == "批准" else f"选「{' '.join(o['label'].split())}」"


def toggles(o):
    return bool(BOX.match(o["label"]))


def follows(old, new):
    """Whether new is the same list after one of its boxes was ticked."""
    def bare(p):
        facts = {k: v for k, v in p.items() if k not in ("id", "fp", "options")}
        rows = [{k: v for k, v in o.items() if k not in ("label", "checked")} | {"label": BOX.sub(r"\2", o["label"])}
                for o in p["options"] if not (p.get("multi") and o["id"] == "continue" and o["label"] == "Submit")]
        return facts, rows

    return any(toggles(o) for o in old["options"]) and bare(old) == bare(new)
