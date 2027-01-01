"""A vault that never touches the disk."""

from pathlib import Path

from installer.vault import Vault

PASSWORD = "a long master password"


class MemoryVault(Vault):
    """A vault that never touches the disk or openssl."""

    def __init__(self) -> None:
        super().__init__(Path("memory.enc"), PASSWORD)
        self.saves = 0

    def save(self) -> None:
        self.saves += 1
