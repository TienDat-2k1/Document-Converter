"""Exercise Qt's worker-to-review flow without opening modal export notifications."""
from math import hypot
from time import monotonic, sleep

import pymupdf as pdf
from PIL import Image
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableWidget, QTextBrowser
import pytest

from app.core.models import Paths
from app.database.storage import Storage
from app.engines.image import png
from app.ui.preview import Preview
from app.ui.window import Window


def wait_for(app, condition, seconds=10):
    deadline = monotonic() + seconds
    while not condition() and monotonic() < deadline:
        app.processEvents()
        # Give Python conversion workers a timeslice between Qt event polls.
        sleep(.02)
    assert condition()


def test_worker_review_and_edit(tmp_path):
    app = QApplication.instance() or QApplication([])
    paths = Paths(tmp_path)
    paths.prepare()
    source = tmp_path / "example.pdf"
    with pdf.open() as document:
        page = document.new_page()
        page.insert_text((40, 80), "Document converter")
        document.save(source)
    window = Window(paths, Storage(tmp_path / "data" / "state.sqlite"))
    errors = []
    window.error = errors.append
    window.nav.setCurrentRow(1)
    window.sources.add_paths([source])
    window.run_job(review=True)
    assert window.thread.isRunning()
    assert not window.nav.isEnabled()
    wait_for(app, lambda: window.thread is None)
    assert not errors
    dialog = window.review
    assert dialog.texts[0].toPlainText() == "Document converter"
    dialog.texts[0].insertPlainText("Edited ")
    assert "Edited" in dialog.texts[0].toPlainText()
    dialog.texts[0].undo()
    assert dialog.texts[0].toPlainText() == "Document converter"
    dialog.close()
    window.close()


def test_rotated_preview_keeps_source_coordinates_when_selecting():
    app = QApplication.instance() or QApplication([])
    preview = Preview()
    preview.resize(640, 480)
    preview.show()
    preview.load(png(Image.new("RGB", (800, 1200), "white")))
    app.processEvents()
    preview.rotate_view(90)
    transform = preview.transform()
    previous = hypot(transform.m11(), transform.m12())
    preview.zoom(1.2)
    transform = preview.transform()
    assert hypot(transform.m11(), transform.m12()) == pytest.approx(previous * 1.2)
    preview.fit()
    preview.selection_mode(True)
    selections = []
    preview.region_selected.connect(selections.append)
    # These source points are screen-top-right and screen-bottom-left after rotation.
    first = preview.mapFromScene(QPointF(160, 300))
    last = preview.mapFromScene(QPointF(560, 900))
    QTest.mousePress(preview.viewport(), Qt.MouseButton.LeftButton, pos=first)
    QTest.mouseRelease(preview.viewport(), Qt.MouseButton.LeftButton, pos=last)
    assert len(selections) == 1
    assert selections[0] == pytest.approx((.2, .25, .7, .75), abs=.004)
    preview.fit_width()
    assert preview.transform().mapRect(preview.sceneRect()).width() <= preview.maximumViewportSize().width()
    preview.actual_size()
    transform = preview.transform()
    assert hypot(transform.m11(), transform.m12()) == pytest.approx(1 / preview.viewport().devicePixelRatioF())
    preview.close()


def test_workspace_reflows_and_keeps_processing_options(tmp_path):
    app = QApplication.instance() or QApplication([])
    paths = Paths(tmp_path)
    paths.prepare()
    storage = Storage(tmp_path / "data" / "state.sqlite")
    storage.set("word_ocr", {"language": "fra+eng", "dpi": 200, "psm": 6})
    window = Window(paths, storage)
    window.resize(1180, 760)
    window.show()
    try:
        window.nav.setCurrentRow(1)
        assert window.workspace_wide
        assert window.advanced_body.isHidden()
        assert not window.convert_button.isEnabled()
        assert window.lang.text() == "fra+eng"
        assert window.word_mode.currentData() == "hybrid"
        assert window.export_options().word_source_margins
        source = tmp_path / "Tài liệu.pdf"
        source.touch()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(source)), QUrl.fromLocalFile(str(tmp_path / "unsupported.txt"))])
        drop = QDropEvent(QPointF(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.sources.dropEvent(drop)
        assert drop.isAccepted()
        assert window.sources.paths() == [source]
        assert window.convert_button.isEnabled()
        assert window.preview_button.isEnabled()
        window.advanced_button.click()
        window.preset.setCurrentIndex(window.preset.findData("custom"))
        window.dpi.setCurrentIndex(window.dpi.findData(400))
        window.psm.setCurrentIndex(window.psm.findData(7))
        window.scan_rotation.setCurrentIndex(window.scan_rotation.findData(3))
        window.lang.setText("vie")
        window.pages.setText("2,4-5")
        window.password.setText("example")
        for key, check in window.filters.items():
            assert check.toolTip()
            check.setChecked(key != "adaptive_dpi")
        window.quality_report.setChecked(True)
        window.advanced_button.click()
        assert window.advanced_body.isHidden()
        options = window.options()
        assert (options.language, options.pages, options.password) == ("vie", "2,4-5", "example")
        assert (options.preset, options.dpi, options.psm, options.scan_rotation) == ("custom", 400, 7, 3)
        assert not options.auto_rotate
        assert options.deskew and options.denoise and options.binarize and options.contrast and options.shadow
        assert options.force_ocr and not options.adaptive_dpi
        assert window.export_options().quality_report
        window.resize(650, 465)
        app.processEvents()
        assert not window.workspace_wide
        assert window.rail_compact
        assert window.footer.isVisible() and window.convert_button.isVisible()
        window.scroll.verticalScrollBar().setValue(window.scroll.verticalScrollBar().maximum())
        assert window.convert_button.isVisible()
        window.remove_button.click()
        assert not window.sources.paths() and not window.convert_button.isEnabled()
    finally:
        window.close()


@pytest.mark.parametrize(("tool", "suffix"), [(1, ".docx"), (2, ".xlsx")])
def test_saved_output_compares_the_source_and_export(tmp_path, tool, suffix):
    app = QApplication.instance() or QApplication([])
    paths = Paths(tmp_path)
    paths.prepare()
    source = tmp_path / "example.pdf"
    with pdf.open() as document:
        page = document.new_page()
        for x in (25, 125, 225):
            page.draw_line((x, 25), (x, 85))
        for y in (25, 55, 85):
            page.draw_line((25, y), (225, y))
        for x, y, content in [(30, 45, "ID"), (130, 45, "Name"), (30, 75, "000123"), (130, 75, "Sample")]:
            page.insert_text((x, y), content)
        document.save(source)
    window = Window(paths, Storage(tmp_path / "data" / "state.sqlite"))
    errors = []
    window.error = errors.append
    try:
        window.show()
        window.nav.setCurrentRow(tool)
        window.sources.add_paths([source])
        window.convert_button.click()
        wait_for(app, lambda: window.thread is None)
        assert not errors
        dialog = window.result_dialog
        assert dialog is not None
        assert dialog.selected_output.is_file() and dialog.selected_output.suffix == suffix
        assert dialog.source_choice.currentData() == source
        wait_for(app, lambda: dialog.source_view.view.base is not None and dialog.output_view is not None)
        if suffix == ".docx":
            assert isinstance(dialog.output_view, QTextBrowser) and "000123" in dialog.output_view.toPlainText()
        else:
            assert isinstance(dialog.output_view, QTableWidget) and dialog.output_view.item(1, 0).text() == "000123"
        dialog.close()
        assert window.result_dialog is None
        window.results_button.click()
        assert window.result_dialog.selected_output.suffix == suffix
    finally:
        if window.result_dialog is not None:
            window.result_dialog.close()
        if window.thread is not None:
            window.cancel_job()
            wait_for(app, lambda: window.thread is None)
        window.close()


def test_batch_status_and_matching_source_for_each_export(tmp_path):
    app = QApplication.instance() or QApplication([])
    paths = Paths(tmp_path)
    paths.prepare()
    sources = []
    for directory in ("first", "second"):
        source = tmp_path / directory / "example.pdf"
        source.parent.mkdir()
        with pdf.open() as document:
            document.new_page().insert_text((40, 80), directory)
            document.save(source)
        sources.append(source)
    window = Window(paths, Storage(tmp_path / "data" / "state.sqlite"))
    errors = []
    window.error = errors.append
    try:
        window.show()
        window.nav.setCurrentRow(7)
        window.sources.add_paths(sources)
        window.convert_button.click()
        assert window.pause.isEnabled() and window.cancel.isEnabled()
        window.pause.click()
        assert window.worker.paused.is_set()
        window.pause.click()
        assert not window.worker.paused.is_set()
        wait_for(app, lambda: window.thread is None)
        assert not errors
        assert not window.pause.isEnabled() and not window.cancel.isEnabled()
        assert [window.batch_grid.item(i, 1).text() for i in range(2)] == ["Đã lưu", "Đã lưu"]
        dialog = window.result_dialog
        assert dialog is not None
        assert (tmp_path / "output" / "batch-report.csv").is_file()
        for index, source in enumerate(sources):
            dialog.output_choice.setCurrentIndex(index)
            assert dialog.source_choice.currentData() == source
            assert dialog.selected_output.suffix == ".docx"
    finally:
        if window.result_dialog is not None:
            window.result_dialog.close()
        if window.thread is not None:
            window.cancel_job()
            wait_for(app, lambda: window.thread is None)
        window.close()
