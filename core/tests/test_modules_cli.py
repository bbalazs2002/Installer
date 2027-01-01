"""``installer modules ...`` and ``installer <module> <command>`` end to end."""

import contextlib
import io
import json
import sys
import unittest

from testsupport.fake_module import add_module

from installer.cli import build_parser
from installer.errors import InstallerError
from installer.modulecontract import RESERVED_MODULE_NAMES
from installer.moduleregistry import ModuleRegistry
from installer.state import InstallInfo, load_install_info, save_install_info

from .test_cli import CliTestCase


class ModulesCliCase(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        add_module(self.github, "alpha", "1.0.0")
        self.addCleanup(self._forget_code)

    @staticmethod
    def _forget_code() -> None:
        for key in [k for k in sys.modules if k.startswith("installer_alpha")]:
            del sys.modules[key]
        sys.path[:] = [p for p in sys.path if not p.endswith("alpha.pyz")]


class ModulesCommandTests(ModulesCliCase):
    def test_list_shows_the_catalog(self) -> None:
        code, out, _ = self.run_cli("modules", "list")
        self.assertEqual(code, 0, out)
        self.assertIn("alpha", out)
        self.assertIn("not-installed", out.replace(" ", "-"))

    def test_list_as_json(self) -> None:
        code, out, _ = self.run_cli("modules", "list", "--json")
        self.assertEqual(code, 0)
        (row,) = json.loads(out)["modules"]
        self.assertEqual((row["name"], row["latest"], row["installed"]), ("alpha", "1.0.0", None))

    def test_install_then_the_module_has_its_own_commands(self) -> None:
        code, out, err = self.run_cli("modules", "install", "alpha")
        self.assertEqual(code, 0, err)
        self.assertIn("alpha 1.0.0", out)
        code, out, err = self.run_cli("alpha", "ping")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "pong from alpha 1.0.0")

    def test_a_module_command_before_the_install_is_an_unknown_command(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_cli("alpha", "ping")

    def test_info_and_status_block(self) -> None:
        self.run_cli("modules", "install", "alpha")
        code, out, _ = self.run_cli("modules", "info", "alpha")
        self.assertEqual(code, 0)
        self.assertIn("1.0.0", out)
        code, out, _ = self.run_cli("status")
        self.assertIn("Modules:", out)
        self.assertIn("alpha 1.0.0: running", out)
        code, out, _ = self.run_cli("status", "--json")
        (module,) = json.loads(out)["modules"]
        self.assertEqual((module["name"], module["running"]), ("alpha", True))

    def test_updates_mentions_a_newer_module(self) -> None:
        self.run_cli("modules", "install", "alpha")
        add_module(self.github, "alpha", "1.1.0")
        _, out, _ = self.run_cli("updates")
        self.assertIn("module alpha: 1.0.0 -> 1.1.0", out)

    def test_update_all_and_the_removal_needs_the_typed_name(self) -> None:
        self.run_cli("modules", "install", "alpha")
        add_module(self.github, "alpha", "1.1.0")
        code, out, err = self.run_cli("modules", "update", "--all", "--yes")
        self.assertEqual(code, 0, err)
        self.assertIn("1.1.0", out)
        code, _, err = self.run_cli("modules", "remove", "alpha")
        self.assertEqual(code, 4)
        self.assertIn("--confirm alpha", err)
        code, _, err = self.run_cli("modules", "remove", "alpha", "--confirm", "alpha")
        self.assertEqual(code, 0, err)
        self.assertIsNone(ModuleRegistry(self.state_dir).installed_module("alpha"))

    def test_a_module_in_use_is_not_removed(self) -> None:
        self.run_cli("modules", "install", "alpha")
        self.ui.push(True)
        self.run_install("0.1.0")
        info = load_install_info(self.target)
        assert info is not None
        save_install_info(
            self.target,
            InstallInfo(
                info.name,
                info.repo,
                info.version,
                info.installed_at,
                modules={"alpha": {"x": 1}},
            ),
        )
        code, _, err = self.run_cli("modules", "remove", "alpha", "--confirm", "alpha")
        self.assertNotEqual(code, 0)
        self.assertIn("investment", err)


class UnknownCommandTests(unittest.TestCase):
    def explain(self, word: str, names: object) -> str:
        parser = build_parser({}, [], names)  # type: ignore[arg-type]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            parser.parse_args([word, "status"])
        self.assertEqual(caught.exception.code, 2)
        return err.getvalue()

    def test_without_a_catalog_it_still_points_to_modules_install(self) -> None:
        text = self.explain("database", None)
        self.assertIn("'database' is not a command", text)
        self.assertIn("modules install database", text)
        self.assertIn("modules list", text)

    def test_an_existing_module_is_named_as_such(self) -> None:
        text = self.explain("database", lambda: ["database"])
        self.assertIn("There is a module named 'database'", text)
        self.assertIn("modules install database", text)

    def test_a_typo_suggests_the_closest_module(self) -> None:
        text = self.explain("databse", lambda: ["auth", "database"])
        self.assertIn("no module named 'databse'", text)
        self.assertIn("Did you mean the module 'database'", text)
        self.assertIn("modules install database", text)

    def test_a_typo_of_a_core_command_suggests_the_command(self) -> None:
        text = self.explain("statu", lambda: ["database"])
        self.assertIn("Did you mean 'status'?", text)

    def test_a_word_that_matches_nothing_lists_the_modules(self) -> None:
        text = self.explain("zzzzzz", lambda: ["database"])
        self.assertIn("no module named 'zzzzzz'", text)
        self.assertIn("modules: database", text)

    def test_an_unreadable_catalog_is_said_so(self) -> None:
        def broken() -> list[str]:
            raise InstallerError("no GitHub token is set")

        text = self.explain("database", broken)
        self.assertIn("could not be read (no GitHub token is set)", text)


class ContractTests(unittest.TestCase):
    def test_every_core_command_is_reserved_so_a_module_cannot_shadow_it(self) -> None:
        parser = build_parser({}, [])
        commands: set[str] = set()
        for action in parser._actions:
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict):
                commands |= set(choices)
        self.assertTrue(commands)
        self.assertEqual(sorted(commands - RESERVED_MODULE_NAMES), [])


if __name__ == "__main__":
    unittest.main()
