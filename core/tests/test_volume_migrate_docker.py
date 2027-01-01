"""Copying a Docker volume into a directory, against real Docker (Linux hosts only).

Uses ``postgres:17-alpine`` like the other real-Docker tests; the volume is created and removed
by the test itself.
"""

import secrets
import sys
import tempfile
import unittest
from pathlib import Path

from testsupport.docker_env import _run

from installer.docker_cli import SubprocessDocker
from installer.volumemigrate import MigrationError, copy_into

from .test_volume_docker import IMAGE, image_present


@unittest.skipUnless(image_present(), f"docker or {IMAGE} is not available")
@unittest.skipIf(sys.platform == "win32", "bind mounts of Windows paths are not supported")
class CopyIntoTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.addCleanup(self.wipe)  # runs first: the helper writes as root
        self.docker = SubprocessDocker()
        self.volume = f"installer-test-{secrets.token_hex(4)}"
        self.assertEqual(_run("volume", "create", self.volume).returncode, 0)
        self.addCleanup(lambda: _run("volume", "rm", "-f", self.volume))
        script = (
            "mkdir -p /v/base && echo a > /v/PG_VERSION && echo b > /v/base/1 && echo h > /v/.hid"
        )
        result = _run(
            "run", "--rm", "-v", f"{self.volume}:/v", "--entrypoint", "sh", IMAGE, "-c", script
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def wipe(self) -> None:
        _run(
            "run", "--rm", "-v", f"{self.dir}:/d", "--entrypoint", "sh", IMAGE,
            "-c", "rm -rf /d/* /d/.[!.]*",
        )  # fmt: skip

    def test_everything_is_copied_below_the_subdirectory(self) -> None:
        target = self.dir / "data"
        entries = copy_into(self.docker, IMAGE, self.volume, target, subdir="pgdata")
        self.assertEqual(entries, 5)
        self.assertEqual((target / "pgdata" / "PG_VERSION").read_text(), "a\n")
        self.assertEqual((target / "pgdata" / "base" / "1").read_text(), "b\n")
        self.assertEqual((target / "pgdata" / ".hid").read_text(), "h\n")
        self.assertEqual(
            _run("volume", "inspect", self.volume).returncode, 0
        )  # the source volume is still there

    def test_a_lost_and_found_beside_the_subdirectory_is_fine(self) -> None:
        target = self.dir / "mount"
        (target / "lost+found").mkdir(parents=True)
        copy_into(self.docker, IMAGE, self.volume, target, subdir="pgdata")
        self.assertTrue((target / "pgdata" / "PG_VERSION").exists())

    def test_a_non_empty_subdirectory_is_refused(self) -> None:
        target = self.dir / "data"
        (target / "pgdata").mkdir(parents=True)
        (target / "pgdata" / "x").write_text("x")
        with self.assertRaises(MigrationError):
            copy_into(self.docker, IMAGE, self.volume, target, subdir="pgdata")

    def test_a_dangling_link_is_refused(self) -> None:
        target = self.dir / "data"
        target.symlink_to(self.dir / "missing", target_is_directory=True)
        with self.assertRaises(MigrationError) as caught:
            copy_into(self.docker, IMAGE, self.volume, target)
        self.assertIn("does not exist", str(caught.exception))
        self.assertFalse((self.dir / "missing").exists())


if __name__ == "__main__":
    unittest.main()
