"""Render reviewed pages as Word, Excel, CSV or plain text."""
import csv
import hashlib
import re
import unicodedata
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from textwrap import wrap

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table as ExcelTable
from PIL import Image

from app.core.models import DocumentError, ExportOptions, Page, Table
from app.core.quality import amount_string, cell_issues, cell_status, field_kind, header_key, parsed_date, safe_merges, usable_header
from app.exporters.verification import excel_signature, valid_excel_table_headers, verify_excel, verify_word, word_signature

PAPER = {"A4": (595.28, 841.89), "A3": (841.89, 1190.55), "Letter": (612, 792)}
TABLE_RULE = Side(style="thin", color="64748B")
TABLE_BORDER = Border(left=TABLE_RULE, right=TABLE_RULE, top=TABLE_RULE, bottom=TABLE_RULE)


def word(path: Path, pages: Iterable[Page], options: ExportOptions) -> None:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name, style.font.size = options.font, Pt(options.font_size)
    style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), options.font)
    style.paragraph_format.alignment = {
        "left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }[options.alignment]
    previous = previous_number = None
    last_table = None
    for page in pages:
        size = PAPER.get(options.paper, page.size)
        if options.paper != "original" and page.size[0] > page.size[1]:
            size = size[::-1]
        width, height = (max(72, min(1584, value)) for value in size)
        margins = min(options.margin, min(width, height) / 144 - .2)
        fidelity = options.word_mode == "fidelity"
        styled = options.word_mode in {"hybrid", "fidelity"}
        positioned = (styled or page.word_edits) and not options.layout and page.region is None and (
            page.tables or page.word_edits or options.word_mode == "hybrid")
        new_layout_page = False
        if previous is None:
            section = doc.sections[0]
        elif page.region is not None and page.number == previous_number:
            section = None
        elif options.page_breaks and (previous != size or positioned):
            section = doc.add_section()
        elif options.page_breaks:
            if options.layout or fidelity:
                new_layout_page = True
            else:
                doc.add_page_break()
            section = doc.sections[-1]
        else:
            section = None
        if section is not None:
            section.orientation = WD_ORIENT.LANDSCAPE if width > height else WD_ORIENT.PORTRAIT
            section.page_width, section.page_height = Pt(width), Pt(height)
            section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Inches(margins)
        previous, previous_number = size, page.number
        if positioned and options.page_breaks:
            from app.exporters.word_layout import positioned_page, source_margins
            if section is not None and options.word_source_margins and options.paper == "original":
                source_margins(section, page)
            positioned_page(doc, page, options, width, height)
            continue
        usable = max(24, width - 144 * margins)
        if options.layout and page.image:
            with Image.open(BytesIO(page.image)) as image:
                ratio = image.width / image.height
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.page_break_before = new_layout_page
            p.add_run().add_picture(BytesIO(page.image), width=Pt(min(usable, (height - 144 * margins - 16) * ratio)))
            continue
        elements = []
        last_y = float("-inf")
        for index, line in enumerate(page.text.split("\n")):
            box = page.text_boxes[index] if index < len(page.text_boxes) else None
            if box:
                last_y = max(last_y, box[1])
            if line.strip():
                runs = page.line_styles[index] if index < len(page.line_styles) else []
                elements.append((last_y, 0, (line, box, runs)))
        elements.extend((table.box[1], 1, table) for table in page.tables if table.rows)
        if options.include_images or page.region is not None and page.region.kind == "image":
            elements.extend((box[1], 2, (box, data)) for box, data in page.pictures)
        if not elements:
            doc.add_paragraph()
        start_page = new_layout_page
        previous_bottom = None
        left_edge = min((box[0] for box in page.text_boxes if box), default=0)
        point_x, point_y = (page.size[i] / max(1, page.coordinate_size[i]) for i in range(2))
        for ordinal, (_, kind, content) in enumerate(sorted(elements, key=lambda element: element[:2])):
            if kind == 0:
                line, box, runs = content
                paragraph = doc.add_paragraph()
                paragraph.paragraph_format.page_break_before = start_page
                start_page = False
                if fidelity and box:
                    paragraph.paragraph_format.space_after = Pt(0)
                    paragraph.paragraph_format.left_indent = Pt(min(usable * .55, max(0, (box[0] - left_edge) * point_x)))
                    paragraph.paragraph_format.line_spacing = Pt(max(12, min(42, (box[3] - box[1]) * point_y + 2)))
                    if previous_bottom is not None:
                        paragraph.paragraph_format.space_before = Pt(min(28, max(0, (box[1] - previous_bottom) * point_y)))
                    previous_bottom = box[3]
                if styled and runs and "".join(entry.text for entry in runs).split() == line.split():
                    for style_hint in runs:
                        run = paragraph.add_run(style_hint.text)
                        run.font.name = _font_name(style_hint.font, options.font)
                        run.font.size = Pt(min(72, max(6, style_hint.size)))
                        run.bold = bool(style_hint.flags & 16)
                        run.italic = bool(style_hint.flags & 2)
                        run.underline = style_hint.underline
                else:
                    run = paragraph.add_run(line)
                    if line.isupper() and 4 <= len(line) <= 100:
                        run.bold = True
            elif kind == 1:
                columns = max(map(len, content.rows))
                if not columns:
                    continue
                table = doc.add_table(rows=len(content.rows), cols=columns, style="Table Grid")
                if start_page:
                    table.cell(0, 0).paragraphs[0].paragraph_format.page_break_before = True
                    start_page = False
                for row_index, row in enumerate(content.rows):
                    for column, value in enumerate(row):
                        table.cell(row_index, column).text = unicodedata.normalize("NFC", value)
                if content.cells:
                    _word_table_widths(table, content, usable)
                from app.exporters.word_layout import xml
                for r, row in enumerate(table.rows):
                    props = row._tr.get_or_add_trPr()
                    props.append(xml("cantSplit"))
                    if r == 0 and options.repeat_header and usable_header(content):
                        props.append(xml("tblHeader"))
                for r0, c0, r1, c1 in safe_merges(content):
                    table.cell(r0, c0).merge(table.cell(r1, c1))
                from app.exporters.verification import verify_word_grid
                verify_word_grid(table,content)
                header = _signature(content)
                if (not options.page_breaks and ordinal == 0 and page.region is None and header and
                        last_table is not None and last_table[0] == page.number-1 and last_table[1] == header and
                        table._tbl.getprevious() is last_table[2]._tbl and len(table.columns) == len(last_table[2].columns)
                        and all(abs(a.width.pt-b.width.pt) < max(2, .04*a.width.pt)
                                for a,b in zip(table.columns,last_table[2].columns))
                        and not any(top == 0 and bottom > 0 for top, _, bottom, _ in content.merges)):
                    combined = last_table[2]
                    for row in table.rows[1:]:
                        combined._tbl.append(row._tr)
                    table._tbl.getparent().remove(table._tbl)
                    table = combined
                last_table = page.number, header, table
            else:
                box, data = content
                paragraph = doc.add_paragraph()
                paragraph.paragraph_format.page_break_before = start_page
                start_page = False
                with Image.open(BytesIO(data)) as picture:
                    fit_width = max(6, height - 144 * margins - 16) * picture.width / picture.height
                paragraph.add_run().add_picture(
                    BytesIO(data), width=Pt(min(usable, fit_width, max(24, (box[2] - box[0]) * point_x))))
    expected = word_signature(doc)
    doc.save(path)
    verify_word(path, expected)


def _font_name(name: str, fallback: str) -> str:
    key = name.casefold().split("+")[-1]
    if key.startswith(("timesnewroman", "times-")):
        return "Times New Roman"
    aliases = {"arial": "Arial", "calibri": "Calibri", "cambria": "Cambria",
               "segoeui": "Segoe UI", "couriernew": "Courier New", "tahoma": "Tahoma"}
    return next((family for prefix, family in aliases.items() if key.startswith(prefix)), fallback)


def _word_table_widths(target, source, usable):
    widths = []
    for column in range(len(target.columns)):
        candidates = [box[2] - box[0] for (r, c), box in source.cells.items() if c == column
                      and not any(r == r0 and c == c0 and c1 > c0 for r0, c0, _, c1 in source.merges)]
        widths.append(min(candidates) if candidates else 1)
    if sum(widths) <= 0:
        return
    target.autofit = False
    target._tbl.tblPr.find(qn("w:tblW")).set(qn("w:type"), "dxa")
    target._tbl.tblPr.find(qn("w:tblW")).set(qn("w:w"), str(round(usable*20)))
    cumulative = 0
    previous_end = 0
    total = sum(widths)
    for column, width in enumerate(widths):
        cumulative += width
        end = round(usable * 20 * cumulative / total)
        size = Pt((end - previous_end)/20)
        previous_end = end
        target.columns[column].width = size
        for cell in target.columns[column].cells:
            cell.width = size


def typed_value(value: str, header: str):
    kind = field_kind(header)
    if kind == "identifier" or not value:
        return value
    if kind == "date":
        return parsed_date(value.strip()) or value
    if kind == "amount":
        number = amount_string(value, header)
        if number:
            digits = number.replace(".", "").replace(" ", "").replace(",", ".")
            if len(digits.lstrip("-").replace(".", "")) <= 15:
                return Decimal(digits)
    return value


def _signature(table: Table) -> tuple[str, ...]:
    return tuple(header_key(text) for text in table.rows[0]) if usable_header(table) else ()


def _groups(pages: Iterable[Page], options: ExportOptions, other_regions=None):
    groups = {}
    previous = None
    unreliable = []
    for page in pages:
        if other_regions is not None and page.region is not None and (page.text.strip() or page.pictures):
            other_regions.append(page)
        if "unreliable_table_grid" in page.warnings:
            unreliable.append(page.number)
        for index, table in enumerate(page.tables, start=1):
            if not table.rows or not any(table.rows):
                continue
            if options.sheet_mode == "group":
                signature = _signature(table)
                key = signature if any(signature) else (page.number, page.region_index, index)
                label = f"Data {len(groups) + 1}"
                if key not in groups and index == 1 and previous and _continues(previous, page, table):
                    key = previous[2]
            elif options.sheet_mode == "page":
                key, label = page.number, f"Page {page.number}"
            else:
                key = (page.number, page.region_index, index)
                label = (f"P{page.number} R{page.region_index} T{index}" if page.region
                         else f"P{page.number} Table {index}")
            groups.setdefault(key, (label, []))[1].append((page, table))
            previous = (page, table, key)
    if not groups and not other_regions:
        if unreliable:
            numbers = ", ".join(map(str, unreliable[:12]))
            raise DocumentError(f"Không thể xác nhận cấu trúc bảng ở trang {numbers}. Chọn đúng vùng bảng hoặc chiều OCR rồi thử lại.")
        raise DocumentError("No table was detected. Choose the table region or try a different table strategy.")
    return groups.values()


def _continues(previous, page: Page, table: Table) -> bool:
    earlier, prior, _ = previous
    if (page.number != earlier.number + 1 or table.box[1] > page.coordinate_size[1] * .24
            or prior.box[3] < earlier.coordinate_size[1] * .76 or len(table.rows[0]) != len(prior.rows[0])):
        return False
    width = len(table.rows[0])
    anchors = [(prior.cells.get((len(prior.rows) - 1, c)), table.cells.get((0, c))) for c in range(width)]
    if not all(first and second and abs(first[0] / earlier.coordinate_size[0]
                                         - second[0] / page.coordinate_size[0]) <= .03 for first, second in anchors):
        return False
    typed_matches = sum(bool(value.strip()) and (field_kind(header) == "identifier" and value.isdigit()
                        or not isinstance(typed_value(value, header), str))
                        for value, header in zip(table.rows[0], prior.rows[0]))
    return typed_matches >= 2


def _table_rows(entries, options):
    first_headers = _signature(entries[0][1])
    first_row = entries[0][1].rows[0]
    for index, (page, table) in enumerate(entries):
        signature = _signature(table)
        consecutive = index > 0 and entries[index - 1][0].number != page.number
        continuation = bool(first_headers and options.sheet_mode == "group" and signature != first_headers)
        skip = int(options.sheet_mode == "group" and options.repeat_header and consecutive
                   and bool(first_headers) and signature == first_headers and not any(r0 == 0 for r0, _, _, _ in table.merges))
        header = first_row if continuation else table.rows[0] if signature else []
        yield page, table, skip, header, bool(signature) and not continuation


def _set_cell(cell, value) -> None:
    if isinstance(value, str) and (len(value) > 32767 or ILLEGAL_CHARACTERS_RE.search(value)):
        raise DocumentError("A cell contains unsupported control characters or exceeds Excel's 32,767 character limit.")
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"
        cell.number_format = "@"
    elif isinstance(value, date):
        cell.number_format = "dd/mm/yyyy"
    elif isinstance(value, Decimal):
        cell.number_format = '#,##0.##'
    cell.alignment = Alignment(vertical="top", wrap_text=True)


def excel(path: Path, pages: Iterable[Page], options: ExportOptions) -> None:
    book = Workbook()
    book.remove(book.active)
    preserve_layout = options.excel_mode != "clean"
    audit = book.create_sheet("Audit") if options.excel_mode == "audit" else None
    if audit is not None:
        audit.append(("Sheet", "Cell", "PDF page", "Source row", "Source column", "Coordinate space",
                      "x0", "y0", "x1", "y1", "Original recognition", "Current value", "Status", "Warnings"))
        audit.freeze_panes = "C2"
    other_regions = []
    for label, entries in _groups(pages, options, other_regions):
        sheet = book.create_sheet(label)
        row_offset = 0
        widths: dict[int, int] = {}
        merges = []
        first_headers = _signature(entries[0][1])
        full_width = max(len(row) for _, table in entries for row in table.rows)
        if full_width + int(options.source_page) > 16384:
            raise DocumentError("Table exceeds the Excel column limit.")
        for page, table, skip, header, has_header in _table_rows(entries, options):
            number = page.number
            table_width = max(map(len, table.rows))
            if audit is not None:
                _audit_table(audit, sheet, page, table, row_offset, skip, options.forensic)
            for r, row in enumerate(table.rows[skip:], start=skip):
                target_row = row_offset + r - skip + 1
                if target_row > 1_048_576:
                    raise DocumentError("Table exceeds the Excel row limit.")
                for c, value in enumerate(row):
                    cell = sheet.cell(target_row, c + 1)
                    issues = cell_issues(table, r, c)
                    ambiguous = (r, c) not in table.verified and bool(
                        issues & {"ocr_alternative_disagrees", "unreadable_cell", "amount_format", "date_format"})
                    convert = not ambiguous and (r or not has_header) and c < len(header)
                    _set_cell(cell, typed_value(value, header[c]) if convert else value)
                    widths[c + 1] = max(widths.get(c + 1, 0), *(len(line) for line in str(value).split("\n")))
                    if issues and (r, c) not in table.verified:
                        cell.fill = PatternFill("solid", fgColor="FDE68A")
                    if r == 0 and has_header:
                        cell.font = Font(bold=True, color="0F766E")
                if preserve_layout:
                    for column in range(1, table_width + 1):
                        sheet.cell(target_row, column).border = TABLE_BORDER
                if options.source_page:
                    source = sheet.cell(target_row, full_width + 1)
                    _set_cell(source, "PDF page" if r == 0 and has_header else number)
                    if preserve_layout:
                        source.border = TABLE_BORDER
                    widths[full_width + 1] = 12
            if preserve_layout:
                merges.extend((row_offset + r0 - skip + 1, c0 + 1, row_offset + r1 - skip + 1, c1 + 1)
                              for r0, c0, r1, c1 in safe_merges(table) if r0 >= skip)
            row_offset += len(table.rows) - skip
        for r0, c0, r1, c1 in merges:
            sheet.merge_cells(start_row=r0, start_column=c0, end_row=r1, end_column=c1)
        column_widths = {column: min(60, max(12, width + 3)) for column, width in widths.items()}
        for column, width in column_widths.items():
            sheet.column_dimensions[get_column_letter(column)].width = width
        merged_widths = {
            (r0, c0): sum(column_widths.get(c, 13) for c in range(c0, c1 + 1))
            for r0, c0, _, c1 in merges
        }
        for row in sheet.iter_rows():
            height = 1
            for cell in row:
                if isinstance(cell.value, str):
                    width = merged_widths.get((cell.row, cell.column), column_widths.get(cell.column, 13))
                    lines = sum(max(1, len(wrap(line, width=width - 3, break_on_hyphens=False)))
                                for line in cell.value.split("\n"))
                    height = max(height, lines)
            if height > 1:
                sheet.row_dimensions[row[0].row].height = min(255, 15 * height)
        if first_headers:
            sheet.freeze_panes = "A2"
        header_values = [cell.value for cell in sheet[1]]
        uniform = options.sheet_mode == "group" or all(_signature(table) == first_headers for _, table in entries)
        if first_headers and not merges and uniform:
            if options.excel_table and sheet.max_row > 1 and valid_excel_table_headers(header_values):
                sheet.add_table(ExcelTable(displayName=f"Table{len(book.worksheets)}", ref=sheet.dimensions))
            else:
                sheet.auto_filter.ref = sheet.dimensions
    picture_count = 0
    for page in other_regions:
        sheet = book.create_sheet(f"P{page.number} R{page.region_index} {'Image' if page.pictures else 'Text'}")
        if page.pictures:
            for _, data in page.pictures:
                picture = ExcelImage(BytesIO(data))
                ratio = min(1, 1100 / max(picture.width, picture.height))
                picture.width *= ratio
                picture.height *= ratio
                sheet.add_image(picture, "A1")
                picture_count += 1
        else:
            sheet.column_dimensions["A"].width = 95
            for line in page.text.splitlines():
                if line.strip():
                    cell = sheet.cell(sheet.max_row + 1 if sheet["A1"].value is not None else 1, 1)
                    _set_cell(cell, line)
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
                    cell.parent.row_dimensions[cell.row].height = min(255, 15 * max(1, len(wrap(line, 90))))
    if audit is not None:
        audit.auto_filter.ref = audit.dimensions
        for col in ("F", "K", "L", "M", "N"):
            audit.column_dimensions[col].width = 30
        book.move_sheet(audit, offset=len(book.worksheets) - 1)
    expected = excel_signature(book)
    book.save(path)
    verify_excel(path, expected, picture_count=picture_count)


def _audit_table(sheet, target, page, table, offset, skip, forensic):
    for r, row in enumerate(table.rows):
        for c, value in enumerate(row):
            if sheet.max_row >= 1_048_576:
                raise DocumentError("Audit rows exceed the Excel worksheet limit.")
            key = r, c
            origin = table.origins.get(key)
            box = origin.box if origin else table.cells.get(key)
            coordinate_space = "PDF points" if page.source_kind in {"native", "mixed"} else "OCR preview pixels"
            address = f"{get_column_letter(c + 1)}{offset + r - skip + 1}" if r >= skip else ""
            issues = cell_issues(table, r, c)
            if r < skip:
                issues.add("repeated_header")
            values = (target.title, address, page.number, r + 1, c + 1, coordinate_space,
                      *(list(box) if box else [None] * 4), origin.text if origin else "",
                      value, cell_status(table, r, c, forensic=forensic), ", ".join(sorted(issues)))
            row_index = sheet.max_row + 1
            for index, item in enumerate(values, 1):
                _set_cell(sheet.cell(row_index, index), item)


def csv_safe(value: str) -> str:
    start = next((i for i, char in enumerate(value) if not char.isspace()
                  and unicodedata.category(char) not in {"Cc", "Cf"}), len(value))
    text = value[start:]
    if value.startswith(("\t", "\r")) or text.startswith(("=", "+", "@")) or (text.startswith("-") and not re.fullmatch(r"-\d[\d., ]*", text)):
        return "'" + value
    return value


def tabular_csv(path: Path, pages: Iterable[Page], options: ExportOptions) -> None:
    expected = hashlib.sha256()
    with path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        for _, entries in _groups(pages, options):
            width = max(len(row) for _, table in entries for row in table.rows)
            for page, table, skip, _, has_header in _table_rows(entries, options):
                for r, row in enumerate(table.rows[skip:], start=skip):
                    values = [csv_safe(value) for value in row]
                    if options.source_page:
                        values.extend([""] * (width - len(values)))
                        values.append("PDF page" if r == 0 and has_header else str(page.number))
                    writer.writerow(values)
                    expected.update(repr(values).encode("utf-8") + b"\n")
    actual = hashlib.sha256()
    with path.open(encoding="utf-8-sig", newline="") as exported:
        for row in csv.reader(exported, strict=True):
            actual.update(repr(row).encode("utf-8") + b"\n")
    if expected.digest() != actual.digest():
        raise DocumentError("CSV verification found changed field data.")


def plain_text(path: Path, pages: Iterable[Page], options: ExportOptions) -> None:
    expected = hashlib.sha256()
    with path.open("w", encoding="utf-8", newline="\n") as output:
        def write(data):
            expected.update(data.encode("utf-8"))
            output.write(data)
        for index, page in enumerate(pages):
            if index:
                write("\n\f\n")
            write(page.text)
            for table in page.tables:
                write("\n" + "\n".join("\t".join(row) for row in table.rows))
    with path.open("rb") as exported:
        if hashlib.file_digest(exported, "sha256").digest() != expected.digest():
            raise DocumentError("TXT verification found changed text.")
