"""Born-digital PDF parser using Docling (IBM Research).

Handles typed documents with tables, formulas, and layout natively.
Runs locally on Apple Silicon with MPS acceleration.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from second_brain.apps.ingestion.services.parsing.parser_protocol import (
    DocumentParser,
    PageParseError,
    ParseBlock,
    ParseLane,
    ParseResult,
)

if TYPE_CHECKING:
    from docling_core.types.doc import DoclingDocument

logger = logging.getLogger(__name__)

# Currently profiled to run at ~0.4 s per formula. Note that the CPU version
# of this takes 40s/formula, so MLX formats should be preferred.
FORMULA_MODEL_MLX_WEIGHTS = "mlx-community/CodeFormulaV2-mlx-q8"

_BLOCK_TYPE_MAP = {
    "title": "heading",
    "section_header": "heading",
    "list_item": "list",
    "table": "table",
    "formula": "equation",
    "picture": "diagram",
    "code": "code",
}


def _map_block_type(docling_type: str) -> str:
    """Normalize Docling's internal element labels to our canonical block types."""
    return _BLOCK_TYPE_MAP.get(docling_type.lower(), "text")


class DoclingParser(DocumentParser):
    """Parses born-digital PDFs via Docling with MPS acceleration."""

    def __init__(self) -> None:
        self._converter = None

    def _get_converter(self):  # type: ignore[no-untyped-def]
        """Lazy-load the Docling converter to avoid import cost at startup."""
        if self._converter is not None:
            return self._converter

        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import CodeFormulaVlmOptions, PdfPipelineOptions
        from docling.datamodel.stage_model_specs import EngineModelConfig, VlmEngineType
        from docling.document_converter import DocumentConverter, PdfFormatOption

        formula_options = CodeFormulaVlmOptions.from_preset("codeformulav2")
        engine_overrides = {
            **formula_options.model_spec.engine_overrides,
            VlmEngineType.MLX: EngineModelConfig(repo_id=FORMULA_MODEL_MLX_WEIGHTS),
        }
        formula_options.model_spec = formula_options.model_spec.model_copy(
            update={"engine_overrides": engine_overrides}
        )
        pipeline_options = PdfPipelineOptions(
            do_formula_enrichment=True, code_formula_options=formula_options
        )
        self._converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)}
        )
        return self._converter

    def load_models(self) -> None:
        """Download and load the layout, table, and formula models.

        Docling otherwise fetches them on the first typed PDF, which then
        needs a network connection and takes noticeably longer.

        Returns
        -------
        None
        """
        from docling.datamodel.base_models import InputFormat

        self._get_converter().initialize_pipeline(InputFormat.PDF)

    def _convert(self, file_path: str) -> DoclingDocument:
        from docling.datamodel.base_models import ConversionStatus

        result = self._get_converter().convert(file_path)
        # Docling can return partial success instead of raising for a failed page.
        if result.status != ConversionStatus.SUCCESS:
            raise PageParseError("Docling could not convert the entire PDF.")
        return result.document

    def parse_pages(self, file_path: str, page_numbers: list[int]) -> dict[int, str]:
        """Export the requested 1-based pages of a mixed PDF in one conversion.

        Use Docling's serializer rather than reconstructing Markdown from text
        blocks. Tables, formulas and lists need their structure to render correctly.
        """
        doc = self._convert(file_path)
        for number in page_numbers:
            if number not in doc.pages:
                raise PageParseError(f"Docling did not return page {number}.")
        return {number: doc.export_to_markdown(page_no=number) for number in page_numbers}

    async def parse(self, file_path: str) -> ParseResult:
        """
        Parse a born-digital PDF into structured blocks via Docling.

        Parameters
        ----------
        file_path: str
            Absolute path to the PDF file.

        Returns
        -------
        ParseResult
            Markdown, blocks with bounding boxes, and diagram
            metadata extracted by Docling.
        """
        doc = self._convert(file_path)
        blocks: list[ParseBlock] = []
        for order, (item, _level) in enumerate(doc.iterate_items()):
            location = item.prov[0] if item.prov else None
            box = location.bbox if location else None
            blocks.append(
                ParseBlock(
                    content=getattr(item, "text", None),
                    block_type=_map_block_type(item.label),
                    page_number=location.page_no if location else 1,
                    reading_order=order,
                    bbox=(box.l, box.t, box.r, box.b) if box else None,
                )
            )

        diagrams = [
            {
                "page": b.page_number,
                "bbox": b.bbox,
                "description": b.content or "diagram",
            }
            for b in blocks
            if b.block_type == "diagram"
        ]

        return ParseResult(
            markdown=doc.export_to_markdown(),
            blocks=blocks,
            metadata={
                "source": file_path,
                "parse_lane": ParseLane.DOCLING.value,
                "pages": doc.num_pages(),
            },
            diagrams=diagrams,
        )

    async def health_check(self) -> bool:
        """
        Verify Docling loads without error.

        Downloads the model on first run.

        Returns
        -------
        bool
            True if the Docling converter initialises successfully.
        """
        try:
            self._get_converter()
            return True
        except Exception:
            logger.exception("Docling health check failed")
            return False
