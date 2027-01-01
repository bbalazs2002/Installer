"""Menu flow: the shared database container."""

from __future__ import annotations

from collections.abc import Callable

from installer.errors import InstallerError, UserAbort
from installer.modulecontract import ModuleContext
from installer.ui.base import Item, UiBack, ask_validated

from .manager import VIEWER_ROLE_NOTE, DatabaseManager


def _manager(ctx: ModuleContext) -> DatabaseManager:
    from . import manager_of

    return manager_of(ctx)


def _run(ctx: ModuleContext, action: Callable[[ModuleContext], None]) -> None:
    """Run one menu action; Esc goes back, an expected error becomes a message."""
    try:
        action(ctx)
    except UiBack:
        return
    except UserAbort as exc:
        ctx.ui.message(str(exc), title="Cancelled")
    except InstallerError as exc:
        ctx.log.error(str(exc))
        ctx.ui.message(str(exc), title="Error")


def database_menu(ctx: ModuleContext) -> None:
    actions: dict[str, Callable[[ModuleContext], None]] = {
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
        Item("setup", "Apply the definition again / take over a container"),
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
        _run(ctx, actions[choice])


def _status(ctx: ModuleContext) -> None:
    ctx.ui.message(_manager(ctx).status().text(), title="Database", scroll=True)


def _setup(ctx: ModuleContext) -> None:
    manager = _manager(ctx)
    image: str | None = None
    status = manager.status()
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


def _viewer(ctx: ModuleContext) -> None:
    manager = _manager(ctx)
    try:
        password = manager.viewer_password(rotate=False)
    except InstallerError as exc:
        ctx.ui.message(str(exc), title="Error")
        return
    rotate = ctx.ui.confirm(
        f"{VIEWER_ROLE_NOTE}\n\nPassword: {password}\n\nGenerate a new password?",
        title="Login for outside tools",
        default=False,
    )
    if rotate:
        password = manager.viewer_password(rotate=True)
        ctx.ui.message(f"The new password: {password}", title="Login for outside tools")


def _migrate(ctx: ModuleContext) -> None:
    ctx.ui.message(_manager(ctx).migrate_data(), title="Database", scroll=True)


def _control(ctx: ModuleContext, action: str) -> None:
    _manager(ctx).control(action)
    ctx.log.info(f"The database container: {action} done.")
    ctx.ui.message(f"Done: {action}.", title="Database")
