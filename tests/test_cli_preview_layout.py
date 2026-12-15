import re
import unittest
from unittest.mock import patch

from prompt_toolkit.formatted_text import to_formatted_text
from rich.cells import cell_len
from rich.text import Text

from nolthira.cli import apply_composer_frame, build_bottom_toolbar, build_prompt_fragments
from nolthira.ui import scene


def _plain(ansi: str) -> str:
    """Drop ANSI colour codes: gradients and syntax colours split styled runs."""
    return re.sub(r"\x1b\[[0-9;]*m", "", ansi)


class PreviewLayoutTests(unittest.TestCase):
    def test_scene_expands_to_the_available_terminal_width(self):
        frame = scene.build_frame(
            state="think",
            sprite=Text("piko\\npiko\\npiko\\npiko"),
            width=180,
            caption="Piko lagi mikir... 0.0s",
            head=[("Thinking & coordinating...", "bold")],
            detail=[("", ""), ("", "")],
            workspace="Nexthira-Cpanel",
            branch="main",
        )
        lines = frame.plain.splitlines()
        self.assertGreaterEqual(len(lines), 12)
        self.assertTrue(all(cell_len(line) == 178 for line in lines))

    def test_reference_height_is_supported(self):
        with patch.object(scene, "terminal_lines", return_value=24):
            self.assertTrue(scene.fits(180))

    def test_small_terminal_prop_is_present_and_compact(self):
        rendered = scene._box(scene.idle_box(), scene._COLORS["think"])
        self.assertEqual(len(rendered), 5)
        self.assertTrue(all(cell_len(line.plain) == 8 for line in rendered))
        self.assertIn(">_ ▌", rendered[2].plain)

    def test_starfield_scales_across_the_full_scene(self):
        sky = scene._sky_row(0, 178, 0, 178)
        self.assertEqual(cell_len(sky.plain), 178)
        self.assertGreaterEqual(sky.plain.count("✦"), 2)

    def test_busy_prompt_has_a_separate_framed_input(self):
        fragments = build_prompt_fragments(
            "deepseek-v4.1-flash",
            "auto",
            busy=True,
            busy_ansi="Piko panel and helper line",
            term_width=120,
        )
        rendered = "".join(value for _style, value in to_formatted_text(fragments))
        self.assertIn("╭", rendered)
        self.assertIn("│ ❯ ", rendered)
        frame_line = next(line for line in rendered.splitlines() if line.startswith("╭"))
        self.assertEqual(len(frame_line), 118)

    def test_busy_footer_closes_input_frame_then_shows_compact_hud(self):
        fragments = build_bottom_toolbar(
            "auto",
            "Mallss Nexus Route",
            "session",
            busy=True,
            model_name="deepseek-v4.1-flash",
            ctx_summary={"label": "ctx 12%", "bar": "[█░░░░░░░░░]"},
            queue_count=0,
            term_width=120,
        )
        rendered = "".join(value for _style, value in fragments)
        self.assertTrue(rendered.startswith("╰"))
        self.assertIn("deepseek-v4.1-flash", rendered)
        self.assertIn("ctx 12%", rendered)
        self.assertNotIn("ctrl+s", rendered.lower())

    def test_expanded_preview_box_renders_read_scroll_diff_and_run_output(self):
        from nolthira.ui.controller import AgentUIController
        from nolthira.ui import tui
        from rich.console import Console
        import io

        buf = io.StringIO()
        test_con = Console(file=buf, width=120, legacy_windows=False)
        ctrl = AgentUIController(
            model_name="deepseek-v4.1-flash",
            console_instance=test_con,
            composer_mode=True,
        )
        with patch.object(tui, "console", test_con), patch("nolthira.ui.scene.terminal_lines", return_value=30):
            ctrl.on_tool_call("read_file", {"path": "auth/login.py"})
            ctrl.on_tool_result("read_file", "from auth import db\nrow = db.find(user)\nif not row:\n    return False", 0.05)
            read_ansi = ctrl.render_busy_banner_ansi(width=120)
            self.assertIn("login.py", _plain(read_ansi))
            self.assertIn("Piko lagi", _plain(read_ansi))

            ctrl.on_tool_call("patch_file", {"path": "auth/login.py", "target": "if password == row.password:", "replacement": "if verify(password, row.pw_hash):"})
            ctrl.on_tool_result("patch_file", "Successfully patched auth/login.py", 0.04)
            edit_ansi = ctrl.render_busy_banner_ansi(width=120)
            self.assertIn("verify(password, row.pw_hash)", _plain(edit_ansi))

            ctrl.on_tool_call("run_command", {"command": "pytest tests/test_auth.py -q"})
            run_ansi = ctrl.render_busy_banner_ansi(width=120)
            self.assertIn("pytest tests/test_auth.py -q", _plain(run_ansi))
            self.assertIn("running", _plain(run_ansi))

            ctrl.on_tool_result("run_command", "........ [100%]\n8 passed in 0.01s", 0.12)
            done_ansi = ctrl.render_busy_banner_ansi(width=120)
            self.assertIn("8 passed in 0.01s", _plain(done_ansi))

            ctrl.mark_turn_ok()
            ctrl.finish_stream()
            out_txt = buf.getvalue()
            self.assertIn("Beres!", out_txt)
            self.assertIn("✓ baca", out_txt)
            self.assertIn("✓ edit", out_txt)
            self.assertIn("✓ command", out_txt)

    def test_idle_prompt_has_full_top_frame_and_narrow_clipping(self):
        wide = "".join(
            value
            for _style, value in to_formatted_text(
                build_prompt_fragments(
                    "glm-5.3-flash-free",
                    "auto",
                    "Mallss",
                    "master",
                    busy=False,
                    term_width=120,
                )
            )
        )
        top_wide = wide.splitlines()[0]
        self.assertTrue(top_wide.startswith("╭─ "))
        self.assertTrue(top_wide.endswith("─╮"))
        self.assertIn("Shift+Tab ⇄ mode", top_wide)
        self.assertEqual(cell_len(top_wide), 118)
        self.assertEqual(wide.splitlines()[1], "│ ❯ ")

        narrow = "".join(
            value
            for _style, value in to_formatted_text(
                build_prompt_fragments(
                    "very-long-model-name-for-testing",
                    "auto",
                    "very-long-workspace-folder",
                    "feature/very-long-branch-name",
                    busy=False,
                    term_width=52,
                )
            )
        )
        top_narrow = narrow.splitlines()[0]
        self.assertTrue(top_narrow.startswith("╭─ "))
        self.assertTrue(top_narrow.endswith("╮"))
        self.assertEqual(cell_len(top_narrow), 50)
        self.assertEqual(narrow.splitlines()[1], "│ ❯ ")

    def test_apply_composer_frame_renders_four_sided_box(self):
        import asyncio
        import io
        from prompt_toolkit import PromptSession
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output.vt100 import Vt100_Output

        async def _run():
            buf = io.StringIO()
            out = Vt100_Output(buf, lambda: Size(rows=24, columns=100))
            with create_pipe_input() as inp:
                sess = PromptSession(
                    input=inp,
                    output=out,
                    prompt_continuation=lambda _w, _l, _wc: [("class:input-frame", "│   ")],
                )
                apply_composer_frame(sess, lambda: 100, lambda: False)

                async def _send():
                    await asyncio.sleep(0.05)
                    inp.send_text("tes bingkai\r")

                asyncio.create_task(_send())
                frags = build_prompt_fragments(
                    "glm-5.3-flash-free",
                    "auto",
                    "Mallss",
                    "master",
                    busy=False,
                    term_width=100,
                )
                await sess.prompt_async(frags, placeholder="Ask anything, or type / for commands...")
            return buf.getvalue()

        rendered = asyncio.run(_run())
        self.assertIn("╭─ ", rendered)
        self.assertIn(" ─╮", rendered)
        self.assertIn("│ ❯ ", rendered)
        self.assertIn("│", rendered)
        self.assertIn("╰" + "─" * 96 + "╯", rendered)


if __name__ == "__main__":
    unittest.main()
