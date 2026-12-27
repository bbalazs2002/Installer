"""Review of a changed ``docker-compose.deploy.yml`` (specification 6.5). Pure logic.

The YAML is *not* parsed (no external library). Instead the text difference is shown, and
lines that were **added or modified** (``+`` lines of the diff) and contain a risky keyword are
highlighted with ``!!`` (they need a confirmation). Resource limits (``mem_limit``, ``cpus``, ...)
and the hardening setting ``no-new-privileges`` are only *noticed* (``!``): shown, never asked about. Unchanged and removed lines never trigger a warning. A ``build:`` key
anywhere in the new file is a hard blocker, because the release contract forbids it.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

RISKY_KEYWORDS = (
    "volumes",
    "volumes_from",
    "privileged",
    "network_mode",
    "cap_add",
    "devices",
    "pid",
    "ipc",
    "userns_mode",
    "security_opt",
    "ports",
    "command",
    "entrypoint",
    "user",
    "extra_hosts",
    "build",
    "/var/run/docker.sock",
)

# Shown with ``!`` but never asked about: limits on what a container may use.
NOTICE_KEYWORDS = ("mem_limit", "memswap_limit", "mem_reservation", "cpus", "pids_limit")

_WORD = r"(?<![A-Za-z0-9_])"
_RISKY_RE = re.compile(
    "|".join(
        _WORD + re.escape(word) + r"(?![A-Za-z0-9_])"
        for word in sorted(RISKY_KEYWORDS, key=len, reverse=True)
    )
)
_NOTICE_RE = re.compile(
    "|".join(
        _WORD + re.escape(word) + r"(?![A-Za-z0-9_])"
        for word in sorted(NOTICE_KEYWORDS, key=len, reverse=True)
    )
)
# A changed list item that publishes a port on anything but loopback (e.g. "0.0.0.0:80:80",
# "8080:80", "${PORT}:${PORT}") does not contain the word ``ports`` itself, but is exactly the
# kind of change a reviewer must see.
_PORT = r"(?:\d+|\$\{[^}]+\})"
_EXPOSED_PORT_RE = re.compile(
    r"^\s*-\s*[\"']?(?!127\.0\.0\.1:)(?:(?:\d{1,3}\.){3}\d{1,3}:|\[[:0-9a-fA-F]*\]:)?"
    + _PORT
    + r"(?::"
    + _PORT
    + r"){1,2}(?:/\w+)?[\"']?\s*$"
)
_BUILD_KEY_RE = re.compile(r"^\s*(?:-\s*)?build\s*:")
# ``user: ${APP_UID}:${APP_GID}`` is the contract's way to run as the installer's user, so the
# files in a bind-mounted data directory stay reachable for it: not a risky change.
_APP_USER_RE = re.compile(r"^\s*user\s*:\s*[\"']?\$\{APP_UID\}(?::\$\{APP_GID\})?[\"']?\s*$")
# The one hardening setting that makes a container safer: the exact single-line form only (a
# list spread over several lines cannot be judged from the text diff).
_HARDENING_RE = re.compile(
    r"^\s*security_opt\s*:\s*\[\s*[\"']?no-new-privileges(?::|=)true[\"']?\s*\]\s*$"
)
# On a new installation the whole file is "added"; these bare headers say nothing by themselves
# (the volumes are checked structurally, the port mapping is shown by the exposed-port rule).
_BARE_HEADER_RE = re.compile(r"^\s*(?:ports|volumes)\s*:\s*$")
FLAG = "!!"
NOTICE = "!"


@dataclass(frozen=True)
class ComposeReview:
    diff: str  # the unified diff with ``!!`` markers; empty if nothing changed
    flagged: tuple[str, ...]  # the highlighted added/modified lines (without the "+")
    build_present: bool  # a ``build:`` key in the new file (blocks the installation)
    notices: tuple[str, ...] = ()  # limits that only deserve a notice (no confirmation)

    @property
    def identical(self) -> bool:
        return not self.diff

    @property
    def needs_confirmation(self) -> bool:
        return bool(self.flagged)


def has_build_key(text: str) -> bool:
    return any(
        _BUILD_KEY_RE.match(line) for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def review_compose(old: str | None, new: str) -> ComposeReview:
    """Compare the installed (``old``) and the new compose file.

    ``old=None`` (a new installation) shows no diff; only the ``build:`` check applies.
    """
    build = has_build_key(new)
    if old is None:
        return ComposeReview("", (), build)
    lines = difflib.unified_diff(
        old.splitlines(),
        new.splitlines(),
        fromfile="installed",
        tofile="new",
        lineterm="",
    )
    out: list[str] = []
    flagged: list[str] = []
    notices: list[str] = []
    for line in lines:
        if line.startswith("+") and not line.startswith("+++"):
            content = line[1:]
            if _APP_USER_RE.match(content) or _HARDENING_RE.match(content):
                out.append(line)
                continue
            if _RISKY_RE.search(content) or _EXPOSED_PORT_RE.match(content):
                out.append(f"{FLAG} {line}")
                flagged.append(content.strip())
                continue
            if _NOTICE_RE.search(content):
                out.append(f"{NOTICE} {line}")
                notices.append(content.strip())
                continue
        out.append(line)
    return ComposeReview("\n".join(out), tuple(flagged), build, tuple(notices))


def review_new_compose(new: str) -> ComposeReview:
    """The review of a compose file that has no predecessor (a new installation).

    Everything counts as added, so risky lines are flagged too; the bare ``ports:`` and
    ``volumes:`` headers alone are not (they are always there and say nothing).
    """
    review = review_compose("", new)
    flagged = tuple(line for line in review.flagged if _BARE_HEADER_RE.match(line) is None)
    kept = []
    for line in review.diff.splitlines():
        if line.startswith(FLAG + " +") and _BARE_HEADER_RE.match(line[len(FLAG) + 2 :]):
            kept.append(line[len(FLAG) + 1 :])  # drop the marker again
        else:
            kept.append(line)
    return ComposeReview("\n".join(kept), flagged, review.build_present, review.notices)
