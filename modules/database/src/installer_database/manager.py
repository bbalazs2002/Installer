"""The shared Postgres container: the installer owns it (``installer database ...``, menu *Database*).

Until 0.5.0 the installer only *used* a Postgres container that somebody had started by hand.
Now it keeps the container's definition in ``<installer-dir>/database/`` (a compose file it
writes, ``compose.env`` with the administrator password, ``database.json``), can take over a
container that already runs (it is recreated with the same data volume, after a full dump),
publishes the server on ``127.0.0.1:<port>`` and keeps a restricted login for tools outside
Docker:

* ``dbviewer`` may log in from outside the container, the administrator may not (``pg_hba``
  ``reject``; ``docker exec`` through the local socket keeps working);
* ``dbviewer`` cannot create databases or roles, is not a superuser, and every statement has
  a time limit; it is a *member of the roles that own the application databases*, which is what
  lets it create, change and drop their tables and rows.

Everything that touches the container goes through :class:`~installer.postgres.PsqlClient`
(SQL on stdin) or ``docker exec`` with the script on the command line and the data on stdin.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from installer.channel import Channel, Decision, Option, Question
from installer.docker import ContainerInfo, Docker, DockerError, HelperMount, MountInfo
from installer.envfile import SECRET_FILE_MODE, generate_secret, update_env_file
from installer.errors import InstallerError
from installer.fsutil import atomic_write_text
from installer.logging_ import Logger
from installer.volumemigrate import MigrationError, check_link, check_target, copy_into

from .postgres import (
    PASSWORD_BYTES,
    PREFERRED_NETWORK,
    VIEWER_ROLE,
    PostgresError,
    PsqlClient,
    find_postgres_containers,
    password_clause,
    quote_ident,
    quote_literal,
)

DB_PROJECT = "installer-db"
SERVICE = "postgres"
PORT_RANGE = range(15432, 15500)
DATA_DIR_IN_CONTAINER = "/var/lib/postgresql/data"
FRESH_CONTAINER = "shared-postgres"
# The data lives in <installer folder>/database/data. The server's files go one level deeper
# (PGDATA), so a mount point's own lost+found directory cannot get in the way of initdb.
DATA_SUBDIR = "pgdata"
PGDATA_IN_CONTAINER = f"{DATA_DIR_IN_CONTAINER}/{DATA_SUBDIR}"
MIGRATE_WORD = "MIGRATE"
FRESH_ALIAS = "postgres"
MARK_BEGIN = "# >>> installer-managed (installer db setup)"  # kept: marks existing pg_hba files
MARK_END = "# <<< installer-managed"
VIEWER_ROLE_NOTE = (
    f"User {VIEWER_ROLE}, host 127.0.0.1 and the published port (see Status). It can read the "
    "database list and the tables, and run SQL; it cannot create databases or roles."
)
RECREATE_WORD = "RECREATE"
STOP_WORD = "STOP"
READY_TIMEOUT = 90.0
VIEWER_LIMITS = (
    ("statement_timeout", "60s"),
    ("lock_timeout", "10s"),
    ("idle_in_transaction_session_timeout", "5min"),
)
VIEWER_CONNECTIONS = 5
# Variables of the old container that are carried over into the new definition.
_CARRY_PREFIXES = ("POSTGRES_", "PG", "TZ")
_SECRET_ENV = "POSTGRES_PASSWORD"


class DatabaseError(InstallerError):
    """Managing the database container failed."""


# ------------------------------------------------------------------------------ config


@dataclass(frozen=True)
class NetworkSpec:
    name: str
    aliases: tuple[str, ...] = ()
    external: bool = True


@dataclass(frozen=True)
class DatabaseConfig:
    """What the installer knows about the container it manages (no secrets)."""

    container: str
    image: str
    admin_user: str
    port: int
    networks: tuple[NetworkSpec, ...]
    mounts: tuple[MountInfo, ...]
    # False for the data volume that the installer itself creates (a fresh installation)
    volume_external: bool = True
    command: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)  # non-secret variables carried over
    has_password: bool = False  # POSTGRES_PASSWORD is in compose.env

    @property
    def host(self) -> str:
        """The name other containers use for the server (first alias of the first network)."""
        first = self.networks[0] if self.networks else NetworkSpec("")
        return first.aliases[0] if first.aliases else self.container

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_json(data: dict[str, Any]) -> DatabaseConfig:
        try:
            return DatabaseConfig(
                container=str(data["container"]),
                image=str(data["image"]),
                admin_user=str(data["admin_user"]),
                port=int(data["port"]),
                networks=tuple(
                    NetworkSpec(str(n["name"]), tuple(n.get("aliases", ())), bool(n["external"]))
                    for n in data["networks"]
                ),
                mounts=tuple(
                    MountInfo(
                        str(m["kind"]),
                        str(m["source"]),
                        str(m["destination"]),
                        bool(m.get("read_only", False)),
                    )
                    for m in data["mounts"]
                ),
                volume_external=bool(data.get("volume_external", True)),
                command=tuple(data.get("command", ())),
                env={str(k): str(v) for k, v in dict(data.get("env", {})).items()},
                has_password=bool(data.get("has_password", False)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DatabaseError(f"database.json is damaged ({exc!r}).") from exc


def config_from_container(info: ContainerInfo, port: int) -> DatabaseConfig:
    """The definition of an existing container (what ``setup`` takes over)."""
    env = {
        key: value
        for key, value in info.env.items()
        if key.startswith(_CARRY_PREFIXES) and key != _SECRET_ENV
    }
    networks = []
    for name, aliases in info.networks.items():
        if name in ("bridge", "host", "none"):
            continue  # the default networks cannot be declared in a compose file
        # the container's id and its own name are aliases Docker adds by itself
        own = tuple(a for a in aliases if a != info.name and not _looks_like_id(a))
        networks.append(NetworkSpec(name, own, True))
    command = info.command if info.command and info.command != ("postgres",) else ()
    return DatabaseConfig(
        container=info.name,
        image=info.image,
        admin_user=info.env.get("POSTGRES_USER") or "postgres",
        port=port,
        networks=tuple(networks),
        mounts=info.mounts,
        command=command,
        env=env,
        has_password=_SECRET_ENV in info.env,
    )


def fresh_config(image: str, port: int, data_dir: Path) -> DatabaseConfig:
    return DatabaseConfig(
        container=FRESH_CONTAINER,
        image=image,
        admin_user="postgres",
        port=port,
        networks=(NetworkSpec(PREFERRED_NETWORK, (FRESH_ALIAS,), external=False),),
        mounts=(MountInfo("bind", str(data_dir), DATA_DIR_IN_CONTAINER),),
        volume_external=False,
        env={"PGDATA": PGDATA_IN_CONTAINER},
        has_password=True,
    )


def _looks_like_id(alias: str) -> bool:
    return len(alias) == 12 and all(c in "0123456789abcdef" for c in alias)


def _q(value: str) -> str:
    """A YAML double-quoted scalar (JSON strings are valid YAML)."""
    return json.dumps(value, ensure_ascii=False)


def render_compose(config: DatabaseConfig) -> str:
    """The compose file of the database project."""
    lines = [
        "# Written by the installer (installer modules install database). Changes are overwritten.",
        f"name: {DB_PROJECT}",
        "services:",
        f"  {SERVICE}:",
        f"    image: {_q(config.image)}",
        f"    container_name: {_q(config.container)}",
        "    restart: unless-stopped",
        "    environment:",
        f"      POSTGRES_USER: {_q(config.admin_user)}",
    ]
    for key, value in sorted(config.env.items()):
        if key != "POSTGRES_USER":
            lines.append(f"      {key}: {_q(value)}")
    if config.has_password:
        lines.append("      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}")
    if config.command:
        lines.append(f"    command: {json.dumps(list(config.command), ensure_ascii=False)}")
    lines += [
        "    ports:",
        f'      - "127.0.0.1:{config.port}:5432"',
        "    volumes:",
    ]
    volumes: list[str] = []
    for mount in config.mounts:
        suffix = ":ro" if mount.read_only else ""
        lines.append(f"      - {_q(f'{mount.source}:{mount.destination}{suffix}')}")
        if mount.kind == "volume":
            volumes.append(mount.source)
    lines.append("    networks:")
    for net in config.networks:
        if net.aliases:
            lines.append(f"      {_q(net.name)}:")
            lines.append(f"        aliases: {json.dumps(list(net.aliases))}")
        else:
            lines.append(f"      {_q(net.name)}: {{}}")
    test = json.dumps(["CMD-SHELL", f"pg_isready -U {config.admin_user}"])
    lines += [
        "    healthcheck:",
        f"      test: {test}",
        "      interval: 10s",
        "      timeout: 5s",
        "      retries: 6",
    ]
    if volumes:
        lines.append("volumes:")
        for name in volumes:
            if config.volume_external:
                lines += [f"  {_q(name)}:", "    external: true"]
            else:
                lines += [f"  {_q(name)}:", f"    name: {_q(name)}"]
    lines.append("networks:")
    for net in config.networks:
        lines.append(f"  {_q(net.name)}:")
        lines.append(f"    name: {_q(net.name)}")
        if net.external:
            lines.append("    external: true")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------ status


@dataclass(frozen=True)
class DatabaseStatus:
    managed: bool
    container: str | None = None
    state: str = "not found"  # running, exited, ... or "not found"
    health: str = ""
    image: str = ""
    version: str = ""
    port: int | None = None
    port_open: bool | None = None
    databases: tuple[dict[str, object], ...] = ()
    connections: int | None = None
    viewer: str = "not set up"  # ok, missing, not set up
    ungranted: tuple[str, ...] = ()  # owners the viewer is not a member of (and may not be)
    hba: bool = False
    data: str = ""  # where the server's files are
    note: str = ""

    def to_json(self) -> dict[str, object]:
        return asdict(self)

    def text(self) -> str:
        if self.container is None:
            return f"No Postgres container found. {self.note}".strip()
        lines = [
            f"{self.container}  ({'managed by the installer' if self.managed else 'NOT managed'})",
            f"  state:       {self.state}" + (f" ({self.health})" if self.health else ""),
            f"  image:       {self.image}"
            + (f"  (Postgres {self.version})" if self.version else ""),
        ]
        if self.port is not None:
            reach = {True: "reachable", False: "not reachable", None: ""}[self.port_open]
            lines.append(f"  localhost:   127.0.0.1:{self.port} {reach}".rstrip())
        else:
            lines.append("  localhost:   not published")
        if self.connections is not None:
            lines.append(f"  connections: {self.connections}")
        if self.data:
            lines.append(f"  data:        {self.data}")
        lines.append(f"  viewer ({VIEWER_ROLE}): {self.viewer}")
        if self.ungranted:
            lines.append("    no access to the data of: " + ", ".join(self.ungranted))
        if self.managed and not self.hba:
            lines.append(
                "  access rules (pg_hba): not set - run 'installer modules install database'"
            )
        if self.databases:
            lines.append("  databases:")
            for row in self.databases:
                size = row["sizeBytes"]
                text = f"{size / 2**20:.1f} MB" if isinstance(size, int) else "?"
                lines.append(f"    {row['name']}  {text}")
        if self.note:
            lines.append(f"  note: {self.note}")
        return "\n".join(lines)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


def _default_port_in_use(port: int) -> bool:
    return _port_open(port)


@dataclass(frozen=True)
class ObjectSync:
    members: tuple[str, ...]  # plain roles that own objects: the viewer is a member of them
    data_only: tuple[str, ...]  # special roles: data rights only, no ALTER/DROP


@dataclass(frozen=True)
class SetupResult:
    config: DatabaseConfig
    notes: tuple[str, ...]
    viewer_created: bool

    def text(self) -> str:
        return "\n".join(self.notes)


class DatabaseManager:
    """Everything about the shared database container."""

    def __init__(
        self,
        docker: Docker,
        channel: Channel,
        log: Logger,
        directory: Path,
        *,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
        port_in_use: Callable[[int], bool] = _default_port_in_use,
        probe: Callable[[int], bool] = _port_open,
    ) -> None:
        import time

        self._docker = docker
        self._channel = channel
        self._log = log
        self.directory = directory
        self._clock = clock
        self._sleep = sleep or time.sleep
        self._monotonic = monotonic or time.monotonic
        self._port_in_use = port_in_use
        self._probe = probe

    # ------------------------------------------------------------------------- files

    @property
    def config_file(self) -> Path:
        return self.directory / "database.json"

    @property
    def compose_file(self) -> Path:
        return self.directory / "docker-compose.yml"

    @property
    def env_file(self) -> Path:
        return self.directory / "compose.env"

    @property
    def viewer_file(self) -> Path:
        return self.directory / "viewer.password"

    @property
    def dumps_dir(self) -> Path:
        return self.directory / "dumps"

    @property
    def data_dir(self) -> Path:
        """Where the server's data belongs: a plain directory, or a link / mount point."""
        return self.directory.absolute() / "data"

    def load_config(self) -> DatabaseConfig | None:
        try:
            raw = json.loads(self.config_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise DatabaseError(f"{self.config_file} cannot be read: {exc}") from exc
        return DatabaseConfig.from_json(raw)

    def _write_definition(self, config: DatabaseConfig, password: str | None) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        if password is not None:
            update_env_file(self.env_file, {_SECRET_ENV: password})
            self._log.redactor.register(password)
        elif not self.env_file.exists():
            atomic_write_text(self.env_file, "", SECRET_FILE_MODE)
        atomic_write_text(self.compose_file, render_compose(config), 0o640)
        atomic_write_text(self.config_file, json.dumps(config.to_json(), indent=2) + "\n", 0o640)

    # ------------------------------------------------------------------------ status

    def status(self) -> DatabaseStatus:
        config = self.load_config()
        if config is not None:
            status = self._status_of(config.container, config.admin_user, config.port, True)
            return DatabaseStatus(**{**asdict(status), "data": self.data_location(config)})
        found = find_postgres_containers(self._docker)
        if not found:
            return DatabaseStatus(
                managed=False,
                note="Run 'installer modules install database --image postgres:<version>'.",
            )
        first = found[0]
        status = self._status_of(first.name, first.admin_user, None, False)
        extra = (
            f"{len(found)} Postgres containers run; the first is shown. " if len(found) > 1 else ""
        )
        return DatabaseStatus(
            **{
                **asdict(status),
                "note": extra
                + "Run 'installer modules install database' to let the installer manage it.",
            }
        )

    def _status_of(self, name: str, admin: str, port: int | None, managed: bool) -> DatabaseStatus:
        try:
            info = self._docker.inspect_container(name)
        except DockerError:
            return DatabaseStatus(
                managed=managed, container=name, note="The container does not exist."
            )
        published = _loopback_port(info)
        base: dict[str, Any] = {
            "managed": managed,
            "container": name,
            "state": info.state,
            "health": info.health,
            "image": info.image,
            "port": port if port is not None else published,
        }
        if info.state != "running":
            return DatabaseStatus(**base)
        if base["port"] is not None:
            base["port_open"] = self._probe(base["port"])
        client = PsqlClient(self._docker, name, admin)
        try:
            base["version"] = client.run("SHOW server_version;")
            rows = client.run(
                "SELECT datname, pg_database_size(datname) FROM pg_database "
                "WHERE NOT datistemplate ORDER BY 1;"
            )
            base["databases"] = tuple(_database_row(line) for line in rows.splitlines() if line)
            base["connections"] = int(
                client.run("SELECT count(*) FROM pg_stat_activity WHERE datname IS NOT NULL;") or 0
            )
            if client.role_exists(VIEWER_ROLE):
                base["viewer"] = "ok"
                base["ungranted"] = tuple(self._owners_without_access(client))
                base["hba"] = self._hba_present(client)
            else:
                base["viewer"] = "missing" if managed else "not set up"
                base["hba"] = self._hba_present(client)
        except (PostgresError, ValueError) as exc:
            base["note"] = str(exc)
        return DatabaseStatus(**base)

    def _owners_without_access(self, client: PsqlClient) -> list[str]:
        sql = (
            "SELECT DISTINCT r.rolname FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba "
            f"WHERE NOT d.datistemplate AND r.rolname <> {quote_literal(VIEWER_ROLE)} "
            f"AND NOT pg_has_role({quote_literal(VIEWER_ROLE)}, r.oid, 'MEMBER') ORDER BY 1;"
        )
        return [line for line in client.run(sql).splitlines() if line]

    def _hba_present(self, client: PsqlClient) -> bool:
        path = client.run("SHOW hba_file;")
        result = self._docker.exec(client.container, ["grep", "-q", MARK_BEGIN, path], timeout=30)
        return result.returncode == 0

    # ------------------------------------------------------------------------- setup

    def setup(
        self,
        *,
        port: int | None = None,
        image: str | None = None,
        pull_image: bool = False,
        container: str | None = None,
    ) -> SetupResult:
        existing = self.load_config()
        if existing is not None:
            return self._reconcile(existing, port)
        config = self._decide(port, image, container)
        notes: list[str] = []
        if not config.volume_external:  # nothing runs yet: a fresh container
            self._ensure_image(config.image, pull_image)
            self._prepare_data_dir()
            self._write_definition(config, generate_secret(PASSWORD_BYTES))
            self._start_new(config)
            notes.append(f"A new database container {config.container} was created.")
        else:
            self._adopt(config, notes)
        return self._finish(config, notes)

    def _decide(self, port: int | None, image: str | None, container: str | None) -> DatabaseConfig:
        chosen_port = self._choose_port(port)
        found = find_postgres_containers(self._docker)
        if container is not None:
            matches = [c for c in found if c.name == container]
            if not matches:
                raise DatabaseError(f"There is no running Postgres container called {container}.")
            found = matches
        if len(found) > 1:
            options = [Option(c.name, f"{c.name} ({c.image})") for c in found]
            name = self._channel.choose(
                Question(
                    Decision.DATABASE_CHOICE,
                    "Several Postgres containers run: which one is the shared database?",
                    title="Database",
                    hint="Pass --container NAME.",
                ),
                options,
                safe=None,
            )
        elif found:
            name = found[0].name
        else:
            if image is None:
                raise DatabaseError(
                    "No Postgres container is running. To create one pass --image "
                    "(for example postgres:16)."
                )
            return fresh_config(image, chosen_port, self.data_dir)
        return config_from_container(self._docker.inspect_container(name), chosen_port)

    def _choose_port(self, wanted: int | None) -> int:
        if wanted is not None:
            if not 1024 <= wanted <= 65535:
                raise DatabaseError("The port must be between 1024 and 65535.")
            if self._port_in_use(wanted):
                raise DatabaseError(f"The port {wanted} is already in use.")
            return wanted
        for candidate in PORT_RANGE:
            if not self._port_in_use(candidate):
                return candidate
        raise DatabaseError(
            f"No free port in {PORT_RANGE.start}-{PORT_RANGE.stop - 1}. Pass --port."
        )

    def _ensure_image(self, image: str, pull: bool) -> None:
        if self._docker.image_exists(image):
            return
        if not pull:
            raise DatabaseError(
                f"The image {image} is not on this server. Pull it yourself, or pass "
                "--pull-image to let the installer download it (the only image the "
                "installer ever downloads)."
            )
        self._channel.notify(f"Downloading {image} ...", title="Database")
        try:
            self._docker.pull_image(image)
        except DockerError as exc:
            raise DatabaseError(str(exc)) from exc

    def _adopt(self, config: DatabaseConfig, notes: list[str]) -> None:
        """Recreate the running container from the installer's definition (same data)."""
        old = config.container
        dump = self._dump_all(config)
        notes.append(f"A full dump was saved: {dump}")
        question = Question(
            Decision.CONFIRM_PLAN,
            f"The container {old} ({config.image}) will be stopped and recreated from the "
            "installer's definition with the same data volume. Every application loses its "
            "database connection for a moment.\n\nType RECREATE to continue.",
            title="Take over the database",
            expected=RECREATE_WORD,
            hint="Pass --confirm RECREATE.",
        )
        if not self._channel.ask(question):
            raise InstallerError("The takeover was declined; nothing was changed.")
        password = _existing_password(self._docker.inspect_container(old))
        self._write_definition(config, password)
        replaced = f"{old}-replaced-{self._clock().strftime('%Y%m%d%H%M%S')}"
        try:
            self._docker.stop_container(old)
            self._docker.rename_container(old, replaced)
        except DockerError as exc:
            raise DatabaseError(f"Stopping the old container failed: {exc}") from exc
        try:
            self._start_new(config)
        except (DockerError, DatabaseError) as exc:
            self._undo_adopt(config, old, replaced)
            raise DatabaseError(
                f"The new container did not start ({exc}). The old one was started again."
            ) from exc
        notes.append(
            f"The old container is kept, stopped, as {replaced}. Remove it with "
            f"'docker rm {replaced}' once everything works."
        )

    def _undo_adopt(self, config: DatabaseConfig, old: str, replaced: str) -> None:
        docker = self._docker
        steps: list[Callable[[], None]] = [
            lambda: docker.compose_stop(DB_PROJECT, self.compose_file, self.env_file),
            lambda: docker.remove_container(old),
            lambda: docker.rename_container(replaced, old),
            lambda: docker.start_container(old),
        ]
        for step in steps:
            try:
                step()
            except DockerError as exc:
                self._log.error(f"Undoing the takeover: {exc}")

    def _dump_all(self, config: DatabaseConfig) -> Path:
        self.dumps_dir.mkdir(parents=True, exist_ok=True)
        stamp = self._clock().strftime("%Y%m%d-%H%M%S")
        path = self.dumps_dir / f"dumpall-{stamp}.sql"
        path.touch(mode=0o600)
        try:
            result = self._docker.exec(
                config.container,
                ["pg_dumpall", "-U", config.admin_user],
                stdout_to=path,
                timeout=3600,
            )
        except DockerError as exc:
            raise DatabaseError(f"The safety dump failed: {exc}") from exc
        if result.returncode != 0 or path.stat().st_size == 0:
            raise DatabaseError("The safety dump (pg_dumpall) failed; nothing was changed.")
        for old in self.dumps_dir.glob("dumpall-*.sql"):  # only the newest dump is kept
            if old != path:
                old.unlink(missing_ok=True)
        return path

    def _start_new(self, config: DatabaseConfig) -> None:
        try:
            self._docker.compose_up(DB_PROJECT, self.compose_file, self.env_file)
        except DockerError as exc:
            raise DatabaseError(str(exc)) from exc
        self._wait_ready(config)

    def _wait_ready(self, config: DatabaseConfig) -> None:
        deadline = self._monotonic() + READY_TIMEOUT
        while True:
            try:
                result = self._docker.exec(
                    config.container, ["pg_isready", "-U", config.admin_user], timeout=15
                )
                if result.returncode == 0:
                    return
            except DockerError:
                pass
            if self._monotonic() >= deadline:
                raise DatabaseError("The database did not become ready in time.")
            self._sleep(1.0)

    def _reconcile(self, config: DatabaseConfig, port: int | None) -> SetupResult:
        notes = ["The installer already manages the database container."]
        if port is not None and port != config.port:
            if self._port_in_use(port):
                raise DatabaseError(f"The port {port} is already in use.")
            config = DatabaseConfig(**{**_fields(config), "port": port})
            self._write_definition(config, None)
            self._start_new(config)
            notes.append(f"The port is now 127.0.0.1:{port}.")
        else:
            try:
                info = self._docker.inspect_container(config.container)
            except DockerError:
                info = None
            if info is None or info.state != "running":
                self._start_new(config)
                notes.append("The container was started.")
        return self._finish(config, notes)

    # ------------------------------------------------------------------ data location

    def _prepare_data_dir(self) -> None:
        """Make sure ``database/data`` exists (a link or mount point put there by hand is
        used as it is; a link to a missing directory is explained, never replaced)."""
        try:
            check_link(self.data_dir)
        except MigrationError as exc:
            raise DatabaseError(str(exc)) from exc
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _data_mount(self, config: DatabaseConfig) -> MountInfo | None:
        for mount in config.mounts:
            if mount.destination == DATA_DIR_IN_CONTAINER:
                return mount
        return None

    def data_in_place(self, config: DatabaseConfig) -> bool:
        """True if the server's data is in ``database/data`` (a link there counts)."""
        mount = self._data_mount(config)
        return mount is not None and mount.kind == "bind" and Path(mount.source) == self.data_dir

    def data_location(self, config: DatabaseConfig) -> str:
        """One line for the status: where the data is, and what to do if that is not
        the installer's folder."""
        mount = self._data_mount(config)
        if mount is None:
            return "the data mount was not found"
        if self.data_in_place(config):
            try:
                real = self.data_dir.resolve()
                free = shutil.disk_usage(real).free
            except OSError:
                return str(self.data_dir)
            where = f"{self.data_dir}" + (f" -> {real}" if real != self.data_dir else "")
            return f"{where} ({free / 2**30:.1f} GB free)"
        kind = "Docker volume" if mount.kind == "volume" else "directory"
        return (
            f"{kind} {mount.source}, outside the installer's folder - "
            "run 'installer database migrate-data' to move it to " + str(self.data_dir)
        )

    def migrate_data(self) -> str:
        """Copy the server's data into ``database/data`` and run the container from there.

        A full dump is made first, the container is stopped for the copy, and the old volume
        or directory stays where it is (the installer never deletes it).
        """
        config = self._require_config()
        mount = self._data_mount(config)
        if mount is None:
            raise DatabaseError(
                f"The container has no mount at {DATA_DIR_IN_CONTAINER}; its data cannot be "
                "moved by the installer."
            )
        if self.data_in_place(config):
            return f"The data is already in {self.data_dir}."
        pgdata = config.env.get("PGDATA", DATA_DIR_IN_CONTAINER)
        if pgdata.rstrip("/") != DATA_DIR_IN_CONTAINER:
            raise DatabaseError(
                f"The server uses PGDATA={pgdata}, which the installer does not move. Move the "
                "data by hand and set up the container again."
            )
        try:
            check_link(self.data_dir)
            check_target(self.data_dir / DATA_SUBDIR)
        except MigrationError as exc:
            raise DatabaseError(str(exc)) from exc
        info = self._docker.inspect_container(config.container)
        if info.state != "running":
            raise DatabaseError(
                "Start the database first ('installer database start'): the safety dump needs it."
            )
        dump = self._dump_all(config)
        if not self._channel.ask(
            Question(
                Decision.CONFIRM_PLAN,
                f"The data of {config.container} ({mount.source}) is copied to "
                f"{self.data_dir / DATA_SUBDIR}. The database is stopped for the copy, so "
                "every application loses its connection for a while. The old data stays "
                f"where it is. A full dump was saved: {dump}\n\nType {MIGRATE_WORD} to continue.",
                title="Move the database data",
                expected=MIGRATE_WORD,
                hint=f"Pass --confirm {MIGRATE_WORD}.",
            )
        ):
            raise InstallerError("Not moved; nothing was changed.")
        self._prepare_data_dir()
        docker = self._docker
        try:
            docker.compose_stop(DB_PROJECT, self.compose_file, self.env_file)
        except DockerError as exc:
            raise DatabaseError(f"Stopping the database failed: {exc}") from exc
        try:
            copy_into(docker, config.image, mount.source, self.data_dir, subdir=DATA_SUBDIR)
        except (MigrationError, DockerError) as exc:
            self._restart_old(config)
            raise DatabaseError(f"{exc} The database was started again as it was.") from exc
        moved = DatabaseConfig(
            **{
                **_fields(config),
                "mounts": tuple(
                    MountInfo("bind", str(self.data_dir), DATA_DIR_IN_CONTAINER)
                    if m is mount
                    else m
                    for m in config.mounts
                ),
                "env": {**config.env, "PGDATA": PGDATA_IN_CONTAINER},
            }
        )
        self._write_definition(moved, None)
        try:
            self._start_new(moved)
        except (DockerError, DatabaseError) as exc:
            self._write_definition(config, None)
            self._restart_old(config)
            raise DatabaseError(
                f"The database did not start from the new place ({exc}). It runs from the "
                "old data again."
            ) from exc
        return (
            f"The data is now in {self.data_dir / DATA_SUBDIR}. The old "
            f"{'volume' if mount.kind == 'volume' else 'directory'} {mount.source} was not "
            "touched; remove it yourself when everything works"
            + (f" ('docker volume rm {mount.source}')." if mount.kind == "volume" else ".")
        )

    def _restart_old(self, config: DatabaseConfig) -> None:
        try:
            self._start_new(config)
        except (DockerError, DatabaseError) as exc:
            self._log.error(f"Starting the database again failed: {exc}")

    # ------------------------------------------------------------------ viewer and hba

    def _finish(self, config: DatabaseConfig, notes: list[str]) -> SetupResult:
        client = PsqlClient(self._docker, config.container, config.admin_user)
        self._apply_hba(client, config)
        created = self._ensure_viewer(client, config)
        granted = self.sync_grants(client)
        if granted:
            notes.append("The viewer was given access to: " + ", ".join(granted) + ".")
        connect = self.grant_connect(client)
        if connect:
            notes.append("The viewer was allowed to connect to: " + ", ".join(connect) + ".")
        objects = self.sync_objects(client)
        if objects.data_only:
            notes.append(
                "Tables owned by "
                + ", ".join(objects.data_only)
                + " are open to the viewer for reading and changing rows, but not for ALTER "
                "(that needs the owner, and these roles must not be usable by the viewer)."
            )
        self.verify_viewer(client)  # only now: before the grants it may not be allowed in
        notes.append(f"Reachable from this server at 127.0.0.1:{config.port}.")
        notes.append(
            f"Outside login: user {VIEWER_ROLE}; the password is in {self.viewer_file} "
            "('installer database viewer-password'). The administrator cannot log in from outside."
        )
        return SetupResult(config, tuple(notes), created)

    def _apply_hba(self, client: PsqlClient, config: DatabaseConfig) -> None:
        admin, viewer = config.admin_user, VIEWER_ROLE
        block = "\n".join(
            [
                MARK_BEGIN,
                f"host all {admin} 0.0.0.0/0 reject",
                f"host all {admin} ::/0 reject",
                f"host all {viewer} 0.0.0.0/0 scram-sha-256",
                f"host all {viewer} ::/0 scram-sha-256",
                MARK_END,
                "",
            ]
        )
        path = client.run("SHOW hba_file;")
        script = (
            'f="$1"; tmp="$f.installer"; '
            f'{{ cat; sed "/^{MARK_BEGIN.replace("/", chr(92) + "/")}/,/^{MARK_END}/d" "$f"; }} '
            '> "$tmp" && cat "$tmp" > "$f"; rc=$?; rm -f "$tmp"; exit $rc'
        )
        try:
            result = self._docker.exec(
                client.container, ["sh", "-c", script, "sh", path], stdin=block.encode(), timeout=60
            )
        except DockerError as exc:
            raise DatabaseError(f"Writing pg_hba.conf failed: {exc}") from exc
        if result.returncode != 0:
            raise DatabaseError("Writing pg_hba.conf failed.")
        client.run("SELECT pg_reload_conf();")

    def _ensure_viewer(self, client: PsqlClient, config: DatabaseConfig) -> bool:
        viewer = quote_ident(VIEWER_ROLE)
        existed = client.role_exists(VIEWER_ROLE)
        password = self._read_viewer_password()
        if password is None or not existed:
            password = password or generate_secret(PASSWORD_BYTES)
            self._store_viewer_password(password)
        self._log.redactor.register(password)
        clause = password_clause(password, client.password_encryption())
        statements = [
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = "
            f"{quote_literal(VIEWER_ROLE)}) THEN CREATE ROLE {viewer} LOGIN; END IF; END $$;",
            f"ALTER ROLE {viewer} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
            f"NOBYPASSRLS CONNECTION LIMIT {VIEWER_CONNECTIONS} PASSWORD {clause};",
        ]
        statements += [
            f"ALTER ROLE {viewer} SET {name} = {quote_literal(value)};"
            for name, value in VIEWER_LIMITS
        ]
        client.run("\n".join(statements))
        return not existed

    def verify_viewer(self, client: PsqlClient) -> None:
        """Log in as the viewer over TCP on the loopback address (``pg_hba`` and SCRAM apply)."""
        password = self._read_viewer_password()
        if password is None:
            raise DatabaseError("There is no viewer password to test.")
        # the ``postgres`` database if the viewer may enter it, else any database it may enter
        sql = (
            "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate "
            f"AND has_database_privilege({quote_literal(VIEWER_ROLE)}, oid, 'CONNECT') "
            "ORDER BY (datname = 'postgres') DESC, datname LIMIT 1;"
        )
        database = client.run(sql)
        if not database:
            raise DatabaseError(
                f"The viewer {VIEWER_ROLE} has no database it may connect to; "
                "run 'installer modules install database' again."
            )
        client.check_login("127.0.0.1", database, VIEWER_ROLE, password)

    def sync_grants(self, client: PsqlClient) -> list[str]:
        """Make the viewer a member of every plain role that owns a database.

        Roles with a special attribute (superuser, createdb, createrole, replication) are never
        granted: membership would let the viewer ``SET ROLE`` into them.
        """
        sql = (
            "SELECT DISTINCT r.rolname FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba "
            "WHERE NOT d.datistemplate AND NOT r.rolsuper AND NOT r.rolcreaterole "
            "AND NOT r.rolcreatedb AND NOT r.rolreplication "
            f"AND r.rolname <> {quote_literal(VIEWER_ROLE)} "
            f"AND NOT pg_has_role({quote_literal(VIEWER_ROLE)}, r.oid, 'MEMBER') ORDER BY 1;"
        )
        owners = [line for line in client.run(sql).splitlines() if line]
        if owners:
            viewer = quote_ident(VIEWER_ROLE)
            client.run("\n".join(f"GRANT {quote_ident(o)} TO {viewer};" for o in owners))
        return owners

    def sync_objects(self, client: PsqlClient) -> ObjectSync:
        """Give the viewer the data of every table, whoever owns it.

        The roles that own the databases are not always the roles that own the tables (a database
        restored by the administrator, an older application with another role, ...), and then
        ``SELECT`` fails with "permission denied for table". So in every database the owners of
        the tables, views, sequences and schemas are looked at:

        * a plain role: the viewer becomes a member (that includes ``ALTER`` and ``DROP``);
        * a role with a special attribute (superuser, createdb, createrole, replication), which
          the viewer must never be able to become: the viewer gets the data rights on the
          schemas where that role owns something, now and for what that role creates later
          (``ALTER TABLE`` stays with the owner).
        """
        viewer = quote_ident(VIEWER_ROLE)
        members: set[str] = set()
        data_only: set[str] = set()
        databases = client.run(
            "SELECT datname FROM pg_database WHERE NOT datistemplate AND datallowconn ORDER BY 1;"
        ).splitlines()
        query = (
            "SELECT DISTINCT r.rolname, (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb "
            f"OR r.rolreplication), pg_has_role({quote_literal(VIEWER_ROLE)}, r.oid, 'MEMBER'), "
            "n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_roles r ON r.oid = c.relowner "
            "WHERE c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') AND n.nspname !~ '^pg_' "
            f"AND n.nspname <> 'information_schema' AND r.rolname <> {quote_literal(VIEWER_ROLE)} "
            "ORDER BY 1, 4;"
        )
        for database in (d for d in databases if d):
            rows = [line.split("|") for line in client.run(query, database=database).splitlines()]
            statements: list[str] = []
            for owner, special, member, schema in (r for r in rows if len(r) == 4):
                q_owner, q_schema = quote_ident(owner), quote_ident(schema)
                if special != "t":
                    if member != "t" and owner not in members:
                        statements.append(f"GRANT {q_owner} TO {viewer};")
                    members.add(owner)
                    continue
                data_only.add(owner)
                statements += [
                    f"GRANT USAGE ON SCHEMA {q_schema} TO {viewer};",
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {q_schema} "
                    f"TO {viewer};",
                    f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {q_schema} "
                    f"TO {viewer};",
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {q_owner} IN SCHEMA {q_schema} "
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {viewer};",
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {q_owner} IN SCHEMA {q_schema} "
                    f"GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {viewer};",
                ]
            if statements:
                client.run("\n".join(statements), database=database)
        return ObjectSync(tuple(sorted(members)), tuple(sorted(data_only)))

    def grant_connect(self, client: PsqlClient) -> list[str]:
        """Let the viewer connect to every database it cannot reach yet.

        A database whose ``CONNECT`` was revoked from everybody (``REVOKE CONNECT ... FROM
        PUBLIC``), or whose owner is not a role the viewer may join (the administrator's own
        databases), would answer "User does not have CONNECT privilege". Connecting only shows
        the catalog (database and table lists); the data stays with the owner's roles.
        """
        sql = (
            "SELECT datname FROM pg_database WHERE NOT datistemplate AND datallowconn "
            f"AND NOT has_database_privilege({quote_literal(VIEWER_ROLE)}, oid, 'CONNECT') "
            "ORDER BY 1;"
        )
        names = [line for line in client.run(sql).splitlines() if line]
        if names:
            viewer = quote_ident(VIEWER_ROLE)
            client.run(
                "\n".join(f"GRANT CONNECT ON DATABASE {quote_ident(n)} TO {viewer};" for n in names)
            )
        return names

    def _read_viewer_password(self) -> str | None:
        try:
            text = self.viewer_file.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return text or None

    def _store_viewer_password(self, password: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.viewer_file, password + "\n", SECRET_FILE_MODE)

    def viewer_password(self, *, rotate: bool = False) -> str:
        config = self._require_config()
        if rotate:
            self._store_viewer_password(generate_secret(PASSWORD_BYTES))
            client = PsqlClient(self._docker, config.container, config.admin_user)
            self._ensure_viewer(client, config)
            self.verify_viewer(client)
        password = self._read_viewer_password()
        if password is None:
            raise DatabaseError(
                "There is no viewer password yet: run 'installer modules install database'."
            )
        return password

    # ------------------------------------------------------------------------ control

    def control(self, action: str) -> None:
        config = self._require_config()
        name = config.container
        try:
            if action == "stop":
                if not self._channel.ask(
                    Question(
                        Decision.CONFIRM_PLAN,
                        "Stopping the database stops every application that uses it.\n\n"
                        "Type STOP to continue.",
                        title="Stop the database",
                        expected=STOP_WORD,
                        hint="Pass --confirm STOP.",
                    )
                ):
                    raise InstallerError("Not stopped.")
                self._docker.stop_container(name)
            elif action == "start":
                self._docker.start_container(name)
            elif action == "restart":
                self._docker.stop_container(name)
                self._docker.start_container(name)
            else:  # pragma: no cover - the command line limits the choices
                raise DatabaseError(f"Unknown action: {action}")
        except DockerError as exc:
            raise DatabaseError(str(exc)) from exc
        if action != "stop":
            self._wait_ready(config)

    # ------------------------------------------------------------------------ removal

    def list_databases(self) -> list[str]:
        """The databases of the server (without the system ones); empty if it is not running."""
        config = self.load_config()
        if config is None:
            return []
        try:
            client = PsqlClient(self._docker, config.container, config.admin_user)
            names = client.run(
                "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' "
                "ORDER BY 1;"
            )
        except (PostgresError, DockerError):
            return []
        return [n for n in names.splitlines() if n]

    def remove(self, *, purge: bool, final_backup: Path | None) -> None:
        """Remove the container. Its definition and the data stay, unless ``purge``.

        With ``purge`` everything in the database folder goes: the data (deleted by a helper
        container, because the server's files belong to another user), the definition, the
        passwords and the dumps. ``final_backup`` is a folder that gets a full dump first.
        """
        config = self.load_config()
        if config is None:
            if purge:
                self._purge_files(None)
            return
        if purge and final_backup is not None:
            self._final_dump(config, final_backup)
        try:
            self._docker.stop_container(config.container)
        except DockerError as exc:
            self._log.warning(f"Stopping {config.container}: {exc}")
        try:
            self._docker.remove_container(config.container)
        except DockerError as exc:
            self._log.warning(f"Removing {config.container}: {exc}")
        if purge:
            self._purge_files(config)

    def _final_dump(self, config: DatabaseConfig, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = self._clock().strftime("%Y%m%d-%H%M%S")
        path = folder / f"dumpall-{stamp}.sql"
        path.touch(mode=0o600)
        try:
            result = self._docker.exec(
                config.container,
                ["pg_dumpall", "-U", config.admin_user],
                stdout_to=path,
                timeout=3600,
            )
        except DockerError as exc:
            raise DatabaseError(f"The final dump failed: {exc}. Nothing was removed.") from exc
        if result.returncode != 0 or path.stat().st_size == 0:
            raise DatabaseError("The final dump (pg_dumpall) failed. Nothing was removed.")
        self._log.info(f"The final dump of the database server: {path}")

    def _purge_files(self, config: DatabaseConfig | None) -> None:
        data = self.data_dir
        if data.exists() and any(data.iterdir()):
            image = config.image if config is not None else None
            if image is None:
                raise DatabaseError(
                    f"The data in {data} cannot be deleted without the container image; "
                    "delete it by hand."
                )
            result = self._docker.run_helper(
                image,
                ["sh", "-c", "rm -rf /d/* /d/.[!.]* /d/..?*"],
                mounts=[HelperMount(str(data), "/d")],
            )
            if result.returncode != 0:
                raise DatabaseError(f"Deleting {data} failed.")
        for name in (
            self.config_file,
            self.compose_file,
            self.env_file,
            self.viewer_file,
        ):
            name.unlink(missing_ok=True)
        shutil.rmtree(self.dumps_dir, ignore_errors=True)
        if data.is_dir() and not data.is_symlink() and not os.path.ismount(data):
            with contextlib.suppress(OSError):
                data.rmdir()

    def _require_config(self) -> DatabaseConfig:
        config = self.load_config()
        if config is None:
            raise DatabaseError(
                "The installer does not manage the database yet: run 'installer modules install database'."
            )
        return config


# ---------------------------------------------------------------------------- helpers


def _fields(config: DatabaseConfig) -> dict[str, Any]:
    return {name: getattr(config, name) for name in config.__dataclass_fields__}


def _loopback_port(info: ContainerInfo) -> int | None:
    for entry in info.published_ports:
        local, _, target = entry.partition("->")
        if target.startswith("5432/"):
            return int(local.rpartition(":")[2])
    return None


def _database_row(line: str) -> dict[str, object]:
    name, _, size = line.partition("|")
    return {"name": name, "sizeBytes": int(size) if size.isdigit() else None}


def _existing_password(info: ContainerInfo) -> str | None:
    return info.env.get(_SECRET_ENV)


__all__ = [
    "DatabaseConfig",
    "DatabaseError",
    "DatabaseManager",
    "DatabaseStatus",
    "SetupResult",
    "config_from_container",
    "fresh_config",
    "render_compose",
]
