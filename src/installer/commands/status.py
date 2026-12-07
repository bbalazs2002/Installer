"""The state of the installed applications (menu *Status*, ``installer status``)."""

from __future__ import annotations

from dataclasses import dataclass

from ..app import Context
from ..status import InstallStatus, collect_status, format_status


@dataclass(frozen=True)
class StatusResult:
    statuses: tuple[InstallStatus, ...]

    def to_json(self) -> dict[str, object]:
        return {"installs": [s.to_json() for s in self.statuses]}

    def text(self) -> str:
        return format_status(self.statuses)


def run_status(ctx: Context) -> StatusResult:
    return StatusResult(tuple(collect_status(ctx.registry(), ctx.docker, ctx.health)))
