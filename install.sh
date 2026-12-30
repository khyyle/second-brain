#!/usr/bin/env bash
# Build and install one relocatable app
set -euo pipefail

die() { printf 'Second Brain: %s\n' "$*" >&2; exit 1; }
usage='Usage: ./install.sh [--verbose] [applications-directory]'
verbose=false
case ${1:-} in
    --verbose) verbose=true; shift ;;
    --help|-h) echo "$usage"; exit 0 ;;
esac
[[ $# -le 1 && ${1:-} != -* ]] || die "$usage"
[[ $(uname -sm) == 'Darwin arm64' ]] || die 'An Apple Silicon Mac is required.'
[[ $EUID != 0 ]] || die 'Run the installer as your normal user, not with sudo.'

directory=$(cd -- "${1:-/Applications}" && pwd -P)
cd "$(dirname "$0")"
name='Second Brain.app'
lock="$directory/.second-brain-install.lock"
shlock -p $$ -f "$lock" || die "Cannot lock $directory. Check permissions or another installation."
stage=
trap 'rm -rf ${stage:+"$stage"}; rm -f "$lock"' EXIT
stage=$(mktemp -d "$directory/.second-brain-install.XXXXXXXX")
mkdir -p build/macos
log="$PWD/build/macos/install.log"
# Renaming the file keeps the owner-only permissions set by mktemp.
mv -f "$(mktemp "$PWD/build/macos/.install-log.XXXXXXXX")" "$log"

install_app() {
    printf 'prerequisites\n' >&3
    command -v uv >/dev/null || die 'Install uv from https://docs.astral.sh/uv/ and try again.'
    xcrun --find swift >/dev/null || die 'Install Xcode Command Line Tools with xcode-select --install.'
    SECOND_BRAIN_INSTALL_PROGRESS=1 make package
    printf 'install\n' >&3
    ditto "dist/$name" "$stage/$name"
    ./packaging/macos/install_bundle.sh "$stage/$name" "$directory"
    printf 'done\n' >&3
}

source packaging/macos/install_progress.sh
printf '\n  Second Brain\n  Installing to %s\n\n' "$directory"
SECONDS=0
if $verbose; then
    install_app 3>/dev/null 2>&1 | tee "$log"
else
    # Connect fd 3 to the pipe before redirecting stdout and stderr to the log.
    # Only the step names reach the progress display.
    install_app 3>&1 >"$log" 2>&1 | show_progress
fi
printf '\n  Installed %s in %dm %ds\n\n  Open with: open %q\n\n' \
    "$name" "$((SECONDS / 60))" "$((SECONDS % 60))" "$directory/$name"
