"""Removing an installed application (``installer remove``, menu *Remove an application*).

The removal is irreversible, so it is built from guards: the data decision is explicit (keep or
delete, no default), the plan is shown before anything happens, the application's name has to be
typed, and nothing is deleted behind the user's back:

* a link or a mount point is **never** deleted, only what is inside it, and a bind-mounted data
  folder is emptied by a helper container (the files a container created may belong to another
  user), always at the volume's own mount path;
* the target folder itself goes only if it is empty at the end and is neither a link nor a mount
  point.

The work is a list of steps. A marker file in the installer directory remembers the choices and
the finished steps, so an interrupted removal is continued by running the same command again.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .appmodules import AppModules
from .channel import Decision, Question
from .docker import DockerError, HelperMount
from .errors import InstallerError
from .fsutil import atomic_write_text
from .installer import Deps, InstalledData, Installer, Layout
from .lock import FileLock
from .state import (
    INSTALL_INFO_NAME,
    InstallRecord,
    StateError,
    load_install_info,
    load_installs,
    save_installs,
)
from .versions import Version
from .volumebackup import VolumeBackups, delete_command, measure_volume

REMOVING_DIR = "removing"  # <installer dir>/removing/<app>.json

STEP_STOP = "stop"
STEP_BACKUP = "final-backup"
STEP_DOWN = "down"
STEP_DEPROVISION = "deprovision"
STEP_DATA = "data"
STEP_IMAGES = "images"
STEP_FILES = "files"
STEP_REGISTRY = "registry"
# Up to here nothing is destroyed: a failure puts the application back.
_SAFE_STEPS = (STEP_STOP, STEP_BACKUP)


class RemovalError(InstallerError):
    """The removal cannot go on (the application is left as it is, or the step can be repeated)."""


@dataclass(frozen=True)
class DataArea:
    """A place where the application's data lives."""

    label: str
    path: str  # as the application sees it on the host
    real: str  # where it really is
    kind: str  # folder | link | mount point | docker volume
    size: int | None = None  # bytes, when known

    def text(self) -> str:
        where = self.path if self.real == self.path else f"{self.path} -> {self.real}"
        size = f", {_human(self.size)}" if self.size is not None else ""
        return f"{self.label}: {where} ({self.kind}{size})"


@dataclass(frozen=True)
class RemovalPlan:
    name: str
    target: Path
    version: str
    keep_data: bool
    final_backup: Path | None
    delete_images: bool
    modules: tuple[str, ...]
    areas: tuple[DataArea, ...]
    backups: DataArea | None
    resumed: bool = False
    steps: tuple[str, ...] = ()

    def text(self) -> str:
        lines = [f"Remove the application {self.name} {self.version} ({self.target})."]
        if self.resumed:
            lines.append("An earlier removal was interrupted; it continues with the same choices.")
        lines += ["", "What happens:"]
        lines.append("- the containers and networks are removed")
        lines.append("- the program files (releases, current) and the configuration (.env) go")
        lines.append("- the entry in the installer's registry goes")
        if self.delete_images:
            lines.append("- the application's Docker images are removed")
        for module in self.modules:
            if self.keep_data:
                lines.append(f"- module {module}: a last dump is taken, then its data is dropped")
            else:
                lines.append(f"- module {module}: the application's data in it is dropped")
        lines.append("")
        if self.keep_data:
            lines.append("THE DATA STAYS, where it is now:")
        else:
            lines.append("THE DATA IS DELETED (its contents; a link or mount point itself stays):")
        lines += [f"  {area.text()}" for area in self.areas]
        if self.backups is not None:
            lines.append(f"  {self.backups.text()}")
        if self.final_backup is not None:
            lines.append(f"A final backup is made first, into {self.final_backup}.")
        return "\n".join(lines)


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _kind(path: Path) -> str:
    if path.is_symlink():
        return "link"
    if os.path.ismount(path):
        return "mount point"
    return "folder"


def _area(label: str, path: Path, size: int | None = None) -> DataArea:
    return DataArea(label, str(path), os.path.realpath(path), _kind(path), size)


def _is_inside(child: str, parent: str) -> bool:
    child_path = os.path.normpath(child)
    parent_path = os.path.normpath(parent)
    return child_path == parent_path or child_path.startswith(parent_path + os.sep)


def _empty_folder(path: Path) -> list[str]:
    """Delete the files and folders inside ``path``, but never a link or a mount point.

    A link or mount point inside (and the folders that lead to it) stays; what is behind it is
    not followed. Returns the names that could not be deleted.
    """
    failed: list[str] = []
    if not path.is_dir() or path.is_symlink():
        return failed
    for entry in sorted(path.iterdir()):
        try:
            if entry.is_symlink() or os.path.ismount(entry):
                continue
            if entry.is_dir():
                failed += [f"{entry.name}/{name}" for name in _empty_folder(entry)]
                if not any(entry.iterdir()):
                    entry.rmdir()
            else:
                entry.unlink()
        except OSError:
            failed.append(entry.name)
    return failed


def _remove_if_empty(path: Path) -> bool:
    """Remove a folder that is empty, not a link and not a mount point."""
    try:
        if path.is_symlink() or os.path.ismount(path) or not path.is_dir() or any(path.iterdir()):
            return False
        path.rmdir()
    except OSError:
        return False
    return True


@dataclass
class _Marker:
    keep_data: bool
    final_backup: str | None
    delete_images: bool
    done: list[str] = field(default_factory=list)


class Remover:
    def __init__(
        self,
        deps: Deps,
        *,
        forget_secrets: Callable[[str], str | None] | None = None,
    ) -> None:
        self.d = deps
        self._installer = Installer(deps)
        self._modules: AppModules = self._installer.modules
        # Deletes the application's entries of the vault; returns a note for the user.
        self._forget_secrets = forget_secrets

    # --------------------------------------------------------------------- the marker

    def _marker_path(self, name: str) -> Path:
        return self.d.state_dir / REMOVING_DIR / f"{name}.json"

    def _read_marker(self, name: str) -> _Marker | None:
        path = self._marker_path(name)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return _Marker(
                bool(raw["keepData"]),
                raw.get("finalBackup"),
                bool(raw.get("deleteImages", False)),
                [str(step) for step in raw.get("done", [])],
            )
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RemovalError(f"The removal marker {path} is unreadable: {exc}") from exc

    def _write_marker(self, name: str, marker: _Marker) -> None:
        path = self._marker_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "keepData": marker.keep_data,
            "finalBackup": marker.final_backup,
            "deleteImages": marker.delete_images,
            "done": marker.done,
        }
        atomic_write_text(path, json.dumps(data, indent=2) + "\n", 0o640)

    def pending_keep_data(self, name: str) -> bool | None:
        """The data choice of an interrupted removal of ``name``; ``None`` if there is none."""
        marker = self._read_marker(name)
        return None if marker is None else marker.keep_data

    # ------------------------------------------------------------------------ the plan

    def plan(
        self,
        target: Path,
        *,
        keep_data: bool,
        final_backup: Path | None = None,
        delete_images: bool = False,
    ) -> RemovalPlan:
        """Describe the removal (changes nothing)."""
        info = load_install_info(target)
        if info is None:
            raise RemovalError("There is no installation in that folder.")
        marker = self._read_marker(info.name)
        if marker is not None:
            if marker.keep_data != keep_data:
                wanted = "--keep-data" if marker.keep_data else "--delete-data"
                raise RemovalError(
                    f"The removal of {info.name} was started with {wanted}; "
                    "continue it with the same choice."
                )
            keep_data = marker.keep_data
            delete_images = marker.delete_images
            final_backup = Path(marker.final_backup) if marker.final_backup else None
        layout = Layout(target)
        try:
            data: InstalledData | None = self._installer.installed_data(target)
        except InstallerError:
            if marker is None:
                raise
            data = None  # the release is already gone: only the last steps remain
        modules: tuple[str, ...] = ()
        areas: list[DataArea] = []
        if data is not None:
            missing = self._modules.not_installed(data.manifest)
            if missing:
                raise RemovalError(
                    "The module(s) this application uses are not installed: "
                    + ", ".join(missing)
                    + ". Install them first (installer modules install <name>) so they can "
                    "clean up the application's data."
                )
            modules = tuple(use.name for use in data.manifest.modules if use.name in info.modules)
            areas = self._areas(data)
        backups = _area("backups", layout.backups) if layout.backups.is_dir() else None
        done = marker.done if marker is not None else []
        steps = self._steps(final_backup, delete_images, keep_data, done)
        return RemovalPlan(
            info.name,
            target,
            info.version,
            keep_data,
            final_backup,
            delete_images,
            modules,
            tuple(areas),
            backups,
            resumed=marker is not None,
            steps=steps,
        )

    @staticmethod
    def _steps(
        final_backup: Path | None, delete_images: bool, keep_data: bool, done: list[str]
    ) -> tuple[str, ...]:
        wanted = [STEP_STOP, STEP_BACKUP] if final_backup is not None else []
        wanted += [STEP_DOWN, STEP_DEPROVISION]
        if not keep_data:
            wanted.append(STEP_DATA)
        if delete_images:
            wanted.append(STEP_IMAGES)
        wanted += [STEP_FILES, STEP_REGISTRY]
        return tuple(step for step in wanted if step not in done)

    def _areas(self, data: InstalledData) -> list[DataArea]:
        areas: list[DataArea] = []
        for volume in data.volumes:
            if volume.is_bind:
                size = measure_volume(self.d.docker, volume, data.image)
                areas.append(
                    _area(
                        volume.name,
                        Path(volume.source),
                        None if size is None else size * 1024,
                    )
                )
            else:
                areas.append(
                    DataArea(volume.name, volume.source, volume.source, "docker volume", None)
                )
        return areas

    # ----------------------------------------------------------------------- confirming

    def confirm(self, plan: RemovalPlan) -> None:
        question = Question(
            Decision.APP_REMOVE,
            plan.text() + f"\n\nThis cannot be undone. Type the application's name ({plan.name}).",
            title="Remove an application",
            expected=plan.name,
            hint=f"Pass --confirm {plan.name}.",
        )
        if not self.d.channel.ask(question):
            raise RemovalError("The application was not removed.")

    # ---------------------------------------------------------------------- the removal

    def remove(self, plan: RemovalPlan) -> list[str]:
        """Do what ``plan`` says. Returns notes about what could not be cleaned up."""
        notes: list[str] = []
        with FileLock(self._lock_path()):
            marker = self._read_marker(plan.name) or _Marker(
                plan.keep_data,
                str(plan.final_backup) if plan.final_backup else None,
                plan.delete_images,
            )
            self._write_marker(plan.name, marker)
            data = self._data_or_none(plan)
            self.d.log.info(
                f"Removing {plan.name} {plan.version} (keep data: {plan.keep_data}, "
                f"final backup: {plan.final_backup})"
            )
            for step in plan.steps:
                try:
                    self._run_step(step, plan, data, notes)
                except (InstallerError, DockerError, OSError) as exc:
                    if step in _SAFE_STEPS:
                        self._abandon(plan, data)
                        raise RemovalError(
                            f"The removal stopped before anything was deleted: {exc}"
                        ) from exc
                    raise RemovalError(
                        f"The removal stopped at the step '{step}': {exc}\n"
                        "Run the same command again to continue it."
                    ) from exc
                marker.done.append(step)
                if step != STEP_REGISTRY:
                    self._write_marker(plan.name, marker)
            self._marker_path(plan.name).unlink(missing_ok=True)
        self.d.log.info(f"{plan.name} is removed.")
        return notes

    def _lock_path(self) -> Path:
        self.d.state_dir.mkdir(parents=True, exist_ok=True)
        return self.d.state_dir / ".lock"

    def _data_or_none(self, plan: RemovalPlan) -> InstalledData | None:
        try:
            return self._installer.installed_data(plan.target)
        except InstallerError:
            return None

    def _abandon(self, plan: RemovalPlan, data: InstalledData | None) -> None:
        """A failure before the destructive steps: forget the marker, start the application."""
        self._marker_path(plan.name).unlink(missing_ok=True)
        if data is None:
            return
        problem = self._installer._restart_locked(plan.target, force_recreate=False)
        if problem is not None:
            self.d.log.warning(f"The application did not start again: {problem}")

    def _require(self, data: InstalledData | None, step: str) -> InstalledData:
        if data is None:
            raise RemovalError(f"The step '{step}' needs the installed release, which is gone.")
        return data

    def _run_step(
        self, step: str, plan: RemovalPlan, data: InstalledData | None, notes: list[str]
    ) -> None:
        if step == STEP_STOP:
            self._stop(self._require(data, step))
        elif step == STEP_BACKUP:
            self._final_backup(plan, self._require(data, step))
        elif step == STEP_DOWN:
            self._down(plan, data)
        elif step == STEP_DEPROVISION:
            self._deprovision(plan, data)
        elif step == STEP_DATA:
            self._delete_data(plan, data, notes)
        elif step == STEP_IMAGES:
            self._remove_images(data)
        elif step == STEP_FILES:
            self._delete_files(plan, notes)
        elif step == STEP_REGISTRY:
            self._forget(plan.name)

    def _stop(self, data: InstalledData) -> None:
        self.d.docker.compose_stop(
            data.manifest.project_name, data.compose_file, data.layout.compose_env
        )

    def _final_backup(self, plan: RemovalPlan, data: InstalledData) -> None:
        assert plan.final_backup is not None
        folder = plan.final_backup
        folder.mkdir(parents=True, exist_ok=True)
        now = self.d.clock()
        self._modules.backup(data.manifest, data.info, data.info.version, folder, now)
        wanted = [v for v in data.volumes if v.spec.backup]
        VolumeBackups(self.d.docker, self.d.channel, self.d.log).backup_all(
            wanted, data.image, data.info.version, folder, now
        )
        self.d.log.info(f"The final backup is in {folder}")

    def _down(self, plan: RemovalPlan, data: InstalledData | None) -> None:
        if data is None or not data.compose_file.is_file():
            self.d.log.warning("The compose file is gone; the containers are not touched.")
            return
        try:
            self.d.docker.compose_down(
                data.manifest.project_name,
                data.compose_file,
                data.layout.compose_env,
                volumes=not plan.keep_data,
            )
        except DockerError as exc:
            raise RemovalError(f"Removing the containers failed: {exc}") from exc

    def _deprovision(self, plan: RemovalPlan, data: InstalledData | None) -> None:
        if data is None:
            return
        data.layout.backups.mkdir(parents=True, exist_ok=True)
        self._modules.deprovision(
            data.manifest,
            data.info,
            keep_data=plan.keep_data,
            backups_dir=data.layout.backups,
            version=data.info.version,
        )

    def _delete_data(self, plan: RemovalPlan, data: InstalledData | None, notes: list[str]) -> None:
        layout = Layout(plan.target)
        if data is not None:
            for volume in data.volumes:
                if not volume.is_bind:
                    continue  # named volumes went with `compose down --volumes`
                self._empty_bind(volume.source, volume.spec.mount_path, volume.image or data.image)
        for area in (layout.backups, layout.data_dir):
            failed = _empty_folder(area)
            if failed:
                notes.append(f"Could not delete from {area}: {', '.join(sorted(failed)[:5])}")

    def _empty_bind(self, source: str, mount_path: str, image: str) -> None:
        if not Path(source).is_dir():
            return
        if not self.d.docker.image_exists(image):
            raise RemovalError(
                f"The image {image} is needed to empty {source} but it is not present."
            )
        result = self.d.docker.run_helper(
            image, delete_command(mount_path), mounts=[HelperMount(source, mount_path)]
        )
        if result.returncode != 0:
            tail = result.stderr.decode("utf-8", errors="replace").strip()[-300:]
            raise RemovalError(
                f"Emptying {source} failed: {tail or 'the helper reported an error'}"
            )

    def _remove_images(self, data: InstalledData | None) -> None:
        if data is None:
            return
        versions = [data.info.version, *data.info.previous_versions]
        for version in versions:
            try:
                refs = data.manifest.image_refs(Version.parse(version).image_tag)
            except ValueError:
                continue
            for ref in refs:
                try:
                    if self.d.docker.image_exists(ref):
                        self.d.docker.remove_image(ref)
                except DockerError as exc:
                    self.d.log.warning(f"The image {ref} was not removed: {exc}")

    def _delete_files(self, plan: RemovalPlan, notes: list[str]) -> None:
        layout = Layout(plan.target)
        if layout.current.is_symlink() or layout.current.exists():
            layout.current.unlink()
        for name in (layout.env_file, layout.compose_env):
            name.unlink(missing_ok=True)
        if layout.releases.is_dir():
            shutil.rmtree(layout.releases, ignore_errors=True)
            if layout.releases.exists():
                notes.append(f"Could not delete {layout.releases}.")
        if self._forget_secrets is not None:
            note = self._forget_secrets(plan.name)
            if note:
                notes.append(note)
        (plan.target / INSTALL_INFO_NAME).unlink(missing_ok=True)
        if not plan.keep_data:
            for folder in (layout.data_dir, layout.backups, layout.shared, plan.target):
                if folder.exists() and not _remove_if_empty(folder):
                    kind = _kind(folder)
                    notes.append(f"{folder} was left in place ({kind} or not empty).")
                    if folder == layout.data_dir:
                        break
        else:
            _remove_if_empty(layout.shared)  # not when the data is still in it

    def _forget(self, name: str) -> None:
        path = self.d.state_dir / "installs.json"
        try:
            records = load_installs(path)
        except StateError:
            return
        rest: list[InstallRecord] = [r for r in records if r.name != name]
        if len(rest) != len(records):
            save_installs(path, rest)


def now_stamp(clock: Callable[[], datetime]) -> str:
    return clock().strftime("%Y%m%dT%H%M%SZ")
