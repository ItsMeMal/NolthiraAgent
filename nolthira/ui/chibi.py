"""Chibi mascot: a second mascot, selected with `/mascot chibi`, drawn with half-blocks."""

from __future__ import annotations

import base64
import os
import shutil
import zlib
from functools import lru_cache

from rich.text import Text

from .chibi_data import COLS, DATA, FRAMES, ROWS_PX

# Two sizes: the whole body, or a close-up cropped from the same frames for short terminals
# Telemetry, rules, input box, toolbar and the completion menu space prompt_toolkit reserves.
# With less than this the composer silently clips the status lines.
_SPARE_LINES = 16
_CLOSE_W, _CLOSE_H = 48, 38
# Top-left corner of the close-up per state, so the face and its prop stay in view
_CLOSE_AT = {
    "idle": (6, 5), "thinking": (10, 5), "executing": (12, 11), "synthesizing": (8, 6),
    "retrying": (10, 7), "waiting": (10, 20), "success": (8, 2),
}
MIN_WIDTH = _CLOSE_W + 2
MIN_HEIGHT = _CLOSE_H // 2 + _SPARE_LINES

_MODE_STATES = {"think": "thinking", "tool": "executing", "synth": "synthesizing", "retry": "retrying"}


def chibi_selected() -> bool:
    return os.getenv("NOLTHIRA_MASCOT", "piko").strip().lower() == "chibi"


def terminal_lines() -> int:
    return shutil.get_terminal_size((80, 24)).lines


def chibi_size(width: int) -> str | None:
    """'full', 'close', or None when the terminal cannot hold either."""
    lines = terminal_lines()
    if width >= COLS + 2 and lines >= ROWS_PX // 2 + _SPARE_LINES:
        return "full"
    if width >= MIN_WIDTH and lines >= MIN_HEIGHT:
        return "close"
    return None


def chibi_fits(width: int) -> bool:
    return chibi_size(width) is not None


def chibi_state(mode_kind: str, elapsed: float) -> str:
    if mode_kind == "think" and elapsed >= 20.0:
        return "waiting"
    return _MODE_STATES.get(mode_kind, "idle")


@lru_cache(maxsize=None)
def _pixels(state: str) -> bytes:
    return zlib.decompress(base64.b85decode(DATA[state]))


@lru_cache(maxsize=None)
def render_chibi_text(state: str, frame_idx: int, size: str = "full") -> Text:
    """One frame as Rich text. Black pixels are transparent. `frame_idx` must be below FRAMES."""
    raw = _pixels(state)
    base = frame_idx * COLS * ROWS_PX * 3

    def pixel(x: int, y: int):
        i = base + (y * COLS + x) * 3
        r, g, b = raw[i:i + 3]
        return f"#{r:02x}{g:02x}{b:02x}" if r or g or b else None

    left, top_px = _CLOSE_AT[state] if size == "close" else (0, 0)
    width, height = (_CLOSE_W, _CLOSE_H) if size == "close" else (COLS, ROWS_PX)

    out = Text(no_wrap=True)
    for y in range(top_px, top_px + height, 2):
        for x in range(left, left + width):
            top, bottom = pixel(x, y), pixel(x, y + 1)
            if top and bottom:
                out.append("▀", style=f"{top} on {bottom}")
            elif top:
                out.append("▀", style=top)
            elif bottom:
                out.append("▄", style=bottom)
            else:
                out.append(" ")
        if y + 2 < top_px + height:
            out.append("\n")
    return out
