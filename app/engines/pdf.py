"""PDF loading, rendering and page transformations."""
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from threading import RLock

import pymupdf as pdf
from PIL import Image

from app.core.models import DocumentError
from app.engines.image import MAX_PIXELS


# MuPDF access is shared by the conversion and preview workers.
pdf_access = RLock()


@contextmanager
def open_pdf(path: Path, password: str = ""):
    with pdf_access, pdf.open(path) as document:
        if not document.is_pdf:
            raise DocumentError("The source is not a PDF with pages.")
        if document.needs_pass and not document.authenticate(password):
            raise DocumentError("Enter the correct PDF password.")
        if not document.page_count:
            raise DocumentError("The source is not a PDF with pages.")
        yield document


def render(page: pdf.Page, dpi: int) -> Image.Image:
    scale = dpi / 72
    if page.rect.width * page.rect.height * scale * scale > MAX_PIXELS:
        raise DocumentError("Page exceeds the pixel limit. Choose a lower DPI.")
    raster = page.get_pixmap(dpi=dpi, colorspace=pdf.csRGB, alpha=False, annots=False)
    return Image.frombytes("RGB", (raster.width, raster.height), raster.samples_mv)


def image_pdf(image: Image.Image, dpi: int) -> tuple[bytes, float, float]:
    data = BytesIO()
    image.convert("RGB").save(data, "PNG")
    return data.getvalue(), image.width * 72 / dpi, image.height * 72 / dpi
