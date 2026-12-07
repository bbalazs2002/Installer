"""The menu's side of :mod:`installer.channel`: every question becomes a dialog."""

from __future__ import annotations

import contextlib
from collections.abc import Sequence

from ..channel import Option, Progress, Question
from .base import Item, Ui, UiBack


class UiChannel:
    def __init__(self, ui: Ui) -> None:
        self.ui = ui

    def ask(self, question: Question) -> bool:
        if question.expected is not None:
            typed = self.ui.text(question.prompt, title=question.title)
            return typed.strip() == question.expected
        return self.ui.confirm(question.prompt, title=question.title, default=question.default)

    def choose(
        self,
        question: Question,
        options: Sequence[Option],
        *,
        safe: str | None,
        default: str | None = None,
    ) -> str:
        items = [Item(o.key, o.label, o.detail) for o in options]
        try:
            return self.ui.menu(
                question.title or question.prompt, items, text=question.prompt, default=default
            )
        except UiBack:
            if safe is None:
                raise
            return safe  # Esc means "change nothing"

    def notify(self, text: str, *, title: str = "", scroll: bool = False) -> None:
        self.ui.message(text, title=title, scroll=scroll)

    def progress(self, title: str, text: str = "") -> contextlib.AbstractContextManager[Progress]:
        return self.ui.progress(title, text)
