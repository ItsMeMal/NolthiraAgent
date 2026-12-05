import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / ".skills"


class BundledSkillTests(unittest.TestCase):
    def test_requested_skill_bundles_include_their_license_and_instruction_file(self):
        expected = {
            "antislop": ("SKILL.md", "LICENSE"),
            "antislop-ui": ("SKILL.md", "LICENSE-web-quality-skills"),
            "antislop-layoutmobile": ("SKILL.md",),
            "antislop-human": ("SKILL.md", "LICENSE-web-quality-skills"),
            "antislop-copywriting": ("SKILL.md",),
            "stop-slop": ("SKILL.md", "LICENSE", "references/phrases.md", "references/structures.md"),
            "ui-ux-pro-max": ("SKILL.md", "LICENSE", "scripts/search.py", "scripts/core.py", "data/styles.csv", "data/ux-guidelines.csv", "references/quick-reference.md"),
            "frontend-design": ("SKILL.md", "LICENSE"),
            "high-end-visual-design": ("SKILL.md", "LICENSE"),
        }
        for skill, files in expected.items():
            for relative in files:
                with self.subTest(skill=skill, file=relative):
                    self.assertTrue((SKILLS / skill / relative).is_file())

    def test_ui_ux_pro_max_search_database_and_stack_guides_execute_offline(self):
        script = SKILLS / "ui-ux-pro-max" / "scripts" / "search.py"
        commands = (
            [sys.executable, str(script), "fintech dashboard typography", "--design-system", "-p", "Nolthira Test"],
            [sys.executable, str(script), "keyboard focus contrast", "--domain", "ux"],
            [sys.executable, str(script), "responsive native components", "--stack", "react-native"],
        )
        for command in commands:
            with self.subTest(command=command):
                result = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr[-3000:])
                self.assertTrue(result.stdout.strip(), result.stderr[-1000:])


if __name__ == "__main__":
    unittest.main()
