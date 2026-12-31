"""A private fake Codex app-server, including a competing terminal. Invented data only."""
import asyncio
import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_server as cx
from backend import ABILITIES, Answer, Option, Queued, Target, Uncertain, before_write
from wire import Reject

SID = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
TARGET = Target("term_one", "pane1", "codex", cwd="/garden", title="Orchard | garden",
                session_id=SID, group=25, pid=25, started_at=100)
SECOND = replace(TARGET, terminal_id="term_two", pane_id="pane2", session_id=OTHER, group=26,
                 title="Tool shed | garden")
TURN = dict(id="spring", status="inProgress", items=[])
ACTIVE = dict(type="active", activeFlags=[])
WAITING = dict(type="active", activeFlags=["waitingOnApproval"])
COMMAND = dict(command="printf plum", cwd="/garden", availableDecisions=["accept", "cancel"])
YES = Option("accept", "Yes, proceed", "accept", "y")
STOP = Option("cancel", "No, and tell Codex what to do differently", "reject", "esc")
ASYNC_ITEM = dict(id="call_a", type="agentMessage", delivery="async", completedAtMs=110000,
                  questions=[dict(title="Fruit?", options=["Apple", "Pear"]), dict(title="How many?")])


def thread(sid=SID, **changes):
    return {**dict(id=sid, status=dict(type="idle"), source="cli", threadSource="user",
                   path="rollout", createdAt=102, cwd="/garden", name="Orchard", preview="Pick pears"), **changes}


def event(method, sid=SID, **p):
    return dict(method=method, params=dict(threadId=sid, **p))


def request(method=cx.COMMAND, number=8, sid=SID, **p):
    return dict(event(method, sid, turnId="spring", itemId="flower", **p), id=number)


def not_steerable(kind):
    message = f"cannot steer a {kind} turn"
    return dict(code=-32600, message=message,
                data=dict(message=message, codexErrorInfo=dict(activeTurnNotSteerable=dict(turnKind=kind))))


def schema():
    """Small invented bundle with nested, shared and cyclic local references."""
    def ref(name):
        return {"$ref": "#/definitions/" + name}

    types = {"Leaf": {"type": "string", "description": "A label."},
             "Node": {"properties": {"description": ref("v2/Leaf"), "next": ref("v2/Node")}},
             "Unused": {"type": "boolean"}}
    defs = {"v2": types, "JSONRPCMessage": {"type": "object"}}
    for kind, methods in [("ClientRequest", cx.CALLS), ("ServerRequest", cx.REQUESTS),
                          ("ClientNotification", {"initialized"}),
                          ("ServerNotification", cx.EVENTS | {"thread/started"})]:
        cases = []
        for method in sorted(methods | {"unused"}):
            key = method.replace("/", "_")
            props = {"method": {"enum": [method]}, "params": ref("v2/" + key + "Params")}
            cases.append({"properties": props})
            types[key + "Params"] = {"type": "object"}
            if kind.endswith("Request"):
                types[key + "Response"] = {"properties": {"item": ref("v2/Node")}}
        defs[kind] = {"oneOf": cases}
    return {"definitions": defs}


class Schema(unittest.TestCase):
    def test_digest_selects_only_used_methods_and_their_reference_graph(self):
        original = schema()
        digest = cx._schema_digest(original)
        defs = original["definitions"]
        defs["v2"]["Leaf"]["description"] = "New documentation."
        defs["v2"]["Unused"]["type"] = "array"
        defs["v2"]["unusedResponse"].clear()
        defs["ClientRequest"]["oneOf"].reverse()
        defs["v2"] = dict(reversed(list(defs["v2"].items())))
        self.assertEqual(cx._schema_digest(original), digest)
        for name in ("Leaf", "Node", "turn_steerResponse", "turn_startParams", "thread_queue_addResponse",
                     "thread_queue_deleteParams", "thread_queue_deleteResponse",
                     "item_completedParams", "thread_name_updatedParams",
                     "item_permissions_requestApprovalResponse", "JSONRPCMessage"):
            changed = schema()
            root = changed["definitions"]
            (root if name in root else root["v2"])[name]["optional"] = True
            self.assertNotEqual(cx._schema_digest(changed), digest, name)
        del defs["v2"]["Node"]["properties"]["description"]
        self.assertNotEqual(cx._schema_digest(original), digest)

    def test_missing_method_or_broken_reference_cannot_match(self):
        data = schema()
        del data["definitions"]["v2"]["Leaf"]
        with self.assertRaises(KeyError):
            cx._schema_digest(data)
        data = schema()
        data["definitions"]["ServerNotification"]["oneOf"].clear()
        with self.assertRaises(ValueError):
            cx._schema_digest(data)


def frame(data, opcode=1, final=True):
    size = len(data)
    head = (bytes([size]) if size < 126 else b"\x7e" + struct.pack("!H", size) if size < 65536
            else b"\x7f" + struct.pack("!Q", size))
    return bytes([opcode + 128 * final]) + head + data


async def read_frame(reader):
    flags, size = await reader.readexactly(2)
    assert flags & 128 and size & 128
    size &= 127
    if size >= 126:
        size = int.from_bytes(await reader.readexactly(2 if size == 126 else 8))
    key = await reader.readexactly(4)
    data = await reader.readexactly(size)
    return flags & 15, bytes(b ^ key[i % 4] for i, b in enumerate(data))


async def until(pred, timeout=3):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(.005)


class Fake:
    def __init__(self):
        self.connections = 0
        self.version = "0.180.0"
        self.threads = {SID: thread()}
        self.turns = {}
        self.queue = []
        self.queues = {}
        self.queue_seq = 0
        self.open = {}
        self.joined = {}
        self.seen = []
        self.replies = []
        self.writers = []
        self.failures = []
        self.pongs = []
        self.pings = 0
        self.heartbeat = True
        self.fault = {}
        self.no_resume = set()
        self.bad_accept = False
        self.replay_first = False

    def _queue(self, sid):
        if sid == SID and SID not in self.queues:
            return self.queue
        return self.queues.setdefault(sid, [])

    def calls(self, method):
        return [m["params"] for m in self.seen if m.get("method") == method]

    def raw(self, data):
        self.writers[-1].write(data)

    def emit(self, message, writer=None):
        data = frame(json.dumps(message).encode())
        for w in [writer] if writer else self.writers:
            if not w.is_closing():
                w.write(data)

    def ask(self, message):
        self.open[message["id"]] = message
        self.emit(message)

    def resolve(self, key):
        old = self.open.pop(key, None)
        if old:
            p = old["params"]
            self.emit(event("serverRequest/resolved", p.get("threadId") or p.get("conversationId"),
                            requestId=key))

    def handle(self, w, msg):
        self.seen.append(msg)
        method = msg.get("method")
        p = msg.get("params", {})
        sid = p.get("threadId")
        if method == "initialized":
            return
        key = msg["id"]
        if method is None:
            self.replies.append(msg)
        failure = self.fault.get(method)
        if isinstance(failure, list):
            failure = failure.pop(0) if failure else None
        if callable(failure):
            failure(w, msg)
            return
        if isinstance(failure, dict):
            self.emit(dict(id=key, error=failure), w)
            return
        if failure == "lost":
            w.close()
            return
        if failure == "silent":
            return
        if failure == "internal":
            self.emit(dict(id=key, error=dict(code=-32603, message="internal")), w)
            return
        if failure == "reject" or (method == "thread/resume" and sid in self.no_resume):
            self.emit(dict(id=key, error=dict(code=-32601, message="unsupported")), w)
            return
        result = {}
        if not method:
            self.resolve(key)
            return
        if method == "initialize":
            assert msg["params"]["capabilities"]["experimentalApi"]
            assert "jsonrpc" not in msg
            result = dict(userAgent="herdr-link/" + self.version + " (test)")
        elif method == "thread/loaded/list":
            ids = list(self.threads)
            result = (dict(data=ids[1:]) if p.get("cursor") else
                      dict(data=ids[:1], nextCursor="next" if len(ids) > 1 else None))
        elif method == "thread/read":
            assert p["includeTurns"] is False
            result = dict(thread=self.threads[sid])
        elif method == "thread/resume":
            assert p == dict(threadId=sid, excludeTurns=True)
            self.joined.setdefault(w, set()).add(sid)
            result = dict(thread=self.threads[sid])
            if self.replay_first:
                self.replay(w, sid)
        elif method == "thread/turns/list":
            assert p["limit"] == 1 and p["deferImages"]
            result = dict(data=self.turns.get(sid, []))
        elif method == "thread/queue/list":
            assert p.keys() <= {"threadId", "cursor", "limit"}
            result = dict(data=list(self._queue(sid)))
        elif method == "thread/queue/add":
            assert p.keys() == {"threadId", "input", "clientUserMessageId"}
            q = self._queue(sid)
            row = dict(id=f"row-{self.queue_seq}", input=p["input"],
                       clientUserMessageId=p["clientUserMessageId"])
            self.queue_seq += 1
            q.append(row)
            self.emit(event("thread/queue/changed", sid))
            result = dict(queuedSubmission=row)
        elif method == "thread/queue/delete":
            assert p.keys() == {"threadId", "queuedSubmissionId"}
            q = self._queue(sid)
            before = len(q)
            q[:] = [row for row in q if row["id"] != p["queuedSubmissionId"]]
            deleted = len(q) != before
            if deleted:
                self.emit(event("thread/queue/changed", sid))
            result = dict(deleted=deleted)
        elif method == "thread/unsubscribe":
            self.joined[w].discard(sid)
        elif method == "turn/start":
            result = dict(turn=TURN)
        elif method == "turn/steer":
            result = dict(turnId=p["expectedTurnId"])
        elif method not in ("turn/interrupt", "thread/settings/update"):
            raise AssertionError("unexpected method")
        self.emit(dict(id=key, result=result), w)
        if method == "thread/resume" and not self.replay_first:
            self.replay(w, sid)

    def replay(self, writer, sid):
        for msg in self.open.values():
            if msg["params"].get("threadId") == sid:
                self.emit(msg, writer)

    async def serve(self, reader, writer):
        self.connections += 1
        self.writers.append(writer)
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            key = headers.split(b"Sec-WebSocket-Key: ")[1].split(b"\r\n")[0]
            digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
            accept = b"bad" if self.bad_accept else base64.b64encode(digest)
            writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            while not writer.is_closing():
                opcode, payload = await read_frame(reader)
                if opcode == 10:
                    self.pongs.append(payload)
                elif opcode == 9:
                    self.pings += 1
                    if self.heartbeat:
                        writer.write(frame(payload, 10))
                else:
                    assert opcode == 1
                    self.handle(writer, json.loads(payload))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as e:
            self.failures.append(e)
        finally:
            writer.close()
            self.writers.remove(writer)


class Mapping(unittest.TestCase):
    def test_shell_quoting_only_unwraps_one_command(self):
        inner = "printf 'plum' && printf 'oak'"
        self.assertEqual(cx._command(f'/bin/zsh -lc "{inner}"'), inner)
        for raw in ("/bin/zsh -lc date;whoami", "/bin/sh -c 'printf plum' >notes",
                    "printf 'apple and pear'", "/bin/zsh -lc 'open"):
            self.assertEqual(cx._command(raw), raw)

    def test_process(self):
        pane = dict(terminal_id="term_one", kind="codex", pane_id="pane1", agent_name="fresh",
                    terminal_title="Orchard | garden", cwd="/garden")
        proc = dict(pid=25, argv=["node", "/bin/codex.js", "resume", SID])
        info = dict(foreground_process_group_id=25, foreground_processes=[proc], shell_pid=8)
        with patch.object(cx, "_started", return_value=100):
            self.assertEqual(cx._explicit(cx.pane_target(pane, info)), SID)
            ref = dict(kind="id", value=OTHER)
            self.assertIsNone(cx.pane_target(dict(pane, agent_session=ref), info))
            proc["argv"] = ["codex"]
            self.assertEqual(cx.pane_target(dict(pane, agent_session=ref), info).session_id, OTHER)
            self.assertIsNone(cx.pane_target(dict(pane, agent_session=ref, codex_watch=True), info).session_id)
            self.assertIsNone(cx.pane_target(dict(pane, agent_session=ref, argv_session=ref), info).session_id)
            for argv in (["codex", "--no-daemon"], ["codex", "--remote", "ws://other"], ["sh"]):
                proc["argv"] = argv
                self.assertIsNone(cx.pane_target(pane, info))

    def test_inference_requires_all_three(self):
        target = replace(TARGET, session_id=None)
        for change in (dict(title="Orch… | garden"), dict(title="Orchard | field"), dict(started_at=81),
                       dict(started_at=None), dict(started_at=110), dict(cwd="/other/garden")):
            self.assertFalse(cx._fits(replace(target, **change), thread()))
        self.assertTrue(cx._fits(target, thread()))
        self.assertTrue(cx._fits(replace(target, title="⠴ Pick pears | garden"), thread(name=None)))
        self.assertFalse(cx._fits(replace(target, title="⠴ Pick pears | garden"), thread()))
        self.assertFalse(cx._match({"one": target, "two": target}, {SID: thread()}))
        self.assertFalse(cx._match({"one": TARGET, "two": TARGET}, {SID: thread()}))
        self.assertFalse(cx._match({"one": target}, {SID: thread(), OTHER: thread(OTHER)}))

    def test_a_window_has_to_name_its_conversation(self):
        long = "Water the tomatoes twice a week in July and August"
        for title, name, same in (
                ("garden", None, False), ("Pears | garden", "Orchard", False), ("Pick pears | garden", None, True),
                ("[ ! ] Action Required | garden", None, False), ("[ ! ] Action Required | Orchard | garden", "Orchard", True),
                ("⠋ Orchard | garden", "Orchard", True), (long[:44] + "... | garden", long, True),
                (long[:44] + "… | garden", long, True), ("Water… | garden", long, False), ("Orchard | gard…", "Orchard", False),
                ("a b | garden", "a\n b", True)):
            with self.subTest(title=title, name=name):
                self.assertEqual(cx._named(replace(TARGET, title=title), thread(name=name)), same)

    def test_a_window_that_left_its_conversation(self):
        new = thread(OTHER, name="Pears", createdAt=300)
        both = {SID: thread(), OTHER: new}
        for session in (None, SID):
            t = replace(TARGET, session_id=session)
            gone, moved = replace(t, title="garden"), replace(t, title="Pears | garden")
            with self.subTest(session=session):
                self.assertEqual(cx._match({"one": t}, both), {"one": SID})
                self.assertFalse(cx._match({"one": gone}, both, known={"one"}))
                self.assertEqual(cx._match({"one": moved}, both, known={"one"}), {"one": OTHER})
                self.assertFalse(cx._match({"one": moved}, both))  # perhaps of another server
                self.assertFalse(cx._match({"one": replace(moved, cwd="/other/garden")}, both, known={"one"}))
                # The new one goes by the same name. /resume can lead from one
                # to the other without another title.
                twins = {SID: thread(), OTHER: thread(OTHER, createdAt=300)}
                self.assertFalse(cx._match({"one": t}, twins) or cx._match({"one": t}, twins, known={"one"}))
                self.assertFalse(cx._match({"one": t}, twins, {"one": SID}))
                # The name is there before the title follows.
                self.assertEqual(cx._match({"one": t}, {SID: thread(name="Plums")}, {"one": SID}), {"one": SID})
                self.assertEqual(cx._match({"one": gone}, both, only=OTHER), {"one": OTHER})

    def test_rendered_project_and_clipped_folder_still_need_proof_and_uniqueness(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "garden"
            (project / ".git").mkdir(parents=True)
            for leaf, label in (("shed", "garden"), ("abcdefghijklmnopqrstuvwxy", "abcdefghijklmnopqrstu...")):
                cwd = project / leaf
                cwd.mkdir()
                row = thread(cwd=str(cwd), createdAt=1)
                target = replace(TARGET, cwd=str(cwd), title="Orchard | " + label)
                inferred = replace(target, session_id=None)
                self.assertEqual(cx._match({"one": target}, {SID: row}), {"one": SID})
                self.assertFalse(cx._match({"one": inferred}, {SID: row}))
                self.assertEqual(cx._match({"one": inferred}, {SID: row}, known={"one"}), {"one": SID})
                self.assertFalse(cx._match({"one": replace(inferred, cwd="/other")}, {SID: row}, known={"one"}))
                twin = dict(row, id=OTHER, cwd=str(cwd) + "2")
                self.assertFalse(cx._match({"one": target}, {SID: row, OTHER: twin}))
            (project / "shed/.git").touch()
            self.assertFalse(cx._named(TARGET, thread(cwd=str(project / "shed"))))
            self.assertFalse(cx._named(replace(TARGET, title="Orchard | abc..."), row))

    def test_default_socket(self):
        with patch.dict(os.environ, CODEX_HOME="/invented", HERDR_LINK_CODEX_SERVER=""):
            self.assertEqual(cx.socket_path(), "/invented/app-server-control/app-server-control.sock")


class Inventory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(cx.codex_sessions, "_claims", {}))
        self.clients = self.enterContext(patch.object(cx.codex_host, "_clients", return_value={TARGET.pid}))
        self.unsupported = set()
        self.hook = None

    async def rpc(self, method, params):
        if self.hook:
            self.hook(method)
        if method == "thread/loaded/list":
            return dict(data=list(self.rows))
        if method in ("thread/read", "thread/resume"):
            return dict(thread=self.rows[params["threadId"]])
        self.assertIn(method, ("thread/turns/list", "thread/queue/list", "thread/unsubscribe"))
        return dict(data=[])

    async def test_only_a_unique_title_or_one_private_user(self):
        twin = thread(OTHER)
        fork = thread(OTHER, path=None, name=None, preview="Orchard", forkedFromId=SID)
        users = [thread(), twin]
        for private, title, rows, want in (
                (False, TARGET.title, [thread()], SID),
                (False, TARGET.title, users, None),
                (True, TARGET.title, users, None),
                (False, TARGET.title, [thread(), fork], None),
                (True, TARGET.title, [thread(), fork], None),
                (True, TARGET.title, [fork], None),
                (False, "Orchard | shed", [thread()], None),
                (False, "Orchard | shed", [thread(), dict(twin, cwd="/shed")], None),
                (True, "Orchard | shed", [thread(), dict(twin, cwd="/shed")], None),
                (False, TARGET.title, [thread(), dict(twin, cwd="/shed")], SID),
                (False, TARGET.title, [thread(), dict(twin, cwd="/else/garden")], None),
                (False, TARGET.title, [thread(), dict(twin, source={"subagent": {}})], None),
                (False, TARGET.title, [thread(), dict(twin, parentThreadId=SID)], None),
                (False, TARGET.title, [thread(), dict(twin, threadSource="thread_title")], SID),
                (True, "", [thread(), dict(twin, threadSource="thread_title", path=None)], SID),
                (True, "garden", [thread(), dict(twin, agentNickname="seed")], None),
                (True, "", [thread(), dict(twin, name="Other")], None),
                (False, "", [thread()], None)):
            for bound in (False, True):
                with self.subTest(private=private, title=title, rows=rows, bound=bound):
                    s = cx.CodexServer(lambda tid: None)
                    s.alone = private
                    tid = TARGET.terminal_id
                    if bound:
                        self.rows = {SID: thread()}
                        s.update({tid: TARGET})
                        await s._scan(self)
                        self.assertIn("send", s.backends[tid].can)
                    self.rows = {r["id"]: r for r in rows}
                    s.update({tid: replace(TARGET, title=title)})
                    await s._scan(self)
                    self.assertEqual({t: b.conversation for t, b in s.backends.items()},
                                     {tid: want} if want else {})
                    self.assertFalse(any(b.checking for b in s._subscriptions.values()))

    async def test_private_child_can_never_claim_or_write_the_parent(self):
        tid = TARGET.terminal_id
        root = replace(TARGET, session_id=None)
        child = thread(OTHER, name="Seed", canAcceptDirectInput=True,
                       source=dict(subAgent=dict(thread_spawn=dict(parent_thread_id=SID, depth=1))))
        for title, sid in (("Seed | garden", None), ("garden", None), ("", None),
                           ("Seed | garden", SID), (TARGET.title, OTHER)):
            with self.subTest(title=title, sid=sid):
                s = cx.CodexServer(lambda tid: None)
                s.alone = True
                self.rows = {SID: thread()}
                s.update({tid: root})
                await s._scan(self)
                held = s.backends[tid]
                self.rows[OTHER] = child
                s._notify("thread/started", dict(params=dict(thread=child)))
                self.assertFalse(held.can & cx.WRITES)
                s.update({tid: replace(root, session_id=sid, title=title)})
                await s._scan(self)
                self.assertFalse(s.backends or held.attached)
                with self.assertRaises(Reject):
                    await held.send("Pick", (), "child123")
                s.update({tid: root})
                await s._scan(self)
                self.assertIn("send", s.backends[tid].can)

    async def test_private_shortcut_requires_one_verified_client_even_outside_the_inventory(self):
        tid = TARGET.terminal_id
        s = cx.CodexServer(lambda tid: None)
        s.alone = True
        blank = replace(TARGET, title="", session_id=None)
        self.rows = {SID: thread(createdAt=23)}
        s.update({tid: blank})
        for clients in (None, set(), {88}, {TARGET.pid, 88}):
            self.clients.return_value = clients
            await s._scan(self)
            self.assertFalse(s.backends, clients)
        self.clients.return_value = {TARGET.pid}
        await s._scan(self)
        held = s.backends[tid]
        self.assertIn("send", held.can)
        named = replace(SECOND, pid=88, title=TARGET.title, session_id=None)
        s.update({tid: blank, named.terminal_id: named})
        self.assertFalse(held.attached)
        await s._scan(self)
        self.assertNotIn(tid, s.backends)
        self.assertNotIn(named.terminal_id, s.backends)
        s.update({named.terminal_id: named})
        self.clients.return_value = {88}
        await s._scan(self)
        self.assertEqual(s.backends[named.terminal_id].conversation, SID)

    async def test_private_unrelated_title_is_not_focus_even_before_a_child_is_listed(self):
        s = cx.CodexServer(lambda tid: None)
        s.alone = True
        self.rows = {SID: thread()}
        for title in ("Seed | garden", "Seed… | garden"):
            s.update({TARGET.terminal_id: replace(TARGET, title=title, session_id=None)})
            await s._scan(self)
            self.assertFalse(s.backends)

    async def test_scan_exits_finish_or_retry_the_current_title(self):
        tid = TARGET.terminal_id
        for case in ("empty", "refused", "after read", "cached inventory", "after unsubscribe",
                     "before resume", "during resume", "moving", "sole", "unmatched"):
            with self.subTest(case=case):
                s = cx.CodexServer(lambda tid: None)
                s.alone = case != "unmatched"
                self.rows = {SID: thread()}
                targets = {tid: TARGET}
                if case == "after unsubscribe":
                    self.rows[OTHER] = thread(OTHER, name="Tool shed")
                    targets = {SECOND.terminal_id: SECOND, **targets}
                s.update(targets)
                await s._scan(self)
                old = s.backends[tid]
                s.update({tid: replace(TARGET, title="garden")})
                self.assertTrue(old.checking)
                if case == "empty":
                    s.update({})
                if case == "cached inventory":
                    s._threads[SID] = self.rows[SID]
                if case in ("after unsubscribe", "before resume", "during resume"):
                    self.rows = {OTHER: thread(OTHER, name="Tool shed")}
                if case == "moving":
                    s.update({tid: TARGET})
                    s._notify("thread/started", dict(params=dict(thread=thread())))
                phase = {"refused": "thread/read", "after read": "thread/read",
                         "cached inventory": "thread/loaded/list", "after unsubscribe": "thread/unsubscribe",
                         "before resume": "thread/unsubscribe", "during resume": "thread/resume"}.get(case)

                def interrupt(method):
                    if method == phase:
                        self.hook = None
                        if case == "refused":
                            raise Reject("unavailable")
                        if case == "cached inventory":
                            s.update({tid: replace(s._targets[tid], cwd="/moved")})
                            self.assertIn(SID, s._threads)
                        else:
                            s.update({tid: replace(TARGET, title="")})

                self.hook = interrupt if phase else None
                s.wake.clear()
                complete = await s._scan(self)
                self.assertIsNone(self.hook)
                if phase or case == "moving":
                    self.assertFalse(complete)
                    self.assertFalse(old.can & cx.WRITES)
                    if case == "refused":
                        self.assertFalse(old.checking)
                    elif phase:
                        self.assertTrue(s.wake.is_set())
                    s._moving = 0
                    await s._scan(self)
                self.assertFalse(old.checking)
                self.assertFalse(any(b.checking for b in s._subscriptions.values()))
                if case in ("empty", "unmatched"):
                    self.assertFalse(s.backends)
                else:
                    self.assertEqual(s.backends[tid].title, cx._caption(s._targets[tid]))
                    self.assertEqual(s.backends[tid].can, ABILITIES)

    async def test_path_appears_and_nested_started_invalidates_the_cache(self):
        tid = TARGET.terminal_id
        s = cx.CodexServer(lambda tid: None)
        s.update({tid: TARGET})
        self.rows = {SID: thread(path=None)}
        await s._scan(self)
        self.assertFalse(s.backends)
        self.rows[SID] = thread()
        await s._scan(self)
        self.assertEqual(s.backends[tid].conversation, SID)
        self.rows[OTHER] = thread(OTHER, threadSource="thread_title", path=None)
        await s._scan(self)
        self.rows[OTHER] = thread(OTHER, path=None)
        s._notify("thread/started", dict(params=dict(thread=self.rows[OTHER])))
        await s._scan(self)
        self.assertFalse(s.backends)
        self.rows[OTHER] = thread(OTHER)
        await s._scan(self)
        self.assertFalse(s.backends)

    async def test_transient_thread_exclusion_is_read_again(self):
        s = cx.CodexServer(lambda tid: None)
        s.update({TARGET.terminal_id: TARGET})
        self.rows = {SID: thread(status=dict(type="systemError"))}
        self.assertFalse(await s._scan(self))
        self.rows[SID] = thread()
        self.assertTrue(await s._scan(self))
        self.assertEqual(s.backends[TARGET.terminal_id].conversation, SID)

    async def test_active_history_gap_can_end_without_another_turn(self):
        s = cx.CodexServer(lambda tid: None)
        s.update({TARGET.terminal_id: TARGET})
        self.rows = {SID: thread(status=ACTIVE)}
        self.assertFalse(await s._scan(self))
        d = s.backends[TARGET.terminal_id]
        self.assertFalse("send" in d.can or d.turn)
        self.rows[SID] = thread()
        await s._scan(self)
        self.assertTrue(await s._scan(self))
        self.assertEqual(d.state, "idle")
        self.assertIn("send", d.can)

    async def test_shared_reconnect_needs_the_live_process_and_a_fresh_unique_match(self):
        tid = TARGET.terminal_id
        initial = replace(TARGET, argv=("codex", "resume", SID), session_id=None)
        switched = replace(initial, title="Shed | garden")
        for change in ("same", "authoritative", "reused", "argv", "group", "other window", "renamed", "twin"):
            with self.subTest(change=change):
                s = cx.CodexServer(lambda tid: None)
                self.rows = {SID: thread(), OTHER: thread(OTHER, name="Shed", createdAt=1)}
                s.update({tid: initial})
                await s._scan(self)
                self.assertEqual(s.backends[tid].conversation, SID)
                s.update({tid: switched})
                await s._scan(self)
                before = s.backends[tid]
                self.assertEqual(before.conversation, OTHER)
                s._clear()
                self.assertFalse(before.attached)
                if change == "twin":
                    self.rows[SID] = thread(name="Shed")
                if change == "renamed":
                    self.rows[OTHER] = thread(OTHER, name="Basket", createdAt=1)
                if change == "authoritative":
                    current = replace(switched, session_id=OTHER)
                    self.assertEqual(cx._address(current), s.path)
                    s.update({tid: current})
                if change == "other window":
                    s.update({tid: replace(switched, pane_id="replacement")})
                with patch.object(cx, "_started", return_value=200 if change == "reused" else 100), \
                     patch.object(cx.codex_host, "_argv", return_value=["codex", "--no-daemon"]
                                  if change == "argv" else list(initial.argv)), \
                     patch.object(cx.os, "getpgid", return_value=77 if change == "group" else initial.group):
                    await s._scan(self)
                if change in ("same", "authoritative"):
                    self.assertEqual(s.backends[tid].conversation, OTHER)
                    self.assertIsNot(s.backends[tid], before)
                else:
                    self.assertFalse(s.backends)

    async def test_reused_pid_cannot_rebind_by_its_old_resume_argument(self):
        s = cx.CodexServer(lambda tid: None)
        self.rows = {SID: thread()}
        s.update({TARGET.terminal_id: replace(TARGET, argv=("codex", "resume", SID), session_id=None)})
        await s._scan(self)
        self.assertTrue(s.backends)
        s._clear()
        with patch.object(cx, "_started", return_value=200), patch.object(cx.os, "getpgid", return_value=TARGET.group):
            await s._scan(self)
        self.assertFalse(s.backends)

    async def test_resume_must_still_name_the_thread_that_was_read(self):
        s = cx.CodexServer(lambda tid: None)
        self.rows = {SID: thread()}
        s.update({TARGET.terminal_id: TARGET})
        def rename(method):
            if method == "thread/resume":
                self.rows[SID] = thread(name="Changed")
        self.hook = rename
        self.assertFalse(await s._scan(self))
        self.assertFalse(s.backends)

    async def test_unmatched_resume_keeps_argv_until_evidence_of_a_switch(self):
        tid = TARGET.terminal_id
        for title in ("", "garden", "Orch… | garden", "Unknown | garden"):
            with self.subTest(title=title):
                cx.codex_sessions._claims.clear()
                s = cx.CodexServer(lambda tid: None)
                self.rows = {SID: thread(), OTHER: thread(OTHER, name="Shed")}
                s.update({tid: replace(TARGET, title=title)})
                await s._scan(self)
                self.assertFalse(s.backends)
                self.assertNotIn(tid, cx.codex_sessions._claims)
                s.update({tid: replace(TARGET, title="Shed | garden")})
                await s._scan(self)
                self.assertIsNone(cx.codex_sessions._claims[tid].sid)
        cx.codex_sessions._claims.clear()
        s = cx.CodexServer(lambda tid: None)
        s.alone = True
        s.update({tid: replace(TARGET, title="")})
        s._notify("thread/started", dict(params=dict(thread=thread(OTHER, threadSource="thread_title"))))
        self.assertNotIn(tid, cx.codex_sessions._claims)
        s._notify("thread/started", dict(params=dict(thread=thread(OTHER))))
        await s._scan(self)
        self.assertIsNone(cx.codex_sessions._claims[tid].sid)

    async def test_private_sole_match_cannot_keep_an_unnamed_title_after_a_fork(self):
        tid = TARGET.terminal_id
        for title in ("garden", "Orch… | garden"):
            with self.subTest(title=title):
                s = cx.CodexServer(lambda tid: None)
                s.alone = True
                s.update({tid: replace(TARGET, title=title)})
                self.rows = {SID: thread()}
                await s._scan(self)
                self.assertIn("send", s.backends[tid].can)
                cx.codex_sessions.claim(tid, TARGET.group, SID, TARGET.cwd, title)
                self.rows[OTHER] = thread(OTHER, name="Shed")
                s._notify("thread/started", dict(params=dict(thread=self.rows[OTHER])))
                s._moving = 0
                await s._scan(self)
                self.assertFalse(s.backends)
                self.assertIsNone(cx.codex_sessions._claims[tid].sid)

    async def test_a_new_connection_during_new_does_not_take_the_old_one(self):
        tid = TARGET.terminal_id
        s = cx.CodexServer(lambda tid: None)
        s.alone = True
        s.update({tid: TARGET})  # its old title is still painted
        self.rows = {SID: thread(), OTHER: thread(OTHER, name="Shed")}
        s._notify("thread/started", dict(params=dict(thread=self.rows[OTHER])))
        await s._scan(self)
        self.assertFalse(s.backends or s._subscriptions)
        s._moving = 0
        await s._scan(self)
        self.assertEqual(s.backends[tid].conversation, SID)  # and it was the old one after all

    async def test_another_windows_subscription_does_not_prove_departure(self):
        tid = TARGET.terminal_id
        s = cx.CodexServer(lambda tid: None)
        self.rows = {SID: thread()}
        s.update({tid: TARGET})
        await s._scan(self)
        other = replace(SECOND, session_id=SID, title="")
        s.update({tid: TARGET, other.terminal_id: other})
        await s._scan(self)
        self.assertNotIn(other.terminal_id, cx.codex_sessions._claims)
        s.update({tid: replace(TARGET, pid=77, group=77, title="Orch… | garden")})
        await s._scan(self)
        self.assertNotIn(tid, cx.codex_sessions._claims)

    async def test_process_evidence_is_pruned_even_during_resume(self):
        tid = TARGET.terminal_id
        s = cx.CodexServer(lambda tid: None)
        self.rows = {SID: thread()}
        s.update({tid: TARGET})
        await s._scan(self)
        self.assertEqual(s._known, {cx._process(TARGET)})
        s.update({tid: replace(TARGET, pid=87)})
        self.assertFalse(s._known)
        def remove(method):
            if method == "thread/resume":
                s.update({})
        self.hook = remove
        await s._scan(self)
        self.assertFalse(s._known)


class Link(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="hl-link-", dir="/tmp")))
        self.shared = self.root / "shared.sock"
        self.private = self.root / "s"
        self.private.mkdir(mode=0o700)
        self.first = self.private / "111111111111.sock"
        self.second = self.private / "222222222222.sock"
        self.enterContext(patch.dict(os.environ, HERDR_LINK_CODEX_SERVER=str(self.shared),
                                     HERDR_LINK_CODEX_DIR=str(self.private),
                                     HERDR_LINK_CODEX=str(self.root / "codex")))
        self.enterContext(patch.object(cx, "TIMEOUT", .55))
        self.changes = []
        self.link = await self.enterAsyncContext(cx.CodexLink(self.changes.append))

    async def listen(self, path, threads, version="0.180.0"):
        fake = Fake()
        fake.threads = threads
        fake.version = version
        sock = await asyncio.start_unix_server(fake.serve, str(path), cleanup_socket=True)

        async def close():
            sock.close()
            sock.close_clients()
            for writer in list(fake.writers):
                writer.close()
            await sock.wait_closed()
            await until(lambda: not fake.writers)
            self.assertEqual(fake.failures, [])

        self.addAsyncCleanup(close)
        return fake, close

    def update(self, *targets):
        self.link.update({t.terminal_id: t for t in targets})

    async def test_each_window_uses_its_own_socket(self):
        shared_sid = "00000000-0000-4000-8000-000000000003"
        other_sid = "00000000-0000-4000-8000-000000000004"
        a = replace(TARGET, argv=("codex", "--remote", f"unix://{self.first}"))
        b = replace(SECOND, argv=("codex", f"--remote=unix://{self.second}"))
        c = replace(TARGET, terminal_id="term_three", pane_id="pane3", pid=27, group=27,
                    session_id=shared_sid, title="Depot | garden", argv=("codex",))
        d = replace(c, terminal_id="term_four", pane_id="pane4", pid=28, group=28,
                    session_id=other_sid, title="Barn | garden", argv=("codex", "--remote", "unix://"))
        # Every fake advertises every conversation. Only the window arguments
        # can establish which server owns its attachment and outbound messages.
        threads = {SID: thread(), OTHER: thread(OTHER, name="Tool shed"),
                   shared_sid: thread(shared_sid, name="Depot"), other_sid: thread(other_sid, name="Barn")}
        groups = [(self.first, (a,)), (self.second, (b,)), (self.shared, (c, d))]
        fakes = [(await self.listen(path, threads))[0] for path, _ in groups]
        self.update(a, b, c, d)
        await until(lambda: self.link.backends.keys() == {t.terminal_id for t in (a, b, c, d)})
        for target in (a, b, c, d):
            backend = self.link.backends[target.terminal_id]
            self.assertEqual(backend.conversation, target.session_id)
            await backend.send("Pick pears", (), target.terminal_id)
        for (path, targets), fake in zip(groups, fakes):
            self.assertEqual(self.link.servers[str(path)].alone, path != self.shared)
            self.assertEqual(fake.connections, 1)
            for method in ("thread/resume", "turn/start"):
                self.assertCountEqual([call["threadId"] for call in fake.calls(method)],
                                      [t.session_id for t in targets])
        self.assertEqual(self.link.unavailable, {})

        removed = self.link.backends[a.terminal_id]
        present = {t.terminal_id: self.link.backends[t.terminal_id] for t in (b, c, d)}
        self.update(b, c, d)
        self.assertFalse(removed.attached)
        self.assertEqual(self.link.backends, present)
        await until(lambda: not fakes[0].writers)
        self.assertNotIn(str(self.first), self.link.servers)
        self.assertEqual([len(fake.writers) for fake in fakes], [0, 1, 1])

    async def test_server_loss_and_return_only_rebind_its_window(self):
        private = replace(TARGET, argv=("codex", "--remote", f"unix://{self.first}"))
        shared = replace(SECOND, argv=("codex",))
        _, close = await self.listen(self.first, {SID: thread()})
        shared_fake, _ = await self.listen(self.shared, {OTHER: thread(OTHER, name="Tool shed")})
        self.update(private, shared)
        await until(lambda: len(self.link.backends) == 2)
        old = self.link.backends[private.terminal_id]
        other = self.link.backends[shared.terminal_id]
        self.changes.clear()
        await close()
        await until(lambda: private.terminal_id not in self.link.backends)
        self.assertFalse(old.attached)
        self.assertEqual(self.link.backends, {shared.terminal_id: other})
        self.assertIn(private.terminal_id, self.changes)
        self.assertNotIn(shared.terminal_id, self.changes)
        restored, _ = await self.listen(self.first, {SID: thread()})
        await until(lambda: private.terminal_id in self.link.backends)
        self.assertIsNot(self.link.backends[private.terminal_id], old)
        self.assertIs(self.link.backends[shared.terminal_id], other)
        self.assertEqual(restored.calls("thread/resume"), [dict(threadId=SID, excludeTurns=True)])
        self.assertEqual(shared_fake.connections, 1)

    async def test_no_daemon_does_not_open_either_socket(self):
        fake, _ = await self.listen(self.shared, {SID: thread()})
        private, _ = await self.listen(self.first, {OTHER: thread(OTHER)})
        self.update(replace(TARGET, argv=("codex", "--no-daemon")),
                    replace(SECOND, argv=("codex", "--no-daemon", "--remote", f"unix://{self.first}")))
        await asyncio.sleep(0)
        self.assertEqual(self.link.servers, {})
        self.assertEqual(self.link.backends, {})
        self.assertEqual(self.link.unavailable, {})
        self.assertEqual((fake.connections, private.connections), (0, 0))

    async def test_another_private_client_revokes_a_held_unnamed_subscription(self):
        fake, _ = await self.listen(self.first, {SID: thread()})
        blank = replace(TARGET, session_id=None, title="", argv=("codex", "--remote", f"unix://{self.first}"))
        with patch.object(cx.codex_host, "_clients", return_value={blank.pid}) as clients:
            self.update(blank)
            await until(lambda: self.link.backends)
            held = self.link.backends[blank.terminal_id]
            clients.return_value = {blank.pid, 77}
            with self.assertRaises(Reject):
                await held.send("Pick", (), "private1")
            self.assertFalse(held.attached or fake.calls("turn/start"))

    async def test_unavailable_is_reported_for_the_affected_window(self):
        unsupported = replace(TARGET, argv=("codex", "--remote", f"unix://{self.first}"))
        await self.listen(self.first, {SID: thread()}, version="bad")
        await self.listen(self.shared, {OTHER: thread(OTHER, name="Tool shed")})
        self.update(unsupported, SECOND)
        await until(lambda: SECOND.terminal_id in self.link.backends and self.link.unavailable)
        self.assertEqual(self.link.unavailable, {unsupported.terminal_id: "version unknown"})
        self.assertEqual(set(self.link.backends), {SECOND.terminal_id})
        self.update(SECOND)
        self.assertEqual(self.link.unavailable, {})


class Server(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        self.path = str(Path(tmp) / "codex.sock")
        self.cli = Path(tmp) / "codex"
        self.enterContext(patch.dict(os.environ, HERDR_LINK_CODEX_SERVER=self.path,
                                     HERDR_LINK_CODEX=str(self.cli)))
        self.enterContext(patch.object(cx, "_versions", {}))
        self.enterContext(patch.object(cx, "TIMEOUT", .55))
        self.enterContext(patch.object(cx, "POLL", 30))
        self.fake = Fake()
        self.socket = await asyncio.start_unix_server(self.fake.serve, self.path)
        self.changes = []
        self.server = await self.enterAsyncContext(cx.CodexServer(self.changes.append))

    async def asyncTearDown(self):
        self.server.update({})
        self.socket.close()
        await self.socket.wait_closed()
        for w in self.fake.writers:
            w.close()
        await until(lambda: not self.fake.writers)
        self.assertEqual(self.fake.failures, [])

    async def join(self, *targets):
        self.server.update({t.terminal_id: t for t in targets or (TARGET,)})
        await until(lambda: TARGET.terminal_id in self.server.backends)
        return self.server.backends[TARGET.terminal_id]

    async def prompt(self, d, msg):
        self.fake.ask(msg)
        await until(lambda: d.requests)
        return next(iter(d.requests.values()))

    async def test_join_two_threads_update_and_revoke(self):
        self.fake.threads[OTHER] = thread(OTHER, name="Tool shed")
        d = await self.join(TARGET, SECOND)
        await until(lambda: len(self.server.backends) == 2)
        self.assertEqual(d.can, ABILITIES)
        self.assertEqual(self.fake.connections, 1)
        self.assertEqual(len(self.fake.calls("thread/resume")), 2)
        count = len(self.fake.seen)
        self.server.update({TARGET.terminal_id: replace(TARGET, agent_status="working"), SECOND.terminal_id: SECOND})
        await asyncio.sleep(.03)
        self.assertEqual(len(self.fake.seen), count)
        req = await self.prompt(d, request(**COMMAND))
        self.assertFalse(self.server.backends[SECOND.terminal_id].requests)
        self.server.update({SECOND.terminal_id: SECOND})
        self.assertFalse(d.attached or d.can or d.requests)
        with self.assertRaises(Reject):
            await d.answer(req.id, (Answer("decision", ("accept",)),))
        await until(lambda: self.fake.calls("thread/unsubscribe"))
        self.assertFalse(self.fake.replies)

    async def test_full_bind_resets_the_next_reconnect_delay(self):
        delays = []
        sleep = asyncio.sleep
        async def record(seconds):
            if asyncio.current_task() is self.server._task:
                delays.append(seconds)
                seconds = 0
            await sleep(seconds)
        with patch.object(cx.asyncio, "sleep", record):
            d = await self.join()
            for n in range(3):
                self.fake.writers[-1].close()
                await until(lambda: self.server.backends and not d.attached)
                d = self.server.backends[TARGET.terminal_id]
            self.assertEqual(delays, [.25] * 3)

    async def test_queue_recovers_after_one_incomplete_read_then_sleeps(self):
        with patch.object(cx, "POLL", .04):
            d = await self.join()
            reads = len(self.fake.calls("thread/read"))
            self.fake.queue = [dict(id="fruit", input=[dict(type="text", text="seed")])]
            self.fake.fault["thread/read"] = "internal"
            self.fake.emit(event("thread/queue/changed"))
            await until(lambda: len(self.fake.calls("thread/read")) > reads)
            self.fake.fault.clear()
            await until(lambda: d.queued)
            self.assertEqual(d.queued, (Queued("fruit", "seed"),))
            count = len(self.fake.seen)
            await asyncio.sleep(.12)
            self.assertEqual(len(self.fake.seen), count)

    async def test_mapping_uses_only_resumable_unique_user_threads(self):
        t = replace(TARGET, session_id=None)
        self.fake.threads[OTHER] = thread(OTHER, path=None, ephemeral=True, threadSource="thread_title")
        d = await self.join(t)
        self.assertEqual(d.conversation, SID)
        self.assertEqual(len(self.fake.calls("thread/read")), 2)
        self.assertEqual(len(self.fake.calls("thread/resume")), 1)
        self.fake.threads[OTHER] = thread(OTHER)
        self.fake.emit(event("thread/started", OTHER))
        await until(lambda: not d.attached)
        self.assertFalse(self.server.backends)

    async def test_explicit_binding_survives_metadata_and_ignores_other_panes(self):
        self.fake.threads[OTHER] = thread(OTHER, name="Tool shed")
        d = await self.join()
        req = await self.prompt(d, request(**COMMAND))
        reads = len(self.fake.calls("thread/read"))
        current = replace(TARGET, title="⠋ Orchard | garden", cwd="/shed", agent_name="new")
        self.server.update({current.terminal_id: current, SECOND.terminal_id: SECOND})
        self.assertIs(d.target, current)
        self.assertEqual(d.can, ABILITIES)
        await until(lambda: len(self.server.backends) == 2)
        self.assertIs(d.requests[req.id], req)
        self.assertFalse(self.fake.calls("thread/unsubscribe"))
        self.assertEqual(len(self.fake.calls("thread/read")), reads)
        self.assertEqual(len(self.fake.calls("thread/resume")), 2)
        for change in (dict(pid=77), dict(group=77), dict(pane_id="new"), dict(argv=("codex",)),
                       dict(session_id=OTHER)):
            self.assertNotEqual(cx._binding(current), cx._binding(replace(current, **change)))
        self.server.update({current.terminal_id: replace(current, pid=77)})
        self.assertFalse(d.attached or d.can)

    async def test_inferred_binding_survives_cwd_other_panes_and_approval_animation(self):
        t = replace(TARGET, session_id=None)
        second = replace(SECOND, title="Tool shed | shed")
        self.fake.threads[OTHER] = thread(OTHER, name="Tool shed", cwd="/shed")
        d = await self.join(t)
        req = await self.prompt(d, request(**COMMAND))
        moved = replace(t, cwd="/new", title="[ ! ] Action Required | Orchard | garden")
        self.server.update({t.terminal_id: moved, second.terminal_id: second})
        self.assertIs(d.target, moved)
        self.assertEqual(d.can, ABILITIES)
        await until(lambda: SECOND.terminal_id in self.server.backends)
        n = len(self.fake.seen)
        for mark in ("[ . ] Action Required | ", "[ ! ] Action Required | ", "⠋ ", ""):
            changed = replace(moved, title=mark + t.title)
            self.server.update({t.terminal_id: changed, second.terminal_id: replace(second, title=mark + second.title)})
            self.assertEqual(d.target, changed)
            self.assertEqual(d.can, ABILITIES)
            await asyncio.sleep(.01)
            self.assertIs(self.server.backends[t.terminal_id], d)
            self.assertIs(d.requests[req.id], req)
        self.assertEqual(len(self.fake.seen), n)
        self.assertFalse(self.fake.calls("thread/unsubscribe"))
        self.assertEqual(len(self.fake.calls("thread/resume")), 2)

    async def test_inferred_renames_freeze_all_writes_until_latest_read(self):
        t = replace(TARGET, session_id=None)
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join(t)
        req = await self.prompt(d, request(**COMMAND))
        ans = (Answer("decision", ("cancel",)),)
        self.fake.fault["thread/read"] = "silent"
        first = replace(t, title="Apples | garden")
        self.server.update({t.terminal_id: first})
        self.assertIs(d.target, first)
        self.assertEqual(d.can, ABILITIES - cx.WRITES)
        self.assertEqual(d.state, "needs_you")
        for action in (d.send("a", (), "send-one"), d.send("", ("/basket",), "send-two"),
                       d.answer(req.id, ans), d.stop("spring"), d.set_engine(None, "low")):
            with self.assertRaisesRegex(Reject, "unavailable"):
                await action
        self.assertFalse(self.fake.replies or self.fake.calls("turn/interrupt"))
        await until(lambda: len(self.fake.calls("thread/read")) == 2)
        old_id = self.fake.seen[-1]["id"]
        latest = replace(first, title="Pears | garden")
        self.server.update({t.terminal_id: latest})
        self.fake.emit(event("thread/name/updated", threadName="Pears"))
        self.fake.emit(dict(id=old_id, result=dict(thread=thread(name="Apples"))))
        await until(lambda: len(self.fake.calls("thread/read")) == 3)
        self.assertIs(self.server.backends[t.terminal_id], d)
        self.assertIs(d.target, latest)
        self.assertFalse(d.can & cx.WRITES)
        self.fake.fault.clear()
        self.fake.threads[SID] = thread(name="Pears", status=ACTIVE)
        self.fake.emit(dict(id=self.fake.seen[-1]["id"], result=dict(thread=self.fake.threads[SID])))
        await until(lambda: "answer" in d.can)
        self.assertIs(d.requests[req.id], req)
        self.assertEqual(len(self.fake.calls("thread/resume")), 1)
        self.assertFalse(self.fake.calls("thread/unsubscribe"))
        await d.answer(req.id, ans)
        self.assertEqual(len(self.fake.replies), 1)

    async def test_name_event_before_title_keeps_inflight_answer(self):
        t = replace(TARGET, session_id=None)
        d = await self.join(t)
        req = await self.prompt(d, request(**COMMAND))
        self.fake.fault[None] = "silent"
        reply = asyncio.create_task(d.answer(req.id, (Answer("decision", ("accept",)),)))
        await until(lambda: self.fake.replies)
        self.fake.threads[SID] = thread(name="Blossom")
        self.fake.emit(event("thread/name/updated", threadName="Blossom"))
        await until(lambda: len(self.fake.calls("thread/read")) >= 2)
        updated = replace(t, title="Blossom | garden")
        self.server.update({t.terminal_id: updated})
        self.assertIs(d.target, updated)
        self.assertNotIn("answer", d.can)
        await until(lambda: "answer" in d.can)
        self.assertIs(d.requests[req.id], req)
        self.fake.resolve(8)
        await reply
        self.assertFalse(d.requests)
        self.assertEqual(len(self.fake.replies), 1)
        self.assertFalse(self.fake.calls("thread/unsubscribe"))

    async def test_name_before_title_keeps_binding_and_waits_for_the_window(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        current = TARGET
        for method, name in (("turn/steer", "Basket"), ("thread/settings/update", "Shed"),
                             ("turn/interrupt", "Plums")):
            reads = len(self.fake.calls("thread/read"))
            self.fake.threads[SID]["name"] = name
            self.fake.emit(event("thread/name/updated", threadName=name))
            await until(lambda: len(self.fake.calls("thread/read")) > reads)
            self.assertIs(self.server.backends.get(TARGET.terminal_id), d)
            self.assertTrue(d.checking)
            self.assertFalse(d.can & cx.WRITES)
            self.assertTrue({"send", "files", "engine", "stop"} <= d.soon)
            if method == "turn/steer":
                task = asyncio.create_task(d.send("Pick", ("/fruit.png",), "naming11"))
            elif method == "turn/interrupt":
                task = asyncio.create_task(d.stop("spring"))
            else:
                task = asyncio.create_task(d.set_engine("pear", None))
            await asyncio.sleep(.02)
            self.assertFalse(task.done() or self.fake.calls(method))
            current = replace(current, title=name + " | garden")
            self.server.update({current.terminal_id: current})
            await until(lambda: self.fake.calls(method))
            if method == "turn/interrupt":
                self.fake.emit(event("turn/completed", turn=dict(TURN, status="interrupted")))
            await task
            self.assertEqual(len(self.fake.calls(method)), 1)
            self.assertFalse(d.soon or d.checking)
        self.assertFalse(self.fake.calls("thread/unsubscribe"))

    async def test_title_check_cannot_transfer_stop_or_send(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        self.fake.fault["thread/read"] = "silent"
        new = replace(TARGET, title="Shed | garden")
        self.server.update({new.terminal_id: new})
        stop = asyncio.create_task(d.stop("spring"))
        await until(lambda: len(self.fake.calls("thread/read")) > 1)
        self.fake.emit(event("turn/started", turn=dict(TURN, id="summer")))
        self.fake.emit(dict(id=self.fake.seen[-1]["id"], result=dict(thread=thread(name="Shed"))))
        with self.assertRaisesRegex(Reject, "not_running"):
            await stop
        self.server.update({new.terminal_id: TARGET})
        send = asyncio.create_task(d.send("Pick", (), "naming12"))
        await asyncio.sleep(.01)
        self.assertFalse(send.done())
        self.server.update({})
        with self.assertRaises(Reject):
            await send
        self.assertFalse(self.fake.calls("turn/steer") or self.fake.calls("turn/interrupt"))

    async def test_new_title_can_precede_the_name_notification_and_first_read(self):
        d = await self.join()
        updated = replace(TARGET, title="Blossom | garden")
        self.server.update({updated.terminal_id: updated})
        await until(lambda: len(self.fake.calls("thread/read")) == 2)
        await asyncio.sleep(.02)
        self.assertTrue(d.attached and d.checking)
        send = asyncio.create_task(d.send("Pick", (), "naming13"))
        self.fake.threads[SID]["name"] = "Blossom"
        self.fake.emit(event("thread/name/updated", threadName="Blossom"))
        await send
        self.assertEqual(len(self.fake.calls("turn/start")), 1)
        self.assertFalse(self.fake.calls("thread/unsubscribe"))

    async def test_active_before_history_recovers_without_an_event(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, status="completed")]
        with patch.object(cx, "POLL", .04):
            d = await self.join()
            self.assertFalse({"send", "files", "stop"} & d.can)
            self.assertTrue({"send", "files"} <= d.soon)
            send = asyncio.create_task(d.send("Pick", (), "late1111"))
            self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM])]
            await until(lambda: d.turn == "spring")
            await send
            self.assertTrue(d.requests)
            self.assertTrue({"send", "files", "stop"} <= d.can)
            self.assertEqual(len(self.fake.calls("thread/resume")), 1)
            self.assertEqual(self.fake.calls("turn/steer")[0]["expectedTurnId"], "spring")
            reads = len(self.fake.calls("thread/turns/list"))
            await asyncio.sleep(.12)
            self.assertEqual(len(self.fake.calls("thread/turns/list")), reads)

    async def test_late_history_cannot_replace_a_newer_turn(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        with patch.object(cx, "POLL", .04):
            d = await self.join()
            self.fake.fault["thread/turns/list"] = "silent"
            await until(lambda: len(self.fake.calls("thread/turns/list")) >= 2)
            self.fake.emit(event("turn/started", turn=dict(TURN, id="summer")))
            self.fake.emit(dict(id=self.fake.seen[-1]["id"], result=dict(data=[dict(TURN, items=[ASYNC_ITEM])])))
            await until(lambda: d.turn)
            await d.set_engine("pear", None)
            self.assertEqual(d.turn, "summer")
            self.assertFalse(d.requests)

    async def test_unrelated_title_detaches_and_rejects_old_answer(self):
        t = replace(TARGET, session_id=None)
        d = await self.join(t)
        req = await self.prompt(d, request(**COMMAND))
        self.server.update({t.terminal_id: replace(t, title="Vegetables | garden")})
        self.assertTrue(d.attached)
        self.assertFalse(d.can & cx.WRITES)
        await until(lambda: not d.attached)
        with self.assertRaises(Reject):
            await d.answer(req.id, (Answer("decision", ("accept",)),))
        self.assertFalse(self.fake.replies)

    async def test_new_competing_pane_immediately_revokes_inference(self):
        t = replace(TARGET, session_id=None)
        d = await self.join(t)
        self.server.update({t.terminal_id: t, SECOND.terminal_id: replace(SECOND, session_id=None, title=t.title)})
        self.assertFalse(d.attached or d.can)
        await until(lambda: self.fake.calls("thread/unsubscribe"))
        self.assertFalse(self.server.backends)
        d = await self.join(t)
        self.server.update({t.terminal_id: t, SECOND.terminal_id: replace(SECOND, session_id=SID, title=t.title)})
        self.assertFalse(d.attached or d.can)
        await until(lambda: SECOND.terminal_id in self.server.backends)
        self.assertNotIn(t.terminal_id, self.server.backends)

    async def test_empty_or_not_loaded(self):
        self.fake.no_resume.add(SID)
        self.server.update({TARGET.terminal_id: TARGET, SECOND.terminal_id: SECOND})
        await until(lambda: self.fake.calls("thread/resume"))
        self.assertFalse(self.server.backends)
        self.assertEqual(len(self.fake.calls("thread/resume")), 1)
        self.fake.no_resume.clear()
        self.fake.emit(event("thread/started"))
        await until(lambda: self.server.backends)

    async def test_send_steer_stop_settings_queue_echo(self):
        d = await self.join()
        await d.send("Pick", ("/garden/basket.jpg", "/garden/pick me.md"), "phone100")
        self.assertEqual(d.turn, "spring")
        self.assertEqual(self.fake.calls("turn/start"), [
            dict(threadId=SID, clientUserMessageId="herdr-link:phone100",
                 input=[dict(type="localImage", path="/garden/basket.jpg"),
                        dict(type="text", text='"/garden/pick me.md" Pick')])])
        self.fake.emit(event("item/completed", turnId="spring",
                             item=dict(type="userMessage", id="apple", clientId="herdr-link:phone100", content=[])))
        await until(lambda: d.echoes)
        self.assertEqual(d.echoes, {"phone100": "apple"})
        await d.send("More", (), "phone101")
        self.assertEqual(self.fake.calls("turn/steer")[0]["expectedTurnId"], "spring")
        self.assertEqual(self.fake.calls("turn/steer")[0]["clientUserMessageId"], "herdr-link:phone101")
        self.fake.queue = [dict(id="fruit", input=[dict(type="text", text="seed")],
                                clientUserMessageId="herdr-link:phone101")]
        self.fake.emit(event("thread/queue/changed"))
        await until(lambda: d.queued)
        self.assertEqual(d.queued, (Queued("fruit", "seed", "phone101"),))
        with self.assertRaisesRegex(Reject, "not_running"):
            await d.stop("winter")
        stop = asyncio.create_task(d.stop("spring"))
        await until(lambda: self.fake.calls("turn/interrupt") and not d._writing)
        self.assertFalse(stop.done())
        self.assertEqual(self.fake.calls("turn/interrupt"), [dict(threadId=SID, turnId="spring")])
        self.fake.emit(event("turn/completed", turn=dict(TURN, status="interrupted")))
        await stop
        await until(lambda: d.state == "idle")
        await d.set_engine("pear", "high")
        self.assertEqual(self.fake.calls("thread/settings/update"), [dict(threadId=SID, model="pear", effort="high")])
        self.assertFalse(self.fake.calls("thread/queue/add"))

    async def test_compact_and_review_refusals_go_to_the_durable_queue_once(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        for kind in ("compact", "review"):
            self.fake.fault["turn/steer"] = not_steerable(kind)
            await d.send("Pick", ("/garden/fruit.png",), "queued-" + kind)
            params = self.fake.calls("turn/steer")[-1]
            self.assertEqual(params.pop("expectedTurnId"), "spring")
            self.assertEqual(params["clientUserMessageId"], "herdr-link:queued-" + kind)
            self.assertEqual(self.fake.calls("thread/queue/add")[-1], params)
            self.assertTrue({"send", "files"} <= d.soon)
        await until(lambda: len(d.queued) == 2)
        self.assertEqual([q.nonce for q in d.queued], ["queued-compact", "queued-review"])
        self.assertEqual(len(self.fake.calls("turn/steer")), 2)
        self.assertFalse(self.fake.calls("turn/start"))

    async def test_compaction_keeps_routes_and_does_not_guess_steerability(self):
        d = await self.join()
        d.event("turn/started", event("turn/started", turn=TURN))
        item = dict(type="contextCompaction", id="compact")
        d.event("item/started", event("item/started", turnId="spring", item=item))
        self.assertFalse({"send", "files"} & d.can)
        self.assertTrue({"send", "files"} <= d.soon)
        await d.send("Pick", (), "phone123")
        self.assertEqual(len(self.fake.calls("turn/steer")), 1)
        self.assertFalse(self.fake.calls("thread/queue/add"))
        d.event("item/completed", event("item/completed", turnId="spring", item=item))
        self.assertTrue({"send", "files"} <= d.can)
        self.assertFalse(d.soon)

    async def test_only_an_exact_refusal_allows_a_second_submission(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        for error in (dict(code=-32600, message="cannot steer a review turn"),
                      not_steerable("other"),
                      dict(code=-32600, message="expected active turn id `winter` but found `fall`"),
                      dict(code=-32600, message="no active turn to steer yet")):
            self.fake.fault["turn/steer"] = [error]
            with self.assertRaisesRegex(Reject, "unavailable"):
                await d.send("Pick", (), "phone234")
        self.assertEqual(len(self.fake.calls("turn/steer")), 4)
        self.assertFalse(self.fake.calls("turn/start") or self.fake.calls("thread/queue/add"))
        self.fake.fault["turn/steer"] = dict(not_steerable("compact"), code=-32603)
        with self.assertRaises(Uncertain):
            await d.send("Pick", (), "phone345")
        self.assertFalse(self.fake.calls("thread/queue/add"))

    async def test_no_retry_after_uncertain_queue_admission(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        self.fake.fault.update({"turn/steer": not_steerable("compact"), "thread/queue/add": "lost"})
        d = await self.join()
        with self.assertRaises(Uncertain):
            await d.send("Pick", (), "unknown1")
        self.assertEqual(len(self.fake.calls("thread/queue/add")), 1)
        self.assertEqual(len(self.fake.calls("turn/steer")), 1)
        self.assertFalse(self.fake.calls("turn/start"))

    async def test_steer_race_resubmits_once_with_the_same_input_and_client_id(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        self.fake.fault["turn/steer"] = [dict(code=-32600, message="no active turn to steer")]
        await d.send("Pick", (), "phone200")
        first, = self.fake.calls("turn/steer")
        start, = self.fake.calls("turn/start")
        self.assertEqual(first, dict(start, expectedTurnId="spring"))
        self.assertEqual(start["clientUserMessageId"], "herdr-link:phone200")
        self.fake.fault["turn/steer"] = [
            dict(code=-32600, message="expected active turn id `spring` but found `summer`")]
        await d.send("Sow", (), "phone201")
        first, retry = self.fake.calls("turn/steer")[1:]
        self.assertEqual(first["expectedTurnId"], "spring")
        self.assertEqual(retry, dict(first, expectedTurnId="summer"))
        self.assertEqual(d.turn, "summer")
        self.fake.fault["turn/steer"] = [
            dict(code=-32600, message="expected active turn id `summer` but found `fall`"),
            dict(code=-32600, message="expected active turn id `fall` but found `winter`")]
        with self.assertRaises(Reject):
            await d.send("Sow", (), "phone202")
        self.assertEqual(len(self.fake.calls("turn/steer")), 5)
        self.assertEqual(len(self.fake.calls("turn/start")), 1)

    async def test_overload_is_busy_and_retried_without_disconnect(self):
        d = await self.join()
        busy = dict(code=-32001, message="overloaded")
        draining = dict(code=-32600, message="Server is draining", data=dict(reason="serverShuttingDown"))
        self.fake.fault["turn/start"] = [busy]
        await d.send("Pick", (), "phone400")
        self.fake.fault["turn/steer"] = [draining]
        await d.send("Pick", (), "phone401")
        for method in ("turn/start", "turn/steer"):
            first, retry = self.fake.calls(method)
            self.assertEqual(first, retry)
        self.fake.fault["turn/steer"] = busy
        async with asyncio.timeout(6):
            with self.assertRaisesRegex(Reject, "busy"):
                await d.send("Pick", (), "phone402")
        self.assertTrue(d.attached)
        self.assertEqual(self.fake.connections, 1)

    async def test_workspace_pause_is_rejected_before_dispatch(self):
        d = await self.join()
        self.fake.fault["turn/start"] = [
            dict(code=-32600, message="Workspace change in progress; retry when it completes")]
        await d.send("Pick", (), "pause001")
        first, retry = self.fake.calls("turn/start")
        self.assertEqual(first, retry)
        self.assertEqual(self.fake.connections, 1)

    async def test_recheck_permission_and_prompt_before_retry(self):
        import herdr
        d = await self.join()
        self.fake.fault["turn/start"] = [dict(code=-32001, message="overloaded")]
        calls = []

        def check():
            calls.append(asyncio.current_task())
            if len(calls) == 2:
                raise Reject("expired")

        pane = dict(kind="codex", pane_id=TARGET.pane_id, terminal_title=TARGET.title)
        with before_write.set(check), patch.object(herdr, "resolve", return_value=pane), \
             patch.object(herdr, "foreground", return_value=TARGET.group):
            with self.assertRaisesRegex(Reject, "expired"):
                await d.send("Pick", (), "phone500")
        self.assertEqual(calls, [asyncio.current_task()] * 2)
        self.assertEqual(len(self.fake.calls("turn/start")), 1)
        self.fake.fault["turn/start"] = "silent"
        send = asyncio.create_task(d.send("Pick", (), "phone501"))
        await until(lambda: len(self.fake.calls("turn/start")) == 2)
        self.fake.ask(request(**COMMAND))
        self.fake.emit(dict(id=self.fake.seen[-1]["id"], error=dict(code=-32001, message="overloaded")))
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await send
        self.assertEqual(len(self.fake.calls("turn/start")), 2)
        self.assertTrue(d.attached and not d._writing)

    async def test_child_selected_after_refusal_before_the_next_snapshot(self):
        import herdr
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        self.fake.fault["turn/steer"] = not_steerable("compact")
        pane = dict(kind="codex", pane_id=TARGET.pane_id, terminal_title="Seed | garden")
        with before_write.set(lambda: None), patch.object(herdr, "resolve", return_value=pane), \
             patch.object(herdr, "foreground", return_value=TARGET.group):
            with self.assertRaisesRegex(Reject, "changed"):
                await d.send("Pick", (), "child456")
        self.assertEqual(len(self.fake.calls("turn/steer")), 1)
        self.assertFalse(self.fake.calls("thread/queue/add"))

    async def test_late_server_request_cannot_be_answered_in_a_different_turn(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        old = await self.prompt(d, request(**COMMAND))
        self.fake.emit(event("turn/started", turn=dict(TURN, id="summer")))
        await until(lambda: d.turn == "summer")
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await d.answer(old.id, (Answer("decision", ("accept",)),))
        self.assertFalse(self.fake.replies)

    async def test_permission_guard_is_last_before_every_effect_only(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        order = []
        frame = cx._frame

        def pack(data):
            order.append("frame")
            return frame(data)

        def check():
            order.append("check")
            raise Reject("changed")

        with before_write.set(check), patch.object(cx, "_frame", pack):
            await d.refresh_queue()
            for action in (d.send("Pick", (), "phone600"), d.stop("spring"), d.set_engine(None, "low")):
                with self.assertRaisesRegex(Reject, "changed"):
                    await action
            req = await self.prompt(d, request(**COMMAND))
            with self.assertRaisesRegex(Reject, "changed"):
                await d.answer(req.id, (Answer("decision", ("accept",)),))
        self.assertEqual(order, ["frame"] + ["frame", "check"] * 4)
        self.assertFalse(self.fake.replies or self.fake.calls("turn/interrupt")
                         or self.fake.calls("thread/settings/update") or self.fake.calls("turn/steer"))
        self.assertTrue(d.attached)

    async def test_answer_and_stop_never_follow_a_steer_race_or_queue(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM])]
        d = await self.join()
        req, = d.requests.values()
        answers = (Answer(req.questions[0].id, text="Pear"),)
        for error in (not_steerable("compact"), dict(code=-32600, message="no active turn to steer"),
                      dict(code=-32600, message="expected active turn id `spring` but found `summer`")):
            self.fake.fault["turn/steer"] = self.fake.fault["turn/interrupt"] = error
            with self.assertRaises(Reject):
                await d.answer(req.id, answers)
            with self.assertRaises(Reject):
                await d.stop("spring")
        self.assertEqual(len(self.fake.calls("turn/steer")), 3)
        self.assertEqual(len(self.fake.calls("turn/interrupt")), 3)
        self.assertFalse(self.fake.calls("turn/start") or self.fake.calls("thread/queue/add"))

    async def test_interrupt_waits_for_this_turn_before_the_next_send(self):
        d = await self.join()
        for end in (event("turn/completed", turn=dict(TURN, status="interrupted")),
                    event("thread/status/changed", status=dict(type="idle"))):
            self.fake.emit(event("turn/started", turn=TURN))
            await until(lambda: d.turn == "spring")
            count = len(self.fake.calls("turn/interrupt"))
            stop = asyncio.create_task(d.stop("spring"))
            await until(lambda: len(self.fake.calls("turn/interrupt")) > count and not d._writing)
            self.fake.emit(event("turn/completed", turn=dict(TURN, id="winter", status="completed")))
            await d.set_engine("pear", None)  # a read barrier, other writes are still possible
            self.assertFalse(stop.done())
            self.fake.emit(end)
            await stop
            await d.send("Plant", (), "afterstop")
            self.assertFalse(self.fake.calls("turn/steer"))
        self.assertEqual(len(self.fake.calls("turn/start")), 2)

    async def test_interrupt_end_before_reply_and_uncertain_without_end(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        self.fake.fault["turn/interrupt"] = "silent"
        stop = asyncio.create_task(d.stop("spring"))
        await until(lambda: self.fake.calls("turn/interrupt"))
        self.fake.emit(event("turn/completed", turn=dict(TURN, status="interrupted")))
        self.fake.emit(dict(id=self.fake.seen[-1]["id"], result={}))
        await stop
        self.fake.fault.clear()
        self.fake.emit(event("turn/started", turn=TURN))
        await until(lambda: d.turn)
        with self.assertRaises(Uncertain):
            await d.stop("spring")
        self.assertEqual(d.turn, "spring")
        self.assertFalse(d._writing)
        stop = asyncio.create_task(d.stop("spring"))
        await until(lambda: len(self.fake.calls("turn/interrupt")) == 3 and not d._writing)
        self.server.update({})
        with self.assertRaises(Uncertain):
            await stop

    async def test_unreadable_change_replaces_known_lines_and_keeps_its_neighbour(self):
        d = await self.join()
        d._patch("flower", [dict(path="a", diff="+pear")])
        shown = await self.prompt(d, request(cx.FILE))
        self.fake.ask(request(number=9, **COMMAND))
        await until(lambda: len(d.requests) == 2)
        for changes in ([dict(path="a", diff="   ")], [dict(diff="+pear")], [dict(path="", diff="+pear")]):
            with self.subTest(changes=changes):
                d._patch("flower", changes)
                current, other = d.requests.values()
                self.assertNotEqual(shown.id, current.id)
                self.assertEqual(current.questions[0].options, (STOP,))
                self.assertIn(YES, other.questions[0].options)
                with self.assertRaisesRegex(Reject, "prompt_changed"):
                    await d.answer(shown.id, (Answer("decision", ("accept",)),))
        self.assertFalse(self.fake.replies)

    async def test_missing_command_allows_only_advertised_refusals(self):
        d = await self.join()
        for kind in ("command", "humanCommand", "writeStdin"):
            with self.subTest(kind=kind):
                self.fake.ask(request(kind=kind, command=" ", availableDecisions=["accept", "decline", "cancel"]))
                await d.refresh_queue()
                req, = d.requests.values()
                self.assertEqual([o.id for o in req.questions[0].options], ["decline", "cancel"])
                with self.assertRaises(Reject):
                    await d.answer(req.id, (Answer("decision", ("accept",)),))
                await d.answer(req.id, (Answer("decision", ("cancel",)),))

    async def test_optional_secret_input_stays_with_terminal_without_locking_send(self):
        d = await self.join()
        d.event("turn/started", event("turn/started", turn=TURN))
        self.fake.ask(request(cx.INPUT, isBlocking=False, questions=[dict(id="secret", question="Code?", isSecret=True)]))
        self.fake.emit(event("thread/status/changed", status=dict(ACTIVE, activeFlags=["waitingOnUserInput"])))
        await d.refresh_queue()
        self.assertTrue(d.terminal_request)
        self.assertFalse(d.requests)
        self.assertEqual(d.state, "needs_you")
        self.assertIn("send", d.can)
        await d.send("next", (), "phone305")
        self.fake.resolve(8)
        self.fake.emit(event("thread/status/changed", status=ACTIVE))
        await until(lambda: d.state == "working")
        self.assertFalse(d.terminal_request)

    async def test_terminal_only_request_does_not_hide_timed_input(self):
        d = await self.join()
        d.event("turn/started", event("turn/started", turn=TURN))
        d.event("thread/status/changed", event("thread/status/changed", status=WAITING))
        d.event(cx.MCP, request(cx.MCP, number=9, mode="url"))
        req = await self.prompt(d, request(cx.INPUT, isBlocking=False, questions=[dict(id="fruit", question="Which?")]))
        self.assertTrue({"requests", "answer", "stop"} <= d.can)
        self.assertNotIn("send", d.can)
        self.assertTrue(d.terminal_request)
        await d.answer(req.id, (Answer("fruit", text="pear"),))
        # Alone it is one for the screen, as without a server.
        self.assertFalse(d.can & {"requests", "answer", "send"})
        self.assertEqual(d.state, "needs_you")

    async def test_two_opposite_answers_can_share_one_resolution(self):
        d = await self.join()
        async with cx.CodexServer(lambda tid: None) as other:
            other.update({TARGET.terminal_id: TARGET})
            await until(lambda: other.backends)
            peer = other.backends[TARGET.terminal_id]
            req = await self.prompt(d, request(**COMMAND))
            await until(lambda: peer.requests)
            peer_req, = peer.requests.values()
            self.fake.fault[None] = ["silent"]
            phone = asyncio.create_task(d.answer(req.id, (Answer("decision", ("accept",)),)))
            await until(lambda: self.fake.replies)
            await peer.answer(peer_req.id, (Answer("decision", ("cancel",)),))
            await phone
            self.assertEqual([r["result"]["decision"] for r in self.fake.replies], ["accept", "cancel"])
            self.assertFalse(d.requests or peer.requests)

    async def test_patch_needs_both_a_destination_and_the_change(self):
        d = await self.join()
        for changes in ([], [dict(path="a")], [dict(path="b", diff="+shown"), dict(path="a")]):
            d._patch("flower", changes)
            req = await self.prompt(d, request(cx.FILE))
            self.assertIn("answer", d.can)
            self.assertEqual(req.questions[0].options, (STOP,))
            with self.assertRaises(Reject):
                await d.answer(req.id, (Answer("decision", ("acceptForSession",)),))
            await d.answer(req.id, (Answer("decision", ("cancel",)),))
        self.assertEqual([v["result"] for v in self.fake.replies], [dict(decision="cancel")] * 3)

    async def test_unsupported_request_alongside_a_command(self):
        d = await self.join()
        req = await self.prompt(d, request(**COMMAND))
        for mode in ("url", "openai/form", "openaiForm", "openai/userVerification", "form"):
            self.fake.ask(request(cx.MCP, number=9, mode=mode, serverName="shed", message="Count",
                                  requestedSchema=dict(type="object", properties=dict(count=dict(type="number")))))
            await d.refresh_queue()
            self.assertEqual(d.requests, {req.id: req})
            self.assertTrue(d.attached)
            self.assertTrue({"answer", "requests", "stop"} <= d.can)
            with self.assertRaises(Reject):
                await d.send("next", (), "phone303")
        await d.answer(req.id, (Answer("decision", ("accept",)),))
        self.assertEqual(d.state, "needs_you")
        self.assertTrue(d.attached)
        self.fake.resolve(9)
        await until(lambda: d.state == "idle")

    async def test_mcp_uses_the_terminals_display_parameters(self):
        meta = dict(codex_approval_kind="mcp_tool_call", tool_name="pick", tool_params=dict(internal="private"),
                    tool_params_display=[dict(name="tree", display_name="果树", value="pear")])
        req, _ = cx._request(cx.MCP, dict(mode="form", serverName="shed", message="Pick fruit?", _meta=meta,
                                         requestedSchema=dict(type="object", properties={})))
        shown = req.questions[0].detail
        self.assertIn("果树", shown)
        self.assertIn("pear", shown)
        self.assertNotIn("private", shown)

    async def test_plain_confirmation_with_advertised_persistence(self):
        d = await self.join()
        for pick, result in (("always", dict(action="accept", _meta=dict(persist="always"))),
                             ("decline", dict(action="decline")), ("cancel", dict(action="cancel"))):
            self.fake.ask(request(cx.MCP, mode="form", serverName="shed", message="Pick fruit?",
                                  requestedSchema=dict(type="object", properties={}), _meta=dict(persist=["always"])))
            await d.refresh_queue()
            req, = d.requests.values()
            self.assertEqual([o.id for o in req.questions[0].options], ["accept", "always", "decline", "cancel"])
            await d.answer(req.id, (Answer("decision", (pick,)),))
            self.assertEqual(self.fake.replies[-1]["result"], result)

    async def test_mcp_choices_and_parameters(self):
        d = await self.join()
        base = dict(mode="form", serverName="shed", message="Pick fruit?",
                    requestedSchema=dict(type="object", properties={}))
        meta = dict(codex_approval_kind="mcp_tool_call", tool_name="pick", tool_params=dict(tree="pear"),
                    persist=["always", "session"])
        for pick, result in [("accept", dict(action="accept")),
                             ("session", dict(action="accept", _meta=dict(persist="session"))),
                             ("always", dict(action="accept", _meta=dict(persist="always"))),
                             ("cancel", dict(action="cancel", _meta=dict(codex_approval_cancellation_reason="user")))]:
            d.event(cx.MCP, request(cx.MCP, _meta=meta, **base))
            req, = d.requests.values()
            q, = req.questions
            self.assertIn("pear", q.detail)
            self.assertIn("pick", q.detail)
            self.assertEqual([o.id for o in q.options], ["accept", "session", "always", "cancel"])
            self.assertEqual([o.role for o in q.options], ["accept", "accept_more", "accept_more", "reject"])
            self.fake.open[8] = request(cx.MCP, **base)
            await d.answer(req.id, (Answer(q.id, (pick,)),))
            self.assertEqual(self.fake.replies[-1]["result"], result)
        req, _ = cx._request(cx.MCP, dict(base, _meta=dict(meta, persist="session")))
        self.assertNotIn("always", [o.id for o in req.questions[0].options])
        req, _ = cx._request(cx.MCP, base)
        self.assertEqual([o.id for o in req.questions[0].options], ["accept", "decline", "cancel"])

    async def test_mcp_typed_fields_are_not_display_labels(self):
        d = await self.join()
        fields = dict(name=dict(type="string"), ripe=dict(type="boolean"),
                      tree=dict(type="string", oneOf=[dict(title="梨", const="pear"), dict(title="桃", const="peach")]),
                      count=dict(type="string", enum=["one", "two"]))
        msg = request(cx.MCP, serverName="shed", message="Choose", mode="form",
                      requestedSchema=dict(type="object", required=["name", "ripe", "tree"], properties=fields))
        self.fake.ask(msg)
        await d.refresh_queue()
        req, = d.requests.values()
        self.assertEqual(req.kind, "choice")
        for q in req.questions:
            self.assertIn("shed", q.note)
            self.assertIn("Choose", q.note)
        await d.answer(req.id, (Answer("name", text=" 春 "), Answer("ripe", ("2",)),
                                Answer("tree", ("1",)), Answer("count", ("skip",))))
        self.assertEqual(self.fake.replies[-1]["result"], dict(action="accept", content=dict(name="春", ripe=False, tree="pear")))

    async def test_optional_input_waiting_flag_and_expiry(self):
        from sessions import QuestionView
        d = await self.join()
        self.fake.emit(event("turn/started", turn=TURN))
        req = await self.prompt(d, request(cx.INPUT, isBlocking=False, questions=[dict(id="tree", question="Tree?")]))
        def flags(*values):
            d.event("thread/status/changed", event("thread/status/changed", status=dict(ACTIVE, activeFlags=list(values))))
        flags("waitingOnUserInput")
        self.assertTrue(req.optional)
        self.assertTrue(QuestionView(SID, req).prompt["optional"])
        self.assertTrue({"answer", "requests", "send"} <= d.can)
        await d.send("next", (), "phone304")
        flags("waitingOnUserInput", "waitingOnApproval")
        self.assertFalse({"answer", "send"} & d.can)
        flags("waitingOnUserInput")
        self.fake.resolve(8)
        await until(lambda: not d.requests)
        with self.assertRaises(Reject):
            await d.answer(req.id, (Answer("tree", text="pear"),))
        self.assertFalse(self.fake.replies)

    async def test_permission_scopes_and_second_confirmation(self):
        d = await self.join()
        profile = dict(network=dict(enabled=True))
        for i, result in enumerate([dict(permissions=profile, scope="turn"),
                                    dict(permissions=profile, scope="turn", strictAutoReview=True),
                                    dict(permissions=profile, scope="session"),
                                    dict(permissions={}, scope="turn")]):
            req = await self.prompt(d, request(cx.PERMISSIONS, permissions=profile))
            q, = req.questions
            self.assertEqual([o.hint for o in q.options], ["y", "r", "a", "d"])
            self.assertEqual(q.options[2].role, "accept_more")
            await d.answer(req.id, (Answer(q.id, (q.options[i].id,)),))
            self.assertEqual(self.fake.replies[-1]["result"], result)

    async def test_words_beside_the_options(self):
        from sessions import QuestionView
        d = await self.join()
        question = dict(id="tree", question="Which?", options=[dict(label="梨"), dict(label="桃")])
        for other in (False, True):
            req = await self.prompt(d, request(cx.INPUT, questions=[dict(question, isOther=other)]))
            # Nothing that is not in the terminal stands between the options.
            self.assertEqual([o["label"] for o in QuestionView(SID, req).prompt["options"]][:2], ["梨", "桃"])
            self.assertLessEqual(len(QuestionView(SID, req).prompt["options"]), 3)
            await d.answer(req.id, (Answer("tree", (req.questions[0].options[0].id,), " 留一棵 "),))
            self.assertEqual(self.fake.replies[-1]["result"]["answers"]["tree"]["answers"], ["梨", "user_note: 留一棵"])
        for options, text, wanted in [(None, "三棵", ["user_note: 三棵"]),
                                      (question["options"], "树", ["None of the above", "user_note: 树"])]:
            req = await self.prompt(d, request(cx.INPUT, questions=[dict(question, options=options, isOther=True)]))
            view = QuestionView(SID, req)
            with self.assertRaises(Reject):
                view.accept(dict(text="  "))
            await d.answer(req.id, view.accept(dict(text=text)))
            self.assertEqual(self.fake.replies[-1]["result"]["answers"]["tree"]["answers"], wanted)

    async def test_first_async_answer_precedes_interruption_and_skip_is_local(self):
        from sessions import QuestionView
        d = await self.join()
        for skip in (True, False):
            self.fake.emit(event("turn/started", turn=TURN))
            self.fake.emit(event("item/completed", turnId="spring", item=ASYNC_ITEM))
            await until(lambda: d.requests)
            req, = d.requests.values()
            view = QuestionView(SID, req)
            answer = view.accept(dict(option="skip" if skip else "1"))
            self.assertIsNotNone(answer)
            await d.answer(req.id, answer)
            rest, = d.requests.values()
            self.assertEqual(rest.questions, req.questions[1:])
            self.assertEqual(QuestionView(SID, rest).prompt.get("step"), "2/2")
            self.assertEqual(len(self.fake.calls("turn/steer")), int(not skip))
            self.fake.emit(event("turn/completed", turn=dict(TURN, status="interrupted")))
            await until(lambda: not d.requests)
        text = self.fake.calls("turn/steer")[0]["input"][0]["text"]
        self.assertEqual(json.loads(text[len(cx.OPEN):-len(cx.CLOSE)]),
                         [dict(answer="Apple", question="Fruit?", questionItemId=req.questions[0].id)])
        self.assertIn(r"\u0040", cx._async_text([replace(req.questions[0], title="@a")],
                                                 {req.questions[0].id: dict(answers=["Yes"])}))

    async def test_plan_only_belongs_to_an_observed_completed_turn(self):
        d = await self.join()
        def emit(method, **params):
            d.event(method, event(method, **params))
        plan = dict(type="plan", text="Pick pears", id="p")
        emit("turn/started", turn=TURN)
        emit("item/completed", turnId="other", item=plan)
        emit("turn/completed", turn=dict(TURN, status="completed"))
        self.assertIsNone(d.proposal)
        emit("turn/started", turn=TURN)
        emit("item/completed", turnId="spring", item=plan)
        self.assertIsNone(d.proposal)
        emit("thread/status/changed", status=dict(type="idle"))
        self.assertIsNone(d.proposal)
        emit("turn/completed", turn=dict(TURN, id="other", status="completed"))
        self.assertIsNone(d.proposal)
        emit("turn/completed", turn=dict(TURN, status="completed"))
        self.assertEqual(d.proposal, ("spring", "Pick pears"))
        emit("turn/started", turn=dict(TURN, id="summer"))
        self.assertIsNone(d.proposal)
        emit("item/completed", turnId="summer", item=plan)
        emit("turn/completed", turn=dict(TURN, id="summer", status="interrupted"))
        self.assertIsNone(d.proposal)

    async def test_all_approval_responses(self):
        d = await self.join()
        command = dict(acceptWithExecpolicyAmendment=dict(execpolicy_amendment=["printf", "plum"]))
        network = dict(applyNetworkPolicyAmendment=dict(network_policy_amendment=dict(host="example.test", action="allow")))
        profile = dict(network=dict(enabled=True))
        self.fake.emit(event("item/started", item=dict(type="fileChange", id="flower", changes=[dict(path="tree", diff="+pear")])))
        for msg, option, result in [
            (request(**COMMAND), "accept", dict(decision="accept")),
            (request(command="printf plum", availableDecisions=[command]), "exec", dict(decision=command)),
            (request(command="fetch", availableDecisions=[network]), "network", dict(decision=network)),
            (request(cx.FILE), "cancel", dict(decision="cancel")),
            (request(cx.FILE, availableDecisions=["acceptForSession"]), "acceptForSession", dict(decision="acceptForSession")),
            (request(cx.PERMISSIONS, permissions=profile), "accept", dict(permissions=profile, scope="turn")),
            (request(cx.PERMISSIONS, permissions=profile), "decline", dict(permissions={}, scope="turn")),
            (request(cx.MCP, mode="form", serverName="trellis", message="Allow?",
                     requestedSchema=dict(type="object", properties={})), "accept", dict(action="accept", content={})),
            (dict(id="legacy", method="applyPatchApproval", params=dict(conversationId=SID, fileChanges={"tree": {}})),
             "cancel", dict(decision="abort")),
            (dict(id="legacy", method="execCommandApproval", params=dict(conversationId=SID, command=["date"])),
             "accept", dict(decision="approved")),
        ]:
            req = await self.prompt(d, msg)
            self.assertEqual(req.kind, "approval")
            self.assertEqual(d.state, "needs_you")
            q, = req.questions
            if msg["method"] == cx.FILE:
                self.assertEqual(q.detail, "tree")
            if option in ("acceptForSession", "exec", "network"):
                self.assertEqual(q.options[0].role, "accept_more")
            with self.assertRaises(Reject):
                await d.answer(req.id, (Answer(q.id, ("grantEverything",)),))
            await d.answer(req.id, (Answer(q.id, (option,)),))
            self.assertFalse(d.requests)
            self.assertEqual(self.fake.replies[-1], dict(id=msg["id"], result=result))

    async def test_command_matches_terminal_and_preserves_rule(self):
        d = await self.join()
        args = ["/bin/zsh", "-lc", "printf plum"]
        prefix = dict(acceptWithExecpolicyAmendment=dict(execpolicy_amendment=args))
        req = await self.prompt(d, request(command="/bin/zsh -lc 'printf plum'", environmentId="local",
                                           reason="Check the harvest", availableDecisions=["accept", prefix, "cancel"]))
        q, = req.questions
        self.assertEqual(q.title, "Would you like to run the following command?")
        self.assertEqual(q.detail, "printf plum")
        self.assertEqual(q.note, "Environment: local\n\nCheck the harvest")
        self.assertFalse(q.header or q.diff or q.warning)
        self.assertEqual(q.options, (YES, Option("exec", "Yes, and don't ask again for commands that start with `printf plum`",
                                                 "accept_more", "p"), STOP))
        await d.answer(req.id, (Answer(q.id, ("exec",)),))
        self.assertEqual(self.fake.replies[-1]["result"], dict(decision=prefix))
        command = "/bin/sh -c 'printf plum' && printf apple"
        req = await self.prompt(d, request(command=command, availableDecisions=["accept", "acceptForSession",
                                                                                "decline", "cancel"]))
        q, = req.questions
        self.assertEqual(q.detail, command)
        self.assertEqual(q.options, (YES, Option("acceptForSession",
                                                "Yes, and don't ask again for this command in this session",
                                                "accept_more", "a"),
                                     Option("decline", "No, continue without running it", "reject", "d"), STOP))

    async def test_host_is_visible_in_warning_and_decisions_remain_ordered(self):
        d = await self.join()
        host = "orchard.example"
        allow, deny = [dict(applyNetworkPolicyAmendment=dict(network_policy_amendment=dict(host=host, action=a)))
                       for a in ("allow", "deny")]
        req = await self.prompt(d, request(networkApprovalContext=dict(host=host, protocol="https"),
                                           availableDecisions=["accept", "acceptForSession", allow, "cancel", deny]))
        q, = req.questions
        self.assertEqual(q.title, 'Do you want to approve network access to "orchard.example"?')
        self.assertEqual(q.warning, "Network access: https://orchard.example")
        self.assertFalse(q.note or q.detail)
        self.assertEqual([(o.label, o.role, o.hint) for o in q.options], [
            ("Yes, just this once", "accept", "y"),
            ("Yes, and allow this host for this conversation", "accept_more", "a"),
            ("Yes, and allow this host in the future", "accept_more", "p"),
            (STOP.label, STOP.role, STOP.hint),
            ("No, and block this host in the future", "neutral", "d")])
        await d.answer(req.id, (Answer(q.id, (q.options[-1].id,)),))
        self.assertEqual(self.fake.replies[-1]["result"], dict(decision=deny))

    async def test_extra_permissions_visible_outside_command(self):
        d = await self.join()
        entries = [dict(path=dict(type="path", path="/basket"), access="write"),
                   dict(path=dict(type="special", value=dict(kind="project_roots", subpath="seed")), access="read"),
                   dict(path=dict(type="glob_pattern", pattern="*.dry"), access="deny")]
        profile = dict(network=dict(enabled=True), fileSystem=dict(read=["/shed"], write=["/garden"],
                                                                   entries=entries, globScanMaxDepth=2))
        req = await self.prompt(d, request(**COMMAND, additionalPermissions=profile))
        q, = req.questions
        self.assertEqual(q.detail, COMMAND["command"])
        self.assertEqual(q.warning, "Network access: enabled\nRead: /shed\nWrite: /garden\nWrite: /basket\n"
                         "Read: project_roots/seed\nDeny: *.dry\nGlob scan depth: 2")
        self.assertEqual(q.options, (YES, STOP))
        self.fake.resolve(8)
        await until(lambda: not d.requests)
        permissions = await self.prompt(d, request(cx.PERMISSIONS, permissions=profile, reason="Count fruit"))
        p, = permissions.questions
        self.assertEqual(p.title, "Would you like to grant these permissions?")
        self.assertEqual(p.note, "Count fruit")
        self.assertEqual(p.warning, q.warning)
        self.assertFalse(p.detail)
        self.assertEqual([o.label for o in p.options], ["Yes, grant these permissions for this turn",
                                                        "Yes, grant for this turn with strict auto review",
                                                        "Yes, grant these permissions for this session",
                                                        "No, continue without permissions"])

    async def test_edits_show_unified_diff_and_file_scope(self):
        d = await self.join()
        changes = [dict(path="trees", kind=dict(type="update", move_path="plants"), diff="@@ -1 +1 @@\n-oak\n+pear"),
                   dict(path="fruit", kind=dict(type="add"), diff="apple\nplum\n"),
                   dict(path="seeds", kind=dict(type="delete"), diff="pips\n"),
                   dict(path="notes", kind=dict(type="update"), diff="--- a/notes\n+++ b/notes\n@@ -1 +1 @@\n-a\n+b\n")]
        self.fake.emit(event("item/started", item=dict(type="fileChange", id="flower", changes=changes)))
        req = await self.prompt(d, request(cx.FILE, reason="Sort the harvest"))
        q, = req.questions
        self.assertEqual(q.title, "Would you like to make the following edits?")
        self.assertEqual(q.detail, "trees\nplants\nfruit\nseeds\nnotes")
        self.assertEqual(q.note, "Sort the harvest")
        self.assertEqual(q.options, (YES, Option("acceptForSession", "Yes, and don't ask again for these files",
                                                 "accept_more", "a"), STOP))
        self.assertEqual(q.diff, "--- a/trees\n+++ b/plants\n@@ -1 +1 @@\n-oak\n+pear\n"
                         "--- /dev/null\n+++ b/fruit\n@@ -0,0 +1,2 @@\n+apple\n+plum\n"
                         "--- a/seeds\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-pips\n"
                         "--- a/notes\n+++ b/notes\n@@ -1 +1 @@\n-a\n+b\n")
        await d.answer(req.id, (Answer(q.id, ("acceptForSession",)),))
        self.assertEqual(self.fake.replies[-1]["result"], dict(decision="acceptForSession"))
        grant = await self.prompt(d, request(cx.FILE, grantRoot="/garden"))
        g, = grant.questions
        self.assertEqual(g.note, "Apply proposed file edits")
        self.assertIn("/garden", g.warning)
        self.assertEqual(g.options[0].role, "accept_more")

    async def test_late_patch_updates_in_place_and_invalidates_old_answers(self):
        d = await self.join()
        old = await self.prompt(d, request(cx.FILE))
        self.assertTrue({"requests", "answer"} <= d.can)
        self.assertEqual(old.questions[0].options, (STOP,))
        with self.assertRaisesRegex(Reject, "invalid"):
            await d.answer(old.id, (Answer("decision", ("accept",)),))
        self.fake.ask(request(number=9, **COMMAND))
        await until(lambda: len(d.requests) == 2)
        other = list(d.requests.values())[1]
        for fruit in ("apple", "plum"):
            change = dict(path="notes", kind=dict(type="add"), diff=fruit)
            patch = event("item/fileChange/patchUpdated", itemId="flower", changes=[change])
            self.fake.emit(patch)
            await until(lambda: old.id not in d.requests)
            first, second = d.requests.values()
            self.assertEqual(d.can, ABILITIES)
            self.assertIs(other, second)
            self.assertEqual(first.questions[0].detail, "notes")
            self.assertTrue(first.questions[0].diff.endswith("+" + fruit + "\n"))
            with self.assertRaisesRegex(Reject, "prompt_changed"):
                await d.answer(old.id, (Answer("decision", ("accept",)),))
            self.assertFalse(self.fake.replies)
            old = first
        self.fake.emit(patch)
        self.fake.resolve(9)
        await until(lambda: len(d.requests) == 1)
        self.assertIs(d.requests[first.id], first)
        await d.answer(first.id, (Answer("decision", ("cancel",)),))
        self.assertEqual(self.fake.replies, [dict(id=8, result=dict(decision="cancel"))])

    async def test_diff_limit_is_in_bytes_at_last_whole_line(self):
        d = await self.join()
        line = "+梨" * 8 + "\n"
        changes = [dict(path="list", kind=dict(type="update"), diff="@@ -1 +1 @@\n" + line * 1200),
                   dict(path="extra", kind=dict(type="add"), diff="later")]
        self.fake.emit(event("item/started", item=dict(type="fileChange", id="flower", changes=changes)))
        req = await self.prompt(d, request(cx.FILE))
        q, = req.questions
        self.assertEqual(q.detail, "list\nextra")
        self.assertTrue(q.diff.endswith(line))
        self.assertLessEqual(len(q.diff.encode()), 32768)
        self.assertGreater(len((q.diff + line).encode()), 32768)
        self.assertIn("Diff truncated", q.note)  # nobody approves what he cannot see

    async def test_changed_tail_of_cut_patch_invalidates_approval(self):
        d = await self.join()
        first = dict(path="list", kind=dict(type="add"), diff="pear\n" * 9000)
        last = dict(path="extra", kind=dict(type="add"), diff="apple")
        def update(*changes):
            d.event("item/fileChange/patchUpdated", event("item/fileChange/patchUpdated",
                                                         itemId="flower", changes=list(changes)))
        update(first, last)
        old = await self.prompt(d, request(cx.FILE))
        changed = dict(first, diff="pear\n" * 8999 + "lime\n")
        for changes in ((changed, last), (changed, dict(last, diff="plum"))):
            update(*changes)
            new, = d.requests.values()
            self.assertEqual(new.questions, old.questions)
            self.assertNotEqual(new.id, old.id)
            with self.assertRaisesRegex(Reject, "prompt_changed"):
                await d.answer(old.id, (Answer("decision", ("accept",)),))
            update(*changes)
            self.assertIs(d.requests[new.id], new)
            old = new
        self.assertFalse(self.fake.replies)

    async def test_grouped_multiselect_and_free_text(self):
        from sessions import QuestionView
        d = await self.join()
        options = [dict(label="Apple", description="red"), dict(label="Pear", description="green")]
        msg = request(cx.INPUT, questions=[dict(id="fruit", question="Which?", header="Fruit", options=options,
                                                multiSelect=True, isOther=True),
                                           dict(id="how", question="How many?", options=None)])
        req = await self.prompt(d, msg)
        shown = QuestionView(SID, req).prompt
        self.assertNotIn("optional", shown)
        self.assertTrue(shown.get("batch"))
        self.assertTrue(req.questions[0].multi)
        self.assertEqual(req.questions[0].options[0].hint, "red")
        first = Answer("fruit", ("2", "1"), "Lime")
        with self.assertRaises(Reject):
            await d.answer(req.id, (first,))
        with self.assertRaises(Reject):
            await d.answer(req.id, (first, first))
        self.assertFalse(self.fake.replies)
        await d.answer(req.id, (Answer("how", text="3"), first))
        self.assertEqual(self.fake.replies[0]["result"], dict(answers={
            "fruit": dict(answers=["Apple", "Pear", "Lime"]), "how": dict(answers=["user_note: 3"])}))

    async def test_async_recovered_and_answered_like_terminal(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM])]
        d = await self.join()
        req, = d.requests.values()
        one, two = req.questions
        self.assertEqual(one.id, '["request_user_input_async","call_a",0]')
        await d.answer(req.id, (Answer(one.id, ("2",)),))
        rest, = d.requests.values()
        self.assertEqual(rest.questions, (two,))
        await d.answer(rest.id, (Answer(two.id, text="Three"),))
        expected = ('<send_user_message_question_reply>\n'
                    r'[{"answer":"Pear","question":"Fruit?","questionItemId":"[\"request_user_input_async\",\"call_a\",0]"},'
                    r'{"answer":"Three","question":"How many?","questionItemId":"[\"request_user_input_async\",\"call_a\",1]"}]'
                    '\n</send_user_message_question_reply>')
        self.assertEqual([c["input"][0]["text"] for c in self.fake.calls("turn/steer")],
                         [cx.OPEN + "\n[" + row + "]\n" + cx.CLOSE
                          for row in expected.splitlines()[1][1:-1].replace("},{", "}|{").split("|")])
        self.assertFalse(d.requests or self.fake.replies)
        self.fake.emit(event("item/completed", turnId="spring", item=dict(ASYNC_ITEM, id="call_b")))
        await until(lambda: d.requests)
        old, = d.requests.values()
        self.fake.emit(event("item/completed", turnId="spring", item=dict(type="userMessage", id="u1",
                             content=[dict(type="text", text=expected.replace("call_a", "call_b"))])))
        await until(lambda: not d.requests)
        with self.assertRaises(Reject):
            await d.answer(old.id, ())

    async def test_unknown_and_plan_stay_on_screen(self):
        d = await self.join()
        for msg in (request("item/new/requestApproval"), request(command="date", availableDecisions=["future"]),
                    request(cx.INPUT, questions=[dict(id="secret", question="Code?", isSecret=True)])):
            self.fake.ask(msg)
            await until(lambda: d.state == "needs_you" and "requests" not in d.can)
            self.assertIs(self.server.backends[TARGET.terminal_id], d)
            self.assertFalse(d.can & {"answer", "send", "files"})
            self.assertFalse(d.requests or d.terminal_request)
            self.fake.resolve(msg["id"])
            await until(lambda: d.can == ABILITIES)
        self.assertFalse(self.fake.replies)
        self.fake.emit(event("item/completed", item=dict(type="plan", id="v1", text="plant seeds")))
        await until(lambda: "requests" not in d.can)
        self.assertNotIn("answer", d.can)
        self.fake.emit(event("turn/started", turn=TURN))
        await until(lambda: d.can == ABILITIES)

    async def test_finished_plan_yields_only_until_the_ordinary_editor_returns(self):
        import herdr
        import prompts
        target = replace(TARGET, agent_status="done")
        plan = dict(type="plan", id="proposal", text="Plant seeds")
        self.fake.turns[SID] = [dict(TURN, status="completed", items=[plan])]
        pane = dict(pane_id=target.pane_id, kind="codex", terminal_title=target.title,
                    foreground_process_group_id=target.group, agent_status="done")
        editor = "─" * 60 + "\n› \n" + "─" * 60 + "\n  ? for shortcuts"
        view = prompts.Screen(editor, editor, 60, 40, False)
        with patch.object(herdr, "resolve", return_value=pane), patch.object(cx, "POLL", .04), \
             patch.object(herdr, "screen", return_value=replace(view, scrolled=True)) as read:
            d = await self.join(target)
            self.assertFalse({"send", "files", "answer", "requests"} & d.can)
            await until(lambda: read.called)
            read.return_value = view
            await until(lambda: d.can == ABILITIES)
            self.fake.emit(event("turn/started", turn=TURN))
            self.fake.emit(event("item/completed", turnId="spring", item=plan))
            await until(lambda: d.turn)
            await d.send("Pick", (), "plan1111")
            read.return_value = prompts.Screen("Implement this plan?", "", 60, 40, False)
            calls = read.call_count
            self.fake.emit(event("turn/completed", turn=dict(TURN, status="completed")))
            await until(lambda: read.call_count > calls)
            self.assertNotIn("send", d.can)
            read.return_value = view
            await until(lambda: "send" in d.can)
            self.assertEqual(len(self.fake.calls("thread/resume")), 1)

    async def test_two_clients_first_response_wins(self):
        d = await self.join()
        async with cx.CodexServer(lambda tid: None) as other:
            other.update({TARGET.terminal_id: TARGET})
            await until(lambda: other.backends)
            peer = other.backends[TARGET.terminal_id]
            req = await self.prompt(d, request(**COMMAND))
            await until(lambda: peer.requests)
            peer_req, = peer.requests.values()
            await peer.answer(peer_req.id, (Answer("decision", ("cancel",)),))
            await until(lambda: not d.requests)
            with self.assertRaisesRegex(Reject, "prompt_changed"):
                await d.answer(req.id, (Answer("decision", ("accept",)),))
            self.assertEqual(len(self.fake.replies), 1)
            req = await self.prompt(d, request(**COMMAND))
            self.assertNotEqual(req.id, peer_req.id)
            self.fake.resolve(8)
            await until(lambda: not d.requests and not peer.requests)

    async def test_before_write_replay_and_id_reuse_on_restart(self):
        self.fake.replay_first = True
        self.fake.threads[SID] = thread(status=WAITING)
        self.fake.turns[SID] = [TURN]
        d = await self.join()
        original = await self.prompt(d, request(**COMMAND))
        self.fake.writers[0].close()
        await until(lambda: not d.attached)
        with self.assertRaises(Reject):
            await d.answer(original.id, (Answer("decision", ("accept",)),))
        await until(lambda: self.server.backends)
        d = self.server.backends[TARGET.terminal_id]
        replay, = d.requests.values()
        self.assertNotEqual(replay.id, original.id)
        self.assertEqual(d.turn, "spring")
        self.fake.writers[0].close()
        self.fake.open[8] = request(command="date", availableDecisions=["cancel"])
        await until(lambda: not d.attached)
        await until(lambda: self.server.backends)
        after = self.server.backends[TARGET.terminal_id]
        replacement, = after.requests.values()
        self.assertEqual(replacement.questions[0].detail, "date")
        with self.assertRaises(Reject):
            await after.answer(replay.id, (Answer("decision", ("cancel",)),))
        self.assertFalse(self.fake.replies)

    async def test_lost_after_write_is_never_repeated(self):
        d = await self.join()
        self.fake.fault["turn/start"] = "lost"
        with self.assertRaises(Uncertain):
            await d.send("Pick", (), "unique001")
        await until(lambda: not d.attached)
        await until(lambda: self.server.backends)
        self.assertEqual(len(self.fake.calls("turn/start")), 1)
        with self.assertRaises(Reject):
            await d.send("Pick", (), "unique001")

    async def test_dropped_approval_acknowledgement(self):
        d = await self.join()
        req = await self.prompt(d, request(**COMMAND))
        self.fake.fault[None] = "lost"
        with self.assertRaises(Uncertain):
            await d.answer(req.id, (Answer("decision", ("accept",)),))
        await until(lambda: not d.attached)
        await until(lambda: self.server.backends)
        self.assertEqual(len(self.fake.replies), 1)
        after = self.server.backends[TARGET.terminal_id]
        self.assertNotIn(req.id, after.requests)
        self.assertEqual(len(after.requests), 1)

    async def test_never_confirmed_and_cancellation(self):
        d = await self.join()
        self.fake.fault["thread/settings/update"] = "silent"
        with self.assertRaises(Uncertain):
            await d.set_engine(None, "low")
        await until(lambda: not d.attached)
        await until(lambda: self.server.backends)
        self.assertEqual(len(self.fake.calls("thread/settings/update")), 1)
        d = self.server.backends[TARGET.terminal_id]
        req = await self.prompt(d, request(**COMMAND))
        self.fake.fault[None] = "silent"
        task = asyncio.create_task(d.answer(req.id, (Answer("decision", ("cancel",)),)))
        await until(lambda: self.fake.replies)
        with self.assertRaisesRegex(Reject, "busy"):
            await d.answer(req.id, (Answer("decision", ("cancel",)),))
        task.cancel()
        with self.assertRaises(Uncertain):
            await task
        self.assertEqual(len(self.fake.replies), 1)

    async def test_queue_unsupported_and_explicit_error(self):
        self.fake.fault["thread/queue/list"] = "reject"
        self.fake.fault["turn/start"] = "reject"
        d = await self.join()
        self.assertEqual(d.can, ABILITIES - {"queue"})
        with self.assertRaises(Reject):
            await d.send("Pick", (), "unique002")
        self.assertIsNone(d.turn)
        self.assertEqual(d.can, ABILITIES - {"queue", "send", "files"})
        self.fake.emit(event("turn/started", turn=TURN))
        await until(lambda: d.turn == "spring")
        self.assertIn("send", d.can)
        self.fake.fault["thread/settings/update"] = "reject"
        with self.assertRaises(Reject):
            await d.set_engine(None, "low")
        self.assertNotIn("engine", d.can)
        self.assertIn("stop", d.can)

    async def test_internal_error_does_not_authorize_a_retry(self):
        d = await self.join()
        self.fake.fault["turn/start"] = "internal"
        with self.assertRaises(Uncertain):
            await d.send("Pick", (), "unique003")
        await until(lambda: not d.attached)
        await until(lambda: self.server.backends)
        self.assertEqual(len(self.fake.calls("turn/start")), 1)

    async def test_no_publication_until_replay_and_read_barrier(self):
        self.fake.replay_first = True
        self.fake.threads[SID] = thread(status=WAITING)
        self.fake.open[8] = request(**COMMAND)
        self.fake.fault["thread/queue/list"] = "silent"
        self.server.update({TARGET.terminal_id: TARGET})
        await until(lambda: self.fake.calls("thread/queue/list"))
        self.assertFalse(self.server.backends or self.changes)
        self.fake.resolve(8)
        self.fake.threads[SID] = thread()
        self.fake.fault.clear()
        self.fake.writers[0].close()
        await until(lambda: self.server.backends)
        self.assertFalse(self.server.backends[TARGET.terminal_id].requests)
        self.assertFalse(self.fake.replies)

    async def test_waiting_without_blocking_request_yields_and_restores_followup(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM])]
        d = await self.join()
        original, = d.requests.values()
        for optional in (False, True):
            if optional:
                self.fake.ask(request(cx.INPUT, number=9, isBlocking=False,
                                      questions=[dict(id="fruit", question="Which?")]))
                await until(lambda: len(d.requests) == 2)
            self.fake.emit(event("thread/status/changed", status=WAITING))
            await until(lambda: d._waiting)
            self.assertFalse(d.can & {"requests", "answer", "send", "files"})
            self.assertIs(d.requests[original.id], original)
            self.fake.ask(request(**COMMAND))
            await until(lambda: "answer" in d.can)
            self.assertIn("requests", d.can)
            self.fake.resolve(8)
            await until(lambda: all(r.optional for r in d.requests.values()))
            self.assertNotIn("requests", d.can)
            self.fake.emit(event("thread/status/changed", status=ACTIVE))
            await until(lambda: "answer" in d.can)
            self.assertIn("requests", d.can)
            self.assertIs(d.requests[original.id], original)

    async def test_partial_reply_has_same_claim_on_both_bridges(self):
        def remaining(turn, item, index):
            b = cx.CodexBackend(self.server, None, TARGET, SID)
            b.turn = turn
            b._item(item, turn)
            original, = b.requests.values()
            q = original.questions[index]
            text = cx._async_text([q], {q.id: dict(answers=["Pear"])})
            b._item(dict(type="userMessage", id="reply", content=[dict(type="text", text=text)]), turn)
            new, = b.requests.values()
            self.assertNotEqual(new.id, original.id)
            return new.id
        key = remaining("spring", ASYNC_ITEM, 0)
        self.assertEqual(key, remaining("spring", ASYNC_ITEM, 0))
        self.assertNotEqual(key, remaining("spring", ASYNC_ITEM, 1))
        self.assertNotEqual(key, remaining("summer", ASYNC_ITEM, 0))
        self.assertNotEqual(key, remaining("spring", dict(ASYNC_ITEM, id="call_b"), 0))

    async def test_async_replay_and_early_terminal_reply(self):
        d = await self.join()
        d.event("turn/started", event("turn/started", turn=TURN))
        one, two = cx._choices(ASYNC_ITEM["questions"], ASYNC_ITEM["id"])
        reply = cx._async_text([one], {one.id: dict(answers=["Pear"])})
        d._item(dict(type="userMessage", id="reply", content=[dict(type="text", text=reply)]), "spring")
        d._item(ASYNC_ITEM, "spring")
        remaining, = d.requests.values()
        self.assertEqual(remaining.questions, (two,))
        await d.answer(remaining.id, (Answer(two.id, ("skip",)),))
        d._item(ASYNC_ITEM, "spring")
        self.assertFalse(d.requests)
        self.assertFalse(self.fake.calls("turn/steer"))

    async def test_partial_terminal_answer_invalidates_group(self):
        d = await self.join()
        self.fake.emit(event("turn/started", turn=TURN))
        self.fake.emit(event("item/completed", turnId="spring", item=ASYNC_ITEM))
        await until(lambda: d.requests)
        original, = d.requests.values()
        one, two = original.questions
        text = cx._async_text([one], {one.id: dict(answers=["Pear"])})
        self.fake.emit(event("item/completed", turnId="spring", item=dict(type="userMessage", id="u1",
                             content=[dict(type="text", text=text)])))
        await until(lambda: original.id not in d.requests)
        new, = d.requests.values()
        self.assertEqual(new.questions, (two,))
        with self.assertRaisesRegex(Reject, "prompt_changed"):
            await d.answer(original.id, (Answer(one.id, ("1",)), Answer(two.id, text="Five")))
        await d.answer(new.id, (Answer(two.id, text="Five"),))
        self.assertEqual(len(self.fake.calls("turn/steer")), 1)

    async def test_single_and_ide_replies_remove_only_the_named_questions(self):
        for style in ("one", "padded", "ide", "many"):
            with self.subTest(style=style):
                d = cx.CodexBackend(self.server, None, TARGET, SID)
                d.turn = "spring"
                item = dict(ASYNC_ITEM, questions=ASYNC_ITEM["questions"] + [dict(title="Where?")])
                d._item(item, d.turn)
                req, = d.requests.values()
                number = 2 if style == "many" else 1
                replies = [dict(questionItemId=q.id, question=q.title, answer="Pear") for q in req.questions[:number]]
                text = cx.OPEN + json.dumps(replies[0] if style == "one" else replies) + cx.CLOSE
                if style == "ide":
                    text = "# Context from my IDE setup:\nfile\n## My request for Codex:\n" + text
                parts = [dict(type="mention"), dict(type="text", text="  " + text + "\n")]
                d._item(dict(type="userMessage", id="reply", content=parts), d.turn)
                rest, = d.requests.values()
                self.assertEqual(rest.questions, req.questions[number:])
                self.assertNotEqual(rest.id, req.id)
                d._item(dict(type="userMessage", id="mixed", content=parts + [dict(type="text", text="more")]), d.turn)
                self.assertFalse(d.requests)

    async def test_async_disappears_at_end_interrupt_and_idle_even_with_late_items(self):
        d = await self.join()
        for end in (event("turn/completed", turn=dict(TURN, status="completed")),
                    event("turn/completed", turn=dict(TURN, status="interrupted")),
                    event("turn/completed", turn=dict(TURN, status="failed")),
                    event("thread/status/changed", status=dict(type="idle"))):
            self.fake.emit(event("turn/started", turn=TURN))
            item = event("item/completed", turnId="spring", item=ASYNC_ITEM)
            self.fake.emit(item)
            await until(lambda: d.requests)
            req, = d.requests.values()
            self.fake.emit(end)
            self.fake.emit(item)
            await until(lambda: d.state == "idle")
            with self.assertRaisesRegex(Reject, "prompt_changed"):
                await d.answer(req.id, ())
            self.assertFalse(d.requests)
        self.assertFalse(self.fake.calls("turn/start") or self.fake.calls("turn/steer"))
        await d.send("Another crop", (), "fresh-next")
        self.assertEqual(len(self.fake.calls("turn/start")), 1)

    async def test_finished_transcript_and_reopened_terminal_do_not_restore_questions(self):
        self.fake.turns[SID] = [dict(TURN, status="completed", items=[ASYNC_ITEM])]
        d = await self.join()
        self.assertFalse(d.requests)
        self.assertEqual(d.state, "idle")
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM])]
        new = await self.join(replace(TARGET, pid=51, started_at=111))
        self.assertFalse(d.attached)
        self.assertEqual(new.state, "working")
        self.assertFalse(new.requests)
        self.fake.emit(event("turn/started", turn=dict(TURN, id="summer")))
        self.fake.emit(event("item/completed", turnId="spring", item=ASYNC_ITEM))
        await until(lambda: new.turn == "summer")
        self.assertFalse(new.requests)

    async def test_terminal_ids_never_label_a_launch_or_an_answer(self):
        ids = ["terminal", "30303030-ABCD-4000-8000-000000000003", "cx_" + "1" * 32]
        items = [dict(type="userMessage", id=str(i), clientId=client, content=[]) for i, client in enumerate(ids)]
        self.fake.turns[SID] = [dict(TURN, status="completed", items=items)]
        self.fake.queue = [dict(id="fruit", input=[], clientUserMessageId=ids[1])]
        d = await self.join()
        self.assertFalse(d.echoes)
        self.assertIsNone(d.queued[0].nonce)
        await d.send("More", (), "phone301")
        d._item(dict(type="userMessage", id="mac", clientId="terminal", content=[]), "spring")
        self.assertFalse(d.echoes)

    async def test_both_bridges_recognize_link_steers_and_replayed_starts(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM])]
        d = await self.join()
        await d.send("Carry on", (), "phone200")
        sent, = self.fake.calls("turn/steer")
        message = dict(type="userMessage", id="echo", clientId=sent["clientUserMessageId"], content=sent["input"])
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM, message])]
        self.fake.emit(event("item/completed", turnId="spring", item=message))
        async with cx.CodexServer(lambda tid: None) as other:
            other.update({TARGET.terminal_id: TARGET})
            await until(lambda: other.backends)
            peer = other.backends[TARGET.terminal_id]
            for backend in (d, peer):
                self.assertEqual(backend.echoes, {"phone200": "echo"})
                self.assertTrue(backend.requests)
            self.fake.emit(event("turn/completed", turn=dict(TURN, status="completed")))
            await until(lambda: not d.turn and not peer.turn)
            await d.send("More", (), "phone201")
            start, = self.fake.calls("turn/start")
            self.fake.emit(event("item/completed", turnId="spring",
                                 item=dict(message, id="start", clientId=start["clientUserMessageId"])))
            await until(lambda: peer.echoes.get("phone201") == "start")

    async def test_ordinary_steer_allowed_and_terminal_submission_dismisses(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM])]
        d = await self.join()
        original, = d.requests.values()
        # Even a much older question has no 30-second expiry.
        self.assertEqual(d.state, "needs_you")
        await d.send("Carry on", (), "phone200")
        sent, = self.fake.calls("turn/steer")
        self.assertEqual(sent["expectedTurnId"], "spring")
        message = dict(type="userMessage", id="u2", clientId=sent["clientUserMessageId"], content=sent["input"])
        self.fake.emit(event("item/completed", turnId="spring", item=message))
        await until(lambda: d.echoes.get("phone200") == "u2")
        self.assertIn(original.id, d.requests)
        self.fake.ask(request(**COMMAND))
        await until(lambda: len(d.requests) == 2)
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await d.send("More", (), "phone201")
        self.fake.emit(event("item/completed", turnId="spring", item=dict(message, id="u3", clientId="terminal")))
        await until(lambda: len(d.requests) == 1)
        self.assertEqual(next(iter(d.requests.values())).kind, "approval")
        self.fake.resolve(8)
        await until(lambda: d.state == "working")
        self.assertEqual(len(self.fake.calls("turn/steer")), 1)
        self.assertFalse(self.fake.replies)

    async def test_async_rejoin_after_ordinary_terminal_message(self):
        self.fake.threads[SID] = thread(status=ACTIVE)
        self.fake.turns[SID] = [dict(TURN, items=[ASYNC_ITEM, dict(type="userMessage", id="u4",
                                     content=[dict(type="text", text="Carry on")])])]
        d = await self.join()
        self.assertFalse(d.requests)
        self.assertEqual(d.turn, "spring")

    async def test_only_blocking_questions_prevent_sends(self):
        d = await self.join()
        self.fake.emit(event("turn/started", turn=TURN))
        question = dict(id="crop", question="Which fruit?")
        await self.prompt(d, request(cx.INPUT, isBlocking=False, questions=[question]))
        await d.send("More", (), "phone301")
        self.fake.ask(request(cx.INPUT, number=9, isBlocking=True, questions=[question]))
        await until(lambda: len(d.requests) == 2)
        with self.assertRaisesRegex(Reject, "prompt_pending"):
            await d.send("More", (), "phone302")
        self.assertEqual(len(self.fake.calls("turn/steer")), 1)

    async def test_unrecognized_async_question_only_affects_its_own_turn(self):
        d = await self.join()
        self.fake.emit(event("turn/started", turn=TURN))
        self.fake.emit(event("item/completed", turnId="spring", item=dict(ASYNC_ITEM, id="good")))
        self.fake.emit(event("item/completed", turnId="spring", item=dict(ASYNC_ITEM, questions=[{}])))
        self.fake.emit(event("item/completed", turnId="spring", item=dict(ASYNC_ITEM, id="")))
        self.fake.ask(request(cx.INPUT, isBlocking=False, questions=[dict(id="secret", isSecret=True)]))
        await d.refresh_queue()  # barrier for both malformed optional questions
        self.assertTrue(d.attached)
        self.assertEqual(d.can, ABILITIES)
        self.assertEqual(len(d.requests), 1)
        await d.send("Pick", (), "optional1")
        self.assertEqual(len(self.fake.calls("turn/steer")), 1)
        self.fake.emit(event("turn/completed", turn=dict(TURN, status="completed")))
        await until(lambda: not d.turn)
        self.assertTrue(d.attached)
        self.assertEqual(d.state, "idle")
        self.assertFalse(self.fake.replies)

    async def test_missing_socket_recovers(self):
        self.socket.close()
        await self.socket.wait_closed()
        self.server.update({TARGET.terminal_id: TARGET})
        await asyncio.sleep(.08)
        self.assertFalse(self.server.backends or self.changes)
        self.socket = await asyncio.start_unix_server(self.fake.serve, self.path)
        await until(lambda: self.server.backends)
        self.assertEqual(len(self.fake.calls("thread/resume")), 1)

    async def test_fragments_ping_and_dead_server(self):
        self.enterContext(patch.object(cx, "PING", .05))
        d = await self.join()
        payload = json.dumps(event("turn/started", turn=TURN)).encode()
        self.fake.raw(frame(payload[:8], final=False) + frame(b"alive", 9) + frame(payload[8:], 0))
        await until(lambda: d.turn == "spring" and self.fake.pongs and self.fake.pings)
        self.assertEqual(self.fake.pongs, [b"alive"])
        self.fake.heartbeat = False
        await until(lambda: not d.attached)

    async def test_garbage_oversize_mask_and_continuation(self):
        for payload in (frame(b"bad json"), frame(b"[]"), b"\x81\x7f" + struct.pack("!Q", cx.LIMIT + 1),
                        b"\x81\x80", frame(b"", 0)):
            d = await self.join()
            self.fake.raw(payload)
            await until(lambda: not d.attached)
        self.assertFalse(self.fake.replies)

    async def test_bad_handshake_then_another_version_then_return(self):
        self.fake.bad_accept = True
        self.fake.version = "0.179.0"
        self.server.update({TARGET.terminal_id: TARGET})
        await until(lambda: self.fake.connections and not self.fake.writers)
        self.assertFalse(self.fake.seen or self.server.backends)
        self.fake.bad_accept = False
        await until(lambda: self.fake.calls("initialize") and not self.fake.writers)
        self.assertFalse(self.fake.calls("thread/resume") or self.server.backends)
        self.assertEqual(self.server.unavailable, {TARGET.terminal_id: "version 0.179.0"})
        self.fake.version = "0.180.0"
        await until(lambda: self.server.backends)
        self.assertEqual(self.server.unavailable, {})
        self.assertEqual(len(self.fake.calls("thread/resume")), 1)

    def install_cli(self, version, bundle, *, delay=0):
        self.cli.write_text(f"""#!{sys.executable} -S
import os, sys, time
assert os.environ["HOME"] == os.environ["CODEX_HOME"]
assert os.path.samefile(os.environ["HOME"], ".")
assert not os.stat(".").st_mode & 0o077
if sys.argv[1:] == ["--version"]:
    print("codex-cli {version}")
else:
    from pathlib import Path
    assert sys.argv[1:-1] == ["app-server", "generate-json-schema", "--experimental", "--out"]
    out = Path(sys.argv[-1])
    assert out.parent.samefile(Path.cwd())
    with Path(__file__).with_suffix(".count").open("a") as f:
        f.write("g")
    time.sleep({delay})
    out.mkdir()
    (out / "codex_app_server_protocol.schemas.json").write_text({json.dumps(bundle)!r})
""")
        self.cli.chmod(0o700)

    async def test_new_version_matches_once_off_loop_even_across_reconnect(self):
        self.fake.version = "0.181.1"
        self.install_cli(self.fake.version, schema())
        self.enterContext(patch.object(cx, "SCHEMA_DIGEST", cx._schema_digest(schema())))
        main = threading.get_ident()
        generator = cx._cli_matches
        observed = []

        def check(version):
            observed.append(threading.get_ident())
            return generator(version)

        self.enterContext(patch.object(cx, "_cli_matches", check))
        d = await self.join()
        self.fake.writers[0].close()
        await until(lambda: not d.attached)
        await until(lambda: self.server.backends)
        self.assertEqual(self.server.unavailable, {})
        self.assertEqual(len(observed), 1)
        self.assertNotEqual(observed[0], main)
        self.assertEqual(self.cli.with_suffix(".count").read_text(), "g")

    async def test_different_contract_and_mismatched_binary(self):
        self.fake.version = "0.181.0"
        changed = schema()
        changed["definitions"]["v2"]["Leaf"]["type"] = "integer"
        self.install_cli(self.fake.version, changed)
        self.enterContext(patch.object(cx, "SCHEMA_DIGEST", cx._schema_digest(schema())))
        self.server.update({TARGET.terminal_id: TARGET})
        await until(lambda: self.server.unavailable.get(TARGET.terminal_id) == "version 0.181.0")
        self.server.update({SECOND.terminal_id: SECOND})
        self.assertEqual(self.server.unavailable, {SECOND.terminal_id: "version 0.181.0"})
        await until(lambda: len(self.fake.calls("initialize")) >= 2)
        self.fake.version = "0.182.0"
        await until(lambda: self.server.unavailable.get(SECOND.terminal_id) == "version 0.182.0")
        self.assertEqual(self.cli.with_suffix(".count").read_text(), "g")
        self.assertFalse(self.fake.calls("thread/resume") or self.server.backends)

    async def test_schema_timeout_is_cached_and_unknown_agent_is_redacted(self):
        self.enterContext(patch.object(cx, "SCHEMA_TIMEOUT", 1.5))
        self.install_cli("0.190.0", schema(), delay=6)
        provider = cx.CodexServer(self.changes.append)
        provider.update({TARGET.terminal_id: TARGET, SECOND.terminal_id: SECOND})
        self.assertFalse(await asyncio.wait_for(provider._compatible("client/0.190.0"), 4))
        self.assertEqual(provider.unavailable, {TARGET.terminal_id: "version 0.190.0",
                                                SECOND.terminal_id: "version 0.190.0"})
        self.assertFalse(await provider._compatible("client/0.190.0"))
        self.assertEqual(self.cli.with_suffix(".count").read_text(), "g")
        self.assertFalse(await provider._compatible("bad user agent"))
        self.assertEqual(provider.unavailable[TARGET.terminal_id], "version unknown")
        self.assertTrue(await provider._compatible("client/0.180.9"))
        self.assertEqual(provider.unavailable, {})

    async def test_failed_schema_check_expires_but_success_is_shared(self):
        with patch.object(cx, "_cli_matches", side_effect=[False, True]) as check, patch.object(cx, "time") as clock:
            clock.monotonic.return_value = 10
            self.assertFalse(cx._compatible_version("0.191.0"))
            self.assertFalse(cx._compatible_version("0.191.0"))
            clock.monotonic.return_value += 600
            self.assertTrue(cx._compatible_version("0.191.0"))
            clock.monotonic.return_value += 600
            self.assertTrue(cx._compatible_version("0.191.0"))
            self.assertEqual(check.call_count, 2)


if __name__ == "__main__":
    unittest.main()
