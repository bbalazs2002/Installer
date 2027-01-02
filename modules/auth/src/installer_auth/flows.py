"""The menu of the auth module."""

from __future__ import annotations

from collections.abc import Callable

from installer.errors import InstallerError, UserAbort
from installer.modulecontract import ModuleContext
from installer.ui.base import Item, UiBack

from .cli import invite_text
from .service import AuthService


def _show(ctx: ModuleContext, title: str, text: str) -> None:
    ctx.ui.message(text, title=title, scroll=True)


def _status(ctx: ModuleContext) -> None:
    from . import MODULE

    status = MODULE.status(ctx)
    lines = [status.summary, *(f"{k}: {v}" for k, v in status.details)]
    _show(ctx, "Auth", "\n".join(lines))


def _users(ctx: ModuleContext) -> None:
    users = AuthService(ctx).admin("user", "list")["users"]
    lines = [
        f"{u['email']}  {u['name']}"
        + ("  [LOCKED]" if u["locked"] else "")
        + ("  [disabled]" if u["disabled"] else "")
        for u in users
    ]
    _show(ctx, "Accounts", "\n".join(lines) or "No accounts yet.")


def _add_user(ctx: ModuleContext) -> None:
    email = ctx.ui.text("E-mail address:", title="New account")
    name = ctx.ui.text("Name:", title="New account")
    admin = ctx.ui.confirm("Administrator of the service?", title="New account", default=False)
    made = AuthService(ctx).admin(
        "user", "add", "--email", email, "--name", name, *(["--admin"] if admin else [])
    )
    _show(ctx, "New account", f"Send this link to {email} (it works once):\n\n{made['link']}")


def _invite(ctx: ModuleContext) -> None:
    service = AuthService(ctx)
    clients = [c["id"] for c in service.admin("client", "list")["clients"]]
    if not clients:
        ctx.ui.message("There is no application yet.", title="Invitation")
        return
    client = ctx.ui.menu("An invitation to which application?", [Item(c, c) for c in clients])
    email = ctx.ui.text("E-mail address of the person:", title="Invitation")
    name = ctx.ui.text("Name (may stay empty):", title="Invitation", default="")
    made = service.admin(
        "invite", "add", "--client", client, "--email", email, *(["--name", name] if name else [])
    )
    _show(ctx, "Invitation", invite_text(made, email, client))


def _delete_user(ctx: ModuleContext) -> None:
    service = AuthService(ctx)
    emails = [u["email"] for u in service.admin("user", "list")["users"]]
    if not emails:
        ctx.ui.message("There are no accounts.", title="Delete an account")
        return
    email = ctx.ui.menu("Delete which account?", [Item(e, e) for e in emails])
    typed = ctx.ui.text(
        f"This deletes {email} with its devices and links to applications, for good.\n"
        "Type the e-mail address to confirm:",
        title="Delete an account",
    )
    if typed.strip().lower() != email.lower():
        ctx.ui.message("The address did not match. Nothing was deleted.", title="Delete an account")
        return
    service.admin("user", "delete", "--email", email)
    ctx.ui.message(f"{email} was deleted.", title="Delete an account")


def _unlock(ctx: ModuleContext) -> None:
    service = AuthService(ctx)
    locked = [u["email"] for u in service.admin("user", "list")["users"] if u["locked"]]
    if not locked:
        ctx.ui.message("No account is locked.", title="Unlock")
        return
    email = ctx.ui.menu("Unlock which account?", [Item(e, e) for e in locked])
    service.admin("user", "unlock", "--email", email)
    ctx.ui.message(f"{email} can sign in again.", title="Unlock")


def _backup(ctx: ModuleContext) -> None:
    service = AuthService(ctx)
    made = service.dump(service.need_state(), service.need_state().version)
    ctx.ui.message(f"Dump written: {made}", title="Backup")


def _control(ctx: ModuleContext, action: str) -> None:
    service = AuthService(ctx)
    state = service.need_state()
    if action == "stop":
        if not ctx.ui.confirm(
            "Nobody can sign in while it is stopped. Stop it?", title="Auth", default=False
        ):
            return
        service.stop()
    else:
        service.write_definition(state, service.env())
        service.up(recreate=action == "restart")
        service.wait_ready()
    ctx.ui.message(f"Done: {action}.", title="Auth")


def auth_menu(ctx: ModuleContext) -> None:
    actions: dict[str, Callable[[ModuleContext], None]] = {
        "status": _status,
        "users": _users,
        "add": _add_user,
        "invite": _invite,
        "unlock": _unlock,
        "delete": _delete_user,
        "backup": _backup,
        "start": lambda c: _control(c, "start"),
        "restart": lambda c: _control(c, "restart"),
        "stop": lambda c: _control(c, "stop"),
    }
    items = [
        Item("status", "Status"),
        Item("users", "Accounts"),
        Item("add", "New account"),
        Item("invite", "Invite someone to an application"),
        Item("unlock", "Unlock an account"),
        Item("delete", "Delete an account"),
        Item("backup", "Back up the database"),
        Item("start", "Start"),
        Item("restart", "Restart"),
        Item("stop", "Stop"),
    ]
    default = "status"
    while True:
        try:
            choice = ctx.ui.menu("Auth", items, default=default)
        except UiBack:
            return
        default = choice
        try:
            actions[choice](ctx)
        except UiBack:
            continue
        except UserAbort as exc:
            ctx.ui.message(str(exc), title="Cancelled")
        except InstallerError as exc:
            ctx.log.error(str(exc))
            ctx.ui.message(str(exc), title="Error")
