"""The services of a multi-service release: which ones are waited for, and how they are doing.

The main service (``mainService``, default ``app``) is judged by the HTTP health endpoint. Any
other service is judged by its compose healthcheck (``health: docker``) or not at all
(``health: none``). A failing ``optional`` service is a warning; any other failure is a failure
of the whole start.
"""

from __future__ import annotations

from dataclasses import dataclass

from .docker import ServiceState
from .manifest import Manifest
from .volumes import ComposeVolumeModel


@dataclass(frozen=True)
class ServicePlan:
    name: str
    main: bool
    optional: bool
    health: str  # "docker" or "none"
    timeout_seconds: int


def plan_services(manifest: Manifest, model: ComposeVolumeModel) -> list[ServicePlan]:
    """Every compose service with the way it is judged. The main service comes first."""
    names = sorted(model.images, key=lambda n: (n != manifest.main_service, n))
    plans: list[ServicePlan] = []
    for name in names:
        spec = manifest.service_by_name(name)
        main = name == manifest.main_service
        if spec is not None and spec.health is not None:
            health = spec.health
        else:
            health = "docker" if name in model.healthchecks else "none"
        if main:
            health = "none"  # the HTTP endpoint decides
        timeout = (
            spec.timeout_seconds
            if spec is not None and spec.timeout_seconds
            else manifest.health_timeout_seconds
        )
        plans.append(ServicePlan(name, main, bool(spec and spec.optional), health, timeout))
    return plans


def verdict(plan: ServicePlan, states: dict[str, ServiceState]) -> tuple[str, str]:
    """``(status, text)`` of one waited service: ``ok``, ``waiting`` or ``failed``."""
    state = states.get(plan.name)
    if state is None:
        return "waiting", "not started yet"
    if state.state in ("exited", "dead"):
        return "failed", f"stopped ({state.state})"
    if state.health == "healthy":
        return "ok", "healthy"
    if state.health == "unhealthy":
        return "waiting", "unhealthy"
    return "waiting", state.health or state.state


def describe(plan: ServicePlan, state: ServiceState | None) -> str:
    """A short status word for ``status`` output."""
    if state is None:
        return "not created"
    if state.state != "running":
        return state.state
    return state.health or "running"
