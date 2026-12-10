use crate::{cleanup, display_size, home, Result};
use chrono::{DateTime, Utc};
use std::fs::{self, Metadata};
use std::path::{Path, PathBuf};

#[cfg(windows)]
pub fn linked(metadata: &Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    metadata.file_attributes() & 0x400 != 0
}

#[cfg(not(windows))]
pub fn linked(metadata: &Metadata) -> bool {
    metadata.file_type().is_symlink()
}

pub fn hidden(path: &Path, metadata: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if metadata.file_attributes() & 2 != 0 {
            return true;
        }
    }
    let _ = metadata;
    path.file_name()
        .is_some_and(|name| name.to_string_lossy().starts_with('.'))
}

pub fn size(path: &Path) -> (u64, bool) {
    let mut total = 0u64;
    let mut partial = false;
    let mut pending = vec![path.to_path_buf()];
    while let Some(path) = pending.pop() {
        match fs::symlink_metadata(&path) {
            Ok(info) if !linked(&info) && info.is_dir() => match fs::read_dir(path) {
                Ok(entries) => {
                    for entry in entries {
                        match entry {
                            Ok(entry) => pending.push(entry.path()),
                            Err(_) => partial = true,
                        }
                    }
                }
                Err(_) => partial = true,
            },
            Ok(info) if !linked(&info) && info.is_file() => {
                total = total.saturating_add(info.len())
            }
            Ok(_) => {}
            Err(_) => partial = true,
        }
    }
    (total, partial)
}

pub fn caches() -> &'static [(&'static str, &'static str)] {
    if cfg!(windows) {
        &[
            ("npm", "AppData/Local/npm-cache/_cacache"),
            ("pip", "AppData/Local/pip/Cache"),
            ("go-build", "AppData/Local/go-build"),
        ]
    } else if cfg!(target_os = "macos") {
        &[
            ("npm", ".npm/_cacache"),
            ("pip", "Library/Caches/pip"),
            ("homebrew", "Library/Caches/Homebrew"),
            ("go-build", "Library/Caches/go-build"),
        ]
    } else {
        &[
            ("npm", ".npm/_cacache"),
            ("pip", ".cache/pip"),
            ("homebrew", ".cache/Homebrew"),
            ("go-build", ".cache/go-build"),
        ]
    }
}

pub struct Item {
    pub bytes: u64,
    pub partial: bool,
    pub date: String,
    pub kind: String,
    pub path: PathBuf,
}

pub fn scan(kind: &str, root: Option<&Path>) -> Result<Vec<Item>> {
    let base = home()?;
    let root = match root {
        Some(path) if path != base && path != Path::new("~") => cleanup::inside_home(&base, path)?,
        _ => base.clone(),
    };
    let mut entries = Vec::new();
    if matches!(kind, "hidden" | "all") {
        entries.extend(fs::read_dir(&root)?.filter_map(|entry| {
            let path = entry.ok()?.path();
            let info = fs::symlink_metadata(&path).ok()?;
            (hidden(&path, &info) && !linked(&info) && path.file_name()? != ".cli-sweep-quarantine")
                .then_some((path, "hidden".into()))
        }));
    }
    if matches!(kind, "cache" | "all") {
        entries.extend(caches().iter().filter_map(|&(name, relative)| {
            let path = cleanup::inside_home(&base, &base.join(relative)).ok()?;
            fs::symlink_metadata(&path).ok()?;
            Some((path, format!("cache/{name}")))
        }));
    }
    let mut rows: Vec<_> = entries
        .into_iter()
        .map(|(path, kind)| {
            let (bytes, partial) = size(&path);
            let date = fs::symlink_metadata(&path)
                .and_then(|metadata| metadata.modified())
                .map(|time| DateTime::<Utc>::from(time).format("%Y-%m-%d").to_string())
                .unwrap_or_else(|_| "-".to_owned());
            Item {
                bytes,
                partial,
                date,
                kind,
                path,
            }
        })
        .collect();
    rows.sort_by(|left, right| {
        right
            .bytes
            .cmp(&left.bytes)
            .then_with(|| left.path.cmp(&right.path))
    });
    Ok(rows)
}

pub fn show(kind: &str, root: Option<&Path>, limit: usize) -> Result<()> {
    if limit == 0 {
        return Err("Scan limit must be greater than zero.".into());
    }
    let rows = scan(kind, root)?;
    println!("{:>11}  {:12}  {:14}  Path", "Size", "Modified UTC", "Kind");
    for item in rows.iter().take(limit) {
        let status = if item.partial { " (partial)" } else { "" };
        println!(
            "{:>11}  {:12}  {:14}  {:?}{status}",
            display_size(item.bytes),
            item.date,
            item.kind,
            item.path
        );
    }
    if rows.is_empty() {
        println!("No matching items.");
    }
    println!("Directory sizes are estimates. Hidden folders and cache totals can overlap.");
    println!("Open the CLI Sweep menu to select a result and see its delete options.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ignores_missing_entries_and_measures_regular_files() {
        let path = std::env::temp_dir().join(format!("cli-sweep-native-{}", uuid::Uuid::new_v4()));
        fs::write(&path, b"fixture").unwrap();
        assert_eq!(size(&path), (7, false));
        fs::remove_file(&path).unwrap();
        assert_eq!(size(&path), (0, true));
    }
}
