import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from nolthira.memory import SQLiteMemory
from nolthira.skills import SkillManager
from nolthira.team import TeamManager
from nolthira.team.manager import pick_preset
from nolthira.team.roster import Roster


class RosterTests(unittest.TestCase):
    def test_persists_names_and_history_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roster.json"
            r = Roster(path)
            self.assertEqual(r.get("coder").name, "Raka")
            r.rename("coder", "Budi")
            r.start_work("coder", "Bangun API")
            self.assertEqual(r.get("coder").state, "working")
            r.finish_work("coder", "Bangun API", "selesai app.py")
            r2 = Roster(path)
            emp = r2.get("coder")
            self.assertEqual((emp.name, emp.tasks_done, emp.state), ("Budi", 1, "standby"))
            self.assertIn("selesai app.py", r2.briefing("coder", "Code Writer"))
            self.assertIn("Budi", r2.briefing("coder", "Code Writer"))

    def test_history_is_capped_and_failures_do_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Roster(Path(tmp) / "r.json")
            for i in range(12):
                r.finish_work("tester", f"t{i}", "ok")
            r.finish_work("tester", "bad", "boom", ok=False)
            self.assertEqual(r.get("tester").tasks_done, 12)
            self.assertLessEqual(len(r.get("tester").history), 8)

    def test_pick_preset(self):
        self.assertEqual(pick_preset("tolong audit keamanan repo ini"), "audit")
        self.assertEqual(pick_preset("buat website toko"), "webapp")
        self.assertEqual(pick_preset("tambah fitur login"), "dev")


class ContinuousWorkTests(unittest.IsolatedAsyncioTestCase):
    async def test_employees_do_not_wait_for_each_other_and_remember_work(self):
        """A slow employee must not hold back others; context carries the employee's own history."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = SQLiteMemory(root / "m.db")
            sk = root / ".skills"; sk.mkdir()
            seen_prompts = []
            stamps = {}

            class LLM:
                model = "mock"

                async def chat_completion(self, messages, tools=None, on_token=None):
                    sys_txt = messages[0].get("content", "")
                    user_txt = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
                    seen_prompts.append(user_txt)
                    for rid in ("researcher", "coder", "reviewer"):
                        if f"(@{rid})" in sys_txt.split("## Your Role")[0]:
                            stamps.setdefault(rid, [time.monotonic()])
                            if rid == "researcher":
                                await asyncio.sleep(0.6)   # slow employee
                            else:
                                await asyncio.sleep(0.05)
                            stamps[rid].append(time.monotonic())
                    return {"role": "assistant", "content": "done"}

            roster = Roster(root / "roster.json")
            mgr = TeamManager(llm_client=LLM(), memory=mem, skill_manager=SkillManager(sk), root_dir=root, roster=roster)
            # three independent tasks, three different employees
            board = mgr._build_board("g", "custom", "parallel", ["researcher", "coder", "reviewer"], include_lead=False)
            for rid in ("researcher", "coder", "reviewer"):
                await board.create_task(title=f"{rid} job", description=f"do {rid}", assigned_to=rid, depends_on=[], created_by="lead")
            # a follow-up for the coder that depends on the coder's own first task
            await board.create_task(title="coder second", description="again", assigned_to="coder", depends_on=["T2"], created_by="lead")

            t0 = time.monotonic()
            run = await mgr.run_team("g", roles=["researcher", "coder", "reviewer"], preset="custom", mode="parallel", board=board)
            self.assertIsNone(run.error)
            statuses = {t.id: t.status for t in board.tasks}
            self.assertTrue(all(v == "completed" for v in statuses.values()), statuses)

            # coder finished first AND started its second task before the slow researcher ended
            coder_calls = len(stamps["coder"])
            self.assertGreaterEqual(coder_calls, 3)
            self.assertLess(stamps["coder"][-1], stamps["researcher"][-1])

            # names show up on the board, history persisted, second coder run saw its first result
            self.assertIn("Raka", board.agents["coder"]["name"])
            self.assertEqual(roster.get("coder").tasks_done, 2)
            self.assertTrue(any("Your recent work" in p and "coder job" in p for p in seen_prompts))
            self.assertEqual(roster.get("researcher").state, "standby")
            self.assertLess(time.monotonic() - t0, 5)


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_submit_task_never_refuses_and_runs_in_order(self):
        from nolthira.team.server import DashboardState
        order = []
        st = DashboardState()
        st.llm_client = object()

        async def fake_run_team(task, **kw):
            cb = kw.get("board_ready_cb")
            if cb:
                res = cb(object())
                if asyncio.iscoroutine(res):
                    await res
            order.append(("start", task))
            await asyncio.sleep(0.05)
            order.append(("end", task))
            return task

        orig = st.run_team
        async def locked(task, **kw):
            async with st._run_lock:
                return await fake_run_team(task, **kw)
        st.run_team = locked
        a = asyncio.create_task(st.submit_task("one"))
        await asyncio.sleep(0.01)
        b = asyncio.create_task(st.submit_task("two"))
        await asyncio.sleep(0.01)
        self.assertEqual(len(st.queue), 2)
        self.assertEqual(await a, "one")
        self.assertEqual(await b, "two")
        self.assertEqual(order, [("start", "one"), ("end", "one"), ("start", "two"), ("end", "two")])
        self.assertEqual(st.queue, [])


if __name__ == "__main__":
    unittest.main()
