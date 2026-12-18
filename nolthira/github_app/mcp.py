"""
nolthira/github_app/mcp.py
Connect the official GitHub MCP server (github/github-mcp-server) using the GitHub App
that is already configured for `/github` — no personal access token needed.

The official local server supports GitHub App auth natively (GITHUB_APP_ID,
GITHUB_APP_INSTALLATION_ID, GITHUB_APP_PRIVATE_KEY_PATH): it signs the JWT, exchanges it for an
installation token and refreshes it before it expires. The remote server does not support App auth,
so it runs locally, either as the `github-mcp-server` binary or through Docker.
What the agent may do is limited by the permissions granted to the GitHub App itself.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from ..config import config
from ..mcp.manager import MCPServerConfig
from ..storage import set_directory_permissions, set_file_permissions

SERVER_NAME = "github"
DOCKER_IMAGE = "ghcr.io/github/github-mcp-server"
BINARY_NAME = "github-mcp-server"
_CONTAINER_KEY_PATH = "/run/github-app.pem"

Send = Callable[[str], Awaitable[None]]


def _secrets_dir() -> Path:
    return Path(config.NOLTHIRA_HOME) / "secrets"


def resolve_app_credentials() -> Tuple[Optional[Dict[str, str]], str]:
    """Return (credentials, error). Credentials hold app_id, installation_id and key_path."""
    app_id = os.getenv("GITHUB_APP_ID", "").strip()
    inst_id = os.getenv("GITHUB_INSTALLATION_ID", "").strip() or os.getenv("GITHUB_APP_INSTALLATION_ID", "").strip()
    if not app_id or not inst_id:
        return None, "GitHub App belum dikonfigurasi (GITHUB_APP_ID / GITHUB_INSTALLATION_ID). Jalankan /github setup dulu."

    key_path = os.getenv("GITHUB_APP_PRIVATE_KEY_PATH", "").strip()
    if key_path and Path(key_path).expanduser().is_file():
        return {"app_id": app_id, "installation_id": inst_id, "key_path": str(Path(key_path).expanduser().resolve())}, ""

    pem = os.getenv("GITHUB_APP_PRIVATE_KEY", "").strip().replace("\\n", "\n")
    if pem:
        target = _secrets_dir() / "github-app.pem"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            set_directory_permissions(target.parent)
            target.write_text(pem + "\n", encoding="utf-8")
            set_file_permissions(target)
        except OSError as exc:
            return None, f"Gagal menyimpan private key untuk MCP: {exc}"
        return {"app_id": app_id, "installation_id": inst_id, "key_path": str(target.resolve())}, ""
    return None, "Private key GitHub App tidak ditemukan (GITHUB_APP_PRIVATE_KEY_PATH / GITHUB_APP_PRIVATE_KEY)."


def build_server_config(creds: Dict[str, str]) -> Tuple[Optional[MCPServerConfig], str, str]:
    """Return (config, runner, error). runner is 'binary' or 'docker'."""
    env = {
        "GITHUB_APP_ID": creds["app_id"],
        "GITHUB_APP_INSTALLATION_ID": creds["installation_id"],
    }
    binary = shutil.which(BINARY_NAME)
    if binary:
        env["GITHUB_APP_PRIVATE_KEY_PATH"] = creds["key_path"]
        return MCPServerConfig(name=SERVER_NAME, command=binary, args=["stdio"], env=env), "binary", ""

    docker = shutil.which("docker")
    if docker:
        args = [
            "run", "-i", "--rm",
            "-e", "GITHUB_APP_ID",
            "-e", "GITHUB_APP_INSTALLATION_ID",
            "-e", f"GITHUB_APP_PRIVATE_KEY_PATH={_CONTAINER_KEY_PATH}",
            "-v", f"{creds['key_path']}:{_CONTAINER_KEY_PATH}:ro",
            DOCKER_IMAGE,
        ]
        return MCPServerConfig(name=SERVER_NAME, command=docker, args=args, env=env), "docker", ""

    return None, "", (
        "Server MCP GitHub resmi butuh salah satu: Docker, atau binary `github-mcp-server` di PATH "
        "(https://github.com/github/github-mcp-server). Pasang salah satunya lalu ulangi /github mcp."
    )


async def _pull_image(docker: str) -> Tuple[bool, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            docker, "pull", DOCKER_IMAGE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
        return proc.returncode == 0, out.decode("utf-8", "ignore")[-400:]
    except Exception as exc:  # timeout, docker daemon down, ...
        return False, str(exc)


def status_lines(mcp_manager: Any) -> List[str]:
    for row in mcp_manager.get_status():
        if row["name"] == SERVER_NAME:
            line = f"GitHub MCP: {row['status']} · {row['tools']} tools · {row['command'][:60]}"
            return [line] + ([f"  error: {row['error'][:200]}"] if row.get("error") else [])
    return ["GitHub MCP: belum terpasang (ketik /github mcp)"]


async def setup(mcp_manager: Any, registry: Any, send: Send) -> bool:
    """Register the GitHub MCP server, start it and load its tools. Returns True on success."""
    creds, err = resolve_app_credentials()
    if creds is None:
        await send(f"✘ {err}")
        return False
    cfg, runner, err = build_server_config(creds)
    if cfg is None:
        await send(f"✘ {err}")
        return False

    if runner == "docker":
        await send(f"⠋ Mengunduh image {DOCKER_IMAGE} (pertama kali bisa beberapa menit)...")
        ok, tail = await _pull_image(cfg.command)
        if not ok:
            await send(f"✘ Gagal menarik image Docker: {tail.strip()}")
            return False

    mcp_manager.add_server_to_config(cfg, scope="global")
    await send(f"⠋ Menyalakan server MCP GitHub ({runner})...")
    await mcp_manager.reload(registry)

    for row in mcp_manager.get_status():
        if row["name"] == SERVER_NAME:
            if row["status"] == "running":
                await send(f"✔ GitHub MCP tersambung lewat GitHub App · {row['tools']} tools siap dipakai agent.")
                return True
            await send(f"✘ GitHub MCP gagal start: {row['error'] or row['status']}")
            return False
    await send("✘ GitHub MCP tidak ditemukan setelah reload.")
    return False
