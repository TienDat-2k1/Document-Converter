"""PDF toolkit jobs. Redaction publishes a fresh document made of verified pixels."""
from contextlib import ExitStack
from os import environ
from pathlib import Path
from threading import Event

import pymupdf as pdf
from PIL import Image, ImageDraw

from app.core.models import Box, DocumentError, Progress, page_numbers
from app.engines.image import png
from app.engines.pdf import open_pdf, render
from app.services.documents import Output, check_stop


def toolkit(operation: str, sources: list[Path], directory: Path, selection: str, password: str,
            region: Box | None, angle: int, label: str, stop: Event, progress: Progress) -> list[Path]:
    if operation != "merge" and len(sources) != 1:
        raise DocumentError("Select exactly one source PDF.")
    if operation in {"redact", "crop"} and region is None:
        raise DocumentError("Select a region on the preview first.")
    output = Output(directory, sum(source.stat().st_size for source in sources) * 2)
    with ExitStack() as stack:
        stage = stack.enter_context(output.staging())
        documents = [stack.enter_context(open_pdf(path, password)) for path in sources]
        first = documents[0]
        indices = page_numbers(selection, len(first), repeated=operation == "reorder")
        stem = sources[0].stem
        target = stage / f"{stem}-{operation}.pdf"
        expected = {}
        if operation == "split":
            for done, index in enumerate(indices, 1):
                check_stop(stop)
                with pdf.open() as result:
                    result.insert_pdf(first, from_page=index, to_page=index, links=False, annots=False)
                    path = stage / f"{stem}-{index + 1:04d}.pdf"
                    result.save(path, garbage=4, deflate=True)
                    expected[path] = 1
                progress(done, len(indices))
        elif operation == "redact":
            _redact(first, target, set(indices), region, stop, progress)
            expected[target] = len(first)
        else:
            with pdf.open() as result:
                if operation == "merge":
                    for done, document in enumerate(documents, 1):
                        check_stop(stop)
                        result.insert_pdf(document)
                        progress(done, len(documents))
                else:
                    order = indices if operation in {"extract", "reorder"} else list(range(len(first)))
                    chosen = set(indices)
                    if operation == "delete":
                        order = [index for index in order if index not in chosen]
                    if not order:
                        raise DocumentError("The result must have at least one page.")
                    result.insert_pdf(first)
                    result.select(order)
                    font = _export_font(label) if operation == "watermark" else None
                    for done, index in enumerate(order, 1):
                        check_stop(stop)
                        if index in chosen:
                            _alter(result[done - 1], operation, angle, region, label, done, font)
                        progress(done, len(order))
                result.save(target, garbage=4, deflate=True, use_objstms=1, clean=operation == "compress")
                expected[target] = result.page_count
        for path, count in expected.items():
            check_stop(stop)
            with open_pdf(path) as verified:
                if verified.page_count != count:
                    raise DocumentError("The generated PDF failed page count verification.")
        return output.publish(stage, stop)


def _export_font(label: str) -> pdf.Font:
    if not label.strip():
        raise DocumentError("Enter watermark text.")
    fontfile = Path(environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf"
    if fontfile.is_file():
        return pdf.Font(fontfile=str(fontfile))
    if label.isascii():
        return pdf.Font("helv")
    raise DocumentError("The Segoe UI font is required for this watermark text.")


def _alter(page, operation, angle, region, label, index, font):
    if operation == "rotate":
        page.set_rotation((page.rotation + angle) % 360)
    if operation in {"crop", "number", "watermark"}:
        page.remove_rotation()
    if operation == "crop":
        current = page.cropbox
        x0, y0, x1, y1 = region
        page.set_cropbox(pdf.Rect(current.x0 + x0 * current.width, current.y0 + y0 * current.height,
                                 current.x0 + x1 * current.width, current.y0 + y1 * current.height))
    elif operation == "number":
        page.insert_text((page.rect.width / 2, page.rect.height - 18), str(index), fontsize=10)
    elif operation == "watermark":
        measure = font.text_length(label, fontsize=30)
        size = min(30, max(1, (page.rect.width - 24) * 30 / measure))
        writer = pdf.TextWriter(page.rect)
        writer.append(((page.rect.width - font.text_length(label, fontsize=size)) / 2, page.rect.height / 2),
                      label, font=font, fontsize=size)
        writer.write_text(page, color=(.4, .4, .4), opacity=.25)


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
