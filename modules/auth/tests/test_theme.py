"""Reading the files of a look from a folder."""

import base64
import os
import tempfile
import unittest
from pathlib import Path

from installer.modulecontract import ModuleError
from installer_auth import theme


class ThemeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_the_files_are_read_with_their_relative_names(self) -> None:
        (self.dir / "style.css").write_text("a {}")
        (self.dir / "img").mkdir()
        (self.dir / "img" / "logo.png").write_bytes(b"\x89PNG....")
        (self.dir / ".git").mkdir()
        (self.dir / ".git" / "config").write_text("no")
        (self.dir / ".DS_Store").write_bytes(b"no")
        files = theme.read_theme(self.dir)
        self.assertEqual(sorted(files), ["img/logo.png", "style.css"])
        self.assertEqual(base64.b64decode(files["style.css"]), b"a {}")

    def test_the_mistakes_are_named(self) -> None:
        with self.assertRaises(ModuleError) as caught:
            theme.read_theme(self.dir / "none")
        self.assertIn("not a folder", str(caught.exception))
        with self.assertRaises(ModuleError) as caught:
            theme.read_theme(self.dir)
        self.assertIn("no style.css", str(caught.exception))
        (self.dir / "style.css").write_text("a {}")
        (self.dir / "big.png").write_bytes(b"0" * (theme.MAX_FILE_BYTES + 1))
        with self.assertRaises(ModuleError) as caught:
            theme.read_theme(self.dir)
        self.assertIn("big.png", str(caught.exception))
        (self.dir / "big.png").unlink()
        for i in range(theme.MAX_FILES):
            (self.dir / f"f{i}.css").write_text("a {}")
        with self.assertRaises(ModuleError) as caught:
            theme.read_theme(self.dir)
        self.assertIn("At most", str(caught.exception))

    def test_the_total_is_limited(self) -> None:
        (self.dir / "style.css").write_text("a {}")
        for i in range(5):
            (self.dir / f"p{i}.png").write_bytes(b"0" * (theme.MAX_FILE_BYTES - 1))
        with self.assertRaises(ModuleError) as caught:
            theme.read_theme(self.dir)
        self.assertIn("together", str(caught.exception))

    @unittest.skipUnless(os.name == "posix", "links are a Linux matter")
    def test_a_link_is_refused(self) -> None:
        (self.dir / "style.css").write_text("a {}")
        (self.dir / "secret.css").symlink_to("/etc/passwd")
        with self.assertRaises(ModuleError) as caught:
            theme.read_theme(self.dir)
        self.assertIn("link", str(caught.exception))
