"""Framed "night shift" scene: Piko, what the current tool is doing, and a done card."""

import shutil
from typing import Any, Dict, List, Optional, Tuple

from rich.cells import cell_len, set_cell_size
from rich.text import Text

from .tui import _redact_activity_text

# Below this many rows the frame cannot sit above the composer without being clipped
MIN_LINES = 28
MIN_WIDTH = 64
_MAX_WIDTH = 84
_BOX_INNER = 22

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
_CAPTIONS = {
    "think": "Piko lagi mikir...",
    "read": "Piko lagi baca file...",
    "edit": "Piko lagi ngedit...",
    "run": "Piko lagi jalanin command...",
    "tool": "Piko lagi pakai tool...",
    "synth": "Piko lagi nyusun langkah berikutnya...",
    "retry": "Piko nyoba konek lagi...",
}
# (row, column, glyph, colour) inside the scene, clear of Piko and the box
_STARS = ((0, 1, "✦", "#f59e0b"), (0, 24, "·", "#e5e7eb"), (1, 9, "·", "#e5e7eb"), (2, 4, "·", "#64748b"), (3, 13, "·", "#64748b"))
_PIKO_COL = 18
_BOX_COL = 42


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


def _clean(value: Any) -> str:
    """One safe terminal line: secrets redacted, control characters removed."""
    text = _redact_activity_text(value).expandtabs(4)
    return "".join(ch if ch.isprintable() else " " for ch in text).rstrip()


def _lines(value: Any) -> List[str]:
    return [_clean(line) for line in str(value or "").splitlines() if line.strip()]


def _clip(text: str, width: int) -> str:
    if cell_len(text) <= width:
        return text
    return set_cell_size(text, max(0, width - 1)) + "…"


def describe(tool: Optional[Tuple[str, Dict[str, Any]]]):
    """Return (side box rows, headline segments, two detail lines) for a tool call."""
    name, args = tool or ("", {})
    args = args if isinstance(args, dict) else {}
    kind = tool_kind(name)
    color = _COLORS[kind]
    path = _clean(args.get("path") or "")
    short = path.replace("\\", "/").rstrip("/").split("/")[-1] or name

    if name == "patch_file":
        old, new = _lines(args.get("target")), _lines(args.get("replacement"))
        box = [(short, "#e5e7eb"), ("- " + (old[0].strip() if old else ""), "#f87171"), ("+ " + (new[0].strip() if new else ""), "#22c55e")]
        head = [("▸ Edit ", color), (path, "bold"), (f"  +{len(new)}", "#22c55e"), (f" -{len(old)}", "#f87171")]
        detail = [("- " + old[0].strip() if old else "", "#f87171"), ("+ " + new[0].strip() if new else "", "#22c55e")]
    elif kind == "edit":
        new = _lines(args.get("content"))
        verb = "Write" if name == "write_file" else "Append"
        box = [(short, "#e5e7eb")] + [("+ " + line.strip(), "#22c55e") for line in new[:2]]
        head = [(f"▸ {verb} ", color), (path, "bold"), (f"  +{len(new)}", "#22c55e")]
        detail = [("+ " + line, "#22c55e") for line in new[:2]]
    elif kind == "read":
        target = path or _clean(args.get("query") or args.get("pattern") or ".")
        box = [(short, "#e5e7eb"), ("━━━━━━━━━━━━━━", "#64748b"), ("━━━━━━━━━", color)]
        head = [(f"▸ {'Read' if name == 'read_file' else name} ", color), (target, "bold")]
        detail = []
        if name == "read_file" and args.get("start_line"):
            detail = [(f"└ mulai baris {_clean(args.get('start_line'))}", "#64748b")]
    elif kind == "run":
        command = _clean(args.get("command") or args.get("action") or name)
        box = [("$ " + command, "#e5e7eb"), ("........", "#22c55e"), ("▌", "#e5e7eb")]
        head = [("▸ Run ", color), (command, "bold")]
        detail = []
    else:
        summary = next((_clean(v) for k, v in args.items() if k in ("query", "url", "goal", "task", "prompt")), "")
        box = [(name, "#e5e7eb"), (summary, "#64748b"), ("...", color)]
        head = [("▸ ", color), (name, "bold")]
        detail = [("└ " + summary, "#64748b")] if summary else []
    return box, head, (detail + [("", ""), ("", "")])[:2]


def idle_box():
    """Piko's little terminal, shown while no tool has anything to display."""
    return [("", ""), (">_ ▌", "#38bdf8"), ("", "")]


def _box(rows, color: str) -> List[Text]:
    out = [Text("┌" + "─" * _BOX_INNER + "┐", style=color)]
    for value, style in (rows + [("", "")] * 3)[:3]:
        line = Text("│ ", style=color)
        line.append(set_cell_size(_clip(value, _BOX_INNER - 2), _BOX_INNER - 2), style=style or None)
        line.append(" │", style=color)
        out.append(line)
    out.append(Text("└" + "─" * _BOX_INNER + "┘", style=color))
    return out


def _sky_row(row: int, upto: int, used: int) -> Text:
    """Blank sky from column `used` to `upto`, with this row's stars."""
    out, col = Text(), used
    for star_row, star_col, glyph, color in _STARS:
        if star_row == row and col <= star_col < upto:
            out.append(" " * (star_col - col))
            out.append(glyph, style=color)
            col = star_col + 1
    out.append(" " * max(0, upto - col))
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
) -> Text:
    """Assemble the framed scene. Height is fixed per state so the composer never jumps."""
    color = _COLORS.get(state, _COLORS["think"])
    total = max(MIN_WIDTH - 2, min(width - 2, _MAX_WIDTH))
    inner = total - 4
    out = Text(no_wrap=True, overflow="crop")

    title = " ◈ nolthira "
    place = _clip(workspace, 30)
    right = (f" {place} " if place else "") + (f"({_clip(branch, 20)}) " if branch else "")
    out.append("╭─", style=color)
    out.append(title, style="bold #00ffd7")
    out.append("─" * max(0, total - 4 - cell_len(title) - cell_len(right)), style=color)
    if place:
        out.append(f" {place} ", style="#e5e7eb")
    if branch:
        out.append(f"({_clip(branch, 20)}) ", style="#f472b6")
    out.append("─╮\n", style=color)

    def row(content: Text):
        content.truncate(inner, overflow="ellipsis", pad=True)
        out.append("│ ", style=color)
        out.append_text(content)
        out.append(" │\n", style=color)

    pixels = sprite.split("\n")
    box_lines = _box(box, color) if box else []
    for i in range(5):
        line = Text()
        line.append_text(_sky_row(i, _PIKO_COL, 0))
        if 1 <= i <= len(pixels):
            piko = pixels[i - 1].copy()
            piko.truncate(18, pad=True)
            line.append_text(piko)
        else:
            line.append(" " * 18)
        if box_lines:
            line.append_text(_sky_row(i, _BOX_COL, _PIKO_COL + 18))
            line.append_text(box_lines[i])
        row(line)
    row(Text("━" * inner, style=color))

    label = Text(caption, style="#22c55e" if state == "done" else "#e5e7eb")
    label.truncate(inner, overflow="ellipsis")
    label.pad_left(max(0, (inner - label.cell_len) // 2))
    row(label)

    out.append("├", style=color)
    out.append("─" * (total - 2), style="#334155")
    out.append("┤\n", style=color)
    heading = Text()
    for value, style in head:
        heading.append(value, style=style or None)
    row(heading)
    for value, style in detail:
        row(Text("  " + value if value and not value.startswith("└") else value, style=style or ""))
    out.append("╰" + "─" * (total - 2) + "╯", style=color)
    if meta:
        out.append("\n " + _clip(meta, total - 1), style="#64748b")
    return out


def caption_for(state: str, elapsed: float) -> str:
    return f"{_CAPTIONS.get(state, _CAPTIONS['think'])} {elapsed:.1f}s"
