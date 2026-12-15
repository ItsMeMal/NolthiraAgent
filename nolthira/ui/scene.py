"""Framed "night shift" scene: Piko, live code/diff/command preview box, gradient floor, and done card."""

import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rich.cells import cell_len, set_cell_size
from rich.text import Text

from .tui import _redact_activity_text

# Below this many rows the frame cannot sit above the composer without being clipped.
# The reference layout fits a compact 24-row terminal while leaving room for the composer.
MIN_LINES = 22
MIN_WIDTH = 64
_BOX_INNER = 6

_READ = {"read_file", "list_dir", "search_files", "inspect_project", "view_image"}
_EDIT = {"patch_file", "write_file", "append_file"}
_RUN = {"run_command", "process"}

_COLORS = {
    "think": "#818cf8",
    "read": "#38bdf8",
    "edit": "#f59e0b",
    "run": "#f472b6",
    "tool": "#38bdf8",
    "synth": "#c084fc",
    "retry": "#fb7185",
    "done": "#22c55e",
}
_FLOOR_GRADIENTS = {
    "think": ("#00ffd7", "#38bdf8", "#818cf8", "#a78bfa"),
    "read": ("#00ffd7", "#38bdf8", "#60a5fa", "#818cf8"),
    "edit": ("#f59e0b", "#fbbf24", "#fb923c", "#f59e0b"),
    "run": ("#f472b6", "#e879f9", "#c084fc", "#f472b6"),
    "tool": ("#00ffd7", "#38bdf8", "#818cf8", "#a78bfa"),
    "synth": ("#a78bfa", "#c084fc", "#e879f9", "#38bdf8"),
    "retry": ("#fb7185", "#f43f5e", "#f59e0b", "#fb7185"),
    "done": ("#22c55e", "#10b981", "#34d399", "#22c55e"),
}
_CAPTIONS = {
    "think": "Piko lagi mikir...",
    "read": "Piko lagi baca file...",
    "edit": "Piko lagi ngedit...",
    "run": "Piko lagi jalanin command...",
    "tool": "Piko lagi pakai tool...",
    "synth": "Piko lagi nyusun langkah berikutnya...",
    "retry": "Piko nyoba konek lagi...",
}
_SPINNERS = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

# Border / prompt gradients (A -> B -> A so the loop closes seamlessly) and travelling comet lights.
_GRAD = {
    "think": ("#818cf8", "#22d3ee"), "read": ("#38bdf8", "#34d399"),
    "edit": ("#f59e0b", "#f472b6"), "run": ("#f472b6", "#a78bfa"),
    "tool": ("#38bdf8", "#c084fc"), "synth": ("#c084fc", "#38bdf8"),
    "retry": ("#fb7185", "#f59e0b"), "done": ("#22c55e", "#22d3ee"),
}
_COMET = 22
_KEYWORDS = {
    "def", "class", "return", "if", "else", "elif", "for", "while", "import", "from", "as", "in", "not",
    "and", "or", "is", "None", "True", "False", "try", "except", "with", "raise", "pass", "lambda",
    "const", "let", "var", "function", "async", "await", "yield", "assert",
}
_TOKEN_RE = re.compile(r"""("[^"]*"|'[^']*')|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_]*)|(\s+)|(.)""")

# Last scene state drawn; the composer reads it so the input box matches the scene colours.
last_state = "think"


def _mix(a: str, b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
    br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    return "#%02x%02x%02x" % (round(ar + (br - ar) * t), round(ag + (bg - ag) * t), round(ab + (bb - ab) * t))


def _grad(state: str, t: float) -> str:
    a, b = _GRAD.get(state, _GRAD["think"])
    t = t % 1.0 if t > 1.0 else max(0.0, t)
    return _mix(a, b, 1 - abs(2 * t - 1))


def _highlight(value: str, width: int) -> Text:
    """Tiny syntax colouring for code lines shown in the side box."""
    out = Text()
    for m in _TOKEN_RE.finditer(_clip(value, width)):
        string, num, word, space, other = m.groups()
        if string:
            out.append(string, style="#86efac")
        elif num:
            out.append(num, style="#fb923c")
        elif word:
            if word in _KEYWORDS:
                out.append(word, style="#c084fc bold")
            else:
                out.append(word, style="#fde68a" if word[0].isupper() else "#7dd3fc")
        elif space:
            out.append(space)
        else:
            out.append(other, style="#94a3b8")
    return out


def _typed(text: str, frame_idx: int) -> str:
    """Typewriter reveal for freshly written lines (loops every 40 frames, with a blinking cursor)."""
    n = (frame_idx % 40) * 2
    if n >= len(text):
        return text
    return text[:n] + ("▌" if (frame_idx // 2) % 2 == 0 else " ")

# Deterministic starfield & subtle code particles expressed as fractions of scene width.
# Particles drift subtly with frame_idx without entering Piko or the preview box.
_STAR_FIELD = (
    (0, 0.025, "·", "#e5e7eb"), (0, 0.055, "✦", "#e5e7eb"),
    (0, 0.140, "■", "#fbbf24"), (0, 0.265, "✦", "#f472b6"),
    (0, 0.520, "✦", "#00ffd7"), (0, 0.760, "1", "#38bdf8"),
    (0, 0.940, "·", "#e5e7eb"),
    (1, 0.070, "·", "#64748b"), (1, 0.205, "•", "#818cf8"),
    (1, 0.470, "·", "#64748b"), (1, 0.740, "{", "#a78bfa"),
    (1, 0.960, ";", "#f472b6"),
    (2, 0.120, "·", "#64748b"), (2, 0.340, "✦", "#00ffd7"),
    (2, 0.640, "·", "#64748b"), (2, 0.810, "✦", "#fbbf24"),
    (2, 0.910, "}", "#fb923c"),
    (3, 0.040, "✦", "#e5e7eb"), (3, 0.230, "·", "#64748b"),
    (3, 0.530, ">", "#fbbf24"), (3, 0.880, "·", "#e5e7eb"),
    (4, 0.100, "·", "#64748b"), (4, 0.330, "✦", "#a78bfa"),
    (4, 0.720, "·", "#64748b"), (4, 0.950, ";", "#f472b6"),
)
_PIKO_COL = 18
_BOX_COL = 46


def terminal_lines() -> int:
    return shutil.get_terminal_size((80, 24)).lines


def fits(width: int) -> bool:
    return width >= MIN_WIDTH and terminal_lines() >= MIN_LINES


def chibi_on(width: int) -> bool:
    from . import chibi
    return chibi.chibi_selected() and chibi.chibi_fits(width)


def tool_kind(name: str) -> str:
    name = (name or "").lower()
    if name in _READ:
        return "read"
    if name in _EDIT:
        return "edit"
    if name in _RUN:
        return "run"
    return "tool"


def action_label(name: str) -> str:
    """Short Indonesian category label for the done-card checklist."""
    kind = tool_kind(name)
    if kind == "read":
        return "baca"
    if kind == "edit":
        return "edit"
    if kind == "run":
        return "command"
    return "tool"


def _clean(value: Any) -> str:
    """One safe terminal line: secrets redacted, control characters removed."""
    text = _redact_activity_text(value).expandtabs(4)
    return "".join(ch if ch.isprintable() else " " for ch in text).rstrip()


def _lines(value: Any) -> List[str]:
    return [_clean(line) for line in str(value or "").splitlines() if line.strip()]


def _clip(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    if width == 1:
        return "…"
    return set_cell_size(text, width - 1) + "…"


def _read_preview_lines(path: str, start_line: int = 1, workspace_root: Optional[Path] = None, limit: int = 12) -> List[str]:
    """Read a small, secret-redacted snippet of a local workspace file for the live read box."""
    if not path:
        return []
    try:
        cand = Path(path.strip().lstrip("/\\")) if not Path(path).is_absolute() else Path(path)
        if not cand.is_absolute():
            cand = (workspace_root or Path.cwd()) / cand
        if not cand.is_file() or cand.stat().st_size > 256_000:
            return []
        raw_lines = cand.read_text(encoding="utf-8", errors="replace").splitlines()
        idx = max(0, int(start_line or 1) - 1)
        return [_clean(ln) for ln in raw_lines[idx: idx + limit] if ln.strip()]
    except Exception:
        return []


def describe(
    tool: Optional[Tuple[str, Dict[str, Any]]],
    tool_result: str = "",
    frame_idx: int = 0,
    workspace_root: Optional[Path] = None,
):
    """Return (side box rows, headline segments, two detail lines) for a tool call."""
    name, args = tool or ("", {})
    args = args if isinstance(args, dict) else {}
    kind = tool_kind(name)
    color = _COLORS[kind]
    path = _clean(args.get("path") or "")
    short = path.replace("\\", "/").rstrip("/").split("/")[-1] or name
    res_lines = _lines(tool_result)
    spin = _SPINNERS[frame_idx % len(_SPINNERS)]

    if name == "patch_file":
        old, new = _lines(args.get("target")), _lines(args.get("replacement"))
        box = [
            (short, "#e5e7eb bold"),
            ("- " + (old[0].strip() if old else ""), "#f87171"),
            (_typed("+ " + (new[0].strip() if new else ""), frame_idx), "#22c55e"),
        ]
        head = [("▶ Edit ", color), (path, "bold"), (f"  +{len(new)}", "#22c55e"), (f" -{len(old)}", "#f87171")]
        detail = [
            ("- " + old[0].strip() if old else "", "#f87171"),
            ("+ " + new[0].strip() if new else "", "#22c55e"),
        ]
    elif kind == "edit":
        new = _lines(args.get("content"))
        verb = "Write" if name == "write_file" else "Append"
        scroll = (frame_idx // 3) % max(1, len(new) - 1) if len(new) > 2 else 0
        vis = new[scroll: scroll + 2]
        box = [(short, "#e5e7eb bold")] + [
            (_typed("+ " + line.strip(), frame_idx) if i == len(vis) - 1 else "+ " + line.strip(), "#22c55e")
            for i, line in enumerate(vis)
        ]
        head = [(f"▶ {verb} ", color), (path, "bold"), (f"  +{len(new)}", "#22c55e")]
        detail = [("+ " + line.strip(), "#22c55e") for line in new[:2]]
    elif kind == "read":
        target = path or _clean(args.get("query") or args.get("pattern") or ".")
        snippet = res_lines if res_lines else _read_preview_lines(
            path,
            int(args.get("start_line") or 1) if str(args.get("start_line") or "").isdigit() else 1,
            workspace_root=workspace_root,
        )
        if snippet:
            scroll = (frame_idx // 3) % max(1, len(snippet) - 1) if len(snippet) > 2 else 0
            vis = snippet[scroll: scroll + 2]
            box = [(short, "#e5e7eb bold")] + [(("code", "  " + ln.strip()), "") for ln in vis]
            detail = [("└ " + ln.strip(), "#94a3b8") for ln in snippet[:2]]
        else:
            box = [(short, "#e5e7eb bold"), ("━━━━━━━━━━━━━━", "#64748b"), ("━━━━━━━━━", color)]
            detail = []
            if name == "read_file" and args.get("start_line"):
                detail = [(f"└ baris {_clean(args.get('start_line'))}", "#64748b")]
        line_hint = f" (baris {len(snippet)})" if snippet else ""
        head = [(f"▶ {'Read' if name == 'read_file' else name} ", color), (target, "bold"), (line_hint, "#64748b")]
    elif kind == "run":
        command = _clean(args.get("command") or args.get("action") or name)
        res_lines = [re.sub(r"\s{2,}", " ", ln).strip() for ln in res_lines]  # pytest pads its progress line
        if res_lines:
            last_out = res_lines[-1]
            dots_line = res_lines[0] if len(res_lines) > 1 else "........ [100%]"
            box = [("$ " + command, "#e5e7eb"), (dots_line, "#22c55e"), (last_out, "#22c55e bold")]
            detail = [("└ " + ln, "#22c55e" if ("pass" in ln.lower() or "ok" in ln.lower()) else "#cbd5e1") for ln in res_lines[-2:]]
        else:
            dots = "." * (4 + (frame_idx % 9))
            box = [("$ " + command, "#e5e7eb"), (dots, "#22c55e"), (f"{spin} running", color)]
            detail = [(f"└ {spin} running...", "#94a3b8")]
        head = [("▶ Run ", color), (command, "bold")]
    else:
        summary = next((_clean(v) for k, v in args.items() if k in ("query", "url", "goal", "task", "prompt")), "")
        if res_lines:
            box = [(name, "#e5e7eb bold"), (summary or res_lines[0], "#cbd5e1"), (res_lines[-1], color)]
            detail = [("└ " + res_lines[0], "#94a3b8")]
        else:
            box = [(name, "#e5e7eb bold"), (summary or "working...", "#94a3b8"), (f"{spin} active", color)]
            detail = [("└ " + summary, "#64748b")] if summary else []
        head = [("▶ ", color), (name, "bold")]
    return box, head, (detail + [("", ""), ("", "")])[:2]


def idle_box(frame_idx: int = 0):
    """Small terminal prop shown while Piko is thinking without an active tool call."""
    cursor = "▌" if (frame_idx // 3) % 2 == 0 else " "
    return [("", ""), (f">_ {cursor}", "#38bdf8 bold"), ("", "")]


def _box(rows, color: str, box_inner: int = _BOX_INNER) -> List[Text]:
    w = max(_BOX_INNER, int(box_inner))
    inner_text_w = max(2, w - 2)
    out = [Text("┌" + "─" * w + "┐", style=color)]
    for value, style in (rows + [("", "")] * 3)[:3]:
        line = Text("│ ", style=color)
        if isinstance(value, tuple) and value and value[0] == "code":
            code = _highlight(value[1], inner_text_w)
            code.pad_right(max(0, inner_text_w - code.cell_len))
            line.append_text(code)
        else:
            line.append(set_cell_size(_clip(value, inner_text_w), inner_text_w), style=style or None)
        line.append(" │", style=color)
        out.append(line)
    out.append(Text("└" + "─" * w + "┘", style=color))
    return out


def _sky_row(row: int, upto: int, used: int, width: int, frame_idx: int = 0) -> Text:
    """Render one segment of a width-relative starfield without entering occupied regions."""
    out, col = Text(), used
    if upto <= used:
        return out
    drift = (frame_idx // 4) % 16 if frame_idx else 0
    for idx_s, (star_row, fraction, glyph, color) in enumerate(_STAR_FIELD):
        if star_row != row:
            continue
        shifted = fraction
        if drift and width > 20:
            step = ((drift + idx_s * 3) % 7 - 3) * 0.006
            shifted = min(0.985, max(0.015, fraction + step))
        star_col = max(0, min(width - 1, round((width - 1) * shifted)))
        star_width = cell_len(glyph)
        if col <= star_col and star_col + star_width <= upto:
            out.append(" " * (star_col - col))
            out.append(glyph, style=color)
            col = star_col + star_width
    out.append(" " * max(0, upto - col))
    return out


def _thought_gap_row(row: int, gap: int, frame_idx: int) -> Text:
    """Draw trailing thought-bubble dots between Piko and the side prop on rows 1-2."""
    if gap < 6:
        return Text(" " * max(0, gap))
    dot_pulse = "#a78bfa" if (frame_idx // 2) % 2 == 0 else "#38bdf8"
    out = Text()
    if row == 1:
        pad = gap - 3
        out.append(" " * max(0, pad))
        out.append("✦", style="#f472b6")
        out.append("  ")
        return out
    if row == 2:
        left = max(1, gap // 3)
        mid = max(1, gap - left - 2)
        out.append(" " * left)
        out.append("•", style=dot_pulse)
        out.append(" " * mid)
        out.append(" ", style=dot_pulse)
        return out
    return Text(" " * gap)


def _gradient_floor(state: str, inner: int, frame_idx: int = 0, animate: bool = False) -> Text:
    """Render a smooth horizontal gradient stage line with a light that sweeps across it."""
    stops = _FLOOR_GRADIENTS.get(state, _FLOOR_GRADIENTS["think"])
    if inner <= 0:
        return Text()
    out = Text()
    n_seg = len(stops) - 1
    for k in range(inner):
        f = (k / max(1, inner - 1)) * n_seg
        i = min(n_seg - 1, int(f))
        shade = _mix(stops[i], stops[i + 1], f - i)
        if animate:
            near = abs(k - (frame_idx * 3) % (inner + 10) + 5)
            if near < 7:
                shade = _mix(shade, "#ffffff", 0.7 * (1 - near / 7))
        out.append("━", style=shade)
    return out


def build_frame(
    state: str,
    sprite: Text,
    width: int,
    caption: str,
    head,
    detail,
    box=None,
    workspace: str = "",
    branch: str = "",
    meta: str = "",
    frame_idx: int = 0,
    animate: bool = True,
) -> Text:
    """Assemble the framed scene. Height is fixed per state so the composer never jumps."""
    global last_state
    last_state = state
    color = _COLORS.get(state, _COLORS["think"])
    total = max(MIN_WIDTH - 2, width - 2)
    inner = total - 4
    rows_n = 13
    perimeter = 2 * (total - 1) + 2 * (rows_n - 1)
    out = Text(no_wrap=True, overflow="crop")

    def border(pos: int) -> str:
        """Gradient border colour at a perimeter position, with two comets circling when animated."""
        shade = _grad(state, pos / perimeter)
        if not animate:
            return shade
        best = None
        for head_pos in ((frame_idx * 4) % perimeter, (frame_idx * 4 + perimeter // 2) % perimeter):
            d = (head_pos - pos) % perimeter
            if d < _COMET and (best is None or d < best):
                best = d
        if best is None:
            return _mix(shade, "#0c0c0c", 0.25)
        return _mix(shade, "#ffffff", 0.95 if best == 0 else 0.6 * (1 - best / _COMET))

    def left_pos(y: int) -> int:
        return 2 * (total - 1) + (rows_n - 1) + (rows_n - 1 - y)

    def right_pos(y: int) -> int:
        return (total - 1) + y

    # --- top edge (pos = x) with shimmering title ---
    title = " ✦ nolthira "
    place = _clip(workspace, 30)
    right = (f" {place} " if place else "") + (f"({_clip(branch, 20)}) " if branch else "")
    x = 0
    out.append("╭", style=border(x)); x += 1
    out.append("─", style=border(x)); x += 1
    for i, ch in enumerate(title):
        t_style = "bold #00ffd7"
        if animate and abs(i - (frame_idx % (len(title) + 10)) + 3) < 4:
            t_style = "bold " + _mix("#00ffd7", "#ffffff", 0.85)
        out.append(ch, style=t_style)
        x += 1
    for _ in range(max(0, total - 4 - cell_len(title) - cell_len(right))):
        out.append("─", style=border(x)); x += 1
    if place:
        out.append(f" {place} ", style="#e5e7eb")
        x += cell_len(place) + 2
    if branch:
        out.append(f"({_clip(branch, 20)}) ", style="#f472b6")
        x += cell_len(_clip(branch, 20)) + 3
    out.append("─", style=border(total - 2))
    out.append("╮\n", style=border(total - 1))

    row_y = [0]

    def row(content: Text):
        row_y[0] += 1
        y = row_y[0]
        content.truncate(inner, overflow="ellipsis", pad=True)
        out.append("│", style=border(left_pos(y)))
        out.append(" ")
        out.append_text(content)
        out.append(" ")
        out.append("│\n", style=border(right_pos(y)))

    # Expand side preview box when showing real tool content and terminal width allows
    is_expanded = box is not None and inner >= 78
    box_inner = min(44, max(24, inner - 56)) if is_expanded else _BOX_INNER
    box_total_w = box_inner + 2
    box_col = min(_BOX_COL, max(_PIKO_COL + 24, inner - box_total_w - 6)) if is_expanded else _BOX_COL

    pixels = sprite.split("\n")
    box_lines = _box(box or idle_box(frame_idx), color, box_inner=box_inner)
    for i in range(5):
        line = Text()
        line.append_text(_sky_row(i, _PIKO_COL, 0, inner, frame_idx=frame_idx))
        if 1 <= i <= len(pixels):
            piko = pixels[i - 1].copy()
            piko.truncate(18, pad=True)
            line.append_text(piko)
        else:
            line.append(" " * 18)

        gap = box_col - (_PIKO_COL + 18)
        if not is_expanded and state == "think" and i in (1, 2):
            line.append_text(_thought_gap_row(i, gap, frame_idx))
        else:
            line.append_text(_sky_row(i, box_col, _PIKO_COL + 18, inner, frame_idx=frame_idx))

        line.append_text(box_lines[i])
        line.append_text(_sky_row(i, inner, box_col + box_total_w + 2, inner, frame_idx=frame_idx))
        row(line)

    row(_gradient_floor(state, inner, frame_idx, animate))

    # Caption: "Piko" and the seconds take the state colours, the words stay neutral.
    label = Text()
    if state == "done":
        label.append(caption, style="bold #22c55e")
    else:
        words = caption.split(" ")
        for n, word in enumerate(words):
            sep = " " if n else ""
            if n == 0 and word == "Piko":
                label.append(sep + word, style="bold " + _grad(state, 0))
            elif n == len(words) - 1 and word.endswith("s") and word[:-1].replace(".", "").isdigit():
                label.append(sep + word, style="bold " + _grad(state, 0.5))
            else:
                label.append(sep + word, style="#e5e7eb")
    label.truncate(inner, overflow="ellipsis")
    label.pad_left(max(0, (inner - label.cell_len) // 2))
    row(label)

    row_y[0] += 1
    y = row_y[0]
    out.append("├", style=border(left_pos(y)))
    out.append("─" * (total - 2), style="#334155")
    out.append("┤\n", style=border(right_pos(y)))
    heading = Text()
    for value, style in head:
        heading.append(value, style=style or None)
    row(heading)
    for value, style in detail:
        row(Text("  " + value if value and not value.startswith("└") else value, style=style or ""))

    out.append("╰", style=border(2 * (total - 1) + rows_n - 1))
    for x in range(1, total - 1):
        out.append("─", style=border((total - 1) + (rows_n - 1) + (total - 1 - x)))
    out.append("╯", style=border((total - 1) + (rows_n - 1)))
    if meta:
        out.append("\n " + _clip(meta, total - 1), style="#64748b")
    return out


def caption_for(state: str, elapsed: float) -> str:
    return f"{_CAPTIONS.get(state, _CAPTIONS['think'])} {elapsed:.1f}s"
