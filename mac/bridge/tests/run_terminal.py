"""Input, closing and resize, with the worker's private test controller."""
import fcntl
from pathlib import Path
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_worker import OTHER, TID, fixture, line, pane


class TerminalTests(unittest.TestCase):
    def open(self, phone):
        phone.send("term.open", id=TID, cols=48, rows=30)
        ready = phone.get("term.ready")
        phone.get("term.frame")
        return ready

    def test_modified_keys(self):
        with fixture() as (phone, server):
            ready = self.open(phone)
            self.assertIn("term.keys", ready.get("features", []))
            keys = ["ctrl-j", "enter", "shift-left", "shift-right", "shift-up", "alt-down", "ctrl-left", "shift-ctrl-right"]
            for n, key in enumerate(keys, 1):
                phone.send("term.key", id=TID, n=n, key=key)
                self.assertFalse(phone.get("term.echo").get("dropped"))
            self.assertEqual([p["text"] for _, p, _ in server.effects],
                             ["\n", "\r", "\x1b[1;2D", "\x1b[1;2C", "\x1b[1;2A", "\x1b[1;3B", "\x1b[1;5D", "\x1b[1;6C"])

    def test_addressed_newline(self):
        for agent, text in (("claude", "\n"), ("agy", "\n\n")):
            with self.subTest(agent=agent), fixture(panes={TID: pane(TID, agent)}) as (phone, server):
                self.open(phone)
                key = phone.cards[TID]["key"]
                phone.send("term.key", id=TID, n=1, key="newline", agent=agent, to=key)
                self.assertFalse(phone.get("term.echo").get("dropped"))
                phone.send("term.key", id=TID, n=2, key="newline", agent=agent, to="old")
                self.assertTrue(phone.get("term.echo").get("dropped"))
                self.assertEqual([p["text"] for _, p, _ in server.effects], ["\x1b[200~" + text + "\x1b[201~"])

    def test_close_in_same_read(self):
        with fixture() as (phone, server):
            self.open(phone)
            packets = [dict(type="term.text", n=1, text="end"), dict(type="term.key", n=2, key="enter"),
                       dict(type="term.close")]
            phone.raw(b"".join(line(dict(p, conn=phone.conn, id=TID, view=1)) for p in packets))
            self.assertEqual(phone.get("term.closed")["view"], 1)
            self.assertEqual("".join(p["text"] for _, p, _ in server.effects), "end\r")

    def test_replace_during_delayed_write(self):
        with fixture(hold_launch="pane.send_text") as (phone, server):
            self.open(phone)
            phone.send("term.text", id=TID, n=1, text="start")
            self.assertTrue(server.entered.wait(2))
            phone.send("term.text", id=TID, n=2, text="end")
            phone.send("term.key", id=TID, n=3, key="enter")
            phone.send("term.open", id=OTHER, view=2, cols=56, rows=21)
            phone.send("term.key", id=TID, n=4, key="enter")
            phone.send("ping", t=41)
            phone.get("pong")
            server.allow.set()
            self.assertEqual(phone.get("term.ready")["view"], 2)
            self.assertEqual("".join(p["text"] for _, p, _ in server.effects), "startend\r")
            self.assertTrue(all(p["pane_id"] == server.panes[TID]["pane_id"] for _, p, _ in server.effects))

    def test_busy_resize(self):
        with fixture() as (phone, server):
            self.open(phone)
            marker, = (phone.base / ".config/herdr/link-shared").glob("*/*.active")
            with marker.with_suffix(".lock").open("a+b") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                phone.send("term.size", id=TID, cols=72, rows=18)
                time.sleep(3.25)
            frame = phone.get("term.frame", timeout=4)
            self.assertEqual((frame["cols"], frame["rows"], frame["view"]), (72, 18, 1))
            self.assertEqual([p["action"] for p in server.control], ["open", "resize"])

    def test_full_frame_at_the_limits_and_back_at_the_current_size(self):
        with fixture() as (phone, _):
            self.open(phone)
            for cols, rows in [(24, 6), (24, 90), (200, 6), (200, 90)]:
                phone.send("term.size", id=TID, cols=cols, rows=rows)
                frame = phone.get("term.frame")
                self.assertEqual((frame["cols"], frame["rows"], frame["full"]), (cols, rows, True))
            # Two folds before the first one could be applied. The last size
            # still needs confirmation even though the controller is there.
            phone.raw(b"".join(line(dict(type="term.size", conn=phone.conn, id=TID, view=1, cols=cols, rows=rows))
                               for cols, rows in [(24, 6), (200, 90)]))
            self.assertTrue(phone.get("term.frame", lambda m: (m["cols"], m["rows"]) == (200, 90))["full"])

    def test_drain_cannot_follow_a_changed_conversation(self):
        with fixture(hold_launch="pane.send_text") as (phone, server):
            self.open(phone)
            phone.send("term.text", id=TID, n=1, text="start")
            self.assertTrue(server.entered.wait(2))
            phone.send("term.key", id=TID, n=2, key="enter")
            phone.send("term.close", id=TID)
            phone.send("ping", t=41)
            phone.get("pong")
            server.panes[TID]["agent_session"]["value"] = "another"
            server.allow.set()
            phone.get("term.closed")
            self.assertEqual([p["text"] for _, p, _ in server.effects], ["start"])

    def test_drain_has_a_deadline(self):
        with fixture(hold_launch="pane.send_text") as (phone, server):
            self.open(phone)
            phone.send("term.text", id=TID, n=1, text="start")
            self.assertTrue(server.entered.wait(2))
            phone.send("term.key", id=TID, n=2, key="enter")
            phone.send("term.close", id=TID)
            self.assertEqual(phone.get("term.closed", timeout=2)["code"], "input_failed")
            server.allow.set()
            phone.send("term.open", id=TID, view=2, cols=48, rows=30)
            self.assertEqual(phone.get("term.ready")["view"], 2)
            self.assertEqual([p["text"] for _, p, _ in server.effects], ["start"])


if __name__ == "__main__":
    unittest.main()
