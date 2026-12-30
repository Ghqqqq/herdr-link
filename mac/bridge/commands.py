"""Read the assistant's command metadata. Never evaluate a command or a hook."""
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tomllib

from builtin_commands import USUAL, OTHER
import herdr
from readers import roots
from wire import DOWN, encode, require

NAME = re.compile(r"[\w][\w.:-]{0,127}")
FIELD = re.compile(r"""^["']?([\w-]+)["']?:\s*(.*)$""")
BAD = (OSError, ValueError, RecursionError, OverflowError)


def clean(value):
    return " ".join(herdr.display(value).split())[:120] if isinstance(value, str) else ""


def frontmatter(raw):
    # Only top-level scalar metadata. No YAML object construction, includes,
    # substitutions, shell expansion or fallback to the instructions below.
    lines = raw.decode("utf-8-sig", "replace").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields = {}
    for index, line in enumerate(lines[1:], 1):
        if line.rstrip() in ("---", "..."):
            return fields
        if not (match := FIELD.fullmatch(line)):
            continue
        key, value = match.groups()
        if re.fullmatch(r"[>|][-+0-9]*", value):
            block = []
            for part in lines[index+1:]:
                if part and not part[0].isspace():
                    break
                block.append(part.strip())
            value = "\n".join(block)
        elif value.startswith(("'", '"')):
            quote = value[0]
            value = value[:value.rfind(quote)+1]
            try:
                value = json.loads(value) if quote == '"' else value[1:-1].replace("''", "'")
            except ValueError:
                value = value.strip(quote)
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0]
        fields[key] = value.strip()
    return None  # torn or oversized header


def stamp(path):
    try:
        s = path.lstat()
        return s.st_mode, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    except OSError:
        return None


def safe(path):
    return (not any("token" in s.casefold() or "oauth" in s.casefold()
                    or s.casefold() == "auth.json" for s in path.parts)
            and "/.config/herdr/" not in str(path) + "/")


def obj(value):
    return value if isinstance(value, dict) else {}


def paths(value):
    if isinstance(value, str):
        return [value]
    return [s for s in value if isinstance(s, str)] if isinstance(value, list) else []


def included(path, filters):
    # Antigravity uses literal names and path suffixes, never shell globs.
    def matches(s):
        return str(path).endswith(s) if "/" in s else s == path.name

    for entry in filters:
        only = paths(entry.get("include_only"))
        if (only and not any(map(matches, only))) or any(map(matches, paths(entry.get("exclude")))):
            return False
    return True


class Catalog:
    def __init__(self, dirs, agent, project):
        self.agent, self.dirs = agent, dirs
        self.home = dirs.home
        self.folders = []
        here = Path(project)
        for directory in (here, *here.parents):
            if directory == self.home or directory == directory.parent:
                break
            self.folders.append(directory)
        self.tracked = {}
        self.items = {}
        self.disabled = set()
        self.reserved = {i["name"] for i in USUAL[agent] + OTHER[agent]}
        getattr(self, agent)()
        items = [*USUAL[agent], *sorted(self.items.values(), key=lambda c: c["name"].casefold()),
                 *sorted(OTHER[agent], key=lambda c: c["name"])]
        raw = encode(items)
        require(len(raw) < DOWN - 1024, "too_long")
        self.result = dict(rev=hashlib.sha256(raw).hexdigest()[:24], items=items)

    def current(self):
        return all(stamp(p) == old for p, old in self.tracked.items())

    def check(self, path):
        if not safe(path):
            return None
        if path not in self.tracked:
            self.tracked[path] = stamp(path)
        return self.tracked[path]

    def read(self, path, limit=64 * 1024):
        st = self.check(path)
        if not st or not stat.S_ISREG(st[0]):
            return b""
        try:
            if path.resolve() != path:
                return b""
            with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
                return f.read(limit)
        except BAD:
            return b""

    def config(self, path):
        try:
            raw = self.read(path, 2 * 1024 * 1024)
            if raw:
                return obj(tomllib.loads(raw.decode()) if path.suffix == ".toml" else json.loads(raw))
        except BAD:
            pass
        return {}

    def children(self, folder, *, links=False):
        st = self.check(folder)
        if not st:
            return
        try:
            # Personal skill managers commonly link whole folders to a
            # checkout. Never let a project's symlink select other files.
            real = folder.resolve()
            if real != folder:
                if not links or not self.check(real):
                    return
                folder = real
            for p in sorted(folder.iterdir()):
                if not p.name.startswith(".") and self.check(p):
                    yield p
        except BAD:
            return

    def add(self, name, source, meta, prefix="/"):
        if not (isinstance(name, str) and NAME.fullmatch(name) and isinstance(meta, dict)):
            return
        if str(meta.get("user-invocable", "")).lower() in ("false", "no", "off", "0"):
            return
        if str(meta.get("hidden", "")).lower() in ("true", "yes", "on", "1"):
            return
        full = prefix + name
        if full in self.reserved or full in self.items or clean(name) != name:
            return
        self.items[full] = dict(name=full, source=source, about=clean(meta.get("description")),
                                hint=clean(meta.get("argument-hint")), asks=False, careful=False)

    def markdown(self, folder, source, prefix="/", depth=0, filters=()):
        for path in self.children(folder):
            if not included(path.with_suffix(""), filters):
                continue
            if path.suffix == ".md" and stat.S_ISREG(self.tracked[path][0]):
                if raw := self.read(path):
                    self.add(path.stem, source, frontmatter(raw), prefix)
            elif depth and stat.S_ISDIR(self.tracked[path][0]):
                self.markdown(path, source, prefix + path.name + ":", depth - 1)

    def skills(self, folder, *, prefix="/", source="skill", links=False, depth=1, filters=()):
        for directory in self.children(folder, links=links):
            if not included(directory, filters):
                continue
            mode = self.tracked[directory][0]
            target = directory
            if stat.S_ISLNK(mode) and links:
                try:
                    target = directory.resolve(strict=True)
                except BAD:
                    continue
                if not self.check(target):
                    continue
            elif not stat.S_ISDIR(mode):
                continue
            path = target / "SKILL.md"
            raw = self.read(path)
            if not raw:
                if depth > 1:
                    self.skills(target, prefix=prefix, source=source, links=links, depth=depth-1)
                continue
            fields = frontmatter(raw)
            if fields is None:
                continue
            name = fields.get("name") or directory.name
            if self.agent == "codex":
                if not fields.get("name") or not fields.get("description"):
                    continue
                if any(s in self.disabled for s in (name, str(path), str(directory / "SKILL.md"))):
                    continue
            self.add(name, source, fields, prefix)

    def claude(self):
        for project in self.folders:
            self.skills(project / ".claude/skills")
            self.markdown(project / ".claude/commands", "project", depth=5)
        for root in self.dirs.claude:
            root = root.resolve()
            self.skills(root / "skills", links=True)
            self.markdown(root / "commands", "user", depth=5)
            settings = [root / "settings.json"]
            for project in reversed(self.folders):
                settings.extend([project / ".claude/settings.json", project / ".claude/settings.local.json"])
            enabled = {}
            for filename in settings:
                enabled.update(obj(self.config(filename).get("enabledPlugins")))
            registry = self.config(root / "plugins/installed_plugins.json")
            for ident, entries in obj(registry.get("plugins")).items():
                if enabled.get(ident) is False:
                    continue
                if isinstance(entries, dict):
                    entries = [entries]
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    item = obj(entry)
                    if item.get("enabled") is False:
                        continue
                    if item.get("scope") in ("project", "local") and item.get("projectPath") not in (
                            str(p) for p in self.folders):
                        continue
                    install = item.get("installPath")
                    if isinstance(install, str) and install.startswith("/") and ".." not in Path(install).parts:
                        self.plugin(Path(install), ident.split("@")[0])

    def plugin(self, root, name):
        if not NAME.fullmatch(name) or not self.check(root):
            return
        prefix = "/" + name + ":"
        manifest = self.config(root / ".claude-plugin/plugin.json")
        for kind in ("skills", "commands"):
            sources = manifest.get(kind)
            for rel in [kind, *paths(sources)]:
                if Path(rel).is_absolute() or ".." in Path(rel).parts:
                    continue
                path = root / rel
                if kind == "skills":
                    self.skills(path, source="plugin", prefix=prefix)
                elif path.suffix == ".md":
                    if raw := self.read(path):
                        self.add(path.stem, "plugin", frontmatter(raw), prefix)
                else:
                    self.markdown(path, "plugin", prefix, depth=5)
            if kind == "commands":
                for key, data in obj(sources).items():
                    if isinstance(data, dict):
                        self.add(key, "plugin", data, prefix)

    def codex(self):
        configs = [root / "config.toml" for root in self.dirs.codex]
        projects = []
        for folder in self.folders:
            projects.append(folder)
            if self.check(folder / ".git"):
                break
        configs.extend(p / ".codex/config.toml" for p in reversed(projects))
        plugins = {}
        for config in configs:
            data = self.config(config)
            plugins.update((ident, obj(row).get("enabled") is True) for ident, row in obj(data.get("plugins")).items())
            rows = obj(data.get("skills")).get("config")
            for row in rows if isinstance(rows, list) else ():
                key = obj(row).get("name") or obj(row).get("path")
                if isinstance(key, str):
                    if key.startswith("~/"):
                        key = str(self.home / key[2:])
                    if row.get("enabled") is False:
                        self.disabled.add(key)
                    elif row.get("enabled") is True:
                        self.disabled.discard(key)
        for project in projects:
            self.skills(project / ".agents/skills", prefix="$", depth=6)
        self.skills(self.home / ".agents/skills", prefix="$", links=True, depth=6)
        for root in self.dirs.codex:
            root = root.resolve()
            self.markdown(root / "prompts", "user", "/prompts:")
            self.skills(root / "skills", prefix="$", links=True, depth=6)
            self.skills(root / "skills/.system", prefix="$", links=True)
            for ident, enabled in plugins.items():
                name, _, market = ident.partition("@")
                if enabled and NAME.fullmatch(name) and NAME.fullmatch(market):
                    self.codex_plugin(root / "plugins/cache" / market / name, name)

    def codex_plugin(self, folder, name):
        # An update leaves the release before it for the sessions that still run.
        releases = [p for p in self.children(folder) if stat.S_ISDIR(self.tracked[p][0])]
        if not releases:
            return
        root = max(releases, key=lambda p: (p.stat().st_mtime_ns, p.name))
        wanted = self.config(root / ".codex-plugin/plugin.json").get("skills")
        for rel in dict.fromkeys(os.path.normpath(p) for p in ("skills", *paths(wanted))):
            if not Path(rel).is_absolute() and ".." not in Path(rel).parts:
                self.skills(root / rel, prefix="$" + name + ":", source="plugin")

    def declared(self, path, kind, source, base, filters=(), seen=()):
        # The CLI's bundled JSON Configurations Guide specifies one level per
        # entry, relative to the parent of the workspace's dot directory.
        if path in seen or len(seen) >= 8 or path.name != kind + ".json":
            return
        manifest = self.config(path)
        for field in ("entries", "inherits"):
            entries = manifest.get(field)
            for entry in entries if isinstance(entries, list) else ():
                value = obj(entry).get("path")
                if not isinstance(value, str) or not value or "\0" in value:
                    continue
                if value.startswith("~/"):
                    location = self.home / value[2:]
                else:
                    location = base / value
                    if not location.is_absolute() or not self.check(location):
                        location = self.folders[-1] / value if source == "project" else path.parent / value
                location = Path(os.path.normpath(location))
                rules = (*filters, entry)
                if field == "inherits":
                    self.declared(location, kind, source, location.parent, rules, (*seen, path))
                elif kind == "skills":
                    self.skills(location, links=source == "user", filters=rules)
                else:
                    self.markdown(location, source, filters=rules)

    def agy_root(self, root, source):
        for kind in ("skills", "workflows"):
            self.declared(root / (kind + ".json"), kind, source,
                          root.parent if source == "project" else root)
        self.skills(root / "skills", links=source == "user")
        self.markdown(root / "workflows", source)
        if source == "user":
            self.markdown(root / "global_workflows", source)
        manifest = self.config(root / "workflows.json")
        entries = manifest.get("workflows", manifest)
        if isinstance(entries, list):
            entries = {obj(row).get("name"): row for row in entries if isinstance(obj(row).get("name"), str)}
        for name, data in obj(entries).items():
            if isinstance(data, dict) and data.get("enabled") is not False:
                self.add(name, source, data)

    def agy(self):
        for i, folder in enumerate(self.folders):
            if self.check(folder / ".git"):
                self.folders = self.folders[:i+1]
                break
        for folder in self.folders:
            for name in (".agents", "_agents", ".agent", "_agent"):
                self.agy_root(folder / name, "project")
        for root in (*self.dirs.agy, self.home / ".gemini/config"):
            self.agy_root(root, "user")
            known = obj(self.config(root / "config.json").get("plugins"))
            for folder in self.children(root / "plugins", links=True):
                name = self.config(folder / "plugin.json").get("name")
                if isinstance(name, str) and NAME.fullmatch(name) and obj(known.get(name)).get("enabled") is not False:
                    self.skills(folder / "skills", prefix="/" + name + ":", source="plugin")
        self.skills(self.home / ".gemini/skills", links=True)
        self.skills(self.home / ".agents/skills", links=True)


class Commands:
    def __init__(self, worker):
        self.worker = worker
        self.cache = OrderedDict()

    def read(self, key):
        entry = self.cache.get(key)
        if entry is None or not entry.current():
            entry = self.cache[key] = Catalog(roots(), *key)
        self.cache.move_to_end(key)
        if len(self.cache) > 24:
            self.cache.popitem(last=False)
        return entry.result

    async def list(self, tid, nonce, serial):
        def target():
            pane = self.worker.inbox.panes.get(tid)
            require(self.worker.inbox.online, "offline")
            require(pane and pane["kind"] in USUAL, "gone")
            return pane["kind"], pane["project"]

        async with self.worker.lock("commands", "list"):
            if serial != self.worker.serial:
                return
            key = target()
            catalog = await self.worker.slow(self.read, key)
            require(target() == key, "changed")
            session = self.worker.inbox.sessions.panes.get(tid)
            builtins = getattr(getattr(session, "backend", None), "builtins", None)
            if builtins is not None:
                items = [item for item in catalog["items"]
                         if item.get("source") != "builtin" or item["name"].lstrip("/") in builtins or item["name"] in builtins]
                if items != catalog["items"]:
                    catalog = dict(rev=hashlib.sha256(encode(items)).hexdigest()[:24], items=items)
            return dict(type="commands", nonce=nonce, id=tid, **catalog)
