"""The modules as the rest of the core sees them: loaded code and the context to call it with."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .modulecontract import AppRequest, DependencyHandle, Module, ModuleContext, ModuleError
from .moduleregistry import ModuleRegistry
from .versions import Version


class ModuleHost:
    """The installed modules (loaded on demand) and the context to call them with."""

    def __init__(
        self, registry: ModuleRegistry, context_factory: Callable[[str], ModuleContext]
    ) -> None:
        self.registry = registry
        self.context_factory = context_factory

    def installed(self, name: str) -> bool:
        return self.registry.is_installed(name)

    def installed_version(self, name: str) -> Version | None:
        """The installed version of ``name`` (``None``: not installed, or not known)."""
        found = self.registry.installed_module(name)
        return found.version if found is not None else None

    def module(self, name: str) -> Module:
        return self.registry.get(name)

    def context(self, name: str) -> ModuleContext:
        return self.context_factory(name)

    def request(
        self,
        name: str,
        app: str,
        config: Any,
        record: Mapping[str, Any] | None,
        assets: Mapping[str, Path] | None = None,
    ) -> AppRequest:
        return AppRequest(self.context(name), app, config, record, assets or {})

    def dependency(self, requester: str, name: str) -> DependencyHandle:
        """``name`` as a dependency of the installed module ``requester``.

        Only what the requester's descriptor lists in ``dependsOn`` may be used, and only in
        a version inside the declared range.
        """
        asker = self.registry.installed_module(requester)
        declared = {d.name: d for d in asker.descriptor.depends_on} if asker is not None else {}
        wanted = declared.get(name)
        if wanted is None:
            raise ModuleError(
                f"The module {requester} may not use {name}: it is not in its dependsOn."
            )
        present = self.registry.installed_module(name)
        if present is None:
            raise ModuleError(
                f"The module {requester} needs {name}, which is not installed. "
                f"Install it with: installer modules install {name}"
            )
        if not wanted.versions.contains(present.version):
            raise ModuleError(
                f"The module {requester} needs {wanted}, but {name} {present.version} is installed."
            )
        return DependencyHandle(name, present.version, self.module(name), self.context(name))
