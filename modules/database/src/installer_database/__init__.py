"""The ``database`` module: the shared PostgreSQL container and what applications get from it.

The module owns the container (``<installer dir>/database/``), keeps the restricted ``dbviewer``
login for tools outside Docker, and gives each application its own database and role. The core
reaches it only through :class:`installer.modulecontract.Module`.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from installer.modulecontract import (
    AppRequest,
    Module,
    ModuleContext,
    ModuleError,
    ModuleStatus,
    Provision,
)

from .config import DatabaseInfo, DatabaseSetup, DatabaseSpec, parse_database_spec
from .headless import DatabaseChoices, HeadlessPostgresOps
from .manager import DatabaseManager, DatabaseStatus
from .postgres import (
    PostgresError,
    PostgresOps,
    PsqlClient,
    find_postgres_containers,
    quote_ident,
)

DEFAULT_IMAGE = "postgres:17-alpine"


def manager_of(ctx: ModuleContext) -> DatabaseManager:
    extra: dict[str, Any] = {}
    if ctx.port_in_use is not None:
        extra["port_in_use"] = ctx.port_in_use
    return DatabaseManager(
        ctx.docker,
        ctx.channel,
        ctx.log,
        ctx.module_dir,
        clock=ctx.clock,
        sleep=ctx.sleep,
        monotonic=ctx.monotonic,
        **extra,
    )


def ops_of(ctx: ModuleContext) -> PostgresOps:
    """The interactive operations with a person, the headless ones in a script."""
    if ctx.ui is not None:
        return PostgresOps(
            ctx.docker, ctx.ui, ctx.log, vault_provider=ctx.vault, clock=ctx.clock,
            channel=ctx.channel,
        )  # fmt: skip
    options = ctx.options
    choices = DatabaseChoices(
        getattr(options, "database_container", None),
        getattr(options, "database_name", None),
        getattr(options, "database_user", None),
    )
    return HeadlessPostgresOps(
        ctx.docker, None, ctx.log, vault_provider=ctx.vault, clock=ctx.clock,
        channel=ctx.channel, choices=choices,
    )  # fmt: skip


def _info(request: AppRequest) -> DatabaseInfo:
    if request.record is None:
        raise ModuleError("The installation record has no database details.")
    return DatabaseInfo.from_record(request.record)


class DatabaseModule(Module):
    # ------------------------------------------------------------------ lifecycle

    def register_install_options(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--port", type=int, help="the localhost port (default: first free)")
        parser.add_argument("--image", help="image for a new container (when none runs)")
        parser.add_argument(
            "--pull-image", action="store_true", help="download the image if needed"
        )
        parser.add_argument("--container", help="which Postgres container to take over")

    def install(self, ctx: ModuleContext, options: argparse.Namespace) -> None:
        manager = manager_of(ctx)
        image = getattr(options, "image", None)
        pull = bool(getattr(options, "pull_image", False))
        if (
            image is None
            and ctx.ui is not None
            and manager.load_config() is None
            and not find_postgres_containers(ctx.docker)
        ):
            # Nothing runs and nothing is configured: a person picks the image of a new server.
            image = ctx.ui.text(
                "No Postgres container is running. Which image should the new shared database use?",
                title="Database",
                default=DEFAULT_IMAGE,
            ).strip()
            pull = ctx.ui.confirm(
                f"Download {image} if it is not on this server?", title="Database", default=True
            )
        result = manager.setup(
            port=getattr(options, "port", None),
            image=image,
            pull_image=pull,
            container=getattr(options, "container", None),
        )
        ctx.channel.notify(result.text(), title="Database", scroll=True)

    def update(self, ctx: ModuleContext, previous: Any) -> None:
        # The definition of the container is the installer's own file; apply it again.
        manager_of(ctx).setup()

    def remove(self, ctx: ModuleContext, *, purge: bool, final_backup: Path | None) -> None:
        manager_of(ctx).remove(purge=purge, final_backup=final_backup)

    def status(self, ctx: ModuleContext) -> ModuleStatus:
        status: DatabaseStatus = manager_of(ctx).status()
        running = status.state == "running" if status.container is not None else None
        details = (("container", status.container or "-"), ("port", str(status.port or "-")))
        return ModuleStatus(running, status.text(), details)

    def impact_of_update(self, ctx: ModuleContext) -> list[str]:
        return ["Applications lose their database connection while the container restarts."]

    def purge_warnings(self, ctx: ModuleContext) -> list[str]:
        names = manager_of(ctx).list_databases()
        lines = ["ALL DATABASES of the shared server and its data folder are deleted."]
        if names:
            lines.append("Databases on the server: " + ", ".join(names) + ".")
        return lines

    # ------------------------------------------------------------ command line, menu

    def register_cli(self, subparsers: Any) -> None:
        status = subparsers.add_parser("status", help="state of the container (read-only)")
        status.add_argument("--json", action="store_true", help="machine-readable output")
        for name in ("start", "restart", "stop"):
            item = subparsers.add_parser(name, help=f"{name} the database container")
            if name == "stop":
                item.add_argument("--confirm", metavar="STOP", help="the typed confirmation")
        again = subparsers.add_parser(
            "reconfigure", help="apply the definition again (e.g. another localhost port)"
        )
        again.add_argument("--port", type=int, help="the localhost port")
        move = subparsers.add_parser(
            "migrate-data",
            help="move the server's data into the installer's folder (database/data)",
        )
        move.add_argument("--confirm", metavar="MIGRATE", help="the typed confirmation")
        pw = subparsers.add_parser("viewer-password", help="print the outside login's password")
        pw.add_argument("--rotate", action="store_true", help="generate a new one first")

    def run_cli(self, ctx: ModuleContext, args: argparse.Namespace) -> int:
        manager = manager_of(ctx)
        command = args.module_command
        if command == "status":
            status = manager.status()
            print(json.dumps(status.to_json(), indent=2) if args.json else status.text())
        elif command == "reconfigure":
            print(manager.setup(port=args.port).text())
        elif command == "migrate-data":
            print(manager.migrate_data())
        elif command == "viewer-password":
            print(manager.viewer_password(rotate=args.rotate))
        else:
            manager.control(command)
            print(f"Done: {command}.")
        return 0

    def menu(self, ctx: ModuleContext, ui: Any) -> None:
        from .flows import database_menu

        database_menu(ctx)

    # --------------------------------------------------------------- applications

    def parse_config(self, raw: Mapping[str, Any], app: str) -> DatabaseSpec:
        return parse_database_spec(raw, app)

    def describe(self, config: Any, *, new: bool) -> list[str]:
        return ["Create the database and user"] if new else ["Database backup before the change"]

    def register_app_options(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--database-container", metavar="NAME", help="the Postgres container to use"
        )
        parser.add_argument("--database-name", metavar="NAME", help="the database name")
        parser.add_argument("--database-user", metavar="NAME", help="the database user")

    def precheck(self, ctx: ModuleContext, config: DatabaseSpec) -> list[str]:
        return ops_of(ctx).precheck(config)

    def provision(self, request: AppRequest) -> Provision:
        setup: DatabaseSetup = ops_of(request.ctx).create(request.config, request.app)
        return Provision(record=setup.info.to_record(), env=setup.env)

    def compose_env(self, record: Mapping[str, Any]) -> dict[str, str]:
        network = record.get("network")
        return {"DB_NETWORK": network} if isinstance(network, str) else {}

    def dump_series(self, record: Mapping[str, Any]) -> str | None:
        name = record.get("name")
        return name if isinstance(name, str) else None

    def backup(
        self, request: AppRequest, version: str, backups_dir: Path, now: datetime | None
    ) -> Path | None:
        return ops_of(request.ctx).backup(_info(request), version, backups_dir, now)

    def restore(self, request: AppRequest, backup: Path, prepare: Any) -> None:
        ops_of(request.ctx).restore(_info(request), backup, prepare)

    def rotatable_secrets(self, config: Any) -> list[tuple[str, str]]:
        return [("Database password", "ALTER ROLE + DATABASE_URL in one step")]

    def rotate_secrets(self, request: AppRequest, env_path: Path) -> None:
        ops_of(request.ctx).rotate_password(request.config, request.app, _info(request), env_path)

    def deprovision(
        self, request: AppRequest, *, keep_data: bool, backups_dir: Path, version: str
    ) -> None:
        info = _info(request)
        ctx = request.ctx
        if keep_data:
            made = ops_of(ctx).backup(info, version, backups_dir, ctx.clock())
            if made is None:
                raise ModuleError("The last dump of the database failed; nothing was dropped.")
        try:
            client = PsqlClient(ctx.docker, info.container, info.admin_user)
            client.run(f"DROP DATABASE IF EXISTS {quote_ident(info.name)} WITH (FORCE);")
            client.run(f"DROP ROLE IF EXISTS {quote_ident(info.user)};")
        except PostgresError as exc:
            raise ModuleError(f"Dropping the database {info.name} failed: {exc}") from exc
        ctx.log.info(f"The database {info.name} and the role {info.user} were dropped.")


MODULE = DatabaseModule()
