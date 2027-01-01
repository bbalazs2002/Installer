"""A new installation without a person at the keyboard (``installer install``).

Only an installation that needs no decision goes ahead: the target must be new, the release
unambiguous, the environment complete (``--env-file`` plus defaults), the Postgres server
unambiguous and the compose file free of anything the menu would have asked about. Whatever
is not, raises :class:`~installer.channel.NeedsHuman` before anything has been created.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from ..app import Context
from ..errors import InstallerError
from ..installer import InstallJob, InstallResult
from ..plan import PlanKind
from ..targets import validate_target
from ..versions import Version
from .plan import default_port, existing_install, find_release, make_plan, release_version


def run_install(
    ctx: Context, repo: str, version: Version | None, target_text: str, *, port: int | None = None
) -> InstallResult:
    """Install ``version`` (default: the newest stable release) of ``repo`` into a new target."""
    github = ctx.github()
    release = (
        find_release(github, repo, version=version) if version is not None
        else github.latest_stable(repo)
    )  # fmt: skip
    if release is None:
        raise InstallerError(f"{repo} has no stable release.")
    check = validate_target(target_text, state_dir=ctx.paths.state_dir, registry=ctx.registry())
    if check.path is None:
        raise InstallerError(check.error or "The target directory cannot be used.")
    target = check.path
    release_version(release)  # a tag that is no version is an error before anything is downloaded

    ctx.paths.tmp_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="install-", dir=ctx.paths.tmp_dir))
    try:
        installer = ctx.installer()
        meta = installer.fetch_metadata(repo, release, work_dir)
        chosen = port if port is not None else default_port(meta.manifest, existing_install(target))
        planned = make_plan(ctx, installer, repo, release, meta, target, chosen)
        plan = planned.plan
        if plan.kind is not PlanKind.NEW:
            raise InstallerError(
                f"The target already holds an installation ({plan.kind.value}); "
                "use the update command for it."
            )
        if not planned.can_proceed:
            raise InstallerError("; ".join([*plan.blockers, *planned.problems]))
        # Running the command is the consent a NEW plan asks for.
        result = installer.install(InstallJob(repo, release, meta, plan, target, chosen))
        ctx.log.info(f"Unattended installation: {meta.manifest.name} {result.version}")
        return result
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
