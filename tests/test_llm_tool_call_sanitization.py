import json
import unittest
from unittest.mock import patch

from nolthira.core.llm import LLMClient, normalize_tool_calls, sanitize_messages


class ToolCallSanitizationTests(unittest.IsolatedAsyncioTestCase):
    def test_keeps_valid_calls_and_canonicalizes_arguments(self):
        messages = [{
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call-valid",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": '{ "path": "/tmp/a", "content": "ok" }',
                },
            }],
        }]

        result = sanitize_messages(messages)

        self.assertEqual(len(result), 1)
        self.assertEqual(
            json.loads(result[0]["tool_calls"][0]["function"]["arguments"]),
            {"path": "/tmp/a", "content": "ok"},
        )
        self.assertEqual(result[0]["content"], "[calling tools]")

    def test_drops_invalid_json_and_non_object_arguments(self):
        messages = [{
            "role": "assistant",
            "content": "[calling tools]",
            "tool_calls": [
                {
                    "id": "call-bad-json",
                    "type": "function",
                    "function": {"name": "write_file", "arguments": '{"path":'},
                },
                {
                    "id": "call-array",
                    "type": "function",
                    "function": {"name": "write_file", "arguments": '["not", "an", "object"]'},
                },
            ],
        }]

        result = sanitize_messages(messages)

        self.assertEqual(len(result), 1)
        self.assertNotIn("tool_calls", result[0])
        self.assertIn("malformed tool call", result[0]["content"].lower())

    def test_rejects_non_standard_json_nan_values(self):
        calls, rejected = normalize_tool_calls([{
            "id": "call-nan",
            "type": "function",
            "function": {"name": "fake_tool", "arguments": '{"value": NaN}'},
        }])
        self.assertEqual(calls, [])
        self.assertEqual(rejected, 1)

    def test_rejects_non_string_ids_and_function_names(self):
        calls, rejected = normalize_tool_calls([
            {
                "id": 123,
                "type": "function",
                "function": {"name": "fake_tool", "arguments": "{}"},
            },
            {
                "id": "call-no-name",
                "type": "function",
                "function": {"name": "", "arguments": "{}"},
            },
        ])
        self.assertEqual(calls, [])
        self.assertEqual(rejected, 2)

    def test_sanitize_messages_preserves_gemini_thought_signature(self):
        signature = "opaque-gemini-signature-DO-NOT-ALTER"
        message = {
            "role": "assistant",
            "content": "[calling tools]",
            "tool_calls": [{
                "id": "call-gemini",
                "type": "function",
                "extra_content": {"google": {"thought_signature": signature}},
                "function": {"name": "list_dir", "arguments": '{"path":"."}'},
            }],
        }

        sanitized = sanitize_messages([message])

        self.assertEqual(
            sanitized[0]["tool_calls"][0]["extra_content"]["google"]["thought_signature"],
            signature,
        )
        normalized, rejected = normalize_tool_calls(sanitized[0]["tool_calls"])
        self.assertEqual(rejected, 0)
        self.assertEqual(
            normalized[0]["extra_content"]["google"]["thought_signature"],
            signature,
        )

    async def test_streaming_tool_call_keeps_gemini_signature_from_sse_delta(self):
        signature = "opaque-gemini-signature-from-stream"
        chunks = [
            {
                "choices": [{
                    "delta": {
                        "tool_calls": [{
                            "index": 0,
                            "id": "call-gemini-stream",
                            "type": "function",
                            "extra_content": {"google": {"thought_signature": signature}},
                            "function": {"name": "list_dir", "arguments": '{"path":'},
                        }]
                    }
                }]
            },
            {
                "choices": [{
                    "delta": {
                        "tool_calls": [{
                            "index": 0,
                            "function": {"arguments": '"."}'},
                        }]
                    }
                }]
            },
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        ]
        lines = ["data: " + json.dumps(chunk) for chunk in chunks] + ["data: [DONE]"]

        class FakeStreamResponse:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def aiter_lines(self):
                for line in lines:
                    yield line

        class FakeAsyncClient:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            def stream(self, *_args, **_kwargs):
                return FakeStreamResponse()

        client = LLMClient(api_key="test", api_base="https://example.invalid/v1", model="gemini-3.8-flash")
        with patch("nolthira.core.llm.httpx.AsyncClient", FakeAsyncClient):
            response = await client._stream_completion(
                "https://example.invalid/v1/chat/completions",
                {},
                [{"role": "user", "content": "List this directory."}],
                None,
                "auto",
                lambda _token: None,
            )

        sanitized = sanitize_messages([response])
        tool_call = sanitized[0]["tool_calls"][0]
        self.assertEqual(tool_call["function"]["name"], "list_dir")
        self.assertEqual(json.loads(tool_call["function"]["arguments"]), {"path": "."})
        self.assertEqual(tool_call["extra_content"]["google"]["thought_signature"], signature)

    def test_normalizes_dictionary_arguments_from_compatible_providers(self):
        calls, rejected = normalize_tool_calls([{
            "id": "call-dict",
            "function": {"name": "fake_tool", "arguments": {"value": "ok"}},
        }])
        self.assertEqual(rejected, 0)
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"value": "ok"})
        self.assertEqual(calls[0]["type"], "function")


if __name__ == "__main__":
    unittest.main()
