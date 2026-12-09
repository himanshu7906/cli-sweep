"""Combine the official Windows embeddable Python distribution and CLI Sweep."""

import argparse
import tempfile
import zipapp
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python_embed", type=Path)
    args = parser.parse_args()
    script = Path(__file__).resolve()
    source = script.parents[2] / "cli_sweep"
    destination = script.with_name("runtime.zip")
    with tempfile.TemporaryDirectory() as directory:
        app = Path(directory) / "cli-sweep.pyz"
        zipapp.create_archive(
            source, app,
            filter=lambda path: "__pycache__" not in path.parts,
            compressed=True,
        )
        with ZipFile(args.python_embed) as runtime, ZipFile(destination, "w", ZIP_DEFLATED) as output:
            for name in runtime.namelist():
                if name not in ("pythonw.exe", "python.cat"):
                    output.writestr(name, runtime.read(name))
            output.write(app, "cli-sweep.pyz")


if __name__ == "__main__":
    main()
