"""Transcribe handwritten and scanned PDF pages locally with LightOnOCR-3 4B."""

from __future__ import annotations

import logging
import tempfile
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from markdown_it import MarkdownIt

from second_brain.apps.ingestion.services.parsing import RENDER_DPI, lighton
from second_brain.apps.ingestion.services.parsing.parser_protocol import (
    DocumentParser,
    PageParseError,
    ParseBlock,
    ParseLane,
    ParseResult,
)
from second_brain.apps.ingestion.services.parsing.pdf_routing import open_pdf
from second_brain.pipeline_config import OCRPrecision

logger = logging.getLogger(__name__)
PAGE_SEPARATOR = "\n\n---\n\n"
PROMPT = ""  # LightOn's transcription mode, without grounding coordinates.
MAX_OUTPUT_TOKENS = 6144


@dataclass(frozen=True)
class RenderedPage:
    """A single PDF page rasterized for both hashing and OCR."""

    page_number: int  # 1-indexed
    png_bytes: bytes


def assemble_ocr_result(
    source: Path, rendered: list[RenderedPage], page_markdowns: list[str]
) -> ParseResult:
    """Stitch OCR pages in reading order, preserving a block per source page."""
    blocks = [
        ParseBlock(
            content=md,
            block_type="text",
            page_number=page.page_number,
            reading_order=page.page_number - 1,
        )
        for page, md in zip(rendered, page_markdowns, strict=True)
    ]
    return ParseResult(
        markdown=PAGE_SEPARATOR.join(page_markdowns),
        blocks=blocks,
        metadata={"source": str(source), "parse_lane": ParseLane.OCR.value, "pages": len(blocks)},
    )


def _page_markdown(text: str) -> str:
    # LightOn sometimes leaves a code fence open. If it consumes our page separator
    # instead of letting it become a horizontal rule, close it before caching.
    if "```" in text or "~~~" in text:
        last = MarkdownIt().parse(text + PAGE_SEPARATOR)[-1]
        if last.type == "fence":
            return f"{text}\n{last.markup}"
    return text


class LightOnParser(DocumentParser):
    """Lazy MLX parser for one quantization of LightOnOCR-3."""

    def __init__(self, precision: OCRPrecision = "4bit") -> None:
        self.precision = precision
        self._model = None
        self._processor = None
        self._prompt = None

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        from mlx_vlm import load
        from mlx_vlm.prompt_utils import apply_chat_template
        from mlx_vlm.utils import load_config

        path = str(lighton.ensure_snapshot(self.precision))
        model, processor = load(path, trust_remote_code=False)
        config = load_config(path, trust_remote_code=False)
        self._prompt = apply_chat_template(processor, config, PROMPT, num_images=1)
        self._model, self._processor = model, processor

    @staticmethod
    def render_pdf_pages(file_path: Path) -> list[RenderedPage]:
        """Rasterize once, using the same PNG bytes for hashing and generation."""
        pages = []
        with open_pdf(file_path) as doc:
            doc.init_forms()
            for number, page in enumerate(doc, start=1):
                with (
                    closing(page),
                    closing(page.render(scale=RENDER_DPI / 72, draw_annots=True)) as bitmap,
                ):
                    png = BytesIO()
                    bitmap.to_pil().convert("RGB").save(png, format="PNG")
                    pages.append(RenderedPage(number, png.getvalue()))
        return pages

    def parse_pages(self, pages: list[RenderedPage]) -> list[str]:
        """Transcribe an ordered batch, returning one Markdown string per page.

        Raises
        ------
        PageParseError
            Generation failed or stopped at the token limit. The caller must not
            publish the partial document or cache any results from this batch.
        """
        if not pages:
            return []
        from mlx_vlm import generate

        self._ensure_loaded()
        results = []
        for page in pages:
            with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
                tmp.write(page.png_bytes)
                tmp.flush()
                try:
                    out = generate(
                        self._model,
                        self._processor,
                        self._prompt,
                        image=[tmp.name],
                        max_tokens=MAX_OUTPUT_TOKENS,
                        temperature=0.0,
                        eos_tokens=["<|im_end|>"],
                        verbose=False,
                    )
                except Exception as exc:
                    raise PageParseError(f"LightOnOCR failed on page {page.page_number}") from exc
            if out.finish_reason != "stop":
                raise PageParseError(f"LightOnOCR did not finish page {page.page_number}")
            results.append(_page_markdown(out.text))
        return results

    async def parse(self, file_path: str) -> ParseResult:
        """Transcribe an entire scanned or handwritten PDF."""
        source = Path(file_path)
        rendered = self.render_pdf_pages(source)
        return assemble_ocr_result(source, rendered, self.parse_pages(rendered))

    async def health_check(self) -> bool:
        """Verify that the configured model can load."""
        try:
            self._ensure_loaded()
            return True
        except Exception:
            logger.exception("LightOnOCR health check failed")
            return False
