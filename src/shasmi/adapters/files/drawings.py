"""PDF drawings for takeoff: page sizes and the revision overlay, with PDFium (pypdfium2) and Pillow.

pypdfium2 is Apache-2.0 OR BSD-3-Clause and PDFium is BSD-3-Clause; no AGPL PDF library is used. The
overlay renders both pages at the same pixel size, takes "ink" (dark pixels) on each, and marks where
ink was removed (old, not new) or added (new, not old). The other page's ink is first grown by one pixel
so anti-aliasing and sub-pixel shifts don't count as changes. Changed pixels are grouped on a grid and
runs of changed cells on a row become one rectangle, in normalised sheet coordinates.
"""

from __future__ import annotations

from dataclasses import dataclass

import pypdfium2 as pdfium  # type: ignore[import-untyped]
from PIL import Image, ImageChops, ImageFilter

from shasmi.core.problems import ProblemType, ShasmiError

__all__ = ["MAX_PAGES", "Box", "PdfDrawings", "PdfInfo"]

MAX_PAGES = 500
Box = tuple[float, float, float, float]  # x0, y0, x1, y1, each 0 to 1
_WIDTH = 1600  # overlay raster width in pixels
_INK = 160  # grey level below which a pixel is ink
_CELL = 16  # grid cell in pixels
_MIN_CELL_PIXELS = 3
_MAX_BOXES = 400


@dataclass(frozen=True, slots=True)
class PdfInfo:
    """A PDF's pages as (width, height) in points."""

    pages: tuple[tuple[float, float], ...]


def _open(data: bytes) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(data)
    except Exception:  # PdfiumError and friends: a damaged or encrypted file is the user's to fix
        raise ShasmiError(ProblemType.VALIDATION, "The file isn't a readable PDF") from None


def _ink(doc: pdfium.PdfDocument, page_no: int, size: tuple[int, int]) -> Image.Image:
    page = doc[page_no - 1]
    w, _ = page.get_size()
    img: Image.Image = page.render(scale=size[0] / w, grayscale=True).to_pil().convert("L")
    if img.size != size:
        img = img.resize(size)
    return img.point(lambda v: 255 if v < _INK else 0)


def _boxes(mask: Image.Image) -> list[Box]:
    w, h = mask.size
    out: list[Box] = []
    for top in range(0, h, _CELL):
        run: int | None = None
        for left in range(0, w + _CELL, _CELL):
            on = False
            if left < w:
                cell = mask.crop((left, top, min(left + _CELL, w), min(top + _CELL, h)))
                on = cell.histogram()[255] >= _MIN_CELL_PIXELS
            if on and run is None:
                run = left
            elif not on and run is not None:
                out.append((run / w, top / h, min(left, w) / w, min(top + _CELL, h) / h))
                run = None
            if len(out) >= _MAX_BOXES:
                return out
    return out


class PdfDrawings:
    """Reads drawing PDFs: page sizes, and removed and added regions between two pages."""

    def info(self, data: bytes) -> PdfInfo:
        """The page sizes; refuses a file that isn't a PDF or has more than MAX_PAGES pages."""
        doc = _open(data)
        if not 1 <= len(doc) <= MAX_PAGES:
            raise ShasmiError(ProblemType.VALIDATION, f"A drawing set has 1 to {MAX_PAGES} pages")
        return PdfInfo(tuple(tuple(doc[i].get_size()) for i in range(len(doc))))

    def diff(self, old: bytes, old_page: int, new: bytes, new_page: int) -> tuple[list[Box], list[Box]]:
        """(removed, added) rectangles of the new page against the old one."""
        a, b = _open(old), _open(new)
        if not (1 <= old_page <= len(a) and 1 <= new_page <= len(b)):
            raise ShasmiError(ProblemType.VALIDATION, "That page isn't in the file")
        w, h = b[new_page - 1].get_size()
        size = (_WIDTH, max(1, round(_WIDTH * h / w)))
        ink_old, ink_new = _ink(a, old_page, size), _ink(b, new_page, size)
        grow = ImageFilter.MaxFilter(3)
        removed = ImageChops.subtract(ink_old, ink_new.filter(grow))
        added = ImageChops.subtract(ink_new, ink_old.filter(grow))
        return _boxes(removed), _boxes(added)
