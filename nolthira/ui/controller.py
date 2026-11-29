import re
import sys
import time
import asyncio
import io
from typing import Dict, Any, Optional, List, Tuple
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown

from .tui import (
    build_nolthira_mascot_renderable,
    render_tool_call,
    render_tool_result,
    render_subagent_event,
    console
)

_CALLING_TOOLS_MARKER = "[calling tools]"
_CALLING_TOOLS_RE = re.compile(r"^(?:\s*\[calling tools\]\s*)+", re.IGNORECASE)
_SUBAGENT_START_RE = re.compile(r"Starting subagent\s+\[([^\]]+)\]\s+([^:]+):\s*(.*)", re.IGNORECASE)
_SUBAGENT_TOOL_RE = re.compile(r"^\[([^\]]+)\]\s+([^:]+):\s*(.*)", re.DOTALL)
_SUBAGENT_END_RE = re.compile(
    r"Subagent\s+([^\s]+)\s+(completed|timed out|was cancelled|failed)",
    re.IGNORECASE,
)


class AgentUIController:
    """Coordinates live activity, streaming output, and a multi-agent busy toolbar."""

    def __init__(
        self,
        model_name: str,
        console_instance: Optional[Console] = None,
        mode_id: str = "auto",
        provider_name: str = "",
    ):
        self.console = console_instance or console
        self.model_name = model_name
        self.provider_name = provider_name
        self.mode_id = mode_id
        self.status = None
        self.live: Optional[Live] = None
        self.stream_started = False
        self.header_printed = False
        self.has_content = False
        self._thinking_active = False
        self._timer_task: Optional[asyncio.Task] = None
        self._start_time = 0.0
        self._run_started_at = 0.0
        self._current_message = "Thinking & coordinating..."
        self._prefix_buf = ""
        self._prefix_done = False
        self.token_usage: Dict[str, Any] = {}
        self.interactive_prompt = False
        self.queued_messages = 0
        self._prompt_invalidator = None
        self.agents: Dict[str, Dict[str, Any]] = {
            "main": {
                "id": "main",
                "role": "Nolthira",
                "state": "idle",
                "activity": "Waiting for a task",
                "model": self._short_model(),
                "started_at": 0.0,
            }
        }

    def _short_model(self) -> str:
        model = (self.model_name or "unknown").split("/")[-1]
        return model if len(model) <= 28 else model[:25] + "..."

    def on_usage(self, usage: Dict[str, Any]):
        """Receive provider-reported or explicitly estimated token usage."""
        self.token_usage = dict(usage or {})
        self._invalidate_prompt()

    def update_model(self, new_model_name: str):
        self.model_name = new_model_name
        self.agents["main"]["model"] = self._short_model()
        self._invalidate_prompt()

    def update_provider(self, new_provider_name: str):
        self.provider_name = new_provider_name or ""
        self._invalidate_prompt()

    def update_mode(self, new_mode_id: str):
        self.mode_id = new_mode_id
        self._invalidate_prompt()

    def set_interactive_prompt(self, enabled: bool):
        self.interactive_prompt = bool(enabled)
        if enabled:
            self._run_started_at = time.perf_counter()
        else:
            self._prompt_invalidator = None
        self._invalidate_prompt()

    def bind_prompt_session(self, session):
        """Refresh the bottom toolbar whenever activity changes."""
        def invalidate():
            try:
                session.app.invalidate()
            except Exception:
                pass
        self._prompt_invalidator = invalidate
        self._invalidate_prompt()
        if self._thinking_active and self.interactive_prompt:
            self._start_prompt_animation()

    def set_queued_messages(self, count: int):
        self.queued_messages = max(0, int(count or 0))
        self._invalidate_prompt()

    def _invalidate_prompt(self):
        callback = self._prompt_invalidator
        if callback:
            callback()

    def _set_main_state(self, state: str, activity: str = ""):
        main = self.agents["main"]
        main["state"] = state
        if activity:
            main["activity"] = str(activity)[:180]
        elif state in ("idle", "completed"):
            main["activity"] = "Waiting for a task"
        self._invalidate_prompt()

    def _render_mascot(self, frame_idx: int, elapsed: float):
        return build_nolthira_mascot_renderable(
            frame_idx=frame_idx,
            elapsed=elapsed,
            message=self._current_message,
            model_name=self.model_name,
            width=getattr(self.console, "width", 100) or 100,
            mode_id=self.mode_id,
        )

    def start_thinking(self, message: str = "Thinking & coordinating..."):
        """Start the animated mascot, or update the interactive status toolbar."""
        self.stop_status()
        self._thinking_active = True
        self._start_time = time.perf_counter()
        self._current_message = message
        lower = (message or "").lower()
        state = "tool" if lower.startswith("executing") or "tool" in lower else (
            "retrying" if "retry" in lower else (
                "synthesizing" if "synth" in lower else "thinking"
            )
        )
        self._set_main_state(state, message)

        # Prompt Toolkit owns the terminal while the user can redirect/queue
        # prompts. Animate the original Piko mascot inside its bottom toolbar.
        if self.interactive_prompt:
            self._start_prompt_animation()
            return

        try:
            self.live = Live(
                self._render_mascot(0, 0.0),
                console=self.console,
                refresh_per_second=12,
                transient=True,
            )
            self.live.start()
        except Exception:
            self.live = None

        try:
            loop = asyncio.get_running_loop()
            self._timer_task = loop.create_task(self._thinking_ticker())
        except RuntimeError:
            pass

    async def _thinking_ticker(self):
        """Animate Piko while the ordinary non-interactive status view is active."""
        idx = 1
        while self._thinking_active and self.live:
            elapsed = time.perf_counter() - self._start_time
            try:
                self.live.update(self._render_mascot(idx, elapsed))
            except Exception:
                break
            idx += 1
            await asyncio.sleep(0.09)

    def _start_prompt_animation(self):
        """Refresh Prompt Toolkit so the Rich-rendered Piko mascot stays animated."""
        if not self._prompt_invalidator or (
            self._timer_task is not None and not self._timer_task.done()
        ):
            return
        try:
            loop = asyncio.get_running_loop()
            self._timer_task = loop.create_task(self._prompt_animation_ticker())
        except RuntimeError:
            pass

    async def _prompt_animation_ticker(self):
        while self._thinking_active and self.interactive_prompt:
            self._invalidate_prompt()
            await asyncio.sleep(0.09)

    def stop_status(self):
        """Stop the transient mascot and status ticker."""
        self._thinking_active = False
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()
            self._timer_task = None

        if self.live:
            try:
                self.live.stop()
            except Exception:
                pass
            self.live = None

        if self.status:
            try:
                self.status.stop()
            except Exception:
                pass
            self.status = None

    def render_busy_toolbar(self):
        """Render the original animated Piko mascot with live multi-agent telemetry."""
        from prompt_toolkit.formatted_text import ANSI
        from rich.console import Console as RichConsole
        from rich.text import Text

        elapsed = (
            time.perf_counter() - self._start_time
            if self._start_time
            else 0.0
        )
        frame_idx = int(elapsed * 11)
        width = max(64, getattr(self.console, "width", 100) or 100)
        buffer = io.StringIO()
        renderer = RichConsole(
            file=buffer,
            force_terminal=True,
            color_system="truecolor",
            width=width,
            highlight=False,
        )

        # Reuse the exact Piko sprite + telemetry widget used before busy input
        # was introduced. It now lives in Prompt Toolkit's bottom toolbar.
        renderer.print(self._render_mascot(frame_idx, elapsed))

        main = self.agents["main"]
        main_line = Text()
        main_line.append("  MAIN  ", style="bold #00ffd7")
        main_line.append(
            str(main.get("activity", "Working")),
            style="bold #38bdf8",
        )
        renderer.print(main_line)

        workers = sorted(
            (agent for agent_id, agent in self.agents.items() if agent_id != "main"),
            key=lambda agent: (
                0 if agent.get("state") not in ("completed", "error", "cancelled", "timeout") else 1,
                -float(agent.get("started_at", 0.0)),
            ),
        )
        if workers:
            active_count = sum(
                1 for worker in workers
                if worker.get("state") not in ("completed", "error", "cancelled", "timeout")
            )
            worker_line = Text()
            worker_line.append(
                f"  WORKERS  {active_count} active / {len(workers)} tracked",
                style="bold #00d7af",
            )
            renderer.print(worker_line)
            for worker in workers[:6]:
                worker_state = str(worker.get("state", "starting")).upper()
                status_style = (
                    "bold red"
                    if worker_state in ("ERROR", "TIMEOUT", "CANCELLED")
                    else (
                        "bold green"
                        if worker_state == "COMPLETED"
                        else "bold #38bdf8"
                    )
                )
                line = Text("   ├─ ")
                line.append(f"@{worker.get('role', 'worker')}  ", style="bold #a78bfa")
                line.append(f"{worker_state}  ", style=status_style)
                line.append(
                    str(worker.get("activity", "Working")),
                    style="#cbd5e1",
                )
                renderer.print(line)
        else:
            renderer.print("  WORKERS  No delegated workers yet", style="dim")

        queue_line = Text()
        queue_line.append(
            f"  QUEUE  {self.queued_messages} pending",
            style="bold #fbbf24" if self.queued_messages else "dim",
        )
        queue_line.append(
            "  ·  type a prompt to redirect, Shift+Tab/Tab to queue",
            style="dim",
        )
        renderer.print(queue_line)

        # ANSI lets Prompt Toolkit render Rich's true-color sprite and text
        # without taking ownership of stdin or breaking the active prompt.
        return ANSI(buffer.getvalue())

    def _print_assistant_header(self):
        if not self.header_printed:
            from ..core.modes import get_mode
            mode_spec = get_mode(self.mode_id)
            model_short = self.model_name.split("/")[-1] if "/" in self.model_name else self.model_name
            self.console.print(
                f"\n[bold #00ffd7]◈ Nolthira[/bold #00ffd7] "
                f"[bold {mode_spec.color}]\\[{mode_spec.icon} {mode_spec.label}][/bold {mode_spec.color}] "
                f"[dim]({model_short})[/dim]"
            )
            self.header_printed = True

    def _emit_stream_chunk(self, chunk: str):
        if not self.stream_started:
            if not chunk.strip():
                return
            self.stop_status()
            self.stream_started = True
            self.has_content = True
            self._set_main_state("responding", "Generating a response")
            self._print_assistant_header()
        sys.stdout.write(chunk)
        sys.stdout.flush()

    def _flush_prefix_if_real(self):
        if self._prefix_buf:
            stripped = self._prefix_buf.strip().lower()
            if stripped and not _CALLING_TOOLS_MARKER.startswith(stripped):
                cleaned = _CALLING_TOOLS_RE.sub("", self._prefix_buf).lstrip("\r\n ")
                self._prefix_buf = ""
                if cleaned:
                    self._emit_stream_chunk(cleaned)
            else:
                self._prefix_buf = ""
        self._prefix_done = False

    def on_token(self, token: str):
        """Called as each streaming token arrives from the LLM."""
        if not token:
            return
        if not self._prefix_done:
            self._prefix_buf += token
            stripped = self._prefix_buf.lstrip()
            if not stripped:
                return
            low = stripped.lower()
            if _CALLING_TOOLS_MARKER.startswith(low):
                if low == _CALLING_TOOLS_MARKER:
                    return
                return
            if low.startswith(_CALLING_TOOLS_MARKER):
                remainder = _CALLING_TOOLS_RE.sub("", stripped).lstrip("\r\n ")
                self._prefix_buf = ""
                self._prefix_done = True
                if not remainder:
                    return
                token = remainder
            else:
                token = self._prefix_buf
                self._prefix_buf = ""
                self._prefix_done = True

        self._emit_stream_chunk(token)

    def on_thought(self, thought: str):
        """Fallback for non-streaming LLM responses."""
        if not thought or not thought.strip():
            return
        cleaned = _CALLING_TOOLS_RE.sub("", thought).strip()
        if not cleaned:
            return
        self.stop_status()
        self._set_main_state("responding", "Writing the final response")
        self._print_assistant_header()
        self.console.print(Markdown(cleaned))
        self.console.print()
        self.has_content = True

    def on_tool_call(self, tool_name: str, arguments: Dict[str, Any]):
        """Called when the main agent initiates a tool execution."""
        self.stop_status()
        self._flush_prefix_if_real()
        if self.stream_started:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.stream_started = False

        self._set_main_state("tool", f"Executing {tool_name}")
        render_tool_call(tool_name, arguments)
        if not self.interactive_prompt:
            self.start_thinking(f"Executing {tool_name}...")
        else:
            self.start_thinking(f"Executing {tool_name}...")

    def on_tool_result(self, tool_name: str, result: str, elapsed: float = 0.0):
        """Called when a tool execution completes."""
        self.stop_status()
        self._set_main_state("thinking", "Reviewing tool output and planning the next step")
        render_tool_result(tool_name, result, elapsed)
        if not self.interactive_prompt:
            self.start_thinking("Synthesizing next step...")
        else:
            self.start_thinking("Synthesizing next step...")

    def on_subagent_event(self, event_type: str, message: str):
        """Track every delegated worker and expose it in the busy terminal toolbar."""
        event = (event_type or "").lower()
        start_match = _SUBAGENT_START_RE.search(message or "")
        tool_match = _SUBAGENT_TOOL_RE.search(message or "")
        end_match = _SUBAGENT_END_RE.search(message or "")

        if event == "start" and start_match:
            role, agent_id, goal = start_match.groups()
            self.agents[agent_id] = {
                "id": agent_id,
                "role": role,
                "state": "starting",
                "activity": goal[:180] or "Starting",
                "model": self._short_model(),
                "started_at": time.perf_counter(),
            }
        elif event in ("tool_call", "tool_result") and tool_match:
            agent_id, tool_name, detail = tool_match.groups()
            worker = self.agents.get(agent_id)
            if worker is None:
                worker = {
                    "id": agent_id,
                    "role": "worker",
                    "state": "thinking",
                    "activity": "Delegated task",
                    "model": self._short_model(),
                    "started_at": time.perf_counter(),
                }
                self.agents[agent_id] = worker
            worker["state"] = "tool" if event == "tool_call" else "thinking"
            worker["activity"] = f"{tool_name}: {detail}"[:180]
        elif event in ("finish", "timeout", "cancelled", "error") and end_match:
            agent_id, outcome = end_match.groups()
            worker = self.agents.get(agent_id)
            if worker:
                worker["state"] = {
                    "completed": "completed",
                    "timed out": "timeout",
                    "was cancelled": "cancelled",
                    "failed": "error",
                }.get(outcome.lower(), "completed")
                worker["activity"] = message[:180]
        elif event == "thought":
            active = [
                worker for worker in self.agents.values()
                if worker.get("id") != "main"
                and worker.get("state") not in ("completed", "error", "cancelled", "timeout")
            ]
            if active:
                active[-1]["state"] = "thinking"
                active[-1]["activity"] = (message or "Thinking")[:180]

        # Retain the active workers and a small recent completion history.
        if len(self.agents) > 9:
            completed = sorted(
                (
                    (agent_id, worker)
                    for agent_id, worker in self.agents.items()
                    if agent_id != "main"
                    and worker.get("state") in ("completed", "error", "cancelled", "timeout")
                ),
                key=lambda item: float(item[1].get("started_at", 0.0)),
            )
            for agent_id, _ in completed[: max(0, len(self.agents) - 9)]:
                self.agents.pop(agent_id, None)

        self._invalidate_prompt()
        if not self.interactive_prompt:
            self.stop_status()
            render_subagent_event(event_type, message)
            self.start_thinking(self._current_message)

    def on_retry(self, attempt: int, max_retries: int, err_summary: str):
        """Update live status when the provider retries a transient API error."""
        self.start_thinking(f"API retry {attempt}/{max_retries} ({err_summary})...")

    def finish_stream(self):
        """Conclude the turn, stop all spinners, and ensure clean terminal spacing."""
        self.stop_status()
        self._flush_prefix_if_real()
        if self.stream_started:
            sys.stdout.write("\n\n")
            sys.stdout.flush()
            self.stream_started = False
        elif not self.has_content:
            self.console.print()
        self.has_content = False
        self.header_printed = False
        self._set_main_state("idle", "Waiting for a task")
        self.queued_messages = 0
        self._run_started_at = 0.0
        if self.token_usage:
            from .tui import render_token_usage
            render_token_usage(self.token_usage)
