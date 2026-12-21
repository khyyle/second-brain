from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

from second_brain.apps.ingestion.services.parsing import pdf_handler
from second_brain.pipeline_config import PipelineConfig, SourceConfig


@pytest.fixture
def watched_config(config: PipelineConfig, tmp_path: Path) -> PipelineConfig:
    watched = tmp_path / "watched"
    watched.mkdir()
    return config.model_copy(
        update={
            "sources": {
                "documents": SourceConfig(
                    path=config.drops_dir / "documents", file_types=("md", "txt")
                ),
                "research": SourceConfig(path=watched, file_types=("md", "txt", "pdf", "json")),
            }
        }
    )


@pytest.fixture(autouse=True)
def _reset_pdf_parser_singletons() -> Generator[None, None, None]:
    """Ensure no parser singleton leaks across tests."""
    get_ocr = pdf_handler._get_ocr
    yield
    get_ocr.cache_clear()
    pdf_handler._docling_parser = None


@pytest.fixture
def pdf_path(tmp_path: Path) -> Path:
    """Empty file standing in for a PDF"""
    p = tmp_path / "notebook.pdf"
    p.write_bytes(b"%PDF-1.4\nstub\n")
    return p
