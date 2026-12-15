import unittest
from unittest.mock import patch

from prompt_toolkit.formatted_text import to_formatted_text
from rich.cells import cell_len
from rich.text import Text

from nolthira.cli import build_bottom_toolbar, build_prompt_fragments
from nolthira.ui import scene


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


if __name__ == "__main__":
    unittest.main()
