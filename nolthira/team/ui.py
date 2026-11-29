"""
nexus/team/ui.py
Rich live Terminal TUI for AI-Team runs.

Subscribes directly to the single TeamBoard instance run by DashboardState
(so CLI and Web Dashboard reflect the EXACT same execution without running twice).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from rich import box
from rich.console import Console, Group
from rich.columns import Columns
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..config import config
from .agent import BUILTIN_ROLES_BY_ID
from .board import TeamBoard
from .manager import TeamManager, TeamRun

console = Console()

SPINNER_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]


def _render_board_panel(
    board: Optional[TeamBoard],
    task: str,
    roles: List[str],
    mode: str,
    total_elapsed: float,
    spinner_frame: int,
    dashboard_url: str = "",
) -> Panel:
    """Render the live CLI operations view for every teammate, task, and tool event."""
    frame = SPINNER_FRAMES[spinner_frame % len(SPINNER_FRAMES)]
    tasks = list(board.tasks) if board else []
    agents = dict(board.agents) if board else {}

    counts = {
        "done": sum(item.status == "completed" for item in tasks),
        "running": sum(item.status == "in_progress" for item in tasks),
        "failed": sum(item.status == "failed" for item in tasks),
        "blocked": sum(item.status == "blocked" for item in tasks),
        "waiting": sum(item.status == "pending" for item in tasks),
    }
    total = len(tasks)
    progress = counts["done"] / total if total else 0.0
    bar_width = 26
    filled = int(bar_width * progress)
    progress_bar = Text("━" * filled, style="bold #22c55e") + Text("━" * (bar_width - filled), style="#334155")

    board_state = board.status.upper() if board else "STARTING"
    state_style = {
        "COMPLETED": "bold #22c55e",
        "FAILED": "bold #fb7185",
        "BLOCKED": "bold #f59e0b",
        "CANCELLED": "bold #f59e0b",
        "EXECUTING": "bold #38bdf8",
        "PLANNING": "bold #c084fc",
        "REVIEWING": "bold #c084fc",
    }.get(board_state, "bold #94a3b8")

    mission_header = Table.grid(expand=True)
    mission_header.add_column(ratio=1)
    mission_header.add_column(justify="right")
    short_task = task.strip().replace("\n", " ")
    if len(short_task) > 110:
        short_task = short_task[:107] + "..."
    mission_header.add_row(
        Text(short_task or "AI-Team mission", style="bold white"),
        Text(f"{mode.upper()}  ·  {board_state}", style=state_style),
    )

    metrics = Text()
    metrics.append(f"{counts['done']}/{total or 0} completed", style="bold #22c55e")
    metrics.append(f"   {counts['running']} running", style="#38bdf8")
    metrics.append(f"   {counts['waiting']} queued", style="#94a3b8")
    metrics.append(f"   {counts['blocked']} blocked", style="#f59e0b")
    metrics.append(f"   {counts['failed']} failed", style="#fb7185")
    metrics.append(f"   {total_elapsed:.1f}s", style="dim")

    header = Panel(
        Group(mission_header, progress_bar, metrics),
        title="[bold #14f1d9]NOLTHIRA  /  AI TEAM[/bold #14f1d9]",
        border_style="#0f766e",
        padding=(0, 1),
    )

    roster = Table(
        title="[bold #38bdf8]TEAM ROSTER[/bold #38bdf8]",
        box=None,
        expand=True,
        show_header=True,
        header_style="bold #94a3b8",
        padding=(0, 1),
    )
    roster.add_column("AGENT", min_width=15, no_wrap=True)
    roster.add_column("STATE", width=11, no_wrap=True)
    roster.add_column("CURRENT ACTIVITY", ratio=1)

    role_order = ["lead"] + [role_id for role_id in roles if role_id != "lead"]
    role_order.extend(role_id for role_id in agents if role_id not in role_order)
    if not agents:
        for role_id in role_order:
            role = BUILTIN_ROLES_BY_ID.get(role_id)
            roster.add_row(
                f"{role.emoji if role else '◈'} {role.name if role else role_id}",
                Text(f"{frame} INIT", style="dim"),
                Text("Preparing agent context", style="dim"),
            )
    else:
        for role_id in role_order:
            agent = agents.get(role_id)
            if not agent:
                continue
            role = BUILTIN_ROLES_BY_ID.get(role_id)
            emoji = role.emoji if role else "◈"
            name = agent.get("name") or (role.name if role else role_id)
            state = str(agent.get("state", "waiting")).lower()
            if state in {"thinking", "tool"}:
                state_text = Text(f"{frame} {state.upper()}", style="bold #38bdf8")
            elif state == "done":
                state_text = Text("✓ DONE", style="bold #22c55e")
            elif state in {"error", "cancelled"}:
                state_text = Text(f"✕ {state.upper()}", style="bold #fb7185")
            else:
                state_text = Text("· WAITING", style="dim")

            activity = agent.get("current_tool") or agent.get("current_task") or ""
            if not activity and state == "done":
                activity = "Task finished"
            elif not activity:
                activity = "Idle"
            activity_text = Text(str(activity).replace("\n", " ")[:74], style="#38bdf8" if state == "tool" else "white")
            roster.add_row(
                Text(f"{emoji} {name}", style="bold white"),
                state_text,
                activity_text,
            )

    task_table = Table(
        title="[bold #c084fc]TASK BOARD[/bold #c084fc]",
        box=None,
        expand=True,
        show_header=True,
        header_style="bold #94a3b8",
        padding=(0, 1),
    )
    task_table.add_column("ID", width=5, style="dim")
    task_table.add_column("STATE", width=9)
    task_table.add_column("OWNER", width=11, no_wrap=True)
    task_table.add_column("TASK", ratio=1)
    task_table.add_column("DEPENDS ON", width=12, no_wrap=True)

    if tasks:
        for item in tasks:
            if item.status == "completed":
                state_text = Text("✓ DONE", style="bold #22c55e")
            elif item.status == "in_progress":
                state_text = Text(f"{frame} RUN", style="bold #38bdf8")
            elif item.status == "failed":
                state_text = Text("✕ FAILED", style="bold #fb7185")
            elif item.status == "blocked":
                state_text = Text("⊘ BLOCKED", style="bold #f59e0b")
            else:
                state_text = Text("○ QUEUED", style="dim")
            task_table.add_row(
                Text(item.id, style="bold"),
                state_text,
                Text(f"@{item.assigned_to}", style="#38bdf8"),
                Text(item.title[:68], style="white" if item.status == "in_progress" else "dim"),
                Text(", ".join(item.depends_on) or "—", style="dim"),
            )
    else:
        task_table.add_row("—", Text("WAIT", style="dim"), "—", Text("Waiting for the task plan", style="dim"), "—")

    activity_table = Table(
        title="[bold #fbbf24]LIVE TOOL ACTIVITY[/bold #fbbf24]",
        box=None,
        expand=True,
        show_header=True,
        header_style="bold #94a3b8",
        padding=(0, 1),
    )
    activity_table.add_column("TIME", width=9, style="dim")
    activity_table.add_column("AGENT", width=13, no_wrap=True)
    activity_table.add_column("TOOL", width=17, no_wrap=True)
    activity_table.add_column("DETAIL", ratio=1)
    activity_table.add_column("STATE", width=8)
    events = list(board.tool_events[-6:]) if board else []
    if events:
        for event in reversed(events):
            event_state = str(event.status).lower()
            state_style = "bold #38bdf8" if event_state == "running" else (
                "bold #fb7185" if event_state == "error" else "#22c55e"
            )
            activity_table.add_row(
                event.timestamp,
                event.role_name[:13],
                event.tool_name[:17],
                Text(event.args_summary[:62], style="white"),
                Text(event_state.upper(), style=state_style),
            )
    else:
        activity_table.add_row("—", "—", "—", Text("No tool calls yet", style="dim"), "—")

    upper = Columns(
        [
            Panel(roster, border_style="#1e3a5f", padding=(0, 0)),
            Panel(task_table, border_style="#3b2f5b", padding=(0, 0)),
        ],
        expand=True,
        equal=True,
    )
    activity_panel = Panel(activity_table, border_style="#5b4a22", padding=(0, 0))
    body = Group(header, upper, activity_panel)

    return Panel(
        body,
        border_style="#334155",
        padding=(0, 1),
        title="[bold white]MISSION CONTROL[/bold white]",
        subtitle="[dim]Terminal approval requests appear here · Ctrl+C to cancel the mission[/dim]",
    )


async def run_team_with_ui(
    task: str,
    roles: List[str],
    mode: str,
    llm_client,
    preset: str = "dev",
    memory=None,
    skill_manager=None,
    root_dir: Optional[Path] = None,
    parent_registry=None,
    use_dashboard_state: bool = True,
    session=None,
    terminal_permission_manager=None,
) -> Optional[TeamRun]:
    """Execute one AI-Team mission with a live CLI operations view and terminal approvals."""
    from prompt_toolkit.patch_stdout import patch_stdout

    start_total = time.monotonic()
    spinner_frame = 0
    board_holder: Dict[str, Optional[TeamBoard]] = {"board": None}
    dashboard_url = ""
    permission_manager = terminal_permission_manager or getattr(
        parent_registry, "terminal_permission_manager", None
    )
    agent_task: Optional[asyncio.Task] = None
    permission_reader: Optional[asyncio.Task] = None

    async def _launch() -> Optional[TeamRun]:
        if use_dashboard_state:
            from .server import state as dash_state
            nonlocal dashboard_url
            dashboard_url = f"http://127.0.0.1:{dash_state.port}"
            dash_state.configure(
                llm_client=llm_client,
                memory=memory,
                skill_manager=skill_manager,
                root_dir=root_dir or config.ROOT_DIR,
                parent_registry=parent_registry,
            )

            def _capture_board(b: TeamBoard):
                board_holder["board"] = b

            return await dash_state.run_team(
                task=task,
                preset=preset,
                roles=roles,
                mode_override=mode,
                board_ready_cb=_capture_board,
            )

        mgr = TeamManager(
            llm_client=llm_client,
            memory=memory,
            skill_manager=skill_manager,
            root_dir=root_dir or config.ROOT_DIR,
            parent_registry=parent_registry,
        )
        board = mgr._build_board(goal=task, preset=preset, mode=mode, roles=roles, include_lead=(mode == "team"))
        board_holder["board"] = board
        return await mgr.run_team(task=task, roles=roles, preset=preset, mode=mode, board=board)

    def _permission_ui_changed():
        if session is not None:
            try:
                session.app.invalidate()
            except Exception:
                pass

    async def _read_terminal_permissions():
        if session is None or permission_manager is None:
            return
        while agent_task is not None and not agent_task.done():
            request = await permission_manager.wait_for_request()
            if agent_task.done():
                return
            console.print(
                Panel(
                    Text(request.command or "(empty command)", style="white"),
                    title=f"[bold yellow]Terminal permission · {request.risk_level}[/bold yellow]",
                    subtitle=f"[dim]Reason: {request.reason or 'No additional risk detail'} · request {request.id}[/dim]",
                    border_style="yellow",
                    padding=(0, 1),
                )
            )
            while (
                not agent_task.done()
                and permission_manager.current_request is not None
                and permission_manager.current_request.id == request.id
            ):
                try:
                    answer = (await session.prompt_async(
                        "  ⚠ [a] allow once · [s] always allow this session · [d] deny · [x] deny this session ❯ "
                    )).strip().lower()
                except (KeyboardInterrupt, EOFError):
                    permission_manager.resolve("deny_once")
                    return
                choices = {
                    "a": "allow_once",
                    "allow": "allow_once",
                    "allow once": "allow_once",
                    "/allow-once": "allow_once",
                    "s": "allow_session",
                    "always": "allow_session",
                    "allow session": "allow_session",
                    "/allow-session": "allow_session",
                    "/always": "allow_session",
                    "d": "deny_once",
                    "deny": "deny_once",
                    "/deny": "deny_once",
                    "x": "deny_session",
                    "deny session": "deny_session",
                    "/deny-session": "deny_session",
                }
                selected = choices.get(answer)
                if selected and permission_manager.resolve(selected):
                    break
                console.print("  [yellow]Choose a, s, d, or x to resolve this terminal request.[/yellow]")

    agent_task = asyncio.create_task(_launch())
    if permission_manager is not None:
        permission_manager.set_ui_active(session is not None, _permission_ui_changed)
    if session is not None and permission_manager is not None:
        permission_reader = asyncio.create_task(_read_terminal_permissions())

    try:
        with patch_stdout():
            with Live(
                _render_board_panel(None, task, roles, mode, 0.0, 0, dashboard_url),
                console=console,
                refresh_per_second=8,
                transient=False,
            ) as live:
                while not agent_task.done():
                    spinner_frame += 1
                    elapsed = time.monotonic() - start_total
                    live.update(
                        _render_board_panel(
                            board_holder["board"], task, roles, mode, elapsed, spinner_frame, dashboard_url
                        )
                    )
                    await asyncio.sleep(0.12)

                elapsed = time.monotonic() - start_total
                live.update(
                    _render_board_panel(
                        board_holder["board"], task, roles, mode, elapsed, spinner_frame, dashboard_url
                    )
                )
    except asyncio.CancelledError:
        if not agent_task.done():
            agent_task.cancel()
            try:
                await agent_task
            except (asyncio.CancelledError, Exception):
                pass
        console.print("\n  [bold #f59e0b]AI-Team mission cancelled by user.[/bold #f59e0b]\n")
        raise
    finally:
        if permission_reader is not None and not permission_reader.done():
            permission_reader.cancel()
            try:
                await permission_reader
            except (asyncio.CancelledError, Exception):
                pass
        if permission_manager is not None:
            permission_manager.set_ui_active(False)

    run = agent_task.result()
    board = board_holder["board"]

    console.print()
    if board and board.files_touched:
        console.rule("[bold #38bdf8]Files Touched[/bold #38bdf8]", style="#334155")
        for f in board.files_touched:
            console.print(f"  [bold #14f1d9]{f['path']}[/bold #14f1d9] [dim]({f['action']} by @{f['by']})[/dim]")
        console.print()

    if board and board.summary:
        console.rule("[bold #38bdf8]AI-Team Run Summary[/bold #38bdf8]", style="#334155")
        console.print(Markdown(board.summary))
        console.print()
    elif run and run.results:
        for role_id, result in run.results.items():
            role = BUILTIN_ROLES_BY_ID.get(role_id)
            name = role.name if role else role_id
            console.rule(f"[bold #38bdf8]{name}[/bold #38bdf8]", style="#334155")
            console.print(Markdown(result))
            console.print()

    total = time.monotonic() - start_total
    tools_total = len(board.tool_events) if board else 0
    files_total = len(board.files_touched) if board else 0
    run_state = board.status if board else ("failed" if run and run.error else "completed")
    state_style = "bold #22c55e" if run_state == "completed" else "bold #f59e0b"
    console.print(
        f"  [{state_style}]AI-Team {run_state.upper()}[/{state_style}]  "
        f"[dim]{len(roles)} specialists · {tools_total} tool calls · {files_total} files · {total:.1f}s[/dim]\n"
    )
    if run and run.error:
        console.print(f"  [bold #fb7185]Incomplete:[/bold #fb7185] {run.error}\n")
    return run
