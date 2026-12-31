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
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import agy_link as agy
from backend import Answer, Target, Uncertain, before_write
from inbox import Inbox
from sessions import QuestionView, Session
from wire import Reject


T = Target("term_a", "w4:p5", "agy", cwd="/orchard", session_id="peach", pid=os.getpid())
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
TAIL = dict(type="CORTEX_STEP_TYPE_PLANNER_RESPONSE", status="CORTEX_STEP_STATUS_DONE", metadata={})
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
        self.executor = {}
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
        body = dict(conversationId=T.session_id, trajectoryId=TRAJ, status=self.status, executorMetadata=self.executor,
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

    def queue(self, data, files):
        # The small fields in this fixture all have one-byte lengths.
        def field(tag, value):
            return tag + bytes([len(value)]) + value

        user = field(b"\x9a\x01", data["clientMessageId"].encode())
        for item in data["items"]:
            user += field(b"\x1a", field(b"\x0a", item["text"].encode()))
        for raw in files:
            user += field(b"\x4a", field(b"\x12", raw))
        step = b"\x08\x0e" + field(b"\x9a\x01", user)
        entry = dict(id="q1", stepPayload=base64.b64encode(step).decode())
        self.update(pendingAgentMessagesUpdate=dict(totalLength=1, indices=[0], pendingAgentMessages=[entry]))

    def rpc(self, method, data):
        if method in WRITE:
            self.writes.append((method, data))
        if method == "GetAllCascadeTrajectories":
            summary = dict(trajectoryId=TRAJ, status=self.status, stepCount=len(self.steps),
                           executorMetadata=self.executor,
                           waitingSteps=[i for i, s in enumerate(self.steps) if s["status"] == agy._WAIT])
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
            if self.mode == "queue":
                self.queue(data, [base64.b64decode(m["inlineData"]) for m in data.get("media", [])])
                return {}
            media = [dict(m, intrinsicMetadata=dict(sha256=sha256(base64.b64decode(m["inlineData"])).hexdigest()))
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
            if self.mode == "next-turn":
                self.steps.append(dict(START, metadata=dict(META, executionId="summer")))
            else:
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

    async def test_stop_before_next_turn_without_idle(self):
        self.fake.status = RUN
        self.fake.mode = "next-turn"
        b = await self.attach()
        async with asyncio.timeout(3):
            await b.stop(b.turn)
        self.assertEqual((b.turn, b.state), ("summer", "working"))
        self.assertEqual(len(self.fake.writes), 1)

    async def test_stop_with_executionless_tail(self):
        self.fake.status = RUN
        self.fake.steps.append(TAIL)
        b = await self.attach()
        self.assertEqual(b.turn, "season")
        self.fake.steps[0] = dict(START, metadata=dict(META, executionId="summer"))
        with self.assertRaisesRegex(Reject, "not_running"):
            await b.stop(b.turn)
        self.assertFalse(self.fake.writes)
        self.fake.steps[0] = START
        await b.stop(b.turn)
        self.assertEqual(b.state, "idle")

    async def test_stop_checks_executor(self):
        self.fake.status = RUN
        self.fake.steps = [TAIL]
        self.fake.executor = dict(executionId="season")
        b = await self.attach()
        self.fake.executor = dict(executionId="summer")
        with self.assertRaisesRegex(Reject, "not_running"):
            await b.stop("season")
        self.assertFalse(self.fake.writes)
        self.fake.executor = dict(executionId="season")
        await b.stop("season")
        self.assertEqual(b.state, "idle")

    async def test_stop_when_a_step_arrives_between_reads(self):
        self.fake.status = RUN
        b = await self.attach()
        rpc = self.fake.rpc

        def moving(method, data):
            result = rpc(method, data)
            if method == "GetAllCascadeTrajectories" and not self.fake.reads:
                self.fake.steps.append(TAIL)
            return result

        with patch.object(self.fake, "rpc", moving):
            await b.stop(b.turn)
        self.assertEqual((self.fake.reads, len(self.fake.writes)), (2, 1))

    async def test_stop_rechecks_only_one_length_change_on_the_same_turn(self):
        self.fake.status = RUN
        b = await self.attach()
        rpc = self.fake.rpc

        def moving(method, data):
            result = rpc(method, data)
            if method == "GetAllCascadeTrajectories":
                self.fake.steps.append(step)
            return result

        with patch.object(self.fake, "rpc", moving):
            for step, reads in ((TAIL, 2), (dict(START, metadata=dict(META, executionId="summer")), 1)):
                self.fake.reads = 0
                with self.assertRaisesRegex(Reject, "not_running"):
                    await b.stop(b.turn)
                self.assertEqual(self.fake.reads, reads)
        self.assertFalse(self.fake.writes)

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

    async def test_file_fragments_describe_the_operation(self):
        for kind, arguments, expected in (
                ("overwrite", dict(Overwrite=True, Content="pear"), "@@ -0,0 +1,1 @@\n+pear\n"),
                ("append", dict(Append=True, Content="pear"), "@@ -0,0 +1,1 @@\n+pear\n"),
                ("replace", dict(Edits=[dict(Target="a", Replacement="A"), dict(Target="b", Replacement="B")]),
                 "@@ -1,1 +1,1 @@\n-a\n+A\n@@ -1,1 +1,1 @@\n-b\n+B\n")):
            with self.subTest(kind=kind):
                step = deepcopy(FILE)
                step["generic"]["args"] = dict(Path="fruit.txt", **arguments)
                if kind == "replace":
                    step["requestedInteraction"]["permission"]["resource"]["action"] = "edit_file"
                req = agy._request(step, 1, TRAJ, T.cwd)
                prompt = QuestionView(T.session_id, req).prompt
                self.assertEqual(prompt["diff"], expected)
                self.assertEqual(prompt.get("preview"), kind)

    async def test_typed_permission_answer_denies_with_the_same_words(self):
        b = await self.attach(COMMAND)
        await b.answer(next(iter(b.requests)), (Answer("1", text="OK"),))
        self.assertEqual(self.fake.writes[0][1]["interaction"]["permission"],
                         dict(allow=False, scope="PERMISSION_SCOPE_ONCE", userDenyInstruction="OK"))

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
        self.assertIs(self.link.backends.get(T.terminal_id), b)
        self.assertEqual(b.state, "working")
        self.assertFalse(self.fake.writes)

    async def test_send_after_approval_still_counted_as_waiting(self):
        completed = dict(request=COMMAND["requestedInteraction"], response=dict(permission={}))
        b = await self.attach(dict(COMMAND, completedInteractions=[completed]))
        self.assertEqual(b.state, "working")
        await b.send("pear", (), "nonce_41")
        self.assertGreaterEqual(self.fake.reads, 1)
        self.assertEqual(len(self.fake.writes), 1)

    async def test_waiting_step_catches_up_before_refusal(self):
        completed = dict(request=COMMAND["requestedInteraction"], response=dict(permission={}))
        closed = dict(COMMAND, completedInteractions=[completed])
        b = await self.attach(closed)
        with patch.object(b, "_steps", side_effect=[[], [closed]]) as steps:
            await b.send("pear", (), "nonce_54")
        self.assertEqual((steps.await_count, len(self.fake.writes)), (2, 1))

    async def test_catalogue_check_during_send_after_approval(self):
        completed = dict(request=COMMAND["requestedInteraction"], response=dict(permission={}))
        b = await self.attach(dict(COMMAND, completedInteractions=[completed]))
        self.link._wake.set()
        await until(lambda: b.doubt == 1)
        fresh = b._fresh

        async def during_send():
            summary = await fresh()
            self.link._wake.set()
            await until(lambda: not b.can or b.doubt == 0)
            return summary

        with patch.object(b, "_fresh", during_send):
            await b.send("pear", (), "nonce_55")
        self.assertIs(self.link.backends[T.terminal_id], b)
        self.assertEqual(len(self.fake.writes), 1)

    async def test_all_waiting_steps_must_be_closed(self):
        completed = dict(request=COMMAND["requestedInteraction"], response=dict(permission={}))
        closed = dict(COMMAND, completedInteractions=[completed])
        b = await self.attach(closed)
        # The catalogue can see another question before the stream does.
        for other in (ASK, dict(ASK, requestedInteraction=dict(other={})), dict(ASK, completedInteractions=[completed])):
            self.fake.steps = [START, closed, other]
            with self.assertRaisesRegex(Reject, "prompt_pending"):
                await b.send("pear", (), "nonce_42")
        with patch.object(b, "_steps", return_value=[closed]), self.assertRaisesRegex(Reject, "prompt_pending"):
            await b.send("pear", (), "nonce_42")
        self.assertFalse(self.fake.writes)

    async def test_waiting_step_shapes(self):
        def write(**flags):
            return dict(FILE, generic=dict(args=dict(FILE["generic"]["args"], **flags)))

        def edit(**changes):
            return dict(FILE, generic=dict(args=dict(Path="fruit.txt", **changes)),
                        requestedInteraction=dict(permission=dict(resource=dict(action="edit_file", target="fruit.txt"))))

        def other(kind):
            return dict(COMMAND, requestedInteraction={kind: {}})

        first = dict(Target="apple", Replacement="pear")
        second = dict(Target="nut", Replacement="seed")
        completed = dict(request=COMMAND["requestedInteraction"], response=dict(permission={}))
        file_buttons = ("once", "deny")
        cases = [
            ("command", COMMAND, ("once", "conversation", "global", "deny")),
            ("choice", ASK, ("x", "y")),
            ("create", FILE, file_buttons),
            ("overwrite", write(Overwrite=True), file_buttons),
            ("append", write(Append=True), file_buttons),
            ("edit", edit(**first), file_buttons),
            ("several", edit(Edits=[first, second]), file_buttons),
            ("completed", dict(COMMAND, completedInteractions=[completed]), ()),
            ("MCP", other("mcp"), None),
            ("browser", dict(COMMAND, requestedInteraction=dict(permission=dict(
                resource=dict(action="browser", target="local")))), None),
            ("plan", other("planReview"), None),
            ("file permission", other("filePermission"), None),
            ("unknown", other("other"), None),
            ("bad edit", edit(Edits=[first, {}]), None),
            ("other path", edit(Edits=[first, dict(second, Path="seed.txt")]), None),
            ("ambiguous", write(Append=True, Overwrite=True), None),
            ("choice after permission", dict(ASK, completedInteractions=[completed]), ("x", "y")),
        ]
        b = await self.attach()
        stream = self.fake.stream
        worker = SimpleNamespace(feeds=SimpleNamespace(refresh=asyncio.Event()), engines=SimpleNamespace(waiting={}))
        inbox = SimpleNamespace(invalidate=lambda _, **kw: None, request_screen=lambda _: None, states={},
                                worker=worker, changed=asyncio.Event())
        session = Session(inbox, dict(terminal_id=T.terminal_id, kind="agy"))
        self.fake.status = RUN
        for i, (name, step, buttons) in enumerate(cases):
            with self.subTest(name):
                nonce = f"shape_{i:02}"
                self.fake.steps = [dict(START, userInput=dict(clientMessageId=nonce)), step]
                self.fake.update()
                await until(lambda: nonce in b.echoes or not b.can)
                self.assertIs(self.link.backends.get(T.terminal_id), b)
                self.assertIs(self.fake.stream, stream)
                self.assertTrue({"turn", "stop", "send", "queue", "requests"} <= b.can)
                self.assertEqual(b.state, "working" if buttons == () else "needs_you")
                session.bind(b)
                self.assertEqual(session.unshown, buttons is None)
                self.assertEqual(session.pending, bool(buttons))
                if not buttons:
                    self.assertFalse(b.requests)
                    continue
                q = session.view.request.questions[0]
                self.assertEqual(tuple(o.id for o in q.options), buttons)
                if name in ("overwrite", "append"):
                    self.assertIn(name, q.title.lower())
                    self.assertIn("+pear", q.diff)
                if name == "several":
                    self.assertIn("-apple\n+pear\n", q.diff)
                    self.assertIn("-nut\n+seed\n", q.diff)
        self.assertFalse(self.fake.writes)

    async def test_screen_question_survives_another_answer(self):
        self.fake.steps.append(dict(ASK, requestedInteraction=dict(other={})))
        b = await self.attach(COMMAND)
        await b.answer(next(iter(b.requests)), (Answer("1", ("once",)),))
        self.assertEqual((b.state, b.requests), ("needs_you", {}))
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await b.send("pear", (), "nonce_35")
        self.fake.steps[1] = TAIL
        self.fake.update()
        await until(lambda: b.state == "working")
        await b.send("pear", (), "nonce_35")
        self.assertEqual(len(self.fake.writes), 2)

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
        await b.send("peach", (), "nonce_21")
        with self.assertRaises((Reject, Uncertain)):
            await b.send("peach", (), "nonce_21")
        self.assertEqual(len(self.fake.writes), 1)

    async def test_queue_disappears_before_reply(self):
        self.fake.status, self.fake.mode = RUN, "queue"
        b = await self.attach()
        rpc = agy._rpc

        async def reply(server, method, data, before_write=None):
            result = await rpc(server, method, data, before_write)
            if method == "SendUserCascadeMessage":
                await until(lambda: b.queued)
                self.fake.update(pendingAgentMessagesUpdate={})
                await until(lambda: not b.queued)
            return result

        files = (self.upload("fruit.png", b"image"),)
        with patch.object(agy, "_rpc", reply):
            await b.send("fruit", files, "nonce_43")
        self.assertEqual(len(self.fake.writes), 1)
        self.assertFalse(self.fake.reads)

    async def test_echo_disappears_before_lost_reply(self):
        b = await self.attach()
        rpc = agy._rpc

        async def reply(server, method, data, before_write=None):
            result = await rpc(server, method, data, before_write)
            if method == "SendUserCascadeMessage":
                await until(lambda: "nonce_44" in b.echoes)
                self.fake.steps[-1] = TAIL
                self.fake.update()
                await until(lambda: "nonce_44" not in b.echoes)
                raise ConnectionError()
            return result

        with patch.object(agy, "_rpc", reply):
            await b.send("fruit", (), "nonce_44")
        self.assertEqual(len(self.fake.writes), 1)

    async def test_last_tail_after_confirmation_deadline(self):
        b = await self.attach()
        self.fake.mode = "no-confirm"

        async def late(predicate):
            step = dict(START, userInput=dict(clientMessageId="nonce_45"))
            asyncio.get_running_loop().call_later(.1, self.fake.steps.extend, [TAIL, step, TAIL])
            raise TimeoutError()

        with patch.object(b, "_until", late):
            await b.send("fruit", (), "nonce_45")
        self.assertEqual((self.fake.reads, len(self.fake.writes)), (1, 1))

    async def test_last_tail_after_detach(self):
        b = await self.attach()
        self.fake.mode = "no-confirm"

        async def detach(predicate):
            self.link.update({})
            self.fake.steps.append(dict(START, userInput=dict(clientMessageId="nonce_46")))
            b._guard()

        with patch.object(b, "_until", detach):
            await b.send("fruit", (), "nonce_46")
        self.assertEqual((self.fake.reads, len(self.fake.writes)), (1, 1))

    async def test_last_tail_checks_the_trajectory_without_a_stream(self):
        b = await self.attach()
        self.fake.mode = "no-confirm"
        rpc = self.fake.rpc

        def moved(method, data):
            result = rpc(method, data)
            if method == "GetCascadeTrajectorySteps":
                result["trajectoryId"] = "other"
            return result

        async def late(predicate):
            self.fake.steps.append(dict(START, userInput=dict(clientMessageId="nonce_52")))
            raise TimeoutError()

        with patch.object(self.fake, "rpc", moved), patch.object(b, "_until", late), self.assertRaises(Uncertain):
            await b.send("fruit", (), "nonce_52")
        self.assertEqual((self.fake.reads, len(self.fake.writes)), (1, 1))

    async def test_last_tail_with_explicit_source_during_catalogue_loss(self):
        b = await self.attach()
        self.fake.mode = "no-confirm"
        info = dict(trajectoryId=TRAJ, cascadeId=T.session_id, stepIndex=1)

        async def lost(predicate):
            self.link.update({})
            self.fake.sessions.clear()
            self.fake.steps.append(dict(START, metadata=dict(META, sourceTrajectoryStepInfo=info),
                                        userInput=dict(clientMessageId="nonce_53")))
            raise ConnectionError()

        with patch.object(b, "_until", lost):
            await b.send("fruit", (), "nonce_53")
        self.assertEqual((self.fake.reads, len(self.fake.writes)), (1, 1))

    async def test_lost_reply_without_matching_proof_never_retries(self):
        b = await self.attach()
        self.fake.mode = "no-confirm"
        rpc = agy._rpc

        async def lost(server, method, data, before_write=None):
            result = await rpc(server, method, data, before_write)
            if method == "SendUserCascadeMessage":
                self.fake.steps.append(dict(START, metadata=meta, userInput=dict(clientMessageId=data["clientMessageId"])))
                raise ConnectionError()
            return result

        info = dict(trajectoryId="other", cascadeId=T.session_id, stepIndex=1)
        with patch.object(agy, "_rpc", lost):
            for i, meta in enumerate((dict(META, sourceTrajectoryStepInfo=info), {}, META)):
                nonce = f"absent_{i}"
                files = (self.upload("fruit.png", b"image"),) if meta == META else ()
                with self.assertRaises(Uncertain):
                    await b.send("fruit", files, nonce)
                with self.assertRaises(Uncertain):
                    await b.send("fruit", files, nonce)
                self.assertEqual((self.fake.reads, len(self.fake.writes)), (i+1, i+1))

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

    async def refused_at_write(self, b, operation, code):
        shown = b._shown
        looks = 0

        def last_look():
            nonlocal looks
            shown()
            looks += 1

        def guard():
            if looks == 2:
                raise Reject(code)

        with before_write.set(guard), patch.object(b, "_shown", last_look), self.assertRaisesRegex(Reject, code):
            await operation
        self.assertFalse(self.fake.writes or self.link._issued)

    async def test_stop_offline_at_write(self):
        self.fake.status = RUN
        b = await self.attach()
        await self.refused_at_write(b, b.stop(b.turn), "offline")

    async def test_answer_offline_at_write(self):
        b = await self.attach(COMMAND)
        operation = b.answer(next(iter(b.requests)), (Answer("1", ("once",)),))
        await self.refused_at_write(b, operation, "prompt_changed")

    async def test_send_expired_at_write(self):
        b = await self.attach()
        await self.refused_at_write(b, b.send("fruit", (), "nonce_47"), "expired")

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
        original = agy._connections

        def incomplete(pid):
            return {address for address in original(pid) if "->" not in address}

        with patch.object(agy, "_connections", incomplete), self.assertRaises(Reject):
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
        self.assertFalse(self.link.backends)
        self.fake.mode = ""
        self.fake.steps += [dict(ASK, requestedInteraction=dict(filePermission={}))]
        self.link._wake.set()
        await until(lambda: self.link.backends)
        b = self.link.backends[T.terminal_id]
        self.assertEqual((b.state, b.requests), ("needs_you", {}))
        self.assertFalse(self.link.unavailable)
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

    async def test_silent_running_stream(self):
        self.fake.status = RUN
        b = await self.attach()
        # One look at a time. On a busy Mac two could follow each other
        # before this test sees the first doubt.
        looks, find = asyncio.Semaphore(0), self.link._find

        async def one(target):
            await looks.acquire()
            return await find(target)

        self.enterContext(patch.object(self.link, "_find", one))
        for steps, state in (([START, TAIL], "working"), ([START, ASK], "needs_you"),
                             ([START, TAIL], "working")):
            self.fake.steps = steps
            looks.release()
            self.link._wake.set()
            await until(lambda: b.doubt == 1)
            self.assertIs(self.link.backends.get(T.terminal_id), b)
            looks.release()
            self.link._wake.set()
            await until(lambda: self.link.backends and self.link.backends[T.terminal_id] is not b)
            b = self.link.backends[T.terminal_id]
            self.assertEqual((b.state, bool(b.requests)), (state, state == "needs_you"))

    async def test_finished_watcher_and_new_target(self):
        b = await self.attach()
        watcher = self.link._watchers[T.terminal_id][1]
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        self.link._wake.set()
        await until(lambda: self.link.backends and self.link.backends[T.terminal_id] is not b)
        self.link._pause[T.terminal_id] = (6, agy.time.monotonic() + 8)
        self.held = {"plum": 8}
        self.link.follow()
        self.assertFalse(self.link._pause)

    async def test_no_stream_polling(self):
        self.fake.mode = "poll"
        b = await self.attach(ASK)
        self.assertNotIn("queue", b.can)
        self.assertTrue({"send", "files"}.isdisjoint(b.can))
        self.fake.settle({})
        await until(lambda: not b.requests)
        self.link.update({})
        self.assertFalse(self.link.backends)

    async def test_no_stream_turn_started_before_send(self):
        self.fake.mode = "poll"
        b = await self.attach()
        self.assertTrue({"send", "files"} <= b.can)
        self.fake.status = RUN
        with self.assertRaisesRegex(Reject, "unavailable"):
            await b.send("pear", (), "nonce_36")
        self.assertFalse(self.fake.writes)

    async def test_polling_send_waits_for_idle(self):
        self.fake.mode, self.fake.status = "poll", RUN
        b = await self.attach()
        # A turn can take minutes. New messages go to the terminal meanwhile,
        # only one that is already here waits for its end.
        self.assertFalse(getattr(b, "soon", ()))
        self.assertTrue({"send", "files", "queue"}.isdisjoint(b.can))
        files = (self.upload("fruit.png", b"image"),)
        async with asyncio.TaskGroup() as group:
            send = group.create_task(b.send("pear", files, "nonce_48"))
            await asyncio.sleep(.1)
            self.assertFalse(send.done() or self.fake.writes)
            self.fake.status = IDLE
            await until(lambda: self.fake.writes)
            self.assertNotIn("deliveryStrategy", self.fake.writes[0][1])
            await send
        self.assertEqual(len(self.fake.writes), 1)
        self.link.update({})

    async def test_catalogue_turn_ends_before_next_poll(self):
        self.fake.mode = "poll"
        b = await self.attach()
        self.fake.status = RUN
        rpc = self.fake.rpc

        def ending(method, data):
            result = rpc(method, data)
            if method == "GetAllCascadeTrajectories":
                self.fake.status = IDLE
            return result

        with patch.object(self.fake, "rpc", ending):
            await b.send("pear", (), "nonce_49")
        self.assertEqual(len(self.fake.writes), 1)

    async def test_polling_ability_lost_just_before_write(self):
        self.fake.mode = "poll"
        b = await self.attach()
        rpc = agy._rpc
        attempts = 0

        def poll(status):
            b.apply(dict(conversationId=T.session_id, trajectoryId=TRAJ, status=status), False)

        async def race(server, method, data, before_write=None):
            nonlocal attempts
            if method == "SendUserCascadeMessage":
                attempts += 1
                if attempts == 1:
                    poll(RUN)
                    try:
                        return await rpc(server, method, data, before_write)
                    finally:
                        # The wait must be outside the connection that refused.
                        poll(IDLE)
            return await rpc(server, method, data, before_write)

        with patch.object(agy, "_rpc", race):
            await b.send("pear", (), "nonce_50")
        self.assertEqual((attempts, len(self.fake.writes)), (2, 1))

    def upload(self, name, raw):
        day = self.root / "link-files" / "2026-10-01"
        day.parent.mkdir(mode=0o700, exist_ok=True)
        day.mkdir(mode=0o700, exist_ok=True)
        f = day / name
        f.write_bytes(raw)
        f.chmod(0o600)
        return str(f)

    async def test_queued_media(self):
        self.fake.status = RUN
        self.fake.mode = "queue"
        b = await self.attach()
        files = (self.upload("fruit.png", b"image"), self.upload("note.txt", b"pear"))
        async with asyncio.timeout(3):
            await b.send("fruit", files, "nonce_37")
        self.assertEqual(b.queued, (agy.Queued("q1", "fruit", "nonce_37"),))
        self.assertNotIn("nonce_37", b.echoes)
        self.assertEqual(len(self.fake.writes), 1)

    async def queued_send(self, nonce="queue_01"):
        self.fake.status, self.fake.mode = RUN, "queue"
        b = await self.attach()
        await b.send("pear", (), nonce)
        self.assertEqual(b.queued[0].nonce, nonce)
        return b

    async def test_dropped_after_mac_stop_then_late_echo(self):
        b = await self.queued_send()
        self.fake.steps += [TAIL, TAIL]
        with patch.object(b, "_steps", wraps=b._steps) as steps:
            self.fake.update(pendingAgentMessagesUpdate={})
            await until(lambda: not b.queued)
            self.assertFalse(b.dropped or self.fake.reads)
            self.fake.status = IDLE
            self.fake.update()
            await until(lambda: b.state == "idle")
            self.assertFalse(b.dropped)
            self.changes.clear()
            await until(lambda: b.dropped)
            self.assertEqual(b.dropped, ("queue_01",))
            self.assertIn(T.terminal_id, self.changes)
            steps.assert_awaited_once_with(1)
        self.fake.steps.append(dict(START, userInput=dict(clientMessageId="queue_01")))
        self.fake.update()
        await until(lambda: "queue_01" in b.echoes)
        self.assertFalse(b.dropped)
        self.assertEqual(len(self.fake.writes), 1)

    async def test_dropped_after_phone_stop_and_queue_return(self):
        b = await self.queued_send()
        await b.stop(b.turn)
        self.assertTrue(b.queued)
        self.assertFalse(b.dropped)
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: b.dropped)
        self.assertEqual(b.dropped, ("queue_01",))
        self.fake.queue(self.fake.writes[0][1], [])
        await until(lambda: b.queued)
        self.assertFalse(b.dropped)
        self.assertEqual([method for method, _ in self.fake.writes], ["SendUserCascadeMessage", "CancelCascadeInvocation"])

    async def test_dropped_on_another_execution_without_idle(self):
        b = await self.queued_send()
        self.fake.steps.append(dict(TAIL, metadata=dict(executionId="summer")))
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: b.turn == "summer")
        await until(lambda: b.dropped)
        self.assertEqual((b.dropped, self.fake.reads), (("queue_01",), 1))

    async def test_execution_changes_before_queue_frame(self):
        b = await self.queued_send()
        self.fake.steps.append(dict(TAIL, metadata=dict(executionId="summer")))
        self.fake.update()
        await until(lambda: b.turn == "summer")
        self.assertTrue(b.queued)
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: not b.queued)
        await until(lambda: b.dropped)
        self.assertEqual(b.dropped, ("queue_01",))

    async def test_dropped_reproved_on_reconnect(self):
        b = await self.queued_send()
        self.fake.status = IDLE
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: b.dropped)
        self.fake.stream.close()
        await until(lambda: not b.can)
        self.assertFalse(b.dropped)
        await until(lambda: self.link.backends)
        again = self.link.backends[T.terminal_id]
        await until(lambda: again.dropped)
        self.assertEqual((again.dropped, self.fake.reads), (("queue_01",), 2))
        self.fake.steps.append(dict(START, userInput=dict(clientMessageId="queue_01")))
        self.fake.stream.close()
        await until(lambda: not again.can)
        await until(lambda: self.link.backends)
        current = self.link.backends[T.terminal_id]
        self.assertIn("queue_01", current.echoes)
        self.assertFalse(current.dropped)
        self.assertEqual(len(self.fake.writes), 1)

    async def test_queue_first_seen_after_a_lost_reply(self):
        self.fake.status, self.fake.mode = RUN, "no-confirm"
        b = await self.attach()
        with patch.object(b, "_until", side_effect=ConnectionError), self.assertRaises(Uncertain):
            await b.send("pear", (), "queue_01")
        self.fake.queue(self.fake.writes[0][1], [])
        await until(lambda: b.queued)
        self.fake.status = IDLE
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: b.dropped)
        self.assertEqual(b.dropped, ("queue_01",))
        self.assertEqual(len(self.fake.writes), 1)

    async def test_mismatched_queue_is_not_a_receipt(self):
        self.fake.status, self.fake.mode = RUN, "no-confirm"
        b = await self.attach()
        with patch.object(b, "_until", side_effect=ConnectionError), self.assertRaises(Uncertain):
            await b.send("pear", (), "queue_01")
        self.fake.queue(dict(self.fake.writes[0][1], items=[dict(text="apple")]), [])
        await until(lambda: b.queued)
        self.fake.status = IDLE
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: not b.queued)
        await asyncio.sleep(.5)
        self.assertFalse(b.dropped)
        self.assertEqual(self.fake.reads, 1)  # just the lost reply's confirmation

    async def test_no_drop_when_reconnect_cannot_see_queue(self):
        b = await self.queued_send()
        self.fake.status, self.fake.mode = IDLE, "poll"
        self.fake.stream.close()
        await until(lambda: not b.can)
        await until(lambda: self.link.backends)
        current = self.link.backends[T.terminal_id]
        self.assertNotIn("queue", current.can)
        await asyncio.sleep(.5)
        self.assertFalse(current.dropped or self.fake.reads)

    async def test_reconnected_tail_must_cover_each_send(self):
        b = await self.queued_send()
        self.fake.steps.append(TAIL)
        await b.send("pear", (), "queue_02")
        self.fake.steps = [START]
        self.fake.status = IDLE
        self.fake.stream.close()
        await until(lambda: not b.can)
        await until(lambda: self.link.backends)
        current = self.link.backends[T.terminal_id]
        await asyncio.sleep(.5)
        self.assertNotIn("queue_02", current.dropped)

    async def test_drop_does_not_follow_a_different_trajectory(self):
        b = await self.queued_send()
        self.fake.status = IDLE
        with patch.object(sys.modules[__name__], "TRAJ", "other"):
            self.fake.stream.close()
            await until(lambda: not b.can)
            await until(lambda: self.link.backends)
            current = self.link.backends[T.terminal_id]
            self.assertEqual(current.trajectory, "other")
            await asyncio.sleep(.5)
            self.assertFalse(current.dropped or self.fake.reads)

    async def test_no_drop_when_only_tail_has_the_user_step(self):
        b = await self.queued_send()
        self.fake.status = IDLE
        self.fake.update(pendingAgentMessagesUpdate={})
        self.fake.steps += [TAIL, dict(START, userInput=dict(clientMessageId="queue_01")), TAIL]
        await until(lambda: self.fake.reads)
        await asyncio.sleep(.1)
        self.assertFalse(b.dropped or "queue_01" in b.echoes)
        self.assertEqual(self.fake.reads, 1)

    async def test_no_drop_for_incomplete_tail_and_no_polling(self):
        b = await self.queued_send()
        self.fake.steps.append(TAIL)
        self.fake.status = IDLE
        with patch.object(b, "_steps", return_value=[]) as steps:
            self.fake.update(pendingAgentMessagesUpdate={})
            await until(lambda: steps.await_count)
            self.fake.update()
            self.fake.steps.append(TAIL)
            self.fake.update()
            await asyncio.sleep(.5)
            steps.assert_awaited_once_with(1)
        self.assertFalse(b.dropped)

    async def test_no_drop_for_foreign_queue_or_during_grace(self):
        self.fake.status = RUN
        b = await self.attach()
        self.fake.queue(dict(clientMessageId="foreign_1", items=[]), [])
        await until(lambda: b.queued)
        self.fake.mode = "queue"
        await b.send("pear", (), "queue_01")
        self.fake.status = IDLE
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: not b.queued)
        self.fake.steps.append(dict(START, userInput=dict(clientMessageId="queue_01")))
        self.fake.update()
        await until(lambda: "queue_01" in b.echoes)
        await asyncio.sleep(.5)
        self.assertFalse(b.dropped or self.fake.reads)

    async def test_queue_returns_during_drop_read(self):
        b = await self.queued_send()
        self.fake.status = IDLE

        async def during(index):
            self.fake.queue(self.fake.writes[0][1], [])
            await until(lambda: b.queued)
            return []

        with patch.object(b, "_steps", during):
            self.fake.update(pendingAgentMessagesUpdate={})
            await until(lambda: not b.queued)
            await until(lambda: b.queued)
            await asyncio.sleep(.1)
        self.assertFalse(b.dropped)

    async def test_dropped_is_bounded_and_newest_last(self):
        self.fake.status, self.fake.mode = RUN, "queue"
        b = await self.attach()
        nonces = [f"queued_{i:02}" for i in range(66)]
        for nonce in nonces:
            await b.send("pear", (), nonce)
        self.fake.status = IDLE
        self.fake.update(pendingAgentMessagesUpdate={})
        await until(lambda: b.dropped)
        self.assertEqual(b.dropped, tuple(nonces[-64:]))
        self.assertEqual((self.fake.reads, len(self.fake.writes)), (1, len(nonces)))

    async def test_queued_media_needs_matching_hashes(self):
        self.fake.status = RUN
        self.fake.mode = "no-confirm"
        b = await self.attach()
        files = (self.upload("fruit.png", b"image"), self.upload("note.txt", b"pear"))
        async with asyncio.TaskGroup() as group:
            send = group.create_task(b.send("fruit", files, "nonce_38"))
            await until(lambda: self.fake.writes)
            data = self.fake.writes[0][1]
            self.fake.queue(data, [b"pear", b"image"])
            await until(lambda: b.queued)
            self.assertFalse(send.done())
            self.fake.queue(data, [b"image", b"pear"])
            async with asyncio.timeout(3):
                await send
        self.assertEqual(len(self.fake.writes), 1)

    def inline_route(self):
        worker = SimpleNamespace(feeds=SimpleNamespace(summary=lambda _: {}, refresh=asyncio.Event()),
                                 engines=SimpleNamespace(waiting={}), crews=SimpleNamespace(counts=lambda _: None),
                                 files=SimpleNamespace(device="phone"), phone=True, stop=asyncio.Event())
        inbox = Inbox(worker)
        inbox.live.set()
        pane = dict(terminal_id=T.terminal_id, pane_id="p", kind="agy", unsupported=False,
                    project="/orchard", user_title="Fruit", agent_status="idle", launch_pending=False, completion_seq=None)
        session = inbox.sessions.for_pane(pane)
        return worker, inbox, pane, session

    async def test_polling_advertises_the_limit_after_the_turn(self):
        self.fake.mode, self.fake.status = "poll", RUN
        backend = await self.attach()
        worker, inbox, pane, session = self.inline_route()
        session.bind(backend)
        card = inbox.published_card(T.terminal_id, pane, False)
        self.assertNotIn("inlineLimit", card)
        self.assertEqual(card.get("inlineLimitAfterTurn"), 64 << 20)
        self.assertNotIn("inlineLimitAfterTurn", inbox.published_card(T.terminal_id, pane, True))
        worker.files.device = None
        self.assertNotIn("inlineLimitAfterTurn", inbox.card(T.terminal_id, pane))
        worker.files.device = "phone"
        self.fake.status = IDLE
        await until(lambda: "files" in backend.can)
        session.bind(backend)
        card = inbox.published_card(T.terminal_id, pane, False)
        self.assertEqual(card.get("inlineLimit"), 64 << 20)
        self.assertNotIn("inlineLimitAfterTurn", card)
        session.bind(None)
        self.assertNotIn("inlineLimitAfterTurn", inbox.published_card(T.terminal_id, pane, False))

    async def test_inline_limit_only_on_a_live_file_route(self):
        backend = await self.attach()
        worker, inbox, pane, session = self.inline_route()
        self.assertNotIn("inlineLimit", inbox.published_card(T.terminal_id, pane, False))
        session.bind(backend)
        self.assertEqual(inbox.published_card(T.terminal_id, pane, False).get("inlineLimit"), 64 << 20)
        self.assertNotIn("inlineLimit", inbox.published_card(T.terminal_id, pane, True))
        worker.files.device = None
        self.assertNotIn("inlineLimit", inbox.card(T.terminal_id, pane))
        worker.files.device = "phone"
        session.bind(None)
        self.assertNotIn("inlineLimit", inbox.published_card(T.terminal_id, pane, False))

    async def test_media_too_large_for_stream(self):
        b = await self.attach()
        # The base64 alone, then the full encoded message including its envelope.
        for size in (1600, 1500):
            files = (self.upload("fruit.png", b"x" * size), self.upload("note.txt", b"y" * size))
            with patch.object(agy, "_MAX", 4096), self.assertRaisesRegex(Reject, "full"):
                await b.send("fruit", files, "nonce_39")
        self.assertFalse(self.fake.writes)
        self.assertIn("queue", b.can)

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

    async def test_empty_first_media_read(self):
        b = await self.attach()
        rpc = self.fake.rpc

        def lag(method, data):
            result = rpc(method, data)
            if method == "GetCascadeTrajectorySteps" and self.fake.reads == 1:
                return {}
            if method == "GetCascadeTrajectorySteps" and self.fake.reads == 2:
                return dict(steps=[dict(START, userInput=dict(clientMessageId="nonce_51", media=[]))])
            if method == "GetCascadeTrajectorySteps" and self.fake.reads == 3:
                return dict(steps=[dict(START, userInput=dict(clientMessageId="nonce_51", media=[{}]))])
            return result

        files = (self.upload("fruit.png", b"image"),)
        with patch.object(self.fake, "rpc", lag):
            await b.send("fruit", files, "nonce_51")
        self.assertEqual((self.fake.reads, len(self.fake.writes)), (4, 1))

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
        self.assertFalse(self.link.shown)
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

    async def test_two_locks_are_looked_at_again_at_once(self):
        await self.attach()
        tid, held = T.terminal_id, {T.session_id: 9, "plum": 10}
        with patch.object(agy, "_held", lambda *_: held):
            look = self.link.look(tid)
            self.link.follow()
            self.assertFalse(self.link.shown or look())
            held = {"plum": 10}
            self.assertEqual(look(), "plum")  # not after the second its cache lasts
        self.assertIsNone(self.link.look("term_gone"))

    async def test_a_list_behind_a_moving_stream_is_no_doubt(self):
        self.fake.status = RUN
        b = await self.attach()
        found = self.link._find
        async def late(target):
            (server, summary), = await found(target)
            return [(server, summary | dict(stepCount=b._size - 1))]
        with patch.object(self.link, "_find", late):
            for size in (2, 3, 4):
                b._size = size
                self.link._wake.set()
                await until(lambda: b.stands and b.stands[0] == size)
                self.assertEqual(b.doubt, 1)
            self.assertIs(self.link.backends.get(T.terminal_id), b)

    async def test_second_lock_just_before_write(self):
        b = await self.attach()
        held = iter([{T.session_id: 9}])
        path = os.fsencode(f"{self.link._presence}/{T.session_id}.lock")
        with patch.object(agy, "_path", lambda *_: path), \
                patch.object(agy, "_held", lambda *_: next(held, {T.session_id: 9, "plum": 10})):
            with self.assertRaisesRegex(Reject, "changed"):
                await b.send("pear", (), "nonce_33")
        self.assertFalse(self.fake.writes or b.can or self.link.shown)

    async def test_a_late_frame_does_not_reopen_a_question(self):
        b = await self.attach(ASK)
        request, = b.requests.values()
        b._retire(request)
        self.assertFalse(b.requests)
        self.fake.update(delta=dict(totalLength=2, indices=[1], steps=[ASK]), status=RUN)
        await asyncio.sleep(.05)
        self.assertFalse(b.requests)

    async def test_only_the_server_of_its_own_process(self):
        other = replace(T, terminal_id="term_b", pane_id="w4:p6", pid=os.getppid())
        self.assertFalse(await self.link._find(other))
        self.assertEqual(len(await self.link._find(T)), 1)


class Retry(unittest.TestCase):
    def test_three_thousand_failures(self):
        asyncio.run(self.recovery())

    async def recovery(self):
        link = agy.AgyLink(lambda _: None, directory=HERE)
        now = 0
        attempts = []

        async def find(target):
            return [(1, dict(trajectoryId=TRAJ, stepCount=1, status=RUN, waitingSteps=False))]

        async def updates(server, sid):
            attempts.append(now)
            if len(attempts) <= 3000:
                raise ConnectionError()
            delta = dict(steps=[START], indices=[0], totalLength=1)
            yield dict(conversationId=sid, trajectoryId=TRAJ, status=RUN, mainTrajectoryUpdate=dict(stepsUpdate=delta))
            await asyncio.Event().wait()

        async def wait_for(wake, seconds):
            nonlocal now
            # Let the newly scheduled watcher run before advancing the clock.
            await asyncio.sleep(0)
            if link._wake.is_set():
                return await wake
            wake.close()
            if watch := link._watchers.get(T.terminal_id):
                if watch[1].done():
                    watch[1].result()
                self.assertIn(T.terminal_id, link.backends)
                raise asyncio.CancelledError()
            now += seconds
            raise TimeoutError()

        link._find = find
        link._follow({T.terminal_id: T})
        try:
            with patch.object(agy, "time", SimpleNamespace(monotonic=lambda: now)), \
                    patch.object(agy, "_updates", updates), patch.object(asyncio, "wait_for", wait_for), \
                    self.assertRaises(asyncio.CancelledError):
                await link._monitor()
            self.assertEqual(len(attempts), 3001)
            self.assertTrue(all(0 < b-a <= 8 for a, b in zip(attempts, attempts[1:])))
            # Only one that has worked for a while starts from the beginning.
            self.assertLessEqual(link._pause[T.terminal_id][0], 3010)
        finally:
            await link.__aexit__()


class Locks(unittest.TestCase):
    def test_sockets_as_lsof_writes_them(self):
        with socket.create_server(("127.0.0.1", 0)) as server, socket.create_connection(server.getsockname()) as client:
            peer, _ = server.accept()
            with peer:
                port, far = server.getsockname()[1], client.getsockname()[1]
                found = agy._connections(os.getpid())
                self.assertLessEqual({f"127.0.0.1:{port}", f"127.0.0.1:{port}->127.0.0.1:{far}",
                                      f"127.0.0.1:{far}->127.0.0.1:{port}"}, found)
                self.assertEqual(found, {a for p, _, a in agy._lsof("-a", "-p", str(os.getpid()), "-i4TCP")
                                         if p == os.getpid()})
        self.assertFalse(agy._connections(99999999) or agy._name(99999999))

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
