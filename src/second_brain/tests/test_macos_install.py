"""Check what the installer prints and logs when a build fails."""

import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.skipif(platform.system() != "Darwin" or platform.machine() != "arm64", reason="macOS")
@pytest.mark.parametrize("verbose", [False, True])
def test_build_failure_keeps_status_and_log(tmp_path: Path, verbose: bool) -> None:
    for name in (
        "install.sh",
        "Makefile",
        "packaging/macos/targets.mk",
        "packaging/macos/build.sh",
        "packaging/macos/install_progress.sh",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, target)

    # Print enough lines to push 'early output' out of the error summary.
    uv = tmp_path / "uv"
    uv.write_text(
        "#!/bin/bash\necho 'early output'\nfor i in {1..20}; do echo details; done\n"
        "echo 'dependency failed' >&2\nexit 42\n"
    )
    uv.chmod(0o755)
    destination = tmp_path / "Test Applications"
    destination.mkdir()
    args = ["--verbose"] if verbose else []
    result = subprocess.run(
        [tmp_path / "install.sh", *args, destination],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert result.returncode == 2  # make reports 2 when the fake uv exits with 42.
    assert not list(destination.iterdir())
    output = result.stdout + result.stderr
    assert "\x1b" not in output
    assert "dependency failed" in output
    assert ("early output" in output) == verbose
    if not verbose:
        assert "Installation failed: Preparing Python environment" in output
        assert "install.log" in output
    log = (tmp_path / "build/macos/install.log").read_text()
    assert "early output" in log and "dependency failed" in log
