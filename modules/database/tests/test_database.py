"""The shared database container: its definition, the takeover, the restricted login."""

import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from testsupport.fake_docker import ExecRecord, FakeDocker

from installer.channel import Decision, HeadlessChannel, NeedsHuman, Policy
from installer.docker import ContainerInfo, ExecResult, MountInfo
from installer.logging_ import Logger, Redactor
from installer.modulecontract import ModuleContext
from installer_database import DatabaseModule
from installer_database.manager import (
    MARK_BEGIN,
    DatabaseError,
    DatabaseManager,
    config_from_container,
    fresh_config,
    render_compose,
)

OLD = ContainerInfo(
    name="shared-pg",
    image="postgres:16",
    env={"POSTGRES_USER": "admin", "POSTGRES_PASSWORD": "adminsecret", "TZ": "UTC", "PATH": "/x"},
    exposed_ports=("5432/tcp",),
    networks={"shared-infra": ("pg", "shared-pg", "0123456789ab"), "bridge": ()},
    mounts=(MountInfo("volume", "pgdata", "/var/lib/postgresql/data"),),
    command=("postgres", "-c", "max_connections=200"),
)


class FakeServer:
    """Answers what ``psql`` and friends would, from a few switches."""

    def __init__(self) -> None:
        self.viewer_exists = False
        self.owners = ["investment"]
        self.no_connect = ["investment", "postgres"]
        self.databases = ["investment", "postgres"]
        self.objects: dict[str, list[str]] = {}  # database -> "owner|special|member|schema"
        self.hba_present = False
        self.hba_scripts: list[ExecRecord] = []
        self.statements: list[str] = []

    def __call__(self, rec: ExecRecord) -> ExecResult | None:
        args = rec.args
        if args[0] == "pg_dumpall":
            return ExecResult(0, b"-- dump\n")
        if args[0] == "pg_isready":
            return ExecResult(0)
        if args[0] == "grep":
            return ExecResult(0 if self.hba_present else 1)
        if args[:2] == ("sh", "-c") and "tmp=" in args[2]:
            self.hba_scripts.append(rec)
            return ExecResult(0)
        if args[0] == "psql" and "-c" not in args:
            sql = rec.sql.split("\n", 1)[1] if "\n" in rec.sql else rec.sql
            self.statements.append(sql)
            if sql.startswith("SHOW server_version"):
                return ExecResult(0, b"16.2\n")
            if sql.startswith("SHOW hba_file"):
                return ExecResult(0, b"/var/lib/postgresql/data/pg_hba.conf\n")
            if sql.startswith("SHOW password_encryption"):
                return ExecResult(0, b"scram-sha-256\n")
            if "pg_database_size" in sql:
                return ExecResult(0, b"investment|5242880\npostgres|8000000\n")
            if "count(*) FROM pg_stat_activity" in sql:
                return ExecResult(0, b"3\n")
            if sql.startswith("SELECT 1 FROM pg_roles WHERE rolname = 'dbviewer'"):
                return ExecResult(0, b"1\n" if self.viewer_exists else b"")
            if sql.startswith(
                "SELECT datname FROM pg_database WHERE NOT datistemplate AND datallowconn ORDER BY 1"
            ):
                return ExecResult(0, ("\n".join(self.databases) + "\n").encode())
            if "FROM pg_class c" in sql:
                database = args[args.index("-d") + 1]
                return ExecResult(0, ("\n".join(self.objects.get(database, [])) + "\n").encode())
            if "has_database_privilege" in sql and "LIMIT 1" in sql:
                self.statements.append("VERIFY")
                return ExecResult(0, b"postgres\n")
            if "has_database_privilege" in sql:
                return ExecResult(0, ("\n".join(self.no_connect) + "\n").encode())
            if "pg_has_role" in sql and "DISTINCT" in sql:
                return ExecResult(0, ("\n".join(self.owners) + "\n").encode())
            if sql.startswith("DO $$"):
                self.viewer_exists = True
        return None


class DatabaseCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.docker = FakeDocker()
        self.server = FakeServer()
        self.docker.exec_handler = self.server
        self.docker.containers["shared-pg"] = OLD
        self.docker.images.add("postgres:16")
        self.used: set[int] = set()

    def manager(self, **typed: str) -> DatabaseManager:
        policy = Policy(typed={Decision.CONFIRM_PLAN: typed["confirm"]} if typed else {})
        return DatabaseManager(
            self.docker,
            HeadlessChannel(policy),
            Logger(self.root / "logs", Redactor()),
            self.root / "database",
            sleep=lambda s: None,
            port_in_use=lambda p: p in self.used,
            probe=lambda p: True,
        )


class DefinitionTests(DatabaseCase):
    def test_a_running_container_is_described_without_its_secret_or_noise(self) -> None:
        config = config_from_container(OLD, 15432)
        self.assertEqual(config.admin_user, "admin")
        self.assertEqual(config.env, {"POSTGRES_USER": "admin", "TZ": "UTC"})
        self.assertEqual([n.name for n in config.networks], ["shared-infra"])  # not bridge
        self.assertEqual(config.networks[0].aliases, ("pg",))  # no own name, no id
        self.assertEqual(config.command, ("postgres", "-c", "max_connections=200"))
        self.assertTrue(config.has_password)

    def test_the_compose_file_publishes_on_loopback_only_and_keeps_the_data(self) -> None:
        text = render_compose(config_from_container(OLD, 15440))
        self.assertIn('"127.0.0.1:15440:5432"', text)
        self.assertIn('"pgdata:/var/lib/postgresql/data"', text)
        self.assertIn("external: true", text)
        self.assertIn("${POSTGRES_PASSWORD}", text)
        self.assertNotIn("adminsecret", text)
        self.assertIn('container_name: "shared-pg"', text)

    def test_a_fresh_container_keeps_its_data_in_the_installer_folder(self) -> None:
        data = self.root / "database" / "data"
        text = render_compose(fresh_config("postgres:16", 15432, data))
        self.assertNotIn("external: true", text)
        self.assertIn(json.dumps(f"{data}:/var/lib/postgresql/data"), text)
        self.assertIn('PGDATA: "/var/lib/postgresql/data/pgdata"', text)
        self.assertNotIn("installer-db-data", text)

    def test_the_port_is_the_first_free_one(self) -> None:
        self.used = {15432, 15433}
        manager = self.manager()
        self.assertEqual(manager._choose_port(None), 15434)
        with self.assertRaises(DatabaseError):
            manager._choose_port(15432)
        with self.assertRaises(DatabaseError):
            manager._choose_port(80)


class TakeoverTests(DatabaseCase):
    def test_nothing_changes_without_the_typed_confirmation(self) -> None:
        with self.assertRaises(NeedsHuman):
            self.manager().setup()
        self.assertNotIn("stop_container", self.docker.names())
        self.assertNotIn("compose_up", self.docker.names())
        self.assertFalse((self.root / "database" / "database.json").exists())

    def test_the_takeover_dumps_recreates_and_sets_up_the_viewer(self) -> None:
        result = self.manager(confirm="RECREATE").setup()
        names = self.docker.names()
        self.assertLess(names.index("stop_container"), names.index("rename_container"))
        self.assertLess(names.index("rename_container"), names.index("compose_up"))
        dumps = list((self.root / "database" / "dumps").glob("dumpall-*.sql"))
        self.assertEqual(len(dumps), 1)
        self.assertTrue(dumps[0].read_text().startswith("-- dump"))
        self.assertIn("shared-pg-replaced-", result.text())
        saved = json.loads((self.root / "database" / "database.json").read_text())
        self.assertEqual(saved["port"], 15432)
        env = (self.root / "database" / "compose.env").read_text()
        self.assertIn("adminsecret", env)  # the admin password stays as it was
        self.assertNotIn("adminsecret", (self.root / "database" / "docker-compose.yml").read_text())

    def test_only_the_newest_dump_is_kept(self) -> None:
        dumps = self.root / "database" / "dumps"
        dumps.mkdir(parents=True)
        (dumps / "dumpall-20200101-000000.sql").write_text("old")
        self.manager(confirm="RECREATE").setup()
        names = [p.name for p in dumps.glob("dumpall-*.sql")]
        self.assertEqual(len(names), 1)
        self.assertNotIn("dumpall-20200101-000000.sql", names)

    def test_the_administrator_is_refused_from_outside_and_the_viewer_allowed(self) -> None:
        self.manager(confirm="RECREATE").setup()
        (script,) = self.server.hba_scripts
        block = script.sql
        self.assertIn(MARK_BEGIN, block)
        self.assertIn("host all admin 0.0.0.0/0 reject", block)
        self.assertIn("host all admin ::/0 reject", block)
        self.assertIn("host all dbviewer 0.0.0.0/0 scram-sha-256", block)

    def test_the_viewer_has_only_the_rights_it_is_meant_to_have(self) -> None:
        self.manager(confirm="RECREATE").setup()
        sql = "\n".join(self.server.statements)
        self.assertIn("NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION", sql)
        self.assertIn("CONNECTION LIMIT 5", sql)
        self.assertIn("SET statement_timeout = '60s'", sql)
        self.assertIn('GRANT "investment" TO "dbviewer";', sql)
        self.assertNotIn("SUPERUSER;", sql.replace("NOSUPERUSER", ""))

    def test_the_login_is_tested_only_after_the_grants(self) -> None:
        self.manager(confirm="RECREATE").setup()
        order = self.server.statements
        grant = max(i for i, s in enumerate(order) if s.startswith("GRANT CONNECT"))
        self.assertGreater(order.index("VERIFY"), grant)

    def test_the_viewer_may_connect_to_every_database(self) -> None:
        result = self.manager(confirm="RECREATE").setup()
        sql = "\n".join(self.server.statements)
        self.assertIn('GRANT CONNECT ON DATABASE "investment" TO "dbviewer";', sql)
        self.assertIn('GRANT CONNECT ON DATABASE "postgres" TO "dbviewer";', sql)
        self.assertIn("allowed to connect to: investment, postgres", result.text())

    def test_the_tables_of_other_owners_are_opened_too(self) -> None:
        self.server.objects = {
            "investment": ["investment|f|t|public"],
            "games": ["gc_old|f|f|public", "postgres|t|f|public", "legacy|t|f|app"],
        }
        self.server.databases = ["games", "investment"]
        result = self.manager(confirm="RECREATE").setup()
        sql = "\n".join(self.server.statements)
        self.assertIn('GRANT "gc_old" TO "dbviewer";', sql)
        self.assertNotIn('GRANT "postgres" TO "dbviewer";', sql)
        self.assertIn('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "public"', sql)
        self.assertIn('ALTER DEFAULT PRIVILEGES FOR ROLE "postgres" IN SCHEMA "public"', sql)
        self.assertIn('ALTER DEFAULT PRIVILEGES FOR ROLE "legacy" IN SCHEMA "app"', sql)
        self.assertIn("Tables owned by legacy, postgres are open", result.text())

    def test_only_plain_roles_are_granted(self) -> None:
        self.manager(confirm="RECREATE").setup()
        query = next(s for s in self.server.statements if "pg_has_role" in s and "DISTINCT" in s)
        for guard in (
            "NOT r.rolsuper",
            "NOT r.rolcreaterole",
            "NOT r.rolcreatedb",
            "NOT r.rolreplication",
        ):
            self.assertIn(guard, query)

    @unittest.skipIf(sys.platform == "win32", "POSIX permissions")
    def test_the_secrets_are_private_files(self) -> None:
        self.manager(confirm="RECREATE").setup()
        for name in ("compose.env", "viewer.password"):
            mode = (self.root / "database" / name).stat().st_mode & 0o777
            self.assertEqual(mode, 0o600, name)

    def test_a_failed_start_puts_the_old_container_back(self) -> None:
        self.docker.fail.add("compose_up")
        with self.assertRaises(DatabaseError) as caught:
            self.manager(confirm="RECREATE").setup()
        self.assertIn("old one was started again", str(caught.exception))
        self.assertIn("shared-pg", self.docker.containers)
        self.assertEqual(self.docker.containers["shared-pg"].state, "running")

    def test_a_failed_dump_stops_before_anything_changes(self) -> None:
        self.docker.exec_handler = lambda rec: (
            ExecResult(1) if rec.args[0] == "pg_dumpall" else self.server(rec)
        )
        with self.assertRaises(DatabaseError):
            self.manager(confirm="RECREATE").setup()
        self.assertNotIn("stop_container", self.docker.names())

    def test_a_second_setup_changes_nothing_but_checks_the_login(self) -> None:
        manager = self.manager(confirm="RECREATE")
        manager.setup()
        self.docker.calls.clear()
        self.docker.containers["shared-pg"] = OLD
        manager.setup()
        self.assertNotIn("stop_container", self.docker.names())
        self.assertNotIn("compose_up", self.docker.names())


class FreshTests(DatabaseCase):
    def setUp(self) -> None:
        super().setUp()
        self.docker.containers.clear()

    def test_without_a_container_an_image_is_needed(self) -> None:
        with self.assertRaises(DatabaseError) as caught:
            self.manager().setup()
        self.assertIn("--image", str(caught.exception))

    def test_a_missing_image_is_downloaded_only_when_asked(self) -> None:
        self.docker.images.clear()
        with self.assertRaises(DatabaseError):
            self.manager().setup(image="postgres:16")
        self.assertNotIn("pull_image", self.docker.names())
        self.manager().setup(image="postgres:16", pull_image=True)
        self.assertIn("pull_image", self.docker.names())

    def test_a_new_container_gets_a_generated_admin_password(self) -> None:
        self.manager().setup(image="postgres:16")
        env = (self.root / "database" / "compose.env").read_text()
        self.assertIn("POSTGRES_PASSWORD=", env)
        self.assertNotIn("stop_container", self.docker.names())

    def test_a_fresh_container_creates_database_data_and_reports_it(self) -> None:
        manager = self.manager()
        manager.setup(image="postgres:16")
        self.assertTrue((self.root / "database" / "data").is_dir())
        self.assertIn("data:", manager.status().text())
        self.assertIn(str(self.root / "database" / "data"), manager.status().text())

    @unittest.skipIf(sys.platform == "win32", "symbolic links need privileges on Windows")
    def test_a_link_to_another_disk_is_used_and_a_dangling_one_explained(self) -> None:
        (self.root / "database").mkdir()
        link = self.root / "database" / "data"
        link.symlink_to(self.root / "hdd", target_is_directory=True)
        with self.assertRaises(DatabaseError) as caught:
            self.manager().setup(image="postgres:16")
        self.assertIn("does not exist", str(caught.exception))
        self.assertNotIn("compose_up", self.docker.names())
        (self.root / "hdd").mkdir()
        self.manager().setup(image="postgres:16")
        self.assertTrue(link.is_symlink())
        self.assertIn("hdd", self.manager().status().text())


class MigrateDataTests(DatabaseCase):
    """The data of a container the installer took over moves into database/data."""

    def setUp(self) -> None:
        super().setUp()
        self.manager(confirm="RECREATE").setup()  # takes over; the data stays in "pgdata"
        self.docker.volume_data["pgdata"] = {"PG_VERSION": b"16", "base/1": b"x"}
        self.docker.containers["shared-pg"] = ContainerInfo(
            name="shared-pg", image="postgres:16", state="running", env=OLD.env, mounts=OLD.mounts
        )

    def test_the_status_says_where_the_data_is(self) -> None:
        text = self.manager().status().text()
        self.assertIn("outside the installer's folder", text)
        self.assertIn("migrate-data", text)

    def test_nothing_happens_without_the_typed_confirmation(self) -> None:
        with self.assertRaises(NeedsHuman):
            self.manager().migrate_data()
        self.assertEqual(self.docker.helper_log, [])
        self.assertFalse((self.root / "database" / "data").exists())

    def test_the_data_is_copied_the_definition_changes_and_the_old_volume_stays(self) -> None:
        text = self.manager(confirm="MIGRATE").migrate_data()
        data = self.root / "database" / "data"
        self.assertEqual(self.docker.volume_data[str(data)], {"PG_VERSION": b"16", "base/1": b"x"})
        self.assertEqual(self.docker.volume_data["pgdata"], {"PG_VERSION": b"16", "base/1": b"x"})
        compose = (self.root / "database" / "docker-compose.yml").read_text()
        self.assertIn(json.dumps(f"{data}:/var/lib/postgresql/data"), compose)
        self.assertIn('PGDATA: "/var/lib/postgresql/data/pgdata"', compose)
        self.assertIn("docker volume rm pgdata", text)
        self.assertEqual(len(list((self.root / "database" / "dumps").glob("dumpall-*.sql"))), 1)
        self.assertNotIn("outside the installer", self.manager().status().text())
        again = self.manager(confirm="MIGRATE").migrate_data()
        self.assertIn("already", again)

    def test_a_non_empty_target_is_refused_before_anything_stops(self) -> None:
        target = self.root / "database" / "data" / "pgdata"
        target.mkdir(parents=True)
        (target / "old").write_text("x")
        with self.assertRaises(DatabaseError) as caught:
            self.manager(confirm="MIGRATE").migrate_data()
        self.assertIn("not empty", str(caught.exception))
        self.assertEqual(self.docker.helper_log, [])

    def test_a_failed_copy_starts_the_old_database_again(self) -> None:
        self.docker.helper_handler = lambda rec: ExecResult(1, b"", b"no space left")
        with self.assertRaises(DatabaseError) as caught:
            self.manager(confirm="MIGRATE").migrate_data()
        self.assertIn("started again", str(caught.exception))
        compose = (self.root / "database" / "docker-compose.yml").read_text()
        self.assertIn('"pgdata:/var/lib/postgresql/data"', compose)  # the definition is unchanged


class ViewerPasswordTests(DatabaseCase):
    def test_it_can_be_shown_and_rotated(self) -> None:
        manager = self.manager(confirm="RECREATE")
        manager.setup()
        first = manager.viewer_password()
        self.assertGreaterEqual(len(first), 20)
        second = manager.viewer_password(rotate=True)
        self.assertNotEqual(first, second)
        self.assertEqual(manager.viewer_password(), second)

    def test_without_a_setup_there_is_none(self) -> None:
        with self.assertRaises(DatabaseError):
            self.manager().viewer_password()


class StatusTests(DatabaseCase):
    def test_an_unmanaged_container_is_reported_as_such(self) -> None:
        status = self.manager().status()
        self.assertFalse(status.managed)
        self.assertEqual(status.container, "shared-pg")
        self.assertEqual(status.version, "16.2")
        self.assertEqual(status.viewer, "not set up")
        self.assertIn("NOT managed", status.text())

    def test_a_managed_one_lists_databases_and_the_port(self) -> None:
        manager = self.manager(confirm="RECREATE")
        manager.setup()
        self.docker.containers["shared-pg"] = ContainerInfo(
            name="shared-pg",
            image="postgres:16",
            published_ports=("127.0.0.1:15432->5432/tcp",),
            health="healthy",
        )
        self.server.hba_present = True
        status = manager.status()
        self.assertTrue(status.managed)
        self.assertEqual((status.port, status.port_open), (15432, True))
        self.assertEqual(status.viewer, "ok")
        self.assertEqual([d["name"] for d in status.databases], ["investment", "postgres"])
        self.assertEqual(status.connections, 3)
        self.assertTrue(status.hba)
        text = status.text()
        self.assertIn("127.0.0.1:15432", text)
        self.assertIn("investment  5.0 MB", text)

    def test_a_stopped_container_is_reported_without_queries(self) -> None:
        manager = self.manager(confirm="RECREATE")
        manager.setup()
        self.docker.containers["shared-pg"] = ContainerInfo(
            name="shared-pg", image="postgres:16", state="exited"
        )
        self.docker.calls.clear()
        status = manager.status()
        self.assertEqual(status.state, "exited")
        self.assertNotIn("exec", self.docker.names())

    def test_no_container_at_all(self) -> None:
        self.docker.containers.clear()
        self.assertIn("modules install database", self.manager().status().text())


class ControlTests(DatabaseCase):
    def test_stop_needs_its_word(self) -> None:
        manager = self.manager(confirm="RECREATE")
        manager.setup()
        with self.assertRaises(NeedsHuman):
            manager.control("stop")
        self.assertNotIn("stop_container", self.docker.names()[-3:])

    def test_stop_and_start(self) -> None:
        self.manager(confirm="RECREATE").setup()
        self.docker.containers["shared-pg"] = OLD  # what compose up made
        self.docker.calls.clear()
        self.manager(confirm="STOP").control("stop")
        self.assertEqual(self.docker.names(), ["stop_container"])
        self.docker.calls.clear()
        self.manager().control("restart")
        self.assertEqual(self.docker.names()[:2], ["stop_container", "start_container"])


class CliTests(DatabaseCase):
    """The module's command line, called as the core calls it."""

    def run_cli(self, *argv: str, confirm: str | None = None) -> tuple[int, str]:
        parser = argparse.ArgumentParser(prog="database")
        sub = parser.add_subparsers(dest="module_command", required=True)
        module = DatabaseModule()
        module.register_cli(sub)
        args = parser.parse_args(argv)
        policy = Policy(typed={Decision.CONFIRM_PLAN: confirm} if confirm else {})
        ctx = ModuleContext(
            name="database",
            state_dir=self.root,
            docker=self.docker,
            channel=HeadlessChannel(policy),
            log=Logger(self.root / "logs", Redactor()),
            vault=lambda: None,
            clock=lambda: datetime.now(timezone.utc),
            sleep=lambda s: None,
            monotonic=lambda: 0.0,
            port_in_use=lambda p: p in self.used,
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = module.run_cli(ctx, args)
        return code, out.getvalue()

    def test_status_as_json(self) -> None:
        code, out = self.run_cli("status", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["container"], "shared-pg")
        self.assertFalse(data["managed"])

    def test_reconfigure_without_the_word_needs_a_human(self) -> None:
        with self.assertRaises(NeedsHuman) as caught:
            self.run_cli("reconfigure")
        self.assertIn("RECREATE", str(caught.exception))
        self.assertNotIn("stop_container", self.docker.names())

    def test_reconfigure_with_the_word_and_the_password_command(self) -> None:
        code, out = self.run_cli("reconfigure", "--port", "15499", confirm="RECREATE")
        self.assertEqual(code, 0)
        self.assertIn("127.0.0.1:15499", out)
        code, out = self.run_cli("viewer-password")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(out.strip()), 20)


if __name__ == "__main__":
    unittest.main()
