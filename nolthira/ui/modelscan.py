"""Animated "cek model" card shown while connected providers are queried for their models."""

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from rich.cells import cell_len
from rich.console import Console
from rich.live import Live
from rich.text import Text

from . import scene
from .mascot import render_done_sprite, render_pixel_sprite_text

_SPIN = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
_FRAME_SECONDS = 0.11
_NAME_W = 22
_SEGS = 12


class ScanRow:
    def __init__(self, name: str):
        self.name = name
        self.state = "wait"  # wait | scan | ok | fail
        self.phase = "list"
        self.done = 0
        self.total = 0
        self.models = 0
        self.active = 0
        self.note = ""
        self.started = 0.0

    def progress(self, phase: str, done: int = 0, total: int = 0) -> None:
        self.phase, self.done, self.total = phase, done, total


def fail_reason(stats: Dict[str, Any], has_models: bool) -> str:
    err = str(stats.get("error") or "")
    if err in ("HTTP 401", "HTTP 403"):
        reason = f"{err[5:]} key ditolak"
    elif err.startswith("HTTP "):
        reason = f"{err[5:]} error dari server"
    elif err:
        reason = "tidak bisa konek"
    else:
        reason = "tidak ada daftar model"
    return reason + (" · pakai daftar bawaan" if has_models else "")


class ModelScanView:
    """Rich renderable for the scan card; computes its animation frame from wall time."""

    def __init__(self, rows: List[ScanRow], width: int, max_height: int = 30):
        self.rows = rows
        self.width = max(scene.MIN_WIDTH, width)
        self.max_height = max_height
        self.t0 = time.perf_counter()
        self.finished = False

    def _visible(self) -> List[ScanRow]:
        room = max(3, self.max_height - 9)
        if len(self.rows) <= room:
            return self.rows
        order = {"scan": 0, "wait": 1, "fail": 2, "ok": 3}
        return sorted(self.rows, key=lambda r: order[r.state])[:room]

    def __rich__(self) -> Text:
        elapsed = time.perf_counter() - self.t0
        return self.build(elapsed, int(elapsed / _FRAME_SECONDS))

    def build(self, t: float, frame: int) -> Text:
        total_w = self.width - 2
        inner = total_w - 4
        rows = self._visible()
        rows_n = 8 + len(rows)
        done = self.finished
        mode = "done" if done else "read"
        perimeter = 2 * (total_w - 1) + 2 * (rows_n - 1)

        def border(pos: int) -> str:
            shade = scene._grad(mode, pos / perimeter)
            if done:
                return shade
            best = None
            for head in ((frame * 4) % perimeter, (frame * 4 + perimeter // 2) % perimeter):
                d = (head - pos) % perimeter
                if d < scene._COMET and (best is None or d < best):
                    best = d
            if best is None:
                return scene._mix(shade, "#0c0c0c", 0.25)
            return scene._mix(shade, "#ffffff", 0.95 if best == 0 else 0.6 * (1 - best / scene._COMET))

        left = lambda y: 2 * (total_w - 1) + (rows_n - 1) + (rows_n - 1 - y)
        right = lambda y: (total_w - 1) + y

        out = Text(no_wrap=True, overflow="crop")
        title = " ✦ nolthira · cek model "
        out.append("╭", style=border(0))
        out.append("─", style=border(1))
        x = 2
        for i, ch in enumerate(title):
            style = "bold #00ffd7"
            if not done and abs(i - (frame % (len(title) + 10)) + 3) < 4:
                style = "bold " + scene._mix("#00ffd7", "#ffffff", 0.85)
            out.append(ch, style=style)
            x += 1
        for _ in range(max(0, total_w - 4 - len(title))):
            out.append("─", style=border(x))
            x += 1
        out.append("─", style=border(total_w - 2))
        out.append("╮\n", style=border(total_w - 1))

        row_y = [0]

        def row(content: Text) -> None:
            row_y[0] += 1
            content.truncate(inner, overflow="ellipsis", pad=True)
            out.append("│", style=border(left(row_y[0])))
            out.append(" ")
            out.append_text(content)
            out.append(" ")
            out.append("│\n", style=border(right(row_y[0])))

        sprite = (render_done_sprite() if done else render_pixel_sprite_text(frame, t, "tool")).split("\n")
        total = len(self.rows)
        finished = sum(1 for r in self.rows if r.state in ("ok", "fail"))
        active = sum(r.active for r in self.rows if r.state == "ok")
        bad = sum(1 for r in self.rows if r.state == "fail")
        frac = 0.0
        for r in self.rows:
            if r.state in ("ok", "fail"):
                frac += 1
            elif r.state == "scan" and r.total:
                frac += r.done / r.total
        frac = frac / total if total else 1.0
        bar_w = max(10, inner - 18 - 44)

        for i in range(5):
            line = Text("  ")
            if 1 <= i <= 4 and i - 1 < len(sprite):
                piko = sprite[i - 1].copy()
                piko.truncate(18, pad=True)
                line.append_text(piko)
            else:
                line.append(" " * 18)
            line.append("  ")
            if i == 1:
                line.append("Mengecek model dari ", style="#e5e7eb")
                line.append(f"{total} provider", style="bold " + scene._grad(mode, 0))
                line.append("  ·  ", style="#475569")
                line.append(f"{finished}/{total} selesai", style="bold " + scene._grad(mode, 0.5))
                line.append("  ·  ", style="#475569")
                line.append(f"{active} model aktif", style="#22c55e")
                if bad:
                    line.append(f"  ·  {bad} gagal", style="#fb7185")
            elif i == 2:
                filled = int(round(bar_w * frac))
                for k in range(bar_w):
                    if k < filled:
                        line.append("━", style=scene._grad(mode, k / max(1, bar_w - 1)))
                    elif k == filled and not done:
                        line.append("╸", style="#ffffff" if frame % 4 < 2 else "#94a3b8")
                    else:
                        line.append("─", style="#1e293b")
                line.append(f"  {int(frac * 100):>3}%", style="bold " + scene._grad(mode, 0.5))
            elif i == 4:
                if done:
                    line.append("Beres! semua provider dicek", style="bold #22c55e")
                else:
                    line.append(f"Piko lagi ngecek model... {t:.1f}s", style="#e5e7eb")
            row(line)

        row_y[0] += 1
        out.append("├", style=border(left(row_y[0])))
        out.append("─" * (total_w - 2), style="#334155")
        out.append("┤\n", style=border(right(row_y[0])))

        for r in rows:
            line = Text("  ")
            name = scene._clip(r.name, _NAME_W)
            name = name + " " * (_NAME_W - cell_len(name))
            if r.state == "wait":
                line.append("· ", style="#475569")
                line.append(name, style="#475569")
                line.append("antre...", style="#475569")
            elif r.state == "scan":
                col = scene._grad("read", (frame * 0.07) % 1.0)
                line.append(_SPIN[frame % len(_SPIN)] + " ", style="bold " + col)
                for k, ch in enumerate(name):
                    near = abs(k - (frame * 2) % 30 + 4)
                    line.append(ch, style=scene._mix("#e5e7eb", "#00ffd7", max(0, 1 - near / 5)) if near < 5 else "#e5e7eb")
                if r.phase == "probe" and r.total:
                    fill = int(_SEGS * r.done / r.total)
                    line.append("▰" * fill, style=col)
                    line.append("▱" * (_SEGS - fill), style="#334155")
                    line.append(f"  probe {r.done}/{r.total}", style="#94a3b8")
                else:
                    pos = frame % (2 * (_SEGS - 3))
                    pos = pos if pos < _SEGS - 3 else 2 * (_SEGS - 3) - pos
                    line.append("▱" * pos, style="#334155")
                    line.append("▰▰▰", style=col)
                    line.append("▱" * (_SEGS - 3 - pos), style="#334155")
                    line.append("  ambil daftar /models", style="#94a3b8")
            elif r.state == "ok":
                line.append("✓ ", style="bold #22c55e")
                line.append(name, style="#e5e7eb")
                line.append("▰" * _SEGS, style="#22c55e")
                line.append(f"  {r.models} model", style="#cbd5e1")
                line.append(f" · {r.active} aktif", style="#22c55e")
            else:
                line.append("✗ ", style="bold #fb7185")
                line.append(name, style="#e5e7eb")
                line.append("▱" * _SEGS, style="#475569")
                line.append(f"  {r.note}", style="#fb7185")
            row(line)

        out.append("╰", style=border(2 * (total_w - 1) + rows_n - 1))
        for x in range(1, total_w - 1):
            out.append("─", style=border((total_w - 1) + (rows_n - 1) + (total_w - 1 - x)))
        out.append("╯", style=border((total_w - 1) + (rows_n - 1)))
        return out


async def scan_models(
    console: Console,
    targets: List[Dict[str, Any]],
    load: Callable[[Dict[str, Any], Callable[[str, int, int], None]], Awaitable[Any]],
    concurrency: int = 4,
) -> List[Any]:
    """Run `load(target, on_progress)` for every target with the animated card.

    `load` must return (target, models, stats). Falls back to a plain spinner when the
    terminal is too small. Results are returned like asyncio.gather(return_exceptions=True).
    """
    rows = [ScanRow(t["provider"].name) for t in targets]
    sem = asyncio.Semaphore(concurrency)

    async def run(target: Dict[str, Any], row: ScanRow):
        async with sem:
            row.state = "scan"
            row.started = time.perf_counter()
            try:
                result = await load(target, row.progress)
            except Exception:
                row.state, row.note = "fail", "tidak bisa konek"
                raise
            _target, models, stats = result
            real = [m for m in models if getattr(m, "id", "") != "default-model"]
            row.models = len(real)
            row.active = int(stats.get("active_count", 0))
            if stats.get("live"):
                row.state = "ok"
            else:
                row.state, row.note = "fail", fail_reason(stats, bool(real))
            return result

    def coros():
        return [run(t, r) for t, r in zip(targets, rows)]

    if not console.is_terminal or console.width < scene.MIN_WIDTH:
        with console.status("[bold cyan]  Discovering models across connected providers...[/bold cyan]"):
            return await asyncio.gather(*coros(), return_exceptions=True)

    view = ModelScanView(rows, console.width, max_height=scene.terminal_lines())
    with Live(view, console=console, refresh_per_second=10, transient=True):
        results = await asyncio.gather(*coros(), return_exceptions=True)
        view.finished = True
        await asyncio.sleep(0.9)
    return results
