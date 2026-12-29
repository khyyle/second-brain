"""Read the checkout's release metadata for Mac builds and verify packaged copies."""

import plistlib
import re
import tomllib
from importlib.metadata import Distribution
from pathlib import Path
from typing import Any


def version_tuple(version: str) -> tuple[int, int, int]:
    """Validate a canonical Mac version and return its numeric components for ordering."""
    number = r"(?:0|[1-9][0-9]*)"
    if not isinstance(version, str) or not re.fullmatch(rf"{number}\.{number}\.{number}", version):
        raise ValueError("Expected project.version in major.minor.patch format")
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)


def bundle_versions(root: Path) -> dict[str, str]:
    """Return the version fields shared by development and standalone app plists.

    Raises
    ------
    ValueError
        If the manifest doesn't specify a canonical numeric version and positive build.
    """
    with (root / "pyproject.toml").open("rb") as manifest:
        config = tomllib.load(manifest)
    version = config["project"].get("version")
    version_tuple(version)
    build = config.get("tool", {}).get("second-brain", {}).get("release", {}).get("build")
    if type(build) is not int or build < 1:
        raise ValueError("Expected a positive integer for tool.second-brain.release.build")
    return {"CFBundleShortVersionString": version, "CFBundleVersion": str(build)}


def check_app_metadata(root: Path, app: Path) -> dict[str, Any]:
    """Read the built plist and reject a stale app or mismatched bundled backend."""
    expected = bundle_versions(root)
    info: dict[str, Any] = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if info.get("CFBundleIdentifier") != "com.secondbrain.menubar" or any(
        info.get(key) != value for key, value in expected.items()
    ):
        raise ValueError("App identity or version mismatch. Rebuild with make package.")
    version = expected["CFBundleShortVersionString"]
    metadata = app / f"Contents/Resources/second_brain-{version}.dist-info"
    if not (metadata / "METADATA").is_file() or Distribution.at(metadata).version != version:
        raise ValueError(f"Expected bundled second-brain {version}. Rebuild with make package.")
    return info
