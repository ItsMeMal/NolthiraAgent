import tempfile
import unittest
from pathlib import Path

from nolthira.security import RiskLevel, SecurityGuard


class WorkspaceAwareSecurityGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "website-only"
        self.workspace.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_allows_recursive_delete_of_absolute_path_inside_workspace(self):
        target = self.workspace / "node_modules"
        level, _ = SecurityGuard.assess_command_risk(
            f"rm -rf {target}",
            root_dir=self.workspace,
        )
        self.assertEqual(level, RiskLevel.SUSPICIOUS)

    def test_allows_recursive_delete_of_relative_build_artifact(self):
        level, _ = SecurityGuard.assess_command_risk(
            "rm -rf ./dist",
            root_dir=self.workspace,
        )
        self.assertEqual(level, RiskLevel.SUSPICIOUS)

    def test_blocks_recursive_delete_outside_workspace(self):
        target = self.workspace.parent / "other-project"
        level, reason = SecurityGuard.assess_command_risk(
            f"rm -rf {target}",
            root_dir=self.workspace,
        )
        self.assertEqual(level, RiskLevel.DANGEROUS)
        self.assertIn("outside the active workspace", reason)

    def test_blocks_root_filesystem_delete(self):
        level, _ = SecurityGuard.assess_command_risk(
            "rm -rf /",
            root_dir=self.workspace,
        )
        self.assertEqual(level, RiskLevel.DANGEROUS)

    def test_checks_each_delete_in_compound_shell_command(self):
        level, _ = SecurityGuard.assess_command_risk(
            f"rm -rf {self.workspace / 'dist'} && rm -rf /",
            root_dir=self.workspace,
        )
        self.assertEqual(level, RiskLevel.DANGEROUS)

    def test_allows_a_workspace_under_root_home(self):
        workspace = Path("/root/website-only")
        target = workspace / "src" / "app.py"
        self.assertTrue(SecurityGuard.is_path_safe(target, workspace))

    def test_filesystem_paths_must_stay_inside_workspace(self):
        inside = self.workspace / "src" / "app.py"
        outside = self.workspace.parent / "outside.txt"
        self.assertTrue(SecurityGuard.is_path_safe(inside, self.workspace))
        self.assertFalse(SecurityGuard.is_path_safe(outside, self.workspace))

    def test_secret_files_remain_protected_inside_workspace(self):
        secret = self.workspace / ".env"
        self.assertTrue(SecurityGuard.is_path_safe(secret, self.workspace))
        self.assertTrue(SecurityGuard.is_secret_path(secret))
        self.assertFalse(SecurityGuard.is_secret_path(self.workspace / ".env.example"))


if __name__ == "__main__":
    unittest.main()
