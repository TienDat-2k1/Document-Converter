"""Regression tests for data preservation, provenance and the publication gate."""
from hashlib import sha256
from io import BytesIO
import json
from datetime import datetime
from pathlib import Path
from threading import Event

import cv2
import numpy as np
import pymupdf as pdf
import pytest
from docx import Document
from openpyxl import Workbook, load_workbook
from PIL import Image, ImageDraw, ImageFont

from app.core.models import CellOrigin, DocumentError, ExportOptions, Options, Page, Paths, Span, Table
from app.core.quality import Inspection, amount_string, cell_status, field_kind, numeric_identifier, output_status
from app.engines import form_ocr
from app.engines.form_grid import FormGrid, align_form_grid
from app.engines.image import png
from app.engines.layout import reading_lines
from app.engines.pdf import render
from app.engines.table import borderless_tables
from app.services.documents import Documents
from app.services.pipeline_debug import PipelineDebug

ROOT = Path(__file__).resolve().parents[1]


def test_cell_ink_recovery_preserves_accents_and_excludes_rules():
    source = Image.new("L", (70, 48), 255)
    draw = ImageDraw.Draw(source)
    draw.line((0, 0, 0, 47), fill=0, width=2)
    draw.line((0, 47, 69, 47), fill=0, width=2)
    draw.rectangle((5, 12, 11, 30), fill=15)
    draw.rectangle((8, 34, 10, 36), fill=15)
    clean = source.copy()
    ImageDraw.Draw(clean).rectangle((0, 0, 6, 47), fill=255)
    ImageDraw.Draw(clean).rectangle((0, 32, 69, 47), fill=255)

    recovered = form_ocr._restore_cell_ink(source, clean)

    assert recovered.getpixel((5, 17)) == 15
    assert recovered.getpixel((8, 35)) == 15
    assert recovered.getpixel((0, 17)) == recovered.getpixel((30, 47)) == 255
    assert form_ocr._restore_cell_ink(source, source) is None


@pytest.mark.skipif(not (ROOT / "models/engine/tesseract.exe").is_file(), reason="Requires local Tesseract CLI")
def test_retries_cell_with_deleted_vietnamese_glyph_without_changing_grid(tmp_path):
    font_path = Path("C:/Windows/Fonts/arial.ttf")
    if not font_path.is_file():
        pytest.skip("Requires a local Vietnamese-capable test font")
    font = ImageFont.truetype(str(font_path), 36)
    grid = FormGrid([5, 305, 560], [5, 65, 125])
    source = Image.new("L", (565, 130), 255)
    draw = ImageDraw.Draw(source)
    for x in grid.columns:
        draw.line((x, 5, x, 125), fill=0)
    for y in grid.rows:
        draw.line((5, y, 560, y), fill=0)
    for point, value in (((20, 10), "Họ tên"), ((320, 10), "Ghi chú"),
                         ((20, 70), "Đặng Văn Mẫu"), ((320, 70), "Giữ nguyên")):
        draw.text(point, value, font=font, fill=0)
    rules = tuple(np.zeros((130, 565), np.uint8) for _ in range(2))
    for y in grid.rows:
        rules[0][y, 5:561] = 255
    for x in grid.columns:
        rules[1][5:126, x] = 255
    damaged = np.asarray(source).copy()
    damaged[(rules[0] | rules[1]) != 0] = 255
    damaged[65:125, 18:32] = 255
    clean = Image.fromarray(damaged)
    engine = service(ROOT).ocr
    debug = PipelineDebug(tmp_path, 1)
    before = form_ocr.recognize_cells(engine, clean, grid, rules, Options(), 300, lambda: None)
    after = form_ocr.recognize_cells(engine, clean, grid, rules, Options(), 300, lambda: None, debug,
                                     aligned_source=source)

    assert before.rows[1][0] != "Đặng Văn Mẫu"
    assert after.rows[1][0] == "Đặng Văn Mẫu"
    assert after.rows[0] == before.rows[0]
    assert after.rows[1][1] == before.rows[1][1] == "Giữ nguyên"
    assert (after.cells, after.merges) == (before.cells, before.merges)
    variants = debug.path / "cell-variants" / "restored"
    assert [item.name for item in variants.glob("*.png")] == ["r0002-c001.png"]
    trace = json.loads((debug.path / "05-cell-ocr.json").read_text(encoding="utf-8"))
    assert trace[2]["passes"]["restored"]
    assert trace[2]["passes"]["local_1"]
    assert not trace[3]["passes"]["local_1"]


@pytest.fixture
def sideways_register(tmp_path):
    """Nine ruled columns and synthetic records in a sideways, skewed scan."""
    font_path = Path("C:/Windows/Fonts/arial.ttf")
    if not font_path.is_file():
        pytest.skip("Requires a local Vietnamese-capable test font")
    headers = ["Ma_KH", "TenNguoiGui", "DiaChiGui", "TenNguoiNhan", "DiaChiNhan",
               "SDT_Nhan", "Noi_Dung_Hang", "NgayPhat", "SoTien_COD"]
    records = [headers, *[
        [f"KH{i:05}", "Nguyễn Văn Mẫu", "Khu A, tỉnh Thử Nghiệm", "Trần Thị Mẫu",
         "Số 15, đường Mô Phỏng\nPhường Kiểm Thử", f"000000{i:04}",
         f"{i + 1} hộp mẫu", f"{i + 1:02}/01/2026", f"{131 + i}.000"]
        for i in range(10)
    ]]
    xs = np.cumsum([45, 151, 190, 250, 185, 295, 153, 173, 160, 156]).tolist()
    ys = [82 + 75 * r for r in range(len(records) + 1)]
    image = Image.new("RGB", (xs[-1] + 55, ys[-1] + 64), "white")
    draw = ImageDraw.Draw(image)
    body = ImageFont.truetype(str(font_path), 21)
    heading = ImageFont.truetype(str(font_path), 23)
    draw.text((xs[2], 30), "BẢNG KIỂM THỬ CẤU TRÚC TÀI LIỆU", font=heading, fill="black")
    for x in xs:
        draw.line((x, ys[0], x, ys[-1]), fill=(90, 90, 90), width=2)
    for y in ys:
        draw.line((xs[0], y, xs[-1], y), fill=(85, 85, 85), width=2)
    for r, row in enumerate(records):
        for c, entry in enumerate(row):
            draw.multiline_text((xs[c] + 9, ys[r] + (24 if r == 0 else 14)), entry,
                                font=heading if r == 0 else body, fill=(25, 25, 25), spacing=3)
    w, h = image.size
    source = np.float32([(0, 0), (w, 0), (w, h), (0, h)])
    tilted = np.float32([(18, 12), (w - 22, 25), (w - 16, h - 18), (14, h - 8)])
    matrix = cv2.getPerspectiveTransform(source, tilted)
    warped = cv2.warpPerspective(np.asarray(image), matrix, (w, h), borderValue=(255, 255, 255))
    path = tmp_path / "sideways-register.jpg"
    Image.fromarray(warped).transpose(Image.Transpose.ROTATE_270).save(path, quality=73)
    return path, records


def test_grid_alignment_recovers_explicit_nine_column_geometry(sideways_register):
    path, records = sideways_register
    with Image.open(path) as image:
        _, grid = align_form_grid(image)
        assert grid is not None
        # The image is still sideways at this stage; rotation comes from OCR evidence.
        assert len(grid.columns) - 1 == len(records)
        assert len(grid.rows) - 1 == 9


@pytest.mark.skipif(not (ROOT / "models/engine/tesseract.exe").is_file(), reason="Requires local Tesseract CLI")
def test_dense_sideways_register_exports_right_rows_and_identifiers(sideways_register, tmp_path):
    path, records = sideways_register
    engine = service(ROOT)
    output = engine.convert(path, tmp_path / "output", "xlsx", Options(), ExportOptions())
    book = load_workbook(output[0])
    try:
        sheet = book.active
        assert (sheet.max_row, sheet.max_column) == (len(records), 9)
        assert sheet["A1"].border.top.style == sheet["I11"].border.bottom.style == "thin"
        assert sheet["A2"].data_type == "s" and sheet["F2"].data_type == "s"
        for column in (0, 5, 7, 8):
            actual = [str(sheet.cell(r + 1, column + 1).value) for r in range(1, len(records))]
            expected = [row[column] for row in records[1:]]
            if column in (0, 5):
                assert actual == expected
            elif column == 7:
                actual = [sheet.cell(r + 1, column + 1).value for r in range(1, len(records))]
                assert [v.strftime("%d/%m/%Y") if isinstance(v, datetime) else v for v in actual] == expected
            else:
                actual = [sheet.cell(r + 1, column + 1).value for r in range(1, len(records))]
                assert [int(v) if isinstance(v, (float, int)) else int(v.replace(".", "")) for v in actual] == [
                    int(v.replace(".", "")) for v in expected]
    finally:
        book.close()


@pytest.mark.parametrize("mode", ["original", "audit", "clean"])
def test_excel_layout_borders_cover_empty_cells_and_safe_merges(tmp_path, mode):
    description = " ".join(["A" * 29] * 4)
    table = Table([["Nhóm", "", "Ghi chú"], ["Mẫu", description, ""], ["Mẫu khác"]],
                  (0, 0, 300, 90), merges=[(0, 0, 0, 1)], uncertain={(1, 1)})
    page = Page(1, (300, 90), "", [], [table])
    files = service(tmp_path).export_review([page], "borders", tmp_path, "xlsx",
                                            ExportOptions(excel_mode=mode))
    book = load_workbook(files[0])
    try:
        sheet = book.active
        assert sheet["B2"].fill.fgColor.rgb == "00FDE68A"
        assert sheet.row_dimensions[2].height == 60
        if mode == "clean":
            assert not sheet.merged_cells.ranges
            assert sheet["B2"].border.bottom.style is None
        else:
            assert "A1:B1" in sheet.merged_cells
            assert sheet["A1"].border.left.style == sheet["B1"].border.right.style == "thin"
            assert sheet["B1"].border.left.style is None
            for address in ("B2", "C2", "C3"):
                assert sheet[address].border.bottom.style == "thin"
            assert sheet["C3"].value is None
    finally:
        book.close()


@pytest.mark.parametrize("noisy_primary", [True, False])
def test_ruled_cell_prefers_agreement_without_a_weak_extra_line(monkeypatch, noisy_primary):
    clean = [Span("Hà Nội", (7, 6, 58, 16), 79, (1,))]
    noisy = [Span("Hà Nội", (7, 6, 58, 16), 99, (1,)),
             Span("buz12:z", (7, 22, 50, 32), 68, (2,))]
    original, alternate = (noisy, clean) if noisy_primary else (clean, noisy)
    monkeypatch.setattr(form_ocr, "_packed", lambda *args: {(0, 0): alternate})
    monkeypatch.setattr(form_ocr, "text_ink", lambda crop: 1)
    table = form_ocr.recognize_form(None, Image.new("L", (100, 45)), FormGrid([0, 100], [0, 45]),
                                    original, "vie", 300, lambda: None)
    assert table.rows == [["Hà Nội"]]
    assert table.warnings[(0, 0)] == {"ocr_alternative_disagrees"}
    if noisy_primary:
        assert table.origins[(0, 0)].text == "Hà Nội\nbuz12:z"


def test_scan_header_variants_keep_numbers_in_the_correct_domain():
    assert field_kind("Ma_KH") == "identifier"
    assert numeric_identifier("SDT_Nhan")
    assert field_kind("NgayPhat") == "date"
    assert field_kind("SoTien_COD") == "amount"
    assert amount_string("130,000", "SoTien_COD") == "130.000"
    assert amount_string("530,50", "SoTien_COD") == "530,50"
    assert amount_string("130,000", "Số tiền") is None


def test_weak_scan_header_is_not_promoted_to_an_excel_filter(tmp_path):
    table = Table([["ie ind", "Mẫu.", "0034"], ["00A001", "Dữ liệu", "0450"]],
                  (5, 5, 300, 100), uncertain={(0, 0), (0, 1), (0, 2)})
    page = Page(1, (400, 600), "", [], [table], source_kind="scan")
    files = service(tmp_path).export_review([page], "uncertain", tmp_path, "xlsx",
                                           ExportOptions(source_page=True, quality_report=True))
    book = load_workbook(files[0])
    try:
        assert book.active["A1"].value == "ie ind"
        assert not book.active["A1"].font.bold
        assert book.active["D1"].value == 1
        assert book.active.auto_filter.ref is None and not book.active.tables
        report = json.loads(files[1].read_text(encoding="utf-8"))
        assert report["counts"]["unverified_table_header"] == 1
    finally:
        book.close()


def test_unverified_scan_grid_does_not_publish_guessed_rows(tmp_path):
    page = Page(1, (400, 600), "", [], [], source_kind="scan", warnings={"unreliable_table_grid"})
    with pytest.raises(DocumentError, match="Không thể xác nhận cấu trúc bảng"):
        service(tmp_path).export_review([page], "broken-grid", tmp_path, "xlsx", ExportOptions())
    assert not list(tmp_path.iterdir())


def test_optional_quality_report_keeps_the_workbook_name_and_status(tmp_path):
    table = Table([["Ma_KH", "Noi_Dung"], ["00123", "Mẫu"]], (10, 10, 250, 65),
                  uncertain={(1, 1)})
    page = Page(1, (400, 600), "", [], [table], source_kind="scan")
    engine = service(tmp_path)
    first = engine.export_review([page], "register", tmp_path, "xlsx", ExportOptions())
    assert [path.name for path in first] == ["register-reviewed.xlsx"]
    assert output_status(first) == "needs_review"
    assert not list(tmp_path.glob("*.quality.json"))
    files = engine.export_review([page], "register", tmp_path, "xlsx", ExportOptions(quality_report=True))
    assert files[0].name == "register-reviewed (2).xlsx"
    assert files[1].name == "register-reviewed (2).quality.json"
    assert output_status(files) == "needs_review"


@pytest.mark.parametrize("header", ["OCR\ntext", "H" * 256, "Code_x000a_"])
def test_excel_table_uses_an_ordinary_filter_for_incompatible_headers(tmp_path, header):
    table = Table([[header, "Name"], ["000123", "Sample"]], (10, 10, 250, 65))
    page = Page(1, (400, 600), "", [], [table], source_kind="scan")
    output, = service(tmp_path).export_review([page], "headers", tmp_path, "xlsx", ExportOptions())
    book = load_workbook(output)
    try:
        assert book.active["A1"].value == header
        assert book.active["A2"].value == "000123"
        assert not book.active.tables
        assert book.active.auto_filter.ref == "A1:B2"
    finally:
        book.close()


def test_manual_scan_orientation_bypasses_osd(tmp_path):
    class ManualOnlyOCR(LocalFixtureOCR):
        def orient(self, image, dpi):
            raise AssertionError("Manual orientation must take precedence over automatic orientation")

    source = tmp_path / "manual.png"
    Image.new("RGB", (140, 300), "white").save(source)
    engine = service(tmp_path, ManualOnlyOCR())
    page, = engine.analyze(source, Options(scan_rotation=1), tables=False)
    assert page.coordinate_size == (300, 140)


class LocalFixtureOCR:
    def orient(self, image, dpi):
        return image

    def recognize(self, image, language, dpi, psm):
        return [Span(word, ((.1 + i * .2) * image.width, .1 * image.height,
                            (.24 + i * .2) * image.width, .3 * image.height), 98, (1,))
                for i, word in enumerate("DỮ LIỆU QUÉT".split())]


def service(root, ocr=None):
    return Documents(Paths(root), Event(), lambda *_: None, ocr)


def mixed_source(path):
    image = Image.new("RGB", (600, 200), "white")
    ImageDraw.Draw(image).rectangle((45, 40, 450, 80), fill="black")
    with pdf.open() as document:
        page = document.new_page()
        page.insert_text((30, 40), "Native 000A001")
        page.insert_image(pdf.Rect(30, 80, 525, 260), stream=png(image))
        for y in (320, 350, 380):
            page.draw_line((30, y), (450, y))
        for x in (30, 180, 450):
            page.draw_line((x, 320), (x, 380))
        for x, y, text in [(40, 340, "ID"), (190, 340, "Item"), (40, 370, "0000123"), (190, 370, "Record")]:
            page.insert_text((x, y), text)
        document.save(path)
    return path


def test_native_table_and_scanned_region_are_both_retained(tmp_path):
    source = mixed_source(tmp_path / "mixed.pdf")
    engine = service(tmp_path, LocalFixtureOCR())
    original = source.read_bytes()
    pages = list(engine.analyze(source, Options(), review=True))
    assert pages[0].source_kind == "mixed"
    assert "Native 000A001" in pages[0].text and "DỮ LIỆU QUÉT" in pages[0].text
    assert pages[0].tables[0].rows == [["ID", "Item"], ["0000123", "Record"]]
    output = engine.convert(source, tmp_path / "out", "searchable", Options(), ExportOptions())[0]
    with pdf.open(output) as verified, pdf.open(source) as native:
        assert "DỮ LIỆU QUÉT" in " ".join(verified[0].get_text().split())
        assert verified[0].get_pixmap().samples == native[0].get_pixmap().samples
    assert source.read_bytes() == original


def test_audit_preserves_types_original_and_verification_status(tmp_path):
    entries = [["CCCD", "Số tiền", "Ngày"], ["001234567890", "1.200.000", "05/11/2026"],
               ["=1+1", "530,5", "31/02/2026"]]
    cells = {(r, c): (c * 50, r * 20, (c + 1) * 50, (r + 1) * 20) for r in range(3) for c in range(3)}
    table = Table(entries, (0, 0, 150, 60), cells,
                  merges=[(1, 0, 1, 1)],
                  origins={(1, 0): CellOrigin("OO1234567890", cells[1, 0])}, verified={(1, 0)})
    page = Page(1, (300, 300), "", [], [table], coordinate_size=(300, 300), source_kind="native")
    files = service(tmp_path).export_review([page], "audit.pdf", tmp_path, "xlsx",
                                           ExportOptions(excel_mode="audit", quality_report=True))
    workbook = load_workbook(files[0])
    data, audit = workbook.worksheets
    assert data["A2"].value == "001234567890"
    assert data["B2"].value == 1_200_000
    assert data["A3"].data_type == "s" and data["A3"].value == "=1+1"
    assert data["C3"].value == "31/02/2026"
    assert not data.merged_cells.ranges
    assert any(row[10:13] == ("OO1234567890", "001234567890", "User Verified")
               for row in audit.values)
    report = json.loads(files[1].read_text(encoding="utf-8"))
    assert report["file_verified"] and report["status"] == "needs_review"
    assert report["counts"]["unsafe_merge_omitted"] == 1
    assert "001234567890" not in files[1].read_text(encoding="utf-8")


def test_verified_workbook_is_not_published_if_serialized_data_changes(tmp_path, monkeypatch):
    save = Workbook.save
    def corrupt(workbook, filename):
        workbook.active["A2"] = "=1+1"
        save(workbook, filename)
    monkeypatch.setattr(Workbook, "save", corrupt)
    source = mixed_source(tmp_path / "table.pdf")
    directory = tmp_path / "output"
    with pytest.raises(DocumentError, match="formula"):
        service(tmp_path, LocalFixtureOCR()).convert(source, directory, "xlsx", Options(), ExportOptions())
    assert list(directory.iterdir()) == []


def test_layout_fidelity_rebuilds_editable_styled_text(tmp_path):
    source = tmp_path / "fidelity.pdf"
    with pdf.open() as pdf_document:
        page = pdf_document.new_page(width=480, height=640)
        page.insert_text((100, 54), "Editable heading", fontname="tibo", fontsize=18)
        page.insert_text((145, 92), "Indented clause", fontname="tiit", fontsize=12)
        pdf_document.save(source)
    file = service(tmp_path).convert(source, tmp_path, "docx", Options(), ExportOptions(word_mode="fidelity"))[0]
    document = Document(file)
    assert not document.inline_shapes
    assert document.paragraphs[0].text == "Editable heading"
    assert document.paragraphs[0].runs[0].bold
    assert document.paragraphs[0].runs[0].font.name == "Times New Roman"
    assert document.paragraphs[1].runs[0].italic
    assert document.paragraphs[1].paragraph_format.left_indent.pt == 45
    assert document.sections[0].page_width.pt == 480


def test_missing_page_gate_and_cell_status(tmp_path):
    inspection = Inspection([1, 2])
    list(inspection.inspect([Page(1, (100, 100), "", [], [])]))
    with pytest.raises(DocumentError, match="page coverage"):
        inspection.finish(tmp_path / "quality.json")
    table = Table([["CCCD"], [""]], (0, 0, 20, 20), warnings={(1, 0): {"unreadable_cell"}})
    assert cell_status(table, 1, 0) == "Recognition Failed"
    table.verified.add((1, 0))
    assert cell_status(table, 1, 0) == "User Verified"


def test_rerecognition_matches_only_the_selected_cell(tmp_path):
    source = mixed_source(tmp_path / "mixed.pdf")
    engine = service(tmp_path, LocalFixtureOCR())
    page, = engine.analyze(source, Options(), review=True)
    table, = page.tables
    chosen = {(1, 0): table.cells[1, 0]}
    updated = engine.rerecognize(source, page, chosen, "", "vie+eng", 300, "original", 7, False)
    assert updated == {(1, 0): "DỮ LIỆU QUÉT"}
    assert table.rows[1] == ["0000123", "Record"]


def test_borderless_table_retains_blanks_between_aligned_rows():
    words = [Span(value, (10 + c * 100, 20 + r * 23, 50 + c * 100, 32 + r * 23), 95, (r,))
             for r, entries in enumerate([["Mã", "Ngày", "Tiền"], ["0001", "", "100"], ["0002", "20/12", "200"]])
             for c, value in enumerate(entries) if value]
    table, = borderless_tables(words)
    assert table.rows[1] == ["0001", "", "100"]
    assert table.sparse


def test_recover_column_reading_order_below_spanning_title():
    lines = [[Span("Title", (20, 10, 350, 25))]]
    for i in range(4):
        top = 45 + i * 20
        lines.extend([[Span(f"L{i}", (40, top, 170, top + 14))],
                      [Span(f"R{i}", (235, top, 370, top + 14))]])
    assert [entry[0].text for entry in reading_lines(lines, 400)] == [
        "Title", "L0", "L1", "L2", "L3", "R0", "R1", "R2", "R3"]


def test_group_joins_spatially_compatible_continuation_without_deleting_duplicates(tmp_path):
    widths = (50, 140, 230, 320)
    def page(number, y, rows):
        cells = {(r, c): (widths[c], y + r * 24, widths[c + 1], y + (r + 1) * 24)
                 for r, row in enumerate(rows) for c, _ in enumerate(row)}
        table = Table(rows, (50, y, 320, y + len(rows) * 24), cells)
        return Page(number, (400, 600), "", [], [table], coordinate_size=(400, 600), source_kind="native")
    values = ["001234567890", "05/11/2026", "1.200.000"]
    pages = [page(1, 535, [["CCCD", "Ngày giao dịch", "Số tiền"], values]),
             page(2, 45, [values, values])]
    files = service(tmp_path).export_review(pages, "continuation", tmp_path, "xlsx",
                                           ExportOptions(sheet_mode="group", excel_mode="clean"))
    book = load_workbook(files[0])
    assert len(book.worksheets) == 1
    assert [book.active.cell(r, 1).value for r in range(2, 5)] == [values[0]] * 3
    assert book.active.max_row == 4


def test_pdf_preview_keeps_zoom_detail_and_review_identity(tmp_path):
    source = tmp_path / "preview.pdf"
    with pdf.open() as document:
        page = document.new_page(width=600, height=800)
        page.insert_text((40, 80), "Small text in the sheet", fontsize=7)
        page.set_rotation(90)
        document.save(source)
    original = source.read_bytes()
    engine = service(tmp_path)
    preview, count = engine.preview(source, 1, "")
    with Image.open(BytesIO(preview)) as image:
        assert count == 1
        assert image.width >= 3300 and image.height >= 2400
    page, = engine.analyze(source, Options(), review=True)
    with Image.open(BytesIO(page.preview)) as image:
        assert image.width >= 2600
    with pdf.open(source) as document:
        old_page = document[0]
        old_page.remove_rotation()
        previous = render(old_page, 144)
        previous.thumbnail((1600, 1600))
    assert page.review_identity == sha256(png(previous)).digest()
    assert source.read_bytes() == original


def test_fast_ocr_keeps_sharper_aligned_review_image(tmp_path):
    source = tmp_path / "scan.png"
    original = Image.new("RGB", (2400, 1200), "white")
    ImageDraw.Draw(original).rectangle((300, 200, 330, 280), fill="black")
    original.save(source)
    engine = service(tmp_path, LocalFixtureOCR())
    page, = engine.analyze(source, Options(preset="fast", auto_rotate=False, deskew=False), review=True, tables=False)
    assert page.coordinate_size == (1600, 800)
    with Image.open(BytesIO(page.preview)) as image:
        assert image.size == original.size
        assert image.tobytes() == original.tobytes()
