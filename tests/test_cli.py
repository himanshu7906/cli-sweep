import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from cli_sweep import __main__ as app


class CleanupTests(unittest.TestCase):
    def setUp(self):
        directory = self.enter_temp_directory()
        self.home = Path(directory).resolve()
        self.vault = self.home / ".cli-sweep-quarantine"
        for mock in (patch.object(app, "HOME", self.home),
                     patch.object(app, "VAULT", self.vault),
                     patch.object(app, "confirm")):
            mock.start()
            self.addCleanup(mock.stop)

    def enter_temp_directory(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name

    def run_cli(self, *args, code=0):
        with patch("sys.argv", ["cli-sweep", *args]), contextlib.redirect_stdout(io.StringIO()) as out:
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(app.cli(), code, err.getvalue())
        return out.getvalue()

    def test_scan_quarantine_restore_and_purge(self):
        target = self.home / ".old tool"
        target.mkdir()
        (target / "data").write_bytes(b"x" * 2048)
        scan = self.run_cli("scan", "--kind", "hidden")
        self.assertIn("2.0 KiB", scan)
        self.assertIn(str(target), scan)
        self.run_cli("quarantine", str(target))
        self.assertFalse(target.exists())
        token = next(self.vault.iterdir()).name
        UUID(token)
        self.assertIn(token, self.run_cli("staged"))
        target.mkdir()
        self.run_cli("restore", token, code=1)
        target.rmdir()
        self.run_cli("restore", token)
        self.assertEqual((target / "data").stat().st_size, 2048)
        self.run_cli("quarantine", str(target))
        self.run_cli("purge", next(self.vault.iterdir()).name)
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_npm_missing_global_directory(self):
        error = subprocess.CalledProcessError(1, "npm", output='{"error":{"code":"ENOENT"}}')
        with patch.object(app, "run_manager", side_effect=[error, str(self.home / "missing")]):
            self.assertEqual(app.inventory("npm"), {})

    def test_npm_reports_error_if_global_directory_exists(self):
        error = subprocess.CalledProcessError(1, "npm", output='{"error":{"code":"ENOENT"}}')
        with patch.object(app, "run_manager", side_effect=[error, str(self.home)]):
            with self.assertRaises(subprocess.CalledProcessError):
                app.inventory("npm")


if __name__ == "__main__":
    unittest.main()
