"""Stop, start or restart one optional service of an installed application, or list them."""

from __future__ import annotations

from pathlib import Path

from ..app import Context
from ..docker import DockerError
from ..state import InstallRecord
from ..status import collect_status

ACTIONS = ("stop", "start", "restart", "status")


def run_service_rows(ctx: Context, record: InstallRecord) -> list[dict[str, object]]:
    """The services of the application with their state (empty for a single-service one)."""
    (status,) = collect_status([record], ctx.docker, ctx.health)
    return [dict(row) for row in status.services]


def run_service_usage(ctx: Context, record: InstallRecord) -> dict[str, str]:
    """CPU and memory of the running services; empty if Docker cannot tell."""
    _, manifest, _ = ctx.load_install(record)
    try:
        return ctx.docker.service_usage(manifest.project_name)
    except DockerError:
        return {}


def run_service(ctx: Context, record: InstallRecord, service: str, action: str) -> str | None:
    """``stop``, ``start`` or ``restart``; returns a problem text, or ``None`` when all is well."""
    problem = ctx.installer().control_service(Path(record.path), service, action)
    if problem is None:
        ctx.log.info(f"{record.name}: {service} {action} done.")
    return problem
