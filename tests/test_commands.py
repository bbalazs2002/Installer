"""The channel (decisions, policy) and the rule that the command layer never touches the UI."""

import ast
import io
import unittest
from pathlib import Path

from installer.channel import (
    Decision,
    HeadlessChannel,
    NeedsHuman,
    Option,
    Policy,
    Question,
)
from installer.errors import EXIT_NEEDS_HUMAN, InstallerError
from installer.ui.base import UiBack
from installer.ui.channel import UiChannel
from installer.ui.scripted import ScriptedUi

SRC = Path(__file__).resolve().parent.parent / "src" / "installer"
TYPED = Decision.RESTORE_DATABASE


class PolicyTests(unittest.TestCase):
    def test_everything_is_refused_by_default(self) -> None:
        for decision in Decision:
            with self.assertRaises(NeedsHuman):
                Policy().ask(Question(decision, "Go on?"))

    def test_an_allowed_decision_is_accepted_and_others_still_refused(self) -> None:
        policy = Policy(allowed=frozenset({Decision.STOP_APP_FOR_BACKUP}))
        self.assertTrue(policy.ask(Question(Decision.STOP_APP_FOR_BACKUP, "Stop it?")))
        with self.assertRaises(NeedsHuman):
            policy.ask(Question(Decision.CONTINUE_WITHOUT_BACKUP, "Without a backup?"))

    def test_a_typed_confirmation_needs_the_exact_word(self) -> None:
        question = Question(TYPED, "Type the name", expected="investment")
        for given in (None, "", "Investment", "investment "):
            typed = {} if given is None else {TYPED: given}
            with self.assertRaises(NeedsHuman):
                Policy(typed=typed).ask(question)
        self.assertTrue(Policy(typed={TYPED: "investment"}).ask(question))

    def test_allowing_a_typed_decision_is_not_enough(self) -> None:
        policy = Policy(allowed=frozenset({TYPED}))
        with self.assertRaises(NeedsHuman):
            policy.ask(Question(TYPED, "Type it", expected="x"))

    def test_the_refused_question_is_carried_by_the_error(self) -> None:
        question = Question(Decision.ACCEPT_COMPOSE, "Risky lines")
        policy = Policy()
        with self.assertRaises(NeedsHuman) as caught:
            policy.ask(question)
        self.assertIs(caught.exception.question, question)
        self.assertIn("Risky lines", str(caught.exception))
        self.assertEqual(policy.asked, [question])
        self.assertIsInstance(caught.exception, InstallerError)

    def test_the_exit_code(self) -> None:
        self.assertEqual(EXIT_NEEDS_HUMAN, 4)


OPTIONS = [Option("rollback", "Roll back"), Option("keep", "Keep it")]


class HeadlessChannelTests(unittest.TestCase):
    def test_a_choice_takes_the_safe_option_or_needs_a_human(self) -> None:
        channel = HeadlessChannel()
        question = Question(Decision.RECOVERY, "What now?")
        self.assertEqual(channel.choose(question, OPTIONS, safe="keep"), "keep")
        with self.assertRaises(NeedsHuman):
            channel.choose(question, OPTIONS, safe=None)

    def test_messages_go_to_the_given_stream_and_progress_is_silent(self) -> None:
        out = io.StringIO()
        channel = HeadlessChannel(stream=out)
        channel.notify("Hello", title="Backup")
        with channel.progress("Download", "x") as bar:
            bar.update(50, "half")
        self.assertEqual(out.getvalue(), "[Backup] Hello\n")

    def test_questions_are_answered_by_the_policy(self) -> None:
        channel = HeadlessChannel(Policy(allowed=frozenset({Decision.CONFIRM_PLAN})))
        self.assertTrue(channel.ask(Question(Decision.CONFIRM_PLAN, "Sure?")))
        with self.assertRaises(NeedsHuman):
            channel.ask(Question(Decision.ACCEPT_COMPOSE, "Risky?"))


class UiChannelTests(unittest.TestCase):
    def test_a_yes_no_question_becomes_a_confirm_dialog(self) -> None:
        ui = ScriptedUi([True, False])
        channel = UiChannel(ui)
        self.assertTrue(channel.ask(Question(Decision.CONFIRM_PLAN, "Sure?")))
        self.assertFalse(channel.ask(Question(Decision.CONFIRM_PLAN, "Sure?")))

    def test_a_typed_question_compares_the_stripped_text(self) -> None:
        ui = ScriptedUi(["  right  ", "wrong"])
        channel = UiChannel(ui)
        question = Question(TYPED, "Type it", expected="right")
        self.assertTrue(channel.ask(question))
        self.assertFalse(channel.ask(question))

    def test_a_choice_returns_the_key_and_escape_means_the_safe_option(self) -> None:
        question = Question(Decision.RECOVERY, "Careful", title="What now?")
        self.assertEqual(
            UiChannel(ScriptedUi(["rollback"])).choose(question, OPTIONS, safe="keep"), "rollback"
        )
        self.assertEqual(
            UiChannel(ScriptedUi([UiBack])).choose(question, OPTIONS, safe="keep"), "keep"
        )
        with self.assertRaises(UiBack):
            UiChannel(ScriptedUi([UiBack])).choose(question, OPTIONS, safe=None)

    def test_messages_reach_the_ui(self) -> None:
        ui = ScriptedUi()
        UiChannel(ui).notify("Hello", title="T")
        self.assertEqual([c.text for c in ui.calls if c.kind == "message"], ["Hello"])


class LayeringTests(unittest.TestCase):
    @staticmethod
    def imports(path: Path) -> list[str]:
        names: list[str] = []
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                base = ("." * node.level) + (node.module or "")
                names += [base] + [f"{base}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                names += [a.name for a in node.names]
        return names

    @staticmethod
    def touches_ui(name: str) -> bool:
        parts = name.lstrip(".").split(".")
        return "ui" in parts or parts[0].startswith("flows_")

    def test_commands_do_not_import_the_ui(self) -> None:
        offenders = [
            f"{path.name}: {name}"
            for path in sorted((SRC / "commands").glob("*.py"))
            for name in self.imports(path)
            if self.touches_ui(name)
        ]
        self.assertEqual(offenders, [])

    def test_the_channel_does_not_import_the_ui(self) -> None:
        self.assertEqual([n for n in self.imports(SRC / "channel.py") if self.touches_ui(n)], [])

    def test_the_operations_do_not_import_the_ui(self) -> None:
        # Modules that were cleaned of dialogs stay clean. (postgres.py and wizard.py still
        # hold the interactive questions of creating a database and of the .env wizard.)
        for name in ("installer.py", "volumebackup.py", "backup.py"):
            offenders = [n for n in self.imports(SRC / name) if self.touches_ui(n)]
            self.assertEqual(offenders, [], name)


if __name__ == "__main__":
    unittest.main()
