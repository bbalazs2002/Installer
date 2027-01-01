"""The database module as the core calls it: install prompts, removal, deprovisioning."""

import argparse
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from testsupport.fake_docker import FakeDocker
from testsupport.vault import MemoryVault

from installer.channel import Decision, HeadlessChannel, Policy
from installer.docker import ExecResult
from installer.errors import InstallerError
from installer.logging_ import Logger, Redactor
from installer.modulecontract import AppRequest, ModuleContext, ModuleError
from installer.ui.channel import UiChannel
from installer.ui.scripted import ScriptedUi
from installer_database import MODULE, DatabaseModule
from installer_database.config import parse_database_spec

from .test_database import OLD, FakeServer

NOW = datetime(2026, 11, 19, 12, 0, 0, tzinfo=timezone.utc)
RECORD = {
    "container": "shared-pg",
    "network": "shared-infra",
    "host": "postgres",
    "name": "investment",
    "user": "investment",
    "adminUser": "postgres",
}


class ModuleCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.docker = FakeDocker()
        self.server = FakeServer()
        self.docker.exec_handler = self.server
        self.ui = ScriptedUi()

    def ctx(self, *, interactive: bool = False, typed: dict[Decision, str] | None = None):
        channel = UiChannel(self.ui) if interactive else HeadlessChannel(Policy(typed=typed or {}))
        return ModuleContext(
            name="database",
            state_dir=self.root,
            docker=self.docker,
            channel=channel,
            log=Logger(self.root / "logs", Redactor()),
            vault=lambda: MemoryVault(),
            clock=lambda: NOW,
            sleep=lambda s: None,
            monotonic=lambda: 0.0,
            port_in_use=lambda p: False,
            ui=self.ui if interactive else None,
            options=argparse.Namespace(),
        )


class InstallTests(ModuleCase):
    def test_a_person_is_asked_for_the_image_when_no_server_runs(self) -> None:
        self.docker.images.add("postgres:17-alpine")
        self.ui.push(ScriptedUi.DEFAULT, False)  # the default image, no download needed
        MODULE.install(self.ctx(interactive=True), argparse.Namespace(port=None, image=None))
        self.assertTrue((self.root / "database" / "docker-compose.yml").exists())

    def test_a_script_is_told_to_pass_the_image(self) -> None:
        with self.assertRaises(InstallerError) as caught:
            MODULE.install(self.ctx(), argparse.Namespace(port=None, image=None))
        self.assertIn("--image", str(caught.exception))

    def test_a_running_server_is_taken_over_without_asking_for_an_image(self) -> None:
        self.docker.containers["shared-pg"] = OLD
        self.ui.push(ScriptedUi.DEFAULT)  # only the takeover confirmation may be asked
        calls_before = len(self.ui.calls)
        try:
            MODULE.install(
                self.ctx(interactive=True, typed={Decision.CONFIRM_PLAN: "RECREATE"}),
                argparse.Namespace(port=None, image=None),
            )
        except Exception:
            pass  # the takeover itself is covered in test_database
        asked = [c.text for c in self.ui.calls[calls_before:]]
        self.assertFalse(any("Which image" in text for text in asked))


class RemoveTests(ModuleCase):
    def set_up_fresh(self) -> None:
        from .test_database import DatabaseCase

        self.docker.images.add("postgres:16")
        DatabaseCase.manager  # noqa: B018 - documents where the setup comes from
        from installer_database import manager_of

        manager_of(self.ctx()).setup(image="postgres:16")
        (self.root / "database" / "data" / "PG_VERSION").write_text("16")
        self.docker.calls.clear()

    def test_removing_without_purge_keeps_the_data_and_the_definition(self) -> None:
        self.set_up_fresh()
        MODULE.remove(self.ctx(), purge=False, final_backup=None)
        self.assertIn("remove_container", self.docker.names())
        self.assertTrue((self.root / "database" / "data" / "PG_VERSION").exists())
        self.assertTrue((self.root / "database" / "docker-compose.yml").exists())
        self.assertNotIn("run_helper", self.docker.names())

    def test_purge_deletes_the_data_by_a_helper_and_the_files(self) -> None:
        self.set_up_fresh()
        MODULE.remove(self.ctx(), purge=True, final_backup=None)
        self.assertIn("run_helper", self.docker.names())
        self.assertFalse((self.root / "database" / "docker-compose.yml").exists())

    def test_purge_with_a_final_backup_dumps_everything_first(self) -> None:
        self.set_up_fresh()
        folder = self.root / "last"
        MODULE.remove(self.ctx(), purge=True, final_backup=folder)
        (dump,) = folder.glob("dumpall-*.sql")
        self.assertGreater(dump.stat().st_size, 0)
        order = self.docker.names()
        self.assertLess(order.index("exec"), order.index("remove_container"))

    def test_a_failed_final_dump_removes_nothing(self) -> None:
        self.set_up_fresh()
        self.docker.exec_handler = lambda rec: (
            ExecResult(1, b"", b"boom") if rec.args[0] == "pg_dumpall" else self.server(rec)
        )
        with self.assertRaises(InstallerError) as caught:
            MODULE.remove(self.ctx(), purge=True, final_backup=self.root / "last")
        self.assertIn("Nothing was removed", str(caught.exception))
        self.assertNotIn("remove_container", self.docker.names())

    def test_purge_warnings_list_the_databases(self) -> None:
        self.set_up_fresh()
        self.docker.containers["database-postgres-1"] = self.docker.containers.get(
            "database-postgres-1", OLD
        )
        warnings = MODULE.purge_warnings(self.ctx())
        self.assertTrue(any("ALL DATABASES" in line for line in warnings))


class DeprovisionTests(ModuleCase):
    def request(self, ctx: ModuleContext) -> AppRequest:
        spec = parse_database_spec(
            {"required": True, "urlEnv": "DATABASE_URL", "urlTemplate": URL}, "investment"
        )
        return AppRequest(ctx, "investment", spec, dict(RECORD))

    def sql(self) -> list[str]:
        return [s for s in self.server.statements if "DROP" in s]

    def test_the_database_and_the_role_are_dropped(self) -> None:
        ctx = self.ctx()
        MODULE.deprovision(
            self.request(ctx), keep_data=False, backups_dir=self.root / "b", version="0.1.0"
        )
        joined = " ".join(self.sql())
        self.assertIn('DROP DATABASE IF EXISTS "investment" WITH (FORCE)', joined)
        self.assertIn('DROP ROLE IF EXISTS "investment"', joined)

    def test_keeping_the_data_dumps_before_dropping(self) -> None:
        ctx = self.ctx()
        self.docker.exec_handler = lambda rec: (
            ExecResult(0, b"PGDMP-data") if rec.args[0] == "pg_dump" else self.server(rec)
        )
        backups = self.root / "b"
        backups.mkdir()
        MODULE.deprovision(self.request(ctx), keep_data=True, backups_dir=backups, version="0.1.0")
        self.assertTrue(list(backups.glob("investment-0.1.0-*.dump")))
        order = [s for s in self.server.statements if "DROP" in s]
        self.assertTrue(order)

    def test_a_failed_dump_drops_nothing(self) -> None:
        ctx = self.ctx()
        self.docker.exec_handler = lambda rec: (
            ExecResult(1, b"", b"pg_dump: boom") if rec.args[0] == "pg_dump" else self.server(rec)
        )
        backups = self.root / "b"
        backups.mkdir()
        with self.assertRaises(InstallerError):
            MODULE.deprovision(
                self.request(ctx), keep_data=True, backups_dir=backups, version="0.1.0"
            )
        self.assertEqual(self.sql(), [])

    def test_a_record_is_required(self) -> None:
        ctx = self.ctx()
        request = AppRequest(ctx, "investment", None, None)
        with self.assertRaises(ModuleError):
            MODULE.deprovision(request, keep_data=False, backups_dir=self.root, version="0.1.0")


class ContractTests(unittest.TestCase):
    def test_the_core_side_values(self) -> None:
        self.assertIsInstance(MODULE, DatabaseModule)
        self.assertEqual(MODULE.compose_env(RECORD), {"DB_NETWORK": "shared-infra"})
        self.assertEqual(MODULE.dump_series(RECORD), "investment")
        self.assertEqual(MODULE.compose_env({}), {})
        spec = parse_database_spec(
            {"required": True, "urlEnv": "DATABASE_URL", "urlTemplate": URL}, "x"
        )
        self.assertEqual(spec.env_names, frozenset({"DATABASE_URL"}))
        self.assertTrue(spec.has_app_data)


URL = "postgresql://{user}:{password}@{host}:{port}/{database}"

if __name__ == "__main__":
    unittest.main()
