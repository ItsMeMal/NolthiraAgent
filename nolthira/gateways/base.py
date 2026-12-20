import os
import time
import uuid
import asyncio
import datetime
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable

from ..config import config
from ..core.agent import NolthiraAgent
from ..core.llm import LLMClient
from ..memory import SQLiteMemory
from ..skills import SkillManager
from ..tools.base import ToolRegistry
from ..providers.manager import ProviderManager


def parse_allow_list(raw: str) -> List[str]:
    """Parse comma-separated allowlist IDs or usernames cleanly."""
    if not raw:
        return []
    return [item.strip().lstrip("@") for item in raw.split(",") if item.strip()]


def chunk_text(text: str, max_length: int = 4000) -> List[str]:
    """Split long agent responses along newline/whitespace boundaries for messaging platforms."""
    if not text:
        return []
    if len(text) <= max_length:
        return [text]

    chunks: List[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_length:
            chunks.append(remaining)
            break

        split_at = remaining.rfind("\n\n", 0, max_length)
        if split_at == -1:
            split_at = remaining.rfind("\n", 0, max_length)
        if split_at == -1:
            split_at = remaining.rfind(" ", 0, max_length)
        if split_at <= 0:
            split_at = max_length

        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()

    return [c for c in chunks if c]


MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def safe_filename(name: str, fallback: str = "file") -> str:
    """Strip path parts and unsafe characters from a platform-supplied filename."""
    import re
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = re.sub(r"[^\w.\- ]", "_", base, flags=re.UNICODE).strip(" .")
    return (base or fallback)[:120]


def save_attachment_bytes(data: bytes, filename: str, platform: str, chat_id: str,
                          mime: str = "") -> Optional[Dict[str, Any]]:
    """Save received file bytes under <workspace>/inbox/<platform>/ and describe it.

    Returns None when the file is empty or larger than MAX_ATTACHMENT_BYTES.
    The returned path is relative to the workspace so the agent's file tools can open it.
    """
    if not data or len(data) > MAX_ATTACHMENT_BYTES:
        return None
    root = Path(config.ROOT_DIR)
    folder = root / "inbox" / platform
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = safe_filename(filename)
    target = folder / f"{stamp}-{uuid.uuid4().hex[:6]}-{name}"
    target.write_bytes(data)
    try:
        rel = target.relative_to(root).as_posix()
    except ValueError:
        rel = str(target)
    return {"path": rel, "name": name, "mime": mime, "size": len(data)}


def describe_attachments(attachments: List[Dict[str, Any]]) -> str:
    """Text block telling the agent which files the user sent and how to open them."""
    if not attachments:
        return ""
    lines = ["[Pengguna mengirim file — sudah tersimpan di workspace:]"]
    for a in attachments:
        ext = os.path.splitext(a.get("name", ""))[1].lower()
        hint = "gambar → pakai view_image" if ext in IMAGE_EXTS else "baca dengan read_file / tool yang sesuai"
        size_kb = max(1, int(a.get("size", 0)) // 1024)
        lines.append(f"- {a['path']} ({a.get('name','')}, {size_kb} KB) — {hint}")
    return "\n".join(lines)


@dataclass
class GatewayMessage:
    """Normalized incoming message from any messaging gateway platform."""
    platform: str
    user_id: str
    chat_id: str
    text: str
    username: str = ""
    display_name: str = ""
    is_group: bool = False
    message_id: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    # Files received with the message: [{"path": <workspace-relative path>, "name": str, "mime": str, "size": int}]
    attachments: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class GatewayStatus:
    """Runtime telemetry and configuration state for a messaging gateway."""
    platform: str
    configured: bool
    running: bool
    identity: str = ""
    messages_handled: int = 0
    allowed_users_count: int = 0
    allow_all: bool = False
    started_at: str = ""
    last_error: str = ""
    mode: str = ""


class BaseGateway(ABC):
    """Abstract base class for Nolthira messaging gateways (Hermes-style unified bridge)."""

    platform_name: str = "base"

    def __init__(
        self,
        llm_client: LLMClient,
        memory: SQLiteMemory,
        skill_manager: SkillManager,
        registry: ToolRegistry,
        soul_path: Path = config.SOUL_PATH,
        max_steps: int = config.MAX_STEPS,
        on_log: Optional[Callable[[str, str], None]] = None,
        cron_scheduler: Optional[Any] = None,
        mcp_manager: Optional[Any] = None,
        plugin_manager: Optional[Any] = None,
        toolset_manager: Optional[Any] = None,
    ):
        self.llm = llm_client
        self.memory = memory
        self.skill_manager = skill_manager
        self.registry = registry
        self.soul_path = soul_path
        self.max_steps = max_steps
        self.on_log = on_log
        self.cron_scheduler = cron_scheduler
        self.mcp_manager = mcp_manager
        self.plugin_manager = plugin_manager
        self.toolset_manager = toolset_manager
        from .commands import GatewayCommandRouter
        self.command_router = GatewayCommandRouter(self)

        self.running: bool = False
        self.identity: str = ""
        self.messages_handled: int = 0
        self.started_at: str = ""
        self.last_error: str = ""
        self.mode: str = ""

        self._session_map: Dict[str, str] = {}
        self._chat_locks: Dict[str, asyncio.Lock] = {}
        self._active_tasks: Dict[str, asyncio.Task] = {}
        self._auth_notice_last_sent: float = 0.0

    def log(self, level: str, message: str):
        if self.on_log:
            try:
                self.on_log(self.platform_name, f"[{level}] {message}")
            except Exception:
                pass

    def _authentication_failure_notice(self, error_text: str) -> tuple[bool, Optional[str]]:
        """Detect expired provider credentials and throttle user-facing gateway notices."""
        error_low = str(error_text or "").lower()
        markers = (
            "refresh token", "oauth", "invalid_grant", "http 401",
            "access token", "login expired", "session expired",
            "authentication could not be renewed",
            "session was rejected by the authorization server",
            "sign in again with /provider",
            "authorization server",
        )
        if not any(marker in error_low for marker in markers):
            return False, None

        now = time.monotonic()
        if self._auth_notice_last_sent and now - self._auth_notice_last_sent < 900:
            return True, None

        self._auth_notice_last_sent = now
        return True, (
            "⚠️ Nolthira tidak bisa mengakses AI karena sesi akun provider sudah kedaluwarsa "
            "atau ditolak. Buka terminal Nolthira, jalankan /provider, lalu login kembali. "
            "Setelah berhasil, jalankan: nolthira gateway restart "
            + self.platform_name
            + ". Error yang sama tidak akan dikirim berulang-ulang."
        )

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if required credentials/config are present."""

    @abstractmethod
    def get_allowed_users(self) -> List[str]:
        """Return configured allow-list of user IDs/usernames."""

    def is_allow_all(self) -> bool:
        return os.getenv("GATEWAY_ALLOW_ALL_USERS", "false").lower() in ("true", "1", "yes")

    def is_authorized(self, user_id: str, username: str = "") -> bool:
        """Enforce Hermes-style allow-list security by default."""
        if self.is_allow_all():
            return True
        allowed = [a.lower() for a in self.get_allowed_users()]
        if not allowed:
            return False
        uid = str(user_id).strip().lower()
        uname = str(username).strip().lstrip("@").lower()
        return uid in allowed or (uname and uname in allowed)

    def get_session_id(self, chat_id: str) -> str:
        """Return persistent session ID scoped to platform + chat_id."""
        key = f"{self.platform_name}_{chat_id}"
        if key not in self._session_map:
            self._session_map[key] = key
        return self._session_map[key]

    def reset_session(self, chat_id: str) -> str:
        """Start a fresh isolated session context for the chat."""
        key = f"{self.platform_name}_{chat_id}"
        new_sid = f"{key}_{uuid.uuid4().hex[:6]}"
        self._session_map[key] = new_sid
        return new_sid

    def _get_lock(self, chat_id: str) -> asyncio.Lock:
        if chat_id not in self._chat_locks:
            self._chat_locks[chat_id] = asyncio.Lock()
        return self._chat_locks[chat_id]

    async def transcribe_audio(self, audio_bytes: bytes, filename: str = "voice.ogg") -> Optional[str]:
        """Transcribe voice memos via OpenAI-compatible /audio/transcriptions endpoint."""
        if not audio_bytes or not config.API_KEY or config.API_KEY == "your_api_key_here":
            return None
        try:
            import httpx
            whisper_model = os.getenv("NOLTHIRA_WHISPER_MODEL", "whisper-1")
            url = f"{config.API_BASE.rstrip('/')}/audio/transcriptions"
            headers = {"Authorization": f"Bearer {config.API_KEY}"}
            files = {"file": (filename, audio_bytes, "audio/ogg")}
            data = {"model": whisper_model}
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(url, headers=headers, files=files, data=data)
                if resp.status_code == 200:
                    j = resp.json()
                    txt = (j.get("text") or "").strip()
                    return txt or None
        except Exception as exc:
            self.log("WARN", f"Voice transcription failed: {exc}")
        return None

    async def process_message(self, msg: GatewayMessage) -> Optional[str]:
        """Authorize, normalize, execute NolthiraAgent reasoning, and return formatted reply."""
        if not self.is_authorized(msg.user_id, msg.username):
            self.log("WARN", f"Unauthorized access blocked from user={msg.user_id} (@{msg.username})")
            return (
                f"🔒 *Access Denied (Nolthira Security Guard)*\n"
                f"Your {self.platform_name.capitalize()} ID `{msg.user_id}` is not on the allow-list.\n"
                f"Add `{msg.user_id}` to your gateway allow-list in `.env` or set `GATEWAY_ALLOW_ALL_USERS=true`."
            )

        text = (msg.text or "").strip()
        attachments = list(getattr(msg, "attachments", None) or [])
        if not text and not attachments:
            return None

        cmd = text.lower().split()[0] if text else ""

        # Route CLI command equivalents before treating message text as an AI prompt.
        command_reply = await self.command_router.handle(msg, text, cmd)
        if command_reply is not None:
            return command_reply

        if cmd in ("/stop", "/cancel", "/interrupt"):
            active_task = self._active_tasks.get(msg.chat_id)
            if active_task and not active_task.done():
                active_task.cancel()
                self.log("INFO", f"Interrupted active AI task in chat {msg.chat_id}")
                return "🛑 Interrupted! Stopped the current AI task."
            return "ℹ️ No active AI task is running right now."

        if cmd in ("/start", "/help", "/commands", "/command", "/?"):
            return (
                f"⚡ *Nolthira Agent* · `{self.platform_name.capitalize()}` Gateway\n\n"
                f"Model: `{self.llm.model}`\n"
                f"User ID: `{msg.user_id}`\n"
                f"Session: `{self.get_session_id(msg.chat_id)}`\n\n"
                f"*📋 Commands:*\n"
                f"• `/stop` · `/cancel` — Interrupt the active AI response\n"
                f"• `/redirect <prompt>` — Cancel current turn; send replacement next\n"
                f"• `/steer` · `/queue` — Live controls are CLI-only; gateway messages are serialized\n"
                f"• `/new` · `/reset` · `/clear` — Fresh conversation context\n"
                f"• `/mode [id]` — Change agent mode\n"
                f"• `/models` · `/model [id]` — List or switch model\n"
                f"• `/provider` — List, inspect, or switch provider\n"
                f"• `/fallback` — Automatic model failover status\n"
                f"• `/tokens` · `/usage` — Token and context usage\n"
                f"• `/auth [status|reconnect|logout]` — Provider account session\n"
                f"• `/status` · `/config` — Runtime status and config\n"
                f"• `/memory` · `/sessions` · `/resume <id>` · `/rename <title>`\n"
                f"• `/compact` — Summarize older turns while preserving recent context\n"
                f"• `/skills` · `/tools` · `/toolsets` — Agent tools and profiles\n"
                f"• `/todo` · `/cron` — Task plans and scheduled jobs\n"
                f"• `/mcp` · `/plugins` — Extensions and MCP servers\n"
                f"• `/computer` · `/security` · `/sandbox` — Runtime controls\n"
                f"• `/gateway` — Inspect/manage gateway workers\n"
                f"• `/github` · `/team` — GitHub App and AI Team\n"
                f"• `/update check` — Check for updates\n"
                f"• `/setup` · `/mascot` — Terminal-only interactive features\n"
                f"• `/help` — This menu\n\n"
                f"Send any message to chat with Nolthira!"
            )

        if cmd in ("/new", "/reset", "/clear"):
            new_sid = self.reset_session(msg.chat_id)
            return f"✨ Fresh session started: `{new_sid}`"

        if cmd in ("/status", "/info"):
            skills_count = len(self.skill_manager.load_all_skills())
            tools_count = len(self.registry.get_all())
            return (
                f"📊 *Nolthira Gateway Status*\n"
                f"• Platform: `{self.platform_name.capitalize()}`\n"
                f"• Model: `{self.llm.model}`\n"
                f"• Session: `{self.get_session_id(msg.chat_id)}`\n"
                f"• Tools: `{tools_count}` | Skills: `{skills_count}`\n"
                f"• Messages Handled: `{self.messages_handled}`\n"
                f"• Running Since: `{self.started_at or 'unknown'}`"
            )

        if cmd in ("/mode", "/modes"):
            from ..core.modes import AGENT_MODES, MODE_ORDER, get_mode
            parts = text.split(maxsplit=1)
            if len(parts) >= 2:
                req = parts[1].strip().lower()
                if req not in AGENT_MODES:
                    return f"❌ Unknown mode `{req}`. Available: {', '.join(MODE_ORDER)}"
                spec = get_mode(req)
                config.AGENT_MODE = spec.id
                return f"{spec.icon} Agent mode switched to *{spec.label}* — {spec.short_desc}"
            cur = get_mode(getattr(config, "AGENT_MODE", "auto"))
            lines = [f"◈ *Agent Mode* (active: `{cur.id}`)\n"]
            for mid in MODE_ORDER:
                m = AGENT_MODES[mid]
                mark = "▶" if m.id == cur.id else "•"
                lines.append(f"{mark} `{m.id}` — {m.short_desc}")
            lines.append("\nUsage: `/mode <auto|plan|code|ask|turbo>`")
            return "\n".join(lines)

        if cmd in ("/model", "/models"):
            parts = text.split(maxsplit=1)
            if len(parts) >= 2:
                # Switch model
                new_model = parts[1].strip()
                self.llm.model = new_model
                config.MODEL = new_model
                return f"✔ Switched to `{new_model}`"
            # List available models
            try:
                provider = ProviderManager.detect_active_provider(self.llm.api_base)
                models, stats = await ProviderManager.get_models_with_health(
                    provider, api_key=self.llm.api_key, api_base=self.llm.api_base,
                    check_health=False, token_provider=getattr(self.llm, "token_provider", None)
                )
                current = self.llm.model
                lines = [f"🤖 *Available Models* (active: `{current}`)\n"]
                for m in models[:25]:
                    marker = "▶" if m.id == current else "•"
                    st_icon = "🟢" if m.status == "active" else "⚪"
                    ctx = f" [{m.context}]" if m.context and m.context != "Auto" else ""
                    tag = f" `{m.tag}`" if m.tag else ""
                    lines.append(f"{marker} {st_icon} `{m.id}`{tag}{ctx}")
                if stats.get("down_excluded", 0) > 0:
                    lines.append(f"\n⛔ Excluded {stats['down_excluded']} down model(s) (re-checked tomorrow)")
                lines.append(f"\nUsage: `/model <id>` to switch")
                return "\n".join(lines)
            except Exception as e:
                return f"🤖 Active model: `{self.llm.model}`\n❌ Could not fetch model list: {e}"

        if cmd in ("/fallback", "/failover"):
            fallback_enabled = callable(getattr(self.llm, "fallback_model_provider", None))
            if fallback_enabled:
                return (
                    f"🔁 *Automatic Model Failover*\n"
                    f"• Status: *Enabled*\n"
                    f"• Primary: `{self.llm.model}`\n"
                    f"• Trigger: after the primary model exhausts its retries\n"
                    f"• Candidates: up to 5 compatible models from the active provider's `/models` catalog\n"
                    f"• Authentication failures (401/403): no model switch\n\n"
                    f"No manual fallback list is required."
                )
            return (
                f"🔁 *Automatic Model Failover*\n"
                f"• Status: *Unavailable in this gateway runtime*\n"
                f"The active provider's model-catalog discovery is not configured."
            )

        if cmd in ("/memory", "/mem"):
            parts = text.split(maxsplit=1)
            limit = 10
            try:
                limit = int(parts[1].strip())
            except Exception:
                pass
            try:
                session_id = self.get_session_id(msg.chat_id)
                memories = self.memory.get_history(session_id, limit=limit)
                if not memories:
                    return "🧠 No memories in this session yet."
                lines = [f"🧠 *Last {min(limit, len(memories))} messages:*"]
                for i, m in enumerate(memories[-limit:], 1):
                    role = m.get("role", "?")
                    content_text = (m.get("content") or "")[:80].replace("\n", " ")
                    suffix = "…" if len(m.get("content", "")) > 80 else ""
                    lines.append(f"{i}. [{role}] {content_text}{suffix}")
                return "\n".join(lines)
            except Exception as e:
                return f"❌ Memory error: {e}"

        if cmd in ("/skills", "/skill"):
            try:
                skills = self.skill_manager.load_all_skills()
                if not skills:
                    return "📚 No skills loaded."
                lines = [f"📚 *Loaded Skills ({len(skills)}):*"]
                for s in skills:
                    name = getattr(s, "name", None) or getattr(s, "id", None) or str(s)
                    desc = (getattr(s, "description", "") or "")[:60]
                    lines.append(f"• `{name}` — {desc}" if desc else f"• `{name}`")
                return "\n".join(lines)
            except Exception as e:
                return f"❌ Skills error: {e}"

        if cmd in ("/tools", "/tool"):
            try:
                tools = self.registry.get_all()
                if not tools:
                    return "🔧 No tools registered."
                lines = [f"🔧 *Available Tools ({len(tools)}):*"]
                for t in tools:
                    name = getattr(t, "name", None) or str(t)
                    desc = (getattr(t, "description", "") or "")[:60]
                    lines.append(f"• `{name}` — {desc}" if desc else f"• `{name}`")
                return "\n".join(lines)
            except Exception as e:
                return f"❌ Tools error: {e}"

        if cmd in ("/config", "/env", "/settings"):
            try:
                session_id = self.get_session_id(msg.chat_id)
                tools_count = len(self.registry.get_all())
                skills_count = len(self.skill_manager.load_all_skills())
                api_base = getattr(self.llm, "api_base", None) or config.API_BASE
                return (
                    f"⚙️ *Active Config*\n"
                    f"• Model: `{self.llm.model}`\n"
                    f"• API Base: `{api_base}`\n"
                    f"• Platform: `{self.platform_name.capitalize()}`\n"
                    f"• Session: `{session_id}`\n"
                    f"• Tools: `{tools_count}` | Skills: `{skills_count}`\n"
                    f"• Max Steps: `{self.max_steps}`\n"
                    f"• Allow All Users: `{self.is_allow_all()}`\n"
                    f"• Allowed Users: `{len(self.get_allowed_users())}`"
                )
            except Exception as e:
                return f"❌ Config error: {e}"

        if cmd in ("/sessions", "/history"):
            try:
                prefix = f"{self.platform_name}_{msg.chat_id}"
                sessions = [row for row in self.memory.list_sessions(limit=100)
                            if row.get("id") == prefix or str(row.get("id", "")).startswith(prefix + "_")]
                if not sessions:
                    return "📂 No saved sessions for this chat yet."
                lines = [f"📂 *Your Chat Sessions ({len(sessions)}):*"]
                for row in sessions[:15]:
                    lines.append(f"• `{row['id']}` — {row.get('title') or 'Untitled'}")
                lines.append("\nUse `/resume <session-id>` to switch this chat to one of your sessions.")
                return "\n".join(lines)
            except Exception as e:
                return f"Session error: {e}"

        if cmd == "/github" or text.startswith("/github "):
            from nolthira.github_app.commands import handle_github_command, HELP_TEXT
            replies = []
            async def _send(t):
                replies.append(t)
            sub_args = text.split()[1:]  # tokens after /github
            await handle_github_command(sub_args, _send)
            return "\n\n".join(replies) if replies else HELP_TEXT

        if cmd in ("/team", "/ai-team") or text.startswith("/team ") or text.startswith("/ai-team "):
            from nolthira.team.commands import handle_team_command, HELP_TEXT as TEAM_HELP
            replies = []
            async def _team_send(t):
                replies.append(t)
            team_args = text.split()[1:]
            await handle_team_command(
                team_args,
                _team_send,
                self.llm,
                memory=self.memory,
                skill_manager=self.skill_manager,
                root_dir=config.ROOT_DIR,
                parent_registry=self.registry,
                include_persistent_memory=False,
            )
            return "\n\n".join(replies) if replies else TEAM_HELP

        lock = self._get_lock(msg.chat_id)
        async with lock:
            session_id = self.get_session_id(msg.chat_id)
            agent = NolthiraAgent(
                llm_client=self.llm,
                memory=self.memory,
                skill_manager=self.skill_manager,
                registry=self.registry,
                soul_path=self.soul_path,
                max_steps=self.max_steps,
                session_id=session_id,
                include_persistent_memory=False,
                enable_learning_capture=False,
            )
            self.log("INFO", f"Handling message from {msg.username or msg.user_id} in chat {msg.chat_id}")
            agent_input = text
            if attachments:
                note = describe_attachments(attachments)
                agent_input = f"{text}\n\n{note}" if text else note
            task = asyncio.create_task(agent.run(agent_input))
            self._active_tasks[msg.chat_id] = task
            try:
                reply = await task
                if isinstance(reply, str) and reply.startswith("Agent Error during LLM completion:"):
                    is_auth_error, notice = self._authentication_failure_notice(reply)
                    if is_auth_error:
                        self.last_error = reply
                        if notice is None:
                            return None
                        self.log("ERROR", "AI provider authentication failed; reconnect the provider from the Nolthira CLI.")
                        return notice
                self.messages_handled += 1
                self._auth_notice_last_sent = 0.0
                return reply or "(No text output generated)"
            except asyncio.CancelledError:
                return None
            except Exception as e:
                self.last_error = str(e)
                is_auth_error, notice = self._authentication_failure_notice(str(e))
                if is_auth_error:
                    if notice is not None:
                        self.log("ERROR", "AI provider authentication failed; reconnect the provider from the Nolthira CLI.")
                    return notice
                self.log("ERROR", f"Agent run failed: {e}")
                return f"❌ Agent Error: {e}"

            finally:
                if self._active_tasks.get(msg.chat_id) is task:
                    self._active_tasks.pop(msg.chat_id, None)

    def get_status(self) -> GatewayStatus:
        return GatewayStatus(
            platform=self.platform_name,
            configured=self.is_configured(),
            running=self.running,
            identity=self.identity,
            messages_handled=self.messages_handled,
            allowed_users_count=len(self.get_allowed_users()),
            allow_all=self.is_allow_all(),
            started_at=self.started_at,
            last_error=self.last_error,
            mode=self.mode,
        )

    @abstractmethod
    async def start(self):
        """Start listening for incoming messages."""

    @abstractmethod
    async def stop(self):
        """Gracefully stop the gateway."""

    @abstractmethod
    async def send_text(self, chat_id: str, text: str) -> bool:
        """Proactively send a text message to a chat/channel/number."""
