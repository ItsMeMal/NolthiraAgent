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
            self.assertNotIn(private_skills, paths)
            self.assertIn(Path(tmp) / "shared" / "skills", paths)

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
            self.assertIn(private_skills, paths)


if __name__ == "__main__":
    unittest.main()
