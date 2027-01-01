"""Which modules are installed, loading their code, and their dependencies.

A module lives in ``<installer dir>/<name>/``: ``releases/<version>/`` holds the verified files of
each release (``module.json``, the code archive, whatever else the release ships) and ``current``
is a link to the active one. A module is *installed* when ``current/module.json`` is valid; there
is no other register that could drift away from the truth.

The code is loaded lazily: listing modules reads only ``module.json``. Loading puts the release's
code archive on ``sys.path`` (zipimport, standard library) and imports the entry point.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .modulecontract import (
    DESCRIPTOR_NAME,
    Dependency,
    Module,
    ModuleDescriptor,
    ModuleError,
)
from .validators import MODULE_NAME_RE
from .versions import Version

CODE_PACKAGE_PREFIX = "installer_"  # the Python package of module <name> is installer_<name>


@dataclass(frozen=True)
class InstalledModule:
    descriptor: ModuleDescriptor
    release_dir: Path  # the resolved ``releases/<version>`` directory

    @property
    def name(self) -> str:
        return self.descriptor.name

    @property
    def version(self) -> Version:
        return self.descriptor.version


def module_dir(state_dir: Path, name: str) -> Path:
    return state_dir / name


def read_installed(state_dir: Path, name: str) -> InstalledModule | None:
    """The installed release of ``name``, or ``None`` when it is not installed.

    A damaged installation (a broken link, an unreadable descriptor) counts as not installed;
    ``describe_damage`` explains it.
    """
    current = module_dir(state_dir, name) / "current"
    try:
        descriptor = ModuleDescriptor.load(current / DESCRIPTOR_NAME)
    except ModuleError:
        return None
    if descriptor.name != name:
        return None
    return InstalledModule(descriptor, current.resolve())


def describe_damage(state_dir: Path, name: str) -> str | None:
    """Why ``name`` is not usable although its folder has releases, or ``None``."""
    current = module_dir(state_dir, name) / "current"
    if not current.exists() and not current.is_symlink():
        return None
    try:
        descriptor = ModuleDescriptor.load(current / DESCRIPTOR_NAME)
    except ModuleError as exc:
        return str(exc)
    if descriptor.name != name:
        return f"{current / DESCRIPTOR_NAME} describes the module {descriptor.name!r}."
    return None


def installed_names(state_dir: Path) -> list[str]:
    """Names of the folders that hold an installed module, sorted."""
    found: list[str] = []
    if not state_dir.is_dir():
        return found
    for entry in sorted(state_dir.iterdir()):
        if MODULE_NAME_RE.match(entry.name) and entry.is_dir():
            if read_installed(state_dir, entry.name) is not None:
                found.append(entry.name)
    return found


def read_all_installed(state_dir: Path) -> dict[str, InstalledModule]:
    result: dict[str, InstalledModule] = {}
    for name in installed_names(state_dir):
        item = read_installed(state_dir, name)
        if item is not None:
            result[name] = item
    return result


# ---------------------------------------------------------------------------- loading


def code_package(name: str) -> str:
    return CODE_PACKAGE_PREFIX + name.replace("-", "_")


def unload(installed: InstalledModule) -> None:
    """Forget the code of a release (before another release of the module is loaded)."""
    archive = str(installed.release_dir / installed.descriptor.code)
    while archive in sys.path:
        sys.path.remove(archive)
    package = code_package(installed.name)
    for key in [k for k in sys.modules if k == package or k.startswith(package + ".")]:
        del sys.modules[key]
    importlib.invalidate_caches()


def load_code(installed: InstalledModule) -> Module:
    """Import the entry point of an installed release and return its :class:`Module`."""
    descriptor = installed.descriptor
    descriptor.check_api()
    archive = installed.release_dir / descriptor.code
    if not archive.is_file():
        raise ModuleError(
            f"The module {descriptor.name} {descriptor.version} is damaged: {archive} is missing."
        )
    path = str(archive)
    if path not in sys.path:
        sys.path.insert(0, path)
    importlib.invalidate_caches()
    package, _, attribute = descriptor.entry.partition(":")
    try:
        imported = importlib.import_module(package)
        module = getattr(imported, attribute)
    except (ImportError, AttributeError) as exc:
        raise ModuleError(
            f"The module {descriptor.name} {descriptor.version} cannot be loaded: {exc}"
        ) from exc
    if not isinstance(module, Module):
        raise ModuleError(f"The entry point of {descriptor.name} is not a module.")
    return module


class ModuleRegistry:
    """The installed modules of one installer directory, with their loaded code."""

    def __init__(
        self,
        state_dir: Path,
        *,
        loader: Callable[[InstalledModule], Module] = load_code,
    ) -> None:
        self.state_dir = state_dir
        self._loader = loader
        self._loaded: dict[str, tuple[Version, Module]] = {}

    def installed(self) -> dict[str, InstalledModule]:
        return read_all_installed(self.state_dir)

    def installed_module(self, name: str) -> InstalledModule | None:
        return read_installed(self.state_dir, name)

    def is_installed(self, name: str) -> bool:
        return read_installed(self.state_dir, name) is not None

    def get(self, name: str) -> Module:
        """The loaded module ``name``; raises :class:`ModuleError` with the remedy."""
        installed = read_installed(self.state_dir, name)
        if installed is None:
            damage = describe_damage(self.state_dir, name)
            if damage is not None:
                raise ModuleError(f"The module {name} is damaged: {damage}")
            raise ModuleError(
                f"The module {name} is not installed. Install it with: installer modules install {name}"
            )
        return self.load_release(installed)

    def load_release(self, installed: InstalledModule) -> Module:
        """The loaded code of one specific installed release (it need not be ``current``)."""
        name = installed.name
        cached = self._loaded.get(name)
        if cached is not None and cached[0] == installed.version:
            return cached[1]
        if cached is not None:
            unload(installed)
        module = self._loader(installed)
        self._loaded[name] = (installed.version, module)
        return module

    def forget(self, name: str) -> None:
        """Drop the loaded code of ``name`` (after an update or removal)."""
        installed = read_installed(self.state_dir, name)
        self._loaded.pop(name, None)
        if installed is not None:
            unload(installed)

    def adopt(self, name: str, version: Version, module: Module) -> None:
        """Register an already created module object (tests, and modules built into a test)."""
        self._loaded[name] = (version, module)


# ------------------------------------------------------------------------ dependencies


def check_dependencies(
    descriptor: ModuleDescriptor, versions: Mapping[str, Version | None]
) -> list[str]:
    """Problems with the dependencies of ``descriptor`` against ``versions`` (name -> version of
    the installed or planned release, ``None`` when absent)."""
    problems: list[str] = []
    for dep in descriptor.depends_on:
        have = versions.get(dep.name)
        if have is None:
            problems.append(f"{descriptor.name} needs the module {dep.name}, which is missing.")
        elif not dep.versions.contains(have):
            problems.append(
                f"{descriptor.name} needs {dep}, but {dep.name} {have} is installed or planned."
            )
    return problems


def install_order(
    requested: Iterable[str],
    describe: Callable[[str], ModuleDescriptor | None],
    installed: Mapping[str, Version],
) -> list[ModuleDescriptor]:
    """The descriptors to install, dependencies first, for the requested module names.

    ``describe(name)`` returns the descriptor of the release that would be installed (``None``
    if there is no such module). Modules that are already installed with an acceptable version
    are left out. Unknown modules, version conflicts and cycles raise :class:`ModuleError`.
    """
    ordered: list[ModuleDescriptor] = []
    planned: dict[str, Version] = dict(installed)
    state: dict[str, int] = {}  # 1 = in progress, 2 = done

    def visit(name: str, trail: tuple[str, ...], need: Dependency | None) -> None:
        if name in planned and (need is None or need.versions.contains(planned[name])):
            return
        if state.get(name) == 1:
            raise ModuleError("Circular module dependency: " + " -> ".join((*trail, name)))
        descriptor = describe(name)
        if descriptor is None:
            raise ModuleError(f"There is no module named {name!r}.")
        if need is not None and not need.versions.contains(descriptor.version):
            raise ModuleError(
                f"{trail[-1] if trail else 'The request'} needs {need}, "
                f"but the available {name} is {descriptor.version}."
            )
        state[name] = 1
        for dep in descriptor.depends_on:
            visit(dep.name, (*trail, name), dep)
        state[name] = 2
        planned[name] = descriptor.version
        ordered.append(descriptor)

    for name in requested:
        visit(name, (), None)
    return ordered


def dependents(name: str, descriptors: Mapping[str, ModuleDescriptor]) -> list[ModuleDescriptor]:
    """The installed modules that depend on ``name``."""
    return [d for d in descriptors.values() if any(dep.name == name for dep in d.depends_on)]
