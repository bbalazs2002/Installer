"""The state of the installed applications (menu *Status*, ``installer status``)."""

from __future__ import annotations

from dataclasses import dataclass

from ..app import Context
from ..errors import InstallerError
from ..moduleregistry import installed_names, read_installed
from ..status import InstallStatus, collect_status, format_status


@dataclass(frozen=True)
class ModuleLine:
    """One installed module: its version and what it says about itself (never a secret)."""

    name: str
    version: str
    running: bool | None  # ``None``: the module has no service to run
    summary: str

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "running": self.running,
            "summary": self.summary,
        }

    def text(self) -> str:
        state = {True: "running", False: "not running", None: "ok"}[self.running]
        first = self.summary.splitlines()[0] if self.summary else ""
        return f"  {self.name} {self.version}: {state}" + (f" - {first}" if first else "")


@dataclass(frozen=True)
class StatusResult:
    statuses: tuple[InstallStatus, ...]
    modules: tuple[ModuleLine, ...] = ()

    def to_json(self) -> dict[str, object]:
        return {
            "installs": [s.to_json() for s in self.statuses],
            "modules": [m.to_json() for m in self.modules],
        }

    def text(self) -> str:
        text = format_status(self.statuses)
        if self.modules:
            text += "\n\nModules:\n" + "\n".join(m.text() for m in self.modules)
        return text


def module_lines(ctx: Context) -> tuple[ModuleLine, ...]:
    """The installed modules (read-only; a module that cannot answer is reported, not fatal)."""
    lines: list[ModuleLine] = []
    for name in installed_names(ctx.paths.state_dir):
        installed = read_installed(ctx.paths.state_dir, name)
        if installed is None:
            lines.append(ModuleLine(name, "?", False, "damaged: reinstall it"))
            continue
        try:
            status = ctx.module_host().module(name).status(ctx.module_context(name))
        except InstallerError as exc:
            lines.append(ModuleLine(name, str(installed.version), False, f"unusable: {exc}"))
            continue
        lines.append(ModuleLine(name, str(installed.version), status.running, status.summary))
    return tuple(lines)


def run_status(ctx: Context) -> StatusResult:
    return StatusResult(
        tuple(collect_status(ctx.registry(), ctx.docker, ctx.health)), module_lines(ctx)
    )
