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


class MenuTests(unittest.TestCase):
    def test_next_previous_and_select(self):
        options = [(f"Item {i}", i) for i in range(1, 12)]
        with patch("builtins.input", side_effect=["n", "p", "n", "2"]):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(app.choose("Results", "Choose an item.", options), 10)
        self.assertIn("Showing 9-11 of 11", out.getvalue())
        self.assertIn("Showing 1-8 of 11", out.getvalue())

    def test_scan_table_fits_wide_and_narrow_terminals(self):
        label = ("1.0 MiB", "2026-12-10", "長い名前" * 12, 7)
        for width in (40, 80):
            with self.subTest(width=width), patch.object(app, "terminal_width", return_value=width):
                with patch("builtins.input", return_value="1"), contextlib.redirect_stdout(io.StringIO()) as out:
                    selected = app.choose("Scan results", "Review a file.", [(label, 42)],
                                          columns=True)
                self.assertEqual(selected, 42)
                lines = out.getvalue().splitlines()
                self.assertTrue(all(sum(map(app.cell_width, line)) <= width for line in lines))
                self.assertEqual(any("MODIFIED" in line for line in lines), width == 80)

    def test_help_and_back_to_main(self):
        with patch("builtins.input", side_effect=["5", "0"]):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                app.interactive()
        self.assertIn("How to use CLI Sweep", out.getvalue())
        self.assertIn("Scanning only reads files.", out.getvalue())


class InventoryTests(unittest.TestCase):
    def test_history_formats_and_unknown_dates(self):
        with tempfile.TemporaryDirectory() as root:
            fixtures = []
            for kind, content in (
                ("bash", "#1700000000\ngit status\n#1700000010\npython --version\n"),
                ("zsh", ": 1700000020:0;git log\n"),
                ("fish", "- cmd: node -v\n  when: 1700000030\n"),
                ("plain", "npm list\ngit --version\n"),
            ):
                history = Path(root) / kind
                history.write_text(content, encoding="utf-8")
                fixtures.append((kind, history))
            with patch.object(app, "history_sources", return_value=fixtures):
                records = app.last_launches()
        self.assertEqual(records, {"git": 1700000020, "python": 1700000010, "node": 1700000030, "npm": None})
        self.assertEqual(app.usage_label("npm", records), "Seen (date unknown)")
        self.assertEqual(app.usage_label("missing", records), "No saved history")

    def test_node_inventory_in_project(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "node_modules" / "@example" / "lib"
            folder.mkdir(parents=True)
            (folder / "package.json").write_text(
                '{"name":"@example/lib","version":"1.2.3","bin":{"example":"index.js"}}',
                encoding="utf-8",
            )
            with patch.object(app.Path, "cwd", return_value=Path(root)):
                _, items = app.node_libraries()
        self.assertEqual(items, [("@example/lib", "1.2.3", str(folder), ("example",))])


class InventoryRemovalTests(unittest.TestCase):
    def test_npm_remove_requires_direct_dependency(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root).resolve()
            modules = project / "node_modules"
            library = modules / "example"
            library.mkdir(parents=True)
            item = ("example", "1.0", str(library), ())
            manifest = project / "package.json"
            manifest.write_text('{"dependencies":{"example":"1.0"}}', encoding="utf-8")
            self.assertEqual(app.npm_project_removal(modules, item), project)
            manifest.write_text('{"dependencies":{"parent":"1.0"}}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not declared directly"):
                app.npm_project_removal(modules, item)

    def test_personal_app_is_separate_from_managed_locations(self):
        with tempfile.TemporaryDirectory() as root, patch.object(app, "HOME", Path(root).resolve()):
            personal = app.HOME / "bin" / "example"
            personal.parent.mkdir()
            personal.touch()
            managed = app.HOME / "managed" / "example"
            managed.parent.mkdir()
            managed.touch()
            self.assertTrue(app.personal_executable(personal))
            self.assertFalse(app.personal_executable(managed))


if __name__ == "__main__":
    unittest.main()
