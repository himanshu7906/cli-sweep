#!/bin/sh
set -eu

case "$(uname -s):$(uname -m)" in
    Darwin:arm64) platform=macos-arm64 ;;
    Darwin:x86_64) platform=macos-x86_64 ;;
    Linux:aarch64|Linux:arm64) platform=linux-arm64 ;;
    Linux:x86_64) platform=linux-x86_64 ;;
    *) printf '%s\n' 'No CLI Sweep installer is available for this platform.' >&2; exit 1 ;;
esac

release=https://github.com/himanshu7906/cli-sweep/releases/download/v0.2.3
asset="install-cli-sweep-$platform.sh"
directory=$(mktemp -d)
trap 'rm -f "$directory/$asset" "$directory/SHA256SUMS.txt"; rmdir "$directory"' 0
trap 'exit 1' HUP INT TERM

printf 'Downloading CLI Sweep for %s...\n' "$platform"
curl -fLsS "$release/$asset" -o "$directory/$asset"
curl -fLsS "$release/SHA256SUMS.txt" -o "$directory/SHA256SUMS.txt"
expected=$(awk -v name="$asset" '$2 == name { print $1 }' "$directory/SHA256SUMS.txt")
if command -v sha256sum >/dev/null 2>&1; then
    checksum=$(sha256sum < "$directory/$asset")
else
    checksum=$(shasum -a 256 < "$directory/$asset")
fi
if [ "${#expected}" -ne 64 ] || [ "${checksum%% *}" != "$expected" ]; then
    printf '%s\n' 'Installer checksum verification failed.' >&2
    exit 1
fi

sh "$directory/$asset"
