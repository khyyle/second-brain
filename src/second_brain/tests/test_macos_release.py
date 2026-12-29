"""The Mac app, its Python payload and the selected release must agree."""

import plistlib
from pathlib import Path

import pytest

from second_brain import __version__
from second_brain.macos_release import bundle_versions, check_app_metadata


def _manifest(root: Path, version: str = "0.12.3", build: str = "42") -> None:
    (root / "pyproject.toml").write_text(
        f'project.version = "{version}"\ntool.second-brain.release.build = {build}\n'
    )


def test_checkout_matches_installed_distribution() -> None:
    versions = bundle_versions(Path(__file__).resolve().parents[3])
    assert versions["CFBundleShortVersionString"] == __version__


def test_plist_versions_are_strings(tmp_path: Path) -> None:
    _manifest(tmp_path)
    assert bundle_versions(tmp_path) == {
        "CFBundleShortVersionString": "0.12.3",
        "CFBundleVersion": "42",
    }


@pytest.mark.parametrize("version", ["1.2", "1.2.3rc1", "01.2.3", "1.2.3.4"])
def test_reject_noncanonical_app_version(tmp_path: Path, version: str) -> None:
    _manifest(tmp_path, version=version)
    with pytest.raises(ValueError, match="project.version"):
        bundle_versions(tmp_path)


@pytest.mark.parametrize("build", ["0", "-1", "true", '"42"'])
def test_reject_invalid_build(tmp_path: Path, build: str) -> None:
    _manifest(tmp_path, build=build)
    with pytest.raises(ValueError, match="release.build"):
        bundle_versions(tmp_path)


@pytest.mark.parametrize(
    ("version", "build", "backend"),
    [("0.12.2", "42", "0.12.3"), ("0.12.3", "41", "0.12.3"), ("0.12.3", "42", "0.12.2")],
)
def test_reject_stale_app(tmp_path: Path, version: str, build: str, backend: str) -> None:
    _manifest(tmp_path)
    app = tmp_path / "Second Brain.app"
    metadata = app / "Contents/Resources/second_brain-0.12.3.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text(f"Name: second-brain\nVersion: {backend}\n")
    info = {
        "CFBundleIdentifier": "com.secondbrain.menubar",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": build,
    }
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    with pytest.raises(ValueError, match="Rebuild with make package"):
        check_app_metadata(tmp_path, app)
