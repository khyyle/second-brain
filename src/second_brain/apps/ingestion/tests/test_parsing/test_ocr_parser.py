"""Exercise the LightOn adapter without downloading or loading model weights."""

import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pypdfium2 as pdfium
import pytest
from markdown_it import MarkdownIt
from PIL import Image
from pypdfium2 import raw

from second_brain.apps.inference.catalog import ModelArtifact
from second_brain.apps.ingestion.services.parsing import lighton
from second_brain.apps.ingestion.services.parsing.ocr_parser import (
    LightOnParser,
    RenderedPage,
    assemble_ocr_result,
)
from second_brain.apps.ingestion.services.parsing.parser_protocol import PageParseError
from second_brain.pipeline_config import OCRPrecision


def test_render_rotated_ink_annotation_at_200_dpi(tmp_path: Path) -> None:
    path = tmp_path / "ink.pdf"
    with pdfium.PdfDocument.new() as pdf:
        page = pdf.new_page(144, 72)
        page.set_rotation(90)
        ink = raw.FPDFPage_CreateAnnot(page, raw.FPDF_ANNOT_INK)
        try:
            assert raw.FPDFAnnot_SetRect(ink, raw.FS_RECTF(0, 72, 144, 0))
            stroke = (raw.FS_POINTF * 2)((10, 36), (134, 36))
            assert raw.FPDFAnnot_AddInkStroke(ink, stroke, len(stroke)) == 0
        finally:
            raw.FPDFPage_CloseAnnot(ink)
        pdf.save(path)

    (rendered,) = LightOnParser.render_pdf_pages(path)
    with Image.open(BytesIO(rendered.png_bytes)) as image:
        assert image.size == (200, 400)
        assert image.getpixel((100, 200)) == (0, 0, 0)
        assert image.getpixel((10, 10)) == (255, 255, 255)


@pytest.mark.parametrize("precision", ["4bit", "8bit"])
def test_only_selected_snapshot_is_verified(
    precision: OCRPrecision, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requested = []

    def ensure(self: lighton.ModelFiles, artifact: ModelArtifact) -> Path:
        requested.append(artifact.filename)
        return tmp_path / artifact.filename

    monkeypatch.setattr(lighton.ModelFiles, "ensure", ensure)
    assert lighton.ensure_snapshot(precision) == tmp_path / precision
    assert all(path.startswith(f"{precision}/") for path in requested)
    assert {Path(path).name for path in requested} >= {
        "model.safetensors",
        "config.json",
        "processor_config.json",
        "tokenizer.json",
        "chat_template.jinja",
    }


@pytest.fixture
def generate(monkeypatch: pytest.MonkeyPatch) -> Mock:
    fake = Mock()
    monkeypatch.setitem(sys.modules, "mlx_vlm", SimpleNamespace(generate=fake))
    monkeypatch.setattr(LightOnParser, "_ensure_loaded", lambda self: None)
    return fake


@pytest.mark.parametrize("fence", ["```", "~~~~"])
def test_ocr_fence_cannot_swallow_the_next_page(generate: Mock, fence: str) -> None:
    open_code = f"{fence}python\nx = 1"
    closed_code = f"{open_code}\n{fence}"
    generate.side_effect = [
        SimpleNamespace(text=text, finish_reason="stop")
        for text in (open_code, "# Next page", closed_code)
    ]
    pages = [RenderedPage(n, b"png") for n in (1, 2, 3)]
    results = LightOnParser().parse_pages(pages)
    assert results == [closed_code, "# Next page", closed_code]
    document = assemble_ocr_result(Path("notes.pdf"), pages, results)
    tokens = MarkdownIt().parse(document.markdown)
    assert any(t.type == "inline" and t.content == "Next page" for t in tokens)


def test_generation_limit_does_not_return_partial_markdown(generate: Mock) -> None:
    generate.return_value = SimpleNamespace(text="partial", finish_reason="length")
    with pytest.raises(PageParseError, match="page 7"):
        LightOnParser().parse_pages([RenderedPage(7, b"png")])
