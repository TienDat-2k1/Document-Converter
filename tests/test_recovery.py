"""Offline recovery, source-coordinate editing and per-cell verification."""
from dataclasses import replace
from io import BytesIO
from threading import Event
import json

from PIL import Image, ImageDraw
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from app.core.models import Options, Page, Paths, Span
from app.core.quality import column_type, poor_table
from app.core.table_edit import change_boundary, split_merged
from app.engines.form_grid import FormGrid, separate_rules
from app.engines.form_ocr import _without_edge_rules
from app.engines.image import png
from app.engines.table import make_grid
from app.services.documents import Documents
from app.ui.review import Review
from scripts.compare_conversion import compare, read_reference, read_tables, save_comparison


class LocalCells:
    executable = True

    def __init__(self):
        self.sizes = []

    def recognize(self, image, language, dpi, psm):
        self.sizes.append((image.size, language, dpi, psm))
        return []

    def orient(self, image, dpi):
        return image


def test_debug_is_opt_in_and_captures_geometry_and_raw_cells(tmp_path):
    source = tmp_path / "grid.png"
    image = Image.new("RGB", (960, 640), "white")
    draw = ImageDraw.Draw(image)
    for x in range(60, 901, 140):
        draw.line((x, 60, x, 560), "black", width=3)
    for y in range(60, 561, 100):
        draw.line((60, y, 900, y), "black", width=3)
    draw.text((100, 94), "DATA", fill="black", font_size=28)
    image.save(source)
    engine = Documents(Paths(tmp_path), Event(), lambda *_: None, LocalCells())
    options = Options(auto_rotate=False, denoise=True, binarize=True, shadow=True, contrast=True)
    plain, = engine.analyze(source, options)
    assert list(tmp_path.iterdir()) == [source]
    folder = tmp_path / "debug"
    page, = engine.analyze(source, replace(options, debug_directory=folder))
    assert page.tables[0].rows == plain.tables[0].rows
    job, = folder.iterdir()
    assert len(list((job / "cells").glob("*.png"))) == 30
    assert len(json.loads((job / "05-cell-ocr.json").read_text(encoding="utf8"))) == 30
    assert json.loads((job / "08-result.json").read_text(encoding="utf8"))["page"] == 1
    for name in ("01-source", "02-aligned", "03-rules", "04-ocr-input", "06-boxes"):
        with Image.open(job / f"{name}.png") as raster:
            raster.verify()
    assert page.tables[0].warnings[(0, 0)] == {"unreadable_cell"}


def test_rule_removal_keeps_interior_punctuation():
    image = Image.new("L", (500, 240), 255)
    draw = ImageDraw.Draw(image)
    grid = FormGrid([10, 220, 490], [10, 120, 230])
    for y in grid.rows:
        draw.line((10, y + 4, 490, y + 4), 20, width=2)
    for x in grid.columns:
        draw.line((x, 10, x, 230), 20, width=2)
    draw.line((40, 65, 100, 65), 0, width=2)
    draw.point((110, 58), 15)
    clean, _, _ = separate_rules(image, grid)
    assert clean.getpixel((110, 58)) == 15
    assert clean.getpixel((72, 65)) == 0
    assert clean.getpixel((85, 124)) == 255


def test_filter_only_removes_isolated_border_fragments():
    crop = Image.new("L", (290, 120), 255)
    amount = Span("300.000", (150, 51, 254, 76), 96)
    border = Span("—", (7, 9, 215, 11), 81)
    minus = Span("-", (80, 62, 136, 64), 84)
    note = Span("—", (23, 4, 32, 6), 89)
    assert _without_edge_rules([border, amount], crop) == [amount]
    assert _without_edge_rules([minus, amount], crop) == [minus, amount]
    assert _without_edge_rules([note, amount], crop) == [note, amount]
    assert _without_edge_rules([border], crop) == [border]


def test_retry_uses_lossless_surface_at_selected_dpi(tmp_path):
    ocr = LocalCells()
    service = Documents(Paths(tmp_path), Event(), lambda *_: None, ocr)
    # Preview has deliberately different dimensions and content.
    page = Page(1, (300, 200), "", [], [], preview=b"not a real preview", source_kind="scan",
                coordinate_size=(1200, 800), ocr_source=png(Image.new("L", (1200, 800), 244)), ocr_dpi=300)
    service.rerecognize(tmp_path / "scan.pdf", page, {0: (100, 80, 500, 180)}, "", "vie", 600, "original", 6, False)
    assert ocr.sizes == [((820, 220), "vie", 600, 6)]


def test_move_insert_and_remove_boundary_keep_edits_and_undo():
    app = QApplication.instance() or QApplication([])
    table = make_grid([20, 220, 420], [20, 120, 220], [])
    table.rows = [["Name", "Phone"], ["Edited", "00123"]]
    page = Page(1, (440, 240), "", [], [table], preview=png(Image.new("L", (880, 480), 255)),
                coordinate_size=(440, 240))
    editor = Review([page], "en", lambda *_: None)
    editor.show()
    try:
        editor.tabs.setCurrentIndex(1)
        editor.dividers.setCurrentIndex(editor.dividers.findData("move"))
        app.processEvents()
        preview = editor.preview
        preview.rotate_view(90)
        preview.zoom(1.3)
        start = preview.mapFromScene(QPointF(440, 320))
        end = preview.mapFromScene(QPointF(520, 320))
        QTest.mousePress(preview.viewport(), Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(preview.viewport(), end)
        QTest.mouseRelease(preview.viewport(), Qt.MouseButton.LeftButton, pos=end)
        edited = page.tables[0]
        assert edited.cells[1, 0][2] == pytest.approx(260, abs=2)
        assert edited.cells[1, 1][0] == edited.cells[1, 0][2]
        assert edited.rows == table.rows
        editor.undo_stack.undo()
        assert page.tables[0].cells == table.cells
        editor.change_boundary("insert", 1, .5, 170 / 240)
        assert page.tables[0].rows == [*table.rows, ["", ""]]
        editor.change_boundary("delete", 1, 170 / 240, 170 / 240)
        assert page.tables[0].rows == table.rows
        assert not change_boundary(page.tables[0], "move", 0, 220, 425)
    finally:
        editor.close()


def test_type_checks_and_missing_structure_are_independent():
    assert [column_type(label) for label in ("Mã KH", "Họ tên", "Địa chỉ", "SDT_Nhan", "Ngày sinh", "Số tiền", "Ghi chú")] == [
        "identifier", "name", "address", "phone", "date", "amount", "text"]
    table = make_grid([0, 100, 200], [0, 50, 100], [Span("0001", (8, 12, 80, 30), 40)])
    assert poor_table(table)
    table.verified.add((0, 0))
    assert not poor_table(table)
    metrics, _ = compare([[["Code"], ["00123"]]], [[["Code"], ["123"], ["123"]]])
    assert metrics["structure"] == 0
    assert metrics["exact"] == 1
    assert metrics["cells"] == 3


def test_split_scanned_merge_restores_measured_edges_for_retry():
    table = make_grid([12, 95, 361], [60, 130, 205], [])
    table.merges = [(0, 0, 0, 1)]
    table.cells.pop((0, 1))
    table.cells[0, 0] = (12, 60, 361, 130)
    table.rows[0][0] = "Edited"
    assert split_merged(table, 0, 0)
    assert table.cells[0, 1] == (95, 60, 361, 130)
    assert table.cells[0, 0] == (12, 60, 95, 130)
    assert change_boundary(table, "insert", 0, 210, 210)
    assert table.rows[0] == ["Edited", "", ""]
    assert change_boundary(table, "delete", 0, 95, 95)
    assert table.rows[0] == ["Edited", ""]


def test_comparison_preserves_literals_and_integrates_source_crops(tmp_path):
    output = tmp_path / "comparison.xlsx"
    reference = [[["ID", "Số tiền"], ["0012", "200.000"]]]
    before = [[["ID", "Số tiền"], ["=A1", "20"]]]
    after = [[["ID", "Số tiền"], ["0013", "200000"]]]
    crop = png(Image.new("L", (120, 80), 255))
    old, new = save_comparison(output, reference, before, after, evidence={(1, 2, 1): ("A2", crop)})
    assert read_reference(output) == reference
    assert old["exact"] == 2 and new["exact"] == 3
    _, rows, clips = read_tables(output)
    assert rows[3][4] == "=A1"
    assert clips[1][1:] == ["A2", "", "0012", "0013"]
