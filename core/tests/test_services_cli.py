"""``installer service``: stopping optional services, and that the choice survives updates."""

import json
import unittest
from typing import Any

from installer.state import load_install_info

from .test_cli import CliTestCase

WORKER = "worker.tar.gz"


def config(project: str, compose: Any, env: Any) -> dict[str, Any]:
    from installer.envfile import read_env

    tag = read_env(env)["APP_VERSION"]
    return {
        "services": {
            "app": {"image": f"investment:{tag}"},
            "worker": {"image": f"investment-worker:{tag}"},
            "db2": {"image": f"investment-worker:{tag}"},
        },
        "volumes": {},
    }


EDITS = {
    "schemaVersion": 2,
    "images": [
        {"name": "investment", "asset": "image.tar.gz"},
        {"name": "investment-worker", "asset": WORKER},
    ],
    "services": {"worker": {"optional": True}, "db2": {}},
}


class ServiceCliTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.docker.config_handler = config
        self.install("0.1.0")
        self.docker.calls.clear()

    def install(self, version: str) -> None:
        self.run_install(version, manifest_edits=EDITS, extra_images={WORKER: b"w" * 2000})

    def stopped(self) -> tuple[str, ...]:
        info = load_install_info(self.target)
        assert info is not None
        return info.stopped_services

    def test_stop_records_the_choice_and_stops_only_that_service(self) -> None:
        code, out, _ = self.run_cli("service", "investment", "worker", "stop")
        self.assertEqual(code, 0)
        self.assertEqual(self.docker.stop_services, [("worker",)])
        self.assertEqual(self.stopped(), ("worker",))
        self.assertIn("worker: stop done", out)

    def test_start_clears_the_choice(self) -> None:
        self.run_cli("service", "investment", "worker", "stop")
        code, _, _ = self.run_cli("service", "investment", "worker", "start")
        self.assertEqual(code, 0)
        self.assertEqual(self.docker.up_services[-1], ("worker",))
        self.assertEqual(self.stopped(), ())

    def test_restart_stops_and_starts(self) -> None:
        code, _, _ = self.run_cli("service", "investment", "worker", "restart")
        self.assertEqual(code, 0)
        self.assertEqual(self.docker.stop_services, [("worker",)])
        self.assertEqual(self.docker.up_services[-1], ("worker",))
        self.assertEqual(self.stopped(), ())

    def test_the_main_service_is_refused(self) -> None:
        code, _, err = self.run_cli("service", "investment", "app", "stop")
        self.assertEqual(code, 1)
        self.assertIn("main service", err)
        self.assertEqual(self.docker.stop_services, [])

    def test_a_required_service_is_refused(self) -> None:
        code, _, err = self.run_cli("service", "investment", "db2", "stop")
        self.assertEqual(code, 1)
        self.assertIn("not an optional service", err)

    def test_an_unknown_service_is_refused(self) -> None:
        code, _, _ = self.run_cli("service", "investment", "nope", "stop")
        self.assertEqual(code, 1)

    def test_status_names_the_choice(self) -> None:
        self.run_cli("service", "investment", "worker", "stop")
        code, out, _ = self.run_cli("service", "investment", "worker", "status", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["state"], "stopped by the operator")

    def test_an_update_keeps_a_stopped_service_stopped(self) -> None:
        self.run_cli("service", "investment", "worker", "stop")
        self.docker.up_services.clear()
        self.install("0.2.0")
        self.assertEqual(self.stopped(), ("worker",))
        self.assertEqual(self.docker.up_services[-1], ("app", "db2"))

    def test_a_restart_keeps_it_stopped_too(self) -> None:
        self.run_cli("service", "investment", "worker", "stop")
        self.docker.up_services.clear()
        from installer.commands.env import run_restart
        from installer.state import load_installs

        (record,) = load_installs(self.state_dir / "installs.json")
        self.assertIsNone(run_restart(self.ctx, record))
        self.assertEqual(self.docker.up_services[-1], ("app", "db2"))


if __name__ == "__main__":
    unittest.main()
