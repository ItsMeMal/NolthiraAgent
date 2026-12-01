"""Persistent, isolated provider profiles for Nolthira.

Credentials live in ~/.nolthira/providers.json with owner-only permissions.
The active profile is independent of the current working directory and .env file.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import NOLTHIRA_HOME

DEFAULT_PROVIDER_STORE_PATH = NOLTHIRA_HOME / "providers.json"


def custom_provider_id(name: str, api_base: str) -> str:
    """Build a stable ID for a saved custom router."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "router").strip().lower()).strip("-")
    digest = hashlib.sha256(api_base.rstrip("/").encode("utf-8")).hexdigest()[:10]
    return f"custom_{(slug or 'router')[:28]}_{digest}"


class ProviderConfigStore:
    """Atomic JSON store for independent provider credentials and model choices."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else DEFAULT_PROVIDER_STORE_PATH

    @staticmethod
    def _empty() -> Dict[str, Any]:
        return {"version": 1, "active_provider_id": None, "providers": {}}

    def _read(self) -> Dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                return self._empty()
            if not isinstance(value.get("providers"), dict):
                value["providers"] = {}
            value.setdefault("version", 1)
            value.setdefault("active_provider_id", None)
            return value
        except (OSError, ValueError, TypeError):
            return self._empty()

    def _write(self, value: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
        fd, temp_name = tempfile.mkstemp(
            prefix=".providers-", suffix=".tmp", dir=str(self.path.parent)
        )
        temp_path = Path(temp_name)
        try:
            if os.name != "nt":
                os.chmod(temp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(value, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            if os.name != "nt":
                os.chmod(self.path, 0o600)
        except Exception:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def get_profile(self, provider_id: str) -> Optional[Dict[str, Any]]:
        profile = self._read()["providers"].get(str(provider_id))
        return dict(profile, id=str(provider_id)) if isinstance(profile, dict) else None

    def get_active_provider_id(self) -> Optional[str]:
        value = self._read().get("active_provider_id")
        return str(value) if value else None

    def get_active_profile(self) -> Optional[Dict[str, Any]]:
        provider_id = self.get_active_provider_id()
        return self.get_profile(provider_id) if provider_id else None

    def list_custom_profiles(self) -> List[Dict[str, Any]]:
        profiles = self._read()["providers"]
        result = []
        for provider_id, profile in profiles.items():
            if provider_id.startswith("custom_") and isinstance(profile, dict):
                result.append(dict(profile, id=provider_id))
        return sorted(result, key=lambda item: str(item.get("name", "")).lower())

    def save_profile(
        self,
        provider_id: str,
        name: str,
        api_base: str,
        api_key: Optional[str],
        model: Optional[str] = None,
        is_local: bool = False,
        protocol: str = "openai-chat-completions",
        auth_type: str = "api_key",
        activate: bool = True,
    ) -> Dict[str, Any]:
        if not provider_id or not api_base:
            raise ValueError("Provider ID and API base URL are required.")
        data = self._read()
        providers = data["providers"]
        previous = providers.get(provider_id, {})
        if not isinstance(previous, dict):
            previous = {}
        profile = {
            "name": str(name or provider_id).strip(),
            "api_base": str(api_base).strip().rstrip("/"),
            "api_key": str(api_key).strip() if api_key is not None else str(previous.get("api_key") or ""),
            "model": str(model).strip() if model is not None else str(previous.get("model") or ""),
            "is_local": bool(is_local),
            "protocol": str(protocol or "unverified"),
            "auth_type": str(auth_type or "api_key"),
        }
        providers[provider_id] = profile
        if activate:
            data["active_provider_id"] = provider_id
        self._write(data)
        return dict(profile, id=provider_id)

    def set_model(self, provider_id: str, model: str) -> None:
        data = self._read()
        profile = data["providers"].get(provider_id)
        if not isinstance(profile, dict):
            return
        profile["model"] = str(model).strip()
        self._write(data)
