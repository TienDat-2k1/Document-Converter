"""Native edits applied to an in-memory document before a fresh save."""
from os import environ
from pathlib import Path

import pymupdf as pdf

from app.core.models import DocumentError
from app.services.pdf_plan import META_FIELDS


def export_font(text):
    if not text.strip():
        raise DocumentError("Enter text to place on the page.")
    font = Path(environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf"
    if font.is_file():
        return pdf.Font(fontfile=str(font))
    if text.isascii():
        return pdf.Font("helv")
    raise DocumentError("The Segoe UI font is required for this text.")


def stamp(page, text, font, size, position, watermark=False):
    width, height = page.rect.width, page.rect.height
    margin = min(18, width * .05, height * .05)
    size = min(size, (width - 2 * margin) / max(.01, font.text_length(text, fontsize=1)),
               (height - 2 * margin) / (font.ascender - font.descender))
    vertical, horizontal = position.split("-")
    length = font.text_length(text, fontsize=size)
    x = {"left": margin, "center": (width - length) / 2, "right": width - margin - length}[horizontal]
    y = {"top": margin + size * font.ascender, "middle": height / 2,
         "bottom": height - margin + size * font.descender}[vertical]
    writer = pdf.TextWriter(page.rect)
    writer.append((x, y), text, font=font, fontsize=size)
    writer.write_text(page, color=(.35,) * 3 if watermark else (0,) * 3, opacity=.25 if watermark else 1)


def resize_page(document, index, settings):
    if settings.paper == "custom":
        width, height = settings.width, settings.height
    else:
        width, height = pdf.paper_size(settings.paper)
    if not (1 <= width <= 14400 and 1 <= height <= 14400):
        raise DocumentError("Page dimensions must be between 1 and 14400 points.")
    # Preserve the page object (and incoming destinations). Fit vector content into its new media box.
    page = document[index]
    rotation = page.rotation
    view_matrix = page.rotation_matrix
    visible = page.rect
    factor = min(width / visible.width, height / visible.height)
    fit = pdf.Matrix(factor, 0, 0, factor, (width-visible.width*factor)/2, (height-visible.height*factor)/2)
    links = page.get_links()
    fields = [(widget.xref, widget.rect * view_matrix * fit) for widget in page.widgets() or ()]
    with pdf.open() as single:
        single.insert_pdf(document, from_page=index, to_page=index)
        single.bake(annots=True, widgets=False)
        single[0].set_rotation(0)
        for link in links:
            page.delete_link(link)
        for annot in list(page.annots() or ()):
            page.delete_annot(annot)
        page.set_rotation(0)
        page.set_mediabox(pdf.Rect(0, 0, width, height))
        empty = document.get_new_xref()
        document.update_object(empty, "<<>>")
        document.update_stream(empty, b"")
        page.set_contents(empty)
        page.show_pdf_page(page.rect, single, 0, rotate=-rotation)
        for link in links:
            link["from"] = link["from"] * fit
            if link["kind"] == pdf.LINK_GOTO and link.get("page") == index and isinstance(link.get("to"), pdf.Point):
                link["to"] = link["to"] * fit
            page.insert_link(link)
        for xref, rect in fields:
            field = page.load_widget(xref)
            field.rect = rect
            field.update()


def draw_overlay(drawing, operation, label, font, settings, number, total):
    if operation == "image_mark":
        if not settings.image or not settings.image.is_file():
            raise DocumentError("Choose a watermark image.")
        w, h = drawing.rect.width, drawing.rect.height
        drawing.insert_image(pdf.Rect(.25*w, .35*h, .75*w, .65*h), filename=str(settings.image))
        return
    position = settings.position
    if operation == "number":
        label = settings.pattern.replace("{n}", str(number)).replace("{total}", str(total))
    elif operation == "watermark":
        position = "middle-center"
    else:
        position = ("top" if operation == "header" else "bottom") + "-" + position.split("-")[-1]
    stamp(drawing, label, font, settings.size, position, operation == "watermark")


def apply_stamps(doc, operation, indices, label, settings, stop, progress):
    from app.services.documents import check_stop
    if operation == "number" and ("{n}" not in settings.pattern or settings.size < 1):
        raise DocumentError("Include {n} in the numbering format and choose a positive font size.")
    font = None
    if operation in {"watermark", "header", "footer", "number"}:
        font = export_font(settings.pattern if operation == "number" else label)
    overlays = {}
    placements = []
    with pdf.open() as overlay:
        # MuPDF's graft map assumes the source xref table has a fixed size.
        for n, index in enumerate(indices):
            check_stop(stop)
            rect = doc[index].rect
            key = (rect.width, rect.height, n if operation == "number" else None)
            if key not in overlays:
                drawing = overlay.new_page(width=rect.width, height=rect.height)
                draw_overlay(drawing, operation, label, font, settings, settings.start + n, len(doc))
                overlays[key] = drawing.number
            placements.append(overlays[key])
            progress(n+1, 2*len(indices))
        for n, (index, overlay_index) in enumerate(zip(indices, placements)):
            check_stop(stop)
            page = doc[index]
            rotation = page.rotation
            page.set_rotation(0)
            page.show_pdf_page(page.rect, overlay, overlay_index, rotate=rotation)
            page.set_rotation(rotation)
            progress(len(indices)+n+1, 2*len(indices))


def alter_pages(doc, operation, indices, region, angle, label, settings, stop, progress):
    from app.services.documents import check_stop
    if operation not in {"rotate", "resize", "crop"}:
        apply_stamps(doc, operation, indices, label, settings, stop, progress)
        return
    if operation == "rotate" and angle not in (90, 180, 270):
        raise DocumentError("Choose 90, 180 or 270 degrees.")
    for n, index in enumerate(indices):
        check_stop(stop)
        page = doc[index]
        if operation == "rotate":
            page.set_rotation((page.rotation + angle) % 360)
        elif operation == "resize":
            resize_page(doc, index, settings)
        elif operation == "crop":
            r = page.rect
            x0, y0, x1, y1 = region
            box = pdf.Rect(r.width*x0, r.height*y0, r.width*x1, r.height*y1) * page.derotation_matrix
            origin = page.cropbox.tl
            page.set_cropbox(box + (origin.x, origin.y, origin.x, origin.y))
        progress(n + 1, len(indices))


def set_security(settings):
    if not settings.user_password or not settings.owner_password or settings.user_password == settings.owner_password:
        raise DocumentError("Enter different open and owner passwords.")
    if max(len(s.encode("utf-8")) for s in (settings.user_password, settings.owner_password)) > 40:
        raise DocumentError("Use passwords of at most 40 UTF-8 bytes.")
    permissions = pdf.PDF_PERM_ACCESSIBILITY
    if settings.printing:
        permissions |= pdf.PDF_PERM_PRINT | pdf.PDF_PERM_PRINT_HQ
    if settings.copying:
        permissions |= pdf.PDF_PERM_COPY
    if settings.modifying:
        permissions |= pdf.PDF_PERM_MODIFY | pdf.PDF_PERM_ANNOTATE | pdf.PDF_PERM_FORM | pdf.PDF_PERM_ASSEMBLE
    return dict(encryption=pdf.PDF_ENCRYPT_AES_256, user_pw=settings.user_password,
                owner_pw=settings.owner_password, permissions=permissions)


def clear_metadata(doc, fields):
    if not fields or set(fields) - set(META_FIELDS):
        raise DocumentError("Select metadata fields to remove.")
    metadata = doc.metadata
    for name in fields:
        if name == "XMP":
            doc.del_xml_metadata()
        else:
            metadata[name] = ""
    doc.set_metadata(metadata)
