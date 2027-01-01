"""Builds releases of tiny real modules (a descriptor and a code archive) for the module tests."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections.abc import Mapping, Sequence

from installer.modulecontract import MODULE_API

from .fake_release import MemoryGitHub

# The code every fake module runs. It records what the core calls in ``calls.log`` in the
# installer directory and fails on request (``fail-install`` / ``fail-update`` marker files).
CODE = """
import argparse
from pathlib import Path

from installer.modulecontract import Module, ModuleStatus


def _log(ctx, text):
    with open(Path(ctx.state_dir) / "calls.log", "a", encoding="utf-8") as handle:
        handle.write(text + "\\n")


def _fail(ctx, marker):
    if (Path(ctx.state_dir) / marker).exists():
        raise RuntimeError(marker)


class _Module(Module):
    def register_install_options(self, parser):
        parser.add_argument("--flavour", default="plain")

    def install(self, ctx, options):
        _log(ctx, f"install {ctx.name} {ctx.release_dir.resolve().name} flavour={options.flavour}")
        _fail(ctx, "fail-install")

    def update(self, ctx, previous):
        _log(ctx, f"update {ctx.name} {previous} -> {ctx.release_dir.resolve().name}")
        _fail(ctx, "fail-update")

    def remove(self, ctx, *, purge, final_backup):
        _log(ctx, f"remove {ctx.name} purge={purge}")

    def status(self, ctx):
        return ModuleStatus(True, "running " + ctx.release_dir.resolve().name)

    def purge_warnings(self, ctx):
        return ["All data of the module is lost."]

    def register_cli(self, subparsers):
        subparsers.add_parser("ping", help="answers pong")

    def run_cli(self, ctx, args):
        print(f"pong from {ctx.name} {ctx.release_dir.resolve().name}")
        return 0

    def impact_of_update(self, ctx):
        return ["Applications lose their connection for a moment."]


MODULE = _Module()
"""


def module_files(
    name: str,
    version: str,
    *,
    depends_on: Mapping[str, str] | None = None,
    api: int = MODULE_API,
    code: str = CODE,
    extra_files: Mapping[str, bytes] | None = None,
) -> dict[str, bytes]:
    """The assets of a module release, including ``SHA256SUMS``."""
    extras = dict(extra_files or {})
    descriptor = {
        "name": name,
        "version": version,
        "title": name.title() + " module",
        "description": f"The {name} test module.",
        "api": api,
        "entry": f"installer_{name}:MODULE",
        "code": f"{name}.pyz",
        "dependsOn": dict(depends_on or {}),
        "files": sorted(extras),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"installer_{name}/__init__.py", code)
    files: dict[str, bytes] = {
        "module.json": json.dumps(descriptor).encode("utf-8"),
        f"{name}.pyz": buffer.getvalue(),
        **extras,
    }
    sums = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {file}\n" for file, data in sorted(files.items())
    )
    files["SHA256SUMS"] = sums.encode("utf-8")
    return files


def add_module(
    github: MemoryGitHub,
    name: str,
    version: str,
    *,
    prerelease: bool = False,
    tamper: str | None = None,
    omit: Sequence[str] = (),
    **kwargs: object,
) -> None:
    files = module_files(name, version, **kwargs)  # type: ignore[arg-type]
    if tamper is not None:
        files[tamper] = files[tamper] + b"X"
    for item in omit:
        files.pop(item, None)
    github.add_raw(f"{name}-v{version}", files, prerelease=prerelease)
