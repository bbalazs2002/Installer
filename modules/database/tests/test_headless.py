"""Creating the application's database without a person at the keyboard."""

import unittest

from installer.channel import NeedsHuman
from installer.errors import InstallerError
from installer_database.headless import DatabaseChoices, HeadlessPostgresOps
from installer_database.postgres import PostgresError

from .test_postgres import NOW, OpsTestCase, manifest, pg_container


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
        setup = self.ops_with().create(manifest(), "investment")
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
        setup = self.ops_with(database="other_db", user="other_user").create(
            manifest(), "investment"
        )
        self.assertEqual((setup.info.name, setup.info.user), ("other_db", "other_user"))

    def test_existing_objects_are_never_reused(self) -> None:
        self.existing_dbs.add("investment")
        with self.assertRaises(NeedsHuman) as caught:
            self.ops_with().create(manifest(), "investment")
        self.assertIn("--database-name", str(caught.exception))
        self.assertEqual([s for s in self.statements() if "CREATE" in s], [])

    def test_several_servers_need_a_choice(self) -> None:
        self.docker.containers["second-postgres-1"] = pg_container(
            "second-postgres-1", networks={"shared-infra": ("second-postgres-1",)}
        )
        with self.assertRaises(NeedsHuman) as caught:
            self.ops_with().create(manifest(), "investment")
        self.assertIn("--database-container", str(caught.exception))
        setup = self.ops_with(container="second-postgres-1").create(manifest(), "investment")
        self.assertEqual(setup.info.container, "second-postgres-1")

    def test_a_server_that_is_not_running_is_an_error(self) -> None:
        with self.assertRaises(PostgresError):
            self.ops_with(container="ghost").create(manifest(), "investment")

    def test_no_server_is_an_error(self) -> None:
        self.docker.containers.clear()
        with self.assertRaises(InstallerError):
            self.ops_with().create(manifest(), "investment")

    def test_a_bad_name_is_refused(self) -> None:
        with self.assertRaises(PostgresError):
            self.ops_with(database="drop table;").create(manifest(), "investment")


if __name__ == "__main__":
    unittest.main()
