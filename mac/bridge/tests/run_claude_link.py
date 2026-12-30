"""Real private sockets, invented Claude Code sessions. No user's services."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import runpy
import socket
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import claude_link
import herdr
import prompts
import screen_files
from backend import Answer, Queued, Target, Uncertain
from claude_link import ClaudeLink
from wire import Reject, encode

TARGET = Target("term_test", "pane_one", "claude", session_id="conversation")
TID = TARGET.terminal_id
MODE = dict(type="setMode", mode="acceptEdits", destination="session")
APPROVAL = dict(id="ask-1", kind="approval", via="hook", tool="Bash", agent="helper",
                input={"command": "demo --help", "description": "Show usage"}, reason="Confirm tool",
                suggestions=[dict(type="addRules", behavior="allow", destination="localSettings",
                                  rules=[dict(toolName="Bash", ruleContent="demo --help")])])
CHOICE = dict(id="ask-2", kind="choice", via="hook", tool="AskUserQuestion",
              input={"questions": [
                  dict(question="Which colour?", header="Colour", multiSelect=False,
                       options=[dict(label="Blue", description="Cool", preview="### Sky"), dict(label="Red")]),
                  dict(question="Which shapes?", multiSelect=True,
                       options=[dict(label="Square"), dict(label="Triangle"), dict(label="Circle")]),
                  dict(question="A name?", kind="text", description="Be brief")]})
PLAN = dict(id="ask-3", kind="plan", via="keys", tool="ExitPlanMode", input={"plan": "# A plan\n\nBuild."})
MODULE = HERE.parent / "claude-link"
MODULE_FILES = (".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/register.js", "relay.py")

# Run the real relay on its own loop and jump past the old startup deadline.
# The later timer fires after any startup timeout would have cancelled the read.
LATE_RELAY = """
import asyncio
from pathlib import Path
import runpy
import sys

async def main():
    relay = runpy.run_path(sys.argv[1])["Relay"](Path(sys.argv[2]))
    loop = asyncio.get_running_loop()
    now = loop.time
    offset = 0
    loop.time = lambda: now() + offset
    scanned = asyncio.Event()
    scan = relay.scan

    def notify():
        scan()
        scanned.set()

    relay.scan = notify
    task = asyncio.create_task(relay.run())
    await scanned.wait()
    elapsed = asyncio.Event()
    loop.call_later(6.5, elapsed.set)
    offset = 7
    await elapsed.wait()
    if not task.done():
        relay.emit({"type": "clock"})
    await task

asyncio.run(main())
"""


def snapshot(requests=(), **changes):
    data = dict(type="state", pane=TARGET.pane_id, session=TARGET.session_id, cwd="/example",
                status="waiting" if requests else "idle", turn="turn1" if requests else None,
                engine=True, requests=list(requests), queued=[], echoes={})
    if requests:
        data["waitingFor"] = "input needed" if requests[0]["kind"] == "choice" else "permission prompt"
    return {**data, **changes}


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(.005)


class Fake:
    async def join(self, link):
        self.reader, self.writer = await asyncio.open_unix_connection(link.path)
        first = json.loads(await asyncio.wait_for(self.reader.readline(), 2))
        assert first["v"] == 2
        self.token = first["token"]
        self.server = first["server"]
        return self

    def send(self, message):
        self.writer.write(encode({"token": self.token, "server": self.server, **message}) + b"\n")

    async def command(self):
        msg = json.loads(await asyncio.wait_for(self.reader.readline(), 2))
        assert msg.pop("token") == self.token and msg.pop("session") == TARGET.session_id
        return msg

    async def confirm(self, awaitable, code=""):
        task = asyncio.create_task(awaitable)
        msg = await self.command()
        assert not task.done()
        self.send(dict(type="result", id=msg["id"], code=code))
        await task
        return msg

    async def close(self):
        self.writer.close()
        await self.writer.wait_closed()


class Switches(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = self.root / "link"
        self.binary = self.root / "test-cli"
        self.binary.touch()
        self.files = {name: (MODULE / name).read_bytes() for name in MODULE_FILES}
        self.enterContext(patch.dict(os.environ, HOME=str(self.root),
                                    HERDR_LINK_CLAUDE_DIR=str(self.directory),
                                    HERDR_LINK_CLAUDE=str(self.binary)))
        claude_link._version.cache_clear()
        self.addCleanup(claude_link._version.cache_clear)
        self.output = b"2.1.354 (Claude Code)\n"

        def version(args, **kwargs):
            self.assertEqual(args, [str(self.binary), "--version"])
            return claude_link.subprocess.CompletedProcess(args, 0, stdout=self.output)

        self.probe = self.enterContext(patch.object(claude_link.subprocess, "run", side_effect=version))
        exists = Path.exists

        def local_exists(path, *args, **kwargs):
            return path.is_relative_to(self.root) and exists(path, *args, **kwargs)

        self.enterContext(patch.object(Path, "exists", local_exists))
        for name in ("mkdir", "write_bytes", "rename"):
            self.enterContext(patch.object(Path, name, self.local_write(getattr(Path, name))))

    def local_write(self, operation):
        def checked(path, *args, **kwargs):
            self.assertTrue(path.resolve().is_relative_to(self.root))
            if operation.__name__ == "rename":
                self.assertTrue(Path(args[0]).resolve().is_relative_to(self.root))
            return operation(path, *args, **kwargs)
        return checked

    def installed(self, args, files):
        flag, path = args
        target = Path(path)
        self.assertEqual(flag, "--plugin-dir")
        self.assertEqual(target.parent, self.directory)
        self.assertRegex(target.name, r"^mod-[a-f0-9]{12}$")
        self.assertFalse(target.is_symlink())
        names = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
        self.assertEqual(names, set(files))
        self.assertEqual({name: (target / name).read_bytes() for name in names}, files)
        return target

    def test_copies_bundled_files_and_reuses_them(self):
        args = claude_link.switches()
        target = self.installed(args, self.files)
        with patch.object(Path, "write_bytes", side_effect=AssertionError("copy was rewritten")):
            self.assertEqual(claude_link.switches(), args)
        self.assertEqual(list(self.directory.iterdir()), [target])
        self.probe.assert_called_once()

    def test_concurrent_copies_publish_one_complete_module(self):
        barrier = threading.Barrier(2, timeout=3)
        rename = Path.rename

        def publish(source, target):
            barrier.wait()
            return rename(source, target)

        with patch.object(Path, "rename", publish), ThreadPoolExecutor(max_workers=2) as workers:
            first, second = [workers.submit(claude_link.switches) for _ in range(2)]
            args = first.result(timeout=4)
            self.assertEqual(second.result(timeout=4), args)
        target = self.installed(args, self.files)
        self.assertEqual(list(self.directory.glob("mod-*")), [target])

    def test_changed_source_gets_a_separate_copy(self):
        source = self.root / "claude-link"
        for name, data in self.files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        with patch.object(claude_link, "__file__", str(self.root / "claude_link.py")):
            first = claude_link.switches()
            changed = self.files.copy()
            changed["relay.py"] += b"\n# fixture\n"
            (source / "relay.py").write_bytes(changed["relay.py"])
            second = self.installed(claude_link.switches(), changed)
        self.assertNotEqual(self.installed(first, self.files), second)

    def test_altered_copy_is_rejected(self):
        target = self.installed(claude_link.switches(), self.files)
        changed = target / "relay.py"
        changed.write_bytes(b"altered\n")
        self.assertEqual(claude_link.switches(), [])
        self.assertEqual(changed.read_bytes(), b"altered\n")

    def test_symlink_copy_is_rejected_even_with_matching_contents(self):
        target = self.installed(claude_link.switches(), self.files)
        stored = target.rename(self.root / "stored")
        target.symlink_to(stored, target_is_directory=True)
        self.assertEqual(claude_link.switches(), [])
        self.assertTrue(target.is_symlink())

    def test_older_cli_is_skipped(self):
        self.output = b"2.1.353 (Claude Code)\n"
        self.assert_skipped()

    def test_cli_without_a_version_is_skipped(self):
        self.output = b""
        self.assert_skipped()

    def test_missing_cli_is_skipped(self):
        self.binary.unlink()
        self.assert_skipped()
        self.probe.assert_not_called()

    def assert_skipped(self):
        self.assertEqual(claude_link.switches(), [])
        self.assertFalse(self.directory.exists())

    def test_non_private_directory_is_rejected(self):
        self.directory.mkdir()
        self.directory.chmod(0o755)
        self.assertEqual(claude_link.switches(), [])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_unwritable_private_directory_is_rejected(self):
        self.directory.mkdir(mode=0o700)
        # A private directory must appear as 0700. Simulate a denied write
        # without changing those mode bits or depending on the test runner's uid.
        with patch.object(Path, "write_bytes", side_effect=PermissionError) as write:
            self.assertEqual(claude_link.switches(), [])
        write.assert_called_once()
        self.assertEqual(list(self.directory.glob("mod-*")), [])


class Previews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def preview(self, tool, reason="", **body):
        raw = dict(APPROVAL, tool=tool, input=body, reason=reason, suggestions=[])
        req = claude_link._request(raw, str(self.root))
        self.assertEqual(req.raw["input"], body)
        q, = req.questions
        self.assertLessEqual(len(q.title), 160)
        # Only a command stays whole, whatever its size.
        for value, limit in [(q.note, 1024), (q.warning, 1024), (q.diff, 32768),
                             (q.detail, 4096 if tool != "Bash" else 1 << 20)]:
            self.assertLessEqual(len(value.encode()), limit)
        return q

    def test_warning_and_arguments(self):
        reason = "Quoted text in this command can't be checked before it runs"
        q = self.preview("Bash", reason, command="date", description="Show date",
                         dangerouslyDisableSandbox=True, run_in_background=True)
        self.assertEqual((q.detail, q.note), ("date", "Show date"))
        for text in (reason, "dangerouslyDisableSandbox: true", "run_in_background: true"):
            self.assertIn(text, q.warning)
        q = self.preview("Bash", reason, command="date", dangerouslyDisableSandbox=False)
        self.assertEqual(q.warning, reason)
        q = self.preview("WebFetch", url="https://example.invalid/", prompt="Page title?")
        self.assertEqual((q.title, q.detail), ("Fetch", "url: https://example.invalid/\nprompt: Page title?"))
        self.assertEqual(q.note, "Claude wants to fetch content from example.invalid")
        self.assertEqual(q.options[-1].label, "No, and tell Claude what to do differently")
        q = self.preview("mcp__demo__list_items", "Warning: public", query="apples", filters={"limit": 5})
        self.assertEqual(q.title, "demo - list_items (MCP)")
        self.assertEqual(q.detail, "query: apples\nfilters: limit: 5")
        self.assertEqual(q.warning, "Warning: public")
        q = self.preview("mcp__demo__list_items", "Caution: " + "界" * 1024, description="文" * 512,
                         query="果" * 2000, extra="more")
        self.assertTrue(q.detail.endswith("…"))
        self.assertIn("query", q.note)
        self.assertIn("1 more omitted", q.note)
        for field in ("Warning", "Note", "Arguments"):
            self.assertIn(field + " truncated", q.note)

    def test_edits_and_overwrite(self):
        path = self.root / "demo.txt"
        path.write_text("first\napple\npear\napple\nlast\n")
        q = self.preview("Edit", file_path="demo.txt", old_string="pear", new_string="plum")
        self.assertEqual(q.diff, "--- a/demo.txt\n+++ b/demo.txt\n@@ -1,5 +1,5 @@\n"
                         " first\n apple\n-pear\n+plum\n apple\n last")
        q = self.preview("MultiEdit", file_path=str(path), edits=[
            dict(old_string="apple", new_string="lime", replace_all=True),
            dict(old_string="lime\npear", new_string="kiwi")])
        self.assertEqual(q.detail, str(path))
        self.assertIn("Replace all", q.note)
        self.assertIn(" first\n-apple\n-pear\n-apple\n+kiwi\n+lime\n last", q.diff)
        q = self.preview("Write", file_path="demo.txt", content="plum\n")
        self.assertEqual(q.title, "Do you want to overwrite demo.txt?")
        self.assertIn("@@ -1,5 +1,1 @@", q.diff)
        self.assertTrue(q.diff.endswith("-last\n+plum"))
        self.assertEqual(path.read_text(), "first\napple\npear\napple\nlast\n")

    def test_notebook_uses_only_named_cell(self):
        cells = [dict(id="other", source="unrelated"), dict(id="abc", source=["line one\n", "old"])]
        (self.root / "n.ipynb").write_text(json.dumps(dict(cells=cells)))
        body = dict(notebook_path="n.ipynb", cell_id="abc", new_source="line one\nnew")
        q = self.preview("NotebookEdit", **body)
        self.assertEqual(q.title, "Do you want to make this edit to n.ipynb?")
        self.assertEqual(q.note, "Replace cell contents for cell abc")
        self.assertEqual(q.detail, "n.ipynb")
        self.assertTrue(q.diff.endswith(" line one\n-old\n+new"))
        self.assertNotIn("unrelated", q.diff)
        q = self.preview("NotebookEdit", edit_mode="delete", **body)
        self.assertTrue(q.diff.endswith("-line one\n-old"))
        with patch.object(os, "open", side_effect=AssertionError("unexpected open")):
            q = self.preview("NotebookEdit", edit_mode="insert", cell_type="code", **body)
        self.assertTrue(q.diff.endswith("+line one\n+new"))
        self.assertIn("abc", q.note)

    def test_only_read_the_named_regular_file(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "plain").write_text("untouched\nold\n")
        (self.root / "leaf").symlink_to(folder / "plain")
        (self.root / "alias").symlink_to(folder, target_is_directory=True)
        (self.root / "large").write_bytes(b"x" * (1024 * 1024 + 1))
        os.mkfifo(self.root / "pipe")
        with patch.object(os, "read", side_effect=AssertionError("unexpected data read")):
            for name in ("missing", "leaf", "alias/plain", "large", "pipe", "folder", "folder/../folder/plain"):
                q = self.preview("Edit", file_path=name, old_string="old", new_string="new")
                self.assertTrue(q.diff.endswith("@@ -1,1 +1,1 @@\n-old\n+new"))
                self.assertIn("context unavailable", q.note)
            q = self.preview("Write", file_path="large", content="replacement")
            self.assertEqual(q.title, "Do you want to overwrite large?")
            self.assertIn("unavailable", q.note)
            self.assertTrue(q.diff.endswith("+replacement"))
        with patch.object(os, "open", side_effect=AssertionError("unexpected open")):
            self.preview("Read", file_path="folder/plain")
            self.preview("mcp__demo__tool", file_path="folder/plain")

    def test_a_command_that_does_not_fit_stays_whole(self):
        # The session layer has no buttons for it then. Never half a command with a Yes.
        command = "echo start; " + "true; " * 800 + "echo end"
        q = self.preview("Bash", command=command)
        self.assertEqual(q.detail, command)
        self.assertGreater(len(q.detail.encode()), 4096)
        from sessions import QuestionView
        from backend import Request
        QuestionView("s", Request("r", "approval", (self.preview("Bash", command="date"),)))
        with self.assertRaises(Reject):
            QuestionView("s", Request("r", "approval", (q,)))

    def test_no_consent_for_an_empty_command_or_unseen_edit(self):
        for q in (self.preview("Bash", command=" "), self.preview("Write", file_path="x", content="x" * 40000),
                  self.preview("WebFetch", url=" ", prompt="Title?"), self.preview("Read", file_path=" ")):
            self.assertEqual([o.role for o in q.options], ["reject"])
        self.assertEqual(self.preview("Write", file_path="x", content="x\n" * 20000).options[0].role, "accept")

    def test_diff_stops_at_complete_utf8_line(self):
        line = "桃" * 41
        q = self.preview("Write", file_path="new.txt", content=(line + "\n") * 400)
        self.assertIn("Diff truncated", q.note)
        self.assertGreater(len(q.diff.encode()), 32000)
        self.assertTrue(all(s == "+" + line for s in q.diff.splitlines()[3:]))


class HandCopy(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.home)))
        self.copy = self.home / "skills/herdr-link"
        self.source = Path(claude_link.__file__).with_name("claude-link")

    def files(self):
        return {str(p.relative_to(self.copy)): p.read_bytes() for p in self.copy.rglob("*") if p.is_file()}

    def test_only_follows_a_copy_the_user_has_made(self):
        claude_link.refresh()
        self.assertFalse(list(self.home.iterdir()))
        manifest = self.copy / ".claude-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"name": "something-else"}')
        claude_link.refresh()
        self.assertEqual(len(self.files()), 1)
        manifest.write_text('{"name": "herdr-link", "version": "0.0.1"}')
        (self.copy / "notes.txt").write_text("mine")
        claude_link.refresh()
        want = {name: (self.source / name).read_bytes() for name in claude_link.MOD_FILES}
        self.assertEqual(self.files(), want | {"notes.txt": b"mine"})
        stamps = [(self.copy / name).stat().st_mtime_ns for name in want]
        claude_link.refresh()  # an unchanged file would reload every open session
        self.assertEqual([(self.copy / name).stat().st_mtime_ns for name in want], stamps)

    def test_never_writes_through_a_link(self):
        other = self.home / "other"
        (other / ".claude-plugin").mkdir(parents=True)
        (other / ".claude-plugin/plugin.json").write_text('{"name": "herdr-link"}')
        self.copy.parent.mkdir()
        self.copy.symlink_to(other)
        claude_link.refresh()
        self.assertEqual(len(list(other.rglob("*"))), 2)


class Link(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Never the copy of whoever runs this.
        self.enterContext(patch.object(claude_link, "refresh"))
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "link"
        self.socket = Path(tmp.name) / "herdr.sock"
        self.changes = []
        self.link = await self.provider()

    async def provider(self, **options):
        options.setdefault("herdr_socket", self.socket)
        link = await self.enterAsyncContext(ClaudeLink(self.changes.append, directory=self.directory, **options))
        link.update({TID: TARGET})
        return link

    async def fake(self, link=None):
        fake = await Fake().join(link or self.link)
        self.addAsyncCleanup(fake.close)
        return fake

    async def attach(self, *requests, link=None, **fields):
        link = link or self.link
        fake = await self.fake(link)
        fake.send(snapshot(requests, **fields))
        await until(lambda: TID in link.backends)
        return fake, link.backends[TID]

    async def test_join_snapshot_and_target(self):
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        fake = await self.fake()
        self.assertFalse(self.link.backends)
        self.link.update({})
        fake.send(snapshot())
        await until(lambda: any(p.view for p in self.link.peers))
        for t in [replace(TARGET, kind="codex"), replace(TARGET, session_id="other"),
                  replace(TARGET, pane_id="other")]:
            self.link.update({TID: t})
            self.assertFalse(self.link.backends)
        self.link.update({TID: replace(TARGET, session_id=None)})
        b = self.link.backends[TID]
        self.assertEqual((b.cwd, b.conversation, b.state), ("/example", "conversation", "idle"))
        self.assertEqual(b.can, {"send", "files", "engine", "requests", "turn"})
        self.link.update({TID: TARGET})
        self.changes.clear()
        for status in ["blocked", "working", "idle"]:
            self.link.update({TID: replace(TARGET, agent_status=status)})
        self.assertEqual(self.changes, [])
        self.assertIs(b, self.link.backends[TID])
        self.link.update({})
        self.assertEqual(self.changes, [TID])
        self.assertFalse(b.attached)
        self.assertFalse(b.can)
        with self.assertRaisesRegex(Reject, "offline"):
            await b.send("test", (), "nonce100")

    async def test_window_moved_to_another_workspace(self):
        known = replace(TARGET, pid=500, group=501)
        moved = replace(known, pane_id="w2:p1")
        self.link.update({TID: known})
        fake, b = await self.attach(pid=500, group=501)
        self.link.update({TID: moved})
        self.assertIs(self.link.backends[TID], b)
        self.assertEqual(b.target, moved)
        for other in (replace(moved, pid=502), replace(moved, group=502), replace(moved, pid=None),
                      replace(moved, group=None), replace(moved, session_id="other")):
            self.link.update({TID: other})
            self.assertFalse(self.link.backends, other)
        self.link.update({TID: known})
        await fake.close()
        await until(lambda: not self.link.peers)
        fake, b = await self.attach(pid=500)  # one that does not say its group
        self.link.update({TID: moved})
        self.assertFalse(self.link.backends)

    async def test_window_without_a_module(self):
        known = replace(TARGET, pid=500, group=500)
        old = str(self.directory / "mod-0123456789ab")
        with patch.object(claude_link, "MISSING", .05), patch.object(claude_link, "switches") as switches:
            for given, target, hint in (
                    (["--plugin-dir", old], known, {TID: "reopen"}),
                    ([], known, {}),  # opened again it would have none either
                    (["--plugin-dir", old], replace(known, argv=("claude", "--plugin-dir", old)), {})):
                switches.return_value = given
                link = await self.provider()
                link.update({TID: target})
                self.assertEqual(link.unavailable, {})
                self.changes.clear()
                await asyncio.sleep(.15)
                self.assertEqual((link.unavailable, self.changes), (hint, [TID] * len(hint)))
            link = await self.provider()
            switches.return_value = ["--plugin-dir", old]
            link.update({TID: known})
            fake, b = await self.attach(link=link, pid=500, group=500)
            await fake.close()
            await until(lambda: not link.backends)
            await asyncio.sleep(.15)
            self.assertEqual(link.unavailable, {})  # one has come, and may come again
            link.update({TID: replace(known, pid=600, group=600)})
            await until(lambda: link.unavailable)  # another process in this pane, and none has come from it
            fake, b = await self.attach(link=link, pid=600, group=600)
            self.assertEqual(link.unavailable, {})
            link.update({TID: replace(known, pid=700, group=700)})
            await until(lambda: link.unavailable)
            link.update({TID: replace(known, pid=700, group=700, title="Another title")})
            self.assertEqual(link.unavailable, {TID: "reopen"})
            link.update({})
            self.assertEqual(link.unavailable, {})

    async def test_server_is_required_even_with_same_session(self):
        other = await self.provider(herdr_socket=self.socket.with_name("second.sock"))
        for session in [None, TARGET.session_id]:
            target = replace(TARGET, session_id=session)
            self.link.update({TID: target})
            other.update({TID: target})
            foreign = await self.fake()
            foreign.send(snapshot([APPROVAL], server=other.herdr_socket))
            self.assertEqual(await asyncio.wait_for(foreign.reader.read(1), 2), b"")
            self.assertFalse(self.link.backends)
            self.assertFalse(other.backends)
            local, active = await self.attach()
            remote, waiting = await self.attach(APPROVAL, link=other)
            self.assertEqual(active.state, "idle")
            self.assertEqual(waiting.state, "needs_you")
            await local.confirm(active.send("Hello", (), "message1"))
            await remote.confirm(waiting.answer("ask-1", (Answer("1", ("once",)),)))
            # A joined peer cannot move its connection to another server.
            local.send(snapshot(server=other.herdr_socket))
            await until(lambda: not active.attached)
            await remote.close()
            await until(lambda: not waiting.attached)
        legacy = await self.fake()
        legacy.writer.write(encode(dict(snapshot(), token=legacy.token)) + b"\n")
        self.assertEqual(await asyncio.wait_for(legacy.reader.read(1), 2), b"")
        self.assertFalse(self.link.backends)

    async def test_server_environment_default_and_aliases(self):
        home = self.directory.parent / "home"
        with patch.dict(os.environ, HOME=str(home)):
            os.environ.pop("HERDR_SOCKET_PATH", None)
            default = await self.provider(herdr_socket=None)
            expected = home / ".config/herdr/herdr.sock"
            self.assertEqual(default.herdr_socket, str(expected.resolve()))
            await self.attach(link=default, server=str(expected))
        self.socket.touch()
        alias = self.socket.with_name("alias.sock")
        alias.symlink_to(self.socket)
        with patch.dict(os.environ, HERDR_SOCKET_PATH=str(alias)):
            link = await self.provider(herdr_socket=None)
        self.assertEqual(link.herdr_socket, self.link.herdr_socket)
        await self.attach(link=link, server=str(self.socket.resolve()))
        await self.attach(server=str(alias))

    async def test_process_replaced_in_same_pane(self):
        target = replace(TARGET, pid=150, group=100, session_id=None)
        self.link.update({TID: target})
        old, previous = await self.attach(APPROVAL, pid=150, group=100)
        for t in [replace(target, pid=None), replace(target, group=None), target]:
            self.link.update({TID: t})
            self.assertIs(self.link.backends[TID], previous)
        self.link.update({TID: replace(target, pid=151)})
        self.assertFalse(previous.attached)
        self.assertFalse(self.link.backends)
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await previous.answer("ask-1", (Answer("1", ("once",)),))
        new, active = await self.attach(pid=151, group=100)
        await new.confirm(active.send("New", (), "message2"))
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(old.reader.read(1), .04)
        self.link.update({TID: replace(target, pid=None, group=200)})
        self.assertFalse(active.attached)
        self.assertFalse(self.link.backends)
        # Missing process metadata on the mod side is not a mismatch.
        await self.attach()

    async def test_approval_and_mac_wins(self):
        fake, b = await self.attach(APPROVAL)
        request = b.requests["ask-1"]
        self.assertEqual(request.subagent, "helper")
        q, = request.questions
        self.assertEqual((q.title, q.detail, q.note), ("Bash command", "demo --help", "Show usage\nConfirm tool"))
        self.assertEqual([o.label for o in q.options], ["Yes", "Yes, and don’t ask again for: demo --help", "No"])
        self.assertEqual([o.role for o in q.options], ["accept", "accept_more", "reject"])
        self.assertIn("localSettings", q.options[1].hint)
        self.assertIn("Bash(demo --help)", q.options[1].hint)
        self.assertTrue(q.free_text)
        with self.assertRaises(Reject):
            await b.answer(request.id, (Answer("1", ("once",), "Do not"),))
        fake.send(snapshot(status="busy", turn="turn1"))
        await until(lambda: not b.requests)
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await b.answer(request.id, (Answer("1", ("once",)),))
        self.assertEqual(b.state, "working")
        self.assertIn("stop", b.can)
        self.assertNotIn("engine", b.can)
        self.assertNotIn("answer", b.can)

    async def test_approval_levels_and_no_new_permissions(self):
        fake, b = await self.attach(APPROVAL)
        for a in [Answer("1", ("once",)), Answer("1", ("always",)), Answer("1", ("no",)),
                  Answer("1", text="Choose another")]:
            sent = await fake.confirm(b.answer("ask-1", (a,)))
            self.assertEqual(sent["type"], "answer")
            self.assertEqual(sent["answers"], [dict(id="1", options=list(a.options), text=a.text)])
            self.assertNotIn("suggestions", sent)
        for i, suggestions in enumerate([[], [dict(type="removeRules", destination="session")],
                [dict(MODE, mode="auto")], [dict(MODE, mode="bypassPermissions")],
                [dict(MODE, destination="userSettings")], [dict(MODE, extra=True)], [MODE, MODE],
                [MODE, *APPROVAL["suggestions"]], [dict(type="addDirectories", directories=["x" * 1025],
                                                      destination="session")],
                [dict(type="addDirectories", directories=["/example"], destination="session"),
                 dict(type="setMode", mode="acceptEdits", destination="session")]]):
            ident = str(i)
            fake.send(snapshot([dict(APPROVAL, id=ident, suggestions=suggestions)]))
            await until(lambda: ident in b.requests)
            self.assertEqual([x.id for x in b.requests[ident].questions[0].options], ["once", "no"])
            with self.assertRaises(Reject):
                await b.answer(ident, (Answer("1", ("always",)),))

    async def test_approvals_match_screen_parser(self):
        root = self.directory.resolve()
        fake, backend = await self.attach()
        for fixture, tool in [("hook-bash", "Bash"), ("edit", "Edit"), ("create", "Write")]:
            with self.subTest(tool=tool):
                path = HERE / "prompt_screens/real" / f"claude-{fixture}.json"
                data = json.loads(path.read_bytes())
                ansi = data["ansi"]
                screen = prompts.Screen(herdr.parser_text(ansi), ansi, data["rect"]["width"],
                                        data["scroll"]["viewport_rows"], False)
                prompt = prompts.parse("claude", screen).prompt
                if tool == "Bash":
                    body = dict(command="mkdir -p out_a && date > out_a/stamp.txt",
                                description="Create out_a directory and write date stamp file")
                    suggestions = [dict(type="addRules", destination="localSettings", behavior="allow",
                                        rules=[dict(toolName="Bash", ruleContent=s) for s in ("mkdir -p out_a", "date:*")])]
                else:
                    # Use the exact old and new file contents of these one-hunk examples.
                    rows = prompt["diff"].splitlines()[3:]
                    old = "".join(s[1:] + "\n" for s in rows if s.startswith((" ", "-")))
                    new = "".join(s[1:] + "\n" for s in rows if s.startswith((" ", "+")))
                    suggestions = [MODE]
                    if tool == "Edit":
                        (root / "calc.py").write_text(old)
                        body = dict(file_path="calc.py", old_string=old, new_string=new)
                    else:
                        body = dict(file_path="notes.md", content=new)
                ask = dict(APPROVAL, tool=tool, id=fixture, reason="", input=body,
                           suggestions=suggestions, cwd=str(root))
                fake.send(snapshot([ask]))
                await until(lambda: fixture in backend.requests)
                q, = backend.requests[fixture].questions
                for field in ("title", "detail", "note", "warning", "diff"):
                    self.assertEqual(getattr(q, field), prompt.get(field, ""))
                # Claude also shows auto on the Mac. It isn't a suggested grant.
                options = [o for o in prompt["options"] if "switch to auto mode" not in o["label"]]
                self.assertEqual([o.role for o in q.options], [o["role"] for o in options])
                if tool != "Bash":
                    self.assertEqual([o.label for o in q.options], [o["label"] for o in options])
                    cmd = await fake.confirm(backend.answer(fixture, (Answer("1", ("always",)),)))
                    self.assertEqual(cmd["answers"][0]["options"], ["always"])
                    self.assertNotIn("suggestions", cmd)

    async def test_preview_read_off_loop_only_after_binding(self):
        seen = []

        def read(cwd, name):
            seen.append(threading.get_ident())
            return False, "original"

        ask = dict(APPROVAL, tool="Write", input=dict(file_path="demo.txt", content="new"))
        with patch.object(claude_link, "_original", read):
            fake, backend = await self.attach(dict(ask, via="keys"))
            self.assertEqual(seen, [])
            fake.send(snapshot([ask]))
            await until(lambda: "answer" in backend.can)
            self.assertEqual(len(seen), 1)
            self.assertNotEqual(seen[0], threading.get_ident())
            self.assertIn("-original\n+new", backend.requests["ask-1"].questions[0].diff)

    async def test_all_questions_in_one_answer(self):
        fake, b = await self.attach(CHOICE)
        one, two, three = b.requests["ask-2"].questions
        self.assertIn("### Sky", one.options[0].hint)
        self.assertFalse(one.multi)
        self.assertTrue(two.multi)
        self.assertTrue(three.free_text)
        answers = (Answer("1", ("2",)), Answer("2", ("1", "3"), "Other"), Answer("3", text="Name"))
        for wrong in [answers[:1], answers + answers, (Answer("1", ("1", "2")), *answers[1:]),
                      (answers[0], Answer("2", ("2", "2")), answers[2]),
                      (answers[0], Answer("2", ("99",)), answers[2])]:
            with self.assertRaises(Reject):
                await b.answer("ask-2", wrong)
        msg = await fake.confirm(b.answer("ask-2", tuple(reversed(answers))))
        self.assertEqual([x["id"] for x in msg["answers"]], ["1", "2", "3"])
        self.assertEqual(msg["answers"][1], dict(id="2", options=["1", "3"], text="Other"))
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await fake.confirm(b.answer("ask-2", answers), "prompt_changed")

    async def test_plan_and_unbound_dialog_keep_native_consent(self):
        fake, b = await self.attach(PLAN)
        self.assertEqual(b.requests["ask-3"].questions[0].detail, "# A plan\n\nBuild.")
        for r in [PLAN, dict(APPROVAL, via="keys")]:
            fake.send(snapshot([r]))
            await until(lambda: r["id"] in b.requests)
            self.assertFalse({"requests", "answer", "send"} & b.can)
            self.assertEqual(b.state, "needs_you")
            with self.assertRaises(Reject):
                await b.answer(r["id"], (Answer("1", ("once",)),))
        fake.send(snapshot(status="waiting", waitingFor="dialog open"))
        await until(lambda: not b.requests)
        self.assertEqual(b.waiting_for, "dialog open")
        self.assertFalse(b.can)

    async def test_send_running_stop_engine_and_echo(self):
        fake, b = await self.attach()
        cmd = await fake.confirm(b.send("Hello", (), "message1"))
        self.assertEqual((cmd["type"], cmd["text"], cmd["nonce"]), ("send", "Hello", "message1"))
        with self.assertRaises(Reject):
            await b.send("", ("example.png",), "message2")
        cmd = await fake.confirm(b.set_engine("haiku", "high"))
        self.assertEqual((cmd["type"], cmd["model"], cmd["effort"]), ("engine", "haiku", "high"))
        fake.send(snapshot(status="busy", turn="turn2", echoes={"message1": "row1"},
                           queued=[dict(id="waiting1", text="Next", nonce="message2")]))
        await until(lambda: b.turn == "turn2")
        self.assertEqual(b.echoes["message1"], "row1")
        self.assertEqual(b.queued[0].text, "Next")
        self.assertNotIn("queue", b.can)
        await fake.confirm(b.send("Steer", (), "message3"))
        with self.assertRaisesRegex(Reject, "not_running"):
            await b.stop("turn1")
        self.assertEqual((await fake.confirm(b.stop("turn2")))["turn"], "turn2")
        fake.send(snapshot(status="busy"))
        await until(lambda: b.turn is None)
        self.assertFalse({"stop", "turn"} & b.can)
        with self.assertRaisesRegex(Reject, "draft"):
            await fake.confirm(b.send("Steer", (), "message4"), "draft")

    async def test_held_after_a_stop_at_the_mac(self):
        fake, b = await self.attach(held=False, dropped=[])
        self.assertLessEqual({"send", "engine"}, b.can)
        fake.send(snapshot(held=True))
        await until(lambda: b.held)
        self.assertEqual((b.can, b.state), ({"requests", "turn"}, "idle"))
        with self.assertRaisesRegex(Reject, "^terminal$"):
            await b.send("Hello", (), "message1")
        fake.send(snapshot(held=False))
        await until(lambda: not b.held)
        self.assertLessEqual({"send", "engine"}, b.can)

    async def test_refusals_that_the_terminal_can_still_carry(self):
        # What a module says, whether it is an older one, and what the driver hears.
        for held, more, code in ((dict(held=False), dict(untaken=True), "terminal"),
                                 (dict(held=False), {}, "unavailable"),
                                 ({}, {}, "terminal")):  # an older one says so only when nothing was taken
            fake, b = await self.attach(**held)
            task = asyncio.create_task(b.send("Hello", (), "message1"))
            sent = await fake.command()
            fake.send(dict(type="result", id=sent["id"], code="unavailable", **more))
            with self.subTest(code=code), self.assertRaisesRegex(Reject, f"^{code}$"):
                await task
            with self.assertRaisesRegex(Reject, "^unavailable$"):
                await fake.confirm(b.set_engine("haiku", None), "unavailable")
            self.assertTrue(b.attached)
            await fake.close()
            await until(lambda: not b.attached)

    async def test_a_hook_that_stopped_the_message_has_the_last_word(self):
        fake, b = await self.attach(held=False)
        for more, final in ((dict(untaken=False), True), ({}, False)):
            task = asyncio.create_task(b.send("Hello", (), "message1"))
            sent = await fake.command()
            fake.send(dict(type="result", id=sent["id"], code="unavailable", **more))
            with self.subTest(final=final), self.assertRaisesRegex(Reject, "^unavailable$") as caught:
                await task
            self.assertEqual(type(caught.exception).__name__ == "Refused", final)

    async def test_a_message_dropped_after_all_is_named(self):
        fake, b = await self.attach(dropped=["message1"], status="busy", turn="turn1")
        self.assertEqual(b.dropped, ("message1",))
        fake.send(snapshot())  # of an older module
        await until(lambda: b.state == "idle")
        self.assertEqual(b.dropped, ())

    async def test_documents_go_as_the_text_the_terminal_pastes(self):
        fake, b = await self.attach(held=False)
        files = "/files/报告 1.pdf", "/files/b.csv"
        for text, sent in (("Compare", '"/files/报告 1.pdf" "/files/b.csv" Compare'),
                           ("", '"/files/报告 1.pdf" "/files/b.csv"')):
            self.assertEqual("".join(part for part, _ in screen_files.plan([(f, "text/csv") for f in files], text)), sent)
            self.assertEqual((await fake.confirm(b.send(text, files, "message1")))["text"], sent)
        for name in ("a.png", "a.JPG", "a.jpeg", "a.gif", "a.webp"):  # Claude makes a picture of these
            with self.assertRaisesRegex(Reject, "^terminal$"):
                await b.send("See", ("/files/b.csv", "/files/" + name), "message2")
        with self.assertRaisesRegex(Reject, "^invalid$"):
            await b.send("", (), "message3")
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(fake.reader.read(1), .04)

    async def test_what_begins_like_a_command_and_is_none(self):
        fake, b = await self.attach(held=False)
        for text in ("$20 is too much", "$HOME is wrong", "$", "/Users/me/a.py fails", "/tmp", "/你好", "/a.b c",
                     "/clear", "/plugin:run now", "/mcp__a__b", "/ x", "/", "!ls"):
            self.assertEqual(b.plain(text), text.startswith("$"), text)

    async def test_one_of_two_queued_messages_enters(self):
        fake, backend = await self.attach(status="busy", turn="turn1")
        first = await fake.confirm(backend.send("First steer", (), "message1"))
        second = await fake.confirm(backend.send("Second steer", (), "message2"))
        queued = [{k: sent[k] for k in ("id", "text", "nonce")} for sent in (first, second)]
        self.assertEqual([q["nonce"] for q in queued], ["message1", "message2"])
        self.assertNotEqual(first["id"], second["id"])
        fake.send(snapshot(status="busy", turn="turn1", queued=queued))
        await until(lambda: len(backend.queued) == 2)
        self.assertEqual(backend.queued, tuple(Queued(**q) for q in queued))
        self.assertEqual(backend.echoes, {})
        self.assertNotIn("queue", backend.can)

        fake.send(snapshot(status="busy", turn="turn1", queued=queued[1:], echoes={"message1": "row1"}))
        await until(lambda: backend.echoes == {"message1": "row1"})
        self.assertEqual(backend.queued, (Queued(**queued[1]),))
        self.assertEqual(backend.turn, "turn1")

    async def test_bad_frames_and_token(self):
        for bad in [b"{\n", b"[]\n", b"1\n", b"\xff\n", b"x" * (claude_link.LIMIT + 1) + b"\n",
                    dict(type="garbage"), snapshot(session="other"),
                    snapshot(token="wrong"), snapshot([dict(APPROVAL, kind="made-up")])]:
            fake, b = await self.attach()
            if isinstance(bad, bytes):
                fake.writer.write(bad)
            else:
                fake.send(bad)
            await until(lambda: not b.attached)
            self.assertFalse(self.link.backends)
        wrong = await self.fake()
        wrong.send(snapshot(token="bad"))
        self.assertEqual(await wrong.reader.read(1), b"")
        self.assertFalse(self.link.backends)

    async def test_words_of_a_later_claude(self):
        fake, b = await self.attach()
        for later in (snapshot(status="dreaming"), snapshot(status="waiting", waitingFor="a new kind of dialog")):
            fake.send(later)
            await until(lambda: b.state == "needs_you")
            self.assertTrue(b.attached)
            self.assertFalse(b.requests or b.can & {"send", "requests", "answer"})  # the screen has it
            fake.send(snapshot())
            await until(lambda: b.state == "idle")
            self.assertIn("send", b.can)

    async def test_disconnect_reload_uncertain_and_stale_answer(self):
        fake, b = await self.attach(APPROVAL)
        task = asyncio.create_task(b.answer("ask-1", (Answer("1", ("once",)),)))
        self.assertEqual((await fake.command())["request"], "ask-1")
        await fake.close()
        with self.assertRaises(Uncertain):
            await task
        self.assertFalse(b.requests)
        self.assertFalse(self.link.backends)
        new = await self.fake()
        self.assertFalse(self.link.backends)
        new.send(snapshot([dict(APPROVAL, id="fresh")]))
        await until(lambda: TID in self.link.backends)
        current = self.link.backends[TID]
        self.assertIsNot(current, b)
        with self.assertRaises(Reject):
            await current.answer("ask-1", (Answer("1", ("once",)),))
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(new.reader.read(1), .04)

    async def test_timeout_late_result_unknown_and_no_retry(self):
        fake, b = await self.attach()
        with patch.object(claude_link, "TIMEOUT", .05):
            with self.assertRaises(Uncertain):
                await b.send("test", (), "nonce101")
        cmd = await fake.command()
        fake.send(dict(type="result", id=cmd["id"], code=""))
        with self.assertRaises(Uncertain):
            await fake.confirm(b.send("test2", (), "nonce102"), "unknown")
        self.assertTrue(b.attached)

    async def test_multiple_or_ambiguous(self):
        a, b = await self.attach(APPROVAL)
        other = await self.provider()
        c, d = await self.attach(APPROVAL, link=other)
        self.assertNotEqual(a.token, c.token)
        self.assertEqual(b.requests, d.requests)
        dup = await self.fake()
        dup.send(snapshot())
        await until(lambda: not self.link.backends)
        self.assertTrue(d.attached)
        await dup.close()
        await until(lambda: TID in self.link.backends)
        self.assertIsNot(self.link.backends[TID], b)
        await a.close()
        self.assertTrue(d.attached)

    async def test_insecure_directory_and_missing_parent(self):
        unsafe = self.directory / "unsafe"
        unsafe.mkdir()
        unsafe.chmod(0o755)
        for directory in (unsafe, Path("relative"), self.link.path / "not-a-dir"):
            async with ClaudeLink(self.changes.append, directory=directory, herdr_socket=self.socket) as link:
                link.update({TID: TARGET})
                self.assertIsNone(link.server)
                self.assertFalse(link.backends)

    @unittest.skipUnless(sys.platform == "darwin", "the relay uses macOS vnode notifications")
    async def test_actual_relay_waits_for_a_late_listener(self):
        directory = self.directory.with_name("late")
        directory.mkdir(mode=0o700)
        self.assertEqual(list(directory.iterdir()), [])
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-IBu", "-c", LATE_RELAY, str(MODULE / "relay.py"), str(directory),
            env={"HERDR_SOCKET_PATH": str(self.socket)}, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

        async def read():
            return json.loads(await asyncio.wait_for(proc.stdout.readline(), 3))

        try:
            self.assertEqual(await read(), {"type": "clock"})
            proc.stdin.write(encode({"type": "wake"}) + b"\n")
            self.assertEqual(await read(), {"type": "wake"})
            link = await self.enterAsyncContext(ClaudeLink(self.changes.append, directory=directory,
                                                          herdr_socket=self.socket))
            link.update({TID: TARGET})
            sync = await read()
            self.assertEqual(sync["type"], "sync")
            proc.stdin.write(encode(dict(snapshot(), route=sync["route"])) + b"\n")
            await until(lambda: TID in link.backends)
        finally:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                raise
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(await proc.stderr.read(), b"")
        await until(lambda: TID not in link.backends)

    @unittest.skipUnless(sys.platform == "darwin", "the relay uses macOS vnode notifications")
    async def test_actual_relay_asks_again_when_the_first_time_fails(self):
        # A bridge that is busy, or gone, says nothing. No new file tells of it later.
        self.link.server.close()
        times, loop = [], asyncio.get_running_loop()

        async def accept(reader, writer):
            times.append(loop.time())
            if len(times) > 3:
                writer.write(encode(dict(v=2, token="a" * 64, server=os.path.realpath(self.socket))) + b"\n")
                await reader.readline()
            writer.close()

        path = self.directory / "0123456789ab.sock"
        server = await asyncio.start_unix_server(accept, path)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-IBu", str(MODULE / "relay.py"), str(self.directory),
            env={"HERDR_SOCKET_PATH": str(self.socket)}, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            self.assertEqual(json.loads(await asyncio.wait_for(proc.stdout.readline(), 5))["type"], "sync")
            pauses = [b - a for a, b in zip(times, times[1:])]
            self.assertEqual(len(pauses), 3)
            for pause, least in zip(pauses, (.24, .49, .99)):
                self.assertGreater(pause, least)
        finally:
            server.close()
            proc.stdin.close()
            await asyncio.wait_for(proc.wait(), 3)
            self.assertEqual(await proc.stderr.read(), b"")

    async def test_relay_waits_once_for_each_dead_socket(self):
        # Every new file in the folder is a reason to look at all of them at once.
        with patch.dict(os.environ, HERDR_SOCKET_PATH=str(self.socket)):
            relay = runpy.run_path(str(MODULE / "relay.py"))["Relay"](self.directory)
        path = self.directory / "0123456789ab.sock"
        with socket.socket(socket.AF_UNIX) as dead:
            dead.bind(str(path))
        loop, timers = asyncio.get_running_loop(), []
        later = loop.call_later

        def call_later(delay, call, *args):
            timer = later(delay, call, *args)
            if call == relay.retry:
                timers.append((delay, timer))
            return timer

        with patch.object(loop, "call_later", call_later):
            for _ in range(9):
                await relay.connect(path)
        self.assertEqual([delay for delay, _ in timers], [.25, .5, 1, 2, 4, 8, 16, 30, 30])
        self.assertEqual([timer.cancelled() for _, timer in timers], [True] * 8 + [False])
        timers[-1][1].cancel()

    @unittest.skipUnless(sys.platform == "darwin", "the relay uses macOS vnode notifications")
    async def test_actual_relay_missing_server_variable(self):
        home = self.directory.parent / "home"
        link = await self.provider(herdr_socket=home / ".config/herdr/herdr.sock")
        env = dict(os.environ, HOME=str(home))
        env.pop("HERDR_SOCKET_PATH", None)
        relay = MODULE / "relay.py"
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-IBu", str(relay), str(self.directory), env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            sync = json.loads(await asyncio.wait_for(proc.stdout.readline(), 3))
            self.assertEqual(sync["type"], "sync")
            proc.stdin.write(encode(dict(snapshot(), route=sync["route"])) + b"\n")
            await until(lambda: TID in link.backends)
            self.assertFalse(self.link.backends)
        finally:
            proc.stdin.close()
            await asyncio.wait_for(proc.wait(), 3)
            self.assertEqual(await proc.stderr.read(), b"")

    @unittest.skipUnless(sys.platform == "darwin", "the relay uses macOS vnode notifications")
    async def test_actual_relay_two_bridges_and_restart(self):
        relay = MODULE / "relay.py"
        foreign = await self.provider(herdr_socket=self.socket.with_name("foreign.sock"))
        alias = self.socket.with_name("relay.sock")
        alias.symlink_to(self.socket)
        proc = await asyncio.create_subprocess_exec(sys.executable, "-IBu", str(relay), str(self.directory),
                 env=dict(os.environ, HERDR_SOCKET_PATH=str(alias)),
                 stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            async def sync(link):
                async with asyncio.timeout(3):
                    while True:
                        msg = json.loads(await proc.stdout.readline())
                        if msg["type"] == "sync":
                            break
                # A broadcast still in the pipe for an older listener must
                # not open the new one before its own sync has completed.
                proc.stdin.write(encode(snapshot([APPROVAL])) + b"\n")
                await asyncio.sleep(.025)
                self.assertFalse(link.backends)
                proc.stdin.write(encode(dict(snapshot([APPROVAL]), route=msg["route"])) + b"\n")
                await until(lambda: TID in link.backends)
                return link.backends[TID]
            first = await sync(self.link)
            self.assertEqual((first.peer.pid, first.peer.group), (os.getpid(), os.getpgrp()))
            self.assertFalse(foreign.backends)
            first.peer.writer.close()
            await until(lambda: not first.attached)
            first = await sync(self.link)
            other = await self.provider()
            second = await sync(other)
            await self.link.__aexit__()
            self.assertFalse(first.attached)
            self.assertTrue(second.attached)
            fresh = await sync(await self.provider())
            self.assertEqual(second.requests, fresh.requests)
            task = asyncio.create_task(fresh.answer("ask-1", (Answer("1", ("once",)),)))
            cmd = json.loads(await asyncio.wait_for(proc.stdout.readline(), 2))
            self.assertEqual(cmd["type"], "answer")
            proc.stdin.write(encode(snapshot()) + b"\n" + encode(dict(
                type="result", route=cmd["route"], id=cmd["id"], code="")) + b"\n")
            await task
            await until(lambda: not second.requests and not fresh.requests)
            self.assertFalse(foreign.backends)
        finally:
            proc.stdin.close()
            await asyncio.wait_for(proc.wait(), 3)
            self.assertEqual(await proc.stderr.read(), b"")


if __name__ == "__main__":
    unittest.main()
