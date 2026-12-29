"""Check the source download as a recipient would, without fetching dependencies."""

import tarfile
from hashlib import sha256
from pathlib import Path
from runpy import run_path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "packaging/macos/third_party_sources.py"
write_archive = run_path(str(SCRIPT))["_write_archive"]


def test_source_download_has_one_root_and_checksums_for_every_file(tmp_path: Path) -> None:
    files = {"git/source.tar.xz": b"\x00\xff", "README.md": b"build instructions"}
    (tmp_path / "unrelated").write_text("not for distribution")
    output = write_archive(tmp_path, "sources", files)
    with tarfile.open(output) as archive:
        assert set(archive.getnames()) == {
            "sources/README.md",
            "sources/git/source.tar.xz",
            "sources/SHA256SUMS",
        }
        lines = archive.extractfile("sources/SHA256SUMS").read().decode().splitlines()
        checksums = {name: digest for digest, name in (line.split() for line in lines)}
        assert checksums == {name: sha256(data).hexdigest() for name, data in files.items()}
        for name, expected in files.items():
            assert archive.extractfile(f"sources/{name}").read() == expected


def test_bad_member_cannot_replace_a_previous_download(tmp_path: Path) -> None:
    previous = tmp_path / "sources.tar.gz"
    previous.write_bytes(b"previous download")
    with pytest.raises(ValueError, match="Unsafe source path"):
        write_archive(tmp_path, "sources", {"git/../../escape": b"outside"})
    assert previous.read_bytes() == b"previous download"
