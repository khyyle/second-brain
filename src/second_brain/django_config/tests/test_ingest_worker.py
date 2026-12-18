"""Run a real ingest process: a parser crash and a requested shutdown are different."""

import sqlite3
import subprocess
import sys
import time
from pathlib import Path


def test_respawn_continues_past_crash_and_sigterm_releases_the_next_claim(backend_env):
    vault = Path(backend_env["SECOND_BRAIN_VAULT"])
    vault.mkdir()
    worker = """
import django, json, time
from pathlib import Path
django.setup()
from django.core.management import call_command
from second_brain.apps.ingestion import worker
from second_brain.apps.ingestion.services.parsing import text_handler
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.apps.ingestion.services.triage import worker as triage
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
call_command('migrate', verbosity=0)
config = get_pipeline_config()
config.ensure_directories()
for name in ('crashed', 'interrupted'):
    path = config.drops_dir / 'documents' / (name + '.md')
    path.write_text(name)
    row = Manifest().record_pending(path, 'documents')
    if name == 'crashed':
        row.status = 'processing'
        row.save()
chat = config.drops_dir / 'chatgpt' / 'chats.json'
chat.write_text(json.dumps([{'title': 'Wake', 'mapping': {'1': {'message': {
    'author': {'role': 'user'}, 'content': {'parts': ['hello']}}}}}]))
Manifest().record_pending(chat, 'chatgpt')

def wait_for_chat(stop, wake):
    if wake.wait(10) and (config.raw_dir / 'chatgpt' / 'wake.md').is_file():
        (config.data_dir / 'triage-woke').touch()
    stop.wait(20)

def stall(path, directory):
    (config.data_dir / 'in-parser').touch()
    time.sleep(60)

text_handler.process_text_file = stall
triage.run_triage = wait_for_chat
worker.main()
"""
    # SIGKILL can leave private output behind. Only abandoned attempt directories
    # are disposable, not unrelated directories or targets of symlinks.
    scratch = vault / ".backend/parser-output"
    abandoned = scratch / "attempt-old"
    abandoned.mkdir(parents=True)
    (abandoned / "partial.md").touch()
    keep = scratch / "unrelated"
    keep.mkdir()
    (scratch / "attempt-link").symlink_to(keep, target_is_directory=True)
    process = subprocess.Popen(
        [sys.executable, "-c", worker], env={**backend_env, "SECOND_BRAIN_INGEST_RESPAWN": "1"}
    )
    try:
        deadline = time.monotonic() + 15
        while not all((vault / marker).is_file() for marker in ("in-parser", "triage-woke")):
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.03)
        process.terminate()
        assert process.wait(timeout=5) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    with sqlite3.connect(vault / "manifest.db") as db:
        rows = {
            Path(path).name: (state, error)
            for path, state, error in db.execute("SELECT file_path,status,error FROM manifest")
        }
    assert rows == {
        "chats.json": ("complete", None),
        "crashed.md": ("failed", "The parser stopped unexpectedly while reading this file."),
        "interrupted.md": ("pending", None),
    }
    assert (vault / "drops/documents/interrupted.md").is_file()
    assert not (vault / "raw/documents/interrupted.md").exists()
    assert set(scratch.iterdir()) == {keep, scratch / "attempt-link"}
