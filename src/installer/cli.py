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

from . import __version__
from .app import Context, run_menu
from .channel import NeedsHuman
from .commands.plan import run_plan
from .commands.status import run_status
from .commands.updates import run_updates
from .docker import Docker
from .docker_cli import SubprocessDocker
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
        ctx = Context(
            paths=paths,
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
