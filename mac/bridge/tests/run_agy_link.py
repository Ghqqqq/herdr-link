"""python3 -I -B mac/bridge/tests/run_agy_link.py. Invented local CLI servers only."""
import asyncio
import base64
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import agy_link as agy
from backend import Answer, Target, Uncertain
from wire import Reject


T = Target("term_a", "w4:p5", "agy", cwd="/orchard", session_id="peach", pid=77)
TRAJ = "basket"
RUN = "CASCADE_RUN_STATUS_RUNNING"
IDLE = "CASCADE_RUN_STATUS_IDLE"
META = dict(executionId="season", source="CORTEX_STEP_SOURCE_USER_EXPLICIT")
START = dict(type="CORTEX_STEP_TYPE_USER_INPUT", status="CORTEX_STEP_STATUS_DONE",
             metadata=META, userInput=dict(clientMessageId="start_01", items=[dict(text="fruit")]))
ASK = dict(type="CORTEX_STEP_TYPE_ASK_QUESTION", status="CORTEX_STEP_STATUS_WAITING", metadata=META,
           requestedInteraction=dict(askQuestion=dict(questions=[
               dict(question="Fruit?", options=[dict(id="x", text="Peach"), dict(id="y", text="Pear")],
                    isMultiSelect=True),
               dict(question="Size?", options=[dict(id="a", text="Small"), dict(id="b", text="Large")])])))
COMMAND = dict(type="CORTEX_STEP_TYPE_GENERIC", status="CORTEX_STEP_STATUS_WAITING", metadata=META,
               requestedInteraction=dict(permission=dict(
                   resource=dict(action="command", target="printf fruit"),
                   persistSuggestionType="PERSIST_SUGGESTION_TYPE_SUGGESTED", suggestedPersistPattern="printf",
                   triggerSource=dict(type="TYPE_DEFAULT_FALLBACK"))),
               generic=dict(args=dict(CommandLine="printf fruit")))
FILE = dict(COMMAND, generic=dict(args=dict(Path="fruit.txt", Content="pear")),
            requestedInteraction=dict(permission=dict(resource=dict(action="write_file", target="fruit.txt"))))
WRITE = {"SendUserCascadeMessage", "HandleCascadeUserInteraction", "CancelCascadeInvocation"}


async def until(test, timeout=5):
    async with asyncio.timeout(timeout):
        while not test():
            await asyncio.sleep(.015)


class Fake:
    def __init__(self, directory):
        self.directory = directory
        self.steps = [START]
        self.status = IDLE
        self.version = "1.6.5"
        self.stream = None
        self.sessions = {T.session_id}
        self.writes = []
        self.reads = 0
        self.mode = ""
        self.key = secrets.token_hex(18)
        self.received = 0
        self.clients = set()
        self.errors = []

    async def start(self, port=0):
        self.http = await asyncio.start_server(self.handle, "127.0.0.1", port)
        self.port = self.http.sockets[0].getsockname()[1]
        self.path = self.directory / f"cli_{self.port}.json"
        self.register()

    def register(self, pid=None):
        tmp = self.path.with_suffix(".temp")
        tmp.write_text(json.dumps(dict(pid=pid or os.getpid(), httpPort=self.port, lsVersion=self.version,
                                       csrfToken=self.key)))
        tmp.chmod(0o600)
        tmp.replace(self.path)

    async def close(self):
        self.http.close()
        for writer in self.clients:
            writer.close()
        await self.http.wait_closed()

    def update(self, *, delta=None, **kw):
        if delta is None:
            delta = dict(steps=self.steps, indices=list(range(len(self.steps))), totalLength=len(self.steps))
        body = dict(conversationId=T.session_id, trajectoryId=TRAJ, status=self.status,
                    mainTrajectoryUpdate=dict(stepsUpdate=delta))
        body.update(kw)
        self.frame(dict(update=body))

    def frame(self, data):
        raw = json.dumps(data).encode()
        raw = bytes([0]) + len(raw).to_bytes(4, "big") + raw
        # Neither a header nor a frame is guaranteed to fit one HTTP chunk.
        for part in (raw[:3], raw[3:11], raw[11:]):
            self.stream.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")

    def settle(self, response):
        original = self.steps[-1]
        completed = dict(request=original["requestedInteraction"], response=response)
        self.steps[-1] = dict(original, status="CORTEX_STEP_STATUS_DONE", completedInteractions=[completed])
        del self.steps[-1]["requestedInteraction"]
        if self.stream:
            self.update()

    def rpc(self, method, data):
        if method in WRITE:
            self.writes.append((method, data))
        if method == "GetAllCascadeTrajectories":
            summary = dict(trajectoryId=TRAJ, status=self.status, stepCount=len(self.steps))
            return dict(trajectorySummaries={sid: summary for sid in self.sessions})
        assert data["cascadeId"] == T.session_id
        if method == "GetCascadeTrajectorySteps":
            self.reads += 1
            return dict(steps=self.steps[data["stepOffset"]:])
        if method == "GetCascadeTrajectory":
            return dict(trajectory=dict(trajectoryId=TRAJ, cascadeId=T.session_id, steps=self.steps),
                        status=self.status, numTotalSteps=len(self.steps))
        if method == "SendUserCascadeMessage":
            if self.mode == "no-confirm":
                return {}
            media = [dict(intrinsicMetadata=dict(sha256=sha256(base64.b64decode(m["inlineData"])).hexdigest()))
                     for m in data.get("media", [])]
            self.steps.append(dict(START, userInput=dict(clientMessageId=data["clientMessageId"], media=media)))
            self.status = RUN
            if self.stream:
                self.update()
        elif method == "HandleCascadeUserInteraction":
            response = deepcopy(data["interaction"])
            assert response["stepIndex"] == len(self.steps)-1 and response["trajectoryId"] == TRAJ
            if self.mode == "ignored":
                # Go's proto decoder ignores an unknown field. No allow means false.
                response["permission"].pop("allow", None)
            if self.mode == "different-scope":
                response["permission"]["scope"] = "PERMISSION_SCOPE_PROJECT"
            if self.mode == "mac":
                response["askQuestion"]["responses"][0]["selectedOptionIds"] = ["y"]
            self.settle(response)
        elif method == "CancelCascadeInvocation":
            self.status = IDLE
            if self.stream:
                self.update()
        else:
            raise AssertionError()
        return {}

    async def handle(self, reader, writer):
        self.clients.add(writer)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            self.received += 1
            assert b"x-codeium-csrf-token: " + self.key.encode() + b"\r\n" in head
            method = head.split(b" ")[1].decode().rsplit("/", 1)[1]
            size = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
            raw = await reader.readexactly(size)
            if method == "StreamAgentStateUpdates":
                if self.mode == "poll":
                    writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                    return
                assert int.from_bytes(raw[1:5], "big") == len(raw)-5
                assert json.loads(raw[5:])["conversationId"] == T.session_id
                self.stream = writer
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/connect+json\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n")
                self.update()
                await reader.read()
                return
            result = self.rpc(method, json.loads(raw))
            if method in WRITE and self.mode == "lost":
                return
            body = json.dumps(result).encode()
            if self.mode == "garbage":
                body = b"{!"
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:
            self.errors.append(type(exc).__name__)
        finally:
            self.clients.discard(writer)
            writer.close()


class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HERDR_LINK_SHARED=str(self.root/"shared"),
                                     HTTP_PROXY="http://127.0.0.1:1"))
        self.enterContext(patch.object(agy, "_AGY", {"Python", "python", "python3", Path(sys.executable).name}))
        self.held = {T.session_id: 9}
        self.enterContext(patch.object(agy, "_held", lambda pid, folder: dict(self.held) if pid == T.pid else {}))
        self.enterContext(patch.object(agy, "_path", lambda pid, fd: b""))
        self.fake = await self.server()
        self.changes = []
        self.link = await self.enterAsyncContext(agy.AgyLink(self.changes.append, directory=self.root))

    async def server(self, port=0):
        f = Fake(self.root)
        await f.start(port)
        self.addAsyncCleanup(f.close)
        return f

    async def asyncTearDown(self):
        self.assertFalse(self.fake.errors)

    async def attach(self, waiting=None):
        if waiting:
            self.fake.steps.append(waiting)
            self.fake.status = RUN
        self.link.update({T.terminal_id: T})
        await until(lambda: self.link.backends or self.link.unavailable)
        self.assertFalse(self.link.unavailable)
        return self.link.backends[T.terminal_id]

    async def test_send_stop_and_feed_ids(self):
        b = await self.attach()
        self.assertEqual(b.echoes, {"start_01": "0:user"})
        self.assertNotIn("engine", b.can)
        self.assertIn("queue", b.can)
        await b.send("pears", (), "msg_0001")
        self.assertEqual(b.echoes["msg_0001"], "1:user")
        self.assertEqual(b.state, "working")
        await b.send("plums", (), "msg_0002")
        self.assertEqual(self.fake.writes[-1][1]["deliveryStrategy"], "MESSAGE_DELIVERY_STRATEGY_NEXT_INVOCATION")
        with self.assertRaises(Reject):
            await b.stop("stale")
        await b.stop(b.turn)
        self.assertEqual((b.turn, b.state), (None, "idle"))
        with self.assertRaises(Reject):
            await b.set_engine("any", "low")
        self.assertEqual(len(self.fake.writes), 3)

    async def test_choices_and_invalid_answer(self):
        b = await self.attach(ASK)
        rid = next(iter(b.requests))
        q, other = b.requests[rid].questions
        self.assertTrue(q.multi and q.free_text and other.free_text)
        self.assertFalse(other.multi)
        for bad in ((), (Answer("1", ("z",)), Answer("2", ("a",))),
                    (Answer("1"), Answer("2", ("a", "b"))),
                    (Answer("1", ("x", "x")), Answer("2", ("b",)))):
            with self.assertRaises(Reject):
                await b.answer(rid, bad)
        self.assertFalse(self.fake.writes)
        await b.answer(rid, (Answer("2", (), "medium"), Answer("1", ("y", "x"), "mango")))
        self.assertEqual(self.fake.writes[0][1]["interaction"]["askQuestion"]["responses"],
                         [dict(selectedOptionIds=["x", "y"], writeInResponse="mango"),
                          dict(selectedOptionIds=[], writeInResponse="medium")])
        self.assertFalse(b.requests)
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await b.answer(rid, ())
        self.assertEqual(len(self.fake.writes), 1)

    async def test_command_scope_and_exact_wire_fields(self):
        b = await self.attach(COMMAND)
        req = next(iter(b.requests.values()))
        options = req.questions[0].options
        self.assertEqual([o.id for o in options], ["once", "conversation", "global", "deny"])
        for o in options[1:3]:
            self.assertEqual(o.role, "accept_more")
            self.assertIn("'printf'", o.hint)
            self.assertIn("PERMISSION_SCOPE_" + o.id.upper(), o.hint)
        for opt in ("project", "always"):
            with self.assertRaises(Reject):
                await b.answer(req.id, (Answer("1", (opt,)),))
        await b.answer(req.id, (Answer("1", ("once",)),))
        self.assertEqual(self.fake.writes[0][1]["interaction"]["permission"],
                         {"allow": True, "scope": "PERMISSION_SCOPE_ONCE"})
        self.assertGreaterEqual(self.fake.reads, 2)

    async def test_file_deny_with_words(self):
        b = await self.attach(FILE)
        req = next(iter(b.requests.values()))
        q = req.questions[0]
        self.assertEqual([o.id for o in q.options], ["once", "deny"])
        self.assertEqual(q.detail, "fruit.txt")
        self.assertEqual(q.diff, "@@ -0,0 +1,1 @@\n+pear\n")
        with self.assertRaises(Reject):
            await b.answer(req.id, (Answer(q.id, ("once",), "oops"),))
        await b.answer(req.id, (Answer(q.id, ("deny",), "try later"),))
        self.assertEqual(self.fake.writes[0][1]["interaction"]["permission"],
                         dict(allow=False, scope="PERMISSION_SCOPE_ONCE", userDenyInstruction="try later"))

    async def mismatch(self, mode, step=COMMAND):
        self.fake.mode = mode
        b = await self.attach(step)
        answers = ((Answer("1", ("once",)),) if step is COMMAND else
                   (Answer("1", ("x",)), Answer("2", ("b",))))
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await b.answer(next(iter(b.requests)), answers)
        self.assertFalse(b.requests)
        self.assertEqual(len(self.fake.writes), 1)

    async def test_allow_silently_ignored(self):
        await self.mismatch("ignored")

    async def test_different_scope(self):
        await self.mismatch("different-scope")

    async def test_no_extra_scope_for_forced_approval(self):
        step = deepcopy(COMMAND)
        permission = step["requestedInteraction"]["permission"]
        permission["triggerSource"]["type"] = "TYPE_HOOK"
        permission.update(warning="Read the proposed command", actionDescription="Print fruit")
        b = await self.attach(step)
        q = next(iter(b.requests.values())).questions[0]
        self.assertEqual([o.id for o in q.options], ["once", "deny"])
        self.assertEqual(q.note, "Print fruit")
        self.assertEqual(q.warning, "Read the proposed command")

    async def test_changed_before_stream_catches_up(self):
        b = await self.attach(COMMAND)
        rid = next(iter(b.requests))
        self.fake.steps[-1] = FILE
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await b.answer(rid, (Answer("1", ("once",)),))
        self.assertFalse(self.fake.writes)
        self.assertFalse(b.requests)

    async def test_completed_even_if_status_lags(self):
        b = await self.attach(COMMAND)
        completed = dict(request=COMMAND["requestedInteraction"], response=dict(permission={}))
        self.fake.steps[-1] = dict(COMMAND, completedInteractions=[completed])
        self.fake.update()
        await until(lambda: not b.requests)
        self.assertFalse(self.fake.writes)

    async def test_terminal_wins_during_write(self):
        await self.mismatch("mac", ASK)

    async def test_terminal_wins_before_write(self):
        b = await self.attach(ASK)
        rid = next(iter(b.requests))
        self.fake.settle({})
        await until(lambda: not b.requests)
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await b.answer(rid, (Answer("1", ("x",)), Answer("2", ("b",))))
        self.assertFalse(self.fake.writes)

    async def test_lost_reply_no_retry(self):
        b = await self.attach()
        self.fake.mode = "lost"
        with self.assertRaises(Uncertain):
            await b.send("peach", (), "nonce_21")
        with self.assertRaises((Reject, Uncertain)):
            await b.send("peach", (), "nonce_21")
        self.assertEqual(len(self.fake.writes), 1)

    async def test_lost_approval_reply(self):
        b = await self.attach(COMMAND)
        self.fake.mode = "lost"
        with self.assertRaises(Uncertain):
            await b.answer(next(iter(b.requests)), (Answer("1", ("once",)),))
        self.assertEqual(len(self.fake.writes), 1)

    async def test_lost_stop_reply(self):
        self.fake.status = RUN
        b = await self.attach()
        self.fake.mode = "lost"
        with self.assertRaises(Uncertain):
            await b.stop(b.turn)
        self.assertEqual(len(self.fake.writes), 1)

    async def test_ambiguous_and_mismatched_targets(self):
        self.link.update({T.terminal_id: replace(T, kind="shell")})
        await asyncio.sleep(.02)
        self.assertEqual(self.fake.received, 0)
        second = await self.server()
        self.link.update({T.terminal_id: T})
        await until(lambda: self.link.unavailable)
        self.assertEqual(self.link.unavailable[T.terminal_id], "multiple servers")
        self.assertFalse(self.link.backends)
        second.sessions.clear()
        self.link._wake.set()
        await until(lambda: self.link.backends)
        b = self.link.backends[T.terminal_id]
        second.sessions.add(T.session_id)
        with self.assertRaises(Reject):
            await b.send("pear", (), "nonce_22")
        self.assertFalse(self.fake.writes or second.writes or self.link.backends)

    async def test_replaced_server_same_port(self):
        b = await self.attach(COMMAND)
        rid = next(iter(b.requests))
        self.fake.http.close()  # the old stream stays up
        other = await self.server(self.fake.port)
        with self.assertRaises(Reject):
            await b.answer(rid, (Answer("1", ("once",)),))
        self.assertFalse(other.writes or self.fake.writes)
        self.link._wake.set()
        await until(lambda: self.link.backends)
        self.assertIsNot(self.link.backends[T.terminal_id], b)
        self.assertFalse(self.link.backends[T.terminal_id].requests)

    async def test_foreign_listener_never_gets_header(self):
        self.fake.register(pid=os.getppid())
        self.link.update({T.terminal_id: T})
        await until(lambda: self.link.unavailable)
        self.assertFalse(self.link.backends)
        self.assertEqual(self.fake.received, 0)

    async def test_unverified_accepted_connection(self):
        b = await self.attach()
        before = self.fake.received
        original = agy._lsof

        def incomplete(*args):
            return (row for row in original(*args) if "->" not in row[-1])

        with patch.object(agy, "_lsof", incomplete), self.assertRaises(Reject):
            await b.send("fruit", (), "nonce_24")
        self.assertEqual(self.fake.received, before)

    async def test_future_version_requires_valid_shape(self):
        self.fake.version = "2.0.1"
        self.fake.register()
        b = await self.attach()
        self.fake.update(status="NEW_STATE")
        await until(lambda: not b.can)
        self.assertIn(T.terminal_id, self.link.unavailable)
        self.assertFalse(self.link.backends)

    async def test_unknown_interaction_and_garbage(self):
        self.fake.mode = "garbage"
        self.link.update({T.terminal_id: T})
        await until(lambda: self.link.unavailable)
        self.fake.mode = ""
        self.fake.steps += [dict(ASK, requestedInteraction=dict(filePermission={}))]
        self.link._wake.set()
        await until(lambda: self.fake.stream is not None and self.link.unavailable)
        self.assertFalse(self.link.backends)
        self.assertFalse(self.fake.writes)

    async def test_lost_stream_and_reconnect(self):
        b = await self.attach(ASK)
        self.fake.stream.close()
        await until(lambda: not self.link.backends)
        self.assertFalse(b.requests)
        self.fake.steps = [START]
        self.link._wake.set()
        await until(lambda: self.link.backends)
        self.assertFalse(self.link.backends[T.terminal_id].requests)

    async def test_no_stream_polling(self):
        self.fake.mode = "poll"
        b = await self.attach(ASK)
        self.assertNotIn("queue", b.can)
        self.fake.settle({})
        await until(lambda: not b.requests)
        self.link.update({})
        self.assertFalse(self.link.backends)

    async def test_media_hash_and_file_boundary(self):
        b = await self.attach()
        root = self.root / "link-files"
        day = root / "2026-10-01"
        root.mkdir(mode=0o700)
        day.mkdir(mode=0o700)
        f = day / "fruit.txt"
        f.write_bytes(b"pear")
        f.chmod(0o600)
        with self.assertRaises(Reject):
            await b.send("file", (str(self.root / "other"),), "nonce_25")
        await b.send("file", (str(f),), "nonce_26")
        sent = self.fake.writes[0][1]["media"][0]
        self.assertEqual(base64.b64decode(sent["inlineData"]), b"pear")
        self.assertEqual(sent["mimeType"], "text/plain")

    async def test_pending_message_and_partial_updates(self):
        b = await self.attach()
        user = b"\x12\x04plum\x9a\x01\x08nonce_01"
        step = b"\x08\x0e\x9a\x01" + bytes([len(user)]) + user
        entry = dict(id="q1", stepPayload=base64.b64encode(step).decode())
        self.fake.update(pendingAgentMessagesUpdate=dict(totalLength=1, indices=[0], pendingAgentMessages=[entry]))
        await until(lambda: b.queued)
        self.assertEqual(b.queued[0], agy.Queued("q1", "plum", "nonce_01"))
        self.fake.update(delta=dict(totalLength=2, indices=[1], steps=[ASK]), status=RUN,
                         pendingAgentMessagesUpdate={})
        await until(lambda: b.requests)
        self.assertFalse(b.queued)
        self.assertEqual(b.echoes["start_01"], "0:user")
        self.link.update({T.terminal_id: replace(T, group=5)})
        self.assertFalse(b.can or b.requests)

    async def test_follows_what_the_terminal_shows(self):
        b = await self.attach()
        # Herdr still names the old one after /clear.
        self.held = {"plum": 9}
        with self.assertRaisesRegex(Reject, "changed"):
            await b.send("pear", (), "nonce_31")
        self.assertFalse(self.fake.writes or b.can or self.link.backends)
        self.assertEqual(self.link.shown, {T.terminal_id: "plum"})
        await until(lambda: self.link.unavailable)
        self.assertEqual(self.link.unavailable[T.terminal_id], "no matching server")
        self.held = {"plum": 9, T.session_id: 10}
        self.link.follow()
        self.assertEqual(self.link.shown, {T.terminal_id: "plum"})
        self.held = {T.session_id: 10}
        self.link.follow()
        await until(lambda: self.link.backends)
        self.held = {}
        self.link.follow()
        self.assertFalse(self.link.backends or self.link.shown)
        self.held = {"plum": 9, T.session_id: 10}
        self.link.follow()
        self.assertFalse(self.link.shown)

    async def test_left_just_before_the_write(self):
        b = await self.attach()
        looks = iter([{T.session_id: 9}])
        with patch.object(agy, "_held", lambda *_: next(looks, {"plum": 9})):
            with self.assertRaises(Reject):
                await b.send("pear", (), "nonce_32")
        self.assertFalse(self.fake.writes)


class Locks(unittest.TestCase):
    def test_reads_the_open_files_of_a_process(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root).resolve() / "presence"
            folder.mkdir()
            self.assertFalse(agy._held(os.getpid(), folder))
            with open(folder / "peach.lock", "w") as lock, open(folder / "peach.txt", "w"), \
                    open(Path(root) / "pear.lock", "w"):
                self.assertEqual(agy._held(os.getpid(), folder), {"peach": lock.fileno()})
                self.assertTrue(agy._path(os.getpid(), lock.fileno()).endswith(b"/presence/peach.lock"))
            self.assertFalse(agy._held(os.getpid(), folder) or agy._path(os.getpid(), 9999))
            self.assertFalse(agy._held(99999999, folder))


if __name__ == "__main__":
    unittest.main()
