"""Installing, updating, removing and listing modules, against fake releases of real modules."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from testsupport.fake_docker import FakeDocker
from testsupport.fake_module import add_module
from testsupport.fake_release import MemoryGitHub

from installer.channel import Decision, HeadlessChannel, NeedsHuman, Policy
from installer.docker import Docker
from installer.logging_ import Logger
from installer.modulecatalog import module_releases, parse_module_tag
from installer.modulecontract import MODULE_API, ModuleContext, ModuleError
from installer.modulemanager import (
    STATE_CURRENT,
    STATE_NOT_INSTALLED,
    STATE_UPDATE,
    ModuleManager,
)
from installer.moduleregistry import ModuleRegistry
from installer.versions import Version

REPO = "owner/installer"
ALLOW_ALL = frozenset({Decision.MODULE_INSTALL, Decision.MODULE_UPDATE})


class ModuleManagerCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)
        self.github = MemoryGitHub()
        self.apps: dict[str, list[str]] = {}
        self.addCleanup(self._forget_code)

    @staticmethod
    def _forget_code() -> None:
        for key in [k for k in sys.modules if k.startswith(("installer_alpha", "installer_beta"))]:
            del sys.modules[key]
        sys.path[:] = [p for p in sys.path if not p.endswith(("alpha.pyz", "beta.pyz"))]

    def manager(
        self,
        *,
        allowed: frozenset[Decision] = ALLOW_ALL,
        typed: dict[Decision, str] | None = None,
    ) -> ModuleManager:
        channel = HeadlessChannel(Policy(allowed=allowed, typed=typed or {}), stream=io.StringIO())
        docker: Docker = FakeDocker()

        def context(name: str) -> ModuleContext:
            return ModuleContext(
                name=name,
                state_dir=self.state,
                docker=docker,
                channel=channel,
                log=Logger(None),
                vault=lambda: None,
                clock=lambda: datetime.now(timezone.utc),
                sleep=lambda seconds: None,
                monotonic=lambda: 0.0,
            )

        return ModuleManager(
            state_dir=self.state,
            github=self.github,
            repo=REPO,
            registry=ModuleRegistry(self.state),
            channel=channel,
            log=Logger(None),
            context=context,
            apps_using=lambda name: list(self.apps.get(name, [])),
        )

    def calls(self) -> list[str]:
        path = self.state / "calls.log"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def release_names(self, name: str) -> list[str]:
        folder = self.state / name / "releases"
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


class CatalogTests(unittest.TestCase):
    def test_tags(self) -> None:
        self.assertEqual(parse_module_tag("database-v1.0.0"), ("database", Version.parse("1.0.0")))
        self.assertEqual(
            parse_module_tag("auth-v2.1.0-rc.1"), ("auth", Version.parse("2.1.0-rc.1"))
        )
        for tag in ("v1.0.0", "database-1.0.0", "Database-v1.0.0", "database-v1.0", "x"):
            self.assertIsNone(parse_module_tag(tag), tag)

    def test_core_releases_are_not_modules_and_modules_are_not_the_core(self) -> None:
        github = MemoryGitHub()
        github.add_raw("v1.0.0", {"installer.pyz": b"x"})
        add_module(github, "alpha", "1.0.0")
        add_module(github, "alpha", "1.1.0")
        add_module(github, "alpha", "2.0.0-rc.1", prerelease=True)
        grouped = module_releases(github.list_releases(REPO))
        self.assertEqual(list(grouped), ["alpha"])
        self.assertEqual(
            [str(e.version) for e in grouped["alpha"]], ["2.0.0-rc.1", "1.1.0", "1.0.0"]
        )
        # the self-update must never take a module's release for the installer's
        latest = github.latest_stable(REPO)
        assert latest is not None
        self.assertEqual(latest.tag, "v1.0.0")


class ListingTests(ModuleManagerCase):
    def test_listing_shows_the_latest_stable_version_and_the_state(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        add_module(self.github, "alpha", "1.1.0")
        add_module(self.github, "alpha", "2.0.0-rc.1", prerelease=True)
        add_module(self.github, "beta", "0.3.0")
        manager = self.manager()
        rows = {r.name: r for r in manager.listing().rows}
        self.assertEqual(rows["alpha"].latest, Version.parse("1.1.0"))
        self.assertEqual(rows["alpha"].state, STATE_NOT_INSTALLED)
        self.assertEqual(rows["alpha"].title, "Alpha module")
        manager.install(["alpha"], version=Version.parse("1.0.0"))
        rows = {r.name: r for r in self.manager().listing().rows}
        self.assertEqual(rows["alpha"].state, STATE_UPDATE)
        self.assertEqual(rows["alpha"].installed, Version.parse("1.0.0"))
        self.manager().update("alpha")
        rows = {r.name: r for r in self.manager().listing().rows}
        self.assertEqual(rows["alpha"].state, STATE_CURRENT)

    def test_installed_modules_are_listed_when_github_is_unreachable(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        self.manager().install(["alpha"])

        class Broken(MemoryGitHub):
            def list_releases(self, repo: str):  # type: ignore[no-untyped-def]
                raise ModuleError("GitHub is unavailable")

        manager = self.manager()
        manager.github = Broken()
        listing = manager.listing()
        self.assertIn("unavailable", listing.error)
        self.assertEqual([r.name for r in listing.rows], ["alpha"])

    def test_info(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        add_module(self.github, "beta", "1.0.0", depends_on={"alpha": ">=1"})
        self.apps["alpha"] = ["shop"]
        manager = self.manager()
        manager.install(["beta"])
        info = self.manager().info("alpha")
        self.assertEqual(info.needed_by_modules, ("beta",))
        self.assertEqual(info.needed_by_apps, ("shop",))
        self.assertEqual(info.status.summary if info.status else "", "running 1.0.0")
        beta = self.manager().info("beta")
        self.assertEqual(beta.depends_on, ("alpha >=1.0.0",))


class InstallTests(ModuleManagerCase):
    def test_install_places_a_verified_release_and_runs_the_hook(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        done = self.manager().install(["alpha"], options=["--flavour", "spicy"])
        self.assertEqual([m.name for m in done], ["alpha"])
        self.assertTrue((self.state / "alpha" / "current").is_symlink())
        self.assertEqual(self.release_names("alpha"), ["1.0.0"])
        self.assertEqual(self.calls(), ["install alpha 1.0.0 flavour=spicy"])
        self.assertTrue(ModuleRegistry(self.state).is_installed("alpha"))

    def test_dependencies_are_installed_first_after_a_confirmation(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        add_module(self.github, "beta", "1.0.0", depends_on={"alpha": ">=1.0"})
        self.manager().install(["beta"])
        self.assertEqual(
            self.calls(), ["install alpha 1.0.0 flavour=plain", "install beta 1.0.0 flavour=plain"]
        )

    def test_dependencies_need_the_confirmation_of_a_script(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        add_module(self.github, "beta", "1.0.0", depends_on={"alpha": ""})
        with self.assertRaises(NeedsHuman):
            self.manager(allowed=frozenset()).install(["beta"])
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.state / "alpha").exists())

    def test_a_tampered_file_installs_nothing(self) -> None:
        add_module(self.github, "alpha", "1.0.0", tamper="alpha.pyz")
        with self.assertRaisesRegex(ModuleError, "does not match"):
            self.manager().install(["alpha"])
        self.assertFalse((self.state / "alpha").exists())

    def test_a_missing_file_installs_nothing(self) -> None:
        add_module(self.github, "alpha", "1.0.0", omit=["alpha.pyz"])
        with self.assertRaises(ModuleError):
            self.manager().install(["alpha"])
        self.assertFalse((self.state / "alpha").exists())

    def test_a_failing_install_is_undone(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        (self.state / "fail-install").write_text("", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.manager().install(["alpha"])
        self.assertFalse((self.state / "alpha").exists())
        self.assertIsNone(ModuleRegistry(self.state).installed_module("alpha"))

    def test_existing_data_survives_a_failed_install(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        (self.state / "alpha").mkdir()
        (self.state / "alpha" / "data.txt").write_text("keep", encoding="utf-8")
        (self.state / "fail-install").write_text("", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.manager().install(["alpha"])
        self.assertEqual((self.state / "alpha" / "data.txt").read_text(encoding="utf-8"), "keep")
        self.assertFalse((self.state / "alpha" / "current").exists())

    def test_an_installed_module_is_not_installed_again(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        self.manager().install(["alpha"])
        with self.assertRaisesRegex(ModuleError, "modules update alpha"):
            self.manager().install(["alpha"])

    def test_a_release_for_another_api_is_refused(self) -> None:
        add_module(self.github, "alpha", "1.0.0", api=MODULE_API + 1)
        with self.assertRaisesRegex(ModuleError, "Update the installer"):
            self.manager().install(["alpha"])
        self.assertFalse((self.state / "alpha").exists())

    def test_a_dependency_cycle_and_unknown_modules(self) -> None:
        add_module(self.github, "alpha", "1.0.0", depends_on={"beta": ""})
        add_module(self.github, "beta", "1.0.0", depends_on={"alpha": ""})
        with self.assertRaisesRegex(ModuleError, "Circular"):
            self.manager().install(["alpha"])
        with self.assertRaisesRegex(ModuleError, "no module named"):
            self.manager().install(["gamma"])

    def test_bad_module_options_are_reported(self) -> None:
        add_module(self.github, "alpha", "1.0.0")
        with self.assertRaisesRegex(ModuleError, "Invalid options"):
            self.manager().install(["alpha"], options=["--nonsense"])
        self.assertFalse((self.state / "alpha").exists())


class UpdateTests(ModuleManagerCase):
    def setUp(self) -> None:
        super().setUp()
        add_module(self.github, "alpha", "1.0.0")
        self.manager().install(["alpha"])
        add_module(self.github, "alpha", "1.1.0")

    def test_update_switches_the_release_and_keeps_the_previous_one(self) -> None:
        self.manager().update("alpha")
        self.assertEqual(self.release_names("alpha"), ["1.0.0", "1.1.0"])
        installed = ModuleRegistry(self.state).installed_module("alpha")
        assert installed is not None
        self.assertEqual(installed.version, Version.parse("1.1.0"))
        self.assertEqual(self.calls()[-1], "update alpha 1.0.0 -> 1.1.0")

    def test_older_releases_are_pruned(self) -> None:
        self.manager().update("alpha")
        add_module(self.github, "alpha", "1.2.0")
        self.manager().update("alpha")
        self.assertEqual(self.release_names("alpha"), ["1.1.0", "1.2.0"])

    def test_the_update_needs_a_confirmation_that_lists_the_users(self) -> None:
        self.apps["alpha"] = ["shop"]
        with self.assertRaises(NeedsHuman) as caught:
            self.manager(allowed=frozenset()).update("alpha")
        prompt = caught.exception.question.prompt
        self.assertIn("application shop", prompt)
        self.assertIn("lose their connection", prompt)
        self.assertEqual(self.release_names("alpha"), ["1.0.0"])

    def test_a_failing_update_brings_back_the_previous_release(self) -> None:
        (self.state / "fail-update").write_text("", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.manager().update("alpha")
        installed = ModuleRegistry(self.state).installed_module("alpha")
        assert installed is not None
        self.assertEqual(installed.version, Version.parse("1.0.0"))
        self.assertEqual(self.release_names("alpha"), ["1.0.0"])

    def test_up_to_date_and_downgrades(self) -> None:
        self.manager().update("alpha")
        self.assertIsNone(self.manager().update("alpha"))
        with self.assertRaisesRegex(ModuleError, "older release"):
            self.manager().update("alpha", Version.parse("1.0.0"))

    def test_an_update_that_breaks_a_dependent_module_is_refused(self) -> None:
        add_module(self.github, "beta", "1.0.0", depends_on={"alpha": ">=1.0,<1.1"})
        self.manager().install(["beta"])
        with self.assertRaisesRegex(ModuleError, "not possible"):
            self.manager().update("alpha")
        self.assertEqual(self.release_names("alpha"), ["1.0.0"])

    def test_update_of_a_module_that_is_not_installed(self) -> None:
        with self.assertRaisesRegex(ModuleError, "not installed"):
            self.manager().update("beta")


class RemoveTests(ModuleManagerCase):
    def setUp(self) -> None:
        super().setUp()
        add_module(self.github, "alpha", "1.0.0")
        add_module(self.github, "beta", "1.0.0", depends_on={"alpha": ""})
        self.manager().install(["beta"])

    def test_a_module_that_another_module_needs_stays(self) -> None:
        with self.assertRaisesRegex(ModuleError, "depend on alpha: beta"):
            self.manager(typed={Decision.MODULE_REMOVE: "alpha"}).remove("alpha")
        self.assertTrue((self.state / "alpha" / "current").exists())

    def test_a_module_that_an_application_uses_stays(self) -> None:
        self.apps["beta"] = ["shop"]
        with self.assertRaisesRegex(ModuleError, "applications use the module beta: shop"):
            self.manager(typed={Decision.MODULE_REMOVE: "beta"}).remove("beta")

    def test_removal_needs_the_typed_name(self) -> None:
        with self.assertRaises(NeedsHuman):
            self.manager().remove("beta")
        self.assertTrue((self.state / "beta" / "current").exists())

    def test_removal_runs_the_hook_and_deletes_the_release(self) -> None:
        self.manager(typed={Decision.MODULE_REMOVE: "beta"}).remove("beta")
        self.assertEqual(self.calls()[-1], "remove beta purge=False")
        self.assertFalse((self.state / "beta").exists())
        self.assertTrue((self.state / "alpha" / "current").exists())

    def test_data_stays_without_purge(self) -> None:
        (self.state / "beta" / "data.txt").write_text("keep", encoding="utf-8")
        self.manager(typed={Decision.MODULE_REMOVE: "beta"}).remove("beta")
        self.assertEqual((self.state / "beta" / "data.txt").read_text(encoding="utf-8"), "keep")
        self.assertFalse((self.state / "beta" / "current").exists())
        self.assertFalse((self.state / "beta" / "releases").exists())

    def test_purge_has_its_own_confirmation_with_the_warnings(self) -> None:
        with self.assertRaises(NeedsHuman) as caught:
            self.manager(typed={Decision.MODULE_REMOVE: "beta"}).remove("beta", purge=True)
        self.assertEqual(caught.exception.question.decision, Decision.MODULE_PURGE)
        self.assertIn("All data of the module is lost.", caught.exception.question.prompt)
        self.manager(typed={Decision.MODULE_PURGE: "beta"}).remove("beta", purge=True)
        self.assertEqual(self.calls()[-1], "remove beta purge=True")

    def test_removing_what_is_not_installed(self) -> None:
        with self.assertRaisesRegex(ModuleError, "not installed"):
            self.manager().remove("gamma")


if __name__ == "__main__":
    unittest.main()
