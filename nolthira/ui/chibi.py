"""Chibi mascot: a second mascot, selected with `/mascot chibi`, drawn with half-blocks."""

from __future__ import annotations

import base64
import os
import shutil
import zlib
from functools import lru_cache

from rich.text import Text

from .chibi_data import COLS, DATA, FRAMES, ROWS_PX

# Art is 31 lines; leave room for the telemetry lines and the input box
MIN_WIDTH = COLS + 2
MIN_HEIGHT = ROWS_PX // 2 + 12

_MODE_STATES = {"think": "thinking", "tool": "executing", "synth": "synthesizing", "retry": "retrying"}


def chibi_selected() -> bool:
    return os.getenv("NOLTHIRA_MASCOT", "piko").strip().lower() == "chibi"


def chibi_fits(width: int) -> bool:
    return width >= MIN_WIDTH and shutil.get_terminal_size((80, 24)).lines >= MIN_HEIGHT


def chibi_state(mode_kind: str, elapsed: float) -> str:
    if mode_kind == "think" and elapsed >= 20.0:
        return "waiting"
    return _MODE_STATES.get(mode_kind, "idle")


@lru_cache(maxsize=None)
def _pixels(state: str) -> bytes:
    return zlib.decompress(base64.b85decode(DATA[state]))


@lru_cache(maxsize=None)
def render_chibi_text(state: str, frame_idx: int) -> Text:
    """One frame as Rich text. Black pixels are transparent. `frame_idx` must be below FRAMES."""
    raw = _pixels(state)
    base = frame_idx * COLS * ROWS_PX * 3

    def pixel(x: int, y: int):
        i = base + (y * COLS + x) * 3
        r, g, b = raw[i:i + 3]
        return f"#{r:02x}{g:02x}{b:02x}" if r or g or b else None

    out = Text(no_wrap=True)
    for y in range(0, ROWS_PX, 2):
        for x in range(COLS):
            top, bottom = pixel(x, y), pixel(x, y + 1)
            if top and bottom:
                out.append("▀", style=f"{top} on {bottom}")
            elif top:
                out.append("▀", style=top)
            elif bottom:
                out.append("▄", style=bottom)
            else:
                out.append(" ")
        if y + 2 < ROWS_PX:
            out.append("\n")
    return out
