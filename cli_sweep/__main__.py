"""Review caches, hidden files, and CLI packages before removing them."""

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

HOME = Path.home().resolve()
VAULT = HOME / ".cli-sweep-quarantine"
PACKAGE = re.compile(r"(?:@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._+-]*")
MANAGERS = ("npm", "pipx", "brew", "cargo")


def safe_path(value):
    path = Path(value).expanduser()
    if ".." in path.parts:
        raise ValueError("Use a path without '..'.")
    path = path.absolute()
    if path == HOME or not path.is_relative_to(HOME) or path.resolve() != path:
        raise ValueError("Choose a path inside your home folder with no linked components.")
    for part in (path, *path.parents):
        if part == HOME:
            break
        if part.exists() and linked(part.lstat()):
            raise ValueError("Linked paths are excluded.")
    return path


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def hidden(path, info):
    return path.name.startswith(".") or bool(getattr(info, "st_file_attributes", 0) & 2)


def caches():
    linux = HOME / ".cache"
    mac = HOME / "Library" / "Caches"
    windows = HOME / "AppData" / "Local"
    return {
        "npm": (windows / "npm-cache" if os.name == "nt" else HOME / ".npm") / "_cacache",
        "pip": (windows / "pip" / "Cache" if os.name == "nt" else
                mac / "pip" if sys.platform == "darwin" else linux / "pip"),
        "homebrew": mac / "Homebrew" if sys.platform == "darwin" else linux / "Homebrew",
        "go-build": (windows / "go-build" if os.name == "nt" else
                     mac / "go-build" if sys.platform == "darwin" else linux / "go-build"),
    }


def size_of(path):
    total = 0
    partial = False
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            info = current.lstat()
            if linked(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                stack.extend(current.iterdir())
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
        except OSError:
            partial = True
    return total, partial


def display_size(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:7.1f} {unit}"
        value /= 1024


def scan_results(args):
    if args.limit < 1:
        raise ValueError("--limit must be at least 1.")
    root = Path(args.root).expanduser().absolute() if args.root else HOME
    if root != HOME:
        root = safe_path(root)
    rows = []
    if args.kind != "hidden":
        rows.extend((f"cache/{name}", path) for name, path in caches().items())
    if args.kind != "cache":
        for path in root.iterdir():
            if path == VAULT:
                continue
            try:
                info = path.lstat()
            except OSError:
                continue
            if hidden(path, info) and not linked(info):
                rows.append(("hidden", path))
    results = []
    for kind, path in rows:
        try:
            safe_path(path)
            info = path.lstat()
        except (OSError, ValueError):
            continue
        total, partial = size_of(path)
        results.append((total, kind, path, info.st_mtime, partial))
    results.sort(reverse=True)
    return results[:args.limit]


def scan(args):
    results = scan_results(args)
    print("Logical size   Modified    Kind                  Path")
    for total, kind, path, modified, partial in results:
        date = datetime.fromtimestamp(modified).date()
        displayed_path = "".join(char if char.isprintable() else ascii(char)[1:-1] for char in str(path))
        print(f"{display_size(total):>12}   {date}  {kind:<21} {displayed_path}" +
              (" (partial)" if partial else ""))
    if not results:
        print("No matching items.")
    print("Modification dates are for the listed entries. Cache and hidden totals can overlap.")


def confirm(message, response="yes"):
    print(message)
    if not sys.stdin.isatty():
        raise ValueError("This action requires an interactive terminal.")
    if input(f"Type {response!r} to continue: ") != response:
        raise ValueError("Cancelled.")


def quarantine(path):
    path = safe_path(path)
    if path == VAULT or VAULT in path.parents or path in VAULT.parents:
        raise ValueError("Use the quarantine commands for this location.")
    info = path.lstat()
    if linked(info) or not (path.is_dir() or path.is_file()):
        raise ValueError("Choose a regular file or directory.")
    confirm(f"Move {str(path)!r} to quarantine? This does not reclaim disk space yet.")
    safe_path(path)
    vault = safe_path(VAULT)
    vault.mkdir(mode=0o700, exist_ok=True)
    token = uuid.uuid4().hex
    entry = vault / token
    entry.mkdir(mode=0o700)
    record = entry / "original.json"
    try:
        record.write_text(json.dumps(str(path)), encoding="utf-8")
        path.rename(entry / "payload")
    except OSError:
        record.unlink(missing_ok=True)
        entry.rmdir()
        raise
    print(f"Quarantined as {token}. Use restore {token} or purge {token}.")


def vault_entry(token):
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("Use an ID from the quarantine list.")
    return safe_path(VAULT / token)


def vault_items():
    vault = safe_path(VAULT)
    if not vault.exists():
        return
    for entry in sorted(vault.iterdir()):
        try:
            entry = vault_entry(entry.name)
            payload = safe_path(entry / "payload")
            record = safe_path(entry / "original.json")
            if payload.exists():
                yield entry.name, json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"Skipped {entry.name!r}: {exc}", file=sys.stderr)


def vault_list(_args):
    entries = list(vault_items())
    for token, original in entries:
        print(token, repr(original))
    if not entries:
        print("Quarantine is empty.")


def finish_entry(args):
    entry = vault_entry(args.id)
    payload = safe_path(entry / "payload")
    record = safe_path(entry / "original.json")
    original = json.loads(record.read_text(encoding="utf-8"))
    payload.lstat()
    if args.action == "restore":
        target = safe_path(original)
        if target.exists() or target.is_symlink():
            raise ValueError("The original path already exists. Move it aside before restoring.")
        # Reserve the destination atomically so a newly created file isn't overwritten.
        if payload.is_dir():
            target.mkdir()
        else:
            target.touch(exist_ok=False)
        try:
            if os.name == "nt" and payload.is_dir():
                target.rmdir()
                payload.rename(target)  # Windows rename fails if the destination exists.
            else:
                payload.replace(target)
        except OSError:
            if target.exists() and not (os.name == "nt" and payload.is_dir()):
                if target.is_dir():
                    target.rmdir()
                else:
                    target.unlink()
            raise
        print(f"Restored {str(target)!r}.")
    else:
        confirm(f"Permanently delete quarantined item {original!r}?", "delete")
        safe_path(payload)
        if payload.is_dir():
            shutil.rmtree(payload)
        else:
            payload.unlink()
        print("Purged.")
    record.unlink()
    entry.rmdir()


def run_manager(manager, *args, capture=True):
    executable = shutil.which(manager)
    if not executable:
        raise ValueError(f"{manager} is not on PATH.")
    return subprocess.run(
        [executable, *args], check=True, text=True, capture_output=capture,
        encoding="utf-8", errors="replace", timeout=30 if capture else None,
    ).stdout


def inventory(manager):
    if manager == "npm":
        try:
            data = json.loads(run_manager(manager, "ls", "--global", "--depth=0", "--json"))
        except subprocess.CalledProcessError as exc:
            try:
                error = json.loads(exc.stdout or "{}").get("error") or {}
            except json.JSONDecodeError:
                error = {}
            if error.get("code") != "ENOENT":
                raise
            root = Path(run_manager(manager, "root", "--global").strip())
            if root.is_absolute() and not root.exists():
                return {}
            raise
        return {(name, ""): str(info.get("version", "")) for name, info in data.get("dependencies", {}).items()}
    if manager == "pipx":
        data = json.loads(run_manager(manager, "list", "--json"))
        return {(name, ""): str(info["metadata"]["main_package"].get("package_version", ""))
                for name, info in data["venvs"].items()}
    if manager == "brew":
        packages = {}
        for kind in ("formula", "cask"):
            for line in run_manager(manager, "list", f"--{kind}", "--versions").splitlines():
                fields = line.split(maxsplit=1)
                if fields:
                    packages[(fields[0], kind)] = fields[1] if len(fields) == 2 else ""
        return packages
    output = run_manager(manager, "install", "--list")
    return {(name, ""): version for name, version in
            re.findall(r"^([^\s]+) (v[^\s:]+).*:$", output, re.MULTILINE)}


def packages(args):
    failed = False
    detected = False
    for manager in (args.manager,) if args.manager else MANAGERS:
        if not args.manager and not shutil.which(manager):
            continue
        detected = True
        try:
            items = inventory(manager)
        except (ValueError, OSError, subprocess.SubprocessError, KeyError) as exc:
            print(f"{manager}: {exc}", file=sys.stderr)
            failed = True
            continue
        if not items:
            print(f"{manager}: no packages found.")
        for (name, kind), version in sorted(items.items()):
            print(f"{manager:<6} {name!r:<32} {version!r}" + (f"  [{kind}]" if kind else ""))
    if not detected:
        print("No supported package managers found on PATH.")
    return int(failed)


def uninstall(args):
    manager, name = args.manager, args.package
    valid_name = PACKAGE.fullmatch(name)
    if manager == "brew" and name.count("/") == 2:
        valid_name = all(PACKAGE.fullmatch(part) for part in name.split("/"))
    if not valid_name:
        raise ValueError("Use a package ID shown by the packages command.")
    if args.kind and manager != "brew":
        raise ValueError("--kind applies to Homebrew.")
    matches = [kind for installed, kind in inventory(manager)
               if installed == name and (not args.kind or args.kind == kind)]
    if len(matches) != 1:
        raise ValueError("Choose an installed package. For ambiguous Homebrew IDs, specify --kind formula or --kind cask.")
    options = ("--global",) if manager == "npm" else (f"--{matches[0]}",) if manager == "brew" else ()
    confirm(f"Run {manager} uninstall {' '.join((*options, name))}? Package removal may affect dependent tools.")
    run_manager(manager, "uninstall", *options, name, capture=False)


def choose(title, options):
    options = list(options)
    if not options:
        print("No matching items.")
        return None
    print(f"\n{title}")
    for i, (label, _) in enumerate(options, 1):
        print(f"  {i:>2}. {label}")
    print("   0. Back" if title != "CLI Sweep" else "   0. Exit")
    while True:
        answer = input("Choose a number [0]: ").strip()
        if answer in ("", "0"):
            return None
        if answer.isascii() and answer.isdecimal() and len(answer) <= len(str(len(options))):
            index = int(answer)
            if 1 <= index <= len(options):
                return options[index - 1][1]
        print("Enter one of the listed numbers.")


def browse_files():
    kind = choose("Review disk space", [("Hidden items", "hidden"), ("Known caches", "cache")])
    if kind is None:
        return
    root = None
    if kind == "hidden":
        root = input("Folder to scan [home]: ").strip() or None
    print("Scanning. Larger folders may take a moment.")
    rows = scan_results(argparse.Namespace(kind=kind, root=root, limit=25))
    options = []
    for size, _, path, modified, partial in rows:
        date = datetime.fromtimestamp(modified).date()
        label = f"{display_size(size)}  {date}  {str(path)!r}"
        if partial:
            label += " (partial)"
        options.append((label, path))
    path = choose("Select an item to review for quarantine", options)
    if path is not None:
        quarantine(path)


def browse_packages():
    manager = choose("Package managers on PATH", [(m, m) for m in MANAGERS if shutil.which(m)])
    if manager is None:
        return
    items = inventory(manager)
    selection = choose("Select a package to review for uninstall", [
        (f"{name!r}  {version!r}" + (f" [{kind}]" if kind else ""), (name, kind))
        for (name, kind), version in sorted(items.items())
    ])
    if selection is not None:
        name, kind = selection
        uninstall(argparse.Namespace(manager=manager, package=name, kind=kind))


def browse_vault():
    token = choose("Quarantined items", [(repr(path), token) for token, path in vault_items()])
    if token is None:
        return
    action = choose("Manage quarantined item", [
        ("Restore to original location", "restore"),
        ("Delete permanently and free space", "purge"),
    ])
    if action is not None:
        finish_entry(argparse.Namespace(id=token, action=action))


def lookup():
    name = input("Command name: ").strip()
    if name:
        print(shutil.which(name) or "Command not found on PATH.")


def interactive():
    options = [
        ("Find large hidden items and caches", browse_files),
        ("Review installed packages", browse_packages),
        ("Locate a command", lookup),
        ("Restore or delete quarantined items", browse_vault),
    ]
    while True:
        action = choose("CLI Sweep", options)
        if action is None:
            return
        try:
            action()
        except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
            print(f"cli-sweep: {exc}", file=sys.stderr)


def cli():
    parser = argparse.ArgumentParser(prog="cli-sweep", description=__doc__.strip())
    commands = parser.add_subparsers(dest="action")

    command = commands.add_parser("scan", help="Show the largest caches and hidden entries")
    command.add_argument("--kind", choices=("all", "cache", "hidden"), default="all")
    command.add_argument("--root", help="Directory inside your home folder to inspect for hidden entries")
    command.add_argument("--limit", type=int, default=20)
    command.set_defaults(handler=scan)

    command = commands.add_parser("packages", help="List installed packages")
    command.add_argument("manager", choices=MANAGERS, nargs="?")
    command.set_defaults(handler=packages)

    command = commands.add_parser("uninstall", help="Uninstall one listed package with its manager")
    command.add_argument("manager", choices=MANAGERS)
    command.add_argument("package")
    command.add_argument("--kind", choices=("formula", "cask"))
    command.set_defaults(handler=uninstall)

    command = commands.add_parser("locate", help="Find a command on PATH")
    command.add_argument("command")
    command.set_defaults(handler=lambda args: print(shutil.which(args.command) or "Command not found on PATH."))

    command = commands.add_parser("clean-cache", help="Move a known cache to quarantine")
    command.add_argument("cache", choices=tuple(caches()))
    command.set_defaults(handler=lambda args: quarantine(caches()[args.cache]))

    command = commands.add_parser("quarantine", help="Move one explicitly selected hidden entry to quarantine")
    command.add_argument("path")
    command.set_defaults(handler=quarantine_hidden)
    commands.add_parser("staged", help="List quarantined entries").set_defaults(handler=vault_list)
    for action, help_text in (("restore", "Restore an item"), ("purge", "Permanently delete an item")):
        command = commands.add_parser(action, help=help_text)
        command.add_argument("id")
        command.set_defaults(handler=finish_entry)

    args = parser.parse_args()
    try:
        if args.action:
            return args.handler(args) or 0
        if sys.stdin.isatty() and sys.stdout.isatty():
            interactive()
        else:
            parser.print_help()
        return 0
    except EOFError:
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
        print(f"cli-sweep: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


def quarantine_hidden(args):
    path = safe_path(args.path)
    if not hidden(path, path.lstat()):
        raise ValueError("Choose a dot-prefixed entry or a Windows hidden entry.")
    quarantine(path)


if __name__ == "__main__":
    sys.exit(cli())
