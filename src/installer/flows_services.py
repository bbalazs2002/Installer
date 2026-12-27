"""Menu flow: the services of a multi-service application (stop, start, restart optional ones)."""

from __future__ import annotations

from .app import Context
from .commands.services import run_service, run_service_rows, run_service_usage
from .ui.base import Item, UiBack


def services_screen(ctx: Context) -> None:
    record = ctx.pick_install("Services")
    if record is None:
        return
    default: str | None = None
    while True:
        rows = run_service_rows(ctx, record)
        if not rows:
            ctx.ui.message(f"{record.name} has only one service.", title="Services")
            return
        usage = run_service_usage(ctx, record)
        items = []
        for row in rows:
            role = "main" if row["main"] else ("optional" if row["optional"] else "required")
            extra = f"  [{usage[str(row['name'])]}]" if str(row["name"]) in usage else ""
            items.append(Item(str(row["name"]), f"{row['name']} ({role}): {row['state']}{extra}"))
        try:
            name = ctx.ui.menu(f"Services of {record.name}", items, default=default)
        except UiBack:
            return
        default = name
        row = next(r for r in rows if r["name"] == name)
        if not row["optional"]:
            ctx.ui.message(
                "Only optional services can be stopped or started.\n"
                "The main and the required services always run.",
                title="Services",
            )
            continue
        try:
            action = ctx.ui.menu(
                f"{name}",
                [Item("stop", "Stop"), Item("start", "Start"), Item("restart", "Restart")],
            )
        except UiBack:
            continue
        problem = run_service(ctx, record, name, action)
        if problem is not None:
            ctx.ui.message(problem, title="Error")
