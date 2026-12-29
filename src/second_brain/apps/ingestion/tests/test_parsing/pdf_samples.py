"""Small real PDFs for parser tests and the offline packaged-app check."""

from contextlib import closing
from ctypes import c_ushort

import pypdfium2 as pdfium


def add_typed_page(pdf: pdfium.PdfDocument, text: str) -> pdfium.PdfPage:
    """Add a line of selectable ASCII text using a standard PDF font."""
    page = pdf.new_page(400, 300)
    raw = pdfium.raw.FPDFPageObj_NewTextObj(pdf, b"Helvetica", 16)
    obj = pdfium.PdfObject(raw, pdf=pdf)
    # FPDFText_SetText takes a null-terminated array of UTF-16 code units.
    chars = (c_ushort * (len(text) + 1))(*text.encode("ascii"))
    assert pdfium.raw.FPDFText_SetText(obj, chars)
    obj.set_matrix(pdfium.PdfMatrix().translate(30, 210))
    page.insert_obj(obj)
    page.gen_content()
    return page


def add_scanned_page(pdf: pdfium.PdfDocument, text: str) -> None:
    """Rasterize the same layout into a single image without a text layer."""
    image = pdfium.PdfImage.new(pdf)
    with pdfium.PdfDocument.new() as source:
        page = add_typed_page(source, text)
        with closing(page.render(scale=200 / 72)) as bitmap:
            image.set_bitmap(bitmap)
    image.set_matrix(pdfium.PdfMatrix().scale(400, 300))
    scan = pdf.new_page(400, 300)
    scan.insert_obj(image)
    scan.gen_content()
