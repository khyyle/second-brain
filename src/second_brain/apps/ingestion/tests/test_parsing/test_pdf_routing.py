"""Tests for per-page routing and hybrid Docling/OCR merging."""

from __future__ import annotations

from pathlib import Path

import pytest

from second_brain.apps.ingestion.services.parsing import pdf_handler
from second_brain.apps.ingestion.services.parsing.ocr_parser import RenderedPage
from second_brain.apps.ingestion.services.parsing.parser_protocol import (
    PageParseError,
    ParseBlock,
    ParseLane,
    ParseResult,
)
from second_brain.apps.ingestion.services.parsing.pdf_handler import process_pdf_sync
from second_brain.apps.ingestion.services.parsing.pdf_routing import PageRoute
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.pipeline_config import PipelineConfig


class FakeOCR:
    """Record which pages reach OCR."""

    def __init__(self, pages: list[RenderedPage]) -> None:
        self._pages = pages
        self.parsed: list[list[RenderedPage]] = []

    def render_pdf_pages(self, _file_path: Path) -> list[RenderedPage]:
        return list(self._pages)

    def parse_pages(self, pages: list[RenderedPage]) -> list[str]:
        self.parsed.append(list(pages))
        return [f"OCR-p{p.page_number}" for p in pages]


class FakeDocling:
    """Docling stub returning one text block per typed page."""

    def __init__(self, typed_pages: list[int]) -> None:
        self._typed_pages = typed_pages
        self.parse_calls = 0

    def parse_pages(self, _file_path: str, page_numbers: list[int]) -> dict[int, str]:
        return {n: f"DOCLING-p{n}" for n in page_numbers if n in self._typed_pages}

    async def parse(self, _file_path: str) -> ParseResult:
        self.parse_calls += 1
        blocks = [
            ParseBlock(
                content=f"DOCLING-p{pn}",
                block_type="text",
                page_number=pn,
                reading_order=pn - 1,
            )
            for pn in self._typed_pages
        ]
        return ParseResult(
            markdown="\n".join(b.content or "" for b in blocks),
            blocks=blocks,
            metadata={"parse_lane": ParseLane.DOCLING.value, "pages": len(blocks)},
        )


def _rendered(n: int) -> list[RenderedPage]:
    return [RenderedPage(page_number=i + 1, png_bytes=f"png-{i}".encode()) for i in range(n)]


def _install_routing_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ocr: FakeOCR | None = None,
    docling: FakeDocling | None = None,
    lanes: list[ParseLane] | None = None,
) -> None:
    """Install parser stubs and page classification mock for routing tests."""
    if ocr is not None:
        monkeypatch.setattr(pdf_handler, "_get_ocr", lambda precision: ocr)
        monkeypatch.setattr(pdf_handler, "_render_pdf_pages", ocr.render_pdf_pages)
    if docling is not None:
        monkeypatch.setattr(pdf_handler, "_get_docling", lambda: docling)
    if lanes is not None:
        routes = [PageRoute(lane, "fixture", 0, 0, 0) for lane in lanes]
        monkeypatch.setattr(pdf_handler, "inspect_pdf_pages", lambda _p: routes)
    monkeypatch.setattr(pdf_handler, "check_parser_available", lambda _lane: None)


def test_hybrid_merges_docling_and_ocr_in_page_order(
    config: PipelineConfig,
    manifest: Manifest,
    pdf_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pages 1,3 handwritten -> OCR; page 2 typed -> Docling; merged in order."""
    pages = _rendered(3)
    fake_ocr = FakeOCR(pages)
    fake_docling = FakeDocling(typed_pages=[2])

    _install_routing_fakes(
        monkeypatch,
        ocr=fake_ocr,
        docling=fake_docling,
        lanes=[ParseLane.OCR, ParseLane.DOCLING, ParseLane.OCR],
    )

    ingest = process_pdf_sync(pdf_path, config.raw_dir / "documents", config, manifest=manifest)
    md = ingest.result.markdown

    assert md.index("OCR-p1") < md.index("DOCLING-p2") < md.index("OCR-p3")
    assert sum(len(batch) for batch in fake_ocr.parsed) == 2
    assert ingest.result.metadata["parse_lane"] == "hybrid"
    assert ingest.cache_stats is not None
    assert ingest.cache_stats.pages_total == 2


def test_all_typed_uses_docling_whole_doc(
    config: PipelineConfig,
    manifest: Manifest,
    pdf_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fully typed PDF should go straight through Docling, no OCR."""
    fake_ocr = FakeOCR(_rendered(2))
    fake_docling = FakeDocling(typed_pages=[1, 2])

    _install_routing_fakes(
        monkeypatch,
        ocr=fake_ocr,
        docling=fake_docling,
        lanes=[ParseLane.DOCLING, ParseLane.DOCLING],
    )

    ingest = process_pdf_sync(pdf_path, config.raw_dir / "documents", config, manifest=manifest)

    assert fake_docling.parse_calls == 1
    assert fake_ocr.parsed == []
    assert ingest.cache_stats is None


def test_all_handwritten_uses_ocr_with_cache(
    config: PipelineConfig,
    manifest: Manifest,
    pdf_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fully handwritten PDF should route every page to OCR."""
    pages = _rendered(3)
    fake_ocr = FakeOCR(pages)
    fake_docling = FakeDocling(typed_pages=[])

    _install_routing_fakes(
        monkeypatch,
        ocr=fake_ocr,
        docling=fake_docling,
        lanes=[ParseLane.OCR] * 3,
    )

    ingest = process_pdf_sync(pdf_path, config.raw_dir / "documents", config, manifest=manifest)

    assert fake_docling.parse_calls == 0
    assert sum(len(b) for b in fake_ocr.parsed) == 3
    assert ingest.cache_stats is not None
    assert ingest.cache_stats.pages_total == 3


class FailingOCR(FakeOCR):
    def parse_pages(self, pages: list[RenderedPage]) -> list[str]:
        if any(page.page_number == 2 for page in pages):
            raise PageParseError("OCR failed on page 2")
        return super().parse_pages(pages)


def test_failed_page_raises_and_is_not_cached(
    config: PipelineConfig,
    manifest: Manifest,
    pdf_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page that fails to parse raises PageParseError and caches nothing.

    The whole batch aborts (fail-fast), so no raw markdown is written and no
    page from the failed batch is cached; a retry re-OCRs cleanly.
    """
    pages = _rendered(2)
    failing = FailingOCR(pages)

    _install_routing_fakes(
        monkeypatch,
        ocr=failing,
        lanes=[ParseLane.OCR] * 2,
    )

    with pytest.raises(PageParseError):
        process_pdf_sync(pdf_path, config.raw_dir / "documents", config, manifest=manifest)

    assert not list((config.raw_dir / "documents").glob("*.md"))
    assert manifest.page_cache_size() == 0


def test_hybrid_reuses_ocr_page_cache(
    config: PipelineConfig,
    manifest: Manifest,
    pdf_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Second hybrid run with unchanged handwritten pages does no OCR."""
    pages = _rendered(2)
    fake_docling = FakeDocling(typed_pages=[1])
    first_ocr = FakeOCR(pages)

    _install_routing_fakes(
        monkeypatch,
        ocr=first_ocr,
        docling=fake_docling,
        lanes=[ParseLane.DOCLING, ParseLane.OCR],
    )
    process_pdf_sync(pdf_path, config.raw_dir / "documents", config, manifest=manifest)
    assert sum(len(b) for b in first_ocr.parsed) == 1  # page 2 OCR'd once

    second_ocr = FakeOCR(pages)
    monkeypatch.setattr(pdf_handler, "_get_ocr", lambda precision: second_ocr)
    ingest = process_pdf_sync(pdf_path, config.raw_dir / "documents", config, manifest=manifest)

    assert second_ocr.parsed == []  # fully served from cache
    assert ingest.cache_stats is not None
    assert ingest.cache_stats.pages_from_cache == 1
