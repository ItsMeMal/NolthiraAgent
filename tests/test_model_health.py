import unittest

import httpx

from nolthira.providers.manager import (
    _inspect_provider_model_status,
    _is_transient_cached_down,
    _probe_model_health,
)


class ModelHealthMetadataTests(unittest.TestCase):
    def test_nested_provider_health_reports_active_when_any_upstream_is_active(self):
        status, reason = _inspect_provider_model_status({
            "id": "example/model",
            "providers": [
                {"name": "provider-a", "model_health": {"status": "down"}},
                {"name": "provider-b", "model_health": {"status": "healthy", "reason": "ready"}},
            ],
        })
        self.assertEqual(status, "active")
        self.assertIn("provider-b", reason)

    def test_nested_provider_health_reports_down_only_when_all_are_down(self):
        status, _ = _inspect_provider_model_status({
            "id": "example/model",
            "providers": [
                {"name": "provider-a", "model_health": {"status": "down"}},
                {"name": "provider-b", "model_health": {"status": "offline"}},
            ],
        })
        self.assertEqual(status, "down")

    def test_unknown_nested_health_stays_unchecked(self):
        status, _ = _inspect_provider_model_status({
            "id": "example/model",
            "providers": [{"name": "provider-a", "model_health": {"status": "degraded"}}],
        })
        self.assertIsNone(status)

    def test_legacy_transient_down_cache_entries_are_ignored(self):
        self.assertTrue(_is_transient_cached_down("HTTP 503"))
        self.assertTrue(_is_transient_cached_down("Connection failed: TimeoutException"))
        self.assertFalse(_is_transient_cached_down("Model status: disabled"))


class ModelHealthProbeTests(unittest.IsolatedAsyncioTestCase):
    async def _probe_for_response(self, response: httpx.Response):
        async def handler(request: httpx.Request) -> httpx.Response:
            return response

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await _probe_model_health(
                client,
                "https://router.example/v1",
                "test-key",
                "example/model",
            )

    async def test_temporary_server_error_does_not_mark_model_down(self):
        status, reason = await self._probe_for_response(
            httpx.Response(503, json={"error": {"message": "temporarily unavailable"}})
        )
        self.assertEqual(status, "unchecked")
        self.assertIn("temporary", reason)

    async def test_network_timeout_does_not_mark_model_down(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            status, _ = await _probe_model_health(
                client, "https://router.example/v1", "test-key", "example/model"
            )
        self.assertEqual(status, "unchecked")

    async def test_explicit_model_unavailable_response_marks_down(self):
        status, _ = await self._probe_for_response(
            httpx.Response(400, json={"error": {"message": "model not found"}})
        )
        self.assertEqual(status, "down")

    async def test_unsupported_probe_parameter_does_not_mark_model_down(self):
        status, reason = await self._probe_for_response(
            httpx.Response(400, json={"error": {"message": "unsupported parameter max_tokens"}})
        )
        self.assertEqual(status, "active")
        self.assertIn("Endpoint OK", reason)


if __name__ == "__main__":
    unittest.main()
