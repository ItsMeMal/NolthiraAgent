import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nolthira.github_app import mcp as gh_mcp


class _Env:
    def __init__(self, **kw):
        self.kw = kw

    def __enter__(self):
        self.p = mock.patch.dict(os.environ, self.kw, clear=False)
        self.p.start()
        return self

    def __exit__(self, *a):
        self.p.stop()


class CredentialTests(unittest.TestCase):
    def test_missing_app_is_reported(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            creds, err = gh_mcp.resolve_app_credentials()
        self.assertIsNone(creds)
        self.assertIn("/github setup", err)

    def test_key_file_is_used_as_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            pem = Path(tmp) / "k.pem"
            pem.write_text("KEY")
            with mock.patch.dict(os.environ, {"GITHUB_APP_ID": "1", "GITHUB_INSTALLATION_ID": "2",
                                              "GITHUB_APP_PRIVATE_KEY_PATH": str(pem)}, clear=True):
                creds, err = gh_mcp.resolve_app_credentials()
        self.assertEqual(err, "")
        self.assertEqual(creds["installation_id"], "2")
        self.assertEqual(Path(creds["key_path"]), pem.resolve())

    def test_inline_key_is_written_to_private_file(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gh_mcp.config, "NOLTHIRA_HOME", Path(tmp)), \
                mock.patch.dict(os.environ, {"GITHUB_APP_ID": "1", "GITHUB_INSTALLATION_ID": "2",
                                             "GITHUB_APP_PRIVATE_KEY": "-----BEGIN-----\\nabc\\n-----END-----"}, clear=True):
            creds, err = gh_mcp.resolve_app_credentials()
            self.assertEqual(err, "")
            text = Path(creds["key_path"]).read_text()
            self.assertIn("\nabc\n", text)
            if os.name != "nt":
                self.assertEqual(Path(creds["key_path"]).stat().st_mode & 0o077, 0)


class ConfigTests(unittest.TestCase):
    CREDS = {"app_id": "1", "installation_id": "2", "key_path": "/k/app.pem"}

    def test_binary_preferred_and_no_secret_in_config(self):
        with mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/github-mcp-server" if n == gh_mcp.BINARY_NAME else "/usr/bin/docker"):
            cfg, runner, err = gh_mcp.build_server_config(self.CREDS)
        self.assertEqual((runner, err), ("binary", ""))
        self.assertEqual(cfg.args, ["stdio"])
        self.assertEqual(cfg.env["GITHUB_APP_INSTALLATION_ID"], "2")
        self.assertNotIn("TOKEN", json.dumps(cfg.env))

    def test_docker_fallback_mounts_key_read_only(self):
        with mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/docker" if n == "docker" else None):
            cfg, runner, err = gh_mcp.build_server_config(self.CREDS)
        self.assertEqual(runner, "docker")
        self.assertIn("/k/app.pem:/run/github-app.pem:ro", cfg.args)
        self.assertEqual(cfg.args[-1], gh_mcp.DOCKER_IMAGE)

    def test_neither_available(self):
        with mock.patch("shutil.which", return_value=None):
            cfg, runner, err = gh_mcp.build_server_config(self.CREDS)
        self.assertIsNone(cfg)
        self.assertIn("Docker", err)


if __name__ == "__main__":
    unittest.main()
