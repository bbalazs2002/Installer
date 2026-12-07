"""Updating installed applications without a person at the keyboard (``installer update``).

The strict mode: an update runs only if nothing in it needs a human decision. The checks
happen before anything is changed (the download is staged, the compose file reviewed and the
environment decided, all ahead of the first backup), and an update that needs a person is
*skipped and reported*, never forced:

* a release older than the installed one (that is a rollback, with its own confirmation);
* a release that is not a plain update (same version, other repository, blocked target);
* risky lines in the compose file, or a new variable that has no default.

A failed start leaves the failure in place for inspection; nothing is rolled back.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..app import Context
from ..channel import NeedsHuman
from ..errors import EXIT_ERROR, EXIT_NEEDS_HUMAN, EXIT_OK, InstallerError
from ..github import Release
from ..installer import InstallJob
from ..plan import PlanKind
from ..state import InstallRecord, load_install_info
from ..versions import Version
from .plan import default_port, find_release, make_plan, release_version


class UpdateStatus(str, Enum):
    UPDATED = "updated"
    UP_TO_DATE = "up-to-date"
    NEEDS_HUMAN = "needs-human"
    FAILED = "failed"


@dataclass(frozen=True)
class UpdateOutcome:
    app: str
    status: UpdateStatus
    from_version: str
    to_version: str | None = None
    reason: str = ""

    def to_json(self) -> dict[str, object]:
        return {
            "app": self.app,
            "status": self.status.value,
            "from": self.from_version,
            "to": self.to_version,
            "reason": self.reason,
        }

    def text(self) -> str:
        if self.status is UpdateStatus.UPDATED:
            return f"{self.app}: updated {self.from_version} -> {self.to_version}"
        if self.status is UpdateStatus.UP_TO_DATE:
            return f"{self.app}: up to date ({self.from_version})"
        label = "needs a person" if self.status is UpdateStatus.NEEDS_HUMAN else "FAILED"
        target = f" -> {self.to_version}" if self.to_version else ""
        return f"{self.app}: {label} ({self.from_version}{target}): {self.reason}"


def exit_code(outcomes: Sequence[UpdateOutcome]) -> int:
    """1 if any update failed, else 4 if any was skipped for a human decision, else 0."""
    statuses = {o.status for o in outcomes}
    if UpdateStatus.FAILED in statuses:
        return EXIT_ERROR
    if UpdateStatus.NEEDS_HUMAN in statuses:
        return EXIT_NEEDS_HUMAN
    return EXIT_OK


def run_update(ctx: Context, record: InstallRecord, *, to: Version | None = None) -> UpdateOutcome:
    """Update one application to ``to`` or, without it, to the newest stable release."""
    target = Path(record.path)
    info = load_install_info(target)
    if info is None:
        return UpdateOutcome(
            record.name, UpdateStatus.FAILED, record.version, reason="Nothing is installed there."
        )
    current = Version.parse(info.version)
    outcome = UpdateOutcome(record.name, UpdateStatus.UP_TO_DATE, info.version)
    try:
        github = ctx.github()
        release = (
            find_release(github, info.repo, version=to)
            if to is not None
            else github.latest_stable(info.repo)
        )
        if release is None:
            return outcome
        version = release_version(release)
        if version == current:
            return outcome
        if version < current:
            return _skipped(
                record, info.version, version, "That is older than the installed version; "
                "use the rollback command."
            )  # fmt: skip
        return _update(ctx, record, target, release, version)
    except NeedsHuman as exc:
        return _skipped(record, info.version, None, str(exc))
    except InstallerError as exc:
        return UpdateOutcome(record.name, UpdateStatus.FAILED, info.version, reason=str(exc))


def _skipped(
    record: InstallRecord, installed: str, version: Version | None, reason: str
) -> UpdateOutcome:
    return UpdateOutcome(
        record.name,
        UpdateStatus.NEEDS_HUMAN,
        installed,
        str(version) if version is not None else None,
        reason,
    )


def _update(
    ctx: Context, record: InstallRecord, target: Path, release: Release, version: Version
) -> UpdateOutcome:
    ctx.paths.tmp_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="update-", dir=ctx.paths.tmp_dir))
    installed = record.version
    try:
        installer = ctx.installer()
        meta = installer.fetch_metadata(record.repo, release, work_dir)
        info = load_install_info(target)
        port = default_port(meta.manifest, info)
        planned = make_plan(ctx, installer, record.repo, release, meta, target, port)
        plan = planned.plan
        if plan.kind is not PlanKind.UPDATE:
            return _skipped(
                record, installed, version, f"This is not a plain update ({plan.kind.value})."
            )
        if not planned.can_proceed:
            reasons = [*plan.blockers, *planned.problems]
            return UpdateOutcome(
                record.name, UpdateStatus.FAILED, installed, str(version), "; ".join(reasons)
            )
        # Running the command is the consent an UPDATE plan asks for; nothing else is assumed.
        result = installer.install(InstallJob(record.repo, release, meta, plan, target, port))
        ctx.log.info(f"Unattended update: {record.name} {installed} -> {result.version}")
        return UpdateOutcome(record.name, UpdateStatus.UPDATED, installed, result.version)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def run_update_all(ctx: Context) -> list[UpdateOutcome]:
    """Every installed application, one after the other; a problem with one never stops the rest."""
    return [run_update(ctx, record) for record in ctx.registry()]


def find_record(ctx: Context, name: str) -> InstallRecord:
    for record in ctx.registry():
        if record.name == name:
            return record
    raise InstallerError(f"There is no installed application called {name}.")
