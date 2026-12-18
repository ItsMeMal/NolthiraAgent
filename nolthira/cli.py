import sys
import os
import gc
import shutil
import signal
import asyncio
import argparse
from pathlib import Path
from prompt_toolkit import PromptSession
from prompt_toolkit.application import get_app
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import ANSI, merge_formatted_text
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout.containers import ConditionalContainer, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from .config import config
from .toolsets import ToolsetManager, ToolsetConfigError
from .memory import SQLiteMemory
from .skills import SkillManager
from .cron import CronScheduler
from .orchestrator import SubagentManager
from .providers.manager import ProviderManager
from .providers.store import ProviderConfigStore, custom_provider_id
from .mcp import MCPManager
from .plugins import PluginManager
from .gateways import GatewayManager
from .security import SecurityGuard
from .updater import check_for_update, perform_update
from .tools import create_default_registry
from .ui import scene as _scene
from .core import LLMClient, NolthiraAgent, BusyInputRuntime, get_mode, cycle_mode
from .ui import (
    render_banner,
    render_memories_table,
    render_skills_table,
    render_cron_table,
    render_tools_table,
    render_status_card,
    render_config_table,
    render_sessions_table,
    render_resumed_history,
    render_mcp_table,
    render_plugins_table,
    render_security_card,
    render_computer_card,
    render_update_alert,
    render_update_card,
    render_gateway_card,
    AgentUIController,
    NolthiraCommandCompleter,
    render_command_palette,
    interactive_select_provider,
    interactive_select_model,
    interactive_select_mode,
    interactive_resume_session,
    interactive_gateway_setup,
    interactive_mcp_add,
    interactive_onboarding_setup,
    console
)

pt_style = Style.from_dict({
    'box-top': '#475569',
    'app-name': '#38bdf8 bold',
    'dim': '#64748b',
    'model-badge': '#22c55e bold',
    'workspace': '#94a3b8',
    'git-branch': '#a78bfa',
    'mode-auto': 'bg:#042f2e #00ffd7 bold',
    'mode-plan': 'bg:#2e1065 #c4b5fd bold',
    'mode-code': 'bg:#0c4a6e #38bdf8 bold',
    'mode-ask': 'bg:#052e16 #4ade80 bold',
    'mode-turbo': 'bg:#451a03 #fbbf24 bold',
    'box-bottom': '#00ffd7 bold',
    'input-frame': '#38bdf8',
    'rprompt': '#64748b',
    'rprompt-key': '#38bdf8 bold',
    'placeholder': '#94a3b8 italic',
    'busy-sep': '#334155',
    'busy-queue': '#fbbf24 bold',
    'hud-ctx': '#38bdf8',
    'hud-elapsed': '#00ffd7 bold',
    'bottom-toolbar': 'bg:#0f172a #94a3b8',
    'bottom-toolbar.key': '#00ffd7 bold',
    'bottom-toolbar.sep': '#334155',
    'completion-menu.completion': 'bg:#1e1e2e #cdd6f4',
    'completion-menu.completion.current': 'bg:#00d7af #11111b bold',
    'completion-menu.meta.completion': 'bg:#181825 #94a3b8',
    'completion-menu.meta.completion.current': 'bg:#00d7af #11111b',
})


def _detect_git_branch(root: Path) -> str:
    """Fast local .git HEAD reader without spawning subprocess."""
    try:
        cur = root.resolve()
        for parent in [cur, *cur.parents]:
            head_file = parent / ".git" / "HEAD"
            if head_file.exists():
                txt = head_file.read_text(encoding="utf-8", errors="ignore").strip()
                if txt.startswith("ref: "):
                    return txt.split("/")[-1]
                return txt[:7]
    except Exception:
        pass
    return ""


def build_busy_placeholder(busy: bool, queue_count: int = 0):
    """Build inline composer placeholder text for idle vs active busy state."""
    if busy:
        q_suffix = f"  ({queue_count} queued)" if queue_count > 0 else ""
        return [('class:placeholder', f'type to redirect this turn · Tab queues it for after{q_suffix}')]
    return [('class:placeholder', 'Ask anything, or type / for commands...')]


def _clip_label(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    if max_len <= 1:
        return text[:max_len]
    return text[: max_len - 1] + "…"


def _grad_fragments(text: str, state: str, start: float = 0.0, end: float = 1.0, bold: bool = False):
    """Per-character gradient fragments so the composer frame matches the scene colours."""
    n = max(1, len(text) - 1)
    suffix = " noreverse bold" if bold else " noreverse"  # the toolbar window is reverse-video by default
    return [(f"fg:{_scene._grad(state, start + (end - start) * i / n)}{suffix}", ch) for i, ch in enumerate(text)]


class ComposerSession(PromptSession):
    """PromptSession whose input box is exactly as tall as its text.

    prompt_toolkit normally stretches the input window to reserve rows for the completion
    menu, which pulled the frame's side/bottom edges ~8 rows away from the input (and clipped
    them while busy). The reserve now lives in a blank spacer below the frame instead
    (`menu_reserve`), and is dropped while busy.
    """

    busy_probe = None

    def _get_default_buffer_control_height(self) -> Dimension:
        n = max(1, self.default_buffer.document.line_count)
        return Dimension(min=n, preferred=n, max=n)

    def menu_reserve(self) -> int:
        probe = self.busy_probe
        if (probe is not None and probe()) or self.completer is None:
            return 0
        buff = self.default_buffer
        if get_app().is_done or not (buff.complete_while_typing() or buff.complete_state is not None):
            return 0
        return max(0, self.reserve_space_for_menu - 1)


def apply_composer_frame(session: PromptSession, get_term_width, is_busy) -> None:
    """Attach right vertical border and idle bottom frame line to PromptSession layout."""
    try:
        top_container = session.layout.container.children[0]
        float_container = getattr(top_container, "alternative_content", None)
        hsplit = getattr(float_container, "content", None)
        if not hasattr(hsplit, "children") or len(hsplit.children) < 2:
            return
        cond_buf = hsplit.children[1]
        buf_win = getattr(cond_buf, "content", None)
        if buf_win is None:
            return
        cond_buf.content = VSplit([
            buf_win,
            Window(width=1, char="│", style=lambda: f"fg:{_scene._grad(_scene.last_state, 0)}" if is_busy() else "class:input-frame"),
            Window(
                width=lambda: max(0, get_term_width() - max(36, get_term_width() - 2)),
                char=" ",
            ),
        ])
        hsplit.children.append(
            ConditionalContainer(
                Window(
                    FormattedTextControl(
                        lambda: [
                            (
                                "class:input-frame",
                                "╰" + "─" * (max(36, get_term_width() - 2) - 2) + "╯",
                            )
                        ]
                    ),
                    height=1,
                ),
                filter=~Condition(is_busy),
            )
        )
        reserve = getattr(session, "menu_reserve", None)
        if reserve is not None:
            hsplit.children.append(Window(height=lambda: Dimension.exact(reserve()), char=" "))
    except Exception:
        pass


def build_prompt_fragments(
    model_name: str,
    mode_id: str,
    workspace_name: str = "",
    git_branch: str = "",
    *,
    busy: bool = False,
    busy_ansi: str = "",
    queue_count: int = 0,
    queue_preview: list | None = None,
    term_width: int = 100,
):
    """Build sleek cyberpunk prompt header fragments (framed idle composer OR live Piko busy composer)."""
    spec = get_mode(mode_id)
    model_short = model_name.split("/")[-1] if "/" in model_name else model_name

    if busy:
        # The mascot scene is its own full-width frame. Keep the composer in a separate
        # frame below it, matching the reference layout without wrapping the whole banner.
        frame_width = max(36, term_width - 2)
        frame_top = "╭" + "─" * (frame_width - 2) + "╮"
        parts = []
        if busy_ansi:
            parts.append(ANSI(busy_ansi))
        else:
            parts.append([
                ('class:app-name', '◈ nolthira'),
                ('class:dim', ' · '),
                (f'class:mode-{spec.id}', f' {spec.icon} {spec.label} '),
                ('class:dim', f' · {model_short} · Working...'),
            ])
        if queue_count > 0 and queue_preview:
            first_q = queue_preview[0] if len(queue_preview[0]) <= 56 else queue_preview[0][:53] + "..."
            more = f" (+{queue_count - 1} more)" if queue_count > 1 else ""
            parts.append([
                ('class:busy-queue', f'\n  ↳ Queued ({queue_count}): '),
                ('class:workspace', f'{first_q}{more}'),
            ])
        state = _scene.last_state
        parts.append([('', '\n')] + _grad_fragments(frame_top, state) + [('', '\n')])
        parts.append([
            (f"fg:{_scene._grad(state, 0)}", '│ '),
            (f"fg:{_scene._grad(state, 0.5)} bold", '❯ '),
        ])
        return merge_formatted_text(parts)

    frame_width = max(36, term_width - 2)
    ws_label = workspace_name
    br_label = git_branch
    m_label = model_short

    def _assemble_left(m_txt: str, ws_txt: str, br_txt: str):
        items = [
            ('class:input-frame', '╭─ '),
            ('class:app-name', '◈ nolthira'),
            ('class:dim', ' · '),
            (f'class:mode-{spec.id}', f' {spec.icon} {spec.label} '),
            ('class:dim', ' · '),
            ('class:model-badge', m_txt),
        ]
        if ws_txt:
            items.extend([
                ('class:dim', ' · '),
                ('class:workspace', f'⌂ {ws_txt}'),
            ])
        if br_txt:
            items.extend([
                ('class:dim', ' '),
                ('class:git-branch', f'({br_txt})'),
            ])
        return items

    def _frags_width(items) -> int:
        return sum(get_cwidth(txt) for _, txt in items)

    left_frags = _assemble_left(m_label, ws_label, br_label)
    if _frags_width(left_frags) + 3 > frame_width:
        if br_label:
            br_label = _clip_label(br_label, 12)
            left_frags = _assemble_left(m_label, ws_label, br_label)
        if _frags_width(left_frags) + 3 > frame_width and ws_label:
            ws_label = _clip_label(ws_label, 14)
            left_frags = _assemble_left(m_label, ws_label, br_label)
        if _frags_width(left_frags) + 3 > frame_width:
            br_label = ""
            left_frags = _assemble_left(m_label, ws_label, br_label)
        if _frags_width(left_frags) + 3 > frame_width:
            ws_label = ""
            left_frags = _assemble_left(m_label, ws_label, br_label)
        if _frags_width(left_frags) + 3 > frame_width:
            avail = max(4, frame_width - 3 - _frags_width(_assemble_left("", "", "")))
            m_label = _clip_label(m_label, avail)
            left_frags = _assemble_left(m_label, "", "")

    left_w = _frags_width(left_frags)
    right_hint = [
        ('class:rprompt-key', 'Shift+Tab'),
        ('class:rprompt', ' ⇄ mode'),
    ]
    right_w = _frags_width(right_hint)

    frags = list(left_frags)
    if left_w + right_w + 5 <= frame_width:
        fill = frame_width - left_w - right_w - 5
        frags.append(('class:input-frame', ' ' + '─' * fill + ' '))
        frags.extend(right_hint)
        frags.append(('class:input-frame', ' ─╮'))
    else:
        fill = max(1, frame_width - left_w - 2)
        frags.append(('class:input-frame', ' ' + '─' * fill + '╮'))

    frags.extend([
        ('class:input-frame', '\n│ '),
        ('class:box-bottom', '❯ '),
    ])
    return frags


def build_bottom_toolbar(
    mode_id: str,
    provider_name: str,
    session_id: str,
    *,
    busy: bool = False,
    model_name: str = "",
    ctx_summary: dict | None = None,
    elapsed: float = 0.0,
    workspace_name: str = "",
    git_branch: str = "",
    queue_count: int = 0,
    term_width: int = 100,
):
    """Build the bottom HUD; busy mode adds the composer's closing border above it."""
    spec = get_mode(mode_id)
    if busy:
        frame_width = max(36, term_width - 2)
        frags = _grad_fragments('╰' + '─' * (frame_width - 2) + '╯', _scene.last_state) + [
            ('', '\n'),
            ('class:bottom-toolbar', ' '),
            (f'class:mode-{spec.id}', f' {spec.label} '),
        ]
        if model_name:
            model_short = model_name.split("/")[-1] if "/" in model_name else model_name
            frags.extend([
                ('class:bottom-toolbar.sep', '· '),
                ('class:bottom-toolbar', f'{model_short} '),
            ])
        if ctx_summary:
            bar = str(ctx_summary.get('bar', '')).strip('[]')
            frags.extend([
                ('class:bottom-toolbar.sep', '· '),
                ('class:hud-ctx', f"{ctx_summary.get('label', 'ctx --')} {bar} "),
            ])
        if queue_count > 0:
            frags.extend([
                ('class:bottom-toolbar.sep', '· '),
                ('class:busy-queue', f'{queue_count} queued '),
            ])
        return frags

    frags = [
        ('class:bottom-toolbar', ' '),
        (f'class:mode-{spec.id}', f' {spec.icon} {spec.label} '),
    ]
    if model_name:
        m_short = model_name.split("/")[-1] if "/" in model_name else model_name
        frags.append(('class:bottom-toolbar', f' {m_short} '))
    else:
        frags.append(('class:bottom-toolbar', f' {spec.short_desc} '))

    if ctx_summary:
        frags.extend([
            ('class:bottom-toolbar.sep', '· '),
            ('class:hud-ctx', f"{ctx_summary.get('label', 'ctx --')} {ctx_summary.get('bar', '[░░░░░░░░░░]')} "),
        ])

    if workspace_name:
        loc = f"{workspace_name} ({git_branch})" if git_branch else workspace_name
        frags.extend([
            ('class:bottom-toolbar.sep', '· '),
            ('class:bottom-toolbar', f'{loc} '),
        ])

    frags.extend([
        ('class:bottom-toolbar.sep', '│ '),
        ('class:bottom-toolbar.key', 'Shift+Tab'),
        ('class:bottom-toolbar', ' mode  '),
        ('class:bottom-toolbar.key', '/'),
        ('class:bottom-toolbar', ' cmds  '),
        ('class:bottom-toolbar.key', '/models'),
        ('class:bottom-toolbar', ' model  '),
        ('class:bottom-toolbar.sep', '│ '),
        ('class:bottom-toolbar', f'{provider_name} · #{session_id} '),
    ])
    return frags

async def main_async():
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Nolthira Agent Orchestrator - Autonomous Multi-Agent AI CLI")
    parser.add_argument("-p", "--prompt", type=str, help="Single-shot execution prompt", default=None)
    parser.add_argument("-m", "--model", type=str, help="Model override", default=None)
    parser.add_argument("-M", "--mode", type=str, help="Agent mode override (auto|plan|code|ask|turbo)", default=None)
    parser.add_argument("-s", "--session", type=str, help="Session ID to resume or use", default=None)
    parser.add_argument("--setup", action="store_true", help="Run interactive Nolthira setup wizard")
    parser.add_argument("-g", "--gateway", nargs="?", const="all", default=None, help="Run messaging gateway in foreground (all|telegram|discord|whatsapp|slack|email)")
    parser.add_argument("--gateway-worker", choices=("telegram", "discord", "whatsapp", "slack", "email"), help=argparse.SUPPRESS)
    parser.add_argument("subcommand", nargs="*", help=argparse.SUPPRESS)
    args = parser.parse_args()

    run_setup_wizard = bool(args.setup or (args.subcommand and args.subcommand[0].lower() == "setup"))

    # Manage detached gateway workers without initializing the interactive agent runtime.
    gateway_command = None
    if args.subcommand and args.subcommand[0].lower() == "gateway":
        gateway_parts = args.subcommand[1:]
        if gateway_parts and gateway_parts[0].lower() in ("start", "status", "stop", "restart"):
            gateway_command = (gateway_parts[0].lower(), gateway_parts[1].lower() if len(gateway_parts) > 1 else "all")
            if len(gateway_parts) > 2:
                parser.error("Usage: nolthira gateway start|status|stop|restart [all|telegram|discord|whatsapp|slack|email]")

    if gateway_command:
        from .gateways.daemon import GatewayDaemonManager
        action, target = gateway_command
        daemon = GatewayDaemonManager()
        try:
            results = getattr(daemon, action)(target)
        except ValueError as exc:
            parser.error(str(exc))
        console.print(f"\n  [bold #00ffd7]Nolthira Gateway {action.title()}[/bold #00ffd7] [dim](target: {target})[/dim]")
        for platform, status in results.items():
            if status in ("started", "already_running", "running"):
                style = "green"
            elif status == "not_configured":
                style = "yellow"
            elif status in ("stopped", "not_running"):
                style = "dim"
            else:
                style = "red"
            state = daemon._read_state(platform)
            extra = f" [dim](PID {state.get('pid')})[/dim]" if state and status in ("started", "already_running", "running") else ""
            console.print(f"    [{style}]● {platform:<9} {status}[/{style}]{extra}")
        if action in ("start", "restart"):
            log_paths = [str(daemon.log_dir / f"gateway-{p}.log") for p, s in results.items() if s in ("started", "already_running")]
            if log_paths:
                console.print("  [dim]Logs: " + ", ".join(log_paths) + "[/dim]")
        console.print()
        return

    # Legacy foreground mode remains available through gateway [target] or --gateway.
    gateway_worker_target = args.gateway_worker
    gateway_target = args.gateway
    if not gateway_target and args.subcommand and args.subcommand[0].lower() == "gateway":
        gateway_parts = args.subcommand[1:]
        if gateway_parts and gateway_parts[0].lower() == "run":
            gateway_target = gateway_parts[1].lower() if len(gateway_parts) > 1 else "all"
        else:
            gateway_target = gateway_parts[0].lower() if gateway_parts else "all"
    if gateway_worker_target:
        gateway_target = gateway_worker_target

    # Keep .env for legacy/non-provider settings. Provider profiles live in the
    # stable home store so changing cwd cannot switch or lose the active credentials.
    env_path = config.ENV_PATH
    provider_store = ProviderConfigStore()
    stored_provider = provider_store.get_active_profile()
    if stored_provider and stored_provider.get("api_base"):
        config.API_BASE = str(stored_provider["api_base"]).rstrip("/")
        config.API_KEY = "" if stored_provider.get("auth_type") == "oauth" else str(stored_provider.get("api_key") or "")
        if stored_provider.get("model"):
            config.MODEL = str(stored_provider["model"])
    else:
        initial_provider = ProviderManager.detect_active_provider(config.API_BASE)
        initial_provider_id = initial_provider.id
        if initial_provider_id == "custom":
            initial_provider_id = custom_provider_id(initial_provider.name, config.API_BASE)
        # Import only a credential explicitly scoped to the detected provider.
        # Generic NOLTHIRA_API_KEY / OPENAI_API_KEY values may belong to another
        # router and must never be silently copied into this profile.
        initial_key = ""
        if initial_provider.id == "mallss_nexus_route":
            initial_key = ""
        elif initial_provider.is_local:
            initial_key = "ollama"
        elif initial_provider.env_key:
            initial_key = os.getenv(initial_provider.env_key, "").strip()
        provider_store.save_profile(
            provider_id=initial_provider_id,
            name=initial_provider.name,
            api_base=config.API_BASE,
            api_key=initial_key,
            model=config.MODEL,
            is_local=initial_provider.is_local,
            protocol=initial_provider.protocol,
            auth_type="oauth" if initial_provider.id == "mallss_nexus_route" else "api_key",
            activate=True,
        )
        if (
            config.API_KEY
            and not initial_key
            and not initial_provider.is_local
            and initial_provider.id != "mallss_nexus_route"
        ):
            console.print(
                "  [yellow]A generic legacy API key was not imported because its provider is ambiguous. "
                "Use /provider to attach it to the correct router.[/yellow]"
            )
        config.API_KEY = initial_key

    # Initialize subsystems
    memory = SQLiteMemory(config.MEMORY_DB_PATH)
    legacy_candidates = [
        config.WORKSPACE_DIR / "nolthira_memory.db",
        config.WORKSPACE_DIR / "nexus_memory.db",
        Path.home() / "nolthira_memory.db",
        Path.home() / "nexus_memory.db",
        config.NOLTHIRA_HOME / "nexus_memory.db",
        config.CODEBASE_DIR / "nolthira_memory.db",
        config.CODEBASE_DIR / "nexus_memory.db",
    ]
    merged_dbs = memory.auto_merge_legacy_dbs(legacy_candidates)
    for m_info in merged_dbs:
        console.print(
            f"  [dim cyan]↪ Migrated {m_info['sessions']} session(s) ({m_info['messages']} msgs) from[/dim cyan] [dim]{m_info['path']}[/dim]"
        )
    skill_manager = SkillManager(config.SKILLS_DIR)
    toolset_manager = ToolsetManager(config.NOLTHIRA_HOME / "toolsets.json")
    cron_scheduler = CronScheduler(config.MEMORY_DB_PATH)
    mcp_manager = MCPManager(workspace_dir=config.WORKSPACE_DIR, codebase_dir=config.CODEBASE_DIR)
    plugin_manager = PluginManager(workspace_dir=config.WORKSPACE_DIR, codebase_dir=config.CODEBASE_DIR)

    model_name = args.model or config.MODEL
    llm = LLMClient(
        api_key=config.API_KEY,
        api_base=config.API_BASE,
        model=model_name,
        temperature=config.TEMPERATURE,
    )

    # Restore first-party Mallss Nexus Route OAuth automatically when it is the active endpoint.
    active_provider = ProviderManager.detect_active_provider(config.API_BASE)
    if active_provider.id == "mallss_nexus_route":
        from .providers.nexus_route_oauth import NexusRouteOAuth
        llm.token_provider = NexusRouteOAuth().get_access_token
        llm.api_key = ""

    async def _discover_provider_fallback_models():
        provider = ProviderManager.detect_active_provider(llm.api_base)
        models, _stats = await ProviderManager.get_models_with_health(
            provider=provider,
            api_key=llm.api_key,
            api_base=llm.api_base,
            check_health=False,
            token_provider=llm.token_provider,
        )
        # Explicitly unavailable models are filtered by ProviderManager. The LLM
        # client filters non-chat modalities and caps automatic attempts to five.
        return [model for model in models if getattr(model, "status", "unchecked") != "down"]

    llm.fallback_model_provider = _discover_provider_fallback_models

    # Context size is displayed only when the provider reports exact metadata for this model.
    llm.context_window = await ProviderManager.get_model_context_window(
        model_id=llm.model,
        api_base=llm.api_base,
        api_key=llm.api_key,
        token_provider=llm.token_provider,
    )

    active_mode = get_mode(args.mode or config.AGENT_MODE).id

    # Dedicated UI controller for collision-free live streaming & spinners
    ui_controller = AgentUIController(model_name=llm.model, console_instance=console, mode_id=active_mode)
    llm.on_usage = ui_controller.on_usage

    # Subagent orchestrator manager
    subagent_manager = SubagentManager(
        llm=llm,
        memory=memory,
        skill_manager=skill_manager,
        root_dir=config.ROOT_DIR,
        on_subagent_event=ui_controller.on_subagent_event,
        toolset_manager=toolset_manager,
    )

    current_session = [args.session or os.urandom(4).hex()]

    # Wire all tools including Subagent Delegation & Web & Cron & Vision
    registry = create_default_registry(
        root_dir=config.ROOT_DIR,
        memory=memory,
        skill_manager=skill_manager,
        cron_scheduler=cron_scheduler,
        subagent_manager=subagent_manager,
        session_id_getter=lambda: current_session[0],
        llm_client=llm,
        toolset_manager=toolset_manager,
        profile=toolset_manager.default_profile,
    )
    if mcp_manager.servers:
        await mcp_manager.start_all()
    mcp_manager.register_mcp_tools(registry)
    plugin_manager.register_plugin_tools(registry)

    def _gateway_logger(platform: str, msg: str):
        if gateway_target:
            console.print(f"  [dim][{platform.upper()}][/dim] {msg}")

    gateway_manager = GatewayManager(
        llm_client=llm,
        memory=memory,
        skill_manager=skill_manager,
        registry=registry,
        soul_path=config.SOUL_PATH,
        max_steps=config.MAX_STEPS,
        on_log=_gateway_logger,
        toolset_manager=toolset_manager,
        cron_scheduler=cron_scheduler,
        mcp_manager=mcp_manager,
        plugin_manager=plugin_manager,
    )
    gateway_manager.register_tools(registry)

    agent = NolthiraAgent(
        llm_client=llm,
        memory=memory,
        skill_manager=skill_manager,
        registry=registry,
        soul_path=config.SOUL_PATH,
        max_steps=config.MAX_STEPS,
        session_id=current_session[0],
        mode=active_mode,
        on_thought=ui_controller.on_thought,
        on_token=ui_controller.on_token,
        on_tool_call=ui_controller.on_tool_call,
        on_tool_result=ui_controller.on_tool_result,
        on_retry=ui_controller.on_retry,
    )

    async def _cron_executor(job: dict) -> str:
        mode = (job.get("mode") or "agent").lower()
        instr = job.get("instruction") or ""
        if mode == "shell":
            cmd_tool = registry.get("run_command")
            if cmd_tool:
                return await cmd_tool.execute(command=instr)
            return "Error: run_command tool unavailable."
        cron_agent = NolthiraAgent(
            llm_client=llm,
            memory=memory,
            skill_manager=skill_manager,
            registry=registry,
            soul_path=config.SOUL_PATH,
            max_steps=min(config.MAX_STEPS, 15),
            session_id=f"cron-{job['id']}",
            mode="auto",
        )
        return await cron_agent.run(instr)

    async def _cron_notify(job: dict, result_text: str):
        preview = (result_text or "").strip().splitlines()[0][:120] if result_text else "Done"
        if not ui_controller.stream_started and not ui_controller._thinking_active:
            console.print(
                f"\n  [bold #38bdf8]⏰ Cron #{job['id']} ({job['name']}):[/bold #38bdf8] [white]{preview}[/white]"
            )
        target = (job.get("target") or "").lower()
        if target in ("telegram", "discord", "whatsapp"):
            gw_tool = registry.get("gateway_send")
            if gw_tool:
                try:
                    await gw_tool.execute(
                        platform=target,
                        message=f"⏰ *Cron #{job['id']} — {job['name']}*\n\n{(result_text or '')[:1200]}",
                    )
                except Exception:
                    pass

    # Detached gateway worker: process/session is independent from the interactive CLI.
    if gateway_worker_target:
        from .gateways.daemon import GatewayDaemonManager
        instance_id = os.getenv("NOLTHIRA_GATEWAY_DAEMON_ID", "")
        daemon = GatewayDaemonManager()
        gateway = gateway_manager.gateways.get(gateway_worker_target)
        if gateway is None or not gateway.is_configured():
            console.print(f"  [yellow]Gateway '{gateway_worker_target}' is not configured.[/yellow]")
            daemon.mark_stopped(gateway_worker_target, instance_id)
            await mcp_manager.stop_all()
            return

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        worker_signals = [signal.SIGTERM, signal.SIGINT]
        if hasattr(signal, "SIGBREAK"):
            worker_signals.append(signal.SIGBREAK)
        for worker_signal in worker_signals:
            try:
                loop.add_signal_handler(worker_signal, stop_event.set)
            except (NotImplementedError, RuntimeError, ValueError):
                try:
                    signal.signal(
                        worker_signal,
                        lambda *_: loop.call_soon_threadsafe(stop_event.set),
                    )
                except (OSError, ValueError):
                    pass

        try:
            initial = await gateway_manager.start_gateway(gateway_worker_target)
            render_gateway_card(gateway_manager.get_statuses())
            if initial.get(gateway_worker_target) in ("started", "already_running"):
                console.print(
                    f"  [bold #22c55e]✔ Detached worker active for {gateway_worker_target}.[/bold #22c55e] "
                    "[dim]Use 'nolthira gateway status' to inspect it.[/dim]"
                )
            else:
                console.print(
                    f"  [yellow]Gateway worker startup status: {initial.get(gateway_worker_target)}. "
                    "Automatic retry supervision is active.[/yellow]"
                )
            await gateway_manager.run_supervised(
                gateway_worker_target,
                stop_event=stop_event,
                initial_started=True,
            )
        finally:
            await gateway_manager.stop_gateway(gateway_worker_target)
            await mcp_manager.stop_all()
            daemon.mark_stopped(gateway_worker_target, instance_id)
            console.print(f"  [dim]Gateway worker '{gateway_worker_target}' stopped.[/dim]")
        return

    if gateway_target:
        console.print(f"\n  [bold #00ffd7]🌐 Starting Nolthira Gateway Daemon[/bold #00ffd7] [dim](target: {gateway_target})[/dim]")
        started = await gateway_manager.start_gateway(gateway_target)
        cron_scheduler.start_runner(_cron_executor, on_complete=_cron_notify, poll_interval=5.0)
        render_gateway_card(gateway_manager.get_statuses())
        if not any(v in ("started", "already_running") for v in started.values()):
            await cron_scheduler.stop_runner()
            console.print("  [bold yellow]⚠ No configured gateways found for target.[/bold yellow] Run `nolthira` and type `/gateway setup` first.\n")
            return
        console.print("  [bold #22c55e]✔ Gateway daemon + Cron runner active.[/bold #22c55e] [dim]Listening (Ctrl+C to stop)...[/dim]\n")
        try:
            while True:
                await asyncio.sleep(1.0)
        except (KeyboardInterrupt, asyncio.CancelledError):
            console.print("\n  [dim cyan]⠋ Shutting down messaging gateways & cron runner...[/dim cyan]")
            await cron_scheduler.stop_runner()
            await gateway_manager.stop_gateway("all")
            await mcp_manager.stop_all()
            console.print("  [bold #00ffd7]✔ Gateways offline.[/bold #00ffd7]\n")
        return

    # Unified Onboarding Wizard (`nolthira setup` or `nolthira --setup`)
    if run_setup_wizard:
        setup_sess = PromptSession(history=InMemoryHistory())
        await interactive_onboarding_setup(setup_sess, llm, agent, env_path)
        await mcp_manager.stop_all()
        return

    # If single-shot prompt provided
    if args.prompt:
        console.print(f"[bold #38bdf8]Running task:[/bold #38bdf8] {args.prompt}")
        ui_controller.start_thinking("Executing task...")
        try:
            await agent.run(args.prompt)
        finally:
            ui_controller.finish_stream()
            await mcp_manager.stop_all()
        return

    # Interactive REPL mode
    skills = skill_manager.load_all_skills()
    tools = registry.get_all()
    active_provider = ProviderManager.detect_active_provider(config.API_BASE)

    # Quick cached update check
    update_info = None
    try:
        update_info = await check_for_update(force=False)
    except Exception:
        pass

    render_banner(
        model_name=llm.model,
        session_id=agent.session_id,
        skills_count=len(skills),
        tools_count=len(tools),
        provider_name=active_provider.name,
        animate=True,
        update_info=update_info,
        mode_id=agent.mode,
    )

    # Optional auto-start uses detached workers so gateways survive CLI exit.
    if os.getenv("GATEWAY_AUTO_START", "false").lower() in ("true", "1", "yes"):
        try:
            from .gateways.daemon import GatewayDaemonManager
            auto_results = GatewayDaemonManager().start("all")
            active_auto = [name for name, status in auto_results.items() if status in ("started", "already_running")]
            if active_auto:
                console.print(f"  [dim]Detached gateways active: {', '.join(active_auto)}[/dim]")
        except Exception as exc:
            console.print(f"  [yellow]Gateway auto-start warning: {type(exc).__name__}: {exc}[/yellow]")

    # Start background Cron execution runner
    cron_scheduler.start_runner(_cron_executor, on_complete=_cron_notify, poll_interval=5.0)

    # Always-on AI-Team dashboard server (background)
    try:
        from nolthira.team.server import start_dashboard_server
        dash_port = await start_dashboard_server(
            llm,
            port=7891,
            memory=memory,
            skill_manager=skill_manager,
            root_dir=config.ROOT_DIR,
            parent_registry=registry,
        )
        console.print(f"  [dim]👥 AI-Team dashboard → [bold #00ffd7]http://127.0.0.1:{dash_port}[/bold #00ffd7][/dim]\n")
    except Exception:
        pass  # Dashboard is optional, don't block CLI

    completer = NolthiraCommandCompleter()
    prompt_kb = KeyBindings()
    session_holder: list = []

    def _invalidate_app():
        if session_holder:
            app = getattr(session_holder[0], "app", None)
            if app is not None and getattr(app, "is_running", False):
                try:
                    app.invalidate()
                except Exception:
                    pass

    ui_controller.composer_mode = True
    ui_controller.on_state_change = _invalidate_app

    runtime = BusyInputRuntime(
        agent=agent,
        ui_controller=ui_controller,
        on_ui_update=_invalidate_app,
        on_notice=lambda msg: console.print(msg),
        on_turn_complete=lambda _prompt: ui_controller.mark_turn_ok(),
    )

    @prompt_kb.add("s-tab")
    def _cycle_mode_hotkey(event):
        spec = cycle_mode(agent.mode)
        agent.mode = spec.id
        config.AGENT_MODE = spec.id
        os.environ["NOLTHIRA_AGENT_MODE"] = spec.id
        ui_controller.update_mode(spec.id)
        try:
            ProviderManager.update_env_file({"NOLTHIRA_AGENT_MODE": spec.id}, env_path)
        except Exception:
            pass
        event.app.invalidate()

    def _busy_queue_filter() -> bool:
        if not runtime.is_busy or not session_holder:
            return False
        txt = session_holder[0].default_buffer.text.strip()
        return bool(txt) and not txt.startswith("/")

    def _busy_steer_filter() -> bool:
        if not runtime.is_busy or not session_holder:
            return False
        return bool(session_holder[0].default_buffer.text.strip())

    def _busy_esc_filter() -> bool:
        if not runtime.is_busy or not session_holder:
            return False
        return not bool(session_holder[0].default_buffer.complete_state)

    def _idle_clear_filter() -> bool:
        if runtime.is_busy or not session_holder:
            return False
        return bool(session_holder[0].default_buffer.text)

    @prompt_kb.add("tab", filter=Condition(_busy_queue_filter))
    def _queue_on_tab(event):
        buf = event.current_buffer
        queued_text = buf.text.strip()
        if queued_text:
            buf.reset()
            runtime.enqueue(queued_text)
        event.app.invalidate()

    @prompt_kb.add("c-s", filter=Condition(_busy_steer_filter))
    @prompt_kb.add("escape", "enter", filter=Condition(_busy_steer_filter))
    def _steer_hotkey(event):
        buf = event.current_buffer
        steer_text = buf.text.strip()
        if steer_text:
            buf.reset()
            runtime.steer(steer_text)
        event.app.invalidate()

    @prompt_kb.add("c-c", filter=Condition(lambda: runtime.is_busy))
    def _stop_busy_ctrl_c(event):
        asyncio.create_task(runtime.interrupt(reason="stop"))
        event.app.invalidate()

    @prompt_kb.add("c-c", filter=Condition(_idle_clear_filter))
    def _clear_idle_ctrl_c(event):
        event.current_buffer.reset()
        event.app.invalidate()

    @prompt_kb.add("escape", filter=Condition(_busy_esc_filter))
    def _interrupt_busy_esc(event):
        asyncio.create_task(runtime.interrupt(reason="interrupt"))
        event.app.invalidate()

    def _term_width() -> int:
        try:
            return shutil.get_terminal_size((100, 30)).columns
        except Exception:
            return 100

    session = ComposerSession(
        history=InMemoryHistory(),
        completer=completer,
        complete_while_typing=True,
        key_bindings=prompt_kb,
        prompt_continuation=lambda _w, _l, _wc: [('class:input-frame', '│   ')],
    )
    session.busy_probe = lambda: runtime.is_busy
    apply_composer_frame(session, _term_width, lambda: runtime.is_busy)
    session_holder.append(session)

    workspace_name = config.ROOT_DIR.name

    while True:
        try:
            session.is_password = False
            git_branch = _detect_git_branch(config.ROOT_DIR)
            ui_controller.workspace_name = workspace_name
            ui_controller.git_branch = git_branch
            ui_controller.root_dir = config.ROOT_DIR
            prov_name = ProviderManager.detect_active_provider(config.API_BASE).name.split("(")[0].strip()

            def _get_prompt():
                w = _term_width()
                if runtime.is_busy:
                    busy_ansi = ui_controller.render_busy_banner_ansi(
                        width=w,
                        queued_count=runtime.queue_count,
                        busy_hint="enter redirect/int · tab queue · ctrl+s steer · ctrl+c stop",
                    )
                    return build_prompt_fragments(
                        model_name=llm.model,
                        mode_id=agent.mode,
                        workspace_name=workspace_name,
                        git_branch=git_branch,
                        busy=True,
                        busy_ansi=busy_ansi,
                        queue_count=runtime.queue_count,
                        queue_preview=runtime.queue_snapshot(),
                        term_width=w,
                    )
                return build_prompt_fragments(
                    model_name=llm.model,
                    mode_id=agent.mode,
                    workspace_name=workspace_name,
                    git_branch=git_branch,
                    term_width=w,
                )

            def _get_placeholder():
                return build_busy_placeholder(runtime.is_busy, runtime.queue_count)

            def _get_rprompt():
                return []

            def _get_toolbar():
                return build_bottom_toolbar(
                    mode_id=agent.mode,
                    provider_name=prov_name,
                    session_id=agent.session_id,
                    busy=runtime.is_busy,
                    model_name=llm.model,
                    ctx_summary=ui_controller.context_summary(),
                    elapsed=ui_controller.turn_elapsed_seconds,
                    workspace_name=workspace_name,
                    git_branch=git_branch,
                    queue_count=runtime.queue_count,
                    term_width=_term_width(),
                )

            with patch_stdout(raw=True):
                user_input = await session.prompt_async(
                    _get_prompt,
                    placeholder=_get_placeholder,
                    rprompt=_get_rprompt,
                    bottom_toolbar=_get_toolbar,
                    style=pt_style,
                    is_password=False,
                )
            text = user_input.strip()
            if not text:
                if runtime.is_busy:
                    await runtime.interrupt(reason="interrupt")
                continue

            if text.lower() in ("exit", "quit", "q"):
                if runtime.is_busy:
                    await runtime.interrupt(reason="stop")
                await cron_scheduler.stop_runner()
                await gateway_manager.stop_gateway("all")
                await mcp_manager.stop_all()
                try:
                    from nolthira.team.server import stop_dashboard_server
                    await stop_dashboard_server()
                except Exception:
                    pass
                console.print("\n  [dim cyan]⠋ Preserving orchestrator session & persistent memory (FTS5)...[/dim cyan]")
                await asyncio.sleep(0.15)
                gc.collect()
                await asyncio.sleep(0.05)
                console.print("  [bold #00ffd7]✔ Session preserved.[/bold #00ffd7] [dim]Nolthira Orchestrator offline. Goodbye![/dim]\n")
                break

            # Handle slash commands & command palette
            if text == "/" or text.lower() in ("/help", "/?", "/commands", "/command"):
                render_command_palette()
                continue

            if text.startswith("/"):
                cmd = text.lower().split()[0]
                if cmd in ("/stop", "/cancel", "/interrupt"):
                    if not await runtime.interrupt(reason="stop"):
                        console.print("  [dim]No active turn running.[/dim]\n")
                    continue
                elif cmd == "/steer":
                    steer_arg = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
                    if not steer_arg:
                        console.print("  [yellow]Usage: /steer <instruction>[/yellow]\n")
                    elif not runtime.steer(steer_arg):
                        console.print("  [dim]Agent is idle — starting prompt directly.[/dim]")
                        ui_controller.reset_turn_clock()
                        runtime.start_turn(steer_arg)
                    continue
                elif cmd == "/redirect":
                    red_arg = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
                    if not red_arg:
                        console.print("  [yellow]Usage: /redirect <new prompt>[/yellow]\n")
                    else:
                        ui_controller.reset_turn_clock()
                        await runtime.redirect(red_arg)
                    continue
                elif cmd == "/queue":
                    q_parts = text.split(maxsplit=1)
                    q_sub = q_parts[1].strip().lower() if len(q_parts) > 1 else ""
                    if q_sub == "clear":
                        removed = runtime.clear_queue()
                        console.print(f"  [bold #f59e0b]✔ Cleared {removed} queued item(s).[/bold #f59e0b]\n")
                    else:
                        q_items = runtime.queue_snapshot()
                        if not q_items:
                            console.print("  [dim]Queue is empty. Type while busy and press Tab to queue.[/dim]\n")
                        else:
                            console.print(f"\n  [bold #fbbf24]📋 Queued Prompts ({len(q_items)}):[/bold #fbbf24]")
                            for qi, qtxt in enumerate(q_items, 1):
                                console.print(f"    [dim]{qi}.[/dim] [white]{qtxt}[/white]")
                            console.print("  [dim]Tip: /queue clear to empty queue[/dim]\n")
                    continue

                if runtime.is_busy and cmd in (
                    "/models", "/model", "/provider", "/providers", "/connect",
                    "/resume", "/restore", "/setup", "/gateway", "/bot", "/mcp", "/servers", "/team", "/ai-team",
                    "/new", "/clear", "/cls", "/compact"
                ):
                    console.print("  [yellow]⚠ Agent is busy. Press Esc/Ctrl+C or type /stop before opening menus or resetting session.[/yellow]\n")
                    continue

                if cmd in ("/mode", "/modes"):
                    args_mode = text.split(maxsplit=1)
                    req_m = args_mode[1].strip() if len(args_mode) > 1 else None
                    new_m = await interactive_select_mode(agent, env_path, requested_mode=req_m)
                    if new_m:
                        ui_controller.update_mode(new_m)
                    continue
                elif cmd in ("/models", "/model"):
                    args_m = text.lower().split()[1:]
                    force_chk = any(a in ("check", "refresh", "--check", "--refresh") for a in args_m)
                    await interactive_select_model(session, llm, env_path, force_check=force_chk)
                    llm.fallback_models = provider_store.get_fallback_models(provider_store.get_active_provider_id())
                    ui_controller.update_model(llm.model)
                    continue
                elif cmd in ("/provider", "/providers", "/connect"):
                    provider_parts = text.strip().split(maxsplit=1)
                    provider_action = provider_parts[1].strip().lower() if len(provider_parts) > 1 else ""
                    if provider_action in ("edit", "test", "remove", "delete", "manage"):
                        from .ui.interactive import interactive_manage_custom_providers
                        await interactive_manage_custom_providers(
                            session, llm, env_path, action=provider_action
                        )
                    elif provider_action:
                        console.print("  [dim]Use /provider to open the provider list. Select Custom Router there to add one.[/dim]\n")
                    else:
                        await interactive_select_provider(session, llm, env_path)
                    llm.fallback_models = provider_store.get_fallback_models(provider_store.get_active_provider_id())
                    ui_controller.update_model(llm.model)
                    continue
                elif cmd in ("/tools", "/tool"):
                    render_tools_table(tools)
                    continue
                elif cmd in ("/toolsets", "/toolset"):
                    parts = text.strip().split()
                    action = parts[1].lower() if len(parts) > 1 else "list"
                    active_profile = toolset_manager.default_profile
                    try:
                        if action == "use" and len(parts) > 2:
                            toolset_manager.set_default_profile(parts[2])
                            active_profile = parts[2]
                            toolset_manager.apply(registry, active_profile)
                            tools = registry.get_all()
                            console.print(f"\n  [bold #22c55e]✔ Active toolset profile: {active_profile}[/bold #22c55e]\n")
                        elif action in ("enable", "disable") and len(parts) > 2:
                            state = toolset_manager.set_toolset(active_profile, parts[2], enabled=(action == "enable"))
                            toolset_manager.apply(registry, active_profile)
                            tools = registry.get_all()
                            status = "enabled" if action == "enable" else "disabled"
                            console.print(f"\n  [bold #22c55e]✔ Toolset '{parts[2]}' {status} in profile '{active_profile}'.[/bold #22c55e]\n")
                        elif action == "platform" and len(parts) > 3:
                            toolset_manager.set_platform_profile(parts[2], parts[3])
                            console.print(f"\n  [bold #22c55e]✔ Platform '{parts[2]}' uses profile '{parts[3]}'. Restart its gateway to apply.[/bold #22c55e]\n")
                        elif action == "role" and len(parts) > 3:
                            toolset_manager.set_role_profile(parts[2], parts[3])
                            console.print(f"\n  [bold #22c55e]✔ Subagent role '{parts[2]}' uses profile '{parts[3]}'.[/bold #22c55e]\n")
                        else:
                            profiles = toolset_manager.list_profiles()
                            console.print(f"\n  [bold #38bdf8]Toolset Profiles · active: {active_profile}[/bold #38bdf8]")
                            for item in profiles:
                                enabled = ", ".join(item["enabled_toolsets"])
                                denied = ", ".join(item["disabled_tools"]) or "none"
                                marker = " [bold #22c55e](active)[/bold #22c55e]" if item["name"] == active_profile else ""
                                console.print(f"  [white]{item['name']}[/white]{marker}\n    [dim]Enabled: {enabled}\n    Disabled tools: {denied}[/dim]")
                            console.print("\n  [dim]/toolsets use <profile> · /toolsets enable|disable <toolset> · /toolsets platform <gateway> <profile> · /toolsets role <role> <profile>[/dim]\n")
                    except ToolsetConfigError as exc:
                        console.print(f"  [bold red]Toolset configuration error:[/bold red] {exc}\n")
                    continue
                elif cmd == "/compact":
                    if len(text.split()) > 1:
                        console.print("  [yellow]Usage: /compact[/yellow] — summarize older turns and keep the latest context.\n")
                    else:
                        console.print("  [dim cyan]⠋ Compacting the active session context...[/dim cyan]")
                        try:
                            compact_result = await agent.compact_history()
                            if compact_result["status"] == "compacted":
                                console.print(
                                    "  [bold #22c55e]✔ Session context compacted.[/bold #22c55e]"
                                )
                                console.print(
                                    f"  [dim]Context: {compact_result['before_context_messages']} → "
                                    f"{compact_result['after_context_messages']} messages · "
                                    f"{compact_result['before_context_characters']:,} → "
                                    f"{compact_result['after_context_characters']:,} characters[/dim]"
                                )
                                console.print(
                                    f"  [dim]Raw SQLite history preserved ({compact_result['stored_messages']} messages).[/dim]\n"
                                )
                            elif compact_result["status"] == "already_compacted":
                                console.print(
                                    f"  [dim]Session already has a saved compact summary. "
                                    f"Current context: {compact_result['after_context_messages']} messages. "
                                    f"Raw history is preserved.\n[/dim]"
                                )
                            else:
                                console.print(
                                    "  [yellow]Not enough older conversation history to compact yet. "
                                    "No session data was changed.[/yellow]\n"
                                )
                        except Exception as exc:
                            console.print(f"  [bold red]Compact failed:[/bold red] {exc}\n")
                    continue
                elif cmd in ("/tokens", "/usage"):
                    from .ui.tui import render_token_usage
                    if llm.last_usage.get("source") == "unavailable":
                        console.print("  [dim]No completed model request has usage data yet.\n[/dim]")
                    else:
                        render_token_usage(llm.last_usage)
                    continue
                elif cmd in ("/fallback", "/failover"):
                    console.print("\n  [bold #38bdf8]Automatic Model Failover[/bold #38bdf8]")
                    console.print(f"  [dim]Primary model: {llm.model}[/dim]")
                    console.print("  Enabled · no manual model list required.")
                    console.print("  After primary retries fail, Nolthira discovers alternatives from the active provider's /models catalog and tries up to five compatible models in sequence.")
                    console.print("  [dim]Credential errors (401/403) do not trigger model failover.\n[/dim]")
                    continue
                elif cmd.startswith("/auth"):
                    parts = text.strip().split()
                    action = parts[1].lower() if len(parts) > 1 else "status"
                    from .providers.nexus_route_oauth import NexusRouteOAuth, OAuthSessionExpired
                    route_oauth = NexusRouteOAuth()
                    if action == "logout":
                        await route_oauth.logout()
                        if ProviderManager.detect_active_provider(config.API_BASE).id == "mallss_nexus_route":
                            config.API_KEY = ""
                            llm.api_key = ""
                        console.print("  [bold #22c55e]✔ Mallss Nexus Route session revoked.[/bold #22c55e]\n")
                    elif action in ("reconnect", "login"):
                        try:
                            await route_oauth.get_access_token(force_refresh=True)
                            console.print("  [bold #22c55e]✔ Mallss Nexus Route session refreshed successfully.[/bold #22c55e]\n")
                        except OAuthSessionExpired:
                            console.print("  [dim]Saved session is no longer valid. Opening a fresh account login...[/dim]")
                            await route_oauth.login()
                            console.print("  [bold #22c55e]✔ Mallss Nexus Route account reconnected. Restart the gateway workers to apply the new session.[/bold #22c55e]\n")
                    else:
                        if route_oauth.needs_reauth():
                            state = "reauthentication required (the server rejected the saved refresh token)"
                        elif route_oauth.has_session():
                            state = "connected"
                        else:
                            state = "not connected"
                        console.print(f"  [dim]Mallss Nexus Route OAuth: {state}. Use /auth reconnect to test/renew the session, /provider to switch providers, or /auth logout to remove the saved session.\n[/dim]")
                    continue
                elif cmd in ("/status", "/info"):
                    active_prov = ProviderManager.detect_active_provider(config.API_BASE)
                    all_mems = memory.get_all_memories(limit=100)
                    cron_tasks = cron_scheduler.list_tasks()
                    render_status_card(
                        model_name=llm.model,
                        provider_name=active_prov.name,
                        session_id=agent.session_id,
                        tools_count=len(tools),
                        skills_count=len(skills),
                        mem_count=len(all_mems),
                        cron_count=len(cron_tasks),
                        mode_id=agent.mode,
                    )
                    continue
                elif cmd in ("/config", "/env", "/settings"):
                    cfg_dict = {
                        "Agent Mode": agent.mode.upper(),
                        "Active Model": llm.model,
                        "Inference API Base": config.API_BASE,
                        "API Key": config.API_KEY,
                        "Sampling Temperature": config.TEMPERATURE,
                        "Max ReAct Loop Steps": config.MAX_STEPS,
                        "Working Directory": str(config.ROOT_DIR),
                        "SQLite Memory DB": str(config.MEMORY_DB_PATH),
                        "Learned Skills Path": skill_manager.get_search_paths_summary(),
                        "Persona SOUL Path": str(config.SOUL_PATH),
                    }
                    render_config_table(cfg_dict)
                    continue
                elif cmd in ("/sessions", "/history"):
                    sess_list = memory.list_sessions(limit=15)
                    render_sessions_table(sess_list, agent.session_id)
                    continue
                elif cmd in ("/resume", "/restore"):
                    parts = text.split()
                    if len(parts) > 1:
                        target_id = parts[1].strip()
                        current_session[0] = target_id
                        agent.session_id = target_id
                        history = memory.get_session_history(target_id)
                        sess_meta = memory.get_session(target_id) if hasattr(memory, "get_session") else None
                        sess_title = (sess_meta or {}).get("title") or ""
                        render_resumed_history(history, target_id, title=sess_title)
                    else:
                        await interactive_resume_session(memory, current_session, agent)
                    continue
                elif cmd in ("/rename",):
                    new_title = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
                    if not new_title:
                        console.print("  [yellow]Usage: /rename <session title>[/yellow]\n")
                    elif memory.rename_session(agent.session_id, new_title):
                        console.print(f"\n  [bold #22c55e]✔ Renamed session #{agent.session_id} →[/bold #22c55e] [bold #00ffd7]{new_title}[/bold #00ffd7]\n")
                    else:
                        console.print("  [red]Could not rename session.[/red]\n")
                    continue
                elif cmd in ("/mcp", "/servers"):
                    parts = text.strip().split()
                    sub = parts[1].lower() if len(parts) > 1 else ""
                    if sub == "add":
                        await interactive_mcp_add(session, mcp_manager, registry)
                        tools = registry.get_all()
                    elif sub in ("remove", "rm", "del") and len(parts) > 2:
                        target_name = parts[2].strip()
                        if await mcp_manager.remove_server(target_name, registry):
                            tools = registry.get_all()
                            console.print(f"\n  [bold #22c55e]✔ Removed MCP server '{target_name}'.[/bold #22c55e]\n")
                        else:
                            console.print(f"\n  [yellow]MCP server '{target_name}' not found.[/yellow]\n")
                    elif sub == "reload":
                        console.print("\n  [dim cyan]⠋ Reloading MCP servers...[/dim cyan]")
                        await mcp_manager.reload(registry)
                        tools = registry.get_all()
                        render_mcp_table(mcp_manager.get_status())
                    else:
                        render_mcp_table(mcp_manager.get_status())
                    continue
                elif cmd in ("/plugins", "/plugin"):
                    render_plugins_table(plugin_manager.list_plugins())
                    continue
                elif cmd == "/github":
                    from nolthira.github_app.commands import handle_github_command, HELP_TEXT
                    gh_args = text.strip().split()[1:]
                    if gh_args and gh_args[0].lower() == "mcp":
                        from nolthira.github_app import mcp as gh_mcp
                        if len(gh_args) > 1 and gh_args[1].lower() == "status":
                            for _line in gh_mcp.status_lines(mcp_manager):
                                console.print(f"  {_line}")
                            console.print()
                        else:
                            async def _gh_mcp_say(msg: str) -> None:
                                console.print(f"  {msg}")
                            console.print()
                            if await gh_mcp.setup(mcp_manager, registry, _gh_mcp_say):
                                tools = registry.get_all()
                            console.print()
                        continue
                    _gh_replies = []
                    async def _gh_send(t):
                        _gh_replies.append(t)
                    await handle_github_command(gh_args, _gh_send)
                    output_text = "\n\n".join(_gh_replies) if _gh_replies else HELP_TEXT
                    from rich.markdown import Markdown
                    console.print(Markdown(output_text))
                    continue
                elif cmd in ("/team", "/ai-team"):
                    from nolthira.team.commands import HELP_TEXT as TEAM_HELP
                    from nolthira.team.ui import run_team_with_ui
                    from nolthira.team.agent import BUILTIN_ROLES_BY_ID, BUILTIN_ROLES
                    from nolthira.team.manager import PRESET_TEAMS, TeamManager, auto_mode
                    from rich.markdown import Markdown

                    team_args = text.strip().split()[1:]

                    if not team_args or team_args[0].lower() in ("help", "--help"):
                        console.print(Markdown(TEAM_HELP))
                        continue

                    sub_t = team_args[0].lower()

                    if sub_t == "roles":
                        console.print("\n  [bold #00ffd7]👥 AI-Team Roles[/bold #00ffd7]\n")
                        for role in BUILTIN_ROLES:
                            console.print(f"    {role.emoji}  [bold #38bdf8]{role.id:<12}[/bold #38bdf8] [dim]→[/dim]  {role.description}")
                        console.print()
                        continue

                    if sub_t == "presets":
                        console.print("\n  [bold #00ffd7]🎭 Preset Teams[/bold #00ffd7]\n")
                        for name, roles in PRESET_TEAMS.items():
                            mode_hint = auto_mode(name, [])
                            console.print(f"    [bold #38bdf8]{name:<12}[/bold #38bdf8] [dim]→[/dim]  {', '.join(roles)}  [dim]({mode_hint})[/dim]")
                        console.print()
                        continue

                    if sub_t == "roster":
                        from nolthira.team.roster import get_roster
                        console.print("\n  [bold #00ffd7]👥 Karyawan AI-Team[/bold #00ffd7]\n")
                        for emp in get_roster().all():
                            role_obj = BUILTIN_ROLES_BY_ID.get(emp.role_id)
                            title = f"{role_obj.emoji} {role_obj.name}" if role_obj else "🧭 Team Lead"
                            state_txt = "[green]bekerja[/green]" if emp.state == "working" else "[dim]standby[/dim]"
                            last = f" · terakhir: {emp.last_task}" if emp.last_task else ""
                            console.print(
                                f"    [bold #38bdf8]{emp.name:<8}[/bold #38bdf8] [dim]{emp.role_id:<10}[/dim] "
                                f"{title:<22} {state_txt} [dim]· {emp.tasks_done} tugas selesai{last}[/dim]"
                            )
                        console.print("\n  [dim]/team rename <role> <nama> untuk mengganti nama karyawan[/dim]\n")
                        continue

                    if sub_t == "rename":
                        from nolthira.team.roster import DEFAULT_NAMES, get_roster
                        if len(team_args) < 3 or team_args[1].lower() not in DEFAULT_NAMES:
                            console.print("  [yellow]Usage: /team rename <role> <nama>  (role: lead, " + ", ".join(BUILTIN_ROLES_BY_ID) + ")[/yellow]\n")
                            continue
                        emp = get_roster().rename(team_args[1].lower(), " ".join(team_args[2:]))
                        console.print(f"\n  [bold #22c55e]✔ {emp.role_id} sekarang bernama {emp.name}.[/bold #22c55e]\n")
                        continue

                    if sub_t == "open":
                        import webbrowser
                        from nolthira.team.server import state as _dash_state
                        url = f"http://127.0.0.1:{_dash_state.port}"
                        webbrowser.open(url)
                        console.print(f"\n  [bold #14f1d9]Opened AI-Team dashboard:[/bold #14f1d9] {url}\n")
                        continue

                    if sub_t == "stop":
                        from nolthira.team.server import state as _dash_state
                        stopped = await _dash_state.stop_active_run()
                        msg = "Stopped active AI-Team mission." if stopped else "No active AI-Team mission running."
                        console.print(f"\n  [yellow]{msg}[/yellow]\n")
                        continue

                    if sub_t == "ask":
                        if len(team_args) < 3:
                            console.print("  [yellow]Usage: /team ask <role_id> <task>[/yellow]\n")
                            continue
                        role_id = team_args[1].lower()
                        task_text = " ".join(team_args[2:])
                        if role_id not in BUILTIN_ROLES_BY_ID:
                            console.print(f"  [red]Unknown role `{role_id}`. Run /team roles.[/red]\n")
                            continue
                        role = BUILTIN_ROLES_BY_ID[role_id]
                        console.print(f"\n  {role.emoji} [bold cyan]{role.name}[/bold cyan] working with tools…\n")
                        _tm = TeamManager(
                            llm_client=llm,
                            memory=memory,
                            skill_manager=skill_manager,
                            root_dir=config.ROOT_DIR,
                            parent_registry=registry,
                        )
                        _run = await _tm.run_single(task_text, role_id)
                        result = _run.results.get(role_id, "No output.")
                        console.rule(f"{role.emoji} [bold #38bdf8]{role.name}[/bold #38bdf8]", style="#334155")
                        console.print(Markdown(result))
                        console.print()
                        continue

                    if sub_t == "run":
                        rest = team_args[1:]
                        preset = "dev"
                        mode_override = None   # None = auto-detect
                        custom_roles = []
                        task_parts = []
                        use_web = True
                        i = 0
                        while i < len(rest):
                            tok = rest[i].lower()
                            if tok == "--preset" and i + 1 < len(rest):
                                preset = rest[i + 1].lower()
                                i += 2
                            elif tok == "--parallel":
                                mode_override = "parallel"
                                i += 1
                            elif tok in ("--pipeline", "--sequential"):
                                mode_override = "sequential"
                                i += 1
                            elif tok == "--roles" and i + 1 < len(rest):
                                custom_roles = [r.strip() for r in rest[i + 1].split(",") if r.strip()]
                                i += 2
                            elif tok == "--no-web":
                                use_web = False
                                i += 1
                            else:
                                task_parts.append(rest[i])
                                i += 1
                        task_text = " ".join(task_parts).strip()
                        if not task_text:
                            console.print("  [yellow]Provide a task. Example: /team run build a login API[/yellow]\n")
                            continue
                        if custom_roles:
                            invalid = [r for r in custom_roles if r not in BUILTIN_ROLES_BY_ID]
                            if invalid:
                                console.print(f"  [red]Unknown roles: {', '.join(invalid)}[/red]\n")
                                continue
                            roles_to_run = custom_roles
                        else:
                            roles_to_run = PRESET_TEAMS.get(preset)
                            if not roles_to_run:
                                console.print(f"  [red]Unknown preset `{preset}`. Available: {', '.join(PRESET_TEAMS)}[/red]\n")
                                continue

                        mode = mode_override or auto_mode(preset, custom_roles)
                        await run_team_with_ui(
                            task=task_text,
                            roles=roles_to_run,
                            mode=mode,
                            llm_client=llm,
                            preset=preset,
                            memory=memory,
                            skill_manager=skill_manager,
                            root_dir=config.ROOT_DIR,
                            parent_registry=registry,
                            use_dashboard_state=use_web,
                        )
                        continue

                    # Unknown subcommand — show help
                    console.print(Markdown(TEAM_HELP))
                    continue
                elif cmd in ("/gateway", "/gateways", "/bot"):
                    parts = text.strip().split()
                    sub = parts[1].lower() if len(parts) > 1 else "status"
                    target = parts[2].lower() if len(parts) > 2 else "all"
                    if sub == "setup":
                        await interactive_gateway_setup(session, env_path)
                    elif sub in ("start", "status", "stop", "restart"):
                        from .gateways.daemon import GatewayDaemonManager
                        daemon = GatewayDaemonManager()
                        if sub in ("stop", "restart"):
                            # Also stop any gateway left running inside an older interactive process.
                            await gateway_manager.stop_gateway(target)
                        result = getattr(daemon, sub)(target)
                        console.print(f"\n  [bold #00ffd7]Gateway {sub.title()} · {target}[/bold #00ffd7]")
                        for platform, status in result.items():
                            style = "green" if status in ("started", "already_running", "running") else (
                                "yellow" if status == "not_configured" else (
                                    "dim" if status in ("stopped", "not_running") else "red"
                                )
                            )
                            state = daemon._read_state(platform)
                            pid = f" [dim](PID {state.get('pid')})[/dim]" if state and status in ("started", "already_running", "running") else ""
                            console.print(f"  [{style}]● {platform:<9} {status}[/{style}]{pid}")
                        if sub in ("start", "restart"):
                            console.print(f"  [dim]Logs: {daemon.log_dir}[/dim]")
                        console.print()
                    else:
                        console.print("  [dim]Usage: /gateway setup|start|status|stop|restart [all|telegram|discord|whatsapp|slack|email][/dim]\n")
                    continue
                elif cmd in ("/security", "/safe", "/guard"):
                    render_security_card()
                    continue
                elif cmd in ("/computer", "/gui", "/screen"):
                    parts = text.strip().split()
                    subaction = parts[1].lower() if len(parts) > 1 else "status"
                    if subaction in ("screenshot", "shot"):
                        comp_tool = tools.get("computer")
                        if comp_tool:
                            console.print("\n  [dim cyan]⠋ Capturing desktop screenshot...[/dim cyan]")
                            res = await comp_tool.execute(action="screenshot")
                            console.print(f"  [bold #00ffd7]📸 Computer Screen:[/bold #00ffd7] {res}\n")
                        else:
                            console.print("\n  [red]Computer tool is not available in registry.[/red]\n")
                    else:
                        render_computer_card()
                    continue
                elif cmd in ("/skills", "/skill"):
                    render_skills_table(skill_manager.load_all_skills())
                    continue
                elif cmd in ("/todo",):
                    parts_todo = text.strip().split(maxsplit=3)
                    action_todo = parts_todo[1].lower() if len(parts_todo) > 1 else "list"
                    todo_tool = registry.get("todo")
                    if not todo_tool:
                        console.print("  [yellow]The todo tool is disabled in the active toolset profile.[/yellow]\\n")
                        continue

                    try:
                        if action_todo == "add":
                            if len(parts_todo) < 3:
                                console.print("  [yellow]Usage: /todo add <task title>[/yellow]\\n")
                                continue
                            result_todo = await todo_tool.execute(action="add", title=parts_todo[2])
                        elif action_todo in ("start", "block", "complete", "remove"):
                            if len(parts_todo) < 3:
                                console.print(f"  [yellow]Usage: /todo {action_todo} <task-id>[/yellow]\\n")
                                continue
                            task_id_todo = parts_todo[2]
                            if action_todo == "start":
                                result_todo = await todo_tool.execute(action="update", task_id=task_id_todo, status="in_progress")
                            elif action_todo == "block":
                                result_todo = await todo_tool.execute(action="update", task_id=task_id_todo, status="blocked")
                            else:
                                result_todo = await todo_tool.execute(action=action_todo, task_id=task_id_todo)
                        elif action_todo == "update":
                            if len(parts_todo) < 4:
                                console.print("  [yellow]Usage: /todo update <task-id> <new title>[/yellow]\\n")
                                continue
                            result_todo = await todo_tool.execute(action="update", task_id=parts_todo[2], title=parts_todo[3])
                        elif action_todo == "list":
                            result_todo = await todo_tool.execute(action="list")
                        else:
                            console.print("  [yellow]Usage: /todo [list|add <title>|start <id>|block <id>|complete <id>|update <id> <title>|remove <id>][/yellow]\\n")
                            continue

                        if isinstance(result_todo, dict) and result_todo.get("error"):
                            console.print(f"  [bold red]Todo error:[/bold red] {result_todo['error']}\\n")
                        elif action_todo == "list":
                            from rich.table import Table
                            todo_table = Table(title=f"Task Plan · Session {agent.session_id}", show_lines=False)
                            todo_table.add_column("ID", style="cyan", no_wrap=True)
                            todo_table.add_column("Status", style="green", no_wrap=True)
                            todo_table.add_column("Priority", no_wrap=True)
                            todo_table.add_column("Task")
                            for task_item in result_todo.get("tasks", []):
                                status_style = "green" if task_item["status"] == "completed" else ("yellow" if task_item["status"] == "blocked" else "cyan")
                                todo_table.add_row(
                                    task_item["id"],
                                    f"[{status_style}]{task_item['status']}[/{status_style}]",
                                    task_item["priority"],
                                    task_item["title"],
                                )
                            if result_todo.get("tasks"):
                                console.print(todo_table)
                            else:
                                console.print("  [dim]No tasks in this session. Use /todo add <task title>.[/dim]")
                            summary_todo = result_todo.get("summary", {})
                            console.print(
                                f"  [dim]Remaining: {result_todo.get('remaining', 0)} · "
                                f"Completed: {summary_todo.get('completed', 0)}\\n[/dim]"
                            )
                        else:
                            console.print(f"  [bold #22c55e]✔ Todo {action_todo} updated.[/bold #22c55e]\\n")
                    except Exception as exc:
                        console.print(f"  [bold red]Todo command failed:[/bold red] {exc}\\n")
                    continue
                elif cmd in ("/memory", "/mem"):
                    parts_mem = text.strip().split(maxsplit=3)
                    action_mem = parts_mem[1].lower() if len(parts_mem) > 1 else "list"
                    if action_mem in ("proposals", "queue"):
                        proposals = memory.list_memory_proposals(status="pending", limit=30)
                        if not proposals:
                            console.print("\n  [dim]No pending memory proposals.[/dim]\n")
                        else:
                            console.print(f"\n  [bold #38bdf8]Pending Memory Proposals ({len(proposals)})[/bold #38bdf8]")
                            for item in proposals:
                                console.print(
                                    f"  [bold]#{item['id']} · {item['key']}[/bold] [dim]({item['category']} · {item['source']} · confidence {item['confidence']})[/dim]\n"
                                    f"    {item['content']}\n"
                                    f"    [dim]Evidence: {item.get('evidence') or 'not supplied'}[/dim]"
                                )
                            console.print("\n  [dim]/memory review <id> approve|reject [reason][/dim]\n")
                    elif action_mem == "observations":
                        observations = memory.list_learning_observations(status="observed", limit=30)
                        if not observations:
                            console.print("\n  [dim]No unreviewed learning observations.[/dim]\n")
                        else:
                            console.print(f"\n  [bold #38bdf8]Learning Observations ({len(observations)})[/bold #38bdf8]")
                            for item in observations:
                                console.print(
                                    f"  [bold]#{item['id']} · {item['event_type']} · {item['subject']}[/bold]\n"
                                    f"    {item['observation']}\n"
                                    f"    [dim]Task: {item['task_context']}[/dim]"
                                )
                            console.print("\n  [dim]Promote only after verifying a reusable fix: record_learning with observation_id. Or /memory dismiss <id> [reason].[/dim]\n")
                    elif action_mem == "review" and len(parts_mem) >= 3 and not parts_mem[2].isdigit():
                        console.print("  [yellow]Usage: /memory review <id> approve|reject [reason][/yellow]\n")
                    elif action_mem == "review" and len(parts_mem) >= 3:
                        proposal_id = int(parts_mem[2])
                        decision = parts_mem[3].split(maxsplit=1)[0].lower() if len(parts_mem) > 3 else ""
                        reason = parts_mem[3].split(maxsplit=1)[1] if len(parts_mem) > 3 and " " in parts_mem[3] else ""
                        try:
                            changed = memory.review_memory_proposal(
                                proposal_id=proposal_id,
                                decision=decision,
                                reviewer="user",
                                reason=reason,
                            )
                            console.print(
                                f"\n  [bold #22c55e]✔ Proposal #{proposal_id} reviewed: {decision}.[/bold #22c55e]\n"
                                if changed else
                                f"\n  [yellow]Proposal #{proposal_id} is missing or already reviewed.[/yellow]\n"
                            )
                        except ValueError as exc:
                            console.print(f"\n  [red]{exc}[/red]\n")
                    elif action_mem == "dismiss" and len(parts_mem) >= 3 and parts_mem[2].isdigit():
                        reason = parts_mem[3] if len(parts_mem) > 3 else "Dismissed from CLI."
                        changed = memory.dismiss_learning_observation(int(parts_mem[2]), reason=reason)
                        console.print(
                            f"\n  [bold #22c55e]✔ Observation #{parts_mem[2]} dismissed.[/bold #22c55e]\n"
                            if changed else
                            f"\n  [yellow]Observation #{parts_mem[2]} is missing or already reviewed.[/yellow]\n"
                        )
                    else:
                        render_memories_table(memory.get_all_memories(limit=25))
                        console.print("  [dim]/memory proposals · /memory observations · /memory review <id> approve|reject · /memory dismiss <id>[/dim]\n")
                    continue
                elif cmd in ("/cron", "/tasks"):
                    parts = text.strip().split()
                    sub = parts[1].lower() if len(parts) > 1 else ""
                    if sub == "run" and len(parts) > 2 and parts[2].isdigit():
                        tid = int(parts[2])
                        console.print(f"\n  [dim cyan]⠋ Executing cron task #{tid} now...[/dim cyan]")
                        res = await cron_scheduler.run_task_now(tid, _cron_executor, on_complete=_cron_notify)
                        if res is None:
                            console.print(f"  [red]Cron task #{tid} not found.[/red]\n")
                        else:
                            console.print(f"  [bold #22c55e]✔ Cron #{tid} complete:[/bold #22c55e]\n{res[:600]}\n")
                    elif sub == "pause" and len(parts) > 2 and parts[2].isdigit():
                        ok = cron_scheduler.pause_task(int(parts[2]))
                        console.print(f"\n  {'[yellow]⏸ Paused[/yellow]' if ok else '[red]Not found[/red]'} task #{parts[2]}\n")
                    elif sub == "resume" and len(parts) > 2 and parts[2].isdigit():
                        ok = cron_scheduler.resume_task(int(parts[2]))
                        console.print(f"\n  {'[green]▶ Resumed[/green]' if ok else '[red]Not found[/red]'} task #{parts[2]}\n")
                    elif sub == "cancel" and len(parts) > 2 and parts[2].isdigit():
                        ok = cron_scheduler.cancel_task(int(parts[2]))
                        console.print(f"\n  {'[dim]✖ Cancelled[/dim]' if ok else '[red]Not found[/red]'} task #{parts[2]}\n")
                    else:
                        render_cron_table(cron_scheduler.list_tasks())
                    continue
                elif cmd in ("/update", "/upgrade"):
                    parts = text.strip().split()
                    if len(parts) > 1 and parts[1].lower() in ("check", "status"):
                        console.print("\n  [dim cyan]⠋ Checking GitHub for updates...[/dim cyan]")
                        up_info = await check_for_update(force=True)
                        render_update_card(up_info)
                    else:
                        await perform_update(console)
                    continue
                elif cmd in ("/setup", "/onboarding"):
                    await interactive_onboarding_setup(session, llm, agent, env_path)
                    ui_controller.update_model(llm.model)
                    ui_controller.update_mode(agent.mode)
                    continue
                elif cmd in ("/sandbox",):
                    parts = text.strip().split()
                    sub = parts[1].lower() if len(parts) > 1 else "status"
                    if sub in ("local", "docker", "ssh"):
                        config.EXEC_BACKEND = sub
                        os.environ["NOLTHIRA_EXEC_BACKEND"] = sub
                        ProviderManager.update_env_file({"NOLTHIRA_EXEC_BACKEND": sub}, env_path)
                        console.print(f"\n  [bold #22c55e]✔ Execution sandbox backend set to:[/bold #22c55e] [bold #00ffd7]{sub}[/bold #00ffd7]\n")
                    else:
                        console.print(f"\n  [bold #00ffd7]🛡 Terminal Execution Sandbox[/bold #00ffd7]")
                        console.print(f"    Backend:      [bold #22c55e]{config.EXEC_BACKEND}[/bold #22c55e]")
                        console.print(f"    Docker Image: [white]{config.DOCKER_IMAGE}[/white]")
                        console.print(f"    SSH Host:     [white]{config.SSH_HOST or '(not set)'}[/white]")
                        console.print("    [dim]Usage: /sandbox [local|docker|ssh][/dim]\n")
                    continue
                elif cmd in ("/mascot",):
                    from .ui.mascot import (
                        build_piko_renderable,
                        detect_graphics_protocol,
                        encode_iterm2_image,
                        encode_kitty_image,
                        encode_sixel_image,
                        render_mascot_png_bytes,
                    )
                    parts = text.strip().split()
                    sub = parts[1].lower() if len(parts) > 1 else ""
                    if sub in ("chibi", "piko"):
                        os.environ["NOLTHIRA_MASCOT"] = sub
                        ProviderManager.update_env_file({"NOLTHIRA_MASCOT": sub}, env_path)
                        console.print(f"\n  [bold #22c55e]✔ Mascot:[/bold #22c55e] [bold #00ffd7]{sub}[/bold #00ffd7]")
                        if sub == "chibi":
                            from .ui import chibi
                            width = getattr(console, "width", 100) or 100
                            size = chibi.chibi_size(width)
                            if size:
                                console.print(chibi.render_chibi_text("idle", 0, size))
                            else:
                                console.print(f"  [#f59e0b]Terminal too small for chibi ({width}x{chibi.terminal_lines()}, needs {chibi.MIN_WIDTH}x{chibi.MIN_HEIGHT}); Piko is shown until it is bigger.[/#f59e0b]")
                        console.print()
                    elif sub in ("auto", "pixel", "kitty", "iterm2", "sixel"):
                        os.environ["NOLTHIRA_MASCOT_MODE"] = sub
                        console.print(f"\n  [bold #22c55e]✔ Mascot renderer mode:[/bold #22c55e] [bold #00ffd7]{sub}[/bold #00ffd7] (active: {detect_graphics_protocol(sub)})\n")
                    else:
                        proto = detect_graphics_protocol()
                        console.print(f"\n  [bold #00ffd7]◈ Mascot Preview[/bold #00ffd7] [dim](mode: {proto})[/dim]\n")
                        if proto in ("kitty", "iterm2", "sixel") and sub == "native":
                            png = render_mascot_png_bytes(0, 0.0, "think", scale=5)
                            seq = encode_kitty_image(png) if proto == "kitty" else (encode_iterm2_image(png) if proto == "iterm2" else encode_sixel_image(0, 0.0, "think", scale=3))
                            sys.stdout.write("  " + seq + "\n")
                            sys.stdout.flush()
                        else:
                            console.print(build_piko_renderable(0, 1.2, "Thinking & coordinating...", llm.model, getattr(console, "width", 100) or 100, agent.mode))
                            console.print()
                            console.print(build_piko_renderable(4, 3.5, "Executing write_file...", llm.model, getattr(console, "width", 100) or 100, agent.mode))
                            console.print("  [dim]Tip: /mascot [chibi|piko] · /mascot [auto|pixel|kitty|iterm2|sixel] · /mascot native[/dim]\n")
                    continue
                elif cmd in ("/clear", "/cls"):
                    os.system("cls" if os.name == "nt" else "clear")
                    active_provider = ProviderManager.detect_active_provider(config.API_BASE)
                    up_info = None
                    try:
                        up_info = await check_for_update(force=False)
                    except Exception:
                        pass
                    render_banner(
                        model_name=llm.model,
                        session_id=agent.session_id,
                        skills_count=len(skills),
                        tools_count=len(tools),
                        provider_name=active_provider.name,
                        animate=True,
                        update_info=up_info,
                        mode_id=agent.mode,
                    )
                    continue
                elif cmd.startswith("/new"):
                    new_id = os.urandom(4).hex()
                    custom_title = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
                    current_session[0] = new_id
                    agent.session_id = new_id
                    if custom_title:
                        memory.create_session(new_id, title=custom_title)
                    else:
                        memory.create_session(new_id, title=f"Session {new_id}")
                    console.print("\n  [dim cyan]⠋ Initializing clean context session...[/dim cyan]")
                    await asyncio.sleep(0.2)
                    title_note = f" '{custom_title}'" if custom_title else " (auto-named on first prompt)"
                    console.print(f"  [bold #22c55e]✨ Fresh session activated:[/bold #22c55e] [bold #00ffd7]{new_id}[/bold #00ffd7] [dim]{title_note}[/dim]\n")
                    continue
                else:
                    console.print(f"  [red]Unknown command:[/red] {text}. Type [bold #00ffd7]/[/bold #00ffd7] for command palette.\n")
                    continue

            # Check if API key is configured
            if (llm.token_provider is None) and (not config.API_KEY or config.API_KEY == "your_api_key_here"):
                active_prov = ProviderManager.detect_active_provider(config.API_BASE)
                if not active_prov.is_local:
                    console.print(
                        f"\n  [bold yellow]Notice:[/bold yellow] No API Key set for [bold]{active_prov.name}[/bold].\n"
                        "  Type [bold #00ffd7]/provider[/bold #00ffd7] to connect your API key, or edit [bold].env[/bold].\n"
                    )

            # TEAM mode: every task goes to the permanent AI-Team employees.
            if agent.mode == "team":
                from nolthira.team.manager import PRESET_TEAMS, auto_mode, pick_preset
                from nolthira.team.ui import run_team_with_ui
                _preset = pick_preset(text)
                await run_team_with_ui(
                    task=text,
                    roles=PRESET_TEAMS[_preset],
                    mode=auto_mode(_preset, []),
                    llm_client=llm,
                    preset=_preset,
                    memory=memory,
                    skill_manager=skill_manager,
                    root_dir=config.ROOT_DIR,
                    parent_registry=registry,
                )
                continue

            # Background non-blocking ReAct execution so composer stays active (Redirect / Steer / Queue)
            ui_controller.reset_turn_clock()
            if runtime.is_busy:
                await runtime.redirect(text)
            else:
                runtime.start_turn(text)

        except (KeyboardInterrupt, EOFError):
            if runtime.is_busy:
                await runtime.interrupt(reason="stop")
            ui_controller.stop_status()
            await cron_scheduler.stop_runner()
            await gateway_manager.stop_gateway("all")
            await mcp_manager.stop_all()
            console.print("\n  [yellow]Session interrupted. Goodbye![/yellow]\n")
            break
        except Exception as e:
            ui_controller.stop_status()
            console.print(f"\n  [bold red]Error:[/bold red] {str(e)}\n")

async def _watch_interrupt_keys(target_task: asyncio.Task, stop_evt: asyncio.Event):
    """Watch for standalone Esc / Ctrl+C keypresses while agent is running (Windows console)."""
    if sys.platform != "win32":
        return
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return
        import msvcrt
    except Exception:
        return

    while not stop_evt.is_set() and not target_task.done():
        try:
            if msvcrt.kbhit():
                ch = msvcrt.getch()
                if ch == b"\x03":
                    if not target_task.done():
                        target_task.cancel()
                    return
                if ch == b"\x1b":
                    await asyncio.sleep(0.015)
                    if msvcrt.kbhit():
                        # Escape sequence (e.g. arrow key), drain trailing bytes
                        while msvcrt.kbhit():
                            msvcrt.getch()
                    else:
                        if not target_task.done():
                            target_task.cancel()
                        return
        except Exception:
            return
        await asyncio.sleep(0.06)


async def _run_interruptible_agent(agent: NolthiraAgent, text: str, ui_controller: AgentUIController, console_out):
    """Run agent.run(text) with Ctrl+C and Esc interruption that stops the AI without exiting CLI."""
    loop = asyncio.get_running_loop()
    agent_task = asyncio.create_task(agent.run(text))
    stop_evt = asyncio.Event()
    key_task = asyncio.create_task(_watch_interrupt_keys(agent_task, stop_evt))

    def _trigger_cancel():
        if not agent_task.done():
            agent_task.cancel()

    used_loop_sig = False
    prev_sigint = None
    try:
        try:
            loop.add_signal_handler(signal.SIGINT, _trigger_cancel)
            used_loop_sig = True
        except (NotImplementedError, RuntimeError):
            prev_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(_trigger_cancel))

        ui_controller.start_thinking()
        try:
            await agent_task
        except asyncio.CancelledError:
            ui_controller.finish_stream()
            console_out.print("\n  [bold #f59e0b]⚡ Interrupted by user — AI stopped.[/bold #f59e0b] [dim](Session preserved)[/dim]\n")
        finally:
            ui_controller.finish_stream()
    finally:
        stop_evt.set()
        if not key_task.done():
            key_task.cancel()
            try:
                await key_task
            except (asyncio.CancelledError, Exception):
                pass
        if used_loop_sig:
            try:
                loop.remove_signal_handler(signal.SIGINT)
            except Exception:
                pass
        elif prev_sigint is not None:
            try:
                signal.signal(signal.SIGINT, prev_sigint)
            except Exception:
                pass


def _install_win_proactor_pipe_fix() -> None:
    """Suppress benign CPython Windows ProactorEventLoop closed-pipe __del__ ValueError at interpreter shutdown."""
    if sys.platform != "win32":
        return
    try:
        from asyncio import proactor_events
        orig_del = getattr(proactor_events._ProactorBasePipeTransport, "__del__", None)
        if orig_del and not getattr(orig_del, "_nolthira_safe", False):
            def _safe_del(self, _orig=orig_del):
                try:
                    _orig(self)
                except (ValueError, RuntimeError):
                    pass
            _safe_del._nolthira_safe = True
            proactor_events._ProactorBasePipeTransport.__del__ = _safe_del
    except Exception:
        pass


def main():
    _install_win_proactor_pipe_fix()
    asyncio.run(main_async())

if __name__ == "__main__":
    main()

