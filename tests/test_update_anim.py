import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rich.cells import cell_len
from rich.console import Console

from nolthira import updater
from nolthira.ui.update_anim import UpdateView, animation_allowed, total_rows


def _git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, capture_output=True,
                          text=True, check=True).stdout.strip()


class UpdateViewTests(unittest.TestCase):
    def test_every_frame_row_has_constant_width(self):
        names = ["a", "b", "c"]
        view = UpdateView(names, 140)
        view.old_sha = "a1b2c3d"
        for t in (0.0, 0.4, 1.2):
            plain = view.build(t, int(t * 20)).plain.split("\n")
            self.assertEqual(len(plain), total_rows(3))
            self.assertEqual({cell_len(r) for r in plain}, {view.total})
        view.begin(0, 0.5)
        view.complete(0, 1.0, "ok")
        view.set_stat("commits", 3, 1.0)
        view.set_version("a1b2c3d", "38f1c6b", "fix: sesuatu", 1.2)
        view.finish(3.0, "✨ selesai", "restart")
        for t in (1.5, 3.1, 4.5):
            plain = view.build(t, int(t * 20)).plain.split("\n")
            self.assertEqual({cell_len(r) for r in plain}, {view.total})
        self.assertIn("38f1c6b", view.build(4.5, 90).plain)
        self.assertIn("✨ selesai", view.build(4.5, 90).plain)

    def test_animation_disabled_when_not_a_terminal_or_too_small(self):
        self.assertFalse(animation_allowed(Console(file=io.StringIO(), width=140, force_terminal=False), 5))
        small = Console(file=io.StringIO(), width=80, height=40, force_terminal=True)
        self.assertFalse(animation_allowed(small, 5))
        ok = Console(file=io.StringIO(), width=140, height=40, force_terminal=True)
        self.assertTrue(animation_allowed(ok, 5))

    def test_parse_shortstat(self):
        self.assertEqual(updater._parse_shortstat(" 9 files changed, 312 insertions(+), 48 deletions(-)"), (9, 312, 48))
        self.assertEqual(updater._parse_shortstat(" 1 file changed, 2 insertions(+)"), (1, 2, 0))
        self.assertEqual(updater._parse_shortstat(""), (0, 0, 0))


class AnimatedUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_perform_update_animated_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote, home = root / "remote.git", root / ".nolthira"
            engine, seed = home / "engine", root / "seed"
            _git("init", "--bare", str(remote))
            _git("clone", str(remote), str(seed))
            _git("config", "user.email", "ci@example.com", cwd=seed)
            _git("config", "user.name", "CI", cwd=seed)
            (seed / "README.md").write_text("v1\n")
            _git("add", "README.md", cwd=seed)
            _git("commit", "-m", "v1", cwd=seed)
            _git("branch", "-M", "main", cwd=seed)
            _git("push", "-u", "origin", "main", cwd=seed)
            _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=remote)
            home.mkdir(parents=True)
            _git("clone", str(remote), str(engine))
            (seed / "README.md").write_text("v2\nmore\n")
            _git("commit", "-am", "perbarui readme", cwd=seed)
            _git("push", "origin", "main", cwd=seed)
            new_sha = _git("rev-parse", "HEAD", cwd=seed)

            buf = io.StringIO()
            con = Console(file=buf, width=140, height=40, force_terminal=True, color_system="truecolor")
            with patch.object(updater.config, "NOLTHIRA_HOME", home), patch.object(
                updater.config, "CODEBASE_DIR", engine
            ), patch.object(updater, "CACHE_FILE", home / ".cache.json"):
                ok = await updater.perform_update(con)
            self.assertTrue(ok)
            self.assertEqual(_git("rev-parse", "HEAD", cwd=engine), new_sha)
            out = buf.getvalue()
            self.assertIn(new_sha[:7], out)
            self.assertIn("perbarui readme", out)
            self.assertIn("diperbarui", out)


if __name__ == "__main__":
    unittest.main()
