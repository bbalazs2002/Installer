"""A fake ``database`` module and a module host that holds modules in memory (core tests)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from installer.channel import Channel
from installer.docker import Docker
from installer.errors import UserAbort
from installer.logging_ import Logger
from installer.modulecontract import (
    AppRequest,
    Module,
    ModuleContext,
    ModuleError,
    Provision,
)
from installer.modulehost import ModuleHost
from installer.moduleregistry import ModuleRegistry

DB_RECORD: dict[str, Any] = {
    "container": "database-postgres-1",
    "network": "shared-infra",
    "host": "postgres",
    "name": "investment",
    "user": "investment",
    "adminUser": "postgres",
}


class FakeDatabaseConfig:
    def __init__(self, url_env: str) -> None:
        self.url_env = url_env

    @property
    def env_names(self) -> frozenset[str]:
        return frozenset({self.url_env})

    @property
    def secret_env_names(self) -> frozenset[str]:
        return frozenset({self.url_env})

    @property
    def has_app_data(self) -> bool:
        return True


class FakeDatabaseModule(Module):
    """Records what the core asks of the database module and writes fake dump files."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.backup_result: Path | None = None
        self.write_backups = True
        self.proceed_without_backup = False  # the user's answer when a backup fails

    def parse_config(self, raw: Mapping[str, Any], app: str) -> FakeDatabaseConfig:
        url_env = raw.get("urlEnv")
        if not isinstance(url_env, str):
            raise ModuleError("urlEnv is missing")
        return FakeDatabaseConfig(url_env)

    def precheck(self, ctx: ModuleContext, config: Any) -> list[str]:
        self.calls.append("precheck")
        return []

    def provision(self, request: AppRequest) -> Provision:
        self.calls.append("create")
        return Provision(
            record=dict(DB_RECORD),
            env={request.config.url_env: "postgresql://investment:pw@postgres/x"},
        )

    def compose_env(self, record: Mapping[str, Any]) -> dict[str, str]:
        return {"DB_NETWORK": str(record["network"])}

    def dump_series(self, record: Mapping[str, Any]) -> str | None:
        return str(record["name"])

    def backup(
        self, request: AppRequest, version: str, backups_dir: Path, now: datetime | None
    ) -> Path | None:
        self.calls.append(f"backup:{version}")
        if not self.write_backups:
            if self.proceed_without_backup:
                return None
            raise UserAbort("Without a backup the operation stops.")
        stamp = now.strftime("%Y%m%dT%H%M%SZ") if now is not None else "20261119T000000Z"
        path = backups_dir / f"investment-{version}-{stamp}.dump"
        path.write_bytes(b"dump")
        self.backup_result = path
        return path

    def restore(self, request: AppRequest, backup: Path, prepare: Any) -> None:
        self.calls.append(f"restore:{backup.name}")
        if prepare is not None:
            prepare()

    def rotatable_secrets(self, config: Any) -> list[tuple[str, str]]:
        return [("Database password", "ALTER ROLE + DATABASE_URL in one step")]

    def rotate_secrets(self, request: AppRequest, env_path: Path) -> None:
        self.calls.append("rotate")

    def deprovision(
        self, request: AppRequest, *, keep_data: bool, backups_dir: Path, version: str
    ) -> None:
        self.calls.append(f"deprovision:keep={keep_data}")
        if keep_data:
            path = backups_dir / f"investment-{version}-20261119T000000Z.dump"
            path.write_bytes(b"dump")
            self.backup_result = path


class MemoryHost(ModuleHost):
    """Modules that live in memory: nothing is read from or installed into a folder."""

    def __init__(
        self,
        modules: Mapping[str, Module],
        context_factory: Callable[[str], ModuleContext],
        state_dir: Path,
    ) -> None:
        self._modules = dict(modules)
        self.context_factory = context_factory
        # No module is installed on disk: the catalog commands see an empty installer folder.
        self.registry = ModuleRegistry(state_dir)

    def installed(self, name: str) -> bool:
        return name in self._modules

    def module(self, name: str) -> Module:
        if name not in self._modules:
            raise ModuleError(f"The module {name} is not installed.")
        return self._modules[name]

    def context(self, name: str) -> ModuleContext:
        return self.context_factory(name)


def simple_context_factory(
    state_dir: Path, docker: Docker, channel: Channel, log: Logger
) -> Callable[[str], ModuleContext]:
    def factory(name: str) -> ModuleContext:
        return ModuleContext(
            name=name,
            state_dir=state_dir,
            docker=docker,
            channel=channel,
            log=log,
            vault=lambda: None,
            clock=lambda: datetime.now(timezone.utc),
            sleep=lambda seconds: None,
            monotonic=lambda: 0.0,
        )

    return factory
