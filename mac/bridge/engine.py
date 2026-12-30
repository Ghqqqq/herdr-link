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
    # Haiku 5.5 also shows and saves xHigh in the solid-rail picker.
    stop = {"opus": 7, "fable": 7, "haiku": 6, "sonnet": 5}
    return [row(name, label, LEVELS[2:stop[name]], default)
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


def efforts(models, model):
    """With no fixed model, offer only levels that work whichever one starts."""
    if model:
        return next((row["efforts"] for row in models if row["model"] == model), [])
    return [e for e in LEVELS if models and all(e in row["efforts"] for row in models)]


def resolve(models, chosen, saved):
    """What fits together. An effort may have been chosen before the Mac changed its model: then the
    model stays, it decides about more than the level does, and takes the next lower level it has."""
    if chosen:
        validate(models, chosen)
    model = chosen.get("model", saved.get("model"))
    effort = chosen.get("effort", saved.get("effort"))
    if not any(row["model"] == model for row in models):
        model = None
    if effort and effort not in (levels := efforts(models, model)):
        # A saved level that does not fit, or that nobody knows, leaves the native default alone.
        lower = [e for e in LEVELS[:LEVELS.index(effort)] if e in levels] if "effort" in chosen else []
        effort = lower[-1] if lower else None
    return {key: value for key, value in (("model", model), ("effort", effort)) if value}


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


def claude_notification(row, width, *, inline=False):
    """A status toast ends two cells before the rail, even on its own row."""
    row = row.rstrip()
    if len(row) != width - 2 or not row.startswith("  "):
        return ""
    text = row.strip()
    if inline:
        parts = re.split(" {4,}", text, maxsplit=1)
        if len(parts) != 2:
            return ""
        text = parts[1]
    if (text == "Settings dialog dismissed" or re.fullmatch(r"Kept model as " + CLAUDE_NAME, text)
            or re.fullmatch(r"Set model to " + CLAUDE_NAME +
                            r"(?: for this session only)?(?: with (?:" + EFFORT + r") effort)?", text)):
        return text
    if text.endswith("…"):
        # Accept a clipped notice only along a known spelling. A partial
        # name or effort is never completed by guessing from the catalog.
        prefix = text[:-1]
        if prefix and ("Settings dialog dismissed".startswith(prefix) or any(
                ("Kept model as " + name).startswith(prefix) or
                any(f"Set model to {name} for this session only with {level} effort".startswith(prefix)
                    for level in LEVELS) for name, _ in CLAUDE.values())):
            return text
    return ""


def claude_editor_hint(row):
    status = re.split(" {4,}", row.strip(), maxsplit=1)[0]
    return bool(re.search(r"(?:^| · )(?:esc to interrupt|\? for shortcuts|← \d+ agents?|/[\w:-]+ to [A-Za-z])",
                          status))


def claude_toast(view, *, raw=False):
    """Also visible *under* a picker. There it can only be old evidence."""
    if not view or view.scrolled:
        return "" if raw else {}
    rows = view.text.rstrip().splitlines()
    for count in (1, 2):
        if len(rows) > count and re.fullmatch("─{10,}", rail := rows[-1-count].rstrip()):
            text = claude_notification(rows[-1], len(rail), inline=count == 1)
            return text if raw else claude_notice(text)
    return "" if raw else {}


def claude_kept(view):
    # A completed local command reporting cancellation is a negative
    # result. The transient status-column "Kept" toast can be older.
    rows = [s.strip() for s in view.text.splitlines() if s.strip()]
    for i in range(len(rows)-2, 0, -1):
        if re.fullmatch("─{10,}", rows[i]) and rows[i+1] == "❯":
            return bool(re.fullmatch(r"⎿\s+Kept model as " + CLAUDE_NAME, rows[i-1]))
    return False


def claude_panel_above(lines, top):
    """The last uninterrupted panel immediately above the editor rails."""
    end = top
    while end and not lines[end-1].strip():
        end -= 1
    edge = next((i for i in range(end-1, -1, -1) if re.fullmatch("─{10,}|▔{10,}", lines[i])), None)
    # During a resize the two rails may still have different widths.
    # That forbids answering the panel, but doesn't make the field active.
    if (edge is None or edge+1 >= end
            or not all(not s.strip() or s.startswith("  ") for s in lines[edge+1:end])):
        return False
    # An inset heading and a separate block of inset body/controls.
    # The last block can consist of just one short control, or be cut.
    return (bool(lines[edge+1].strip()) and
            (any(not row.strip() for row in lines[edge+2:end])
             or lines[edge+1].rstrip() in ("  Select model", "  Switch model?")))


def claude_backdrop(lines, ansi=""):
    """Position of the empty editor Claude leaves underneath a modal panel."""
    for top in (len(lines)-4, len(lines)-5):
        if (top < 0 or lines[top+1].rstrip() != "❯" or not re.fullmatch("─{10,}", lines[top])
                or lines[top+2] != lines[top]):
            continue
        raw = ansi.splitlines()
        if len(raw) > top+1 and "\x1b[7m" in raw[top+1]:
            return None
        # A mixed paint can already show the working hint under the
        # still-live panel. It cannot prove that the editor has focus.
        if claude_panel_above(lines, top):
            return top
        if claude_editor_hint(lines[top+3]):
            return None
        end = top
        while end and not lines[end-1].strip():
            end -= 1
        controls = " ".join(row.strip() for row in lines[max(0, end-3):end])
        if re.search(r"(?:^| · )esc to (?:go back|cancel|close|exit)$", controls.strip()):
            return top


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


def claude_status(lines, *, saving=False):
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
        if saving and before[-1].endswith("…"):
            return {}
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


def screen(agent, view, *, saving=False):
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
        if claude_backdrop(lines, view.ansi) is not None:
            return {}
        for i in range(bottom-1, -1, -1):
            if re.fullmatch(r"─{6,}(?: \S.* ─)?", lines[i].rstrip()):
                if re.match(r"❯(?:\s|$)", lines[i+1]):
                    if len(lines) - bottom in (2, 3) and claude_editor_hint(lines[bottom+1]):
                        notice = claude_notification(lines[-1], len(lines[bottom].rstrip()),
                                                     inline=bottom+2 == len(lines))
                        if saving and notice.endswith("…"):
                            return {}
                        if notice.startswith("Set model to "):
                            return claude_notice(notice)
                        if not saving and notice.startswith("Kept model as ") and not notice.endswith("…"):
                            return claude_value(notice.removeprefix("Kept model as "))
                    # During a turn the session-only notice is right-aligned
                    # two cells in from the editor rail, without a ⎿ prefix.
                    notice = lines[i-1].rstrip() if i else ""
                    if len(notice) == len(lines[bottom].rstrip()) - 2 and re.fullmatch(
                            r"  +Set model to " + CLAUDE_NAME + r" for this session only"
                            r"(?: with (?:" + EFFORT + r") effort)?", notice):
                        return claude_notice(notice.strip())
                    return claude_status(lines[max(0, i-24):i], saving=saving)
                break
    return {}


def meets(actual, wanted):
    return all(actual.get(k) == v for k, v in wanted.items())


def slider(agent, view):
    """Read the *highlighted* effort, which isn't yet the saved one."""
    lines = [s.strip() for s in view.text.splitlines() if s.strip()]
    if agent == "claude":
        rows = view.text.rstrip().splitlines()
        top = claude_backdrop(rows, view.ansi)
        if top is not None:
            lines = [s.strip() for s in rows[:top] if s.strip()]
        if lines and lines[-1] == "cancel" and len(lines) > 1 and lines[-2].endswith(" · esc to"):
            lines[-2:] = [lines[-2] + " cancel"]
        if not lines or not lines[-1].endswith("esc to cancel"):
            return None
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
