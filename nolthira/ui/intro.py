"""Animated framed intro: border draw-on, Piko reveal, logo wipe, boot checklist."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import List, Optional

from rich.console import Console
from rich.live import Live
from rich.text import Text

from . import scene
from .mascot import render_pixel_sprite_text

_SPIN = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
_STAR_SLOTS = [
    (0, .03, "✦", "#e5e7eb"), (0, .12, "·", "#64748b"), (0, .56, "✦", "#f472b6"), (0, .88, "·", "#e5e7eb"),
    (1, .07, "·", "#64748b"), (1, .71, "✦", "#00ffd7"), (1, .95, "✦", "#fbbf24"),
    (2, .02, "✦", "#a78bfa"), (2, .50, "·", "#64748b"), (2, .93, "·", "#e5e7eb"),
    (3, .10, "·", "#64748b"), (3, .78, "✦", "#f472b6"), (3, .97, "·", "#e5e7eb"),
    (4, .04, "·", "#64748b"), (4, .60, "✦", "#00ffd7"), (4, .86, "·", "#e5e7eb"),
    (5, .06, "✦", "#fbbf24"), (5, .55, "·", "#64748b"), (5, .90, "✦", "#a78bfa"),
]
_DIM = "#111827"
_PIKO_COL = 26          # logo starts at this column (inside the frame)
_STEP_NAME_W = 30
DURATION = 3.5
FRAME_DT = 0.05
SETTLE_AT = 3.0
LOGO_ROWS = 6
BODY_ROWS = LOGO_ROWS + 1 + 4 + 1   # logo, floor, 4 boot rows, progress
TOTAL_ROWS = BODY_ROWS + 1 + 3 + 2  # + divider + footer + top/bottom border


def _ease(x: float) -> float:
    return 1 - (1 - max(0.0, min(1.0, x))) ** 3


def _git_branch(root: Path) -> str:
    try:
        cur = root.resolve()
        for parent in [cur, *cur.parents]:
            head = parent / ".git" / "HEAD"
            if head.exists():
                txt = head.read_text(encoding="utf-8", errors="ignore").strip()
                return txt.split("/")[-1] if txt.startswith("ref: ") else txt[:7]
    except Exception:
        pass
    return ""


def min_width(logo: List[str], tag_width: int = 40) -> int:
    """Smallest terminal width the framed intro needs (tag_width=0: compact layout without the side tagline)."""
    return _PIKO_COL + max(len(r) for r in logo) + 3 + tag_width + 4 + 2


def is_compact(logo: List[str], total: int) -> bool:
    """True when the frame is too narrow for the side tagline (mode/provider move into the title bar)."""
    return total + 2 < min_width(logo)


def build_intro_frame(t: float, frame: int, *, logo: List[str], gradient: List[str], total: int,
                      model: str, session: str, provider: str, skills: int, tools: int,
                      mode_icon: str, mode_label: str, cwd: str, header_right: str) -> Text:
    inner = total - 4
    lw = max(len(r) for r in logo)
    steps = [
        ("SQLite Memory Engine (FTS5)", "Persistent cross-session memory online"),
        ("Dynamic Skills Engine", f"{skills} learned procedure(s) ready"),
        ("Multi-Agent Orchestrator", f"{tools} autonomous tools online · subagents ready"),
        ("Router Gateway", f"Connected: {provider}"),
    ]
    rows_n = TOTAL_ROWS
    perim = 2 * (total - 1) + 2 * (rows_n - 1)
    settled = t >= SETTLE_AT
    draw = _ease(t / 0.6) * perim

    def edge(pos: float) -> str:
        sh = scene._grad("think", pos / perim)
        if pos > draw:
            return _DIM
        if settled:
            return sh
        heads = [draw] if t < 0.6 else [(frame * 5) % perim, (frame * 5 + perim // 2) % perim]
        best = None
        for hp in heads:
            d = (hp - pos) % perim
            if d < scene._COMET and (best is None or d < best):
                best = d
        if best is None:
            return scene._mix(sh, "#0c0c0c", 0.25)
        return scene._mix(sh, "#ffffff", 0.95 if best == 0 else 0.6 * (1 - best / scene._COMET))

    left = lambda y: 2 * (total - 1) + (rows_n - 1) + (rows_n - 1 - y)
    right = lambda y: (total - 1) + y
    out = Text(no_wrap=True, overflow="crop")

    # top border + title
    compact = is_compact(logo, total)
    title = f" ✦ Nolthira · {mode_icon} {mode_label} " if compact else " ✦ Nolthira "
    out.append("╭", style=edge(0)); out.append("─", style=edge(1)); x = 2
    for i, ch in enumerate(title):
        sty = "bold #00ffd7"
        if t >= 0.3 and not settled and abs(i - int(frame * 0.8) % (len(title) + 10) + 3) < 4:
            sty = "bold " + scene._mix("#00ffd7", "#ffffff", .85)
        out.append(ch, style=sty if t >= 0.2 else _DIM); x += 1
    for _ in range(max(0, total - 4 - len(title) - len(header_right))):
        out.append("─", style=edge(x)); x += 1
    out.append(header_right, style="#64748b" if t >= 1.5 else _DIM)
    out.append("─", style=edge(total - 2)); out.append("╮\n", style=edge(total - 1))

    yc = [0]

    def row(c: Text) -> None:
        yc[0] += 1
        c.truncate(inner, overflow="ellipsis", pad=True)
        out.append("│", style=edge(left(yc[0]))); out.append(" ")
        out.append_text(c); out.append(" ")
        out.append("│\n", style=edge(right(yc[0])))

    # logo area
    piko_prog = _ease((t - 0.3) / 0.4)
    sprite = render_pixel_sprite_text(frame, t, "think").split("\n")
    wipe = _ease((t - 0.5) / 0.7) * (lw + 8)
    tag = ["Nolthira Agent Orchestrator", "Autonomous Multi-Agent Engine", f"{mode_icon} {mode_label}  ·  {provider}"]
    tag_prog = max(0.0, (t - 1.0) / 0.5)

    def sky(r: int, upto: int, col: int) -> Text:
        s = Text()
        for (sr, fr, gl, cl) in _STAR_SLOTS:
            if sr != r:
                continue
            sc = int((inner - 1) * fr)
            if col <= sc < upto and (frame + sc) % 17 < 12:
                s.append(" " * (sc - col)); s.append(gl, style=cl if t > 0.1 else _DIM); col = sc + 1
        s.append(" " * max(0, upto - col))
        return s

    for r in range(LOGO_ROWS):
        line = Text(" " * 2)
        if 1 <= r <= 4 and (4 - (r - 1)) <= int(round(piko_prog * 4)):
            pk = sprite[r - 1].copy(); pk.truncate(18, pad=True); line.append_text(pk)
        else:
            line.append(" " * 18)
        line.append(" " * (_PIKO_COL - 20))
        lg = logo[r].ljust(lw)
        base = gradient[min(r, len(gradient) - 1)]
        for ci, ch in enumerate(lg):
            if ci > wipe:
                line.append(" "); continue
            d = abs(ci - wipe)
            if t < 1.3 and d < 3:
                line.append(ch, style="bold #ffffff")
            elif t < 1.3 and d < 7:
                line.append(ch, style="bold " + scene._mix(base, "#ffffff", .5))
            else:
                near = abs(ci - ((frame * 3) % (lw + 30)) + 10)
                sty = scene._mix(base, "#ffffff", .75 * (1 - near / 7)) if (t >= 1.3 and not settled and near < 7) else base
                line.append(ch, style="bold " + sty)
        line.append("   ")
        if r in (1, 2, 4) and not compact:
            idx = {1: 0, 2: 1, 4: 2}[r]
            txt = tag[idx]
            k = int(len(txt) * min(1, max(0, tag_prog - (0.0 if r == 1 else .25 if r == 2 else .5)) * 1.6))
            line.append(txt[:k], style={1: "bold #38bdf8", 2: "#94a3b8", 4: "bold #22c55e"}[r])
            if k < len(txt) and tag_prog > 0:
                line.append("▌", style="#00ffd7")
        rem = inner - line.cell_len
        if rem > 0:
            line.append_text(sky(r, line.cell_len + rem, line.cell_len))
        row(line)

    # gradient floor
    fl = Text(); stops = ("#00ffd7", "#38bdf8", "#818cf8", "#a78bfa"); reach = int(inner * _ease((t - 0.9) / 0.6))
    for k in range(inner):
        if k >= reach:
            fl.append(" "); continue
        f = (k / max(1, inner - 1)) * 3; i = min(2, int(f)); sh = scene._mix(stops[i], stops[i + 1], f - i)
        if not settled:
            near = abs(k - (frame * 4) % (inner + 10) + 5)
            if near < 7:
                sh = scene._mix(sh, "#ffffff", .7 * (1 - near / 7))
        fl.append("━", style=sh)
    row(fl)

    # boot checklist
    for i, (name, detail) in enumerate(steps):
        s0 = 1.3 + 0.38 * i; ln = Text("  ")
        if t < s0:
            ln.append("·  ", style="#334155"); ln.append(name.ljust(_STEP_NAME_W), style="#334155")
        elif t < s0 + 0.38:
            ln.append(_SPIN[frame % 10] + "  ", style="bold " + scene._grad("think", (frame * .08) % 1))
            ln.append(name.ljust(_STEP_NAME_W), style="bold #e5e7eb"); ln.append("initializing...", style="#f59e0b")
        else:
            ln.append("✔  ", style="bold #22c55e"); ln.append(name.ljust(_STEP_NAME_W), style="#e5e7eb")
            ln.append("· " + detail, style="#94a3b8")
        row(ln)

    # progress bar
    frac = min(1.0, max(0.0, (t - 1.3) / (0.38 * len(steps)))); bw = inner - 12
    pb = Text("  ")
    for k in range(bw):
        if k < int(bw * frac):
            pb.append("━", style=scene._grad("done" if frac >= 1 else "think", k / max(1, bw - 1)))
        elif k == int(bw * frac) and frac < 1:
            pb.append("╸", style="#ffffff")
        else:
            pb.append("─", style="#1e293b")
    pb.append(f" {int(frac * 100):>3}%", style="bold #22c55e" if frac >= 1 else "#94a3b8")
    row(pb)

    yc[0] += 1
    out.append("├", style=edge(left(yc[0]))); out.append("─" * (total - 2), style="#334155")
    out.append("┤\n", style=edge(right(yc[0])))

    # footer
    fp = _ease((t - 2.5) / 0.4)

    def typed(s: str, st: str, lo: float) -> Text:
        k = int(len(s) * max(0.0, min(1.0, (fp - lo) * 2)))
        return Text("  " + s[:k], style=st)

    f1 = Text("  ")
    parts = [("Router: ", "#64748b"), (provider, "bold #f59e0b"), ("  ·  Model: ", "#64748b"),
             (model, "bold #22c55e"), ("  ·  Session: ", "#64748b"), (session, "bold #38bdf8")]
    k = int(sum(len(p) for p, _ in parts) * fp)
    for p, st in parts:
        if k <= 0:
            break
        f1.append(p[:k], style=st); k -= len(p)
    row(f1)
    row(typed(f"Directory: {cwd}  ·  {tools} tools online · {skills} skills · SQLite+FTS5", "#64748b", 0.2))
    row(typed("/ commands · Shift+Tab mode · /models model · /provider router · exit quit", "#64748b", 0.4))

    out.append("╰", style=edge(2 * (total - 1) + rows_n - 1))
    for x in range(1, total - 1):
        out.append("─", style=edge((total - 1) + (rows_n - 1) + (total - 1 - x)))
    out.append("╯", style=edge((total - 1) + (rows_n - 1)))
    return out


def play_intro(console: Console, *, logo: List[str], gradient: List[str], model: str, session: str,
               provider: str, skills: int, tools: int, mode_icon: str, mode_label: str) -> bool:
    """Play the framed intro. Returns False (nothing drawn) if the terminal can't fit it."""
    try:
        width = console.width
        height = console.size.height
        if not console.is_terminal or width < min_width(logo, 0) or height < TOTAL_ROWS + 2:
            return False
        total = min(width - 2, 170)
        cwd = os.getcwd()
        branch = _git_branch(Path(cwd))
        name = Path(cwd).name or cwd
        header_right = f" {name} ({branch}) " if branch else f" {name} "
        kw = dict(logo=logo, gradient=gradient, total=total, model=model, session=session, provider=provider,
                  skills=skills, tools=tools, mode_icon=mode_icon, mode_label=mode_label, cwd=cwd,
                  header_right=header_right)
        console.print()
        with Live(console=console, auto_refresh=False, transient=False) as live:
            start = time.monotonic()
            frames = int(DURATION / FRAME_DT) + 1
            for fr in range(frames):
                live.update(build_intro_frame(fr * FRAME_DT, fr, **kw), refresh=True)
                wait = start + (fr + 1) * FRAME_DT - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
        return True
    except Exception:
        return False
