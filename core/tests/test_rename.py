"""The built archive's identity, and the vault format of 0.1.x (still readable)."""

import hashlib
import hmac
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from installer import __version__
from installer.identity import PYZ_NAME

BUILDER = Path(__file__).resolve().parent.parent.parent / "scripts" / "build_pyz.py"


def build(destination: Path) -> Path:
    spec = importlib.util.spec_from_file_location("build_pyz", BUILDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    built: Path = module.build(destination)
    return built


def run(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, *args], capture_output=True, text=True, encoding="utf-8", env=env
    )


class BuiltArchiveTests(unittest.TestCase):
    def test_the_archive_reports_installer_and_the_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            built = build(Path(tmp) / "dist" / PYZ_NAME)
            self.assertEqual(
                run("-I", str(built), "--version").stdout.strip(), f"installer {__version__}"
            )

    def test_the_name_does_not_depend_on_the_file_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "renamed.pyz"
            shutil.copy(build(Path(tmp) / "dist" / PYZ_NAME), copy)
            self.assertEqual(
                run("-I", str(copy), "--version").stdout.strip(), f"installer {__version__}"
            )


class LegacyVaultTests(unittest.TestCase):
    @unittest.skipIf(shutil.which("openssl") is None, "openssl not installed")
    def test_a_vault_written_with_the_old_magic_still_opens_and_is_upgraded_on_save(self) -> None:
        from installer import vault as vm

        password = "legacy master password"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "vault.enc"
            salt = b"\x07" * vm.SALT_LEN
            key_hex, mac_key = vm._derive_keys(password, salt)
            payload = b'{"version": 1, "entries": {"investment": {"DB_PASSWORD": "kept-value-1"}}}'
            ciphertext = vm._openssl_run(payload, key_hex, decrypt=False)
            header = (
                f"{vm.LEGACY_MAGIC} {vm.FORMAT_VERSION} scrypt N={vm.SCRYPT_N} "
                f"r={vm.SCRYPT_R} p={vm.SCRYPT_P} {salt.hex()}\n"
            ).encode("ascii")
            mac = hmac.new(mac_key, header + ciphertext, hashlib.sha256).digest()
            path.write_bytes(header + ciphertext + mac)

            opened = vm.Vault.open(path, password)
            self.assertEqual(opened.get("investment", "DB_PASSWORD"), "kept-value-1")
            opened.save()
            self.assertTrue(path.read_bytes().startswith(b"INSTALLER-VAULT 1 scrypt "))
            self.assertEqual(
                vm.Vault.open(path, password).get("investment", "DB_PASSWORD"), "kept-value-1"
            )


if __name__ == "__main__":
    unittest.main()
