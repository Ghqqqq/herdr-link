"""The two layouts, the home and the anonymous phone inbox on the same cache."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes
import accounts
import layout
import mobile
from paint import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"bridge"))
import usage


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


class Quota(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000
        self.enterContext(patch("time.time", lambda: self.now))
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.dict(os.environ, HERDR_DESK_STATE=str(home/"desk-state")))
        self.base = home/"Library/Application Support/Codex Account Switcher"
        self.base.mkdir(parents=True)
        self.enterContext(patch.object(fakes, "BASE", fakes.store(self.base)))
        first, second, _ = json.loads((self.base/"accounts.json").read_text())["accounts"]
        self.a, self.b = first["id"], second["id"]
        self.write("subscription", [dict(profileID=self.b, value=dict(
            planType="pro", activeUntil=iso(self.now+15), fetchedAt=self.now*1000))])
        self.entries = [
            dict(profileID=self.a, fetchedAt=(self.now-86400)*1000,
                 usage=dict(remainingPercent=9, resetsAt=self.now+700)),
            dict(profileID=self.a, fetchedAt=iso(self.now),
                 usage=dict(remainingPercent=73, resetsAt=(self.now+20)*1000,
                            fiveHourRemainingPercent=0, fiveHourResetsAt=self.now+10)),
            dict(profileID=self.b, fetchedAt=self.now, usage=dict(remainingPercent=0, resetsAt=iso(self.now+30)))]
        self.write("usage", dict(entries=self.entries))

    def write(self, name, data):
        (self.base/(name+"-cache.json")).write_text(json.dumps(data))

    def check(self, world, expected):
        manager = world.desk.manager
        rows = manager.items("codex")
        self.assertEqual([(r["usage"].get("remainingPercent"), r["usage"].get("fiveHourRemainingPercent"))
                          for r in rows], expected)
        self.assertEqual([(r.get("week"), r.get("fiveHour")) for r in usage.rows()], expected)
        self.assertEqual([left for _, _, left in layout.quota(world.desk)], [r[0] for r in expected])
        world.desk.dirty = True
        world.turn()
        self.assertFalse(world.desk.faults)

    def test_deadlines_and_plan_without_file_changes(self):
        for w in (132, 60):
            with self.subTest(width=w):
                self.now = 1800000000
                world = fakes.World(fakes.quiet(), w, 32).key("u")
                self.check(world, [(73, 0), (0, None)])
                self.assertIn("73%", world.text())
                self.assertIn("0%", world.text())
                self.assertTrue(accounts.weekly_only(world.desk.manager.items("codex")[1]))
                self.now += 10
                self.check(world, [(73, None), (0, None)])
                self.assertNotIn("5 小时：已用 100%", world.text())
                self.now += 5
                self.assertFalse(accounts.weekly_only(world.desk.manager.items("codex")[1]))
                self.now += 5
                self.check(world, [(None, None), (0, None)])
                self.assertNotIn("73%", world.text())

    def test_reset_during_mobile_draw(self):
        page = fakes.World(fakes.quiet(), 60, 32).key("u").desk.subpage
        page.selected = self.a
        items = page.items
        def crossing():
            rows = items()
            self.now = 1800000020
            return rows
        with patch.object(page, "items", side_effect=crossing) as read:
            mobile.quota(Canvas(60, 32), page)
            read.assert_called_once_with()
        self.assertEqual(page.selected, self.a)
        self.assertIsNone(page.chosen()["usage"].get("remainingPercent"))

    def test_early_reset_moves_end_and_keeps_the_other_window(self):
        world = fakes.World(fakes.quiet()).key("u")
        self.now += 2
        self.entries.append(dict(profileID=self.a, fetchedAt=self.now*1000, usage=dict(
            remainingPercent=98, resetsAt=iso(self.now+5), fiveHourRemainingPercent=0, fiveHourResetsAt=self.now+90)))
        self.write("usage", dict(entries=self.entries))
        fakes.later(3)
        world.desk.manager.reload()
        self.check(world, [(98, 0), (0, None)])
        self.now += 5
        self.check(world, [(None, 0), (0, None)])
        self.assertNotIn("98%", world.text())
        self.assertIn("0%", world.text())

    def test_subscription_age_expires(self):
        self.write("subscription", [dict(profileID=self.b, value=dict(
            planType="pro", fetchedAt=(self.now-2*86400+1)*1000))])
        world = fakes.World(fakes.quiet()).key("u")
        manager = world.desk.manager
        self.assertTrue(accounts.weekly_only(manager.items("codex")[1]))
        self.now += 2
        self.assertFalse(accounts.weekly_only(manager.items("codex")[1]))

    def test_newest_active_only_and_switch(self):
        path = Path(os.environ["HERDR_DESK_STATE"])/"usage.json"
        path.parent.mkdir()
        self.entries[-1]["fetchedAt"] = self.now-2*86400
        self.write("usage", dict(entries=self.entries))
        def write(at):
            path.write_text(json.dumps(dict(codex=dict(profile=self.a, fetchedAt=at, plan="pro",
                            usage=dict(remainingPercent=64, resetsAt=self.now+55)))))
        write(self.now-1)
        world = fakes.World(fakes.quiet()).key("u")
        self.check(world, [(73, 0), (0, None)])
        self.now += 5
        write(self.now)
        world.desk.manager.reload(True)
        self.check(world, [(64, None), (0, None)])
        self.assertIn("2 天前", world.text())
        self.assertEqual(usage.rows()[1]["at"], (self.now-5-2*86400)*1000)
        listing = self.base/"accounts.json"
        listing.write_text(json.dumps(dict(json.loads(listing.read_text()), activeAccountID=self.b)))
        world.desk.manager.reload(True)
        self.check(world, [(73, 0), (0, None)])

    def test_no_switcher_and_account_refresh_only_current_service(self):
        path = Path(os.environ["HERDR_DESK_STATE"])/"usage.json"
        path.parent.mkdir()
        path.write_text(json.dumps(dict(codex=dict(fetchedAt=self.now,
                                   usage=dict(remainingPercent=41, resetsAt=self.now+55)))))
        (self.base/"accounts.json").write_text("{}")
        world = fakes.World(fakes.quiet()).key("u")
        self.assertIn("41%", world.text())
        self.assertIn("Codex", world.text())
        self.assertIn("刷新", world.text())
        with patch.object(world.desk, "refresh_usage") as refresh:
            world.key("f", "2", "F")
            self.assertEqual([c.args for c in refresh.call_args_list], [("codex",), ("agy",)])

    def test_refresh_reaches_home_and_both_account_layouts(self):
        world = fakes.World(fakes.quiet())
        d = world.desk
        hand = d.usage_hands["codex"] = fakes.Inline()
        hand.stuck = True
        self.now += 3
        with patch.object(fakes.desk_module.usage_live, "read",
                          return_value=dict(usage=dict(remainingPercent=91, resetsAt=self.now+600))) as probe:
            self.assertIn("正在刷新", world.click("refresh").text())
            self.assertIn("正在刷新", world.key("u").text())
            hand.release()
            world.settle()
            probe.assert_called_once_with("codex")
            for w in (132, 60, 39):
                text = world.resize(w, 26).text()
                self.assertIn("91%", text)
                self.assertIn("刚刚更新", text)
            self.assertIn("刚刚更新", world.key("esc").text())
            self.assertFalse(d.faults)


if __name__ == "__main__":
    unittest.main()
