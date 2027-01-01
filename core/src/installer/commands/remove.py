"""Removing an installed application (``installer remove``, menu *Remove an application*)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..app import Context
from ..removal import RemovalPlan


@dataclass(frozen=True)
class RemoveResult:
    plan: RemovalPlan
    notes: tuple[str, ...]

    def text(self) -> str:
        lines = [f"{self.plan.name} is removed."]
        if self.plan.keep_data:
            lines.append(
                "Its data stays where it was; installing the application there again finds it."
            )
        lines += [f"Note: {note}" for note in self.notes]
        return "\n".join(lines)


def run_plan(
    ctx: Context,
    path: str | Path,
    *,
    keep_data: bool,
    final_backup: Path | None = None,
    delete_images: bool = False,
) -> RemovalPlan:
    return ctx.remover().plan(
        Path(path), keep_data=keep_data, final_backup=final_backup, delete_images=delete_images
    )


def run_remove(
    ctx: Context,
    path: str | Path,
    *,
    keep_data: bool,
    final_backup: Path | None = None,
    delete_images: bool = False,
) -> RemoveResult:
    """Show the plan, ask for the typed name, then remove. Raises if the user does not confirm."""
    remover = ctx.remover()
    plan = remover.plan(
        Path(path), keep_data=keep_data, final_backup=final_backup, delete_images=delete_images
    )
    remover.confirm(plan)
    return RemoveResult(plan, tuple(remover.remove(plan)))
