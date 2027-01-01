"""How an operation talks to whoever started it, without knowing who that is.

An operation (install, back up, restore, ...) never uses the terminal interface. It *notifies*
(text, progress) and *asks* named questions through a :class:`Channel`:

* the menu supplies :class:`~installer.ui.channel.UiChannel`, which shows dialogs;
* a script supplies :class:`HeadlessChannel`, which answers from a :class:`Policy` built from
  its command-line switches. Anything the caller did not allow explicitly is refused with
  :class:`NeedsHuman`, before the operation has changed what it must not.

This module imports nothing from the ``ui`` package, so the model can depend on it.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, TextIO

from .errors import InstallerError


class Decision(Enum):
    """The kinds of decision an operation can ask for."""

    CONFIRM_PLAN = "confirm-plan"  # the confirmation the plan requires (a yes/no or a phrase)
    ACCEPT_COMPOSE = "accept-compose"  # risky lines in the compose file
    CONTINUE_WITHOUT_BACKUP = "continue-without-backup"
    STOP_APP_FOR_BACKUP = "stop-app-for-backup"
    RESTORE_DATABASE = "restore-database"  # typed: the database name
    RESTORE_VOLUMES = "restore-volumes"  # typed: the application name
    RECOVERY = "recovery"  # what to do after a failed start (a choice)
    DATABASE_CHOICE = "database-choice"  # which Postgres, or what to do with existing objects
    ENV_VALUE = "env-value"  # the new release needs a variable only a person can decide
    RETENTION = "retention"  # delete backups older than a year (a choice)
    MODULE_INSTALL = "module-install"  # install modules (and their dependencies)
    MODULE_UPDATE = "module-update"  # update a module (what it interrupts is listed)
    MODULE_REMOVE = "module-remove"  # typed: the module name
    MODULE_PURGE = "module-purge"  # typed: the module name, its data is destroyed too
    APP_REMOVE = "app-remove"  # typed: the application name


@dataclass(frozen=True)
class Question:
    decision: Decision
    prompt: str
    title: str = ""
    # For a typed confirmation: the exact text that has to be given.
    expected: str | None = None
    # The preselected answer of a yes/no dialog (a headless run never uses it).
    default: bool = False
    # What a script has to pass to answer this question (shown when it is refused).
    hint: str = ""


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    detail: str = ""


class NeedsHuman(InstallerError):
    """An operation needs a decision that a non-interactive run is not allowed to make."""

    def __init__(self, question: Question) -> None:
        hint = f"{chr(10)}{question.hint}" if question.hint else ""
        super().__init__(f"A human decision is needed: {question.prompt}{hint}")
        self.question = question


class Progress(Protocol):
    def update(self, percent: int, text: str | None = None) -> None: ...


class Channel(Protocol):
    def ask(self, question: Question) -> bool:
        """``True`` to go ahead, ``False`` to decline (a typed answer that does not match)."""

    def choose(
        self,
        question: Question,
        options: Sequence[Option],
        *,
        safe: str | None,
        default: str | None = None,
    ) -> str:
        """The key of the chosen option. ``safe`` is the option that changes nothing; a
        headless run takes it (and Esc in a dialog), and with ``None`` it needs a human.
        ``default`` is the preselected entry of a dialog."""

    def notify(self, text: str, *, title: str = "", scroll: bool = False) -> None: ...

    def progress(
        self, title: str, text: str = ""
    ) -> contextlib.AbstractContextManager[Progress]: ...


@dataclass
class Policy:
    """The non-interactive answers: only what the caller allowed explicitly is accepted.

    ``allowed`` lists the yes/no decisions answered *yes*; ``typed`` maps a typed-confirmation
    decision to the words the caller supplied. Anything else raises :class:`NeedsHuman`.
    """

    allowed: frozenset[Decision] = frozenset()
    typed: Mapping[Decision, str] = field(default_factory=dict)
    asked: list[Question] = field(default_factory=list)

    def ask(self, question: Question) -> bool:
        self.asked.append(question)
        if question.expected is not None:
            given = self.typed.get(question.decision)
            if given is not None and given == question.expected:
                return True
            raise NeedsHuman(question)
        if question.decision in self.allowed:
            return True
        raise NeedsHuman(question)


class _NullProgress:
    def update(self, percent: int, text: str | None = None) -> None:
        pass


class HeadlessChannel:
    """The channel of a script: answers from a :class:`Policy`, messages go to stderr."""

    def __init__(self, policy: Policy | None = None, *, stream: TextIO | None = None) -> None:
        self.policy = policy or Policy()
        self._stream = stream

    def ask(self, question: Question) -> bool:
        return self.policy.ask(question)

    def choose(
        self,
        question: Question,
        options: Sequence[Option],
        *,
        safe: str | None,
        default: str | None = None,
    ) -> str:
        self.policy.asked.append(question)
        if safe is None:
            raise NeedsHuman(question)
        return safe

    def notify(self, text: str, *, title: str = "", scroll: bool = False) -> None:
        stream = self._stream or sys.stderr
        print((f"[{title}] " if title else "") + text, file=stream)

    @contextlib.contextmanager
    def progress(self, title: str, text: str = "") -> Iterator[Progress]:
        yield _NullProgress()
