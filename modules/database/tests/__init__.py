"""Database module tests. Puts the module, the core and the repository root on the path."""

import sys
from pathlib import Path

_MODULE = Path(__file__).resolve().parent.parent
for _path in (_MODULE / "src", _MODULE.parent.parent / "core" / "src", _MODULE.parent.parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
