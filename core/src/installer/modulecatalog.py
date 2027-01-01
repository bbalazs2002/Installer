"""The modules that can be installed: the releases of the installer's repository.

Every release of a module is a GitHub release whose tag is ``<name>-v<semver>`` (``database-v1.0.0``).
The installer's own releases are tagged ``v<semver>`` and are never mistaken for a module's. There
is no separate catalog file that could fall out of step with the releases.

A release carries ``module.json`` (see :mod:`installer.modulecontract`), the code archive, the
files named in ``files`` and ``SHA256SUMS`` over all of them. Downloads are verified before anything
is placed in the installer's directory.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .fsutil import atomic_symlink
from .github import GitHub, Release
from .installer import ReleaseError, parse_sums, verify_file
from .modulecontract import DESCRIPTOR_NAME, ModuleDescriptor, ModuleError
from .versions import Version

SUMS_ASSET = "SHA256SUMS"
TAG_RE = re.compile(
    r"^(?P<name>[a-z][a-z0-9-]*)-v(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?)$"
)


@dataclass(frozen=True)
class CatalogEntry:
    name: str
    version: Version
    release: Release

    @property
    def prerelease(self) -> bool:
        return self.release.prerelease or self.version.is_prerelease


def parse_module_tag(tag: str) -> tuple[str, Version] | None:
    match = TAG_RE.match(tag)
    if match is None:
        return None
    version = Version.try_parse(match["version"])
    return (match["name"], version) if version is not None else None


def module_releases(releases: list[Release]) -> dict[str, list[CatalogEntry]]:
    """Group the releases that are module releases by module, newest version first."""
    grouped: dict[str, list[CatalogEntry]] = {}
    for release in releases:
        parsed = parse_module_tag(release.tag)
        if parsed is None:
            continue
        name, version = parsed
        grouped.setdefault(name, []).append(CatalogEntry(name, version, release))
    for entries in grouped.values():
        entries.sort(key=lambda e: e.version, reverse=True)
    return grouped


def latest_entry(entries: list[CatalogEntry], *, prerelease: bool = False) -> CatalogEntry | None:
    for entry in entries:
        if prerelease or not entry.prerelease:
            return entry
    return None


class Catalog:
    """The module releases of one repository, fetched once and remembered."""

    def __init__(self, github: GitHub, repo: str) -> None:
        self._github = github
        self._repo = repo
        self._entries: dict[str, list[CatalogEntry]] | None = None
        self._descriptors: dict[tuple[str, str], ModuleDescriptor] = {}

    @property
    def repo(self) -> str:
        return self._repo

    def entries(self) -> dict[str, list[CatalogEntry]]:
        if self._entries is None:
            self._entries = module_releases(self._github.list_releases(self._repo))
        return self._entries

    def names(self) -> list[str]:
        return sorted(self.entries())

    def latest(self, name: str) -> CatalogEntry | None:
        return latest_entry(self.entries().get(name, []))

    def find(self, name: str, version: Version | None = None) -> CatalogEntry | None:
        """The release of ``name`` with ``version`` (the latest stable one without)."""
        entries = self.entries().get(name, [])
        if version is None:
            return latest_entry(entries)
        for entry in entries:
            if entry.version == version:
                return entry
        return None

    def descriptor(self, entry: CatalogEntry) -> ModuleDescriptor:
        """``module.json`` of a release (downloaded without the rest, not yet verified: it is
        used to show and plan; the installation verifies every file)."""
        key = (entry.name, str(entry.version))
        cached = self._descriptors.get(key)
        if cached is not None:
            return cached
        asset = entry.release.asset(DESCRIPTOR_NAME)
        if asset is None:
            raise ModuleError(f"The release {entry.release.tag} has no {DESCRIPTOR_NAME}.")
        with tempfile.TemporaryDirectory(prefix="module-info-") as scratch:
            target = Path(scratch) / DESCRIPTOR_NAME
            self._github.download_asset(self._repo, asset, target)
            descriptor = ModuleDescriptor.parse(
                target.read_bytes(), origin=f"{entry.release.tag}/{DESCRIPTOR_NAME}"
            )
        check_matches_tag(descriptor, entry)
        self._descriptors[key] = descriptor
        return descriptor

    def download(self, entry: CatalogEntry, releases_dir: Path) -> tuple[ModuleDescriptor, Path]:
        """Download, verify and place a release at ``releases_dir/<version>``.

        Returns the descriptor and the directory. A directory of the same version that already
        exists is replaced (it can only be a leftover of an interrupted run).
        """
        releases_dir.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix=".download-", dir=releases_dir))
        try:
            return self._download_into(entry, scratch, releases_dir / str(entry.version))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _download_into(
        self, entry: CatalogEntry, scratch: Path, final: Path
    ) -> tuple[ModuleDescriptor, Path]:
        release = entry.release
        sums_asset = release.asset(SUMS_ASSET)
        if sums_asset is None:
            raise ModuleError(f"The release {release.tag} has no {SUMS_ASSET}.")
        self._github.download_asset(self._repo, sums_asset, scratch / SUMS_ASSET)
        try:
            sums = parse_sums((scratch / SUMS_ASSET).read_text(encoding="utf-8"))
        except ReleaseError as exc:
            raise ModuleError(str(exc)) from exc
        descriptor_asset = release.asset(DESCRIPTOR_NAME)
        if descriptor_asset is None:
            raise ModuleError(f"The release {release.tag} has no {DESCRIPTOR_NAME}.")
        self._github.download_asset(self._repo, descriptor_asset, scratch / DESCRIPTOR_NAME)
        descriptor = ModuleDescriptor.parse(
            (scratch / DESCRIPTOR_NAME).read_bytes(), origin=f"{release.tag}/{DESCRIPTOR_NAME}"
        )
        check_matches_tag(descriptor, entry)
        wanted = [DESCRIPTOR_NAME, descriptor.code, *descriptor.files]
        for name in wanted:
            asset = release.asset(name)
            expected = sums.get(name)
            if asset is None:
                raise ModuleError(f"The release {release.tag} has no file {name}.")
            if expected is None:
                raise ModuleError(f"{SUMS_ASSET} does not contain the sum of {name}.")
            if name != DESCRIPTOR_NAME:
                (scratch / name).parent.mkdir(parents=True, exist_ok=True)
                self._github.download_asset(self._repo, asset, scratch / name)
            try:
                verify_file(scratch / name, expected, name)
            except ReleaseError as exc:
                raise ModuleError(str(exc)) from exc
        descriptor.check_api()
        if final.exists():
            shutil.rmtree(final)
        shutil.move(str(scratch), str(final))
        return descriptor, final


def check_matches_tag(descriptor: ModuleDescriptor, entry: CatalogEntry) -> None:
    if descriptor.name != entry.name or descriptor.version != entry.version:
        raise ModuleError(
            f"The release {entry.release.tag} contains {descriptor.name} {descriptor.version}; "
            "the tag and the descriptor disagree."
        )


def activate(module_dir: Path, version: Version) -> None:
    """Point ``current`` at ``releases/<version>``."""
    atomic_symlink(module_dir / "current", f"releases/{version}")


def previous_target(module_dir: Path) -> str | None:
    """Where ``current`` points now (the text of the link), or ``None``."""
    link = module_dir / "current"
    try:
        return str(Path(str(link.readlink())))
    except OSError:
        return None
