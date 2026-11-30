"""Drive the watcher and file worker together using real drops and parsed outputs."""

import json
from pathlib import Path

from second_brain.apps.ingestion.services.file_ingestion import process_next_file
from second_brain.apps.ingestion.services.source_watching import SourceWatcher
from second_brain.apps.library.models import Source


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


def test_identical_bytes_with_only_a_failed_row_are_not_duplicates(config, manifest):
    failed = config.drops_dir / "documents" / "failed.md"
    failed.write_text("same bytes")
    good = failed.with_name("second.md")
    good.write_bytes(failed.read_bytes())
    watcher = SourceWatcher()
    watcher.scan(config)
    watcher.scan(config)
    Source.objects.filter(pk=str(failed)).update(status="failed", error="unavailable")
    assert process_next_file(config)
    assert manifest.get_entry(good).status == "complete"
    assert "same bytes" in (config.raw_dir / "documents/second.md").read_text()


def test_replaced_drop_is_not_consumed_using_old_bytes(config, monkeypatch):
    from second_brain.apps.ingestion.services import source_watching
    from second_brain.file_hashing import hash_file

    drop = config.drops_dir / "documents" / "note.md"
    drop.write_text("initial")
    watcher = SourceWatcher()
    watcher.scan(config)
    watcher.scan(config)
    assert process_next_file(config)
    drop.write_text("initial")
    watcher.scan(config)

    def replace_after_read(path):
        digest = hash_file(path)
        new = path.with_suffix(".replacement")
        new.write_text("new version")
        new.replace(path)
        return digest

    with monkeypatch.context() as patch:
        patch.setattr(source_watching, "hash_file", replace_after_read)
        watcher.scan(config)
    assert drop.read_text() == "new version"
    watcher.scan(config)
    assert not process_next_file(config)
    watcher.scan(config)
    assert process_next_file(config)
    assert "new version" in (config.raw_dir / "documents" / "note.md").read_text()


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
