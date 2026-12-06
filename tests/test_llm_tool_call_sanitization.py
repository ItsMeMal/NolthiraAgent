import json
import unittest

from nolthira.core.llm import normalize_tool_calls, sanitize_messages


class ToolCallSanitizationTests(unittest.TestCase):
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
