import unittest

from nolthira.core.tool_protocol import parse_legacy_xml_tool_calls


class LegacyToolProtocolTests(unittest.TestCase):
    def setUp(self):
        self.schemas = [{
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer"},
                        "line_count": {"type": "integer"},
                    },
                    "required": ["path"],
                },
            },
        }]

    def test_screenshot_style_read_file_invocation_maps_aliases_and_integer_args(self):
        content = (
            "read_file\n</invoke>\n"
            "<readfile>"
            "<argkey>path</argkey><argvalue>/tmp/kinetika/lib/main.dart</argvalue>"
            "<argkey>startline</argkey><argvalue>1</argvalue>"
            "<argkey>linecount</argkey><argvalue>60</argvalue>"
            "</readfile>"
        )

        parsed = parse_legacy_xml_tool_calls(content, self.schemas)

        self.assertIsNotNone(parsed)
        cleaned, calls = parsed
        self.assertEqual(cleaned, "")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["function"]["name"], "read_file")
        self.assertEqual(
            calls[0]["function"]["arguments"],
            '{"path": "/tmp/kinetika/lib/main.dart", "start_line": 1, "line_count": 60}',
        )

    def test_unregistered_tool_text_is_not_dispatched(self):
        content = "delete_everything\n</invoke>\n<delete_everything><argkey>path</argkey><argvalue>/</argvalue></delete_everything>"
        self.assertIsNone(parse_legacy_xml_tool_calls(content, self.schemas))


if __name__ == "__main__":
    unittest.main()
