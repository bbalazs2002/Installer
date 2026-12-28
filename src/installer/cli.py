"""Command-line entry point: the interactive menu plus ``status``, ``plan`` and ``updates``.

Exit codes: 0 success, 1 failure, 2 cancelled by the user, 3 a prerequisite is missing.
Nothing but the menu ever changes anything on the server.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from . import __version__
from .app import Context, run_menu
from .channel import Decision, HeadlessChannel, NeedsHuman, Policy
from .commands.backups import (
    find_set,
    run_backup,
    run_cleanup,
    run_list,
    run_old,
    run_restore,
    select_parts,
)
from .commands.database import (
    run_db_control,
    run_db_setup,
    run_db_status,
    run_db_viewer_password,
)
from .commands.env import run_env_list, run_env_set, run_restart
from .commands.install import run_install
from .commands.plan import run_plan
from .commands.rollback import run_rollback
from .commands.selfupdate import apply_self_update, check_self_update
from .commands.services import ACTIONS as SERVICE_ACTIONS
from .commands.services import run_service, run_service_rows
from .commands.status import run_status
from .commands.update import exit_code as update_exit_code
from .commands.update import find_record, run_update, run_update_all
from .commands.updates import run_updates
from .docker import Docker
from .docker_cli import SubprocessDocker
from .envconfig import ProvidedEnvConfigurator, StrictEnvConfigurator
from .errors import (
    EXIT_ERROR,
    EXIT_MISSING_PREREQUISITE,
    EXIT_NEEDS_HUMAN,
    EXIT_OK,
    EXIT_USER_ABORT,
    InstallerError,
    PrerequisiteError,
    UserAbort,
)
from .flows_misc import pending_updates
from .github import GitHub
from .github_http import HttpGitHub
from .health import HealthChecker, http_health
from .identity import LEGACY_PYZ_NAME, program_name
from .logging_ import Logger, Redactor
from .paths import Paths, default_paths
from .postgres_headless import DatabaseChoices, HeadlessPostgresOps
from .selfupdate import migrate_legacy_name, running_pyz
from .tokenstore import TokenStore
from .ui.base import Ui, UiBack
from .ui.batch import BatchUi
from .ui.whiptail import WhiptailUi
from .versions import Version, VersionError


def build_parser() -> argparse.ArgumentParser:
    # The name comes from the file being run, see installer.identity: installers of the 0.1.x
    # generation test a downloaded update by requiring "telepito <version>" from it.
    name = program_name(running_pyz())
    parser = argparse.ArgumentParser(
        prog=name,
        description="Installer for GitHub releases (Docker). Without arguments the menu starts.",
    )
    parser.add_argument("--version", action="version", version=f"{name} {__version__}")
    parser.add_argument(
        "--state-dir", help="the installer's directory (default: the directory of installer.pyz)"
    )
    parser.add_argument("--token-file", help="the GitHub token file")
    sub = parser.add_subparsers(dest="command", metavar="command")

    status = sub.add_parser("status", help="the state of the installed applications (read-only)")
    status.add_argument("--json", action="store_true", help="machine-readable output")

    plan = sub.add_parser("plan", help="print the plan; changes nothing")
    plan.add_argument("repo", help="owner/repo")
    plan.add_argument("version", help="the release version, e.g. 0.2.0")
    plan.add_argument("target", help="the target directory")

    sub.add_parser("updates", help="list the available updates")

    backup = sub.add_parser(
        "backup", help="back up the database and data volumes of an application"
    )
    backup.add_argument("app", help="the application name")
    stop = backup.add_mutually_exclusive_group()
    stop.add_argument(
        "--stop-app", action="store_true", help="stop it while the volumes are copied"
    )
    stop.add_argument("--live", action="store_true", help="copy the volumes while it runs")
    backup.add_argument("--json", action="store_true", help="machine-readable output")

    backups = sub.add_parser("backups", help="list the backup sets of an application (read-only)")
    backups.add_argument("app", help="the application name")
    backups.add_argument("--json", action="store_true", help="machine-readable output")

    restore = sub.add_parser("restore", help="restore a backup set (overwrites the current data)")
    restore.add_argument("app", help="the application name")
    restore.add_argument(
        "set", help="'latest', a time stamp such as 20261119T120000Z, or <time>|<version>"
    )
    restore.add_argument("--db", action="store_true", help="restore the database dump")
    restore.add_argument(
        "--volume",
        action="append",
        default=[],
        metavar="NAME",
        help="restore this volume (repeatable)",
    )
    restore.add_argument(
        "--confirm-database", metavar="NAME", help="the database name, typed as confirmation"
    )
    restore.add_argument(
        "--confirm-app", metavar="NAME", help="the application name, typed as confirmation"
    )
    restore.add_argument("--json", action="store_true", help="machine-readable output")

    install = sub.add_parser(
        "install",
        help="install a release into a new directory unattended; exits 4 if a person is needed",
    )
    install.add_argument("repo", help="owner/repo")
    install.add_argument("version", help="the release version, or 'latest'")
    install.add_argument("target", help="the new installation directory (must exist)")
    install.add_argument(
        "--env-file", metavar="FILE", help="values for the application's variables"
    )
    install.add_argument("--port", type=int, help="the port (default: the release's default)")
    install.add_argument("--db-container", metavar="NAME", help="the Postgres container to use")
    install.add_argument("--db-name", metavar="NAME", help="the database name")
    install.add_argument("--db-user", metavar="NAME", help="the database user")

    update = sub.add_parser(
        "update",
        help="update applications unattended; skips (exit 4) whatever needs a person",
    )
    update.add_argument("app", nargs="?", help="the application name (or use --all)")
    update.add_argument("--all", action="store_true", help="every installed application")
    update.add_argument(
        "--to", metavar="VERSION", help="a specific newer version (default: newest)"
    )
    update.add_argument("--json", action="store_true", help="machine-readable output")

    rollback = sub.add_parser("rollback", help="go back to an earlier release")
    rollback.add_argument("app", help="the application name")
    rollback.add_argument("version", help="the version to go back to")
    rollback.add_argument("--confirm", metavar="WORD", help="the confirmation word (DOWNGRADE)")

    selfupdate = sub.add_parser("self-update", help="update installer.pyz itself")
    selfupdate.add_argument("--check", action="store_true", help="only report, change nothing")
    selfupdate.add_argument("--json", action="store_true", help="machine-readable output")

    env = sub.add_parser("env", help="the settings of an application")
    env_sub = env.add_subparsers(dest="env_command", metavar="action", required=True)
    env_list = env_sub.add_parser("list", help="list the variables (secrets are masked)")
    env_list.add_argument("app", help="the application name")
    env_list.add_argument("--json", action="store_true", help="machine-readable output")
    env_set = env_sub.add_parser("set", help="set one variable; the value is read from stdin")
    env_set.add_argument("app", help="the application name")
    env_set.add_argument("name", help="the variable")
    env_set.add_argument(
        "--stdin", action="store_true", required=True, help="read the value from stdin"
    )
    env_set.add_argument(
        "--restart", action="store_true", help="restart the application afterwards"
    )

    service = sub.add_parser(
        "service", help="stop, start or restart one optional service of an application"
    )
    service.add_argument("app", help="the application name")
    service.add_argument("service", help="the compose service")
    service.add_argument("action", choices=SERVICE_ACTIONS)
    service.add_argument("--json", action="store_true", help="machine-readable output (status)")

    db = sub.add_parser("db", help="the shared database container")
    db_sub = db.add_subparsers(dest="db_command", metavar="action", required=True)
    db_status = db_sub.add_parser("status", help="state of the container (read-only)")
    db_status.add_argument("--json", action="store_true", help="machine-readable output")
    db_setup = db_sub.add_parser(
        "setup", help="take over or create the container, publish it on localhost"
    )
    db_setup.add_argument("--port", type=int, help="the localhost port (default: first free)")
    db_setup.add_argument("--image", help="image for a new container (when none runs)")
    db_setup.add_argument("--pull-image", action="store_true", help="download the image if needed")
    db_setup.add_argument("--container", help="which Postgres container to take over")
    db_setup.add_argument("--confirm", metavar="RECREATE", help="the typed confirmation")
    for name in ("start", "restart", "stop"):
        item = db_sub.add_parser(name, help=f"{name} the database container")
        if name == "stop":
            item.add_argument("--confirm", metavar="STOP", help="the typed confirmation")
    db_pw = db_sub.add_parser("viewer-password", help="print the outside login's password")
    db_pw.add_argument("--rotate", action="store_true", help="generate a new one first")

    cleanup = sub.add_parser(
        "cleanup", help="list (or with --delete remove) backups older than a year"
    )
    cleanup.add_argument("app", help="the application name")
    cleanup.add_argument(
        "--delete", action="store_true", help="delete them (the newest of each series stays)"
    )
    return parser


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return EXIT_ERROR


def main(
    argv: Sequence[str] | None = None,
    *,
    ui: Ui | None = None,
    docker: Docker | None = None,
    github_factory: Callable[[str], GitHub] = HttpGitHub,
    health: HealthChecker = http_health,
    paths: Paths | None = None,
) -> int:
    """Run the installer. The keyword arguments exist for tests; production passes none."""
    args = build_parser().parse_args(argv)
    for stream in (
        sys.stdout,
        sys.stderr,
    ):  # never crash on a terminal that cannot show a character
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print(
            "Do not run the installer as root. Use your own user; if root is needed for "
            "something, the installer prints the exact command.",
            file=sys.stderr,
        )
        return EXIT_MISSING_PREREQUISITE

    try:
        paths = paths or default_paths(args.state_dir, args.token_file)
    except PrerequisiteError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_MISSING_PREREQUISITE
    redactor = Redactor()
    log = Logger(paths.logs_dir, redactor)
    try:
        interactive = args.command is None
        if interactive and ui is None:
            ui = _terminal_ui()
        channel = None if interactive else HeadlessChannel(_policy(args))
        ctx = Context(
            paths=paths,
            channel=channel,
            ui=ui or BatchUi(),
            log=log,
            docker=docker or SubprocessDocker(redactor=redactor),
            tokens=TokenStore(paths.token_file, paths.legacy_token_file),
            github_factory=github_factory,
            health=health,
        )
        if interactive:
            _require_state_dir(paths)
            _migrate_legacy_pyz(ctx)
            return run_menu(ctx, updates_hint=lambda: pending_updates(ctx))
        if args.command == "status":
            return _status(ctx, as_json=args.json)
        if args.command == "updates":
            return _updates(ctx)
        if args.command == "plan":
            return _plan(ctx, args.repo, args.version, args.target)
        if args.command in _DATA_COMMANDS:
            return _DATA_COMMANDS[args.command](ctx, args)
    except UiBack:
        return EXIT_OK
    except NeedsHuman as exc:
        log.info(str(exc))
        print(str(exc), file=sys.stderr)
        return EXIT_NEEDS_HUMAN
    except UserAbort as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USER_ABORT
    except PrerequisiteError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_MISSING_PREREQUISITE
    except InstallerError as exc:
        log.error(str(exc))
        return _fail(str(exc))
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return EXIT_USER_ABORT
    return EXIT_ERROR


def _migrate_legacy_pyz(ctx: Context) -> None:
    """A copy still called ``telepito.pyz`` renames itself to ``installer.pyz`` (once)."""
    pyz = running_pyz()
    if pyz is None or pyz.name != LEGACY_PYZ_NAME:
        return
    moved = migrate_legacy_name(pyz, ctx.log)
    if moved != pyz:
        ctx.pyz_path = running_pyz() or moved
        ctx.ui.message(
            f"The installer file was renamed to {moved.name}.\n"
            f"{pyz.name} is now a link to it, so existing shortcuts keep working.",
            title="Renamed",
        )


def _terminal_ui() -> Ui:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PrerequisiteError("The menu needs an interactive terminal.")
    if not WhiptailUi.available():
        raise PrerequisiteError(
            "whiptail was not found. Install it with: sudo apt install whiptail"
        )
    return WhiptailUi()


def _require_state_dir(paths: Paths) -> None:
    if not paths.state_dir.is_dir():
        raise PrerequisiteError(
            f"The installer's directory ({paths.state_dir}) does not exist. Create it with root privileges:\n"
            f"  sudo mkdir -p {paths.state_dir} && sudo chown $USER {paths.state_dir} "
            f"&& sudo chmod 2775 {paths.state_dir}"
        )


def _status(ctx: Context, *, as_json: bool) -> int:
    result = run_status(ctx)
    if as_json:
        print(json.dumps(result.to_json(), indent=2, ensure_ascii=False))
    else:
        print(result.text())
    return EXIT_OK


def _updates(ctx: Context) -> int:
    print(run_updates(ctx).text(ctx.clock()))
    return EXIT_OK


def _policy(args: argparse.Namespace) -> Policy:
    """What a script may answer: only what its switches say, nothing else."""
    typed: dict[Decision, str] = {}
    if getattr(args, "confirm", None):
        typed[Decision.CONFIRM_PLAN] = args.confirm
    if getattr(args, "confirm_database", None):
        typed[Decision.RESTORE_DATABASE] = args.confirm_database
    if getattr(args, "confirm_app", None):
        typed[Decision.RESTORE_VOLUMES] = args.confirm_app
    return Policy(typed=typed)


def _app_path(ctx: Context, name: str) -> str:
    for record in ctx.registry():
        if record.name == name:
            return record.path
    raise InstallerError(f"There is no installed application called {name}.")


def _dump(data: dict[str, object]) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _backup(ctx: Context, args: argparse.Namespace) -> int:
    stop = True if args.stop_app else False if args.live else None
    result = run_backup(ctx, _app_path(ctx, args.app), stop_app=stop)
    if args.json:
        _dump(result.to_json())
    else:
        for path in result.files:
            print(path)
    if result.problem is not None:
        print(
            f"The application is not healthy after starting again:\n{result.problem}",
            file=sys.stderr,
        )
        return EXIT_ERROR
    return EXIT_OK


def _backups(ctx: Context, args: argparse.Namespace) -> int:
    result = run_list(ctx, _app_path(ctx, args.app))
    if args.json:
        _dump(result.to_json())
    else:
        print(result.text())
    return EXIT_OK


def _restore(ctx: Context, args: argparse.Namespace) -> int:
    path = _app_path(ctx, args.app)
    chosen = find_set(list(run_list(ctx, path).sets), args.set)
    parts = select_parts(chosen, database=args.db, volumes=args.volume)
    result = run_restore(ctx, path, chosen, parts)
    if args.json:
        _dump(result.to_json())
    else:
        print("Restored: " + ", ".join(result.restored))
    if result.problem is not None:
        print(
            f"The data was restored, but the application is not healthy:\n{result.problem}",
            file=sys.stderr,
        )
        return EXIT_ERROR
    return EXIT_OK


def _cleanup(ctx: Context, args: argparse.Namespace) -> int:
    path = _app_path(ctx, args.app)
    if args.delete:
        result = run_cleanup(ctx, path, delete_now=True)
        print(f"Deleted {result.deleted} backup file(s).")
        return EXIT_OK
    for item in run_old(ctx, path):
        print(item.path)
    return EXIT_OK


def _update(ctx: Context, args: argparse.Namespace) -> int:
    if bool(args.all) == bool(args.app):
        return _fail("Give an application name, or --all.")
    if args.all and args.to:
        return _fail("--to goes with one application, not with --all.")
    ctx.env_configurator = StrictEnvConfigurator(ctx.log.redactor)
    if args.all:
        outcomes = run_update_all(ctx)
    else:
        version = Version.parse(args.to) if args.to else None
        outcomes = [run_update(ctx, find_record(ctx, args.app), to=version)]
    if args.json:
        _dump({"updates": [o.to_json() for o in outcomes]})
    else:
        print("\n".join(o.text() for o in outcomes) or "There are no installed applications yet.")
    return update_exit_code(outcomes)


def _install(ctx: Context, args: argparse.Namespace) -> int:
    from .envfile import read_env

    version = None if args.version == "latest" else Version.parse(args.version)
    provided = read_env(Path(args.env_file)) if args.env_file else {}
    ctx.env_configurator = ProvidedEnvConfigurator(ctx.log.redactor, provided)
    ctx.db_ops = HeadlessPostgresOps(
        ctx.docker,
        ctx.ui,
        ctx.log,
        clock=ctx.clock,
        channel=ctx.active_channel(),
        choices=DatabaseChoices(args.db_container, args.db_name, args.db_user),
    )
    result = run_install(ctx, args.repo, version, args.target, port=args.port)
    print(f"Installed version {result.version} (port {result.port}).")
    if result.proxy_snippet:
        print("\nProxy configuration (not applied):\n" + result.proxy_snippet)
    for item in result.post_install:
        print(f"To do: {item}")
    return EXIT_OK


def _self_update(ctx: Context, args: argparse.Namespace) -> int:
    check = check_self_update(ctx)
    if args.json:
        _dump(check.to_json())
    else:
        print(check.text())
    if args.check or check.latest is None:
        return EXIT_OK
    result = apply_self_update(ctx, check.latest)
    if not args.json:
        print(
            f"Updated {result.old_version} -> {result.new_version}; the old file: {result.previous_file}"
        )
    return EXIT_OK


def _env(ctx: Context, args: argparse.Namespace) -> int:
    record = find_record(ctx, args.app)
    if args.env_command == "list":
        rows = run_env_list(ctx, record)
        if args.json:
            _dump(
                {
                    "variables": [
                        {
                            "name": r.name,
                            "value": r.display,
                            "secret": r.secret,
                            "group": r.group,
                            "editable": r.editable,
                        }
                        for r in rows
                    ]
                }
            )
        else:
            print(
                "\n".join(f"{r.name} = {r.display}" for r in rows) or "There are no variables set."
            )
        return EXIT_OK
    value = sys.stdin.read().rstrip("\r\n")
    run_env_set(ctx, record, args.name, value)
    print(f"{args.name} changed.")
    if args.restart:
        problem = run_restart(ctx, record)
        if problem is not None:
            print(f"The application is not healthy after the restart:\n{problem}", file=sys.stderr)
            return EXIT_ERROR
        print("The application restarted and is healthy.")
    else:
        print("The application uses the new value after a restart.")
    return EXIT_OK


def _service(ctx: Context, args: argparse.Namespace) -> int:
    record = find_record(ctx, args.app)
    if args.action == "status":
        rows = [r for r in run_service_rows(ctx, record) if r["name"] == args.service]
        if not rows:
            return _fail(f"{args.app} has no service called {args.service}.")
        if args.json:
            _dump(rows[0])
        else:
            print(f"{args.service}: {rows[0]['state']}")
        return EXIT_OK
    problem = run_service(ctx, record, args.service, args.action)
    if problem is not None:
        return _fail(f"{args.service}: {problem}")
    print(f"{args.service}: {args.action} done.")
    return EXIT_OK


def _db(ctx: Context, args: argparse.Namespace) -> int:
    command = args.db_command
    if command == "status":
        status = run_db_status(ctx)
        if args.json:
            _dump(status.to_json())
        else:
            print(status.text())
        return EXIT_OK
    if command == "setup":
        result = run_db_setup(
            ctx,
            port=args.port,
            image=args.image,
            pull_image=args.pull_image,
            container=args.container,
        )
        print(result.text())
        return EXIT_OK
    if command == "viewer-password":
        print(run_db_viewer_password(ctx, rotate=args.rotate))
        return EXIT_OK
    run_db_control(ctx, command)
    print(f"Done: {command}.")
    return EXIT_OK


def _rollback(ctx: Context, args: argparse.Namespace) -> int:
    result = run_rollback(ctx, _app_path(ctx, args.app), args.version)
    print(f"{args.app}: version {result.version} is running.")
    return EXIT_OK


_DATA_COMMANDS: dict[str, Callable[[Context, argparse.Namespace], int]] = {
    "backup": _backup,
    "backups": _backups,
    "restore": _restore,
    "cleanup": _cleanup,
    "install": _install,
    "self-update": _self_update,
    "env": _env,
    "db": _db,
    "service": _service,
    "update": _update,
    "rollback": _rollback,
}


def _plan(ctx: Context, repo: str, version_text: str, target_text: str) -> int:
    try:
        version = Version.parse(version_text)
    except VersionError as exc:
        return _fail(str(exc))
    result = run_plan(ctx, repo, version, target_text)
    print(result.text())
    return EXIT_OK if result.can_proceed else EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
