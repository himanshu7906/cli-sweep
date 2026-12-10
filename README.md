# CLI Sweep

CLI Sweep helps you find large hidden files, inspect common developer caches,
locate commands, and uninstall packages. The standalone executable bundles Python. Running from source requires Python 3.9 or newer.

## Install

Run the command for your platform. It downloads and verifies the installer, installs CLI Sweep for your user account, and opens the menu in an interactive terminal.

**macOS and Linux (bash or zsh)**

```sh
installer="$(curl -fsSL https://github.com/himanshu7906/cli-sweep/releases/download/v0.3.1/install-release.sh)" && sh -c "$installer"
```

**Windows x64 (PowerShell)**

```powershell
& { $ErrorActionPreference = 'Stop'; $exe = Join-Path $env:TEMP ('cli-sweep-' + [guid]::NewGuid().ToString() + '.exe'); try { Invoke-WebRequest -UseBasicParsing 'https://github.com/himanshu7906/cli-sweep/releases/download/v0.3.1/install-cli-sweep-windows-x64.exe' -OutFile $exe; if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ne 'de470cbd1df04e135fd0b4f49c35c58975237c32331d232d10fdb7f0f7122141') { throw 'Installer checksum verification failed.' }; & $exe --install-only; if ($LASTEXITCODE -ne 0) { throw 'CLI Sweep installation failed.' } } finally { Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue }; $dir = Join-Path $env:LOCALAPPDATA 'Programs\CLI Sweep'; if (($env:Path -split ';') -notcontains $dir) { $env:Path = "$dir;$env:Path" }; & (Join-Path $dir 'cli-sweep.exe') }
```

### Manual download

Download the terminal installer for your operating system and processor.
From its download folder, run one command:

| Platform | Command |
| --- | --- |
| Linux x86-64 | `sh ./install-cli-sweep-linux-x86_64.sh` |
| Linux ARM64 | `sh ./install-cli-sweep-linux-arm64.sh` |
| macOS Apple silicon | `sh ./install-cli-sweep-macos-arm64.sh` |
| macOS Intel | `sh ./install-cli-sweep-macos-x86_64.sh` |
| Windows x64 (PowerShell) | `.\install-cli-sweep-windows-x64.exe` |

The installer contains the executable, checks its integrity, installs it for
your user account, and opens the menu in an interactive terminal. macOS and
Linux install to `~/.local/bin/cli-sweep`. The Windows PowerShell command makes `cli-sweep` available in the current window and in new terminals.

### Run the binary directly

Download the binary ZIP for your operating system and processor, then extract it.

- Windows (x64) — open PowerShell in the extracted folder and run `.\cli-sweep.exe`.
- macOS (Apple silicon or Intel) and Linux (ARM64 or x86-64) — open a terminal in the extracted folder and run `chmod +x cli-sweep && ./cli-sweep`.

To install for repeated use on macOS or Linux, run
`mkdir -p ~/.local/bin && install -m 755 cli-sweep ~/.local/bin/cli-sweep`.
You can then run `~/.local/bin/cli-sweep` from anywhere, or `cli-sweep` if
`~/.local/bin` is on your PATH. On Windows, put `cli-sweep.exe` in a folder
on your user PATH to launch it from any terminal.

Running without arguments opens a card-style dashboard. Start with **Find large files and caches** or choose **Help and getting started** for a walkthrough. Use a number to select, **N** or **P** to move between pages, and **0** or **Enter** to go back. Scan results show the estimated size and modification date in a table that adapts to your terminal width. Size bars compare files with the largest item in the scan. Set `NO_COLOR=1` to use the plain-text theme. Select an item to review its full path before choosing what to do.

You can still run a specific command directly, such as
`./cli-sweep scan` on macOS/Linux or `.\cli-sweep.exe scan` on Windows.

### Python alternatives

Download the wheel or portable Python archive from the repository’s GitHub Releases page. From the folder containing the wheel, run the command for your platform.

- Windows — `py -m pip install --user cli_sweep-0.3.1-py3-none-any.whl`
- macOS and Linux — `pipx install ./cli_sweep-0.3.1-py3-none-any.whl` if you have pipx

You can also run the portable file directly without installing. Use
`py cli-sweep.pyz --help` on Windows or `python3 cli-sweep.pyz --help` on
macOS and Linux. Replace `cli-sweep` in the examples with that portable command
prefix if you choose this option. From a source checkout, use `pipx install .` or run `python -m cli_sweep --help` without installing.

## Find apps and libraries

Choose **Browse CLI apps** to see executables on your PATH and filter them by name.
Choose **Browse installed libraries** to see distributions for the Python on
PATH or top-level packages in the current Node.js project's `node_modules`.

```text
cli-sweep apps git
cli-sweep libraries python
cli-sweep libraries npm
```

Last recorded launch is based on the command name in saved Bash, Zsh, Fish,
or PowerShell history. A saved launch without a timestamp is shown as **Seen
(date unknown)**. A library lists the history of any command it declares.
Library imports are not recorded, and missing history does not establish that
an app or library is unused.

### Remove an app or library

Select an item to open its detail screen. For a standalone executable in
`~/bin` or `~/.local/bin`, choose **Move this standalone executable to
quarantine**. Managed executables can be removed through their package manager.

For libraries, select **Review uninstall with pip** or **Review uninstall with
npm**. CLI Sweep checks pip metadata and the install location before removing
a Python library from a user installation or virtual environment. npm removal
is limited to libraries declared in the current project's package.json and
updates the project's dependency files. Both actions need confirmation.

## Find what is taking up space

```text
cli-sweep scan
cli-sweep scan --kind hidden --root ~/projects --limit 15
cli-sweep scan --kind cache
cli-sweep locate node
cli-sweep packages
cli-sweep packages npm
```

The scan lists hidden entries directly inside your home folder or selected
directory and includes nested files when calculating directory sizes. It detects
dot names and Windows hidden attributes. It skips links and junctions. Sizes
are logical estimates. Hard links, compression, and overlapping rows can affect
the difference between these figures and the space you recover. Modification
dates show when the listed entry changed and cannot establish whether you use it.
A scan can take time when a hidden directory contains many files.

Cache discovery uses common default locations for npm, pip, Homebrew, and Go.
Environment overrides and nonstandard cache locations require manual inspection.
Supported package inventories are npm global packages, pipx environments,
Homebrew formulas and casks, and Cargo-installed binaries. OS-level package
managers and project-local dependencies are outside this version's inventory.

## Clean up a cache or hidden entry

Close tools using the selected files before moving them. Copy the exact hidden
path from the scan or pick a cache by the name shown after `cache/`.

```text
cli-sweep clean-cache npm
cli-sweep quarantine "~/.old-tool-cache"
cli-sweep staged
cli-sweep restore ID
cli-sweep purge ID
```

Quarantine moves one item into `.cli-sweep-quarantine` in your home folder.
If the source is on a different filesystem, the move fails and the source
stays in place. Space is reclaimed after `purge`, which permanently deletes the
selected quarantined item. Restore requires the original parent folder and a
vacant destination. If a tool recreates a cache, move the new cache out of the
way before restoring the original. Keep important config, credentials, and
project metadata out of quarantine unless you intend to remove them.

## Uninstall a package

```text
cli-sweep uninstall npm typescript
cli-sweep uninstall pipx httpie
cli-sweep uninstall brew jq --kind formula
cli-sweep uninstall cargo ripgrep
```

CLI Sweep checks that the package is listed and asks for confirmation before
calling its uninstall command. Package removal uses the manager's normal
behavior and cannot be restored through quarantine.
