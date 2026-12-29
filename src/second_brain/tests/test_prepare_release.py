"""Exercise release preparation in an isolated, dependency-free checkout."""

import fcntl
import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from second_brain.macos_release import bundle_versions

ROOT = Path(__file__).resolve().parents[3]
PREPARE = ROOT / "packaging/macos/prepare_release.py"
UV_PATH_OVERRIDES = ("UV_PROJECT", "UV_WORKING_DIR", "UV_WORKING_DIRECTORY")


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    for name in UV_PATH_OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("UV_LOCKED", raising=False)
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("UV_PYTHON", sys.executable)
    subprocess.run(["git", "init", "--quiet"], check=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "second-brain"\nversion = "0.9.1"\nrequires-python = ">=3.11"\n'
        "[tool.second-brain.release]\nbuild = 42  # Mac build\n"
    )
    subprocess.run(["uv", "lock"], check=True)
    return tmp_path


def test_make_rejects_inherited_version(checkout: Path) -> None:
    result = subprocess.run(
        ["make", "-f", ROOT / "Makefile", "prepare-release"],
        cwd=checkout,
        env={**os.environ, "VERSION": "0.10.0"},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "make prepare-release VERSION=X.Y.Z" in result.stderr


def test_overlapping_preparation_leaves_checkout_unchanged(checkout: Path) -> None:
    files = [checkout / "pyproject.toml", checkout / "uv.lock"]
    original = [path.read_bytes() for path in files]
    directory = os.open(checkout, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        result = subprocess.run(
            [sys.executable, PREPARE, "0.10.0"], text=True, capture_output=True, timeout=10
        )
    finally:
        os.close(directory)
    assert result.returncode != 0
    assert "already running" in result.stderr
    assert [path.read_bytes() for path in files] == original


@pytest.mark.parametrize("override", [None, *UV_PATH_OVERRIDES])
def test_prepare_updates_version_and_build(checkout: Path, override: str | None) -> None:
    env = os.environ.copy()
    if override:
        # The staged lock must resolve the new version, not this checkout's old manifest.
        env[override] = str(checkout)
    subprocess.run([sys.executable, PREPARE, "0.10.0"], env=env, check=True)
    assert bundle_versions(checkout) == {
        "CFBundleShortVersionString": "0.10.0",
        "CFBundleVersion": "43",
    }
    assert "# Mac build" in (checkout / "pyproject.toml").read_text()
    lock = tomllib.loads((checkout / "uv.lock").read_text())
    assert lock["package"][0]["version"] == "0.10.0"
    subprocess.run(["uv", "lock", "--check"], check=True)


@pytest.mark.parametrize(
    ("version", "error"),
    [
        ("", "Usage:"),
        ("v0.10.0", "major.minor.patch"),
        ("0.9.1", "newer than"),
        ("0.8.9", "newer than"),
        ("0.10.0", "UV_LOCKED"),
    ],
)
def test_failed_preparation_preserves_both_files(checkout: Path, version: str, error: str) -> None:
    files = [checkout / "pyproject.toml", checkout / "uv.lock"]
    original = [path.read_bytes() for path in files]
    # Even a valid bump must leave both files alone if uv refuses to update the lock.
    result = subprocess.run(
        [sys.executable, PREPARE, version],
        env={**os.environ, "UV_LOCKED": "1"},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert error in result.stderr
    assert [path.read_bytes() for path in files] == original


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS immutable file flag")
def test_lock_replacement_failure_rolls_back_manifest(checkout: Path) -> None:
    manifest = checkout / "pyproject.toml"
    lock = checkout / "uv.lock"
    original = manifest.read_bytes(), lock.read_bytes()
    os.chflags(lock, stat.UF_IMMUTABLE)
    try:
        result = subprocess.run([sys.executable, PREPARE, "0.10.0"])
        assert result.returncode != 0
        assert (manifest.read_bytes(), lock.read_bytes()) == original
    finally:
        os.chflags(lock, 0)
