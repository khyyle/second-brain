"""Drive the watcher and file worker together using real drops and parsed outputs."""

import json
from pathlib import Path

from second_brain.apps.ingestion.services.file_ingestion import process_next_file
from second_brain.apps.ingestion.services.source_watching import SourceWatcher


def test_duplicate_content_keeps_its_origin_and_consumes_redundant_copies(
    watched_config, manifest
):
    dropped = watched_config.drops_dir / "documents/notes.md"
    dropped.write_text("shared content")
    watcher = SourceWatcher()
    watcher.scan(watched_config)
    watcher.scan(watched_config)
    assert process_next_file(watched_config)
    watcher.scan(watched_config)
    original = watched_config.sources["research"].path / "other.md"
    original.write_text("shared content")
    dropped.write_text("shared content")  # A second copy of the already-published file.
    watcher.scan(watched_config)
    watcher.scan(watched_config)
    assert not dropped.exists()
    assert manifest.get_entry(dropped).status == "complete"
    assert process_next_file(watched_config)
    duplicate = manifest.get_origin_copy(original)
    assert duplicate.status == "duplicate" and duplicate.raw_output_path == "documents/notes.md"
    assert not Path(duplicate.file_path).exists()
    assert original.exists()
    assert not process_next_file(watched_config)


def test_export_is_published_before_waiting_document(config, manifest):
    document = config.drops_dir / "documents/first.md"
    document.write_text("a waiting document")
    export = config.drops_dir / "chatgpt/conversations.json"
    export.write_text(
        json.dumps(
            [
                {
                    "title": "Useful chat",
                    "id": "abc123",
                    "mapping": {
                        "node": {
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": ["Hello"]},
                            }
                        }
                    },
                }
            ]
        )
    )
    watcher = SourceWatcher()
    watcher.scan(config)
    watcher.scan(config)
    assert process_next_file(config)
    assert manifest.get_entry(document).status == "pending"
    assert (config.raw_dir / "chatgpt/useful-chat-abc123.md").is_file()
    assert process_next_file(config)
    assert (config.raw_dir / "documents/first.md").is_file()
