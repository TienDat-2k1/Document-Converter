"""Read-only, bounded rendering of source pages for the document viewer."""
from dataclasses import dataclass
from pathlib import Path

import pymupdf as pdf
from PIL import Image

from app.core.models import DocumentError
from app.engines.image import MAX_PIXELS, page_image
from app.engines.pdf import open_pdf

TILE = 512
IMAGE_CACHE_PIXELS = 8_000_000


@dataclass
class Raster:
    image: Image.Image
    rect: tuple[float, float, float, float]


class PreviewSource:
    def __init__(self, path: Path, password: str):
        self.path = path
        self.password = password
        self.is_pdf = path.suffix.lower() == ".pdf"
        self.decoded = None

    def count(self):
        if self.is_pdf:
            with open_pdf(self.path, self.password) as document:
                return document.page_count
        with Image.open(self.path) as image:
            return getattr(image, "n_frames", 1)

    def page(self, number, *, edge=0, scale=1., tiles=()):
        """Return dimensions and rasters, keeping scene units independent of DPI."""
        if self.is_pdf:
            with open_pdf(self.path, self.password) as document:
                page = document[number - 1]
                size = page.rect.width, page.rect.height
                if edge:
                    return size, [self.pdf_raster(page, min(4., edge / max(size)), page.rect)]
                return size, [self.pdf_raster(page, scale, pdf.Rect(self.tile_rect(x, y, scale, size)))
                              for x, y in tiles]
        if self.decoded is not None and self.decoded[0] == number:
            return self.image_page(self.decoded[1], edge, scale, tiles)
        with Image.open(self.path) as source:
            source.seek(number - 1)
            if source.width * source.height > MAX_PIXELS:
                raise DocumentError("Page exceeds the preview pixel limit.")
            if edge:
                # JPEG can decode a reduced image directly. Read orientation
                # first so the scene always uses the full source dimensions.
                size = source.size
                if source.getexif().get(274, 1) in (5, 6, 7, 8):
                    size = size[::-1]
                source.draft("RGB", (edge, edge))
                image = page_image(source)
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                return size, [Raster(image, (0, 0, *size))]
            self.decoded = None
            image = page_image(source)
            if image.width * image.height <= IMAGE_CACHE_PIXELS:
                self.decoded = number, image
            return self.image_page(image, 0, scale, tiles)

    def image_page(self, image, edge, scale, tiles):
        if edge:
            return image.size, [Raster(image.resize(self.thumbnail_size(image.size, edge), Image.Resampling.LANCZOS),
                                       (0, 0, *image.size))]
        rasters = []
        for x, y in tiles:
            rect = self.tile_rect(x, y, scale, image.size)
            # Image detail is requested at native resolution only.
            tile = image.crop(tuple(round(value) for value in rect))
            rasters.append(Raster(tile, rect))
        return image.size, rasters

    @staticmethod
    def thumbnail_size(size, edge):
        factor = min(1, edge / max(size))
        return tuple(max(1, round(value * factor)) for value in size)

    @staticmethod
    def tile_rect(x, y, scale, size):
        length = TILE / scale
        return x * length, y * length, min((x + 1) * length, size[0]), min((y + 1) * length, size[1])

    @staticmethod
    def pdf_raster(page, scale, clip):
        pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=clip,
                              colorspace=pdf.csRGB, alpha=False)
        if not pix.width or not pix.height:
            raise DocumentError("This PDF page has no visible area.")
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples_mv)
        return Raster(image, (pix.x / scale, pix.y / scale,
                              (pix.x + pix.width) / scale, (pix.y + pix.height) / scale))
