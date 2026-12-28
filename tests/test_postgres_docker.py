"""Real PostgreSQL tests against throw-away containers (specification 11, "real Docker tests").

For each of ``postgres:17-alpine`` and ``postgres:15-alpine`` a private container on a private
network is started and removed again; containers the machine already runs are never touched.
Skipped when Docker is unavailable or ``INSTALLER_SKIP_DOCKER_TESTS`` is set. The first run may
need to pull the images.
"""

import base64
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from installer.docker_cli import SubprocessDocker
from installer.logging_ import Logger
from installer.manifest import parse_manifest
from installer.postgres import (
    PostgresError,
    PostgresOps,
    PsqlClient,
    find_postgres_containers,
    scram_sha256_verifier,
)
from installer.ui.scripted import ScriptedUi

from .test_wizard import MemoryVault

D = ScriptedUi.DEFAULT
IMAGES = ["postgres:17-alpine", "postgres:15-alpine"]


def _run(*args: str, timeout: float = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def docker_usable() -> bool:
    if os.environ.get("INSTALLER_SKIP_DOCKER_TESTS") or shutil.which("docker") is None:
        return False
    try:
        return _run("info", "--format", "{{.ServerVersion}}", timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


MANIFEST = parse_manifest(
    {
        "schemaVersion": 1,
        "name": "investment",
        "image": {"name": "investment"},
        "compose": {},
        "port": {"default": 2570},
        "health": {"path": "/healthz"},
        "database": {
            "required": True,
            "description": "A database is needed.",
            "urlEnv": "DATABASE_URL",
            "urlTemplate": "postgresql://{user}:{password}@{host}:{port}/{database}",
        },
    }
)


class ServerFixture:
    """One throw-away Postgres container on its own network."""

    def __init__(self, image: str) -> None:
        suffix = secrets.token_hex(4)
        self.image = image
        self.name = f"tp-test-{image.split(':')[1].split('-')[0]}-{suffix}"
        self.network = f"tp-test-net-{suffix}"

    def start(self) -> None:
        if _run("image", "inspect", self.image).returncode != 0:
            pulled = _run("pull", self.image, timeout=900)
            if pulled.returncode != 0:
                raise unittest.SkipTest(f"{self.image} cannot be pulled")
        _run("network", "create", self.network)
        started = _run(
            "run", "-d", "--name", self.name, "--network", self.network,
            "--network-alias", "postgres", "-e", "POSTGRES_PASSWORD=unused-admin-pw",
            self.image,
        )  # fmt: skip
        if started.returncode != 0:
            self.stop()
            raise RuntimeError(started.stderr)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            # The image's init phase runs a temporary server first; wait for the real one.
            logs = _run("logs", self.name)
            ready = (logs.stdout + logs.stderr).count("ready to accept connections")
            if (
                ready >= 2
                and _run("exec", self.name, "pg_isready", "-U", "postgres").returncode == 0
            ):
                return
            time.sleep(1)
        self.stop()
        raise RuntimeError("Postgres did not start in time.")

    def stop(self) -> None:
        _run("rm", "-f", "-v", self.name)
        _run("network", "rm", self.network)


@unittest.skipUnless(docker_usable(), "docker is not available")
class PostgresDockerBase(unittest.TestCase):
    image = IMAGES[0]
    fixture: ServerFixture

    @classmethod
    def setUpClass(cls) -> None:
        if cls is PostgresDockerBase:
            raise unittest.SkipTest("abstract")
        cls.fixture = ServerFixture(cls.image)
        cls.fixture.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if cls is not PostgresDockerBase:
            cls.fixture.stop()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.docker = SubprocessDocker()
        self.log = Logger(None)
        self.vault = MemoryVault()
        self.ui = ScriptedUi()
        self.ops = PostgresOps(self.docker, self.ui, self.log, vault_provider=lambda: self.vault)
        self.client = PsqlClient(self.docker, self.fixture.name, "postgres")
        self.suffix = secrets.token_hex(3)
        self.db = f"app_{self.suffix}"
        self.user = f"user_{self.suffix}"

    def pick_server(self) -> list[Any]:
        """The answers for the server questions (depends on how many Postgres run here)."""
        count = len(find_postgres_containers(self.docker))
        return ([True] if count == 1 else [self.fixture.name]) + [D, D]

    def create(self, extra: list[Any]) -> Any:
        self.ui.push(*self.pick_server(), self.db, self.user, *extra)
        return self.ops.create(MANIFEST)

    def password_of(self, url: str) -> str:
        return url.split(":")[2].split("@")[0]


class _Tests:
    """The actual tests; mixed into one class per Postgres version below."""

    def test_create_login_and_scram_verifier_matches_postgres(self: Any) -> None:
        setup = self.create(["generate"])
        info = setup.info
        self.assertEqual((info.name, info.user, info.host), (self.db, self.user, "postgres"))
        self.assertEqual(info.container, self.fixture.name)

        stored = self.client.run(
            f"SELECT rolpassword FROM pg_authid WHERE rolname = '{self.user}';"
        )
        self.assertTrue(stored.startswith("SCRAM-SHA-256$4096:"), stored)
        # Recompute the verifier with the *server's* salt: it must be identical.
        salt_b64 = stored.split("$")[1].split(":")[1]
        password = self.password_of(setup.env["DATABASE_URL"])
        recomputed = scram_sha256_verifier(password, salt=base64.b64decode(salt_b64))
        self.assertEqual(recomputed, stored)

        # Logging in over the network address enforces SCRAM (create() already did it once).
        self.client.check_login("postgres", self.db, self.user, password)
        with self.assertRaises(PostgresError):
            self.client.check_login("postgres", self.db, self.user, password + "x")

        owner = self.client.run(
            f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '{self.db}';"
        )
        self.assertEqual(owner, self.user)
        self.assertEqual(self.vault.get("investment", "DB_PASSWORD"), password)

    def test_special_characters_in_a_manual_password(self: Any) -> None:
        tricky = "A!b#c$d%e&f'g\"h:i/j@k"
        setup = self.create(["manual", tricky, tricky])
        self.client.check_login("postgres", self.db, self.user, tricky)
        url = setup.env["DATABASE_URL"]
        self.assertNotIn("#", url.split("@")[0])  # percent-encoded
        self.assertTrue(url.endswith(f"@postgres:5432/{self.db}"))

    def test_existing_objects_can_be_reused_with_the_right_password(self: Any) -> None:
        first = self.create(["generate"])
        password = self.password_of(first.env["DATABASE_URL"])
        self.ui.push(*self.pick_server(), self.db, self.user, "use", password)
        second = self.ops.create(MANIFEST)
        self.assertEqual(second.info.name, self.db)

    def test_reusing_with_a_wrong_password_fails(self: Any) -> None:
        self.create(["generate"])
        self.ui.push(*self.pick_server(), self.db, self.user, "use", "wrong-password-1")
        with self.assertRaises(PostgresError):
            self.ops.create(MANIFEST)

    def test_backup_and_restore_round_trip(self: Any) -> None:
        info = self.create(["generate"]).info
        self.client.run(
            "CREATE TABLE notes (id int PRIMARY KEY, body text);"
            "INSERT INTO notes VALUES (1, 'one'), (2, 'two');",
            database=self.db,
        )
        backups = self.dir / "backups"
        dump = self.ops.backup(info, "0.1.0", backups)
        assert dump is not None
        self.assertGreater(dump.stat().st_size, 0)
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(dump.stat().st_mode), 0o600)
        self.assertRegex(dump.name, rf"^{self.db}-0\.1\.0-\d{{8}}T\d{{6}}Z\.dump$")

        self.client.run("DELETE FROM notes WHERE id = 1; INSERT INTO notes VALUES (3, 'three');",
                        database=self.db)  # fmt: skip
        self.ui.push(self.db)  # type the database name to confirm
        self.ops.restore(info, dump)

        rows = self.client.run("SELECT id || ':' || body FROM notes ORDER BY id;", database=self.db)
        self.assertEqual(rows.split("\n"), ["1:one", "2:two"])
        owner = self.client.run(
            "SELECT tableowner FROM pg_tables WHERE tablename = 'notes';", database=self.db
        )
        self.assertEqual(owner, self.user)
        # the state before the restore was kept as a safety copy
        safety = [p for p in backups.iterdir() if "pre-restore" in p.name]
        self.assertEqual(len(safety), 1)
        # and the application's own role can still use the restored database
        password = self.vault.get("investment", "DB_PASSWORD")
        assert password is not None
        self.client.check_login("postgres", self.db, self.user, password)

    def test_password_rotation(self: Any) -> None:
        setup = self.create(["generate"])
        info = setup.info
        old = self.password_of(setup.env["DATABASE_URL"])
        env_path = self.dir / ".env.production"
        env_path.write_text(f"DATABASE_URL='{setup.env['DATABASE_URL']}'\n", encoding="utf-8")
        self.ui.push("generate")
        self.ops.rotate_password(MANIFEST, info, env_path)
        new_url = env_path.read_text(encoding="utf-8").split("'")[1]
        new = self.password_of(new_url)
        self.assertNotEqual(old, new)
        self.client.check_login("postgres", self.db, self.user, new)
        with self.assertRaises(PostgresError):
            self.client.check_login("postgres", self.db, self.user, old)

    def test_a_missing_database_makes_the_backup_fail_cleanly(self: Any) -> None:
        info = self.create(["generate"]).info
        self.client.run(f'DROP DATABASE "{self.db}";')
        self.ui.push(False)  # do not continue without a backup
        from installer.errors import UserAbort

        with self.assertRaises(UserAbort):
            self.ops.backup(info, "0.1.0", self.dir / "backups")
        self.assertEqual(list((self.dir / "backups").iterdir()), [])

    def test_wrong_confirmation_does_not_touch_the_database(self: Any) -> None:
        from installer.errors import UserAbort

        info = self.create(["generate"]).info
        self.client.run("CREATE TABLE keep (x int); INSERT INTO keep VALUES (1);", database=self.db)
        dump = self.dir / "x.dump"
        dump.write_bytes(b"irrelevant")
        self.ui.push("not-the-name")
        with self.assertRaises(UserAbort):
            self.ops.restore(info, dump)
        self.assertEqual(self.client.run("SELECT count(*) FROM keep;", database=self.db), "1")


class Postgres17Tests(_Tests, PostgresDockerBase):
    image = IMAGES[0]


class Postgres15Tests(_Tests, PostgresDockerBase):
    image = IMAGES[1]


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(docker_usable(), "docker is not available")
class ViewerLoginTests(PostgresDockerBase):
    """The restricted login of ``installer db`` against a real server."""

    image = IMAGES[0]

    def setUp(self) -> None:
        super().setUp()
        from installer.channel import HeadlessChannel
        from installer.database import (
            DatabaseManager,
            NetworkSpec,
            config_from_container,
        )

        self.manager = DatabaseManager(
            self.docker, HeadlessChannel(), self.log, self.dir / "database"
        )
        info = self.docker.inspect_container(self.fixture.name)
        self.config = config_from_container(info, 15432)
        self.assertIsInstance(self.config.networks[0], NetworkSpec)
        self.client.run(f"CREATE ROLE {self.user} LOGIN PASSWORD 'x1x1x1x1x1';")
        self.client.run(f"CREATE DATABASE {self.db} OWNER {self.user};")
        self.manager._apply_hba(self.client, self.config)
        self.manager._ensure_viewer(self.client, self.config)
        self.manager.sync_grants(self.client)
        self.manager.grant_connect(self.client)
        self.manager.verify_viewer(self.client)
        self.password = (self.dir / "database" / "viewer.password").read_text().strip()

    def tearDown(self) -> None:
        for sql in (
            f"DROP DATABASE IF EXISTS {self.db};",
            f"DROP ROLE IF EXISTS {self.user};",
        ):
            try:
                self.client.run(sql)
            except PostgresError:
                pass
        try:
            self.client.run("REASSIGN OWNED BY dbviewer TO postgres; DROP OWNED BY dbviewer;")
            self.client.run("DROP ROLE IF EXISTS dbviewer;")
        except PostgresError:
            pass

    def as_viewer(self, sql: str, database: str | None = None) -> tuple[int, str]:
        path = f"/tmp/.vw-{secrets.token_hex(4)}"
        line = f"127.0.0.1:5432:*:dbviewer:{self.password}\n"
        self.docker.exec(
            self.fixture.name, ["sh", "-c", f"umask 077; cat > {path}"], stdin=line.encode()
        )
        try:
            result = self.docker.exec(
                self.fixture.name,
                ["env", f"PGPASSFILE={path}", "psql", "-w", "-h", "127.0.0.1", "-U", "dbviewer",
                 "-d", database or self.db, "-X", "-q", "-tA", "-v", "ON_ERROR_STOP=1", "-c", sql],
            )  # fmt: skip
        finally:
            self.docker.exec(self.fixture.name, ["rm", "-f", path])
        return result.returncode, (result.stdout + result.stderr).decode()

    def test_the_viewer_lists_databases_and_tables(self) -> None:
        code, out = self.as_viewer("SELECT datname FROM pg_database;")
        self.assertEqual(code, 0, out)
        self.assertIn(self.db, out)
        code, out = self.as_viewer("SELECT tablename FROM pg_tables WHERE schemaname = 'public';")
        self.assertEqual(code, 0, out)

    def test_tables_of_other_owners_can_be_read_and_changed(self) -> None:
        self.client.run("CREATE ROLE old_owner LOGIN;")
        self.client.run("CREATE ROLE plain_owner LOGIN;")
        try:
            sql = (
                "CREATE TABLE by_admin (id int); INSERT INTO by_admin VALUES (1);"
                "SET ROLE plain_owner; CREATE TABLE by_plain (id int);"
            )
            self.client.run("GRANT CREATE ON SCHEMA public TO plain_owner;", database=self.db)
            self.client.run(sql, database=self.db)
            code, out = self.as_viewer("SELECT * FROM by_admin;")
            self.assertNotEqual(code, 0, "closed before the sync")
            self.client.run("ALTER ROLE old_owner CREATEDB;")
            self.client.run("ALTER TABLE by_admin OWNER TO old_owner;", database=self.db)
            result = self.manager.sync_objects(self.client)
            self.assertIn("old_owner", result.data_only)
            self.assertIn("plain_owner", result.members)
            for statement in (
                "SELECT * FROM by_admin;",
                "INSERT INTO by_admin VALUES (2);",
                "UPDATE by_admin SET id = 3;",
                "DELETE FROM by_admin;",
                "ALTER TABLE by_plain ADD COLUMN c int;",
                "DROP TABLE by_plain;",
            ):
                code, out = self.as_viewer(statement)
                self.assertEqual(code, 0, f"{statement}: {out}")
            code, out = self.as_viewer("ALTER TABLE by_admin ADD COLUMN c int;")
            self.assertNotEqual(code, 0)  # structure changes stay with the owner
            code, out = self.as_viewer("SET ROLE old_owner;")
            self.assertNotEqual(code, 0)  # and the role with CREATEDB is out of reach
        finally:
            self.client.run("DROP OWNED BY plain_owner, old_owner;", database=self.db)
            self.client.run("DROP ROLE plain_owner, old_owner;")

    def test_the_setup_works_when_postgres_is_closed_to_the_public(self) -> None:
        self.client.run("REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;")
        self.client.run("REVOKE CONNECT ON DATABASE postgres FROM dbviewer;")
        try:
            self.manager.grant_connect(self.client)
            self.manager.verify_viewer(self.client)
        finally:
            self.client.run("GRANT CONNECT ON DATABASE postgres TO PUBLIC;")

    def test_a_database_closed_to_the_public_is_opened_to_the_viewer(self) -> None:
        self.client.run(f"REVOKE CONNECT ON DATABASE {self.db} FROM PUBLIC;")
        self.client.run(f"REVOKE CONNECT ON DATABASE {self.db} FROM dbviewer;")
        self.client.run(f"REVOKE {self.user} FROM dbviewer;")  # not even through the owner
        code, out = self.as_viewer("SELECT 1;")
        self.assertNotEqual(code, 0)
        self.assertIn("CONNECT", out)
        self.assertEqual(self.manager.grant_connect(self.client), [self.db])
        code, out = self.as_viewer("SELECT 1;")
        self.assertEqual(code, 0, out)

    def test_the_viewer_can_work_on_the_tables_of_an_application(self) -> None:
        for sql in (
            "CREATE TABLE notes (id int, body text);",
            "INSERT INTO notes VALUES (1, 'a');",
            "UPDATE notes SET body = 'b';",
            "ALTER TABLE notes ADD COLUMN extra int;",
            "DELETE FROM notes;",
            "DROP TABLE notes;",
        ):
            code, out = self.as_viewer(sql)
            self.assertEqual(code, 0, f"{sql}: {out}")

    def test_the_viewer_can_alter_what_the_application_created(self) -> None:
        self.docker.exec(
            self.fixture.name,
            ["psql", "-U", "postgres", "-d", self.db, "-c",
             f"SET ROLE {self.user}; CREATE TABLE theirs (id int);"],
        )  # fmt: skip
        code, out = self.as_viewer("ALTER TABLE theirs ADD COLUMN c int; DROP TABLE theirs;")
        self.assertEqual(code, 0, out)

    def test_the_viewer_cannot_do_more_than_that(self) -> None:
        for sql in (
            "CREATE DATABASE other;",
            "CREATE ROLE intruder LOGIN;",
            "ALTER ROLE dbviewer SUPERUSER;",
            "COPY (SELECT 1) TO PROGRAM 'true';",
            "SET ROLE postgres;",
        ):
            code, out = self.as_viewer(sql)
            self.assertNotEqual(code, 0, sql)
            self.assertIn("ERROR", out, sql)

    def test_a_statement_is_cut_off_after_the_limit(self) -> None:
        code, out = self.as_viewer("SHOW statement_timeout;")
        self.assertEqual((code, out.strip()), (0, "1min"))

    def test_the_administrator_is_refused_over_the_network(self) -> None:
        result = self.docker.exec(
            self.fixture.name,
            ["psql", "-w", "-h", "127.0.0.1", "-U", "postgres", "-d", "postgres", "-c", "select 1"],
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("reject", (result.stdout + result.stderr).decode().lower())
        # the local socket (docker exec) keeps working
        self.assertEqual(self.client.run("SELECT 1;"), "1")

    def test_a_second_setup_does_not_stack_the_rules(self) -> None:
        self.manager._apply_hba(self.client, self.config)
        path = self.client.run("SHOW hba_file;")
        text = self.docker.exec(self.fixture.name, ["cat", path]).stdout.decode()
        self.assertEqual(text.count("# >>> installer-managed"), 1)

    def test_a_role_with_special_attributes_is_never_granted(self) -> None:
        self.client.run("CREATE ROLE powerful LOGIN CREATEDB;")
        self.client.run(f"CREATE DATABASE {self.db}_p OWNER powerful;")
        try:
            granted = self.manager.sync_grants(self.client)
            self.assertNotIn("powerful", granted)
        finally:
            self.client.run(f"DROP DATABASE {self.db}_p;")
            self.client.run("DROP ROLE powerful;")
