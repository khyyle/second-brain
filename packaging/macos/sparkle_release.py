import argparse
import base64
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from second_brain.macos_release import check_app_metadata

DIST = Path("dist")
APP = DIST / "Second Brain.app"
SIGN_UPDATE = Path("gui/SecondBrainBar/.build/artifacts/secondbrainbar/Sparkle/bin/sign_update")
SPARKLE = "http://www.andymatuschak.org/xml-namespaces/sparkle"


def _verify(archive: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="Second Brain update ") as folder:
        subprocess.run(["ditto", "-x", "-k", archive, folder], check=True)
        copy = Path(folder) / APP.name
        if list(Path(folder).iterdir()) != [copy] or copy.is_symlink():
            raise ValueError("Expected only Second Brain.app in update ZIP")
        subprocess.run(["diff", "-qr", "--no-dereference", APP, copy], check=True)
        for name in ("SecondBrainBar", "second-brain", "node", "git"):
            executable = copy / "Contents/MacOS" / name
            if not executable.is_file() or not os.access(executable, os.X_OK):
                raise ValueError(f"Not executable after extraction: {executable}")
        subprocess.run(["codesign", "--verify", "--deep", "--strict", copy], check=True)


def _archive(archive: Path) -> None:
    with tempfile.TemporaryDirectory(dir=DIST) as folder:
        output = Path(folder) / archive.name
        subprocess.run(
            ["ditto", "-c", "-k", "--keepParent", "--sequesterRsrc", APP, output], check=True
        )
        _verify(output)
        output.replace(archive)
    print(f"Verified {archive} ({archive.stat().st_size:,} bytes)")
    if output_file := os.environ.get("GITHUB_OUTPUT"):
        with Path(output_file).open("a", encoding="utf-8") as stream:
            print(f"archive={archive.name}", file=stream)


def _release_url(info: dict, archive: Path, repository: str) -> str:
    releases = f"https://github.com/{repository}/releases"
    if info["SUFeedURL"] != f"{releases}/latest/download/appcast.xml":
        raise ValueError("Update feed does not match the release repository")
    return f"{releases}/download/v{info['CFBundleShortVersionString']}/{archive.name}"


def _appcast(info: dict, archive: Path, url: str, signature: str) -> bytes:
    """Build the XML feed Sparkle reads to find and verify this release's ZIP."""
    version = info["CFBundleShortVersionString"]
    rss = ET.Element("rss", {"version": "2.0", "xmlns:sparkle": SPARKLE})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Second Brain"
    ET.SubElement(channel, "sparkle:bundleIdentifier").text = info["CFBundleIdentifier"]
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = version
    ET.SubElement(item, "sparkle:version").text = info["CFBundleVersion"]
    ET.SubElement(item, "sparkle:shortVersionString").text = version
    ET.SubElement(item, "sparkle:minimumSystemVersion").text = info["LSMinimumSystemVersion"]
    ET.SubElement(
        item,
        "enclosure",
        {
            "url": url,
            "length": str(archive.stat().st_size),
            "type": "application/octet-stream",
            "sparkle:edSignature": signature,
        },
    )
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def _check_build(info: dict, feed: bytes) -> None:
    """Sparkle offers an update only when its build exceeds the installed build."""
    channel = ET.fromstring(feed).find("channel")
    if (
        channel is None
        or channel.findtext(f"{{{SPARKLE}}}bundleIdentifier") != info["CFBundleIdentifier"]
    ):
        raise ValueError("Expected the published Second Brain appcast")
    published = max(
        int(item.findtext(f"{{{SPARKLE}}}version") or "") for item in channel.findall("item")
    )
    if int(info["CFBundleVersion"]) <= published:
        raise ValueError(f"Increase the Mac build number above published build {published}.")


def _sign(
    info: dict, archive: Path, repository: str, key: bytes, previous: Path | None = None
) -> None:
    """Sign the ZIP, embed its signature in the feed, then sign the feed itself."""
    if not info["SUPublicEDKey"] or not key:
        raise ValueError("Configure SUPublicEDKey and the release secret SPARKLE_PRIVATE_KEY")
    private = Ed25519PrivateKey.from_private_bytes(base64.b64decode(key, validate=True))
    if private.public_key().public_bytes_raw() != base64.b64decode(info["SUPublicEDKey"]):
        raise ValueError("Signing key does not match the app's SUPublicEDKey")
    url = _release_url(info, archive, repository)
    if previous is not None:
        # Installed copies trust the key that signed the published feed.
        subprocess.run([SIGN_UPDATE, "-f", "-", "--verify", previous], input=key, check=True)
        _check_build(info, previous.read_bytes())
    _verify(archive)
    with tempfile.TemporaryDirectory(dir=DIST) as folder:
        feed = Path(folder) / "appcast.xml"
        sign_appcast(info, archive, url, key, feed)
        feed.replace(DIST / feed.name)


def sign_appcast(info: dict, archive: Path, url: str, key: bytes, feed: Path) -> None:
    """Sign and verify a Sparkle update for a release or local rehearsal."""
    # Sparkle's `-f -` reads the private key from stdin so it stays out of process listings.
    tool = [SIGN_UPDATE, "-f", "-"]
    signature = subprocess.check_output([*tool, "-p", archive], input=key).decode().strip()
    subprocess.run([*tool, "--verify", archive, signature], input=key, check=True)
    feed.write_bytes(_appcast(info, archive, url, signature))
    subprocess.run([*tool, feed], input=key, check=True)
    subprocess.run([*tool, "--verify", feed], input=key, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Package, compare and sign Second Brain releases for Sparkle."
    )
    parser.add_argument("action", choices=("archive", "sign"))
    args = parser.parse_args()
    if DIST.is_symlink() or APP.is_symlink() or not APP.is_dir():
        raise SystemExit("Expected a local dist/Second Brain.app. Run make package first.")
    info = check_app_metadata(Path.cwd(), APP)
    archive = DIST / f"Second-Brain-{info['CFBundleShortVersionString']}-arm64.zip"
    if args.action == "archive":
        _archive(archive)
    else:
        previous = os.environ.get("PUBLISHED_APPCAST")
        _sign(
            info,
            archive,
            os.environ["GITHUB_REPOSITORY"],
            sys.stdin.buffer.read().strip(),
            Path(previous) if previous else None,
        )
