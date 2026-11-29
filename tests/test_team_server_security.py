import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException

from nolthira.team import server


class LocalDashboardSecurityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "workspace"
        self.sibling = self.base / "workspace-private"
        self.root.mkdir()
        self.sibling.mkdir()
        (self.sibling / "secret.txt").write_text("private", encoding="utf-8")
        self.previous_root = server.state.root_dir
        server.state.root_dir = self.root

    def tearDown(self):
        server.state.root_dir = self.previous_root
        self.temp.cleanup()

    async def test_sibling_directory_with_matching_prefix_is_denied(self):
        with self.assertRaises(HTTPException) as raised:
            await server.api_read_file(path="../workspace-private/secret.txt")
        self.assertEqual(raised.exception.status_code, 403)

    async def test_symlink_escape_is_denied(self):
        link = self.root / "external-link"
        try:
            link.symlink_to(self.sibling, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symlink creation is unavailable on this runner.")
        with self.assertRaises(HTTPException) as raised:
            await server.api_read_file(path="external-link/secret.txt")
        self.assertEqual(raised.exception.status_code, 403)

    def test_cors_regex_is_limited_to_loopback_origins(self):
        import re
        middleware = next(
            item for item in server.app.user_middleware
            if item.cls is server.CORSMiddleware
        )
        pattern = re.compile(middleware.kwargs["allow_origin_regex"])
        self.assertTrue(pattern.fullmatch("http://127.0.0.1:7891"))
        self.assertTrue(pattern.fullmatch("http://localhost:7891"))
        self.assertFalse(pattern.fullmatch("https://attacker.example"))

    def test_only_loopback_browser_origins_are_accepted(self):
        for origin in (
            "http://localhost:7891",
            "http://127.0.0.1:7891",
            "https://[::1]:7891",
        ):
            with self.subTest(origin=origin):
                self.assertTrue(server._is_local_browser_origin(origin))

        for origin in ("https://attacker.example", "null", "", "file://"):
            with self.subTest(origin=origin):
                self.assertFalse(server._is_local_browser_origin(origin))


if __name__ == "__main__":
    unittest.main()
