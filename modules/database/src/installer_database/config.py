"""What an application asks of the database module (``modules.database`` of ``deploy.json``) and
what the module keeps for the application (the record in ``.install.json``)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from installer.modulecontract import ModuleError
from installer.validators import is_db_identifier, is_env_name

URL_TEMPLATE_FIELDS = frozenset({"user", "password", "host", "port", "database"})
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")
_DB_KEYS = {
    "required", "engine", "description", "urlEnv", "urlTemplate",
    "defaultDatabase", "defaultUser",
}  # fmt: skip


@dataclass(frozen=True)
class DatabaseSpec:
    engine: str
    description: str
    url_env: str
    url_template: str
    default_database: str
    default_user: str

    # The module-config protocol of the core.
    @property
    def env_names(self) -> frozenset[str]:
        return frozenset({self.url_env})

    @property
    def secret_env_names(self) -> frozenset[str]:
        return frozenset({self.url_env})

    @property
    def has_app_data(self) -> bool:
        return True


def _text(data: Mapping[str, Any], key: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ModuleError(f"modules.database.{key} must be text.")
    return value


def parse_database_spec(raw: Mapping[str, Any], app_name: str) -> DatabaseSpec:
    unknown = sorted(set(raw) - _DB_KEYS)
    if unknown:
        raise ModuleError("unknown field(s): " + ", ".join(unknown))
    engine = _text(raw, "engine", "postgres")
    if engine != "postgres":
        raise ModuleError(f"Unsupported database engine: {engine!r} (only postgres for now).")
    for key in ("urlEnv", "urlTemplate"):
        if key not in raw:
            raise ModuleError(f"The field {key} is missing.")
    url_env = _text(raw, "urlEnv")
    if not url_env or not is_env_name(url_env):
        raise ModuleError(f"Invalid urlEnv: {url_env!r}")
    template = _text(raw, "urlTemplate")
    if not template:
        raise ModuleError("urlTemplate must not be empty.")
    bad = set(_PLACEHOLDER_RE.findall(template)) - URL_TEMPLATE_FIELDS
    if bad:
        raise ModuleError(
            "urlTemplate contains an unknown placeholder: "
            + ", ".join(sorted("{" + u + "}" for u in bad))
        )
    fallback = app_name.replace("-", "_")
    default_db = _text(raw, "defaultDatabase", fallback)
    default_user = _text(raw, "defaultUser", fallback)
    for label, value in (("defaultDatabase", default_db), ("defaultUser", default_user)):
        if not is_db_identifier(value):
            raise ModuleError(f"{label} is not a valid identifier: {value!r}")
    return DatabaseSpec(
        engine=engine,
        description=_text(raw, "description", ""),
        url_env=url_env,
        url_template=template,
        default_database=default_db,
        default_user=default_user,
    )


@dataclass(frozen=True)
class DatabaseInfo:
    """Where the application's database lives. Never contains the password."""

    container: str
    network: str
    host: str
    name: str
    user: str
    admin_user: str = "postgres"

    def to_record(self) -> dict[str, Any]:
        return {
            "container": self.container,
            "network": self.network,
            "host": self.host,
            "name": self.name,
            "user": self.user,
            "adminUser": self.admin_user,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> DatabaseInfo:
        def need(key: str) -> str:
            value = record.get(key)
            if not isinstance(value, str) or not value:
                raise ModuleError(f"The database record of the installation has no {key}.")
            return value

        admin = record.get("adminUser")
        return cls(
            container=need("container"),
            network=need("network"),
            host=need("host"),
            name=need("name"),
            user=need("user"),
            admin_user=admin if isinstance(admin, str) and admin else "postgres",
        )


@dataclass(frozen=True)
class DatabaseSetup:
    info: DatabaseInfo
    env: dict[str, str]  # variables to add to .env.production (the database URL)
