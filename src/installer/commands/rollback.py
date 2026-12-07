"""Going back to an earlier release (menu *Roll back*, ``installer rollback``)."""

from __future__ import annotations

from pathlib import Path

from ..app import Context
from ..errors import InstallerError
from ..installer import InstallResult


def previous_versions(ctx: Context, path: str | Path) -> list[str]:
    """The versions a rollback can go to (release directory and Docker image still present)."""
    return ctx.installer().previous_versions(Path(path))


def run_rollback(ctx: Context, path: str | Path, version: str) -> InstallResult:
    """Roll back to ``version``. The plan's confirmation phrase is asked through the channel."""
    available = previous_versions(ctx, path)
    if version not in available:
        listed = ", ".join(available) if available else "none"
        raise InstallerError(
            f"{version} cannot be rolled back to (available: {listed}). Both the release "
            "directory and the Docker image are needed."
        )
    return ctx.installer().rollback_to(Path(path), version)
