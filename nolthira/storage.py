"""Shared-state permission helpers.

A shared Nolthira home is opt-in through NOLTHIRA_SHARED_HOME. The installer
sets a shared Unix group and this module keeps created state files group
read/write while excluding unrelated users.
"""
from __future__ import annotations

import os
from pathlib import Path


def shared_home_enabled() -> bool:
    return bool(os.environ.get("NOLTHIRA_SHARED_HOME")) or os.getenv("NOLTHIRA_SHARED_MODE", "").strip().lower() in {"1", "true", "yes"}


def apply_shared_umask() -> None:
    if shared_home_enabled() and os.name != "nt":
        os.umask(0o007)


def set_directory_permissions(path: Path, private_mode: int = 0o700) -> None:
    if os.name == "nt":
        return
    try:
        Path(path).chmod(0o2770 if shared_home_enabled() else private_mode)
    except OSError:
        pass


def set_file_permissions(
    path: Path,
    private_mode: int = 0o600,
    shared_mode: int = 0o660,
) -> None:
    if os.name == "nt":
        return
    try:
        Path(path).chmod(shared_mode if shared_home_enabled() else private_mode)
    except OSError:
        pass
