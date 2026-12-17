"""Document data passed between engines, exporters and the review editor."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

Box = tuple[float, float, float, float]
Progress = Callable[[int, int], None]


class DocumentError(ValueError):
    """A user-correctable processing error."""


class Cancelled(Exception):
    pass


REGION_KINDS = ("text", "table", "image", "ignore")


@dataclass(frozen=True)
class Region:
    """Rectangle as fractions of the original visible page, before viewer rotation."""

    kind: str
    box: Box

    def __post_init__(self):
        x0, y0, x1, y1 = self.box
        if (self.kind not in REGION_KINDS or any(type(value) not in (float, int) for value in self.box)
                or not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1)):
            raise ValueError("Invalid region kind or source coordinates.")


@dataclass(frozen=True)
class PageRegions:
    number: int
    regions: tuple[Region, ...]
    rotation: int | None = None  # Counterclockwise quarter turns, as used by OCR.


@dataclass(frozen=True)
class Span:
    text: str
    box: Box
    confidence: float | None = None
    line: tuple[int, ...] = ()


@dataclass(frozen=True)
class TextRun:
    text: str
    font: str
    size: float
    flags: int
    underline: bool = False


@dataclass(frozen=True)
class CellOrigin:
    text: str
    box: Box | None


@dataclass
class Table:
    rows: list[list[str]]
    box: Box
    cells: dict[tuple[int, int], Box] = field(default_factory=dict)
    uncertain: set[tuple[int, int]] = field(default_factory=set)
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)
    origins: dict[tuple[int, int], CellOrigin] = field(default_factory=dict)
    verified: set[tuple[int, int]] = field(default_factory=set)
    warnings: dict[tuple[int, int], set[str]] = field(default_factory=dict)
    sparse: bool = False
    word_styles: dict = field(default_factory=dict)
    word_fills: dict = field(default_factory=dict)


@dataclass
class Page:
    number: int
    size: tuple[float, float]
    text: str
    spans: list[Span]
    tables: list[Table]
    preview: bytes = b""
    image: bytes = b""
    text_boxes: list[Box | None] = field(default_factory=list)
    pictures: list[tuple[Box, bytes]] = field(default_factory=list)
    coordinate_size: tuple[float, float] = (1, 1)
    original_preview: bytes = b""
    source_kind: str = "unknown"
    warnings: set[str] = field(default_factory=set)
    line_styles: list[list[TextRun]] = field(default_factory=list)
    alternatives: dict[Box, str] = field(default_factory=dict)
    review_identity: bytes = b""
    region: Region | None = None
    region_index: int = 0
    ocr_source: bytes = field(default=b"", repr=False)
    ocr_dpi: int = 0
    word_edits: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Options:
    pages: str = ""
    password: str = field(default="", repr=False)
    language: str = "vie+eng"
    preset: str = "balanced"
    dpi: int = 300
    psm: int = 3
    auto_rotate: bool = True
    deskew: bool = True
    denoise: bool = False
    binarize: bool = False
    contrast: bool = False
    shadow: bool = False
    perspective: tuple[tuple[float, float], ...] = ()
    crop: Box | None = None
    region_page: int | None = None
    table_strategy: str = "auto"
    force_ocr: bool = False
    adaptive_dpi: bool = True
    scan_rotation: int | None = None
    region_mode: bool = False
    regions: tuple[PageRegions, ...] = ()
    debug_directory: Path | None = None
    recover_tables: bool = True
    stamp_mode: str = "auto"
    stamp_regions: tuple[tuple[int, Box], ...] = ()
    keep_stamps: bool = False


@dataclass(frozen=True)
class ExportOptions:
    layout: bool = False
    paper: str = "original"
    font: str = "Segoe UI"
    font_size: int = 11
    margin: float = 1.0
    alignment: str = "left"
    page_breaks: bool = True
    include_images: bool = True
    sheet_mode: str = "table"
    source_page: bool = False
    repeat_header: bool = True
    excel_table: bool = True
    image_quality: int = 90
    image_width: int = 0
    image_height: int = 0
    image_color: str = "color"
    word_mode: str = "editable"
    excel_mode: str = "original"
    quality_report: bool = False
    forensic: bool = False
    word_source_margins: bool = False


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def tessdata(self) -> Path:
        return self.root / "models" / "tessdata"

    def prepare(self) -> None:
        for name in ("models/tessdata", "templates", "config", "data", "output", "temp"):
            (self.root / name).mkdir(parents=True, exist_ok=True)


def page_numbers(expression: str, count: int, *, repeated: bool = False) -> list[int]:
    """Return validated zero-based indices, preserving the requested order."""
    if not expression.strip():
        return list(range(count))
    result = []
    for part in expression.split(","):
        bounds = part.strip().split("-")
        try:
            if len(bounds) > 2:
                raise ValueError
            first, last = int(bounds[0]), int(bounds[-1])
            if not 1 <= first <= last <= count:
                raise ValueError
        except ValueError:
            raise DocumentError(f"Invalid page selection. Enter pages from 1 to {count}, e.g. 1,3-5.") from None
        result.extend(range(first - 1, last))
    return result if repeated else list(dict.fromkeys(result))


def center_in(box: Box, region: Box) -> bool:
    x = (box[0] + box[2]) / 2
    y = (box[1] + box[3]) / 2
    return region[0] <= x < region[2] and region[1] <= y < region[3]
