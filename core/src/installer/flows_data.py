"""Menu flow 5: backups of the database and the data volumes (specification 5.5).

Only the choosing and the showing happen here; the operations are in
:mod:`installer.commands.backups`.
"""

from __future__ import annotations

from .app import Context, run_action
from .backup import KIND_DATABASE, BackupFile
from .commands.backups import (
    run_backup,
    run_cleanup,
    run_list,
    run_restore,
    set_key,
)
from .ui.base import Item, UiBack

__all__ = ["backup_menu", "set_key"]


def backup_menu(ctx: Context) -> None:
    record = ctx.pick_install("Backups", with_data=True)
    if record is None:
        return
    while True:
        try:
            choice = ctx.ui.menu(
                f"Backups — {record.name}",
                [
                    Item("backup", "Back up now (database and data volumes)"),
                    Item("restore", "Restore from a backup"),
                    Item("cleanup", "Delete old backups"),
                ],
            )
        except UiBack:
            return
        action = {"backup": _backup_now, "restore": _restore, "cleanup": _cleanup}[choice]
        run_action(ctx, lambda c, a=action: a(c, record.path))  # type: ignore[misc]


def _backup_now(ctx: Context, path: str) -> None:
    result = run_backup(ctx, path)  # asks whether to stop the application, if volumes exist
    if not result.made:
        ctx.ui.message("You continued without a backup; none was made.", title="Backup")
        return
    lines = ["The backup was created:"] + [str(p) for p in result.files]
    if result.problem is not None:
        lines += ["", f"The application is not healthy after starting again:\n{result.problem}"]
    ctx.ui.message("\n".join(lines), title="Backup")
    _retention(ctx, path, force=False)


def _restore(ctx: Context, path: str) -> None:
    sets = run_list(ctx, path).sets
    if not sets:
        ctx.ui.message("There is no backup of this installation.", title="Restore")
        return
    by_key = {set_key(s): s for s in sets}
    items = [Item(set_key(s), s.label()) for s in sets]
    chosen = by_key[
        ctx.ui.choose("Which backup should I restore from?", items, default=items[0].key)
    ]

    parts = {f.series: f for f in chosen.files}
    if len(parts) > 1:
        picked = set(
            ctx.ui.choose_many(
                "What should be restored?",
                [Item(series, _part_label(parts[series]), selected=True) for series in parts],
                text="Each part asks for its own confirmation and saves the current state first.",
            )
        )
    else:
        picked = set(parts)
    if not picked:
        ctx.ui.message("Nothing was selected.", title="Restore")
        return

    result = run_restore(ctx, path, chosen, picked)
    if result.problem is None:
        ctx.ui.message("The data was restored and the application restarted.", title="Restore")
    else:
        ctx.ui.message(
            f"The data was restored, but the application is not healthy:\n{result.problem}",
            title="Restore",
        )


def _part_label(part: BackupFile) -> str:
    kind = "database" if part.kind == KIND_DATABASE else "volume"
    return f"{kind} {part.database} ({part.size / 2**20:.1f} MB)"


def _cleanup(ctx: Context, path: str) -> None:
    _retention(ctx, path, force=True)


def _retention(ctx: Context, path: str, *, force: bool) -> None:
    result = run_cleanup(ctx, path, force_prompt=force)
    if not result.had_backups:
        ctx.ui.message("There are no backups.", title="Backups")
    elif force and not result.preference_changed:
        ctx.ui.message("Done.", title="Backups")
