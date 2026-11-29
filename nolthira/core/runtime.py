"""Interactive Busy-Input Runtime coordinator: background agent execution, Redirect, Steer, Queue, and Interrupt."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Callable, List, Optional, Any


class BusyInputRuntime:
    """
    Coordinates an active background NolthiraAgent task alongside an always-open CLI composer.

    Supports:
    - start_turn(prompt): run prompt asynchronously while TUI composer remains responsive
    - redirect(prompt): cancel active turn safely (preserving SQLite history) & launch new prompt
    - steer(instruction): inject live user steering at the next safe tool/turn boundary
    - enqueue(prompt): FIFO queue prompts with Tab to auto-run after active turn finishes
    - interrupt(reason): cancel active execution cleanly without closing the interactive shell
    """

    def __init__(
        self,
        agent: Any,
        ui_controller: Any = None,
        on_ui_update: Optional[Callable[[], None]] = None,
        on_notice: Optional[Callable[[str], None]] = None,
        on_turn_complete: Optional[Callable[[str], None]] = None,
    ):
        self.agent = agent
        self.ui_controller = ui_controller
        self.on_ui_update = on_ui_update
        self.on_notice = on_notice
        self.on_turn_complete = on_turn_complete

        self.pending_queue: deque[str] = deque()
        self.active_prompt: str = ""
        self._coordinator_task: Optional[asyncio.Task] = None
        self._current_run_task: Optional[asyncio.Task] = None
        self._cancel_reason: Optional[str] = None
        self._generation: int = 0

    @property
    def is_busy(self) -> bool:
        return self._coordinator_task is not None and not self._coordinator_task.done()

    @property
    def queue_count(self) -> int:
        return len(self.pending_queue)

    def queue_snapshot(self) -> List[str]:
        return list(self.pending_queue)

    def _notify_ui(self) -> None:
        if self.on_ui_update:
            try:
                self.on_ui_update()
            except Exception:
                pass

    def _emit_notice(self, message: str) -> None:
        if self.on_notice and message:
            try:
                self.on_notice(message)
            except Exception:
                pass

    def enqueue(self, prompt: str) -> int:
        """Append a follow-up prompt to run automatically after the current turn."""
        clean = (prompt or "").strip()
        if not clean:
            return len(self.pending_queue)
        self.pending_queue.append(clean)
        pos = len(self.pending_queue)
        preview = clean if len(clean) <= 72 else clean[:69] + "..."
        self._emit_notice(f"  [bold #f59e0b]↳ Queued (#{pos}):[/bold #f59e0b] [white]{preview}[/white]")
        self._notify_ui()
        return pos

    def clear_queue(self) -> int:
        """Remove all pending queued prompts."""
        n = len(self.pending_queue)
        self.pending_queue.clear()
        self._notify_ui()
        return n

    def steer(self, instruction: str) -> bool:
        """Inject live steering instructions into the running agent at the next safe boundary."""
        clean = (instruction or "").strip()
        if not clean or not self.is_busy:
            return False
        self.agent.steer(clean)
        preview = clean if len(clean) <= 72 else clean[:69] + "..."
        self._emit_notice(f"  [bold #00ffd7]↳ Steer queued (next safe boundary):[/bold #00ffd7] [white]{preview}[/white]")
        self._notify_ui()
        return True

    def start_turn(self, prompt: str) -> asyncio.Task:
        """Launch a turn in the background coordinator task."""
        clean = (prompt or "").strip()
        self._generation += 1
        gen = self._generation
        self._cancel_reason = None
        self._coordinator_task = asyncio.create_task(self._run_loop(clean, gen), name=f"nolthira-turn-{gen}")
        self._notify_ui()
        return self._coordinator_task

    async def redirect(self, new_prompt: str) -> Optional[asyncio.Task]:
        """Interrupt active turn cleanly (preserving history/tools) and immediately run new_prompt."""
        clean = (new_prompt or "").strip()
        if not clean:
            return None

        if self.is_busy:
            self._cancel_reason = "redirect"
            if hasattr(self.agent, "clear_steer"):
                self.agent.clear_steer()
            prev_coord = self._coordinator_task
            prev_run = self._current_run_task
            if prev_run and not prev_run.done():
                prev_run.cancel()
            elif prev_coord and not prev_coord.done():
                prev_coord.cancel()
            if prev_coord:
                try:
                    await prev_coord
                except (asyncio.CancelledError, Exception):
                    pass

        preview = clean if len(clean) <= 72 else clean[:69] + "..."
        self._emit_notice(f"  [bold #38bdf8]↳ Redirecting turn:[/bold #38bdf8] [white]{preview}[/white]")
        return self.start_turn(clean)

    async def interrupt(self, reason: str = "stop") -> bool:
        """Stop the currently executing turn cleanly without closing the CLI session."""
        if not self.is_busy:
            return False
        self._cancel_reason = reason
        if hasattr(self.agent, "clear_steer"):
            self.agent.clear_steer()
        prev_coord = self._coordinator_task
        prev_run = self._current_run_task
        if prev_run and not prev_run.done():
            prev_run.cancel()
        elif prev_coord and not prev_coord.done():
            prev_coord.cancel()
        if prev_coord:
            try:
                await prev_coord
            except (asyncio.CancelledError, Exception):
                pass
        self._notify_ui()
        return True

    async def wait_idle(self) -> None:
        """Await completion of the active coordinator task (and any queued turns)."""
        while self._coordinator_task and not self._coordinator_task.done():
            await self._coordinator_task

    async def _run_loop(self, initial_prompt: str, my_gen: int) -> None:
        current: Optional[str] = initial_prompt
        try:
            while current:
                self.active_prompt = current
                self._cancel_reason = None
                if self.ui_controller:
                    self.ui_controller.start_thinking()
                self._notify_ui()

                self._current_run_task = asyncio.create_task(self.agent.run(current))
                try:
                    await self._current_run_task
                    if self.on_turn_complete:
                        try:
                            self.on_turn_complete(current)
                        except Exception:
                            pass
                except asyncio.CancelledError:
                    if self.ui_controller:
                        self.ui_controller.finish_stream()
                    if self._cancel_reason != "redirect":
                        self._emit_notice("\n  [bold #f59e0b]⚡ Interrupted by user — Nolthira stopped.[/bold #f59e0b] [dim](Session preserved)[/dim]\n")
                    break
                except Exception as exc:
                    if self.ui_controller:
                        self.ui_controller.finish_stream()
                    self._emit_notice(f"\n  [bold red]Error:[/bold red] {exc}\n")
                    break
                finally:
                    self._current_run_task = None
                    if self.ui_controller:
                        self.ui_controller.finish_stream()

                if self.pending_queue:
                    current = self.pending_queue.popleft()
                    rem = len(self.pending_queue)
                    preview = current if len(current) <= 72 else current[:69] + "..."
                    rem_note = f" · {rem} remaining" if rem else ""
                    self._emit_notice(f"  [bold #a78bfa]▶ Running queued{rem_note}:[/bold #a78bfa] [white]{preview}[/white]")
                else:
                    current = None
        finally:
            if my_gen == self._generation:
                self.active_prompt = ""
                self._current_run_task = None
                self._coordinator_task = None
                self._cancel_reason = None
            self._notify_ui()
