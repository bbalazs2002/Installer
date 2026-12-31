"""The shared database container (menu *Database*, ``installer db ...``)."""

from __future__ import annotations

from ..app import Context
from ..database import DatabaseStatus, SetupResult


def run_db_status(ctx: Context) -> DatabaseStatus:
    return ctx.database_manager().status()


def run_db_setup(
    ctx: Context,
    *,
    port: int | None = None,
    image: str | None = None,
    pull_image: bool = False,
    container: str | None = None,
) -> SetupResult:
    return ctx.database_manager().setup(
        port=port, image=image, pull_image=pull_image, container=container
    )


def run_db_migrate_data(ctx: Context) -> str:
    return ctx.database_manager().migrate_data()


def run_db_control(ctx: Context, action: str) -> None:
    ctx.database_manager().control(action)
    ctx.log.info(f"The database container: {action} done.")


def run_db_viewer_password(ctx: Context, *, rotate: bool) -> str:
    return ctx.database_manager().viewer_password(rotate=rotate)
