"""Per-item reasons on the wire, through the same readers as the conversation."""
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from run_feed import AGY, CLAUDE, CODEX, append, event, human, pb
import run_find


class Notices(unittest.IsolatedAsyncioTestCase):
    tid = run_find.Reading.tid
    stamp = run_find.Reading.stamp
    prepare = run_find.Reading.prepare
    answer = run_find.Reading.answer
    read = run_find.Reading.read
    request = run_find.Reading.request
    ask = run_find.Reading.ask
    open = run_find.Reading.open
    output = run_find.Reading.output

    def turns(self, agent):
        if agent == AGY:
            self.log.step(1, 17, pb((3, pb((3, "RESOURCE_EXHAUSTED private")))), turn="first")
            self.log.step(2, 17, pb((1, "503 service unavailable private")), turn="second")
            self.log.step(3, 17, pb((1, "unknown private")), turn="third")
            self.log.step(4, 14, pb((2, "try again")), turn="last")
            self.log.step(5, 15, pb((1, "success")), turn="last")
        elif agent == CLAUDE:
            append(self.log.paths[agent], human(1),
                   dict(type="assistant", uuid="e1", isApiErrorMessage=True,
                        message=dict(content=[dict(type="text", text="rate limit private")])),
                   human(2), dict(type="system", uuid="e2", subtype="api_error",
                                  error=dict(type="overloaded_error", message="private")),
                   human(3), dict(type="assistant", uuid="e3", isApiErrorMessage=True,
                                  message=dict(content="unknown private")),
                   human(4), dict(type="assistant", uuid="done", message=dict(content="success", stop_reason="end_turn")))
        else:
            append(self.log.paths[agent], event("error", codex_error_info="usage_limit_exceeded", message="private"),
                   event("task_started", turn_id="second"),
                   event("item_completed", turn_id="second", item=dict(type="ErrorMessage", id="e2",
                                                                      error=dict(status=503, message="private"))),
                   event("task_error", turn_id="third", message="unknown private"),
                   event("task_started", turn_id="last"),
                   event("item_completed", turn_id="last", item=dict(type="AgentMessage", id="done",
                                                                    content="success", phase="final_answer")),
                   event("task_complete", turn_id="last"))

    async def test_reasons_survive_paging_and_a_good_turn(self):
        for agent in (CODEX, CLAUDE, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                self.turns(agent)
                snap = await self.open(limit=1)
                last, = snap["items"]
                self.assertEqual(last["text"], "success")
                self.assertNotIn("reason", last)
                older = await self.ask("before", before=last["id"], limit=20)
                errors = [i for i in older["items"] if i.get("notice") == "error"]
                self.assertEqual([i.get("reason") for i in errors], ["limit", "temporary", None])
                self.assertNotIn("private", repr(older))
                self.assertEqual({i["text"] for i in errors}, {"执行出错，请在终端里查看"})
                self.assertFalse(any("reason" in i for i in older["items"] if i not in errors))
                self.assertNotIn("outcome", self.feeds.cache[self.tid].card)

    async def test_only_the_card_changes_after_a_limit(self):
        for agent in (CODEX, CLAUDE, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                if agent == AGY:
                    self.log.step(1, 17, pb((1, "quota exhausted")))
                elif agent == CLAUDE:
                    append(self.log.paths[agent], dict(type="system", uuid="e", subtype="api_error",
                                                       error=dict(status=429)))
                else:
                    append(self.log.paths[agent], event("turn_error", error=dict(code="usage_limit_exceeded")))
                snap = await self.open()
                error = snap["items"][-1]
                self.assertEqual(error["reason"], "limit")
                self.assertEqual(self.feeds.cache[self.tid].card["outcome"], "limit")
                if agent == AGY:
                    self.log.step(2, 14, pb((2, "next")), turn="again")
                    self.log.step(3, 15, pb((1, "ok")), turn="again")
                elif agent == CLAUDE:
                    append(self.log.paths[agent], human(2),
                           dict(type="assistant", uuid="done", message=dict(content="ok", stop_reason="end_turn")))
                else:
                    append(self.log.paths[agent], event("task_started", turn_id="again"),
                           event("item_completed", turn_id="again", item=dict(type="AgentMessage", id="done",
                                                                              content="ok", phase="final_answer")),
                           event("task_complete", turn_id="again"))
                done = await self.read()
                self.assertEqual(done["items"][-1]["text"], "ok")
                self.assertNotIn("reason", done["items"][-1])
                self.assertNotIn("outcome", self.feeds.cache[self.tid].card)
                self.assertIn(error, self.feeds.cache[self.tid].recent["items"])

    def test_specific_limit_wins_over_a_request_to_try_again(self):
        from feed._shared import notice
        self.assertEqual(notice("error", {"message": "try again later", "code": "rate_limit"})["reason"], "limit")
        self.assertEqual(notice("error", {"error": {"status_code": 503}}).get("reason"), "temporary")
        self.assertEqual(notice("error", {"message": "temporarily refused"}).get("reason"), "temporary")
        self.assertNotIn("reason", notice("error", {"description": "429"}))

    async def test_card_uses_the_item_without_rescanning_the_log(self):
        from unittest.mock import patch
        from readers import Reader
        self.prepare(CODEX)
        append(self.log.paths[CODEX], event("error", codex_error_info="usage_limit_exceeded"))
        reader = Reader(self.p, None)
        self.addCleanup(reader.close)
        reader.handle = self.log.reader(CODEX)
        batch = reader.handle.snapshot(10)
        log = reader.handle._log
        with patch.object(type(log), "matching", wraps=log.matching) as scans:
            self.assertEqual(reader.summary(batch, True)[0]["outcome"], "limit")
            self.assertEqual(scans.call_count, 0)

    async def test_build_failure_after_the_legacy_limit(self):
        for agent in (CODEX, CLAUDE, AGY):
            with self.subTest(agent=agent):
                self.prepare(agent)
                self.output("building a module\n" * 20000 + "Build failed, 1 error")
                key = (await self.open())["items"][-1]["id"]
                first = await self.ask("detail", item=key, page=True)
                self.assertIn("next", first)
                self.assertNotIn("failed", first["body"])
                self.assertTrue(first["tail"].endswith("Build failed, 1 error"))


if __name__ == "__main__":
    unittest.main()
