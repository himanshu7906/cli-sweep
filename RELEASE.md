# Publish CLI Sweep

1. Run `cargo test --locked --manifest-path rust-native/Cargo.toml`.
2. Build the Rust executable in release mode for Linux x86-64 and ARM64, macOS
   Intel and Apple silicon, and Windows x64. The GitHub Actions jobs produce a
   native build for each platform.
3. Wrap the macOS and Linux executables with
   `python scripts/build_installer.py PLATFORM BINARY OUTPUT_DIRECTORY`.
   This helper runs at build time. Rename the Windows executable to
   `install-cli-sweep-windows-x64.exe` to use it as an installer.
4. Generate SHA-256 sums for the five installers. Update the release version in
   `scripts/install-release.sh`, the release URLs in the README, and the SHA-256
   for the Windows one-command installer.
5. Attach the five installers, `SHA256SUMS.txt`, and `install-release.sh` to
   the GitHub release for the tested commit.
