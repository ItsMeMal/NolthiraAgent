import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nolthira.skills.manager import _default_skill_search_paths


class SharedSkillPathTests(unittest.TestCase):
    def test_shared_mode_does_not_read_account_private_agent_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            account_home = Path(tmp) / "account"
            private_skills = account_home / ".agents" / "skills"
            private_skills.mkdir(parents=True)
            shared_home = Path(tmp) / "shared"
            with patch("nolthira.skills.manager.Path.home", return_value=account_home), patch(
                "nolthira.skills.manager.NOLTHIRA_HOME", shared_home
            ), patch.dict(os.environ, {"NOLTHIRA_SHARED_HOME": str(shared_home)}):
                paths = _default_skill_search_paths()
            normalized_paths = {path.resolve() for path in paths}
            self.assertNotIn(private_skills.resolve(), normalized_paths)
            self.assertIn((Path(tmp) / "shared" / "skills").resolve(), normalized_paths)

    def test_workspace_and_plugin_skill_roots_are_discovered_before_bundled_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "project"
            home = root / "nolthira-home"
            codebase = root / "codebase"
            expected = [
                workspace / ".skills",
                workspace / ".agents" / "skills",
                workspace / ".claude" / "skills",
                workspace / ".codex" / "skills",
                workspace / "plugins" / "design-plugin" / "skills",
                workspace / ".claude" / "plugins" / "review-plugin" / "skills",
                home / "plugins" / "global-plugin" / "skills",
                codebase / "plugins" / "bundled-plugin" / "skills",
            ]
            for directory in expected:
                directory.mkdir(parents=True, exist_ok=True)

            with patch("nolthira.skills.manager.WORKSPACE_DIR", workspace), patch(
                "nolthira.skills.manager.NOLTHIRA_HOME", home
            ), patch("nolthira.skills.manager.__file__", str(codebase / "nolthira" / "skills" / "manager.py")), patch(
                "nolthira.skills.manager.Path.home", return_value=root / "user"
            ), patch.dict(os.environ, {"NOLTHIRA_SHARED_HOME": str(home)}):
                paths = _default_skill_search_paths()

            for directory in expected:
                self.assertIn(directory.resolve(), paths)
            self.assertLess(
                paths.index((workspace / ".skills").resolve()),
                paths.index((codebase / ".skills").resolve()),
            )

    def test_normal_mode_keeps_private_agent_skill_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            account_home = Path(tmp) / "account"
            private_skills = account_home / ".agents" / "skills"
            private_skills.mkdir(parents=True)
            with patch("nolthira.skills.manager.Path.home", return_value=account_home), patch.dict(
                os.environ, {}, clear=False
            ):
                os.environ.pop("NOLTHIRA_SHARED_HOME", None)
                paths = _default_skill_search_paths()
            self.assertIn(private_skills.resolve(), {path.resolve() for path in paths})


if __name__ == "__main__":
    unittest.main()
