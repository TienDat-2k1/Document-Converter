"""Read Word typography and cell text inside the existing PDF table geometry."""
from collections import Counter
from dataclasses import replace
from unicodedata import normalize

import pymupdf as pdf

from app.core.models import TextRun, center_in
from app.engines.table import span_lines


def split_columns(words, width):
    """Separate opposite sides of a wide gutter on an OCR baseline."""
    result = []
    for line in span_lines(words):
        previous = None
        column = 0
        for word in sorted(line, key=lambda item: item.box[0]):
            if previous and previous.box[2] < width * .52 and word.box[0] > width * .48:
                gap = word.box[0] - previous.box[2]
                if gap > max(width * .09, 3 * (word.box[3] - word.box[1])):
                    column += 1
            result.append(replace(word, line=(*word.line, column)))
            previous = word
    return result


def native_word_page(result, page):
    textpage = page.get_textpage(flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)
    source = textpage.extractDICT()
    lines = [line for block in source["blocks"] if block["type"] == 0 for line in block["lines"]]
    fills = [(d["rect"], d["fill"]) for d in page.get_drawings() if d.get("fill") and len(d["fill"]) == 3]
    for table in result.tables:
        for (r, c), box in table.cells.items():
            rect = pdf.Rect(box)
            clipped = page.get_text("dict", clip=rect, flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)
            spans = [s for b in clipped["blocks"] if b["type"] == 0 for l in b["lines"] for s in l["spans"] if s["text"].strip()]
            if spans:
                value = normalize("NFC", page.get_textbox(rect, textpage=textpage).strip())
                if value:
                    table.rows[r][c] = value
                span = max(spans, key=lambda s: len(s["text"]))
                left = min(s["bbox"][0] for s in spans) - rect.x0
                right = rect.x1 - max(s["bbox"][2] for s in spans)
                align = 1 if abs(left-right) < max(1.5, rect.width*.06) else 2 if right+2 < left else 0
                table.word_styles[r,c] = (span["font"], span["size"], span["flags"], align)
            for area, color in fills:
                if rect.get_area() and (area & rect).get_area() >= .9 * rect.get_area():
                    table.word_fills[r,c] = "".join(f"{round(ch*255):02X}" for ch in color)
                    break
    if result.source_kind != "native":
        return
    # Keep independent PDF text lines, including agency and signature blocks.
    # Respect crop restrictions already applied by the analysis service.
    words = result.spans
    allowed = [s.box for s in words]
    prose = []
    for line in lines:
        box = line["bbox"]
        if any(center_in(box, t.box) for t in result.tables):
            continue
        inside = [b for b in allowed if center_in(b, box)]
        if not inside or not all(any(center_in(b, area) for area in result.text_boxes if area) for b in inside):
            continue
        runs = []
        for s in line["spans"]:
            rect = pdf.Rect(s["bbox"])
            underline = bool(s.get("char_flags", 0) & 2) or any(
                area.height <= 1.6 and abs(area.y0-rect.y1) < 2
                and min(area.x1,rect.x1)-max(area.x0,rect.x0) > .8*rect.width
                for area, _ in fills)
            runs.append(TextRun(normalize("NFC", s["text"]).replace("\xa0", " "), s["font"],
                                s["size"], s["flags"], underline))
        prose.append((tuple(box), runs))
    # Only substitute when native lines cover precisely the selected words.
    import re
    def letters(text):
        return Counter(re.sub(r"\s+", "", normalize("NFC", text)))
    if letters(result.text) != letters("".join(run.text for _, runs in prose for run in runs)):
        return
    from app.engines.layout import reading_lines
    from app.core.models import Span
    ordered = reading_lines([[Span("", box, line=(i,))] for i,(box, _) in enumerate(prose)], page.rect.width)
    prose = [prose[group[0].line[0]] for group in ordered]
    result.text_boxes = [box for box, _ in prose]
    result.line_styles = [runs for _, runs in prose]
    result.text = "\n".join("".join(run.text for run in runs).strip() for _, runs in prose)

