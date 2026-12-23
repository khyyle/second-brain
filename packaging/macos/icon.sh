#!/usr/bin/env bash
# Center-crop before resizing so Finder doesn't stretch a non-square source.
set -euo pipefail
cd "$(dirname "$0")/../../gui/SecondBrainBar"
work=${1:?usage: icon.sh /absolute/path/to/work-directory}
icons="$work/AppIcon.iconset"
mkdir -p "$icons"
source=Resources/AppIcon.png
width=$(sips -g pixelWidth "$source" | awk '/pixelWidth/{print $2}')
height=$(sips -g pixelHeight "$source" | awk '/pixelHeight/{print $2}')
side=$(( width < height ? width : height ))
sips -c "$side" "$side" "$source" --out "$work/square.png" >/dev/null
for size in 16 32 128 256 512; do
    name="$icons/icon_${size}x${size}"
    double=$((size * 2))
    sips -z "$size" "$size" "$work/square.png" --out "$name.png" >/dev/null
    sips -z "$double" "$double" "$work/square.png" --out "$name@2x.png" >/dev/null
done
iconutil -c icns "$icons" -o "$work/AppIcon.icns"
