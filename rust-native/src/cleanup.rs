use crate::{confirm, home, scan, Result};
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io;
use std::path::{Component, Path, PathBuf};

const VAULT: &str = ".cli-sweep-quarantine";

pub fn inside_home(base: &Path, path: &Path) -> Result<PathBuf> {
    let path = if let Ok(suffix) = path.strip_prefix("~") {
        base.join(suffix)
    } else if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()?.join(path)
    };
    let relative = path
        .strip_prefix(base)
        .map_err(|_| "Choose a path inside your home folder.")?;
    if relative.as_os_str().is_empty() {
        return Err("Choose an item inside your home folder.".into());
    }
    let mut current = base.to_path_buf();
    for part in relative.components() {
        let Component::Normal(part) = part else {
            return Err("Paths with parent components are excluded.".into());
        };
        current.push(part);
        match fs::symlink_metadata(&current) {
            Ok(info) if scan::linked(&info) => {
                return Err("Symbolic links and junctions are excluded.".into())
            }
            Ok(_) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(current)
}

fn vault(base: &Path) -> Result<PathBuf> {
    inside_home(base, &base.join(VAULT))
}

fn private_directory(path: &Path) -> io::Result<()> {
    let mut builder = DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)
}

fn lock_vault(root: &Path) -> Result<File> {
    let path = root.join(".native-lock");
    // Open the lock without following a symlink or Windows reparse point.
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW).mode(0o600);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        options.custom_flags(0x0020_0000);
    }
    let file = options.open(path)?;
    if !file.metadata()?.is_file() || scan::linked(&file.metadata()?) {
        return Err("Invalid quarantine lock file.".into());
    }
    file.try_lock()
        .map_err(|_| "Another installation of CLI Sweep is using quarantine.")?;
    Ok(file)
}

fn removable(base: &Path, root: &Path, path: &Path, hidden_only: bool) -> Result<PathBuf> {
    let path = inside_home(base, path)?;
    if path.starts_with(root) || root.starts_with(&path) {
        return Err("Use the quarantine menu for this path.".into());
    }
    let info = fs::symlink_metadata(&path)?;
    if !(info.is_file() || info.is_dir()) || (hidden_only && !scan::hidden(&path, &info)) {
        return Err("Choose an eligible regular file or directory.".into());
    }
    Ok(path)
}

pub fn quarantine(path: &Path, hidden_only: bool) -> Result<()> {
    remove(path, hidden_only, false)
}

pub fn delete(path: &Path, hidden_only: bool) -> Result<()> {
    remove(path, hidden_only, true)
}

fn remove(path: &Path, hidden_only: bool, permanent: bool) -> Result<()> {
    let base = home()?;
    let root = vault(&base)?;
    let path = removable(&base, &root, path, hidden_only)?;
    let (message, word) = if permanent {
        (
            format!("Permanently delete {path:?}? This cannot be restored."),
            "delete",
        )
    } else {
        (format!("Move {path:?} to quarantine? You can restore it later. This does not free disk space yet."), "yes")
    };
    if !confirm(&message, word)? {
        return Ok(());
    }
    match private_directory(&root) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists && root.is_dir() => {}
        Err(error) => return Err(error.into()),
    }
    let _guard = lock_vault(&root)?;
    let path = removable(&base, &root, &path, hidden_only)?;
    let id = uuid::Uuid::new_v4().simple().to_string();
    let entry = root.join(&id);
    let original = path.to_str().ok_or("This path is not valid UTF-8.")?;
    let metadata = serde_json::to_vec(original)?;
    private_directory(&entry)?;
    let record = entry.join("original.json");
    let payload = entry.join("payload");
    if let Err(error) = fs::write(&record, metadata).and_then(|()| fs::rename(&path, &payload)) {
        let _ = fs::remove_file(record);
        let _ = fs::remove_dir(&entry);
        return Err(format!("Could not move {path:?} to quarantine: {error}").into());
    }
    if permanent {
        if let Err(error) = purge_payload(&payload) {
            return Err(format!(
                "Deletion stopped: {error}. Check quarantine entry {id:?} for any remaining files."
            )
            .into());
        }
        clear_record(&entry)?;
        println!("Permanently deleted {path:?}.");
    } else {
        println!("Quarantined as {id}. Use Manage quarantined files to restore or delete it.");
    }
    Ok(())
}

fn purge_payload(payload: &Path) -> io::Result<()> {
    if fs::symlink_metadata(payload)?.is_dir() {
        fs::remove_dir_all(payload)
    } else {
        fs::remove_file(payload)
    }
}

fn clear_record(directory: &Path) -> io::Result<()> {
    fs::remove_file(directory.join("original.json"))?;
    fs::remove_dir(directory)
}

pub fn cache(name: &str, permanent: bool) -> Result<()> {
    let relative = scan::caches()
        .iter()
        .find(|(label, _)| *label == name)
        .map(|(_, relative)| *relative)
        .ok_or("Unknown cache. Run scan --kind cache to see available caches.")?;
    remove(&home()?.join(relative), false, permanent)
}

fn valid_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn entry(base: &Path, root: &Path, id: &str) -> Result<(PathBuf, PathBuf)> {
    if !valid_id(id) {
        return Err("Choose a quarantine ID from the staged list.".into());
    }
    let directory = root.join(id);
    let record = inside_home(base, &directory.join("original.json"))?;
    let payload = inside_home(base, &directory.join("payload"))?;
    if !fs::symlink_metadata(&record)?.is_file() {
        return Err("Invalid quarantine record.".into());
    }
    let target: String = serde_json::from_reader(File::open(record)?)?;
    let target = PathBuf::from(target);
    if !target.is_absolute() {
        return Err("Quarantine record has an invalid original path.".into());
    }
    // A linked or missing original parent must not prevent listing or purging.
    let info = fs::symlink_metadata(&payload)?;
    if !info.is_file() && !info.is_dir() {
        return Err("Invalid quarantined item.".into());
    }
    Ok((target, payload))
}

pub fn staged() -> Result<Vec<(String, PathBuf)>> {
    let base = home()?;
    let root = vault(&base)?;
    if !root.exists() {
        return Ok(Vec::new());
    }
    let mut items = Vec::new();
    for path in fs::read_dir(&root)?.flatten() {
        let name = path.file_name();
        let Some(id) = name.to_str().filter(|id| valid_id(id)) else {
            continue;
        };
        match entry(&base, &root, id) {
            Ok((target, _)) => items.push((id.to_owned(), target)),
            Err(error) => eprintln!("Skipped quarantine ID {id}: {error}"),
        }
    }
    items.sort_by(|left, right| left.1.cmp(&right.1));
    Ok(items)
}

pub fn finish(id: &str, purge: bool) -> Result<()> {
    let base = home()?;
    let root = vault(&base)?;
    let (original, _) = entry(&base, &root, id)?;
    if purge
        && !confirm(
            &format!("Permanently delete the quarantined item from {original:?}?"),
            "delete",
        )?
    {
        return Ok(());
    }
    let _guard = lock_vault(&root)?;
    let (target, payload) = entry(&base, &root, id)?;
    if target != original {
        return Err("The quarantine record changed. Review the updated entry.".into());
    }
    if purge {
        purge_payload(&payload)?;
        println!("Permanently deleted {target:?}.");
    } else {
        let target = inside_home(&base, &target)?;
        if target.starts_with(&root) || root.starts_with(&target) {
            return Err("Invalid original location for a quarantined item.".into());
        }
        rename_new(&payload, &target).map_err(|error| {
            if error.kind() == io::ErrorKind::AlreadyExists {
                io::Error::new(
                    error.kind(),
                    "The original location is occupied. Move that item aside before restoring.",
                )
            } else {
                error
            }
        })?;
        println!("Restored {target:?}.");
    }
    Ok(clear_record(&root.join(id))?)
}

#[cfg(unix)]
fn rename_new(source: &Path, target: &Path) -> io::Result<()> {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;
    let source = CString::new(source.as_os_str().as_bytes())?;
    let target = CString::new(target.as_os_str().as_bytes())?;
    // Both strings are NUL-terminated and live through the OS call.
    #[cfg(target_os = "linux")]
    let result = unsafe {
        libc::syscall(
            libc::SYS_renameat2,
            libc::AT_FDCWD,
            source.as_ptr(),
            libc::AT_FDCWD,
            target.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    };
    #[cfg(target_os = "macos")]
    let result = unsafe { libc::renamex_np(source.as_ptr(), target.as_ptr(), libc::RENAME_EXCL) };
    if result == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

#[cfg(windows)]
fn rename_new(source: &Path, target: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn MoveFileW(existing: *const u16, destination: *const u16) -> i32;
    }
    let wide = |path: &Path| {
        path.as_os_str()
            .encode_wide()
            .chain([0])
            .collect::<Vec<_>>()
    };
    let (source, target) = (wide(source), wide(target));
    // MoveFileW fails when destination exists, including an empty directory.
    if unsafe { MoveFileW(source.as_ptr(), target.as_ptr()) } != 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

pub fn personal_app(path: &Path) -> Result<bool> {
    let base = home()?;
    let eligible_parent = path
        .parent()
        .is_some_and(|parent| parent == base.join("bin") || parent == base.join(".local/bin"));
    Ok(eligible_parent && inside_home(&base, path).is_ok_and(|path| path.is_file()))
}
