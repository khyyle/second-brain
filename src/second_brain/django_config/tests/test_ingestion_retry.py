"""Exercise file retry, concurrent intake and recovery without any ingest job."""

import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.ingestion.services.file_ingestion import process_next_file
from second_brain.apps.ingestion.services.parsing import text_handler
from second_brain.apps.ingestion.services.source_watching import SourceWatcher
from second_brain.apps.library.models import Source
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
from second_brain.errors import SecondBrainError

JSON = {"content_type": "application/json"}


@pytest.mark.parametrize("selection", ["selected", "watched", "drops"])
def test_retry_only_the_failed_file(api_client, config, tmp_path, monkeypatch, selection):
    folder = tmp_path / "originals"
    folder.mkdir()
    good, bad = (folder / name for name in ("good.md", "bad.md"))
    for path in (good, bad):
        path.write_text(path.name)

    if selection == "selected":
        assert (
            api_client.post("/v1/imports", {"paths": [str(good), str(bad)]}, **JSON).status_code
            == 202
        )
    else:
        if selection == "watched":
            assert (
                api_client.put(
                    "/v1/watched-folders",
                    [
                        {
                            "name": "research",
                            "path": str(folder),
                            "file_types": ["md"],
                            "enabled": True,
                        }
                    ],
                    **JSON,
                ).status_code
                == 200
            )
        else:
            for path in (good, bad):
                (config.drops_dir / "documents" / path.name).write_bytes(path.read_bytes())
        watcher = SourceWatcher()
        watcher.scan(get_pipeline_config())
        watcher.scan(get_pipeline_config())

    calls = []
    parse = text_handler.process_text_file

    def fail_once(path, output_dir):
        calls.append(path.name)
        if path.name == "bad.md" and calls.count("bad.md") == 1:
            raise SecondBrainError("Could not parse the first version.")
        return parse(path, output_dir)

    monkeypatch.setattr(text_handler, "process_text_file", fail_once)
    while process_next_file(get_pipeline_config()):
        pass
    failed = Source.objects.get(status="failed")
    assert failed.error == "Could not parse the first version."
    managed = Path(failed.file_path)
    if selection != "drops":
        managed.unlink()
        bad.write_text("Repaired original")
    else:
        managed.write_text("Repaired copy")
    response = api_client.post("/v1/imports/retry", {"file_path": str(managed)}, **JSON)
    assert response.status_code == 202, response.content
    assert process_next_file(get_pipeline_config())
    assert not process_next_file(get_pipeline_config())
    failed.refresh_from_db()
    assert (failed.status, failed.error) == ("complete", None)
    assert "Repaired" in (config.raw_dir / failed.raw_output).read_text()
    assert sorted(calls) == ["bad.md", "bad.md", "good.md"]
    assert not BuildRun.objects.exists()


def test_remove_active_and_waiting_files_and_submit_another_during_parse(
    api_client, config, tmp_path, monkeypatch
):
    first, waiting, late = [tmp_path / f"{name}.md" for name in ("a", "b", "c")]
    for original in (first, waiting, late):
        original.write_text(original.name)

    def submit(*paths):
        response = api_client.post("/v1/imports", {"paths": list(map(str, paths))}, **JSON)
        assert response.status_code == 202, response.content
        return [row["file_path"] for row in response.json()["files"]]

    copies = submit(first, waiting)
    parse = text_handler.process_text_file
    # Observe the actual HTTP outcomes outside of parse: parser errors are caught
    # and intentionally recorded on the file instead of propagating to the caller.
    responses = []

    def change_inputs(path, output_dir):
        parsed = parse(path, output_dir)
        for copy in copies:
            responses.append(
                api_client.delete("/v1/imports?" + urlencode({"file_path": copy})).status_code
            )
        submit(late)
        return parsed

    with monkeypatch.context() as patch:
        patch.setattr(text_handler, "process_text_file", change_inputs)
        assert process_next_file(config)
    assert responses == [204, 204]
    assert not list(config.raw_dir.rglob("*.md"))
    assert [Path(row["file_path"]).name for row in api_client.get("/v1/imports").json()] == [
        late.name
    ]
    assert process_next_file(config)
    assert (config.raw_dir / "documents/c.md").is_file()
    assert not process_next_file(config)


def test_two_shutdown_kills_do_not_strand_the_file_queue(backend_env):
    """Use a real worker and SIGKILL; only the deliberately stalled parser is fake."""
    vault = Path(backend_env["SECOND_BRAIN_VAULT"])
    vault.mkdir()
    subprocess.run(
        [sys.executable, "manage.py", "migrate", "--noinput", "--verbosity=0"],
        env=backend_env,
        check=True,
        timeout=30,
    )
    setup = """
import django
django.setup()
from second_brain.apps.ingestion.services.source_watching import SourceWatcher
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
config = get_pipeline_config()
config.ensure_directories()
for name in ('first', 'second', 'third'):
    (config.drops_dir / 'documents' / f'{name}.md').write_text(name)
w = SourceWatcher()
w.scan(config)
w.scan(config)
"""
    subprocess.run([sys.executable, "-c", setup], env=backend_env, check=True, timeout=30)
    worker = """
import django, sys, time
django.setup()
from second_brain.apps.ingestion.services.parsing import text_handler
from second_brain.apps.ingestion import worker
if sys.argv.pop() == 'stall':
    text_handler.process_text_file = lambda *args, **kwargs: time.sleep(90)
worker.main()
"""
    previous_claim = None
    for mode in ("stall", "stall", "finish"):
        process = subprocess.Popen([sys.executable, "-c", worker, mode], env=backend_env)
        try:
            deadline = time.monotonic() + 15
            # On the second start, the DB can still say 'processing' before the new
            # worker owns the lock. Wait for this attempt's claim, not the old row.
            while True:
                with sqlite3.connect(vault / "manifest.db") as db:
                    rows = db.execute("SELECT status, updated_at FROM manifest").fetchall()
                if mode == "stall":
                    live = [stamp for state, stamp in rows if state == "processing"]
                    if live and live[0] != previous_claim:
                        previous_claim = live[0]
                        break
                elif len(rows) == 3 and all(state == "complete" for state, _ in rows):
                    break
                assert process.poll() is None and time.monotonic() < deadline, rows
                time.sleep(0.04)
        finally:
            if mode == "stall":
                process.kill()
            else:
                process.terminate()
            process.wait(timeout=10)
    assert sorted(path.stem for path in vault.glob("raw/documents/*.md")) == [
        "first",
        "second",
        "third",
    ]
