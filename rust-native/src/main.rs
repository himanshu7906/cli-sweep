use std::env;
use std::io::{self, IsTerminal, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

mod cleanup;
#[cfg(windows)]
mod install_windows;
mod inventory;
mod scan;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn home() -> Result<PathBuf> {
    let var = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
    let path = PathBuf::from(env::var_os(var).ok_or("Home folder is unavailable.")?);
    Ok(dunce::canonicalize(path)?)
}

fn display_size(bytes: u64) -> String {
    let mut size = bytes as f64;
    for unit in ["B", "KiB", "MiB", "GiB", "TiB"] {
        if size < 1024.0 || unit == "TiB" {
            return format!("{size:.1} {unit}");
        }
        size /= 1024.0;
    }
    unreachable!()
}

fn prompt(label: &str) -> Result<Option<String>> {
    print!("{label}");
    io::stdout().flush()?;
    let mut line = String::new();
    if io::stdin().read_line(&mut line)? == 0 {
        return Ok(None);
    }
    Ok(Some(line.trim().to_owned()))
}

fn confirm(message: &str, word: &str) -> Result<bool> {
    if !io::stdin().is_terminal() {
        return Err("This action requires an interactive terminal.".into());
    }
    println!("\n{message}");
    let answer = prompt(&format!(
        "Type {word:?} to continue, or press Enter to cancel > "
    ))?;
    let accepted = answer.as_deref() == Some(word);
    if !accepted {
        println!("Cancelled. No changes made.");
    }
    Ok(accepted)
}

fn color(text: &str, style: &str) -> String {
    let windows_vt = !cfg!(windows)
        || env::var_os("WT_SESSION").is_some()
        || env::var_os("TERM_PROGRAM").is_some();
    if io::stdout().is_terminal()
        && windows_vt
        && env::var_os("NO_COLOR").is_none()
        && env::var("TERM").as_deref() != Ok("dumb")
    {
        format!("\x1b[{style}m{text}\x1b[0m")
    } else {
        text.to_owned()
    }
}

fn terminal_width() -> usize {
    terminal_size::terminal_size()
        .map_or(80, |(width, _)| usize::from(width.0))
        .clamp(20, 86)
}

fn fit(text: &str, width: usize) -> String {
    use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};
    if text.width() <= width {
        return text.to_owned();
    }
    let mut available = width.saturating_sub(3);
    let mut clipped = String::new();
    for char in text.chars() {
        let cells = char.width().unwrap_or(0);
        if cells > available {
            break;
        }
        clipped.push(char);
        available -= cells;
    }
    clipped.push_str("...");
    clipped
}

fn panel(title: &str, detail: &str, width: usize) -> [String; 4] {
    use unicode_width::UnicodeWidthStr;
    let row = |text: &str, bold| {
        let text = fit(text, width - 4);
        let padding = " ".repeat(width - 4 - text.width());
        let payload = if bold { color(&text, "1;36") } else { text };
        format!(
            "{} {payload}{padding} {}",
            color("│", "36"),
            color("│", "36")
        )
    };
    let border = "─".repeat(width - 2);
    [
        color(&format!("╭{border}╮"), "36"),
        row(title, true),
        row(detail, false),
        color(&format!("╰{border}╯"), "36"),
    ]
}

fn header(title: &str, description: &str) {
    println!();
    let width = terminal_width();
    let title = format!("CLI SWEEP  /  {title}");
    for row in panel(&title, "", width)
        .into_iter()
        .enumerate()
        .filter_map(|(i, row)| (i != 2).then_some(row))
    {
        println!("{row}");
    }
    for line in description.lines() {
        println!("  {line}");
    }
    println!();
}

fn menu_cards(labels: &[String], width: usize) {
    let columns = if width >= 72 { 2 } else { 1 };
    let card_width = (width - (columns - 1) * 2) / columns;
    for (row, group) in labels.chunks(columns).enumerate() {
        let cards: Vec<_> = group
            .iter()
            .enumerate()
            .map(|(column, label)| {
                let (title, detail) = label.split_once('\n').unwrap_or((label, ""));
                let number = row * columns + column + 1;
                panel(&format!("[{number}] {title}"), detail.trim(), card_width)
            })
            .collect();
        for line in 0..4 {
            let joined = cards
                .iter()
                .map(|card| card[line].as_str())
                .collect::<Vec<_>>()
                .join("  ");
            println!("{joined}");
        }
    }
}

fn choose<'a, T>(
    title: &str,
    description: &str,
    items: &'a [T],
    label: impl Fn(&T) -> String,
) -> Result<Option<&'a T>> {
    const PAGE: usize = 8;
    header(title, description);
    if items.is_empty() {
        println!("  No matching items.");
        return Ok(None);
    }
    let mut start = 0;
    loop {
        let end = (start + PAGE).min(items.len());
        if title == "Main menu" {
            let labels: Vec<_> = items[start..end].iter().map(&label).collect();
            menu_cards(&labels, terminal_width());
        } else {
            for (index, item) in items[start..end].iter().enumerate() {
                println!(
                    "  {} {}",
                    color(&format!("[{}]", index + 1), "1;36"),
                    label(item)
                );
            }
        }
        println!();
        let footer = format!(
            "  {}{}{}",
            if title == "Main menu" {
                "0 Exit"
            } else {
                "0 Back"
            },
            if start > 0 { "  |  P Previous" } else { "" },
            if end < items.len() { "  |  N Next" } else { "" }
        );
        println!("{}", color(&footer, "36"));
        if items.len() > PAGE {
            println!("  Showing {}–{} of {}", start + 1, end, items.len());
        }
        loop {
            match prompt("  Select [0] > ")?.as_deref() {
                Some("" | "0" | "b" | "back") | None => return Ok(None),
                Some("n" | "N") if end < items.len() => {
                    start = end;
                    break;
                }
                Some("p" | "P") if start > 0 => {
                    start -= PAGE;
                    break;
                }
                Some(text) => {
                    if let Some(index) = text
                        .parse::<usize>()
                        .ok()
                        .filter(|n| (1..=end - start).contains(n))
                    {
                        return Ok(items.get(start + index - 1));
                    }
                    println!("  Choose one of the shown numbers or page controls.");
                }
            }
        }
    }
}

fn browse_files() -> Result<()> {
    let options = [
        ("home", "Scan my home folder for hidden items"),
        ("folder", "Scan another folder inside my home folder"),
        ("cache", "Show common developer caches"),
    ];
    let Some((kind, _)) = choose("Find files", "Scans only read files.", &options, |item| {
        item.1.to_owned()
    })?
    else {
        return Ok(());
    };
    let root = if *kind == "folder" {
        let Some(root) = prompt("Paste a folder path, or press Enter to go back > ")? else {
            return Ok(());
        };
        if root.is_empty() {
            return Ok(());
        }
        Some(PathBuf::from(root.trim_matches('"')))
    } else {
        None
    };
    let items = scan::scan(
        if *kind == "cache" { "cache" } else { "hidden" },
        root.as_deref(),
    )?;
    let largest = items.first().map_or(0, |item| item.bytes);
    if let Some(item) = choose(
        "Scan results",
        "Select an item by number to quarantine or delete it. Size bars compare it with the largest result.",
        &items,
        |item| {
            let filled = if largest == 0 {
                0
            } else {
                (u128::from(item.bytes) * 10).div_ceil(u128::from(largest)) as usize
            };
            let bar = format!("{}{}", "#".repeat(filled), ".".repeat(10 - filled));
            let name = item.path.file_name().unwrap_or_default();
            let partial = if item.partial { " (partial)" } else { "" };
            format!(
                "{:>10}  [{}]  {}  {name:?}{partial}",
                display_size(item.bytes),
                color(&bar, "36"),
                item.date
            )
        },
    )? {
        let description = format!(
            "Path: {:?}\nEstimated size: {}\nModified (UTC): {}",
            item.path,
            display_size(item.bytes),
            item.date
        );
        let actions = ["Move to quarantine (can be restored)", "Delete and free space (permanent)"];
        match choose("File actions", &description, &actions, |text| (*text).to_owned())? {
            Some(action) if *action == actions[0] => cleanup::quarantine(&item.path, *kind != "cache")?,
            Some(_) => cleanup::delete(&item.path, *kind != "cache")?,
            None => {}
        }
    }
    Ok(())
}

fn browse_quarantine() -> Result<()> {
    let entries = cleanup::staged()?;
    if let Some((id, path)) = choose(
        "Quarantine",
        "Choose an item to restore it or free its disk space.",
        &entries,
        |(_, path)| format!("{path:?}"),
    )? {
        let choices = [
            (false, "Restore to the original path"),
            (true, "Permanently delete to free space"),
        ];
        if let Some((purge, _)) = choose(
            "Review quarantined file",
            &format!("Original path: {path:?}"),
            &choices,
            |item| item.1.to_owned(),
        )? {
            cleanup::finish(id, *purge)?;
        }
    }
    Ok(())
}

fn locate_menu() -> Result<()> {
    if let Some(command) = prompt("Command name > ")?.filter(|name| !name.is_empty()) {
        inventory::locate(&command)?;
    }
    Ok(())
}

fn getting_started() -> Result<()> {
    header("Getting started", "Use file and app scans to review locations and sizes.\nQuarantine lets you restore a moved file. Purge permanently deletes it.\nUninstall tools and libraries through their package manager.\nLast launch comes from saved shell history and may not have a date.");
    Ok(())
}

fn menu() -> Result<()> {
    type Action = fn() -> Result<()>;
    let actions: [(&str, &str, Action); 7] = [
        (
            "Find large files and caches",
            "Compare sizes and review hidden files.",
            browse_files,
        ),
        (
            "Review installed packages",
            "Uninstall through a package manager.",
            inventory::browse_packages,
        ),
        (
            "Find where a command is installed",
            "Look up the executable on PATH.",
            locate_menu,
        ),
        (
            "Manage quarantined files",
            "Restore a file or reclaim disk space.",
            browse_quarantine,
        ),
        (
            "Help and getting started",
            "Learn where to begin and how removal works.",
            getting_started,
        ),
        (
            "Browse CLI apps",
            "See executable paths and last launches.",
            inventory::browse_apps,
        ),
        (
            "Browse installed libraries",
            "Inspect or remove Python and Node.js libraries.",
            inventory::browse_libraries,
        ),
    ];
    while let Some((_, _, action)) = choose(
        "Main menu",
        "Start with a scan to see what is taking up space.",
        &actions,
        |(title, detail, _)| format!("{title}\n      {detail}"),
    )? {
        if let Err(error) = action() {
            eprintln!("CLI Sweep: {error}");
        }
    }
    Ok(())
}

fn scan_command(args: &[String]) -> Result<()> {
    let mut kind = "all";
    let mut root = None;
    let mut limit = 20;
    let mut values = args.iter();
    while let Some(option) = values.next() {
        match option.as_str() {
            "--kind" => {
                kind = values
                    .next()
                    .ok_or("--kind requires all, cache, or hidden.")?;
                if !matches!(kind, "all" | "cache" | "hidden") {
                    return Err("--kind requires all, cache, or hidden.".into());
                }
            }
            "--root" => root = Some(Path::new(values.next().ok_or("--root requires a folder.")?)),
            "--limit" => limit = values.next().ok_or("--limit requires a number.")?.parse()?,
            _ => return Err(format!("Unknown scan argument: {option:?}").into()),
        }
    }
    scan::show(kind, root, limit)
}

fn help() {
    println!(
        "CLI Sweep {}\n\n\
         Usage: cli-sweep [COMMAND]\n\n\
           scan [--kind KIND] [--root DIR] [--limit N]\n\
           apps [FILTER]                     List apps and saved launch history\n\
           locate COMMAND                    Show the executable on PATH\n\
           packages [MANAGER]                List npm, pipx, Homebrew, or Cargo packages\n\
           libraries python|npm [FILTER]    List installed libraries\n\
           uninstall MANAGER NAME [--kind formula|cask]\n\
           clean-cache CACHE [--delete]      Quarantine or permanently delete a known cache\n\
           quarantine PATH                   Move a hidden file or folder to quarantine\n\n           delete PATH                       Permanently delete a hidden file or folder\n\
           staged                            List items in quarantine\n\
           restore ID                        Restore a quarantined item\n\
           purge ID                          Permanently delete a quarantined item\n\
           --version                         Print the installed version\n\n\
         Run without arguments in a terminal for the menu.",
        env!("CARGO_PKG_VERSION")
    );
}

fn run() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    #[cfg(windows)]
    {
        if args.as_slice() == ["--install-only"] {
            return install_windows::install();
        }
        if args.is_empty()
            && env::current_exe()?
                .file_name()
                .is_some_and(|name| name.to_string_lossy().starts_with("install-cli-sweep-"))
        {
            install_windows::install()?;
        }
    }
    match args.as_slice() {
        [] if io::stdin().is_terminal() && io::stdout().is_terminal() => menu(),
        [] => {
            help();
            Ok(())
        }
        [arg] if matches!(arg.as_str(), "--help" | "-h") => {
            help();
            Ok(())
        }
        [arg] if arg == "--version" => {
            println!("cli-sweep {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        [arg, tail @ ..] if arg == "scan" => scan_command(tail),
        [arg] if arg == "apps" => inventory::show_apps("", usize::MAX),
        [arg, query] if arg == "apps" => inventory::show_apps(query, usize::MAX),
        [arg, name] if arg == "locate" => inventory::locate(name),
        [arg] if arg == "packages" => inventory::show_packages(None),
        [arg, manager] if arg == "packages" => inventory::show_packages(Some(manager)),
        [arg, ecosystem] if arg == "libraries" => {
            inventory::show_libraries(ecosystem, "", usize::MAX)
        }
        [arg, ecosystem, name] if arg == "libraries" => {
            inventory::show_libraries(ecosystem, name, usize::MAX)
        }
        [arg, manager, name] if arg == "uninstall" => inventory::uninstall(manager, name, None),
        [arg, manager, name, flag, kind] if arg == "uninstall" && flag == "--kind" => {
            inventory::uninstall(manager, name, Some(kind))
        }
        [arg, name] if arg == "clean-cache" => cleanup::cache(name, false),
        [arg, name, flag] if arg == "clean-cache" && flag == "--delete" => {
            cleanup::cache(name, true)
        }
        [arg, path] if arg == "delete" => cleanup::delete(Path::new(path), true),
        [arg, path] if arg == "quarantine" => cleanup::quarantine(Path::new(path), true),
        [arg] if arg == "staged" => {
            let items = cleanup::staged()?;
            for (id, path) in &items {
                println!("{id} {path:?}");
            }
            if items.is_empty() {
                println!("Quarantine is empty.");
            }
            Ok(())
        }
        [arg, id] if arg == "restore" || arg == "purge" => cleanup::finish(id, arg == "purge"),
        _ => Err("Unknown arguments. Run cli-sweep --help.".into()),
    }
}

fn main() -> ExitCode {
    if let Err(error) = run() {
        eprintln!("CLI Sweep: {error}");
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}
