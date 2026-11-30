"""Tests for routing one dropped file to its parser."""

from __future__ import annotations

import json

from second_brain.apps.ingestion.services.file_ingestion import process_next_file
from second_brain.apps.ingestion.services.parsing.pdf_routing import UNREADABLE_PDF_REASON
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.pipeline_config import PipelineConfig


def test_a_file_that_isnt_an_export_is_marked_failed_without_raising(
    config: PipelineConfig, manifest: Manifest
) -> None:
    drop = config.drops_dir / "chatgpt/conversations.json"
    drop.write_text('{"not": "an export"}', encoding="utf-8")

    manifest.record_pending(drop, "chatgpt")
    assert process_next_file(config)
    assert not process_next_file(config)

    entry = manifest.get_entry(drop)
    assert entry is not None
    assert entry.status == "failed"
    assert manifest.get_ingest_failures()[str(drop)]
    assert drop.exists()


def test_a_damaged_pdf_fails_with_a_plain_reason(
    config: PipelineConfig, manifest: Manifest
) -> None:
    drop = config.drops_dir / "documents" / "truncated.pdf"
    drop.write_bytes(b"%PDF-1.4\n% truncated during upload\n")

    manifest.record_pending(drop, "documents")
    assert process_next_file(config)

    assert manifest.get_ingest_failures() == {str(drop): UNREADABLE_PDF_REASON}


def test_a_text_file_is_ingested_and_its_drop_copy_removed(
    config: PipelineConfig, manifest: Manifest
) -> None:
    drop = config.drops_dir / "documents" / "notes.md"
    drop.write_text("# Notes\n\nSome text.\n", encoding="utf-8")

    manifest.record_pending(drop, "documents")
    assert process_next_file(config)

    assert (config.raw_dir / "documents" / "notes.md").is_file()
    assert not drop.exists()


def test_invalid_export_filename_leaves_no_partial_chats(
    config: PipelineConfig, manifest: Manifest
) -> None:
    drop = config.drops_dir / "chatgpt" / "chats.JSON"
    conversation = {
        "title": "Notes",
        "id": "first",
        "mapping": {
            "node": {"message": {"author": {"role": "user"}, "content": {"parts": ["one"]}}}
        },
    }
    drop.write_text(json.dumps([conversation, {**conversation, "id": "bad/path"}]))

    manifest.record_pending(drop, "chatgpt")
    assert process_next_file(config)
    assert (
        manifest.get_ingest_failures()[str(drop)]
        == "The parser produced an invalid output filename."
    )
    assert not list(config.raw_dir.rglob("*.md"))
    assert drop.exists()
