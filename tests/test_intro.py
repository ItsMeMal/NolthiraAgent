import io
import re
import unittest

from rich.console import Console

from nolthira.ui import intro
from nolthira.ui.tui import GRADIENT_COLORS, RAW_LOGO

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
KW = dict(logo=RAW_LOGO, gradient=GRADIENT_COLORS, total=154, model="m-1", session="abcd1234",
          provider="Prov", skills=3, tools=48, mode_icon="◈", mode_label="AUTO", cwd="/x/proj",
          header_right=" proj (main) ")


def _plain(t: float, fr: int) -> list:
    c = Console(file=io.StringIO(), force_terminal=True, color_system="truecolor", width=156)
    c.print(intro.build_intro_frame(t, fr, **KW), end="")
    return _ANSI.sub("", c.file.getvalue()).split("\n")


class IntroTests(unittest.TestCase):
    def test_every_frame_has_constant_size(self):
        for fr in range(0, 71, 5):
            lines = _plain(fr * intro.FRAME_DT, fr)
            self.assertEqual(len(lines), intro.TOTAL_ROWS)
            self.assertEqual({len(l) for l in lines}, {154})

    def test_settled_frame_shows_real_data(self):
        text = "\n".join(_plain(3.5, 70))
        for needle in ("Router: Prov", "Model: m-1", "abcd1234", "48 tools online", "proj (main)", "100%", "AUTO  ·  Prov"):
            self.assertIn(needle, text)

    def test_small_terminal_is_rejected(self):
        c = Console(file=io.StringIO(), force_terminal=True, width=100)
        ok = intro.play_intro(c, logo=RAW_LOGO, gradient=GRADIENT_COLORS, model="m", session="s", provider="p",
                              skills=1, tools=1, mode_icon="◈", mode_label="AUTO")
        self.assertFalse(ok)
        self.assertEqual(c.file.getvalue(), "")


if __name__ == "__main__":
    unittest.main()


class CompactIntroTests(unittest.TestCase):
    def test_compact_layout_fits_narrow_terminal(self):
        import io
        from rich.console import Console
        from nolthira.ui import intro, tui

        self.assertTrue(intro.min_width(tui.RAW_LOGO, 0) < intro.min_width(tui.RAW_LOGO))
        for width, compact in ((130, True), (156, False)):
            total = width - 2
            self.assertEqual(intro.is_compact(tui.RAW_LOGO, total), compact)
            frame = intro.build_intro_frame(
                5.0, 100, logo=tui.RAW_LOGO, gradient=tui.GRADIENT_COLORS, total=total, model="m", session="s",
                provider="p", skills=1, tools=1, mode_icon="◈", mode_label="AUTO", cwd="/x", header_right=" x ")
            lines = frame.plain.split("\n")
            self.assertEqual({len(l) for l in lines}, {total})
            self.assertIn("Nolthira", lines[0])
            self.assertEqual("AUTO" in lines[0], compact)
