"""The auth service as the module runs it: files, container, admin commands, the database."""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from installer.envfile import generate_secret, read_env, update_env_file
from installer.fsutil import atomic_write_text
from installer.modulecontract import (
    AppRequest,
    DependencyHandle,
    ModuleContext,
    ModuleError,
)

from .config import (
    AUTH_NETWORK,
    BACKUPS_KEEP,
    CONTAINER,
    DATABASE_SECTION,
    DB_NAME,
    DB_USER,
    PROJECT,
    AuthState,
)

READY_SECONDS = 60
KEY_BYTES = 32


def render_compose(state: AuthState) -> str:
    """The compose file of the service (the installer's own file; it is written again at every
    install and update)."""
    db_network = state.database.get("network", "")
    return f"""# Written by the installer (module auth). Do not edit: it is replaced at every update.
name: {PROJECT}
services:
  auth:
    image: {state.image}
    container_name: {CONTAINER}
    restart: unless-stopped
    env_file:
      - service.env
    read_only: true
    tmpfs:
      - /tmp
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    mem_limit: 256m
    pids_limit: 128
    ports:
      - "127.0.0.1:{state.ui_port}:{state.ui_port}"
      - "127.0.0.1:{state.api_port}:{state.api_port}"
    networks:
      auth:
        aliases:
          - auth
      db: {{}}
    healthcheck:
      test: ["CMD", "node", "-e", "fetch('http://127.0.0.1:{state.api_port}/healthz').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
      interval: 15s
      timeout: 5s
      retries: 3
      start_period: 15s
networks:
  auth:
    name: {AUTH_NETWORK}
    ipam:
      config:
        - subnet: {state.subnet}
  db:
    name: {db_network}
    external: true
"""


class AuthService:
    """Everything that touches the files and the container of one installation."""

    def __init__(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self.directory = ctx.module_dir

    # ------------------------------------------------------------------------------ files

    @property
    def state_file(self) -> Path:
        return self.directory / "auth.json"

    @property
    def compose_file(self) -> Path:
        return self.directory / "docker-compose.yml"

    @property
    def env_file(self) -> Path:
        return self.directory / "service.env"

    @property
    def backups_dir(self) -> Path:
        return self.directory / "backups"

    def state(self) -> AuthState | None:
        return AuthState.load(self.state_file)

    def need_state(self) -> AuthState:
        state = self.state()
        if state is None:
            raise ModuleError("The auth module is not set up. Run: installer modules install auth")
        return state

    def env(self) -> dict[str, str]:
        return read_env(self.env_file) if self.env_file.exists() else {}

    def release_version(self) -> str:
        path = self.ctx.release_dir / "module.json"
        try:
            return str(json.loads(path.read_text(encoding="utf-8"))["version"])
        except (OSError, ValueError, KeyError) as exc:
            raise ModuleError(f"Cannot read the version of the release from {path}.") from exc

    def write_definition(self, state: AuthState, env: dict[str, str]) -> None:
        """The compose file, ``service.env`` (mode 600) and ``auth.json``."""
        self.directory.mkdir(parents=True, exist_ok=True)
        state.path = self.state_file
        atomic_write_text(self.compose_file, render_compose(state), 0o640)
        text = "".join(f"{key}={value}\n" for key, value in env.items())
        atomic_write_text(self.env_file, text, 0o600)
        state.save()

    def service_env(self, state: AuthState, database_url: str, key: str) -> dict[str, str]:
        """The variables of the container: what ``service.env`` holds."""
        values = {
            "PUBLIC_URL": state.public_url,
            "DATABASE_URL": database_url,
            "TOTP_KEY": key,
            "UI_PORT": str(state.ui_port),
            "API_PORT": str(state.api_port),
            "LISTEN_HOST": "0.0.0.0",  # inside the container; the published ports are local
            "TRUSTED_PROXIES": ",".join(state.trusted_proxies),
        }
        return values

    def update_env(self, set_values: dict[str, str], remove: tuple[str, ...] = ()) -> None:
        update_env_file(self.env_file, set_values, remove)

    # ---------------------------------------------------------------------------- container

    def load_image(self, version: str) -> str:
        archive = self.ctx.release_dir / "auth-image.tar.gz"
        if not archive.is_file():
            raise ModuleError(f"The release has no image file ({archive}).")
        wanted = f"installer-auth:{version}"
        loaded = self.ctx.docker.load_image(archive)
        if wanted not in loaded:
            raise ModuleError(
                f"The image file does not hold {wanted} (it holds: {', '.join(loaded) or 'nothing'})."
            )
        return wanted

    def up(self, *, recreate: bool = False) -> None:
        self.ctx.docker.compose_up(
            PROJECT, self.compose_file, self.env_file, force_recreate=recreate
        )

    def stop(self) -> None:
        self.ctx.docker.compose_stop(PROJECT, self.compose_file, self.env_file)

    def down(self) -> None:
        self.ctx.docker.compose_down(PROJECT, self.compose_file, self.env_file)

    def running(self) -> bool:
        try:
            return self.ctx.docker.inspect_container(CONTAINER).state == "running"
        except Exception:  # noqa: BLE001 - not there means not running
            return False

    def admin(self, *args: str, stdin: dict[str, Any] | None = None) -> dict[str, Any]:
        """``docker exec installer-auth node bin/admin.js ...``: the JSON it prints.

        ``stdin`` is sent as JSON on the standard input (files of a look travel this way, never
        as arguments).
        """
        command = ["node", "bin/admin.js", *args]
        payload = None
        if stdin is not None:
            command.append("--stdin")
            payload = json.dumps(stdin).encode("utf-8")
        result = self.ctx.docker.exec(CONTAINER, command, stdin=payload, timeout=120)
        lines = [ln for ln in result.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
        try:
            data = json.loads(lines[-1]) if lines else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            tail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
            raise ModuleError(
                "The auth service did not answer the command"
                + (f": {' '.join(tail)}" if tail else ". Is it running? installer auth status")
            )
        if not data.get("ok"):
            raise ModuleError(str(data.get("error") or "The auth service refused the command."))
        return data

    def wait_ready(self, seconds: int = READY_SECONDS) -> None:
        ctx = self.ctx
        deadline = ctx.monotonic() + seconds
        last = ""
        while True:
            try:
                self.admin("status")
                return
            except ModuleError as exc:
                last = str(exc)
            if ctx.monotonic() >= deadline:
                raise ModuleError(
                    f"The auth service did not become ready in {seconds} s ({last}). "
                    "Look at the log: docker logs installer-auth"
                )
            ctx.sleep(1)

    # ---------------------------------------------------------------------------- database

    def _database(self, record: dict[str, Any] | None) -> tuple[DependencyHandle, AppRequest]:
        handle = self.ctx.dependency("database")
        headless = dataclasses.replace(
            handle.context,
            ui=None,
            options=argparse.Namespace(
                database_container=None, database_name=DB_NAME, database_user=DB_USER
            ),
        )
        handle = dataclasses.replace(handle, context=headless)
        return handle, handle.request("auth", DATABASE_SECTION, record)

    def create_database(self) -> tuple[dict[str, Any], str]:
        """The database and role of the service: ``(record, DATABASE_URL)``."""
        handle, request = self._database(None)
        made = handle.module.provision(request)
        url = made.env.get(DATABASE_SECTION["urlEnv"])
        if not url:
            raise ModuleError("The database module did not return a connection address.")
        self.ctx.log.redactor.register(url)
        return made.record, url

    def dump(self, state: AuthState, version: str, *, automatic: bool = False) -> Path | None:
        """A dump of the service's database. ``automatic`` (before an update): the dump is
        marked, and only the newest :data:`BACKUPS_KEEP` automatic ones stay. Dumps a person
        asked for are never marked, so they are never deleted this way."""
        handle, request = self._database(state.database)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        made = handle.module.backup(request, version, self.backups_dir, self.ctx.clock())
        if made is None or not automatic:
            return made
        try:  # installers before 1.2.1 lack these: the dump then stays as it is
            from installer.backup import mark_automatic, prune_automatic
        except ImportError:
            return made
        made = mark_automatic(made, self.ctx.log)
        prune_automatic(
            self.backups_dir, BACKUPS_KEEP, self.ctx.log, handle.module.dump_series(state.database)
        )
        return made

    def remove_old_images(self, current: str, *also: str) -> None:
        """Delete the images of the earlier releases (best effort: one that is still in use, or
        already gone, is only logged). ``current`` is never touched."""
        versions: set[str] = set()
        releases = self.ctx.module_dir / "releases"
        if releases.is_dir():
            versions.update(p.name for p in releases.iterdir() if p.is_dir())
        images = {f"installer-auth:{v}" for v in versions} | set(also)
        for image in sorted(images - {current}):
            try:
                if self.ctx.docker.image_exists(image):
                    self.ctx.docker.remove_image(image)
                    self.ctx.log.info(f"The old image {image} was removed.")
            except Exception as exc:  # noqa: BLE001 - cleaning up must never fail an update
                self.ctx.log.warning(f"The old image {image} could not be removed: {exc}")

    def restore_dump(self, state: AuthState, path: Path, prepare: Any) -> None:
        handle, request = self._database(state.database)
        handle.module.restore(request, path, prepare)

    def drop_database(self, state: AuthState, *, keep_data: bool) -> None:
        handle, request = self._database(state.database)
        handle.module.deprovision(
            request, keep_data=keep_data, backups_dir=self.backups_dir, version=state.version
        )

    def dumps(self) -> list[Path]:
        if not self.backups_dir.is_dir():
            return []
        return sorted(p for p in self.backups_dir.iterdir() if p.suffix == ".dump")

    # ------------------------------------------------------------------------------ the key

    @staticmethod
    def new_key() -> str:
        return generate_secret(KEY_BYTES)

    def remove_files(self) -> None:
        for path in (self.compose_file, self.env_file, self.state_file):
            path.unlink(missing_ok=True)
        shutil.rmtree(self.backups_dir, ignore_errors=True)

    def stamp(self) -> str:
        now: datetime = self.ctx.clock()
        return now.strftime("%Y%m%dT%H%M%SZ")
