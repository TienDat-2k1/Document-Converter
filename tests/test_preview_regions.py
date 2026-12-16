"""Regression coverage for source-coordinate selection and scoped exports."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from threading import Event
from time import monotonic

import pymupdf as pdf
import pytest
from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from app.core.models import DocumentError, ExportOptions, Options, PageRegions, Paths, Region
from app.database.storage import Storage
from app.services.documents import Documents
from app.services.preview import PreviewSource
from app.ui.document_preview import DocumentPreview
from app.ui.window import Window


def wait(app, ready, timeout=10):
    deadline = monotonic() + timeout
    while not ready() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(15)
    assert ready()


def vector_pdf(path):
    with pdf.open() as doc:
        for number in range(1, 4):
            page = doc.new_page(width=640, height=840)
            page.draw_line((20, 100), (620, 450), width=.2)
            page.insert_text((60, 80), f"Keep page {number}", fontsize=22)
            page.insert_text((330, 80), "Exclude this text", fontsize=22)
            page.insert_text((350, 760), "outside the selected regions", fontsize=18)
            page.draw_rect((70, 540, 145, 635), fill=(.2, .5, .8))
            if number == 2:
                page.set_rotation(90)
        doc.save(path)


def test_view_tiles_and_selection_survive_page_rotation_and_resize(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "pages.pdf"
    vector_pdf(path)
    dialog = DocumentPreview(path, "", lambda vi, en: en)
    dialog.resize(1100, 720)
    dialog.show()
    view = dialog.view
    try:
        wait(app, lambda: view.base is not None and dialog.cache.get(("thumb", 1)) is not None)
        assert view.sceneRect().size().toTuple() == (640, 840)
        view.set_fit("actual")
        assert view.scale_factor == pytest.approx(view.logicalDpiX() / 72)
        dialog.toggle_fullscreen()
        assert dialog.isFullScreen()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert not dialog.isFullScreen()
        dialog.draw.setChecked(True)
        dialog.rotate(90)
        view.set_fit("page")

        def point(x, y):
            return view.mapFromScene(QPointF(x * view.sceneRect().width(), y * view.sceneRect().height()))

        def drag(start, end):
            QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(view.viewport(), end)
            QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)

        drag(point(.2, .18), point(.72, .78))
        first = dialog.current_layout().regions[0].box
        assert first == pytest.approx((.2, .18, .72, .78), abs=.004)
        drag(view.handle_points(dialog.current_layout().regions[0])[4].toPoint(), point(.85, .86))
        edited = dialog.current_layout().regions[0].box
        assert edited == pytest.approx((.2, .18, .85, .86), abs=.004)
        drag(point(.36, .35), point(.41, .40))
        moved = dialog.current_layout().regions[0].box
        assert moved == pytest.approx((.25, .23, .90, .91), abs=.004)
        dialog.stack.undo()
        assert dialog.current_layout().regions[0].box == edited
        dialog.stack.redo()
        assert dialog.current_layout().regions[0].box == moved
        dialog.select_region(-1)
        dialog.begin_new_region()
        dialog.kind.setCurrentIndex(dialog.kind.findData("ignore"))
        drag(point(.30, .27), point(.36, .33))
        assert [region.kind for region in dialog.current_layout().regions] == ["text", "ignore"]
        template = tmp_path / "layout.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(template), ""))
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(template), ""))
        dialog.save_template()
        first_page = dialog.current_layout()
        monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("3", True))
        dialog.copy_regions()
        assert dialog.layouts[3] == replace(first_page, number=3)
        dialog.page_input.lineEdit().setText("2")
        QTest.keyClick(dialog.page_input.lineEdit(), Qt.Key.Key_Return)
        wait(app, lambda: view.base is not None)
        assert dialog.number == 2
        assert view.sceneRect().size().toTuple() == (840, 640)
        assert not dialog.current_layout().regions
        dialog.load_template()
        assert dialog.current_layout() == replace(first_page, number=2)
        dialog.clear_regions()
        assert not any(layout.regions for layout in dialog.layouts.values())
        dialog.stack.undo()
        assert dialog.current_layout().regions == first_page.regions
        dialog.go(1)
        wait(app, lambda: view.base is not None)
        assert view.rotation == 90
        dialog.resize(1000, 640)
        view.set_fit("width")
        assert view.transform().mapRect(view.sceneRect()).width() <= view.maximumViewportSize().width()
        previous = view.scale_factor
        position = QPointF(view.viewport().rect().center())
        wheel = QWheelEvent(position, view.viewport().mapToGlobal(position.toPoint()), QPoint(), QPoint(0, 720),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(view.viewport(), wheel)
        assert view.scale_factor == pytest.approx(previous * 1.25 ** 6)
        wait(app, lambda: bool(view.tiles) and dialog.pending is None)
        assert all(key[1] == 1 and key[2] > view.base.pixmap().width() / 640 for key in view.tiles)
        assert dialog.cache.bytes <= dialog.cache.limit
        assert dialog.current_layout().regions[0].box == moved
    finally:
        dialog.close()


def test_image_detail_uses_source_pixels_and_exif_coordinates(tmp_path):
    path = tmp_path / "photo.jpg"
    image = Image.new("RGB", (1900, 1280), "white")
    ImageDraw.Draw(image).rectangle((200, 370, 380, 550), fill="#223344")
    exif = image.getexif()
    exif[274] = 6
    image.save(path, quality=97, exif=exif)
    source = PreviewSource(path, "")
    size, base = source.page(1, edge=144)
    assert size == (1280, 1900)
    assert max(base[0].image.size) <= 144
    _, tiles = source.page(1, tiles=((1, 0),))
    assert tiles[0].rect == (512, 0, 1024, 512)
    assert tiles[0].image.getpixel((300, 280)) == pytest.approx((34, 51, 68), abs=3)


def test_selected_pages_text_images_and_ignore_export_only_selected_data(tmp_path):
    path = tmp_path / "regions.pdf"
    vector_pdf(path)
    paths = Paths(Path(__file__).resolve().parents[1])
    progress = []
    service = Documents(paths, Event(), lambda *value: progress.append(value))
    layout = PageRegions(1, (Region("text", (.04, .04, .92, .13)),
                             Region("ignore", (.50, .04, .92, .13)),
                             Region("image", (.10, .63, .24, .77))))
    options = Options(language="eng", auto_rotate=False, deskew=False, region_mode=True,
                      regions=(layout, replace(layout, number=3)))
    recognized = list(service.analyze(path, options, review=True))
    assert [(page.number, page.region.kind) for page in recognized] == [(1, "text"), (1, "image"),
                                                                       (3, "text"), (3, "image")]
    assert [page.text for page in recognized if page.region.kind == "text"] == ["Keep page 1", "Keep page 3"]
    assert progress[-1] == (4, 4)
    only = list(service.analyze_regions(path, replace(options, force_ocr=True), review=True, only=(3, 1)))
    assert len(only) == 1 and only[0].text == "Keep page 3"
    assert recognized[0].text == "Keep page 1"
    recognized[0].text = "Corrected page 1"
    docx = service.export_review(recognized, path.name, tmp_path, "docx", ExportOptions(include_images=False))[0]
    word = Document(docx)
    assert {p.text for p in word.paragraphs if p.text.strip()} == {"Corrected page 1", "Keep page 3"}
    assert len(word.inline_shapes) == 2
    xlsx = service.export_review(recognized, path.name, tmp_path, "xlsx", ExportOptions())[0]
    book = load_workbook(xlsx)
    try:
        assert book["P1 R1 Text"]["A1"].value == "Corrected page 1"
        assert len(book["P3 R3 Image"]._images) == 1
        assert not any(name.startswith("P2") for name in book.sheetnames)
    finally:
        book.close()
    with pytest.raises(DocumentError, match="No Text, Table or Image regions"):
        list(service.analyze(path, replace(options, pages="2")))
    rotated = Region("text", (.88, .07, .96, .34))
    result, = service.analyze(path, replace(options, regions=(PageRegions(2, (rotated,)),)), review=True)
    assert result.text == "Keep page 2"


def test_run_opens_editable_region_review_and_retry_keeps_other_region_edits(tmp_path):
    app = QApplication.instance() or QApplication([])
    paths = Paths(Path(__file__).resolve().parents[1])
    source = tmp_path / "review.pdf"
    vector_pdf(source)
    window = Window(paths, Storage(tmp_path / "state.sqlite"))
    errors = []
    window.error = errors.append
    window.nav.setCurrentRow(1)
    window.sources.add_paths([source])
    window.last_output = tmp_path
    window.lang.setText("eng")
    window.region_mode = True
    layout = PageRegions(1, (Region("text", (.03, .04, .46, .13)),), 0)
    window.region_layouts = (layout, replace(layout, number=3))
    review = None
    try:
        window.run_job()
        wait(app, lambda: window.thread is None)
        assert not errors
        review = window.review
        assert [page.text for page in review.pages] == ["Keep page 1", "Keep page 3"]
        review.texts[0].setPlainText("First regional edit")
        review.page_choice.setCurrentIndex(1)
        review.texts[1].setPlainText("Third regional edit")
        QTimer.singleShot(0, lambda: QApplication.activeModalWidget().accept())
        review.retry_region_button.click()
        wait(app, lambda: window.thread is None)
        assert not errors
        assert review.texts[0].toPlainText() == "First regional edit"
        assert review.texts[1].toPlainText() == "Keep page 3"
        review.history_step(False)
        assert review.texts[1].toPlainText() == "Third regional edit"
    finally:
        if review:
            review.close()
        window.close()


def test_sideways_ruled_pdf_region_recovers_nine_columns(tmp_path):
    paths = Paths(Path(__file__).resolve().parents[1])
    service = Documents(paths, Event(), lambda *_: None)
    image = Image.new("RGB", (2180, 790), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("arial.ttf", 33)
    headings = ("Code", "Sender", "Origin", "Receiver", "Address", "Phone", "Goods", "Date", "Amount")
    records = [
        (f"ID{row:04}", "Alice", "Dallas", "Robert", "Houston", f"84001234{row}", "Book", "05/12/2026", "150.000")
        for row in range(1, 8)
    ]
    x0, y0, width, height = 45, 95, 230, 72
    for column in range(10):
        x = x0 + width * column
        draw.line((x, y0, x, y0 + height * 8), fill="black", width=4)
    for row in range(9):
        y = y0 + height * row
        draw.line((x0, y, x0 + width * 9, y), fill="black", width=4)
    for r, row in enumerate([headings, *records]):
        for c, text in enumerate(row):
            draw.text((x0 + c * width + 12, y0 + r * height + 15), text, fill="black", font=font)
    draw.text((80, 710), "OUTSIDE REGION", fill="black", font=font)
    sideways = image.transpose(Image.Transpose.ROTATE_270)
    buffer = BytesIO()
    sideways.save(buffer, "PNG")
    path = tmp_path / "sideways.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=395, height=1090)
        page.insert_image(page.rect, stream=buffer.getvalue())
        doc.save(path)
    # Transform the upright grid bounds into the original sideways source space.
    region = Region("table", ((790 - 690) / 790, 27 / 2180, (790 - 76) / 790, 2133 / 2180))
    options = Options(language="eng", region_mode=True, regions=(PageRegions(1, (region,), 1),))
    pages = list(service.analyze(path, options, review=True))
    assert len(pages) == 1 and pages[0].region.box == region.box
    assert pages[0].original_preview
    table, = pages[0].tables
    assert len(table.rows) == 8 and all(len(row) == 9 for row in table.rows)
    assert table.rows[0][1:7] == list(headings[1:7])
    assert [row[5] for row in table.rows[1:]] == [row[5] for row in records]
    assert "OUTSIDE REGION" not in pages[0].text
    output = service.export_review(pages, path.name, tmp_path, "xlsx", ExportOptions())[0]
    book = load_workbook(output, read_only=True)
    try:
        assert book.active.max_column == 9
        assert book.active["F8"].value == records[-1][5]
    finally:
        book.close()
