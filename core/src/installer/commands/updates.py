"""Newer releases of the installed applications (menu *Available updates*, ``installer updates``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..app import Context
from ..errors import InstallerError
from ..modulemanager import STATE_UPDATE, ModuleRow
from ..updates import UpdateInfo, find_updates, format_update_line

NO_APPLICATIONS = "There are no installed applications yet."


@dataclass(frozen=True)
class UpdatesResult:
    infos: tuple[UpdateInfo, ...]
    modules: tuple[ModuleRow, ...] = ()  # installed modules with a newer release

    @property
    def available(self) -> tuple[UpdateInfo, ...]:
        return tuple(i for i in self.infos if i.available)

    def lines(self, now: datetime) -> list[str]:
        return [format_update_line(i, now) for i in self.infos]

    def module_lines(self) -> list[str]:
        return [f"module {m.name}: {m.installed} -> {m.latest}" for m in self.modules]

    def text(self, now: datetime) -> str:
        text = "\n".join(self.lines(now)) if self.infos else NO_APPLICATIONS
        if self.modules:
            text += "\n\nModule updates (installer modules update):\n" + "\n".join(
                self.module_lines()
            )
        return text


def run_updates(ctx: Context) -> UpdatesResult:
    modules = _module_updates(ctx)
    records = ctx.registry()
    if not records:
        return UpdatesResult((), modules)
    return UpdatesResult(tuple(find_updates(ctx.github(), records)), modules)


def _module_updates(ctx: Context) -> tuple[ModuleRow, ...]:
    """Installed modules that have a newer release (nothing if GitHub cannot be asked)."""
    try:
        listing = ctx.module_manager().listing()
    except InstallerError:
        return ()
    return tuple(row for row in listing.rows if row.state == STATE_UPDATE)
