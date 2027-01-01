"""Helpers for the tests that need a real Docker daemon (Linux CI)."""

from __future__ import annotations

import os
import shutil
import subprocess


def _run(*args: str, timeout: float = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def docker_usable() -> bool:
    if os.environ.get("INSTALLER_SKIP_DOCKER_TESTS") or shutil.which("docker") is None:
        return False
    try:
        return _run("info", "--format", "{{.ServerVersion}}", timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
