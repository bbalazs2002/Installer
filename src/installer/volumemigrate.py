"""Copying the contents of a directory or Docker volume into a directory (a one-time move of
data into the installation folder).

Used when an application's new release keeps a data set in a bind directory that the installed
release kept in a named Docker volume, and when the shared database's data moves into the
installer's folder. Always a *copy*: the source is mounted read-only and is never removed.
A throw-away container (the helper) does the work, so file owners and modes are kept (``cp -a``).
"""

from __future__ import annotations

from pathlib import Path

from .docker import Docker, DockerError, HelperMount
from .errors import InstallerError

FROM_MOUNT = "/from"
TO_MOUNT = "/to"
COPY_TIMEOUT = 6 * 3600


class MigrationError(InstallerError):
    """The data could not be copied. The message is user-facing; the source is untouched."""


def is_empty_directory(path: Path) -> bool:
    """True if ``path`` is an existing directory without any entry (not even hidden ones)."""
    try:
        return path.is_dir() and not any(path.iterdir())
    except OSError:
        return False


def check_link(path: Path) -> None:
    """A link whose destination does not exist is explained, never replaced."""
    if path.is_symlink() and not path.exists():
        raise MigrationError(
            f"{path} is a link to {path.readlink()}, which does not exist. Create that "
            "directory (or fix the link) first; the installer never creates what a link "
            "points to."
        )


def check_target(path: Path) -> None:
    """The target directory must be empty, or not exist. A dangling link is explained."""
    check_link(path)
    if path.exists() and not path.is_dir():
        raise MigrationError(f"{path} is not a directory.")
    if path.is_dir() and not is_empty_directory(path):
        raise MigrationError(
            f"{path} is not empty, so nothing is copied into it. If an earlier attempt was "
            "interrupted, empty the directory and run it again; the original data is still "
            "where it was."
        )


def _count(docker: Docker, image: str, source: str, mount: str, path: str) -> int:
    result = docker.run_helper(
        image,
        ("sh", "-c", f"find {path} | wc -l"),
        mounts=[HelperMount(source, mount, read_only=True)],
        timeout=3600,
    )
    if result.returncode != 0:
        raise MigrationError("Counting the files failed: " + result.stderr.decode()[-200:])
    return int(result.stdout.decode().split()[0])


def copy_into(
    docker: Docker,
    image: str,
    source: str,
    target: Path,
    *,
    subdir: str = "",
    owner: tuple[int, int] | None = None,
) -> int:
    """Copy everything in ``source`` (a volume name or a host directory) into ``target``
    (below ``subdir`` if given), check the entry count and return it.

    ``owner`` (uid, gid) is applied to the copied tree when given; without it ``cp -a`` keeps
    the original owners.
    """
    check_link(target)
    check_target(target / subdir if subdir else target)
    target.mkdir(parents=True, exist_ok=True)
    destination = f"{TO_MOUNT}/{subdir}" if subdir else TO_MOUNT
    script = f"mkdir -p {destination} && cp -a {FROM_MOUNT}/. {destination}/"
    if owner is not None:
        script += f" && chown -R {int(owner[0])}:{int(owner[1])} {destination}"
    try:
        result = docker.run_helper(
            image,
            ("sh", "-c", script),
            mounts=[
                HelperMount(source, FROM_MOUNT, read_only=True),
                HelperMount(str(target), TO_MOUNT),
            ],
            timeout=COPY_TIMEOUT,
        )
        if result.returncode != 0:
            raise MigrationError(
                "Copying the data failed: " + (result.stderr.decode(errors="replace")[-300:])
            )
        before = _count(docker, image, source, FROM_MOUNT, FROM_MOUNT)
        after = _count(docker, image, str(target), TO_MOUNT, destination)
    except DockerError as exc:
        raise MigrationError(str(exc)) from exc
    if before != after:
        raise MigrationError(
            f"The copy is incomplete ({after} of {before} entries). The original data is "
            f"untouched; empty {target} and try again."
        )
    return before
