import io
import re
import sys
import time
import asyncio
from typing import Callable, Dict, Any, Optional
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown

from . import scene
from .mascot import render_done_sprite
from .tui import (
    build_nolthira_mascot_renderable,
    render_tool_call,
    render_tool_result,
    render_subagent_event,
    console
)

_CALLING_TOOLS_MARKER = "[calling tools]"
_CALLING_TOOLS_RE = re.compile(r"^(?:\s*\[calling tools\]\s*)+", re.IGNORECASE)


class AgentUIController:
    """Coordinates live output, animated Nolthira Mascot thinking/loading indicator, and streaming tokens without stdout collisions."""

    def __init__(
        self,
        model_name: str,
        console_instance: Optional[Console] = None,
        mode_id: str = "auto",
        composer_mode: bool = False,
        on_state_change: Optional[Callable[[], None]] = None,
    ):
        self.console = console_instance or console
        self.model_name = model_name
        self.mode_id = mode_id
        self.composer_mode = composer_mode
        self.on_state_change = on_state_change
        self.status = None
        self.live: Optional[Live] = None
        self.stream_started = False
        self.header_printed = False
        self.has_content = False
        self._thinking_active = False
        self._timer_task: Optional[asyncio.Task] = None
        self._start_time = 0.0
        self._turn_start_time = 0.0
        self._frame_idx = 0
        self._current_message = "Thinking & coordinating..."
        self._prefix_buf = ""
        self._prefix_done = False
        self._stream_buf = ""
        self._last_flush_ts = 0.0
        self.token_usage: Dict[str, Any] = {}
        self.workspace_name = ""
        self.git_branch = ""
        self.root_dir = None
        self._last_tool = None
        self._last_tool_result = ""
        self._action_kinds: list = []
        self._edited: list = []
        self._tool_count = 0
        self._turn_ok = False

    def _notify_ui(self):
        if self.on_state_change:
            try:
                self.on_state_change()
            except Exception:
                pass

    @property
    def elapsed_seconds(self) -> float:
        if not self._thinking_active or self._start_time <= 0:
            return 0.0
        return max(0.0, time.perf_counter() - self._start_time)

    @property
    def turn_elapsed_seconds(self) -> float:
        if self._turn_start_time <= 0:
            return self.elapsed_seconds
        return max(0.0, time.perf_counter() - self._turn_start_time)

    def reset_turn_clock(self):
        self._last_tool = None
        self._last_tool_result = ""
        self._action_kinds = []
        self._turn_start_time = time.perf_counter()

    def on_usage(self, usage: Dict[str, Any]):
        """Receive provider-reported or explicitly estimated token usage."""
        self.token_usage = dict(usage or {})
        self._notify_ui()

    def context_summary(self) -> Dict[str, Any]:
        """Return formatted context usage percentage & ASCII bar for bottom footer HUD."""
        usage = self.token_usage or {}
        total = int(usage.get("total_tokens", 0) or 0)
        ctx_win = int(usage.get("context_window", 0) or 0)
        if ctx_win > 0 and total >= 0:
            pct = min(100, max(0, round(total / ctx_win * 100)))
            filled = min(10, max(0, round(pct / 10)))
            bar = "█" * filled + "░" * (10 - filled)
            return {"pct": pct, "label": f"ctx {pct}%", "bar": f"[{bar}]", "total": total, "window": ctx_win}
        if total > 0:
            return {"pct": None, "label": f"tok {total:,}", "bar": "[░░░░░░░░░░]", "total": total, "window": 0}
        return {"pct": None, "label": "ctx --", "bar": "[░░░░░░░░░░]", "total": 0, "window": 0}

    def update_model(self, new_model_name: str):
        self.model_name = new_model_name
        self._notify_ui()

    def update_mode(self, new_mode_id: str):
        self.mode_id = new_mode_id
        self._notify_ui()

    def _render_mascot(self, frame_idx: int, elapsed: float, width: Optional[int] = None, queued_count: int = 0, busy_hint: str = ""):
        return build_nolthira_mascot_renderable(
            frame_idx=frame_idx,
            elapsed=elapsed,
            message=self._current_message,
            model_name=self.model_name,
            width=width or getattr(self.console, "width", 100) or 100,
            mode_id=self.mode_id,
            queued_count=queued_count,
            busy_hint=busy_hint,
            tool=self._last_tool,
            workspace=self.workspace_name,
            branch=self.git_branch,
            tool_result=self._last_tool_result,
            root_dir=self.root_dir,
        )

    def render_busy_banner_ansi(self, width: int = 100, queued_count: int = 0, busy_hint: str = "") -> str:
        """Render the animated Piko mascot + live telemetry to an ANSI string for prompt_toolkit."""
        buf = io.StringIO()
        ansi_console = Console(
            file=buf,
            force_terminal=True,
            color_system="truecolor",
            width=max(36, width),
            legacy_windows=False,
        )
        ansi_console.print(
            self._render_mascot(
                self._frame_idx,
                self.elapsed_seconds,
                width=max(36, width),
                queued_count=queued_count,
                busy_hint=busy_hint,
            ),
            end="",
        )
        return buf.getvalue().rstrip("\r\n")

    def start_thinking(self, message: str = "Thinking & coordinating..."):
        """Start the animated Nolthira Mascot (via unified composer callback or standalone Rich Live)."""
        self.stop_status()
        self._thinking_active = True
        self._start_time = time.perf_counter()
        if self._turn_start_time <= 0:
            self._turn_start_time = self._start_time
        self._current_message = message

        if not self.composer_mode:
            try:
                self.live = Live(
                    self._render_mascot(self._frame_idx, 0.0),
                    console=self.console,
                    refresh_per_second=12,
                    transient=True,
                )
                self.live.start()
            except Exception:
                self.live = None
        else:
            self._notify_ui()

        try:
            loop = asyncio.get_running_loop()
            self._timer_task = loop.create_task(self._thinking_ticker())
        except RuntimeError:
            pass

    async def _thinking_ticker(self):
        """Background coroutine that smoothly animates Piko frames and updates elapsed seconds."""
        while self._thinking_active:
            self._frame_idx += 1
            if self.composer_mode:
                self._notify_ui()
                await asyncio.sleep(0.11)
            elif self.live:
                elapsed = time.perf_counter() - self._start_time
                try:
                    self.live.update(self._render_mascot(self._frame_idx, elapsed))
                except Exception:
                    break
                await asyncio.sleep(0.09)
            else:
                break

    def stop_status(self):
        """Immediately terminate background ticker and transient mascot live view so stdout is completely free."""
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

        if self.composer_mode:
            self._notify_ui()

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

    def _flush_stream_buf(self, ensure_newline: bool = True):
        if self._stream_buf:
            out = self._stream_buf
            if ensure_newline and not out.endswith("\n"):
                out += "\n"
            sys.stdout.write(out)
            sys.stdout.flush()
            self._stream_buf = ""
            self._last_flush_ts = time.perf_counter()

    def _emit_stream_chunk(self, chunk: str):
        if not self.stream_started:
            if not chunk.strip():
                return
            self.stop_status()
            self._current_message = "Streaming response..."
            self.stream_started = True
            self.has_content = True
            self._print_assistant_header()
        if self.composer_mode:
            # Never flush partial non-newline lines through prompt_toolkit patch_stdout:
            # prompt_toolkit redraws erase partial lines lacking a trailing newline.
            self._stream_buf += chunk
            if "\n" in self._stream_buf:
                completed, remainder = self._stream_buf.rsplit("\n", 1)
                self._stream_buf = remainder
                sys.stdout.write(completed + "\n")
                sys.stdout.flush()
                self._last_flush_ts = time.perf_counter()
        else:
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
                    # Wait for trailing whitespace/next tokens; keep suppressed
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
        self._print_assistant_header()
        self.console.print(Markdown(cleaned))
        self.console.print()
        self.has_content = True

    def on_tool_call(self, tool_name: str, arguments: Dict[str, Any]):
        """Called when agent initiates a tool execution."""
        self.stop_status()
        self._flush_prefix_if_real()
        self._flush_stream_buf()
        if self.stream_started:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.stream_started = False

        render_tool_call(tool_name, arguments)
        self._last_tool = (tool_name, arguments)
        self._last_tool_result = ""
        self._tool_count += 1
        act_lbl = scene.action_label(tool_name)
        if act_lbl not in self._action_kinds:
            self._action_kinds.append(act_lbl)
        path = arguments.get("path") if isinstance(arguments, dict) else None
        if scene.tool_kind(tool_name) == "edit" and path and str(path) not in self._edited:
            self._edited.append(str(path))
        self.start_thinking(f"Executing {tool_name}...")

    def on_tool_result(self, tool_name: str, result: str, elapsed: float = 0.0):
        """Called when a tool execution completes."""
        self.stop_status()
        res_lines = [ln.strip() for ln in str(result or "").splitlines() if ln.strip()]
        self._last_tool_result = "\n".join(res_lines[:6])[:600]
        render_tool_result(tool_name, result, elapsed)
        self.start_thinking("Synthesizing next step...")

    def on_subagent_event(self, event_type: str, message: str):
        """Called when a delegated subagent reports progress."""
        self.stop_status()
        render_subagent_event(event_type, message)

    def on_retry(self, attempt: int, max_retries: int, err_summary: str):
        """Update the animated Nolthira Mascot when retrying a transient API error."""
        self.start_thinking(f"API retry {attempt}/{max_retries} ({err_summary})...")

    def mark_turn_ok(self):
        """The agent run completed (not interrupted, no error): finish_stream may celebrate."""
        self._turn_ok = True

    def _print_done_card(self):
        width = getattr(self.console, "width", 100) or 100
        if not scene.fits(width):
            return
        seconds = max(0.0, time.perf_counter() - self._turn_start_time) if self._turn_start_time > 0 else 0.0
        if self._action_kinds:
            checklist = [(f"✓ {lbl}   ", "#22c55e bold") for lbl in self._action_kinds]
        else:
            checklist = [(f"✔ {self._tool_count} aksi · {seconds:.1f}s", "#22c55e")]
        files = ", ".join(p.replace("\\", "/").split("/")[-1] for p in self._edited[:3])
        if len(self._edited) > 3:
            files += f" (+{len(self._edited) - 3})"
        last_line = next((ln for ln in reversed(self._last_tool_result.splitlines()) if ln.strip()), "")
        sub_info = ""
        if last_line and files:
            sub_info = f"└ {last_line[:64]} · {files} · {seconds:.1f}s"
        elif last_line:
            sub_info = f"└ {last_line[:72]} · {seconds:.1f}s"
        elif files:
            sub_info = f"└ diubah: {files} · {seconds:.1f}s"
        elif self._action_kinds:
            sub_info = f"└ {self._tool_count} aksi · {seconds:.1f}s"
        detail = [(sub_info, "#94a3b8")] if sub_info else []
        card = scene.build_frame(
            "done", render_done_sprite(), width, "Beres!",
            checklist, detail,
            workspace=self.workspace_name, branch=self.git_branch, animate=False,
        )
        self.console.print(card)

    def finish_stream(self):
        """Conclude the turn, stop all spinners, and ensure clean terminal spacing."""
        self.stop_status()
        self._flush_prefix_if_real()
        self._flush_stream_buf()
        if self.stream_started:
            sys.stdout.write("\n" if self.composer_mode else "\n\n")
            sys.stdout.flush()
            self.stream_started = False
        elif not self.has_content:
            self.console.print()
        if self._turn_ok and self._tool_count and not scene.chibi_on(getattr(self.console, "width", 100)):
            self._print_done_card()
        self._turn_ok = False
        self._tool_count = 0
        self._action_kinds = []
        self._edited = []
        self._last_tool = None
        self._last_tool_result = ""
        self.has_content = False
        self.header_printed = False
        self._turn_start_time = 0.0
        if self.token_usage:
            from .tui import render_token_usage
            render_token_usage(self.token_usage)
        self._notify_ui()
