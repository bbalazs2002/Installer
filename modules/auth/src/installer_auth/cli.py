"""``installer auth ...``: the maintainer's commands."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

from installer.channel import Decision, Question
from installer.errors import InstallerError
from installer.modulecontract import ModuleContext, ModuleError

from .config import DB_NAME, SETTINGS
from .service import AuthService
from .theme import read_theme

EMAIL = ["--email"]


def _is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


def register(subparsers: Any) -> None:
    status = subparsers.add_parser("status", help="state of the service (read-only)")
    status.add_argument("--json", action="store_true", help="machine-readable output")
    subparsers.add_parser("start", help="start the service")
    subparsers.add_parser("restart", help="restart the service")
    stop = subparsers.add_parser("stop", help="stop the service (nobody can sign in)")
    stop.add_argument("--confirm", metavar="STOP", help="the typed confirmation")
    subparsers.add_parser("backup", help="dump the auth database now")
    subparsers.add_parser("backups", help="list the dumps")
    restore = subparsers.add_parser("restore", help="restore the auth database from a dump")
    restore.add_argument("set", help="a dump's file name, or 'latest'")
    restore.add_argument("--confirm", metavar=DB_NAME, help="the typed confirmation")
    config = subparsers.add_parser("config", help="show or change the settings")
    config.add_argument("assignments", nargs="*", metavar="NAME=VALUE", help="settings to change")
    rotate = subparsers.add_parser(
        "rotate-key", help="change the key the authenticator secrets are encrypted with"
    )
    rotate.add_argument("--confirm", metavar="ROTATE", help="the typed confirmation")

    user = subparsers.add_parser("user", help="accounts").add_subparsers(
        dest="action", required=True, metavar="ACTION"
    )
    add = user.add_parser("add", help="create an account and print the invite link")
    add.add_argument("--email", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--admin", action="store_true", help="an administrator of the service")
    add.add_argument(
        "--app",
        metavar="CLIENT",
        help="the application the person registers for (the setup page wears its look)",
    )
    user.add_parser("list", help="list the accounts")
    for name, text in (
        ("show", "details of an account"),
        ("disable", "forbid an account to sign in"),
        ("enable", "allow a disabled account again"),
        ("unlock", "unlock an account locked by failed logins"),
        ("delete", "delete an account"),
    ):
        item = user.add_parser(name, help=text)
        item.add_argument("email")
    reset = user.add_parser("reset", help="a new link to set the password and/or the authenticator")
    reset.add_argument("email")
    reset.add_argument("--password", action="store_true", help="only the password")
    reset.add_argument("--totp", action="store_true", help="only the authenticator")
    reset.add_argument("--app", metavar="CLIENT", help="the application whose look the page wears")

    access = subparsers.add_parser(
        "access", help="who may use a client with access 'listed'"
    ).add_subparsers(dest="action", required=True, metavar="ACTION")
    for name in ("grant", "revoke"):
        item = access.add_parser(name, help=f"{name} access")
        item.add_argument("client")
        item.add_argument("email")

    client = subparsers.add_parser(
        "client", help="applications that sign people in"
    ).add_subparsers(dest="action", required=True, metavar="ACTION")
    cadd = client.add_parser("add", help="register a client that is not an installed application")
    cadd.add_argument("id")
    cadd.add_argument("--display", required=True, help="the name people see")
    cadd.add_argument(
        "--redirect", action="append", required=True, help="a callback address (repeatable)"
    )
    cadd.add_argument("--access", choices=("all", "listed"), default="all")
    cadd.add_argument(
        "--logout-redirect",
        action="append",
        default=[],
        metavar="ADDRESS",
        help="where the application may send people after a sign-out (repeatable)",
    )
    _secret_options(cadd)
    client.add_parser("list", help="list the clients")
    for name, text in (
        ("show", "details of a client"),
        ("remove", "delete a client and its links"),
    ):
        item = client.add_parser(name, help=text)
        item.add_argument("id")
    clogout = client.add_parser(
        "logout-redirect",
        help="set the addresses an application may send people to after a sign-out",
    )
    clogout.add_argument("id")
    clogout.add_argument("addresses", nargs="*", metavar="ADDRESS", help="none removes them all")
    cbrand = client.add_parser(
        "brand", help="the look of an application's sign-in and registration pages"
    )
    cbrand.add_argument("id")
    cbrand.add_argument(
        "--dir",
        metavar="FOLDER",
        help="a folder with style.css and the files it uses (replaces all)",
    )
    cbrand.add_argument(
        "--logo", metavar="FILE", help="the logo: a file of the folder, e.g. logo.svg"
    )
    cbrand.add_argument(
        "--base", choices=("default", "none"), help="none: the style sheet replaces the default one"
    )
    cbrand.add_argument("--tagline-en", metavar="TEXT")
    cbrand.add_argument("--tagline-hu", metavar="TEXT")
    cbrand.add_argument("--default-language", choices=("en", "hu"))
    cbrand.add_argument("--homepage", metavar="ADDRESS", help="where the registration leads to")
    cbrand.add_argument("--show", action="store_true", help="show what is set")
    cbrand.add_argument("--check", action="store_true", help="only check, store nothing")
    cbrand.add_argument("--reset", action="store_true", help="remove the look (the default one)")
    crot = client.add_parser("rotate", help="a new secret for a client")
    crot.add_argument("id")
    _secret_options(crot)


def _secret_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--secret-file",
        metavar="PATH",
        help="write the secret into this file (mode 600) instead of printing it",
    )
    parser.add_argument("--secret-owner", metavar="USER", help="the owner of the file (needs root)")


def _need(ctx: ModuleContext, expected: str, prompt: str) -> None:
    """A typed confirmation: asked from a person, passed as ``--confirm`` by a script."""
    question = Question(
        Decision.CONFIRM_PLAN,
        f"{prompt}\n\nType {expected} to continue.",
        expected=expected,
        hint=f"Pass --confirm {expected}.",
    )
    if not ctx.channel.ask(question):
        raise InstallerError("Cancelled.")


def write_secret(path: Path, secret: str, owner: str | None) -> str | None:
    """Write ``secret`` to ``path`` (mode 600). Returns a problem to report, or ``None``."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(secret + "\n")
    if owner is None:
        return None
    if _is_root():
        import shutil

        shutil.chown(path, user=owner)
        return None
    return (
        f"The secret is in {path} (mode 600), but its owner could not be set to {owner}: the "
        "Installer does not run as root. Ask a user with root rights to run:\n"
        f"  sudo chown {owner} {path} && sudo chmod 600 {path}"
    )


def _deliver(args: argparse.Namespace, made: dict[str, Any]) -> int:
    secret = made["secret"]
    if not args.secret_file:
        print(f"Client: {made['id']}\nSecret: {secret}\n(shown once; it is not stored)")
        return 0
    problem = write_secret(Path(args.secret_file), secret, args.secret_owner)
    print(f"Client: {made['id']}\nThe secret was written to {args.secret_file}.")
    if problem:
        raise ModuleError(problem)
    return 0


def _link(made: dict[str, Any], what: str) -> None:
    print(f"{what}\n{made['link']}\nThe link works once and expires at {made['expiresAt']}.")


def run(ctx: ModuleContext, args: argparse.Namespace) -> int:
    service = AuthService(ctx)
    command = args.module_command
    action: str = getattr(args, "action", "")
    if command == "status":
        return _status(ctx, service, args)
    if command in {"start", "restart"}:
        state = service.need_state()
        service.write_definition(state, service.env())
        service.up(recreate=command == "restart")
        service.wait_ready()
        print(f"Done: {command}.")
    elif command == "stop":
        _need(ctx, "STOP", "Nobody can sign in while the auth service is stopped.")
        service.need_state()
        service.stop()
        print("The auth service is stopped.")
    elif command == "backup":
        state = service.need_state()
        made = service.dump(state, state.version)
        if made is None:
            raise ModuleError("The dump failed.")
        print(f"Dump written: {made}")
    elif command == "backups":
        for path in service.dumps():
            print(path.name)
    elif command == "restore":
        _restore(ctx, service, args)
    elif command == "config":
        _config(service, args.assignments)
    elif command == "rotate-key":
        _need(ctx, "ROTATE", "The key of the authenticator secrets is replaced.")
        _rotate_key(service)
    elif command == "user":
        _user(service, action, args)
    elif command == "access":
        service.admin("access", action, "--client", args.client, "--email", args.email)
        print(f"Done: access {action}.")
    elif command == "client":
        _client(service, action, args)
    else:  # pragma: no cover - argparse refuses unknown commands
        raise ModuleError(f"Unknown command: {command}")
    return 0


def _status(ctx: ModuleContext, service: AuthService, args: argparse.Namespace) -> int:
    from . import MODULE

    status = MODULE.status(ctx)
    if args.json:
        print(
            json.dumps(
                {
                    "running": status.running,
                    "summary": status.summary,
                    "details": dict(status.details),
                },
                indent=2,
            )
        )
    else:
        print(status.summary)
        for key, value in status.details:
            print(f"  {key}: {value}")
    return 0


def _user(service: AuthService, action: str, args: argparse.Namespace) -> None:
    if action == "add":
        made = service.admin(
            "user",
            "add",
            "--email",
            args.email,
            "--name",
            args.name,
            *(["--admin"] if args.admin else []),
            *(["--app", args.app] if args.app else []),
        )
        _link(
            made,
            f"The account {made['user']['email']} was created. The person sets up the password and the authenticator here:",
        )
    elif action == "list":
        for u in service.admin("user", "list")["users"]:
            flags = [
                f
                for f, on in (
                    ("admin", u["admin"]),
                    ("disabled", u["disabled"]),
                    ("LOCKED", u["locked"]),
                    ("not set up", not u["ready"]),
                )
                if on
            ]
            print(f"{u['email']}  {u['name']}" + (f"  [{', '.join(flags)}]" if flags else ""))
    elif action == "show":
        print(
            json.dumps(
                service.admin("user", "show", "--email", args.email)["user"],
                indent=2,
                ensure_ascii=False,
            )
        )
    elif action == "reset":
        extra = [f for f, on in (("--password", args.password), ("--totp", args.totp)) if on]
        if args.app:
            extra += ["--app", args.app]
        _link(
            service.admin("user", "reset", "--email", args.email, *extra),
            "All browser logins of the account ended. The new link:",
        )
    else:
        service.admin("user", action, "--email", args.email)
        print(f"Done: user {action}.")


def _client(service: AuthService, action: str, args: argparse.Namespace) -> None:
    if action == "add":
        redirects = [x for r in args.redirect for x in ("--redirect", r)]
        redirects += [x for r in args.logout_redirect for x in ("--logout-redirect", r)]
        made = service.admin(
            "client",
            "add",
            "--id",
            args.id,
            "--display",
            args.display,
            "--access",
            args.access,
            *redirects,
        )
        _deliver(args, made)
    elif action == "logout-redirect":
        addresses = [x for a in args.addresses for x in ("--logout-redirect", a)]
        service.admin("client", "logout-set", "--id", args.id, *addresses)
        print(f"The sign-out addresses of {args.id}: {', '.join(args.addresses) or '(none)'}")
    elif action == "brand":
        _brand(service, args)
    elif action == "rotate":
        _deliver(args, service.admin("client", "rotate", "--id", args.id))
    elif action == "list":
        for c in service.admin("client", "list")["clients"]:
            flag = " [disabled]" if c["disabled"] else ""
            print(f"{c['id']}  {c['display']}  access={c['access']}  {c['source']}{flag}")
    elif action == "show":
        print(
            json.dumps(
                service.admin("client", "show", "--id", args.id)["client"],
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        service.admin("client", "remove", "--id", args.id)
        print(f"The client {args.id} and its links were removed.")


def _brand(service: AuthService, args: argparse.Namespace) -> None:
    """``installer auth client brand``: show, check, set or reset a look."""
    if args.reset:
        service.admin("client", "brand-reset", "--id", args.id)
        print(f"The look of {args.id} was removed; its pages are the default ones again.")
        return
    meta: dict[str, Any] = {}
    if args.logo:
        meta["logo"] = args.logo
    if args.base:
        meta["base"] = args.base
    tagline = {
        lang: text for lang, text in (("en", args.tagline_en), ("hu", args.tagline_hu)) if text
    }
    if tagline:
        meta["tagline"] = tagline
    if args.default_language:
        meta["defaultLanguage"] = args.default_language
    if args.homepage:
        meta["homepage"] = args.homepage
    if args.show or not (args.dir or meta):
        print(
            json.dumps(
                service.admin("client", "brand-show", "--id", args.id)["brand"],
                indent=2,
                ensure_ascii=False,
            )
        )
        return
    work: dict[str, Any] = {"meta": meta}
    if args.dir:
        work["files"] = read_theme(Path(args.dir))
        work["replaceFiles"] = True
    if args.check:
        checked = service.admin("client", "brand-check", stdin=work)
        print(f"Fine: {checked['files']} file(s), {checked['bytes']} bytes. Nothing was stored.")
        return
    made = service.admin("client", "brand-set", "--id", args.id, stdin=work)["brand"]
    print(
        f"The look of {args.id} is set (version {made['version']}, {len(made['files'])} file(s))."
    )


def _config(service: AuthService, assignments: list[str]) -> None:
    state = service.need_state()
    env = service.env()
    if not assignments:
        print(f"Address: {state.public_url}  (pages {state.ui_port}, api {state.api_port})")
        for name, meaning in SETTINGS.items():
            print(f"  {name} = {env.get(name, '(default)')}   {meaning}")
        return
    changes: dict[str, str] = {}
    for item in assignments:
        name, sep, value = item.partition("=")
        if not sep or name not in SETTINGS:
            raise ModuleError(f"{item!r} is not NAME=VALUE with a name from: {', '.join(SETTINGS)}")
        if name == "PUBLIC_URL":
            from .config import check_url

            value = check_url(value, "PUBLIC_URL")
        elif name not in {"TRUSTED_PROXIES", "TOTP_ISSUER"} and not re.fullmatch(
            r"[1-9]\d{0,5}", value
        ):
            raise ModuleError(f"{name} must be a whole number of at least 1.")
        changes[name] = value
    if "PUBLIC_URL" in changes:
        state.public_url = changes["PUBLIC_URL"]
    if "TRUSTED_PROXIES" in changes:
        state.trusted_proxies = [
            p.strip() for p in changes["TRUSTED_PROXIES"].split(",") if p.strip()
        ]
    env.update(changes)
    service.write_definition(state, env)
    service.up(recreate=True)
    service.wait_ready()
    print("Saved; the service restarted.")


def _rotate_key(service: AuthService) -> None:
    state = service.need_state()
    env = service.env()
    old = env["TOTP_KEY"]
    env["TOTP_KEY_PREVIOUS"] = old
    env["TOTP_KEY"] = service.new_key()
    service.write_definition(state, env)
    service.up(recreate=True)
    service.wait_ready()
    done = service.admin("rotate-key")
    del env["TOTP_KEY_PREVIOUS"]
    service.write_definition(state, env)
    service.up(recreate=True)
    service.wait_ready()
    print(f"The key was changed; {done['updated']} of {done['total']} secrets were re-encrypted.")


def _restore(ctx: ModuleContext, service: AuthService, args: argparse.Namespace) -> None:
    state = service.need_state()
    dumps = service.dumps()
    if args.set == "latest":
        chosen = dumps[-1] if dumps else None
    else:
        chosen = next((p for p in dumps if p.name == args.set), None)
    if chosen is None:
        raise ModuleError(f"No such dump ({args.set}). List them with: installer auth backups")
    _need(ctx, DB_NAME, "The auth database is replaced with the dump; newer changes are lost.")
    service.restore_dump(state, chosen, service.stop)
    service.up()
    service.wait_ready()
    print(f"Restored from {chosen.name}.")
