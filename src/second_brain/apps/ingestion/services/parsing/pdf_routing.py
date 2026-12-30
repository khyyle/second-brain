"""Routes PDF pages to the appropriate parse lane based on content type.

Routing is per-page, not per-document. Real-world PDFs are often hybrid:
a typed lecture handout with handwritten margin notes, or GoodNotes
exports that mix imported typed pages with handwritten solutions. A
single per-document decision misroutes these.

We route on *font fingerprint*, as opposed to something like text density. Apple
handwriting exports (GoodNotes / Notability / Apple Notes, printed via
macOS Quartz) bake in a low-quality OCR text layer where every
recognized fragment gets its own subset of the San Francisco system
font (".SFNS-..."). So a page with many distinct SFNS subsets is
handwriting-with-OCR even though it "has text" and would otherwise look
born-digital. Genuinely typed PDFs use a small set of named fonts
(Times, Computer Modern, Calibri, Arial) and zero SFNS subsets.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from docling.utils.locks import pypdfium2_lock

from second_brain.apps.ingestion.services.parsing.parser_protocol import ParseLane
from second_brain.errors import SecondBrainError

logger = logging.getLogger(__name__)

UNREADABLE_PDF_REASON = (
    "The PDF can't be opened. It may be damaged or incomplete, so export or download it again."
)


class UnreadablePdfError(SecondBrainError):
    """Raised when a PDF can't be opened at all, such as a damaged or truncated file."""


# A born-digital page with a real text layer has well over this many
# characters. Near-empty pages are either blank or scanned images.
SCANNED_TEXT_THRESHOLD = 20

# Number of distinct San Francisco subsets at which we treat a page as a
# handwriting-with-OCR export. Calibrated on GoodNotes PDF exports.
HANDWRITING_SFNS_THRESHOLD = 3


@contextmanager
def open_pdf(path: Path) -> Iterator[pdfium.PdfDocument]:
    """Open a PDF for inspection or rendering, including valid zero-page documents."""
    if not path.is_file():
        raise FileNotFoundError(path)
    # PDFium isn't thread-safe, even across documents. Share Docling's lock.
    with pypdfium2_lock:
        # PdfDocument(path) rejects zero pages. The native loader distinguishes
        # an empty document from a failed open, and PdfDocument owns the handle.
        handle = pdfium.raw.FPDF_LoadDocument(os.fsencode(path), None)
        if not handle:
            raise UnreadablePdfError(UNREADABLE_PDF_REASON)
        with pdfium.PdfDocument(handle) as doc:
            yield doc


def _count_page_objects(page: pdfium.PdfPage) -> tuple[int, int]:
    """Count distinct SFNS subsets and images used on the page, including nested forms."""
    sfns = set()
    images = 0
    for obj in page.get_objects():
        if obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
            images += 1
        elif obj.type == pdfium.raw.FPDF_PAGEOBJ_TEXT:
            try:
                name = obj.get_font().get_base_name()
            except (pdfium.PdfiumError, UnicodeDecodeError):
                # A missing or non-UTF-8 font name isn't evidence of handwriting.
                continue
            if "SFNS" in name:
                sfns.add(name)
    return len(sfns), images


@dataclass(frozen=True)
class PageRoute:
    """The chosen parser and its evidence, without any page content."""

    lane: ParseLane
    reason: str
    text_chars: int
    sfns_fonts: int
    images: int

    @classmethod
    def inspect(cls, page: pdfium.PdfPage) -> PageRoute:
        """Apply the first matching rule to a page's text and resource counts."""
        with closing(page.get_textpage()) as text:
            # PDFium emits CRLF. Count each line break once at the scan threshold.
            chars = len(text.get_text_bounded().replace("\r\n", "\n").strip())
        sfns, images = _count_page_objects(page)
        if sfns >= HANDWRITING_SFNS_THRESHOLD:
            return cls(ParseLane.OCR, "sfns_fonts", chars, sfns, images)
        if chars < SCANNED_TEXT_THRESHOLD and images:
            return cls(ParseLane.OCR, "sparse_text_with_image", chars, sfns, images)
        return cls(ParseLane.DOCLING, "default", chars, sfns, images)

    def metadata(self, page_number: int) -> dict[str, str | int]:
        """Serialize the rule and counts for the PDF's JSON sidecar."""
        return {
            "page_number": page_number,
            "lane": self.lane.value,
            "reason": self.reason,
            "text_chars": self.text_chars,
            "sfns_fonts": self.sfns_fonts,
            "images": self.images,
        }


def classify_page(page: pdfium.PdfPage) -> ParseLane:
    """Classify a single PDF page into a parse lane.

    Parameters
    ----------
    page: pdfium.PdfPage
        The page to classify.

    Returns
    -------
    ParseLane
        ``OCR`` for handwriting-with-OCR or scanned image pages,
        ``DOCLING`` for genuinely born-digital typed pages.
    """
    return PageRoute.inspect(page).lane


def classify_pdf_pages(pdf_path: str | Path) -> list[ParseLane]:
    """Classify every page of a PDF into a parse lane.

    Parameters
    ----------
    pdf_path: str | Path
        Path to the PDF file.

    Returns
    -------
    list[ParseLane]
        One lane per page, in document order. Empty list for a
        zero-page PDF.

    Raises
    ------
    UnreadablePdfError
        If the file isn't a PDF that can be opened.
    """
    return [route.lane for route in inspect_pdf_pages(pdf_path)]


def inspect_pdf_pages(pdf_path: str | Path) -> list[PageRoute]:
    """Classify each page once and retain the reason for the decision."""
    pdf_path = Path(pdf_path)
    routes = []
    with open_pdf(pdf_path) as doc:
        for page in doc:
            with closing(page):
                routes.append(PageRoute.inspect(page))

    if routes:
        ocr_count = sum(route.lane == ParseLane.OCR for route in routes)
        logger.info(
            "Classified %s: %d page(s), %d handwritten/scanned -> OCR, %d typed -> Docling",
            pdf_path.name,
            len(routes),
            ocr_count,
            len(routes) - ocr_count,
        )
    return routes
