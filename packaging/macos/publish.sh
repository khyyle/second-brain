#!/usr/bin/env bash
# Publish one complete bundle on the same volume, never a partially copied directory.
set -euo pipefail
source=${1:?Expected a staged app}
destination="${2:?Expected a destination directory}/Second Brain.app"
die() { printf 'Second Brain: %s\n' "$*" >&2; exit 1; }
identifier() { plutil -extract CFBundleIdentifier raw "$1/Contents/Info.plist"; }
[[ ! -L "$source" && $(identifier "$source") == com.secondbrain.menubar ]] || die 'Invalid staged app.'
codesign --verify --deep --strict "$source"
mode=new
if [[ -e "$destination" || -L "$destination" ]]; then
    [[ ! -L "$destination" && $(identifier "$destination") == com.secondbrain.menubar ]] || die "Refusing to replace an unrelated app or link at $destination."
    for executable in "$destination/Contents/MacOS/"{SecondBrainBar,second-brain}; do
        [[ -e "$executable" ]] || continue
        if lsof -t "$executable" >/dev/null; then
            die 'Quit Second Brain and stop its CLI and MCP clients, then try again.'
        elif [[ $? != 1 ]]; then
            die 'Could not check whether Second Brain is running.'
        fi
    done
    mode=replace
fi
/usr/bin/osascript -l JavaScript - "$source" "$destination" "$mode" <<'JS'
function run([source, target, mode]) {
    ObjC.bindFunction('renamex_np', ['int', ['char *', 'char *', 'unsigned int']]);
    const flag = mode === 'replace' ? 0x2 : 0x4; // RENAME_SWAP or RENAME_EXCL
    if ($.renamex_np(source, target, flag) !== 0) throw Error('Could not publish ' + target);
}
JS
