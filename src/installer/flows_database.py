"""Menu flow: the shared database container."""

from __future__ import annotations

from .app import Context
from .commands.database import (
    run_db_control,
    run_db_migrate_data,
    run_db_status,
    run_db_viewer_password,
)
from .database import VIEWER_ROLE_NOTE
from .errors import InstallerError
from .ui.base import Item, UiBack, ask_validated


def database_menu(ctx: Context) -> None:
    from .app import run_action

    actions = {
        "status": _status,
        "setup": _setup,
        "viewer": _viewer,
        "migrate": _migrate,
        "start": lambda c: _control(c, "start"),
        "restart": lambda c: _control(c, "restart"),
        "stop": lambda c: _control(c, "stop"),
    }
    items = [
        Item("status", "Status"),
        Item("setup", "Set up / take over the container, localhost access"),
        Item("viewer", "Login for outside tools (password)"),
        Item("migrate", "Move the data into the installer's folder"),
        Item("start", "Start"),
        Item("restart", "Restart"),
        Item("stop", "Stop"),
    ]
    default = "status"
    while True:
        try:
            choice = ctx.ui.menu("Database", items, default=default)
        except UiBack:
            return
        default = choice
        run_action(ctx, actions[choice])


def _status(ctx: Context) -> None:
    ctx.ui.message(run_db_status(ctx).text(), title="Database", scroll=True)


def _setup(ctx: Context) -> None:
    manager = ctx.database_manager()
    image: str | None = None
    status = run_db_status(ctx)
    if status.container is None:
        image = ask_validated(
            ctx.ui,
            "No Postgres container runs. The image to create one from (it must be on this "
            "server, or it is downloaded):",
            lambda v: None if v.strip() else "The image is required.",
            title="Database",
            default="postgres:16",
        )
    pull = bool(image) and ctx.ui.confirm(
        "Download the image if it is not on this server?", title="Database", default=True
    )
    result = manager.setup(image=image, pull_image=bool(pull))
    ctx.ui.message(result.text(), title="Database", scroll=True)


def _viewer(ctx: Context) -> None:
    try:
        password = run_db_viewer_password(ctx, rotate=False)
    except InstallerError as exc:
        ctx.ui.message(str(exc), title="Error")
        return
    rotate = ctx.ui.confirm(
        f"{VIEWER_ROLE_NOTE}\n\nPassword: {password}\n\nGenerate a new password?",
        title="Login for outside tools",
        default=False,
    )
    if rotate:
        password = run_db_viewer_password(ctx, rotate=True)
        ctx.ui.message(f"The new password: {password}", title="Login for outside tools")


def _migrate(ctx: Context) -> None:
    ctx.ui.message(run_db_migrate_data(ctx), title="Database", scroll=True)


def _control(ctx: Context, action: str) -> None:
    run_db_control(ctx, action)
    ctx.ui.message(f"Done: {action}.", title="Database")
