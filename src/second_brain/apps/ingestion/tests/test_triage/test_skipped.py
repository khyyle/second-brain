"""Tests for the skipped-source holding folder."""

from __future__ import annotations

from second_brain.apps.ingestion.services.triage.skipped import purge_skipped
from second_brain.pipeline_config import PipelineConfig


def test_purge_skipped_removes_folder(config: PipelineConfig) -> None:
    skipped = config.raw_dir / ".skipped" / "chatgpt"
    skipped.mkdir(parents=True, exist_ok=True)
    (skipped / "junk.md").write_text("y", encoding="utf-8")

    purge_skipped(config.raw_dir)

    assert not (config.raw_dir / ".skipped").exists()


def test_purge_skipped_noop_when_absent(config: PipelineConfig) -> None:
    purge_skipped(config.raw_dir)  # must not raise
