use std::fs;
use std::path::Path;
use std::process::{Command, Output};

fn run(home: &Path, args: &[&str]) -> Output {
    let key = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
    Command::new(env!("CARGO_BIN_EXE_cli-sweep"))
        .env(key, home)
        .args(args)
        .output()
        .unwrap()
}

#[test]
fn restores_legacy_quarantine_without_overwriting_existing_file() {
    let root = std::env::temp_dir().join(format!("cli-sweep-test-{}", uuid::Uuid::new_v4()));
    let id = "0123456789abcdef0123456789abcdef";
    let staged = root.join(".cli-sweep-quarantine").join(id);
    fs::create_dir_all(&staged).unwrap();
    let root = dunce::canonicalize(root).unwrap();
    let original = root.join(".old");
    fs::write(staged.join("payload"), "legacy contents").unwrap();
    fs::write(
        staged.join("original.json"),
        serde_json::to_vec(original.to_str().unwrap()).unwrap(),
    )
    .unwrap();
    let listed = run(&root, &["staged"]);
    assert!(listed.status.success());
    assert!(String::from_utf8_lossy(&listed.stdout).contains(id));

    fs::write(&original, "new contents").unwrap();
    let conflict = run(&root, &["restore", id]);
    assert!(!conflict.status.success());
    assert_eq!(fs::read_to_string(&original).unwrap(), "new contents");
    assert!(staged.join("payload").exists());

    fs::remove_file(&original).unwrap();
    let restored = run(&root, &["restore", id]);
    assert!(
        restored.status.success(),
        "{}",
        String::from_utf8_lossy(&restored.stderr)
    );
    assert_eq!(fs::read_to_string(original).unwrap(), "legacy contents");
    assert!(!staged.exists());
    fs::remove_dir_all(&root).unwrap();
}

#[test]
fn direct_delete_needs_a_terminal_and_leaves_files_intact() {
    let root = std::env::temp_dir().join(format!("cli-sweep-test-{}", uuid::Uuid::new_v4()));
    fs::create_dir_all(&root).unwrap();
    let root = dunce::canonicalize(root).unwrap();
    let hidden = root.join(".keep");
    fs::write(&hidden, "keep this").unwrap();
    let denied = run(&root, &["delete", hidden.to_str().unwrap()]);
    assert!(!denied.status.success());
    assert!(String::from_utf8_lossy(&denied.stderr).contains("interactive terminal"));
    assert_eq!(fs::read_to_string(&hidden).unwrap(), "keep this");
    assert!(!root.join(".cli-sweep-quarantine").exists());
    fs::remove_dir_all(&root).unwrap();
}
