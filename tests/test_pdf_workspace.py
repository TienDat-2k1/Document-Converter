"""Qt acceptance tests for organizer gestures and confirmed PDF publication."""
from time import monotonic

import pymupdf as pdf
from PySide6.QtCore import QPointF, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

from app.core.models import Paths
from app.database.storage import Storage
from app.services.pdf_plan import PageRef
from app.ui.pdf_organizer import PageOrganizer
from app.ui.results import Results
from app.ui.window import Window


def wait(app, condition):
    deadline = monotonic() + 15
    while not condition() and monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)
    assert condition()


def fixture_pdf(path, count, title="Page"):
    with pdf.open() as doc:
        for i in range(count):
            doc.new_page().insert_text((20, 42), f"{title} {i+1}")
        doc.save(path)
    return path


def test_grid_selection_undo_drop_and_bounded_thumbnails(tmp_path):
    app = QApplication.instance() or QApplication([])
    path = fixture_pdf(tmp_path / "grid.pdf", 200)
    original = tuple(PageRef(path, i) for i in range(200))
    grid = PageOrganizer(original, "", lambda vi, en: en)
    grid.show()
    try:
        wait(app, lambda: bool(grid.cache.entries))
        assert len(grid.cache.entries) < 100
        point = lambda row: grid.grid.visualRect(grid.model.index(row)).center()
        QTest.mouseClick(grid.grid.viewport(), Qt.MouseButton.LeftButton, pos=point(0))
        QTest.mouseClick(grid.grid.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier, pos=point(2))
        assert grid.rows() == [0, 2]
        QTest.mouseClick(grid.grid.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, pos=point(4))
        assert {2, 3, 4}.issubset(grid.rows())
        grid.select_rows([1, 3])
        class Drop:
            def source(self): return grid.grid
            def position(self): return QPointF(grid.grid.visualRect(grid.model.index(0)).topLeft())
            def acceptProposedAction(self): pass
        grid.grid.dropEvent(Drop())
        assert grid.pages[:4] == (original[1], original[3], original[0], original[2])
        grid.edit("rotate", 270)
        assert grid.pages[0].rotation == 270
        for button in grid.findChildren(QPushButton):
            if button.text() == "Duplicate":
                button.click()
                break
        assert len(grid.pages) == 202
        grid.select_rows([0])
        grid.insert([PageRef(None)])
        assert grid.pages[1].source is None
        grid.edit("delete")
        grid.edit("reverse")
        while grid.stack.canUndo():
            grid.stack.undo()
        assert grid.pages == original
        grid.stack.redo()
        assert grid.pages[0] == original[1]
    finally:
        grid.reject()


def select_tool(window, operation):
    tree = window.pdf_tools.tree
    for i in range(tree.topLevelItemCount()):
        group = tree.topLevelItem(i)
        for j in range(group.childCount()):
            item = group.child(j)
            if item.data(0, Qt.ItemDataRole.UserRole) == operation:
                group.setExpanded(True)
                tree.setCurrentItem(item)
                return
    raise AssertionError(operation)


def test_batch_preview_cancel_publish_and_search_link(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    paths = Paths(tmp_path)
    paths.prepare()
    window = Window(paths, Storage(paths.root / "data" / "state.sqlite"))
    errors = []
    window.error = errors.append
    source = fixture_pdf(tmp_path / "base.pdf", 3)
    other = fixture_pdf(tmp_path / "other.pdf", 2, "Other")
    window.nav.setCurrentRow(4)
    window.sources.add_paths([source, other])
    select_tool(window, "rotate")
    window.pages.setText("2")
    captured = []
    def review(dialog):
        captured.append(tuple(dialog.outputs))
        assert len(dialog.outputs) == 2 and not list(window.last_output.glob("*.pdf"))
        for path in dialog.outputs:
            with pdf.open(path) as doc:
                assert doc[1].rotation == 90 and doc[0].rotation == 0
        button = next(b for b in dialog.findChildren(QPushButton)
                      if b.objectName() == "primary" and b.parent() == dialog)
        QTimer.singleShot(0, dialog.reject if len(captured) == 1 else button.click)
        return QDialog.exec(dialog)
    monkeypatch.setattr(Results, "exec", review)
    try:
        window.convert_button.click()
        wait(app, lambda: captured and window.thread is None)
        assert not list(window.last_output.iterdir())
        window.convert_button.click()
        wait(app, lambda: window.result_dialog is not None or errors)
        assert not errors
        assert len(list(window.last_output.glob("*.pdf"))) == 2
        assert set(window.result_dialog.source_by_output.values()) == {source, other}
        assert not list(window.last_output.glob(".dcpro-*"))
        window.result_dialog.close()
        window.sources.setCurrentRow(1)
        window.sources.remove_selected()
        select_tool(window, "searchable")
        window.convert_button.click()
        assert window.key == "search" and window.sources.paths() == [source]
    finally:
        window.close()


def test_signature_warning_precedes_staging(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    paths = Paths(tmp_path)
    paths.prepare()
    source = fixture_pdf(tmp_path / "unsigned.pdf", 1)
    signed = tmp_path / "signature-field.pdf"
    with pdf.open(source) as doc:
        widget = pdf.Widget()
        widget.field_name, widget.field_type = "Approval", pdf.PDF_WIDGET_TYPE_SIGNATURE
        widget.rect = pdf.Rect(10, 70, 140, 130)
        doc[0].add_widget(widget)
        doc.save(signed)
    window = Window(paths, Storage(paths.root / "data/state.sqlite"))
    warnings = []
    def decline(parent, title, text, *args):
        warnings.append(text)
        return QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(QMessageBox, "question", decline)
    window.nav.setCurrentRow(4)
    window.sources.add_paths([signed])
    select_tool(window, "rotate")
    window.convert_button.click()
    wait(app, lambda: window.thread is None)
    assert warnings and not list(window.last_output.iterdir())
    window.close()
