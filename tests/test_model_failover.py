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

    async def test_fallback_starts_after_primary_retry_budget_is_exhausted(self):
        _FakeAsyncClient.responses = [
            httpx.Response(503, json={"error": {"message": "primary unavailable"}}),
            httpx.Response(503, json={"error": {"message": "primary still unavailable"}}),
            httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Fallback answered"}}]}),
        ]
        notices = []
        llm = LLMClient(
            api_key="test-key",
            api_base="https://router.example/v1",
            model="primary-model",
            max_retries=1,
            fallback_models=["backup-model"],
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
        self.assertTrue(any("switching to fallback backup-model" in item for item in notices))
        self.assertEqual(llm.model, "primary-model")

    async def test_fallback_chain_exhaustion_reports_all_attempted_models(self):
        _FakeAsyncClient.responses = [
            httpx.Response(503, json={"error": {"message": "primary unavailable"}}),
            httpx.Response(503, json={"error": {"message": "backup unavailable"}}),
        ]
        llm = LLMClient(
            api_key="test-key",
            api_base="https://router.example/v1",
            model="primary-model",
            max_retries=0,
            fallback_models=["backup-model"],
        )

        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient):
            with self.assertRaisesRegex(RuntimeError, "primary-model -> backup-model"):
                await llm.chat_completion([{"role": "user", "content": "hello"}])


if __name__ == "__main__":
    unittest.main()
