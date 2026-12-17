"""Offline inspection, bounded visual comparisons and extraction."""
import hashlib
import json

import pymupdf as pdf

from app.core.models import DocumentError
from app.engines.pdf import open_pdf, pdf_access
from app.services.documents import check_stop


def inspect_source(path, password="", *, allow_locked=False):
    with pdf_access, pdf.open(path) as doc:
        if not doc.is_pdf:
            raise DocumentError("The source is not a PDF with pages.")
        encrypted = doc.xref_get_key(-1, "Encrypt")[0] != "null"
        info = dict(file=path.name, bytes=path.stat().st_size, encrypted=encrypted)
        if doc.needs_pass and not doc.authenticate(password):
            if allow_locked and not password:
                return dict(info, locked=True, pages=doc.page_count or None)
            raise DocumentError("Enter the correct PDF password.")
        if not doc.page_count:
            raise DocumentError("The source is not a PDF with pages.")
        info["pages"] = len(doc)
        signature = doc.get_sigflags() > 0 or doc.xref_get_key(doc.pdf_catalog(), "Perms")[0] != "null"
        if not signature and doc.is_form_pdf:
            signature = any(widget.field_type == pdf.PDF_WIDGET_TYPE_SIGNATURE
                            for page in doc for widget in (page.widgets() or ()))
        return dict(info, signed=signature, metadata=doc.metadata,
                    xmp=bool(doc.get_xml_metadata()), permissions=doc.permissions)


def appearance(page):
    scale = min(2, 1000 / max(page.rect.width, page.rect.height))
    return page.get_pixmap(matrix=pdf.Matrix(scale, scale), colorspace=pdf.csRGB, alpha=False)


def fingerprint(page):
    pix = appearance(page)
    return (tuple(page.rect), pix.width, pix.height, hashlib.sha256(pix.samples_mv).digest())


def candidates(path, password, operation, stop, progress):
    found, seen = [], {}
    with open_pdf(path, password) as doc:
        for index, page in enumerate(doc):
            check_stop(stop)
            if operation == "blanks":
                if not page.get_text().strip():
                    fraction, most_used = appearance(page).color_topusage()
                    if fraction >= .9999 and min(most_used) >= 250:
                        found.append((index + 1, None))
            else:
                key = fingerprint(page)
                if key in seen:
                    found.append((index + 1, seen[key]))
                else:
                    seen[key] = index + 1
            progress(index + 1, len(doc))
    return found


def compare_documents(first, second, mode, stop, progress):
    if mode not in {"text", "visual"}:
        raise DocumentError("Unknown comparison mode.")
    differences, no_text = [], []
    total = max(len(first), len(second))
    for index in range(total):
        check_stop(stop)
        if index >= min(len(first), len(second)):
            differences.append(dict(page=index + 1, change="added" if index >= len(first) else "removed"))
        else:
            left, right = first[index], second[index]
            if mode == "text":
                a, b = (page.get_text(sort=True).strip() for page in (left, right))
                if not a and not b:
                    no_text.append(index + 1)
            else:
                a, b = fingerprint(left), fingerprint(right)
            if a != b:
                differences.append(dict(page=index + 1, change="changed"))
        progress(index + 1, total)
    return dict(mode=mode, pages=[len(first), len(second)], differences=differences, no_extractable_text=no_text)


def write_utility(op, sources, directory, password, expression, settings, stop, progress):
    from app.services.pdf_plan import selected_pages
    stem = sources[0].stem
    if op == "info":
        data = inspect_source(sources[0], password, allow_locked=True)
        if not data.get("locked"):
            with open_pdf(sources[0], password) as doc:
                sizes = {}
                for i, page in enumerate(doc):
                    check_stop(stop)
                    size = f"{page.rect.width:g} × {page.rect.height:g} pt"
                    sizes[size] = sizes.get(size, 0) + 1
                    progress(i + 1, len(doc))
                data.update(page_sizes=sizes, xmp_metadata=doc.get_xml_metadata())
    else:
        with open_pdf(sources[0], password) as first:
            if op == "compare":
                with open_pdf(sources[1], password) as second:
                    data = compare_documents(first, second, settings.compare, stop, progress)
            else:
                pages = selected_pages(expression, len(first))
                if op == "text":
                    with (directory / f"{stem}-text.txt").open("w", encoding="utf-8") as output:
                        for n, i in enumerate(pages, 1):
                            check_stop(stop)
                            if n > 1:
                                output.write("\n\f\n")
                            output.write(first[i].get_text(sort=True))
                            progress(n, len(pages))
                else:
                    count = 0
                    for n, i in enumerate(pages, 1):
                        check_stop(stop)
                        for block in first[i].get_text("dict", flags=pdf.TEXT_PRESERVE_IMAGES)["blocks"]:
                            if block["type"] != 1:
                                continue
                            count += 1
                            name = directory / f"{stem}-p{i+1}-{count}.{block['ext']}"
                            name.write_bytes(block["image"])
                            if block.get("mask"):
                                name.with_suffix(".mask.png").write_bytes(block["mask"])
                        progress(n, len(pages))
                    if not count:
                        raise DocumentError("No embedded images found on the selected pages.")
                return
    (directory / f"{stem}-{op}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
