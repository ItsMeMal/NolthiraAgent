import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nolthira.config import resolve_nolthira_home, resolve_shared_memory_db_path, resolve_shared_skills_dir
from nolthira.migrate_shared_home import merge_home, merge_mcp_config
from nolthira.memory.sqlite_memory import SQLiteMemory
from nolthira.storage import set_directory_permissions, set_file_permissions
from nolthira.toolsets import ToolsetManager
from nolthira.skills.manager import SkillManager


class SharedHomePathTests(unittest.TestCase):
    def test_explicit_shared_home_overrides_account_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            selected = root / "shared" / "nolthira"
            resolved = resolve_nolthira_home(str(selected), user_home=root / "user")
            self.assertEqual(resolved, selected.resolve())

    def test_custom_home_override_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            selected = root / "custom"
            resolved = resolve_nolthira_home(home_override=str(selected), user_home=root / "user")
            self.assertEqual(resolved, selected.resolve())

    def test_default_home_remains_per_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(resolve_nolthira_home(user_home=root), root / ".nolthira")

    def test_shared_memory_ignores_account_local_absolute_db_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared = root / "shared"
            shared.mkdir()
            env_file = shared / ".env"
            env_file.touch()
            result = resolve_shared_memory_db_path(
                str(root / "account" / "private.db"), env_file, shared, root
            )
            self.assertEqual(result, shared / "nolthira_memory.db")

    def test_shared_memory_accepts_db_paths_inside_shared_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared = root / "shared"
            shared.mkdir()
            env_file = shared / ".env"
            env_file.touch()
            result = resolve_shared_memory_db_path(
                "state/custom.db", env_file, shared, root
            )
            self.assertEqual(result, shared / "state" / "custom.db")

    def test_shared_skills_reject_account_local_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared = root / "shared"
            shared.mkdir()
            result = resolve_shared_skills_dir(str(root / "account" / "skills"), shared)
            self.assertEqual(result, shared / "skills")



@unittest.skipIf(os.name == "nt", "POSIX permissions are not available on Windows")
class SharedPermissionTests(unittest.TestCase):
    def test_shared_paths_are_group_writable_but_not_world_accessible(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"NOLTHIRA_SHARED_HOME": tmp}):
            directory = Path(tmp) / "state"
            directory.mkdir()
            set_directory_permissions(directory)
            target = directory / "providers.json"
            target.write_text("{}", encoding="utf-8")
            set_file_permissions(target)
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o2770)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o660)


class SharedHomeMergeTests(unittest.TestCase):
    def test_merge_preserves_primary_config_and_imports_missing_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source-home"
            target = root / "shared-home"
            (source / "oauth").mkdir(parents=True)
            (target / "oauth").mkdir(parents=True)
            (source / "engine").mkdir()
            (source / "engine" / "source-only.txt").write_text("do not install a second engine", encoding="utf-8")
            (source / "oauth" / "new-token.json").write_text('{"token":"source"}', encoding="utf-8")
            (source / "oauth" / "shared-token.json").write_text('{"token":"source-old"}', encoding="utf-8")
            (target / "oauth" / "shared-token.json").write_text('{"token":"primary"}', encoding="utf-8")
            (source / "unique-state.json").write_text('{"from":"source"}', encoding="utf-8")
            (source / "gateway").mkdir()
            (source / "gateway" / "telegram.pid.json").write_text('{"pid":123}', encoding="utf-8")

            (source / ".env").write_text(
                "NOLTHIRA_MODEL=source-model\nSOURCE_ONLY_SETTING=keep-me\n",
                encoding="utf-8",
            )
            (target / ".env").write_text("NOLTHIRA_MODEL=primary-model\n", encoding="utf-8")

            source_profiles = {
                "version": 1,
                "active_provider_id": "source-router",
                "providers": {
                    "shared-router": {"name": "Primary", "api_key": "primary-key"},
                    "source-router": {"name": "Imported", "api_key": "source-key"},
                },
            }
            target_profiles = {
                "version": 1,
                "active_provider_id": "shared-router",
                "providers": {
                    "shared-router": {"name": "Primary", "api_key": "primary-key"},
                },
            }
            (source / "providers.json").write_text(json.dumps(source_profiles), encoding="utf-8")
            (target / "providers.json").write_text(json.dumps(target_profiles), encoding="utf-8")

            source_db = SQLiteMemory(source / "nolthira_memory.db")
            source_db.store_memory("source-fact", "from source")
            source_db.save_message("source-session", "user", "message from source")
            target_db = SQLiteMemory(target / "nolthira_memory.db")
            target_db.store_memory("primary-fact", "from primary")

            stats = merge_home(source, target)

            merged_env = (target / ".env").read_text(encoding="utf-8")
            self.assertIn("NOLTHIRA_MODEL=primary-model", merged_env)
            self.assertIn("SOURCE_ONLY_SETTING=keep-me", merged_env)
            profiles = json.loads((target / "providers.json").read_text(encoding="utf-8"))
            self.assertEqual(profiles["active_provider_id"], "shared-router")
            self.assertEqual(profiles["providers"]["shared-router"]["api_key"], "primary-key")
            self.assertEqual(profiles["providers"]["source-router"]["api_key"], "source-key")
            self.assertEqual((target / "oauth" / "shared-token.json").read_text(encoding="utf-8"), '{"token":"primary"}')
            self.assertTrue((target / "oauth" / "new-token.json").exists())
            self.assertTrue((target / "unique-state.json").exists())
            self.assertFalse((target / "engine").exists())
            self.assertFalse((target / "gateway").exists())
            self.assertGreaterEqual(stats["database_messages"], 1)
            self.assertGreaterEqual(stats["database_memories"], 1)

            reopened = SQLiteMemory(target / "nolthira_memory.db")
            self.assertTrue(reopened.recall_memories("source-fact"))
            self.assertTrue(reopened.recall_memories("primary-fact"))
            self.assertTrue(reopened.list_sessions(include_empty=True) or reopened.search_sessions("message from source"))

    def test_same_source_and_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            with self.assertRaises(ValueError):
                merge_home(home, home)

    def test_nested_source_and_destination_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            target = source / ".nolthira"
            with self.assertRaises(ValueError):
                merge_home(source, target)

    @unittest.skipIf(os.name == "nt", "POSIX executable and symlink modes are not available on Windows")
    def test_migration_never_chmods_engine_venv_or_symlink_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            target = root / "shared"
            source.mkdir()
            target.mkdir()
            (target / "engine" / "bin").mkdir(parents=True)
            (target / "venv" / "bin").mkdir(parents=True)

            engine_script = target / "engine" / "bin" / "tool"
            venv_script = target / "venv" / "bin" / "activate"
            engine_script.write_text("#!/bin/sh\\n", encoding="utf-8")
            venv_script.write_text("#!/bin/sh\\n", encoding="utf-8")
            engine_script.chmod(0o755)
            venv_script.chmod(0o755)

            outside_secret = root / "outside-secret"
            outside_secret.write_text("keep permissions", encoding="utf-8")
            outside_secret.chmod(0o700)
            (source / "external-link").symlink_to(outside_secret)

            imported_state = source / "user-state.json"
            imported_state.write_text("{}", encoding="utf-8")
            imported_state.chmod(0o600)

            with patch.dict(os.environ, {"NOLTHIRA_SHARED_HOME": str(target)}):
                merge_home(source, target)

            self.assertEqual(stat.S_IMODE(engine_script.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(venv_script.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(outside_secret.stat().st_mode), 0o700)
            self.assertTrue((target / "external-link").is_symlink())
            self.assertEqual(stat.S_IMODE((target / "user-state.json").stat().st_mode), 0o660)


    @unittest.skipIf(os.name == "nt", "POSIX shared file modes are not available on Windows")
    def test_atomic_skill_and_toolset_writes_are_group_accessible(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / "shared"
            shared.mkdir()
            with patch.dict(os.environ, {"NOLTHIRA_SHARED_HOME": str(shared)}):
                toolset_path = shared / "toolsets.json"
                toolsets = ToolsetManager(toolset_path)
                toolsets._save()
                skills_dir = shared / "skills"
                skills = SkillManager(skills_dir, extra_dirs=[])
                skill_path = skills_dir / "sample" / "SKILL.md"
                skills._atomic_write_skill(skill_path, "# Sample\\n")
            self.assertEqual(stat.S_IMODE(toolset_path.stat().st_mode), 0o660)
            self.assertEqual(stat.S_IMODE(skill_path.stat().st_mode), 0o660)
            self.assertEqual(stat.S_IMODE(skills_dir.stat().st_mode), 0o2770)


    def test_mcp_configs_merge_missing_servers_and_keep_primary_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "user" / ".config" / "nexus" / "mcp.json"
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps({
                "mcpServers": {
                    "shared": {"command": "primary"},
                    "imported": {"command": "source"},
                }
            }), encoding="utf-8")
            target_home = root / "shared"
            target_mcp = target_home / ".agents" / "mcp.json"
            target_mcp.parent.mkdir(parents=True)
            target_mcp.write_text(json.dumps({
                "mcpServers": {"shared": {"command": "shared-home"}}
            }), encoding="utf-8")

            stats = merge_mcp_config(source, target_home)

            merged = json.loads(target_mcp.read_text(encoding="utf-8"))
            self.assertEqual(merged["mcpServers"]["shared"]["command"], "shared-home")
            self.assertEqual(merged["mcpServers"]["imported"]["command"], "source")
            self.assertEqual(stats["mcp_servers_added"], 1)
            self.assertEqual(stats["mcp_conflicts_kept"], 1)
            self.assertTrue(source.exists())


if __name__ == "__main__":
    unittest.main()
