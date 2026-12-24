"""Animated framed update screen: comet border, Piko, version decode, staged checklist."""
from __future__ import annotations

import asyncio
import math
import os
import random
import time
from typing import Any, Dict, List, Optional

from rich.console import Console
from rich.live import Live
from rich.text import Text

from . import scene
from .mascot import render_pixel_sprite_text

_SPIN = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
_HEX = "0123456789abcdef"
_MAX_WIDTH = 156
MIN_WIDTH = 100
HEADER_ROWS = 4
FRAME_DT = 0.05
_mix = scene._mix


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _out_expo(x: float) -> float:
    x = _clamp(x)
    return 1.0 if x >= 1 else 1 - 2 ** (-10 * x)


def _spring(x: float) -> float:
    x = _clamp(x)
    return 1.0 if x >= 1 else 1 - math.exp(-6 * x) * math.cos(11 * x)


def total_rows(n_stages: int) -> int:
    return HEADER_ROWS + 1 + n_stages + 1 + 1 + 3 + 2


def animation_allowed(console: Console, n_stages: int) -> bool:
    if os.environ.get("NOLTHIRA_NO_ANIM"):
        return False
    if not console.is_terminal or getattr(console, "legacy_windows", False):
        return False
    return console.size.width >= MIN_WIDTH and console.size.height >= total_rows(n_stages) + 2


class UpdateView:
    """Mutable state of an update run + the frame builder. Time is injected for testability."""

    def __init__(self, stage_names: List[str], width: int):
        self.names = list(stage_names)
        self.total = max(MIN_WIDTH, min(_MAX_WIDTH, width)) - 2
        self.inner = self.total - 4
        n = len(self.names)
        self.status = ["pending"] * n          # pending | active | done | warn
        self.detail = [""] * n
        self.t_start = [0.0] * n
        self.t_end = [0.0] * n
        self.old_sha = ""
        self.new_sha = ""
        self.message = ""
        self.t_sha = 0.0
        self.stats: Dict[str, tuple] = {}      # name -> (value, t_set)
        self.finished = False
        self.t_finish = 0.0
        self.final_lines = ("", "")
        self.branch = "main"
        self._shown = 0.0
        rnd = random.Random(7)
        self._stars = [(rnd.randint(0, HEADER_ROWS - 1), rnd.random(), rnd.choice("·✦·")) for _ in range(26)]

    # ---- state updates (called by the updater) ----
    def begin(self, i: int, t: float) -> None:
        self.status[i] = "active"
        self.t_start[i] = t

    def complete(self, i: int, t: float, detail: str, warn: bool = False) -> None:
        self.status[i] = "warn" if warn else "done"
        self.detail[i] = detail
        self.t_end[i] = t

    def set_stat(self, name: str, value: int, t: float) -> None:
        self.stats[name] = (value, t)

    def set_version(self, old: str, new: str, message: str, t: float) -> None:
        self.old_sha, self.new_sha, self.message, self.t_sha = old[:7], new[:7], message, t

    def finish(self, t: float, line1: str, line2: str) -> None:
        self.finished = True
        self.t_finish = t
        self.final_lines = (line1, line2)

    # ---- frame ----
    def _stat(self, name: str, t: float) -> int:
        value, t0 = self.stats.get(name, (0, 1e9))
        return int(value * _out_expo((t - t0) / 0.7))

    def _progress(self, t: float) -> float:
        n = max(1, len(self.names))
        done = sum(1 for s in self.status if s in ("done", "warn"))
        part = 0.0
        for i, s in enumerate(self.status):
            if s == "active":
                part = 0.85 * (1 - math.exp(-(t - self.t_start[i]) / 2.5))
        target = 1.0 if self.finished else (done + part) / n
        self._shown += (target - self._shown) * 0.25
        if abs(target - self._shown) < 0.004:
            self._shown = target
        return _clamp(self._shown)

    def _decode(self, t: float, frame: int) -> Text:
        s = Text()
        for i, ch in enumerate(self.new_sha):
            lock = self.t_sha + 0.09 * i
            if t >= lock + 0.12:
                s.append(ch, style="bold #22c55e")
            elif t >= lock:
                s.append(random.Random(frame * 31 + i).choice(_HEX), style="bold #fbbf24")
            else:
                s.append(random.Random(frame * 17 + i).choice(_HEX), style="#475569")
        return s

    def build(self, t: float, frame: int, failed: bool = False) -> Text:
        TOTAL, INNER = self.total, self.inner
        n = len(self.names)
        rows_n = total_rows(n)
        perim = 2 * (TOTAL - 1) + 2 * (rows_n - 1)
        fin = self.finished
        since_fin = (t - self.t_finish) if fin else 0.0
        flash = _clamp(1 - since_fin / 0.5) if fin else 0.0
        drawn = _out_expo(t / 0.7) * perim
        grad_state = "done" if fin else "think"

        def border(pos: int) -> str:
            if pos > drawn:
                return "#0c0c0c"
            shade = scene._grad(grad_state, pos / perim)
            if fin:
                return _mix(shade, "#ffffff", 0.85 * flash)
            best = None
            for hp in ((frame * 5) % perim, (frame * 5 + perim // 2) % perim):
                d = (hp - pos) % perim
                if d < scene._COMET and (best is None or d < best):
                    best = d
            if best is None:
                return _mix(shade, "#0c0c0c", 0.25)
            return _mix(shade, "#ffffff", 0.95 if best == 0 else 0.6 * (1 - best / scene._COMET))

        left = lambda y: 2 * (TOTAL - 1) + (rows_n - 1) + (rows_n - 1 - y)
        right = lambda y: (TOTAL - 1) + y
        out = Text(no_wrap=True, overflow="crop")

        title = " ✦ Nolthira · update "
        out.append("╭", style=border(0))
        out.append("─", style=border(1))
        x = 2
        for i, ch in enumerate(title):
            style = "bold #22c55e" if fin else "bold #00ffd7"
            if not fin and abs(i - int(frame * 0.8) % (len(title) + 10) + 3) < 4:
                style = "bold " + _mix("#00ffd7", "#ffffff", .85)
            out.append(ch, style=style if t > 0.3 else "#111827")
            x += 1
        ver = f" NolthiraAgent ({self.branch}) "
        for _ in range(TOTAL - 4 - len(title) - len(ver)):
            out.append("─", style=border(x))
            x += 1
        out.append(ver, style="#64748b" if t > 0.8 else "#111827")
        x += len(ver)
        out.append("─", style=border(TOTAL - 2))
        out.append("╮\n", style=border(TOTAL - 1))

        yc = [0]

        def row(content: Text) -> None:
            yc[0] += 1
            content.truncate(INNER, overflow="ellipsis", pad=True)
            out.append("│", style=border(left(yc[0])))
            out.append(" ")
            out.append_text(content)
            out.append(" ")
            out.append("│\n", style=border(right(yc[0])))

        sprite = render_pixel_sprite_text(frame, t, "done" if fin else "think").split("\n")
        piko = _spring((t - 0.35) / 0.6)
        commits, files = self._stat("commits", t), self._stat("files", t)
        added, deleted = self._stat("add", t), self._stat("del", t)
        have_ver = bool(self.new_sha)
        have_stats = "commits" in self.stats

        for r in range(HEADER_ROWS):
            line = Text("  ")
            if piko * 4 > (3 - r) + 0.2:
                pk = sprite[r].copy() if r < len(sprite) else Text(" " * 18)
                pk.truncate(18, pad=True)
                line.append_text(pk)
            else:
                line.append(" " * 18)
            line.append("   ")
            if r == 0:
                label = "Selesai — engine sudah terbaru" if fin else "Memperbarui Nolthira Agent Engine"
                k = len(label) if fin else int(len(label) * _out_expo((t - 0.7) / 0.6))
                line.append(label[:k], style="bold #22c55e" if fin else "bold #00ffd7")
                if not fin and 0 < k < len(label):
                    line.append("▌", style="#00ffd7")
            elif r == 1 and t > 1.0 and self.old_sha:
                line.append("versi  ", style="#64748b")
                if have_ver:
                    line.append(self.old_sha, style="#475569 strike")
                    line.append("  ━━▶  ", style="#22c55e")
                    line.append_text(self._decode(t, frame))
                else:
                    line.append(self.old_sha, style="bold #94a3b8")
                    line.append("  ━━▶  ", style=scene._grad("think", (frame * .06) % 1))
                    line.append("· · · · · · ·", style="#334155")
            elif r == 2 and have_ver and self.message and t > self.t_sha + 0.5:
                k = int(len(self.message) * _out_expo((t - self.t_sha - 0.5) / 0.7))
                line.append(self.message[:k], style="#94a3b8")
            elif r == 3 and have_stats:
                line.append(f"◈ {commits:>2} commit", style="#38bdf8")
                line.append("   ·   ", style="#334155")
                line.append(f"{files:>2} file", style="#a78bfa")
                line.append("   ·   ", style="#334155")
                line.append(f"+{added:<4}", style="bold #22c55e")
                line.append(f" −{deleted:<4}", style="bold #ef4444")
            rem = INNER - line.cell_len
            if rem > 0:
                bg = list(" " * rem)
                styles = {}
                for sr, fr, glyph in self._stars:
                    if sr != r:
                        continue
                    c = int(fr * (INNER - 2)) - line.cell_len
                    if 0 <= c < rem and ((frame + c * 3) % 19 < 13 or fin):
                        bg[c] = glyph
                        col = "#e5e7eb" if glyph == "✦" else "#64748b"
                        if fin:
                            col = _mix(col, "#fbbf24", 0.7 * _clamp(1 - since_fin / 1.2))
                        styles[c] = col
                piece = Text("".join(bg))
                for c, col in styles.items():
                    piece.stylize(col, c, c + 1)
                line.append_text(piece)
            row(line)

        # gradient floor
        floor = Text()
        stops = ("#00ffd7", "#38bdf8", "#818cf8", "#a78bfa")
        reach = int(INNER * _out_expo((t - 0.5) / 0.6))
        for k in range(INNER):
            if k >= reach:
                floor.append(" ")
                continue
            f = (k / max(1, INNER - 1)) * 3
            i = min(2, int(f))
            shade = _mix(stops[i], stops[i + 1], f - i)
            if fin:
                shade = scene._grad("done", k / max(1, INNER - 1))
                if flash > 0:
                    shade = _mix(shade, "#ffffff", 0.8 * flash * (1 if abs(k - INNER * since_fin / 0.5) < 12 else .3))
            else:
                near = abs(k - (frame * 4) % (INNER + 10) + 5)
                if near < 7:
                    shade = _mix(shade, "#ffffff", .7 * (1 - near / 7))
            floor.append("━", style=shade)
        row(floor)

        # stages
        name_w = max(len(nm) for nm in self.names) + 8
        for i, name in enumerate(self.names):
            s0 = self.t_start[i] if self.status[i] != "pending" else 1e9
            enter_ref = min(s0 - 0.35, 0.6 + 0.2 * i)           # rows slide in staggered, even while pending
            enter = _out_expo((t - enter_ref) / 0.4)
            ln = Text()
            if enter <= 0:
                row(ln)
                continue
            ln.append(" " * (2 + int((1 - enter) * 14)))
            label = f"[{i + 1}/{n}] {name}"
            st = self.status[i]
            if st == "pending":
                ln.append("·  ", style=_mix("#0c0c0c", "#475569", enter))
                ln.append(label.ljust(name_w), style=_mix("#0c0c0c", "#475569", enter))
            elif st == "active":
                hl = _mix("#0c0c0c", "#1e293b", 0.6 + 0.4 * math.sin(frame / 3))
                ln.append(_SPIN[frame % 10] + "  ", style="bold " + scene._grad("think", (frame * .08) % 1))
                ln.append(label.ljust(name_w), style="bold #e5e7eb on " + hl)
                ln.append("berjalan" + "." * (1 + frame // 3 % 3), style="#f59e0b")
            else:
                since = t - self.t_end[i]
                ok = st == "done"
                if ok:
                    mark_style = "bold #ffffff" if since < 0.12 else "bold #22c55e"
                    ln.append("✔  ", style=mark_style)
                else:
                    ln.append("⚠  ", style="bold #f59e0b")
                ln.append(label.ljust(name_w), style="#e5e7eb")
                ln.append("· " + self.detail[i], style="#94a3b8" if ok else "#f59e0b")
            row(ln)

        # progress bar
        frac = self._progress(t)
        bw = INNER - 12
        bar = Text("  ")
        sweep = (since_fin / 0.7) * bw if fin else -99
        for k in range(bw):
            if k < int(bw * frac):
                c = scene._grad("done" if frac >= 1 else "think", k / max(1, bw - 1))
                if fin and abs(k - sweep) < 5:
                    c = _mix(c, "#ffffff", .8 * (1 - abs(k - sweep) / 5))
                bar.append("━", style=c)
            elif k == int(bw * frac) and frac < 1:
                bar.append("╸", style="#ffffff")
            else:
                bar.append("─", style="#1e293b")
        bar.append(f" {int(frac * 100):>3}%", style="bold #22c55e" if frac >= 1 else "#94a3b8")
        row(bar)

        yc[0] += 1
        out.append("├", style=border(left(yc[0])))
        out.append("─" * (TOTAL - 2), style="#334155")
        out.append("┤\n", style=border(right(yc[0])))

        fp = _out_expo((since_fin - 0.25) / 0.5) if fin else 0.0

        def typed(text: str, style: str, lo: float) -> Text:
            k = int(len(text) * _clamp((fp - lo) * 2))
            return Text("  " + text[:k], style=style)

        row(typed(self.final_lines[0], "bold #22c55e", 0))
        row(typed(self.final_lines[1], "#64748b", .3))
        row(Text(""))
        out.append("╰", style=border(2 * (TOTAL - 1) + rows_n - 1))
        for xx in range(1, TOTAL - 1):
            out.append("─", style=border((TOTAL - 1) + (rows_n - 1) + (TOTAL - 1 - xx)))
        out.append("╯", style=border((TOTAL - 1) + (rows_n - 1)))
        return out


class UpdateAnimator:
    """Runs a Rich Live loop over an UpdateView. Plain mode (no animation) just prints lines."""

    def __init__(self, console: Console, stage_names: List[str], branch: str = "main"):
        self.console = console
        self.names = list(stage_names)
        self.animated = animation_allowed(console, len(self.names))
        self._t0 = time.monotonic()
        self._frame = 0
        self._live: Optional[Live] = None
        self._task: Optional[asyncio.Task] = None
        self._stop = False
        self.view = UpdateView(self.names, console.size.width) if self.animated else None
        if self.view:
            self.view.branch = branch

    def now(self) -> float:
        return time.monotonic() - self._t0

    def _renderable(self):
        self._frame += 1
        return self.view.build(self.now(), self._frame)

    async def start(self) -> None:
        if not self.animated:
            return
        self._live = Live(self._renderable(), console=self.console, auto_refresh=False, transient=False)
        self._live.start()
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        try:
            while not self._stop:
                self._live.update(self._renderable(), refresh=True)
                await asyncio.sleep(FRAME_DT)
        except asyncio.CancelledError:
            pass

    async def close(self, hold: float = 0.0) -> None:
        """Stop the loop; `hold` keeps animating (final flash) for that many seconds first."""
        if not self.animated or self._live is None:
            return
        if hold > 0:
            await asyncio.sleep(hold)
        self._stop = True
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._live.update(self.view.build(self.now(), self._frame + 1), refresh=True)
        self._live.stop()
        self._live = None

    # ---- stage API (also prints in plain mode) ----
    def begin(self, i: int) -> None:
        if self.view:
            self.view.begin(i, self.now())

    def done(self, i: int, detail: str, warn: bool = False) -> None:
        if self.view:
            self.view.complete(i, self.now(), detail, warn)
        else:
            mark = "[yellow]⚠[/yellow]" if warn else "[bold #22c55e]✔[/bold #22c55e]"
            self.console.print(f"  {mark} {self.names[i]} · {detail}")

    def stats(self, commits: int, files: int, added: int, deleted: int) -> None:
        if self.view:
            t = self.now()
            for key, val in (("commits", commits), ("files", files), ("add", added), ("del", deleted)):
                self.view.set_stat(key, val, t)

    def version(self, old: str, new: str, message: str) -> None:
        if self.view:
            self.view.set_version(old, new, message, self.now())

    def finish(self, line1: str, line2: str) -> None:
        if self.view:
            self.view.finish(self.now(), line1, line2)
