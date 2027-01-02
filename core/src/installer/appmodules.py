"""What the installer asks of the modules an application uses.

The application lists the modules it needs in ``deploy.json`` (``modules``). This class makes
sure they are installed, lets each module check its section, and calls the modules' hooks around
the installation: provision, back up, restore, rotate secrets, release. It is the only place in
the core that iterates over modules for an application; everything else in the installer sees
module records (``InstallInfo.modules``) and the module configs of a manifest.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .envfile import update_env_file
from .logging_ import Logger
from .manifest import Manifest, ManifestError, with_module_configs
from .modulecontract import AppRequest, ModuleError
from .modulehost import ModuleHost
from .state import InstallInfo
from .versions import Version, VersionError

MIN_VERSION_KEY = "minVersion"

# The release files of an application that modules asked for: module -> {name: path}.
ModuleAssets = Mapping[str, Mapping[str, Path]]


@dataclass
class Provisioned:
    records: dict[str, dict[str, Any]] = field(default_factory=dict)


class AppModules:
    def __init__(
        self,
        host: ModuleHost | None,
        log: Logger,
        *,
        ensure: Callable[[Sequence[str]], None] | None = None,
    ) -> None:
        self._host = host
        self._log = log
        self._ensure = ensure

    # ---------------------------------------------------------------- resolving

    def resolve(
        self, manifest: Manifest, *, install_missing: bool = False, strict: bool = True
    ) -> Manifest:
        """``manifest`` with the parsed sections of the modules it uses.

        With ``install_missing`` the modules that are not installed are installed first (the
        ensure callback decides, asks and may refuse). With ``strict`` unusable modules raise;
        without it they are left out (the caller only reads).
        """
        if not manifest.modules:
            return manifest
        names = [use.name for use in manifest.modules]
        if self._host is None:
            if strict:
                raise ModuleError(
                    f"The application needs the module(s) {', '.join(names)}, "
                    "but module support is not set up."
                )
            return manifest
        missing = [n for n in names if not self._host.installed(n)]
        if missing and install_missing and self._ensure is not None:
            self._ensure(missing)
            missing = [n for n in names if not self._host.installed(n)]
        configs: dict[str, Any] = {}
        for use in manifest.modules:
            if use.name in missing:
                if strict:
                    raise ModuleError(
                        f"The application needs the module {use.name}, which is not installed. "
                        f"Install it with: installer modules install {use.name}"
                    )
                continue
            try:
                module = self._host.module(use.name)
                section = dict(use.section)
                self._check_min_version(use.name, section.pop(MIN_VERSION_KEY, None))
                configs[use.name] = module.parse_config(section, manifest.name)
            except ModuleError as exc:
                if strict:
                    raise ManifestError(f"modules.{use.name}: {exc}") from exc
        return with_module_configs(manifest, configs)

    def _check_min_version(self, name: str, wanted: Any) -> None:
        """``minVersion`` of a module's section is the core's: the module never sees it."""
        if wanted is None:
            return
        try:
            needed = Version.parse(wanted)
        except VersionError as exc:
            raise ModuleError(f"minVersion must be a version like 1.2.0, not {wanted!r}.") from exc
        assert self._host is not None
        have = self._host.installed_version(name)
        if have is not None and have < needed:
            raise ModuleError(
                f"needs {name} {needed} or later (installed: {have}): "
                f"installer modules update {name}"
            )

    def not_installed(self, manifest: Manifest) -> list[str]:
        """The modules the application uses that are not installed."""
        if self._host is None:
            return [use.name for use in manifest.modules]
        return [use.name for use in manifest.modules if not self._host.installed(use.name)]

    def unresolved(self, manifest: Manifest) -> list[str]:
        return [u.name for u in manifest.modules if u.name not in manifest.module_configs]

    # ------------------------------------------------------------------ hooks

    def _request(
        self,
        name: str,
        manifest: Manifest,
        records: Mapping[str, Mapping[str, Any]],
        assets: ModuleAssets | None = None,
    ) -> AppRequest:
        assert self._host is not None
        return self._host.request(
            name,
            manifest.name,
            manifest.module_configs.get(name),
            records.get(name),
            (assets or {}).get(name),
        )

    @staticmethod
    def asset_names(manifest: Manifest) -> dict[str, tuple[str, ...]]:
        """The release files each module of the application asked for (module -> names).

        The module says which files it needs (``asset_names`` of its parsed section); the core
        only knows they exist. Modules that ask for nothing are left out.
        """
        found: dict[str, tuple[str, ...]] = {}
        for name, config in manifest.module_configs.items():
            names = tuple(getattr(config, "asset_names", ()) or ())
            if names:
                found[name] = names
        return found

    def describe(
        self, manifest: Manifest, records: Mapping[str, Any] | None
    ) -> dict[str, list[str]]:
        """What each module says it will do for the application, for the plan.

        ``records`` are the modules the installation already has (``None``: a new installation),
        so a module used for the first time is described as new. A module that is not installed
        or cannot describe itself simply has no lines.
        """
        lines: dict[str, list[str]] = {}
        if self._host is None:
            return lines
        for use in manifest.modules:
            config = manifest.module_configs.get(use.name)
            if config is None or not self._host.installed(use.name):
                continue
            new = records is None or use.name not in records
            try:
                lines[use.name] = self._host.module(use.name).describe(config, new=new)
            except ModuleError:
                continue
        return lines

    def newly_used(self, manifest: Manifest, records: Mapping[str, Any]) -> list[str]:
        """The modules the release uses that the installation has no record of yet (an update
        that makes an installed application use a module for the first time)."""
        return [use.name for use in manifest.modules if use.name not in records]

    def prechecks(self, manifest: Manifest, only: Sequence[str] | None = None) -> list[str]:
        problems: list[str] = []
        if not manifest.modules:
            return problems
        for use in manifest.modules:
            if only is not None and use.name not in only:
                continue
            if self._host is None or use.name not in manifest.module_configs:
                continue
            module = self._host.module(use.name)
            problems += module.precheck(
                self._host.context(use.name), manifest.module_configs[use.name]
            )
        return problems

    def provision(
        self,
        manifest: Manifest,
        env_path: Path,
        only: Sequence[str] | None = None,
        assets: ModuleAssets | None = None,
    ) -> Provisioned:
        """Provision the modules of a new installation, or with ``only`` just those."""
        result = Provisioned()
        for use in manifest.modules:
            if only is not None and use.name not in only:
                continue
            assert self._host is not None
            module = self._host.module(use.name)
            outcome = module.provision(self._request(use.name, manifest, {}, assets))
            update_env_file(env_path, outcome.env)
            result.records[use.name] = outcome.record
        return result

    def apply_release(
        self,
        manifest: Manifest,
        records: Mapping[str, Mapping[str, Any]],
        env_path: Path,
        assets: ModuleAssets,
    ) -> dict[str, dict[str, Any]]:
        """Let every module that already holds a record apply what the release carries for it.

        Returns the records the modules replaced (name -> new record). A module's
        :class:`ModuleError` is not caught: the caller decides whether it stops the run.
        """
        changed: dict[str, dict[str, Any]] = {}
        if self._host is None:
            return changed
        for use in manifest.modules:
            if use.name not in records or use.name not in manifest.module_configs:
                continue
            outcome = self._host.module(use.name).apply_release(
                self._request(use.name, manifest, records, assets)
            )
            if outcome is None:
                continue
            update_env_file(env_path, outcome.env)
            changed[use.name] = dict(outcome.record)
        return changed

    def compose_env(self, records: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
        values: dict[str, str] = {}
        for name, record in records.items():
            if self._host is None or not self._host.installed(name):
                continue
            values.update(self._host.module(name).compose_env(record))
        return values

    def backup(
        self,
        manifest: Manifest,
        info: InstallInfo,
        version: str,
        backups_dir: Path,
        now: datetime | None,
    ) -> dict[str, Path]:
        made: dict[str, Path] = {}
        for use in manifest.modules:
            if use.name not in info.modules or self._host is None:
                continue
            module = self._host.module(use.name)
            path = module.backup(
                self._request(use.name, manifest, info.modules), version, backups_dir, now
            )
            if path is not None:
                made[use.name] = path
        return made

    def restore(
        self,
        manifest: Manifest,
        info: InstallInfo,
        module_name: str,
        backup: Path,
        prepare: Callable[[], None] | None = None,
    ) -> None:
        if self._host is None or module_name not in info.modules:
            raise ModuleError(f"This installation has nothing of the module {module_name}.")
        self._host.module(module_name).restore(
            self._request(module_name, manifest, info.modules), backup, prepare
        )

    def owner_of_dump(self, info: InstallInfo, dump: Path) -> str | None:
        """The module whose dump series starts the file name of ``dump``."""
        for name, series in self.series(info).items():
            if dump.name.startswith(series + "-"):
                return name
        return None

    def series(self, info: InstallInfo) -> dict[str, str]:
        """Module name -> the name that starts its dump files, for the modules that have any."""
        found: dict[str, str] = {}
        if self._host is None:
            return found
        for name, record in info.modules.items():
            if not self._host.installed(name):
                continue
            series = self._host.module(name).dump_series(record)
            if series:
                found[name] = series
        return found

    def ready(self, manifest: Manifest) -> None:
        """Wait until every module the application uses is usable (before it is started).

        A module that is missing or reports a problem raises :class:`ModuleError`.
        """
        if not manifest.modules:
            return
        if self._host is None:
            raise ModuleError("The application needs modules, but module support is not set up.")
        for use in manifest.modules:
            if not self._host.installed(use.name):
                raise ModuleError(
                    f"The module {use.name} is not installed. "
                    f"Install it with: installer modules install {use.name}"
                )
            self._host.module(use.name).ready(self._host.context(use.name))

    def owner_of_variable(self, manifest: Manifest, variable: str) -> str | None:
        """The module that writes ``variable`` into ``.env.production`` and lets it be changed."""
        for name, config in manifest.module_configs.items():
            if variable in getattr(config, "editable_env_names", frozenset()):
                return name
        return None

    def reconfigure(
        self,
        manifest: Manifest,
        info: InstallInfo,
        variable: str,
        value: str,
        env_path: Path,
    ) -> tuple[str, dict[str, Any] | None] | None:
        """A person changed a variable a module owns: the module decides what is written.

        Returns ``None`` when no module owns the variable. Otherwise the module's name and its
        new record of the application (``None``: unchanged). The module may refuse with
        :class:`ModuleError`; nothing is written then.
        """
        owner = self.owner_of_variable(manifest, variable)
        if owner is None or self._host is None or owner not in info.modules:
            return None
        outcome = self._host.module(owner).reconfigure(
            self._request(owner, manifest, info.modules), {variable: value}
        )
        if outcome is None:
            update_env_file(env_path, {variable: value})
            return owner, None
        update_env_file(env_path, outcome.env)
        return owner, dict(outcome.record)

    def rotate_secrets(
        self, manifest: Manifest, info: InstallInfo, name: str, env_path: Path
    ) -> None:
        assert self._host is not None
        self._host.module(name).rotate_secrets(
            self._request(name, manifest, info.modules), env_path
        )

    def deprovision(
        self,
        manifest: Manifest,
        info: InstallInfo,
        *,
        keep_data: bool,
        backups_dir: Path,
        version: str,
    ) -> None:
        for use in manifest.modules:
            if use.name not in info.modules or self._host is None:
                continue
            self._host.module(use.name).deprovision(
                self._request(use.name, manifest, info.modules),
                keep_data=keep_data,
                backups_dir=backups_dir,
                version=version,
            )
