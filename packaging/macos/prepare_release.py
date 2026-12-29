"""Prepare version metadata for review without committing, tagging or publishing."""

import fcntl
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import tomlkit

from second_brain.macos_release import bundle_versions, version_tuple


def prepare_release(version: str) -> None:
    """Allow only one release preparation per checkout, including during rollback."""
    # The directory stays in place when the manifest and lockfile are replaced.
    directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Release preparation is already running in this checkout.") from error
        _update_version(version)
    finally:
        os.close(directory)


def _update_version(version: str) -> None:
    manifest = Path("pyproject.toml")
    lock = Path("uv.lock")
    original_manifest = manifest.read_bytes()
    original_lock = lock.read_bytes()
    current = bundle_versions(Path.cwd())
    previous = current["CFBundleShortVersionString"]
    if version_tuple(version) <= version_tuple(previous):
        raise ValueError(f"Choose a version newer than {previous}.")
    if subprocess.check_output(["git", "tag", "--list", f"v{version}"]):
        raise ValueError(f"Tag v{version} already exists.")

    build = int(current["CFBundleVersion"]) + 1
    document = tomlkit.parse(original_manifest)
    document["project"]["version"] = version
    document["tool"]["second-brain"]["release"]["build"] = build
    with tempfile.TemporaryDirectory(dir=".") as folder:
        stage = Path(folder)
        (stage / manifest).write_text(tomlkit.dumps(document))
        (stage / lock).write_bytes(original_lock)
        # Override uv's ambient project and working directory so it locks the staged version.
        subprocess.run(["uv", "lock", "--directory", stage, "--project", "."], check=True)
        if manifest.read_bytes() != original_manifest or lock.read_bytes() != original_lock:
            raise ValueError("pyproject.toml or uv.lock changed during preparation. Retry.")

        # Each rename is atomic, but the pair isn't. Restore the manifest if the lock fails.
        backup = stage / "original.toml"
        backup.write_bytes(original_manifest)
        (stage / manifest).replace(manifest)
        try:
            (stage / lock).replace(lock)
        except OSError:
            backup.replace(manifest)
            raise
    print(f"Prepared {version} (build {build}). Review pyproject.toml and uv.lock.")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1]:
        raise SystemExit("Usage: make prepare-release VERSION=X.Y.Z")
    try:
        prepare_release(sys.argv[1])
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode) from error
