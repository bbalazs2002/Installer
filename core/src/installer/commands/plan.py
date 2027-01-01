"""Planning an installation, update or downgrade (menu *Install / update*, ``installer plan``).

The plan is made in the same way whether the version and the port were chosen in a dialog or
given on the command line; changing nothing is the whole point of it.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..app import Context
from ..backup import backup_refs
from ..errors import InstallerError
from ..github import GitHub, Release
from ..installer import Installer, ReleaseMeta
from ..manifest import Manifest
from ..plan import Plan, PlanRequest, build_plan, format_plan
from ..state import InstallInfo, inspect_target, load_install_info
from ..versions import Version


@dataclass(frozen=True)
class PlanResult:
    plan: Plan
    problems: tuple[str, ...]
    port: int

    @property
    def can_proceed(self) -> bool:
        return self.plan.can_proceed and not self.problems

    def text(self) -> str:
        text = format_plan(self.plan)
        if self.problems:
            text += "\n\nPre-checks:\n" + "\n".join(f"  ✗ {p}" for p in self.problems)
        return text


def release_version(release: Release) -> Version:
    version = release.version
    if version is None:
        raise InstallerError(f"The tag {release.tag} is not a valid version (SemVer).")
    return version


def find_release(github: GitHub, repo: str, *, tag: str | None = None,
                 version: Version | None = None) -> Release:  # fmt: skip
    """The release with the given tag or version; raises when there is none."""
    for release in github.list_releases(repo):
        if (tag is not None and release.tag == tag) or (
            version is not None and release.version == version
        ):
            return release
    raise InstallerError(f"Release {tag or version} was not found in {repo}.")


def existing_install(target: Path) -> InstallInfo | None:
    return load_install_info(target) if target.is_dir() else None


def default_port(manifest: Manifest, existing: InstallInfo | None) -> int:
    return (existing.port if existing and existing.port else None) or manifest.port_default


def make_plan(
    ctx: Context,
    installer: Installer,
    repo: str,
    release: Release,
    meta: ReleaseMeta,
    target: Path,
    port: int,
) -> PlanResult:
    """Build the plan and run the pre-checks. Changes nothing on the server."""
    existing = existing_install(target)
    plan = build_plan(
        PlanRequest(
            repo=repo,
            version=release_version(release),
            target=str(target),
            manifest=meta.manifest,
            target_state=inspect_target(target),
            registry=ctx.registry(),
            requested_migrations=meta.migrations,
            module_lines=ctx.app_modules().describe(
                meta.manifest, existing.modules if existing else None
            ),
            backups=(
                [
                    ref
                    for series in ctx.app_modules().series(existing).values()
                    for ref in backup_refs(target / "backups", series)
                ]
                if existing
                else ()
            ),
        )
    )
    problems = installer.preflight(meta, release, target, kind=plan.kind, port=port)
    return PlanResult(plan, tuple(problems), port)


def run_plan(ctx: Context, repo: str, version: Version, target_text: str) -> PlanResult:
    """``installer plan``: everything from a version number to the finished plan."""
    release = find_release(ctx.github(), repo, version=version)
    target = Path(os.path.realpath(target_text))
    ctx.paths.tmp_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="plan-", dir=ctx.paths.tmp_dir))
    try:
        installer = ctx.installer()
        meta = installer.fetch_metadata(repo, release, work_dir)
        port = default_port(meta.manifest, existing_install(target))
        return make_plan(ctx, installer, repo, release, meta, target, port)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
