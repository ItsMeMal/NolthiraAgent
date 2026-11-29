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

    async def test_worker_cannot_update_tasks_without_active_task_scope(self):
        board = self.make_board()
        task = await board.create_task("Build", "Build it", "coder")
        updated = await board.update_task(
            task.id,
            status="completed",
            actor="coder",
        )
        self.assertIsNone(updated)
        self.assertEqual(task.status, "pending")

    async def test_worker_can_update_its_exact_active_task(self):
        board = self.make_board()
        task = await board.create_task("Build", "Build it", "coder")
        updated = await board.update_task(
            task.id,
            status="completed",
            actor="coder",
            actor_task_id=task.id,
        )
        self.assertIs(task, updated)
        self.assertEqual(task.status, "completed")

    async def test_worker_cannot_update_another_task_assigned_to_same_role(self):
        board = self.make_board()
        own = await board.create_task("Own", "Own task", "coder")
        other = await board.create_task("Other", "Other task", "coder")
        updated = await board.update_task(
            other.id,
            status="completed",
            actor="coder",
            actor_task_id=own.id,
        )
        self.assertIsNone(updated)
        self.assertEqual(own.status, "pending")
        self.assertEqual(other.status, "pending")

    async def test_failed_prerequisite_blocks_dependent_task(self):
        board = self.make_board()
        first = await board.create_task("Plan", "Plan it", "planner")
        second = await board.create_task("Build", "Build it", "coder", depends_on=[first.id])
        await board.update_task(first.id, status="failed")
        blocked = await board.block_unrunnable_tasks()
        self.assertTrue(blocked)
        self.assertEqual(second.status, "blocked")
        self.assertIn(first.id, second.result)


class TeamRolePermissionTests(unittest.TestCase):
    def test_read_only_roles_do_not_receive_terminal_or_parent_mcp_tools(self):
        from pathlib import Path
        from nolthira.tools.base import Tool, ToolRegistry
        from nolthira.team.team_tools import build_team_agent_registry

        board = TeamBoard(
            run_id="readonly-test",
            goal="audit",
            preset="audit",
            mode="parallel",
            roles=["reviewer"],
        )
        parent = ToolRegistry()
        parent.register(Tool(
            name="mcp_admin",
            description="Remote admin action",
            parameters={"type": "object", "properties": {}},
            handler=lambda: "should not be exposed",
        ))
        registry = build_team_agent_registry(
            board=board,
            agent_id="reviewer",
            root_dir=Path.cwd(),
            toolsets=["filesystem", "terminal"],
            parent_registry=parent,
            read_only_fs=True,
        )
        self.assertIsNotNone(registry.get("read_file"))
        self.assertIsNone(registry.get("write_file"))
        self.assertIsNone(registry.get("run_command"))
        self.assertIsNone(registry.get("mcp_admin"))


class TeamFallbackRoleTests(unittest.IsolatedAsyncioTestCase):
    async def test_analyst_receives_read_only_analysis_task_not_implementation_task(self):
        board = TeamBoard(
            run_id="fallback-roles",
            goal="audit an application",
            preset="audit",
            mode="team",
            roles=["planner", "coder", "analyst"],
        )
        manager = TeamManager(llm_client=None, root_dir=None)
        await manager._populate_fallback_tasks(
            board,
            goal="audit an application",
            roles=board.roles,
        )
        analyst_tasks = [item for item in board.tasks if item.assigned_to == "analyst"]
        self.assertEqual(len(analyst_tasks), 1)
        self.assertIn("inspect & verify", analyst_tasks[0].title.lower())
        coder_tasks = [item for item in board.tasks if item.assigned_to == "coder"]
        self.assertEqual(len(coder_tasks), 1)
        self.assertIn("implement", coder_tasks[0].title.lower())


class TeamSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_error_output_overrides_an_agent_claimed_completed_status(self):
        board = TeamBoard(
            run_id="scheduler-error",
            goal="test mission",
            preset="dev",
            mode="team",
            roles=["coder"],
        )
        task = await board.create_task("Build", "fail and self-mark completed", "coder")
        manager = TeamManager(llm_client=None, root_dir=None)

        class FakeAgent:
            async def run(self, task, context="", task_id=None):
                await board.update_task(task_id, status="completed", result="model claimed success")
                return "Error in Code Writer: actual failure"

        manager._make_agent = lambda *args, **kwargs: FakeAgent()
        await manager._run_wave_loop(board, ["coder"], {})
        self.assertEqual(task.status, "failed")
        self.assertIn("actual failure", task.result)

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


    async def test_explicit_auto_approve_bypasses_interactive_prompt(self):
        permissions = TerminalPermissionManager(interactive=True, auto_approve=True)
        self.assertTrue(await permissions.authorize("npm install", RiskLevel.SUSPICIOUS, "package install"))
        self.assertIsNone(permissions.current_request)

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

    async def test_session_choice_resolves_all_already_queued_requests(self):
        permissions = TerminalPermissionManager(interactive=True)
        first = asyncio.create_task(permissions.authorize("npm test", RiskLevel.SAFE, "first"))
        second = asyncio.create_task(permissions.authorize("git status", RiskLevel.SAFE, "second"))
        await asyncio.sleep(0)
        self.assertTrue(permissions.resolve("allow_session"))
        self.assertTrue(await asyncio.wait_for(first, timeout=1))
        self.assertTrue(await asyncio.wait_for(second, timeout=1))
        self.assertEqual(permissions.session_policy, "allow")

    async def test_disabling_interactive_ui_denies_pending_requests(self):
        permissions = TerminalPermissionManager(interactive=True)
        pending = asyncio.create_task(permissions.authorize("npm test", RiskLevel.SAFE, "pending"))
        await asyncio.sleep(0)
        permissions.set_ui_active(False)
        self.assertFalse(await asyncio.wait_for(pending, timeout=1))


if __name__ == "__main__":
    unittest.main()
