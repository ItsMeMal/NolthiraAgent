import unittest
from unittest.mock import patch

import httpx

from nolthira.core.llm import LLMClient


class _FakeAsyncClient:
    responses = []
    seen_authorization = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        type(self).seen_authorization.append((headers or {}).get("Authorization"))
        return type(self).responses.pop(0)


class LLMAuthenticationRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _FakeAsyncClient.responses = []
        _FakeAsyncClient.seen_authorization = []

    async def test_http_401_forces_one_oauth_refresh_and_retries_request(self):
        _FakeAsyncClient.responses = [
            httpx.Response(401, json={"error": {"message": "Access token expired"}}),
            httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Recovered"}}]}),
        ]
        calls = []

        async def token_provider(force_refresh=False, rejected_token=""):
            calls.append((force_refresh, rejected_token))
            return "access-old" if not force_refresh else "access-new"

        llm = LLMClient(
            api_key="",
            api_base="https://router.example/v1",
            model="test-model",
            token_provider=token_provider,
        )
        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient):
            result = await llm.chat_completion([{"role": "user", "content": "hello"}])

        self.assertEqual(result["content"], "Recovered")
        self.assertEqual(
            _FakeAsyncClient.seen_authorization,
            ["Bearer access-old", "Bearer access-new"],
        )
        self.assertEqual(calls, [(False, ""), (True, "access-old")])

    async def test_http_401_without_refreshable_provider_fails_cleanly(self):
        _FakeAsyncClient.responses = [
            httpx.Response(401, json={"error": {"message": "Invalid API key"}}),
        ]
        llm = LLMClient(
            api_key="bad-key",
            api_base="https://router.example/v1",
            model="test-model",
        )
        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient):
            with self.assertRaises(RuntimeError) as raised:
                await llm.chat_completion([{"role": "user", "content": "hello"}])
        self.assertIn("API Error (401)", str(raised.exception))

    async def test_http_401_refresh_failure_is_not_retried_forever(self):
        _FakeAsyncClient.responses = [
            httpx.Response(401, json={"error": {"message": "Access token expired"}}),
        ]
        calls = []

        async def token_provider(force_refresh=False, rejected_token=""):
            calls.append(force_refresh)
            if force_refresh:
                raise RuntimeError("Refresh token expired or revoked. (HTTP 401)")
            return "access-old"

        llm = LLMClient(
            api_key="",
            api_base="https://router.example/v1",
            model="test-model",
            token_provider=token_provider,
        )
        with patch("nolthira.core.llm.httpx.AsyncClient", _FakeAsyncClient):
            with self.assertRaisesRegex(RuntimeError, "Refresh token expired or revoked"):
                await llm.chat_completion([{"role": "user", "content": "hello"}])

        self.assertEqual(calls, [False, True])


if __name__ == "__main__":
    unittest.main()
