"""Embed a verified CLI Sweep binary in a platform-specific terminal installer."""

import argparse
import base64
import hashlib
from pathlib import Path


TARGETS = {
    "linux-x86_64": ("sh", "Linux:x86_64"),
    "linux-arm64": ("sh", "Linux:aarch64"),
    "macos-x86_64": ("sh", "Darwin:x86_64"),
    "macos-arm64": ("sh", "Darwin:arm64"),
    "windows-x86_64": ("ps1", ""),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=TARGETS)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    extension, platform = TARGETS[args.target]
    template = Path(__file__).with_name(f"install.{extension}.in").read_text(encoding="ascii")
    binary = args.binary.read_bytes()
    payload = base64.encodebytes(binary).decode("ascii").rstrip("\n")
    script = template.replace("@PLATFORM@", platform).replace("@SHA256@", hashlib.sha256(binary).hexdigest())
    script = script.replace("@PAYLOAD@", payload)
    args.output.mkdir(parents=True, exist_ok=True)
    target = args.output / f"install-cli-sweep-{args.target}.{extension}"
    target.write_bytes(script.encode("ascii"))
    print(target)


if __name__ == "__main__":
    main()
