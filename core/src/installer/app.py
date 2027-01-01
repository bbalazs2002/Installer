"""The application context and the main menu (specification 5).

:class:`Context` bundles everything the menu flows need (UI, Docker, token, vault session,
logger) and builds the GitHub client and the installer on demand, so that a token entered in
the settings is picked up immediately.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .appmodules import AppModules
from .channel import Channel, Decision, Question
from .docker import Docker
from .envconfig import EnvConfigurator
from .errors import InstallerError, PrerequisiteError, UserAbort
from .github import GitHub, GitHubAuthError, OfflineGitHub
from .github_http import HttpGitHub
from .health import HealthChecker, http_health
from .identity import PROGRAM
from .installer import MANIFEST_ASSET, Deps, Installer, Layout
from .logging_ import Logger
from .manifest import Manifest, load_manifest
from .modulecontract import ModuleContext, ModuleError
from .modulehost import ModuleHost
from .modulemanager import ModuleManager
from .moduleregistry import ModuleRegistry
from .paths import Paths
from .removal import Remover
from .selfupdate import SELF_REPO, running_pyz
from .state import (
    InstallInfo,
    InstallRecord,
    KnownRepo,
    load_install_info,
    load_installs,
    load_repos,
)
from .tokenstore import TokenStore
from .ui.base import Item, Ui, UiBack
from .ui.channel import UiChannel
from .vault import Vault
from .wizard import InteractiveEnvConfigurator, open_vault_interactive

GithubFactory = Callable[[str], GitHub]


class ExitRequested(Exception):  # noqa: N818 - control flow, not an error
    """Ask the main menu to end (e.g. after a self-update: the new version must be started)."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Context:
    paths: Paths
    ui: Ui
    log: Logger
    docker: Docker
    tokens: TokenStore
    github_factory: GithubFactory = HttpGitHub
    health: HealthChecker = http_health
    clock: Callable[[], datetime] = _utcnow
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    # Optional overrides (tests); ``None`` keeps the Installer's real defaults.
    port_in_use: Callable[[int], bool] | None = None
    disk_free: Callable[[Path], int] | None = None
    allow_named_volumes: bool = False  # tests of the legacy migration only
    env_configurator: EnvConfigurator | None = None
    # How operations ask questions; ``None`` means dialogs through ``ui`` (the menu).
    channel: Channel | None = None
    # The installed modules (``None``: the real ones of the installer directory).
    module_host_override: ModuleHost | None = None
    # The options of the running command for the modules (``ctx.options`` in their hooks).
    module_options: argparse.Namespace | None = None
    module_repo: str = SELF_REPO
    # The registry that already holds the loaded code (the command line loads what it needs).
    module_registry: ModuleRegistry | None = None
    # The ``installer.pyz`` being executed (``None`` outside a zipapp); the self-update target.
    pyz_path: Path | None = field(default_factory=running_pyz)
    _vault: Vault | None = field(default=None, repr=False)
    _host: ModuleHost | None = field(default=None, repr=False)
    _manager: ModuleManager | None = field(default=None, repr=False)
    _github: tuple[str, GitHub] | None = field(default=None, repr=False)

    # --------------------------------------------------------------- collaborators

    def active_channel(self) -> Channel:
        return self.channel or UiChannel(self.ui)

    def github(self) -> GitHub:
        """The GitHub client for the stored token (rebuilt if the token changed)."""
        token = self.tokens.load()
        if token is None:
            raise GitHubAuthError("No GitHub token is set. Enter it in the Settings menu.")
        self.log.redactor.register(token)
        if self._github is None or self._github[0] != token:
            self._github = (token, self.github_factory(token))
        return self._github[1]

    def vault(self) -> Vault | None:
        """The unlocked vault; asks for the master password once per session."""
        if self._vault is None:
            self._vault = open_vault_interactive(
                self.ui, self.paths.vault_file, self.log.redactor, sleep=self.sleep
            )
        return self._vault

    # ---------------------------------------------------------------------- modules

    def module_context(self, name: str) -> ModuleContext:
        return ModuleContext(
            name=name,
            state_dir=self.paths.state_dir,
            docker=self.docker,
            channel=self.active_channel(),
            log=self.log,
            vault=self.vault,
            clock=self.clock,
            sleep=self.sleep,
            monotonic=self.monotonic,
            port_in_use=self.port_in_use,
            ui=None if self.channel is not None else self.ui,
            options=self.module_options,
            dependencies=lambda other: self.module_host().dependency(name, other),
        )

    def module_host(self) -> ModuleHost:
        if self.module_host_override is not None:
            return self.module_host_override
        if self._host is None:
            registry = self.module_registry or ModuleRegistry(self.paths.state_dir)
            self._host = ModuleHost(registry, self.module_context)
        return self._host

    def module_manager(self) -> ModuleManager:
        if self._manager is None:
            host = self.module_host()
            self._manager = ModuleManager(
                state_dir=self.paths.state_dir,
                github=self.github(),
                repo=self.module_repo,
                registry=host.registry,
                channel=self.active_channel(),
                log=self.log,
                context=self.module_context,
                apps_using=self.apps_using_module,
            )
        return self._manager

    def apps_using_module(self, name: str) -> list[str]:
        """Names of the installed applications that keep a record for the module."""
        using: list[str] = []
        for record in self.registry():
            try:
                info = load_install_info(Path(record.path))
            except InstallerError:
                continue
            if info is not None and name in info.modules:
                using.append(record.name)
        return using

    def ensure_modules(self, names: Sequence[str]) -> None:
        """Install the modules an application needs, after one confirmation."""
        manager = self.module_manager()
        plan = manager.plan_install(list(names))
        lines = "\n".join(f"  {e.name} {e.version}" for e in plan)
        ask = Question(
            Decision.MODULE_INSTALL,
            f"The application needs modules that are not installed yet:\n{lines}\n\n"
            "Install them now?",
            title="Modules",
            default=True,
            hint="Pass --install-modules to let the installer install them.",
        )
        if not self.active_channel().ask(ask):
            raise ModuleError("The application needs modules that are not installed.")
        manager.install(list(names), confirm_dependencies=False)

    def app_modules(self) -> AppModules:
        return AppModules(self.module_host(), self.log, ensure=self.ensure_modules)

    def installer(self) -> Installer:
        return Installer(self._deps(self.github()))

    def remover(self) -> Remover:
        """Removing needs no GitHub token; the vault is asked only in a session with a person."""
        return Remover(self._deps(OfflineGitHub()), forget_secrets=self.forget_secrets)

    def forget_secrets(self, app: str) -> str | None:
        """Delete the application's entries of the vault (only when a person can unlock it)."""
        if not Vault.exists(self.paths.vault_file):
            return None
        if self.channel is not None and self._vault is None:
            return (
                f"The vault entries of {app} remain (the vault cannot be unlocked unattended); "
                "delete them in the Passwords menu."
            )
        vault = self.vault()
        if vault is None:
            return f"The vault entries of {app} remain (the vault was not unlocked)."
        names = vault.names(app)
        for name in names:
            vault.delete(app, name)
        if names:
            vault.save()
        return None

    def _deps(self, github: GitHub) -> Deps:
        configurator = self.env_configurator or InteractiveEnvConfigurator(
            self.ui, self.log.redactor, self.vault
        )
        overrides: dict[str, object] = {}
        if self.port_in_use is not None:
            overrides["port_in_use"] = self.port_in_use
        if self.disk_free is not None:
            overrides["disk_free"] = self.disk_free
        return Deps(
            github=github,
            docker=self.docker,
            channel=self.active_channel(),
            log=self.log,
            state_dir=self.paths.state_dir,
            env=configurator,
            modules=self.module_host(),
            ensure_modules=self.ensure_modules,
            health=self.health,
            clock=self.clock,
            sleep=self.sleep,
            monotonic=self.monotonic,
            allow_named_volumes=self.allow_named_volumes,
            **overrides,  # type: ignore[arg-type]
        )

    # ------------------------------------------------------------------------ state

    def registry(self) -> list[InstallRecord]:
        return load_installs(self.paths.installs_file)

    def known_repos(self) -> list[KnownRepo]:
        return load_repos(self.paths.repos_file)

    def load_install(self, record: InstallRecord) -> tuple[InstallInfo, Manifest, Layout]:
        """The recorded state and the manifest of the *installed* release."""
        target = Path(record.path)
        info = load_install_info(target)
        if info is None:
            raise InstallerError(f"There is no installation in {record.path}.")
        layout = Layout(target)
        try:
            manifest = self.app_modules().resolve(
                load_manifest((layout.release_dir(info.version) / MANIFEST_ASSET).read_bytes()),
                strict=False,
            )
        except OSError as exc:
            raise InstallerError(
                f"The installed release's descriptor is unreadable: {exc}"
            ) from exc
        return info, manifest, layout

    def pick_install(self, title: str, *, with_data: bool = False) -> InstallRecord | None:
        """Choose one installed application (``None`` after telling the user there is none).

        With ``with_data`` only applications that have a database or data volumes are offered.
        """
        records = self.registry()
        if with_data:
            records = [r for r in records if self._has_data(r)]
        if not records:
            self.ui.message("There is no suitable installed application.", title=title)
            return None
        if len(records) == 1:
            return records[0]
        by_name = {r.name: r for r in records}
        key = self.ui.menu(
            title,
            [Item(r.name, f"{r.name}  {r.version}", r.path) for r in records],
            text="Which application?",
        )
        return by_name[key]

    def _has_data(self, record: InstallRecord) -> bool:
        try:
            info = load_install_info(Path(record.path))
            if info is None:
                return False
            if self.app_modules().series(info):
                return True
            manifest = load_manifest(
                (Layout(Path(record.path)).release_dir(info.version) / MANIFEST_ASSET).read_bytes()
            )
        except (InstallerError, OSError):
            return False
        return bool(manifest.volumes)


# ------------------------------------------------------------------------- main menu

_MAIN_ITEMS = [
    ("install", "Install / update"),
    ("updates", "Available updates"),
    ("secrets", "Passwords and .env"),
    ("rollback", "Roll back to a previous version"),
    ("backups", "Backups (database and volumes: back up, restore, delete old)"),
    ("remove", "Remove an application"),
    ("status", "Status"),
    ("services", "Services (stop / start optional ones)"),
    ("modules", "Modules (install, update, remove)"),
    ("logs", "Logs"),
    ("settings", "Settings (GitHub token, known repositories)"),
    ("selfupdate", "Update the installer"),
    ("quit", "Quit"),
]


def run_menu(ctx: Context, *, updates_hint: Callable[[], int] | None = None) -> int:
    """The interactive main menu. Returns when the user quits (or presses Esc)."""
    from .flows_data import backup_menu
    from .flows_env import secrets_menu
    from .flows_install import install_flow
    from .flows_misc import (
        logs_screen,
        rollback_screen,
        selfupdate_screen,
        settings_menu,
        status_screen,
        updates_screen,
    )
    from .flows_modules import modules_menu
    from .flows_remove import remove_screen
    from .flows_services import services_screen

    actions: dict[str, Callable[[Context], None]] = {
        "install": lambda c: install_flow(c),
        "updates": updates_screen,
        "secrets": secrets_menu,
        "rollback": rollback_screen,
        "backups": backup_menu,
        "remove": remove_screen,
        "status": status_screen,
        "services": services_screen,
        "modules": modules_menu,
        "logs": logs_screen,
        "settings": settings_menu,
        "selfupdate": selfupdate_screen,
    }
    pending = updates_hint() if updates_hint is not None else 0
    default = "install"
    while True:
        items = []
        for key, label in _MAIN_ITEMS:
            if key == "updates" and pending:
                label += f"  ({pending} updates available)"
            items.append(Item(key, label))
        try:
            choice = ctx.ui.menu(
                "Installer — main menu", items, text=f"{PROGRAM} {__version__}", default=default
            )
        except UiBack:
            return 0
        if choice == "quit":
            return 0
        default = choice
        try:
            run_action(ctx, actions[choice])
        except ExitRequested:
            return 0
        if choice in ("install", "updates"):
            pending = updates_hint() if updates_hint is not None else 0


def run_action(ctx: Context, action: Callable[[Context], None]) -> None:
    """Run one menu action; Esc goes back, expected errors become a message."""
    try:
        action(ctx)
    except UiBack:
        return
    except UserAbort as exc:
        ctx.log.info(f"Cancelled: {exc}")
        ctx.ui.message(str(exc), title="Cancelled")
    except PrerequisiteError as exc:
        ctx.log.error(str(exc))
        ctx.ui.message(str(exc), title="Missing prerequisite")
    except InstallerError as exc:
        ctx.log.error(str(exc))
        ctx.ui.message(str(exc), title="Error")
