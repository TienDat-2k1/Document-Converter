"""Bounded OCR retries on the same page coordinate space."""
from dataclasses import replace
from statistics import mean, median

from PIL import Image, ImageOps

from app.core.models import Box, CellOrigin, DocumentError, Options, Span, Table
from app.core.quality import field_kind
from app.engines.image import MAX_PIXELS, recognition_variant, text_ink
from app.engines.ocr import LOW_CONFIDENCE, OCR
from app.engines.table import bounds, cell_text, span_lines

DETAILED = {"high", "forensic"}


def region_ocr(engine: OCR, image: Image.Image, box: Box, language: str, dpi: int,
               method: str, psm: int, numeric=False) -> list[Span]:
    x0, y0, x1, y1 = box
    left, top = max(0, int(x0)), max(0, int(y0))
    right, bottom = min(image.width, round(x1)), min(image.height, round(y1))
    if right - left < 3 or bottom - top < 3:
        return []
    cropped = recognition_variant(image.crop((left, top, right, bottom)), method)
    scale = min(2.0, max(1.0, 46.0 / cropped.height)) if psm == 7 else 1.0
    if cropped.width * cropped.height * scale * scale < MAX_PIXELS:
        cropped = cropped.resize((round(cropped.width * scale), round(cropped.height * scale)), Image.Resampling.LANCZOS)
    else:
        scale = 1.0
    margin = 10
    padded = ImageOps.expand(cropped, border=margin, fill="white")
    if hasattr(engine, "recognize_region"):
        words = engine.recognize_region(padded, language, dpi, psm, numeric=numeric)
    elif numeric:
        raise DocumentError("Numeric region OCR requires the local Tesseract CLI.")
    else:
        words = engine.recognize(padded, language, dpi, psm)
    return [replace(word, box=tuple(max(0, (value - margin) / scale) + (left, top)[i % 2]
                                     for i, value in enumerate(word.box))) for word in words]


def confidence(words: list[Span]) -> float:
    return mean((word.confidence or 0) for word in words) if words else 0


def recognize_page(engine, image: Image.Image, options: Options, dpi: int, psm: int):
    words = engine.recognize(image, options.language, dpi, psm)
    warnings = set()
    if options.preset in DETAILED and not words and text_ink(image) >= 3:
        words = engine.recognize(recognition_variant(image, "contrast"), options.language, dpi, 11)
        if words:
            warnings.add("secondary_ocr_only")
    return words, warnings


def retry_lines(engine, image: Image.Image, words: list[Span], options: Options, dpi: int, *, word_review=False):
    """Expose alternative readings without editing primary OCR prose."""
    if (not word_review and options.preset not in DETAILED) or not getattr(engine, "executable", None):
        return set(), {}
    lines = span_lines(words)
    candidates = sorted((i for i, line in enumerate(lines) if confidence(line) < LOW_CONFIDENCE),
                        key=lambda i: confidence(lines[i]))[:8]
    warnings = set()
    proposals = {}
    for index in candidates:
        original = lines[index]
        padding = max(4, int(median(w.box[3] - w.box[1] for w in original) * .35))
        x0, y0, x1, y1 = bounds(original)
        area = x0 - padding, y0 - padding, x1 + padding, y1 + padding
        alternatives = [region_ocr(engine, image, area, options.language, dpi, method, 7)
                        for method in ("contrast", "threshold")]
        if word_review and "vie" in options.language.split("+"):
            alternatives.append(region_ocr(engine, image, area, "vie", dpi, "original", 7))
            # A suggestion must be supported by distinct reads of the source.
            alternatives = [candidate for candidate in alternatives if candidate and
                            sum(cell_text(candidate) == cell_text(other) for other in alternatives) >= 2]
            if not alternatives:
                continue
        candidate = max(alternatives, key=confidence)
        before, after = cell_text(original), cell_text(candidate)
        if after and after != before:
            warnings.add("ocr_alternative_disagrees")
            if confidence(candidate) >= 78:
                proposals[bounds(original)] = after
    return warnings, proposals


def remember_cells(table: Table) -> None:
    for row, entries in enumerate(table.rows):
        for col, entry in enumerate(entries):
            key = row, col
            if key not in table.origins:
                table.origins[key] = CellOrigin(entry, table.cells.get(key))


def retry_cells(engine, image: Image.Image, tables: list[Table], options: Options, dpi: int) -> None:
    for table in tables:
        remember_cells(table)
    if options.preset not in DETAILED or not getattr(engine, "executable", None):
        return
    remaining = 16
    for table in tables:
        for (r, c), (x0, y0, x1, y1) in table.cells.items():
            entry = table.rows[r][c]
            if entry and (r, c) not in table.uncertain:
                continue
            area = (x0 + 3, y0 + 3, x1 - 3, y1 - 3)
            if min(area[2] - area[0], area[3] - area[1]) < 6:
                continue
            crop = image.crop(tuple(map(int, area)))
            if not entry and text_ink(crop) < 2:
                continue
            issues = table.warnings.setdefault((r, c), set())
            if not entry:
                issues.add("unreadable_cell")
            if not remaining:
                issues.add("retry_limit")
                continue
            remaining -= 1
            words = region_ocr(engine, image, area, options.language, dpi, "contrast", 6)
            alternative = cell_text(words)
            if alternative and alternative != entry:
                issues.add("ocr_alternative_disagrees")
                header = table.rows[0][c] if c < len(table.rows[0]) else ""
                if not entry and r and field_kind(header) == "text" and options.preset != "forensic" and confidence(words) >= 86:
                    table.rows[r][c] = alternative
                    table.uncertain.add((r, c))
                    issues.discard("unreadable_cell")
