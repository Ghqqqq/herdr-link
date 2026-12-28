"""Model names and evidence. No terminal input, filesystem or account access."""
import re

from wire import require

LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
# Claude Code 2.1.354: /model (the first "Default" row duplicates Opus).
# The served model-catalog cache can be empty. Don't infer access from a
# model id accepted by --model or from the list of all providers in the binary.
CLAUDE = {"opus": ("Opus 5.6", "xhigh"), "fable": ("Fable 5.2", "xhigh"),
          "sonnet": ("Sonnet 5.6", "medium"), "haiku": ("Haiku 5.5", "medium")}
# agy 1.6.4 footer and gen_metadata use display names, not --model ids.
AGY = {"Gemini Neon": "gemini-4-neon", "Gemini Carbon": "gemini-4-carbon",
       "Gemini Hydrogen": "gemini-4-hydrogen", "Gemini Helium": "gemini-helium",
       "Claude Opus 5.5": "claude-opus-5-5", "Claude Sonnet 5.5": "claude-sonnet-5-5"}
ORCHESTRATORS = {"Orchestrator (Neon)": "gemini-pro-orchestrator-neon",
                 "Orchestrator (Carbon)": "gemini-pro-orchestrator"}
CODEX_ID = re.compile(r"(?:gpt-[0-9]|o[134])[a-z0-9.-]{0,60}")
EFFORT = r"none|minimal|low|medium|high|xhigh|max|ultra|persistent"
CLAUDE_NAME = r"(?:Opus|Sonnet|Haiku|Fable) \d+(?:\.\d+)?"
CLAUDE_LEVEL = r"[○◐●◉◈] (low|medium|high|xhigh|max)"
CLAUDE_SLIDER = re.compile(CLAUDE_LEVEL + r" effort(?: \(default\))? ←/→ to adjust", re.I)


def choice(data):
    return {k: data[k] for k in ("model", "effort") if k in data}


def row(model, label, levels, default):
    efforts = [e for e in LEVELS if e in levels]
    entry = dict(model=model, label=label, note="", efforts=efforts)
    if default in efforts:
        entry["effort"] = default
    return entry


def claude_models():
    return [row(name, label, LEVELS[2:7 if name in ("opus", "fable") else 5], default)
            for name, (label, default) in CLAUDE.items()]


def codex_models(data):
    """0.180 models_cache.json. Never forward the rest of an entry."""
    rows = {}
    for item in data.get("models", []):
        if not isinstance(item, dict) or item.get("visibility") != "list":
            continue
        model, label = item.get("slug"), item.get("display_name")
        if not (isinstance(model, str) and CODEX_ID.fullmatch(model)
                and isinstance(label, str) and slug(label) == model):
            continue
        levels = item.get("supported_reasoning_levels")
        if not isinstance(levels, list):
            continue
        values = [e.get("effort") for e in levels if isinstance(e, dict)]
        rows[model] = row(model, label, values, item.get("default_reasoning_level"))
    return list(rows.values())[:64]


def agy_models(text):
    """1.6.4 lists the preferred variant first, then the other concrete ids."""
    models = {}
    for line in text.splitlines():
        model, _, label = line.partition("\t")
        match = re.fullmatch(r"(.+) \((Low|Medium|High|XHigh|Max|None)\)", label, re.I)
        if not match:
            if model and ORCHESTRATORS.get(label) == model:
                models[model] = label, []
            continue
        base, level = AGY.get(match[1]), match[2].lower()
        if base and model == base + "-" + level:
            models.setdefault(base, (match[1], []))[1].append(level)
    return [row(base, label, levels, levels[0] if levels else None) for base, (label, levels) in models.items()]


def validate(models, data, current=None):
    model = data.get("model") or (current or {}).get("model")
    effort = data.get("effort")
    require(any((not model or item["model"] == model) and
                (not effort or effort in item["efforts"]) for item in models), "engine")


def switches(kind, models, data):
    validate(models, data)
    model, effort = data.get("model"), data.get("effort")
    args = []
    if model:
        # agy accepts a base slug and chooses its own default when
        # --effort is absent. Do not turn that default into an override.
        args += ["-m" if kind == "codex" else "--model", model]
    if effort:
        args += ["-c", f'model_reasoning_effort="{effort}"'] if kind == "codex" else ["--effort", effort]
    return args


def slug(label):
    return label.lower().replace(" ", "-")


def value(model, label, effort):
    data = dict(model=model, label=label)
    if effort in LEVELS:
        data["effort"] = effort
    return data


def claude_value(label, effort=None):
    alias = label.split()[0].lower()
    return value(alias if CLAUDE[alias][0] == label else "claude-" + slug(label).replace(".", "-"),
                 label, effort)


def codex_value(model, effort):
    if isinstance(model, str) and CODEX_ID.fullmatch(model):
        parts = model.removeprefix("gpt-").split("-")
        label = ("GPT-" if model.startswith("gpt-") else "") + parts[0]
        return value(model, label + "".join(" " + part.title() for part in parts[1:]), effort)
    return {}


def agy_value(label):
    if label in ORCHESTRATORS:
        return value(ORCHESTRATORS[label], label, None)
    match = re.fullmatch(r"(.+?) (?:· |\()(" + EFFORT + r")\)?", label, re.I)
    if match and match[1] in AGY:
        return value(AGY[match[1]], match[1], match[2].lower())
    return {}


def claude_notice(text):
    match = re.match(r"Set model to (?:Claude )?(" + CLAUDE_NAME + r")(?= |$|\n)", text)
    if match:
        level = re.search(r"\b(" + EFFORT + r") effort\b", text, re.I)
        return claude_value(match[1], level[1].lower() if level else None)
    match = re.match(r"Set effort level to (" + EFFORT + r")\b", text, re.I)
    return {"effort": match[1].lower()} if match else {}


def record(agent, item):
    if agent == "codex":
        payload = item.get("payload")
        if item["type"] == "turn_context" and isinstance(payload, dict):
            return codex_value(payload.get("model"), payload.get("effort"))
        return {}
    msg = item.get("message")
    if item.get("isSidechain") or not isinstance(msg, dict):
        return {}
    if item["type"] == "assistant":
        model = msg.get("model")
        match = isinstance(model, str) and re.fullmatch(
            r"claude-(opus|sonnet|haiku|fable)-(\d)(?:-(\d))?(?:-\d{8})?", model)
        if match:
            label = match[1].title() + " " + match[2] + ("." + match[3] if match[3] else "")
            return claude_value(label, item.get("effort"))
    if item["type"] == "user" and isinstance(text := msg.get("content"), str) and len(text) < 4096:
        if text.startswith("<local-command-stdout>") and text.endswith("</local-command-stdout>"):
            return claude_notice(re.sub(r"\x1b\[[0-9;]*m", "", text[22:-23]).strip())
    return {}


def claude_status(lines):
    """The effort badge can stand between a local command result and the editor."""
    before = [s.strip() for s in lines if s.strip()]
    status = {}
    if before and (badge := re.fullmatch(CLAUDE_LEVEL + r" · /effort", before[-1], re.I)):
        status["effort"] = badge[1].lower()
        before.pop()
    if not before:
        return status
    if len(before) >= 2 and before[-2].startswith("⎿") and re.fullmatch(
            r"(?:only )?(?:with )?(?:(?:" + EFFORT + r") )?effort", before[-1], re.I):
        before[-2:] = [" ".join(before[-2:])]
    if before[-1].startswith("⎿"):
        return {**status, **claude_notice(before[-1][1:].strip())}
    # Only a welcome box directly above the editor is current. Read
    # its model column, never the tips or recent activity on the right.
    if re.fullmatch(r"╰─+(?:┴─+)?╯", before[-1]):
        model = None
        for row in reversed(before[:-1]):
            if re.match(r"╭─+ *Claude Code\b", row):
                if model:
                    return claude_value(model, status.get("effort"))
                break
            if not row.startswith("│"):
                break
            label = row[1:].partition("│")[0].strip().partition(" · ")[0]
            if re.fullmatch(CLAUDE_NAME, label):
                model = label
    for line in before[-2:]:
        if banner := re.match(r"[▝▜█▀▛▘▐▌ ]+(" + CLAUDE_NAME + r") · ", line):
            return claude_value(banner[1], status.get("effort"))
    return status


def screen(agent, view):
    """Status around the editor, never the text in it or a highlighted menu row."""
    if not view or view.scrolled:
        return {}
    lines = view.text.rstrip().splitlines()
    if not lines:
        return {}
    if agent == "agy":
        tail = re.sub(r" +", " ", lines[-1].strip())
        tail = re.sub(r"^(?:\? for shortcuts|esc to cancel) ", "", tail)
        return agy_value(re.sub(r"^(?:auto|accept-edits|plan) · ", "", tail))
    bottom = next((i for i in range(len(lines)-1, -1, -1)
                   if re.fullmatch("─{10,}", lines[i].rstrip())), -1)
    if bottom < 2:
        return {}
    if agent == "codex" and 1 <= len(lines)-bottom-1 <= 3:
        status = " ".join(lines[bottom+1].split()).split(" · ")[0]
        m = re.fullmatch(r"((?:GPT-\d+(?:\.\d+)?|o[134])(?:[ -][a-z0-9.]+)*?)"
                         r"(?: (extra high|" + EFFORT + r"))?(?: fast)?", status, re.I)
        if m:
            return codex_value(slug(m[1]), (m[2] or "").lower().replace("extra high", "xhigh"))
    if agent == "claude":
        for i in range(bottom-1, -1, -1):
            if re.fullmatch(r"─{6,}(?: \S.* ─)?", lines[i].rstrip()):
                if re.match(r"❯(?:\s|$)", lines[i+1]):
                    return claude_status(lines[max(0, i-24):i])
                break
    return {}


def meets(actual, wanted):
    return all(actual.get(k) == v for k, v in wanted.items())


def slider(agent, view):
    """Read the *highlighted* effort, which isn't yet the saved one."""
    lines = [s.strip() for s in view.text.splitlines() if s.strip()]
    if agent == "claude":
        # Max puts a warning between the slider and the navigation keys.
        for line in reversed(lines[-5:-1]):
            if match := CLAUDE_SLIDER.fullmatch(line):
                return match[1].lower()
        return None
    if len(lines) >= 5:
        bar, ticks = lines[-5:-3]
        if bar.startswith("Effort  ◂") and bar.count("◉") == 1 and "▸" in bar:
            dots = re.findall("[●◉○]", bar)
            labels = ticks.lower().split()
            if len(dots) == len(labels) and labels == [e for e in LEVELS if e in labels]:
                return labels[dots.index("◉")]


def level(label):
    return label.removesuffix(" (default)").lower().replace("extra high", "xhigh")
