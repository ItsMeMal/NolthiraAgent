"""One-time, non-destructive merge of an existing Nolthira home into shared storage.

The source directory is never modified. Existing destination files and provider
profiles win conflicts; missing files/profiles are imported. SQLite sessions and
memories are merged through the normal idempotent database importer.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any

from .memory.sqlite_memory import SQLiteMemory
from .storage import set_directory_permissions, set_file_permissions


_SKIP_DIRS = {"engine", "venv", "bin", ".git", "__pycache__", "gateway"}
_DB_NAMES = {"nolthira_memory.db", "nexus_memory.db"}


def _merge_env(source: Path, destination: Path) -> bool:
    """Append source keys absent from the destination; primary values always win."""
    if not source.is_file():
        return False
    if not destination.exists():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        return True

    key_re = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
    current = set()
    for line in destination.read_text(encoding="utf-8").splitlines():
        match = key_re.match(line)
        if match:
            current.add(match.group(1))

    additions = []
    for line in source.read_text(encoding="utf-8").splitlines():
        match = key_re.match(line)
        if match and match.group(1) not in current:
            additions.append(line)
            current.add(match.group(1))
    if additions:
        with destination.open("a", encoding="utf-8", newline="\n") as handle:
            if destination.stat().st_size:
                handle.write("\n")
            handle.write("\n".join(additions) + "\n")
        return True
    return False


def _merge_providers(source: Path, destination: Path) -> dict[str, int]:
    stats = {"providers_added": 0, "provider_conflicts_kept": 0}
    if not source.is_file():
        return stats
    try:
        incoming = json.loads(source.read_text(encoding="utf-8"))
        existing = json.loads(destination.read_text(encoding="utf-8")) if destination.is_file() else {
            "version": 1, "active_provider_id": None, "providers": {}
        }
    except (OSError, json.JSONDecodeError):
        return stats
    if not isinstance(incoming, dict) or not isinstance(incoming.get("providers"), dict):
        return stats
    if not isinstance(existing, dict) or not isinstance(existing.get("providers"), dict):
        return stats

    providers = existing["providers"]
    for provider_id, profile in incoming["providers"].items():
        if provider_id not in providers:
            providers[provider_id] = profile
            stats["providers_added"] += 1
        elif providers[provider_id] != profile:
            stats["provider_conflicts_kept"] += 1

    active = existing.get("active_provider_id")
    if not active or active not in providers:
        incoming_active = incoming.get("active_provider_id")
        existing["active_provider_id"] = incoming_active if incoming_active in providers else None
    def store_version(value: dict[str, Any]) -> int:
        try:
            return max(1, int(value.get("version") or 1))
        except (TypeError, ValueError):
            return 1

    existing["version"] = max(store_version(existing), store_version(incoming))

    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(destination.name + ".merge-tmp")
    temp.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, destination)
    return stats


def merge_mcp_config(source: Path, target_home: Path) -> dict[str, int]:
    """Merge one account-level MCP config into the shared global MCP catalog."""
    stats = {"mcp_servers_added": 0, "mcp_conflicts_kept": 0}
    source = Path(source).expanduser()
    if not source.is_file():
        return stats
    try:
        incoming = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return stats
    if not isinstance(incoming, dict):
        return stats
    incoming_servers = incoming.get("mcpServers", incoming.get("servers", {}))
    if not isinstance(incoming_servers, dict):
        return stats

    target_dir = Path(target_home).expanduser() / ".agents"
    destination = target_dir / "mcp.json"
    try:
        existing = json.loads(destination.read_text(encoding="utf-8")) if destination.is_file() else {
            "mcpServers": {}
        }
    except (OSError, json.JSONDecodeError):
        return stats
    if not isinstance(existing, dict):
        return stats

    key = "mcpServers" if "mcpServers" in existing or "servers" not in existing else "servers"
    current_servers = existing.setdefault(key, {})
    if not isinstance(current_servers, dict):
        return stats
    for name, definition in incoming_servers.items():
        if name not in current_servers:
            current_servers[name] = definition
            stats["mcp_servers_added"] += 1
        elif current_servers[name] != definition:
            stats["mcp_conflicts_kept"] += 1

    target_dir.mkdir(parents=True, exist_ok=True)
    set_directory_permissions(target_dir)
    fd, temp_name = tempfile.mkstemp(prefix=".mcp-", suffix=".tmp", dir=str(target_dir))
    temp_path = Path(temp_name)
    try:
        set_file_permissions(temp_path)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(existing, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, destination)
        set_file_permissions(destination)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return stats


def merge_home(source: Path, target: Path) -> dict[str, Any]:
    source = source.expanduser().resolve()
    target = target.expanduser().resolve()
    if source == target:
        raise ValueError("Source and shared home resolve to the same directory.")
    if source in target.parents or target in source.parents:
        raise ValueError("Source and shared home must be separate, non-nested directories.")
    if not source.is_dir():
        raise NotADirectoryError(f"Source Nolthira home does not exist: {source}")

    target.mkdir(parents=True, exist_ok=True)
    stats: dict[str, Any] = {
        "files_copied": 0,
        "directories_merged": 0,
        "env_keys_added": 0,
        "providers_added": 0,
        "provider_conflicts_kept": 0,
        "database_sessions": 0,
        "database_messages": 0,
        "database_memories": 0,
    }

    env_source, env_target = source / ".env", target / ".env"
    if _merge_env(env_source, env_target):
        stats["env_keys_added"] = 1

    provider_stats = _merge_providers(source / "providers.json", target / "providers.json")
    stats.update(provider_stats)

    # Merge both current and legacy database names without deleting either source.
    target_db = target / "nolthira_memory.db"
    db = SQLiteMemory(target_db)
    for name in _DB_NAMES:
        source_db = source / name
        if not source_db.is_file() or source_db.resolve() == target_db.resolve():
            continue
        counts = db.merge_from_legacy_db(source_db)
        stats["database_sessions"] += counts["sessions"]
        stats["database_messages"] += counts["messages"]
        stats["database_memories"] += counts["memories"]

    def copy_missing(src_dir: Path, dst_dir: Path) -> None:
        for entry in src_dir.iterdir():
            if entry.name in _SKIP_DIRS or entry.name in _DB_NAMES or entry.name in {".env", "providers.json"}:
                continue
            destination = dst_dir / entry.name
            if entry.is_symlink():
                if not destination.exists() and not destination.is_symlink():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.symlink_to(os.readlink(entry))
                    stats["files_copied"] += 1
                continue
            if entry.is_dir():
                if destination.exists() and not destination.is_dir():
                    continue
                destination.mkdir(parents=True, exist_ok=True)
                stats["directories_merged"] += 1
                copy_missing(entry, destination)
            elif not destination.exists():
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(entry, destination)
                stats["files_copied"] += 1

    copy_missing(source, target)

    # Normalize only migrated state. Never chmod the shared engine/venv,
    # follow a symlink into another path, or strip executable bits from tools.
    for path in sorted(target.rglob("*")):
        relative_parts = path.relative_to(target).parts
        if path.is_symlink() or any(part in _SKIP_DIRS for part in relative_parts):
            continue
        if path.is_dir():
            set_directory_permissions(path)
        elif path.is_file():
            original_mode = stat.S_IMODE(path.stat().st_mode)
            shared_mode = (original_mode & 0o700) | 0o060
            if original_mode & stat.S_IXUSR:
                shared_mode |= stat.S_IXGRP
            set_file_permissions(
                path,
                private_mode=original_mode,
                shared_mode=shared_mode,
            )
    set_directory_permissions(target)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge an existing Nolthira home into shared storage.")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--mcp-source", action="append", default=[], type=Path)
    args = parser.parse_args()
    if args.source is None and not args.mcp_source:
        parser.error("provide --source and/or --mcp-source")
    stats: dict[str, Any] = {}
    if args.source is not None:
        stats["home"] = merge_home(args.source, args.target)
    if args.mcp_source:
        merged_mcp = {"mcp_servers_added": 0, "mcp_conflicts_kept": 0}
        for mcp_source in args.mcp_source:
            item = merge_mcp_config(mcp_source, args.target)
            merged_mcp["mcp_servers_added"] += item["mcp_servers_added"]
            merged_mcp["mcp_conflicts_kept"] += item["mcp_conflicts_kept"]
        stats["mcp"] = merged_mcp
    print(json.dumps({"source": str(args.source) if args.source else None, "target": str(args.target), "stats": stats}, indent=2))


if __name__ == "__main__":
    main()
