"""The files of an application's look, read from a folder, ready to send to the service.

The service checks everything again (file types, contents, sizes); this only gathers the files
and refuses the obvious mistakes early, with a message that names the file.
"""

from __future__ import annotations

import base64
from pathlib import Path

from installer.modulecontract import ModuleError

MAX_FILES = 64
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
STYLE_FILE = "style.css"


def read_theme(directory: Path) -> dict[str, str]:
    """``{relative path: base64 content}`` of the folder; it must hold a ``style.css``.

    Hidden files and folders (a name that starts with a dot) are left out; a link is refused, so
    a folder never hands over a file from somewhere else.
    """
    if not directory.is_dir():
        raise ModuleError(f"{directory} is not a folder.")
    files: dict[str, str] = {}
    total = 0
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.is_symlink():
            raise ModuleError(f"{relative.as_posix()} is a link; copy the file itself.")
        if not path.is_file():
            continue
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ModuleError(f"{relative.as_posix()} is larger than {MAX_FILE_BYTES // 1024} KB.")
        total += size
        if total > MAX_TOTAL_BYTES:
            raise ModuleError(
                f"The files together are larger than {MAX_TOTAL_BYTES // 1024 // 1024} MB."
            )
        files[relative.as_posix()] = base64.b64encode(path.read_bytes()).decode("ascii")
        if len(files) > MAX_FILES:
            raise ModuleError(f"At most {MAX_FILES} files are accepted.")
    if STYLE_FILE not in files:
        raise ModuleError(f"The folder {directory} has no {STYLE_FILE}.")
    return files
