"""Command-line entry point: the interactive menu plus ``status``, ``plan`` and ``updates``.

Exit codes: 0 success, 1 failure, 2 cancelled by the user, 3 a prerequisite is missing.
Nothing but the menu ever changes anything on the server.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import __version__
from .app import Context, run_menu
from .channel import Decision, HeadlessChannel, NeedsHuman, Policy
from .commands import modules as modules_cmd
from .commands import remove as remove_cmd
from .commands.backups import (
    find_set,
    run_backup,
    run_cleanup,
    run_list,
    run_old,
    run_restore,
    select_parts,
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
from .identity import PROGRAM
from .logging_ import Logger, Redactor
from .modulecatalog import Catalog
from .modulecontract import Module
from .moduleregistry import ModuleRegistry, installed_names
from .paths import Paths, default_paths
from .selfupdate import SELF_REPO
from .tokenstore import TokenStore
from .ui.base import Ui, UiBack
from .ui.batch import BatchUi
from .ui.whiptail import WhiptailUi
from .versions import Version, VersionError

_UNKNOWN_COMMAND = re.compile(r"argument command: invalid choice: '([^']*)'")


class _Parser(argparse.ArgumentParser):
    """An unknown first word may be the name of a module that is not installed yet, or a typo."""

    # The names of the modules that exist (may raise InstallerError when they cannot be read).
    module_names: Callable[[], Sequence[str]] | None = None

    def error(self, message: str) -> Any:
        found = _UNKNOWN_COMMAND.search(message)
        if found and found.group(1):
            self.print_usage(sys.stderr)
            self.exit(2, f"{self.prog}: error: {self._explain(found.group(1))}\n")
        super().error(message)

    def _explain(self, word: str) -> str:
        commands: list[str] = []
        for action in self._actions:
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict):
                commands += [str(key) for key in choices]
        install = f"'{self.prog} modules install {word}'"
        base = f"'{word}' is not a command."
        if self.module_names is None:
            return (
                f"{base} If it is a module, it is not installed yet: see '{self.prog} modules "
                f"list' and install it with {install}."
            )
        try:
            modules = list(self.module_names())
        except InstallerError as exc:
            return (
                f"{base} It may be a module that is not installed yet, but the list of "
                f"modules could not be read ({exc}). Try '{self.prog} modules list' later."
            )
        if word in modules:
            return f"{base} There is a module named '{word}', and it is not installed. Install it with {install}."
        near = difflib.get_close_matches(word, modules + commands, n=1, cutoff=0.6)
        if not near:
            listed = ", ".join(modules) or "none"
            return f"{base} There is no module named '{word}' either (modules: {listed})."
        guess = near[0]
        if guess in modules:
            return (
                f"{base} There is no module named '{word}'. Did you mean the module '{guess}'? "
                f"Install it with '{self.prog} modules install {guess}'."
            )
        return f"{base} There is no module named '{word}' either. Did you mean '{guess}'?"


def build_parser(
    loaded: Mapping[str, Module] | None = None,
    installed: Sequence[str] = (),
    module_names: Callable[[], Sequence[str]] | None = None,
) -> argparse.ArgumentParser:
    """The command line. ``loaded`` are the modules whose commands and options are added;
    ``installed`` are the names of all installed modules (for the help); ``module_names``
    lists the modules that exist, to explain an unknown command."""
    loaded = loaded or {}
    name = PROGRAM
    parser = _Parser(
        prog=name,
        description="Installer for GitHub releases (Docker). Without arguments the menu starts.",
    )
    parser.module_names = module_names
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
    install.add_argument(
        "--install-modules",
        action="store_true",
        help="install the modules the release needs (if that needs no decision)",
    )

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
    update.add_argument(
        "--install-modules",
        action="store_true",
        help="install the modules a new release needs (if that needs no decision)",
    )

    rollback = sub.add_parser("rollback", help="go back to an earlier release")
    rollback.add_argument("app", help="the application name")
    rollback.add_argument("version", help="the version to go back to")
    rollback.add_argument("--confirm", metavar="WORD", help="the confirmation word (DOWNGRADE)")

    remove = sub.add_parser(
        "remove",
        help="remove an installed application (irreversible; the data choice is required)",
    )
    remove.add_argument("app", help="the application name")
    choice = remove.add_mutually_exclusive_group(required=True)
    choice.add_argument("--keep-data", action="store_true", help="the data stays on the disk")
    choice.add_argument("--delete-data", action="store_true", help="the data is deleted too")
    remove.add_argument("--final-backup", metavar="DIR", help="back everything up here first")
    remove.add_argument("--delete-images", action="store_true", help="remove the Docker images")
    remove.add_argument("--dry-run", action="store_true", help="show the plan, change nothing")
    remove.add_argument("--confirm", metavar="APP", help="the application's name, typed")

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

    _add_module_parsers(sub, loaded, installed)

    cleanup = sub.add_parser(
        "cleanup", help="list (or with --delete remove) backups older than a year"
    )
    cleanup.add_argument("app", help="the application name")
    cleanup.add_argument(
        "--delete", action="store_true", help="delete them (the newest of each series stays)"
    )
    for module in loaded.values():
        module.register_app_options(install)
        module.register_app_options(update)
    return parser


def _add_module_parsers(sub: Any, loaded: Mapping[str, Module], installed: Sequence[str]) -> None:
    modules = sub.add_parser("modules", help="the modules: list, install, update, remove")
    msub = modules.add_subparsers(dest="modules_command", metavar="action", required=True)
    listing = msub.add_parser("list", help="the available modules with their latest versions")
    listing.add_argument("--installed", action="store_true", help="only the installed ones")
    listing.add_argument("--json", action="store_true", help="machine-readable output")
    info = msub.add_parser("info", help="details of a module")
    info.add_argument("name")
    info.add_argument("--json", action="store_true", help="machine-readable output")
    install = msub.add_parser(
        "install",
        help="install a module (and what it depends on); options of the module follow its name",
    )
    install.add_argument("name")
    install.add_argument("--version", help="a specific release (default: the latest stable)")
    install.add_argument("--confirm", metavar="WORD", help="the typed confirmation, if asked")
    install.add_argument("options", nargs=argparse.REMAINDER, help="the module's own options")
    update = msub.add_parser("update", help="update a module")
    update.add_argument("name", nargs="?")
    update.add_argument("--all", action="store_true", help="every installed module")
    update.add_argument("--version", help="a specific newer release")
    update.add_argument("--yes", action="store_true", help="agree to the update")
    remove = msub.add_parser("remove", help="remove a module")
    remove.add_argument("name")
    remove.add_argument("--purge", action="store_true", help="delete the module's data as well")
    remove.add_argument("--final-backup", metavar="DIR", help="a folder for a last copy (purge)")
    remove.add_argument("--confirm", metavar="NAME", help="the module's name, typed")
    for module_name in installed:
        module = loaded.get(module_name)
        item = sub.add_parser(module_name, help=f"commands of the module {module_name}")
        if module is None:
            continue
        inner = item.add_subparsers(dest="module_command", metavar="command", required=True)
        module.register_cli(inner)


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
    arguments = list(sys.argv[1:] if argv is None else argv)
    loaded, installed, registry = _load_modules(arguments, paths)
    names = _module_names_lookup(arguments, paths, github_factory, installed)
    args = build_parser(loaded, installed, names).parse_args(arguments)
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
            module_registry=registry,
            module_options=args,
            channel=channel,
            ui=ui or BatchUi(),
            log=log,
            docker=docker or SubprocessDocker(redactor=redactor),
            tokens=TokenStore(paths.token_file),
            github_factory=github_factory,
            health=health,
        )
        if interactive:
            _require_state_dir(paths)
            return run_menu(ctx, updates_hint=lambda: pending_updates(ctx))
        if args.command == "status":
            return _status(ctx, as_json=args.json)
        if args.command == "updates":
            return _updates(ctx)
        if args.command == "plan":
            return _plan(ctx, args.repo, args.version, args.target)
        if args.command == "modules":
            return _modules(ctx, args)
        if args.command in loaded:
            return loaded[args.command].run_cli(ctx.module_context(args.command), args)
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


def _load_modules(
    argv: Sequence[str], paths: Paths | None
) -> tuple[dict[str, Module], list[str], ModuleRegistry | None]:
    """The modules the command line needs: the one named as the command, all of them for
    ``install`` and ``update`` (their options). Returns them with the names of all installed
    modules and the registry that holds the loaded code."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--state-dir")
    pre.add_argument("--token-file")
    known, rest = pre.parse_known_args(list(argv))
    if paths is None:
        try:
            paths = default_paths(known.state_dir, known.token_file)
        except PrerequisiteError:
            return {}, [], None
    registry = ModuleRegistry(paths.state_dir)
    names = installed_names(paths.state_dir)
    word = next((token for token in rest if not token.startswith("-")), None)
    wanted = names if word in ("install", "update") else [word] if word in names else []
    loaded: dict[str, Module] = {}
    for name in wanted:
        try:
            loaded[name] = registry.get(name)
        except InstallerError as exc:
            print(f"Warning: {exc}", file=sys.stderr)
    return loaded, names, registry


def _module_names_lookup(
    argv: Sequence[str],
    paths: Paths | None,
    github_factory: Callable[[str], GitHub],
    installed: Sequence[str],
) -> Callable[[], Sequence[str]]:
    """A function that asks the release catalog which modules exist. Called only when the
    command is unknown, so a normal run never touches the network for this."""

    def names() -> Sequence[str]:
        pre = argparse.ArgumentParser(add_help=False)
        pre.add_argument("--state-dir")
        pre.add_argument("--token-file")
        known, _ = pre.parse_known_args(list(argv))
        try:
            where = paths or default_paths(known.state_dir, known.token_file)
        except PrerequisiteError as exc:
            raise InstallerError(str(exc)) from exc
        token = TokenStore(where.token_file).load()
        if token is None:
            raise InstallerError("no GitHub token is set")
        catalog = Catalog(github_factory(token), SELF_REPO)
        return sorted(set(catalog.names()) | set(installed))

    return names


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
    if getattr(args, "command", None) == "remove" and getattr(args, "confirm", None):
        typed[Decision.APP_REMOVE] = args.confirm
    if getattr(args, "confirm_database", None):
        typed[Decision.RESTORE_DATABASE] = args.confirm_database
    if getattr(args, "confirm_app", None):
        typed[Decision.RESTORE_VOLUMES] = args.confirm_app
    allowed: set[Decision] = set()
    if getattr(args, "install_modules", False):
        allowed.add(Decision.MODULE_INSTALL)
    if getattr(args, "command", None) == "modules":
        sub = getattr(args, "modules_command", None)
        if sub == "install":
            allowed.add(Decision.MODULE_INSTALL)  # naming the module is the consent
        if sub == "update" and getattr(args, "yes", False):
            allowed.add(Decision.MODULE_UPDATE)
        if sub == "remove" and getattr(args, "confirm", None):
            typed[Decision.MODULE_REMOVE] = args.confirm
            typed[Decision.MODULE_PURGE] = args.confirm
    return Policy(allowed=frozenset(allowed), typed=typed)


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


def _modules(ctx: Context, args: argparse.Namespace) -> int:
    command = args.modules_command
    if command == "list":
        listing = modules_cmd.run_list(ctx)
        if args.installed:
            listing = replace(listing, rows=tuple(r for r in listing.rows if r.installed))
        print(
            modules_cmd.to_json_text(modules_cmd.listing_json(listing))
            if args.json
            else modules_cmd.format_listing(listing)
        )
    elif command == "info":
        info = modules_cmd.run_info(ctx, args.name)
        print(
            modules_cmd.to_json_text(modules_cmd.info_json(info))
            if args.json
            else modules_cmd.format_info(info)
        )
    elif command == "install":
        version = Version.parse(args.version) if args.version else None
        for line in modules_cmd.run_install(ctx, args.name, version=version, options=args.options):
            print(f"Installed {line}.")
    elif command == "update":
        if args.all:
            print("\n".join(modules_cmd.run_update_all(ctx)))
        else:
            if not args.name:
                return _fail("Give the module's name, or --all.")
            version = Version.parse(args.version) if args.version else None
            print(modules_cmd.run_update(ctx, args.name, version))
    elif command == "remove":
        print(
            modules_cmd.run_remove(ctx, args.name, purge=args.purge, final_backup=args.final_backup)
        )
    return EXIT_OK


def _remove(ctx: Context, args: argparse.Namespace) -> int:
    path = _app_path(ctx, args.app)
    final_backup = Path(args.final_backup).expanduser() if args.final_backup else None
    keep_data = bool(args.keep_data)
    if args.dry_run:
        plan = remove_cmd.run_plan(
            ctx,
            path,
            keep_data=keep_data,
            final_backup=final_backup,
            delete_images=args.delete_images,
        )
        print(plan.text())
        return EXIT_OK
    result = remove_cmd.run_remove(
        ctx,
        path,
        keep_data=keep_data,
        final_backup=final_backup,
        delete_images=args.delete_images,
    )
    print(result.text())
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
    "service": _service,
    "update": _update,
    "rollback": _rollback,
    "remove": _remove,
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
