"""What an application asks of the auth module (``modules.auth`` of ``deploy.json``) and what
the module keeps: the installation state (``auth.json``, no secrets)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from installer.fsutil import atomic_write_text
from installer.modulecontract import ModuleError
from installer.validators import is_asset_name, is_env_name

CONTAINER = "installer-auth"
PROJECT = "installer-auth"
AUTH_NETWORK = "installer-auth"
DEFAULT_UI_PORT = 2590
DEFAULT_API_PORT = 2591
DEFAULT_SUBNET = "172.29.90.0/24"
DB_NAME = "installer_auth"
DB_USER = "installer_auth"
IMAGE_FILE = "auth-image.tar.gz"
BACKUPS_KEEP = 2  # automatic (before an update) dumps of the service that stay

# The database module is asked for the service's database as any application would ask.
DATABASE_SECTION: dict[str, Any] = {
    "required": True,
    "description": "The accounts, sessions and clients of the auth service.",
    "urlEnv": "DATABASE_URL",
    "urlTemplate": "postgresql://{user}:{password}@{host}:{port}/{database}",
    "defaultDatabase": DB_NAME,
    "defaultUser": DB_USER,
}

# The variables an application gets, and the keys of ``modules.auth.env`` that rename them.
ENV_KEYS = {
    "publicUrl": "AUTH_PUBLIC_URL",
    "apiUrl": "AUTH_API_URL",
    "clientId": "AUTH_CLIENT_ID",
    "clientSecret": "AUTH_CLIENT_SECRET",
    "redirectUri": "AUTH_REDIRECT_URI",
}
_AUTH_KEYS = {"required", "description", "callbackPath", "logoutPath", "access", "env", "branding"}
# What ``modules.auth.branding`` of ``deploy.json`` may say (see docs/theming.md). ``theme`` names
# a release file of the application (a .tar.gz with the style sheet, the logo and the fonts).
_BRANDING_KEYS = {"theme", "logo", "base", "tagline", "defaultLanguage", "homepage"}
BRAND_LANGUAGES = ("en", "hu")

# Settings a maintainer may change (``installer auth config set``): name -> (check, meaning).
SETTINGS: dict[str, str] = {
    "PUBLIC_URL": "the address people use (https://...)",
    "LOGIN_MAX_FAILURES": "failed logins that lock an account (default 5)",
    "IP_LOCKOUT_MINUTES": "minutes an address is blocked after too many failures (default 15)",
    "DEVICE_SESSION_IDLE_DAYS": "days of inactivity that end a browser login (default 14)",
    "DEVICE_SESSION_MAX_DAYS": "days after which a browser login always ends (default 90)",
    "INVITE_VALID_HOURS": "hours an invite or reset link works (default 72)",
    "TRUSTED_PROXIES": "addresses whose X-Forwarded-For is believed (comma separated)",
    "TOTP_ISSUER": "the profile name in the authenticator app (default: the domain of PUBLIC_URL)",
}


def check_url(text: str, what: str) -> str:
    """An https address (plain http only for localhost), without query or fragment."""
    value = text.strip().rstrip("/")
    parts = urlsplit(value)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if parts.scheme not in {"https", "http"} or not parts.hostname:
        raise ModuleError(f"{what} must be an address like https://auth.example.com")
    if parts.scheme == "http" and not local:
        raise ModuleError(f"{what} must use https (plain http is only for localhost).")
    if parts.query or parts.fragment:
        raise ModuleError(f"{what} must not have a query or a fragment.")
    return value


def _homepage(text: str) -> str:
    """A full address, or a path on the application's own address (``/start``)."""
    what = "modules.auth.branding.homepage"
    if not text.startswith("/"):
        return check_url(text, what)
    if text.startswith("//") or any(c in text for c in "?#\\ ") or ".." in text.split("/"):
        raise ModuleError(f"{what} must be a full address or a plain path like /start.")
    return text


@dataclass(frozen=True)
class AuthSpec:
    description: str
    callback_path: str
    access: str
    names: Mapping[str, str] = field(default_factory=lambda: dict(ENV_KEYS))
    logout_path: str = "/"
    branding: Mapping[str, Any] = field(default_factory=dict)  # the settings, without ``theme``
    theme: str | None = None  # the release file with the look's files

    def name(self, key: str) -> str:
        return self.names[key]

    # The module-config protocol of the core.
    @property
    def env_names(self) -> frozenset[str]:
        return frozenset(self.names.values())

    @property
    def secret_env_names(self) -> frozenset[str]:
        return frozenset({self.names["clientSecret"]})

    @property
    def has_app_data(self) -> bool:
        return False

    @property
    def asset_names(self) -> tuple[str, ...]:
        """The release files the module needs (the core downloads and checks them)."""
        return (self.theme,) if self.theme else ()

    @property
    def editable_env_names(self) -> frozenset[str]:
        return frozenset({self.names["redirectUri"]})


def parse_auth_spec(raw: Mapping[str, Any], app: str) -> AuthSpec:
    unknown = sorted(set(raw) - _AUTH_KEYS)
    if unknown:
        raise ModuleError("unknown field(s): " + ", ".join(unknown))
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise ModuleError("modules.auth.description must be text.")
    path = raw.get("callbackPath")
    if not isinstance(path, str) or not re.match(r"^/[A-Za-z0-9._~/%-]*$", path):
        raise ModuleError("modules.auth.callbackPath must be a path like /auth/callback.")
    access = raw.get("access", "all")
    if access not in {"all", "listed"}:
        raise ModuleError("modules.auth.access must be 'all' or 'listed'.")
    names = dict(ENV_KEYS)
    renames = raw.get("env", {})
    if not isinstance(renames, dict):
        raise ModuleError("modules.auth.env must be an object.")
    for key, value in renames.items():
        if key not in ENV_KEYS:
            raise ModuleError(f"modules.auth.env: unknown key {key!r} (use {', '.join(ENV_KEYS)}).")
        if not isinstance(value, str) or not is_env_name(value):
            raise ModuleError(f"modules.auth.env.{key} is not a variable name: {value!r}")
        names[key] = value
    if len(set(names.values())) != len(names):
        raise ModuleError("modules.auth.env gives two variables the same name.")
    logout_path = raw.get("logoutPath", "/")
    if not isinstance(logout_path, str) or not re.match(r"^/[A-Za-z0-9._~/%-]*$", logout_path):
        raise ModuleError("modules.auth.logoutPath must be a path like / or /signed-out.")
    branding = parse_branding(raw.get("branding", {}))
    theme = branding.pop("theme", None)
    return AuthSpec(
        theme=theme,
        description=description,
        callback_path=path,
        access=access,
        names=names,
        logout_path=logout_path,
        branding=branding,
    )


def parse_branding(raw: Any) -> dict[str, Any]:
    """The settings of ``modules.auth.branding`` (the node service checks them again)."""
    if not isinstance(raw, dict):
        raise ModuleError("modules.auth.branding must be an object.")
    unknown = sorted(set(raw) - _BRANDING_KEYS)
    if unknown:
        raise ModuleError("modules.auth.branding: unknown field(s): " + ", ".join(unknown) + ".")
    out: dict[str, Any] = {}
    if "theme" in raw:
        theme = raw["theme"]
        if not isinstance(theme, str) or not is_asset_name(theme) or not theme.endswith(".tar.gz"):
            raise ModuleError(
                "modules.auth.branding.theme must be the name of a .tar.gz release file."
            )
        out["theme"] = theme
    if "logo" in raw:
        logo = raw["logo"]
        if not isinstance(logo, str) or not logo or logo.startswith("/") or ".." in logo:
            raise ModuleError("modules.auth.branding.logo must be a path inside the archive.")
        out["logo"] = logo
    if "base" in raw:
        if raw["base"] not in {"default", "none"}:
            raise ModuleError("modules.auth.branding.base must be 'default' or 'none'.")
        out["base"] = raw["base"]
    if ({"logo", "base"} & set(out)) and "theme" not in out:
        raise ModuleError("modules.auth.branding: logo and base need a theme archive.")
    if "tagline" in raw:
        tagline = raw["tagline"]
        if not isinstance(tagline, dict) or not set(tagline) <= set(BRAND_LANGUAGES):
            raise ModuleError(
                'modules.auth.branding.tagline must be like {"en": "...", "hu": "..."}.'
            )
        for lang, text in tagline.items():
            if not isinstance(text, str) or len(text) > 120 or "\n" in text:
                raise ModuleError(
                    f"modules.auth.branding.tagline.{lang} must be one line of at most 120 characters."
                )
        out["tagline"] = dict(tagline)
    if "defaultLanguage" in raw:
        if raw["defaultLanguage"] not in BRAND_LANGUAGES:
            raise ModuleError("modules.auth.branding.defaultLanguage must be 'en' or 'hu'.")
        out["defaultLanguage"] = raw["defaultLanguage"]
    if "homepage" in raw:
        if not isinstance(raw["homepage"], str):
            raise ModuleError("modules.auth.branding.homepage must be an address.")
        out["homepage"] = _homepage(raw["homepage"])
    return out


# ------------------------------------------------------------------------------ the state


@dataclass
class AuthState:
    """``<installer dir>/auth/auth.json``: how the service is installed. Never a secret."""

    version: str
    image: str
    public_url: str
    ui_port: int
    api_port: int
    subnet: str
    database: dict[str, Any]
    trusted_proxies: list[str]
    path: Path | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": 1,
            "version": self.version,
            "image": self.image,
            "publicUrl": self.public_url,
            "uiPort": self.ui_port,
            "apiPort": self.api_port,
            "subnet": self.subnet,
            "database": self.database,
            "trustedProxies": self.trusted_proxies,
        }

    @classmethod
    def load(cls, path: Path) -> AuthState | None:
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                version=data["version"],
                image=data["image"],
                public_url=data["publicUrl"],
                ui_port=int(data["uiPort"]),
                api_port=int(data["apiPort"]),
                subnet=data["subnet"],
                database=dict(data["database"]),
                trusted_proxies=list(data["trustedProxies"]),
                path=path,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ModuleError(f"{path} is damaged ({exc}); it cannot be used.") from exc

    def save(self) -> None:
        if self.path is None:
            raise ModuleError("The state has no file.")
        atomic_write_text(self.path, json.dumps(self.to_json(), indent=2) + "\n", 0o640)

    @property
    def gateway(self) -> str:
        """The first address of the subnet: where the published ports' traffic comes from."""
        base = self.subnet.split("/")[0].split(".")
        return ".".join([*base[:3], "1"])
