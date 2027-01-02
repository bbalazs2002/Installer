"""The module contract: descriptors, version ranges, dependency order, loading from an archive."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from installer.modulecontract import (
    MODULE_API,
    SUPPORTED_APIS,
    Dependency,
    ModuleDescriptor,
    ModuleError,
    VersionRange,
)
from installer.moduleregistry import (
    ModuleRegistry,
    check_dependencies,
    dependents,
    describe_damage,
    install_order,
    installed_names,
    read_installed,
)
from installer.versions import Version


def descriptor_json(
    name: str = "alpha", version: str = "1.0.0", **extra: object
) -> dict[str, object]:
    data: dict[str, object] = {
        "name": name,
        "version": version,
        "title": name.title(),
        "description": "test module",
        "api": MODULE_API,
        "entry": f"installer_{name}:MODULE",
        "code": f"{name}.pyz",
    }
    data.update(extra)
    return data


def descriptor(name: str = "alpha", version: str = "1.0.0", **extra: object) -> ModuleDescriptor:
    return ModuleDescriptor.from_json(descriptor_json(name, version, **extra))


def write_release(
    state: Path, name: str, version: str, *, marker: str = "one", **extra: object
) -> Path:
    """Install a tiny real module release: a descriptor and a zip archive with the code."""
    release = state / name / "releases" / version
    release.mkdir(parents=True, exist_ok=True)
    data = descriptor_json(name, version, **extra)
    (release / "module.json").write_text(json.dumps(data), encoding="utf-8")
    code = (
        "from installer.modulecontract import Module\n"
        f"class _M(Module):\n    marker = {marker!r}\n"
        "MODULE = _M()\n"
    )
    with zipfile.ZipFile(release / f"{name}.pyz", "w") as archive:
        archive.writestr(f"installer_{name}/__init__.py", code)
    link = state / name / "current"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(Path("releases") / version, target_is_directory=True)
    return release


class VersionRangeTests(unittest.TestCase):
    def test_clauses_are_combined(self) -> None:
        rng = VersionRange.parse(">=1.0,<2")
        self.assertTrue(rng.contains(Version.parse("1.0.0")))
        self.assertTrue(rng.contains(Version.parse("1.9.9")))
        self.assertFalse(rng.contains(Version.parse("2.0.0")))
        self.assertFalse(rng.contains(Version.parse("0.9.0")))

    def test_empty_range_accepts_everything(self) -> None:
        self.assertTrue(VersionRange.parse("").contains(Version.parse("0.0.1")))

    def test_bare_version_means_equality(self) -> None:
        rng = VersionRange.parse("1.2")
        self.assertTrue(rng.contains(Version.parse("1.2.0")))
        self.assertFalse(rng.contains(Version.parse("1.2.1")))

    def test_rubbish_is_rejected(self) -> None:
        with self.assertRaises(ModuleError):
            VersionRange.parse(">=banana")


class DescriptorTests(unittest.TestCase):
    def test_a_valid_descriptor(self) -> None:
        item = descriptor(dependsOn={"database": ">=1.0"}, files=["a.yml"])
        self.assertEqual(item.name, "alpha")
        self.assertEqual(item.version, Version.parse("1.0.0"))
        self.assertEqual(item.depends_on, (Dependency("database", VersionRange.parse(">=1.0")),))
        self.assertEqual(item.files, ("a.yml",))

    def test_reserved_and_malformed_names_are_refused(self) -> None:
        for name in ("modules", "install", "Bad", "x"):
            with self.subTest(name=name), self.assertRaises(ModuleError):
                descriptor(name)

    def test_paths_that_leave_the_release_are_refused(self) -> None:
        for bad in ("../x", "/etc/passwd", "a\\b"):
            with self.subTest(bad=bad), self.assertRaises(ModuleError):
                descriptor(files=[bad])

    def test_missing_fields_are_named(self) -> None:
        data = descriptor_json()
        del data["entry"]
        with self.assertRaisesRegex(ModuleError, "entry"):
            ModuleDescriptor.from_json(data)

    def test_not_json(self) -> None:
        with self.assertRaises(ModuleError):
            ModuleDescriptor.parse(b"{")

    def test_api_mismatch_is_explained(self) -> None:
        newer = descriptor(api=MODULE_API + 1)
        with self.assertRaisesRegex(ModuleError, "Update the installer"):
            newer.check_api()
        older = descriptor(api=0)
        with self.assertRaisesRegex(ModuleError, "Update the module"):
            older.check_api()

    def test_both_supported_apis_are_accepted(self) -> None:
        for api in SUPPORTED_APIS:
            descriptor(api=api).check_api()
        self.assertEqual(SUPPORTED_APIS, (1, 2))
        self.assertEqual(MODULE_API, 2)

    def test_the_default_apply_release_does_nothing(self) -> None:
        from installer.modulecontract import Module

        self.assertIsNone(Module().apply_release(None))  # type: ignore[arg-type]


class InstallOrderTests(unittest.TestCase):
    def catalog(self, *items: ModuleDescriptor):
        by_name = {item.name: item for item in items}
        return by_name.get

    def test_dependencies_come_first(self) -> None:
        describe = self.catalog(
            descriptor("auth", dependsOn={"database": ">=1"}),
            descriptor("database"),
            descriptor("extra", dependsOn={"auth": ""}),
        )
        order = install_order(["extra"], describe, {})
        self.assertEqual([d.name for d in order], ["database", "auth", "extra"])

    def test_installed_modules_are_left_out(self) -> None:
        describe = self.catalog(
            descriptor("auth", dependsOn={"database": ">=1"}), descriptor("database")
        )
        order = install_order(["auth"], describe, {"database": Version.parse("1.2.0")})
        self.assertEqual([d.name for d in order], ["auth"])

    def test_a_cycle_is_an_error(self) -> None:
        describe = self.catalog(
            descriptor("aa", dependsOn={"bb": ""}), descriptor("bb", dependsOn={"aa": ""})
        )
        with self.assertRaisesRegex(ModuleError, "Circular"):
            install_order(["aa"], describe, {})

    def test_an_unknown_module_is_an_error(self) -> None:
        with self.assertRaisesRegex(ModuleError, "no module named"):
            install_order(["nothing"], self.catalog(), {})

    def test_an_installed_version_outside_the_range_is_refused(self) -> None:
        describe = self.catalog(
            descriptor("auth", dependsOn={"database": ">=2"}), descriptor("database", "1.5.0")
        )
        with self.assertRaisesRegex(ModuleError, "needs database"):
            install_order(["auth"], describe, {"database": Version.parse("1.5.0")})

    def test_check_dependencies_and_dependents(self) -> None:
        auth = descriptor("auth", dependsOn={"database": ">=1,<2"})
        self.assertEqual(check_dependencies(auth, {"database": Version.parse("1.4.0")}), [])
        self.assertTrue(check_dependencies(auth, {"database": Version.parse("2.0.0")}))
        self.assertTrue(check_dependencies(auth, {}))
        self.assertEqual(
            [
                d.name
                for d in dependents("database", {"auth": auth, "database": descriptor("database")})
            ],
            ["auth"],
        )


class RegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)
        self.addCleanup(self._clean_modules)

    @staticmethod
    def _clean_modules() -> None:
        for key in [k for k in sys.modules if k.startswith("installer_alpha")]:
            del sys.modules[key]
        sys.path[:] = [p for p in sys.path if "alpha.pyz" not in p]

    def test_nothing_installed(self) -> None:
        registry = ModuleRegistry(self.state)
        self.assertEqual(registry.installed(), {})
        with self.assertRaisesRegex(ModuleError, "modules install alpha"):
            registry.get("alpha")

    def test_loads_the_code_from_the_archive(self) -> None:
        write_release(self.state, "alpha", "1.0.0")
        registry = ModuleRegistry(self.state)
        self.assertEqual(installed_names(self.state), ["alpha"])
        module = registry.get("alpha")
        self.assertEqual(module.marker, "one")  # type: ignore[attr-defined]
        self.assertIs(registry.get("alpha"), module)

    def test_a_new_release_replaces_the_loaded_code(self) -> None:
        write_release(self.state, "alpha", "1.0.0", marker="one")
        registry = ModuleRegistry(self.state)
        self.assertEqual(registry.get("alpha").marker, "one")  # type: ignore[attr-defined]
        write_release(self.state, "alpha", "1.1.0", marker="two")
        self.assertEqual(registry.get("alpha").marker, "two")  # type: ignore[attr-defined]

    def test_a_missing_code_archive_is_reported(self) -> None:
        release = write_release(self.state, "alpha", "1.0.0")
        (release / "alpha.pyz").unlink()
        with self.assertRaisesRegex(ModuleError, "damaged"):
            ModuleRegistry(self.state).get("alpha")

    def test_an_incompatible_api_is_not_loaded(self) -> None:
        write_release(self.state, "alpha", "1.0.0", api=MODULE_API + 1)
        with self.assertRaisesRegex(ModuleError, "Update the installer"):
            ModuleRegistry(self.state).get("alpha")

    def test_a_broken_descriptor_means_not_installed_with_a_reason(self) -> None:
        release = write_release(self.state, "alpha", "1.0.0")
        (release / "module.json").write_text("{", encoding="utf-8")
        self.assertIsNone(read_installed(self.state, "alpha"))
        self.assertIn("not valid JSON", describe_damage(self.state, "alpha") or "")
        with self.assertRaisesRegex(ModuleError, "damaged"):
            ModuleRegistry(self.state).get("alpha")

    def test_the_descriptor_must_describe_the_folder_it_is_in(self) -> None:
        release = write_release(self.state, "alpha", "1.0.0")
        (release / "module.json").write_text(json.dumps(descriptor_json("beta")), encoding="utf-8")
        self.assertIsNone(read_installed(self.state, "alpha"))


if __name__ == "__main__":
    unittest.main()
