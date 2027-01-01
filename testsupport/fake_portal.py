"""A fake module that is not a database: it owns variables, can be edited, and has to be ready.

It stands for any module that keeps a service of its own (a login service, for instance) and
exercises the parts of the contract the database module does not: ``ready``, ``reconfigure``,
``editable_env_names``, and a first-time ``provision`` on an update.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from installer.modulecontract import (
    AppRequest,
    Module,
    ModuleContext,
    ModuleError,
    Provision,
)


class FakePortalConfig:
    def __init__(self, section: Mapping[str, Any]) -> None:
        self.section = dict(section)

    @property
    def env_names(self) -> frozenset[str]:
        return frozenset({"PORTAL_URL", "PORTAL_SECRET"})

    @property
    def secret_env_names(self) -> frozenset[str]:
        return frozenset({"PORTAL_SECRET"})

    @property
    def editable_env_names(self) -> frozenset[str]:
        return frozenset({"PORTAL_URL", "PORTAL_SECRET"})

    @property
    def has_app_data(self) -> bool:
        return False


class FakePortalModule(Module):
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.not_ready: str | None = None  # the reason ``ready`` gives
        self.precheck_problems: list[str] = []

    def parse_config(self, raw: Mapping[str, Any], app: str) -> FakePortalConfig:
        return FakePortalConfig(raw)

    def describe(self, config: Any, *, new: bool) -> list[str]:
        return ["Register the application at the portal"] if new else ["Keep the registration"]

    def precheck(self, ctx: ModuleContext, config: Any) -> list[str]:
        self.calls.append("precheck")
        return list(self.precheck_problems)

    def provision(self, request: AppRequest) -> Provision:
        self.calls.append(f"provision:{request.app}")
        return Provision(
            record={"client": request.app, "url": "https://app.example"},
            env={"PORTAL_URL": "https://app.example", "PORTAL_SECRET": "s3cret"},
        )

    def ready(self, ctx: ModuleContext) -> None:
        self.calls.append("ready")
        if self.not_ready is not None:
            raise ModuleError(self.not_ready)

    def reconfigure(self, request: AppRequest, changes: Mapping[str, str]) -> Provision | None:
        self.calls.append(f"reconfigure:{sorted(changes)}")
        url = changes.get("PORTAL_URL")
        if url is not None and not url.startswith("https://"):
            raise ModuleError("The address must start with https://")
        if url is None:
            return None  # accepted as typed
        return Provision(record={**dict(request.record or {}), "url": url}, env={"PORTAL_URL": url})
