import tempfile
import unittest
from pathlib import Path

from nolthira.skills import SkillManager
from nolthira.tools.skill_tools import get_skill_tools


class SkillLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.primary = root / "writable-skills"
        self.external = root / "shared-skills"
        self.manager = SkillManager(self.primary, extra_dirs=[self.external])

    def tearDown(self):
        self.tmp.cleanup()

    def test_task_skill_selector_reserves_matching_workspace_and_plugin_skills(self):
        from nolthira.core.agent import _select_task_skills

        workspace = self.external / "project"
        project_skill = workspace / ".skills" / "project-conventions" / "SKILL.md"
        plugin_skill = workspace / "plugins" / "design-plugin" / "skills" / "design-audit" / "SKILL.md"
        bundled_skill = self.external / "bundled" / "frontend-design" / "SKILL.md"
        entries = (
            (project_skill, "project-conventions", "Project workspace conventions for UI design and frontend implementation."),
            (plugin_skill, "design-audit", "Plugin skill for UI layout design, review, and accessibility."),
            (bundled_skill, "frontend-design", "Distinctive frontend UI design, layout, and typography."),
        )
        for path, name, description in entries:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f"---\\nname: {name}\\ndescription: {description}\\n---\\n\\nUse this task guidance.\\n",
                encoding="utf-8",
            )
        manager = SkillManager(
            self.primary,
            extra_dirs=[workspace / ".skills", workspace / "plugins" / "design-plugin" / "skills", self.external / "bundled"],
        )
        selected = _select_task_skills(
            manager,
            "design a UI layout for this project and review the frontend",
            workspace_dir=workspace,
            top_k=12,
            max_skills=4,
        )
        names = [skill.name for skill in selected]
        self.assertIn("project-conventions", names)
        self.assertIn("design-audit", names)
        self.assertIn("frontend-design", names)
        self.assertLess(names.index("project-conventions"), names.index("frontend-design"))
        self.assertLess(names.index("design-audit"), names.index("frontend-design"))

    def test_bundled_design_and_writing_skills_route_by_task_domain(self):
        self.external.mkdir(parents=True, exist_ok=True)
        skill_defs = (
            ("antislop", "Anti-slop rules for UI generation and frontend design."),
            ("antislop-ui", "UI visual design layout components and motion."),
            ("ui-ux-pro-max", "UI UX design system color typography layout and responsive UX."),
            ("frontend-design", "Distinctive frontend design visual identity and layout."),
            ("high-end-visual-design", "High-end luxury premium agency-grade visual design."),
            ("stop-slop", "Remove AI writing patterns from prose and copywriting."),
            ("antislop-copywriting", "Anti-slop writing copy CTAs and interface copy."),
            ("antislop-human", "Accessibility contrast keyboard focus and WCAG."),
            ("antislop-layoutmobile", "Responsive mobile layout breakpoints overflow and tap targets."),
        )
        for name, description in skill_defs:
            (self.external / f"{name}.md").write_text(
                f"# {name}\nDescription: {description}\n\nUse these domain-specific instructions.\n",
                encoding="utf-8",
            )

        ui = [s.name for s in self.manager.match_skills("design a product UI and improve frontend layout typography", top_k=12)]
        writing = [s.name for s in self.manager.match_skills("rewrite this marketing copy and article to remove AI prose patterns", top_k=12)]
        premium = [s.name for s in self.manager.match_skills("create a premium luxury high end agency visual design", top_k=12)]
        accessibility = [s.name for s in self.manager.match_skills("audit WCAG accessibility and keyboard focus contrast", top_k=12)]
        responsive = [s.name for s in self.manager.match_skills("fix mobile responsive breakpoints and overflow", top_k=12)]

        self.assertIn("antislop", ui)
        self.assertIn("antislop-ui", ui)
        self.assertIn("ui-ux-pro-max", ui)
        self.assertIn("frontend-design", ui)
        self.assertIn("stop-slop", writing)
        self.assertIn("antislop-copywriting", writing)
        self.assertIn("high-end-visual-design", premium)
        self.assertIn("antislop-human", accessibility)
        self.assertIn("antislop-layoutmobile", responsive)

    def test_visual_ui_requests_match_product_specific_art_direction_skill(self):
        self.external.mkdir(parents=True)
        skill_file = self.external / "ui-art-direction" / "SKILL.md"
        skill_file.parent.mkdir(parents=True)
        skill_file.write_text(
            "---\n"
            "name: ui-art-direction\n"
            "description: Product-specific visual design and art direction for web, mobile, desktop, CLI/TUI, graphic design, typography, layout, and visual identity.\n"
            "---\n\n"
            "Derive visual direction from the actual product and verify the rendered result.\n",
            encoding="utf-8",
        )
        matches = self.manager.match_skills("bikin desain UI mobile app yang unik dan tidak generik", top_k=5)
        self.assertIn("ui-art-direction", [skill.name for skill in matches])

    def test_backend_api_task_does_not_match_visual_art_direction_only(self):
        self.external.mkdir(parents=True)
        skill_file = self.external / "ui-art-direction" / "SKILL.md"
        skill_file.parent.mkdir(parents=True)
        skill_file.write_text(
            "---\nname: ui-art-direction\ndescription: Visual design, UI, UX, layout, typography, mobile, desktop, and graphic design.\n---\n\nDesign for the product.\n",
            encoding="utf-8",
        )
        matches = self.manager.match_skills("debug API authentication and database transaction retries", top_k=5)
        self.assertNotIn("ui-art-direction", [skill.name for skill in matches])

    def test_create_refuses_silent_overwrite_and_update_is_versioned_by_file_replacement(self):
        path = self.manager.save_skill(
            "api-debugging",
            "Debug API failures systematically.",
            "Inspect the response, identify the failing layer, reproduce the problem, and verify the targeted fix.",
        )
        self.assertTrue(path.is_file())
        with self.assertRaises(FileExistsError):
            self.manager.save_skill("api-debugging", "Overwrite", "Different content.")

        updated = self.manager.update_skill(
            "api-debugging",
            "Debug API failures with evidence.",
            "Capture the request and response, inspect transport and application errors, isolate the root cause, apply a targeted fix, and run regression tests.",
        )
        self.assertEqual(updated, path)
        skill = self.manager.get_skill("api-debugging")
        self.assertIn("Capture the request", skill.content)
        self.assertTrue(skill.writable)
        self.assertTrue(self.manager.validate_skill("api-debugging")["valid"])

    def test_delete_only_removes_skill_from_the_primary_writable_directory(self):
        self.manager.save_skill(
            "owned-skill",
            "A locally owned skill.",
            "Read the relevant source, apply the documented procedure, and verify the result.",
        )
        self.assertTrue(self.manager.delete_skill("owned-skill"))
        self.assertFalse(self.manager.delete_skill("owned-skill"))

    def test_external_skill_is_readable_but_cannot_be_updated_or_deleted(self):
        self.external.mkdir(parents=True)
        external_file = self.external / "shared-debug.md"
        external_file.write_text(
            "# Skill: shared-debug\nDescription: Shared debugging guide.\n\n"
            "Inspect logs, reproduce the issue, isolate the failure, and verify the final correction.\n",
            encoding="utf-8",
        )
        skill = self.manager.get_skill("shared-debug")
        self.assertIsNotNone(skill)
        self.assertFalse(skill.writable)
        self.assertEqual(skill.source, str(self.external.resolve()))
        # Read-only is an authorization property, not a content validation failure.
        self.assertTrue(self.manager.validate_skill("shared-debug")["valid"])

        with self.assertRaises(PermissionError):
            self.manager.update_skill(
                "shared-debug",
                "Changed shared skill.",
                "These instructions must not be written to a read-only source.",
            )
        with self.assertRaises(PermissionError):
            self.manager.delete_skill("shared-debug")
        self.assertTrue(external_file.exists())

    def test_skill_lookup_rejects_path_traversal(self):
        outside = Path(self.tmp.name) / "outside.md"
        outside.write_text(
            "# Skill: outside\\nDescription: Outside file.\\n\\n"
            "This content must not be reachable through a skill identifier lookup.\\n",
            encoding="utf-8",
        )
        self.assertIsNone(self.manager.get_skill("../outside"))
        self.assertIsNone(self.manager.get_skill(r"..\\outside"))

    def test_primary_source_wins_on_normalized_name_collision(self):
        self.primary.mkdir(parents=True, exist_ok=True)
        self.external.mkdir(parents=True, exist_ok=True)
        (self.primary / "api-debug.md").write_text(
            "# Skill: api-debug\nDescription: Local version.\n\nLocal instructions with enough detail to validate.",
            encoding="utf-8",
        )
        (self.external / "API_Debug.md").write_text(
            "# Skill: API_Debug\nDescription: External version.\n\nExternal instructions with enough detail to validate.",
            encoding="utf-8",
        )
        skills = self.manager.load_all_skills()
        matches = [skill for skill in skills if skill.name.lower().replace("-", "").replace("_", "") == "apidebug"]
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0].writable)
        self.assertIn("Local version", matches[0].description)

    def test_skill_names_cannot_escape_the_skill_directory(self):
        with self.assertRaises(ValueError):
            self.manager.save_skill(
                "../outside",
                "Invalid path.",
                "This should never be written outside the primary skills directory.",
            )
        with self.assertRaises(ValueError):
            self.manager.save_skill(
                r"..\outside",
                "Invalid path.",
                "This should never be written outside the primary skills directory.",
            )


    def test_create_refuses_to_shadow_an_external_read_only_skill(self):
        self.external.mkdir(parents=True)
        external_file = self.external / "shared-skill.md"
        external_file.write_text(
            "# Skill: shared-skill\nDescription: A shared external skill.\n\n"
            "Inspect the existing files, follow the task constraints, apply the procedure, and verify all results.\n",
            encoding="utf-8",
        )
        with self.assertRaises(PermissionError):
            self.manager.save_skill(
                "shared-skill",
                "Local shadow copy.",
                "This would shadow a shared skill and must be rejected by the manager.",
            )
        self.assertFalse((self.primary / "shared-skill.md").exists())
        self.assertTrue(external_file.exists())

    def test_tool_registry_exposes_the_full_local_skill_lifecycle(self):
        tools = {tool.name for tool in get_skill_tools(self.manager)}
        self.assertEqual(
            tools,
            {"list_skills", "read_skill", "create_skill", "update_skill", "delete_skill", "validate_skill"},
        )


if __name__ == "__main__":
    unittest.main()
