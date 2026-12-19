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
from threading import Event
django.setup()
from django.core.management import call_command
from second_brain.apps.ingestion import worker
from second_brain.apps.ingestion.services.parsing import pdf_handler, text_handler
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.apps.ingestion.services.triage import worker as triage
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
call_command('migrate', verbosity=0)
config = get_pipeline_config()
config.ensure_directories()
for name in ('crashed.md', 'interrupted.pdf'):
    path = config.drops_dir / 'documents' / name
    path.write_text(name)
    row = Manifest().record_pending(path, 'documents')
    if name == 'crashed.md':
        row.status = 'processing'
        row.save()
chat = config.drops_dir / 'chatgpt' / 'chats.json'
chat.write_text(json.dumps([{'title': 'Wake', 'mapping': {'1': {'message': {
    'author': {'role': 'user'}, 'content': {'parts': ['hello']}}}}}]))
Manifest().record_pending(chat, 'chatgpt')

stopping = Event()

def wait_for_chat(stop, wake):
    if wake.wait(10) and (config.raw_dir / 'chatgpt' / 'wake.md').is_file():
        (config.data_dir / 'triage-woke').touch()
    if stop.wait(20):
        stopping.set()

def stall_pdf(*args, **kwargs):
    for name in ('late.md', 'finishing.txt'):
        path = config.drops_dir / 'documents' / name
        path.write_text(name)
        Manifest().record_pending(path, 'documents')
    time.sleep(60)

parse_text = text_handler.process_text_file

def finish_on_shutdown(path, directory):
    md = parse_text(path, directory)
    if path.name == 'finishing.txt':
        (config.data_dir / 'text-staged').touch()
        assert stopping.wait(10)
    return md

pdf_handler.process_pdf_sync = stall_pdf
text_handler.process_text_file = finish_on_shutdown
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
        markers = ("triage-woke", "raw/documents/late.md", "text-staged")
        while not all((vault / marker).is_file() for marker in markers):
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
        "interrupted.pdf": ("pending", None),
        "late.md": ("complete", None),
        "finishing.txt": ("complete", None),
    }
    assert (vault / "drops/documents/interrupted.pdf").is_file()
    assert not (vault / "raw/documents/interrupted.md").exists()
    assert "finishing.txt" in (vault / "raw/documents/finishing.md").read_text()
    assert set(scratch.iterdir()) == {keep, scratch / "attempt-link"}


def test_lightweight_loop_failure_stops_worker_during_standard_parse(backend_env):
    vault = Path(backend_env["SECOND_BRAIN_VAULT"])
    vault.mkdir()
    worker = """
import django, time
from threading import Event
django.setup()
from django.core.management import call_command
from second_brain.apps.ingestion import worker
from second_brain.apps.ingestion.services import file_ingestion
from second_brain.apps.ingestion.services.parsing import pdf_handler
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
call_command('migrate', verbosity=0)
config = get_pipeline_config()
config.ensure_directories()
path = config.drops_dir / 'documents' / 'innocent.pdf'
path.write_text('still parsing')
Manifest().record_pending(path, 'documents')
parsing = Event()

def stall_pdf(*args, **kwargs):
    parsing.set()
    time.sleep(60)

process = file_ingestion.process_next_file

def fail_text_loop(config, *, lane, **kwargs):
    if lane == 'lightweight':
        assert parsing.wait(5)
        raise RuntimeError('lost text queue')
    return process(config, lane=lane, **kwargs)

pdf_handler.process_pdf_sync = stall_pdf
file_ingestion.process_next_file = fail_text_loop
worker.main()
"""
    result = subprocess.run(
        [sys.executable, "-c", worker], env=backend_env, capture_output=True, timeout=10
    )
    assert result.returncode != 0 and b"lost text queue" in result.stderr
    with sqlite3.connect(vault / "manifest.db") as db:
        assert db.execute("SELECT status FROM manifest").fetchall() == [("pending",)]
