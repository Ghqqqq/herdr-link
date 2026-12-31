"""Live quota, the shared store and the anonymous phone inbox."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import run_worker
import usage


class Usage(unittest.TestCase):
    def test_milliseconds_age_and_zero(self):
        now = 1800000000
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            folder = Path(tmp)/"Library/Application Support/Codex Account Switcher"
            folder.mkdir(parents=True)
            key = "11111111-1111-4111-8111-111111111111"
            (folder/"accounts.json").write_text(json.dumps(dict(accounts=[dict(id=key)], activeAccountID=key)))
            values = dict(remainingPercent=0, resetsAt=now*1000,
                          fiveHourRemainingPercent=0, fiveHourResetsAt=(now+10)*1000)
            (folder/"usage-cache.json").write_text(json.dumps(dict(entries=[
                dict(profileID=key, fetchedAt=(now-900)*1000, usage=values)])))
            expected = dict(label="账号 1", active=True, kind="codex", at=(now-900)*1000)
            with patch("time.time", return_value=now):
                self.assertEqual(usage.rows(), [dict(expected, fiveHour=0, fiveHourAt=(now+10)*1000, stale=False)])
            with patch("time.time", return_value=now+86400):
                self.assertEqual(usage.rows(), [dict(expected, stale=True)])


def program(path, body):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(f"#!{sys.executable} -I\n" + """
import json, os, sys, time
from pathlib import Path
tool = Path(__file__)
with tool.with_suffix('.calls').open('a') as log:
    print(os.getpid(), file=log)
""" + body)
    path.chmod(0o700)


def codex(path, used=30, end=2000000000, short=False, delay=0):
    limits = dict(primary=dict(usedPercent=used, windowDurationMins=10080, resetsAt=end),
                  secondary=None, planType="pro")
    if short:
        limits.update(secondary=dict(usedPercent=90, windowDurationMins=300, resetsAt=end-60))
    result = dict(rateLimits=limits, rateLimitResetCredits=dict(availableCount=2))
    program(path, f"""
assert sys.argv[1:] == ['app-server']
assert json.loads(input()) == dict(id=1, method='initialize', params=dict(clientInfo=dict(name='herdr-link',version='1')))
time.sleep({delay})
print(json.dumps(dict(id=1, result={{}})), flush=True)
assert json.loads(input()) == dict(method='initialized')
assert json.loads(input()) == dict(id=2, method='account/rateLimits/read')
print(json.dumps(dict(method='notification')))
print(json.dumps(dict(id=2, result={result!r})), flush=True)
assert not sys.stdin.read()
""")


def agy(path):
    groups = [dict(name=name, buckets=[
        dict(id=prefix+"-5h", window="5h", remaining_fraction=short),
        dict(id=prefix+"-weekly", window="weekly", remaining_fraction=week,
             reset_time=datetime.fromtimestamp(2000000400, timezone.utc).isoformat())])
        for name, prefix, week, short in (("Claude and GPT models", "3p", .29, 1), ("Gemini Models", "gemini", .83, 0))]
    program(path, f"""
assert sys.argv[1:] == ['usage', '--json']
assert sys.stdin.read() == '' and Path.cwd() != Path.home()
print(json.dumps(dict(command=dict(data=dict(groups={groups!r})))))
""")


class Live(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), PATH=str(self.home),
                                     HERDR_LINK_CODEX=str(self.home/"codex"), HERDR_LINK_AGY=str(self.home/"agy"),
                                     HERDR_DESK_STATE=str(self.home/".config/herdr/desk-state")))
        import usage_live
        self.live = usage_live

    def test_fraction_zero_unknown_and_expired(self):
        at = 1900000000
        codex(self.home/"codex", used=99.6, end=at+60)
        buckets = [dict(id="gemini-5h", remaining_fraction=.004, reset_time=at+1),
                   dict(id="gemini-weekly", remaining_fraction=0, reset_time=at+60),
                   dict(id="3p-weekly", remaining_fraction=None)]
        program(self.home/"agy", f"print(json.dumps(dict(command=dict(data=dict(groups=[dict(buckets={buckets!r})])))))")
        with patch("time.time", return_value=at):
            for kind in ("codex", "agy"):
                self.assertTrue(self.live.refresh(kind))
            weekly, group = usage.rows()
        self.assertAlmostEqual(weekly["week"], .4)
        self.assertNotIn("fiveHour", weekly)
        self.assertEqual(group["fiveHour"], .4)
        self.assertEqual(group["week"], 0)
        self.assertNotIn("fiveHour", usage.current([group], (at+1)*1000)[0])
        with patch("time.time", return_value=at+60):
            self.assertFalse(any("week" in row or "fiveHour" in row for row in usage.rows()))

    def test_only_week_then_early_reset_and_two_windows(self):
        codex(self.home/"codex")
        self.assertTrue(self.live.refresh("codex"))
        row, = usage.rows()
        self.assertEqual((row["label"], row["week"], row["weekAt"]), ("Codex", 70, 2000000000000))
        self.assertNotIn("fiveHour", row)
        self.assertTrue(row["active"])
        store = self.home/".config/herdr/desk-state/usage.json"
        self.assertEqual(store.stat().st_mode & 0o777, 0o600)
        saved = json.loads(store.read_bytes())["codex"]
        self.assertEqual(saved["plan"], "pro")
        self.assertEqual(saved["usage"]["resetCreditsRemaining"], 2)
        codex(self.home/"codex", 0, 2000010000, True)
        with patch("time.time", return_value=time.time()+12):
            self.assertTrue(self.live.refresh("codex"))
            row, = usage.rows()
        self.assertEqual((row["week"], row["weekAt"], row["fiveHour"], row["fiveHourAt"]),
                         (100, 2000010000000, 10, 2000009940000))

    def test_groups_and_independent_resets(self):
        agy(self.home/"agy")
        self.assertTrue(self.live.refresh("agy"))
        rows = usage.rows()
        self.assertEqual([(r["label"], r["week"], r["fiveHour"]) for r in rows],
                         [("Antigravity · Gemini", 83, 0), ("Antigravity · Claude 和 GPT", 29, 100)])
        for row in rows:
            self.assertTrue(row["active"] and row["kind"] == "agy" and row["at"])
            self.assertEqual(row["weekAt"], 2000000400000)
            self.assertNotIn("fiveHourAt", row)
        with patch("time.time", return_value=2000000400):
            self.assertEqual([(r.get("week"), r["fiveHour"]) for r in usage.rows()], [(None, 0), (None, 100)])

    def test_old_missing_garbage_and_timeout(self):
        self.assertFalse(self.live.read("agy"))
        program(self.home/"agy", "sys.exit('unknown command')\n")
        folder = usage.switcher()
        folder.mkdir(parents=True)
        key = "33333333-3333-4333-8333-333333333333"
        (folder/"accounts.json").write_text(json.dumps(dict(activeAntigravityAccountID=key,
                accounts=[dict(id=key, provider="antigravity")])))
        (folder/"usage-cache.json").write_text(json.dumps(dict(entries=[dict(profileID=key,
                fetchedAt=time.time()-86400, usage=dict(primaryGroupName="Gemini", remainingPercent=90))])))
        self.assertFalse(self.live.refresh("agy"))
        self.assertEqual(usage.rows(), [])
        for kind in ("codex", "agy"):
            program(self.home/kind, "print('garbage')\n")
            self.assertFalse(self.live.read(kind))
            program(self.home/kind, "time.sleep(60)\n")
            started = time.monotonic()
            with patch.dict(self.live.LIMIT, {kind: .5}):
                self.assertFalse(self.live.read(kind))
            self.assertLess(time.monotonic()-started, 1.5)
            pid = int((self.home/(kind+".calls")).read_text().splitlines()[-1])
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_freshness_checked_under_lock_and_failed_read_keeps_age(self):
        codex(self.home/"codex")
        now = time.time()
        with patch("time.time", return_value=now):
            self.assertEqual(self.live.refresh("codex"), now)
        for delay, age in ((9, 10), (120-1, 120), (299, 300)):
            with patch("time.time", return_value=now+delay):
                self.assertEqual(self.live.refresh("codex", age), now)
        self.assertEqual(len((self.home/"codex.calls").read_text().splitlines()), 1)
        program(self.home/"codex", "print('not json')\n")
        with patch("time.time", return_value=now+301):
            self.assertFalse(self.live.refresh("codex", 300))
            self.assertFalse(self.live.refresh("codex"))
        self.assertEqual(len((self.home/"codex.calls").read_text().splitlines()), 2)
        row, = usage.rows()
        self.assertEqual((row["at"], row["week"]), (int(now*1000), 70))

    def test_switch_during_read_drops_result(self):
        def switch(kind):
            folder = usage.switcher()
            folder.mkdir(parents=True)
            (folder/"accounts.json").write_text(json.dumps(dict(
                activeAccountID="11111111-1111-4111-8111-111111111111")))
            return dict(usage=dict(remainingPercent=17))
        with patch.object(self.live, "read", switch):
            self.assertFalse(self.live.refresh("codex"))
        self.assertFalse(usage.store().exists())

    def test_two_processes_one_read_and_no_lost_update(self):
        codex(self.home/"codex", delay=.3)
        agy(self.home/"agy")
        jobs = [subprocess.Popen([sys.executable, "-B", "-c",
                "import usage_live; assert usage_live.refresh("+repr(kind)+")"], cwd=HERE.parent)
                for kind in ("codex", "agy", "codex")]
        self.assertEqual([job.wait(5) for job in jobs], [0, 0, 0])
        self.assertEqual(len((self.home/"codex.calls").read_text().splitlines()), 1)
        self.assertEqual(len(usage.rows()), 3)

    def test_idle_periods_and_post_turn(self):
        schedule = self.live.Schedule()
        self.assertEqual(schedule.due(False, 0), {})
        self.assertEqual(schedule.due(True, 1), dict(codex=300, agy=300))
        schedule.ended("agy", 130)
        self.assertEqual(schedule.due(True, 149), {})
        self.assertEqual(schedule.due(True, 150), dict(agy=120))
        self.assertEqual(schedule.due(True, 301), dict(codex=300))
        self.assertEqual(schedule.due(True, 750), dict(codex=300, agy=600))
        self.assertEqual(schedule.due(False, 2000), {})


class Request(unittest.TestCase):
    def test_worker_twice_without_agy_and_automatic_on_hello(self):
        with run_worker.fixture() as (phone, _):
            self.assertIn("usage.refresh", phone.features)
            codex(phone.base/"codex", delay=.2)
            phone.send("hello", client="ios-2")
            inbox = phone.get("inbox", lambda box: bool(box["usage"]))
            self.assertEqual(inbox["usage"][0]["week"], 70)
            for nonce in ("refresh_1", "refresh_2"):
                phone.send("usage.refresh", nonce=nonce)
                self.assertEqual(phone.get("usage"), dict(type="usage", nonce=nonce,
                                conn=phone.conn, usage=inbox["usage"]))
            self.assertEqual(len((phone.base/"codex.calls").read_text().splitlines()), 1)
            phone.send("usage.refresh", nonce="bad")
            self.assertEqual(phone.get("error")["code"], "invalid")

    def test_worker_request_does_not_block_or_poll_mac_home(self):
        with run_worker.fixture() as (phone, _):
            phone.send("hello", client="mac-home")
            codex(phone.base/"codex", delay=.35)
            agy(phone.base/".local/bin/agy")
            self.assertFalse((phone.base/"codex.calls").exists())
            phone.send("usage.refresh", nonce="refresh_3")
            phone.ping()
            answer = phone.get("usage")
            self.assertEqual([r["week"] for r in answer["usage"]], [70, 83, 29])
            box = next((m for _, m in phone.received if m["type"] == "inbox" and len(m["usage"]) == 3), None)
            self.assertEqual((box or phone.get("inbox", lambda m: len(m["usage"]) == 3))["usage"], answer["usage"])

    def test_worker_neither_installed(self):
        with run_worker.fixture() as (phone, _):
            phone.send("usage.refresh", nonce="refresh_4")
            self.assertEqual(phone.get("usage"), dict(type="usage", conn=phone.conn, nonce="refresh_4",
                                                       usage=[], code="failed"))


if __name__ == "__main__":
    unittest.main()
