"""Updating the installer itself (menu *Update the installer*, ``installer self-update``)."""

from __future__ import annotations

from dataclasses import dataclass

from .. import __version__
from ..app import Context
from ..github import Release
from ..selfupdate import SelfUpdateError, SelfUpdateResult, apply_update, find_update


@dataclass(frozen=True)
class SelfUpdateCheck:
    current: str
    latest: Release | None

    @property
    def available(self) -> bool:
        return self.latest is not None

    def to_json(self) -> dict[str, object]:
        return {
            "current": self.current,
            "available": self.available,
            "latest": str(self.latest.version) if self.latest and self.latest.version else None,
        }

    def text(self) -> str:
        if self.latest is None:
            return f"The installer is up to date ({self.current})."
        return f"A new installer is available: {self.current} -> {self.latest.version}"


def check_self_update(ctx: Context) -> SelfUpdateCheck:
    return SelfUpdateCheck(__version__, find_update(ctx.github(), __version__))


def apply_self_update(ctx: Context, release: Release) -> SelfUpdateResult:
    """Download, verify, try out and replace ``installer.pyz`` (the old file is kept)."""
    if ctx.pyz_path is None:
        raise SelfUpdateError(
            "This instance is not running from installer.pyz (development start), "
            "so it cannot be updated."
        )
    return apply_update(ctx.github(), release, ctx.pyz_path, ctx.log)
