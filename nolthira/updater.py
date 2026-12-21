import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .config import config
from .ui.update_anim import UpdateAnimator

REPO_API_URL = "https://api.github.com/repos/ItsMeMal/NolthiraAgent/commits/main"
REPO_GIT_URL = "https://github.com/ItsMeMal/NolthiraAgent.git"
GIT_FALLBACK_TIMEOUT_SECONDS = 15.0
CACHE_FILE = config.NOLTHIRA_HOME / ".update_cache.json"
CACHE_SCHEMA = 2
CACHE_TTL_SECONDS = 300
GITHUB_TIMEOUT_SECONDS = 8.0


def get_local_commit(engine_dir: Optional[Path] = None) -> Optional[str]:
    """Return the full Git commit SHA for the active engine checkout."""
    target_dir = engine_dir or config.CODEBASE_DIR
    try:
        result = subprocess.run(
            ["git", "-C", str(target_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if result.returncode == 0:
            sha = result.stdout.strip()
            return sha if len(sha) >= 40 else None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _update_payload(local_sha: str, remote_sha: str, message: str) -> Dict[str, Any]:
    """Build the UI payload while retaining full hashes for comparisons/cache."""
    return {
        "local_sha": local_sha[:7],
        "remote_sha": remote_sha[:7],
        "full_local_sha": local_sha,
        "full_remote_sha": remote_sha,
        "message": message,
        "update_available": remote_sha != local_sha,
    }


def _read_update_cache(local_sha: str, now: float) -> tuple[bool, Optional[Dict[str, Any]]]:
    """Return (cache_hit, update_payload); invalid/old cache entries are ignored."""
    if not CACHE_FILE.is_file():
        return False, None
    try:
        cached = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if cached.get("schema") != CACHE_SCHEMA:
            return False, None
        if cached.get("local_sha") != local_sha:
            return False, None
        if now - float(cached.get("timestamp", 0)) >= CACHE_TTL_SECONDS:
            return False, None
        remote_sha = cached.get("remote_sha")
        if not isinstance(remote_sha, str) or len(remote_sha) < 40:
            return False, None
        if remote_sha == local_sha:
            return True, None
        if not cached.get("update_available"):
            return False, None
        message = str(cached.get("message") or "New update available")
        return True, _update_payload(local_sha, remote_sha, message)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False, None


def _write_update_cache(local_sha: str, remote_sha: str, message: str, now: float) -> None:
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(
            json.dumps({
                "schema": CACHE_SCHEMA,
                "timestamp": now,
                "local_sha": local_sha,
                "remote_sha": remote_sha,
                "message": message,
                "update_available": remote_sha != local_sha,
            }),
            encoding="utf-8",
        )
    except OSError:
        # Update checks should never prevent the CLI from starting.
        pass


def _describe_github_error(response: httpx.Response) -> str:
    """Explain common GitHub API throttling/permission responses without leaking request data."""
    status = int(response.status_code)
    headers = response.headers
    try:
        payload = response.json()
    except (ValueError, TypeError):
        payload = {}
    body_message = str(payload.get("message") or "").lower() if isinstance(payload, dict) else ""

    if status == 403 and headers.get("X-RateLimit-Remaining") == "0":
        reset_at = headers.get("X-RateLimit-Reset", "")
        suffix = f" (reset epoch {reset_at})" if reset_at.isdigit() else ""
        return "GitHub unauthenticated API rate limit exhausted" + suffix
    if status == 403 and "secondary rate limit" in body_message:
        return "GitHub secondary API rate limit reached"
    if status == 429:
        retry_after = headers.get("Retry-After", "")
        suffix = f" (retry after {retry_after}s)" if retry_after.isdigit() else ""
        return "GitHub API throttled the request" + suffix
    if status == 403:
        return "GitHub API denied the unauthenticated request (HTTP 403)"
    return f"GitHub API returned HTTP {status}"


async def _fetch_remote_sha_via_git() -> tuple[Optional[str], Optional[str]]:
    """Read the public main branch SHA through Git's smart-HTTP protocol."""
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            "git",
            "ls-remote",
            REPO_GIT_URL,
            "refs/heads/main",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        stdout, stderr = await asyncio.wait_for(
            process.communicate(),
            timeout=GIT_FALLBACK_TIMEOUT_SECONDS,
        )
        if process.returncode != 0:
            detail = stderr.decode("utf-8", errors="replace").strip()
            return None, (detail[-300:] if detail else f"git exited with code {process.returncode}")

        output = stdout.decode("utf-8", errors="replace")
        for line in output.splitlines():
            fields = line.strip().split()
            if len(fields) == 2 and fields[1] == "refs/heads/main" and re.fullmatch(r"[0-9a-fA-F]{40,64}", fields[0]):
                return fields[0].lower(), None
        return None, "git ls-remote did not return refs/heads/main"
    except asyncio.TimeoutError:
        if process is not None and process.returncode is None:
            process.kill()
            try:
                await process.communicate()
            except Exception:
                pass
        return None, f"git ls-remote timed out after {int(GIT_FALLBACK_TIMEOUT_SECONDS)} seconds"
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"git ls-remote unavailable: {exc.__class__.__name__}"


async def check_for_update(force: bool = False) -> Optional[Dict[str, Any]]:
    """Compare the local engine commit with GitHub main using full SHAs."""
    local_sha = get_local_commit()
    if not local_sha:
        return {
            "update_available": False,
            "check_error": f"Git metadata was not found in {config.CODEBASE_DIR}.",
        }

    now = time.time()
    if not force:
        cache_hit, cached_payload = _read_update_cache(local_sha, now)
        if cache_hit:
            return cached_payload

    api_error: Optional[str] = None
    remote_sha: Optional[str] = None
    message = "Latest commit on main"

    try:
        async with httpx.AsyncClient(
            timeout=GITHUB_TIMEOUT_SECONDS,
            headers={
                "User-Agent": "Nolthira-Agent",
                "Accept": "application/vnd.github+json",
            },
        ) as client:
            response = await client.get(REPO_API_URL)

        if response.status_code == 200:
            try:
                data = response.json()
                candidate = str(data.get("sha") or "")
                if re.fullmatch(r"[0-9a-fA-F]{40,64}", candidate):
                    remote_sha = candidate.lower()
                    commit = data.get("commit") or {}
                    raw_message = str(commit.get("message") or "New update available")
                    message = raw_message.splitlines()[0]
                else:
                    api_error = "GitHub API response did not contain a valid commit SHA"
            except (ValueError, TypeError, AttributeError):
                api_error = "GitHub API returned invalid JSON"
        else:
            api_error = _describe_github_error(response)
    except (httpx.HTTPError, OSError) as exc:
        api_error = f"GitHub API request failed: {exc.__class__.__name__}"

    # REST API 403/429 responses are commonly rate limits. Fall back to Git smart-HTTP,
    # which does not consume the unauthenticated REST API quota.
    if remote_sha is None:
        git_sha, git_error = await _fetch_remote_sha_via_git()
        if git_sha:
            remote_sha = git_sha
            message = "Latest commit on main (Git fallback)"
        else:
            detail = api_error or "GitHub API could not provide a commit SHA"
            if git_error:
                detail += f"; git fallback failed: {git_error}"
            return {
                "update_available": False,
                "check_error": detail + ".",
            }

    _write_update_cache(local_sha, remote_sha, message, now)
    if remote_sha == local_sha:
        return None
    return _update_payload(local_sha, remote_sha, message)


async def _run(args: List[str], timeout: float, env: Optional[Dict[str, str]] = None) -> "subprocess.CompletedProcess[str]":
    """Run a command in a worker thread so the update animation keeps rendering."""
    return await asyncio.to_thread(
        subprocess.run, args, capture_output=True, text=True, timeout=timeout, check=False, env=env,
    )


def _parse_shortstat(text: str) -> Tuple[int, int, int]:
    """'9 files changed, 312 insertions(+), 48 deletions(-)' -> (9, 312, 48)."""
    nums = {"file": 0, "insertion": 0, "deletion": 0}
    for m in re.finditer(r"(\d+) (file|insertion|deletion)", text):
        nums[m.group(2)] = int(m.group(1))
    return nums["file"], nums["insertion"], nums["deletion"]


async def perform_update(console: Any) -> bool:
    """Fast-forward the engine checkout (or reset clean managed engine if diverged) and refresh dependencies."""
    managed_dir = config.NOLTHIRA_HOME / "engine"
    is_managed_engine = (managed_dir / ".git").exists()
    engine_dir = managed_dir if is_managed_engine else config.CODEBASE_DIR

    if not (engine_dir / ".git").exists():
        console.print(
            "\n  [bold red]Update failed:[/bold red] Git repository metadata was not found."
        )
        console.print(f"  Expected location: {engine_dir}\n")
        return False

    is_termux = bool(os.environ.get("TERMUX_VERSION")) or "/com.termux/" in os.environ.get("PREFIX", "")
    requirements = engine_dir / ("requirements-termux.txt" if is_termux else "requirements.txt")
    do_cleanup = engine_dir == config.NOLTHIRA_HOME / "engine"
    do_deps = requirements.is_file()

    names = ["Memeriksa perubahan lokal", "Mengambil dari GitHub", "Menerapkan pembaruan"]
    idx_clean = idx_deps = -1
    if do_cleanup:
        idx_clean = len(names)
        names.append("Membersihkan workspace engine")
    if do_deps:
        idx_deps = len(names)
        names.append("Menyinkronkan dependensi")

    ui = UpdateAnimator(console, names)
    if not ui.animated:
        console.print("\n  [bold #00ffd7]⚡ Updating Nolthira Agent Engine...[/bold #00ffd7]\n")
    await ui.start()
    old_sha = get_local_commit(engine_dir) or ""

    async def fail(message: str, *extra: str) -> bool:
        await ui.close()
        console.print(message)
        for line in extra:
            console.print(line)
        return False

    try:
        ui.begin(0)
        status = await _run(["git", "-C", str(engine_dir), "status", "--porcelain"], 5.0)
        if status.returncode != 0:
            return await fail(f"  [bold red]Git status failed:[/bold red] {status.stderr.strip()}")
        if status.stdout.strip():
            return await fail(
                "  [yellow]Update stopped: local engine changes were detected. "
                "Commit or stash them before updating; nothing was discarded.[/yellow]\n"
            )
        ui.done(0, "bersih · tidak ada yang dibuang")

        ui.begin(1)
        fetch = await _run(["git", "-C", str(engine_dir), "fetch", "origin", "main", "--quiet"], 45.0)
        if fetch.returncode != 0:
            return await fail(f"  [bold red]Git fetch failed:[/bold red] {fetch.stderr.strip()}")
        ahead = await _run(["git", "-C", str(engine_dir), "rev-list", "--count", "HEAD..FETCH_HEAD"], 10.0)
        n_commits = int(ahead.stdout.strip()) if ahead.returncode == 0 and ahead.stdout.strip().isdigit() else 0
        ui.done(1, f"origin/main · {n_commits} commit baru")

        ui.begin(2)
        pull = await _run(["git", "-C", str(engine_dir), "merge", "--ff-only", "FETCH_HEAD"], 45.0)
        how = "fast-forward"
        if pull.returncode != 0:
            if is_managed_engine:
                prev_sha = (old_sha or "unknown")[:7]
                if not ui.animated:
                    console.print(
                        f"  [yellow]Managed engine branch diverged from origin/main (was {prev_sha}); syncing cleanly...[/yellow]"
                    )
                reset = await _run(["git", "-C", str(engine_dir), "reset", "--hard", "FETCH_HEAD"], 45.0)
                if reset.returncode != 0:
                    return await fail(f"  [bold red]Managed engine reset failed:[/bold red] {reset.stderr.strip()}")
                how = f"disinkronkan ulang (sebelumnya {prev_sha})"
            else:
                return await fail(f"  [bold red]Fast-forward update failed:[/bold red] {pull.stderr.strip()}")
        new_sha = get_local_commit(engine_dir) or ""
        files = added = deleted = 0
        message = ""
        if old_sha and new_sha:
            stat = await _run(["git", "-C", str(engine_dir), "diff", "--shortstat", old_sha, new_sha], 10.0)
            if stat.returncode == 0:
                files, added, deleted = _parse_shortstat(stat.stdout)
        if new_sha:
            log = await _run(["git", "-C", str(engine_dir), "log", "-1", "--format=%s", new_sha], 10.0)
            message = log.stdout.strip() if log.returncode == 0 else ""
        ui.stats(n_commits, files, added, deleted)
        ui.version(old_sha or new_sha, new_sha or old_sha, message)
        ui.done(2, f"{how} · {files} file · +{added} −{deleted}")
    except (OSError, subprocess.SubprocessError) as exc:
        return await fail(f"  [bold red]Update failed:[/bold red] {exc}")

    if do_cleanup:
        ui.begin(idx_clean)
        for target in ("website", "tests", "install.sh", "install.ps1", "wrangler.toml"):
            path = engine_dir / target
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.is_file():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        ui.done(idx_clean, "cache lama dihapus")

    if do_deps:
        ui.begin(idx_deps)
        venv_python = (
            config.NOLTHIRA_HOME / "venv" / "Scripts" / "python.exe"
            if sys.platform == "win32"
            else config.NOLTHIRA_HOME / "venv" / "bin" / "python"
        )
        python_executable = str(venv_python) if venv_python.exists() else sys.executable
        dependency_timeout = 600.0 if is_termux else 180.0
        dependency_env = os.environ.copy()
        if is_termux and not dependency_env.get("ANDROID_API_LEVEL"):
            getprop = shutil.which("getprop")
            if getprop:
                try:
                    api_level = (await _run([getprop, "ro.build.version.sdk"], 3.0)).stdout.strip()
                    if api_level.isdigit():
                        dependency_env["ANDROID_API_LEVEL"] = api_level
                except (OSError, subprocess.SubprocessError):
                    pass
        try:
            pip_args = [python_executable, "-m", "pip", "install", "-r", str(requirements), "--quiet"]
            if is_termux:
                pip_args.extend([
                    "--extra-index-url", "https://eutalix.github.io/android-pydantic-core/",
                    "--only-binary=pydantic-core",
                ])
            sync = await _run(pip_args, dependency_timeout, dependency_env)
            if sync.returncode != 0:
                ui.done(idx_deps, f"peringatan: {sync.stderr.strip()[-160:] or 'pip gagal'}", warn=True)
            elif is_termux:
                ui.done(idx_deps, "core siap (paket GUI Termux dilewati)")
            else:
                desktop_sync = await _run(
                    [python_executable, "-m", "pip", "install", f"{engine_dir}[desktop]", "--quiet"],
                    dependency_timeout,
                )
                if desktop_sync.returncode == 0:
                    ui.done(idx_deps, "core + desktop siap")
                else:
                    ui.done(idx_deps, f"peringatan desktop: {desktop_sync.stderr.strip()[-160:] or 'pip gagal'}", warn=True)
        except (OSError, subprocess.SubprocessError) as exc:
            ui.done(idx_deps, f"peringatan: {exc}", warn=True)

    try:
        CACHE_FILE.unlink(missing_ok=True)
    except OSError:
        pass

    new_sha = get_local_commit(engine_dir) or "latest"
    headline = f"✨ Nolthira Agent diperbarui ke [{new_sha[:7]}]"
    hint = "Restart Nolthira untuk memuat versi baru."
    if ui.animated:
        ui.finish(headline, hint)
        await ui.close(hold=1.4)
    else:
        console.print(f"\n  [bold #22c55e]{headline}.[/bold #22c55e]")
        console.print(f"  [dim]{hint}[/dim]\n")
    return True
