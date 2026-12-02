import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from nolthira.providers.nexus_route_oauth import (
    NexusRouteOAuth,
    OAuthHTTPError,
    OAuthSessionExpired,
    _open_authorization_url,
    _print_authorization_instructions,
)


class OAuthDeviceInstructionsTests(unittest.TestCase):
    def test_device_url_and_user_code_are_always_printed(self):
        url = "https://router.example/auth/oauth/device/verify?user_code=ABCD-EFGH"
        with patch("builtins.print") as printer:
            _print_authorization_instructions(url, "ABCD-EFGH")

        printed = "\n".join(str(call.args[0]) if call.args else "" for call in printer.call_args_list)
        self.assertIn(url, printed)
        self.assertIn("ABCD-EFGH", printed)
        self.assertIn("No localhost callback", printed)

    def test_headless_linux_does_not_claim_to_open_a_browser(self):
        with patch("nolthira.providers.nexus_route_oauth.IS_TERMUX", False), patch(
            "nolthira.providers.nexus_route_oauth.os.name", "posix"
        ), patch.dict("os.environ", {
            "DISPLAY": "", "WAYLAND_DISPLAY": "", "SSH_CLIENT": "127.0.0.1"
        }), patch("nolthira.providers.nexus_route_oauth.webbrowser.open") as browser_open:
            self.assertFalse(_open_authorization_url("https://router.example/auth/device"))
            browser_open.assert_not_called()


class NexusRouteOAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_uses_device_code_polling_and_persists_rotating_tokens(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            oauth = NexusRouteOAuth(store_path=Path(temp_dir) / "oauth" / "route.json")
            oauth._post_form = AsyncMock(side_effect=[
                {
                    "device_code": "device-code-secret",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": "https://router.example/auth/oauth/device/verify",
                    "verification_uri_complete": "https://router.example/auth/oauth/device/verify?user_code=ABCD-EFGH",
                    "expires_in": 600,
                    "interval": 1,
                },
                OAuthHTTPError(400, "authorization_pending", "authorization_pending"),
                {
                    "access_token": "access-device",
                    "refresh_token": "refresh-device",
                    "expires_in": 3600,
                    "refresh_expires_in": 86400,
                    "user": {"email": "user@example.com"},
                },
            ])
            with patch("nolthira.providers.nexus_route_oauth._open_authorization_url", return_value=False), patch(
                "nolthira.providers.nexus_route_oauth.asyncio.sleep", new=AsyncMock()
            ), patch("builtins.print"):
                saved = await oauth.login(timeout=600)

            self.assertEqual(saved["access_token"], "access-device")
            self.assertEqual(saved["refresh_token"], "refresh-device")
            self.assertEqual(saved["auth_method"], "device_code")
            self.assertEqual(oauth._load()["refresh_token"], "refresh-device")
            self.assertEqual(oauth._post_form.await_count, 3)
            poll_args = oauth._post_form.await_args_list[1].args
            self.assertEqual(poll_args[0], "/auth/oauth/token")
            self.assertEqual(
                oauth._post_form.await_args_list[1].args[1]["grant_type"],
                "urn:ietf:params:oauth:grant-type:device_code",
            )

    async def test_refresh_rotates_and_persists_token_pair(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            oauth = NexusRouteOAuth(store_path=Path(temp_dir) / "oauth" / "route.json")
            oauth._save({
                "access_token": "expired",
                "refresh_token": "refresh-old",
                "expires_at": time.time() - 1,
                "refresh_expires_at": time.time() + 3600,
                "user": {},
            })
            oauth._post_form = AsyncMock(return_value={
                "access_token": "access-new",
                "refresh_token": "refresh-new",
                "expires_in": 3600,
                "refresh_expires_in": 86400,
            })
            self.assertEqual(await oauth.get_access_token(), "access-new")
            oauth._post_form.assert_awaited_once()
            self.assertEqual(oauth._load()["refresh_token"], "refresh-new")

    async def test_missing_session_requires_signin(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            oauth = NexusRouteOAuth(store_path=Path(temp_dir) / "missing.json")
            with self.assertRaisesRegex(RuntimeError, "Use /provider"):
                await oauth.get_access_token()


    async def test_parallel_workers_refresh_once_and_share_rotated_token(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store_path = Path(temp_dir) / "oauth" / "route.json"
            first = NexusRouteOAuth(store_path=store_path)
            second = NexusRouteOAuth(store_path=store_path)
            first._save({
                "access_token": "expired",
                "refresh_token": "refresh-shared",
                "expires_at": time.time() - 1,
                "refresh_expires_at": time.time() + 3600,
                "user": {},
            })
            calls = []

            async def rotate(path, data):
                calls.append(data["refresh_token"])
                await __import__("asyncio").sleep(0.08)
                return {
                    "access_token": "access-rotated",
                    "refresh_token": "refresh-rotated",
                    "expires_in": 3600,
                    "refresh_expires_in": 86400,
                }

            first._post_form = AsyncMock(side_effect=rotate)
            second._post_form = AsyncMock(side_effect=rotate)
            tokens = await __import__("asyncio").gather(
                first.get_access_token(),
                second.get_access_token(),
            )

            self.assertEqual(tokens, ["access-rotated", "access-rotated"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(first._load()["refresh_token"], "refresh-rotated")

    async def test_force_refresh_replaces_an_access_token_rejected_by_inference_api(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            oauth = NexusRouteOAuth(store_path=Path(temp_dir) / "route.json")
            oauth._save({
                "access_token": "access-rejected",
                "refresh_token": "refresh-valid",
                "expires_at": time.time() + 3600,
                "refresh_expires_at": time.time() + 86400,
                "user": {},
            })
            oauth._post_form = AsyncMock(return_value={
                "access_token": "access-new",
                "refresh_token": "refresh-new",
                "expires_in": 3600,
                "refresh_expires_in": 86400,
            })

            token = await oauth.get_access_token(
                force_refresh=True,
                rejected_token="access-rejected",
            )
            self.assertEqual(token, "access-new")
            self.assertEqual(oauth._load()["refresh_token"], "refresh-new")

    async def test_server_rejected_refresh_marks_session_for_reauthentication(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            oauth = NexusRouteOAuth(store_path=Path(temp_dir) / "route.json")
            oauth._save({
                "access_token": "expired",
                "refresh_token": "refresh-revoked",
                "expires_at": time.time() - 1,
                "refresh_expires_at": time.time() + 3600,
                "user": {},
            })
            oauth._post_form = AsyncMock(
                side_effect=OAuthHTTPError(401, "Refresh token expired or revoked", "invalid_grant")
            )

            with self.assertRaisesRegex(OAuthSessionExpired, "Sign in again"):
                await oauth.get_access_token()

            self.assertTrue(oauth.needs_reauth())
            self.assertFalse(oauth.has_session())
            self.assertEqual(oauth._load()["refresh_token"], "refresh-revoked")

    async def test_rejected_refresh_uses_a_newer_token_pair_written_by_another_worker(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store_path = Path(temp_dir) / "route.json"
            oauth = NexusRouteOAuth(store_path=store_path)
            oauth._save({
                "access_token": "access-old",
                "refresh_token": "refresh-old",
                "expires_at": time.time() - 1,
                "refresh_expires_at": time.time() + 3600,
                "user": {},
            })

            async def stale_refresh(path, data):
                oauth._save({
                    "access_token": "access-newer",
                    "refresh_token": "refresh-newer",
                    "expires_at": time.time() + 3600,
                    "refresh_expires_at": time.time() + 86400,
                    "user": {},
                })
                raise OAuthHTTPError(401, "Refresh token expired or revoked", "invalid_grant")

            oauth._post_form = AsyncMock(side_effect=stale_refresh)
            token = await oauth.get_access_token()
            self.assertEqual(token, "access-newer")
            self.assertFalse(oauth.needs_reauth())


if __name__ == "__main__":
    unittest.main()
