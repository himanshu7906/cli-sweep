# CLI Sweep in Rust

This crate builds the CLI Sweep executable. From this directory, run
`cargo test --locked` and `cargo build --locked --release`. Run
`target/release/cli-sweep` with no arguments in a terminal to open the menu,
or use `--help` to see the available commands.

CLI Sweep itself does not require Python. It invokes an existing Python
interpreter only for that interpreter's library inventory and pip removal
checks. Quarantine uses the same `original.json` and `payload` format as the
earlier Python releases.
