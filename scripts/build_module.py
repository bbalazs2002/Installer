#!/usr/bin/env python3
"""Build the release assets of a module: ``module.json``, ``<name>.pyz`` and ``SHA256SUMS``.

Usage: ``python scripts/build_module.py <name> [output-dir]`` (default ``dist/<name>``).

The code archive holds only the module's package (``installer_<name>``), no tests and no caches.
The core loads it with ``zipimport``, so it is a plain zip, not a zipapp. Extra files named in
``module.json`` (``files``) are copied from the module's folder next to it. A module that has
to build one of them (the auth module's Docker image) ships ``build_assets.py``: it is run as
``python build_assets.py <output-dir>`` first, and a file it made there is not copied over.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_SUFFIXES = {".pyc", ".pyo"}


def build(name: str, output: Path) -> Path:
    """Create the assets in ``output`` and return it."""
    module = ROOT / "modules" / name
    descriptor_path = module / "module.json"
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    if descriptor.get("name") != name:
        raise SystemExit(f"{descriptor_path} names the module {descriptor.get('name')!r}.")
    package = module / "src" / f"installer_{name}"
    if not package.is_dir():
        raise SystemExit(f"Missing package folder: {package}")
    output.mkdir(parents=True, exist_ok=True)

    code = output / descriptor["code"]
    with zipfile.ZipFile(code, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(package.rglob("*")):
            if path.is_dir() or "__pycache__" in path.parts or path.suffix in SKIP_SUFFIXES:
                continue
            archive.write(path, path.relative_to(package.parent).as_posix())

    (output / "module.json").write_bytes(descriptor_path.read_bytes())
    builder = module / "build_assets.py"
    if builder.is_file():
        subprocess.run(
            [sys.executable, str(builder), str(output.resolve())], check=True, cwd=module
        )
    for extra in descriptor.get("files", []):
        if (output / extra).is_file():
            continue  # made by build_assets.py
        source = module / extra
        if not source.is_file():
            raise SystemExit(f"Missing extra file: {source}")
        (output / extra).write_bytes(source.read_bytes())

    names = ["module.json", descriptor["code"], *descriptor.get("files", [])]
    lines = [
        f"{hashlib.sha256((output / item).read_bytes()).hexdigest()}  {item}\n"
        for item in sorted(names)
    ]
    (output / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")
    return output


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: build_module.py <name> [output-dir]", file=sys.stderr)
        return 2
    target = Path(args[1]) if len(args) > 1 else ROOT / "dist" / args[0]
    print(build(args[0], target))
    return 0


if __name__ == "__main__":
    sys.exit(main())
