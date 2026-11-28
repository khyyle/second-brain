"""Batch ingestion skips redundant copies and unpacks chat exports before documents."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from second_brain.apps.ingestion.services import file_ingestion
from second_brain.apps.ingestion.services.batch_ingestion import ingest_pending_files
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.apps.ingestion.services.triage.classification import TriageDecision, TriageResult
from second_brain.pipeline_config import PipelineConfig, SourceConfig

CONTENT = "# Notes\n\nSame bytes in every copy.\n"


@pytest.fixture
def watched_dir(tmp_path: Path) -> Path:
    path = tmp_path / "watched"
    path.mkdir()
    return path


@pytest.fixture
def scan_config(config: PipelineConfig, watched_dir: Path) -> PipelineConfig:
    """The test config with a drop lane and one watched folder, both taking Markdown."""
    return PipelineConfig(
        data_dir=config.data_dir,
        sources={
            "documents": SourceConfig(path=config.drops_dir / "documents", file_types=("md",)),
            "watched": SourceConfig(path=watched_dir, file_types=("md",)),
        },
    )


def _record_ingested(
    manifest: Manifest, config: PipelineConfig, path: Path, raw_output: str
) -> None:
    """Record `path` as ingested, with its raw Markdown present on disk."""
    raw = config.raw_dir / raw_output
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(CONTENT, encoding="utf-8")
    manifest.mark_processing(path, "documents")
    manifest.mark_complete(path, raw_output=raw_output)


def _scan(config: PipelineConfig, manifest: Manifest) -> list[Path]:
    processed: list[Path] = []
    ingest_pending_files(config, manifest, lambda path, _source: processed.append(path))
    return processed


def test_redropped_copy_under_new_name_leaves_the_drop_queue(
    scan_config: PipelineConfig, manifest: Manifest, watched_dir: Path
) -> None:
    original = watched_dir / "original.md"
    original.write_text(CONTENT, encoding="utf-8")
    _record_ingested(manifest, scan_config, original, "watched/original.md")
    copy = scan_config.drops_dir / "documents" / "copy.md"
    copy.write_text(CONTENT, encoding="utf-8")

    processed = _scan(scan_config, manifest)

    assert copy not in processed
    assert not copy.exists()
    entry = manifest.get_entry(copy)
    assert entry is not None
    assert entry.status == "duplicate"


def test_redropped_copy_under_same_name_leaves_the_drop_queue(
    scan_config: PipelineConfig, manifest: Manifest
) -> None:
    dropped = scan_config.drops_dir / "documents" / "paper.md"
    dropped.write_text(CONTENT, encoding="utf-8")
    _record_ingested(manifest, scan_config, dropped, "documents/paper.md")

    processed = _scan(scan_config, manifest)

    assert dropped not in processed
    assert not dropped.exists()


def test_already_ingested_watched_original_is_left_in_place(
    scan_config: PipelineConfig, manifest: Manifest, watched_dir: Path
) -> None:
    original = watched_dir / "original.md"
    original.write_text(CONTENT, encoding="utf-8")
    _record_ingested(manifest, scan_config, original, "watched/original.md")

    processed = _scan(scan_config, manifest)

    assert original not in processed
    assert original.exists()


def test_all_exports_are_unpacked_before_documents_regardless_of_source_order(
    config: PipelineConfig, manifest: Manifest
) -> None:
    sources = {
        "documents": SourceConfig(path=config.drops_dir / "documents", file_types=("md",)),
        "chatgpt": SourceConfig(path=config.drops_dir / "chatgpt", file_types=("json",)),
    }
    mixed = config.model_copy(update={"sources": sources})
    document = sources["documents"].path / "a.md"
    exports = [sources["chatgpt"].path / name for name in ("b.json", "a.json")]
    for source in (document, *exports):
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(source.name, encoding="utf-8")
    processed: list[Path] = []

    ingest_pending_files(mixed, manifest, lambda path, _source: processed.append(path))

    assert processed == sorted(exports) + [document]


def test_unpacked_chats_exist_before_document_parsing(
    config: PipelineConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = {
        "documents": SourceConfig(path=config.drops_dir / "documents", file_types=("md",)),
        "chatgpt": SourceConfig(path=config.drops_dir / "chatgpt", file_types=("json",)),
    }
    mixed = config.model_copy(update={"sources": sources})
    (sources["documents"].path / "notes.md").write_text(CONTENT, encoding="utf-8")
    export = sources["chatgpt"].path / "conversations.json"
    export.write_text(
        json.dumps(
            [
                {
                    "title": "Batch chat",
                    "id": "batch123",
                    "mapping": {
                        "node": {
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": ["A conversation to import"]},
                            }
                        }
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    ingest_file = file_ingestion.ingest_file
    published: list[str] = []

    def observe_parse(
        path: Path, config: PipelineConfig, manifest: Manifest, source_type: str
    ) -> bool:
        if source_type == "documents":
            published.extend(
                str(chat.relative_to(config.raw_dir))
                for chat in (config.raw_dir / "chatgpt").glob("*.md")
            )
        return ingest_file(path, config, manifest, source_type=source_type)

    monkeypatch.setattr(
        "second_brain.apps.ingestion.services.ingestion_runs.ingest_file", observe_parse
    )
    monkeypatch.setattr(
        "second_brain.apps.ingestion.services.triage.pipeline.triage_file",
        lambda *_args: TriageResult(decision=TriageDecision.WORTHWHILE, confidence=1.0),
    )

    from second_brain.apps.ingestion.services.ingestion_runs import run_ingestion

    imported = run_ingestion(mixed, {"drops_only": True})

    assert imported["failed"] == 0
    assert published == ["chatgpt/batch-chat-batch123.md"]
