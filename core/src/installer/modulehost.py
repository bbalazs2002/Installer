"""The modules as the rest of the core sees them: loaded code and the context to call it with."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .modulecontract import AppRequest, Module, ModuleContext
from .moduleregistry import ModuleRegistry


class ModuleHost:
    """The installed modules (loaded on demand) and the context to call them with."""

    def __init__(
        self, registry: ModuleRegistry, context_factory: Callable[[str], ModuleContext]
    ) -> None:
        self.registry = registry
        self.context_factory = context_factory

    def installed(self, name: str) -> bool:
        return self.registry.is_installed(name)

    def module(self, name: str) -> Module:
        return self.registry.get(name)

    def context(self, name: str) -> ModuleContext:
        return self.context_factory(name)

    def request(
        self, name: str, app: str, config: Any, record: Mapping[str, Any] | None
    ) -> AppRequest:
        return AppRequest(self.context(name), app, config, record)
