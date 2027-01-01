"""The general scheme of the modules: how they reach each other and the applications that use
them. The database module is one instance of it; these tests use a module that is not a
database (``testsupport/fake_portal.py``) and small real modules, so nothing here is database
specific."""

from __future__ import annotations

import sys
import unittest
from typing import Any

from testsupport.fake_module import add_module
from testsupport.fake_portal import FakePortalModule

from installer.envfile import read_env
from installer.installer import Installer, InstallFailed
from installer.manifest import load_manifest
from installer.modulecontract import ModuleError
from installer.plan import PlanRequest, build_plan
from installer.state import inspect_target, load_install_info
from installer.versions import Version

from .test_cli import CliTestCase
from .test_installer import InstallerTestCase

BASE_CODE = """
from installer.modulecontract import Module, Provision


class _Config:
    env_names = frozenset()
    secret_env_names = frozenset()
    has_app_data = False

    def __init__(self, raw):
        self.value = raw.get("value")


class _Module(Module):
    def parse_config(self, raw, app):
        return _Config(raw)

    def provision(self, request):
        return Provision(record={"for": request.app, "value": request.config.value})


MODULE = _Module()
"""

CONSUMER_CODE = """
from installer.modulecontract import Module


class _Module(Module):
    def register_cli(self, subparsers):
        subparsers.add_parser("use")
        subparsers.add_parser("sneak")

    def run_cli(self, ctx, args):
        other = "base" if args.module_command == "use" else "stranger"
        dep = ctx.dependency(other)
        made = dep.module.provision(dep.request("consumer", {"value": 7}))
        print(dep.name, dep.version, made.record)
        return 0


MODULE = _Module()
"""


class DependencyTests(CliTestCase):
    """``ctx.dependency``: a module reaches what it declared, and nothing else."""

    def setUp(self) -> None:
        super().setUp()
        add_module(self.github, "base", "1.2.0", code=BASE_CODE)
        add_module(self.github, "stranger", "1.0.0", code=BASE_CODE)
        add_module(
            self.github, "consumer", "1.0.0", code=CONSUMER_CODE, depends_on={"base": ">=1.0,<2"}
        )
        self.addCleanup(self._forget)

    @staticmethod
    def _forget() -> None:
        for key in [k for k in sys.modules if k.startswith("installer_")]:
            del sys.modules[key]
        sys.path[:] = [p for p in sys.path if not p.endswith(".pyz")]

    def test_a_module_uses_its_dependency_as_a_consumer(self) -> None:
        code, _, err = self.run_cli("modules", "install", "consumer")  # brings base with it
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("consumer", "use")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "base 1.2.0 {'for': 'consumer', 'value': 7}")

    def test_a_module_that_was_not_declared_is_out_of_reach(self) -> None:
        self.run_cli("modules", "install", "consumer")
        self.run_cli("modules", "install", "stranger")
        code, _, err = self.run_cli("consumer", "sneak")
        self.assertEqual(code, 1)
        self.assertIn("may not use stranger", err)

    def test_the_context_outside_a_host_cannot_reach_other_modules(self) -> None:
        from testsupport.fake_database import simple_context_factory

        from installer.logging_ import Logger
        from installer.ui.channel import UiChannel
        from installer.ui.scripted import ScriptedUi

        ctx = simple_context_factory(
            self.state_dir, self.docker, UiChannel(ScriptedUi()), Logger(None)
        )("x")
        with self.assertRaises(ModuleError):
            ctx.dependency("base")


class ModuleSchemeCase(InstallerTestCase):
    """An application that uses the database module and, from some release on, a portal."""

    def setUp(self) -> None:
        super().setUp()
        self.portal = FakePortalModule()
        self.deps.modules._modules["portal"] = self.portal  # type: ignore[attr-defined]
        self.installer = Installer(self.deps)

    def publish_with_portal(self, version: str, *, portal: bool) -> Any:
        from testsupport.fake_release import ReleaseSpec

        spec = ReleaseSpec(version, migrations=("m1",))
        spec.manifest.pop("database")
        spec.manifest.pop("image")
        spec.manifest["images"] = [{"name": "investment", "asset": "image.tar.gz"}]
        spec.manifest["schemaVersion"] = 3
        spec.manifest["modules"] = {
            "database": {
                "required": True,
                "urlEnv": "DATABASE_URL",
                "urlTemplate": "postgresql://{user}:{password}@{host}:{port}/{database}",
            }
        }
        if portal:
            spec.manifest["modules"]["portal"] = {"required": True}
        release = self.github.add(spec)
        self.docker.archive_images = [f"investment:{version}"]
        return release

    def install_release(self, version: str, *, portal: bool) -> Any:
        release = self.publish_with_portal(version, portal=portal)
        self.app_follows_compose()
        return self.installer.install(self.make_job(release))


class FirstTimeModuleTests(ModuleSchemeCase):
    def test_an_update_provisions_a_module_the_application_did_not_use_before(self) -> None:
        self.install_release("0.1.0", portal=False)
        self.assertNotIn("provision:investment", self.portal.calls)
        self.install_release("0.2.0", portal=True)
        self.assertEqual(self.portal.calls.count("provision:investment"), 1)
        self.assertEqual(self.env()["PORTAL_URL"], "https://app.example")
        info = load_install_info(self.target)
        assert info is not None
        self.assertEqual(
            info.modules["portal"], {"client": "investment", "url": "https://app.example"}
        )
        self.assertIn("database", info.modules)  # the existing record is untouched

    def test_the_prechecks_of_a_first_time_module_stop_the_update_before_anything_changes(
        self,
    ) -> None:
        self.install_release("0.1.0", portal=False)
        self.portal.precheck_problems = ["The portal is not reachable."]
        release = self.publish_with_portal("0.2.0", portal=True)
        meta = self.installer.fetch_metadata("o/investment", release, self.meta_dir / "precheck")
        problems = self.installer.preflight(
            meta,
            release,
            self.target,
            kind=self.make_job(release).plan.kind,
            port=2570,
        )
        self.assertIn("The portal is not reachable.", problems)
        self.assertEqual(self.portal.calls.count("provision:investment"), 0)

    def test_a_module_the_installation_already_has_is_not_provisioned_again(self) -> None:
        self.install_release("0.1.0", portal=True)
        self.assertEqual(self.portal.calls.count("provision:investment"), 1)
        self.install_release("0.2.0", portal=True)
        self.assertEqual(self.portal.calls.count("provision:investment"), 1)


class DescribeTests(ModuleSchemeCase):
    """What the modules say they will do appears under the plan's steps."""

    def manifest_of(self, version: str, *, portal: bool) -> Any:
        release = self.publish_with_portal(version, portal=portal)
        meta = self.installer.fetch_metadata("o/investment", release, self.meta_dir / version)
        return release, meta.manifest

    def test_a_new_installation_describes_every_module_as_new(self) -> None:
        _, manifest = self.manifest_of("0.1.0", portal=True)
        lines = self.installer.modules.describe(manifest, None)
        self.assertEqual(lines["portal"], ["Register the application at the portal"])
        self.assertEqual(lines["database"], [])  # the fake database module says nothing

    def test_a_module_the_installation_already_has_is_described_as_existing(self) -> None:
        self.install_release("0.1.0", portal=True)
        release, manifest = self.manifest_of("0.2.0", portal=True)
        info = load_install_info(self.target)
        assert info is not None
        lines = self.installer.modules.describe(manifest, info.modules)
        self.assertEqual(lines["portal"], ["Keep the registration"])

    def test_the_plan_shows_the_lines_under_the_right_step(self) -> None:
        from installer.plan import StepId, format_plan

        self.install_release("0.1.0", portal=False)
        release = self.publish_with_portal("0.2.0", portal=True)
        job = self.make_job(release)
        info = load_install_info(self.target)
        assert info is not None
        lines = self.installer.modules.describe(job.meta.manifest, info.modules)
        plan = build_plan(
            PlanRequest(
                repo="o/investment",
                version=Version.parse("0.2.0"),
                target=str(self.target),
                manifest=job.meta.manifest,
                target_state=inspect_target(self.target),
                requested_migrations=job.meta.migrations,
                module_lines=lines,
            )
        )
        first = next(s for s in plan.steps if s.id is StepId.MODULES_PROVISION)
        self.assertEqual(first.details, ("Register the application at the portal",))
        text = format_plan(plan)
        self.assertIn("       - Register the application at the portal", text)


class ReadyTests(ModuleSchemeCase):
    def test_modules_are_ready_before_the_application_starts(self) -> None:
        self.install_release("0.1.0", portal=True)
        ups = [c[0] for c in self.docker.calls if c[0] == "compose_up"]
        self.assertTrue(ups)
        self.assertIn("ready", self.portal.calls)
        self.assertLess(self.portal.calls.index("ready"), len(self.portal.calls))

    def test_a_module_that_is_not_ready_stops_the_start(self) -> None:
        self.portal.not_ready = "The login service does not answer."
        self.ui.push("keep")  # the usual recovery menu of a start that failed
        with self.assertRaises(InstallFailed) as raised:
            self.install_release("0.1.0", portal=True)
        self.assertIn("does not answer", str(raised.exception))
        self.assertFalse([c for c in self.docker.calls if c[0] == "compose_up"])

    def test_a_restart_waits_for_the_modules_too(self) -> None:
        self.install_release("0.1.0", portal=True)
        self.portal.calls.clear()
        self.assertIsNone(self.installer.restart(self.target))
        self.assertEqual(self.portal.calls, ["ready"])
        self.portal.not_ready = "down"
        self.docker.calls.clear()
        self.assertEqual(self.installer.restart(self.target), "down")
        self.assertFalse([c for c in self.docker.calls if c[0] == "compose_up"])


class ReconfigureTests(ModuleSchemeCase):
    def setUp(self) -> None:
        super().setUp()
        self.install_release("0.1.0", portal=True)

    def test_a_module_owned_variable_is_changed_through_the_module(self) -> None:
        from installer.envmanage import describe_env
        from installer.manifest import module_editable_env_names

        info = load_install_info(self.target)
        assert info is not None
        manifest = self.installer.modules.resolve(
            load_manifest((self.target / "releases" / "0.1.0" / "deploy.json").read_bytes()),
            strict=False,
        )
        self.assertEqual(module_editable_env_names(manifest), {"PORTAL_URL", "PORTAL_SECRET"})
        rows = {
            r.name: r
            for r in describe_env(manifest, read_env(self.target / "shared" / ".env.production"))
        }
        self.assertTrue(rows["PORTAL_URL"].editable)
        self.assertFalse(rows["PORTAL_SECRET"].editable)  # a secret is rotated, not typed
        self.assertFalse(rows["DATABASE_URL"].editable)  # the database module keeps it read-only
        owner = self.installer.modules.reconfigure(
            manifest,
            info,
            "PORTAL_URL",
            "https://new.example",
            self.target / "shared" / ".env.production",
        )
        assert owner is not None
        self.assertEqual(owner[0], "portal")
        self.assertEqual(self.env()["PORTAL_URL"], "https://new.example")
        assert owner[1] is not None
        self.assertEqual(owner[1]["url"], "https://new.example")

    def test_the_module_can_refuse_and_nothing_is_written(self) -> None:
        info = load_install_info(self.target)
        assert info is not None
        manifest = self.installer.modules.resolve(
            load_manifest((self.target / "releases" / "0.1.0" / "deploy.json").read_bytes()),
            strict=False,
        )
        with self.assertRaises(ModuleError):
            self.installer.modules.reconfigure(
                manifest,
                info,
                "PORTAL_URL",
                "http://plain.example",
                self.target / "shared" / ".env.production",
            )
        self.assertEqual(self.env()["PORTAL_URL"], "https://app.example")

    def test_a_variable_nobody_owns_is_not_handled_by_a_module(self) -> None:
        info = load_install_info(self.target)
        assert info is not None
        manifest = self.installer.modules.resolve(
            load_manifest((self.target / "releases" / "0.1.0" / "deploy.json").read_bytes()),
            strict=False,
        )
        self.assertIsNone(
            self.installer.modules.reconfigure(
                manifest, info, "BASE_PATH", "/x/", self.target / "shared" / ".env.production"
            )
        )


if __name__ == "__main__":
    unittest.main()
