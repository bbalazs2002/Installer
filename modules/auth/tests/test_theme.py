"""Reading the files of a look from the archive of a release."""

import base64
import io
import os
import tarfile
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

    def archive(self, entries: list[tuple[str, bytes | str]], name: str = "t.tar.gz") -> Path:
        """``entries``: (name, content) for a file; a content of ``"dir"`` makes a folder."""
        path = self.dir / name
        with tarfile.open(path, "w:gz") as tar:
            for entry, content in entries:
                info = tarfile.TarInfo(entry)
                if content == "dir":
                    info.type = tarfile.DIRTYPE
                    tar.addfile(info)
                elif isinstance(content, str):  # a link target
                    info.type = tarfile.SYMTYPE
                    info.linkname = content
                    tar.addfile(info)
                else:
                    info.size = len(content)
                    tar.addfile(info, io.BytesIO(content))
        return path

    def refused(self, path: Path) -> str:
        with self.assertRaises(ModuleError) as caught:
            theme.read_theme(path)
        return str(caught.exception)

    def test_the_files_are_read_with_their_relative_names(self) -> None:
        path = self.archive(
            [
                (".", "dir"),
                ("./style.css", b"a {}"),
                ("./img", "dir"),
                ("./img/logo.png", b"\x89PNG...."),
                ("./.git/config", b"no"),
                ("./.DS_Store", b"no"),
            ]
        )
        files = theme.read_theme(path)
        self.assertEqual(sorted(files), ["img/logo.png", "style.css"])
        self.assertEqual(base64.b64decode(files["style.css"]), b"a {}")

    def test_it_must_be_an_archive_with_a_style_sheet(self) -> None:
        plain = self.dir / "plain.tar.gz"
        plain.write_bytes(b"not an archive")
        self.assertIn("not a readable", self.refused(plain))
        self.assertIn("not a readable", self.refused(self.dir / "missing.tar.gz"))
        self.assertIn("no style.css", self.refused(self.archive([("logo.svg", b"<svg/>")])))

    def test_paths_that_leave_the_folder_are_refused(self) -> None:
        for bad in ("/etc/passwd", "../x.css", "a/../../x.css", "a\\b.css"):
            with self.subTest(name=bad):
                self.assertIn(
                    "not allowed", self.refused(self.archive([("style.css", b"a"), (bad, b"x")]))
                )

    def test_links_and_special_files_are_refused(self) -> None:
        path = self.archive([("style.css", b"a"), ("secret.css", "/etc/passwd")])
        self.assertIn("link", self.refused(path))
        hard = self.dir / "hard.tar.gz"
        with tarfile.open(hard, "w:gz") as tar:
            info = tarfile.TarInfo("h.css")
            info.type = tarfile.LNKTYPE
            info.linkname = "style.css"
            tar.addfile(info)
        self.assertIn("link", self.refused(hard))

    def test_the_sizes_are_limited(self) -> None:
        big = self.archive([("style.css", b"a"), ("big.png", b"0" * (theme.MAX_FILE_BYTES + 1))])
        self.assertIn("big.png", self.refused(big))
        many = self.archive(
            [("style.css", b"a"), *((f"f{i}.css", b"a") for i in range(theme.MAX_FILES))]
        )
        self.assertIn("At most", self.refused(many))
        total = self.archive(
            [
                ("style.css", b"a"),
                *((f"p{i}.png", b"0" * (theme.MAX_FILE_BYTES - 1)) for i in range(5)),
            ]
        )
        self.assertIn("together", self.refused(total))
        members = self.archive([("style.css", b"a"), *((f"d{i}", "dir") for i in range(300))])
        self.assertIn("entries", self.refused(members))

    def test_nothing_is_extracted(self) -> None:
        before = set(os.listdir(self.dir))
        theme.read_theme(self.archive([("style.css", b"a")]))
        self.assertEqual(set(os.listdir(self.dir)) - before, {"t.tar.gz"})
