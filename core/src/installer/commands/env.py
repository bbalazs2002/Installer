"""The settings of an installed application: list, change one, restart.

Secrets are never returned: :func:`describe_env` shows them masked. Changing a secret from a
script takes the value as an argument of the function, never from the command line (the CLI
reads it from stdin) and, unlike the menu's rotation, does not touch the vault.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from ..app import Context
from ..envfile import read_env
from ..envmanage import EnvRow, describe_env, edit_value
from ..manifest import module_secret_env_names
from ..state import InstallRecord, save_install_info


def run_env_list(ctx: Context, record: InstallRecord) -> list[EnvRow]:
    _, manifest, layout = ctx.load_install(record)
    return describe_env(manifest, read_env(layout.env_file))


def run_env_set(ctx: Context, record: InstallRecord, name: str, value: str) -> None:
    """Set one declared, non-fixed variable (validated by the release's own rules).

    A variable that a module owns is changed by the module (its ``reconfigure`` hook validates
    it, may refuse, and decides what is written and what it records about the application).
    """
    info, manifest, layout = ctx.load_install(record)
    if ctx.app_modules().owner_of_variable(manifest, name) is not None:
        if name in module_secret_env_names(manifest):
            ctx.log.redactor.register(value)
        outcome = ctx.app_modules().reconfigure(manifest, info, name, value, layout.env_file)
        if outcome is not None:
            owner, new_record = outcome
            if new_record is not None:
                save_install_info(
                    Path(record.path), replace(info, modules={**info.modules, owner: new_record})
                )
        ctx.log.info(f"{record.name}: {name} changed.")
        return
    edit_value(layout.env_file, manifest, name, value, ctx.log.redactor)
    ctx.log.info(f"{record.name}: {name} changed.")


def run_restart(ctx: Context, record: InstallRecord) -> str | None:
    """Restart the application; ``None`` if it is healthy afterwards, else the problem."""
    return ctx.installer().restart(Path(record.path))
