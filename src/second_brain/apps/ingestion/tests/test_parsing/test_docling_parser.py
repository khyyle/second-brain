"""Exercise the PDF-to-Markdown boundary with real PDF pages and Docling items."""

import json
from pathlib import Path
from types import SimpleNamespace

import pypdfium2 as pdfium
import pytest
from docling.datamodel.base_models import ConversionStatus
from docling_core.types.doc import (
    BoundingBox,
    DocItemLabel,
    DoclingDocument,
    Size,
    TableCell,
    TableData,
)
from docling_core.types.doc.document import ProvenanceItem

from second_brain.apps.ingestion.services.parsing import pdf_handler
from second_brain.apps.ingestion.services.parsing.docling_parser import DoclingParser
from second_brain.apps.ingestion.services.parsing.ocr_parser import PAGE_SEPARATOR, LightOnParser
from second_brain.apps.ingestion.services.parsing.parser_protocol import PageParseError
from second_brain.apps.ingestion.services.parsing.pdf_handler import process_pdf_sync
from second_brain.apps.ingestion.tests.test_parsing.pdf_samples import (
    add_scanned_page,
    add_typed_page,
)
from second_brain.pipeline_config import PipelineConfig


def _location(page: int) -> ProvenanceItem:
    return ProvenanceItem(page_no=page, bbox=BoundingBox(l=1, t=42, r=70, b=20), charspan=(0, 5))


@pytest.fixture
def conversion(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace model inference only, not Docling's document, traversal or Markdown export."""
    doc = DoclingDocument(name="Measurements")
    for number in range(1, 5):
        doc.add_page(page_no=number, size=Size(width=160, height=160))
    doc.add_heading(text="Signal measurements", prov=_location(1))
    doc.add_text(label=DocItemLabel.TEXT, text="First passage.", prov=_location(1))
    doc.add_list_item(text="First sensor", parent=doc.add_list_group(), prov=_location(1))
    doc.add_text(label=DocItemLabel.TEXT, text="Scan placeholder", prov=_location(2))
    doc.add_formula(text="x^2+y^2", prov=_location(3))
    cells = [
        TableCell(
            text=text,
            start_row_offset_idx=i,
            end_row_offset_idx=i + 1,
            start_col_offset_idx=j,
            end_col_offset_idx=j + 1,
            column_header=i == 0,
        )
        for i, row in enumerate([("Name", "Signal"), ("Alpha", "107")])
        for j, text in enumerate(row)
    ]
    doc.add_table(data=TableData(num_rows=2, num_cols=2, table_cells=cells), prov=_location(3))
    doc.add_code(text="print(1)", prov=_location(3))
    doc.add_picture(prov=_location(3))
    # Page 4 is intentionally blank, not a page the converter failed to process.
    result = SimpleNamespace(document=doc, status=ConversionStatus.SUCCESS)
    converter = SimpleNamespace(convert=lambda path: result)
    monkeypatch.setattr(DoclingParser, "_get_converter", lambda self: converter)
    return result


@pytest.fixture
def mixed_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "mixed.pdf"
    with pdfium.PdfDocument.new() as pdf:
        add_typed_page(pdf, "First typed passage here.")
        add_scanned_page(pdf, "Scanned passage here.")
        add_typed_page(pdf, "Second typed passage here.")
        pdf.new_page(400, 300)
        pdf.save(path)
    monkeypatch.setattr(pdf_handler, "check_parser_available", lambda lane: None)
    monkeypatch.setattr(
        LightOnParser, "parse_pages", lambda self, pages: [f"OCR {p.page_number}" for p in pages]
    )
    return path


def test_hybrid_preserves_structured_pages_and_blank_position(
    mixed_pdf: Path, conversion: SimpleNamespace, config: PipelineConfig
) -> None:
    ingest = process_pdf_sync(mixed_pdf, config.raw_dir, config)
    assert ingest.result.metadata["parse_lane"] == "hybrid"
    first, scan, last, blank = ingest.md_path.read_text().split(PAGE_SEPARATOR)
    assert first == "## Signal measurements\n\nFirst passage.\n\n- First sensor"
    assert scan == "OCR 2"
    assert "$$x^2+y^2$$" in last
    assert "|Alpha|107|" in last.replace(" ", "")
    assert "```\nprint(1)\n```" in last
    assert "<!-- image -->" in last
    assert blank == ""
    assert "Scan placeholder" not in ingest.result.markdown
    assert [b.page_number for b in ingest.result.blocks] == [1, 2, 3, 4]


def test_docling_preserves_item_types_coordinates_and_reading_order(
    mixed_pdf: Path, conversion: SimpleNamespace, config: PipelineConfig
) -> None:
    ingest = process_pdf_sync(mixed_pdf, config.raw_dir, config, force_lane="docling")
    assert ingest.result.markdown == conversion.document.export_to_markdown()
    assert ingest.result.blocks[0].content == "Signal measurements"
    data = json.loads(ingest.md_path.with_suffix(".json").read_text())
    blocks = data["blocks"]
    assert [b["block_type"] for b in blocks] == [
        "heading",
        "text",
        "list",
        "text",
        "equation",
        "table",
        "code",
        "diagram",
    ]
    assert [b["reading_order"] for b in blocks] == list(range(8))
    assert [b["page_number"] for b in blocks] == [1, 1, 1, 2, 3, 3, 3, 3]
    assert blocks[0]["bbox"] == [1, 42, 70, 20]
    assert data["diagrams"][0]["page"] == 3


def test_sidecar_explains_each_route_without_copying_text(
    mixed_pdf: Path, conversion: SimpleNamespace, config: PipelineConfig
) -> None:
    ingest = process_pdf_sync(mixed_pdf, config.raw_dir, config)
    data = json.loads(ingest.md_path.with_suffix(".json").read_text())
    routes = data["page_routes"]
    assert [(r["page_number"], r["lane"], r["reason"]) for r in routes] == [
        (1, "docling", "default"),
        (2, "ocr", "sparse_text_with_image"),
        (3, "docling", "default"),
        (4, "docling", "default"),
    ]
    assert routes[0]["text_chars"] == len("First typed passage here.")
    assert routes[1]["images"] == 1
    assert routes[1]["sfns_fonts"] == routes[1]["text_chars"] == 0
    assert routes[3]["images"] == routes[3]["text_chars"] == 0
    assert "typed passage" not in json.dumps(routes)


@pytest.mark.parametrize("lane", ["ocr", "docling"])
def test_forced_routes_do_not_report_invented_page_counts(
    mixed_pdf: Path, conversion: SimpleNamespace, config: PipelineConfig, lane: str
) -> None:
    ingest = process_pdf_sync(mixed_pdf, config.raw_dir, config, force_lane=lane)
    data = json.loads(ingest.md_path.with_suffix(".json").read_text())
    assert data["page_routes"] == [
        {"page_number": number, "lane": lane, "reason": "forced"} for number in range(1, 5)
    ]


def test_missing_typed_page_is_not_a_blank_page(
    mixed_pdf: Path, conversion: SimpleNamespace, config: PipelineConfig
) -> None:
    del conversion.document.pages[3]
    with pytest.raises(PageParseError, match="page 3"):
        process_pdf_sync(mixed_pdf, config.raw_dir, config)
    assert not list(config.raw_dir.glob("mixed.*"))


@pytest.mark.parametrize("force_lane", [None, "docling"])
def test_partial_conversion_does_not_publish_incomplete_output(
    mixed_pdf: Path, conversion: SimpleNamespace, config: PipelineConfig, force_lane: str | None
) -> None:
    conversion.status = ConversionStatus.PARTIAL_SUCCESS
    with pytest.raises(PageParseError):
        process_pdf_sync(mixed_pdf, config.raw_dir, config, force_lane=force_lane)
    assert not list(config.raw_dir.glob("mixed.*"))
