"""Persistent, isolated provider profiles for Nolthira.

Credentials live in ~/.nolthira/providers.json. Writes are atomic and the file
is restricted to the owner on POSIX systems. Corrupt stores are quarantined
instead of silently replaced.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import NOLTHIRA_HOME
from ..storage import set_directory_permissions, set_file_permissions

DEFAULT_PROVIDER_STORE_PATH = NOLTHIRA_HOME / "providers.json"


class ProviderStoreError(RuntimeError):
    """Raised when the provider store cannot be read safely."""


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

    def _quarantine_corrupt_file(self, reason: str) -> Dict[str, Any]:
        backup = self.path.with_name(f"{self.path.name}.corrupt-{time.time_ns()}")
        try:
            self.path.replace(backup)
        except OSError as exc:
            raise ProviderStoreError(
                f"Provider store is invalid and could not be backed up: {self.path}"
            ) from exc
        warnings.warn(
            f"Invalid provider store was preserved at {backup} ({reason}). A fresh store will be created.",
            RuntimeWarning,
            stacklevel=2,
        )
        return self._empty()

    def _read(self) -> Dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._empty()
        except UnicodeDecodeError as exc:
            return self._quarantine_corrupt_file(str(exc))
        except OSError as exc:
            raise ProviderStoreError(f"Cannot read provider store: {self.path}") from exc

        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            return self._quarantine_corrupt_file(str(exc))

        if not isinstance(value, dict) or not isinstance(value.get("providers"), dict):
            return self._quarantine_corrupt_file("unexpected JSON structure")

        value.setdefault("version", 1)
        value.setdefault("active_provider_id", None)
        active_id = value.get("active_provider_id")
        if active_id and active_id not in value["providers"]:
            value["active_provider_id"] = None
        return value

    def _write(self, value: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                set_directory_permissions(self.path.parent)
            except OSError:
                pass
        fd, temp_name = tempfile.mkstemp(
            prefix=".providers-", suffix=".tmp", dir=str(self.path.parent)
        )
        temp_path = Path(temp_name)
        try:
            if os.name != "nt":
                set_file_permissions(temp_path)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(value, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            if os.name != "nt":
                set_file_permissions(self.path)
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
            "fallback_models": list(previous.get("fallback_models") or [])
            if isinstance(previous.get("fallback_models"), list) else [],
        }
        providers[provider_id] = profile
        if activate:
            data["active_provider_id"] = provider_id
        self._write(data)
        return dict(profile, id=provider_id)

    def update_custom_profile(
        self,
        provider_id: str,
        *,
        name: Optional[str] = None,
        api_base: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Update a custom router and preserve its model/credentials when omitted."""
        data = self._read()
        previous = data["providers"].get(provider_id)
        if not provider_id.startswith("custom_") or not isinstance(previous, dict):
            raise ValueError("Custom provider profile was not found.")
        new_name = str(name if name is not None else previous.get("name") or provider_id).strip()
        new_base = str(api_base if api_base is not None else previous.get("api_base") or "").strip().rstrip("/")
        if not new_name or not new_base:
            raise ValueError("Provider name and API Base URL are required.")
        new_id = custom_provider_id(new_name, new_base)
        if new_id != provider_id and new_id in data["providers"]:
            raise ValueError("A provider with this name and endpoint already exists.")
        updated = dict(previous)
        updated.update({
            "name": new_name,
            "api_base": new_base,
            "api_key": str(api_key).strip() if api_key is not None else str(previous.get("api_key") or ""),
        })
        if new_id != provider_id:
            del data["providers"][provider_id]
        data["providers"][new_id] = updated
        if data.get("active_provider_id") == provider_id:
            data["active_provider_id"] = new_id
        self._write(data)
        return dict(updated, id=new_id)

    def delete_custom_profile(self, provider_id: str) -> None:
        """Delete a non-active custom router; active profiles must be switched first."""
        data = self._read()
        if not provider_id.startswith("custom_") or provider_id not in data["providers"]:
            raise ValueError("Custom provider profile was not found.")
        if data.get("active_provider_id") == provider_id:
            raise ValueError("Switch to another provider before deleting the active router.")
        del data["providers"][provider_id]
        self._write(data)

    def set_model(self, provider_id: str, model: str) -> None:
        data = self._read()
        profile = data["providers"].get(provider_id)
        if not isinstance(profile, dict):
            return
        profile["model"] = str(model).strip()
        self._write(data)

    def set_fallback_models(self, provider_id: str, models: List[str]) -> List[str]:
        """Persist an ordered fallback chain for one provider's active endpoint."""
        data = self._read()
        profile = data["providers"].get(provider_id)
        if not isinstance(profile, dict):
            raise ValueError("Provider profile was not found.")
        if not isinstance(models, list):
            raise ValueError("Fallback models must be supplied as a list.")
        primary = str(profile.get("model") or "").strip()
        normalized: List[str] = []
        for item in models:
            model = str(item or "").strip()
            if not model or model == primary or model in normalized:
                continue
            normalized.append(model)
        if len(normalized) > 5:
            raise ValueError("At most five fallback models can be configured.")
        profile["fallback_models"] = normalized
        self._write(data)
        return list(normalized)

    def get_fallback_models(self, provider_id: Optional[str]) -> List[str]:
        if not provider_id:
            return []
        profile = self.get_profile(provider_id) or {}
        models = profile.get("fallback_models", [])
        return [str(item).strip() for item in models if str(item).strip()] if isinstance(models, list) else []
