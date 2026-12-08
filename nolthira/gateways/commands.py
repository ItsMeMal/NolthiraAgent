"""Chat-safe equivalents of the Nolthira CLI slash commands."""
from __future__ import annotations

import os
from typing import Any, Optional

from ..config import config
from ..core.agent import NolthiraAgent
from ..providers.manager import ProviderManager
from ..providers.store import ProviderConfigStore
from ..tools.todo import TodoStore


class GatewayCommandRouter:
    """Routes command messages before they are passed to the agent as prompts."""

    def __init__(self, gateway: Any):
        self.gateway = gateway

    @staticmethod
    def _clip(value: Any, limit: int = 180) -> str:
        text = " ".join(str(value or "").split())
        return text if len(text) <= limit else text[: limit - 1] + "…"

    def _current_session(self, chat_id: str) -> str:
        return self.gateway.get_session_id(chat_id)

    def _owned_session_prefix(self, chat_id: str) -> str:
        return f"{self.gateway.platform_name}_{chat_id}"

    async def handle(self, msg: Any, text: str, cmd: str) -> Optional[str]:
        parts = text.split(maxsplit=3)
        args = parts[1:] if len(parts) > 1 else []
        g = self.gateway

        if cmd == "/compact":
            lock = g._get_lock(msg.chat_id)
            async with lock:
                session_id = self._current_session(msg.chat_id)
                agent = NolthiraAgent(
                    llm_client=g.llm,
                    memory=g.memory,
                    skill_manager=g.skill_manager,
                    registry=g.registry,
                    soul_path=g.soul_path,
                    max_steps=g.max_steps,
                    session_id=session_id,
                    include_persistent_memory=False,
                    enable_learning_capture=False,
                )
                try:
                    result = await agent.compact_history()
                except Exception as exc:
                    return f"Session compaction failed: {type(exc).__name__}: {exc}"
            if result["status"] == "compacted":
                return (
                    "◈ Session compacted\\n"
                    f"• Context: {result['before_context_messages']} → {result['after_context_messages']} messages\\n"
                    f"• Characters: {result['before_context_characters']:,} → {result['after_context_characters']:,}\\n"
                    f"• Raw SQLite history preserved ({result['stored_messages']} messages)."
                )
            if result["status"] == "already_compacted":
                return (
                    "◈ This session already has a saved compact summary.\\n"
                    f"• Current context: {result['after_context_messages']} messages\\n"
                    "• Raw SQLite history is preserved."
                )
            return "Not enough older conversation history to compact yet. No session data was changed."

        if cmd in ("/tokens", "/usage"):
            usage = getattr(g.llm, "last_usage", {}) or {}
            if usage.get("source") == "unavailable":
                return "◈ No completed model request has usage data yet."
            session = usage.get("session", {}) or getattr(g.llm, "session_usage", {}) or {}
            return (
                "◈ Token Usage\n"
                f"• Last model: {usage.get('model') or g.llm.model}\n"
                f"• Input: {usage.get('input_tokens', 0):,}\n"
                f"• Output: {usage.get('output_tokens', 0):,}\n"
                f"• Total: {usage.get('total_tokens', 0):,}\n"
                f"• Session total: {session.get('total_tokens', 0):,}\n"
                f"• Requests: {session.get('requests', 0)}\n"
                f"• Context window: {usage.get('context_window') or getattr(g.llm, 'context_window', 0) or 'unknown'}"
            )

        if cmd in ("/provider", "/providers", "/connect"):
            return await self._provider(args)

        if cmd == "/auth":
            from ..providers.nexus_route_oauth import NexusRouteOAuth
            oauth = NexusRouteOAuth()
            action = args[0].lower() if args else "status"
            active = ProviderManager.detect_active_provider(getattr(g.llm, "api_base", config.API_BASE))
            if action in ("status", "check"):
                if active.id != "mallss_nexus_route":
                    return f"Active provider: {active.name}. Mallss Nexus Route OAuth is not active."
                state = "connected" if oauth.has_session() and not oauth.needs_reauth() else (
                    "reauthentication required" if oauth.needs_reauth() else "not connected"
                )
                return (
                    f"Mallss Nexus Route OAuth: {state}.\n"
                    "Run /auth reconnect in the local Nolthira terminal to complete device login, "
                    "then restart the gateway worker."
                )
            if action == "logout":
                await oauth.logout()
                if active.id == "mallss_nexus_route":
                    g.llm.api_key = ""
                    g.llm.token_provider = None
                    config.API_KEY = ""
                return "Mallss Nexus Route OAuth session revoked."
            if action in ("login", "reconnect"):
                return (
                    "Device login must be initiated from the Nolthira terminal so the one-time "
                    "verification code can be displayed securely. Run /auth reconnect, approve "
                    "the code in a browser, then run nolthira gateway restart "
                    + g.platform_name.lower() + "."
                )
            return "Usage: /auth [status|reconnect|logout]"

        if cmd in ("/mcp", "/servers"):
            return await self._mcp(args)

        if cmd in ("/plugins", "/plugin"):
            if g.plugin_manager is None:
                return "Plugin manager is not available in this gateway worker."
            plugins = g.plugin_manager.list_plugins()
            if not plugins:
                return "No plugins discovered."
            lines = [f"Plugins ({len(plugins)})"]
            for item in plugins[:30]:
                lines.append(
                    f"• {item.name} v{item.version} — {self._clip(item.description, 100)} "
                    f"(skills {item.skills_count}, tools {item.tools_count})"
                )
            return "\n".join(lines)

        if cmd == "/todo":
            return self._todo(msg.chat_id, args)

        if cmd in ("/cron", "/tasks"):
            return await self._cron(msg, args)

        if cmd in ("/gateway", "/gateways", "/bot"):
            return self._gateway(args)

        if cmd in ("/security", "/safe", "/guard"):
            return self._security()

        if cmd in ("/computer", "/gui", "/screen"):
            return await self._computer(args)

        if cmd in ("/toolsets", "/toolset"):
            return self._toolsets(args)

        if cmd in ("/resume", "/restore"):
            return self._resume(msg.chat_id, args)

        if cmd in ("/sessions", "/history"):
            prefix = self._owned_session_prefix(msg.chat_id)
            sessions = [
                row for row in g.memory.list_sessions(limit=100)
                if row.get("id") == prefix or str(row.get("id", "")).startswith(prefix + "_")
            ]
            if not sessions:
                return "No saved sessions for this chat."
            lines = [f"Your Chat Sessions ({len(sessions)})"]
            for row in sessions[:15]:
                lines.append(f"• {row['id']} — {self._clip(row.get('title'), 80)}")
            lines.append("\\nUse /resume <session-id>.")
            return "\\n".join(lines)

        if cmd in ("/memory", "/mem"):
            action = args[0].lower() if args else "history"
            if action in ("proposals", "queue"):
                proposals = g.memory.list_memory_proposals(status="pending", limit=20)
                if not proposals:
                    return "No pending memory proposals."
                lines = [f"Pending Memory Proposals ({len(proposals)})"]
                for item in proposals[:20]:
                    lines.append(f"• #{item['id']} · {item['key']} — {self._clip(item.get('content'), 160)}")
                lines.append("\\nUse /memory review <id> approve|reject.")
                return "\\n".join(lines)
            if action == "observations":
                observations = g.memory.list_learning_observations(status="observed", limit=20)
                if not observations:
                    return "No unreviewed learning observations."
                lines = [f"Learning Observations ({len(observations)})"]
                for item in observations[:20]:
                    lines.append(f"• #{item['id']} · {item['event_type']} · {self._clip(item.get('observation'), 160)}")
                return "\\n".join(lines)
            if action == "review" and len(args) >= 3 and args[1].isdigit():
                reason = " ".join(args[3:]).strip() if len(args) > 3 else ""
                try:
                    changed = g.memory.review_memory_proposal(
                        proposal_id=int(args[1]), decision=args[2].lower(),
                        reviewer=f"gateway:{g.platform_name}:{msg.user_id}", reason=reason,
                    )
                    return f"Memory proposal #{args[1]} {'reviewed' if changed else 'not found/already reviewed'}."
                except ValueError as exc:
                    return f"Memory review failed: {exc}"
            if action == "dismiss" and len(args) >= 2 and args[1].isdigit():
                reason = " ".join(args[2:]).strip() if len(args) > 2 else "Dismissed from gateway."
                changed = g.memory.dismiss_learning_observation(int(args[1]), reason=reason)
                return f"Learning observation #{args[1]} {'dismissed' if changed else 'not found/already reviewed'}."
            return None

        if cmd == "/rename":
            title = text.split(maxsplit=1)[1].strip() if len(parts) > 1 else ""
            if not title:
                return "Usage: /rename <session title>"
            sid = self._current_session(msg.chat_id)
            return (
                f"Session renamed to {title}."
                if g.memory.rename_session(sid, title)
                else f"Could not rename session {sid}."
            )

        if cmd in ("/update", "/upgrade"):
            action = args[0].lower() if args else "apply"
            if action in ("check", "status"):
                try:
                    from ..updater import check_for_update
                    info = await check_for_update(force=True)
                    if isinstance(info, dict):
                        version = info.get("latest_version") or info.get("version") or "unknown"
                        available = info.get("update_available", info.get("has_update", False))
                        return f"Update check complete. Latest: {version}; update available: {available}."
                    return "Update check: " + self._clip(info, 1500)
                except Exception as exc:
                    return f"Update check failed: {exc}"
            return "Applying an update replaces the running worker. Run /update from the local Nolthira terminal."

        if cmd in ("/setup", "/onboarding"):
            return "The onboarding wizard needs interactive terminal input. Run /setup in the local Nolthira terminal."

        if cmd == "/sandbox":
            return self._sandbox(args)

        if cmd == "/mascot":
            return "Piko mascot rendering is terminal-specific. Run /mascot in the local Nolthira terminal."

        if cmd in ("/steer", "/redirect", "/queue"):
            if cmd == "/steer":
                return "Live turn steering is currently a CLI-only control. Send a follow-up message here, or use /stop and send the revised instruction."
            if cmd == "/redirect":
                active = g._active_tasks.get(msg.chat_id)
                if active and not active.done():
                    active.cancel()
                    return "Current turn interrupted. Send the replacement prompt as your next message."
                return "No active turn. Send the replacement prompt as a normal message."
            return "Gateway messages are serialized per chat and run after the active turn. The live queue inspector/clear controls are available in the CLI."

        if cmd in ("/clear", "/cls"):
            sid = g.reset_session(msg.chat_id)
            return f"Fresh conversation context started: {sid}."

        return None

    async def _provider(self, args: list[str]) -> str:
        g = self.gateway
        store = ProviderConfigStore()
        action = args[0].lower() if args else "list"
        if action in ("status", "current"):
            active = store.get_active_profile() or {}
            provider = ProviderManager.detect_active_provider(g.llm.api_base)
            return (
                "Active Provider\n"
                f"• Name: {active.get('name') or provider.name}\n"
                f"• ID: {active.get('id') or provider.id}\n"
                f"• API Base: {g.llm.api_base}\n"
                f"• Model: {g.llm.model}\n"
                f"• Auth: {active.get('auth_type') or 'api_key'}"
            )

        if action == "switch":
            if len(args) < 2:
                return "Usage: /provider switch <provider-id>. Use /provider to list providers."
            provider_id = args[1].strip().lower()
            provider = ProviderManager.get_provider(provider_id)
            if provider is None:
                return f"Unknown provider {provider_id}. Use /provider to list providers."
            saved = store.get_profile(provider_id) or {}
            api_base = str(saved.get("api_base") or provider.default_base or "").rstrip("/")
            auth_type = str(saved.get("auth_type") or ("oauth" if provider_id == "mallss_nexus_route" else "api_key"))
            api_key = str(saved.get("api_key") or "")
            token_provider = None

            if provider_id == "mallss_nexus_route" or auth_type == "oauth":
                from ..providers.nexus_route_oauth import NexusRouteOAuth
                oauth = NexusRouteOAuth()
                if not oauth.has_session() or oauth.needs_reauth():
                    return (
                        "Mallss Nexus Route account is not connected. Run /auth reconnect in the local "
                        "Nolthira terminal, approve the device code, then retry the provider switch."
                    )
                token_provider = oauth.get_access_token
                auth_type = "oauth"
                api_key = ""
            elif not api_key and provider.env_key:
                api_key = os.getenv(provider.env_key, "").strip()
            elif provider.is_local and not api_key:
                api_key = "ollama"

            if not api_base:
                return f"Provider {provider_id} has no configured API base URL."
            if not api_key and token_provider is None and not provider.is_local:
                return (
                    f"Provider {provider.name} has no saved credential. Configure it first in the local "
                    "terminal, then retry the switch."
                )

            profile = store.save_profile(
                provider_id=provider.id,
                name=provider.name,
                api_base=api_base,
                api_key=api_key,
                model=str(saved.get("model") or g.llm.model),
                is_local=provider.is_local,
                protocol=provider.protocol,
                auth_type=auth_type,
                activate=True,
            )
            g.llm.api_base = api_base
            g.llm.api_key = api_key
            g.llm.token_provider = token_provider
            g.llm.model = str(profile.get("model") or g.llm.model)
            config.API_BASE = api_base
            config.API_KEY = api_key
            config.MODEL = g.llm.model
            try:
                g.llm.context_window = await ProviderManager.get_model_context_window(
                    model_id=g.llm.model,
                    api_base=api_base,
                    api_key=api_key,
                    token_provider=token_provider,
                )
            except Exception:
                g.llm.context_window = 0
            return f"Active provider switched to {provider.name} ({provider_id}); model: {g.llm.model}."

        providers = ProviderManager.list_providers()
        active_id = store.get_active_provider_id() or ProviderManager.detect_active_provider(g.llm.api_base).id
        lines = ["Available Providers"]
        for provider in providers:
            marker = "▶" if provider.id == active_id else "•"
            saved = store.get_profile(provider.id) or {}
            auth = str(saved.get("auth_type") or ("oauth" if provider.id == "mallss_nexus_route" else "api_key"))
            ready = "configured" if (saved.get("api_key") or provider.env_key or auth == "oauth" or provider.is_local) else "credential needed"
            lines.append(f"{marker} {provider.id} — {provider.name} ({ready})")
        lines.append("\nUse /provider status or /provider switch <provider-id>.")
        return "\n".join(lines)

    async def _mcp(self, args: list[str]) -> str:
        manager = self.gateway.mcp_manager
        if manager is None:
            return "MCP manager is not available in this gateway worker."
        action = args[0].lower() if args else "list"
        if action in ("remove", "rm", "del") and len(args) > 1:
            ok = await manager.remove_server(args[1], self.gateway.registry)
            return f"{'Removed' if ok else 'No matching MCP server'}: {args[1]}."
        if action == "reload":
            try:
                result = await manager.reload(self.gateway.registry)
                return "MCP reload completed. " + self._clip(result, 1200)
            except Exception as exc:
                return f"MCP reload failed: {exc}"
        if action == "add":
            return "Adding an MCP server requires transport-specific configuration. Use the local CLI /mcp add wizard, then run /mcp reload here."
        rows = manager.get_status()
        if not rows:
            return "No MCP servers configured."
        lines = [f"MCP Servers ({len(rows)})"]
        for row in rows[:25]:
            lines.append(
                f"• {row.get('name')} — {row.get('status')} · {row.get('transport')} · {row.get('tools', 0)} tools"
            )
        lines.append("\nUse /mcp reload or /mcp remove <name>.")
        return "\n".join(lines)

    def _todo(self, chat_id: str, args: list[str]) -> str:
        store = TodoStore(config.NOLTHIRA_HOME / "todos")
        session_id = self._current_session(chat_id)
        action = args[0].lower() if args else "list"
        try:
            if action == "list":
                result = store.list(session_id)
                tasks = result.get("tasks", [])
                if not tasks:
                    return "No tasks in this chat session. Use /todo add <title>."
                lines = [f"Tasks ({len(tasks)})"]
                for task in tasks[:30]:
                    lines.append(f"• {task.get('id')} · {task.get('status')} · {task.get('priority')} — {self._clip(task.get('title'), 100)}")
                return "\n".join(lines)
            if action == "add":
                title = " ".join(args[1:]).strip()
                if not title:
                    return "Usage: /todo add <task title>"
                result = store.add(session_id, title)
                task = result.get("task", {})
                return f"Added task {task.get('id')}: {task.get('title')}"
            if action in ("start", "block", "complete", "remove", "update"):
                if len(args) < 2:
                    return f"Usage: /todo {action} <task-id>"
                task_id = args[1]
                if action == "remove":
                    store.remove(session_id, task_id)
                    return f"Removed task {task_id}."
                status = {"start": "in_progress", "block": "blocked", "complete": "completed"}.get(action)
                title = " ".join(args[2:]).strip() if action == "update" and len(args) > 2 else None
                store.update(session_id, task_id, title=title, status=status)
                return f"Updated task {task_id}."
            return "Usage: /todo [list|add <title>|start <id>|block <id>|complete <id>|update <id> <title>|remove <id>]"
        except Exception as exc:
            return f"Todo command failed: {exc}"

    async def _cron(self, msg: Any, args: list[str]) -> str:
        scheduler = self.gateway.cron_scheduler
        if scheduler is None:
            return "Cron scheduler is not available in this gateway worker."
        action = args[0].lower() if args else "list"
        if action in ("pause", "resume", "cancel") and len(args) > 1 and args[1].isdigit():
            task_id = int(args[1])
            changed = getattr(scheduler, f"{action}_task")(task_id)
            return f"{'Updated' if changed else 'Task not found or unchanged'} cron task #{task_id}."
        if action == "run":
            return "Manual cron execution is available in the local CLI. Use /cron list here to inspect tasks."
        tasks = scheduler.list_tasks()
        if not tasks:
            return "No scheduled tasks."
        lines = [f"Scheduled Tasks ({len(tasks)})"]
        for item in tasks[:25]:
            lines.append(
                f"• #{item.get('id')} · {item.get('status')} · "
                f"{self._clip(item.get('name') or item.get('instruction'), 100)} ({item.get('schedule')})"
            )
        lines.append("\nUse /cron pause|resume|cancel <id>.")
        return "\n".join(lines)

    def _gateway(self, args: list[str]) -> str:
        from .daemon import GatewayDaemonManager
        action = args[0].lower() if args else "status"
        target = args[1].lower() if len(args) > 1 else "all"
        daemon = GatewayDaemonManager()
        try:
            if action not in ("status", "start", "stop", "restart"):
                if action == "setup":
                    return "Gateway setup requires interactive credentials. Run /gateway setup in the local terminal."
                return "Usage: /gateway [status|start|stop|restart] [all|telegram|discord|whatsapp|slack|email]"
            current = self.gateway.platform_name.lower()
            if action in ("stop", "restart") and target in ("all", current):
                return "To avoid terminating the bot before it replies, stop/restart this gateway from the local CLI. Other workers can still be managed here."
            results = getattr(daemon, action)(target)
        except (ValueError, OSError) as exc:
            return f"Gateway command failed: {exc}"
        lines = [f"Gateway {action.title()} · {target}"]
        for platform, status in results.items():
            lines.append(f"• {platform}: {status}")
        return "\n".join(lines)

    def _security(self) -> str:
        g = self.gateway
        return (
            "Security Status\n"
            f"• Gateway allow-all: {g.is_allow_all()}\n"
            f"• Allow-listed users: {len(g.get_allowed_users())}\n"
            f"• Authorization required: {not g.is_allow_all()}\n"
            f"• Max agent steps: {g.max_steps}\n"
            "• Tool allow/deny policy: enforced by the active toolset profile"
        )

    async def _computer(self, args: list[str]) -> str:
        action = args[0].lower() if args else "status"
        tool = self.gateway.registry.get("computer")
        if tool is None:
            return "Computer tool is not enabled in this gateway's toolset."
        if action in ("status", "info"):
            return "Computer tool is registered. Desktop control depends on the gateway host's display/session."
        if action in ("screenshot", "shot"):
            try:
                result = await tool.execute(action="screenshot")
                return "Screenshot result: " + self._clip(result, 2500)
            except Exception as exc:
                return f"Screenshot failed: {exc}"
        return "Usage: /computer [status|screenshot]"

    def _toolsets(self, args: list[str]) -> str:
        manager = self.gateway.toolset_manager
        if manager is None:
            return "Toolset manager is not available in this gateway worker."
        action = args[0].lower() if args else "list"
        if action == "use" and len(args) > 1:
            manager.set_default_profile(args[1])
            manager.apply(self.gateway.registry, args[1])
            return f"Gateway toolset profile changed to {args[1]}. Restart other workers to apply there."
        if action in ("enable", "disable") and len(args) > 1:
            manager.set_toolset(manager.default_profile, args[1], enabled=(action == "enable"))
            manager.apply(self.gateway.registry, manager.default_profile)
            return f"Toolset {args[1]} {action}d in profile {manager.default_profile}."
        rows = manager.list_profiles()
        lines = [f"Toolset Profiles ({len(rows)})"]
        for item in rows:
            mark = "▶ " if item.get("name") == manager.default_profile else "• "
            lines.append(mark + f"{item.get('name')}: {', '.join(item.get('enabled_toolsets', []))}")
        lines.append("\nUse /toolsets use <profile> or /toolsets enable|disable <toolset>.")
        return "\n".join(lines)

    def _resume(self, chat_id: str, args: list[str]) -> str:
        prefix = self._owned_session_prefix(chat_id)
        sessions = [
            row for row in self.gateway.memory.list_sessions(limit=100)
            if row.get("id") == prefix or str(row.get("id", "")).startswith(prefix + "_")
        ]
        if not args:
            if not sessions:
                return "No saved sessions for this chat."
            lines = ["Your Chat Sessions"]
            for row in sessions[:15]:
                lines.append(f"• {row['id']} — {self._clip(row.get('title'), 80)}")
            lines.append("\nUse /resume <session-id>.")
            return "\n".join(lines)
        target = args[0].strip()
        if target != prefix and not target.startswith(prefix + "_"):
            return "That session does not belong to this chat. Use /sessions to see your sessions."
        if not self.gateway.memory.get_session(target):
            return f"Session {target} was not found."
        self.gateway._session_map[prefix] = target
        history = self.gateway.memory.get_session_history(target)
        preview = [f"Resumed session {target}."]
        for item in history[-8:]:
            content = self._clip(item.get("content", ""), 220)
            if content:
                preview.append(f"• {item.get('role', '?')}: {content}")
        return "\n".join(preview)

    def _sandbox(self, args: list[str]) -> str:
        action = args[0].lower() if args else "status"
        if action in ("local", "docker", "ssh"):
            config.EXEC_BACKEND = action
            os.environ["NOLTHIRA_EXEC_BACKEND"] = action
            try:
                ProviderManager.update_env_file({"NOLTHIRA_EXEC_BACKEND": action}, config.ENV_PATH)
            except Exception as exc:
                return f"Backend changed in this worker but could not persist to .env: {exc}"
            return f"Execution backend set to {action}. Restart other gateway workers to apply."
        return (
            "Execution Sandbox\n"
            f"• Backend: {config.EXEC_BACKEND}\n"
            f"• Docker image: {config.DOCKER_IMAGE}\n"
            f"• SSH host: {config.SSH_HOST or '(not set)'}\n"
            "Usage: /sandbox [local|docker|ssh]"
        )
