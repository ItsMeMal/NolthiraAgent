import os
import asyncio
from pathlib import Path
from urllib.parse import urlparse
from typing import Optional, List, Dict, Any
from rich.console import Console
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.application import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout, HSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style

from ..providers.manager import ProviderManager, ProviderProfile, ModelInfo, PROVIDERS, parse_context_window_tokens
from ..providers.nexus_route_oauth import NexusRouteOAuth
from ..providers.store import ProviderConfigStore
from ..core.modes import AGENT_MODES, MODE_ORDER, get_mode
from ..config import config

console = Console()

SLASH_COMMANDS = [
    ("/mode", "Switch AI Agent mode: auto, plan, code, ask, turbo (Shift+Tab)", "Mode"),
    ("/stop", "Interrupt the active agent turn without exiting", "Runtime"),
    ("/steer", "Inject a steering instruction into active turn (/steer <instruction>)", "Runtime"),
    ("/redirect", "Interrupt active turn cleanly and redirect (/redirect <prompt>)", "Runtime"),
    ("/queue", "Inspect or clear queued follow-up prompts (/queue [clear])", "Runtime"),
    ("/models", "Select or search AI models (interactive arrow-key menu)", "Models"),
    ("/model", "Alias for /models", "Models"),
    ("/provider", "Select, add, edit, test, or remove provider profiles", "Provider"),
    ("/connect", "Alias for /provider", "Provider"),
    ("/tokens", "Show last request/session token usage and context remaining", "Utility"),
    ("/usage", "Alias for /tokens", "Utility"),
    ("/auth", "Manage account login (/auth logout)", "Provider"),
    ("/tools", "Inspect all active autonomous tools and their capabilities", "Tools"),
    ("/status", "Display agent system diagnostics and active telemetry", "Status"),
    ("/mcp", "Manage MCP servers — status, /mcp add, /mcp reload, /mcp remove <name>", "Tools"),
    ("/plugins", "View loaded modular plugins from plugins/ directory", "Plugins"),
    ("/github", "GitHub App — repos, PRs, issues, diff, comment, review (/github help)", "GitHub"),
    ("/team", "AI-Team — spawn & manage a team of specialized AI sub-agents (/team help)", "Team"),
    ("/gateway", "Configure or run Telegram, Discord & WhatsApp gateways (/gateway setup|start|stop)", "Gateway"),
    ("/bot", "Alias for /gateway", "Gateway"),
    ("/security", "View security guardrails, command sandbox & safety policy", "Security"),
    ("/computer", "Inspect GUI automation status or capture screenshot (/computer screenshot)", "Computer"),
    ("/update", "Check for updates and upgrade Nolthira Agent from GitHub", "System"),
    ("/upgrade", "Alias for /update", "System"),
    ("/skills", "View loaded dynamic skills & learned procedures", "Skills"),
    ("/memory", "Inspect persistent facts stored in SQLite FTS5", "Memory"),
    ("/todo", "Track session-scoped task plans and coding progress (/todo add|start|block|complete|remove)", "Background"),
    ("/cron", "View scheduled background jobs and automations", "Background"),
    ("/sessions", "List past conversation sessions stored in SQLite", "Session"),
    ("/resume", "Browse and resume past conversation session (interactive arrow-key menu)", "Session"),
    ("/rename", "Rename current conversation session (/rename <title>)", "Session"),
    ("/config", "View active runtime settings and configuration", "Utility"),
    ("/setup", "Interactive onboarding wizard (provider, model, mode, sandbox, gateway)", "Utility"),
    ("/sandbox", "Switch execution backend: local, docker, or ssh (/sandbox status)", "Security"),
    ("/mascot", "Preview or configure Piko mascot mode (auto|pixel|kitty|iterm2|sixel)", "Utility"),
    ("/new", "Start a new clean session context", "Session"),
    ("/clear", "Clear terminal screen and show banner", "Utility"),
    ("/help", "Display command palette", "Utility"),
    ("exit", "Exit Nolthira Agent CLI", "Utility"),
    ("quit", "Exit Nolthira Agent CLI", "Utility"),
]

class NolthiraCommandCompleter(Completer):
    """Real-time autocompletion menu when typing slash commands."""
    def get_completions(self, document, complete_event):
        text = document.text_before_cursor.lstrip()
        if text.startswith("/"):
            for cmd, desc, category in SLASH_COMMANDS:
                if cmd.startswith(text):
                    yield Completion(
                        text=cmd,
                        start_position=-len(text),
                        display=f"{cmd:<12}",
                        display_meta=f"[{category}] {desc}"
                    )
        elif text == "":
            for cmd, desc, category in SLASH_COMMANDS:
                if cmd.startswith("/"):
                    yield Completion(
                        text=cmd,
                        start_position=0,
                        display=f"{cmd:<12}",
                        display_meta=f"[{category}] {desc}"
                    )

def render_command_palette():
    """Render a clean, unboxed command palette grouped by domain."""
    categories = {
        "◈ Agent Mode & Models": [c for c in SLASH_COMMANDS if c[2] in ("Mode", "Models", "Provider")],
        "🌐 Messaging Gateways": [c for c in SLASH_COMMANDS if c[2] == "Gateway"],
        "🐙 GitHub App": [c for c in SLASH_COMMANDS if c[2] == "GitHub"],
        "👥 AI-Team": [c for c in SLASH_COMMANDS if c[2] == "Team"],
        "🛠 Tools & Extensibility": [c for c in SLASH_COMMANDS if c[2] in ("Tools", "Status", "Plugins")],
        "🧠 Memory & Skills": [c for c in SLASH_COMMANDS if c[2] in ("Skills", "Memory")],
        "⏰ Automations & Session": [c for c in SLASH_COMMANDS if c[2] in ("Background", "Session")],
        "🛡 Security & Settings": [c for c in SLASH_COMMANDS if c[2] in ("Security", "Utility") and not c[0].startswith("q")]
    }

    console.print()
    console.print("  [bold #00ffd7]⚡ Nolthira Command Palette[/bold #00ffd7]\n")

    for cat_title, items in categories.items():
        console.print(f"  [dim #94a3b8]{cat_title}[/dim #94a3b8]")
        for cmd, desc, _ in items:
            console.print(f"    [bold #38bdf8]{cmd:<14}[/bold #38bdf8] [dim]→[/dim]  [white]{desc}[/white]")
        console.print()

    console.print("  [dim]Tip: Type [bold #00ffd7]/[/bold #00ffd7] in prompt to see live autocomplete suggestions.[/dim]\n")

async def _run_arrow_key_provider_picker(providers: List[ProviderProfile], active_id: str) -> Optional[ProviderProfile]:
    """Interactive arrow-key selector for Providers/Routers."""
    selected_idx = [0]
    result = [None]

    # Pre-select active provider
    for i, p in enumerate(providers):
        if p.id == active_id:
            selected_idx[0] = i
            break

    kb = KeyBindings()

    @kb.add("up")
    def _(event):
        selected_idx[0] = (selected_idx[0] - 1) % len(providers)
        event.app.invalidate()

    @kb.add("down")
    def _(event):
        selected_idx[0] = (selected_idx[0] + 1) % len(providers)
        event.app.invalidate()

    @kb.add("enter")
    def _(event):
        if 0 <= selected_idx[0] < len(providers):
            result[0] = providers[selected_idx[0]]
        event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _(event):
        result[0] = None
        event.app.exit()

    def get_header():
        return [
            ("class:title", "Select default inference router:"),
            ("class:dim", "\n\n")
        ]

    def get_content():
        lines = [
            ("class:colhead", f"   {'Provider':<32} {'Default Endpoint':<42} Status\n"),
            ("class:dim", f"   {'─'*32} {'─'*42} {'─'*14}\n")
        ]

        total = len(providers)
        max_rows = 12
        cur = selected_idx[0]
        start_idx = max(0, min(cur - max_rows // 2, total - max_rows))
        end_idx = min(total, start_idx + max_rows)

        for i in range(start_idx, end_idx):
            p = providers[i]
            is_active = (p.id == active_id)
            is_sel = (i == cur)

            if is_sel:
                prefix = " ❯ "
                line_style = "class:cursor"
            elif is_active:
                prefix = "   "
                line_style = "class:active"
            else:
                prefix = "   "
                line_style = ""

            status_str = "● ACTIVE" if is_active else ""
            endpoint_str = p.default_base if p.default_base else "(Custom URL)"
            row_str = f"{prefix}{p.name:<30} {endpoint_str:<42} {status_str}\n"
            lines.append((line_style, row_str))

        hint = f"   [Showing {start_idx+1}-{end_idx} of {total} • ↑/↓ navigate • Enter choose • Esc cancel]\n"
        lines.append(("class:dim", f"\n{hint}"))
        return lines

    layout = Layout(HSplit([
        Window(FormattedTextControl(get_header), height=2),
        Window(FormattedTextControl(get_content), height=16),
    ]))

    style = Style.from_dict({
        "title": "bold #38bdf8",
        "cursor": "bold #11111b bg:#00ffd7",
        "active": "bold #22c55e",
        "colhead": "bold #94a3b8",
        "dim": "#64748b",
    })

    app = Application(layout=layout, key_bindings=kb, style=style, full_screen=False, erase_when_done=True)
    await app.run_async()
    return result[0]

async def interactive_select_provider(session: PromptSession, current_llm, env_path: Path):
    """Switch providers while preserving each provider's own endpoint, key, and model."""
    from ..providers.store import ProviderConfigStore, custom_provider_id

    store = ProviderConfigStore()
    saved_active = store.get_active_profile()
    active_profile = ProviderManager.detect_active_provider(config.API_BASE)
    active_id = saved_active.get("id") if saved_active else active_profile.id

    try:
        selected = await _run_arrow_key_provider_picker(ProviderManager.list_providers(), active_id)
    except Exception:
        selected = None

    if not selected:
        console.print("  [dim]Provider selection cancelled.[/dim]\n")
        return

    saved_profile = store.get_profile(selected.id)
    is_new_custom = selected.id == "custom"
    is_nexus_oauth = selected.id == "mallss_nexus_route"
    target_base = str((saved_profile or {}).get("api_base") or selected.default_base or "").strip()

    if is_new_custom:
        prompt_default = config.API_BASE
        custom_base = (await session.prompt_async(
            f"\n  Enter API Base URL [{prompt_default}] ❯ ", is_password=False
        )).strip()
        target_base = custom_base or prompt_default
        if not target_base:
            console.print("  [bold red]An API Base URL is required for a custom router.[/bold red]\n")
            return
        suggested_name = (urlparse(target_base).hostname or "Custom Router").split(":")[0]
        custom_name = (await session.prompt_async(
            f"  Provider name [{suggested_name}] ❯ ", is_password=False
        )).strip() or suggested_name
        provider_id = custom_provider_id(custom_name, target_base)
        selected = ProviderProfile(
            id=provider_id,
            name=custom_name,
            default_base=target_base,
            env_key="",
            description=f"Saved custom router at {target_base}",
            protocol="openai-chat-completions",
        )
        saved_profile = store.get_profile(provider_id)

    # Preserve provider-specific endpoint overrides on later visits.
    if not target_base:
        console.print("  [bold red]Provider API Base URL is empty.[/bold red]\n")
        return
    if selected.id in {"bedrock", "alibaba_model_studio", "byteplus"}:
        custom_base = (await session.prompt_async(
            f"\n  Enter API Base URL [{target_base}] (Enter to keep) ❯ ", is_password=False
        )).strip()
        if custom_base:
            target_base = custom_base

    oauth_client = NexusRouteOAuth() if is_nexus_oauth else None
    if is_nexus_oauth:
        if not oauth_client.has_session():
            console.print("  [dim]Opening Mallss Nexus Route account authorization...[/dim]")
            try:
                await oauth_client.login()
            except Exception as exc:
                console.print(f"  [bold red]Account login failed:[/bold red] {exc}\n")
                return
        target_key = ""
        auth_type = "oauth"
    else:
        # Prefer the provider's own persisted key. Only consult its dedicated
        # environment variable; never fall back to another provider's active key.
        target_key = str((saved_profile or {}).get("api_key") or "").strip()
        if not target_key and selected.env_key and selected.id != "custom" and not selected.id.startswith("custom_"):
            target_key = os.getenv(selected.env_key, "").strip()
        if not target_key and selected.id == active_id:
            target_key = str(config.API_KEY or "").strip()
        if selected.is_local:
            target_key = "ollama"
        else:
            existing_masked = (
                f"{target_key[:6]}...{target_key[-4:]}"
                if len(target_key) > 10 else (target_key or "None")
            )
            console.print(f"  [dim]Saved API Key for {selected.name}: {existing_masked}[/dim]")
            try:
                new_key = (await session.prompt_async(
                    "  Enter API Key (press Enter to keep saved key) ❯ ", is_password=True
                )).strip()
            finally:
                session.is_password = False
            if new_key:
                target_key = new_key
        auth_type = "api_key"

    target_model = str((saved_profile or {}).get("model") or "").strip()
    if not target_model and selected.curated_models:
        target_model = selected.curated_models[0].id
    config.API_BASE = target_base.rstrip("/")
    config.API_KEY = target_key
    config.MODEL = target_model
    current_llm.api_base = config.API_BASE
    current_llm.api_key = target_key
    current_llm.model = config.MODEL
    current_llm.context_window = 0
    current_llm.token_provider = oauth_client.get_access_token if oauth_client is not None else None

    # Persist in the home directory, independent of cwd/.env selection. API keys
    # remain only in the owner-only provider store, not duplicated into .env.
    store.save_profile(
        provider_id=selected.id,
        name=selected.name,
        api_base=config.API_BASE,
        api_key=target_key,
        model=config.MODEL,
        is_local=selected.is_local,
        protocol=selected.protocol,
        auth_type=auth_type,
        activate=True,
    )
    os.environ["NOLTHIRA_API_BASE"] = config.API_BASE
    os.environ["NOLTHIRA_MODEL"] = config.MODEL
    ProviderManager.update_env_file({
        "NOLTHIRA_API_BASE": config.API_BASE,
        "NOLTHIRA_MODEL": config.MODEL,
    }, env_path)

    console.print(f"\n  [dim cyan]⠋ Handshaking with {selected.name}...[/dim cyan]")
    await asyncio.sleep(0.2)
    console.print(f"  [bold #22c55e]✔ Connected to {selected.name}![/bold #22c55e] [dim]({target_base})[/dim]\n")

    if not target_model:
        console.print("  [yellow]This provider has no saved model yet; choose one before sending a request.[/yellow]\n")
        await interactive_select_model(session, current_llm, env_path, provider_override=selected)
    else:
        prompt_model = (await session.prompt_async(
            f"  Browse & select a model for {selected.name} now? [Y/n] ❯ ", is_password=False
        )).strip().lower()
        if prompt_model in ("", "y", "yes"):
            await interactive_select_model(session, current_llm, env_path, provider_override=selected)



async def interactive_manage_custom_providers(
    session: PromptSession,
    current_llm,
    env_path: Path,
    action: str = "manage",
):
    """Add, edit, test, and remove saved custom router profiles."""
    import httpx
    from ..providers.store import custom_provider_id

    store = ProviderConfigStore()
    action = (action or "manage").lower()
    if action == "manage":
        action = (await session.prompt_async(
            "  Custom routers: [a]dd / [e]dit / [t]est / [r]emove / [q]uit ❯ ",
            is_password=False,
        )).strip().lower()
        action = {"a": "add", "e": "edit", "t": "test", "r": "remove", "q": "quit"}.get(action, action)

    if action in ("quit", "q", ""):
        return

    if action == "add":
        name = (await session.prompt_async("  Provider name ❯ ", is_password=False)).strip()
        base = (await session.prompt_async("  API Base URL ❯ ", is_password=False)).strip()
        parsed = urlparse(base)
        if not name or parsed.scheme not in ("http", "https") or not parsed.netloc:
            console.print("  [red]A provider name and valid HTTP(S) API Base URL are required.[/red]\n")
            return
        provider_id = custom_provider_id(name, base)
        if store.get_profile(provider_id):
            console.print("  [yellow]That custom provider already exists. Use /provider edit.[/yellow]\n")
            return
        try:
            key = (await session.prompt_async("  API Key (optional) ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        store.save_profile(
            provider_id=provider_id,
            name=name,
            api_base=base,
            api_key=key,
            model="",
            protocol="openai-chat-completions",
            activate=False,
        )
        console.print(f"  [green]✔ Saved custom provider: {name}[/green] [dim]({provider_id})[/dim]\n")
        return

    profiles = store.list_custom_profiles()
    if not profiles:
        console.print("  [dim]No saved custom routers. Use /provider add to create one.[/dim]\n")
        return

    choices = [
        ProviderProfile(
            id=item["id"],
            name=str(item.get("name") or item["id"]),
            default_base=str(item.get("api_base") or ""),
            env_key="",
            description="Saved custom router",
            is_local=bool(item.get("is_local", False)),
            protocol=str(item.get("protocol") or "openai-chat-completions"),
        )
        for item in profiles
    ]
    selected = await _run_arrow_key_provider_picker(choices, store.get_active_provider_id() or "")
    if not selected:
        console.print("  [dim]Provider management cancelled.[/dim]\n")
        return

    profile = store.get_profile(selected.id) or {}
    if action in ("remove", "delete", "rm"):
        if store.get_active_provider_id() == selected.id:
            console.print("  [yellow]Switch to another provider before removing the active router.[/yellow]\n")
            return
        confirm = (await session.prompt_async(
            f"  Type DELETE to permanently remove {selected.name} ❯ ",
            is_password=False,
        )).strip()
        if confirm != "DELETE":
            console.print("  [dim]Removal cancelled.[/dim]\n")
            return
        store.delete_custom_profile(selected.id)
        console.print(f"  [green]✔ Removed custom provider: {selected.name}[/green]\n")
        return

    if action == "edit":
        name = (await session.prompt_async(
            f"  Provider name [{profile.get('name', selected.name)}] ❯ ",
            is_password=False,
        )).strip() or str(profile.get("name") or selected.name)
        base = (await session.prompt_async(
            f"  API Base URL [{profile.get('api_base', selected.default_base)}] ❯ ",
            is_password=False,
        )).strip() or str(profile.get("api_base") or selected.default_base)
        parsed = urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            console.print("  [red]A valid HTTP(S) API Base URL is required.[/red]\n")
            return
        try:
            key_input = (await session.prompt_async(
                "  New API Key (Enter keeps current, !clear removes) ❯ ",
                is_password=True,
            )).strip()
        finally:
            session.is_password = False
        key_value = "" if key_input == "!clear" else (key_input or None)
        updated = store.update_custom_profile(
            selected.id,
            name=name,
            api_base=base,
            api_key=key_value,
        )
        if store.get_active_provider_id() == updated["id"] or (
            updated["id"] != selected.id and store.get_active_provider_id() == updated["id"]
        ):
            config.API_BASE = updated["api_base"]
            config.API_KEY = updated["api_key"]
            config.MODEL = str(updated.get("model") or "")
            current_llm.api_base = config.API_BASE
            current_llm.api_key = config.API_KEY
            current_llm.model = config.MODEL
            current_llm.token_provider = None
            os.environ["NOLTHIRA_API_BASE"] = config.API_BASE
            os.environ["NOLTHIRA_MODEL"] = config.MODEL
            ProviderManager.update_env_file({
                "NOLTHIRA_API_BASE": config.API_BASE,
                "NOLTHIRA_MODEL": config.MODEL,
            }, env_path)
        console.print(f"  [green]✔ Updated custom provider: {updated['name']}[/green]\n")
        return

    if action == "test":
        key = str(profile.get("api_key") or "")
        if not key:
            try:
                key = (await session.prompt_async(
                    "  API Key for one-time connection test (Enter for unauthenticated) ❯ ",
                    is_password=True,
                )).strip()
            finally:
                session.is_password = False
        headers = {"Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        endpoint = str(profile.get("api_base") or "").rstrip("/") + "/models"
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                response = await client.get(endpoint, headers=headers)
            if response.status_code == 200:
                payload = response.json()
                items = payload if isinstance(payload, list) else (
                    payload.get("data") or payload.get("models") or []
                    if isinstance(payload, dict) else []
                )
                count = len(items) if isinstance(items, list) else 0
                console.print(f"  [green]✔ Connection successful: HTTP 200 · {count} models returned.[/green]\n")
            else:
                console.print(f"  [red]Connection failed: HTTP {response.status_code}.[/red] [dim]{response.text[:240]}[/dim]\n")
        except Exception as exc:
            console.print(f"  [red]Connection test failed:[/red] {type(exc).__name__}: {exc}\n")
        return

    console.print("  [yellow]Unknown provider action. Use /provider add|edit|test|remove|manage.[/yellow]\n")

async def _run_arrow_key_model_picker(
    models: List[ModelInfo],
    active_model: str,
    provider_name: str,
    health_stats: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Interactive unboxed arrow-key selector with real-time fuzzy filter and model health status."""
    filter_text = [""]
    selected_idx = [0]
    result = [None]
    total_models = len(models)
    stats = health_stats or {}
    down_excluded = int(stats.get("down_excluded", 0))

    # Pre-select current active model
    for i, m in enumerate(models):
        if m.id.lower() == (active_model or "").lower():
            selected_idx[0] = i
            break

    def get_filtered() -> List[ModelInfo]:
        q = filter_text[0].lower().strip()
        if not q:
            return models
        return [m for m in models if q in m.id.lower() or q in (m.name or "").lower() or q in m.tag.lower() or q in m.status.lower()]

    kb = KeyBindings()

    @kb.add("up")
    def _(event):
        filtered = get_filtered()
        if filtered:
            selected_idx[0] = (selected_idx[0] - 1) % len(filtered)
            event.app.invalidate()

    @kb.add("down")
    def _(event):
        filtered = get_filtered()
        if filtered:
            selected_idx[0] = (selected_idx[0] + 1) % len(filtered)
            event.app.invalidate()

    @kb.add("enter")
    def _(event):
        filtered = get_filtered()
        if filtered and 0 <= selected_idx[0] < len(filtered):
            result[0] = filtered[selected_idx[0]].id
        event.app.exit()

    @kb.add("c-r")
    def _(event):
        result[0] = "__REFRESH__"
        event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _(event):
        result[0] = None
        event.app.exit()

    @kb.add("backspace")
    def _(event):
        if filter_text[0]:
            filter_text[0] = filter_text[0][:-1]
            selected_idx[0] = 0
            event.app.invalidate()

    @kb.add("<any>")
    def _(event):
        for ch in event.data:
            if ch.isprintable():
                filter_text[0] += ch
                selected_idx[0] = 0
                event.app.invalidate()

    def get_header():
        q = filter_text[0]
        filter_display = q if q else "<type to search...>"
        filter_style = "class:filter-active" if q else "class:dim"
        active_cnt = sum(1 for m in models if m.status == "active")
        unchecked_cnt = sum(1 for m in models if m.status != "active")
        down_note = f" · {down_excluded} down skipped" if down_excluded > 0 else ""
        return [
            ("class:title", f"Select model for [{provider_name}]:"),
            ("class:dim", f"  ("),
            ("class:status-ok", f"{active_cnt} aktif"),
            ("class:dim", f" · "),
            ("class:status-unk", f"{unchecked_cnt} belum dicek"),
            ("class:status-down", down_note),
            ("class:dim", f" · Filter: "),
            (filter_style, filter_display),
            ("class:dim", f" · {total_models} models)\n\n")
        ]

    def get_content():
        filtered = get_filtered()
        if not filtered:
            return [("class:dim", f"\n   No models match '{filter_text[0]}'. Press Backspace to clear filter.\n")]

        lines = [
            ("class:colhead", f"   {'Model Identifier':<40} {'Tag':<15} {'Ctx':<7} Status\n"),
            ("class:dim", f"   {'─'*40} {'─'*15} {'─'*7} {'─'*26}\n")
        ]

        total = len(filtered)
        max_rows = 12
        cur = selected_idx[0]
        start_idx = max(0, min(cur - max_rows // 2, total - max_rows))
        end_idx = min(total, start_idx + max_rows)

        for i in range(start_idx, end_idx):
            m = filtered[i]
            is_active = (m.id.lower() == active_model.lower())
            is_sel = (i == cur)

            if is_sel:
                prefix = " ❯ "
                line_style = "class:cursor"
            elif is_active:
                prefix = "   "
                line_style = "class:active"
            else:
                prefix = "   "
                line_style = ""

            if m.status == "active":
                health_label = "● Aktif"
            else:
                health_label = "○ Belum dicek"
            status_str = f"{health_label} ← in use" if is_active else health_label
            tag_str = f"[{m.tag}]"
            display_name = (m.name or m.id)[:40]\n            row_str = f"{prefix}{display_name:<40} {tag_str:<15} {m.context:<7} {status_str}\\n"
            lines.append((line_style, row_str))

        hint_base = "↑/↓ move • type to filter • Ctrl+R re-check • Enter select • Esc cancel"
        if total > max_rows:
            hint = f"   [Showing {start_idx + 1}-{end_idx} of {total} • {hint_base}]"
        else:
            hint = f"   [{hint_base}]"
        lines.append(("class:dim", f"\n{hint}\n"))

        return lines

    layout = Layout(HSplit([
        Window(FormattedTextControl(get_header), height=2),
        Window(FormattedTextControl(get_content), height=16),
    ]))

    style = Style.from_dict({
        "title": "bold #38bdf8",
        "provider": "bold #f59e0b",
        "filter-active": "bold #00ffd7",
        "status-ok": "bold #22c55e",
        "status-unk": "#eab308",
        "status-down": "#ef4444",
        "cursor": "bold #11111b bg:#00ffd7",
        "active": "bold #22c55e",
        "colhead": "bold #94a3b8",
        "dim": "#64748b",
    })

    app = Application(layout=layout, key_bindings=kb, style=style, full_screen=False, erase_when_done=True)
    await app.run_async()
    return result[0]

async def interactive_select_model(
    session: PromptSession,
    current_llm,
    env_path: Path,
    provider_override: Optional[ProviderProfile] = None,
    force_check: bool = False,
):
    """Browse models across every connected provider and activate the owner on selection."""
    store = ProviderConfigStore()
    active_profile = store.get_active_profile()
    active_provider_id = (
        active_profile.get("id") if active_profile
        else ProviderManager.detect_active_provider(config.API_BASE).id
    )
    providers = [provider_override] if provider_override else ProviderManager.list_providers()
    targets: List[Dict[str, Any]] = []

    for provider in providers:
        if not provider or provider.id == "custom":
            continue
        saved = store.get_profile(provider.id)
        is_active = provider.id == active_provider_id
        base = str((saved or {}).get("api_base") or (config.API_BASE if is_active else provider.default_base) or "").strip()
        if not base:
            continue

        auth_type = str((saved or {}).get("auth_type") or "api_key")
        key = str((saved or {}).get("api_key") or "").strip()
        oauth_client = None

        if auth_type == "oauth" or (is_active and getattr(current_llm, "token_provider", None) is not None):
            oauth_client = NexusRouteOAuth()
            try:
                if is_active and getattr(current_llm, "token_provider", None) is not None:
                    key = await current_llm.token_provider()
                elif oauth_client.has_session():
                    key = await oauth_client.get_access_token()
                else:
                    continue
                auth_type = "oauth"
            except Exception as exc:
                console.print(f"  [yellow]Could not refresh account session for {provider.name}: {exc}[/yellow]")
                continue
        elif not key and provider.env_key:
            key = os.getenv(provider.env_key, "").strip()
        elif not key and is_active:
            key = str(config.API_KEY or "").strip()

        is_local = bool((saved or {}).get("is_local", provider.is_local))
        if is_local:
            key = key or "ollama"
        elif not key:
            continue

        targets.append({
            "provider": provider,
            "profile": saved,
            "api_base": base.rstrip("/"),
            "api_key": key,
            "auth_type": auth_type,
            "oauth_client": oauth_client,
            "is_active": is_active,
        })

    if not targets:
        console.print("\n  [yellow]No connected provider profiles are available for model discovery.[/yellow]")
        console.print("  [dim]Use /provider to connect a provider, or /provider add to save a custom router.[/dim]\n")
        return

    force = force_check
    while True:
        with console.status(
            "[bold cyan]  Discovering models across connected providers...[/bold cyan]"
        ):
            semaphore = asyncio.Semaphore(4)

            async def _load_models(target: Dict[str, Any]):
                async with semaphore:
                    provider = target["provider"]
                    models, stats = await ProviderManager.get_models_with_health(
                        provider,
                        api_key=target["api_key"],
                        api_base=target["api_base"],
                        check_health=force,
                        force_refresh=force,
                    )
                    return target, models, stats

            results = await asyncio.gather(
                *[_load_models(target) for target in targets],
                return_exceptions=True,
            )

        choices: List[ModelInfo] = []
        choices_by_key: Dict[str, Dict[str, Any]] = {}
        down_total = 0
        for result in results:
            if isinstance(result, Exception):
                continue
            target, models, stats = result
            provider = target["provider"]
            profile = target["profile"] or {}
            down_total += int(stats.get("down_excluded", 0))

            usable = []
            for model in models:
                # Do not let a failed inactive router inherit the current router's fallback model.
                if model.id == "default-model":
                    continue
                if (
                    not target["is_active"]
                    and model.id == config.MODEL
                    and model.description == "Current active model"
                ):
                    continue
                usable.append(model)

            saved_model = str(profile.get("model") or "")
            if saved_model and not any(item.id == saved_model for item in usable):
                usable.append(ModelInfo(
                    id=saved_model,
                    name=saved_model,
                    tag="Saved",
                    context="Auto",
                    description="Previously saved model for this provider",
                    status="unchecked",
                ))

            for model in usable:
                choice_key = f"{provider.id}::{model.id}"
                choices_by_key[choice_key] = {
                    **target,
                    "model": model,
                }
                choices.append(ModelInfo(
                    id=choice_key,
                    name=f"{model.id} [{provider.name}]",
                    tag=model.tag,
                    context=model.context,
                    description=model.description,
                    status=model.status,
                    status_reason=model.status_reason,
                ))

        if not choices:
            console.print("\n  [red]No models could be discovered from the connected providers.[/red]")
            console.print("  [dim]Check provider credentials/endpoints with /provider test, then run /model check.[/dim]\n")
            return

        active_choice = f"{active_provider_id}::{config.MODEL}"
        selected_key = await _run_arrow_key_model_picker(
            choices,
            active_choice,
            "all connected providers",
            {"active_count": sum(1 for item in choices if item.status == "active"),
             "unchecked_count": sum(1 for item in choices if item.status != "active"),
             "down_excluded": down_total},
        )
        if selected_key == "__REFRESH__":
            force = True
            continue
        break

    if not selected_key:
        console.print("  [dim]Kept current provider and model.[/dim]\n")
        return

    selected = choices_by_key.get(selected_key)
    if not selected:
        console.print("  [red]Selected model/provider entry is no longer available.[/red]\n")
        return

    provider = selected["provider"]
    model = selected["model"]
    auth_type = selected["auth_type"]
    api_key = selected["api_key"]
    api_base = selected["api_base"]
    oauth_client = selected["oauth_client"]

    config.API_BASE = api_base
    config.API_KEY = "" if auth_type == "oauth" else api_key
    config.MODEL = model.id
    current_llm.api_base = api_base
    current_llm.api_key = "" if auth_type == "oauth" else api_key
    current_llm.model = model.id
    current_llm.token_provider = oauth_client.get_access_token if auth_type == "oauth" and oauth_client else None
    current_llm.context_window = parse_context_window_tokens(model.context)

    store.save_profile(
        provider_id=provider.id,
        name=provider.name,
        api_base=api_base,
        api_key="" if auth_type == "oauth" else api_key,
        model=model.id,
        is_local=provider.is_local,
        protocol=provider.protocol,
        auth_type=auth_type,
        activate=True,
    )
    os.environ["NOLTHIRA_API_BASE"] = api_base
    os.environ["NOLTHIRA_MODEL"] = model.id
    ProviderManager.update_env_file({
        "NOLTHIRA_API_BASE": api_base,
        "NOLTHIRA_MODEL": model.id,
    }, env_path)

    console.print(
        f"\n  [bold #22c55e]✔ Model switched to:[/bold #22c55e] [bold #00ffd7]{model.id}[/bold #00ffd7]"
        f" [dim](Provider: {provider.name})[/dim]\n"
    )

async def _run_arrow_key_session_picker(sessions: List[Dict[str, Any]], active_id: str) -> Optional[str]:
    """Interactive arrow-key selector for past sessions."""
    selected_idx = [0]
    result = [None]
    total = len(sessions)

    for i, s in enumerate(sessions):
        if s.get("id") == active_id:
            selected_idx[0] = i
            break

    kb = KeyBindings()

    @kb.add("up")
    def _(event):
        if total:
            selected_idx[0] = (selected_idx[0] - 1) % total
            event.app.invalidate()

    @kb.add("down")
    def _(event):
        if total:
            selected_idx[0] = (selected_idx[0] + 1) % total
            event.app.invalidate()

    @kb.add("enter")
    def _(event):
        if total and 0 <= selected_idx[0] < total:
            result[0] = sessions[selected_idx[0]].get("id")
        event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _(event):
        result[0] = None
        event.app.exit()

    def get_header():
        return [
            ("class:title", "Select conversation session to resume:"),
            ("class:dim", f"  ({total} sessions in SQLite)\n\n")
        ]

    def get_content():
        if not sessions:
            return [("class:dim", "   No past sessions found.\n")]

        lines = [
            ("class:colhead", f"   {'Session Title / Topic':<36} {'ID':<12} {'Msgs':<8} Updated\n"),
            ("class:dim", f"   {'─'*36} {'─'*12} {'─'*8} {'─'*22}\n")
        ]

        max_rows = 11
        cur = selected_idx[0]
        start_idx = max(0, min(cur - max_rows // 2, total - max_rows))
        end_idx = min(total, start_idx + max_rows)

        for i in range(start_idx, end_idx):
            s = sessions[i]
            sid = str(s.get("id", ""))
            title = str(s.get("title") or f"Session {sid}")
            if len(title) > 34:
                title = title[:31] + "..."
            msgs = s.get("message_count", 0)
            updated = str(s.get("updated_at", ""))[:16]
            is_active = (sid == active_id)
            is_sel = (i == cur)

            if is_sel:
                prefix = " ❯ "
                line_style = "class:cursor"
            elif is_active:
                prefix = "   "
                line_style = "class:active"
            else:
                prefix = "   "
                line_style = ""

            status_str = "● ACTIVE" if is_active else ""
            msg_str = f"{msgs}m"
            short_id = sid[:10]
            row_str = f"{prefix}{title:<36} {short_id:<12} {msg_str:<8} {updated:<18} {status_str}\n"
            lines.append((line_style, row_str))

        # Live preview of currently highlighted session
        if 0 <= cur < total:
            prev = sessions[cur].get("preview") or "(empty)"
            lines.append(("class:dim", f"\n   Preview: {prev[:84]}"))
        hint = f"\n   [Showing {start_idx+1}-{end_idx} of {total} • ↑/↓ navigate • Enter resume • Esc cancel]\n"
        lines.append(("class:dim", hint))
        return lines

    layout = Layout(HSplit([
        Window(FormattedTextControl(get_header), height=2),
        Window(FormattedTextControl(get_content), height=17),
    ]))

    style = Style.from_dict({
        "title": "bold #38bdf8",
        "cursor": "bold #11111b bg:#00ffd7",
        "active": "bold #22c55e",
        "colhead": "bold #94a3b8",
        "dim": "#64748b",
    })

    app = Application(layout=layout, key_bindings=kb, style=style, full_screen=False, erase_when_done=True)
    await app.run_async()
    return result[0]

async def interactive_resume_session(memory, current_session: list, agent) -> Optional[str]:
    """Interactive session resumer with title selection and visible chat history."""
    from .tui import render_resumed_history
    sessions = memory.list_sessions(limit=30)
    if not sessions:
        console.print("  [dim]No previous sessions found to resume.[/dim]\n")
        return None

    try:
        chosen_id = await _run_arrow_key_session_picker(sessions, current_session[0])
    except Exception:
        chosen_id = None

    if not chosen_id:
        console.print("  [dim]Kept current session.[/dim]\n")
        return None

    current_session[0] = chosen_id
    agent.session_id = chosen_id
    history = memory.get_session_history(chosen_id)
    sess_meta = memory.get_session(chosen_id) if hasattr(memory, "get_session") else None
    sess_title = (sess_meta or {}).get("title") or next((s.get("title", "") for s in sessions if s.get("id") == chosen_id), "")

    render_resumed_history(history, chosen_id, title=sess_title)
    return chosen_id


async def _run_arrow_key_gateway_picker() -> Optional[str]:
    """Interactive arrow-key selector for messaging gateway platform."""
    platforms = [
        ("telegram", "Telegram Bot", "BotFather token · Long-polling · Voice transcription"),
        ("discord", "Discord Bot", "Gateway v10 WebSocket · DMs, @mentions & channels"),
        ("whatsapp", "WhatsApp Bridge", "Meta Cloud API or Baileys/Evolution webhook"),
        ("slack", "Slack Workspace", "Bot Token (xoxb-) · Web API channel polling"),
        ("email", "Email (IMAP/SMTP)", "IMAP inbox polling & SMTP replies"),
    ]
    selected_idx = [0]
    result = [None]
    total = len(platforms)

    kb = KeyBindings()

    @kb.add("up")
    def _(event):
        selected_idx[0] = (selected_idx[0] - 1) % total
        event.app.invalidate()

    @kb.add("down")
    def _(event):
        selected_idx[0] = (selected_idx[0] + 1) % total
        event.app.invalidate()

    @kb.add("enter")
    def _(event):
        result[0] = platforms[selected_idx[0]][0]
        event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _(event):
        result[0] = None
        event.app.exit()

    def get_header():
        return [
            ("class:title", "Select Messaging Gateway to Configure:"),
            ("class:dim", "  (Hermes-Style Unified Bridge)\n\n"),
        ]

    def get_content():
        lines = [
            ("class:colhead", f"   {'Gateway':<18} {'Description'}\n"),
            ("class:dim", f"   {'─'*18} {'─'*56}\n"),
        ]
        for i, (pid, pname, pdesc) in enumerate(platforms):
            if i == selected_idx[0]:
                prefix = " ❯ "
                line_style = "class:cursor"
            else:
                prefix = "   "
                line_style = ""
            lines.append((line_style, f"{prefix}{pname:<16} {pdesc}\n"))

        lines.append(("class:dim", "\n   [↑/↓ move • Enter configure • Esc cancel]\n"))
        return lines

    layout = Layout(HSplit([
        Window(FormattedTextControl(get_header), height=2),
        Window(FormattedTextControl(get_content), height=8),
    ]))

    style = Style.from_dict({
        "title": "bold #38bdf8",
        "cursor": "bold #11111b bg:#00ffd7",
        "colhead": "bold #94a3b8",
        "dim": "#64748b",
    })

    app = Application(layout=layout, key_bindings=kb, style=style, full_screen=False, erase_when_done=True)
    await app.run_async()
    return result[0]


async def interactive_gateway_setup(session: PromptSession, env_path: Path) -> Optional[str]:
    """Interactive setup wizard for Telegram, Discord, and WhatsApp gateways."""
    try:
        choice = await _run_arrow_key_gateway_picker()
    except Exception:
        choice = None

    if not choice:
        console.print("  [dim]Gateway setup cancelled.[/dim]\n")
        return None

    updates: Dict[str, str] = {}

    if choice == "telegram":
        console.print("\n  [bold #00ffd7]✈️ Telegram Bot Gateway Setup[/bold #00ffd7]")
        console.print("  [dim]Get a bot token from @BotFather on Telegram (/newbot).[/dim]")
        try:
            token = (await session.prompt_async("  TELEGRAM_BOT_TOKEN (Enter to keep existing) ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        if token:
            updates["TELEGRAM_BOT_TOKEN"] = token

        cur_allowed = os.getenv("TELEGRAM_ALLOWED_USERS", "")
        allowed = (await session.prompt_async(f"  TELEGRAM_ALLOWED_USERS (comma IDs/@usernames) [{cur_allowed or 'empty=deny unknown'}] ❯ ", is_password=False)).strip()
        if allowed:
            updates["TELEGRAM_ALLOWED_USERS"] = allowed

    elif choice == "discord":
        console.print("\n  [bold #00ffd7]🎮 Discord Bot Gateway Setup[/bold #00ffd7]")
        console.print("  [dim]Create a bot in Discord Developer Portal -> Bot -> Token.[/dim]")
        try:
            token = (await session.prompt_async("  DISCORD_BOT_TOKEN (Enter to keep existing) ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        if token:
            updates["DISCORD_BOT_TOKEN"] = token

        cur_users = os.getenv("DISCORD_ALLOWED_USERS", "")
        allowed_u = (await session.prompt_async(f"  DISCORD_ALLOWED_USERS (comma IDs/usernames) [{cur_users or 'empty=deny unknown'}] ❯ ", is_password=False)).strip()
        if allowed_u:
            updates["DISCORD_ALLOWED_USERS"] = allowed_u

        cur_ch = os.getenv("DISCORD_ALLOWED_CHANNELS", "")
        allowed_c = (await session.prompt_async(f"  DISCORD_ALLOWED_CHANNELS (optional channel IDs) [{cur_ch}] ❯ ", is_password=False)).strip()
        if allowed_c:
            updates["DISCORD_ALLOWED_CHANNELS"] = allowed_c

    elif choice == "whatsapp":
        console.print("\n  [bold #00ffd7]💬 WhatsApp Gateway Setup[/bold #00ffd7]")
        console.print("  [dim]Supports Meta Cloud API OR a local Baileys/Evolution QR bridge.[/dim]")
        mode = (await session.prompt_async("  Mode: [1] Local Bridge (Baileys/Evolution) or [2] Meta Cloud API [1/2] ❯ ", is_password=False)).strip()
        updates["WHATSAPP_ENABLED"] = "true"

        if mode == "2":
            try:
                wa_tok = (await session.prompt_async("  WHATSAPP_API_TOKEN (Enter to keep existing) ❯ ", is_password=True)).strip()
            finally:
                session.is_password = False
            if wa_tok:
                updates["WHATSAPP_API_TOKEN"] = wa_tok
            pid = (await session.prompt_async(f"  WHATSAPP_PHONE_NUMBER_ID [{os.getenv('WHATSAPP_PHONE_NUMBER_ID', '')}] ❯ ", is_password=False)).strip()
            if pid:
                updates["WHATSAPP_PHONE_NUMBER_ID"] = pid
            vtok = (await session.prompt_async(f"  WHATSAPP_VERIFY_TOKEN [{os.getenv('WHATSAPP_VERIFY_TOKEN', 'nolthira_verify_token')}] ❯ ", is_password=False)).strip()
            if vtok:
                updates["WHATSAPP_VERIFY_TOKEN"] = vtok
        else:
            cur_br = os.getenv("WHATSAPP_BRIDGE_URL", "http://localhost:3000/send")
            burl = (await session.prompt_async(f"  WHATSAPP_BRIDGE_URL [{cur_br}] ❯ ", is_password=False)).strip()
            updates["WHATSAPP_BRIDGE_URL"] = burl or cur_br
            try:
                btok = (await session.prompt_async("  WHATSAPP_BRIDGE_TOKEN (optional, Enter to skip) ❯ ", is_password=True)).strip()
            finally:
                session.is_password = False
            if btok:
                updates["WHATSAPP_BRIDGE_TOKEN"] = btok

        cur_port = os.getenv("WHATSAPP_PORT", "8090")
        wport = (await session.prompt_async(f"  Webhook Listen Port [{cur_port}] ❯ ", is_password=False)).strip()
        if wport:
            updates["WHATSAPP_PORT"] = wport

        cur_nums = os.getenv("WHATSAPP_ALLOWED_NUMBERS", "")
        wnums = (await session.prompt_async(f"  WHATSAPP_ALLOWED_NUMBERS (e.g. 62812xxx) [{cur_nums or 'empty=deny unknown'}] ❯ ", is_password=False)).strip()
        if wnums:
            updates["WHATSAPP_ALLOWED_NUMBERS"] = wnums

    elif choice == "slack":
        console.print("\n  [bold #00ffd7]#️⃣ Slack Bot Gateway Setup[/bold #00ffd7]")
        try:
            tok = (await session.prompt_async("  SLACK_BOT_TOKEN (xoxb-..., Enter to keep) ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        if tok:
            updates["SLACK_BOT_TOKEN"] = tok
        chans = (await session.prompt_async(f"  SLACK_CHANNEL_IDS (optional comma IDs) [{os.getenv('SLACK_CHANNEL_IDS', '')}] ❯ ", is_password=False)).strip()
        if chans:
            updates["SLACK_CHANNEL_IDS"] = chans
        allowed = (await session.prompt_async(f"  SLACK_ALLOWED_USERS (comma user IDs) [{os.getenv('SLACK_ALLOWED_USERS', '')}] ❯ ", is_password=False)).strip()
        if allowed:
            updates["SLACK_ALLOWED_USERS"] = allowed

    elif choice == "email":
        console.print("\n  [bold #00ffd7]📧 Email IMAP/SMTP Gateway Setup[/bold #00ffd7]")
        for key, prompt_txt in [
            ("EMAIL_IMAP_HOST", "  EMAIL_IMAP_HOST (e.g. imap.gmail.com) ❯ "),
            ("EMAIL_SMTP_HOST", "  EMAIL_SMTP_HOST (e.g. smtp.gmail.com) ❯ "),
            ("EMAIL_USER", "  EMAIL_USER (address) ❯ "),
        ]:
            val = (await session.prompt_async(prompt_txt, is_password=False)).strip()
            if val:
                updates[key] = val
        try:
            pw = (await session.prompt_async("  EMAIL_PASS (App Password, Enter to keep) ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        if pw:
            updates["EMAIL_PASS"] = pw
        allowed = (await session.prompt_async(f"  EMAIL_ALLOWED_SENDERS (comma emails) [{os.getenv('EMAIL_ALLOWED_SENDERS', '')}] ❯ ", is_password=False)).strip()
        if allowed:
            updates["EMAIL_ALLOWED_SENDERS"] = allowed

    # Ask about allow-all policy if no allow-list was provided
    allow_all_ans = (await session.prompt_async("  Allow ALL users (skip allow-list)? [y/N] ❯ ", is_password=False)).strip().lower()
    if allow_all_ans in ("y", "yes"):
        updates["GATEWAY_ALLOW_ALL_USERS"] = "true"
    elif allow_all_ans in ("n", "no"):
        updates["GATEWAY_ALLOW_ALL_USERS"] = "false"

    if updates:
        for k, v in updates.items():
            os.environ[k] = v
        ProviderManager.update_env_file(updates, env_path)
        console.print(f"\n  [bold #22c55e]✔ Saved {choice.capitalize()} gateway config to .env![/bold #22c55e]")
        console.print(f"  [dim]Run [bold #00ffd7]/gateway start {choice}[/bold #00ffd7] to start listening now, or [bold #00ffd7]nolthira --gateway[/bold #00ffd7] in daemon mode.[/dim]\n")
    else:
        console.print("\n  [dim]No changes made.[/dim]\n")

    return choice


async def _run_arrow_key_mcp_picker() -> Optional[str]:
    """Arrow-key selector for popular MCP server presets & custom stdio/remote transports."""
    presets = [
        ("github-remote", "GitHub (Remote HTTP)", "Official Copilot MCP URL + Bearer PAT (no Node/Docker needed)"),
        ("github-local", "GitHub (Local npx)", "npx @modelcontextprotocol/server-github + GitHub PAT"),
        ("filesystem", "Filesystem (npx)", "Read/write/search files in an allowed local directory"),
        ("playwright", "Playwright (npx)", "Browser automation & DOM inspection via Playwright MCP"),
        ("context7", "Context7 Docs (npx)", "Up-to-date library/framework docs lookup"),
        ("fetch", "Web Fetch (uvx)", "Fetch & convert web pages to Markdown via mcp-server-fetch"),
        ("custom-remote", "Custom Remote (HTTP/SSE)", "Connect any remote MCP URL (Streamable HTTP or SSE)"),
        ("custom-stdio", "Custom Local (stdio)", "Configure any local command + args + env vars"),
    ]
    selected_idx = [0]
    result = [None]
    kb = KeyBindings()

    @kb.add("up")
    def _(event):
        if selected_idx[0] > 0:
            selected_idx[0] -= 1

    @kb.add("down")
    def _(event):
        if selected_idx[0] < len(presets) - 1:
            selected_idx[0] += 1

    @kb.add("enter")
    def _(event):
        result[0] = presets[selected_idx[0]][0]
        event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _(event):
        result[0] = None
        event.app.exit()

    def get_header():
        return [
            ("class:title", "Add Model Context Protocol (MCP) Server:"),
            ("class:dim", "  (Stdio + Remote HTTP/SSE)\n\n"),
        ]

    def get_content():
        lines = [
            ("class:colhead", f"   {'Preset / Transport':<24} {'Description'}\n"),
            ("class:dim", f"   {'─'*24} {'─'*58}\n"),
        ]
        for i, (pid, pname, pdesc) in enumerate(presets):
            if i == selected_idx[0]:
                prefix = " ❯ "
                line_style = "class:cursor"
            else:
                prefix = "   "
                line_style = ""
            lines.append((line_style, f"{prefix}{pname:<22} {pdesc}\n"))

        lines.append(("class:dim", "\n   [↑/↓ move • Enter select • Esc cancel]\n"))
        return lines

    layout = Layout(HSplit([
        Window(FormattedTextControl(get_header), height=2),
        Window(FormattedTextControl(get_content), height=13),
    ]))

    style = Style.from_dict({
        "title": "bold #38bdf8",
        "cursor": "bold #11111b bg:#00ffd7",
        "colhead": "bold #94a3b8",
        "dim": "#64748b",
    })

    app = Application(layout=layout, key_bindings=kb, style=style, full_screen=False, erase_when_done=True)
    await app.run_async()
    return result[0]


async def interactive_mcp_add(session: PromptSession, mcp_manager, registry) -> bool:
    """Interactive wizard to add a stdio or remote HTTP/SSE MCP server and connect immediately."""
    import shlex
    from ..mcp import MCPServerConfig

    try:
        choice = await _run_arrow_key_mcp_picker()
    except Exception:
        choice = None

    if not choice:
        console.print("  [dim]MCP setup cancelled.[/dim]\n")
        return False

    cfg: Optional[MCPServerConfig] = None

    if choice == "github-remote":
        console.print("\n  [bold #00ffd7]🐙 GitHub Remote MCP Setup[/bold #00ffd7]")
        console.print("  [dim]Endpoint: https://api.githubcopilot.com/mcp/[/dim]")
        name = (await session.prompt_async("  Server name [github] ❯ ", is_password=False)).strip() or "github"
        url = (await session.prompt_async("  MCP URL [https://api.githubcopilot.com/mcp/] ❯ ", is_password=False)).strip() or "https://api.githubcopilot.com/mcp/"
        try:
            pat = (await session.prompt_async("  GitHub PAT Token (ghp_.../github_pat_..., optional if public) ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        headers = {"Authorization": f"Bearer {pat}"} if pat else {}
        cfg = MCPServerConfig(name=name, url=url, headers=headers, transport="http")

    elif choice == "github-local":
        console.print("\n  [bold #00ffd7]🐙 GitHub Local MCP (npx) Setup[/bold #00ffd7]")
        name = (await session.prompt_async("  Server name [github] ❯ ", is_password=False)).strip() or "github"
        try:
            pat = (await session.prompt_async("  GITHUB_PERSONAL_ACCESS_TOKEN ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        env = {"GITHUB_PERSONAL_ACCESS_TOKEN": pat} if pat else {}
        cfg = MCPServerConfig(
            name=name,
            command="npx",
            args=["-y", "@modelcontextprotocol/server-github"],
            env=env,
            transport="stdio",
        )

    elif choice == "filesystem":
        console.print("\n  [bold #00ffd7]📁 Filesystem MCP Setup[/bold #00ffd7]")
        name = (await session.prompt_async("  Server name [filesystem] ❯ ", is_password=False)).strip() or "filesystem"
        default_dir = str(config.WORKSPACE_DIR)
        root_dir = (await session.prompt_async(f"  Allowed directory [{default_dir}] ❯ ", is_password=False)).strip() or default_dir
        cfg = MCPServerConfig(
            name=name,
            command="npx",
            args=["-y", "@modelcontextprotocol/server-filesystem", root_dir],
            transport="stdio",
        )

    elif choice == "playwright":
        console.print("\n  [bold #00ffd7]🎭 Playwright Browser MCP Setup[/bold #00ffd7]")
        name = (await session.prompt_async("  Server name [playwright] ❯ ", is_password=False)).strip() or "playwright"
        cfg = MCPServerConfig(
            name=name,
            command="npx",
            args=["-y", "@playwright/mcp@latest"],
            transport="stdio",
        )

    elif choice == "context7":
        console.print("\n  [bold #00ffd7]📚 Context7 Docs MCP Setup[/bold #00ffd7]")
        name = (await session.prompt_async("  Server name [context7] ❯ ", is_password=False)).strip() or "context7"
        cfg = MCPServerConfig(
            name=name,
            command="npx",
            args=["-y", "@upstash/context7-mcp"],
            transport="stdio",
        )

    elif choice == "fetch":
        console.print("\n  [bold #00ffd7]🌐 Web Fetch MCP Setup[/bold #00ffd7]")
        name = (await session.prompt_async("  Server name [fetch] ❯ ", is_password=False)).strip() or "fetch"
        cfg = MCPServerConfig(
            name=name,
            command="uvx",
            args=["mcp-server-fetch"],
            transport="stdio",
        )

    elif choice == "custom-remote":
        console.print("\n  [bold #00ffd7]🌐 Custom Remote MCP (Streamable HTTP / SSE)[/bold #00ffd7]")
        name = (await session.prompt_async("  Server name (e.g. linear, cloudflare) ❯ ", is_password=False)).strip()
        if not name:
            console.print("  [red]Server name is required.[/red]\n")
            return False
        url = (await session.prompt_async("  Server URL (https://...) ❯ ", is_password=False)).strip()
        if not url:
            console.print("  [red]URL is required.[/red]\n")
            return False
        tmode = (await session.prompt_async("  Transport [1=Streamable HTTP (auto SSE fallback), 2=SSE] [1] ❯ ", is_password=False)).strip()
        transport = "sse" if tmode == "2" else "http"
        try:
            auth = (await session.prompt_async("  Bearer Token / Authorization value (Enter to skip) ❯ ", is_password=True)).strip()
        finally:
            session.is_password = False
        headers = {}
        if auth:
            headers["Authorization"] = auth if auth.lower().startswith(("bearer ", "token ", "basic ")) else f"Bearer {auth}"
        cfg = MCPServerConfig(name=name, url=url, headers=headers, transport=transport)

    elif choice == "custom-stdio":
        console.print("\n  [bold #00ffd7]⚙️ Custom Stdio MCP Setup[/bold #00ffd7]")
        name = (await session.prompt_async("  Server name (e.g. postgres, sqlite) ❯ ", is_password=False)).strip()
        if not name:
            console.print("  [red]Server name is required.[/red]\n")
            return False
        command = (await session.prompt_async("  Command (e.g. npx, uvx, python, docker) ❯ ", is_password=False)).strip()
        if not command:
            console.print("  [red]Command is required.[/red]\n")
            return False
        raw_args = (await session.prompt_async("  Args (space-separated, Enter if none) ❯ ", is_password=False)).strip()
        try:
            args = shlex.split(raw_args) if raw_args else []
        except ValueError:
            args = raw_args.split() if raw_args else []
        raw_env = (await session.prompt_async("  Env vars KEY=VAL,KEY2=VAL2 (Enter to skip) ❯ ", is_password=False)).strip()
        env: Dict[str, str] = {}
        if raw_env:
            for pair in raw_env.split(","):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if k.strip():
                        env[k.strip()] = v.strip()
        cfg = MCPServerConfig(name=name, command=command, args=args, env=env, transport="stdio")

    if not cfg:
        return False

    scope_ans = (await session.prompt_async("  Save to [1] Global (~/.nolthira/mcp.json) or [2] Workspace (.mcp.json) [1] ❯ ", is_password=False)).strip()
    scope = "workspace" if scope_ans == "2" else "global"

    saved_path = mcp_manager.add_server_to_config(cfg, scope=scope)
    console.print(f"\n  [bold #22c55e]✔ Saved '{cfg.name}' to[/bold #22c55e] [dim]{saved_path}[/dim]")
    console.print(f"  [dim cyan]⠋ Connecting to MCP server '{cfg.name}'...[/dim cyan]")

    started = await mcp_manager.reload(registry)
    loaded_tools = started.get(cfg.name)
    if loaded_tools is not None:
        preview = ", ".join(loaded_tools[:8]) + (f" (+{len(loaded_tools)-8} more)" if len(loaded_tools) > 8 else "")
        console.print(f"  [bold #22c55e]✔ Connected '{cfg.name}' ({len(loaded_tools)} tools):[/bold #22c55e] [cyan]{preview or 'none'}[/cyan]\n")
    else:
        err = mcp_manager._errors.get(cfg.name, "Unknown error")
        console.print(f"  [bold yellow]⚠ Saved to config, but connection failed:[/bold yellow] [red]{err}[/red]\n")

    return True


async def _run_arrow_key_mode_picker(active_mode: str) -> Optional[str]:
    """Interactive arrow-key selector for AI Agent operating modes."""
    selected_idx = [0]
    result = [None]
    cur_id = get_mode(active_mode).id
    if cur_id in MODE_ORDER:
        selected_idx[0] = MODE_ORDER.index(cur_id)

    kb = KeyBindings()

    @kb.add("up")
    def _(event):
        selected_idx[0] = (selected_idx[0] - 1) % len(MODE_ORDER)
        event.app.invalidate()

    @kb.add("down")
    def _(event):
        selected_idx[0] = (selected_idx[0] + 1) % len(MODE_ORDER)
        event.app.invalidate()

    @kb.add("enter")
    def _(event):
        result[0] = MODE_ORDER[selected_idx[0]]
        event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _(event):
        result[0] = None
        event.app.exit()

    def get_header():
        return [
            ("class:title", "Select Nolthira AI Agent Operating Mode:"),
            ("class:dim", "  (or press Shift+Tab anytime in prompt)\n\n"),
        ]

    def get_content():
        lines = [
            ("class:colhead", f"   {'Mode':<14} {'Status':<14} Description\n"),
            ("class:dim", f"   {'─'*14} {'─'*14} {'─'*56}\n"),
        ]
        for i, mid in enumerate(MODE_ORDER):
            m = AGENT_MODES[mid]
            is_active = (mid == cur_id)
            is_sel = (i == selected_idx[0])
            prefix = " ❯ " if is_sel else "   "
            style_cls = "class:cursor" if is_sel else ("class:active" if is_active else "")
            status_lbl = "● ACTIVE" if is_active else ""
            row = f"{prefix}{m.icon} {m.label:<12} {status_lbl:<14} {m.short_desc}\n"
            lines.append((style_cls, row))
        lines.append(("class:dim", "\n   [↑/↓ move • Enter activate • Esc cancel]\n"))
        return lines

    layout = Layout(HSplit([
        Window(FormattedTextControl(get_header), height=2),
        Window(FormattedTextControl(get_content), height=10),
    ]))

    style = Style.from_dict({
        "title": "bold #38bdf8",
        "cursor": "bold #11111b bg:#00ffd7",
        "active": "bold #22c55e",
        "colhead": "bold #94a3b8",
        "dim": "#64748b",
    })

    app = Application(layout=layout, key_bindings=kb, style=style, full_screen=False, erase_when_done=True)
    await app.run_async()
    return result[0]


async def interactive_select_mode(agent, env_path: Path, requested_mode: Optional[str] = None) -> Optional[str]:
    """Select an AI Agent operating mode interactively or via direct argument."""
    if requested_mode:
        clean = requested_mode.strip().lower()
        if clean not in AGENT_MODES:
            console.print(f"\n  [red]Unknown mode '{requested_mode}'.[/red] Available: {', '.join(MODE_ORDER)}\n")
            return None
        chosen_id = clean
    else:
        try:
            chosen_id = await _run_arrow_key_mode_picker(agent.mode)
        except Exception:
            chosen_id = None

    if not chosen_id:
        console.print("  [dim]Kept current mode.[/dim]\n")
        return None

    spec = agent.set_mode(chosen_id)
    config.AGENT_MODE = spec.id
    os.environ["NOLTHIRA_AGENT_MODE"] = spec.id
    ProviderManager.update_env_file({"NOLTHIRA_AGENT_MODE": spec.id}, env_path)

    console.print(
        f"\n  [bold {spec.color}]{spec.icon} Agent Mode switched to {spec.label}[/bold {spec.color}] "
        f"[dim]— {spec.short_desc}[/dim]\n"
    )
    return spec.id


async def interactive_onboarding_setup(session: PromptSession, current_llm, agent, env_path: Path) -> None:
    """Unified first-run onboarding wizard (`nolthira setup` / `/setup`)."""
    console.print("\n  [bold #00ffd7]🚀 Nolthira Agent Setup Wizard[/bold #00ffd7]")
    console.print("  [dim]Configure provider, active model, default mode, execution sandbox, and messaging gateways.[/dim]\n")

    console.print("  [bold #38bdf8]Step 1/4 · Provider & Model[/bold #38bdf8]")
    ans_p = (await session.prompt_async("  Configure inference router/API key now? [Y/n] ❯ ", is_password=False)).strip().lower()
    if ans_p in ("", "y", "yes"):
        await interactive_select_provider(session, current_llm, env_path)

    console.print("\n  [bold #38bdf8]Step 2/4 · Default Agent Mode[/bold #38bdf8]")
    ans_m = (await session.prompt_async(f"  Pick default AI mode (current: {agent.mode})? [Y/n] ❯ ", is_password=False)).strip().lower()
    if ans_m in ("", "y", "yes"):
        await interactive_select_mode(agent, env_path)

    console.print("\n  [bold #38bdf8]Step 3/4 · Terminal Execution Sandbox[/bold #38bdf8]")
    cur_sb = getattr(config, "EXEC_BACKEND", "local")
    sb_ans = (await session.prompt_async(f"  Execution backend [local/docker/ssh] [{cur_sb}] ❯ ", is_password=False)).strip().lower()
    if sb_ans in ("local", "docker", "ssh"):
        updates: Dict[str, str] = {"NOLTHIRA_EXEC_BACKEND": sb_ans}
        config.EXEC_BACKEND = sb_ans
        os.environ["NOLTHIRA_EXEC_BACKEND"] = sb_ans
        if sb_ans == "docker":
            img = (await session.prompt_async(f"  Docker image [{config.DOCKER_IMAGE}] ❯ ", is_password=False)).strip()
            if img:
                config.DOCKER_IMAGE = img
                updates["NOLTHIRA_DOCKER_IMAGE"] = img
        elif sb_ans == "ssh":
            host = (await session.prompt_async(f"  SSH host [{config.SSH_HOST}] ❯ ", is_password=False)).strip()
            user = (await session.prompt_async(f"  SSH user [{config.SSH_USER}] ❯ ", is_password=False)).strip()
            if host:
                config.SSH_HOST = host
                updates["NOLTHIRA_SSH_HOST"] = host
            if user:
                config.SSH_USER = user
                updates["NOLTHIRA_SSH_USER"] = user
        ProviderManager.update_env_file(updates, env_path)

    console.print("\n  [bold #38bdf8]Step 4/4 · Messaging Gateways (Optional)[/bold #38bdf8]")
    ans_g = (await session.prompt_async("  Configure Telegram / Discord / WhatsApp / Slack / Email gateway? [y/N] ❯ ", is_password=False)).strip().lower()
    if ans_g in ("y", "yes"):
        await interactive_gateway_setup(session, env_path)

    console.print(f"\n  [bold #22c55e]✔ Setup complete![/bold #22c55e] [dim]Saved to {env_path}[/dim]\n")




