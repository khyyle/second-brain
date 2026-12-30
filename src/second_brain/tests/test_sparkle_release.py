import base64
import xml.etree.ElementTree as ET
from pathlib import Path
from runpy import run_path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SCRIPT = Path(__file__).resolve().parents[3] / "packaging/macos/sparkle_release.py"
release = run_path(str(SCRIPT))
SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
INFO = {
    "CFBundleIdentifier": "test.app",
    "CFBundleVersion": "42",
    "CFBundleShortVersionString": "1.2.3",
    "LSMinimumSystemVersion": "15.0",
    "SUFeedURL": "https://github.com/test/app/releases/latest/download/appcast.xml",
}


def test_latest_feed_pins_the_exact_release_archive(tmp_path: Path) -> None:
    archive = tmp_path / "update.zip"
    archive.write_bytes(b"payload")
    url = release["_release_url"](INFO, archive, "test/app")
    xml = release["_appcast"](INFO, archive, url, "signed")
    channel = ET.fromstring(xml).find("channel")
    assert channel.findtext(SPARKLE + "bundleIdentifier") == "test.app"
    item = channel.find("item")
    assert item.findtext(SPARKLE + "version") == "42"
    assert item.findtext(SPARKLE + "shortVersionString") == "1.2.3"
    assert item.findtext(SPARKLE + "minimumSystemVersion") == "15.0"
    assert item.find("enclosure").attrib == {
        "url": "https://github.com/test/app/releases/download/v1.2.3/update.zip",
        "length": "7",
        "type": "application/octet-stream",
        SPARKLE + "edSignature": "signed",
    }
    with pytest.raises(ValueError, match="repository"):
        release["_release_url"](INFO, archive, "other/app")


def test_new_marketing_version_must_advance_the_published_build() -> None:
    feed = b"""<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
        <channel><sparkle:bundleIdentifier>test.app</sparkle:bundleIdentifier>
        <item><sparkle:version>42</sparkle:version></item>
        <item><sparkle:version>9</sparkle:version></item></channel></rss>"""
    for build in ("41", "42"):
        with pytest.raises(ValueError, match="above published build 42"):
            release["_check_build"]({**INFO, "CFBundleVersion": build}, feed)
    release["_check_build"]({**INFO, "CFBundleVersion": "43"}, feed)
    with pytest.raises(ValueError, match="appcast"):
        release["_check_build"](INFO, feed.replace(b"test.app", b"other.app"))


def test_cannot_sign_with_missing_or_mismatched_keys(tmp_path: Path) -> None:
    private = base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw())
    other = base64.b64encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw()).decode()
    for public, key in [("", private), (other, b""), (other, private)]:
        with pytest.raises(ValueError, match="SUPublicEDKey"):
            release["_sign"](
                {**INFO, "SUPublicEDKey": public}, tmp_path / "app.zip", "test/app", key
            )
