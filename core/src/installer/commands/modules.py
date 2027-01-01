"""Modules: list, show, install, update, remove (menu *Modules*, ``installer modules ...``)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from ..app import Context
from ..modulemanager import ModuleInfo, ModuleListing
from ..versions import Version


def format_listing(listing: ModuleListing) -> str:
    if not listing.rows:
        text = "There are no modules."
    else:
        width = max(len(r.name) for r in listing.rows)
        lines = []
        for row in listing.rows:
            latest = str(row.latest) if row.latest is not None else "-"
            installed = str(row.installed) if row.installed is not None else "-"
            note = f"  {row.note}" if row.note else ""
            lines.append(
                f"{row.name:<{width}}  latest {latest:<10} installed {installed:<10} {row.state}{note}"
            )
        text = "\n".join(lines)
    if listing.error:
        text += f"\n\nThe list of available modules could not be read: {listing.error}"
    return text


def listing_json(listing: ModuleListing) -> dict[str, object]:
    return {
        "modules": [
            {
                "name": r.name,
                "title": r.title,
                "latest": str(r.latest) if r.latest else None,
                "installed": str(r.installed) if r.installed else None,
                "state": r.state,
                "note": r.note,
            }
            for r in listing.rows
        ],
        "error": listing.error,
    }


def format_info(info: ModuleInfo) -> str:
    row = info.row
    lines = [
        f"{row.name} - {row.title}",
        f"  latest:       {row.latest or '-'}",
        f"  installed:    {row.installed or '-'}  ({row.state})",
    ]
    if info.description:
        lines.append(f"  about:        {info.description}")
    if info.depends_on:
        lines.append(f"  depends on:   {', '.join(info.depends_on)}")
    if info.needed_by_modules:
        lines.append(f"  needed by:    modules {', '.join(info.needed_by_modules)}")
    if info.needed_by_apps:
        lines.append(f"  used by:      applications {', '.join(info.needed_by_apps)}")
    if info.location:
        lines.append(f"  folder:       {info.location}")
    if info.status is not None:
        lines.append("  status:")
        lines.extend("    " + line for line in info.status.summary.splitlines())
    if info.problem:
        lines.append(f"  problem:      {info.problem}")
    return "\n".join(lines)


def info_json(info: ModuleInfo) -> dict[str, object]:
    row = info.row
    return {
        "name": row.name,
        "title": row.title,
        "latest": str(row.latest) if row.latest else None,
        "installed": str(row.installed) if row.installed else None,
        "state": row.state,
        "description": info.description,
        "dependsOn": list(info.depends_on),
        "neededByModules": list(info.needed_by_modules),
        "neededByApps": list(info.needed_by_apps),
        "problem": info.problem,
        "folder": info.location,
        "status": info.status.summary if info.status else None,
    }


def run_list(ctx: Context) -> ModuleListing:
    return ctx.module_manager().listing()


def run_info(ctx: Context, name: str) -> ModuleInfo:
    return ctx.module_manager().info(name)


def run_install(
    ctx: Context, name: str, *, version: Version | None, options: Sequence[str]
) -> list[str]:
    done = ctx.module_manager().install([name], version=version, options=options)
    return [f"{m.name} {m.version}" for m in done]


def run_update(ctx: Context, name: str, version: Version | None) -> str:
    manager = ctx.module_manager()
    updated = manager.update(name, version)
    return f"{name} {updated.version}" if updated is not None else f"{name} is up to date."


def run_update_all(ctx: Context) -> list[str]:
    manager = ctx.module_manager()
    lines: list[str] = []
    for row in manager.listing().rows:
        if row.installed is None or row.latest is None or row.latest <= row.installed:
            continue
        updated = manager.update(row.name, None)
        if updated is not None:
            lines.append(f"{row.name} {updated.version}")
    return lines or ["Every installed module is up to date."]


def run_remove(ctx: Context, name: str, *, purge: bool, final_backup: str | None) -> str:
    ctx.module_manager().remove(
        name, purge=purge, final_backup=Path(final_backup) if final_backup else None
    )
    return f"The module {name} is removed."


def to_json_text(data: dict[str, object]) -> str:
    return json.dumps(data, indent=2)
