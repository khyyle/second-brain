#!/usr/bin/env bash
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

phase() {
    if [[ ${SECOND_BRAIN_INSTALL_PROGRESS:-} == 1 ]]; then printf '%s\n' "$1" >&3; fi
}

phase python
# Target macOS 15 for both prebuilt wheels and the local llama.cpp build.
export MACOSX_DEPLOYMENT_TARGET=15.0
export CMAKE_ARGS="-DCMAKE_OSX_DEPLOYMENT_TARGET=$MACOSX_DEPLOYMENT_TARGET"
export UV_PROJECT_ENVIRONMENT="$work/venv"
uv sync --locked --python-platform aarch64-apple-darwin --managed-python --python 3.11 \
    --no-dev --group package --no-editable --reinstall-package second-brain
bin="$UV_PROJECT_ENVIRONMENT/bin"
phase pi
export PI_DIRECTORY
PI_DIRECTORY=$("$bin/python" -I -c 'from pathlib import Path; from second_brain.cloud_llm import pi; print(Path(pi.__file__).parent)')
./scripts/setup-pi.sh "$bin" "$PI_DIRECTORY"

phase gui
swift_build=(swift build --disable-keychain --disable-netrc --package-path gui/SecondBrainBar -c release --arch arm64)
"${swift_build[@]}"
swift_bin=$("${swift_build[@]}" --show-bin-path)
cp "$swift_bin/SecondBrainBar" "$work/SecondBrainBar"
./packaging/macos/build_icon.sh "$work"

phase package
export HF_HUB_OFFLINE=1 PYTHON_DOTENV_DISABLED=1 SECOND_BRAIN_VAULT="$work/build-vault"
export DJANGO_SETTINGS_MODULE=second_brain.django_config.settings.runtime
export PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR=1
"$bin/python" -I -m PyInstaller --noconfirm --workpath "$work/freeze" --distpath "$stage" \
    packaging/macos/second-brain.spec
# Copy Sparkle after PyInstaller finishes so its signed helpers and symlinks stay intact.
app="$stage/Second Brain.app"
ditto "$swift_bin/Sparkle.framework" "$app/Contents/Frameworks/Sparkle.framework"
cp gui/SecondBrainBar/.build/artifacts/secondbrainbar/Sparkle/LICENSE "$app/Contents/Resources/licenses/Sparkle.txt"
phase sign
codesign --force --sign - "$app"
phase verify
./packaging/macos/install_bundle.sh "$app" "$PWD/dist"
du -sh 'dist/Second Brain.app'
