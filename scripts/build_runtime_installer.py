"""Build a POSIX terminal installer from a verified Python standalone archive."""

import argparse
import base64
import hashlib
import tempfile
import zipapp
from pathlib import Path

from build_installer import TARGETS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=[name for name, (ext, _) in TARGETS.items() if ext == "sh"])
    parser.add_argument("runtime", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    runtime = args.runtime.read_bytes()
    runtime_digest = hashlib.sha256(runtime).hexdigest()
    if runtime_digest != args.sha256.lower():
        parser.error("Python runtime SHA-256 mismatch")

    template_path = Path(__file__).with_name("install-runtime.sh.in")
    with tempfile.TemporaryDirectory() as directory:
        app_archive = Path(directory) / "cli-sweep.pyz"
        zipapp.create_archive(
            template_path.parents[1] / "cli_sweep", app_archive,
            filter=lambda path: "__pycache__" not in path.parts,
            compressed=True,
        )
        app = app_archive.read_bytes()

    installed_version = hashlib.sha256(runtime + app).hexdigest()[:24]
    substitutions = {
        "@PLATFORM@": TARGETS[args.target][1],
        "@VERSION@": installed_version,
        "@RUNTIME_SHA256@": runtime_digest,
        "@APP_SHA256@": hashlib.sha256(app).hexdigest(),
        "@RUNTIME@": base64.encodebytes(runtime).decode("ascii").rstrip("\n"),
        "@APP@": base64.encodebytes(app).decode("ascii").rstrip("\n"),
    }
    script = template_path.read_text(encoding="ascii")
    for marker, value in substitutions.items():
        script = script.replace(marker, value)
    args.output.mkdir(parents=True, exist_ok=True)
    destination = args.output / f"install-cli-sweep-{args.target}.sh"
    destination.write_bytes(script.encode("ascii"))
    print(destination)


if __name__ == "__main__":
    main()
