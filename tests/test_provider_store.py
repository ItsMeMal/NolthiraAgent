import tempfile
import unittest
from pathlib import Path

from nolthira.providers.store import ProviderConfigStore, custom_provider_id


class ProviderConfigStoreTests(unittest.TestCase):
    def test_profiles_and_credentials_are_isolated_across_provider_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "providers.json"
            store = ProviderConfigStore(store_path)
            store.save_profile("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "or-key", "model-a")
            store.save_profile("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "ds-key", "deepseek-chat")

            reopened = ProviderConfigStore(store_path)
            self.assertEqual(reopened.get_active_provider_id(), "deepseek")
            self.assertEqual(reopened.get_profile("openrouter")["api_key"], "or-key")
            self.assertEqual(reopened.get_profile("deepseek")["api_key"], "ds-key")
            self.assertEqual(reopened.get_profile("openrouter")["model"], "model-a")

    def test_active_profile_survives_restart_and_working_directory_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "home" / "providers.json"
            ProviderConfigStore(store_path).save_profile(
                "custom_test", "Test Router", "https://router.example/v1", "secret", "test-model"
            )
            active = ProviderConfigStore(store_path).get_active_profile()
            self.assertEqual(active["id"], "custom_test")
            self.assertEqual(active["api_base"], "https://router.example/v1")
            self.assertEqual(active["api_key"], "secret")
            self.assertEqual(active["model"], "test-model")

    def test_custom_provider_id_is_stable_and_endpoint_sensitive(self):
        first = custom_provider_id("My Router", "https://router.example/v1")
        self.assertEqual(first, custom_provider_id("My Router", "https://router.example/v1/"))
        self.assertNotEqual(first, custom_provider_id("My Router", "https://other.example/v1"))

    def test_oauth_profile_does_not_store_access_token_as_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ProviderConfigStore(Path(tmp) / "providers.json")
            store.save_profile(
                "mallss_nexus_route", "Mallss Nexus Route",
                "https://ai-router.mallss-nexus.sbs/v1", "", auth_type="oauth"
            )
            self.assertEqual(store.get_active_profile()["api_key"], "")
            self.assertEqual(store.get_active_profile()["auth_type"], "oauth")


    def test_saved_custom_profiles_are_in_provider_picker_catalog(self):
        from unittest.mock import patch
        from nolthira.providers.manager import ProviderManager
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "providers.json"
            store = ProviderConfigStore(store_path)
            provider_id = custom_provider_id("Private Router", "https://router.example/v1")
            store.save_profile(
                provider_id, "Private Router", "https://router.example/v1", "secret",
                "private-model", protocol="openai-chat-completions"
            )
            with patch("nolthira.providers.store.DEFAULT_PROVIDER_STORE_PATH", store_path):
                provider = ProviderManager.get_provider(provider_id)
                self.assertIsNotNone(provider)
                self.assertEqual(provider.name, "Private Router")
                self.assertEqual(provider.default_base, "https://router.example/v1")

    @unittest.skipIf(__import__("os").name == "nt", "POSIX file modes are not available on Windows")
    def test_provider_store_is_owner_read_write_only(self):
        import stat
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "providers.json"
            ProviderConfigStore(path).save_profile("openai", "OpenAI", "https://api.openai.com/v1", "secret")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
