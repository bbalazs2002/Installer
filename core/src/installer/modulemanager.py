"""Install, update and remove modules; list them with their latest versions.

The manager is the one place that changes ``<installer dir>/<module>/releases`` and ``current``.
A module's own code does the module-specific work (set the service up, migrate, tear it down)
through the hooks of :class:`~installer.modulecontract.Module`; the manager wraps every call in
the checks that protect the rest of the installation:

* a module is installed together with the modules it depends on, dependencies first;
* a module that an application or another module still needs is never removed;
* an update is refused if it would break another installed module's version range, shows what it
  interrupts and asks, and is undone (the previous release becomes ``current`` again) if it fails;
* removing keeps the module's data unless ``purge`` is given and confirmed by typing the name.
"""

from __future__ import annotations

import argparse
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .channel import Channel, Decision, Question
from .errors import InstallerError
from .github import GitHub
from .logging_ import Logger
from .modulecatalog import Catalog, CatalogEntry, activate
from .modulecontract import (
    Module,
    ModuleContext,
    ModuleDescriptor,
    ModuleError,
    ModuleStatus,
)
from .moduleregistry import (
    InstalledModule,
    ModuleRegistry,
    check_dependencies,
    dependents,
    describe_damage,
    install_order,
    module_dir,
    read_all_installed,
    read_installed,
)
from .versions import Version

STATE_NOT_INSTALLED = "not installed"
STATE_CURRENT = "up to date"
STATE_UPDATE = "update available"
STATE_UNUSABLE = "unusable"

KEEP_RELEASES = 2  # the active release and the one before it


@dataclass(frozen=True)
class ModuleRow:
    name: str
    title: str
    latest: Version | None
    installed: Version | None
    state: str
    note: str = ""


@dataclass(frozen=True)
class ModuleListing:
    rows: tuple[ModuleRow, ...]
    error: str = ""  # why the catalog could not be read (installed modules are still listed)


@dataclass(frozen=True)
class ModuleInfo:
    row: ModuleRow
    description: str
    depends_on: tuple[str, ...]
    needed_by_modules: tuple[str, ...]
    needed_by_apps: tuple[str, ...]
    status: ModuleStatus | None
    problem: str = ""
    location: str = ""


@dataclass
class ModuleManager:
    state_dir: Path
    github: GitHub
    repo: str
    registry: ModuleRegistry
    channel: Channel
    log: Logger
    context: Callable[[str], ModuleContext]
    # Names of the installed applications that use a module (from the installation records).
    apps_using: Callable[[str], list[str]] = field(default=lambda name: [])
    _catalog: Catalog | None = field(default=None, repr=False)

    # ------------------------------------------------------------------ catalog

    def catalog(self) -> Catalog:
        if self._catalog is None:
            self._catalog = Catalog(self.github, self.repo)
        return self._catalog

    def refresh(self) -> None:
        """Forget the remembered release list (the next call asks GitHub again)."""
        self._catalog = None

    def installed(self) -> dict[str, InstalledModule]:
        return read_all_installed(self.state_dir)

    # ------------------------------------------------------------------- listing

    def listing(self) -> ModuleListing:
        installed = self.installed()
        error = ""
        latest: dict[str, CatalogEntry] = {}
        try:
            catalog = self.catalog()
            for name in catalog.names():
                entry = catalog.latest(name)
                if entry is not None:
                    latest[name] = entry
        except InstallerError as exc:
            error = str(exc)
        rows: list[ModuleRow] = []
        for name in sorted(set(latest) | set(installed)):
            rows.append(self._row(name, latest.get(name), installed.get(name)))
        return ModuleListing(tuple(rows), error)

    def _row(
        self, name: str, entry: CatalogEntry | None, installed: InstalledModule | None
    ) -> ModuleRow:
        title = installed.descriptor.title if installed is not None else name
        if entry is not None and installed is None:
            try:
                title = self.catalog().descriptor(entry).title
            except InstallerError:
                pass
        latest = entry.version if entry is not None else None
        current = installed.version if installed is not None else None
        note = ""
        if installed is None:
            damage = describe_damage(self.state_dir, name)
            if damage is not None:
                return ModuleRow(name, title, latest, None, STATE_UNUSABLE, damage)
            state = STATE_NOT_INSTALLED
        else:
            try:
                installed.descriptor.check_api()
            except ModuleError as exc:
                return ModuleRow(name, title, latest, current, STATE_UNUSABLE, str(exc))
            if latest is not None and current is not None and latest > current:
                state = STATE_UPDATE
            else:
                state = STATE_CURRENT
        return ModuleRow(name, title, latest, current, state, note)

    def info(self, name: str) -> ModuleInfo:
        listing = self.listing()
        row = next((r for r in listing.rows if r.name == name), None)
        if row is None:
            raise ModuleError(f"There is no module named {name!r}.")
        installed = read_installed(self.state_dir, name)
        descriptor: ModuleDescriptor | None = installed.descriptor if installed else None
        if descriptor is None:
            entry = self.catalog().latest(name)
            if entry is not None:
                descriptor = self.catalog().descriptor(entry)
        status: ModuleStatus | None = None
        problem = row.note if row.state == STATE_UNUSABLE else ""
        if installed is not None and not problem:
            try:
                status = self.registry.get(name).status(self.context(name))
            except InstallerError as exc:
                problem = str(exc)
        descriptors = {n: m.descriptor for n, m in self.installed().items()}
        return ModuleInfo(
            row=row,
            description=descriptor.description if descriptor else "",
            depends_on=tuple(str(d) for d in descriptor.depends_on) if descriptor else (),
            needed_by_modules=tuple(d.name for d in dependents(name, descriptors)),
            needed_by_apps=tuple(self.apps_using(name)),
            status=status,
            problem=problem,
            location=str(module_dir(self.state_dir, name)) if installed else "",
        )

    # ------------------------------------------------------------------- install

    def plan_install(
        self, names: Sequence[str], version: Version | None = None
    ) -> list[CatalogEntry]:
        """The releases that installing ``names`` would install, dependencies first."""
        catalog = self.catalog()
        pinned = {names[0]: version} if names and version is not None else {}

        def entry_of(name: str) -> CatalogEntry | None:
            return catalog.find(name, pinned.get(name))

        def describe(name: str) -> ModuleDescriptor | None:
            entry = entry_of(name)
            return catalog.descriptor(entry) if entry is not None else None

        have = {n: m.version for n, m in self.installed().items()}
        for name in names:
            if name in have:
                raise ModuleError(
                    f"The module {name} is already installed ({have[name]}). "
                    f"Update it with: installer modules update {name}"
                )
        order = install_order(names, describe, have)
        result: list[CatalogEntry] = []
        for descriptor in order:
            entry = entry_of(descriptor.name)
            assert entry is not None
            result.append(entry)
        return result

    def install(
        self,
        names: Sequence[str],
        *,
        version: Version | None = None,
        options: Sequence[str] = (),
        confirm_dependencies: bool = True,
    ) -> list[InstalledModule]:
        """Install the modules ``names`` and what they depend on. ``options`` are the module
        specific arguments of the first name."""
        plan = self.plan_install(names, version)
        extra = [e.name for e in plan if e.name not in names]
        if extra and confirm_dependencies:
            lines = "\n".join(f"  {e.name} {e.version}" for e in plan)
            ask = Question(
                Decision.MODULE_INSTALL,
                f"These modules will be installed (dependencies first):\n{lines}\n\nContinue?",
                title="Install modules",
                default=True,
                hint="Pass the confirmation for installing the required modules.",
            )
            if not self.channel.ask(ask):
                raise ModuleError("The installation of the modules was cancelled.")
        done: list[InstalledModule] = []
        for entry in plan:
            argv = options if entry.name == names[0] else ()
            done.append(self._install_release(entry, argv))
        return done

    def _install_release(self, entry: CatalogEntry, argv: Sequence[str]) -> InstalledModule:
        name = entry.name
        directory = module_dir(self.state_dir, name)
        had_data = directory.exists()
        self.log.info(f"Installing the module {name} {entry.version}")
        release_dir = directory / "releases" / str(entry.version)
        try:
            with self.channel.progress("Modules", f"Downloading {name} {entry.version} ...") as bar:
                bar.update(10)
                descriptor, release_dir = self.catalog().download(entry, directory / "releases")
                bar.update(100)
            installed = InstalledModule(descriptor, release_dir.resolve())
            have = {n: m.version for n, m in self.installed().items()}
            problems = check_dependencies(descriptor, have)
            if problems:
                raise ModuleError(" ".join(problems))
            module = self.registry.load_release(installed)
            options = self._parse_options(module, name, argv)
            activate(directory, descriptor.version)
            ctx = self.context(name)
            blockers = module.install_blockers(ctx)
            if blockers:
                raise ModuleError(
                    f"The module {name} cannot be installed now:\n" + "\n".join(blockers)
                )
            module.install(ctx, options)
        except BaseException:
            self._undo_first_install(name, directory, release_dir, had_data)
            raise
        self.log.info(f"The module {name} {descriptor.version} is installed.")
        return installed

    def _undo_first_install(
        self, name: str, directory: Path, release_dir: Path, had_data: bool
    ) -> None:
        link = directory / "current"
        if link.is_symlink() or link.exists():
            link.unlink()
        self.registry.forget(name)
        shutil.rmtree(release_dir, ignore_errors=True)
        releases = directory / "releases"
        if releases.is_dir() and not any(releases.iterdir()):
            releases.rmdir()
        if not had_data and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()

    @staticmethod
    def _parse_options(module: Module, name: str, argv: Sequence[str]) -> argparse.Namespace:
        parser = argparse.ArgumentParser(
            prog=f"installer modules install {name}", exit_on_error=False
        )
        module.register_install_options(parser)
        try:
            return parser.parse_args(list(argv))
        except (argparse.ArgumentError, SystemExit) as exc:
            raise ModuleError(f"Invalid options for the module {name}: {' '.join(argv)}") from exc

    # -------------------------------------------------------------------- update

    def plan_update(self, name: str, version: Version | None = None) -> CatalogEntry | None:
        """The release to update ``name`` to, or ``None`` if it is up to date."""
        installed = read_installed(self.state_dir, name)
        if installed is None:
            raise ModuleError(
                f"The module {name} is not installed. Install it with: installer modules install {name}"
            )
        entry = self.catalog().find(name, version)
        if entry is None:
            raise ModuleError(
                f"There is no release {version} of the module {name}."
                if version is not None
                else f"The module {name} has no release."
            )
        if entry.version == installed.version:
            return None
        if entry.version < installed.version:
            raise ModuleError(
                f"The installed {name} ({installed.version}) is newer than {entry.version}; "
                "going back to an older release is not supported."
            )
        return entry

    def update(self, name: str, version: Version | None = None) -> InstalledModule | None:
        entry = self.plan_update(name, version)
        if entry is None:
            return None
        current = read_installed(self.state_dir, name)
        assert current is not None
        directory = module_dir(self.state_dir, name)
        old_link = (directory / "current").readlink()
        self.log.info(f"Updating the module {name}: {current.version} -> {entry.version}")
        with self.channel.progress("Modules", f"Downloading {name} {entry.version} ...") as bar:
            bar.update(10)
            descriptor, release_dir = self.catalog().download(entry, directory / "releases")
            bar.update(100)
        new = InstalledModule(descriptor, release_dir.resolve())
        try:
            others = {n: m.version for n, m in self.installed().items() if n != name}
            others[name] = descriptor.version
            problems = check_dependencies(descriptor, others)
            for other in self.installed().values():
                if other.name != name:
                    problems += [
                        p for p in check_dependencies(other.descriptor, others) if name in p
                    ]
            if problems:
                raise ModuleError("The update is not possible: " + " ".join(problems))
            self.registry.forget(name)
            module = self.registry.load_release(new)
            ctx_new = self.context(name)
            blockers = module.install_blockers(ctx_new)
            if blockers:
                raise ModuleError("The update is not possible now:\n" + "\n".join(blockers))
            self._confirm_update(name, current.version, descriptor.version, module, ctx_new)
        except BaseException:
            self.registry.forget(name)
            shutil.rmtree(release_dir, ignore_errors=True)
            raise
        activate(directory, descriptor.version)
        try:
            module.update(self.context(name), current.version)
        except BaseException:
            self.log.error(f"The update of {name} failed; the previous release is active again.")
            link = directory / "current"
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(old_link, target_is_directory=True)
            self.registry.forget(name)
            shutil.rmtree(release_dir, ignore_errors=True)
            raise
        self._prune(directory, keep=descriptor.version, previous=current.version)
        self.log.info(f"The module {name} is now {descriptor.version}.")
        return new

    def _confirm_update(
        self, name: str, old: Version, new: Version, module: Module, ctx: ModuleContext
    ) -> None:
        lines = [f"Update the module {name}: {old} -> {new}."]
        apps = self.apps_using(name)
        users = [*(f"application {a}" for a in apps)]
        users += [
            f"module {d.name}"
            for d in dependents(name, {n: m.descriptor for n, m in self.installed().items()})
        ]
        if users:
            lines.append("In use by: " + ", ".join(users) + ".")
        impact = module.impact_of_update(ctx)
        if impact:
            lines.append("")
            lines.extend(impact)
        lines += ["", "Continue?"]
        ask = Question(
            Decision.MODULE_UPDATE,
            "\n".join(lines),
            title="Update a module",
            default=False,
            hint="Pass the confirmation for the module update (--yes).",
        )
        if not self.channel.ask(ask):
            raise ModuleError("The module update was cancelled.")

    def _prune(self, directory: Path, *, keep: Version, previous: Version) -> None:
        releases = directory / "releases"
        wanted = {str(keep), str(previous)}
        if not releases.is_dir():
            return
        for item in releases.iterdir():
            if item.name not in wanted and item.is_dir() and not item.name.startswith("."):
                shutil.rmtree(item, ignore_errors=True)

    # -------------------------------------------------------------------- remove

    def remove_blockers(self, name: str) -> list[str]:
        """Why ``name`` cannot be removed now (empty when it can)."""
        problems: list[str] = []
        apps = self.apps_using(name)
        if apps:
            problems.append(
                f"These applications use the module {name}: {', '.join(apps)}. Remove them first."
            )
        descriptors = {n: m.descriptor for n, m in self.installed().items()}
        needing = [d.name for d in dependents(name, descriptors)]
        if needing:
            problems.append(
                f"These modules depend on {name}: {', '.join(needing)}. Remove them first."
            )
        return problems

    def remove(self, name: str, *, purge: bool = False, final_backup: Path | None = None) -> None:
        installed = read_installed(self.state_dir, name)
        if installed is None:
            raise ModuleError(f"The module {name} is not installed.")
        problems = self.remove_blockers(name)
        if problems:
            raise ModuleError("\n".join(problems))
        module = self.registry.get(name)
        ctx = self.context(name)
        prompt = f"Remove the module {name} {installed.version}?"
        if purge:
            warnings = module.purge_warnings(ctx)
            prompt = (
                f"Remove the module {name} {installed.version} AND DESTROY ITS DATA.\n"
                + ("\n".join(warnings) + "\n" if warnings else "")
                + f"\nType the module's name ({name}) to confirm."
            )
            decision = Decision.MODULE_PURGE
        else:
            prompt += "\nIts data stays in place and is taken over when it is installed again."
            prompt += f"\n\nType the module's name ({name}) to confirm."
            decision = Decision.MODULE_REMOVE
        ask = Question(
            decision,
            prompt,
            title="Remove a module",
            expected=name,
            hint=f"Pass --confirm {name}.",
        )
        if not self.channel.ask(ask):
            raise ModuleError("The module was not removed.")
        self.log.info(f"Removing the module {name} {installed.version} (purge={purge})")
        module.remove(ctx, purge=purge, final_backup=final_backup)
        directory = module_dir(self.state_dir, name)
        link = directory / "current"
        if link.is_symlink() or link.exists():
            link.unlink()
        shutil.rmtree(directory / "releases", ignore_errors=True)
        self.registry.forget(name)
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
        self.log.info(f"The module {name} is removed.")
