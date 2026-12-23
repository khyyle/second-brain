#!/usr/bin/env bash
# Build from the locked checkout without touching the development environment or installing.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $(uname -sm) == 'Darwin arm64' ]] || { echo 'An Apple Silicon Mac is required.' >&2; exit 1; }
work="$PWD/build/macos"
[[ ! -L dist ]] || { echo 'Refusing to build into a dist symlink.' >&2; exit 1; }
mkdir -p "$work" dist
shlock -p $$ -f "$work/build.lock" || { echo 'Package build already running.' >&2; exit 1; }
stage=
trap 'rm -rf ${stage:+"$stage"}; rm -f "$work/build.lock"' EXIT
stage=$(mktemp -d "$PWD/dist/.package.XXXXXXXX")

# Select compatible wheels even on a newer build host; llama.cpp builds from source.
export MACOSX_DEPLOYMENT_TARGET=15.0
export CMAKE_ARGS="-DCMAKE_OSX_DEPLOYMENT_TARGET=$MACOSX_DEPLOYMENT_TARGET"
export UV_PROJECT_ENVIRONMENT="$work/venv"
uv sync --locked --python-platform aarch64-apple-darwin --managed-python --python 3.11 \
    --no-dev --group package --no-editable --reinstall-package second-brain
bin="$UV_PROJECT_ENVIRONMENT/bin"
export PI_DIRECTORY
PI_DIRECTORY=$("$bin/python" -I -c 'from pathlib import Path; from second_brain.cloud_llm import pi; print(Path(pi.__file__).parent)')
./scripts/setup-pi.sh "$bin" "$PI_DIRECTORY"

swift build --package-path gui/SecondBrainBar -c release --arch arm64
swift_bin=$(swift build --package-path gui/SecondBrainBar -c release --arch arm64 --show-bin-path)
cp "$swift_bin/SecondBrainBar" "$work/SecondBrainBar"
./packaging/macos/icon.sh "$work"

export HF_HUB_OFFLINE=1 PYTHON_DOTENV_DISABLED=1 SECOND_BRAIN_VAULT="$work/build-vault"
export DJANGO_SETTINGS_MODULE=second_brain.django_config.settings.runtime
export PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR=1
"$bin/python" -I -m PyInstaller --noconfirm --workpath "$work/freeze" --distpath "$stage" \
    packaging/macos/second-brain.spec
./packaging/macos/publish.sh "$stage/Second Brain.app" "$PWD/dist"
du -sh 'dist/Second Brain.app'
