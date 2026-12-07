"""Newer releases of the installed applications (menu *Available updates*, ``installer updates``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..app import Context
from ..updates import UpdateInfo, find_updates, format_update_line

NO_APPLICATIONS = "There are no installed applications yet."


@dataclass(frozen=True)
class UpdatesResult:
    infos: tuple[UpdateInfo, ...]

    @property
    def available(self) -> tuple[UpdateInfo, ...]:
        return tuple(i for i in self.infos if i.available)

    def lines(self, now: datetime) -> list[str]:
        return [format_update_line(i, now) for i in self.infos]

    def text(self, now: datetime) -> str:
        return "\n".join(self.lines(now)) if self.infos else NO_APPLICATIONS


def run_updates(ctx: Context) -> UpdatesResult:
    records = ctx.registry()
    if not records:
        return UpdatesResult(())
    return UpdatesResult(tuple(find_updates(ctx.github(), records)))
