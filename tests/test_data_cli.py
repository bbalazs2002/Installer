"""The backup commands through the command line: same operations as the menu, no dialogs.

A script gets the menu's safety checks: whatever it did not confirm explicitly is refused
with exit code 4 *before* anything is changed.
"""

import json
import os
import unittest
from pathlib import Path

from installer.commands.backups import run_backup, run_list
from installer.flows_data import backup_menu
from installer.ui.base import UiBack

from .test_cli import CliTestCase
from .test_volume_flow import SOURCE, named_mount

OLD = "uploads-0.0.1-20200101T000000Z.tar.gz"


class DataCliCase(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.docker.config_handler = lambda project, compose, env: {
            "services": {"app": {"volumes": [named_mount()]}},
            "volumes": {"uploads": {"name": SOURCE}},
        }
        self.ui.push(True)
        self.run_install(
            "0.1.0", manifest_edits={"volumes": [{"name": "uploads", "mountPath": "/app/uploads"}]}
        )
        self.ui.calls.clear()
        self.backups = self.target / "backups"
        self.docker.volume_data[SOURCE] = {"a": b"before"}

    def archives(self) -> list[Path]:
        return sorted(self.backups.glob("*.tar.gz"))


class BackupCommandTests(DataCliCase):
    def test_without_a_choice_about_stopping_it_needs_a_human(self) -> None:
        code, _, err = self.run_cli("backup", "investment")
        self.assertEqual(code, 4)
        self.assertIn("--stop-app", err)
        self.assertEqual(self.archives(), [])
        self.assertNotIn("compose_stop", self.docker.names())

    def test_live_copies_the_running_application(self) -> None:
        self.docker.calls.clear()
        code, out, _ = self.run_cli("backup", "investment", "--live")
        self.assertEqual(code, 0)
        (archive,) = self.archives()
        self.assertEqual(out.strip(), str(archive))
        self.assertNotIn("compose_stop", self.docker.names())

    def test_stop_app_stops_and_starts_it_again(self) -> None:
        self.docker.calls.clear()
        code, _, _ = self.run_cli("backup", "investment", "--stop-app", "--json")
        self.assertEqual(code, 0)
        order = self.docker.names()
        self.assertLess(order.index("compose_stop"), order.index("compose_up"))

    def test_json_output(self) -> None:
        code, out, _ = self.run_cli("backup", "investment", "--live", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(len(data["files"]), 1)
        self.assertIsNone(data["problem"])

    def test_an_unknown_application_is_an_error(self) -> None:
        code, _, err = self.run_cli("backup", "nope", "--live")
        self.assertEqual(code, 1)
        self.assertIn("nope", err)

    def test_no_dialog_is_ever_shown(self) -> None:
        self.run_cli("backup", "investment", "--live")
        self.run_cli("backup", "investment")
        self.assertEqual(self.ui.calls, [])


class ListCommandTests(DataCliCase):
    def test_an_empty_list(self) -> None:
        code, out, _ = self.run_cli("backups", "investment")
        self.assertEqual(code, 0)
        self.assertIn("There is no backup", out)

    def test_the_sets_as_json(self) -> None:
        self.run_cli("backup", "investment", "--live")
        code, out, _ = self.run_cli("backups", "investment", "--json")
        self.assertEqual(code, 0)
        (backup_set,) = json.loads(out)["sets"]
        self.assertEqual(backup_set["version"], "0.1.0")
        self.assertEqual(backup_set["parts"][0]["series"], "volume:uploads")


class RestoreCommandTests(DataCliCase):
    def setUp(self) -> None:
        super().setUp()
        self.run_cli("backup", "investment", "--live")
        self.docker.volume_data[SOURCE] = {"a": b"after", "extra": b"x"}
        self.docker.calls.clear()

    def test_without_the_confirmation_nothing_changes(self) -> None:
        code, _, err = self.run_cli("restore", "investment", "latest")
        self.assertEqual(code, 4)
        self.assertIn("--confirm-app investment", err)
        self.assertEqual(self.docker.volume_data[SOURCE], {"a": b"after", "extra": b"x"})
        self.assertNotIn("compose_stop", self.docker.names())

    def test_a_wrong_confirmation_changes_nothing(self) -> None:
        code, _, _ = self.run_cli("restore", "investment", "latest", "--confirm-app", "other")
        self.assertEqual(code, 4)
        self.assertEqual(self.docker.volume_data[SOURCE], {"a": b"after", "extra": b"x"})

    def test_the_confirmed_restore_replaces_the_contents(self) -> None:
        code, out, _ = self.run_cli(
            "restore", "investment", "latest", "--volume", "uploads", "--confirm-app", "investment"
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(self.docker.volume_data[SOURCE], {"a": b"before"})
        self.assertIn("volume:uploads", out)
        self.assertEqual(len(list(self.backups.glob("uploads-pre-restore-*.tar.gz"))), 1)

    def test_a_part_the_set_does_not_have_is_refused(self) -> None:
        code, _, err = self.run_cli("restore", "investment", "latest", "--db")
        self.assertEqual(code, 1)
        self.assertIn("no database dump", err)

    def test_an_unknown_set_is_refused(self) -> None:
        code, _, err = self.run_cli("restore", "investment", "19990101T000000Z")
        self.assertEqual(code, 1)
        self.assertIn("19990101T000000Z", err)


class CleanupCommandTests(DataCliCase):
    def setUp(self) -> None:
        super().setUp()
        self.run_cli("backup", "investment", "--live")
        old = self.backups / OLD
        old.write_bytes(b"x")
        os.utime(old, (1_500_000_000,) * 2)

    def test_without_delete_it_only_lists(self) -> None:
        code, out, _ = self.run_cli("cleanup", "investment")
        self.assertEqual(code, 0)
        self.assertIn(OLD, out)
        self.assertTrue((self.backups / OLD).exists())

    def test_delete_removes_the_old_ones_and_keeps_the_newest(self) -> None:
        code, out, _ = self.run_cli("cleanup", "investment", "--delete")
        self.assertEqual(code, 0)
        self.assertIn("Deleted 1", out)
        self.assertFalse((self.backups / OLD).exists())
        self.assertEqual(len(self.archives()), 1)

    def test_only_the_newest_is_never_deleted(self) -> None:
        (newest,) = [p for p in self.archives() if p.name != OLD]
        os.utime(newest, (1_500_000_000,) * 2)
        (self.backups / OLD).unlink()
        code, out, _ = self.run_cli("cleanup", "investment", "--delete")
        self.assertEqual(code, 0)
        self.assertIn("Deleted 0", out)
        self.assertTrue(newest.exists())


class SameOperationsTests(DataCliCase):
    def test_the_menu_and_the_command_make_the_same_backup(self) -> None:
        from datetime import datetime, timezone

        # the menu: "Back up now", "do not stop the application", then Esc out of the menu
        self.ctx.clock = lambda: datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.ui.push("backup", False, UiBack)
        backup_menu(self.ctx)
        code, _, _ = self.run_cli("backup", "investment", "--live")
        self.assertEqual(code, 0)
        menu_made, cli_made = sorted(self.archives(), key=lambda p: p.name, reverse=True)
        self.assertEqual(menu_made.name, "uploads-0.1.0-20300101T000000Z.tar.gz")
        self.assertTrue(cli_made.name.startswith("uploads-0.1.0-"))
        self.assertEqual(menu_made.read_bytes(), cli_made.read_bytes())

    def test_the_command_function_is_what_both_call(self) -> None:
        made = run_backup(self.ctx, self.target, stop_app=False)
        self.assertIsNone(made.dump)
        self.assertEqual([p.name for p in made.archives], [p.name for p in self.archives()])
        self.assertEqual(len(run_list(self.ctx, self.target).sets), 1)


if __name__ == "__main__":
    unittest.main()
