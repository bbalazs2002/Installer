#!/usr/bin/env python3
"""Build the Docker image of the auth service and save it as ``auth-image.tar.gz``.

Run by ``scripts/build_module.py auth``: ``python build_assets.py <output-dir>``. The image is
tagged ``installer-auth:<version>`` (the version of ``module.json``); the module loads the file
with ``docker load`` on the server, so no server ever builds anything.
"""

from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: build_assets.py <output-dir>", file=sys.stderr)
        return 2
    output = Path(argv[0])
    version = json.loads((HERE / "module.json").read_text(encoding="utf-8"))["version"]
    tag = f"installer-auth:{version}"
    subprocess.run(["docker", "build", "-t", tag, str(HERE / "service")], check=True)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / "auth-image.tar.gz"
    with subprocess.Popen(["docker", "save", tag], stdout=subprocess.PIPE) as saver:
        assert saver.stdout is not None
        # ``mtime=0``: the same image gives the same bytes.
        with archive.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as packed:
            shutil.copyfileobj(saver.stdout, packed)
    if saver.returncode != 0:
        archive.unlink(missing_ok=True)
        print("docker save failed", file=sys.stderr)
        return 1
    print(archive)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
