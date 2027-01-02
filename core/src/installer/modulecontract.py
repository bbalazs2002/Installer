"""The contract between the core and the modules.

A module is a separately released part of the installer (``database``, later ``auth``). The core
installs, updates and removes it, loads its code on demand and talks to it only through this
file: the descriptor (``module.json``), the :class:`Module` base class and the small data types
the hooks exchange. A module never reaches into the core's internals, and the core never names a
module.

The contract has a version, :data:`MODULE_API`. A module declares the version it was written for
and the core refuses to load one it does not support. Additions to the contract that older
modules can ignore keep the number; anything else raises it.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .channel import Channel
from .docker import Docker
from .errors import InstallerError
from .logging_ import Logger
from .validators import MODULE_NAME_RE
from .vault import Vault
from .versions import Version, VersionError

MODULE_API = 2
# Versions of the contract this installer can talk to. API 2 added ``AppRequest.assets`` and the
# :meth:`Module.apply_release` hook; a module of API 1 simply never uses them.
SUPPORTED_APIS = (1, 2)
DESCRIPTOR_NAME = "module.json"

# Commands of the core (and words the command line reserves): a module may not use them as its
# name, because ``installer <module> ...`` must not be ambiguous.
RESERVED_MODULE_NAMES = frozenset(
    {
        "backup",
        "backups",
        "cleanup",
        "env",
        "help",
        "install",
        "modules",
        "plan",
        "remove",
        "restore",
        "rollback",
        "self-update",
        "service",
        "status",
        "update",
        "updates",
        "version",
    }
)


class ModuleError(InstallerError):
    """A module is missing, unusable or incompatible. The message says what to do."""


# ------------------------------------------------------------------------- versions


@dataclass(frozen=True)
class VersionRange:
    """A comma-separated list of comparisons, all of which must hold: ``>=1.0,<2``.

    Operators: ``>=``, ``>``, ``<=``, ``<``, ``==`` (also bare ``1.2.3``). ``1`` and ``1.2`` mean
    ``1.0.0`` and ``1.2.0``. The empty range accepts every version.
    """

    clauses: tuple[tuple[str, Version], ...] = ()

    @classmethod
    def parse(cls, text: str) -> VersionRange:
        clauses: list[tuple[str, Version]] = []
        for part in (p.strip() for p in text.split(",")):
            if not part:
                continue
            match = re.match(r"^(>=|<=|==|>|<)?\s*(\S+)$", part)
            if match is None:
                raise ModuleError(f"Invalid version range: {text!r}")
            op = match[1] or "=="
            number = match[2]
            while number.count(".") < 2 and re.match(r"^v?\d+(\.\d+)*$", number):
                number += ".0"
            try:
                clauses.append((op, Version.parse(number)))
            except VersionError as exc:
                raise ModuleError(f"Invalid version range: {text!r}") from exc
        return cls(tuple(clauses))

    def contains(self, version: Version) -> bool:
        for op, bound in self.clauses:
            ok = {
                ">=": version >= bound,
                ">": version > bound,
                "<=": version <= bound,
                "<": version < bound,
                "==": version == bound,
            }[op]
            if not ok:
                return False
        return True

    def __str__(self) -> str:
        return ",".join(f"{op}{bound}" for op, bound in self.clauses) or "any"


@dataclass(frozen=True)
class Dependency:
    name: str
    versions: VersionRange = VersionRange()

    def __str__(self) -> str:
        return self.name if not self.versions.clauses else f"{self.name} {self.versions}"


# ---------------------------------------------------------------------- the descriptor


@dataclass(frozen=True)
class ModuleDescriptor:
    """``module.json``: what a release of a module is, without loading any of its code."""

    name: str
    version: Version
    title: str
    description: str
    api: int
    entry: str  # ``package.module:attribute``; the attribute is the Module instance
    code: str  # the zip archive with the Python code, relative to the release directory
    depends_on: tuple[Dependency, ...] = ()
    files: tuple[str, ...] = ()  # every file of the release, ``module.json`` excluded

    @classmethod
    def from_json(cls, data: Any, *, origin: str = DESCRIPTOR_NAME) -> ModuleDescriptor:
        if not isinstance(data, dict):
            raise ModuleError(f"{origin} is not a JSON object.")

        def text(key: str, *, required: bool = True) -> str:
            value = data.get(key, "" if not required else None)
            if not isinstance(value, str) or (required and not value):
                raise ModuleError(f"{origin}: the field {key!r} is missing or not text.")
            return value

        name = text("name")
        if not MODULE_NAME_RE.match(name) or name in RESERVED_MODULE_NAMES:
            raise ModuleError(f"{origin}: {name!r} is not a usable module name.")
        try:
            version = Version.parse(text("version"))
        except VersionError as exc:
            raise ModuleError(f"{origin}: the version is not a SemVer number.") from exc
        api = data.get("api")
        if isinstance(api, bool) or not isinstance(api, int):
            raise ModuleError(f"{origin}: the field 'api' is missing or not a number.")
        entry = text("entry")
        if not re.match(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$", entry):
            raise ModuleError(f"{origin}: the entry point {entry!r} is not 'package.module:name'.")
        code = text("code")
        deps: list[Dependency] = []
        raw_deps = data.get("dependsOn", {})
        if not isinstance(raw_deps, dict):
            raise ModuleError(f"{origin}: 'dependsOn' must be an object (name -> version range).")
        for dep_name, spec in raw_deps.items():
            if not isinstance(spec, str) or not MODULE_NAME_RE.match(str(dep_name)):
                raise ModuleError(f"{origin}: invalid dependency {dep_name!r}.")
            deps.append(Dependency(dep_name, VersionRange.parse(spec)))
        files = data.get("files", [])
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            raise ModuleError(f"{origin}: 'files' must be a list of file names.")
        for item in [code, *files]:
            if item.startswith("/") or ".." in Path(item).parts or "\\" in item:
                raise ModuleError(f"{origin}: the file name {item!r} is not allowed.")
        return cls(
            name=name,
            version=version,
            title=text("title"),
            description=text("description", required=False),
            api=api,
            entry=entry,
            code=code,
            depends_on=tuple(deps),
            files=tuple(files),
        )

    @classmethod
    def parse(cls, raw: str | bytes, *, origin: str = DESCRIPTOR_NAME) -> ModuleDescriptor:
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ModuleError(f"{origin} is not valid JSON.") from exc
        return cls.from_json(data, origin=origin)

    @classmethod
    def load(cls, path: Path) -> ModuleDescriptor:
        try:
            return cls.parse(path.read_bytes(), origin=str(path))
        except OSError as exc:
            raise ModuleError(f"Cannot read {path}: {exc}") from exc

    def check_api(self) -> None:
        if self.api not in SUPPORTED_APIS:
            newer = self.api > MODULE_API
            direction = "newer" if newer else "older"
            fix = "Update the installer first." if newer else "Update the module."
            raise ModuleError(
                f"The module {self.name} {self.version} was written for a {direction} module API "
                f"({self.api}) than this installer supports ({MODULE_API}). {fix}"
            )


# ------------------------------------------------------------------ what hooks exchange


@dataclass(frozen=True)
class ModuleContext:
    """What a module may use of the core. Built by the core for every call."""

    name: str
    state_dir: Path  # the installer's directory
    docker: Docker
    channel: Channel
    log: Logger
    vault: Callable[[], Vault | None]
    clock: Callable[[], datetime]
    sleep: Callable[[float], None]
    monotonic: Callable[[], float]
    port_in_use: Callable[[int], bool] | None = None
    ui: Any = None  # the interactive interface, ``None`` in a script
    options: argparse.Namespace | None = None  # the options of the current command
    # Set by the core: resolves a declared dependency (see :meth:`dependency`).
    dependencies: Callable[[str], DependencyHandle] | None = None

    def dependency(self, name: str) -> DependencyHandle:
        """A module this module declared in ``dependsOn`` (the only way modules talk).

        The handle gives the dependency's loaded :class:`Module` and its own context. A module
        a module did not declare, or one that is not installed in an acceptable version, raises
        :class:`ModuleError`: what a module may rely on is exactly what its descriptor says.
        """
        if self.dependencies is None:
            raise ModuleError(f"The module {self.name} cannot reach other modules here.")
        return self.dependencies(name)

    @property
    def module_dir(self) -> Path:
        """The module's folder: its releases and its own data."""
        return self.state_dir / self.name

    @property
    def release_dir(self) -> Path:
        """The files of the installed release (``current``)."""
        return self.module_dir / "current"


class ModuleConfig(Protocol):
    """What the core needs to know about an application's ``modules.<name>`` section."""

    @property
    def env_names(self) -> frozenset[str]:
        """Variables the module writes into ``.env.production`` (the app may not list them)."""
        ...

    @property
    def secret_env_names(self) -> frozenset[str]:
        """Those of them that are secrets (shown masked)."""
        ...

    @property
    def has_app_data(self) -> bool:
        """True when the module holds data the app's migrations act on (the database)."""
        ...

    # Optional (read with ``getattr``, default: none): ``asset_names``, the plain names of the
    # release files of the application the module needs (see :class:`AppRequest`).
    # ``editable_env_names``, the variables of
    # ``env_names`` that a person may change with ``installer env set``. Changing one calls the
    # module's :meth:`Module.reconfigure`.


@dataclass(frozen=True)
class AppRequest:
    """One application as seen by one module."""

    ctx: ModuleContext
    app: str
    config: Any  # the object returned by ``Module.parse_config`` (a ``ModuleConfig``)
    record: Mapping[str, Any] | None  # what ``provision`` stored for this app (JSON data)
    # The release files the module named in ``asset_names``: name -> path, already downloaded and
    # checked. Only :meth:`Module.provision` and :meth:`Module.apply_release` get them, and the
    # paths are valid only during the call (read the content, do not keep the path).
    assets: Mapping[str, Path] = field(default_factory=dict)


@dataclass(frozen=True)
class Provision:
    """The result of :meth:`Module.provision`."""

    record: dict[str, Any]  # kept in the installation record; never a secret
    env: dict[str, str] = field(default_factory=dict)  # added to ``.env.production``


@dataclass(frozen=True)
class DependencyHandle:
    """A declared dependency as seen by the module that uses it.

    Modules communicate in one way only: a module acts as a *consumer* of its dependency, exactly
    as an application does. It asks for what the dependency provides through the dependency's
    per-application hooks (``provision``, ``backup``, ``restore``, ``deprovision`` ...), naming
    itself (or anything else it holds the resources for) as the consumer. What the dependency
    returns (its record, the variables it wants passed on) the consumer keeps in its own state.
    Nothing else crosses the border: no shared files, no private imports.
    """

    name: str
    version: Version
    module: Module
    context: ModuleContext

    def request(
        self,
        consumer: str,
        section: Mapping[str, Any],
        record: Mapping[str, Any] | None = None,
    ) -> AppRequest:
        """The request to pass to a per-application hook of the dependency.

        ``section`` is what an application would write under ``modules.<name>`` in its
        ``deploy.json``; the dependency checks it with its ``parse_config``.
        """
        config = self.module.parse_config(section, consumer)
        return AppRequest(self.context, consumer, config, record)


@dataclass(frozen=True)
class ModuleStatus:
    running: bool | None  # ``None`` when the module has no service
    summary: str
    details: tuple[tuple[str, str], ...] = ()


class Module:
    """The base class of a module. The module's entry point is an instance of a subclass.

    Every hook has a default that does nothing, so a module overrides only what it needs.
    """

    # ----- lifecycle (called by ``installer modules ...``) -----

    def install(self, ctx: ModuleContext, options: argparse.Namespace) -> None:
        """Set the service up. Take over what already exists; ask through ``ctx.channel``.

        ``options`` holds what :meth:`register_install_options` declared.
        """

    def update(self, ctx: ModuleContext, previous: Version) -> None:
        """Move from ``previous`` to this release. Restore the old state if it fails."""

    def remove(self, ctx: ModuleContext, *, purge: bool, final_backup: Path | None) -> None:
        """Stop and delete the service; with ``purge`` the data as well.

        ``final_backup`` is a folder the user named for a last copy of the data, taken before
        anything is destroyed (only meaningful with ``purge``).
        """

    def status(self, ctx: ModuleContext) -> ModuleStatus:
        return ModuleStatus(None, "")

    def ready(self, ctx: ModuleContext) -> None:
        """Wait until the service is usable. The core calls it before every start of an
        application that uses the module (install, update, restart, restore, a service
        start); raise :class:`ModuleError` with the reason when it is not."""

    def install_blockers(self, ctx: ModuleContext) -> list[str]:
        """Why installing or updating this release now would fail (shown before anything runs)."""
        return []

    def impact_of_update(self, ctx: ModuleContext) -> list[str]:
        """What an update interrupts, in words (shown with the confirmation)."""
        return []

    def purge_warnings(self, ctx: ModuleContext) -> list[str]:
        """What ``remove --purge`` would destroy, in words (shown with the confirmation)."""
        return []

    # ----- the command line and the menu -----

    def register_install_options(self, parser: argparse.ArgumentParser) -> None:
        """Options of ``installer modules install <name>``."""

    def register_app_options(self, parser: argparse.ArgumentParser) -> None:
        """Options of ``installer install`` / ``update`` for applications that use the module
        (they reach the hooks as ``ctx.options``)."""

    def register_cli(self, subparsers: Any) -> None:
        """Add the commands of ``installer <name> ...`` to ``subparsers``."""

    def run_cli(self, ctx: ModuleContext, args: argparse.Namespace) -> int:
        """Run a command registered by :meth:`register_cli`; return the exit code."""
        raise ModuleError(f"The module {ctx.name} has no commands.")

    def menu(self, ctx: ModuleContext, ui: Any) -> None:
        """The module's own menu (opened from Modules -> Installed modules)."""

    # ----- applications -----

    def parse_config(self, raw: Mapping[str, Any], app: str) -> ModuleConfig:
        """Check an application's ``modules.<name>`` section; raise ``ModuleError``."""
        raise ModuleError(f"The module {app} cannot be configured by an application.")

    def compose_env(self, record: Mapping[str, Any]) -> dict[str, str]:
        """Variables for the application's ``compose.env`` (e.g. the network it must join)."""
        return {}

    def dump_series(self, record: Mapping[str, Any]) -> str | None:
        """The name that starts the module's dump files in the backup folder, if it has any."""
        return None

    def describe(self, config: Any, *, new: bool) -> list[str]:
        """The module's steps for an application, as plan lines."""
        return []

    def precheck(self, ctx: ModuleContext, config: Any) -> list[str]:
        """Problems that would block a new installation of an application."""
        return []

    def provision(self, request: AppRequest) -> Provision:
        """Prepare what the application needs: on a new installation, and on an update that
        makes the application use the module for the first time.

        It may run again for the same application after an interrupted attempt, so it must
        be idempotent: take over what it created before instead of failing.
        """
        raise ModuleError("This module does not provision applications.")

    def apply_release(self, request: AppRequest) -> Provision | None:
        """The application's release is installed again (an update, a reinstall, a rollback):
        apply what the release carries for the module (``request.assets``).

        Called for modules that already hold a record of the application; the first use still
        goes through :meth:`provision`. It may run more than once for a release, so it must be
        idempotent. Raising :class:`ModuleError` stops an update before the new release is
        activated. ``None`` leaves the record as it is; a :class:`Provision` replaces it (and
        adds its ``env`` to ``.env.production``).
        """
        return None

    def reconfigure(self, request: AppRequest, changes: Mapping[str, str]) -> Provision | None:
        """A person changes one of the module's variables of the application (``installer env
        set``, the menu), e.g. its public address. ``changes`` is ``{NAME: new value}``.

        The module validates the value and raises :class:`ModuleError` to refuse it. What it
        returns is what the core writes: a :class:`Provision` whose ``env`` goes into
        ``.env.production`` and whose ``record`` replaces the module's record of the
        application; ``None`` means "accepted as typed" (the value is written as it is).
        Only names the module listed in ``editable_env_names`` reach this hook; the default
        refuses, so a module's variables stay read-only unless it says otherwise.
        """
        raise ModuleError(f"{', '.join(changes)} cannot be changed here.")

    def backup(
        self, request: AppRequest, version: str, backups_dir: Path, now: datetime | None
    ) -> Path | None:
        """Back up what the module keeps for the application; return the file, if any."""
        return None

    def restore(
        self, request: AppRequest, backup: Path, prepare: Callable[[], None] | None
    ) -> None:
        raise ModuleError("This module cannot restore a backup.")

    def rotatable_secrets(self, config: Any) -> list[tuple[str, str]]:
        """Secrets of the module that can be changed: ``(label, detail)`` pairs for the menu."""
        return []

    def rotate_secrets(self, request: AppRequest, env_path: Path) -> None:
        raise ModuleError("This module has no secrets to rotate.")

    def deprovision(
        self, request: AppRequest, *, keep_data: bool, backups_dir: Path, version: str
    ) -> None:
        """The application is being removed; release what the module holds for it.

        With ``keep_data`` the module first leaves a last copy of what it holds in
        ``backups_dir`` (named after ``version``, the installed version).
        """
