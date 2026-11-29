import io
import unittest

from rich.console import Console

from nolthira.ui.controller import AgentUIController


class BusyAgentToolbarTests(unittest.TestCase):
    def test_toolbar_lists_main_agent_and_all_active_subagents(self):
        output = io.StringIO()
        controller = AgentUIController(
            model_name="vendor/deepai-coder",
            provider_name="DeepAI Router",
            mode_id="auto",
            console_instance=Console(file=output, force_terminal=False, width=120),
        )
        controller.set_interactive_prompt(True)
        controller.start_thinking("Planning the implementation")

        controller.on_subagent_event(
            "start",
            "Starting subagent [coder] run-sub-001: Implement the API changes",
        )
        controller.on_subagent_event(
            "tool_call",
            "[run-sub-001] run_command: npm test",
        )
        controller.on_subagent_event(
            "start",
            "Starting subagent [reviewer] run-sub-002: Review the implementation",
        )

        toolbar = "".join(fragment for _, fragment in controller.render_busy_toolbar())

        self.assertIn("NOLTHIRA", toolbar)
        self.assertIn("MAIN", toolbar)
        self.assertIn("WORKERS  2 active", toolbar)
        self.assertIn("@coder", toolbar)
        self.assertIn("@reviewer", toolbar)
        self.assertIn("run_command: npm test", toolbar)
        self.assertIn("DeepAI Router", toolbar)
        self.assertIn("deepai-coder", toolbar)
        self.assertIn("follow-up", toolbar.lower())

    def test_finished_worker_remains_visible_with_completed_state(self):
        controller = AgentUIController(
            model_name="deepai-coder",
            console_instance=Console(file=io.StringIO(), force_terminal=False, width=120),
        )
        controller.set_interactive_prompt(True)
        controller.on_subagent_event(
            "start",
            "Starting subagent [researcher] run-sub-003: Read the provider docs",
        )
        controller.on_subagent_event(
            "finish",
            "Subagent run-sub-003 completed.",
        )

        toolbar = "".join(fragment for _, fragment in controller.render_busy_toolbar())
        self.assertIn("@researcher", toolbar)
        self.assertIn("COMPLETED", toolbar)


if __name__ == "__main__":
    unittest.main()
