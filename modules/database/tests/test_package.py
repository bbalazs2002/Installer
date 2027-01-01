"""The released package: built by the script, loaded by the core from the archive alone."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from installer.modulecontract import SUPPORTED_APIS, ModuleDescriptor

ROOT = Path(__file__).resolve().parent.parent.parent.parent
MODULE = ROOT / "modules" / "database"

LOADER = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[2])  # the core only, never the module's source tree
from installer.modulecontract import ModuleDescriptor
from installer.moduleregistry import InstalledModule, load_code

release = Path(sys.argv[1])
installed = InstalledModule(ModuleDescriptor.load(release / "module.json"), release)
module = load_code(installed)
assert type(module).__name__ == "DatabaseModule", type(module)
assert "installer_database" in sys.modules
assert sys.modules["installer_database"].__file__.startswith(str(release)), "not from the archive"
print("ok")
"""


class PackageTests(unittest.TestCase):
    def test_the_descriptor_is_valid_and_for_this_contract(self) -> None:
        descriptor = ModuleDescriptor.load(MODULE / "module.json")
        descriptor.check_api()
        self.assertEqual(descriptor.name, "database")
        self.assertIn(descriptor.api, SUPPORTED_APIS)
        self.assertEqual(descriptor.version.major, 1)

    def test_the_built_archive_loads_without_the_source_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "database"
            subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "build_module.py"), "database", str(out)],
                check=True,
                capture_output=True,
            )
            sums = (out / "SHA256SUMS").read_text(encoding="utf-8")
            self.assertIn("database.pyz", sums)
            self.assertIn("module.json", sums)
            result = subprocess.run(
                [sys.executable, "-I", "-c", LOADER, str(out), str(ROOT / "core" / "src")],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "ok")
        json.loads((MODULE / "module.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
