"""Core test package. Puts ``core/src`` and the repository root (``testsupport``) on the path."""

import sys
from pathlib import Path

_CORE = Path(__file__).resolve().parent.parent
for _path in (_CORE / "src", _CORE.parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
