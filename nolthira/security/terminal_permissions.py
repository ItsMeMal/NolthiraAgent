"""Interactive, session-scoped approvals for terminal command execution."""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Optional

from .guard import RiskLevel


@dataclass
class TerminalPermissionRequest:
    id: str
    command: str
    risk_level: str
    reason: str
    future: asyncio.Future


class TerminalPermissionManager:
    """Serialize terminal approvals and share session policy across all agent workers."""

    def __init__(self, interactive: bool = False, auto_approve: bool = False) -> None:
        self.interactive = bool(interactive)
        self.auto_approve = bool(auto_approve)
        self.session_policy: Optional[str] = None
        self._current: Optional[TerminalPermissionRequest] = None
        self._waiting: Deque[TerminalPermissionRequest] = deque()
        self._changed = asyncio.Event()
        self._on_change: Optional[Callable[[], None]] = None

    @property
    def current_request(self) -> Optional[TerminalPermissionRequest]:
        self._discard_finished_requests()
        return self._current

    def set_ui_active(
        self,
        active: bool,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        """Enable interactive approvals only while a terminal input UI owns the prompt."""
        self.interactive = bool(active)
        self._on_change = on_change if active else None
        if not active:
            pending = ([self._current] if self._current is not None else []) + list(self._waiting)
            self._current = None
            self._waiting.clear()
            for request in pending:
                if request is not None and not request.future.done():
                    request.future.set_result(False)
        self._notify()

    def set_session_policy(self, policy: Optional[str]) -> None:
        normalized = str(policy or "").strip().lower() or None
        if normalized not in (None, "allow", "deny"):
            raise ValueError("Terminal session policy must be 'allow', 'deny', or None.")
        self.session_policy = normalized

    def _notify(self) -> None:
        self._discard_finished_requests()
        if self._current is not None:
            self._changed.set()
        elif not self._waiting:
            self._changed.clear()
        callback = self._on_change
        if callback is not None:
            try:
                callback()
            except Exception:
                pass

    def _discard_finished_requests(self) -> None:
        while self._current is not None and self._current.future.done():
            self._current = self._waiting.popleft() if self._waiting else None
        while self._waiting and self._waiting[0].future.done():
            self._waiting.popleft()
        if self._current is None and self._waiting:
            self._current = self._waiting.popleft()
        if self._current is None and not self._waiting:
            self._changed.clear()
        elif self._current is not None:
            self._changed.set()

    async def wait_for_request(self) -> TerminalPermissionRequest:
        """Wait until one terminal invocation is ready for an operator decision."""
        while True:
            self._discard_finished_requests()
            if self._current is not None:
                return self._current
            self._changed.clear()
            await self._changed.wait()

    def resolve(self, choice: str) -> bool:
        """Resolve the active request: allow/deny once or set a policy for this CLI session."""
        selected = str(choice or "").strip().lower().replace("-", "_")
        aliases = {
            "allow": "allow_once",
            "a": "allow_once",
            "once": "allow_once",
            "allow_once": "allow_once",
            "session": "allow_session",
            "always": "allow_session",
            "allow_session": "allow_session",
            "deny": "deny_once",
            "d": "deny_once",
            "deny_once": "deny_once",
            "deny_session": "deny_session",
            "never": "deny_session",
        }
        selected = aliases.get(selected, "")
        if not selected:
            return False

        self._discard_finished_requests()
        request = self._current
        if request is None:
            return False

        session_choice = selected.endswith("_session")
        allowed = selected.startswith("allow")
        if session_choice:
            self.set_session_policy("allow" if allowed else "deny")

        if not request.future.done():
            request.future.set_result(allowed)

        if session_choice:
            # Apply the selected session policy to every request that was already queued.
            self._current = None
            while self._waiting:
                queued = self._waiting.popleft()
                if not queued.future.done():
                    queued.future.set_result(allowed)
        else:
            self._current = self._waiting.popleft() if self._waiting else None

        self._notify()
        return True

    async def authorize(self, command: str, risk_level: RiskLevel, reason: str = "") -> bool:
        """Authorize a command after immutable guardrails and session policy are checked."""
        if risk_level == RiskLevel.DANGEROUS or str(getattr(risk_level, "value", risk_level)).upper() == "DANGEROUS":
            return False

        if self.session_policy == "allow":
            return True
        if self.session_policy == "deny":
            return False
        if self.auto_approve:
            return True

        risk_name = str(getattr(risk_level, "value", risk_level)).upper()
        if not self.interactive:
            return risk_name == "SAFE"

        loop = asyncio.get_running_loop()
        request = TerminalPermissionRequest(
            id=uuid.uuid4().hex[:8],
            command=str(command or "").strip(),
            risk_level=risk_name,
            reason=str(reason or "").strip(),
            future=loop.create_future(),
        )
        if self._current is None:
            self._current = request
        else:
            self._waiting.append(request)
        self._notify()

        try:
            return bool(await request.future)
        except asyncio.CancelledError:
            if not request.future.done():
                request.future.cancel()
            self._notify()
            raise
