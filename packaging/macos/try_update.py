"""Run a real Sparkle update between two disposable copies of the standalone app."""

import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sparkle_release import APP, SIGN_UPDATE, sign_appcast

from second_brain.macos_release import check_app_metadata

TRIAL = "Second Brain Trial"


def prepare(root: Path, bundle_id: str, url: str, env: dict[str, str]) -> Path:
    """Clone the verified bundle and publish only the newer build as a signed update."""
    info = check_app_metadata(Path.cwd(), APP)
    build = int(info["CFBundleVersion"])
    key = Ed25519PrivateKey.generate()
    info.update(
        CFBundleIdentifier=bundle_id,
        CFBundleName=TRIAL,
        CFBundleDisplayName=TRIAL,
        LSEnvironment=env,  # Sparkle relaunches through Launch Services, not this shell.
        SUFeedURL=f"{url}/appcast.xml",
        SUPublicEDKey=b64encode(key.public_key().public_bytes_raw()).decode(),
        SUEnableAutomaticChecks=True,
        SUAutomaticallyUpdate=True,
        NSAppTransportSecurity={"NSAllowsLocalNetworking": True},
    )
    live = root / f"{TRIAL}.app"
    update = root / "staging" / live.name
    update.parent.mkdir()
    print(f"Preparing {TRIAL} builds {build} → {build + 1} in {root}", flush=True)
    for app, number in ((live, build), (update, build + 1)):
        subprocess.run(["cp", "-cR", APP, app], check=True)
        info["CFBundleVersion"] = str(number)
        plist = app / "Contents/Info.plist"
        plist.resolve(strict=True).relative_to(app)
        plist.write_bytes(plistlib.dumps(info))
        # Use the fallback menu glyph so the trial is distinct from the installed app.
        (app / "Contents/Frameworks/MenuBarIcon.png").unlink(missing_ok=True)
        (app / "Contents/Resources/MenuBarIcon.png").unlink()
        # Pi's Keychain service is independent of HOME. Offer no providers in either copy.
        helper = app / "Contents/Resources/second_brain/cloud_llm/pi/pi-helper.mjs"
        helper.resolve(strict=True).relative_to(app)
        helper.write_text(
            'if (process.argv[2] !== "list-providers") process.exit(1);\nconsole.log("[]");\n'
        )
        subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)

    archive = root / "update.zip"
    ditto = ["ditto", "-c", "-k", "--keepParent", "--sequesterRsrc", "--zlibCompressionLevel", "1"]
    subprocess.run([*ditto, update, archive], check=True)
    shutil.rmtree(update)  # Leave only one launchable bundle with this ID.
    seed = b64encode(key.private_bytes_raw())
    sign_appcast(info, archive, f"{url}/{archive.name}", seed, root / "appcast.xml")
    return live


def wait_for_quit(app: Path, token: str, process: subprocess.Popen[bytes]) -> None:
    """Don't mistake the original process exiting for the end of the trial."""

    def busy() -> bool:
        # The token is in both executable paths and Sparkle's separate installer cache.
        match = subprocess.run(["/usr/bin/pgrep", "-qf", token])
        if match.returncode == 1:
            return False
        match.check_returncode()
        return True

    while True:
        eof = False
        try:
            input("Once the trial has quit, press Return to clean up: ")
        except KeyboardInterrupt:
            print("\nQuit the trial from its menu before cleaning up.")
            continue
        except EOFError:
            eof = True
        if process.poll() is not None and not busy():
            time.sleep(2)  # Allow for the handoff to Launch Services.
            users = subprocess.run(
                ["/usr/sbin/lsof", "-nPt", "+d", app / "Contents/MacOS"], stdout=subprocess.PIPE
            )
            if users.returncode == 1 and not users.stdout and not busy():
                return
        if eof:
            raise SystemExit(f"Trial may still be active. Kept files in {app.parent}")
        print("The trial is still active. Wait for it to finish before cleaning up.")


def main() -> None:
    """Keep both the feed and the disposable home available across the restart."""
    if APP.parent.is_symlink() or APP.is_symlink() or not APP.is_dir():
        raise SystemExit("Expected a local dist/Second Brain.app. Run make package first.")
    if not SIGN_UPDATE.is_file():
        raise SystemExit("Missing Sparkle sign_update. Run make package first.")
    if not sys.stdin.isatty():
        raise SystemExit("Run make update-test in an interactive terminal.")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", APP], check=True)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            route = self.path.partition("?")[0]
            if route not in ("/appcast.xml", "/update.zip"):
                self.send_error(404)
                return
            path = root / route[1:]
            self.send_response(200)
            kind = "application/xml" if path.suffix == ".xml" else "application/zip"
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with path.open("rb") as source:
                shutil.copyfileobj(source, self.wfile, 1024 * 1024)

    token = uuid.uuid4().hex
    bundle_id = f"com.secondbrain.update-test.{token}"
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, socket.socket() as backend:
        backend.bind(("127.0.0.1", 0))
        root = Path(tempfile.mkdtemp(prefix=f"sb-{token}-")).resolve()
        home = root / "home"
        env = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(home),
            "CFFIXED_USER_HOME": str(home),
            "TMPDIR": f"{home}/",
            "SECOND_BRAIN_VAULT": str(home / "vault"),
            "SECOND_BRAIN_PORT": str(backend.getsockname()[1]),
            "PYTHON_DOTENV_DISABLED": "1",
            "XDG_CACHE_HOME": str(home / "cache"),
            "HF_HOME": str(home / "hf"),
            "HF_HUB_CACHE": str(home / "hf/hub"),
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }
        try:
            home.mkdir()
            live = prepare(root, bundle_id, f"http://127.0.0.1:{server.server_port}", env)
        except BaseException:
            shutil.rmtree(root)
            raise

        threading.Thread(target=server.serve_forever, daemon=True).start()
        backend.close()
        try:
            process = subprocess.Popen(
                [live / "Contents/MacOS/SecondBrainBar"], cwd=home, env=env, start_new_session=True
            )
        except OSError:
            shutil.rmtree(root)
            raise
        # After launch, never delete the bundle on an interrupted or failed wait.
        print("Click the down arrow next to Reveal when it appears to restart and update.")
        print("After restart, right-click the three-node menu icon → Quit Second Brain Trial.")
        wait_for_quit(live, token, process)
        server.shutdown()

    installed = plistlib.loads((live / "Contents/Info.plist").read_bytes())
    print("Final build:", installed["CFBundleVersion"])
    shutil.rmtree(root)
    # Sparkle helpers can keep per-bundle data outside the disposable home.
    library = Path.home() / "Library"
    cache = library / "Caches" / bundle_id
    if cache.exists():
        shutil.rmtree(cache)
    preferences = library / "Preferences" / f"{bundle_id}.plist"
    if preferences.is_file():
        subprocess.run(["/usr/bin/defaults", "delete", bundle_id], check=True)
        preferences.unlink(missing_ok=True)  # defaults can leave an empty plist.


if __name__ == "__main__":
    main()
