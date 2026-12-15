"""
nexus/ui/mascot.py
Animated True-Color Half-Block Pixel Sprite & Terminal Graphics (Kitty / iTerm2 / Sixel)
engine for the Nolthira Mascot (Piko).
"""

from __future__ import annotations

import base64
import os
import struct
import zlib
from typing import Dict, List, Optional, Tuple

from rich.console import Group
from rich.table import Table
from rich.text import Text

from . import chibi, scene


# ---------------------------------------------------------------------------
# Terminal Graphics Protocol Detection (Option 2: Kitty / iTerm2 / Sixel)
# ---------------------------------------------------------------------------

def detect_graphics_protocol(override: Optional[str] = None) -> str:
    """
    Detect active terminal rendering mode:
    'pixel' (True-Color half-block RGB — universal fallback),
    or native graphics protocol 'kitty' | 'iterm2' | 'sixel' when explicitly enabled/supported.
    """
    pref = (override or os.getenv("NOLTHIRA_MASCOT_MODE", "auto")).strip().lower()
    if pref in ("pixel", "kitty", "iterm2", "sixel"):
        return pref

    # Auto mode: detect native graphics terminals (keep 'pixel' default inside standard WT/PowerShell/SSH
    # so Rich Live transient updates remain flicker-free across all consoles)
    term_prog = (os.getenv("TERM_PROGRAM") or "").lower()
    term = (os.getenv("TERM") or "").lower()
    if os.getenv("KITTY_WINDOW_ID") or "kitty" in term or term_prog == "ghostty":
        return "kitty"
    if term_prog in ("iterm.app", "wezterm") or os.getenv("WEZTERM_EXECUTABLE"):
        return "iterm2"
    if os.getenv("NOLTHIRA_ENABLE_SIXEL", "").lower() in ("1", "true", "yes"):
        return "sixel"
    return "pixel"


# ---------------------------------------------------------------------------
# Color Palettes & Procedural 18x8 Pixel Sprite Frames (4 terminal lines)
# ---------------------------------------------------------------------------

# Dynamic multi-color palettes shifting smoothly over time
_THEME_PALETTES = {
    "think": [
        # (highlight, upper, mid, lower, shadow, blush, foot, spark_a, spark_b)
        ("#b8fff4", "#00ffd7", "#38bdf8", "#818cf8", "#4f46e5", "#ff5c93", "#c084fc", "#fbbf24", "#f472b6"),
        ("#d8f3ff", "#22d3ee", "#60a5fa", "#a78bfa", "#6d28d9", "#fb7185", "#f472b6", "#00ffd7", "#fbbf24"),
        ("#fde7ff", "#38bdf8", "#a78bfa", "#e879f9", "#9333ea", "#ff4d8d", "#38bdf8", "#f472b6", "#00ffd7"),
    ],
    "tool": [
        ("#fef08a", "#fbbf24", "#fb923c", "#f472b6", "#be185d", "#ff477e", "#38bdf8", "#00ffd7", "#fde047"),
        ("#fed7aa", "#f59e0b", "#f43f5e", "#c084fc", "#7e22ce", "#ff6b9d", "#00ffd7", "#fbbf24", "#f472b6"),
    ],
    "synth": [
        ("#f3e8ff", "#c084fc", "#e879f9", "#38bdf8", "#4f46e5", "#ff5c93", "#00ffd7", "#fbbf24", "#67e8f9"),
    ],
    "cozy": [
        # Used when wait > 20s so long runs evolve visually instead of looping monotonously
        ("#fef9c3", "#f472b6", "#c084fc", "#38bdf8", "#4338ca", "#ff4d8d", "#fbbf24", "#00ffd7", "#fde047"),
    ],
}

# 18x8 sprite blueprints. '.' = transparent
# Characters: H=highlight, A=upper, B=mid, C=lower, S=shadow, E=eye, W=eye_glint,
#             P=pink_blush, M=mouth, F=foot, Y=spark_a, K=spark_b

_POSE_IDLE_CENTER = [
    "..Y...HHHHHH...K..",
    "....HHAAAAAAHH....",
    "...HAAWEAAEWAAH...",
    "...AAAEAAAAEAAA...",
    "..KPPAAAMMAAAPP...",
    "...BBBCCCCCCBBB...",
    "....SSCCCCCCSS....",
    ".....FF....FF.....",
]

_POSE_LOOK_RIGHT = [
    "...K..HHHHHH....Y.",
    "....HHAAAAAAHH....",
    "...HAAAWEAAWEAH...",
    "...AAAAEAAAAEAA...",
    "...PPAAAAMMAAAPP..",
    "...BBBCCCCCCBBB...",
    "....SSCCCCCCSS....",
    ".....FF....FF.....",
]

_POSE_LOOK_LEFT = [
    ".Y....HHHHHH..K...",
    "....HHAAAAAAHH....",
    "...HEWAAEWAAAAH...",
    "...AEAAAAEAAAAA...",
    "..PPAAAMMAAAAPP...",
    "...BBBCCCCCCBBB...",
    "....SSCCCCCCSS....",
    ".....FF....FF.....",
]

_POSE_HAPPY_BLINK = [
    ".Y..K.HHHHHH.K..Y.",
    "....HHAAAAAAHH....",
    "...HAAEEAAEEAAH...",
    "...AAAPAAAAPAAA...",
    "..PPPAAAMMMAAAPPP.",
    "...BBBCCCCCCBBB...",
    "....SSCCCCCCSS....",
    "....FF......FF....",
]

_POSE_JUMP_HIGH = [
    "....HHHHHHHHHH....",
    "..HHAAAAAAAAAAHH..",
    "..AAWWEAAAAEWWAA..",
    "..AAEAAAMMMAAEAA..",
    ".KPPPCCCCCCCCPPPY.",
    "...SSCCCCCCCCSS...",
    "....FF......FF....",
    "..................",
]

_POSE_SQUISH_LAND = [
    "..................",
    ".Y..............K.",
    "..HHHHHHHHHHHHHH..",
    ".HAAWEAAAAAAEWAAH.",
    ".BAAEAAAMMMAAEAAAB",
    ".CPPCCCCCCCCCCPPPC",
    "..SSSCCCCCCCCSSS..",
    "...FFF......FFF...",
]

_POSE_WALK_RIGHT = [
    "...Y...HHHHHH.....",
    ".....HHAAAAAAHH...",
    "....HAAWEAAEWAAH..",
    "....AAAEAAAAEAAA..",
    "....PPAAAMMAAAPPK.",
    "....BBBCCCCCCBBB..",
    ".....SSCCCCCCSS...",
    "......FF..FF......",
]

_POSE_WALK_LEFT = [
    ".....HHHHHH...K...",
    "...HHAAAAAAHH.....",
    "..HAAWEAAEWAAH....",
    "..AAAEAAAAEAAA....",
    ".YPPAAAMMAAAPP....",
    "..BBBCCCCCCBBB....",
    "...SSCCCCCCSS.....",
    ".....FF..FF.......",
]

_POSE_TOOL_WORK_A = [
    ".Y..K.HHHHHH.Y..K.",
    "....HHAAAAAAHH....",
    "...HAAWEAAEWAAH...",
    "...AAAEAAAAEAAA...",
    "..YPPAAAMMAAAPPK..",
    "...BBBCCCCCCBBB...",
    "....SSCCCCCCSS....",
    "....FF......FF....",
]

_POSE_TOOL_WORK_B = [
    "K....HHHHHHHH....Y",
    "....HHAAAAAAHH....",
    "...HAAEEAAEEAAH...",
    "...AAAWWAAWWAAA...",
    "..KPPAAAAMMAAAPPY.",
    "...BBBCCCCCCBBB...",
    "....SSCCCCCCSS....",
    ".....FF....FF.....",
]

_POSE_COZY_WAIT = [
    "....K.HHHHHH..Y...",
    "....HHAAAAAAHH....",
    "...HAAEEAAEEAAH...",
    "...AAAPAAAAPAAA...",
    "...PPAAAMMMAAAPP..",
    "...BBBCCCCCCBBB...",
    "....SSCCCCCCSS....",
    ".....FF....FF.....",
]

# Natural choreography (~0.1s per frame). The body never changes shape at random:
# the eyes lead, the body follows, and calm holds vary in length.
_IDLE = [r.replace("Y", ".").replace("K", ".") for r in _POSE_IDLE_CENTER]


def _sink(pose: List[str]) -> List[str]:
    """Exhale / crouch: body drops one pixel, feet stay planted."""
    return ["." * 18] + pose[:6] + [pose[7]]


def _air(pose: List[str]) -> List[str]:
    """Hop: same compact body, feet leave the floor."""
    return pose[:6] + [pose[7], "." * 18]


def _eyes(dx: int = 0, style: str = "open") -> List[str]:
    """Idle body with only the eyes changed."""
    top, bottom = list("...HAAAAAAAAAAH..."), list("...AAAAAAAAAAAA...")
    marks = {
        "open": ({6: "W", 7: "E", 10: "E", 11: "W"}, {7: "E", 10: "E"}),
        "half": ({}, {6: "E", 7: "E", 10: "E", 11: "E"}),
        "happy": ({6: "E", 11: "E"}, {5: "E", 7: "E", 10: "E", 12: "E"}),
    }[style]
    for row, cells in zip((top, bottom), marks):
        for col, char in cells.items():
            row[col + dx] = char
    return _IDLE[:2] + ["".join(top), "".join(bottom)] + _IDLE[4:]


_OPEN = _eyes()
_HALF = _eyes(style="half")
_HAPPY = _eyes(style="happy")
_RIGHT = _eyes(1)
_LEFT = _eyes(-1)
_BLINK = [_HALF, _HALF]


def _breathe(n: int, eyes: List[str] = _OPEN, start: int = 0) -> List[List[str]]:
    """Slow breathing: 1.4s up, 1.0s down."""
    return [eyes if (start + i) % 24 < 14 else _sink(eyes) for i in range(n)]


def _glance(eyes: List[str], n: int) -> List[List[str]]:
    """Eyes move first, a short settle, then hold."""
    return [eyes] * 3 + [_sink(eyes)] * 2 + [eyes] * n


_HOP = [_sink(_OPEN)] * 3 + [_air(_HAPPY)] * 3 + [_sink(_HAPPY)] * 3 + [_HAPPY] * 6

_THINK_SEQUENCE = (
    _breathe(31) + _BLINK + _breathe(19, start=9)
    + _glance(_RIGHT, 9) + [_OPEN] * 2 + _BLINK + _glance(_LEFT, 6)
    + _breathe(27) + _BLINK + [_OPEN] * 2 + _BLINK
    + _breathe(22, start=4) + _HOP + _breathe(12)
)

def _face(rows: Dict[int, str], base: List[str] = _OPEN) -> List[str]:
    """Copy of a pose with a few rows replaced."""
    return [rows.get(i, r) for i, r in enumerate(base)]


def _shift(pose: List[str], dx: int) -> List[str]:
    if dx == 0:
        return pose
    return ["." * dx + r[:-dx] if dx > 0 else r[-dx:] + "." * -dx for r in pose]


def _put(pose: List[str], cells: List[Tuple[int, int, str]]) -> List[str]:
    """Add small props (sweat, Zzz) on empty pixels only."""
    rows = [list(r) for r in pose]
    for row, col, char in cells:
        if rows[row][col] == ".":
            rows[row][col] = char
    return ["".join(r) for r in rows]


# Executing: head down, tapping away, wipes a sweat drop, pleased with itself
_WORK = _face({2: "...HAAAAAAAAAAH...", 3: "...AAWEAAAAEWAA..."})
_TAP = [_shift(_WORK, -1)] * 2 + [_sink(_WORK)] + [_shift(_WORK, 1)] * 2 + [_sink(_WORK)]
_TOOL_SEQUENCE = (
    _TAP * 4
    + [_put(_HALF, [(r, 15, "D")]) for r in (0, 0, 0, 1, 1, 2, 2, 3, 3)]
    + _TAP * 3 + [_HAPPY] * 6
)

# Synthesizing: looks up, nods along, then "aha!"
_UP = _face({2: "...HAAWEAAEWAAH...", 3: "...AAAAAAAAAAAA..."})
_SYNTH_SEQUENCE = (
    [_UP] * 12 + [_sink(_UP)] * 3 + [_UP] * 8 + [_sink(_UP)] * 3
    + [_HAPPY] * 4 + [_sink(_HAPPY)] * 2 + [_air(_HAPPY)] * 3 + [_sink(_HAPPY)] * 2 + [_HAPPY] * 5
)

# Retrying: startled, shakes it off, goes dizzy, tries again
_SHOCK = _face({
    1: "....HHAAAAAAHH....",
    2: "...HAWWAAAAWWAH...",
    3: "...AAWEAAAAEWAA...",
    4: "..PPAAAAMMAAAAPP..",
    5: "...BBBCCMMCCBBB...",
})
_DIZZY = _face({2: "...HAEAEAAEAEAH...", 3: "...AAAEAAAAEAAA...", 4: "..PPAEAEMMEAEAPP.."})
_FOCUS = _face({2: "...HAEEAAAAEEAH...", 3: "...AAAEEAAEEAAA..."})
_RETRY_SEQUENCE = (
    [_SHOCK] * 7
    + [_shift(_SHOCK, d) for d in (-1, -1, 1, 1, -1, 1)]
    + [_shift(_DIZZY, d) for d in (-1, -1, -1, 0, 0, 0, 1, 1, 1, 0, 0, 0)]
    + _BLINK + [_FOCUS] * 8 + [_sink(_FOCUS)] * 3 + [_air(_FOCUS)] * 3 + [_sink(_FOCUS)] * 2
)

# Long wait: yawns, dozes off with a Zzz, wakes up startled and pretends nothing happened
_YAWN = _face({4: "..PPAAAMMMMAAAPP..", 5: "...BBBCMMMMCBBB..."}, _HALF)
_SLEEP_EYES = _BLINK[0]
_Z_SMALL = [(2, 15, "K"), (2, 16, "K"), (3, 15, "K"), (3, 16, "K")]
_Z_BIG = [(0, 15, "Y"), (0, 16, "Y"), (0, 17, "Y"), (1, 16, "Y"), (2, 15, "Y"), (3, 15, "Y"), (3, 16, "Y"), (3, 17, "Y")]
_SNORE = (
    [_SLEEP_EYES] * 6 + [_put(_SLEEP_EYES, _Z_SMALL)] * 5
    + [_put(_sink(_SLEEP_EYES), _Z_BIG)] * 8 + [_sink(_SLEEP_EYES)] * 4
)
_COZY_SEQUENCE = (
    _breathe(14, _HALF) + [_YAWN] * 10 + _breathe(10, _HALF)
    + _SNORE * 2
    + [_SHOCK] * 4 + [_air(_SHOCK)] * 3 + [_sink(_SHOCK)] * 2
    + [_LEFT] * 5 + [_RIGHT] * 5 + [_HAPPY] * 8
)


def _add_sparkles(pose: List[str], frame_idx: int) -> List[str]:
    """Two slow twinkles in the empty corners."""
    rows = [list(r) for r in pose]
    for (row, col, char, offset) in ((0, 1, "Y", 0), (1, 16, "K", 23)):
        if ((frame_idx + offset) % 46) < 14 and rows[row][col] == ".":
            rows[row][col] = char
    return ["".join(r) for r in rows]


# Piko keeps its teal colours in every working state; only the scene around it changes colour.
for _k in ("tool", "synth"):
    _THEME_PALETTES[_k] = _THEME_PALETTES["think"]


def _select_pose_and_palette(frame_idx: int, elapsed: float, mode_kind: str) -> Tuple[List[str], Dict[str, Optional[str]]]:
    # Duration-reactive evolution so long runs (>20s) switch choreography smoothly
    if mode_kind == "tool":
        seq = _COZY_SEQUENCE if elapsed >= 25.0 and (frame_idx // 12) % 3 == 2 else _TOOL_SEQUENCE
        pal_list = _THEME_PALETTES["tool"]
    elif mode_kind == "synth":
        seq = _SYNTH_SEQUENCE
        pal_list = _THEME_PALETTES["synth"]
    elif mode_kind == "retry":
        seq = _RETRY_SEQUENCE
        pal_list = _THEME_PALETTES["tool"]
    elif elapsed >= 20.0:
        seq = _COZY_SEQUENCE
        pal_list = _THEME_PALETTES["cozy"]
    else:
        seq = _THINK_SEQUENCE
        pal_list = _THEME_PALETTES["think"]

    pose = seq[frame_idx % len(seq)]
    # Sparkles would clutter the Zzz and the shaking, so only calm/busy states get them
    if seq is not _COZY_SEQUENCE and seq is not _RETRY_SEQUENCE:
        pose = _add_sparkles(pose, frame_idx)
    pal_tuple = pal_list[(frame_idx // len(seq)) % len(pal_list)]
    hl, up, mid, low, sh, blush, foot, sp_a, sp_b = pal_tuple
    cmap: Dict[str, Optional[str]] = {
        ".": None,
        "H": hl,
        "A": up,
        "B": mid,
        "C": low,
        "S": sh,
        "E": "#0f172a",
        "W": "#ffffff",
        "P": blush,
        "M": "#f43f5e",
        "F": foot,
        "D": "#7dd3fc",
        "Y": sp_a,
        "K": sp_b,
    }
    return pose, cmap


# ---------------------------------------------------------------------------
# Option 1 Renderer: True-Color Half-Block Pixel Art (▀ ▄ █)
# ---------------------------------------------------------------------------

def render_pixel_sprite_text(frame_idx: int, elapsed: float, mode_kind: str) -> Text:
    """Render an 18x8 pixel sprite cleanly as 4 lines of Rich True-Color half-blocks."""
    pose, cmap = _select_pose_and_palette(frame_idx, elapsed, mode_kind)
    return _pose_to_text(pose, cmap)


def _pose_to_text(pose: List[str], cmap: Dict[str, Optional[str]]) -> Text:
    width = len(pose[0])
    out = Text()

    for row_pair in range(0, len(pose), 2):
        top_row = pose[row_pair]
        bot_row = pose[row_pair + 1] if row_pair + 1 < len(pose) else ("." * width)
        for col in range(width):
            tc = cmap.get(top_row[col])
            bc = cmap.get(bot_row[col])
            if tc is None and bc is None:
                out.append(" ")
            elif tc is not None and bc is None:
                out.append("▀", style=tc)
            elif tc is None and bc is not None:
                out.append("▄", style=bc)
            elif tc == bc:
                out.append("█", style=tc)
            else:
                out.append("▀", style=f"{tc} on {bc}")
        if row_pair + 2 < len(pose):
            out.append("\n")
    return out


def render_done_sprite() -> Text:
    """Piko jumping happily with sparkles for the completion card after a turn."""
    _, cmap = _select_pose_and_palette(0, 0.0, "think")
    return _pose_to_text(_POSE_JUMP_HIGH, cmap)


# ---------------------------------------------------------------------------
# Option 2 Encoders: PNG + Kitty / iTerm2 / Sixel Graphics Protocols
# ---------------------------------------------------------------------------

def _hex_to_rgba(hex_c: Optional[str]) -> Tuple[int, int, int, int]:
    if not hex_c:
        return (0, 0, 0, 0)
    h = hex_c.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)


def render_mascot_png_bytes(frame_idx: int, elapsed: float = 0.0, mode_kind: str = "think", scale: int = 4) -> bytes:
    """Pure-Python RGBA PNG encoder for the Piko pixel sprite (used by Kitty / iTerm2 protocols)."""
    pose, cmap = _select_pose_and_palette(frame_idx, elapsed, mode_kind)
    w_src, h_src = len(pose[0]), len(pose)
    w, h = w_src * scale, h_src * scale

    raw_rows = bytearray()
    for py in range(h):
        raw_rows.append(0)  # PNG filter type 0
        src_row = pose[py // scale]
        for px in range(w):
            r, g, b, a = _hex_to_rgba(cmap.get(src_row[px // scale]))
            raw_rows.extend((r, g, b, a))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", w, h, 8, 6, 0, 0, 0)  # 8-bit RGBA
    idat = zlib.compress(bytes(raw_rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def encode_kitty_image(png_bytes: bytes) -> str:
    """Encode PNG bytes using the Kitty Terminal Graphics Protocol."""
    b64 = base64.b64encode(png_bytes).decode("ascii")
    chunks = [b64[i:i + 4096] for i in range(0, len(b64), 4096)]
    seq = []
    for idx, ch in enumerate(chunks):
        more = 1 if idx < len(chunks) - 1 else 0
        if idx == 0:
            seq.append(f"\x1b_Ga=T,f=100,q=2,m={more};{ch}\x1b\\")
        else:
            seq.append(f"\x1b_Gm={more};{ch}\x1b\\")
    return "".join(seq)


def encode_iterm2_image(png_bytes: bytes) -> str:
    """Encode PNG bytes using iTerm2 / WezTerm inline image OSC 1337 sequence."""
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"\x1b]1337;File=inline=1;width=8;height=4;preserveAspectRatio=1:{b64}\x07"


def encode_sixel_image(frame_idx: int, elapsed: float = 0.0, mode_kind: str = "think", scale: int = 3) -> str:
    """Encode the Piko pixel sprite directly as a compact DEC Sixel graphics sequence."""
    pose, cmap = _select_pose_and_palette(frame_idx, elapsed, mode_kind)
    w_src, h_src = len(pose[0]), len(pose)
    w, h = w_src * scale, h_src * scale

    palette_list: List[str] = []
    color_idx: Dict[str, int] = {}
    for row in pose:
        for ch in row:
            hx = cmap.get(ch)
            if hx and hx not in color_idx:
                idx = len(palette_list) + 1
                color_idx[hx] = idx
                palette_list.append(hx)

    parts = ["\x1bPq"]
    for idx, hx in enumerate(palette_list, 1):
        r, g, b, _ = _hex_to_rgba(hx)
        parts.append(f"#{idx};2;{round(r * 100 / 255)};{round(g * 100 / 255)};{round(b * 100 / 255)}")

    for band_y in range(0, h, 6):
        first_in_band = True
        for c_hx, c_id in color_idx.items():
            band_chars = []
            has_any = False
            for x in range(w):
                bits = 0
                for dy in range(6):
                    py = band_y + dy
                    if py < h:
                        px_char = pose[py // scale][x // scale]
                        if cmap.get(px_char) == c_hx:
                            bits |= (1 << dy)
                if bits:
                    has_any = True
                band_chars.append(chr(63 + bits))
            if has_any:
                if not first_in_band:
                    parts.append("$")
                parts.append(f"#{c_id}" + "".join(band_chars))
                first_in_band = False
        parts.append("-")

    parts.append("\x1b\\")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Unified Mascot + Telemetry Widget Builder
# ---------------------------------------------------------------------------

_SPINNERS = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
_PULSE_PALETTE = ["#00ffd7", "#38bdf8", "#818cf8", "#c084fc", "#f472b6", "#fb7185", "#fbbf24"]


def build_piko_renderable(
    frame_idx: int,
    elapsed: float,
    message: str = "Thinking & coordinating...",
    model_name: str = "",
    width: int = 100,
    mode_id: str = "auto",
    protocol_override: Optional[str] = None,
    queued_count: int = 0,
    busy_hint: str = "",
    tool=None,
    workspace: str = "",
    branch: str = "",
    tool_result: str = "",
    root_dir=None,
):
    """Build the unified multi-color Pixel Sprite + live telemetry grid for Rich Live."""
    msg_low = (message or "").lower()
    if "retry" in msg_low:
        mode_kind = "retry"
        badge_text = " RETRYING "
        badge_style = "bold #11111b on #fb7185"
    elif msg_low.startswith("executing") or "tool" in msg_low:
        mode_kind = "tool"
        badge_text = " EXECUTING "
        badge_style = "bold #11111b on #f59e0b"
    elif "synth" in msg_low:
        mode_kind = "synth"
        badge_text = " SYNTHESIZING "
        badge_style = "bold #11111b on #c084fc"
    else:
        mode_kind = "think"
        badge_text = " THINKING "
        badge_style = "bold #11111b on #00ffd7"

    spin = _SPINNERS[frame_idx % len(_SPINNERS)]
    proto = detect_graphics_protocol(protocol_override)

    # Compact 1-line fallback for ultra-narrow panes
    if width < 64:
        t = Text()
        t.append("  ")
        t.append("●", style="bold #00ffd7")
        t.append("◡", style="bold #f472b6")
        t.append("●", style="bold #38bdf8")
        t.append(f" {spin} {message[:26]} ", style="bold #38bdf8")
        t.append(f"({elapsed:.1f}s)", style="dim")
        if queued_count > 0:
            t.append(f" [{queued_count} queued]", style="bold #f59e0b")
        return t

    # Render mascot sprite (True-color pixel sprite always renders cleanly inside Rich Live;
    # native protocol image string can also be accessed via encode_* helpers when invoked directly)
    mascot = render_pixel_sprite_text(frame_idx, elapsed, mode_kind)

    model_short = (model_name.split("/")[-1] if "/" in model_name else model_name) or "nolthira"
    chibi_on = chibi.chibi_selected() and chibi.chibi_fits(width)
    if not chibi_on and scene.fits(width):
        from ..core.modes import get_mode
        spec = get_mode(mode_id)
        # While synthesizing, keep showing what the last tool did
        state = mode_kind
        if mode_kind == "tool" and tool:
            state = scene.tool_kind(tool[0])
        elif mode_kind == "tool":
            state = "think"
        box = head = None
        detail = [("", ""), ("", "")]
        if tool and mode_kind in ("tool", "synth"):
            box, head, detail = scene.describe(
                tool,
                tool_result=tool_result,
                frame_idx=frame_idx,
                workspace_root=root_dir,
            )
        if head is None:
            head = [(f"{spin} ", "#00ffd7"), (message, "bold")]
        meta_parts = [f"◈ {spec.label}", model_short]
        if queued_count > 0:
            meta_parts.append(f"{queued_count} queued")
        meta_parts.append(busy_hint or "Esc / Ctrl+C to interrupt")
        meta = " · ".join(meta_parts)
        return scene.build_frame(
            state, mascot, width, scene.caption_for(state, elapsed), head, detail,
            box=box, workspace=workspace, branch=branch, meta=meta, frame_idx=frame_idx,
        )
    if len(model_short) > 28:
        model_short = model_short[:25] + "..."

    bar_len = 24
    cycle = bar_len * 2 - 2
    pos = frame_idx % cycle
    if pos >= bar_len:
        pos = cycle - pos

    from ..core.modes import get_mode
    mode_spec = get_mode(mode_id)

    info = Text()
    info.append("◈ NOLTHIRA ", style="bold #00ffd7")
    info.append("CHIBI " if chibi.chibi_selected() and chibi.chibi_fits(width) else "PIKO ", style="bold #f472b6")
    info.append(badge_text, style=badge_style)
    info.append(f"  {mode_spec.icon} {mode_spec.label}", style=f"bold {mode_spec.color}")
    info.append(f"  ·  {model_short}\n", style="dim #94a3b8")

    clean_msg = message if len(message) <= 44 else message[:41] + "..."
    info.append(f"{spin} ", style=f"bold {_PULSE_PALETTE[frame_idx % len(_PULSE_PALETTE)]}")
    info.append(f"{clean_msg}\n", style="bold white")

    info.append("[", style="dim #475569")
    for i in range(bar_len):
        dist = abs(i - pos)
        if dist == 0:
            info.append("✦", style="bold #ffffff")
        elif dist <= 2:
            info.append("━", style=f"bold {_PULSE_PALETTE[(i + frame_idx) % len(_PULSE_PALETTE)]}")
        elif dist <= 5:
            info.append("━", style=_PULSE_PALETTE[(i + frame_idx) % len(_PULSE_PALETTE)])
        else:
            info.append("─", style="#334155")
    info.append("]\n", style="dim #475569")

    info.append(f"◷ {elapsed:4.1f}s", style="bold #38bdf8")
    if queued_count > 0:
        info.append(f"  ·  {queued_count} queued", style="bold #f59e0b")
    if proto != "pixel":
        info.append(f" · {proto}", style="dim #a78bfa")
    info.append("  ·  ", style="dim")
    hint_label = busy_hint or "Esc / Ctrl+C to interrupt"
    info.append(hint_label, style="dim #94a3b8")

    size = chibi.chibi_size(width) if chibi.chibi_selected() else None
    if size:
        # Too tall to sit beside the telemetry, so it goes underneath
        state = chibi.chibi_state(mode_kind, elapsed)
        return Group(chibi.render_chibi_text(state, frame_idx % chibi.FRAMES, size), info)

    grid = Table.grid(padding=(0, 2))
    grid.add_column(no_wrap=True)
    grid.add_column(no_wrap=True)
    grid.add_row(mascot, info)
    return grid
