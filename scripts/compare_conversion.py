"""Offline cell-by-cell regression comparison for one worksheet per source table."""
import argparse
from collections import Counter
from datetime import date
from decimal import Decimal
from io import BytesIO
from itertools import zip_longest
import json
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.core.quality import amount_string, column_type
from app.exporters.verification import excel_signature, verify_excel
from scripts.benchmark_quality import distance, normalized


def as_text(value):
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if value is None:
        return ""
    return str(value)


def read_tables(path):
    book = load_workbook(path, read_only=True)
    try:
        return [[[as_text(value) for value in row] for row in sheet.values]
                for sheet in book if sheet.title != "Audit"]
    finally:
        book.close()


def read_reference(path):
    """Reuse a locally checked comparison workbook without a separate JSON file."""
    if path.suffix.lower() != ".xlsx":
        return json.loads(path.read_text(encoding="utf-8-sig"))
    book = load_workbook(path, read_only=True)
    pages = []
    try:
        sheet = book["Đối chiếu"]
        for page, row, column, value in sheet.iter_rows(min_row=2, max_col=4, values_only=True):
            if page == len(pages) + 1:
                pages.append([])
            if page != len(pages) or not pages:
                raise ValueError("Unexpected page order in the comparison sheet.")
            rows = pages[-1]
            if row == len(rows) + 1:
                rows.append([])
            if not rows or row != len(rows) or column != len(rows[-1]) + 1:
                raise ValueError("Unexpected cell order in the comparison sheet.")
            rows[-1].append(as_text(value))
    finally:
        book.close()
    if not pages:
        raise ValueError("Empty comparison sheet.")
    return pages


def canonical(value, kind):
    text = normalized(as_text(value))
    if kind == "amount":
        number = amount_string(text)
        if number is not None:
            return format(Decimal(number.replace(".", "").replace(" ", "").replace(",", ".")).normalize(), "f")
    return text


def shape(table):
    return len(table), max(map(len, table), default=0)


def compare(reference, actual):
    totals = Counter()
    results = {}
    for page, (expected, observed) in enumerate(zip_longest(reference, actual, fillvalue=[]), 1):
        totals["pages"] += bool(expected and observed)
        totals["structure"] += bool(expected and shape(expected) == shape(observed))
        totals["extra_tables"] += not expected
        for r, (row, output) in enumerate(zip_longest(expected, observed, fillvalue=[])):
            for c, (truth, text) in enumerate(zip_longest(row, output, fillvalue="")):
                present = c < len(row) and c < len(output)
                kind = "header" if r == 0 else column_type(expected[0][c]) if expected and c < len(expected[0]) else "text"
                left, right = canonical(truth, kind), canonical(text, kind)
                correct = present and left == right
                results[page, r + 1, c + 1] = (truth, text, correct)
                totals["cells"] += 1
                totals["exact"] += correct
                totals["characters"] += len(left)
                totals["words"] += len(left.split())
                totals["char_errors"] += distance(left, right)
                totals["word_errors"] += distance(left.split(), right.split())
                if kind == "header":
                    category = "headers"
                elif kind in ("identifier", "phone"):
                    category = "identifiers"
                elif kind in ("date", "amount"):
                    category = "numeric"
                else:
                    category = "prose"
                totals[category] += 1
                totals[category + "_exact"] += correct
    return dict(cer=round(100 * totals["char_errors"] / max(1, totals["characters"]), 3),
                wer=round(100 * totals["word_errors"] / max(1, totals["words"]), 3),
                expected_pages=len(reference), **totals), results


def save_comparison(path, reference, before, after, *, evidence=None):
    book = Workbook()
    summary = book.active
    summary.title = "Chỉ số"
    summary.append(["Chỉ số", "Trước", "Sau", "Tổng tham chiếu"])
    cells = book.create_sheet("Đối chiếu")
    cells.append(["Trang", "Hàng", "Cột", "Đọc từ PDF", "Excel trước", "Excel sau", "Trước khớp", "Sau khớp"])
    old, initial = compare(reference, before)
    new, final = compare(reference, after)
    expected, _ = compare(reference, reference)
    for key, label, total in (("cer", "CER (%)", None), ("wer", "WER (%)", None), ("exact", "Ô khớp", "cells"),
                              ("headers_exact", "Tiêu đề khớp", "headers"),
                              ("identifiers_exact", "Mã và điện thoại khớp", "identifiers"),
                              ("numeric_exact", "Ngày và số tiền khớp", "numeric"),
                              ("prose_exact", "Văn bản khớp", "prose"),
                              ("structure", "Bảng đúng kích thước", "expected_pages"),
                              ("pages", "Trang có bảng", "expected_pages")):
        summary.append([label, old.get(key, 0), new.get(key, 0), expected.get(total)])
    layouts = [(summary, (36, 16, 16, 22)), (cells, (10, 10, 10, 48, 48, 48, 15, 15))]
    if evidence:
        review = book.create_sheet("Ô cần đối chiếu")
        review.append(["Trang", "Ô Excel", "Ảnh scan đã căn thẳng", "Đọc từ PDF", "Excel sau"])
        layouts.append((review, (10, 13, 81, 41, 41)))
    count = 0
    for key in sorted(initial.keys() | final.keys()):
        truth, old_text, old_ok = initial.get(key, ("", "", False))
        _, new_text, new_ok = final.get(key, ("", "", False))
        cells.append([*key, truth, old_text, new_text, int(old_ok), int(new_ok)])
        for entry in cells[cells.max_row][3:6]:
            entry.data_type = "s"
            entry.alignment = Alignment(wrap_text=True, vertical="top")
        cells.row_dimensions[cells.max_row].height = 55
        if not new_ok:
            cells.cell(cells.max_row, 6).fill = PatternFill("solid", fgColor="FFF0B3")
            if evidence and key in evidence:
                address, data = evidence[key]
                review.append([key[0], address, None, truth, new_text])
                for cell in review[review.max_row][1:]:
                    if cell.value is not None:
                        cell.data_type = "s"
                        cell.alignment = Alignment(wrap_text=True, vertical="center")
                picture = ExcelImage(BytesIO(data))
                scale = min(1, 535 / picture.width, 235 / picture.height)
                picture.width, picture.height = round(picture.width * scale), round(picture.height * scale)
                review.row_dimensions[review.max_row].height = max(102, picture.height * .75 + 10)
                review.add_image(picture, f"C{review.max_row}")
                count += 1
    for sheet, widths in layouts:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for i, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(i)].width = width
        for entry in sheet[1]:
            entry.font = Font(bold=True, color="FFFFFF")
            entry.fill = PatternFill("solid", fgColor="135A60")
    signature = excel_signature(book)
    with path.open("xb") as stream:
        book.save(stream)
    verify_excel(path, signature, picture_count=count)
    return old, new


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("truth", type=Path, help="Comparison XLSX or UTF-8 JSON array of pages, rows and strings")
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    truth = read_reference(args.truth)
    old, new = save_comparison(args.output, truth, read_tables(args.before), read_tables(args.after))
    print(json.dumps({"before": old, "after": new}, indent=2))


if __name__ == "__main__":
    main()
