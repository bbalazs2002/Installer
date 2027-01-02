"""The ``auth`` module: the central login service and what applications get from it.

The module owns a container (``<installer dir>/auth/``), keeps its database with the help of the
``database`` module (as a consumer, like any application) and gives every application that asks
for it a sign-in: a client of the service and five environment variables. The core reaches it
only through :class:`installer.modulecontract.Module`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from installer.channel import Decision, NeedsHuman, Question
from installer.envfile import update_env_file
from installer.modulecontract import (
    AppRequest,
    Module,
    ModuleContext,
    ModuleError,
    ModuleStatus,
    Provision,
)

from .config import (
    AUTH_NETWORK,
    CONTAINER,
    DEFAULT_API_PORT,
    DEFAULT_SUBNET,
    DEFAULT_UI_PORT,
    AuthSpec,
    AuthState,
    check_url,
    parse_auth_spec,
)
from .service import AuthService
from .theme import read_theme

FIREWALL_HINT = (
    "The service makes no outgoing connections of its own. As a precaution you can block them "
    "on this server too, for example with ufw: sudo ufw route deny from {subnet} to any "
    "(adjust it to your firewall)."
)


def _options(ctx: ModuleContext, name: str) -> Any:
    return getattr(ctx.options, name, None) if ctx.options is not None else None


class AuthModule(Module):
    # ------------------------------------------------------------------ lifecycle

    def register_install_options(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--public-url", help="the address people use, e.g. https://auth.example.com"
        )
        parser.add_argument(
            "--ui-port", type=int, default=DEFAULT_UI_PORT, help="localhost port of the pages"
        )
        parser.add_argument(
            "--api-port", type=int, default=DEFAULT_API_PORT, help="localhost port of the API"
        )
        parser.add_argument(
            "--subnet", default=DEFAULT_SUBNET, help="subnet of the service's network"
        )
        parser.add_argument("--admin-email", help="create the first administrator")
        parser.add_argument("--admin-name", help="the first administrator's name")

    def install(self, ctx: ModuleContext, options: argparse.Namespace) -> None:
        service = AuthService(ctx)
        existing = service.state()
        version = service.release_version()
        image = service.load_image(version)
        if existing is not None:
            state = self._take_over(ctx, service, existing, options, image, version)
            env = service.env()
        else:
            state, env = self._fresh(ctx, service, options, image, version)
        service.write_definition(state, env)
        service.up(recreate=True)
        service.wait_ready()
        lines = [
            f"The auth service is running ({state.public_url}).",
            f"Pages: http://127.0.0.1:{state.ui_port}   API: http://127.0.0.1:{state.api_port}",
            "Put a reverse proxy (Apache) with https in front of the pages port; the API port "
            "stays inside the server (applications reach it as http://auth:"
            f"{state.api_port}).",
            FIREWALL_HINT.format(subnet=state.subnet),
        ]
        lines += self._first_admin(ctx, service, options)
        ctx.channel.notify("\n".join(lines), title="Auth", scroll=True)

    def _fresh(
        self,
        ctx: ModuleContext,
        service: AuthService,
        options: argparse.Namespace,
        image: str,
        version: str,
    ) -> tuple[AuthState, dict[str, str]]:
        public = getattr(options, "public_url", None)
        if not public and ctx.ui is not None:
            public = ctx.ui.text(
                "The address people will use to sign in (https://...):", title="Auth"
            )
        if not public:
            raise NeedsHuman(
                Question(
                    Decision.ENV_VALUE,
                    "The auth service needs the public address people sign in at.",
                    hint="Pass --public-url https://auth.example.com",
                )
            )
        ui_port = int(getattr(options, "ui_port", None) or DEFAULT_UI_PORT)
        api_port = int(getattr(options, "api_port", None) or DEFAULT_API_PORT)
        if ui_port == api_port:
            raise ModuleError("The pages and the API need different ports.")
        in_use = ctx.port_in_use
        for port in (ui_port, api_port):
            if in_use is not None and in_use(port):
                raise ModuleError(f"The port {port} is already in use; choose another one.")
        state = AuthState(
            version=version,
            image=image,
            public_url=check_url(public, "The public address"),
            ui_port=ui_port,
            api_port=api_port,
            subnet=getattr(options, "subnet", None) or DEFAULT_SUBNET,
            database={},
            trusted_proxies=["127.0.0.1", "::1"],
        )
        state.trusted_proxies.append(state.gateway)
        record, url = service.create_database()
        state.database = record
        return state, service.service_env(state, url, service.new_key())

    def _take_over(
        self,
        ctx: ModuleContext,
        service: AuthService,
        state: AuthState,
        options: argparse.Namespace,
        image: str,
        version: str,
    ) -> AuthState:
        """A reinstall after a removal that kept the data: the database and the key are reused."""
        env = service.env()
        if not env.get("DATABASE_URL") or not env.get("TOTP_KEY"):
            raise ModuleError(
                f"{service.env_file} is incomplete, so the earlier installation cannot be taken "
                "over. Remove it with --purge (this deletes the accounts) and install again."
            )
        public = getattr(options, "public_url", None)
        if public:
            state.public_url = check_url(public, "The public address")
            env["PUBLIC_URL"] = state.public_url
        state.version = version
        state.image = image
        ctx.log.info("The earlier auth installation was taken over.")
        return state

    def _first_admin(
        self, ctx: ModuleContext, service: AuthService, options: argparse.Namespace
    ) -> list[str]:
        if service.admin("status").get("users"):
            return []
        email = getattr(options, "admin_email", None)
        name = getattr(options, "admin_name", None)
        if not email and ctx.ui is not None:
            email = ctx.ui.text("E-mail address of the first administrator:", title="Auth")
            name = name or ctx.ui.text("Their name:", title="Auth")
        if not email:
            return [
                "There is no user yet. Create the first administrator:",
                "  installer auth user add --email you@example.com --name 'Your Name' --admin",
            ]
        made = service.admin("user", "add", "--email", email, "--name", name or email, "--admin")
        return [
            f"The administrator {email} was created. The link to set the password and the "
            f"authenticator (valid for a few days, it works once):\n{made['link']}"
        ]

    def update(self, ctx: ModuleContext, previous: Any) -> None:
        service = AuthService(ctx)
        state = service.need_state()
        version = service.release_version()
        old_image = state.image
        image = service.load_image(version)
        made = service.dump(state, state.version, automatic=True)
        if made is None:
            raise ModuleError("The backup of the auth database failed; nothing was changed.")
        env = service.env()
        state.image = image
        state.version = version
        service.write_definition(state, env)
        try:
            service.up(recreate=True)
            service.wait_ready()
        except Exception:
            state.image = old_image
            state.version = str(previous)
            service.write_definition(state, env)
            service.up(recreate=True)
            raise
        ctx.log.info(f"The auth service is now {version}.")
        service.remove_old_images(image, old_image)

    def remove(self, ctx: ModuleContext, *, purge: bool, final_backup: Path | None) -> None:
        service = AuthService(ctx)
        state = service.state()
        if state is None:
            return
        if purge and final_backup is not None:
            final_backup.mkdir(parents=True, exist_ok=True)
            handle, request = service._database(state.database)  # noqa: SLF001
            handle.module.backup(request, state.version, final_backup, ctx.clock())
        if service.compose_file.exists():
            service.down()
        if purge:
            service.drop_database(state, keep_data=False)
            service.remove_files()
            ctx.docker.remove_image(state.image)

    def status(self, ctx: ModuleContext) -> ModuleStatus:
        service = AuthService(ctx)
        state = service.state()
        if state is None:
            return ModuleStatus(None, "Not set up.")
        running = service.running()
        details = [
            ("version", state.version),
            ("address", state.public_url),
            ("pages", f"127.0.0.1:{state.ui_port}"),
            ("api", f"127.0.0.1:{state.api_port}"),
        ]
        summary = f"{'running' if running else 'stopped'} ({state.public_url})"
        if running:
            try:
                data = service.admin("status")
                details += [
                    ("users", str(data.get("users"))),
                    ("locked accounts", str(data.get("locked"))),
                    ("clients", str(data.get("clients"))),
                    ("browser logins", str(data.get("deviceSessions"))),
                ]
                if data.get("suspiciousSessions"):
                    details.append(
                        (
                            "WARNING",
                            f"{data['suspiciousSessions']} browser login(s) without a login "
                            "event: they were not made by the service.",
                        )
                    )
            except ModuleError as exc:
                summary += f"; not answering: {exc}"
        return ModuleStatus(running, summary, tuple(details))

    def ready(self, ctx: ModuleContext) -> None:
        service = AuthService(ctx)
        if service.state() is None:
            raise ModuleError("The auth module is not set up. Run: installer modules install auth")
        try:
            service.wait_ready(READY_SECONDS_FOR_APPS)
        except ModuleError as exc:
            raise ModuleError(f"{exc} Start it with: installer auth start") from exc

    def impact_of_update(self, ctx: ModuleContext) -> list[str]:
        return [
            "Nobody can sign in for a few seconds; applications that are signed in keep working "
            "and ask the service again afterwards.",
            "The database of the service is backed up first.",
        ]

    def purge_warnings(self, ctx: ModuleContext) -> list[str]:
        return [
            "ALL ACCOUNTS, sessions and clients of the auth service are deleted, with its "
            "database. Applications that use it can no longer sign anybody in.",
        ]

    # ------------------------------------------------------------ command line, menu

    def register_cli(self, subparsers: Any) -> None:
        from .cli import register

        register(subparsers)

    def run_cli(self, ctx: ModuleContext, args: argparse.Namespace) -> int:
        from .cli import run

        return run(ctx, args)

    def menu(self, ctx: ModuleContext, ui: Any) -> None:
        from .flows import auth_menu

        auth_menu(ctx)

    # --------------------------------------------------------------- applications

    def parse_config(self, raw: Mapping[str, Any], app: str) -> AuthSpec:
        return parse_auth_spec(raw, app)

    def register_app_options(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--auth-public-url",
            metavar="URL",
            help="the public address of the application (its sign-in callback is built on it)",
        )

    def describe(self, config: Any, *, new: bool) -> list[str]:
        look = ["Set the look of its sign-in pages from the release"] if config.theme else []
        if new:
            return [
                "Register the application with the auth service (a client and its secret)",
                *look,
            ]
        return ["Check the application's client in the auth service", *look]

    def precheck(self, ctx: ModuleContext, config: AuthSpec) -> list[str]:
        service = AuthService(ctx)
        if service.state() is None:
            return ["The auth service is not set up (installer modules install auth)."]
        if not service.running():
            return ["The auth service is not running (installer auth start)."]
        return []

    def _app_url(self, request: AppRequest) -> str:
        ctx = request.ctx
        given = _options(ctx, "auth_public_url")
        known = (request.record or {}).get("appUrl")
        value = given or known
        if not value and ctx.ui is not None:
            value = ctx.ui.text(
                f"The public address of {request.app} (https://...), used for its sign-in:",
                title="Auth",
            )
        if not value:
            raise NeedsHuman(
                Question(
                    Decision.ENV_VALUE,
                    f"The auth client of {request.app} needs the application's public address.",
                    hint="Pass --auth-public-url https://app.example.com",
                )
            )
        return check_url(value, "The application's address")

    def provision(self, request: AppRequest) -> Provision:
        service = AuthService(request.ctx)
        state = service.need_state()
        spec: AuthSpec = request.config
        app_url = self._app_url(request)
        redirect = app_url + spec.callback_path
        made = service.admin(
            "client", "upsert", "--id", request.app,
            "--display", spec.description or request.app,
            "--redirect", redirect, "--access", spec.access,
            "--logout-redirect", app_url + spec.logout_path,
            "--source", f"managed:{request.app}", "--new-secret",
        )  # fmt: skip
        secret = made.get("secret")
        if not secret:
            raise ModuleError("The auth service did not issue a client secret.")
        brand_sha = self._apply_look(request, service, spec, app_url, None)
        request.ctx.log.redactor.register(secret)
        env = {
            spec.name("publicUrl"): state.public_url,
            spec.name("apiUrl"): f"http://auth:{state.api_port}",
            spec.name("clientId"): request.app,
            spec.name("clientSecret"): secret,
            spec.name("redirectUri"): redirect,
        }
        record = {
            "clientId": request.app,
            "appUrl": app_url,
            "redirectUri": redirect,
            "network": AUTH_NETWORK,
            "brandSha256": brand_sha,
        }
        return Provision(record=record, env=env)

    def apply_release(self, request: AppRequest) -> Provision | None:
        """The release is installed: register the client again (its secret stays) and give it the
        look the release carries. The release is the only source of the look: one without a
        ``theme`` leaves the pages default. Nothing is sent when nothing changed."""
        spec: AuthSpec = request.config
        service = AuthService(request.ctx)
        service.need_state()
        record = dict(request.record or {})
        app_url = record.get("appUrl")
        if not isinstance(app_url, str):
            raise ModuleError(f"The record of {request.app} has no address; reinstall it.")
        redirect = record.get("redirectUri") or app_url + spec.callback_path
        service.admin(
            "client", "upsert", "--id", request.app,
            "--display", spec.description or request.app,
            "--redirect", redirect, "--access", spec.access,
            "--logout-redirect", app_url + spec.logout_path,
            "--source", f"managed:{request.app}",
        )  # fmt: skip
        record["brandSha256"] = self._apply_look(
            request, service, spec, app_url, record.get("brandSha256")
        )
        return Provision(record=record)

    @staticmethod
    def _apply_look(
        request: AppRequest, service: AuthService, spec: AuthSpec, app_url: str, known: Any
    ) -> str:
        """Set the client's look from the release (``request.assets``) and the section; returns
        a fingerprint of what was set. Equal to ``known``: nothing is sent."""
        files: dict[str, str] | None = None
        if spec.theme:
            path = request.assets.get(spec.theme)
            if path is None:
                raise ModuleError(f"The release file {spec.theme} was not given to the module.")
            files = read_theme(path)
        meta = dict(spec.branding)
        # Where *Back to the application* leads: the application's own address unless told.
        homepage = str(meta.get("homepage") or "")
        meta["homepage"] = app_url + homepage if homepage.startswith("/") else homepage or app_url
        digest = hashlib.sha256(
            json.dumps([meta, files], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if digest == known:
            return digest
        work: dict[str, Any] = {"meta": meta}
        if files is not None:
            work["files"] = files
        service.admin("client", "brand-check", stdin=work)
        service.admin("client", "brand-reset", "--id", request.app)
        if files is not None or meta:
            work["replaceFiles"] = True
            service.admin("client", "brand-set", "--id", request.app, stdin=work)
        return digest

    def compose_env(self, record: Mapping[str, Any]) -> dict[str, str]:
        network = record.get("network")
        return {"AUTH_NETWORK": network} if isinstance(network, str) else {}

    def reconfigure(self, request: AppRequest, changes: Mapping[str, str]) -> Provision | None:
        spec: AuthSpec = request.config
        name = spec.name("redirectUri")
        if set(changes) != {name}:
            raise ModuleError(f"Only {name} can be changed here.")
        value = check_url(changes[name], name)
        service = AuthService(request.ctx)
        record = dict(request.record or {})
        # The address of the application moves with its callback: the sign-out address is built
        # on it as well (when the callback does not end as declared, the old one stays).
        moved: list[str] = []
        if value.endswith(spec.callback_path):
            app_url = value[: len(value) - len(spec.callback_path)] or value
            record["appUrl"] = app_url
            moved = ["--logout-redirect", app_url + spec.logout_path]
        service.admin(
            "client", "upsert", "--id", request.app,
            "--display", spec.description or request.app,
            "--redirect", value, "--access", spec.access, *moved,
            "--source", f"managed:{request.app}",
        )  # fmt: skip
        record["redirectUri"] = value
        return Provision(record=record, env={name: value})

    def rotatable_secrets(self, config: Any) -> list[tuple[str, str]]:
        return [("Auth client secret", "a new secret; the application must restart with it")]

    def rotate_secrets(self, request: AppRequest, env_path: Path) -> None:
        spec: AuthSpec = request.config
        made = AuthService(request.ctx).admin("client", "rotate", "--id", request.app)
        secret = made["secret"]
        request.ctx.log.redactor.register(secret)
        update_env_file(env_path, {spec.name("clientSecret"): secret})

    def deprovision(
        self, request: AppRequest, *, keep_data: bool, backups_dir: Path, version: str
    ) -> None:
        service = AuthService(request.ctx)
        # Data kept: the client stays, disabled, so installing the application again takes it
        # over; otherwise the client and its links are removed.
        service.admin("client", "disable" if keep_data else "remove", "--id", request.app)


READY_SECONDS_FOR_APPS = 60
MODULE = AuthModule()

__all__ = ["CONTAINER", "MODULE", "AuthModule"]
