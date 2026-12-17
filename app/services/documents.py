"""Conversion use cases shared by individual jobs, review and batch."""
from hashlib import sha256
import os
import shutil
from contextlib import contextmanager
from dataclasses import replace
from itertools import groupby
from math import ceil, floor
from pathlib import Path
from threading import Event
import unicodedata
from uuid import uuid4

import pymupdf as pdf
from PIL import Image, ImageDraw

from app.core.models import Cancelled, DocumentError, ExportOptions, Options, Page, Paths, Progress, Span, TextRun, center_in, page_numbers
from app.core.quality import Inspection, OutputFiles, QUALITY_SUFFIX, is_quality_report
from app.engines.form_grid import align_form_grid, axis_grid, quarter_turn, separate_rules
from app.engines.form_ocr import orient_form, recognize_cells, recognize_form
from app.engines.image import MAX_PIXELS, page_image, png, prepare, text_ink
from app.engines.layout import reading_lines
from app.engines.ocr import OCR, PRESETS, Tesseract
from app.engines.pdf import image_pdf, open_pdf, render
from app.engines.quality_ocr import DETAILED, recognize_page, region_ocr, remember_cells, retry_cells, retry_lines
from app.engines.table import bounds, cell_text, raster_tables, span_lines, vector_tables, without_tables
from app.exporters.office import excel, plain_text, tabular_csv, word
from app.services.pipeline_debug import PipelineDebug

IMAGE_FORMATS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
OFFICE = {"docx": word, "xlsx": excel, "csv": tabular_csv, "txt": plain_text}


def check_stop(cancelled: Event) -> None:
    if cancelled.is_set():
        raise Cancelled


class Output:
    """Publish completed files under unique names, including simultaneous jobs."""

    def __init__(self, directory: Path, minimum_free: int = 0):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(directory).free < max(16 * 1024**2, minimum_free):
            raise DocumentError("Insufficient free space in the output directory.")

    @contextmanager
    def staging(self):
        parent = self.directory.resolve()
        directory = parent / f".dcpro-{uuid4().hex}"
        # A Windows rename retains the file ACL inherited while staging.
        # Inherit the selected output folder ACL rather than a private temp ACL.
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        try:
            yield directory
        finally:
            if directory.resolve().parent != parent:
                raise DocumentError("The staging directory changed during processing.")
            shutil.rmtree(directory)

    def publish(self, staging: Path, cancelled: Event, quality_status="success") -> list[Path]:
        published = []
        paired_reports = set()
        try:
            for file in sorted(staging.iterdir(), key=lambda path: (is_quality_report(path), path.name)):
                if file in paired_reports:
                    continue
                check_stop(cancelled)
                extension = QUALITY_SUFFIX if file.name.endswith(QUALITY_SUFFIX) else file.suffix
                stem = file.name.removesuffix(extension) if extension else file.name
                report = staging / f"{stem}{QUALITY_SUFFIX}"
                paired = report != file and report.is_file()
                for suffix in range(10000):
                    base = stem if suffix == 0 else f"{stem} ({suffix + 1})"
                    target = self.directory / f"{base}{extension}"
                    report_target = self.directory / f"{base}{QUALITY_SUFFIX}"
                    if paired and report_target.exists():
                        continue
                    try:
                        self._publish_file(file, target)
                    except FileExistsError:
                        continue
                    if paired:
                        try:
                            self._publish_file(report, report_target)
                        except BaseException as error:
                            if os.name == "nt":
                                target.rename(file)
                            else:
                                target.unlink()
                            if isinstance(error, FileExistsError):
                                continue
                            raise
                        paired_reports.add(report)
                    published.append(target)
                    if paired:
                        published.append(report_target)
                    break
                else:
                    raise DocumentError("Unable to reserve another output filename.")
        except BaseException:
            for file in published:
                file.unlink()
            raise
        return OutputFiles(sorted(published, key=is_quality_report), quality_status)

    @staticmethod
    def _publish_file(file, target):
        if os.name == "nt":
            file.rename(target)
        else:
            os.link(file, target)


def _native_spans(page: pdf.Page, clip: pdf.Rect | None = None) -> list[Span]:
    return [Span(unicodedata.normalize("NFC", w[4]), tuple(w[:4]), line=(w[5], w[6]))
            for w in page.get_text("words", clip=clip, sort=True)]


def _native_styles(page: pdf.Page) -> list[tuple[pdf.Rect, list[TextRun]]]:
    content = page.get_text("dict", flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)
    return [(pdf.Rect(line["bbox"]),
             [TextRun(unicodedata.normalize("NFC", span["text"]), span["font"], span["size"],
                      span["flags"], bool(span.get("char_flags", 0) & 2)) for span in line["spans"]])
            for block in content["blocks"] if block["type"] == 0 for line in block["lines"]]


def _style_lines(page: Page, native: pdf.Page) -> None:
    styles = _native_styles(native)
    for text, box in zip(page.text.splitlines(), page.text_boxes):
        target = pdf.Rect(box)
        matches = [runs for region, runs in styles if (target & region).get_area() > .5 * target.get_area()
                   and "".join(run.text for run in runs).split() == text.split()]
        page.line_styles.append(matches[0] if matches else [])


def _region_spans(words, box: pdf.Rect, size, line_prefix: int):
    scale = box.width / size[0], box.height / size[1]
    return [replace(word, box=tuple(coord * scale[i % 2] + (box.x0, box.y0)[i % 2]
                                    for i, coord in enumerate(word.box)), line=(line_prefix, *word.line))
            for word in words]


def _region_table(table, box: pdf.Rect, size):
    def translate(coords):
        return tuple(coord * (box.width, box.height)[i % 2] / size[i % 2] + (box.x0, box.y0)[i % 2]
                     for i, coord in enumerate(coords))
    table.box = translate(table.box)
    table.cells = {key: translate(value) for key, value in table.cells.items()}
    table.origins = {key: replace(origin, box=translate(origin.box)) if origin.box else origin
                     for key, origin in table.origins.items()}
    return table


def _scan_dpi(options: Options, default: int, images: list[dict], page_area: float) -> int:
    if options.preset not in DETAILED or not options.adaptive_dpi:
        return default
    covered = [data for data in images if pdf.Rect(data["bbox"]).get_area() > .20 * page_area]
    if not covered:
        return default
    best = max(covered, key=lambda data: pdf.Rect(data["bbox"]).get_area())
    box = pdf.Rect(best["bbox"])
    source = min(best["width"] * 72 / box.width, best["height"] * 72 / box.height)
    # Keep a useful text sampling floor for low-resolution scans in quality presets.
    return max(default - 100, 200, min(600, round(source * 1.15 / 50) * 50))


def _table_dpi(page, dpi, options, tables):
    """Avoid amplifying JPEG artefacts on a scan that is already oversampled."""
    if dpi <= 300 or not tables or not options.recover_tables or options.table_strategy == "text":
        return dpi
    for entry in page.get_image_info():
        bounds = pdf.Rect(entry["bbox"])
        if bounds.get_area() < .85 * page.rect.get_area():
            continue
        if min(entry["width"] / bounds.width, entry["height"] / bounds.height) * 72 < 250:
            probe = render(page, 110)
            if align_form_grid(probe)[1] is not None:
                return 300
    return dpi


PREVIEW_EDGE = 4096
PREVIEW_PIXELS = 10_000_000
REVIEW_EDGE = 3072


def _thumbnail(image: Image.Image, max_size: int) -> bytes:
    image = image.copy()
    image.thumbnail((max_size, max_size))
    return png(image)


def _preview_png(image: Image.Image, edge: int) -> bytes:
    # A lossless thumbnail keeps text sharp at zoom while bounding the decoded bitmap.
    limit = max(1, min(edge, int(max(image.size) * (PREVIEW_PIXELS / (image.width * image.height)) ** .5)))
    if max(image.size) > limit:
        image = image.copy()
        image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
    return png(image)


def _unreliable_scan_table(table) -> bool:
    filled = {(r, c) for r, row in enumerate(table.rows) for c, text in enumerate(row) if text.strip()}
    if len(filled) < 10:
        return False
    doubtful = len(filled & table.uncertain)
    return doubtful >= len(filled) * .55


def _pdf_preview(page: pdf.Page, target_dpi: int, edge: int) -> bytes:
    dpi = max(1, min(target_dpi, int(edge * 72 / max(page.rect.width, page.rect.height)),
                     int(72 * (PREVIEW_PIXELS / page.rect.get_area()) ** .5)))
    return _preview_png(render(page, dpi), edge)


def _page(number, size, spans, tables, preview=b"", image=b"", pictures=None, coordinates=None) -> Page:
    lines = reading_lines(span_lines(without_tables(spans, tables)), (coordinates or size)[0])
    return Page(number, size, "\n".join(" ".join(w.text for w in line) for line in lines),
                spans, tables, preview, image, [bounds(line) for line in lines], pictures or [], coordinates or size)


def _pdf_pictures(page: pdf.Page) -> list:
    pictures = []
    seen = set()
    for entry in page.get_image_info(xrefs=True):
        xref = entry["xref"]
        box = pdf.Rect(entry["bbox"]) & (page.rect * page.derotation_matrix)
        if not xref or box.is_empty or (xref, tuple(box)) in seen:
            continue
        seen.add((xref, tuple(box)))
        pictures.append((tuple(box), png(render_clip(page, box))))
    return pictures


def render_clip(page: pdf.Page, box: pdf.Rect, dpi: int = 72) -> Image.Image:
    scale = min(dpi / 72, (MAX_PIXELS / max(1, box.get_area())) ** .5)
    pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=box * page.rotation_matrix,
                          colorspace=pdf.csRGB, alpha=False, annots=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples_mv)


def _scaled_box(box, size):
    return tuple(value * size[i % 2] for i, value in enumerate(box))


def _region_jobs(count, options):
    layouts = {layout.number: layout for layout in options.regions}
    if any(not 1 <= number <= count for number in layouts) or len(layouts) != len(options.regions):
        raise DocumentError("Region layouts do not match the source pages.")
    if any(layout.rotation not in (None, 0, 1, 2, 3) for layout in layouts.values()):
        raise DocumentError("Invalid region rotation.")
    jobs = []
    for index in page_numbers(options.pages, count):
        layout = layouts.get(index + 1)
        if layout is None:
            continue
        items = [(i, region) for i, region in enumerate(layout.regions, 1) if region.kind != "ignore"]
        jobs.extend((layout, i, region) for i, region in
                    sorted(items, key=lambda item: (item[1].box[1], item[1].box[0])))
    if not jobs:
        raise DocumentError("No Text, Table or Image regions are selected on the requested pages.")
    return jobs


class Documents:
    def __init__(self, paths: Paths, stop: Event, progress: Progress, ocr: OCR | None = None):
        self.paths, self.stop, self.progress = paths, stop, progress
        self.ocr = ocr if ocr is not None else Tesseract(paths.tessdata, paths.root / "models" / "engine", stop)

    def preview(self, source: Path, number: int, password: str) -> tuple[bytes, int]:
        if source.suffix.lower() == ".pdf":
            with open_pdf(source, password) as document:
                page = document[page_numbers(str(number), document.page_count)[0]]
                return _pdf_preview(page, 300, PREVIEW_EDGE), document.page_count
        with Image.open(source) as image:
            count = getattr(image, "n_frames", 1)
            image.seek(page_numbers(str(number), count)[0])
            return _preview_png(page_image(image), PREVIEW_EDGE), count

    def rerecognize(self, source, page, boxes, password, language, dpi, method, psm, numeric):
        """Read clipped PDF source or the lossless aligned recognition surface."""
        results = {}
        if page.source_kind in {"native", "mixed"} and source.suffix.lower() == ".pdf":
            with open_pdf(source, password) as document:
                original = document[page.number - 1]
                if original.rotation:
                    original.remove_rotation()
                for index, (key, box) in enumerate(boxes.items(), 1):
                    check_stop(self.stop)
                    area = pdf.Rect(box) & original.rect
                    if area.is_empty:
                        continue
                    image = render_clip(original, area, dpi)
                    results[key] = cell_text(region_ocr(self.ocr, image, (0, 0, *image.size),
                                                        language, dpi, method, psm, numeric))
                    self.progress(index, len(boxes))
        else:
            from io import BytesIO
            if not page.ocr_source:
                raise DocumentError("Reopen recognition to obtain a full-resolution source for this page.")
            with Image.open(BytesIO(page.ocr_source)) as surface:
                for index, (key, box) in enumerate(boxes.items(), 1):
                    check_stop(self.stop)
                    coords = tuple(value * surface.size[i % 2] / page.coordinate_size[i % 2]
                                   for i, value in enumerate(box))
                    clip = surface.crop(tuple(round(value) for value in coords))
                    factor = dpi / (page.ocr_dpi or dpi)
                    if factor != 1 and clip.width * clip.height * factor ** 2 <= MAX_PIXELS:
                        clip = clip.resize(tuple(max(1, round(n * factor)) for n in clip.size), Image.Resampling.LANCZOS)
                    results[key] = cell_text(region_ocr(self.ocr, clip, (0, 0, *clip.size), language, dpi, method, psm, numeric))
                    self.progress(index, len(boxes))
        return {key: result for key, result in results.items() if result.strip()}

    def _raster_page(self, image, options, number, size, review, layout, tables, *, render_dpi=None, word_layout=False,
                     stamp_preview=False):
        preset_dpi, psm = PRESETS.get(options.preset, (options.dpi, options.psm))
        dpi = render_dpi or preset_dpi
        original = image
        stamp_pictures = []
        manual = dict(options.stamp_regions).get(number) if word_layout else None
        debug = PipelineDebug(options.debug_directory, number) if options.debug_directory else None
        if debug:
            debug.source(image, options, dpi)
        if (render_dpi is None and options.adaptive_dpi and options.preset in DETAILED
                and image.width < 1000 and max(image.size) < 1500):
            factor = min(1.6, 1500 / max(image.size))
            image = image.resize(tuple(round(value * factor) for value in image.size), Image.Resampling.LANCZOS)
            dpi = min(600, round(dpi * factor))
        grid = None
        if tables and options.table_strategy != "text" and getattr(self.ocr, "executable", None):
            geometry = Options(crop=options.crop, perspective=options.perspective, deskew=False)
            surface = prepare(image, geometry) if options.crop or options.perspective else image
            aligned, grid = align_form_grid(surface, check_edges=True) if word_layout else align_form_grid(surface)
            if grid is None and options.recover_tables:
                grid = axis_grid(surface)
                if grid is None and surface.width > surface.height:
                    # The long-axis Hough pass can recover a rotated grid missed
                    # by the short-axis pass. Return to the caller's orientation.
                    turned, other = align_form_grid(quarter_turn(surface, 3))
                    if other:
                        grid = other.turn(1, *turned.size)
                        aligned = quarter_turn(turned, 1)
            if grid:
                image = aligned
                if options.scan_rotation:
                    grid = grid.turn(options.scan_rotation, *image.size)
                    image = quarter_turn(image, options.scan_rotation)
                elif options.auto_rotate and options.scan_rotation is None and not options.perspective:
                    image, grid = orient_form(self.ocr, image, grid, options.language, dpi,
                                             lambda: check_stop(self.stop))
                if not options.recover_tables and not word_layout:
                    image = prepare(image, replace(options, crop=None, perspective=(), deskew=False))
        if not grid:
            if options.auto_rotate and options.scan_rotation is None and not options.crop and not options.perspective:
                image = self.ocr.orient(image, dpi)
            filters = replace(options, denoise=False, binarize=False, contrast=False, shadow=False) if word_layout else options
            image = prepare(image, filters)
            if options.scan_rotation:
                image = quarter_turn(image, options.scan_rotation)
        unmasked = image
        if stamp_preview:
            return Page(number, size, "", [], [], preview=_preview_png(image, REVIEW_EDGE))
        if word_layout and (options.stamp_mode == "auto" or manual and options.stamp_mode == "manual"):
            from app.engines.word_scan import mask_stamps
            image, stamp_pictures = mask_stamps(image, manual if options.stamp_mode == "manual" else None)
        aligned_preview = image
        if word_layout and grid and not options.recover_tables:
            image = prepare(image, replace(options, crop=None, perspective=(), deskew=False))
        recovered = None
        if grid and options.recover_tables:
            if (image.width > image.height) != (size[0] > size[1]) and not options.region_mode and not options.crop:
                size = size[::-1]
            if word_layout:
                from app.engines.word_scan import word_rules
                grid, clean, horizontal, vertical = word_rules(image, grid)
            else:
                clean, horizontal, vertical = separate_rules(image, grid)
            if debug:
                debug.surface(image, clean, (horizontal, vertical))
            recovered = recognize_cells(self.ocr, clean, grid, (horizontal, vertical), options, dpi,
                                        lambda: check_stop(self.stop), debug, word_layout=word_layout,
                                        aligned_source=image)
            if word_layout:
                from app.engines.word_scan import scan_cell_styles
                scan_cell_styles(recovered, clean, size[1])
            del horizontal, vertical
            # Isolate the surrounding prose. Cell OCR already covers this frame.
            image = clean.copy()
            ImageDraw.Draw(image).rectangle(grid.box, fill=255)
        elif debug:
            debug.surface(image, image)
        if not grid and options.preset == "fast" and max(image.size) > 1600:
            image = image.copy()
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        check_stop(self.stop)
        spans, warnings = recognize_page(self.ocr, image, options, dpi, psm)
        strategy = "lines" if grid else options.table_strategy
        found = raster_tables(image, spans, strategy, allow_empty=options.preset in DETAILED) if tables else []
        if grid:
            if recovered is None:
                recovered = recognize_form(self.ocr, image, grid, spans, options.language, dpi,
                                           lambda: check_stop(self.stop))
            frame = pdf.Rect(recovered.box)
            found = [recovered] + [table for table in found if (pdf.Rect(table.box) & frame).get_area()
                                   <= .15 * pdf.Rect(table.box).get_area()]
        elif found and getattr(self.ocr, "executable", None):
            reliable = [table for table in found if not _unreliable_scan_table(table)]
            if len(reliable) != len(found):
                warnings.add("unreliable_table_grid")
            found = reliable
        if grid and options.recover_tables:
            remember_cells(recovered)
            retry_cells(self.ocr, image, found[1:], options, dpi)
        else:
            retry_cells(self.ocr, image, found, options, dpi)
        prose = without_tables(spans, found)
        if word_layout:
            from app.engines.word_source import split_columns
            spans = split_columns(spans, image.width)
            prose = without_tables(spans, found)
        disagreements, proposals = retry_lines(self.ocr, image, prose, options, dpi, word_review=word_layout)
        page = _page(number, size, spans, found, _preview_png(aligned_preview, REVIEW_EDGE) if review else b"",
                     _thumbnail(original, 2400) if layout else b"", coordinates=image.size)
        page.alternatives = proposals
        page.source_kind = "scan"
        if stamp_pictures:
            page.warnings.add("stamp_overlap_review")
            for box, art in stamp_pictures:
                box = tuple(value * image.size[i%2] / aligned_preview.size[i%2] for i,value in enumerate(box))
                for table in found:
                    for key, cell in table.cells.items():
                        if (pdf.Rect(cell) & pdf.Rect(box)).get_area() > .01*pdf.Rect(cell).get_area():
                            table.warnings.setdefault(key,set()).add("stamp_overlap_review")
                if options.keep_stamps:
                    page.pictures.append((box,art))
        page.warnings.update(warnings | disagreements)
        if review:
            page.ocr_source = png(clean if grid and options.recover_tables else aligned_preview.convert("L"))
            page.ocr_dpi = dpi
            # Older review sessions identify the page using the 1,600 px thumbnail.
            page.review_identity = sha256(_thumbnail(aligned_preview if grid else image, 1600)).digest()
        if not spans and not any(any(row) for table in found for row in table.rows):
            page.warnings.add("text_missing" if text_ink(image) >= 3 else "blank_or_graphic")
        if review and aligned_preview is not original:
            page.original_preview = _preview_png(unmasked if stamp_pictures else original, REVIEW_EDGE)
        if debug:
            debug.result(aligned_preview, page)
        return page

    def _mixed_regions(self, page, spans, tables, crop, options, dpi, detect_tables, *, word_layout=False):
        scope = (crop or page.rect) & page.rect
        if scope.is_empty:
            return spans, tables, set(), False
        images = [pdf.Rect(data["bbox"]) & scope for data in page.get_image_info()]
        images = sorted({tuple(box) for box in images if box.get_area() >= 0.06 * scope.get_area()},
                        key=lambda coords: (coords[1], coords[0]))
        additions, warnings, regions = [], set(), []
        for number, geometry in enumerate(images, 1):
            box = pdf.Rect(geometry)
            if any((box & old).get_area() >= .92 * box.get_area() for old in regions):
                continue
            regions.append(box)
            check_stop(self.stop)
            image = render_clip(page, box, dpi)
            if word_layout and options.stamp_mode == "auto":
                from app.engines.word_scan import mask_stamps
                image, seals = mask_stamps(image)
                if seals:
                    warnings.add("stamp_overlap_review")
            local = replace(options, crop=None, perspective=(), auto_rotate=False, deskew=False)
            image = prepare(image, local)
            words, issues = recognize_page(self.ocr, image, local, dpi, PRESETS.get(options.preset, (options.dpi, options.psm))[1])
            warnings.update(issues)
            if not words:
                if text_ink(image) >= 3:
                    warnings.add("text_missing")
                continue
            existing = [pdf.Rect(word.box) for word in spans if center_in(word.box, tuple(box))]
            recovered = _region_spans(words, box, image.size, -number)
            additions.extend(word for word in recovered if not any(
                (pdf.Rect(word.box) & original).get_area() > .4 * min(pdf.Rect(word.box).get_area(), original.get_area())
                for original in existing))
            if detect_tables:
                found = raster_tables(image, words, local.table_strategy, allow_empty=local.preset in DETAILED)
                retry_cells(self.ocr, image, found, local, dpi)
                for table in found:
                    table = _region_table(table, box, image.size)
                    frame = pdf.Rect(table.box)
                    if not any((frame & pdf.Rect(old.box)).get_area() > .25 * frame.get_area() for old in tables):
                        tables.append(table)
        combined = sorted(span_lines(spans + additions), key=lambda group: (
            min(word.box[1] for word in group), min(word.box[0] for word in group)))
        return [word for group in combined for word in group], tables, warnings, bool(regions)

    def analyze(self, source: Path, options: Options, *, review=False, layout=False, tables=True, pictures=False, word_layout=False,
                stamp_preview=False):
        """Yield pages with coordinates in the preview's declared coordinate space."""
        if options.region_mode:
            yield from self.analyze_regions(source, options, review=review)
            return
        dpi, _ = PRESETS.get(options.preset, (options.dpi, options.psm))
        if source.suffix.lower() == ".pdf":
            with open_pdf(source, options.password) as document:
                indices = page_numbers(options.pages, document.page_count)
                for done, index in enumerate(indices, 1):
                    check_stop(self.stop)
                    page = document[index]
                    size = tuple(page.rect)[2:]
                    page_options = self._region_options(options, index + 1)
                    # Normalize rotation inside this in-memory document so OCR,
                    # coordinates and preview all use the same visible orientation.
                    if page.rotation:
                        page.remove_rotation()
                    spans = _native_spans(page)
                    clean = [word for word in spans if not any(c == "\ufffd" or unicodedata.category(c) == "Co" for c in word.text)]
                    damaged = bool(spans) and len(clean) < .85 * len(spans)
                    clip = None
                    if page_options.crop:
                        clip = pdf.Rect([value * size[i % 2] for i, value in enumerate(page_options.crop)])
                    found = []
                    if spans and tables and not options.force_ocr and not damaged:
                        found = vector_tables(page, options.table_strategy, clip)
                        if not found and options.table_strategy == "auto":
                            found = vector_tables(page, "text", clip)
                    if options.force_ocr or not spans or damaged or page_options.perspective:
                        target_dpi = _table_dpi(page, dpi, page_options, tables)
                        scan_dpi = _scan_dpi(page_options, target_dpi, page.get_image_info(), page.rect.get_area())
                        image = render(page, scan_dpi)
                        if tables and scan_dpi < target_dpi and options.table_strategy != "text":
                            if raster_tables(image, [], "lines", allow_empty=True):
                                # Ruled cells often have smaller type than the page's prose.
                                scan_dpi = target_dpi
                                image = render(page, scan_dpi)
                        result = self._raster_page(image, page_options, index + 1, size,
                                                   review, layout, tables, render_dpi=scan_dpi, word_layout=word_layout,
                                                   stamp_preview=stamp_preview)
                        if review and scan_dpi < 240:
                            result.original_preview = _pdf_preview(page, 240, REVIEW_EDGE)
                        if damaged:
                            result.warnings.add("damaged_native_layer")
                    else:
                        if stamp_preview:
                            raise DocumentError("This page has a native text layer. Select Force OCR to mask a scanned seal.")
                        if clip is not None:
                            spans = [span for span in spans if center_in(span.box, tuple(clip))]
                        spans, found, warnings, mixed = self._mixed_regions(page, spans, found, clip, page_options, dpi, tables,
                                                                         word_layout=word_layout)
                        preview = _pdf_preview(page, 240, REVIEW_EDGE) if review else b""
                        page_art = _thumbnail(render(page, min(200, dpi)), 2400) if layout else b""
                        graphics = _pdf_pictures(page) if pictures and not layout else []
                        if mixed:
                            supplemental = [word for word in spans if word.line and word.line[0] < 0]
                            graphics = [(box, data) for box, data in graphics
                                        if not any(center_in(word.box, box) for word in supplemental)]
                        result = _page(index + 1, size, spans, found, preview, page_art, graphics)
                        result.source_kind = "mixed" if mixed else "native"
                        result.warnings.update(warnings)
                        if review:
                            result.review_identity = sha256(_thumbnail(render(page, min(144, dpi)), 1600)).digest()
                        for table in found:
                            remember_cells(table)
                        if pictures:
                            _style_lines(result, page)
                        if word_layout:
                            from app.engines.word_source import native_word_page
                            native_word_page(result, page)
                        if options.debug_directory:
                            debug = PipelineDebug(options.debug_directory, result.number)
                            surface = render(page, min(300, dpi))
                            debug.source(surface, options, min(300, dpi))
                            debug.surface(surface, surface)
                            debug.result(surface, result)
                    self.progress(done, len(indices))
                    yield result
            return
        if source.suffix.lower() not in IMAGE_FORMATS:
            raise DocumentError("Unsupported source format.")
        with Image.open(source) as document:
            indices = page_numbers(options.pages, getattr(document, "n_frames", 1))
            for done, index in enumerate(indices, 1):
                check_stop(self.stop)
                document.seek(index)
                image = page_image(document)
                size = (image.width * 72 / dpi, image.height * 72 / dpi)
                yield self._raster_page(image, self._region_options(options, index + 1), index + 1, size, review, layout, tables,
                                        word_layout=word_layout, stamp_preview=stamp_preview)
                self.progress(done, len(indices))

    def analyze_regions(self, source, options, *, review=False, only=None):
        is_pdf = source.suffix.lower() == ".pdf"
        manager = open_pdf(source, options.password) if is_pdf else Image.open(source)
        with manager as document:
            count = document.page_count if is_pdf else getattr(document, "n_frames", 1)
            jobs = _region_jobs(count, options)
            if only is not None:
                jobs = [job for job in jobs if (job[0].number, job[1]) == only]
                if not jobs:
                    raise DocumentError("This region is no longer available.")
            done = 0
            for number, entries in groupby(jobs, key=lambda entry: entry[0].number):
                check_stop(self.stop)
                if is_pdf:
                    page = document[number - 1]
                    if page.rotation:
                        page.remove_rotation()
                    result_source = page
                else:
                    document.seek(number - 1)
                    result_source = page_image(document)
                for layout, index, region in entries:
                    check_stop(self.stop)
                    result = self._analyze_region(result_source, layout, region, options, review,
                                                  prefer_native=only is None and not options.force_ocr)
                    result.region, result.region_index = region, index
                    done += 1
                    self.progress(done, len(jobs))
                    yield result

    def _analyze_region(self, source, layout, region, options, review, *, prefer_native):
        dpi, _ = PRESETS.get(options.preset, (options.dpi, options.psm))
        is_pdf = isinstance(source, pdf.Page)
        source_size = (source.rect.width, source.rect.height) if is_pdf else source.size
        size = source_size if is_pdf else tuple(value * 72 / dpi for value in source_size)
        coords = _scaled_box(region.box, source_size)
        area = pdf.Rect(coords)
        exclusions = [area & pdf.Rect(_scaled_box(item.box, source_size)) for item in layout.regions
                      if item.kind == "ignore"]
        exclusions = [box for box in exclusions if not box.is_empty]
        rotation = layout.rotation if layout.rotation is not None else options.scan_rotation
        if is_pdf and prefer_native and not exclusions and not rotation and region.kind != "image":
            spans = [span for span in _native_spans(source, area) if area.contains(pdf.Rect(span.box))]
            if spans and all(not any(ch == "\ufffd" or unicodedata.category(ch) == "Co" for ch in span.text)
                             for span in spans):
                result = self._native_region(source, area, spans, size, layout.number,
                                             region.kind, options.table_strategy, review)
                if result:
                    if options.debug_directory:
                        debug = PipelineDebug(options.debug_directory, layout.number)
                        surface = render_clip(source, area, min(300, dpi))
                        debug.source(surface, replace(options, crop=region.box), min(300, dpi))
                        debug.surface(surface, surface)
                        debug.result(surface, result)
                    return result
        if is_pdf:
            dpi = _table_dpi(source, dpi, options, region.kind == "table")
            image = render_clip(source, area, dpi)
        else:
            area = pdf.Rect(floor(area.x0), floor(area.y0), ceil(area.x1), ceil(area.y1))
            image = source.crop(tuple(map(int, area)))
        if exclusions:
            draw = ImageDraw.Draw(image)
            for box in exclusions:
                left = floor((box.x0 - area.x0) * image.width / area.width)
                top = floor((box.y0 - area.y0) * image.height / area.height)
                right = ceil((box.x1 - area.x0) * image.width / area.width) - 1
                bottom = ceil((box.y1 - area.y0) * image.height / area.height) - 1
                draw.rectangle((left, top, right, bottom), fill="white")
        if region.kind == "image":
            image = quarter_turn(image, rotation) if rotation else image
            preview = _preview_png(image, REVIEW_EDGE) if review else b""
            result = _page(layout.number, size, [], [], preview,
                           pictures=[((0, 0, *image.size), png(image))], coordinates=image.size)
            result.source_kind = "image"
            if options.debug_directory:
                debug = PipelineDebug(options.debug_directory, layout.number)
                debug.source(image, options, dpi)
                debug.surface(image, image)
                debug.result(image, result)
            return result
        table = region.kind == "table"
        aligned = quarter_turn(image, rotation) if rotation else image
        scoped = replace(options, crop=None, perspective=(), scan_rotation=0 if rotation is not None else None,
                         table_strategy="auto" if table and options.table_strategy == "text" else options.table_strategy)
        result = self._raster_page(aligned, scoped, layout.number, size, review, False, table,
                                   render_dpi=dpi if is_pdf else None)
        if review and rotation:
            result.original_preview = _preview_png(image, REVIEW_EDGE)
        if table and not result.tables:
            result.warnings.add("table_not_detected")
        return result

    @staticmethod
    def _native_region(source, area, spans, size, number, kind, strategy, review):
        def local(box):
            return tuple(value - area[i % 2] for i, value in enumerate(box))

        tables = []
        if kind == "table":
            tables = vector_tables(source, strategy, area)
            if not tables and strategy == "auto":
                tables = vector_tables(source, "text", area)
            tables = [table for table in tables if area.contains(pdf.Rect(table.box))]
            if not tables:
                return None
            for table in tables:
                table.box = local(table.box)
                table.cells = {key: local(box) for key, box in table.cells.items()}
                remember_cells(table)
        image = render_clip(source, area, 300) if review else None
        preview = _preview_png(image, REVIEW_EDGE) if review else b""
        result = _page(number, size, [replace(span, box=local(span.box)) for span in spans],
                       tables, preview, coordinates=(area.width, area.height))
        result.source_kind = "native-region"
        if review:
            result.ocr_source = png(image.convert("L"))
            result.ocr_dpi = 300
        return result

    @staticmethod
    def _region_options(options: Options, page: int) -> Options:
        if options.region_page not in (None, page):
            return replace(options, crop=None, perspective=())
        return options

    def convert(self, source: Path, directory: Path, kind: str, options: Options, export: ExportOptions) -> list[Path]:
        if options.region_mode and (kind not in OFFICE or export.layout):
            raise DocumentError("Selected regions require an editable Word, Excel, CSV or text output.")
        output = Output(directory, source.stat().st_size * 2)
        with output.staging() as stage:
            if kind in OFFICE:
                expected = self._selected_pages(source, options)
                forensic = options.preset == "forensic" or export.forensic
                if forensic and kind == "xlsx":
                    export = replace(export, excel_mode="audit", forensic=True)
                inspection = Inspection(expected, forensic=forensic, requires_tables=kind in {"csv", "xlsx"})
                if kind == "docx" and export.layout:
                    pages = self.layout_pages(source, options)
                else:
                    pages = self.analyze(source, options, tables=kind != "txt", word_layout=kind == "docx",
                                         pictures=kind == "docx" and (export.include_images or export.word_mode != "editable"))
                with_pages = inspection.inspect(pages)
                try:
                    OFFICE[kind](stage / f"{source.stem}.{kind}", with_pages, export)
                finally:
                    with_pages.close()
                    pages.close()
                status = inspection.finish(stage / f"{source.stem}{QUALITY_SUFFIX}" if export.quality_report else None)
            elif kind in {"png", "jpg", "tiff", "pdf", "searchable"}:
                status = self.convert_raster(source, stage, kind, options, export)
            else:
                raise DocumentError("Unsupported output format.")
            return output.publish(stage, self.stop, status)

    @staticmethod
    def _selected_pages(source, options):
        manager = open_pdf(source, options.password) if source.suffix.lower() == ".pdf" else Image.open(source)
        with manager as document:
            count = document.page_count if isinstance(document, pdf.Document) else getattr(document, "n_frames", 1)
            if options.region_mode:
                return [layout.number for layout, _, _ in _region_jobs(count, options)]
            return [index + 1 for index in page_numbers(options.pages, count)]

    def layout_pages(self, source: Path, options: Options):
        for number, image, size, _ in self.images(source, options):
            region = self._region_options(options, number)
            if region.crop or region.perspective:
                image = prepare(image, Options(crop=region.crop, perspective=region.perspective, deskew=False))
            yield Page(number, size, "", [], [], image=_thumbnail(image, 3000), source_kind="facsimile")

    def images(self, source: Path, options: Options):
        if source.suffix.lower() == ".pdf":
            with open_pdf(source, options.password) as document:
                indices = page_numbers(options.pages, document.page_count)
                for done, index in enumerate(indices, 1):
                    check_stop(self.stop)
                    page = document[index]
                    yield index + 1, render(page, options.dpi), tuple(page.rect)[2:], page
                    self.progress(done, len(indices))
        else:
            with Image.open(source) as document:
                indices = page_numbers(options.pages, getattr(document, "n_frames", 1))
                for done, index in enumerate(indices, 1):
                    check_stop(self.stop)
                    document.seek(index)
                    image = page_image(document)
                    yield index + 1, image, (image.width * 72 / options.dpi, image.height * 72 / options.dpi), None
                    self.progress(done, len(indices))

    def convert_raster(self, source: Path, stage: Path, kind: str, options: Options, export: ExportOptions) -> str:
        is_pdf = kind in {"pdf", "searchable"}
        expected = self._selected_pages(source, options)
        processed = []
        issues = Inspection(expected, forensic=options.preset == "forensic")
        with pdf.open() as result:
            for number, image, size, page in self.images(source, options):
                processed.append(number)
                if is_pdf:
                    if kind == "searchable" and page is not None and page.get_text().strip() and not options.force_ocr:
                        result.insert_pdf(page.parent, from_page=page.number, to_page=page.number, links=False, annots=False)
                        target = result[-1]
                        if target.rotation:
                            target.remove_rotation()
                        native = _native_spans(target)
                        words, _, warnings, mixed = self._mixed_regions(
                            target, native, [], None, self._region_options(options, number), options.dpi, False)
                        additions = [word for word in words if word.line and word.line[0] < 0]
                        if additions:
                            self._insert_search_text(target, additions)
                        next(issues.inspect([Page(number, size, "", [], [], source_kind="mixed" if mixed else "native",
                                                  warnings=warnings)]))
                        continue
                    if kind == "searchable":
                        data = self.ocr.searchable(image, options.language, options.dpi)
                        with pdf.open(stream=data, filetype="pdf") as layer:
                            if page is not None and not options.force_ocr:
                                result.insert_pdf(page.parent, from_page=page.number, to_page=page.number, links=False,
                                                  annots=False, widgets=False)
                                target = result[-1]
                                if target.rotation:
                                    target.remove_rotation()
                                for image_ref in {entry[0] for entry in layer[0].get_images()}:
                                    layer[0].delete_image(image_ref)
                            else:
                                target = result.new_page(width=size[0], height=size[1])
                            target.show_pdf_page(target.rect, layer, 0, keep_proportion=False)
                            warnings = {"text_missing"} if not layer[0].get_text().strip() and text_ink(image) >= 3 else set()
                            next(issues.inspect([Page(number, size, "", [], [], source_kind="scan", warnings=warnings)]))
                    else:
                        prepared = self._format_image(image, export)
                        data, width, height = image_pdf(prepared, options.dpi)
                        target = result.new_page(width=width, height=height)
                        target.insert_image(target.rect, stream=data)
                else:
                    path = stage / f"{source.stem}-{number:04d}.{kind}"
                    self._format_image(image, export).save(
                        path,
                        quality=export.image_quality, dpi=(options.dpi, options.dpi))
                    with Image.open(path) as verified:
                        verified.verify()
            if processed != expected:
                raise DocumentError("Image/PDF verification found missing pages.")
            if is_pdf:
                suffix = "-searchable" if kind == "searchable" else ""
                path = stage / f"{source.stem}{suffix}.pdf"
                result.save(path, garbage=4, deflate=True)
                with open_pdf(path) as verified:
                    if verified.page_count != len(expected):
                        raise DocumentError("PDF verification found an unexpected output page count.")
                if kind == "searchable":
                    return issues.finish(stage / f"{source.stem}{suffix}{QUALITY_SUFFIX}" if export.quality_report else None)
        return "success"

    @staticmethod
    def _insert_search_text(page, words):
        font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
        font = pdf.Font(fontfile=str(font_path)) if font_path.is_file() else pdf.Font("notos")
        writer = pdf.TextWriter(page.rect)
        for word in words:
            x0, y0, x1, y1 = word.box
            nominal_width = font.text_length(word.text, fontsize=1)
            if nominal_width > 0:
                size = max(1, min((x1 - x0) / nominal_width, y1 - y0))
                writer.append((x0, y1 - size * .17), word.text, fontsize=size, font=font)
        writer.write_text(page, render_mode=3)

    @staticmethod
    def _format_image(image: Image.Image, options: ExportOptions) -> Image.Image:
        width, height = options.image_width, options.image_height
        if width or height:
            width = width or max(1, round(image.width * height / image.height))
            height = height or max(1, round(image.height * width / image.width))
            if width * height > 60_000_000:
                raise DocumentError("Requested output image dimensions exceed the pixel limit.")
            image = image.resize((width, height), Image.Resampling.LANCZOS)
        return image.convert({"gray": "L", "bw": "1"}.get(options.image_color, "RGB"))

    def export_review(self, pages: list[Page], name: str, directory: Path, kind: str, options: ExportOptions):
        output = Output(directory)
        with output.staging() as stage:
            inspection = Inspection([page.number for page in pages], forensic=options.forensic,
                                    requires_tables=kind in {"csv", "xlsx"})
            basename = f"{Path(name).stem}-reviewed"
            OFFICE[kind](stage / f"{basename}.{kind}", inspection.inspect(pages), options)
            status = inspection.finish(stage / f"{basename}{QUALITY_SUFFIX}" if options.quality_report else None)
            return output.publish(stage, self.stop, status)
