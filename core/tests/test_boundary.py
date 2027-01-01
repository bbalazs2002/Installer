"""The core knows no module by name: modules are reached only through the contract."""

import re
import unittest
from pathlib import Path

CORE_SRC = Path(__file__).resolve().parent.parent / "src" / "installer"
MODULE_IMPORT = re.compile(r"^\s*(?:from|import)\s+installer_\w+", re.MULTILINE)


class BoundaryTests(unittest.TestCase):
    def test_the_core_never_imports_a_module_package(self) -> None:
        offenders = [
            str(path.relative_to(CORE_SRC))
            for path in CORE_SRC.rglob("*.py")
            if MODULE_IMPORT.search(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])

    def test_the_core_has_no_special_case_for_the_database_module(self) -> None:
        # the v2 compatibility shim, and a word in a menu (the kind of a backup part)
        allowed = {"manifest.py", "state.py", "flows_data.py"}
        offenders = []
        for path in CORE_SRC.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if re.search(r"""[\"']database[\"']""", text) and path.name not in allowed:
                offenders.append(path.name)
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
