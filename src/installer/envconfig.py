"""Deciding the values of the application's environment variables.

:class:`EnvConfigurator` is the extension point used by the installer; the interactive wizard
(T.3) implements it too. :class:`DefaultEnvConfigurator` is the non-interactive variant: fixed
values and defaults, generated secrets, and an error for a required value it cannot invent.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from .channel import Decision, NeedsHuman, Question
from .envfile import generate_secret, validate_pair
from .errors import InstallerError
from .logging_ import Redactor
from .manifest import EnvVar, Manifest


class EnvConfigError(InstallerError):
    """A variable has no valid value. The message is user-facing."""


@dataclass(frozen=True)
class EnvChanges:
    """What to write into ``.env.production``: values to set and names to delete."""

    set: Mapping[str, str] = field(default_factory=dict)
    remove: tuple[str, ...] = ()


class EnvConfigurator(ABC):
    @abstractmethod
    def configure(
        self,
        manifest: Manifest,
        existing: Mapping[str, str],
        *,
        is_new: bool,
        previous_names: Collection[str] = (),
    ) -> EnvChanges:
        """Decide the values.

        ``existing`` is the current ``.env.production`` (empty for a new installation). For an
        update only variables missing from ``existing`` are decided. ``previous_names`` are the
        variables the installed release declared; those no longer declared are returned in
        ``remove``.
        """


def check_value(item: EnvVar, value: str) -> str | None:
    """Return an error message if ``value`` is not acceptable for ``item``, else ``None``."""
    if item.min_length is not None and len(value) < item.min_length:
        return f"{item.name} must be at least {item.min_length} characters long."
    if item.validate is not None and re.fullmatch(item.validate, value) is None:
        return f"The value of {item.name} does not match the required format."
    try:
        validate_pair(item.name, value)
    except InstallerError as exc:
        return str(exc)
    return None


class DefaultEnvConfigurator(EnvConfigurator):
    def __init__(self, redactor: Redactor) -> None:
        self._redactor = redactor

    def configure(
        self,
        manifest: Manifest,
        existing: Mapping[str, str],
        *,
        is_new: bool,
        previous_names: Collection[str] = (),
    ) -> EnvChanges:
        values: dict[str, str] = {}
        for item in manifest.env:
            if item.secret and item.name in existing:
                self._redactor.register(existing[item.name])
            if item.fixed is not None:
                values[item.name] = item.fixed
                continue
            if item.name in existing:
                continue
            value = self._decide(item)
            if value is None:
                continue
            error = check_value(item, value)
            if error is not None:
                raise EnvConfigError(error)
            if item.secret:
                self._redactor.register(value)
            values[item.name] = value

        declared = {item.name for item in manifest.env}
        if manifest.database is not None:
            declared.add(manifest.database.url_env)
        removed = tuple(
            name for name in previous_names if name not in declared and name in existing
        )
        return EnvChanges(values, removed)

    @staticmethod
    def _decide(item: EnvVar) -> str | None:
        if item.default is not None:
            return item.default
        if item.secret and item.generate_bytes is not None:
            return generate_secret(item.generate_bytes)
        if item.required:
            raise EnvConfigError(
                f"{item.name} is required, but it has no default and cannot be generated."
            )
        return None


class StrictEnvConfigurator(DefaultEnvConfigurator):
    """For unattended updates: a new variable is added only if its value is a plain default.

    Anything a person would have to decide (a required value without a default, a secret that
    would have to be generated, and so be recorded in the vault) raises :class:`NeedsHuman`
    before the update has changed anything.
    """

    @staticmethod
    def _decide(item: EnvVar) -> str | None:
        if item.default is not None:
            return item.default
        if not item.required:
            return None
        raise NeedsHuman(
            Question(
                Decision.ENV_VALUE,
                f"The new release needs the variable {item.name}, which has no default.",
                hint="Update from the menu, or add it to shared/.env.production first.",
            )
        )


class ProvidedEnvConfigurator(DefaultEnvConfigurator):
    """For an unattended new installation: values from a file, defaults for the rest.

    Names in the file must be variables the release declares (a typo is an error, not a
    silently ignored line). Everything else follows :class:`DefaultEnvConfigurator`: defaults,
    generated secrets, and an error for a required value nobody supplied.
    """

    def __init__(self, redactor: Redactor, provided: Mapping[str, str]) -> None:
        super().__init__(redactor)
        self._provided = dict(provided)

    def configure(
        self,
        manifest: Manifest,
        existing: Mapping[str, str],
        *,
        is_new: bool,
        previous_names: Collection[str] = (),
    ) -> EnvChanges:
        items = {i.name: i for i in manifest.env if i.fixed is None}
        unknown = sorted(set(self._provided) - set(items))
        if unknown:
            raise EnvConfigError(
                "The environment file sets variables the release does not declare: "
                + ", ".join(unknown)
            )
        supplied = {k: v for k, v in self._provided.items() if k not in existing}
        # What is supplied counts as already decided, so the defaults leave it alone.
        base = super().configure(
            manifest, {**existing, **supplied}, is_new=is_new, previous_names=previous_names
        )
        values = dict(base.set)
        for name, value in supplied.items():
            error = check_value(items[name], value)
            if error is not None:
                raise EnvConfigError(error)
            if items[name].secret:
                self._redactor.register(value)
            values[name] = value
        return EnvChanges(values, base.remove)
