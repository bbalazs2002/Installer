"""Backups of the database and the data volumes: list, back up, restore, delete old ones.

The menu (*Backups*) and the ``installer backup|backups|restore|cleanup`` commands call
these functions. Questions go through the context's channel, so a script gets the same
safety checks as the menu, answered from its switches or refused.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path

from ..app import Context
from ..backup import (
    KIND_DATABASE,
    BackupFile,
    BackupSet,
    delete_backups,
    group_sets,
    list_all_backups,
    offer_retention,
    old_backups,
)
from ..channel import Decision, Question
from ..errors import InstallerError
from ..installer import InstalledData, RestoreChoice
from ..state import save_install_info

LATEST = "latest"


def select_parts(
    backup_set: BackupSet, *, database: bool, volumes: Collection[str]
) -> list[str] | None:
    """The series for ``--db`` / ``--volume NAME``; ``None`` (everything) when neither is given."""
    if not database and not volumes:
        return None
    picked: list[str] = []
    if database:
        series = [f.series for f in backup_set.files if f.kind == KIND_DATABASE]
        if not series:
            raise InstallerError("The backup set has no database dump.")
        picked += series
    for name in volumes:
        found = [
            f.series for f in backup_set.files if f.kind != KIND_DATABASE and f.database == name
        ]
        if not found:
            raise InstallerError(f"The backup set has no archive of the volume {name}.")
        picked += found
    return picked


def installed_data(ctx: Context, path: str | Path) -> InstalledData:
    data = ctx.installer().installed_data(Path(path))
    if not ctx.app_modules().series(data.info) and not data.volumes:
        raise InstallerError("This installation has no database and no data volumes.")
    return data


def database_name(ctx: Context, data: InstalledData) -> str | None:
    """The series of the dump files the application's modules make (the database's name)."""
    series = list(ctx.app_modules().series(data.info).values())
    return series[0] if series else None


def set_key(backup_set: BackupSet) -> str:
    return f"{backup_set.created}|{backup_set.version}"


def find_set(sets: list[BackupSet], wanted: str) -> BackupSet:
    """``latest``, a time stamp (``20261119T120000Z``) or the full key ``stamp|version``."""
    if not sets:
        raise InstallerError("There is no backup of this installation.")
    if wanted == LATEST:
        return sets[0]
    matches = [s for s in sets if wanted in (set_key(s), s.created)]
    if not matches:
        raise InstallerError(f"There is no backup set called {wanted}.")
    if len(matches) > 1:
        raise InstallerError(f"{wanted} matches several backup sets; use <time>|<version>.")
    return matches[0]


# ------------------------------------------------------------------------------- list


@dataclass(frozen=True)
class BackupList:
    sets: tuple[BackupSet, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "sets": [
                {
                    "key": set_key(s),
                    "created": s.created,
                    "version": s.version,
                    "sizeBytes": s.size,
                    "parts": [
                        {
                            "series": f.series,
                            "kind": f.kind,
                            "name": f.database,
                            "file": str(f.path),
                            "sizeBytes": f.size,
                        }
                        for f in s.files
                    ],
                }
                for s in self.sets
            ]
        }

    def text(self) -> str:
        if not self.sets:
            return "There is no backup of this installation."
        return "\n".join(f"{set_key(s)}  {s.label()}" for s in self.sets)


def run_list(ctx: Context, path: str | Path) -> BackupList:
    data = installed_data(ctx, path)
    return BackupList(
        tuple(group_sets(list_all_backups(data.layout.backups, database_name(ctx, data))))
    )


# ----------------------------------------------------------------------------- backup


@dataclass(frozen=True)
class BackupResult:
    dump: Path | None
    archives: tuple[Path, ...]
    problem: str | None  # the application is not healthy after starting again

    @property
    def files(self) -> tuple[Path, ...]:
        return tuple(p for p in (self.dump, *self.archives) if p is not None)

    @property
    def made(self) -> bool:
        return bool(self.files)

    def to_json(self) -> dict[str, object]:
        return {"files": [str(p) for p in self.files], "problem": self.problem}


def run_backup(ctx: Context, path: str | Path, *, stop_app: bool | None = None) -> BackupResult:
    """Back up the database and the volumes (one set).

    ``stop_app=None`` asks whether the application may be stopped while the volumes are
    copied (only when there are volumes to copy).
    """
    data = installed_data(ctx, path)
    if stop_app is None:
        stop_app = False
        if any(v.spec.backup for v in data.volumes):
            stop_app = ctx.active_channel().ask(
                Question(
                    Decision.STOP_APP_FOR_BACKUP,
                    "Stop the application while the volumes are copied?\n"
                    "Recommended: the copy is then consistent. The application is unavailable "
                    "for the time the copy takes and is started again afterwards.",
                    title="Backup",
                    default=True,
                    hint="Pass --stop-app (stop it while copying) or --live (copy it running).",
                )
            )
    dump, archives, problem = ctx.installer().backup_now(Path(path), stop_app=stop_app)
    result = BackupResult(dump, tuple(archives), problem)
    if result.made:
        ctx.log.info(f"{data.manifest.name}: backup: " + ", ".join(p.name for p in result.files))
    return result


# ---------------------------------------------------------------------------- restore


@dataclass(frozen=True)
class RestoreResult:
    restored: tuple[str, ...]  # the series that were restored
    problem: str | None  # the application is not healthy afterwards

    def to_json(self) -> dict[str, object]:
        return {"restored": list(self.restored), "problem": self.problem}


def run_restore(
    ctx: Context,
    path: str | Path,
    backup_set: BackupSet,
    parts: Collection[str] | None = None,
) -> RestoreResult:
    """Restore ``parts`` (series keys such as ``db:name`` and ``volume:uploads``; ``None`` =
    the whole set). Each part asks for its own typed confirmation."""
    available = {f.series: f for f in backup_set.files}
    picked = sorted(available if parts is None else set(parts))
    unknown = [p for p in picked if p not in available]
    if unknown:
        raise InstallerError("The backup set does not contain: " + ", ".join(unknown))
    if not picked:
        raise InstallerError("Nothing was selected to restore.")
    data = installed_data(ctx, path)
    dump = next((available[s].path for s in picked if available[s].kind == KIND_DATABASE), None)
    volumes = tuple(
        (available[s].database, available[s].path)
        for s in picked
        if available[s].kind != KIND_DATABASE
    )
    problem = ctx.installer().restore_data(Path(path), RestoreChoice(dump, volumes))
    ctx.log.info(f"{data.manifest.name}: restored from the backup set {set_key(backup_set)}")
    return RestoreResult(tuple(picked), problem)


# ---------------------------------------------------------------------------- cleanup


def run_old(ctx: Context, path: str | Path) -> list[BackupFile]:
    """The backups older than a year that a cleanup would delete (read-only)."""
    data = installed_data(ctx, path)
    return old_backups(list_all_backups(data.layout.backups, database_name(ctx, data)), ctx.clock())


@dataclass(frozen=True)
class CleanupResult:
    had_backups: bool
    deleted: int
    preference_changed: bool = False


def run_cleanup(
    ctx: Context,
    path: str | Path,
    *,
    force_prompt: bool = False,
    delete_now: bool = False,
) -> CleanupResult:
    """Delete backups older than a year (the newest of every series always stays).

    ``delete_now`` deletes them without asking and leaves the stored "always delete"
    preference alone (the script form); otherwise the user is asked through the channel and
    may switch the automatic deletion on.
    """
    data = installed_data(ctx, path)
    layout, info = data.layout, data.info
    name = database_name(ctx, data)
    before = list_all_backups(layout.backups, name)
    if not before:
        return CleanupResult(False, 0)
    changed = False
    now = ctx.clock()
    if delete_now:
        delete_backups(layout.backups, old_backups(before, now), ctx.log)
    else:
        flag = offer_retention(
            ctx.active_channel(),
            ctx.log,
            layout.backups,
            auto_delete=info.auto_delete_old_backups,
            now=now,
            force_prompt=force_prompt,
            database=name,
        )
        if flag != info.auto_delete_old_backups:
            save_install_info(layout.root, replace(info, auto_delete_old_backups=flag))
            changed = True
    deleted = len(before) - len(list_all_backups(layout.backups, name))
    return CleanupResult(True, deleted, changed)
