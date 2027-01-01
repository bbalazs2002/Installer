"""The single place for Docker calls: an interface plus the data it exchanges.

The real implementation (``docker_cli.SubprocessDocker``) runs every command with list arguments
(``shell=False``) and a timeout, and passes secrets only through stdin or files, never through
arguments or the environment. Tests use an in-process fake (``tests/fake_docker.py``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import InstallerError


class DockerError(InstallerError):
    """A Docker call failed or Docker is unavailable. The message is user-facing."""


@dataclass(frozen=True)
class DockerInfo:
    version: str
    compose_version: str


@dataclass(frozen=True)
class MountInfo:
    """A mount of a container: ``source`` is the volume name or the host directory."""

    kind: str  # "volume" or "bind"
    source: str
    destination: str
    read_only: bool = False


@dataclass(frozen=True)
class ContainerInfo:
    """What the installer needs to know about a (running) container."""

    name: str
    image: str
    env: Mapping[str, str] = field(default_factory=dict)
    exposed_ports: tuple[str, ...] = ()
    # network name -> aliases of the container on that network
    networks: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    mounts: tuple[MountInfo, ...] = ()
    # ``"127.0.0.1:15432->5432/tcp"`` for every published port
    published_ports: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    state: str = "running"  # running, exited, created, ...
    health: str = ""  # "", starting, healthy, unhealthy


@dataclass(frozen=True)
class ServiceState:
    """One compose service as ``docker compose ps`` reports it."""

    name: str
    state: str  # running, exited, restarting, created, ...
    health: str = ""  # "", starting, healthy, unhealthy (empty: no healthcheck)


@dataclass(frozen=True)
class ExecResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


@dataclass(frozen=True)
class HelperMount:
    """A mount of a helper container: a Docker volume name or an absolute host directory."""

    source: str
    target: str
    read_only: bool = False


class Docker(ABC):
    @abstractmethod
    def info(self) -> DockerInfo:
        """Docker and Compose versions; raises :class:`DockerError` if either is unusable."""

    @abstractmethod
    def list_running_containers(self) -> list[ContainerInfo]:
        """Running containers, fully inspected."""

    @abstractmethod
    def inspect_container(self, name: str) -> ContainerInfo:
        """One container by name; raises :class:`DockerError` if it does not exist."""

    @abstractmethod
    def root_dir(self) -> str | None:
        """Docker's data directory (for the free-space check), if it can be determined."""

    @abstractmethod
    def image_exists(self, reference: str) -> bool: ...

    @abstractmethod
    def load_image(self, archive: Path) -> list[str]:
        """``docker load -i``; returns the loaded ``name:tag`` references."""

    @abstractmethod
    def remove_image(self, reference: str) -> None: ...

    @abstractmethod
    def pull_image(self, reference: str) -> None:
        """``docker pull``. Used only to fetch the image of the shared database container."""

    @abstractmethod
    def stop_container(self, name: str) -> None: ...

    @abstractmethod
    def start_container(self, name: str) -> None: ...

    @abstractmethod
    def rename_container(self, name: str, new_name: str) -> None: ...

    @abstractmethod
    def remove_container(self, name: str) -> None: ...

    @abstractmethod
    def compose_up(
        self,
        project: str,
        compose_file: Path,
        env_file: Path,
        *,
        force_recreate: bool = False,
        services: Sequence[str] | None = None,
    ) -> None:
        """``docker compose -p ... -f ... --env-file ... up -d``.

        With ``services`` only those are started, without their dependencies.
        """

    @abstractmethod
    def compose_stop(
        self,
        project: str,
        compose_file: Path,
        env_file: Path,
        services: Sequence[str] | None = None,
    ) -> None:
        """Stop the whole project, or only the named ``services``."""

    @abstractmethod
    def compose_down(
        self, project: str, compose_file: Path, env_file: Path, *, volumes: bool = False
    ) -> None:
        """Stop and remove the containers and networks of the project.

        With ``volumes`` the project's named Docker volumes are deleted too. Bind-mounted
        directories are never touched by Docker.
        """

    @abstractmethod
    def compose_ps(self, project: str, compose_file: Path, env_file: Path) -> str: ...

    @abstractmethod
    def compose_services(
        self, project: str, compose_file: Path, env_file: Path
    ) -> list[ServiceState]:
        """The state of every service container of the project (stopped ones included)."""

    @abstractmethod
    def service_usage(self, project: str) -> dict[str, str]:
        """``service -> "cpu%, memory"`` of the running service containers of the project."""

    @abstractmethod
    def compose_logs(
        self, project: str, compose_file: Path, env_file: Path, *, tail: int = 50
    ) -> str: ...

    @abstractmethod
    def compose_config(self, project: str, compose_file: Path, env_file: Path) -> dict[str, Any]:
        """``docker compose config --format json``: the normalised, substituted configuration."""

    @abstractmethod
    def volume_list(self, project: str) -> list[str]:
        """Names of the Docker volumes that belong to the compose ``project``."""

    @abstractmethod
    def run_helper(
        self,
        image: str,
        command: Sequence[str],
        *,
        mounts: Sequence[HelperMount] = (),
        stdin_from: Path | None = None,
        stdout_to: Path | None = None,
        timeout: float = 3600,
    ) -> ExecResult:
        """Run ``command`` once in a throw-away container of the (already loaded) ``image``.

        The container runs as root without network access and is removed afterwards. It is used
        only to read or write the contents of data volumes (``tar``, ``du``); a file is streamed
        through ``stdin_from`` / ``stdout_to`` so no archive is ever written by root.
        """

    @abstractmethod
    def exec(
        self,
        container: str,
        args: Sequence[str],
        *,
        stdin: bytes | None = None,
        stdout_to: Path | None = None,
        stdin_from: Path | None = None,
        timeout: float = 300,
    ) -> ExecResult:
        """``docker exec -i``. Secrets go through ``stdin`` / ``stdin_from``, never ``args``.

        ``stdout_to`` streams the output into a file (e.g. ``pg_dump``), ``stdin_from``
        streams a file in (e.g. ``pg_restore``).
        """
