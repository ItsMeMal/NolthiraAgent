import io
import unittest

from rich.console import Console

from nolthira.team.board import TeamBoard
from nolthira.team.ui import _render_board_panel


class TeamMissionControlRenderingTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_mission_control_renders_roster_tasks_and_tool_activity(self):
        board = TeamBoard(
            run_id="render-test",
            goal="Build a sample app",
            preset="dev",
            mode="team",
            roles=["coder"],
        )
        board.init_agent("coder", "Code Writer", "Implements application code")
        task = await board.create_task(
            "Build UI",
            "Create the application interface",
            "coder",
        )
        await board.set_agent_state(
            "coder",
            "tool",
            current_task=task.title,
            current_tool="run_command(npm test)",
        )
        await board.record_tool_start(
            agent_id="coder",
            role_name="Code Writer",
            tool_name="run_command",
            args_summary="npm test",
        )

        output = io.StringIO()
        console = Console(file=output, width=140, force_terminal=False)
        panel = _render_board_panel(
            board=board,
            task="Build a sample app",
            roles=["coder"],
            mode="team",
            total_elapsed=1.2,
            spinner_frame=0,
        )
        console.print(panel)
        rendered = output.getvalue()

        self.assertIn("TEAM ROSTER", rendered)
        self.assertIn("Code Writer", rendered)
        self.assertIn("TASK BOARD", rendered)
        self.assertIn("T1", rendered)
        self.assertIn("Build UI", rendered)
        self.assertIn("LIVE TOOL ACTIVITY", rendered)
        self.assertIn("run_command", rendered)


if __name__ == "__main__":
    unittest.main()
