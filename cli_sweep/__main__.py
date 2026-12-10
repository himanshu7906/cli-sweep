"""Review caches, hidden files, and CLI packages before removing them."""

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

HOME = Path.home().resolve()
VAULT = HOME / ".cli-sweep-quarantine"
PACKAGE = re.compile(r"(?:@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._+-]*")
MANAGERS = ("npm", "pipx", "brew", "cargo")
MANAGER_LABELS = {
    "npm": "npm (global JavaScript packages)",
    "pipx": "pipx (Python command-line tools)",
    "brew": "Homebrew (formulas and casks)",
    "cargo": "Cargo (Rust command-line tools)",
}
ERRORS = (OSError, ValueError, subprocess.SubprocessError, KeyError)


class Cancelled(ValueError):
    """The user declined a confirmation."""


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
    if args.limit is not None and args.limit < 1:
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
    if input(f"Type {response!r} to continue, or press Enter to cancel: ").strip() != response:
        raise Cancelled("Cancelled.")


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


def run_manager(manager, *args, capture=True, cwd=None):
    executable = shutil.which(manager)
    if not executable:
        raise ValueError(f"{manager} is not on PATH.")
    return subprocess.run(
        [executable, *args], check=True, text=True, capture_output=capture, cwd=cwd,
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


def windows_extensions():
    return [suffix.lower() for suffix in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
            if suffix.startswith(".")]


def command_key(name):
    if os.name != "nt":
        return name
    key = name.casefold()
    suffix = Path(key).suffix
    return key[:-len(suffix)] if suffix in windows_extensions() or suffix == ".ps1" else key


def path_apps():
    """Return one entry per executable name, in PATH resolution order."""
    apps = {}
    extensions = windows_extensions() if os.name == "nt" else []
    precedence = {suffix: index for index, suffix in reversed(list(enumerate(extensions)))}
    for directory in os.get_exec_path():
        directory = directory.strip('"') if os.name == "nt" else directory
        if not directory or not Path(directory).is_absolute():
            continue
        entries_in_directory = {}
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if not entry.is_file():
                            continue
                    except OSError:
                        continue
                    suffix = Path(entry.name).suffix.lower()
                    rank = precedence.get(suffix, -1) if os.name == "nt" else 0
                    if rank == -1 or (os.name != "nt" and not os.access(entry.path, os.X_OK)):
                        continue
                    key = entry.name[:-len(suffix)].casefold() if os.name == "nt" else entry.name
                    if key not in entries_in_directory or rank < entries_in_directory[key][0]:
                        entries_in_directory[key] = (rank, entry.path)
        except OSError:
            continue
        for key, (_, path) in entries_in_directory.items():
            apps.setdefault(key, path)
    return apps


def history_sources():
    if os.name == "nt":
        app_data = os.environ.get("APPDATA")
        if app_data:
            for name in ("Windows/PowerShell", "PowerShell"):
                directory = Path(app_data) / "Microsoft" / name / "PSReadLine"
                for path in directory.glob("*_history.txt"):
                    yield "plain", path
    else:
        yield "bash", HOME / ".bash_history"
        yield "zsh", HOME / ".zsh_history"
        data = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share")
        yield "fish", data / "fish" / "fish_history"
        override = os.environ.get("HISTFILE")
        if override:
            shell = Path(os.environ.get("SHELL", "")).name
            yield shell if shell in ("bash", "zsh") else "plain", Path(override).expanduser()


def recent_history(path):
    """Read only the tail of a regular history file."""
    with path.open("rb") as stream:
        offset = max(0, stream.seek(0, os.SEEK_END) - 4 * 1024 * 1024)
        stream.seek(offset)
        if offset:
            stream.readline()
        return stream.read().decode("utf-8", errors="replace").splitlines()


def history_commands(kind, lines):
    pending = None
    for line in lines:
        if kind == "fish":
            if line.startswith("- cmd: "):
                if pending is not None:
                    yield pending, None
                pending = line[7:]
            elif pending is not None and line.startswith("  when: "):
                date = line[8:]
                yield pending, int(date) if date.isascii() and date.isdecimal() and len(date) <= 12 else None
                pending = None
            continue
        if kind == "bash" and re.fullmatch(r"#[0-9]{9,12}", line):
            pending = int(line[1:])
            continue
        extended = re.fullmatch(r": ([0-9]{9,12}):[0-9]+;(.*)", line) if kind == "zsh" else None
        if extended:
            yield extended[2], int(extended[1])
        elif line.strip() and not line.lstrip().startswith("#"):
            yield line, pending
        pending = None
    if kind == "fish" and pending is not None:
        yield pending, None


def history_name(line):
    # Parse a leading command token only. Arguments and history text are never displayed.
    match = re.match(r"""^\s*(?:&\s+)?(?:"([^"]+)"|'([^']+)'|([^\s;&|<>]+))""", line)
    if not match:
        return ""
    command = next(part for part in match.groups() if part is not None)
    if os.name == "nt":
        command = command.replace("\\", "/")
    return command_key(command.rsplit("/", 1)[-1])


def last_launches():
    records = {}
    for kind, path in set(history_sources()):
        try:
            if not path.is_file():
                continue
            for line, stamp in history_commands(kind, recent_history(path)):
                name = history_name(line)
                if name:
                    existing = records.setdefault(name, None)
                    if stamp is not None and (existing is None or existing < stamp):
                        records[name] = stamp
        except OSError:
            continue
    return records


def usage_label(name, records):
    if name not in records:
        return "No saved history"
    stamp = records[name]
    if stamp is None:
        return "Seen (date unknown)"
    try:
        return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "Seen (date unknown)"


def python_libraries():
    # The bundled interpreter belongs to CLI Sweep. Inspect the user's Python instead.
    candidates = ("python", "py", "python3") if os.name == "nt" else ("python3", "python")
    python = next((path for name in candidates if (path := shutil.which(name))), None)
    if not python:
        raise ValueError("Python is not on PATH. Start CLI Sweep from your Python environment to see its libraries.")
    code = """
import json, site, sys
from importlib.metadata import distributions
paths = list(sys.path) + [site.getusersitepackages()]
items = []
for dist in distributions(path=paths):
    name = dist.metadata.get('Name')
    if name:
        scripts = sorted(entry.name for entry in dist.entry_points if entry.group == 'console_scripts')
        items.append([name, dist.version or '', str(dist.locate_file('')), scripts])
print(json.dumps(items))
"""
    output = subprocess.run([python, "-I", "-c", code], check=True, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=20).stdout
    return python, sorted(set((name, version, path, tuple(scripts))
                              for name, version, path, scripts in json.loads(output)))


def node_libraries():
    modules = next((folder / "node_modules" for folder in (Path.cwd(), *Path.cwd().parents)
                    if (folder / "node_modules").is_dir()), None)
    if modules is None:
        raise ValueError("Open your Node.js project folder in the terminal and run CLI Sweep there.")
    roots = []
    for entry in modules.iterdir():
        if entry.name.startswith("@") and entry.is_dir():
            roots.extend(entry.iterdir())
        elif not entry.name.startswith("."):
            roots.append(entry)
    items = []
    for path in roots:
        try:
            data = json.loads((path / "package.json").read_text(encoding="utf-8"))
            name = data.get("name")
            if not isinstance(name, str):
                continue
            bins = data.get("bin")
            scripts = tuple(sorted(bins)) if isinstance(bins, dict) else (name.rsplit("/", 1)[-1],) if isinstance(bins, str) else ()
            items.append((name, str(data.get("version", "")), str(path), scripts))
        except (OSError, ValueError, AttributeError):
            continue
    return str(modules), sorted(items)


def related_usage(scripts, records):
    matched = [command_key(name) for name in scripts if command_key(name) in records]
    if not matched:
        return "Unknown"
    name = max(matched, key=lambda key: records[key] or 0)
    return f"{name!r}: {usage_label(name, records)}"


def app_entries(query):
    records = last_launches()
    apps = path_apps()
    matches = [name for name in apps if query.casefold() in name.casefold()]
    matches.sort(key=lambda name: (name not in records, -(records.get(name) or 0), name.casefold()))
    return [(name, apps[name], usage_label(name, records)) for name in matches]


def list_apps(args):
    entries = app_entries(args.query)
    print("CLI apps on PATH | Last recorded command launch | Executable")
    for name, path, usage in entries:
        print(f"{name!r:<24} {usage:<23} {path!r}")
    if not entries:
        print("No matching CLI apps on PATH.")


def list_libraries(args):
    source, items = (python_libraries if args.ecosystem == "python" else node_libraries)()
    records = last_launches()
    print(f"Installed libraries in {source!r}")
    print("Package | Version | Related CLI history | Location")
    for name, version, path, scripts in items:
        if args.query.casefold() in name.casefold():
            print(f"{name!r:<32} {version!r:<14} {related_usage(scripts, records):<30} {path!r}")
    print("Library imports are not recorded. Related CLI history only covers command names.")


def personal_executable(path):
    """Recognize regular executables in personal bin directories."""
    path = Path(path)
    if path.parent not in (HOME / "bin", HOME / ".local" / "bin"):
        return False
    try:
        return safe_path(path).is_file()
    except (OSError, ValueError):
        return False


def npm_project_removal(modules, item):
    name, _, location, _ = item
    original = Path(modules).absolute()
    modules = original.resolve()
    if modules != original:
        raise ValueError("Open the project at its original location to remove its libraries.")
    project = modules.parent
    if not PACKAGE.fullmatch(name) or Path(location).resolve() != modules.joinpath(*name.split("/")):
        raise ValueError("This library is linked or its install location could not be verified.")
    manifest = json.loads((project / "package.json").read_text(encoding="utf-8-sig"))
    sections = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
    if not any(name in (manifest.get(section) or {}) for section in sections):
        raise ValueError("This library is not declared directly in the project's package.json. "
                         "Use its parent dependency to manage it.")
    return project


PYTHON_REMOVE_CHECK = """
import importlib.metadata as metadata
import json
import os
import site
import sys
from pathlib import Path

sys.path = [path for path in sys.path if path]
name, version, location = sys.argv[1:]
dist = metadata.distribution(name)
path = Path(dist.locate_file('')).resolve()
prefix = Path(sys.prefix).resolve()
home = Path.home().resolve()
user = Path(site.getusersitepackages()).resolve()
private = path.is_relative_to(user) or (sys.prefix != sys.base_prefix and path.is_relative_to(prefix))
private = private or (path.is_relative_to(home) and path.is_relative_to(prefix) and os.access(path, os.W_OK))
print(json.dumps(private and path == Path(location).resolve()
                 and dist.version == version
                 and (dist.read_text("INSTALLER") or "").strip() == "pip"
                 and dist.read_text("RECORD") is not None))
"""

PIP_ENTRY = "import runpy,sys; sys.path = [p for p in sys.path if p]; runpy.run_module('pip', run_name='__main__')"


def check_python_removal(python, item):
    name, version, location, _ = item
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise ValueError("This Python library has an invalid distribution name.")
    result = subprocess.run([python, "-E", "-c", PYTHON_REMOVE_CHECK, name, version, location],
                            check=True, capture_output=True, encoding="utf-8", timeout=20)
    if not json.loads(result.stdout):
        raise ValueError("Only a verified pip-managed library in your user installation or virtual environment "
                         "can be removed here. Use the tool that installed this library.")


def remove_library(loader, source, item):
    name, version, location, _ = item
    if loader is python_libraries:
        check_python_removal(source, item)
        confirm(f"Uninstall Python library {name!r} ({version}) from {location!r} with pip? "
                "Other tools may depend on it.")
        check_python_removal(source, item)
        subprocess.run([source, "-E", "-c", PIP_ENTRY, "uninstall", "--yes", name], check=True)
    else:
        project = npm_project_removal(source, item)
        _, current = node_libraries()
        if item not in current:
            raise ValueError("The selected library changed. Review the new inventory before removing it.")
        confirm(f"Uninstall npm library {name!r} ({version}) from {str(project)!r}? "
                "npm will update project dependencies and the lockfile.")
        npm_project_removal(source, item)
        _, current = node_libraries()
        if item not in current:
            raise ValueError("The selected library changed. Review the new inventory before removing it.")
        run_manager("npm", "uninstall", name, capture=False, cwd=project)
    print(f"Removal command completed for {name!r}.")


def browse_apps():
    query = input("Filter CLI apps by name, or press Enter to show all: ").strip()
    entries = app_entries(query)
    if not entries:
        print("No matching CLI apps on PATH.")
        return
    selected = choose("CLI apps", "Choose a command to see its executable and saved launch history.", [
        (f"{name!r}  |  {usage}", (name, path, usage)) for name, path, usage in entries
    ])
    if selected:
        name, path, usage = selected
        options = [("Find the package in its package manager", "managed")]
        can_quarantine = personal_executable(path)
        if can_quarantine:
            options.insert(0, ("Move this standalone executable to quarantine", "quarantine"))
        description = (f"Command: {name!r}\nExecutable: {path!r}\nLast recorded launch: {usage}\n"
                       "History matches the command name. It cannot verify which executable ran.")
        if not can_quarantine:
            description += "\nFor executables outside your personal bin folders, use the installer or package manager that owns the app."
        action = choose("CLI app details", description, options, accent="33")
        if action == "quarantine":
            if not personal_executable(path):
                raise ValueError("This executable is no longer eligible for quarantine.")
            quarantine(path)
        elif action == "managed":
            browse_packages()


def browse_libraries():
    loader = choose("Installed libraries", "Choose the environment you want to inspect.", [
        ("Python libraries for the Python on PATH", python_libraries),
        ("Node.js libraries in the current project", node_libraries),
    ])
    if loader is None:
        return
    query = input("Filter by library name, or press Enter to show all: ").strip().casefold()
    source, items = loader()
    matches = [entry for entry in items if query in entry[0].casefold()]
    if not matches:
        print("No matching libraries in this environment.")
        return
    records = last_launches()
    selected = choose("Installed libraries", f"Environment: {source!r}. Select a library to review its location and CLI history.", [
        (f"{item[0]!r}  {item[1]!r}  |  {related_usage(item[3], records)}", item) for item in matches
    ])
    if selected:
        name, version, path, scripts = selected
        commands = ", ".join(repr(script) for script in scripts) or "None declared"
        manager = "pip" if loader is python_libraries else "npm"
        description = (f"Package: {name!r}  Version: {version!r}\nLocation: {path!r}\n"
                       f"CLI commands: {commands}\nRelated CLI history: {related_usage(scripts, records)}\n"
                       "Library imports are not recorded. Uninstalled libraries cannot be restored through quarantine.")
        action = choose("Library details", description, [
            (f"Review uninstall with {manager}", "uninstall"),
        ], accent="33")
        if action == "uninstall":
            remove_library(loader, source, selected)


def terminal_width():
    return max(16, min(86, shutil.get_terminal_size().columns))


def style(text, code):
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb" or not sys.stdout.isatty():
        return text
    if os.name == "nt" and not (os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM")):
        return text
    return f"\x1b[{code}m{text}\x1b[0m"


def cell_width(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def fitted(text, width):
    sizes = [cell_width(char) for char in text]
    if sum(sizes) <= width:
        return text
    remaining = width - 3
    for index, size in enumerate(sizes):
        remaining -= size
        if remaining < 0:
            return text[:index] + "..."
    return text


def glyphs():
    try:
        "╭─╮│╰╯█░".encode(sys.stdout.encoding or "ascii")
    except UnicodeEncodeError:
        return "+-+|++#."
    return "╭─╮│╰╯█░"


def panel(lines, width, *, accent="36", highlight_first=True):
    tl, horizontal, tr, vertical, bl, br, _, _ = glyphs()
    yield style(tl + horizontal * (width - 2) + tr, accent)
    for index, line in enumerate(lines):
        text = fitted(line, width - 4)
        padding = " " * (width - 4 - sum(map(cell_width, text)))
        content = style(text, "1;" + accent) if highlight_first and index == 0 else text
        yield style(vertical, accent) + " " + content + padding + " " + style(vertical, accent)
    yield style(bl + horizontal * (width - 2) + br, accent)


def heading(title, description, *, accent="36"):
    width = terminal_width()
    label = "CLI SWEEP  /  " + title
    lines = [label, ""] if len(label) <= width - 4 else ["CLI SWEEP", title, ""]
    for line in description.splitlines():
        lines.extend(textwrap.wrap(line, width=width - 4, break_on_hyphens=False) or [""])
    print()
    print("\n".join(panel(lines, width, accent=accent)))
    print()


def menu_cards(options, width):
    paired = width >= 72
    card_width = (width - 2) // 2 if paired else width
    step = 2 if paired else 1
    for start in range(0, len(options), step):
        cards = []
        for index, (title, detail) in enumerate(options[start:start + step], start + 1):
            lines = textwrap.wrap(f"[{index}] {title}", width=card_width - 4, break_on_hyphens=False)
            lines.extend(textwrap.wrap(detail, width=card_width - 4, break_on_hyphens=False))
            cards.append(lines)
        height = max(map(len, cards))
        rendered = [panel(lines + [""] * (height - len(lines)), card_width,
                          accent="36" if start < 2 else "34") for lines in cards]
        for row in zip(*rendered):
            print("  ".join(row))


def size_bar(filled, width=10):
    _, _, _, _, _, _, full, empty = glyphs()
    return style(full * filled, "1;36") + style(empty * (width - filled), "34")


def choose(title, description, options, *, back="Main menu", columns=False, cards=(), accent="36"):
    options = list(options)
    heading(title, description, accent=accent)
    if not options:
        return None
    width = terminal_width()
    page_size = 8
    page = 0
    while True:
        start = page * page_size
        shown = options[start:start + page_size]
        if cards:
            menu_cards(cards, width)
        show_columns = columns and width >= 55
        if show_columns:
            print(style(f"      {'SIZE':>10}  {'RELATIVE':10}  {'MODIFIED':10}  ITEM", "1;36"))
            print("      " + glyphs()[1] * (width - 6))
        for index, (label, _) in enumerate(() if cards else shown, 1):
            key = style(f"[{index}]", "1;36")
            if columns:
                size, modified, name, filled = label
                bar = size_bar(filled)
                if show_columns:
                    print(f"  {key} {size:>10}  {bar}  {modified:10}  {fitted(name, width - 42)}")
                else:
                    print(f"  {key} {fitted(name, width - 6)}")
                    metadata = f"      {size}  {modified}"
                    print(metadata + (f"  {bar}" if len(metadata) + 12 <= width else ""))
            else:
                lines = textwrap.wrap(label, width=width - 6, break_on_hyphens=False)
                print(f"  {key} {lines[0]}")
                for line in lines[1:]:
                    print(f"      {line}")
        print()
        controls = [f"0 {back}"]
        if start:
            controls.append("P Previous")
        end = start + len(shown)
        if end < len(options):
            controls.append("N Next")
        footer = "  |  ".join(controls)
        if len(options) > page_size:
            page_label = f"Showing {start + 1}-{end} of {len(options)}"
            if len(footer) + len(page_label) + 5 <= width:
                footer += "  |  " + page_label
            else:
                print(f"  {page_label}")
        for line in textwrap.wrap(footer, width=max(14, width - 2)):
            print(style(f"  {line}", "36"))
        while True:
            answer = input("  Select [0] > ").strip().lower()
            if answer in ("", "0", "b", "back"):
                return None
            if len(answer) == 1 and answer in "12345678" and int(answer) <= len(shown):
                return shown[int(answer) - 1][1]
            if answer == "n" and end < len(options):
                page += 1
                break
            if answer == "p" and page:
                page -= 1
                break
            print("  Use a number or page control shown above.")


def browse_files():
    kind = choose("Find files", "Look for large hidden items or common developer caches.", [
        ("Scan my home folder for hidden items", "home"),
        ("Scan another folder inside my home folder", "folder"),
        ("Show common developer caches", "cache"),
    ])
    if kind is None:
        return
    root = None
    if kind == "folder":
        root = input("Paste a folder path, or press Enter to go back: ").strip().strip('"')
        if not root:
            return
    scan_kind = "cache" if kind == "cache" else "hidden"
    print("\nScanning... Larger folders may take a moment.", flush=True)
    rows = scan_results(argparse.Namespace(kind=scan_kind, root=root, limit=None))
    if not rows:
        print("No matching items found in the selected location.")
        return
    results = []
    largest = max(row[0] for row in rows)
    for row in rows:
        total, category, path, modified, partial = row
        date = datetime.fromtimestamp(modified).date()
        name = category.split("/", 1)[-1] if scan_kind == "cache" else path.name
        suffix = " (partial)" if partial else ""
        filled = (total * 10 + largest - 1) // largest if largest else 0
        results.append(((display_size(total).strip(), str(date), f"{name!r}{suffix}", filled), row))
    row = choose("Scan results", f"{len(rows)} items found. Bars compare each item with the largest result. "
                 "Select an item to review its full path.",
                 results, columns=True)
    if row is None:
        return
    total, _, path, modified, partial = row
    heading("Review before quarantining", f"Path: {str(path)!r}\n"
            f"Estimated size: {display_size(total).strip()}{' (partial)' if partial else ''}\n"
            f"Modified: {datetime.fromtimestamp(modified).date()}\n"
            "The date shows when the item changed. Keep settings and credentials you still need.",
            accent="33")
    print("Quarantine lets you restore the item later. Space is freed when you delete it from quarantine.")
    quarantine(path)
    print("Use 'Manage quarantined files' from the main menu to restore or delete it.")


def browse_packages():
    available = [(MANAGER_LABELS[m], m) for m in MANAGERS if shutil.which(m)]
    if not available:
        print("No supported package managers found. CLI Sweep checks npm, pipx, Homebrew, and Cargo.")
        return
    manager = choose("Installed software", "Choose the package manager you used to install the tool.", available)
    if manager is None:
        return
    print(f"Checking {MANAGER_LABELS[manager]}...", flush=True)
    items = inventory(manager)
    if not items:
        print("This package manager has no packages to show.")
        return
    selection = choose("Installed packages", "Select a package to review its uninstall command.", [
        (f"{name!r}  {version!r}" + (f" [{kind}]" if kind else ""), (name, kind))
        for (name, kind), version in sorted(items.items())
    ])
    if selection is not None:
        name, kind = selection
        print("Package removals may affect other tools and cannot be restored through quarantine.")
        uninstall(argparse.Namespace(manager=manager, package=name, kind=kind))
        print(f"Uninstalled {name!r} using {manager}.")


def browse_vault():
    entries = list(vault_items())
    if not entries:
        print("Quarantine is empty. Files you move there from a scan will appear here.")
        return
    selected = choose("Quarantine", "Select an item by its original path.", [
        (repr(path), (token, path)) for token, path in entries
    ])
    if selected is None:
        return
    token, path = selected
    total, partial = size_of(safe_path(vault_entry(token) / "payload"))
    suffix = " (partial)" if partial else ""
    action = choose("Review quarantined file", f"Original path: {path!r}\n"
                    f"Estimated size: {display_size(total).strip()}{suffix}", [
        ("Restore to the original location", "restore"),
        ("Permanently delete to free space", "purge"),
    ], accent="33")
    if action is not None:
        finish_entry(argparse.Namespace(id=token, action=action))


def lookup():
    heading("Find a command", "See which executable your terminal finds for a command such as node or git.")
    name = input("Command name, or Enter to go back: ").strip()
    if name:
        found = shutil.which(name)
        print(f"Executable: {found!r}" if found else f"Your terminal could not find {name!r} on PATH.")


def show_help():
    heading("How to use CLI Sweep",
            "1. Start with 'Find large files and caches'. Scanning only reads files.\n"
            "2. Review a file's full path and estimated size before moving it to quarantine.\n"
            "3. Use 'Manage quarantined files' to restore it or permanently delete it.\n"
            "Use 'Review installed packages' for tools managed by npm, pipx, Homebrew, or Cargo.\n"
            "Browse CLI apps for executables on PATH. Browse installed libraries for Python and Node.js.\n"
            "Last launch comes from saved shell history. History may not contain dates.\n"
            "Use 0, Enter, or Back to leave a menu. Use N and P on multi-page lists.")


def interactive():
    options = [
        ("Find large files and caches", browse_files),
        ("Review installed packages", browse_packages),
        ("Find where a command is installed", lookup),
        ("Manage quarantined files", browse_vault),
        ("Help and getting started", show_help),
        ("Browse CLI apps", browse_apps),
        ("Browse installed libraries", browse_libraries),
    ]
    cards = list(zip((label for label, _ in options), (
        "Compare file sizes and review hidden items.",
        "Browse tools by package manager.",
        "See the executable your terminal uses.",
        "Restore files or free disk space.",
        "Learn how to scan and clean up safely.",
        "Find executables and saved launch history.",
        "Inspect Python and project Node.js libraries.",
    )))
    while True:
        action = choose("Main menu", "Start with a scan to see what is taking up space.", options,
                        back="Exit", cards=cards)
        if action is None:
            return
        try:
            action()
        except Cancelled:
            print(style("  Cancelled. No changes made.", "33"))
        except ERRORS as exc:
            print(f"  Could not complete the action: {exc}", file=sys.stderr)
        except KeyboardInterrupt:
            print("\nReturned to the main menu.")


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

    command = commands.add_parser("apps", help="List CLI apps on PATH and last recorded launches")
    command.add_argument("query", nargs="?", default="")
    command.set_defaults(handler=list_apps)

    command = commands.add_parser("libraries", help="List installed Python or Node.js libraries")
    command.add_argument("ecosystem", choices=("python", "npm"))
    command.add_argument("query", nargs="?", default="")
    command.set_defaults(handler=list_libraries)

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
    except ERRORS as exc:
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
