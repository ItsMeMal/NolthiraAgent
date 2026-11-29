import asyncio
import unittest

from nolthira.security.guard import RiskLevel
from nolthira.security.terminal_permissions import TerminalPermissionManager
from nolthira.team.board import TeamBoard
from nolthira.team.manager import TeamManager


class TeamBoardValidationTests(unittest.IsolatedAsyncioTestCase):
    def make_board(self):
        board = TeamBoard(
            run_id="test-run",
            goal="test mission",
            preset="dev",
            mode="team",
            roles=["planner", "coder", "reviewer"],
        )
        return board

    async def test_rejects_assignee_outside_active_roster(self):
        board = self.make_board()
        with self.assertRaises(ValueError):
            await board.create_task("Bad assignment", "Do work", "devops")

    async def test_rejects_dependency_that_does_not_exist(self):
        board = self.make_board()
        with self.assertRaises(ValueError):
            await board.create_task("Build", "Build it", "coder", depends_on=["T99"])

    async def test_task_updates_are_scoped_to_assignee(self):
        board = self.make_board()
        task = await board.create_task("Build", "Build it", "coder")
        updated = await board.update_task(task.id, status="completed", actor="reviewer")
        self.assertIsNone(updated)
        self.assertEqual(task.status, "pending")

    async def test_failed_prerequisite_blocks_dependent_task(self):
        board = self.make_board()
        first = await board.create_task("Plan", "Plan it", "planner")
        second = await board.create_task("Build", "Build it", "coder", depends_on=[first.id])
        await board.update_task(first.id, status="failed")
        blocked = await board.block_unrunnable_tasks()
        self.assertTrue(blocked)
        self.assertEqual(second.status, "blocked")
        self.assertIn(first.id, second.result)


class TeamSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_task_does_not_run_its_dependents_or_mark_them_complete(self):
        board = TeamBoard(
            run_id="scheduler-test",
            goal="test mission",
            preset="dev",
            mode="team",
            roles=["coder", "tester"],
        )
        first = await board.create_task("Build", "fail this task", "coder")
        second = await board.create_task("Test", "must not run", "tester", depends_on=[first.id])
        manager = TeamManager(llm_client=None, root_dir=None)

        class FakeAgent:
            async def run(self, task, context="", task_id=None):
                if "fail this task" in task:
                    return "Error in Code Writer: simulated failure"
                raise AssertionError("A task with a failed dependency must not execute")

        manager._make_agent = lambda *args, **kwargs: FakeAgent()
        results = {}
        await manager._run_wave_loop(board, ["coder", "tester"], results)

        self.assertEqual(first.status, "failed")
        self.assertEqual(second.status, "blocked")
        self.assertFalse(board.has_open_tasks())


class TerminalPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_safe_command_is_allowed_without_interactive_cli(self):
        permissions = TerminalPermissionManager()
        allowed = await permissions.authorize("git status", RiskLevel.SAFE, "safe")
        self.assertTrue(allowed)

    async def test_suspicious_command_is_denied_without_interactive_cli(self):
        permissions = TerminalPermissionManager()
        allowed = await permissions.authorize("rm -rf ./build", RiskLevel.SUSPICIOUS, "delete")
        self.assertFalse(allowed)

    async def test_session_allow_applies_to_later_terminal_calls(self):
        permissions = TerminalPermissionManager()
        permissions.set_session_policy("allow")
        self.assertTrue(await permissions.authorize("npm test", RiskLevel.SAFE, "safe"))
        self.assertTrue(await permissions.authorize("git status", RiskLevel.SAFE, "safe"))

    async def test_session_deny_applies_to_later_terminal_calls(self):
        permissions = TerminalPermissionManager()
        permissions.set_session_policy("deny")
        self.assertFalse(await permissions.authorize("npm test", RiskLevel.SAFE, "safe"))


    async def test_interactive_request_waits_for_allow_once_decision(self):
        permissions = TerminalPermissionManager(interactive=True)
        command = asyncio.create_task(
            permissions.authorize("npm test", RiskLevel.SAFE, "workspace command")
        )
        request = await asyncio.wait_for(permissions.wait_for_request(), timeout=1)
        self.assertEqual(request.command, "npm test")
        self.assertTrue(permissions.resolve("allow_once"))
        self.assertTrue(await asyncio.wait_for(command, timeout=1))
        self.assertIsNone(permissions.session_policy)

    async def test_dangerous_command_cannot_be_overridden_by_session_allow(self):
        permissions = TerminalPermissionManager()
        permissions.set_session_policy("allow")
        self.assertFalse(await permissions.authorize("format C:", RiskLevel.DANGEROUS, "destructive"))


if __name__ == "__main__":
    unittest.main()
