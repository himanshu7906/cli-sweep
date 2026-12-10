"""Exercise the built CLI from a terminal using disposable project and home folders."""

import errno
import json
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile


def terminal(binary, args, keys, env, cwd=None):
    master, slave = pty.openpty()
    process = subprocess.Popen(
        [binary, *args], cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
    )
    os.close(slave)
    output = bytearray()
    deadline = time.monotonic() + 30
    try:
        os.write(master, keys.encode())
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            try:
                data = os.read(master, 8192)
            except OSError as error:
                if error.errno == errno.EIO:
                    break
                raise
            if not data:
                break
            output.extend(data)
        text = output.decode("utf-8", errors="replace")
        assert process.wait(timeout=1) == 0, text
        return text
    finally:
        os.close(master)
        if process.poll() is None:
            process.kill()
            process.wait()


def capture(binary, args, env, *, check=True):
    return subprocess.run([binary, *args], env=env, check=check,
                          capture_output=True, text=True, timeout=15)


def files_flow(binary, root, env):
    home = root / "home"
    target = home / ".fixture"
    target.mkdir()
    (target / "payload.txt").write_text("sandbox fixture")
    external = root / "outside"
    external.mkdir()
    (external / "untouched.txt").write_text("outside the home folder")
    (home / ".linked").symlink_to(external, target_is_directory=True)
    listing = capture(binary, ["scan", "--kind", "hidden"], env).stdout
    assert ".fixture" in listing and ".linked" not in listing
    assert capture(binary, ["delete", str(home / ".linked")], env, check=False).returncode != 0
    assert capture(binary, ["delete", str(target)], env, check=False).returncode != 0
    assert (external / "untouched.txt").exists()

    out = terminal(binary, ["quarantine", str(target)], "yes\n", env)
    token = re.search(r"Quarantined as (\w+)", out)[1]
    assert not target.exists()
    assert token in capture(binary, ["staged"], env).stdout
    capture(binary, ["restore", token], env)
    assert (target / "payload.txt").read_text() == "sandbox fixture"

    out = terminal(binary, [], "1\n1\n1\n2\n\n0\n", env)
    assert "Cancelled. No changes made." in out and target.exists()
    out = terminal(binary, [], "1\n1\n1\n2\ndelete\n0\n", env)
    assert "Permanently deleted" in out and not target.exists()

    cache = home / ".npm" / "_cacache"
    home.mkdir(exist_ok=True)
    cache.mkdir(parents=True)
    (cache / "cached.txt").write_text("cached")
    out = terminal(binary, ["clean-cache", "npm"], "yes\n", env)
    token = re.search(r"Quarantined as (\w+)", out)[1]
    assert not cache.exists()
    assert "Permanently deleted" in terminal(binary, ["purge", token], "delete\n", env)
    assert "Quarantine is empty." in capture(binary, ["staged"], env).stdout


def python_flow(binary, root, env):
    venv = root / "venv"
    subprocess.run([sys.executable, "-m", "venv", venv], check=True, timeout=30)
    python = venv / "bin" / "python"
    dist = "sweep_fixture-1.0.dist-info"
    wheel = root / "sweep_fixture-1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        files = {
            "sweep_fixture.py": "",
            f"{dist}/METADATA": "Metadata-Version: 2.1\nName: sweep-fixture\nVersion: 1.0\n",
            f"{dist}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        }
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr(f"{dist}/RECORD", "".join(f"{name},,\n" for name in (*files, f"{dist}/RECORD")))
    subprocess.run([python, "-m", "pip", "install", "--no-index", wheel], env=env,
                   check=True, capture_output=True, timeout=25)
    stubs = root / "stubs"
    stubs.mkdir()
    for name, mode in (("python3", 0o755), ("sweep-non-executable", 0o001)):
        stub = stubs / name
        stub.write_text("#!/bin/sh\nexit 7\n")
        stub.chmod(mode)
    env = {**env, "PATH": os.pathsep.join((str(stubs), str(venv / "bin"), env["PATH"]))}
    assert "sweep-non-executable" not in capture(binary, ["apps", "sweep-non-executable"], env).stdout
    assert "sweep-fixture" in capture(binary, ["libraries", "python", "sweep-fixture"], env).stdout
    removed = terminal(binary, [], "7\n1\nsweep-fixture\n1\n1\nyes\n0\n", env)
    assert "Successfully uninstalled sweep-fixture" in removed, removed
    assert "sweep-fixture" not in capture(binary, ["libraries", "python", "sweep-fixture"], env).stdout


def npm_flow(binary, root, env):
    project = root / "project"
    prefix = root / "global"
    local = project / "node_modules" / "sweep-npm-fixture"
    global_copy = prefix / "lib" / "node_modules" / "sweep-npm-fixture"
    for folder in (local, global_copy):
        folder.mkdir(parents=True)
        (folder / "package.json").write_text('{"name":"sweep-npm-fixture","version":"1.0.0"}')
    manifest = project / "package.json"
    manifest.write_text('{"name":"sweep-project","dependencies":{"sweep-npm-fixture":"1.0.0"}}')
    env = {**env, "npm_config_global": "true", "npm_config_prefix": str(prefix),
           "npm_config_offline": "true", "npm_config_cache": str(root / "npm-cache")}
    assert "sweep-npm-fixture" in capture(binary, ["packages", "npm"], env).stdout
    out = terminal(binary, [], "7\n2\nsweep-npm-fixture\n1\n1\nyes\n0\n", env, cwd=project)
    assert "Removed" in out and not local.exists(), out
    assert global_copy.exists(), "Local removal affected the isolated global installation."
    assert not json.loads(manifest.read_text()).get("dependencies")
    out = terminal(binary, ["uninstall", "npm", "sweep-npm-fixture"], "yes\n", env)
    assert not global_copy.exists(), out


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="cli-sweep-e2e-") as directory:
        root = Path(directory)
        (root / "home").mkdir()
        environment = {**os.environ, "HOME": str(root / "home"), "NO_COLOR": "1"}
        files_flow(binary, root, environment)
        python_flow(binary, root, environment)
        npm_flow(binary, root, environment)
    print("End-to-end tests passed: scan, deletion, quarantine, restore, purge, app inventory, Python fallback, pip, and isolated npm removal.")
