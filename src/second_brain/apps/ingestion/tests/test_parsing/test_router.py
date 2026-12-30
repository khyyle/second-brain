"""Unit tests for per-page parse-lane classification."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pypdfium2 as pdfium
import pytest

from second_brain.apps.ingestion.services.parsing.ocr_parser import LightOnParser
from second_brain.apps.ingestion.services.parsing.parser_protocol import ParseLane
from second_brain.apps.ingestion.services.parsing.pdf_routing import (
    PageRoute,
    classify_page,
    classify_pdf_pages,
)
from second_brain.apps.ingestion.tests.test_parsing.pdf_samples import add_typed_page


class FakePage:
    """One PDFium text object per font name, including repeated subsets."""

    def __init__(self, text: str, font_names: list[str], n_images: int) -> None:
        self.text = text
        self.font_names = font_names
        self.n_images = n_images

    def get_textpage(self) -> Mock:
        return Mock(get_text_bounded=Mock(return_value=self.text))

    def get_objects(self) -> Iterator[Mock]:
        for name in self.font_names:
            obj = Mock(type=pdfium.raw.FPDF_PAGEOBJ_TEXT)
            obj.get_font.return_value.get_base_name.return_value = name
            yield obj
        for _ in range(self.n_images):
            yield Mock(type=pdfium.raw.FPDF_PAGEOBJ_IMAGE)


def test_typed_page_routes_to_docling() -> None:
    page = FakePage("Lorem ipsum " * 50, ["CMR10", "CMBX10", "Calibri"], 0)
    assert classify_page(page) == ParseLane.DOCLING


def test_handwritten_page_routes_to_ocr() -> None:
    # Many San-Francisco subsets: the GoodNotes/Notability OCR-layer signature.
    sfns = [f".SFNS-Regular_subset{i}" for i in range(40)]
    page = FakePage("garbled ocr text here", sfns, 0)
    assert classify_page(page) == ParseLane.OCR


def test_scanned_image_page_routes_to_ocr() -> None:
    # No text layer but a full-page image present.
    page = FakePage("", [], 1)
    assert classify_page(page) == ParseLane.OCR


def test_sparse_typed_slide_stays_docling() -> None:
    # Figure-heavy typed slide: little text, an image, but zero SFNS subsets.
    page = FakePage("Farallon Capital Management", ["Helvetica"], 1)
    assert classify_page(page) == ParseLane.DOCLING


@pytest.mark.parametrize(
    "chars,images,sfns,expected",
    [
        (19, 1, 0, ParseLane.OCR),
        (20, 1, 0, ParseLane.DOCLING),
        (19, 0, 0, ParseLane.DOCLING),
        (20, 0, 2, ParseLane.DOCLING),
        (20, 0, 3, ParseLane.OCR),
    ],
)
def test_exact_routing_boundaries(chars: int, images: int, sfns: int, expected: ParseLane) -> None:
    page = FakePage(" " + "a" * chars + "\n", [f".SFNS-{i}" for i in range(sfns)], images)
    assert classify_page(page) == expected


def test_font_rule_takes_precedence_over_sparse_image() -> None:
    page = FakePage("short", [f".SFNS-{i}" for i in range(3)], 1)
    route = PageRoute.inspect(page)
    assert route.reason == "sfns_fonts"
    assert route.sfns_fonts == 3


def test_blank_page_without_image_is_docling() -> None:
    # Near-empty and no image: a divider/blank, not a scan.
    page = FakePage("", [], 0)
    assert classify_page(page) == ParseLane.DOCLING


def test_few_sfns_fonts_below_threshold_stays_docling() -> None:
    # A typed Mac doc may embed 1-2 SF subsets; that must not trip detection.
    page = FakePage("A typed document " * 20, [".SFNS-Regular_a", ".SFNS-Bold_b"] * 10, 0)
    assert PageRoute.inspect(page).sfns_fonts == 2
    assert classify_page(page) == ParseLane.DOCLING


def test_pdfium_line_break_counts_once_at_scan_threshold() -> None:
    page = FakePage("123456789\r\n123456789", [], 1)
    assert PageRoute.inspect(page).text_chars == 19
    assert classify_page(page) == ParseLane.OCR


def test_empty_pdf_has_no_routes_or_rendered_pages(tmp_path: Path) -> None:
    path = tmp_path / "empty.pdf"
    with pdfium.PdfDocument.new() as pdf:
        pdf.save(path)
    assert classify_pdf_pages(path) == []
    assert LightOnParser.render_pdf_pages(path) == []


def test_non_utf8_font_name_does_not_prevent_routing(tmp_path: Path) -> None:
    path = tmp_path / "typed.pdf"
    with pdfium.PdfDocument.new() as pdf:
        add_typed_page(pdf, "A typed page with a legacy font.")
        pdf.save(path)
    # PDF names allow escaped bytes. Keep the length so xref offsets stay valid.
    path.write_bytes(path.read_bytes().replace(b"/Helvetica", b"/#FFabcdef"))
    assert classify_pdf_pages(path) == [ParseLane.DOCLING]
