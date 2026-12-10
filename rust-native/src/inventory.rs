use crate::{home, Result};
use chrono::{TimeZone, Utc};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};
use std::env;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::Command;

const MANAGERS: &[&str] = &["npm", "pipx", "brew", "cargo"];

#[cfg(unix)]
fn can_execute(path: &Path) -> bool {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;

    let Ok(path) = CString::new(path.as_os_str().as_bytes()) else {
        return false;
    };
    // A NUL-terminated path is passed for a permission check only.
    unsafe { libc::access(path.as_ptr(), libc::X_OK) == 0 }
}

fn executable_names() -> BTreeMap<String, PathBuf> {
    let mut result = BTreeMap::new();
    let extensions = env::var("PATHEXT").unwrap_or_else(|_| ".COM;.EXE;.BAT;.CMD".into());
    let extensions: Vec<_> = extensions.split(';').map(str::to_ascii_lowercase).collect();
    for directory in env::split_paths(&env::var_os("PATH").unwrap_or_default()) {
        if !directory.is_absolute() {
            continue;
        }
        let Ok(entries) = fs::read_dir(directory) else {
            continue;
        };
        let mut in_directory = BTreeMap::new();
        for entry in entries.flatten() {
            let path = entry.path();
            let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
                continue;
            };
            let Ok(info) = fs::metadata(&path) else {
                continue;
            };
            if !info.is_file() {
                continue;
            }
            let (key, priority) = if cfg!(windows) {
                let suffix = format!(
                    ".{}",
                    path.extension()
                        .and_then(|ext| ext.to_str())
                        .unwrap_or_default()
                )
                .to_ascii_lowercase();
                let Some(priority) = extensions.iter().position(|ext| *ext == suffix) else {
                    continue;
                };
                (
                    name[..name.len() - suffix.len()].to_ascii_lowercase(),
                    priority,
                )
            } else {
                #[cfg(unix)]
                if !can_execute(&path) {
                    continue;
                }
                (name.to_owned(), 0)
            };
            let candidate = in_directory
                .entry(key)
                .or_insert_with(|| (priority, path.clone()));
            if priority < candidate.0 {
                *candidate = (priority, path);
            }
        }
        for (name, (_, path)) in in_directory {
            result.entry(name).or_insert(path);
        }
    }
    result
}

fn command_key(name: &str) -> String {
    if cfg!(windows) {
        let name = name.to_ascii_lowercase();
        for ext in [".exe", ".cmd", ".bat", ".com", ".ps1"] {
            if let Some(base) = name.strip_suffix(ext) {
                return base.to_owned();
            }
        }
        name
    } else {
        name.to_owned()
    }
}

pub fn locate(name: &str) -> Result<()> {
    let path = executable_names()
        .remove(&command_key(name))
        .ok_or("Command not found on PATH.")?;
    println!("{path:?}");
    Ok(())
}

fn history_key(line: &str) -> Option<String> {
    let line = line.trim_start();
    let line = line.strip_prefix("& ").unwrap_or(line).trim_start();
    let start = line.chars().next()?;
    let word = if matches!(start, '\'' | '"') {
        line[1..].split_once(start)?.0
    } else {
        line.split(|ch: char| ch.is_whitespace() || ";&|<>".contains(ch))
            .next()?
    };
    if word.is_empty() || word.starts_with('#') {
        return None;
    }
    let name = if cfg!(windows) {
        word.rsplit(['/', '\\']).next()?
    } else {
        word.rsplit('/').next()?
    };
    Some(command_key(name))
}

fn record(records: &mut HashMap<String, Option<i64>>, command: &str, stamp: Option<i64>) {
    if let Some(key) = history_key(command) {
        let previous = records.entry(key).or_insert(None);
        *previous = (*previous).max(stamp);
    }
}

fn parse_history(kind: &str, text: &str, records: &mut HashMap<String, Option<i64>>) {
    let mut stamp = None;
    let mut fish_command = None;
    for line in text.lines() {
        if kind == "fish" {
            if let Some(command) = line.strip_prefix("- cmd: ") {
                if let Some(previous) = fish_command.replace(command) {
                    record(records, previous, None);
                }
            } else if let Some(time) = line.strip_prefix("  when: ") {
                if let Some(command) = fish_command.take() {
                    record(records, command, time.parse().ok());
                }
            }
        } else if kind == "bash"
            && line
                .strip_prefix('#')
                .is_some_and(|time| time.len() >= 9 && time.bytes().all(|b| b.is_ascii_digit()))
        {
            stamp = line[1..].parse().ok();
        } else if kind == "zsh" && line.starts_with(": ") && line.contains(';') {
            if let Some((metadata, command)) = line[2..].split_once(';') {
                let time = metadata
                    .split_once(':')
                    .and_then(|(time, _)| time.parse().ok());
                record(records, command, time);
            }
        } else {
            record(records, line, stamp.take());
        }
    }
    if let Some(command) = fish_command {
        record(records, command, None);
    }
}

fn read_history() -> HashMap<String, Option<i64>> {
    let mut records = HashMap::new();
    let Ok(base) = home() else { return records };
    let mut files = vec![
        ("bash", base.join(".bash_history")),
        ("zsh", base.join(".zsh_history")),
    ];
    let share = env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| base.join(".local/share"));
    files.push(("fish", share.join("fish/fish_history")));
    if cfg!(windows) {
        if let Some(directory) = env::var_os("APPDATA").map(PathBuf::from) {
            for subdirectory in [
                "Microsoft/Windows/PowerShell/PSReadLine",
                "Microsoft/PowerShell/PSReadLine",
            ] {
                if let Ok(entries) = fs::read_dir(directory.join(subdirectory)) {
                    files.extend(entries.flatten().filter_map(|entry| {
                        entry
                            .file_name()
                            .to_string_lossy()
                            .ends_with("_history.txt")
                            .then(|| ("plain", entry.path()))
                    }));
                }
            }
        }
    }
    for (kind, path) in files {
        if !fs::metadata(&path).is_ok_and(|metadata| metadata.is_file()) {
            continue;
        }
        let Ok(mut file) = File::open(path) else {
            continue;
        };
        let Ok(length) = file.seek(SeekFrom::End(0)) else {
            continue;
        };
        let offset = length.saturating_sub(4 * 1024 * 1024);
        if file.seek(SeekFrom::Start(offset)).is_err() {
            continue;
        }
        let mut bytes = Vec::new();
        if file.take(4 * 1024 * 1024).read_to_end(&mut bytes).is_ok() {
            let text = String::from_utf8_lossy(&bytes);
            let text = if offset == 0 {
                text.as_ref()
            } else {
                text.split_once('\n').map_or("", |(_, rest)| rest)
            };
            parse_history(kind, text, &mut records);
        }
    }
    records
}

fn usage(name: &str, records: &HashMap<String, Option<i64>>) -> String {
    match records.get(&command_key(name)) {
        Some(Some(stamp)) => Utc
            .timestamp_opt(*stamp, 0)
            .single()
            .map(|date| date.format("%Y-%m-%d %H:%M").to_string())
            .unwrap_or_else(|| "Seen (date unknown)".into()),
        Some(None) => "Seen (date unknown)".into(),
        None => "No saved history".into(),
    }
}

pub fn show_apps(query: &str, limit: usize) -> Result<()> {
    let query = query.to_lowercase();
    let records = read_history();
    let mut apps: Vec<_> = executable_names()
        .into_iter()
        .filter(|(name, _)| name.to_lowercase().contains(&query))
        .collect();
    apps.sort_by_key(|(name, _)| {
        (
            !records.contains_key(name),
            std::cmp::Reverse(records.get(name).copied().flatten()),
            name.clone(),
        )
    });
    println!("{:25} {:21} Executable", "Command", "Last launch (UTC)");
    for (name, path) in apps.iter().take(limit) {
        println!("{name:25} {:21} {path:?}", usage(name, &records));
    }
    if apps.len() > limit {
        println!(
            "Showing {limit} of {}. Filter by name or use the apps command to show all.",
            apps.len()
        );
    }
    Ok(())
}

fn output(path: &Path, args: &[&str]) -> Result<String> {
    let result = Command::new(path).args(args).output()?;
    if !result.status.success() {
        return Err(format!("{path:?} exited with {}.", result.status).into());
    }
    Ok(String::from_utf8_lossy(&result.stdout).into_owned())
}

#[derive(Debug, PartialEq, Eq)]
pub struct Package {
    pub name: String,
    pub version: String,
    pub kind: &'static str,
}

pub fn managers() -> Vec<&'static str> {
    let apps = executable_names();
    MANAGERS
        .iter()
        .copied()
        .filter(|name| apps.contains_key(*name))
        .collect()
}

fn executable(name: &str) -> Result<PathBuf> {
    executable_names()
        .remove(name)
        .ok_or_else(|| format!("{name} is not on PATH.").into())
}

fn package_json(data: &Value, key: &str, version: impl Fn(&Value) -> &Value) -> Vec<Package> {
    data[key]
        .as_object()
        .into_iter()
        .flatten()
        .map(|(name, info)| Package {
            name: name.clone(),
            version: version(info).as_str().unwrap_or("").to_owned(),
            kind: "",
        })
        .collect()
}

pub fn packages(manager: &str) -> Result<Vec<Package>> {
    if !MANAGERS.contains(&manager) {
        return Err("Choose npm, pipx, brew, or cargo.".into());
    }
    let path = executable(manager)?;
    let mut entries;
    match manager {
        "npm" => {
            let result = Command::new(&path)
                .args(["ls", "--global", "--depth=0", "--json"])
                .output()?;
            let data: Value = serde_json::from_slice(&result.stdout)?;
            if !result.status.success() {
                if data["error"]["code"] == "ENOENT" {
                    let root = output(&path, &["root", "--global"])?;
                    let root = Path::new(root.trim());
                    if root.is_absolute() && !root.exists() {
                        return Ok(Vec::new());
                    }
                }
                return Err(format!(
                    "npm inventory failed: {}",
                    String::from_utf8_lossy(&result.stderr).trim()
                )
                .into());
            }
            entries = package_json(&data, "dependencies", |info| &info["version"]);
        }
        "pipx" => {
            let data = serde_json::from_str(&output(&path, &["list", "--json"])?)?;
            entries = package_json(&data, "venvs", |info| {
                &info["metadata"]["main_package"]["package_version"]
            });
        }
        "brew" => {
            entries = Vec::new();
            for (kind, flag) in [("formula", "--formula"), ("cask", "--cask")] {
                for line in output(&path, &["list", flag, "--versions"])?.lines() {
                    let mut fields = line.split_whitespace();
                    if let Some(name) = fields.next() {
                        entries.push(Package {
                            name: name.into(),
                            version: fields.collect::<Vec<_>>().join(" "),
                            kind,
                        });
                    }
                }
            }
        }
        _ => {
            entries = output(&path, &["install", "--list"])?
                .lines()
                .filter(|line| line.ends_with(':') && !line.starts_with(char::is_whitespace))
                .filter_map(|line| {
                    let mut fields = line.split_whitespace();
                    let name = fields.next()?;
                    let version = fields.next()?.trim_end_matches(':');
                    version.starts_with('v').then(|| Package {
                        name: name.into(),
                        version: version.into(),
                        kind: "",
                    })
                })
                .collect();
        }
    }
    entries.sort_by(|a, b| a.name.cmp(&b.name).then(a.kind.cmp(b.kind)));
    Ok(entries)
}

pub fn show_packages(requested: Option<&str>) -> Result<()> {
    let managers: Vec<&str> = if let Some(manager) = requested {
        vec![manager]
    } else {
        managers()
    };
    if managers.is_empty() {
        println!("No supported package managers found on PATH.");
    }
    let mut failed = false;
    for manager in managers {
        match packages(manager) {
            Ok(entries) if entries.is_empty() => println!("{manager}: no packages found."),
            Ok(entries) => {
                for item in entries {
                    println!(
                        "{manager:6} {:32?} {:14?} {}",
                        item.name, item.version, item.kind
                    );
                }
            }
            Err(error) if requested.is_none() => {
                eprintln!("{manager}: {error}");
                failed = true;
            }
            Err(error) => return Err(error),
        }
    }
    if failed {
        Err("One or more package managers could not be read.".into())
    } else {
        Ok(())
    }
}

fn simple_id(name: &str) -> bool {
    name.as_bytes()
        .first()
        .is_some_and(u8::is_ascii_alphanumeric)
        && name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"._+-".contains(&byte))
}

fn npm_id(name: &str) -> bool {
    if let Some(scoped) = name.strip_prefix('@') {
        scoped
            .split_once('/')
            .is_some_and(|(scope, name)| simple_id(scope) && simple_id(name))
    } else {
        simple_id(name)
    }
}

pub fn uninstall(manager: &str, name: &str, kind: Option<&str>) -> Result<()> {
    let valid = match manager {
        "npm" => npm_id(name),
        "brew" if name.matches('/').count() == 2 => name.split('/').all(simple_id),
        _ => simple_id(name),
    };
    if !valid || kind.is_some_and(|kind| manager != "brew" || !matches!(kind, "formula" | "cask")) {
        return Err("Choose a valid package ID and package type from the inventory.".into());
    }
    let matches = |item: &Package| item.name == name && kind.is_none_or(|kind| kind == item.kind);
    let items: Vec<_> = packages(manager)?.into_iter().filter(matches).collect();
    let [item] = items.as_slice() else {
        return Err(
            "Package missing or ambiguous. For Homebrew, specify --kind formula or cask.".into(),
        );
    };
    let mut args = vec!["uninstall"];
    match (manager, item.kind) {
        ("npm", _) => args.push("--global"),
        ("brew", "formula") => args.push("--formula"),
        ("brew", "cask") => args.push("--cask"),
        _ => {}
    }
    args.push(name);
    if !crate::confirm(
        &format!("Run {manager} {:?}? Removal may affect other tools.", args),
        "yes",
    )? {
        return Ok(());
    }
    if !packages(manager)?.contains(item) {
        return Err(
            "The installed package changed. Refresh the inventory before removing it.".into(),
        );
    }
    invoke(&executable(manager)?, &args, None)
}

fn invoke(path: &Path, args: &[&str], directory: Option<&Path>) -> Result<()> {
    let mut command = Command::new(path);
    command.args(args);
    if let Some(directory) = directory {
        command.current_dir(directory);
    }
    let status = command.status()?;
    if !status.success() {
        return Err(format!("{path:?} exited with {status}.").into());
    }
    Ok(())
}

const PYTHON_INVENTORY: &str = "
import json, sys, site, importlib.metadata as m
print(json.dumps([[p.metadata.get('Name'), p.version or '', str(p.locate_file('')),
                   [e.name for e in p.entry_points if e.group == 'console_scripts']]
  for p in m.distributions(path=list(dict.fromkeys(sys.path + [site.getusersitepackages()])))
  if p.metadata.get('Name')]))
";

type Library = (String, String, String, Vec<String>);

fn python_libraries() -> Result<(PathBuf, Vec<Library>)> {
    let apps = executable_names();
    let choices = if cfg!(windows) {
        ["python", "py", "python3"]
    } else {
        ["python3", "python", "py"]
    };
    let mut failures = Vec::new();
    for name in choices {
        let Some(python) = apps.get(name) else {
            continue;
        };
        match output(python, &["-I", "-c", PYTHON_INVENTORY])
            .and_then(|data| Ok(serde_json::from_str::<Vec<Library>>(&data)?))
        {
            Ok(libraries) => return Ok((python.clone(), libraries)),
            Err(error) => failures.push(format!("{name}: {error}")),
        }
    }
    if failures.is_empty() {
        Err("Python is not on PATH.".into())
    } else {
        Err(format!(
            "No usable Python interpreter on PATH. {}",
            failures.join("; ")
        )
        .into())
    }
}

fn node_libraries() -> Result<(PathBuf, Vec<Library>)> {
    let cwd = env::current_dir()?;
    let modules = cwd
        .ancestors()
        .map(|path| path.join("node_modules"))
        .find(|path| path.is_dir())
        .ok_or("Run from a Node.js project containing node_modules.")?;
    let mut entries = Vec::new();
    for entry in fs::read_dir(&modules)?.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if name.starts_with('@') {
            if let Ok(children) = fs::read_dir(entry.path()) {
                entries.extend(children.flatten().map(|child| child.path()));
            }
        } else if !name.starts_with('.') {
            entries.push(entry.path());
        }
    }
    let libraries = entries
        .into_iter()
        .filter_map(|path| {
            let manifest: Value =
                serde_json::from_slice(&fs::read(path.join("package.json")).ok()?).ok()?;
            let name = manifest["name"].as_str()?;
            let commands = match &manifest["bin"] {
                Value::Object(entries) => entries.keys().cloned().collect(),
                Value::String(_) => vec![name.rsplit('/').next()?.to_owned()],
                _ => Vec::new(),
            };
            Some((
                name.to_owned(),
                manifest["version"].as_str().unwrap_or("").to_owned(),
                path.to_str()?.to_owned(),
                commands,
            ))
        })
        .collect();
    Ok((modules, libraries))
}

fn libraries(ecosystem: &str, query: &str) -> Result<(PathBuf, Vec<Library>)> {
    let (source, mut libraries) = match ecosystem {
        "python" => python_libraries()?,
        "npm" => node_libraries()?,
        _ => return Err("Choose python or npm.".into()),
    };
    let query = query.to_lowercase();
    libraries.retain(|(name, _, _, _)| name.to_lowercase().contains(&query));
    libraries.sort();
    libraries.dedup();
    Ok((source, libraries))
}

fn related_usage(scripts: &[String], records: &HashMap<String, Option<i64>>) -> String {
    scripts
        .iter()
        .map(|script| command_key(script))
        .filter(|key| records.contains_key(key))
        .max_by_key(|key| records[key])
        .map(|name| format!("{name:?}: {}", usage(&name, records)))
        .unwrap_or_else(|| "Unknown".into())
}

pub fn show_libraries(ecosystem: &str, query: &str, limit: usize) -> Result<()> {
    let (source, libraries) = libraries(ecosystem, query)?;
    let records = read_history();
    println!("Environment: {source:?}");
    println!(
        "{:26} {:12} {:25} Location",
        "Library", "Version", "Related CLI history (UTC)"
    );
    for (name, version, path, scripts) in libraries.iter().take(limit) {
        println!(
            "{name:26?} {version:12?} {:25} {path:?}",
            related_usage(scripts, &records)
        );
    }
    if libraries.len() > limit {
        println!(
            "Showing {limit} of {}. Use the libraries command to show all.",
            libraries.len()
        );
    }
    Ok(())
}

const VERIFY_PIP: &str = include_str!("verify_pip.py");
const PIP_ENTRY: &str = "import runpy,sys; sys.path = [p for p in sys.path if p]; runpy.run_module('pip', run_name='__main__')";

fn verify_pip(python: &Path, item: &Library) -> Result<()> {
    let (name, version, location, _) = item;
    if !simple_id(name) {
        return Err("Invalid Python distribution name.".into());
    }
    let result = output(python, &["-E", "-c", VERIFY_PIP, name, version, location])?;
    if !serde_json::from_str::<bool>(&result)? {
        return Err("Only verified pip libraries in your user installation or virtual environment can be removed here.".into());
    }
    Ok(())
}

fn npm_project(modules: &Path, item: &Library) -> Result<PathBuf> {
    let (name, _, location, _) = item;
    let physical = dunce::canonicalize(modules)?;
    if !npm_id(name) || modules != physical || dunce::canonicalize(location)? != physical.join(name)
    {
        return Err(
            "Linked libraries or projects must be managed with their original installer.".into(),
        );
    }
    let project = modules.parent().ok_or("Invalid npm project location.")?;
    let manifest = fs::read_to_string(project.join("package.json"))?;
    let data: Value = serde_json::from_str(manifest.trim_start_matches('\u{feff}'))?;
    if ![
        "dependencies",
        "devDependencies",
        "optionalDependencies",
        "peerDependencies",
    ]
    .iter()
    .any(|section| data[*section].get(name).is_some())
    {
        return Err(
            "This library is not a direct dependency in this project's package.json.".into(),
        );
    }
    Ok(project.to_path_buf())
}

fn remove_library(ecosystem: &str, source: &Path, item: &Library) -> Result<()> {
    let (name, version, location, _) = item;
    if ecosystem == "python" {
        verify_pip(source, item)?;
        if !crate::confirm(&format!("Uninstall {name:?} ({version}) from {location:?} with pip? Other tools may depend on it."), "yes")? {
            return Ok(());
        }
        verify_pip(source, item)?;
        invoke(
            source,
            &["-E", "-c", PIP_ENTRY, "uninstall", "--yes", name],
            None,
        )?;
    } else {
        let project = npm_project(source, item)?;
        if !crate::confirm(&format!("Uninstall {name:?} ({version}) from {project:?}? npm will update the project dependencies and lockfile."), "yes")? {
            return Ok(());
        }
        npm_project(source, item)?;
        let (current, items) = node_libraries()?;
        if current != source || !items.contains(item) {
            return Err(
                "The selected library changed. Review the latest inventory before removing it."
                    .into(),
            );
        }
        // Explicit options outrank user npmrc and environment defaults; the
        // relative prefix is resolved inside the verified project directory.
        invoke(
            &executable("npm")?,
            &["uninstall", "--global=false", "--prefix", ".", name],
            Some(&project),
        )?;
    }
    println!("Removed {name:?}.");
    Ok(())
}

pub fn browse_packages() -> Result<()> {
    let names = managers();
    let Some(manager) = crate::choose(
        "Installed packages",
        "Choose the tool that installed the package.",
        &names,
        |name| (*name).to_owned(),
    )?
    else {
        return Ok(());
    };
    let entries = packages(manager)?;
    if let Some(item) = crate::choose(
        "Packages",
        "Select an item to review its uninstall command.",
        &entries,
        |item| format!("{:?}  {}  {}", item.name, item.version, item.kind),
    )? {
        uninstall(
            manager,
            &item.name,
            (!item.kind.is_empty()).then_some(item.kind),
        )?;
    }
    Ok(())
}

pub fn browse_libraries() -> Result<()> {
    let ecosystems = [
        ("python", "Python environment on PATH"),
        ("npm", "Current Node.js project"),
    ];
    let Some((ecosystem, _)) = crate::choose(
        "Libraries",
        "Choose a library environment.",
        &ecosystems,
        |item| item.1.to_owned(),
    )?
    else {
        return Ok(());
    };
    let Some(query) = crate::prompt("Filter by library name [all] > ")? else {
        return Ok(());
    };
    let (source, items) = libraries(ecosystem, &query)?;
    let records = read_history();
    if let Some(item) = crate::choose(
        "Installed libraries",
        "Select a library to review its location and removal options.",
        &items,
        |(name, version, _, scripts)| {
            format!(
                "{name:?}  {version:?}  |  {}",
                related_usage(scripts, &records)
            )
        },
    )? {
        let (name, version, location, scripts) = item;
        let manager = if *ecosystem == "python" { "pip" } else { "npm" };
        let description = format!(
            "Library: {name:?} {version:?}\nLocation: {location:?}\nRelated CLI history: {}",
            related_usage(scripts, &records)
        );
        if crate::choose(
            "Library details",
            &description,
            &[format!("Review removal with {manager}")],
            Clone::clone,
        )?
        .is_some()
        {
            remove_library(ecosystem, &source, item)?;
        }
    }
    Ok(())
}

pub fn browse_apps() -> Result<()> {
    let Some(query) = crate::prompt("Filter CLI apps by name [all] > ")? else {
        return Ok(());
    };
    let records = read_history();
    let query = query.to_lowercase();
    let mut entries: Vec<_> = executable_names()
        .into_iter()
        .filter(|(name, _)| name.to_lowercase().contains(&query))
        .collect();
    entries.sort_by_key(|(name, _)| {
        (
            !records.contains_key(name),
            std::cmp::Reverse(records.get(name).copied().flatten()),
            name.clone(),
        )
    });
    if let Some((name, path)) = crate::choose(
        "CLI apps",
        "Select an executable to review its path and removal options.",
        &entries,
        |(name, _)| format!("{name:?}  |  {}", usage(name, &records)),
    )? {
        let mut options = vec![(false, "Find the app in its package manager")];
        if crate::cleanup::personal_app(path)? {
            options.insert(0, (true, "Move this standalone executable to quarantine"));
        }
        let description = format!(
            "Executable: {path:?}\nLast recorded launch (UTC): {}",
            usage(name, &records)
        );
        match crate::choose("CLI app details", &description, &options, |item| {
            item.1.to_owned()
        })? {
            Some((true, _)) if crate::cleanup::personal_app(path)? => {
                crate::cleanup::quarantine(path, false)?
            }
            Some((true, _)) => {
                return Err("This executable is no longer eligible for quarantine.".into())
            }
            Some((false, _)) => browse_packages()?,
            None => {}
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn uses_latest_saved_timestamp_without_inventing_dates() {
        let mut records = HashMap::new();
        parse_history("bash", "#1700000000\ngit status\n", &mut records);
        parse_history("zsh", ": 1700000123:0;git diff\n", &mut records);
        parse_history("plain", "git log\nnpm list\n", &mut records);
        parse_history("fish", "- cmd: node -v\n  when: 1700000234\n", &mut records);
        assert_eq!(records.get("git"), Some(&Some(1700000123)));
        assert_eq!(records.get("node"), Some(&Some(1700000234)));
        assert_eq!(usage("npm", &records), "Seen (date unknown)");
    }
}
