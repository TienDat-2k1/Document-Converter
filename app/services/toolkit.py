"""Verified, cancellable PDF exports. Only the publisher writes final filenames."""
from pathlib import Path
from threading import Event

import pymupdf as pdf
from PIL import Image, ImageDraw

from app.core.models import Box, DocumentError, Progress
from app.engines.image import png
from app.engines.pdf import open_pdf, render
from app.engines.pdf_edits import alter_pages, clear_metadata, set_security
from app.engines.pdf_inspection import write_utility
from app.services.documents import Output, check_stop
from app.services.pdf_plan import OPERATIONS, ToolkitOptions, page_groups, page_order


def validate_sources(operation, sources, settings):
    if operation not in OPERATIONS:
        raise DocumentError("Unknown PDF operation.")
    if not sources:
        raise DocumentError("Add a source file.")
    if operation == "compare" and len(sources) != 2:
        raise DocumentError("Choose two PDFs to compare.")
    if operation not in {"merge", "compare", "organize"} and len(sources) != 1:
        raise DocumentError("Select exactly one source PDF.")
    if operation == "organize" and any(p.source and p.source not in sources for p in settings.order):
        raise DocumentError("Missing organizer source.")


def toolkit(operation: str, sources: list[Path], directory: Path, selection: str, password: str,
            region: Box | None, angle: int, label: str, stop: Event, progress: Progress,
            *, settings: ToolkitOptions | None = None) -> list[Path]:
    settings = settings or ToolkitOptions(size=30 if operation == "watermark" else 10)
    validate_sources(operation, sources, settings)
    check_stop(stop)
    if operation in {"redact", "crop"} and (not region or not
            (0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1)):
        raise DocumentError("Select a region on the preview first.")
    output = Output(directory, sum(p.stat().st_size for p in sources) * 2)
    with output.staging() as stage:
        if operation in {"info", "compare", "text", "images"}:
            write_utility(operation, sources, stage, password, selection, settings, stop, progress)
        else:
            _write_pdf(operation, sources, stage, selection, password, region, angle, label, settings, stop, progress)
        return output.publish(stage, stop)


def _write_pdf(op, sources, stage, selection, password, region, angle, label, settings, stop, progress):
    stem = sources[0].stem
    target = stage / f"{stem}-{op}.pdf"
    expected = {}
    with open_pdf(sources[0], password) as first:
        groups = page_groups(op, selection, len(first), settings)
        indices = groups[0]
        save = dict(garbage=3, deflate=True, use_objstms=1)
        if op == "split":
            bookmarks = first.get_toc()
            for done, group in enumerate(groups, 1):
                check_stop(stop)
                name = f"{stem}-{group[0]+1:04d}" if settings.split == "pages" else f"{stem}-part-{done:04d}"
                path = stage / (name + ".pdf")
                with pdf.open() as result:
                    # Copy a contiguous span in one call to retain its internal links.
                    if group[-1] - group[0] + 1 == len(group) and group == sorted(group):
                        result.insert_pdf(first, from_page=group[0], to_page=group[-1])
                        toc = []
                        for level, title, number in bookmarks:
                            if group[0] < number <= group[-1] + 1:
                                toc.append([min(level, toc[-1][0]+1 if toc else 1), title, number-group[0]])
                        if toc:
                            result.set_toc(toc)
                        result.set_metadata(first.metadata)
                        result.save(path, **save)
                    else:
                        with open_pdf(sources[0], password) as subset:
                            subset.select(group)
                            subset.save(path, **save)
                expected[path] = len(group)
                progress(done, len(groups))
        elif op == "redact":
            _redact(first, target, set(indices), region, stop, progress)
            expected[target] = len(first)
        else:
            if op in {"merge", "organize", "extract", "reorder", "reverse", "delete"}:
                _assemble(first, sources, password, op, groups, settings, stop, progress)
            elif op == "protect":
                save["use_objstms"] = 0
                save.update(set_security(settings))
            elif op == "unlock":
                if first.xref_get_key(-1, "Encrypt")[0] == "null" or not password or not first.authenticate(password):
                    raise DocumentError("Supply a valid password for an encrypted PDF.")
            elif op == "metadata":
                clear_metadata(first, settings.metadata)
            elif op == "compress":
                presets = {"high": None, "balanced": (225, 150, 80), "small": (144, 96, 55)}
                if settings.quality not in presets:
                    raise DocumentError("Unknown compression profile.")
                if preset := presets[settings.quality]:
                    first.rewrite_images(*preset, bitonal=False)
                save["garbage"] = 4
            elif op in {"blanks", "duplicates"}:
                raise DocumentError("Review the proposed pages before deletion.")
            else:
                alter_pages(first, op, indices, region, angle, label, settings, stop, progress)
            check_stop(stop)
            first.save(target, **save)
            if (op == "compress" and target.stat().st_size >= sources[0].stat().st_size and
                    first.xref_get_key(-1, "Encrypt")[0] == "null" and not first.is_repaired):
                # An already optimized file can grow after re-encoding. Keep its original bytes.
                with sources[0].open("rb") as original, target.open("wb") as result:
                    while chunk := original.read(1024 * 1024):
                        check_stop(stop)
                        result.write(chunk)
            expected[target] = len(first)
    for path, count in expected.items():
        check_stop(stop)
        with open_pdf(path, settings.user_password if op == "protect" else "") as verified:
            if verified.page_count != count or (op == "protect" and not verified.needs_pass):
                raise DocumentError("The generated PDF failed verification.")
            if op == "protect":
                mask = pdf.PDF_PERM_COPY | pdf.PDF_PERM_MODIFY | pdf.PDF_PERM_PRINT
                if (verified.permissions & mask) != (save["permissions"] & mask):
                    raise DocumentError("The generated PDF failed permission verification.")
    progress(len(expected), len(expected))


def _assemble(doc, sources, password, op, groups, settings, stop, progress):
    offsets, counts = {sources[0]: 0}, {sources[0]: len(doc)}
    toc = doc.get_toc(False)
    # For a merge each occurrence is appended, even when callers repeat a file.
    for n, path in enumerate(sources[1:], 1):
        if op == "organize" and path in offsets:
            continue
        check_stop(stop)
        with open_pdf(path, password) as extra:
            offset = len(doc)
            offsets[path], counts[path] = offset, len(extra)
            doc.insert_pdf(extra)
            for level, title, number, dest in extra.get_toc(False):
                if dest.get("kind") == pdf.LINK_GOTO and number > 0:
                    number += offset
                    dest["page"] = number - 1
                toc.append([level, title, number, dest])
        progress(n, len(sources))
    if len(sources) > 1 and toc:
        doc.set_toc(toc)
    if op == "merge":
        return
    order = page_order(op, sources, counts, groups, settings)
    used, pages = set(), []
    for n, ref in enumerate(order, 1):
        check_stop(stop)
        if ref.source is None:
            index = len(doc)
            doc.new_page(width=595, height=842)
        else:
            index = offsets[ref.source] + ref.index
            if index in used:
                doc.fullcopy_page(index)
                index = len(doc) - 1
        used.add(index)
        pages.append(index)
        progress(n, len(order))
    if pages != list(range(len(doc))):
        doc.select(pages)
    for i, ref in enumerate(order):
        if ref.rotation:
            page = doc[i]
            page.set_rotation((page.rotation + ref.rotation) % 360)

def _redaction_box(region: Box, width: int, height: int):
    from math import ceil, floor
    x0, y0, x1, y1 = region
    return (floor(x0 * width), floor(y0 * height), min(width, ceil(x1 * width)), min(height, ceil(y1 * height)))


def _redact(document, target, chosen, region, stop, progress):
    with pdf.open() as result:
        for index, original in enumerate(document):
            check_stop(stop)
            image = render(original, 200)
            if index in chosen:
                x0, y0, x1, y1 = _redaction_box(region, *image.size)
                ImageDraw.Draw(image).rectangle((x0, y0, x1 - 1, y1 - 1), fill=(0, 0, 0))
            page = result.new_page(width=original.rect.width, height=original.rect.height)
            page.insert_image(page.rect, stream=png(image), keep_proportion=False)
            progress(index + 1, len(document))
        result.save(target, garbage=4, deflate=True, use_objstms=1)
    with pdf.open(target) as verified:
        for index, page in enumerate(verified):
            check_stop(stop)
            images = page.get_images()
            if page.get_text().strip() or len(images) != 1 or page.get_links() or list(page.annots() or ()):
                raise DocumentError("Redaction verification failed. No output was published.")
            if index in chosen:
                pix = pdf.Pixmap(verified, images[0][0])
                image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples_mv)
                if image.crop(_redaction_box(region, *image.size)).getbbox():
                    raise DocumentError("Redaction verification failed. The image region contains non-black pixels.")
