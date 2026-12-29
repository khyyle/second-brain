"""Pair the verified macOS bundle with its reviewed third-party sources, not the build tree."""

import gzip
import io
import os
import subprocess
import tarfile
import tempfile
from hashlib import sha256
from pathlib import Path

from second_brain.macos_release import check_app_metadata

SOURCES = Path("packaging/macos/sources")
APP = Path("dist/Second Brain.app")


def _check_binaries(contents: Path) -> None:
    """Match file-backed Mach-O sections; packaging rewrites load paths and signatures."""
    from macholib.mach_o import LC_SEGMENT_64
    from macholib.MachO import MachO

    for line in (SOURCES / "sections.sha256").read_text().splitlines():
        expected, name = line.split()
        path = contents / name
        # All reviewed binaries are thin arm64 images, with offsets relative to byte zero.
        (header,) = MachO(str(path)).headers
        data = path.read_bytes()
        digest = sha256()
        for load, _, sections in header.commands:
            if load.cmd != LC_SEGMENT_64:
                continue
            for section in sections:
                if section.offset and section.size:
                    digest.update(data[section.offset : section.offset + section.size])
        if digest.hexdigest() != expected:
            raise ValueError(f"Review corresponding source for changed binary: {name}")


def _zig_runtime(data: bytes) -> dict[str, bytes]:
    """Keep the runtime sources and license, not the compiler's cross-platform SDK headers."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|xz") as archive:
        for entry in archive:
            if not entry.isfile():
                continue
            name = Path(entry.name).relative_to("zig-0.17.1").as_posix()
            if name.startswith(("lib/compiler_rt/", "lib/std/")) or name in {
                "LICENSE",
                "lib/compiler_rt.zig",
                "lib/ubsan_rt.zig",
            }:
                files[f"git/{entry.name}"] = archive.extractfile(entry).read()
    return files


def _collect() -> dict[str, bytes]:
    files = {
        name: (SOURCES / name).read_bytes()
        for name in (
            "README.md",
            "inputs.txt",
            "sections.sha256",
            "astral-darwin.patch",
            "ffmpeg-configuration.txt",
        )
    }
    for name in (
        "LICENSE",
        "pyproject.toml",
        "uv.lock",
        "packaging/macos/build.sh",
        "packaging/macos/publish.sh",
        "packaging/macos/second-brain.spec",
        "packaging/macos/python_notices.py",
        "packaging/macos/dmg.py",
    ):
        files[f"second-brain/{name}"] = Path(name).read_bytes()
    for name in ("git/COPYING", "native/Git.txt", "native/Rust.txt", "native/Components.txt"):
        files[f"licenses/{name}"] = (APP / "Contents/Resources/licenses" / name).read_bytes()

    curl = ["curl", "-qfsSL", "--proto", "=https", "--retry", "2", "--max-time", "180"]
    for line in files["inputs.txt"].decode().splitlines():
        if not line or line.startswith("#"):
            continue
        expected, name, url = line.split()
        print(f"Fetching {name}", flush=True)
        data = subprocess.check_output([*curl, "--max-filesize", "128M", url])
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Source checksum mismatch: {name}")
        if name == "git/zig-0.17.1.tar.xz":
            files.update(_zig_runtime(data))
        elif name in files:
            raise ValueError(f"Duplicate source: {name}")
        else:
            files[name] = data
    return files


def _write_archive(directory: Path, name: str, files: dict[str, bytes]) -> Path:
    """Publish only a complete, verified archive with stable paths, order and timestamps."""
    output = directory / f"{name}.tar.gz"
    checksums = "".join(f"{sha256(files[p]).hexdigest()}  {p}\n" for p in sorted(files))
    files = {**files, "SHA256SUMS": checksums.encode()}
    with tempfile.TemporaryDirectory(dir=directory) as work:
        staged = Path(work) / output.name
        with gzip.GzipFile(staged, "wb", compresslevel=1, mtime=0) as stream:
            with tarfile.open(fileobj=stream, mode="w|") as archive:
                for path, data in sorted(files.items()):
                    if Path(path).is_absolute() or ".." in Path(path).parts:
                        raise ValueError(f"Unsafe source path: {path}")
                    item = tarfile.TarInfo(f"{name}/{path}")
                    item.size = len(data)
                    item.mode = 0o755 if path.endswith(".sh") else 0o644
                    archive.addfile(item, io.BytesIO(data))
        with tarfile.open(staged, "r:gz") as archive:
            for item in archive:
                path = str(Path(item.name).relative_to(name))
                if not item.isfile() or archive.extractfile(item).read() != files.pop(path):
                    raise ValueError(f"Invalid archived source: {path}")
            if files:
                raise ValueError(f"Missing archived sources: {sorted(files)}")
        staged.replace(output)
    return output


if __name__ == "__main__":
    if APP.parent.is_symlink() or APP.is_symlink():
        raise SystemExit("Expected a local dist/Second Brain.app. Run make package-check first.")
    info = check_app_metadata(Path.cwd(), APP)
    _check_binaries(APP / "Contents")
    version = info["CFBundleShortVersionString"]
    name = f"Second-Brain-{version}-macos-arm64-third-party-sources"
    result = _write_archive(APP.parent, name, _collect())
    print(f"Verified {result} ({result.stat().st_size:,} bytes)")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as stream:
            print(f"sources={result.name}", file=stream)
