import argparse
import asyncio
import ctypes
import json
import os
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import pypdfium2 as pdfium
from huggingface_hub.constants import HF_HUB_CACHE
from macholib.mach_o import CPU_TYPE_NAMES, LC_BUILD_VERSION, LC_RPATH, LC_VERSION_MIN_MACOSX
from macholib.MachO import MachO
from macholib.util import iter_platform_files
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from second_brain.apps.ingestion.tests.test_parsing.pdf_samples import (
    add_scanned_page,
    add_typed_page,
)
from second_brain.macos_release import check_app_metadata


def check_redistribution(app: Path) -> None:
    """Check the app's license notices, bundled source files and linked FFmpeg libraries."""
    resources = app / "Contents/Resources"
    licenses = resources / "licenses"
    for name in ("second-brain/LICENSE", "git/COPYING", "node.LICENSE"):
        assert (licenses / name).stat().st_size, name
    sparkle = Path("gui/SecondBrainBar/.build/artifacts/secondbrainbar/Sparkle/LICENSE")
    assert sparkle.stat().st_size
    assert (licenses / "Sparkle.txt").read_bytes() == sparkle.read_bytes()
    supplements = Path(__file__).with_name("notices")
    for name in (
        "NODE-SUPPLEMENT.txt",
        "native/Components.txt",
        "native/Git.txt",
        "native/Rust.txt",
        "docling-parse/adobe-core14-readme.txt",
        "docling-parse/ams-OFL.txt",
        "docling-parse/Adobe-glyphs.txt",
        "docling-parse/pdfbox-notice-2.txt",
        "docling-parse/silkscreen-OFL.txt",
    ):
        expected = (supplements / name).read_bytes()
        assert expected and (licenses / name).read_bytes() == expected, name
    notices = (licenses / "Python.txt").read_text()
    assert "BUILD_LICENSES/pdfium.txt" in notices and "pymupdf==" not in notices
    frameworks = app / "Contents/Frameworks"
    assert (frameworks / "pypdfium2_raw/libpdfium.dylib").is_file()
    assert not (frameworks / "pymupdf").exists()
    for name in ("tqdm/__init__.py", "certifi/core.py"):
        assert (resources / name).stat().st_size, name
    for name in ("direct_url.json", "uv_cache.json"):
        assert not any(resources.glob(f"*.dist-info/{name}")), name
    for name in ("lxml/isoschematron", "sklearn/datasets/images"):
        assert not (resources / name).exists(), name

    # OpenCV's package metadata doesn't describe the license of its linked codecs.
    # Each FFmpeg library exports its own license string, e.g. avcodec_license().
    expected = {"avcodec", "avdevice", "avfilter", "avformat", "avutil", "swresample", "swscale"}
    found = set()
    for path in (app / "Contents/Frameworks").rglob("lib*.dylib"):
        name = path.name.partition(".")[0].removeprefix("lib")
        assert name not in {"x264", "x265", "postproc", "vidstab", "rubberband"}, path
        if path.is_symlink() or name not in expected:
            continue
        license_fn = getattr(ctypes.CDLL(str(path)), f"{name}_license")
        license_fn.restype = ctypes.c_char_p
        license_name = license_fn()
        assert license_name == b"LGPL version 2.1 or later", (path, license_name)
        found.add(name)
    assert found == expected, f"Review changed FFmpeg libraries: {found ^ expected}"


def check_bundle(app: Path) -> None:
    """Inspect the relocated app's executables, library paths and minimum macOS versions."""
    info = check_app_metadata(Path.cwd(), app)
    assert info["CFBundleExecutable"] == "SecondBrainBar" and info["LSUIElement"]
    gui = app / "Contents/MacOS/SecondBrainBar"
    assert os.access(gui, os.X_OK)
    assert b"@rpath/Sparkle.framework/" in subprocess.check_output(["otool", "-L", gui])
    sparkle = app / "Contents/Frameworks/Sparkle.framework/Versions/Current"
    for name in (
        "Sparkle",
        "Autoupdate",
        "Updater.app/Contents/MacOS/Updater",
        "XPCServices/Installer.xpc/Contents/MacOS/Installer",
        "XPCServices/Downloader.xpc/Contents/MacOS/Downloader",
    ):
        assert (sparkle / name).is_file() and os.access(sparkle / name, os.X_OK), name
    major, minor = map(int, info["LSMinimumSystemVersion"].split("."))
    # Mach-O encodes the deployment target as 16 bits for major, 8 each for minor/patch.
    target = (major << 16) | (minor << 8)
    for link in app.rglob("*"):
        if link.is_symlink():
            assert link.resolve(strict=True).is_relative_to(app), link
    for binary in iter_platform_files(app):
        headers = MachO(binary).headers
        arm = [h for h in headers if CPU_TYPE_NAMES.get(h.header.cputype) == "ARM64"]
        assert arm, f"Missing arm64: {binary}"
        for header in arm:
            paths = [name for _, _, name in header.walkRelocatables()]
            for cmd, version, data in header.commands:
                if cmd.cmd == LC_RPATH:
                    paths.append(data.rstrip(b"\0").decode())
                elif cmd.cmd == LC_BUILD_VERSION:
                    assert version.minos <= target, (binary, version)
                elif cmd.cmd == LC_VERSION_MIN_MACOSX:
                    assert version.version <= target, (binary, version)
            for path in paths:
                assert path.startswith(("@", "/System/Library/", "/usr/lib/")), (binary, path)


async def check_mcp(home: Path, cli: Path, env: dict[str, str]) -> None:
    """Launch the MCP server from Cursor's generated configuration and list wiki domains."""
    config = json.loads((home / ".cursor/mcp.json").read_text())
    entry = config["mcpServers"]["second-brain"]
    assert entry["command"] == str(cli), entry
    params = StdioServerParameters(**entry, env=env, cwd=home)
    async with asyncio.timeout(30), stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            result = await session.call_tool("list_domains", {})
            assert not result.isError, result


def check_history(client: httpx.Client, vault: Path) -> None:
    """Rename a wiki domain twice and undo the second rename with the app's bundled Git."""
    page = vault / "wiki/concepts/notebook.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntitle: Notebook\ntype: concept\ndomains: [math]\n---\n\nA note.\n")
    for old, new in [("math", "science"), ("science", "research")]:
        response = client.post("/domains/rename", json={"old": old, "new": new})
        assert response.raise_for_status().json()["changed_pages"] == 1
    assert len(client.get("/wiki/history").raise_for_status().json()) >= 2
    client.post("/wiki/rollback", json={"count": 1}).raise_for_status()
    assert "science" in page.read_text() and "research" not in page.read_text()


def check_imports(client: httpx.Client, home: Path, models: bool) -> None:
    """Import a note and run the optional PDF checks when --models is set."""
    note = home / "Example.md"
    note.write_text("# Example\nA standalone note.\n")
    paths = [str(note)]
    if models:
        sentence = "The instrument recorded a signal."
        with pdfium.PdfDocument.new() as pdf:
            add_typed_page(pdf, sentence)
            pdf.save(home / "Paper.pdf")
        with pdfium.PdfDocument.new() as scan, pdfium.PdfDocument.new() as mixed:
            add_scanned_page(scan, sentence)
            scan.save(home / "Scan.pdf")
            add_typed_page(mixed, "Calibration preceded the experiment.")
            mixed.import_pages(scan)
            mixed.save(home / "Mixed.pdf")
        paths.extend(str(home / name) for name in ("Paper.pdf", "Scan.pdf", "Mixed.pdf"))
    client.post("/imports", json={"paths": paths}).raise_for_status()
    deadline = time.monotonic() + (180 if models else 45)
    while True:
        rows = client.get("/imports").raise_for_status().json()
        assert not any(row["error"] for row in rows), rows
        if len(rows) == len(paths) and all(row["status"] == "complete" for row in rows):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Ingestion did not complete: {rows}")
        time.sleep(0.25)
    raw = home / "Test Vault/raw/documents"
    assert "standalone note" in (raw / "Example.md").read_text()
    if models:
        for name, lane in [("Paper", "docling"), ("Scan", "ocr")]:
            assert json.loads((raw / f"{name}.json").read_text())["parse_lane"] == lane
            assert "instrument recorded" in (raw / f"{name}.md").read_text(), name
        mixed = json.loads((raw / "Mixed.json").read_text())
        assert mixed["parse_lane"] == "hybrid"
        assert [route["lane"] for route in mixed["page_routes"]] == ["docling", "ocr"]
        first, second = (raw / "Mixed.md").read_text().split("\n\n---\n\n")
        assert "Calibration preceded" in first and "instrument recorded" in second
        workers = client.get("/inference/status").raise_for_status().json()["worker_statuses"]
        for role in ("generation", "embedding"):
            assert workers[role]["phase"] == "ready", workers


def exercise(app: Path, home: Path, models: bool) -> None:
    """Start the bundled backend in a temporary vault and exercise its API, CLI and MCP server."""
    cli = app / "Contents/MacOS/second-brain"
    vault = home / "Test Vault"
    (home / "Applications/Cursor.app").mkdir(parents=True)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {
        "HOME": str(home),
        "PATH": str(home / "empty-path"),
        "SECOND_BRAIN_VAULT": str(vault),
        "SECOND_BRAIN_PORT": str(port),
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HF_HUB_CACHE": HF_HUB_CACHE if models else str(home / "empty-cache"),
    }
    rejected = subprocess.run(
        [cli, "-m", "json.tool", "--help"], cwd=home, env=env, capture_output=True, timeout=15
    )
    assert rejected.returncode != 0 and b"Unknown Second Brain process" in rejected.stderr
    command = [cli, "-m", "second_brain.django_config.server", "--no-reload"]
    log = home / "backend.log"
    with log.open("wb") as output:
        server = subprocess.Popen(
            command,
            env=env,
            cwd=home,
            start_new_session=True,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}/v1", trust_env=False, timeout=30
        ) as client:
            deadline = time.monotonic() + 30
            while True:
                assert server.poll() is None, "Backend exited during startup"
                try:
                    token = (vault / ".backend/api-token").read_text().strip()
                    client.headers["Authorization"] = f"Bearer {token}"
                    client.get("/jobs?limit=1").raise_for_status()
                    break
                except (FileNotFoundError, httpx.ConnectError):
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.2)
            assert client.get("/providers").raise_for_status().json()
            subprocess.run([cli, "status"], cwd=home, env=env, timeout=30, check=True)
            client.put("/integrations/mcp/cursor").raise_for_status()
            asyncio.run(check_mcp(home, cli, env))
            check_imports(client, home, models)
            check_history(client, vault)
    except Exception:
        print(log.read_text(errors="replace")[-6000:])
        raise
    finally:
        server.terminate()
        try:
            server.wait(timeout=25)
        finally:
            # Any workers left in the backend's process group need cleanup and fail the test.
            try:
                os.killpg(server.pid, signal.SIGKILL)
            except ProcessLookupError:
                leaked = False
            else:
                leaked = True
            server.wait()
    assert not leaked, "Backend left child processes running"
    assert server.returncode == 0, server.returncode


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Copy the macOS app to a temporary home and test it offline."
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="also require cached inference, Docling and LightOn models",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="Second Brain relocation ") as folder:
        home = Path(folder).resolve()
        app = home / "Moved App.app"
        subprocess.run(["ditto", "dist/Second Brain.app", app], check=True)
        check_bundle(app)
        check_redistribution(app)
        exercise(app, home, args.models)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
        print("Relocation, API, CLI, Pi, MCP, ingestion, Git rollback and signature passed.")


if __name__ == "__main__":
    main()
