"""Tests for the skipped-source holding folder."""

from __future__ import annotations

from second_brain.apps.ingestion.services.file_ingestion import recover_files
from second_brain.apps.ingestion.services.triage.pipeline import find_untriaged_sources
from second_brain.apps.ingestion.services.triage.skipped import purge_skipped
from second_brain.apps.ingestion.services.triage.triage_decisions import TriageStore
from second_brain.pipeline_config import PipelineConfig


def test_interrupted_skip_is_not_purged_and_returns_to_triage(
    config: PipelineConfig, triage_store: TriageStore
) -> None:
    skipped = config.raw_dir / ".skipped" / "chatgpt"
    skipped.mkdir(parents=True)
    (skipped / "junk.md").write_text("skip")
    triage_store.record("chatgpt/junk.md", "skip", 1.0)
    # A hard stop after the rename but before the verdict's transaction committed.
    (skipped / "lost.md").write_text("undecided")

    # A build can finish before the ingestion worker restarts.
    purge_skipped(config.raw_dir)
    recover_files(config.data_dir, respawn=True)
    assert find_untriaged_sources(config, triage_store) == ["chatgpt/lost.md"]
    assert (config.raw_dir / "chatgpt/lost.md").read_text() == "undecided"
    assert not (config.raw_dir / "chatgpt/junk.md").exists()

    purge_skipped(config.raw_dir)

    assert not (config.raw_dir / ".skipped").exists()


def test_purge_skipped_noop_when_absent(config: PipelineConfig) -> None:
    purge_skipped(config.raw_dir)  # must not raise
