"""Detached process manager for long-running Nolthira messaging gateways.

Each platform runs in its own session/process so closing the interactive CLI or
terminal does not stop the gateway. Runtime state is stored under ~/.nolthira.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, Optional

from ..config import config
from ..storage import set_directory_permissions, set_file_permissions

GATEWAY_PLATFORMS = ("telegram", "discord", "whatsapp", "slack", "email")


def configured_gateway_targets(environ: Optional[dict] = None) -> list[str]:
    """Return configured platforms using the same credential rules as adapters."""
    env = os.environ if environ is None else environ
    targets: list[str] = []

    telegram = str(env.get("TELEGRAM_BOT_TOKEN", "")).strip()
    if telegram and ":" in telegram and telegram != "your_telegram_bot_token":
        targets.append("telegram")

    discord = str(env.get("DISCORD_BOT_TOKEN", "")).strip()
    if discord and len(discord) > 20 and discord != "your_discord_bot_token":
        targets.append("discord")

    wa_toggle = str(env.get("WHATSAPP_ENABLED", "")).strip().lower()
    wa_enabled = wa_toggle not in ("false", "0", "no")
    wa_cloud = bool(
        str(env.get("WHATSAPP_API_TOKEN", "")).strip()
        and str(env.get("WHATSAPP_PHONE_NUMBER_ID", "")).strip()
    )
    wa_bridge = bool(str(env.get("WHATSAPP_BRIDGE_URL", "")).strip())
    if wa_enabled and (wa_cloud or wa_bridge):
        targets.append("whatsapp")

    slack = str(env.get("SLACK_BOT_TOKEN", "")).strip()
    if slack.startswith("xoxb-"):
        targets.append("slack")

    email_fields = (
        "EMAIL_USER", "EMAIL_PASS", "EMAIL_IMAP_HOST", "EMAIL_SMTP_HOST"
    )
    if all(str(env.get(key, "")).strip() for key in email_fields):
        targets.append("email")

    return targets


class GatewayDaemonManager:
    """Start, inspect, stop, and restart detached gateway worker processes."""

    def __init__(self, home: Optional[Path] = None):
        self.home = Path(home or config.NOLTHIRA_HOME)
        self.state_dir = self.home / "gateway"
        self.log_dir = self.home / "logs"

    def _state_path(self, target: str) -> Path:
        return self.state_dir / f"{target}.pid.json"

    def _read_state(self, target: str) -> Optional[dict]:
        try:
            data = json.loads(self._state_path(target).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError, TypeError):
            return None

    def _write_state(self, target: str, state: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                set_directory_permissions(self.state_dir)
            except OSError:
                pass
        path = self._state_path(target)
        temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        try:
            temp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
            if os.name != "nt":
                set_file_permissions(temp)
            os.replace(temp, path)
            if os.name != "nt":
                set_file_permissions(path)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def mark_stopped(self, target: str, instance_id: str = "") -> None:
        """Remove only the PID record owned by this worker instance."""
        state = self._read_state(target)
        if not state:
            return
        if instance_id and state.get("instance_id") != instance_id:
            return
        try:
            self._state_path(target).unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _pid_exists(pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
                kernel32.OpenProcess.restype = wintypes.HANDLE
                kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
                kernel32.WaitForSingleObject.restype = wintypes.DWORD
                kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
                handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
                if not handle:
                    return ctypes.get_last_error() == 5  # Access denied means the PID exists.
                try:
                    return kernel32.WaitForSingleObject(handle, 0) == 0x00000102  # WAIT_TIMEOUT
                finally:
                    kernel32.CloseHandle(handle)
            except (AttributeError, OSError):
                pass
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except (ProcessLookupError, OSError):
            return False

    @staticmethod
    def _process_matches(pid: int, target: str, instance_id: str) -> bool:
        """Guard against stale PID reuse when procfs is available."""
        proc_dir = Path("/proc") / str(pid)
        if not proc_dir.is_dir():
            return True
        try:
            cmdline = (proc_dir / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            if "--gateway-worker" not in cmdline or target not in cmdline:
                return False
        except OSError:
            return False
        if instance_id:
            try:
                process_env = (proc_dir / "environ").read_bytes()
                if f"NOLTHIRA_GATEWAY_DAEMON_ID={instance_id}".encode() not in process_env.split(b"\0"):
                    return False
            except OSError:
                # Some hardened procfs mounts hide environ; cmdline still identifies the worker.
                pass
        return True

    def _is_running(self, target: str, state: Optional[dict] = None) -> bool:
        state = state or self._read_state(target)
        if not state:
            return False
        try:
            pid = int(state.get("pid", 0))
        except (TypeError, ValueError):
            return False
        return self._pid_exists(pid) and self._process_matches(
            pid, target, str(state.get("instance_id") or "")
        )

    def _targets(self, target: str) -> list[str]:
        key = (target or "all").strip().lower()
        if key == "all":
            return list(GATEWAY_PLATFORMS)
        if key not in GATEWAY_PLATFORMS:
            raise ValueError(
                f"Unknown gateway '{key}'. Choose: all, {', '.join(GATEWAY_PLATFORMS)}."
            )
        return [key]

    def status(self, target: str = "all") -> Dict[str, str]:
        result: Dict[str, str] = {}
        configured = set(configured_gateway_targets())
        for key in self._targets(target):
            state = self._read_state(key)
            running = self._is_running(key, state)
            if state and not running:
                self.mark_stopped(key, str(state.get("instance_id") or ""))
            result[key] = "running" if running else ("stopped" if key in configured else "not_configured")
        return result

    def start(self, target: str = "all") -> Dict[str, str]:
        configured = set(configured_gateway_targets())
        result: Dict[str, str] = {}
        for key in self._targets(target):
            old_state = self._read_state(key)
            if old_state and self._is_running(key, old_state):
                result[key] = "already_running"
                continue
            if old_state:
                self.mark_stopped(key, str(old_state.get("instance_id") or ""))

            if key not in configured:
                result[key] = "not_configured"
                continue

            self.log_dir.mkdir(parents=True, exist_ok=True)
            self.state_dir.mkdir(parents=True, exist_ok=True)
            set_directory_permissions(self.log_dir)
            set_directory_permissions(self.state_dir)
            log_path = self.log_dir / f"gateway-{key}.log"
            instance_id = uuid.uuid4().hex
            env = os.environ.copy()
            env["NOLTHIRA_GATEWAY_DAEMON_ID"] = instance_id

            module_root = str(Path(__file__).resolve().parents[2])
            existing_pythonpath = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = os.pathsep.join(
                item for item in (module_root, existing_pythonpath) if item
            )

            command = [
                sys.executable, "-m", "nolthira.cli", "--gateway-worker", key
            ]
            popen_kwargs = {
                "stdin": subprocess.DEVNULL,
                "stdout": None,
                "stderr": subprocess.STDOUT,
                "cwd": str(config.WORKSPACE_DIR if config.WORKSPACE_DIR.is_dir() else self.home),
                "env": env,
                "close_fds": True,
            }
            process = None
            try:
                with log_path.open("ab", buffering=0) as log_handle:
                    popen_kwargs["stdout"] = log_handle
                    if os.name == "nt":
                        popen_kwargs["creationflags"] = (
                            getattr(subprocess, "DETACHED_PROCESS", 0)
                            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        )
                    else:
                        popen_kwargs["start_new_session"] = True
                    process = subprocess.Popen(command, **popen_kwargs)

                self._write_state(key, {
                    "pid": int(process.pid),
                    "target": key,
                    "instance_id": instance_id,
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "log_file": str(log_path),
                    "command": command,
                })
                result[key] = "started"
            except (OSError, subprocess.SubprocessError) as exc:
                if process is not None:
                    try:
                        process.terminate()
                    except OSError:
                        pass
                result[key] = f"failed: {type(exc).__name__}: {exc}"

        return result

    def stop(self, target: str = "all", timeout: float = 12.0) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for key in self._targets(target):
            state = self._read_state(key)
            if not state:
                result[key] = "not_running"
                continue
            if not self._is_running(key, state):
                self.mark_stopped(key, str(state.get("instance_id") or ""))
                result[key] = "not_running"
                continue

            pid = int(state["pid"])
            try:
                if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
                    os.kill(pid, signal.CTRL_BREAK_EVENT)
                else:
                    os.kill(pid, signal.SIGTERM)
            except OSError as exc:
                if os.name == "nt":
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        result[key] = f"failed: {type(exc).__name__}: {exc}"
                        continue
                elif isinstance(exc, ProcessLookupError):
                    self.mark_stopped(key, str(state.get("instance_id") or ""))
                    result[key] = "stopped"
                    continue
                else:
                    result[key] = f"failed: {type(exc).__name__}: {exc}"
                    continue

            deadline = time.monotonic() + max(0.1, timeout)
            while time.monotonic() < deadline and self._pid_exists(pid):
                time.sleep(0.1)

            if self._pid_exists(pid):
                try:
                    kill_signal = getattr(signal, "SIGKILL", signal.SIGTERM)
                    os.kill(pid, kill_signal)
                except OSError:
                    pass

            self.mark_stopped(key, str(state.get("instance_id") or ""))
            result[key] = "stopped"

        return result

    def restart(self, target: str = "all") -> Dict[str, str]:
        self.stop(target)
        return self.start(target)
