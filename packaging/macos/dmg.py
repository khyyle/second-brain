"""Create or verify a local disk image from the existing standalone app."""

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

from second_brain.macos_release import check_app_metadata

DIST = Path("dist")
APP = DIST / "Second Brain.app"


def _image_path() -> Path:
    if DIST.is_symlink() or APP.is_symlink() or not APP.is_dir():
        raise SystemExit("Expected a local dist/Second Brain.app. Run make package first.")
    info = check_app_metadata(Path.cwd(), APP)
    return DIST / f"Second-Brain-{info['CFBundleShortVersionString']}-arm64.dmg"


def _create(image: Path) -> None:
    # Only the two staged entries belong on the volume, never the rest of dist/.
    with tempfile.TemporaryDirectory(dir=DIST, prefix=".dmg-") as folder:
        stage = Path(folder) / "Second Brain"
        stage.mkdir()
        subprocess.run(["ditto", APP, stage / APP.name], check=True)
        (stage / "Applications").symlink_to("/Applications")
        subprocess.run(
            ["codesign", "--verify", "--deep", "--strict", stage / APP.name], check=True
        )
        output = Path(folder) / image.name
        subprocess.run(
            [
                "hdiutil",
                "create",
                "-srcfolder",
                stage,
                "-volname",
                stage.name,
                "-fs",
                "HFS+",
                "-format",
                "UDZO",
                output,
            ],
            check=True,
        )
        output.replace(image)
    print(f"Created {image} ({image.stat().st_size:,} bytes)")


def _verify(image: Path) -> None:
    subprocess.run(["hdiutil", "verify", image], check=True)
    with tempfile.TemporaryDirectory(prefix="Second Brain DMG ") as folder:
        mount = Path(folder) / "volume"
        subprocess.run(
            [
                "hdiutil",
                "attach",
                "-readonly",
                "-nobrowse",
                "-noautoopen",
                "-mountpoint",
                mount,
                image,
            ],
            check=True,
        )
        try:
            visible = {entry.name for entry in mount.iterdir() if not entry.name.startswith(".")}
            if visible != {APP.name, "Applications"} or (mount / APP.name).is_symlink():
                raise SystemExit(f"Unexpected disk image layout: {visible}")
            if (mount / "Applications").readlink() != Path("/Applications"):
                raise SystemExit("Expected a shortcut to /Applications")
            copy = Path(folder) / APP.name
            subprocess.run(["ditto", mount / APP.name, copy], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", mount], check=True)
        # Check the copy after ejecting, without following links out of either tree.
        subprocess.run(["diff", "-qr", "--no-dereference", APP, copy], check=True)
        # Matching file contents and signatures don't guarantee execute access.
        for name in ("SecondBrainBar", "second-brain", "node", "git"):
            executable = copy / "Contents/MacOS" / name
            if not executable.is_file() or not os.access(executable, os.X_OK):
                raise SystemExit(f"Not executable after eject: {executable}")
        subprocess.run(["codesign", "--verify", "--deep", "--strict", copy], check=True)
    print(f"Verified {image}: layout, contents, symlinks, execute access and signature passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "verify"))
    args = parser.parse_args()
    image = _image_path()
    if args.action == "create":
        _create(image)
    else:
        _verify(image)
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as stream:
                print(f"dmg={image.name}", file=stream)
