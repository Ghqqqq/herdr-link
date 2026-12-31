"""The name belongs to a verified conversation, even after its pane is gone."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_history import TID, fixture, listing, pane, put, record, stores, user


def recipient(phone):
    card = phone.cards[TID]
    return dict(agent=card["agent"], key=card["key"])


def switch(phone, server, ref):
    key = phone.cards[TID]["key"]
    server.panes[TID]["agent_session"] = ref
    server.event("pane.agent_detected")
    phone.get("inbox", lambda m: phone.cards[TID]["key"] != key)


class Recall(unittest.TestCase):
    def test_changed_before_save(self):
        with fixture(real_worker=True, panes={TID: pane(TID, "claude")}) as (phone, server):
            record(phone.base, "claude", phone.base, sid=TID)
            record(phone.base, "claude", phone.base, sid="other")
            shown = recipient(phone)
            switch(phone, server, dict(kind="id", value="other"))
            phone.act("rename", "rejected", "changed", title="Earlier", **shown)
            phone.act("rename", "rejected", "changed", title="Wrong", agent="codex", key=phone.cards[TID]["key"])
            self.assertFalse(server.effects)
            self.assertFalse((phone.base / ".config/herdr/link-shared/history-names.db").exists())

    def test_changed_after_pane_write(self):
        with fixture(real_worker=True, panes={TID: pane(TID, "claude")}, hold_launch="pane.rename") as (phone, server):
            record(phone.base, "claude", phone.base, sid=TID)
            record(phone.base, "claude", phone.base, sid="other")
            nonce = phone.issue("rename", title="Earlier", **recipient(phone))
            self.assertTrue(server.entered.wait(2))
            server.panes[TID]["agent_session"] = dict(kind="id", value="other")
            server.allow.set()
            # Herdr has already accepted the label. Only the history write can be refused.
            phone.outcome(nonce, "unknown", "changed")
            self.assertEqual([method for method, _, _ in server.effects], ["pane.rename"])
            self.assertFalse((phone.base / ".config/herdr/link-shared/history-names.db").exists())

    def test_older_phone_renames_only_the_pane(self):
        with fixture(real_worker=True, panes={TID: pane(TID, "claude")}) as (phone, server):
            record(phone.base, "claude", phone.base, sid=TID)
            phone.act("rename", title="Window")
            self.assertEqual(server.panes[TID]["label"], "Window")
            self.assertFalse((phone.base / ".config/herdr/link-shared/history-names.db").exists())
            phone.act("rename", "rejected", "invalid", title="Incomplete", agent="claude")
            phone.act("rename", "rejected", "invalid", title="Incomplete", key=phone.cards[TID]["key"])
            self.assertEqual(server.panes[TID]["label"], "Window")

    def test_latest_name_follows_claude_continuations(self):
        with fixture(real_worker=True, panes={TID: pane(TID, "claude")}) as (phone, server):
            old = record(phone.base, "claude", phone.base, sid=TID)
            phone.act("rename", title="Orchard", **recipient(phone))
            middle = put(old.with_name("middle.jsonl"), user("middle", phone.base, "Trees", continuedFromSessionId=TID))
            latest = put(old.with_name("latest.jsonl"), user("latest", phone.base, "Apples", resumedFromSessionId="middle"))
            fork = put(old.with_name("fork.jsonl"), user("fork", phone.base, "Pears", forkedFromSessionId=TID))
            for n, path in enumerate((old, middle, latest, fork), 1):
                os.utime(path, (n, n))
            switch(phone, server, dict(kind="id", value="middle"))
            phone.act("rename", title="Harvest", **recipient(phone))
            server.panes.clear()
            phone.finish()
            phone.start()
            self.assertEqual([r["title"] for r in listing(phone)], ["Pears", "Harvest"])
            self.assertEqual([r["last"] for r in listing(phone, query="harvest")], ["Apples"])
            self.assertEqual(listing(phone, query="Orchard"), [])
            server.panes[TID] = pane(TID, "claude")
            server.event("pane.created")
            phone.get("inbox", lambda m: TID in phone.cards)
            phone.act("rename", title="Winter", **recipient(phone))
            server.panes.clear()
            phone.finish()
            phone.start()
            self.assertEqual([r["title"] for r in listing(phone)], ["Pears", "Winter"])
            self.assertEqual(listing(phone, query="Harvest"), [])

    def test_named_claude_fork_with_the_same_endpoints(self):
        with fixture(real_worker=True, panes={TID: pane(TID, "claude")}) as (phone, server):
            old = record(phone.base, "claude", phone.base, sid=TID)
            put(old, user(TID, phone.base, "Start"), user(TID, phone.base, "End"))
            phone.act("rename", title="Original", **recipient(phone))
            fork = put(old.with_name("fork.jsonl"), user("fork", phone.base, "Start", forkedFromSessionId=TID),
                       user("fork", phone.base, "Different"), user("fork", phone.base, "End"))
            os.utime(old, (1, 1))
            os.utime(fork, (2, 2))
            switch(phone, server, dict(kind="id", value="fork"))
            phone.act("rename", title="Branch", **recipient(phone))
            server.panes.clear()
            phone.finish()
            phone.start()
            self.assertEqual([r["title"] for r in listing(phone)], ["Branch", "Original"])
            self.assertEqual([r["turns"] for r in listing(phone, query="original")], [2])

    def test_closed_and_restarted(self):
        for kind in ("claude", "codex", "agy"):
            with self.subTest(kind=kind), fixture(real_worker=True, panes={TID: pane(TID, kind)}) as (phone, server):
                path = record(phone.base, kind, phone.base, sid=TID)
                if kind == "codex":
                    switch(phone, server, dict(kind="path", value=str(path)))
                original = listing(phone)[0]["title"]
                phone.act("rename", title="Autumn", **recipient(phone))
                phone.act("rename", title="Spring", **recipient(phone))
                server.panes.clear()
                server.event("pane.closed", TID)
                phone.get("inbox", lambda m: not m["sessions"])
                for restart in (False, True):
                    if restart:
                        phone.finish()
                        phone.start()
                    rows = listing(phone, query="SPRING")
                    self.assertEqual([(r["title"], r["open"]) for r in rows], [("Spring", None)])
                    self.assertEqual(listing(phone, query=original)[0]["ref"], rows[0]["ref"])
                    self.assertEqual(listing(phone, query="autumn"), [])
                database = phone.base / ".config/herdr/link-shared/history-names.db"
                self.assertEqual(database.stat().st_mode & 0o777, 0o600)
                with closing(sqlite3.connect(database)) as db:
                    key, title = db.execute("select * from names").fetchone()
                    self.assertRegex(key, r"^[0-9a-f]{64}$")
                    self.assertEqual(title, "Spring")
                self.assertNotIn(original.encode(), database.read_bytes())

    def test_phone_gets_an_antigravity_conversation_around_an_unreadable_step(self):
        with fixture(real_worker=True, panes={TID: pane(TID, "agy")}) as (phone, server):
            path = record(phone.base, "agy", phone.base, sid=TID)
            with closing(sqlite3.connect(path, autocommit=True)) as db:
                db.executemany("insert into steps values(?,15,3,?,0)", [(8, b"\xff" * 11), (9, b"\xff" * 11)])
            server.panes[TID]["agent_session"] = dict(source="herdr:antigravity_cli", agent="agy", kind="id", value=TID)
            server.event("pane.agent_detected")
            phone.send("feed.open", id=TID)
            shown = phone.get("feed.snapshot", lambda m: m["id"] == TID)
            self.assertEqual([(i["kind"], i.get("text") or i.get("label")) for i in shown["items"]],
                             [("user", "谁在河边？"), ("assistant", "白鹅\n和鱼"), ("tool", "有一步读不出来，可以在终端里看")])
            self.assertFalse([key for i in shown["items"] for key in i if key.startswith("_")])

    def test_unverified_or_ambiguous_pane_never_lends_its_label(self):
        with fixture(real_worker=True, panes={TID: pane(TID, "claude")}) as (phone, server):
            phone.act("rename", title="Absent", **recipient(phone))
            path = record(phone.base, "claude", phone.base, sid=TID)
            extra = put(path.parent.parent / "other" / path.name, user(TID, phone.base, "Elsewhere"))
            phone.act("rename", title="Ambiguous", **recipient(phone))
            extra.rename(extra.with_suffix(".old"))
            switch(phone, server, None)
            phone.act("rename", title="Window", **recipient(phone))
            server.panes.clear()
            phone.finish()
            phone.start()
            self.assertEqual([r["title"] for r in listing(phone)], ["怎样种菜？"])
            self.assertFalse((phone.base / ".config/herdr/link-shared/history-names.db").exists())

    def test_hundred_openings_and_same_named_projects(self):
        with fixture(real_worker=True) as (phone, _):
            home = stores(phone.base).claude[0] / "projects/book"
            for n in range(101):
                folder = phone.base / ("East" if n % 2 else "West") / "api"
                folder.mkdir(exist_ok=True, parents=True)
                sid = f"row{n}"
                path = put(home / (sid + ".jsonl"), user(sid, folder, "ß " * 300 + f"Plum {n}"),
                           dict(type="custom-title", customTitle="Same title"),
                           dict(type="assistant", sessionId=sid, message=dict(content="Done\nLast pear")))
                os.utime(path, (n+1, n+1))

            def page(after=None, **args):
                nonce = phone.issue("history.list", after=after, **args)
                return phone.get("history", lambda m: m["nonce"] == nonce)

            result, after = [], None
            while True:
                reply = page(after, query="same PLUM", before="101000")
                result.extend(reply["items"])
                after = reply.get("after")
                if not after:
                    break
            self.assertEqual([r["at"] for r in result], list(range(100000, 0, -1000)))
            self.assertEqual(len({r["ref"] for r in result}), 100)
            for n, row in enumerate(reversed(result)):
                self.assertEqual(row["path"], "~/East/api" if n % 2 else "~/West/api")
                self.assertEqual(row["last"], "Done")
                self.assertEqual(row["match"]["field"], "first")
                self.assertIn(f"Plum {n}", row["match"]["text"])
                self.assertLessEqual(len(row["match"]["text"]), 120)
            self.assertEqual(page(query="PEAR")["items"][0]["match"]["field"], "last")
            first = page(query="same", before="101000")
            self.assertTrue(first["after"])
            nonce = phone.issue("history.list", query="same", after=first["after"], before="102000")
            self.assertEqual(phone.get("error", lambda m: m["nonce"] == nonce)["code"], "gone")
            self.assertIn("history.recall", phone.features)

    def test_match_past_the_visible_part_of_an_automatic_title(self):
        with fixture(real_worker=True) as (phone, _):
            home = stores(phone.base).claude[0] / "projects/book"
            put(home / "sample.jsonl", user("sample", phone.base, "Heading " * 8 + "Orchard"),
                dict(type="assistant", sessionId="sample", message=dict(content="Done")))
            row, = listing(phone, query="Orchard")
            self.assertIn("Orchard", row["title"])
            self.assertIn("Orchard", row.get("match", {}).get("text", "")[:18])


if __name__ == "__main__":
    unittest.main()
