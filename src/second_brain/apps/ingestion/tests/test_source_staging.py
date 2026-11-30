"""Watched originals retain their identities, retries and output names across copies."""

from pathlib import Path

import pytest

from second_brain.apps.ingestion.services.file_ingestion import process_next_file
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.apps.ingestion.services.source_watching import SourceWatcher
from second_brain.apps.library.models import Source
from second_brain.file_hashing import hash_file
from second_brain.pipeline_config import PipelineConfig


def _discover(config: PipelineConfig) -> None:
    watcher = SourceWatcher()
    watcher.scan(config)
    watcher.scan(config)


@pytest.mark.parametrize("second_extension", ["md", "txt"])
def test_same_named_watched_inputs_keep_distinct_stable_output_names(
    watched_config: PipelineConfig, manifest: Manifest, second_extension: str
) -> None:
    watched = watched_config.sources["research"].path
    first = watched / "first/notes.md"
    second = watched / f"second/notes.{second_extension}"
    for original, content in ((first, "first content"), (second, "second content")):
        original.parent.mkdir()
        original.write_text(content, encoding="utf-8")

    _discover(watched_config)
    assert process_next_file(watched_config) and process_next_file(watched_config)
    first_copy = manifest.get_origin_copy(first)
    second_copy = manifest.get_origin_copy(second)
    assert first_copy.raw_output_path == "research/notes.md"
    assert second_copy.raw_output_path == "research/notes-2.md"
    assert "first content" in (watched_config.raw_dir / first_copy.raw_output_path).read_text()
    assert "second content" in (watched_config.raw_dir / second_copy.raw_output_path).read_text()

    second.write_text("updated second content", encoding="utf-8")
    _discover(watched_config)
    assert process_next_file(watched_config)
    updated = manifest.get_origin_copy(second)
    assert updated.file_path == second_copy.file_path
    assert updated.raw_output_path == second_copy.raw_output_path
    assert (
        "updated second content" in (watched_config.raw_dir / updated.raw_output_path).read_text()
    )
    assert not process_next_file(watched_config)


@pytest.mark.parametrize("repair", ["original", "copy", "missing-copy"])
def test_retry_uses_repaired_bytes_and_preserves_origin_and_lane(
    watched_config, manifest, api_client, repair
):
    original = watched_config.sources["research"].path / "notes.md"
    original.write_text("first version")
    _discover(watched_config)
    copy = Path(manifest.get_origin_copy(original).file_path)
    Source.objects.filter(pk=str(copy)).update(status="failed", error="unavailable")
    if repair == "missing-copy":
        copy.unlink()
    else:
        (original if repair == "original" else copy).write_text("repaired")
    response = api_client.post(
        "/v1/imports/retry", {"file_path": str(copy)}, content_type="application/json"
    )
    assert response.status_code == 202
    assert response.json()["status"] == "pending" and response.json()["error"] is None
    assert process_next_file(watched_config)
    entry = manifest.get_origin_copy(original)
    assert entry.status == "complete" and entry.origin_sha256 == hash_file(original)
    assert entry.source_type == "research"
    expected = "first version" if repair == "missing-copy" else "repaired"
    assert expected in (watched_config.raw_dir / "research/notes.md").read_text()
    _discover(watched_config)
    assert not process_next_file(watched_config)


def test_changed_legacy_original_keeps_its_existing_output_name(watched_config, manifest):
    original = watched_config.sources["research"].path / "notes.md"
    original.write_text("old content")
    raw = watched_config.raw_dir / "research/notes.md"
    raw.parent.mkdir()
    raw.write_text("old output")
    legacy = manifest.record_pending(original, "research")
    Source.objects.filter(pk=legacy.pk).update(status="complete", raw_output="research/notes.md")
    _discover(watched_config)
    assert not process_next_file(watched_config)
    original.write_text("new content")
    _discover(watched_config)
    assert process_next_file(watched_config)
    assert manifest.get_entry(original) is None
    assert manifest.get_origin_copy(original).raw_output_path == "research/notes.md"
    assert "new content" in raw.read_text()


@pytest.mark.parametrize("missing", ["pending copy", "published output"])
def test_rescan_recovers_a_missing_copy_or_output(watched_config, manifest, missing):
    original = watched_config.sources["research"].path / "notes.md"
    original.write_text("source content")
    _discover(watched_config)
    path = Path(manifest.get_origin_copy(original).file_path)
    output = watched_config.raw_dir / "research/notes.md"
    if missing == "published output":
        assert process_next_file(watched_config)
        output.unlink()
    else:
        path.unlink()
    _discover(watched_config)
    assert process_next_file(watched_config)
    assert manifest.get_origin_copy(original).file_path == str(path)
    assert "source content" in output.read_text()
