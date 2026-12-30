#!/usr/bin/env bash
# Build and install one relocatable app. No runtime files are installed alongside it.
set -euo pipefail

die() { printf 'Second Brain: %s\n' "$*" >&2; exit 1; }
[[ $# -le 1 ]] || die 'Usage: ./install.sh [applications-directory]'
[[ $(uname -sm) == 'Darwin arm64' ]] || die 'An Apple Silicon Mac is required.'
[[ $EUID != 0 ]] || die 'Run the installer as your normal user, not with sudo.'
command -v uv >/dev/null || die 'Install uv from https://docs.astral.sh/uv/ and try again.'
xcrun --find swift >/dev/null || die 'Install Xcode Command Line Tools with xcode-select --install.'

directory=$(cd -- "${1:-/Applications}" && pwd -P)
cd "$(dirname "$0")"
name='Second Brain.app'
lock="$directory/.second-brain-install.lock"
shlock -p $$ -f "$lock" || die "Cannot lock $directory. Check permissions or another installation."
stage=
trap 'rm -rf ${stage:+"$stage"}; rm -f "$lock"' EXIT
stage=$(mktemp -d "$directory/.second-brain-install.XXXXXXXX")
make package
make package-test
ditto "dist/$name" "$stage/$name"
./packaging/macos/install_bundle.sh "$stage/$name" "$directory"
printf 'Installed %s/%s.\n' "$directory" "$name"
