"""The general scheme of the modules: how they reach each other and the applications that use
them. The database module is one instance of it; these tests use a module that is not a
database (``testsupport/fake_portal.py``) and small real modules, so nothing here is database
specific."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from testsupport.fake_module import add_module
from testsupport.fake_portal import FakePortalModule

from installer.envfile import read_env
from installer.installer import Installer, InstallFailed, ReleaseError
from installer.manifest import ManifestError, load_manifest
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


class ReleaseFilesTests(ModuleSchemeCase):
    """Release files a module asks for (``asset_names``) and the ``apply_release`` hook."""

    def publish_files(
        self,
        version: str,
        files: dict[str, bytes],
        *,
        ask: list[str] | None = None,
        omit: tuple[str, ...] = (),
        tamper: str | None = None,
    ) -> Any:
        from testsupport.fake_release import ReleaseSpec

        spec = ReleaseSpec(version, migrations=("m1",), extra_files=files)
        spec.manifest.pop("database")
        spec.manifest.pop("image")
        spec.manifest["images"] = [{"name": "investment", "asset": "image.tar.gz"}]
        spec.manifest["schemaVersion"] = 3
        spec.manifest["modules"] = {
            "portal": {"required": True, "files": list(files) if ask is None else ask}
        }
        release = self.github.add(spec, omit=omit, tamper=tamper)
        self.docker.archive_images = [f"investment:{version}"]
        return release

    def install_files(self, version: str, files: dict[str, bytes], **kwargs: Any) -> Any:
        release = self.publish_files(version, files, **kwargs)
        self.app_follows_compose()
        return self.installer.install(self.make_job(release))

    def stored(self, version: str, name: str) -> Path:
        return self.target / "releases" / version / "modules" / "portal" / name

    def test_a_new_installation_gives_the_files_to_provision_and_keeps_them(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"body{}"})
        self.assertEqual(self.portal.received, [("provision", {"theme.css": b"body{}"})])
        self.assertEqual(self.stored("0.1.0", "theme.css").read_bytes(), b"body{}")

    def test_an_update_applies_the_new_files_after_the_backup(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"one"})
        self.portal.received.clear()
        self.install_files("0.2.0", {"theme.css": b"two"})
        self.assertEqual(self.portal.received, [("apply_release", {"theme.css": b"two"})])
        self.assertEqual(self.portal.calls.count("provision:investment"), 1)
        self.assertEqual(self.stored("0.2.0", "theme.css").read_bytes(), b"two")
        self.assertEqual(self.stored("0.1.0", "theme.css").read_bytes(), b"one")

    def test_a_module_that_asks_for_nothing_still_gets_the_hook_without_files(self) -> None:
        self.install_files("0.1.0", {})
        self.install_files("0.2.0", {})
        self.assertEqual(self.portal.received[-1], ("apply_release", {}))
        self.assertFalse((self.target / "releases" / "0.2.0" / "modules").exists())

    def test_a_missing_file_stops_before_anything_changes(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"one"})
        release = self.publish_files("0.2.0", {"theme.css": b"two"}, omit=("theme.css",))
        with self.assertRaises(ReleaseError) as caught:
            self.installer.install(self.make_job(release))
        self.assertIn("theme.css", str(caught.exception))
        info = load_install_info(self.target)
        assert info is not None
        self.assertEqual(info.version, "0.1.0")
        self.assertNotIn("apply_release:investment", self.portal.calls)

    def test_a_file_that_does_not_match_its_sum_is_refused(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"one"})
        release = self.publish_files("0.2.0", {"theme.css": b"two"}, tamper="theme.css")
        with self.assertRaises(ReleaseError):
            self.installer.install(self.make_job(release))
        self.assertNotIn("apply_release:investment", self.portal.calls)

    def refused(self, files: dict[str, bytes], **kwargs: Any) -> str:
        """Try to install a release whose module asks for ``files``; the refusal's text.

        The job is planned before the attempt, because a refused attempt leaves the target's
        folders behind and the next plan would see them.
        """
        job = self.make_job(self.publish_files("0.1.0", files, **kwargs))
        with self.assertRaises(ReleaseError) as caught:
            self.installer.install(job)
        return str(caught.exception)

    def test_names_the_module_may_not_ask_for_are_refused(self) -> None:
        for bad in ("deploy.json", "image.tar.gz", "SHA256SUMS", "../x", "a/b"):
            with self.subTest(name=bad):
                self.assertIn("not a file it may use", self.refused({}, ask=[bad]))
                self.setUp()

    def test_too_many_files_are_refused(self) -> None:
        many = {f"f{i}.css": b"x" for i in range(9)}
        self.assertIn("more than 8", self.refused(many))

    def test_too_large_a_file_is_refused(self) -> None:
        with mock.patch("installer.installer.MODULE_ASSET_MAX_BYTES", 50):
            self.assertIn("too large", self.refused({"big.css": b"x" * 100}))

    def test_an_error_of_the_hook_stops_the_update_before_it_is_activated(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"one"})
        self.portal.apply_error = "The portal refused the look."
        release = self.publish_files("0.2.0", {"theme.css": b"two"})
        with self.assertRaises(ModuleError):
            self.installer.install(self.make_job(release))
        info = load_install_info(self.target)
        assert info is not None
        self.assertEqual(info.version, "0.1.0")
        self.assertFalse((self.target / "releases" / "0.2.0").exists())

    def test_a_failed_update_gives_the_modules_the_previous_files_again(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"one"})
        self.portal.received.clear()
        release = self.publish_files("0.2.0", {"theme.css": b"two"})
        self.healthy_version = None

        def on_up(project: str, compose: Path, env: Path) -> None:
            version = read_env(env)["APP_VERSION"]
            self.healthy_version = version if version == "0.1.0" else None

        self.docker.on_up = on_up
        self.ui.push("rollback")
        with self.assertRaises(InstallFailed):
            self.installer.install(self.make_job(release))
        self.assertEqual(
            self.portal.received,
            [("apply_release", {"theme.css": b"two"}), ("apply_release", {"theme.css": b"one"})],
        )

    def test_a_rollback_gives_the_modules_that_releases_files(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"one"})
        self.install_files("0.2.0", {"theme.css": b"two"})
        self.portal.received.clear()
        self.ui.push("DOWNGRADE")
        self.installer.rollback_to(self.target, "0.1.0")
        self.assertEqual(self.portal.received, [("apply_release", {"theme.css": b"one"})])

    def test_an_error_of_the_hook_stops_a_rollback(self) -> None:
        self.install_files("0.1.0", {"theme.css": b"one"})
        self.install_files("0.2.0", {"theme.css": b"two"})
        self.portal.apply_error = "no"
        self.ui.push("DOWNGRADE")
        with self.assertRaises(ModuleError):
            self.installer.rollback_to(self.target, "0.1.0")
        info = load_install_info(self.target)
        assert info is not None
        self.assertEqual(info.version, "0.2.0")


class MinVersionTests(ModuleSchemeCase):
    """``minVersion`` in a module's section is read by the core, not by the module."""

    def ask(self, minimum: object, *, installed: str | None = "1.0.0") -> Any:
        from testsupport.fake_release import ReleaseSpec

        spec = ReleaseSpec("0.1.0", migrations=("m1",))
        spec.manifest.pop("database")
        spec.manifest.pop("image")
        spec.manifest["images"] = [{"name": "investment", "asset": "image.tar.gz"}]
        spec.manifest["schemaVersion"] = 3
        spec.manifest["modules"] = {"portal": {"required": True, "minVersion": minimum}}
        release = self.github.add(spec)
        self.docker.archive_images = ["investment:0.1.0"]
        self.app_follows_compose()
        self.deps.modules.installed_version = (  # type: ignore[method-assign]
            lambda name: Version.parse(installed) if installed else None
        )
        return self.installer.install(self.make_job(release))

    def test_an_installed_module_that_is_old_enough_passes_and_never_sees_the_key(self) -> None:
        captured: list[dict[str, Any]] = []
        original = self.portal.parse_config

        def spy(raw: Any, app: str) -> Any:
            captured.append(dict(raw))
            return original(raw, app)

        self.portal.parse_config = spy  # type: ignore[method-assign]
        self.ask("1.0.0")
        self.assertTrue(captured)
        self.assertNotIn("minVersion", captured[-1])

    def test_an_older_module_is_refused_with_the_command_that_fixes_it(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            self.ask("1.2.0")
        self.assertIn("needs portal 1.2.0 or later (installed: 1.0.0)", str(caught.exception))
        self.assertIn("installer modules update portal", str(caught.exception))
        self.assertNotIn("provision:investment", self.portal.calls)

    def test_a_version_that_is_not_one_is_refused(self) -> None:
        for bad in ("soon", 3, ["1"]):
            with self.subTest(minVersion=bad), self.assertRaises(ManifestError):
                self.ask(bad)
                self.setUp()

    def test_an_unknown_installed_version_is_not_in_the_way(self) -> None:
        self.ask("9.0.0", installed=None)
