import unittest
from unittest.mock import AsyncMock, patch

import httpx

from nolthira.core.llm import LLMClient


class _FakeAsyncClient:
    responses = []
    seen_models = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        type(self).seen_models.append((json or {}).get("model"))
        return type(self).responses.pop(0)


class LLMModelFailoverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _FakeAsyncClient.responses = []
        _FakeAsyncClient.seen_models = []

    async def test_fallback_models_are_discovered_automatically_after_primary_retries(self):
        _FakeAsyncClient.responses = [
            httpx.Response(503, json={"error": {"message": "primary unavailable"}}),
            httpx.Response(503, json={"error": {"message": "primary still unavailable"}}),
            httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Fallback answered"}}]}),
        ]
        notices = []
        catalog_lookup = AsyncMock(return_value=["primary-model", "backup-model", "backup-model-2"])
        llm = LLMClient(
            api_key="test-key", api_base="https://router.example/v1", model="primary-model",
            max_retries=1, fallback_model_provider=catalog_lookup,
        )

        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient), patch(
            "nolthira.core.llm.asyncio.sleep", new=AsyncMock()
        ):
            result = await llm.chat_completion(
                [{"role": "user", "content": "hello"}],
                on_retry=lambda attempt, total, reason: notices.append(reason),
            )

        self.assertEqual(result["content"], "Fallback answered")
        self.assertEqual(_FakeAsyncClient.seen_models, ["primary-model", "primary-model", "backup-model"])
        self.assertEqual(llm.last_usage["model"], "backup-model")
        self.assertTrue(any("automatic failover to backup-model" in item for item in notices))
        self.assertEqual(llm.model, "primary-model")
        catalog_lookup.assert_awaited_once()

    async def test_failover_walks_all_discovered_compatible_models_in_order(self):
        _FakeAsyncClient.responses = [
            httpx.Response(503, json={"error": {"message": "primary unavailable"}}),
            httpx.Response(503, json={"error": {"message": "backup unavailable"}}),
            httpx.Response(503, json={"error": {"message": "backup two unavailable"}}),
        ]
        catalog_lookup = AsyncMock(return_value=["primary-model", "backup-model", "backup-model-2"])
        llm = LLMClient(
            api_key="test-key", api_base="https://router.example/v1", model="primary-model",
            max_retries=0, fallback_model_provider=catalog_lookup,
        )

        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient):
            with self.assertRaisesRegex(RuntimeError, "primary-model -> backup-model -> backup-model-2"):
                await llm.chat_completion([{"role": "user", "content": "hello"}])

        self.assertEqual(_FakeAsyncClient.seen_models, ["primary-model", "backup-model", "backup-model-2"])

    async def test_authentication_failure_does_not_trigger_model_failover(self):
        _FakeAsyncClient.responses = [
            httpx.Response(401, json={"error": {"message": "Invalid API key"}}),
        ]
        catalog_lookup = AsyncMock(return_value=["backup-model"])
        llm = LLMClient(
            api_key="bad-key", api_base="https://router.example/v1", model="primary-model",
            max_retries=0, fallback_model_provider=catalog_lookup,
        )

        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient):
            with self.assertRaisesRegex(RuntimeError, "API Error \\(401\\)"):
                await llm.chat_completion([{"role": "user", "content": "hello"}])

        catalog_lookup.assert_not_awaited()

    async def test_discovery_filters_duplicate_and_non_chat_models(self):
        _FakeAsyncClient.responses = [
            httpx.Response(503, json={"error": {"message": "primary unavailable"}}),
            httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Text model answered"}}]}),
        ]
        catalog_lookup = AsyncMock(return_value=[
            "primary-model", "text-embedding-3-large", "rerank-v3", "backup-chat-model",
        ])
        llm = LLMClient(
            api_key="test-key", api_base="https://router.example/v1", model="primary-model",
            max_retries=0, fallback_model_provider=catalog_lookup,
        )

        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient):
            result = await llm.chat_completion([{"role": "user", "content": "hello"}])

        self.assertEqual(result["content"], "Text model answered")
        self.assertEqual(_FakeAsyncClient.seen_models, ["primary-model", "backup-chat-model"])


if __name__ == "__main__":
    unittest.main()
