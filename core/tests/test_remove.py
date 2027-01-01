"""Removing an application: the guards, the data choice, links, interruption, the menu."""

import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any

from installer.commands.remove import run_remove
from installer.errors import InstallerError
from installer.flows_remove import remove_screen
from installer.removal import RemovalError
from installer.state import load_install_info, load_installs
from installer.ui.base import UiBack

from .test_cli import CliTestCase

POSIX = unittest.skipIf(sys.platform == "win32", "needs a POSIX file system")


class RemoveCase(CliTestCase):
    """An installed application with one bind-mounted data folder, ``uploads``."""

    with_database = False

    def setUp(self) -> None:
        super().setUp()
        self.uploads = self.target / "shared" / "data" / "uploads"
        self.docker.config_handler = lambda project, compose, env: {
            "name": project,
            "services": {
                "app": {
                    "volumes": [
                        {
                            "type": "bind",
                            "source": self.uploads.as_posix(),
                            "target": "/app/uploads",
                        }
                    ]
                }
            },
            "volumes": {},
        }
        self.ui.push(True)
        self.run_install(
            "0.1.0",
            manifest_edits={
                "volumes": [
                    {
                        "name": "uploads",
                        "kind": "bind",
                        "hostPath": "uploads",
                        "mountPath": "/app/uploads",
                    }
                ]
            },
        )
        self.uploads.mkdir(parents=True, exist_ok=True)
        (self.uploads / "photo.jpg").write_bytes(b"jpeg")
        (self.uploads / ".hidden").write_bytes(b"h")
        self.backups = self.target / "backups"
        self.backups.mkdir(exist_ok=True)
        (self.backups / "old.dump").write_bytes(b"dump")
        self.ui.calls.clear()
        self.docker.calls.clear()

    def remove(self, *args: str) -> tuple[int, str, str]:
        return self.run_cli("remove", "investment", *args)

    def registered(self) -> list[str]:
        return [r.name for r in load_installs(self.paths.installs_file)]


class GuardTests(RemoveCase):
    def test_the_data_choice_is_required(self) -> None:
        with self.assertRaises(SystemExit):
            self.remove("--confirm", "investment")
        self.assertEqual(self.registered(), ["investment"])

    def test_both_choices_at_once_are_refused(self) -> None:
        with self.assertRaises(SystemExit):
            self.remove("--keep-data", "--delete-data")

    def test_without_the_typed_name_a_script_needs_a_human(self) -> None:
        code, _, err = self.remove("--keep-data")
        self.assertEqual(code, 4)
        self.assertIn("--confirm investment", err)
        self.assertNotIn("compose_down", self.docker.names())
        self.assertEqual(self.registered(), ["investment"])

    def test_a_wrong_name_removes_nothing(self) -> None:
        code, _, _ = self.remove("--delete-data", "--confirm", "other")
        self.assertNotEqual(code, 0)
        self.assertNotIn("compose_down", self.docker.names())
        self.assertTrue((self.uploads / "photo.jpg").exists())

    def test_an_unknown_application(self) -> None:
        code, _, err = self.run_cli("remove", "ghost", "--keep-data", "--confirm", "ghost")
        self.assertEqual(code, 1)
        self.assertIn("ghost", err)

    def test_a_dry_run_shows_the_plan_and_changes_nothing(self) -> None:
        code, out, _ = self.remove("--delete-data", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("THE DATA IS DELETED", out)
        self.assertIn(str(self.uploads), out)
        self.assertNotIn("compose_down", self.docker.names())
        self.assertTrue((self.uploads / "photo.jpg").exists())
        self.assertEqual(self.registered(), ["investment"])


class KeepDataTests(RemoveCase):
    def test_the_program_goes_and_the_data_stays(self) -> None:
        code, out, _ = self.remove("--keep-data", "--confirm", "investment")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.registered(), [])
        self.assertIsNone(load_install_info(self.target))
        for gone in ("releases", "current"):
            self.assertFalse((self.target / gone).exists(), gone)
        self.assertFalse((self.target / "shared" / ".env.production").exists())
        self.assertTrue((self.uploads / "photo.jpg").exists())
        self.assertTrue((self.backups / "old.dump").exists())
        self.assertIn(("compose_down", ("investment", False)), self.docker.calls)
        self.assertNotIn("rm -rf", " ".join(" ".join(c.command) for c in self.docker.helper_log))

    def test_a_target_left_like_this_is_a_prepared_target_for_the_next_install(self) -> None:
        self.remove("--keep-data", "--confirm", "investment")
        from installer.state import is_effectively_empty

        self.assertTrue(is_effectively_empty(self.target))


class DeleteDataTests(RemoveCase):
    def test_the_contents_are_deleted_by_a_helper_and_the_folder_goes(self) -> None:
        code, out, _ = self.remove("--delete-data", "--confirm", "investment")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.registered(), [])
        self.assertFalse(self.target.exists())
        helper = [c for c in self.docker.helper_log if "rm -rf" in " ".join(c.command)]
        self.assertEqual(len(helper), 1)
        # at the volume's own mount path, never the host path
        self.assertIn("/app/uploads", " ".join(helper[0].command))
        self.assertEqual(helper[0].mounts[0].target, "/app/uploads")

    def test_the_images_are_removed_only_when_asked(self) -> None:
        self.remove("--keep-data", "--confirm", "investment")
        self.assertNotIn("remove_image", self.docker.names())

    def test_the_images_are_removed_when_asked(self) -> None:
        self.remove("--keep-data", "--delete-images", "--confirm", "investment")
        self.assertIn("remove_image", self.docker.names())

    @POSIX
    def test_a_link_and_its_target_folder_stay_only_the_contents_go(self) -> None:
        elsewhere = self.root / "bigdisk" / "uploads"
        elsewhere.mkdir(parents=True)
        (elsewhere / "photo.jpg").write_bytes(b"jpeg")
        for entry in self.uploads.iterdir():
            entry.unlink()
        self.uploads.rmdir()
        os.symlink(elsewhere, self.uploads)
        code, out, _ = self.remove("--delete-data", "--confirm", "investment")
        self.assertEqual(code, 0, out)
        self.assertTrue(self.uploads.is_symlink())
        self.assertTrue(elsewhere.is_dir())
        self.assertEqual(list(elsewhere.iterdir()), [])
        # the link keeps the target folder in place
        self.assertTrue(self.target.exists())
        self.assertIn("left in place", out)

    @POSIX
    def test_the_plan_names_the_real_place_of_a_link(self) -> None:
        elsewhere = self.root / "bigdisk" / "uploads"
        elsewhere.mkdir(parents=True)
        for entry in self.uploads.iterdir():
            entry.unlink()
        self.uploads.rmdir()
        os.symlink(elsewhere, self.uploads)
        _, out, _ = self.remove("--delete-data", "--dry-run")
        self.assertIn(os.path.realpath(elsewhere), out)
        self.assertIn("link", out)

    def test_a_failing_helper_stops_the_removal_and_it_can_be_continued(self) -> None:
        from installer.docker import ExecResult

        self.docker.helper_handler = lambda record: (
            ExecResult(1, b"", b"permission denied")
            if "rm -rf" in " ".join(record.command)
            else None
        )
        code, _, err = self.remove("--delete-data", "--confirm", "investment")
        self.assertNotEqual(code, 0)
        self.assertIn("same command again", err)
        self.assertEqual(self.registered(), ["investment"])
        marker = self.state_dir / "removing" / "investment.json"
        self.assertTrue(marker.exists())
        self.assertTrue(json.loads(marker.read_text())["keepData"] is False)
        # the other choice cannot be made now
        code, _, err = self.remove("--keep-data", "--confirm", "investment")
        self.assertNotEqual(code, 0)
        self.assertIn("same choice", err)
        # the problem is gone: the same command finishes it, the finished steps are not repeated
        self.docker.helper_handler = None
        self.docker.calls.clear()
        code, out, _ = self.remove("--delete-data", "--confirm", "investment")
        self.assertEqual(code, 0, out)
        self.assertNotIn("compose_down", self.docker.names())
        self.assertEqual(self.registered(), [])
        self.assertFalse(marker.exists())
        self.assertFalse(self.target.exists())


class FinalBackupTests(RemoveCase):
    def test_the_backup_is_made_before_anything_is_deleted(self) -> None:
        self.docker.volume_data[str(self.uploads)] = {"photo.jpg": b"jpeg"}
        folder = self.root / "last-words"
        code, out, _ = self.remove(
            "--delete-data", "--final-backup", str(folder), "--confirm", "investment"
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(len(list(folder.glob("uploads-*.tar.gz"))), 1)
        order = self.docker.names()
        self.assertLess(order.index("compose_stop"), order.index("compose_down"))
        tar = next(i for i, n in enumerate(order) if n == "run_helper")
        self.assertLess(tar, order.index("compose_down"))

    def test_a_failed_backup_deletes_nothing_and_starts_the_application_again(self) -> None:
        from installer.docker import ExecResult

        self.docker.helper_handler = lambda record: (
            ExecResult(1, b"", b"tar: boom") if "tar czf" in " ".join(record.command) else None
        )
        folder = self.root / "last-words"
        code, _, err = self.remove(
            "--delete-data", "--final-backup", str(folder), "--confirm", "investment"
        )
        self.assertNotEqual(code, 0)
        self.assertIn("before anything was deleted", err)
        self.assertNotIn("compose_down", self.docker.names())
        self.assertEqual(self.registered(), ["investment"])
        self.assertTrue((self.uploads / "photo.jpg").exists())
        self.assertFalse((self.state_dir / "removing" / "investment.json").exists())
        self.assertIn("compose_up", self.docker.names())


class ModuleTests(RemoveCase):
    """The modules are asked to clean up (the fake database module records the calls)."""

    def setUp(self) -> None:
        super().setUp()
        self.db.calls.clear()

    def with_database_record(self) -> None:
        # the application of this class has no database; give it a record and the section
        from installer.state import InstallInfo, save_install_info

        info = load_install_info(self.target)
        assert info is not None
        save_install_info(
            self.target,
            InstallInfo(
                info.name,
                info.repo,
                info.version,
                info.installed_at,
                info.previous_versions,
                info.migrations,
                {"database": {"name": "investment"}},
                info.port,
            ),
        )

    def test_the_last_dump_is_taken_when_the_data_is_kept(self) -> None:
        manifest = self.target / "releases" / "0.1.0" / "deploy.json"
        data: dict[str, Any] = json.loads(manifest.read_text())
        data["database"] = {"required": True, "urlEnv": "DATABASE_URL"}
        manifest.write_text(json.dumps(data))
        self.with_database_record()
        self.ui.push(*[])
        result = run_remove(self.ctx_with_channel(), self.target, keep_data=True)
        self.assertIn("deprovision:keep=True", self.db.calls)
        self.assertTrue(result.plan.keep_data)
        self.assertTrue(any(self.backups.glob("investment-0.1.0-*.dump")))

    def ctx_with_channel(self) -> Any:
        from installer.channel import Decision, HeadlessChannel, Policy

        self.ctx.channel = HeadlessChannel(Policy(typed={Decision.APP_REMOVE: "investment"}))
        return self.ctx


class MenuTests(RemoveCase):
    def test_keep_the_data(self) -> None:
        self.ui.push("keep", False, "investment")  # data choice, images?, typed name
        self.call(remove_screen)
        self.assertEqual(self.registered(), [])
        self.assertTrue((self.uploads / "photo.jpg").exists())
        self.assertIn("is removed", self.messages())

    def test_delete_the_data_with_a_final_backup(self) -> None:
        folder = self.root / "final"
        self.ui.push("delete", True, str(folder), False, "investment")
        self.call(remove_screen)
        self.assertEqual(self.registered(), [])
        self.assertTrue(folder.is_dir())
        self.assertFalse(self.target.exists())

    def test_a_wrong_name_leaves_everything(self) -> None:
        self.ui.push("delete", False, False, "nope")
        self.call(remove_screen)
        self.assertEqual(self.registered(), ["investment"])
        self.assertTrue((self.uploads / "photo.jpg").exists())
        self.assertNotIn("compose_down", self.docker.names())

    def test_back_out_of_the_choice(self) -> None:
        self.ui.push(UiBack)
        self.call(remove_screen)
        self.assertEqual(self.registered(), ["investment"])


class EmptyFolderTests(unittest.TestCase):
    @POSIX
    def test_links_are_never_deleted_nor_followed(self) -> None:
        import tempfile

        from installer.removal import _empty_folder

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_text("keep")
            data = root / "data"
            (data / "real" / "deeper").mkdir(parents=True)
            (data / "real" / "deeper" / "f").write_text("f")
            (data / "plain.txt").write_text("p")
            os.symlink(outside, data / "link")
            os.symlink(outside, data / "real" / "inner-link")
            self.assertEqual(_empty_folder(data), [])
            self.assertTrue((data / "link").is_symlink())
            self.assertTrue((data / "real" / "inner-link").is_symlink())
            self.assertFalse((data / "plain.txt").exists())
            self.assertFalse((data / "real" / "deeper").exists())
            self.assertEqual((outside / "keep.txt").read_text(), "keep")


class ErrorTypeTests(unittest.TestCase):
    def test_removal_errors_are_installer_errors(self) -> None:
        self.assertTrue(issubclass(RemovalError, InstallerError))


if __name__ == "__main__":
    unittest.main()
