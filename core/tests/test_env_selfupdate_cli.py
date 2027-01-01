"""``installer env`` and ``installer self-update`` through the command line."""

import hashlib
import io
import json
import os
import unittest
from unittest import mock

from installer import __version__
from installer.commands.selfupdate import apply_self_update, check_self_update

from .test_cli import CliTestCase
from .test_selfupdate import fake_installer

LONG = "k" * 40


class EnvCliTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.run_install("0.1.0")
        self.docker.calls.clear()
        self.ui.calls.clear()

    def set_value(self, name: str, value: str, *extra: str) -> tuple[int, str, str]:
        with mock.patch("sys.stdin", io.StringIO(value + "\n")):
            return self.run_cli("env", "set", "investment", name, "--stdin", *extra)

    def test_list_masks_every_secret(self) -> None:
        secret = self.env()["APIKEY_MASTER_SECRET"]
        code, out, _ = self.run_cli("env", "list", "investment")
        self.assertEqual(code, 0)
        self.assertIn("BASE_PATH = /investment/", out)
        self.assertNotIn(secret, out)
        code, out, _ = self.run_cli("env", "list", "investment", "--json")
        rows = {r["name"]: r for r in json.loads(out)["variables"]}
        self.assertTrue(rows["APIKEY_MASTER_SECRET"]["secret"])
        self.assertNotIn(secret, out)

    def test_set_a_plain_variable(self) -> None:
        code, out, _ = self.set_value("BASE_PATH", "/new/")
        self.assertEqual(code, 0)
        self.assertEqual(self.env()["BASE_PATH"], "/new/")
        self.assertIn("after a restart", out)
        self.assertNotIn("compose_up", self.docker.names())
        self.assertEqual(self.ui.calls, [])

    def test_set_can_restart_the_application(self) -> None:
        code, out, _ = self.set_value("BASE_PATH", "/new/", "--restart")
        self.assertEqual(code, 0)
        self.assertIn("restarted and is healthy", out)
        self.assertIn("compose_up", self.docker.names())

    def test_a_secret_comes_from_stdin_and_is_never_printed(self) -> None:
        code, out, err = self.set_value("APIKEY_MASTER_SECRET", LONG)
        self.assertEqual(code, 0)
        self.assertEqual(self.env()["APIKEY_MASTER_SECRET"], LONG)
        self.assertNotIn(LONG, out + err)

    def test_the_releases_own_rules_apply(self) -> None:
        before = self.env()["APIKEY_MASTER_SECRET"]
        code, _, err = self.set_value("APIKEY_MASTER_SECRET", "short")
        self.assertEqual(code, 1)
        self.assertIn("at least 32", err)
        self.assertEqual(self.env()["APIKEY_MASTER_SECRET"], before)

    def test_fixed_and_unknown_variables_are_refused(self) -> None:
        self.assertEqual(self.set_value("NODE_ENV", "development")[0], 1)
        self.assertEqual(self.set_value("NOT_DECLARED", "x")[0], 1)
        self.assertEqual(self.env()["NODE_ENV"], "production")

    def test_unknown_application(self) -> None:
        code, _, err = self.run_cli("env", "list", "nope")
        self.assertEqual(code, 1)
        self.assertIn("nope", err)

    def test_the_value_cannot_be_given_on_the_command_line(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_cli("env", "set", "investment", "BASE_PATH", "/x/")


class SelfUpdateCliTests(CliTestCase):
    def publish_installer(self, version: str) -> object:
        data = fake_installer(self.root, version)
        sums = f"{hashlib.sha256(data).hexdigest()}  installer.pyz\n"
        return self.github.add_raw(
            f"v{version}", {"installer.pyz": data, "SHA256SUMS": sums.encode()}
        )

    def test_up_to_date(self) -> None:
        code, out, _ = self.run_cli("self-update")
        self.assertEqual(code, 0)
        self.assertIn("up to date", out)

    def test_check_reports_and_changes_nothing(self) -> None:
        self.publish_installer("9.0.0")
        code, out, _ = self.run_cli("self-update", "--check", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(out), {"current": __version__, "available": True, "latest": "9.0.0"}
        )

    def test_a_development_start_cannot_be_updated(self) -> None:
        self.publish_installer("9.0.0")
        code, _, err = self.run_cli("self-update")
        self.assertEqual(code, 1)
        self.assertIn("development start", err)

    def test_the_command_replaces_the_file_and_keeps_the_old_one(self) -> None:
        release = self.publish_installer("9.0.0")
        pyz = self.state_dir / "installer.pyz"
        pyz.write_bytes(b"OLD-INSTALLER")
        os.chmod(pyz, 0o750)
        self.ctx.pyz_path = pyz
        check = check_self_update(self.ctx)
        self.assertTrue(check.available)
        result = apply_self_update(self.ctx, release)  # type: ignore[arg-type]
        self.assertEqual(result.new_version, "9.0.0")
        self.assertEqual((self.state_dir / "installer.pyz.previous").read_bytes(), b"OLD-INSTALLER")


if __name__ == "__main__":
    unittest.main()
