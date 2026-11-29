import tempfile
import unittest
from pathlib import Path

from nolthira.tools.filesystem import get_filesystem_tools


class FilesystemWorkspaceBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name) / "workspace"
        self.workspace.mkdir()
        self.outside = Path(self.temp.name) / "outside"
        self.outside.mkdir()
        (self.workspace / "visible.txt").write_text("visible marker", encoding="utf-8")
        (self.workspace / ".env.local").write_text("PRIVATE_MARKER=do-not-leak", encoding="utf-8")
        (self.outside / "outside.txt").write_text("outside marker", encoding="utf-8")
        self.tools = {tool.name: tool for tool in get_filesystem_tools(self.workspace)}

    def tearDown(self):
        self.temp.cleanup()

    def call(self, name, **kwargs):
        return self.tools[name].handler(**kwargs)

    def test_list_dir_rejects_paths_outside_workspace(self):
        result = self.call("list_dir", path=str(self.outside))
        self.assertIn("outside the workspace", result.lower())
        self.assertNotIn("outside.txt", result)

    def test_search_files_rejects_paths_outside_workspace(self):
        result = self.call("search_files", query="outside marker", path=str(self.outside))
        self.assertIn("outside the workspace", result.lower())
        self.assertNotIn("outside.txt", result)

    def test_search_files_never_returns_secret_file_contents(self):
        result = self.call("search_files", query="PRIVATE_MARKER")
        self.assertNotIn("PRIVATE_MARKER=", result)
        self.assertNotIn(".env.local:", result)

    def test_list_dir_does_not_list_secret_files(self):
        result = self.call("list_dir", path=".")
        self.assertIn("visible.txt", result)
        self.assertNotIn(".env.local", result)


if __name__ == "__main__":
    unittest.main()
