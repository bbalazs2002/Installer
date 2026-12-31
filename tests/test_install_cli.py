"""Unattended installation: the command line and the headless database creation."""

import socket
import unittest
from typing import Any

from installer.channel import NeedsHuman
from installer.errors import InstallerError
from installer.postgres import PostgresError
from installer.postgres_headless import DatabaseChoices, HeadlessPostgresOps
from installer.state import load_install_info

from .appsupport import REPO as APP_REPO
from .test_cli import CliTestCase
from .test_postgres import NOW, OpsTestCase, manifest, pg_container


def _free_port() -> str:
    """A port nothing listens on right now (the installer really checks it)."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return str(probe.getsockname()[1])


PORT = _free_port()
SECRET = "s" * 40


class InstallCliTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.publish("0.1.0")

    def test_a_new_installation_without_questions(self) -> None:
        code, out, err = self.run_cli(
            "install", APP_REPO, "latest", str(self.target), "--port", PORT
        )
        self.assertEqual(code, 0, err)
        self.assertIn("Installed version 0.1.0", out)
        self.assertIn("To do: Create a user", out)
        info = load_install_info(self.target)
        assert info is not None
        self.assertEqual((info.version, info.port), ("0.1.0", int(PORT)))
        self.assertEqual(self.ui.calls, [])
        self.assertGreaterEqual(len(self.env()["APIKEY_MASTER_SECRET"]), 32)  # generated

    def test_values_come_from_the_env_file(self) -> None:
        env_file = self.root / "values.env"
        env_file.write_text(f"APIKEY_MASTER_SECRET='{SECRET}'\nBASE_PATH='/other/'\n")
        code, _, err = self.run_cli(
            "install", APP_REPO, "0.1.0", str(self.target),
            "--port", PORT, "--env-file", str(env_file),
        )  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertEqual(self.env()["APIKEY_MASTER_SECRET"], SECRET)
        self.assertEqual(self.env()["BASE_PATH"], "/other/")

    def test_an_undeclared_variable_in_the_file_is_an_error(self) -> None:
        env_file = self.root / "values.env"
        env_file.write_text("TYPO_VARIABLE='x'\n")
        code, _, err = self.run_cli(
            "install", APP_REPO, "latest", str(self.target),
            "--port", PORT, "--env-file", str(env_file),
        )  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("TYPO_VARIABLE", err)
        self.assertIsNone(load_install_info(self.target))

    def test_an_existing_installation_is_not_touched(self) -> None:
        self.run_install("0.1.0")
        self.docker.calls.clear()
        code, _, err = self.run_cli("install", APP_REPO, "latest", str(self.target), "--port", PORT)
        self.assertEqual(code, 1)
        self.assertIn("Conflicts with another installation", err)
        self.assertNotIn("compose_up", self.docker.names())

    def test_volumes_need_a_person_before_anything_is_created(self) -> None:
        source = (self.target / "shared" / "data" / "uploads").as_posix()
        self.docker.config_handler = lambda project, compose, env: {
            "services": {
                "app": {"volumes": [{"type": "bind", "source": source, "target": "/app/uploads"}]}
            },
        }
        edits: Any = {
            "volumes": [
                {"name": "uploads", "kind": "bind", "hostPath": "uploads",
                 "mountPath": "/app/uploads"}
            ]
        }  # fmt: skip
        self.publish("0.2.0", manifest_edits=edits)
        code, _, err = self.run_cli("install", APP_REPO, "latest", str(self.target), "--port", PORT)
        self.assertEqual(code, 4)
        self.assertIn("uploads", err)
        self.assertIsNone(load_install_info(self.target))
        self.assertNotIn("compose_up", self.docker.names())

    def test_the_port_in_use_is_reported(self) -> None:
        import socket

        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            code, _, err = self.run_cli(
                "install", APP_REPO, "latest", str(self.target), "--port", str(port)
            )
        self.assertEqual(code, 1)
        self.assertIn("in use", err)


class HeadlessDatabaseTests(OpsTestCase):
    def ops_with(self, **choices: str | None) -> HeadlessPostgresOps:
        return HeadlessPostgresOps(
            self.docker,
            self.ui,
            self.log,
            vault_provider=lambda: self.vault,
            clock=lambda: NOW,
            choices=DatabaseChoices(**choices),
        )

    def test_the_only_server_with_the_defaults(self) -> None:
        setup = self.ops_with().create(manifest())
        info = setup.info
        self.assertEqual(
            (info.container, info.network, info.host, info.name, info.user),
            ("database-postgres-1", "shared-infra", "postgres", "investment", "investment"),
        )
        sql = "\n".join(self.statements())
        self.assertIn('CREATE DATABASE "investment" OWNER "investment";', sql)
        url = setup.env["DATABASE_URL"]
        password = url.split(":")[2].split("@")[0]
        self.assertNotIn(password, sql)
        asked = [c for c in self.ui.calls if c.kind in {"confirm", "text", "menu", "choose"}]
        self.assertEqual(asked, [])  # nothing was asked

    def test_given_names_are_used(self) -> None:
        setup = self.ops_with(database="other_db", user="other_user").create(manifest())
        self.assertEqual((setup.info.name, setup.info.user), ("other_db", "other_user"))

    def test_existing_objects_are_never_reused(self) -> None:
        self.existing_dbs.add("investment")
        with self.assertRaises(NeedsHuman) as caught:
            self.ops_with().create(manifest())
        self.assertIn("--db-name", str(caught.exception))
        self.assertEqual([s for s in self.statements() if "CREATE" in s], [])

    def test_several_servers_need_a_choice(self) -> None:
        self.docker.containers["second-postgres-1"] = pg_container(
            "second-postgres-1", networks={"shared-infra": ("second-postgres-1",)}
        )
        with self.assertRaises(NeedsHuman) as caught:
            self.ops_with().create(manifest())
        self.assertIn("--db-container", str(caught.exception))
        setup = self.ops_with(container="second-postgres-1").create(manifest())
        self.assertEqual(setup.info.container, "second-postgres-1")

    def test_a_server_that_is_not_running_is_an_error(self) -> None:
        with self.assertRaises(PostgresError):
            self.ops_with(container="ghost").create(manifest())

    def test_no_server_is_an_error(self) -> None:
        self.docker.containers.clear()
        with self.assertRaises(InstallerError):
            self.ops_with().create(manifest())

    def test_a_bad_name_is_refused(self) -> None:
        with self.assertRaises(PostgresError):
            self.ops_with(database="drop table;").create(manifest())


if __name__ == "__main__":
    unittest.main()
