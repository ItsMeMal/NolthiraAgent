import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from rich.console import Console

from nolthira import updater
from nolthira.ui import tui


class UpdateCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_rest_api_403_uses_git_ls_remote_fallback(self):
        class ForbiddenResponse:
            status_code = 403
            headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000100"}

            def json(self):
                return {"message": "API rate limit exceeded"}

        class ForbiddenClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url):
                self.url = url
                return ForbiddenResponse()

        remote_sha = "b" * 40
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "update-cache.json"
            with patch.object(updater, "CACHE_FILE", cache), patch.object(
                updater, "get_local_commit", return_value="a" * 40
            ), patch.object(updater.httpx, "AsyncClient", return_value=ForbiddenClient()), patch.object(
                updater, "_fetch_remote_sha_via_git", new=AsyncMock(return_value=(remote_sha, None))
            ) as git_fallback:
                result = await updater.check_for_update(force=True)

            self.assertTrue(result["update_available"])
            self.assertEqual(result["full_remote_sha"], remote_sha)
            self.assertIn("Git fallback", result["message"])
            git_fallback.assert_awaited_once()
            self.assertTrue(cache.is_file())

    async def test_rest_api_403_and_git_fallback_failure_reports_both_reasons(self):
        class ForbiddenResponse:
            status_code = 403
            headers = {"X-RateLimit-Remaining": "0"}

            def json(self):
                return {"message": "API rate limit exceeded"}

        class ForbiddenClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url):
                return ForbiddenResponse()

        async def fallback_failure():
            return None, "git authentication failed"

        with patch.object(updater, "get_local_commit", return_value="a" * 40), patch.object(
            updater.httpx, "AsyncClient", return_value=ForbiddenClient()
        ), patch.object(updater, "_fetch_remote_sha_via_git", side_effect=fallback_failure):
            result = await updater.check_for_update(force=True)

        self.assertFalse(result["update_available"])
        self.assertIn("rate limit", result["check_error"].lower())
        self.assertIn("git authentication failed", result["check_error"])

    async def test_rate_limit_response_explains_403(self):
        class Response:
            status_code = 403
            headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000100"}

            def json(self):
                return {"message": "API rate limit exceeded"}

        self.assertIn("rate limit exhausted", updater._describe_github_error(Response()).lower())

    def test_cached_update_compares_full_commit_shas(self):
        local_sha = "a" * 40
        remote_sha = "b" * 40
        now = 1_800_000_000.0

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "update-cache.json"
            with patch.object(updater, "CACHE_FILE", cache):
                updater._write_update_cache(local_sha, remote_sha, "New release", now)
                hit, payload = updater._read_update_cache(local_sha, now + 1)

            self.assertTrue(hit)
            self.assertIsNotNone(payload)
            self.assertEqual(payload["full_remote_sha"], remote_sha)
            self.assertEqual(payload["remote_sha"], remote_sha[:7])
            self.assertTrue(payload["update_available"])

    def test_cache_is_invalidated_when_local_commit_changes(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "update-cache.json"
            with patch.object(updater, "CACHE_FILE", cache):
                updater._write_update_cache("a" * 40, "b" * 40, "New release", now)
                hit, payload = updater._read_update_cache("c" * 40, now + 1)
        self.assertFalse(hit)
        self.assertIsNone(payload)

    def test_legacy_short_sha_cache_is_ignored(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "update-cache.json"
            cache.write_text(json.dumps({
                "schema": 2,
                "timestamp": now,
                "local_sha": "a" * 7,
                "remote_sha": "b" * 7,
                "update_available": True,
            }), encoding="utf-8")
            with patch.object(updater, "CACHE_FILE", cache):
                hit, payload = updater._read_update_cache("a" * 40, now + 1)
        self.assertFalse(hit)
        self.assertIsNone(payload)


class UpdateCheckErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_network_failure_is_reported_not_hidden_as_current(self):
        class OfflineClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url):
                raise httpx.ConnectError("offline")

        async def offline_git_fallback():
            return None, "offline"

        with patch.object(updater, "get_local_commit", return_value="a" * 40), patch.object(
            updater.httpx, "AsyncClient", return_value=OfflineClient()
        ), patch.object(updater, "_fetch_remote_sha_via_git", side_effect=offline_git_fallback):
            result = await updater.check_for_update(force=True)

        self.assertFalse(result["update_available"])
        self.assertIn("check_error", result)
        self.assertIn("ConnectError", result["check_error"])

    def test_manual_update_card_displays_check_failure(self):
        import io

        buffer = io.StringIO()
        original_console = tui.console
        tui.console = Console(file=buffer, width=100, force_terminal=False)
        try:
            tui.render_update_card({
                "update_available": False,
                "check_error": "Could not reach GitHub: ConnectError.",
            })
        finally:
            tui.console = original_console

        rendered = buffer.getvalue()
        self.assertIn("Could not check for updates", rendered)
        self.assertNotIn("up to date", rendered.lower())


class PerformUpdateDivergenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_managed_engine_recovers_cleanly_from_diverging_branches(self):
        import io
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            home = root / ".nolthira"
            engine = home / "engine"

            def _git(*args, cwd=None):
                res = subprocess.run(
                    ["git", *args],
                    cwd=str(cwd) if cwd else None,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return res.stdout.strip()

            _git("init", "--bare", str(remote))
            seed = root / "seed"
            _git("clone", str(remote), str(seed))
            _git("config", "user.email", "ci@example.com", cwd=seed)
            _git("config", "user.name", "CI", cwd=seed)
            (seed / "README.md").write_text("v1\n", encoding="utf-8")
            _git("add", "README.md", cwd=seed)
            _git("commit", "-m", "v1", cwd=seed)
            _git("branch", "-M", "main", cwd=seed)
            _git("push", "-u", "origin", "main", cwd=seed)
            _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=remote)

            # Install managed engine checkout and diverge it with an extra local commit
            home.mkdir(parents=True, exist_ok=True)
            _git("clone", str(remote), str(engine))
            _git("config", "user.email", "ci@example.com", cwd=engine)
            _git("config", "user.name", "CI", cwd=engine)
            (engine / "README.md").write_text("local diverged\n", encoding="utf-8")
            _git("commit", "-am", "diverged local", cwd=engine)

            # Advance upstream main on another branch
            (seed / "README.md").write_text("v2 upstream\n", encoding="utf-8")
            _git("commit", "-am", "v2 upstream", cwd=seed)
            _git("push", "origin", "main", cwd=seed)
            upstream_sha = _git("rev-parse", "HEAD", cwd=seed)

            con = Console(file=io.StringIO(), width=100, force_terminal=False)
            with patch.object(updater.config, "NOLTHIRA_HOME", home), patch.object(
                updater.config, "CODEBASE_DIR", engine
            ):
                ok = await updater.perform_update(con)

            self.assertTrue(ok)
            self.assertEqual(_git("rev-parse", "HEAD", cwd=engine), upstream_sha)
            self.assertEqual((engine / "README.md").read_text(encoding="utf-8"), "v2 upstream\n")


if __name__ == "__main__":
    unittest.main()
