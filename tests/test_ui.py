"""Exercise Qt's worker-to-review flow without opening modal export notifications."""
from math import hypot
from time import monotonic

import pymupdf as pdf
from PIL import Image
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from app.core.models import Paths
from app.database.storage import Storage
from app.engines.image import png
from app.ui.preview import Preview
from app.ui.window import Window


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
    deadline = monotonic() + 10
    while window.thread is not None and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(20)
    assert window.thread is None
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
