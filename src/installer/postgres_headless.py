"""Creating the application's database without a person at the keyboard.

The interactive creation (:meth:`PostgresOps.create`) asks for the server, the names and the
password. A script cannot answer, so this variant takes only what is unambiguous and needs a
person for everything else:

* the Postgres container: the only running one, or the one named with ``--db-container``;
* the network: the shared one, or the container's only network;
* database and role names: the defaults from ``deploy.json``, or the ones given;
* the password: always generated. It ends up in ``.env.production`` (mode 600); this variant
  has no vault, so it is not recorded there;
* a database or role that already exists is never reused: that needs a person.
"""

from __future__ import annotations

from dataclasses import dataclass

from .channel import Decision, NeedsHuman, Question
from .envfile import generate_secret
from .installer import DatabaseSetup
from .manifest import Manifest
from .postgres import (
    PASSWORD_BYTES,
    PG_PORT,
    PREFERRED_NETWORK,
    PostgresContainer,
    PostgresError,
    PostgresOps,
    PsqlClient,
    build_url,
    default_host,
    find_postgres_containers,
)
from .state import DatabaseInfo
from .validators import is_db_identifier


@dataclass(frozen=True)
class DatabaseChoices:
    container: str | None = None
    database: str | None = None
    user: str | None = None


class HeadlessPostgresOps(PostgresOps):
    def __init__(self, *args: object, choices: DatabaseChoices | None = None, **kwargs: object):
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._choices = choices or DatabaseChoices()

    def create(self, manifest: Manifest) -> DatabaseSetup:
        spec = manifest.database
        assert spec is not None
        containers = find_postgres_containers(self._docker)
        container = self._container(containers, spec.description)
        network = self._network(container)
        host = default_host(container, network)
        client = PsqlClient(self._docker, container.name, container.admin_user)

        database = self._choices.database or spec.default_database
        user = self._choices.user or spec.default_user
        for what, value in (("database", database), ("user", user)):
            if not is_db_identifier(value):
                raise PostgresError(f"{value!r} is not a usable {what} name.")
        taken = [
            kind
            for kind, exists in (
                ("database", client.database_exists(database)),
                ("user", client.role_exists(user)),
            )
            if exists
        ]
        if taken:
            raise NeedsHuman(
                Question(
                    Decision.DATABASE_CHOICE,
                    f"Already exists in Postgres: {' and '.join(taken)} ({database} / {user}); "
                    "an unattended installation never reuses existing objects.",
                    hint="Give other names with --db-name and --db-user, or install from the menu.",
                )
            )

        password = generate_secret(PASSWORD_BYTES)
        self._log.redactor.register(password)
        encryption = client.password_encryption()
        self._provision(client, encryption, database, user, password, True, True)
        client.check_login(host, database, user, password)
        self._channel.notify(
            "The database password is only in .env.production (not in the vault).",
            title="Database",
        )

        url = build_url(
            spec.url_template, user=user, password=password, host=host, port=PG_PORT,
            database=database,
        )  # fmt: skip
        self._log.redactor.register(url)
        info = DatabaseInfo(
            container=container.name,
            network=network,
            host=host,
            name=database,
            user=user,
            admin_user=container.admin_user,
        )
        self._log.info(f"Database ready: {database} ({user}) in container {info.container}.")
        return DatabaseSetup(info, {spec.url_env: url})

    def _container(
        self, containers: list[PostgresContainer], description: str
    ) -> PostgresContainer:
        if not containers:
            raise PostgresError(
                "No running Postgres container found. The installation needs a database"
                + (f": {description}" if description else ".")
            )
        wanted = self._choices.container
        if wanted is not None:
            found = next((c for c in containers if c.name == wanted), None)
            if found is None:
                raise PostgresError(f"The Postgres container {wanted} is not running.")
            return found
        if len(containers) == 1:
            return containers[0]
        names = ", ".join(c.name for c in containers)
        raise NeedsHuman(
            Question(
                Decision.DATABASE_CHOICE,
                f"There are several Postgres containers ({names}); one has to be chosen.",
                hint="Pass --db-container <name>.",
            )
        )

    @staticmethod
    def _network(container: PostgresContainer) -> str:
        networks = list(container.networks)
        if not networks:
            raise PostgresError(f"The container {container.name} is not on any network.")
        if PREFERRED_NETWORK in networks:
            return PREFERRED_NETWORK
        if len(networks) == 1:
            return networks[0]
        raise NeedsHuman(
            Question(
                Decision.DATABASE_CHOICE,
                f"The container {container.name} is on several networks "
                f"({', '.join(networks)}); one has to be chosen.",
                hint="Install from the menu.",
            )
        )
