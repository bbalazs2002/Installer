"""The menu entry *Remove an application*."""

from __future__ import annotations

from pathlib import Path

from .app import Context
from .commands.remove import run_remove
from .errors import InstallerError, UserAbort
from .removal import now_stamp
from .ui.base import Item


def remove_screen(ctx: Context) -> None:
    record = ctx.pick_install("Remove an application")
    if record is None:
        return
    remover = ctx.remover()
    keep_data: bool
    interrupted = remover.pending_keep_data(record.name)
    if interrupted is not None:
        ctx.ui.message(
            f"An earlier removal of {record.name} was interrupted. It continues with the "
            "choices made then.",
            title="Remove an application",
        )
        keep_data = interrupted
        final_backup = None
        delete_images = False
    else:
        keep_data = (
            ctx.ui.choose(
                f"{record.name}: what happens to its data (database, volumes, backups)?",
                [
                    Item("keep", "Keep the data (it stays on the disk, a last dump is taken)"),
                    Item("delete", "DELETE the data too"),
                ],
            )
            == "keep"
        )
        final_backup = None
        if not keep_data and ctx.ui.confirm(
            "Make a final backup before deleting the data?", title="Remove", default=True
        ):
            folder = ctx.ui.text(
                "Where should the final backup go?",
                title="Remove",
                default=str(ctx.paths.state_dir / "final-backups" / f"{record.name}-{_stamp(ctx)}"),
            )
            final_backup = Path(folder).expanduser()
        delete_images = ctx.ui.confirm(
            "Remove the application's Docker images too?", title="Remove", default=False
        )
    try:
        result = run_remove(
            ctx,
            record.path,
            keep_data=keep_data,
            final_backup=final_backup,
            delete_images=delete_images,
        )
    except UserAbort:
        raise
    except InstallerError as exc:
        ctx.ui.message(str(exc), title="Remove an application", scroll=True)
        return
    ctx.ui.message(result.text(), title="Remove an application", scroll=True)


def _stamp(ctx: Context) -> str:
    return now_stamp(ctx.clock)
