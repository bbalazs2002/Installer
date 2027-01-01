"""Unattended updates and rollbacks through the command line (the strict mode).

Anything that needs a person is skipped with exit code 4 *before* the application, its data or
its current link has been touched.
"""

import json
import unittest
from typing import Any

from testsupport.fake_release import COMPOSE

from installer.state import load_install_info

from .test_cli import CliTestCase


class UpdateCase(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.run_install("0.1.0")
        self.docker.calls.clear()
        self.ui.calls.clear()

    def installed(self) -> str:
        info = load_install_info(self.target)
        assert info is not None
        return info.version

    def untouched(self) -> None:
        self.assertEqual(self.installed(), "0.1.0")
        self.assertNotIn("compose_up", self.docker.names())
        self.assertNotIn("compose_stop", self.docker.names())
        self.assertEqual(list((self.target / "backups").glob("*")), [])
        self.assertEqual((self.target / "current").resolve().name, "0.1.0")


class PlainUpdateTests(UpdateCase):
    def test_nothing_to_do_when_up_to_date(self) -> None:
        code, out, _ = self.run_cli("update", "investment")
        self.assertEqual(code, 0)
        self.assertIn("up to date", out)
        self.assertNotIn("compose_up", self.docker.names())

    def test_a_newer_release_is_installed(self) -> None:
        self.publish("0.2.0")
        code, out, _ = self.run_cli("update", "investment")
        self.assertEqual(code, 0, out)
        self.assertIn("updated 0.1.0 -> 0.2.0", out)
        self.assertEqual(self.installed(), "0.2.0")
        self.assertEqual((self.target / "current").resolve().name, "0.2.0")
        self.assertEqual(self.ui.calls, [])  # no dialog, ever

    def test_all_and_json(self) -> None:
        self.publish("0.2.0")
        code, out, _ = self.run_cli("update", "--all", "--json")
        self.assertEqual(code, 0)
        (item,) = json.loads(out)["updates"]
        self.assertEqual(
            (item["app"], item["status"], item["from"], item["to"]),
            ("investment", "updated", "0.1.0", "0.2.0"),
        )

    def test_a_specific_version(self) -> None:
        self.publish("0.3.0")
        self.publish("0.2.0")  # the image of the last published one is what the fake serves
        code, _, _ = self.run_cli("update", "investment", "--to", "0.2.0")
        self.assertEqual(code, 0)
        self.assertEqual(self.installed(), "0.2.0")

    def test_a_new_variable_with_a_default_is_added(self) -> None:
        edits: Any = {
            "env": [
                {"name": "NODE_ENV", "fixed": "production"},
                {"name": "BASE_PATH", "default": "/investment/"},
                {"name": "APIKEY_MASTER_SECRET", "secret": True, "required": True},
                {"name": "FEATURE_X", "default": "off"},
            ]
        }
        self.publish("0.2.0", manifest_edits=edits)
        code, _, _ = self.run_cli("update", "investment")
        self.assertEqual(code, 0)
        self.assertEqual(self.env()["FEATURE_X"], "off")

    def test_usage_errors(self) -> None:
        self.assertEqual(self.run_cli("update")[0], 1)
        self.assertEqual(self.run_cli("update", "investment", "--all")[0], 1)
        self.assertEqual(self.run_cli("update", "--all", "--to", "0.2.0")[0], 1)
        self.assertEqual(self.run_cli("update", "nope")[0], 1)


class NeedsAPersonTests(UpdateCase):
    def test_risky_compose_lines_are_skipped_untouched(self) -> None:
        risky = COMPOSE.replace(
            "    restart: unless-stopped\n", "    restart: unless-stopped\n    privileged: true\n"
        )
        self.publish("0.2.0", compose=risky)
        code, out, err = self.run_cli("update", "investment")
        self.assertEqual(code, 4)
        self.assertIn("needs a person", out)
        self.assertIn("dangerous", out)
        self.assertIn("!! ", err)  # the diff was shown on stderr, for whoever reads the log
        self.untouched()

    def test_a_required_variable_without_a_default_is_skipped_untouched(self) -> None:
        edits: Any = {
            "env": [
                {"name": "NODE_ENV", "fixed": "production"},
                {"name": "APIKEY_MASTER_SECRET", "secret": True, "required": True},
                {"name": "NEW_TOKEN", "required": True},
            ]
        }
        self.publish("0.2.0", manifest_edits=edits)
        code, out, _ = self.run_cli("update", "investment")
        self.assertEqual(code, 4)
        self.assertIn("NEW_TOKEN", out)
        self.assertIn("shared/.env.production", out)
        self.untouched()
        self.assertNotIn("NEW_TOKEN", self.env())

    def test_an_older_release_is_a_rollback(self) -> None:
        self.run_install("0.2.0")
        self.publish("0.0.5")
        self.docker.calls.clear()
        code, out, _ = self.run_cli("update", "investment", "--to", "0.0.5")
        self.assertEqual(code, 4)
        self.assertIn("rollback", out)
        self.assertEqual(self.installed(), "0.2.0")

    def test_the_exit_code_of_all_is_4_when_one_is_skipped_and_none_failed(self) -> None:
        risky = COMPOSE.replace(
            "    restart: unless-stopped\n", "    restart: unless-stopped\n    privileged: true\n"
        )
        self.publish("0.2.0", compose=risky)
        code, _, _ = self.run_cli("update", "--all")
        self.assertEqual(code, 4)


class FailedStartTests(UpdateCase):
    def test_a_release_that_does_not_start_is_reported_and_not_rolled_back(self) -> None:
        edits: Any = {
            "health": {"path": "/healthz", "timeoutSeconds": 1, "versionField": "version"}
        }
        self.publish("0.2.0", manifest_edits=edits)
        self.docker.on_up = lambda project, compose, env: None  # the application never answers
        self.reported_version = None
        code, out, _ = self.run_cli("update", "investment")
        self.assertEqual(code, 1)
        self.assertIn("FAILED", out)
        self.assertEqual((self.target / "current").resolve().name, "0.1.0")  # link not switched
        self.assertTrue((self.target / "releases" / "0.2.0").exists())  # kept for inspection


class RollbackTests(UpdateCase):
    def setUp(self) -> None:
        super().setUp()
        self.run_install("0.2.0")
        self.docker.calls.clear()
        self.ui.calls.clear()

    def test_it_needs_the_confirmation_word(self) -> None:
        code, _, err = self.run_cli("rollback", "investment", "0.1.0")
        self.assertEqual(code, 4)
        self.assertIn("--confirm DOWNGRADE", err)
        self.assertEqual(self.installed(), "0.2.0")
        self.assertNotIn("compose_up", self.docker.names())

    def test_a_wrong_word_changes_nothing(self) -> None:
        code, _, _ = self.run_cli("rollback", "investment", "0.1.0", "--confirm", "yes")
        self.assertEqual(code, 4)
        self.assertEqual(self.installed(), "0.2.0")

    def test_the_confirmed_rollback_goes_back(self) -> None:
        code, out, _ = self.run_cli("rollback", "investment", "0.1.0", "--confirm", "DOWNGRADE")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.installed(), "0.1.0")
        self.assertEqual(self.ui.calls, [])

    def test_an_unavailable_version_is_listed(self) -> None:
        code, _, err = self.run_cli("rollback", "investment", "9.9.9", "--confirm", "DOWNGRADE")
        self.assertEqual(code, 1)
        self.assertIn("available: 0.1.0", err)


if __name__ == "__main__":
    unittest.main()
