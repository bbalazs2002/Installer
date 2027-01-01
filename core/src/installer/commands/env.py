"""The settings of an installed application: list, change one, restart.

Secrets are never returned: :func:`describe_env` shows them masked. Changing a secret from a
script takes the value as an argument of the function, never from the command line (the CLI
reads it from stdin) and, unlike the menu's rotation, does not touch the vault.
"""

from __future__ import annotations

from pathlib import Path

from ..app import Context
from ..envfile import read_env
from ..envmanage import EnvRow, describe_env, edit_value
from ..state import InstallRecord


def run_env_list(ctx: Context, record: InstallRecord) -> list[EnvRow]:
    _, manifest, layout = ctx.load_install(record)
    return describe_env(manifest, read_env(layout.env_file))


def run_env_set(ctx: Context, record: InstallRecord, name: str, value: str) -> None:
    """Set one declared, non-fixed variable (validated by the release's own rules)."""
    _, manifest, layout = ctx.load_install(record)
    edit_value(layout.env_file, manifest, name, value, ctx.log.redactor)
    ctx.log.info(f"{record.name}: {name} changed.")


def run_restart(ctx: Context, record: InstallRecord) -> str | None:
    """Restart the application; ``None`` if it is healthy afterwards, else the problem."""
    return ctx.installer().restart(Path(record.path))
