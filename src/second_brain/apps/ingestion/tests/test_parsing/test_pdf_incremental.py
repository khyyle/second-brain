"""Exercise PDF page reuse with the real manifest and parser selection, without MLX."""

import hashlib
from pathlib import Path

import pytest

from second_brain.apps.ingestion.services.parsing import lighton, pdf_handler
from second_brain.apps.ingestion.services.parsing.ocr_parser import LightOnParser, RenderedPage
from second_brain.apps.ingestion.services.parsing.pdf_handler import process_pdf_sync
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.pipeline_config import ParsingConfig, PipelineConfig


@pytest.fixture
def pages(monkeypatch: pytest.MonkeyPatch) -> list[RenderedPage]:
    rendered = [RenderedPage(i, f"png-{i}".encode()) for i in range(1, 4)]
    monkeypatch.setattr(pdf_handler, "_render_pdf_pages", lambda path: rendered)
    monkeypatch.setattr(pdf_handler, "check_parser_available", lambda lane: None)
    return rendered


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, pages: list[RenderedPage]) -> list[tuple[str, int]]:
    seen: list[tuple[str, int]] = []

    def transcribe(self: LightOnParser, batch: list[RenderedPage]) -> list[str]:
        seen.extend((self.precision, p.page_number) for p in batch)
        return [f"{self.precision} page {p.page_number}" for p in batch]

    monkeypatch.setattr(LightOnParser, "parse_pages", transcribe)
    return seen


def test_first_run_ocrs_all_pages(
    config: PipelineConfig, manifest: Manifest, pdf_path: Path, calls: list[tuple[str, int]]
) -> None:
    ingest = process_pdf_sync(
        pdf_path, config.raw_dir, config, force_lane="ocr", manifest=manifest
    )

    assert calls == [("4bit", 1), ("4bit", 2), ("4bit", 3)]
    assert ingest.cache_stats is not None
    assert ingest.cache_stats.pages_total == 3
    assert ingest.cache_stats.pages_from_cache == 0
    assert ingest.cache_stats.pages_ocrd == 3
    assert not ingest.content_unchanged
    assert manifest.page_cache_size() == 3


def test_reexport_only_ocrs_changed_pages(
    config: PipelineConfig,
    manifest: Manifest,
    pdf_path: Path,
    calls: list[tuple[str, int]],
    pages: list[RenderedPage],
) -> None:
    first = process_pdf_sync(pdf_path, config.raw_dir, config, force_lane="ocr", manifest=manifest)
    previous = manifest.record_pending(pdf_path, "goodnotes")
    previous.content_hash = first.content_hash
    previous.save(update_fields=["content_hash"])
    calls.clear()

    same = process_pdf_sync(pdf_path, config.raw_dir, config, force_lane="ocr", manifest=manifest)
    assert calls == []
    assert same.cache_stats is not None
    assert same.cache_stats.pages_from_cache == 3
    assert same.content_unchanged and same.content_hash == first.content_hash

    pages.append(RenderedPage(4, b"new page"))
    changed = process_pdf_sync(
        pdf_path, config.raw_dir, config, force_lane="ocr", manifest=manifest
    )
    assert calls == [("4bit", 4)]
    assert changed.cache_stats is not None
    assert changed.cache_stats.pages_from_cache == 3
    assert changed.cache_stats.pages_ocrd == 1
    assert not changed.content_unchanged


def test_ocr_never_reuses_another_model_or_precision(
    config: PipelineConfig,
    manifest: Manifest,
    pdf_path: Path,
    calls: list[tuple[str, int]],
    pages: list[RenderedPage],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages[:] = [pages[0]]
    old_key = hashlib.sha256(pages[0].png_bytes).hexdigest()
    manifest.put_cached_page(old_key, "chandra", "old text")
    higher = config.model_copy(update={"parsing": ParsingConfig(ocr_precision="8bit")})
    for settings in [config, higher, config]:
        result = process_pdf_sync(pdf_path, config.raw_dir, settings, "ocr", manifest)
        assert result.result.markdown == f"{settings.parsing.ocr_precision} page 1"
    assert calls == [("4bit", 1), ("8bit", 1)]

    monkeypatch.setattr(lighton, "REVISION", "different-checkpoint")
    process_pdf_sync(pdf_path, config.raw_dir, config, "ocr", manifest)
    assert calls == [("4bit", 1), ("8bit", 1), ("4bit", 1)]


def test_no_manifest_skips_caching(
    config: PipelineConfig, pdf_path: Path, calls: list[tuple[str, int]]
) -> None:
    ingest = process_pdf_sync(pdf_path, config.raw_dir, config, force_lane="ocr")
    assert len(calls) == 3
    assert ingest.cache_stats is not None
    assert ingest.cache_stats.pages_from_cache == 0
    assert not ingest.content_unchanged
