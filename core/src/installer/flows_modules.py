"""Menu flow: *Modules* (all available modules, the installed ones, install/update/remove)."""

from __future__ import annotations

from .app import Context, run_action
from .commands import modules as cmd
from .modulemanager import STATE_NOT_INSTALLED, STATE_UPDATE, ModuleRow
from .ui.base import Item, UiBack


def modules_menu(ctx: Context) -> None:
    items = [
        Item("all", "All modules", "what can be installed, with the latest versions"),
        Item("installed", "Installed modules", "information, update, remove"),
    ]
    default = "all"
    while True:
        try:
            choice = ctx.ui.menu("Modules", items, default=default)
        except UiBack:
            return
        default = choice
        run_action(ctx, all_modules_screen if choice == "all" else installed_modules_screen)


def _label(row: ModuleRow) -> str:
    installed = str(row.installed) if row.installed else "not installed"
    latest = str(row.latest) if row.latest else "-"
    flag = "  (update available)" if row.state == STATE_UPDATE else ""
    flag = flag or (f"  ({row.state})" if row.state == "unusable" else "")
    return f"{row.name:<14} latest {latest:<9} {installed}{flag}"


def all_modules_screen(ctx: Context) -> None:
    default: str | None = None
    while True:
        listing = cmd.run_list(ctx)
        rows = {r.name: r for r in listing.rows}
        if not rows:
            text = "There are no modules."
            if listing.error:
                text += f"\n\nThe list could not be read: {listing.error}"
            ctx.ui.message(text, title="All modules")
            return
        items = [Item(r.name, _label(r), r.title) for r in listing.rows]
        text = f"The list could not be read completely: {listing.error}" if listing.error else ""
        try:
            name = ctx.ui.menu("All modules", items, text=text, default=default)
        except UiBack:
            return
        default = name
        run_action(ctx, lambda c, n=name, r=rows[name]: _module_card(c, n, r))  # type: ignore[misc]


def _module_card(ctx: Context, name: str, row: ModuleRow) -> None:
    info = cmd.run_info(ctx, name)
    text = cmd.format_info(info)
    if row.state == STATE_NOT_INSTALLED:
        if ctx.ui.confirm(f"{text}\n\nInstall {name} {row.latest}?", title=name, default=True):
            lines = cmd.run_install(ctx, name, version=None, options=())
            ctx.ui.message("Installed: " + ", ".join(lines), title="Modules")
    else:
        ctx.ui.message(text, title=name, scroll=True)


def installed_modules_screen(ctx: Context) -> None:
    default: str | None = None
    while True:
        rows = [r for r in cmd.run_list(ctx).rows if r.installed is not None]
        if not rows:
            ctx.ui.message("No module is installed.", title="Installed modules")
            return
        items = [Item(r.name, _label(r), r.title) for r in rows]
        try:
            name = ctx.ui.menu("Installed modules", items, default=default)
        except UiBack:
            return
        default = name
        run_action(ctx, lambda c, n=name: _installed_card(c, n))  # type: ignore[misc]


def _installed_card(ctx: Context, name: str) -> None:
    default = "info"
    while True:
        info = cmd.run_info(ctx, name)
        items = [Item("info", "Information")]
        items.append(Item("open", "Open (the module's own menu)"))
        if info.row.state == STATE_UPDATE:
            items.append(Item("update", f"Update to {info.row.latest}"))
        items.append(Item("remove", "Remove"))
        try:
            choice = ctx.ui.menu(f"Module {name} {info.row.installed}", items, default=default)
        except UiBack:
            return
        default = choice
        if choice == "info":
            ctx.ui.message(cmd.format_info(info), title=name, scroll=True)
        elif choice == "open":
            module = ctx.module_host().module(name)
            module.menu(ctx.module_context(name), ctx.ui)
        elif choice == "update":
            run_action(ctx, lambda c: ctx.ui.message(cmd.run_update(c, name, None), title=name))
        elif choice == "remove":
            if _remove(ctx, name):
                return


def _remove(ctx: Context, name: str) -> bool:
    problems = ctx.module_manager().remove_blockers(name)
    if problems:
        ctx.ui.message("\n".join(problems), title=f"{name} cannot be removed")
        return False
    purge = ctx.ui.confirm(
        f"Remove the module {name}.\n\nIts data stays in place unless you choose to delete it "
        "too (it is taken over when the module is installed again).\n\n"
        "Delete the data as well?",
        title="Remove a module",
        default=False,
    )
    done: list[bool] = []

    def action(c: Context) -> None:
        ctx.ui.message(cmd.run_remove(c, name, purge=purge, final_backup=None), title=name)
        done.append(True)

    run_action(ctx, action)
    return bool(done)
