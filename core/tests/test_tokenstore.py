import stat
import sys
import tempfile
import unittest
from pathlib import Path

from installer.tokenstore import TokenStore


class TokenStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.new = self.dir / "installer" / "token"

    def test_save_and_load(self) -> None:
        store = TokenStore(self.new)
        self.assertIsNone(store.load())
        store.save("github_pat_ABC123")
        self.assertEqual(store.load(), "github_pat_ABC123")
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(self.new.stat().st_mode), 0o600)

    def test_delete_removes_the_token(self) -> None:
        store = TokenStore(self.new)
        store.save("github_pat_NEW")
        store.delete()
        self.assertIsNone(store.load())
        self.assertFalse(self.new.exists())
        store.delete()  # nothing left: not an error


if __name__ == "__main__":
    unittest.main()
