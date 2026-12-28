"""Local command discovery in disposable, invented assistant homes."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from builtin_commands import OTHER, USUAL
import commands
from feed import Roots
from run_worker import fixture, TID


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text))
    return path


def md(path, description, fields=""):
    return put(path, f"---\ndescription: {description}\n{fields}\n---\nhidden instructions\n")


class Commands(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.agy = self.home / ".gemini/antigravity-cli"
        self.project = self.home / "work"
        self.project.mkdir()
        dirs = Roots([self.claude], [self.codex], [self.agy], self.home)
        self.enterContext(patch.object(commands, "roots", return_value=dirs))
        self.service = commands.Commands(None)

    def catalog(self, agent, folder=None):
        return self.service.read((agent, str(folder or self.project)))

    def extras(self, agent, folder=None):
        result = self.catalog(agent, folder)
        self.assertNotIn("hidden", json.dumps(result))
        commands = result["items"]
        names = [c["name"] for c in commands]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(commands[:len(USUAL[agent])], list(USUAL[agent]))
        self.assertEqual(commands[-len(OTHER[agent]):], sorted(OTHER[agent], key=lambda c: c["name"]))
        self.assertTrue(all(c["careful"] for c in commands if c["name"] in ("/exit", "/clear", "/logout")))
        self.assertTrue(all(c["asks"] for c in commands if c["name"] in ("/model", "/resume")))
        return {c["name"]: c for c in commands if c["source"] != "builtin"}

    def test_claude(self):
        md(self.project / ".claude/commands/nest/tree.md", "用户", 'argument-hint: "[种类]"')
        md(self.claude / "commands/jump.md", "跳过")
        md(self.claude / "commands/model.md", "hidden")
        md(self.project / ".claude/skills/update/SKILL.md", ">-\n  核对\n  目录", "disable-model-invocation: true")
        md(self.claude / "skills/private/SKILL.md", "hidden", "user-invocable: false  # internal")
        md(self.claude / "skills/berry/SKILL.md", "莓" * 180)
        md(self.home / "external/SKILL.md", "链接")
        (self.claude / "skills/link").symlink_to(self.home / "external")
        plugin = self.home / "fruit"
        md(plugin / "commands/grow.md", "种树")
        md(plugin / "skills/shop/SKILL.md", "买树")
        disabled = self.home / "inactive"
        md(disabled / "commands/order.md", "hidden")
        registry = {"fruit@shop": [{"installPath": str(plugin), "scope": "user"}],
                    "skip@shop": [{"installPath": str(disabled)}],
                    "other@shop": [{"installPath": str(disabled), "scope": "project", "projectPath": "/else"}]}
        put(self.claude / "plugins/installed_plugins.json", dict(version=2, plugins=registry))
        put(self.claude / "settings.json", dict(enabledPlugins={"skip@shop": False}))
        items = self.extras("claude", self.project / "sub")
        self.assertEqual(set(items), {"/nest:tree", "/jump", "/fruit:grow", "/fruit:shop", "/update", "/berry", "/link"})
        self.assertEqual(items["/nest:tree"]["hint"], "[种类]")
        self.assertEqual(items["/nest:tree"]["source"], "project")
        self.assertEqual(items["/jump"]["source"], "user")
        self.assertEqual(items["/fruit:shop"]["source"], "plugin")
        self.assertEqual(items["/update"]["about"], "核对 目录")
        self.assertEqual(len(items["/berry"]["about"]), 120)

    def test_codex(self):
        md(self.codex / "prompts/check.md", "核对", 'argument-hint: "[范围]"')
        md(self.codex / "prompts/group/file.md", "hidden")
        md(self.project / ".agents/skills/fruit/SKILL.md", "选水果", "name: fruit")
        md(self.codex / "skills/demo/SKILL.md", "看颜色", "name: demo")
        md(self.home / ".agents/skills/not-for-here/SKILL.md", "hidden", "name: disabled")
        md(self.codex / "skills/cup/SKILL.md", "hidden", "name: cup")
        put(self.codex / "config.toml", '[[skills.config]]\nname="disabled"\nenabled=false\n'
                                        '[[skills.config]]\npath="~/.codex/skills/cup/SKILL.md"\nenabled=false')
        extras = self.extras("codex")
        self.assertEqual(set(extras), {"/prompts:check", "$fruit", "$demo"})
        self.assertEqual(extras["/prompts:check"]["hint"], "[范围]")
        self.assertEqual(extras["$demo"]["source"], "skill")
        self.assertNotIn("$fruit", self.extras("codex", self.home / "other"))

    def test_codex_plugins(self):
        cache = self.codex / "plugins/cache"
        old, new = cache / "garden/tools/0.1.0", cache / "garden/tools/0.2.0"
        md(old / "skills/rake/SKILL.md", "hidden", "name: rake")
        md(new / "skills/spade/SKILL.md", "翻土", "name: spade")
        md(new / "more/hoe/SKILL.md", "除草", "name: hoe")
        put(new / ".codex-plugin/plugin.json", dict(name="tools", skills="./more/"))
        os.utime(old, (1, 1))
        for name in ("off", "unlisted"):
            md(cache / f"garden/{name}/1.0.0/skills/leaf/SKILL.md", "hidden", "name: leaf")
        put(self.codex / "config.toml", '[plugins."tools@garden"]\nenabled=true\n[plugins."off@garden"]\nenabled=false\n'
                                        '[plugins."../x@garden"]\nenabled=true\n[plugins."gone@garden"]\nenabled=true')
        items = self.extras("codex")
        self.assertEqual(set(items), {"$tools:spade", "$tools:hoe"})
        self.assertEqual((items["$tools:spade"]["source"], items["$tools:spade"]["about"]), ("plugin", "翻土"))
        put(self.project / ".git/HEAD", "x")
        put(self.project / ".codex/config.toml", '[plugins."tools@garden"]\nenabled=false')
        self.assertEqual(self.extras("codex"), {})

    def test_agy_plugins(self):
        root = self.home / ".gemini/config"
        for name in ("tools", "off"):
            md(root / f"plugins/{name}/skills/spade/SKILL.md", "翻土" if name == "tools" else "hidden")
            put(root / f"plugins/{name}/plugin.json", dict(name=name))
        md(root / "plugins/nameless/skills/leaf/SKILL.md", "hidden")
        put(root / "config.json", dict(plugins=dict(off=dict(enabled=False), tools=dict(installedFrom={}))))
        items = self.extras("agy")
        self.assertEqual(set(items), {"/tools:spade"})
        self.assertEqual(items["/tools:spade"]["source"], "plugin")

    def test_offered_builtins(self):
        for agent, additions, excluded in (
            ("claude", "artifacts autocompact background branch cd changelog", "desktop keybindings focus"),
            ("codex", "agents app approve config daemon fast feedback import memories persistent presets "
                      "rc recap side stop subagents usage warnings",
                      "agent apps debug-config memory keymap vim voice raw tui title statusline pets"),
            ("agy", "compact credits goal open plan artifact browser", "memory retry record detach keybindings"),
        ):
            items = {i["name"][1:]: i for i in self.catalog(agent)["items"]}
            self.assertTrue(set(additions.split()) <= items.keys())
            self.assertFalse(set(excluded.split() + ["copy"]) & items.keys())
            for name in ("fast", "compact", "autocompact", "approve", "stop", "memories", "persistent"):
                if name in items:
                    self.assertTrue(items[name]["careful"])

    def test_agy(self):
        md(self.project / ".agents/workflows/planter.md", "种花")
        md(self.home / ".gemini/config/global_workflows/apple.md", "切苹果")
        md(self.project / "_agents/skills/chat/SKILL.md", "聊天")
        put(self.project / ".agent/workflows.json", {"workflows": [{"name": "tomato", "description": "西红柿"}]})
        md(self.agy / "skills/quiet/SKILL.md", "hidden", "user-invocable: 'false'")
        self.assertEqual(set(self.extras("agy")), {"/planter", "/apple", "/chat", "/tomato"})

    def test_agy_declared_paths(self):
        md(self.home / "tools/orange/SKILL.md", "橘子")
        md(self.home / "tools/cherry/SKILL.md", "hidden")
        md(self.home / "tools/pear/SKILL.md", "hidden")
        md(self.project / "tools/taste/SKILL.md", "尝尝")
        md(self.project / "more/show.md", "看看")
        put(self.home / "shared/skills.json", {"entries": [{"path": "~/tools", "exclude": ["pear"]}]})
        put(self.home / ".gemini/config/skills.json",
            {"inherits": [{"path": "~/shared/skills.json", "include_only": ["orange", "pear"]}]})
        put(self.project / ".agents/skills.json", {"entries": [{"path": "tools"}]})
        put(self.project / ".agents/workflows.json", {"entries": [{"path": "more"}]})
        self.assertEqual(set(self.extras("agy")), {"/orange", "/taste", "/show"})

    def test_cache(self):
        before = self.catalog("claude")
        folder = self.project / ".claude/commands"
        path = md(folder / "sample.md", "例子")
        first = self.catalog("claude")
        self.assertNotEqual(before["rev"], first["rev"])
        with patch("builtins.open", side_effect=AssertionError):
            self.assertIs(first, self.catalog("claude"))
        os.utime(path, (1, 1))
        self.assertEqual(first, self.catalog("claude"))
        md(path, "另一个")
        self.assertNotEqual(first["rev"], self.catalog("claude")["rev"])
        path.unlink()
        self.assertEqual(before, self.catalog("claude"))

    def test_safe_files(self):
        folder = self.project / ".claude/commands"
        md(folder / "safe.md", "sk-" + "a" * 22)
        md(folder / "token.md", "hidden")
        md(folder / "oauth.md", "hidden")
        target = put(self.home / "elsewhere.md", "---\ndescription: hidden\n---")
        (folder / "link.md").symlink_to(target)
        (folder / "loop").symlink_to(folder)
        extras = self.extras("claude")
        self.assertEqual(list(extras), ["/safe"])
        self.assertEqual(extras["/safe"]["about"], "[已隐藏]")

    def test_worker(self):
        with fixture(real_worker=True) as (phone, server):
            self.assertIn("commands", phone.features)
            md(phone.base / ".custom/prompts/hello.md", "问好")
            key = phone.issue("commands.list", id=TID)
            reply = phone.get("commands")
            self.assertEqual((reply["nonce"], reply["id"]), (key, TID))
            self.assertTrue(any(i["name"] == "/prompts:hello" for i in reply["items"]))
            phone.issue("commands.list", id="term_unknown")
            self.assertEqual(phone.get("error")["code"], "gone")
            self.assertFalse(server.effects)


if __name__ == "__main__":
    unittest.main(verbosity=2)
