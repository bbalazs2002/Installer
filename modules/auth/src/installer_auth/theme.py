"""The files of an application's look, read from the archive the application's release carries.

The archive (``branding.theme`` of ``deploy.json``, a ``.tar.gz``) is read in memory and never
extracted, so nothing in it can write anywhere. The service checks everything again (file types,
contents, sizes); this refuses the obvious mistakes early, with a message that names the file.
"""

from __future__ import annotations

import base64
import posixpath
import tarfile
from pathlib import Path

from installer.modulecontract import ModuleError

MAX_FILES = 64
MAX_MEMBERS = 256  # files, folders and anything else in the archive
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
STYLE_FILE = "style.css"


def read_theme(archive: Path) -> dict[str, str]:
    """``{relative path: base64 content}`` of a ``.tar.gz``; it must hold a ``style.css``.

    Accepted: plain files and folders. Refused: absolute or ``..`` names, links, devices and
    every other kind of entry, too many entries, and files that are too large (counted while
    reading, so a small archive cannot grow into a large one). Hidden files and folders (a name
    that starts with a dot) are left out.
    """
    files: dict[str, str] = {}
    total = 0
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            for count, member in enumerate(tar, start=1):
                if count > MAX_MEMBERS:
                    raise ModuleError(f"The archive has more than {MAX_MEMBERS} entries.")
                name = member.name
                clean = posixpath.normpath(name)
                if name.startswith("/") or "\\" in name or ".." in clean.split("/"):
                    raise ModuleError(f"The archive entry {name!r} has a path that is not allowed.")
                parts = [p for p in clean.split("/") if p not in ("", ".")]
                if member.isdir():
                    continue
                if not member.isfile():
                    raise ModuleError(
                        f"The archive entry {name!r} is a link or a special file; "
                        "only plain files and folders are accepted."
                    )
                if not parts or any(p.startswith(".") for p in parts):
                    continue
                relative = "/".join(parts)
                if member.size > MAX_FILE_BYTES:
                    raise ModuleError(f"{relative} is larger than {MAX_FILE_BYTES // 1024} KB.")
                handle = tar.extractfile(member)
                assert handle is not None
                data = handle.read(MAX_FILE_BYTES + 1)
                if len(data) > MAX_FILE_BYTES:
                    raise ModuleError(f"{relative} is larger than {MAX_FILE_BYTES // 1024} KB.")
                total += len(data)
                if total > MAX_TOTAL_BYTES:
                    raise ModuleError(
                        f"The files together are larger than {MAX_TOTAL_BYTES // 1024 // 1024} MB."
                    )
                if relative in files:
                    raise ModuleError(f"The archive has {relative} twice.")
                files[relative] = base64.b64encode(data).decode("ascii")
                if len(files) > MAX_FILES:
                    raise ModuleError(f"At most {MAX_FILES} files are accepted.")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ModuleError(f"{archive.name} is not a readable .tar.gz archive ({exc}).") from exc
    if STYLE_FILE not in files:
        raise ModuleError(f"The archive {archive.name} has no {STYLE_FILE}.")
    return files
