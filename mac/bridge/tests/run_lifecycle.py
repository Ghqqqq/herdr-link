"""Lifecycle checks against disposable workers and a simulated Herdr."""
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_worker import OTHER, TID, crew_data, fixture


class Close(unittest.TestCase):
    def test_worker_after_confirmation(self):
        for state in ("running", "waiting"):
            with self.subTest(state=state), fixture() as (phone, server):
                seen = phone.wait_card(OTHER, state="idle")
                server.crew = crew_data(state)
                phone.wait_card(OTHER, state="working", turn="idle")
                phone.act("close", "rejected", "busy", id=OTHER, key=seen["key"])
                self.assertIn(OTHER, server.panes)
                phone.act("close", id=OTHER, working=True)
                self.assertNotIn(OTHER, server.panes)

    def test_readable_slow_editor(self):
        with fixture() as (phone, server):
            phone.wait_card(state="idle")
            server.delay_reads[TID] = .26
            phone.act("close")
            self.assertNotIn(TID, server.panes)

    def test_unreadable_then_replaced(self):
        with fixture(real_worker=True) as (phone, server):
            seen = phone.wait_card(state="idle")
            server.screens[TID] = "Usage limit reached"
            refused = phone.act("close", "rejected", "unavailable")
            self.assertIn("没有关闭", refused["message"])
            self.assertIn(TID, server.panes)
            server.panes[TID]["agent_session"]["value"] = "replacement"
            phone.act("close", "rejected", "changed", key=seen["key"], working=True)
            self.assertIn(TID, server.panes)


class Resume(unittest.TestCase):
    def test_two_workers_during_and_after_start(self):
        from run_history import listing, record
        from run_worker import NEW, pair
        with pair(real_worker=True, hold_launch="agent.start", late_ref=True) as (first, other, server):
            record(first.base, "claude", first.base)
            a, = listing(first)
            b, = listing(other)
            nonce = first.issue("launch", kind="claude", access="ask", resume=a["ref"], nonce="first_launch")
            self.assertTrue(server.entered.wait(3))
            request = dict(kind="claude", access="ask", resume=b["ref"])
            try:
                other.act("launch", "rejected", "busy", **request, nonce="other_launch")
            finally:
                server.allow.set()
            first.outcome(nonce)
            other.act("launch", "rejected", "busy", **request, nonce="still_pending")
            server.panes[NEW]["agent_session"] = dict(kind="id", agent="claude", value=NEW)
            self.assertEqual(other.act("launch", code="open", **request, nonce="already_open")["id"], NEW)
            self.assertEqual([m for m, _, _ in server.effects], ["tab.create", "agent.start"])


class Startup(unittest.TestCase):
    def test_manual_login_releases_first_draft(self):
        from run_worker import NEW
        for flag in (True, False):
            with self.subTest(pending=flag), fixture(real_worker=True, start_status="blocked", start_pending=flag,
                    start_screen="Sign in to continue") as (phone, server):
                request = dict(kind="claude", text="keep draft", nonce="first_login")
                first = phone.act("launch", "pending", **request)
                phone.send("term.open", id=NEW, cols=48, rows=30)
                phone.get("term.ready")
                result = phone.outcome(first["nonce"], "delivered", "not_sent", timeout=5)
                self.assertEqual(phone.act("launch", "delivered", "not_sent", **request), result)
                self.assertEqual([m for m, _, _ in server.effects], ["tab.create", "agent.start"])
                phone.send("term.key", id=NEW, n=1, key="enter")
                self.assertFalse(phone.get("term.echo").get("dropped"))
                self.assertEqual(server.items[NEW], [])


class PrivateCodex(unittest.IsolatedAsyncioTestCase):
    async def test_initial_resume_rpc_already_has_folder(self):
        import tempfile
        from unittest.mock import AsyncMock, Mock, patch
        import codex_server
        with tempfile.TemporaryDirectory() as directory:
            cwd = str(Path(directory).resolve())
            connection = Mock(initialize=AsyncMock(), listen=AsyncMock(), rpc=AsyncMock(return_value=dict(
                cwd=cwd, approvalPolicy="never", sandbox=dict(type="dangerFullAccess"))))
            with patch.object(codex_server.asyncio, "open_unix_connection", return_value=(Mock(), Mock())), \
                    patch.object(codex_server, "_upgrade", AsyncMock()), patch.object(codex_server, "_Connection", return_value=connection):
                self.assertTrue(await codex_server.grant("unix://private", "thread", cwd))
                connection.rpc.assert_awaited_once_with("thread/resume", dict(threadId="thread", excludeTurns=True,
                    approvalPolicy="never", sandbox="danger-full-access", cwd=cwd))
                connection.rpc.return_value["cwd"] = "/not-this-folder"
                self.assertFalse(await codex_server.grant("unix://private", "thread", cwd))


class FolderTrust(unittest.TestCase):
    def test_already_trusted_private_folder(self):
        from run_worker import NEW, clock
        from run_history import listing, record
        from startup_timeline import Timeline
        for resume in (False, True):
            for access in ("ask", "full"):
                with self.subTest(resume=resume, access=access), fixture(real_worker=True, codex_host="remote") as (phone, server):
                    # Start on the ordinary Codex composer with no trust dialog.
                    Timeline(server, phone.base, {}, "codex").accepted = clock()
                    program = phone.base / "codex"
                    program.write_text("#!/bin/sh\n[ \"$*\" = --help ] && echo '  --remote <URL>'\n")
                    program.chmod(0o700)
                    request = dict(kind="codex", access=access, text="one")
                    if resume:
                        record(phone.base, "codex", phone.base)
                        row, = listing(phone)
                        request["resume"] = row["ref"]
                    pending = phone.act("launch", "pending", **request)
                    phone.outcome(pending["nonce"])
                    self.assertIn("--cd", server.attempts[0][1]["args"])
                    self.assertEqual([m for m, _, _ in server.effects],
                                     ["tab.create", "agent.start", "pane.send_text", "pane.send_keys"])
                    self.assertEqual([item["text"] for item in server.items[NEW]], ["one"])

    def test_private_worktree_trust(self):
        from run_worker import NEW, eventually
        from launch_cases import inputs
        from trust_screens import trust_screen
        for access in ("ask", "full"):
            with self.subTest(access=access), fixture(real_worker=True, start_status="blocked", start_pending=True,
                                                       codex_host="remote") as (phone, server):
                root = phone.base / "work tree"
                folder = root / "花 园"
                folder.mkdir(parents=True)
                (root / ".git").write_text("gitdir: ../other")
                program = phone.base / "codex"
                program.write_text("#!/bin/sh\n[ \"$*\" = --help ] && echo '  --remote <URL>'\n")
                program.chmod(0o700)
                server.panes[TID]["cwd"] = str(folder)
                server.start_screen = trust_screen("codex", str(folder), root=str(root))
                phone.act("launch", kind="codex", ref=TID, access=access)
                args = server.attempts[0][1]["args"]
                self.assertIn("--remote", args)
                self.assertIn("--cd", args)
                self.assertEqual(args[args.index("--cd") + 1], str(folder))
                if access == "full":
                    eventually(lambda: inputs(server) == [["enter"]])
                else:
                    self.assertTrue(phone.wait_card(NEW, state="needs_you")["prompt"])
                    self.assertEqual(inputs(server), [])


class FolderKey(unittest.TestCase):
    def test_identical_clipped_paths(self):
        from run_worker import NEW, SHELL
        with fixture() as (phone, server):
            ref = server.panes[SHELL]
            suffix = "/".join(["花" * 45] * 5 + ["花园"])
            first = phone.base / "甲" / suffix
            other = phone.base / "乙" / suffix
            first.mkdir(parents=True)
            other.mkdir(parents=True)
            self.assertNotIn("folderKey", phone.wait_card(SHELL))
            ref["cwd"] = str(first)
            server.event()
            path = "…" + str(first)[-199:]
            self.assertEqual(path, "…" + str(other)[-199:])
            key = phone.wait_card(SHELL, path=path)["folderKey"]
            self.assertNotIn("甲", key)
            request = dict(ref=SHELL, kind="codex", access="full", path=path, folderKey=key)
            ref["cwd"] = str(other)
            phone.act("launch", "rejected", "folder_gone", **request)
            self.assertNotIn(NEW, server.panes)
            server.event()
            phone.get("inbox", lambda _: phone.cards[SHELL].get("folderKey") != key)
            self.assertNotEqual(phone.cards[SHELL]["folderKey"], key)
            ref["cwd"] = str(first)
            phone.act("launch", "rejected", "folder_gone", **dict(request, folderKey="unknown"))
            self.assertFalse(server.effects)
            phone.act("launch", **request)
            self.assertEqual(server.effects[0][1]["cwd"], str(first))


if __name__ == "__main__":
    unittest.main(verbosity=2)
