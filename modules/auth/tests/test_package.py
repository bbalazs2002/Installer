"""The release assets: descriptor, versions that must agree, the build."""

import json
import re
import unittest
from pathlib import Path

from installer.modulecontract import SUPPORTED_APIS, ModuleDescriptor

MODULE = Path(__file__).resolve().parent.parent
SERVICE = MODULE / "service"


class PackageTests(unittest.TestCase):
    def descriptor(self) -> ModuleDescriptor:
        return ModuleDescriptor.load(MODULE / "module.json")

    def test_the_descriptor(self) -> None:
        d = self.descriptor()
        self.assertEqual(d.name, "auth")
        self.assertIn(d.api, SUPPORTED_APIS)
        self.assertEqual([str(x) for x in d.depends_on], ["database >=1.0.0,<2.0.0"])
        self.assertEqual(d.files, ("auth-image.tar.gz",))
        self.assertTrue((MODULE / "src" / "installer_auth" / "__init__.py").is_file())

    def test_the_versions_agree(self) -> None:
        version = str(self.descriptor().version)
        package = json.loads((SERVICE / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["version"], version)
        config = (SERVICE / "src" / "config.js").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"VERSION = '([^']+)'", config).group(1), version)  # type: ignore[union-attr]

    def test_the_lockfile_has_the_linux_musl_builds(self) -> None:
        lock = (SERVICE / "package-lock.json").read_text(encoding="utf-8")
        self.assertIn("@node-rs/argon2-linux-x64-musl", lock)

    def test_the_image_does_not_run_as_root_and_ships_no_tests(self) -> None:
        dockerfile = (SERVICE / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER node", dockerfile)
        self.assertIn("--omit=dev", dockerfile)
        self.assertIn("test", (SERVICE / ".dockerignore").read_text(encoding="utf-8"))

    def test_the_core_does_not_name_the_module(self) -> None:
        root = MODULE.parent.parent / "core" / "src" / "installer"
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("installer_auth", text, path.name)
            self.assertNotIn("modules.auth", text, path.name)
